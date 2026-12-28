"""Testes automatizados da Sprint 5:
  - Proposta Comercial (2 descrições obrigatórias, sem estoque/contas, conversão em Pedido)
  - Frente de Caixa (Consumidor Final automático, tag Frente de Caixa, pagamento À vista, redirect /pedidos)
  - Pedidos de Venda: 6 opções do dropdown (Lançar contas, Lançar estoque com bloqueio por saldo,
    Gerar NF desativado, Finalizar com independência, Cancelar com rollback total, Em aberto condicional)
  - Controle de Estoque (entrada IN, saída OUT, estorno ROLLBACK) + SQLi nos filtros
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal

os.environ['COOKIE_SEGURO'] = '0'

import pytest
from fastapi.testclient import TestClient

from app import config, db, security
from app.main import app


class FakeDBSprint5:
    def __init__(self):
        seg = security.novo_segredo_totp()
        self.op_seg = seg
        self.users = [{
            'id': 1,
            'name': 'Vendedor PDV',
            'cpf': '111.222.333-44',
            'email': 'vendedor@loja.com',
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
            'name': 'Consumidor Final',
            'is_system_default': True,
            'deleted_at': None,
        }]
        self.catalog_items = [
            {'id': 1, 'code': 'PRD-01', 'type': 'PRODUCT', 'name': 'Teclado', 'sale_price': Decimal('100.00'), 'stock_quantity': Decimal('5'), 'deleted_at': None},
            {'id': 2, 'code': 'SRV-01', 'type': 'SERVICE', 'name': 'Instalação', 'sale_price': Decimal('50.00'), 'stock_quantity': Decimal('0'), 'deleted_at': None},
        ]
        self.proposals: list[dict] = []
        self.proposal_items: list[dict] = []
        self.sales_orders: list[dict] = []
        self.sales_order_items: list[dict] = []
        self.accounts_receivable: list[dict] = []
        self.account_payments: list[dict] = []
        self.stock_movements: list[dict] = []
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

    def _cust_name(self, cid: int) -> str:
        c = next((x for x in self.customers if x['id'] == cid), None)
        return c['name'] if c else ''

    def um(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if 'FROM users WHERE id = %s' in s:
            return next((dict(u) for u in self.users if u['id'] == params[0]), None)
        if 'FROM users WHERE lower(email) = lower(%s)' in s:
            return next((dict(u) for u in self.users if u['email'].lower() == (params[0] or '').lower()), None)
        if 'FROM customers WHERE is_system_default = TRUE' in s:
            return dict(self.customers[0])
        if 'FROM catalog_items WHERE id = %s' in s:
            return next((dict(i) for i in self.catalog_items if i['id'] == params[0] and i['deleted_at'] is None), None)
        if 'FROM proposals WHERE id = %s' in s:
            return next((dict(p) for p in self.proposals if p['id'] == params[0] and p['deleted_at'] is None), None)
        if 'FROM sales_orders WHERE id = %s' in s:
            return next((dict(o) for o in self.sales_orders if o['id'] == params[0] and o['deleted_at'] is None), None)
        return None

    def todos(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if 'FROM proposals p' in s:
            return [dict(p, customer_name=self._cust_name(p['customer_id'])) for p in reversed(self.proposals)]
        if 'FROM proposal_items WHERE proposal_id = %s' in s:
            return [dict(i) for i in self.proposal_items if i['proposal_id'] == params[0]]
        if 'FROM sales_orders o' in s:
            return [dict(o, customer_name=self._cust_name(o['customer_id'])) for o in reversed(self.sales_orders)]
        if 'FROM sales_order_items WHERE sales_order_id = %s' in s:
            return [dict(i) for i in self.sales_order_items if i['sales_order_id'] == params[0] and i['item_type'] == 'PRODUCT']
        if 'FROM customers WHERE deleted_at IS NULL' in s:
            return [dict(c) for c in self.customers]
        if 'FROM catalog_items' in s:
            return [dict(i) for i in self.catalog_items if i['deleted_at'] is None]
        if 'FROM stock_movements m' in s:
            out = []
            for m in reversed(self.stock_movements):
                it = next(i for i in self.catalog_items if i['id'] == m['item_id'])
                out.append(dict(m, item_code=it['code'], item_name=it['name'], order_code='', user_name='Vendedor PDV'))
            return out
        return []

    def exe(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if s.startswith('INSERT INTO proposals '):
            pid = len(self.proposals) + 1
            rec = {
                'id': pid,
                'code': params[0],
                'customer_id': params[1],
                'user_id': params[2],
                'public_description': params[3],
                'internal_notes': params[4],
                'discount_amount': params[5],
                'other_expenses': params[6],
                'items_total': params[7],
                'total_amount': params[8],
                'status': params[9],
                'created_at': datetime.now(timezone.utc),
                'deleted_at': None,
            }
            self.proposals.append(rec)
            return dict(rec)
        if s.startswith('INSERT INTO proposal_items'):
            self.proposal_items.append({
                'proposal_id': params[0], 'item_id': params[1], 'item_type': params[2],
                'description': params[3], 'code': params[4], 'quantity': params[5],
                'unit_price': params[6], 'total_price': params[7],
            })
            return None
        if "UPDATE proposals SET status = 'CONVERTED'" in s:
            for p in self.proposals:
                if p['id'] == params[0]:
                    p['status'] = 'CONVERTED'
            return None
        if s.startswith('INSERT INTO sales_orders '):
            oid = len(self.sales_orders) + 1
            if 'VALUES (%s, %s, NULL,' in s:
                rec = {
                    'id': oid, 'code': params[0], 'origin': params[1], 'proposal_id': None,
                    'customer_id': params[2], 'user_id': params[3], 'public_description': params[4],
                    'internal_notes': params[5], 'payment_type': params[6], 'discount_amount': params[7],
                    'other_expenses': params[8], 'items_total': params[9], 'total_amount': params[10],
                    'status': params[11], 'financial_status': params[12], 'stock_status': params[13],
                    'fiscal_status': params[14], 'created_at': datetime.now(timezone.utc), 'deleted_at': None,
                }
            else:
                has_pp = 'planned_payments' in s
                off = 1 if has_pp else 0
                rec = {
                    'id': oid, 'code': params[0], 'origin': params[1], 'proposal_id': params[2],
                    'customer_id': params[3], 'user_id': params[4], 'public_description': params[5],
                    'internal_notes': params[6], 'payment_type': params[7],
                    'planned_payments': (params[8].obj if hasattr(params[8], 'obj') else params[8]) if has_pp else [],
                    'discount_amount': params[8 + off], 'other_expenses': params[9 + off],
                    'items_total': params[10 + off], 'total_amount': params[11 + off],
                    'status': params[12 + off], 'financial_status': params[13 + off],
                    'stock_status': params[14 + off], 'fiscal_status': params[15 + off],
                    'created_at': datetime.now(timezone.utc), 'deleted_at': None,
                }
            self.sales_orders.append(rec)
            return dict(rec)
        if s.startswith('INSERT INTO sales_order_items'):
            self.sales_order_items.append({
                'sales_order_id': params[0], 'item_id': params[1], 'item_type': params[2],
                'description': params[3], 'code': params[4], 'quantity': params[5],
                'unit_price': params[6], 'total_price': params[7],
            })
            return None
        if s.startswith('INSERT INTO accounts_receivable'):
            aid = len(self.accounts_receivable) + 1
            rec = {
                'id': aid, 'sales_order_id': params[0], 'customer_id': params[1],
                'installment_number': params[2], 'total_installments': params[3],
                'due_date': params[4], 'amount': params[5], 'paid_amount': params[6],
                'status': params[7], 'is_locked_manual': params[8],
            }
            self.accounts_receivable.append(rec)
            return {'id': aid}
        if s.startswith('INSERT INTO account_payments'):
            self.account_payments.append({'account_id': params[0], 'paid_value': params[1], 'payment_method': params[2]})
            return None
        if 'UPDATE catalog_items SET stock_quantity = %s WHERE id = %s' in s:
            for it in self.catalog_items:
                if it['id'] == params[1]:
                    it['stock_quantity'] = Decimal(str(params[0]))
            return None
        if 'UPDATE catalog_items SET stock_quantity = stock_quantity - %s' in s:
            for it in self.catalog_items:
                if it['id'] == params[1]:
                    it['stock_quantity'] -= Decimal(str(params[0]))
            return None
        if 'UPDATE catalog_items SET stock_quantity = stock_quantity + %s' in s:
            for it in self.catalog_items:
                if it['id'] == params[1]:
                    it['stock_quantity'] += Decimal(str(params[0]))
            return None
        if s.startswith('INSERT INTO stock_movements'):
            if 'balance_after' in s:
                self.stock_movements.append({
                    'id': len(self.stock_movements) + 1,
                    'item_id': params[0],
                    'sales_order_id': params[1],
                    'user_id': params[2],
                    'movement_type': params[3],
                    'quantity': params[4],
                    'balance_after': params[5],
                    'notes': params[6],
                    'created_at': datetime.now(timezone.utc),
                })
                return None
            mtype = 'OUT' if "'OUT'" in s else ('ROLLBACK' if "'ROLLBACK'" in s else 'IN')
            if 'NULL' in s:
                self.stock_movements.append({'id': len(self.stock_movements) + 1, 'item_id': params[0], 'sales_order_id': None, 'user_id': params[1], 'movement_type': mtype, 'quantity': params[2], 'created_at': datetime.now(timezone.utc)})
            else:
                self.stock_movements.append({'id': len(self.stock_movements) + 1, 'item_id': params[0], 'sales_order_id': params[1], 'user_id': params[2], 'movement_type': mtype, 'quantity': params[3], 'created_at': datetime.now(timezone.utc)})
            return None
        if "UPDATE sales_orders SET payment_type = %s, financial_status = 'LAUNCHED'" in s:
            for o in self.sales_orders:
                if o['id'] == params[1]:
                    o['payment_type'] = params[0]
                    o['financial_status'] = 'LAUNCHED'
            return None
        if "UPDATE sales_orders SET stock_status = 'LAUNCHED'" in s:
            for o in self.sales_orders:
                if o['id'] == params[0]:
                    o['stock_status'] = 'LAUNCHED'
            return None
        if "UPDATE sales_orders SET stock_status = 'PENDING'" in s:
            for o in self.sales_orders:
                if o['id'] == params[0]:
                    o['stock_status'] = 'PENDING'
            return None
        if "UPDATE sales_orders SET financial_status = 'PENDING'" in s:
            for o in self.sales_orders:
                if o['id'] == params[0]:
                    o['financial_status'] = 'PENDING'
            return None
        if "UPDATE sales_orders SET status = 'FINALIZED'" in s:
            for o in self.sales_orders:
                if o['id'] == params[0]:
                    o['status'] = 'FINALIZED'
            return None
        if "UPDATE sales_orders SET status = 'CANCELED'" in s:
            for o in self.sales_orders:
                if o['id'] == params[0]:
                    o['status'] = 'CANCELED'
            return None
        if "UPDATE sales_orders SET status = 'OPEN'" in s:
            for o in self.sales_orders:
                if o['id'] == params[0]:
                    o['status'] = 'OPEN'
            return None
        if "UPDATE accounts_receivable SET status = 'CANCELED'" in s:
            for a in self.accounts_receivable:
                if a['sales_order_id'] == params[0]:
                    a['status'] = 'CANCELED'
            return None
        if s.startswith('INSERT INTO audit_logs'):
            self.audit_logs.append({'action': params[0], 'target_table': params[1], 'target_id': params[2]})
            return {'id': len(self.audit_logs)}
        return None


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


def _logar(fake: FakeDBSprint5) -> TestClient:
    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    c1 = _csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': c1, 'email': 'vendedor@loja.com', 'senha': 'SenhaForte@2026'}, follow_redirects=False)
    c2 = _csrf(client.get('/auth/2fa').text)
    client.post('/auth/2fa', data={'csrf': c2, 'codigo': security.totp(fake.op_seg)}, follow_redirects=False)
    return client


@pytest.fixture
def env5(monkeypatch):
    fake = FakeDBSprint5()
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(
        config,
        'MODULOS_ATIVOS',
        frozenset({'clientes', 'pedidos_venda', 'produtos_estoque', 'proposta_comercial', 'frente_caixa', 'contas'}),
    )
    return fake


def test_proposta_comercial_sem_estoque_e_conversao_em_pedido(env5):
    fake = env5
    client = _logar(fake)
    csrf_tok = _csrf(client.get('/propostas').text)

    itens = json.dumps([
        {'item_id': 1, 'quantity': 2, 'unit_price': 100},
        {'item_id': 2, 'quantity': 1, 'unit_price': 50},
    ])
    # Sem descrição interna -> rejeitado (não cria proposta)
    client.post(
        '/propostas',
        data={'csrf': csrf_tok, 'public_description': 'Pública', 'internal_notes': '', 'itens_json': itens},
        follow_redirects=False,
    )
    assert len(fake.proposals) == 0

    # Com ambas as descrições -> cria proposta SEM mexer em estoque nem contas
    client.post(
        '/propostas',
        data={
            'csrf': csrf_tok,
            'public_description': 'Orçamento completo de teclados + instalação',
            'internal_notes': 'Link fornecedor: https://exemplo.com/teclado',
            'discount_amount': '10.00',
            'itens_json': itens,
        },
        follow_redirects=False,
    )
    assert len(fake.proposals) == 1
    assert fake.proposals[0]['customer_id'] == 1  # Consumidor Final automático
    assert fake.proposals[0]['total_amount'] == Decimal('240.00')
    assert fake.catalog_items[0]['stock_quantity'] == Decimal('5')  # estoque intacto
    assert len(fake.accounts_receivable) == 0  # sem contas

    # Converter proposta em Pedido de Venda -> herda itens, totais e ambas as descrições
    r_conv = client.post('/propostas/1/converter', data={'csrf': csrf_tok}, follow_redirects=False)
    assert r_conv.status_code == 303
    assert r_conv.headers['location'] == '/pedidos'
    assert fake.proposals[0]['status'] == 'CONVERTED'
    assert len(fake.sales_orders) == 1
    ped = fake.sales_orders[0]
    assert ped['origin'] == 'PROPOSAL'
    assert ped['public_description'] == 'Orçamento completo de teclados + instalação'
    assert ped['internal_notes'] == 'Link fornecedor: https://exemplo.com/teclado'
    assert ped['total_amount'] == Decimal('240.00')


def test_frente_caixa_redireciona_pedidos_com_tag_e_a_vista(env5):
    fake = env5
    client = _logar(fake)
    csrf_tok = _csrf(client.get('/frente-caixa').text)

    r_fin = client.post(
        '/frente-caixa/finalizar',
        data={'csrf': csrf_tok, 'customer_id': '', 'itens_json': json.dumps([{'item_id': 1, 'quantity': 1, 'unit_price': 100}])},
        follow_redirects=False,
    )
    assert r_fin.status_code == 303
    assert r_fin.headers['location'] == '/pedidos'
    assert len(fake.sales_orders) == 1
    assert fake.sales_orders[0]['origin'] == 'POS_COUNTER'
    assert fake.sales_orders[0]['payment_type'] == 'CASH'
    assert fake.sales_orders[0]['customer_id'] == 1  # Consumidor Final

    # Página /pedidos exibe a tag "Frente de Caixa"
    r_ped = client.get('/pedidos')
    assert 'Frente de Caixa' in r_ped.text


def test_pedidos_estoque_saldo_insuficiente_rollback_independencia_e_reabertura(env5):
    fake = env5
    client = _logar(fake)
    csrf_tok = _csrf(client.get('/frente-caixa').text)

    # 1. Pedido com 10 teclados (mas estoque só tem 5) -> Lançar estoque BLOQUEIA com mensagem exata!
    client.post(
        '/frente-caixa/finalizar',
        data={'csrf': csrf_tok, 'itens_json': json.dumps([{'item_id': 1, 'quantity': 10, 'unit_price': 100}])},
        follow_redirects=False,
    )
    r_est_err = client.post('/pedidos/1/lancar-estoque', data={'csrf': csrf_tok}, follow_redirects=True)
    assert "Lançamento inválido por falta do item &#39;PRD-01/Teclado&#39; da lista" in r_est_err.text or \
           "Lançamento inválido por falta do item 'PRD-01/Teclado' da lista" in r_est_err.text
    assert fake.catalog_items[0]['stock_quantity'] == Decimal('5')  # nada foi baixado
    assert fake.sales_orders[0]['stock_status'] == 'PENDING'

    # 2. Independência: pode lançar SOMENTE Contas (CASH -> já entra PAID) e Finalizar sem lançar estoque
    client.post('/pedidos/1/lancar-contas', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.sales_orders[0]['financial_status'] == 'LAUNCHED'
    assert len(fake.accounts_receivable) == 1
    assert fake.accounts_receivable[0]['status'] == 'PAID'
    assert len(fake.account_payments) == 1

    client.post('/pedidos/1/finalizar', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.sales_orders[0]['status'] == 'FINALIZED'

    # 3. Opção "Em aberto" reabre pedido FINALIZED
    r_list_fin = client.get('/pedidos')
    assert '6. Em aberto' in r_list_fin.text
    client.post('/pedidos/1/reabrir', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.sales_orders[0]['status'] == 'OPEN'

    # 4. Pedido 2 com 3 teclados (saldo=5): lança estoque + contas -> depois CANCELA -> ROLLBACK total!
    client.post(
        '/frente-caixa/finalizar',
        data={'csrf': csrf_tok, 'itens_json': json.dumps([{'item_id': 1, 'quantity': 3, 'unit_price': 100}])},
        follow_redirects=False,
    )
    client.post('/pedidos/2/lancar-estoque', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.catalog_items[0]['stock_quantity'] == Decimal('2')  # 5 - 3 = 2
    assert fake.sales_orders[1]['stock_status'] == 'LAUNCHED'

    client.post('/pedidos/2/lancar-contas', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.sales_orders[1]['financial_status'] == 'LAUNCHED'

    # Cancelar -> devolve 3 teclados (volta para 5), registra ROLLBACK em stock_movements e cancela contas!
    client.post('/pedidos/2/cancelar', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.sales_orders[1]['status'] == 'CANCELED'
    assert fake.sales_orders[1]['stock_status'] == 'PENDING'
    assert fake.sales_orders[1]['financial_status'] == 'PENDING'
    assert fake.catalog_items[0]['stock_quantity'] == Decimal('5')
    assert any(m['movement_type'] == 'ROLLBACK' and m['sales_order_id'] == 2 for m in fake.stock_movements)
    assert all(a['status'] == 'CANCELED' for a in fake.accounts_receivable if a['sales_order_id'] == 2)


def test_estoque_entrada_manual_e_sqli_filtros(env5):
    fake = env5
    client = _logar(fake)
    csrf_tok = _csrf(client.get('/estoque').text)

    # Entrada manual de +10 unidades -> 5 + 10 = 15
    client.post('/estoque/entrada', data={'csrf': csrf_tok, 'item_id': '1', 'quantity': '10'}, follow_redirects=False)
    assert fake.catalog_items[0]['stock_quantity'] == Decimal('15')
    assert any(m['movement_type'] == 'IN' and m['quantity'] == Decimal('10') for m in fake.stock_movements)

    # SQLi nos filtros de /propostas, /pedidos e /estoque -> parametrizado
    for rota in ('/propostas', '/pedidos', '/estoque'):
        r = client.get(rota, params={'codigo': "X' OR '1'='1", 'nome': "'; DROP TABLE sales_orders;--"})
        assert r.status_code == 200
    for q_text, _ in fake.queries:
        assert 'DROP TABLE' not in q_text
        assert "OR '1'='1" not in q_text
