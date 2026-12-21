"""Testes automatizados da Sprint 3:
  - Painel administrativo `admin.*`: gestão de usuários, alteração de cargo, ativar/desativar,
    trava max_users na criação e na reativação, bloqueio de escalonamento DEVELOPER e proteção do único SUPER_ADMIN
  - Fluxo de exclusão com aprovação 2FA do SUPER_ADMIN para OPERATOR (Soft Delete + audit_logs)
  - Proteção do "Consumidor Final" contra exclusão mesmo com aprovação 2FA ou por SUPER_ADMIN
  - Testes de SQL Injection na rota de exclusão (whitelist de tabelas) e filtros de auditoria
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone

os.environ['COOKIE_SEGURO'] = '0'

import pytest
from fastapi.testclient import TestClient

from app import config, db, email_saida as EM, security
from app.main import app


class FakeDBSprint3:
    def __init__(self):
        self.users: list[dict] = []
        self.customers: list[dict] = [
            {'id': 1, 'code': 'CLI-0000', 'name': 'Consumidor Final', 'is_system_default': True, 'deleted_at': None},
            {'id': 2, 'code': 'CLI-0001', 'name': 'Cliente Comum LTDA', 'is_system_default': False, 'deleted_at': None},
        ]
        self.catalog_items: list[dict] = [
            {'id': 10, 'code': 'PRD-001', 'name': 'Produto Teste', 'deleted_at': None},
        ]
        self.audit_logs: list[dict] = []
        self.queries: list[tuple[str, tuple]] = []
        self._next_user = 1
        self._next_audit = 1

    def _sql(self, q) -> str:
        from psycopg import sql as psql
        if isinstance(q, psql.Composed):
            return ''.join(
                p._obj if isinstance(p, psql.SQL) else ('.'.join(p._obj) if isinstance(p, psql.Identifier) else str(p))
                for p in q
            )
        return q._obj if isinstance(q, psql.SQL) else str(q)

    def add_user(self, *, name, cpf, email, role, ativo=True, onboarding=True):
        seg = security.novo_segredo_totp()
        rec = {
            'id': self._next_user,
            'name': name,
            'cpf': cpf,
            'email': email,
            'role': role,
            'password_hash': security.hash_senha('SenhaForte@2026'),
            'totp_secret': security.cifrar(seg) if onboarding else '',
            'totp_enabled': onboarding,
            'recovery_codes_hashes': [],
            'invite_token': None,
            'invite_expires_at': None,
            'onboarding_completed': onboarding,
            'failed_login_attempts': 0,
            'locked_until': None,
            'is_active': ativo,
            'created_at': datetime.now(timezone.utc),
        }
        self._next_user += 1
        self.users.append(rec)
        return rec, seg

    def um(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if 'FROM users WHERE id = %s AND role = \'SUPER_ADMIN\'' in s:
            return next(
                (dict(u) for u in self.users if u['id'] == params[0] and u['role'] == 'SUPER_ADMIN' and u['is_active']),
                None,
            )
        if 'FROM users WHERE id = %s' in s:
            return next((dict(u) for u in self.users if u['id'] == params[0]), None)
        if 'FROM users WHERE lower(email) = lower(%s)' in s:
            alvo = (params[0] or '').lower()
            return next((dict(u) for u in self.users if u['email'].lower() == alvo), None)
        if "SELECT count(*) AS n FROM users WHERE is_active = TRUE AND role <> 'DEVELOPER'" in s:
            return {'n': sum(1 for u in self.users if u['is_active'] and u['role'] != 'DEVELOPER')}
        if "SELECT count(*) AS n FROM users WHERE role = 'SUPER_ADMIN' AND is_active = TRUE" in s:
            return {'n': sum(1 for u in self.users if u['is_active'] and u['role'] == 'SUPER_ADMIN')}
        if 'FROM customers WHERE id = %s' in s:
            return next((dict(c) for c in self.customers if c['id'] == params[0]), None)
        if 'FROM catalog_items WHERE id = %s' in s:
            return next((dict(i) for i in self.catalog_items if i['id'] == params[0]), None)
        return None

    def todos(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if "WHERE role = 'SUPER_ADMIN' AND is_active = TRUE AND totp_enabled = TRUE AND onboarding_completed = TRUE" in s:
            return [
                {'id': u['id'], 'name': u['name'], 'email': u['email']}
                for u in self.users
                if u['role'] == 'SUPER_ADMIN' and u['is_active'] and u['totp_enabled'] and u['onboarding_completed']
            ]
        if 'FROM users ORDER BY id' in s:
            return [dict(u) for u in self.users]
        if 'FROM audit_logs' in s:
            return list(reversed(self.audit_logs))
        return []

    def exe(self, banco, q, params=()):
        s = self._sql(q)
        self.queries.append((s, tuple(params) if params else ()))
        if s.startswith('INSERT INTO users'):
            uid = self._next_user
            self._next_user += 1
            rec = {
                'id': uid,
                'name': params[0],
                'cpf': params[1],
                'email': params[2],
                'role': params[3],
                'password_hash': params[4],
                'totp_secret': params[5],
                'totp_enabled': False,
                'recovery_codes_hashes': [],
                'invite_token': params[7],
                'invite_expires_at': params[8],
                'onboarding_completed': False,
                'failed_login_attempts': 0,
                'locked_until': None,
                'is_active': True,
                'created_at': datetime.now(timezone.utc),
            }
            self.users.append(rec)
            return dict(rec)
        if 'UPDATE users SET role = %s WHERE id = %s' in s:
            for u in self.users:
                if u['id'] == params[1]:
                    u['role'] = params[0]
            return None
        if 'UPDATE users SET is_active = %s WHERE id = %s' in s:
            for u in self.users:
                if u['id'] == params[1]:
                    u['is_active'] = params[0]
            return None
        if 'UPDATE customers SET deleted_at = NOW()' in s:
            for c in self.customers:
                if c['id'] == params[0] and c['deleted_at'] is None:
                    c['deleted_at'] = datetime.now(timezone.utc)
                    return {'id': c['id']}
            return None
        if 'UPDATE catalog_items SET deleted_at = NOW()' in s:
            for i in self.catalog_items:
                if i['id'] == params[0] and i['deleted_at'] is None:
                    i['deleted_at'] = datetime.now(timezone.utc)
                    return {'id': i['id']}
            return None
        if s.startswith('INSERT INTO audit_logs'):
            aid = self._next_audit
            self._next_audit += 1
            det = params[6].obj if hasattr(params[6], 'obj') else params[6]
            rec = {
                'id': aid,
                'action': params[0],
                'target_table': params[1],
                'target_id': params[2],
                'requested_by_user_id': params[3],
                'approved_by_super_admin_id': params[4],
                'ip_address': params[5],
                'details': det,
                'created_at': datetime.now(timezone.utc),
            }
            self.audit_logs.append(rec)
            return {'id': aid}
        return None


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


def _logar(client: TestClient, email: str, seg_totp: str):
    c1 = _csrf(client.get('/auth/login').text)
    r1 = client.post('/auth/login', data={'csrf': c1, 'email': email, 'senha': 'SenhaForte@2026'}, follow_redirects=False)
    assert r1.status_code == 303
    c2 = _csrf(client.get('/auth/2fa').text)
    r2 = client.post('/auth/2fa', data={'csrf': c2, 'codigo': security.totp(seg_totp)}, follow_redirects=False)
    assert r2.status_code == 303


@pytest.fixture
def env3(monkeypatch):
    fake = FakeDBSprint3()
    emails = []
    sa, sa_seg = fake.add_user(name='Carlos Gerente', cpf='111.111.111-11', email='gerente@emp.com', role='SUPER_ADMIN')
    op, op_seg = fake.add_user(name='Bruna Caixa', cpf='222.222.222-22', email='caixa@emp.com', role='OPERATOR')
    sa_inativo, sa_in_seg = fake.add_user(
        name='Ex Gerente', cpf='333.333.333-33', email='ex@emp.com', role='SUPER_ADMIN', ativo=False
    )
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(EM, '_ENVIADOR_CUSTOM', lambda to, subj, txt, html=None: emails.append((to, subj, txt)))
    monkeypatch.setattr(config, 'MAX_USERS', 2)
    return fake, emails, (sa, sa_seg), (op, op_seg), (sa_inativo, sa_in_seg)


def test_exclusao_2fa_operator_exige_super_admin_e_protege_consumidor_final(env3):
    fake, _, (sa, sa_seg), (op, op_seg), (sa_inativo, sa_in_seg) = env3
    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    _logar(client, op['email'], op_seg)

    # 1. API lista apenas SUPER_ADMIN ativo com 2FA
    r_sa = client.get('/exclusao/super-admins')
    assert r_sa.status_code == 200
    lista = r_sa.json()['super_admins']
    assert len(lista) == 1
    assert lista[0]['id'] == sa['id']

    csrf_tok = _csrf(client.get('/').text)

    # 2. OPERATOR sem código 2FA -> 403 Forbidden (registro intacto)
    r_sem = client.post('/exclusao/customers/2', data={'csrf': csrf_tok})
    assert r_sem.status_code == 403
    assert fake.customers[1]['deleted_at'] is None

    # 3. OPERATOR com código TOTP errado -> 403 Forbidden
    r_err = client.post(
        '/exclusao/customers/2',
        data={'csrf': csrf_tok, 'super_admin_id': str(sa['id']), 'codigo_totp': '000000'},
    )
    assert r_err.status_code == 403
    assert fake.customers[1]['deleted_at'] is None

    # 4. OPERATOR tentando usar SUPER_ADMIN inativo -> 403 Forbidden
    r_in = client.post(
        '/exclusao/customers/2',
        data={'csrf': csrf_tok, 'super_admin_id': str(sa_inativo['id']), 'codigo_totp': security.totp(sa_in_seg)},
    )
    assert r_in.status_code == 403

    # 5. OPERATOR tentando excluir "Consumidor Final" MESMO com TOTP válido do SUPER_ADMIN -> 403 Forbidden!
    r_cf = client.post(
        '/exclusao/customers/1',
        data={'csrf': csrf_tok, 'super_admin_id': str(sa['id']), 'codigo_totp': security.totp(sa_seg)},
    )
    assert r_cf.status_code == 403
    assert fake.customers[0]['deleted_at'] is None

    # 6. OPERATOR selecionando SUPER_ADMIN ativo + TOTP válido -> Soft Delete + log imutável em audit_logs!
    r_ok = client.post(
        '/exclusao/customers/2',
        data={
            'csrf': csrf_tok,
            'super_admin_id': str(sa['id']),
            'codigo_totp': security.totp(sa_seg),
            'motivo': 'Cadastro duplicado',
        },
    )
    assert r_ok.status_code == 200
    assert fake.customers[1]['deleted_at'] is not None
    assert len(fake.audit_logs) == 1
    log = fake.audit_logs[0]
    assert log['action'] == 'SOFT_DELETE'
    assert log['target_table'] == 'customers'
    assert log['target_id'] == 2
    assert log['requested_by_user_id'] == op['id']
    assert log['approved_by_super_admin_id'] == sa['id']


def test_admin_gestao_usuarios_trava_max_users_e_protecoes(env3):
    fake, _, (sa, sa_seg), (op, _), (sa_inativo, _) = env3
    client = TestClient(app, base_url='http://admin.cliente.localhost')
    _logar(client, sa['email'], sa_seg)

    # Acessa /usuarios e /auditoria
    r_u = client.get('/usuarios')
    assert r_u.status_code == 200
    csrf_u = _csrf(r_u.text)

    # Não pode reativar ex-gerente pois 2/2 vagas já estão ocupadas
    r_reat = client.post(f"/usuarios/{sa_inativo['id']}/status", data={'csrf': csrf_u}, follow_redirects=False)
    assert r_reat.status_code == 303
    assert sa_inativo['is_active'] is False

    # Não pode rebaixar o único SUPER_ADMIN ativo
    r_reb = client.post(f"/usuarios/{sa['id']}/cargo", data={'csrf': csrf_u, 'role': 'OPERATOR'}, follow_redirects=False)
    assert r_reb.status_code == 303
    assert sa['role'] == 'SUPER_ADMIN'

    # SUPER_ADMIN não pode escalar alguém para DEVELOPER
    r_dev = client.post(f"/usuarios/{op['id']}/cargo", data={'csrf': csrf_u, 'role': 'DEVELOPER'}, follow_redirects=False)
    assert r_dev.status_code == 303
    assert op['role'] == 'OPERATOR'

    # Desativa operador -> libera vaga -> agora pode reativar sa_inativo
    client.post(f"/usuarios/{op['id']}/status", data={'csrf': csrf_u}, follow_redirects=False)
    assert op['is_active'] is False
    client.post(f"/usuarios/{sa_inativo['id']}/status", data={'csrf': csrf_u}, follow_redirects=False)
    assert sa_inativo['is_active'] is True

    # SUPER_ADMIN também não pode excluir "Consumidor Final" diretamente -> 403
    r_cf = client.post('/exclusao/customers/1', data={'csrf': csrf_u})
    assert r_cf.status_code == 403


def test_sqli_exclusao_e_filtros_auditoria(env3):
    fake, _, (sa, sa_seg), _, _ = env3
    client = TestClient(app, base_url='http://admin.cliente.localhost')
    _logar(client, sa['email'], sa_seg)
    csrf_u = _csrf(client.get('/usuarios').text)

    # 1. Tentativa de SQLi via nome da tabela no endpoint de exclusão -> 400 (whitelist)
    r_sqli_tab = client.post("/exclusao/customers; DROP TABLE users;--/2", data={'csrf': csrf_u})
    assert r_sqli_tab.status_code == 400

    # 2. Tentativa de SQLi nos filtros da página /auditoria -> parametrizado, nunca interpolado
    payload = "SOFT_DELETE' OR '1'='1' --"
    r_aud = client.get('/auditoria', params={'acao': payload, 'tabela': "users'; DROP TABLE audit_logs;--"})
    assert r_aud.status_code == 200
    for sql_text, _ in fake.queries:
        assert "OR '1'='1'" not in sql_text
        assert "DROP TABLE" not in sql_text
