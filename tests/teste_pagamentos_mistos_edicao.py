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
