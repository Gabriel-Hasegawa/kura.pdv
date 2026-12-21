"""Canal de Suporte na extremidade da Navbar (E-mail contextualizado + WhatsApp wa.me)."""
from __future__ import annotations

from urllib.parse import quote
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import config, email_saida as EM, web as W

r = APIRouter(prefix='/suporte')


@r.get('', response_class=HTMLResponse)
def suporte_get(request: Request, tela: str = '/'):
    u = W.exige(request)
    inst = request.state.instancia
    msg_wa = (
        f"Olá equipe kura! Preciso de suporte.\n"
        f"Instância: {inst['slug']} ({inst['nome']})\n"
        f"Usuário: {u['name']} ({u['email']})\n"
        f"Tela: {tela}"
    )
    wa_url = f"https://wa.me/{config.SUPORTE_WHATSAPP}?text={quote(msg_wa)}" if config.SUPORTE_WHATSAPP else ''
    return W.templates.TemplateResponse(
        'pdv/suporte.html',
        W.ctx_instancia(request, user=u, tela=tela, wa_url=wa_url),
    )


@r.post('/email')
async def suporte_email_post(request: Request):
    u = W.exige(request)
    f = await W.ler_form(request)
    inst = request.state.instancia
    tela = f.get('tela', '/')
    mensagem = f.get('mensagem', '').strip()
    corpo = (
        f"Solicitação de suporte via kura\n"
        f"Instância: {inst['slug']} ({inst['nome']})\n"
        f"Usuário: {u['name']} <{u['email']}> ({u['role']})\n"
        f"Tela atual: {tela}\n\n"
        f"Mensagem:\n{mensagem or '(O usuário solicitou retorno da equipe o mais breve possível.)'}\n"
    )
    try:
        if not config.SUPORTE_EMAIL:
            raise EM.NaoConfigurado('SUPORTE_EMAIL não definido.')
        EM.enviar(config.SUPORTE_EMAIL, f"[Suporte kura] {inst['slug']} — {u['name']}", corpo)
        return W.ir(f'/suporte?tela={quote(tela)}', 'Notificação enviada! Nossa equipe entrará em contato o mais breve possível.', request)
    except Exception as e:
        return W.ir(f'/suporte?tela={quote(tela)}', f'Não foi possível enviar o e-mail de suporte: {str(e)[:120]}', request)
