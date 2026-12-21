"""Ativação de domínios e geração de vhosts Nginx + Certbot SSL para `pdv.*` e `admin.*`.

Espelhado em portal.gestao/app/ativacao.py (sem landing page/site institucional).
"""
from __future__ import annotations

import re
import socket
import sys
from . import config, db

DOMINIO_RE = re.compile(r'^(?=.{4,253}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}\Z')
INC = f'/etc/nginx/conf.d/kura-comum{config.SUFIXO}.inc'


def validar_dominio(dominio: str) -> str:
    d = (dominio or '').strip().lower().rstrip('.')
    if not DOMINIO_RE.match(d):
        raise ValueError(f'Domínio inválido: {dominio!r}')
    return d


def resolver(dominio: str) -> list[str]:
    try:
        return sorted({x[4][0] for x in socket.getaddrinfo(dominio, 443, socket.AF_INET)})
    except OSError:
        return []


def bloco_subdominio(subdominio: str, cert_name: str | None = None) -> str:
    """Gera blocos Nginx (porta 80 com ACME webroot + redirect 301 e porta 443 com SSL) para um subdomínio."""
    d = validar_dominio(subdominio)
    cert = validar_dominio(cert_name) if cert_name else d
    return (
        f"server {{\n"
        f"    listen 80;\n"
        f"    server_name {d};\n"
        f"    location /.well-known/acme-challenge/ {{ root /var/www/certbot; }}\n"
        f"    location / {{ return 301 https://$host$request_uri; }}\n"
        f"}}\n"
        f"server {{\n"
        f"    listen 443 ssl http2;\n"
        f"    server_name {d};\n"
        f"    ssl_certificate     /etc/letsencrypt/live/{cert}/fullchain.pem;\n"
        f"    ssl_certificate_key /etc/letsencrypt/live/{cert}/privkey.pem;\n"
        f"    include {INC};\n"
        f"}}\n"
    )


def bloco_instancia(dominio_base: str) -> str:
    """Gera vhosts exclusivamente para pdv.<dominio_base> e admin.<dominio_base> (sem site institucional)."""
    base = validar_dominio(dominio_base)
    pdv = f'pdv.{base}'
    adm = f'admin.{base}'
    return (
        f"# GERADO pelo ativador kura — instância {base}\n"
        + bloco_subdominio(pdv, cert_name=pdv)
        + bloco_subdominio(adm, cert_name=pdv)
    )


def vhost_todas_instancias() -> str:
    """Imprime o arquivo kura-instancias.conf completo a partir das instâncias ativas."""
    linhas = ['# GERADO pelo ativador kura']
    for inst in db.todos(db.PLATAFORMA, 'SELECT dominio_base FROM instancias WHERE ativo = TRUE AND vhost_ativo = TRUE ORDER BY id'):
        linhas.append(bloco_instancia(inst['dominio_base']))
    return '\n'.join(linhas)


if __name__ == '__main__':
    if len(sys.argv) >= 2 and sys.argv[1] == 'vhost':
        print(vhost_todas_instancias())
    elif len(sys.argv) >= 3 and sys.argv[1] == 'preview':
        print(bloco_instancia(sys.argv[2]))
    else:
        print('Uso: python -m app.ativacao [vhost | preview DOMINIO_BASE]')
        sys.exit(1)
