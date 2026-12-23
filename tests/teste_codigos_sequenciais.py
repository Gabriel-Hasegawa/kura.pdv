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


def test_unicidade_atomica_sob_concorrencia_e_pulo_de_codigo_manual(monkeypatch):
    """20 chamadas simultâneas (threads) usando nextval atômico nunca geram códigos repetidos,
    e códigos futuros já ocupados (inclusive soft-deleted) são pulados automaticamente."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    lock = threading.Lock()
    contadores = {'seq_code_sales_orders': 0}
    ocupados = {'3', '7'}  # simula códigos já digitados/existentes (mesmo excluídos)

    def fake_um(banco, q, params=()):
        s = q.as_string(None) if hasattr(q, 'as_string') else str(q)
        if 'nextval(%s)' in s:
            with lock:
                contadores[params[0]] += 1
                return {'prox': contadores[params[0]]}
        if 'WHERE code = %s' in s:
            return {'ok': 1} if str(params[0]) in ocupados else None
        return None

    monkeypatch.setattr(db, 'um', fake_um)

    with ThreadPoolExecutor(max_workers=20) as pool:
        gerados = list(pool.map(lambda _: SEQ.proximo_codigo('kura_teste', 'sales_orders'), range(20)))

    assert len(gerados) == 20
    assert len(set(gerados)) == 20, f'Houve repetição de códigos sob concorrência: {gerados}'
    assert '3' not in gerados and '7' not in gerados
    assert sorted(int(x) for x in gerados) == [
        1, 2, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22
    ]


def test_codigo_e_gtin_em_uso_bloqueiam_duplicidade_mesmo_com_soft_delete(monkeypatch):
    itens = [
        {'id': 1, 'code': '1', 'gtin': '7891000100103', 'deleted_at': None},
        {'id': 2, 'code': '2', 'gtin': '7891000100104', 'deleted_at': '2026-12-20 10:00:00'},  # soft deleted!
    ]

    def fake_um(banco, q, params=()):
        s = q.as_string(None) if hasattr(q, 'as_string') else str(q)
        if 'lower(code) = lower(%s)' in s:
            cod = str(params[0]).lower()
            ign = params[1] if len(params) > 1 else None
            return {'ok': 1} if any(r['code'].lower() == cod and r['id'] != ign for r in itens) else None
        if 'WHERE gtin = %s' in s:
            gt = str(params[0])
            ign = params[1] if len(params) > 1 else None
            return {'ok': 1} if any(r['gtin'] == gt and r['id'] != ign for r in itens) else None
        return None

    monkeypatch.setattr(db, 'um', fake_um)

    # Código ativo e código soft-deleted ambos acusados como em uso (nunca podem ser repetidos)
    assert SEQ.codigo_em_uso('kura_teste', 'catalog_items', '1') is True
    assert SEQ.codigo_em_uso('kura_teste', 'catalog_items', '2') is True
    assert SEQ.codigo_em_uso('kura_teste', 'catalog_items', '3') is False
    # Na edição do próprio item (id=1), o código '1' é permitido para ele mesmo, mas '2' é bloqueado
    assert SEQ.codigo_em_uso('kura_teste', 'catalog_items', '1', ignorar_id=1) is False
    assert SEQ.codigo_em_uso('kura_teste', 'catalog_items', '2', ignorar_id=1) is True

    # GTIN duplicado (ativo ou soft-deleted) também é bloqueado
    assert SEQ.gtin_em_uso('kura_teste', '7891000100103') is True
    assert SEQ.gtin_em_uso('kura_teste', '7891000100104') is True
    assert SEQ.gtin_em_uso('kura_teste', '7891000100103', ignorar_id=1) is False
    assert SEQ.gtin_em_uso('kura_teste', '7891000100104', ignorar_id=1) is True

    # Valida migration 007
    mig007 = (ROOT / 'app' / 'migrations' / '007_sequencias_unicas.sql').read_text(encoding='utf-8')
    for seq in ('seq_code_customers', 'seq_code_catalog_items', 'seq_code_proposals', 'seq_code_sales_orders'):
        assert seq in mig007
    assert 'idx_catalog_items_gtin_unico' in mig007


def test_modal_produto_tem_apenas_um_campo_gtin_e_schema_faz_snapshot_de_preco():
    """Garante que o campo GTIN inferior duplicado foi removido e que proposal_items/sales_order_items
    armazenam snapshot próprio de unit_price e total_price independente de catalog_items.sale_price."""
    itens_html = (ROOT / 'app' / 'templates' / 'pdv' / 'itens.html').read_text(encoding='utf-8')
    assert 'id="gtin"' not in itens_html
    assert 'Código / GTIN (EAN)' in itens_html

    schema = (ROOT / 'app' / 'migrations' / '002_instancia.sql').read_text(encoding='utf-8')
    assert 'CREATE TABLE IF NOT EXISTS proposal_items' in schema
    assert 'CREATE TABLE IF NOT EXISTS sales_order_items' in schema
    # Ambas as tabelas de itens gravam cópia própria de unit_price e total_price
    assert schema.count('unit_price NUMERIC(12,2) NOT NULL') >= 2
    assert schema.count('total_price NUMERIC(12,2) NOT NULL') >= 2
