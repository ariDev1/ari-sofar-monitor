"""Shared control-audit path, storage-size and retention validation helpers."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_SYSTEM_LOG_MAX_SIZE_MB = 50
MAX_SYSTEM_LOG_SIZE_MB = 102400


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def file_bytes(path: str | Path) -> int:
    try:
        return max(0, int(Path(path).stat().st_size))
    except OSError:
        return 0


def storage_file_usage(path: str | Path) -> dict[str, Any]:
    """Return main SQLite, WAL and SHM bytes without creating files."""
    main = Path(str(path))
    wal = Path(str(path) + "-wal")
    shm = Path(str(path) + "-shm")
    main_bytes = file_bytes(main)
    wal_bytes = file_bytes(wal)
    shm_bytes = file_bytes(shm)
    return {
        "exists": main.is_file(),
        "main_bytes": main_bytes,
        "wal_bytes": wal_bytes,
        "shm_bytes": shm_bytes,
        "total_bytes": main_bytes + wal_bytes + shm_bytes,
    }


def validate_retention_hours(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("retention_hours must be a positive integer or None")
    return value


def validate_max_size_mb(value: Any) -> float:
    if value is None:
        value = DEFAULT_SYSTEM_LOG_MAX_SIZE_MB
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("system_log_max_size_mb must be a positive number")
    number = float(value)
    if not number > 0 or number != number or number == float("inf"):
        raise ValueError("system_log_max_size_mb must be a positive finite number")
    if number > MAX_SYSTEM_LOG_SIZE_MB:
        raise ValueError(
            f"system_log_max_size_mb must not exceed {MAX_SYSTEM_LOG_SIZE_MB} MB")
    return value if isinstance(value, int) else number


def control_audit_path(runtime) -> Path:
    config = getattr(runtime, "ems_config", None)
    if config is not None and getattr(config, "database", None):
        return Path(config.database).with_name("ari-sofar-control-audit.sqlite")
    return Path(runtime.queries.path).with_name("ari-sofar-control-audit.sqlite")
