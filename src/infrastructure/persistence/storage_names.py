"""
SQLite 持久化相关的统一命名规则。
"""
from __future__ import annotations


DEFAULT_DATABASE_PATH = "data/app.sqlite3"
TENANT_RESULT_PREFIX = "__owner_"
RESULT_FILE_SUFFIX = "_full_data.jsonl"


def build_result_filename(keyword: str) -> str:
    return f"{str(keyword or '').replace(' ', '_')}{RESULT_FILE_SUFFIX}"


def normalize_keyword_from_filename(filename: str) -> str:
    return str(filename or "").replace(RESULT_FILE_SUFFIX, "")


def normalize_keyword_slug(keyword: str) -> str:
    text = "".join(
        char for char in str(keyword or "").lower().replace(" ", "_")
        if char.isalnum() or char in "_-"
    ).rstrip("_")
    return text or "unknown"


def task_storage_key(keyword: str, owner_id: str | None, task_id: int | None) -> str:
    if not owner_id or owner_id == "administrator":
        return keyword
    if task_id is None:
        raise ValueError("A user task needs a persisted ID")
    return f"{TENANT_RESULT_PREFIX}{owner_id}_task_{task_id}"
