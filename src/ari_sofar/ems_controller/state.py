"""Atomic persistent local state for the shadow EMS controller."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Any, Callable, Mapping

STATE_SCHEMA = "ari_sofar_ems_controller_state_v1"


def _utc_iso(wall_clock: Callable[[], datetime]) -> str:
    value = wall_clock()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _fsync_directory(path: Path) -> None:
    if os.name != "posix":
        return
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        os.fsync(fd)
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


class StateStore:
    """Small owner-only JSON state file written atomically."""

    def __init__(self, path: str | Path, *,
                 wall_clock: Callable[[], datetime] | None = None):
        self.path = Path(path).expanduser()
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._write_count = 0

    def load(self) -> dict[str, Any]:
        with self._lock:
            if not self.path.is_file():
                return {}
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
            if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
                return {}
            return data

    def save(self, state: Mapping[str, Any]) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self.path.parent.chmod(0o700)
            except OSError:
                pass
            payload = dict(state)
            payload["schema"] = STATE_SCHEMA
            payload["updated_at"] = _utc_iso(self._wall_clock)
            encoded = (json.dumps(payload, sort_keys=True, indent=2,
                                  ensure_ascii=True) + "\n").encode("utf-8")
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
            _fsync_directory(self.path.parent)
            self._write_count += 1

    @property
    def write_count(self) -> int:
        with self._lock:
            return self._write_count

    def storage_bytes(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0
from ..private_fs import write_all
