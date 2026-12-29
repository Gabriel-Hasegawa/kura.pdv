"""Cadastro de Clientes PF e PJ (módulo básico — sempre ativo).

Inclui proteção do registro padrão "Consumidor Final" (is_system_default = TRUE)
e filtros obrigatórios por código específico, nome e data.
"""
from __future__ import annotations

import secrets
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from psycopg.errors import UniqueViolation
from . import db, sequencia as SEQ, web as W

r = APIRouter(prefix='/_pdv/clientes')


@r.get('/buscar')
def buscar_clientes_api(request: Request, q: str = ''):
    """Busca rápida em tempo real por Nome ou CPF/CNPJ (usada no autocomplete de Propostas e Pedidos)."""
    W.exige(request, 'acessar_pdv')
    inst = request.state.instancia
    termo = (q or '').strip()[:120]
    digitos = ''.join(c for c in termo if c.isdigit())

    if not termo:
        rows = db.todos(
            inst['banco'],
            'SELECT id, code, person_type, name, document, email, phone, is_system_default '
            'FROM customers WHERE deleted_at IS NULL '
            'ORDER BY is_system_default DESC, name ASC LIMIT 15',
        )
    elif digitos:
        rows = db.todos(
            inst['banco'],
            "SELECT id, code, person_type, name, document, email, phone, is_system_default "
            "FROM customers WHERE deleted_at IS NULL "
            "AND (name ILIKE %s OR regexp_replace(coalesce(document, ''), '\\D', '', 'g') LIKE %s) "
            "ORDER BY is_system_default DESC, name ASC LIMIT 15",
            (f'%{termo}%', f'%{digitos}%'),
        )
    else:
        rows = db.todos(
            inst['banco'],
            'SELECT id, code, person_type, name, document, email, phone, is_system_default '
            'FROM customers WHERE deleted_at IS NULL AND name ILIKE %s '
            'ORDER BY is_system_default DESC, name ASC LIMIT 15',
            (f'%{termo}%',),
        )

    return JSONResponse({'clientes': [dict(x) for x in rows]})


def obter_consumidor_final(banco: str) -> dict | None:
    return db.um(
        banco,
        'SELECT id, code, name FROM customers WHERE is_system_default = TRUE AND deleted_at IS NULL LIMIT 1',
    )


def _gerar_codigo_cliente(banco: str) -> str:
    return SEQ.proximo_codigo(banco, 'customers')


def _formatar_documento(person_type: str, raw: str) -> str | None:
    d = ''.join(c for c in (raw or '') if c.isdigit())
    if not d:
        return None
    if person_type == 'PF':
        if len(d) != 11:
            raise ValueError('CPF inválido: informe exatamente 11 dígitos (000.000.000-00).')
        return f'{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}'
    if len(d) != 14:
        raise ValueError('CNPJ inválido: informe exatamente 14 dígitos (00.000.000/0000-00).')
    return f'{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}'


def _formatar_telefone(raw: str) -> str | None:
    d = ''.join(c for c in (raw or '') if c.isdigit())[:11]
    if not d:
        return None
    if len(d) == 11:
        return f'({d[:2]}) {d[2:7]}-{d[7:]}'
    if len(d) == 10:
        return f'({d[:2]}) {d[2:6]}-{d[6:]}'
    return raw.strip()[:30]


@r.get('', response_class=HTMLResponse)
def listar_clientes(request: Request, codigo: str = '', nome: str = '', data: str = '', pagina: int = 1):
    u = W.exige(request, 'acessar_pdv')
    inst = request.state.instancia
    pag = W.normalizar_pagina(pagina)
    offset = (pag - 1) * W.POR_PAGINA

    clausulas = ['deleted_at IS NULL']
    params: list = []
    if codigo.strip():
        clausulas.append('lower(code) = lower(%s)')
        params.append(codigo.strip()[:30])
    if nome.strip():
        clausulas.append('name ILIKE %s')
        params.append(f'%{nome.strip()[:120]}%')
    if data.strip():
        clausulas.append('created_at::date = %s::date')
        params.append(data.strip()[:10])

    query = (
        'SELECT id, code, person_type, name, document, email, phone, is_system_default, created_at '
        'FROM customers WHERE ' + ' AND '.join(clausulas) + ' '
        'ORDER BY is_system_default DESC, id DESC LIMIT 31 OFFSET %s'
    )
    params.append(offset)
    rows = db.todos(inst['banco'], query, tuple(params))
    clientes, paginacao = W.montar_paginacao(request, rows, pagina=pag)

    return W.templates.TemplateResponse(
        request,
        'pdv/clientes.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/clientes',
            clientes=clientes,
            paginacao=paginacao,
            filtro_codigo=codigo,
            filtro_nome=nome,
            filtro_data=data,
        ),
    )


@r.post('')
async def criar_cliente(request: Request):
    u = W.exige(request, 'acessar_pdv')
    f = await W.ler_form(request)
    inst = request.state.instancia

    person_type = f.get('person_type', 'PF').upper()
    if person_type not in ('PF', 'PJ'):
        return W.ir('/clientes', 'Tipo de pessoa inválido (use PF ou PJ).', request)

    name = f.get('name', '').strip()
    if not name:
        return W.ir('/clientes', 'Informe o nome ou razão social do cliente.', request)

    code_informado = f.get('code', '').strip()[:30]
    if code_informado and SEQ.codigo_em_uso(inst['banco'], 'customers', code_informado):
        return W.ir(
            '/clientes',
            f'O código "{code_informado}" já está em uso. Escolha outro ou deixe em branco para gerar automaticamente.',
            request,
        )
    code = code_informado or _gerar_codigo_cliente(inst['banco'])
    try:
        document = _formatar_documento(person_type, f.get('document', ''))
    except ValueError as e:
        return W.ir('/clientes', str(e), request)
    email = f.get('email', '').strip().lower()[:150] or None
    phone = _formatar_telefone(f.get('phone', ''))

    try:
        novo = db.exe(
            inst['banco'],
            'INSERT INTO customers (code, person_type, name, document, email, phone, is_system_default) '
            'VALUES (%s, %s, %s, %s, %s, %s, FALSE) RETURNING id, code, name',
            (code, person_type, name[:180], document, email, phone),
        )
    except UniqueViolation:
        return W.ir('/clientes', f'O código "{code}" já foi utilizado por outro cliente. Tente novamente.', request)
    W.auditar(
        request,
        action='CREATE_CUSTOMER',
        target_table='customers',
        target_id=novo['id'],
        requested_by_user_id=u['id'],
        details={'code': novo['code'], 'name': novo['name'], 'person_type': person_type},
    )
    return W.ir('/clientes', f"Cliente {novo['name']} ({novo['code']}) cadastrado com sucesso.", request)


@r.post('/{cid}/editar')
async def editar_cliente(request: Request, cid: int):
    u = W.exige(request, 'acessar_pdv')
    f = await W.ler_form(request)
    inst = request.state.instancia

    atual = db.um(
        inst['banco'],
        'SELECT id, name, is_system_default FROM customers WHERE id = %s AND deleted_at IS NULL',
        (cid,),
    )
    if not atual:
        return W.ir('/clientes', 'Cliente não encontrado.', request)
    if atual.get('is_system_default'):
        return W.ir('/clientes', 'O cliente padrão "Consumidor Final" é protegido pelo sistema.', request)

    person_type = f.get('person_type', 'PF').upper()
    if person_type not in ('PF', 'PJ'):
        return W.ir('/clientes', 'Tipo de pessoa inválido.', request)
    name = f.get('name', '').strip()
    if not name:
        return W.ir('/clientes', 'O nome do cliente é obrigatório.', request)

    db.exe(
        inst['banco'],
        'UPDATE customers SET person_type = %s, name = %s, document = %s, email = %s, phone = %s '
        'WHERE id = %s AND is_system_default = FALSE AND deleted_at IS NULL',
        (
            person_type,
            name[:180],
            f.get('document', '').strip()[:20] or None,
            f.get('email', '').strip().lower()[:150] or None,
            f.get('phone', '').strip()[:30] or None,
            cid,
        ),
    )
    W.auditar(
        request,
        action='UPDATE_CUSTOMER',
        target_table='customers',
        target_id=cid,
        requested_by_user_id=u['id'],
        details={'name': name[:180]},
    )
    return W.ir('/clientes', f'Cliente {name} atualizado.', request)
