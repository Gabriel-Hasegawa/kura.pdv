"""Controle de Estoque — Kardex / Extrato Imutável (Módulo `produtos_estoque`).

Regras de negócio:
  - Histórico imutável: nenhuma movimentação pode ser editada ou apagada.
  - Saldo sincronizado: `catalog_items.stock_quantity` e `stock_movements.balance_after`
    são atualizados na mesma operação.
  - Apenas Produtos (`type = 'PRODUCT'`): serviços são estritamente bloqueados.
  - Observação obrigatória nos lançamentos manuais e preenchimento automático nas vendas/estornos.
  - Tipos suportados: Entrada (`IN`), Saída (`OUT`), Balanço (`BALANCE`) e Estorno (`ROLLBACK`).
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import db, web as W

r = APIRouter(prefix='/_pdv/estoque')

TIPOS_MOVIMENTO = {
    'IN': ('Entrada', 'badge-pago'),
    'OUT': ('Saída', 'badge-atrasado'),
    'BALANCE': ('Balanço', 'badge-balanco'),
    'ROLLBACK': ('Estorno', 'badge-receber'),
}


def observacao_venda(ped: dict) -> str:
    """Observação automática exata para baixas de estoque geradas por vendas."""
    code = ped.get('code', '')
    if ped.get('origin') == 'POS_COUNTER':
        return f'Pedido de venda nº {code} (Frente de Caixa)'
    return f'Pedido de venda nº {code}'


def observacao_estorno(ped: dict) -> str:
    """Observação automática exata para estornos de estoque por cancelamento/estorno de pedido."""
    return f"Estorno — Cancelamento do Pedido de venda nº {ped.get('code', '')}"


def _parse_dec(raw: str) -> Decimal:
    s = (raw or '').strip().replace(' ', '')
    if ',' in s and '.' in s:
        s = s.replace('.', '').replace(',', '.')
    elif ',' in s:
        s = s.replace(',', '.')
    try:
        return Decimal(s)
    except InvalidOperation:
        raise ValueError('Informe um valor numérico válido.')


def registrar_movimento_estoque(
    banco: str,
    *,
    item_id: int,
    user_id: int,
    movement_type: str,
    valor: Decimal,
    notes: str,
    sales_order_id: int | None = None,
) -> dict:
    """Executa movimentação Kardex (IN, OUT, BALANCE, ROLLBACK) sincronizando saldo + extrato.

    Valida:
      - Produto existente e `type == 'PRODUCT'` (bloqueia serviços)
      - Observação obrigatória
      - Saldo suficiente em `OUT`
      - Cálculo automático de ajuste em `BALANCE` (`valor` = saldo físico real contado)
    """
    tipo = (movement_type or '').strip().upper()
    if tipo not in TIPOS_MOVIMENTO:
        raise ValueError('Tipo de movimentação inválido. Use Entrada, Saída ou Balanço.')

    obs = (notes or '').strip()
    if not obs:
        raise ValueError('A observação / motivo é obrigatória para registrar a movimentação.')

    prod = db.um(
        banco,
        'SELECT id, code, name, type, stock_quantity FROM catalog_items WHERE id = %s AND deleted_at IS NULL',
        (item_id,),
    )
    if not prod:
        raise ValueError('Produto não encontrado.')
    if prod.get('type') != 'PRODUCT':
        raise ValueError('Serviços não possuem estoque físico nem movimentação de estoque.')

    saldo_atual = Decimal(str(prod.get('stock_quantity') or 0))
    val = Decimal(str(valor))

    if tipo == 'IN':
        if val <= 0:
            raise ValueError('Informe uma quantidade maior que zero para Entrada.')
        qtd_gravada = val
        novo_saldo = saldo_atual + val
    elif tipo == 'OUT':
        if val <= 0:
            raise ValueError('Informe uma quantidade maior que zero para Saída.')
        if saldo_atual < val:
            raise ValueError(
                f"Saldo insuficiente para saída de {val} unidade(s) do item '{prod['code']}/{prod['name']}' "
                f"(saldo atual: {saldo_atual})."
            )
        qtd_gravada = -val
        novo_saldo = saldo_atual - val
    elif tipo == 'BALANCE':
        if val < 0:
            raise ValueError('O saldo físico contado no Balanço não pode ser negativo.')
        qtd_gravada = val - saldo_atual
        novo_saldo = val
    else:  # ROLLBACK
        if val <= 0:
            raise ValueError('Quantidade de estorno deve ser maior que zero.')
        qtd_gravada = val
        novo_saldo = saldo_atual + val

    # Atualiza saldo do produto e grava extrato Kardex
    db.exe(
        banco,
        'UPDATE catalog_items SET stock_quantity = %s WHERE id = %s',
        (novo_saldo, item_id),
    )
    db.exe(
        banco,
        'INSERT INTO stock_movements '
        '(item_id, sales_order_id, user_id, movement_type, quantity, balance_after, notes) '
        'VALUES (%s, %s, %s, %s, %s, %s, %s)',
        (item_id, sales_order_id, user_id, tipo, qtd_gravada, novo_saldo, obs[:500]),
    )
    return {
        'item_id': item_id,
        'item_code': prod['code'],
        'item_name': prod['name'],
        'movement_type': tipo,
        'quantity': qtd_gravada,
        'previous_balance': saldo_atual,
        'balance_after': novo_saldo,
        'notes': obs[:500],
    }


def _fmt_qtd_kardex(tipo: str, qtd) -> str:
    d = Decimal(str(qtd or 0))
    # Compatibilidade com registros antigos onde OUT podia ter sido salvo positivo
    if tipo == 'OUT' and d > 0:
        d = -d
    sinal = '+' if d > 0 else ''
    # Remove zeros à direita desnecessários (ex: 5.000 -> 5, 2.500 -> 2.5)
    txt = format(d.normalize(), 'f') if d != 0 else '0'
    return f'{sinal}{txt}'


def _fmt_num(v) -> str:
    d = Decimal(str(v or 0))
    return format(d.normalize(), 'f') if d != 0 else '0'


@r.get('', response_class=HTMLResponse)
def listar_movimentacoes(
    request: Request,
    codigo: str = '',
    item: str = '',
    nome: str = '',
    tipo: str = '',
    data: str = '',
    data_inicio: str = '',
    data_fim: str = '',
    pagina: int = 1,
):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'produtos_estoque', u)
    inst = request.state.instancia
    pag = W.normalizar_pagina(pagina)
    offset = (pag - 1) * W.POR_PAGINA

    # Suporta redirecionamento via /estoque?item={código} vindo da tela de Produtos
    cod_efetivo = (codigo or item or '').strip()
    dt_ini = (data_inicio or data or '').strip()
    dt_fim = (data_fim or data or '').strip()
    tipo_efetivo = (tipo or '').strip().upper()

    clausulas = ['1 = 1']
    params: list = []
    if cod_efetivo:
        clausulas.append('(lower(i.code) = lower(%s) OR i.gtin = %s)')
        params.extend([cod_efetivo[:50], cod_efetivo[:50]])
    if nome.strip():
        clausulas.append('i.name ILIKE %s')
        params.append(f'%{nome.strip()[:120]}%')
    if tipo_efetivo in TIPOS_MOVIMENTO:
        clausulas.append('m.movement_type = %s')
        params.append(tipo_efetivo)
    if dt_ini:
        clausulas.append('m.created_at::date >= %s::date')
        params.append(dt_ini[:10])
    if dt_fim:
        clausulas.append('m.created_at::date <= %s::date')
        params.append(dt_fim[:10])

    query = (
        'SELECT m.id, m.item_id, i.code AS item_code, i.name AS item_name, '
        'm.sales_order_id, o.code AS order_code, u.name AS user_name, '
        'm.movement_type, m.quantity, m.balance_after, m.notes, m.created_at '
        'FROM stock_movements m '
        'JOIN catalog_items i ON i.id = m.item_id '
        'JOIN users u ON u.id = m.user_id '
        'LEFT JOIN sales_orders o ON o.id = m.sales_order_id '
        'WHERE ' + ' AND '.join(clausulas) + ' '
        'ORDER BY m.created_at DESC, m.id DESC LIMIT 31 OFFSET %s'
    )
    params.append(offset)
    rows_movs = db.todos(inst['banco'], query, tuple(params))
    raw_movs, paginacao = W.montar_paginacao(request, rows_movs, pagina=pag)
    movs = []
    for m in raw_movs:
        d = dict(m)
        rotulo, classe = TIPOS_MOVIMENTO.get(d['movement_type'], (d['movement_type'], 'badge-receber'))
        d['tipo_rotulo'] = rotulo
        d['tipo_classe'] = classe
        d['qtd_fmt'] = _fmt_qtd_kardex(d['movement_type'], d.get('quantity'))
        d['saldo_fmt'] = _fmt_num(d.get('balance_after'))
        obs = (d.get('notes') or '').strip()
        if not obs and d.get('order_code'):
            obs = (
                f"Estorno — Cancelamento do Pedido de venda nº {d['order_code']}"
                if d['movement_type'] == 'ROLLBACK'
                else f"Pedido de venda nº {d['order_code']}"
            )
        d['notes_exibicao'] = obs or '—'
        movs.append(d)

    produtos = db.todos(
        inst['banco'],
        "SELECT id, code, name, stock_quantity FROM catalog_items "
        "WHERE type = 'PRODUCT' AND deleted_at IS NULL ORDER BY name",
    )
    return W.templates.TemplateResponse(
        request,
        'pdv/estoque.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/estoque',
            movimentacoes=movs,
            paginacao=paginacao,
            produtos=produtos,
            filtro_codigo=cod_efetivo,
            filtro_nome=nome,
            filtro_tipo=tipo_efetivo,
            filtro_data_inicio=dt_ini,
            filtro_data_fim=dt_fim,
        ),
    )


@r.post('/movimentar')
async def movimentar_estoque(request: Request):
    """Lançamento manual Kardex (Entrada, Saída ou Balanço) a partir do modal rápido."""
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'produtos_estoque', u)
    f = await W.ler_form(request)
    banco = request.state.instancia['banco']

    destino = f.get('redirect_to', '/estoque').strip()
    if destino not in ('/estoque', '/itens'):
        destino = '/estoque'

    item_id_raw = f.get('item_id', '').strip()
    if not item_id_raw.isdigit():
        return W.ir(destino, 'Selecione um produto válido.', request)

    tipo = f.get('movement_type', 'IN').strip().upper()
    if tipo not in ('IN', 'OUT', 'BALANCE'):
        return W.ir(destino, 'Tipo inválido para lançamento manual (use Entrada, Saída ou Balanço).', request)

    notes = f.get('notes', '').strip()
    if not notes:
        return W.ir(destino, 'Preencha a observação / motivo antes de salvar a movimentação.', request)

    try:
        valor = _parse_dec(f.get('quantity', ''))
        res = registrar_movimento_estoque(
            banco,
            item_id=int(item_id_raw),
            user_id=u['id'],
            movement_type=tipo,
            valor=valor,
            notes=notes,
        )
    except ValueError as e:
        return W.ir(destino, str(e), request)

    W.auditar(
        request,
        action=f'STOCK_{tipo}',
        target_table='catalog_items',
        target_id=res['item_id'],
        requested_by_user_id=u['id'],
        details={
            'movement_type': tipo,
            'quantity': str(res['quantity']),
            'balance_after': str(res['balance_after']),
            'notes': res['notes'],
        },
    )
    rotulo = TIPOS_MOVIMENTO[tipo][0]
    msg = (
        f"{rotulo} registrada para {res['item_name']} ({res['item_code']}): "
        f"ajuste {_fmt_qtd_kardex(tipo, res['quantity'])}, novo saldo {_fmt_num(res['balance_after'])}."
    )
    return W.ir(destino, msg, request)


@r.post('/entrada')
async def registrar_entrada(request: Request):
    """Atalho compatível de Entrada manual de estoque."""
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'produtos_estoque', u)
    f = await W.ler_form(request)
    banco = request.state.instancia['banco']

    item_id_raw = f.get('item_id', '').strip()
    if not item_id_raw.isdigit():
        return W.ir('/estoque', 'Selecione um produto válido.', request)
    notes = f.get('notes', '').strip() or 'Entrada manual de estoque'
    try:
        qty = _parse_dec(f.get('quantity', '0'))
        res = registrar_movimento_estoque(
            banco,
            item_id=int(item_id_raw),
            user_id=u['id'],
            movement_type='IN',
            valor=qty,
            notes=notes,
        )
    except ValueError as e:
        return W.ir('/estoque', str(e), request)

    W.auditar(
        request,
        action='STOCK_IN',
        target_table='catalog_items',
        target_id=res['item_id'],
        requested_by_user_id=u['id'],
        details={'quantity': str(res['quantity']), 'balance_after': str(res['balance_after']), 'notes': res['notes']},
    )
    return W.ir('/estoque', f"Entrada de {qty} unidade(s) registrada para {res['item_name']}.", request)
