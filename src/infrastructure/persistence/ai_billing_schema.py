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
)
