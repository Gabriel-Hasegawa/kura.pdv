"""Motor Financeiro e de Grade de Itens do kura (Seção 4.2).

Reutilizável em Proposta Comercial, Pedido de Venda e Frente de Caixa:
  A. Grade sincronizada de itens: quantity * unit_price = total_price
  B. Bloco "Totais" simplificado em exatamente 5 campos:
     1. numero_itens (soma das quantidades)
     2. descontos (R$)
     3. outras_despesas (R$)
     4. total_itens (soma dos valores totais dos itens)
     5. total_venda = (total_itens + outras_despesas) - descontos
  C. Bloco "Pagamento":
     - CASH (À vista): 1 parcela com data atual e total_venda
     - INSTALLMENT (Parcelado) ou DUPLICATE (Duplicata): N parcelas mês a mês
       (ex.: 12/06 em 3x -> 12/06, 12/07, 12/08) com ajuste de centavos
     - Recálculo proporcional automático: ao editar 1 parcela manualmente (is_locked_manual=True),
       recalcula todas as parcelas não travadas para fechar exatamente com total_venda.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

CENTAVO = Decimal('0.01')
MILHAR = Decimal('0.001')


def q2(valor) -> Decimal:
    return Decimal(str(valor)).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def q3(valor) -> Decimal:
    return Decimal(str(valor)).quantize(MILHAR, rounding=ROUND_HALF_UP)


def adicionar_meses(data_base: date, meses: int) -> date:
    """Soma N meses preservando o dia (ex.: 12/06 + 1 mês -> 12/07; 31/01 + 1 mês -> 28/02)."""
    total_meses = (data_base.year * 12 + (data_base.month - 1)) + meses
    ano = total_meses // 12
    mes = (total_meses % 12) + 1
    ultimo_dia = calendar.monthrange(ano, mes)[1]
    dia = min(data_base.day, ultimo_dia)
    return date(ano, mes, dia)


@dataclass(frozen=True)
class TotaisVenda:
    numero_itens: Decimal
    descontos: Decimal
    outras_despesas: Decimal
    total_itens: Decimal
    total_venda: Decimal


def normalizar_item(item: dict) -> dict:
    """Sincroniza quantidade, valor unitário e valor total de uma linha da grade."""
    qty = q3(item.get('quantity', 0))
    if qty <= 0:
        raise ValueError('A quantidade do item deve ser maior que zero.')
    unit = q2(item.get('unit_price', 0))
    if unit < 0:
        raise ValueError('O valor unitário não pode ser negativo.')
    total = q2(qty * unit)
    return {
        'item_id': item.get('item_id'),
        'item_type': item.get('item_type', 'PRODUCT'),
        'description': str(item.get('description') or '').strip(),
        'code': str(item.get('code') or '').strip(),
        'quantity': qty,
        'unit_price': unit,
        'total_price': total,
    }


def calcular_totais(
    itens: list[dict],
    descontos: Decimal | str | float = Decimal('0.00'),
    outras_despesas: Decimal | str | float = Decimal('0.00'),
) -> TotaisVenda:
    """Calcula exatamente os 5 campos do bloco Totais."""
    desc = q2(descontos or 0)
    desp = q2(outras_despesas or 0)
    if desc < 0 or desp < 0:
        raise ValueError('Descontos e outras despesas não podem ser negativos.')

    num_itens = Decimal('0.000')
    tot_itens = Decimal('0.00')
    for raw in itens:
        it = normalizar_item(raw)
        num_itens += it['quantity']
        tot_itens += it['total_price']

    tot_venda = q2((tot_itens + desp) - desc)
    if tot_venda < Decimal('0.00'):
        raise ValueError('O desconto não pode resultar em Total da venda negativo.')

    return TotaisVenda(
        numero_itens=q3(num_itens),
        descontos=desc,
        outras_despesas=desp,
        total_itens=q2(tot_itens),
        total_venda=tot_venda,
    )


def gerar_parcelas(
    total_venda: Decimal | str | float,
    payment_type: str,
    num_parcelas: int = 1,
    data_base: date | None = None,
) -> list[dict]:
    """Gera a lista de parcelas para CASH, INSTALLMENT ou DUPLICATE com ajuste exato de centavos."""
    total = q2(total_venda)
    if total < Decimal('0.00'):
        raise ValueError('Total da venda inválido para geração de parcelas.')
    if payment_type not in ('CASH', 'DEPOSIT', 'INSTALLMENT', 'DUPLICATE'):
        raise ValueError(f'Forma de pagamento inválida: {payment_type!r}')

    base = data_base or date.today()
    n = 1 if payment_type == 'CASH' else int(num_parcelas)
    if n < 1 or n > 120:
        raise ValueError('Número de parcelas deve estar entre 1 e 120.')

    valor_base = (total / Decimal(n)).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    parcelas: list[dict] = []
    soma_parcial = Decimal('0.00')

    for i in range(1, n + 1):
        if i < n:
            val = valor_base
            soma_parcial += val
        else:
            val = q2(total - soma_parcial)
        parcelas.append({
            'installment_number': i,
            'total_installments': n,
            'due_date': adicionar_meses(base, i - 1),
            'amount': val,
            'is_locked_manual': False,
        })
    return parcelas


def recalcular_parcelas(total_venda: Decimal | str | float, parcelas: list[dict]) -> list[dict]:
    """Recalcula automaticamente as parcelas NÃO travadas (is_locked_manual=False)
    quando o usuário altera o valor de uma ou mais parcelas manualmente."""
    total = q2(total_venda)
    if not parcelas:
        return []

    travadas = [p for p in parcelas if p.get('is_locked_manual')]
    livres = [p for p in parcelas if not p.get('is_locked_manual')]

    soma_travadas = sum((q2(p['amount']) for p in travadas), Decimal('0.00'))
    for p in travadas:
        if q2(p['amount']) < Decimal('0.00'):
            raise ValueError('Valor de parcela não pode ser negativo.')

    if soma_travadas > total:
        raise ValueError(
            f'A soma das parcelas editadas (R$ {soma_travadas:.2f}) excede o Total da venda (R$ {total:.2f}).'
        )

    if not livres:
        if soma_travadas != total:
            raise ValueError(
                f'Todas as parcelas estão travadas e somam R$ {soma_travadas:.2f}, diferente do Total da venda (R$ {total:.2f}).'
            )
        return [dict(p, amount=q2(p['amount'])) for p in parcelas]

    restante = q2(total - soma_travadas)
    qtd_livres = len(livres)
    valor_cada = (restante / Decimal(qtd_livres)).quantize(CENTAVO, rounding=ROUND_HALF_UP)

    resultado: list[dict] = []
    alocado_livres = Decimal('0.00')
    indice_livre = 0

    for p in parcelas:
        copia = dict(p)
        if copia.get('is_locked_manual'):
            copia['amount'] = q2(copia['amount'])
        else:
            indice_livre += 1
            if indice_livre < qtd_livres:
                copia['amount'] = valor_cada
                alocado_livres += valor_cada
            else:
                copia['amount'] = q2(restante - alocado_livres)
        resultado.append(copia)

    return resultado


FORMAS_PAGAMENTO_MISTAS = ('CASH', 'DEPOSIT', 'DUPLICATE')


def dividir_parcelas_primeiro_centavo(total_venda: Decimal | str | float, parcelas: list[dict]) -> list[dict]:
    """Divide o saldo entre parcelas não travadas, somando a diferença de centavos na PRIMEIRA parcela livre.

    Ex.: R$ 100,00 / 3 -> [33.34, 33.33, 33.33].
    """
    total = q2(total_venda)
    if not parcelas:
        return []
    travadas = [p for p in parcelas if p.get('is_locked_manual')]
    livres = [p for p in parcelas if not p.get('is_locked_manual')]
    soma_travadas = sum((q2(p['amount']) for p in travadas), Decimal('0.00'))
    if soma_travadas > total:
        raise ValueError(
            f'A soma das parcelas editadas (R$ {soma_travadas:.2f}) excede o Total da venda (R$ {total:.2f}).'
        )
    if not livres:
        return [dict(p, amount=q2(p['amount'])) for p in parcelas]

    restante_centavos = int((q2(total - soma_travadas) * 100).to_integral_value(rounding=ROUND_HALF_UP))
    n_livres = len(livres)
    base_cent, resto_cent = divmod(restante_centavos, n_livres)

    resultado: list[dict] = []
    primeiro_livre_usado = False
    for p in parcelas:
        copia = dict(p)
        if copia.get('is_locked_manual'):
            copia['amount'] = q2(copia['amount'])
        else:
            if not primeiro_livre_usado:
                val_cent = base_cent + resto_cent
                primeiro_livre_usado = True
            else:
                val_cent = base_cent
            copia['amount'] = (Decimal(val_cent) / Decimal(100)).quantize(CENTAVO)
        resultado.append(copia)
    return resultado


def validar_pagamentos_mistos(total_venda: Decimal | str | float, parcelas: list[dict]) -> list[dict]:
    """Valida lista de pagamentos mistos (À vista, Depósito, Duplicata) antes de Lançar Contas.

    Trava obrigatória: a soma dos valores das parcelas deve bater EXATAMENTE com total_venda.
    """
    total = q2(total_venda)
    if not parcelas:
        raise ValueError('Adicione ao menos uma forma de pagamento antes de lançar contas.')

    validas: list[dict] = []
    soma = Decimal('0.00')
    for idx, raw in enumerate(parcelas, start=1):
        forma = str(raw.get('payment_method') or raw.get('forma') or '').strip().upper()
        if forma not in FORMAS_PAGAMENTO_MISTAS:
            raise ValueError(f'Parcela #{idx}: forma de pagamento inválida ({forma!r}). Use À vista, Depósito ou Duplicata.')
        amt = q2(raw.get('amount', 0))
        if amt <= Decimal('0.00'):
            raise ValueError(f'Parcela #{idx}: o valor deve ser maior que zero.')
        due_raw = raw.get('due_date')
        if isinstance(due_raw, date):
            due = due_raw
        else:
            try:
                due = date.fromisoformat(str(due_raw or '')[:10])
            except ValueError:
                raise ValueError(f'Parcela #{idx}: data de vencimento inválida.')
        soma = q2(soma + amt)
        validas.append({
            'installment_number': idx,
            'total_installments': len(parcelas),
            'days': int(raw.get('days', 0) or 0),
            'due_date': due,
            'amount': amt,
            'payment_method': forma,
            'notes': str(raw.get('notes') or '').strip()[:250],
            'is_locked_manual': bool(raw.get('is_locked_manual', False)),
        })

    if soma != total:
        raise ValueError(
            f'Não é possível lançar contas: a soma dos pagamentos (R$ {soma:.2f}) '
            f'deve ser exatamente igual ao total do pedido (R$ {total:.2f}).'
        )
    return validas
