-- =============================================================================
-- kura — Migration 008 (Controle de Estoque — Kardex / Extrato Imutável)
--   - Adiciona suporte ao tipo 'BALANCE' (Balanço)
--   - Adiciona colunas `balance_after` (saldo após o lançamento) e `notes` (observação/origem)
--   - Cria trigger de imutabilidade impedindo UPDATE ou DELETE em `stock_movements`
-- =============================================================================

ALTER TABLE stock_movements
    ADD COLUMN IF NOT EXISTS balance_after NUMERIC(12,3) NOT NULL DEFAULT 0;

ALTER TABLE stock_movements
    ADD COLUMN IF NOT EXISTS notes TEXT NOT NULL DEFAULT '';

-- Atualiza a constraint CHECK de movement_type para incluir 'BALANCE'
DO $$
DECLARE
    c_name TEXT;
BEGIN
    SELECT conname INTO c_name
    FROM pg_constraint
    WHERE conrelid = 'stock_movements'::regclass
      AND contype = 'c'
      AND pg_get_constraintdef(oid) LIKE '%movement_type%';
    IF c_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE stock_movements DROP CONSTRAINT %I', c_name);
    END IF;
    ALTER TABLE stock_movements
        ADD CONSTRAINT stock_movements_movement_type_check
        CHECK (movement_type IN ('IN', 'OUT', 'BALANCE', 'ROLLBACK'));
END $$;

CREATE INDEX IF NOT EXISTS idx_stock_movements_item_data
    ON stock_movements (item_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_stock_movements_tipo
    ON stock_movements (movement_type);

-- Imutabilidade do Kardex: nenhuma movimentação pode ser editada ou apagada
CREATE OR REPLACE FUNCTION kura_proteger_kardex_imutavel()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Histórico de estoque (Kardex) é imutável: movimentações não podem ser editadas ou excluídas.';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_stock_movements_imutavel ON stock_movements;
CREATE TRIGGER trg_stock_movements_imutavel
    BEFORE UPDATE OR DELETE ON stock_movements
    FOR EACH ROW
    EXECUTE FUNCTION kura_proteger_kardex_imutavel();
