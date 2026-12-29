"""Rotas principais da aplicação operacional `pdv.<dominio>` (Home com 4 atalhos + estatísticas do mês, Cadeado e Transparência)."""
from __future__ import annotations

from decimal import Decimal
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import db, web as W
from .catalogo import MOD, MODULOS, resolver_atalhos_home

r = APIRouter(prefix='/_pdv')


def _fmt_qtd(v) -> str:
    d = Decimal(str(v or 0))
    return format(d.normalize(), 'f') if d != 0 else '0'


def _estatisticas_mes(banco: str) -> dict:
    """Calcula estatísticas mensais para a Página Inicial:
    - Top 5 produtos mais vendidos no mês (somente código, nome e quantidade, do maior para o menor)
    - Média de valor das vendas do mês + quantidade de vendas realizadas no mês + resumo de Contas
    """
    media_vendas = Decimal('0')
    qtd_vendas = 0
    soma_vendas = Decimal('0')
    contas_lancadas = Decimal('0')
    contas_recebidas = Decimal('0')
    top_produtos: list[dict] = []

    try:
        r_v = db.um(
            banco,
            "SELECT COUNT(*) AS qtd_vendas, "
            "COALESCE(SUM(total_amount), 0) AS soma_vendas, "
            "COALESCE(AVG(total_amount), 0) AS media_vendas "
            "FROM sales_orders "
            "WHERE deleted_at IS NULL AND status <> 'CANCELED' "
            "AND date_trunc('month', created_at) = date_trunc('month', NOW())",
        )
        if r_v and 'qtd_vendas' in r_v:
            qtd_vendas = int(r_v.get('qtd_vendas') or 0)
            soma_vendas = Decimal(str(r_v.get('soma_vendas') or 0))
            media_vendas = Decimal(str(r_v.get('media_vendas') or 0))
    except Exception:
        pass

    try:
        r_c = db.um(
            banco,
            "SELECT COALESCE(SUM(amount), 0) AS total_lancado, "
            "COALESCE(SUM(paid_amount), 0) AS total_recebido "
            "FROM accounts_receivable "
            "WHERE status <> 'CANCELED' "
            "AND date_trunc('month', COALESCE(launched_at, created_at)) = date_trunc('month', NOW())",
        )
        if r_c and 'total_lancado' in r_c:
            contas_lancadas = Decimal(str(r_c.get('total_lancado') or 0))
            contas_recebidas = Decimal(str(r_c.get('total_recebido') or 0))
    except Exception:
        pass

    try:
        rows = db.todos(
            banco,
            "SELECT i.code, i.description AS name, SUM(i.quantity) AS qtd_vendida "
            "FROM sales_order_items i "
            "JOIN sales_orders o ON o.id = i.sales_order_id "
            "WHERE o.deleted_at IS NULL AND o.status <> 'CANCELED' "
            "AND i.item_type = 'PRODUCT' "
            "AND date_trunc('month', o.created_at) = date_trunc('month', NOW()) "
            "GROUP BY i.code, i.description "
            "ORDER BY qtd_vendida DESC, i.code ASC "
            "LIMIT 5",
        )
        max_qtd = max((Decimal(str(x.get('qtd_vendida') or 0)) for x in rows), default=Decimal('0'))
        for idx, row in enumerate(rows, start=1):
            q = Decimal(str(row.get('qtd_vendida') or 0))
            pct = int((q / max_qtd) * 100) if max_qtd > 0 else 0
            top_produtos.append({
                'posicao': idx,
                'code': row.get('code') or '',
                'name': row.get('name') or '',
                'qtd_vendida': q,
                'qtd_fmt': _fmt_qtd(q),
                'pct': max(8, pct) if q > 0 else 0,
            })
    except Exception:
        pass

    return {
        'media_vendas': media_vendas,
        'soma_vendas': soma_vendas,
        'qtd_vendas': qtd_vendas,
        'contas_lancadas': contas_lancadas,
        'contas_recebidas': contas_recebidas,
        'top_produtos': top_produtos,
    }


@r.get('/', response_class=HTMLResponse)
def home(request: Request):
    u = W.exige(request, 'acessar_pdv')
    inst = request.state.instancia
    ativos = W.modulos_ativos_instancia(request)
    atalhos = resolver_atalhos_home(
        inst.get('home_atalhos'),
        ativos,
        is_dev=(u.get('role') == 'DEVELOPER'),
    )
    stats = _estatisticas_mes(inst['banco'])
    return W.templates.TemplateResponse(
        request,
        'pdv/home.html',
        W.ctx_instancia(
            request,
            user=u,
            atual='/',
            atalhos_home=atalhos,
            stats=stats,
        ),
    )


@r.get('/modulo-bloqueado/{chave}', response_class=HTMLResponse)
def modulo_bloqueado(request: Request, chave: str):
    u = W.exige(request, 'acessar_pdv')
    mod = MOD.get(chave)
    nome = mod[1] if mod else chave
    return W.templates.TemplateResponse(
        request,
        'pdv/modulo_bloqueado.html',
        W.ctx_instancia(request, user=u, atual=f'/modulo-bloqueado/{chave}', modulo_chave=chave, modulo_nome=nome),
    )


@r.get('/transparencia-modulos', response_class=HTMLResponse)
def transparencia_modulos(request: Request):
    u = W.exige(request, 'acessar_pdv')
    return W.templates.TemplateResponse(
        request,
        'pdv/transparencia.html',
        W.ctx_instancia(request, user=u, atual='/transparencia-modulos', lista_modulos=MODULOS),
    )


# Endpoint de módulo fiscal travado no protótipo (NF-e / NFS-e)
@r.get('/nf', response_class=HTMLResponse)
def nf_guard(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'nf', u)
    return HTMLResponse('<h1>NF-e / NFS-e</h1>')
