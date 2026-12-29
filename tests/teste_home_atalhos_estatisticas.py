"""Testes dos 4 botões de acessibilidade da Página Inicial (configuráveis no kura)
e das estatísticas mensais (Top 5 produtos mais vendidos + Média de valor das vendas).
"""
from __future__ import annotations

import os
import re
from decimal import Decimal
from pathlib import Path

os.environ['COOKIE_SEGURO'] = '0'

from fastapi.testclient import TestClient

from app import catalogo as CAT, config, db, licenca as LIC, security
from app.main import app

ROOT = Path(__file__).resolve().parent.parent


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


def test_resolver_atalhos_home_limita_4_e_respeita_modulos_ativos():
    # Tenta passar 6 atalhos -> retorna no máximo 4
    res = CAT.resolver_atalhos_home(
        ['frente_caixa', 'pedidos_venda', 'proposta_comercial', 'clientes', 'produtos_estoque', 'contas'],
        {'clientes', 'pedidos_venda', 'frente_caixa', 'proposta_comercial', 'produtos_estoque', 'contas'},
    )
    assert len(res) == 4
    assert [a['chave'] for a in res] == ['frente_caixa', 'pedidos_venda', 'proposta_comercial', 'clientes']

    # Instância sem frente_caixa nem produtos_estoque -> ignora esses atalhos automaticamente
    res_serv = CAT.resolver_atalhos_home(
        'frente_caixa,pedidos_venda,clientes,produtos_estoque,contas',
        {'clientes', 'pedidos_venda', 'contas'},
    )
    assert [a['chave'] for a in res_serv] == ['pedidos_venda', 'clientes', 'contas']


def test_home_exibe_4_atalhos_no_topo_media_vendas_e_top5_produtos_do_mes(monkeypatch):
    seg = security.novo_segredo_totp()
    user = {
        'id': 1,
        'name': 'Operador Home',
        'email': 'home@loja.com',
        'role': 'OPERATOR',
        'password_hash': security.hash_senha('SenhaForte@123'),
        'totp_secret': security.cifrar(seg),
        'totp_enabled': True,
        'onboarding_completed': True,
        'recovery_codes_hashes': [],
        'is_active': True,
        'failed_login_attempts': 0,
        'locked_until': None,
    }

    def fake_um(banco, q, params=()):
        from psycopg import sql as psql
        s = ''.join(p._obj if isinstance(p, psql.SQL) else ('.'.join(p._obj) if isinstance(p, psql.Identifier) else str(p)) for p in q) if isinstance(q, psql.Composed) else str(q)
        if 'FROM login_tentativas' in s:
            return {'n': 0}
        if 'FROM users' in s:
            return user
        if 'AVG(total_amount)' in s:
            return {'qtd_vendas': 12, 'soma_vendas': Decimal('3600.00'), 'media_vendas': Decimal('300.00')}
        if 'FROM accounts_receivable' in s:
            return {'total_lancado': Decimal('3600.00'), 'total_recebido': Decimal('2850.50')}
        return None

    def fake_todos(banco, q, params=()):
        s = str(q)
        if 'FROM sales_order_items' in s:
            return [
                {'code': '1', 'name': 'Caneta Azul', 'qtd_vendida': Decimal('50')},
                {'code': '2', 'name': 'Caderno 10M', 'qtd_vendida': Decimal('32')},
                {'code': '3', 'name': 'Borracha Branca', 'qtd_vendida': Decimal('21')},
                {'code': '4', 'name': 'Lápis HB', 'qtd_vendida': Decimal('15')},
                {'code': '5', 'name': 'Régua 30cm', 'qtd_vendida': Decimal('8')},
            ]
        return []

    monkeypatch.setattr(db, 'um', fake_um)
    monkeypatch.setattr(db, 'todos', fake_todos)
    monkeypatch.setattr(db, 'exe', lambda *a, **kw: None)
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda', 'frente_caixa', 'produtos_estoque', 'contas'}))
    monkeypatch.setattr(config, 'HOME_ATALHOS', 'frente_caixa,pedidos_venda,controle_estoque,contas')

    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    csrf = _csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': csrf, 'email': 'home@loja.com', 'senha': 'SenhaForte@123'}, follow_redirects=False)
    client.post('/auth/2fa', data={'csrf': csrf, 'codigo': security.totp(seg)}, follow_redirects=False)

    r = client.get('/')
    assert r.status_code == 200
    # 4 botões de acessibilidade configurados no topo
    assert r.text.count('class="home-atalho-btn"') == 4
    assert 'Controle de Estoque' in r.text
    # Média de valor das vendas + quantidade em caixa baixa + vínculo com Contas
    assert 'R$ 300,00' in r.text
    assert '12 vendas realizadas no mês' in r.text
    assert 'R$ 2.850,50' in r.text
    # Top 5 produtos mais vendidos (do maior para o menor)
    assert 'Produtos Mais Vendidos (Mês) — Top 5' in r.text
    assert r.text.index('Caneta Azul') < r.text.index('Caderno 10M') < r.text.index('Régua 30cm')
    assert '50 un.' in r.text


def test_env_vps_exporta_home_atalhos_e_migration_009_existe():
    inst = {
        'slug': 'loja-x',
        'nome': 'Loja X',
        'dominio_base': 'lojax.com.br',
        'dominio_pdv': 'pdv.lojax.com.br',
        'dominio_admin': 'admin.lojax.com.br',
        'banco': 'kura_loja_x',
        'max_users': 5,
        'logo_url': '/static/img/logo-padrao.svg',
        'cor_primaria': '#0F2C59',
        'cor_secundaria': '#2563EB',
        'fonte': 'Inter',
        'navbar_posicao': 'left',
        'home_atalhos': 'frente_caixa,pedidos_venda,clientes,contas',
    }
    lic = LIC.gerar_licenca(inst['slug'], 5, ['frente_caixa', 'contas'])
    env_txt = LIC.gerar_env_instancia(inst, ['frente_caixa', 'contas'], lic)
    assert 'HOME_ATALHOS=frente_caixa,pedidos_venda,clientes,contas' in env_txt

    mig009 = (ROOT / 'app' / 'migrations' / '009_plataforma_atalhos_home.sql').read_text(encoding='utf-8')
    assert 'home_atalhos' in mig009
    df = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
    assert '*plataforma*.sql' in df
