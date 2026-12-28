"""Testes do limitador de 30 linhas por página em todas as listagens do sistema."""
from __future__ import annotations

import os
from pathlib import Path
from starlette.requests import Request

os.environ['COOKIE_SEGURO'] = '0'

from app import web as W

ROOT = Path(__file__).resolve().parent.parent


def _fake_request(path: str, qs: str = '') -> Request:
    return Request({
        'type': 'http',
        'method': 'GET',
        'path': path,
        'query_string': qs.encode('utf-8'),
        'headers': [],
        'scheme': 'http',
        'server': ('pdv.cliente.localhost', 80),
    })


def test_montar_paginacao_limita_30_linhas_e_preserva_filtros():
    assert W.POR_PAGINA == 30
    # Simula path já reescrito pelo RoteadorPorDominio (/_pdv/itens) -> deve gerar URL pública /itens?...
    req = _fake_request('/_pdv/itens', 'nome=caneta&tipo=PRODUCT')

    # 31 registros retornados pelo LIMIT 31 -> exibe exatamente 30 e habilita Próxima -> página 2
    rows_p1 = [{'id': i} for i in range(1, 32)]
    itens_p1, pag1 = W.montar_paginacao(req, rows_p1, pagina=1)
    assert len(itens_p1) == 30
    assert pag1['pagina'] == 1
    assert pag1['tem_anterior'] is False
    assert pag1['tem_proxima'] is True
    assert pag1['url_proxima'].startswith('/itens?')
    assert '/_pdv' not in pag1['url_proxima']
    assert 'nome=caneta' in pag1['url_proxima']
    assert 'pagina=2' in pag1['url_proxima']

    # Também remove prefixos /_admin e /_k
    _, pag_adm = W.montar_paginacao(_fake_request('/_admin/usuarios'), rows_p1, pagina=1)
    assert pag_adm['url_proxima'] == '/usuarios?pagina=2'
    _, pag_k = W.montar_paginacao(_fake_request('/_k/'), rows_p1, pagina=1)
    assert pag_k['url_proxima'] == '/?pagina=2'

    # Página 2 com 10 registros restantes -> tem_anterior=True, tem_proxima=False
    rows_p2 = [{'id': i} for i in range(31, 41)]
    itens_p2, pag2 = W.montar_paginacao(req, rows_p2, pagina=2)
    assert len(itens_p2) == 10
    assert pag2['tem_anterior'] is True
    assert pag2['tem_proxima'] is False
    assert 'pagina=1' in pag2['url_anterior']


def test_todas_listagens_usam_limit_31_e_incluem_partial_paginacao():
    rotas = [
        'app/clientes.py',
        'app/catalogo_itens.py',
        'app/propostas.py',
        'app/pedidos_venda.py',
        'app/estoque.py',
        'app/contas.py',
        'app/admin_painel.py',
        'app/console_kura.py',
    ]
    for arq in rotas:
        txt = (ROOT / arq).read_text(encoding='utf-8')
        assert 'LIMIT 31 OFFSET %s' in txt, f'{arq} não usa LIMIT 31 OFFSET %s'
        assert 'montar_paginacao' in txt, f'{arq} não usa montar_paginacao'

    templates = [
        'app/templates/pdv/clientes.html',
        'app/templates/pdv/itens.html',
        'app/templates/pdv/propostas.html',
        'app/templates/pdv/pedidos.html',
        'app/templates/pdv/estoque.html',
        'app/templates/pdv/contas.html',
        'app/templates/admin/usuarios.html',
        'app/templates/admin/auditoria.html',
        'app/templates/admin/relatorios.html',
        'app/templates/console/index.html',
    ]
    for tpl in templates:
        txt = (ROOT / tpl).read_text(encoding='utf-8')
        assert 'partials/paginacao.html' in txt, f'{tpl} não inclui partials/paginacao.html'
