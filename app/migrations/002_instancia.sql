-- =============================================================================
-- kura — Migration 002 (Banco de CADA INSTÂNCIA / CLIENTE — PostgreSQL 16)
-- Combina o esquema da Seção 5 da especificação técnica com os padrões do portal.gestao
-- (tabela `config`, proteção contra brute-force, Soft Delete, auditoria 2FA e fila de alertas).
-- Idempotente: pode ser reexecutada com segurança.
-- =============================================================================

CREATE TABLE IF NOT EXISTS config (
    chave TEXT PRIMARY KEY,
    valor JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    cpf VARCHAR(14) UNIQUE NOT NULL,
    email VARCHAR(150) UNIQUE NOT NULL,
    role VARCHAR(20) NOT NULL CHECK (role IN ('DEVELOPER', 'SUPER_ADMIN', 'OPERATOR')),
    password_hash TEXT,
    totp_secret TEXT,
    totp_enabled BOOLEAN DEFAULT FALSE,
    recovery_codes_hashes JSONB DEFAULT '[]'::jsonb,
    invite_token TEXT,
    invite_expires_at TIMESTAMP,
    onboarding_completed BOOLEAN DEFAULT FALSE,
    failed_login_attempts INT NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ NULL,
    last_login_at TIMESTAMPTZ NULL,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS customers (
    id SERIAL PRIMARY KEY,
    code VARCHAR(30) UNIQUE NOT NULL,
    person_type VARCHAR(2) CHECK (person_type IN ('PF', 'PJ')),
    name VARCHAR(180) NOT NULL,
    document VARCHAR(20),
    email VARCHAR(150),
    phone VARCHAR(30),
    is_system_default BOOLEAN DEFAULT FALSE, -- TRUE apenas para 'Consumidor Final'
    deleted_at TIMESTAMP NULL,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS catalog_items (
    id SERIAL PRIMARY KEY,
    code VARCHAR(50) UNIQUE NOT NULL,
    type VARCHAR(10) NOT NULL CHECK (type IN ('PRODUCT', 'SERVICE')),
    name VARCHAR(180) NOT NULL,
    sale_price NUMERIC(12,2) NOT NULL,
    cost_price NUMERIC(12,2),
    stock_quantity NUMERIC(12,3) DEFAULT 0,
    -- Campos fiscais NF-e (Produto) — opcionais no protótipo com alerta preventivo
    ncm VARCHAR(10),
    cest VARCHAR(10),
    cfop VARCHAR(10),
    origin VARCHAR(5),
    -- Campos fiscais NFS-e (Serviço) — opcionais no protótipo com alerta preventivo
    service_code_lc116 VARCHAR(15),
    cnae VARCHAR(15),
    iss_rate NUMERIC(5,2),
    deleted_at TIMESTAMP NULL,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS proposals (
    id SERIAL PRIMARY KEY,
    code VARCHAR(30) UNIQUE NOT NULL,
    customer_id INT NOT NULL REFERENCES customers(id),
    user_id INT NOT NULL REFERENCES users(id),
    public_description TEXT,
    internal_notes TEXT,
    discount_amount NUMERIC(12,2) DEFAULT 0,
    other_expenses NUMERIC(12,2) DEFAULT 0,
    items_total NUMERIC(12,2) NOT NULL DEFAULT 0,
    total_amount NUMERIC(12,2) NOT NULL DEFAULT 0,
    status VARCHAR(20) DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CONVERTED', 'CANCELED')),
    created_at TIMESTAMP DEFAULT NOW(),
    deleted_at TIMESTAMP NULL
);

CREATE TABLE IF NOT EXISTS proposal_items (
    id SERIAL PRIMARY KEY,
    proposal_id INT NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
    item_id INT NOT NULL REFERENCES catalog_items(id),
    item_type VARCHAR(10) NOT NULL CHECK (item_type IN ('PRODUCT', 'SERVICE')),
    description VARCHAR(180) NOT NULL,
    code VARCHAR(50) NOT NULL,
    quantity NUMERIC(12,3) NOT NULL,
    unit_price NUMERIC(12,2) NOT NULL,
    total_price NUMERIC(12,2) NOT NULL
);

CREATE TABLE IF NOT EXISTS sales_orders (
    id SERIAL PRIMARY KEY,
    code VARCHAR(30) UNIQUE NOT NULL,
    origin VARCHAR(20) NOT NULL CHECK (origin IN ('DIRECT', 'PROPOSAL', 'POS_COUNTER')),
    proposal_id INT NULL REFERENCES proposals(id),
    customer_id INT NOT NULL REFERENCES customers(id),
    user_id INT NOT NULL REFERENCES users(id),
    public_description TEXT,
    internal_notes TEXT,
    payment_type VARCHAR(20) CHECK (payment_type IN ('CASH', 'INSTALLMENT', 'DUPLICATE')),
    discount_amount NUMERIC(12,2) DEFAULT 0,
    other_expenses NUMERIC(12,2) DEFAULT 0,
    items_total NUMERIC(12,2) NOT NULL DEFAULT 0,
    total_amount NUMERIC(12,2) NOT NULL DEFAULT 0,
    status VARCHAR(20) DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'FINALIZED', 'CANCELED')),
    financial_status VARCHAR(20) DEFAULT 'PENDING' CHECK (financial_status IN ('PENDING', 'LAUNCHED')),
    stock_status VARCHAR(20) DEFAULT 'PENDING' CHECK (stock_status IN ('NOT_APPLICABLE', 'PENDING', 'LAUNCHED')),
    fiscal_status VARCHAR(20) DEFAULT 'LOCKED' CHECK (fiscal_status IN ('LOCKED', 'PENDING', 'ISSUED')),
    nota_fiscal_id VARCHAR(100) NULL,
    created_at TIMESTAMP DEFAULT NOW(),
    deleted_at TIMESTAMP NULL
);

CREATE TABLE IF NOT EXISTS sales_order_items (
    id SERIAL PRIMARY KEY,
    sales_order_id INT NOT NULL REFERENCES sales_orders(id) ON DELETE CASCADE,
    item_id INT NOT NULL REFERENCES catalog_items(id),
    item_type VARCHAR(10) NOT NULL CHECK (item_type IN ('PRODUCT', 'SERVICE')),
    description VARCHAR(180) NOT NULL,
    code VARCHAR(50) NOT NULL,
    quantity NUMERIC(12,3) NOT NULL,
    unit_price NUMERIC(12,2) NOT NULL,
    total_price NUMERIC(12,2) NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts_receivable (
    id SERIAL PRIMARY KEY,
    sales_order_id INT NOT NULL REFERENCES sales_orders(id),
    customer_id INT NOT NULL REFERENCES customers(id),
    installment_number INT NOT NULL,
    total_installments INT NOT NULL,
    due_date DATE NOT NULL,
    amount NUMERIC(12,2) NOT NULL,
    paid_amount NUMERIC(12,2) DEFAULT 0.00,
    status VARCHAR(25) NOT NULL CHECK (status IN ('TO_RECEIVE', 'PARTIAL', 'PAID', 'OVERDUE', 'CANCELED')),
    is_locked_manual BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS account_payments (
    id SERIAL PRIMARY KEY,
    account_id INT NOT NULL REFERENCES accounts_receivable(id),
    paid_value NUMERIC(12,2) NOT NULL,
    payment_date TIMESTAMP NOT NULL DEFAULT NOW(),
    payment_method VARCHAR(50),
    registered_by_user_id INT NOT NULL REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS stock_movements (
    id SERIAL PRIMARY KEY,
    item_id INT NOT NULL REFERENCES catalog_items(id),
    sales_order_id INT NULL REFERENCES sales_orders(id),
    user_id INT NOT NULL REFERENCES users(id),
    movement_type VARCHAR(15) NOT NULL CHECK (movement_type IN ('IN', 'OUT', 'ROLLBACK')),
    quantity NUMERIC(12,3) NOT NULL,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id SERIAL PRIMARY KEY,
    action VARCHAR(50) NOT NULL,
    target_table VARCHAR(50) NOT NULL,
    target_id INT NOT NULL,
    requested_by_user_id INT NOT NULL REFERENCES users(id),
    approved_by_super_admin_id INT NULL REFERENCES users(id),
    ip_address VARCHAR(45),
    details JSONB,
    created_at TIMESTAMP DEFAULT NOW()
);

-- Fila preparada para o Motor de Alertas futuro (Seção 4.8: E-mail / WhatsApp / SMS)
CREATE TABLE IF NOT EXISTS alert_queue (
    id SERIAL PRIMARY KEY,
    channel VARCHAR(20) NOT NULL CHECK (channel IN ('EMAIL', 'WHATSAPP', 'SMS')),
    recipient VARCHAR(180) NOT NULL,
    reference_table VARCHAR(50),
    reference_id INT,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    scheduled_for TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at TIMESTAMPTZ NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SENT', 'FAILED', 'CANCELED')),
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Índices para filtros obrigatórios (código, nome, data) e soft delete
CREATE INDEX IF NOT EXISTS idx_customers_name ON customers (name) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_catalog_items_name ON catalog_items (name) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_proposals_created_at ON proposals (created_at DESC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_sales_orders_created_at ON sales_orders (created_at DESC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_accounts_receivable_due_date ON accounts_receivable (due_date, status);
CREATE INDEX IF NOT EXISTS idx_stock_movements_created_at ON stock_movements (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_created_at ON audit_logs (created_at DESC);
