"""Página Contas — Gestão Financeira de Recebimentos (módulo opcional `contas`, Seção 4.7).

Funcionalidades:
  - Filtros: lupa de busca por nome e filtro por data (100% parametrizados).
  - Colunas: Nome | ID do pedido (clicável) | Valor da parcela | Situação | Data | ⋮
  - Badges de Situação (4 cores exatas):
      PAID       -> Pago (verde)
      TO_RECEIVE -> A receber (amarelo)
      OVERDUE    -> Atrasado (vermelho)
      PARTIAL    -> Recebido parcialmente (vermelho claro)
  - Dropdown (⋮): Baixa parcial (box inline) e Baixa total (modal central).
  - Clique na linha: consulta /contas/{id}/pagamentos e exibe modal com as datas efetivas de pagamento.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from . import config, db, financeiro_motor as FM, web as W

r = APIRouter(prefix='/_pdv/contas')

SITUACAO_META = {
    'PAID': ('Pago', 'badge-pago'),
    'TO_RECEIVE': ('A receber', 'badge-receber'),
    'OVERDUE': ('Atrasado', 'badge-atrasado'),
    'PARTIAL': ('Recebido parcialmente', 'badge-parcial'),
    'CANCELED': ('Cancelado', 'badge-parcial'),
}


def _dec_input(val: str) -> Decimal:
    s = (val or '').strip().replace('R$', '').replace(' ', '')
    if ',' in s and '.' in s:
        s = s.replace('.', '').replace(',', '.')
    elif ',' in s:
        s = s.replace(',', '.')
    try:
        return FM.q2(Decimal(s))
    except (InvalidOperation, ValueError):
        return Decimal('0.00')


@r.get('', response_class=HTMLResponse)
def listar_contas(request: Request, nome: str = '', data: str = ''):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'contas', u)
    inst = request.state.instancia

    clausulas = ["a.status <> 'CANCELED'"]
    params: list = []
    if nome.strip():
        clausulas.append('c.name ILIKE %s')
        params.append(f'%{nome.strip()[:120]}%')
    if data.strip():
        clausulas.append('a.due_date = %s::date')
        params.append(data.strip()[:10])

    query = (
        'SELECT a.id, a.sales_order_id, o.code AS order_code, a.customer_id, '
        'c.name AS customer_name, a.installment_number, a.total_installments, '
        'a.due_date, a.amount, a.paid_amount, a.status '
        'FROM accounts_receivable a '
        'JOIN customers c ON c.id = a.customer_id '
        'JOIN sales_orders o ON o.id = a.sales_order_id '
        'WHERE ' + ' AND '.join(clausulas) + ' '
        'ORDER BY a.due_date ASC, a.id DESC LIMIT 250'
    )
    rows = db.todos(inst['banco'], query, tuple(params))

    hoje = config.hoje()
    contas = []
    for row in rows:
        item = dict(row)
        # Se parcela não está paga e venceu, garante exibição como OVERDUE
        if item['status'] == 'TO_RECEIVE' and item['due_date'] and item['due_date'] < hoje:
            item['status'] = 'OVERDUE'
        amt = FM.q2(item['amount'])
        pago = FM.q2(item.get('paid_amount') or 0)
        item['restante'] = max(Decimal('0.00'), FM.q2(amt - pago))
        rotulo, classe = SITUACAO_META.get(item['status'], (item['status'], 'badge-receber'))
        item['situacao_rotulo'] = rotulo
        item['situacao_classe'] = classe
        contas.append(item)

    return W.templates.TemplateResponse(
        request,
        'pdv/contas.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/contas',
            contas=contas,
            filtro_nome=nome,
            filtro_data=data,
        ),
    )


@r.get('/{aid}/pagamentos')
def historico_pagamentos(request: Request, aid: int):
    """Retorna os pagamentos efetivos da parcela (para o modal ao clicar na linha da conta)."""
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'contas', u)
    inst = request.state.instancia
    banco = inst['banco']

    conta = db.um(
        banco,
        'SELECT a.id, a.sales_order_id, o.code AS order_code, c.name AS customer_name, '
        'a.amount, a.paid_amount, a.status, a.due_date '
        'FROM accounts_receivable a '
        'JOIN sales_orders o ON o.id = a.sales_order_id '
        'JOIN customers c ON c.id = a.customer_id '
        'WHERE a.id = %s',
        (aid,),
    )
    if not conta:
        raise HTTPException(404, 'Conta não encontrada.')

    pags = db.todos(
        banco,
        'SELECT p.id, p.paid_value, p.payment_date, p.payment_method, u.name AS registered_by '
        'FROM account_payments p '
        'JOIN users u ON u.id = p.registered_by_user_id '
        'WHERE p.account_id = %s ORDER BY p.payment_date ASC, p.id ASC',
        (aid,),
    )
    return JSONResponse({
        'conta': {
            'id': conta['id'],
            'sales_order_id': conta['sales_order_id'],
            'order_code': conta['order_code'],
            'customer_name': conta['customer_name'],
            'amount': str(FM.q2(conta['amount'])),
            'paid_amount': str(FM.q2(conta['paid_amount'] or 0)),
            'status': conta['status'],
            'due_date': str(conta['due_date']),
        },
        'pagamentos': [
            {
                'id': p['id'],
                'paid_value': str(FM.q2(p['paid_value'])),
                'payment_date': str(p['payment_date']),
                'payment_method': p.get('payment_method') or '',
                'registered_by': p.get('registered_by') or '',
            }
            for p in pags
        ],
    })


@r.post('/{aid}/baixa-parcial')
async def baixa_parcial(request: Request, aid: int):
    """Subtrai valor informado da parcela, grava account_payments e atualiza status para PARTIAL ou PAID."""
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'contas', u)
    f = await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    conta = db.um(banco, 'SELECT * FROM accounts_receivable WHERE id = %s', (aid,))
    if not conta:
        return W.ir('/contas', 'Parcela não encontrada.', request)
    if conta['status'] in ('PAID', 'CANCELED'):
        return W.ir('/contas', 'Esta parcela já está quitada ou cancelada.', request)

    valor = _dec_input(f.get('valor', '0'))
    amt = FM.q2(conta['amount'])
    ja_pago = FM.q2(conta.get('paid_amount') or 0)
    restante = FM.q2(amt - ja_pago)

    if valor <= Decimal('0.00'):
        return W.ir('/contas', 'Informe um valor maior que zero para a baixa parcial.', request)
    if valor > restante:
        return W.ir('/contas', f'O valor informado (R$ {valor:.2f}) excede o saldo restante (R$ {restante:.2f}).', request)

    novo_pago = FM.q2(ja_pago + valor)
    novo_status = 'PAID' if novo_pago >= amt else 'PARTIAL'

    db.exe(
        banco,
        'INSERT INTO account_payments (account_id, paid_value, payment_method, registered_by_user_id) '
        'VALUES (%s, %s, %s, %s)',
        (aid, valor, f.get('payment_method', 'PARTIAL').strip()[:50] or 'PARTIAL', u['id']),
    )
    db.exe(
        banco,
        'UPDATE accounts_receivable SET paid_amount = %s, status = %s WHERE id = %s',
        (novo_pago, novo_status, aid),
    )
    W.auditar(
        request,
        action='ACCOUNT_PARTIAL_PAYMENT',
        target_table='accounts_receivable',
        target_id=aid,
        requested_by_user_id=u['id'],
        details={'paid_value': str(valor), 'new_paid_amount': str(novo_pago), 'new_status': novo_status},
    )
    return W.ir('/contas', f'Baixa parcial de R$ {valor:.2f} registrada na parcela #{aid}.', request)


@r.post('/{aid}/baixa-total')
async def baixa_total(request: Request, aid: int):
    """Quita o saldo restante integral da parcela referente ao pedido específico."""
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'contas', u)
    f = await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    conta = db.um(banco, 'SELECT * FROM accounts_receivable WHERE id = %s', (aid,))
    if not conta:
        return W.ir('/contas', 'Parcela não encontrada.', request)
    if conta['status'] in ('PAID', 'CANCELED'):
        return W.ir('/contas', 'Esta parcela já está quitada ou cancelada.', request)

    amt = FM.q2(conta['amount'])
    ja_pago = FM.q2(conta.get('paid_amount') or 0)
    restante = FM.q2(amt - ja_pago)

    if restante > Decimal('0.00'):
        db.exe(
            banco,
            'INSERT INTO account_payments (account_id, paid_value, payment_method, registered_by_user_id) '
            'VALUES (%s, %s, %s, %s)',
            (aid, restante, f.get('payment_method', 'FULL').strip()[:50] or 'FULL', u['id']),
        )
    db.exe(
        banco,
        "UPDATE accounts_receivable SET paid_amount = %s, status = 'PAID' WHERE id = %s",
        (amt, aid),
    )
    W.auditar(
        request,
        action='ACCOUNT_FULL_PAYMENT',
        target_table='accounts_receivable',
        target_id=aid,
        requested_by_user_id=u['id'],
        details={'sales_order_id': conta['sales_order_id'], 'paid_value': str(restante)},
    )
    return W.ir(
        '/contas',
        f"Baixa total confirmada! Valor pago referente ao pedido #{conta['sales_order_id']}.",
        request,
    )
