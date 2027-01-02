"""Lightweight local acquisition owner (single ARI gateway poller on Omarchy).

Reuses the existing FC03 acquisition block plan/read helper, scheduling timing
constants and gateway transport.  It produces bounded raw snapshot blocks with
original timestamps and provenance and serves authenticated loopback snapshot
reads plus on-demand read-only diagnostic reads.  No register writes exist.
"""
from __future__ import annotations

from collections import deque
import copy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable, Mapping
import uuid

from ..acquisition import ChannelLockError, _read_block
from ..control.bms import evaluate_charging_eligibility
from ..ems_controller.events import EventLog
from ..ems_controller.plan import (
    BLOCK_SPECS as EMS_BLOCK_SPECS, decode_block,
    mask_self_bits_set as ems_mask_self_bits_set,
    mask_supports_address, mask_words_valid,
)
from ..ems_controller.state import StateStore
from ..measurements import BlockResult
from ..transport.remote_rtu import RemoteRtuTransport
from . import SERVICE_NAME, SNAPSHOT_CONTRACT, VERSION
from .config import LocalAcquisitionConfig
from .ownership import AcquisitionOwnership
from .recorder import (
    DEFAULT_HISTORY_LIMIT, LocalAcquisitionRecorder, MAX_HISTORY_LIMIT,
)
from .ram_first import RamFirstRuntime
from .plan import (
    ALL_SPECS, DC_BUS_SPEC, DEVICE_REFUSED_COOLDOWN_S,
    DEVICE_REFUSED_MODBUS_EXCEPTION_CODE, ESSENTIAL_NAMES, ESSENTIAL_SPECS,
    EXTRA_SPECS_BY_NAME, GATED_BLOCK_MASKS, LOAD_REGISTER_NAMES,
    MANDATORY_PROTECTION_NAMES, MASK_NAMES,
    MASK_SPECS_ORDER, OPTIONAL_MASK_SPECS, PARTIAL_FAULT_BLOCK,
    PARTIAL_MASK_BLOCK_NAMES, CONTROL_SPECS_ORDER,
    PCU_POPULATION_SPEC, PCU_IDENTITY_SPEC, PCU_SPECS_ORDER, SPEC_BY_NAME,
    SPEC_ORDER, STATE_SPEC, LocalBlockSpec, TimingEstimator,
    is_device_refused_exception, spec_for_range,
)
from .pcu_investigation import (
    PcuInvestigationError, PcuInvestigationTransaction, decode_pcu_identity,
)
from .pcu_persistence import (
    PcuDualLastVerifiedStore, PcuLastVerifiedStore,
    PcuSelectedIdentityStore, PcuPersistenceError,
    build_pcu_selected_identity_result,
    normalize_verified_pcu_investigation,
)
from .pcu_dual import (
    PCU_DUAL_CONTRACT, PCU_DUAL_SELECTOR_WRITE_ESTIMATE_S, PcuDualScheduler,
)

STATE_SCHEMA = "ari_sofar_local_acquisition_state_v1"
MAX_PENDING_READS = 32
STATE_SAVE_INTERVAL_S = 60.0
PCU_DUAL_STARTUP_PROTECTION_BLOCKS = (
    "fault_words_1_18", "fault_words_19_30", "bms_alarms", "bms_realtime",
    "bms_version", "battery_current_limits", "energy_storage_mode",
    "passive_schedule", "passive_timeout_action",
)
PCU_DUAL_EXPECTED_PROFILE = {
    "mode_raw": [3],
    "schedule_raw": [0, 0, 0, 100, 0, 400],  # GDes=0, Blo=100, Bup=400
    "timeout_action_raw": [0, 0],
}


def _utc(wall_clock: Callable[[], datetime]) -> datetime:
    value = wall_clock()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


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


@dataclass
class _PendingRead:
    request_id: str
    address: int
    quantity: int
    deadline_wall: float
    deadline_mono: float
    event: threading.Event
    result: dict[str, Any] | None = None


@dataclass(frozen=True)
class _PublishedSnapshotState:
    """Immutable completed-cycle state used to compose snapshot responses.

    The acquisition cycle mutates its own working state under ``_lock``.  At
    cycle end a stable copy is published under a very short lock; readers
    compose fresh response dicts from this copy without taking the acquisition
    lock (dynamic age/freshness/mask gates are recomputed from the copied
    observation timestamps without touching live mutable state).
    """

    blocks: Mapping[str, Mapping[str, Any]]
    mask_invalidated: frozenset[str]
    sequence: int
    cycle_started_at: str | None
    cycle_completed_at: str | None
    generated_at: str
    communication_outcome: str
    cycle_outcome: str
    limitations: tuple[str, ...]
    degraded_blocks: tuple[str, ...]
    overrun: bool
    last_cycle_duration_s: float | None
    last_cycle_est_s: float | None
    last_control_blocks: int
    pcu_group_deferrals: int
    last_pcu_deferral_reason: str | None
    pcu_investigation_pending: Mapping[str, Any] | None
    pcu_investigation_json: str | None
    pcu_investigation_last_verified_json: str | None
    pcu_dual_json: str | None
    pcu_dual_last_verified_json: str | None
    pcu_dual_persistence: Mapping[str, Any]
    gateway_session_id: str | None
    current_provenance: Mapping[str, Any]


class LocalAcquisitionOwner:
    def __init__(self, config: LocalAcquisitionConfig, *,
                 transport: Any | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None,
                 sleeper: Callable[[float], None] = time.sleep,
                 pcu_selector_authority: Any | None = None,
                 ems_readiness_client: Any | None = None,
                 ems_readiness_provider: Any | None = None):
        self.config = config
        if config.pcu_dual.enabled and pcu_selector_authority is None:
            raise ValueError(
                "pcu_dual.enabled requires an explicit dedicated selector authority")
        if ems_readiness_client is None and ems_readiness_provider is not None:
            ems_readiness_client = ems_readiness_provider
        elif ems_readiness_client is not None and \
                ems_readiness_provider is not None and \
                ems_readiness_provider is not ems_readiness_client:
            raise ValueError(
                "provide only one EMS execution readiness client/provider")
        if config.pcu_dual.enabled and ems_readiness_client is None:
            raise ValueError(
                "pcu_dual.enabled requires an EMS execution readiness "
                "client/provider")
        self.pcu_selector_authority = pcu_selector_authority
        self.ems_readiness_client = ems_readiness_client
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._sleeper = sleeper
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        # Published completed snapshot buffer and its very short publication
        # lock.  Snapshot readers never take the acquisition RLock held during
        # a serial cycle.
        self._snapshot_lock = threading.Lock()
        self._published_state: _PublishedSnapshotState | None = None
        # Ownership validation is cached for a cycle (or until an explicit
        # handover invalidation) so the acquisition cycle does not open/flock
        # the lease file for every block.  Conflict/handover safety is
        # preserved by refreshing at every cycle start and explicit handover.
        self._ownership_cache_lock = threading.RLock()
        self._ownership_cache_status: dict[str, Any] | None = None
        self._ownership_cache_allowed: bool | None = None
        self._ownership_cache_valid = False
        self._ownership_cache_generation: int | None = None
        self._ownership_cache_file_signature: tuple[int, int, int] | None = None
        # Single-cycle-driver coordination for run_forever vs commissioning.
        self._cycle_driver: str | None = None
        self._run_forever_active = False
        # Canonical provenance cache (one dict per sequence/session) avoids
        # recomputing/re-serializing base provenance per block while keeping
        # every block's provenance mapping valid and round-trippable.
        self._provenance_cache: dict[tuple[int, str | None],
                                     dict[str, Any]] = {}
        self._cycle_gateway_session: str | None = None
        self._cycle_gateway_session_sequence: int | None = None
        self.transport = transport if transport is not None else RemoteRtuTransport(
            config.gateway.address, port=config.gateway.port,
            gateway_channel=config.gateway.channel,
            slave_id=config.gateway.slave_id,
            token_file=config.gateway.token_file,
            use_tls=config.gateway.use_tls, ca_file=config.gateway.ca_file,
            network_timeout_s=config.gateway.network_timeout_s)
        self._device = SimpleNamespace(
            id=config.device_id, transport="remote_rtu",
            address=config.gateway.address, port=config.gateway.port,
            gateway_channel=config.gateway.channel,
            interfaces=(), active_interface=None)
        self.event_log = EventLog(
            config.events_dir, max_bytes=config.event_log.max_bytes,
            max_files=config.event_log.max_files, fsync=config.event_log.fsync,
            wall_clock=self.wall_clock, monotonic_clock=self.clock)
        self.state_store = StateStore(config.state_path, wall_clock=self.wall_clock)
        self.pcu_last_verified_store = PcuLastVerifiedStore(
            config.pcu_last_verified_path, device_id=config.device_id,
            gateway_channel=config.gateway.channel,
            slave_id=config.gateway.slave_id, wall_clock=self.wall_clock)
        self.pcu_dual_capture_store = PcuDualLastVerifiedStore(
            config.pcu_dual_last_verified_path, device_id=config.device_id,
            gateway_channel=config.gateway.channel,
            slave_id=config.gateway.slave_id, wall_clock=self.wall_clock)
        self.pcu_selected_identity_store = PcuSelectedIdentityStore(
            config.pcu_selected_identity_path, device_id=config.device_id,
            gateway_channel=config.gateway.channel,
            slave_id=config.gateway.slave_id, wall_clock=self.wall_clock)
        self.ownership = AcquisitionOwnership(config.ownership_path,
                                              wall_clock=self.wall_clock)
        self.recorder: LocalAcquisitionRecorder | None = None
        self.runtime: RamFirstRuntime | None = None
        self._last_recording_error: str | None = None
        if config.recording.enabled and config.recording.mode == "legacy":
            try:
                self.recorder = LocalAcquisitionRecorder(
                    config.history_path, device_id=config.device_id,
                    catalogue_id=config.catalogue_id,
                    catalogue_version=config.catalogue_version,
                    firmware=config.firmware,
                    protocol_version=config.protocol_version,
                    retention_hours=config.recording.retention_hours,
                    max_rows=config.recording.max_rows,
                    prune_interval_s=config.recording.prune_interval_s,
                    clock=self.clock, wall_clock=self.wall_clock)
            except Exception as exc:  # recording failure must not stop acquisition
                self._last_recording_error = f"{type(exc).__name__}: {exc}"
        elif config.recording.mode != "legacy":
            try:
                self.runtime = RamFirstRuntime(
                    config, event_log=self.event_log,
                    wall_clock=self.wall_clock,
                    summaries_enabled=(config.recording.enabled and
                                       config.recording.mode == "summaries"))
            except Exception as exc:  # RAM history must still not block acquisition
                self._last_recording_error = f"{type(exc).__name__}: {exc}"
        previous = self.state_store.load()
        self.restart_count = int(previous.get("restart_count", 0)) + 1
        self.restart_recovered = bool(previous)
        self.sequence = int(previous.get("sequence", 0))
        self.cycle_count = int(previous.get("cycle_count", 0))
        self.successful_cycles = int(previous.get("successful_cycles", 0))
        self.failed_cycles = int(previous.get("failed_cycles", 0))
        self.degraded_cycles = int(previous.get("degraded_cycles", 0))
        self.on_demand_count = int(previous.get("on_demand_count", 0))
        self._timing = TimingEstimator()
        self._blocks: dict[str, dict[str, Any]] = {}
        self._last_attempt_mono: dict[str, float] = {}
        # Per-block cooldown for explicit device-side Modbus exception 0x03
        # refusals.  These are not communication failures: other blocks keep
        # their normal cadence and only the refused block waits for cooldown.
        self._device_refused_until_mono: dict[str, float] = {}
        # Mask names whose cached capability support must be reacquired (for
        # example after a communication-loss recovery).  No gated read may use
        # a mask in this set.
        self._mask_invalidated: set[str] = set()
        self._cycle_started_at: str | None = None
        self._cycle_completed_at: str | None = None
        self._cycle_started_mono: float | None = None
        self._communication_outcome = "not_acquired"
        self._cycle_outcome = "not_acquired"
        self._limitations: tuple[str, ...] = ()
        self._degraded_blocks: tuple[str, ...] = ()
        self._overrun = False
        self._last_cycle_duration_s: float | None = None
        self._last_cycle_est_s: float | None = None
        self._last_control_blocks = 0
        self._pcu_group_deferrals = 0
        self._last_pcu_deferral_reason: str | None = None
        self._pending: deque[_PendingRead] = deque()
        self._paused_for_ownership = False
        self._gateway_busy = False
        self._resume_requested = False
        self._last_persist_mono: float | None = None
        self._pcu_selected_identity_record: dict[str, Any] | None = None
        self._pcu_selected_identity_load_error: str | None = None
        self._pcu_selected_identity_needs_verification = True
        self._pcu_selected_identity_verified_mono: float | None = None
        try:
            loaded_selected = self.pcu_selected_identity_store.load()
        except PcuPersistenceError as exc:
            loaded_selected = None
            self._pcu_selected_identity_load_error = str(exc)
        if loaded_selected is not None:
            self._pcu_selected_identity_record = loaded_selected
        self._pcu_investigation: PcuInvestigationTransaction | None = None
        self._pcu_investigation_result: dict[str, Any] | None = None
        self._pcu_investigation_last_verified_result: dict[str, Any] | None = None
        self._pcu_last_verified_load_error: str | None = None
        try:
            loaded_capture = self.pcu_last_verified_store.load()
        except PcuPersistenceError as exc:
            loaded_capture = None
            self._pcu_last_verified_load_error = str(exc)
        if loaded_capture is not None:
            self._pcu_investigation_last_verified_result = loaded_capture
        self._pcu_dual_last_verified_result: dict[str, Any] | None = None
        self._pcu_dual_last_verified_load_error: str | None = None
        self._pcu_dual_persistence_error_emitted: str | None = None
        self._pcu_dual_publication_error_emitted: str | None = None
        self._pcu_dual_trial_persistence_error_emitted: str | None = None
        self._pcu_dual_startup_last: tuple[Any, ...] | None = None
        self._ems_readiness_cache_lock = threading.RLock()
        self._ems_readiness_cache: dict[str, Any] | None = None
        self._ems_readiness_cache_checked_mono: float | None = None
        self._ems_readiness_cache_owner: tuple[str | None, int | None] = (
            None, None)
        self._ems_readiness_stop = threading.Event()
        self._ems_readiness_thread: threading.Thread | None = None
        self._ems_readiness_mode = (
            "background"
            if config.pcu_dual.enabled and ems_readiness_client is not None
            and getattr(ems_readiness_client, "supports_background_refresh",
                        False)
            else "on_demand")
        try:
            loaded_dual_capture = self.pcu_dual_capture_store.load()
        except PcuPersistenceError as exc:
            loaded_dual_capture = None
            self._pcu_dual_last_verified_load_error = str(exc)
        if loaded_dual_capture is not None:
            self._pcu_dual_last_verified_result = loaded_dual_capture
        self._pcu_dual: PcuDualScheduler | None = None
        if config.pcu_dual.enabled:
            self._pcu_dual = PcuDualScheduler(
                config.pcu_dual, clock=self.clock,
                wall_clock=self.wall_clock,
                poll_interval_s=config.poll_interval_s,
                capture_store=self.pcu_dual_capture_store,
                historical_identities=self._pcu_known_identities(),
                audit_event_sink=self._emit_selector_audit_entry)
            # Drain the startup continuity-reset events before any persisted
            # energy counter can be extended after a process restart.
            self._drain_pcu_dual_energy_events()
        self._closed = False
        self.started_at = _iso(_utc(self.wall_clock))
        self._emit("local_acquisition_started", "info", {
            "service": SERVICE_NAME, "version": VERSION,
            "device_id": config.device_id, "read_only": True,
            "physical_write_capability": False,
            "restart_recovered": self.restart_recovered,
            "restart_count": self.restart_count,
            "config_digest": config.config_digest,
        })
        if self._pcu_dual is not None:
            activation_mode = config.pcu_dual.activation_mode()
            event_name = (
                "pcu_dual_continuous_mode_authorized"
                if activation_mode == "continuous_unbounded"
                else "pcu_dual_bounded_trial_authorized")
            self._emit(event_name, "info", {
                "activation_mode": activation_mode,
                "continuous_mode": bool(config.pcu_dual.continuous_mode),
                "bounded_trial": activation_mode == "bounded_trial",
                "trial_duration_s": float(
                    config.pcu_dual.trial_duration_s or 0.0),
                "max_selector_transactions": int(
                    config.pcu_dual.max_selector_transactions or 0),
                "max_selector_writes": int(
                    config.pcu_dual.max_selector_writes or 0),
                "ems_execution_readiness_required": True,
                "execution_readiness_endpoint": "/v1/execution",
                "selector_authority": (
                    "dedicated_pcu_telemetry_control_exact_0x6044_fc16_1_2"),
                "config_digest": config.config_digest,
                "explicit_configuration_authorization": True,
            })
        if self._pcu_last_verified_load_error is not None:
            self._emit("pcu_investigation_last_verified_rejected", "warning", {
                "reason": self._pcu_last_verified_load_error,
                "file_name": self.config.pcu_last_verified_path.name,
                "action": "kept previous capture absent; no fabrication",
            })
        elif self._pcu_investigation_last_verified_result is not None:
            capture = self._pcu_investigation_last_verified_result
            self._emit("pcu_investigation_last_verified_loaded", "info", {
                "contract": capture.get("contract"),
                "transaction_id": capture.get("transaction_id"),
                "completed_at": capture.get("completed_at"),
                "modules": sorted((capture.get("modules") or {}).keys()),
                "freshness": "last_verified",
            })
        if self._pcu_dual_last_verified_load_error is not None:
            self._emit("pcu_dual_last_verified_rejected", "warning", {
                "reason": self._pcu_dual_last_verified_load_error,
                "file_name": self.pcu_dual_capture_store.path.name,
                "action": "kept previous automatic PCU capture absent; no fabrication",
            })
        elif self._pcu_dual_last_verified_result is not None:
            capture = self._pcu_dual_last_verified_result
            self._emit("pcu_dual_last_verified_loaded", "info", {
                "module": capture.get("module"),
                "transaction_id": capture.get("transaction_id"),
                "captured_at": capture.get("captured_at"),
                "restoration_verified": True,
                "freshness": "last_verified",
                "file_name": self.pcu_dual_capture_store.path.name,
            })
        if self._pcu_selected_identity_load_error is not None:
            self._emit("pcu_selected_identity_rejected", "warning", {
                "reason": self._pcu_selected_identity_load_error,
                "file_name": self.pcu_selected_identity_store.path.name,
                "action": "selected PCU identity will be reacquired read-only",
            })
        elif self._pcu_selected_identity_record is not None:
            record = self._pcu_selected_identity_record
            self._emit("pcu_selected_identity_loaded", "info", {
                "selector": record.get("selector"),
                "module_id": record.get("module_id"),
                "serial_ascii": record.get("serial_ascii"),
                "population": record.get("population"),
                "verified_at": record.get("verified_at"),
                "freshness": "last_verified_requires_reverification",
                "file_name": self.pcu_selected_identity_store.path.name,
            })
        self._persist()
        # Publish the initial completed buffer (no device reads) so snapshot
        # readers before the first cycle use the same non-blocking path.
        with self._snapshot_lock:
            self._published_state = None
        self._publish_snapshot_locked()
        if self._ems_readiness_mode == "background":
            self._ems_readiness_thread = threading.Thread(
                target=self._ems_readiness_refresh_loop,
                name="local-acquisition-ems-readiness", daemon=True)
            self._ems_readiness_thread.start()

    # -- background EMS execution readiness cache -------------------------------
    def _ems_readiness_refresh_loop(self) -> None:
        interval = max(
            0.05, float(self.config.pcu_dual.readiness_refresh_interval_s))
        first = True
        while not self._ems_readiness_stop.is_set():
            try:
                status = self.ownership.status()
                lease = (status.get("lease")
                         if isinstance(status, Mapping) else None)
                lease = lease if isinstance(lease, Mapping) else None
                owner_id = str((lease or {}).get("owner_id") or "") or None
                generation: int | None = None
                if owner_id and owner_id.startswith("ems-autonomous:"):
                    suffix = owner_id.rsplit(":", 1)[-1]
                    if suffix.isdigit():
                        generation = int(suffix)
                if lease is None or lease.get("mode") != "autonomous_control" \
                        or owner_id is None or generation is None:
                    blocker = (
                        "ems_execution_readiness_not_confirmed:"
                        "autonomous_ownership_not_active")
                    result = {
                        "ready": False,
                        "blockers": [blocker],
                        "details": {
                            "ready": False,
                            "blockers": [blocker],
                            "evaluated": False,
                            "write_capability": False,
                        },
                    }
                else:
                    result = self._invoke_ems_readiness_provider(
                        owner_id, generation)
                with self._ems_readiness_cache_lock:
                    self._ems_readiness_cache = result
                    self._ems_readiness_cache_owner = (owner_id, generation)
                    self._ems_readiness_cache_checked_mono = self.clock()
            except Exception as exc:
                blocker = (
                    "ems_execution_readiness_unavailable:"
                    f"{type(exc).__name__}")
                with self._ems_readiness_cache_lock:
                    self._ems_readiness_cache = {
                        "ready": False,
                        "blockers": [blocker],
                        "details": {
                            "ready": False,
                            "blockers": [blocker],
                            "error": f"{type(exc).__name__}: {exc}"[:300],
                            "write_capability": False,
                        },
                    }
                    self._ems_readiness_cache_checked_mono = self.clock()
            if first:
                first = False
            if self._ems_readiness_stop.wait(interval):
                break

    def _stop_ems_readiness_refresher(self) -> None:
        self._ems_readiness_stop.set()
        thread = self._ems_readiness_thread
        self._ems_readiness_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(
                2.5, float(self.config.pcu_dual.readiness_timeout_s) + 1.0))

    # -- provenance / snapshots -------------------------------------------------
    def _gateway_session(self) -> str | None:
        diagnostics = getattr(self.transport, "diagnostics", None)
        if callable(diagnostics):
            try:
                value = diagnostics()
            except Exception:
                return None
            if isinstance(value, Mapping):
                session = value.get("last_gateway_session_id")
                return session if isinstance(session, str) else None
        return None

    def _resolved_gateway_session(self, sequence: int) -> str | None:
        current = self._gateway_session()
        if sequence == self.sequence and \
                self._cycle_gateway_session_sequence == sequence:
            session = self._cycle_gateway_session
            if current is not None and (
                    session is None or current != session):
                # Reconnect/session change during or after the cycle: never
                # keep attributing blocks/on-demand reads to the old session.
                self._cycle_gateway_session = current
                return current
            if session is not None:
                return session
            return current
        return current

    def _provenance(self, *, sequence: int | None = None) -> dict[str, Any]:
        seq = self.sequence if sequence is None else int(sequence)
        session = self._resolved_gateway_session(seq)
        key = (seq, session)
        cached = self._provenance_cache.get(key)
        if cached is not None:
            return cached
        provenance = {
            "source": "local_acquisition",
            "device_id": self.config.device_id,
            "owner_id": self.config.owner_id,
            "transport": "remote_rtu_gateway_fc03",
            "gateway_protocol": "ari-rtu-gateway/1",
            "gateway_channel": self.config.gateway.channel,
            "gateway_slave_id": self.config.gateway.slave_id,
            "gateway_session_id": session,
            "catalogue_id": self.config.catalogue_id,
            "catalogue_version": self.config.catalogue_version,
            "config_digest": self.config.config_digest,
            "acquisition_sequence": seq,
            "write_capability": False,
        }
        if len(self._provenance_cache) >= 256:
            self._provenance_cache.clear()
        self._provenance_cache[key] = provenance
        return provenance

    def _block_max_age_s(self, spec: LocalBlockSpec) -> float:
        if spec.interval_group in ("essential",):
            return self.config.snapshot_max_age_s
        if spec.interval_group == "state":
            return max(self.config.snapshot_max_age_s,
                       self.config.state_interval_s * 2 + self.config.poll_interval_s)
        if spec.interval_group == "dc_bus":
            return max(self.config.snapshot_max_age_s,
                       self.config.dc_bus_interval_s * 2 + self.config.poll_interval_s)
        if spec.interval_group == "mask":
            return max(60.0, self.config.mask_refresh_s * 2)
        if spec.interval_group == "mode":
            return max(15.0, self.config.mode_interval_s * 2.5)
        if spec.interval_group == "battery_limits":
            return max(15.0, self.config.battery_limits_interval_s * 2.5)
        if spec.interval_group == "bms_protection":
            # Bound protection evidence freshness to 10..15 s even if an
            # older configuration still selects a slower protection cadence.
            return max(10.0, min(
                15.0, self.config.passive_fault_bms_interval_s * 2.5))
        if spec.interval_group == "pcu":
            return max(self.config.snapshot_max_age_s,
                       self.config.pcu_interval_s * 2 + self.config.poll_interval_s)
        return max(10.0, min(
            15.0, self.config.passive_fault_bms_interval_s * 2.5))

    def _interval_for(self, spec: LocalBlockSpec) -> float:
        if spec.interval_group == "state":
            return self.config.state_interval_s
        if spec.interval_group == "dc_bus":
            return self.config.dc_bus_interval_s
        if spec.interval_group == "mask":
            return self.config.mask_refresh_s
        if spec.interval_group == "mode":
            return self.config.mode_interval_s
        if spec.interval_group == "battery_limits":
            return self.config.battery_limits_interval_s
        if spec.interval_group == "bms_protection":
            return self.config.passive_fault_bms_interval_s
        if spec.interval_group == "pcu":
            return self.config.pcu_interval_s
        return self.config.poll_interval_s

    # -- capability-mask gating (MI-01) ----------------------------------------
    def _mask_state(self, mask_name: str, now_mono: float, *,
                    blocks: Mapping[str, Mapping[str, Any]] | None = None,
                    invalidated: frozenset[str] | set[str] | None = None
                    ) -> dict[str, Any]:
        """Fresh self-bit-valid reviewed capability mask or explicit unknown."""
        source_blocks = self._blocks if blocks is None else blocks
        invalidated_set = (self._mask_invalidated if invalidated is None
                           else invalidated)
        spec = SPEC_BY_NAME.get(mask_name)
        base = spec.address if spec is not None else None
        internal = source_blocks.get(mask_name) or {}
        latest = internal.get("latest")
        max_age = self._block_max_age_s(spec) if spec is not None else None
        raw = latest.get("raw_words") if isinstance(latest, Mapping) else None
        raw_words = (list(raw) if isinstance(raw, (list, tuple)) else None)
        latest_outcome = (latest.get("outcome")
                          if isinstance(latest, Mapping) else None)
        age_s = None
        if isinstance(latest, Mapping):
            age_s = round(max(
                0.0, now_mono - latest.get("_observed_mono", now_mono)), 3)
        words_valid = mask_words_valid(raw_words)
        self_bits_valid = bool(
            words_valid and base is not None and
            ems_mask_self_bits_set(raw_words, base))
        evidence: dict[str, Any] = {
            "name": mask_name,
            "address": base,
            "count": spec.count if spec is not None else None,
            "outcome": latest_outcome or "not_acquired",
            "fresh": False,
            "age_s": age_s,
            "max_age_s": max_age,
            "words_valid": words_valid,
            "self_bits_valid": self_bits_valid,
            "raw_words": raw_words,
        }
        if latest is None:
            return {
                "status": "missing", "outcome": "mask_not_acquired",
                "reason": "mask_not_acquired",
                "evidence": evidence, "words": None,
            }
        if latest_outcome != "success" or raw_words is None:
            reason = "mask_not_acquired_fresh"
            if latest_outcome == "device_refused":
                code = latest.get("modbus_exception_code")
                suffix = (f"_0x{code:02x}"
                          if isinstance(code, int) and
                          not isinstance(code, bool) else "")
                reason = f"mask_read_failed:device_refused{suffix}"
            elif latest_outcome not in (None, "success"):
                reason = f"mask_read_failed:{latest.get('error_category') or latest_outcome}"
            evidence["reason"] = reason
            return {
                "status": "unavailable", "outcome": "capability_unknown",
                "reason": reason,
                "evidence": evidence, "words": None,
            }
        if not words_valid:
            evidence["reason"] = "mask_words_invalid"
            return {
                "status": "invalid", "outcome": "capability_unknown",
                "reason": "mask_words_invalid",
                "evidence": evidence, "words": None,
            }
        if not self_bits_valid:
            evidence["reason"] = "mask_self_bits_invalid"
            return {
                "status": "invalid", "outcome": "capability_unknown",
                "reason": "mask_self_bits_invalid",
                "evidence": evidence, "words": None,
            }
        if mask_name in invalidated_set:
            evidence["reason"] = "mask_reacquire_required"
            return {
                "status": "invalidated", "outcome": "capability_unknown",
                "reason": "mask_reacquire_required",
                "evidence": evidence, "words": None,
            }
        if age_s is not None and max_age is not None and age_s > max_age:
            evidence["reason"] = "mask_stale"
            return {
                "status": "stale", "outcome": "capability_unknown",
                "reason": "mask_stale",
                "evidence": evidence, "words": None,
            }
        evidence["fresh"] = True
        return {
            "status": "valid", "outcome": None, "reason": None,
            "evidence": evidence, "words": raw_words,
        }

    def _evaluate_block_gate(
            self, spec: LocalBlockSpec | None, now_mono: float, *,
            blocks: Mapping[str, Mapping[str, Any]] | None = None,
            invalidated: frozenset[str] | set[str] | None = None
            ) -> dict[str, Any]:
        """Evaluate the reviewed capability gate for one block."""
        if spec is None or spec.name not in GATED_BLOCK_MASKS:
            return {
                "gated": False, "allowed": True,
                "capability_status": "not_applicable",
                "capability_mask": None, "skip_outcome": None,
                "reason": None, "supported_addresses": None,
                "unsupported_addresses": None,
            }
        mask_name, base = GATED_BLOCK_MASKS[spec.name]
        mask = self._mask_state(mask_name, now_mono, blocks=blocks,
                                invalidated=invalidated)
        evidence = dict(mask["evidence"])
        if mask["status"] != "valid":
            evidence["reason"] = mask["reason"]
            return {
                "gated": True, "allowed": False,
                "capability_status": "unknown",
                "capability_mask": evidence,
                "skip_outcome": mask["outcome"] or "capability_unknown",
                "reason": (f"Not requested: {mask['reason']} "
                           f"({mask_name}@{base:#06x})"),
                "supported_addresses": [],
                "unsupported_addresses": list(range(
                    spec.address, spec.address + spec.count)),
            }
        words = mask["words"]
        supported: list[int] = []
        unsupported: list[int] = []
        try:
            for address in range(spec.address, spec.address + spec.count):
                if mask_supports_address(words, base, address):
                    supported.append(address)
                else:
                    unsupported.append(address)
        except ValueError as exc:
            evidence["reason"] = "mask_words_invalid"
            return {
                "gated": True, "allowed": False,
                "capability_status": "unknown",
                "capability_mask": evidence,
                "skip_outcome": "capability_unknown",
                "reason": f"Not requested: {exc}",
                "supported_addresses": [],
                "unsupported_addresses": list(range(
                    spec.address, spec.address + spec.count)),
            }
        evidence["supported_addresses"] = supported
        evidence["unsupported_addresses"] = unsupported
        evidence["partial"] = bool(supported and unsupported)
        if not unsupported:
            return {
                "gated": True, "allowed": True,
                "capability_status": "supported",
                "capability_mask": evidence,
                "skip_outcome": None, "reason": None,
                "supported_addresses": supported,
                "unsupported_addresses": [],
            }
        if not supported:
            detail = (
                "Not requested: capability mask declares the address "
                f"unsupported ({spec.name}@{spec.address:#06x})")
            return {
                "gated": True, "allowed": False,
                "capability_status": "unsupported",
                "capability_mask": evidence,
                "skip_outcome": "unsupported_by_mask",
                "reason": detail,
                "supported_addresses": [],
                "unsupported_addresses": unsupported,
            }
        # Partial support: never request an unsupported address. Multiword
        # blocks keep explicit partial/unsupported evidence rather than
        # fabricating a complete success.
        detail = (
            "Not requested: partial capability mask support for "
            f"{spec.name} (supported {[hex(a) for a in supported]}, "
            f"unsupported {[hex(a) for a in unsupported]})")
        if spec.name in PARTIAL_MASK_BLOCK_NAMES:
            detail = (
                "Not requested: partial mask for reviewed multiword block "
                f"{spec.name} is recorded explicitly as partial/unsupported "
                f"(supported {[hex(a) for a in supported]}, "
                f"unsupported {[hex(a) for a in unsupported]})")
        return {
            "gated": True, "allowed": False,
            "capability_status": "unsupported",
            "capability_mask": evidence,
            "skip_outcome": "unsupported_by_mask",
            "reason": detail,
            "supported_addresses": supported,
            "unsupported_addresses": unsupported,
        }

    def _partial_fault_block_spec(
            self, now_mono: float, *,
            blocks: Mapping[str, Mapping[str, Any]] | None = None,
            invalidated: frozenset[str] | set[str] | None = None
    ) -> LocalBlockSpec | None:
        """Return the reviewed 12-word partial fault read when supported.

        Only the exact 0x0405..0x0410 supported prefix of 0x0405/18 is
        scheduled.  All other partial/missing mask patterns retain the
        existing fail-closed unsupported/on-demand behavior.
        """
        parent = SPEC_BY_NAME["fault_words_1_18"]
        gate = self._evaluate_block_gate(
            parent, now_mono, blocks=blocks, invalidated=invalidated)
        if not (gate.get("gated") and not gate.get("allowed") and
                gate.get("skip_outcome") == "unsupported_by_mask"):
            return None
        expected = list(range(0x0405, 0x0411))
        if list(gate.get("supported_addresses") or []) != expected:
            return None
        child_gate = self._evaluate_block_gate(
            PARTIAL_FAULT_BLOCK, now_mono, blocks=blocks,
            invalidated=invalidated)
        if not (child_gate.get("gated") and child_gate.get("allowed")):
            return None
        return PARTIAL_FAULT_BLOCK

    def _record_skip_result(self, spec: LocalBlockSpec, outcome: str,
                            detail: str, sequence: int, now_mono: float,
                            gate: Mapping[str, Any] | None = None) -> None:
        """Explicit not-requested capability skip; never success or zero."""
        current = self._blocks.setdefault(
            spec.name, {"latest": None, "last_success": None})
        current["latest"] = {
            "name": spec.name, "address": spec.address,
            "count": spec.count,
            "outcome": outcome,
            "raw_words": None,
            "request_started_at": None,
            "response_received_at": None,
            "latency_ms": None,
            "error": detail,
            "error_category": outcome,
            "observed_sequence": sequence,
            "source": "local_acquisition",
            "provenance": self._provenance(sequence=sequence),
            "capability_status": (gate or {}).get("capability_status"),
            "capability_mask": (gate or {}).get("capability_mask"),
            "_observed_mono": now_mono,
        }

    def _record_withheld_result(self, spec: LocalBlockSpec, result: BlockResult,
                                *, reason: str, error_category: str,
                                sequence: int, now_mono: float) -> None:
        """Preserve raw words as withheld attribution evidence only."""
        current = self._blocks.setdefault(
            spec.name, {"latest": None, "last_success": None})
        withheld_raw = (list(result.raw)
                        if isinstance(result.raw, (list, tuple)) else None)
        current["latest"] = {
            "name": spec.name, "address": spec.address,
            "count": spec.count,
            "outcome": "attribution_withheld",
            "raw_words": None,
            "withheld_raw_words": withheld_raw,
            "request_started_at": _iso(result.request_started_at)
            if result.request_started_at else None,
            "response_received_at": _iso(result.response_received_at)
            if result.response_received_at else None,
            "latency_ms": result.latency_ms,
            "error": reason,
            "error_category": error_category,
            "observed_sequence": sequence,
            "source": "local_acquisition",
            "provenance": self._provenance(sequence=sequence),
            "_observed_mono": now_mono,
        }

    def _invalidate_masks(self) -> None:
        """Require reacquisition before trusting capability support again."""
        self._mask_invalidated.update(MASK_NAMES)

    def _internal_success_entry(self, spec: LocalBlockSpec, result: BlockResult,
                                sequence: int, observed_mono: float) -> dict[str, Any]:
        return {
            "name": spec.name, "address": spec.address, "count": spec.count,
            "outcome": "success",
            "raw_words": list(result.raw) if result.raw is not None else None,
            "request_started_at": _iso(result.request_started_at)
            if result.request_started_at else None,
            "response_received_at": _iso(result.response_received_at)
            if result.response_received_at else None,
            "latency_ms": result.latency_ms,
            "error": None, "error_category": None,
            "observed_sequence": sequence,
            "source": "local_acquisition",
            "provenance": self._provenance(sequence=sequence),
            "_observed_mono": observed_mono,
        }

    @staticmethod
    def _is_device_refused_result(result: BlockResult) -> bool:
        return bool(
            result.outcome == "communication_error" and
            is_device_refused_exception(
                result.error_category, result.exception_code))

    def _record_result(self, spec: LocalBlockSpec, result: BlockResult,
                       sequence: int, now_mono: float) -> None:
        current = self._blocks.setdefault(spec.name, {
            "latest": None, "last_success": None})
        if result.outcome == "success" and result.raw is not None and \
                len(result.raw) == spec.count:
            # Match the central acquisition scheduler: failed/timeout attempts
            # must not inflate the latency estimate used to decide whether
            # future reads fit in cycle slack, otherwise one timeout can
            # starve that block until the latency-history window expires.
            self._timing.record(spec, result.latency_ms, now_mono)
            self._device_refused_until_mono.pop(spec.name, None)
            entry = self._internal_success_entry(spec, result, sequence, now_mono)
            current["latest"] = entry
            current["last_success"] = entry
            return
        if self._is_device_refused_result(result):
            until_mono = now_mono + DEVICE_REFUSED_COOLDOWN_S
            code = result.exception_code
            self._device_refused_until_mono[spec.name] = until_mono
            until_wall = _utc(self.wall_clock) + timedelta(
                seconds=DEVICE_REFUSED_COOLDOWN_S)
            latest = {
                "name": spec.name, "address": spec.address,
                "count": spec.count,
                "outcome": "device_refused",
                "raw_words": None,
                "request_started_at": _iso(result.request_started_at)
                if result.request_started_at else None,
                "response_received_at": _iso(result.response_received_at)
                if result.response_received_at else None,
                "latency_ms": result.latency_ms,
                "error": result.error,
                "error_category": "modbus_exception",
                "modbus_exception_code": code,
                "raw_bytes_hex": result.raw_bytes_hex,
                "device_refused": True,
                "device_refused_cooldown_s": DEVICE_REFUSED_COOLDOWN_S,
                "device_refused_until": _iso(until_wall),
                "limitation": (
                    f"{spec.name}_device_refused_0x{code:02x}"
                    if isinstance(code, int) and not isinstance(code, bool)
                    else f"{spec.name}_device_refused"),
                "observed_sequence": sequence,
                "source": "local_acquisition",
                "provenance": self._provenance(sequence=sequence),
                "_observed_mono": now_mono,
                "_device_refused_until_mono": until_mono,
            }
            current["latest"] = latest
            return
        self._device_refused_until_mono.pop(spec.name, None)
        current["latest"] = {
            "name": spec.name, "address": spec.address,
            "count": spec.count,
            "outcome": result.outcome
            if result.outcome != "success" else "malformed_response",
            "raw_words": None,
            "request_started_at": _iso(result.request_started_at)
            if result.request_started_at else None,
            "response_received_at": _iso(result.response_received_at)
            if result.response_received_at else None,
            "latency_ms": result.latency_ms,
            "error": result.error,
            "error_category": result.error_category,
            "modbus_exception_code": result.exception_code,
            "raw_bytes_hex": result.raw_bytes_hex,
            "observed_sequence": sequence,
            "source": "local_acquisition",
            "provenance": self._provenance(sequence=sequence),
            "_observed_mono": now_mono,
        }

    def _device_refused_status(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        names = tuple(sorted(self._device_refused_until_mono))
        limitations: list[str] = []
        for name in names:
            latest = (self._blocks.get(name) or {}).get("latest") or {}
            limitation = latest.get("limitation")
            if not isinstance(limitation, str) or not limitation:
                code = latest.get("modbus_exception_code")
                limitation = (
                    f"{name}_device_refused_0x{code:02x}"
                    if isinstance(code, int) and not isinstance(code, bool)
                    else f"{name}_device_refused")
            limitations.append(limitation)
        return names, tuple(limitations)

    @staticmethod
    def _selector_word(raw: Any) -> int | None:
        if not isinstance(raw, (list, tuple)) or len(raw) != 1:
            return None
        word = raw[0]
        if isinstance(word, bool) or not isinstance(word, int) or \
                not 0 <= word <= 0xFFFF:
            return None
        return word

    def _legacy_pcu_known_identities(self) -> dict[int, dict[str, Any]]:
        """Collect module identity evidence from ARI investigation/dual paths."""
        identities: dict[int, dict[str, Any]] = {}

        def add(module_id: Any, serial: Any, raw_words: Any, source: str) -> None:
            if isinstance(module_id, bool):
                return
            try:
                mid = int(module_id)
            except (TypeError, ValueError):
                return
            if not 1 <= mid <= 32:
                return
            serial_text = (serial.strip() if isinstance(serial, str) and
                           serial.strip() else None)
            raw = (list(raw_words)
                   if isinstance(raw_words, (list, tuple)) else None)
            conflict = False
            if raw:
                try:
                    decoded = decode_pcu_identity(raw)
                except Exception:
                    decoded = {}
                decoded_id = decoded.get("module_id")
                decoded_serial = decoded.get("serial_ascii")
                if decoded_id is not None and decoded_id != mid:
                    serial_text = None
                    conflict = True
                elif serial_text is None:
                    if isinstance(decoded_serial, str) and decoded_serial.strip():
                        serial_text = decoded_serial.strip()
                elif isinstance(decoded_serial, str) and decoded_serial.strip() \
                        and decoded_serial.strip() != serial_text:
                    serial_text = None
                    conflict = True
            existing = identities.get(mid)
            existing_raw = None
            if isinstance(existing, Mapping):
                existing_serial = existing.get("serial_ascii")
                existing_raw = existing.get("raw_words")
                conflict = conflict or bool(
                    existing.get("module_id") != mid or
                    existing.get("conflict") is True or
                    (isinstance(existing_serial, str) and
                     existing_serial.strip() and serial_text and
                     existing_serial.strip() != serial_text))
                if not conflict and isinstance(existing_raw, (list, tuple)) \
                        and isinstance(raw, (list, tuple)) and \
                        len(existing_raw) >= 2 and len(raw) >= 2 and \
                        list(existing_raw[1:]) != list(raw[1:]):
                    conflict = True
            if conflict:
                identities[mid] = {
                    "module_id": mid,
                    "serial_ascii": None,
                    "raw_words": raw if raw is not None else (
                        list(existing_raw)
                        if isinstance(existing_raw, (list, tuple)) else None),
                    "source": "identity_conflict_historical",
                    "conflict": True,
                }
                return
            identities[mid] = {
                "module_id": mid,
                "serial_ascii": serial_text,
                "raw_words": raw,
                "source": source,
            }

        investigation = self._pcu_investigation_last_verified_result
        if isinstance(investigation, Mapping):
            modules = investigation.get("modules")
            if isinstance(modules, Mapping):
                for key, module in modules.items():
                    if not isinstance(module, Mapping):
                        continue
                    identity = (module.get("identity")
                                if isinstance(module.get("identity"), Mapping)
                                else {})
                    add(identity.get("module_id", module.get("module_id", key)),
                        identity.get("serial_ascii",
                                     module.get("serial_ascii")),
                        identity.get("raw_words",
                                     identity.get("serial_raw_words")),
                        "pcu_investigation_last_verified")
        dual = self._pcu_dual_last_verified_result
        if isinstance(dual, Mapping):
            capture = (dual.get("capture")
                       if isinstance(dual.get("capture"), Mapping) else dual)
            identity = (capture.get("identity")
                        if isinstance(capture.get("identity"), Mapping)
                        else {})
            add(identity.get("module_id", capture.get("module_id")),
                identity.get("serial_ascii"),
                identity.get("raw_words"), "pcu_dual_last_verified")
            restoration = (capture.get("restoration")
                           if isinstance(capture.get("restoration"), Mapping)
                           else {})
            journal = (restoration.get("journal")
                       if isinstance(restoration.get("journal"), Mapping)
                       else {})
            original_words = journal.get("original_pcu1_identity_raw_words")
            if isinstance(original_words, (list, tuple)) and len(original_words) >= 1:
                add(original_words[0], None, original_words,
                    "pcu_dual_last_verified_restoration")
        return identities

    def _pcu_known_identities(self) -> dict[int, dict[str, Any]]:
        """Collect verified module identities, including selected read-only evidence."""
        identities = self._legacy_pcu_known_identities()
        record = self._pcu_selected_identity_record
        if isinstance(record, Mapping):
            module_id = record.get("module_id")
            serial = record.get("serial_ascii")
            raw = record.get("identity_raw_words")
            if isinstance(module_id, int) and not isinstance(module_id, bool) \
                    and 1 <= module_id <= 32 and \
                    isinstance(serial, str) and serial.strip() and \
                    isinstance(raw, (list, tuple)):
                selected_entry = {
                    "module_id": module_id,
                    "serial_ascii": serial.strip(),
                    "raw_words": list(raw),
                    "source": "pcu_selected_identity_last_verified",
                }
                existing = identities.get(module_id)
                if isinstance(existing, Mapping):
                    existing_serial = existing.get("serial_ascii")
                    conflict = bool(
                        existing.get("module_id") != module_id or
                        existing.get("conflict") is True or
                        (isinstance(existing_serial, str) and
                         existing_serial.strip() and
                         existing_serial.strip() != serial.strip()))
                    existing_raw = existing.get("raw_words")
                    if not conflict and isinstance(existing_raw, (list, tuple)) \
                            and len(existing_raw) >= 2 and len(raw) >= 2 and \
                            list(existing_raw[1:]) != list(raw[1:]):
                        conflict = True
                    if conflict:
                        identities[module_id] = {
                            "module_id": module_id,
                            "serial_ascii": None,
                            "raw_words": None,
                            "source": "identity_conflict_historical",
                            "conflict": True,
                        }
                    elif not isinstance(existing_serial, str) or \
                            not existing_serial.strip():
                        identities[module_id] = selected_entry
                else:
                    identities[module_id] = selected_entry
        return identities

    def _pcu_selected_identity_required(self) -> bool:
        """Explicit read-only selected-identity path (Labor Stage 1 contract)."""
        return bool(self.config.pcu_selected_identity_enabled)

    def _pcu_selected_identity_verification_due(
            self, selector: int | None, now_mono: float) -> bool:
        if not self._pcu_selected_identity_required():
            return False
        record = self._pcu_selected_identity_record
        if not isinstance(record, Mapping):
            return True
        if self._pcu_selected_identity_needs_verification:
            return True
        if selector is not None and (
                record.get("selector") != selector or
                record.get("module_id") != selector):
            return True
        if self._pcu_selected_identity_verified_mono is None:
            return True
        record_session = record.get("gateway_session_id")
        current_session = self._cycle_gateway_session or self._gateway_session()
        if record_session is not None and current_session is not None and \
                record_session != current_session:
            return True
        age = now_mono - self._pcu_selected_identity_verified_mono
        if age < 0 or age >= self.config.pcu_identity_interval_s:
            return True
        return False

    def _pcu_selected_identity_summary(
            self, *, verification_performed: bool, reason: str | None,
            population_result: BlockResult | None = None,
            identity_result: BlockResult | None = None) -> dict[str, Any]:
        record = self._pcu_selected_identity_record
        summary: dict[str, Any] = {
            "mode": "read_only_selected_identity",
            "verification_performed": bool(verification_performed),
            "verified": reason is None and isinstance(record, Mapping),
            "reason": reason,
            "no_selector_write": True,
            "selector_bracketed": True,
            "population_required": True,
            "serial_required": True,
        }
        if isinstance(record, Mapping):
            summary.update({
                "selector": record.get("selector"),
                "population": record.get("population"),
                "population_raw_words": list(
                    record.get("population_raw_words") or []),
                "module_id": record.get("module_id"),
                "serial_ascii": record.get("serial_ascii"),
                "identity_raw_words": list(
                    record.get("identity_raw_words") or []),
                "verified_at": record.get("verified_at"),
                "gateway_session_id": record.get("gateway_session_id"),
            })
        if population_result is not None:
            summary["attempted_population_raw_words"] = (
                list(population_result.raw)
                if population_result.raw is not None else None)
            summary["attempted_population_outcome"] = population_result.outcome
            if population_result.error_category:
                summary["attempted_population_error_category"] = \
                    population_result.error_category
        if identity_result is not None:
            summary["attempted_identity_raw_words"] = (
                list(identity_result.raw)
                if identity_result.raw is not None else None)
            summary["attempted_identity_outcome"] = identity_result.outcome
            if identity_result.error_category:
                summary["attempted_identity_error_category"] = \
                    identity_result.error_category
        if reason is not None:
            summary["verified"] = False
        return summary

    def _verify_and_persist_selected_identity(
            self, *, selector: int, pre: BlockResult,
            population_result: BlockResult, identity_result: BlockResult,
            post: BlockResult, sequence: int, now_mono: float
            ) -> tuple[bool, str | None]:
        if population_result.outcome != "success" or \
                population_result.raw is None:
            return False, (population_result.error_category or
                           population_result.outcome or "population_unavailable")
        if identity_result.outcome != "success" or \
                identity_result.raw is None:
            return False, (identity_result.error_category or
                           identity_result.outcome or "identity_unavailable")
        if post.outcome != "success" or post.raw is None:
            return False, (post.error_category or post.outcome or
                           "selector_after_unavailable")
        if pre.raw != post.raw:
            return False, "selector_inconsistent"
        verified_at = _iso(post.response_received_at) \
            if post.response_received_at else _iso(_utc(self.wall_clock))
        try:
            record = build_pcu_selected_identity_result(
                selector_before_raw=list(pre.raw),
                selector_after_raw=list(post.raw),
                selector_before_request_started_at=_iso(pre.request_started_at),
                selector_before_response_received_at=(
                    _iso(pre.response_received_at)
                    if pre.response_received_at else None),
                selector_after_request_started_at=_iso(post.request_started_at),
                selector_after_response_received_at=(
                    _iso(post.response_received_at)
                    if post.response_received_at else None),
                population_raw_words=list(population_result.raw),
                population_request_started_at=_iso(
                    population_result.request_started_at),
                population_response_received_at=(
                    _iso(population_result.response_received_at)
                    if population_result.response_received_at else None),
                identity_raw_words=list(identity_result.raw),
                identity_request_started_at=_iso(
                    identity_result.request_started_at),
                identity_response_received_at=(
                    _iso(identity_result.response_received_at)
                    if identity_result.response_received_at else None),
                population_latency_ms=population_result.latency_ms,
                identity_latency_ms=identity_result.latency_ms,
                gateway_session_id=self._cycle_gateway_session,
                sequence=sequence,
                verified_at=verified_at,
            )
        except PcuPersistenceError as exc:
            return False, exc.category or "invalid_identity_evidence"
        existing = self._pcu_selected_identity_record
        if isinstance(existing, Mapping) and \
                existing.get("selector") == selector and \
                existing.get("serial_ascii") != record.get("serial_ascii"):
            return False, "identity_mismatch_existing_record"
        historical = self._legacy_pcu_known_identities().get(selector)
        if isinstance(historical, Mapping):
            if historical.get("conflict") is True:
                return False, "identity_conflict_historical"
            historical_serial = historical.get("serial_ascii")
            live_serial = record.get("serial_ascii")
            if historical.get("module_id") != selector or (
                    isinstance(historical_serial, str) and
                    historical_serial.strip() and
                    historical_serial.strip() != live_serial):
                return False, "identity_conflict_historical"
            historical_raw = historical.get("raw_words")
            live_raw = record.get("identity_raw_words")
            if isinstance(historical_raw, (list, tuple)) and \
                    isinstance(live_raw, (list, tuple)) and \
                    len(historical_raw) >= 2 and len(live_raw) >= 2 and \
                    list(historical_raw[1:]) != list(live_raw[1:]):
                return False, "identity_conflict_historical"
        self._pcu_selected_identity_record = record
        self._pcu_selected_identity_verified_mono = now_mono
        self._pcu_selected_identity_needs_verification = False
        try:
            self.pcu_selected_identity_store.save_result(record)
        except (PcuPersistenceError, OSError) as exc:
            self._emit("pcu_selected_identity_persistence_failed", "warning", {
                "error": f"{type(exc).__name__}: {exc}",
                "file_name": self.pcu_selected_identity_store.path.name,
                "action": "kept fresh in-memory verification; will reverify after reconnect",
            })
        self._emit("pcu_selected_identity_verified", "info", {
            "selector": record.get("selector"),
            "population": record.get("population"),
            "module_id": record.get("module_id"),
            "serial_ascii": record.get("serial_ascii"),
            "verified_at": record.get("verified_at"),
            "gateway_session_id": record.get("gateway_session_id"),
            "no_selector_write": True,
        })
        return True, None

    def _invalidate_pcu_selected_identity(
            self, reason: str, sequence: int, now_mono: float) -> None:
        if not self._pcu_selected_identity_required():
            return
        was_due = self._pcu_selected_identity_needs_verification
        self._pcu_selected_identity_needs_verification = True
        self._pcu_selected_identity_verified_mono = None
        for spec in PCU_SPECS_ORDER:
            self._last_attempt_mono.pop(spec.name, None)
            internal = self._blocks.get(spec.name)
            if not isinstance(internal, dict):
                continue
            selector_check = internal.get("selector_check")
            if isinstance(selector_check, Mapping):
                check = copy.deepcopy(dict(selector_check))
                check["attribution"] = "withheld"
                check["withheld_reason"] = reason
                check["error_category"] = "selector_identity_issue"
                check["identity_verified"] = False
                identity = check.get("identity")
                if isinstance(identity, Mapping):
                    identity = dict(identity)
                    identity["verified"] = False
                    identity["reason"] = reason
                    check["identity"] = identity
                selected = check.get("selected_identity")
                if isinstance(selected, Mapping):
                    selected = dict(selected)
                    selected["verified"] = False
                    selected["reason"] = reason
                    check["selected_identity"] = selected
                internal["selector_check"] = check
            latest = internal.get("latest")
            if isinstance(latest, Mapping) and \
                    latest.get("outcome") == "success":
                withheld = dict(latest)
                raw = latest.get("raw_words")
                withheld["outcome"] = "attribution_withheld"
                withheld["raw_words"] = None
                withheld["withheld_raw_words"] = (
                    list(raw) if isinstance(raw, (list, tuple)) else None)
                withheld["error"] = (
                    f"Selected-module attribution withheld: {reason}")
                withheld["error_category"] = "selector_identity_issue"
                withheld["_observed_mono"] = now_mono
                internal["latest"] = withheld
        if not was_due:
            self._emit("pcu_selected_identity_reverification_required",
                       "warning", {
                "reason": reason,
                "sequence": sequence,
                "action": "selected PCU measurements withheld until fresh "
                          "selector/population/identity verification; no write",
            })

    def _pcu_selector_identity(
            self, selector: int | None) -> dict[str, Any]:
        known = self._pcu_known_identities()
        if selector is None or selector not in (1, 2):
            return {
                "identity_checked": bool(known),
                "identity_verified": False,
                "identity_source": "selector_readback",
                "identity_module_id": None,
                "identity_serial_ascii": None,
                "identity_reason": "selector_missing_or_invalid",
            }
        if known:
            expected = known.get(selector)
            if expected is None:
                return {
                    "identity_checked": True,
                    "identity_verified": False,
                    "identity_source": "known_module_identities",
                    "identity_module_id": selector,
                    "identity_serial_ascii": None,
                    "identity_reason": "selector_unexpected_for_known_identity",
                }
            if expected.get("conflict") is True:
                return {
                    "identity_checked": True,
                    "identity_verified": False,
                    "identity_source": expected.get("source"),
                    "identity_module_id": selector,
                    "identity_serial_ascii": None,
                    "identity_reason": "identity_conflict_historical",
                }
            if expected.get("module_id") != selector:
                return {
                    "identity_checked": True,
                    "identity_verified": False,
                    "identity_source": expected.get("source"),
                    "identity_module_id": expected.get("module_id"),
                    "identity_serial_ascii": expected.get("serial_ascii"),
                    "identity_reason": "module_identity_mismatch",
                }
            serial = expected.get("serial_ascii")
            if not isinstance(serial, str) or not serial.strip():
                return {
                    "identity_checked": True,
                    "identity_verified": False,
                    "identity_source": expected.get("source"),
                    "identity_module_id": selector,
                    "identity_serial_ascii": None,
                    "identity_reason": "serial_identity_missing",
                }
            return {
                "identity_checked": True,
                "identity_verified": True,
                "identity_source": expected.get("source"),
                "identity_module_id": selector,
                "identity_serial_ascii": serial,
                "identity_reason": None,
            }
        # No persisted/verified module identity is available yet. The selector
        # ordinal alone is insufficient for module attribution; withhold
        # selected-module values until serial/module identity evidence is
        # verified (fail closed, raw words preserved as withheld evidence).
        return {
            "identity_checked": False,
            "identity_verified": False,
            "identity_source": "selector_module_id_only",
            "identity_module_id": selector,
            "identity_serial_ascii": None,
            "identity_reason": "serial_identity_missing",
        }

    def _run_pcu_group(self, sequence: int, now_mono: float):
        """Read selector -> [population/identity] -> state/temp -> electrical
        -> selector verification.

        In selected read-only identity mode (Labor), population and identity
        are acquired inside the selector bracket on startup, after reconnect,
        on gateway-session change and at pcu_identity_interval_s. The verified
        identity is persisted owner-only; selected measurements are withheld
        unless selector, population, serial identity and freshness all pass.
        No selector write is ever performed.
        """
        selector_spec, state_spec, electrical_spec = PCU_SPECS_ORDER
        selected_identity_mode = self._pcu_selected_identity_required()
        reads = 0
        errors = 0
        connection_lost = False
        yielded = False
        if not self._cycle_allows_local_acquisition():
            return reads, errors, connection_lost, True
        pre = self._read_raw_spec(selector_spec, sequence, now_mono)
        reads += 1
        if pre.outcome != "success":
            errors += 1
        if pre.error_category == "connection_lost":
            connection_lost = True
        selector_before = self._selector_word(pre.raw)
        selector_check: dict[str, Any] = {
            "before_raw": list(pre.raw) if pre.raw is not None else None,
            "after_raw": None,
            "consistent": False,
            "before_outcome": pre.outcome,
            "after_outcome": None,
            "before_response_received_at": _iso(pre.response_received_at)
            if pre.response_received_at else None,
            "after_response_received_at": None,
            "selector_before": selector_before,
            "selector_after": None,
        }
        population_result = None
        identity_result = None
        identity_verification_performed = False
        identity_verification_error: str | None = None
        if pre.outcome != "success" or pre.raw is None:
            state_result = electrical_result = post = None
            if selected_identity_mode:
                identity_verification_error = "selector_before_unavailable"
        elif not self._cycle_allows_local_acquisition():
            yielded = True
            state_result = electrical_result = post = None
            if selected_identity_mode:
                identity_verification_error = "ownership_yielded"
        else:
            if selected_identity_mode and \
                    self._pcu_selected_identity_verification_due(
                        selector_before, now_mono):
                identity_verification_performed = True
                population_result = self._read_raw_spec(
                    PCU_POPULATION_SPEC, sequence, now_mono)
                reads += 1
                if population_result.outcome != "success":
                    errors += 1
                if population_result.error_category == "connection_lost":
                    connection_lost = True
                if not self._cycle_allows_local_acquisition():
                    yielded = True
                elif not connection_lost:
                    identity_result = self._read_raw_spec(
                        PCU_IDENTITY_SPEC, sequence, now_mono)
                    reads += 1
                    if identity_result.outcome != "success":
                        errors += 1
                    if identity_result.error_category == "connection_lost":
                        connection_lost = True
            if yielded:
                state_result = electrical_result = post = None
            elif connection_lost:
                state_result = electrical_result = post = None
            else:
                state_result = self._read_raw_spec(
                    state_spec, sequence, now_mono)
                reads += 1
                if state_result.outcome != "success":
                    errors += 1
                if state_result.error_category == "connection_lost":
                    connection_lost = True
                if not self._cycle_allows_local_acquisition():
                    yielded = True
                    electrical_result = post = None
                else:
                    electrical_result = self._read_raw_spec(
                        electrical_spec, sequence, now_mono)
                    reads += 1
                    if electrical_result.outcome != "success":
                        errors += 1
                    if electrical_result.error_category == "connection_lost":
                        connection_lost = True
                    if not self._cycle_allows_local_acquisition():
                        yielded = True
                        post = None
                    else:
                        try:
                            post = _read_block(
                                self._device, self.transport,
                                "pcu_selector_verify",
                                selector_spec.address, selector_spec.count,
                                wall_clock=self.wall_clock)
                        except Exception as exc:
                            at = _utc(self.wall_clock)
                            post = BlockResult(
                                "pcu_selector_verify", selector_spec.address,
                                selector_spec.count, at, at, None, None,
                                "communication_error",
                                f"{type(exc).__name__}: {exc}",
                                error_category=(
                                    "coordination_error"
                                    if isinstance(exc, ChannelLockError)
                                    else "communication_error"))
                        reads += 1
                        if post.outcome != "success":
                            errors += 1
                        if post.error_category == "connection_lost":
                            connection_lost = True
                        selector_after = self._selector_word(post.raw)
                        selector_check["after_outcome"] = post.outcome
                        selector_check["after_raw"] = (
                            list(post.raw) if post.raw is not None else None)
                        selector_check["after_response_received_at"] = (
                            _iso(post.response_received_at)
                            if post.response_received_at else None)
                        selector_check["selector_after"] = selector_after
                        selector_check["consistent"] = bool(
                            pre.raw == post.raw and
                            post.outcome == "success" and
                            selector_before in (1, 2) and
                            selector_after == selector_before)

        if selected_identity_mode:
            if identity_verification_error is None and \
                    not identity_verification_performed:
                record = self._pcu_selected_identity_record
                if not isinstance(record, Mapping):
                    identity_verification_error = "selected_identity_missing"
                elif record.get("selector") != selector_before or \
                        record.get("module_id") != selector_before:
                    identity_verification_error = \
                        "selected_identity_selector_mismatch"
                elif self._pcu_selected_identity_verified_mono is None:
                    identity_verification_error = \
                        "selected_identity_not_verified_this_process"
                else:
                    age = now_mono - self._pcu_selected_identity_verified_mono
                    if age < 0 or age >= self.config.pcu_identity_interval_s:
                        identity_verification_error = "selected_identity_stale"
                    else:
                        current_session = (
                            self._cycle_gateway_session or
                            self._gateway_session())
                        record_session = record.get("gateway_session_id")
                        if record_session is not None and \
                                current_session is not None and \
                                record_session != current_session:
                            identity_verification_error = \
                                "selected_identity_gateway_session_changed"
            elif identity_verification_error is None:
                if population_result is None or \
                        population_result.outcome != "success" or \
                        population_result.raw is None:
                    identity_verification_error = (
                        (population_result.error_category or
                         population_result.outcome)
                        if population_result is not None else
                        "population_unavailable")
                elif identity_result is None or \
                        identity_result.outcome != "success" or \
                        identity_result.raw is None:
                    identity_verification_error = (
                        (identity_result.error_category or
                         identity_result.outcome)
                        if identity_result is not None else
                        "identity_unavailable")
                elif not selector_check["consistent"]:
                    identity_verification_error = "selector_inconsistent"
                else:
                    ok, error = self._verify_and_persist_selected_identity(
                        selector=selector_before,
                        pre=pre,
                        population_result=population_result,
                        identity_result=identity_result,
                        post=post,
                        sequence=sequence,
                        now_mono=now_mono)
                    if not ok:
                        identity_verification_error = error
            if identity_verification_error is not None:
                self._pcu_selected_identity_needs_verification = True
                self._pcu_selected_identity_verified_mono = None
                if identity_verification_performed:
                    self._emit(
                        "pcu_selected_identity_verification_failed",
                        "warning", {
                            "selector": selector_before,
                            "reason": identity_verification_error,
                            "sequence": sequence,
                            "no_selector_write": True,
                            "action": "selected PCU measurements withheld; "
                                      "fresh read-only identity verification "
                                      "required",
                        })

        identity_check = self._pcu_selector_identity(selector_before)
        if selected_identity_mode and identity_verification_error is not None:
            identity_check = {
                "identity_checked": True,
                "identity_verified": False,
                "identity_source": "pcu_selected_identity_verification",
                "identity_module_id": (
                    selector_before if selector_before in (1, 2) else None),
                "identity_serial_ascii": None,
                "identity_reason": identity_verification_error,
            }
        selector_check.update(identity_check)
        if selected_identity_mode:
            selector_check["selected_identity"] = \
                self._pcu_selected_identity_summary(
                    verification_performed=identity_verification_performed,
                    reason=identity_verification_error,
                    population_result=population_result,
                    identity_result=identity_result)
        selector_check["identity"] = {
            "checked": identity_check.get("identity_checked"),
            "verified": identity_check.get("identity_verified"),
            "source": identity_check.get("identity_source"),
            "module_id": identity_check.get("identity_module_id"),
            "serial_ascii": identity_check.get("identity_serial_ascii"),
            "reason": identity_check.get("identity_reason"),
        }
        if not selector_check["consistent"]:
            attribution_ok = False
            attribution_reason = "selector_inconsistent"
        elif identity_check.get("identity_verified") is not True:
            attribution_ok = False
            attribution_reason = (
                str(identity_check.get("identity_reason") or
                    "identity_unverified"))
        else:
            attribution_ok = True
            attribution_reason = None
        selector_check["attribution"] = (
            "verified" if attribution_ok else "withheld")
        selector_check["withheld_reason"] = attribution_reason
        selector_check["error_category"] = (
            None if attribution_ok else (
                "selector_inconsistent"
                if not selector_check["consistent"] else
                "selector_identity_issue"))
        if not selector_check["consistent"]:
            self._emit("pcu_selector_inconsistent", "warning", {
                "request_id": None,
                "before_raw": selector_check["before_raw"],
                "after_raw": selector_check["after_raw"],
                "before_outcome": selector_check["before_outcome"],
                "after_outcome": selector_check["after_outcome"],
                "selector_before": selector_before,
                "selector_after": selector_check.get("selector_after"),
                "identity_verified": identity_check.get("identity_verified"),
                "action": "PCU selected measurements withheld as attribution_withheld; raw evidence preserved; no write performed",
            })
        elif not attribution_ok:
            self._emit("pcu_selector_identity_unverified", "warning", {
                "selector_raw": selector_check["before_raw"],
                "identity": identity_check,
                "action": "PCU selected measurements withheld as attribution_withheld; raw evidence preserved; no write performed",
            })
        for spec in PCU_SPECS_ORDER:
            self._last_attempt_mono[spec.name] = now_mono
            self._blocks.setdefault(spec.name, {
                "latest": None, "last_success": None})
            self._blocks[spec.name]["selector_check"] = selector_check

        def record_selected(spec: LocalBlockSpec, result: BlockResult | None) -> None:
            if result is None:
                return
            if result.outcome != "success" or result.raw is None:
                self._record_result(spec, result, sequence, now_mono)
                return
            if attribution_ok:
                self._record_result(spec, result, sequence, now_mono)
                return
            self._record_withheld_result(
                spec, result, reason=(
                    f"Selected-module attribution withheld: "
                    f"{selector_check['withheld_reason']}"),
                error_category=str(selector_check["error_category"]),
                sequence=sequence, now_mono=now_mono)

        if pre.outcome == "success" and pre.raw is not None:
            if attribution_ok:
                self._record_result(selector_spec, pre, sequence, now_mono)
            else:
                self._record_withheld_result(
                    selector_spec, pre, reason=(
                        f"Selected-module attribution withheld: "
                        f"{selector_check['withheld_reason']}"),
                    error_category=str(selector_check["error_category"]),
                    sequence=sequence, now_mono=now_mono)
        else:
            self._record_result(selector_spec, pre, sequence, now_mono)
        record_selected(state_spec, state_result
                        if pre.outcome == "success" and
                        pre.raw is not None else None)
        record_selected(electrical_spec, electrical_result
                        if pre.outcome == "success" and
                        pre.raw is not None else None)
        if connection_lost or errors:
            # Failed PCU-group communication also invalidates cached mask
            # support; do not keep trusting pre-failure mask evidence.
            self._invalidate_masks()
            if selected_identity_mode:
                self._pcu_selected_identity_needs_verification = True
                self._pcu_selected_identity_verified_mono = None
        if selected_identity_mode and connection_lost:
            self._invalidate_pcu_selected_identity(
                "connection_lost_reverify_required", sequence, now_mono)
        return reads, errors, connection_lost, yielded

    def _read_raw_spec(self, spec: LocalBlockSpec, sequence: int,
                       now_mono: float) -> BlockResult:
        started_clock = self.clock()
        try:
            result = _read_block(self._device, self.transport, spec.name,
                                 spec.address, spec.count,
                                 wall_clock=self.wall_clock)
        except Exception as exc:  # coordination/transport failure
            at = _utc(self.wall_clock)
            result = BlockResult(
                spec.name, spec.address, spec.count, at, at, None, None,
                "communication_error", f"{type(exc).__name__}: {exc}",
                error_category=("coordination_error"
                                if isinstance(exc, ChannelLockError)
                                else "communication_error"))
        measured_ms = max(0.0, (self.clock() - started_clock) * 1000.0)
        if result.latency_ms is not None and measured_ms > result.latency_ms:
            result = replace(result, latency_ms=round(measured_ms, 3))
        return result

    def _read_spec(self, spec: LocalBlockSpec, sequence: int,
                   now_mono: float) -> BlockResult:
        result = self._read_raw_spec(spec, sequence, now_mono)
        self._record_result(spec, result, sequence, now_mono)
        self._last_attempt_mono[spec.name] = now_mono
        device_refused = self._is_device_refused_result(result)
        if spec.name in MASK_NAMES and result.outcome == "success":
            self._mask_invalidated.discard(spec.name)
        elif device_refused and spec.name in MASK_NAMES:
            # A single device-refused mask is explicit block evidence, not a
            # serial/communication loss; do not invalidate unrelated masks.
            self._mask_invalidated.discard(spec.name)
        # Any communication failure invalidates cached capability support; the
        # next recovery cycle must reacquire reviewed masks before trusting
        # their bits again.  A device-side Modbus 0x03 refusal is block-local
        # and must not invalidate other capability masks.
        if result.outcome != "success" and not device_refused:
            self._invalidate_masks()
        return result

    @staticmethod
    def _copy_public_raw(value: Any) -> Any:
        if isinstance(value, (list, tuple)):
            return list(value)
        return value

    @staticmethod
    def _copy_public_provenance(value: Any) -> dict[str, Any]:
        if isinstance(value, Mapping):
            return dict(value)
        return {}

    @staticmethod
    def _copy_internal_block_entry(entry: Any) -> Any:
        if not isinstance(entry, Mapping):
            return None
        copied: dict[str, Any] = {}
        for key, value in entry.items():
            if key in ("raw_words", "withheld_raw_words"):
                copied[key] = (list(value)
                               if isinstance(value, (list, tuple)) else value)
            elif key == "provenance" and isinstance(value, Mapping):
                # Canonical provenance mapping is treated as immutable.
                copied[key] = value
            else:
                copied[key] = value
        return copied

    def _public_block(self, spec: LocalBlockSpec, now_mono: float, *,
                      state: _PublishedSnapshotState | None = None
                      ) -> dict[str, Any]:
        blocks_source: Mapping[str, Mapping[str, Any]] = (
            state.blocks if state is not None else self._blocks)
        invalidated = (state.mask_invalidated if state is not None
                       else self._mask_invalidated)
        base_sequence = state.sequence if state is not None else self.sequence
        current_provenance = (state.current_provenance
                              if state is not None else None)
        base_provenance_cache: dict[str, Any] | None = None

        def base_provenance() -> dict[str, Any]:
            nonlocal base_provenance_cache
            if base_provenance_cache is None:
                if current_provenance is not None:
                    base_provenance_cache = dict(current_provenance)
                else:
                    base_provenance_cache = dict(
                        self._provenance(sequence=base_sequence))
            return dict(base_provenance_cache)

        internal = blocks_source.get(spec.name) or {}
        latest = internal.get("latest")
        last_success = internal.get("last_success")
        max_age = self._block_max_age_s(spec)
        gate = self._evaluate_block_gate(
            spec, now_mono, blocks=blocks_source, invalidated=invalidated)
        capability_fields = {
            "capability_status": gate["capability_status"],
            "capability_mask": gate["capability_mask"],
        }
        if gate.get("supported_addresses") is not None:
            capability_fields["supported_addresses"] = list(
                gate.get("supported_addresses") or [])
            capability_fields["unsupported_addresses"] = list(
                gate.get("unsupported_addresses") or [])
        if latest is None:
            block = {
                "name": spec.name, "address": spec.address,
                "count": spec.count, "kind": spec.kind,
                "description": spec.description,
                "outcome": "not_acquired", "raw_words": None,
                "request_started_at": None, "response_received_at": None,
                "latency_ms": None, "error": None, "error_category": None,
                "observed_sequence": None, "age_s": None,
                "max_age_s": max_age, "fresh": False, "stale": False,
                "source": "local_acquisition", "provenance": base_provenance(),
                "last_success": None,
                **capability_fields,
            }
            if internal.get("selector_check") is not None:
                block["selector_check"] = copy.deepcopy(
                    internal["selector_check"])
            return block
        age = round(max(0.0, now_mono - latest.get("_observed_mono", now_mono)), 3)
        outcome = latest.get("outcome")
        fresh = False
        raw_words = None
        error = latest.get("error")
        error_category = latest.get("error_category")
        withheld_raw_words = latest.get("withheld_raw_words")
        if outcome == "success" and \
                spec.name in ("pcu_state_temperature", "pcu_electrical"):
            selector_check = internal.get("selector_check")
            if not isinstance(selector_check, Mapping) or \
                    selector_check.get("consistent") is not True or \
                    selector_check.get("attribution") != "verified":
                withheld_raw_words = latest.get("raw_words")
                reason = (
                    selector_check.get("withheld_reason")
                    if isinstance(selector_check, Mapping) else None)
                outcome = "attribution_withheld"
                error = ("Selected-module attribution withheld: " +
                         str(reason or "selector attribution unavailable"))
                error_category = (
                    "selector_inconsistent"
                    if not isinstance(selector_check, Mapping) or
                    selector_check.get("consistent") is not True
                    else "selector_identity_issue")
        if outcome == "success":
            if gate["gated"] and not gate["allowed"]:
                # Mask changed/expired/unsupported since the last read: never
                # expose prior support as current/fresh; last_success remains
                # separately preserved below.
                outcome = gate["skip_outcome"]
                error = gate["reason"]
                error_category = gate["skip_outcome"]
            elif age <= max_age:
                fresh = True
                raw_words = self._copy_public_raw(latest.get("raw_words"))
            else:
                outcome = "stale"
                error_category = error_category or "stale"
        elif outcome == "attribution_withheld":
            withheld_raw_words = (
                withheld_raw_words
                if isinstance(withheld_raw_words, list)
                else latest.get("withheld_raw_words"))
        if gate["gated"] and not gate["allowed"] and outcome != "attribution_withheld":
            # Explicit capability skip outcome is authoritative for the public
            # block even when the stored latest entry was a skip recorded
            # earlier under another mask state.
            if outcome in ("mask_not_acquired", "capability_unknown",
                           "unsupported_by_mask", "stale"):
                outcome = gate["skip_outcome"]
                error = gate["reason"]
                error_category = gate["skip_outcome"]
            elif outcome == "success":
                outcome = gate["skip_outcome"]
                error = gate["reason"]
                error_category = gate["skip_outcome"]
        last_success_public = None
        if last_success is not None:
            same_as_current_fresh_success = bool(
                outcome == "success" and fresh is True and
                last_success.get("observed_sequence") ==
                latest.get("observed_sequence") and
                last_success.get("response_received_at") ==
                latest.get("response_received_at") and
                latest.get("raw_words") is not None and
                last_success.get("raw_words") == latest.get("raw_words"))
            if not same_as_current_fresh_success:
                success_age = round(max(
                    0.0,
                    now_mono - last_success.get("_observed_mono", now_mono)), 3)
                last_success_public = {}
                for key, value in last_success.items():
                    if key.startswith("_"):
                        continue
                    if key in ("raw_words", "withheld_raw_words"):
                        last_success_public[key] = self._copy_public_raw(value)
                    elif key == "provenance" and isinstance(value, Mapping):
                        last_success_public[key] = dict(value)
                    else:
                        last_success_public[key] = value
                last_success_public["age_s"] = success_age
                last_success_public["fresh"] = False
                last_success_public["stale"] = bool(
                    success_age > self._block_max_age_s(spec) or not fresh or
                    outcome != "success")
        latest_provenance = latest.get("provenance")
        block = {
            "name": spec.name, "address": spec.address,
            "count": spec.count, "kind": spec.kind,
            "description": spec.description,
            "outcome": outcome,
            "raw_words": raw_words,
            "request_started_at": latest.get("request_started_at"),
            "response_received_at": latest.get("response_received_at"),
            "latency_ms": latest.get("latency_ms"),
            "error": error,
            "error_category": error_category,
            "observed_sequence": latest.get("observed_sequence"),
            "age_s": age, "max_age_s": max_age, "fresh": fresh,
            "stale": bool(not fresh),
            "source": "local_acquisition",
            "provenance": (self._copy_public_provenance(latest_provenance)
                           if latest_provenance is not None
                           else base_provenance()),
            "last_success": last_success_public,
            **capability_fields,
        }
        if outcome == "attribution_withheld":
            block["withheld_raw_words"] = self._copy_public_raw(
                withheld_raw_words)
            block["attribution_withheld"] = True
            block["withheld_reason"] = error
        if outcome == "device_refused":
            code = latest.get("modbus_exception_code")
            until_mono = latest.get("_device_refused_until_mono")
            remaining_s = (round(max(0.0, float(until_mono) - now_mono), 3)
                           if isinstance(until_mono, (int, float)) and
                           not isinstance(until_mono, bool) else None)
            block.update({
                "device_refused": True,
                "modbus_exception_code": code,
                "raw_bytes_hex": latest.get("raw_bytes_hex"),
                "device_refused_cooldown_s": latest.get(
                    "device_refused_cooldown_s", DEVICE_REFUSED_COOLDOWN_S),
                "device_refused_until": latest.get("device_refused_until"),
                "device_refused_remaining_s": remaining_s,
                "limitation": latest.get(
                    "limitation") or f"{spec.name}_device_refused",
            })
        if internal.get("selector_check") is not None:
            block["selector_check"] = copy.deepcopy(
                internal["selector_check"])
        return block

    # -- ownership status cache (per cycle / explicit handover) ---------------
    def _ownership_allowed_from_status(self, status: Mapping[str, Any]) -> bool:
        lease = status.get("lease") if isinstance(status, Mapping) else None
        if not isinstance(lease, Mapping):
            return True
        mode = lease.get("mode")
        owner_id = lease.get("owner_id")
        return bool(
            (mode == "local_acquisition" and
             owner_id == self.config.owner_id) or
            mode == "autonomous_control")

    @staticmethod
    def _copy_ownership_status(status: Mapping[str, Any]) -> dict[str, Any]:
        copied = dict(status)
        lease = copied.get("lease")
        copied["lease"] = dict(lease) if isinstance(lease, Mapping) else None
        return copied

    def _ownership_file_signature(self) -> tuple[int, int, int] | None:
        try:
            stat = self.ownership.path.stat()
        except OSError:
            return None
        return (int(stat.st_mtime_ns), int(stat.st_size), int(stat.st_ino))

    def _set_ownership_cache(self, status: Mapping[str, Any],
                             allowed: bool, *,
                             file_signature: tuple[int, int, int] | None = None
                             ) -> None:
        with self._ownership_cache_lock:
            self._ownership_cache_status = self._copy_ownership_status(status)
            self._ownership_cache_allowed = bool(allowed)
            self._ownership_cache_valid = True
            self._ownership_cache_generation = \
                self.ownership.mutation_generation
            self._ownership_cache_file_signature = (
                file_signature if file_signature is not None
                else self._ownership_file_signature())

    def _set_ownership_cache_from_lease(
            self, lease: Mapping[str, Any] | None, allowed: bool, *,
            file_signature: tuple[int, int, int] | None = None) -> None:
        status = self.ownership.status_for_lease(
            dict(lease) if isinstance(lease, Mapping) else None,
            expected_owner_id=self.config.owner_id)
        self._set_ownership_cache(
            status, allowed, file_signature=file_signature)

    def _refresh_ownership_cache(self) -> tuple[dict[str, Any], bool]:
        with self._ownership_cache_lock:
            status, signature = self.ownership.current_with_signature(
                expected_owner_id=self.config.owner_id)
            allowed = self._ownership_allowed_from_status(status)
            self._ownership_cache_status = self._copy_ownership_status(status)
            self._ownership_cache_allowed = allowed
            self._ownership_cache_valid = True
            self._ownership_cache_generation = \
                self.ownership.mutation_generation
            self._ownership_cache_file_signature = signature
            return status, allowed

    def _ownership_cache_current(self) -> bool:
        if not (self._ownership_cache_valid and
                self._ownership_cache_generation ==
                self.ownership.mutation_generation):
            return False
        # Observe cross-process lease changes and expiries without re-reading
        # the lease file/acquiring the file lock on every block or snapshot.
        if self._ownership_file_signature() != \
                self._ownership_cache_file_signature:
            return False
        status = self._ownership_cache_status or {}
        lease = status.get("lease") if isinstance(status, Mapping) else None
        if isinstance(lease, Mapping) and lease.get("expires_at"):
            expires = _parse_ts(lease.get("expires_at"))
            if expires is not None and expires <= _utc(self.wall_clock):
                return False
        return True

    def _ownership_status_snapshot(self) -> dict[str, Any]:
        with self._ownership_cache_lock:
            if not self._ownership_cache_current() or \
                    self._ownership_cache_status is None:
                self._refresh_ownership_cache()
            return self._copy_ownership_status(
                self._ownership_cache_status or {})

    def _cycle_allows_local_acquisition(self) -> bool:
        with self._ownership_cache_lock:
            if self._ownership_cache_current() and \
                    self._ownership_cache_allowed is not None:
                return self._ownership_cache_allowed
            _, allowed = self._refresh_ownership_cache()
            return allowed

    # -- immutable completed snapshot publication ------------------------------
    def _build_pcu_dual_json_locked(self, now_mono: float) -> str | None:
        if self._pcu_dual is None:
            return None
        try:
            dual = self._pcu_dual.snapshot(now_mono)
            if self.runtime is not None:
                try:
                    energy = {}
                    for module in (1, 2):
                        prefix = f"integrated_pcu_{module}_lv_"
                        counters = {}
                        for kind in ("charge", "discharge", "net"):
                            name = f"{prefix}{kind}_wh"
                            counter = self.runtime.energy.counters.get(name)
                            if counter is not None:
                                counters[kind] = {
                                    "name": name,
                                    "value_wh": counter.get("value_wh"),
                                    "last_sample_at": counter.get(
                                        "last_sample_at"),
                                    "last_source_value": counter.get(
                                        "last_source_value"),
                                }
                        energy[str(module)] = counters
                    dual["energy"] = energy
                except Exception as exc:
                    dual["energy_error"] = f"{type(exc).__name__}: {exc}"
            # Optional PCU publication must never block or corrupt the
            # essential snapshot. Verify serializability here before
            # exposing it through the authenticated HTTP API.
            return json.dumps(dual, sort_keys=True, separators=(",", ":"))
        except Exception as exc:
            error_text = f"{type(exc).__name__}: {exc}"
            failure = self._pcu_dual_failure_payload(error_text)
            if error_text != self._pcu_dual_publication_error_emitted:
                self._pcu_dual_publication_error_emitted = error_text
                self._emit("pcu_dual_publication_failed", "error", {
                    "error": error_text,
                    "error_category": "pcu_dual_publication_failed",
                    "action": "optional PCU publication isolated; "
                              "essential acquisition and restoration "
                              "state remain active",
                })
            try:
                return json.dumps(failure, sort_keys=True,
                                  separators=(",", ":"))
            except Exception:
                return None

    def _freeze_published_state_locked(self) -> _PublishedSnapshotState:
        now_mono = self.clock()
        now_dt = _iso(_utc(self.wall_clock))
        blocks_copy: dict[str, dict[str, Any]] = {}
        for name, internal in self._blocks.items():
            frozen: dict[str, Any] = {}
            for key, value in internal.items():
                if key in ("latest", "last_success"):
                    frozen[key] = (self._copy_internal_block_entry(value)
                                   if value is not None else None)
                elif key == "selector_check":
                    frozen[key] = copy.deepcopy(value)
                else:
                    frozen[key] = value
            blocks_copy[name] = frozen
        gateway_session = self._resolved_gateway_session(self.sequence)
        current_provenance = self._provenance(sequence=self.sequence)
        investigation_pending = None
        if self._pcu_investigation is not None:
            investigation_pending = {
                "transaction_id": self._pcu_investigation.transaction_id,
                "offline": True,
                "stage": self._pcu_investigation._stage_index,
            }
        investigation_json = (
            json.dumps(self._pcu_investigation_result, sort_keys=True,
                       separators=(",", ":"))
            if self._pcu_investigation_result is not None else None)
        investigation_last_json = (
            json.dumps(self._pcu_investigation_last_verified_result,
                       sort_keys=True, separators=(",", ":"))
            if self._pcu_investigation_last_verified_result is not None
            else None)
        dual_json = self._build_pcu_dual_json_locked(now_mono)
        dual_last_json = (
            json.dumps(self._pcu_dual_last_verified_result, sort_keys=True,
                       separators=(",", ":"))
            if self._pcu_dual_last_verified_result is not None else None)
        if self._pcu_dual is not None:
            try:
                last_save_error = self._pcu_dual.capture_persistence_error
            except Exception:
                last_save_error = None
        else:
            last_save_error = None
        dual_persistence = {
            "file_name": self.pcu_dual_capture_store.path.name,
            "loaded": self._pcu_dual_last_verified_result is not None,
            "load_error": self._pcu_dual_last_verified_load_error,
            "last_save_error": last_save_error,
        }
        return _PublishedSnapshotState(
            blocks=blocks_copy,
            mask_invalidated=frozenset(self._mask_invalidated),
            sequence=self.sequence,
            cycle_started_at=self._cycle_started_at,
            cycle_completed_at=self._cycle_completed_at,
            generated_at=self._cycle_completed_at or now_dt,
            communication_outcome=self._communication_outcome,
            cycle_outcome=self._cycle_outcome,
            limitations=tuple(self._limitations),
            degraded_blocks=tuple(self._degraded_blocks),
            overrun=bool(self._overrun),
            last_cycle_duration_s=self._last_cycle_duration_s,
            last_cycle_est_s=self._last_cycle_est_s,
            last_control_blocks=self._last_control_blocks,
            pcu_group_deferrals=self._pcu_group_deferrals,
            last_pcu_deferral_reason=self._last_pcu_deferral_reason,
            pcu_investigation_pending=investigation_pending,
            pcu_investigation_json=investigation_json,
            pcu_investigation_last_verified_json=investigation_last_json,
            pcu_dual_json=dual_json,
            pcu_dual_last_verified_json=dual_last_json,
            pcu_dual_persistence=dual_persistence,
            gateway_session_id=gateway_session,
            current_provenance=current_provenance,
        )

    def _compose_snapshot_from_state(
            self, state: _PublishedSnapshotState) -> dict[str, Any]:
        now_mono = self.clock()
        specs = list(ALL_SPECS if self.config.pcu_enabled else
                     tuple(spec for spec in ALL_SPECS
                           if spec.interval_group != "pcu"))
        spec_names = {spec.name for spec in specs}
        for name, extra in EXTRA_SPECS_BY_NAME.items():
            if name in state.blocks and name not in spec_names:
                specs.append(extra)
                spec_names.add(name)
        blocks = {
            spec.name: self._public_block(spec, now_mono, state=state)
            for spec in specs
        }
        ownership = self._ownership_status_snapshot()
        paused = (ownership.get("lease") is not None and
                  not ownership.get("local_acquisition_allowed"))
        snapshot: dict[str, Any] = {
            "contract": SNAPSHOT_CONTRACT,
            "service": SERVICE_NAME,
            "service_version": VERSION,
            "generated_at": state.generated_at,
            "source": "local_acquisition",
            "read_only": True,
            "physical_write_capability": False,
            "command_credentials_configured": False,
            "device_id": self.config.device_id,
            "owner_id": self.config.owner_id,
            "catalogue_id": self.config.catalogue_id,
            "catalogue_version": self.config.catalogue_version,
            "config_digest": self.config.config_digest,
            "sequence": state.sequence,
            "cycle_started_at": state.cycle_started_at,
            "cycle_completed_at": state.cycle_completed_at,
            "communication_outcome": state.communication_outcome,
            "cycle_outcome": state.cycle_outcome,
            "limitations": list(state.limitations),
            "degraded_blocks": list(state.degraded_blocks),
            "overrun": state.overrun,
            "paused_for_ownership": paused,
            "ownership": ownership,
            "gateway": {
                "protocol": "ari-rtu-gateway/1",
                "channel": self.config.gateway.channel,
                "slave_id": self.config.gateway.slave_id,
                "gateway_session_id": state.gateway_session_id,
                "write_capability": False,
            },
            "scheduling": {
                "poll_interval_s": self.config.poll_interval_s,
                "cycle_budget_s": self.config.cycle_budget_s,
                "max_control_blocks_per_cycle":
                    self.config.max_control_blocks_per_cycle,
                "last_cycle_duration_s": state.last_cycle_duration_s,
                "last_cycle_estimated_s": state.last_cycle_est_s,
                "last_control_blocks": state.last_control_blocks,
                "timing_basis": "phase3a_measured_defaults_plus_recent_max",
                "latency_estimator": "robust_median_bounded_single_sample",
                "pcu_group_deferrals": state.pcu_group_deferrals,
                "last_pcu_deferral_reason":
                    state.last_pcu_deferral_reason,
            },
            "blocks": blocks,
        }
        if state.pcu_investigation_pending is not None:
            snapshot["pcu_investigation_pending"] = dict(
                state.pcu_investigation_pending)
        if state.pcu_investigation_json is not None:
            snapshot["pcu_investigation"] = json.loads(
                state.pcu_investigation_json)
        if state.pcu_investigation_last_verified_json is not None:
            snapshot["pcu_investigation_last_verified"] = json.loads(
                state.pcu_investigation_last_verified_json)
        if state.pcu_dual_json is not None:
            snapshot["pcu_dual"] = json.loads(state.pcu_dual_json)
        if state.pcu_dual_last_verified_json is not None:
            snapshot["pcu_dual_last_verified"] = json.loads(
                state.pcu_dual_last_verified_json)
        snapshot["pcu_dual_persistence"] = dict(state.pcu_dual_persistence)
        return snapshot

    def _publish_snapshot_locked(self) -> dict[str, Any]:
        state = self._freeze_published_state_locked()
        with self._snapshot_lock:
            self._published_state = state
        return self._compose_snapshot_from_state(state)

    def republish_snapshot(self) -> dict[str, Any]:
        """Republish the completed state after a coordinated out-of-cycle update.

        Used only after an explicitly owner-coordinated transaction publishes
        its consolidated result; normal cycles publish at cycle end.
        """
        with self._lock:
            if self._closed:
                with self._snapshot_lock:
                    state = self._published_state
                if state is not None:
                    return self._compose_snapshot_from_state(state)
                raise RuntimeError("local acquisition owner is closed")
            return self._publish_snapshot_locked()

    def snapshot(self) -> dict[str, Any]:
        with self._snapshot_lock:
            state = self._published_state
        if state is None:
            with self._lock:
                return self._publish_snapshot_locked()
        return self._compose_snapshot_from_state(state)

    def _pcu_dual_failure_payload(self, error_text: str) -> dict[str, Any]:
        """Explicit optional-publication error while preserving restoration facts."""
        scheduler = self._pcu_dual
        restoration: dict[str, Any] = {
            "required": False, "verified": False, "status": None,
            "transaction_id": None, "restore_attempts": 0,
            "blocked_reason": None, "journal_file_name": None,
        }
        blocked_reason = None
        if scheduler is not None:
            try:
                record = getattr(scheduler, "_journal_record", None) or {}
                journal = getattr(scheduler, "journal", None)
                restoration = {
                    "required": bool(getattr(
                        scheduler, "_restoration_required", False)),
                    "verified": bool(getattr(
                        scheduler, "_restoration_verified", False)),
                    "status": record.get("status"),
                    "transaction_id": record.get("transaction_id"),
                    "restore_attempts": record.get("restore_attempts", 0),
                    "blocked_reason": getattr(scheduler, "_blocked_reason", None),
                    "journal_file_name": (
                        getattr(getattr(journal, "path", None), "name", None)),
                }
                blocked_reason = getattr(scheduler, "_blocked_reason", None)
            except Exception:
                pass
        return {
            "contract": PCU_DUAL_CONTRACT,
            "enabled": True,
            "capture_mode": "unavailable",
            "publication_error": error_text,
            "error_category": "pcu_dual_publication_failed",
            "modules": {},
            "restoration": restoration,
            "blocked_reason": blocked_reason,
            "physical_write_capability": True,
            "activation_state": "publication_error",
        }

    # -- scheduled cycle --------------------------------------------------------
    def _emit(self, event: str, severity: str,
              details: Mapping[str, Any] | None = None) -> None:
        try:
            self.event_log.append(event, severity=severity, details=details)
        except OSError:
            pass

    def _emit_selector_audit_entry(self, entry: Mapping[str, Any]) -> None:
        """Project one durable selector-audit entry read-only into EventLog.

        The hash-chained selector audit journal is the authoritative physical
        write/restoration evidence; this event carries its sequence/hash and
        bounded summary so the System Log local-event projection exposes the
        same chain without introducing a second operational database.
        """
        try:
            audit_event = str(entry.get("event") or "selector_audit")
            outcome = str(entry.get("outcome") or "")
            error = entry.get("error")
            if audit_event.endswith("failed") or error or \
                    outcome in ("write_failed", "restoration_failed"):
                severity = "error"
            elif audit_event.endswith("result") and \
                    entry.get("write_acknowledged") is True:
                severity = "success"
            else:
                severity = "info"
            self._emit("pcu_selector_audit", severity, {
                "audit_contract": entry.get("contract"),
                "audit_event": audit_event,
                "audit_sequence": entry.get("sequence"),
                "audit_hash": entry.get("hash"),
                "audit_prev_hash": entry.get("prev_hash"),
                "audit_source": entry.get("source"),
                "transaction_id": entry.get("transaction_id"),
                "action": entry.get("action"),
                "selector": entry.get("selector"),
                "outcome": entry.get("outcome"),
                "write_acknowledged": entry.get("write_acknowledged"),
                "outcome_unknown": entry.get("outcome_unknown"),
                "definitely_not_transmitted": entry.get(
                    "definitely_not_transmitted"),
                "serial_write_attempted": entry.get(
                    "serial_write_attempted"),
                "readback_raw_words": entry.get("readback_raw_words"),
                "readback_match": entry.get("readback_match"),
                "stage": entry.get("stage"),
                "selector_raw_words": entry.get("selector_raw_words"),
                "selector_matches_original": entry.get(
                    "selector_matches_original"),
                "identity_matches_original": entry.get(
                    "identity_matches_original"),
                "restoration_required": entry.get("restoration_required"),
                "restoration_verified": entry.get("restoration_verified"),
                "error_category": entry.get("error_category"),
                "error": entry.get("error"),
            })
        except Exception:
            pass

    def _fail_pending(self, category: str, message: str) -> None:
        while self._pending:
            pending = self._pending.popleft()
            pending.result = {
                "request_status": "failure", "request_id": pending.request_id,
                "address": pending.address, "quantity": pending.quantity,
                "raw_words": None, "outcome": category,
                "error_category": category, "error": message,
                "source": "local_acquisition",
                "provenance": self._provenance(),
            }
            pending.event.set()

    def _run_scheduled_cycle(self) -> dict[str, Any]:
        now_mono = self.clock()
        wall = _utc(self.wall_clock)
        self.sequence += 1
        self.cycle_count += 1
        sequence = self.sequence
        self._cycle_started_at = _iso(wall)
        self._cycle_started_mono = now_mono
        self._resume_requested = False
        self._cycle_gateway_session = self._gateway_session()
        self._cycle_gateway_session_sequence = sequence
        if self._pcu_selected_identity_required() and \
                isinstance(self._pcu_selected_identity_record, Mapping):
            record_session = self._pcu_selected_identity_record.get(
                "gateway_session_id")
            if record_session is not None and \
                    self._cycle_gateway_session is not None and \
                    record_session != self._cycle_gateway_session:
                self._invalidate_pcu_selected_identity(
                    "gateway_session_changed_reverify_required",
                    sequence, now_mono)
        lease, allowed, lease_signature = self.ownership.ensure_local_state(
            self.config.owner_id, ttl_s=self.config.ownership_ttl_s)
        # Validate ownership once per cycle (including conflict checks); the
        # per-block loop uses this cached decision and is invalidated
        # immediately by explicit ownership handover methods. The file
        # signature was captured under the same file lock as the lease read,
        # so a concurrent handover cannot be associated with the stale lease.
        self._set_ownership_cache_from_lease(
            lease, allowed, file_signature=lease_signature)
        if not allowed:
            if not self._paused_for_ownership:
                self._emit("ownership_yielded", "warning", {
                    "lease": lease, "owner_id": self.config.owner_id})
            self._paused_for_ownership = True
            self._fail_pending("ownership_paused",
                               "Local acquisition yielded to another ownership lease")
            self._communication_outcome = "paused_for_ownership"
            self._cycle_outcome = "paused_for_ownership"
            self._degraded_blocks, self._limitations = \
                self._device_refused_status()
            self._overrun = False
            self._last_cycle_duration_s = round(self.clock() - now_mono, 3)
            self._cycle_completed_at = _iso(_utc(self.wall_clock))
            return self._publish_snapshot_locked()
        if self._paused_for_ownership:
            self._paused_for_ownership = False
            self._emit("ownership_resumed", "info", {
                "owner_id": self.config.owner_id})
        errors = 0
        reads = 0
        control_reads = 0
        estimated_total = 0.0
        connection_lost = False
        yielded = False
        with self._condition:
            self._gateway_busy = True
        try:
            # Essential one-second sequence (existing reviewed plan). AC/PV/
            # battery first, then the LOAD/EPS capability mask, then only the
            # LOAD registers that the fresh self-bit-valid mask supports.
            for spec in ESSENTIAL_SPECS:
                if connection_lost:
                    break
                if not self._cycle_allows_local_acquisition():
                    yielded = True
                    break
                if self.clock() < self._device_refused_until_mono.get(
                        spec.name, float("-inf")):
                    continue
                if spec.name in LOAD_REGISTER_NAMES:
                    gate = self._evaluate_block_gate(spec, self.clock())
                    if gate["gated"] and not gate["allowed"]:
                        self._record_skip_result(
                            spec, gate["skip_outcome"], gate["reason"],
                            sequence, self.clock(), gate)
                        self._last_attempt_mono[spec.name] = self.clock()
                        continue
                estimated_total += self._timing.estimate(spec, self.clock())
                result = self._read_spec(spec, sequence, self.clock())
                reads += 1
                if result.outcome != "success" and \
                        not self._is_device_refused_result(result):
                    errors += 1
                if result.error_category == "connection_lost":
                    connection_lost = True
                if not self._cycle_allows_local_acquisition():
                    yielded = True
                    break

            # Optional state/DC bus and control blocks in measured budget slack.
            max_control = self.config.max_control_blocks_per_cycle
            max_dual_actions = max(1, int(
                self.config.pcu_dual.max_actions_per_cycle))
            dual_actions_run = 0

            def advance_dual_actions(limit: int) -> None:
                nonlocal reads, control_reads, estimated_total, \
                    connection_lost, yielded, dual_actions_run
                if connection_lost or yielded or self._pcu_dual is None or \
                        self._pcu_investigation is not None:
                    return
                prerequisites = self._pcu_dual_prerequisites(self.clock())
                self._pcu_dual.update_owner_prerequisites(
                    prerequisites["ready"], prerequisites["blockers"],
                    prerequisites["details"])
                self._track_pcu_dual_startup()
                for _ in range(max(0, int(limit))):
                    if connection_lost or yielded or \
                            dual_actions_run >= max_dual_actions:
                        break
                    if not self._cycle_allows_local_acquisition():
                        yielded = True
                        break
                    try:
                        action = self._pcu_dual.next_action(self.clock())
                    except Exception as exc:
                        # Optional scheduler failure must never crash essential
                        # acquisition; fail closed and preserve restoration state.
                        self._pcu_dual.mark_blocked(
                            f"scheduler_next_action_failed:{type(exc).__name__}: {exc}")
                        self._emit("pcu_dual_scheduler_blocked", "error", {
                            "reason": self._pcu_dual.blocked_reason,
                            "action": "next_action",
                        })
                        break
                    self._observe_pcu_dual_trial_persistence()
                    if action is None:
                        break
                    if action["operation"] == "fc03_read":
                        # PCU identity/population reads are not in the fixed
                        # block spec map; keep a conservative measured floor.
                        step_estimate = max(
                            0.070,
                            self._timing.estimate_range(
                                action["address"], action["quantity"],
                                self.clock()))
                    else:
                        step_estimate = max(
                            PCU_DUAL_SELECTOR_WRITE_ESTIMATE_S,
                            self._timing.estimate_range(
                                0x6044, 1, self.clock()))
                    elapsed = self.clock() - now_mono
                    if control_reads >= max_control or \
                            elapsed + step_estimate + \
                            self.config.on_demand_margin_s > \
                            self.config.cycle_budget_s:
                        break
                    estimated_total += step_estimate
                    control_reads += 1
                    dual_actions_run += 1
                    self._execute_pcu_dual_action(action, sequence)
                    reads += 1
                    self._drain_pcu_dual_energy_events()
                    if self._pcu_dual.blocked_reason is not None:
                        break

            # While a PCU 2 capture/restoration or selector-recovery
            # transaction is active, reserve one bounded control slot and run
            # one scheduler step immediately after essential acquisition so
            # the selector-2 exposure window cannot be starved by due control
            # backlog.  Essential reads still run first, protection/control
            # blocks retain the remaining control slots and cycle budget, and
            # the exact precheck/write/identity/restore sequence is unchanged.
            try:
                selector_transaction_active = bool(
                    self._pcu_dual is not None and
                    self._pcu_dual.selector_transaction_active)
            except Exception as exc:
                if self._pcu_dual is not None:
                    self._pcu_dual.mark_blocked(
                        f"scheduler_state_failed:{type(exc).__name__}: {exc}")
                    self._emit("pcu_dual_scheduler_blocked", "error", {
                        "reason": self._pcu_dual.blocked_reason,
                        "action": "selector_transaction_active",
                    })
                selector_transaction_active = False
            if self._pcu_dual is not None and \
                    self._pcu_investigation is None and \
                    max_control >= 2 and selector_transaction_active:
                advance_dual_actions(1)

            now = self.clock()
            candidates: list[
                tuple[float, int, float, int, LocalBlockSpec | None]] = []
            if not yielded:
                partial_fault = self._partial_fault_block_spec(now)
                control_specs = CONTROL_SPECS_ORDER + (
                    (partial_fault,) if partial_fault is not None else ())
                mandatory_fresh = {
                    STATE_SPEC.name, DC_BUS_SPEC.name,
                    PARTIAL_FAULT_BLOCK.name}
                # Safety-critical protection/BMS/fault blocks and state/DC-bus
                # evidence form the first mandatory tier.  Required EMS
                # control blocks remain mandatory for hard-budget purposes but
                # yield to protection freshness deadlines.
                critical_names = set(mandatory_fresh) | set(
                    MANDATORY_PROTECTION_NAMES)
                required_control_names = {
                    spec.name for spec in CONTROL_SPECS_ORDER}
                mandatory_deadline = (critical_names |
                                      required_control_names)
                for spec in ((STATE_SPEC, DC_BUS_SPEC) + OPTIONAL_MASK_SPECS +
                             control_specs):
                    last = self._last_attempt_mono.get(spec.name)
                    refused_until = self._device_refused_until_mono.get(
                        spec.name)
                    if refused_until is not None:
                        # Explicit device refusal: skip FC03 on every cycle
                        # until the bounded cooldown expires.
                        due_at = refused_until
                    else:
                        interval = self._interval_for(spec)
                        due_at = (last + interval) if last is not None else 0.0
                    if spec.name in MASK_NAMES and \
                            spec.name in self._mask_invalidated and \
                            refused_until is None:
                        # Reacquire masks before trusting capability support
                        # again after communication recovery.
                        due_at = -1.0
                    if now >= due_at:
                        max_age = self._block_max_age_s(spec)
                        deadline_at = (
                            last + max_age if last is not None
                            else now + max_age)
                        if spec.name in MASK_NAMES:
                            tier = 0
                            sort_deadline = due_at
                        elif spec.name in critical_names:
                            tier = 1
                            sort_deadline = deadline_at
                        elif spec.name in required_control_names:
                            tier = 2
                            sort_deadline = deadline_at
                        else:
                            tier = 2
                            sort_deadline = deadline_at
                        order = SPEC_ORDER.get(spec.name)
                        if order is None and \
                                spec.name == PARTIAL_FAULT_BLOCK.name:
                            order = SPEC_ORDER.get(
                                "fault_words_1_18", len(ALL_SPECS))
                        if order is None:
                            order = len(ALL_SPECS)
                        candidates.append((
                            due_at, tier, sort_deadline, order, spec))
                if self.config.pcu_enabled:
                    pcu_attempts = [self._last_attempt_mono[spec.name]
                                    for spec in PCU_SPECS_ORDER
                                    if spec.name in self._last_attempt_mono]
                    pcu_last = max(pcu_attempts) if pcu_attempts else None
                    pcu_due = (pcu_last + self.config.pcu_interval_s
                               if pcu_last is not None else 0.0)
                    if now >= pcu_due and self._pcu_investigation is None and \
                            self._pcu_dual is None:
                        # Optional PCU telemetry remains in the required-control
                        # tier but after finite safety deadlines and before
                        # slack-only work.
                        candidates.append((pcu_due, 2, float("inf"),
                                           ALL_SPECS.index(PCU_SPECS_ORDER[0]), None))
                # Due reviewed masks are evaluated first so a refreshed mask
                # is never bypassed by a gated read in the same cycle; then
                # mandatory protection/state by earliest freshness deadline,
                # then required control/PCU work.
                candidates.sort(key=lambda item: (
                    item[1], item[2], item[0], item[3]))
            for _due_at, _priority, _deadline_at, _order, spec in candidates:
                if connection_lost or control_reads >= max_control or yielded:
                    break
                if not self._cycle_allows_local_acquisition():
                    yielded = True
                    break
                if spec is None:
                    if control_reads + len(PCU_SPECS_ORDER) > max_control:
                        self._pcu_group_deferrals += 1
                        self._last_pcu_deferral_reason = "control_slots_busy"
                        continue
                    estimate = (sum(self._timing.estimate(item, self.clock())
                                    for item in PCU_SPECS_ORDER) +
                                self._timing.estimate(
                                    LocalBlockSpec(
                                        "pcu_selector_verify", 0x6044, 1,
                                        "pcu", "pcu",
                                        "PCU selector after check"),
                                    self.clock()))
                    if self._pcu_selected_identity_required():
                        record = self._pcu_selected_identity_record
                        rec_selector = (record.get("selector")
                                        if isinstance(record, Mapping) else None)
                        if self._pcu_selected_identity_verification_due(
                                rec_selector, self.clock()):
                            estimate += (
                                self._timing.estimate(
                                    PCU_POPULATION_SPEC, self.clock()) +
                                self._timing.estimate(
                                    PCU_IDENTITY_SPEC, self.clock()))
                    elapsed = self.clock() - now_mono
                    # The optional 4-read selected-PCU group is a single
                    # periodic unit.  Essential acquisition alone takes
                    # ~0.60-0.64 s of the 0.90 s soft control budget, so
                    # applying the ordinary soft budget + on-demand margin
                    # here starved the group for multiple cycles and caused
                    # false stale transitions.  Allow this read-only slow
                    # group up to the hard poll-interval deadline (keeping
                    # the same margin below 1 s); protection/control reads
                    # still retain priority under cycle_budget_s.
                    pcu_deadline = self.config.poll_interval_s
                    if elapsed + estimate + self.config.on_demand_margin_s > \
                            pcu_deadline:
                        self._pcu_group_deferrals += 1
                        self._last_pcu_deferral_reason = "poll_deadline"
                        continue
                    self._last_pcu_deferral_reason = None
                    estimated_total += estimate
                    group_reads, group_errors, group_lost, group_yielded = \
                        self._run_pcu_group(sequence, self.clock())
                    reads += group_reads
                    errors += group_errors
                    control_reads += len(PCU_SPECS_ORDER)
                    if group_lost:
                        connection_lost = True
                    if group_yielded:
                        yielded = True
                    continue
                gate = self._evaluate_block_gate(spec, self.clock())
                if gate["gated"] and not gate["allowed"]:
                    self._record_skip_result(
                        spec, gate["skip_outcome"], gate["reason"],
                        sequence, self.clock(), gate)
                    self._last_attempt_mono[spec.name] = self.clock()
                    continue
                estimate = self._timing.estimate(spec, self.clock())
                elapsed = self.clock() - now_mono
                margin = self.config.on_demand_margin_s
                soft_limit = self.config.cycle_budget_s
                is_mandatory = spec.name in mandatory_deadline
                if is_mandatory:
                    # Mandatory evidence may exceed the soft target up to the
                    # hard poll interval (still capped by max_control).  If a
                    # genuinely slow read would not fit even there, allow it
                    # once deadline pressure requires refresh so protection
                    # freshness is never silently starved.
                    hard_limit = max(soft_limit,
                                     self.config.poll_interval_s)
                    fits_soft = elapsed + estimate + margin <= soft_limit
                    fits_hard = elapsed + estimate + margin <= hard_limit
                    last_attempt = self._last_attempt_mono.get(spec.name)
                    if last_attempt is None:
                        # Never-acquired mandatory evidence is immediately
                        # deadline-critical (no fabricated freshness).
                        nearing_deadline = True
                    else:
                        deadline_at = (
                            last_attempt + self._block_max_age_s(spec))
                        nearing_deadline = (
                            deadline_at - self.clock()
                            <= max(self._interval_for(spec),
                                   estimate + margin))
                    if not (fits_soft or fits_hard or nearing_deadline):
                        continue
                elif elapsed + estimate + margin > soft_limit:
                    continue
                estimated_total += estimate
                result = self._read_spec(spec, sequence, self.clock())
                reads += 1
                control_reads += 1
                if result.outcome != "success" and \
                        not self._is_device_refused_result(result):
                    errors += 1
                if result.error_category == "connection_lost":
                    connection_lost = True

            # Remaining bounded automatic dual-PCU actions share any residual
            # control slots and measured cycle slack after essential and due
            # protection/control work.
            advance_dual_actions(max_dual_actions - dual_actions_run)

            # An offline one-shot PCU investigation is advanced by at most one
            # step per cycle, only after essential + due protection/control
            # reads and only when cycle slack remains.  It cannot delay the
            # protection acquisition cadence and never creates a second poller.
            if not connection_lost and not yielded and \
                    self._pcu_investigation is not None:
                action = self._pcu_investigation.next_action()
                if action is not None:
                    if action["operation"] == "fc03_read":
                        step_estimate = self._timing.estimate_range(
                            action["address"], action["quantity"], self.clock())
                    else:
                        step_estimate = 0.080
                    elapsed = self.clock() - now_mono
                    if control_reads < max_control and \
                            elapsed + step_estimate + \
                            self.config.on_demand_margin_s <= \
                            self.config.cycle_budget_s:
                        estimated_total += step_estimate
                        control_reads += 1
                        self._execute_pcu_investigation_action(
                            action, sequence)
                        reads += 1
            if connection_lost and self._pcu_selected_identity_required():
                self._invalidate_pcu_selected_identity(
                    "connection_lost_reverify_required",
                    sequence, self.clock())
        finally:
            with self._condition:
                self._gateway_busy = False
                self._condition.notify_all()

        completed = self.clock()
        elapsed = completed - now_mono
        self._cycle_completed_at = _iso(_utc(self.wall_clock))
        self._overrun = elapsed > self.config.poll_interval_s
        self._last_cycle_duration_s = round(elapsed, 3)
        self._last_cycle_est_s = round(estimated_total, 3)
        self._last_control_blocks = control_reads
        if yielded:
            if not self._paused_for_ownership:
                self._emit("ownership_yielded", "warning", {
                    "owner_id": self.config.owner_id,
                    "reason": "control lease preempted local acquisition"})
            self._paused_for_ownership = True
            self._fail_pending("ownership_paused",
                               "Local acquisition yielded to another ownership lease")
            self._communication_outcome = "paused_for_ownership"
            self._cycle_outcome = "paused_for_ownership"
            self._degraded_blocks, self._limitations = \
                self._device_refused_status()
            self._maybe_persist()
            return self._publish_snapshot_locked()
        self._degraded_blocks, self._limitations = \
            self._device_refused_status()
        if errors > 0:
            self._communication_outcome = (
                "partial_failure" if reads > 0 else "no_reads")
            self._cycle_outcome = "communication_failure"
        elif reads == 0:
            self._communication_outcome = "no_reads"
            self._cycle_outcome = "communication_failure"
        elif self._degraded_blocks:
            self._communication_outcome = "degraded"
            self._cycle_outcome = "degraded"
        else:
            self._communication_outcome = "success"
            self._cycle_outcome = "complete_success"
        if errors == 0:
            self.successful_cycles += 1
            if self._cycle_outcome == "degraded":
                self.degraded_cycles += 1
        else:
            self.failed_cycles += 1
        self._maybe_persist()
        return self._publish_snapshot_locked()

    def _execute_pcu_dual_action(self, action: dict[str, Any],
                                 sequence: int) -> None:
        scheduler = self._pcu_dual
        if scheduler is None:
            return
        if action.get("operation") == "fc16_write" and \
                action.get("name") == "select_pcu2":
            # Re-check every prerequisite, including fresh controller-confirmed
            # EMS active regulation and decoded safety values, immediately
            # before a NEW optional selector target write.  Loss here refuses
            # dispatch before journal reservation/transmission (zero writes);
            # outstanding restoration/recovery phases remain runnable.
            pre_dispatch = self._pcu_dual_prerequisites(
                self.clock(), refresh_ownership=True)
            scheduler.update_owner_prerequisites(
                pre_dispatch["ready"], pre_dispatch["blockers"],
                pre_dispatch["details"])
            self._track_pcu_dual_startup()
            self._observe_pcu_dual_trial_persistence()
            if not pre_dispatch["ready"]:
                self._emit("pcu_dual_target_write_refused", "warning", {
                    "blockers": pre_dispatch["blockers"],
                    "details": pre_dispatch["details"],
                    "action": (
                        "select_pcu2 refused before serial transmission; "
                        "no selector write attempted"),
                })
                return
        request_at = _utc(self.wall_clock)
        started = self.clock()
        result: Any = None
        error: BaseException | None = None
        try:
            scheduler.prepare_action(action)
        except Exception as exc:
            if getattr(exc, "selector_audit_reservation_failed", False) or \
                    getattr(exc, "category", None) == "selector_audit_unavailable":
                # The new target write was refused before transmission because
                # its durable audit reservation failed.  Do not globally block
                # the scheduler: restoration verification/recovery remains
                # runnable and the target is never sent unaudited.
                error = exc
                self._emit("pcu_selector_audit_reservation_failed", "error", {
                    "action": action.get("name"),
                    "request_id": action.get("request_id"),
                    "error_type": type(exc).__name__,
                    "error_category": getattr(
                        exc, "category", "selector_audit_unavailable"),
                    "physical_write_attempted": False,
                    "restoration_path_remains_runnable": True,
                })
            else:
                try:
                    exc.selector_pre_transmission_refusal = True
                except Exception:
                    pass
                scheduler.mark_blocked(
                    f"selector_journal_prepare_failed:{type(exc).__name__}: {exc}")
                error = exc
        if error is None:
            try:
                if action["operation"] == "fc03_read":
                    block = _read_block(
                        self._device, self.transport,
                        f"pcu_dual_{action['name']}",
                        int(action["address"]), int(action["quantity"]),
                        wall_clock=self.wall_clock)
                    read_response_at = _utc(self.wall_clock)
                    result = {
                        "outcome": block.outcome,
                        "raw_words": (list(block.raw)
                                      if block.raw is not None else None),
                        "error": block.error,
                        "error_category": block.error_category,
                        "request_started_at": request_at,
                        "response_received_at": read_response_at,
                        "latency_ms": block.latency_ms,
                    }
                else:
                    if self.pcu_selector_authority is None:
                        raise RuntimeError(
                            "dedicated PCU selector authority is unavailable")
                    value = int(action["words"][0])
                    result = self.pcu_selector_authority.write_selector(
                        value, request_id=action["request_id"])
            except Exception as exc:
                error = exc
        response_at = _utc(self.wall_clock)
        latency_ms = round(max(0.0, self.clock() - started) * 1000.0, 3)
        if action["operation"] == "fc03_read" and error is not None:
            result = BlockResult(
                f"pcu_dual_{action['name']}", int(action["address"]),
                int(action["quantity"]), request_at, response_at,
                latency_ms, None, "communication_error",
                f"{type(error).__name__}: {error}",
                error_category=("coordination_error"
                                if isinstance(error, ChannelLockError)
                                else "communication_error"))
        try:
            scheduler.apply_result(
                action, result=result, error=error,
                request_started_at=request_at,
                response_received_at=response_at, latency_ms=latency_ms)
        except Exception as exc:
            # Journal/state failure must fail closed without stopping essential
            # acquisition or the owner cycle.
            scheduler.mark_blocked(
                f"scheduler_apply_failed:{type(exc).__name__}: {exc}")
            self._emit("pcu_dual_scheduler_blocked", "error", {
                "reason": scheduler.blocked_reason,
                "action": action.get("name"),
            })
        try:
            capture = scheduler.last_verified_capture
            if capture is not None:
                self._pcu_dual_last_verified_result = capture
            persistence_error = scheduler.capture_persistence_error
            if persistence_error and \
                    persistence_error != self._pcu_dual_persistence_error_emitted:
                self._pcu_dual_persistence_error_emitted = persistence_error
                self._emit("pcu_dual_capture_persistence_failed", "warning", {
                    "error": persistence_error,
                    "file_name": self.pcu_dual_capture_store.path.name,
                    "action": "kept previous valid persisted capture; "
                              "restoration state remains authoritative",
                })
            elif persistence_error is None and capture is not None:
                self._pcu_dual_persistence_error_emitted = None
        except Exception:
            pass
        self._observe_pcu_dual_trial_persistence()
        self._track_pcu_dual_startup()

    def _observe_pcu_dual_trial_persistence(self) -> None:
        scheduler = self._pcu_dual
        if scheduler is None:
            return
        try:
            error = scheduler.trial_persist_error
        except Exception:
            return
        if error is None:
            self._pcu_dual_trial_persistence_error_emitted = None
            return
        if error == self._pcu_dual_trial_persistence_error_emitted:
            return
        self._pcu_dual_trial_persistence_error_emitted = error
        self._emit("pcu_dual_trial_persistence_failed", "error", {
            "error": error,
            "file_name": Path(
                self.config.pcu_dual.trial_state_file).name,
            "action": (
                "stopped new selector transactions; active selector-2 "
                "restoration/recovery/verification remains enabled and "
                "authoritative"),
        })

    def _invoke_ems_readiness_provider(
            self, owner_id: str, generation: int | None) -> dict[str, Any]:
        provider = self.ems_readiness_client
        if provider is None:
            return {
                "ready": False,
                "blockers": ["ems_execution_readiness_not_evaluated"],
                "details": {
                    "ready": False,
                    "blockers": ["ems_execution_readiness_not_evaluated"],
                    "write_capability": False,
                },
            }
        method = None
        for name in ("check", "evaluate", "readiness",
                     "fetch_execution_readiness", "get_readiness"):
            candidate = getattr(provider, name, None)
            if callable(candidate):
                method = candidate
                break
        if method is None and callable(provider):
            method = provider
        if method is None:
            blocker = "ems_execution_readiness_unavailable:invalid_provider"
            return {
                "ready": False,
                "blockers": [blocker],
                "details": {"ready": False, "blockers": [blocker]},
            }
        try:
            try:
                result = method(
                    expected_owner_id=owner_id,
                    expected_generation=generation)
            except TypeError as kwargs_error:
                try:
                    result = method(owner_id, generation)
                except TypeError:
                    raise kwargs_error
        except Exception as exc:
            blocker = (
                "ems_execution_readiness_unavailable:"
                f"{type(exc).__name__}")
            return {
                "ready": False,
                "blockers": [blocker],
                "details": {
                    "ready": False,
                    "blockers": [blocker],
                    "error": f"{type(exc).__name__}: {exc}",
                },
            }
        if not isinstance(result, Mapping):
            blocker = (
                "ems_execution_readiness_not_confirmed:invalid_result")
            return {
                "ready": False,
                "blockers": [blocker],
                "details": {"ready": False, "blockers": [blocker]},
            }
        raw_blockers = result.get("blockers")
        blockers: list[str] = []
        if isinstance(raw_blockers, (list, tuple)):
            for item in raw_blockers:
                text = str(item)
                if not text.startswith("ems_execution_readiness_"):
                    text = (
                        "ems_execution_readiness_not_confirmed:" + text)
                if text not in blockers:
                    blockers.append(text)
        elif result.get("ready") is not True:
            blockers.append(
                "ems_execution_readiness_not_confirmed:not_ready")
        raw_details = result.get("details")
        details = dict(raw_details) if isinstance(raw_details, Mapping) \
            else {}
        ready = bool(result.get("ready") is True and not blockers)
        if not ready and not blockers:
            blockers.append(
                "ems_execution_readiness_not_confirmed:not_ready")
        details["ready"] = ready
        details["blockers"] = list(blockers)
        details["expected_owner_id"] = owner_id
        details["expected_generation"] = generation
        details["write_capability"] = False
        return {"ready": ready, "blockers": blockers, "details": details}

    def _evaluate_ems_execution_readiness(
            self, owner_id: str, generation: int | None) -> dict[str, Any]:
        if self._ems_readiness_mode != "background":
            return self._invoke_ems_readiness_provider(owner_id, generation)
        with self._ems_readiness_cache_lock:
            result = self._ems_readiness_cache
            checked = self._ems_readiness_cache_checked_mono
            cached_owner = self._ems_readiness_cache_owner
        max_age = float(self.config.pcu_dual.readiness_cache_max_age_s)
        age_s = (None if checked is None else
                 round(max(0.0, self.clock() - checked), 3))
        stale_reason = None
        if result is None or age_s is None:
            stale_reason = "cache_unavailable"
        elif cached_owner != (owner_id, generation):
            stale_reason = "owner_generation_mismatch"
        elif age_s > max_age:
            stale_reason = "cache_stale"
        if stale_reason is not None:
            blocker = (
                "ems_execution_readiness_unavailable:"
                f"{stale_reason}")
            return {
                "ready": False,
                "blockers": [blocker],
                "details": {
                    "ready": False,
                    "blockers": [blocker],
                    "cache_age_s": age_s,
                    "cache_max_age_s": max_age,
                    "expected_owner_id": owner_id,
                    "expected_generation": generation,
                    "read_only": True,
                    "write_capability": False,
                },
            }
        details = dict(result.get("details") or {})
        details["cache_age_s"] = age_s
        details["cache_max_age_s"] = max_age
        details["cache_source"] = "background_readiness_refresh"
        return {
            "ready": bool(result.get("ready")),
            "blockers": list(result.get("blockers") or []),
            "details": details,
        }

    def _pcu_dual_safety_evaluation(
            self, now_mono: float) -> tuple[dict[str, Any], list[str]]:
        blockers: list[str] = []
        details: dict[str, Any] = {
            "blocks": {},
            "inverter_faults": {},
        }

        def decode_fresh(name: str, ems_name: str | None = None):
            spec = SPEC_BY_NAME.get(name)
            block = self._public_block(spec, now_mono) if spec else {}
            info = {
                "outcome": block.get("outcome"),
                "fresh": block.get("fresh"),
                "age_s": block.get("age_s"),
                "max_age_s": block.get("max_age_s"),
            }
            if not (block.get("outcome") == "success" and
                    block.get("fresh") is True):
                return None, "not_fresh", info, None
            raw = block.get("raw_words")
            ems_spec = EMS_BLOCK_SPECS.get(ems_name or name)
            if ems_spec is None:
                return None, "unconfigured", info, None
            try:
                decoded = decode_block(ems_spec, raw)
            except Exception as exc:
                return (None,
                        f"decode_failed:{type(exc).__name__}: {exc}",
                        info, None)
            return decoded, None, info, raw

        for name in ("fault_words_1_18", "fault_words_19_30"):
            decoded, error, info, _raw = decode_fresh(name)
            entry = dict(info)
            if error is not None:
                blockers.append(
                    f"pcu_safety_decode_failed:{name}:{error}")
            else:
                active = decoded.get("active_faults") or []
                unknown = decoded.get("unknown_active") or []
                entry["active_count"] = int(
                    decoded.get("active_count") or len(active))
                entry["unknown_active_count"] = int(
                    decoded.get("unknown_active_count") or len(unknown))
                entry["active_faults"] = [
                    {
                        "fault_number": item.get("fault_number"),
                        "name": item.get("name"),
                    }
                    for item in active[:32]
                    if isinstance(item, Mapping)
                ]
                if active:
                    blockers.append(f"inverter_fault_active:{name}")
                if unknown:
                    blockers.append(
                        f"inverter_fault_bits_unknown:{name}")
            details["inverter_faults"][name] = entry

        battery, battery_error, battery_info, _ = decode_fresh(
            "battery", "battery_status")
        bms, bms_error, bms_info, bms_raw = decode_fresh("bms_realtime")
        alarms, alarms_error, alarms_info, alarms_raw = decode_fresh(
            "bms_alarms")
        version, version_error, version_info, _ = decode_fresh(
            "bms_version")
        limits, limits_error, limits_info, _ = decode_fresh(
            "battery_current_limits")
        for name, error, info in (
                ("battery", battery_error, battery_info),
                ("bms_realtime", bms_error, bms_info),
                ("bms_alarms", alarms_error, alarms_info),
                ("bms_version", version_error, version_info),
                ("battery_current_limits", limits_error, limits_info)):
            details["blocks"][name] = info
            if error is not None:
                blocker = f"pcu_safety_decode_failed:{name}:{error}"
                if blocker not in blockers:
                    blockers.append(blocker)

        bms_parts = (battery, bms, alarms, version, limits)
        if all(part is not None for part in bms_parts):
            eligibility = evaluate_charging_eligibility(
                protection_0_raw=bms.get("protection_0_raw"),
                protection_1_raw=bms.get("protection_1_raw"),
                alarm_raw=alarms.get("alarms_raw"),
                alarm_words=alarms_raw,
                bms_version_raw=version.get("raw_version_code"),
                battery_temperature_c=battery.get("temperature_c"),
                cell_temperature_c=bms.get(
                    "cell_average_temperature_c"),
                battery_voltage_v=battery.get("voltage_v"),
                dynamic_charge_current_limit_a=limits.get(
                    "charge_current_limit_a"),
                configured_charge_current_limit_a=None,
                proposed_charge_power_w=max(
                    0.0,
                    float(PCU_DUAL_EXPECTED_PROFILE["schedule_raw"][3]),
                    float(PCU_DUAL_EXPECTED_PROFILE["schedule_raw"][5])),
            )
            eligibility_blockers = list(
                eligibility.get("blockers") or [])
            if not eligibility.get("firmware_identified") and \
                    "bms_firmware_identification_missing" not in \
                    eligibility_blockers:
                # Missing BMS firmware fails closed for PCU switching in
                # addition to the shared eligibility policy (where it is
                # specifically required when the bit-28 indication is set).
                eligibility_blockers.append(
                    "bms_firmware_identification_missing")
            if eligibility.get("eligible") is not True or \
                    eligibility_blockers:
                for item in eligibility_blockers or ["not_eligible"]:
                    blocker = f"bms_charging_eligibility_blocked:{item}"
                    if blocker not in blockers:
                        blockers.append(blocker)
            details["bms_charging_eligibility"] = {
                "contract": eligibility.get("contract"),
                "eligible": eligibility.get("eligible"),
                "verified_bms_charging_permission": eligibility.get(
                    "verified_bms_charging_permission"),
                "status": eligibility.get("status"),
                "blockers": eligibility_blockers,
                "warnings": list(eligibility.get("warnings") or []),
                "firmware_identified": eligibility.get(
                    "firmware_identified"),
                "firmware": eligibility.get("firmware"),
                "alarm_unknown_bits": eligibility.get(
                    "alarm_unknown_bits"),
                "low_temperature_indication": eligibility.get(
                    "low_temperature_indication", {}).get("flag_set")
                if isinstance(eligibility.get(
                    "low_temperature_indication"), Mapping) else None,
                "low_temperature_indication_only": eligibility.get(
                    "low_temperature_indication_only"),
                "low_temperature_charging_indication_active": eligibility.get(
                    "low_temperature_charging_indication_active"),
                "minimum_cell_temperature_c": eligibility.get(
                    "minimum_cell_temperature_c"),
                "cell_temperature_c": eligibility.get(
                    "cell_temperature_c"),
                "battery_temperature_c": eligibility.get(
                    "battery_temperature_c"),
                "battery_voltage_v": eligibility.get(
                    "battery_voltage_v"),
                "dynamic_charge_current_limit_a": eligibility.get(
                    "dynamic_charge_current_limit_a"),
                "proposed_charge_power_w": eligibility.get(
                    "proposed_charge_power_w"),
                "approximate_charge_current_a": eligibility.get(
                    "approximate_charge_current_a"),
                "permission_basis": eligibility.get("permission_basis"),
            }
        else:
            blocker = "pcu_safety_bms_evidence_incomplete"
            if blocker not in blockers:
                blockers.append(blocker)
        return details, blockers

    def _pcu_dual_prerequisites(self, now_mono: float, *,
                                refresh_ownership: bool = False
                                ) -> dict[str, Any]:
        """Evaluate startup/runtime prerequisites from fresh local evidence.

        Fail closed: no automatic PCU action starts or continues when any
        prerequisite is missing, stale, inconsistent or changed.
        """
        blockers: list[str] = []
        details: dict[str, Any] = {}
        for spec in ESSENTIAL_SPECS:
            block = self._public_block(spec, now_mono)
            if not (block.get("outcome") == "success" and
                    block.get("fresh") is True):
                blockers.append(f"essential_not_fresh:{spec.name}")
        protection_status: dict[str, Any] = {}
        for name in PCU_DUAL_STARTUP_PROTECTION_BLOCKS:
            spec = SPEC_BY_NAME.get(name)
            if spec is None:
                blockers.append(f"protection_block_unconfigured:{name}")
                continue
            block = self._public_block(spec, now_mono)
            fresh_ok = bool(block.get("outcome") == "success" and
                            block.get("fresh") is True)
            protection_status[name] = {
                "fresh": fresh_ok,
                "outcome": block.get("outcome"),
                "age_s": block.get("age_s"),
                "max_age_s": block.get("max_age_s"),
            }
            if not fresh_ok:
                blockers.append(f"protection_not_fresh:{name}")
        details["protection"] = protection_status

        if refresh_ownership:
            ownership_status, _ = self._refresh_ownership_cache()
        else:
            ownership_status = self._ownership_status_snapshot()
        lease = ownership_status.get("lease")
        lease = lease if isinstance(lease, Mapping) else None
        owner_id = str((lease or {}).get("owner_id") or "")
        lease_generation: int | None = None
        if owner_id.startswith("ems-autonomous:"):
            suffix = owner_id.rsplit(":", 1)[-1]
            if suffix.isdigit():
                lease_generation = int(suffix)
        ownership_ok = bool(
            ownership_status.get("active") is True and
            lease is not None and
            lease.get("mode") == "autonomous_control" and
            owner_id.startswith("ems-autonomous:") and
            lease_generation is not None)
        details["ownership"] = {
            "active": ownership_status.get("active"),
            "mode": (lease or {}).get("mode"),
            "owner_id": owner_id or None,
            "generation": lease_generation,
            "lease_id": (lease or {}).get("lease_id"),
            "expires_at": (lease or {}).get("expires_at"),
            "verified_active_autonomous_ems": ownership_ok,
        }
        if not ownership_ok:
            blockers.append("autonomous_ems_ownership_not_active")
            if owner_id.startswith("ems-autonomous:") and \
                    lease_generation is None:
                blockers.append(
                    "autonomous_ems_ownership_generation_invalid")

        safety_details, safety_blockers = \
            self._pcu_dual_safety_evaluation(now_mono)
        details["safety"] = safety_details
        blockers.extend(safety_blockers)

        if ownership_ok:
            readiness = self._evaluate_ems_execution_readiness(
                owner_id, lease_generation)
        else:
            readiness_blocker = (
                "ems_execution_readiness_not_confirmed:"
                "autonomous_ownership_not_active")
            readiness = {
                "ready": False,
                "blockers": [readiness_blocker],
                "details": {
                    "ready": False,
                    "blockers": [readiness_blocker],
                    "evaluated": False,
                    "write_capability": False,
                },
            }
        readiness_details = dict(readiness.get("details") or {})
        readiness_details["ready"] = bool(readiness.get("ready"))
        readiness_details["blockers"] = list(
            readiness.get("blockers") or [])
        details["ems_execution_readiness"] = readiness_details
        for blocker in readiness.get("blockers") or []:
            text = str(blocker)
            if text not in blockers:
                blockers.append(text)

        profile_raw: dict[str, Any] = {}
        for block_name, key in (
                ("energy_storage_mode", "mode_raw"),
                ("passive_schedule", "schedule_raw"),
                ("passive_timeout_action", "timeout_action_raw")):
            spec = SPEC_BY_NAME.get(block_name)
            block = self._public_block(spec, now_mono) if spec else {}
            raw = block.get("raw_words")
            profile_raw[block_name] = (
                list(raw) if isinstance(raw, list) else None)
        profile_ok = bool(
            profile_raw.get("energy_storage_mode") ==
            PCU_DUAL_EXPECTED_PROFILE["mode_raw"] and
            profile_raw.get("passive_schedule") ==
            PCU_DUAL_EXPECTED_PROFILE["schedule_raw"] and
            profile_raw.get("passive_timeout_action") ==
            PCU_DUAL_EXPECTED_PROFILE["timeout_action_raw"])
        details["profile"] = {
            "actual": profile_raw,
            "expected": dict(PCU_DUAL_EXPECTED_PROFILE),
            "passive_3_0_100_400_unchanged": profile_ok,
        }
        if not profile_ok:
            blockers.append("passive_profile_mismatch_3_0_100_400")
        return {"ready": not blockers, "blockers": blockers,
                "details": details}

    def _track_pcu_dual_startup(self) -> None:
        scheduler = self._pcu_dual
        if scheduler is None:
            return
        try:
            status = scheduler.startup_summary()
        except Exception:
            return
        key = (
            status.get("ready"), status.get("reason"),
            tuple(status.get("blockers") or []),
            status.get("probe_error"),
            status.get("runtime_prerequisite_loss"),
        )
        if key == self._pcu_dual_startup_last:
            return
        self._pcu_dual_startup_last = key
        details = {
            "ready": status.get("ready"),
            "reason": status.get("reason"),
            "blockers": status.get("blockers"),
            "probe_phase": status.get("probe_phase"),
            "probe_error": status.get("probe_error"),
            "pcu1_serial": status.get("pcu1_serial"),
            "runtime_prerequisite_loss": status.get(
                "runtime_prerequisite_loss"),
            "trial_clock_started_at": status.get("trial_clock_started_at"),
        }
        if status.get("ready"):
            self._emit("pcu_dual_startup_ready", "info", details)
        elif status.get("runtime_prerequisite_loss") or \
                status.get("probe_error"):
            self._emit("pcu_dual_startup_blocked", "error", details)
        else:
            self._emit("pcu_dual_startup_waiting", "info", details)

    def _drain_pcu_dual_energy_events(self) -> None:
        if self._pcu_dual is None or self.runtime is None:
            return
        try:
            events = self._pcu_dual.drain_energy_events()
        except Exception as exc:
            self._last_recording_error = f"{type(exc).__name__}: {exc}"
            return
        for event in events:
            try:
                module = int(event["module"])
                captured = _parse_ts(event.get("captured_at")) or \
                    _utc(self.wall_clock)
                self.runtime.energy.record_pcu_module_sample(
                    module, event.get("power_w"),
                    captured_at=captured, valid=bool(event.get("valid")),
                    max_gap_s=float(event.get("max_gap_s") or
                                    self.config.pcu_dual.energy_max_gap_s))
            except Exception as exc:
                self._last_recording_error = f"{type(exc).__name__}: {exc}"

    def _record_snapshot(self, snapshot: Mapping[str, Any]) -> None:
        if self.runtime is not None:
            try:
                # RAM updates are pure memory/arithmetic; disk work is queued.
                self.runtime.ingest(snapshot)
                self._last_recording_error = None
            except Exception as exc:  # local acquisition/EMS must continue regardless
                self._last_recording_error = f"{type(exc).__name__}: {exc}"
            return
        if self.recorder is None:
            return
        try:
            self.recorder.record_snapshot(snapshot)
            self._last_recording_error = None
        except Exception as exc:  # local acquisition/EMS must continue regardless
            self._last_recording_error = f"{type(exc).__name__}: {exc}"

    def _record_on_demand_result(self, payload: Mapping[str, Any]) -> None:
        if payload.get("request_status") != "success":
            return
        if self.runtime is not None:
            try:
                self.runtime.record_on_demand_result(payload)
                self._last_recording_error = None
            except Exception as exc:
                self._last_recording_error = f"{type(exc).__name__}: {exc}"
            return
        if self.recorder is None:
            return
        try:
            self.recorder.record_on_demand_result(payload)
            self._last_recording_error = None
        except Exception as exc:
            self._last_recording_error = f"{type(exc).__name__}: {exc}"

    def run_cycle(self) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise RuntimeError("local acquisition owner is closed")
            snapshot = self._run_scheduled_cycle()
            self._record_snapshot(snapshot)
            self._condition.notify_all()
            return snapshot

    # -- offline one-shot PCU investigation (no live write path) ----------------
    def queue_pcu_investigation(self,
                                transaction: PcuInvestigationTransaction,
                                ) -> dict[str, Any]:
        """Queue an offline-only PCU investigation on the existing owner.

        The transaction uses this owner's exclusive transport and is stepped
        only in cycle slack after essential/protection reads.  No production
        transport write method exists on RemoteRtuTransport, and live
        transactions are rejected by the transaction constructor.
        """
        if not isinstance(transaction, PcuInvestigationTransaction):
            raise PcuInvestigationError(
                "queue_pcu_investigation requires a PcuInvestigationTransaction")
        live = getattr(transaction, "offline", True) is False
        if live and not (
                getattr(transaction, "live_selector_write_authorized", False) is True
                and getattr(transaction, "live_authorization", None) is not None):
            raise PcuInvestigationError(
                "live selector writes are not authorized")
        if transaction.transport is not None and \
                transaction.transport is not self.transport:
            raise PcuInvestigationError(
                "PCU investigation must use the existing acquisition owner "
                "transport; a competing client is forbidden")
        with self._lock:
            if self._closed:
                raise PcuInvestigationError("local acquisition owner is closed")
            if self._pcu_investigation is not None:
                raise PcuInvestigationError(
                    "another PCU investigation transaction is already active")
            if not self.ownership.allows_local_acquisition(self.config.owner_id):
                raise PcuInvestigationError(
                    "local acquisition yielded ownership; PCU investigation "
                    "cannot start")
            self._pcu_investigation = transaction
            self._emit("pcu_investigation_queued", "info", {
                "transaction_id": transaction.transaction_id,
                "offline": not live,
                "live_selector_write_authorized": live,
            })
            try:
                self._publish_snapshot_locked()
            except Exception:
                pass
            return {
                "accepted": True,
                "transaction_id": transaction.transaction_id,
                "offline": not live,
                "live_selector_write_authorized": live,
                "transport_owner": self.config.owner_id,
            }

    def read_block_for_commissioning(self, address: int, quantity: int, *,
                                     name: str = "pcu_recovery_read") -> BlockResult:
        """Serialized read-only helper for PCU commissioning recovery checks.

        Uses the existing owner transport and communication lock; no write,
        second poller or competing client is created.
        """
        with self._condition:
            if not self.ownership.allows_local_acquisition(
                    self.config.owner_id):
                at = _utc(self.wall_clock)
                return BlockResult(
                    name, int(address), int(quantity), at, at, 0.0, None,
                    "communication_error",
                    "local acquisition yielded to another ownership lease",
                    error_category="ownership_paused")
            previous_busy = self._gateway_busy
            self._gateway_busy = True
        try:
            result = _read_block(
                self._device, self.transport, name, int(address), int(quantity),
                wall_clock=self.wall_clock)
        except Exception as exc:
            at = _utc(self.wall_clock)
            result = BlockResult(
                name, int(address), int(quantity), at, at, None, None,
                "communication_error", f"{type(exc).__name__}: {exc}",
                error_category=("coordination_error"
                                if isinstance(exc, ChannelLockError)
                                else "communication_error"))
        finally:
            with self._condition:
                self._gateway_busy = previous_busy
                self._condition.notify_all()
        return result

    def _execute_pcu_investigation_action(self, action: dict[str, Any],
                                          sequence: int) -> None:
        tx = self._pcu_investigation
        if tx is None:
            return
        if not self._cycle_allows_local_acquisition():
            tx.interrupt("ownership_paused", can_restore=False)
            self._finish_pcu_investigation_if_done()
            return
        try:
            tx.before_step(action)
        except Exception as exc:
            tx.interrupt(
                f"pre_dispatch_blocked: {type(exc).__name__}: {exc}")
            self._finish_pcu_investigation_if_done()
            return
        request_at = _utc(self.wall_clock)
        started_mono = self.clock()
        result: Any = None
        error: BaseException | None = None
        with self._condition:
            previous_busy = self._gateway_busy
            self._gateway_busy = True
        try:
            if action["operation"] == "fc03_read":
                result = _read_block(
                    self._device, self.transport, action["name"],
                    action["address"], action["quantity"],
                    wall_clock=self.wall_clock)
            else:
                selector_writer = getattr(tx, "write_selector", None)
                if callable(selector_writer):
                    result = selector_writer(action["words"][0])
                else:
                    writer = getattr(self.transport, "write_multiple_registers", None)
                    if not callable(writer):
                        raise PcuInvestigationError(
                            "existing acquisition transport has no offline synthetic "
                            "write_multiple_registers")
                    result = writer(action["address"], list(action["words"]))
        except Exception as exc:
            error = exc
        finally:
            with self._condition:
                self._gateway_busy = previous_busy
                self._condition.notify_all()
        response_at = _utc(self.wall_clock)
        latency_ms = round(
            max(0.0, self.clock() - started_mono) * 1000.0, 3)
        try:
            tx.apply_result(
                action,
                result=result if action["operation"] == "fc03_read" else None,
                write_result=(result if action["operation"] == "fc16_write"
                              else None),
                error=error, request_started_at=request_at,
                response_received_at=response_at, latency_ms=latency_ms)
        except Exception as exc:  # fail closed; restoration still evaluated next
            tx.interrupt(f"{type(exc).__name__}: {exc}")
        self._finish_pcu_investigation_if_done()

    def _finish_pcu_investigation_if_done(self) -> None:
        tx = self._pcu_investigation
        if tx is None or not tx.done:
            return
        result = tx.result
        self._pcu_investigation_result = result
        if isinstance(result, Mapping) and result.get("ok") is True and \
                result.get("outcome") == "success" and \
                result.get("restoration_verified") is True:
            try:
                compact = self.pcu_last_verified_store.save_result(result)
                self._pcu_investigation_last_verified_result = compact
                self._emit("pcu_investigation_last_verified_persisted", "info", {
                    "contract": compact.get("contract"),
                    "transaction_id": compact.get("transaction_id"),
                    "completed_at": compact.get("completed_at"),
                    "modules": sorted((compact.get("modules") or {}).keys()),
                    "file_name": self.config.pcu_last_verified_path.name,
                })
            except (PcuPersistenceError, OSError) as exc:
                try:
                    self._pcu_investigation_last_verified_result = \
                        normalize_verified_pcu_investigation(result)
                except PcuPersistenceError:
                    pass
                self._emit("pcu_investigation_persistence_failed", "warning", {
                    "error": f"{type(exc).__name__}: {exc}",
                    "file_name": self.config.pcu_last_verified_path.name,
                    "action": "kept valid in-memory capture only; no fabrication",
                })
        self._pcu_investigation = None
        if result is not None:
            if result.get("ok"):
                self._emit("pcu_investigation_completed", "info", {
                    "transaction_id": result.get("transaction_id"),
                    "outcome": result.get("outcome"),
                    "restoration_required": result.get("restoration_required"),
                    "restoration_verified": result.get("restoration_verified"),
                    "selector_write_count": result.get("selector_write_count"),
                })
            else:
                self._emit("pcu_investigation_failed", "warning", {
                    "transaction_id": result.get("transaction_id"),
                    "outcome": result.get("outcome"),
                    "errors": result.get("errors"),
                    "restoration_required": result.get("restoration_required"),
                    "restoration_verified": result.get("restoration_verified"),
                    "selector_write_count": result.get("selector_write_count"),
                })
            if result.get("outcome") == "restoration_failure" or \
                    result.get("restoration_required"):
                self._emit("pcu_restoration_required", "error", {
                    "transaction_id": result.get("transaction_id"),
                    "outcome": result.get("outcome"),
                    "restoration_required": result.get("restoration_required"),
                    "restoration_verified": result.get("restoration_verified"),
                    "selector_write_count": result.get("selector_write_count"),
                    "action": "No automatic retry or repeated selector write; "
                              "operator review required",
                })

    def _interrupt_pcu_investigation(self,
                                     transaction: PcuInvestigationTransaction,
                                     reason: str) -> None:
        """Interrupt/complete only while no acquisition cycle is in flight.

        ``run_cycle`` holds the owner lock across pre-dispatch, the serial
        action and ``apply_result``.  Taking the same lock before interrupting
        prevents a timeout/max-cycle fallback from racing an in-flight selector
        write and dropping its restoration accounting.
        """
        with self._lock:
            if self._pcu_investigation is not transaction:
                return
            transaction.interrupt(reason, can_restore=False)
            self._finish_pcu_investigation_if_done()
            try:
                self._publish_snapshot_locked()
            except Exception:
                pass

    def _run_commissioning_cycles(
            self, transaction: PcuInvestigationTransaction, *,
            max_cycles: int,
            on_cycle: Callable[[dict[str, Any]], None] | None,
            cycle_pause_s: float) -> None:
        cycles = 0
        while self._pcu_investigation is transaction and cycles < max_cycles:
            snapshot = self.run_cycle()
            if on_cycle is not None:
                try:
                    on_cycle(snapshot)
                except Exception:
                    pass
            cycles += 1
            if self._pcu_investigation is transaction and cycle_pause_s > 0:
                time.sleep(cycle_pause_s)
        if self._pcu_investigation is transaction:
            self._interrupt_pcu_investigation(
                transaction, "max_cycles_exhausted")

    def drive_pcu_investigation(
            self, transaction: PcuInvestigationTransaction, *,
            max_cycles: int = 64,
            on_cycle: Callable[[dict[str, Any]], None] | None = None,
            cycle_pause_s: float = 0.0) -> None:
        """Advance a queued transaction under the single owner cycle driver.

        If ``run_forever`` is active it remains the sole cycle driver and this
        method only waits for the scheduled owner cycles to advance the
        investigation (never calling ``run_cycle`` concurrently).  Otherwise
        this method explicitly claims the commissioning driver slot and runs
        the cycles itself; a concurrently starting ``run_forever`` waits for
        the driver slot.  No automatic selector retry or safety gate is
        changed by this coordination.
        """
        self.queue_pcu_investigation(transaction)
        claimed_driver = False
        with self._condition:
            if not self._run_forever_active:
                while self._cycle_driver is not None and \
                        not self._run_forever_active:
                    self._condition.wait(timeout=0.1)
                if not self._run_forever_active:
                    self._cycle_driver = "pcu_commissioning"
                    claimed_driver = True
        if claimed_driver:
            try:
                self._run_commissioning_cycles(
                    transaction, max_cycles=max_cycles, on_cycle=on_cycle,
                    cycle_pause_s=cycle_pause_s)
            finally:
                with self._condition:
                    if self._cycle_driver == "pcu_commissioning":
                        self._cycle_driver = None
                    self._condition.notify_all()
            return
        # run_forever is the sole cycle driver: observe scheduled cycles only.
        start_sequence = self.sequence
        last_observed_sequence = start_sequence
        while True:
            with self._condition:
                if self._pcu_investigation is not transaction or self._closed:
                    break
                if not self._run_forever_active:
                    break
                self._condition.wait(timeout=0.05)
            current_sequence = self.sequence
            if current_sequence != last_observed_sequence:
                last_observed_sequence = current_sequence
                if on_cycle is not None:
                    try:
                        on_cycle(self.snapshot())
                    except Exception:
                        pass
            if self.sequence - start_sequence >= max_cycles:
                break
        remaining_driver = False
        with self._condition:
            if self._pcu_investigation is transaction and not self._closed \
                    and not self._run_forever_active:
                while self._cycle_driver is not None and \
                        not self._run_forever_active:
                    self._condition.wait(timeout=0.1)
                if self._cycle_driver is None and not self._run_forever_active:
                    self._cycle_driver = "pcu_commissioning"
                    remaining_driver = True
        if remaining_driver:
            try:
                remaining = max(0, max_cycles - (self.sequence - start_sequence))
                if remaining <= 0:
                    self._interrupt_pcu_investigation(
                        transaction, "max_cycles_exhausted")
                else:
                    self._run_commissioning_cycles(
                        transaction, max_cycles=remaining, on_cycle=on_cycle,
                        cycle_pause_s=cycle_pause_s)
            finally:
                with self._condition:
                    if self._cycle_driver == "pcu_commissioning":
                        self._cycle_driver = None
                    self._condition.notify_all()
            return
        if self._pcu_investigation is transaction:
            self._interrupt_pcu_investigation(
                transaction, "max_cycles_exhausted")

    def run_pcu_investigation(
            self, transaction: PcuInvestigationTransaction, *,
            max_cycles: int = 64) -> dict[str, Any]:
        """Convenience runner for a queued offline/live PCU transaction."""
        self.drive_pcu_investigation(
            transaction, max_cycles=max_cycles, cycle_pause_s=0.0)
        return self._pcu_investigation_result or {
            "contract": "ari_sofar_pcu_investigation_v1",
            "outcome": "interrupted",
            "ok": False,
            "errors": [{"category": "interrupted",
                        "detail": "investigation did not complete"}],
        }

    def run_pcu_investigation_offline(
            self, transaction: PcuInvestigationTransaction, *,
            max_cycles: int = 64) -> dict[str, Any]:
        """Compatibility alias for the offline synthetic transaction runner."""
        return self.run_pcu_investigation(transaction, max_cycles=max_cycles)

    # -- manual/autonomous control ownership handover ---------------------------
    def acquire_control_ownership(self, mode: str, owner_id: str, *,
                                  ttl_s: float = 120.0,
                                  reason: str | None = None,
                                  wait_timeout_s: float = 3.0) -> dict[str, Any]:
        from .ownership import (AUTONOMOUS_CONTROL, DIAGNOSTICS_RESERVED,
                                LOCAL_ACQUISITION, MANUAL_CONTROL,
                                OwnershipError, VALID_MODES)
        if mode not in VALID_MODES or mode == LOCAL_ACQUISITION:
            raise OwnershipError(
                "Control handover requires manual_control, autonomous_control "
                "or diagnostics_reserved mode")
        previous = self.ownership.current()
        lease = self.ownership.acquire(mode, owner_id, ttl_s=ttl_s,
                                       reason=reason)
        # Immediately reflect the new lease in the cycle/reader ownership
        # cache so an in-flight cycle yields at its next block boundary and
        # snapshots report the handover without waiting for another cycle.
        # Re-read status/signature atomically in case another process raced
        # the write; never cache a stale lease decision.
        status, signature = self.ownership.current_with_signature(
            expected_owner_id=self.config.owner_id)
        self._set_ownership_cache(
            status, self._ownership_allowed_from_status(status),
            file_signature=signature)
        if mode != AUTONOMOUS_CONTROL:
            deadline = time.monotonic() + max(0.1, float(wait_timeout_s))
            with self._condition:
                while self._gateway_busy and time.monotonic() < deadline:
                    self._condition.wait(timeout=0.05)
                if self._gateway_busy:
                    try:
                        if previous and previous.get("owner_id") == owner_id and \
                                previous.get("mode") in (
                                    MANUAL_CONTROL, AUTONOMOUS_CONTROL,
                                    DIAGNOSTICS_RESERVED) and \
                                previous.get("mode") != mode:
                            self.ownership.acquire(
                                previous["mode"], owner_id,
                                ttl_s=float(previous.get("ttl_s", ttl_s)),
                                reason="restore ownership after failed pause")
                            restored_status, restored_signature = \
                                self.ownership.current_with_signature(
                                    expected_owner_id=self.config.owner_id)
                            self._set_ownership_cache(
                                restored_status,
                                self._ownership_allowed_from_status(
                                    restored_status),
                                file_signature=restored_signature)
                        else:
                            self.ownership.release(owner_id, mode)
                            self._refresh_ownership_cache()
                    except Exception:
                        pass
                    raise OwnershipError(
                        "Local acquisition did not yield gateway ownership within "
                        "the bounded wait")
                self._paused_for_ownership = True
                self._fail_pending(
                    "ownership_paused",
                    "Local acquisition yielded to another ownership lease")
                self._condition.notify_all()
        else:
            resumed_from_pause = False
            with self._condition:
                if self._paused_for_ownership:
                    self._paused_for_ownership = False
                    self._resume_requested = True
                    resumed_from_pause = True
                    self._condition.notify_all()
            if resumed_from_pause:
                self._emit("ownership_resumed", "info", {
                    "owner_id": owner_id,
                    "mode": AUTONOMOUS_CONTROL,
                    "reason": reason,
                    "resumed_from_command_transaction": True,
                })
        # Autonomous control owns command-writing authority only; normal
        # read-only local acquisition/Viewer measurements continue serialized
        # through the gateway and are not paused by this lease.  Routine
        # same-lease renewals are not logged repeatedly; state transitions and
        # initial acquisitions remain explicit events.
        renewal = bool(
            previous and previous.get("owner_id") == owner_id and
            previous.get("mode") == mode and
            isinstance(reason, str) and "renewal" in reason.lower())
        if not renewal:
            self._emit("ownership_acquired_for_control", "info", {
                "mode": mode, "owner_id": owner_id, "ttl_s": float(ttl_s),
                "reason": reason, "write_authority": False,
                "local_acquisition_continues": mode == AUTONOMOUS_CONTROL,
            })
        status, status_signature = self.ownership.current_with_signature(
            expected_owner_id=self.config.owner_id)
        self._set_ownership_cache(
            status, allowed=self._ownership_allowed_from_status(status),
            file_signature=status_signature)
        status["handover"] = {
            "mode": mode, "owner_id": owner_id,
            "local_acquisition_yielded": mode != AUTONOMOUS_CONTROL,
            "local_acquisition_continues": mode == AUTONOMOUS_CONTROL,
            "lease": status.get("lease"),
        }
        return status

    def release_control_ownership(self, owner_id: str,
                                  mode: str | None = None) -> dict[str, Any]:
        released = self.ownership.release(owner_id, mode)
        with self._condition:
            self._paused_for_ownership = False
            self._resume_requested = True
            self._condition.notify_all()
        self._emit("ownership_released_for_control", "info", {
            "owner_id": owner_id, "mode": mode, "released": bool(released),
        })
        status, status_signature = self.ownership.current_with_signature(
            expected_owner_id=self.config.owner_id)
        self._set_ownership_cache(
            status, allowed=self._ownership_allowed_from_status(status),
            file_signature=status_signature)
        status["released"] = bool(released)
        return status

    # -- on-demand read-only diagnostic reads ----------------------------------
    def request_read(self, address: int, quantity: int, *,
                     timeout_s: float | None = None,
                     request_id: str | None = None) -> dict[str, Any]:
        if isinstance(address, bool) or not isinstance(address, int) or \
                not 0 <= address <= 65535:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error": "address must be 0..65535", "raw_words": None,
                    "source": "local_acquisition"}
        if isinstance(quantity, bool) or not isinstance(quantity, int) or \
                not 1 <= quantity <= 125:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error": "quantity must be 1..125", "raw_words": None,
                    "source": "local_acquisition"}
        if address + quantity > 65536:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error": "register range exceeds 16-bit space",
                    "raw_words": None, "source": "local_acquisition"}
        timeout = float(timeout_s if timeout_s is not None
                        else self.config.api.request_timeout_s)
        timeout = max(0.1, min(timeout, 30.0))
        now_mono = self.clock()
        with self._condition:
            if self._closed:
                return {"request_status": "failure",
                        "error_category": "service_closed",
                        "error": "local acquisition owner is closed",
                        "raw_words": None, "source": "local_acquisition"}
            if not self.ownership.allows_local_acquisition(self.config.owner_id):
                return {"request_status": "failure",
                        "error_category": "ownership_paused",
                        "error": "local acquisition yielded to another ownership lease",
                        "raw_words": None, "source": "local_acquisition"}
            if self._pcu_investigation is not None:
                return {"request_status": "failure",
                        "error_category": "pcu_investigation_active",
                        "error": "PCU investigation transaction is active; "
                                 "competing on-demand reads are deferred",
                        "raw_words": None, "source": "local_acquisition"}
            if len(self._pending) >= MAX_PENDING_READS:
                return {"request_status": "failure",
                        "error_category": "read_queue_full",
                        "error": "on-demand read queue is full",
                        "raw_words": None, "source": "local_acquisition"}
            pending = _PendingRead(
                request_id=request_id or str(uuid.uuid4()),
                address=address, quantity=quantity,
                deadline_wall=time.time() + timeout,
                deadline_mono=now_mono + timeout,
                event=threading.Event())
            self._pending.append(pending)
            self._condition.notify_all()
        if not pending.event.wait(timeout):
            with self._condition:
                try:
                    self._pending.remove(pending)
                except ValueError:
                    pass
                if pending.result is None:
                    pending.result = {
                        "request_status": "failure",
                        "request_id": pending.request_id,
                        "address": address, "quantity": quantity,
                        "error_category": "on_demand_timeout",
                        "error": "timed out waiting for local acquisition slack",
                        "raw_words": None, "source": "local_acquisition",
                    }
            if not pending.event.is_set():
                return pending.result
        return pending.result or {
            "request_status": "failure",
            "request_id": pending.request_id,
            "error_category": "on_demand_failed",
            "error": "no result", "raw_words": None,
            "source": "local_acquisition",
        }

    def process_pending_read(self, deadline_mono: float | None = None) -> bool:
        """Execute one queued on-demand read if budget/slack permits."""
        with self._condition:
            if not self._pending:
                return False
            if not self.ownership.allows_local_acquisition(self.config.owner_id):
                self._fail_pending("ownership_paused",
                                   "Local acquisition yielded to another ownership lease")
                return True
            if self._pcu_investigation is not None:
                self._fail_pending(
                    "pcu_investigation_active",
                    "PCU investigation transaction is active; no competing on-demand read")
                return True
            pending = self._pending[0]
            now = self.clock()
            estimate = self._timing.estimate_range(
                pending.address, pending.quantity, now)
            if deadline_mono is not None and \
                    deadline_mono - now < estimate + self.config.on_demand_margin_s:
                return False
            self._pending.popleft()
            # Atomically claim gateway execution while verified under the same
            # condition; control ownership acquisition waits for this flag.
            self._gateway_busy = True
        spec = spec_for_range(pending.address, pending.quantity)
        name = spec.name if spec is not None else "on_demand_read"
        started = _utc(self.wall_clock)
        start_mono = self.clock()
        try:
            result = _read_block(self._device, self.transport, name,
                                 pending.address, pending.quantity,
                                 wall_clock=self.wall_clock)
        except Exception as exc:
            at = _utc(self.wall_clock)
            result = BlockResult(
                name, pending.address, pending.quantity, at, at,
                (self.clock() - start_mono) * 1000.0, None,
                "communication_error", f"{type(exc).__name__}: {exc}",
                error_category=("coordination_error"
                                if isinstance(exc, ChannelLockError)
                                else "communication_error"))
        finally:
            with self._condition:
                self._gateway_busy = False
                self._condition.notify_all()
        with self._lock:
            self.on_demand_count += 1
            if result.outcome == "success" and result.raw is not None and \
                    len(result.raw) == pending.quantity:
                payload = {
                    "request_status": "success",
                    "request_id": pending.request_id,
                    "address": pending.address,
                    "quantity": pending.quantity,
                    "raw_words": list(result.raw),
                    "outcome": "success",
                    "error": None, "error_category": None,
                    "request_started_at": _iso(result.request_started_at),
                    "response_received_at": _iso(result.response_received_at)
                    if result.response_received_at else None,
                    "latency_ms": result.latency_ms,
                    "source": "local_acquisition",
                    "snapshot_sequence": self.sequence,
                    "provenance": self._provenance(),
                }
            else:
                payload = {
                    "request_status": "failure",
                    "request_id": pending.request_id,
                    "address": pending.address,
                    "quantity": pending.quantity,
                    "raw_words": None,
                    "outcome": result.outcome,
                    "error": result.error,
                    "error_category": result.error_category or "read_failed",
                    "request_started_at": _iso(result.request_started_at)
                    if result.request_started_at else None,
                    "response_received_at": _iso(result.response_received_at)
                    if result.response_received_at else None,
                    "latency_ms": result.latency_ms,
                    "source": "local_acquisition",
                    "snapshot_sequence": self.sequence,
                    "provenance": self._provenance(),
                }
            self._record_on_demand_result(payload)
            pending.result = payload
            pending.event.set()
            return True

    # -- runner / persistence / lifecycle --------------------------------------
    def run_forever(self, *, stop_event: threading.Event | None = None,
                    max_cycles: int | None = None) -> None:
        with self._condition:
            while self._cycle_driver is not None:
                self._condition.wait(timeout=0.1)
            self._cycle_driver = "run_forever"
            self._run_forever_active = True
            self._condition.notify_all()
        try:
            cycles = 0
            next_deadline = self.clock()
            while not (stop_event is not None and stop_event.is_set()):
                if not self.config.enabled:
                    return
                now = self.clock()
                if self._resume_requested:
                    next_deadline = min(next_deadline, now)
                if now >= next_deadline:
                    started = now
                    self.run_cycle()
                    cycles += 1
                    if max_cycles is not None and cycles >= max_cycles:
                        return
                    elapsed = self.clock() - started
                    next_deadline = started + self.config.poll_interval_s
                    if elapsed > self.config.poll_interval_s:
                        next_deadline = self.clock() + self.config.poll_interval_s
                else:
                    # Drain at most one on-demand read in available slack.
                    self.process_pending_read(deadline_mono=next_deadline)
                    now = self.clock()
                    wait = max(0.005, min(0.05, next_deadline - now))
                    with self._condition:
                        self._condition.wait(timeout=wait)

        finally:
            with self._condition:
                if self._cycle_driver == "run_forever":
                    self._cycle_driver = None
                self._run_forever_active = False
                self._condition.notify_all()

    def _state_document(self) -> dict[str, Any]:
        return {
            "schema": STATE_SCHEMA,
            "service": SERVICE_NAME,
            "service_version": VERSION,
            "read_only": True,
            "restart_count": self.restart_count,
            "started_at": self.started_at,
            "sequence": self.sequence,
            "cycle_count": self.cycle_count,
            "successful_cycles": self.successful_cycles,
            "failed_cycles": self.failed_cycles,
            "degraded_cycles": self.degraded_cycles,
            "on_demand_count": self.on_demand_count,
            "cycle_started_at": self._cycle_started_at,
            "cycle_completed_at": self._cycle_completed_at,
            "communication_outcome": self._communication_outcome,
            "cycle_outcome": self._cycle_outcome,
            "limitations": list(self._limitations),
            "degraded_blocks": list(self._degraded_blocks),
            "paused_for_ownership": self._paused_for_ownership,
            "last_cycle_duration_s": self._last_cycle_duration_s,
            "config_digest": self.config.config_digest,
        }

    def _persist(self) -> None:
        try:
            self.state_store.save(self._state_document())
            self._last_persist_mono = self.clock()
        except OSError:
            pass

    def _maybe_persist(self) -> None:
        now = self.clock()
        if self._last_persist_mono is None or \
                now - self._last_persist_mono >= STATE_SAVE_INTERVAL_S:
            if self.runtime is not None:
                # Routine counter state is written by the background writer;
                # startup/shutdown still persist synchronously.
                self.runtime.queue_state(self._state_document())
                self._last_persist_mono = now
            else:
                self._persist()

    def events(self, *, limit: int = 200, after_sequence: int | None = None,
               before_sequence: int | None = None,
               newest_first: bool = False) -> dict[str, Any]:
        rows = self.event_log.read(
            limit=limit, after_sequence=after_sequence,
            before_sequence=before_sequence, newest_first=newest_first)
        return {
            "contract": SNAPSHOT_CONTRACT,
            "read_only": True,
            "count": len(rows),
            "events": rows,
            "storage_bytes": self.event_log.storage_bytes(),
        }

    def recording_status(self) -> dict[str, Any]:
        if self.runtime is not None:
            result = self.runtime.status()
            result["last_error"] = result.get("last_error") or self._last_recording_error
            return result
        if self.recorder is None:
            return {
                "enabled": False,
                "mode": self.config.recording.mode,
                "path_name": None,
                "retention_hours": self.config.recording.retention_hours,
                "max_rows": self.config.recording.max_rows,
                "source": "existing_local_acquisition_snapshots",
                "additional_modbus_requests": False,
                "last_error": self._last_recording_error,
                "read_only_source": True,
                "physical_write_capability": False,
            }
        result = self.recorder.status()
        result["mode"] = "legacy"
        result["last_error"] = result.get("last_error") or self._last_recording_error
        result["source"] = "existing_local_acquisition_snapshots"
        result["additional_modbus_requests"] = False
        return result

    def start_recording_session(self, **kwargs: Any) -> dict[str, Any]:
        if self.runtime is None:
            raise ValueError("operator recording sessions require RAM-first mode")
        return self.runtime.start_session(**kwargs)

    def stop_recording_session(self, session_id: str | None = None) -> dict[str, Any]:
        if self.runtime is None:
            raise ValueError("operator recording sessions require RAM-first mode")
        return self.runtime.stop_session(session_id)

    def recording_sessions(self) -> dict[str, Any]:
        if self.runtime is not None:
            return self.runtime.sessions_status()
        return {
            "contract": "ari_sofar_operator_recording_sessions_v1",
            "enabled": False, "recording": False, "active": None,
            "recent": [], "source": "existing_local_acquisition_snapshots",
            "additional_modbus_requests": False,
            "physical_write_capability": False,
        }

    def recording_session_history(self, session_id: str, **kwargs: Any
                                  ) -> dict[str, Any]:
        if self.runtime is None:
            raise ValueError("operator recording sessions require RAM-first mode")
        return self.runtime.session_history(session_id, **kwargs)

    def raw_history(self, *, start: Any = None, end: Any = None,
                    blocks: Any = None, limit: int = DEFAULT_HISTORY_LIMIT,
                    after: int | None = None) -> dict[str, Any]:
        if self.runtime is not None and self.recorder is None:
            return self.runtime.raw_history(
                start=start, end=end, blocks=blocks, limit=limit, after=after)
        raise ValueError("raw block history requires RAM-first mode")

    def history(self, *, start: Any = None, end: Any = None,
                channels: Any = None, limit: int = DEFAULT_HISTORY_LIMIT,
                after: int | None = None,
                include_raw: bool = False) -> dict[str, Any]:
        if self.runtime is not None and self.recorder is None:
            return self.runtime.history(
                start=start, end=end, channels=channels, limit=limit,
                after=after, include_raw=include_raw)
        if self.recorder is None:
            if limit < 1 or limit > MAX_HISTORY_LIMIT:
                raise ValueError(f"limit must be 1..{MAX_HISTORY_LIMIT}")
            return {
                "contract": "ari_sofar_local_acquisition_history_v1",
                "read_only": True,
                "physical_write_capability": False,
                "device_id": self.config.device_id,
                "enabled": False,
                "start": start,
                "end": end,
                "channels": channels,
                "limit": limit,
                "after": after,
                "next_after": None,
                "has_more": False,
                "count": 0,
                "samples": [],
                "error": self._last_recording_error,
                "retention": self.config.recording.public_dict(),
            }
        return self.recorder.query_history(
            start=start, end=end, channels=channels, limit=limit,
            after=after, include_raw=include_raw)

    def status(self) -> dict[str, Any]:
        snap = self.snapshot()
        return {
            "contract": SNAPSHOT_CONTRACT,
            "service": SERVICE_NAME,
            "service_version": VERSION,
            "enabled": self.config.enabled,
            "device_id": self.config.device_id,
            "sequence": snap["sequence"],
            "generated_at": snap["generated_at"],
            "communication_outcome": snap["communication_outcome"],
            "cycle_outcome": snap.get("cycle_outcome"),
            "limitations": list(snap.get("limitations") or []),
            "degraded_blocks": list(snap.get("degraded_blocks") or []),
            "paused_for_ownership": snap["paused_for_ownership"],
            "ownership": snap["ownership"],
            "read_only": True,
            "physical_write_capability": False,
            "command_credentials_configured": False,
            "restart_count": self.restart_count,
            "cycle_count": self.cycle_count,
            "successful_cycles": self.successful_cycles,
            "failed_cycles": self.failed_cycles,
            "degraded_cycles": self.degraded_cycles,
            "on_demand_count": self.on_demand_count,
            "last_cycle_duration_s": self._last_cycle_duration_s,
            "last_cycle_estimated_s": self._last_cycle_est_s,
            "scheduling": snap["scheduling"],
            "recording": self.recording_status(),
        }

    def close(self) -> None:
        self._stop_ems_readiness_refresher()
        with self._condition:
            if self._closed:
                return
            self._closed = True
            if self._pcu_investigation is not None:
                self._pcu_investigation.interrupt(
                    "service_closed", can_restore=False)
                self._finish_pcu_investigation_if_done()
            self._fail_pending("service_closed", "local acquisition owner is closing")
            self._emit("local_acquisition_stopped", "info", {
                "sequence": self.sequence,
                "cycle_count": self.cycle_count,
            })
            try:
                self.ownership.release(self.config.owner_id)
            except Exception:
                pass
            if self.runtime is not None:
                try:
                    self.runtime.close()
                except Exception:
                    pass
            # Persist the final state only after the runtime writer has drained
            # older queued owner_state documents, so close cannot be overwritten
            # by a stale async persistence task.
            self._persist()
            if self.recorder is not None:
                try:
                    self.recorder.close()
                except Exception:
                    pass
            disconnect = getattr(self.transport, "disconnect", None)
            if callable(disconnect):
                try:
                    disconnect()
                except Exception:
                    pass
