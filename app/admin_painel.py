"""Painel administrativo `admin.<dominio>` (apenas DEVELOPER e SUPER_ADMIN).

Funcionalidades:
  - Visão geral com contador de usuários ativos vs `max_users` (excluindo DEVELOPER)
  - Gestão completa de usuários: criar com convite, alterar cargo, ativar/desativar, reenviar convite
  - Visualização de `audit_logs` com filtros parametrizados por ação, tabela e período
  - Imutabilidade: NÃO expõe rotas para alterar `navbar_posicao` ou `max_users`
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import convites as CV, db, email_saida as EM, web as W
from .exclusao_2fa import TABELAS_SOFT_DELETE
from .security import hash_token_convite

r = APIRouter(prefix='/_admin')


def _contar_super_admins_ativos(banco: str) -> int:
    row = db.um(
        banco,
        "SELECT count(*) AS n FROM users WHERE role = 'SUPER_ADMIN' AND is_active = TRUE",
    )
    return int(row['n']) if row else 0


@r.get('/', response_class=HTMLResponse)
def admin_home(request: Request):
    u = W.exige(request, 'acessar_admin', exigir_admin_area=True)
    inst = request.state.instancia
    ativos = CV.contar_usuarios_ativos(inst['banco'])
    ultimos_logs = db.todos(
        inst['banco'],
        'SELECT id, action, target_table, target_id, requested_by_user_id, '
        'approved_by_super_admin_id, ip_address, created_at '
        'FROM audit_logs ORDER BY id DESC LIMIT 10',
    )
    return W.templates.TemplateResponse(
        request,
        'admin/home.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/',
            usuarios_ativos=ativos,
            max_users=inst['max_users'],
            ultimos_logs=ultimos_logs,
        ),
    )


@r.get('/usuarios', response_class=HTMLResponse)
def listar_usuarios(request: Request, pagina: int = 1):
    u = W.exige(request, 'gerenciar_usuarios', exigir_admin_area=True)
    inst = request.state.instancia
    pag = W.normalizar_pagina(pagina)
    offset = (pag - 1) * W.POR_PAGINA
    rows = db.todos(
        inst['banco'],
        'SELECT id, name, cpf, email, role, onboarding_completed, totp_enabled, is_active, created_at '
        'FROM users ORDER BY id LIMIT 31 OFFSET %s',
        (offset,),
    )
    lista, paginacao = W.montar_paginacao(request, rows, pagina=pag)
    ativos = CV.contar_usuarios_ativos(inst['banco'])
    return W.templates.TemplateResponse(
        request,
        'admin/usuarios.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/usuarios',
            usuarios=lista,
            paginacao=paginacao,
            usuarios_ativos=ativos,
            max_users=inst['max_users'],
        ),
    )


@r.post('/usuarios')
async def criar_usuario(request: Request):
    u = W.exige(request, 'gerenciar_usuarios', exigir_admin_area=True)
    f = await W.ler_form(request)
    inst = request.state.instancia
    role = f.get('role', 'OPERATOR')
    if role == 'DEVELOPER' and u['role'] != 'DEVELOPER':
        return W.ir('/usuarios', 'Apenas DEVELOPER pode criar outro DEVELOPER.', request)
    try:
        novo, _, _, msg_envio = CV.criar_usuario_com_convite(
            inst['banco'],
            name=f.get('name', ''),
            cpf=f.get('cpf', ''),
            email=f.get('email', ''),
            role=role,
            dominio_acesso=inst['dominio_pdv'] if role == 'OPERATOR' else inst['dominio_admin'],
            empresa_nome=inst['nome'],
            max_users=inst['max_users'],
            ignorar_limite=(u['role'] == 'DEVELOPER' and role == 'DEVELOPER'),
        )
        W.auditar(
            request,
            action='CREATE_USER_INVITE',
            target_table='users',
            target_id=novo['id'],
            requested_by_user_id=u['id'],
            details={'email': novo['email'], 'role': novo['role']},
        )
        return W.ir('/usuarios', f"Usuário {novo['name']} criado. {msg_envio}", request)
    except (ValueError, PermissionError) as e:
        return W.ir('/usuarios', str(e), request)


@r.post('/usuarios/{uid}/cargo')
async def alterar_cargo(request: Request, uid: int):
    u = W.exige(request, 'gerenciar_usuarios', exigir_admin_area=True)
    f = await W.ler_form(request)
    inst = request.state.instancia
    novo_role = f.get('role', '')
    if novo_role not in ('SUPER_ADMIN', 'OPERATOR', 'DEVELOPER'):
        return W.ir('/usuarios', 'Cargo inválido.', request)
    if novo_role == 'DEVELOPER' and u['role'] != 'DEVELOPER':
        return W.ir('/usuarios', 'Apenas DEVELOPER pode atribuir o perfil DEVELOPER.', request)

    alvo = db.um(inst['banco'], 'SELECT id, name, role, is_active FROM users WHERE id = %s', (uid,))
    if not alvo:
        return W.ir('/usuarios', 'Usuário não encontrado.', request)
    if alvo['role'] == 'DEVELOPER' and u['role'] != 'DEVELOPER':
        return W.ir('/usuarios', 'Você não tem permissão para alterar um usuário DEVELOPER.', request)
    if alvo['role'] == 'SUPER_ADMIN' and novo_role != 'SUPER_ADMIN' and _contar_super_admins_ativos(inst['banco']) <= 1:
        return W.ir('/usuarios', 'Não é possível rebaixar o único SUPER_ADMIN ativo da instância.', request)

    db.exe(inst['banco'], 'UPDATE users SET role = %s WHERE id = %s', (novo_role, uid))
    W.auditar(
        request,
        action='CHANGE_USER_ROLE',
        target_table='users',
        target_id=uid,
        requested_by_user_id=u['id'],
        details={'old_role': alvo['role'], 'new_role': novo_role},
    )
    return W.ir('/usuarios', f"Cargo de {alvo['name']} alterado para {novo_role}.", request)


@r.post('/usuarios/{uid}/status')
async def alternar_status(request: Request, uid: int):
    u = W.exige(request, 'gerenciar_usuarios', exigir_admin_area=True)
    await W.ler_form(request)
    inst = request.state.instancia

    if uid == u['id']:
        return W.ir('/usuarios', 'Você não pode desativar sua própria conta.', request)
    alvo = db.um(inst['banco'], 'SELECT id, name, role, is_active FROM users WHERE id = %s', (uid,))
    if not alvo:
        return W.ir('/usuarios', 'Usuário não encontrado.', request)
    if alvo['role'] == 'DEVELOPER' and u['role'] != 'DEVELOPER':
        return W.ir('/usuarios', 'Você não tem permissão para alterar um usuário DEVELOPER.', request)

    novo_ativo = not bool(alvo['is_active'])
    if novo_ativo and alvo['role'] != 'DEVELOPER':
        ativos = CV.contar_usuarios_ativos(inst['banco'])
        if ativos >= inst['max_users']:
            return W.ir(
                '/usuarios',
                f"Limite contratado atingido ({ativos}/{inst['max_users']}). Não é possível reativar este usuário.",
                request,
            )
    if not novo_ativo and alvo['role'] == 'SUPER_ADMIN' and _contar_super_admins_ativos(inst['banco']) <= 1:
        return W.ir('/usuarios', 'Não é possível desativar o único SUPER_ADMIN ativo da instância.', request)

    db.exe(inst['banco'], 'UPDATE users SET is_active = %s WHERE id = %s', (novo_ativo, uid))
    W.auditar(
        request,
        action='REACTIVATE_USER' if novo_ativo else 'DEACTIVATE_USER',
        target_table='users',
        target_id=uid,
        requested_by_user_id=u['id'],
        details={'is_active': novo_ativo},
    )
    estado = 'reativado' if novo_ativo else 'desativado'
    return W.ir('/usuarios', f"Usuário {alvo['name']} {estado}.", request)


@r.post('/usuarios/{uid}/reenviar-convite')
async def reenviar_convite(request: Request, uid: int):
    u = W.exige(request, 'gerenciar_usuarios', exigir_admin_area=True)
    await W.ler_form(request)
    inst = request.state.instancia
    alvo = db.um(inst['banco'], 'SELECT id, name, email, role, is_active FROM users WHERE id = %s', (uid,))
    if not alvo or not alvo['is_active']:
        return W.ir('/usuarios', 'Usuário não encontrado ou inativo.', request)

    tok = secrets.token_urlsafe(32)
    expira = datetime.now(timezone.utc) + timedelta(days=CV.CONVITE_DIAS)
    dom = inst['dominio_pdv'] if alvo['role'] == 'OPERATOR' else inst['dominio_admin']
    url = CV.link_primeiro_acesso(dom, tok)
    db.exe(
        inst['banco'],
        'UPDATE users SET invite_token = %s, invite_expires_at = %s, onboarding_completed = FALSE WHERE id = %s',
        (hash_token_convite(tok), expira.replace(tzinfo=None), uid),
    )
    try:
        EM.enviar(
            alvo['email'],
            f"Novo convite de acesso — {inst['nome']}",
            f"Olá, {alvo['name']}.\n\nAcesse o link abaixo para concluir seu cadastro e 2FA:\n\n{url}\n",
        )
        msg = f"Novo convite enviado para {alvo['email']}."
    except Exception as e:
        msg = f"Novo token gerado, mas falha no envio de e-mail: {str(e)[:120]}"

    W.auditar(
        request,
        action='RESEND_USER_INVITE',
        target_table='users',
        target_id=uid,
        requested_by_user_id=u['id'],
        details={'email': alvo['email']},
    )
    return W.ir('/usuarios', msg, request)


@r.get('/auditoria', response_class=HTMLResponse)
def ver_auditoria(request: Request, acao: str = '', tabela: str = '', data_ini: str = '', data_fim: str = '', pagina: int = 1):
    u = W.exige(request, 'ver_auditoria', exigir_admin_area=True)
    inst = request.state.instancia
    pag = W.normalizar_pagina(pagina)
    offset = (pag - 1) * W.POR_PAGINA

    # Filtros 100% parametrizados (zero interpolação de entrada do usuário)
    clausulas = ['1 = 1']
    params: list = []
    if acao.strip():
        clausulas.append('a.action = %s')
        params.append(acao.strip().upper()[:50])
    if tabela.strip():
        clausulas.append('a.target_table = %s')
        params.append(tabela.strip().lower()[:50])
    if data_ini.strip():
        clausulas.append('a.created_at::date >= %s::date')
        params.append(data_ini.strip()[:10])
    if data_fim.strip():
        clausulas.append('a.created_at::date <= %s::date')
        params.append(data_fim.strip()[:10])

    query = (
        'SELECT a.id, a.action, a.target_table, a.target_id, a.ip_address, a.details, a.created_at, '
        'req.name AS requested_by_name, req.role AS requested_by_role, '
        'apr.name AS approved_by_name '
        'FROM audit_logs a '
        'LEFT JOIN users req ON req.id = a.requested_by_user_id '
        'LEFT JOIN users apr ON apr.id = a.approved_by_super_admin_id '
        'WHERE ' + ' AND '.join(clausulas) + ' '
        'ORDER BY a.id DESC LIMIT 31 OFFSET %s'
    )
    params.append(offset)
    rows_logs = db.todos(inst['banco'], query, tuple(params))
    logs, paginacao = W.montar_paginacao(request, rows_logs, pagina=pag)

    return W.templates.TemplateResponse(
        request,
        'admin/auditoria.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/auditoria',
            logs=logs,
            paginacao=paginacao,
            filtro_acao=acao,
            filtro_tabela=tabela,
            filtro_data_ini=data_ini,
            filtro_data_fim=data_fim,
            tabelas_opcoes=list(TABELAS_SOFT_DELETE.keys()) + ['users'],
        ),
    )


@r.get('/relatorios', response_class=HTMLResponse)
def ver_relatorios(request: Request, data_ini: str = '', data_fim: str = '', pagina: int = 1):
    """Relatórios de venda por usuário e histórico de lançamentos financeiros (apenas SUPER_ADMIN / DEVELOPER)."""
    u = W.exige(request, 'ver_relatorios', exigir_admin_area=True)
    inst = request.state.instancia
    banco = inst['banco']
    pag = W.normalizar_pagina(pagina)
    offset = (pag - 1) * W.POR_PAGINA

    clausulas_ped = ['o.deleted_at IS NULL']
    params_ped: list = []
    if data_ini.strip():
        clausulas_ped.append('o.created_at::date >= %s::date')
        params_ped.append(data_ini.strip()[:10])
    if data_fim.strip():
        clausulas_ped.append('o.created_at::date <= %s::date')
        params_ped.append(data_fim.strip()[:10])

    q_vendas = (
        'SELECT o.id, o.code, o.origin, o.status, o.financial_status, o.stock_status, '
        'o.total_amount, o.created_at, u.name AS user_name, c.name AS customer_name '
        'FROM sales_orders o '
        'JOIN users u ON u.id = o.user_id '
        'JOIN customers c ON c.id = o.customer_id '
        'WHERE ' + ' AND '.join(clausulas_ped) + ' '
        'ORDER BY o.id DESC LIMIT 31 OFFSET %s'
    )
    params_ped.append(offset)
    rows_vendas = db.todos(banco, q_vendas, tuple(params_ped))
    vendas, paginacao = W.montar_paginacao(request, rows_vendas, pagina=pag)

    q_pagamentos = (
        'SELECT p.id, p.paid_value, p.payment_date, p.payment_method, '
        'a.sales_order_id, u.name AS registered_by '
        'FROM account_payments p '
        'JOIN accounts_receivable a ON a.id = p.account_id '
        'JOIN users u ON u.id = p.registered_by_user_id '
        'ORDER BY p.payment_date DESC, p.id DESC LIMIT 30'
    )
    pagamentos = db.todos(banco, q_pagamentos)

    total_vendas = sum((float(v['total_amount']) for v in vendas if v['status'] != 'CANCELED'), 0.0)
    total_recebido = sum((float(p['paid_value']) for p in pagamentos), 0.0)

    return W.templates.TemplateResponse(
        request,
        'admin/relatorios.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/relatorios',
            vendas=vendas,
            paginacao=paginacao,
            pagamentos=pagamentos,
            total_vendas=total_vendas,
            total_recebido=total_recebido,
            filtro_data_ini=data_ini,
            filtro_data_fim=data_fim,
        ),
    )
