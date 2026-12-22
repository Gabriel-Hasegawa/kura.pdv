"""Testes automatizados da Sprint 2:
  - Painel central `kura`: criação de instância, checklist de módulos, tema dinâmico e convite do 1º SUPER_ADMIN
  - Assinatura HMAC de licença (proteção contra adulteração de max_users e módulos)
  - Sistema de módulos ("cadeado" na Navbar, texto exato de bloqueio, página de transparência, 403 no backend)
  - Tema dinâmico: contraste WCAG automático, seletor de fontes com preview na própria fonte, Navbar top/left/right
  - Botão de Suporte (E-mail contextualizado + link WhatsApp wa.me)
  - Gerador de vhost Nginx (pdv.* e admin.* apenas, sem site institucional) + proteção contra injeção em domínio
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone

os.environ['COOKIE_SEGURO'] = '0'

import pytest
from fastapi.testclient import TestClient

from app import ativacao as AT, config, db, email_saida as EM, licenca as LIC, security, tema as T
from app.main import app


class FakeDBSprint2:
    def __init__(self):
        self.gestores = [{
            'id': 1,
            'nome': 'Gabriel Arquiteto',
            'email': 'gestor@kura.dev',
            'senha_hash': security.hash_senha('GestorForte@2026'),
            'totp_segredo': '',
            'totp_ativo': False,
            'recuperacao': [],
            'falhas': 0,
            'bloqueado_ate': None,
            'ativo': True,
        }]
        self.instancias: list[dict] = []
        self.instancia_modulos: list[dict] = []
        self.users: list[dict] = []
        self.logs: list[dict] = []
        self._next_inst = 1
        self._next_user = 1

    def _sql(self, q) -> str:
        from psycopg import sql as psql
        if isinstance(q, psql.Composed):
            return ''.join(
                p._obj if isinstance(p, psql.SQL) else ('.'.join(p._obj) if isinstance(p, psql.Identifier) else str(p))
                for p in q
            )
        return q._obj if isinstance(q, psql.SQL) else str(q)

    def um(self, banco, q, params=()):
        s = self._sql(q)
        if 'FROM gestores WHERE lower(email)' in s:
            return next((dict(g) for g in self.gestores if g['email'].lower() == (params[0] or '').lower()), None)
        if 'FROM gestores WHERE id = %s' in s:
            return next((dict(g) for g in self.gestores if g['id'] == params[0]), None)
        if 'FROM users WHERE id = %s' in s:
            return next((dict(u) for u in self.users if u['id'] == params[0]), None)
        if 'FROM users WHERE lower(email)' in s:
            return next((dict(u) for u in self.users if u['email'].lower() == (params[0] or '').lower()), None)
        if "SELECT count(*) AS n FROM users WHERE is_active = TRUE AND role <> 'DEVELOPER'" in s:
            return {'n': sum(1 for u in self.users if u['is_active'] and u['role'] != 'DEVELOPER')}
        return None

    def todos(self, banco, q, params=()):
        s = self._sql(q)
        if 'FROM instancias ORDER BY id DESC' in s:
            return list(reversed(self.instancias))
        return []

    def exe(self, banco, q, params=()):
        s = self._sql(q)
        if s.startswith('INSERT INTO instancias'):
            rec = {
                'id': self._next_inst,
                'slug': params[0],
                'nome': params[1],
                'dominio_base': params[2],
                'dominio_pdv': params[3],
                'dominio_admin': params[4],
                'banco': params[5],
                'max_users': params[6],
                'logo_url': params[7],
                'cor_primaria': params[8],
                'cor_secundaria': params[9],
                'fonte': params[10],
                'navbar_posicao': params[11],
                'ativo': True,
                'criado_em': datetime.now(timezone.utc),
            }
            self._next_inst += 1
            self.instancias.append(rec)
            return dict(rec)
        if s.startswith('INSERT INTO instancia_modulos'):
            self.instancia_modulos.append({'instancia_id': params[0], 'chave': params[1], 'contratado': params[2]})
            return None
        if s.startswith('INSERT INTO users'):
            rec = {
                'id': self._next_user,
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
                'is_active': True,
            }
            self._next_user += 1
            self.users.append(rec)
            return dict(rec)
        if s.startswith('INSERT INTO log_console'):
            self.logs.append({'quem': params[0], 'acao': params[1]})
            return None
        return None


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert m
    return m.group(1)


def test_console_kura_criacao_instancia_checklist_tema_e_convite(monkeypatch):
    fake = FakeDBSprint2()
    emails = []
    bancos_provisionados = []
    from app import provision
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(provision, 'preparar_instancia', lambda b: bancos_provisionados.append(b))
    monkeypatch.setattr(EM, '_ENVIADOR_CUSTOM', lambda to, subj, txt, html=None: emails.append((to, subj, txt)))

    client = TestClient(app, base_url='http://kura.localhost')
    # Sem login redireciona para /login
    assert client.get('/', follow_redirects=False).status_code == 303

    # Login do gestor
    r_lg = client.get('/login')
    r_post = client.post(
        '/login',
        data={'csrf': _csrf(r_lg.text), 'email': 'gestor@kura.dev', 'senha': 'GestorForte@2026'},
        follow_redirects=False,
    )
    assert r_post.status_code == 303

    # Tela de nova instância exibe seletor de fontes renderizado com cada própria fonte
    r_nova = client.get('/instancias/nova')
    assert r_nova.status_code == 200
    assert "font-family:'Inter'" in r_nova.text
    assert "font-family:'Poppins'" in r_nova.text
    assert "font-family:Arial" in r_nova.text

    # Cria instância estilo prestador de serviço (sem produtos_estoque nem frente_caixa)
    r_cria = client.post(
        '/instancias/nova',
        data={
            'csrf': _csrf(r_nova.text),
            'nome': 'Limpeza Express',
            'slug': 'limpeza-express',
            'dominio_base': 'limpezaexpress.com.br',
            'max_users': '3',
            'modulos': ['proposta_comercial', 'contas'],
            'logo_url': '/static/img/logo-padrao.svg',
            'cor_primaria': '#0F2C59',
            'cor_secundaria': '#38BDF8',
            'fonte': 'Poppins',
            'navbar_posicao': 'right',
            'sa_nome': 'Carla Dona',
            'sa_cpf': '12345678901',
            'sa_email': 'carla@limpezaexpress.com.br',
        },
    )
    assert r_cria.status_code == 200
    assert len(fake.instancias) == 1
    inst = fake.instancias[0]
    assert inst['dominio_pdv'] == 'pdv.limpezaexpress.com.br'
    assert inst['dominio_admin'] == 'admin.limpezaexpress.com.br'
    assert inst['navbar_posicao'] == 'right'
    assert inst['max_users'] == 3

    # Módulos básicos sempre ativos, selecionados ativos, não selecionados e NF inativos
    mapa_mods = {m['chave']: m['contratado'] for m in fake.instancia_modulos}
    assert mapa_mods['clientes'] is True
    assert mapa_mods['pedidos_venda'] is True
    assert mapa_mods['proposta_comercial'] is True
    assert mapa_mods['contas'] is True
    assert mapa_mods['produtos_estoque'] is False
    assert mapa_mods['frente_caixa'] is False
    assert mapa_mods['nf'] is False

    # 1º SUPER_ADMIN criado e convite disparado
    assert len(fake.users) == 1
    assert fake.users[0]['role'] == 'SUPER_ADMIN'
    assert fake.users[0]['onboarding_completed'] is False
    assert len(emails) == 1
    assert emails[0][0] == 'carla@limpezaexpress.com.br'

    # .env gerado e vhost Nginx exibidos (sem site institucional)
    assert 'MAX_USERS=3' in r_cria.text
    assert 'TEMA_NAVBAR_POSICAO=right' in r_cria.text
    assert 'server_name pdv.limpezaexpress.com.br;' in r_cria.text
    assert 'server_name admin.limpezaexpress.com.br;' in r_cria.text
    assert 'server_name limpezaexpress.com.br;' not in r_cria.text


def test_licenca_hmac_detecta_adulteracao():
    lic = LIC.gerar_licenca('fgg-tech', 5, ['proposta_comercial', 'contas'])
    assert LIC.validar_licenca_ativa('fgg-tech', 5, lic['modulos_ativos'], lic['assinatura']) is True
    # Adulterar max_users na VPS invalida a assinatura!
    assert LIC.validar_licenca_ativa('fgg-tech', 99, lic['modulos_ativos'], lic['assinatura']) is False
    # Adulterar módulos na VPS invalida a assinatura!
    assert LIC.validar_licenca_ativa('fgg-tech', 5, lic['modulos_ativos'] + ['frente_caixa'], lic['assinatura']) is False


def test_tema_contraste_wcag_e_navbar_imutavel():
    # Cor escura -> texto branco; cor clara -> texto escuro
    t = T.carregar_tema(cor_primaria='#0F2C59', cor_secundaria='#FDE047', fonte='Inter', navbar_posicao='top')
    assert t.texto_sobre_primaria == '#FFFFFF'
    assert t.texto_sobre_secundaria == '#0F172A'
    assert t.navbar_posicao == 'top'
    assert '--kura-primaria:#0F2C59' in t.css_variables()
    # Posição inválida cai no padrão seguro 'left'
    t2 = T.carregar_tema(navbar_posicao='bottom')
    assert t2.navbar_posicao == 'left'


def test_cadeado_modulos_transparencia_e_suporte(monkeypatch):
    fake = FakeDBSprint2()
    emails = []
    seg = security.novo_segredo_totp()
    fake.users.append({
        'id': 10,
        'name': 'Operador Teste',
        'cpf': '111.222.333-44',
        'email': 'op@cliente.com',
        'role': 'OPERATOR',
        'password_hash': security.hash_senha('SenhaForte@2026'),
        'totp_secret': security.cifrar(seg),
        'totp_enabled': True,
        'recovery_codes_hashes': [],
        'invite_token': None,
        'invite_expires_at': None,
        'onboarding_completed': True,
        'failed_login_attempts': 0,
        'locked_until': None,
        'is_active': True,
    })
    monkeypatch.setattr(db, 'um', fake.um)
    monkeypatch.setattr(db, 'todos', fake.todos)
    monkeypatch.setattr(db, 'exe', fake.exe)
    monkeypatch.setattr(EM, '_ENVIADOR_CUSTOM', lambda to, subj, txt, html=None: emails.append((to, subj, txt)))
    monkeypatch.setattr(config, 'MODULOS_ATIVOS', frozenset({'clientes', 'pedidos_venda', 'contas'}))
    monkeypatch.setattr(config, 'SUPORTE_EMAIL', 'suporte@kura.dev')
    monkeypatch.setattr(config, 'SUPORTE_WHATSAPP', '5511999998888')

    client = TestClient(app, base_url='http://pdv.cliente.localhost')
    c1 = _csrf(client.get('/auth/login').text)
    client.post('/auth/login', data={'csrf': c1, 'email': 'op@cliente.com', 'senha': 'SenhaForte@2026'}, follow_redirects=False)
    c2 = _csrf(client.get('/auth/2fa').text)
    client.post('/auth/2fa', data={'csrf': c2, 'codigo': security.totp(seg)}, follow_redirects=False)

    # Home exibe módulos inativos com classe 'bloqueado' e cadeado 🔒
    r_home = client.get('/')
    assert r_home.status_code == 200
    assert 'bloqueado' in r_home.text
    assert '/modulo-bloqueado/frente_caixa' in r_home.text
    assert '💬 Suporte' in r_home.text

    # Página de módulo bloqueado exibe a frase exata e link para transparência
    r_bloq = client.get('/modulo-bloqueado/frente_caixa')
    assert r_bloq.status_code == 200
    assert 'Sem acesso ao Frente de Caixa, saiba mais sobre Frente de Caixa' in r_bloq.text
    assert '/transparencia-modulos#mod-frente_caixa' in r_bloq.text

    # Página de transparência lista todos os módulos
    r_transp = client.get('/transparencia-modulos')
    assert r_transp.status_code == 200
    assert 'Proposta Comercial' in r_transp.text
    assert 'NF (NF-e / NFS-e)' in r_transp.text

    # Suporte: link WhatsApp wa.me + envio de e-mail contextualizado
    r_sup = client.get('/suporte?tela=/pedidos')
    assert r_sup.status_code == 200
    assert 'https://wa.me/5511999998888?text=' in r_sup.text
    r_sup_post = client.post(
        '/suporte/email',
        data={'csrf': _csrf(r_sup.text), 'tela': '/pedidos', 'mensagem': 'Preciso de ajuda no pedido'},
        follow_redirects=False,
    )
    assert r_sup_post.status_code == 303
    assert len(emails) == 1
    assert 'suporte@kura.dev' == emails[0][0]
    assert '/pedidos' in emails[0][2]


def test_nginx_vhost_bloqueia_injecao_de_dominio():
    with pytest.raises(ValueError, match='Domínio inválido'):
        AT.bloco_instancia('evil.com;\nlocation / { proxy_pass http://127.0.0.1; }')
