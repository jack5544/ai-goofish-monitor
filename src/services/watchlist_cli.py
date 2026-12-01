"""显式运行一次控制台跟踪清单；用于本地操作与真实闲鱼 smoke。"""
from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, Callable

from src.infrastructure.config.settings import WatchlistSettings
from src.services.watchlist_service import WatchlistService


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("必须是正整数") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("必须是正整数")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="显式运行一次控制台 watchlist（默认强制启用，不依赖 WATCHLIST_ENABLED）。"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只加载并校验跟踪清单，不抓取详情。",
    )
    parser.add_argument(
        "--max-items",
        type=_positive_int,
        help="覆盖本次最多抓取条数。",
    )
    parser.add_argument(
        "--source",
        choices=("local", "self_built"),
        help="覆盖本次跟踪清单来源。",
    )
    return parser


async def run(
    args: argparse.Namespace,
    *,
    settings: WatchlistSettings | None = None,
    service_factory: Callable[[WatchlistSettings], WatchlistService] = WatchlistService,
) -> dict[str, Any]:
    overrides: dict[str, Any] = {"enabled": True}
    if args.max_items is not None:
        overrides["max_items"] = args.max_items
    if args.source:
        overrides["source"] = args.source
    effective = (settings or WatchlistSettings()).model_copy(update=overrides)
    service = service_factory(effective)

    if args.dry_run:
        targets = await service.load_targets()
        return {
            "dry_run": True,
            "source": effective.source,
            "targets_total": len(targets),
            "targets": [asdict(target) for target in targets],
        }
    return await service.run_once()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = asyncio.run(run(args))
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())