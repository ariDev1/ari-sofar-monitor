"""Per-device acquisition pause/resume control and persistence.

The control object is the scheduling gate. It is intentionally independent of
the browser and of the physical transport: a paused device has no active
socket, no scheduled request and no busy wait. Actual state is set by the
worker only after communication has become quiescent.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Mapping

# Bounded read-only control hold upper limit; matches the maximum research
# authorization interval (180 min session + 15 min restoration allowance).
MAX_CONTROL_HOLD_DURATION_S = 11700.0


class AcquisitionPaused(RuntimeError):
    """A new request was refused because the device gate is closed."""


class AcquisitionControlError(RuntimeError):
    """A local acquisition-state operation failed."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _normalize_diagnostic_blocks(value):
    """Copy an optional reviewed plan -> block-name restriction mapping."""
    result = {}
    if not isinstance(value, Mapping):
        return result
    for plan_name, raw_blocks in value.items():
        if not isinstance(plan_name, str) or not plan_name:
            continue
        if isinstance(raw_blocks, str):
            requested = (raw_blocks,)
        elif isinstance(raw_blocks, (list, tuple)):
            requested = tuple(raw_blocks)
        else:
            continue
        blocks = []
        for block_name in requested:
            if (isinstance(block_name, str) and block_name and
                    block_name not in blocks):
                blocks.append(block_name)
        if blocks:
            result[plan_name] = blocks
    return result


def _copy_diagnostic_blocks(value):
    return {name: list(blocks) for name, blocks in value.items()}


class AcquisitionStateStore:
    """Atomic sidecar for the operator-requested state, keyed by device ID.

    It is deliberately separate from config.toml and retention settings, so a
    retention update cannot overwrite it (and vice versa). Missing IDs default
    to enabled.
    """

    def __init__(self, config_path):
        self.path = Path(str(config_path) + ".acquisition-state.json")
        self._lock = threading.RLock()

    def _read(self):
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {"version": 1, "devices": {}}
        except OSError as exc:
            raise AcquisitionControlError(
                f"Cannot read acquisition state: {exc}") from exc
        try:
            value = json.loads(raw)
        except ValueError as exc:
            raise AcquisitionControlError(
                f"Acquisition state is not valid JSON: {exc}") from exc
        if not isinstance(value, dict) or value.get("version") != 1 or \
                not isinstance(value.get("devices", {}), dict):
            raise AcquisitionControlError("Acquisition state has an unsupported format")
        result = {"version": 1, "devices": {}}
        for device_id, requested in value.get("devices", {}).items():
            if isinstance(device_id, str) and isinstance(requested, bool):
                result["devices"][device_id] = requested
        return result

    def requested(self, device_id, default=True):
        with self._lock:
            return self._read()["devices"].get(device_id, default)

    def set_requested(self, device_id, requested):
        if not isinstance(device_id, str) or not device_id or not isinstance(requested, bool):
            raise AcquisitionControlError("Invalid acquisition state")
        with self._lock:
            state = self._read()
            state["devices"][device_id] = requested
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                        "w", encoding="utf-8", delete=False, dir=self.path.parent,
                        prefix=f".{self.path.name}.", suffix=".tmp") as handle:
                    temporary = Path(handle.name)
                    json.dump(state, handle, sort_keys=True, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            except OSError as exc:
                if temporary is not None:
                    try:
                        temporary.unlink()
                    except OSError:
                        pass
                raise AcquisitionControlError(
                    f"Cannot save acquisition state: {exc}") from exc


class AcquisitionControl:
    def __init__(self, device_id, requested=True):
        self.device_id = device_id
        self._condition = threading.Condition(threading.RLock())
        self._requested = bool(requested)
        self._actual = "resuming" if requested else "paused"
        self._error = None
        self._updated_at = _now()
        self._in_flight = 0
        self._error_category = None
        self._identity_verification = {
            "state": "unverified",
            "verified": False,
            "blocked": False,
            "detail": "Identity verification has not run yet",
        }
        self._transport_diagnostics = {}
        self._priority_refresh = {
            "pending": False,
            "generation": 0,
            "reason": None,
            "requested_at": None,
            "requested_monotonic": None,
            "force_optional": [],
            "diagnostics_plans": [],
            "diagnostic_blocks": {},
            "remaining_optional": [],
            "remaining_diagnostics": [],
            "observations": {},
            "completed_at": None,
        }
        self._control_hold = {
            "active": False,
            "generation": 0,
            "reason": None,
            "started_at": None,
            "expires_at": None,
            "expires_monotonic": None,
            "duration_s": 0.0,
            "force_optional": [],
            "diagnostics_plans": [],
            "completed_at": None,
        }

    @property
    def requested(self):
        with self._condition:
            return self._requested

    def snapshot(self):
        with self._condition:
            return {
                "device_id": self.device_id,
                "requested": self._requested,
                "actual": self._actual,
                "error": self._error,
                "updated_at": self._updated_at,
                "in_flight": self._in_flight,
                "error_category": self._error_category,
                "identity_verification": dict(self._identity_verification),
                "transport_diagnostics": dict(self._transport_diagnostics),
                "priority_refresh": {
                    **self._priority_refresh,
                    "force_optional": list(self._priority_refresh["force_optional"]),
                    "diagnostics_plans": list(self._priority_refresh["diagnostics_plans"]),
                    "diagnostic_blocks": _copy_diagnostic_blocks(
                        self._priority_refresh["diagnostic_blocks"]),
                    "remaining_optional": list(self._priority_refresh["remaining_optional"]),
                    "remaining_diagnostics": list(self._priority_refresh["remaining_diagnostics"]),
                    "observations": {
                        key: dict(value) for key, value in
                        (self._priority_refresh.get("observations") or {}).items()},
                },
                "control_hold": self._control_hold_public_locked(),
            }

    def request_pause(self):
        with self._condition:
            if not self._requested and self._actual == "paused":
                return self.snapshot()
            self._requested = False
            self._error = None
            self._actual = "pausing" if self._actual in ("online", "offline",
                                                         "resuming") else self._actual
            if self._actual != "paused":
                self._actual = "pausing"
            self._updated_at = _now()
            self._condition.notify_all()
            return self.snapshot()

    def request_resume(self):
        with self._condition:
            if self._requested and self._actual not in ("paused", "offline"):
                return self.snapshot()
            self._requested = True
            self._error = None
            self._actual = "resuming"
            self._updated_at = _now()
            self._condition.notify_all()
            return self.snapshot()

    def mark_resuming(self):
        with self._condition:
            if self._requested:
                self._actual = "resuming"
                self._updated_at = _now()
                self._condition.notify_all()

    def mark_online(self):
        with self._condition:
            if self._requested:
                self._actual = "online"
                self._error = None
                self._error_category = None
                self._updated_at = _now()
                self._condition.notify_all()

    def mark_offline(self, error, category=None):
        with self._condition:
            if self._requested:
                self._actual = "offline"
                self._error = str(error) if error else "communication unsuccessful"
                self._error_category = category
                self._updated_at = _now()
                self._condition.notify_all()

    def mark_paused(self, error=None):
        with self._condition:
            if not self._requested:
                self._actual = "paused"
                self._error = str(error) if error else None
                self._error_category = None
                self._updated_at = _now()
                self._condition.notify_all()

    def set_identity_status(self, status):
        with self._condition:
            self._identity_verification = dict(status)
            self._updated_at = _now()
            self._condition.notify_all()

    def set_transport_diagnostics(self, diagnostics):
        if isinstance(diagnostics, dict):
            self._transport_diagnostics = dict(diagnostics)

    def _prune_control_hold_locked(self):
        state = self._control_hold
        if (state["active"] and state["expires_monotonic"] is not None and
                time.monotonic() >= state["expires_monotonic"]):
            state["active"] = False
            state["completed_at"] = _now()
            self._updated_at = _now()
            self._condition.notify_all()
        return state

    def _control_hold_public_locked(self):
        state = self._prune_control_hold_locked()
        data = dict(state)
        data.pop("expires_monotonic", None)
        data["force_optional"] = list(state["force_optional"])
        data["diagnostics_plans"] = list(state["diagnostics_plans"])
        return data

    def control_hold_snapshot(self):
        with self._condition:
            return self._control_hold_public_locked()

    def start_control_hold(self, duration_s, *, force_optional=(),
                           diagnostics_plans=(), reason="observation"):
        """Maintain fresh control telemetry for a bounded observation period."""
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or \
                not 0 < float(duration_s) <= MAX_CONTROL_HOLD_DURATION_S:
            raise AcquisitionControlError(
                "Control observation hold duration must be > 0 and <= "
                f"{MAX_CONTROL_HOLD_DURATION_S:g} s")
        optional = []
        for name in force_optional or ():
            if isinstance(name, str) and name and name not in optional:
                optional.append(name)
        plans = []
        for name in diagnostics_plans or ():
            if isinstance(name, str) and name and name not in plans:
                plans.append(name)
        with self._condition:
            self._prune_control_hold_locked()
            generation = int(self._control_hold["generation"]) + 1
            now_mono = time.monotonic()
            self._control_hold = {
                "active": bool(optional or plans),
                "generation": generation,
                "reason": reason if isinstance(reason, str) else "observation",
                "started_at": _now(),
                "expires_at": (datetime.now(timezone.utc).timestamp() +
                               float(duration_s)),
                "expires_monotonic": now_mono + float(duration_s),
                "duration_s": float(duration_s),
                "force_optional": optional,
                "diagnostics_plans": plans,
                "completed_at": None,
            }
            # Convert expires_at to ISO text for a stable public contract.
            self._control_hold["expires_at"] = datetime.fromtimestamp(
                self._control_hold["expires_at"], tz=timezone.utc).isoformat()
            self._updated_at = _now()
            self._condition.notify_all()
            return self._control_hold_public_locked()

    def stop_control_hold(self, generation=None):
        with self._condition:
            state = self._prune_control_hold_locked()
            if (generation is not None and
                    state["generation"] != generation):
                return self._control_hold_public_locked()
            if state["active"]:
                state["active"] = False
                state["completed_at"] = _now()
                self._updated_at = _now()
                self._condition.notify_all()
            return self._control_hold_public_locked()

    def control_hold_active(self):
        with self._condition:
            return bool(self._prune_control_hold_locked()["active"])

    def request_priority_refresh(self, *, force_optional=(),
                                 diagnostics_plans=(), reason="priority",
                                 diagnostic_blocks=None):
        """Request on-demand control acquisition through the existing worker.

        The worker executes the requested optional reads and reviewed
        diagnostics plans regardless of adaptive deferral windows.  Physical
        preflight calls this before every readiness evaluation so required
        control telemetry is actively acquired instead of waiting on a
        scheduler that may be deferring it.  ``diagnostic_blocks`` optionally
        narrows a requested plan to already-reviewed blocks for tighter
        command-specific preflight scope.
        """
        with self._condition:
            current = self._priority_refresh
            pending = bool(current["pending"])
            optional = list(current["force_optional"] if pending else [])
            for name in force_optional or ():
                if isinstance(name, str) and name and name not in optional:
                    optional.append(name)
            existing_plans = list(current["diagnostics_plans"] if pending else [])
            requested_new = []
            for name in diagnostics_plans or ():
                if isinstance(name, str) and name:
                    if name not in requested_new:
                        requested_new.append(name)
                    if name not in existing_plans:
                        existing_plans.append(name)
            plans = existing_plans
            blocks = (_copy_diagnostic_blocks(current.get("diagnostic_blocks", {}))
                      if pending else {})
            new_blocks = _normalize_diagnostic_blocks(diagnostic_blocks)
            for name in requested_new:
                if name in new_blocks:
                    blocks[name] = new_blocks[name]
                else:
                    blocks.pop(name, None)
            blocks = {name: blocks[name] for name in plans
                      if name in blocks and blocks[name]}
            generation = int(current["generation"]) + 1
            now_mono = time.monotonic()
            self._priority_refresh = {
                "pending": bool(optional or plans),
                "generation": generation,
                "reason": reason if isinstance(reason, str) else "priority",
                "requested_at": _now(),
                "requested_monotonic": now_mono,
                "force_optional": optional,
                "diagnostics_plans": plans,
                "diagnostic_blocks": blocks,
                "remaining_optional": list(optional),
                "remaining_diagnostics": list(plans),
                "observations": {},
                "completed_at": None,
            }
            self._updated_at = _now()
            self._condition.notify_all()
            return self.priority_refresh_snapshot()

    def priority_refresh_snapshot(self):
        with self._condition:
            value = dict(self._priority_refresh)
            for key in ("force_optional", "diagnostics_plans",
                        "remaining_optional", "remaining_diagnostics"):
                value[key] = list(value[key])
            value["diagnostic_blocks"] = _copy_diagnostic_blocks(
                value.get("diagnostic_blocks", {}))
            value["observations"] = {
                key: dict(item) for key, item in
                (value.get("observations") or {}).items()}
            return value

    def priority_refresh_pending(self):
        with self._condition:
            return bool(self._priority_refresh["pending"])

    def wait_for_priority_refresh(self, generation=None, timeout_s=0.0):
        """Wait on the control condition until the requested acquisition ends."""
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        with self._condition:
            while True:
                state = self._priority_refresh
                if generation is not None and state["generation"] != generation:
                    break
                if not state["pending"]:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(min(0.1, max(0.01, remaining)))
            value = dict(state)
            for key in ("force_optional", "diagnostics_plans",
                        "remaining_optional", "remaining_diagnostics"):
                value[key] = list(value[key])
            value["diagnostic_blocks"] = _copy_diagnostic_blocks(
                value.get("diagnostic_blocks", {}))
            return value

    def clear_priority_refresh(self, generation=None):
        with self._condition:
            if (generation is not None and
                    self._priority_refresh["generation"] != generation):
                return self.priority_refresh_snapshot()
            if self._priority_refresh["pending"]:
                self._priority_refresh["pending"] = False
                self._priority_refresh["diagnostic_blocks"] = {}
                self._priority_refresh["completed_at"] = _now()
                self._updated_at = _now()
                self._condition.notify_all()
            return self.priority_refresh_snapshot()

    def update_priority_refresh(self, *, completed_optional=(),
                                remaining_diagnostics=None, generation=None,
                                observations=None):
        with self._condition:
            state = self._priority_refresh
            if (generation is not None and
                    state["generation"] != generation):
                return self.priority_refresh_snapshot()
            if not state["pending"]:
                return self.priority_refresh_snapshot()
            if observations is not None:
                state["observations"] = {
                    key: dict(item) for key, item in observations.items()}
            done = set(completed_optional or ())
            state["remaining_optional"] = [
                name for name in state["remaining_optional"] if name not in done]
            if remaining_diagnostics is not None:
                allowed = set(state["diagnostics_plans"])
                state["remaining_diagnostics"] = [
                    name for name in remaining_diagnostics if name in allowed]
            remaining_set = set(state["remaining_diagnostics"])
            state["diagnostic_blocks"] = {
                name: blocks for name, blocks in
                state.get("diagnostic_blocks", {}).items()
                if name in remaining_set}
            if not state["remaining_optional"] and not state["remaining_diagnostics"]:
                state["pending"] = False
                state["diagnostic_blocks"] = {}
                state["completed_at"] = _now()
            self._updated_at = _now()
            self._condition.notify_all()
            value = dict(state)
            for key in ("force_optional", "diagnostics_plans",
                        "remaining_optional", "remaining_diagnostics"):
                value[key] = list(value[key])
            value["diagnostic_blocks"] = _copy_diagnostic_blocks(
                value.get("diagnostic_blocks", {}))
            value["observations"] = {
                key: dict(item) for key, item in
                (value.get("observations") or {}).items()}
            return value

    def begin_request(self):
        with self._condition:
            if not self._requested:
                raise AcquisitionPaused(self.device_id)
            self._in_flight += 1

    def end_request(self):
        with self._condition:
            self._in_flight = max(0, self._in_flight - 1)
            self._condition.notify_all()

    def wait_until_active(self, stop_event=None):
        with self._condition:
            while not self._requested:
                if stop_event is not None and stop_event.is_set():
                    return False
                self._condition.wait(1.0)
            return True

    def wait(self, seconds, stop_event=None, *, wake_on_priority=True):
        """Gate-aware wait; wakes on pause/resume/stop or priority refresh."""
        deadline = time.monotonic() + max(0.0, seconds)
        with self._condition:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return False
                if wake_on_priority and self._priority_refresh["pending"]:
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                self._condition.wait(min(0.5, remaining))


class GatedTransport:
    """Refuse every new physical read after the gate closes.

    A read that has already passed ``begin_request`` is allowed to complete;
    pause confirmation occurs only after the worker observes the closed gate.
    """
    def __init__(self, control, transport):
        self.control = control
        self.transport = transport

    def read_holding_registers(self, address, count):
        self.control.begin_request()
        try:
            return self.transport.read_holding_registers(address, count)
        finally:
            self.control.end_request()

    def disconnect(self):
        return self.transport.disconnect()

    def diagnostics(self):
        diagnostics = getattr(self.transport, "diagnostics", None)
        return diagnostics() if callable(diagnostics) else {}

    def snapshot_provenance(self, address, count):
        provider = getattr(self.transport, "snapshot_provenance", None)
        if callable(provider):
            return provider(address, count)
        return None

    def cancel(self):
        cancel = getattr(self.transport, "cancel", None)
        if callable(cancel):
            return cancel()
        return None
