-- =============================================================================
-- kura — Migration 004 (Suporte a Código de Barras / GTIN / EAN no Catálogo)
-- Idempotente: preparada para uso com leitores de código de barras na grade comercial.
-- =============================================================================

ALTER TABLE catalog_items ADD COLUMN IF NOT EXISTS gtin VARCHAR(32);

CREATE INDEX IF NOT EXISTS idx_catalog_items_gtin
    ON catalog_items (gtin)
    WHERE gtin IS NOT NULL AND deleted_at IS NULL;
