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
