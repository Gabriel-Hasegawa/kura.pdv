"""Acesso ao PostgreSQL 16 (espelhado em portal.gestao/app/db.py).

Um banco de controle (`kura_plataforma`) e um banco isolado por instância de cliente.
Todas as consultas usam parâmetros vinculados (`%s`) do psycopg — nunca interpolação de strings.
"""
from __future__ import annotations

from contextlib import contextmanager
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from . import config

_pools: dict[str, ConnectionPool] = {}

PLATAFORMA = config.PG_DB_PLATAFORMA
INSTANCIA_PADRAO = config.PG_DB_INSTANCIA


def pool(banco: str) -> ConnectionPool:
    p = _pools.get(banco)
    if p is None:
        p = ConnectionPool(
            config.dsn(banco),
            min_size=1,
            max_size=5,
            kwargs={'row_factory': dict_row, 'autocommit': True},
            open=True,
        )
        _pools[banco] = p
    return p


@contextmanager
def conn(banco: str):
    with pool(banco).connection() as c:
        yield c


@contextmanager
def transacao(banco: str):
    """Abre uma transação explícita (autocommit=False) para operações atômicas (ex.: rollback de pedido/estoque)."""
    with pool(banco).connection() as c:
        c.autocommit = False
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.autocommit = True


def todos(banco: str, sql_query, params=()):
    with conn(banco) as c:
        return c.execute(sql_query, params).fetchall()


def um(banco: str, sql_query, params=()):
    with conn(banco) as c:
        return c.execute(sql_query, params).fetchone()


def exe(banco: str, sql_query, params=()):
    with conn(banco) as c:
        cur = c.execute(sql_query, params)
        try:
            return cur.fetchone()
        except Exception:
            return None


def cfg(banco: str, chave: str, padrao=None):
    r = um(banco, 'SELECT valor FROM config WHERE chave = %s', (chave,))
    return r['valor'] if r else padrao


def set_cfg(banco: str, chave: str, valor):
    from psycopg.types.json import Jsonb
    exe(
        banco,
        'INSERT INTO config (chave, valor) VALUES (%s, %s) '
        'ON CONFLICT (chave) DO UPDATE SET valor = EXCLUDED.valor',
        (chave, Jsonb(valor)),
    )


def fechar():
    for p in _pools.values():
        p.close()
    _pools.clear()
