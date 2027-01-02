"""Continuous read-only comparison controller (shadow mode only).

The controller reads a fixed reviewed FC03 plan, tracks freshness and
communication state, persists a small local state file and bounded event log,
and reports matches/differs/cannot_verify.  It never writes a register, never
loads a command credential and never corrects inverter settings.
"""
from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Mapping

from . import CONTROLLER_CONTRACT, SERVICE_NAME, VERSION
from .client import (COMMUNICATION_ERROR_CATEGORIES, GatewayReadClient,
                     ReadOutcome)
from .snapshot_client import SnapshotReadClient
from .config import EmsControllerConfig
from .desired import (DesiredConfigError, DesiredConfigStore, EDITABLE_BOUNDS,
                      FIXED_FIELDS, validate_desired_payload)
from .emonio import EmonioMeasurementService
from .events import EventLog
from .execution import AutonomousExecutionManager
from .operating_profiles import (
    OperatingProfileError, OperatingProfileStore,
)
from .plan import (
    BLOCK_ORDER, BLOCK_SPECS, CONFIG_BLOCKS, MASK_ORDER, MASK_SPECS,
    BlockSpec, decode_block, full_block_supported, mask_self_bits_set,
    mask_words_valid, supported_runs,
)
from .state import STATE_SCHEMA, StateStore
from .timestamp_integrity import outcome_timestamp_check
from ..control.bms import (
    derive_battery_power_limit, evaluate_charging_eligibility,
)
from ..control.firmware_semantics import (
    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
    interpret_bms_low_temperature_indication,
)


def _iso(wall_clock: Callable[[], datetime]) -> str:
    value = wall_clock()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


SNAPSHOT_PUBLICATION_REFRESH_MIN_S = 0.5
SNAPSHOT_PUBLICATION_REFRESH_MAX_S = 2.0


class ShadowController:
    def __init__(self, config: EmsControllerConfig, *,
                 client: GatewayReadClient | None = None,
                 transport: Any | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None,
                 sleeper: Callable[[float], None] = time.sleep,
                 execution_manager: Any | None = None,
                 execution_reader: Any | None = None,
                 execution_writer: Any | None = None,
                 execution_ownership: Any | None = None,
                 execution_transaction_reader: Any | None = None,
                 execution_readiness_reader: Any | None = None,
                 emonio_client_factory: Callable[[Any], Any] | None = None):
        self.clock = clock
        self.desired_store = DesiredConfigStore(
            Path(config.state_dir).expanduser() / "desired.json",
            device_id=config.device_id, wall_clock=wall_clock)
        self.operating_profiles = OperatingProfileStore(
            Path(config.state_dir).expanduser() / "operating_profiles.json",
            device_id=config.device_id, wall_clock=wall_clock)
        persisted_desired = self.desired_store.load()
        desired_metadata: dict[str, Any] = {
            "source": "config_default",
            "persisted": False,
            "updated_at": None,
        }
        if persisted_desired is not None:
            config = replace(config, desired=dict(persisted_desired["desired"]))
            desired_metadata = {
                "source": persisted_desired["source"],
                "persisted": True,
                "updated_at": persisted_desired.get("updated_at"),
                "path_name": persisted_desired.get("path_name"),
                "digest": persisted_desired.get("digest"),
                "previous": persisted_desired.get("previous"),
                "rollback_available": bool(persisted_desired.get("previous")),
            }
        self.config = config
        self._desired_metadata = desired_metadata
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._sleeper = sleeper
        self._lock = threading.RLock()
        if client is not None:
            self.client = client
        elif config.source == "snapshot":
            if config.snapshot is None:
                raise ValueError("source='snapshot' requires snapshot settings")
            self.client = SnapshotReadClient(
                config.snapshot, clock=self.clock, wall_clock=self.wall_clock,
                expected_device_id=config.device_id)
        else:
            self.client = GatewayReadClient(config.gateway, transport=transport)
        self.state_store = StateStore(config.state_path, wall_clock=self.wall_clock)
        self.event_log = EventLog(
            config.events_dir, max_bytes=config.event_log.max_bytes,
            max_files=config.event_log.max_files, fsync=config.event_log.fsync,
            wall_clock=self.wall_clock, monotonic_clock=self.clock)
        self.emonio_measurement = EmonioMeasurementService(
            config.measurement_emonio, emit=self._emit, clock=self.clock,
            wall_clock=self.wall_clock,
            client_factory=emonio_client_factory)
        if execution_manager is not None:
            self.execution = execution_manager
        else:
            if execution_reader is not None:
                manager_reader = execution_reader
            elif config.source == "gateway" and isinstance(
                    self.client, GatewayReadClient):
                manager_reader = self.client
            else:
                manager_reader = None
            readiness_reader = execution_readiness_reader
            if readiness_reader is None and config.source == "snapshot" and \
                    isinstance(self.client, SnapshotReadClient):
                readiness_reader = self.client
            self.execution = AutonomousExecutionManager(
                config, desired_provider=lambda: dict(self.config.desired),
                desired_writer=self._persist_desired_profile,
                emit=self._emit, read_client=manager_reader,
                writer=execution_writer, ownership=execution_ownership,
                transaction_read_client=execution_transaction_reader,
                readiness_read_client=readiness_reader,
                clock=self.clock, wall_clock=self.wall_clock)

        previous = self.state_store.load()
        self.restart_count = int(previous.get("restart_count", 0)) + 1
        self.restart_recovered = bool(previous)
        self.poll_count = int(previous.get("poll_count", 0))
        self.successful_cycles = int(previous.get("successful_cycles", 0))
        self.incomplete_cycles = int(previous.get("incomplete_cycles", 0))
        self.previous_persisted_report = previous.get("last_report")
        self.last_comm_failure_at = previous.get("last_comm_failure_at")
        self.last_comm_recovery_at = previous.get("last_comm_recovery_at")
        self.last_success_at = previous.get("last_success_at")
        self.last_cycle_at = previous.get("last_cycle_at")
        self.consecutive_comm_failures = 0
        self.communication_state = "unknown"
        self.last_error_category = None
        self.last_error_message = None
        self._masks: dict[str, dict[str, Any]] = {}
        self._blocks: dict[str, dict[str, Any]] = {}
        self._last_persisted_mono: float | None = None
        self._last_persisted_status: str | None = previous.get("last_overall_status")
        self._last_persisted_config_status: str | None = previous.get(
            "last_configuration_status")
        self._last_persisted_comm_state: str | None = None
        self._state_write_failed = False
        self._closed = False
        self._cycle_number = 0
        self._publication_lock = threading.RLock()
        self._published_context: dict[str, Any] | None = None
        self._publication_sequence = 0
        self.started_at = _iso(self.wall_clock)
        self._emit("controller_started", "info", {
            "service": SERVICE_NAME, "version": VERSION,
            "shadow_only": True, "physical_write_capability": False,
            "restart_recovered": self.restart_recovered,
            "restart_count": self.restart_count,
            "previous_overall_status": previous.get("last_overall_status"),
            "config_digest": config.config_digest,
            "device_id": config.device_id,
            "profile": config.profile,
        })
        # Publish an authoritative startup evaluation; tests/restart semantics
        # still require no stale evidence reuse because no blocks are fresh.
        startup_report = self._evaluate_and_publish(
            self.clock(), _iso(self.wall_clock), source="startup")
        self._persist(startup_report, changed=True)

    def _emit(self, event: str, severity: str,
              details: Mapping[str, Any] | None = None) -> None:
        try:
            self.event_log.append(event, severity=severity, details=details)
        except OSError:
            pass

    def _validated_snapshot_outcome(
            self, outcome: ReadOutcome, *, max_age_s: float) -> ReadOutcome:
        if not outcome.ok:
            return outcome
        check = outcome_timestamp_check(
            outcome, now=self.wall_clock(), max_age_s=max_age_s,
            label="read response_received_at",
            invalid_category="snapshot_invalid_response",
            stale_category="snapshot_stale",
            require_timestamp=self.config.source == "snapshot")
        if check is None:
            return outcome
        if not check.ok and not check.stale:
            return ReadOutcome(
                False, None,
                check.category or "snapshot_invalid_response",
                str(check.message or "timestamp invalid"),
                retryable_communication_error=False,
                source=outcome.source,
                request_started_at=outcome.request_started_at,
                response_received_at=outcome.response_received_at,
                latency_ms=outcome.latency_ms,
                snapshot_sequence=outcome.snapshot_sequence,
                age_s=check.age_s,
                provenance=(dict(outcome.provenance)
                            if outcome.provenance is not None else None))
        # A stale-but-parseable timestamp is retained as success evidence with
        # its computed age so the existing block freshness layer records
        # last_known/stale and emits the historical "<block>_stale" blocker.
        return replace(outcome, age_s=check.age_s)

    @staticmethod
    def _outcome_observation(outcome: ReadOutcome, default_at: str,
                             default_mono: float) -> tuple[str, float]:
        observed_at = outcome.response_received_at or default_at
        observed_mono = default_mono
        if outcome.age_s is not None:
            observed_mono = default_mono - float(outcome.age_s)
        return observed_at, observed_mono

    @staticmethod
    def _outcome_metadata(outcome: ReadOutcome) -> dict[str, Any]:
        return {
            "source": outcome.source,
            "request_started_at": outcome.request_started_at,
            "response_received_at": outcome.response_received_at,
            "latency_ms": outcome.latency_ms,
            "snapshot_sequence": outcome.snapshot_sequence,
            "provenance": (dict(outcome.provenance)
                           if outcome.provenance is not None else None),
        }

    def _record_mask_attempt(self, name: str, outcome: ReadOutcome,
                             observed_at: str, observed_mono: float) -> None:
        rec = self._masks.setdefault(name, {})
        attempt_at, attempt_mono = self._outcome_observation(
            outcome, observed_at, observed_mono) if outcome.ok else (
            observed_at, observed_mono)
        rec["last_attempt"] = {
            "outcome": "success" if outcome.ok else (outcome.category or "read_failed"),
            "category": outcome.category,
            "message": outcome.message,
            "exception_code": outcome.exception_code,
            "observed_at": attempt_at,
            "observed_mono": attempt_mono,
            **self._outcome_metadata(outcome),
        }
        if not outcome.ok:
            rec["last_attempt_ok"] = False
            return
        words = outcome.raw_words or []
        if not mask_words_valid(words):
            rec["last_attempt_ok"] = False
            rec["last_attempt"]["outcome"] = "malformed_response"
            rec["last_attempt"]["message"] = "capability mask must be four U16 words"
            return
        if not mask_self_bits_set(words, MASK_SPECS[name].address):
            rec["last_attempt_ok"] = False
            rec["last_attempt"]["outcome"] = "capability_unknown"
            rec["last_attempt"]["message"] = "capability mask self-bits are not set"
            return
        rec["last_success"] = {
            "words": list(words), "observed_at": attempt_at,
            "observed_mono": attempt_mono,
            **self._outcome_metadata(outcome),
        }
        rec["last_attempt_ok"] = True

    def _usable_mask(self, name: str | None, now_mono: float
                     ) -> tuple[dict[str, Any] | None, str | None]:
        if name is None:
            return None, None
        rec = self._masks.get(name)
        if not rec or not rec.get("last_success"):
            attempt = (rec or {}).get("last_attempt") or {}
            return None, attempt.get("outcome") or "mask_unavailable"
        success = rec["last_success"]
        age = now_mono - success["observed_mono"]
        if age > self.config.mask_max_age_s:
            return None, "mask_stale"
        if not rec.get("last_attempt_ok", False):
            attempt = rec.get("last_attempt") or {}
            return None, attempt.get("outcome") or "mask_unavailable"
        return success, None

    def _record_block_success(self, name: str, raw: Any,
                              decoded: dict[str, Any], observed_at: str,
                              observed_mono: float, *,
                              supported_words: int | None = None,
                              outcome: ReadOutcome | None = None) -> None:
        rec = self._blocks.setdefault(name, {})
        metadata = self._outcome_metadata(outcome) if outcome is not None else {}
        if outcome is not None:
            observed_at, observed_mono = self._outcome_observation(
                outcome, observed_at, observed_mono)
        rec["last_success"] = {
            "raw": raw, "decoded": decoded, "observed_at": observed_at,
            "observed_mono": observed_mono,
            "supported_words": supported_words,
            **metadata,
        }
        rec["last_attempt"] = {
            "outcome": "success", "observed_at": observed_at,
            "observed_mono": observed_mono,
            **metadata,
        }

    def _record_block_failure(self, name: str, outcome: str, *,
                              category: str | None = None,
                              message: str | None = None,
                              exception_code: int | None = None,
                              observed_at: str, observed_mono: float) -> None:
        rec = self._blocks.setdefault(name, {})
        rec["last_attempt"] = {
            "outcome": outcome, "category": category, "message": message,
            "exception_code": exception_code,
            "observed_at": observed_at, "observed_mono": observed_mono,
        }

    def _read_block(self, spec: BlockSpec, now_mono: float,
                    now_dt: str) -> tuple[bool, bool, list[dict[str, Any]]]:
        """Read one block. Returns (communication_error, read_error, errors)."""
        errors: list[dict[str, Any]] = []
        comm_error = False
        read_error = False

        if spec.mask_name is not None:
            mask_success, mask_problem = self._usable_mask(spec.mask_name, now_mono)
            if mask_success is None:
                mask_attempt = (self._masks.get(spec.mask_name) or {}).get(
                    "last_attempt") or {}
                mask_exception_code = (
                    mask_attempt.get("exception_code")
                    if mask_problem == "device_refused" else None)
                self._record_block_failure(
                    spec.name, mask_problem or "mask_unavailable",
                    category=mask_problem or "mask_unavailable",
                    message="Capability mask unavailable or invalid; block not requested",
                    exception_code=mask_exception_code,
                    observed_at=now_dt, observed_mono=now_mono)
                errors.append({
                    "block": spec.name, "category": mask_problem or "mask_unavailable",
                    "message": "capability mask unavailable; no read sent"})
                return False, True, errors
            mask_base = MASK_SPECS[spec.mask_name].address
            mask_words = mask_success["words"]
            if not full_block_supported(spec, mask_words, mask_base):
                if not spec.allow_partial_mask:
                    self._record_block_failure(
                        spec.name, "unsupported_by_mask",
                        category="unsupported_by_mask",
                        message="Capability mask does not declare the full block supported",
                        observed_at=now_dt, observed_mono=now_mono)
                    return False, False, errors
                runs = supported_runs(spec, mask_words, mask_base)
                if not runs:
                    self._record_block_failure(
                        spec.name, "unsupported_by_mask",
                        category="unsupported_by_mask",
                        message="Capability mask declares the block unsupported",
                        observed_at=now_dt, observed_mono=now_mono)
                    return False, False, errors
                raw_by_address: dict[str, int] = {}
                last_ok_outcome: ReadOutcome | None = None
                for address, quantity in runs:
                    outcome = self._validated_snapshot_outcome(
                        self.client.read(address, quantity),
                        max_age_s=self.config.freshness_max_age_s)
                    if not outcome.ok:
                        category = outcome.category or "read_failed"
                        self._record_block_failure(
                            spec.name, category, category=category,
                            message=f"{spec.name}@{address:#06x} read failed: "
                                    f"{outcome.message}",
                            observed_at=now_dt, observed_mono=now_mono)
                        comm_error = comm_error or outcome.retryable_communication_error
                        read_error = True
                        errors.append({"block": spec.name, "address": address,
                                       "category": category,
                                       "message": outcome.message})
                        if outcome.retryable_communication_error:
                            break
                        continue
                    last_ok_outcome = outcome
                    for offset, word in enumerate(outcome.raw_words or []):
                        raw_by_address[str(address + offset)] = word
                if read_error:
                    return comm_error, read_error, errors
                try:
                    decoded = decode_block(spec, raw_by_address)
                except ValueError as exc:
                    self._record_block_failure(
                        spec.name, "decode_error", category="decode_error",
                        message=str(exc), observed_at=now_dt,
                        observed_mono=now_mono)
                    errors.append({"block": spec.name, "category": "decode_error",
                                   "message": str(exc)})
                    return False, True, errors
                self._record_block_success(
                    spec.name, raw_by_address, decoded, now_dt, now_mono,
                    supported_words=len(raw_by_address),
                    outcome=last_ok_outcome)
                return False, False, errors
        outcome = self._validated_snapshot_outcome(
            self.client.read(spec.address, spec.count),
            max_age_s=self.config.freshness_max_age_s)
        if not outcome.ok:
            category = outcome.category or "read_failed"
            self._record_block_failure(
                spec.name, category, category=category, message=outcome.message,
                exception_code=outcome.exception_code,
                observed_at=now_dt, observed_mono=now_mono)
            comm_error = outcome.retryable_communication_error
            errors.append({"block": spec.name, "category": category,
                           "message": outcome.message})
            return comm_error, True, errors
        try:
            decoded = decode_block(spec, outcome.raw_words or [])
        except ValueError as exc:
            self._record_block_failure(
                spec.name, "decode_error", category="decode_error",
                message=str(exc), observed_at=now_dt, observed_mono=now_mono)
            errors.append({"block": spec.name, "category": "decode_error",
                           "message": str(exc)})
            return False, True, errors
        self._record_block_success(
            spec.name, list(outcome.raw_words or []), decoded,
            now_dt, now_mono, supported_words=spec.count, outcome=outcome)
        return False, False, errors

    def run_cycle(self) -> dict[str, Any]:
        """Perform one complete read-only shadow cycle."""
        with self._lock:
            if self._closed:
                raise RuntimeError("controller is closed")
            now_mono = self.clock()
            now_dt = _iso(self.wall_clock)
            self.poll_count += 1
            self._cycle_number += 1
            errors: list[dict[str, Any]] = []
            comm_error = False
            read_error = False

            # Refresh capability masks only when due or not usable.
            for name in MASK_ORDER:
                spec = MASK_SPECS[name]
                rec = self._masks.get(name)
                due = (
                    rec is None or not rec.get("last_success") or
                    not rec.get("last_attempt_ok", False) or
                    (now_mono - rec["last_success"]["observed_mono"] >=
                     self.config.mask_refresh_s))
                if not due:
                    continue
                outcome = self._validated_snapshot_outcome(
                    self.client.read(spec.address, spec.count),
                    max_age_s=self.config.mask_max_age_s)
                self._record_mask_attempt(name, outcome, now_dt, now_mono)
                if not outcome.ok:
                    comm_error = comm_error or outcome.retryable_communication_error
                    read_error = True
                    errors.append({"mask": name,
                                   "category": outcome.category or "read_failed",
                                   "message": outcome.message})
                elif not self._masks[name].get("last_attempt_ok", False):
                    read_error = True
                    attempt = self._masks[name].get("last_attempt") or {}
                    errors.append({"mask": name,
                                   "category": attempt.get("outcome") or "mask_invalid",
                                   "message": attempt.get("message")})

            for name in BLOCK_ORDER:
                block_comm, block_error, block_errors = self._read_block(
                    BLOCK_SPECS[name], now_mono, now_dt)
                comm_error = comm_error or block_comm
                read_error = read_error or block_error
                errors.extend(block_errors)

            previous_failures = self.consecutive_comm_failures
            if comm_error:
                self.consecutive_comm_failures += 1
                self.last_comm_failure_at = now_dt
                self.communication_state = "lost"
                first_error = next(
                    (item for item in errors
                     if item.get("category") in COMMUNICATION_ERROR_CATEGORIES),
                    errors[0] if errors else {})
                self.last_error_category = first_error.get("category")
                self.last_error_message = first_error.get("message")
                if previous_failures == 0:
                    self._emit("communication_lost", "warning", {
                        "category": self.last_error_category,
                        "message": self.last_error_message,
                        "consecutive_failures": self.consecutive_comm_failures,
                        "backoff_s": self.next_poll_interval(),
                    })
            else:
                if previous_failures > 0:
                    self.last_success_at = now_dt
                    if read_error:
                        self.communication_state = "degraded"
                    else:
                        self.communication_state = "recovered"
                        self.last_comm_recovery_at = now_dt
                        self._emit("communication_recovered", "info", {
                            "previous_failures": previous_failures,
                            "last_failure_at": self.last_comm_failure_at,
                        })
                elif read_error:
                    self.communication_state = "degraded"
                else:
                    self.communication_state = "ok"
                    self.last_success_at = now_dt
                self.consecutive_comm_failures = 0
                if read_error:
                    first_error = errors[0] if errors else {}
                    self.last_error_category = first_error.get("category")
                    self.last_error_message = first_error.get("message")
                else:
                    self.last_error_category = None
                    self.last_error_message = None

            if read_error:
                self.incomplete_cycles += 1
            else:
                self.successful_cycles += 1
            self.last_cycle_at = now_dt

            if self.config.execution.enabled:
                try:
                    self.execution.supervise()
                except Exception as exc:
                    error_class = type(exc).__name__
                    error_category = str(
                        getattr(exc, "category", None) or
                        "supervision_exception")
                    message = str(exc)[:300]
                    self._emit("execution_supervision_failed", "error", {
                        "error_class": error_class,
                        "error_category": error_category,
                        "message": message,
                        "fail_closed": True,
                        "physical_transmission": False,
                        "no_automatic_retry": True,
                    })
                    fail_closed = getattr(
                        self.execution, "record_supervision_failure", None)
                    if callable(fail_closed):
                        try:
                            fail_closed(
                                error_class,
                                error_category=error_category,
                                message=message)
                        except Exception as record_exc:
                            self._emit(
                                "execution_supervision_fail_closed_error",
                                "error", {
                                    "error_class": type(record_exc).__name__,
                                    "error_category": str(
                                        getattr(record_exc, "category", None)
                                        or "supervision_fail_closed_error"),
                                    "message": str(record_exc)[:300],
                                    "fail_closed": True,
                                    "physical_transmission": False,
                                })
            # Evaluate and atomically publish authoritative status only after
            # this cycle's acquisition/supervision mutations are complete.
            report = self._evaluate_and_publish(
                now_mono, now_dt, source="background_cycle")
            overall = report["overall_status"]
            config_status = report["configuration"]["status"]
            if (overall != self._last_persisted_status or
                    config_status != self._last_persisted_config_status):
                self._emit("status_changed", "info", {
                    "overall_status": overall,
                    "configuration_status": config_status,
                    "differences": report["configuration"]["differences"],
                    "blockers": report["blockers"],
                    "limitations": report["limitations"],
                })
                self._last_persisted_status = overall
                self._last_persisted_config_status = config_status
            changed = (
                self._last_persisted_comm_state != self.communication_state or
                self._last_persisted_mono is None or
                now_mono - self._last_persisted_mono >=
                self.config.state_persist_interval_s)
            if changed:
                self._persist(report, changed=True)
            self._last_persisted_comm_state = self.communication_state
            return copy.deepcopy(report)

    def next_poll_interval(self) -> float:
        with self._lock:
            if self.consecutive_comm_failures <= 0:
                return self.config.poll_interval_s
            backoff = self.config.comm_backoff_s
            index = min(self.consecutive_comm_failures - 1, len(backoff) - 1)
            return backoff[index]

    def next_loop_interval(self) -> float:
        """Return the bounded interval before the next controller cycle.

        Active/recovering autonomous safety supervision uses its own bounded
        verify/recovery interval and is never accelerated or delayed by the
        unrelated shadow communication backoff.  Non-supervising states keep
        the existing shadow polling/backoff behavior.
        """
        if self.config.execution.enabled:
            supervision_delay = self.execution.supervision_loop_interval_s()
            if supervision_delay is not None:
                return float(supervision_delay)
        return self.next_poll_interval()

    def _block_state(self, spec: BlockSpec, now_mono: float, *,
                     blocks: Mapping[str, Any] | None = None,
                     freshness_max_age_s: float | None = None
                     ) -> dict[str, Any]:
        records = self._blocks if blocks is None else blocks
        max_age = (self.config.freshness_max_age_s
                   if freshness_max_age_s is None else freshness_max_age_s)
        rec = records.get(spec.name) or {}
        attempt = rec.get("last_attempt") or {}
        success = rec.get("last_success")
        age = None
        if success is not None:
            age = round(max(0.0, now_mono - success["observed_mono"]), 3)
        outcome = attempt.get("outcome") or "missing"
        entry: dict[str, Any] = {
            "address": f"0x{spec.address:04X}",
            "count": spec.count,
            "description": spec.description,
            "outcome": outcome,
            "fresh": False,
            "usable": False,
            "observed_at": success.get("observed_at") if success else None,
            "age_s": age,
            "max_age_s": max_age,
            "error_category": attempt.get("category"),
            "error_message": attempt.get("message"),
            "exception_code": attempt.get("exception_code"),
            "attempted_at": attempt.get("observed_at"),
            "supported_words": (success.get("supported_words")
                                if success else None),
            "source": success.get("source") if success else attempt.get("source"),
            "snapshot_sequence": (success.get("snapshot_sequence")
                                  if success else attempt.get("snapshot_sequence")),
            "request_started_at": (success.get("request_started_at")
                                   if success else attempt.get("request_started_at")),
            "response_received_at": (success.get("response_received_at")
                                     if success else attempt.get("response_received_at")),
            "latency_ms": (success.get("latency_ms")
                           if success else attempt.get("latency_ms")),
            "provenance": (success.get("provenance")
                           if success else attempt.get("provenance")),
        }
        if outcome == "unsupported_by_mask":
            entry["raw"] = None
            entry["decoded"] = None
            return entry
        if outcome != "success":
            entry["last_known"] = {
                "observed_at": success.get("observed_at") if success else None,
                "age_s": age,
                "stale": True,
                "decoded": success.get("decoded") if success else None,
            }
            return entry
        if success is None:
            entry["outcome"] = "missing"
            return entry
        if age is not None and age > max_age:
            entry["outcome"] = "stale"
            entry["last_known"] = {
                "observed_at": success.get("observed_at"),
                "age_s": age, "stale": True,
                "decoded": success.get("decoded"),
            }
            return entry
        entry["fresh"] = True
        entry["usable"] = True
        entry["raw"] = success.get("raw")
        entry["decoded"] = success.get("decoded")
        return entry

    def _mask_state(self, name: str, now_mono: float, *,
                    mask_records: Mapping[str, Any] | None = None,
                    mask_max_age_s: float | None = None) -> dict[str, Any]:
        spec = MASK_SPECS[name]
        records = self._masks if mask_records is None else mask_records
        max_age = (self.config.mask_max_age_s
                   if mask_max_age_s is None else mask_max_age_s)
        rec = records.get(name) or {}
        attempt = rec.get("last_attempt") or {}
        success = rec.get("last_success")
        age = None
        if success is not None:
            age = round(max(0.0, now_mono - success["observed_mono"]), 3)
        outcome = attempt.get("outcome") or "missing"
        entry: dict[str, Any] = {
            "address": f"0x{spec.address:04X}", "count": spec.count,
            "description": spec.description, "outcome": outcome,
            "observed_at": success.get("observed_at") if success else None,
            "age_s": age, "max_age_s": max_age,
            "fresh": bool(age is not None and age <= max_age),
            "error_category": attempt.get("category"),
            "error_message": attempt.get("message"),
            "exception_code": attempt.get("exception_code"),
            "source": success.get("source") if success else attempt.get("source"),
            "snapshot_sequence": (success.get("snapshot_sequence")
                                  if success else attempt.get("snapshot_sequence")),
            "request_started_at": (success.get("request_started_at")
                                   if success else attempt.get("request_started_at")),
            "response_received_at": (success.get("response_received_at")
                                     if success else attempt.get("response_received_at")),
            "latency_ms": (success.get("latency_ms")
                           if success else attempt.get("latency_ms")),
            "provenance": (success.get("provenance")
                           if success else attempt.get("provenance")),
        }
        if success is not None and entry["fresh"]:
            entry["raw_words"] = list(success["words"])
            entry["self_bits_valid"] = True
        return entry

    def _report_config_context(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.config.enabled),
            "profile": self.config.profile,
            "desired": copy.deepcopy(dict(self.config.desired)),
            "device_id": self.config.device_id,
            "source": self.config.source,
            "freshness_max_age_s": self.config.freshness_max_age_s,
            "mask_max_age_s": self.config.mask_max_age_s,
            "poll_interval_s": self.config.poll_interval_s,
            "comm_backoff_s": list(self.config.comm_backoff_s),
            "config_digest": self.config.config_digest,
            "execution_enabled": bool(self.config.execution.enabled),
            "execution_write_token_configured": bool(
                self.config.execution.write_token_file),
        }

    def _report_runtime_context(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "restart_count": self.restart_count,
            "restart_recovered": self.restart_recovered,
            "poll_count": self.poll_count,
            "successful_cycles": self.successful_cycles,
            "incomplete_cycles": self.incomplete_cycles,
            "last_cycle_at": self.last_cycle_at,
            "last_success_at": self.last_success_at,
            "communication_state": self.communication_state,
            "consecutive_comm_failures": self.consecutive_comm_failures,
            "last_comm_failure_at": self.last_comm_failure_at,
            "last_comm_recovery_at": self.last_comm_recovery_at,
            "last_error_category": self.last_error_category,
            "last_error_message": self.last_error_message,
        }

    def _live_report_context(self, *, execution_status: Any | None = None
                             ) -> dict[str, Any]:
        if execution_status is None:
            execution_status = self.execution.status()
        return {
            "config": self._report_config_context(),
            "blocks": copy.deepcopy(self._blocks),
            "masks": copy.deepcopy(self._masks),
            "runtime": self._report_runtime_context(),
            "snapshot_metadata": copy.deepcopy(
                getattr(self.client, "last_snapshot_metadata", None)),
            "execution_status": copy.deepcopy(execution_status),
        }

    @staticmethod
    def _status_publication_max_age_for(config_context: Mapping[str, Any]
                                        ) -> float:
        freshness = float(config_context.get("freshness_max_age_s", 15.0))
        poll_age = max(5.0, float(
            config_context.get("poll_interval_s", 5.0)) * 2.0)
        return max(1.0, min(freshness, poll_age))

    def _publication_metadata(self, context: Mapping[str, Any],
                              now_mono: float) -> dict[str, Any]:
        published_mono = context.get("published_mono")
        age_s = (None if published_mono is None else
                 round(max(0.0, now_mono - float(published_mono)), 3))
        max_age = float(context.get("status_publication_max_age_s") or
                        self._status_publication_max_age_for(
                            context.get("config") or {}))
        fresh = bool(age_s is not None and age_s <= max_age)
        execution_eval_mono = context.get("execution_status_evaluated_mono")
        execution_eval_at = context.get("execution_status_evaluated_at")
        execution_age_s = (
            None if execution_eval_mono is None else
            round(max(0.0, now_mono - float(execution_eval_mono)), 3))
        execution_max_age = max(
            2.0 * float(self.config.execution.verify_interval_s),
            float(self.config.freshness_max_age_s))
        execution_fresh = bool(
            execution_age_s is not None and
            execution_age_s <= execution_max_age)
        if execution_fresh:
            execution_stale_reason = None
        elif execution_age_s is None:
            execution_stale_reason = "execution_status_not_evaluated"
        else:
            execution_stale_reason = "execution_status_age_exceeded"
        return {
            "contract": "ems_controller_status_publication_v1",
            "authoritative": True,
            "evaluated": True,
            "source": context.get("publication_source") or "unknown",
            "sequence": context.get("publication_sequence"),
            "evaluated_at": context.get("evaluated_at"),
            "published_at": context.get("published_at"),
            "age_s": age_s,
            "max_age_s": max_age,
            "fresh": fresh,
            "stale": not fresh,
            "stale_reason": (None if fresh else
                             "status_publication_age_exceeded"),
            "execution_status_evaluated_at": execution_eval_at,
            "execution_status_evaluated_age_s": execution_age_s,
            "execution_status_max_age_s": execution_max_age,
            "execution_status_fresh": execution_fresh,
            "execution_status_stale": not execution_fresh,
            "execution_status_stale_reason": execution_stale_reason,
            "execution_status_source": context.get(
                "execution_status_source"),
        }

    def _evaluate_and_publish(self, now_mono: float, now_dt: str, *,
                              source: str,
                              execution_status: Any | None = None,
                              execution_status_evaluated_at: str | None = None,
                              execution_status_evaluated_mono: float | None =
                              None,
                              execution_status_source: str | None = None
                              ) -> dict[str, Any]:
        """Evaluate full status once and atomically publish the immutable view.

        This is called by the background cycle/startup/actions.  GET status
        handlers only read the published context and never perform network I/O
        or readiness evaluation.  Publication freshness (config/evidence) is
        tracked separately from true execution-status evaluation freshness.
        """
        with self._lock:
            if execution_status is None:
                execution_status = self.execution.status()
                execution_status_evaluated_at = now_dt
                execution_status_evaluated_mono = now_mono
                execution_status_source = source
            elif execution_status_evaluated_mono is None:
                # An explicitly supplied action result was just evaluated.
                execution_status_evaluated_at = now_dt
                execution_status_evaluated_mono = now_mono
                execution_status_source = source
            context = self._live_report_context(
                execution_status=execution_status)
            context["publication_source"] = source
            context["evaluated_at"] = now_dt
            context["published_at"] = now_dt
            context["published_mono"] = now_mono
            context["execution_status_evaluated_at"] = \
                execution_status_evaluated_at
            context["execution_status_evaluated_mono"] = \
                execution_status_evaluated_mono
            context["execution_status_source"] = execution_status_source
            context["status_publication_max_age_s"] = \
                self._status_publication_max_age_for(context["config"])
            self._publication_sequence += 1
            context["publication_sequence"] = self._publication_sequence
            report = self._build_report(now_mono, now_dt, context=context)
            published = copy.deepcopy(context)
            with self._publication_lock:
                self._published_context = published
            return report

    def _published_snapshot(self) -> dict[str, Any] | None:
        with self._publication_lock:
            if self._published_context is None:
                return None
            return copy.deepcopy(self._published_context)

    def snapshot_publication_refresh_interval_s(self) -> float | None:
        """Return the lightweight snapshot publication refresh cadence."""
        if self.config.source != "snapshot" or self.config.snapshot is None:
            return None
        freshness = self.config.freshness_max_age_s
        return max(SNAPSHOT_PUBLICATION_REFRESH_MIN_S,
                   min(SNAPSHOT_PUBLICATION_REFRESH_MAX_S,
                       float(freshness) / 8.0))

    def refresh_snapshot_publication(self) -> dict[str, Any] | None:
        """Refresh snapshot-backed evidence and atomically republish status.

        The production controller uses a 10 s full shadow cycle while its
        protection freshness threshold is 15 s.  A snapshot block can already
        be several seconds old when sampled, so waiting a full poll interval
        before refreshing cached evidence lets it age past 15 s for one or two
        seconds even though local acquisition remains fresh.  This lightweight
        loopback-only refresh reads the already-collected local snapshot (no
        gateway or serial request) and re-evaluates the same freshness rules
        without touching execution supervision, state persistence or events.
        Genuine stale/failed snapshot evidence is recorded and reported
        normally.
        """
        if self.config.source != "snapshot" or self.config.snapshot is None:
            return None
        with self._lock:
            if self._closed:
                return None
            now_mono = self.clock()
            now_dt = _iso(self.wall_clock)
            for name in BLOCK_ORDER:
                self._read_block(BLOCK_SPECS[name], now_mono, now_dt)
            previous = self._published_snapshot()
            execution_status = None
            execution_evaluated_at = None
            execution_evaluated_mono = None
            execution_source = None
            if isinstance(previous, Mapping):
                execution_status = copy.deepcopy(
                    previous.get("execution_status"))
                execution_evaluated_at = previous.get(
                    "execution_status_evaluated_at",
                    previous.get("evaluated_at"))
                execution_evaluated_mono = previous.get(
                    "execution_status_evaluated_mono",
                    previous.get("published_mono"))
                execution_source = previous.get(
                    "execution_status_source",
                    previous.get("publication_source"))
            return self._evaluate_and_publish(
                now_mono, now_dt, source="snapshot_refresh",
                execution_status=execution_status,
                execution_status_evaluated_at=execution_evaluated_at,
                execution_status_evaluated_mono=execution_evaluated_mono,
                execution_status_source=execution_source)

    @staticmethod
    def _poll_interval_for_failures(config_context: Mapping[str, Any],
                                    failures: int) -> float:
        poll = float(config_context.get("poll_interval_s", 5.0))
        if failures <= 0:
            return poll
        backoff = list(config_context.get("comm_backoff_s") or [poll])
        index = min(failures - 1, len(backoff) - 1)
        return float(backoff[index])

    def _build_report(self, now_mono: float,
                      now_dt: str, *,
                      context: Mapping[str, Any] | None = None
                      ) -> dict[str, Any]:
        context = context if context is not None else self._live_report_context()
        cfg = context["config"]
        runtime = context["runtime"]
        desired = dict(cfg["desired"])
        block_states = {
            name: self._block_state(
                BLOCK_SPECS[name], now_mono,
                blocks=context["blocks"],
                freshness_max_age_s=cfg["freshness_max_age_s"])
            for name in BLOCK_ORDER
        }
        mask_states = {
            name: self._mask_state(
                name, now_mono, mask_records=context["masks"],
                mask_max_age_s=cfg["mask_max_age_s"])
            for name in MASK_ORDER
        }
        blockers: list[str] = []
        limitations: list[str] = []

        for name, state in block_states.items():
            if state["usable"]:
                if (state.get("supported_words") is not None and
                        state["supported_words"] < state["count"]):
                    limitations.append(
                        f"{name}_partial_mask_support_"
                        f"{state['supported_words']}_of_{state['count']}")
                continue
            if state["outcome"] == "unsupported_by_mask":
                limitations.append(f"{name}_unsupported_by_mask")
                if BLOCK_SPECS[name].required_for_configuration:
                    blockers.append(f"{name}_unsupported_by_mask")
                continue
            if state["outcome"] == "device_refused":
                code = state.get("exception_code")
                suffix = (f"_0x{code:02x}"
                          if isinstance(code, int) and
                          not isinstance(code, bool) else "")
                limitations.append(f"{name}_device_refused{suffix}")
            blockers.append(f"{name}_{state['outcome']}")
        for name, state in mask_states.items():
            if state["outcome"] == "device_refused":
                code = state.get("exception_code")
                suffix = (f"_0x{code:02x}"
                          if isinstance(code, int) and
                          not isinstance(code, bool) else "")
                limitations.append(f"{name}_device_refused{suffix}")
            if state["outcome"] != "success":
                blockers.append(f"{name}_{state['outcome']}")
            elif not state["fresh"]:
                blockers.append(f"{name}_stale")

        config_blockers = [
            blocker for name in CONFIG_BLOCKS
            for blocker in blockers
            if blocker.startswith(name + "_")
        ]
        actual: dict[str, Any] = {
            "mode": None, "mode_label": None, "gdes_w": None,
            "blo_w": None, "bup_w": None, "timeout_s": None,
            "timeout_action": None,
        }
        mode_state = block_states["energy_storage_mode"]
        if mode_state["usable"]:
            decoded = mode_state["decoded"]
            actual["mode"] = decoded.get("mode")
            actual["mode_label"] = decoded.get("mode_label")
        timeout_state = block_states["passive_timeout_action"]
        if timeout_state["usable"]:
            decoded = timeout_state["decoded"]
            actual["timeout_s"] = decoded.get("timeout_s")
            actual["timeout_action"] = decoded.get("timeout_action")
        schedule_state = block_states["passive_schedule"]
        if schedule_state["usable"]:
            decoded = schedule_state["decoded"]
            actual["gdes_w"] = decoded.get("gdes_w")
            actual["blo_w"] = decoded.get("blo_w")
            actual["bup_w"] = decoded.get("bup_w")

        differences: list[dict[str, Any]] = []
        if config_blockers:
            config_status = "cannot_verify"
        else:
            for field in ("mode", "gdes_w", "blo_w", "bup_w",
                          "timeout_s", "timeout_action"):
                expected = desired[field]
                observed = actual[field]
                if observed != expected:
                    differences.append({
                        "field": field, "desired": expected,
                        "actual": observed,
                    })
            config_status = "differs" if differences else "matches"

        safety_blockers = [
            blocker for name in BLOCK_ORDER
            if BLOCK_SPECS[name].name not in CONFIG_BLOCKS
            for blocker in blockers
            if blocker.startswith(name + "_") and
            block_states[name]["outcome"] != "unsupported_by_mask"
        ]
        if config_status == "cannot_verify" or safety_blockers:
            overall_status = "cannot_verify"
        elif config_status == "differs":
            overall_status = "differs"
        else:
            overall_status = "matches"
        if safety_blockers:
            blockers.extend(blocker for blocker in safety_blockers
                            if blocker not in blockers)

        # Evidence decoding: never substitute values from another block.
        battery_state = block_states["battery_status"]
        battery = battery_state["decoded"] if battery_state["usable"] else None
        bms_state = block_states["bms_realtime"]
        bms = bms_state["decoded"] if bms_state["usable"] else None
        alarms_state = block_states["bms_alarms"]
        alarms = alarms_state["decoded"] if alarms_state["usable"] else None
        version_state = block_states.get("bms_version")
        version = (version_state["decoded"]
                   if version_state is not None and version_state["usable"]
                   else None)
        raw_version = version.get("raw_version_code") if version else None
        limits_state = block_states["battery_current_limits"]
        limits = limits_state["decoded"] if limits_state["usable"] else None
        operating_state = (block_states["operating_state"]["decoded"]
                           if block_states["operating_state"]["usable"] else None)
        fault_parts = []
        fault_available_words = 0
        for name in ("fault_words_1_18", "fault_words_19_30"):
            state = block_states[name]
            if state["usable"]:
                fault_parts.append(state["decoded"])
                fault_available_words += state["decoded"].get(
                    "available_word_count", 0)
        faults = None
        if fault_parts:
            active = [item for part in fault_parts
                      for item in part.get("active_faults", [])]
            unknown = [item for part in fault_parts
                       for item in part.get("unknown_active", [])]
            faults = {
                "available_word_count": fault_available_words,
                "expected_word_count": 30,
                "active_faults": active,
                "active_count": len(active),
                "unknown_active": unknown,
                "unknown_active_count": len(unknown),
                "fault_map_version": fault_parts[0].get("fault_map_version"),
                "semantics_verified": False,
            }
        protection = None
        if any(item is not None for item in (bms, alarms, version, limits)):
            alarm_words = (alarms_state.get("raw")
                           if alarms_state.get("usable") else None)
            battery_temp = battery.get("temperature_c") if battery else None
            low_temperature = interpret_bms_low_temperature_indication(
                alarm_words,
                alarm_u32=(alarms.get("alarms_raw") if alarms else None),
                bms_version_raw=raw_version,
                battery_temperature_c=battery_temp)
            battery_voltage = battery.get("voltage_v") if battery else None
            limits_observed = (limits_state.get("observed_at")
                               if limits_state.get("usable") else None)
            battery_observed = (battery_state.get("observed_at")
                                if battery_state.get("usable") else None)

            def derived_power(limit_a):
                if limits is None or battery is None:
                    return None
                return derive_battery_power_limit(
                    limit_a, battery_voltage,
                    current_observed_at=limits_observed,
                    voltage_observed_at=battery_observed,
                    reference_time=now_dt,
                    semantics_verified=False,
                    voltage_boundary_verified=False,
                    units_verified=False,
                    current_provenance={
                        "source": "diagnostic_0x0644_current_limit",
                        "dynamic_bms_authority": "unverified",
                    },
                    voltage_provenance={
                        "source": "measured_inverter_battery_interface_voltage",
                        "measurement": "battery_voltage_v",
                        "observed_at": battery_observed,
                    })

            charge_a = limits.get("charge_current_limit_a") if limits else None
            discharge_a = (limits.get("discharge_current_limit_a")
                           if limits else None)
            protection = {
                "bms_protection_0_raw": bms.get("protection_0_raw") if bms else None,
                "bms_protection_1_raw": bms.get("protection_1_raw") if bms else None,
                "bms_protection_nonzero": (bms.get("protection_nonzero")
                                            if bms else None),
                "bms_alarms_raw": alarms.get("alarms_raw") if alarms else None,
                "bms_alarms_nonzero": alarms.get("nonzero") if alarms else None,
                "bms_alarm_words": alarm_words,
                "bms_version_raw": raw_version,
                "bms_cell_temperature_c": (
                    bms.get("cell_average_temperature_c") if bms else None),
                "bms_alarm_bit_meanings_verified": False,
                "bms_low_temperature_charging": low_temperature,
                "bms_low_temperature_charging_message": (
                    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE
                    if low_temperature["flag_set"] else None),
                "bms_firmware": low_temperature["firmware"],
                "battery_temperature_c": battery_temp,
                "battery_voltage_v": battery_voltage,
                "battery_charge_current_limit_a": charge_a,
                "battery_discharge_current_limit_a": discharge_a,
                "battery_charge_equivalent_power": derived_power(charge_a),
                "battery_discharge_equivalent_power": derived_power(discharge_a),
                "battery_equivalent_power_formula": (
                    "P_raw = U_battery * I_limit; conservative candidate = "
                    "0.9 * P_raw; display candidate only, not a BMS permission"),
                "semantics_verified": False,
            }
            proposed_values = [desired.get("blo_w"),
                               desired.get("bup_w")]
            proposed_charge_power = max(
                [0.0, *[float(value) for value in proposed_values
                        if isinstance(value, (int, float)) and
                        not isinstance(value, bool)]])
            protection["charging_eligibility"] = evaluate_charging_eligibility(
                protection_0_raw=protection["bms_protection_0_raw"],
                protection_1_raw=protection["bms_protection_1_raw"],
                alarm_raw=protection["bms_alarms_raw"],
                alarm_words=alarm_words,
                bms_version_raw=raw_version,
                battery_temperature_c=battery_temp,
                cell_temperature_c=protection["bms_cell_temperature_c"],
                battery_voltage_v=battery_voltage,
                dynamic_charge_current_limit_a=charge_a,
                proposed_charge_power_w=proposed_charge_power)
        stale_blocks = [name for name, state in block_states.items()
                        if not state["usable"] and
                        state["outcome"] not in ("unsupported_by_mask",)]
        comm = {
            "state": runtime["communication_state"],
            "consecutive_failures": runtime["consecutive_comm_failures"],
            "backoff_s": self._poll_interval_for_failures(
                cfg, runtime["consecutive_comm_failures"]),
            "last_success_at": runtime["last_success_at"],
            "last_failure_at": runtime["last_comm_failure_at"],
            "last_recovery_at": runtime["last_comm_recovery_at"],
            "last_error_category": runtime["last_error_category"],
            "last_error_message": runtime["last_error_message"],
        }
        execution_status = context["execution_status"]
        execution_write_capable = bool(
            execution_status.get("enabled") and
            execution_status.get("configured"))
        return {
            "contract": CONTROLLER_CONTRACT,
            "service": SERVICE_NAME,
            "service_version": VERSION,
            "generated_at": now_dt,
            "status_publication": self._publication_metadata(context, now_mono),
            "shadow_only": not execution_write_capable,
            "physical_write_capability": execution_write_capable,
            "physical_transmission": False,
            "command_credentials_configured": bool(
                cfg["execution_enabled"] and
                cfg["execution_write_token_configured"]),
            "execution": copy.deepcopy(execution_status),
            "acquisition": {
                "source": cfg["source"],
                "snapshot": copy.deepcopy(context["snapshot_metadata"]),
            },
            "profile": {
                "name": cfg["profile"],
                "desired": desired,
                "device_id": cfg["device_id"],
                "restoration_or_correction_performed": False,
            },
            "overall_status": overall_status,
            "configuration": {
                "status": config_status,
                "actual": actual,
                "desired": desired,
                "differences": differences,
                "blockers": config_blockers,
            },
            "blockers": blockers,
            "limitations": sorted(set(limitations)),
            "evidence": {
                "battery": battery,
                "bms": bms,
                "soc_pct": battery.get("soc_pct") if battery else None,
                "bms_soc_pct": bms.get("soc_pct") if bms else None,
                "operating_state": operating_state,
                "faults": faults,
                "protection": protection,
                "blocks": block_states,
                "masks": mask_states,
            },
            "freshness": {
                "max_age_s": cfg["freshness_max_age_s"],
                "mask_max_age_s": cfg["mask_max_age_s"],
                "stale_or_unusable_blocks": stale_blocks,
            },
            "communication": comm,
            "controller": {
                "enabled": cfg["enabled"],
                "started_at": runtime["started_at"],
                "restart_count": runtime["restart_count"],
                "restart_recovered": runtime["restart_recovered"],
                "poll_count": runtime["poll_count"],
                "successful_cycles": runtime["successful_cycles"],
                "incomplete_cycles": runtime["incomplete_cycles"],
                "last_cycle_at": runtime["last_cycle_at"],
                "last_success_at": runtime["last_success_at"],
                "poll_interval_s": cfg["poll_interval_s"],
                "config_digest": cfg["config_digest"],
                "persistent_state_schema": STATE_SCHEMA,
            },
        }

    def status(self) -> dict[str, Any]:
        """Return the last authoritatively evaluated publication without I/O.

        The view may age past its explicit publication freshness threshold; it
        never blocks on controller locks, network calls or full readiness
        evaluation.
        """
        context = self._published_snapshot()
        if context is None:
            # Defensive fallback only before startup publication; no network
            # or readiness I/O is performed.
            context = {
                "config": self._report_config_context(),
                "blocks": {},
                "masks": {},
                "runtime": self._report_runtime_context(),
                "snapshot_metadata": None,
                "execution_status": {
                    "contract": "ems_controller_execution_v1",
                    "enabled": False, "configured": False,
                    "state": "unavailable",
                    "current_status": {
                        "state": "unavailable",
                        "state_label": "Status unavailable",
                        "tone": "danger",
                    },
                    "actions": {},
                    "status_publication": None,
                },
                "publication_source": "unavailable",
                "evaluated_at": None,
                "published_at": None,
                "published_mono": None,
                "publication_sequence": None,
            }
        return self._build_report(
            self.clock(), _iso(self.wall_clock), context=context)

    def published_execution_status(self) -> dict[str, Any]:
        """Return cached evaluated execution status with publication freshness."""
        context = self._published_snapshot()
        if context is None:
            return self.status().get("execution") or {}
        now_mono = self.clock()
        execution = copy.deepcopy(context.get("execution_status") or {})
        execution["status_publication"] = self._publication_metadata(
            context, now_mono)
        return execution

    def execution_status(self) -> dict[str, Any]:
        # Direct/internal evaluation helper used by tests and callers that need
        # fresh readiness.  HTTP GET /v1/execution uses published_execution_status.
        return self.execution.status()

    def execution_action(self, action: str,
                         payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        result = self.execution.execute_action(action, payload)
        now_mono = self.clock()
        self._evaluate_and_publish(
            now_mono, _iso(self.wall_clock), source="action",
            execution_status=result.get("execution"))
        return result

    def start_ems(self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self.execution_action("start", payload)

    def transfer_and_activate_ems(self, payload: Mapping[str, Any] | None = None
                                  ) -> dict[str, Any]:
        return self.execution_action("transfer-activate", payload)

    def pause_ems(self) -> dict[str, Any]:
        return self.execution_action("pause")

    def manual_control_ems(self) -> dict[str, Any]:
        return self.execution_action("manual-control")

    def release_manual_ownership_ems(self) -> dict[str, Any]:
        return self.execution_action("release-manual-ownership")

    def apply_feed_in_limit_ems(self, payload: Mapping[str, Any] | None = None
                                ) -> dict[str, Any]:
        return self.execution_action("apply-feed-in-limit", payload)

    def restore_feed_in_limit_ems(
            self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self.execution_action("restore-feed-in-limit", payload)

    def apply_power_factor_ems(self, payload: Mapping[str, Any] | None = None
                               ) -> dict[str, Any]:
        return self.execution_action("apply-power-factor", payload)

    def restore_power_factor_ems(
            self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self.execution_action("restore-power-factor", payload)

    def apply_peak_shaving_thresholds_ems(
            self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self.execution_action("apply-peak-shaving-thresholds", payload)

    def restore_peak_shaving_thresholds_ems(
            self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self.execution_action("restore-peak-shaving-thresholds", payload)

    def set_operating_mode_ems(
            self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self.execution_action("set-operating-mode", payload)

    def restore_operating_mode_ems(
            self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self.execution_action("restore-operating-mode", payload)

    def stop_and_restore_ems(self, payload: Mapping[str, Any] | None = None
                             ) -> dict[str, Any]:
        return self.execution_action("stop-restore", payload)

    def reconcile_ems(self, payload: Mapping[str, Any] | None = None
                      ) -> dict[str, Any]:
        return self.execution_action("reconcile", payload)

    def _persist_desired_profile(self, desired: Mapping[str, Any]
                                 ) -> dict[str, Any]:
        """Persist an explicitly confirmed profile as the stored reference."""
        validated = validate_desired_payload(desired)
        with self._lock:
            if self._closed:
                raise DesiredConfigError("controller is closed")
            previous = dict(self.config.desired)
            stored = self.desired_store.save(validated)
            self.config = replace(self.config, desired=dict(validated))
            self._desired_metadata = {
                "source": stored["source"],
                "persisted": True,
                "updated_at": stored.get("updated_at"),
                "path_name": stored.get("path_name"),
                "digest": stored.get("digest"),
                "previous": stored.get("previous"),
                "rollback_available": bool(stored.get("rollback_available")),
                "applied_from_unified_control": True,
            }
            return {
                **stored,
                "previous_desired": previous,
            }

    def operating_profiles_payload(self) -> dict[str, Any]:
        with self._lock:
            payload = self.operating_profiles.public_payload()
            payload.update({
                "service": SERVICE_NAME,
                "service_version": VERSION,
            })
            return payload

    def save_operating_profile(self, payload: Mapping[str, Any]
                               ) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise OperatingProfileError("profile payload must be an object")
        allowed = {"name", "label", "desired", "overwrite"}
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise OperatingProfileError(
                "unsupported profile field(s): " + ", ".join(unknown))
        if payload.get("overwrite") not in (None, False, True):
            raise OperatingProfileError("overwrite must be a boolean")
        with self._lock:
            if self._closed:
                raise OperatingProfileError("controller is closed")
            profile = self.operating_profiles.save(
                payload, overwrite=bool(payload.get("overwrite", False)))
            self._emit("operating_profile_saved", "info", {
                "name": profile["name"],
                "label": profile["label"],
                "desired": dict(profile["desired"]),
                "digest": profile["digest"],
                "activation_performed": False,
                "physical_transmission": False,
                "message": (
                    "Named operating profile saved; no activation or "
                    "inverter write was performed"),
            })
            return {
                "contract": "ems_controller_operating_profiles_v1",
                "service": SERVICE_NAME,
                "service_version": VERSION,
                "device_id": self.config.device_id,
                "saved": True,
                "profile": profile,
                "profiles": self.operating_profiles.list(),
                "activation_performed": False,
                "physical_transmission": False,
                "physical_write_capability": False,
            }

    def delete_operating_profile(self, name: str) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise OperatingProfileError("controller is closed")
            removed = self.operating_profiles.delete(name)
            if removed:
                self._emit("operating_profile_deleted", "info", {
                    "name": name,
                    "activation_performed": False,
                    "physical_transmission": False,
                })
            return {
                "contract": "ems_controller_operating_profiles_v1",
                "service": SERVICE_NAME,
                "service_version": VERSION,
                "device_id": self.config.device_id,
                "deleted": bool(removed),
                "profiles": self.operating_profiles.list(),
                "activation_performed": False,
                "physical_transmission": False,
                "physical_write_capability": False,
            }

    def unified_control_payload(self) -> dict[str, Any]:
        """Compact single-read operator view from cached publication state."""
        report = self.status()
        execution = copy.deepcopy(report.get("execution") or {})
        configuration = self.configuration_payload()
        profiles = self.operating_profiles_payload()
        return {
            "contract": "ari_sofar_unified_control_v1",
            "device_id": self.config.device_id,
            "service": SERVICE_NAME,
            "service_version": VERSION,
            "status_publication": report.get("status_publication"),
            "overall_status": report.get("overall_status"),
            "execution": execution,
            "configuration": configuration,
            "profiles": profiles.get("profiles") or [],
            "restoration_preview": execution.get("restoration_preview"),
            "evidence": {
                "battery": (report.get("evidence") or {}).get("battery"),
                "protection": (report.get("evidence") or {}).get("protection"),
                "operating_state": (
                    report.get("evidence") or {}).get("operating_state"),
                "faults": (report.get("evidence") or {}).get("faults"),
            },
            "communication": report.get("communication"),
            "physical_write_capability": bool(
                execution.get("physical_write_capability")),
            "physical_transmission": False,
        }

    def configuration_payload(self) -> dict[str, Any]:
        with self._lock:
            return {
                "contract": "ems_controller_configuration_v1",
                "device_id": self.config.device_id,
                "profile": self.config.profile,
                "desired": dict(self.config.desired),
                "editable_fields": list(EDITABLE_BOUNDS),
                "editable_bounds": {
                    key: {"min": low, "max": high, "unit": "W"}
                    for key, (low, high) in EDITABLE_BOUNDS.items()
                },
                "fixed_fields": dict(FIXED_FIELDS),
                "constraints": ["blo_w <= bup_w", "integers only",
                                "reviewed Fixed Passive bounds"],
                "storage": dict(self._desired_metadata),
                "previous_profile": dict(
                    self._desired_metadata.get("previous") or {}) or None,
                "rollback_available": bool(
                    self._desired_metadata.get("rollback_available")),
                "shadow_reference_only": True,
                "physical_write_capability": False,
                "physical_transmission": False,
                "command_credentials_configured": False,
                "pending_reference_activation_required": True,
                "note": ("Saving updates the stored reference only; no inverter "
                         "write or automatic correction occurs. When active, "
                         "an explicit Activate reference action applies the "
                         "pending reference through fresh preflight and "
                         "change-only verified writes."),
            }

    def update_desired(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise DesiredConfigError("controller is closed")
            validated = validate_desired_payload(payload)
            previous = dict(self.config.desired)
            stored = self.desired_store.save(validated)
            self.config = replace(self.config, desired=dict(validated))
            self._desired_metadata = {
                "source": stored["source"],
                "persisted": True,
                "updated_at": stored.get("updated_at"),
                "path_name": stored.get("path_name"),
                "digest": stored.get("digest"),
                "previous": stored.get("previous"),
                "rollback_available": bool(stored.get("rollback_available")),
            }
            self._emit("desired_configuration_updated", "info", {
                "previous": previous,
                "desired": dict(validated),
                "previous_profile": stored.get("previous"),
                "rollback_available": bool(stored.get("rollback_available")),
                "persisted": True,
                "updated_at": stored.get("updated_at"),
                "digest": stored.get("digest"),
                "shadow_reference_only": True,
                "physical_write_capability": False,
                "message": (
                    "Stored desired reference updated and pending explicit "
                    "activation: "
                    f"Gdes {validated['gdes_w']} W, Blo {validated['blo_w']} W, "
                    f"Bup {validated['bup_w']} W (previous "
                    f"Gdes {previous.get('gdes_w')} W, Blo {previous.get('blo_w')} W, "
                    f"Bup {previous.get('bup_w')} W); shadow-only, no inverter writes"),
            })
            report = self._evaluate_and_publish(
                self.clock(), _iso(self.wall_clock), source="configuration")
            self._persist(report, changed=True)
            configuration = self.configuration_payload()
            configuration["readback"] = {
                "verified": configuration["desired"] == dict(validated),
                "persisted": True,
                "updated_at": stored.get("updated_at"),
                "digest": stored.get("digest"),
                "read_back_at": _iso(self.wall_clock),
            }
            configuration["comparison_status"] = report["configuration"]["status"]
            configuration["differences"] = report["configuration"]["differences"]
            return configuration

    def transfer_verified_profile(self, payload: Mapping[str, Any]
                                  ) -> dict[str, Any]:
        """Persist a Viewer-verified manual profile as shadow reference only.

        The Viewer has already validated freshness/raw-word provenance against
        persisted FC03 readback.  The controller re-validates the Fixed Passive
        bounds, persists atomically with the previous stored profile preserved
        for rollback, reloads/verifies the owner-only file, and emits a
        human-readable transfer event.  No physical write path exists here.
        """
        if not isinstance(payload, Mapping):
            raise DesiredConfigError("transfer payload must be a JSON object")
        allowed = {"contract", "device_id", "profile", "desired", "evidence",
                   "digest", "source", "active_manual_session",
                   "uncertain_physical_writes", "restoration_obligations_unchanged"}
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise DesiredConfigError(
                "unsupported transfer field(s): " + ", ".join(unknown))
        if payload.get("device_id") != self.config.device_id:
            raise DesiredConfigError("transfer device_id does not match controller")
        if payload.get("profile") != self.config.profile:
            raise DesiredConfigError("transfer profile must be fixed_passive")
        source = payload.get("source")
        if source != "persisted_verified_fc03_readback":
            raise DesiredConfigError(
                "transfer requires verified persisted FC03 readback source")
        digest = payload.get("digest")
        if not isinstance(digest, str) or len(digest) < 32:
            raise DesiredConfigError("transfer candidate digest is required")
        if payload.get("uncertain_physical_writes"):
            raise DesiredConfigError(
                "uncertain physical writes block transfer until reconciled")
        evidence = payload.get("evidence")
        if not isinstance(evidence, Mapping):
            raise DesiredConfigError("transfer evidence is required")
        required_keys = ("mode", "gdes_w", "blo_w", "bup_w",
                         "timeout_s", "timeout_action")
        for key in required_keys:
            record = evidence.get(key)
            if not isinstance(record, Mapping):
                raise DesiredConfigError(
                    f"transfer evidence missing verified field {key}")
            if not isinstance(record.get("observed_at"), str) or \
                    not record.get("observed_at"):
                raise DesiredConfigError(
                    f"transfer evidence missing timestamp for {key}")
            raw = record.get("raw_words")
            width = 2 if key in ("gdes_w", "blo_w", "bup_w") else 1
            if not isinstance(raw, (list, tuple)) or len(raw) != width or any(
                    isinstance(word, bool) or not isinstance(word, int) or
                    not 0 <= word <= 0xFFFF for word in raw):
                raise DesiredConfigError(
                    f"transfer evidence missing raw words for {key}")
        desired_payload = payload.get("desired")
        validated = validate_desired_payload(desired_payload)
        # Reject evidence whose raw words do not decode to the proposed value
        # (defense in depth against stale/mixed/manual payloads).
        for key in required_keys:
            raw = [int(word) for word in evidence[key]["raw_words"]]
            if len(raw) == 2:
                decoded = (raw[0] << 16) | raw[1]
                if decoded >= 0x80000000:
                    decoded -= 0x100000000
            else:
                decoded = raw[0]
            if decoded != validated[key]:
                raise DesiredConfigError(
                    f"transfer evidence raw words do not match desired {key}")
            kind = str(evidence[key].get("kind") or "").lower()
            if any(token in kind for token in (
                    "proposal", "preview", "review", "simulated", "plan")):
                raise DesiredConfigError(
                    f"transfer evidence {key} is not verified readback")
        if payload.get("restoration_obligations_unchanged") is False:
            raise DesiredConfigError(
                "transfer must not alter restoration obligations")
        with self._lock:
            if self._closed:
                raise DesiredConfigError("controller is closed")
            previous = dict(self.config.desired)
            if previous == validated:
                # Identical already-stored profile: validate evidence above,
                # verify current persisted readback, make no file change and
                # preserve any existing rollback profile.
                readback = self.desired_store.load()
                file_exists = self.desired_store.path.is_file()
                if readback is not None:
                    verified = bool(
                        dict(readback.get("desired") or {}) == dict(validated))
                    if not verified:
                        raise DesiredConfigError(
                            "stored reference readback verification failed")
                    persisted = True
                    stored_updated_at = readback.get("updated_at")
                    stored_digest = readback.get("digest")
                    previous_profile = (readback.get("previous")
                                        or self._desired_metadata.get("previous"))
                elif file_exists:
                    raise DesiredConfigError(
                        "stored reference readback verification failed")
                else:
                    verified = True
                    persisted = False
                    stored_updated_at = None
                    stored_digest = hashlib.sha256(json.dumps(
                        validated, sort_keys=True,
                        separators=(",", ":")).encode()).hexdigest()
                    previous_profile = self._desired_metadata.get("previous")
                self._emit("ems_profile_transferred", "info", {
                    "source": "manual_inverter_control",
                    "transfer_method": "verified_manual_settings_transfer",
                    "no_change": True,
                    "changed": False,
                    "previous": previous,
                    "desired": dict(validated),
                    "previous_profile": previous_profile,
                    "rollback_available": bool(previous_profile),
                    "active_manual_session": bool(
                        payload.get("active_manual_session")),
                    "restoration_obligations_unchanged": True,
                    "evidence_digest": digest,
                    "evidence_observed_at": {
                        key: evidence[key].get("observed_at")
                        for key in required_keys
                    },
                    "persisted": persisted,
                    "updated_at": stored_updated_at,
                    "digest": stored_digest,
                    "shadow_reference_only": True,
                    "physical_write_capability": False,
                    "physical_transmission": False,
                    "message": (
                        "Verified manual settings already match the stored EMS "
                        f"reference (mode {validated['mode']}, "
                        f"Gdes {validated['gdes_w']} W, "
                        f"Blo {validated['blo_w']} W, "
                        f"Bup {validated['bup_w']} W); no profile change was "
                        "needed; shadow-only, no inverter writes or "
                        "restoration changes"),
                })
                report = self._evaluate_and_publish(
                    self.clock(), _iso(self.wall_clock),
                    source="configuration")
                self._persist(report, changed=False)
                configuration = self.configuration_payload()
                configuration["readback"] = {
                    "verified": verified,
                    "persisted": bool(persisted),
                    "no_change": True,
                    "read_back_from_disk": bool(readback is not None),
                    "updated_at": stored_updated_at,
                    "digest": stored_digest,
                    "read_back_at": _iso(self.wall_clock),
                }
                configuration["comparison_status"] = (
                    report["configuration"]["status"])
                configuration["differences"] = (
                    report["configuration"]["differences"])
                configuration["transfer"] = {
                    "completed": True,
                    "changed": False,
                    "no_change": True,
                    "source": "manual_inverter_control",
                    "evidence_digest": digest,
                    "previous_profile": previous_profile,
                    "rollback_available": bool(previous_profile),
                    "restoration_obligations_unchanged": True,
                    "physical_transmission": False,
                }
                return configuration
            stored = self.desired_store.save(
                validated,
                previous_profile=(previous if previous != validated else None))
            self.config = replace(self.config, desired=dict(validated))
            self._desired_metadata = {
                "source": stored["source"],
                "persisted": True,
                "updated_at": stored.get("updated_at"),
                "path_name": stored.get("path_name"),
                "digest": stored.get("digest"),
                "previous": stored.get("previous"),
                "rollback_available": bool(stored.get("rollback_available")),
                "transfer_source": source,
            }
            # Verify persisted readback from disk before reporting success.
            readback = self.desired_store.load()
            verified = bool(
                isinstance(readback, Mapping) and
                dict(readback.get("desired") or {}) == dict(validated) and
                readback.get("digest") == stored.get("digest") and
                readback.get("persisted") is True)
            if not verified:
                raise DesiredConfigError(
                    "persisted configuration readback verification failed")
            previous_profile = stored.get("previous")
            self._emit("ems_profile_transferred", "info", {
                "source": "manual_inverter_control",
                "transfer_method": "verified_manual_settings_transfer",
                "no_change": False,
                "changed": True,
                "previous": previous,
                "desired": dict(validated),
                "previous_profile": previous_profile,
                "rollback_available": bool(previous_profile),
                "active_manual_session": bool(
                    payload.get("active_manual_session")),
                "restoration_obligations_unchanged": True,
                "evidence_digest": digest,
                "evidence_observed_at": {
                    key: evidence[key].get("observed_at")
                    for key in required_keys
                },
                "persisted": True,
                "updated_at": stored.get("updated_at"),
                "digest": stored.get("digest"),
                "shadow_reference_only": True,
                "physical_write_capability": False,
                "physical_transmission": False,
                "message": (
                    "Transferred verified manual Inverter Control settings to "
                    "EMS shadow reference: "
                    f"mode {validated['mode']}, Gdes {validated['gdes_w']} W, "
                    f"Blo {validated['blo_w']} W, Bup {validated['bup_w']} W, "
                    f"timeout {validated['timeout_s']} / action "
                    f"{validated['timeout_action']}; previous stored profile "
                    "preserved for rollback; shadow-only, no inverter writes "
                    "or restoration changes"),
            })
            report = self._evaluate_and_publish(
                self.clock(), _iso(self.wall_clock), source="configuration")
            self._persist(report, changed=True)
            configuration = self.configuration_payload()
            configuration["readback"] = {
                "verified": verified,
                "persisted": True,
                "no_change": False,
                "read_back_from_disk": True,
                "updated_at": stored.get("updated_at"),
                "digest": stored.get("digest"),
                "read_back_at": _iso(self.wall_clock),
            }
            configuration["comparison_status"] = report["configuration"]["status"]
            configuration["differences"] = report["configuration"]["differences"]
            configuration["transfer"] = {
                "completed": True,
                "changed": True,
                "no_change": False,
                "source": "manual_inverter_control",
                "evidence_digest": digest,
                "previous_profile": previous_profile,
                "rollback_available": bool(previous_profile),
                "restoration_obligations_unchanged": True,
                "physical_transmission": False,
            }
            return configuration

    def _state_document(self, report: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "schema": STATE_SCHEMA,
            "service": SERVICE_NAME,
            "service_version": VERSION,
            "shadow_only": True,
            "restart_count": self.restart_count,
            "started_at": self.started_at,
            "poll_count": self.poll_count,
            "successful_cycles": self.successful_cycles,
            "incomplete_cycles": self.incomplete_cycles,
            "last_cycle_at": self.last_cycle_at,
            "last_success_at": self.last_success_at,
            "last_comm_failure_at": self.last_comm_failure_at,
            "last_comm_recovery_at": self.last_comm_recovery_at,
            "last_overall_status": report.get("overall_status"),
            "last_configuration_status": (
                report.get("configuration", {}).get("status")),
            "config_digest": self.config.config_digest,
            "device_id": self.config.device_id,
            "last_report": dict(report),
        }

    def _persist(self, report: Mapping[str, Any], *, changed: bool) -> None:
        try:
            self.state_store.save(self._state_document(report))
            self._last_persisted_mono = self.clock()
            self._last_persisted_status = report.get("overall_status")
            self._last_persisted_config_status = (
                report.get("configuration", {}).get("status"))
            self._state_write_failed = False
        except OSError as exc:
            if not self._state_write_failed:
                self._emit("state_persistence_failed", "warning", {
                    "error": f"{type(exc).__name__}: {exc}"[:300]})
            self._state_write_failed = True

    def emonio_measurement_payload(self) -> dict[str, Any]:
        """Return the latest read-only Emonio snapshot without network I/O."""
        return self.emonio_measurement.snapshot()

    def events(self, *, limit: int = 200, after_sequence: int | None = None,
               before_sequence: int | None = None,
               newest_first: bool = False) -> dict[str, Any]:
        rows = self.event_log.read(
            limit=limit, after_sequence=after_sequence,
            before_sequence=before_sequence, newest_first=newest_first)
        return {
            "contract": CONTROLLER_CONTRACT,
            "service": SERVICE_NAME,
            "service_version": VERSION,
            "shadow_only": True,
            "count": len(rows),
            "events": rows,
            "storage_bytes": self.event_log.storage_bytes(),
        }

    def run_forever(self, *, stop_event: threading.Event | None = None,
                    max_cycles: int | None = None) -> None:
        cycles = 0
        refresh_interval = self.snapshot_publication_refresh_interval_s()
        if not self.config.enabled:
            return
        if stop_event is not None and stop_event.is_set():
            return
        self.emonio_measurement.start()
        while not (stop_event is not None and stop_event.is_set()):
            if not self.config.enabled:
                return
            self.run_cycle()
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                return
            delay = self.next_loop_interval()
            if refresh_interval is None or refresh_interval >= delay:
                if stop_event is not None:
                    if stop_event.wait(delay):
                        return
                else:
                    self._sleeper(delay)
                continue
            if stop_event is not None:
                deadline = self.clock() + delay
                while not stop_event.is_set():
                    remaining = deadline - self.clock()
                    if remaining <= 0:
                        break
                    if stop_event.wait(min(remaining, refresh_interval)):
                        return
                    if self.clock() < deadline and not stop_event.is_set():
                        self.refresh_snapshot_publication()
            else:
                elapsed = 0.0
                while elapsed < delay:
                    chunk = min(refresh_interval, delay - elapsed)
                    self._sleeper(chunk)
                    elapsed += chunk
                    if elapsed < delay:
                        self.refresh_snapshot_publication()

    def close(self) -> None:
        try:
            self.emonio_measurement.close()
        except Exception:
            pass
        with self._lock:
            if self._closed:
                return
            report = self._evaluate_and_publish(
                self.clock(), _iso(self.wall_clock), source="close")
            self._persist(report, changed=True)
            self._emit("controller_stopped", "info", {
                "poll_count": self.poll_count,
                "overall_status": report.get("overall_status"),
            })
            try:
                self.execution.close()
            except Exception:
                pass
            self._closed = True
            self.client.close()
