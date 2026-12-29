"""Testes da nova Frente de Caixa (layout estilo Bling):
  - 3 abas (Produto, Cliente, Pagamento), lista à direita e modais
  - Cadastro rápido de cliente via AJAX já vinculando ao DB
  - Finalização completa AJAX:
      * Falta de estoque (>5 itens) retorna 409 JSON (5 itens + tem_mais=True) SEM criar pedido
      * Venda válida cria Pedido FINALIZED + FC, lança Contas (PAID) e baixa Estoque no Kardex
"""
from __future__ import annotations

import json
import os
import re
from decimal import Decimal
from pathlib import Path

os.environ['COOKIE_SEGURO'] = '0'

from fastapi.testclient import TestClient

from app import config, db, security
from app.main import app

ROOT = Path(__file__).resolve().parent.parent


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


class FakeDBFC:
    def __init__(self):
        self.seg = security.novo_segredo_totp()
        self.user = {
            'id': 1,
            'name': 'Caixa Balcão',
            'email': 'caixa@loja.com',
            'role': 'OPERATOR',
            'password_hash': security.hash_senha('SenhaForte@123'),
            'totp_secret': security.cifrar(self.seg),
            'totp_enabled': True,
            'onboarding_completed': True,
            'recovery_codes_hashes': [],
            'is_active': True,
            'failed_login_attempts': 0,
            'locked_until': None,
        }
        self.customers = [
            {'id': 1, 'code': '0', 'person_type': 'PF', 'name': 'Consumidor Final', 'document': None, 'email': None, 'phone': None, 'is_system_default': True, 'deleted_at': None},
        ]
        # Item 1 tem saldo 10; itens 2..8 têm saldo 0 (7 itens sem estoque!)
        self.items = [
            {'id': 1, 'code': '1', 'gtin': '7891000100103', 'type': 'PRODUCT', 'name': 'Caneta Azul', 'sale_price': Decimal('5.00'), 'stock_quantity': Decimal('10'), 'deleted_at': None},
        ] + [
            {'id': i, 'code': str(i), 'gtin': None, 'type': 'PRODUCT', 'name': f'Sem Estoque {i}', 'sale_price': Decimal('10.00'), 'stock_quantity': Decimal('0'), 'deleted_at': None}
            for i in range(2, 9)
        ]
        self.orders: list[dict] = []
        self.order_items: list[dict] = []
        self.movements: list[dict] = []
        self.accounts: list[dict] = []
        self.payments: list[dict] = []
        self.seqs = {'seq_code_customers': 0, 'seq_code_sales_orders': 0}

    def _s(self, q) -> str:
        from psycopg import sql as psql
        if isinstance(q, psql.Composed):
            return ''.join(self._s(p) for p in q)
        if isinstance(q, psql.SQL):
            return q._obj
        if isinstance(q, psql.Identifier):
            return '.'.join(q._obj)
        return str(q)

    def um(self, banco, q, params=()):
        s = self._s(q)
        if 'FROM login_tentativas' in s:
            return {'n': 0}
        if 'nextval(%s)' in s:
            self.seqs[params[0]] = self.seqs.get(params[0], 0) + 1
            return {'prox': self.seqs[params[0]]}
        if 'WHERE code = %s' in s:
            return None
        if 'FROM users' in s:
            return self.user
        if 'FROM customers' in s and 'is_system_default = TRUE' in s:
            return self.customers[0]
        if 'FROM catalog_items WHERE id = %s' in s:
            return next((dict(i) for i in self.items if i['id'] == params[0]), None)
        return None

    def todos(self, banco, q, params=()):
        s = self._s(q)
        if 'FROM customers' in s:
            return list(self.customers)
        if 'FROM catalog_items' in s:
            return list(self.items)
        return []

    def exe(self, banco, q, params=()):
        s = self._s(q)
        if s.startswith('INSERT INTO customers'):
            novo = {
                'id': len(self.customers) + 1,
                'code': params[0],
                'person_type': params[1],
                'name': params[2],
                'document': params[3],
                'email': params[4],
                'phone': params[5],
                'is_system_default': False,
                'deleted_at': None,
            }
            self.customers.append(novo)
            return dict(novo)
        if s.startswith('INSERT INTO sales_orders'):
            # Valida que Jsonb(planned_payments) é 100% serializável em JSON (sem datetime.date/Decimal cru)
            json.dumps(params[7].obj if hasattr(params[7], 'obj') else params[7])
            oid = len(self.orders) + 1
            ped = {
                'id': oid,
                'code': params[0],
                'origin': params[1],
                'customer_id': params[2],
                'total_amount': params[11],
                'status': params[12],
                'financial_status': params[13],
                'stock_status': params[14],
            }
            self.orders.append(ped)
            return {'id': oid, 'code': params[0]}
        if s.startswith('INSERT INTO sales_order_items'):
            self.order_items.append({'order_id': params[0], 'item_id': params[1], 'qty': params[5]})
            return None
        if 'UPDATE catalog_items SET stock_quantity = %s WHERE id = %s' in s:
            for it in self.items:
                if it['id'] == params[1]:
                    it['stock_quantity'] = Decimal(str(params[0]))
            return None
        if s.startswith('INSERT INTO stock_movements'):
            self.movements.append({
                'item_id': params[0],
                'sales_order_id': params[1],
                'movement_type': params[3],
                'quantity': params[4],
                'balance_after': params[5],
                'notes': params[6],
            })
            return None
        if s.startswith('INSERT INTO accounts_receivable'):
            aid = len(self.accounts) + 1
            self.accounts.append({'id': aid, 'sales_order_id': params[0], 'amount': params[5], 'status': params[7]})
            return {'id': aid}
        if s.startswith('INSERT INTO account_payments'):
            self.payments.append({'account_id': params[0], 'paid_value': params[1]})
            return None
        return None


def test_frente_caixa_bling_cliente_rapido_modal_estoque_e_finalizacao_completa(monkeypatch):
    fake = FakeDBFC()
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda', 'frente_caixa', 'produtos_estoque', 'contas'}))

    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    csrf = _csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': csrf, 'email': 'caixa@loja.com', 'senha': 'SenhaForte@123'}, follow_redirects=False)
    client.post('/auth/2fa', data={'csrf': csrf, 'codigo': security.totp(fake.seg)}, follow_redirects=False)

    # 1. Tela Frente de Caixa renderiza as 3 abas, tabela à direita e modais
    r_fc = client.get('/frente-caixa')
    assert r_fc.status_code == 200
    for esperado in ('Produto (Alt+Z)', 'Cliente (Alt+C)', 'Pagamento (Alt+B)', '+ Novo Cliente', 'Finalizar Venda', 'modal-fc-falta-estoque'):
        assert esperado in r_fc.text
    csrf_fc = _csrf(r_fc.text)

    # 2. Cadastro rápido de cliente direto na Frente de Caixa
    r_cli = client.post(
        '/frente-caixa/cliente-rapido',
        data={
            'csrf': csrf_fc,
            'person_type': 'PF',
            'name': 'Marcos Balcão',
            'document': '12345678901',
            'phone': '11988887777',
            'email': 'marcos@balcao.com',
        },
    )
    assert r_cli.status_code == 200
    d_cli = r_cli.json()
    assert d_cli['ok'] is True
    assert d_cli['cliente']['name'] == 'Marcos Balcão'
    assert d_cli['cliente']['document'] == '123.456.789-01'
    assert d_cli['cliente']['phone'] == '(11) 98888-7777'

    # 3. Tentar finalizar com 7 produtos sem estoque -> HTTP 409 + 5 primeiros + tem_mais=True + NENHUM pedido criado
    itens_sem_est = [{'item_id': i, 'quantity': 1, 'unit_price': 10.0} for i in range(2, 9)]
    r_falta = client.post(
        '/frente-caixa/finalizar-ajax',
        data={'csrf': csrf_fc, 'customer_id': str(d_cli['cliente']['id']), 'itens_json': json.dumps(itens_sem_est)},
    )
    assert r_falta.status_code == 409
    d_falta = r_falta.json()
    assert d_falta['ok'] is False
    assert d_falta['tipo'] == 'falta_estoque'
    assert len(d_falta['itens']) == 5
    assert d_falta['tem_mais'] is True
    assert d_falta['restantes'] == 2
    assert len(fake.orders) == 0  # venda NÃO foi encerrada nem gravada!

    # 4. Finalizar venda válida (2 Canetas Azuis a R$ 5,00 = R$ 10,00 À vista)
    r_ok = client.post(
        '/frente-caixa/finalizar-ajax',
        data={
            'csrf': csrf_fc,
            'customer_id': str(d_cli['cliente']['id']),
            'itens_json': json.dumps([{'item_id': 1, 'quantity': 2, 'unit_price': 5.0}]),
        },
    )
    assert r_ok.status_code == 200
    d_ok = r_ok.json()
    assert d_ok['ok'] is True
    assert d_ok['redirect'] == '/pedidos'

    # Pedido nasce FINALIZED, origin=POS_COUNTER, Contas LAUNCHED (PAID), Estoque LAUNCHED (10 -> 8) no Kardex
    assert len(fake.orders) == 1
    assert fake.orders[0]['origin'] == 'POS_COUNTER'
    assert fake.orders[0]['status'] == 'FINALIZED'
    assert fake.orders[0]['financial_status'] == 'LAUNCHED'
    assert fake.orders[0]['stock_status'] == 'LAUNCHED'
    assert fake.items[0]['stock_quantity'] == Decimal('8')
    assert fake.movements[0]['notes'] == f"Pedido de venda nº {fake.orders[0]['code']} (Frente de Caixa)"
    assert fake.accounts[0]['status'] == 'PAID'
    assert len(fake.payments) == 1

    # Badge FC presente em pedidos.html
    pedidos_html = (ROOT / 'app' / 'templates' / 'pdv' / 'pedidos.html').read_text(encoding='utf-8')
    assert '>FC</span>' in pedidos_html
