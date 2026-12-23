-- =============================================================================
-- kura — Migration 007 (Sequences atômicas e unicidade estrita de códigos/GTIN)
-- Garante que em hipótese nenhuma ocorra repetição de códigos/IDs, mesmo sob
-- alta concorrência ou após exclusões lógicas (soft delete).
-- =============================================================================

CREATE SEQUENCE IF NOT EXISTS seq_code_customers START WITH 1 INCREMENT BY 1 MINVALUE 1 NO CYCLE;
CREATE SEQUENCE IF NOT EXISTS seq_code_catalog_items START WITH 1 INCREMENT BY 1 MINVALUE 1 NO CYCLE;
CREATE SEQUENCE IF NOT EXISTS seq_code_proposals START WITH 1 INCREMENT BY 1 MINVALUE 1 NO CYCLE;
CREATE SEQUENCE IF NOT EXISTS seq_code_sales_orders START WITH 1 INCREMENT BY 1 MINVALUE 1 NO CYCLE;

-- Sincroniza cada sequence com o maior código numérico atual (<= 7 dígitos) sem jamais regredir
DO $$
DECLARE
    m BIGINT;
BEGIN
    SELECT COALESCE(MAX(CAST(code AS BIGINT)), 0) INTO m
    FROM customers WHERE is_system_default = FALSE AND code ~ '^[0-9]{1,7}$';
    IF m > 0 THEN
        PERFORM setval('seq_code_customers', GREATEST(m, (SELECT last_value FROM seq_code_customers)), TRUE);
    END IF;

    SELECT COALESCE(MAX(CAST(code AS BIGINT)), 0) INTO m
    FROM catalog_items WHERE code ~ '^[0-9]{1,7}$';
    IF m > 0 THEN
        PERFORM setval('seq_code_catalog_items', GREATEST(m, (SELECT last_value FROM seq_code_catalog_items)), TRUE);
    END IF;

    SELECT COALESCE(MAX(CAST(code AS BIGINT)), 0) INTO m
    FROM proposals WHERE code ~ '^[0-9]{1,7}$';
    IF m > 0 THEN
        PERFORM setval('seq_code_proposals', GREATEST(m, (SELECT last_value FROM seq_code_proposals)), TRUE);
    END IF;

    SELECT COALESCE(MAX(CAST(code AS BIGINT)), 0) INTO m
    FROM sales_orders WHERE code ~ '^[0-9]{1,7}$';
    IF m > 0 THEN
        PERFORM setval('seq_code_sales_orders', GREATEST(m, (SELECT last_value FROM seq_code_sales_orders)), TRUE);
    END IF;
END $$;

-- Garante unicidade também para GTIN/EAN (quando preenchido) no catálogo de produtos
CREATE UNIQUE INDEX IF NOT EXISTS idx_catalog_items_gtin_unico
    ON catalog_items (gtin)
    WHERE gtin IS NOT NULL AND gtin <> '';
