"""Frente de Caixa / PDV Balcão (módulo opcional `frente_caixa`, Seção 4.4 — layout estilo Bling).

Regras:
  - 3 abas de pré-configuração à esquerda: Produto (Alt+Z), Cliente (Alt+C) e Pagamento (Alt+B).
  - Lista de itens adicionados à direita com ID, Nome, Quantidade, Preço un., Subtotal e botão Excluir.
  - Cadastro rápido de cliente via modal direto na Frente de Caixa (já grava no DB e vincula à venda).
  - Pagamento pré-preenchido com À vista (CASH), suportando pagamentos mistos idênticos a Pedidos de Venda.
  - Finalização completa (`/frente-caixa/finalizar-ajax`):
      * Valida saldo de TODOS os produtos antes de encerrar; se faltar estoque, retorna HTTP 409 JSON
        para abrir o modal de falta de estoque (até 5 itens + '... e mais') SEM encerrar nem limpar a venda.
      * Quando 100% válido, cadastra o Pedido de Venda (`origin='POS_COUNTER'`, tag FC), lança Contas,
        lança Estoque no Kardex e já marca o pedido como FINALIZED.
"""
from __future__ import annotations

from decimal import Decimal
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb
from . import (
    clientes as CLI,
    config,
    db,
    estoque as EST,
    financeiro_motor as FM,
    pedidos_venda as PV,
    propostas as PRP,
    sequencia as SEQ,
    web as W,
)

r = APIRouter(prefix='/_pdv/frente-caixa')


@r.get('', response_class=HTMLResponse)
def frente_caixa_get(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'frente_caixa', u)
    inst = request.state.instancia

    cf = db.um(
        inst['banco'],
        'SELECT id, code, person_type, name, document, email, phone, is_system_default '
        'FROM customers WHERE is_system_default = TRUE AND deleted_at IS NULL LIMIT 1',
    )
    lista_clientes = db.todos(
        inst['banco'],
        'SELECT id, code, person_type, name, document, email, phone, is_system_default '
        'FROM customers WHERE deleted_at IS NULL '
        'ORDER BY is_system_default DESC, name LIMIT 30',
    )
    lista_itens = db.todos(
        inst['banco'],
        'SELECT id, code, gtin, type, name, sale_price, stock_quantity FROM catalog_items '
        'WHERE deleted_at IS NULL ORDER BY name LIMIT 30',
    )
    return W.templates.TemplateResponse(
        request,
        'pdv/frente_caixa.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/frente-caixa',
            consumidor_final=dict(cf) if cf else None,
            clientes=lista_clientes,
            catalogo=lista_itens,
        ),
    )


@r.post('/cliente-rapido')
async def cadastrar_cliente_rapido(request: Request):
    """Cadastra novo cliente via modal direto na Frente de Caixa e já retorna os dados para vínculo."""
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'frente_caixa', u)
    f = await W.ler_form(request)
    banco = request.state.instancia['banco']

    person_type = f.get('person_type', 'PF').upper()
    if person_type not in ('PF', 'PJ'):
        return JSONResponse({'ok': False, 'erro': 'Tipo de pessoa inválido (use PF ou PJ).'}, status_code=400)

    name = f.get('name', '').strip()
    if not name:
        return JSONResponse({'ok': False, 'erro': 'Informe o nome ou razão social do cliente.'}, status_code=400)

    code_informado = f.get('code', '').strip()[:30]
    if code_informado and SEQ.codigo_em_uso(banco, 'customers', code_informado):
        return JSONResponse({'ok': False, 'erro': f'O código "{code_informado}" já está em uso.'}, status_code=409)
    code = code_informado or SEQ.proximo_codigo(banco, 'customers')

    try:
        document = CLI._formatar_documento(person_type, f.get('document', ''))
    except ValueError as e:
        return JSONResponse({'ok': False, 'erro': str(e)}, status_code=400)

    email = f.get('email', '').strip().lower()[:150] or None
    phone = CLI._formatar_telefone(f.get('phone', ''))

    try:
        novo = db.exe(
            banco,
            'INSERT INTO customers (code, person_type, name, document, email, phone, is_system_default) '
            'VALUES (%s, %s, %s, %s, %s, %s, FALSE) '
            'RETURNING id, code, person_type, name, document, email, phone, is_system_default',
            (code, person_type, name[:180], document, email, phone),
        )
    except UniqueViolation:
        return JSONResponse({'ok': False, 'erro': f'O código "{code}" já está em uso.'}, status_code=409)

    W.auditar(
        request,
        action='CREATE_CUSTOMER_POS',
        target_table='customers',
        target_id=novo['id'],
        requested_by_user_id=u['id'],
        details={'code': novo['code'], 'name': novo['name'], 'person_type': person_type},
    )
    return JSONResponse({'ok': True, 'cliente': dict(novo)})


@r.post('/finalizar-ajax')
async def finalizar_balcao_ajax(request: Request):
    """Finalização completa da Frente de Caixa (AJAX):
    Valida estoque e pagamentos ANTES de criar o pedido.
    - Se faltar estoque: retorna 409 JSON (modal até 5 itens + '... e mais') e mantém a venda intacta.
    - Se tudo OK: cria Pedido (origin='POS_COUNTER', status='FINALIZED'), lança Estoque e lança Contas.
    """
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'frente_caixa', u)
    f = await W.ler_form(request)
    banco = request.state.instancia['banco']

    cid_raw = f.get('customer_id', '').strip()
    if cid_raw.isdigit():
        cid = int(cid_raw)
    else:
        cf = CLI.obter_consumidor_final(banco)
        if not cf:
            return JSONResponse(
                {'ok': False, 'tipo': 'erro', 'erro': 'Cliente padrão "Consumidor Final" não encontrado.'},
                status_code=400,
            )
        cid = cf['id']

    try:
        itens = PRP._parse_itens_form(banco, f.get('itens_json', '[]'))
        totais = FM.calcular_totais(
            itens,
            descontos=PRP._moeda_br_para_str(f.get('discount_amount', '0')),
            outras_despesas=PRP._moeda_br_para_str(f.get('other_expenses', '0')),
        )
    except ValueError as e:
        return JSONResponse({'ok': False, 'tipo': 'erro', 'erro': str(e)}, status_code=400)

    # Validação de pagamentos mistos (padrão À vista se não enviado)
    parcelas_raw = PV._parse_parcelas_planejadas(f.get('parcelas_json', ''))
    if not parcelas_raw:
        parcelas_raw = [{
            'installment_number': 1,
            'total_installments': 1,
            'due_date': config.hoje().isoformat(),
            'amount': str(totais.total_venda),
            'payment_method': 'CASH',
            'notes': 'Frente de Caixa (À vista)',
            'is_locked_manual': False,
        }]
    try:
        parcelas_validas = FM.validar_pagamentos_mistos(totais.total_venda, parcelas_raw)
    except ValueError as e:
        return JSONResponse({'ok': False, 'tipo': 'erro', 'erro': str(e)}, status_code=400)

    # Validação de estoque de TODOS os itens físicos ANTES de gravar/encerrar a venda
    itens_prod = [i for i in itens if i['item_type'] == 'PRODUCT']
    if itens_prod:
        faltantes = PV._verificar_faltas_estoque(banco, itens_prod)
        if faltantes:
            return JSONResponse(
                {
                    'ok': False,
                    'tipo': 'falta_estoque',
                    'itens': faltantes[:5],
                    'tem_mais': len(faltantes) > 5,
                    'restantes': max(0, len(faltantes) - 5),
                    'total_faltantes': len(faltantes),
                },
                status_code=409,
            )

    formas = {p['payment_method'] for p in parcelas_validas}
    payment_type = next(iter(formas)) if len(formas) == 1 else 'MIXED'
    code = SEQ.proximo_codigo(banco, 'sales_orders')
    stock_status = 'LAUNCHED' if itens_prod else 'NOT_APPLICABLE'
    parcelas_json_db = [
        {
            'installment_number': int(p['installment_number']),
            'total_installments': int(p['total_installments']),
            'due_date': p['due_date'].isoformat() if hasattr(p['due_date'], 'isoformat') else str(p['due_date']),
            'amount': str(p['amount']),
            'payment_method': str(p['payment_method']),
            'notes': str(p.get('notes') or ''),
            'is_locked_manual': bool(p.get('is_locked_manual', False)),
        }
        for p in parcelas_validas
    ]

    ped = db.exe(
        banco,
        'INSERT INTO sales_orders '
        '(code, origin, proposal_id, customer_id, user_id, public_description, internal_notes, '
        ' payment_type, planned_payments, discount_amount, other_expenses, items_total, total_amount, '
        ' status, financial_status, stock_status, fiscal_status) '
        'VALUES (%s, %s, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, code',
        (
            code,
            'POS_COUNTER',
            cid,
            u['id'],
            'Venda realizada na Frente de Caixa (FC).',
            '',
            payment_type,
            Jsonb(parcelas_json_db),
            totais.descontos,
            totais.outras_despesas,
            totais.total_itens,
            totais.total_venda,
            'FINALIZED',
            'LAUNCHED',
            stock_status,
            'LOCKED',
        ),
    )

    for it in itens:
        db.exe(
            banco,
            'INSERT INTO sales_order_items '
            '(sales_order_id, item_id, item_type, description, code, quantity, unit_price, total_price) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
            (
                ped['id'],
                it['item_id'],
                it['item_type'],
                it['description'],
                it['code'],
                it['quantity'],
                it['unit_price'],
                it['total_price'],
            ),
        )

    # Lança estoque no Kardex com observação automática "(Frente de Caixa)"
    if itens_prod:
        obs_venda = EST.observacao_venda({'code': ped['code'], 'origin': 'POS_COUNTER'})
        for it in itens_prod:
            EST.registrar_movimento_estoque(
                banco,
                item_id=it['item_id'],
                user_id=u['id'],
                movement_type='OUT',
                valor=Decimal(str(it['quantity'])),
                notes=obs_venda,
                sales_order_id=ped['id'],
            )

    # Lança contas automaticamente
    ped_ctx = {'id': ped['id'], 'customer_id': cid}
    qtd_contas = PV._gravar_contas_do_pedido(banco, ped_ctx, u['id'], parcelas_validas)

    W.auditar(
        request,
        action='CREATE_POS_ORDER_FINALIZED',
        target_table='sales_orders',
        target_id=ped['id'],
        requested_by_user_id=u['id'],
        details={
            'code': ped['code'],
            'origin': 'POS_COUNTER',
            'total_amount': str(totais.total_venda),
            'accounts_count': qtd_contas,
            'stock_launched': bool(itens_prod),
        },
    )
    request.session['msg'] = (
        f"Venda FC {ped['code']} finalizada com sucesso! Estoque e Contas ({qtd_contas}) lançados automaticamente."
    )
    return JSONResponse({'ok': True, 'order_code': ped['code'], 'redirect': '/pedidos'})


@r.post('/finalizar')
async def finalizar_balcao(request: Request):
    """Rota legada de envio via formulário tradicional (mantida por compatibilidade)."""
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'frente_caixa', u)
    f = await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    cid_raw = f.get('customer_id', '').strip()
    if cid_raw.isdigit():
        cid = int(cid_raw)
    else:
        cf = CLI.obter_consumidor_final(banco)
        if not cf:
            return W.ir('/frente-caixa', 'Cliente padrão "Consumidor Final" não encontrado.', request)
        cid = cf['id']

    try:
        itens = PRP._parse_itens_form(banco, f.get('itens_json', '[]'))
        totais = FM.calcular_totais(
            itens,
            descontos=f.get('discount_amount', '0') or '0',
            outras_despesas=f.get('other_expenses', '0') or '0',
        )
    except ValueError as e:
        return W.ir('/frente-caixa', str(e), request)

    code = SEQ.proximo_codigo(banco, 'sales_orders')
    tem_produto = any(i['item_type'] == 'PRODUCT' for i in itens)
    stock_status = 'PENDING' if tem_produto else 'NOT_APPLICABLE'

    ped = db.exe(
        banco,
        'INSERT INTO sales_orders '
        '(code, origin, proposal_id, customer_id, user_id, public_description, internal_notes, '
        ' payment_type, discount_amount, other_expenses, items_total, total_amount, '
        ' status, financial_status, stock_status, fiscal_status) '
        'VALUES (%s, %s, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, code',
        (
            code,
            'POS_COUNTER',
            cid,
            u['id'],
            'Venda rápida realizada na Frente de Caixa.',
            '',
            'CASH',
            totais.descontos,
            totais.outras_despesas,
            totais.total_itens,
            totais.total_venda,
            'OPEN',
            'PENDING',
            stock_status,
            'LOCKED',
        ),
    )

    for it in itens:
        db.exe(
            banco,
            'INSERT INTO sales_order_items '
            '(sales_order_id, item_id, item_type, description, code, quantity, unit_price, total_price) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
            (
                ped['id'],
                it['item_id'],
                it['item_type'],
                it['description'],
                it['code'],
                it['quantity'],
                it['unit_price'],
                it['total_price'],
            ),
        )

    W.auditar(
        request,
        action='CREATE_POS_ORDER',
        target_table='sales_orders',
        target_id=ped['id'],
        requested_by_user_id=u['id'],
        details={'code': ped['code'], 'origin': 'POS_COUNTER', 'total_amount': str(totais.total_venda)},
    )
    return W.ir(
        '/pedidos',
        f"Venda {ped['code']} enviada da Frente de Caixa (À vista) para Pedidos de Venda.",
        request,
    )
