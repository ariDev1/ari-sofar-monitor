"""Monitor transport consuming authenticated local-acquisition snapshots.

Shared blocks are served from the local owner's latest snapshot with original
timestamps/provenance.  Blocks outside the shared snapshot are requested through
the owner's read-only on-demand proxy so the workstation never competes with
Omarchy for the RS485 channel.  No register writes exist.
"""
from __future__ import annotations

from datetime import datetime, timezone
import threading
import time
from typing import Any, Callable, Mapping

from .base import RegisterTransport
from .errors import TransportConfigurationError, TransportError
from ..gateway.security import load_owner_only_token
from ..local_acquisition.client import SnapshotClient, SnapshotClientError


class SharedSnapshotTransportError(TransportError):
    def __init__(self, message: str, *, category: str = "snapshot_unavailable"):
        super().__init__(message)
        self.category = category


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


class SharedSnapshotTransport(RegisterTransport):
    def __init__(self, address: str, *, port: int = 18082,
                 token_file: str | None = None,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 4.0,
                 expected_device_id: str = "inverter_home",
                 client: Any | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None,
                 snapshot_cache_ttl_s: float = 0.5,
                 snapshot_negative_cache_s: float = 0.5):
        if not isinstance(expected_device_id, str) or not expected_device_id.strip():
            raise TransportConfigurationError(
                "shared_snapshot expected_device_id must be a non-empty string")
        expected_device_id = expected_device_id.strip()
        self.address = address
        self.port = int(port)
        self.use_tls = bool(use_tls)
        self.ca_file = ca_file
        self.network_timeout_s = float(network_timeout_s)
        self.expected_device_id = expected_device_id
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        if isinstance(snapshot_cache_ttl_s, bool) or \
                not isinstance(snapshot_cache_ttl_s, (int, float)) or \
                snapshot_cache_ttl_s < 0:
            raise TransportConfigurationError(
                "snapshot_cache_ttl_s must be a non-negative number")
        if isinstance(snapshot_negative_cache_s, bool) or \
                not isinstance(snapshot_negative_cache_s, (int, float)) or \
                snapshot_negative_cache_s < 0:
            raise TransportConfigurationError(
                "snapshot_negative_cache_s must be a non-negative number")
        self.snapshot_cache_ttl_s = float(snapshot_cache_ttl_s)
        self.snapshot_negative_cache_s = float(snapshot_negative_cache_s)
        if client is not None:
            self.client = client
        else:
            if token_file is None:
                raise TransportConfigurationError("token_file is required")
            try:
                token = load_owner_only_token(token_file)
            except Exception as exc:
                raise TransportConfigurationError(str(exc)) from exc
            self.client = SnapshotClient(
                address, port=self.port, token=token, use_tls=self.use_tls,
                ca_file=self.ca_file, network_timeout_s=self.network_timeout_s,
                expected_device_id=expected_device_id)
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._snapshot: dict[str, Any] | None = None
        self._fetched_mono: float | None = None
        self._fetching = False
        self._last_failure: tuple[float, SharedSnapshotTransportError] | None = None
        self._provenance: dict[tuple[int, int], dict[str, Any]] = {}
        self._closed = False
        self.statistics = {
            "snapshot_fetches": 0,
            "shared_block_reads": 0,
            "on_demand_reads": 0,
            "on_demand_failures": 0,
            "snapshot_errors": 0,
            "stale_blocks": 0,
        }

    def _now_wall(self) -> datetime:
        value = self.wall_clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _refresh(self, *, force: bool = False) -> dict[str, Any]:
        """Single-flight snapshot refresh with completion-based cache TTL.

        Concurrent readers wait for one in-flight fetch instead of issuing
        duplicate requests.  Timeout/unavailable failures are negatively
        cached for a short bounded interval so a failed cycle cannot turn
        into a retry storm.  The last successful snapshot buffer/provenance is
        retained for diagnostics but is never served as if it were fresh after
        a failed refresh; the next successful refresh replaces it.
        """
        while True:
            with self._condition:
                now = self.clock()
                if not force and self._last_failure is not None:
                    failed_mono, failure = self._last_failure
                    if now - failed_mono < self.snapshot_negative_cache_s:
                        raise SharedSnapshotTransportError(
                            str(failure), category=failure.category) from failure
                    self._last_failure = None
                if not force and self._snapshot is not None and \
                        self._fetched_mono is not None and \
                        now - self._fetched_mono <= self.snapshot_cache_ttl_s:
                    return self._snapshot
                if self._fetching:
                    self._condition.wait()
                    continue
                self._fetching = True
                break
        try:
            try:
                snapshot = self.client.fetch_snapshot()
            except SnapshotClientError as exc:
                raise SharedSnapshotTransportError(
                    str(exc), category=exc.category) from exc
            if not isinstance(snapshot, dict) or \
                    not isinstance(snapshot.get("blocks"), dict):
                raise SharedSnapshotTransportError(
                    "invalid snapshot payload",
                    category="snapshot_invalid_response")
            if snapshot.get("device_id") != self.expected_device_id:
                raise SharedSnapshotTransportError(
                    "snapshot device identity mismatch",
                    category="snapshot_identity_mismatch")
        except SharedSnapshotTransportError as failure:
            with self._condition:
                self.statistics["snapshot_errors"] += 1
                self._last_failure = (self.clock(), failure)
                # Keep the last successful snapshot buffer (and provenance)
                # for diagnostics/raw evidence, but expire it as a cache entry.
                self._fetched_mono = None
                self._fetching = False
                self._condition.notify_all()
            raise
        except Exception as exc:
            failure = SharedSnapshotTransportError(
                f"snapshot fetch failed: {type(exc).__name__}: {exc}",
                category="snapshot_unavailable")
            with self._condition:
                self.statistics["snapshot_errors"] += 1
                self._last_failure = (self.clock(), failure)
                self._fetched_mono = None
                self._fetching = False
                self._condition.notify_all()
            raise failure from exc
        with self._condition:
            self._snapshot = snapshot
            # Timestamp after fetch completion so a slow (>TTL) fetch still
            # provides a full TTL of cache service once it arrives.
            self._fetched_mono = self.clock()
            self._last_failure = None
            self.statistics["snapshot_fetches"] += 1
            self._fetching = False
            self._condition.notify_all()
        return snapshot

    @staticmethod
    def _find_block(snapshot: Mapping[str, Any], address: int,
                    count: int) -> tuple[dict[str, Any] | None, int]:
        for block in snapshot.get("blocks", {}).values():
            if not isinstance(block, dict):
                continue
            block_address = block.get("address")
            block_count = block.get("count")
            if isinstance(block_address, int) and isinstance(block_count, int) \
                    and block_address <= address and \
                    address + count <= block_address + block_count:
                return block, address - block_address
        return None, 0

    def _record_open_provenance(self, address: int, count: int,
                                metadata: Mapping[str, Any]) -> None:
        self._provenance[(address, count)] = dict(metadata)

    def read_holding_registers(self, register_addr: int, quantity: int) -> list[int]:
        if isinstance(register_addr, bool) or not isinstance(register_addr, int) or \
                not 0 <= register_addr <= 65535:
            raise TransportConfigurationError("register address must be 0..65535")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or \
                not 1 <= quantity <= 125:
            raise TransportConfigurationError("quantity must be 1..125")
        if self._closed:
            raise SharedSnapshotTransportError(
                "shared snapshot transport is closed",
                category="snapshot_unavailable")
        with self._lock:
            snapshot = self._refresh()
            block, offset = self._find_block(snapshot, register_addr, quantity)
            if block is not None:
                outcome = block.get("outcome")
                if outcome != "success" or not block.get("fresh"):
                    if outcome == "success":
                        self.statistics["stale_blocks"] += 1
                        raise SharedSnapshotTransportError(
                            "shared snapshot block is stale",
                            category="snapshot_stale")
                    if outcome in ("not_acquired", "stale"):
                        self.statistics["stale_blocks"] += 1
                        raise SharedSnapshotTransportError(
                            "shared snapshot block is stale or not acquired yet",
                            category="snapshot_stale")
                    if outcome == "device_refused":
                        raise SharedSnapshotTransportError(
                            str(block.get("limitation") or
                                block.get("error") or
                                "device refused block with Modbus exception 0x03"),
                            category="device_refused")
                    raise SharedSnapshotTransportError(
                        str(block.get("error") or f"shared block outcome {outcome}"),
                        category=block.get("error_category") or "snapshot_block_failed")
                raw = block.get("raw_words")
                if not isinstance(raw, list) or len(raw) < offset + quantity:
                    raise SharedSnapshotTransportError(
                        "shared snapshot raw words unavailable/malformed",
                        category="snapshot_invalid_response")
                response_at = _parse_ts(block.get("response_received_at"))
                max_age = block.get("max_age_s")
                if (response_at is None or
                        isinstance(max_age, bool) or
                        not isinstance(max_age, (int, float)) or
                        not max_age > 0):
                    raise SharedSnapshotTransportError(
                        "shared snapshot block freshness metadata is missing or invalid",
                        category="snapshot_invalid_response")
                age_s = max(
                    0.0, (self._now_wall() - response_at).total_seconds())
                if age_s > max_age:
                    self.statistics["stale_blocks"] += 1
                    raise SharedSnapshotTransportError(
                        f"shared snapshot block age {age_s:.3f}s exceeds {max_age}s",
                        category="snapshot_stale")
                self._record_open_provenance(register_addr, quantity, {
                    "source": "local_acquisition_snapshot",
                    "request_started_at": block.get("request_started_at"),
                    "response_received_at": block.get("response_received_at"),
                    "latency_ms": block.get("latency_ms"),
                    "snapshot_sequence": block.get("observed_sequence"),
                    "age_s": age_s,
                    "provenance": block.get("provenance"),
                })
                self.statistics["shared_block_reads"] += 1
                return list(raw[offset:offset + quantity])

            # Not in shared snapshot: coordinate read-only diagnostics through
            # the local owner's timing-aware proxy (never call gateway directly).
            try:
                result = self.client.request_read(
                    register_addr, quantity,
                    timeout_s=self.network_timeout_s)
            except SnapshotClientError as exc:
                self.statistics["on_demand_failures"] += 1
                raise SharedSnapshotTransportError(
                    str(exc), category=exc.category) from exc
            if result.get("request_status") != "success":
                self.statistics["on_demand_failures"] += 1
                raise SharedSnapshotTransportError(
                    str(result.get("error") or "on-demand read failed"),
                    category=str(result.get("error_category") or
                                 "snapshot_on_demand_failed"))
            raw = result.get("raw_words")
            if not isinstance(raw, list) or len(raw) != quantity:
                self.statistics["on_demand_failures"] += 1
                raise SharedSnapshotTransportError(
                    "on-demand read returned invalid raw words",
                    category="snapshot_invalid_response")
            self._record_open_provenance(register_addr, quantity, {
                "source": "local_acquisition_on_demand",
                "request_started_at": result.get("request_started_at"),
                "response_received_at": result.get("response_received_at"),
                "latency_ms": result.get("latency_ms"),
                "snapshot_sequence": result.get("snapshot_sequence"),
                "provenance": result.get("provenance"),
            })
            self.statistics["on_demand_reads"] += 1
            return list(raw)

    def fetch_history(self, **kwargs: Any) -> dict[str, Any]:
        """Read bounded history from the same authenticated local owner."""
        fetch = getattr(self.client, "fetch_history", None)
        if not callable(fetch):
            raise SharedSnapshotTransportError(
                "local snapshot client does not expose history",
                category="snapshot_invalid_response")
        try:
            return fetch(**kwargs)
        except SnapshotClientError as exc:
            raise SharedSnapshotTransportError(
                str(exc), category=exc.category) from exc

    def snapshot_provenance(self, address: int,
                            count: int) -> dict[str, Any] | None:
        with self._lock:
            value = self._provenance.get((address, count))
            return dict(value) if value is not None else None

    def diagnostics(self) -> dict[str, Any]:
        with self._lock:
            snapshot = self._snapshot or {}
            return {
                "transport": "shared_snapshot",
                "address": self.address,
                "port": self.port,
                "use_tls": self.use_tls,
                "expected_device_id": self.expected_device_id,
                "snapshot_sequence": snapshot.get("sequence"),
                "snapshot_generated_at": snapshot.get("generated_at"),
                "statistics": dict(self.statistics),
                "connected": not self._closed,
                "disconnected": self._closed,
                "retries_performed": 0,
                "write_capability": False,
            }

    def disconnect(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            close = getattr(self.client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
