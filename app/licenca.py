"""Licenciamento assinado (HMAC) e gerador de pacote completo (.env + script VPS dedicada).

Espelhado em portal.gestao/app/licenca.py: protege `max_users` e os módulos contratados
contra adulteração local na VPS do cliente.
"""
from __future__ import annotations

import base64
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from . import config, security


def gerar_licenca(instancia_slug: str, max_users: int, modulos_opcionais: list[str] | set[str]) -> dict:
    """Emite o payload de licença + assinatura HMAC para gravação no .env da VPS."""
    ativos = sorted(set(config.MODULOS_BASICOS) | (set(modulos_opcionais) & set(config.MODULOS_OPCIONAIS)))
    assinatura = security.assinar_licenca_env(instancia_slug, max_users, ativos)
    agora = datetime.now(timezone.utc)
    return {
        'v': 1,
        'instancia': instancia_slug,
        'max_users': int(max_users),
        'modulos_ativos': ativos,
        'assinatura': assinatura,
        'emitida_em': agora.isoformat(),
        'valida_ate': (agora + timedelta(days=config.LICENCA_VALIDADE_DIAS)).isoformat(),
    }


def validar_licenca_ativa(
    instancia_slug: str | None = None,
    max_users: int | None = None,
    modulos_ativos: list[str] | frozenset[str] | None = None,
    assinatura: str | None = None,
) -> bool:
    """Confere se os valores de instância, max_users e módulos batem com a assinatura HMAC."""
    slug = instancia_slug if instancia_slug is not None else (config.INSTANCIA or 'padrao')
    limite = config.MAX_USERS if max_users is None else max_users
    mods = config.MODULOS_ATIVOS if modulos_ativos is None else modulos_ativos
    sig = config.LICENCA_ASSINATURA if assinatura is None else assinatura
    return security.verificar_licenca_env(slug, limite, mods, sig)


def gerar_env_instancia(
    inst: dict,
    modulos_opcionais: list[str],
    licenca: dict,
    *,
    email_ssl: str = '',
    suporte_email: str = '',
    suporte_whatsapp: str = '',
    smtp_host: str = '',
    smtp_port: str = '587',
    smtp_user: str = '',
    smtp_password: str = '',
    smtp_from: str = '',
) -> str:
    """Gera o arquivo .env 100% completo e pronto para subir numa VPS dedicada (PAPEL=no)."""
    mods_csv = ','.join(sorted(set(modulos_opcionais) & set(config.MODULOS_OPCIONAIS)))
    pg_pass = secrets.token_hex(20)
    sec_key = secrets.token_hex(32)
    cpf_key = secrets.token_hex(32)
    totp_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    linhas = [
        f"# Instância kura (VPS dedicada — 100% autônoma) — {inst['nome']} ({inst['slug']})",
        'PAPEL=no',
        f"INSTANCIA={inst['slug']}",
        f"APP_ALIAS=kura-web-app-{inst['slug']}",
        'COMPOSE_FILE=docker-compose.yml:deploy/no/docker-compose.no.yml',
        '',
        '# Domínios (sem landing page — apenas pdv.* e admin.*)',
        f"DOMINIO_PDV={inst['dominio_pdv']}",
        f"DOMINIO_ADMIN={inst['dominio_admin']}",
        f"EMAIL_SSL={email_ssl or config.SUPORTE_EMAIL or 'infra@seudominio.com.br'}",
        '',
        '# Banco de Dados PostgreSQL 16 (local na VPS)',
        'PG_USER=kura',
        f'PG_PASSWORD={pg_pass}',
        'PG_HOST=db',
        'PG_PORT=5432',
        f"PG_DB_INSTANCIA={inst['banco']}",
        '',
        '# Segurança, Sessão, 2FA e Licença Assinada (HMAC)',
        f'SECRET_KEY={sec_key}',
        f'TOTP_CHAVE={totp_key}',
        f'LICENCA_HMAC_CHAVE={config.LICENCA_HMAC_CHAVE}',
        f'CPF_HMAC_CHAVE={cpf_key}',
        'COOKIE_SEGURO=1',
        'SESSAO_INATIVIDADE_MIN=30',
        'LOGIN_MAX_FALHAS=5',
        'LOGIN_BLOQUEIO_MIN=15',
        '',
        '# Limite de Usuários e Módulos Contratados (protegidos por LICENCA_ASSINATURA)',
        f"MAX_USERS={inst['max_users']}",
        f"MODULOS_ATIVOS={mods_csv}",
        f"LICENCA_ASSINATURA={licenca['assinatura']}",
        '',
        '# Tema Dinâmico (Imutável pelo cliente na VPS)',
        f"TEMA_EMPRESA_NOME={inst['nome']}",
        f"TEMA_LOGO_URL={inst['logo_url']}",
        f"TEMA_COR_PRIMARIA={inst['cor_primaria']}",
        f"TEMA_COR_SECUNDARIA={inst['cor_secundaria']}",
        f"TEMA_FONTE={inst['fonte']}",
        f"TEMA_NAVBAR_POSICAO={inst['navbar_posicao']}",
        f"HOME_ATALHOS={inst.get('home_atalhos') or config.HOME_ATALHOS}",
        '',
        '# Suporte',
        f"SUPORTE_EMAIL={suporte_email or config.SUPORTE_EMAIL}",
        f"SUPORTE_WHATSAPP={suporte_whatsapp or config.SUPORTE_WHATSAPP}",
        '',
        '# SMTP (Convites obrigatórios e suporte)',
        f'SMTP_HOST={smtp_host}',
        f'SMTP_PORT={smtp_port or "587"}',
        f'SMTP_USER={smtp_user}',
        f'SMTP_PASSWORD={smtp_password}',
        f'SMTP_FROM={smtp_from or suporte_email or config.SMTP_FROM}',
        'SMTP_TLS=1',
    ]
    return '\n'.join(linhas) + '\n'


def gerar_script_vps_dedicada(
    inst: dict,
    env_conteudo: str,
    *,
    repo_url: str = 'https://github.com/Gabriel-Hasegawa/kura.pdv.git',
    logo_path: Path | None = None,
) -> str:
    """Gera script bash autocontido para rodar na VPS dedicada do cliente.

    Inclui: clone do repositório, gravação do .env completo, restauração da logo enviada
    pelo PC (embutida em Base64), subida do Nginx+Certbot+Docker Compose e migrations SQL.
    """
    slug = inst['slug']
    bloco_logo = ''
    if logo_path and logo_path.is_file():
        b64 = base64.b64encode(logo_path.read_bytes()).decode('ascii')
        nome_arq = logo_path.name
        bloco_logo = (
            f'mkdir -p "$DEST/logo_upload"\n'
            f'cat << \'LOGO_B64\' | base64 -d > "$DEST/logo_upload/{nome_arq}"\n'
            f'{b64}\n'
            f'LOGO_B64\n'
        )

    return (
        '#!/usr/bin/env bash\n'
        f'# Script de implantação em VPS dedicada — {inst["nome"]} ({slug})\n'
        '# Gerado automaticamente pelo painel central kura (FGG tech).\n'
        '# Isolamento: baixa somente o código do cliente e remove .git + arquivos do painel central kura.\n'
        'set -euo pipefail\n\n'
        f'DEST="/opt/kura-{slug}"\n'
        'TMP_REPO=$(mktemp -d)\n'
        'trap \'rm -rf "$TMP_REPO"\' EXIT\n'
        f'git clone --depth 1 "{repo_url}" "$TMP_REPO"\n'
        'rm -rf "$TMP_REPO/.git" \\\n'
        '       "$TMP_REPO/app/console_kura.py" \\\n'
        '       "$TMP_REPO/app/ativacao.py" \\\n'
        '       "$TMP_REPO/app/templates/console" \\\n'
        '       "$TMP_REPO/app/migrations/001_plataforma.sql" \\\n'
        '       "$TMP_REPO/deploy/ativador.sh"\n\n'
        'mkdir -p "$DEST"\n'
        'cp -a "$TMP_REPO/." "$DEST/"\n'
        'cd "$DEST"\n\n'
        'umask 077\n'
        "cat << 'EOF_ENV' > \"$DEST/.env\"\n"
        f'{env_conteudo}'
        'EOF_ENV\n'
        'chmod 600 "$DEST/.env"\n\n'
        f'{bloco_logo}\n'
        'bash "$DEST/deploy/no/instalar.sh"\n'
    )
