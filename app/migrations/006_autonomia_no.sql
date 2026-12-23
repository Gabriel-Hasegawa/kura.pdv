-- =============================================================================
-- kura — Migration 006 (Autonomia total da instância em PAPEL=no)
-- Garante tabela `login_tentativas` dentro do próprio banco da instância para
-- que nenhuma operação de login dependa do banco `kura_plataforma` do painel central.
-- =============================================================================

CREATE TABLE IF NOT EXISTS login_tentativas (
    id BIGSERIAL PRIMARY KEY,
    chave VARCHAR(64) NOT NULL,
    ok BOOLEAN NOT NULL,
    quando TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_inst_login_tentativas_chave_quando ON login_tentativas (chave, quando);
