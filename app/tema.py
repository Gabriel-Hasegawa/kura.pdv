"""Motor de Tema Dinâmico do kura (via variáveis de ambiente, imutável na VPS).

Espelhado no sistema de tokens/mistura de cores de portal.gestao/app/web.py,
expandido com:
  - 2 cores base (primária e secundária) + cálculo automático de contraste WCAG 2.1
  - Seletor de fontes pré-definidas (cada fonte renderizada com ela mesma no painel kura)
  - Posição imutável da Navbar: 'top' | 'left' | 'right'
  - Logo da empresa
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from . import config

HEX_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')

# Fontes pré-definidas para o seletor do kura (chave -> css_family, google_fonts_query)
FONTES_DISPONIVEIS: dict[str, dict[str, str]] = {
    'Inter': {
        'label': 'Inter',
        'css': "'Inter', system-ui, -apple-system, sans-serif",
        'google': 'Inter:wght@400;500;600;700;800',
    },
    'Roboto': {
        'label': 'Roboto',
        'css': "'Roboto', system-ui, -apple-system, sans-serif",
        'google': 'Roboto:wght@400;500;700',
    },
    'Public Sans': {
        'label': 'Public Sans',
        'css': "'Public Sans', system-ui, -apple-system, sans-serif",
        'google': 'Public+Sans:wght@400;500;600;700;800',
    },
    'Plus Jakarta Sans': {
        'label': 'Plus Jakarta Sans',
        'css': "'Plus Jakarta Sans', system-ui, -apple-system, sans-serif",
        'google': 'Plus+Jakarta+Sans:wght@400;500;600;700;800',
    },
    'Poppins': {
        'label': 'Poppins',
        'css': "'Poppins', system-ui, -apple-system, sans-serif",
        'google': 'Poppins:wght@400;500;600;700',
    },
    'Open Sans': {
        'label': 'Open Sans',
        'css': "'Open Sans', system-ui, -apple-system, sans-serif",
        'google': 'Open+Sans:wght@400;600;700',
    },
    'Lato': {
        'label': 'Lato',
        'css': "'Lato', system-ui, -apple-system, sans-serif",
        'google': 'Lato:wght@400;700',
    },
    'Arial': {
        'label': 'Arial',
        'css': "Arial, Helvetica, sans-serif",
        'google': '',
    },
}

NAVBAR_POSICOES = ('top', 'left', 'right')


def _normalizar_hex(cor: str, padrao: str) -> str:
    c = (cor or '').strip()
    if not c.startswith('#'):
        c = '#' + c
    return c.upper() if HEX_RE.match(c) else padrao


def _rgb(hex_cor: str) -> tuple[int, int, int]:
    h = hex_cor.lstrip('#')
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def mistura(cor: str, outra: str, peso: float) -> str:
    """Mistura duas cores #RRGGBB (reaproveitado de portal.gestao/app/web.py)."""
    a, b = _rgb(cor), _rgb(outra)
    return '#%02X%02X%02X' % tuple(round(x + (y - x) * peso) for x, y in zip(a, b))


def _luminancia_relativa(hex_cor: str) -> float:
    """Luminância relativa WCAG 2.1 (0.0 = preto, 1.0 = branco)."""
    def canal(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = _rgb(hex_cor)
    return 0.2126 * canal(r) + 0.7152 * canal(g) + 0.0722 * canal(b)


def cor_texto_contraste(fundo_hex: str) -> str:
    """Retorna '#FFFFFF' ou '#0F172A' escolhendo o maior contraste WCAG contra fundo_hex."""
    lum_fundo = _luminancia_relativa(fundo_hex)
    contraste_branco = (1.0 + 0.05) / (lum_fundo + 0.05)
    contraste_escuro = (lum_fundo + 0.05) / (_luminancia_relativa('#0F172A') + 0.05)
    return '#FFFFFF' if contraste_branco >= contraste_escuro else '#0F172A'


@dataclass(frozen=True)
class TemaConfig:
    empresa_nome: str
    logo_url: str
    cor_primaria: str
    cor_primaria_escura: str
    cor_primaria_clara: str
    texto_sobre_primaria: str
    cor_secundaria: str
    cor_secundaria_escura: str
    cor_secundaria_clara: str
    texto_sobre_secundaria: str
    travado_bg: str
    travado_borda: str
    travado_texto: str
    fonte_nome: str
    fonte_css: str
    google_fonts_url: str
    navbar_posicao: str  # 'top' | 'left' | 'right'

    def css_variables(self) -> str:
        """Gera bloco :root para injeção inline no <head> dos templates Jinja2."""
        return (
            ':root{'
            f'--kura-primaria:{self.cor_primaria};'
            f'--kura-primaria-escura:{self.cor_primaria_escura};'
            f'--kura-primaria-clara:{self.cor_primaria_clara};'
            f'--kura-texto-primaria:{self.texto_sobre_primaria};'
            f'--kura-secundaria:{self.cor_secundaria};'
            f'--kura-secundaria-escura:{self.cor_secundaria_escura};'
            f'--kura-secundaria-clara:{self.cor_secundaria_clara};'
            f'--kura-texto-secundaria:{self.texto_sobre_secundaria};'
            f'--kura-travado-bg:{self.travado_bg};'
            f'--kura-travado-borda:{self.travado_borda};'
            f'--kura-travado-texto:{self.travado_texto};'
            f'--kura-fonte:{self.fonte_css};'
            '}'
        )


def carregar_tema(
    *,
    empresa_nome: str | None = None,
    logo_url: str | None = None,
    cor_primaria: str | None = None,
    cor_secundaria: str | None = None,
    fonte: str | None = None,
    navbar_posicao: str | None = None,
) -> TemaConfig:
    """Constrói o tema a partir das variáveis de ambiente (ou parâmetros explícitos no painel kura)."""
    p = _normalizar_hex(cor_primaria or config.TEMA_COR_PRIMARIA, '#0F2C59')
    s = _normalizar_hex(cor_secundaria or config.TEMA_COR_SECUNDARIA, '#2563EB')

    fonte_chave = fonte if fonte in FONTES_DISPONIVEIS else (
        config.TEMA_FONTE if config.TEMA_FONTE in FONTES_DISPONIVEIS else 'Inter'
    )
    fonte_info = FONTES_DISPONIVEIS[fonte_chave]
    google_url = (
        f"https://fonts.googleapis.com/css2?family={fonte_info['google']}&display=swap"
        if fonte_info['google']
        else ''
    )

    nav = (navbar_posicao or config.TEMA_NAVBAR_POSICAO).lower()
    if nav not in NAVBAR_POSICOES:
        nav = 'left'

    return TemaConfig(
        empresa_nome=(empresa_nome or config.TEMA_EMPRESA_NOME).strip() or 'kura',
        logo_url=(logo_url or config.TEMA_LOGO_URL).strip(),
        cor_primaria=p,
        cor_primaria_escura=mistura(p, '#000000', 0.25),
        cor_primaria_clara=mistura(p, '#FFFFFF', 0.90),
        texto_sobre_primaria=cor_texto_contraste(p),
        cor_secundaria=s,
        cor_secundaria_escura=mistura(s, '#000000', 0.20),
        cor_secundaria_clara=mistura(s, '#FFFFFF', 0.88),
        texto_sobre_secundaria=cor_texto_contraste(s),
        travado_bg=mistura(p, '#FFFFFF', 0.78),
        travado_borda=mistura(p, '#FFFFFF', 0.55),
        travado_texto=mistura(p, '#0F172A', 0.45),
        fonte_nome=fonte_chave,
        fonte_css=fonte_info['css'],
        google_fonts_url=google_url,
        navbar_posicao=nav,
    )


def google_fonts_preview_url() -> str:
    """URL única do Google Fonts para renderizar cada fonte do seletor do kura com ela própria."""
    familias = [f"family={v['google']}" for v in FONTES_DISPONIVEIS.values() if v['google']]
    return 'https://fonts.googleapis.com/css2?' + '&'.join(familias) + '&display=swap'
