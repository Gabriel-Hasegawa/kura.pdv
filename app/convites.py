"""Convites por e-mail com token único (salvo apenas como hash no banco).

Reaproveitado de portal.gestao/app/convites.py e app/convite_usuario.py:
  - Na criação da instância (painel kura): convida o primeiro SUPER_ADMIN (Nome, CPF, E-mail)
  - No admin.<dominio>: SUPER_ADMIN convida novos SUPER_ADMIN ou OPERATOR respeitando MAX_USERS
  - Ao abrir o link, o usuário define senha forte, configura 2FA (TOTP) e recebe os códigos de recuperação
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from . import config, db, email_saida as EM
from .security import hash_senha, hash_token_convite, limpar_cpf

CONVITE_DIAS = 7


def link_primeiro_acesso(dominio: str, tok: str) -> str:
    host_sem_porta = dominio.split(':')[0].lower()
    usar_http = (not config.COOKIE_SEGURO) or host_sem_porta.endswith(('.localhost', '.nip.io'))
    esquema = 'http' if usar_http else 'https'
    porta = ''
    if usar_http and ':' not in dominio:
        app_port = config.env('APP_PORT', '8000')
        if app_port and app_port not in ('80', '443') and not host_sem_porta.endswith('.localhost'):
            porta = f':{app_port}'
    return f'{esquema}://{dominio}{porta}/auth/primeiro-acesso?t={tok}'


def contar_usuarios_ativos(banco: str) -> int:
    """Conta usuários ativos que consomem licença (DEVELOPER nunca entra na contagem)."""
    r = db.um(
        banco,
        "SELECT count(*) AS n FROM users WHERE is_active = TRUE AND role <> 'DEVELOPER'",
    )
    return int(r['n']) if r else 0


def criar_usuario_com_convite(
    banco: str,
    *,
    name: str,
    cpf: str,
    email: str,
    role: str,
    dominio_acesso: str,
    empresa_nome: str,
    max_users: int | None = None,
    ignorar_limite: bool = False,
) -> tuple[dict, str, bool, str]:
    """Cria usuário com onboarding_completed=FALSE, grava apenas o HASH do convite e dispara e-mail.

    Retorna: (usuario_dict, token_claro_para_envio, email_enviado_ok, mensagem_envio).
    """
    if role not in ('DEVELOPER', 'SUPER_ADMIN', 'OPERATOR'):
        raise ValueError('Nível de acesso inválido.')
    nome_limpo = (name or '').strip()
    email_limpo = (email or '').strip().lower()
    if not nome_limpo or not email_limpo or '@' not in email_limpo:
        raise ValueError('Informe nome e e-mail válidos.')
    cpf_fmt = limpar_cpf(cpf)

    # Trava de limite de usuários (DEVELOPER não conta no max_users)
    limite = config.MAX_USERS if max_users is None else max_users
    if not ignorar_limite and role != 'DEVELOPER':
        ativos = contar_usuarios_ativos(banco)
        if ativos >= limite:
            raise PermissionError(
                f'Limite contratado atingido ({ativos}/{limite} usuários ativos). '
                'Contate o suporte para ampliar seu plano.'
            )

    tok = secrets.token_urlsafe(32)
    expira = datetime.now(timezone.utc) + timedelta(days=CONVITE_DIAS)
    senha_placeholder = hash_senha(secrets.token_urlsafe(32))

    user = db.exe(
        banco,
        'INSERT INTO users '
        '(name, cpf, email, role, password_hash, totp_secret, totp_enabled, '
        ' recovery_codes_hashes, invite_token, invite_expires_at, onboarding_completed, is_active) '
        'VALUES (%s, %s, %s, %s, %s, %s, FALSE, %s::jsonb, %s, %s, FALSE, TRUE) '
        'RETURNING id, name, cpf, email, role, onboarding_completed, is_active',
        (
            nome_limpo,
            cpf_fmt,
            email_limpo,
            role,
            senha_placeholder,
            '',
            '[]',
            hash_token_convite(tok),
            expira.replace(tzinfo=None),
        ),
    )

    url = link_primeiro_acesso(dominio_acesso, tok)
    quando = expira.astimezone().strftime('%d/%m/%Y às %H:%M')
    texto = (
        f"Olá, {nome_limpo}.\n\n"
        f"Você recebeu um convite de acesso ao sistema {empresa_nome} ({config.NOME_PLATAFORMA}) "
        f"com o perfil {role}.\n\n"
        f"Para ativar sua conta, acesse o link abaixo, cadastre uma senha forte, configure o "
        f"autenticador 2FA (TOTP) e salve seus códigos de recuperação:\n\n{url}\n\n"
        f"Este link é de uso único e expira em {quando}.\n"
    )
    enviado, msg_envio = True, 'Convite enviado por e-mail.'
    try:
        EM.enviar(email_limpo, f'Convite de acesso — {empresa_nome}', texto)
    except Exception as e:
        enviado, msg_envio = False, f'Usuário criado, mas o envio de e-mail falhou: {str(e)[:160]}'

    return user, tok, enviado, msg_envio


def conta_do_token(banco: str, tok: str) -> dict | None:
    """Localiza o usuário dono do token de convite (válido, não expirado, ativo)."""
    if not tok or len(tok) > 120:
        return None
    u = db.um(
        banco,
        'SELECT * FROM users WHERE invite_token = %s AND is_active = TRUE',
        (hash_token_convite(tok),),
    )
    if not u or not u.get('invite_expires_at'):
        return None
    exp = u['invite_expires_at']
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp < datetime.now(timezone.utc):
        return None
    return u


def consumir_convite_e_definir_senha(banco: str, user_id: int, senha_hash: str) -> None:
    """Grava a senha forte, invalida o token de convite e mantém onboarding_completed=FALSE até confirmar o 2FA."""
    db.exe(
        banco,
        'UPDATE users SET password_hash = %s, invite_token = NULL, invite_expires_at = NULL, '
        'totp_enabled = FALSE, totp_secret = %s, onboarding_completed = FALSE, '
        'failed_login_attempts = 0, locked_until = NULL WHERE id = %s',
        (senha_hash, '', user_id),
    )
