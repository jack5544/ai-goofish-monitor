"""Immutable supplier rate cards. Amounts are stored and settled in RMB micro-units."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import httpx

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.wallet_service import MICRO


MULTIPLIER_BPS = 15_000
_RATE = re.compile(r"[0-9]{1,7}(?:\.[0-9]{1,8})?")


def provider_identity(base_url: str) -> tuple[str, str]:
    """Match route configuration without storing URL credentials or query parameters."""
    try:
        endpoint = httpx.URL(base_url.strip()).copy_with(fragment=None)
        if endpoint.scheme not in ("http", "https") or not endpoint.host:
            raise ValueError()
        port = endpoint.port
    except (httpx.InvalidURL, ValueError):
        raise ValueError("请先填写有效的模型 API 地址。") from None
    hostname = endpoint.raw_host.decode("ascii").lower()
    default_port = 443 if endpoint.scheme == "https" else 80
    authority = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None and port != default_port:
        authority += f":{port}"
    path, separator, query = endpoint.raw_path.partition(b"?")
    key = f"{endpoint.scheme}://{authority}{path.decode().rstrip('/')}{separator.decode()}{query.decode()}"
    return hashlib.sha256(key.encode()).hexdigest(), hostname


def normalize_rate(rate: str | None) -> str | None:
    if rate is None:
        return None
    value = rate.strip()
    if not _RATE.fullmatch(value):
        raise ValueError("费率应为非负人民币金额，最多八位小数。")
    return format(Decimal(value).normalize(), "f")


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cached_tokens: int = 0
    images: int | None = None

    def __post_init__(self):
        counters = [self.input_tokens, self.output_tokens, self.cached_tokens]
        if self.images is not None:
            counters.append(self.images)
        if any(type(value) is not int or value < 0 or value > 10**12 for value in counters):
            raise ValueError("invalid usage counters")
        if self.cached_tokens > self.input_tokens:
            raise ValueError("cached tokens exceed input tokens")


@dataclass(frozen=True)
class RateCard:
    id: int
    provider_key: str
    provider_host: str
    model: str
    input_rate: str
    output_rate: str
    cached_rate: str | None
    image_rate: str | None
    multiplier_bps: int
    actor: str
    created_at: str
    input_token_bound: int | None = None

    def exact_micro_cost(self, usage: Usage, *, had_images=False) -> Decimal | None:
        """Rates for tokens are yuan per million, so each token contributes that many micro-yuan."""
        if had_images and self.image_rate is not None and usage.images is None:
            return None
        cached_rate = Decimal(self.cached_rate if self.cached_rate is not None else self.input_rate)
        amount = (
            Decimal(self.input_rate) * (usage.input_tokens - usage.cached_tokens)
            + cached_rate * usage.cached_tokens
            + Decimal(self.output_rate) * usage.output_tokens
        )
        if self.image_rate is not None and usage.images is not None:
            amount += Decimal(self.image_rate) * usage.images * MICRO
        return amount

    def costs(self, usage: Usage, *, had_images=False) -> tuple[int, int] | None:
        micro = self.exact_micro_cost(usage, had_images=had_images)
        if micro is None:
            return None
        return (
            int(micro.quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
            int((micro * self.multiplier_bps / 10_000).quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
        )


class AIPricingService:
    def __init__(self, db_path: str | None = None):
        self.db_path = db_path

    def save(self, base_url, model, actor, *, input_rate, output_rate, cached_rate=None, image_rate=None, input_token_bound=None):
        key, host = provider_identity(base_url)
        model = model.strip()
        if not model or len(model) > 160:
            raise ValueError("请先填写有效的模型名称。")
        rates = tuple(map(normalize_rate, (input_rate, output_rate, cached_rate, image_rate)))
        if rates[0] is None or rates[1] is None:
            raise ValueError("请填写输入和输出费率。")
        if input_token_bound is not None and (type(input_token_bound) is not int or not 0 < input_token_bound <= 10**12):
            raise ValueError("请填写已核对的供应商输入 Token 上界。")
        with sqlite_connection(self.db_path) as conn:
            init_schema(conn)
            row_id = conn.execute(
                """INSERT INTO ai_price_versions(provider_key, provider_host, model, input_rate,
                           output_rate, cached_rate, image_rate, multiplier_bps, actor, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (key, host, model, *rates, MULTIPLIER_BPS, actor, datetime.now(timezone.utc).isoformat()),
            ).lastrowid
            if input_token_bound is not None:
                conn.execute("INSERT INTO ai_price_bounds VALUES (?, ?)", (row_id, input_token_bound))
            row = conn.execute("SELECT * FROM ai_price_versions WHERE id = ?", (row_id,)).fetchone()
            conn.commit()
            return RateCard(**dict(row), input_token_bound=input_token_bound)

    def active(self, base_url: str, model: str) -> RateCard | None:
        try:
            key, _ = provider_identity(base_url)
        except ValueError:
            return None
        with sqlite_connection(self.db_path) as conn:
            init_schema(conn)
            row = conn.execute(
                """SELECT p.*, b.input_token_bound FROM ai_price_versions p
                   LEFT JOIN ai_price_bounds b ON b.price_version_id = p.id
                   WHERE p.provider_key = ? AND p.model = ? ORDER BY p.id DESC LIMIT 1""",
                (key, model.strip()),
            ).fetchone()
            return RateCard(**dict(row)) if row else None
