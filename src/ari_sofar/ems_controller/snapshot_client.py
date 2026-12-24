"""Read-only shadow controller adapter consuming local acquisition snapshots."""
from __future__ import annotations

from datetime import datetime, timezone
import time
from typing import Any, Callable

from .client import ReadOutcome
from .config import SnapshotSourceConfig
from ..local_acquisition.client import SnapshotClient, SnapshotClientError


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class SnapshotReadClient:
    """Snapshot-only client (no gateway access, no on-demand read requests)."""

    CACHE_TTL_S = 0.5

    def __init__(self, config: SnapshotSourceConfig, *,
                 client: Any | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None):
        self.config = config
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.client = client if client is not None else SnapshotClient(
            config.address, port=config.port, token_file=config.token_file,
            use_tls=config.use_tls, ca_file=config.ca_file,
            network_timeout_s=config.network_timeout_s)
        self._snapshot: dict[str, Any] | None = None
        self._fetched_mono: float | None = None
        self._lock = __import__("threading").RLock()
        self.last_snapshot_metadata: dict[str, Any] | None = None
        self.last_error: str | None = None
        self._closed = False

    def _load(self) -> dict[str, Any]:
        now = self.clock()
        if self._snapshot is not None and self._fetched_mono is not None and \
                now - self._fetched_mono <= self.CACHE_TTL_S:
            return self._snapshot
        try:
            snapshot = self.client.fetch_snapshot()
        except SnapshotClientError as exc:
            self._snapshot = None
            self._fetched_mono = None
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise
        if not isinstance(snapshot, dict):
            raise SnapshotClientError("snapshot must be an object",
                                      category="snapshot_invalid_response")
        self._snapshot = snapshot
        self._fetched_mono = now
        self.last_error = None
        self.last_snapshot_metadata = {
            "sequence": snapshot.get("sequence"),
            "generated_at": snapshot.get("generated_at"),
            "cycle_started_at": snapshot.get("cycle_started_at"),
            "cycle_completed_at": snapshot.get("cycle_completed_at"),
            "device_id": snapshot.get("device_id"),
            "communication_outcome": snapshot.get("communication_outcome"),
            "paused_for_ownership": snapshot.get("paused_for_ownership"),
            "ownership": snapshot.get("ownership"),
            "gateway": snapshot.get("gateway"),
        }
        return snapshot

    @staticmethod
    def _find_block(snapshot: dict[str, Any], address: int,
                    count: int) -> tuple[dict[str, Any] | None, int]:
        blocks = snapshot.get("blocks") or {}
        for block in blocks.values():
            if not isinstance(block, dict):
                continue
            b_address = block.get("address")
            b_count = block.get("count")
            if not isinstance(b_address, int) or not isinstance(b_count, int):
                continue
            if b_address <= address and address + count <= b_address + b_count:
                return block, address - b_address
        return None, 0

    def read(self, address: int, count: int) -> ReadOutcome:
        if self._closed:
            return ReadOutcome(False, None, "snapshot_unavailable",
                               "snapshot read client is closed",
                               retryable_communication_error=True)
        with self._lock:
            try:
                snapshot = self._load()
            except SnapshotClientError as exc:
                return ReadOutcome(
                    False, None, exc.category, str(exc)[:500],
                    retryable_communication_error=True,
                    source="local_acquisition_snapshot")
            block, offset = self._find_block(snapshot, address, count)
            if block is None:
                return ReadOutcome(
                    False, None, "snapshot_block_missing",
                    f"block {address:#06x}/{count} not present in local snapshot",
                    retryable_communication_error=False,
                    source="local_acquisition_snapshot",
                    snapshot_sequence=snapshot.get("sequence"))
            if block.get("outcome") != "success" or not block.get("fresh"):
                outcome = block.get("outcome") or "not_acquired"
                category = ("snapshot_stale" if outcome == "stale"
                            else block.get("error_category")
                            or "snapshot_block_failed")
                return ReadOutcome(
                    False, None, category,
                    block.get("error") or f"snapshot block outcome {outcome}",
                    retryable_communication_error=(
                        category in ("snapshot_stale", "snapshot_unavailable")
                        or outcome == "communication_error"),
                    source="local_acquisition_snapshot",
                    snapshot_sequence=block.get("observed_sequence"),
                    provenance=block.get("provenance"))
            raw = block.get("raw_words")
            if not isinstance(raw, list) or len(raw) < offset + count or any(
                    isinstance(word, bool) or not isinstance(word, int) or
                    not 0 <= word <= 0xFFFF for word in raw):
                return ReadOutcome(
                    False, None, "snapshot_invalid_response",
                    "snapshot block raw words are invalid",
                    retryable_communication_error=False,
                    source="local_acquisition_snapshot",
                    snapshot_sequence=block.get("observed_sequence"))
            response_at = _parse_ts(block.get("response_received_at"))
            age_s = None
            if response_at is not None:
                now_wall = self.wall_clock()
                if now_wall.tzinfo is None:
                    now_wall = now_wall.replace(tzinfo=timezone.utc)
                age_s = max(0.0, (now_wall - response_at).total_seconds())
            max_age = block.get("max_age_s")
            if age_s is not None and isinstance(max_age, (int, float)) and \
                    age_s > max_age:
                return ReadOutcome(
                    False, None, "snapshot_stale",
                    f"snapshot block age {age_s:.3f}s exceeds {max_age}s",
                    retryable_communication_error=True,
                    source="local_acquisition_snapshot",
                    snapshot_sequence=block.get("observed_sequence"),
                    request_started_at=block.get("request_started_at"),
                    response_received_at=block.get("response_received_at"),
                    latency_ms=block.get("latency_ms"),
                    age_s=age_s, provenance=block.get("provenance"))
            return ReadOutcome(
                True, list(raw[offset:offset + count]), source="local_acquisition_snapshot",
                request_started_at=block.get("request_started_at"),
                response_received_at=block.get("response_received_at"),
                latency_ms=block.get("latency_ms"),
                snapshot_sequence=block.get("observed_sequence"),
                age_s=age_s, provenance=block.get("provenance"))

    def close(self) -> None:
        self._closed = True
        close = getattr(self.client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
