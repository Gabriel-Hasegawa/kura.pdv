"""Provisionamento inicial do kura (espelhado em portal.gestao/app/provision.py).

Blindado contra SQL Injection: nomes de banco validados por regex estrita e compostos
com psycopg.sql.Identifier.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
import psycopg
from psycopg import sql
from . import config

AQUI = Path(__file__).parent
MIGRACOES = sorted((AQUI / 'migrations').glob('[0-9][0-9][0-9]_*.sql'))
MIG_PLAT = [m for m in MIGRACOES if 'plataforma' in m.stem]
MIG_INST = [m for m in MIGRACOES if 'plataforma' not in m.stem]
BANCO_RE = re.compile(r'^[a-z][a-z0-9_]{1,60}$')


def validar_nome_banco(nome: str) -> str:
    if not nome or not BANCO_RE.fullmatch(nome):
        raise ValueError(f'Nome de banco inválido: {nome!r}')
    return nome


def criar_banco(nome: str) -> None:
    nome_ok = validar_nome_banco(nome)
    with psycopg.connect(config.dsn('postgres'), autocommit=True) as c:
        if not c.execute('SELECT 1 FROM pg_database WHERE datname = %s', (nome_ok,)).fetchone():
            c.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(nome_ok)))
            print('banco criado:', nome_ok)


def inspecionar_banco_local(nome: str) -> dict:
    """Verifica se o banco já existe neste ambiente PostgreSQL e retorna contagens básicas."""
    nome_ok = validar_nome_banco(nome)
    info = {'banco_existe': False, 'usuarios_count': 0, 'pedidos_count': 0}
    with psycopg.connect(config.dsn('postgres'), autocommit=True) as c:
        existe = c.execute('SELECT 1 FROM pg_database WHERE datname = %s', (nome_ok,)).fetchone()
    if not existe:
        return info
    info['banco_existe'] = True
    try:
        with psycopg.connect(config.dsn(nome_ok), autocommit=True) as ci:
            row_u = ci.execute('SELECT COUNT(*) FROM users').fetchone()
            info['usuarios_count'] = int(row_u[0]) if row_u else 0
            row_p = ci.execute('SELECT COUNT(*) FROM sales_orders WHERE deleted_at IS NULL').fetchone()
            info['pedidos_count'] = int(row_p[0]) if row_p else 0
    except Exception:
        pass
    return info


def aplicar(banco: str, migracoes: list[Path]) -> None:
    banco_ok = validar_nome_banco(banco)
    with psycopg.connect(config.dsn(banco_ok), autocommit=True) as c:
        for m in migracoes:
            c.execute(m.read_text(encoding='utf-8'))
            print(f'  [{banco_ok}] migration aplicada: {m.name}')


def preparar_instancia(banco: str) -> None:
    """Cria o banco da instância e aplica todas as migrations + seed 'Consumidor Final' (idempotente)."""
    criar_banco(banco)
    aplicar(banco, MIG_INST)


def init() -> None:
    if config.PAPEL in ('tudo', 'gestao'):
        criar_banco(config.PG_DB_PLATAFORMA)
        aplicar(config.PG_DB_PLATAFORMA, MIG_PLAT)
    if config.PAPEL in ('tudo', 'no'):
        preparar_instancia(config.PG_DB_INSTANCIA)
    # Em modo 'tudo', garante que todas as instâncias já cadastradas também recebam migrations novas
    if config.PAPEL == 'tudo':
        with psycopg.connect(config.dsn(config.PG_DB_PLATAFORMA), autocommit=True) as c:
            for (banco_inst,) in c.execute('SELECT banco FROM instancias WHERE ativo = TRUE').fetchall():
                try:
                    preparar_instancia(banco_inst)
                except Exception as e:
                    print(f'  [aviso] falha ao atualizar {banco_inst}: {e}')


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'init'
    if cmd == 'init':
        init()
    elif cmd == 'instancia' and len(sys.argv) > 2:
        criar_banco(sys.argv[2])
        aplicar(sys.argv[2], MIG_INST)
    else:
        print('Uso: python -m app.provision [init | instancia NOME_BANCO]')
        sys.exit(1)
