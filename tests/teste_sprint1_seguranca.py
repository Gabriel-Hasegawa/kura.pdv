"""Testes automatizados da Sprint 1:
  - Inserção de usuários, convites com token hash e trava max_users (excluindo DEVELOPER)
  - Bloqueios de onboarding obrigatório (senha forte + 2FA TOTP + códigos de recuperação únicos)
  - Bloqueios de RBAC (OPERATOR fora de admin.*), checkModuleAccess (403) e CSRF (400)
  - Auditoria estática e testes dinâmicos contra SQL Injection (SQLi)
"""
from __future__ import annotations

import ast
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

os.environ['COOKIE_SEGURO'] = '0'

import pytest
from fastapi.testclient import TestClient

from app import acesso as AC, config, convites as CV, db, email_saida as EM, provision, security
from app.main import app


# =============================================================================
# FakeDB em memória que registra TODAS as queries executadas para inspecionar
# parametrização (%s / psycopg.sql.Composed) e simular tabelas users/login_tentativas/audit_logs
# =============================================================================
class FakeDB:
    def __init__(self):
        self.users: list[dict] = []
        self.login_tentativas: list[dict] = []
        self.audit_logs: list[dict] = []
        self.queries_executadas: list[tuple[str, tuple]] = []
        self._next_user_id = 1
        self._next_audit_id = 1

    def _sql_str(self, q) -> str:
        from psycopg import sql as psql
        if isinstance(q, psql.Composed):
            out = []
            for part in q:
                if isinstance(part, psql.SQL):
                    out.append(part._obj)
                elif isinstance(part, psql.Identifier):
                    out.append('.'.join(part._obj))
                else:
                    out.append(str(part))
            return ''.join(out)
        if isinstance(q, psql.SQL):
            return q._obj
        return str(q)

    def _record(self, q, params):
        s = self._sql_str(q)
        self.queries_executadas.append((s, tuple(params) if params else ()))
        return s

    def um(self, banco, q, params=()):
        s = self._record(q, params)
        if 'FROM users WHERE id = %s' in s:
            return next((dict(u) for u in self.users if u['id'] == params[0]), None)
        if 'FROM users WHERE lower(email) = lower(%s)' in s:
            alvo = (params[0] or '').lower()
            return next((dict(u) for u in self.users if u['email'].lower() == alvo), None)
        if 'FROM users WHERE invite_token = %s' in s:
            return next((dict(u) for u in self.users if u['invite_token'] == params[0] and u['is_active']), None)
        if "SELECT count(*) AS n FROM users WHERE is_active = TRUE AND role <> 'DEVELOPER'" in s:
            n = sum(1 for u in self.users if u['is_active'] and u['role'] != 'DEVELOPER')
            return {'n': n}
        if 'FROM login_tentativas' in s:
            chave = params[0]
            n = sum(1 for t in self.login_tentativas if t['chave'] == chave and not t['ok'])
            return {'n': n}
        if "FROM users WHERE id = %s AND role = 'SUPER_ADMIN'" in s:
            return next(
                (dict(u) for u in self.users if u['id'] == params[0] and u['role'] == 'SUPER_ADMIN' and u['is_active']),
                None,
            )
        return None

    def todos(self, banco, q, params=()):
        s = self._record(q, params)
        if 'FROM users ORDER BY id' in s:
            return [dict(u) for u in sorted(self.users, key=lambda x: x['id'])]
        return []

    def exe(self, banco, q, params=()):
        s = self._record(q, params)
        if s.startswith('INSERT INTO users'):
            uid = self._next_user_id
            self._next_user_id += 1
            rec = {
                'id': uid,
                'name': params[0],
                'cpf': params[1],
                'email': params[2],
                'role': params[3],
                'password_hash': params[4],
                'totp_secret': params[5],
                'totp_enabled': False,
                'recovery_codes_hashes': json.loads(params[6]) if isinstance(params[6], str) else params[6],
                'invite_token': params[7],
                'invite_expires_at': params[8],
                'onboarding_completed': False,
                'failed_login_attempts': 0,
                'locked_until': None,
                'last_login_at': None,
                'is_active': True,
                'created_at': datetime.now(timezone.utc),
            }
            self.users.append(rec)
            return dict(rec)

        if 'UPDATE users SET password_hash = %s, invite_token = NULL' in s:
            for u in self.users:
                if u['id'] == params[2]:
                    u['password_hash'] = params[0]
                    u['invite_token'] = None
                    u['invite_expires_at'] = None
                    u['totp_enabled'] = False
                    u['totp_secret'] = params[1]
                    u['onboarding_completed'] = False
                    u['failed_login_attempts'] = 0
                    u['locked_until'] = None
            return None

        if 'UPDATE users SET totp_secret = %s, totp_enabled = TRUE' in s:
            hashes = params[1].obj if hasattr(params[1], 'obj') else params[1]
            for u in self.users:
                if u['id'] == params[2]:
                    u['totp_secret'] = params[0]
                    u['totp_enabled'] = True
                    u['recovery_codes_hashes'] = list(hashes)
                    u['onboarding_completed'] = True
            return None

        if 'recovery_codes_hashes' in s and 'UPDATE' in s:
            hashes = params[0].obj if hasattr(params[0], 'obj') else params[0]
            for u in self.users:
                if u['id'] == params[1]:
                    u['recovery_codes_hashes'] = list(hashes)
            return None

        if 'failed_login_attempts' in s and '+ 1' in s:
            for u in self.users:
                if u['id'] == params[0]:
                    u['failed_login_attempts'] += 1
                    return {'falhas': u['failed_login_attempts']}
            return None

        if 'locked_until' in s and '= 0' in s and 'NULL' in s:
            for u in self.users:
                if u['id'] == params[0]:
                    u['failed_login_attempts'] = 0
                    u['locked_until'] = None
            return None

        if 'locked_until' in s and '= 0' in s and 'NULL' not in s:
            for u in self.users:
                if u['id'] == params[1]:
                    u['failed_login_attempts'] = 0
                    u['locked_until'] = params[0]
            return None

        if 'UPDATE users SET last_login_at' in s:
            for u in self.users:
                if u['id'] == params[0]:
                    u['last_login_at'] = datetime.now(timezone.utc)
            return None

        if s.startswith('INSERT INTO login_tentativas'):
            self.login_tentativas.append({'chave': params[0], 'ok': params[1]})
            return None

        if s.startswith('INSERT INTO audit_logs'):
            aid = self._next_audit_id
            self._next_audit_id += 1
            self.audit_logs.append({'id': aid, 'action': params[0], 'target_table': params[1], 'target_id': params[2]})
            return {'id': aid}

        return None


@pytest.fixture
def ambiente(monkeypatch):
    fake = FakeDB()
    emails_enviados = []

    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(EM, '_ENVIADOR_CUSTOM', lambda to, subj, txt, html=None: emails_enviados.append((to, subj, txt)))
    monkeypatch.setattr(config, 'COOKIE_SEGURO', False)
    monkeypatch.setattr(config, 'MAX_USERS', 2)
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda', 'proposta_comercial'}))
    return fake, emails_enviados


def _extrair_csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m, 'Token CSRF não encontrado no HTML'
    return m.group(1)


# =============================================================================
# 1. TESTES DE INSERÇÃO, CONVITES E TRAVA MAX_USERS
# =============================================================================

def test_insercao_convite_hash_e_limite_max_users(ambiente):
    fake, emails = ambiente

    # 1º usuário: SUPER_ADMIN (ocupa vaga 1 de 2)
    u1, tok1, ok1, _ = CV.criar_usuario_com_convite(
        'kura_instancia',
        name='Maria Gestora',
        cpf='12345678901',
        email='maria@empresa.com',
        role='SUPER_ADMIN',
        dominio_acesso='admin.cliente.localhost',
        empresa_nome='Empresa Teste',
        max_users=2,
    )
    assert ok1 is True
    assert len(emails) == 1
    assert tok1 in emails[0][2]  # token em claro vai apenas no e-mail
    assert fake.users[0]['invite_token'] != tok1  # no banco fica apenas o HASH
    assert fake.users[0]['onboarding_completed'] is False
    assert fake.users[0]['totp_enabled'] is False

    # 2º usuário: OPERATOR (ocupa vaga 2 de 2)
    u2, _, _, _ = CV.criar_usuario_com_convite(
        'kura_instancia',
        name='João Operador',
        cpf='98765432100',
        email='joao@empresa.com',
        role='OPERATOR',
        dominio_acesso='pdv.cliente.localhost',
        empresa_nome='Empresa Teste',
        max_users=2,
    )
    assert u2['role'] == 'OPERATOR'

    # 3º usuário normal deve ser BLOQUEADO pela trava max_users (2/2)
    with pytest.raises(PermissionError, match='Limite contratado atingido'):
        CV.criar_usuario_com_convite(
            'kura_instancia',
            name='Terceiro Bloqueado',
            cpf='11122233344',
            email='terceiro@empresa.com',
            role='OPERATOR',
            dominio_acesso='pdv.cliente.localhost',
            empresa_nome='Empresa Teste',
            max_users=2,
        )

    # DEVELOPER NÃO entra na contagem de max_users e pode ser criado livremente
    dev, _, _, _ = CV.criar_usuario_com_convite(
        'kura_instancia',
        name='Dev Suporte',
        cpf='55566677788',
        email='dev@kura.dev',
        role='DEVELOPER',
        dominio_acesso='admin.cliente.localhost',
        empresa_nome='Empresa Teste',
        max_users=2,
    )
    assert dev['role'] == 'DEVELOPER'
    assert CV.contar_usuarios_ativos('kura_instancia') == 2  # continua 2 (DEVELOPER excluído)


# =============================================================================
# 2. TESTES DE ONBOARDING OBRIGATÓRIO (SENHA + 2FA + CÓDIGOS DE RECUPERAÇÃO)
# =============================================================================

def test_fluxo_completo_onboarding_bloqueios_e_recuperacao_uso_unico(ambiente):
    fake, _ = ambiente
    _, tok, _, _ = CV.criar_usuario_com_convite(
        'kura_instancia',
        name='Ana Operadora',
        cpf='22233344455',
        email='ana@empresa.com',
        role='OPERATOR',
        dominio_acesso='pdv.cliente.localhost',
        empresa_nome='Empresa Teste',
        max_users=5,
    )

    client = TestClient(app, base_url='http://pdv.cliente.localhost')

    # Sem login -> bloqueado e redirecionado para /auth/login
    r = client.get('/', follow_redirects=False)
    assert r.status_code == 303
    assert r.headers['location'] == '/auth/login'

    # Abrir link de convite
    r = client.get(f'/auth/primeiro-acesso?t={tok}')
    assert r.status_code == 200
    csrf_tok = _extrair_csrf(r.text)

    # Tentativa de senha fraca -> bloqueada (400)
    r = client.post(
        '/auth/primeiro-acesso',
        data={'csrf': csrf_tok, 'token': tok, 'senha': '123', 'confirma': '123'},
        follow_redirects=False,
    )
    assert r.status_code == 400
    assert '8 caracteres' in r.text

    # Senha forte -> aceita, invalida token de convite e redireciona para /auth/onboarding-2fa
    r = client.post(
        '/auth/primeiro-acesso',
        data={'csrf': csrf_tok, 'token': tok, 'senha': 'SenhaForte@2026', 'confirma': 'SenhaForte@2026'},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers['location'] == '/auth/onboarding-2fa'

    # Reusar o mesmo link de convite -> bloqueado (400)
    r_reuse = client.get(f'/auth/primeiro-acesso?t={tok}')
    assert r_reuse.status_code == 400

    # Mesmo após definir senha, onboarding_completed ainda é FALSE -> bloqueado em pdv.*!
    assert fake.users[0]['onboarding_completed'] is False
    r_block = client.get('/', follow_redirects=False)
    assert r_block.status_code == 303
    assert r_block.headers['location'] == '/auth/login'

    # Tela de onboarding 2FA gera QR Code e segredo manual
    r_2fa = client.get('/auth/onboarding-2fa')
    assert r_2fa.status_code == 200
    assert '<svg' in r_2fa.text
    m_seg = re.search(r'font-weight:700">([A-Z2-7 ]+)</p>', r_2fa.text)
    assert m_seg
    segredo_claro = m_seg.group(1).replace(' ', '')
    csrf_2fa = _extrair_csrf(r_2fa.text)

    # Código 2FA errado -> bloqueado (400)
    r_err = client.post('/auth/onboarding-2fa', data={'csrf': csrf_2fa, 'codigo': '000000'}, follow_redirects=False)
    assert r_err.status_code == 400

    # Código TOTP válido -> ativa 2FA, cifra segredo, gera 10 códigos de recuperação e libera onboarding
    codigo_valido = security.totp(segredo_claro)
    r_ok = client.post('/auth/onboarding-2fa', data={'csrf': csrf_2fa, 'codigo': codigo_valido}, follow_redirects=False)
    assert r_ok.status_code == 303
    assert r_ok.headers['location'] == '/auth/codigos-recuperacao'

    assert fake.users[0]['onboarding_completed'] is True
    assert fake.users[0]['totp_enabled'] is True
    assert fake.users[0]['totp_secret'] != segredo_claro  # cifrado com Fernet
    assert len(fake.users[0]['recovery_codes_hashes']) == 10

    # Exibição única dos códigos de recuperação
    r_cods = client.get('/auth/codigos-recuperacao')
    assert r_cods.status_code == 200
    codigos_exibidos = re.findall(r'<code>([A-F0-9]{4}-[A-F0-9]{4}-[A-F0-9]{4})</code>', r_cods.text)
    assert len(codigos_exibidos) == 10
    # Nenhum código em claro salvo no banco
    assert codigos_exibidos[0] not in fake.users[0]['recovery_codes_hashes']

    # Agora pode acessar pdv.* normalmente
    assert client.get('/').status_code == 200

    # Sair e logar usando código de recuperação (uso único)
    client.get('/auth/sair')
    r_login = client.get('/auth/login')
    csrf_l = _extrair_csrf(r_login.text)
    r_p1 = client.post(
        '/auth/login',
        data={'csrf': csrf_l, 'email': 'ana@empresa.com', 'senha': 'SenhaForte@2026'},
        follow_redirects=False,
    )
    assert r_p1.status_code == 303
    assert r_p1.headers['location'] == '/auth/2fa'

    r_p2_get = client.get('/auth/2fa')
    csrf_p2 = _extrair_csrf(r_p2_get.text)
    r_p2 = client.post(
        '/auth/2fa',
        data={'csrf': csrf_p2, 'codigo': '', 'recuperacao': codigos_exibidos[0]},
        follow_redirects=False,
    )
    assert r_p2.status_code == 303
    assert len(fake.users[0]['recovery_codes_hashes']) == 9  # consumiu 1 código

    # Tentar reusar o MESMO código de recuperação -> BLOQUEADO (401)
    client.get('/auth/sair')
    csrf_l2 = _extrair_csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': csrf_l2, 'email': 'ana@empresa.com', 'senha': 'SenhaForte@2026'}, follow_redirects=False)
    csrf_p3 = _extrair_csrf(client.get('/auth/2fa').text)
    r_reuse_rec = client.post(
        '/auth/2fa',
        data={'csrf': csrf_p3, 'codigo': '', 'recuperacao': codigos_exibidos[0]},
        follow_redirects=False,
    )
    assert r_reuse_rec.status_code == 401


# =============================================================================
# 3. TESTES DE BLOQUEIOS: RBAC (OPERATOR em admin.*), checkModuleAccess e CSRF
# =============================================================================

def _criar_e_logar(fake, client, email, role, cpf):
    seg = security.novo_segredo_totp()
    _, hashes = security.codigos_recuperacao(10)
    fake.users.append({
        'id': fake._next_user_id,
        'name': f'User {role}',
        'cpf': cpf,
        'email': email,
        'role': role,
        'password_hash': security.hash_senha('SenhaForte@2026'),
        'totp_secret': security.cifrar(seg),
        'totp_enabled': True,
        'recovery_codes_hashes': hashes,
        'invite_token': None,
        'invite_expires_at': None,
        'onboarding_completed': True,
        'failed_login_attempts': 0,
        'locked_until': None,
        'last_login_at': None,
        'is_active': True,
        'created_at': datetime.now(timezone.utc),
    })
    fake._next_user_id += 1
    csrf1 = _extrair_csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': csrf1, 'email': email, 'senha': 'SenhaForte@2026'}, follow_redirects=False)
    csrf2 = _extrair_csrf(client.get('/auth/2fa').text)
    client.post('/auth/2fa', data={'csrf': csrf2, 'codigo': security.totp(seg)}, follow_redirects=False)


def test_rbac_operator_bloqueado_no_admin_e_check_module_access(ambiente):
    fake, _ = ambiente

    # OPERATOR tentando acessar admin.cliente.localhost -> 403 Forbidden
    client_admin = TestClient(app, base_url='http://admin.cliente.localhost')
    _criar_e_logar(fake, client_admin, 'op@empresa.com', 'OPERATOR', '111.111.111-11')
    assert client_admin.get('/').status_code == 403
    assert client_admin.get('/usuarios').status_code == 403

    # OPERATOR no pdv.cliente.localhost -> 200 no ativo, 403 nos módulos inativos (frente_caixa, nf)
    client_pdv = TestClient(app, base_url='http://pdv.cliente.localhost')
    csrf1 = _extrair_csrf(client_pdv.get('/auth/login').text)
    client_pdv.post('/auth/login', data={'csrf': csrf1, 'email': 'op@empresa.com', 'senha': 'SenhaForte@2026'}, follow_redirects=False)
    seg_op = security.decifrar(fake.users[0]['totp_secret'])
    csrf2 = _extrair_csrf(client_pdv.get('/auth/2fa').text)
    client_pdv.post('/auth/2fa', data={'csrf': csrf2, 'codigo': security.totp(seg_op)}, follow_redirects=False)

    assert client_pdv.get('/').status_code == 200
    assert client_pdv.get('/propostas').status_code == 200  # módulo ativo na fixture
    assert client_pdv.get('/frente-caixa').status_code == 403  # módulo inativo -> 403!
    assert client_pdv.get('/nf').status_code == 403  # módulo NF travado -> 403!

    # POST sem CSRF -> 400 Bad Request
    r_csrf = client_pdv.post('/auth/login', data={'email': 'op@empresa.com', 'senha': 'x'})
    assert r_csrf.status_code == 400

    # DEVELOPER ignora travas de módulo -> 200 inclusive em /frente-caixa e /admin
    client_dev = TestClient(app, base_url='http://pdv.cliente.localhost')
    _criar_e_logar(fake, client_dev, 'dev@kura.dev', 'DEVELOPER', '999.999.999-99')
    assert client_dev.get('/frente-caixa').status_code == 200


# =============================================================================
# 4. AUDITORIA E TESTES CONTRA SQL INJECTION (ESTÁTICO + DINÂMICO)
# =============================================================================

def test_auditoria_estatica_sqli_em_todo_codigo_app():
    """Varre a AST de todos os arquivos em app/*.py garantindo que nenhuma consulta SQL
    usa f-string ou concatenação com +."""
    app_dir = Path(__file__).resolve().parent.parent / 'app'
    violacoes = []
    for arq in sorted(app_dir.glob('*.py')):
        tree = ast.parse(arq.read_text(encoding='utf-8'), filename=str(arq))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in ('um', 'todos', 'exe', 'execute') and len(node.args) >= 2:
                    arg_sql = node.args[1] if node.func.attr in ('um', 'todos', 'exe') else node.args[0]
                    if isinstance(arg_sql, ast.JoinedStr):
                        violacoes.append(f'{arq.name}:{node.lineno} usa f-string em SQL')
                    elif isinstance(arg_sql, ast.BinOp) and isinstance(arg_sql.op, ast.Add):
                        violacoes.append(f'{arq.name}:{node.lineno} usa concatenação (+) em SQL')
    assert not violacoes, f'Possíveis vulnerabilidades de SQL Injection encontradas: {violacoes}'


def test_sqli_dinamico_payloads_maliciosos(ambiente):
    fake, _ = ambiente
    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    csrf_l = _extrair_csrf(client.get('/auth/login').text)

    # 1. Payload clássico de bypass no login
    payload_email = "admin@empresa.com' OR '1'='1' --"
    r = client.post('/auth/login', data={'csrf': csrf_l, 'email': payload_email, 'senha': "' OR '1'='1"}, follow_redirects=False)
    assert r.status_code == 401
    # Verifica que o payload foi enviado exclusivamente como parâmetro vinculado, nunca interpolado na query
    for sql_text, params in fake.queries_executadas:
        assert "OR '1'='1'" not in sql_text

    # 2. Payload de SQLi no nome de banco no provision.py
    with pytest.raises(ValueError, match='Nome de banco inválido'):
        provision.validar_nome_banco('kura_inst"; DROP DATABASE postgres; --')

    # 3. Payload de SQLi no token de convite
    r_tok = client.get("/auth/primeiro-acesso?t=' OR 1=1 --")
    assert r_tok.status_code == 400

    # 4. Verifica proteção do "Consumidor Final" na migration 003
    mig3 = (Path(__file__).resolve().parent.parent / 'app' / 'migrations' / '003_seed_consumidor_final.sql').read_text(encoding='utf-8')
    assert "Consumidor Final" in mig3
    assert "BEFORE UPDATE OR DELETE ON customers" in mig3
    assert "OLD.is_system_default" in mig3
