"""Testes do Módulo de Controle de Estoque (Kardex / extrato imutável):
  - Entrada, Saída (bloqueio saldo insuficiente) e Balanço (ajuste automático)
  - Bloqueio para itens do tipo Serviço e bloqueio de observação vazia
  - Observações automáticas exatas para Pedido, Frente de Caixa e Estorno
  - Filtros /estoque?item={código}, link clicável do pedido, menu ⋮ em Produtos
  - Trava de módulo `produtos_estoque` (403 Forbidden) e trigger de imutabilidade (migration 008)
"""
from __future__ import annotations

import os
import re
from decimal import Decimal
from pathlib import Path
import pytest

os.environ['COOKIE_SEGURO'] = '0'

from fastapi.testclient import TestClient

from app import config, db, estoque as EST, security
from app.main import app

ROOT = Path(__file__).resolve().parent.parent


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


class FakeDBKardex:
    def __init__(self):
        self.seg = security.novo_segredo_totp()
        self.user = {
            'id': 1,
            'name': 'Operador Estoque',
            'email': 'op@loja.com',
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
        self.items = [
            {'id': 1, 'code': '1', 'gtin': None, 'type': 'PRODUCT', 'name': 'Caneta Azul', 'sale_price': Decimal('5.00'), 'cost_price': None, 'stock_quantity': Decimal('12'), 'ncm': None, 'cest': None, 'cfop': None, 'origin': None, 'service_code_lc116': None, 'cnae': None, 'iss_rate': None, 'deleted_at': None},
            {'id': 2, 'code': '2', 'gtin': None, 'type': 'SERVICE', 'name': 'Manutenção', 'sale_price': Decimal('80.00'), 'cost_price': None, 'stock_quantity': Decimal('0'), 'ncm': None, 'cest': None, 'cfop': None, 'origin': None, 'service_code_lc116': None, 'cnae': None, 'iss_rate': None, 'deleted_at': None},
        ]
        self.movements: list[dict] = []
        self.audit: list[dict] = []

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
        if 'FROM users' in s:
            return self.user
        if 'FROM catalog_items WHERE id = %s' in s:
            return next((dict(i) for i in self.items if i['id'] == params[0] and i['deleted_at'] is None), None)
        return None

    def todos(self, banco, q, params=()):
        s = self._s(q)
        if 'FROM stock_movements m' in s:
            res = []
            for m in reversed(self.movements):
                it = next(i for i in self.items if i['id'] == m['item_id'])
                if '(lower(i.code) = lower(%s)' in s and str(params[0]).lower() != it['code'].lower():
                    continue
                if 'm.movement_type = %s' in s and m['movement_type'] not in params:
                    continue
                res.append({
                    'id': m['id'],
                    'item_id': m['item_id'],
                    'item_code': it['code'],
                    'item_name': it['name'],
                    'sales_order_id': m['sales_order_id'],
                    'order_code': m.get('order_code'),
                    'user_name': self.user['name'],
                    'movement_type': m['movement_type'],
                    'quantity': m['quantity'],
                    'balance_after': m['balance_after'],
                    'notes': m['notes'],
                    'created_at': '2026-12-28 11:40:00',
                })
            return res
        if 'FROM catalog_items' in s:
            if "type = 'PRODUCT'" in s:
                return [dict(i) for i in self.items if i['type'] == 'PRODUCT']
            return [dict(i) for i in self.items]
        return []

    def exe(self, banco, q, params=()):
        s = self._s(q)
        if 'UPDATE catalog_items SET stock_quantity = %s WHERE id = %s' in s:
            for i in self.items:
                if i['id'] == params[1]:
                    i['stock_quantity'] = Decimal(str(params[0]))
            return None
        if 'INSERT INTO stock_movements' in s:
            self.movements.append({
                'id': len(self.movements) + 1,
                'item_id': params[0],
                'sales_order_id': params[1],
                'order_code': '15' if params[1] else None,
                'user_id': params[2],
                'movement_type': params[3],
                'quantity': Decimal(str(params[4])),
                'balance_after': Decimal(str(params[5])),
                'notes': params[6],
            })
            return None
        if 'INSERT INTO audit_logs' in s:
            self.audit.append({'action': params[0], 'target_id': params[2]})
        return None


def _logar(client: TestClient, fake: FakeDBKardex):
    csrf = _csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': csrf, 'email': 'op@loja.com', 'senha': 'SenhaForte@123'}, follow_redirects=False)
    client.post('/auth/2fa', data={'csrf': csrf, 'codigo': security.totp(fake.seg)}, follow_redirects=False)


def test_kardex_entrada_saida_balanco_bloqueio_servico_e_observacao_obrigatoria(monkeypatch):
    fake = FakeDBKardex()
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda', 'produtos_estoque'}))

    # 1. Balanço: saldo atual 12 -> contado 10 -> ajuste automático -2, novo saldo 10
    res_bal = EST.registrar_movimento_estoque(
        'kura_teste',
        item_id=1,
        user_id=1,
        movement_type='BALANCE',
        valor=Decimal('10'),
        notes='Inventário mensal da prateleira',
    )
    assert res_bal['quantity'] == Decimal('-2')
    assert res_bal['balance_after'] == Decimal('10')
    assert fake.items[0]['stock_quantity'] == Decimal('10')

    # 2. Entrada: +5 -> novo saldo 15
    res_in = EST.registrar_movimento_estoque(
        'kura_teste',
        item_id=1,
        user_id=1,
        movement_type='IN',
        valor=Decimal('5'),
        notes='Compra fornecedor NF 500',
    )
    assert res_in['balance_after'] == Decimal('15')

    # 3. Saída acima do saldo (20 > 15) é bloqueada sem alterar saldo
    with pytest.raises(ValueError, match='Saldo insuficiente'):
        EST.registrar_movimento_estoque(
            'kura_teste', item_id=1, user_id=1, movement_type='OUT', valor=Decimal('20'), notes='Tentativa inválida'
        )
    assert fake.items[0]['stock_quantity'] == Decimal('15')

    # 4. Serviço (id=2) é estritamente bloqueado
    with pytest.raises(ValueError, match='Serviços não possuem estoque'):
        EST.registrar_movimento_estoque(
            'kura_teste', item_id=2, user_id=1, movement_type='IN', valor=Decimal('1'), notes='Teste serviço'
        )

    # 5. Observação vazia é bloqueada
    with pytest.raises(ValueError, match='observação'):
        EST.registrar_movimento_estoque(
            'kura_teste', item_id=1, user_id=1, movement_type='IN', valor=Decimal('1'), notes='   '
        )

    # 6. Observações automáticas exatas para vendas e estorno
    assert EST.observacao_venda({'code': '15', 'origin': 'DIRECT'}) == 'Pedido de venda nº 15'
    assert EST.observacao_venda({'code': '16', 'origin': 'POS_COUNTER'}) == 'Pedido de venda nº 16 (Frente de Caixa)'
    assert EST.observacao_estorno({'code': '15'}) == 'Estorno — Cancelamento do Pedido de venda nº 15'

    # 7. Rota web /estoque?item=1, link clicável para pedido e menu ⋮ em /itens
    EST.registrar_movimento_estoque(
        'kura_teste',
        item_id=1,
        user_id=1,
        movement_type='OUT',
        valor=Decimal('3'),
        notes='Pedido de venda nº 15',
        sales_order_id=15,
    )
    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    _logar(client, fake)

    r_est = client.get('/estoque?item=1')
    assert r_est.status_code == 200
    assert 'Controle de Estoque (Kardex)' in r_est.text
    assert 'Inventário mensal da prateleira' in r_est.text
    assert '/pedidos?codigo=15' in r_est.text
    assert 'Balanço' in r_est.text

    # Tela /itens mostra "Movimentar estoque" e "Controle de estoque" apenas para Produto (1 vez, não para Serviço)
    # e não possui mais campo manual de stock_quantity no modal de cadastro/edição
    r_itens = client.get('/itens')
    assert r_itens.status_code == 200
    assert r_itens.text.count('Movimentar estoque') == 1
    assert '/estoque?item=1' in r_itens.text
    assert '/estoque?item=2' not in r_itens.text
    assert 'id="stock_quantity"' not in r_itens.text


def test_kardex_trava_modulo_403_e_migration_imutavel(monkeypatch):
    fake = FakeDBKardex()
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    # Sem o módulo produtos_estoque contratado
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda'}))

    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    _logar(client, fake)

    assert client.get('/estoque').status_code == 403
    csrf = _csrf(client.get('/clientes').text)
    r_post = client.post(
        '/estoque/movimentar',
        data={'csrf': csrf, 'item_id': '1', 'movement_type': 'IN', 'quantity': '5', 'notes': 'Teste'},
    )
    assert r_post.status_code == 403

    # Verifica migration 008 (imutabilidade + BALANCE + balance_after + notes)
    mig008 = (ROOT / 'app' / 'migrations' / '008_kardex_estoque.sql').read_text(encoding='utf-8')
    assert 'balance_after' in mig008
    assert 'notes' in mig008
    assert "'BALANCE'" in mig008
    assert 'trg_stock_movements_imutavel' in mig008


def test_modal_falta_estoque_pedido_lista_ate_5_itens_e_exibe_e_mais(monkeypatch):
    """Ao tentar lançar estoque com >5 itens faltantes, exibe modal com os 5 primeiros + '... e mais'."""
    from types import SimpleNamespace
    from app import pedidos_venda as PV

    fake = FakeDBKardex()
    # Cria 7 produtos com saldo 0
    fake.items = [
        {
            'id': idx,
            'code': str(idx),
            'gtin': None,
            'type': 'PRODUCT',
            'name': f'Produto Falta {idx}',
            'sale_price': Decimal('10.00'),
            'cost_price': None,
            'stock_quantity': Decimal('0'),
            'deleted_at': None,
        }
        for idx in range(1, 8)
    ]
    monkeypatch.setattr(db, 'um', fake.um)

    # 1. Verifica coleta de todos os 7 faltantes
    itens_ped = [
        {'item_id': idx, 'code': str(idx), 'description': f'Produto Falta {idx}', 'quantity': Decimal('2')}
        for idx in range(1, 8)
    ]
    faltantes = PV._verificar_faltas_estoque('kura_teste', itens_ped)
    assert len(faltantes) == 7

    # 2. Cenário com 3 faltantes -> lista os 3, tem_mais=False
    req3 = SimpleNamespace(session={})
    PV._registrar_modal_falta_estoque(req3, '10', faltantes[:3])
    m3 = req3.session['falta_estoque_modal']
    assert len(m3['itens']) == 3
    assert m3['tem_mais'] is False

    # 3. Cenário com 7 faltantes -> exibe apenas os 5 primeiros + tem_mais=True (restantes=2)
    req7 = SimpleNamespace(session={})
    PV._registrar_modal_falta_estoque(req7, '11', faltantes)
    m7 = req7.session['falta_estoque_modal']
    assert len(m7['itens']) == 5
    assert [i['code'] for i in m7['itens']] == ['1', '2', '3', '4', '5']
    assert m7['tem_mais'] is True
    assert m7['restantes'] == 2

    # 4. Template pedidos.html possui o modal e o texto "... e mais"
    pedidos_html = (ROOT / 'app' / 'templates' / 'pdv' / 'pedidos.html').read_text(encoding='utf-8')
    assert 'id="modal-falta-estoque"' in pedidos_html
    assert '... e mais' in pedidos_html
