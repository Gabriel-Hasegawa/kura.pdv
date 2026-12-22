"""Testes automatizados da Sprint 6 (Sprint Final):
  - Página Contas: 4 cores de badges (Pago, A receber, Atrasado, Recebido parcialmente),
    ID do pedido clicável, Baixa parcial inline, Baixa total modal, histórico de pagamentos
  - Trava checkModuleAccess (403) quando módulo `contas` está inativo
  - Worker: atualização automática de parcelas vencidas para OVERDUE
  - Relatórios no admin.*: acesso permitido a SUPER_ADMIN e bloqueado (403) para OPERATOR
  - Testes dinâmicos de SQL Injection em /contas e /relatorios
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

os.environ['COOKIE_SEGURO'] = '0'

import pytest
from fastapi.testclient import TestClient

from app import config, db, security, worker
from app.main import app


class FakeDBSprint6:
    def __init__(self):
        self.sa_seg = security.novo_segredo_totp()
        self.op_seg = security.novo_segredo_totp()
        self.users = [
            {
                'id': 1, 'name': 'Gerente Admin', 'cpf': '111.111.111-11', 'email': 'admin@loja.com',
                'role': 'SUPER_ADMIN', 'password_hash': security.hash_senha('SenhaForte@2026'),
                'totp_secret': security.cifrar(self.sa_seg), 'totp_enabled': True,
                'recovery_codes_hashes': [], 'invite_token': None, 'invite_expires_at': None,
                'onboarding_completed': True, 'failed_login_attempts': 0, 'locked_until': None, 'is_active': True,
            },
            {
                'id': 2, 'name': 'Caixa Operador', 'cpf': '222.222.222-22', 'email': 'op@loja.com',
                'role': 'OPERATOR', 'password_hash': security.hash_senha('SenhaForte@2026'),
                'totp_secret': security.cifrar(self.op_seg), 'totp_enabled': True,
                'recovery_codes_hashes': [], 'invite_token': None, 'invite_expires_at': None,
                'onboarding_completed': True, 'failed_login_attempts': 0, 'locked_until': None, 'is_active': True,
            },
        ]
        hoje = date.today()
        self.accounts = [
            {
                'id': 1, 'sales_order_id': 10, 'order_code': 'PED-0010', 'customer_id': 1,
                'customer_name': 'Cliente Pago', 'installment_number': 1, 'total_installments': 1,
                'due_date': hoje, 'amount': Decimal('100.00'), 'paid_amount': Decimal('100.00'), 'status': 'PAID',
            },
            {
                'id': 2, 'sales_order_id': 11, 'order_code': 'PED-0011', 'customer_id': 2,
                'customer_name': 'Cliente Futuro', 'installment_number': 1, 'total_installments': 2,
                'due_date': hoje + timedelta(days=15), 'amount': Decimal('200.00'), 'paid_amount': Decimal('0.00'), 'status': 'TO_RECEIVE',
            },
            {
                'id': 3, 'sales_order_id': 12, 'order_code': 'PED-0012', 'customer_id': 3,
                'customer_name': 'Cliente Vencido', 'installment_number': 1, 'total_installments': 1,
                'due_date': hoje - timedelta(days=5), 'amount': Decimal('150.00'), 'paid_amount': Decimal('0.00'), 'status': 'TO_RECEIVE',
            },
        ]
        self.payments = [
            {
                'id': 1, 'account_id': 1, 'paid_value': Decimal('100.00'),
                'payment_date': datetime.now(timezone.utc), 'payment_method': 'CASH',
                'registered_by_user_id': 2, 'registered_by': 'Caixa Operador', 'sales_order_id': 10,
            }
        ]
        self.vendas = [
            {
                'id': 10, 'code': 'PED-0010', 'origin': 'POS_COUNTER', 'status': 'FINALIZED',
                'financial_status': 'LAUNCHED', 'stock_status': 'LAUNCHED', 'total_amount': Decimal('100.00'),
                'created_at': datetime.now(timezone.utc), 'user_name': 'Caixa Operador', 'customer_name': 'Cliente Pago',
            }
        ]
        self.audit_logs: list[dict] = []
        self.queries: list[tuple[str, tuple]] = []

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
        if 'FROM accounts_receivable' in s and 'WHERE' in s:
            return next((dict(a) for a in self.accounts if a['id'] == params[0]), None)
        return None

    def todos(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if "UPDATE accounts_receivable SET status = 'OVERDUE'" in s:
            hoje = params[0]
            atualizadas = []
            for a in self.accounts:
                if a['status'] == 'TO_RECEIVE' and a['due_date'] < hoje:
                    a['status'] = 'OVERDUE'
                    atualizadas.append({'id': a['id']})
            return atualizadas
        if 'FROM accounts_receivable a' in s:
            return [dict(a) for a in self.accounts if a['status'] != 'CANCELED']
        if 'FROM account_payments p' in s and 'WHERE p.account_id = %s' in s:
            return [dict(p) for p in self.payments if p['account_id'] == params[0]]
        if 'FROM account_payments p' in s:
            return [dict(p) for p in self.payments]
        if 'FROM sales_orders o' in s:
            return [dict(v) for v in self.vendas]
        return []

    def exe(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if s.startswith('INSERT INTO account_payments'):
            acc = next(a for a in self.accounts if a['id'] == params[0])
            user = next(u for u in self.users if u['id'] == params[3])
            self.payments.append({
                'id': len(self.payments) + 1,
                'account_id': params[0],
                'paid_value': params[1],
                'payment_date': datetime.now(timezone.utc),
                'payment_method': params[2],
                'registered_by_user_id': params[3],
                'registered_by': user['name'],
                'sales_order_id': acc['sales_order_id'],
            })
            return None
        if 'UPDATE accounts_receivable SET paid_amount = %s, status = %s' in s:
            for a in self.accounts:
                if a['id'] == params[2]:
                    a['paid_amount'] = params[0]
                    a['status'] = params[1]
            return None
        if "UPDATE accounts_receivable SET paid_amount = %s, status = 'PAID'" in s:
            for a in self.accounts:
                if a['id'] == params[1]:
                    a['paid_amount'] = params[0]
                    a['status'] = 'PAID'
            return None
        if s.startswith('INSERT INTO audit_logs'):
            self.audit_logs.append({'action': params[0], 'target_table': params[1], 'target_id': params[2]})
            return {'id': len(self.audit_logs)}
        return None


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


def _logar(base_url: str, email: str, seg: str) -> TestClient:
    client = TestClient(app, base_url=base_url)
    c1 = _csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': c1, 'email': email, 'senha': 'SenhaForte@2026'}, follow_redirects=False)
    c2 = _csrf(client.get('/auth/2fa').text)
    client.post('/auth/2fa', data={'csrf': c2, 'codigo': security.totp(seg)}, follow_redirects=False)
    return client


@pytest.fixture
def env6(monkeypatch):
    fake = FakeDBSprint6()
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda', 'contas'}))
    return fake


def test_contas_badges_baixa_parcial_baixa_total_e_historico(env6, monkeypatch):
    fake = env6
    client = _logar('http://pdv.cliente.localhost', 'op@loja.com', fake.op_seg)

    # 1. Listagem exibe badges (Aprovado, A receber, Atrasado) e ID do pedido clicável
    r = client.get('/contas')
    assert r.status_code == 200
    assert 'badge-pago' in r.text and 'Aprovado' in r.text
    assert 'badge-receber' in r.text and 'A receber' in r.text
    assert 'badge-atrasado' in r.text and 'Atrasado' in r.text
    assert '/pedidos?codigo=PED-0010' in r.text
    csrf_tok = _csrf(r.text)

    # 2. Baixa parcial de R$ 80,00 na conta #2 (total R$ 200,00) -> status PARTIAL + badge-parcial
    r_bp = client.post('/contas/2/baixa-parcial', data={'csrf': csrf_tok, 'valor': '80,00'}, follow_redirects=True)
    assert r_bp.status_code == 200
    assert fake.accounts[1]['paid_amount'] == Decimal('80.00')
    assert fake.accounts[1]['status'] == 'PARTIAL'
    assert 'badge-parcial' in r_bp.text and 'Recebido parcialmente' in r_bp.text

    # 3. Tentativa de baixa parcial maior que o restante (R$ 150 > R$ 120) -> bloqueada!
    client.post('/contas/2/baixa-parcial', data={'csrf': csrf_tok, 'valor': '150,00'}, follow_redirects=False)
    assert fake.accounts[1]['paid_amount'] == Decimal('80.00')

    # 4. Baixa total na conta #2 -> quita os R$ 120,00 restantes e marca PAID
    r_bt = client.post('/contas/2/baixa-total', data={'csrf': csrf_tok}, follow_redirects=True)
    assert r_bt.status_code == 200
    assert fake.accounts[1]['paid_amount'] == Decimal('200.00')
    assert fake.accounts[1]['status'] == 'PAID'

    # 5. Histórico de pagamentos da conta #2 (ao clicar na linha) mostra as 2 baixas (80 + 120)
    r_hist = client.get('/contas/2/pagamentos')
    assert r_hist.status_code == 200
    pags = r_hist.json()['pagamentos']
    assert [p['paid_value'] for p in pags] == ['80.00', '120.00']

    # 6. Se módulo contas for desativado -> 403 Forbidden
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda'}))
    assert client.get('/contas').status_code == 403


def test_worker_marca_parcelas_vencidas_como_overdue(env6):
    fake = env6
    assert fake.accounts[2]['status'] == 'TO_RECEIVE'
    atualizadas = worker.atualizar_parcelas_atrasadas('kura_instancia')
    assert atualizadas == 1
    assert fake.accounts[2]['status'] == 'OVERDUE'
    assert fake.accounts[1]['status'] == 'TO_RECEIVE'  # futura segue A receber


def test_relatorios_admin_rbac_e_sqli(env6):
    fake = env6

    # OPERATOR bloqueado em admin.*/relatorios -> 403 Forbidden
    c_op = _logar('http://admin.cliente.localhost', 'op@loja.com', fake.op_seg)
    assert c_op.get('/relatorios').status_code == 403

    # SUPER_ADMIN acessa relatórios e filtros SQLi são parametrizados
    c_sa = _logar('http://admin.cliente.localhost', 'admin@loja.com', fake.sa_seg)
    r_rel = c_sa.get('/relatorios', params={'data_ini': "2026-01-01'; DROP TABLE sales_orders;--"})
    assert r_rel.status_code == 200
    assert 'PED-0010' in r_rel.text
    assert 'Caixa Operador' in r_rel.text

    for q_text, _ in fake.queries:
        assert 'DROP TABLE' not in q_text
