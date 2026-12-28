"""Aplicação principal FastAPI do kura (espelhado em portal.gestao/app/main.py).

Um único código atende:
  - Painel central `kura` (/_k/...)
  - Aplicação operacional `pdv.<dominio>` (/_pdv/...)
  - Painel administrativo `admin.<dominio>` (/_admin/...)
"""
from __future__ import annotations

from pathlib import Path
import re
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from . import auth_rotas, config
from .web import RoteadorPorDominio

app = FastAPI(title=config.NOME_PLATAFORMA, docs_url=None, redoc_url=None, openapi_url=None)
app.mount('/static', StaticFiles(directory=str(Path(__file__).parent / 'static')), name='static')

app.include_router(auth_rotas.r)

# Routers de PDV, Admin, Suporte, Exclusão 2FA e Fluxo Comercial
from . import (  # noqa: E402
    pdv_home,
    admin_painel,
    suporte,
    exclusao_2fa,
    clientes,
    catalogo_itens,
    propostas,
    frente_caixa,
    pedidos_venda,
    estoque,
    contas,
)

app.include_router(pdv_home.r)
app.include_router(clientes.r)
app.include_router(catalogo_itens.r)
app.include_router(propostas.r)
app.include_router(frente_caixa.r)
app.include_router(pedidos_venda.r)
app.include_router(estoque.r)
app.include_router(contas.r)
app.include_router(admin_painel.r)
app.include_router(suporte.r)
app.include_router(exclusao_2fa.r)

# Painel central `kura` só existe na VPS da FGG tech (PAPEL=gestao ou PAPEL=tudo).
# Na VPS do cliente (PAPEL=no), o módulo nem é importado nem montado na aplicação.
if config.PAPEL != 'no':
    try:
        from . import console_kura  # noqa: E402

        app.include_router(console_kura.r)
    except ImportError:
        pass


@app.get('/saude')
def saude():
    return {'ok': True, 'plataforma': config.NOME_PLATAFORMA}


_SLUG_MIDIA_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,50}$')
_ARQ_MIDIA_RE = re.compile(r'^logo\.(png|jpg|jpeg|webp|svg)$')


@app.get('/midia/{slug}/{arquivo}')
def servir_midia(slug: str, arquivo: str):
    """Serve logos enviadas pelo PC no painel kura (blindado contra Path Traversal)."""
    if not _SLUG_MIDIA_RE.fullmatch(slug) or not _ARQ_MIDIA_RE.fullmatch(arquivo):
        raise HTTPException(404, 'Arquivo não encontrado.')
    caminho = Path(config.DADOS_DIR) / slug / arquivo
    if not caminho.is_file():
        raise HTTPException(404, 'Logo não encontrada.')
    return FileResponse(caminho)


@app.get('/_desconhecido')
def desconhecido():
    return PlainTextResponse('Domínio não cadastrado nesta instância kura.', status_code=404)


@app.exception_handler(HTTPException)
async def tratar_http_exception(request: Request, exc: HTTPException):
    if exc.status_code == 307 and exc.headers and 'Location' in exc.headers:
        return RedirectResponse(exc.headers['Location'], status_code=303)
    msg = exc.detail if isinstance(exc.detail, str) else 'Erro ao processar requisição.'
    html = (
        f'<!doctype html><html lang="pt-BR"><meta charset="utf-8"><title>{exc.status_code} — kura</title>'
        f'<body style="font-family:system-ui;max-width:560px;margin:10vh auto;padding:0 20px">'
        f'<h1>{exc.status_code}</h1><p>{msg}</p><p><a href="/">Voltar ao início</a></p></body></html>'
    )
    return HTMLResponse(html, status_code=exc.status_code)


CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


class Cabecalhos:
    """Cabeçalhos de segurança em todas as respostas (espelhado em portal.gestao/app/main.py)."""

    def __init__(self, inner_app):
        self.app = inner_app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)

        async def enviar(msg):
            if msg['type'] == 'http.response.start':
                h = [(k, v) for k, v in msg.get('headers', []) if k.lower() != b'server']
                nomes = {k.lower() for k, _ in h}
                padroes = (
                    (b'content-security-policy', CSP.encode()),
                    (b'x-frame-options', b'DENY'),
                    (b'x-content-type-options', b'nosniff'),
                    (b'referrer-policy', b'strict-origin-when-cross-origin'),
                    (b'permissions-policy', b'camera=(), microphone=(), geolocation=(), payment=()'),
                    (b'cache-control', b'no-store'),
                )
                for k, v in padroes:
                    if k not in nomes:
                        h.append((k, v))
                msg = dict(msg, headers=h)
            await send(msg)

        return await self.app(scope, receive, enviar)


# Ordem de middlewares (de fora para dentro: último adicionado = mais externo)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SECRET_KEY,
    session_cookie='kura_sessao',
    same_site='lax',
    https_only=config.COOKIE_SEGURO,
    max_age=365 * 24 * 3600,
)
app.add_middleware(RoteadorPorDominio)
app.add_middleware(Cabecalhos)
