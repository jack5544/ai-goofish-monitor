"""S2 收尾：把本地暂存观测自动回写到自研 `observations.v2`。

默认不实例化（`WATCHLIST_WRITEBACK_ENABLED=false`）。开启后每次采集运行结束
按空间分批发送 pending 行；成功标记 delivered，失败保留 pending 并记录错误码，
下一次运行会重试。任何失败只进入运行报告的 `writeback` 段，不改变采集结果。
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

from src.services.watchlist_writeback import ObservationWritebackError


def _remote_ids(written: Any, expected: int) -> list[int] | None:
    """从回写响应提取自研观测 ID；结构不符时返回 None（仍标记投递成功）。"""
    if not isinstance(written, Mapping):
        return None
    results = written.get("results")
    if not isinstance(results, list) or len(results) != expected:
        return None
    ids: list[int] = []
    for result in results:
        if not isinstance(result, Mapping):
            return None
        observation_id = result.get("observation_id")
        if (
            isinstance(observation_id, bool)
            or not isinstance(observation_id, int)
            or observation_id <= 0
        ):
            return None
        ids.append(observation_id)
    return ids


class ObservationWritebackCoordinator:
    def __init__(
        self,
        store: Any,
        writer: Any,
        *,
        batch_size: int = 20,
        pending_limit: int = 500,
    ) -> None:
        self.store = store
        self.writer = writer
        self.batch_size = max(1, min(int(batch_size), 50))
        self.pending_limit = max(1, min(int(pending_limit), 1000))

    async def flush(self) -> dict[str, Any]:
        rows = self.store.list_pending(limit=self.pending_limit)
        groups: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        for row in rows:
            groups.setdefault(str(row["space_id"]), []).append(row)

        summary: dict[str, Any] = {
            "attempted": 0,
            "delivered": 0,
            "failed": 0,
            "spaces": len(groups),
            "errors": [],
        }
        for space_id, space_rows in groups.items():
            for start in range(0, len(space_rows), self.batch_size):
                batch = space_rows[start : start + self.batch_size]
                ids = [int(row["id"]) for row in batch]
                try:
                    written = await self.writer.write(space_id, batch)
                except ObservationWritebackError as exc:
                    self.store.mark_error(ids, exc.code)
                    summary["attempted"] += len(batch)
                    summary["failed"] += len(batch)
                    summary["errors"].append(
                        {
                            "space_id": space_id,
                            "code": exc.code,
                            "message": exc.message,
                        }
                    )
                    break
                except Exception as exc:  # noqa: BLE001 - 失败必须可见且不泄漏细节
                    self.store.mark_error(ids, "writeback_failed")
                    summary["attempted"] += len(batch)
                    summary["failed"] += len(batch)
                    summary["errors"].append(
                        {
                            "space_id": space_id,
                            "code": "writeback_failed",
                            "message": type(exc).__name__,
                        }
                    )
                    break
                else:
                    self.store.mark_delivered(
                        ids, remote_observation_ids=_remote_ids(written, len(batch))
                    )
                    summary["attempted"] += len(batch)
                    summary["delivered"] += len(batch)
        return summary