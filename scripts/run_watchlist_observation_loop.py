from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.infrastructure.config.settings import ScraperSettings, WatchlistSettings
from src.services.watchlist_service import WatchlistService, resolve_account_state_file


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def report_is_successful(report: dict[str, Any]) -> bool:
    return (
        report.get("stop_reason") == "completed"
        and report.get("failed") == 0
        and report.get("targets_total") == 1
        and report.get("fetched") == 1
        and not report.get("errors")
    )


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def git_head() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout.strip()


async def run_loop(args: argparse.Namespace) -> int:
    evidence_dir = args.evidence_dir.resolve()
    rounds_path = evidence_dir / "rounds.jsonl"
    readback_path = evidence_dir / "observation-readback.json"
    stop_path = evidence_dir / "STOP"
    if rounds_path.exists() or readback_path.exists():
        raise RuntimeError(f"证据目录已包含运行结果: {evidence_dir}")

    settings = WatchlistSettings().model_copy(
        update={"enabled": True, "source": "local", "max_items": 1}
    )
    state_file = resolve_account_state_file(ScraperSettings().state_file)
    head = git_head()
    window_started_at = utc_now()
    started_monotonic = time.monotonic()
    manifest = {
        "schema_version": 1,
        "status": "RUNNING",
        "pid": os.getpid(),
        "head": head,
        "window_started_at": window_started_at,
        "interval_seconds": args.interval_seconds,
        "mode": "continuous_scheduled_collection",
        "configuration": {
            "source": settings.source,
            "targets_file": settings.targets_file,
            "state_file": state_file,
            "headless": settings.headless,
            "max_items": settings.max_items,
            "max_runtime_seconds": settings.max_runtime_seconds,
            "writeback_enabled": settings.writeback_enabled,
            "media_writeback_enabled": settings.media_writeback_enabled,
            "media_proxy_enabled": settings.media_proxy_enabled,
        },
    }
    write_json(evidence_dir / "manifest.json", manifest)

    service = WatchlistService(settings)
    successful_rounds = 0
    while True:
        if stop_path.exists():
            write_json(
                readback_path,
                {
                    **manifest,
                    "status": "STOPPED",
                    "finished_at": utc_now(),
                    "successful_rounds": successful_rounds,
                },
            )
            return 0

        round_started = utc_now()
        round_monotonic = time.monotonic()
        try:
            report = await service.run_once()
            success = report_is_successful(report)
            round_record = {
                "schema_version": 1,
                "round_index": successful_rounds + 1,
                "started_at": round_started,
                "finished_at": utc_now(),
                "duration_seconds": round(time.monotonic() - round_monotonic, 3),
                "status": "SUCCESS" if success else "FAILED",
                "report": report,
            }
        except Exception as exc:  # noqa: BLE001 - terminal evidence must survive a failed round
            success = False
            round_record = {
                "schema_version": 1,
                "round_index": successful_rounds + 1,
                "started_at": round_started,
                "finished_at": utc_now(),
                "duration_seconds": round(time.monotonic() - round_monotonic, 3),
                "status": "FAILED",
                "error": {"type": type(exc).__name__, "message": str(exc)[:500]},
            }
        append_jsonl(rounds_path, round_record)

        if not success:
            write_json(
                readback_path,
                {
                    **manifest,
                    "status": "INTERRUPTED",
                    "finished_at": utc_now(),
                    "successful_rounds": successful_rounds,
                    "failed_round": round_record,
                },
            )
            return 1

        successful_rounds += 1
        elapsed_seconds = time.monotonic() - started_monotonic
        write_json(
            readback_path,
            {
                **manifest,
                "status": "RUNNING",
                "updated_at": utc_now(),
                "elapsed_seconds": round(elapsed_seconds, 3),
                "successful_rounds": successful_rounds,
                "last_round": round_record,
            },
        )

        next_due = started_monotonic + successful_rounds * args.interval_seconds
        while not stop_path.exists() and time.monotonic() < next_due:
            await asyncio.sleep(min(5.0, next_due - time.monotonic()))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="运行可审计的单目标 watchlist 连续观察。")
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--interval-seconds", type=int, default=1800)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.interval_seconds < 1:
        raise SystemExit("interval-seconds 必须为正整数")
    return asyncio.run(run_loop(args))


if __name__ == "__main__":
    raise SystemExit(main())
