"""Cadastro de Clientes PF e PJ (módulo básico — sempre ativo).

Inclui proteção do registro padrão "Consumidor Final" (is_system_default = TRUE)
e filtros obrigatórios por código específico, nome e data.
"""
from __future__ import annotations

import secrets
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import db, web as W

r = APIRouter(prefix='/_pdv/clientes')


def obter_consumidor_final(banco: str) -> dict | None:
    return db.um(
        banco,
        'SELECT id, code, name FROM customers WHERE is_system_default = TRUE AND deleted_at IS NULL LIMIT 1',
    )


def _gerar_codigo_cliente() -> str:
    return 'CLI-' + secrets.token_hex(3).upper()


@r.get('', response_class=HTMLResponse)
def listar_clientes(request: Request, codigo: str = '', nome: str = '', data: str = ''):
    u = W.exige(request, 'acessar_pdv')
    inst = request.state.instancia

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
        'ORDER BY is_system_default DESC, id DESC LIMIT 200'
    )
    clientes = db.todos(inst['banco'], query, tuple(params))

    return W.templates.TemplateResponse(
        request,
        'pdv/clientes.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/clientes',
            clientes=clientes,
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

    code = (f.get('code', '').strip().upper() or _gerar_codigo_cliente())[:30]
    document = f.get('document', '').strip()[:20] or None
    email = f.get('email', '').strip().lower()[:150] or None
    phone = f.get('phone', '').strip()[:30] or None

    novo = db.exe(
        inst['banco'],
        'INSERT INTO customers (code, person_type, name, document, email, phone, is_system_default) '
        'VALUES (%s, %s, %s, %s, %s, %s, FALSE) RETURNING id, code, name',
        (code, person_type, name[:180], document, email, phone),
    )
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
