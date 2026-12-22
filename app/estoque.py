"""Controle de Estoque — Entradas, Saídas e Estornos por Data (Seção 4.6).

Módulo opcional `produtos_estoque` (protegido por check_module_access).
Filtros obrigatórios: código específico, nome e data.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import db, web as W

r = APIRouter(prefix='/_pdv/estoque')


@r.get('', response_class=HTMLResponse)
def listar_movimentacoes(request: Request, codigo: str = '', nome: str = '', data: str = ''):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'produtos_estoque', u)
    inst = request.state.instancia

    clausulas = ['1 = 1']
    params: list = []
    if codigo.strip():
        clausulas.append('lower(i.code) = lower(%s)')
        params.append(codigo.strip()[:50])
    if nome.strip():
        clausulas.append('i.name ILIKE %s')
        params.append(f'%{nome.strip()[:120]}%')
    if data.strip():
        clausulas.append('m.created_at::date = %s::date')
        params.append(data.strip()[:10])

    query = (
        'SELECT m.id, m.item_id, i.code AS item_code, i.name AS item_name, '
        'm.sales_order_id, o.code AS order_code, u.name AS user_name, '
        'm.movement_type, m.quantity, m.created_at '
        'FROM stock_movements m '
        'JOIN catalog_items i ON i.id = m.item_id '
        'JOIN users u ON u.id = m.user_id '
        'LEFT JOIN sales_orders o ON o.id = m.sales_order_id '
        'WHERE ' + ' AND '.join(clausulas) + ' '
        'ORDER BY m.created_at DESC, m.id DESC LIMIT 250'
    )
    movs = db.todos(inst['banco'], query, tuple(params))
    produtos = db.todos(
        inst['banco'],
        "SELECT id, code, name, stock_quantity FROM catalog_items "
        "WHERE type = 'PRODUCT' AND deleted_at IS NULL ORDER BY name",
    )
    return W.templates.TemplateResponse(
        request,
        'pdv/estoque.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/estoque',
            movimentacoes=movs,
            produtos=produtos,
            filtro_codigo=codigo,
            filtro_nome=nome,
            filtro_data=data,
        ),
    )


@r.post('/entrada')
async def registrar_entrada(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'produtos_estoque', u)
    f = await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    item_id_raw = f.get('item_id', '').strip()
    if not item_id_raw.isdigit():
        return W.ir('/estoque', 'Selecione um produto válido.', request)
    item_id = int(item_id_raw)
    try:
        qty = Decimal(f.get('quantity', '0').replace(',', '.'))
    except InvalidOperation:
        qty = Decimal('0')
    if qty <= 0:
        return W.ir('/estoque', 'Informe uma quantidade maior que zero.', request)

    prod = db.um(
        banco,
        "SELECT id, code, name FROM catalog_items WHERE id = %s AND type = 'PRODUCT' AND deleted_at IS NULL",
        (item_id,),
    )
    if not prod:
        return W.ir('/estoque', 'Produto não encontrado (serviços não movimentam estoque físico).', request)

    db.exe(banco, 'UPDATE catalog_items SET stock_quantity = stock_quantity + %s WHERE id = %s', (qty, item_id))
    db.exe(
        banco,
        "INSERT INTO stock_movements (item_id, sales_order_id, user_id, movement_type, quantity) "
        "VALUES (%s, NULL, %s, 'IN', %s)",
        (item_id, u['id'], qty),
    )
    W.auditar(
        request,
        action='STOCK_IN',
        target_table='catalog_items',
        target_id=item_id,
        requested_by_user_id=u['id'],
        details={'quantity': str(qty)},
    )
    return W.ir('/estoque', f"Entrada de {qty} unidade(s) registrada para {prod['name']}.", request)
