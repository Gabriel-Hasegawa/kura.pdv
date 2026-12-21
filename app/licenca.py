"""Licenciamento assinado (HMAC) para instâncias do kura.

Espelhado em portal.gestao/app/licenca.py: protege `max_users` e os módulos contratados
contra adulteração local na VPS do cliente.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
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


def gerar_env_instancia(inst: dict, modulos_opcionais: list[str], licenca: dict) -> str:
    """Gera o bloco .env pronto para a VPS dedicada do cliente (tema e navbar imutáveis na VPS)."""
    mods_csv = ','.join(sorted(set(modulos_opcionais) & set(config.MODULOS_OPCIONAIS)))
    linhas = [
        f"# Instância kura — {inst['nome']} ({inst['slug']})",
        'PAPEL=no',
        f"INSTANCIA={inst['slug']}",
        f"APP_ALIAS=kura-web-app-{inst['slug']}",
        f"DOMINIO_PDV={inst['dominio_pdv']}",
        f"DOMINIO_ADMIN={inst['dominio_admin']}",
        f"PG_DB_INSTANCIA={inst['banco']}",
        f"MAX_USERS={inst['max_users']}",
        f"MODULOS_ATIVOS={mods_csv}",
        f"LICENCA_ASSINATURA={licenca['assinatura']}",
        f"TEMA_EMPRESA_NOME={inst['nome']}",
        f"TEMA_LOGO_URL={inst['logo_url']}",
        f"TEMA_COR_PRIMARIA={inst['cor_primaria']}",
        f"TEMA_COR_SECUNDARIA={inst['cor_secundaria']}",
        f"TEMA_FONTE={inst['fonte']}",
        f"TEMA_NAVBAR_POSICAO={inst['navbar_posicao']}",
    ]
    return '\n'.join(linhas) + '\n'
