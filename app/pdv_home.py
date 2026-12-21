"""Rotas principais da aplicação operacional `pdv.<dominio>` (Home, Cadeado e Transparência)."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import web as W
from .catalogo import MOD, MODULOS

r = APIRouter(prefix='/_pdv')


@r.get('/', response_class=HTMLResponse)
def home(request: Request):
    u = W.exige(request, 'acessar_pdv')
    return W.templates.TemplateResponse(
        'pdv/home.html',
        W.ctx_instancia(request, user=u, atual='/'),
    )


@r.get('/modulo-bloqueado/{chave}', response_class=HTMLResponse)
def modulo_bloqueado(request: Request, chave: str):
    u = W.exige(request, 'acessar_pdv')
    mod = MOD.get(chave)
    nome = mod[1] if mod else chave
    return W.templates.TemplateResponse(
        'pdv/modulo_bloqueado.html',
        W.ctx_instancia(request, user=u, atual=f'/modulo-bloqueado/{chave}', modulo_chave=chave, modulo_nome=nome),
    )


@r.get('/transparencia-modulos', response_class=HTMLResponse)
def transparencia_modulos(request: Request):
    u = W.exige(request, 'acessar_pdv')
    return W.templates.TemplateResponse(
        'pdv/transparencia.html',
        W.ctx_instancia(request, user=u, atual='/transparencia-modulos', lista_modulos=MODULOS),
    )


# Endpoints de verificação de trava checkModuleAccess (base para Sprints 4-6)
@r.get('/itens', response_class=HTMLResponse)
def itens_guard(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'produtos_estoque', u)
    return HTMLResponse('<h1>Catálogo de Produtos e Serviços</h1>')


@r.get('/propostas', response_class=HTMLResponse)
def propostas_guard(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'proposta_comercial', u)
    return HTMLResponse('<h1>Proposta Comercial</h1>')


@r.get('/frente-caixa', response_class=HTMLResponse)
def frente_caixa_guard(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'frente_caixa', u)
    return HTMLResponse('<h1>Frente de Caixa</h1>')


@r.get('/contas', response_class=HTMLResponse)
def contas_guard(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'contas', u)
    return HTMLResponse('<h1>Contas</h1>')


@r.get('/nf', response_class=HTMLResponse)
def nf_guard(request: Request):
    u = W.exige(request, 'acessar_pdv')
    W.check_module_access(request, 'nf', u)
    return HTMLResponse('<h1>NF-e / NFS-e</h1>')
