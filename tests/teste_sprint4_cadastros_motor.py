"""Testes automatizados da Sprint 4:
  - Clientes PF/PJ: inserção, edição, proteção "Consumidor Final" e SQLi em filtros
  - Catálogo Unificado (Produto vs Serviço): checkModuleAccess (403), estoque=0 para Serviço,
    alertas fiscais preventivos (NCM/CEST e LC 116/CNAE/ISS) e SQLi em filtros
  - Motor Financeiro: 5 campos de totais, parcelas mês a mês (12/06 -> 12/06, 12/07, 12/08),
    ajuste de centavos e recálculo proporcional ao editar parcela manualmente
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal

os.environ['COOKIE_SEGURO'] = '0'

import pytest
from fastapi.testclient import TestClient

from app import config, db, financeiro_motor as FM, security
from app.main import app


class FakeDBSprint4:
    def __init__(self):
        seg = security.novo_segredo_totp()
        self.op_seg = seg
        self.users = [{
            'id': 1,
            'name': 'Operador Loja',
            'cpf': '111.222.333-44',
            'email': 'op@loja.com',
            'role': 'OPERATOR',
            'password_hash': security.hash_senha('SenhaForte@2026'),
            'totp_secret': security.cifrar(seg),
            'totp_enabled': True,
            'recovery_codes_hashes': [],
            'invite_token': None,
            'invite_expires_at': None,
            'onboarding_completed': True,
            'failed_login_attempts': 0,
            'locked_until': None,
            'is_active': True,
        }]
        self.customers = [{
            'id': 1,
            'code': 'CLI-0000',
            'person_type': 'PF',
            'name': 'Consumidor Final',
            'document': None,
            'email': None,
            'phone': None,
            'is_system_default': True,
            'deleted_at': None,
            'created_at': datetime.now(timezone.utc),
        }]
        self.catalog_items: list[dict] = []
        self.audit_logs: list[dict] = []
        self.queries: list[tuple[str, tuple]] = []
        self._next_cust = 2
        self._next_item = 1

    def _sql(self, q) -> str:
        from psycopg import sql as psql
        if isinstance(q, psql.Composed):
            return ''.join(
                p._obj if isinstance(p, psql.SQL) else ('.'.join(p._obj) if isinstance(p, psql.Identifier) else str(p))
                for p in q
            )
        return q._obj if isinstance(q, psql.SQL) else str(q)

    def um(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if 'FROM users WHERE id = %s' in s:
            return next((dict(u) for u in self.users if u['id'] == params[0]), None)
        if 'FROM users WHERE lower(email) = lower(%s)' in s:
            return next((dict(u) for u in self.users if u['email'].lower() == (params[0] or '').lower()), None)
        if 'FROM customers WHERE id = %s' in s:
            return next((dict(c) for c in self.customers if c['id'] == params[0] and c['deleted_at'] is None), None)
        return None

    def todos(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if 'FROM customers WHERE' in s:
            return [dict(c) for c in self.customers if c['deleted_at'] is None]
        if 'FROM catalog_items WHERE' in s:
            return [dict(i) for i in self.catalog_items if i['deleted_at'] is None]
        return []

    def exe(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if s.startswith('INSERT INTO customers'):
            cid = self._next_cust
            self._next_cust += 1
            rec = {
                'id': cid,
                'code': params[0],
                'person_type': params[1],
                'name': params[2],
                'document': params[3],
                'email': params[4],
                'phone': params[5],
                'is_system_default': False,
                'deleted_at': None,
                'created_at': datetime.now(timezone.utc),
            }
            self.customers.append(rec)
            return dict(rec)
        if s.startswith('INSERT INTO catalog_items'):
            iid = self._next_item
            self._next_item += 1
            rec = {
                'id': iid,
                'code': params[0],
                'gtin': params[1],
                'type': params[2],
                'name': params[3],
                'sale_price': params[4],
                'cost_price': params[5],
                'stock_quantity': params[6],
                'ncm': params[7],
                'cest': params[8],
                'cfop': params[9],
                'origin': params[10],
                'service_code_lc116': params[11],
                'cnae': params[12],
                'iss_rate': params[13],
                'deleted_at': None,
                'created_at': datetime.now(timezone.utc),
            }
            self.catalog_items.append(rec)
            return dict(rec)
        if s.startswith('INSERT INTO audit_logs'):
            self.audit_logs.append({'action': params[0], 'target_table': params[1], 'target_id': params[2]})
            return {'id': len(self.audit_logs)}
        return None


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


def _client_logado(fake: FakeDBSprint4) -> TestClient:
    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    c1 = _csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': c1, 'email': 'op@loja.com', 'senha': 'SenhaForte@2026'}, follow_redirects=False)
    c2 = _csrf(client.get('/auth/2fa').text)
    client.post('/auth/2fa', data={'csrf': c2, 'codigo': security.totp(fake.op_seg)}, follow_redirects=False)
    return client


@pytest.fixture
def env4(monkeypatch):
    fake = FakeDBSprint4()
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda', 'produtos_estoque'}))
    return fake


# =============================================================================
# 1. CLIENTES PF/PJ E PROTEÇÃO DO "CONSUMIDOR FINAL"
# =============================================================================

def test_clientes_insercao_protecao_consumidor_final_e_sqli(env4):
    fake = env4
    client = _client_logado(fake)

    r_list = client.get('/clientes')
    assert r_list.status_code == 200
    assert 'Consumidor Final' in r_list.text
    csrf_tok = _csrf(r_list.text)

    # Cadastra cliente PJ
    r_add = client.post(
        '/clientes',
        data={
            'csrf': csrf_tok,
            'person_type': 'PJ',
            'code': 'CLI-0010',
            'name': 'FGG Tech LTDA',
            'document': '12.345.678/0001-99',
            'email': 'contato@fggtech.com',
            'phone': '11999990000',
        },
        follow_redirects=False,
    )
    assert r_add.status_code == 303
    assert len(fake.customers) == 2
    assert fake.customers[1]['name'] == 'FGG Tech LTDA'

    # Tentar editar "Consumidor Final" -> bloqueado e mantido intacto
    r_edit_cf = client.post(
        '/clientes/1/editar',
        data={'csrf': csrf_tok, 'person_type': 'PJ', 'name': 'Hackeado'},
        follow_redirects=False,
    )
    assert r_edit_cf.status_code == 303
    assert fake.customers[0]['name'] == 'Consumidor Final'

    # SQLi nos filtros de /clientes -> sempre parametrizado
    r_sqli = client.get('/clientes', params={'codigo': "CLI-0000' OR '1'='1", 'nome': "'; DROP TABLE customers;--"})
    assert r_sqli.status_code == 200
    for q_text, _ in fake.queries:
        assert "DROP TABLE" not in q_text
        assert "OR '1'='1" not in q_text


# =============================================================================
# 2. CATÁLOGO UNIFICADO (PRODUTO vs SERVIÇO + ALERTAS FISCAIS + MÓDULO BLOQUEADO)
# =============================================================================

def test_catalogo_produto_servico_alertas_fiscais_e_trava_modulo(env4, monkeypatch):
    fake = env4
    client = _client_logado(fake)

    r_it = client.get('/itens')
    assert r_it.status_code == 200
    csrf_tok = _csrf(r_it.text)

    # 1. Produto SEM NCM/CEST -> cadastra mas emite alerta fiscal de NF-e
    r_p1 = client.post(
        '/itens',
        data={
            'csrf': csrf_tok,
            'type': 'PRODUCT',
            'name': 'Teclado Mecânico',
            'sale_price': '250,00',
            'stock_quantity': '15',
            'ncm': '',
            'cest': '',
        },
        follow_redirects=True,
    )
    assert r_p1.status_code == 200
    assert 'Alerta fiscal' in r_p1.text
    assert 'NCM e CEST' in r_p1.text
    # Saldo inicial sempre 0 — movimentações ocorrem exclusivamente pelo Controle de Estoque (Kardex)
    assert fake.catalog_items[0]['stock_quantity'] == Decimal('0')

    # 2. Serviço -> força stock_quantity=0 e emite alerta fiscal de NFS-e se campos vazios
    r_s1 = client.post(
        '/itens',
        data={
            'csrf': csrf_tok,
            'type': 'SERVICE',
            'name': 'Manutenção Preventiva',
            'sale_price': '180,00',
            'stock_quantity': '999',  # deve ser ignorado para Serviço
        },
        follow_redirects=True,
    )
    assert r_s1.status_code == 200
    assert 'Alerta fiscal' in r_s1.text
    assert 'NFS-e' in r_s1.text
    assert fake.catalog_items[1]['type'] == 'SERVICE'
    assert fake.catalog_items[1]['stock_quantity'] == Decimal('0')

    # 3. Se módulo produtos_estoque estiver inativo -> 403 Forbidden
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda'}))
    assert client.get('/itens').status_code == 403


# =============================================================================
# 3. MOTOR FINANCEIRO (5 TOTAIS, PARCELAMENTO MÊS A MÊS E RECÁLCULO PROPORCIONAL)
# =============================================================================

def test_motor_financeiro_5_totais_parcelas_e_recalculo_manual():
    itens = [
        {'description': 'Mouse', 'code': 'PRD-1', 'quantity': '2', 'unit_price': '50.00'},
        {'description': 'Instalação', 'code': 'SRV-1', 'quantity': '1', 'unit_price': '25.00'},
    ]
    totais = FM.calcular_totais(itens, descontos='25.00', outras_despesas='0.00')
    assert totais.numero_itens == Decimal('3.000')
    assert totais.total_itens == Decimal('125.00')
    assert totais.descontos == Decimal('25.00')
    assert totais.outras_despesas == Decimal('0.00')
    assert totais.total_venda == Decimal('100.00')

    # Exemplo exato da especificação: 12/06 em 3x -> 12/06, 12/07, 12/08 com ajuste de centavos
    parcelas = FM.gerar_parcelas(totais.total_venda, 'INSTALLMENT', 3, data_base=date(2026, 6, 12))
    assert [p['due_date'] for p in parcelas] == [date(2026, 6, 12), date(2026, 7, 12), date(2026, 8, 12)]
    assert [p['amount'] for p in parcelas] == [Decimal('33.33'), Decimal('33.33'), Decimal('33.34')]
    assert sum(p['amount'] for p in parcelas) == Decimal('100.00')

    # Caso de borda: 31/01 em 3x -> 31/01, 28/02, 31/03
    p_jan = FM.gerar_parcelas(Decimal('300.00'), 'DUPLICATE', 3, data_base=date(2026, 1, 31))
    assert [p['due_date'] for p in p_jan] == [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)]

    # Recálculo proporcional: usuário trava parcela 1 em R$ 150,00 de um total de R$ 300,00 -> demais viram R$ 75,00
    p_jan[0]['amount'] = Decimal('150.00')
    p_jan[0]['is_locked_manual'] = True
    recalc = FM.recalcular_parcelas(Decimal('300.00'), p_jan)
    assert [p['amount'] for p in recalc] == [Decimal('150.00'), Decimal('75.00'), Decimal('75.00')]
    assert sum(p['amount'] for p in recalc) == Decimal('300.00')

    # À vista (CASH) gera sempre 1 parcela com a data atual e total_venda
    p_vista = FM.gerar_parcelas(Decimal('100.00'), 'CASH', 5, data_base=date(2026, 6, 12))
    assert len(p_vista) == 1
    assert p_vista[0]['amount'] == Decimal('100.00')
    assert p_vista[0]['due_date'] == date(2026, 6, 12)

    # Parcela travada excedendo total_venda -> ValueError
    p_jan[0]['amount'] = Decimal('350.00')
    with pytest.raises(ValueError, match='excede o Total da venda'):
        FM.recalcular_parcelas(Decimal('300.00'), p_jan)
