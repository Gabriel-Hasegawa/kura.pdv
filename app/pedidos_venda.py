"""Pedidos de Venda — Coração do Sistema (módulo básico sempre ativo, Seção 4.5).

Dropdown dos 3 pontinhos (⋮) com exatamente 6 opções:
  1. Lançar contas   (exige payment_type/parcelas definidas; CASH entra já PAID, parcelado/duplicata TO_RECEIVE)
  2. Lançar estoque  (baixa itens PRODUCT; bloqueia com mensagem exata se saldo insuficiente)
  3. Gerar NF        (desativado momentaneamente — estrutura fiscal pronta)
  4. Finalizar       (encerra independentemente de quais lançamentos foram feitos)
  5. Cancelar        (cancela e faz ROLLBACK completo de estoque e contas já lançados)
  6. Em aberto       (só aparece quando status é FINALIZED ou CANCELED; reabre para novos itens/lançamentos)
"""
from __future__ import annotations

import json
import secrets
from datetime import date
from decimal import Decimal
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from psycopg.types.json import Jsonb
from . import clientes as CLI, config, db, estoque as EST, financeiro_motor as FM, propostas as PRP, sequencia as SEQ, web as W

r = APIRouter(prefix='/_pdv/pedidos')


def _parse_parcelas_planejadas(parcelas_json: str) -> list[dict]:
    if not (parcelas_json or '').strip():
        return []
    try:
        arr = json.loads(parcelas_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(arr, list):
        return []
    out = []
    for p in arr:
        if not isinstance(p, dict):
            continue
        out.append({
            'days': int(p.get('days', 0) or 0),
            'due_date': str(p.get('due_date') or config.hoje().isoformat())[:10],
            'amount': str(FM.q2(PRP._moeda_br_para_str(str(p.get('amount', '0'))))),
            'payment_method': str(p.get('payment_method') or 'CASH').strip().upper(),
            'notes': str(p.get('notes') or '').strip()[:250],
            'is_locked_manual': bool(p.get('is_locked_manual', False)),
        })
    return out


def _gravar_contas_do_pedido(banco: str, ped: dict, user_id: int, parcelas_validas: list[dict]) -> int:
    """Grava cada parcela validada em accounts_receivable respeitando as regras de À vista, Depósito e Duplicata."""
    hoje = config.hoje()
    for p in parcelas_validas:
        forma = p['payment_method']
        due = p['due_date']
        if isinstance(due, str):
            due = date.fromisoformat(due[:10])
        amt = FM.q2(p['amount'])

        if forma == 'CASH':
            status_conta = 'PAID'
            paid_val = amt
        elif forma == 'DEPOSIT':
            if due <= hoje:
                status_conta = 'PAID'
                paid_val = amt
            else:
                status_conta = 'TO_RECEIVE'
                paid_val = Decimal('0.00')
        else:  # DUPLICATE
            status_conta = 'OVERDUE' if due < hoje else 'TO_RECEIVE'
            paid_val = Decimal('0.00')

        acc = db.exe(
            banco,
            'INSERT INTO accounts_receivable '
            '(sales_order_id, customer_id, installment_number, total_installments, '
            ' due_date, amount, paid_amount, status, is_locked_manual, payment_method, notes) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id',
            (
                ped['id'],
                ped['customer_id'],
                p['installment_number'],
                p['total_installments'],
                due,
                amt,
                paid_val,
                status_conta,
                bool(p.get('is_locked_manual', False)),
                forma,
                p.get('notes') or '',
            ),
        )
        if status_conta == 'PAID' and acc:
            db.exe(
                banco,
                'INSERT INTO account_payments '
                '(account_id, paid_value, payment_method, registered_by_user_id) '
                'VALUES (%s, %s, %s, %s)',
                (acc['id'], amt, forma, user_id),
            )
    return len(parcelas_validas)


def _verificar_faltas_estoque(banco: str, itens_prod: list[dict]) -> list[dict]:
    """Verifica o saldo de TODOS os itens físicos do pedido (acumulando linhas repetidas)
    e retorna a lista completa de itens sem saldo suficiente."""
    agrupado: dict[int, dict] = {}
    ordem_ids: list[int] = []
    for it in itens_prod:
        iid = int(it['item_id'])
        qtd = Decimal(str(it['quantity']))
        if iid not in agrupado:
            ordem_ids.append(iid)
            agrupado[iid] = {
                'item_id': iid,
                'code': str(it.get('code') or ''),
                'description': str(it.get('description') or ''),
                'quantity': qtd,
            }
        else:
            agrupado[iid]['quantity'] += qtd

    faltantes: list[dict] = []
    for iid in ordem_ids:
        it = agrupado[iid]
        cat = db.um(
            banco,
            'SELECT id, code, name, stock_quantity FROM catalog_items WHERE id = %s AND deleted_at IS NULL',
            (iid,),
        )
        saldo = Decimal(str(cat['stock_quantity'])) if cat else Decimal('0')
        qtd = it['quantity']
        if not cat or saldo < qtd:
            faltantes.append({
                'code': it['code'] or (cat['code'] if cat else ''),
                'name': it['description'] or (cat['name'] if cat else ''),
                'solicitado': format(qtd.normalize(), 'f') if qtd != 0 else '0',
                'disponivel': format(saldo.normalize(), 'f') if saldo != 0 else '0',
            })
    return faltantes


def _registrar_modal_falta_estoque(request: Request, order_code: str, faltantes: list[dict]) -> None:
    """Salva o resumo dos itens faltantes na sessão para abrir o modal na tela /pedidos (máx. 5 + '... e mais')."""
    request.session['falta_estoque_modal'] = {
        'order_code': str(order_code),
        'itens': faltantes[:5],
        'tem_mais': len(faltantes) > 5,
        'restantes': max(0, len(faltantes) - 5),
        'total_faltantes': len(faltantes),
    }


@r.get('', response_class=HTMLResponse)
def listar_pedidos(request: Request, codigo: str = '', nome: str = '', data: str = '', pagina: int = 1):
    u = W.exige(request, 'acessar_pdv')
    inst = request.state.instancia
    pag = W.normalizar_pagina(pagina)
    offset = (pag - 1) * W.POR_PAGINA

    clausulas = ['o.deleted_at IS NULL']
    params: list = []
    if codigo.strip():
        clausulas.append('lower(o.code) = lower(%s)')
        params.append(codigo.strip()[:30])
    if nome.strip():
        clausulas.append('c.name ILIKE %s')
        params.append(f'%{nome.strip()[:120]}%')
    if data.strip():
        clausulas.append('o.created_at::date = %s::date')
        params.append(data.strip()[:10])

    query = (
        'SELECT o.id, o.code, o.origin, o.customer_id, c.name AS customer_name, '
        'o.payment_type, o.total_amount, o.status, o.financial_status, o.stock_status, '
        'o.fiscal_status, o.created_at '
        'FROM sales_orders o '
        'JOIN customers c ON c.id = o.customer_id '
        'WHERE ' + ' AND '.join(clausulas) + ' '
        'ORDER BY o.id DESC LIMIT 31 OFFSET %s'
    )
    params.append(offset)
    rows = db.todos(inst['banco'], query, tuple(params))
    pedidos, paginacao = W.montar_paginacao(request, rows, pagina=pag)
    lista_clientes = db.todos(
        inst['banco'],
        'SELECT id, code, name, is_system_default FROM customers WHERE deleted_at IS NULL '
        'ORDER BY is_system_default DESC, name',
    )
    lista_itens = db.todos(
        inst['banco'],
        'SELECT id, code, type, name, sale_price, stock_quantity FROM catalog_items '
        'WHERE deleted_at IS NULL ORDER BY name',
    )
    falta_estoque_modal = request.session.pop('falta_estoque_modal', None)
    return W.templates.TemplateResponse(
        request,
        'pdv/pedidos.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/pedidos',
            pedidos=pedidos,
            paginacao=paginacao,
            clientes=lista_clientes,
            catalogo=lista_itens,
            falta_estoque_modal=falta_estoque_modal,
            filtro_codigo=codigo,
            filtro_nome=nome,
            filtro_data=data,
        ),
    )


@r.post('')
async def criar_pedido(request: Request):
    u = W.exige(request, 'acessar_pdv')
    f = await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    cid_raw = f.get('customer_id', '').strip()
    if cid_raw.isdigit():
        cid = int(cid_raw)
    else:
        cf = CLI.obter_consumidor_final(banco)
        if not cf:
            return W.ir('/pedidos', 'Cliente padrão "Consumidor Final" não encontrado.', request)
        cid = cf['id']

    parcelas_planejadas = _parse_parcelas_planejadas(f.get('parcelas_json', ''))
    payment_type = f.get('payment_type', '').strip().upper() or None
    if parcelas_planejadas:
        formas = {p['payment_method'] for p in parcelas_planejadas}
        payment_type = next(iter(formas)) if len(formas) == 1 else 'MIXED'
    if payment_type is not None and payment_type not in ('CASH', 'DEPOSIT', 'INSTALLMENT', 'DUPLICATE', 'MIXED'):
        return W.ir('/pedidos', 'Forma de pagamento inválida.', request)

    try:
        itens = PRP._parse_itens_form(banco, f.get('itens_json', '[]'))
        totais = FM.calcular_totais(
            itens,
            descontos=PRP._moeda_br_para_str(f.get('discount_amount', '0')),
            outras_despesas=PRP._moeda_br_para_str(f.get('other_expenses', '0')),
        )
    except ValueError as e:
        return W.ir('/pedidos', str(e), request)

    code = SEQ.proximo_codigo(banco, 'sales_orders')
    tem_produto = any(i['item_type'] == 'PRODUCT' for i in itens)
    stock_status = 'PENDING' if tem_produto else 'NOT_APPLICABLE'

    ped = db.exe(
        banco,
        'INSERT INTO sales_orders '
        '(code, origin, proposal_id, customer_id, user_id, public_description, internal_notes, '
        ' payment_type, planned_payments, discount_amount, other_expenses, items_total, total_amount, '
        ' status, financial_status, stock_status, fiscal_status) '
        'VALUES (%s, %s, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, code',
        (
            code,
            'DIRECT',
            cid,
            u['id'],
            f.get('public_description', '').strip(),
            f.get('internal_notes', '').strip(),
            payment_type,
            Jsonb(parcelas_planejadas),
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
        action='CREATE_SALES_ORDER',
        target_table='sales_orders',
        target_id=ped['id'],
        requested_by_user_id=u['id'],
        details={'code': ped['code'], 'total_amount': str(totais.total_venda)},
    )

    msgs = [f"Pedido de Venda {ped['code']} criado."]

    # Lançamento imediato de estoque (se marcado no modal)
    if f.get('lancar_estoque_agora') == '1' and tem_produto:
        itens_prod = [i for i in itens if i['item_type'] == 'PRODUCT']
        faltantes = _verificar_faltas_estoque(banco, itens_prod)
        if faltantes:
            _registrar_modal_falta_estoque(request, ped['code'], faltantes)
            primeiro = f"{faltantes[0]['code']}/{faltantes[0]['name']}"
            msgs.append(f"Lançamento inválido por falta do item '{primeiro}' da lista.")
        else:
            ped_obs = EST.observacao_venda({'code': ped['code'], 'origin': 'DIRECT'})
            for it in itens_prod:
                EST.registrar_movimento_estoque(
                    banco,
                    item_id=it['item_id'],
                    user_id=u['id'],
                    movement_type='OUT',
                    valor=Decimal(str(it['quantity'])),
                    notes=ped_obs,
                    sales_order_id=ped['id'],
                )
            db.exe(banco, "UPDATE sales_orders SET stock_status = 'LAUNCHED' WHERE id = %s", (ped['id'],))
            msgs.append('Estoque lançado.')

    # Lançamento imediato de contas (se marcado no modal) — exige soma exata igual ao total do pedido!
    if f.get('lancar_contas_agora') == '1':
        try:
            parcelas_validas = FM.validar_pagamentos_mistos(totais.total_venda, parcelas_planejadas)
            ped_ctx = {'id': ped['id'], 'customer_id': cid}
            qtd_contas = _gravar_contas_do_pedido(banco, ped_ctx, u['id'], parcelas_validas)
            db.exe(banco, "UPDATE sales_orders SET financial_status = 'LAUNCHED' WHERE id = %s", (ped['id'],))
            msgs.append(f'Contas lançadas ({qtd_contas} conta(s)).')
        except ValueError as e:
            msgs.append(str(e))

    return W.ir('/pedidos', ' '.join(msgs), request)


@r.get('/{oid}/dados')
def obter_dados_pedido(request: Request, oid: int):
    """Retorna os dados completos do pedido em JSON para preencher o modal de edição."""
    u = W.exige(request, 'acessar_pdv')
    banco = request.state.instancia['banco']
    ped = db.um(
        banco,
        'SELECT o.*, c.name AS customer_name FROM sales_orders o '
        'JOIN customers c ON c.id = o.customer_id WHERE o.id = %s AND o.deleted_at IS NULL',
        (oid,),
    )
    if not ped:
        raise HTTPException(404, 'Pedido de Venda não encontrado.')
    itens = db.todos(
        banco,
        'SELECT item_id, item_type, description, code, quantity, unit_price, total_price '
        'FROM sales_order_items WHERE sales_order_id = %s ORDER BY id',
        (oid,),
    )
    return JSONResponse({
        'id': ped['id'],
        'code': ped['code'],
        'customer_id': ped['customer_id'],
        'customer_name': ped['customer_name'],
        'public_description': ped.get('public_description') or '',
        'internal_notes': ped.get('internal_notes') or '',
        'discount_amount': float(ped.get('discount_amount') or 0),
        'other_expenses': float(ped.get('other_expenses') or 0),
        'payment_type': ped.get('payment_type') or '',
        'planned_payments': ped.get('planned_payments') or [],
        'status': ped['status'],
        'financial_status': ped['financial_status'],
        'stock_status': ped['stock_status'],
        'itens': [
            {
                'item_id': i['item_id'],
                'item_type': i['item_type'],
                'description': i['description'],
                'code': i['code'],
                'quantity': float(i['quantity']),
                'unit_price': float(i['unit_price']),
                'total_price': float(i['total_price']),
            }
            for i in itens
        ],
    })


@r.post('/{oid}/editar')
async def editar_pedido(request: Request, oid: int):
    u = W.exige(request, 'acessar_pdv')
    f = await W.ler_form(request)
    banco = request.state.instancia['banco']

    ped = db.um(banco, 'SELECT * FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped or ped['status'] != 'OPEN':
        return W.ir('/pedidos', 'Apenas pedidos em aberto podem ser editados.', request)

    contas_lancadas = ped['financial_status'] == 'LAUNCHED'
    estoque_lancado = ped['stock_status'] == 'LAUNCHED'

    # Regra 1: se Contas já foram lançadas, o pedido é 100% imodificável até estornar contas
    if contas_lancadas:
        return W.ir(
            '/pedidos',
            f"Pedido {ped['code']} bloqueado para edição: estorne as contas antes de modificar o pedido.",
            request,
        )

    parcelas_planejadas = _parse_parcelas_planejadas(f.get('parcelas_json', ''))
    payment_type = ped.get('payment_type')
    if parcelas_planejadas:
        formas = {p['payment_method'] for p in parcelas_planejadas}
        payment_type = next(iter(formas)) if len(formas) == 1 else 'MIXED'

    # Regra 2: se SOMENTE o Estoque foi lançado, permite manipular APENAS os pagamentos/parcelas (itens/totais bloqueados)
    if estoque_lancado:
        db.exe(
            banco,
            'UPDATE sales_orders SET payment_type = %s, planned_payments = %s WHERE id = %s',
            (payment_type, Jsonb(parcelas_planejadas), oid),
        )
        W.auditar(
            request,
            action='UPDATE_SALES_ORDER_PAYMENTS_ONLY',
            target_table='sales_orders',
            target_id=oid,
            requested_by_user_id=u['id'],
            details={'code': ped['code'], 'installments_planned': len(parcelas_planejadas)},
        )
        return W.ir(
            '/pedidos',
            f"Pagamentos do pedido {ped['code']} atualizados (itens e totais mantidos travados pois o estoque já está lançado).",
            request,
        )

    # Regra 3: nenhum lançamento ativo -> edição integral permitida
    cid_raw = f.get('customer_id', '').strip()
    cid = int(cid_raw) if cid_raw.isdigit() else ped['customer_id']

    try:
        itens = PRP._parse_itens_form(banco, f.get('itens_json', '[]'))
        totais = FM.calcular_totais(
            itens,
            descontos=PRP._moeda_br_para_str(f.get('discount_amount', '0')),
            outras_despesas=PRP._moeda_br_para_str(f.get('other_expenses', '0')),
        )
    except ValueError as e:
        return W.ir('/pedidos', str(e), request)

    tem_produto = any(i['item_type'] == 'PRODUCT' for i in itens)
    stock_status = 'PENDING' if tem_produto else 'NOT_APPLICABLE'

    db.exe(
        banco,
        'UPDATE sales_orders SET customer_id = %s, public_description = %s, internal_notes = %s, '
        'payment_type = %s, planned_payments = %s, discount_amount = %s, other_expenses = %s, '
        'items_total = %s, total_amount = %s, stock_status = %s WHERE id = %s',
        (
            cid,
            f.get('public_description', '').strip(),
            f.get('internal_notes', '').strip(),
            payment_type,
            Jsonb(parcelas_planejadas),
            totais.descontos,
            totais.outras_despesas,
            totais.total_itens,
            totais.total_venda,
            stock_status,
            oid,
        ),
    )
    db.exe(banco, 'DELETE FROM sales_order_items WHERE sales_order_id = %s', (oid,))
    for it in itens:
        db.exe(
            banco,
            'INSERT INTO sales_order_items '
            '(sales_order_id, item_id, item_type, description, code, quantity, unit_price, total_price) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
            (
                oid, it['item_id'], it['item_type'], it['description'], it['code'],
                it['quantity'], it['unit_price'], it['total_price'],
            ),
        )
    W.auditar(
        request,
        action='UPDATE_SALES_ORDER',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'code': ped['code'], 'total_amount': str(totais.total_venda)},
    )
    return W.ir('/pedidos', f"Pedido de Venda {ped['code']} atualizado.", request)


@r.post('/{oid}/estornar-contas')
async def estornar_contas(request: Request, oid: int):
    """Estorno individual de Contas (independente do estoque)."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    banco = request.state.instancia['banco']

    ped = db.um(banco, 'SELECT * FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)
    if ped['status'] != 'OPEN':
        return W.ir('/pedidos', 'Reabra o pedido ("Em aberto") antes de estornar contas.', request)
    if ped['financial_status'] != 'LAUNCHED':
        return W.ir('/pedidos', f"O pedido {ped['code']} não possui contas lançadas para estornar.", request)

    db.exe(
        banco,
        "UPDATE accounts_receivable SET status = 'CANCELED' WHERE sales_order_id = %s AND status <> 'CANCELED'",
        (oid,),
    )
    db.exe(banco, "UPDATE sales_orders SET financial_status = 'PENDING' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='ROLLBACK_ACCOUNTS',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'code': ped['code']},
    )
    return W.ir('/pedidos', f"Contas do pedido {ped['code']} estornadas com sucesso.", request)


@r.post('/{oid}/estornar-estoque')
async def estornar_estoque(request: Request, oid: int):
    """Estorno individual de Estoque (independente das contas)."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    banco = request.state.instancia['banco']

    ped = db.um(banco, 'SELECT * FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)
    if ped['status'] != 'OPEN':
        return W.ir('/pedidos', 'Reabra o pedido ("Em aberto") antes de estornar estoque.', request)
    if ped['stock_status'] != 'LAUNCHED':
        return W.ir('/pedidos', f"O pedido {ped['code']} não possui estoque lançado para estornar.", request)

    itens_prod = db.todos(
        banco,
        "SELECT item_id, quantity FROM sales_order_items WHERE sales_order_id = %s AND item_type = 'PRODUCT'",
        (oid,),
    )
    obs_est = EST.observacao_estorno(ped)
    for it in itens_prod:
        EST.registrar_movimento_estoque(
            banco,
            item_id=it['item_id'],
            user_id=u['id'],
            movement_type='ROLLBACK',
            valor=Decimal(str(it['quantity'])),
            notes=obs_est,
            sales_order_id=oid,
        )
    db.exe(banco, "UPDATE sales_orders SET stock_status = 'PENDING' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='ROLLBACK_STOCK',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'code': ped['code'], 'items_count': len(itens_prod)},
    )
    return W.ir('/pedidos', f"Estoque do pedido {ped['code']} estornado com sucesso.", request)


@r.post('/{oid}/lancar-contas')
async def lancar_contas(request: Request, oid: int):
    """Opção 1 do dropdown: gera lançamentos em Contas exigindo soma EXATA igual ao total do pedido."""
    u = W.exige(request, 'acessar_pdv')
    f = await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT * FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)
    if ped['status'] != 'OPEN':
        return W.ir('/pedidos', 'Reabra o pedido ("Em aberto") antes de realizar novos lançamentos.', request)
    if ped['financial_status'] == 'LAUNCHED':
        return W.ir('/pedidos', f"Contas do pedido {ped['code']} já foram lançadas.", request)

    # Prioridade 1: parcelas mistas enviadas ou salvas em planned_payments
    parcelas_raw = _parse_parcelas_planejadas(f.get('parcelas_json', '')) or list(ped.get('planned_payments') or [])
    if parcelas_raw:
        try:
            parcelas_validas = FM.validar_pagamentos_mistos(ped['total_amount'], parcelas_raw)
        except ValueError as e:
            return W.ir('/pedidos', str(e), request)
        formas = {p['payment_method'] for p in parcelas_validas}
        ptype = next(iter(formas)) if len(formas) == 1 else 'MIXED'
        qtd = _gravar_contas_do_pedido(banco, ped, u['id'], parcelas_validas)
        db.exe(
            banco,
            "UPDATE sales_orders SET payment_type = %s, financial_status = 'LAUNCHED' WHERE id = %s",
            (ptype, oid),
        )
        W.auditar(
            request,
            action='LAUNCH_ACCOUNTS',
            target_table='sales_orders',
            target_id=oid,
            requested_by_user_id=u['id'],
            details={'payment_type': ptype, 'installments': qtd},
        )
        return W.ir('/pedidos', f"Contas do pedido {ped['code']} lançadas ({qtd} conta(s)).", request)

    # Fallback (ex.: venda rápida da Frente de Caixa com payment_type='CASH')
    payment_type = (f.get('payment_type', '').strip().upper() or ped.get('payment_type') or '')
    if payment_type not in ('CASH', 'DEPOSIT', 'INSTALLMENT', 'DUPLICATE'):
        return W.ir(
            '/pedidos',
            'Edite o pedido e configure os métodos de pagamento (À vista, Depósito ou Duplicata) somando o valor integral antes de lançar contas.',
            request,
        )

    forma_mista = 'DUPLICATE' if payment_type == 'INSTALLMENT' else payment_type
    num_parcelas = int(f.get('num_parcelas', '1') or '1')
    parcelas = FM.gerar_parcelas(ped['total_amount'], payment_type, num_parcelas, data_base=config.hoje())
    for p in parcelas:
        p['payment_method'] = forma_mista
        p['notes'] = ''
    qtd = _gravar_contas_do_pedido(banco, ped, u['id'], parcelas)

    db.exe(
        banco,
        "UPDATE sales_orders SET payment_type = %s, financial_status = 'LAUNCHED' WHERE id = %s",
        (payment_type, oid),
    )
    W.auditar(
        request,
        action='LAUNCH_ACCOUNTS',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'payment_type': payment_type, 'installments': qtd},
    )
    return W.ir('/pedidos', f"Contas do pedido {ped['code']} lançadas ({qtd} parcela(s)).", request)


@r.post('/{oid}/lancar-estoque')
async def lancar_estoque(request: Request, oid: int):
    """Opção 2 do dropdown: baixa estoque dos itens PRODUCT; bloqueia se qualquer item tiver saldo insuficiente."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT * FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)
    if ped['status'] != 'OPEN':
        return W.ir('/pedidos', 'Reabra o pedido ("Em aberto") antes de lançar estoque.', request)
    if ped['stock_status'] == 'LAUNCHED':
        return W.ir('/pedidos', f"Estoque do pedido {ped['code']} já foi lançado.", request)

    itens_prod = db.todos(
        banco,
        "SELECT item_id, code, description, quantity FROM sales_order_items "
        "WHERE sales_order_id = %s AND item_type = 'PRODUCT' ORDER BY id",
        (oid,),
    )
    if not itens_prod:
        db.exe(banco, "UPDATE sales_orders SET stock_status = 'NOT_APPLICABLE' WHERE id = %s", (oid,))
        return W.ir('/pedidos', f"Pedido {ped['code']} não possui itens físicos (apenas serviços).", request)

    # 1ª passagem: valida saldo de TODOS os produtos antes de realizar qualquer baixa
    faltantes = _verificar_faltas_estoque(banco, itens_prod)
    if faltantes:
        _registrar_modal_falta_estoque(request, ped['code'], faltantes)
        primeiro = f"{faltantes[0]['code']}/{faltantes[0]['name']}"
        return W.ir(
            '/pedidos',
            f"Lançamento inválido por falta do item '{primeiro}' da lista",
            request,
        )

    # 2ª passagem: efetua baixa e grava stock_movements (OUT) com saldo e observação automática
    obs_venda = EST.observacao_venda(ped)
    for it in itens_prod:
        EST.registrar_movimento_estoque(
            banco,
            item_id=it['item_id'],
            user_id=u['id'],
            movement_type='OUT',
            valor=Decimal(str(it['quantity'])),
            notes=obs_venda,
            sales_order_id=oid,
        )

    db.exe(banco, "UPDATE sales_orders SET stock_status = 'LAUNCHED' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='LAUNCH_STOCK',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'items_count': len(itens_prod)},
    )
    return W.ir('/pedidos', f"Estoque do pedido {ped['code']} lançado com sucesso.", request)


@r.post('/{oid}/finalizar')
async def finalizar_pedido(request: Request, oid: int):
    """Opção 4 do dropdown: finaliza independentemente de quais lançamentos foram feitos."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT id, code, status FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)

    db.exe(banco, "UPDATE sales_orders SET status = 'FINALIZED' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='FINALIZE_SALES_ORDER',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'code': ped['code']},
    )
    return W.ir('/pedidos', f"Pedido {ped['code']} finalizado.", request)


@r.post('/{oid}/cancelar')
async def cancelar_pedido(request: Request, oid: int):
    """Opção 5 do dropdown: cancela o pedido e faz ROLLBACK completo de estoque e contas já lançados."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT * FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)

    estornos: list[str] = []

    # Rollback de estoque (devolve itens PRODUCT ao estoque + grava stock_movements ROLLBACK)
    if ped['stock_status'] == 'LAUNCHED':
        itens_prod = db.todos(
            banco,
            "SELECT item_id, quantity FROM sales_order_items WHERE sales_order_id = %s AND item_type = 'PRODUCT'",
            (oid,),
        )
        obs_est = EST.observacao_estorno(ped)
        for it in itens_prod:
            EST.registrar_movimento_estoque(
                banco,
                item_id=it['item_id'],
                user_id=u['id'],
                movement_type='ROLLBACK',
                valor=Decimal(str(it['quantity'])),
                notes=obs_est,
                sales_order_id=oid,
            )
        db.exe(banco, "UPDATE sales_orders SET stock_status = 'PENDING' WHERE id = %s", (oid,))
        estornos.append('estoque devolvido')

    # Rollback financeiro (cancela parcelas geradas em accounts_receivable)
    if ped['financial_status'] == 'LAUNCHED':
        db.exe(
            banco,
            "UPDATE accounts_receivable SET status = 'CANCELED' WHERE sales_order_id = %s AND status <> 'CANCELED'",
            (oid,),
        )
        db.exe(banco, "UPDATE sales_orders SET financial_status = 'PENDING' WHERE id = %s", (oid,))
        estornos.append('contas estornadas')

    db.exe(banco, "UPDATE sales_orders SET status = 'CANCELED' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='CANCEL_SALES_ORDER_ROLLBACK',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'code': ped['code'], 'rollbacks': estornos},
    )
    sufixo = f" ({', '.join(estornos)})" if estornos else ''
    return W.ir('/pedidos', f"Pedido {ped['code']} cancelado{sufixo}.", request)


@r.post('/{oid}/reabrir')
async def reabrir_pedido(request: Request, oid: int):
    """Opção 6 do dropdown ('Em aberto'): só disponível quando FINALIZED ou CANCELED."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT id, code, status FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)
    if ped['status'] not in ('FINALIZED', 'CANCELED'):
        return W.ir('/pedidos', f"Pedido {ped['code']} já está em aberto.", request)

    db.exe(banco, "UPDATE sales_orders SET status = 'OPEN' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='REOPEN_SALES_ORDER',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'code': ped['code'], 'previous_status': ped['status']},
    )
    return W.ir('/pedidos', f"Pedido {ped['code']} reaberto ('Em aberto').", request)
