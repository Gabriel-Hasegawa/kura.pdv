"""Geração de códigos numéricos sequenciais por tabela (começando do 0 -> 1, 2, 3...).

Regras:
  - Toda nova instância começa em 0; o 1º registro criado recebe código '1', o 2º '2', etc.
  - Ignora códigos legados não numéricos (ex.: 'PRP-8C9F9E') e códigos de barras GTIN/EAN
    (8 a 14 dígitos), para que cadastrar um produto com EAN-13 não salte a sequência.
  - Em `customers`, ignora 'Consumidor Final' (is_system_default = TRUE) para que o
    primeiro cliente real comece em '1'.
"""
from __future__ import annotations

from psycopg import sql
from . import db

_TABELAS_PERMITIDAS = frozenset({'customers', 'catalog_items', 'proposals', 'sales_orders'})


def proximo_codigo(banco: str, tabela: str) -> str:
    """Retorna o próximo código numérico sequencial ('1', '2', '3', ...) para a tabela."""
    if tabela not in _TABELAS_PERMITIDAS:
        raise ValueError(f'Tabela inválida para sequência numérica: {tabela!r}')

    if tabela == 'customers':
        q = sql.SQL(
            "SELECT COALESCE(MAX(CAST(code AS BIGINT)), 0) AS maior "
            "FROM {} WHERE is_system_default = FALSE AND code ~ '^[0-9]{{1,7}}$'"
        ).format(sql.Identifier(tabela))
    else:
        q = sql.SQL(
            "SELECT COALESCE(MAX(CAST(code AS BIGINT)), 0) AS maior "
            "FROM {} WHERE code ~ '^[0-9]{{1,7}}$'"
        ).format(sql.Identifier(tabela))

    r = db.um(banco, q)
    prox = int((r or {}).get('maior') or 0) + 1

    q_existe = sql.SQL('SELECT 1 FROM {} WHERE code = %s').format(sql.Identifier(tabela))
    while db.um(banco, q_existe, (str(prox),)):
        prox += 1
    return str(prox)
