"""Painel central `kura` (/_k/*) — Criação e gestão de instâncias, upload de logo e deploy (VPS dedicada vs ambiente atual).

Espelhado em portal.gestao/app/console.py.
"""
from __future__ import annotations

import re
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from . import acesso as AC, ativacao as AT, config, convites as CV, db, licenca as LIC, provision, tema as T, web as W
from .catalogo import ATALHOS_HOME, ATALHOS_HOME_PADRAO, MODULOS, MODULOS_CHECKLIST, resolver_atalhos_home

r = APIRouter(prefix='/_k')
SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9-]{1,40}$')
EXTS_LOGO = {'.png', '.jpg', '.jpeg', '.webp', '.svg'}
MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MB


def _exige_gestor(request: Request) -> dict:
    if request.session.get('gestor') and AC.sessao_expirada(request):
        request.session['msg'] = 'Sessão do kura encerrada por inatividade. Entre novamente.'
        raise HTTPException(status_code=307, headers={'Location': '/login'})
    g = request.session.get('gestor')
    if not g:
        raise HTTPException(status_code=307, headers={'Location': '/login'})
    return g


async def _salvar_logo_upload(slug: str, upload) -> str | None:
    """Valida e salva a imagem enviada pelo PC em DADOS_DIR/<slug>/logo.<ext>. Retorna URL pública /midia/..."""
    if not upload or not getattr(upload, 'filename', ''):
        return None
    ext = Path(upload.filename).suffix.lower()
    if ext not in EXTS_LOGO:
        raise ValueError('Formato de logo inválido. Use PNG, JPG, WEBP ou SVG.')
    conteudo = await upload.read()
    if not conteudo:
        return None
    if len(conteudo) > MAX_LOGO_BYTES:
        raise ValueError('A imagem da logo deve ter no máximo 2 MB.')

    pasta = Path(config.DADOS_DIR) / slug
    pasta.mkdir(parents=True, exist_ok=True)
    # Remove logos antigas de extensões diferentes
    for antiga in pasta.glob('logo.*'):
        try:
            antiga.unlink()
        except OSError:
            pass
    destino = pasta / f'logo{ext}'
    destino.write_bytes(conteudo)
    return f'/midia/{slug}/logo{ext}'


def _achar_logo_arquivo(slug: str) -> Path | None:
    pasta = Path(config.DADOS_DIR) / slug
    if not pasta.is_dir():
        return None
    for arq in sorted(pasta.glob('logo.*')):
        if arq.suffix.lower() in EXTS_LOGO and arq.is_file():
            return arq
    return None


def _modulos_da_instancia(iid: int) -> list[str]:
    rows = db.todos(
        db.PLATAFORMA,
        'SELECT chave FROM instancia_modulos WHERE instancia_id = %s AND contratado = TRUE',
        (iid,),
    )
    return [x['chave'] for x in rows if x['chave'] in config.MODULOS_OPCIONAIS]


@r.get('/login', response_class=HTMLResponse)
def login_get(request: Request):
    return W.templates.TemplateResponse(request, 'console/login.html', {'request': request, 'erro': ''})


@r.post('/login')
async def login_post(request: Request):
    f = await W.ler_form(request)
    c = AC.Conta(request, 'gestor')
    conta, erro = AC.verificar_senha(request, c, f.get('email', ''), f.get('senha', ''))
    if erro or not conta:
        return W.templates.TemplateResponse(
            request, 'console/login.html', {'request': request, 'erro': erro or 'Credenciais inválidas.'}, status_code=401
        )
    AC.concluir_login(request, c, conta)
    return W.ir('/')


@r.get('/esqueci-senha', response_class=HTMLResponse)
def esqueci_senha_get(request: Request):
    c = AC.Conta(request, 'gestor')
    aprovadores = AC.listar_aprovadores_2fa(c)
    return W.templates.TemplateResponse(
        request,
        'console/esqueci_senha.html',
        {'request': request, 'erro': '', 'aprovadores': aprovadores, 'metodo': 'recuperacao'},
    )


@r.post('/esqueci-senha')
async def esqueci_senha_post(request: Request):
    f = await W.ler_form(request)
    c = AC.Conta(request, 'gestor')
    aprovadores = AC.listar_aprovadores_2fa(c)
    metodo = f.get('metodo', 'recuperacao')
    email = f.get('email', '').strip()
    nova_senha = f.get('nova_senha', '')
    confirma = f.get('confirma', '')

    def _erro(msg: str, status: int = 400):
        return W.templates.TemplateResponse(
            request,
            'console/esqueci_senha.html',
            {
                'request': request,
                'erro': msg,
                'aprovadores': aprovadores,
                'metodo': metodo,
                'email_preenchido': email,
            },
            status_code=status,
        )

    if nova_senha != confirma:
        return _erro('As senhas informadas não conferem.')

    if metodo == 'super_admin_2fa':
        aprov_raw = f.get('super_admin_id', '').strip()
        if not aprov_raw.isdigit():
            return _erro('Selecione um gestor com 2FA ativo para autorizar.')
        conta, aprovador, erro = AC.redefinir_senha_por_2fa_aprovador(
            request, c, email, int(aprov_raw), f.get('codigo_totp', ''), nova_senha
        )
        if erro or not conta or not aprovador:
            return _erro(erro or 'Não foi possível redefinir a senha.', status=401)
        db.exe(
            db.PLATAFORMA,
            'INSERT INTO log_console (quem, acao) VALUES (%s, %s)',
            (aprovador['nome'], f"Autorizou redefinição de senha via 2FA para gestor {conta['email']}"),
        )
        return W.ir('/login', f"Senha redefinida com autorização 2FA de {aprovador['nome']}.", request)

    conta, restantes, erro = AC.redefinir_senha_por_recuperacao(
        request, c, email, f.get('codigo_recuperacao', ''), nova_senha
    )
    if erro or not conta:
        return _erro(erro or 'Não foi possível redefinir a senha.', status=401)

    db.exe(
        db.PLATAFORMA,
        'INSERT INTO log_console (quem, acao) VALUES (%s, %s)',
        (conta['nome'], f"Redefiniu própria senha usando código de recuperação (restam {restantes})"),
    )
    return W.ir(
        '/login',
        f'Senha redefinida com código de recuperação de uso único! Restam {restantes} código(s).',
        request,
    )


@r.get('/sair')
def sair(request: Request):
    request.session.pop('gestor', None)
    request.session.pop('ultimo', None)
    return W.ir('/login', 'Sessão encerrada.', request)


@r.get('/', response_class=HTMLResponse)
def index(request: Request, pagina: int = 1):
    g = _exige_gestor(request)
    pag = W.normalizar_pagina(pagina)
    offset = (pag - 1) * W.POR_PAGINA
    rows = db.todos(
        db.PLATAFORMA,
        'SELECT id, slug, nome, dominio_base, dominio_pdv, dominio_admin, max_users, '
        'logo_url, cor_primaria, cor_secundaria, fonte, navbar_posicao, ativo, criado_em '
        'FROM instancias ORDER BY id DESC LIMIT 31 OFFSET %s',
        (offset,),
    )
    instancias, paginacao = W.montar_paginacao(request, rows, pagina=pag)
    return W.templates.TemplateResponse(
        request,
        'console/index.html',
        {'request': request, 'gestor': g, 'instancias': instancias, 'paginacao': paginacao},
    )


@r.get('/instancias/nova', response_class=HTMLResponse)
def nova_instancia_get(request: Request):
    g = _exige_gestor(request)
    return W.templates.TemplateResponse(
        request,
        'console/nova_instancia.html',
        {
            'request': request,
            'gestor': g,
            'modulos_checklist': MODULOS_CHECKLIST,
            'atalhos_home_opcoes': ATALHOS_HOME,
            'atalhos_home_padrao': list(ATALHOS_HOME_PADRAO),
            'fontes': T.FONTES_DISPONIVEIS,
            'google_fonts_preview': T.google_fonts_preview_url(),
            'navbar_posicoes': T.NAVBAR_POSICOES,
            'erro': '',
            'env_gerado': '',
            'vhost_gerado': '',
        },
    )


@r.post('/instancias/nova')
async def nova_instancia_post(request: Request):
    g = _exige_gestor(request)
    form_raw = await request.form()
    await W.ler_form(request)

    nome = str(form_raw.get('nome') or '').strip()
    slug = str(form_raw.get('slug') or '').strip().lower()
    dominio_base = str(form_raw.get('dominio_base') or '').strip().lower()
    max_users = max(1, int(str(form_raw.get('max_users') or '5')))
    logo_url_fallback = str(form_raw.get('logo_url') or '/static/img/logo-padrao.svg').strip()
    logo_file = form_raw.get('logo_file')
    cor_primaria = str(form_raw.get('cor_primaria') or '#0F2C59').strip()
    cor_secundaria = str(form_raw.get('cor_secundaria') or '#2563EB').strip()
    fonte = str(form_raw.get('fonte') or 'Inter').strip()
    navbar_posicao = str(form_raw.get('navbar_posicao') or 'left').strip().lower()

    sa_nome = str(form_raw.get('sa_nome') or '').strip()
    sa_cpf = str(form_raw.get('sa_cpf') or '').strip()
    sa_email = str(form_raw.get('sa_email') or '').strip().lower()

    modulos_selecionados = [m for m in form_raw.getlist('modulos') if m in config.MODULOS_OPCIONAIS]
    mods_totais_set = set(config.MODULOS_BASICOS) | set(modulos_selecionados)
    atalhos_raw = form_raw.getlist('home_atalhos')
    atalhos_validos = [a['chave'] for a in resolver_atalhos_home(atalhos_raw, mods_totais_set)]
    home_atalhos_csv = ','.join(atalhos_validos)

    erro = ''
    if not nome or not SLUG_RE.fullmatch(slug):
        erro = 'Informe o nome da empresa e um slug válido (letras minúsculas, números e hífen).'
    elif navbar_posicao not in T.NAVBAR_POSICOES:
        erro = 'Posição da Navbar inválida (use top, left ou right).'
    elif not sa_nome or not sa_cpf or not sa_email:
        erro = 'É obrigatório informar Nome, CPF e E-mail do primeiro SUPER_ADMIN.'
    else:
        try:
            dominio_base = AT.validar_dominio(dominio_base)
        except ValueError as e:
            erro = str(e)

    if not erro:
        ja_existe = db.um(
            db.PLATAFORMA,
            'SELECT id FROM instancias WHERE slug = %s OR lower(dominio_base) = lower(%s)',
            (slug, dominio_base),
        )
        if ja_existe:
            erro = f"Já existe uma instância cadastrada com o slug '{slug}' ou domínio '{dominio_base}'."

    logo_url = logo_url_fallback
    if not erro and logo_file and getattr(logo_file, 'filename', ''):
        try:
            salva = await _salvar_logo_upload(slug, logo_file)
            if salva:
                logo_url = salva
        except ValueError as e:
            erro = str(e)

    if erro:
        return W.templates.TemplateResponse(
            request,
            'console/nova_instancia.html',
            {
                'request': request,
                'gestor': g,
                'modulos_checklist': MODULOS_CHECKLIST,
                'atalhos_home_opcoes': ATALHOS_HOME,
                'atalhos_home_padrao': atalhos_validos or list(ATALHOS_HOME_PADRAO),
                'fontes': T.FONTES_DISPONIVEIS,
                'google_fonts_preview': T.google_fonts_preview_url(),
                'navbar_posicoes': T.NAVBAR_POSICOES,
                'erro': erro,
                'env_gerado': '',
                'vhost_gerado': '',
            },
            status_code=400,
        )

    tema_val = T.carregar_tema(
        empresa_nome=nome,
        logo_url=logo_url,
        cor_primaria=cor_primaria,
        cor_secundaria=cor_secundaria,
        fonte=fonte,
        navbar_posicao=navbar_posicao,
    )
    banco_inst = 'kura_' + slug.replace('-', '_')
    provision.validar_nome_banco(banco_inst)
    dominio_pdv = f'pdv.{dominio_base}'
    dominio_admin = f'admin.{dominio_base}'

    if config.PAPEL == 'tudo':
        provision.preparar_instancia(banco_inst)

    inst = db.exe(
        db.PLATAFORMA,
        'INSERT INTO instancias '
        '(slug, nome, dominio_base, dominio_pdv, dominio_admin, banco, max_users, '
        ' logo_url, cor_primaria, cor_secundaria, fonte, navbar_posicao, home_atalhos) '
        'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) '
        'RETURNING id, slug, nome, dominio_base, dominio_pdv, dominio_admin, banco, max_users, '
        'logo_url, cor_primaria, cor_secundaria, fonte, navbar_posicao, home_atalhos',
        (
            slug, nome, dominio_base, dominio_pdv, dominio_admin, banco_inst, max_users,
            tema_val.logo_url, tema_val.cor_primaria, tema_val.cor_secundaria,
            tema_val.fonte_nome, tema_val.navbar_posicao, home_atalhos_csv,
        ),
    )

    for chave, _, _, oferta, _, _ in MODULOS:
        contratado = (oferta == 'obr') or (oferta == 'opc' and chave in modulos_selecionados)
        db.exe(
            db.PLATAFORMA,
            'INSERT INTO instancia_modulos (instancia_id, chave, contratado) VALUES (%s, %s, %s) '
            'ON CONFLICT (instancia_id, chave) DO UPDATE SET contratado = EXCLUDED.contratado',
            (inst['id'], chave, contratado),
        )

    _, tok_convite, email_ok, msg_convite = CV.criar_usuario_com_convite(
        banco_inst,
        name=sa_nome,
        cpf=sa_cpf,
        email=sa_email,
        role='SUPER_ADMIN',
        dominio_acesso=dominio_admin,
        empresa_nome=nome,
        max_users=max_users,
    )
    link_convite = '' if email_ok else CV.link_primeiro_acesso(dominio_admin, tok_convite)

    lic = LIC.gerar_licenca(slug, max_users, modulos_selecionados)
    env_gerado = LIC.gerar_env_instancia(inst, modulos_selecionados, lic)
    vhost_gerado = AT.bloco_instancia(dominio_base)

    db.exe(
        db.PLATAFORMA,
        'INSERT INTO log_console (quem, acao) VALUES (%s, %s)',
        (g['nome'], f"Instância {slug} ({dominio_pdv} / {dominio_admin}) criada com max_users={max_users}"),
    )

    return W.templates.TemplateResponse(
        request,
        'console/instancia_detalhe.html',
        {
            'request': request,
            'gestor': g,
            'inst': inst,
            'modulos_checklist': MODULOS_CHECKLIST,
            'modulos_selecionados': modulos_selecionados,
            'sucesso': f"Instância {nome} criada! {msg_convite} Escolha abaixo onde implantar.",
            'link_convite': link_convite,
            'env_gerado': env_gerado,
            'vhost_gerado': vhost_gerado,
            'script_vps': '',
            'modo_escolhido': '',
        },
    )


@r.get('/instancias/{iid}', response_class=HTMLResponse)
def detalhe_instancia(request: Request, iid: int):
    g = _exige_gestor(request)
    inst = db.um(db.PLATAFORMA, 'SELECT * FROM instancias WHERE id = %s', (iid,))
    if not inst:
        raise HTTPException(404, 'Instância não encontrada.')
    mods = _modulos_da_instancia(iid)
    lic = LIC.gerar_licenca(inst['slug'], inst['max_users'], mods)
    atalhos_atuais = [
        a['chave']
        for a in resolver_atalhos_home(inst.get('home_atalhos'), set(config.MODULOS_BASICOS) | set(mods))
    ]
    return W.templates.TemplateResponse(
        request,
        'console/instancia_detalhe.html',
        {
            'request': request,
            'gestor': g,
            'inst': inst,
            'modulos_checklist': MODULOS_CHECKLIST,
            'modulos_selecionados': mods,
            'atalhos_home_opcoes': ATALHOS_HOME,
            'atalhos_atuais': atalhos_atuais,
            'sucesso': '',
            'link_convite': '',
            'env_gerado': LIC.gerar_env_instancia(inst, mods, lic),
            'vhost_gerado': AT.bloco_instancia(inst['dominio_base']),
            'script_vps': '',
            'modo_escolhido': '',
        },
    )


@r.post('/instancias/{iid}/atalhos-home')
async def atualizar_atalhos_home(request: Request, iid: int):
    """Atualiza os até 4 botões de acessibilidade da Página Inicial desta instância."""
    g = _exige_gestor(request)
    form_raw = await request.form()
    await W.ler_form(request)
    inst = db.um(db.PLATAFORMA, 'SELECT * FROM instancias WHERE id = %s', (iid,))
    if not inst:
        raise HTTPException(404, 'Instância não encontrada.')
    mods = _modulos_da_instancia(iid)
    mods_totais = set(config.MODULOS_BASICOS) | set(mods)
    atalhos_validos = [a['chave'] for a in resolver_atalhos_home(form_raw.getlist('home_atalhos'), mods_totais)]
    csv = ','.join(atalhos_validos)
    db.exe(db.PLATAFORMA, 'UPDATE instancias SET home_atalhos = %s WHERE id = %s', (csv, iid))
    db.exe(
        db.PLATAFORMA,
        'INSERT INTO log_console (quem, acao) VALUES (%s, %s)',
        (g['nome'], f"Atualizou os 4 botões da Home de {inst['slug']}: {csv}"),
    )
    return W.ir(f'/instancias/{iid}', 'Botões de acessibilidade da Página Inicial atualizados!', request)


def _diagnosticar_ambiente_local(inst: dict) -> dict:
    """Consulta o ambiente atual antes de implantar localmente:
    1. Verifica se já existe sistema/banco criado neste servidor (com contagem de usuários/pedidos);
    2. Detecta conflitos críticos de domínio ou banco com outras instâncias ou com o painel `kura`;
    3. Detecta ambiguidades/convergências de domínios (ex.: subdomínios sobrepostos ou .env local).
    """
    conflitos_criticos: list[str] = []
    ambiguidades: list[str] = []

    dom_base = (inst.get('dominio_base') or '').strip().lower()
    dom_pdv = (inst.get('dominio_pdv') or '').strip().lower()
    dom_adm = (inst.get('dominio_admin') or '').strip().lower()
    meus_doms = {d for d in (dom_base, dom_pdv, dom_adm) if d}

    # 1. Verifica se o banco local já existe no PostgreSQL deste ambiente
    info_db = {'banco_existe': False, 'usuarios_count': 0, 'pedidos_count': 0}
    try:
        info_db = provision.inspecionar_banco_local(inst['banco'])
    except Exception:
        pass

    # 2. Verifica conflito com o domínio do próprio painel central `kura`
    dom_consola = (config.DOMINIO_KURA or '').strip().lower()
    if dom_consola and dom_consola in meus_doms:
        conflitos_criticos.append(
            f"O domínio {dom_consola} coincide com o domínio do painel central kura neste servidor."
        )

    # 3. Consulta outras instâncias cadastradas na plataforma para detectar duplicidade ou convergência
    outras = db.todos(
        db.PLATAFORMA,
        'SELECT id, slug, nome, dominio_base, dominio_pdv, dominio_admin, banco, ativo '
        'FROM instancias WHERE id <> %s',
        (inst['id'],),
    )
    for o in outras:
        o_base = (o.get('dominio_base') or '').strip().lower()
        o_pdv = (o.get('dominio_pdv') or '').strip().lower()
        o_adm = (o.get('dominio_admin') or '').strip().lower()
        outros_doms = {d for d in (o_base, o_pdv, o_adm) if d}

        iguais = sorted(meus_doms & outros_doms)
        if iguais:
            conflitos_criticos.append(
                f"Conflito exato de domínio ({', '.join(iguais)}) já utilizado pela instância "
                f"'{o['nome']}' ({o['slug']})."
            )
        elif dom_base and o_base and (dom_base.endswith('.' + o_base) or o_base.endswith('.' + dom_base)):
            ambiguidades.append(
                f"Convergência de subdomínios detectada: '{dom_base}' compartilha hierarquia DNS "
                f"com '{o_base}' (instância '{o['nome']}'). Verifique o roteamento Nginx/DNS."
            )

        if (o.get('banco') or '').strip().lower() == (inst.get('banco') or '').strip().lower():
            conflitos_criticos.append(
                f"O banco de dados '{inst['banco']}' já está associado à instância '{o['nome']}' ({o['slug']})."
            )

    # 4. Verifica se o .env local já define outra instância padrão usando os mesmos domínios
    env_inst = (config.INSTANCIA or '').strip().lower()
    env_pdv = (config.DOMINIO_PDV or '').strip().lower()
    env_adm = (config.DOMINIO_ADMIN or '').strip().lower()
    if env_inst and env_inst != (inst.get('slug') or '').strip().lower():
        if env_pdv and env_pdv in {dom_pdv, dom_adm}:
            ambiguidades.append(
                f"O domínio '{env_pdv}' também está fixado no .env local para a instância '{env_inst}'."
            )
        if env_adm and env_adm in {dom_pdv, dom_adm}:
            ambiguidades.append(
                f"O domínio '{env_adm}' também está fixado no .env local para a instância '{env_inst}'."
            )

    if config.PAPEL == 'gestao':
        ambiguidades.append(
            "Este servidor está configurado como PAPEL=gestao (apenas painel central kura). "
            "Para clientes em produção, prefira a opção 2 (VPS dedicada)."
        )

    sistema_existente = bool(info_db.get('banco_existe'))
    bloqueado = len(conflitos_criticos) > 0
    precisa_confirmacao = sistema_existente or len(ambiguidades) > 0 or bloqueado

    return {
        'sistema_existente': sistema_existente,
        'banco_existe': sistema_existente,
        'banco': inst['banco'],
        'usuarios_count': int(info_db.get('usuarios_count', 0)),
        'pedidos_count': int(info_db.get('pedidos_count', 0)),
        'conflitos_criticos': conflitos_criticos,
        'ambiguidades': ambiguidades,
        'bloqueado': bloqueado,
        'precisa_confirmacao': precisa_confirmacao,
        'dominios_verificados': [dom_pdv, dom_adm],
    }


@r.get('/instancias/{iid}/verificar-ambiente')
def verificar_ambiente_local(request: Request, iid: int):
    """Retorna diagnóstico JSON do ambiente atual antes da implantação local."""
    _exige_gestor(request)
    inst = db.um(db.PLATAFORMA, 'SELECT * FROM instancias WHERE id = %s', (iid,))
    if not inst:
        raise HTTPException(404, 'Instância não encontrada.')
    return JSONResponse(_diagnosticar_ambiente_local(inst))


@r.post('/instancias/{iid}/implantar-local', response_class=HTMLResponse)
async def implantar_local(request: Request, iid: int):
    """Opção 1: Implanta/atualiza a instância no ambiente atual (PAPEL=tudo),
    exigindo confirmação em modal caso já exista sistema ou convergência de domínios."""
    g = _exige_gestor(request)
    f = await W.ler_form(request)
    inst = db.um(db.PLATAFORMA, 'SELECT * FROM instancias WHERE id = %s', (iid,))
    if not inst:
        raise HTTPException(404, 'Instância não encontrada.')

    mods = _modulos_da_instancia(iid)
    lic = LIC.gerar_licenca(inst['slug'], inst['max_users'], mods)
    diag = _diagnosticar_ambiente_local(inst)
    confirmado = f.get('confirmar_reimplantacao') == '1'

    # Bloqueio rígido em caso de conflito exato de domínio/banco com outra instância ou com o painel kura
    if diag['bloqueado']:
        return W.templates.TemplateResponse(
            request,
            'console/instancia_detalhe.html',
            {
                'request': request,
                'gestor': g,
                'inst': inst,
                'modulos_checklist': MODULOS_CHECKLIST,
                'modulos_selecionados': mods,
                'sucesso': '',
                'erro': 'Implantação bloqueada por conflito crítico de domínio/banco neste ambiente.',
                'diagnostico_modal': diag,
                'link_convite': '',
                'env_gerado': LIC.gerar_env_instancia(inst, mods, lic),
                'vhost_gerado': AT.bloco_instancia(inst['dominio_base']),
                'script_vps': '',
                'modo_escolhido': 'local',
            },
            status_code=409,
        )

    # Se já existe sistema neste ambiente ou há ambiguidade de domínios, exige confirmação explícita
    if diag['precisa_confirmacao'] and not confirmado:
        return W.templates.TemplateResponse(
            request,
            'console/instancia_detalhe.html',
            {
                'request': request,
                'gestor': g,
                'inst': inst,
                'modulos_checklist': MODULOS_CHECKLIST,
                'modulos_selecionados': mods,
                'sucesso': '',
                'erro': '',
                'diagnostico_modal': diag,
                'link_convite': '',
                'env_gerado': LIC.gerar_env_instancia(inst, mods, lic),
                'vhost_gerado': AT.bloco_instancia(inst['dominio_base']),
                'script_vps': '',
                'modo_escolhido': 'local',
            },
        )

    provision.preparar_instancia(inst['banco'])
    acao_txt = (
        f"Reimplantação local confirmada da instância {inst['slug']} ({inst['dominio_pdv']})"
        if diag['sistema_existente']
        else f"Implantação local da instância {inst['slug']} ({inst['dominio_pdv']})"
    )
    db.exe(db.PLATAFORMA, 'INSERT INTO log_console (quem, acao) VALUES (%s, %s)', (g['nome'], acao_txt))

    porta = f":{config.env('APP_PORT', '8000')}" if not config.COOKIE_SEGURO else ''
    esq = 'http' if not config.COOKIE_SEGURO else 'https'
    url_pdv = f"{esq}://{inst['dominio_pdv']}{porta}"
    url_admin = f"{esq}://{inst['dominio_admin']}{porta}"

    return W.templates.TemplateResponse(
        request,
        'console/instancia_detalhe.html',
        {
            'request': request,
            'gestor': g,
            'inst': inst,
            'modulos_checklist': MODULOS_CHECKLIST,
            'modulos_selecionados': mods,
            'sucesso': f"Instância {inst['nome']} implantada no ambiente atual! Acesse PDV: {url_pdv} | Admin: {url_admin}",
            'url_pdv': url_pdv,
            'url_admin': url_admin,
            'link_convite': '',
            'env_gerado': LIC.gerar_env_instancia(inst, mods, lic),
            'vhost_gerado': AT.bloco_instancia(inst['dominio_base']),
            'script_vps': '',
            'modo_escolhido': 'local',
        },
    )


@r.post('/instancias/{iid}/gerar-vps', response_class=HTMLResponse)
async def gerar_vps(request: Request, iid: int):
    """Opção 2: Coleta os dados da VPS dedicada (IP/SSH), confere DNS e gera script autocontido
    herdando automaticamente Suporte e EMAIL_SSL da FGG tech configurados no .env do kura."""
    g = _exige_gestor(request)
    f = await W.ler_form(request)
    inst = db.um(db.PLATAFORMA, 'SELECT * FROM instancias WHERE id = %s', (iid,))
    if not inst:
        raise HTTPException(404, 'Instância não encontrada.')

    vps_ip = f.get('vps_ip', '').strip()
    ssh_user = f.get('ssh_user', 'root').strip() or 'root'
    ssh_port = f.get('ssh_port', '22').strip() or '22'
    if not ssh_port.isdigit():
        ssh_port = '22'

    # Checagem de DNS de pdv.* e admin.* contra o IP da VPS informada
    dns_status = None
    if vps_ip:
        ips_pdv = AT.resolver(inst['dominio_pdv'])
        ips_adm = AT.resolver(inst['dominio_admin'])
        dns_status = {
            'vps_ip': vps_ip,
            'pdv_ok': ips_pdv == [vps_ip],
            'pdv_ips': ips_pdv,
            'admin_ok': ips_adm == [vps_ip],
            'admin_ips': ips_adm,
        }

    mods = _modulos_da_instancia(iid)
    lic = LIC.gerar_licenca(inst['slug'], inst['max_users'], mods)
    env_gerado = LIC.gerar_env_instancia(
        inst,
        mods,
        lic,
        email_ssl=config.env('EMAIL_SSL') or config.SUPORTE_EMAIL,
        suporte_email=config.SUPORTE_EMAIL,
        suporte_whatsapp=config.SUPORTE_WHATSAPP,
        smtp_host=f.get('smtp_host', '') or config.SMTP_HOST,
        smtp_port=f.get('smtp_port', '') or str(config.SMTP_PORT),
        smtp_user=f.get('smtp_user', '') or config.SMTP_USER,
        smtp_password=f.get('smtp_password', '') or config.SMTP_PASSWORD,
        smtp_from=f.get('smtp_from', '') or config.SMTP_FROM,
    )
    repo_url = f.get('repo_url', '').strip() or 'https://github.com/Gabriel-Hasegawa/kura.pdv.git'
    logo_path = _achar_logo_arquivo(inst['slug'])
    script_vps = LIC.gerar_script_vps_dedicada(inst, env_gerado, repo_url=repo_url, logo_path=logo_path)

    if f.get('download') == '1':
        return PlainTextResponse(
            script_vps,
            media_type='text/x-shellscript',
            headers={'Content-Disposition': f'attachment; filename="instalar-{inst["slug"]}.sh"'},
        )

    cmd_ssh = (
        f"ssh -p {ssh_port} {ssh_user}@{vps_ip} 'bash -s' < instalar-{inst['slug']}.sh"
        if vps_ip
        else f"bash instalar-{inst['slug']}.sh"
    )

    return W.templates.TemplateResponse(
        request,
        'console/instancia_detalhe.html',
        {
            'request': request,
            'gestor': g,
            'inst': inst,
            'modulos_checklist': MODULOS_CHECKLIST,
            'modulos_selecionados': mods,
            'sucesso': (
                f"Script pronto para a VPS {vps_ip or '(informe o IP)'}"
                + (' com a logo embutida em Base64!' if logo_path else '!')
            ),
            'link_convite': '',
            'env_gerado': env_gerado,
            'vhost_gerado': AT.bloco_instancia(inst['dominio_base']),
            'script_vps': script_vps,
            'cmd_ssh': cmd_ssh,
            'dns_status': dns_status,
            'vps_ip': vps_ip,
            'ssh_user': ssh_user,
            'ssh_port': ssh_port,
            'modo_escolhido': 'vps',
        },
    )
