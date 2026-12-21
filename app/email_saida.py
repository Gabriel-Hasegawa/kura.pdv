"""Envio de e-mails de saída via SMTP (convites obrigatórios e solicitações de suporte).

Espelhado em portal.gestao/app/email_saida.py.
"""
from __future__ import annotations

import smtplib
from email.message import EmailMessage
from . import config


class NaoConfigurado(RuntimeError):
    pass


# Gancho substituível em testes automatizados (evita envio real durante pytest)
_ENVIADOR_CUSTOM = None


def enviar(destinatario: str, assunto: str, texto: str, html: str | None = None) -> None:
    if _ENVIADOR_CUSTOM is not None:
        _ENVIADOR_CUSTOM(destinatario, assunto, texto, html)
        return
    if not config.SMTP_HOST:
        raise NaoConfigurado('SMTP_HOST não configurado no .env.')
    msg = EmailMessage()
    msg['Subject'] = assunto
    msg['From'] = config.SMTP_FROM
    msg['To'] = destinatario
    msg.set_content(texto)
    if html:
        msg.add_alternative(html, subtype='html')
    with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20) as s:
        if config.SMTP_TLS:
            s.starttls()
        if config.SMTP_USER and config.SMTP_PASSWORD:
            s.login(config.SMTP_USER, config.SMTP_PASSWORD)
        s.send_message(msg)
