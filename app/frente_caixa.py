"""Frente de Caixa / PDV Balcão (módulo opcional `frente_caixa`, Seção 4.4).

Regras:
  - Permite adicionar itens rapidamente e vincular cliente (não obrigatório -> puxa "Consumidor Final").
  - Exibe lista de itens à direita com valor final da compra e quantidade de itens.
  - Ao finalizar, cria Pedido de Venda com origin='POS_COUNTER' (tag "Frente de Caixa")
    e payment_type='CASH' (À vista), redirecionando diretamente para Pedidos de Venda.
"""
from __future__ import annotations

import secrets
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import clientes as CLI, db, financeiro_motor as FM, propostas as PRP, sequencia as SEQ, web as W

r = APIRouter(prefix='/_pdv/frente-caixa')


@r.get('', response_class=HTMLResponse)
def frente_caixa_get(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'frente_caixa', u)
    inst = request.state.instancia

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
    return W.templates.TemplateResponse(
        request,
        'pdv/frente_caixa.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/frente-caixa',
            clientes=lista_clientes,
            catalogo=lista_itens,
        ),
    )


@r.post('/finalizar')
async def finalizar_balcao(request: Request):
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
            'CASH',  # Pagamento padrão À vista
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
