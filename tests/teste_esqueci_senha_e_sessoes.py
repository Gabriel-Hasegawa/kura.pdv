"""Testes de Esqueci a Senha (código de recuperação uso único + 2FA de Super Admin/Gestor),
tempo de sessão (PDV ilimitado vs Admin/kura 30 min) e modal de confirmação de saída.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

os.environ['COOKIE_SEGURO'] = '0'

from fastapi.testclient import TestClient

from app import acesso as AC, config, db, security
from app.main import app

ROOT = Path(__file__).resolve().parent.parent


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m, 'Token CSRF não encontrado'
    return m.group(1)


class FakeDBReset:
    def __init__(self):
        self.sa_seg = security.novo_segredo_totp()
        self.op_seg = security.novo_segredo_totp()
        self.op_cods, self.op_hashes = security.codigos_recuperacao(4)
        self.g_seg = security.novo_segredo_totp()
        self.g_cods, self.g_hashes = security.codigos_recuperacao(4)

        self.users = [
            {
                'id': 1,
                'name': 'Dono Super',
                'email': 'dono@loja.com',
                'role': 'SUPER_ADMIN',
                'password_hash': security.hash_senha('SenhaDono@123'),
                'totp_secret': security.cifrar(self.sa_seg),
                'totp_enabled': True,
                'onboarding_completed': True,
                'recovery_codes_hashes': [],
                'is_active': True,
                'failed_login_attempts': 0,
                'locked_until': None,
            },
            {
                'id': 2,
                'name': 'Operador Caixa',
                'email': 'caixa@loja.com',
                'role': 'OPERATOR',
                'password_hash': security.hash_senha('SenhaCaixa@123'),
                'totp_secret': security.cifrar(self.op_seg),
                'totp_enabled': True,
                'onboarding_completed': True,
                'recovery_codes_hashes': list(self.op_hashes),
                'is_active': True,
                'failed_login_attempts': 0,
                'locked_until': None,
            },
        ]
        self.gestores = [
            {
                'id': 1,
                'nome': 'Gestor FGG',
                'email': 'gestor@kura.dev',
                'senha_hash': security.hash_senha('GestorForte@2026'),
                'totp_segredo': security.cifrar(self.g_seg),
                'totp_ativo': True,
                'recuperacao': list(self.g_hashes),
                'ativo': True,
                'falhas': 0,
                'bloqueado_ate': None,
            }
        ]
        self.audit_logs: list[dict] = []
        self.log_console: list[dict] = []

    def _s(self, q) -> str:
        from psycopg import sql as psql
        if isinstance(q, psql.Composed):
            return ''.join(self._s(p) for p in q)
        if isinstance(q, psql.SQL):
            return q._obj
        if isinstance(q, psql.Identifier):
            return '.'.join(q._obj)
        return str(q)

    def _unwrap(self, v):
        return v.obj if hasattr(v, 'obj') else v

    def um(self, banco, q, params=()):
        s = self._s(q)
        if 'FROM login_tentativas' in s:
            return {'n': 0}
        if 'FROM users' in s and 'lower(email)' in s:
            return next((u for u in self.users if u['email'].lower() == str(params[0]).lower()), None)
        if 'FROM users' in s and 'WHERE id = %s' in s:
            return next((u for u in self.users if u['id'] == params[0]), None)
        if 'FROM gestores' in s and 'lower(email)' in s:
            return next((g for g in self.gestores if g['email'].lower() == str(params[0]).lower()), None)
        if 'FROM gestores' in s and 'WHERE id = %s' in s:
            return next((g for g in self.gestores if g['id'] == params[0]), None)
        if 'COUNT(*)' in s:
            return {'n': 0, 'total': 0}
        return None

    def todos(self, banco, q, params=()):
        s = self._s(q)
        if 'FROM users' in s and "role = 'SUPER_ADMIN'" in s:
            return [{'id': u['id'], 'nome': u['name'], 'email': u['email']} for u in self.users if u['role'] == 'SUPER_ADMIN']
        if 'FROM gestores' in s and 'totp_ativo = TRUE' in s:
            return [{'id': g['id'], 'nome': g['nome'], 'email': g['email']} for g in self.gestores if g['totp_ativo']]
        return []

    def exe(self, banco, q, params=()):
        s = self._s(q)
        if 'UPDATE users SET password_hash = %s, recovery_codes_hashes = %s' in s:
            for u in self.users:
                if u['id'] == params[2]:
                    u['password_hash'] = params[0]
                    u['recovery_codes_hashes'] = list(self._unwrap(params[1]))
            return None
        if 'UPDATE users SET password_hash = %s' in s:
            for u in self.users:
                if u['id'] == params[1]:
                    u['password_hash'] = params[0]
            return None
        if 'UPDATE gestores SET senha_hash = %s, recuperacao = %s' in s:
            for g in self.gestores:
                if g['id'] == params[2]:
                    g['senha_hash'] = params[0]
                    g['recuperacao'] = list(self._unwrap(params[1]))
            return None
        if 'UPDATE gestores SET senha_hash = %s' in s:
            for g in self.gestores:
                if g['id'] == params[1]:
                    g['senha_hash'] = params[0]
            return None
        if 'INSERT INTO audit_logs' in s:
            self.audit_logs.append({'action': params[0], 'target_id': params[2], 'approved_by': params[4]})
        if 'INSERT INTO log_console' in s:
            self.log_console.append({'quem': params[0], 'acao': params[1]})
        return None


def test_esqueci_senha_recuperacao_uso_unico_e_2fa_super_admin_nos_3_paineis(monkeypatch):
    fake = FakeDBReset()
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)

    # 1. Botão "Esqueci a senha" presente nos 3 painéis (pdv, admin, kura)
    c_pdv = TestClient(app, base_url='http://pdv.cliente.localhost')
    c_adm = TestClient(app, base_url='http://admin.cliente.localhost')
    c_kura = TestClient(app, base_url='http://kura.localhost')
    assert '/auth/esqueci-senha' in c_pdv.get('/auth/login').text
    assert '/auth/esqueci-senha' in c_adm.get('/auth/login').text
    assert '/esqueci-senha' in c_kura.get('/login').text

    # 2. Redefinição via código de recuperação (uso único) no PDV
    r_form = c_pdv.get('/auth/esqueci-senha')
    assert r_form.status_code == 200
    assert 'Dono Super' in r_form.text
    csrf_p = _csrf(r_form.text)
    cod_unico = fake.op_cods[0]

    r_ok = c_pdv.post(
        '/auth/esqueci-senha',
        data={
            'csrf': csrf_p,
            'metodo': 'recuperacao',
            'email': 'caixa@loja.com',
            'codigo_recuperacao': cod_unico,
            'nova_senha': 'NovaSenha@2026',
            'confirma': 'NovaSenha@2026',
        },
        follow_redirects=False,
    )
    assert r_ok.status_code == 303
    assert security.confere_senha('NovaSenha@2026', fake.users[1]['password_hash'])
    # Código foi desvinculado imediatamente (restam 3 de 4)
    assert len(fake.users[1]['recovery_codes_hashes']) == 3

    # 3. Tentar reutilizar o MESMO código de recuperação falha (401)
    r_reuse = c_pdv.post(
        '/auth/esqueci-senha',
        data={
            'csrf': csrf_p,
            'metodo': 'recuperacao',
            'email': 'caixa@loja.com',
            'codigo_recuperacao': cod_unico,
            'nova_senha': 'OutraSenha@2026',
            'confirma': 'OutraSenha@2026',
        },
        follow_redirects=False,
    )
    assert r_reuse.status_code == 401
    assert 'inválido ou já utilizado' in r_reuse.text

    # 4. Redefinição via 2FA de Super Admin no painel admin
    csrf_a = _csrf(c_adm.get('/auth/esqueci-senha').text)
    # Código TOTP errado falha
    r_totp_err = c_adm.post(
        '/auth/esqueci-senha',
        data={
            'csrf': csrf_a,
            'metodo': 'super_admin_2fa',
            'email': 'caixa@loja.com',
            'super_admin_id': '1',
            'codigo_totp': '000000',
            'nova_senha': 'Senha2FA@2026',
            'confirma': 'Senha2FA@2026',
        },
        follow_redirects=False,
    )
    assert r_totp_err.status_code == 401

    # Código TOTP válido do SUPER_ADMIN aprova e registra auditoria
    totp_sa = security.totp(fake.sa_seg)
    r_totp_ok = c_adm.post(
        '/auth/esqueci-senha',
        data={
            'csrf': csrf_a,
            'metodo': 'super_admin_2fa',
            'email': 'caixa@loja.com',
            'super_admin_id': '1',
            'codigo_totp': totp_sa,
            'nova_senha': 'Senha2FA@2026',
            'confirma': 'Senha2FA@2026',
        },
        follow_redirects=False,
    )
    assert r_totp_ok.status_code == 303
    assert security.confere_senha('Senha2FA@2026', fake.users[1]['password_hash'])
    assert any(l['action'] == 'PASSWORD_RESET_SUPER_ADMIN_2FA' and l['approved_by'] == 1 for l in fake.audit_logs)

    # 5. Redefinição no painel central kura (código de recuperação uso único)
    csrf_k = _csrf(c_kura.get('/esqueci-senha').text)
    cod_g = fake.g_cods[0]
    r_k_ok = c_kura.post(
        '/esqueci-senha',
        data={
            'csrf': csrf_k,
            'metodo': 'recuperacao',
            'email': 'gestor@kura.dev',
            'codigo_recuperacao': cod_g,
            'nova_senha': 'NovaGestor@2026',
            'confirma': 'NovaGestor@2026',
        },
        follow_redirects=False,
    )
    assert r_k_ok.status_code == 303
    assert security.confere_senha('NovaGestor@2026', fake.gestores[0]['senha_hash'])
    assert len(fake.gestores[0]['recuperacao']) == 3
    # Reuso bloqueado
    r_k_reuse = c_kura.post(
        '/esqueci-senha',
        data={
            'csrf': csrf_k,
            'metodo': 'recuperacao',
            'email': 'gestor@kura.dev',
            'codigo_recuperacao': cod_g,
            'nova_senha': 'OutraGestor@2026',
            'confirma': 'OutraGestor@2026',
        },
        follow_redirects=False,
    )
    assert r_k_reuse.status_code == 401


def test_sessao_pdv_ilimitada_vs_admin_e_kura_expiram_em_30min_e_modal_saida(monkeypatch):
    fake = FakeDBReset()
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(config, 'SESSAO_INATIVIDADE_MIN', 30)

    # 1. Login completo no PDV e no Admin (usando SUPER_ADMIN)
    c_pdv = TestClient(app, base_url='http://pdv.cliente.localhost')
    csrf = _csrf(c_pdv.get('/auth/login').text)
    c_pdv.post('/auth/login', data={'csrf': csrf, 'email': 'dono@loja.com', 'senha': 'SenhaDono@123'}, follow_redirects=False)
    c_pdv.post('/auth/2fa', data={'csrf': csrf, 'codigo': security.totp(fake.sa_seg)}, follow_redirects=False)

    c_adm = TestClient(app, base_url='http://admin.cliente.localhost')
    csrf_a = _csrf(c_adm.get('/auth/login').text)
    c_adm.post('/auth/login', data={'csrf': csrf_a, 'email': 'dono@loja.com', 'senha': 'SenhaDono@123'}, follow_redirects=False)
    c_adm.post('/auth/2fa', data={'csrf': csrf_a, 'codigo': security.totp(fake.sa_seg)}, follow_redirects=False)

    c_kura = TestClient(app, base_url='http://kura.localhost')
    csrf_k = _csrf(c_kura.get('/login').text)
    c_kura.post('/login', data={'csrf': csrf_k, 'email': 'gestor@kura.dev', 'senha': 'GestorForte@2026'}, follow_redirects=False)

    # Avança o relógio em 6 horas (muito além dos 30 min)
    agora_futuro = time.time() + 6 * 3600
    monkeypatch.setattr(AC.time, 'time', lambda: agora_futuro)

    # PDV: permanece conectado por tempo ilimitado!
    r_pdv = c_pdv.get('/', follow_redirects=False)
    assert r_pdv.status_code == 200
    assert 'modal-confirmar-saida' in r_pdv.text

    # Admin: sessão expira após 30 min de inatividade!
    r_adm = c_adm.get('/', follow_redirects=False)
    assert r_adm.status_code == 303
    assert '/auth/login' in r_adm.headers['location']

    # kura: sessão expira após 30 min de inatividade!
    r_kura = c_kura.get('/', follow_redirects=False)
    assert r_kura.status_code == 303
    assert '/login' in r_kura.headers['location']

    # Modal de confirmação de saída presente também nos templates do console kura
    idx_kura = (ROOT / 'app' / 'templates' / 'console' / 'index.html').read_text(encoding='utf-8')
    assert 'modal-confirmar-saida-console' in idx_kura
