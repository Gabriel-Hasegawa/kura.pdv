"""Criptografia, senhas (scrypt), TOTP (RFC 6238), códigos de recuperação e HMAC de licença.

Reaproveitado literalmente de portal.gestao/app/security.py, adaptado ao ecossistema kura.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import struct
import time
from urllib.parse import quote


def hash_senha(senha: str) -> str:
    sal = os.urandom(16)
    h = hashlib.scrypt(senha.encode('utf-8'), salt=sal, n=2**14, r=8, p=1, dklen=32)
    return 'scrypt$' + base64.b64encode(sal).decode() + '$' + base64.b64encode(h).decode()


def confere_senha(senha: str, guardado: str | None) -> bool:
    if not guardado or not guardado.startswith('scrypt$'):
        return False
    partes = guardado.split('$')
    if len(partes) != 3:
        return False
    _, s, h = partes
    try:
        calc = hashlib.scrypt(
            senha.encode('utf-8'),
            salt=base64.b64decode(s),
            n=2**14,
            r=8,
            p=1,
            dklen=32,
        )
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:
        return False


def validar_senha_forte(senha: str) -> str | None:
    """Valida requisitos mínimos de senha forte no onboarding. Retorna mensagem de erro ou None se válida."""
    if not senha or len(senha) < 8:
        return 'A senha deve ter pelo menos 8 caracteres.'
    if not re.search(r'[A-Z]', senha):
        return 'A senha deve conter ao menos uma letra maiúscula.'
    if not re.search(r'[a-z]', senha):
        return 'A senha deve conter ao menos uma letra minúscula.'
    if not re.search(r'[0-9]', senha):
        return 'A senha deve conter ao menos um número.'
    if not re.search(r'[^A-Za-z0-9]', senha):
        return 'A senha deve conter ao menos um caractere especial (ex.: !@#$%).'
    return None


def token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


def mascara_ip(ip: str) -> str:
    p = (ip or '').split('.')
    return f'{p[0]}.***.***.{p[3]}' if len(p) == 4 else '***'


# ---------- Segundo fator (TOTP, RFC 6238) e códigos de recuperação ----------

def novo_segredo_totp() -> str:
    return base64.b32encode(os.urandom(20)).decode().rstrip('=')


def totp(segredo: str, t: float | None = None, passo: int = 30, digitos: int = 6) -> str:
    chave = base64.b32decode(segredo + '=' * (-len(segredo) % 8))
    contador = int((t if t is not None else time.time()) // passo)
    h = hmac.new(chave, struct.pack('>Q', contador), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return str((struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 10**digitos).zfill(digitos)


def confere_totp(segredo: str, codigo: str, janela: int = 1) -> bool:
    codigo = ''.join(c for c in (codigo or '') if c.isdigit())
    if len(codigo) != 6 or not segredo:
        return False
    agora = time.time()
    return any(hmac.compare_digest(totp(segredo, agora + d * 30), codigo) for d in range(-janela, janela + 1))


def _fernet():
    from cryptography.fernet import Fernet
    from . import config
    chave = config.TOTP_CHAVE or base64.urlsafe_b64encode(
        hashlib.sha256(('totp|' + config.SECRET_KEY).encode('utf-8')).digest()
    ).decode()
    return Fernet(chave.encode('utf-8'))


def cifrar(texto: str) -> str:
    return _fernet().encrypt(texto.encode('utf-8')).decode('utf-8')


def decifrar(texto: str) -> str:
    return _fernet().decrypt(texto.encode('utf-8')).decode('utf-8') if texto else ''


def _hash_recuperacao(codigo: str) -> str:
    from . import config
    normalizado = codigo.replace('-', '').replace(' ', '').upper()
    return hmac.new(
        config.SECRET_KEY.encode('utf-8'),
        ('rec|' + normalizado).encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()


def codigos_recuperacao(n: int = 10) -> tuple[list[str], list[str]]:
    """Devolve (códigos em claro para exibir UMA vez, hashes para salvar no banco)."""
    cods = ['-'.join(secrets.token_hex(2).upper() for _ in range(3)) for _ in range(n)]
    return cods, [_hash_recuperacao(c) for c in cods]


def usar_recuperacao(codigo: str, hashes: list[str]) -> list[str] | None:
    """Se o código for válido, devolve a lista sem ele (uso único); senão None."""
    if not codigo or not hashes:
        return None
    alvo = _hash_recuperacao(codigo)
    encontrado = False
    restantes: list[str] = []
    for item in hashes:
        if not encontrado and hmac.compare_digest(str(item), alvo):
            encontrado = True
        else:
            restantes.append(item)
    return restantes if encontrado else None


def hash_token_convite(tok: str) -> str:
    return hashlib.sha256(('convite|' + (tok or '')).encode('utf-8')).hexdigest()


def limpar_cpf(cpf: str) -> str:
    d = ''.join(c for c in (cpf or '') if c.isdigit())
    if len(d) != 11:
        raise ValueError('CPF deve conter 11 dígitos.')
    return f'{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}'


def otpauth(segredo: str, conta: str, emissor: str) -> str:
    return (
        f'otpauth://totp/{quote(emissor)}:{quote(conta)}'
        f'?secret={segredo}&issuer={quote(emissor)}&algorithm=SHA1&digits=6&period=30'
    )


def qr_svg(texto: str) -> str:
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(texto, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    return img.to_string(encoding='unicode')


# ---------- Assinatura HMAC de licença (max_users + módulos + instância) ----------

def assinar_licenca_env(instancia: str, max_users: int, modulos: list[str] | frozenset[str]) -> str:
    from . import config
    payload = f"{instancia}|{int(max_users)}|{','.join(sorted(modulos))}"
    return hmac.new(
        config.LICENCA_HMAC_CHAVE.encode('utf-8'),
        payload.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()


def verificar_licenca_env(instancia: str, max_users: int, modulos: list[str] | frozenset[str], assinatura: str) -> bool:
    if not assinatura:
        return False
    esperada = assinar_licenca_env(instancia, max_users, modulos)
    return hmac.compare_digest(esperada, assinatura.strip())
