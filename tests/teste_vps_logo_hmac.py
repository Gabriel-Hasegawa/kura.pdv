"""Testes de produção:
  - Upload de logo pelo PC + rota segura /midia/{slug}/{arquivo} (anti Path Traversal)
  - Opções pós-criação: Implantar no ambiente atual vs Gerar Script de VPS dedicada (com logo Base64)
  - Trava real de assinatura HMAC em runtime (PAPEL=no) contra adulteração de .env
"""
from __future__ import annotations

import os
import re
from pathlib import Path

os.environ['COOKIE_SEGURO'] = '0'

from fastapi.testclient import TestClient

from app import config, db, email_saida as EM, licenca as LIC, provision, web as W
from app.main import app
from tests.teste_sprint2_kura_modulos_tema import FakeDBSprint2


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


def test_upload_logo_pc_e_script_vps_dedicada_com_logo_embutida(monkeypatch, tmp_path):
    fake = FakeDBSprint2()
    orig_um = fake.um
    orig_todos = fake.todos

    def um_ext(banco, q, params=()):
        s = fake._sql(q)
        if 'FROM instancias WHERE id = %s' in s:
            return next((dict(i) for i in fake.instancias if i['id'] == params[0]), None)
        return orig_um(banco, q, params)

    def todos_ext(banco, q, params=()):
        s = fake._sql(q)
        if 'FROM instancia_modulos WHERE instancia_id = %s' in s:
            return [m for m in fake.instancia_modulos if m['instancia_id'] == params[0] and m['contratado']]
        return orig_todos(banco, q, params)

    monkeypatch.setattr(db, 'um', um_ext)
    monkeypatch.setattr(db, 'todos', todos_ext)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(provision, 'preparar_instancia', lambda b: None)
    monkeypatch.setattr(EM, '_ENVIADOR_CUSTOM', lambda *a, **kw: None)
    monkeypatch.setattr(config, 'DADOS_DIR', str(tmp_path))

    client = TestClient(app, base_url='http://kura.localhost')
    c_lg = _csrf(client.get('/login').text)
    client.post('/login', data={'csrf': c_lg, 'email': 'gestor@kura.dev', 'senha': 'GestorForte@2026'}, follow_redirects=False)

    r_nova = client.get('/instancias/nova')
    csrf_tok = _csrf(r_nova.text)

    # 1. Envia logo PNG falsa pelo formulário multipart
    png_bytes = b'\x89PNG\r\n\x1a\nfake-logo-bytes'
    r_cria = client.post(
        '/instancias/nova',
        data={
            'csrf': csrf_tok,
            'nome': 'Padaria Central',
            'slug': 'padaria-central',
            'dominio_base': 'padariacentral.com.br',
            'max_users': '4',
            'modulos': ['produtos_estoque', 'frente_caixa'],
            'cor_primaria': '#7C2D12',
            'cor_secundaria': '#EA580C',
            'fonte': 'Inter',
            'navbar_posicao': 'top',
            'sa_nome': 'Pedro Padeiro',
            'sa_cpf': '12345678901',
            'sa_email': 'pedro@padariacentral.com.br',
        },
        files={'logo_file': ('minha-logo.png', png_bytes, 'image/png')},
    )
    assert r_cria.status_code == 200
    # Tela pós-criação oferece as 2 opções explícitas
    assert '1. Implantar no ambiente atual' in r_cria.text
    assert '2. Implantar em VPS dedicada' in r_cria.text
    assert fake.instancias[0]['logo_url'] == '/midia/padaria-central/logo.png'
    assert (Path(tmp_path) / 'padaria-central' / 'logo.png').read_bytes() == png_bytes

    # 2. Rota /midia serve a logo salva e bloqueia Path Traversal
    assert client.get('/midia/padaria-central/logo.png').content == png_bytes
    assert client.get('/midia/padaria-central/../../etc/passwd').status_code == 404
    assert client.get('/midia/padaria-central/shell.sh').status_code == 404

    # 3. Gera Script de VPS Dedicada com dados da VPS (IP/SSH) -> herda suporte/SSL da FGG tech + logo em Base64!
    r_vps = client.post(
        '/instancias/1/gerar-vps',
        data={
            'csrf': _csrf(r_cria.text),
            'vps_ip': '147.93.10.25',
            'ssh_user': 'root',
            'ssh_port': '22',
        },
    )
    assert r_vps.status_code == 200
    assert 'ssh -p 22 root@147.93.10.25' in r_vps.text
    assert 'LOGO_B64' in r_vps.text
    assert 'PG_PASSWORD=' in r_vps.text
    assert 'TOTP_CHAVE=' in r_vps.text
    assert 'LICENCA_ASSINATURA=' in r_vps.text
    assert 'TEMA_COR_PRIMARIA=#7C2D12' in r_vps.text
    assert 'TEMA_NAVBAR_POSICAO=top' in r_vps.text


def test_trava_hmac_em_runtime_detecta_adulteracao_no_env(monkeypatch):
    lic = LIC.gerar_licenca('cliente-x', 3, ['contas'])
    monkeypatch.setattr(config, 'PAPEL', 'no')
    monkeypatch.setattr(config, 'INSTANCIA', 'cliente-x')
    monkeypatch.setattr(config, 'MAX_USERS', 3)
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda', 'contas'}))
    monkeypatch.setattr(config, 'LICENCA_ASSINATURA', lic['assinatura'])

    # Assinatura válida -> módulos e max_users preservados
    inst_ok = W._instancia_env_padrao()
    assert inst_ok['max_users'] == 3
    assert 'contas' in inst_ok['modulos_ativos']

    # Alguém adulterou MAX_USERS=50 no .env da VPS -> trava imediatamente!
    monkeypatch.setattr(config, 'MAX_USERS', 50)
    inst_adulterada = W._instancia_env_padrao()
    assert inst_adulterada['max_users'] == 0
    assert inst_adulterada['modulos_ativos'] == set(config.MODULOS_BASICOS)
