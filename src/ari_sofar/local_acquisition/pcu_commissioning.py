"""Dedicated one-shot ARI PCU 2 live commissioning integration.

This module implements the production-side pieces prepared after the offline
PCU investigation transaction:

* a short-lived, owner-only dedicated commissioning authorization;
* a durable selector restoration journal written with fsync before any FC16
  selector transmission and kept independent of the EMS restoration snapshot;
* an exact gateway command client for the reviewed 0x6044/1 FC16 rule using a
  dedicated ``commissioning_control`` ownership lease (never autonomous);
* explicit coordination with the existing autonomous EMS controller manual
  handover and resume actions;
* a live adapter that steps the existing PCU investigation transaction through
  the existing exclusive local acquisition owner; and
* adjacent inverter battery/BMS capture with an explicitly bounded energy
  balance comparison.

No call in this module is made automatically during normal monitoring.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import time
import uuid
from typing import Any, Mapping

from ..private_fs import write_all
from ..gateway.ownership import (
    CommandOwnershipClient, CommandOwnershipClientError,
)
from ..gateway.protocol import (
    COMMAND_OWNERSHIP_STATUS_ENDPOINT,
    PROTOCOL_VERSION,
    READBACK_ENDPOINT,
    WRITE_ENDPOINT,
)
from ..gateway.security import TokenFileError, load_owner_only_token
from ..transport.channel import is_loopback_host
from .ems_readiness import (
    OPTIONAL_OPERATION_READINESS_CONTRACT,
    evaluate_optional_readiness_consistency,
)
from .pcu_audit import (
    PCU_SELECTOR_AUDIT_CONTRACT,
    PcuSelectorAuditJournal,
    locked_journal_method,
)
from .pcu_investigation import (
    PCU_ELECTRICAL_ADDRESS,
    PCU_ELECTRICAL_COUNT,
    PCU_IDENTITY_ADDRESS,
    PCU_IDENTITY_COUNT,
    PCU_SELECTOR_ADDRESS,
    PcuInvestigationTransaction,
    decode_pcu_identity,
)

PCU_COMMISSIONING_AUTHORIZATION_SCHEMA = (
    "ari_sofar_pcu_commissioning_authorization_v1"
)
PCU_SELECTOR_RESTORATION_JOURNAL_SCHEMA = (
    "ari_sofar_pcu_selector_restoration_journal_v1"
)
PCU_COMMISSIONING_CONTRACT = "ari_sofar_pcu_commissioning_v1"
PCU_COMMISSIONING_ENERGY_BALANCE_CONTRACT = (
    "ari_sofar_pcu_energy_balance_v1"
)
PCU_COMMISSIONING_MODE = "commissioning_control"
PCU_SELECTOR_ALLOWED_VALUES = (1, 2)
PCU_SELECTOR_MAX_WRITES = 2
PCU_COMMISSIONING_MAX_VALIDITY_S = 3600.0
DEFAULT_PCU_COMMISSIONING_AUTHORIZATION = (
    "~/.config/ari-sofar-monitor/pcu-commissioning-authorization.json"
)
DEFAULT_PCU_SELECTOR_JOURNAL = (
    "~/.local/state/ari-sofar-local-acquisition/pcu-selector-restoration.json"
)


class PcuCommissioningError(RuntimeError):
    def __init__(self, message: str, *, category: str = "pcu_commissioning_error",
                 blockers: list[str] | None = None):
        super().__init__(message)
        self.category = category
        self.blockers = list(blockers or [category])


class PcuSelectorCommandClientError(RuntimeError):
    def __init__(self, message: str, *, category: str = "command_failed",
                 status: int | None = None,
                 envelope: Mapping[str, Any] | None = None,
                 outcome_unknown: bool = False,
                 serial_write_attempted: bool | None = None):
        super().__init__(message)
        self.category = category
        self.status = status
        self.envelope = dict(envelope or {})
        self.outcome_unknown = bool(outcome_unknown)
        self.serial_write_attempted = serial_write_attempted
        self.raw_request_hex = self.envelope.get("raw_request_hex")
        self.raw_response_hex = self.envelope.get("raw_response_hex")
        self.raw_bytes_hex = self.envelope.get("raw_bytes_hex")
        self.modbus_exception_code = self.envelope.get("modbus_exception_code")


def _utc(value: datetime | None = None) -> datetime:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return _utc(value).isoformat()


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        return _utc(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp is required")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return _utc(parsed)


def _fsync_directory(path: Path) -> None:
    if os.name != "posix":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = None
    try:
        fd = os.open(path, flags)
        os.fsync(fd)
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _owner_only_file(path: Path, label: str) -> None:
    try:
        stat = path.stat()
    except OSError as exc:
        raise PcuCommissioningError(
            f"{label} is unavailable: {exc}", category="configuration_error") from exc
    if not path.is_file() or stat.st_mode & 0o077:
        raise PcuCommissioningError(
            f"{label} must be an owner-only regular file (chmod 600)",
            category="configuration_error")


def _bounded_text(payload: Mapping[str, Any], key: str, limit: int = 256) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit or \
            any(ord(ch) < 32 or ord(ch) > 126 for ch in value):
        raise PcuCommissioningError(
            f"authorization {key} must be bounded printable text",
            category="authorization_invalid")
    return value.strip()


def _canonical_digest(payload: Mapping[str, Any]) -> str:
    data = {key: value for key, value in payload.items()
            if key != "record_sha256"}
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"),
                   ensure_ascii=False).encode("utf-8")).hexdigest()


class PcuCommissioningAuthorization:
    """Short-lived owner-only authorization for one bounded PCU investigation."""

    def __init__(self, data: Mapping[str, Any], *, path: str | None = None,
                 authorization_sha256: str | None = None):
        required = {
            "schema", "authorization_id", "operator", "purpose",
            "device_id", "firmware", "protocol_version", "gateway_channel",
            "slave_id", "gateway_address", "gateway_port",
            "expected_serial_path", "command_token_file", "issued_at",
            "expires_at", "original_selector", "target_selector",
            "allowed_values", "max_selector_writes", "expected_population",
            "expected_pcu1_identity_raw_words", "explicit_write_authorization",
            "operator_on_site", "independent_shutdown_ready",
        }
        unknown = sorted(set(data) - required - {"revoked"})
        missing = sorted(required - set(data))
        if unknown or missing:
            raise PcuCommissioningError(
                "PCU commissioning authorization fields invalid"
                + (f"; missing: {', '.join(missing)}" if missing else "")
                + (f"; unsupported: {', '.join(unknown)}" if unknown else ""),
                category="authorization_invalid")
        if data.get("schema") != PCU_COMMISSIONING_AUTHORIZATION_SCHEMA:
            raise PcuCommissioningError(
                "PCU commissioning authorization schema mismatch",
                category="authorization_invalid")
        self.path = path
        self.authorization_sha256 = authorization_sha256 or _canonical_digest(data)
        self.authorization_id = _bounded_text(data, "authorization_id", 128)
        self.operator = _bounded_text(data, "operator", 128)
        self.purpose = _bounded_text(data, "purpose", 256)
        self.device_id = _bounded_text(data, "device_id", 128)
        self.firmware = _bounded_text(data, "firmware", 128)
        self.protocol_version = _bounded_text(data, "protocol_version", 64)
        self.gateway_channel = _bounded_text(data, "gateway_channel", 128)
        if isinstance(data.get("slave_id"), bool) or data.get("slave_id") != 1:
            raise PcuCommissioningError(
                "PCU commissioning authorization slave_id must be exact 1",
                category="authorization_invalid")
        self.slave_id = 1
        if self.device_id != "inverter_home" or self.firmware != "V120005" or \
                self.protocol_version != "01.36" or \
                self.gateway_channel != "inverter_1":
            raise PcuCommissioningError(
                "PCU commissioning authorization is restricted to ARI "
                "inverter_home/V120005/01.36 channel inverter_1",
                category="authorization_invalid")
        address = data.get("gateway_address")
        if not isinstance(address, str) or not is_loopback_host(address.strip()):
            raise PcuCommissioningError(
                "PCU commissioning gateway_address must be loopback",
                category="authorization_invalid")
        self.gateway_address = address.strip()
        port = data.get("gateway_port")
        if isinstance(port, bool) or not isinstance(port, int) or \
                not 1 <= port <= 65535:
            raise PcuCommissioningError(
                "PCU commissioning gateway_port must be 1..65535",
                category="authorization_invalid")
        self.gateway_port = port
        serial_path = _bounded_text(data, "expected_serial_path", 512)
        if not serial_path.startswith("/dev/serial/by-id/"):
            raise PcuCommissioningError(
                "expected_serial_path must be an exact /dev/serial/by-id/... path",
                category="authorization_invalid")
        self.expected_serial_path = serial_path
        token_path = Path(_bounded_text(data, "command_token_file", 512)).expanduser()
        _owner_only_file(token_path, "PCU commissioning command token file")
        self.command_token_file = str(token_path)
        self.issued_at = _parse_ts(data.get("issued_at"))
        self.expires_at = _parse_ts(data.get("expires_at"))
        if self.expires_at <= self.issued_at or \
                (self.expires_at - self.issued_at).total_seconds() > \
                PCU_COMMISSIONING_MAX_VALIDITY_S:
            raise PcuCommissioningError(
                "PCU commissioning authorization must be short-lived "
                f"(<= {PCU_COMMISSIONING_MAX_VALIDITY_S:g} s)",
                category="authorization_invalid")
        if data.get("original_selector") != 1 or \
                data.get("target_selector") != 2:
            raise PcuCommissioningError(
                "PCU commissioning authorization must bind selector 1 -> 2",
                category="authorization_invalid")
        self.original_selector = 1
        self.target_selector = 2
        values = data.get("allowed_values")
        if not isinstance(values, list) or \
                sorted(v for v in values if isinstance(v, int) and
                       not isinstance(v, bool)) != [1, 2] or \
                any(isinstance(v, bool) or not isinstance(v, int) for v in values):
            raise PcuCommissioningError(
                "PCU commissioning allowed_values must be exactly [1, 2]",
                category="authorization_invalid")
        self.allowed_values = (1, 2)
        if isinstance(data.get("max_selector_writes"), bool) or \
                data.get("max_selector_writes") != PCU_SELECTOR_MAX_WRITES:
            raise PcuCommissioningError(
                "PCU commissioning max_selector_writes must be exactly 2",
                category="authorization_invalid")
        self.max_selector_writes = PCU_SELECTOR_MAX_WRITES
        if isinstance(data.get("expected_population"), bool) or \
                data.get("expected_population") != 2:
            raise PcuCommissioningError(
                "PCU commissioning expected_population must be exactly 2",
                category="authorization_invalid")
        self.expected_population = 2
        raw = data.get("expected_pcu1_identity_raw_words")
        if not isinstance(raw, list) or len(raw) != PCU_IDENTITY_COUNT or \
                any(isinstance(word, bool) or not isinstance(word, int) or
                    not 0 <= word <= 0xFFFF for word in raw) or raw[0] != 1:
            raise PcuCommissioningError(
                "expected_pcu1_identity_raw_words must be 11 exact words with ID 1",
                category="authorization_invalid")
        self.expected_pcu1_identity_raw_words = list(raw)
        for key in ("explicit_write_authorization", "operator_on_site",
                    "independent_shutdown_ready"):
            if data.get(key) is not True:
                raise PcuCommissioningError(
                    f"PCU commissioning authorization requires {key}=true",
                    category="authorization_invalid")
        if data.get("revoked", False) is not False:
            raise PcuCommissioningError(
                "PCU commissioning authorization is revoked",
                category="authorization_revoked")

    def require_valid(self, now: datetime | None = None) -> "PcuCommissioningAuthorization":
        current = _utc(now)
        if current < self.issued_at:
            raise PcuCommissioningError(
                "PCU commissioning authorization is not yet valid",
                category="authorization_not_yet_valid")
        if current >= self.expires_at:
            raise PcuCommissioningError(
                "PCU commissioning authorization has expired",
                category="authorization_expired")
        return self

    def allows_live_write(self) -> bool:
        return True

    def public_dict(self) -> dict[str, Any]:
        return {
            "schema": PCU_COMMISSIONING_AUTHORIZATION_SCHEMA,
            "authorization_id": self.authorization_id,
            "authorization_sha256": self.authorization_sha256,
            "operator": self.operator,
            "purpose": self.purpose,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "gateway_channel": self.gateway_channel,
            "slave_id": self.slave_id,
            "gateway_address": self.gateway_address,
            "gateway_port": self.gateway_port,
            "expected_serial_path": self.expected_serial_path,
            "issued_at": _iso(self.issued_at),
            "expires_at": _iso(self.expires_at),
            "original_selector": self.original_selector,
            "target_selector": self.target_selector,
            "allowed_values": list(self.allowed_values),
            "max_selector_writes": self.max_selector_writes,
            "expected_population": self.expected_population,
            "expected_pcu1_identity_raw_words":
                list(self.expected_pcu1_identity_raw_words),
        }


def load_pcu_commissioning_authorization(
        path: str | Path | None = None, *,
        now: datetime | None = None) -> PcuCommissioningAuthorization:
    target = Path(path or DEFAULT_PCU_COMMISSIONING_AUTHORIZATION).expanduser()
    _owner_only_file(target, "PCU commissioning authorization file")
    raw = target.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PcuCommissioningError(
            "PCU commissioning authorization is not valid JSON",
            category="authorization_invalid") from exc
    if not isinstance(data, dict):
        raise PcuCommissioningError(
            "PCU commissioning authorization must be a JSON object",
            category="authorization_invalid")
    authorization = PcuCommissioningAuthorization(
        data, path=str(target),
        authorization_sha256=hashlib.sha256(raw).hexdigest())
    if now is not None:
        authorization.require_valid(now)
    return authorization


class SelectorRestorationJournal:
    """Durable owner-only selector restoration obligation journal.

    This journal is deliberately independent of the EMS controller's original
    restoration snapshot.  It is reserved and fsynced before each selector FC16
    attempt, records uncertain outcomes, and only clears the obligation after a
    fresh selector + original-identity verification.  No automatic retries are
    performed here.
    """

    def __init__(self, path: str | Path = DEFAULT_PCU_SELECTOR_JOURNAL, *,
                 audit_journal: PcuSelectorAuditJournal | None = None,
                 audit_event_sink=None,
                 wall_clock=None):
        self.path = Path(path).expanduser()
        self._audit_event_sink = audit_event_sink
        self._audit_error: str | None = None
        self._audit_failure_count = 0
        self._existing_audit_listener = None
        self._audit_listener_installed = False
        self.audit_journal = audit_journal or PcuSelectorAuditJournal(
            self.path.parent / "pcu-commissioning-selector-audit.jsonl",
            wall_clock=wall_clock)
        self._install_audit_listener()

    def _install_audit_listener(self) -> None:
        existing = getattr(self.audit_journal, "on_entry", None)
        if callable(existing):
            self._existing_audit_listener = existing
        if not callable(self._existing_audit_listener) and \
                not callable(self._audit_event_sink):
            return
        journal = self.audit_journal
        original = self._existing_audit_listener

        def _listener(entry):
            if callable(original):
                try:
                    original(entry)
                except Exception:
                    pass
            sink = self._audit_event_sink
            if callable(sink):
                try:
                    sink(entry)
                except Exception:
                    pass
        journal.on_entry = _listener
        self._audit_listener_installed = True

    def set_audit_journal(self, audit_journal: PcuSelectorAuditJournal) -> None:
        self.audit_journal = audit_journal
        self._existing_audit_listener = None
        self._audit_listener_installed = False
        self._install_audit_listener()

    def set_audit_event_sink(self, sink) -> None:
        if not callable(sink):
            return
        # Preserve an already-installed dispatcher's existing listener.
        current = getattr(self.audit_journal, "on_entry", None)
        if callable(current) and not self._audit_listener_installed:
            self._existing_audit_listener = current
        self._audit_event_sink = sink
        self._install_audit_listener()

    def _record_audit_failure(self, event: Any, exc: BaseException) -> None:
        self._audit_error = (
            f"{event or 'selector_audit'}: {type(exc).__name__}: {exc}")
        self._audit_failure_count += 1

    @property
    def audit_error(self) -> str | None:
        return self._audit_error

    @property
    def audit_failure_count(self) -> int:
        return self._audit_failure_count

    def audit_status(self) -> dict[str, Any]:
        """Expose selector-audit durability/recovery state for operators."""
        try:
            recovery = self.audit_journal.recovery_report
        except Exception:
            recovery = None
        return {
            "contract": PCU_SELECTOR_AUDIT_CONTRACT,
            "journal_file_name": self.audit_journal.path.name,
            "last_sequence": self.audit_journal.sequence,
            "last_hash": self.audit_journal.last_hash,
            "last_error": self._audit_error,
            "failure_count": self._audit_failure_count,
            "recovery_report": recovery,
        }

    def _audit_append(self, *, require: bool = False,
                      **fields: Any) -> dict[str, Any] | None:
        try:
            return self.audit_journal.append(**fields)
        except Exception as exc:
            self._record_audit_failure(fields.get("event"), exc)
            if require:
                error = PcuCommissioningError(
                    "durable selector audit reservation failed before "
                    "transmission",
                    category="selector_audit_unavailable")
                error.serial_write_attempted = False
                error.outcome_unknown = False
                raise error from exc
            return None

    @locked_journal_method
    def load(self) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        try:
            stat = self.path.stat()
            if stat.st_mode & 0o077:
                raise ValueError("journal permissions are not owner-only")
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PcuCommissioningError(
                f"selector restoration journal invalid: {exc}",
                category="pcu_restoration_journal_invalid") from exc
        if not isinstance(data, dict) or \
                data.get("schema") != PCU_SELECTOR_RESTORATION_JOURNAL_SCHEMA:
            raise PcuCommissioningError(
                "selector restoration journal schema mismatch",
                category="pcu_restoration_journal_invalid")
        digest = data.get("record_sha256")
        if not isinstance(digest, str) or digest != _canonical_digest(data):
            raise PcuCommissioningError(
                "selector restoration journal digest mismatch",
                category="pcu_restoration_journal_invalid")
        return data

    @staticmethod
    def is_terminal(record: Mapping[str, Any] | None) -> bool:
        return isinstance(record, Mapping) and record.get("status") in (
            "completed", "aborted_no_selector_write")

    def pending_restoration(self) -> bool:
        record = self.load()
        if record is None or self.is_terminal(record):
            return False
        return bool(record.get("restoration_required") or
                    int(record.get("selector_writes_used") or 0) > 0 or
                    record.get("status") not in (
                        "completed", "aborted_no_selector_write"))

    @locked_journal_method
    def _save(self, record: dict[str, Any]) -> dict[str, Any]:
        record["updated_at"] = _iso()
        record["record_sha256"] = _canonical_digest(record)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = self.path.with_name(
            f".{self.path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            write_all(fd, (json.dumps(record, sort_keys=True, indent=2) + "\n")
                      .encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
            _fsync_directory(self.path.parent)
        except Exception:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return dict(record)

    @locked_journal_method
    def begin_transaction(self, *, transaction_id: str,
                          authorization: PcuCommissioningAuthorization,
                          original_selector: int, population: int,
                          original_identity_raw_words: list[int],
                          now: datetime | None = None) -> dict[str, Any]:
        existing = self.load()
        if existing is not None and not self.is_terminal(existing):
            raise PcuCommissioningError(
                "An unresolved selector restoration journal already exists; "
                "complete read-only reconciliation/restoration first",
                category="pcu_restoration_journal_pending")
        if existing is not None and existing.get("authorization_id") == \
                authorization.authorization_id:
            raise PcuCommissioningError(
                "This commissioning authorization has already been consumed; "
                "a fresh explicit authorization is required",
                category="pcu_authorization_already_consumed")
        created = _iso(now)
        record = {
            "schema": PCU_SELECTOR_RESTORATION_JOURNAL_SCHEMA,
            "transaction_id": transaction_id,
            "authorization_id": authorization.authorization_id,
            "authorization_sha256": authorization.authorization_sha256,
            "device_id": authorization.device_id,
            "firmware": authorization.firmware,
            "protocol_version": authorization.protocol_version,
            "gateway_channel": authorization.gateway_channel,
            "slave_id": authorization.slave_id,
            "original_selector": int(original_selector),
            "target_selector": authorization.target_selector,
            "allowed_values": list(PCU_SELECTOR_ALLOWED_VALUES),
            "max_selector_writes": PCU_SELECTOR_MAX_WRITES,
            "selector_writes_used": 0,
            "remaining_selector_writes": PCU_SELECTOR_MAX_WRITES,
            "selector_writes": [],
            "pending_selector_write": None,
            "population": int(population),
            "original_identity_raw_words": list(original_identity_raw_words),
            "restoration_required": False,
            "restoration_verified": False,
            "verifications": [],
            "status": "prepared_before_selector_write",
            "created_at": created,
            "updated_at": created,
            "completed_at": None,
            "last_error": None,
        }
        return self._save(record)

    @locked_journal_method
    def reserve_selector_write(self, *, transaction_id: str, value: int,
                               action: str,
                               now: datetime | None = None) -> dict[str, Any]:
        record = self.load()
        if record is None or record.get("transaction_id") != transaction_id:
            raise PcuCommissioningError(
                "selector restoration journal is missing or transaction mismatch",
                category="pcu_restoration_journal_missing")
        if value not in PCU_SELECTOR_ALLOWED_VALUES:
            raise PcuCommissioningError(
                "selector value must be exactly 1 or 2",
                category="value_not_allowed")
        used = int(record.get("selector_writes_used") or 0)
        if used >= PCU_SELECTOR_MAX_WRITES:
            raise PcuCommissioningError(
                "maximum two selector writes per transaction already used",
                category="commissioning_write_limit_exceeded")
        used += 1
        entry = {
            "sequence": used,
            "value": int(value),
            "action": action,
            "state": "reserved_before_transmission",
            "reserved_at": _iso(now),
            "write_acknowledged": False,
            "outcome": None,
            "outcome_unknown": None,
            "error": None,
            "error_category": None,
            "raw_request_hex": None,
            "raw_response_hex": None,
        }
        record["selector_writes"] = list(record.get("selector_writes") or []) + [entry]
        record["selector_writes_used"] = used
        record["remaining_selector_writes"] = PCU_SELECTOR_MAX_WRITES - used
        record["pending_selector_write"] = used - 1
        record["restoration_required"] = True
        record["restoration_verified"] = False
        record["status"] = "selector_write_reserved_before_transmission"
        saved = self._save(record)
        is_target = int(value) == int(record.get("target_selector") or 2)
        try:
            self._audit_append(
                require=is_target,
                source="pcu_commissioning",
                event="selector_write_reserved",
                transaction_id=transaction_id,
                action=action,
                selector=value,
                outcome="reserved_before_transmission",
                restoration_required=True,
                restoration_verified=False)
        except Exception as exc:
            if is_target:
                # New target select must fail closed before transmission if
                # its durable audit reservation cannot be written.  Record the
                # definite pre-transmission refusal while keeping restoration
                # verification/recovery runnable.
                try:
                    self.record_selector_write_outcome(
                        transaction_id=transaction_id, value=value,
                        action=action, outcome="selector_audit_unavailable",
                        write_acknowledged=False, outcome_unknown=False,
                        definitely_not_transmitted=True,
                        serial_write_attempted=False,
                        error=f"{type(exc).__name__}: {exc}",
                        error_category="selector_audit_unavailable",
                        now=now)
                except Exception:
                    pass
                raise
        return saved

    @locked_journal_method
    def record_selector_write_outcome(
            self, *, transaction_id: str, value: int, action: str,
            outcome: str, write_acknowledged: bool,
            outcome_unknown: bool, definitely_not_transmitted: bool,
            error: str | None = None, error_category: str | None = None,
            raw_request_hex: str | None = None,
            raw_response_hex: str | None = None,
            readback_raw_words: list[int] | None = None,
            readback_match: bool | None = None,
            serial_write_attempted: bool | None = None,
            now: datetime | None = None) -> dict[str, Any]:
        record = self.load()
        if record is None or record.get("transaction_id") != transaction_id:
            raise PcuCommissioningError(
                "selector restoration journal is missing or transaction mismatch",
                category="pcu_restoration_journal_missing")
        writes = list(record.get("selector_writes") or [])
        index = record.get("pending_selector_write")
        if not isinstance(index, int) or not 0 <= index < len(writes):
            raise PcuCommissioningError(
                "selector restoration journal has no reserved write to update",
                category="pcu_restoration_journal_invalid")
        entry = dict(writes[index])
        entry.update({
            "state": ("transmitted" if write_acknowledged else
                      "not_transmitted" if definitely_not_transmitted else
                      "outcome_uncertain"),
            "outcome": outcome,
            "write_acknowledged": bool(write_acknowledged),
            "outcome_unknown": bool(outcome_unknown),
            "definitely_not_transmitted": bool(definitely_not_transmitted),
            "completed_at": _iso(now),
            "error": error,
            "error_category": error_category,
            "raw_request_hex": raw_request_hex,
            "raw_response_hex": raw_response_hex,
        })
        writes[index] = entry
        record["selector_writes"] = writes
        record["pending_selector_write"] = None
        if entry["value"] == 2:
            record["target_write_acknowledged"] = bool(write_acknowledged)
            record["target_write_outcome"] = outcome
            record["target_outcome_unknown"] = bool(outcome_unknown)
        elif entry["value"] == 1:
            record["restore_write_acknowledged"] = bool(write_acknowledged)
            record["restore_write_outcome"] = outcome
            record["restore_outcome_unknown"] = bool(outcome_unknown)
        record["last_error"] = error
        record["status"] = ("restoration_attempted"
                            if entry["value"] == 1 else
                            "target_write_attempted")
        saved = self._save(record)
        if serial_write_attempted is None:
            if write_acknowledged:
                serial_write_attempted = True
            elif definitely_not_transmitted:
                serial_write_attempted = False
        self._audit_append(
            source="pcu_commissioning",
            event="selector_write_result",
            transaction_id=transaction_id,
            action=action,
            selector=value,
            outcome=outcome,
            write_acknowledged=bool(write_acknowledged),
            outcome_unknown=bool(outcome_unknown),
            definitely_not_transmitted=bool(definitely_not_transmitted),
            serial_write_attempted=serial_write_attempted,
            readback_raw_words=readback_raw_words,
            readback_match=readback_match,
            raw_request_hex=raw_request_hex,
            raw_response_hex=raw_response_hex,
            error=error,
            error_category=error_category,
            restoration_required=bool(record.get("restoration_required")),
            restoration_verified=bool(record.get("restoration_verified")))
        return saved

    @locked_journal_method
    def record_verification(
            self, *, transaction_id: str, stage: str,
            selector_raw_words: list[int] | None,
            selector_matches_original: bool,
            identity_raw_words: list[int] | None,
            identity_matches_original: bool,
            now: datetime | None = None) -> dict[str, Any]:
        record = self.load()
        if record is None or record.get("transaction_id") != transaction_id:
            raise PcuCommissioningError(
                "selector restoration journal is missing or transaction mismatch",
                category="pcu_restoration_journal_missing")
        verified = bool(selector_matches_original and identity_matches_original)
        entry = {
            "stage": stage,
            "observed_at": _iso(now),
            "selector_raw_words": list(selector_raw_words)
            if selector_raw_words is not None else None,
            "selector_matches_original": bool(selector_matches_original),
            "identity_raw_words": list(identity_raw_words)
            if identity_raw_words is not None else None,
            "identity_matches_original": bool(identity_matches_original),
            "restoration_verified": verified,
        }
        record["verifications"] = list(record.get("verifications") or []) + [entry]
        if verified:
            record["restoration_required"] = False
            record["restoration_verified"] = True
            record["status"] = "completed"
            record["completed_at"] = _iso(now)
            record["last_error"] = None
        else:
            record["restoration_required"] = True
            record["restoration_verified"] = False
            record["status"] = "restoration_required"
        saved = self._save(record)
        self._audit_append(
            source="pcu_commissioning",
            event=("selector_restoration_verified" if verified
                   else "selector_restoration_failed"),
            transaction_id=transaction_id,
            action="restoration_verification",
            selector=int(record.get("original_selector") or 1),
            outcome="verified" if verified else "restoration_required",
            stage=stage,
            selector_raw_words=selector_raw_words,
            selector_matches_original=bool(selector_matches_original),
            identity_matches_original=bool(identity_matches_original),
            restoration_required=bool(record.get("restoration_required")),
            restoration_verified=bool(record.get("restoration_verified")),
            error=(None if verified else
                   f"verification stage {stage} did not confirm restoration"),
            error_category=(None if verified else "restoration_required"))
        return saved

    @locked_journal_method
    def mark_interrupted(self, *, transaction_id: str, reason: str,
                         now: datetime | None = None) -> dict[str, Any]:
        record = self.load()
        if record is None or record.get("transaction_id") != transaction_id:
            raise PcuCommissioningError(
                "selector restoration journal is missing or transaction mismatch",
                category="pcu_restoration_journal_missing")
        used = int(record.get("selector_writes_used") or 0)
        if used == 0:
            record["status"] = "aborted_no_selector_write"
            record["restoration_required"] = False
            record["restoration_verified"] = False
            record["completed_at"] = _iso(now)
        else:
            record["status"] = "restoration_required"
            record["restoration_required"] = True
            record["restoration_verified"] = False
        record["last_error"] = reason
        saved = self._save(record)
        if used > 0:
            self._audit_append(
                source="pcu_commissioning",
                event="selector_restoration_failed",
                transaction_id=transaction_id,
                action="restoration_verification",
                selector=int(record.get("original_selector") or 1),
                outcome=str(reason),
                stage="interrupted",
                restoration_required=bool(record.get("restoration_required")),
                restoration_verified=bool(record.get("restoration_verified")),
                error=reason, error_category="restoration_required")
        return saved

    @locked_journal_method
    def mark_aborted_no_selector_write(self, *, transaction_id: str,
                                       reason: str,
                                       now: datetime | None = None) -> dict[str, Any]:
        record = self.load()
        if record is None or record.get("transaction_id") != transaction_id:
            raise PcuCommissioningError(
                "selector restoration journal is missing or transaction mismatch",
                category="pcu_restoration_journal_missing")
        if int(record.get("selector_writes_used") or 0) != 0:
            raise PcuCommissioningError(
                "cannot mark aborted without write after selector write attempt",
                category="pcu_restoration_journal_invalid")
        record["status"] = "aborted_no_selector_write"
        record["restoration_required"] = False
        record["restoration_verified"] = False
        record["last_error"] = reason
        record["completed_at"] = _iso(now)
        return self._save(record)


class PcuSelectorCommandClient:
    """Exact FC16 0x6044/1 client using dedicated commissioning ownership."""

    def __init__(self, *, address: str = "127.0.0.1", port: int = 18080,
                 gateway_channel: str = "inverter_1", slave_id: int = 1,
                 device_id: str = "inverter_home", firmware: str = "V120005",
                 protocol_version: str = "01.36",
                 token_file: str | Path | None = None,
                 token: str | None = None,
                 mode: str = PCU_COMMISSIONING_MODE,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 5.0):
        if mode not in (PCU_COMMISSIONING_MODE, "pcu_telemetry_control"):
            raise PcuCommissioningError(
                "unsupported PCU selector command credential mode",
                category="configuration_error")
        if not isinstance(address, str) or not address.strip():
            raise PcuCommissioningError(
                "commissioning gateway address is required",
                category="configuration_error")
        if not use_tls and not is_loopback_host(address.strip()):
            raise PcuCommissioningError(
                "plaintext PCU commissioning command client is loopback-only",
                category="configuration_error")
        if token is None:
            if token_file is None:
                raise PcuCommissioningError(
                    "dedicated commissioning command token file is required",
                    category="configuration_error")
            try:
                token = load_owner_only_token(token_file)
            except TokenFileError as exc:
                raise PcuCommissioningError(
                    f"commissioning command token invalid: {exc}",
                    category="configuration_error") from exc
        if not isinstance(token, str) or not token.strip():
            raise PcuCommissioningError(
                "commissioning command token must be non-empty",
                category="configuration_error")
        self.mode = mode
        self.address = address.strip()
        self.port = int(port)
        self.gateway_channel = gateway_channel
        self.slave_id = int(slave_id)
        self.device_id = device_id
        self.firmware = firmware
        self.protocol_version = protocol_version
        self.use_tls = bool(use_tls)
        self.ca_file = ca_file
        self.network_timeout_s = max(0.1, float(network_timeout_s))
        self._token = token
        self._ownership: dict[str, Any] | None = None
        self._ssl_context = None
        if use_tls:
            try:
                self._ssl_context = ssl.create_default_context(cafile=ca_file)
                self._ssl_context.check_hostname = True
                self._ssl_context.verify_mode = ssl.CERT_REQUIRED
            except (OSError, ssl.SSLError) as exc:
                raise PcuCommissioningError(
                    f"commissioning command TLS configuration invalid: {exc}",
                    category="configuration_error") from exc
        try:
            self._ownership_client = CommandOwnershipClient(
                address=self.address, port=self.port,
                device_id=device_id, firmware=firmware,
                protocol_version=protocol_version,
                gateway_channel=gateway_channel, slave_id=slave_id,
                token=token, use_tls=self.use_tls, ca_file=ca_file,
                network_timeout_s=self.network_timeout_s)
        except CommandOwnershipClientError as exc:
            raise PcuCommissioningError(
                str(exc), category="configuration_error") from exc

    def _identity(self) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "channel": self.gateway_channel,
            "slave_id": self.slave_id,
        }

    def acquire_ownership(self, *, owner_id: str, ttl_s: float = 120.0,
                          reason: str | None = None) -> dict[str, Any]:
        if self._ownership is not None:
            raise PcuCommissioningError(
                "selector ownership lease already active on this client",
                category="command_ownership_invalid")
        try:
            envelope = self._ownership_client.acquire(
                mode=self.mode, owner_id=owner_id,
                ttl_s=ttl_s, reason=reason)
        except CommandOwnershipClientError as exc:
            raise PcuSelectorCommandClientError(
                str(exc), category=exc.category, status=exc.status,
                envelope=exc.envelope, outcome_unknown=exc.outcome_unknown,
                serial_write_attempted=False) from exc
        lease = dict(envelope["ownership"])
        if lease.get("mode") != self.mode:
            raise PcuCommissioningError(
                "gateway returned unexpected selector ownership mode",
                category="invalid_response")
        self._ownership = lease
        return envelope

    def renew_ownership(self, *, ttl_s: float = 120.0,
                        reason: str | None = None) -> dict[str, Any]:
        if self._ownership is None:
            raise PcuCommissioningError(
                "selector ownership lease is not active",
                category="command_ownership_required")
        lease = self._ownership
        try:
            envelope = self._ownership_client.acquire(
                mode=self.mode,
                owner_id=lease["owner_id"], ttl_s=ttl_s, reason=reason)
        except CommandOwnershipClientError as exc:
            raise PcuSelectorCommandClientError(
                str(exc), category=exc.category, status=exc.status,
                envelope=exc.envelope, outcome_unknown=exc.outcome_unknown,
                serial_write_attempted=False) from exc
        self._ownership = dict(envelope["ownership"])
        return envelope

    def release_ownership(self, *, reason: str | None = None) -> dict[str, Any] | None:
        if self._ownership is None:
            return None
        lease = dict(self._ownership)
        try:
            envelope = self._ownership_client.release(
                lease_id=lease["lease_id"], owner_id=lease["owner_id"],
                mode=self.mode, reason=reason)
        except CommandOwnershipClientError as exc:
            raise PcuSelectorCommandClientError(
                str(exc), category=exc.category, status=exc.status,
                envelope=exc.envelope) from exc
        self._ownership = None
        return envelope

    @property
    def ownership(self) -> dict[str, Any] | None:
        return dict(self._ownership) if self._ownership is not None else None

    def ownership_status(self) -> dict[str, Any]:
        envelope = self._ownership_client.status()
        ownership = envelope.get("ownership")
        if not isinstance(ownership, dict):
            raise PcuCommissioningError(
                "gateway ownership status response invalid",
                category="invalid_response")
        return ownership

    def _ownership_block(self) -> dict[str, str]:
        if self._ownership is None:
            raise PcuCommissioningError(
                "selector ownership lease is required before command dispatch",
                category="command_ownership_required")
        return {
            "lease_id": str(self._ownership["lease_id"]),
            "owner_id": str(self._ownership["owner_id"]),
            "mode": str(self._ownership["mode"]),
        }

    def _raw_post(self, path: str, payload: Mapping[str, Any]
                  ) -> tuple[dict[str, Any], int]:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Connection": "close",
        }
        connection = None
        sent = False
        try:
            if self.use_tls:
                connection = http.client.HTTPSConnection(
                    self.address, self.port,
                    timeout=self.network_timeout_s, context=self._ssl_context)
            else:
                connection = http.client.HTTPConnection(
                    self.address, self.port, timeout=self.network_timeout_s)
            connection.request("POST", path, body=body, headers=headers)
            sent = True
            response = connection.getresponse()
            raw = response.read(65537)
            status = response.status
        except (socket.timeout, TimeoutError) as exc:
            raise PcuSelectorCommandClientError(
                f"commissioning command gateway timeout: {exc}",
                category="gateway_timeout", outcome_unknown=bool(sent),
                serial_write_attempted=bool(sent) if "write" in path else False,
            ) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise PcuSelectorCommandClientError(
                f"commissioning command gateway failure: "
                f"{type(exc).__name__}: {exc}",
                category="connection_lost", outcome_unknown=bool(sent),
                serial_write_attempted=bool(sent) if "write" in path else False,
            ) from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        if len(raw) > 65536:
            raise PcuSelectorCommandClientError(
                "commissioning gateway response exceeded bound",
                category="invalid_response", outcome_unknown=True,
                serial_write_attempted=True if "write" in path else False)
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise PcuSelectorCommandClientError(
                "commissioning gateway returned invalid JSON",
                category="invalid_response", outcome_unknown=True,
                serial_write_attempted=True if "write" in path else False) from exc
        if not isinstance(envelope, dict):
            raise PcuSelectorCommandClientError(
                "commissioning gateway response must be a JSON object",
                category="invalid_response", outcome_unknown=True,
                serial_write_attempted=True if "write" in path else False)
        return envelope, status

    def _validate_success_identity(self, envelope: Mapping[str, Any],
                                   *, request_id: str, operation: str) -> None:
        expected = {
            "protocol": PROTOCOL_VERSION,
            "request_id": request_id,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "channel": self.gateway_channel,
            "slave_id": self.slave_id,
            "operation": operation,
            "register_address": PCU_SELECTOR_ADDRESS,
            "quantity": 1,
        }
        for key, value in expected.items():
            if envelope.get(key) != value:
                raise PcuSelectorCommandClientError(
                    f"commissioning gateway response {key} mismatch",
                    category="invalid_response", envelope=envelope,
                    outcome_unknown=True, serial_write_attempted=True)

    def readback_selector(self, *, request_id: str | None = None) -> dict[str, Any]:
        request_id = request_id or str(uuid.uuid4())
        payload = {
            **self._identity(), "request_id": request_id,
            "register_address": PCU_SELECTOR_ADDRESS, "quantity": 1,
            "ownership": self._ownership_block(),
        }
        envelope, status = self._raw_post(READBACK_ENDPOINT, payload)
        if envelope.get("request_status") != "success":
            raise PcuSelectorCommandClientError(
                str(envelope.get("error_message") or
                    envelope.get("error_category") or "readback failed"),
                category=str(envelope.get("error_category") or "command_failed"),
                status=status, envelope=envelope,
                outcome_unknown=bool(envelope.get("outcome_unknown")),
                serial_write_attempted=False)
        self._validate_success_identity(envelope, request_id=request_id,
                                        operation="readback")
        words = envelope.get("raw_words")
        if not isinstance(words, list) or len(words) != 1 or \
                isinstance(words[0], bool) or not isinstance(words[0], int) or \
                not 0 <= words[0] <= 0xFFFF:
            raise PcuSelectorCommandClientError(
                "commissioning readback raw_words invalid",
                category="invalid_response", envelope=envelope,
                outcome_unknown=True, serial_write_attempted=False)
        return envelope

    def write_selector(self, value: int, *, request_id: str | None = None,
                       nonce: str | None = None) -> dict[str, Any]:
        if isinstance(value, bool) or not isinstance(value, int) or \
                value not in PCU_SELECTOR_ALLOWED_VALUES:
            raise PcuCommissioningError(
                "selector write value must be exactly 1 or 2",
                category="value_not_allowed")
        request_id = request_id or str(uuid.uuid4())
        nonce = nonce or str(uuid.uuid4())
        payload = {
            **self._identity(), "request_id": request_id, "nonce": nonce,
            "register_address": PCU_SELECTOR_ADDRESS, "quantity": 1,
            "function_code": 16, "words": [value],
            "ownership": self._ownership_block(),
        }
        envelope, status = self._raw_post(WRITE_ENDPOINT, payload)
        if envelope.get("request_status") != "success":
            category = str(envelope.get("error_category") or "command_failed")
            physical = envelope.get("physical_transmission")
            serial = envelope.get("serial_transmission")
            outcome_unknown = bool(envelope.get("outcome_unknown")) or \
                category == "gateway_timeout"
            definitely_not = (
                physical is False and serial is False and
                not outcome_unknown and category != "gateway_timeout")
            raise PcuSelectorCommandClientError(
                str(envelope.get("error_message") or category),
                category=category, status=status, envelope=envelope,
                outcome_unknown=outcome_unknown,
                serial_write_attempted=(
                    False if definitely_not else
                    True if physical is True or outcome_unknown else None))
        self._validate_success_identity(envelope, request_id=request_id,
                                        operation="write")
        if envelope.get("function_code") != 16 or \
                envelope.get("words") != [value] or \
                envelope.get("write_acknowledged") is not True or \
                envelope.get("physical_transmission") is not True:
            raise PcuSelectorCommandClientError(
                "commissioning write response failed exact FC16 verification",
                category="invalid_response", envelope=envelope,
                outcome_unknown=True, serial_write_attempted=True)
        readback = envelope.get("readback_raw_words")
        if not isinstance(readback, list) or len(readback) != 1 or \
                isinstance(readback[0], bool) or not isinstance(readback[0], int):
            raise PcuSelectorCommandClientError(
                "commissioning write response lacks valid immediate readback",
                category="invalid_response", envelope=envelope,
                outcome_unknown=True, serial_write_attempted=True)
        return envelope


class EmsControllerHandoverClient:
    """Read/action client for coordinated autonomous EMS manual handover."""

    def __init__(self, *, address: str = "127.0.0.1", port: int = 18090,
                 config_token_file: str | Path,
                 status_token_file: str | Path | None = None,
                 device_id: str = "inverter_home",
                 network_timeout_s: float = 5.0,
                 use_tls: bool = False, ca_file: str | None = None):
        if not use_tls and not is_loopback_host(address):
            raise PcuCommissioningError(
                "plaintext controller handover endpoint must be loopback",
                category="configuration_error")
        try:
            self._token = load_owner_only_token(config_token_file)
            self._status_token = (
                load_owner_only_token(status_token_file)
                if status_token_file is not None else self._token)
        except TokenFileError as exc:
            raise PcuCommissioningError(
                f"controller token invalid: {exc}",
                category="configuration_error") from exc
        self.address = address
        self.port = int(port)
        self.device_id = device_id
        self.network_timeout_s = float(network_timeout_s)
        self.use_tls = bool(use_tls)
        self.ca_file = ca_file
        self._ssl_context = None
        if use_tls:
            try:
                self._ssl_context = ssl.create_default_context(cafile=ca_file)
                self._ssl_context.check_hostname = True
                self._ssl_context.verify_mode = ssl.CERT_REQUIRED
            except (OSError, ssl.SSLError) as exc:
                raise PcuCommissioningError(
                    f"controller handover TLS configuration invalid: {exc}",
                    category="configuration_error") from exc

    def _request(self, method: str, path: str,
                 payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        body = None if payload is None else json.dumps(
            dict(payload), separators=(",", ":")).encode("utf-8")
        bearer = (self._status_token
                  if method == "GET" and path == "/v1/status"
                  else self._token)
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {bearer}",
            "Connection": "close",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection = None
        try:
            if self.use_tls:
                connection = http.client.HTTPSConnection(
                    self.address, self.port, timeout=self.network_timeout_s,
                    context=self._ssl_context)
            else:
                connection = http.client.HTTPConnection(
                    self.address, self.port, timeout=self.network_timeout_s)
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read(262145)
            status = response.status
        except (socket.timeout, TimeoutError) as exc:
            raise PcuCommissioningError(
                f"controller handover timeout: {exc}",
                category="controller_handover_unavailable") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise PcuCommissioningError(
                f"controller handover transport failure: "
                f"{type(exc).__name__}: {exc}",
                category="controller_handover_unavailable") from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        if len(raw) > 262144:
            raise PcuCommissioningError(
                "controller handover response exceeded bound",
                category="controller_handover_invalid_response")
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise PcuCommissioningError(
                "controller handover returned invalid JSON",
                category="controller_handover_invalid_response") from exc
        if not isinstance(envelope, dict):
            raise PcuCommissioningError(
                "controller handover response must be a JSON object",
                category="controller_handover_invalid_response")
        if method == "GET" and path == "/v1/status":
            if status != 200:
                category = str(envelope.get("error") or
                               "controller_status_failed")
                raise PcuCommissioningError(
                    str(envelope.get("message") or category),
                    category=category)
            return envelope
        if status != 200 or envelope.get("request_status") != "success":
            category = str(envelope.get("error_category") or
                           envelope.get("error") or "controller_action_failed")
            raise PcuCommissioningError(
                str(envelope.get("message") or envelope.get("error") or category),
                category=category)
        return envelope

    def status(self) -> dict[str, Any]:
        return self._request("GET", "/v1/status")

    def manual_control(self, *, already_manual: bool = False) -> dict[str, Any]:
        status = self.status()
        execution = status.get("execution") if isinstance(status, dict) else None
        state = _status_state(status)
        if state == "manual_ownership" and not _execution_ownership_held(execution):
            return {
                "performed": False, "state": state,
                "reason": "already_manual_ownership",
                "status": status,
            }
        result = self._request("POST", "/v1/actions/manual-control", {})
        execution_after = result.get("execution")
        if _status_state(result) != "manual_ownership" or \
                _execution_ownership_held(execution_after):
            raise PcuCommissioningError(
                "controller did not complete explicit manual ownership handover",
                category="controller_handover_incomplete")
        return {
            "performed": True,
            "state": result.get("state"),
            "ownership_released": True,
            "restoration_preserved": _restoration_fields(result),
            "status": result,
        }

    def resume_autonomous(self) -> dict[str, Any]:
        status = self.status()
        profile = status.get("configuration") or status.get("profile") or {}
        desired = status.get("profile", {}).get("desired") if isinstance(
            status.get("profile"), dict) else None
        actual = profile.get("actual")
        desired_cfg = profile.get("desired")
        expected = {"mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
                    "timeout_s": 0, "timeout_action": 0}
        if _normalize_profile(desired) != expected or \
                _normalize_profile(desired_cfg) != expected or \
                _normalize_profile(actual) != expected:
            raise PcuCommissioningError(
                "EMS desired/actual profile differs from permanent "
                "Passive 3/0/100/400; refusing autonomous resume",
                category="ems_profile_mismatch")
        before = _restoration_fields(status)
        result = self._request("POST", "/v1/actions/start", {})
        execution = result.get("execution") or {}
        consistency = evaluate_optional_readiness_consistency(execution)
        if _status_state(result) != "active_regulation" or \
                not consistency.get("ready"):
            raise PcuCommissioningError(
                "autonomous EMS did not return to verified active_regulation "
                "with regulation_confirmed and ready optional operations: " +
                ", ".join(consistency.get("blockers") or ["not_confirmed"]),
                category="ems_resume_incomplete",
                blockers=list(consistency.get("blockers") or []))
        if result.get("physical_transmission") is True:
            raise PcuCommissioningError(
                "EMS resume unexpectedly reported physical transmission",
                category="ems_resume_physical_write")
        after = _restoration_fields(result)
        if before.get("restoration_required") != after.get("restoration_required") or \
                before.get("restoration_verified") != after.get("restoration_verified"):
            raise PcuCommissioningError(
                "EMS restoration obligation changed during ownership resume",
                category="ems_restoration_changed")
        return {
            "resumed": True,
            "state": result.get("state"),
            "profile": expected,
            "physical_transmission": False,
            "restoration_obligation_preserved": True,
            "restoration": after,
            "status": result,
        }


def _execution_ownership_held(execution: Any) -> bool:
    if not isinstance(execution, Mapping):
        return False
    if "ownership_held" in execution:
        return bool(execution.get("ownership_held"))
    ownership = execution.get("ownership")
    if isinstance(ownership, Mapping):
        if "held" in ownership:
            return bool(ownership.get("held"))
        if "lease" in ownership:
            return ownership.get("lease") is not None
    return False


def _status_state(status: Any) -> str | None:
    if not isinstance(status, Mapping):
        return None
    if isinstance(status.get("state"), str):
        return status.get("state")
    execution = status.get("execution")
    if isinstance(execution, Mapping) and isinstance(execution.get("state"), str):
        return execution.get("state")
    if isinstance(execution, Mapping):
        current = execution.get("current_status")
        if isinstance(current, Mapping) and isinstance(current.get("state"), str):
            return current.get("state")
    return None


def _restoration_fields(source: Mapping[str, Any]) -> dict[str, Any]:
    execution = source.get("execution") if isinstance(source.get("execution"), Mapping) else source
    if not isinstance(execution, Mapping):
        return {}
    original = execution.get("original_snapshot")
    return {
        "restoration_required": execution.get("restoration_required"),
        "restoration_verified": execution.get("restoration_verified"),
        "original_snapshot_present": bool(
            original.get("present")) if isinstance(original, Mapping) else None,
        "original_snapshot_digest": (
            original.get("digest") if isinstance(original, Mapping) else None),
    }


def _normalize_profile(profile: Any) -> dict[str, int] | None:
    if not isinstance(profile, Mapping):
        return None
    expected_keys = ("mode", "gdes_w", "blo_w", "bup_w",
                     "timeout_s", "timeout_action")
    try:
        return {key: int(profile[key]) for key in expected_keys}
    except (KeyError, TypeError, ValueError):
        return None


def _adjacent_blocks_snapshot(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    blocks = snapshot.get("blocks") if isinstance(snapshot, Mapping) else {}
    blocks = blocks if isinstance(blocks, Mapping) else {}
    names = (
        "battery", "bms_realtime", "bms_alarms", "battery_current_limits",
        "energy_storage_mode", "passive_timeout_action", "passive_schedule",
        "fault_words_1_18", "fault_words_19_30", "state",
        "pcu_selector", "pcu_state_temperature", "pcu_electrical",
    )
    result = {}
    for name in names:
        block = blocks.get(name)
        if not isinstance(block, Mapping):
            continue
        result[name] = {
            key: block.get(key) for key in (
                "address", "count", "raw_words", "outcome", "fresh",
                "request_started_at", "response_received_at", "latency_ms",
                "error", "error_category", "selector_check")
            if key in block or key in ("address", "count", "raw_words", "outcome",
                                       "fresh", "request_started_at",
                                       "response_received_at")
        }
    return {
        "sequence": snapshot.get("sequence"),
        "generated_at": snapshot.get("generated_at"),
        "cycle_started_at": snapshot.get("cycle_started_at"),
        "cycle_completed_at": snapshot.get("cycle_completed_at"),
        "communication_outcome": snapshot.get("communication_outcome"),
        "blocks": result,
    }


def _i16(word: int) -> int:
    word = int(word) & 0xFFFF
    return word - 0x10000 if word >= 0x8000 else word


def build_pcu_energy_balance(
        transaction_result: Mapping[str, Any],
        adjacent_telemetry: list[Mapping[str, Any]] | None) -> dict[str, Any]:
    """Compare inverter battery and PCU low-side values without overclaiming.

    The comparison is descriptive only: PCU captures are sequential, the
    battery/BMS block is from a different acquisition cycle, PCU power is
    quantized at 10 W/LSB and no PCU high-side current/power or conversion
    efficiency is documented.  Residuals are apparent differences, not
    conversion losses.
    """
    modules_result = transaction_result.get("modules")
    modules_result = modules_result if isinstance(modules_result, Mapping) else {}
    pcu = {}
    capture_times = []
    for key in ("1", "2"):
        module = modules_result.get(key)
        if not isinstance(module, Mapping):
            pcu[key] = None
            continue
        electrical = module.get("electrical")
        electrical = electrical if isinstance(electrical, Mapping) else {}
        raw = electrical.get("raw_words") if isinstance(
            electrical.get("raw_words"), list) else None
        lv_v = electrical.get("lv_voltage_v")
        lv_i = electrical.get("lv_current_a")
        lv_p = electrical.get("lv_power_w")
        vi = (round(float(lv_v) * float(lv_i), 4)
              if lv_v is not None and lv_i is not None else None)
        pcu[key] = {
            "module_key": int(key),
            "capture_order": list(module.get("capture_order") or []),
            "captured_at": module.get("captured_at"),
            "electrical_raw_words": raw,
            "lv_voltage_v": lv_v,
            "lv_current_a": lv_i,
            "lv_power_w": lv_p,
            "lv_voltage_times_current_w": vi,
            "request_started_at": electrical.get("request_started_at"),
            "response_received_at": electrical.get("response_received_at"),
            "latency_ms": electrical.get("latency_ms"),
        }
        if electrical.get("response_received_at"):
            try:
                capture_times.append(_parse_ts(electrical["response_received_at"]))
            except ValueError:
                pass
    # Find the battery block sample in adjacent owner snapshots closest to the
    # PCU capture window, preserving its actual timestamp.
    policy_timestamp = None
    if capture_times:
        policy_timestamp = sum(
            (dt.timestamp() for dt in capture_times),
            start=0.0) / len(capture_times)
    battery_candidate = None
    best_distance = None
    for snapshot in adjacent_telemetry or []:
        blocks = snapshot.get("blocks") if isinstance(snapshot, Mapping) else {}
        battery = blocks.get("battery") if isinstance(blocks, Mapping) else None
        if not isinstance(battery, Mapping) or \
                battery.get("outcome") != "success" or \
                not isinstance(battery.get("raw_words"), list) or \
                len(battery["raw_words"]) < 6:
            continue
        ts_text = battery.get("response_received_at") or snapshot.get("generated_at")
        try:
            ts = _parse_ts(ts_text)
        except ValueError:
            ts = None
        distance = abs(ts.timestamp() - policy_timestamp) \
            if ts is not None and policy_timestamp is not None else 0.0
        if best_distance is None or distance < best_distance:
            best_distance = distance
            battery_candidate = {
                "adjacent_snapshot_sequence": snapshot.get("sequence"),
                "snapshot_generated_at": snapshot.get("generated_at"),
                "request_started_at": battery.get("request_started_at"),
                "response_received_at": battery.get("response_received_at"),
                "latency_ms": battery.get("latency_ms"),
                "raw_words": list(battery.get("raw_words") or []),
                "sample_or_cycle_timestamp": ts_text,
            }
    battery_decoded = None
    if battery_candidate is not None:
        raw = battery_candidate["raw_words"]
        battery_decoded = {
            "voltage_v": round(int(raw[0]) * 0.1, 3),
            "current_a": round(_i16(raw[1]) * 0.01, 4),
            "power_w": round(_i16(raw[2]) * 10.0, 3),
            "temperature_c": round(_i16(raw[3]) * 1.0, 3),
            "soc_pct": round(int(raw[4]) * 1.0, 3),
            "soh_pct": round(int(raw[5]) * 1.0, 3),
        }
    battery_power = battery_decoded["power_w"] if battery_decoded else None
    pcu_powers = [pcu[key]["lv_power_w"] for key in ("1", "2")
                  if pcu.get(key) and pcu[key]["lv_power_w"] is not None]
    pcu_vi = [pcu[key]["lv_voltage_times_current_w"] for key in ("1", "2")
              if pcu.get(key) and
              pcu[key]["lv_voltage_times_current_w"] is not None]
    power_sum = round(sum(float(v) for v in pcu_powers), 4) \
        if len(pcu_powers) == 2 else None
    vi_sum = round(sum(float(v) for v in pcu_vi), 4) \
        if len(pcu_vi) == 2 else None
    residual_power = (round(float(battery_power) - power_sum, 4)
                      if battery_power is not None and power_sum is not None
                      else None)
    residual_vi = (round(float(battery_power) - vi_sum, 4)
                   if battery_power is not None and vi_sum is not None
                   else None)
    skew_s = None
    if battery_candidate and battery_candidate.get("response_received_at") and \
            capture_times:
        try:
            battery_ts = _parse_ts(
                battery_candidate["response_received_at"]).timestamp()
            all_ts = [dt.timestamp() for dt in capture_times] + [battery_ts]
            skew_s = round(max(all_ts) - min(all_ts), 3)
        except ValueError:
            skew_s = None
    return {
        "contract": PCU_COMMISSIONING_ENERGY_BALANCE_CONTRACT,
        "inverter_battery": {
            "sample": battery_candidate,
            "decoded": battery_decoded,
            "power_w": battery_power,
        },
        "pcu_modules": pcu,
        "pcu_lv_power_sum_w": power_sum,
        "pcu_lv_voltage_times_current_sum_w": vi_sum,
        "residual_inverter_minus_pcu_lv_power_sum_w": residual_power,
        "residual_inverter_minus_pcu_lv_vi_sum_w": residual_vi,
        "apparent_residual": {
            "definition": (
                "inverter battery power minus the sum of PCU 1 and PCU 2 "
                "low-side power (or low-side V*I where reported); descriptive "
                "only, not conversion loss or efficiency"),
            "power_word_residual_w": residual_power,
            "low_side_vi_residual_w": residual_vi,
            "not_conversion_loss": True,
            "not_efficiency": True,
        },
        "timing": {
            "pcu1_captured_at": pcu["1"]["response_received_at"] if pcu.get("1") else None,
            "pcu2_captured_at": pcu["2"]["response_received_at"] if pcu.get("2") else None,
            "battery_response_received_at": (
                battery_candidate.get("response_received_at")
                if battery_candidate else None),
            "max_observed_skew_s": skew_s,
            "sequential_not_simultaneous": True,
        },
        "resolution": {
            "pcu_lv_power_w_per_lsb": 10.0,
            "pcu_lv_current_a_per_lsb": 0.1,
            "pcu_lv_voltage_v_per_lsb": 0.1,
            "battery_power_w_per_lsb": 10.0,
            "battery_current_a_per_lsb": 0.01,
            "battery_voltage_v_per_lsb": 0.1,
            "quantization_note": (
                "PCU low-side V*I can quantize to 0 W at 10 W/LSB; raw words "
                "remain authoritative"),
        },
        "limitations": [
            "PCU 1 and PCU 2 are sequential one-shot captures, not simultaneous samples.",
            "Inverter battery block comes from an adjacent acquisition cycle, not the same Modbus transaction.",
            "PCU low-side power resolution is 10 W/LSB; V*I is derived from quantized voltage/current words.",
            "No PCU high-side current/power or conversion-efficiency register is documented; the apparent residual must not be interpreted as conversion loss or efficiency.",
            "Module low-side aggregate scope remains unresolved; the comparison does not claim the sum explains total battery charging power.",
        ],
        "raw_evidence_preserved": True,
    }


class PcuLiveCommissioningCoordinator:
    """Coordinate EMS handover, bounded selector writes and durable recovery."""

    def __init__(self, *, owner: Any,
                 authorization: PcuCommissioningAuthorization,
                 command_client: PcuSelectorCommandClient,
                 journal: SelectorRestorationJournal,
                 controller_handover: EmsControllerHandoverClient | Any | None = None,
                 wall_clock: Any | None = None,
                 clock: Any = time.monotonic,
                 max_cycles: int = 96,
                 ttl_s: float = 120.0,
                 audit_journal: PcuSelectorAuditJournal | None = None,
                 audit_event_sink=None):
        self.owner = owner
        self.authorization = authorization
        self.command_client = command_client
        self.journal = journal
        self.controller_handover = controller_handover
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.clock = clock
        self.max_cycles = int(max_cycles)
        self.ttl_s = float(ttl_s)
        if audit_journal is not None:
            self.journal.set_audit_journal(audit_journal)
        if audit_event_sink is None:
            audit_event_sink = getattr(
                owner, "_emit_selector_audit_entry", None)
        if callable(audit_event_sink):
            self.journal.set_audit_event_sink(audit_event_sink)

    def _now(self) -> datetime:
        return _utc(self.wall_clock())

    def _blocked(self, category: str, message: str,
                 **extra: Any) -> dict[str, Any]:
        return {
            "contract": PCU_COMMISSIONING_CONTRACT,
            "request_status": "failure",
            "outcome": category,
            "error_category": category,
            "message": message,
            "ok": False,
            "blockers": [category],
            "physical_write_authorized": False,
            "no_automatic_retry": True,
            **extra,
        }

    def _active_gateway_leases(self) -> list[dict[str, Any]]:
        status = self.command_client.ownership_status()
        active = status.get("active_leases")
        if isinstance(active, list):
            return [dict(item) for item in active if isinstance(item, Mapping)]
        active_map = status.get("active")
        if isinstance(active_map, Mapping):
            return [dict(item) for item in active_map.values()
                    if isinstance(item, Mapping)]
        return []

    def _coordinate_gateway_ownership(self) -> tuple[bool, dict[str, Any], dict[str, Any] | None]:
        leases = self._active_gateway_leases()
        handover_info = None
        if leases:
            if any(lease.get("mode") != "autonomous_control" for lease in leases):
                return False, {
                    "blocker": "gateway_command_ownership_conflict",
                    "active_leases": leases,
                    "message": "An active manual/commissioning lease conflicts; "
                               "no ownership bypass or takeover is performed",
                }, None
            if self.controller_handover is None:
                return False, {
                    "blocker": "controller_handover_required",
                    "active_leases": leases,
                    "message": "Autonomous EMS gateway ownership is active; "
                               "coordinated manual-control handover is required",
                }, None
            try:
                handover_info = self.controller_handover.manual_control()
            except Exception as exc:
                return False, {
                    "blocker": getattr(exc, "category",
                                       "controller_handover_failed"),
                    "message": str(exc),
                    "active_leases": leases,
                }, None
            leases_after = self._active_gateway_leases()
            if leases_after:
                return False, {
                    "blocker": "gateway_command_ownership_not_released",
                    "active_leases": leases_after,
                    "message": "Controller handover did not release the active "
                               "gateway command ownership lease",
                }, handover_info
        elif self.controller_handover is not None:
            try:
                status = self.controller_handover.status()
                state = _status_state(status)
                execution = status.get("execution") if isinstance(status, dict) else None
                if state == "active_regulation" or _execution_ownership_held(execution):
                    handover_info = self.controller_handover.manual_control()
            except Exception as exc:
                return False, {
                    "blocker": getattr(exc, "category",
                                       "controller_status_unavailable"),
                    "message": str(exc),
                }, None
        return True, {"active_leases": leases}, handover_info

    def _release_commissioning_ownership(self) -> dict[str, Any] | None:
        try:
            return self.command_client.release_ownership(
                reason="PCU commissioning transaction complete")
        except Exception as exc:
            return {"release_failed": True, "category": getattr(exc, "category", None),
                    "message": str(exc)}

    def _resume_ems_if_needed(self, handover_info: Mapping[str, Any] | None,
                              journal_record: Mapping[str, Any] | None,
                              blockers: list[str]) -> dict[str, Any] | None:
        if not isinstance(handover_info, Mapping) or \
                not handover_info.get("performed"):
            return None
        if journal_record is not None and (
                journal_record.get("restoration_required") is True or
                not SelectorRestorationJournal.is_terminal(journal_record)):
            blockers.append("pcu_restoration_required_ems_kept_manual")
            return {
                "resumed": False,
                "reason": "selector restoration not verified; autonomous EMS "
                          "resume withheld",
            }
        if self.controller_handover is None:
            return None
        try:
            return self.controller_handover.resume_autonomous()
        except Exception as exc:
            blockers.append(getattr(exc, "category", "ems_resume_failed"))
            return {
                "resumed": False,
                "error_category": getattr(exc, "category", "ems_resume_failed"),
                "error": str(exc),
            }

    def preflight(self) -> dict[str, Any]:
        blockers: list[str] = []
        details: dict[str, Any] = {}
        try:
            self.authorization.require_valid(self._now())
        except PcuCommissioningError as exc:
            blockers.append(exc.category)
        try:
            journal = self.journal.load()
            details["journal"] = journal
            if journal is not None and not self.journal.is_terminal(journal):
                blockers.append("pcu_restoration_journal_pending")
        except PcuCommissioningError as exc:
            blockers.append(exc.category)
            details["journal"] = None
        try:
            leases = self._active_gateway_leases()
            details["active_gateway_leases"] = leases
            # Active autonomous lease is expected and coordinate-able; a
            # conflicting manual/commissioning lease is not.
            if any(lease.get("mode") != "autonomous_control" for lease in leases):
                blockers.append("gateway_command_ownership_conflict")
        except Exception as exc:
            blockers.append(getattr(exc, "category", "ownership_status_unavailable"))
            details["ownership_error"] = str(exc)
        if self.controller_handover is not None:
            try:
                status = self.controller_handover.status()
                details["controller_status"] = {
                    "state": _status_state(status),
                    "configuration": status.get("configuration"),
                    "restoration": _restoration_fields(status),
                }
                profile = status.get("configuration") or {}
                expected = {"mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
                            "timeout_s": 0, "timeout_action": 0}
                if _normalize_profile(profile.get("desired")) != expected or \
                        _normalize_profile(profile.get("actual")) != expected:
                    blockers.append("ems_profile_mismatch")
            except Exception as exc:
                blockers.append(getattr(exc, "category",
                                        "controller_status_unavailable"))
                details["controller_error"] = str(exc)
        details["authorization"] = self.authorization.public_dict()
        details["blockers"] = list(dict.fromkeys(blockers))
        return {
            "contract": PCU_COMMISSIONING_CONTRACT,
            "ready": not blockers,
            **details,
        }

    def run(self) -> dict[str, Any]:
        blockers: list[str] = []
        try:
            self.authorization.require_valid(self._now())
        except PcuCommissioningError as exc:
            return self._blocked(exc.category, str(exc))
        try:
            pending = self.journal.load()
            if pending is not None and not self.journal.is_terminal(pending):
                return self._blocked(
                    "pcu_restoration_journal_pending",
                    "A previous selector transaction has an unresolved "
                    "restoration journal; run recovery under supervision first",
                    journal=pending)
        except PcuCommissioningError as exc:
            return self._blocked(exc.category, str(exc))
        ok, ownership_info, handover_info = self._coordinate_gateway_ownership()
        if not ok:
            return self._blocked(
                ownership_info["blocker"],
                ownership_info.get("message", "ownership coordination failed"),
                gateway_ownership=ownership_info,
                controller_handover=handover_info)
        transaction_id = f"pcu-live-{uuid.uuid4()}"
        owner_id = (f"pcu-commissioning:{self.authorization.authorization_id}:"
                    f"{transaction_id[-12:]}")
        lease_acquired = False
        journal_created = False
        journal_record = None
        transaction_result = None
        adjacent: list[dict[str, Any]] = []
        try:
            acquired = self.command_client.acquire_ownership(
                owner_id=owner_id, ttl_s=self.ttl_s,
                reason="single supervised ARI PCU 2 investigation")
            lease_acquired = True
            gateway_ownership = {
                "lease": acquired.get("ownership"),
                "renewed": acquired.get("renewed"),
                "mode": PCU_COMMISSIONING_MODE,
            }
            source_tx = {"instance": None}

            def before_step(action: Mapping[str, Any]) -> None:
                nonlocal journal_created
                if action.get("name") != "select_pcu2":
                    return
                self.authorization.require_valid(self._now())
                tx = source_tx["instance"]
                modules = getattr(tx, "_modules", {})
                original = modules.get(str(self.authorization.original_selector), {})
                identity = original.get("identity") if isinstance(original, Mapping) else None
                if not isinstance(identity, Mapping) or \
                        identity.get("raw_words") != \
                        self.authorization.expected_pcu1_identity_raw_words:
                    raise PcuCommissioningError(
                        "PCU 1 identity does not match the Stage 1 authorization "
                        "baseline", category="pcu1_identity_preflight_mismatch")
                if getattr(tx, "_population_value", None) != \
                        self.authorization.expected_population:
                    raise PcuCommissioningError(
                        "online PCU population does not match the authorized "
                        "baseline of two", category="pcu_population_preflight_mismatch")
                if getattr(tx, "_original_value", None) != \
                        self.authorization.original_selector:
                    raise PcuCommissioningError(
                        "original selector does not match authorized selector 1",
                        category="pcu_selector_preflight_mismatch")
                if not journal_created:
                    nonlocal_journal = self.journal.begin_transaction(
                        transaction_id=transaction_id,
                        authorization=self.authorization,
                        original_selector=self.authorization.original_selector,
                        population=self.authorization.expected_population,
                        original_identity_raw_words=list(
                            identity["raw_words"]),
                        now=self._now())
                    journal_created = True

            def write_selector(value: int) -> Any:
                if value not in PCU_SELECTOR_ALLOWED_VALUES:
                    exc = PcuCommissioningError(
                        "selector value outside the authorized [1, 2] set",
                        category="value_not_allowed")
                    exc.serial_write_attempted = False
                    raise exc
                if not journal_created:
                    exc = PcuCommissioningError(
                        "durable selector restoration journal was not created "
                        "before transmission",
                        category="pcu_restoration_journal_missing")
                    exc.serial_write_attempted = False
                    raise exc
                action = ("select_target" if value == self.authorization.target_selector
                          else "restore_original")
                try:
                    self.journal.reserve_selector_write(
                        transaction_id=transaction_id, value=value, action=action,
                        now=self._now())
                except Exception as exc:
                    exc.serial_write_attempted = False
                    raise
                # Validate/renew ownership before transmission; never auto-retry.
                try:
                    self.command_client.renew_ownership(
                        ttl_s=self.ttl_s,
                        reason="pre-dispatch commissioning ownership validation")
                except Exception as exc:
                    exc.serial_write_attempted = False
                    self.journal.record_selector_write_outcome(
                        transaction_id=transaction_id, value=value,
                        action=action, outcome="ownership_not_valid",
                        write_acknowledged=False, outcome_unknown=False,
                        definitely_not_transmitted=True,
                        serial_write_attempted=False,
                        error=str(exc),
                        error_category=getattr(exc, "category", "ownership_error"),
                        now=self._now())
                    raise
                try:
                    envelope = self.command_client.write_selector(
                        value, request_id=f"{transaction_id}-selector-{value}")
                except Exception as exc:
                    outcome_unknown = bool(getattr(exc, "outcome_unknown", True))
                    serial_attempted = getattr(exc, "serial_write_attempted", None)
                    definitely_not = serial_attempted is False or (
                        not outcome_unknown and
                        getattr(exc, "category", None) in (
                            "value_not_allowed", "commissioning_write_limit_exceeded",
                            "command_ownership_missing", "command_ownership_expired",
                            "command_ownership_revoked", "command_ownership_mismatch",
                            "command_credential_scope_mismatch",
                            "register_not_allowed", "function_not_allowed",
                            "gateway_unavailable", "gateway_busy"))
                    self.journal.record_selector_write_outcome(
                        transaction_id=transaction_id, value=value,
                        action=action,
                        outcome=str(getattr(exc, "category", "write_failed")),
                        write_acknowledged=False,
                        outcome_unknown=outcome_unknown,
                        definitely_not_transmitted=definitely_not,
                        serial_write_attempted=serial_attempted,
                        error=str(exc),
                        error_category=getattr(exc, "category", "write_failed"),
                        raw_request_hex=getattr(exc, "raw_request_hex", None),
                        raw_response_hex=getattr(exc, "raw_response_hex", None),
                        now=self._now())
                    raise
                self.journal.record_selector_write_outcome(
                    transaction_id=transaction_id, value=value, action=action,
                    outcome=str(envelope.get("outcome") or "write_acknowledged"),
                    write_acknowledged=bool(envelope.get("write_acknowledged")),
                    outcome_unknown=bool(envelope.get("outcome_unknown")),
                    definitely_not_transmitted=False,
                    serial_write_attempted=True,
                    raw_request_hex=envelope.get("raw_request_hex"),
                    raw_response_hex=envelope.get("raw_response_hex"),
                    readback_raw_words=envelope.get("readback_raw_words"),
                    readback_match=envelope.get("readback_match"),
                    now=self._now())
                return envelope

            tx = PcuInvestigationTransaction(
                transport=self.owner.transport,
                write_selector=write_selector,
                offline=False,
                live_authorization=self.authorization,
                before_step=before_step,
                transaction_id=transaction_id,
                wall_clock=self.wall_clock,
                clock=self.clock)
            source_tx["instance"] = tx
            # Advance the existing owner cycle-by-cycle under the owner's
            # single cycle-driver coordination.  When run_forever is active it
            # remains the only cycle driver (commissioning only queues the
            # transaction and waits for scheduled cycles); when no runner is
            # active the owner explicitly delegates one commissioning driver
            # slot.  Essential/protection-first scheduling and all safety gates
            # are unchanged; no cycle is run concurrently or ahead of cadence.
            before_snapshot = self.owner.snapshot()
            adjacent.append(_adjacent_blocks_snapshot(before_snapshot))

            def record_adjacent_cycle(snapshot: Mapping[str, Any]) -> None:
                adjacent.append(_adjacent_blocks_snapshot(snapshot))

            drive = getattr(self.owner, "drive_pcu_investigation", None)
            if callable(drive):
                drive(tx, max_cycles=self.max_cycles,
                      on_cycle=record_adjacent_cycle,
                      cycle_pause_s=0.05)
            else:  # compatibility fallback for synthetic test owners
                self.owner.queue_pcu_investigation(tx)
                cycles = 0
                while getattr(self.owner, "_pcu_investigation", None) is not None and \
                        cycles < self.max_cycles:
                    snapshot = self.owner.run_cycle()
                    record_adjacent_cycle(snapshot)
                    cycles += 1
                    time.sleep(0.05)
                if getattr(self.owner, "_pcu_investigation", None) is not None:
                    tx.interrupt("max_cycles_exhausted", can_restore=False)
                    if callable(getattr(
                            self.owner, "_finish_pcu_investigation_if_done", None)):
                        self.owner._finish_pcu_investigation_if_done()
            transaction_result = tx.result or getattr(
                self.owner, "_pcu_investigation_result", None)
            final_snapshot = self.owner.snapshot()
            adjacent.append(_adjacent_blocks_snapshot(final_snapshot))
            # Deduplicate adjacent snapshots by (sequence, cycle_completed_at).
            unique = {}
            for item in adjacent:
                key = (item.get("sequence"), item.get("cycle_started_at"),
                       item.get("cycle_completed_at"))
                if key not in unique:
                    unique[key] = item
            adjacent = list(unique.values())
            # Update durable journal with fresh post-transaction verification.
            if journal_created and transaction_result is not None:
                journal_record = self.journal.load()
                restored_selector = _step_raw_words(
                    transaction_result, "restored_selector")
                restored_identity = _step_raw_words(
                    transaction_result, "restored_identity")
                verification = transaction_result.get("verification") or {}
                original_identity = self.authorization.expected_pcu1_identity_raw_words
                selector_ok = (restored_selector == [self.authorization.original_selector])
                identity_ok = (restored_identity == original_identity)
                if selector_ok and identity_ok:
                    journal_record = self.journal.record_verification(
                        transaction_id=transaction_id,
                        stage="post_transaction",
                        selector_raw_words=restored_selector,
                        selector_matches_original=True,
                        identity_raw_words=restored_identity,
                        identity_matches_original=True,
                        now=self._now())
                elif verification.get("original_selector_after_restore") is not True or \
                        verification.get("original_identity_after_restore_matches") is not True:
                    if int((journal_record or {}).get("selector_writes_used") or 0) == 0:
                        journal_record = self.journal.mark_aborted_no_selector_write(
                            transaction_id=transaction_id,
                            reason=str(transaction_result.get("outcome")),
                            now=self._now())
                    else:
                        journal_record = self.journal.mark_interrupted(
                            transaction_id=transaction_id,
                            reason=(
                                "transaction outcome "
                                f"{transaction_result.get('outcome')}; restoration "
                                "not verified"),
                            now=self._now())
                else:
                    journal_record = self.journal.load()
        except Exception as exc:
            if journal_created:
                try:
                    current = self.journal.load()
                    if current is not None and not self.journal.is_terminal(current):
                        journal_record = self.journal.mark_interrupted(
                            transaction_id=transaction_id,
                            reason=f"{type(exc).__name__}: {exc}",
                            now=self._now())
                except Exception:
                    pass
            blockers.append(getattr(exc, "category", "commissioning_failed"))
            result = self._blocked(
                getattr(exc, "category", "commissioning_failed"),
                str(exc), gateway_ownership=gateway_ownership if lease_acquired
                else ownership_info, controller_handover=handover_info)
        else:
            result = None
        release_info = self._release_commissioning_ownership() if lease_acquired else None
        if journal_record is None:
            try:
                journal_record = self.journal.load()
            except Exception:
                journal_record = None
        if result is None:
            if transaction_result is None:
                blockers.append("pcu_transaction_missing_result")
                result = self._blocked(
                    "pcu_transaction_missing_result",
                    "PCU investigation transaction produced no result",
                    gateway_ownership=gateway_ownership,
                    controller_handover=handover_info)
            else:
                journal_pending = bool(
                    journal_record and not self.journal.is_terminal(journal_record))
                if journal_pending:
                    blockers.append("pcu_restoration_required")
                if transaction_result.get("ok") is not True:
                    for err in transaction_result.get("errors") or []:
                        if isinstance(err, Mapping) and err.get("category") and \
                                err["category"] not in blockers:
                            blockers.append(str(err["category"]))
                controller_resume = self._resume_ems_if_needed(
                    handover_info, journal_record, blockers)
                final_snapshot = self.owner.snapshot()
                adjacent.append(_adjacent_blocks_snapshot(final_snapshot))
                energy_balance = build_pcu_energy_balance(
                    transaction_result, adjacent)
                result = {
                    **transaction_result,
                    "request_status": ("success" if transaction_result.get("ok")
                                       else "failure"),
                    "contract": PCU_COMMISSIONING_CONTRACT,
                    "commissioning": {
                        "authorization": self.authorization.public_dict(),
                        "gateway_ownership": gateway_ownership,
                        "ownership_release": release_info,
                        "controller_handover": handover_info,
                        "controller_resume": controller_resume,
                        "selector_restoration_journal": {
                            "path_name": self.journal.path.name,
                            "record": journal_record,
                            "pending_restoration": journal_pending,
                            "independent_of_ems_restoration_obligation": True,
                        },
                        "selector_audit": self.journal.audit_status(),
                        "adjacent_telemetry": adjacent,
                        "energy_balance": energy_balance,
                        "blockers": list(dict.fromkeys(blockers)),
                    },
                    "adjacent_telemetry": adjacent,
                    "energy_balance": energy_balance,
                }
                # Publish the consolidated commissioning result through the
                # existing owner snapshot (no additional device request).
                if hasattr(self.owner, "_pcu_investigation_result"):
                    self.owner._pcu_investigation_result = result
                    republish = getattr(self.owner, "republish_snapshot", None)
                    if callable(republish):
                        try:
                            republish()
                        except Exception:
                            pass
        return result

    def recover_pending_restoration(self) -> dict[str, Any]:
        """Operator-supervised recovery for a crash/interrupted journal.

        Reads selector + original identity first.  If already restored, clears
        only after verification.  Otherwise consumes at most the remaining
        one restoration write (max two selector writes per transaction) with
        durable reservation before transmission; no automatic retry.
        """
        try:
            self.authorization.require_valid(self._now())
            record = self.journal.load()
        except PcuCommissioningError as exc:
            return self._blocked(exc.category, str(exc))
        if record is None or self.journal.is_terminal(record):
            return {
                "contract": PCU_COMMISSIONING_CONTRACT,
                "request_status": "success",
                "outcome": "no_pending_restoration",
                "ok": True,
                "recovery_required": False,
                "journal": record,
            }
        transaction_id = record["transaction_id"]
        original_identity = list(record.get("original_identity_raw_words") or [])
        if self.authorization.expected_pcu1_identity_raw_words != original_identity:
            return self._blocked(
                "pcu1_identity_preflight_mismatch",
                "current authorization does not bind the journal's original "
                "PCU 1 identity", journal=record)
        ok, ownership_info, handover_info = self._coordinate_gateway_ownership()
        if not ok:
            return self._blocked(
                ownership_info["blocker"],
                ownership_info.get("message", "ownership coordination failed"),
                gateway_ownership=ownership_info,
                controller_handover=handover_info,
                journal=record)
        lease_acquired = False
        blockers: list[str] = []
        recovery_reads = []
        write_result = None
        try:
            owner_id = (f"pcu-commissioning-recovery:"
                        f"{self.authorization.authorization_id}:"
                        f"{uuid.uuid4().hex[:8]}")
            acquired = self.command_client.acquire_ownership(
                owner_id=owner_id, ttl_s=self.ttl_s,
                reason="PCU selector restoration journal recovery")
            lease_acquired = True
            selector_block = self.owner.read_block_for_commissioning(
                PCU_SELECTOR_ADDRESS, 1, name="pcu_recovery_selector")
            identity_block = self.owner.read_block_for_commissioning(
                PCU_IDENTITY_ADDRESS, PCU_IDENTITY_COUNT,
                name="pcu_recovery_identity")
            recovery_reads = [
                _block_result_public(selector_block),
                _block_result_public(identity_block),
            ]
            selector_words = list(selector_block.raw or []) \
                if selector_block.outcome == "success" else None
            identity_words = list(identity_block.raw or []) \
                if identity_block.outcome == "success" else None
            selector_ok = selector_words == [record["original_selector"]]
            identity_ok = identity_words == original_identity
            if selector_ok and identity_ok:
                record = self.journal.record_verification(
                    transaction_id=transaction_id, stage="recovery_readback",
                    selector_raw_words=selector_words,
                    selector_matches_original=True,
                    identity_raw_words=identity_words,
                    identity_matches_original=True, now=self._now())
            else:
                used = int(record.get("selector_writes_used") or 0)
                if used >= PCU_SELECTOR_MAX_WRITES:
                    record = self.journal.mark_interrupted(
                        transaction_id=transaction_id,
                        reason="restoration write budget exhausted; operator "
                               "review required",
                        now=self._now())
                    blockers.append("commissioning_write_limit_exceeded")
                else:
                    record = self.journal.reserve_selector_write(
                        transaction_id=transaction_id,
                        value=int(record["original_selector"]),
                        action="restore_original_recovery", now=self._now())
                    try:
                        write_result = self.command_client.write_selector(
                            int(record["original_selector"]),
                            request_id=f"{transaction_id}-recovery-restore")
                        record = self.journal.record_selector_write_outcome(
                            transaction_id=transaction_id,
                            value=int(record["original_selector"]),
                            action="restore_original_recovery",
                            outcome=str(write_result.get("outcome") or
                                        "write_acknowledged"),
                            write_acknowledged=bool(
                                write_result.get("write_acknowledged")),
                            outcome_unknown=bool(
                                write_result.get("outcome_unknown")),
                            definitely_not_transmitted=False,
                            serial_write_attempted=True,
                            raw_request_hex=write_result.get("raw_request_hex"),
                            raw_response_hex=write_result.get("raw_response_hex"),
                            readback_raw_words=write_result.get(
                                "readback_raw_words"),
                            readback_match=write_result.get("readback_match"),
                            now=self._now())
                    except Exception as exc:
                        outcome_unknown = bool(getattr(exc, "outcome_unknown", True))
                        serial_attempted = getattr(exc, "serial_write_attempted", None)
                        definitely_not = serial_attempted is False or (
                            not outcome_unknown and
                            getattr(exc, "category", None) in (
                                "value_not_allowed",
                                "commissioning_write_limit_exceeded",
                                "command_ownership_missing",
                                "command_ownership_expired",
                                "command_ownership_revoked",
                                "command_ownership_mismatch",
                                "command_credential_scope_mismatch",
                                "register_not_allowed", "function_not_allowed",
                                "gateway_unavailable", "gateway_busy"))
                        record = self.journal.record_selector_write_outcome(
                            transaction_id=transaction_id,
                            value=int(record["original_selector"]),
                            action="restore_original_recovery",
                            outcome=str(getattr(exc, "category", "write_failed")),
                            write_acknowledged=False,
                            outcome_unknown=outcome_unknown,
                            definitely_not_transmitted=definitely_not,
                            serial_write_attempted=serial_attempted,
                            error=str(exc),
                            error_category=getattr(exc, "category", "write_failed"),
                            raw_request_hex=getattr(exc, "raw_request_hex", None),
                            raw_response_hex=getattr(exc, "raw_response_hex", None),
                            now=self._now())
                        blockers.append(getattr(exc, "category", "write_failed"))
                    # Verify after exactly one restoration attempt; no retry.
                    sel2 = self.owner.read_block_for_commissioning(
                        PCU_SELECTOR_ADDRESS, 1, name="pcu_recovery_selector_after")
                    id2 = self.owner.read_block_for_commissioning(
                        PCU_IDENTITY_ADDRESS, PCU_IDENTITY_COUNT,
                        name="pcu_recovery_identity_after")
                    recovery_reads.extend([
                        _block_result_public(sel2), _block_result_public(id2)])
                    sel2_words = list(sel2.raw or []) \
                        if sel2.outcome == "success" else None
                    id2_words = list(id2.raw or []) \
                        if id2.outcome == "success" else None
                    record = self.journal.record_verification(
                        transaction_id=transaction_id,
                        stage="recovery_after_restore",
                        selector_raw_words=sel2_words,
                        selector_matches_original=(
                            sel2_words == [record["original_selector"]]),
                        identity_raw_words=id2_words,
                        identity_matches_original=(
                            id2_words == original_identity),
                        now=self._now())
        except Exception as exc:
            blockers.append(getattr(exc, "category", "recovery_failed"))
            try:
                if record is not None and not self.journal.is_terminal(record):
                    record = self.journal.mark_interrupted(
                        transaction_id=transaction_id,
                        reason=f"{type(exc).__name__}: {exc}",
                        now=self._now())
            except Exception:
                pass
        release_info = self._release_commissioning_ownership() if lease_acquired else None
        try:
            record = self.journal.load() or record
        except Exception:
            pass
        pending = bool(record and not self.journal.is_terminal(record))
        if pending:
            blockers.append("pcu_restoration_required")
        controller_resume = self._resume_ems_if_needed(
            handover_info, record, blockers)
        return {
            "contract": PCU_COMMISSIONING_CONTRACT,
            "request_status": "success" if not pending and not blockers else "failure",
            "outcome": "restoration_recovered" if not pending else "restoration_required",
            "ok": not pending and not blockers,
            "recovery_required": pending,
            "blockers": list(dict.fromkeys(blockers)),
            "journal": record,
            "recovery_reads": recovery_reads,
            "restoration_write_result": write_result,
            "gateway_ownership": ownership_info,
            "ownership_release": release_info,
            "controller_handover": handover_info,
            "controller_resume": controller_resume,
            "selector_audit": self.journal.audit_status(),
            "no_automatic_retry": True,
        }


def _step_raw_words(result: Mapping[str, Any], name: str) -> list[int] | None:
    steps = result.get("steps") if isinstance(result.get("steps"), list) else []
    for step in reversed(steps):
        if isinstance(step, Mapping) and step.get("name") == name and \
                step.get("outcome") == "success" and \
                isinstance(step.get("raw_words"), list):
            return list(step["raw_words"])
    return None


def _block_result_public(result: Any) -> dict[str, Any]:
    return {
        "name": getattr(result, "name", None),
        "address": getattr(result, "address", None),
        "quantity": getattr(result, "quantity", None),
        "outcome": getattr(result, "outcome", None),
        "raw_words": list(result.raw) if getattr(result, "raw", None) is not None
        else None,
        "error": getattr(result, "error", None),
        "error_category": getattr(result, "error_category", None),
        "request_started_at": _iso(result.request_started_at)
        if getattr(result, "request_started_at", None) else None,
        "response_received_at": _iso(result.response_received_at)
        if getattr(result, "response_received_at", None) else None,
        "latency_ms": getattr(result, "latency_ms", None),
    }
