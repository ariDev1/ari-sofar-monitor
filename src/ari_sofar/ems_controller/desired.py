"""Persistent shadow-reference configuration for the Fixed Passive profile.

This store changes only the controller's comparison reference values.  It has
no register-write, command or correction capability.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any, Callable, Mapping

DESIRED_SCHEMA = "ari_sofar_ems_controller_desired_v1"
EDITABLE_BOUNDS = {
    "gdes_w": (-500, 400),
    "blo_w": (-200, 400),
    "bup_w": (0, 400),
}
FIXED_FIELDS = {"mode": 3, "timeout_s": 0, "timeout_action": 0}
FIELDS = ("mode", "gdes_w", "blo_w", "bup_w", "timeout_s", "timeout_action")


class DesiredConfigError(ValueError):
    pass


def validate_desired_payload(payload: Mapping[str, Any]) -> dict[str, int]:
    if not isinstance(payload, Mapping):
        raise DesiredConfigError("configuration payload must be a JSON object")
    unknown = sorted(set(payload) - set(FIELDS))
    if unknown:
        raise DesiredConfigError(
            "unsupported desired field(s): " + ", ".join(unknown))
    missing = [field for field in FIELDS if field not in payload]
    if missing:
        raise DesiredConfigError(
            "missing desired field(s): " + ", ".join(missing))
    values: dict[str, int] = {}
    for field in FIELDS:
        value = payload[field]
        if isinstance(value, bool) or not isinstance(value, int):
            raise DesiredConfigError(f"{field} must be an integer")
        values[field] = value
    for field, expected in FIXED_FIELDS.items():
        if values[field] != expected:
            raise DesiredConfigError(
                f"{field} is fixed at {expected} for the Fixed Passive profile")
    for field, (low, high) in EDITABLE_BOUNDS.items():
        if not low <= values[field] <= high:
            raise DesiredConfigError(
                f"{field} must be in reviewed bounds [{low}, {high}] W")
    if values["blo_w"] > values["bup_w"]:
        raise DesiredConfigError("blo_w must be <= bup_w")
    return values


def _parse_iso(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value


class DesiredConfigStore:
    def __init__(self, path: str | Path, *, device_id: str,
                 wall_clock: Callable[[], datetime] | None = None):
        self.path = Path(path).expanduser()
        self.device_id = device_id
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.path.is_file():
                return None
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            if not isinstance(data, dict) or \
                    data.get("schema") != DESIRED_SCHEMA or \
                    data.get("device_id") != self.device_id or \
                    data.get("profile") != "fixed_passive":
                return None
            try:
                desired = validate_desired_payload(data.get("desired") or {})
            except DesiredConfigError:
                return None
            updated_at = _parse_iso(data.get("updated_at"))
            return {
                "desired": desired,
                "updated_at": updated_at,
                "source": "persisted_desired_configuration",
                "persisted": True,
                "path_name": self.path.name,
            }

    def save(self, desired: Mapping[str, Any]) -> dict[str, Any]:
        validated = validate_desired_payload(desired)
        with self._lock:
            now = self._wall_clock()
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            now = now.astimezone(timezone.utc)
            payload = {
                "schema": DESIRED_SCHEMA,
                "device_id": self.device_id,
                "profile": "fixed_passive",
                "updated_at": now.isoformat(),
                "desired": validated,
                "physical_write_capability": False,
                "shadow_reference_only": True,
            }
            encoded = (json.dumps(payload, sort_keys=True, indent=2,
                                  ensure_ascii=True) + "\n").encode("utf-8")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self.path.parent.chmod(0o700)
            except OSError:
                pass
            temp = self.path.with_name(
                f".{self.path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
            fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            try:
                os.write(fd, encoded)
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                temp.chmod(0o600)
            except OSError:
                pass
            os.replace(temp, self.path)
            try:
                fd = os.open(self.path.parent,
                             os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError:
                pass
            digest = hashlib.sha256(encoded).hexdigest()
            return {
                "desired": validated,
                "updated_at": now.isoformat(),
                "source": "persisted_desired_configuration",
                "persisted": True,
                "path_name": self.path.name,
                "digest": digest,
            }
