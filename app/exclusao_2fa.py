"""Fluxo centralizado de Soft Delete com aprovação 2FA de SUPER_ADMIN (Seção 2.4).

Regras:
  - Whitelist estrita de tabelas elegíveis (zero risco de SQL Injection).
  - Protege o cliente padrão "Consumidor Final" (is_system_default = TRUE) contra qualquer exclusão.
  - OPERATOR NÃO pode excluir diretamente: precisa selecionar 1 SUPER_ADMIN ativo e fornecer o
    código TOTP (6 dígitos) válido desse SUPER_ADMIN.
  - Executa Soft Delete (deleted_at = NOW()) e grava registro imutável em `audit_logs`.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg import sql
from . import acesso as AC, db, web as W

r = APIRouter(prefix='/exclusao')

# Whitelist estrita: apenas estas tabelas operacionais suportam Soft Delete por este endpoint
TABELAS_SOFT_DELETE: dict[str, str] = {
    'customers': 'Cliente',
    'catalog_items': 'Produto / Serviço',
    'proposals': 'Proposta Comercial',
    'sales_orders': 'Pedido de Venda',
}


def listar_super_admins_ativos(banco: str) -> list[dict]:
    """Retorna todos os SUPER_ADMIN ativos e com 2FA/onboarding concluídos na instância."""
    return db.todos(
        banco,
        "SELECT id, name, email FROM users "
        "WHERE role = 'SUPER_ADMIN' AND is_active = TRUE "
        "AND totp_enabled = TRUE AND onboarding_completed = TRUE "
        "ORDER BY name",
    )


def executar_soft_delete(
    request: Request,
    *,
    user: dict,
    tabela: str,
    registro_id: int,
    super_admin_id: int | None = None,
    codigo_totp: str = '',
    motivo: str = '',
) -> dict:
    """Valida permissões/2FA, executa Soft Delete seguro e grava em `audit_logs`."""
    if tabela not in TABELAS_SOFT_DELETE:
        raise HTTPException(400, 'Tabela inválida para exclusão.')

    inst = request.state.instancia
    banco = inst['banco']
    tabela_id = sql.Identifier(tabela)

    # Verifica existência do registro (e se já não foi excluído)
    if tabela == 'customers':
        reg = db.um(banco, 'SELECT id, name, is_system_default, deleted_at FROM customers WHERE id = %s', (registro_id,))
        if not reg or reg.get('deleted_at') is not None:
            raise HTTPException(404, 'Registro não encontrado ou já excluído.')
        if reg.get('is_system_default'):
            raise HTTPException(403, 'O registro padrão "Consumidor Final" é protegido e não pode ser excluído.')
    else:
        q_sel = sql.SQL('SELECT id, deleted_at FROM {} WHERE id = %s').format(tabela_id)
        reg = db.um(banco, q_sel, (registro_id,))
        if not reg or reg.get('deleted_at') is not None:
            raise HTTPException(404, 'Registro não encontrado ou já excluído.')

    approved_by_id: int | None = None
    approved_by_name: str | None = None

    if user['role'] == 'OPERATOR':
        if not super_admin_id or not codigo_totp:
            raise HTTPException(
                403,
                'Operadores precisam selecionar um SUPER_ADMIN ativo e informar o código 2FA (TOTP) para excluir.',
            )
        sa, erro = AC.validar_totp_super_admin(banco, int(super_admin_id), codigo_totp)
        if erro or not sa:
            raise HTTPException(403, erro or 'Aprovação 2FA do Super Admin inválida.')
        approved_by_id = sa['id']
        approved_by_name = sa['name']
    elif user['role'] in ('SUPER_ADMIN', 'DEVELOPER'):
        approved_by_id = user['id'] if user['role'] == 'SUPER_ADMIN' else None
        approved_by_name = user['name']
    else:
        raise HTTPException(403, 'Perfil sem permissão para exclusão.')

    q_upd = sql.SQL('UPDATE {} SET deleted_at = NOW() WHERE id = %s AND deleted_at IS NULL RETURNING id').format(tabela_id)
    atualizado = db.exe(banco, q_upd, (registro_id,))
    if not atualizado:
        raise HTTPException(404, 'Registro não encontrado ou já excluído.')

    W.auditar(
        request,
        action='SOFT_DELETE',
        target_table=tabela,
        target_id=registro_id,
        requested_by_user_id=user['id'],
        approved_by_super_admin_id=approved_by_id,
        details={
            'entity': TABELAS_SOFT_DELETE[tabela],
            'requested_by_role': user['role'],
            'approved_by_name': approved_by_name,
            'motivo': (motivo or '').strip()[:300],
        },
    )
    return {
        'ok': True,
        'tabela': tabela,
        'id': registro_id,
        'approved_by_super_admin_id': approved_by_id,
    }


@r.get('/super-admins')
def api_super_admins(request: Request):
    """Lista os SUPER_ADMIN ativos com 2FA para popular o modal de aprovação de exclusão."""
    W.exige(request, 'acessar_pdv')
    inst = request.state.instancia
    return JSONResponse({'super_admins': listar_super_admins_ativos(inst['banco'])})


@r.post('/{tabela}/{registro_id}')
async def post_excluir(request: Request, tabela: str, registro_id: int):
    u = W.exige(request, 'acessar_pdv')
    f = await W.ler_form(request)
    sa_raw = f.get('super_admin_id', '')
    sa_id = int(sa_raw) if sa_raw.isdigit() else None
    resultado = executar_soft_delete(
        request,
        user=u,
        tabela=tabela,
        registro_id=registro_id,
        super_admin_id=sa_id,
        codigo_totp=f.get('codigo_totp', ''),
        motivo=f.get('motivo', ''),
    )
    volta = f.get('volta', '')
    if volta and volta.startswith('/') and not volta.startswith('//'):
        return W.ir(volta, f'{TABELAS_SOFT_DELETE[tabela]} #{registro_id} excluído com sucesso.', request)
    return JSONResponse(resultado)
