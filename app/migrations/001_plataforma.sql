-- =============================================================================
-- kura — Migration 001 (Banco de CONTROLE da plataforma central `kura`)
-- Espelhado em portal.gestao/app/migrations/001_plataforma.sql + 008/023/025/026/028
-- Idempotente: pode ser reexecutada com segurança via `python -m app.provision`
-- =============================================================================

CREATE TABLE IF NOT EXISTS nos (
    id SERIAL PRIMARY KEY,
    nome VARCHAR(120) UNIQUE NOT NULL,
    instancia VARCHAR(30) NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL,
    ativo BOOLEAN NOT NULL DEFAULT TRUE,
    ultimo_contato TIMESTAMPTZ,
    ultimo_ip VARCHAR(60),
    versao VARCHAR(40),
    relatorio JSONB NOT NULL DEFAULT '{}'::jsonb,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS instancias (
    id SERIAL PRIMARY KEY,
    slug VARCHAR(60) UNIQUE NOT NULL,
    nome VARCHAR(180) NOT NULL,
    dominio_base VARCHAR(180) UNIQUE NOT NULL,       -- ex.: empresa.com.br
    dominio_pdv VARCHAR(200) UNIQUE NOT NULL,        -- pdv.<dominio_base>
    dominio_admin VARCHAR(200) UNIQUE NOT NULL,      -- admin.<dominio_base>
    banco VARCHAR(80) UNIQUE NOT NULL,               -- um banco PostgreSQL por instância
    plano VARCHAR(50) NOT NULL DEFAULT 'padrao',
    max_users INT NOT NULL DEFAULT 5 CHECK (max_users >= 1),
    -- Tema dinâmico (definido exclusivamente no kura; imutável na VPS)
    logo_url TEXT NOT NULL DEFAULT '',
    cor_primaria VARCHAR(7) NOT NULL DEFAULT '#0F2C59',
    cor_secundaria VARCHAR(7) NOT NULL DEFAULT '#2563EB',
    fonte VARCHAR(40) NOT NULL DEFAULT 'Inter',
    navbar_posicao VARCHAR(10) NOT NULL DEFAULT 'left' CHECK (navbar_posicao IN ('top', 'left', 'right')),
    no_id INT NULL REFERENCES nos(id) ON DELETE SET NULL,
    vhost_ativo BOOLEAN NOT NULL DEFAULT FALSE,
    ativo BOOLEAN NOT NULL DEFAULT TRUE,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS contratos (
    id SERIAL PRIMARY KEY,
    instancia_id INT NOT NULL REFERENCES instancias(id) ON DELETE CASCADE,
    inicio DATE NOT NULL,
    fim DATE NOT NULL,
    carencia_dias INT NOT NULL DEFAULT 15,
    suspenso BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS modulos (
    chave VARCHAR(40) PRIMARY KEY,
    nome VARCHAR(100) NOT NULL,
    descricao TEXT NOT NULL,
    oferta VARCHAR(10) NOT NULL CHECK (oferta IN ('obr', 'opc', 'travado'))
);

CREATE TABLE IF NOT EXISTS instancia_modulos (
    instancia_id INT NOT NULL REFERENCES instancias(id) ON DELETE CASCADE,
    chave VARCHAR(40) NOT NULL REFERENCES modulos(chave),
    contratado BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (instancia_id, chave)
);

CREATE TABLE IF NOT EXISTS gestores (
    id SERIAL PRIMARY KEY,
    nome VARCHAR(120) NOT NULL,
    email VARCHAR(150) UNIQUE NOT NULL,
    senha_hash TEXT NOT NULL,
    totp_segredo TEXT NOT NULL DEFAULT '',
    totp_ativo BOOLEAN NOT NULL DEFAULT FALSE,
    recuperacao JSONB NOT NULL DEFAULT '[]'::jsonb,
    falhas INT NOT NULL DEFAULT 0,
    bloqueado_ate TIMESTAMPTZ,
    trocar_senha BOOLEAN NOT NULL DEFAULT TRUE,
    ativo BOOLEAN NOT NULL DEFAULT TRUE,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS convites (
    id SERIAL PRIMARY KEY,
    instancia_id INT NOT NULL REFERENCES instancias(id) ON DELETE CASCADE,
    nome VARCHAR(120) NOT NULL,
    cpf VARCHAR(14) NOT NULL,
    email VARCHAR(150) NOT NULL,
    token_cifrado TEXT,
    token_hash TEXT UNIQUE NOT NULL,
    expira_em TIMESTAMPTZ NOT NULL,
    situacao VARCHAR(20) NOT NULL DEFAULT 'aguardando'
        CHECK (situacao IN ('aguardando', 'enviado', 'usado', 'vencido', 'cancelado', 'erro')),
    ordem_id INT,
    mensagem TEXT NOT NULL DEFAULT '',
    criado_por VARCHAR(120) NOT NULL DEFAULT '',
    tentativa_em TIMESTAMPTZ,
    enviado_em TIMESTAMPTZ,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS licenca_chaves (
    id SERIAL PRIMARY KEY,
    publica TEXT NOT NULL,
    privada_cifrada TEXT NOT NULL,
    impressao VARCHAR(32) NOT NULL,
    ativa BOOLEAN NOT NULL DEFAULT TRUE,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS licencas_emitidas (
    instancia_id INT PRIMARY KEY REFERENCES instancias(id) ON DELETE CASCADE,
    serial BIGINT NOT NULL,
    pacote JSONB NOT NULL,
    emitida_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    entregue_em TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS ativacoes (
    id SERIAL PRIMARY KEY,
    instancia_id INT NOT NULL REFERENCES instancias(id) ON DELETE CASCADE,
    dominio VARCHAR(200) NOT NULL,
    acao VARCHAR(20) NOT NULL CHECK (acao IN ('ativar', 'desativar')),
    situacao VARCHAR(20) NOT NULL DEFAULT 'pendente'
        CHECK (situacao IN ('pendente', 'processando', 'no_ar', 'desativado', 'erro')),
    pedido_por VARCHAR(120) NOT NULL DEFAULT '',
    mensagem TEXT NOT NULL DEFAULT '',
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ordens (
    id SERIAL PRIMARY KEY,
    no_id INT NOT NULL REFERENCES nos(id) ON DELETE CASCADE,
    instancia_id INT NULL REFERENCES instancias(id) ON DELETE SET NULL,
    tipo VARCHAR(40) NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    resumo TEXT NOT NULL DEFAULT '',
    situacao VARCHAR(20) NOT NULL DEFAULT 'pendente'
        CHECK (situacao IN ('pendente', 'em_execucao', 'feita', 'erro')),
    resultado TEXT NOT NULL DEFAULT '',
    criado_por VARCHAR(120) NOT NULL DEFAULT '',
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    concluido_em TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS login_tentativas (
    id BIGSERIAL PRIMARY KEY,
    chave VARCHAR(64) NOT NULL,
    ok BOOLEAN NOT NULL,
    quando TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_login_tentativas_chave_quando ON login_tentativas (chave, quando);

CREATE TABLE IF NOT EXISTS log_console (
    id BIGSERIAL PRIMARY KEY,
    quando TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    quem VARCHAR(120) NOT NULL,
    acao TEXT NOT NULL
);

-- Seed idempotente do catálogo de módulos do kura
INSERT INTO modulos (chave, nome, descricao, oferta) VALUES
    ('clientes', 'Clientes', 'Cadastro de clientes PF e PJ com registro padrão Consumidor Final protegido', 'obr'),
    ('pedidos_venda', 'Pedidos de Venda', 'Gestão completa de pedidos, lançamentos independentes de estoque e contas, cancelamento com rollback', 'obr'),
    ('produtos_estoque', 'Produtos / Estoque', 'Catálogo unificado de Produtos e Serviços, movimentação de estoque e campos fiscais NCM/CEST/LC116', 'opc'),
    ('proposta_comercial', 'Proposta Comercial', 'Orçamentos com descrição pública e interna e conversão direta em Pedido de Venda', 'opc'),
    ('frente_caixa', 'Frente de Caixa', 'Venda rápida em balcão (PDV) com redirecionamento automático para Pedidos de Venda', 'opc'),
    ('contas', 'Contas', 'Gestão financeira de recebimentos, parcelas, duplicatas, baixas parciais e totais', 'opc'),
    ('nf', 'NF (NF-e / NFS-e)', 'Emissão de Notas Fiscais Eletrônicas (preparado no banco; travado neste protótipo)', 'travado')
ON CONFLICT (chave) DO UPDATE SET
    nome = EXCLUDED.nome,
    descricao = EXCLUDED.descricao,
    oferta = EXCLUDED.oferta;
