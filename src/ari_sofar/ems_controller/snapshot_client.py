"""Read-only shadow controller adapter consuming local acquisition snapshots."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import time
from typing import Any, Callable, Mapping
import uuid

from .client import ReadOutcome, read_outcome_with_retry
from .config import SnapshotSourceConfig
from .timestamp_integrity import (
    check_evidence_timestamps, check_snapshot_generated_at, parse_timestamp,
)
from ..local_acquisition.client import SnapshotClient, SnapshotClientError


def _parse_ts(value: str | None) -> datetime | None:
    return parse_timestamp(value)


def _nonempty_identity(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _on_demand_identity_error(
        result: Mapping[str, Any], *, request_id: str, address: int,
        quantity: int, expected_device_id: str | None,
        expected_gateway_session_id: str | None) -> str | None:
    """Validate response binding before accepting on-demand raw words."""
    if not _nonempty_identity(request_id) or \
            result.get("request_id") != request_id:
        return "on-demand read request_id mismatch"
    response_address = result.get("address")
    if not isinstance(response_address, int) or \
            isinstance(response_address, bool) or response_address != address:
        return "on-demand read address mismatch"
    response_quantity = result.get("quantity")
    if not isinstance(response_quantity, int) or \
            isinstance(response_quantity, bool) or \
            response_quantity != quantity:
        return "on-demand read quantity mismatch"
    provenance = result.get("provenance")
    if not isinstance(provenance, Mapping):
        return "on-demand read device provenance missing"
    device_id = provenance.get("device_id")
    if not _nonempty_identity(device_id) or (
            expected_device_id is not None and
            device_id != expected_device_id):
        return "on-demand read device provenance mismatch"
    session = provenance.get("gateway_session_id")
    if not _nonempty_identity(session) or (
            expected_gateway_session_id is not None and
            session != expected_gateway_session_id):
        return "on-demand read gateway session mismatch"
    return None


class SnapshotReadClient:
    """Snapshot client with bounded partial-mask fallback for supported ranges.

    Complete fresh snapshot blocks are always used without on-demand traffic.
    When local acquisition explicitly skipped a multiword block because only a
    subset of addresses is mask-supported (``unsupported_by_mask``), a request
    contained entirely inside that block's declared ``supported_addresses`` may
    be read through the authenticated local-acquisition on-demand endpoint.
    Unsupported addresses are never requested and no direct gateway/serial
    access exists here.
    """

    CACHE_TTL_S = 0.5
    handles_transient_read_retry = True
    RETRYABLE_ON_DEMAND = frozenset({
        "communication_error", "timeout", "connection_lost",
        "connection_error", "gateway_unavailable", "gateway_timeout",
        "network_timeout", "gateway_busy", "on_demand_timeout",
        "on_demand_failed", "snapshot_unavailable", "snapshot_stale",
    })

    def __init__(self, config: SnapshotSourceConfig, *,
                 client: Any | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None,
                 expected_device_id: str | None = None):
        self.config = config
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.expected_device_id = (
            expected_device_id.strip()
            if isinstance(expected_device_id, str) and
            expected_device_id.strip() else None)
        self.client = client if client is not None else SnapshotClient(
            config.address, port=config.port, token_file=config.token_file,
            use_tls=config.use_tls, ca_file=config.ca_file,
            network_timeout_s=config.network_timeout_s,
            expected_device_id=self.expected_device_id or "inverter_home")
        if self.expected_device_id is None:
            expected = getattr(self.client, "expected_device_id", None)
            if isinstance(expected, str) and expected.strip():
                self.expected_device_id = expected.strip()
        self._snapshot: dict[str, Any] | None = None
        self._fetched_mono: float | None = None
        self._pinned_snapshot: dict[str, Any] | None = None
        self._pin_depth = 0
        self._lock = __import__("threading").RLock()
        self.last_snapshot_metadata: dict[str, Any] | None = None
        self.last_error: str | None = None
        self._closed = False

    @contextmanager
    def stable_snapshot(self):
        """Pin one coherent snapshot generation for a complete read session.

        A preflight evaluation must never mix mask/block/on-demand responses
        from different local-acquisition generations merely because the short
        read cache expired while a slow on-demand fallback was waiting.
        """
        self._lock.acquire()
        self._pin_depth += 1
        if self._pin_depth == 1:
            now = self.clock()
            if self._snapshot is not None and \
                    self._fetched_mono is not None and \
                    now - self._fetched_mono <= self.CACHE_TTL_S:
                self._pinned_snapshot = self._snapshot
            else:
                self._pinned_snapshot = None
                # The cached generation is already stale; the first read in
                # this session fetches one fresh completed snapshot and pins it
                # for every subsequent read in the same evaluation.
                self._fetched_mono = None
        try:
            yield self
        finally:
            self._pin_depth -= 1
            if self._pin_depth == 0:
                self._pinned_snapshot = None
            self._lock.release()

    @staticmethod
    def _snapshot_generation(snapshot: Mapping[str, Any] | None) -> int | None:
        if not isinstance(snapshot, Mapping):
            return None
        value = snapshot.get("sequence")
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    @staticmethod
    def _result_generation(result: Mapping[str, Any] | None) -> int | None:
        if not isinstance(result, Mapping):
            return None
        value = result.get("snapshot_sequence")
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    def pinned_publication(self):
        """Return the authenticated publication pinned for this evaluation."""
        if not self._pin_depth:
            raise RuntimeError("stable_snapshot required")
        return self._load()

    def _load(self) -> dict[str, Any]:
        if self._pin_depth > 0 and self._pinned_snapshot is not None:
            return self._pinned_snapshot
        now = self.clock()
        if self._pin_depth == 0 and self._snapshot is not None and \
                self._fetched_mono is not None and \
                now - self._fetched_mono <= self.CACHE_TTL_S:
            return self._snapshot
        try:
            snapshot = self.client.fetch_snapshot()
        except SnapshotClientError as exc:
            self._snapshot = None
            self._fetched_mono = None
            if self._pin_depth > 0:
                self._pinned_snapshot = None
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise
        if not isinstance(snapshot, dict):
            raise SnapshotClientError("snapshot must be an object",
                                      category="snapshot_invalid_response")
        if self.expected_device_id is not None and \
                snapshot.get("device_id") != self.expected_device_id:
            self._snapshot = None
            self._fetched_mono = None
            if self._pin_depth > 0:
                self._pinned_snapshot = None
            self.last_error = "snapshot device identity mismatch"
            raise SnapshotClientError(
                "snapshot device identity mismatch",
                category="snapshot_identity_mismatch")
        if self._snapshot_generation(snapshot) is None:
            self._snapshot = None
            self._fetched_mono = None
            if self._pin_depth > 0:
                self._pinned_snapshot = None
            self.last_error = "snapshot sequence is missing or invalid"
            raise SnapshotClientError(
                "snapshot sequence is missing or invalid",
                category="snapshot_invalid_response")
        generated = check_snapshot_generated_at(
            snapshot.get("generated_at"), now=self.wall_clock(),
            invalid_category="snapshot_invalid_response")
        if not generated.ok:
            self._snapshot = None
            self._fetched_mono = None
            if self._pin_depth > 0:
                self._pinned_snapshot = None
            self.last_error = generated.message
            raise SnapshotClientError(
                str(generated.message),
                category=generated.category or "snapshot_invalid_response")
        self._snapshot = snapshot
        self._fetched_mono = now
        if self._pin_depth > 0:
            self._pinned_snapshot = snapshot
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
    def _partial_supported(
            block: dict[str, Any], address: int, count: int) -> bool:
        """True only for a requested range inside declared partial support."""
        if block.get("outcome") != "unsupported_by_mask":
            return False
        capability = block.get("capability_mask")
        if not isinstance(capability, dict) or capability.get("partial") is not True:
            return False
        supported = block.get("supported_addresses")
        if not isinstance(supported, list):
            return False
        supported_set = {
            item for item in supported
            if isinstance(item, int) and not isinstance(item, bool)}
        return all(offset in supported_set
                   for offset in range(address, address + count))

    def _read_supported_partial(
            self, block: dict[str, Any], address: int, count: int
    ) -> ReadOutcome:
        snapshot = (self._pinned_snapshot if self._pin_depth > 0
                    else self._snapshot)
        base_generation = self._snapshot_generation(snapshot)
        proxy = getattr(self.client, "request_read", None)
        if not callable(proxy):
            return ReadOutcome(
                False, None, "unsupported_by_mask",
                block.get("error") or "snapshot block outcome unsupported_by_mask",
                retryable_communication_error=False,
                source="local_acquisition_snapshot",
                snapshot_sequence=block.get("observed_sequence"),
                snapshot_generation=base_generation,
                provenance=block.get("provenance"))
        block_provenance = block.get("provenance")
        block_provenance = (block_provenance
                            if isinstance(block_provenance, Mapping) else {})
        expected_device_id = (snapshot.get("device_id")
                              if isinstance(snapshot, Mapping) else None)
        block_device = block_provenance.get("device_id")
        if not _nonempty_identity(expected_device_id) or (
                block_device is not None and
                block_device != expected_device_id):
            return ReadOutcome(
                False, None, "invalid_response",
                "snapshot device provenance missing or inconsistent for "
                "on-demand binding",
                retryable_communication_error=False,
                source="local_acquisition_on_demand",
                snapshot_generation=base_generation,
                provenance=dict(block_provenance) or None)
        expected_sessions = []
        snapshot_gateway = (snapshot.get("gateway")
                            if isinstance(snapshot, Mapping) else None)
        if isinstance(snapshot_gateway, Mapping) and _nonempty_identity(
                snapshot_gateway.get("gateway_session_id")):
            expected_sessions.append(
                snapshot_gateway.get("gateway_session_id"))
        if _nonempty_identity(block_provenance.get("gateway_session_id")):
            expected_sessions.append(
                block_provenance.get("gateway_session_id"))
        if not expected_sessions or len(set(expected_sessions)) != 1:
            return ReadOutcome(
                False, None, "invalid_response",
                "snapshot gateway session missing or inconsistent for "
                "on-demand binding",
                retryable_communication_error=False,
                source="local_acquisition_on_demand",
                snapshot_generation=base_generation,
                provenance=dict(block_provenance) or None)
        expected_gateway_session_id = expected_sessions[0]
        request_id = str(uuid.uuid4())
        try:
            result = proxy(
                address, count, timeout_s=self.config.network_timeout_s,
                request_id=request_id)
        except SnapshotClientError as exc:
            category = str(exc.category or "on_demand_failed")
            return ReadOutcome(
                False, None, category, str(exc)[:500],
                retryable_communication_error=(
                    category in self.RETRYABLE_ON_DEMAND),
                source="local_acquisition_on_demand",
                snapshot_generation=None)
        except Exception as exc:  # noqa: BLE001 - classify proxy failure
            return ReadOutcome(
                False, None, "on_demand_failed",
                f"{type(exc).__name__}: {exc}"[:500],
                retryable_communication_error=True,
                source="local_acquisition_on_demand",
                snapshot_generation=None)
        if not isinstance(result, dict):
            return ReadOutcome(
                False, None, "invalid_response",
                "on-demand read response is not an object",
                retryable_communication_error=True,
                source="local_acquisition_on_demand",
                snapshot_generation=None)
        generation = self._result_generation(result)
        if result.get("request_status") != "success":
            category = str(
                result.get("error_category") or "on_demand_failed")
            return ReadOutcome(
                False, None, category,
                str(result.get("error") or "on-demand read failed")[:500],
                retryable_communication_error=(
                    category in self.RETRYABLE_ON_DEMAND),
                source="local_acquisition_on_demand",
                request_started_at=result.get("request_started_at"),
                response_received_at=result.get("response_received_at"),
                latency_ms=result.get("latency_ms"),
                snapshot_sequence=result.get("snapshot_sequence"),
                snapshot_generation=generation,
                provenance=(dict(result["provenance"])
                            if isinstance(result.get("provenance"), dict)
                            else None))
        identity_error = _on_demand_identity_error(
            result, request_id=request_id, address=address, quantity=count,
            expected_device_id=expected_device_id,
            expected_gateway_session_id=expected_gateway_session_id)
        if identity_error is not None:
            return ReadOutcome(
                False, None, "invalid_response", identity_error,
                retryable_communication_error=False,
                source="local_acquisition_on_demand",
                request_started_at=result.get("request_started_at"),
                response_received_at=result.get("response_received_at"),
                latency_ms=result.get("latency_ms"),
                snapshot_sequence=result.get("snapshot_sequence"),
                snapshot_generation=generation,
                provenance=(dict(result["provenance"])
                            if isinstance(result.get("provenance"), dict)
                            else None))
        raw = result.get("raw_words")
        if not isinstance(raw, list) or len(raw) != count or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in raw):
            return ReadOutcome(
                False, None, "invalid_response",
                "on-demand read returned invalid raw words",
                retryable_communication_error=True,
                source="local_acquisition_on_demand",
                request_started_at=result.get("request_started_at"),
                response_received_at=result.get("response_received_at"),
                latency_ms=result.get("latency_ms"),
                snapshot_sequence=result.get("snapshot_sequence"),
                snapshot_generation=generation,
                provenance=(dict(result["provenance"])
                            if isinstance(result.get("provenance"), dict)
                            else None))
        response_at = result.get("response_received_at")
        check = check_evidence_timestamps(
            response_at, result.get("request_started_at"),
            now=self.wall_clock(), max_age_s=block.get("max_age_s"),
            label="on-demand read response_received_at",
            invalid_category="invalid_response", stale_category="snapshot_stale",
            reported_age_s=result.get("age_s"))
        if not check.ok:
            return ReadOutcome(
                False, None,
                check.category or "invalid_response",
                str(check.message or "on-demand read timestamp invalid"),
                retryable_communication_error=bool(check.stale),
                source="local_acquisition_on_demand",
                request_started_at=result.get("request_started_at"),
                response_received_at=response_at,
                latency_ms=result.get("latency_ms"),
                snapshot_sequence=result.get("snapshot_sequence"),
                snapshot_generation=generation,
                age_s=check.age_s,
                provenance=(dict(result["provenance"])
                            if isinstance(result.get("provenance"), dict)
                            else None))
        return ReadOutcome(
            True, list(raw), source="local_acquisition_on_demand",
            request_started_at=result.get("request_started_at"),
            response_received_at=response_at,
            latency_ms=result.get("latency_ms"),
            snapshot_sequence=result.get("snapshot_sequence"),
            snapshot_generation=generation,
            age_s=check.age_s,
            provenance=(dict(result["provenance"])
                        if isinstance(result.get("provenance"), dict)
                        else None))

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

    def discard_cached_snapshot(self) -> None:
        """Drop an unpinned cached snapshot so a retry refetches fresh data."""
        with self._lock:
            if self._pin_depth > 0:
                return
            self._snapshot = None
            self._fetched_mono = None
            self._pinned_snapshot = None

    def read(self, address: int, count: int) -> ReadOutcome:
        if self._pin_depth > 0:
            # Inside stable_snapshot a pinned generation must stay coherent;
            # `_read_fresh_snapshot` retries the whole snapshot instead.
            return self._read_once(address, count)
        return read_outcome_with_retry(
            lambda: self._read_once(address, count),
            on_retry=self.discard_cached_snapshot)

    def _read_once(self, address: int, count: int) -> ReadOutcome:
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
                    retryable_communication_error=(
                        exc.category in self.RETRYABLE_ON_DEMAND),
                    source="local_acquisition_snapshot")
            snapshot_generation = self._snapshot_generation(snapshot)
            block, offset = self._find_block(snapshot, address, count)
            if block is None:
                return ReadOutcome(
                    False, None, "snapshot_block_missing",
                    f"block {address:#06x}/{count} not present in local snapshot",
                    retryable_communication_error=False,
                    source="local_acquisition_snapshot",
                    snapshot_sequence=snapshot.get("sequence"),
                    snapshot_generation=snapshot_generation)
            if block.get("outcome") != "success" or not block.get("fresh"):
                if self._partial_supported(block, address, count):
                    return self._read_supported_partial(
                        block, address, count)
                outcome = block.get("outcome") or "not_acquired"
                if outcome == "device_refused":
                    return ReadOutcome(
                        False, None, "device_refused",
                        block.get("limitation") or block.get("error") or
                        "device refused block with Modbus exception 0x03",
                        exception_code=block.get("modbus_exception_code"),
                        retryable_communication_error=False,
                        source="local_acquisition_snapshot",
                        snapshot_sequence=block.get("observed_sequence"),
                        snapshot_generation=snapshot_generation,
                        provenance=block.get("provenance"))
                category = ("snapshot_stale" if outcome == "stale"
                            else block.get("error_category")
                            or "snapshot_block_failed")
                return ReadOutcome(
                    False, None, category,
                    block.get("error") or f"snapshot block outcome {outcome}",
                    exception_code=block.get("modbus_exception_code"),
                    retryable_communication_error=(
                        category in ("snapshot_stale", "snapshot_unavailable")
                        or outcome == "communication_error"),
                    source="local_acquisition_snapshot",
                    snapshot_sequence=block.get("observed_sequence"),
                    snapshot_generation=snapshot_generation,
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
                    snapshot_sequence=block.get("observed_sequence"),
                    snapshot_generation=snapshot_generation)
            response_at = block.get("response_received_at")
            check = check_evidence_timestamps(
                response_at, block.get("request_started_at"),
                now=self.wall_clock(), max_age_s=block.get("max_age_s"),
                label="snapshot block response_received_at",
                invalid_category="snapshot_invalid_response",
                stale_category="snapshot_stale")
            if not check.ok:
                return ReadOutcome(
                    False, None,
                    check.category or "snapshot_invalid_response",
                    str(check.message or "snapshot block timestamp invalid"),
                    retryable_communication_error=bool(check.stale),
                    source="local_acquisition_snapshot",
                    snapshot_sequence=block.get("observed_sequence"),
                    snapshot_generation=snapshot_generation,
                    request_started_at=block.get("request_started_at"),
                    response_received_at=response_at,
                    latency_ms=block.get("latency_ms"),
                    age_s=check.age_s, provenance=block.get("provenance"))
            generated = parse_timestamp(snapshot.get("generated_at"))
            if generated is None or check.parsed is None or \
                    check.parsed > generated + timedelta(seconds=1.0):
                return ReadOutcome(
                    False, None, "snapshot_invalid_response",
                    "snapshot block response_received_at is inconsistent "
                    "with snapshot generated_at",
                    retryable_communication_error=False,
                    source="local_acquisition_snapshot",
                    snapshot_sequence=block.get("observed_sequence"),
                    snapshot_generation=snapshot_generation,
                    request_started_at=block.get("request_started_at"),
                    response_received_at=response_at,
                    latency_ms=block.get("latency_ms"),
                    age_s=check.age_s, provenance=block.get("provenance"))
            return ReadOutcome(
                True, list(raw[offset:offset + count]), source="local_acquisition_snapshot",
                request_started_at=block.get("request_started_at"),
                response_received_at=response_at,
                latency_ms=block.get("latency_ms"),
                snapshot_sequence=block.get("observed_sequence"),
                snapshot_generation=snapshot_generation,
                age_s=check.age_s, provenance=block.get("provenance"))

    def close(self) -> None:
        self._closed = True
        close = getattr(self.client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


class LocalAcquisitionReadClient:
    """Read-only FC03 client routed through local acquisition on-demand API.

    Execution preflight/readback/continuous monitoring must not issue direct
    gateway FC03 requests while the continuously running local acquisition
    owner is polling the same serial channel.  The owner serializes these
    read-only requests in its own timing slack and returns original raw words,
    timestamps and provenance.  No register-write methods exist here.
    """

    handles_transient_read_retry = True
    RETRYABLE_CATEGORIES = frozenset({
        "communication_error", "timeout", "connection_lost",
        "connection_error", "gateway_unavailable", "gateway_timeout",
        "network_timeout", "gateway_busy", "on_demand_timeout",
        "on_demand_failed", "snapshot_unavailable", "snapshot_stale",
    })

    DEFAULT_MAX_AGE_S = 15.0

    def __init__(self, config: SnapshotSourceConfig, *,
                 client: Any | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None,
                 max_age_s: float | None = None,
                 expected_device_id: str | None = None,
                 expected_gateway_session_id: str | None = None):
        self.config = config
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.max_age_s = (self.DEFAULT_MAX_AGE_S if max_age_s is None
                          else max_age_s)
        self.client = client if client is not None else SnapshotClient(
            config.address, port=config.port, token_file=config.token_file,
            use_tls=config.use_tls, ca_file=config.ca_file,
            network_timeout_s=config.network_timeout_s,
            expected_device_id=(
                expected_device_id.strip()
                if isinstance(expected_device_id, str) and
                expected_device_id.strip() else "inverter_home"))
        if expected_device_id is None:
            expected_device_id = getattr(
                self.client, "expected_device_id", None)
        self.expected_device_id = (
            expected_device_id.strip()
            if isinstance(expected_device_id, str) and
            expected_device_id.strip() else None)
        self.expected_gateway_session_id = (
            expected_gateway_session_id.strip()
            if isinstance(expected_gateway_session_id, str) and
            expected_gateway_session_id.strip() else None)
        self._closed = False

    def _age_s(self, value: str | None) -> float | None:
        check = check_evidence_timestamps(
            value, now=self.wall_clock(), max_age_s=self.max_age_s,
            label="on-demand read response_received_at",
            invalid_category="invalid_response")
        return check.age_s if check.ok else None

    @staticmethod
    def _metadata(result: dict[str, Any], *, age_s: float | None = None
                  ) -> dict[str, Any]:
        return {
            "source": "local_acquisition_on_demand",
            "request_started_at": result.get("request_started_at"),
            "response_received_at": result.get("response_received_at"),
            "latency_ms": result.get("latency_ms"),
            "snapshot_sequence": result.get("snapshot_sequence"),
            "snapshot_generation": result.get("snapshot_sequence"),
            "age_s": age_s,
            "provenance": (dict(result["provenance"])
                           if isinstance(result.get("provenance"), dict)
                           else None),
        }

    def read(self, address: int, count: int) -> ReadOutcome:
        return read_outcome_with_retry(
            lambda: self._read_once(address, count))

    def _read_once(self, address: int, count: int) -> ReadOutcome:
        if self._closed:
            return ReadOutcome(
                False, None, "connection_lost",
                "local acquisition read client is closed",
                retryable_communication_error=True,
                source="local_acquisition_on_demand")
        request_id = str(uuid.uuid4())
        try:
            result = self.client.request_read(
                address, count, timeout_s=self.config.network_timeout_s,
                request_id=request_id)
        except SnapshotClientError as exc:
            return ReadOutcome(
                False, None, exc.category, str(exc)[:500],
                retryable_communication_error=(
                    exc.category in self.RETRYABLE_CATEGORIES),
                source="local_acquisition_on_demand")
        except Exception as exc:  # noqa: BLE001 - classify untrusted proxy failure
            return ReadOutcome(
                False, None, "on_demand_failed",
                f"{type(exc).__name__}: {exc}"[:500],
                retryable_communication_error=True,
                source="local_acquisition_on_demand")
        if not isinstance(result, dict):
            return ReadOutcome(
                False, None, "invalid_response",
                "on-demand read response is not an object",
                retryable_communication_error=True,
                source="local_acquisition_on_demand")
        if result.get("request_status") != "success":
            category = str(result.get("error_category") or "on_demand_failed")
            message = str(result.get("error") or "on-demand read failed")[:500]
            return ReadOutcome(
                False, None, category, message,
                retryable_communication_error=(
                    category in self.RETRYABLE_CATEGORIES),
                **self._metadata(result))
        identity_error = _on_demand_identity_error(
            result, request_id=request_id, address=address, quantity=count,
            expected_device_id=self.expected_device_id,
            expected_gateway_session_id=self.expected_gateway_session_id)
        if identity_error is not None:
            return ReadOutcome(
                False, None, "invalid_response", identity_error,
                retryable_communication_error=False,
                **self._metadata(result))
        raw = result.get("raw_words")
        if not isinstance(raw, list) or len(raw) != count or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in raw):
            return ReadOutcome(
                False, None, "invalid_response",
                "on-demand read returned invalid raw words",
                retryable_communication_error=True,
                **self._metadata(result))
        check = check_evidence_timestamps(
            result.get("response_received_at"),
            result.get("request_started_at"),
            now=self.wall_clock(), max_age_s=self.max_age_s,
            label="on-demand read response_received_at",
            invalid_category="invalid_response",
            stale_category="snapshot_stale",
            reported_age_s=result.get("age_s"))
        if not check.ok:
            return ReadOutcome(
                False, None,
                check.category or "invalid_response",
                str(check.message or "on-demand read timestamp invalid"),
                retryable_communication_error=bool(check.stale),
                **self._metadata(result, age_s=check.age_s))
        return ReadOutcome(
            True, list(raw),
            **self._metadata(result, age_s=check.age_s))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        close = getattr(self.client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
