-- =============================================================================
-- kura — Migration 003 (Seed inicial e proteção do "Consumidor Final")
-- Garante que toda instância nasce com o registro padrão "Consumidor Final"
-- (is_system_default = TRUE) e protege o registro contra exclusão física ou lógica.
-- =============================================================================

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM customers WHERE is_system_default = TRUE) THEN
        INSERT INTO customers (code, person_type, name, document, email, phone, is_system_default)
        VALUES ('0', 'PF', 'Consumidor Final', NULL, NULL, NULL, TRUE)
        ON CONFLICT (code) DO UPDATE SET
            name = 'Consumidor Final',
            is_system_default = TRUE,
            deleted_at = NULL;
    END IF;
END $$;

-- Impede DELETE físico ou Soft Delete (deleted_at IS NOT NULL) no cliente padrão do sistema
CREATE OR REPLACE FUNCTION kura_proteger_consumidor_final()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'DELETE' AND OLD.is_system_default THEN
        RAISE EXCEPTION 'O registro padrão "Consumidor Final" não pode ser excluído.';
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.is_system_default AND (NEW.deleted_at IS NOT NULL OR NEW.is_system_default = FALSE) THEN
        RAISE EXCEPTION 'O registro padrão "Consumidor Final" não pode ser excluído ou desmarcado.';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_proteger_consumidor_final ON customers;
CREATE TRIGGER trg_proteger_consumidor_final
    BEFORE UPDATE OR DELETE ON customers
    FOR EACH ROW
    EXECUTE FUNCTION kura_proteger_consumidor_final();
