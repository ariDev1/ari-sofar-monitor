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


class AcquisitionPaused(RuntimeError):
    """A new request was refused because the device gate is closed."""


class AcquisitionControlError(RuntimeError):
    """A local acquisition-state operation failed."""


def _now():
    return datetime.now(timezone.utc).isoformat()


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

    def wait(self, seconds, stop_event=None):
        """Gate-aware wait; wakes immediately on pause/resume or stop."""
        deadline = time.monotonic() + max(0.0, seconds)
        with self._condition:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return False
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

    def cancel(self):
        cancel = getattr(self.transport, "cancel", None)
        if callable(cancel):
            return cancel()
        return None
