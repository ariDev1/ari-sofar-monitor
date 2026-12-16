"""Fail-closed isolation checks for virtual serial bench endpoints.

The bench command path must never resolve to a production inverter serial
interface.  Validation does not open or touch the production device; it checks
path type/location, existence and explicit production-path exclusion.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Iterable

_VIRTUAL_SERIAL_ROOT = Path("/dev/pts")
_FORBIDDEN_PREFIXES = (
    "/dev/serial/", "/dev/ttyUSB", "/dev/ttyACM", "/dev/ttyS",
    "/dev/cu.", "/dev/tty.", "SET_LOCALLY",
)


class BenchIsolationError(ValueError):
    """Bench endpoint is not provably isolated from production hardware."""


def canonical_bench_path(path: str | Path) -> str:
    if not isinstance(path, (str, Path)):
        raise BenchIsolationError("bench serial_path must be a string path")
    text = str(path).strip()
    if not text:
        raise BenchIsolationError("bench serial_path is required")
    if any(text.startswith(prefix) for prefix in _FORBIDDEN_PREFIXES):
        raise BenchIsolationError(
            "Production/serial-by-id/real UART paths are forbidden for bench commands")
    if not text.startswith("/"):
        raise BenchIsolationError("bench serial_path must be an absolute /dev/pts path")
    resolved = Path(text).resolve(strict=False)
    if resolved.parent != _VIRTUAL_SERIAL_ROOT or not resolved.name.isdigit():
        raise BenchIsolationError(
            "bench serial_path must resolve to a virtual PTY slave under /dev/pts/N")
    return str(resolved)


def validate_bench_isolation(
    serial_path: str | Path,
    *,
    production_paths: Iterable[str | Path] = (),
    require_exists: bool = True,
) -> dict:
    """Verify a bench endpoint cannot be the production serial path.

    Returns immutable evidence.  Any ambiguity or missing endpoint fails
    closed, and the check never opens the path.
    """
    canonical = canonical_bench_path(serial_path)
    resolved = Path(canonical)
    production = []
    for candidate in production_paths:
        if not isinstance(candidate, (str, Path)):
            continue
        text = str(candidate).strip()
        if not text:
            continue
        candidate_resolved = str(Path(text).resolve(strict=False))
        production.append(candidate_resolved)
        if candidate_resolved == canonical:
            raise BenchIsolationError(
                "Bench endpoint resolves to an excluded production serial path")
        if resolved.exists() and Path(candidate_resolved).exists():
            try:
                if os.path.samefile(candidate_resolved, canonical):
                    raise BenchIsolationError(
                        "Bench endpoint is the same device as an excluded production path")
            except OSError as exc:
                raise BenchIsolationError(
                    f"Cannot verify bench/production device separation: {exc}") from exc
    if require_exists:
        try:
            info = os.stat(canonical)
        except OSError as exc:
            raise BenchIsolationError(
                f"Bench virtual serial endpoint is unavailable: {exc}") from exc
        if not stat.S_ISCHR(info.st_mode):
            raise BenchIsolationError(
                "Bench virtual serial endpoint must be a character device (/dev/pts)")
        # The PTY slave must still be a virtual tty; Linux reports it under /dev/pts.
        if resolved.parent != _VIRTUAL_SERIAL_ROOT:
            raise BenchIsolationError(
                "Bench endpoint is not a virtual PTY slave")
    return {
        "isolated": True,
        "environment": "virtual_serial_bench",
        "serial_path": canonical,
        "virtual_pty_slave": True,
        "production_paths_checked": sorted(set(production)),
        "physical_inverter_connected": False,
        "fail_closed": True,
    }
