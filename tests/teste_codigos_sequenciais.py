"""Testes dos códigos numéricos sequenciais (0 -> 1, 2, 3...), unificação de ID/Código e GTIN/EAN em Produtos."""
from __future__ import annotations

import os
from pathlib import Path
import pytest

os.environ['COOKIE_SEGURO'] = '0'

from app import catalogo_itens as CAT, db, sequencia as SEQ

ROOT = Path(__file__).resolve().parent.parent


def test_proximo_codigo_sequencial_ignora_gtin_e_legado(monkeypatch):
    """Começa em 1 quando vazio, incrementa em sequência, e ignora GTIN/EAN (8-14 dígitos) e hex legados."""
    registros = {
        'customers': [{'code': '0', 'is_system_default': True}],
        'catalog_items': [],
        'proposals': [],
        'sales_orders': [],
    }

    def fake_um(banco, q, params=()):
        s = q.as_string(None) if hasattr(q, 'as_string') else str(q)
        tabela = next(t for t in registros if f'"{t}"' in s or f' {t} ' in s)
        linhas = registros[tabela]
        if 'MAX(CAST(code AS BIGINT))' in s:
            candidatos = []
            for r in linhas:
                if tabela == 'customers' and r.get('is_system_default'):
                    continue
                c = str(r['code'])
                if c.isdigit() and 1 <= len(c) <= 7:
                    candidatos.append(int(c))
            return {'maior': max(candidatos) if candidatos else 0}
        if 'WHERE code = %s' in s:
            return {'ok': 1} if any(str(r['code']) == str(params[0]) for r in linhas) else None
        return None

    monkeypatch.setattr(db, 'um', fake_um)

    # 1. Propostas começam em 1, 2, 3 (ignorando legado PRP-8C9F9E)
    registros['proposals'].append({'code': 'PRP-8C9F9E'})
    assert SEQ.proximo_codigo('kura_teste', 'proposals') == '1'
    registros['proposals'].append({'code': '1'})
    assert SEQ.proximo_codigo('kura_teste', 'proposals') == '2'
    registros['proposals'].append({'code': '2'})
    assert SEQ.proximo_codigo('kura_teste', 'proposals') == '3'

    # 2. Clientes: ignora Consumidor Final ('0') -> primeiro cliente real = '1'
    assert SEQ.proximo_codigo('kura_teste', 'customers') == '1'
    registros['customers'].append({'code': '1', 'is_system_default': False})
    assert SEQ.proximo_codigo('kura_teste', 'customers') == '2'

    # 3. Produtos: cadastrar EAN-13 no campo code não salta a sequência (próximo continua 2)
    assert SEQ.proximo_codigo('kura_teste', 'catalog_items') == '1'
    registros['catalog_items'].append({'code': '1'})
    registros['catalog_items'].append({'code': '7891000100103'})
    assert SEQ.proximo_codigo('kura_teste', 'catalog_items') == '2'

    # 4. Pedidos de venda começam em 1
    assert SEQ.proximo_codigo('kura_teste', 'sales_orders') == '1'

    # 5. Anti-SQLi: tabela fora da whitelist é rejeitada
    with pytest.raises(ValueError):
        SEQ.proximo_codigo('kura_teste', 'users; DROP TABLE sales_orders;--')


def test_sincronizacao_gtin_no_campo_codigo_de_produto():
    # EAN-13 informado no campo Código preenche gtin automaticamente
    assert CAT._sincronizar_gtin('PRODUCT', '7891000100103', '') == '7891000100103'
    # EAN-8 também sincroniza
    assert CAT._sincronizar_gtin('PRODUCT', '78912345', '') == '78912345'
    # Código sequencial curto (ex.: '1') não vira GTIN
    assert CAT._sincronizar_gtin('PRODUCT', '1', '') == ''
    # GTIN separado explícito tem prioridade
    assert CAT._sincronizar_gtin('PRODUCT', '1', '7891000100103') == '7891000100103'
    # Serviço nunca recebe GTIN
    assert CAT._sincronizar_gtin('SERVICE', '7891000100103', '') == ''


def test_templates_unificam_codigo_sem_duplicar_id_e_seed_comeca_em_zero():
    pedidos_html = (ROOT / 'app' / 'templates' / 'pdv' / 'pedidos.html').read_text(encoding='utf-8')
    assert '#{{ o.id }}' not in pedidos_html
    assert '{{ o.code }}' in pedidos_html

    contas_html = (ROOT / 'app' / 'templates' / 'pdv' / 'contas.html').read_text(encoding='utf-8')
    assert '#{{ c.sales_order_id }}' not in contas_html
    assert '{{ c.order_code }}' in contas_html

    seed_sql = (ROOT / 'app' / 'migrations' / '003_seed_consumidor_final.sql').read_text(encoding='utf-8')
    assert "VALUES ('0', 'PF', 'Consumidor Final'" in seed_sql
