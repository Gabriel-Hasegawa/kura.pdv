"""Testes das regras de Pagamentos Mistos (À vista, Depósito, Duplicata),
arredondamento de centavos na 1ª parcela e trava de soma exata no Lançar Contas.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import pytest

from app import financeiro_motor as FM


def test_divisao_centavos_na_primeira_parcela_e_recalculo():
    # R$ 100,00 dividido em 3 -> 1ª parcela recebe +0,01 (33.34, 33.33, 33.33)
    parcelas = [
        {'amount': Decimal('0'), 'is_locked_manual': False},
        {'amount': Decimal('0'), 'is_locked_manual': False},
        {'amount': Decimal('0'), 'is_locked_manual': False},
    ]
    res = FM.dividir_parcelas_primeiro_centavo(Decimal('100.00'), parcelas)
    assert [p['amount'] for p in res] == [Decimal('33.34'), Decimal('33.33'), Decimal('33.33')]
    assert sum(p['amount'] for p in res) == Decimal('100.00')

    # Alterando parcela 1 para 400 de um total de 1000 -> demais dividem os 600 restantes (300 + 300)
    res2 = FM.dividir_parcelas_primeiro_centavo(
        Decimal('1000.00'),
        [
            {'amount': Decimal('400.00'), 'is_locked_manual': True},
            {'amount': Decimal('0'), 'is_locked_manual': False},
            {'amount': Decimal('0'), 'is_locked_manual': False},
        ],
    )
    assert [p['amount'] for p in res2] == [Decimal('400.00'), Decimal('300.00'), Decimal('300.00')]


def test_trava_soma_exata_pagamentos_mistos():
    hoje = date.today()
    # Exemplo exato: pedido R$ 1000,00 com 500,00 + 499,99 = 999,99 -> BLOQUEADO!
    with pytest.raises(ValueError, match='exatamente igual ao total do pedido'):
        FM.validar_pagamentos_mistos(
            Decimal('1000.00'),
            [
                {'payment_method': 'CASH', 'due_date': hoje, 'amount': '500.00'},
                {'payment_method': 'DUPLICATE', 'due_date': hoje + timedelta(days=30), 'amount': '499.99'},
            ],
        )

    # Soma exata R$ 500,00 (À vista) + R$ 500,00 (Duplicata) = R$ 1000,00 -> ACEITO!
    ok = FM.validar_pagamentos_mistos(
        Decimal('1000.00'),
        [
            {'payment_method': 'CASH', 'due_date': hoje, 'amount': '500.00'},
            {'payment_method': 'DUPLICATE', 'due_date': hoje + timedelta(days=30), 'amount': '500.00'},
        ],
    )
    assert len(ok) == 2
    assert ok[0]['payment_method'] == 'CASH'
    assert ok[1]['payment_method'] == 'DUPLICATE'
    assert sum(p['amount'] for p in ok) == Decimal('1000.00')

    # Depósito também é aceito; método fora das 3 opções é rejeitado
    ok_dep = FM.validar_pagamentos_mistos(
        Decimal('250.00'),
        [{'payment_method': 'DEPOSIT', 'due_date': hoje + timedelta(days=5), 'amount': '250.00'}],
    )
    assert ok_dep[0]['payment_method'] == 'DEPOSIT'

    with pytest.raises(ValueError, match='forma de pagamento inválida'):
        FM.validar_pagamentos_mistos(
            Decimal('250.00'),
            [{'payment_method': 'BOLETO', 'due_date': hoje, 'amount': '250.00'}],
        )


def test_estorno_individual_e_travas_de_edicao_no_pedido(monkeypatch):
    import json
    import os
    import re
    os.environ['COOKIE_SEGURO'] = '0'
    from fastapi.testclient import TestClient
    from app import config, db, security
    from app.main import app
    from tests.teste_sprint5_comercial_rollback import FakeDBSprint5

    fake = FakeDBSprint5()
    orig_exe = fake.exe

    def exe_ext(banco, q, params=()):
        s = fake._sql(q)
        if 'UPDATE sales_orders SET payment_type = %s, planned_payments = %s WHERE id = %s' in s:
            pp = params[1].obj if hasattr(params[1], 'obj') else params[1]
            for o in fake.sales_orders:
                if o['id'] == params[2]:
                    o['payment_type'] = params[0]
                    o['planned_payments'] = pp
            return None
        if 'UPDATE sales_orders SET customer_id = %s, public_description = %s' in s:
            pp = params[4].obj if hasattr(params[4], 'obj') else params[4]
            for o in fake.sales_orders:
                if o['id'] == params[10]:
                    o['public_description'] = params[1]
                    o['payment_type'] = params[3]
                    o['planned_payments'] = pp
                    o['total_amount'] = params[8]
            return None
        return orig_exe(banco, q, params)

    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', exe_ext)
    monkeypatch.setattr(
        config,
        'MODULOS_ATIVOS',
        frozenset({'clientes', 'pedidos_venda', 'produtos_estoque', 'frente_caixa', 'contas'}),
    )

    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    def _csrf(html):
        return re.search(r'name="csrf"\s+value="([^"]+)"', html).group(1)

    c1 = _csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': c1, 'email': 'vendedor@loja.com', 'senha': 'SenhaForte@2026'}, follow_redirects=False)
    c2 = _csrf(client.get('/auth/2fa').text)
    client.post('/auth/2fa', data={'csrf': c2, 'codigo': security.totp(fake.op_seg)}, follow_redirects=False)

    csrf_tok = _csrf(client.get('/pedidos').text)

    # Cria pedido de R$ 200,00 (2 teclados)
    client.post(
        '/frente-caixa/finalizar',
        data={'csrf': csrf_tok, 'itens_json': json.dumps([{'item_id': 1, 'quantity': 2, 'unit_price': 100}])},
        follow_redirects=False,
    )
    assert fake.sales_orders[0]['total_amount'] == Decimal('200.00')

    # 1. Lança SOMENTE Estoque -> dropdown muda para "2. Estornar estoque" e mantém "1. Lançar contas"
    client.post('/pedidos/1/lancar-estoque', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.sales_orders[0]['stock_status'] == 'LAUNCHED'
    assert fake.catalog_items[0]['stock_quantity'] == Decimal('3')  # 5 - 2 = 3
    html_ped = client.get('/pedidos').text
    assert '2. Estornar estoque' in html_ped
    assert '1. Lançar contas' in html_ped

    # 2. Com SOMENTE Estoque lançado: editar permite atualizar APENAS pagamentos/parcelas (total/itens permanecem travados!)
    hoje_iso = date.today().isoformat()
    parcelas_novas = json.dumps([
        {'days': 0, 'due_date': hoje_iso, 'amount': '100.00', 'payment_method': 'CASH', 'notes': 'Entrada'},
        {'days': 30, 'due_date': (date.today() + timedelta(days=30)).isoformat(), 'amount': '100.00', 'payment_method': 'DUPLICATE', 'notes': 'Restante'},
    ])
    client.post(
        '/pedidos/1/editar',
        data={
            'csrf': csrf_tok,
            'itens_json': json.dumps([{'item_id': 1, 'quantity': 1, 'unit_price': 50}]),  # tentativa de alterar itens
            'parcelas_json': parcelas_novas,
        },
        follow_redirects=False,
    )
    assert fake.sales_orders[0]['total_amount'] == Decimal('200.00')  # total NÃO foi alterado!
    assert len(fake.sales_orders[0]['planned_payments']) == 2  # pagamentos FORAM salvos!

    # 3. Agora lança contas -> gera 2 contas (1 CASH PAID + 1 DUPLICATE TO_RECEIVE) e dropdown muda para "1. Estornar contas"
    client.post('/pedidos/1/lancar-contas', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.sales_orders[0]['financial_status'] == 'LAUNCHED'
    assert len(fake.accounts_receivable) == 2
    assert '1. Estornar contas' in client.get('/pedidos').text

    # 4. Com Contas lançadas -> editar é 100% BLOQUEADO (nem pagamentos alteram!)
    r_bloq = client.post(
        '/pedidos/1/editar',
        data={'csrf': csrf_tok, 'parcelas_json': '[]'},
        follow_redirects=True,
    )
    assert 'bloqueado para edição' in r_bloq.text
    assert len(fake.sales_orders[0]['planned_payments']) == 2

    # 5. Estorno individual de Contas -> volta financial_status='PENDING' sem mexer no estoque!
    client.post('/pedidos/1/estornar-contas', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.sales_orders[0]['financial_status'] == 'PENDING'
    assert fake.sales_orders[0]['stock_status'] == 'LAUNCHED'  # estoque segue intacto!
    assert all(a['status'] == 'CANCELED' for a in fake.accounts_receivable)

    # 6. Estorno individual de Estoque -> devolve os 2 teclados (volta para 5) e grava ROLLBACK
    client.post('/pedidos/1/estornar-estoque', data={'csrf': csrf_tok}, follow_redirects=False)
    assert fake.sales_orders[0]['stock_status'] == 'PENDING'
    assert fake.catalog_items[0]['stock_quantity'] == Decimal('5')
    assert any(m['movement_type'] == 'ROLLBACK' for m in fake.stock_movements)
