"""Autenticação, 2FA obrigatório (TOTP), códigos de recuperação e onboarding de segurança.

Reaproveitado literalmente de portal.gestao/app/acesso.py, com:
  - Whitelist estrita de tabelas e psycopg.sql.Identifier (zero risco de SQL Injection)
  - Regra de bloqueio: onboarding_completed = FALSE impede acesso a pdv.* e admin.*
  - Verificação de TOTP de SUPER_ADMIN para aprovação de exclusões por OPERATOR
"""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta, timezone
from psycopg import sql
from psycopg.types.json import Jsonb
from . import config, db
from .security import (
    cifrar,
    codigos_recuperacao,
    confere_senha,
    confere_totp,
    decifrar,
    hash_senha,
    novo_segredo_totp,
    otpauth,
    qr_svg,
    usar_recuperacao,
    validar_senha_forte,
)

TABELAS_CONTA = {
    'usuario': 'users',
    'gestor': 'gestores',
}


class Conta:
    """Abstração de conta autenticável: 'usuario' (instância) ou 'gestor' (painel central kura)."""

    def __init__(self, request, tipo: str):
        if tipo not in TABELAS_CONTA:
            raise ValueError(f'Tipo de conta inválido: {tipo!r}')
        self.tipo = tipo
        self.tabela = TABELAS_CONTA[tipo]
        self.tabela_id = sql.Identifier(self.tabela)
        if tipo == 'usuario':
            inst = getattr(request.state, 'instancia', None)
            self.banco = inst['banco'] if inst else db.INSTANCIA_PADRAO
            self.chave_sessao = 'u'
            self.emissor = f"kura — {inst['nome']}" if inst else f"kura — {config.TEMA_EMPRESA_NOME}"
            self.slug = inst['slug'] if inst else (config.INSTANCIA or 'padrao')
        else:
            self.banco = db.PLATAFORMA
            self.chave_sessao = 'gestor'
            self.emissor = 'kura — Painel Central'
            self.slug = 'kura'

    def por_id(self, uid: int):
        q = sql.SQL('SELECT * FROM {} WHERE id = %s').format(self.tabela_id)
        return db.um(self.banco, q, (uid,))

    def por_email(self, email: str):
        q = sql.SQL('SELECT * FROM {} WHERE lower(email) = lower(%s)').format(self.tabela_id)
        return db.um(self.banco, q, ((email or '').strip(),))


def _chave_origem(request, c: Conta) -> str:
    raw = f"{c.tipo}|{c.slug}|{config.ip_cliente(request)}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def origem_bloqueada(request, c: Conta) -> bool:
    """Bloqueia origem após 3x o limite de falhas na janela LOGIN_BLOQUEIO_MIN.
    Usa c.banco (banco da própria instância para 'usuario'), garantindo 100% autonomia sem o painel kura."""
    try:
        r = db.um(
            c.banco,
            'SELECT count(*) AS n FROM login_tentativas '
            'WHERE chave = %s AND NOT ok AND quando > NOW() - make_interval(mins => %s)',
            (_chave_origem(request, c), config.LOGIN_BLOQUEIO_MIN),
        )
        return bool(r and r['n'] >= config.LOGIN_MAX_FALHAS * 3)
    except Exception:
        return False


def registrar_tentativa(request, c: Conta, conta: dict | None, ok: bool):
    try:
        db.exe(
            c.banco,
            'INSERT INTO login_tentativas (chave, ok) VALUES (%s, %s)',
            (_chave_origem(request, c), ok),
        )
    except Exception:
        pass
    if not conta:
        return None

    col_falhas = sql.Identifier('failed_login_attempts' if c.tipo == 'usuario' else 'falhas')
    col_bloq = sql.Identifier('locked_until' if c.tipo == 'usuario' else 'bloqueado_ate')

    if ok:
        q = sql.SQL('UPDATE {} SET {} = 0, {} = NULL WHERE id = %s').format(c.tabela_id, col_falhas, col_bloq)
        db.exe(c.banco, q, (conta['id'],))
        return None

    q = sql.SQL('UPDATE {} SET {} = {} + 1 WHERE id = %s RETURNING {} AS falhas').format(
        c.tabela_id, col_falhas, col_falhas, col_falhas
    )
    r = db.exe(c.banco, q, (conta['id'],))
    if r and r['falhas'] >= config.LOGIN_MAX_FALHAS:
        ate = datetime.now(timezone.utc) + timedelta(minutes=config.LOGIN_BLOQUEIO_MIN)
        q2 = sql.SQL('UPDATE {} SET {} = 0, {} = %s WHERE id = %s').format(c.tabela_id, col_falhas, col_bloq)
        db.exe(c.banco, q2, (ate, conta['id']))
        return ate
    return None


def _bloqueada(conta: dict | None, tipo: str):
    if not conta:
        return None
    ate = conta.get('locked_until' if tipo == 'usuario' else 'bloqueado_ate')
    if ate and ate.tzinfo is None:
        ate = ate.replace(tzinfo=timezone.utc)
    return ate if (ate and ate > datetime.now(timezone.utc)) else None


def msg_bloqueio(ate: datetime) -> str:
    return f"Acesso bloqueado temporariamente por excesso de tentativas. Tente após {ate.astimezone().strftime('%H:%M')}."


def verificar_senha(request, c: Conta, email: str, senha: str) -> tuple[dict | None, str | None]:
    """Primeira etapa do login: valida e-mail e senha sem vazar existência da conta."""
    if origem_bloqueada(request, c):
        return None, 'Muitas tentativas a partir desta conexão. Aguarde alguns minutos.'
    conta = c.por_email(email)
    ate = _bloqueada(conta, c.tipo)
    if ate:
        return None, msg_bloqueio(ate)

    if c.tipo == 'usuario':
        ativa = bool(conta and conta.get('is_active'))
        senha_hash = conta.get('password_hash') if conta else None
    else:
        ativa = bool(conta and conta.get('ativo'))
        senha_hash = conta.get('senha_hash') if conta else None

    if not (conta and ativa and confere_senha(senha or '', senha_hash)):
        novo_ate = registrar_tentativa(request, c, conta, False)
        return None, (msg_bloqueio(novo_ate) if novo_ate else 'E-mail ou senha incorretos, ou acesso inativo.')
    return conta, None


def iniciar_segundo_fator(request, c: Conta, conta: dict) -> None:
    request.session.pop(c.chave_sessao, None)
    request.session['pre'] = {
        'tipo': c.tipo,
        'id': conta['id'],
        'quando': time.time(),
        'slug': c.slug,
    }


def pre_conta(request, c: Conta) -> dict | None:
    p = request.session.get('pre')
    if not p or p.get('tipo') != c.tipo or time.time() - p.get('quando', 0) > 600:
        return None
    if p.get('slug') != c.slug:
        return None
    return c.por_id(p['id'])


def preparar_cadastro_2fa(request, c: Conta, conta: dict) -> dict[str, str]:
    """Gera segredo TOTP (guardado cifrado na sessão até confirmação) + QR Code SVG."""
    s = request.session.get('totp_novo')
    seg = decifrar(s) if s else novo_segredo_totp()
    request.session['totp_novo'] = cifrar(seg)
    uri = otpauth(seg, conta['email'], c.emissor)
    return {
        'segredo': ' '.join(seg[i:i + 4] for i in range(0, len(seg), 4)),
        'qr': qr_svg(uri),
    }


def confirmar_cadastro_2fa(request, c: Conta, conta: dict, codigo: str) -> list[str] | None:
    """Confirma o código TOTP, grava segredo cifrado + hashes de recuperação e conclui onboarding."""
    seg = decifrar(request.session.get('totp_novo', ''))
    if not seg or not confere_totp(seg, codigo):
        return None
    cods, hashes = codigos_recuperacao(10)
    if c.tipo == 'usuario':
        db.exe(
            c.banco,
            'UPDATE users SET totp_secret = %s, totp_enabled = TRUE, '
            'recovery_codes_hashes = %s, onboarding_completed = TRUE WHERE id = %s',
            (cifrar(seg), Jsonb(hashes), conta['id']),
        )
    else:
        db.exe(
            c.banco,
            'UPDATE gestores SET totp_segredo = %s, totp_ativo = TRUE, recuperacao = %s WHERE id = %s',
            (cifrar(seg), Jsonb(hashes), conta['id']),
        )
    request.session.pop('totp_novo', None)
    return cods


def conferir_segundo_fator(request, c: Conta, conta: dict, codigo: str, recuperacao: str = '') -> tuple[bool, str]:
    """Valida código TOTP (6 dígitos) ou código de recuperação de uso único."""
    if c.tipo == 'usuario':
        seg_cifrado = conta.get('totp_secret') or ''
        hashes = conta.get('recovery_codes_hashes') or []
        col_rec = sql.Identifier('recovery_codes_hashes')
    else:
        seg_cifrado = conta.get('totp_segredo') or ''
        hashes = conta.get('recuperacao') or []
        col_rec = sql.Identifier('recuperacao')

    if recuperacao:
        resto = usar_recuperacao(recuperacao, hashes)
        if resto is None:
            return False, 'Código de recuperação inválido ou já utilizado.'
        q = sql.SQL('UPDATE {} SET {} = %s WHERE id = %s').format(c.tabela_id, col_rec)
        db.exe(c.banco, q, (Jsonb(resto), conta['id']))
        aviso = f'Código de recuperação aceito. Restam {len(resto)} código(s).'
        if len(resto) < 3:
            aviso += ' Recomenda-se reconfigurar o autenticador para gerar novos códigos.'
        return True, aviso

    if seg_cifrado and confere_totp(decifrar(seg_cifrado), codigo):
        return True, ''
    return False, 'Código do autenticador incorreto.'


def validar_totp_super_admin(banco: str, super_admin_id: int, codigo_totp: str) -> tuple[dict | None, str | None]:
    """Valida o código 2FA de um SUPER_ADMIN ativo para autorizar exclusão ou redefinição de senha."""
    sa = db.um(
        banco,
        "SELECT id, name, email, role, totp_secret, totp_enabled, onboarding_completed, is_active "
        "FROM users WHERE id = %s AND role = 'SUPER_ADMIN' AND is_active = TRUE",
        (super_admin_id,),
    )
    if not sa or not sa.get('totp_enabled') or not sa.get('onboarding_completed'):
        return None, 'Super Admin inválido ou sem 2FA ativo.'
    if not confere_totp(decifrar(sa['totp_secret']), codigo_totp):
        return None, 'Código 2FA do Super Admin incorreto.'
    return sa, None


def validar_totp_gestor(gestor_id: int, codigo_totp: str) -> tuple[dict | None, str | None]:
    """Valida o código 2FA de um gestor ativo do painel central kura."""
    g = db.um(
        db.PLATAFORMA,
        'SELECT id, nome, email, totp_segredo, totp_ativo, ativo '
        'FROM gestores WHERE id = %s AND ativo = TRUE',
        (gestor_id,),
    )
    if not g or not g.get('totp_ativo') or not g.get('totp_segredo'):
        return None, 'Gestor inválido ou sem autenticador 2FA configurado.'
    if not confere_totp(decifrar(g['totp_segredo']), codigo_totp):
        return None, 'Código 2FA do gestor incorreto.'
    return g, None


def listar_aprovadores_2fa(c: Conta) -> list[dict]:
    """Lista os SUPER_ADMIN (instância) ou gestores (kura) com 2FA ativo aptos a aprovar troca de senha."""
    if c.tipo == 'usuario':
        return db.todos(
            c.banco,
            "SELECT id, name AS nome, email FROM users "
            "WHERE role = 'SUPER_ADMIN' AND is_active = TRUE "
            "AND totp_enabled = TRUE AND onboarding_completed = TRUE ORDER BY name",
        )
    return db.todos(
        db.PLATAFORMA,
        'SELECT id, nome, email FROM gestores '
        'WHERE ativo = TRUE AND totp_ativo = TRUE ORDER BY nome',
    )


def redefinir_senha_por_recuperacao(
    request, c: Conta, email: str, codigo_recuperacao: str, nova_senha: str
) -> tuple[dict | None, int, str | None]:
    """Redefine a senha consumindo 1 código de recuperação de uso único (desvinculado imediatamente)."""
    if origem_bloqueada(request, c):
        return None, 0, 'Muitas tentativas a partir desta conexão. Aguarde alguns minutos.'
    erro_forca = validar_senha_forte(nova_senha)
    if erro_forca:
        return None, 0, erro_forca

    conta = c.por_email(email)
    ate = _bloqueada(conta, c.tipo)
    if ate:
        return None, 0, msg_bloqueio(ate)

    ativa = bool(conta and (conta.get('is_active') if c.tipo == 'usuario' else conta.get('ativo')))
    if not conta or not ativa:
        registrar_tentativa(request, c, conta, False)
        return None, 0, 'E-mail ou código de recuperação inválido.'

    hashes = (conta.get('recovery_codes_hashes') if c.tipo == 'usuario' else conta.get('recuperacao')) or []
    resto = usar_recuperacao(codigo_recuperacao, hashes)
    if resto is None:
        novo_ate = registrar_tentativa(request, c, conta, False)
        return None, 0, (msg_bloqueio(novo_ate) if novo_ate else 'Código de recuperação inválido ou já utilizado.')

    novo_hash = hash_senha(nova_senha)
    if c.tipo == 'usuario':
        db.exe(
            c.banco,
            'UPDATE users SET password_hash = %s, recovery_codes_hashes = %s, '
            'failed_login_attempts = 0, locked_until = NULL WHERE id = %s',
            (novo_hash, Jsonb(resto), conta['id']),
        )
    else:
        db.exe(
            c.banco,
            'UPDATE gestores SET senha_hash = %s, recuperacao = %s, '
            'falhas = 0, bloqueado_ate = NULL WHERE id = %s',
            (novo_hash, Jsonb(resto), conta['id']),
        )
    registrar_tentativa(request, c, conta, True)
    return conta, len(resto), None


def redefinir_senha_por_2fa_aprovador(
    request, c: Conta, email: str, aprovador_id: int, codigo_totp: str, nova_senha: str
) -> tuple[dict | None, dict | None, str | None]:
    """Redefine a senha mediante autorização 2FA (TOTP) de um SUPER_ADMIN (ou gestor no kura)."""
    if origem_bloqueada(request, c):
        return None, None, 'Muitas tentativas a partir desta conexão. Aguarde alguns minutos.'
    erro_forca = validar_senha_forte(nova_senha)
    if erro_forca:
        return None, None, erro_forca

    conta = c.por_email(email)
    ativa = bool(conta and (conta.get('is_active') if c.tipo == 'usuario' else conta.get('ativo')))
    if not conta or not ativa:
        registrar_tentativa(request, c, conta, False)
        return None, None, 'Usuário não encontrado ou inativo.'

    if c.tipo == 'usuario':
        aprovador, erro_2fa = validar_totp_super_admin(c.banco, aprovador_id, codigo_totp)
    else:
        aprovador, erro_2fa = validar_totp_gestor(aprovador_id, codigo_totp)

    if erro_2fa or not aprovador:
        novo_ate = registrar_tentativa(request, c, conta, False)
        return None, None, (msg_bloqueio(novo_ate) if novo_ate else (erro_2fa or 'Código 2FA inválido.'))

    novo_hash = hash_senha(nova_senha)
    if c.tipo == 'usuario':
        db.exe(
            c.banco,
            'UPDATE users SET password_hash = %s, failed_login_attempts = 0, locked_until = NULL WHERE id = %s',
            (novo_hash, conta['id']),
        )
    else:
        db.exe(
            c.banco,
            'UPDATE gestores SET senha_hash = %s, falhas = 0, bloqueado_ate = NULL WHERE id = %s',
            (novo_hash, conta['id']),
        )
    registrar_tentativa(request, c, conta, True)
    return conta, aprovador, None


def concluir_login(request, c: Conta, conta: dict) -> None:
    """Estabelece a sessão autenticada (somente após 2FA + onboarding concluídos)."""
    request.session.pop('pre', None)
    registrar_tentativa(request, c, conta, True)
    if c.tipo == 'usuario':
        if not conta.get('onboarding_completed') or not conta.get('totp_enabled'):
            raise PermissionError('Onboarding de segurança (senha + 2FA + códigos de recuperação) incompleto.')
        request.session['u'] = {
            'id': conta['id'],
            'name': conta['name'],
            'email': conta['email'],
            'role': conta['role'],
            'slug': c.slug,
            'onboarding_completed': True,
        }
        db.exe(c.banco, 'UPDATE users SET last_login_at = NOW() WHERE id = %s', (conta['id'],))
    else:
        request.session['gestor'] = {
            'id': conta['id'],
            'nome': conta['nome'],
            'email': conta['email'],
        }
    request.session['ultimo'] = time.time()


def sessao_expirada(request) -> bool:
    u = request.session.get('ultimo')
    if u and time.time() - u > config.SESSAO_INATIVIDADE_MIN * 60:
        for k in ('u', 'gestor', 'pre', 'ultimo', 'totp_novo'):
            request.session.pop(k, None)
        return True
    request.session['ultimo'] = time.time()
    return False
