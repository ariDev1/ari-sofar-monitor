"""Named operating profiles for the unified Inverter Control service.

Profiles are owner-only local JSON presets of validated Fixed Passive settings.
Saving, loading or deleting a named profile never changes the stored desired
reference, never activates anything and never transmits to the inverter.
Explicit review and confirmation of a separate profile-apply action is always
required.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
from typing import Any, Callable, Mapping

from ..private_fs import write_all
from .desired import DesiredConfigError, validate_desired_payload

OPERATING_PROFILES_SCHEMA = "ari_sofar_ems_controller_operating_profiles_v1"
PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,47}$")
MAX_PROFILES = 32


class OperatingProfileError(ValueError):
    pass


def _utc_iso(wall_clock: Callable[[], datetime]) -> str:
    value = wall_clock()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def validate_profile_name(name: Any) -> str:
    if not isinstance(name, str):
        raise OperatingProfileError("profile name must be a string")
    cleaned = " ".join(name.strip().split())
    if not PROFILE_NAME_RE.match(cleaned):
        raise OperatingProfileError(
            "profile name must be 1..48 characters of letters, digits, "
            "spaces, dot, underscore or hyphen and start with a letter or digit")
    return cleaned


def _profile_digest(name: str, desired: Mapping[str, int]) -> str:
    payload = {"name": name, "profile": "fixed_passive",
               "desired": dict(desired)}
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class OperatingProfileStore:
    """Atomic owner-only named profile preset store (never activates writes)."""

    def __init__(self, path: str | Path, *, device_id: str,
                 wall_clock: Callable[[], datetime] | None = None):
        self.path = Path(path).expanduser()
        self.device_id = device_id
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()

    def _read_raw(self) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or \
                data.get("schema") != OPERATING_PROFILES_SCHEMA or \
                data.get("device_id") != self.device_id:
            return None
        profiles = data.get("profiles")
        if not isinstance(profiles, dict):
            return None
        return data

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read_raw()
            if data is None:
                return []
            result = []
            for name in sorted(data.get("profiles", {})):
                item = data["profiles"].get(name)
                if not isinstance(item, dict):
                    continue
                try:
                    cleaned = validate_profile_name(name)
                    desired = validate_desired_payload(item.get("desired"))
                except (OperatingProfileError, DesiredConfigError):
                    continue
                result.append({
                    "name": cleaned,
                    "label": str(item.get("label") or cleaned),
                    "desired": desired,
                    "digest": str(item.get("digest") or _profile_digest(
                        cleaned, desired)),
                    "created_at": item.get("created_at"),
                    "updated_at": item.get("updated_at"),
                    "profile": "fixed_passive",
                    "activation_performed": False,
                })
            return result

    def load(self, name: str) -> dict[str, Any]:
        cleaned = validate_profile_name(name)
        with self._lock:
            for item in self.list():
                if item["name"] == cleaned:
                    return item
        raise FileNotFoundError(f"operating profile not found: {cleaned}")

    def save(self, payload: Mapping[str, Any], *,
             overwrite: bool = False) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise OperatingProfileError("profile payload must be an object")
        name = validate_profile_name(payload.get("name"))
        label = payload.get("label")
        if label is not None and not isinstance(label, str):
            raise OperatingProfileError("profile label must be a string")
        label = " ".join((label or name).strip().split())[:80] or name
        desired = validate_desired_payload(payload.get("desired"))
        with self._lock:
            existing = self._read_raw() or {
                "schema": OPERATING_PROFILES_SCHEMA,
                "device_id": self.device_id,
                "profiles": {},
            }
            profiles = dict(existing.get("profiles") or {})
            if name in profiles and not overwrite:
                raise OperatingProfileError(
                    f"operating profile already exists: {name}")
            if name not in profiles and len(profiles) >= MAX_PROFILES:
                raise OperatingProfileError(
                    f"operating profile limit reached ({MAX_PROFILES})")
            previous = profiles.get(name)
            now = _utc_iso(self._wall_clock)
            created_at = (previous or {}).get("created_at") or now
            profiles[name] = {
                "name": name,
                "label": label,
                "profile": "fixed_passive",
                "desired": desired,
                "digest": _profile_digest(name, desired),
                "created_at": created_at,
                "updated_at": now,
                "activation_performed": False,
                "physical_transmission": False,
            }
            document = {
                "schema": OPERATING_PROFILES_SCHEMA,
                "device_id": self.device_id,
                "profiles": profiles,
                "updated_at": now,
                "physical_write_capability": False,
                "physical_transmission": False,
            }
            self._atomic_write(document)
            return dict(profiles[name])

    def delete(self, name: str) -> bool:
        cleaned = validate_profile_name(name)
        with self._lock:
            existing = self._read_raw()
            if existing is None:
                return False
            profiles = dict(existing.get("profiles") or {})
            if cleaned not in profiles:
                return False
            profiles.pop(cleaned, None)
            existing["profiles"] = profiles
            existing["updated_at"] = _utc_iso(self._wall_clock)
            self._atomic_write(existing)
            return True

    def _atomic_write(self, document: Mapping[str, Any]) -> None:
        encoded = (json.dumps(document, sort_keys=True, indent=2,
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
            write_all(fd, encoded)
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            temp.chmod(0o600)
        except OSError:
            pass
        os.replace(temp, self.path)
        if os.name == "posix":
            try:
                fd = os.open(self.path.parent,
                             os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError:
                pass

    def public_payload(self) -> dict[str, Any]:
        return {
            "contract": "ems_controller_operating_profiles_v1",
            "device_id": self.device_id,
            "profiles": self.list(),
            "saving_never_activates": True,
            "physical_write_capability": False,
            "physical_transmission": False,
        }
