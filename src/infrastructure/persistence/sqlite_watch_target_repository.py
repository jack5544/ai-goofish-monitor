"""SQLite authority for console-managed watch targets."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Mapping

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection


VALID_TARGET_STATUSES = {"tracking", "paused"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_payload(row) -> dict:
    return {
        "id": int(row["id"]),
        "space_id": str(row["space_id"]),
        "product_id": str(row["product_id"]),
        "source_item_id": str(row["source_item_id"]),
        "link": str(row["link"]),
        "status": str(row["status"]),
        "tracking_interval_hours": int(row["tracking_interval_hours"]),
        "source_result_filename": row["source_result_filename"],
        "created_source": str(row["created_source"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


class SqliteWatchTargetRepository:
    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path

    def _ensure_schema(self) -> None:
        with sqlite_connection(self.db_path) as conn:
            init_schema(conn)

    def add_if_absent(
        self,
        *,
        space_id: str,
        product_id: str,
        source_item_id: str,
        link: str,
        source_result_filename: str | None,
        created_source: str = "result_page",
        tracking_interval_hours: int = 2,
    ) -> tuple[dict, bool]:
        self._ensure_schema()
        now = _utc_now()
        with sqlite_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO watch_targets (
                    space_id, product_id, source_item_id, link, status,
                    tracking_interval_hours, source_result_filename,
                    created_source, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'tracking', ?, ?, ?, ?, ?)
                """,
                (
                    space_id,
                    product_id,
                    source_item_id,
                    link,
                    int(tracking_interval_hours),
                    source_result_filename,
                    created_source,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT * FROM watch_targets
                WHERE space_id = ? AND source_item_id = ?
                """,
                (space_id, source_item_id),
            ).fetchone()
            conn.commit()
        if row is None:
            raise RuntimeError("watch target insert did not produce a row")
        return _row_payload(row), bool(cursor.rowcount)

    def import_legacy(self, targets: Iterable[Mapping[str, object]]) -> int:
        imported = 0
        for target in targets:
            row, created = self.add_if_absent(
                space_id=str(target["space_id"]),
                product_id=str(target["product_id"]),
                source_item_id=str(target["source_item_id"]),
                link=str(target["link"]),
                source_result_filename=None,
                created_source="legacy_json",
                tracking_interval_hours=int(target.get("tracking_interval_hours") or 2),
            )
            desired = str(target.get("disposition") or "tracking")
            if created and desired != "tracking":
                self.set_status(row["id"], "paused")
            imported += int(created)
        return imported

    def count(self) -> int:
        self._ensure_schema()
        with sqlite_connection(self.db_path) as conn:
            row = conn.execute("SELECT COUNT(*) AS count FROM watch_targets").fetchone()
        return int(row["count"] if row else 0)

    def list_all(self) -> list[dict]:
        self._ensure_schema()
        with sqlite_connection(self.db_path) as conn:
            rows = conn.execute("SELECT * FROM watch_targets ORDER BY id ASC").fetchall()
        return [_row_payload(row) for row in rows]

    def statuses(self, item_ids: Iterable[str]) -> dict[str, dict]:
        ids = list(dict.fromkeys(str(item_id).strip() for item_id in item_ids if str(item_id).strip()))
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        self._ensure_schema()
        with sqlite_connection(self.db_path) as conn:
            rows = conn.execute(
                f"SELECT * FROM watch_targets WHERE source_item_id IN ({placeholders}) ORDER BY id ASC",
                tuple(ids),
            ).fetchall()
        result: dict[str, dict] = {}
        for row in rows:
            payload = _row_payload(row)
            result.setdefault(payload["source_item_id"], payload)
        return result

    def set_status(self, target_id: int, status: str) -> dict | None:
        if status not in VALID_TARGET_STATUSES:
            raise ValueError("invalid watch target status")
        self._ensure_schema()
        now = _utc_now()
        with sqlite_connection(self.db_path) as conn:
            conn.execute(
                "UPDATE watch_targets SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, int(target_id)),
            )
            row = conn.execute(
                "SELECT * FROM watch_targets WHERE id = ?", (int(target_id),)
            ).fetchone()
            conn.commit()
        return _row_payload(row) if row is not None else None
