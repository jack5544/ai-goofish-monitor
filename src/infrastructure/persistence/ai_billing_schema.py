"""Versioned prices and the usage evidence that references them."""

AI_BILLING_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS ai_price_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider_key TEXT NOT NULL,
        provider_host TEXT NOT NULL,
        model TEXT NOT NULL,
        input_rate TEXT NOT NULL,
        output_rate TEXT NOT NULL,
        cached_rate TEXT,
        image_rate TEXT,
        multiplier_bps INTEGER NOT NULL CHECK (multiplier_bps = 15000),
        actor TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS idx_ai_price_provider_model
       ON ai_price_versions(provider_key, model, id DESC)""",
    """CREATE TRIGGER IF NOT EXISTS ai_price_versions_no_update BEFORE UPDATE ON ai_price_versions
       BEGIN SELECT RAISE(ABORT, 'price versions are immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS ai_price_versions_no_delete BEFORE DELETE ON ai_price_versions
       BEGIN SELECT RAISE(ABORT, 'price versions are immutable'); END""",
    """CREATE TABLE IF NOT EXISTS ai_operations (
        id TEXT PRIMARY KEY,
        owner_id TEXT NOT NULL,
        purpose TEXT NOT NULL,
        task_id INTEGER,
        job_id TEXT,
        item_id TEXT,
        run_id TEXT,
        provider_key TEXT,
        provider_host TEXT,
        model TEXT NOT NULL,
        price_version_id INTEGER REFERENCES ai_price_versions(id),
        state TEXT NOT NULL,
        selected_attempt_id TEXT,
        created_at TEXT NOT NULL,
        finished_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ai_attempts (
        id TEXT PRIMARY KEY,
        operation_id TEXT NOT NULL REFERENCES ai_operations(id),
        ordinal INTEGER NOT NULL,
        protocol TEXT NOT NULL,
        request_hash TEXT NOT NULL,
        had_images INTEGER NOT NULL,
        state TEXT NOT NULL,
        usage_json TEXT,
        input_tokens INTEGER,
        output_tokens INTEGER,
        cached_tokens INTEGER,
        images INTEGER,
        supplier_cost INTEGER,
        supplier_exact TEXT,
        request_id TEXT,
        response_id TEXT,
        reported_model TEXT,
        error_kind TEXT,
        http_status INTEGER,
        created_at TEXT NOT NULL,
        finished_at TEXT,
        UNIQUE(operation_id, ordinal)
    )""",
    """CREATE TABLE IF NOT EXISTS ai_price_bounds (
        price_version_id INTEGER PRIMARY KEY REFERENCES ai_price_versions(id),
        input_token_bound INTEGER NOT NULL CHECK (input_token_bound > 0)
    )""",
    """CREATE TRIGGER IF NOT EXISTS ai_price_bounds_no_update BEFORE UPDATE ON ai_price_bounds
       BEGIN SELECT RAISE(ABORT, 'price bounds are immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS ai_price_bounds_no_delete BEFORE DELETE ON ai_price_bounds
       BEGIN SELECT RAISE(ABORT, 'price bounds are immutable'); END""",
    """CREATE TABLE IF NOT EXISTS ai_settlements (
        operation_id TEXT PRIMARY KEY REFERENCES ai_operations(id),
        owner_id TEXT NOT NULL REFERENCES platform_users(id),
        operation_key TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('sending', 'receipt', 'settled', 'released', 'pending')),
        held INTEGER NOT NULL CHECK (held >= 0),
        reserved INTEGER NOT NULL CHECK (reserved >= held),
        charged INTEGER NOT NULL DEFAULT 0 CHECK (charged >= 0 AND charged <= reserved),
        result_json TEXT
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_settlements_live
       ON ai_settlements(owner_id, operation_key) WHERE state != 'released'""",
    """CREATE TABLE IF NOT EXISTS paid_generation_jobs (
        id TEXT PRIMARY KEY,
        owner_id TEXT NOT NULL REFERENCES platform_users(id),
        request_json TEXT NOT NULL,
        job_json TEXT NOT NULL,
        task_id INTEGER
    )""",
    """CREATE TABLE IF NOT EXISTS task_runs (
        id TEXT PRIMARY KEY,
        owner_id TEXT NOT NULL,
        task_id INTEGER NOT NULL,
        state TEXT NOT NULL,
        error_code TEXT,
        item_count INTEGER NOT NULL DEFAULT 0,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        lease_until REAL NOT NULL
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_task_runs_active ON task_runs(owner_id, task_id)
       WHERE state IN ('queued', 'running')""",
    """CREATE TABLE IF NOT EXISTS ai_attempt_risks (
        attempt_id TEXT PRIMARY KEY REFERENCES ai_attempts(id),
        risk_code TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS idx_task_runs_owner ON task_runs(owner_id, task_id, started_at DESC)""",
    """CREATE INDEX IF NOT EXISTS idx_ai_operations_task ON ai_operations(owner_id, task_id, run_id)""",
    """CREATE TABLE IF NOT EXISTS analysis_jobs (
        owner_id TEXT NOT NULL REFERENCES platform_users(id),
        task_id INTEGER NOT NULL,
        operation_key TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        item_id TEXT NOT NULL,
        payload TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('queued','completed','failed')),
        PRIMARY KEY(owner_id, operation_key)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_analysis_jobs_task ON analysis_jobs(owner_id, task_id, fingerprint)""",
    """CREATE TABLE IF NOT EXISTS admin_billing_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        action TEXT NOT NULL,
        task_id INTEGER,
        run_id TEXT,
        operation_id TEXT,
        created_at TEXT NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS admin_billing_audit_no_update BEFORE UPDATE ON admin_billing_audit
       BEGIN SELECT RAISE(ABORT, 'billing audit is immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS admin_billing_audit_no_delete BEFORE DELETE ON admin_billing_audit
       BEGIN SELECT RAISE(ABORT, 'billing audit is immutable'); END""",
    """CREATE TABLE IF NOT EXISTS ai_reconciliations (
        operation_id TEXT PRIMARY KEY REFERENCES ai_settlements(operation_id),
        actor TEXT NOT NULL,
        resolution TEXT NOT NULL CHECK(resolution IN ('platform_absorbed', 'confirmed_not_run')),
        evidence_ref TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS ai_reconciliations_no_update BEFORE UPDATE ON ai_reconciliations
       BEGIN SELECT RAISE(ABORT, 'AI reconciliations are immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS ai_reconciliations_no_delete BEFORE DELETE ON ai_reconciliations
       BEGIN SELECT RAISE(ABORT, 'AI reconciliations are immutable'); END""",
)
