"""Rotas de autenticação, convite de primeiro acesso e onboarding 2FA obrigatório.

Fluxo literal do portal.gestao adaptado para o kura:
  1. GET/POST /auth/primeiro-acesso?t=<token> -> define senha forte -> redireciona para /auth/onboarding-2fa
  2. GET/POST /auth/onboarding-2fa -> exibe QR Code + chave manual -> confirma TOTP -> gera códigos de recuperação
  3. GET /auth/codigos-recuperacao -> exibe os 10 códigos UMA vez -> conclui login
  4. GET/POST /auth/login -> valida e-mail + senha -> se onboarding incompleto força onboarding-2fa; senão /auth/2fa
  5. GET/POST /auth/2fa -> valida código TOTP ou código de recuperação de uso único -> conclui login
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from . import acesso as AC, convites as CV, web as W
from .security import hash_senha, validar_senha_forte

r = APIRouter(prefix='/auth')


def _destino_pos_login(request: Request, user: dict) -> str:
    area = getattr(request.state, 'area', 'pdv')
    if area == 'admin' and user.get('role') in ('DEVELOPER', 'SUPER_ADMIN'):
        return '/'
    return '/'


@r.get('/login', response_class=HTMLResponse)
def login_get(request: Request):
    return W.templates.TemplateResponse(
        'auth/login.html',
        W.ctx_instancia(request, erro=''),
    )


@r.post('/login')
async def login_post(request: Request):
    f = await W.ler_form(request)
    c = AC.Conta(request, 'usuario')
    conta, erro = AC.verificar_senha(request, c, f.get('email', ''), f.get('senha', ''))
    if erro or not conta:
        return W.templates.TemplateResponse(
            'auth/login.html',
            W.ctx_instancia(request, erro=erro or 'Credenciais inválidas.'),
            status_code=401,
        )
    AC.iniciar_segundo_fator(request, c, conta)
    if not conta.get('onboarding_completed') or not conta.get('totp_enabled'):
        return W.ir('/auth/onboarding-2fa', 'Configure o autenticador 2FA para concluir seu primeiro acesso.', request)
    return W.ir('/auth/2fa')


@r.get('/primeiro-acesso', response_class=HTMLResponse)
def primeiro_acesso_get(request: Request, t: str = ''):
    inst = request.state.instancia
    conta = CV.conta_do_token(inst['banco'], t)
    if not conta:
        return W.templates.TemplateResponse(
            'auth/primeiro_acesso.html',
            W.ctx_instancia(request, valido=False, erro='Link de convite inválido ou expirado.', token=''),
            status_code=400,
        )
    return W.templates.TemplateResponse(
        'auth/primeiro_acesso.html',
        W.ctx_instancia(request, valido=True, conta=conta, token=t, erro=''),
    )


@r.post('/primeiro-acesso')
async def primeiro_acesso_post(request: Request):
    f = await W.ler_form(request)
    tok = f.get('token', '')
    inst = request.state.instancia
    conta = CV.conta_do_token(inst['banco'], tok)
    if not conta:
        return W.templates.TemplateResponse(
            'auth/primeiro_acesso.html',
            W.ctx_instancia(request, valido=False, erro='Link de convite inválido ou expirado.', token=''),
            status_code=400,
        )
    senha = f.get('senha', '')
    confirma = f.get('confirma', '')
    erro_forca = validar_senha_forte(senha)
    if erro_forca:
        return W.templates.TemplateResponse(
            'auth/primeiro_acesso.html',
            W.ctx_instancia(request, valido=True, conta=conta, token=tok, erro=erro_forca),
            status_code=400,
        )
    if senha != confirma:
        return W.templates.TemplateResponse(
            'auth/primeiro_acesso.html',
            W.ctx_instancia(request, valido=True, conta=conta, token=tok, erro='As senhas não conferem.'),
            status_code=400,
        )

    CV.consumir_convite_e_definir_senha(inst['banco'], conta['id'], hash_senha(senha))
    c = AC.Conta(request, 'usuario')
    AC.iniciar_segundo_fator(request, c, conta)
    return W.ir('/auth/onboarding-2fa', 'Senha definida! Agora configure o autenticador 2FA (obrigatório).', request)


@r.get('/onboarding-2fa', response_class=HTMLResponse)
def onboarding_2fa_get(request: Request):
    c = AC.Conta(request, 'usuario')
    conta = AC.pre_conta(request, c)
    if not conta:
        return W.ir('/auth/login', 'Sessão expirada. Faça login novamente.', request)
    dados = AC.preparar_cadastro_2fa(request, c, conta)
    return W.templates.TemplateResponse(
        'auth/onboarding_2fa.html',
        W.ctx_instancia(request, conta=conta, qr=dados['qr'], segredo=dados['segredo'], erro=''),
    )


@r.post('/onboarding-2fa')
async def onboarding_2fa_post(request: Request):
    f = await W.ler_form(request)
    c = AC.Conta(request, 'usuario')
    conta = AC.pre_conta(request, c)
    if not conta:
        return W.ir('/auth/login', 'Sessão expirada. Faça login novamente.', request)

    codigos = AC.confirmar_cadastro_2fa(request, c, conta, f.get('codigo', ''))
    if not codigos:
        dados = AC.preparar_cadastro_2fa(request, c, conta)
        return W.templates.TemplateResponse(
            'auth/onboarding_2fa.html',
            W.ctx_instancia(
                request,
                conta=conta,
                qr=dados['qr'],
                segredo=dados['segredo'],
                erro='Código 2FA inválido. Confira o relógio do celular e tente novamente.',
            ),
            status_code=400,
        )

    # Recarrega conta atualizada (onboarding_completed=TRUE) e conclui sessão
    conta_atualizada = c.por_id(conta['id'])
    AC.concluir_login(request, c, conta_atualizada)
    request.session['codigos_exibir_uma_vez'] = codigos
    return W.ir('/auth/codigos-recuperacao')


@r.get('/codigos-recuperacao', response_class=HTMLResponse)
def codigos_recuperacao_get(request: Request):
    codigos = request.session.pop('codigos_exibir_uma_vez', None)
    if not codigos:
        return W.ir('/')
    return W.templates.TemplateResponse(
        'auth/codigos_recuperacao.html',
        W.ctx_instancia(request, codigos=codigos),
    )


@r.get('/2fa', response_class=HTMLResponse)
def verificar_2fa_get(request: Request):
    c = AC.Conta(request, 'usuario')
    conta = AC.pre_conta(request, c)
    if not conta:
        return W.ir('/auth/login', 'Sessão expirada. Entre novamente.', request)
    if not conta.get('onboarding_completed') or not conta.get('totp_enabled'):
        return W.ir('/auth/onboarding-2fa')
    return W.templates.TemplateResponse(
        'auth/verificar_2fa.html',
        W.ctx_instancia(request, conta=conta, erro=''),
    )


@r.post('/2fa')
async def verificar_2fa_post(request: Request):
    f = await W.ler_form(request)
    c = AC.Conta(request, 'usuario')
    conta = AC.pre_conta(request, c)
    if not conta:
        return W.ir('/auth/login', 'Sessão expirada. Entre novamente.', request)
    if not conta.get('onboarding_completed') or not conta.get('totp_enabled'):
        return W.ir('/auth/onboarding-2fa')

    ok, msg = AC.conferir_segundo_fator(
        request,
        c,
        conta,
        f.get('codigo', ''),
        f.get('recuperacao', ''),
    )
    if not ok:
        return W.templates.TemplateResponse(
            'auth/verificar_2fa.html',
            W.ctx_instancia(request, conta=conta, erro=msg),
            status_code=401,
        )

    AC.concluir_login(request, c, conta)
    return W.ir(_destino_pos_login(request, conta), msg, request)


@r.get('/esqueci-senha', response_class=HTMLResponse)
def esqueci_senha_get(request: Request):
    c = AC.Conta(request, 'usuario')
    aprovadores = AC.listar_aprovadores_2fa(c)
    return W.templates.TemplateResponse(
        request,
        'auth/esqueci_senha.html',
        W.ctx_instancia(request, erro='', aprovadores=aprovadores, metodo='recuperacao'),
    )


@r.post('/esqueci-senha')
async def esqueci_senha_post(request: Request):
    f = await W.ler_form(request)
    c = AC.Conta(request, 'usuario')
    aprovadores = AC.listar_aprovadores_2fa(c)
    metodo = f.get('metodo', 'recuperacao')
    email = f.get('email', '').strip()
    nova_senha = f.get('nova_senha', '')
    confirma = f.get('confirma', '')

    def _erro(msg: str, status: int = 400):
        return W.templates.TemplateResponse(
            request,
            'auth/esqueci_senha.html',
            W.ctx_instancia(
                request,
                erro=msg,
                aprovadores=aprovadores,
                metodo=metodo,
                email_preenchido=email,
            ),
            status_code=status,
        )

    if nova_senha != confirma:
        return _erro('As senhas informadas não conferem.')

    if metodo == 'super_admin_2fa':
        aprov_raw = f.get('super_admin_id', '').strip()
        if not aprov_raw.isdigit():
            return _erro('Selecione um Super Admin para autorizar via 2FA.')
        conta, aprovador, erro = AC.redefinir_senha_por_2fa_aprovador(
            request, c, email, int(aprov_raw), f.get('codigo_totp', ''), nova_senha
        )
        if erro or not conta or not aprovador:
            return _erro(erro or 'Não foi possível redefinir a senha.', status=401)
        W.auditar(
            request,
            action='PASSWORD_RESET_SUPER_ADMIN_2FA',
            target_table='users',
            target_id=conta['id'],
            requested_by_user_id=conta['id'],
            approved_by_super_admin_id=aprovador['id'],
            details={'email': conta['email'], 'aprovado_por': aprovador['name']},
        )
        return W.ir(
            '/auth/login',
            f"Senha redefinida com autorização 2FA de {aprovador['name']}. Faça login com a nova senha.",
            request,
        )

    conta, restantes, erro = AC.redefinir_senha_por_recuperacao(
        request, c, email, f.get('codigo_recuperacao', ''), nova_senha
    )
    if erro or not conta:
        return _erro(erro or 'Não foi possível redefinir a senha.', status=401)

    W.auditar(
        request,
        action='PASSWORD_RESET_RECOVERY_CODE',
        target_table='users',
        target_id=conta['id'],
        requested_by_user_id=conta['id'],
        details={'email': conta['email'], 'codigos_restantes': restantes},
    )
    return W.ir(
        '/auth/login',
        f'Senha redefinida com código de recuperação de uso único! Restam {restantes} código(s) vinculado(s) à sua conta.',
        request,
    )


@r.get('/sair')
def sair(request: Request):
    for k in ('u', 'pre', 'ultimo', 'totp_novo', 'codigos_exibir_uma_vez'):
        request.session.pop(k, None)
    return W.ir('/auth/login', 'Você saiu com segurança.', request)
