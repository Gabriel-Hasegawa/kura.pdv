"""Configuração central do kura via variáveis de ambiente (espelhado em portal.gestao/app/config.py)."""
import os
import re
from datetime import date, datetime


def env(k: str, padrao: str = '') -> str:
    return os.environ.get(k, padrao).strip()


# --- Papel e identificação da instância ---
NOME_PLATAFORMA = env('NOME_PLATAFORMA', 'kura')
PAPEL = env('PAPEL', 'tudo') if env('PAPEL', 'tudo') in ('tudo', 'gestao', 'no') else 'tudo'
_inst_raw = env('INSTANCIA')
INSTANCIA = _inst_raw if re.fullmatch(r'[a-z0-9]{1,20}', _inst_raw) else ''
SUFIXO = f'-{INSTANCIA}' if INSTANCIA else ''
APP_ALIAS = env('APP_ALIAS', f'kura-web-app{SUFIXO}')

# --- Domínios ---
DOMINIO_KURA = env('DOMINIO_KURA', 'kura.localhost')
DOMINIO_PDV = env('DOMINIO_PDV', 'pdv.cliente.localhost')
DOMINIO_ADMIN = env('DOMINIO_ADMIN', 'admin.cliente.localhost')

# --- Banco de Dados (PostgreSQL 16) ---
PG_USER = env('PG_USER', 'kura')
PG_PASSWORD = env('PG_PASSWORD', '')
PG_HOST = env('PG_HOST', 'localhost')
PG_PORT = env('PG_PORT', '5432')
PG_DB_PLATAFORMA = env('PG_DB_PLATAFORMA', 'kura_plataforma')
PG_DB_INSTANCIA = env('PG_DB_INSTANCIA', 'kura_instancia')
DADOS_DIR = env('DADOS_DIR', '/srv/dados')
SEGREDOS_DIR = env('SEGREDOS_DIR', '/srv/segredos')
INTERNO_BASE = env('INTERNO_BASE', 'http://127.0.0.1:8000')

# --- Segurança, Sessão e 2FA (padrão portal.gestao) ---
SECRET_KEY = env('SECRET_KEY', 'dev-inseguro-troque')
TOTP_CHAVE = env('TOTP_CHAVE')
LICENCA_HMAC_CHAVE = env('LICENCA_HMAC_CHAVE', SECRET_KEY)
CPF_HMAC_CHAVE = env('CPF_HMAC_CHAVE')
COOKIE_SEGURO = env('COOKIE_SEGURO', '1') not in ('0', 'false', 'nao')
SESSAO_INATIVIDADE_MIN = int(env('SESSAO_INATIVIDADE_MIN', '30') or 30)
LOGIN_MAX_FALHAS = int(env('LOGIN_MAX_FALHAS', '5') or 5)
LOGIN_BLOQUEIO_MIN = int(env('LOGIN_BLOQUEIO_MIN', '15') or 15)

# --- Licença, Limite de Usuários e Módulos (imutáveis pelo cliente na VPS) ---
MAX_USERS = int(env('MAX_USERS', '5') or 5)
LICENCA_ASSINATURA = env('LICENCA_ASSINATURA')
LICENCA_VALIDADE_DIAS = int(env('LICENCA_VALIDADE_DIAS', '15') or 15)

MODULOS_BASICOS = ('clientes', 'pedidos_venda')
MODULOS_OPCIONAIS = ('produtos_estoque', 'proposta_comercial', 'frente_caixa', 'contas')
MODULOS_TRAVADOS_PROTOTIPO = ('nf',)

_mods_env = {m.strip().lower() for m in env('MODULOS_ATIVOS', '').split(',') if m.strip()}
MODULOS_ATIVOS: frozenset[str] = frozenset(
    set(MODULOS_BASICOS) | (_mods_env & set(MODULOS_OPCIONAIS))
)

# --- Tema Dinâmico Imutável na VPS ---
TEMA_EMPRESA_NOME = env('TEMA_EMPRESA_NOME', 'kura')
TEMA_LOGO_URL = env('TEMA_LOGO_URL', '/static/img/logo-padrao.svg')
TEMA_COR_PRIMARIA = env('TEMA_COR_PRIMARIA', '#0F2C59')
TEMA_COR_SECUNDARIA = env('TEMA_COR_SECUNDARIA', '#2563EB')
TEMA_FONTE = env('TEMA_FONTE', 'Inter')
_nav_raw = env('TEMA_NAVBAR_POSICAO', 'left').lower()
TEMA_NAVBAR_POSICAO = _nav_raw if _nav_raw in ('top', 'left', 'right') else 'left'
HOME_ATALHOS = env('HOME_ATALHOS', 'frente_caixa,pedidos_venda,clientes,produtos_estoque')

# --- Suporte (botão na extremidade da Navbar) ---
SUPORTE_EMAIL = env('SUPORTE_EMAIL', '')
SUPORTE_WHATSAPP = re.sub(r'\D', '', env('SUPORTE_WHATSAPP', ''))

# --- SMTP ---
SMTP_HOST = env('SMTP_HOST')
SMTP_PORT = int(env('SMTP_PORT', '587') or 587)
SMTP_USER = env('SMTP_USER')
SMTP_PASSWORD = env('SMTP_PASSWORD')
SMTP_FROM = env('SMTP_FROM', SUPORTE_EMAIL or 'no-reply@localhost')
SMTP_TLS = env('SMTP_TLS', '1') not in ('0', 'false', 'nao')


def dsn(banco: str) -> str:
    return f"host={PG_HOST} port={PG_PORT} user={PG_USER} password={PG_PASSWORD} dbname={banco}"


def hoje() -> date:
    s = env('DATA_SIMULADA')
    return date.fromisoformat(s[:10]) if s else date.today()


def agora() -> datetime:
    s = env('DATA_SIMULADA')
    if s and len(s) > 10:
        return datetime.fromisoformat(s)
    if s:
        return datetime.combine(hoje(), datetime.now().time())
    return datetime.now()


def ip_cliente(request) -> str:
    """IP real do cliente atrás do proxy reverso Nginx (espelhado em portal.gestao)."""
    ip = (request.headers.get('x-real-ip') or '').strip()
    if not ip:
        ip = (request.headers.get('x-forwarded-for') or '').split(',')[-1].strip()
    return ip or (request.client.host if request.client else '')
