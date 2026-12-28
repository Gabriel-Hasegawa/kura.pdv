"""Proposta Comercial / Orçamento (módulo opcional `proposta_comercial`, Seção 4.3).

Regras:
  - NÃO movimenta estoque e NÃO gera contas.
  - Cliente previamente cadastrado ou puxa automaticamente "Consumidor Final".
  - 2 áreas de escrita obrigatórias: Descrição do orçamento (pública) e Descrição interna (privada).
  - Conversão direta em Pedido de Venda herdando cliente, itens, totais e ambas as descrições.
"""
from __future__ import annotations

import json
import secrets
from decimal import Decimal
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from psycopg.types.json import Jsonb
from . import clientes as CLI, db, financeiro_motor as FM, sequencia as SEQ, web as W

r = APIRouter(prefix='/_pdv/propostas')


def _moeda_br_para_str(val: str) -> str:
    s = (val or '0').strip().replace('R$', '').replace(' ', '')
    if ',' in s and '.' in s:
        s = s.replace('.', '').replace(',', '.')
    elif ',' in s:
        s = s.replace(',', '.')
    return s or '0'


def _codigo_proposta(banco: str) -> str:
    return SEQ.proximo_codigo(banco, 'proposals')


def _codigo_pedido(banco: str) -> str:
    return SEQ.proximo_codigo(banco, 'sales_orders')


def _parse_itens_form(banco: str, itens_json: str) -> list[dict]:
    """Lê lista de itens em JSON enviada pela grade e valida contra catalog_items."""
    try:
        raw_list = json.loads(itens_json or '[]')
    except json.JSONDecodeError:
        raise ValueError('Lista de itens inválida.')
    if not isinstance(raw_list, list) or not raw_list:
        raise ValueError('Adicione ao menos um produto ou serviço.')

    normalizados: list[dict] = []
    for raw in raw_list:
        item_id = int(raw.get('item_id') or 0)
        cat = db.um(
            banco,
            'SELECT id, code, type, name, sale_price FROM catalog_items WHERE id = %s AND deleted_at IS NULL',
            (item_id,),
        )
        if not cat:
            raise ValueError(f'Item #{item_id} não encontrado no catálogo.')
        norm = FM.normalizar_item({
            'item_id': cat['id'],
            'item_type': cat['type'],
            'description': raw.get('description') or cat['name'],
            'code': raw.get('code') or cat['code'],
            'quantity': raw.get('quantity', 1),
            'unit_price': raw.get('unit_price', cat['sale_price']),
        })
        normalizados.append(norm)
    return normalizados


@r.get('', response_class=HTMLResponse)
def listar_propostas(request: Request, codigo: str = '', nome: str = '', data: str = '', pagina: int = 1):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'proposta_comercial', u)
    inst = request.state.instancia
    pag = W.normalizar_pagina(pagina)
    offset = (pag - 1) * W.POR_PAGINA

    clausulas = ['p.deleted_at IS NULL']
    params: list = []
    if codigo.strip():
        clausulas.append('lower(p.code) = lower(%s)')
        params.append(codigo.strip()[:30])
    if nome.strip():
        clausulas.append('c.name ILIKE %s')
        params.append(f'%{nome.strip()[:120]}%')
    if data.strip():
        clausulas.append('p.created_at::date = %s::date')
        params.append(data.strip()[:10])

    query = (
        'SELECT p.id, p.code, p.customer_id, c.name AS customer_name, p.public_description, '
        'p.internal_notes, p.discount_amount, p.other_expenses, p.items_total, p.total_amount, '
        'p.status, p.created_at '
        'FROM proposals p '
        'JOIN customers c ON c.id = p.customer_id '
        'WHERE ' + ' AND '.join(clausulas) + ' '
        'ORDER BY p.id DESC LIMIT 31 OFFSET %s'
    )
    params.append(offset)
    rows = db.todos(inst['banco'], query, tuple(params))
    propostas, paginacao = W.montar_paginacao(request, rows, pagina=pag)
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
        'pdv/propostas.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/propostas',
            propostas=propostas,
            paginacao=paginacao,
            clientes=lista_clientes,
            catalogo=lista_itens,
            filtro_codigo=codigo,
            filtro_nome=nome,
            filtro_data=data,
        ),
    )


@r.post('')
async def criar_proposta(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'proposta_comercial', u)
    f = await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    public_description = f.get('public_description', '').strip()
    internal_notes = f.get('internal_notes', '').strip()
    if not public_description or not internal_notes:
        return W.ir(
            '/propostas',
            'Preencha as duas áreas obrigatórias: Descrição do orçamento (pública) e Descrição interna (privada).',
            request,
        )

    cid_raw = f.get('customer_id', '').strip()
    if cid_raw.isdigit():
        cid = int(cid_raw)
    else:
        cf = CLI.obter_consumidor_final(banco)
        if not cf:
            return W.ir('/propostas', 'Cliente padrão "Consumidor Final" não encontrado.', request)
        cid = cf['id']

    try:
        itens = _parse_itens_form(banco, f.get('itens_json', '[]'))
        totais = FM.calcular_totais(
            itens,
            descontos=_moeda_br_para_str(f.get('discount_amount', '0')),
            outras_despesas=_moeda_br_para_str(f.get('other_expenses', '0')),
        )
    except ValueError as e:
        return W.ir('/propostas', str(e), request)

    code = _codigo_proposta(banco)
    prop = db.exe(
        banco,
        'INSERT INTO proposals '
        '(code, customer_id, user_id, public_description, internal_notes, '
        ' discount_amount, other_expenses, items_total, total_amount, status) '
        'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, code',
        (
            code,
            cid,
            u['id'],
            public_description,
            internal_notes,
            totais.descontos,
            totais.outras_despesas,
            totais.total_itens,
            totais.total_venda,
            'OPEN',
        ),
    )
    for it in itens:
        db.exe(
            banco,
            'INSERT INTO proposal_items '
            '(proposal_id, item_id, item_type, description, code, quantity, unit_price, total_price) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
            (
                prop['id'],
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
        action='CREATE_PROPOSAL',
        target_table='proposals',
        target_id=prop['id'],
        requested_by_user_id=u['id'],
        details={'code': prop['code'], 'total_amount': str(totais.total_venda)},
    )
    return W.ir('/propostas', f"Proposta {prop['code']} criada (sem baixa de estoque nem contas).", request)


@r.post('/{pid}/converter')
async def converter_em_pedido(request: Request, pid: int):
    """Converte a Proposta Comercial diretamente em um Pedido de Venda herdando todos os dados."""
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'proposta_comercial', u)
    await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    prop = db.um(
        banco,
        'SELECT * FROM proposals WHERE id = %s AND deleted_at IS NULL',
        (pid,),
    )
    if not prop:
        return W.ir('/propostas', 'Proposta não encontrada.', request)
    if prop['status'] != 'OPEN':
        return W.ir('/propostas', f"Proposta {prop['code']} já está com status {prop['status']}.", request)

    itens = db.todos(
        banco,
        'SELECT item_id, item_type, description, code, quantity, unit_price, total_price '
        'FROM proposal_items WHERE proposal_id = %s ORDER BY id',
        (pid,),
    )
    tem_produto = any(i['item_type'] == 'PRODUCT' for i in itens)
    stock_status = 'PENDING' if tem_produto else 'NOT_APPLICABLE'

    ped = db.exe(
        banco,
        'INSERT INTO sales_orders '
        '(code, origin, proposal_id, customer_id, user_id, public_description, internal_notes, '
        ' payment_type, planned_payments, discount_amount, other_expenses, items_total, total_amount, '
        ' status, financial_status, stock_status, fiscal_status) '
        'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, code',
        (
            _codigo_pedido(banco),
            'PROPOSAL',
            prop['id'],
            prop['customer_id'],
            u['id'],
            prop['public_description'],
            prop['internal_notes'],
            None,
            Jsonb(prop.get('planned_payments') or []),
            prop['discount_amount'],
            prop['other_expenses'],
            prop['items_total'],
            prop['total_amount'],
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

    db.exe(banco, "UPDATE proposals SET status = 'CONVERTED' WHERE id = %s", (pid,))
    W.auditar(
        request,
        action='CONVERT_PROPOSAL_TO_ORDER',
        target_table='sales_orders',
        target_id=ped['id'],
        requested_by_user_id=u['id'],
        details={'proposal_id': pid, 'order_code': ped['code']},
    )
    return W.ir('/pedidos', f"Proposta {prop['code']} convertida no Pedido de Venda {ped['code']}.", request)


@r.get('/{pid}/dados')
def obter_dados_proposta(request: Request, pid: int):
    """Retorna os dados completos da proposta em JSON para preencher o modal de edição."""
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'proposta_comercial', u)
    banco = request.state.instancia['banco']
    prop = db.um(
        banco,
        'SELECT p.*, c.name AS customer_name FROM proposals p '
        'JOIN customers c ON c.id = p.customer_id WHERE p.id = %s AND p.deleted_at IS NULL',
        (pid,),
    )
    if not prop:
        raise HTTPException(404, 'Proposta não encontrada.')
    itens = db.todos(
        banco,
        'SELECT item_id, item_type, description, code, quantity, unit_price, total_price '
        'FROM proposal_items WHERE proposal_id = %s ORDER BY id',
        (pid,),
    )
    return JSONResponse({
        'id': prop['id'],
        'code': prop['code'],
        'customer_id': prop['customer_id'],
        'customer_name': prop['customer_name'],
        'public_description': prop.get('public_description') or '',
        'internal_notes': prop.get('internal_notes') or '',
        'discount_amount': float(prop.get('discount_amount') or 0),
        'other_expenses': float(prop.get('other_expenses') or 0),
        'planned_payments': prop.get('planned_payments') or [],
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


@r.post('/{pid}/editar')
async def editar_proposta(request: Request, pid: int):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'proposta_comercial', u)
    f = await W.ler_form(request)
    banco = request.state.instancia['banco']

    prop = db.um(banco, 'SELECT id, code, status FROM proposals WHERE id = %s AND deleted_at IS NULL', (pid,))
    if not prop or prop['status'] != 'OPEN':
        return W.ir('/propostas', 'Apenas propostas em aberto podem ser editadas.', request)

    public_description = f.get('public_description', '').strip()
    internal_notes = f.get('internal_notes', '').strip()
    if not public_description or not internal_notes:
        return W.ir('/propostas', 'Preencha as duas descrições obrigatórias (pública e interna).', request)

    cid_raw = f.get('customer_id', '').strip()
    cid = int(cid_raw) if cid_raw.isdigit() else (CLI.obter_consumidor_final(banco) or {}).get('id')
    try:
        itens = _parse_itens_form(banco, f.get('itens_json', '[]'))
        totais = FM.calcular_totais(
            itens,
            descontos=_moeda_br_para_str(f.get('discount_amount', '0')),
            outras_despesas=_moeda_br_para_str(f.get('other_expenses', '0')),
        )
    except ValueError as e:
        return W.ir('/propostas', str(e), request)

    db.exe(
        banco,
        'UPDATE proposals SET customer_id = %s, public_description = %s, internal_notes = %s, '
        'discount_amount = %s, other_expenses = %s, items_total = %s, total_amount = %s '
        'WHERE id = %s',
        (
            cid, public_description, internal_notes,
            totais.descontos, totais.outras_despesas, totais.total_itens, totais.total_venda, pid,
        ),
    )
    db.exe(banco, 'DELETE FROM proposal_items WHERE proposal_id = %s', (pid,))
    for it in itens:
        db.exe(
            banco,
            'INSERT INTO proposal_items '
            '(proposal_id, item_id, item_type, description, code, quantity, unit_price, total_price) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
            (
                pid, it['item_id'], it['item_type'], it['description'], it['code'],
                it['quantity'], it['unit_price'], it['total_price'],
            ),
        )
    W.auditar(
        request,
        action='UPDATE_PROPOSAL',
        target_table='proposals',
        target_id=pid,
        requested_by_user_id=u['id'],
        details={'code': prop['code'], 'total_amount': str(totais.total_venda)},
    )
    return W.ir('/propostas', f"Proposta {prop['code']} atualizada.", request)
