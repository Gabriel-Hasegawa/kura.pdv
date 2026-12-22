"""Pedidos de Venda — Coração do Sistema (módulo básico sempre ativo, Seção 4.5).

Dropdown dos 3 pontinhos (⋮) com exatamente 6 opções:
  1. Lançar contas   (exige payment_type/parcelas definidas; CASH entra já PAID, parcelado/duplicata TO_RECEIVE)
  2. Lançar estoque  (baixa itens PRODUCT; bloqueia com mensagem exata se saldo insuficiente)
  3. Gerar NF        (desativado momentaneamente — estrutura fiscal pronta)
  4. Finalizar       (encerra independentemente de quais lançamentos foram feitos)
  5. Cancelar        (cancela e faz ROLLBACK completo de estoque e contas já lançados)
  6. Em aberto       (só aparece quando status é FINALIZED ou CANCELED; reabre para novos itens/lançamentos)
"""
from __future__ import annotations

import json
import secrets
from datetime import date
from decimal import Decimal
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import clientes as CLI, config, db, financeiro_motor as FM, propostas as PRP, web as W

r = APIRouter(prefix='/_pdv/pedidos')


@r.get('', response_class=HTMLResponse)
def listar_pedidos(request: Request, codigo: str = '', nome: str = '', data: str = ''):
    u = W.exige(request, 'acessar_pdv')
    inst = request.state.instancia

    clausulas = ['o.deleted_at IS NULL']
    params: list = []
    if codigo.strip():
        clausulas.append('lower(o.code) = lower(%s)')
        params.append(codigo.strip()[:30])
    if nome.strip():
        clausulas.append('c.name ILIKE %s')
        params.append(f'%{nome.strip()[:120]}%')
    if data.strip():
        clausulas.append('o.created_at::date = %s::date')
        params.append(data.strip()[:10])

    query = (
        'SELECT o.id, o.code, o.origin, o.customer_id, c.name AS customer_name, '
        'o.payment_type, o.total_amount, o.status, o.financial_status, o.stock_status, '
        'o.fiscal_status, o.created_at '
        'FROM sales_orders o '
        'JOIN customers c ON c.id = o.customer_id '
        'WHERE ' + ' AND '.join(clausulas) + ' '
        'ORDER BY o.id DESC LIMIT 200'
    )
    pedidos = db.todos(inst['banco'], query, tuple(params))
    lista_clientes = db.todos(
        inst['banco'],
        'SELECT id, code, name, is_system_default FROM customers WHERE deleted_at IS NULL '
        'ORDER BY is_system_default DESC, name',
    )
    lista_itens = db.todos(
        inst['banco'],
        'SELECT id, code, type, name, sale_price, stock_quantity FROM catalog_items '
        'WHERE deleted_at IS NULL ORDER BY name',
    )
    return W.templates.TemplateResponse(
        request,
        'pdv/pedidos.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/pedidos',
            pedidos=pedidos,
            clientes=lista_clientes,
            catalogo=lista_itens,
            filtro_codigo=codigo,
            filtro_nome=nome,
            filtro_data=data,
        ),
    )


@r.post('')
async def criar_pedido(request: Request):
    u = W.exige(request, 'acessar_pdv')
    f = await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    cid_raw = f.get('customer_id', '').strip()
    if cid_raw.isdigit():
        cid = int(cid_raw)
    else:
        cf = CLI.obter_consumidor_final(banco)
        if not cf:
            return W.ir('/pedidos', 'Cliente padrão "Consumidor Final" não encontrado.', request)
        cid = cf['id']

    payment_type = f.get('payment_type', '').strip().upper() or None
    if payment_type is not None and payment_type not in ('CASH', 'INSTALLMENT', 'DUPLICATE'):
        return W.ir('/pedidos', 'Forma de pagamento inválida.', request)

    try:
        itens = PRP._parse_itens_form(banco, f.get('itens_json', '[]'))
        totais = FM.calcular_totais(
            itens,
            descontos=PRP._moeda_br_para_str(f.get('discount_amount', '0')),
            outras_despesas=PRP._moeda_br_para_str(f.get('other_expenses', '0')),
        )
    except ValueError as e:
        return W.ir('/pedidos', str(e), request)

    code = 'PED-' + secrets.token_hex(3).upper()
    tem_produto = any(i['item_type'] == 'PRODUCT' for i in itens)
    stock_status = 'PENDING' if tem_produto else 'NOT_APPLICABLE'

    ped = db.exe(
        banco,
        'INSERT INTO sales_orders '
        '(code, origin, proposal_id, customer_id, user_id, public_description, internal_notes, '
        ' payment_type, discount_amount, other_expenses, items_total, total_amount, '
        ' status, financial_status, stock_status, fiscal_status) '
        'VALUES (%s, %s, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, code',
        (
            code,
            'DIRECT',
            cid,
            u['id'],
            f.get('public_description', '').strip(),
            f.get('internal_notes', '').strip(),
            payment_type,
            totais.descontos,
            totais.outras_despesas,
            totais.total_itens,
            totais.total_venda,
            'OPEN',
            'PENDING',
            stock_status,
            'LOCKED',
        ),
    )

    for it in itens:
        db.exe(
            banco,
            'INSERT INTO sales_order_items '
            '(sales_order_id, item_id, item_type, description, code, quantity, unit_price, total_price) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
            (
                ped['id'],
                it['item_id'],
                it['item_type'],
                it['description'],
                it['code'],
                it['quantity'],
                it['unit_price'],
                it['total_price'],
            ),
        )

    W.auditar(
        request,
        action='CREATE_SALES_ORDER',
        target_table='sales_orders',
        target_id=ped['id'],
        requested_by_user_id=u['id'],
        details={'code': ped['code'], 'total_amount': str(totais.total_venda)},
    )

    msgs = [f"Pedido de Venda {ped['code']} criado."]

    # Lançamento imediato de estoque (se marcado no modal)
    if f.get('lancar_estoque_agora') == '1' and tem_produto:
        itens_prod = [i for i in itens if i['item_type'] == 'PRODUCT']
        falta = None
        for it in itens_prod:
            cat = db.um(banco, 'SELECT id, stock_quantity FROM catalog_items WHERE id = %s AND deleted_at IS NULL', (it['item_id'],))
            saldo = Decimal(str(cat['stock_quantity'])) if cat else Decimal('0')
            if not cat or saldo < Decimal(str(it['quantity'])):
                falta = f"{it['code']}/{it['description']}"
                break
        if falta:
            msgs.append(f"Lançamento inválido por falta do item '{falta}' da lista.")
        else:
            for it in itens_prod:
                db.exe(banco, 'UPDATE catalog_items SET stock_quantity = stock_quantity - %s WHERE id = %s', (it['quantity'], it['item_id']))
                db.exe(
                    banco,
                    "INSERT INTO stock_movements (item_id, sales_order_id, user_id, movement_type, quantity) VALUES (%s, %s, %s, 'OUT', %s)",
                    (it['item_id'], ped['id'], u['id'], it['quantity']),
                )
            db.exe(banco, "UPDATE sales_orders SET stock_status = 'LAUNCHED' WHERE id = %s", (ped['id'],))
            msgs.append('Estoque lançado.')

    # Lançamento imediato de contas (se marcado no modal)
    if f.get('lancar_contas_agora') == '1':
        if not payment_type:
            msgs.append('Contas não lançadas: selecione uma forma de pagamento.')
        else:
            num_parc = int(f.get('num_parcelas', '1') or '1')
            parcelas = FM.gerar_parcelas(totais.total_venda, payment_type, num_parc, data_base=config.hoje())
            for p in parcelas:
                is_cash = payment_type == 'CASH'
                acc = db.exe(
                    banco,
                    'INSERT INTO accounts_receivable '
                    '(sales_order_id, customer_id, installment_number, total_installments, '
                    ' due_date, amount, paid_amount, status, is_locked_manual) '
                    'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, FALSE) RETURNING id',
                    (
                        ped['id'], cid, p['installment_number'], len(parcelas),
                        p['due_date'], p['amount'], p['amount'] if is_cash else Decimal('0.00'),
                        'PAID' if is_cash else 'TO_RECEIVE',
                    ),
                )
                if is_cash and acc:
                    db.exe(
                        banco,
                        'INSERT INTO account_payments (account_id, paid_value, payment_method, registered_by_user_id) '
                        'VALUES (%s, %s, %s, %s)',
                        (acc['id'], p['amount'], 'CASH', u['id']),
                    )
            db.exe(banco, "UPDATE sales_orders SET financial_status = 'LAUNCHED' WHERE id = %s", (ped['id'],))
            msgs.append(f'Contas lançadas ({len(parcelas)} parcela(s)).')

    return W.ir('/pedidos', ' '.join(msgs), request)


@r.post('/{oid}/lancar-contas')
async def lancar_contas(request: Request, oid: int):
    """Opção 1 do dropdown: gera lançamentos em Contas (exige forma de pagamento / parcelas definidas)."""
    u = W.exige(request, 'acessar_pdv')
    f = await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT * FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)
    if ped['status'] != 'OPEN':
        return W.ir('/pedidos', 'Reabra o pedido ("Em aberto") antes de realizar novos lançamentos.', request)
    if ped['financial_status'] == 'LAUNCHED':
        return W.ir('/pedidos', f"Contas do pedido {ped['code']} já foram lançadas.", request)

    payment_type = (f.get('payment_type', '').strip().upper() or ped.get('payment_type') or '')
    if payment_type not in ('CASH', 'INSTALLMENT', 'DUPLICATE'):
        return W.ir(
            '/pedidos',
            'Defina a forma de pagamento (À vista, Parcelado ou Duplicata) e as parcelas antes de lançar contas.',
            request,
        )

    num_parcelas = int(f.get('num_parcelas', '1') or '1')
    parcelas_raw = f.get('parcelas_json', '').strip()
    try:
        if parcelas_raw:
            parcelas_in = json.loads(parcelas_raw)
            parcelas = FM.recalcular_parcelas(ped['total_amount'], parcelas_in)
        else:
            parcelas = FM.gerar_parcelas(ped['total_amount'], payment_type, num_parcelas, data_base=config.hoje())
    except (ValueError, json.JSONDecodeError) as e:
        return W.ir('/pedidos', f'Erro nas parcelas financeiras: {e}', request)

    if not parcelas:
        return W.ir('/pedidos', 'Nenhuma parcela definida para lançar contas.', request)

    for idx, p in enumerate(parcelas, start=1):
        due = p['due_date']
        if isinstance(due, str):
            due = date.fromisoformat(due[:10])
        amt = FM.q2(p['amount'])
        is_cash = payment_type == 'CASH'
        status_conta = 'PAID' if is_cash else 'TO_RECEIVE'
        paid_val = amt if is_cash else Decimal('0.00')

        acc = db.exe(
            banco,
            'INSERT INTO accounts_receivable '
            '(sales_order_id, customer_id, installment_number, total_installments, '
            ' due_date, amount, paid_amount, status, is_locked_manual) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id',
            (
                ped['id'],
                ped['customer_id'],
                int(p.get('installment_number', idx)),
                len(parcelas),
                due,
                amt,
                paid_val,
                status_conta,
                bool(p.get('is_locked_manual', False)),
            ),
        )
        if is_cash and acc:
            db.exe(
                banco,
                'INSERT INTO account_payments '
                '(account_id, paid_value, payment_method, registered_by_user_id) '
                'VALUES (%s, %s, %s, %s)',
                (acc['id'], amt, 'CASH', u['id']),
            )

    db.exe(
        banco,
        "UPDATE sales_orders SET payment_type = %s, financial_status = 'LAUNCHED' WHERE id = %s",
        (payment_type, oid),
    )
    W.auditar(
        request,
        action='LAUNCH_ACCOUNTS',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'payment_type': payment_type, 'installments': len(parcelas)},
    )
    return W.ir('/pedidos', f"Contas do pedido {ped['code']} lançadas ({len(parcelas)} parcela(s)).", request)


@r.post('/{oid}/lancar-estoque')
async def lancar_estoque(request: Request, oid: int):
    """Opção 2 do dropdown: baixa estoque dos itens PRODUCT; bloqueia se qualquer item tiver saldo insuficiente."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT * FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)
    if ped['status'] != 'OPEN':
        return W.ir('/pedidos', 'Reabra o pedido ("Em aberto") antes de lançar estoque.', request)
    if ped['stock_status'] == 'LAUNCHED':
        return W.ir('/pedidos', f"Estoque do pedido {ped['code']} já foi lançado.", request)

    itens_prod = db.todos(
        banco,
        "SELECT item_id, code, description, quantity FROM sales_order_items "
        "WHERE sales_order_id = %s AND item_type = 'PRODUCT' ORDER BY id",
        (oid,),
    )
    if not itens_prod:
        db.exe(banco, "UPDATE sales_orders SET stock_status = 'NOT_APPLICABLE' WHERE id = %s", (oid,))
        return W.ir('/pedidos', f"Pedido {ped['code']} não possui itens físicos (apenas serviços).", request)

    # 1ª passagem: valida saldo de TODOS os produtos antes de realizar qualquer baixa
    for it in itens_prod:
        cat = db.um(
            banco,
            'SELECT id, code, name, stock_quantity FROM catalog_items WHERE id = %s AND deleted_at IS NULL',
            (it['item_id'],),
        )
        saldo = Decimal(str(cat['stock_quantity'])) if cat else Decimal('0')
        qtd = Decimal(str(it['quantity']))
        if not cat or saldo < qtd:
            rotulo_item = f"{it['code']}/{it['description']}"
            return W.ir(
                '/pedidos',
                f"Lançamento inválido por falta do item '{rotulo_item}' da lista",
                request,
            )

    # 2ª passagem: efetua baixa e grava stock_movements (OUT)
    for it in itens_prod:
        db.exe(
            banco,
            'UPDATE catalog_items SET stock_quantity = stock_quantity - %s WHERE id = %s',
            (it['quantity'], it['item_id']),
        )
        db.exe(
            banco,
            "INSERT INTO stock_movements (item_id, sales_order_id, user_id, movement_type, quantity) "
            "VALUES (%s, %s, %s, 'OUT', %s)",
            (it['item_id'], oid, u['id'], it['quantity']),
        )

    db.exe(banco, "UPDATE sales_orders SET stock_status = 'LAUNCHED' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='LAUNCH_STOCK',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'items_count': len(itens_prod)},
    )
    return W.ir('/pedidos', f"Estoque do pedido {ped['code']} lançado com sucesso.", request)


@r.post('/{oid}/finalizar')
async def finalizar_pedido(request: Request, oid: int):
    """Opção 4 do dropdown: finaliza independentemente de quais lançamentos foram feitos."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT id, code, status FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)

    db.exe(banco, "UPDATE sales_orders SET status = 'FINALIZED' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='FINALIZE_SALES_ORDER',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'code': ped['code']},
    )
    return W.ir('/pedidos', f"Pedido {ped['code']} finalizado.", request)


@r.post('/{oid}/cancelar')
async def cancelar_pedido(request: Request, oid: int):
    """Opção 5 do dropdown: cancela o pedido e faz ROLLBACK completo de estoque e contas já lançados."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT * FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)

    estornos: list[str] = []

    # Rollback de estoque (devolve itens PRODUCT ao estoque + grava stock_movements ROLLBACK)
    if ped['stock_status'] == 'LAUNCHED':
        itens_prod = db.todos(
            banco,
            "SELECT item_id, quantity FROM sales_order_items WHERE sales_order_id = %s AND item_type = 'PRODUCT'",
            (oid,),
        )
        for it in itens_prod:
            db.exe(
                banco,
                'UPDATE catalog_items SET stock_quantity = stock_quantity + %s WHERE id = %s',
                (it['quantity'], it['item_id']),
            )
            db.exe(
                banco,
                "INSERT INTO stock_movements (item_id, sales_order_id, user_id, movement_type, quantity) "
                "VALUES (%s, %s, %s, 'ROLLBACK', %s)",
                (it['item_id'], oid, u['id'], it['quantity']),
            )
        db.exe(banco, "UPDATE sales_orders SET stock_status = 'PENDING' WHERE id = %s", (oid,))
        estornos.append('estoque devolvido')

    # Rollback financeiro (cancela parcelas geradas em accounts_receivable)
    if ped['financial_status'] == 'LAUNCHED':
        db.exe(
            banco,
            "UPDATE accounts_receivable SET status = 'CANCELED' WHERE sales_order_id = %s AND status <> 'CANCELED'",
            (oid,),
        )
        db.exe(banco, "UPDATE sales_orders SET financial_status = 'PENDING' WHERE id = %s", (oid,))
        estornos.append('contas estornadas')

    db.exe(banco, "UPDATE sales_orders SET status = 'CANCELED' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='CANCEL_SALES_ORDER_ROLLBACK',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'code': ped['code'], 'rollbacks': estornos},
    )
    sufixo = f" ({', '.join(estornos)})" if estornos else ''
    return W.ir('/pedidos', f"Pedido {ped['code']} cancelado{sufixo}.", request)


@r.post('/{oid}/reabrir')
async def reabrir_pedido(request: Request, oid: int):
    """Opção 6 do dropdown ('Em aberto'): só disponível quando FINALIZED ou CANCELED."""
    u = W.exige(request, 'acessar_pdv')
    await W.ler_form(request)
    inst = request.state.instancia
    banco = inst['banco']

    ped = db.um(banco, 'SELECT id, code, status FROM sales_orders WHERE id = %s AND deleted_at IS NULL', (oid,))
    if not ped:
        return W.ir('/pedidos', 'Pedido de Venda não encontrado.', request)
    if ped['status'] not in ('FINALIZED', 'CANCELED'):
        return W.ir('/pedidos', f"Pedido {ped['code']} já está em aberto.", request)

    db.exe(banco, "UPDATE sales_orders SET status = 'OPEN' WHERE id = %s", (oid,))
    W.auditar(
        request,
        action='REOPEN_SALES_ORDER',
        target_table='sales_orders',
        target_id=oid,
        requested_by_user_id=u['id'],
        details={'code': ped['code'], 'previous_status': ped['status']},
    )
    return W.ir('/pedidos', f"Pedido {ped['code']} reaberto ('Em aberto').", request)
