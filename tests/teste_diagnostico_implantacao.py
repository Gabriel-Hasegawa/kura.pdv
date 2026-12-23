"""Testes do diagnóstico prévio e modal de confirmação na implantação local:
  - Ambiente limpo implanta direto
  - Banco/sistema já existente exige confirmação em modal
  - Convergência de subdomínios gera alerta de ambiguidade + confirmação
  - Conflito exato de domínio/banco com outra instância bloqueia implantação (HTTP 409)
"""
from __future__ import annotations

import os
import re

os.environ['COOKIE_SEGURO'] = '0'

from fastapi.testclient import TestClient

from app import config, db, provision
from app.main import app
from tests.teste_sprint2_kura_modulos_tema import FakeDBSprint2


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


def _setup_console(monkeypatch, instancias: list[dict], info_db: dict):
    fake = FakeDBSprint2()
    fake.instancias = [dict(i) for i in instancias]
    orig_um = fake.um
    orig_todos = fake.todos
    chamadas_preparar: list[str] = []

    def um_ext(banco, q, params=()):
        s = fake._sql(q)
        if 'FROM instancias WHERE id = %s' in s:
            return next((dict(i) for i in fake.instancias if i['id'] == params[0]), None)
        return orig_um(banco, q, params)

    def todos_ext(banco, q, params=()):
        s = fake._sql(q)
        if 'FROM instancia_modulos WHERE instancia_id = %s' in s:
            return [m for m in fake.instancia_modulos if m['instancia_id'] == params[0] and m['contratado']]
        if 'FROM instancias WHERE id <> %s' in s:
            return [dict(i) for i in fake.instancias if i['id'] != params[0]]
        return orig_todos(banco, q, params)

    monkeypatch.setattr(db, 'um', um_ext)
    monkeypatch.setattr(db, 'todos', todos_ext)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(provision, 'inspecionar_banco_local', lambda b: dict(info_db))
    monkeypatch.setattr(provision, 'preparar_instancia', lambda b: chamadas_preparar.append(b))
    monkeypatch.setattr(config, 'PAPEL', 'tudo')
    monkeypatch.setattr(config, 'DOMINIO_KURA', 'kura.localhost')

    client = TestClient(app, base_url='http://kura.localhost')
    c_lg = _csrf(client.get('/login').text)
    client.post(
        '/login',
        data={'csrf': c_lg, 'email': 'gestor@kura.dev', 'senha': 'GestorForte@2026'},
        follow_redirects=False,
    )
    return client, chamadas_preparar


def _inst_padrao(iid=1, slug='loja1', nome='Loja 1', dom='loja1.com.br', banco='kura_loja1'):
    return {
        'id': iid,
        'slug': slug,
        'nome': nome,
        'dominio_base': dom,
        'dominio_pdv': f'pdv.{dom}',
        'dominio_admin': f'admin.{dom}',
        'banco': banco,
        'max_users': 5,
        'logo_url': '/static/img/logo-padrao.svg',
        'cor_primaria': '#0F2C59',
        'cor_secundaria': '#2563EB',
        'fonte': 'Inter',
        'navbar_posicao': 'left',
        'ativo': True,
    }


def test_ambiente_limpo_implanta_sem_pedir_confirmacao(monkeypatch):
    client, chamadas = _setup_console(
        monkeypatch,
        [_inst_padrao()],
        {'banco_existe': False, 'usuarios_count': 0, 'pedidos_count': 0},
    )
    r_diag = client.get('/instancias/1/verificar-ambiente')
    assert r_diag.status_code == 200
    d = r_diag.json()
    assert d['sistema_existente'] is False
    assert d['bloqueado'] is False
    assert d['precisa_confirmacao'] is False

    csrf = _csrf(client.get('/instancias/1').text)
    r_imp = client.post('/instancias/1/implantar-local', data={'csrf': csrf, 'confirmar_reimplantacao': '0'})
    assert r_imp.status_code == 200
    assert 'implantada no ambiente atual' in r_imp.text
    assert chamadas == ['kura_loja1']


def test_sistema_ja_existente_abre_modal_e_exige_confirmacao(monkeypatch):
    client, chamadas = _setup_console(
        monkeypatch,
        [_inst_padrao()],
        {'banco_existe': True, 'usuarios_count': 3, 'pedidos_count': 12},
    )
    r_diag = client.get('/instancias/1/verificar-ambiente')
    d = r_diag.json()
    assert d['sistema_existente'] is True
    assert d['precisa_confirmacao'] is True
    assert d['bloqueado'] is False
    assert d['usuarios_count'] == 3 and d['pedidos_count'] == 12

    # Sem confirmação: NÃO executa preparar_instancia e abre o modal de confirmação
    csrf = _csrf(client.get('/instancias/1').text)
    r_sem = client.post('/instancias/1/implantar-local', data={'csrf': csrf, 'confirmar_reimplantacao': '0'})
    assert r_sem.status_code == 200
    assert chamadas == []
    assert 'abrirModalDiagnostico(' in r_sem.text

    # Com confirmação explícita: executa preparar_instancia
    r_com = client.post('/instancias/1/implantar-local', data={'csrf': csrf, 'confirmar_reimplantacao': '1'})
    assert r_com.status_code == 200
    assert chamadas == ['kura_loja1']
    assert 'implantada no ambiente atual' in r_com.text


def test_convergencia_subdominio_alerta_e_conflito_exato_bloqueia_409(monkeypatch):
    # Cenário A: convergência de subdomínio (filial.loja1.com.br dentro de loja1.com.br)
    client_a, chamadas_a = _setup_console(
        monkeypatch,
        [
            _inst_padrao(1, 'loja1', 'Loja Matriz', 'loja1.com.br', 'kura_loja1'),
            _inst_padrao(2, 'filial1', 'Filial 1', 'filial.loja1.com.br', 'kura_filial1'),
        ],
        {'banco_existe': False, 'usuarios_count': 0, 'pedidos_count': 0},
    )
    d_a = client_a.get('/instancias/2/verificar-ambiente').json()
    assert d_a['bloqueado'] is False
    assert d_a['precisa_confirmacao'] is True
    assert any('Convergência de subdomínios' in msg for msg in d_a['ambiguidades'])
    assert chamadas_a == []

    # Cenário B: conflito exato de domínio com outra instância -> bloqueio rígido 409 mesmo com confirmação
    client_b, chamadas_b = _setup_console(
        monkeypatch,
        [
            _inst_padrao(1, 'loja1', 'Loja Matriz', 'loja1.com.br', 'kura_loja1'),
            _inst_padrao(2, 'loja1-dup', 'Loja Duplicada', 'loja1.com.br', 'kura_loja1_dup'),
        ],
        {'banco_existe': False, 'usuarios_count': 0, 'pedidos_count': 0},
    )
    d_b = client_b.get('/instancias/2/verificar-ambiente').json()
    assert d_b['bloqueado'] is True
    assert any('Conflito exato de domínio' in msg for msg in d_b['conflitos_criticos'])

    csrf_b = _csrf(client_b.get('/instancias/2').text)
    r_bloq = client_b.post('/instancias/2/implantar-local', data={'csrf': csrf_b, 'confirmar_reimplantacao': '1'})
    assert r_bloq.status_code == 409
    assert chamadas_b == []
    assert 'Implantação bloqueada' in r_bloq.text
