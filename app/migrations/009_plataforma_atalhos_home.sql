-- =============================================================================
-- kura — Migration 009 (Plataforma: 4 botões de acessibilidade na Página Inicial)
-- =============================================================================

ALTER TABLE instancias
    ADD COLUMN IF NOT EXISTS home_atalhos TEXT NOT NULL
    DEFAULT 'frente_caixa,pedidos_venda,clientes,produtos_estoque';
