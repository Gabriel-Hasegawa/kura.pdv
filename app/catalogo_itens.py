"""Catálogo Unificado de Produtos e Serviços (módulo opcional `produtos_estoque`).

Regras da Seção 4.1:
  - Dropdown inicial: Produto (PRODUCT) ou Serviço (SERVICE)
  - Produto: controle de quantidade (estoque) + NCM/CEST/CFOP/Origem opcionais no protótipo
    com ALERTA preventivo se NCM ou CEST forem deixados em branco
  - Serviço: sem movimentação de estoque físico + LC 116 / CNAE / ISS opcionais no protótipo
    com ALERTA preventivo se deixados em branco
  - Filtros obrigatórios: código específico, nome e data
"""
from __future__ import annotations

import secrets
from decimal import Decimal, InvalidOperation
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from psycopg.errors import UniqueViolation
from . import db, sequencia as SEQ, web as W

r = APIRouter(prefix='/_pdv/itens')


@r.get('/buscar')
def buscar_itens_api(request: Request, q: str = ''):
    """Busca rápida por código, nome/descrição ou GTIN (código de barras) para a grade estilo Bling."""
    W.exige(request, 'acessar_pdv')
    inst = request.state.instancia
    termo = (q or '').strip()[:120]

    if not termo:
        rows = db.todos(
            inst['banco'],
            'SELECT id, code, gtin, type, name, sale_price, stock_quantity '
            'FROM catalog_items WHERE deleted_at IS NULL ORDER BY name ASC LIMIT 20',
        )
    else:
        rows = db.todos(
            inst['banco'],
            'SELECT id, code, gtin, type, name, sale_price, stock_quantity '
            'FROM catalog_items WHERE deleted_at IS NULL '
            'AND (lower(code) = lower(%s) OR gtin = %s OR code ILIKE %s OR name ILIKE %s) '
            'ORDER BY (lower(code) = lower(%s) OR gtin = %s) DESC, name ASC LIMIT 20',
            (termo, termo, f'%{termo}%', f'%{termo}%', termo, termo),
        )

    itens = [
        {
            'id': x['id'],
            'code': x['code'],
            'gtin': x.get('gtin') or '',
            'type': x['type'],
            'name': x['name'],
            'sale_price': float(x['sale_price']),
            'stock_quantity': float(x['stock_quantity'] or 0),
        }
        for x in rows
    ]
    return JSONResponse({'itens': itens})


def _dec(val: str, padrao: str = '0') -> Decimal:
    s = (val or '').strip().replace('R$', '').replace(' ', '')
    if ',' in s and '.' in s:
        s = s.replace('.', '').replace(',', '.')
    elif ',' in s:
        s = s.replace(',', '.')
    try:
        return Decimal(s or padrao)
    except InvalidOperation:
        return Decimal(padrao)


def _gerar_codigo_item(banco: str) -> str:
    return SEQ.proximo_codigo(banco, 'catalog_items')


def _sincronizar_gtin(item_type: str, code: str, gtin_raw: str) -> str:
    """Se o usuário digitou um GTIN/EAN (8 a 14 dígitos) direto no campo Código,
    sincroniza automaticamente o campo gtin para o leitor de código de barras."""
    if item_type != 'PRODUCT':
        return ''
    gtin = ''.join(c for c in (gtin_raw or '') if c.isdigit())[:32]
    if not gtin and code.isdigit() and 8 <= len(code) <= 14:
        gtin = code
    return gtin


def alerta_fiscal_item(tipo: str, *, ncm: str, cest: str, service_code_lc116: str, cnae: str, iss_rate: str) -> str:
    """Retorna alerta preventivo caso os campos fiscais fiquem em branco no protótipo."""
    if tipo == 'PRODUCT':
        faltando = []
        if not ncm:
            faltando.append('NCM')
        if not cest:
            faltando.append('CEST')
        if faltando:
            return (
                f"Alerta fiscal: produto cadastrado sem {' e '.join(faltando)} "
                'para tributação em futura emissão de NF-e.'
            )
    elif tipo == 'SERVICE':
        faltando = []
        if not service_code_lc116:
            faltando.append('Código de Serviço (LC 116)')
        if not cnae:
            faltando.append('CNAE')
        if not iss_rate:
            faltando.append('Alíquota ISS')
        if faltando:
            return (
                f"Alerta fiscal: serviço cadastrado sem {', '.join(faltando)} "
                'para futura emissão de NFS-e.'
            )
    return ''


@r.get('', response_class=HTMLResponse)
def listar_itens(request: Request, codigo: str = '', nome: str = '', data: str = '', tipo: str = ''):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'produtos_estoque', u)
    inst = request.state.instancia

    clausulas = ['deleted_at IS NULL']
    params: list = []
    if codigo.strip():
        clausulas.append('(lower(code) = lower(%s) OR gtin = %s)')
        c_limpo = codigo.strip()[:50]
        params.extend([c_limpo, c_limpo])
    if nome.strip():
        clausulas.append('name ILIKE %s')
        params.append(f'%{nome.strip()[:120]}%')
    if data.strip():
        clausulas.append('created_at::date = %s::date')
        params.append(data.strip()[:10])
    if tipo.strip().upper() in ('PRODUCT', 'SERVICE'):
        clausulas.append('type = %s')
        params.append(tipo.strip().upper())

    query = (
        'SELECT id, code, type, name, sale_price, cost_price, stock_quantity, '
        'ncm, cest, cfop, origin, service_code_lc116, cnae, iss_rate, created_at '
        'FROM catalog_items WHERE ' + ' AND '.join(clausulas) + ' '
        'ORDER BY id DESC LIMIT 200'
    )
    itens = db.todos(inst['banco'], query, tuple(params))

    return W.templates.TemplateResponse(
        request,
        'pdv/itens.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/itens',
            itens=itens,
            filtro_codigo=codigo,
            filtro_nome=nome,
            filtro_data=data,
            filtro_tipo=tipo,
        ),
    )


@r.post('')
async def criar_item(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'produtos_estoque', u)
    f = await W.ler_form(request)
    inst = request.state.instancia

    item_type = f.get('type', 'PRODUCT').upper()
    if item_type not in ('PRODUCT', 'SERVICE'):
        return W.ir('/itens', 'Tipo inválido (selecione Produto ou Serviço).', request)

    name = f.get('name', '').strip()
    if not name:
        return W.ir('/itens', 'Informe o nome do produto ou serviço.', request)

    sale_price = _dec(f.get('sale_price', '0'))
    if sale_price < 0:
        return W.ir('/itens', 'O preço de venda não pode ser negativo.', request)
    cost_raw = f.get('cost_price', '').strip()
    cost_price = _dec(cost_raw) if cost_raw else None

    # Serviço não possui movimentação de estoque físico
    stock_quantity = _dec(f.get('stock_quantity', '0')) if item_type == 'PRODUCT' else Decimal('0')
    if stock_quantity < 0:
        return W.ir('/itens', 'A quantidade em estoque não pode ser negativa.', request)

    code_informado = f.get('code', '').strip()[:50]
    if code_informado and SEQ.codigo_em_uso(inst['banco'], 'catalog_items', code_informado):
        return W.ir(
            '/itens',
            f'O código "{code_informado}" já está em uso no catálogo. Informe outro ou deixe em branco para gerar automaticamente.',
            request,
        )
    code = code_informado or _gerar_codigo_item(inst['banco'])
    gtin = _sincronizar_gtin(item_type, code, f.get('gtin', ''))
    if gtin and SEQ.gtin_em_uso(inst['banco'], gtin):
        return W.ir('/itens', f'O código de barras GTIN/EAN "{gtin}" já está cadastrado em outro produto.', request)

    # Campos fiscais opcionais no protótipo
    ncm = f.get('ncm', '').strip()[:10] if item_type == 'PRODUCT' else ''
    cest = f.get('cest', '').strip()[:10] if item_type == 'PRODUCT' else ''
    cfop = f.get('cfop', '').strip()[:10] if item_type == 'PRODUCT' else ''
    origin = f.get('origin', '').strip()[:5] if item_type == 'PRODUCT' else ''

    lc116 = f.get('service_code_lc116', '').strip()[:15] if item_type == 'SERVICE' else ''
    cnae = f.get('cnae', '').strip()[:15] if item_type == 'SERVICE' else ''
    iss_raw = f.get('iss_rate', '').strip() if item_type == 'SERVICE' else ''
    iss_rate = _dec(iss_raw) if iss_raw else None

    try:
        novo = db.exe(
            inst['banco'],
            'INSERT INTO catalog_items '
            '(code, gtin, type, name, sale_price, cost_price, stock_quantity, '
            ' ncm, cest, cfop, origin, service_code_lc116, cnae, iss_rate) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) '
            'RETURNING id, code, name, type',
            (
                code,
                gtin or None,
                item_type,
                name[:180],
                sale_price,
                cost_price,
                stock_quantity,
                ncm or None,
                cest or None,
                cfop or None,
                origin or None,
                lc116 or None,
                cnae or None,
                iss_rate,
            ),
        )
    except UniqueViolation:
        return W.ir('/itens', f'Código "{code}" ou GTIN/EAN já cadastrado no sistema.', request)

    W.auditar(
        request,
        action='CREATE_CATALOG_ITEM',
        target_table='catalog_items',
        target_id=novo['id'],
        requested_by_user_id=u['id'],
        details={'code': novo['code'], 'type': novo['type'], 'name': novo['name']},
    )

    alerta = alerta_fiscal_item(
        item_type,
        ncm=ncm,
        cest=cest,
        service_code_lc116=lc116,
        cnae=cnae,
        iss_rate=iss_raw,
    )
    rotulo = 'Produto' if item_type == 'PRODUCT' else 'Serviço'
    msg = f"{rotulo} {novo['name']} ({novo['code']}) cadastrado."
    if alerta:
        msg = f'{msg} {alerta}'
    return W.ir('/itens', msg, request)


@r.post('/{iid}/editar')
async def editar_item(request: Request, iid: int):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'produtos_estoque', u)
    f = await W.ler_form(request)
    inst = request.state.instancia

    atual = db.um(inst['banco'], 'SELECT id, code FROM catalog_items WHERE id = %s AND deleted_at IS NULL', (iid,))
    if not atual:
        return W.ir('/itens', 'Item não encontrado.', request)

    item_type = f.get('type', 'PRODUCT').upper()
    if item_type not in ('PRODUCT', 'SERVICE'):
        return W.ir('/itens', 'Tipo inválido.', request)
    name = f.get('name', '').strip()
    if not name:
        return W.ir('/itens', 'Informe o nome do produto ou serviço.', request)
    sale_price = _dec(f.get('sale_price', '0'))
    if sale_price < 0:
        return W.ir('/itens', 'O preço de venda não pode ser negativo.', request)
    cost_raw = f.get('cost_price', '').strip()
    cost_price = _dec(cost_raw) if cost_raw else None
    stock_quantity = _dec(f.get('stock_quantity', '0')) if item_type == 'PRODUCT' else Decimal('0')
    code = (f.get('code', '').strip() or atual['code'])[:50]
    if SEQ.codigo_em_uso(inst['banco'], 'catalog_items', code, ignorar_id=iid):
        return W.ir('/itens', f'O código "{code}" já pertence a outro item do catálogo.', request)
    gtin = _sincronizar_gtin(item_type, code, f.get('gtin', ''))
    if gtin and SEQ.gtin_em_uso(inst['banco'], gtin, ignorar_id=iid):
        return W.ir('/itens', f'O código de barras GTIN/EAN "{gtin}" já pertence a outro produto.', request)

    ncm = f.get('ncm', '').strip()[:10] if item_type == 'PRODUCT' else ''
    cest = f.get('cest', '').strip()[:10] if item_type == 'PRODUCT' else ''
    cfop = f.get('cfop', '').strip()[:10] if item_type == 'PRODUCT' else ''
    origin = f.get('origin', '').strip()[:5] if item_type == 'PRODUCT' else ''
    lc116 = f.get('service_code_lc116', '').strip()[:15] if item_type == 'SERVICE' else ''
    cnae = f.get('cnae', '').strip()[:15] if item_type == 'SERVICE' else ''
    iss_raw = f.get('iss_rate', '').strip() if item_type == 'SERVICE' else ''
    iss_rate = _dec(iss_raw) if iss_raw else None

    try:
        db.exe(
            inst['banco'],
            'UPDATE catalog_items SET code = %s, gtin = %s, type = %s, name = %s, sale_price = %s, '
            'cost_price = %s, stock_quantity = %s, ncm = %s, cest = %s, cfop = %s, origin = %s, '
            'service_code_lc116 = %s, cnae = %s, iss_rate = %s '
            'WHERE id = %s AND deleted_at IS NULL',
            (
                code, gtin or None, item_type, name[:180], sale_price, cost_price, stock_quantity,
                ncm or None, cest or None, cfop or None, origin or None,
                lc116 or None, cnae or None, iss_rate, iid,
            ),
        )
    except UniqueViolation:
        return W.ir('/itens', f'Código "{code}" ou GTIN/EAN já está em uso por outro item.', request)
    W.auditar(
        request,
        action='UPDATE_CATALOG_ITEM',
        target_table='catalog_items',
        target_id=iid,
        requested_by_user_id=u['id'],
        details={'code': code, 'name': name[:180]},
    )
    return W.ir('/itens', f'Item {name} atualizado com sucesso.', request)
