"""Catálogo de módulos do kura e matriz de permissões (RBAC).

Espelhado em portal.gestao/app/catalogo.py.
"""
from __future__ import annotations

# (chave, nome, rota_pdv, oferta ['obr'|'opc'|'travado'], resumo, funcionalidades)
MODULOS = [
    (
        'clientes',
        'Clientes',
        '/clientes',
        'obr',
        'Cadastro completo de clientes PF e PJ com registro padrão "Consumidor Final" protegido.',
        [
            'Cadastro de Pessoa Física (PF) e Pessoa Jurídica (PJ)',
            'Cliente padrão "Consumidor Final" inicializado automaticamente e protegido contra exclusão',
            'Filtros por código, nome e data',
        ],
    ),
    (
        'pedidos_venda',
        'Pedidos de Venda',
        '/pedidos',
        'obr',
        'Coração comercial do sistema com lançamentos independentes de estoque e contas.',
        [
            'Controle completo de pedidos (Aberto, Finalizado, Cancelado)',
            'Lançamento independente de Contas e Estoque',
            'Cancelamento com rollback automático de estoque e financeiro',
            'Reabertura de pedidos finalizados ou cancelados',
        ],
    ),
    (
        'produtos_estoque',
        'Produtos / Estoque',
        '/itens',
        'opc',
        'Catálogo unificado de Produtos e Serviços com controle de movimentação de estoque.',
        [
            'Cadastro unificado de Produtos (com estoque) e Serviços (sem estoque físico)',
            'Campos fiscais preparados (NCM, CEST, CFOP, Origem, LC 116, CNAE, ISS) com alerta preventivo',
            'Histórico completo de entradas, saídas e estornos por data',
        ],
    ),
    (
        'proposta_comercial',
        'Proposta Comercial',
        '/propostas',
        'opc',
        'Orçamentos detalhados com descrição pública e interna sem movimentar estoque ou contas.',
        [
            'Descrição pública (para o cliente) e descrição interna (privada para a equipe)',
            'Grade sincronizada de itens, totais simplificados e simulação de pagamento',
            'Conversão em 1 clique para Pedido de Venda herdando todos os dados',
        ],
    ),
    (
        'frente_caixa',
        'Frente de Caixa',
        '/frente-caixa',
        'opc',
        'Venda rápida em balcão (PDV) integrada diretamente aos Pedidos de Venda.',
        [
            'Seleção rápida de itens com resumo à direita (quantidade e valor final)',
            'Vinculação automática ao "Consumidor Final" quando nenhum cliente é informado',
            'Finalização direta para Pedidos de Venda com tag "Frente de Caixa" e pagamento à vista',
        ],
    ),
    (
        'contas',
        'Contas',
        '/contas',
        'opc',
        'Gestão financeira de recebimentos, parcelas, duplicatas e baixas parciais ou totais.',
        [
            'Parcelamento automático mês a mês com ajuste de centavos e recálculo proporcional',
            'Badges visuais de situação: Pago, A receber, Atrasado e Recebido parcialmente',
            'Baixa parcial inline, baixa total com confirmação e histórico detalhado de pagamentos',
        ],
    ),
    (
        'nf',
        'NF (NF-e / NFS-e)',
        '/nf',
        'travado',
        'Módulo fiscal preparado na base de dados para emissão futura de NF-e e NFS-e.',
        [
            'Estrutura fiscal já preparada em Produtos (NCM/CEST/CFOP/Origem) e Serviços (LC 116/CNAE/ISS)',
            'Integração de emissão eletrônica prevista para a próxima fase do kura',
        ],
    ),
]

MOD = {m[0]: m for m in MODULOS}
MODULOS_CHECKLIST = [m for m in MODULOS if m[3] == 'opc']

# Botões de acessibilidade (Acesso Rápido) disponíveis para a Página Inicial do PDV (máx. 4)
# (chave, rotulo, rota, modulo_necessario, icone)
ATALHOS_HOME = [
    ('frente_caixa', 'Frente de Caixa', '/frente-caixa', 'frente_caixa', '🏪'),
    ('pedidos_venda', 'Pedidos de Venda', '/pedidos', 'pedidos_venda', '🧾'),
    ('proposta_comercial', 'Proposta Comercial', '/propostas', 'proposta_comercial', '📄'),
    ('clientes', 'Clientes', '/clientes', 'clientes', '👥'),
    ('produtos_estoque', 'Produtos / Serviços', '/itens', 'produtos_estoque', '📦'),
    ('controle_estoque', 'Controle de Estoque', '/estoque', 'produtos_estoque', '📊'),
    ('contas', 'Contas', '/contas', 'contas', '💰'),
]
ATALHOS_HOME_MAP = {a[0]: a for a in ATALHOS_HOME}
ATALHOS_HOME_PADRAO = ('frente_caixa', 'pedidos_venda', 'clientes', 'produtos_estoque')


def resolver_atalhos_home(raw: str | list[str] | None, modulos_ativos: set[str] | frozenset[str], is_dev: bool = False) -> list[dict]:
    """Filtra e retorna até 4 botões de acessibilidade válidos e liberados para a instância."""
    if isinstance(raw, str):
        chaves = [x.strip() for x in raw.split(',') if x.strip()]
    elif isinstance(raw, (list, tuple)):
        chaves = [str(x).strip() for x in raw if str(x).strip()]
    else:
        chaves = []

    if not chaves:
        chaves = list(ATALHOS_HOME_PADRAO)

    resultado: list[dict] = []
    vistos: set[str] = set()
    for ch in chaves:
        if ch in vistos or ch not in ATALHOS_HOME_MAP:
            continue
        _, rotulo, rota, mod_req, icone = ATALHOS_HOME_MAP[ch]
        if is_dev or mod_req in ('clientes', 'pedidos_venda') or mod_req in modulos_ativos:
            vistos.add(ch)
            resultado.append({'chave': ch, 'rotulo': rotulo, 'rota': rota, 'icone': icone})
        if len(resultado) >= 4:
            break
    return resultado

PERFIS = {
    'DEVELOPER': 'Desenvolvedor (acesso irrestrito)',
    'SUPER_ADMIN': 'Super Admin (Gestor)',
    'OPERATOR': 'Operador',
}

# Permissões por papel
PODE = {
    'acessar_pdv': {'DEVELOPER', 'SUPER_ADMIN', 'OPERATOR'},
    'acessar_admin': {'DEVELOPER', 'SUPER_ADMIN'},
    'gerenciar_usuarios': {'DEVELOPER', 'SUPER_ADMIN'},
    'excluir_direto': {'DEVELOPER', 'SUPER_ADMIN'},
    'ver_relatorios': {'DEVELOPER', 'SUPER_ADMIN'},
    'ver_auditoria': {'DEVELOPER', 'SUPER_ADMIN'},
    'ignorar_travas_modulo': {'DEVELOPER'},
}
