"""Testes de isolamento físico e em tempo de execução do painel `kura` fora da VPS do cliente."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_papel_no_nao_registra_rotas_do_painel_kura():
    """Em PAPEL=no (VPS do cliente), nenhuma rota `/_k` pode existir no app FastAPI,
    mesmo que `console_kura` não exista no disco/container."""
    env = os.environ.copy()
    env['PAPEL'] = 'no'
    env['COOKIE_SEGURO'] = '0'
    env['SECRET_KEY'] = 'teste-isolamento-kura-chave-secreta-32bytes'
    codigo = (
        "import sys; "
        "sys.modules['app.console_kura'] = None; "
        "import app.main as m; "
        "rotas_k = [r.path for r in m.app.routes if getattr(r, 'path', '').startswith('/_k')]; "
        "assert rotas_k == [], f'Rotas /_k vazaram em PAPEL=no: {rotas_k}'; "
        "rotas_pdv = [r.path for r in m.app.routes if getattr(r, 'path', '').startswith('/_pdv')]; "
        "rotas_adm = [r.path for r in m.app.routes if getattr(r, 'path', '').startswith('/_admin')]; "
        "assert len(rotas_pdv) > 0 and len(rotas_adm) > 0; "
        "print('OK_ISOLAMENTO_NO')"
    )
    res = subprocess.run(
        [sys.executable, '-c', codigo],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Falha ao subir app em PAPEL=no:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
    assert 'OK_ISOLAMENTO_NO' in res.stdout


def test_dockerfile_e_compose_no_usam_target_cliente_sem_arquivos_kura():
    """Dockerfile deve ter target `cliente` removendo console_kura/ativacao/templates/console/001_plataforma.sql,
    e o compose da VPS do cliente deve apontar para target: cliente."""
    df = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
    assert 'AS cliente' in df
    assert 'AS gestao' in df
    for proibido in (
        '/srv/app/console_kura.py',
        '/srv/app/ativacao.py',
        '/srv/app/templates/console',
        '/srv/app/migrations/001_plataforma.sql',
    ):
        assert proibido in df

    comp_no = (ROOT / 'deploy' / 'no' / 'docker-compose.no.yml').read_text(encoding='utf-8')
    assert comp_no.count('target: cliente') >= 2


def test_script_vps_e_instalador_nao_deixam_kura_nem_git_na_vps_do_cliente():
    """Script gerado para VPS dedicada e instalar.sh devem remover .git e arquivos do kura."""
    os.environ['COOKIE_SEGURO'] = '0'
    from app import licenca as LIC

    inst = {
        'slug': 'cliente-alpha',
        'nome': 'Cliente Alpha',
        'dominio_base': 'alpha.com.br',
        'dominio_pdv': 'pdv.alpha.com.br',
        'dominio_admin': 'admin.alpha.com.br',
        'banco': 'kura_cliente_alpha',
        'max_users': 3,
        'logo_url': '/static/img/logo-padrao.svg',
        'cor_primaria': '#0F2C59',
        'cor_secundaria': '#2563EB',
        'fonte': 'Inter',
        'navbar_posicao': 'left',
    }
    lic = LIC.gerar_licenca(inst['slug'], inst['max_users'], ['contas'])
    env_txt = LIC.gerar_env_instancia(inst, ['contas'], lic)
    script = LIC.gerar_script_vps_dedicada(inst, env_txt)

    assert 'PAPEL=no' in env_txt
    assert 'git clone --depth 1' in script
    assert '$TMP_REPO/.git' in script
    assert '$TMP_REPO/app/console_kura.py' in script
    assert '$TMP_REPO/app/templates/console' in script
    assert '$TMP_REPO/app/migrations/001_plataforma.sql' in script

    instalar = (ROOT / 'deploy' / 'no' / 'instalar.sh').read_text(encoding='utf-8')
    assert 'app/console_kura.py' in instalar
    assert 'app/templates/console' in instalar
    assert 'app.ativacao' not in instalar
