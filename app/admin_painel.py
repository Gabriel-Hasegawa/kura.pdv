"""Rotas do painel administrativo `admin.<dominio>` (apenas DEVELOPER e SUPER_ADMIN)."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import convites as CV, db, web as W

r = APIRouter(prefix='/_admin')


@r.get('/', response_class=HTMLResponse)
def admin_home(request: Request):
    u = W.exige(request, 'acessar_admin', exigir_admin_area=True)
    inst = request.state.instancia
    ativos = CV.contar_usuarios_ativos(inst['banco'])
    return W.templates.TemplateResponse(
        'admin/home.html',
        W.ctx_instancia(request, user=u, atual='/', usuarios_ativos=ativos, max_users=inst['max_users']),
    )


@r.get('/usuarios', response_class=HTMLResponse)
def listar_usuarios(request: Request):
    u = W.exige(request, 'gerenciar_usuarios', exigir_admin_area=True)
    inst = request.state.instancia
    lista = db.todos(
        inst['banco'],
        'SELECT id, name, cpf, email, role, onboarding_completed, totp_enabled, is_active, created_at '
        'FROM users ORDER BY id',
    )
    ativos = CV.contar_usuarios_ativos(inst['banco'])
    return W.templates.TemplateResponse(
        'admin/home.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/usuarios',
            usuarios=lista,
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
