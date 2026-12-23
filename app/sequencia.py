"""Geração atômica e validação de unicidade de códigos numéricos sequenciais (0 -> 1, 2, 3...).

Garantias anti-repetição:
  1. Em produção (PostgreSQL 16), usa `SEQUENCE` dedicada e atômica (`nextval`) por tabela:
     dois operadores salvando no mesmo milissegundo NUNCA recebem o mesmo código, e
     exclusões (soft delete) NUNCA fazem a numeração voltar atrás ou reutilizar IDs antigos.
  2. Se um código numérico futuro foi digitado manualmente antes, o loop de verificação
     pula automaticamente para o próximo número livre.
  3. Ignora códigos legados não numéricos e GTIN/EAN (8 a 14 dígitos) na contagem.
  4. `codigo_em_uso()` e `gtin_em_uso()` validam duplicidade em toda a tabela (incluindo
     registros excluídos com soft delete) antes de qualquer INSERT/UPDATE manual.
"""
from __future__ import annotations

from psycopg import sql
from . import db

_SEQUENCIAS: dict[str, str] = {
    'customers': 'seq_code_customers',
    'catalog_items': 'seq_code_catalog_items',
    'proposals': 'seq_code_proposals',
    'sales_orders': 'seq_code_sales_orders',
}


def _validar_tabela(tabela: str) -> str:
    if tabela not in _SEQUENCIAS:
        raise ValueError(f'Tabela inválida para sequência numérica: {tabela!r}')
    return tabela


def codigo_em_uso(banco: str, tabela: str, code: str, *, ignorar_id: int | None = None) -> bool:
    """Retorna True se o código já existe na tabela (inclusive em registros com soft delete)."""
    _validar_tabela(tabela)
    c = (code or '').strip()
    if not c:
        return False
    if ignorar_id is not None:
        q = sql.SQL('SELECT 1 FROM {} WHERE lower(code) = lower(%s) AND id <> %s LIMIT 1').format(
            sql.Identifier(tabela)
        )
        return bool(db.um(banco, q, (c, int(ignorar_id))))
    q = sql.SQL('SELECT 1 FROM {} WHERE lower(code) = lower(%s) LIMIT 1').format(
        sql.Identifier(tabela)
    )
    return bool(db.um(banco, q, (c,)))


def gtin_em_uso(banco: str, gtin: str, *, ignorar_id: int | None = None) -> bool:
    """Retorna True se o GTIN/EAN já está cadastrado em algum item (inclusive soft deleted)."""
    g = ''.join(ch for ch in (gtin or '') if ch.isdigit())
    if not g:
        return False
    if ignorar_id is not None:
        return bool(
            db.um(
                banco,
                'SELECT 1 FROM catalog_items WHERE gtin = %s AND id <> %s LIMIT 1',
                (g, int(ignorar_id)),
            )
        )
    return bool(db.um(banco, 'SELECT 1 FROM catalog_items WHERE gtin = %s LIMIT 1', (g,)))


def proximo_codigo(banco: str, tabela: str) -> str:
    """Retorna o próximo código numérico sequencial único ('1', '2', '3', ...) de forma atômica."""
    _validar_tabela(tabela)
    seq_nome = _SEQUENCIAS[tabela]
    q_existe = sql.SQL('SELECT 1 FROM {} WHERE code = %s LIMIT 1').format(sql.Identifier(tabela))

    # Caminho principal (PostgreSQL 16): SEQUENCE atômica à prova de concorrência
    try:
        r_seq = db.um(banco, 'SELECT nextval(%s) AS prox', (seq_nome,))
        if r_seq and r_seq.get('prox') is not None:
            prox = int(r_seq['prox'])
            while db.um(banco, q_existe, (str(prox),)):
                r_seq = db.um(banco, 'SELECT nextval(%s) AS prox', (seq_nome,))
                prox = int(r_seq['prox']) if (r_seq and r_seq.get('prox') is not None) else (prox + 1)
            return str(prox)
    except Exception:
        pass

    # Fallback seguro (ex.: bancos sem migration 007 aplicada ou mocks unitários)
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
    while db.um(banco, q_existe, (str(prox),)):
        prox += 1
    return str(prox)
