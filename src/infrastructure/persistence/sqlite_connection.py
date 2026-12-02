"""
SQLite 连接与 schema 初始化。
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from src.infrastructure.persistence.storage_names import DEFAULT_DATABASE_PATH
from src.infrastructure.persistence.wallet_schema import WALLET_SCHEMA
from src.infrastructure.persistence.ai_billing_schema import AI_BILLING_SCHEMA


BUSY_TIMEOUT_MS = 5000

SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS app_metadata (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY,
        task_name TEXT NOT NULL,
        enabled INTEGER NOT NULL,
        keyword TEXT NOT NULL,
        description TEXT,
        analyze_images INTEGER NOT NULL,
        max_pages INTEGER NOT NULL,
        personal_only INTEGER NOT NULL,
        min_price TEXT,
        max_price TEXT,
        cron TEXT,
        ai_prompt_base_file TEXT NOT NULL,
        ai_prompt_criteria_file TEXT NOT NULL,
        account_state_file TEXT,
        account_strategy TEXT NOT NULL,
        free_shipping INTEGER NOT NULL,
        new_publish_option TEXT,
        region TEXT,
        decision_mode TEXT NOT NULL,
        keyword_rules_json TEXT NOT NULL,
        require_exact_title INTEGER NOT NULL DEFAULT 0,
        visual_filter_enabled INTEGER NOT NULL DEFAULT 0,
        ai_reference_enabled INTEGER NOT NULL DEFAULT 0,
        visual_reference_images_json TEXT NOT NULL DEFAULT '[]',
        visual_similarity_threshold REAL NOT NULL DEFAULT 0.75,
        is_running INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS result_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        result_filename TEXT NOT NULL,
        keyword TEXT NOT NULL,
        task_name TEXT NOT NULL,
        crawl_time TEXT NOT NULL,
        publish_time TEXT,
        price REAL,
        price_display TEXT,
        item_id TEXT,
        title TEXT,
        link TEXT,
        link_unique_key TEXT NOT NULL,
        seller_nickname TEXT,
        is_recommended INTEGER NOT NULL,
        analysis_source TEXT,
        keyword_hit_count INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        raw_json TEXT NOT NULL,
        UNIQUE(result_filename, link_unique_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS price_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        keyword_slug TEXT NOT NULL,
        keyword TEXT NOT NULL,
        task_name TEXT NOT NULL,
        snapshot_time TEXT NOT NULL,
        snapshot_day TEXT NOT NULL,
        run_id TEXT NOT NULL,
        item_id TEXT NOT NULL,
        title TEXT,
        price REAL NOT NULL,
        price_display TEXT,
        tags_json TEXT NOT NULL,
        region TEXT,
        seller TEXT,
        publish_time TEXT,
        link TEXT,
        UNIQUE(keyword_slug, run_id, item_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS result_blacklist_rules (
        result_filename TEXT PRIMARY KEY,
        blacklist_keywords_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS watch_observations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL,
        space_id TEXT NOT NULL,
        product_id TEXT NOT NULL,
        item_id TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        source_status TEXT NOT NULL,
        title TEXT,
        price_raw TEXT,
        price_amount REAL,
        link TEXT NOT NULL,
        image_urls_json TEXT NOT NULL,
        seller_json TEXT NOT NULL,
        description TEXT,
        want_count INTEGER,
        browse_count INTEGER,
        publish_time TEXT,
        fact_hash TEXT NOT NULL,
        raw_json TEXT NOT NULL,
        delivery_state TEXT NOT NULL DEFAULT 'pending',
        error_code TEXT,
        remote_observation_id INTEGER,
        media_enqueued INTEGER NOT NULL DEFAULT 0,
        UNIQUE(space_id, item_id, fact_hash)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_watch_observations_space_fetched
    ON watch_observations(space_id, fetched_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_watch_observations_delivery
    ON watch_observations(delivery_state, id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_watch_observations_item
    ON watch_observations(item_id, fetched_at DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS watch_targets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        space_id TEXT NOT NULL,
        product_id TEXT NOT NULL,
        source_item_id TEXT NOT NULL,
        link TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'tracking'
            CHECK(status IN ('tracking', 'paused')),
        tracking_interval_hours INTEGER NOT NULL DEFAULT 2
            CHECK(tracking_interval_hours >= 1),
        source_result_filename TEXT,
        created_source TEXT NOT NULL DEFAULT 'result_page',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(space_id, source_item_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_watch_targets_status
    ON watch_targets(status, id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_watch_targets_item
    ON watch_targets(source_item_id, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS watch_media_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        space_id TEXT NOT NULL,
        product_id INTEGER NOT NULL,
        observation_id INTEGER NOT NULL,
        position INTEGER NOT NULL,
        source_url TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0,
        asset_id INTEGER,
        content_hash TEXT,
        error_code TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(space_id, product_id, observation_id, position)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_watch_media_status
    ON watch_media_items(status, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS web_sessions (
        session_hash TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        csrf_hash TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        revoked_at TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_web_sessions_expires
    ON web_sessions(expires_at)
    """,
    "CREATE INDEX IF NOT EXISTS idx_tasks_name ON tasks(task_name)",
    """
    CREATE INDEX IF NOT EXISTS idx_results_filename_crawl
    ON result_items(result_filename, crawl_time DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_results_filename_publish
    ON result_items(result_filename, publish_time DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_results_filename_price
    ON result_items(result_filename, price DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_results_filename_recommended
    ON result_items(result_filename, is_recommended, analysis_source, crawl_time DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_snapshots_keyword_time
    ON price_snapshots(keyword_slug, snapshot_time DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_snapshots_keyword_item_time
    ON price_snapshots(keyword_slug, item_id, snapshot_time DESC)
    """,
)


def get_database_path() -> str:
    return os.getenv("APP_DATABASE_FILE", DEFAULT_DATABASE_PATH)


def _prepare_database_file(path: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")


def init_schema(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    for statement in SCHEMA_STATEMENTS:
        conn.execute(statement)
    _migrate_result_items_status(conn)
    _migrate_watch_observations_media(conn)
    _migrate_tasks_visual_relevance(conn)
    _migrate_platform_identity(conn)
    for statement in (*WALLET_SCHEMA, *AI_BILLING_SCHEMA):
        conn.execute(statement)
    conn.commit()


def _migrate_platform_identity(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS platform_users (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            verified_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS email_verifications (
            email TEXT PRIMARY KEY,
            token_hash TEXT NOT NULL UNIQUE,
            issued_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        )"""
    )
    if 'user_id' not in {row[1] for row in conn.execute('PRAGMA table_info(web_sessions)')}:
        conn.execute('ALTER TABLE web_sessions ADD COLUMN user_id TEXT')
    if 'owner_id' not in {row[1] for row in conn.execute('PRAGMA table_info(tasks)')}:
        conn.execute("ALTER TABLE tasks ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'administrator'")
    conn.execute('CREATE INDEX IF NOT EXISTS idx_tasks_owner ON tasks(owner_id, id)')


def _migrate_tasks_visual_relevance(conn: sqlite3.Connection) -> None:
    """为已有任务表补充 S6a 本地视觉过滤配置。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    additions = {
        "require_exact_title": "INTEGER NOT NULL DEFAULT 0",
        "visual_filter_enabled": "INTEGER NOT NULL DEFAULT 0",
        "ai_reference_enabled": "INTEGER NOT NULL DEFAULT 0",
        "visual_reference_images_json": "TEXT NOT NULL DEFAULT '[]'",
        "visual_similarity_threshold": "REAL NOT NULL DEFAULT 0.75",
    }
    for name, declaration in additions.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {declaration}")


def _migrate_result_items_status(conn: sqlite3.Connection) -> None:
    """为 result_items 表添加 status 列（仅执行一次）。"""
    row = conn.execute(
        "SELECT value FROM app_metadata WHERE key = 'migration:result_items_status'"
    ).fetchone()
    if row is not None:
        return
    cols = [r[1] for r in conn.execute("PRAGMA table_info(result_items)").fetchall()]
    if "status" not in cols:
        conn.execute(
            "ALTER TABLE result_items ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"
        )
    conn.execute(
        "INSERT OR REPLACE INTO app_metadata(key, value) VALUES ('migration:result_items_status', 'done')"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_results_filename_status_crawl"
        " ON result_items(result_filename, status, crawl_time DESC)"
    )


def _migrate_watch_observations_media(conn: sqlite3.Connection) -> None:
    """为已有库补充 S3b1 媒体交接列（仅执行一次）。"""
    row = conn.execute(
        "SELECT value FROM app_metadata WHERE key = 'migration:watch_observations_media'"
    ).fetchone()
    if row is not None:
        return
    cols = [
        r[1]
        for r in conn.execute("PRAGMA table_info(watch_observations)").fetchall()
    ]
    if "remote_observation_id" not in cols:
        conn.execute(
            "ALTER TABLE watch_observations ADD COLUMN remote_observation_id INTEGER"
        )
    if "media_enqueued" not in cols:
        conn.execute(
            "ALTER TABLE watch_observations ADD COLUMN media_enqueued INTEGER NOT NULL DEFAULT 0"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_watch_observations_media"
        " ON watch_observations(media_enqueued, delivery_state, id)"
    )
    conn.execute(
        "INSERT OR REPLACE INTO app_metadata(key, value) VALUES ('migration:watch_observations_media', 'done')"
    )


@contextmanager
def sqlite_connection(
    db_path: str | None = None,
) -> Iterator[sqlite3.Connection]:
    path = db_path or get_database_path()
    _prepare_database_file(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        _apply_pragmas(conn)
        yield conn
    finally:
        conn.close()
