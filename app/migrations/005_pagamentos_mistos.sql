-- =============================================================================
-- kura — Migration 005 (Pagamentos Mistos: À vista, Depósito e Duplicata)
-- Idempotente: preserva compatibilidade com registros existentes.
-- =============================================================================

ALTER TABLE proposals ADD COLUMN IF NOT EXISTS planned_payments JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE sales_orders ADD COLUMN IF NOT EXISTS planned_payments JSONB NOT NULL DEFAULT '[]'::jsonb;

-- Expande payment_type de sales_orders para incluir DEPOSIT e MIXED
ALTER TABLE sales_orders DROP CONSTRAINT IF EXISTS sales_orders_payment_type_check;
ALTER TABLE sales_orders ADD CONSTRAINT sales_orders_payment_type_check
    CHECK (payment_type IS NULL OR payment_type IN ('CASH', 'DEPOSIT', 'DUPLICATE', 'INSTALLMENT', 'MIXED'));

-- Colunas extras em accounts_receivable para distinguir À vista / Depósito / Duplicata, observação e data de entrada
ALTER TABLE accounts_receivable ADD COLUMN IF NOT EXISTS payment_method VARCHAR(20) NOT NULL DEFAULT 'DUPLICATE';
ALTER TABLE accounts_receivable ADD COLUMN IF NOT EXISTS notes TEXT NOT NULL DEFAULT '';
ALTER TABLE accounts_receivable ADD COLUMN IF NOT EXISTS launched_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
