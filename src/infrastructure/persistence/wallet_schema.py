"""SQLite objects for the RMB wallet and verified registration campaign."""

WALLET_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS wallets (
        user_id TEXT PRIMARY KEY REFERENCES platform_users(id),
        balance INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
        version INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS registration_grants (
        user_id TEXT PRIMARY KEY REFERENCES platform_users(id),
        identity_hash TEXT NOT NULL UNIQUE,
        amount INTEGER NOT NULL CHECK (amount IN (0, 3000000))
    )""",
    """CREATE TABLE IF NOT EXISTS wallet_entries (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES platform_users(id),
        kind TEXT NOT NULL,
        amount INTEGER NOT NULL CHECK (amount != 0),
        balance_after INTEGER NOT NULL CHECK (balance_after >= 0),
        actor TEXT NOT NULL,
        receipt TEXT UNIQUE,
        reason TEXT,
        reversed_entry_id TEXT UNIQUE REFERENCES wallet_entries(id),
        created_at TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS idx_wallet_entries_user ON wallet_entries(user_id, created_at, id)""",
    """CREATE TRIGGER IF NOT EXISTS wallet_entries_no_update BEFORE UPDATE ON wallet_entries
       BEGIN SELECT RAISE(ABORT, 'wallet entries are immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS wallet_entries_no_delete BEFORE DELETE ON wallet_entries
       BEGIN SELECT RAISE(ABORT, 'wallet entries are immutable'); END""",
    """CREATE TABLE IF NOT EXISTS funding_previews (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES platform_users(id),
        kind TEXT NOT NULL,
        amount INTEGER NOT NULL,
        version INTEGER NOT NULL,
        balance_before INTEGER NOT NULL,
        actor TEXT NOT NULL,
        receipt TEXT,
        reason TEXT,
        reversed_entry_id TEXT REFERENCES wallet_entries(id),
        expires_at INTEGER NOT NULL
    )""",
)
