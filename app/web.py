"""Peças comuns da camada web: roteamento por subdomínio, templates, CSRF, RBAC e checkModuleAccess.

Espelhado em portal.gestao/app/web.py.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from pathlib import Path
from urllib.parse import urlencode
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from psycopg.types.json import Jsonb
from . import config, db, tema as T
from .catalogo import MOD, MODULOS, PERFIS, PODE
from .security import token

templates = Jinja2Templates(directory=str(Path(__file__).parent / 'templates'))

_EST_DIR = Path(__file__).parent / 'static'
_EST_V: dict[str, str] = {}


def estatico(nome: str) -> str:
    if nome not in _EST_V:
        try:
            _EST_V[nome] = hashlib.sha256((_EST_DIR / nome).read_bytes()).hexdigest()[:10]
        except OSError:
            _EST_V[nome] = '0'
    return f'/static/{nome}?v={_EST_V[nome]}'


def csrf(request: Request) -> str:
    t = request.session.get('csrf')
    if not t:
        t = token()
        request.session['csrf'] = t
    return t


def pega_msg(request: Request) -> str:
    return request.session.pop('msg', '')


def moeda(v) -> str:
    if v is None:
        return 'R$ 0,00'
    s = f'{float(v):,.2f}'
    return 'R$ ' + s.replace(',', 'X').replace('.', ',').replace('X', '.')


templates.env.globals.update(
    csrf_token=csrf,
    estatico=estatico,
    pega_msg=pega_msg,
    PERFIS=PERFIS,
    MODULOS=MODULOS,
    MOD=MOD,
    NOME_PLATAFORMA=config.NOME_PLATAFORMA,
)
templates.env.filters['moeda'] = moeda


async def ler_form(request: Request) -> dict:
    f = await request.form()
    esperado = request.session.get('csrf') or ''
    enviado = str(f.get('csrf') or '')
    if not esperado or not hmac.compare_digest(esperado, enviado):
        raise HTTPException(400, 'Formulário expirado ou token CSRF inválido. Recarregue e tente novamente.')
    return {k: (v.strip() if isinstance(v, str) else v) for k, v in f.items()}


POR_PAGINA = 30


def normalizar_pagina(pagina: int | str | None) -> int:
    try:
        p = int(pagina or 1)
    except (TypeError, ValueError):
        return 1
    return p if p >= 1 else 1


def montar_paginacao(
    request: Request,
    rows: list,
    *,
    pagina: int = 1,
    por_pagina: int = POR_PAGINA,
    param: str = 'pagina',
) -> tuple[list, dict]:
    """Fatia no máximo `por_pagina` (30) linhas e monta URLs de navegação preservando os filtros."""
    p = normalizar_pagina(pagina)
    tem_proxima = len(rows) > por_pagina
    itens = rows[:por_pagina]
    qs_base = [(k, v) for k, v in request.query_params.multi_items() if k != param]
    caminho = request.url.path
    for pref in ('/_pdv', '/_admin', '/_k'):
        if caminho == pref:
            caminho = '/'
            break
        if caminho.startswith(pref + '/'):
            caminho = caminho[len(pref):]
            break

    def _url(num: int) -> str:
        pares = qs_base + [(param, str(num))]
        return f'{caminho}?{urlencode(pares)}'

    return itens, {
        'pagina': p,
        'por_pagina': por_pagina,
        'qtd_exibida': len(itens),
        'tem_anterior': p > 1,
        'tem_proxima': tem_proxima,
        'url_anterior': _url(p - 1) if p > 1 else '',
        'url_proxima': _url(p + 1) if tem_proxima else '',
    }


def ir(url: str, msg: str = '', request: Request | None = None) -> RedirectResponse:
    if msg and request is not None:
        request.session['msg'] = msg
    return RedirectResponse(url, status_code=303)


# ---------- Resolução de instância e roteamento por subdomínio ----------

def _instancia_env_padrao() -> dict:
    from . import licenca as LIC
    mods = set(config.MODULOS_ATIVOS)
    limite = config.MAX_USERS
    # Trava real de assinatura HMAC em runtime para VPS dedicada (PAPEL=no)
    if config.PAPEL == 'no' and config.LICENCA_ASSINATURA:
        if not LIC.validar_licenca_ativa(
            config.INSTANCIA or 'padrao',
            config.MAX_USERS,
            config.MODULOS_ATIVOS,
            config.LICENCA_ASSINATURA,
        ):
            mods = set(config.MODULOS_BASICOS)
            limite = 0
    return {
        'id': 0,
        'slug': config.INSTANCIA or 'padrao',
        'nome': config.TEMA_EMPRESA_NOME,
        'dominio_pdv': config.DOMINIO_PDV.lower(),
        'dominio_admin': config.DOMINIO_ADMIN.lower(),
        'banco': db.INSTANCIA_PADRAO,
        'max_users': limite,
        'modulos_ativos': mods,
        'logo_url': config.TEMA_LOGO_URL,
        'cor_primaria': config.TEMA_COR_PRIMARIA,
        'cor_secundaria': config.TEMA_COR_SECUNDARIA,
        'fonte': config.TEMA_FONTE,
        'navbar_posicao': config.TEMA_NAVBAR_POSICAO,
        'home_atalhos': config.HOME_ATALHOS,
    }


def resolver_instancia_por_host(host: str) -> tuple[str, dict | None]:
    """Determina a área ('kura' | 'pdv' | 'admin' | 'desconhecido') e os metadados da instância."""
    h = (host or '').split(':')[0].lower()
    if h == config.DOMINIO_KURA.lower() or (h in ('localhost', '127.0.0.1') and config.PAPEL == 'gestao'):
        return 'kura', None
    if h == config.DOMINIO_PDV.lower() or h in ('localhost', '127.0.0.1'):
        return 'pdv', _instancia_env_padrao()
    if h == config.DOMINIO_ADMIN.lower():
        return 'admin', _instancia_env_padrao()

    # Consulta dinâmica na tabela `instancias` (quando PAPEL='tudo')
    if config.PAPEL != 'no':
        try:
            inst = db.um(
                db.PLATAFORMA,
                'SELECT * FROM instancias WHERE ativo = TRUE AND (lower(dominio_pdv) = %s OR lower(dominio_admin) = %s)',
                (h, h),
            )
            if inst:
                mods_rows = db.todos(
                    db.PLATAFORMA,
                    'SELECT chave FROM instancia_modulos WHERE instancia_id = %s AND contratado = TRUE',
                    (inst['id'],),
                )
                inst = dict(inst)
                inst['modulos_ativos'] = set(config.MODULOS_BASICOS) | {
                    r['chave'] for r in mods_rows if r['chave'] in config.MODULOS_OPCIONAIS
                }
                area = 'admin' if h == (inst['dominio_admin'] or '').lower() else 'pdv'
                return area, inst
        except Exception:
            pass
    return 'desconhecido', None


class RoteadorPorDominio:
    """Envia cada requisição para a área certa conforme o subdomínio:
      - kura.<dominio>  -> /_k/...
      - pdv.<dominio>   -> /_pdv/...  (rotas /auth/* permanecem /auth/*)
      - admin.<dominio> -> /_admin/... (rotas /auth/* permanecem /auth/*)
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        path = scope['path']
        if path.startswith('/static/') or path.startswith('/midia/') or path == '/saude':
            return await self.app(scope, receive, send)

        host = dict(scope.get('headers') or []).get(b'host', b'').decode().split(':')[0].lower()
        area, inst = resolver_instancia_por_host(host)
        scope.setdefault('state', {})
        scope['state']['area'] = area
        scope['state']['instancia'] = inst

        if area == 'desconhecido':
            novo = '/_desconhecido'
        elif area == 'kura':
            novo = '/_k' + path if config.PAPEL != 'no' else '/_desconhecido'
        elif path.startswith('/auth/') or path == '/auth' or path.startswith('/suporte') or path.startswith('/exclusao'):
            novo = path
        elif area == 'admin':
            novo = '/_admin' + path
        else:
            novo = '/_pdv' + path

        scope['path'] = novo
        scope['raw_path'] = novo.encode('utf-8')
        return await self.app(scope, receive, send)


# ---------- Sessão, RBAC, Onboarding Guard e checkModuleAccess ----------

def usuario_atual(request: Request) -> dict | None:
    u = request.session.get('u')
    inst = getattr(request.state, 'instancia', None)
    if not u or not inst:
        return None
    if u.get('slug') != inst['slug']:
        return None
    return u


def exige(request: Request, permissao: str | None = None, exigir_admin_area: bool = False) -> dict:
    """Guard principal para rotas de pdv.* e admin.*.

    Regras aplicadas:
      1. Verifica expiração por inatividade.
      2. Requer usuário autenticado.
      3. Confere no banco que o usuário segue ativo e com onboarding_completed=TRUE e totp_enabled=TRUE.
      4. Bloqueia OPERATOR em admin.* (403 Forbidden).
      5. Valida permissão RBAC quando informada.
    """
    from .acesso import sessao_expirada

    area = getattr(request.state, 'area', 'pdv')
    # No PDV (frente operacional), a sessão permanece ativa por tempo ilimitado até clicar em "Sair".
    # No painel Admin (e no console kura), aplica-se o timeout configurável (SESSAO_INATIVIDADE_MIN).
    if (exigir_admin_area or area == 'admin') and request.session.get('u') and sessao_expirada(request):
        request.session['msg'] = 'Sessão encerrada por inatividade. Entre novamente.'
        raise HTTPException(status_code=307, headers={'Location': '/auth/login'})

    u = usuario_atual(request)
    if not u:
        raise HTTPException(status_code=307, headers={'Location': '/auth/login'})

    # Conferência em banco contra adulteração ou revogação de onboarding/ativo
    inst = request.state.instancia
    reg = db.um(
        inst['banco'],
        'SELECT id, name, email, role, onboarding_completed, totp_enabled, is_active '
        'FROM users WHERE id = %s',
        (u['id'],),
    )
    if not reg or not reg['is_active']:
        request.session.pop('u', None)
        raise HTTPException(status_code=307, headers={'Location': '/auth/login'})

    if not reg['onboarding_completed'] or not reg['totp_enabled']:
        request.session.pop('u', None)
        request.session['msg'] = 'Conclua o cadastro de senha, 2FA e códigos de recuperação antes de acessar o sistema.'
        raise HTTPException(status_code=307, headers={'Location': '/auth/login'})

    area = getattr(request.state, 'area', 'pdv')
    if (exigir_admin_area or area == 'admin') and reg['role'] not in PODE['acessar_admin']:
        raise HTTPException(403, 'Acesso negado: perfil OPERATOR não pode acessar o painel administrativo.')

    if permissao and reg['role'] not in PODE.get(permissao, set()):
        raise HTTPException(403, 'Seu perfil não possui permissão para esta ação.')

    return dict(reg)


def modulos_ativos_instancia(request: Request) -> set[str]:
    inst = getattr(request.state, 'instancia', None)
    if not inst:
        return set(config.MODULOS_BASICOS)
    return set(inst.get('modulos_ativos') or config.MODULOS_ATIVOS) | set(config.MODULOS_BASICOS)


def check_module_access(request: Request, modulo: str, user: dict | None = None) -> None:
    """Trava de backend para módulos opcionais (retorna 403 Forbidden se inativo).

    DEVELOPER tem acesso irrestrito, exceto se o módulo estiver explicitamente em construção
    (ainda assim DEVELOPER pode inspecionar quando necessário).
    """
    if modulo in config.MODULOS_BASICOS:
        return
    if user and user.get('role') == 'DEVELOPER':
        return
    ativos = modulos_ativos_instancia(request)
    if modulo not in ativos:
        nome = MOD[modulo][1] if modulo in MOD else modulo
        raise HTTPException(403, f'Sem acesso ao módulo "{nome}". Módulo não contratado nesta instância.')


def auditar(
    request: Request,
    *,
    action: str,
    target_table: str,
    target_id: int,
    requested_by_user_id: int,
    approved_by_super_admin_id: int | None = None,
    details: dict | None = None,
) -> None:
    inst = request.state.instancia
    db.exe(
        inst['banco'],
        'INSERT INTO audit_logs '
        '(action, target_table, target_id, requested_by_user_id, approved_by_super_admin_id, ip_address, details) '
        'VALUES (%s, %s, %s, %s, %s, %s, %s)',
        (
            action,
            target_table,
            target_id,
            requested_by_user_id,
            approved_by_super_admin_id,
            config.ip_cliente(request)[:45],
            Jsonb(details or {}),
        ),
    )


def ctx_instancia(request: Request, user: dict | None = None, **extra) -> dict:
    """Contexto padrão de todos os templates de pdv.* e admin.* (inclui tema dinâmico e módulos)."""
    inst = getattr(request.state, 'instancia', None) or _instancia_env_padrao()
    tema_cfg = T.carregar_tema(
        empresa_nome=inst.get('nome'),
        logo_url=inst.get('logo_url'),
        cor_primaria=inst.get('cor_primaria'),
        cor_secundaria=inst.get('cor_secundaria'),
        fonte=inst.get('fonte'),
        navbar_posicao=inst.get('navbar_posicao'),
    )
    ativos = modulos_ativos_instancia(request)
    is_dev = bool(user and user.get('role') == 'DEVELOPER')
    nav_modulos = []
    for chave, nome, rota, oferta, resumo, _ in MODULOS:
        liberado = (oferta == 'obr') or is_dev or (chave in ativos)
        nav_modulos.append({
            'chave': chave,
            'nome': nome,
            'rota': rota if liberado else f'/modulo-bloqueado/{chave}',
            'liberado': liberado,
            'oferta': oferta,
            'resumo': resumo,
        })
    ctx = {
        'request': request,
        'instancia': inst,
        'tema': tema_cfg,
        'user': user,
        'area': getattr(request.state, 'area', 'pdv'),
        'nav_modulos': nav_modulos,
        'modulos_ativos': ativos,
        'suporte_email': config.SUPORTE_EMAIL,
        'suporte_whatsapp': config.SUPORTE_WHATSAPP,
    }
    ctx.update(extra)
    return ctx
