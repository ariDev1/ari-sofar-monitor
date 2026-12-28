"""Optional automatic dual-PCU telemetry scheduler (disabled by default).

This module prepares, but does not deploy or enable, periodic PCU 1 / PCU 2
selection inside the existing exclusive local acquisition owner.  It performs
no I/O by itself: the owner supplies reads through its existing transport and
an explicitly injected dedicated selector authority performs the exact FC16
writes.  The scheduler advances at most one action per owner cycle so
essential acquisition, protection reads and autonomous EMS control retain
priority.

The selector journal is durable and written before every target/restoration
write.  Any uncertain/failed restoration leaves the obligation pending and
blocks further automatic selector writes until selector 1 and the original
PCU 1 serial identity are verified.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Mapping

from ..private_fs import write_all
from ..measurements import BlockResult
from .pcu_audit import (
    PCU_SELECTOR_AUDIT_CONTRACT,
    PcuSelectorAuditError,
    PcuSelectorAuditJournal,
)
from .pcu_investigation import (
    PCU_ELECTRICAL_ADDRESS, PCU_ELECTRICAL_COUNT,
    PCU_IDENTITY_ADDRESS, PCU_IDENTITY_COUNT,
    PCU_POPULATION_ADDRESS, PCU_POPULATION_COUNT,
    PCU_SELECTOR_ADDRESS, PCU_SELECTOR_COUNT,
    PCU_STATE_TEMPERATURE_ADDRESS, PCU_STATE_TEMPERATURE_COUNT,
    decode_pcu_electrical, decode_pcu_identity,
    decode_pcu_state_temperature,
)

PCU_DUAL_CONTRACT = "ari_sofar_pcu_dual_acquisition_v1"
PCU_DUAL_JOURNAL_CONTRACT = "ari_sofar_pcu_dual_restoration_journal_v1"
PCU_DUAL_TRIAL_SCHEMA = "ari_sofar_pcu_dual_trial_v1"
DEFAULT_PCU1_INTERVAL_S = 30.0
DEFAULT_PCU2_INTERVAL_S = 60.0
DEFAULT_ENERGY_MAX_GAP_S = 65.0
DEFAULT_MAX_CONSECUTIVE_FAILURES = 3
DEFAULT_MAX_BACKOFF_S = 300.0
DEFAULT_MAX_RESTORE_ATTEMPTS = 1
# Conservative upper estimate for one dedicated gateway FC16 selector write
# with immediate readback (Stage 2 observed 131.3 ms).  Used only by the owner
# cycle-budget gate so multiple sequential scheduler actions can share slack
# without risking an over-budget cycle.
PCU_DUAL_SELECTOR_WRITE_ESTIMATE_S = 0.160


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _utc(value).isoformat()


def _parse_ts(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return _utc(value)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return _utc(parsed)


def _read_payload(result: Any, error: BaseException | None,
                  request_started_at: datetime,
                  response_received_at: datetime,
                  latency_ms: float | None) -> dict[str, Any]:
    if error is not None:
        return {
            "outcome": "communication_error",
            "raw_words": None,
            "error": f"{type(error).__name__}: {error}",
            "error_category": getattr(error, "category", None) or
            "communication_error",
            "request_started_at": request_started_at,
            "response_received_at": response_received_at,
            "latency_ms": latency_ms,
        }
    if isinstance(result, BlockResult):
        return {
            "outcome": result.outcome,
            "raw_words": list(result.raw) if result.raw is not None else None,
            "error": result.error,
            "error_category": result.error_category,
            "request_started_at": _utc(result.request_started_at)
            if result.request_started_at else request_started_at,
            "response_received_at": _utc(result.response_received_at)
            if result.response_received_at else response_received_at,
            "latency_ms": result.latency_ms,
        }
    if isinstance(result, Mapping):
        raw = result.get("raw_words", result.get("raw"))
        outcome = result.get("outcome") or (
            "success" if raw is not None and
            result.get("request_status") in (None, "success") else
            "communication_error")
        return {
            "outcome": outcome,
            "raw_words": list(raw) if isinstance(raw, (list, tuple)) else None,
            "error": result.get("error", result.get("error_message")),
            "error_category": result.get("error_category"),
            "request_started_at": _parse_ts(result.get("request_started_at")) or
            request_started_at,
            "response_received_at": _parse_ts(result.get("response_received_at")) or
            response_received_at,
            "latency_ms": result.get("latency_ms", latency_ms),
        }
    if isinstance(result, (list, tuple)):
        return {
            "outcome": "success",
            "raw_words": [int(word) for word in result],
            "error": None, "error_category": None,
            "request_started_at": request_started_at,
            "response_received_at": response_received_at,
            "latency_ms": latency_ms,
        }
    return {
        "outcome": "invalid_response",
        "raw_words": None,
        "error": f"unsupported read result {type(result).__name__}",
        "error_category": "invalid_response",
        "request_started_at": request_started_at,
        "response_received_at": response_received_at,
        "latency_ms": latency_ms,
    }


def _write_payload(result: Any, error: BaseException | None,
                   request_started_at: datetime,
                   response_received_at: datetime,
                   latency_ms: float | None) -> dict[str, Any]:
    if error is not None:
        pre_transmission = bool(getattr(
            error, "selector_pre_transmission_refusal", False))
        serial_attempted = (
            False if pre_transmission
            else getattr(error, "serial_write_attempted", None))
        category = (getattr(error, "category", None) or
                    getattr(error, "gateway_error_category", None) or
                    ("communication_error" if isinstance(error, TimeoutError)
                     else "write_error"))
        definitely_not = bool(pre_transmission or serial_attempted is False)
        return {
            "success": False,
            "outcome": "write_failed",
            "write_acknowledged": False,
            "outcome_unknown": not definitely_not,
            "definitely_not_transmitted": definitely_not,
            "serial_write_attempted": serial_attempted,
            "raw_request_hex": getattr(error, "raw_request_hex", None),
            "raw_response_hex": getattr(error, "raw_response_hex", None),
            "readback_raw_words": None,
            "readback_match": None,
            "error": f"{type(error).__name__}: {error}",
            "error_category": category,
            "request_started_at": _iso(request_started_at),
            "response_received_at": _iso(response_received_at),
            "latency_ms": latency_ms,
        }
    if isinstance(result, Mapping):
        success = (result.get("request_status") in (None, "success") and
                   result.get("write_acknowledged") is not False and
                   result.get("outcome") not in (
                       "write_failed", "not_transmitted",
                       "unknown_execution_outcome", "readback_failed"))
        started = _parse_ts(result.get("request_started_at")) or \
            request_started_at
        received = _parse_ts(result.get("response_received_at")) or \
            response_received_at
        serial_attempted = result.get(
            "serial_transmission", result.get("physical_transmission"))
        outcome_unknown = bool(result.get(
            "outcome_unknown", not success))
        definitely_not = bool(
            not success and serial_attempted is False and not outcome_unknown)
        return {
            "success": bool(success),
            "outcome": result.get("outcome") or (
                "write_acknowledged" if success else "write_failed"),
            "write_acknowledged": bool(result.get("write_acknowledged", success)),
            "outcome_unknown": outcome_unknown,
            "definitely_not_transmitted": definitely_not,
            "serial_write_attempted": serial_attempted,
            "raw_request_hex": result.get("raw_request_hex"),
            "raw_response_hex": result.get("raw_response_hex"),
            "readback_raw_words": result.get("readback_raw_words"),
            "readback_match": result.get("readback_match"),
            "error": result.get("error_message", result.get("error")),
            "error_category": result.get("error_category"),
            "request_started_at": _iso(started),
            "response_received_at": _iso(received),
            "latency_ms": result.get("latency_ms", latency_ms),
        }
    return {
        "success": True,
        "outcome": "write_acknowledged",
        "write_acknowledged": True,
        "outcome_unknown": False,
        "definitely_not_transmitted": False,
        "serial_write_attempted": True,
        "raw_request_hex": None,
        "raw_response_hex": None,
        "readback_raw_words": None,
        "readback_match": None,
        "error": None,
        "error_category": None,
        "request_started_at": _iso(request_started_at),
        "response_received_at": _iso(response_received_at),
        "latency_ms": latency_ms,
    }


class PcuDualRestorationJournal:
    """Atomic checksummed durable selector-restoration obligation journal."""

    def __init__(self, path: str | Path,
                 wall_clock=lambda: datetime.now(timezone.utc)):
        self.path = Path(path).expanduser()
        self.wall_clock = wall_clock
        self._lock = threading.RLock()

    @staticmethod
    def _checksum(record: Mapping[str, Any]) -> str:
        payload = {key: value for key, value in record.items() if key != "sha256"}
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.path.exists():
                return None
            try:
                raw = self.path.read_text(encoding="utf-8")
                record = json.loads(raw)
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise ValueError(f"PCU dual restoration journal unreadable: {exc}") from exc
            if not isinstance(record, dict) or \
                    record.get("contract") != PCU_DUAL_JOURNAL_CONTRACT or \
                    record.get("sha256") != self._checksum(record):
                raise ValueError("PCU dual restoration journal checksum/integrity failed")
            return record

    def _save(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            body = dict(record)
            body["contract"] = PCU_DUAL_JOURNAL_CONTRACT
            body["updated_at"] = _iso(_utc(self.wall_clock()))
            body["sha256"] = self._checksum(body)
            data = json.dumps(body, indent=2, sort_keys=True) + "\n"
            tmp = self.path.with_name(self.path.name + f".tmp-{os.getpid()}")
            fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            try:
                write_all(fd, data.encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
                dir_fd = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
            return body

    def begin(self, *, transaction_id: str,
              original_identity_raw_words: list[int]) -> dict[str, Any]:
        now = _iso(_utc(self.wall_clock()))
        record = {
            "transaction_id": transaction_id,
            "status": "target_reserved",
            "restoration_required": True,
            "restoration_verified": False,
            "target_selector": 2,
            "original_selector": 1,
            "original_pcu1_identity_raw_words":
                [int(word) for word in original_identity_raw_words],
            "restore_attempts": 0,
            "max_restore_attempts": DEFAULT_MAX_RESTORE_ATTEMPTS,
            "started_at": now,
            "completed_at": None,
            "last_error": None,
        }
        return self._save(record)

    def reserve_restore(self, transaction_id: str) -> dict[str, Any]:
        with self._lock:
            record = self.load()
            if record is None or record.get("transaction_id") != transaction_id:
                raise ValueError("PCU dual journal transaction mismatch")
            attempts = int(record.get("restore_attempts") or 0)
            if attempts >= int(record.get("max_restore_attempts") or
                               DEFAULT_MAX_RESTORE_ATTEMPTS):
                raise ValueError("PCU dual journal restore attempt budget exhausted")
            record["restore_attempts"] = attempts + 1
            record["status"] = "restore_reserved"
            return self._save(record)

    def refund_restore(self, transaction_id: str,
                       reason: str | None = None) -> dict[str, Any]:
        """Refund a restore-attempt reservation proven not transmitted.

        Only a definite pre-transmission refusal may call this; uncertain or
        serial-attempted write outcomes retain the consumed attempt and follow
        the normal verification/failure path.
        """
        with self._lock:
            record = self.load()
            if record is None or record.get("transaction_id") != transaction_id:
                raise ValueError("PCU dual journal transaction mismatch")
            attempts = int(record.get("restore_attempts") or 0)
            if attempts > 0:
                record["restore_attempts"] = attempts - 1
            record["status"] = "restore_deferred"
            record["restoration_required"] = True
            record["restoration_verified"] = False
            record["last_error"] = reason
            return self._save(record)

    def complete(self, transaction_id: str, *,
                 restoration_verified: bool,
                 last_error: str | None = None) -> dict[str, Any]:
        with self._lock:
            record = self.load()
            if record is None or record.get("transaction_id") != transaction_id:
                raise ValueError("PCU dual journal transaction mismatch")
            record["status"] = ("completed" if restoration_verified
                                else "restoration_failed")
            record["restoration_required"] = not restoration_verified
            record["restoration_verified"] = bool(restoration_verified)
            record["last_error"] = last_error
            record["completed_at"] = _iso(_utc(self.wall_clock()))
            return self._save(record)

    def mark_failure(self, transaction_id: str,
                     reason: str) -> dict[str, Any]:
        with self._lock:
            record = self.load()
            if record is None or record.get("transaction_id") != transaction_id:
                raise ValueError("PCU dual journal transaction mismatch")
            record["status"] = "restoration_failed"
            record["restoration_required"] = True
            record["restoration_verified"] = False
            record["last_error"] = reason
            return self._save(record)


class PcuDualTrialLedger:
    """Durable local trial limits/counters for one bounded PCU trial."""

    def __init__(self, path: str | Path,
                 wall_clock=lambda: datetime.now(timezone.utc)):
        self.path = Path(path).expanduser()
        self.wall_clock = wall_clock
        self._lock = threading.RLock()

    @staticmethod
    def _checksum(record: Mapping[str, Any]) -> str:
        payload = {key: value for key, value in record.items()
                   if key != "sha256"}
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.path.exists():
                return None
            try:
                raw = self.path.read_text(encoding="utf-8")
                record = json.loads(raw)
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise ValueError(
                    f"PCU dual trial ledger unreadable: {exc}") from exc
            if not isinstance(record, dict) or \
                    record.get("schema") != PCU_DUAL_TRIAL_SCHEMA or \
                    record.get("sha256") != self._checksum(record):
                raise ValueError(
                    "PCU dual trial ledger checksum/integrity failed")
            return record

    def save(self, record: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            body = dict(record)
            body["schema"] = PCU_DUAL_TRIAL_SCHEMA
            body["updated_at"] = _iso(_utc(self.wall_clock()))
            body["sha256"] = self._checksum(body)
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                self.path.parent.chmod(0o700)
            except OSError:
                pass
            data = json.dumps(body, indent=2, sort_keys=True) + "\n"
            tmp = self.path.with_name(
                self.path.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
            fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            try:
                write_all(fd, data.encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
                dir_fd = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
            return body


class PcuDualScheduler:
    """One-action-per-cycle automatic PCU 1 / PCU 2 state machine."""

    def __init__(self, config, *, journal: PcuDualRestorationJournal | None = None,
                 audit_journal: PcuSelectorAuditJournal | None = None,
                 audit_event_sink=None,
                 clock=time.monotonic,
                 wall_clock=lambda: datetime.now(timezone.utc),
                 poll_interval_s: float = 1.0,
                 capture_store: Any | None = None,
                 historical_identities: Mapping[int, Any] | None = None):
        if not config.enabled:
            raise ValueError("PcuDualScheduler requires pcu_dual.enabled=true")
        self.config = config
        self.capture_store = capture_store
        self._historical_pcu_identities: dict[int, list[dict[str, Any]]] = {
            1: [], 2: [],
        }
        self._configured_historical_identities = (
            dict(historical_identities)
            if isinstance(historical_identities, Mapping) else {})
        self._last_verified_capture: dict[str, Any] | None = None
        self._capture_persistence_error: str | None = None
        self.clock = clock
        self.wall_clock = wall_clock
        self.poll_interval_s = float(poll_interval_s)
        self.journal = journal or PcuDualRestorationJournal(
            config.journal_file, wall_clock=wall_clock)
        self.audit_journal = audit_journal or PcuSelectorAuditJournal(
            Path(self.journal.path).parent / "pcu-dual-selector-audit.jsonl",
            wall_clock=wall_clock)
        self._audit_event_sink = audit_event_sink
        self._audit_error: str | None = None
        self._audit_failure_count = 0
        self._recover_verified_selector_raw: list[int] | None = None
        existing_listener = getattr(self.audit_journal, "on_entry", None)
        if callable(audit_event_sink) or callable(existing_listener):
            sink = audit_event_sink

            def _listener(entry):
                if callable(existing_listener):
                    try:
                        existing_listener(entry)
                    except Exception:
                        pass
                if callable(sink):
                    try:
                        sink(entry)
                    except Exception:
                        pass
            self.audit_journal.on_entry = _listener
        self._lock = threading.RLock()
        self._started_mono = float(clock())
        self._next_pcu1_due = 0.0
        self._next_pcu2_due = 0.0
        self._phase = "idle"
        self._step = 0
        self._step_index = 0
        self._transaction_id: str | None = None
        self._capture: dict[str, Any] = {}
        self._recovery_origin: str | None = None
        self._blocked_reason: str | None = None
        self._journal_record: dict[str, Any] | None = None
        self._restoration_required = False
        self._restoration_verified = False
        self._selector_writes_attempted = 0
        self._selector_writes_acknowledged = 0
        self._pcu1_capture_count = 0
        self._pcu2_capture_count = 0
        self._pcu1_failures_consecutive = 0
        self._pcu2_failures_consecutive = 0
        self._pcu1_failures_total = 0
        self._pcu2_failures_total = 0
        self._pcu1_identity_raw: list[int] | None = None
        self._pcu1_serial: str | None = None
        self._pcu2_identity_raw: list[int] | None = None
        self._pcu2_serial: str | None = None
        self.modules: dict[str, dict[str, Any]] = {
            "1": {
                "module": 1, "status": "unavailable", "fresh": False,
                "serial_ascii": None, "identity_raw_words": None,
                "captured_at": None, "last_success_mono": None,
                "data": None, "raw_blocks": {},
                "consecutive_failures": 0, "last_error": None,
                "capture_count": 0,
            },
            "2": {
                "module": 2, "status": "unavailable", "fresh": False,
                "serial_ascii": None, "identity_raw_words": None,
                "captured_at": None, "last_success_mono": None,
                "data": None, "raw_blocks": {},
                "consecutive_failures": 0, "last_error": None,
                "capture_count": 0,
            },
        }
        # A process/scheduler restart is a missing-sample boundary: break
        # persisted per-module energy continuity instead of integrating across
        # downtime.  The owner drains these invalid events at startup.
        self._energy_events: list[dict[str, Any]] = [
            {
                "module": module, "valid": False,
                "power_w": None,
                "captured_at": _iso(_utc(self.wall_clock())),
                "max_gap_s": self.config.energy_max_gap_s,
                "reason": "scheduler_start_continuity_reset",
            }
            for module in (1, 2)
        ]
        self._last_actions: list[dict[str, Any]] = []
        self._next_recover_due_mono = 0.0
        self._recover_read_failures = 0
        self._recover_write_failures = 0
        # Automatic startup gating: no automatic PCU action or trial clock/budget
        # consumption occurs until owner prerequisites and read-only selector /
        # PCU 1 identity probes are verified.
        self._owner_prerequisites_ready = False
        self._owner_prerequisite_blockers: list[str] = [
            "startup_prerequisites_not_evaluated"]
        self._owner_prerequisite_details: dict[str, Any] = {}
        self._startup_ready = False
        self._startup_reason = "waiting_for_prerequisites"
        self._startup_blockers: list[str] = [
            "startup_prerequisites_not_evaluated"]
        self._startup_probe_phase = "idle"
        self._startup_probe_blocks: dict[str, dict[str, Any]] = {}
        self._startup_probe_error: str | None = None
        self._next_startup_probe_due_mono = 0.0
        self._startup_verified_at: str | None = None
        self._startup_pcu1_serial: str | None = None
        self._startup_pcu1_identity_raw: list[int] | None = None
        self._startup_selector_raw: list[int] | None = None
        self._runtime_prerequisite_loss_reason: str | None = None
        self.trial: dict[str, Any] | None = None
        self.trial_ledger: PcuDualTrialLedger | None = None
        self._trial_persist_error: str | None = None
        self._load_persisted_historical_identity()
        self._load_initial_journal()
        self._init_trial()

    def _trial_bounded(self) -> bool:
        return bool(
            float(self.config.trial_duration_s or 0) > 0 or
            int(self.config.max_selector_transactions or 0) > 0 or
            int(self.config.max_selector_writes or 0) > 0)

    def _init_trial(self) -> None:
        if not self._trial_bounded():
            return
        self.trial_ledger = PcuDualTrialLedger(
            self.config.trial_state_file, wall_clock=self.wall_clock)
        try:
            record = self.trial_ledger.load()
        except ValueError as exc:
            self._blocked_reason = "trial_state_invalid"
            self.trial = {"status": "invalid", "error": str(exc)}
            return
        if record is None:
            # Do not create or start the durable trial clock until automatic
            # startup readiness has been fully verified.
            duration = float(self.config.trial_duration_s or 0)
            record = {
                "schema": PCU_DUAL_TRIAL_SCHEMA,
                "status": "pending_readiness",
                "started_at": None,
                "expires_at": None,
                "trial_duration_s": duration,
                "max_selector_transactions": int(
                    self.config.max_selector_transactions or 0),
                "max_selector_writes": int(
                    self.config.max_selector_writes or 0),
                "transactions_started": 0,
                "transactions_completed": 0,
                "physical_selector_writes": 0,
                "acknowledged_writes": 0,
                "restoration_reserved": False,
                "stopped_reason": None,
                "last_error": None,
            }
        else:
            if (float(record.get("trial_duration_s") or 0) !=
                    float(self.config.trial_duration_s or 0) or
                    int(record.get("max_selector_transactions") or 0) !=
                    int(self.config.max_selector_transactions or 0) or
                    int(record.get("max_selector_writes") or 0) !=
                    int(self.config.max_selector_writes or 0)):
                self._blocked_reason = "trial_state_mismatch"
                self.trial = dict(record)
                return
        self.trial = dict(record)

    def _trial_update(self, mutate) -> dict[str, Any] | None:
        if self.trial_ledger is None or self.trial is None:
            return None
        if self._trial_persist_error is not None:
            # Once ledger persistence has failed, keep the last durable record
            # intact and stop new trial accounting/transactions.  Mandatory
            # selector restoration/recovery is journal-driven and continues.
            return None
        if self.trial.get("status") == "pending_readiness" and \
                self.trial.get("started_at") is None:
            return None
        record = dict(self.trial)
        mutate(record)
        try:
            saved = self.trial_ledger.save(record)
        except OSError as exc:
            self._trial_persist_error = f"{type(exc).__name__}: {exc}"
            self.trial["last_error"] = self._trial_persist_error
            return None
        self.trial = saved
        return saved

    def _trial_expired_now(self) -> bool:
        if self.trial is None:
            return False
        expires = _parse_ts(self.trial.get("expires_at"))
        return bool(expires is not None and _utc(self.wall_clock()) >= expires)

    def _trial_stop_if_expired(self) -> bool:
        if self.trial is None:
            return False
        if self.trial.get("status") == "active" and self._trial_expired_now():
            self._trial_update(lambda r: r.update(
                status="expired", stopped_reason="trial_expired"))
            return True
        return self.trial.get("status") != "active"

    def _trial_can_start_new(self) -> bool:
        if self._trial_persist_error is not None:
            return False
        if self.trial is None:
            return True
        if self._trial_stop_if_expired():
            return False
        if self.trial.get("status") != "active":
            return False
        max_tx = int(self.trial.get("max_selector_transactions") or 0)
        max_writes = int(self.trial.get("max_selector_writes") or 0)
        if max_tx > 0 and int(self.trial.get("transactions_started") or 0) >= max_tx:
            self._trial_update(lambda r: r.update(
                status="completed",
                stopped_reason="max_selector_transactions_reached"))
            return False
        if max_writes > 0 and \
                int(self.trial.get("physical_selector_writes") or 0) + 2 > max_writes:
            self._trial_update(lambda r: r.update(
                status="completed",
                stopped_reason="selector_write_budget_reserved"))
            return False
        if self.trial.get("restoration_reserved"):
            return False
        return True

    def _trial_active_for_existing(self) -> bool:
        if self._trial_persist_error is not None:
            return False
        if self.trial is None:
            return True
        if self._trial_stop_if_expired():
            return False
        return self.trial.get("status") == "active"

    def _trial_can_write_target(self) -> bool:
        if self._trial_persist_error is not None:
            return False
        if self.trial is None:
            return True
        if self._trial_stop_if_expired():
            return False
        if self.trial.get("status") != "active":
            return False
        if not self.trial.get("restoration_reserved"):
            return False
        max_writes = int(self.trial.get("max_selector_writes") or 0)
        if max_writes > 0 and \
                int(self.trial.get("physical_selector_writes") or 0) + 2 > max_writes:
            return False
        return True

    def _trial_start_transaction(self) -> bool:
        if self._trial_persist_error is not None:
            return False
        if self.trial is None:
            return True
        if not self._trial_can_start_new():
            return False
        updated = self._trial_update(lambda r: r.update(
            transactions_started=int(r.get("transactions_started") or 0) + 1,
            restoration_reserved=True))
        return updated is not None

    def _trial_record_write(self, payload: Mapping[str, Any]) -> None:
        if self.trial is None or self.trial_ledger is None:
            return
        physical = bool(payload.get("success")) or \
            payload.get("serial_write_attempted") is not False
        acknowledged = bool(payload.get("success"))
        def mutate(record):
            if physical:
                record["physical_selector_writes"] = int(
                    record.get("physical_selector_writes") or 0) + 1
            if acknowledged:
                record["acknowledged_writes"] = int(
                    record.get("acknowledged_writes") or 0) + 1
            max_writes = int(record.get("max_selector_writes") or 0)
            if max_writes > 0 and \
                    int(record.get("physical_selector_writes") or 0) + 2 > max_writes:
                # No further new transaction can reserve target+restore.
                pass
        self._trial_update(mutate)

    def _trial_transaction_finished(self) -> None:
        if self.trial is None or self.trial_ledger is None:
            return
        def mutate(record):
            record["restoration_reserved"] = False
            record["transactions_completed"] = int(
                record.get("transactions_completed") or 0) + 1
            max_tx = int(record.get("max_selector_transactions") or 0)
            max_writes = int(record.get("max_selector_writes") or 0)
            if max_tx > 0 and int(record.get("transactions_started") or 0) >= max_tx:
                record["status"] = "completed"
                record["stopped_reason"] = "max_selector_transactions_reached"
            elif max_writes > 0 and \
                    int(record.get("physical_selector_writes") or 0) + 2 > max_writes:
                record["status"] = "completed"
                record["stopped_reason"] = "selector_write_budget_reserved"
        self._trial_update(mutate)

    def _trial_mark_stopped(self, reason: str) -> None:
        if self.trial is None or self.trial_ledger is None:
            return
        if self.trial.get("status") == "active":
            self._trial_update(lambda r: r.update(
                status="blocked", stopped_reason=reason, last_error=reason))

    def _trial_snapshot(self) -> dict[str, Any]:
        if self.trial is None:
            return {
                "bounded": False,
                "continuous_mode": bool(self.config.continuous_mode),
                "persistence_error": self._trial_persist_error,
            }
        record = dict(self.trial)
        return {
            "bounded": True,
            "schema": PCU_DUAL_TRIAL_SCHEMA,
            "status": record.get("status"),
            "started_at": record.get("started_at"),
            "expires_at": record.get("expires_at"),
            "trial_duration_s": record.get("trial_duration_s"),
            "max_selector_transactions": record.get(
                "max_selector_transactions"),
            "max_selector_writes": record.get("max_selector_writes"),
            "transactions_started": record.get("transactions_started", 0),
            "transactions_completed": record.get("transactions_completed", 0),
            "physical_selector_writes": record.get(
                "physical_selector_writes", 0),
            "acknowledged_writes": record.get("acknowledged_writes", 0),
            "restoration_reserved": bool(record.get("restoration_reserved")),
            "stopped_reason": record.get("stopped_reason"),
            "last_error": record.get("last_error"),
            "continuous_mode": bool(self.config.continuous_mode),
            "persistence_error": self._trial_persist_error,
        }

    # -- automatic startup gating ---------------------------------------------
    def update_owner_prerequisites(self, ready: bool, blockers: list[str],
                                   details: Mapping[str, Any] | None = None
                                   ) -> None:
        """Receive current owner prerequisites; fail closed on loss after ready."""
        with self._lock:
            self._owner_prerequisites_ready = bool(ready)
            self._owner_prerequisite_blockers = [str(item) for item in blockers]
            self._owner_prerequisite_details = dict(details or {})
            if not self._startup_ready:
                if not ready:
                    self._startup_reason = "waiting_for_prerequisites"
                    self._startup_blockers = list(
                        self._owner_prerequisite_blockers)
                    if self._startup_probe_phase != "idle":
                        self._reset_startup_probe("prerequisites_lost")
                elif self._startup_probe_error is None:
                    self._startup_blockers = []
                return
            if ready:
                return
            reasons = self._owner_prerequisite_blockers or ["prerequisites_lost"]
            self._fail_closed_for_prerequisites(
                "runtime_prerequisite_lost:" + ",".join(reasons))

    def _reset_startup_probe(self, reason: str | None = None) -> None:
        self._startup_probe_phase = "idle"
        self._startup_probe_blocks = {}
        self._startup_pcu1_identity_raw = None
        self._startup_selector_raw = None
        self._startup_pcu1_serial = None
        if reason is not None:
            self._startup_probe_error = reason
        self._next_startup_probe_due_mono = (
            float(self.clock()) + max(float(self.poll_interval_s), 1.0))

    def _startup_probe_failed(self, reason: str) -> None:
        self._startup_probe_error = reason
        self._startup_reason = "startup_probe_failed"
        self._startup_blockers = [reason]
        self._reset_startup_probe(reason)

    def _fail_closed_for_prerequisites(self, reason: str) -> None:
        if self._blocked_reason is not None:
            return
        self._startup_ready = False
        self._startup_reason = "runtime_prerequisite_lost"
        self._startup_blockers = [reason]
        if self._phase == "recover":
            # Restoration always retains priority; block new actions after it.
            self._runtime_prerequisite_loss_reason = reason
            self._trial_mark_stopped(reason)
            return
        if self._phase == "pcu2":
            if self._capture.get("target_write_attempted") is True or \
                    self._step >= 5:
                self._runtime_prerequisite_loss_reason = reason
                self._trial_mark_stopped(reason)
                self._enter_capture_restore_failure(
                    reason, allow_restore=True)
                return
            # Before any selector write: abort cleanly without selector writes.
            self._pcu2_read_failure(
                "prerequisite_lost", reason,
                {"response_received_at": _iso(_utc(self.wall_clock()))})
            self._trial_mark_stopped(reason)
            self._runtime_prerequisite_loss_reason = reason
            self._blocked_reason = reason
            self._phase = "idle"
            self._step = 0
            self._capture = {}
            return
        if self._phase == "pcu1":
            self._finish_pcu1_failure(reason)
        self._runtime_prerequisite_loss_reason = reason
        self._trial_mark_stopped(reason)
        self._blocked_reason = reason
        self._phase = "idle"
        self._step = 0
        self._capture = {}

    def _arm_after_ready(self, now_mono: float) -> bool:
        if self._blocked_reason is not None:
            return False
        if self._restoration_required or bool(
                (self._journal_record or {}).get("restoration_required")):
            self._startup_reason = "waiting_for_restoration"
            self._startup_blockers = ["pending_selector_restoration"]
            return False
        if not self._owner_prerequisites_ready:
            self._startup_reason = "waiting_for_prerequisites"
            self._startup_blockers = list(self._owner_prerequisite_blockers)
            return False
        if self._trial_bounded():
            if self.trial is None or self.trial_ledger is None:
                self._blocked_reason = "trial_state_invalid"
                return False
            if self.trial.get("status") == "pending_readiness" or \
                    self.trial.get("started_at") is None:
                now = _utc(self.wall_clock())
                duration = float(self.config.trial_duration_s or 0)
                expires = (now + timedelta(seconds=duration)
                           if duration > 0 else None)
                record = dict(self.trial)
                record.update({
                    "status": "active",
                    "started_at": _iso(now),
                    "expires_at": _iso(expires) if expires else None,
                    "updated_at": _iso(now),
                    "last_error": None,
                })
                try:
                    saved = self.trial_ledger.save(record)
                except OSError as exc:
                    self._trial_persist_error = f"{type(exc).__name__}: {exc}"
                    self.trial["last_error"] = self._trial_persist_error
                    self._startup_reason = "trial_state_persist_failed"
                    self._startup_blockers = ["trial_state_persist_failed"]
                    return False
                self.trial = saved
        self._startup_ready = True
        self._startup_reason = "ready"
        self._startup_verified_at = _iso(_utc(self.wall_clock()))
        self._startup_blockers = []
        return True

    def _next_startup_action(self, now: float) -> dict[str, Any] | None:
        if not self._owner_prerequisites_ready:
            self._startup_reason = "waiting_for_prerequisites"
            self._startup_blockers = list(self._owner_prerequisite_blockers)
            return None
        if self._restoration_required or bool(
                (self._journal_record or {}).get("restoration_required")):
            self._startup_reason = "waiting_for_restoration"
            self._startup_blockers = ["pending_selector_restoration"]
            return None
        if self._startup_probe_phase == "verified":
            self._arm_after_ready(now)
            if not self._startup_ready:
                return None
            return None
        if now < self._next_startup_probe_due_mono:
            return None
        if self._startup_probe_phase == "idle":
            self._startup_probe_phase = "selector_before"
            self._startup_probe_blocks = {}
            self._startup_probe_error = None
            self._startup_reason = "probing_selector_identity"
            self._startup_blockers = []
        if self._startup_probe_phase == "selector_before":
            return self._action(
                "startup_selector_before", "fc03_read",
                address=PCU_SELECTOR_ADDRESS, quantity=PCU_SELECTOR_COUNT)
        if self._startup_probe_phase == "identity":
            return self._action(
                "startup_identity", "fc03_read",
                address=PCU_IDENTITY_ADDRESS, quantity=PCU_IDENTITY_COUNT)
        if self._startup_probe_phase == "selector_after":
            return self._action(
                "startup_selector_after", "fc03_read",
                address=PCU_SELECTOR_ADDRESS, quantity=PCU_SELECTOR_COUNT)
        return None

    def _apply_startup_probe_read(self, action: Mapping[str, Any],
                                  payload: Mapping[str, Any],
                                  now_mono: float) -> None:
        name = str(action.get("name") or "")
        quantity = (PCU_IDENTITY_COUNT if name == "startup_identity"
                    else PCU_SELECTOR_COUNT)
        okay, reason = self._read_ok(payload, quantity)
        if not okay:
            self._startup_probe_failed(f"{name}:{reason}")
            return
        raw = list(payload["raw_words"])
        self._startup_probe_blocks[name] = {
            "raw_words": raw,
            "outcome": "success",
            "request_started_at": _iso(payload["request_started_at"]),
            "response_received_at": _iso(payload["response_received_at"]),
            "latency_ms": payload.get("latency_ms"),
        }
        if name == "startup_selector_before":
            if raw != [1]:
                self._startup_probe_failed("startup_selector_not_1")
                return
            self._startup_probe_phase = "identity"
            return
        if name == "startup_identity":
            decoded = decode_pcu_identity(raw)
            serial = decoded.get("serial_ascii")
            if decoded.get("module_id") != 1 or not isinstance(serial, str) \
                    or not serial.strip():
                self._startup_probe_failed("startup_pcu1_identity_invalid")
                return
            if self._historical_identity_conflict(1, raw, serial):
                self._startup_probe_failed(
                    "startup_pcu1_identity_conflict_historical")
                return
            self._startup_pcu1_identity_raw = raw
            self._startup_pcu1_serial = serial
            self._startup_probe_phase = "selector_after"
            return
        if name == "startup_selector_after":
            before = self._startup_probe_blocks.get(
                "startup_selector_before", {}).get("raw_words")
            if raw != [1] or raw != before:
                self._startup_probe_failed("startup_selector_mismatch")
                return
            self._startup_selector_raw = raw
            self._startup_probe_phase = "verified"
            self._startup_probe_error = None
            self._startup_reason = "prerequisites_verified_waiting_arm"
            self._startup_blockers = []
            self._next_startup_probe_due_mono = 0.0

    def startup_summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ready": bool(self._startup_ready),
                "reason": self._startup_reason,
                "blockers": list(
                    self._startup_blockers or
                    self._owner_prerequisite_blockers),
                "probe_phase": self._startup_probe_phase,
                "probe_error": self._startup_probe_error,
                "verified_at": self._startup_verified_at,
                "pcu1_serial": self._startup_pcu1_serial,
                "selector_raw": (list(self._startup_selector_raw)
                                 if self._startup_selector_raw is not None
                                 else None),
                "identity_raw_words": (
                    list(self._startup_pcu1_identity_raw)
                    if self._startup_pcu1_identity_raw is not None else None),
                "owner_prerequisites_ready": bool(
                    self._owner_prerequisites_ready),
                "owner_prerequisite_blockers": list(
                    self._owner_prerequisite_blockers),
                "prerequisites": dict(self._owner_prerequisite_details),
                "runtime_prerequisite_loss": (
                    self._runtime_prerequisite_loss_reason),
                "trial_clock_started_at": (
                    (self.trial or {}).get("started_at")
                    if isinstance(self.trial, Mapping) else None),
            }

    def _add_historical_pcu_identity(
            self, module_id: Any, serial: Any, raw_words: Any,
            source: str, *, conflict: bool = False) -> None:
        if isinstance(module_id, bool):
            return
        try:
            module = int(module_id)
        except (TypeError, ValueError):
            return
        if not 1 <= module <= 32:
            return
        raw = None
        if isinstance(raw_words, (list, tuple)) and len(raw_words) >= 2 and all(
                isinstance(word, int) and not isinstance(word, bool) and
                0 <= word <= 0xFFFF for word in raw_words):
            raw = [int(word) for word in raw_words]
        serial_text = (serial.strip() if isinstance(serial, str) and
                       serial.strip() else None)
        if raw is not None:
            decoded = decode_pcu_identity(raw)
            decoded_module = decoded.get("module_id")
            decoded_serial = decoded.get("serial_ascii")
            if decoded_module is not None and decoded_module != module:
                conflict = True
            if serial_text is None and isinstance(decoded_serial, str) and \
                    decoded_serial.strip():
                serial_text = decoded_serial.strip()
            elif isinstance(decoded_serial, str) and decoded_serial.strip() and \
                    serial_text != decoded_serial.strip():
                conflict = True
        entry = {
            "module_id": module,
            "serial_ascii": serial_text,
            "raw_words": raw,
            "source": source,
            "conflict": bool(conflict),
        }
        existing = self._historical_pcu_identities.setdefault(module, [])
        if any(item.get("serial_ascii") == entry["serial_ascii"] and
               item.get("raw_words") == entry["raw_words"] and
               item.get("conflict") == entry["conflict"]
               for item in existing):
            return
        existing.append(entry)
        if module == 1 and self._pcu1_identity_raw is None and raw is not None:
            self._pcu1_identity_raw = list(raw)
            if serial_text is not None:
                self._pcu1_serial = serial_text
        if module == 2 and self._pcu2_identity_raw is None and raw is not None:
            self._pcu2_identity_raw = list(raw)
            if serial_text is not None:
                self._pcu2_serial = serial_text

    def _historical_identity_conflict(
            self, module: int, raw: list[int], serial: str | None) -> bool:
        for entry in self._historical_pcu_identities.get(module, ()):
            if entry.get("conflict") is True:
                return True
            historical_serial = entry.get("serial_ascii")
            if isinstance(historical_serial, str) and \
                    historical_serial.strip() and isinstance(serial, str) and \
                    serial.strip() and \
                    historical_serial.strip() != serial.strip():
                return True
            historical_raw = entry.get("raw_words")
            if isinstance(historical_raw, (list, tuple)) and \
                    len(historical_raw) >= 2 and len(raw) >= 2 and \
                    list(historical_raw[1:]) != list(raw[1:]):
                return True
        return False

    def _load_persisted_historical_identity(self) -> None:
        """Prime historical serial baselines from persisted/cross-path evidence."""
        configured = getattr(self, "_configured_historical_identities", None)
        if isinstance(configured, Mapping):
            for key, entry in configured.items():
                if not isinstance(entry, Mapping):
                    continue
                self._add_historical_pcu_identity(
                    entry.get("module_id", key),
                    entry.get("serial_ascii"),
                    entry.get("raw_words"),
                    str(entry.get("source") or "configured_historical"),
                    conflict=bool(entry.get("conflict") is True))
        store = self.capture_store
        load = getattr(store, "load", None)
        if not callable(load):
            return
        try:
            stored = load()
        except Exception:
            return
        if not isinstance(stored, Mapping):
            return
        capture = (stored.get("capture")
                   if isinstance(stored.get("capture"), Mapping) else stored)
        identity = (capture.get("identity")
                    if isinstance(capture.get("identity"), Mapping) else {})
        self._add_historical_pcu_identity(
            identity.get("module_id", capture.get("module_id")),
            identity.get("serial_ascii"), identity.get("raw_words"),
            "persisted_automatic_capture")
        restoration = (capture.get("restoration")
                       if isinstance(capture.get("restoration"), Mapping)
                       else {})
        journal = (restoration.get("journal")
                   if isinstance(restoration.get("journal"), Mapping) else {})
        original_words = journal.get("original_pcu1_identity_raw_words")
        self._add_historical_pcu_identity(
            1, None, original_words,
            "persisted_automatic_restoration")

    def _load_initial_journal(self) -> None:
        try:
            record = self.journal.load()
        except ValueError as exc:
            self._blocked_reason = "restoration_journal_invalid"
            self._restoration_required = True
            self._journal_error = str(exc)
            return
        self._journal_record = record
        if not record:
            return
        self._restoration_required = bool(record.get("restoration_required"))
        self._restoration_verified = bool(record.get("restoration_verified"))
        if self._restoration_required:
            self._transaction_id = record.get("transaction_id")
            self._phase = "recover"
            self._recovery_origin = "restart"
            self._step = 0
            original = record.get("original_pcu1_identity_raw_words")
            if isinstance(original, list):
                self._pcu1_identity_raw = [int(word) for word in original]
                decoded = decode_pcu_identity(self._pcu1_identity_raw)
                self._pcu1_serial = decoded.get("serial_ascii")
                self._add_historical_pcu_identity(
                    1, decoded.get("serial_ascii"), original,
                    "restoration_journal_original")
        elif record.get("status") not in (None, "completed"):
            self._blocked_reason = "restoration_journal_unexpected_state"

    # -- fresh/backoff helpers ------------------------------------------------
    def _fresh_window_s(self, interval_s: float) -> float:
        # Same conservative 2x cadence + one poll margin used by existing PCU
        # block freshness, applied independently per module.
        return float(interval_s) * 2.0 + self.poll_interval_s

    def _backoff_delay(self, interval_s: float, failures: int) -> float:
        if failures <= 1:
            return float(interval_s)
        max_exponent = max(0, int(self.config.max_consecutive_failures) - 1)
        exponent = min(int(failures) - 1, max_exponent)
        return min(float(interval_s) * (2 ** exponent),
                   float(self.config.max_backoff_s))

    def _schedule_after_failure(self, module: int, now_mono: float) -> None:
        if module == 1:
            self._pcu1_failures_consecutive += 1
            self._pcu1_failures_total += 1
            delay = self._backoff_delay(
                self.config.pcu1_interval_s, self._pcu1_failures_consecutive)
            self._next_pcu1_due = now_mono + delay
        else:
            self._pcu2_failures_consecutive += 1
            self._pcu2_failures_total += 1
            delay = self._backoff_delay(
                self.config.pcu2_interval_s, self._pcu2_failures_consecutive)
            self._next_pcu2_due = now_mono + delay

    def _schedule_after_success(self, module: int, now_mono: float) -> None:
        # Cadence is anchored at capture start (set when capture begins), not
        # at completion, so a multi-cycle transaction does not stretch the
        # effective interval beyond the configured 30 s / 60 s cadence.
        if module == 1:
            self._pcu1_failures_consecutive = 0
        else:
            self._pcu2_failures_consecutive = 0

    def _record_module_failure(self, module: int, reason: str,
                               captured_at: datetime | None = None) -> None:
        key = str(module)
        state = self.modules[key]
        state["consecutive_failures"] = int(state["consecutive_failures"]) + 1
        state["last_error"] = reason
        state["status"] = "stale"
        state["fresh"] = False
        self._energy_events.append({
            "module": module, "valid": False, "power_w": None,
            "captured_at": _iso(captured_at or _utc(self.wall_clock())),
            "max_gap_s": self.config.energy_max_gap_s,
            "reason": reason,
        })

    def _record_module_success(self, module: int, *, identity_raw: list[int],
                               identity: Mapping[str, Any],
                               state_temperature_raw: list[int],
                               state_temperature: Mapping[str, Any],
                               electrical_raw: list[int],
                               electrical: Mapping[str, Any],
                               captured_at: datetime,
                               raw_blocks: Mapping[str, Any]) -> None:
        key = str(module)
        state = self.modules[key]
        state.update({
            "status": "live",
            "fresh": True,
            "serial_ascii": identity.get("serial_ascii"),
            "identity_raw_words": list(identity_raw),
            "captured_at": _iso(captured_at),
            "last_success_mono": float(self.clock()),
            "raw_blocks": dict(raw_blocks),
            "data": {
                "identity": dict(identity),
                "state_temperature": dict(state_temperature),
                "electrical": dict(electrical),
                "calculated_lv_vi_w": (
                    round(float(electrical["lv_voltage_v"]) *
                          float(electrical["lv_current_a"]), 4)
                    if electrical.get("lv_voltage_v") is not None and
                    electrical.get("lv_current_a") is not None else None),
            },
            "consecutive_failures": 0,
            "last_error": None,
            "capture_count": int(state["capture_count"]) + 1,
        })
        if module == 1:
            self._pcu1_identity_raw = list(identity_raw)
            self._pcu1_serial = identity.get("serial_ascii")
            self._pcu1_capture_count += 1
        else:
            self._pcu2_identity_raw = list(identity_raw)
            self._pcu2_serial = identity.get("serial_ascii")
            self._pcu2_capture_count += 1
        self._energy_events.append({
            "module": module, "valid": True,
            "power_w": electrical.get("lv_power_w"),
            "captured_at": _iso(captured_at),
            "max_gap_s": self.config.energy_max_gap_s,
            "reason": None,
        })

    # -- journal helpers ------------------------------------------------------
    def _begin_restoration_obligation(self, transaction_id: str) -> None:
        if not self._pcu1_identity_raw:
            raise ValueError("PCU 1 identity is required before selector write")
        record = self.journal.begin(
            transaction_id=transaction_id,
            original_identity_raw_words=self._pcu1_identity_raw)
        self._journal_record = record
        self._transaction_id = transaction_id
        self._restoration_required = True
        self._restoration_verified = False

    def _reserve_restore(self) -> None:
        record = self.journal.reserve_restore(self._transaction_id or "")
        self._journal_record = record
        self._restoration_required = True
        self._restoration_verified = False

    def _complete_restoration(
            self, *, verified: bool, reason: str | None = None,
            selector_raw_words: list[int] | None = None) -> None:
        if not self._transaction_id:
            return
        record = self.journal.complete(
            self._transaction_id, restoration_verified=verified,
            last_error=reason)
        self._journal_record = record
        self._restoration_required = not verified
        self._restoration_verified = verified
        if not verified:
            self._blocked_reason = "restoration_failed"
        if selector_raw_words is None:
            blocks = self._capture.get("blocks") \
                if isinstance(self._capture, Mapping) else {}
            raw = (blocks.get("selector_after_restore") or {}).get(
                "raw_words") if isinstance(blocks, Mapping) else None
            if isinstance(raw, list):
                selector_raw_words = [int(word) for word in raw]
        self._audit_restoration_result(
            verified=verified, reason=reason,
            selector_raw_words=selector_raw_words,
            stage="restoration")

    def _record_audit_failure(self, event: str | None,
                              exc: BaseException) -> None:
        self._audit_error = (
            f"{event or 'selector_audit'}: {type(exc).__name__}: {exc}")
        self._audit_failure_count += 1

    def _audit_append(self, *, require: bool = False, **fields: Any) -> dict[str, Any] | None:
        try:
            return self.audit_journal.append(**fields)
        except Exception as exc:
            self._record_audit_failure(fields.get("event"), exc)
            if require:
                error = PcuSelectorAuditError(
                    f"selector audit reservation failed: "
                    f"{type(exc).__name__}: {exc}",
                    category="selector_audit_unavailable")
                error.selector_audit_reservation_failed = True
                raise error from exc
            return None

    def _audit_restoration_result(
            self, *, verified: bool, reason: str | None = None,
            selector_raw_words: list[int] | None = None,
            stage: str = "restoration") -> None:
        transaction_id = str(
            self._transaction_id or
            (self._journal_record or {}).get("transaction_id") or "")
        event = ("selector_restoration_verified" if verified
                 else "selector_restoration_failed")
        selector_matches = True if verified else (
            False if reason and "selector_mismatch" in str(reason) else None)
        identity_matches = True if verified else (
            False if reason and "identity" in str(reason) else None)
        self._audit_append(
            source="pcu_dual",
            event=event,
            transaction_id=transaction_id,
            action="restoration_verification",
            selector=1,
            outcome="verified" if verified else (reason or "restoration_failed"),
            stage=stage,
            selector_raw_words=selector_raw_words,
            selector_matches_original=selector_matches,
            identity_matches_original=identity_matches,
            restoration_required=bool(self._restoration_required),
            restoration_verified=bool(self._restoration_verified),
            error=None if verified else reason,
            error_category=(None if verified else
                            ("restoration_failed" if reason is None
                             else str(reason))))

    def _audit_write_result(self, action: Mapping[str, Any],
                            payload: Mapping[str, Any]) -> None:
        words = list(action.get("words") or [])
        selector = (words[0] if len(words) == 1 and
                    words[0] in (1, 2) else None)
        success = bool(payload.get("success"))
        serial_attempted = payload.get("serial_write_attempted")
        outcome_unknown = bool(payload.get("outcome_unknown"))
        if serial_attempted is None and not success and not outcome_unknown:
            serial_attempted = False
        definitely = payload.get("definitely_not_transmitted")
        if definitely is None:
            definitely = bool(
                not success and serial_attempted is False and
                not outcome_unknown)
        self._audit_append(
            source="pcu_dual",
            event="selector_write_result",
            transaction_id=str(self._transaction_id or
                               action.get("request_id") or ""),
            action=action.get("name"),
            selector=selector,
            outcome=payload.get("outcome"),
            write_acknowledged=bool(
                payload.get("write_acknowledged", payload.get("success"))),
            outcome_unknown=outcome_unknown,
            definitely_not_transmitted=definitely,
            serial_write_attempted=serial_attempted,
            readback_raw_words=payload.get("readback_raw_words"),
            readback_match=payload.get("readback_match"),
            raw_request_hex=payload.get("raw_request_hex"),
            raw_response_hex=payload.get("raw_response_hex"),
            error=payload.get("error"),
            error_category=payload.get("error_category"),
            restoration_required=bool(self._restoration_required),
            restoration_verified=bool(self._restoration_verified))

    # -- action construction --------------------------------------------------
    def _action(self, name: str, operation: str, *,
                address: int | None = None, quantity: int | None = None,
                value: int | None = None) -> dict[str, Any]:
        self._step_index += 1
        action = {
            "step_index": self._step_index,
            "name": name,
            "operation": operation,
            "request_id": f"{self._transaction_id or 'pcu-dual'}-{name}-{self._step_index}",
        }
        if operation == "fc03_read":
            action["address"] = int(address or 0)
            action["quantity"] = int(quantity or 0)
        else:
            action["address"] = PCU_SELECTOR_ADDRESS
            action["quantity"] = 1
            action["function_code"] = 16
            action["words"] = [int(value if value is not None else 0)]
        return action

    def next_action(self, now_mono: float | None = None) -> dict[str, Any] | None:
        with self._lock:
            now = float(self.clock() if now_mono is None else now_mono)
            self._refresh_freshness(now)
            if self._blocked_reason is not None:
                return None
            if self._phase == "recover":
                if now < self._next_recover_due_mono:
                    return None
                return self._next_recover_action()
            if not self._startup_ready:
                action = self._next_startup_action(now)
                if action is not None:
                    return action
                if not self._startup_ready:
                    return None
            if self._phase == "pcu1":
                if self._trial_persist_error is not None:
                    self._finish_pcu1_failure("trial_state_persist_failed")
                    return None
                if self.trial is not None and self._trial_stop_if_expired():
                    self._finish_pcu1_failure("trial_expired")
                    return None
                return self._next_pcu1_action()
            if self._phase == "pcu2":
                if self._step < 4 and self.trial is not None and \
                        not self._trial_active_for_existing():
                    # Expiry/limit before any selector write: abort cleanly
                    # without touching the selector.
                    self._pcu2_read_failure(
                        "select_pcu2",
                        self.trial.get("stopped_reason") or "trial_expired",
                        {"response_received_at": _iso(_utc(self.wall_clock()))})
                    return None
                if self._step == 4 and \
                        not self._owner_prerequisites_ready:
                    reason = "runtime_prerequisite_lost:" + ",".join(
                        self._owner_prerequisite_blockers or
                        ["prerequisites_lost"])
                    self._fail_closed_for_prerequisites(reason)
                    return None
                if self._step == 4 and not self._trial_can_write_target():
                    self._pcu2_read_failure(
                        "select_pcu2",
                        (self._trial_persist_error and
                         "trial_state_persist_failed") or
                        (self.trial.get("stopped_reason")
                         if self.trial else "trial_limit"),
                        {"response_received_at": _iso(_utc(self.wall_clock()))})
                    return None
                return self._next_pcu2_action()
            if not self._trial_can_start_new():
                return None
            pcu1_due = now >= self._next_pcu1_due
            pcu2_due = now >= self._next_pcu2_due
            if pcu2_due and not self._pcu1_identity_raw:
                pcu1_due = True
                pcu2_due = False
            if pcu1_due and pcu2_due:
                if self._next_pcu1_due <= self._next_pcu2_due:
                    pcu2_due = False
                else:
                    pcu1_due = False
            if pcu1_due:
                self._transaction_id = (
                    f"pcu-dual-{int(time.time() * 1000)}-{id(self) & 0xffff:x}")
                self._next_pcu1_due = now + self.config.pcu1_interval_s
                self._phase = "pcu1"
                self._step = 0
                self._capture = {
                    "started_mono": now,
                    "started_at": _utc(self.wall_clock()),
                    "blocks": {},
                    "values": {},
                    "errors": [],
                }
                return self._next_pcu1_action()
            if pcu2_due:
                if not self._trial_start_transaction():
                    return None
                self._transaction_id = (
                    f"pcu-dual-{int(time.time() * 1000)}-{id(self) & 0xffff:x}")
                self._next_pcu2_due = now + self.config.pcu2_interval_s
                self._phase = "pcu2"
                self._step = 0
                self._capture = {
                    "started_mono": now,
                    "started_at": _utc(self.wall_clock()),
                    "blocks": {},
                    "values": {},
                    "errors": [],
                    "target_write_attempted": False,
                    "target_write_ok": False,
                    "restoration_path": False,
                }
                return self._next_pcu2_action()
            return None

    def _next_pcu1_action(self) -> dict[str, Any]:
        if self._step == 0:
            return self._action("selector_before", "fc03_read",
                                address=PCU_SELECTOR_ADDRESS,
                                quantity=PCU_SELECTOR_COUNT)
        if self._step == 1:
            return self._action("population", "fc03_read",
                                address=PCU_POPULATION_ADDRESS,
                                quantity=PCU_POPULATION_COUNT)
        if self._step == 2:
            return self._action("identity", "fc03_read",
                                address=PCU_IDENTITY_ADDRESS,
                                quantity=PCU_IDENTITY_COUNT)
        if self._step == 3:
            return self._action("state_temperature", "fc03_read",
                                address=PCU_STATE_TEMPERATURE_ADDRESS,
                                quantity=PCU_STATE_TEMPERATURE_COUNT)
        if self._step == 4:
            return self._action("electrical", "fc03_read",
                                address=PCU_ELECTRICAL_ADDRESS,
                                quantity=PCU_ELECTRICAL_COUNT)
        if self._step == 5:
            return self._action("selector_after", "fc03_read",
                                address=PCU_SELECTOR_ADDRESS,
                                quantity=PCU_SELECTOR_COUNT)
        self._finish_pcu1_failure("pcu1_action_exhausted")
        return None

    def _next_pcu2_action(self) -> dict[str, Any]:
        if self._step == 0:
            return self._action("selector_before", "fc03_read",
                                address=PCU_SELECTOR_ADDRESS,
                                quantity=PCU_SELECTOR_COUNT)
        if self._step == 1:
            return self._action("population", "fc03_read",
                                address=PCU_POPULATION_ADDRESS,
                                quantity=PCU_POPULATION_COUNT)
        if self._step == 2:
            return self._action("identity_original", "fc03_read",
                                address=PCU_IDENTITY_ADDRESS,
                                quantity=PCU_IDENTITY_COUNT)
        if self._step == 3:
            return self._action("selector_before_write", "fc03_read",
                                address=PCU_SELECTOR_ADDRESS,
                                quantity=PCU_SELECTOR_COUNT)
        if self._step == 4:
            return self._action("select_pcu2", "fc16_write", value=2)
        if self._step == 5:
            return self._action("selector_after_select", "fc03_read",
                                address=PCU_SELECTOR_ADDRESS,
                                quantity=PCU_SELECTOR_COUNT)
        if self._step == 6:
            return self._action("identity_pcu2", "fc03_read",
                                address=PCU_IDENTITY_ADDRESS,
                                quantity=PCU_IDENTITY_COUNT)
        if self._step == 7:
            return self._action("state_temperature_pcu2", "fc03_read",
                                address=PCU_STATE_TEMPERATURE_ADDRESS,
                                quantity=PCU_STATE_TEMPERATURE_COUNT)
        if self._step == 8:
            return self._action("electrical_pcu2", "fc03_read",
                                address=PCU_ELECTRICAL_ADDRESS,
                                quantity=PCU_ELECTRICAL_COUNT)
        if self._step == 9:
            return self._action("selector_before_restore", "fc03_read",
                                address=PCU_SELECTOR_ADDRESS,
                                quantity=PCU_SELECTOR_COUNT)
        if self._step == 10:
            return self._action("restore_pcu1", "fc16_write", value=1)
        if self._step == 11:
            return self._action("selector_after_restore", "fc03_read",
                                address=PCU_SELECTOR_ADDRESS,
                                quantity=PCU_SELECTOR_COUNT)
        if self._step == 12:
            return self._action("identity_after_restore", "fc03_read",
                                address=PCU_IDENTITY_ADDRESS,
                                quantity=PCU_IDENTITY_COUNT)
        self._fail_pcu2_and_restore("pcu2_action_exhausted")
        return None

    def _next_recover_action(self) -> dict[str, Any]:
        if self._step == 0:
            return self._action("recover_selector", "fc03_read",
                                address=PCU_SELECTOR_ADDRESS,
                                quantity=PCU_SELECTOR_COUNT)
        if self._step == 1:
            return self._action("recover_restore_write", "fc16_write", value=1)
        if self._step == 2:
            return self._action("recover_selector_after_restore", "fc03_read",
                                address=PCU_SELECTOR_ADDRESS,
                                quantity=PCU_SELECTOR_COUNT)
        if self._step == 3:
            return self._action("recover_identity_after_restore", "fc03_read",
                                address=PCU_IDENTITY_ADDRESS,
                                quantity=PCU_IDENTITY_COUNT)
        if self._step == 4:
            return self._action("recover_identity", "fc03_read",
                                address=PCU_IDENTITY_ADDRESS,
                                quantity=PCU_IDENTITY_COUNT)
        self._blocked_reason = "restoration_failed"
        self._restoration_required = True
        self._audit_restoration_result(
            verified=False, reason="restoration_recovery_actions_exhausted",
            stage="recover_actions_exhausted")
        return None

    def prepare_action(self, action: Mapping[str, Any]) -> None:
        """Persist the durable obligation immediately before selector writes."""
        with self._lock:
            if action.get("operation") != "fc16_write":
                return
            words = list(action.get("words") or [])
            if len(words) != 1 or words[0] not in (1, 2):
                raise ValueError("automatic PCU selector write must be 1 or 2")
            name = action.get("name")
            if name == "select_pcu2":
                if not self._owner_prerequisites_ready:
                    raise ValueError(
                        "owner/EMS prerequisites not confirmed immediately "
                        "before selector target write")
                if self._trial_persist_error is not None:
                    raise ValueError(
                        "trial state persistence failed; new selector "
                        "transactions are stopped")
                if not self._trial_can_write_target():
                    raise ValueError(
                        "bounded trial cannot reserve target+restoration writes")
                self._begin_restoration_obligation(str(self._transaction_id))
                try:
                    self._audit_append(
                        require=True,
                        source="pcu_dual",
                        event="selector_write_reserved",
                        transaction_id=str(self._transaction_id or ""),
                        action=name,
                        selector=words[0],
                        outcome="reserved_before_transmission",
                        restoration_required=True,
                        restoration_verified=False)
                except Exception:
                    # Never transmit an unaudited new target write.  Transition
                    # to the read-only restoration verification path so any
                    # pending restoration obligation remains runnable.
                    self._capture["fail_reason"] = (
                        "selector_audit_reservation_failed")
                    self._capture["restore_allowed"] = False
                    self._capture[
                        "target_write_definite_pre_transmission_refusal"] = True
                    self._capture["target_write_uncertain"] = False
                    self._enter_capture_restore_failure(
                        "selector_audit_reservation_failed",
                        allow_restore=False)
                    raise
            elif name in ("restore_pcu1", "recover_restore_write"):
                self._reserve_restore()
                # Audit append failure must never suppress mandatory
                # selector restoration; the write proceeds and the failure is
                # exposed on the scheduler audit status.
                self._audit_append(
                    source="pcu_dual",
                    event="selector_write_reserved",
                    transaction_id=str(self._transaction_id or ""),
                    action=name,
                    selector=words[0],
                    outcome="reserved_before_transmission",
                    restoration_required=True,
                    restoration_verified=False)
            else:
                raise ValueError(f"unexpected automatic selector action {name!r}")

    # -- result application ---------------------------------------------------
    def apply_result(self, action: Mapping[str, Any], *, result: Any = None,
                     error: BaseException | None = None,
                     request_started_at: datetime | None = None,
                     response_received_at: datetime | None = None,
                     latency_ms: float | None = None) -> None:
        with self._lock:
            now_mono = float(self.clock())
            wall = _utc(self.wall_clock())
            req_at = _utc(request_started_at or wall)
            resp_at = _utc(response_received_at or wall)
            if action.get("operation") == "fc03_read":
                payload = _read_payload(result, error, req_at, resp_at, latency_ms)
                self._apply_read(action, payload, now_mono)
            else:
                payload = _write_payload(result, error, req_at, resp_at, latency_ms)
                self._apply_write(action, payload, now_mono)
                self._audit_write_result(action, payload)
            self._last_actions.append({
                "name": action.get("name"),
                "operation": action.get("operation"),
                "request_id": action.get("request_id"),
                "request_started_at": _iso(req_at),
                "response_received_at": _iso(resp_at),
                "outcome": payload.get("outcome"),
                "error": payload.get("error"),
                "raw_words": payload.get("raw_words"),
            })
            self._last_actions = self._last_actions[-40:]
            self._refresh_freshness(now_mono)

    def _read_ok(self, payload: Mapping[str, Any], quantity: int) -> tuple[bool, str | None]:
        raw = payload.get("raw_words")
        if payload.get("outcome") != "success":
            return False, str(payload.get("error_category") or
                              payload.get("error") or "communication_error")
        if not isinstance(raw, list) or len(raw) != quantity:
            return False, "invalid_response_length"
        return True, None

    def _apply_read(self, action: Mapping[str, Any], payload: dict[str, Any],
                    now_mono: float) -> None:
        name = action.get("name")
        if self._startup_probe_phase not in ("idle", "verified"):
            self._apply_startup_probe_read(action, payload, now_mono)
            return
        if self._phase == "pcu1":
            if not self._apply_pcu1_read(name, payload, now_mono):
                return
            return
        if self._phase == "pcu2":
            if not self._apply_pcu2_read(name, payload, now_mono):
                return
            return
        if self._phase == "recover":
            self._apply_recover_read(name, payload, now_mono)

    def _apply_pcu1_read(self, name: str, payload: dict[str, Any],
                         now_mono: float) -> bool:
        quantity = {
            "selector_before": PCU_SELECTOR_COUNT,
            "population": PCU_POPULATION_COUNT,
            "identity": PCU_IDENTITY_COUNT,
            "state_temperature": PCU_STATE_TEMPERATURE_COUNT,
            "electrical": PCU_ELECTRICAL_COUNT,
            "selector_after": PCU_SELECTOR_COUNT,
        }.get(name)
        okay, reason = self._read_ok(payload, int(quantity or 0))
        if not okay:
            self._finish_pcu1_failure(f"{name}:{reason}", payload)
            return False
        raw = list(payload["raw_words"])
        self._capture["blocks"][name] = {
            "raw_words": raw,
            "request_started_at": _iso(payload["request_started_at"]),
            "response_received_at": _iso(payload["response_received_at"]),
            "latency_ms": payload.get("latency_ms"),
            "outcome": "success",
        }
        if name == "selector_before":
            if raw != [1]:
                self._finish_pcu1_failure("selector_mismatch", payload)
                return False
        elif name == "population":
            if raw[0] < 2:
                self._finish_pcu1_failure("population_insufficient", payload)
                return False
        elif name == "identity":
            identity = decode_pcu_identity(raw)
            serial = identity.get("serial_ascii")
            if identity.get("module_id") != 1 or not serial:
                self._finish_pcu1_failure("identity_mismatch", payload)
                return False
            if self._historical_identity_conflict(1, raw, serial) or (
                    self._pcu1_identity_raw is not None and
                    raw != self._pcu1_identity_raw and
                    raw[1:] != self._pcu1_identity_raw[1:]):
                self._finish_pcu1_failure("pcu1_serial_changed", payload)
                return False
            self._capture["values"]["identity"] = identity
        elif name == "state_temperature":
            self._capture["values"]["state_temperature"] = \
                decode_pcu_state_temperature(raw)
        elif name == "electrical":
            self._capture["values"]["electrical"] = decode_pcu_electrical(raw)
        self._step += 1
        if name != "selector_after":
            return True
        if self._capture["blocks"]["selector_before"]["raw_words"] != raw:
            self._finish_pcu1_failure("selector_mismatch", payload)
            return False
        captured_at = _parse_ts(
            self._capture["blocks"]["electrical"]["response_received_at"]) or \
            _utc(self.wall_clock())
        self._record_module_success(
            1,
            identity_raw=self._capture["blocks"]["identity"]["raw_words"],
            identity=self._capture["values"]["identity"],
            state_temperature_raw=self._capture["blocks"]["state_temperature"]["raw_words"],
            state_temperature=self._capture["values"]["state_temperature"],
            electrical_raw=self._capture["blocks"]["electrical"]["raw_words"],
            electrical=self._capture["values"]["electrical"],
            captured_at=captured_at,
            raw_blocks=self._capture["blocks"])
        self._schedule_after_success(1, now_mono)
        self._phase = "idle"
        self._step = 0
        self._capture = {}
        return True

    def _finish_pcu1_failure(self, reason: str,
                             payload: Mapping[str, Any] | None = None) -> None:
        captured = None
        if payload:
            captured = _parse_ts(payload.get("response_received_at"))
        self._record_module_failure(1, reason, captured)
        self._schedule_after_failure(1, float(self.clock()))
        self._phase = "idle"
        self._step = 0
        self._capture = {}

    def _apply_pcu2_read(self, name: str, payload: dict[str, Any],
                         now_mono: float) -> bool:
        quantity = {
            "selector_before": PCU_SELECTOR_COUNT,
            "population": PCU_POPULATION_COUNT,
            "identity_original": PCU_IDENTITY_COUNT,
            "selector_before_write": PCU_SELECTOR_COUNT,
            "selector_after_select": PCU_SELECTOR_COUNT,
            "identity_pcu2": PCU_IDENTITY_COUNT,
            "state_temperature_pcu2": PCU_STATE_TEMPERATURE_COUNT,
            "electrical_pcu2": PCU_ELECTRICAL_COUNT,
            "selector_before_restore": PCU_SELECTOR_COUNT,
            "selector_after_restore": PCU_SELECTOR_COUNT,
            "identity_after_restore": PCU_IDENTITY_COUNT,
        }.get(name)
        okay, reason = self._read_ok(payload, int(quantity or 0))
        if not okay:
            self._pcu2_read_failure(name, str(reason), payload)
            return False
        raw = list(payload["raw_words"])
        self._capture["blocks"][name] = {
            "raw_words": raw,
            "request_started_at": _iso(payload["request_started_at"]),
            "response_received_at": _iso(payload["response_received_at"]),
            "latency_ms": payload.get("latency_ms"),
            "outcome": "success",
        }
        if name in ("selector_before", "selector_before_write"):
            if raw != [1]:
                self._pcu2_read_failure(name, "selector_mismatch", payload)
                return False
        elif name == "selector_after_select":
            if raw != [2]:
                self._enter_capture_restore_failure("selector_mismatch")
                return False
        elif name == "selector_before_restore":
            if raw != [2]:
                self._enter_capture_restore_failure("selector_mismatch")
                return False
        elif name == "population":
            if raw[0] < 2:
                self._pcu2_read_failure(name, "population_insufficient", payload)
                return False
        elif name in ("identity_original", "identity_after_restore"):
            identity = decode_pcu_identity(raw)
            serial = identity.get("serial_ascii")
            if identity.get("module_id") != 1 or not serial:
                if name == "identity_after_restore":
                    self._restore_verification_failed("pcu1_identity_mismatch")
                else:
                    self._pcu2_read_failure(name, "identity_mismatch", payload)
                return False
            expected = self._capture.get("original_identity_raw") or \
                self._pcu1_identity_raw
            if self._historical_identity_conflict(1, raw, serial) or (
                    expected is not None and raw[1:] != expected[1:]):
                if name == "identity_after_restore":
                    self._restore_verification_failed("pcu1_serial_changed")
                else:
                    self._pcu2_read_failure(name, "pcu1_serial_changed", payload)
                return False
            if name == "identity_original":
                self._capture["original_identity_raw"] = raw
                self._capture["values"]["identity_original"] = identity
            else:
                self._complete_pcu2_restore(payload)
                return True
        elif name == "selector_after_restore":
            if raw != [1]:
                self._restore_verification_failed("selector_mismatch")
                return False
        elif name == "identity_pcu2":
            identity = decode_pcu_identity(raw)
            serial = identity.get("serial_ascii")
            if self._capture.get("original_identity_raw") is not None and \
                    raw == self._capture["original_identity_raw"]:
                self._enter_capture_restore_failure("pcu2_identity_stale_buffer")
                return False
            if identity.get("module_id") != 2 or not serial:
                self._enter_capture_restore_failure("pcu2_identity_mismatch")
                return False
            if serial == self._pcu1_serial:
                self._enter_capture_restore_failure("pcu2_serial_matches_pcu1")
                return False
            if self._historical_identity_conflict(2, raw, serial) or (
                    self._pcu2_identity_raw is not None and
                    raw[1:] != self._pcu2_identity_raw[1:]):
                self._enter_capture_restore_failure("pcu2_serial_changed")
                return False
            self._capture["values"]["identity_pcu2"] = identity
        elif name == "state_temperature_pcu2":
            self._capture["values"]["state_temperature_pcu2"] = \
                decode_pcu_state_temperature(raw)
        elif name == "electrical_pcu2":
            self._capture["values"]["electrical_pcu2"] = decode_pcu_electrical(raw)
        self._step += 1
        return True

    def _pcu2_read_failure(self, name: str, reason: str,
                           payload: Mapping[str, Any]) -> None:
        if self._capture.get("target_write_attempted"):
            self._enter_capture_restore_failure(f"{name}:{reason}")
            return
        self._record_module_failure(
            2, f"{name}:{reason}", _parse_ts(payload.get("response_received_at")))
        self._schedule_after_failure(2, float(self.clock()))
        self._phase = "idle"
        self._step = 0
        self._capture = {}
        self._trial_transaction_finished()

    def _apply_write(self, action: Mapping[str, Any], payload: dict[str, Any],
                     now_mono: float) -> None:
        name = action.get("name")
        if not payload.get("definitely_not_transmitted"):
            self._selector_writes_attempted += 1
            if payload.get("success"):
                self._selector_writes_acknowledged += 1
            self._trial_record_write(payload)
        if self._phase == "pcu2":
            if name == "select_pcu2":
                self._capture["target_write_attempted"] = True
                self._capture["target_write_ok"] = bool(payload.get("success"))
                self._capture["target_write"] = payload
                if not payload.get("success"):
                    # Distinguish a definite pre-transmission refusal from an
                    # attempted/uncertain write after possible transmission.
                    # Recovery always fresh-reads selector: [1] verifies the
                    # original identity read-only; [2] permits the single
                    # reserved bounded restore write.  Target select is never
                    # retried.
                    definite_pre_tx = bool(
                        payload.get("serial_write_attempted") is False and
                        payload.get("outcome_unknown") is False)
                    self._capture["target_write_definite_pre_transmission_refusal"] = \
                        definite_pre_tx
                    self._capture["target_write_uncertain"] = not definite_pre_tx
                    self._enter_capture_restore_failure(
                        f"target_write:{payload.get('error_category') or payload.get('outcome')}",
                        allow_restore=not definite_pre_tx)
                    return
                self._capture["target_write_definite_pre_transmission_refusal"] = False
                self._capture["target_write_uncertain"] = False
                self._step += 1
                return
            if name == "restore_pcu1":
                self._capture["restore_write"] = payload
                if not payload.get("success") and \
                        payload.get("serial_write_attempted") is False:
                    self._defer_pre_transmission_restore(
                        payload, now_mono,
                        origin="capture_failure")
                    return
                self._step += 1
                return
        if self._phase == "recover" and name == "recover_restore_write":
            self._capture["restore_write"] = payload
            if not payload.get("success") and \
                    payload.get("serial_write_attempted") is False:
                self._defer_pre_transmission_restore(
                    payload, now_mono,
                    origin=self._recovery_origin or "restart")
                return
            self._step += 1
            return

    def _defer_pre_transmission_restore(
            self, payload: Mapping[str, Any], now_mono: float, *,
            origin: str) -> None:
        """Keep restoration pending and retry later after a pre-TX refusal.

        No serial write was attempted (ownership/lease/connection refusal), so
        the reserved restore attempt is refunded; the durable journal stays
        pending and no ownership bypass is attempted.
        """
        reason = (f"restore_pre_transmission_refused:"
                  f"{payload.get('error_category') or payload.get('outcome')}")
        try:
            record = self.journal.refund_restore(
                self._transaction_id or "", reason=reason)
            self._journal_record = record
        except Exception:
            self._blocked_reason = "restoration_journal_refund_failed"
            self._restoration_required = True
            return
        self._restoration_required = True
        self._restoration_verified = False
        self._recover_write_failures += 1
        max_failures = max(1, int(self.config.max_consecutive_failures))
        exponent = min(self._recover_write_failures - 1, max_failures - 1)
        # Restoration is higher priority than the normal PCU 2 cadence: a
        # pre-transmission refusal retries quickly with bounded exponential
        # backoff so selector 1 is restored promptly after ownership returns.
        base_delay = min(5.0, float(self.config.pcu2_interval_s))
        delay = min(base_delay * (2 ** exponent),
                    float(self.config.max_backoff_s))
        self._next_recover_due_mono = now_mono + delay
        self._recovery_origin = origin
        self._phase = "recover"
        self._step = 0

    def _enter_capture_restore_failure(self, reason: str,
                                       allow_restore: bool = True) -> None:
        self._capture.setdefault("errors", []).append(reason)
        self._capture["restoration_path"] = True
        self._capture["restore_allowed"] = bool(allow_restore)
        self._capture["fail_reason"] = reason
        # If target write was not acknowledged/uncertain, verify selector first
        # instead of writing unnecessarily; recover phase handles read-only
        # verification and clears if selector 1 + original identity match.
        self._recovery_origin = "capture_failure"
        self._phase = "recover"
        self._step = 0
        self._next_recover_due_mono = 0.0
        self._recover_read_failures = 0
        self._recover_write_failures = 0
        self._transaction_id = self._transaction_id

    def _restore_verification_failed(self, reason: str) -> None:
        self._capture.setdefault("errors", []).append(reason)
        self._complete_restoration(verified=False, reason=reason)
        self._record_module_failure(2, reason)
        self._schedule_after_failure(2, float(self.clock()))
        self._phase = "idle"
        self._step = 0
        self._capture = {}
        self._trial_mark_stopped("restoration_failed")

    def _persist_verified_capture(self, blocks: Mapping[str, Any]) -> None:
        """Best-effort durable preservation of the latest verified PCU 2 capture.

        Persistence/validation failure is reported explicitly and never
        crashes acquisition or suppresses the already verified restoration.
        The previous persisted capture remains intact on failure.
        """
        if self.capture_store is None:
            return
        journal = self._journal_record or {}
        capture = {
            "module": 2,
            "selector": 2,
            "transaction_id": self._transaction_id,
            "capture_order": [1, 2, 3],
            "captured_at": blocks["electrical_pcu2"].get("response_received_at"),
            "identity": blocks["identity_pcu2"],
            "state_temperature": blocks["state_temperature_pcu2"],
            "electrical": blocks["electrical_pcu2"],
            "restoration": {
                "journal": {
                    "status": journal.get("status"),
                    "transaction_id": journal.get("transaction_id"),
                    "restoration_required": journal.get("restoration_required"),
                    "restoration_verified": journal.get("restoration_verified"),
                    "original_selector": journal.get("original_selector"),
                    "target_selector": journal.get("target_selector"),
                    "original_pcu1_identity_raw_words": journal.get(
                        "original_pcu1_identity_raw_words"),
                    "restore_attempts": journal.get("restore_attempts"),
                    "completed_at": journal.get("completed_at"),
                },
                "selector_after_select_raw_words": list(
                    (blocks.get("selector_after_select") or {}).get("raw_words") or []),
                "selector_before_restore_raw_words": list(
                    (blocks.get("selector_before_restore") or {}).get("raw_words") or []),
                "selector_after_restore_raw_words": list(
                    (blocks.get("selector_after_restore") or {}).get("raw_words") or []),
                "identity_after_restore_raw_words": list(
                    (blocks.get("identity_after_restore") or {}).get("raw_words") or []),
                "select_write": self._capture.get("target_write"),
                "restore_write": self._capture.get("restore_write"),
            },
        }
        try:
            compact = self.capture_store.save_capture(capture)
        except Exception as exc:
            # Preserve any previously saved valid capture; expose explicit error.
            self._capture_persistence_error = f"{type(exc).__name__}: {exc}"
            return
        self._last_verified_capture = compact
        self._capture_persistence_error = None

    @property
    def last_verified_capture(self) -> dict[str, Any] | None:
        with self._lock:
            return (dict(self._last_verified_capture)
                    if isinstance(self._last_verified_capture, Mapping)
                    else None)

    @property
    def capture_persistence_error(self) -> str | None:
        with self._lock:
            return self._capture_persistence_error

    def _complete_pcu2_restore(self, payload: Mapping[str, Any]) -> None:
        captured_at = _parse_ts(
            self._capture.get("blocks", {}).get(
                "electrical_pcu2", {}).get("response_received_at")) or \
            _utc(self.wall_clock())
        forward_ok = (
            not self._capture.get("restoration_path") and
            self._capture.get("values", {}).get("identity_pcu2") is not None and
            self._capture["values"].get("state_temperature_pcu2") is not None and
            self._capture["values"].get("electrical_pcu2") is not None)
        raw_selector_after_restore = None
        blocks_capture = self._capture.get("blocks") \
            if isinstance(self._capture, Mapping) else {}
        if isinstance(blocks_capture, Mapping):
            raw = (blocks_capture.get("selector_after_restore") or {}).get(
                "raw_words")
            if isinstance(raw, list):
                raw_selector_after_restore = [int(word) for word in raw]
        self._complete_restoration(
            verified=True, selector_raw_words=raw_selector_after_restore)
        if forward_ok:
            blocks = self._capture["blocks"]
            self._record_module_success(
                2,
                identity_raw=blocks["identity_pcu2"]["raw_words"],
                identity=self._capture["values"]["identity_pcu2"],
                state_temperature_raw=blocks["state_temperature_pcu2"]["raw_words"],
                state_temperature=self._capture["values"]["state_temperature_pcu2"],
                electrical_raw=blocks["electrical_pcu2"]["raw_words"],
                electrical=self._capture["values"]["electrical_pcu2"],
                captured_at=captured_at,
                raw_blocks={
                    "identity": blocks["identity_pcu2"],
                    "state_temperature": blocks["state_temperature_pcu2"],
                    "electrical": blocks["electrical_pcu2"],
                    "selector_before": blocks.get("selector_before"),
                    "selector_after_select": blocks.get("selector_after_select"),
                    "selector_after_restore": blocks.get("selector_after_restore"),
                    "identity_after_restore": blocks.get("identity_after_restore"),
                    "target_write": self._capture.get("target_write"),
                    "restore_write": self._capture.get("restore_write"),
                })
            self._persist_verified_capture(blocks)
            self._schedule_after_success(2, float(self.clock()))
            self._phase = "idle"
            self._step = 0
            self._capture = {}
            self._trial_transaction_finished()
            return
        reason = self._capture.get("fail_reason") or "pcu2_capture_failed"
        self._record_module_failure(2, reason)
        self._schedule_after_failure(2, float(self.clock()))
        self._phase = "idle"
        self._step = 0
        self._capture = {}
        self._trial_transaction_finished()

    def _apply_recover_read(self, name: str, payload: dict[str, Any],
                            now_mono: float) -> None:
        quantity = {
            "recover_selector": PCU_SELECTOR_COUNT,
            "recover_selector_after_restore": PCU_SELECTOR_COUNT,
            "recover_identity": PCU_IDENTITY_COUNT,
            "recover_identity_after_restore": PCU_IDENTITY_COUNT,
        }.get(name)
        okay, reason = self._read_ok(payload, int(quantity or 0))
        if not okay:
            self._recover_read_failures += 1
            delay = self._backoff_delay(
                max(1.0, min(self.config.pcu1_interval_s,
                             self.config.pcu2_interval_s)),
                self._recover_read_failures)
            self._next_recover_due_mono = now_mono + delay
            return
        self._recover_read_failures = 0
        self._next_recover_due_mono = 0.0
        raw = list(payload["raw_words"])
        expected_identity = (self._journal_record or {}).get(
            "original_pcu1_identity_raw_words") or self._pcu1_identity_raw
        if name == "recover_selector":
            if raw == [1]:
                self._step = 4
            else:
                attempts = int((self._journal_record or {}).get(
                    "restore_attempts") or 0)
                max_attempts = int((self._journal_record or {}).get(
                    "max_restore_attempts") or DEFAULT_MAX_RESTORE_ATTEMPTS)
                if raw != [2]:
                    # Unexpected selector state (not original 1, not the
                    # bounded target 2) requires operator review.
                    self._blocked_reason = "selector_mismatch_requires_operator"
                    self._restoration_required = True
                    self._audit_restoration_result(
                        verified=False,
                        reason="selector_mismatch_requires_operator",
                        selector_raw_words=raw, stage="recover_selector")
                    return
                if self._recovery_origin == "capture_failure" and \
                        self._capture.get("restore_allowed") is False and \
                        self._capture.get("target_write_ok") is not True:
                    # Definite pre-transmission target refusal followed by an
                    # unexpected selector 2 state: fail closed rather than
                    # writing; only an attempted/uncertain target write may
                    # consume the reserved restoration write.
                    self._blocked_reason = "selector_mismatch_requires_operator"
                    self._restoration_required = True
                    self._audit_restoration_result(
                        verified=False,
                        reason="selector_mismatch_requires_operator",
                        selector_raw_words=raw, stage="recover_selector")
                    return
                if attempts >= max_attempts:
                    self._blocked_reason = "restore_attempt_budget_exhausted"
                    self._restoration_required = True
                    self._audit_restoration_result(
                        verified=False,
                        reason="restore_attempt_budget_exhausted",
                        selector_raw_words=raw, stage="recover_selector")
                    return
                self._step = 1
            return
        if name == "recover_selector_after_restore":
            if raw == [1]:
                self._recover_verified_selector_raw = list(raw)
                self._step = 3
            else:
                self._blocked_reason = "restoration_selector_mismatch"
                self._restoration_required = True
                self._audit_restoration_result(
                    verified=False, reason="restoration_selector_mismatch",
                    selector_raw_words=raw, stage="recover_selector_after_restore")
            return
        if name in ("recover_identity", "recover_identity_after_restore"):
            identity = decode_pcu_identity(raw)
            if not expected_identity or raw[1:] != list(expected_identity)[1:]:
                self._blocked_reason = "restoration_identity_mismatch"
                self._restoration_required = True
                self._audit_restoration_result(
                    verified=False, reason="restoration_identity_mismatch",
                    selector_raw_words=self._recover_verified_selector_raw,
                    stage="recover_identity")
                return
            self._complete_restoration(
                verified=True,
                selector_raw_words=self._recover_verified_selector_raw)
            self._pcu1_identity_raw = list(raw)
            self._pcu1_serial = identity.get("serial_ascii")
            origin = self._recovery_origin
            self._recovery_origin = None
            if origin == "capture_failure":
                reason = self._capture.get("fail_reason") or "pcu2_capture_failed"
                self._record_module_failure(2, reason)
                self._schedule_after_failure(2, float(self.clock()))
            else:
                self._next_pcu1_due = now_mono
                self._next_pcu2_due = now_mono + self.config.pcu2_interval_s
            self._phase = "idle"
            self._step = 0
            self._next_recover_due_mono = 0.0
            self._recover_read_failures = 0
            self._recover_write_failures = 0
            self._capture = {}
            if self.trial is not None:
                self._trial_transaction_finished()
            if self._runtime_prerequisite_loss_reason is not None:
                self._blocked_reason = self._runtime_prerequisite_loss_reason
                self._startup_reason = "runtime_prerequisite_lost"
                self._startup_blockers = [self._blocked_reason]
            return

    # -- freshness/snapshot ---------------------------------------------------
    def _refresh_freshness(self, now_mono: float) -> None:
        for module, interval in ((1, self.config.pcu1_interval_s),
                                 (2, self.config.pcu2_interval_s)):
            state = self.modules[str(module)]
            last_mono = state.get("last_success_mono")
            fresh = (
                last_mono is not None and
                (now_mono - float(last_mono)) <=
                self._fresh_window_s(interval) and
                self._blocked_reason is None)
            state["fresh"] = bool(fresh)
            if last_mono is None:
                state["status"] = "unavailable"
            elif fresh:
                state["status"] = "live"
            else:
                state["status"] = "stale"

    def drain_energy_events(self) -> list[dict[str, Any]]:
        with self._lock:
            events = list(self._energy_events)
            self._energy_events.clear()
            return events

    @property
    def blocked_reason(self) -> str | None:
        return self._blocked_reason

    @property
    def trial_persist_error(self) -> str | None:
        with self._lock:
            return self._trial_persist_error

    @property
    def selector_audit_error(self) -> str | None:
        with self._lock:
            return self._audit_error

    @property
    def selector_transaction_active(self) -> bool:
        """True while PCU 2 capture/restoration or selector recovery is active.

        The owner reserves one bounded control slot for these phases so the
        selector-2 exposure window shortens promptly without exceeding the
        configured per-cycle control cap or delaying essential reads.
        """
        with self._lock:
            return self._phase in ("pcu2", "recover") and \
                self._blocked_reason is None

    def mark_blocked(self, reason: str, *,
                     restoration_required: bool = True) -> None:
        with self._lock:
            self._blocked_reason = str(reason)
            if restoration_required:
                self._restoration_required = True
            self._phase = "idle"
            self._step = 0
            self._capture = {}
            self._trial_mark_stopped(str(reason))

    def snapshot(self, now_mono: float | None = None) -> dict[str, Any]:
        with self._lock:
            now = float(self.clock() if now_mono is None else now_mono)
            self._refresh_freshness(now)
            modules = {}
            for key, state in self.modules.items():
                captured = _parse_ts(state.get("captured_at"))
                age_s = None
                if captured is not None:
                    age_s = round(max(0.0, (
                        _utc(self.wall_clock()) - captured).total_seconds()), 3)
                interval_s = (
                    self.config.pcu1_interval_s if key == "1"
                    else self.config.pcu2_interval_s)
                modules[key] = {
                    "module": int(key),
                    "status": state["status"],
                    "fresh": state["fresh"],
                    "freshness_max_age_s": round(
                        self._fresh_window_s(interval_s), 3),
                    "serial_ascii": state["serial_ascii"],
                    "identity_raw_words": state["identity_raw_words"],
                    "captured_at": state["captured_at"],
                    "age_s": age_s,
                    "data": state["data"],
                    "raw_blocks": state["raw_blocks"],
                    "consecutive_failures": state["consecutive_failures"],
                    "last_error": state["last_error"],
                    "capture_count": state["capture_count"],
                }
            record = self._journal_record or {}
            return {
                "contract": PCU_DUAL_CONTRACT,
                "enabled": True,
                "cadence": {
                    "poll_interval_s": self.poll_interval_s,
                    "pcu1_interval_s": self.config.pcu1_interval_s,
                    "pcu2_interval_s": self.config.pcu2_interval_s,
                    "energy_max_gap_s": self.config.energy_max_gap_s,
                },
                "modules": modules,
                "restoration": {
                    "required": bool(self._restoration_required),
                    "verified": bool(self._restoration_verified),
                    "status": record.get("status"),
                    "transaction_id": record.get("transaction_id"),
                    "restore_attempts": record.get("restore_attempts", 0),
                    "blocked_reason": self._blocked_reason,
                    "journal_file_name": self.journal.path.name,
                },
                "selector_writes": {
                    "attempted": self._selector_writes_attempted,
                    "acknowledged": self._selector_writes_acknowledged,
                },
                "captures": {
                    "pcu1_success": self._pcu1_capture_count,
                    "pcu2_success": self._pcu2_capture_count,
                    "pcu1_failures": self._pcu1_failures_total,
                    "pcu2_failures": self._pcu2_failures_total,
                    "pcu1_consecutive_failures": self._pcu1_failures_consecutive,
                    "pcu2_consecutive_failures": self._pcu2_failures_consecutive,
                },
                "blocked_reason": self._blocked_reason,
                "continuous_mode": bool(self.config.continuous_mode),
                "activation_mode": (
                    "bounded_trial" if self._trial_bounded() else
                    "continuous_unbounded"),
                "activation_authorization": {
                    "mode": (
                        "bounded_trial" if self._trial_bounded() else
                        "continuous_unbounded"),
                    "continuous_mode": bool(self.config.continuous_mode),
                    "bounded_trial": self._trial_bounded(),
                    "trial_duration_s": float(
                        self.config.trial_duration_s or 0.0),
                    "max_selector_transactions": int(
                        self.config.max_selector_transactions or 0),
                    "max_selector_writes": int(
                        self.config.max_selector_writes or 0),
                    "explicit_continuous_mode_acknowledged": bool(
                        self.config.continuous_mode),
                },
                "trial_persistence_error": self._trial_persist_error,
                "trial_persist_error": self._trial_persist_error,
                "trial": self._trial_snapshot(),
                "startup_gate": {
                    "ready": bool(self._startup_ready),
                    "reason": self._startup_reason,
                    "blockers": list(
                        self._startup_blockers or
                        self._owner_prerequisite_blockers),
                    "probe_phase": self._startup_probe_phase,
                    "probe_error": self._startup_probe_error,
                    "verified_at": self._startup_verified_at,
                    "pcu1_serial": self._startup_pcu1_serial,
                    "selector_raw": (
                        list(self._startup_selector_raw)
                        if self._startup_selector_raw is not None else None),
                    "identity_raw_words": (
                        list(self._startup_pcu1_identity_raw)
                        if self._startup_pcu1_identity_raw is not None
                        else None),
                    "owner_prerequisites_ready": bool(
                        self._owner_prerequisites_ready),
                    "owner_prerequisite_blockers": list(
                        self._owner_prerequisite_blockers),
                    "prerequisites": dict(self._owner_prerequisite_details),
                    "runtime_prerequisite_loss": (
                        self._runtime_prerequisite_loss_reason),
                    "trial_clock_started_at": (
                        (self.trial or {}).get("started_at")
                        if isinstance(self.trial, Mapping) else None),
                },
                "selector_audit": {
                    "contract": PCU_SELECTOR_AUDIT_CONTRACT,
                    "journal_file_name": self.audit_journal.path.name,
                    "last_sequence": self.audit_journal.sequence,
                    "last_hash": self.audit_journal.last_hash,
                    "last_error": self._audit_error,
                    "failure_count": self._audit_failure_count,
                    "recovery_report": self.audit_journal.recovery_report,
                },
                "last_actions": list(self._last_actions),
                "last_verified_capture": {
                    "available": self._last_verified_capture is not None,
                    "captured_at": (
                        self._last_verified_capture.get("captured_at")
                        if isinstance(self._last_verified_capture, Mapping)
                        else None),
                    "transaction_id": (
                        self._last_verified_capture.get("transaction_id")
                        if isinstance(self._last_verified_capture, Mapping)
                        else None),
                    "last_persistence_error": self._capture_persistence_error,
                },
                "physical_write_capability": True,
                "activation_state": "offline_scheduler_active",
            }


class PcuAutomaticSelectorAuthorization:
    """Narrow offline authority guard for tests/future dedicated gateway client.

    A live implementation must use the dedicated ``pcu_telemetry_control``
    gateway credential and exact ``0x6044/1 FC16 [1,2]`` rule while an
    autonomous EMS lease is active.  This guard refuses any other value/scope.
    """

    def __init__(self, writer, *, allowed_values=(1, 2)):
        if not callable(writer):
            raise ValueError("automatic selector authority requires a writer callable")
        self._writer = writer
        self.allowed_values = tuple(int(value) for value in allowed_values)
        if self.allowed_values != (1, 2):
            raise ValueError("automatic selector authority is restricted to [1, 2]")
        self.write_count = 0

    def write_selector(self, value: int, *, request_id: str | None = None):
        if isinstance(value, bool) or not isinstance(value, int) or \
                value not in self.allowed_values:
            raise ValueError("automatic selector write value must be 1 or 2")
        self.write_count += 1
        return self._writer(value, request_id=request_id)


class PcuAutomaticSelectorClient:
    """Dedicated single-write-at-a-time gateway selector authority adapter.

    Each call acquires a short-lived ``pcu_telemetry_control`` lease, performs
    exactly one exact ``0x6044/1 FC16`` write with immediate readback, and
    releases the lease.  The gateway independently requires an active
    autonomous_control lease; no EMS handover is performed.
    """

    def __init__(self, *, address: str = "127.0.0.1", port: int = 8080,
                 gateway_channel: str = "inverter_1", slave_id: int = 1,
                 device_id: str = "inverter_home", firmware: str = "V120005",
                 protocol_version: str = "01.36",
                 token_file: str | Path,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 5.0,
                 owner_id: str = "pcu-dual-acquisition"):
        from .pcu_commissioning import PcuSelectorCommandClient
        self._client = PcuSelectorCommandClient(
            address=address, port=port, gateway_channel=gateway_channel,
            slave_id=slave_id, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version, token_file=token_file,
            mode="pcu_telemetry_control", use_tls=use_tls, ca_file=ca_file,
            network_timeout_s=network_timeout_s)
        self.owner_id = str(owner_id)
        self.write_count = 0

    def write_selector(self, value: int, *, request_id: str | None = None):
        if isinstance(value, bool) or not isinstance(value, int) or value not in (1, 2):
            raise ValueError("automatic selector write value must be 1 or 2")
        self._client.acquire_ownership(
            owner_id=self.owner_id, ttl_s=30.0,
            reason="automatic dual-PCU telemetry exact selector transaction")
        try:
            result = self._client.write_selector(value, request_id=request_id)
        finally:
            try:
                self._client.release_ownership(
                    reason="automatic dual-PCU selector transaction complete")
            except Exception:
                pass
        self.write_count += 1
        return result
