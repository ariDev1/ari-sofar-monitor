"""Immutable records for raw and decoded evidence."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class BlockResult:
    name: str
    address: int
    count: int
    request_started_at: datetime
    response_received_at: datetime | None
    latency_ms: float | None
    raw: tuple[int, ...] | None
    outcome: str
    error: str | None = None
    decoding_outcome: str = "not_run"
    storage_outcome: str = "not_attempted"
    decoding_error: str | None = None
    storage_error: str | None = None
    error_category: str | None = None


@dataclass(frozen=True)
class DecodedMeasurement:
    measurement_id: str
    raw_address: int
    raw_words: tuple[int, ...]
    value: int | float
    unit: str
    decoder_version: str
    semantic_status: str


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def json_safe(value: Any) -> Any:
    return value
