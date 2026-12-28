"""Phase 8.3 WP-11 / DEP-11 reliability acceptance harness.

This module turns the reliability acceptance plan into a repeatable, read-only
observation runner and synthetic validation toolkit:

* 72-hour and seven-day read-only observation with immutable pre-registered
  thresholds, incremental private JSONL evidence and machine-readable summaries;
* bounded resource/storage monitoring (process RSS/threads/FDs, filesystem
  reserve, database/WAL sizes, optional retention state);
* incremental read-only measurement-integrity and cycle-gap analysis directly
  against SQLite stores (raw-before-decode, provenance, timestamps, decode and
  storage outcomes) without mutating the observed files;
* explicit gap/failure classification and annotation support, failing on any
  unexplained deviation;
* recovery validation using the existing read-only SQLite integrity/schema and
  backup-set verification tooling;
* a CLI with ``observe``, ``validate`` and ``recovery`` subcommands.

It never issues a write HTTP method, never contacts an external GitHub endpoint,
never starts/stops devices or services, and never performs a production
maintenance action.  All synthetic tests use isolated temporary files and fake
loopback fixtures only.
"""
from __future__ import annotations

import argparse
import array
import base64
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import stat
import sys
import time
from typing import Any, Callable, Iterable, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import __version__
from .private_fs import ensure_private_dir, secure_private_file
from .storage_support import ReadOnlySqliteUnavailable, open_sqlite_readonly

OBSERVATION_CONTRACT = "ari_sofar_acceptance_observation_v1"
SUMMARY_CONTRACT = "ari_sofar_acceptance_summary_v1"
THRESHOLDS_CONTRACT = "ari_sofar_acceptance_thresholds_v1"
RECOVERY_VALIDATION_CONTRACT = "ari_sofar_acceptance_recovery_check_v1"
OWNER_CONFIG_CONTRACT = "ari_sofar_acceptance_owners_v1"
ARCHITECTURE_VIEWER_SQLITE = "viewer_sqlite"
ARCHITECTURE_OWNER_SNAPSHOTS = "owner_snapshots"
LOCAL_OWNER_SNAPSHOT_CONTRACT = "ari_sofar_local_acquisition_snapshot_v1"
LOCAL_OWNER_SERVICE = "ari-sofar-local-acquisition"
LOCAL_OWNER_ENDPOINTS = (
    "/v1/health", "/v1/snapshot", "/v1/status", "/v1/events",
)
EMS_CONTROLLER_CONTRACT = "ari_sofar_ems_controller_shadow_v1"
EMS_CONTROLLER_SERVICE = "ari-sofar-ems-controller"
EMS_EXECUTION_CONTRACT = "ems_controller_execution_v1"
OWNER_COMMUNICATION_OUTCOMES = frozenset({
    "success", "partial_failure", "no_reads", "paused_for_ownership",
    "not_acquired",
})

DEFAULT_ENDPOINTS = (
    "/api/v1/version",
    "/api/v1/application",
    "/api/v1/compatibility",
    "/api/v1/storage",
    "/api/v1/devices",
    "/api/v1/system-log/health",
)

DEFAULT_THRESHOLDS: dict[str, Any] = {
    "contract": THRESHOLDS_CONTRACT,
    # Observation cadence/threshold defaults derived from the reliability
    # acceptance plan; operators must pre-register installation-specific values
    # before a live 72 h / 7 d run.
    "interval_s": 10.0,
    "http_timeout_s": 3.0,
    "max_api_p95_ms": 250.0,
    "max_api_max_ms": 2000.0,
    "max_unexplained_http_errors": 0,
    "max_unexplained_5xx": 0,
    "max_unexplained_device_unhealthy_samples": 0,
    "max_unexplained_gaps": 0,
    "max_cycle_gap_s": 2.0,
    "max_overruns": 0,
    "max_collector_gap_s": 60.0,
    "max_provenance_violations": 0,
    "max_missing_timestamps": 0,
    "max_decode_errors": 0,
    "max_storage_errors": 0,
    "max_measurement_db_errors": 0,
    "require_managed_revision": True,
    "require_version_consistency": True,
    "require_read_only_get_only": True,
    "require_process_metrics": True,
    "rss_warmup_s": 3600.0,
    "max_rss_growth_ratio": 0.10,
    "max_thread_growth": 0,
    "max_fd_growth": 0,
    "min_free_bytes": 1024 ** 3,
    "min_free_fraction": 0.05,
    "max_wal_bytes": 128 * 1024 * 1024,
    "max_database_growth_fraction": 0.05,
    "max_database_growth_bytes": 0,
    "max_retention_failure_samples": 0,
    "max_retention_success_age_s": None,
    "max_monitoring_missing_samples": 0,
    "require_recovery_validation": True,
    "require_measurement_database": True,
    "require_enabled_device": True,
    "require_device_latest": True,
    "require_target_pid": True,
    "require_backup_manifest_for_7d": True,
}


class AcceptanceError(RuntimeError):
    """Invalid acceptance request, evidence state or configuration."""


def _utc_iso(epoch: float | None = None) -> str:
    value = datetime.fromtimestamp(
        time.time() if epoch is None else float(epoch), timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


def _parse_iso(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _controller_canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _private_json_write(path: Path, value: Any) -> None:
    """Atomically write a private owner-only JSON file (no symlink follow)."""
    if path.is_symlink():
        raise AcceptanceError(f"Refusing symlink evidence path: {path}")
    parent = ensure_private_dir(path.parent)
    temporary = parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    data = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")
    descriptor = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(descriptor, data)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.replace(temporary, path)
    secure_private_file(path, 0o600)
    try:
        directory_fd = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError:
        pass


def _private_json_create_new(path: Path, value: Any) -> None:
    if path.exists():
        raise AcceptanceError(f"Refusing to overwrite existing {path}")
    _private_json_write(path, value)


def _private_jsonl_append(path: Path, value: Any) -> None:
    if path.is_symlink():
        raise AcceptanceError(f"Refusing symlink evidence path: {path}")
    ensure_private_dir(path.parent)
    data = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode("utf-8")
    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(descriptor, data)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    secure_private_file(path, 0o600)


def load_thresholds(path: str | Path | None = None,
                    overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Load, validate and merge pre-registered thresholds."""
    thresholds = dict(DEFAULT_THRESHOLDS)
    if path is not None:
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AcceptanceError(
                f"Cannot read thresholds {path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise AcceptanceError("Thresholds file must be a JSON object")
        if raw.get("contract") not in (None, THRESHOLDS_CONTRACT):
            raise AcceptanceError("Unsupported thresholds contract")
        if raw.get("contract") is None:
            raw = {**raw, "contract": THRESHOLDS_CONTRACT}
        thresholds.update(raw)
    if overrides:
        thresholds.update({k: v for k, v in overrides.items() if v is not None})
    thresholds["contract"] = THRESHOLDS_CONTRACT
    unknown = sorted(set(thresholds) - set(DEFAULT_THRESHOLDS))
    if unknown:
        raise AcceptanceError(
            "Unknown acceptance threshold key(s): " + ", ".join(unknown))
    for key in (
            "interval_s", "http_timeout_s", "max_api_p95_ms",
            "max_api_max_ms", "max_collector_gap_s", "max_cycle_gap_s",
            "max_rss_growth_ratio", "rss_warmup_s", "min_free_fraction",
            "max_database_growth_fraction"):
        value = thresholds.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or \
                not math.isfinite(float(value)) or float(value) < 0:
            raise AcceptanceError(f"Threshold {key} must be a non-negative number")
    for key in (
            "max_unexplained_http_errors", "max_unexplained_5xx",
            "max_unexplained_device_unhealthy_samples",
            "max_unexplained_gaps", "max_overruns",
            "max_provenance_violations",
            "max_missing_timestamps", "max_decode_errors",
            "max_storage_errors", "max_measurement_db_errors",
            "max_thread_growth", "max_fd_growth", "min_free_bytes",
            "max_wal_bytes", "max_database_growth_bytes",
            "max_retention_failure_samples", "max_monitoring_missing_samples"):
        value = thresholds.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise AcceptanceError(f"Threshold {key} must be a non-negative integer")
    for key in (
            "require_managed_revision", "require_version_consistency",
            "require_read_only_get_only", "require_process_metrics",
            "require_recovery_validation", "require_measurement_database",
            "require_enabled_device", "require_device_latest",
            "require_target_pid", "require_backup_manifest_for_7d"):
        if not isinstance(thresholds.get(key), bool):
            raise AcceptanceError(f"Threshold {key} must be a boolean")
    retention_age = thresholds.get("max_retention_success_age_s")
    if retention_age is not None and (
            isinstance(retention_age, bool) or
            not isinstance(retention_age, (int, float)) or
            not math.isfinite(float(retention_age)) or
            float(retention_age) < 0):
        raise AcceptanceError(
            "Threshold max_retention_success_age_s must be null or "
            "a non-negative number")
    if float(thresholds["interval_s"]) <= 0:
        raise AcceptanceError("Threshold interval_s must be positive")
    if float(thresholds["http_timeout_s"]) <= 0:
        raise AcceptanceError("Threshold http_timeout_s must be positive")
    return thresholds


def _load_annotations(path: str | Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AcceptanceError(f"Cannot read annotations {path}: {exc}") from exc
    if isinstance(raw, dict):
        raw = raw.get("intervals", raw.get("annotations"))
    if not isinstance(raw, list):
        raise AcceptanceError("Annotations must be a JSON list of intervals")
    annotations = []
    for item in raw:
        if not isinstance(item, dict):
            raise AcceptanceError("Each annotation must be an object")
        start = _parse_iso(item.get("start"))
        end = _parse_iso(item.get("end"))
        cause = item.get("cause") or item.get("classification")
        if start is None or end is None or end <= start or \
                not isinstance(cause, str) or not cause.strip():
            raise AcceptanceError(
                "Annotation requires start < end ISO timestamps and non-empty cause")
        annotations.append({
            "start": _utc_iso(start), "end": _utc_iso(end),
            "start_epoch": start, "end_epoch": end,
            "cause": cause.strip(),
        })
    annotations.sort(key=lambda item: item["start_epoch"])
    for previous, current in zip(annotations, annotations[1:]):
        if float(previous["end_epoch"]) > float(current["start_epoch"]):
            raise AcceptanceError(
                "Annotations must not overlap; classify each outage once")
    return annotations


def _annotation_for(epoch: float | None,
                    annotations: Sequence[Mapping[str, Any]]) -> str | None:
    if epoch is None:
        return None
    for item in annotations:
        if float(item["start_epoch"]) <= epoch <= float(item["end_epoch"]):
            return str(item["cause"])
    return None


def _annotation_for_range(start: float | None, end: float | None,
                          annotations: Sequence[Mapping[str, Any]]) -> str | None:
    """Return a cause only when one annotation fully covers the range."""
    if start is None or end is None:
        return None
    low, high = (start, end) if start <= end else (end, start)
    for item in annotations:
        if float(item["start_epoch"]) <= low and \
                high <= float(item["end_epoch"]):
            return str(item["cause"])
    return None


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _path_private_file(path: Path) -> Path:
    original = Path(path).expanduser()
    if original.is_symlink():
        raise AcceptanceError(f"Refusing symlink path: {original}")
    safe = original.resolve(strict=False)
    if safe.is_symlink():
        raise AcceptanceError(f"Refusing symlink path: {safe}")
    return safe


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_get_json(url: str, *, timeout_s: float,
                   token: str | None = None,
                   auth_scheme: str = "basic") -> dict[str, Any]:
    """Perform exactly one bounded GET request; never follow redirects."""
    headers = {"Accept": "application/json"}
    if token:
        if auth_scheme == "bearer":
            headers["Authorization"] = f"Bearer {token}"
        elif auth_scheme == "basic":
            encoded = base64.b64encode(
                f"monitor:{token}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {encoded}"
        else:
            raise ValueError(f"Unsupported auth scheme {auth_scheme!r}")
    request = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(_NoRedirect)
    started = time.perf_counter()
    status = None
    body = b""
    error = None
    error_category = None
    try:
        with opener.open(request, timeout=timeout_s) as response:
            status = int(response.status)
            body = response.read(4 * 1024 * 1024 + 1)
            if response.status >= 400:
                error = f"http_status_{response.status}"
                error_category = "http_error"
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        error = f"http_status_{status}"
        error_category = "http_5xx" if status >= 500 else "http_error"
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        error_category = ("timeout" if isinstance(reason, TimeoutError) or
                          "timed out" in str(reason).lower() else "connection_error")
        error = f"{type(reason).__name__}: {reason}"
    except (TimeoutError, OSError, ValueError,
            http.client.HTTPException) as exc:
        error_category = ("timeout" if isinstance(exc, TimeoutError) else
                          "invalid_response" if isinstance(
                              exc, http.client.HTTPException) else
                          "connection_error")
        error = f"{type(exc).__name__}: {exc}"
    latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
    parsed = None
    parse_error = None
    if len(body) > 4 * 1024 * 1024:
        parse_error = "response_too_large"
        body = body[:4 * 1024 * 1024]
        if error is None:
            error = parse_error
            error_category = "invalid_response"
    if error is None:
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            parse_error = f"invalid_json:{type(exc).__name__}"
            error = parse_error
            error_category = "invalid_response"
    digest = hashlib.sha256(body).hexdigest() if body else None
    return {
        "url": url,
        "method": "GET",
        "status": status,
        "ok": bool(
            error is None and status is not None and 200 <= status < 300 and
            parsed is not None),
        "latency_ms": latency_ms,
        "response_bytes": len(body),
        "response_sha256": digest,
        "error": error,
        "error_category": error_category,
        "parse_error": parse_error,
        "payload": parsed,
    }


def _summarize_payload(path: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        return {"type": type(payload).__name__}
    if path == "/api/v1/version":
        return {key: payload.get(key) for key in ("version", "api")}
    if path == "/api/v1/application":
        keys = ("running_revision", "running_version", "running_branch",
                "running_dirty", "revision_source", "deployment_id")
        return {key: payload.get(key) for key in keys}
    if path == "/api/v1/devices":
        devices = payload.get("devices") if isinstance(
            payload.get("devices"), list) else []
        summary = []
        for item in devices:
            if not isinstance(item, Mapping):
                continue
            acquisition = item.get("acquisition") if isinstance(
                item.get("acquisition"), Mapping) else {}
            communication = item.get("communication") if isinstance(
                item.get("communication"), Mapping) else {}
            summary.append({
                "id": item.get("id"),
                "enabled": item.get("enabled"),
                "transport": item.get("transport"),
                "active_interface": item.get("active_interface"),
                "acquisition_state": acquisition.get("actual"),
                "acquisition_error": acquisition.get("error"),
                "communication_state": communication.get(
                    "state", item.get("communication_state")),
                "last_success_at": communication.get(
                    "last_success_at", item.get("last_success_at")),
            })
        return {
            "devices": summary,
            "workers": payload.get("workers"),
            "invalid_devices": payload.get("invalid_devices"),
        }
    if path.endswith("/latest"):
        cycle = payload.get("cycle") if isinstance(
            payload.get("cycle"), Mapping) else {}
        measurements = payload.get("measurements") if isinstance(
            payload.get("measurements"), list) else []
        blocks = payload.get("blocks") if isinstance(
            payload.get("blocks"), list) else []
        missing_raw = sum(
            1 for item in measurements
            if isinstance(item, Mapping) and not (
                isinstance(item.get("raw_words"), list) and
                len(item.get("raw_words")) > 0))
        missing_provenance = sum(
            1 for item in measurements
            if isinstance(item, Mapping) and (
                not item.get("response_received_at") or
                not item.get("request_started_at") or
                not item.get("decoder_version") or
                not item.get("catalogue_version") or
                not item.get("catalogue_id")))
        outcomes: dict[str, int] = {}
        for item in blocks:
            if not isinstance(item, Mapping):
                continue
            key = str(item.get("outcome") or "unknown")
            outcomes[key] = outcomes.get(key, 0) + 1
        return {
            "device_id": payload.get("device_id"),
            "cycle_id": cycle.get("cycle_id"),
            "communication_outcome": cycle.get("communication_outcome"),
            "measurement_count": len(measurements),
            "measurement_missing_raw": missing_raw,
            "measurement_missing_provenance": missing_provenance,
            "successful_cycle_without_measurements": (
                1 if cycle.get("communication_outcome") == "success" and
                len(measurements) == 0 else 0),
            "block_count": len(blocks),
            "block_outcomes": outcomes,
            "snapshot": (
                payload.get("snapshot_provenance")
                if isinstance(payload.get("snapshot_provenance"), Mapping)
                else None),
        }
    if path == "/api/v1/storage":
        return {
            "keys": sorted(str(key) for key in payload.keys())[:40],
            "payload_sha256": _canonical_sha256(payload),
        }
    if path == "/api/v1/compatibility":
        components = payload.get("components")
        return {
            "contract": payload.get("contract"),
            "component_count": len(components) if isinstance(
                components, (list, dict)) else None,
            "payload_sha256": _canonical_sha256(payload),
        }
    return {
        "keys": sorted(str(key) for key in payload.keys())[:40],
        "payload_sha256": _canonical_sha256(payload),
    }


def _read_process_metrics(pid: int) -> dict[str, Any] | None:
    base = Path("/proc") / str(int(pid))
    try:
        status_text = (base / "status").read_text(encoding="utf-8")
        stat_text = (base / "stat").read_text(encoding="utf-8")
    except OSError:
        return None
    fields: dict[str, str] = {}
    for line in status_text.splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    try:
        rss_kb = int(fields.get("VmRSS", "0 kB").split()[0])
        peak_kb = int(fields.get("VmHWM", "0 kB").split()[0])
        threads = int(fields.get("Threads", "0"))
    except (ValueError, IndexError):
        return None
    fds = None
    try:
        fds = len(list((base / "fd").iterdir()))
    except OSError:
        pass
    cpu_ticks = None
    try:
        closing = stat_text.rfind(")")
        tail = stat_text[closing + 2:].split()
        # Fields after comm start at field 3 (state); utime/stime are 14/15.
        cpu_ticks = int(tail[11]) + int(tail[12])
    except (ValueError, IndexError):
        pass
    return {
        "pid": int(pid),
        "rss_bytes": rss_kb * 1024,
        "peak_rss_bytes": peak_kb * 1024,
        "threads": threads,
        "fds": fds,
        "cpu_ticks": cpu_ticks,
    }


def _filesystem_metrics(path: Path) -> dict[str, Any] | None:
    try:
        resolved = path if path.exists() else path.parent
        stats = os.statvfs(resolved)
    except OSError:
        return None
    total = stats.f_blocks * stats.f_frsize
    free = stats.f_bfree * stats.f_frsize
    available = stats.f_bavail * stats.f_frsize
    return {
        "path": str(resolved),
        "total_bytes": int(total),
        "free_bytes": int(free),
        "available_bytes": int(available),
    }


def _database_file_sizes(path: Path) -> dict[str, Any]:
    def size(candidate: Path) -> int:
        try:
            return int(candidate.stat().st_size)
        except OSError:
            return 0
    return {
        "path": str(path),
        "bytes": size(path),
        "wal_bytes": size(Path(str(path) + "-wal")),
        "shm_bytes": size(Path(str(path) + "-shm")),
    }


def _read_retention_state(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return {"exists": False}
    except ValueError as exc:
        return {"exists": True, "error": f"invalid_json:{type(exc).__name__}"}
    if not isinstance(raw, dict):
        return {"exists": True, "error": "invalid_format"}
    return {
        "exists": True,
        "last_success_at": raw.get("last_success_at"),
        "consecutive_failures": raw.get("consecutive_failures"),
        "backlog": raw.get("backlog"),
        "last_error": raw.get("last_error"),
    }


def _measurement_anchors(
        connection: sqlite3.Connection, *, cycle_rowid: int,
        block_id: int, measurement_id: int) -> tuple[dict | None, dict | None,
                                                     dict | None]:
    cycle_anchor = block_anchor = measurement_anchor = None
    if cycle_rowid > 0:
        row = connection.execute(
            "SELECT cycle_id FROM cycles WHERE rowid=?",
            (cycle_rowid,)).fetchone()
        if row is not None:
            cycle_anchor = {"cycle_id": row[0]}
    if block_id > 0:
        row = connection.execute(
            "SELECT cycle_id,request_started_at FROM blocks WHERE block_id=?",
            (block_id,)).fetchone()
        if row is not None:
            block_anchor = {
                "cycle_id": row[0], "request_started_at": row[1],
            }
    if measurement_id > 0:
        row = connection.execute(
            """SELECT cycle_id,name,response_received_at FROM measurements
               WHERE measurement_id=?""", (measurement_id,)).fetchone()
        if row is not None:
            measurement_anchor = {
                "cycle_id": row[0], "name": row[1],
                "response_received_at": row[2],
            }
    return cycle_anchor, block_anchor, measurement_anchor


def _initial_measurement_cursor(connection: sqlite3.Connection) -> dict[str, Any]:
    def safe_max(query: str) -> int:
        row = connection.execute(query).fetchone()
        return int(row[0] or 0) if row else 0
    devices: dict[str, Any] = {}
    rows = connection.execute(
        """SELECT c.device_id,c.started_at,c.communication_outcome
           FROM cycles c JOIN (
             SELECT device_id,max(rowid) AS rid FROM cycles GROUP BY device_id
           ) latest ON c.rowid=latest.rid""").fetchall()
    for row in rows:
        devices[str(row[0])] = {
            "started_at": row[1],
            "started_epoch": _parse_iso(row[1]),
            "outcome": row[2],
        }
    cycle_rowid = safe_max("SELECT coalesce(max(rowid),0) FROM cycles")
    block_id = safe_max("SELECT coalesce(max(block_id),0) FROM blocks")
    measurement_id = safe_max(
        "SELECT coalesce(max(measurement_id),0) FROM measurements")
    cycle_anchor, block_anchor, measurement_anchor = _measurement_anchors(
        connection, cycle_rowid=cycle_rowid, block_id=block_id,
        measurement_id=measurement_id)
    return {
        "cycle_rowid": cycle_rowid,
        "cycle_anchor": cycle_anchor,
        "block_id": block_id,
        "block_anchor": block_anchor,
        "measurement_id": measurement_id,
        "measurement_anchor": measurement_anchor,
        "devices": devices,
    }


def analyze_measurement_database(
        path: str | Path, *,
        cursor: Mapping[str, Any] | None = None,
        max_gap_s: float = 2.0,
        batch_size: int = 5000) -> dict[str, Any]:
    """Incrementally inspect new measurement rows and cycle gaps read-only.

    The cursor advances over cycle/block/measurement row IDs.  Opening uses the
    shared sidecar guard and ``query_only=ON``; no evidence file is modified.
    """
    database = Path(path).expanduser()
    result: dict[str, Any] = {
        "path": str(database),
        "ok": False,
        "new_cycles": 0,
        "new_blocks": 0,
        "new_measurements": 0,
        "violations": {
            "provenance": 0,
            "missing_timestamps": 0,
            "success_missing_raw": 0,
            "failed_block_decode_success": 0,
            "invalid_raw_words_json": 0,
            "failed_block_has_measurement": 0,
            "success_decode_not_attempted": 0,
        },
        "decode_errors": 0,
        "storage_errors": 0,
        "overruns": 0,
        "communication_outcomes": {},
        "gaps": [],
        "error": None,
        "cursor": dict(cursor) if isinstance(cursor, Mapping) else None,
    }
    if not database.is_file():
        result["error"] = "database_missing"
        return result
    try:
        connection = open_sqlite_readonly(
            database, timeout=5.0, allow_clean_closed_immutable=True)
    except (ReadOnlySqliteUnavailable, sqlite3.Error, OSError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    try:
        if cursor is None:
            result["cursor"] = _initial_measurement_cursor(connection)
        else:
            result["cursor"] = {
                "cycle_rowid": int(cursor.get("cycle_rowid") or 0),
                "cycle_anchor": (
                    dict(cursor.get("cycle_anchor"))
                    if isinstance(cursor.get("cycle_anchor"), Mapping) else None),
                "block_id": int(cursor.get("block_id") or 0),
                "block_anchor": (
                    dict(cursor.get("block_anchor"))
                    if isinstance(cursor.get("block_anchor"), Mapping) else None),
                "measurement_id": int(cursor.get("measurement_id") or 0),
                "measurement_anchor": (
                    dict(cursor.get("measurement_anchor"))
                    if isinstance(cursor.get("measurement_anchor"), Mapping)
                    else None),
                "devices": dict(cursor.get("devices") or {}),
            }
        state = result["cursor"]
        # SQLite can reuse rowids when retention empties a table.  Detect both
        # cursor-ahead and same-rowid reuse via stored identity anchors; reset
        # affected cursors and re-scan rather than silently skipping evidence.
        def _cursor_matches(anchor: Mapping[str, Any] | None,
                            current: Mapping[str, Any] | None) -> bool:
            return (anchor is not None and current is not None and
                    dict(anchor) == dict(current))
        current_cycle_anchor, current_block_anchor, current_measurement_anchor = \
            _measurement_anchors(
                connection, cycle_rowid=int(state["cycle_rowid"]),
                block_id=int(state["block_id"]),
                measurement_id=int(state["measurement_id"]))
        if state["cycle_rowid"] > 0 and not _cursor_matches(
                state.get("cycle_anchor"), current_cycle_anchor):
            # Cursor row is missing (table emptied/retained) or was replaced by
            # rowid reuse; re-scan and clear per-device anchor to avoid a false
            # gap from stale pre-retention timestamps.
            state["cycle_rowid"] = 0
            state["cycle_anchor"] = None
            state["devices"] = {}
        if state["block_id"] > 0 and not _cursor_matches(
                state.get("block_anchor"), current_block_anchor):
            state["block_id"] = 0
            state["block_anchor"] = None
        if state["measurement_id"] > 0 and not _cursor_matches(
                state.get("measurement_anchor"), current_measurement_anchor):
            state["measurement_id"] = 0
            state["measurement_anchor"] = None

        while True:
            rows = connection.execute(
                """SELECT rowid,cycle_id,device_id,started_at,completed_at,
                          communication_outcome,overrun
                   FROM cycles WHERE rowid>? ORDER BY rowid LIMIT ?""",
                (state["cycle_rowid"], batch_size)).fetchall()
            if not rows:
                break
            for row in rows:
                rowid, cycle_id, device_id, started_at, completed_at, \
                    outcome, overrun = row
                state["cycle_rowid"] = int(rowid)
                state["cycle_anchor"] = {"cycle_id": cycle_id}
                result["new_cycles"] += 1
                if overrun:
                    result["overruns"] += 1
                outcome_key = str(outcome or "unknown")
                result["communication_outcomes"][outcome_key] = (
                    result["communication_outcomes"].get(outcome_key, 0) + 1)
                started_epoch = _parse_iso(started_at)
                if started_epoch is None or (
                        completed_at is not None and
                        _parse_iso(completed_at) is None):
                    result["violations"]["missing_timestamps"] += 1
                previous = state["devices"].get(str(device_id))
                if started_epoch is not None:
                    if isinstance(previous, Mapping):
                        previous_epoch = previous.get("started_epoch")
                        if isinstance(previous_epoch, (int, float)):
                            gap = started_epoch - float(previous_epoch)
                            if gap < 0:
                                result["violations"]["missing_timestamps"] += 1
                            elif gap > max_gap_s:
                                previous_outcome = previous.get("outcome")
                                classified = (
                                    "recorded_communication_failure"
                                    if (str(previous_outcome or "") != "success" or
                                        str(outcome or "") != "success")
                                    else "unexplained")
                                result["gaps"].append({
                                    "device_id": str(device_id),
                                    "previous_started_at": previous.get(
                                        "started_at"),
                                    "current_started_at": started_at,
                                    "previous_epoch": previous_epoch,
                                    "current_epoch": started_epoch,
                                    "gap_s": round(gap, 3),
                                    "previous_outcome": previous_outcome,
                                    "current_outcome": outcome,
                                    "classification": classified,
                                })
                    state["devices"][str(device_id)] = {
                        "started_at": started_at,
                        "started_epoch": started_epoch,
                        "outcome": outcome,
                    }
            if len(rows) < batch_size:
                break

        while True:
            rows = connection.execute(
                """SELECT block_id,cycle_id,device_id,name,outcome,raw_words_json,
                          decode_outcome,storage_outcome,decode_error,
                          request_started_at,response_received_at,
                          start_address,register_count
                   FROM blocks WHERE block_id>? ORDER BY block_id LIMIT ?""",
                (state["block_id"], batch_size)).fetchall()
            if not rows:
                break
            for row in rows:
                (block_id, cycle_id, device_id, name, outcome,
                 raw_json, decode_outcome, storage_outcome, decode_error,
                 request_started_at, response_received_at,
                 start_address, register_count) = row
                state["block_id"] = int(block_id)
                state["block_anchor"] = {
                    "cycle_id": cycle_id,
                    "request_started_at": request_started_at,
                }
                result["new_blocks"] += 1
                if decode_outcome == "error":
                    result["decode_errors"] += 1
                if storage_outcome not in (
                        None, "success", "legacy_unknown", "not_persisted"):
                    result["storage_errors"] += 1
                if not request_started_at:
                    result["violations"]["missing_timestamps"] += 1
                if outcome == "success":
                    if not response_received_at:
                        result["violations"]["missing_timestamps"] += 1
                    if decode_outcome not in ("success", "error", "not_run"):
                        result["violations"]["success_decode_not_attempted"] += 1
                    if raw_json is None:
                        result["violations"]["success_missing_raw"] += 1
                    else:
                        try:
                            raw = json.loads(raw_json)
                        except (TypeError, ValueError):
                            raw = None
                        if not isinstance(raw, list) or (
                                isinstance(register_count, int) and
                                register_count > 0 and
                                len(raw) != register_count):
                            result["violations"]["invalid_raw_words_json"] += 1
                else:
                    if decode_outcome == "success":
                        result["violations"]["failed_block_decode_success"] += 1
                    if raw_json is not None:
                        try:
                            json.loads(raw_json)
                        except (TypeError, ValueError):
                            result["violations"]["invalid_raw_words_json"] += 1
            if len(rows) < batch_size:
                break

        while True:
            rows = connection.execute(
                """SELECT m.measurement_id,m.block_id,m.raw_address,
                          m.raw_words_json,m.value,m.unit,m.request_started_at,
                          m.response_received_at,m.decoder_version,
                          m.catalogue_version,m.catalogue_id,
                          b.start_address,b.raw_words_json,b.outcome,
                          b.decode_outcome,m.cycle_id,m.name
                   FROM measurements m
                   LEFT JOIN blocks b ON b.block_id=m.block_id
                   WHERE m.measurement_id>? ORDER BY m.measurement_id LIMIT ?""",
                (state["measurement_id"], batch_size)).fetchall()
            if not rows:
                break
            for row in rows:
                (measurement_id, block_id, raw_address, raw_json, value, unit,
                 request_started_at, response_received_at, decoder_version,
                 catalogue_version, catalogue_id, block_start, block_raw_json,
                 block_outcome, block_decode_outcome, measurement_cycle_id,
                 measurement_name) = row
                state["measurement_id"] = int(measurement_id)
                state["measurement_anchor"] = {
                    "cycle_id": measurement_cycle_id,
                    "name": measurement_name,
                    "response_received_at": response_received_at,
                }
                result["new_measurements"] += 1
                if block_id is None or block_start is None or \
                        block_raw_json is None:
                    result["violations"]["provenance"] += 1
                else:
                    if block_outcome != "success":
                        result["violations"]["failed_block_has_measurement"] += 1
                    if block_decode_outcome != "success":
                        result["violations"]["provenance"] += 1
                    try:
                        measurement_raw = json.loads(raw_json)
                        block_raw = json.loads(block_raw_json)
                        offset = int(raw_address) - int(block_start)
                        expected = block_raw[
                            offset:offset + len(measurement_raw)]
                        if measurement_raw != expected:
                            result["violations"]["provenance"] += 1
                    except (TypeError, ValueError, IndexError):
                        result["violations"]["invalid_raw_words_json"] += 1
                if not raw_json or not measurement_raw_present(raw_json):
                    result["violations"]["success_missing_raw"] += 1
                if not response_received_at or not request_started_at:
                    result["violations"]["missing_timestamps"] += 1
                if not decoder_version or not catalogue_version or \
                        not catalogue_id:
                    result["violations"]["provenance"] += 1
            if len(rows) < batch_size:
                break
        result["ok"] = True
        return result
    except sqlite3.Error as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    finally:
        connection.close()


def measurement_raw_present(raw_json: Any) -> bool:
    try:
        value = json.loads(raw_json)
    except (TypeError, ValueError):
        return False
    return isinstance(value, list)


def _empty_measurement_status() -> dict[str, Any]:
    return {
        "databases": {},
        "new_cycles": 0,
        "new_blocks": 0,
        "new_measurements": 0,
        "violations": {
            "provenance": 0,
            "missing_timestamps": 0,
            "success_missing_raw": 0,
            "failed_block_decode_success": 0,
            "invalid_raw_words_json": 0,
            "failed_block_has_measurement": 0,
            "success_decode_not_attempted": 0,
        },
        "decode_errors": 0,
        "storage_errors": 0,
        "overruns": 0,
        "gaps": [],
        "db_errors": [],
    }


def validate_recovery_state(
        databases: Sequence[Path] = (),
        *,
        backup_manifest: Path | None = None,
        profile: str | None = None,
        required_roles: Sequence[str] = (),
        full_check: bool = False,
        checkpoints: Sequence[Any] = ()) -> dict[str, Any]:
    """Run read-only SQLite, checkpoint and backup-set recovery verification."""
    from .backup import BackupError, check_database
    report: dict[str, Any] = {
        "contract": RECOVERY_VALIDATION_CONTRACT,
        "ok": True,
        "full_check": bool(full_check),
        "databases": [],
        "checkpoints": [],
        "backup_set": None,
        "errors": [],
    }
    for raw in databases:
        path = Path(raw).expanduser()
        entry: dict[str, Any] = {
            "path": str(path), "ok": False, "store_kind": None,
            "error": None,
        }
        try:
            checked = check_database(
                path, full=full_check, foreign_keys=True)
            entry.update({
                "ok": bool(checked.get("ok")),
                "store_kind": checked.get("store_kind"),
                "store_version": checked.get("store_version"),
                "checks": {
                    name: bool(detail.get("ok"))
                    for name, detail in (checked.get("checks") or {}).items()
                    if isinstance(detail, dict)
                },
                "warnings": list(checked.get("warnings") or []),
            })
            if not entry["ok"]:
                report["errors"].append(
                    f"{path}:sqlite_recovery_check_failed")
        except (BackupError, OSError, sqlite3.Error) as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
            report["errors"].append(f"{path}:sqlite_check_error:{exc}")
        report["databases"].append(entry)
        if not entry["ok"]:
            report["ok"] = False
    for raw_checkpoint in checkpoints:
        if isinstance(raw_checkpoint, Mapping):
            device_id = str(raw_checkpoint.get("device_id") or "")
            raw_path = raw_checkpoint.get("path")
        else:
            device_id = ""
            raw_path = raw_checkpoint
        entry = {
            "path": str(raw_path) if raw_path is not None else None,
            "device_id": device_id or None,
            "ok": False,
            "error": None,
            "status": None,
            "event": None,
            "reason": None,
        }
        try:
            if not isinstance(raw_path, (str, Path)) or \
                    not str(raw_path).strip():
                raise ValueError("checkpoint path is required")
            path = Path(raw_path).expanduser()
            entry["path"] = str(path)
            from .local_acquisition.ram_first import load_energy_checkpoint
            loaded, status = load_energy_checkpoint(
                path, device_id or "local_acquisition")
            status = status if isinstance(status, Mapping) else {}
            accepted = bool(
                loaded is not None and
                str(status.get("status") or "") in (
                    "loaded_v2", "legacy_v1") and
                status.get("severity") != "error")
            entry.update({
                "ok": accepted,
                "status": status.get("status"),
                "event": status.get("event"),
                "reason": status.get("reason"),
            })
            if not accepted:
                entry["error"] = str(
                    status.get("reason") or status.get("status") or
                    "energy_checkpoint_invalid")
                report["errors"].append(
                    f"{path}:energy_checkpoint_validation_failed")
        except Exception as exc:  # noqa: BLE001
            entry["error"] = f"{type(exc).__name__}: {exc}"
            report["errors"].append(
                f"{entry.get('path')}:energy_checkpoint_check_error:{exc}")
        report["checkpoints"].append(entry)
        if not entry["ok"]:
            report["ok"] = False
    if backup_manifest is not None:
        manifest = Path(backup_manifest).expanduser()
        try:
            from .recovery import validate_backup_set
            checked = validate_backup_set(
                manifest,
                required_roles=list(required_roles),
                profile=profile,
                require_complete=True,
                verify_hashes=True,
                strict_modes=True,
                run_database_checks=True,
                full_check=full_check)
        except Exception as exc:  # noqa: BLE001
            report["backup_set"] = {
                "path": str(manifest), "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
            report["errors"].append(f"backup_set_error:{type(exc).__name__}")
            report["ok"] = False
        else:
            report["backup_set"] = {
                "path": str(manifest),
                "ok": bool(checked.get("ok")),
                "roles": list(checked.get("roles") or []),
                "missing_roles": list(checked.get("missing_roles") or []),
                "errors": list(checked.get("errors") or [])[:100],
                "profile": checked.get("profile"),
                "manifest_sha256": checked.get("manifest_sha256"),
            }
            if not checked.get("ok"):
                report["errors"].append("backup_set_validation_failed")
                report["ok"] = False
    return report


_OWNER_VIOLATION_KEYS = (
    "provenance", "missing_timestamps", "success_missing_raw",
    "failed_block_decode_success", "invalid_raw_words_json",
    "failed_block_has_measurement", "success_decode_not_attempted",
    "pcu_attribution", "energy_continuity", "protocol",
    "read_only_boundary", "storage_errors", "essential_unavailable",
    "freshness", "capability_mask", "acquisition_continuity", "ems_health",
    "ems_regulation", "ems_ownership", "ems_restoration",
    "ems_write_history",
)
_OWNER_ESSENTIAL_BLOCKS = frozenset({
    "ac", "pv", "battery", "load_mask", "load_total",
    "load_l1", "load_l2", "load_l3",
})
_OWNER_PCU_BLOCKS = ("pcu_selector", "pcu_state_temperature", "pcu_electrical")
_OWNER_SKIP_OUTCOMES = frozenset({
    "not_acquired", "not_attempted", "mask_not_acquired",
    "capability_unknown", "unsupported_by_mask",
})


def _owner_violations() -> dict[str, int]:
    return {key: 0 for key in _OWNER_VIOLATION_KEYS}


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _nonnegative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _nonempty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _decode_owner_pcu_identity(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, (list, tuple)) or not raw:
        return {}
    try:
        from .local_acquisition.pcu_investigation import decode_pcu_identity
        decoded = decode_pcu_identity(list(raw))
    except Exception:  # noqa: BLE001
        return {}
    return decoded if isinstance(decoded, Mapping) else {}


def _owner_health_summary(payload: Any) -> dict[str, Any]:
    violations = _owner_violations()
    details: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "ok": False, "error": None, "violations": violations,
        "violation_details": details, "contract": None,
        "service": None, "service_version": None, "status": None,
        "read_only": None, "physical_write_capability": None,
    }

    def inc(kind: str, detail: str | None = None) -> None:
        violations[kind] = violations.get(kind, 0) + 1
        if len(details) < 20:
            details.append({"kind": kind, "detail": detail})

    if not isinstance(payload, Mapping):
        summary["ok"] = True
        summary["error"] = "payload_not_object"
        inc("protocol", "payload_not_object")
        return summary
    summary["ok"] = True
    for field in ("contract", "service", "service_version", "status"):
        summary[field] = payload.get(field)
    summary["read_only"] = payload.get("read_only")
    summary["physical_write_capability"] = payload.get(
        "physical_write_capability")
    if payload.get("contract") != LOCAL_OWNER_SNAPSHOT_CONTRACT:
        inc("protocol", "health_contract_invalid")
    if payload.get("service") != LOCAL_OWNER_SERVICE:
        inc("protocol", "health_service_identity_invalid")
    if not _nonempty_text(payload.get("service_version")):
        inc("provenance", "health_service_version_missing")
    if payload.get("status") != "ok":
        inc("protocol", "health_status_not_ok")
    if payload.get("read_only") is not True or \
            payload.get("physical_write_capability") is not False:
        inc("read_only_boundary", "health_read_only_markers_invalid")
    return summary


def _valid_word_list(value: Any, length: int | None = None) -> bool:
    if not isinstance(value, list) or not value:
        return False
    if length is not None and len(value) != length:
        return False
    return all(isinstance(word, int) and not isinstance(word, bool) and
               0 <= word <= 0xFFFF for word in value)


def _bounded_set_add(target: set[str], value: Any,
                     limit: int = 16) -> None:
    text = str(value)
    if text in target or len(target) < limit:
        target.add(text)


def _owner_block_spec(name: str) -> Any | None:
    try:
        from .local_acquisition.plan import SPEC_BY_NAME
    except Exception:  # noqa: BLE001
        return None
    return SPEC_BY_NAME.get(name)


def _owner_gated_block_mask(name: str) -> tuple[str, int] | None:
    try:
        from .local_acquisition.plan import GATED_BLOCK_MASKS
    except Exception:  # noqa: BLE001
        return None
    entry = GATED_BLOCK_MASKS.get(name)
    if not isinstance(entry, tuple) or len(entry) != 2:
        return None
    return str(entry[0]), int(entry[1])


def _owner_capability_errors(name: str, block: Mapping[str, Any],
                             outcome: str,
                             snapshot_sequence: int | None) -> list[str]:
    """Independently validate capability-mask claims/exceptions for a block."""
    errors: list[str] = []
    gated = _owner_gated_block_mask(name)
    status = block.get("capability_status")
    mask = block.get("capability_mask")
    if gated is None:
        if status != "not_applicable":
            errors.append("ungated_capability_status_invalid")
        if mask is not None:
            errors.append("ungated_capability_mask_unexpected")
        if outcome in ("unsupported_by_mask", "capability_unknown",
                       "mask_not_acquired", "not_attempted"):
            errors.append("ungated_capability_exception")
        return errors
    expected_name, expected_base = gated
    if not isinstance(mask, Mapping):
        errors.append("capability_mask_missing")
        return errors
    if mask.get("name") != expected_name:
        errors.append("capability_mask_name_mismatch")
    if mask.get("address") != expected_base:
        errors.append("capability_mask_address_mismatch")
    count = mask.get("count")
    if not _positive_int(count) or int(count) != 4:
        errors.append("capability_mask_count_invalid")
    raw_words = mask.get("raw_words")
    fresh_mask = mask.get("fresh")
    if not isinstance(fresh_mask, bool):
        errors.append("capability_mask_fresh_invalid")
        fresh_mask = False
    if fresh_mask:
        if not _valid_word_list(raw_words, 4):
            errors.append("capability_mask_words_invalid")
        else:
            try:
                from .ems_controller.plan import (
                    mask_self_bits_set, mask_supports_address,
                    mask_words_valid,
                )
                computed_valid = mask_words_valid(raw_words)
                computed_self = mask_self_bits_set(raw_words, expected_base)
                spec = _owner_block_spec(name)
                if spec is not None:
                    if block.get("address") != spec.address or \
                            block.get("count") != spec.count:
                        errors.append("block_address_count_mismatch")
                    block_start = int(spec.address)
                    block_width = int(spec.count)
                else:
                    block_start = int(block.get("address") or 0)
                    block_width = int(block.get("count") or 0)
                supported = [
                    mask_supports_address(
                        raw_words, expected_base, block_start + offset)
                    for offset in range(block_width)
                ]
                computed_supported_addresses = [
                    block_start + offset
                    for offset, flag in enumerate(supported) if flag]
                computed_unsupported_addresses = [
                    block_start + offset
                    for offset, flag in enumerate(supported) if not flag]
            except Exception:  # noqa: BLE001
                errors.append("capability_mask_words_uncheckable")
                computed_valid = computed_self = False
                supported = []
                computed_supported_addresses = []
                computed_unsupported_addresses = []
            if mask.get("outcome") != "success":
                errors.append("capability_mask_outcome_not_success")
            if not computed_valid or mask.get("words_valid") is not True:
                errors.append("capability_mask_words_invalid")
            if not computed_self or mask.get("self_bits_valid") is not True:
                errors.append("capability_mask_self_bits_invalid")
            if isinstance(mask.get("supported_addresses"), list) and \
                    sorted(mask["supported_addresses"]) != \
                    sorted(computed_supported_addresses):
                errors.append("capability_mask_supported_addresses_mismatch")
            if isinstance(mask.get("unsupported_addresses"), list) and \
                    sorted(mask["unsupported_addresses"]) != \
                    sorted(computed_unsupported_addresses):
                errors.append("capability_mask_unsupported_addresses_mismatch")
            if supported and all(supported) and outcome == "unsupported_by_mask":
                errors.append("capability_mask_claims_supported_block_skipped")
            if outcome == "success" and supported and not all(supported):
                errors.append("success_with_mask_not_supporting_block")
        age_s = _numeric(mask.get("age_s"))
        max_age_s = _numeric(mask.get("max_age_s"))
        if age_s is None or age_s < 0 or max_age_s is None or \
                max_age_s <= 0 or age_s > max_age_s + 1e-9:
            errors.append("capability_mask_not_fresh_by_age")
    elif outcome == "unsupported_by_mask":
        errors.append("unsupported_block_with_nonfresh_mask")
    # Capability-mask exception outcomes must remain explicit and tied to the
    # mask evidence rather than silently treated as successful acquisition.
    if outcome == "unsupported_by_mask":
        if status != "unsupported":
            errors.append("unsupported_outcome_status_mismatch")
        if block.get("fresh") is not False or block.get("raw_words") is not None:
            errors.append("unsupported_outcome_exposed_measurement")
        if not fresh_mask:
            errors.append("unsupported_outcome_mask_not_fresh")
    elif outcome in ("capability_unknown", "mask_not_acquired",
                     "not_attempted"):
        if status != "unknown":
            errors.append("unknown_outcome_status_mismatch")
        if block.get("fresh") is not False or block.get("raw_words") is not None:
            errors.append("unknown_outcome_exposed_measurement")
        if fresh_mask:
            errors.append("unknown_outcome_with_fresh_valid_mask_evidence")
        reason = mask.get("reason")
        if not _nonempty_text(reason):
            errors.append("unknown_outcome_mask_reason_missing")
        mask_outcome = mask.get("outcome")
        if outcome == "mask_not_acquired":
            if mask_outcome not in ("not_acquired", None):
                errors.append("mask_not_acquired_evidence_mismatch")
        elif outcome == "capability_unknown":
            if mask_outcome in (None, "success"):
                errors.append("capability_unknown_evidence_mismatch")
        elif outcome == "not_attempted":
            if mask_outcome not in ("not_attempted", None):
                errors.append("not_attempted_evidence_mismatch")
    elif outcome == "success":
        if status != "supported":
            errors.append("success_without_supported_mask")
        if not fresh_mask:
            errors.append("success_with_nonfresh_mask")
    elif status not in ("supported", "unsupported", "unknown"):
        errors.append("capability_status_invalid")
    return errors


def _owner_snapshot_summary(payload: Any,
                            expected_device_id: str) -> dict[str, Any]:
    violations = _owner_violations()
    details: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "ok": False, "error": None, "violations": violations,
        "violation_details": details, "contract": None,
        "service": None, "service_version": None,
        "device_id": None, "owner_id": None,
        "catalogue_id": None, "catalogue_version": None,
        "config_digest": None, "sequence": None,
        "generated_at": None, "cycle_started_at": None,
        "cycle_completed_at": None, "generated_epoch": None,
        "cycle_started_epoch": None, "cycle_completed_epoch": None,
        "communication_outcome": None, "overrun": False,
        "paused_for_ownership": False, "gateway": {}, "scheduling": {},
        "block_count": 0, "successful_blocks": 0, "fresh_success_blocks": 0,
        "block_outcomes": {}, "essential_failures": [],
        "pcu": {"present": False, "withheld_count": 0,
                "verified_count": 0, "selected_module": None,
                "identity_serial_ascii": None, "identity_reason": None},
        "pcu_dual": None,
    }

    def inc(kind: str, detail: str | None = None) -> None:
        violations[kind] = violations.get(kind, 0) + 1
        if len(details) < 25:
            details.append({"kind": kind, "detail": detail})

    if not isinstance(payload, Mapping):
        summary["ok"] = True
        summary["error"] = "payload_not_object"
        inc("protocol", "snapshot_payload_not_object")
        return summary
    summary["ok"] = True
    for field in ("contract", "service", "service_version", "device_id",
                  "owner_id", "catalogue_id", "catalogue_version",
                  "config_digest", "communication_outcome"):
        summary[field] = payload.get(field)
    if payload.get("contract") != LOCAL_OWNER_SNAPSHOT_CONTRACT:
        inc("protocol", "snapshot_contract_invalid")
    if payload.get("service") != LOCAL_OWNER_SERVICE:
        inc("protocol", "snapshot_service_identity_invalid")
    if not _nonempty_text(payload.get("service_version")):
        inc("provenance", "snapshot_service_version_missing")
    if payload.get("device_id") != expected_device_id:
        inc("provenance", "snapshot_device_identity_mismatch")
    if not _nonempty_text(payload.get("owner_id")):
        inc("provenance", "snapshot_owner_id_missing")
    for field in ("catalogue_id", "catalogue_version", "config_digest"):
        if not _nonempty_text(payload.get(field)):
            inc("provenance", f"snapshot_{field}_missing")
    if payload.get("read_only") is not True or \
            payload.get("physical_write_capability") is not False or \
            payload.get("command_credentials_configured") is not False:
        inc("read_only_boundary", "snapshot_read_only_markers_invalid")
    if not _nonnegative_int(payload.get("sequence")):
        inc("protocol", "snapshot_sequence_invalid")
    else:
        summary["sequence"] = int(payload["sequence"])
    for field in ("generated_at", "cycle_started_at", "cycle_completed_at"):
        value = payload.get(field)
        summary[field] = value
        epoch = _parse_iso(value)
        summary[f"{field[:-3]}_epoch"] = epoch
        if epoch is None:
            inc("missing_timestamps", f"snapshot_{field}_invalid")
    started_epoch = summary.get("cycle_started_epoch")
    completed_epoch = summary.get("cycle_completed_epoch")
    generated_epoch = summary.get("generated_epoch")
    if isinstance(started_epoch, (int, float)) and \
            isinstance(completed_epoch, (int, float)) and \
            completed_epoch < started_epoch:
        inc("missing_timestamps", "snapshot_cycle_timestamp_order_invalid")
    if isinstance(generated_epoch, (int, float)) and \
            isinstance(completed_epoch, (int, float)) and \
            generated_epoch < completed_epoch:
        inc("missing_timestamps", "snapshot_generated_before_completed")
    if not _nonempty_text(payload.get("communication_outcome")):
        inc("protocol", "snapshot_communication_outcome_missing")
    elif payload.get("communication_outcome") not in OWNER_COMMUNICATION_OUTCOMES:
        inc("protocol", "snapshot_communication_outcome_invalid")
    if not isinstance(payload.get("overrun"), bool):
        inc("protocol", "snapshot_overrun_invalid")
    else:
        summary["overrun"] = bool(payload.get("overrun"))
    if not isinstance(payload.get("paused_for_ownership"), bool):
        inc("protocol", "snapshot_paused_for_ownership_invalid")
    else:
        summary["paused_for_ownership"] = bool(
            payload.get("paused_for_ownership"))
    gateway = payload.get("gateway")
    if not isinstance(gateway, Mapping):
        inc("provenance", "snapshot_gateway_missing")
        gateway = {}
    else:
        summary["gateway"] = {
            "protocol": gateway.get("protocol"),
            "channel": gateway.get("channel"),
            "slave_id": gateway.get("slave_id"),
            "gateway_session_id": gateway.get("gateway_session_id"),
            "write_capability": gateway.get("write_capability"),
        }
        if not _nonempty_text(gateway.get("channel")) or \
                not _positive_int(gateway.get("slave_id")) or \
                not _nonempty_text(gateway.get("protocol")):
            inc("provenance", "snapshot_gateway_identity_invalid")
        if gateway.get("write_capability") is not False:
            inc("read_only_boundary", "snapshot_gateway_write_capability")
    scheduling = payload.get("scheduling")
    if not isinstance(scheduling, Mapping):
        inc("protocol", "snapshot_scheduling_missing")
        scheduling = {}
    poll_interval = _numeric(scheduling.get("poll_interval_s"))
    cycle_budget = _numeric(scheduling.get("cycle_budget_s"))
    last_duration = _numeric(scheduling.get("last_cycle_duration_s"))
    last_estimated = _numeric(scheduling.get("last_cycle_estimated_s"))
    max_control = scheduling.get("max_control_blocks_per_cycle")
    if poll_interval is None or poll_interval <= 0:
        inc("protocol", "snapshot_poll_interval_invalid")
    if cycle_budget is None or cycle_budget <= 0:
        inc("protocol", "snapshot_cycle_budget_invalid")
    if last_duration is None or last_duration < 0:
        inc("protocol", "snapshot_last_cycle_duration_invalid")
    if last_estimated is None or last_estimated < 0:
        inc("protocol", "snapshot_last_cycle_estimated_invalid")
    if not _nonnegative_int(max_control):
        inc("protocol", "snapshot_max_control_blocks_invalid")
    if isinstance(last_duration, (int, float)) and \
            isinstance(poll_interval, (int, float)) and \
            last_duration > poll_interval + 0.001 and \
            payload.get("overrun") is not True:
        inc("protocol", "snapshot_unreported_overrun")
    summary["scheduling"] = {
        "poll_interval_s": poll_interval,
        "cycle_budget_s": cycle_budget,
        "last_cycle_duration_s": last_duration,
        "last_cycle_estimated_s": last_estimated,
        "max_control_blocks_per_cycle": max_control,
        "last_control_blocks": scheduling.get("last_control_blocks"),
    }
    blocks = payload.get("blocks")
    if not isinstance(blocks, Mapping) or not blocks:
        inc("protocol", "snapshot_blocks_missing")
        blocks = {}
    summary["block_count"] = len(blocks)
    summary["missing_required_blocks"] = []
    essential_failures: list[dict[str, Any]] = []
    pcu_blocks: dict[str, Mapping[str, Any]] = {}
    selector_check: Mapping[str, Any] | None = None
    snapshot_sequence = summary.get("sequence")
    for name, block in blocks.items():
        if not isinstance(block, Mapping):
            inc("protocol", f"block_not_object:{name}")
            continue
        if block.get("name") != name:
            inc("protocol", f"block_name_mismatch:{name}")
        outcome = block.get("outcome")
        outcome_text = str(outcome) if outcome is not None else ""
        if not outcome_text:
            inc("protocol", f"block_outcome_missing:{name}")
        outcomes = summary["block_outcomes"]
        outcomes[outcome_text or "missing"] = outcomes.get(
            outcome_text or "missing", 0) + 1
        fresh = block.get("fresh")
        if not isinstance(fresh, bool):
            inc("protocol", f"block_fresh_invalid:{name}")
            fresh = False
        block_count = block.get("count")
        if not _positive_int(block_count):
            inc("protocol", f"block_count_invalid:{name}")
        expected_spec = _owner_block_spec(name)
        if expected_spec is not None and (
                block.get("address") != expected_spec.address or
                block.get("count") != expected_spec.count):
            inc("protocol", f"block_identity_mismatch:{name}")
        if block.get("source") != "local_acquisition":
            inc("provenance", f"block_source_invalid:{name}")
        observed_sequence = block.get("observed_sequence")
        if observed_sequence is not None:
            if not _nonnegative_int(observed_sequence) or (
                    isinstance(snapshot_sequence, int) and
                    int(observed_sequence) > snapshot_sequence):
                inc("provenance",
                    f"block_observed_sequence_invalid:{name}")
        elif outcome_text != "not_acquired":
            inc("provenance", f"block_observed_sequence_missing:{name}")
        age_s = _numeric(block.get("age_s"))
        max_age_s = _numeric(block.get("max_age_s"))
        if outcome_text == "not_acquired":
            if age_s is not None or fresh:
                inc("freshness", f"block_not_acquired_freshness_invalid:{name}")
        elif age_s is None or age_s < 0:
            inc("freshness", f"block_age_invalid:{name}")
        if max_age_s is None or max_age_s <= 0:
            inc("freshness", f"block_max_age_invalid:{name}")
        if fresh and age_s is not None and max_age_s is not None and \
                age_s > max_age_s + 1e-9:
            inc("freshness", f"block_fresh_beyond_max_age:{name}")
        if outcome_text == "success":
            summary["successful_blocks"] += 1
            if fresh:
                summary["fresh_success_blocks"] += 1
                raw = block.get("raw_words")
                if not isinstance(raw, list) or not raw:
                    inc("success_missing_raw", f"success_without_raw:{name}")
                elif not all(
                        isinstance(word, int) and not isinstance(word, bool)
                        and 0 <= word <= 0xFFFF for word in raw):
                    inc("invalid_raw_words_json",
                        f"success_raw_words_invalid:{name}")
                elif _positive_int(block_count) and len(raw) != block_count:
                    inc("invalid_raw_words_json",
                        f"success_raw_length_mismatch:{name}")
            else:
                inc("failed_block_decode_success",
                    f"success_not_fresh:{name}")
        elif outcome_text == "attribution_withheld":
            pass
        else:
            if fresh:
                inc("failed_block_decode_success",
                    f"failed_block_marked_fresh:{name}")
            if block.get("raw_words") is not None:
                inc("failed_block_decode_success",
                    f"failed_block_exposed_raw:{name}")
        requested = block.get("request_started_at")
        received = block.get("response_received_at")
        if outcome_text not in _OWNER_SKIP_OUTCOMES:
            request_epoch = _parse_iso(requested)
            response_epoch = _parse_iso(received)
            if request_epoch is None or response_epoch is None:
                inc("missing_timestamps", f"block_timestamps_missing:{name}")
            elif response_epoch < request_epoch:
                inc("missing_timestamps",
                    f"block_timestamp_order_invalid:{name}")
            else:
                if isinstance(generated_epoch, (int, float)) and \
                        response_epoch > generated_epoch + 0.001:
                    inc("missing_timestamps",
                        f"block_capture_after_snapshot_generated:{name}")
                if fresh and isinstance(generated_epoch, (int, float)) and \
                        max_age_s is not None and max_age_s > 0 and \
                        generated_epoch - response_epoch > max_age_s + 0.001:
                    inc("freshness",
                        f"block_capture_outside_max_age:{name}")
                if isinstance(observed_sequence, int) and \
                        not isinstance(observed_sequence, bool) and \
                        observed_sequence == snapshot_sequence:
                    if isinstance(started_epoch, (int, float)) and \
                            request_epoch < started_epoch - 0.001:
                        inc("missing_timestamps",
                            f"block_capture_before_cycle_started:{name}")
                    if isinstance(completed_epoch, (int, float)) and \
                            response_epoch > completed_epoch + 0.001:
                        inc("missing_timestamps",
                            f"block_capture_after_cycle_completed:{name}")
        provenance = block.get("provenance")
        if not isinstance(provenance, Mapping):
            inc("provenance", f"block_provenance_missing:{name}")
        else:
            provenance_errors = []
            if provenance.get("source") != "local_acquisition":
                provenance_errors.append("source")
            if provenance.get("device_id") != expected_device_id:
                provenance_errors.append("device_id")
            if provenance.get("owner_id") != payload.get("owner_id"):
                provenance_errors.append("owner_id")
            if provenance.get("transport") != "remote_rtu_gateway_fc03":
                provenance_errors.append("transport")
            if provenance.get("gateway_channel") != gateway.get("channel"):
                provenance_errors.append("gateway_channel")
            if provenance.get("gateway_slave_id") != gateway.get("slave_id"):
                provenance_errors.append("gateway_slave_id")
            if provenance.get("gateway_protocol") != gateway.get("protocol"):
                provenance_errors.append("gateway_protocol")
            if provenance.get("gateway_session_id") != gateway.get(
                    "gateway_session_id") and (
                    observed_sequence is None or
                    not isinstance(snapshot_sequence, int) or
                    not isinstance(observed_sequence, int) or
                    observed_sequence == snapshot_sequence):
                provenance_errors.append("gateway_session_id")
            expected_provenance_sequence = (
                observed_sequence if observed_sequence is not None
                else snapshot_sequence)
            if provenance.get("acquisition_sequence") != expected_provenance_sequence:
                provenance_errors.append("acquisition_sequence")
            if isinstance(observed_sequence, int) and isinstance(
                    snapshot_sequence, int) and \
                    observed_sequence > snapshot_sequence:
                provenance_errors.append("acquisition_sequence_future")
            if provenance.get("catalogue_id") != payload.get("catalogue_id"):
                provenance_errors.append("catalogue_id")
            if provenance.get("catalogue_version") != payload.get(
                    "catalogue_version"):
                provenance_errors.append("catalogue_version")
            if provenance.get("config_digest") != payload.get("config_digest"):
                provenance_errors.append("config_digest")
            if provenance.get("write_capability") is not False:
                provenance_errors.append("write_capability")
            if provenance_errors:
                inc("provenance",
                    f"block_provenance_mismatch:{name}:" +
                    ",".join(provenance_errors))
        last_success = block.get("last_success")
        if isinstance(last_success, Mapping) and \
                last_success.get("fresh") is True:
            inc("failed_block_decode_success",
                f"last_success_marked_fresh:{name}")
        capability_errors = _owner_capability_errors(
            name, block, outcome_text, snapshot_sequence)
        if capability_errors:
            inc("capability_mask",
                f"block_capability_invalid:{name}:" +
                ",".join(capability_errors))
        if name in _OWNER_ESSENTIAL_BLOCKS and \
                outcome_text not in _OWNER_SKIP_OUTCOMES and not (
                    outcome_text == "success" and fresh):
            essential_failures.append({
                "name": name, "outcome": outcome_text, "fresh": bool(fresh),
                "error_category": block.get("error_category"),
            })
        if name in _OWNER_PCU_BLOCKS:
            pcu_blocks[name] = block
            if selector_check is None and isinstance(
                    block.get("selector_check"), Mapping):
                selector_check = block.get("selector_check")
    missing_required = sorted(
        name for name in _OWNER_ESSENTIAL_BLOCKS if name not in blocks)
    summary["missing_required_blocks"] = missing_required
    for name in missing_required:
        inc("protocol", f"required_block_missing:{name}")
        essential_failures.append({
            "name": name, "outcome": "missing", "fresh": False,
            "error_category": "required_block_missing",
        })
    summary["essential_failures"] = essential_failures
    if payload.get("communication_outcome") == "success" and essential_failures:
        inc("essential_unavailable", "essential_unavailable_with_success_outcome")

    # Selected-module PCU attribution validation.
    pcu_summary = summary["pcu"]
    pcu_blocks = {
        name: block for name, block in pcu_blocks.items()
        if str(block.get("outcome") or "") not in _OWNER_SKIP_OUTCOMES
    }
    if pcu_blocks:
        pcu_summary["present"] = True
        if isinstance(selector_check, Mapping):
            identity = selector_check.get("identity")
            if not isinstance(identity, Mapping):
                identity = {}
            serial = selector_check.get(
                "identity_serial_ascii", identity.get("serial_ascii"))
            pcu_summary["identity_serial_ascii"] = serial
            pcu_summary["identity_reason"] = selector_check.get(
                "identity_reason", identity.get("reason"))
            before_raw = selector_check.get("before_raw")
            after_raw = selector_check.get("after_raw")
            before_value = (before_raw[0] if isinstance(before_raw, (list, tuple))
                            and len(before_raw) == 1 and
                            _positive_int(before_raw[0]) and
                            1 <= before_raw[0] <= 32 else None)
            after_value = (after_raw[0] if isinstance(after_raw, (list, tuple))
                           and len(after_raw) == 1 and
                           _positive_int(after_raw[0]) and
                           1 <= after_raw[0] <= 32 else None)
            selector_before = selector_check.get("selector_before")
            selector_after = selector_check.get("selector_after")
            bracket_valid = bool(
                before_value is not None and after_value is not None and
                _positive_int(selector_before) and
                _positive_int(selector_after) and
                int(selector_before) == before_value and
                int(selector_after) == after_value and
                before_value == after_value)
            if before_value is not None:
                pcu_summary["selected_module"] = int(before_value)
            elif _positive_int(selector_before) and 1 <= selector_before <= 32:
                pcu_summary["selected_module"] = int(selector_before)
            if before_value is not None and after_value is not None and \
                    before_value != after_value and \
                    selector_check.get("consistent") is True:
                inc("pcu_attribution", "selector_inconsistent_claimed")
            selected_identity = None
            if "selected_identity" in selector_check:
                selected_identity = selector_check.get("selected_identity")
                if not isinstance(selected_identity, Mapping):
                    inc("pcu_attribution", "selected_identity_invalid")
                else:
                    if selected_identity.get("verified") is not True:
                        inc("pcu_attribution", "selected_identity_unverified")
                    raw_identity = selected_identity.get("identity_raw_words")
                    decoded = _decode_owner_pcu_identity(raw_identity)
                    if not isinstance(raw_identity, list) or not raw_identity or \
                            not decoded:
                        inc("pcu_attribution",
                            "selected_identity_raw_missing_or_invalid")
                    else:
                        if decoded.get("module_id") != selected_identity.get(
                                "module_id") or (
                                not _nonempty_text(
                                    selected_identity.get("serial_ascii")) or
                                decoded.get("serial_ascii") !=
                                selected_identity.get("serial_ascii")):
                            inc("pcu_attribution",
                                "selected_identity_decode_mismatch")
                    if before_value is not None and (
                            selected_identity.get("module_id") != before_value):
                        inc("pcu_attribution",
                            "selected_identity_module_mismatch")
            for name, block in pcu_blocks.items():
                outcome_text = str(block.get("outcome") or "")
                fresh = block.get("fresh") is True
                if outcome_text == "success" and fresh:
                    pcu_summary["verified_count"] += 1
                    if not isinstance(selector_check, Mapping):
                        continue
                    if not bracket_valid:
                        inc("pcu_attribution",
                            f"selector_bracket_invalid_fresh:{name}")
                    if selector_check.get("consistent") is not True:
                        inc("pcu_attribution", "selector_inconsistent_fresh")
                    if selector_check.get("before_outcome") != "success" or \
                            selector_check.get("after_outcome") != "success":
                        inc("pcu_attribution",
                            "selector_bracket_outcome_not_success_fresh")
                    if selector_check.get("attribution") != "verified":
                        inc("pcu_attribution",
                            "attribution_not_verified_fresh")
                    identity = selector_check.get("identity")
                    if not isinstance(identity, Mapping):
                        identity = {}
                    identity_verified = selector_check.get(
                        "identity_verified", identity.get("verified"))
                    if selector_check.get("module_identity_verified") is False or \
                            identity_verified is not True:
                        inc("pcu_attribution", "identity_unverified_fresh")
                    serial = selector_check.get(
                        "identity_serial_ascii", identity.get("serial_ascii"))
                    if not _nonempty_text(serial):
                        inc("pcu_attribution", "serial_missing_fresh")
                    identity_module = selector_check.get(
                        "identity_module_id", identity.get("module_id"))
                    if not _positive_int(identity_module) or \
                            before_value is None or \
                            identity_module != before_value:
                        inc("pcu_attribution",
                            "module_identity_mismatch_fresh")
                    if name == "pcu_selector":
                        raw = block.get("raw_words")
                        if not (isinstance(raw, list) and len(raw) == 1 and
                                before_value is not None and
                                raw[0] == before_value):
                            inc("pcu_attribution",
                                "selector_block_module_mismatch_fresh")
                    if selected_identity is not None:
                        if selected_identity.get("module_id") != before_value or \
                                selected_identity.get("serial_ascii") != serial:
                            inc("pcu_attribution",
                                "selected_identity_mismatch_fresh")
                elif outcome_text == "attribution_withheld":
                    pcu_summary["withheld_count"] += 1
                    if fresh or block.get("raw_words") is not None or \
                            block.get("attribution_withheld") is not True:
                        inc("pcu_attribution", "withheld_value_exposed")
                    withheld = block.get("withheld_raw_words")
                    block_count = block.get("count")
                    if not (isinstance(withheld, list) and withheld and
                            all(isinstance(word, int) and
                                not isinstance(word, bool) and
                                0 <= word <= 0xFFFF for word in withheld) and
                            _positive_int(block_count) and
                            len(withheld) == block_count):
                        inc("pcu_attribution", "withheld_raw_invalid")
                    if not isinstance(selector_check, Mapping) or \
                            selector_check.get("attribution") != "withheld":
                        inc("pcu_attribution", "withheld_selector_check_invalid")
                    if isinstance(selector_check, Mapping) and \
                            "selected_identity" in selector_check:
                        selected_identity = selector_check.get(
                            "selected_identity")
                        if isinstance(selected_identity, Mapping) and \
                                selected_identity.get("verified") is True and \
                                not _nonempty_text(
                                    selected_identity.get("serial_ascii")):
                            inc("pcu_attribution",
                                "withheld_selected_identity_invalid")
    else:
        # Selected PCU blocks can be absent when PCU telemetry is disabled.
        pcu_summary["present"] = False

    # Optional automatic dual-PCU summary validation.
    dual = payload.get("pcu_dual")
    if isinstance(dual, Mapping):
        dual_summary: dict[str, Any] = {
            "present": True, "enabled": dual.get("enabled") is True,
            "restoration": None, "modules": {}, "energy": {},
            "unhealthy_modules": [],
            "blocked_reason": dual.get("blocked_reason"),
            "publication_error": dual.get("publication_error"),
            "energy_error": dual.get("energy_error"),
        }
        if dual.get("publication_error"):
            inc("pcu_attribution", "pcu_dual_publication_error")
        if dual.get("energy_error"):
            inc("energy_continuity", "pcu_dual_energy_error")
        if dual_summary["enabled"]:
            restoration = dual.get("restoration")
            if isinstance(restoration, Mapping):
                dual_summary["restoration"] = {
                    "required": restoration.get("required") is True,
                    "verified": restoration.get("verified") is True,
                    "status": restoration.get("status"),
                    "blocked_reason": restoration.get("blocked_reason"),
                }
                if restoration.get("required") is True and \
                        restoration.get("verified") is not True:
                    inc("pcu_attribution", "pcu_dual_restoration_unresolved")
            else:
                inc("pcu_attribution", "pcu_dual_restoration_missing")
            if dual.get("blocked_reason"):
                inc("pcu_attribution", "pcu_dual_blocked")
            modules = dual.get("modules")
            if not isinstance(modules, Mapping):
                inc("pcu_attribution", "pcu_dual_modules_missing")
                modules = {}
            serials: dict[str, list[str]] = {}
            for key in ("1", "2"):
                module = modules.get(key)
                if not isinstance(module, Mapping):
                    inc("pcu_attribution",
                        f"pcu_dual_module_missing:{key}")
                    dual_summary["unhealthy_modules"].append(key)
                    continue
                module_fresh = module.get("fresh") is True
                if not module_fresh:
                    dual_summary["unhealthy_modules"].append(key)
                serial = module.get("serial_ascii")
                last_error = module.get("last_error")
                captured_at = module.get("captured_at")
                dual_summary["modules"][key] = {
                    "fresh": module_fresh,
                    "serial_ascii": serial,
                    "captured_at": captured_at,
                    "status": module.get("status"),
                    "last_error": last_error,
                    "capture_count": module.get("capture_count"),
                    "consecutive_failures": module.get("consecutive_failures"),
                }
                if last_error and any(
                        token in str(last_error).lower() for token in
                        ("serial", "identity", "conflict")):
                    inc("pcu_attribution",
                        f"pcu_dual_identity_error:{key}:{last_error}")
                if module_fresh:
                    if module.get("module") != int(key):
                        inc("pcu_attribution",
                            f"pcu_dual_module_id_mismatch:{key}")
                    if not _nonempty_text(serial):
                        inc("pcu_attribution",
                            f"pcu_dual_serial_missing_fresh:{key}")
                    else:
                        serials.setdefault(str(serial).strip(), []).append(key)
                    if _parse_iso(captured_at) is None:
                        inc("missing_timestamps",
                            f"pcu_dual_captured_at_invalid:{key}")
                    raw_blocks = module.get("raw_blocks")
                    if not isinstance(raw_blocks, Mapping):
                        inc("success_missing_raw",
                            f"pcu_dual_raw_blocks_missing:{key}")
                    else:
                        required_raw_blocks = [
                            "identity", "state_temperature", "electrical"]
                        if key == "1":
                            required_raw_blocks.extend(
                                ["selector_before", "selector_after"])
                        else:
                            required_raw_blocks.extend(
                                ["selector_before", "selector_after_select",
                                 "selector_after_restore"])
                        for block_name in required_raw_blocks:
                            raw_block = raw_blocks.get(block_name)
                            if not isinstance(raw_block, Mapping) or \
                                    raw_block.get("outcome") != "success" or \
                                    not isinstance(raw_block.get("raw_words"), list) or \
                                    not raw_block.get("raw_words"):
                                if block_name.startswith("selector_"):
                                    inc("pcu_attribution",
                                        f"pcu_dual_selector_raw_missing:{key}:{block_name}")
                                else:
                                    inc("success_missing_raw",
                                        f"pcu_dual_raw_missing:{key}:{block_name}")
                                continue
                            if _parse_iso(raw_block.get(
                                    "request_started_at")) is None or \
                                    _parse_iso(raw_block.get(
                                    "response_received_at")) is None:
                                inc("missing_timestamps",
                                    f"pcu_dual_raw_timestamps_missing:{key}:{block_name}")
                        identity_raw = raw_blocks.get("identity")
                        if isinstance(identity_raw, Mapping):
                            decoded = _decode_owner_pcu_identity(
                                identity_raw.get("raw_words"))
                            if not decoded or (
                                    decoded.get("module_id") != int(key) or
                                    decoded.get("serial_ascii") != serial):
                                inc("pcu_attribution",
                                    f"pcu_dual_identity_decode_mismatch:{key}")
                        raw_before_selector = None
                        for selector_name in (
                                "selector_before", "selector_after",
                                "selector_after_select", "selector_after_restore"):
                            selector_block = raw_blocks.get(selector_name)
                            if not isinstance(selector_block, Mapping):
                                continue
                            if selector_block.get("outcome") != "success":
                                inc("pcu_attribution",
                                    f"pcu_dual_selector_outcome_invalid:{key}:{selector_name}")
                                continue
                            raw_selector = selector_block.get("raw_words")
                            if not (isinstance(raw_selector, list) and
                                    len(raw_selector) == 1 and
                                    _positive_int(raw_selector[0]) and
                                    1 <= raw_selector[0] <= 2):
                                inc("pcu_attribution",
                                    f"pcu_dual_selector_invalid:{key}:{selector_name}")
                                continue
                            if selector_name == "selector_before":
                                raw_before_selector = int(raw_selector[0])
                            elif selector_name in (
                                    "selector_after", "selector_after_select"):
                                if raw_selector[0] != int(key):
                                    inc("pcu_attribution",
                                        f"pcu_dual_selector_mismatch:{key}:{selector_name}")
                            elif selector_name == "selector_after_restore":
                                expected_restore = (
                                    raw_before_selector
                                    if raw_before_selector is not None else 1)
                                if raw_selector[0] != expected_restore:
                                    inc("pcu_attribution",
                                        f"pcu_dual_restore_selector_mismatch:{key}:{selector_name}")
                data = module.get("data")
                if module_fresh and isinstance(data, Mapping):
                    identity = data.get("identity")
                    if isinstance(identity, Mapping):
                        if identity.get("module_id") != int(key) or \
                                identity.get("serial_ascii") != serial:
                            inc("pcu_attribution",
                                f"pcu_dual_data_identity_mismatch:{key}")
                    else:
                        inc("pcu_attribution",
                            f"pcu_dual_data_identity_missing:{key}")
                elif module_fresh:
                    inc("pcu_attribution",
                        f"pcu_dual_data_missing:{key}")
            for serial, keys in serials.items():
                if len(keys) > 1:
                    inc("pcu_attribution",
                        f"pcu_dual_duplicate_serial:{serial}")
            energy = dual.get("energy")
            if not isinstance(energy, Mapping):
                inc("energy_continuity", "pcu_dual_energy_missing")
            else:
                for module_key in ("1", "2"):
                    kinds = energy.get(module_key)
                    if not isinstance(kinds, Mapping):
                        inc("energy_continuity",
                            f"pcu_dual_module_energy_missing:{module_key}")
                        continue
                    module = modules.get(module_key)
                    module_fresh = isinstance(module, Mapping) and \
                        module.get("fresh") is True
                    if module_fresh:
                        for kind in ("charge", "discharge", "net"):
                            item = kinds.get(kind)
                            if not isinstance(item, Mapping) or \
                                    _numeric(item.get("value_wh")) is None:
                                inc("energy_continuity",
                                    f"pcu_dual_energy_invalid:{module_key}:{kind}")
                for module_key, kinds in energy.items():
                    if not isinstance(kinds, Mapping):
                        continue
                    for kind, item in kinds.items():
                        if not isinstance(item, Mapping):
                            continue
                        value = _numeric(item.get("value_wh"))
                        if value is None:
                            inc("energy_continuity",
                                f"pcu_dual_energy_nonfinite:{module_key}:{kind}")
                        else:
                            dual_summary["energy"][f"{module_key}:{kind}"] = value
        summary["pcu_dual"] = dual_summary
    persistence = payload.get("pcu_dual_persistence")
    if isinstance(persistence, Mapping):
        if persistence.get("load_error") or persistence.get("last_save_error"):
            inc("storage_errors", "pcu_dual_persistence_error")
    return summary


def _owner_status_summary(payload: Any,
                          expected_device_id: str) -> dict[str, Any]:
    violations = _owner_violations()
    details: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "ok": False, "error": None, "violations": violations,
        "violation_details": details, "contract": None,
        "service": None, "service_version": None, "device_id": None,
        "sequence": None, "generated_at": None, "generated_epoch": None,
        "communication_outcome": None, "read_only": None,
        "physical_write_capability": None, "restart_count": None,
        "cycle_count": None, "successful_cycles": None,
        "failed_cycles": None, "recording_mode": None,
        "recording_closed": None, "summaries": None,
        "ram_history": None, "energy_counters": {},
        "checkpoint_recovery": None, "checkpoint_schema_loaded": None,
        "energy_updated_at": None, "energy_updated_epoch": None,
        "recording_last_error": None, "event_queue_dropped": None,
        "summary_batches_dropped": None, "summary_db_errors": 0,
        "ownership": None, "paused_for_ownership": None,
    }

    def inc(kind: str, detail: str | None = None) -> None:
        violations[kind] = violations.get(kind, 0) + 1
        if len(details) < 25:
            details.append({"kind": kind, "detail": detail})

    if not isinstance(payload, Mapping):
        summary["ok"] = True
        summary["error"] = "payload_not_object"
        inc("protocol", "status_payload_not_object")
        return summary
    summary["ok"] = True
    for field in ("contract", "service", "service_version", "device_id",
                  "communication_outcome"):
        summary[field] = payload.get(field)
    if payload.get("contract") != LOCAL_OWNER_SNAPSHOT_CONTRACT:
        inc("protocol", "status_contract_invalid")
    if payload.get("service") != LOCAL_OWNER_SERVICE:
        inc("protocol", "status_service_identity_invalid")
    if not _nonempty_text(payload.get("service_version")):
        inc("provenance", "status_service_version_missing")
    if payload.get("device_id") != expected_device_id:
        inc("provenance", "status_device_identity_mismatch")
    if payload.get("read_only") is not True or \
            payload.get("physical_write_capability") is not False or \
            payload.get("command_credentials_configured") is not False:
        inc("read_only_boundary", "status_read_only_markers_invalid")
    paused_flag = payload.get("paused_for_ownership")
    if not isinstance(paused_flag, bool):
        inc("protocol", "status_paused_for_ownership_invalid")
    else:
        summary["paused_for_ownership"] = paused_flag
    ownership = payload.get("ownership")
    if not isinstance(ownership, Mapping):
        inc("provenance", "status_ownership_missing")
    else:
        active = ownership.get("active")
        allowed_local = ownership.get("local_acquisition_allowed")
        paused_manual = ownership.get("local_acquisition_paused_for_manual")
        lease = ownership.get("lease")
        ownership_errors: list[str] = []
        if not isinstance(active, bool):
            ownership_errors.append("active_invalid")
        if not isinstance(allowed_local, bool):
            ownership_errors.append("local_acquisition_allowed_invalid")
        if not isinstance(paused_manual, bool):
            ownership_errors.append("manual_pause_flag_invalid")
        if lease is not None and not isinstance(lease, Mapping):
            ownership_errors.append("lease_invalid")
        if isinstance(active, bool) and (lease is not None) != active:
            ownership_errors.append("active_lease_mismatch")
        sanitized_lease = None
        if isinstance(lease, Mapping):
            mode = lease.get("mode")
            owner_id = lease.get("owner_id")
            if mode not in ("local_acquisition", "manual_control",
                            "autonomous_control", "diagnostics_reserved"):
                ownership_errors.append("lease_mode_invalid")
            if not _nonempty_text(owner_id):
                ownership_errors.append("lease_owner_id_missing")
            if lease.get("write_authority") is not False:
                ownership_errors.append("lease_write_authority_invalid")
            expires_at = lease.get("expires_at")
            if expires_at is not None and _parse_iso(expires_at) is None:
                ownership_errors.append("lease_expires_at_invalid")
            sanitized_lease = {
                "lease_id": lease.get("lease_id"),
                "mode": mode,
                "owner_id": owner_id,
                "acquired_at": lease.get("acquired_at"),
                "renewed_at": lease.get("renewed_at"),
                "expires_at": expires_at,
                "write_authority": lease.get("write_authority"),
            }
            if isinstance(allowed_local, bool):
                expected_allowed = mode in (
                    "local_acquisition", "autonomous_control")
                if allowed_local != expected_allowed:
                    ownership_errors.append(
                        "local_acquisition_allowed_inconsistent")
            if isinstance(paused_manual, bool):
                expected_paused = mode in (
                    "manual_control", "diagnostics_reserved")
                if paused_manual != expected_paused:
                    ownership_errors.append("manual_pause_flag_inconsistent")
        if ownership.get("write_authority") is not False:
            ownership_errors.append("status_write_authority_invalid")
        if ownership_errors:
            inc("provenance", "status_ownership_invalid:" +
                ",".join(ownership_errors))
        summary["ownership"] = {
            "active": active,
            "lease": sanitized_lease,
            "local_acquisition_allowed": allowed_local,
            "local_acquisition_paused_for_manual": paused_manual,
            "control_reservation_active": ownership.get(
                "control_reservation_active"),
            "write_authority": ownership.get("write_authority"),
        }
    for field in ("sequence", "restart_count", "cycle_count",
                  "successful_cycles", "failed_cycles", "on_demand_count"):
        if not _nonnegative_int(payload.get(field)):
            inc("protocol", f"status_{field}_invalid")
        elif field != "on_demand_count":
            summary[field] = int(payload[field])
    generated_epoch = _parse_iso(payload.get("generated_at"))
    summary["generated_at"] = payload.get("generated_at")
    summary["generated_epoch"] = generated_epoch
    if generated_epoch is None:
        inc("missing_timestamps", "status_generated_at_invalid")
    if not _nonempty_text(payload.get("communication_outcome")):
        inc("protocol", "status_communication_outcome_missing")
    elif payload.get("communication_outcome") not in OWNER_COMMUNICATION_OUTCOMES:
        inc("protocol", "status_communication_outcome_invalid")
    cycle_count = summary.get("cycle_count")
    successful = summary.get("successful_cycles")
    failed = summary.get("failed_cycles")
    if isinstance(cycle_count, int) and isinstance(successful, int) and \
            isinstance(failed, int) and successful + failed > cycle_count:
        inc("protocol", "status_cycle_counts_inconsistent")
    recording = payload.get("recording")
    if not isinstance(recording, Mapping):
        inc("protocol", "status_recording_missing")
        inc("storage_errors", "status_recording_missing")
        summary["summary_db_errors"] += 1
        return summary
    mode = recording.get("mode")
    summary["recording_mode"] = mode
    if mode not in ("summaries", "off"):
        inc("protocol", f"owner_not_ram_first_recording_mode:{mode}")
    summary["recording_closed"] = recording.get("closed")
    if recording.get("closed") is True:
        inc("protocol", "owner_status_closed")
    last_error = recording.get("last_error")
    summary["recording_last_error"] = last_error
    if last_error:
        inc("storage_errors", f"recording_last_error:{last_error}")
    for field in ("event_queue_dropped", "summary_batches_dropped"):
        value = recording.get(field)
        summary[field] = value
        if not _nonnegative_int(value):
            inc("protocol", f"status_{field}_invalid")
        elif int(value) > 0:
            inc("storage_errors", f"{field}:{value}")
    summaries = recording.get("summaries")
    if not isinstance(summaries, Mapping):
        inc("protocol", "status_summaries_missing")
        inc("storage_errors", "status_summaries_missing")
        summary["summary_db_errors"] += 1
        summaries = {}
    summary["summaries"] = {
        "enabled": summaries.get("enabled"),
        "available": summaries.get("available"),
        "unavailable_reason": summaries.get("unavailable_reason"),
        "last_error": summaries.get("last_error"),
        "db_bytes": summaries.get("db_bytes"),
        "measurement_rows": summaries.get("measurement_rows"),
        "oldest_recorded_at": summaries.get("oldest_recorded_at"),
        "newest_recorded_at": summaries.get("newest_recorded_at"),
    }
    if mode == "summaries":
        if summaries.get("enabled") is not True or \
                summaries.get("available") is not True or \
                summaries.get("unavailable_reason") is not None or \
                summaries.get("last_error") is not None:
            inc("storage_errors", "summary_store_unavailable_or_error")
            summary["summary_db_errors"] += 1
        if not _nonnegative_int(summaries.get("db_bytes")):
            inc("protocol", "status_summary_db_bytes_invalid")
            summary["summary_db_errors"] += 1
        if not _nonnegative_int(summaries.get("measurement_rows")):
            inc("protocol", "status_summary_measurement_rows_invalid")
            summary["summary_db_errors"] += 1
    ram_history = recording.get("ram_history")
    if not isinstance(ram_history, Mapping):
        inc("protocol", "status_ram_history_missing")
    else:
        summary["ram_history"] = {
            "measurement_rows": ram_history.get("measurement_rows"),
            "block_rows": ram_history.get("block_rows"),
            "oldest_recorded_at": ram_history.get("oldest_recorded_at"),
            "newest_recorded_at": ram_history.get("newest_recorded_at"),
            "in_memory": ram_history.get("in_memory"),
        }
        for field in ("measurement_rows", "block_rows"):
            if not _nonnegative_int(ram_history.get(field)):
                inc("protocol", f"status_ram_history_{field}_invalid")
    energy = recording.get("energy")
    if not isinstance(energy, Mapping):
        inc("energy_continuity", "status_energy_missing")
    else:
        updated = energy.get("updated_at")
        updated_epoch = _parse_iso(updated)
        summary["energy_updated_at"] = updated
        summary["energy_updated_epoch"] = updated_epoch
        if updated_epoch is None:
            inc("missing_timestamps", "status_energy_updated_at_invalid")
        counters = energy.get("counters")
        if not isinstance(counters, Mapping) or not counters:
            inc("energy_continuity", "status_energy_counters_missing")
            counters = {}
        for name, item in counters.items():
            if not isinstance(item, Mapping):
                inc("energy_continuity", f"energy_counter_invalid:{name}")
                continue
            value = _numeric(item.get("value_wh"))
            if value is None:
                inc("energy_continuity", f"energy_counter_nonfinite:{name}")
            else:
                summary["energy_counters"][str(name)] = {
                    "value_wh": value,
                    "last_sample_at": item.get("last_sample_at"),
                }
            last_sample = item.get("last_sample_at")
            if last_sample is not None and _parse_iso(last_sample) is None:
                inc("missing_timestamps",
                    f"energy_counter_last_sample_at_invalid:{name}")
        recovery = energy.get("checkpoint_recovery")
        summary["checkpoint_recovery"] = (
            dict(recovery) if isinstance(recovery, Mapping) else recovery)
        schema_loaded = energy.get("checkpoint_schema_loaded")
        summary["checkpoint_schema_loaded"] = schema_loaded
        if not isinstance(recovery, Mapping):
            inc("energy_continuity", "energy_checkpoint_recovery_missing")
        else:
            status_name = recovery.get("status")
            accepted = status_name in ("absent", "loaded_v2", "legacy_v1")
            if not accepted or recovery.get("severity") == "error":
                inc("energy_continuity",
                    f"energy_checkpoint_recovery_invalid:{status_name}")
                if recovery.get("severity") == "error":
                    inc("storage_errors",
                        f"energy_checkpoint_recovery_error:{recovery.get('reason')}")
            expected_schema = {
                "absent": None,
                "loaded_v2": "ari_sofar_energy_checkpoint_v2",
                "legacy_v1": "ari_sofar_energy_checkpoint_v1",
            }.get(str(status_name))
            if accepted and status_name in ("absent", "loaded_v2") and \
                    schema_loaded != expected_schema:
                inc("energy_continuity",
                    f"energy_checkpoint_schema_mismatch:{status_name}:{schema_loaded}")
            elif accepted and status_name == "legacy_v1" and \
                    schema_loaded not in (
                        None, "ari_sofar_energy_checkpoint_v1"):
                inc("energy_continuity",
                    f"energy_checkpoint_schema_mismatch:{status_name}:{schema_loaded}")
    protection = recording.get("protection_state")
    if mode in ("summaries", "off"):
        if not isinstance(protection, Mapping) or \
                protection.get(
                    "last_known_not_current_after_restart") is not True:
            inc("protocol", "protection_state_missing_or_label_invalid")
    elif isinstance(protection, Mapping) and \
            protection.get("last_known_not_current_after_restart") is not True:
        inc("protocol", "protection_state_restart_label_missing")
    return summary


@dataclass(frozen=True)
class OwnerObservationTarget:
    device_id: str
    base_url: str
    token_file: Path | None = None
    host_label: str | None = None
    pid: int | None = None
    pid_file: Path | None = None
    databases: tuple[Path, ...] = ()
    watch_paths: tuple[Path, ...] = ()
    checkpoint_path: Path | None = None
    ems_url: str | None = None
    ems_token_file: Path | None = None


def _owner_path(value: Any, base_dir: Path | None = None) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise AcceptanceError("Owner path must be a non-empty string")
    path = Path(value).expanduser()
    if not path.is_absolute() and base_dir is not None:
        path = base_dir / path
    return _path_private_file(path)


def _normalize_owner_target(raw: Any,
                            base_dir: Path | None = None
                            ) -> OwnerObservationTarget:
    if isinstance(raw, OwnerObservationTarget):
        raw = {
            "device_id": raw.device_id,
            "base_url": raw.base_url,
            "token_file": raw.token_file,
            "host_label": raw.host_label,
            "pid": raw.pid,
            "pid_file": raw.pid_file,
            "databases": raw.databases,
            "watch_paths": raw.watch_paths,
            "checkpoint_path": raw.checkpoint_path,
            "ems_url": raw.ems_url,
            "ems_token_file": raw.ems_token_file,
        }
    if isinstance(raw, Mapping):
        allowed = {
            "device_id", "base_url", "url", "token_file", "host_label",
            "pid", "pid_file", "databases", "summary_database", "database",
            "watch_paths", "checkpoint_path", "energy_checkpoint",
            "ems", "ems_controller", "ems_url", "ems_controller_url",
            "ems_token_file", "ems_controller_token_file",
        }
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise AcceptanceError(
                "Unknown owner configuration key(s): " + ", ".join(unknown))
        device_id = raw.get("device_id")
        base_url = raw.get("base_url", raw.get("url"))
        token_file = raw.get("token_file")
        host_label = raw.get("host_label")
        pid = raw.get("pid")
        pid_file = raw.get("pid_file")
        ems_url = raw.get(
            "ems_url", raw.get("ems_controller_url"))
        ems_token_file = raw.get(
            "ems_token_file", raw.get("ems_controller_token_file"))
        ems_declared = False
        for ems_key in ("ems", "ems_controller"):
            if raw.get(ems_key) is None:
                continue
            ems_raw = raw.get(ems_key)
            if not isinstance(ems_raw, Mapping):
                raise AcceptanceError(
                    "Owner EMS controller configuration must be an object")
            unknown_ems = sorted(
                set(ems_raw) - {"url", "base_url", "token_file",
                                "status_token_file", "enabled"})
            if unknown_ems:
                raise AcceptanceError(
                    "Unknown owner EMS configuration key(s): " +
                    ", ".join(unknown_ems))
            if ems_raw.get("enabled") is False:
                continue
            ems_declared = True
            if ems_url is None:
                ems_url = ems_raw.get("base_url", ems_raw.get("url"))
            if ems_token_file is None:
                ems_token_file = ems_raw.get(
                    "token_file", ems_raw.get("status_token_file"))
        if ems_declared and not _nonempty_text(ems_url):
            raise AcceptanceError(
                "Owner EMS controller configuration requires a url/base_url")
        raw_databases: list[Any] = []
        for key in ("databases",):
            value = raw.get(key)
            if value is not None:
                if not isinstance(value, (list, tuple)):
                    raise AcceptanceError("Owner databases must be a list")
                raw_databases.extend(value)
        for key in ("summary_database", "database"):
            if raw.get(key) is not None:
                raw_databases.append(raw.get(key))
        databases = tuple(
            dict.fromkeys(_owner_path(item, base_dir)
                          for item in raw_databases))
        value = raw.get("watch_paths") or []
        if not isinstance(value, (list, tuple)):
            raise AcceptanceError("Owner watch_paths must be a list")
        watch_paths = tuple(dict.fromkeys(
            _owner_path(item, base_dir) for item in value))
        checkpoint_path = raw.get(
            "checkpoint_path", raw.get("energy_checkpoint"))
    else:
        raise AcceptanceError("Owner target must be an object")
    if not _nonempty_text(device_id) or len(str(device_id)) > 128:
        raise AcceptanceError("Owner device_id must be a non-empty string")
    device_id = str(device_id).strip()
    if not _nonempty_text(base_url):
        raise AcceptanceError(
            f"Owner {device_id} requires an http(s) base_url/url")
    base_url = str(base_url).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AcceptanceError(
            f"Owner {device_id} base_url must be an http(s) URL")
    token_path = (_owner_path(token_file, base_dir)
                  if token_file is not None else None)
    if host_label is not None and not _nonempty_text(host_label):
        host_label = None
    if pid is not None:
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise AcceptanceError(f"Owner {device_id} pid must be positive")
    resolved_databases = tuple(
        dict.fromkeys(_owner_path(item, base_dir) for item in databases))
    resolved_watch = tuple(
        dict.fromkeys(_owner_path(item, base_dir) for item in watch_paths))
    resolved_checkpoint = (_owner_path(checkpoint_path, base_dir)
                           if checkpoint_path is not None else None)
    resolved_pid_file = (_owner_path(pid_file, base_dir)
                         if pid_file is not None else None)
    resolved_ems_url = None
    if ems_url is not None:
        if not _nonempty_text(ems_url):
            raise AcceptanceError(
                f"Owner {device_id} EMS controller url must be non-empty")
        resolved_ems_url = str(ems_url).strip().rstrip("/")
        parsed_ems = urllib.parse.urlsplit(resolved_ems_url)
        if parsed_ems.scheme not in ("http", "https") or \
                not parsed_ems.netloc:
            raise AcceptanceError(
                f"Owner {device_id} EMS controller url must be an http(s) URL")
    resolved_ems_token = (
        _owner_path(ems_token_file, base_dir)
        if ems_token_file is not None else None)
    return OwnerObservationTarget(
        device_id=device_id, base_url=base_url, token_file=token_path,
        host_label=str(host_label).strip() if host_label else None,
        pid=pid, pid_file=resolved_pid_file, databases=resolved_databases,
        watch_paths=resolved_watch, checkpoint_path=resolved_checkpoint,
        ems_url=resolved_ems_url, ems_token_file=resolved_ems_token)


def load_owner_config(path: str | Path) -> tuple[
        tuple[OwnerObservationTarget, ...], dict[str, Any] | None]:
    config_path = _path_private_file(Path(path))
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AcceptanceError(
            f"Cannot read owner configuration {path}: {exc}") from exc
    viewer_raw = None
    if isinstance(raw, Mapping):
        if raw.get("contract") not in (None, OWNER_CONFIG_CONTRACT):
            raise AcceptanceError("Unsupported owner configuration contract")
        allowed = {"contract", "owners", "viewer"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise AcceptanceError(
                "Unknown owner configuration key(s): " + ", ".join(unknown))
        owners_raw = raw.get("owners")
        viewer_raw = raw.get("viewer")
    elif isinstance(raw, list):
        owners_raw = raw
    else:
        raise AcceptanceError("Owner configuration must be a JSON object or list")
    if not isinstance(owners_raw, list) or not owners_raw:
        raise AcceptanceError("Owner configuration requires a non-empty owners list")
    base_dir = config_path.parent
    targets = tuple(
        _normalize_owner_target(item, base_dir) for item in owners_raw)
    ids = [target.device_id for target in targets]
    if len(ids) != len(set(ids)):
        raise AcceptanceError("Owner configuration contains duplicate device_id")
    viewer = None
    if viewer_raw is not None:
        if not isinstance(viewer_raw, Mapping):
            raise AcceptanceError("Owner configuration viewer must be an object")
        unknown = sorted(set(viewer_raw) - {"url", "token_file"})
        if unknown:
            raise AcceptanceError(
                "Unknown viewer configuration key(s): " + ", ".join(unknown))
        url = viewer_raw.get("url")
        if not _nonempty_text(url):
            raise AcceptanceError("Viewer configuration requires url")
        parsed = urllib.parse.urlsplit(str(url).strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise AcceptanceError("Viewer url must be an http(s) URL")
        token_file = viewer_raw.get("token_file")
        viewer = {
            "url": str(url).strip().rstrip("/"),
            "token_file": (
                _owner_path(token_file, base_dir)
                if token_file is not None else None),
        }
    return targets, viewer


def _owner_events_summary(payload: Any,
                          expected_device_id: str | None = None
                          ) -> dict[str, Any]:
    violations = _owner_violations()
    details: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "ok": False, "error": None, "violations": violations,
        "violation_details": details, "contract": None,
        "read_only": None, "count": None, "events": [],
        "storage_bytes": None, "retained_cursor": None,
        "next_after": None, "truncated": False,
    }

    def inc(kind: str, detail: str | None = None) -> None:
        violations[kind] = violations.get(kind, 0) + 1
        if len(details) < 25:
            details.append({"kind": kind, "detail": detail})

    if not isinstance(payload, Mapping):
        summary["ok"] = True
        summary["error"] = "payload_not_object"
        inc("protocol", "events_payload_not_object")
        return summary
    summary["ok"] = True
    summary["contract"] = payload.get("contract")
    summary["read_only"] = payload.get("read_only")
    if payload.get("contract") != LOCAL_OWNER_SNAPSHOT_CONTRACT:
        inc("protocol", "events_contract_invalid")
    if payload.get("read_only") is not True:
        inc("read_only_boundary", "events_read_only_marker_invalid")
    count = payload.get("count")
    events = payload.get("events")
    if not _nonnegative_int(count):
        inc("protocol", "events_count_invalid")
        count = None
    if not isinstance(events, list):
        inc("protocol", "events_list_missing")
        events = []
    elif count is not None and len(events) != count:
        inc("protocol", "events_count_mismatch")
    storage_bytes = payload.get("storage_bytes")
    if not _nonnegative_int(storage_bytes):
        inc("protocol", "events_storage_bytes_invalid")
    retained_cursor = payload.get("retained_cursor")
    if retained_cursor is not None and not isinstance(retained_cursor, Mapping):
        inc("protocol", "events_retained_cursor_invalid")
        retained_cursor = None
    summary["count"] = len(events)
    summary["events"] = [
        dict(item) if isinstance(item, Mapping) else item for item in events]
    summary["storage_bytes"] = storage_bytes
    summary["retained_cursor"] = (
        dict(retained_cursor) if isinstance(retained_cursor, Mapping) else None)
    sequences = [
        item.get("sequence") for item in events
        if isinstance(item, Mapping) and _positive_int(item.get("sequence"))]
    summary["next_after"] = max(sequences) if sequences else None
    return summary


def _ems_events_summary(payload: Any, expected_device_id: str) -> dict[str, Any]:
    violations = _owner_violations()
    details: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "ok": False, "error": None, "violations": violations,
        "violation_details": details, "contract": None,
        "service": None, "service_version": None, "shadow_only": None,
        "read_only": None, "count": None, "events": [],
        "storage_bytes": None, "retained_cursor": None,
        "next_after": None, "truncated": False,
        "device_id": expected_device_id,
    }

    def inc(kind: str, detail: str | None = None) -> None:
        violations[kind] = violations.get(kind, 0) + 1
        if len(details) < 25:
            details.append({"kind": kind, "detail": detail})

    if not isinstance(payload, Mapping):
        summary["ok"] = True
        summary["error"] = "payload_not_object"
        inc("protocol", "ems_events_payload_not_object")
        return summary
    summary["ok"] = True
    for field in ("contract", "service", "service_version", "shadow_only"):
        summary[field] = payload.get(field)
    if payload.get("contract") != EMS_CONTROLLER_CONTRACT:
        inc("protocol", "ems_events_contract_invalid")
    if payload.get("service") != EMS_CONTROLLER_SERVICE:
        inc("protocol", "ems_events_service_identity_invalid")
    if not _nonempty_text(payload.get("service_version")):
        inc("provenance", "ems_events_service_version_missing")
    if payload.get("shadow_only") is not True:
        inc("protocol", "ems_events_shadow_only_marker_invalid")
    count = payload.get("count")
    events = payload.get("events")
    if not _nonnegative_int(count):
        inc("protocol", "ems_events_count_invalid")
        count = None
    if not isinstance(events, list):
        inc("protocol", "ems_events_list_missing")
        events = []
    elif count is not None and len(events) != count:
        inc("protocol", "ems_events_count_mismatch")
    storage_bytes = payload.get("storage_bytes")
    if not _nonnegative_int(storage_bytes):
        inc("protocol", "ems_events_storage_bytes_invalid")
    retained_cursor = payload.get("retained_cursor")
    if retained_cursor is not None and not isinstance(retained_cursor, Mapping):
        inc("protocol", "ems_events_retained_cursor_invalid")
        retained_cursor = None
    summary["count"] = len(events)
    summary["events"] = [
        dict(item) if isinstance(item, Mapping) else item for item in events]
    summary["storage_bytes"] = storage_bytes
    summary["retained_cursor"] = (
        dict(retained_cursor) if isinstance(retained_cursor, Mapping) else None)
    sequences = [
        item.get("sequence") for item in events
        if isinstance(item, Mapping) and _positive_int(item.get("sequence"))]
    summary["next_after"] = max(sequences) if sequences else None
    return summary


def _owner_ems_execution_summary(payload: Any,
                                 expected_device_id: str) -> dict[str, Any]:
    violations = _owner_violations()
    details: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "ok": False, "error": None, "violations": violations,
        "violation_details": details, "contract": None,
        "device_id": expected_device_id, "enabled": None,
        "configured": None, "state": None, "active_regulation": None,
        "regulation_confirmed": None, "supervision": None,
        "optional_operation_readiness": None, "authorization_valid": None,
        "ownership": None, "restoration": None,
        "original_snapshot": None, "unresolved_write": None,
        "inflight_write": None, "state_persistence": None,
        "recovery_required": None, "restoration_failed": None,
        "restoration_required": None, "restoration_verified": None,
        "write_count_boot": None, "max_writes_per_boot": None,
        "restart_recovery_writes": None,
        "status_publication": None, "evaluated_at": None,
    }

    def inc(kind: str, detail: str | None = None) -> None:
        violations[kind] = violations.get(kind, 0) + 1
        if len(details) < 30:
            details.append({"kind": kind, "detail": detail})

    if not isinstance(payload, Mapping):
        summary["ok"] = True
        summary["error"] = "payload_not_object"
        inc("protocol", "ems_execution_payload_not_object")
        return summary
    summary["ok"] = True
    summary["contract"] = payload.get("contract")
    if payload.get("contract") != EMS_EXECUTION_CONTRACT:
        inc("protocol", "ems_execution_contract_invalid")
    enabled = payload.get("enabled")
    configured = payload.get("configured")
    if not isinstance(enabled, bool):
        inc("protocol", "ems_execution_enabled_invalid")
    if not isinstance(configured, bool):
        inc("protocol", "ems_execution_configured_invalid")
    summary["enabled"] = enabled
    summary["configured"] = configured
    allowed_states = {
        "monitoring", "paused", "manual_ownership", "fault",
        "recovery_required", "starting", "activating", "active_regulation",
        "communication_lost", "recovering", "restoring",
    }
    state = payload.get("state")
    if not isinstance(state, str) or state not in allowed_states:
        inc("ems_health", f"ems_execution_state_invalid:{state}")
    summary["state"] = state
    active = payload.get("active_regulation")
    confirmed = payload.get("regulation_confirmed")
    if not isinstance(active, bool):
        inc("ems_regulation", "ems_active_regulation_invalid")
        active = False
    if not isinstance(confirmed, bool):
        inc("ems_regulation", "ems_regulation_confirmed_invalid")
        confirmed = False
    summary["active_regulation"] = active
    summary["regulation_confirmed"] = confirmed
    if active and state != "active_regulation":
        inc("ems_regulation",
            f"ems_active_regulation_state_mismatch:{state}")

    supervision = payload.get("supervision")
    supervisor_ok = False
    if not isinstance(supervision, Mapping):
        inc("ems_health", "ems_supervision_missing")
        supervision_summary = None
    else:
        healthy = supervision.get("healthy")
        fresh = supervision.get("fresh")
        age_s = _numeric(supervision.get("age_s"))
        max_age_s = _numeric(supervision.get("max_age_s"))
        blockers = supervision.get("blockers")
        supervisor_errors: list[str] = []
        if not isinstance(healthy, bool):
            supervisor_errors.append("healthy_invalid")
        if not isinstance(fresh, bool):
            supervisor_errors.append("fresh_invalid")
        if not isinstance(blockers, list):
            supervisor_errors.append("blockers_invalid")
            blockers = []
        if max_age_s is None or max_age_s <= 0:
            supervisor_errors.append("max_age_invalid")
        if fresh:
            if age_s is None or age_s < 0 or (
                    max_age_s is not None and age_s > max_age_s + 1e-9):
                supervisor_errors.append("fresh_age_inconsistent")
            if not _parse_iso(supervision.get("last_successful_at")):
                supervisor_errors.append("last_successful_at_invalid")
        if healthy is True and (fresh is not True or blockers):
            supervisor_errors.append("healthy_inconsistent")
        if healthy is False and not blockers:
            supervisor_errors.append("unhealthy_without_blockers")
        if supervisor_errors:
            inc("ems_health", "ems_supervision_invalid:" +
                ",".join(supervisor_errors))
        supervisor_ok = bool(
            healthy is True and fresh is True and not blockers and
            not supervisor_errors)
        supervision_summary = {
            "healthy": healthy, "fresh": fresh, "age_s": age_s,
            "max_age_s": max_age_s, "blockers": list(blockers),
            "last_successful_at": supervision.get("last_successful_at"),
            "last_execution_verified_at": supervision.get(
                "last_execution_verified_at"),
            "last_ownership_renewal_at": supervision.get(
                "last_ownership_renewal_at"),
            "last_communication_failure_at": supervision.get(
                "last_communication_failure_at"),
        }
    summary["supervision"] = supervision_summary

    optional = payload.get("optional_operation_readiness")
    optional_errors: list[str] = []
    optional_summary = None
    optional_ready = False
    if not isinstance(optional, Mapping):
        inc("ems_regulation", "ems_optional_readiness_missing")
    else:
        if optional.get("contract") != "ems_optional_operation_readiness_v1":
            optional_errors.append("contract")
        if optional.get("state") != state:
            optional_errors.append("state_mismatch")
        if optional.get("active_regulation") is not active:
            optional_errors.append("active_regulation_mismatch")
        if optional.get("regulation_confirmed") is not confirmed:
            optional_errors.append("regulation_confirmed_mismatch")
        if optional.get("supervision") != supervision:
            optional_errors.append("supervision_mismatch")
        if optional.get("ownership_held") is not bool(
                isinstance(payload.get("ownership"), Mapping) and
                payload["ownership"].get("held") is True):
            optional_errors.append("ownership_held_mismatch")
        if optional.get("unresolved_write") is not bool(
                payload.get("unresolved_write")):
            optional_errors.append("unresolved_write_mismatch")
        if optional.get("restoration_failed") is not bool(
                payload.get("restoration_failed")):
            optional_errors.append("restoration_failed_mismatch")
        ready = optional.get("ready")
        blockers = optional.get("blockers")
        if not isinstance(ready, bool):
            optional_errors.append("ready_invalid")
        if not isinstance(blockers, list):
            optional_errors.append("blockers_invalid")
            blockers = []
        if ready is True and blockers:
            optional_errors.append("ready_with_blockers")
        if ready is True and not confirmed:
            optional_errors.append("ready_without_regulation_confirmed")
        if optional.get("normal_restoration_obligation_present") is not True                 and optional.get("normal_restoration_obligation_present") is not False:
            optional_errors.append("restoration_obligation_flag_invalid")
        if optional_errors:
            inc("ems_regulation", "ems_optional_readiness_invalid:" +
                ",".join(optional_errors))
        optional_ready = bool(ready is True and not blockers and
                              not optional_errors)
        optional_summary = {
            "contract": optional.get("contract"),
            "evaluated_at": optional.get("evaluated_at"),
            "ready": ready, "blockers": list(blockers), "state": optional.get("state"),
            "active_regulation": optional.get("active_regulation"),
            "regulation_confirmed": optional.get("regulation_confirmed"),
            "authorization_valid": optional.get("authorization_valid"),
            "ownership_held": optional.get("ownership_held"),
            "ownership_mode": optional.get("ownership_mode"),
            "owner_id": optional.get("owner_id"),
            "generation": optional.get("generation"),
            "normal_restoration_obligation_present": optional.get(
                "normal_restoration_obligation_present"),
            "recovery_obligation_present": optional.get(
                "recovery_obligation_present"),
            "unresolved_write": optional.get("unresolved_write"),
            "restoration_failed": optional.get("restoration_failed"),
        }
    summary["optional_operation_readiness"] = optional_summary

    authorization = payload.get("authorization")
    auth_valid = False
    if not isinstance(authorization, Mapping):
        inc("ems_health", "ems_authorization_missing")
    else:
        auth_valid = authorization.get("valid") is True
        if not isinstance(authorization.get("valid"), bool):
            inc("ems_health", "ems_authorization_valid_invalid")
        if authorization.get("blockers") is not None and \
                not isinstance(authorization.get("blockers"), list):
            inc("ems_health", "ems_authorization_blockers_invalid")
    summary["authorization_valid"] = auth_valid

    ownership = payload.get("ownership")
    ownership_summary = None
    ownership_held = False
    ownership_generation = None
    if not isinstance(ownership, Mapping):
        inc("ems_ownership", "ems_ownership_missing")
    else:
        held = ownership.get("held")
        mode = ownership.get("mode")
        owner_id = ownership.get("owner_id")
        gateway_lease = ownership.get("gateway_lease")
        ownership_errors: list[str] = []
        if not isinstance(held, bool):
            ownership_errors.append("held_invalid")
            held = False
        if held:
            if mode != "autonomous_control":
                ownership_errors.append("mode_invalid")
            if not _nonempty_text(owner_id) or not str(owner_id).startswith(
                    f"ems-autonomous:{expected_device_id}:"):
                ownership_errors.append("owner_id_invalid")
            else:
                suffix = str(owner_id).rsplit(":", 1)[-1]
                if not suffix.isdigit():
                    ownership_errors.append("generation_invalid")
                else:
                    ownership_generation = int(suffix)
            if gateway_lease is None:
                ownership_errors.append("gateway_lease_missing")
        elif held is False and gateway_lease is not None:
            ownership_errors.append("gateway_lease_present_while_not_held")
        if gateway_lease is not None:
            if not isinstance(gateway_lease, Mapping):
                ownership_errors.append("gateway_lease_invalid")
            else:
                lease_errors: list[str] = []
                lease_id = gateway_lease.get("lease_id")
                if not _nonempty_text(lease_id):
                    lease_errors.append("lease_id_missing")
                if gateway_lease.get("owner_id") != owner_id or \
                        not _nonempty_text(gateway_lease.get("owner_id")):
                    lease_errors.append("owner_mismatch")
                if gateway_lease.get("mode") != "autonomous_control":
                    lease_errors.append("mode_mismatch")
                ttl_s = _numeric(gateway_lease.get("ttl_s"))
                if ttl_s is None or ttl_s <= 0 or ttl_s > 3600.0 + 1e-9:
                    lease_errors.append("ttl_invalid")
                acquired = _parse_iso(gateway_lease.get("acquired_at"))
                renewed = _parse_iso(gateway_lease.get("renewed_at"))
                if acquired is None:
                    lease_errors.append("acquired_at_invalid")
                if renewed is None:
                    lease_errors.append("renewed_at_invalid")
                if acquired is not None and renewed is not None and \
                        renewed + 0.001 < acquired:
                    lease_errors.append("renewed_before_acquired")
                remaining_raw = gateway_lease.get("remaining_s")
                if remaining_raw is not None:
                    remaining = _numeric(remaining_raw)
                    if remaining is None or remaining < 0:
                        lease_errors.append("remaining_invalid")
                    elif remaining <= 0:
                        lease_errors.append("expired")
                    elif ttl_s is not None and ttl_s > 0 and \
                            remaining > ttl_s + 1.0:
                        lease_errors.append("remaining_exceeds_ttl")
                for marker in ("expired", "released", "revoked"):
                    if gateway_lease.get(marker) is True:
                        lease_errors.append(f"{marker}_marker_true")
                if gateway_lease.get("active") is False:
                    lease_errors.append("active_marker_false")
                if lease_errors:
                    ownership_errors.extend(
                        f"gateway_lease:{error}" for error in lease_errors)
        if ownership_errors:
            inc("ems_ownership", "ems_ownership_invalid:" +
                ",".join(ownership_errors))
        ownership_held = bool(held and not ownership_errors)
        ownership_summary = {
            "held": held, "mode": mode, "owner_id": owner_id,
            "acquired_at": ownership.get("acquired_at"),
            "released_at": ownership.get("released_at"),
            "gateway_lease": (
                dict(gateway_lease)
                if isinstance(gateway_lease, Mapping) else None),
            "last_error": ownership.get("last_error"),
            "generation": ownership_generation,
        }
    summary["ownership"] = ownership_summary

    original = payload.get("original_snapshot")
    original_summary = None
    original_errors: list[str] = []
    if not isinstance(original, Mapping):
        original_errors.append("missing")
    else:
        present = original.get("present")
        digest = original.get("digest")
        error = original.get("error")
        captured_at = original.get("captured_at")
        if not isinstance(present, bool):
            original_errors.append("present_invalid")
        if present:
            if not isinstance(digest, str) or len(digest) != 64 or any(
                    ch not in "0123456789abcdef" for ch in digest):
                original_errors.append("digest_invalid")
            if _parse_iso(captured_at) is None:
                original_errors.append("captured_at_invalid")
            if error:
                original_errors.append("error_present")
            original_values = original.get("original")
            if not isinstance(original_values, Mapping):
                original_errors.append("original_missing")
            else:
                original_fields_ok = True
                for field_name in (
                        "mode", "gdes_w", "blo_w", "bup_w",
                        "timeout_s", "timeout_action"):
                    field_value = original_values.get(field_name)
                    if isinstance(field_value, bool) or \
                            not isinstance(field_value, int):
                        original_errors.append(
                            f"original_{field_name}_invalid")
                        original_fields_ok = False
                if original_fields_ok:
                    if original_values.get("mode") not in (0, 3):
                        original_errors.append("original_mode_out_of_scope")
                    if original_values.get("timeout_s") != 0 or \
                            original_values.get("timeout_action") != 0:
                        original_errors.append(
                            "original_timeout_action_out_of_scope")
                    if original_values.get("blo_w", 0) > original_values.get(
                            "bup_w", 0):
                        original_errors.append("original_blo_gt_bup")
                if not _nonempty_text(original.get("source")):
                    original_errors.append("source_missing")
                canonical_document = {
                    "schema": "ari_sofar_ems_controller_original_v1",
                    "device_id": expected_device_id,
                    "profile": "fixed_passive",
                    "captured_at": captured_at,
                    "source": original.get("source"),
                    "original": dict(original_values),
                }
                if isinstance(digest, str) and \
                        _controller_canonical_sha256(
                            canonical_document) != digest:
                    original_errors.append("digest_mismatch")
        elif present is False:
            if error:
                original_errors.append(
                    f"reported_error:{str(error)[:80]}")
        original_summary = {
            "present": present, "digest": digest,
            "captured_at": captured_at, "source": original.get("source"),
            "error": error,
            "has_original_values": isinstance(original.get("original"), Mapping),
        }
    if original_errors:
        inc("ems_restoration", "ems_original_snapshot_invalid:" +
            ",".join(original_errors))
    summary["original_snapshot"] = original_summary

    restoration_required = payload.get("restoration_required")
    restoration_verified = payload.get("restoration_verified")
    restoration_failed = payload.get("restoration_failed")
    unresolved = payload.get("unresolved_write")
    inflight = payload.get("inflight_write")
    state_persistence = payload.get("state_persistence")
    persistence_failed = payload.get("state_persistence_failed")
    corrupt = payload.get("execution_state_corrupt")
    recovery_required = payload.get("recovery_required")
    restoration_errors: list[str] = []
    for field_name, value in (
            ("restoration_required", restoration_required),
            ("restoration_verified", restoration_verified),
            ("restoration_failed", restoration_failed),
            ("state_persistence_failed", persistence_failed),
            ("execution_state_corrupt", corrupt),
            ("recovery_required", recovery_required)):
        if not isinstance(value, bool):
            restoration_errors.append(f"{field_name}_invalid")
    if restoration_required is True:
        if not isinstance(original_summary, Mapping) or \
                original_summary.get("present") is not True or \
                original_summary.get("error") is not None:
            restoration_errors.append("required_without_valid_original")
    if restoration_verified is True and (
            restoration_required is not False or
            restoration_failed is not False):
        restoration_errors.append("verified_obligation_inconsistent")
    if restoration_failed is True and restoration_required is not True:
        restoration_errors.append("failed_without_required")
    if unresolved is not None:
        if not isinstance(unresolved, Mapping):
            restoration_errors.append("unresolved_write_invalid")
        else:
            if not _nonempty_text(unresolved.get("request_id")):
                restoration_errors.append("unresolved_request_id_missing")
            if unresolved.get("no_automatic_retry") is not True:
                restoration_errors.append("unresolved_no_retry_missing")
            if not isinstance(unresolved.get("expected_words"), list) or \
                    not unresolved.get("expected_words"):
                restoration_errors.append("unresolved_expected_words_missing")
    if inflight is not None:
        if not isinstance(inflight, Mapping):
            restoration_errors.append("inflight_write_invalid")
        elif not _nonempty_text(inflight.get("request_id")):
            restoration_errors.append("inflight_request_id_missing")
    if not isinstance(state_persistence, Mapping) or \
            not isinstance(state_persistence.get("ok"), bool) or \
            not isinstance(state_persistence.get("failed"), bool):
        restoration_errors.append("state_persistence_invalid")
    elif state_persistence.get("ok") != (not state_persistence.get("failed")):
        restoration_errors.append("state_persistence_inconsistent")
    if state_persistence.get("failed") is True and \
            state_persistence.get("ok") is not False:
        restoration_errors.append("state_persistence_failed_not_ok")
    if isinstance(state_persistence, Mapping) and \
            persistence_failed is not None and \
            state_persistence.get("failed") is not persistence_failed:
        restoration_errors.append("state_persistence_flag_mismatch")
    if persistence_failed is True:
        restoration_errors.append("state_persistence_failed")
    if corrupt is True:
        restoration_errors.append("execution_state_corrupt")
    if restoration_errors:
        inc("ems_restoration", "ems_restoration_invalid:" +
            ",".join(restoration_errors))
    summary["restoration"] = {
        "required": restoration_required,
        "verified": restoration_verified,
        "failed": restoration_failed,
        "original_snapshot_present": (
            original_summary.get("present")
            if isinstance(original_summary, Mapping) else None),
        "original_snapshot_digest": (
            original_summary.get("digest")
            if isinstance(original_summary, Mapping) else None),
        "unresolved_write_present": unresolved is not None,
        "inflight_write_present": inflight is not None,
        "state_persistence_ok": (
            state_persistence.get("ok")
            if isinstance(state_persistence, Mapping) else None),
        "state_persistence_failed": persistence_failed,
        "execution_state_corrupt": corrupt,
        "recovery_required": recovery_required,
        "last_restoration_verified_at": payload.get(
            "last_restoration_verified_at"),
    }
    summary["restoration_required"] = restoration_required
    summary["restoration_verified"] = restoration_verified
    summary["restoration_failed"] = restoration_failed
    summary["unresolved_write"] = (
        dict(unresolved) if isinstance(unresolved, Mapping) else unresolved)
    summary["inflight_write"] = (
        dict(inflight) if isinstance(inflight, Mapping) else inflight)
    summary["state_persistence"] = (
        dict(state_persistence) if isinstance(state_persistence, Mapping)
        else state_persistence)
    summary["recovery_required"] = recovery_required
    summary["state_persistence_failed"] = persistence_failed
    summary["execution_state_corrupt"] = corrupt

    write_count = payload.get("write_count_boot")
    max_writes = payload.get("max_writes_per_boot")
    restart_writes = payload.get("restart_recovery_writes")
    if not _nonnegative_int(write_count):
        inc("ems_write_history", "ems_write_count_boot_invalid")
    if not _positive_int(max_writes):
        inc("ems_write_history", "ems_max_writes_per_boot_invalid")
    if not _nonnegative_int(restart_writes):
        inc("ems_write_history", "ems_restart_recovery_writes_invalid")
    write_management = payload.get("write_management")
    rolling_management = bool(
        isinstance(write_management, Mapping) and
        write_management.get("mode") == "rolling_window")
    if isinstance(write_management, Mapping):
        summary["write_management"] = dict(write_management)
        if rolling_management:
            in_window = write_management.get("normal_writes_in_window")
            limit = write_management.get("max_normal_writes_per_window")
            if not _nonnegative_int(in_window):
                inc("ems_write_history", "ems_normal_writes_in_window_invalid")
            if not _positive_int(limit):
                inc("ems_write_history",
                    "ems_max_normal_writes_per_window_invalid")
            if _nonnegative_int(in_window) and _positive_int(limit) and \
                    in_window > limit:
                inc("ems_write_history", "ems_write_rate_window_exceeded_sample")
    if not rolling_management and \
            _nonnegative_int(write_count) and _positive_int(max_writes) and \
            write_count > max_writes:
        inc("ems_write_history", "ems_write_count_exceeds_budget")
    if _nonnegative_int(restart_writes) and _nonnegative_int(write_count) and \
            restart_writes > write_count:
        inc("ems_write_history", "ems_restart_recovery_writes_exceed_total")
    summary["write_count_boot"] = write_count
    summary["max_writes_per_boot"] = max_writes
    summary["restart_recovery_writes"] = restart_writes

    publication = payload.get("status_publication")
    if publication is not None:
        if not isinstance(publication, Mapping):
            inc("ems_health", "ems_execution_status_publication_invalid")
        else:
            fresh = publication.get("fresh")
            age_s = _numeric(publication.get("age_s"))
            max_age = _numeric(publication.get("max_age_s"))
            if not isinstance(fresh, bool):
                inc("ems_health", "ems_publication_fresh_invalid")
            elif fresh and (age_s is None or max_age is None or
                            age_s < 0 or age_s > max_age + 1e-9):
                inc("ems_health", "ems_publication_fresh_age_invalid")
            if publication.get("execution_status_fresh") is False:
                inc("ems_health", "ems_execution_status_stale")
            summary["status_publication"] = dict(publication)
    evaluated_at = (optional_summary.get("evaluated_at")
                    if isinstance(optional_summary, Mapping) else None)
    if evaluated_at is not None and _parse_iso(evaluated_at) is None:
        inc("missing_timestamps", "ems_readiness_evaluated_at_invalid")
    summary["evaluated_at"] = evaluated_at

    # Independent confirmation invariants: never trust regulation_confirmed
    # unless every prerequisite is present and internally coherent.
    if confirmed:
        confirm_errors: list[str] = []
        if not active or state != "active_regulation":
            confirm_errors.append("not_active_regulation")
        if not supervisor_ok:
            confirm_errors.append("supervision_not_healthy_fresh")
        if not auth_valid:
            confirm_errors.append("authorization_invalid")
        if not ownership_held:
            confirm_errors.append("ownership_not_held")
        if unresolved is not None:
            confirm_errors.append("unresolved_write")
        if restoration_failed is not False:
            confirm_errors.append("restoration_failed")
        if restoration_required is not True:
            confirm_errors.append("restoration_obligation_missing")
        if not isinstance(original_summary, Mapping) or \
                original_summary.get("present") is not True or \
                original_summary.get("digest") is None:
            confirm_errors.append("original_snapshot_missing")
        if not optional_ready:
            confirm_errors.append("optional_readiness_not_ready")
        if persistence_failed is not False or corrupt is not False:
            confirm_errors.append("persistence_or_corruption_failed")
        if recovery_required is True:
            confirm_errors.append("recovery_required")
        if isinstance(optional_summary, Mapping):
            opt_owner = optional_summary.get("owner_id")
            if opt_owner != (ownership_summary or {}).get("owner_id"):
                confirm_errors.append("ownership_owner_mismatch")
            opt_generation = optional_summary.get("generation")
            if ownership_generation is not None and \
                    opt_generation != ownership_generation:
                confirm_errors.append("ownership_generation_mismatch")
        if confirm_errors:
            inc("ems_regulation",
                "ems_regulation_confirmed_inconsistent:" +
                ",".join(confirm_errors))
        # Normal active restoration obligation must be present while writes are
        # possible; a failed/unresolved claim is an EMS restoration fault.
        if restoration_failed is True or unresolved is not None or \
                inflight is not None or recovery_required is True or \
                persistence_failed is True or corrupt is True:
            inc("ems_restoration", "ems_recovery_obligation_active")
    return summary


def _owner_ems_status_summary(payload: Any,
                              expected_device_id: str) -> dict[str, Any]:
    violations = _owner_violations()
    details: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "ok": False, "error": None, "violations": violations,
        "violation_details": details, "contract": None, "service": None,
        "service_version": None, "generated_at": None,
        "generated_epoch": None, "device_id": None,
        "status_publication": None, "controller": None,
        "execution": None,
    }

    def inc(kind: str, detail: str | None = None) -> None:
        violations[kind] = violations.get(kind, 0) + 1
        if len(details) < 25:
            details.append({"kind": kind, "detail": detail})

    if not isinstance(payload, Mapping):
        summary["ok"] = True
        summary["error"] = "payload_not_object"
        inc("protocol", "ems_status_payload_not_object")
        return summary
    summary["ok"] = True
    for field in ("contract", "service", "service_version"):
        summary[field] = payload.get(field)
    if payload.get("contract") != EMS_CONTROLLER_CONTRACT:
        inc("protocol", "ems_status_contract_invalid")
    if payload.get("service") != EMS_CONTROLLER_SERVICE:
        inc("protocol", "ems_status_service_identity_invalid")
    if not _nonempty_text(payload.get("service_version")):
        inc("provenance", "ems_status_service_version_missing")
    generated_epoch = _parse_iso(payload.get("generated_at"))
    summary["generated_at"] = payload.get("generated_at")
    summary["generated_epoch"] = generated_epoch
    if generated_epoch is None:
        inc("missing_timestamps", "ems_status_generated_at_invalid")
    profile = payload.get("profile")
    device_id = (profile.get("device_id")
                 if isinstance(profile, Mapping) else None)
    if device_id != expected_device_id:
        inc("provenance", "ems_status_device_identity_mismatch")
    summary["device_id"] = device_id
    publication = payload.get("status_publication")
    if not isinstance(publication, Mapping):
        inc("ems_health", "ems_status_publication_missing")
    else:
        pub_errors: list[str] = []
        if publication.get("contract") != "ems_controller_status_publication_v1":
            pub_errors.append("contract")
        fresh = publication.get("fresh")
        if not isinstance(fresh, bool):
            pub_errors.append("fresh_invalid")
            fresh = False
        age_s = _numeric(publication.get("age_s"))
        max_age_s = _numeric(publication.get("max_age_s"))
        if fresh:
            if age_s is None or age_s < 0 or max_age_s is None or \
                    max_age_s <= 0 or age_s > max_age_s + 1e-9:
                pub_errors.append("fresh_age_invalid")
        elif publication.get("stale") is not True:
            pub_errors.append("stale_flag_invalid")
        if publication.get("execution_status_fresh") is not True:
            pub_errors.append("execution_status_not_fresh")
        if pub_errors:
            inc("ems_health", "ems_status_publication_invalid:" +
                ",".join(pub_errors))
        if fresh is not True or publication.get(
                "execution_status_fresh") is not True:
            inc("ems_health", "ems_status_publication_stale")
        summary["status_publication"] = {
            key: publication.get(key) for key in (
                "contract", "authoritative", "evaluated", "source",
                "sequence", "evaluated_at", "published_at", "age_s",
                "max_age_s", "fresh", "stale", "execution_status_fresh",
                "execution_status_stale", "execution_status_evaluated_at")
        }
    controller = payload.get("controller")
    if not isinstance(controller, Mapping):
        inc("ems_health", "ems_status_controller_missing")
    else:
        controller_errors: list[str] = []
        for flag in ("enabled", "restart_recovered"):
            if not isinstance(controller.get(flag), bool):
                controller_errors.append(f"{flag}_invalid")
        for field in ("restart_count", "poll_count", "successful_cycles",
                      "incomplete_cycles"):
            if not _nonnegative_int(controller.get(field)):
                controller_errors.append(f"{field}_invalid")
        if not _nonempty_text(controller.get("config_digest")):
            controller_errors.append("config_digest_missing")
        if controller_errors:
            inc("protocol", "ems_status_controller_invalid:" +
                ",".join(controller_errors))
        summary["controller"] = {
            key: controller.get(key) for key in (
                "enabled", "started_at", "restart_count",
                "restart_recovered", "poll_count", "successful_cycles",
                "incomplete_cycles", "last_cycle_at", "last_success_at",
                "poll_interval_s", "config_digest", "persistent_state_schema")
        }
    nested = _owner_ems_execution_summary(
        payload.get("execution"), expected_device_id)
    # Validate the nested execution publication independently and merge its
    # integrity counts/evidence into the status summary; a later coherent
    # /v1/execution publication may still differ because the two HTTP GETs are
    # not atomic.
    nested_violations = nested.get("violations")
    if isinstance(nested_violations, Mapping):
        for kind in _OWNER_VIOLATION_KEYS:
            count = int(nested_violations.get(kind) or 0)
            if count > 0:
                violations[kind] = violations.get(kind, 0) + count
    for item in nested.get("violation_details") or []:
        if isinstance(item, Mapping) and len(details) < 25:
            details.append({
                "kind": "status_nested_execution:" + str(item.get("kind")),
                "detail": item.get("detail"),
            })
    summary["execution"] = {
        "contract": nested.get("contract"),
        "state": nested.get("state"),
        "active_regulation": nested.get("active_regulation"),
        "regulation_confirmed": nested.get("regulation_confirmed"),
        "supervision": nested.get("supervision"),
        "optional_operation_readiness": nested.get(
            "optional_operation_readiness"),
        "authorization_valid": nested.get("authorization_valid"),
        "ownership": nested.get("ownership"),
        "restoration": nested.get("restoration"),
        "original_snapshot": nested.get("original_snapshot"),
        "recovery_required": nested.get("recovery_required"),
        "state_persistence_failed": nested.get("state_persistence_failed"),
        "execution_state_corrupt": nested.get("execution_state_corrupt"),
        "write_count_boot": nested.get("write_count_boot"),
        "restart_recovery_writes": nested.get("restart_recovery_writes"),
        "violations": dict(nested.get("violations") or {}),
        "violation_details": list(nested.get("violation_details") or []),
    }
    return summary


def _owner_watch_paths(target: OwnerObservationTarget,
                       fallback_parent: Path | None) -> list[Path]:
    result: list[Path] = []
    for path in target.watch_paths:
        if path not in result:
            result.append(path)
    for database in target.databases:
        if database.parent not in result:
            result.append(database.parent)
    if target.checkpoint_path is not None and             target.checkpoint_path.parent not in result:
        result.append(target.checkpoint_path.parent)
    if target.pid_file is not None and target.pid_file.parent not in result:
        result.append(target.pid_file.parent)
    if not result and fallback_parent is not None:
        result.append(fallback_parent)
    return result


def _owner_target_document(target: OwnerObservationTarget,
                           run_dir_parent: Path) -> dict[str, Any]:
    return {
        "device_id": target.device_id,
        "base_url": target.base_url,
        "host_label": target.host_label,
        "token_file": str(target.token_file) if target.token_file else None,
        "pid": target.pid,
        "pid_file": str(target.pid_file) if target.pid_file else None,
        "databases": [str(path) for path in target.databases],
        "watch_paths": [
            str(path) for path in _owner_watch_paths(target, run_dir_parent)],
        "checkpoint_path": (
            str(target.checkpoint_path) if target.checkpoint_path else None),
        "ems_url": target.ems_url,
        "ems_token_file": (
            str(target.ems_token_file) if target.ems_token_file else None),
    }


def _viewer_document(options: "ObservationOptions") -> dict[str, Any] | None:
    if not getattr(options, "viewer_url", None):
        return None
    url = str(options.viewer_url).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AcceptanceError("Viewer url must be an http(s) URL")
    token_file = (Path(options.viewer_token_file).expanduser()
                  if options.viewer_token_file is not None else None)
    if token_file is not None:
        token_file = _path_private_file(token_file)
    return {
        "url": url,
        "token_file": str(token_file) if token_file else None,
    }


def _event_query_path(cursor: Any, *, limit: int = 1000) -> str:
    if cursor is None:
        return f"/v1/events?limit={int(limit)}"
    return (f"/v1/events?after_sequence={int(cursor)}"
            f"&limit={int(limit)}")


def _collect_owner_http(
        options: "ObservationOptions",
        targets: Sequence[OwnerObservationTarget],
        tokens: Mapping[str, str | None],
        *,
        cursors: Mapping[str, Any] | None = None,
        ems_tokens: Mapping[str, str | None] | None = None
        ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    requests: dict[str, Any] = {}
    payloads: dict[str, dict[str, Any]] = {
        target.device_id: {} for target in targets
    }
    cursors = cursors or {}
    ems_tokens = ems_tokens or {}
    for target in targets:
        for path in ("/v1/health", "/v1/snapshot", "/v1/status"):
            response = _http_get_json(
                target.base_url + path, timeout_s=options.timeout_seconds,
                token=tokens.get(target.device_id), auth_scheme="bearer")
            payload = response.pop("payload", None)
            if path == "/v1/health":
                response["data"] = _owner_health_summary(payload)
            else:
                response["data"] = None
            key = f"{target.device_id}:{path}"
            requests[key] = response
            payloads[target.device_id][path] = {
                "response": response, "payload": payload,
            }
        event_cursor = cursors.get(f"owner_events:{target.device_id}")
        event_path = _event_query_path(event_cursor)
        response = _http_get_json(
            target.base_url + event_path,
            timeout_s=options.timeout_seconds,
            token=tokens.get(target.device_id), auth_scheme="bearer")
        payload = response.pop("payload", None)
        response["data"] = None
        key = f"{target.device_id}:/v1/events"
        requests[key] = response
        payloads[target.device_id]["/v1/events"] = {
            "response": response, "payload": payload,
        }
        if target.ems_url:
            for path in ("/v1/status", "/v1/execution"):
                response = _http_get_json(
                    target.ems_url + path,
                    timeout_s=options.timeout_seconds,
                    token=ems_tokens.get(target.device_id),
                    auth_scheme="bearer")
                payload = response.pop("payload", None)
                response["data"] = None
                key = f"{target.device_id}:ems:{path}"
                requests[key] = response
                payloads[target.device_id][f"ems:{path}"] = {
                    "response": response, "payload": payload,
                }
            ems_cursor = cursors.get(f"ems_events:{target.device_id}")
            ems_event_path = _event_query_path(ems_cursor)
            response = _http_get_json(
                target.ems_url + ems_event_path,
                timeout_s=options.timeout_seconds,
                token=ems_tokens.get(target.device_id),
                auth_scheme="bearer")
            payload = response.pop("payload", None)
            response["data"] = None
            key = f"{target.device_id}:ems:/v1/events"
            requests[key] = response
            payloads[target.device_id]["ems:/v1/events"] = {
                "response": response, "payload": payload,
            }
    total = len(requests)
    errors = sum(1 for item in requests.values() if not item["ok"])
    server_errors = sum(
        1 for item in requests.values()
        if isinstance(item.get("status"), int) and item["status"] >= 500)
    return {
        "requests": requests,
        "total_requests": total,
        "errors": errors,
        "server_errors": server_errors,
        "write_requests": 0,
        "methods": sorted({item["method"] for item in requests.values()}),
    }, payloads


def _collect_optional_viewer(options: "ObservationOptions", *,
                             token: str | None) -> dict[str, Any] | None:
    if not getattr(options, "viewer_url", None):
        return None
    url = str(options.viewer_url).strip().rstrip("/") + "/api/v1/version"
    response = _http_get_json(
        url, timeout_s=options.timeout_seconds, token=token,
        auth_scheme="basic")
    payload = response.pop("payload", None)
    version = payload.get("version") if isinstance(payload, Mapping) else None
    return {
        "configured": True,
        "available": bool(response.get("ok")),
        "method": response.get("method"),
        "status": response.get("status"),
        "error": response.get("error"),
        "latency_ms": response.get("latency_ms"),
        "version": version if isinstance(version, str) else None,
        "write_request": False,
    }


def _resolve_owner_pid(target: OwnerObservationTarget) -> int | None:
    if target.pid_file is not None:
        try:
            text = target.pid_file.read_text(encoding="utf-8").strip()
            pid = int(text)
        except (OSError, TypeError, ValueError):
            return None
        return pid if pid > 0 else None
    return target.pid


def _collect_owner_resources(
        options: "ObservationOptions",
        targets: Sequence[OwnerObservationTarget]) -> dict[str, Any]:
    fallback_parent = Path(options.run_dir).expanduser().parent
    owners_resources: dict[str, Any] = {}
    for target in targets:
        filesystems = []
        for path in _owner_watch_paths(target, fallback_parent):
            metrics = _filesystem_metrics(path)
            if metrics is not None:
                filesystems.append(metrics)
        resolved_pid = _resolve_owner_pid(target)
        owners_resources[target.device_id] = {
            "host_label": target.host_label,
            "process": (_read_process_metrics(resolved_pid)
                        if resolved_pid is not None else None),
            "filesystems": filesystems,
            "databases": [
                _database_file_sizes(path) for path in target.databases],
            "retention": _read_retention_state(options.retention_state),
        }
    return {
        "process": None,
        "filesystems": [],
        "databases": [],
        "retention": _read_retention_state(options.retention_state),
        "owners": owners_resources,
    }


@dataclass
class ObservationOptions:
    base_url: str
    run_dir: Path
    duration_seconds: float
    interval_seconds: float = 10.0
    profile: str = "custom"
    endpoints: tuple[str, ...] = DEFAULT_ENDPOINTS
    include_device_latest: bool = True
    databases: tuple[Path, ...] = ()
    watch_paths: tuple[Path, ...] = ()
    pid: int | None = None
    token_file: Path | None = None
    timeout_seconds: float = 3.0
    thresholds: Mapping[str, Any] | None = None
    annotations: Sequence[Mapping[str, Any]] = ()
    backup_manifest: Path | None = None
    recovery_profile: str | None = None
    required_roles: tuple[str, ...] = ()
    validate_recovery: bool = True
    full_recovery_check: bool = False
    host_label: str | None = None
    retention_state: Path | None = None
    resume: bool = False
    architecture: str | None = None
    owners: tuple[OwnerObservationTarget | Mapping[str, Any], ...] = ()
    viewer_url: str | None = None
    viewer_token_file: Path | None = None


def _resolved_owner_targets(
        options: ObservationOptions) -> tuple[OwnerObservationTarget, ...]:
    targets = tuple(
        _normalize_owner_target(target)
        for target in options.owners)
    ids = [target.device_id for target in targets]
    if len(ids) != len(set(ids)):
        raise AcceptanceError("Owner configuration contains duplicate device_id")
    return targets


def _resolved_architecture(options: ObservationOptions,
                           owners: Sequence[OwnerObservationTarget] = ()
                           ) -> str:
    owner_targets = owners or _resolved_owner_targets(options)
    architecture = options.architecture
    if architecture is None:
        architecture = (ARCHITECTURE_OWNER_SNAPSHOTS
                        if owner_targets else ARCHITECTURE_VIEWER_SQLITE)
    if architecture not in (ARCHITECTURE_VIEWER_SQLITE,
                            ARCHITECTURE_OWNER_SNAPSHOTS):
        raise AcceptanceError(
            f"Unsupported observation architecture {architecture!r}")
    if architecture == ARCHITECTURE_OWNER_SNAPSHOTS:
        if not owner_targets:
            raise AcceptanceError(
                "owner_snapshots architecture requires owner configuration")
        if options.base_url:
            parsed = urllib.parse.urlsplit(options.base_url.rstrip("/"))
            # base_url is ignored for owner_snapshots; do not reject the CLI
            # default URL, but pre-register None so no hidden Viewer dependency
            # is implied.
            _ = parsed
    else:
        if owner_targets:
            raise AcceptanceError(
                "viewer_sqlite architecture does not accept owner targets")
    return architecture


def _resolved_db_paths(options: ObservationOptions) -> list[Path]:
    return [_path_private_file(path) for path in options.databases]


def _architecture_db_paths(options: ObservationOptions,
                           owners: Sequence[OwnerObservationTarget] = ()
                           ) -> list[Path]:
    owner_targets = owners or _resolved_owner_targets(options)
    architecture = _resolved_architecture(options, owner_targets)
    if architecture == ARCHITECTURE_OWNER_SNAPSHOTS:
        result: list[Path] = []
        for target in owner_targets:
            for path in target.databases:
                resolved = _path_private_file(path)
                if resolved not in result:
                    result.append(resolved)
        return result
    return _resolved_db_paths(options)


def _resolved_watch_paths(options: ObservationOptions) -> list[Path]:
    result: list[Path] = []
    for path in options.watch_paths:
        resolved = _path_private_file(path)
        if resolved not in result:
            result.append(resolved)
    for db in _resolved_db_paths(options):
        parent = db.parent
        if parent not in result:
            result.append(parent)
    if not result:
        result.append(_path_private_file(options.run_dir).parent)
    return result


def _architecture_watch_paths(
        options: ObservationOptions,
        owners: Sequence[OwnerObservationTarget] = ()) -> list[Path]:
    owner_targets = owners or _resolved_owner_targets(options)
    architecture = _resolved_architecture(options, owner_targets)
    if architecture != ARCHITECTURE_OWNER_SNAPSHOTS:
        return _resolved_watch_paths(options)
    fallback_parent = Path(options.run_dir).expanduser().parent
    result: list[Path] = []
    for target in owner_targets:
        for path in _owner_watch_paths(target, fallback_parent):
            if path not in result:
                result.append(path)
    return result


def _recovery_checkpoints(options: ObservationOptions,
                          owners: Sequence[OwnerObservationTarget] = ()
                          ) -> list[dict[str, str]]:
    owner_targets = owners or _resolved_owner_targets(options)
    architecture = _resolved_architecture(options, owner_targets)
    if architecture != ARCHITECTURE_OWNER_SNAPSHOTS:
        return []
    return [
        {"device_id": target.device_id,
         "path": str(target.checkpoint_path)}
        for target in owner_targets
        if target.checkpoint_path is not None
    ]


def _token_value(token_file: Path | None) -> str | None:
    if token_file is None:
        return None
    from .gateway.security import load_owner_only_token
    try:
        return load_owner_only_token(token_file)
    except Exception as exc:  # noqa: BLE001
        raise AcceptanceError(
            f"Cannot load owner-only API token {token_file}: {exc}") from exc


def _collect_http(options: ObservationOptions, *,
                  token: str | None) -> tuple[dict[str, Any], list[str]]:
    base = options.base_url.rstrip("/")
    requests: dict[str, Any] = {}
    device_ids: list[str] = []
    endpoints = list(options.endpoints)
    if options.include_device_latest:
        endpoints.append("__devices__")
    for path in endpoints:
        if path == "__devices__":
            for device_id in device_ids:
                quoted = urllib.parse.quote(str(device_id), safe="")
                latest_path = f"/api/v1/devices/{quoted}/latest"
                response = _http_get_json(
                    base + latest_path, timeout_s=options.timeout_seconds,
                    token=token)
                payload = response.pop("payload", None)
                summary = (
                    _summarize_payload(latest_path, payload)
                    if response["ok"] is not None and payload is not None
                    else None)
                response["data"] = summary
                requests[latest_path] = response
            continue
        if not path.startswith("/api/v1/") or ".." in path or \
                any(ch not in "/abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in path):
            raise AcceptanceError(f"Unsupported observation endpoint {path!r}")
        response = _http_get_json(
            base + path, timeout_s=options.timeout_seconds, token=token)
        payload = response.pop("payload", None)
        summary = (
            _summarize_payload(path, payload)
            if response["ok"] and payload is not None else None)
        response["data"] = summary
        requests[path] = response
        if path == "/api/v1/devices" and response["ok"] and \
                isinstance(summary, Mapping):
            for item in summary.get("devices") or ():
                if isinstance(item, Mapping) and item.get("id"):
                    device_ids.append(str(item["id"]))
    total = len(requests)
    errors = sum(1 for item in requests.values() if not item["ok"])
    server_errors = sum(
        1 for item in requests.values()
        if isinstance(item.get("status"), int) and item["status"] >= 500)
    return {
        "requests": requests,
        "total_requests": total,
        "errors": errors,
        "server_errors": server_errors,
        "write_requests": 0,
        "methods": sorted({item["method"] for item in requests.values()}),
    }, device_ids


def _collect_resources(options: ObservationOptions, *,
                       pid: int) -> dict[str, Any]:
    databases = _resolved_db_paths(options)
    filesystems = []
    for path in _resolved_watch_paths(options):
        metrics = _filesystem_metrics(path)
        if metrics is not None:
            filesystems.append(metrics)
    return {
        "process": _read_process_metrics(pid),
        "filesystems": filesystems,
        "databases": [_database_file_sizes(path) for path in databases],
        "retention": _read_retention_state(options.retention_state),
    }


def _collect_measurement(options: ObservationOptions, *,
                         cursors: Mapping[str, Any]) -> dict[str, Any]:
    databases = _resolved_db_paths(options)
    if not databases:
        return {"configured": False, "databases": {},
                "new_cycles": 0, "new_blocks": 0, "new_measurements": 0,
                "violations": {}, "decode_errors": 0, "storage_errors": 0,
                "overruns": 0, "gaps": [], "db_errors": []}
    status = _empty_measurement_status()
    max_gap_s = float((options.thresholds or {}).get(
        "max_cycle_gap_s", DEFAULT_THRESHOLDS["max_cycle_gap_s"]))
    for path in databases:
        key = str(path)
        report = analyze_measurement_database(
            path, cursor=cursors.get(key), max_gap_s=max_gap_s)
        status["databases"][key] = report
        if not report.get("ok"):
            status["db_errors"].append({
                "path": key, "error": report.get("error"),
            })
            continue
        for field in (
                "new_cycles", "new_blocks", "new_measurements",
                "decode_errors", "storage_errors", "overruns"):
            status[field] += int(report.get(field) or 0)
        for name, value in (report.get("violations") or {}).items():
            status["violations"][name] = (
                status["violations"].get(name, 0) + int(value or 0))
        status["gaps"].extend(report.get("gaps") or [])
    return status


def _collect_sample(options: ObservationOptions, *, index: int,
                    pid: int, token: str | None,
                    cursors: Mapping[str, Any],
                    owners: Sequence[OwnerObservationTarget] = (),
                    owner_tokens: Mapping[str, str | None] | None = None,
                    owner_ems_tokens: Mapping[str, str | None] | None = None,
                    viewer_token: str | None = None) -> dict[str, Any]:
    epoch = time.time()
    sample: dict[str, Any] = {
        "sample": index,
        "timestamp": _utc_iso(epoch),
        "epoch": epoch,
        "errors": [],
    }
    architecture = _resolved_architecture(options, owners)
    if architecture == ARCHITECTURE_OWNER_SNAPSHOTS:
        try:
            http, payloads = _collect_owner_http(
                options, owners, owner_tokens or {}, cursors=cursors,
                ems_tokens=owner_ems_tokens or {})
        except AcceptanceError:
            raise
        except Exception as exc:  # noqa: BLE001
            http = {
                "requests": {}, "total_requests": 0, "errors": 1,
                "server_errors": 0, "write_requests": 0, "methods": [],
            }
            payloads = {
                target.device_id: {} for target in owners
            }
            sample["errors"].append(
                f"owner_http_collector_error:{type(exc).__name__}")
        sample["http"] = http
        owner_samples: dict[str, Any] = {}
        owner_devices: list[dict[str, Any]] = []
        for target in owners:
            entry: dict[str, Any] = {
                "device_id": target.device_id,
                "host_label": target.host_label,
                "health": {"ok": False, "error": "request_missing"},
                "snapshot": {"ok": False, "error": "request_missing"},
                "status": {"ok": False, "error": "request_missing"},
            }
            for path, field in (("/v1/health", "health"),
                                ("/v1/snapshot", "snapshot"),
                                ("/v1/status", "status")):
                info = payloads.get(target.device_id, {}).get(path)
                response = (info.get("response")
                            if isinstance(info, Mapping) else None)
                payload = info.get("payload") if isinstance(info, Mapping) else None
                if not isinstance(response, Mapping) or not response.get("ok") \
                        or payload is None:
                    entry[field] = {
                        "ok": False,
                        "error": (
                            response.get("error")
                            if isinstance(response, Mapping) else "request_missing"),
                    }
                    continue
                try:
                    if field == "health":
                        built = response.get("data")
                        entry[field] = (
                            built if isinstance(built, Mapping)
                            else _owner_health_summary(payload))
                    elif field == "snapshot":
                        entry[field] = _owner_snapshot_summary(
                            payload, target.device_id)
                    else:
                        entry[field] = _owner_status_summary(
                            payload, target.device_id)
                except Exception as exc:  # noqa: BLE001
                    entry[field] = {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                    sample["errors"].append(
                        f"owner_{field}_summary_error:{target.device_id}:"
                        f"{type(exc).__name__}")
            # Retained local event delta (incremental cursor) for failed-cycle
            # correlation and hash-chain validation.
            local_events_cursor = cursors.get(
                f"owner_events:{target.device_id}")
            events_info = payloads.get(target.device_id, {}).get("/v1/events")
            event_response = (
                events_info.get("response")
                if isinstance(events_info, Mapping) else None)
            event_payload = (
                events_info.get("payload")
                if isinstance(events_info, Mapping) else None)
            if isinstance(event_response, Mapping) and event_response.get("ok") \
                    and event_payload is not None:
                try:
                    event_summary = _owner_events_summary(event_payload)
                    event_summary["baseline"] = local_events_cursor is None
                    event_summary["requested_after"] = local_events_cursor
                    if not _nonnegative_int(event_summary.get("next_after")):
                        event_summary["next_after"] = (
                            0 if local_events_cursor is None
                            else int(local_events_cursor))
                    if local_events_cursor is not None and len(
                            event_summary.get("events") or []) >= 1000:
                        event_summary["truncated"] = True
                    entry["events"] = event_summary
                except Exception as exc:  # noqa: BLE001
                    entry["events"] = {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
            else:
                entry["events"] = {
                    "ok": False,
                    "error": (
                        event_response.get("error")
                        if isinstance(event_response, Mapping)
                        else "request_missing"),
                }
            if target.ems_url:
                ems_entry: dict[str, Any] = {"configured": True}
                for key, field, builder in (
                        ("ems:/v1/status", "status",
                         _owner_ems_status_summary),
                        ("ems:/v1/execution", "execution",
                         _owner_ems_execution_summary)):
                    info = payloads.get(target.device_id, {}).get(key)
                    ems_response = (
                        info.get("response") if isinstance(info, Mapping)
                        else None)
                    ems_payload = (
                        info.get("payload") if isinstance(info, Mapping)
                        else None)
                    if not isinstance(ems_response, Mapping) or not \
                            ems_response.get("ok") or ems_payload is None:
                        ems_entry[field] = {
                            "ok": False,
                            "error": (
                                ems_response.get("error")
                                if isinstance(ems_response, Mapping)
                                else "request_missing"),
                        }
                        continue
                    try:
                        ems_entry[field] = builder(
                            ems_payload, target.device_id)
                    except Exception as exc:  # noqa: BLE001
                        ems_entry[field] = {
                            "ok": False,
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                        sample["errors"].append(
                            f"owner_ems_{field}_summary_error:"
                            f"{target.device_id}:{type(exc).__name__}")
                ems_events_cursor = cursors.get(
                    f"ems_events:{target.device_id}")
                ems_info = payloads.get(target.device_id, {}).get(
                    "ems:/v1/events")
                ems_event_response = (
                    ems_info.get("response")
                    if isinstance(ems_info, Mapping) else None)
                ems_event_payload = (
                    ems_info.get("payload")
                    if isinstance(ems_info, Mapping) else None)
                if isinstance(ems_event_response, Mapping) and \
                        ems_event_response.get("ok") and \
                        ems_event_payload is not None:
                    try:
                        ems_event_summary = _ems_events_summary(
                            ems_event_payload, target.device_id)
                        ems_event_summary["baseline"] = (
                            ems_events_cursor is None)
                        ems_event_summary["requested_after"] = (
                            ems_events_cursor)
                        if not _nonnegative_int(
                                ems_event_summary.get("next_after")):
                            ems_event_summary["next_after"] = (
                                0 if ems_events_cursor is None
                                else int(ems_events_cursor))
                        if ems_events_cursor is not None and len(
                                ems_event_summary.get("events") or []) >= 1000:
                            ems_event_summary["truncated"] = True
                        ems_entry["events"] = ems_event_summary
                    except Exception as exc:  # noqa: BLE001
                        ems_entry["events"] = {
                            "ok": False,
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                else:
                    ems_entry["events"] = {
                        "ok": False,
                        "error": (
                            ems_event_response.get("error")
                            if isinstance(ems_event_response, Mapping)
                            else "request_missing"),
                    }
                entry["ems"] = ems_entry
            else:
                entry["ems"] = {
                    "configured": False, "applicable": False,
                    "reason": "no_ems_controller_configured",
                }
            owner_samples[target.device_id] = entry
            snapshot = entry.get("snapshot")
            communication_state = "unknown"
            if isinstance(snapshot, Mapping) and snapshot.get("ok"):
                communication_state = (
                    "successful_acquisition"
                    if snapshot.get("communication_outcome") == "success"
                    else "communication_failure")
            owner_devices.append({
                "id": target.device_id,
                "enabled": True,
                "host_label": target.host_label,
                "transport": "local_acquisition_snapshot",
                "acquisition_state": (
                    "online" if communication_state ==
                    "successful_acquisition" else "degraded"),
                "communication_state": communication_state,
            })
        sample["owners"] = owner_samples
        sample["devices"] = owner_devices
        try:
            sample["viewer"] = _collect_optional_viewer(
                options, token=viewer_token)
        except Exception as exc:  # noqa: BLE001
            sample["viewer"] = {
                "configured": True, "available": False,
                "method": "GET", "status": None,
                "error": f"{type(exc).__name__}: {exc}",
                "latency_ms": None, "version": None,
                "write_request": False,
            }
        sample["resources"] = _collect_owner_resources(options, owners)
        measurement = _empty_measurement_status()
        measurement["owner_snapshots"] = True
        sample["measurement"] = measurement
        return sample
    try:
        http, device_ids = _collect_http(options, token=token)
    except AcceptanceError:
        raise
    except Exception as exc:  # noqa: BLE001
        http = {
            "requests": {}, "total_requests": 0, "errors": 1,
            "server_errors": 0, "write_requests": 0, "methods": [],
        }
        device_ids = []
        sample["errors"].append(f"http_collector_error:{type(exc).__name__}")
    sample["http"] = http
    # Device status summary is already captured in the /devices request.
    devices_request = http["requests"].get("/api/v1/devices") or {}
    sample["devices"] = (
        (devices_request.get("data") or {}).get("devices", [])
        if isinstance(devices_request.get("data"), Mapping) else [])
    sample["resources"] = _collect_resources(options, pid=pid)
    sample["measurement"] = _collect_measurement(options, cursors=cursors)
    return sample


def _sample_lines(path: Path) -> tuple[list[dict[str, Any]], int]:
    samples: list[dict[str, Any]] = []
    malformed = 0
    if not path.is_file():
        return samples, malformed
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if isinstance(value, dict):
                samples.append(value)
            else:
                malformed += 1
    return samples, malformed


def _sample_cursors(samples: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    cursors: dict[str, Any] = {}
    for sample in samples:
        measurement = sample.get("measurement")
        if isinstance(measurement, Mapping):
            databases = measurement.get("databases")
            if isinstance(databases, Mapping):
                for key, report in databases.items():
                    if isinstance(report, Mapping) and isinstance(
                            report.get("cursor"), Mapping):
                        cursors[str(key)] = dict(report["cursor"])
        owners = sample.get("owners")
        if isinstance(owners, Mapping):
            for device_id, entry in owners.items():
                if not isinstance(entry, Mapping):
                    continue
                events = entry.get("events")
                if isinstance(events, Mapping) and _nonnegative_int(
                        events.get("next_after")):
                    cursors[f"owner_events:{device_id}"] = int(
                        events["next_after"])
                ems = entry.get("ems")
                if isinstance(ems, Mapping) and ems.get("configured") is True:
                    ems_events = ems.get("events")
                    if isinstance(ems_events, Mapping) and _nonnegative_int(
                            ems_events.get("next_after")):
                        cursors[f"ems_events:{device_id}"] = int(
                            ems_events["next_after"])
    return cursors


def _pre_registration(options: ObservationOptions, *,
                      thresholds: Mapping[str, Any],
                      annotations: Sequence[Mapping[str, Any]],
                      databases: Sequence[Path],
                      start_epoch: float | None = None) -> dict[str, Any]:
    started = float(start_epoch) if start_epoch is not None else time.time()
    backup_manifest = (
        str(_path_private_file(options.backup_manifest))
        if options.backup_manifest else None)
    retention_state = (
        str(_path_private_file(options.retention_state))
        if options.retention_state else None)
    owners = _resolved_owner_targets(options)
    architecture = _resolved_architecture(options, owners)
    run_dir_parent = Path(options.run_dir).expanduser().parent
    return {
        "contract": OBSERVATION_CONTRACT,
        "architecture": architecture,
        "run_id": uuid.uuid4().hex,
        "profile": options.profile,
        "started_at": _utc_iso(started),
        "start_epoch": started,
        "planned_end_at": _utc_iso(started + options.duration_seconds),
        "planned_end_epoch": started + options.duration_seconds,
        "duration_seconds": options.duration_seconds,
        "interval_seconds": options.interval_seconds,
        "base_url": (options.base_url.rstrip("/")
                     if architecture == ARCHITECTURE_VIEWER_SQLITE else None),
        "endpoints": (list(options.endpoints)
                      if architecture == ARCHITECTURE_VIEWER_SQLITE
                      else list(LOCAL_OWNER_ENDPOINTS)),
        "include_device_latest": options.include_device_latest,
        "databases": [str(path) for path in databases],
        "watch_paths": [
            str(path) for path in _architecture_watch_paths(options, owners)],
        "owners": [
            _owner_target_document(target, run_dir_parent)
            for target in owners
        ] if architecture == ARCHITECTURE_OWNER_SNAPSHOTS else [],
        "viewer": (_viewer_document(options)
                   if architecture == ARCHITECTURE_OWNER_SNAPSHOTS else None),
        "pid": options.pid,
        "pid_sources": {
            target.device_id: (
                "pid_file" if target.pid_file is not None else
                "explicit" if target.pid is not None else None)
            for target in owners
        } if architecture == ARCHITECTURE_OWNER_SNAPSHOTS else None,
        "thresholds": dict(thresholds),
        "thresholds_sha256": _canonical_sha256(thresholds),
        "annotations": [dict(item) for item in annotations],
        "backup_manifest": backup_manifest,
        "recovery_profile": options.recovery_profile,
        "required_roles": list(options.required_roles),
        "validate_recovery": bool(options.validate_recovery),
        "full_recovery_check": bool(options.full_recovery_check),
        "host_label": options.host_label,
        "retention_state": retention_state,
        "pid_source": ("explicit" if options.pid is not None
                       else "observer_self"),
        "observer_version": __version__,
        "platform": platform.platform(),
        "read_only_contract": (
            "GET_only_owner_snapshots_no_device_or_service_mutation"
            if architecture == ARCHITECTURE_OWNER_SNAPSHOTS else
            "GET_only_no_device_or_service_mutation"),
    }


def _recovery_validation(options: ObservationOptions) -> dict[str, Any] | None:
    if not options.validate_recovery:
        return None
    owners = _resolved_owner_targets(options)
    architecture = _resolved_architecture(options, owners)
    databases = _architecture_db_paths(options, owners)
    checkpoints = _recovery_checkpoints(options, owners)
    manifest = (
        _path_private_file(options.backup_manifest)
        if options.backup_manifest else None)
    if not databases and manifest is None and not checkpoints:
        return None
    return validate_recovery_state(
        databases, backup_manifest=manifest,
        profile=options.recovery_profile,
        required_roles=options.required_roles,
        full_check=options.full_recovery_check,
        checkpoints=checkpoints)


def run_observation(
        options: ObservationOptions, *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        http_getter: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run a bounded read-only observation and return its pass/fail summary."""
    if options.duration_seconds <= 0:
        raise AcceptanceError("duration_seconds must be positive")
    if options.interval_seconds <= 0:
        raise AcceptanceError("interval_seconds must be positive")
    if options.profile not in ("72h", "7d", "custom"):
        raise AcceptanceError(f"Unsupported observation profile {options.profile!r}")
    profile_seconds = {"72h": 72.0 * 3600.0, "7d": 7.0 * 24.0 * 3600.0}
    if options.profile in profile_seconds and abs(
            float(options.duration_seconds) - profile_seconds[options.profile]
    ) > 1.0:
        raise AcceptanceError(
            f"Profile {options.profile} requires duration "
            f"{profile_seconds[options.profile]:.0f} seconds; use --profile "
            "custom for synthetic/smoke durations")
    owners = _resolved_owner_targets(options)
    options.owners = owners
    architecture = _resolved_architecture(options, owners)
    owner_mode = architecture == ARCHITECTURE_OWNER_SNAPSHOTS
    viewer_doc = _viewer_document(options) if owner_mode else None
    if not owner_mode and (options.viewer_url or options.viewer_token_file):
        raise AcceptanceError(
            "Optional Viewer probe requires owner_snapshots architecture")
    if owner_mode:
        if options.databases or options.watch_paths or \
                options.pid is not None or options.token_file is not None:
            raise AcceptanceError(
                "owner_snapshots uses per-owner databases/watch_paths/pid/"
                "token_file configuration; legacy --database/--watch-path/"
                "--pid/--token-file options are not accepted")
        base_url = None
    else:
        base_url = options.base_url.rstrip("/")
        parsed_url = urllib.parse.urlsplit(base_url)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            raise AcceptanceError("base_url must be an http(s) URL")
        options.base_url = base_url
    supplied_thresholds = dict(options.thresholds or {})
    supplied_thresholds.setdefault("interval_s", options.interval_seconds)
    supplied_thresholds.setdefault("http_timeout_s", options.timeout_seconds)
    thresholds = load_thresholds(overrides=supplied_thresholds)
    options.thresholds = thresholds
    databases = _architecture_db_paths(options, owners)
    annotations = list(options.annotations)
    if owner_mode:
        token = None
        owner_tokens = {
            target.device_id: _token_value(target.token_file)
            for target in owners
        }
        owner_ems_tokens = {
            target.device_id: (
                _token_value(target.ems_token_file)
                if target.ems_token_file is not None else None)
            for target in owners if target.ems_url
        }
        viewer_token = (
            _token_value(Path(options.viewer_token_file).expanduser())
            if viewer_doc and viewer_doc.get("token_file") else None)
    else:
        token = _token_value(options.token_file)
        owner_tokens = {}
        owner_ems_tokens = {}
        viewer_token = None
    pid = int(options.pid) if options.pid is not None else os.getpid()
    run_dir = Path(options.run_dir).expanduser()
    if run_dir.is_symlink():
        raise AcceptanceError(f"Refusing symlink run directory: {run_dir}")
    if run_dir.exists():
        info = run_dir.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise AcceptanceError(f"Run path is not a directory: {run_dir}")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise AcceptanceError(
                f"Run directory must be owner-only (0700): {run_dir} has "
                f"mode {stat.S_IMODE(info.st_mode):04o}; refusing to store "
                "private acceptance evidence in a shared directory")
    else:
        ensure_private_dir(run_dir)
        if run_dir.is_symlink() or not run_dir.is_dir():
            raise AcceptanceError(f"Cannot create private run directory: {run_dir}")
        if stat.S_IMODE(run_dir.stat().st_mode) & 0o077:
            raise AcceptanceError(
                f"Created run directory is not owner-only: {run_dir}")
    options.run_dir = run_dir
    pre_path = run_dir / "pre-registration.json"
    samples_path = run_dir / "samples.jsonl"
    summary_path = run_dir / "summary.json"
    if pre_path.exists():
        if not options.resume:
            raise AcceptanceError(
                f"Run directory already contains evidence: {run_dir} "
                "(use --resume to continue the same run)")
        try:
            pre = json.loads(pre_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AcceptanceError(
                f"Cannot resume unreadable pre-registration: {exc}") from exc
        if not isinstance(pre, dict) or pre.get("contract") != OBSERVATION_CONTRACT:
            raise AcceptanceError("Existing pre-registration contract is invalid")
        stored_thresholds = pre.get("thresholds")
        if not isinstance(stored_thresholds, Mapping):
            raise AcceptanceError(
                "Refusing to resume: pre-registered thresholds are invalid")
        try:
            stored_thresholds = load_thresholds(
                overrides={**DEFAULT_THRESHOLDS, **dict(stored_thresholds)})
        except AcceptanceError as exc:
            raise AcceptanceError(
                f"Refusing to resume: pre-registered thresholds invalid: {exc}"
            ) from exc
        if pre.get("thresholds_sha256") != _canonical_sha256(thresholds) or \
                pre.get("thresholds_sha256") != _canonical_sha256(
                    stored_thresholds):
            raise AcceptanceError(
                "Refusing to resume: thresholds differ from the immutable "
                "pre-registration (never relax/change thresholds after start)")
        stored_backup = pre.get("backup_manifest")
        current_backup = (
            str(_path_private_file(options.backup_manifest))
            if options.backup_manifest else None)
        stored_retention = pre.get("retention_state")
        current_retention = (
            str(_path_private_file(options.retention_state))
            if options.retention_state else None)
        current_owners = (
            [_owner_target_document(target, run_dir.parent)
             for target in owners]
            if owner_mode else [])
        current_viewer = viewer_doc if owner_mode else None
        current_endpoints = (
            list(LOCAL_OWNER_ENDPOINTS) if owner_mode
            else list(options.endpoints))
        stored_endpoints = list(pre.get("endpoints") or [])
        if owner_mode and stored_endpoints == [
                "/v1/health", "/v1/snapshot", "/v1/status"]:
            # Backward-compatible resume of pre-8.7C owner pre-registrations
            # that did not yet read retained /v1/events.
            stored_endpoints = list(LOCAL_OWNER_ENDPOINTS)
        stored_owners = []
        for item in pre.get("owners") or []:
            if isinstance(item, Mapping):
                normalized_owner = dict(item)
                normalized_owner.setdefault("ems_url", None)
                normalized_owner.setdefault("ems_token_file", None)
                stored_owners.append(normalized_owner)
            else:
                stored_owners.append(item)
        comparisons = (
            ("architecture", pre.get("architecture",
                                     ARCHITECTURE_VIEWER_SQLITE),
             architecture),
            ("base_url", pre.get("base_url"), base_url),
            ("profile", pre.get("profile"), options.profile),
            ("duration", float(pre.get("duration_seconds") or 0),
             float(options.duration_seconds)),
            ("interval", float(pre.get("interval_seconds") or 0),
             float(options.interval_seconds)),
            ("databases", list(pre.get("databases") or []),
             [str(path) for path in databases]),
            ("watch_paths", list(pre.get("watch_paths") or []),
             [str(path) for path in _architecture_watch_paths(
                 options, owners)]),
            ("endpoints", stored_endpoints, current_endpoints),
            ("owners", stored_owners, current_owners),
            ("viewer", pre.get("viewer"), current_viewer),
            ("include_device_latest", bool(pre.get("include_device_latest")),
             bool(options.include_device_latest)),
            ("pid", pre.get("pid"), options.pid),
            ("backup_manifest", stored_backup, current_backup),
            ("retention_state", stored_retention, current_retention),
            ("recovery_profile", pre.get("recovery_profile"),
             options.recovery_profile),
            ("required_roles", list(pre.get("required_roles") or []),
             list(options.required_roles)),
            ("validate_recovery", bool(pre.get("validate_recovery")),
             bool(options.validate_recovery)),
            ("full_recovery_check", bool(pre.get("full_recovery_check")),
             bool(options.full_recovery_check)),
            ("host_label", pre.get("host_label"), options.host_label),
        )
        for name, stored, current in comparisons:
            if stored != current:
                raise AcceptanceError(
                    f"Refusing to resume with changed {name} configuration")
        if options.annotations:
            def _annotation_keys(items):
                result = []
                for item in items:
                    if not isinstance(item, Mapping):
                        return None
                    start = item.get("start_epoch")
                    end = item.get("end_epoch")
                    if not isinstance(start, (int, float)):
                        start = _parse_iso(item.get("start"))
                    if not isinstance(end, (int, float)):
                        end = _parse_iso(item.get("end"))
                    cause = item.get("cause")
                    if start is None or end is None or not isinstance(cause, str):
                        return None
                    result.append((round(float(start), 6), round(float(end), 6),
                                   cause))
                return sorted(result)
            if _annotation_keys(options.annotations) != _annotation_keys(
                    pre.get("annotations") or []):
                raise AcceptanceError(
                    "Refusing to resume with changed annotations")
        thresholds = stored_thresholds
        annotations = [dict(item) for item in pre.get("annotations") or []]
        options.thresholds = thresholds
        options.profile = str(pre.get("profile") or options.profile)
    else:
        existing = list(run_dir.iterdir()) if run_dir.is_dir() else []
        if existing:
            raise AcceptanceError(
                f"Run directory is not empty: {run_dir}; choose a fresh directory")
        pre = _pre_registration(
            options, thresholds=thresholds, annotations=annotations,
            databases=databases, start_epoch=float(clock()))
        _private_json_create_new(pre_path, pre)
        if not (run_dir / "recovery-start.json").exists():
            start_recovery = _recovery_validation(options)
            if start_recovery is not None:
                _private_json_write(run_dir / "recovery-start.json", start_recovery)
        start_epoch = float(pre["start_epoch"])
        end_epoch = float(pre["planned_end_epoch"])
    if pre_path.exists() and options.resume:
        start_epoch = float(pre["start_epoch"])
        end_epoch = float(pre["planned_end_epoch"])
        has_pre_recovery_inputs = bool(
            pre.get("databases") or pre.get("backup_manifest") or
            any(isinstance(item, Mapping) and item.get("checkpoint_path")
                for item in (pre.get("owners") or [])))
        if pre.get("validate_recovery") and not (
                run_dir / "recovery-start.json").exists() and \
                has_pre_recovery_inputs:
            start_recovery = _recovery_validation(options)
            if start_recovery is not None:
                _private_json_write(run_dir / "recovery-start.json",
                                    start_recovery)
    samples_path_exists = samples_path.exists()
    if samples_path_exists:
        # Terminate a truncated tail before streaming/appending JSON lines.
        try:
            with samples_path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                if handle.tell() > 0:
                    handle.seek(-1, os.SEEK_END)
                    if handle.read(1) != b"\n":
                        with samples_path.open("ab") as append_handle:
                            append_handle.write(b"\n")
        except OSError:
            pass
    # Normalize annotations for the streaming evaluator (same contract as
    # evaluate_run) without replaying evidence twice.
    eval_failures: list[str] = []
    stored_annotations = pre.get("annotations") or []
    if not isinstance(stored_annotations, list):
        eval_failures.append("annotations_invalid")
        stored_annotations = []
    annotation_items: list[dict[str, Any]] = []
    for item in stored_annotations:
        if not isinstance(item, Mapping):
            eval_failures.append("annotation_invalid")
            continue
        a_start = item.get("start_epoch")
        a_end = item.get("end_epoch")
        if not isinstance(a_start, (int, float)) or \
                not isinstance(a_end, (int, float)):
            a_start = _parse_iso(item.get("start"))
            a_end = _parse_iso(item.get("end"))
        if isinstance(a_start, (int, float)) and \
                isinstance(a_end, (int, float)) and \
                float(a_end) > float(a_start) and \
                isinstance(item.get("cause"), str) and \
                item["cause"].strip():
            annotation_items.append({
                "start": item.get("start"), "end": item.get("end"),
                "start_epoch": float(a_start), "end_epoch": float(a_end),
                "cause": item["cause"],
            })
        else:
            eval_failures.append("annotation_invalid")
    annotation_items.sort(key=lambda item: item["start_epoch"])
    for previous, current in zip(annotation_items, annotation_items[1:]):
        if previous["end_epoch"] > current["start_epoch"]:
            eval_failures.append("annotations_overlap")
            break
    profile = pre.get("profile")
    profile_seconds_eval = {"72h": 72.0 * 3600.0,
                            "7d": 7.0 * 24.0 * 3600.0}
    raw_duration = pre.get("duration_seconds")
    duration_valid = isinstance(raw_duration, (int, float)) and not isinstance(
        raw_duration, bool) and abs(
            float(raw_duration) -
            profile_seconds_eval.get(str(profile), -1.0)) <= 1.0
    acceptance_eligible = (profile in ("72h", "7d") and duration_valid)
    if profile in profile_seconds_eval and not duration_valid:
        eval_failures.append("profile_duration_mismatch")
    evaluator = _ObservationStreamEvaluator(
        pre, thresholds=thresholds, annotation_items=annotation_items,
        failures=eval_failures, directory=run_dir,
        acceptance_eligible=acceptance_eligible, write_summary=True)
    stats = {"malformed": 0}
    cursors: dict[str, Any] = {}
    last_sample_epoch: float | None = None
    sample_index = 0
    for existing_sample in _iter_sample_file(samples_path, stats):
        evaluator.consume(existing_sample)
        if isinstance(existing_sample.get("epoch"), (int, float)):
            last_sample_epoch = float(existing_sample["epoch"])
        existing_index = existing_sample.get("sample")
        if isinstance(existing_index, int) and not isinstance(
                existing_index, bool):
            sample_index = max(sample_index, existing_index)
        cursors.update(_sample_cursors([existing_sample]))

    # Allow tests/callers to inject a deterministic clock; wall timestamps still
    # come from that clock when supplied.
    original_time = time.time
    using_custom_clock = clock is not time.time
    if using_custom_clock:
        time.time = clock  # type: ignore[assignment]
    end_tolerance = max(1e-6, min(
        abs(end_epoch) * 1e-10,
        float(options.interval_seconds) * 1e-4,
    ))
    try:
        completed = bool(
            last_sample_epoch is not None and
            last_sample_epoch >= end_epoch - end_tolerance)
        next_due = (last_sample_epoch + float(options.interval_seconds)
                    if last_sample_epoch is not None else float(clock()))
        if next_due < float(clock()):
            next_due = float(clock())
        while not completed:
            now = float(clock())
            if now < next_due:
                target = min(next_due, end_epoch)
                if target > now + end_tolerance:
                    sleep(target - now)
                now = float(clock())
            if now > end_epoch + end_tolerance:
                break
            sample_index += 1
            sample = _collect_sample(
                options, index=sample_index, pid=pid, token=token,
                cursors=cursors, owners=owners,
                owner_tokens=owner_tokens,
                owner_ems_tokens=owner_ems_tokens,
                viewer_token=viewer_token)
            sample.setdefault("thresholds_sha256", pre["thresholds_sha256"])
            _private_jsonl_append(samples_path, sample)
            evaluator.consume(sample)
            sample_epoch = sample.get("epoch")
            if isinstance(sample_epoch, (int, float)):
                last_sample_epoch = float(sample_epoch)
            cursors.update(_sample_cursors([sample]))
            if now >= end_epoch - end_tolerance:
                break
            next_due = now + float(options.interval_seconds)
            if next_due > end_epoch:
                sleep(max(0.0, end_epoch - now))
    finally:
        if using_custom_clock:
            time.time = original_time  # type: ignore[assignment]
    if options.validate_recovery:
        end_recovery = _recovery_validation(options)
        if end_recovery is not None:
            _private_json_write(run_dir / "recovery-end.json", end_recovery)
    evaluator.malformed = stats["malformed"]
    return evaluator.finish()



def _percentile(values: Sequence[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(
        0, int(math.ceil(fraction * len(ordered))) - 1))
    return round(float(ordered[index]), 3)


def _unhealthy_device(item: Mapping[str, Any]) -> bool:
    state = str(item.get("communication_state") or "").lower()
    acquisition = str(item.get("acquisition_state") or "").lower()
    if acquisition == "offline":
        return True
    return any(token in state for token in (
        "fail", "error", "offline", "unreachable", "timeout"))


class _QuantileTracker:
    """Bounded streaming latency tracker with exact threshold counters.

    Acceptance decisions use exact streaming counts of samples at or below the
    configured P95 threshold, independent of the descriptive quantile
    approximation.

    For descriptive reporting, exact values are retained for small samples;
    larger streams use fixed 1 ms buckets up to 60 s with an overflow bucket
    (max remains exact). Each bucket retains its count and maximum sample value,
    giving a conservative, explicitly approximate upper-bound estimate.
    Constant values still round-trip exactly without a ceiling jump at the
    exact-to-histogram transition. Memory stays independent of observation
    duration.
    """

    EXACT_LIMIT = 4096
    MAX_BUCKET_MS = 60000

    def __init__(self, threshold: float | None = None) -> None:
        self._exact: list[float] = []
        self._buckets: Any | None = None
        self._bucket_max: Any | None = None
        self.threshold = (
            float(threshold) if threshold is not None else None)
        self.count_at_or_below_threshold = 0
        self.count = 0
        self.maximum: float | None = None

    @property
    def approximate(self) -> bool:
        return self._buckets is not None

    @property
    def percentile_method(self) -> str:
        return ("histogram_bucket_approximate" if self.approximate
                else "exact")

    def p95_within_threshold(self) -> bool | None:
        if self.threshold is None or not self.count:
            return None
        return self.count_at_or_below_threshold * 100 >= self.count * 95

    def add(self, value: float) -> None:
        number = float(value)
        self.count += 1
        if self.threshold is not None and number <= self.threshold:
            self.count_at_or_below_threshold += 1
        if self.maximum is None or number > self.maximum:
            self.maximum = number
        index = min(self.MAX_BUCKET_MS, max(0, int(number)))
        if self._buckets is None:
            self._exact.append(number)
            if len(self._exact) > self.EXACT_LIMIT:
                self._buckets = array.array("I", [0]) * (
                    self.MAX_BUCKET_MS + 1)
                self._bucket_max = array.array(
                    "d", [float("-inf")]) * (self.MAX_BUCKET_MS + 1)
                for previous in self._exact:
                    prev_index = min(
                        self.MAX_BUCKET_MS, max(0, int(previous)))
                    self._buckets[prev_index] += 1
                    if previous > self._bucket_max[prev_index]:
                        self._bucket_max[prev_index] = previous
                self._exact = []
        else:
            self._buckets[index] += 1
            if number > self._bucket_max[index]:
                self._bucket_max[index] = number

    def percentile(self, fraction: float) -> float | None:
        if not self.count:
            return None
        if self._buckets is None or self._bucket_max is None:
            return _percentile(self._exact, fraction)
        rank = min(self.count, max(
            1, int(math.ceil(float(fraction) * self.count))))
        seen = 0
        for index, bucket in enumerate(self._buckets):
            if not bucket:
                continue
            seen += int(bucket)
            if seen >= rank:
                if index == self.MAX_BUCKET_MS and self.maximum is not None:
                    return round(float(self.maximum), 3)
                upper = float(self._bucket_max[index])
                if math.isfinite(upper):
                    return round(upper, 3)
                return round(float(self.maximum), 3) if self.maximum is not None else None
        return round(float(self.maximum), 3) if self.maximum is not None else None


class _ProcessSubset:
    """Bounded aggregate for one process-metric segment subset."""

    def __init__(self) -> None:
        self.total_count = 0
        self.complete_count = 0
        self.baseline: dict[str, Any] | None = None
        self.pids: set[int] = set()
        self.max_rss: int | None = None
        self.final_rss: int | None = None
        self.max_threads: int | None = None
        self.max_fds: int | None = None

    def add(self, item: Mapping[str, Any]) -> None:
        self.total_count += 1
        if self.baseline is None:
            self.baseline = {
                key: item.get(key) for key in (
                    "epoch", "timestamp", "pid", "rss_bytes", "threads", "fds")
            }
        complete = all(
            isinstance(item.get(key), (int, float))
            for key in ("rss_bytes", "threads", "fds"))
        if not complete:
            return
        self.complete_count += 1
        pid = item.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool) and \
                len(self.pids) < 32:
            self.pids.add(pid)
        rss = int(item["rss_bytes"])
        threads = int(item["threads"])
        fds = int(item["fds"])
        self.final_rss = rss
        self.max_rss = rss if self.max_rss is None else max(self.max_rss, rss)
        self.max_threads = (threads if self.max_threads is None
                            else max(self.max_threads, threads))
        self.max_fds = fds if self.max_fds is None else max(self.max_fds, fds)

    def summary(self, total_segment_samples: int,
                warmup_excluded: int) -> dict[str, Any]:
        baseline = self.baseline or {}
        baseline_rss = int(baseline.get("rss_bytes") or 0)
        max_rss = self.max_rss if self.max_rss is not None else baseline_rss
        growth_ratio = ((max_rss - baseline_rss) / baseline_rss
                        if baseline_rss > 0 else 0.0)
        baseline_threads = int(baseline.get("threads") or 0)
        baseline_fds = int(baseline.get("fds") or 0)
        max_thread_growth = max(
            0, (self.max_threads - baseline_threads)
            if self.max_threads is not None else 0)
        max_fd_growth = max(
            0, (self.max_fds - baseline_fds)
            if self.max_fds is not None else 0)
        epoch = baseline.get("epoch")
        return {
            "baseline_timestamp": (
                _utc_iso(float(epoch))
                if isinstance(epoch, (int, float)) else None),
            "warmup_samples_excluded": warmup_excluded,
            "baseline_rss_bytes": baseline_rss,
            "max_rss_bytes": max_rss,
            "final_rss_bytes": self.final_rss,
            "rss_growth_ratio": round(growth_ratio, 6),
            "baseline_threads": baseline_threads,
            "max_threads": self.max_threads,
            "max_thread_growth": max_thread_growth,
            "baseline_fds": baseline_fds,
            "max_fds": self.max_fds,
            "max_fd_growth": max_fd_growth,
        }


class _ProcessSegment:
    def __init__(self, identity: Any, *, overflow: bool = False) -> None:
        self.identity = identity
        self.overflow = overflow
        self.full = _ProcessSubset()
        self.after_warmup = _ProcessSubset()

    def add(self, item: Mapping[str, Any], *, warmup_ready: bool) -> None:
        self.full.add(item)
        if warmup_ready:
            self.after_warmup.add(item)


_EVENT_HASH_ZERO = "0" * 64


def _verify_event_row(row: Any, *, expected_contract: str,
                      previous_sequence: int | None,
                      previous_hash: str | None) -> tuple[
                          dict[str, Any] | None, str | None]:
    """Independently validate one hash-chained controller event row."""
    if not isinstance(row, Mapping):
        return None, "event_row_not_object"
    if row.get("contract") != expected_contract:
        return None, "event_contract_invalid"
    if not _nonempty_text(row.get("service_version")):
        return None, "event_service_version_missing"
    sequence = row.get("sequence")
    if not _positive_int(sequence):
        return None, "event_sequence_invalid"
    if previous_sequence is not None and int(sequence) != previous_sequence + 1:
        return None, f"event_sequence_gap:{previous_sequence}->{sequence}"
    prev_hash = row.get("prev_hash")
    digest = row.get("hash")
    for value in (prev_hash, digest):
        if not isinstance(value, str) or len(value) != 64 or any(
                ch not in "0123456789abcdef" for ch in value):
            return None, "event_hash_format_invalid"
    if previous_hash is not None and prev_hash != previous_hash:
        return None, "event_prev_hash_mismatch"
    if _parse_iso(row.get("timestamp")) is None:
        return None, "event_timestamp_invalid"
    if not _nonempty_text(row.get("event")):
        return None, "event_name_missing"
    if not _nonempty_text(row.get("severity")):
        return None, "event_severity_missing"
    details = row.get("details")
    if not isinstance(details, Mapping):
        return None, "event_details_invalid"
    canonical = json.dumps(
        {key: value for key, value in row.items() if key != "hash"},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    expected_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if digest != expected_hash:
        return None, "event_hash_mismatch"
    return {
        "sequence": int(sequence),
        "hash": str(digest),
        "prev_hash": str(prev_hash),
        "timestamp": row.get("timestamp"),
        "event": row.get("event"),
        "severity": row.get("severity"),
        "details": dict(details),
    }, None


def _signed_net_counter_map() -> dict[str, tuple[str, str]]:
    """Map signed net counter names to their positive/negative companions."""
    try:
        from .energy_accounting import CHANNEL_ENERGY_COUNTERS
        from .local_acquisition.recorder import (
            DIRECTIONAL_ENERGY_COUNTER_SPECS,
        )
    except Exception:  # noqa: BLE001
        return {}
    signed = {
        str(name): bool(flag)
        for name, _channel, _component, flag in
        DIRECTIONAL_ENERGY_COUNTER_SPECS
    }
    result: dict[str, tuple[str, str]] = {}
    for _channel, names in CHANNEL_ENERGY_COUNTERS.items():
        net = str(names.get("net"))
        pos = str(names.get("positive"))
        neg = str(names.get("negative"))
        if signed.get(net) is True:
            result[net] = (pos, neg)
    return result


def _signed_net_companions(name: str) -> tuple[str, str] | None:
    """Return the positive/negative magnitude companions for a signed net."""
    companions = _signed_net_counter_map().get(name)
    if companions is not None:
        return companions
    if name.startswith("integrated_pcu_") and name.endswith("_net_wh"):
        prefix = name[: -len("_net_wh")]
        return (f"{prefix}_charge_wh", f"{prefix}_discharge_wh")
    return None


def _signed_net_delta_consistent(
        name: str, previous: float, current: float,
        previous_counters: Mapping[str, float],
        current_counters: Mapping[str, float]) -> tuple[bool, str]:
    """Return whether a signed net change is explained by components.

    This is evaluated symmetrically for increases and decreases. A genuine
    signed net-energy change has nondecreasing positive and negative-magnitude
    components, a coherent ``net = positive - negative`` identity on both
    samples, and an exact net delta equal to
    ``delta(positive) - delta(negative)``. Anything else (including a reset of
    one or all counters, or a fabricated increase) fails closed.
    """
    companions = _signed_net_companions(name)
    if companions is None:
        return False, "signed_net_components_unmapped"
    pos_name, neg_name = companions
    for key in (pos_name, neg_name):
        if key not in previous_counters or key not in current_counters:
            return False, f"signed_net_component_missing:{key}"
    pos_prev = previous_counters[pos_name]
    pos_cur = current_counters[pos_name]
    neg_prev = previous_counters[neg_name]
    neg_cur = current_counters[neg_name]
    tolerance = max(
        1e-6, 1e-9 * max(1.0, abs(previous), abs(current),
                         abs(pos_prev), abs(pos_cur),
                         abs(neg_prev), abs(neg_cur)))
    if pos_cur < pos_prev - tolerance or neg_cur < neg_prev - tolerance:
        return False, "signed_net_component_decreased"
    if abs(previous - (pos_prev - neg_prev)) > tolerance:
        return False, "signed_net_previous_identity_mismatch"
    if abs(current - (pos_cur - neg_cur)) > tolerance:
        return False, "signed_net_identity_mismatch"
    expected_delta = (pos_cur - pos_prev) - (neg_cur - neg_prev)
    actual_delta = current - previous
    if abs(actual_delta - expected_delta) > tolerance:
        return False, (
            f"signed_net_delta_mismatch:actual={actual_delta}:"
            f"expected={expected_delta}")
    if actual_delta < 0:
        return True, "explained_by_directional_components"
    if actual_delta > 0:
        return True, "consistent_signed_net_increase"
    return True, "consistent_signed_net_unchanged"


def _ems_execution_publication_newer(
        status_summary: Mapping[str, Any],
        execution_summary: Mapping[str, Any]) -> bool:
    """True only when /v1/execution is a strictly newer publication."""
    status_pub = status_summary.get("status_publication")
    execution_pub = execution_summary.get("status_publication")
    if not isinstance(execution_pub, Mapping):
        return False
    if not isinstance(status_pub, Mapping):
        status_pub = {}
    status_seq = status_pub.get("sequence")
    execution_seq = execution_pub.get("sequence")
    if isinstance(status_seq, int) and not isinstance(status_seq, bool) and \
            isinstance(execution_seq, int) and not isinstance(
                execution_seq, bool):
        if execution_seq > status_seq:
            return True
        if execution_seq < status_seq:
            return False
    for field_name in ("published_at", "evaluated_at"):
        status_epoch = _parse_iso(status_pub.get(field_name))
        execution_epoch = _parse_iso(execution_pub.get(field_name))
        if status_epoch is not None and execution_epoch is not None:
            if execution_epoch > status_epoch:
                return True
            if execution_epoch < status_epoch:
                return False
    return False


class _EmsStreamState:
    """Streaming per-owner read-only EMS controller evidence validator."""

    WRITE_DISPATCH_EVENTS = frozenset({
        "autonomous_command_verified",
        "autonomous_write_outcome_uncertain_no_retry",
        "autonomous_command_refused",
    })

    def __init__(self, owner_state: "_OwnerStreamState") -> None:
        self.owner = owner_state
        self.ev = owner_state.ev
        self.stats: dict[str, Any] = {
            "configured": True,
            "applicable": True,
            "samples": 0,
            "status_samples": 0,
            "execution_samples": 0,
            "events_samples": 0,
            "service_versions": set(),
            "states": {},
            "supervision_healthy_samples": 0,
            "supervision_fresh_samples": 0,
            "active_regulation_samples": 0,
            "regulation_confirmed_samples": 0,
            "execution_enabled_samples": 0,
            "ownership_held_samples": 0,
            "ownership_owner_ids": set(),
            "ownership_changes": 0,
            "gateway_lease_samples": 0,
            "gateway_lease_present_samples": 0,
            "gateway_lease_missing_samples": 0,
            "gateway_lease_invalid_samples": 0,
            "gateway_lease_expired_samples": 0,
            "gateway_lease_renewals": 0,
            "gateway_lease_renewal_regressions": 0,
            "gateway_lease_renewal_gaps": 0,
            "gateway_lease_identity_changes": 0,
            "restoration_required_samples": 0,
            "restoration_verified_samples": 0,
            "restoration_failed_samples": 0,
            "original_snapshot_digests": [],
            "write_count_boot_initial": None,
            "write_count_boot_final": None,
            "write_count_boot_max": None,
            "restart_recovery_writes_initial": None,
            "restart_recovery_writes_final": None,
            "physical_write_history": [],
            "physical_write_history_total": 0,
            "verified_write_events": 0,
            "uncertain_write_events": 0,
            "refused_write_events": 0,
            "write_dispatch_events": 0,
            "write_history_mismatch_samples": 0,
            "write_count_resets": 0,
            "baseline_event_page_full": False,
            "baseline_write_dispatch_count": 0,
            "request_ids": set(),
            "event_samples": 0,
            "event_count": 0,
            "event_last_sequence": None,
            "event_last_hash": None,
            "event_chain_verified": True,
            "event_sequence_gaps": 0,
            "last_event_failure_events": [],
            "last_supervision": None,
            "last_execution_state": None,
            "active_regulation": None,
            "regulation_confirmed": None,
            "last_authorization_valid": None,
            "last_ownership": None,
            "last_restoration": None,
            "last_original_snapshot": None,
            "last_status_publication": None,
            "_gateway_lease_prev": None,
            "_prev_write_count": None,
            "_pending_dispatch_events": [],
            "_prev_owner_id": None,
            "_original_digest": None,
            "_seen_event_sequence": None,
            "_seen_event_hash": None,
            "_baseline_write_dispatch_count": 0,
            "_baseline_max_verified_write_count": None,
            "_baseline_event_page_full": False,
            "_restoration_verified_events": 0,
            "_pending_overflow": False,
            "_request_ids_truncated": False,
        }

    def _add(self, kind: str, detail: str, sample: Mapping[str, Any]) -> None:
        self.owner.add_violation(kind, detail, sample)

    def _append_write_history(self, record: dict[str, Any]) -> None:
        self.stats["physical_write_history_total"] += 1
        history = self.stats["physical_write_history"]
        if len(history) < 200:
            history.append(record)

    def _process_write_event(self, row: Mapping[str, Any],
                             execution: Mapping[str, Any] | None,
                             sample: Mapping[str, Any],
                             *, baseline: bool) -> dict[str, Any] | None:
        event_name = str(row.get("event"))
        if event_name not in self.WRITE_DISPATCH_EVENTS:
            return None
        details = row.get("details") if isinstance(row.get("details"), Mapping) \
            else {}
        record: dict[str, Any] = {
            "sequence": row.get("sequence"),
            "timestamp": row.get("timestamp"),
            "event": event_name,
            "register_address": details.get("register_address"),
            "register_hex": details.get("register_hex"),
            "words": list(details.get("words") or []),
            "request_id": details.get("request_id"),
            "write_count_boot": details.get("write_count_boot"),
            "physical_transmission": details.get("physical_transmission"),
            "error_category": details.get("error_category"),
            "baseline": baseline,
        }
        self.stats["write_dispatch_events"] += 1
        if baseline:
            self.stats["_baseline_write_dispatch_count"] += 1
            wc_value = details.get("write_count_boot")
            if _positive_int(wc_value):
                previous_max = self.stats.get(
                    "_baseline_max_verified_write_count")
                if previous_max is None or int(wc_value) > int(previous_max):
                    self.stats["_baseline_max_verified_write_count"] = int(
                        wc_value)
        if event_name == "autonomous_command_verified":
            self.stats["verified_write_events"] += 1
            errors: list[str] = []
            if details.get("physical_transmission") is not True:
                errors.append("physical_transmission_not_true")
            register = details.get("register_address")
            words = details.get("words")
            if register not in (0x1110, 0x1187):
                errors.append("register_invalid")
            elif register == 0x1110:
                if not (isinstance(words, list) and len(words) == 1 and
                        all(isinstance(w, int) and not isinstance(w, bool)
                            and 0 <= w <= 0xFFFF for w in words)):
                    errors.append("words_invalid")
            else:
                if not (isinstance(words, list) and len(words) == 6 and
                        all(isinstance(w, int) and not isinstance(w, bool)
                            and 0 <= w <= 0xFFFF for w in words)):
                    errors.append("words_invalid")
            request_id = details.get("request_id")
            if not _nonempty_text(request_id):
                errors.append("request_id_missing")
            elif request_id in self.stats["request_ids"]:
                errors.append("request_id_duplicate")
            elif len(self.stats["request_ids"]) >= 4096:
                self.stats["_request_ids_truncated"] = True
            else:
                self.stats["request_ids"].add(str(request_id))
            write_count = details.get("write_count_boot")
            if not _positive_int(write_count):
                errors.append("write_count_boot_invalid")
            if errors:
                self._add("ems_write_history",
                          "ems_verified_write_event_invalid:" +
                          ",".join(errors), sample)
        elif event_name == "autonomous_write_outcome_uncertain_no_retry":
            self.stats["uncertain_write_events"] += 1
            request_id = details.get("request_id")
            if not _nonempty_text(request_id):
                self._add("ems_write_history",
                          "ems_uncertain_write_request_id_missing", sample)
        else:
            self.stats["refused_write_events"] += 1
        self._append_write_history(record)
        if not baseline:
            pending = self.stats["_pending_dispatch_events"]
            pending.append(record)
            if len(pending) > 256:
                del pending[:-128]
                self.stats["_pending_overflow"] = True
        return record

    def _consume_events(self, summary: Any, sample: Mapping[str, Any],
                        execution: Mapping[str, Any] | None) -> None:
        if not isinstance(summary, Mapping) or not summary.get("ok"):
            self._add("ems_write_history", "ems_events_unavailable", sample)
            return
        self.owner.merge_violations(summary, "ems_events", sample)
        self.stats["event_samples"] += 1
        baseline = summary.get("baseline") is True
        if not baseline and self.stats["_seen_event_sequence"] is None and \
                summary.get("requested_after") is None:
            baseline = True
        if summary.get("truncated") is True and not baseline:
            self._add("ems_write_history", "ems_event_page_truncated", sample)
        rows = summary.get("events")
        if not isinstance(rows, list):
            self._add("ems_write_history", "ems_event_list_invalid", sample)
            return
        if baseline and len(rows) >= 1000:
            self.stats["_baseline_event_page_full"] = True
            self.stats["baseline_event_page_full"] = True
        for row in rows:
            verified, error = _verify_event_row(
                row, expected_contract=EMS_CONTROLLER_CONTRACT,
                previous_sequence=self.stats["_seen_event_sequence"],
                previous_hash=self.stats["_seen_event_hash"])
            if error is not None:
                self.stats["event_chain_verified"] = False
                if error.startswith("event_sequence_gap"):
                    self.stats["event_sequence_gaps"] += 1
                self._add("ems_write_history",
                          f"ems_event_chain_invalid:{error}", sample)
                if isinstance(row, Mapping):
                    seq = row.get("sequence")
                    digest = row.get("hash")
                    if _positive_int(seq):
                        self.stats["_seen_event_sequence"] = int(seq)
                    if isinstance(digest, str) and len(digest) == 64:
                        self.stats["_seen_event_hash"] = digest
                continue
            assert verified is not None
            self.stats["event_count"] += 1
            self.stats["_seen_event_sequence"] = verified["sequence"]
            self.stats["_seen_event_hash"] = verified["hash"]
            self.stats["event_last_sequence"] = verified["sequence"]
            self.stats["event_last_hash"] = verified["hash"]
            if verified["event"] == "autonomous_restoration_verified":
                self.stats["_restoration_verified_events"] += 1
            self._process_write_event(
                verified, execution, sample, baseline=baseline)
        if self.stats.get("_request_ids_truncated"):
            self._add("ems_write_history",
                      "ems_request_id_history_exceeded_bound", sample)
            self.stats["_request_ids_truncated"] = False
        if self.stats.get("_pending_overflow"):
            self._add("ems_write_history",
                      "ems_pending_write_events_exceeded_bound", sample)
            self.stats["_pending_overflow"] = False
        self.stats["event_last_sequence"] = self.stats["_seen_event_sequence"]
        self.stats["event_last_hash"] = self.stats["_seen_event_hash"]

    def _validate_gateway_lease(self, execution: Mapping[str, Any],
                                sample: Mapping[str, Any],
                                sample_epoch: float | None) -> None:
        """Independently validate the EMS controller's gateway lease.

        The observer does not trust the controller's own ownership flag: while
        ownership is held a matching autonomous gateway lease must be present,
        structurally valid, unexpired at the evidence and observation times,
        and continuously renewed under the same lease identity.
        """
        ownership = execution.get("ownership")
        if not isinstance(ownership, Mapping):
            return
        held = ownership.get("held") is True
        lease = ownership.get("gateway_lease")
        if not held:
            if isinstance(lease, Mapping):
                self.stats["gateway_lease_invalid_samples"] += 1
                self._add("ems_ownership",
                          "ems_gateway_lease_present_without_ownership",
                          sample)
            self.stats["_gateway_lease_prev"] = None
            return
        self.stats["gateway_lease_samples"] += 1
        if not isinstance(lease, Mapping):
            self.stats["gateway_lease_missing_samples"] += 1
            self._add("ems_ownership", "ems_gateway_lease_missing", sample)
            return
        self.stats["gateway_lease_present_samples"] += 1
        owner_id = ownership.get("owner_id")
        lease_id = lease.get("lease_id")
        errors: list[str] = []
        if not _nonempty_text(lease_id):
            errors.append("lease_id_missing")
        if lease.get("owner_id") != owner_id or \
                not _nonempty_text(lease.get("owner_id")):
            errors.append("owner_mismatch")
        if lease.get("mode") != "autonomous_control":
            errors.append("mode_mismatch")
        ttl_s = _numeric(lease.get("ttl_s"))
        if ttl_s is None or ttl_s <= 0 or ttl_s > 3600.0 + 1e-9:
            errors.append("ttl_invalid")
        acquired_epoch = _parse_iso(lease.get("acquired_at"))
        renewed_epoch = _parse_iso(lease.get("renewed_at"))
        if acquired_epoch is None:
            errors.append("acquired_at_invalid")
        if renewed_epoch is None:
            errors.append("renewed_at_invalid")
        if acquired_epoch is not None and renewed_epoch is not None and \
                renewed_epoch + 0.001 < acquired_epoch:
            errors.append("renewed_before_acquired")
        remaining_raw = lease.get("remaining_s")
        if remaining_raw is not None:
            remaining = _numeric(remaining_raw)
            if remaining is None or remaining < 0:
                errors.append("remaining_invalid")
            elif remaining <= 0:
                errors.append("expired")
            elif ttl_s is not None and ttl_s > 0 and \
                    remaining > ttl_s + 1.0:
                errors.append("remaining_exceeds_ttl")
        for marker in ("expired", "released", "revoked"):
            if lease.get(marker) is True:
                errors.append(f"{marker}_marker_true")
        if lease.get("active") is False:
            errors.append("active_marker_false")
        publication = execution.get("status_publication")
        evaluation_epoch = None
        if isinstance(publication, Mapping):
            for field_name in (
                    "execution_status_evaluated_at", "evaluated_at",
                    "published_at"):
                parsed = _parse_iso(publication.get(field_name))
                if parsed is not None:
                    evaluation_epoch = parsed
                    break
        if evaluation_epoch is None:
            evaluation_epoch = _parse_iso(execution.get("evaluated_at"))
        reference_epochs = [
            float(value) for value in (sample_epoch, evaluation_epoch)
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        ]
        reference_epoch = max(reference_epochs) if reference_epochs else None
        tolerance = 0.05
        if renewed_epoch is not None and reference_epoch is not None and \
                renewed_epoch > reference_epoch + 5.0:
            errors.append("renewed_at_in_future")
        if renewed_epoch is not None and ttl_s is not None and ttl_s > 0 and \
                reference_epoch is not None:
            expiry_epoch = renewed_epoch + ttl_s
            if reference_epoch > expiry_epoch + tolerance:
                errors.append(
                    f"expired:expires_at={_utc_iso(expiry_epoch)}")
        if errors:
            self.stats["gateway_lease_invalid_samples"] += 1
            if any(error.startswith("expired") or error == "remaining_expired"
                   for error in errors):
                self.stats["gateway_lease_expired_samples"] += 1
            self._add("ems_ownership",
                      "ems_gateway_lease_invalid:" + ",".join(errors),
                      sample)
        if not (_nonempty_text(lease_id) and acquired_epoch is not None and
                renewed_epoch is not None and ttl_s is not None and
                ttl_s > 0 and _nonempty_text(owner_id) and
                lease.get("owner_id") == owner_id and
                lease.get("mode") == "autonomous_control"):
            return
        previous = self.stats.get("_gateway_lease_prev")
        if isinstance(previous, Mapping) and \
                previous.get("owner_id") == owner_id:
            if lease_id != previous.get("lease_id"):
                self.stats["gateway_lease_identity_changes"] += 1
                self._add(
                    "ems_ownership",
                    f"ems_gateway_lease_identity_changed:"
                    f"{previous.get('lease_id')}->{lease_id}", sample)
            else:
                if abs(acquired_epoch -
                       float(previous.get("acquired_epoch") or 0.0)) > 0.001:
                    self._add(
                        "ems_ownership",
                        "ems_gateway_lease_acquired_at_changed", sample)
                previous_renewed = float(
                    previous.get("renewed_epoch") or 0.0)
                if renewed_epoch + 0.001 < previous_renewed:
                    self.stats["gateway_lease_renewal_regressions"] += 1
                    self._add(
                        "ems_ownership",
                        f"ems_gateway_lease_renewed_at_regressed:"
                        f"{previous_renewed}->{renewed_epoch}", sample)
                elif renewed_epoch > previous_renewed + 0.001:
                    self.stats["gateway_lease_renewals"] += 1
                    previous_ttl = _numeric(previous.get("ttl_s"))
                    if previous_ttl is not None and previous_ttl > 0 and \
                            renewed_epoch > previous_renewed + \
                            previous_ttl + tolerance:
                        self.stats["gateway_lease_renewal_gaps"] += 1
                        self._add(
                            "ems_ownership",
                            f"ems_gateway_lease_renewal_gap:"
                            f"previous_renewed_at={previous_renewed}:"
                            f"renewed_at={renewed_epoch}:"
                            f"ttl_s={previous_ttl}", sample)
        self.stats["_gateway_lease_prev"] = {
            "owner_id": owner_id,
            "lease_id": lease_id,
            "acquired_epoch": acquired_epoch,
            "renewed_epoch": renewed_epoch,
            "ttl_s": ttl_s,
            "sample_epoch": sample_epoch,
        }

    def _reconcile_write_counts(self, execution: Mapping[str, Any],
                                sample: Mapping[str, Any]) -> None:
        current = execution.get("write_count_boot")
        if not _nonnegative_int(current):
            return
        current = int(current)
        prev = self.stats.get("_prev_write_count")
        if prev is None:
            self.stats["_prev_write_count"] = current
            self.stats["write_count_boot_initial"] = current
            self.stats["write_count_boot_final"] = current
            self.stats["write_count_boot_max"] = current
            # Baseline event history must not claim writes beyond the count
            # and (unless the retained page was full) must cover the current
            # physical-write count so a missing latest write is not hidden.
            for record in self.stats["physical_write_history"]:
                wc = record.get("write_count_boot")
                if _positive_int(wc) and int(wc) > current:
                    self._add("ems_write_history",
                              f"ems_baseline_write_count_exceeds_status:"
                              f"{wc}>{current}", sample)
            baseline_dispatch = int(
                self.stats.get("_baseline_write_dispatch_count") or 0)
            baseline_full = bool(
                self.stats.get("_baseline_event_page_full"))
            baseline_latest_verified = self.stats.get(
                "_baseline_max_verified_write_count")
            latest_covered = bool(
                isinstance(baseline_latest_verified, int) and
                baseline_latest_verified == current)
            if current > 0 and not baseline_full and \
                    baseline_dispatch < current and not latest_covered:
                self._add(
                    "ems_write_history",
                    f"ems_baseline_write_history_incomplete:"
                    f"events={baseline_dispatch}:count={current}", sample)
            return
        self.stats["write_count_boot_final"] = current
        self.stats["write_count_boot_max"] = max(
            int(self.stats.get("write_count_boot_max") or 0), current)
        if current < int(prev):
            original_info = execution.get("original_snapshot")
            original_present = bool(
                isinstance(original_info, Mapping) and
                original_info.get("present") is True)
            restored_reset = bool(
                current == 0 and
                execution.get("state") == "monitoring" and
                execution.get("restoration_verified") is True and
                execution.get("restoration_required") is False and
                execution.get("restoration_failed") is False and
                (int(self.stats.get("_restoration_verified_events") or 0) > 0
                 or original_present))
            if restored_reset:
                pending_reset = list(
                    self.stats.get("_pending_dispatch_events") or [])
                reset_errors = [
                    record for record in pending_reset
                    if record.get("event") ==
                    "autonomous_command_verified" and
                    _positive_int(record.get("write_count_boot")) and
                    int(record["write_count_boot"]) <= int(prev)]
                if reset_errors:
                    self._add(
                        "ems_write_history",
                        "ems_restored_reset_prior_write_mismatch", sample)
                self.stats["write_count_resets"] += 1
                self.stats["_prev_write_count"] = current
                self.stats["_pending_dispatch_events"] = []
                return
            self.stats["write_history_mismatch_samples"] += 1
            self._add("ems_write_history",
                      f"ems_write_count_regressed:{prev}->{current}", sample)
            self.stats["_prev_write_count"] = current
            return
        delta = current - int(prev)
        pending = list(self.stats.get("_pending_dispatch_events") or [])
        # New events for this sample were already appended to pending by
        # _consume_events; assign them to this interval where verifiable.
        interval: list[dict[str, Any]] = []
        remaining_pending: list[dict[str, Any]] = []
        for record in pending:
            wc = record.get("write_count_boot")
            if record.get("event") == "autonomous_command_verified" and \
                    _positive_int(wc):
                if int(wc) <= int(prev):
                    self._add(
                        "ems_write_history",
                        f"ems_verified_write_count_out_of_order:{wc}"
                        f"<=prev={prev}", sample)
                    continue
                if int(wc) > current:
                    remaining_pending.append(record)
                    continue
                interval.append(record)
            else:
                interval.append(record)
        if delta == 0:
            if interval:
                self.stats["write_history_mismatch_samples"] += 1
                self._add(
                    "ems_write_history",
                    f"ems_write_events_without_counter_increment:"
                    f"{len(interval)}", sample)
            self.stats["_pending_dispatch_events"] = remaining_pending
            self.stats["_prev_write_count"] = current
            return
        if len(interval) != delta:
            self.stats["write_history_mismatch_samples"] += 1
            self._add(
                "ems_write_history",
                f"ems_write_history_count_mismatch:events={len(interval)}:"
                f"counter_delta={delta}", sample)
        verified_numbers = sorted(
            int(record["write_count_boot"]) for record in interval
            if record.get("event") == "autonomous_command_verified" and
            _positive_int(record.get("write_count_boot")))
        if verified_numbers:
            expected_range = set(range(int(prev) + 1, current + 1))
            if len(verified_numbers) != len(set(verified_numbers)):
                self._add("ems_write_history",
                          "ems_duplicate_write_count_boot_events", sample)
            if not set(verified_numbers).issubset(expected_range):
                self._add("ems_write_history",
                          "ems_verified_write_count_missing_from_range", sample)
        self.stats["_pending_dispatch_events"] = remaining_pending
        self.stats["_prev_write_count"] = current

    def consume(self, ems_entry: Mapping[str, Any],
                sample: Mapping[str, Any], sample_epoch: float | None,
                *, snapshot: Mapping[str, Any] | None,
                status: Mapping[str, Any] | None) -> list[str]:
        reasons: list[str] = []
        self.stats["samples"] += 1
        if not isinstance(ems_entry, Mapping) or \
                ems_entry.get("configured") is not True:
            return reasons
        status_summary = ems_entry.get("status")
        execution_summary = ems_entry.get("execution")
        events_summary = ems_entry.get("events")
        if not isinstance(status_summary, Mapping) or \
                not status_summary.get("ok"):
            self._add("ems_health", "ems_status_unavailable", sample)
        else:
            self.stats["status_samples"] += 1
            self.owner.merge_violations(status_summary, "ems_status", sample)
            if _nonempty_text(status_summary.get("service_version")):
                _bounded_set_add(self.stats["service_versions"],
                                 status_summary["service_version"])
            generated_epoch = status_summary.get("generated_epoch")
            skew = max(5.0, float(self.ev.thresholds["max_collector_gap_s"]))
            if isinstance(generated_epoch, (int, float)) and \
                    isinstance(sample_epoch, (int, float)) and \
                    generated_epoch > sample_epoch + skew:
                self._add("ems_health", "ems_status_generated_in_future",
                          sample)
            publication = status_summary.get("status_publication")
            if isinstance(publication, Mapping):
                if publication.get("fresh") is not True or \
                        publication.get("execution_status_fresh") is not True:
                    reasons.append("ems_status_publication_stale")
            else:
                reasons.append("ems_status_publication_missing")
        execution = None
        if not isinstance(execution_summary, Mapping) or \
                not execution_summary.get("ok"):
            self._add("ems_health", "ems_execution_unavailable", sample)
        else:
            execution = execution_summary
            self.stats["execution_samples"] += 1
            self.owner.merge_violations(
                execution_summary, "ems_execution", sample)
            if _nonempty_text(execution_summary.get("contract")):
                pass
            state = execution_summary.get("state")
            if isinstance(state, str):
                states = self.stats["states"]
                if state in states or len(states) < 32:
                    states[state] = int(states.get(state) or 0) + 1
                if state in ("fault", "recovery_required", "restoring",
                             "communication_lost", "recovering"):
                    reasons.append(f"ems_state:{state}")
            enabled = execution_summary.get("enabled") is True
            if enabled:
                self.stats["execution_enabled_samples"] += 1
            self.stats["last_execution_state"] = state
            self.stats["active_regulation"] = execution_summary.get(
                "active_regulation")
            self.stats["regulation_confirmed"] = execution_summary.get(
                "regulation_confirmed")
            self.stats["last_authorization_valid"] = execution_summary.get(
                "authorization_valid")
            self.stats["last_supervision"] = (
                copy.deepcopy(execution_summary.get("supervision"))
                if isinstance(execution_summary.get("supervision"), Mapping)
                else None)
            self.stats["last_ownership"] = (
                copy.deepcopy(execution_summary.get("ownership"))
                if isinstance(execution_summary.get("ownership"), Mapping)
                else None)
            self.stats["last_restoration"] = (
                copy.deepcopy(execution_summary.get("restoration"))
                if isinstance(execution_summary.get("restoration"), Mapping)
                else None)
            self.stats["last_original_snapshot"] = (
                copy.deepcopy(execution_summary.get("original_snapshot"))
                if isinstance(execution_summary.get("original_snapshot"),
                              Mapping) else None)
            if isinstance(status_summary, Mapping) and \
                    status_summary.get("ok") and \
                    isinstance(status_summary.get("status_publication"),
                               Mapping):
                self.stats["last_status_publication"] = copy.deepcopy(
                    status_summary["status_publication"])
            if execution_summary.get("supervision", {}).get("healthy") is True \
                    if isinstance(execution_summary.get("supervision"), Mapping) \
                    else False:
                self.stats["supervision_healthy_samples"] += 1
            if execution_summary.get("supervision", {}).get("fresh") is True \
                    if isinstance(execution_summary.get("supervision"), Mapping) \
                    else False:
                self.stats["supervision_fresh_samples"] += 1
            if execution_summary.get("active_regulation") is True:
                self.stats["active_regulation_samples"] += 1
            if execution_summary.get("regulation_confirmed") is True:
                self.stats["regulation_confirmed_samples"] += 1
            ownership = execution_summary.get("ownership")
            if isinstance(ownership, Mapping) and ownership.get("held") is True:
                self.stats["ownership_held_samples"] += 1
                owner_id = ownership.get("owner_id")
                if _nonempty_text(owner_id):
                    _bounded_set_add(
                        self.stats["ownership_owner_ids"], owner_id, 64)
                    if self.stats["_prev_owner_id"] is not None and \
                            self.stats["_prev_owner_id"] != owner_id:
                        self.stats["ownership_changes"] += 1
                    self.stats["_prev_owner_id"] = str(owner_id)
            else:
                if self.stats["_prev_owner_id"] is not None:
                    self.stats["ownership_changes"] += 1
                    self.stats["_prev_owner_id"] = None
            self._validate_gateway_lease(
                execution_summary, sample, sample_epoch)
            restoration = execution_summary.get("restoration")
            if isinstance(restoration, Mapping):
                if restoration.get("required") is True:
                    self.stats["restoration_required_samples"] += 1
                if restoration.get("verified") is True:
                    self.stats["restoration_verified_samples"] += 1
                if restoration.get("failed") is True:
                    self.stats["restoration_failed_samples"] += 1
            original = execution_summary.get("original_snapshot")
            digest = (original.get("digest")
                      if isinstance(original, Mapping) and
                      original.get("present") is True else None)
            if digest is not None:
                if digest not in self.stats["original_snapshot_digests"]:
                    if len(self.stats["original_snapshot_digests"]) < 20:
                        self.stats["original_snapshot_digests"].append(digest)
                if self.stats["_original_digest"] is not None and \
                        self.stats["_original_digest"] != digest:
                    self._add("ems_restoration",
                              "ems_original_snapshot_digest_changed", sample)
                self.stats["_original_digest"] = digest
            if execution_summary.get("restoration_failed") is True:
                self._add("ems_restoration",
                          "ems_restoration_failed_obligation", sample)
            if execution_summary.get("unresolved_write") is not None or \
                    execution_summary.get("inflight_write") is not None:
                self._add("ems_restoration",
                          "ems_unresolved_or_inflight_write_present", sample)
            if execution_summary.get("recovery_required") is True or \
                    execution_summary.get("state_persistence_failed") is True \
                    or execution_summary.get("execution_state_corrupt") is True:
                self._add("ems_restoration",
                          "ems_recovery_or_persistence_failed", sample)
            restart_writes = execution_summary.get(
                "restart_recovery_writes")
            if _nonnegative_int(restart_writes):
                if self.stats["restart_recovery_writes_initial"] is None:
                    self.stats["restart_recovery_writes_initial"] = int(
                        restart_writes)
                if self.stats["restart_recovery_writes_final"] is not None \
                        and int(restart_writes) < \
                        int(self.stats["restart_recovery_writes_final"]):
                    self._add("ems_write_history",
                              "ems_restart_recovery_writes_regressed",
                              sample)
                self.stats["restart_recovery_writes_final"] = int(
                    restart_writes)
            ownership_held = isinstance(ownership, Mapping) and \
                ownership.get("held") is True
            owner_id = (ownership.get("owner_id")
                        if isinstance(ownership, Mapping) else None)
            # Cross-check status-published execution snapshot against the
            # authoritative /v1/execution document.
            if isinstance(status_summary, Mapping) and \
                    status_summary.get("ok") and \
                    isinstance(status_summary.get("execution"), Mapping):
                nested = status_summary["execution"]
                compare_fields = (
                    "contract", "state", "active_regulation",
                    "regulation_confirmed", "authorization_valid",
                    "write_count_boot", "restart_recovery_writes",
                    "recovery_required", "state_persistence_failed",
                    "execution_state_corrupt",
                    "supervision", "optional_operation_readiness",
                    "ownership", "restoration", "original_snapshot")
                mismatched = [
                    field_name for field_name in compare_fields
                    if nested.get(field_name) != execution_summary.get(
                        field_name)
                ]
                if mismatched and not _ems_execution_publication_newer(
                        status_summary, execution_summary):
                    self._add(
                        "protocol",
                        f"ems_status_execution_mismatch:{mismatched[0]}",
                        sample)
            # Cross-check local acquisition ownership lease while EMS holds
            # autonomous command ownership.
            local_status = status if isinstance(status, Mapping) and \
                status.get("ok") else None
            local_ownership = (local_status.get("ownership")
                               if isinstance(local_status, Mapping) else None)
            if isinstance(local_ownership, Mapping):
                lease = local_ownership.get("lease")
                if ownership_held:
                    if not isinstance(lease, Mapping) or \
                            lease.get("mode") != "autonomous_control" or \
                            lease.get("owner_id") != owner_id:
                        self._add(
                            "ems_ownership",
                            "ems_autonomous_ownership_not_reflected_locally",
                            sample)
                else:
                    if isinstance(lease, Mapping) and \
                            lease.get("mode") == "autonomous_control":
                        self._add(
                            "ems_ownership",
                            "stale_autonomous_ownership_lease_locally",
                            sample)
            # Acceptance/health reasons for enabled autonomous execution.
            supervision = execution_summary.get("supervision")
            supervision_ok = isinstance(supervision, Mapping) and \
                supervision.get("healthy") is True and \
                supervision.get("fresh") is True and \
                not (supervision.get("blockers") or [])
            if enabled:
                if execution_summary.get("active_regulation") is not True:
                    reasons.append("ems_active_regulation_false")
                if execution_summary.get("regulation_confirmed") is not True:
                    reasons.append("ems_regulation_not_confirmed")
                if not supervision_ok:
                    reasons.append("ems_supervision_unhealthy")
                if not ownership_held:
                    reasons.append("ems_ownership_not_held")
                if execution_summary.get("restoration_failed") is True or \
                        execution_summary.get("unresolved_write") is not None \
                        or execution_summary.get("inflight_write") is not None:
                    reasons.append("ems_restoration_obligation_unsafe")
        # Process event deltas before reconciling write counts so a write
        # event captured in the same observer sample is paired with the
        # authoritative execution counter (or deferred if its event timestamp
        # or write sequence belongs after that status snapshot).
        if isinstance(events_summary, Mapping) and \
                events_summary.get("ok"):
            self._consume_events(
                events_summary, sample, execution_summary)
        elif isinstance(events_summary, Mapping) and \
                not events_summary.get("ok"):
            self._add("ems_write_history", "ems_events_unavailable",
                      sample)
        if execution is not None:
            self._reconcile_write_counts(execution, sample)
        return list(dict.fromkeys(reasons))

    def finalize(self, owner_summary: dict[str, Any]) -> None:
        stats = self.stats
        stats["service_versions"] = sorted(stats["service_versions"])
        stats["ownership_owner_ids"] = sorted(stats["ownership_owner_ids"])
        for key in ("_prev_write_count", "_pending_dispatch_events",
                    "_prev_owner_id", "_gateway_lease_prev",
                    "_original_digest",
                    "_seen_event_sequence", "_seen_event_hash",
                    "request_ids", "_baseline_write_dispatch_count",
                    "_baseline_max_verified_write_count",
                    "_baseline_event_page_full",
                    "_restoration_verified_events", "_pending_overflow",
                    "_request_ids_truncated"):
            stats.pop(key, None)
        stats["event_last_sequence"] = stats.get("event_last_sequence")
        owner_summary["ems"] = stats


class _OwnerStreamState:
    """Bounded streaming state for one independently observed owner."""

    def __init__(self, ev: "_ObservationStreamEvaluator", cfg: Mapping[str, Any]) -> None:
        self.ev = ev
        self.cfg = dict(cfg)
        self.device_id = str(cfg.get("device_id"))
        self.stats: dict[str, Any] = {
            "device_id": self.device_id,
            "host_label": cfg.get("host_label"),
            "base_url": cfg.get("base_url"),
            "samples": 0,
            "health_samples": 0,
            "snapshot_samples": 0,
            "status_samples": 0,
            "snapshot_unavailable_samples": 0,
            "status_unavailable_samples": 0,
            "health_unavailable_samples": 0,
            "overruns": 0,
            "new_cycles": 0,
            "new_blocks": 0,
            "new_measurements": 0,
            "block_outcomes": {},
            "essential_failure_samples": 0,
            "missing_required_block_samples": 0,
            "violations": _owner_violations(),
            "violation_details": [],
            "pcu": {
                "samples": 0,
                "withheld_blocks": 0,
                "verified_blocks": 0,
                "selected_modules": [],
                "identity_serials": {},
                "identity_changes": 0,
                "identity_conflict_samples": 0,
                "dual_identity_errors": 0,
            },
            "energy": {
                "samples": 0,
                "counters": {},
                "snapshot_pcu_dual_counters": {},
                "decreases": [],
                "increases": [],
                "classified_decreases": [],
                "signed_decreases": [],
                "signed_decreases_accepted": 0,
                "signed_increases": [],
                "signed_increases_accepted": 0,
                "checkpoint_errors": 0,
            },
            "acquisition_cycles": {
                "samples": 0,
                "between_sample_failed_cycles": 0,
                "classified_failed_cycles": 0,
                "unexplained_failed_cycles": 0,
                "episodes": [],
                "events_samples": 0,
                "event_count": 0,
                "event_last_sequence": None,
                "event_last_hash": None,
                "event_chain_verified": True,
                "event_sequence_gaps": 0,
                "event_failure_events": [],
            },
            "gaps": [],
            "unexplained_gap_count": 0,
            "classified_gaps": [],
            "unhealthy_samples": [],
            "classified_unhealthy_samples": [],
            "unhealthy_sample_count": 0,
            "_unhealthy_sample_count": 0,
            "restarts": [],
            "restart_count": None,
            "_prev_restart_count": None,
            "_prev_snapshot": None,
            "_dual_was_enabled": False,
            "_selected_serials": {},
            "_seen_owner_ids": set(),
            "_seen_catalogue_ids": set(),
            "_seen_catalogue_versions": set(),
            "_seen_config_digests": set(),
            "_seen_service_versions": set(),
            "_seen_ems_service_versions": set(),
            "_status_counters_prev": {},
            "_status_counter_tracking": {},
            "_snapshot_energy_prev": {},
            "_snapshot_energy_tracking": {},
            "_prev_cycle_counts": None,
            "_prev_status_epoch": None,
            "_prev_status_generated": None,
            "_sample_epoch": None,
            "_event_last_sequence": None,
            "_event_last_hash": None,
            "_event_count": 0,
            "_event_chain_verified": True,
            "_event_sequence_gaps": 0,
            "_new_failure_events": [],
            "_pending_failure_events": [],
            "_event_failure_events_total": [],
            "_classified_gap_records": [],
            "_gaps_total": 0,
            "_unexplained_gap_count": 0,
            "_process_segments": [],
            "_process_samples_count": 0,
            "_process_missing_classified": [],
            "_process_missing_unannotated": [],
            "_process_missing_classified_count": 0,
            "_process_missing_unannotated_count": 0,
            "_fs": {},
            "_db": {},
            "_expected_watch": [str(path) for path in (cfg.get("watch_paths") or [])],
            "_expected_db": [str(path) for path in (cfg.get("databases") or [])],
            "_resource_summary": None,
            "_resource_failures": [],
        }
        self.ems: _EmsStreamState | None = None
        if cfg.get("ems_url"):
            self.ems = _EmsStreamState(self)

    def add_violation(self, kind: str, detail: str | None,
                      sample: Mapping[str, Any]) -> None:
        self.stats["violations"][kind] = (
            self.stats["violations"].get(kind, 0) + 1)
        self.ev.global_violations[kind] = (
            self.ev.global_violations.get(kind, 0) + 1)
        entry = {
            "timestamp": sample.get("timestamp"),
            "owner": self.device_id, "kind": kind, "detail": detail,
        }
        if len(self.stats["violation_details"]) < 50:
            self.stats["violation_details"].append(entry)
        if len(self.ev.global_details) < 500:
            self.ev.global_details.append(entry)

    def merge_violations(self, source: Mapping[str, Any] | None,
                         endpoint: str, sample: Mapping[str, Any]) -> None:
        if not isinstance(source, Mapping):
            return
        violations = source.get("violations")
        if not isinstance(violations, Mapping):
            self.add_violation("protocol",
                               f"{endpoint}_violations_missing", sample)
            return
        for kind in _OWNER_VIOLATION_KEYS:
            count = int(violations.get(kind) or 0)
            if count <= 0:
                continue
            self.stats["violations"][kind] = (
                self.stats["violations"].get(kind, 0) + count)
            self.ev.global_violations[kind] = (
                self.ev.global_violations.get(kind, 0) + count)
        for detail in source.get("violation_details") or []:
            if not isinstance(detail, Mapping):
                continue
            entry = {
                "timestamp": sample.get("timestamp"),
                "owner": self.device_id, "endpoint": endpoint,
                "kind": detail.get("kind"),
                "detail": detail.get("detail"),
            }
            if len(self.stats["violation_details"]) < 50:
                self.stats["violation_details"].append(entry)
            if len(self.ev.global_details) < 500:
                self.ev.global_details.append(entry)

    def _add_gap(self, gap: dict[str, Any]) -> None:
        self.stats["_gaps_total"] += 1
        if len(self.stats["gaps"]) < 1000:
            self.stats["gaps"].append(gap)
        self.ev.add_gap(gap, self)
        if gap.get("classification") == "unexplained":
            self.stats["_unexplained_gap_count"] += 1
        else:
            if len(self.stats["_classified_gap_records"]) < 1000:
                self.stats["_classified_gap_records"].append(gap)

    def _add_energy_decrease(self, record: dict[str, Any],
                             sample: Mapping[str, Any],
                             *, counter_label: str,
                             allow_signed_net: bool = True,
                             previous_counters: Mapping[str, float] | None = None,
                             current_counters: Mapping[str, float] | None = None,
                             companion_name: str | None = None,
                             previous_value: float | None = None,
                             current_value: float | None = None) -> None:
        energy = self.stats["energy"]
        sample_epoch = sample.get("epoch")
        prev_epoch = record.pop("_previous_epoch", None)
        if allow_signed_net and companion_name is not None and \
                previous_counters is not None and current_counters is not None \
                and previous_value is not None and current_value is not None:
            consistent, reason = _signed_net_delta_consistent(
                companion_name, previous_value, current_value,
                previous_counters, current_counters)
            if consistent:
                energy["signed_decreases_accepted"] += 1
                if len(energy["signed_decreases"]) < 100:
                    energy["signed_decreases"].append({
                        **record,
                        "classification": "legitimate_signed_net_decrease",
                        "reason": reason,
                    })
                return
            record["signed_net_reset_reason"] = reason
        cause = _annotation_for_range(
            prev_epoch if isinstance(prev_epoch, (int, float)) else None,
            sample_epoch if isinstance(sample_epoch, (int, float)) else None,
            self.ev.annotation_items)
        if cause:
            record["classification"] = f"external:{cause}"
            if len(energy["classified_decreases"]) < 100:
                energy["classified_decreases"].append(record)
            self.ev.append_classified_event({
                **record, "owner": self.device_id,
                "kind": "energy_decrease"})
        else:
            record["classification"] = "unexplained"
            if len(energy["decreases"]) < 100:
                energy["decreases"].append(record)
            self.add_violation(
                "energy_continuity",
                f"{counter_label}:"
                f"{record.get('previous_wh')}->{record.get('current_wh')}",
                sample)

    def _add_signed_net_inconsistency(
            self, record: dict[str, Any], sample: Mapping[str, Any], *,
            counter_label: str) -> None:
        energy = self.stats["energy"]
        sample_epoch = sample.get("epoch")
        prev_epoch = record.pop("_previous_epoch", None)
        cause = _annotation_for_range(
            prev_epoch if isinstance(prev_epoch, (int, float)) else None,
            sample_epoch if isinstance(sample_epoch, (int, float)) else None,
            self.ev.annotation_items)
        if cause:
            record["classification"] = f"external:{cause}"
            if len(energy["classified_decreases"]) < 100:
                energy["classified_decreases"].append(record)
            self.ev.append_classified_event({
                **record, "owner": self.device_id,
                "kind": "energy_inconsistency"})
        else:
            record["classification"] = "unexplained"
            if len(energy["increases"]) < 100:
                energy["increases"].append(record)
            self.add_violation("energy_continuity", counter_label, sample)

    def _validate_signed_net_non_decrease(
            self, name: str, previous: float, current: float,
            previous_counters: Mapping[str, float],
            current_counters: Mapping[str, float],
            record: dict[str, Any], sample: Mapping[str, Any], *,
            counter_label: str) -> None:
        if _signed_net_companions(name) is None:
            return
        consistent, reason = _signed_net_delta_consistent(
            name, previous, current, previous_counters, current_counters)
        if consistent:
            energy = self.stats["energy"]
            energy["signed_increases_accepted"] += 1
            if len(energy["signed_increases"]) < 100:
                energy["signed_increases"].append({
                    **{key: value for key, value in record.items()
                       if not key.startswith("_")},
                    "classification": (
                        "legitimate_signed_net_increase"
                        if current > previous else
                        "consistent_signed_net_unchanged"),
                    "reason": reason,
                })
            return
        self._add_signed_net_inconsistency(
            {**record, "signed_net_inconsistency_reason": reason},
            sample, counter_label=counter_label)

    def _consume_events(self, summary: Any, sample: Mapping[str, Any]) -> None:
        self.stats["_new_failure_events"] = []
        if not isinstance(summary, Mapping) or not summary.get("ok"):
            self.add_violation("acquisition_continuity",
                               "events_unavailable", sample)
            return
        self.merge_violations(summary, "events", sample)
        acquisition = self.stats["acquisition_cycles"]
        acquisition["events_samples"] += 1
        baseline = summary.get("baseline") is True
        if not baseline and self.stats["_event_last_sequence"] is None and \
                summary.get("requested_after") is None:
            baseline = True
        if summary.get("truncated") is True and not baseline:
            self.add_violation("acquisition_continuity",
                               "event_page_truncated", sample)
        rows = summary.get("events")
        if not isinstance(rows, list):
            self.add_violation("acquisition_continuity",
                               "event_list_invalid", sample)
            return
        for row in rows:
            verified, error = _verify_event_row(
                row, expected_contract=EMS_CONTROLLER_CONTRACT,
                previous_sequence=self.stats["_event_last_sequence"],
                previous_hash=self.stats["_event_last_hash"])
            if error is not None:
                self.stats["_event_chain_verified"] = False
                acquisition["event_chain_verified"] = False
                if error.startswith("event_sequence_gap"):
                    self.stats["_event_sequence_gaps"] += 1
                    acquisition["event_sequence_gaps"] += 1
                self.add_violation(
                    "acquisition_continuity",
                    f"event_chain_invalid:{error}", sample)
                if isinstance(row, Mapping):
                    seq = row.get("sequence")
                    digest = row.get("hash")
                    if _positive_int(seq):
                        self.stats["_event_last_sequence"] = int(seq)
                    if isinstance(digest, str) and len(digest) == 64:
                        self.stats["_event_last_hash"] = digest
                continue
            assert verified is not None
            self.stats["_event_count"] += 1
            acquisition["event_count"] += 1
            self.stats["_event_last_sequence"] = verified["sequence"]
            self.stats["_event_last_hash"] = verified["hash"]
            acquisition["event_last_sequence"] = verified["sequence"]
            acquisition["event_last_hash"] = verified["hash"]
            if baseline:
                continue
            details = verified["details"]
            event_name = verified["event"]
            failure = False
            if event_name == "block_initial_unavailable":
                failure = True
            elif event_name == "block_communication_changed":
                if details.get("outcome") != "success" or \
                        details.get("fresh") is False:
                    failure = True
            if not failure and verified["severity"] == "error":
                failure = True
            if not failure and verified["severity"] == "warning" and (
                    details.get("error") or details.get("error_category") or
                    details.get("outcome") not in (None, "success")):
                failure = True
            if failure:
                record = {
                    "sequence": verified["sequence"],
                    "timestamp": verified["timestamp"],
                    "event": event_name,
                    "severity": verified["severity"],
                    "block": details.get("block"),
                    "outcome": details.get("outcome"),
                    "fresh": details.get("fresh"),
                    "error_category": details.get("error_category"),
                }
                self.stats["_new_failure_events"].append(record)
                self.stats["_event_failure_events_total"].append(record)
                if len(self.stats["_event_failure_events_total"]) > 100:
                    del self.stats["_event_failure_events_total"][:-100]
                acquisition["event_failure_events"] = list(
                    self.stats["_event_failure_events_total"])
        acquisition["event_last_sequence"] = self.stats["_event_last_sequence"]
        acquisition["event_last_hash"] = self.stats["_event_last_hash"]

    def _consume_status_cycles(self, status: Mapping[str, Any],
                               snapshot: Mapping[str, Any] | None,
                               sample: Mapping[str, Any]) -> None:
        cycle_count = status.get("cycle_count")
        successful = status.get("successful_cycles")
        failed = status.get("failed_cycles")
        if not all(_nonnegative_int(value) for value in (
                cycle_count, successful, failed)):
            return
        sample_epoch = sample.get("epoch") if isinstance(
            sample.get("epoch"), (int, float)) else None
        current = (int(cycle_count), int(successful), int(failed))
        status_generated_epoch = status.get("generated_epoch")
        acquisition = self.stats["acquisition_cycles"]
        # Separate newly retained failure events into those belonging to the
        # current status interval vs events after the status snapshot.
        available_events = list(self.stats["_pending_failure_events"]) + list(
            self.stats["_new_failure_events"])
        interval_events: list[dict[str, Any]] = []
        deferred: list[dict[str, Any]] = []
        for event in available_events:
            event_epoch = _parse_iso(event.get("timestamp"))
            if isinstance(status_generated_epoch, (int, float)) and \
                    event_epoch is not None and \
                    event_epoch > status_generated_epoch + 0.001:
                deferred.append(event)
            else:
                interval_events.append(event)
        self.stats["_pending_failure_events"] = deferred[-100:]
        previous = self.stats["_prev_cycle_counts"]
        if previous is None:
            self.stats["_prev_cycle_counts"] = current
            self.stats["_prev_status_epoch"] = sample_epoch
            self.stats["_prev_status_generated"] = status_generated_epoch
            self.stats["_pending_failure_events"] = []
            return
        prev_cycle, prev_success, prev_failed = previous
        prev_epoch = self.stats.get("_prev_status_epoch")
        # Consume failure events only once per status interval; keep deferred
        # events for the next status sample.
        if any(value < old for value, old in zip(
                current, previous)):
            self.add_violation(
                "acquisition_continuity",
                f"cycle_counter_regressed:{previous}->{current}", sample)
            self.stats["_prev_cycle_counts"] = current
            self.stats["_prev_status_epoch"] = sample_epoch
            return
        delta_cycle = current[0] - prev_cycle
        delta_success = current[1] - prev_success
        delta_failed = current[2] - prev_failed
        if delta_cycle < delta_success + delta_failed:
            self.add_violation(
                "acquisition_continuity",
                f"cycle_counter_inconsistent:cycle={delta_cycle}:"
                f"success={delta_success}:failed={delta_failed}", sample)
        snapshot_failure = bool(
            isinstance(snapshot, Mapping) and snapshot.get("ok") and
            (snapshot.get("communication_outcome") != "success" or
             snapshot.get("essential_failures")))
        if delta_failed > 0:
            acquisition["between_sample_failed_cycles"] += delta_failed
            cause = _annotation_for_range(
                prev_epoch if isinstance(prev_epoch, (int, float)) else None,
                sample_epoch, self.ev.annotation_items)
            if interval_events or snapshot_failure:
                classification = "recorded_communication_failure"
                acquisition["classified_failed_cycles"] += delta_failed
            else:
                classification = "unexplained"
                acquisition["unexplained_failed_cycles"] += delta_failed
                self.add_violation(
                    "acquisition_continuity",
                    f"unexplained_failed_cycles_between_samples:"
                    f"{delta_failed}", sample)
            episode = {
                "previous_timestamp": (
                    _utc_iso(float(prev_epoch))
                    if isinstance(prev_epoch, (int, float)) else None),
                "current_timestamp": sample.get("timestamp"),
                "previous_cycle_count": prev_cycle,
                "current_cycle_count": current[0],
                "successful_delta": delta_success,
                "failed_delta": delta_failed,
                "cycle_delta": delta_cycle,
                "schema_counts": {
                    "cycle_count": current[0],
                    "successful_cycles": current[1],
                    "failed_cycles": current[2],
                },
                "event_evidence": interval_events[-20:],
                "snapshot_failure_evidence": snapshot_failure,
                "classification": (
                    f"external:{cause}" if cause else classification),
                "event_classification": classification,
            }
            if len(acquisition["episodes"]) < 100:
                acquisition["episodes"].append(episode)
            if classification != "unexplained" and not cause:
                self.ev.append_classified_event({
                    **episode, "owner": self.device_id,
                    "kind": "failed_acquisition_cycles"})
            unhealthy_record = {
                "timestamp": sample.get("timestamp"),
                "owner": self.device_id,
                "reasons": [
                    f"failed_acquisition_cycles_between_samples:"
                    f"{delta_failed}"],
                "classification": (
                    f"external:{cause}" if cause else "unexplained"),
            }
            self.ev.record_unhealthy(
                self, unhealthy_record, classified=bool(cause))
        elif interval_events:
            self.add_violation(
                "acquisition_continuity",
                f"failed_cycle_event_without_counter_increment:"
                f"{len(interval_events)}", sample)
        self.stats["_prev_cycle_counts"] = current
        self.stats["_prev_status_epoch"] = sample_epoch
        self.stats["_prev_status_generated"] = status_generated_epoch

    def _consume_snapshot_energy(self, snapshot: Mapping[str, Any],
                                 sample: Mapping[str, Any]) -> None:
        dual = snapshot.get("pcu_dual")
        if not isinstance(dual, Mapping) or dual.get("enabled") is not True:
            return
        energy = dual.get("energy")
        if not isinstance(energy, Mapping):
            return
        prev_map = self.stats["_snapshot_energy_prev"]
        tracking = self.stats["_snapshot_energy_tracking"]
        sample_epoch = sample.get("epoch") if isinstance(
            sample.get("epoch"), (int, float)) else None
        current_values: dict[str, float] = {}
        current_module_kinds: dict[str, dict[str, float]] = {}
        # `_owner_snapshot_summary` stores the validated pcu_dual energy as a
        # flat {"<module>:<kind>": value_wh} map; accept the nested raw shape
        # as well for resume/older evidence compatibility.
        flattened: list[tuple[str, str, float]] = []
        for key, item in energy.items():
            if isinstance(item, Mapping) and "value_wh" not in item:
                # Nested shape: module_key -> {kind: {"value_wh": ...}}
                module_key = str(key)
                for kind, nested_item in item.items():
                    if not isinstance(nested_item, Mapping):
                        continue
                    value = _numeric(nested_item.get("value_wh"))
                    if value is not None:
                        flattened.append(
                            (module_key, str(kind), float(value)))
            elif isinstance(item, Mapping):
                value = _numeric(item.get("value_wh"))
                if value is not None and ":" in str(key):
                    module_key, _, kind = str(key).partition(":")
                    flattened.append(
                        (module_key, kind, float(value)))
            else:
                value = _numeric(item)
                if value is not None and ":" in str(key):
                    module_key, _, kind = str(key).partition(":")
                    flattened.append(
                        (module_key, kind, float(value)))
        for module_key, kind, value in flattened:
            key = f"{module_key}:{kind}"
            if key not in prev_map and key not in current_values and \
                    len(prev_map) + len(current_values) >= 128:
                continue
            current_values[key] = value
            current_module_kinds.setdefault(str(module_key), {})[
                str(kind)] = value
            track = tracking.setdefault(key, {
                "initial_wh": value, "final_wh": value,
                "max_wh": value, "samples": 0})
            track["final_wh"] = value
            track["max_wh"] = max(float(track["max_wh"]), value)
            track["samples"] += 1
        previous_flat: dict[str, float] = {}
        for key, (value, _epoch) in prev_map.items():
            module_key, _, kind = str(key).partition(":")
            previous_flat[
                f"integrated_pcu_{module_key}_lv_{kind}_wh"] = float(value)
        current_flat: dict[str, float] = {}
        for key, value in current_values.items():
            module_key, _, kind = key.partition(":")
            current_flat[
                f"integrated_pcu_{module_key}_lv_{kind}_wh"] = float(value)
        for module_key, kinds in current_module_kinds.items():
            for kind, value in kinds.items():
                key = f"{module_key}:{kind}"
                previous = prev_map.get(key)
                if previous is not None and value < previous[0] - 1e-9:
                    record = {
                        "timestamp": sample.get("timestamp"),
                        "counter": f"pcu_dual:{key}",
                        "previous_wh": previous[0],
                        "current_wh": value,
                        "_previous_epoch": previous[1],
                    }
                    companion = None
                    if kind == "net":
                        companion = (
                            f"integrated_pcu_{module_key}_lv_net_wh")
                    self._add_energy_decrease(
                        record, sample,
                        counter_label=f"pcu_dual_counter_decreased:{key}",
                        allow_signed_net=(kind == "net"),
                        previous_counters=previous_flat,
                        current_counters=current_flat,
                        companion_name=companion,
                        previous_value=previous[0], current_value=value)
                elif previous is not None and kind == "net" and \
                        value > previous[0] + 1e-9:
                    record = {
                        "timestamp": sample.get("timestamp"),
                        "counter": f"pcu_dual:{key}",
                        "previous_wh": previous[0],
                        "current_wh": value,
                        "_previous_epoch": previous[1],
                    }
                    self._validate_signed_net_non_decrease(
                        f"integrated_pcu_{module_key}_lv_net_wh",
                        previous[0], value, previous_flat, current_flat,
                        record, sample,
                        counter_label=f"pcu_dual_counter_inconsistent:{key}")
                prev_map[key] = (
                    value, sample_epoch if sample_epoch is not None else 0.0)
        for missing_key in sorted(set(prev_map) - set(current_values)):
            self.add_violation(
                "energy_continuity",
                f"pcu_dual_counter_missing:{missing_key}", sample)

    def _consume_status_energy(self, status: Mapping[str, Any],
                               sample: Mapping[str, Any]) -> None:
        counters = status.get("energy_counters")
        if not isinstance(counters, Mapping):
            return
        self.stats["energy"]["samples"] += 1
        prev = self.stats["_status_counters_prev"]
        tracking = self.stats["_status_counter_tracking"]
        sample_epoch = sample.get("epoch") if isinstance(
            sample.get("epoch"), (int, float)) else None
        current_values: dict[str, float] = {}
        current_items: dict[str, Mapping[str, Any]] = {}
        for name, item in counters.items():
            if not isinstance(item, Mapping):
                continue
            value = _numeric(item.get("value_wh"))
            if value is None:
                continue
            name = str(name)
            if name not in self.stats["_status_counters_prev"] and \
                    name not in current_values and \
                    len(self.stats["_status_counters_prev"]) + \
                    len(current_values) >= 512:
                name = "__energy_counter_overflow__"
            current_values[name] = value
            current_items[name] = item
            track = tracking.setdefault(name, {
                "initial_wh": value, "final_wh": value,
                "max_wh": value, "samples": 0})
            track["final_wh"] = value
            track["max_wh"] = max(float(track["max_wh"]), value)
            track["samples"] += 1
        previous_values = {name: item[0] for name, item in prev.items()}
        for name, item in current_items.items():
            value = current_values[name]
            previous = prev.get(name)
            if previous is not None and value < previous[0] - 1e-9:
                record = {
                    "timestamp": sample.get("timestamp"),
                    "counter": name,
                    "previous_wh": previous[0],
                    "current_wh": value,
                    "_previous_epoch": previous[1],
                }
                self._add_energy_decrease(
                    record, sample,
                    counter_label=f"counter_decreased:{name}",
                    allow_signed_net=True,
                    previous_counters=previous_values,
                    current_counters=current_values,
                    companion_name=name,
                    previous_value=previous[0], current_value=value)
            elif previous is not None and \
                    _signed_net_companions(name) is not None and \
                    value > previous[0] + 1e-9:
                record = {
                    "timestamp": sample.get("timestamp"),
                    "counter": name,
                    "previous_wh": previous[0],
                    "current_wh": value,
                    "_previous_epoch": previous[1],
                }
                self._validate_signed_net_non_decrease(
                    name, previous[0], value, previous_values,
                    current_values, record, sample,
                    counter_label=f"counter_inconsistent:{name}")
            prev[name] = (
                value,
                sample_epoch if sample_epoch is not None else 0.0,
                item.get("last_sample_at"))
        for missing_counter in sorted(set(prev) - set(current_items)):
            self.add_violation(
                "energy_continuity",
                f"counter_missing:{missing_counter}", sample)

    def consume_resources(self, sample: Mapping[str, Any]) -> None:
        resources = sample.get("resources")
        owner_res = (
            resources.get("owners", {}).get(self.device_id)
            if isinstance(resources, Mapping) and
            isinstance(resources.get("owners"), Mapping) else None)
        if not isinstance(owner_res, Mapping):
            self.ev.monitoring_missing_total += 1
            self.ev.record_resource_missing({
                "timestamp": sample.get("timestamp"),
                "owner": self.device_id, "missing_paths": ["owner_resources"],
            })
            return
        sample_epoch = sample.get("epoch")
        warmup = float(self.ev.thresholds["rss_warmup_s"])
        warmup_ready = bool(
            isinstance(sample_epoch, (int, float)) and
            float(sample_epoch) >= self.ev.start_epoch + warmup)
        process = owner_res.get("process")
        if isinstance(process, Mapping):
            self.stats["_process_samples_count"] += 1
            owner_sample = (sample.get("owners", {}).get(self.device_id)
                            if isinstance(sample.get("owners"), Mapping)
                            else None)
            restart_count = None
            if isinstance(owner_sample, Mapping):
                status = owner_sample.get("status")
                if isinstance(status, Mapping):
                    restart_count = status.get("restart_count")
            item = {
                "epoch": sample_epoch,
                "restart_count": restart_count,
                **dict(process),
            }
            identity = (restart_count, item.get("pid"))
            segments = self.stats["_process_segments"]
            if not segments or segments[-1].identity != identity:
                if len(segments) < 63:
                    segments.append(_ProcessSegment(identity))
                elif segments[-1].overflow is not True:
                    segments.append(_ProcessSegment(
                        ("overflow",), overflow=True))
                else:
                    self.stats["_process_segments_over_cap"] = int(
                        self.stats.get("_process_segments_over_cap") or 0) + 1
            segments[-1].add(item, warmup_ready=warmup_ready)
        else:
            cause = _annotation_for(
                float(sample_epoch)
                if isinstance(sample_epoch, (int, float)) else None,
                self.ev.annotation_items)
            record = {
                "timestamp": sample.get("timestamp"),
                "owner": self.device_id,
                "classification": (
                    f"external:{cause}" if cause else "unexplained"),
            }
            if cause:
                self.stats["_process_missing_classified_count"] += 1
                if len(self.stats["_process_missing_classified"]) < 100:
                    self.stats["_process_missing_classified"].append(record)
            else:
                self.stats["_process_missing_unannotated_count"] += 1
                if len(self.stats["_process_missing_unannotated"]) < 100:
                    self.stats["_process_missing_unannotated"].append(record)
        sample_fs_paths: set[str] = set()
        for item in owner_res.get("filesystems") or ():
            if not isinstance(item, Mapping) or not item.get("path"):
                continue
            path = str(item["path"])
            sample_fs_paths.add(path)
            if isinstance(item.get("available_bytes"), (int, float)):
                available = int(item["available_bytes"])
            elif isinstance(item.get("free_bytes"), (int, float)):
                available = int(item["free_bytes"])
            else:
                available = 0
            total = int(item.get("total_bytes") or 0)
            if path not in self.stats["_fs"] and \
                    len(self.stats["_fs"]) >= 128:
                path = "__resource_path_overflow__"
            track = self.stats["_fs"].setdefault(path, {
                "minimum_available": available, "maximum_total": total,
                "seen": 0})
            track["minimum_available"] = min(
                int(track["minimum_available"]), available)
            track["maximum_total"] = max(int(track["maximum_total"]), total)
            track["seen"] += 1
        sample_db_paths: set[str] = set()
        for item in owner_res.get("databases") or ():
            if not isinstance(item, Mapping) or not item.get("path"):
                continue
            path = str(item["path"])
            sample_db_paths.add(path)
            size = int(item.get("bytes") or 0)
            wal = int(item.get("wal_bytes") or 0)
            if path not in self.stats["_db"] and \
                    len(self.stats["_db"]) >= 128:
                path = "__resource_path_overflow__"
            track = self.stats["_db"].setdefault(path, {
                "baseline": size, "max": size, "max_wal": wal, "seen": 0})
            track["max"] = max(int(track["max"]), size)
            track["max_wal"] = max(int(track["max_wal"]), wal)
            track["seen"] += 1
        missing_paths = (
            [path for path in self.stats["_expected_watch"]
             if path not in sample_fs_paths] +
            [path for path in self.stats["_expected_db"]
             if path not in sample_db_paths])
        if missing_paths:
            self.ev.monitoring_missing_total += 1
            self.ev.record_resource_missing({
                "timestamp": sample.get("timestamp"),
                "owner": self.device_id, "missing_paths": missing_paths,
            })

    def consume(self, sample: Mapping[str, Any], *, owner_entry: Any) -> None:
        self.stats["samples"] += 1
        sample_epoch = sample.get("epoch") if isinstance(
            sample.get("epoch"), (int, float)) else None
        self.stats["_sample_epoch"] = sample_epoch
        self.consume_resources(sample)
        if not isinstance(owner_entry, Mapping):
            self.add_violation("protocol", "owner_sample_missing", sample)
            return
        health = owner_entry.get("health")
        if isinstance(health, Mapping) and health.get("ok"):
            self.stats["health_samples"] += 1
            self.merge_violations(health, "health", sample)
            if _nonempty_text(health.get("service_version")):
                _bounded_set_add(self.stats["_seen_service_versions"],
                                 health["service_version"])
        else:
            self.stats["health_unavailable_samples"] += 1
        snapshot = owner_entry.get("snapshot")
        snapshot_ok = isinstance(snapshot, Mapping) and snapshot.get("ok")
        snapshot_failure = False
        snapshot_unhealthy_reasons: list[str] = []
        # Retained events are consumed before status so delta failure events
        # can be correlated with cumulative acquisition counters.
        events_summary = owner_entry.get("events")
        if isinstance(events_summary, Mapping) and events_summary.get("ok"):
            self._consume_events(events_summary, sample)
        elif isinstance(events_summary, Mapping):
            self._consume_events(events_summary, sample)
        else:
            self.add_violation("acquisition_continuity",
                               "events_missing", sample)
        if snapshot_ok:
            assert isinstance(snapshot, Mapping)
            self.stats["snapshot_samples"] += 1
            self.merge_violations(snapshot, "snapshot", sample)
            if _nonempty_text(snapshot.get("service_version")):
                _bounded_set_add(self.stats["_seen_service_versions"],
                                 snapshot["service_version"])
            for target_set, field in (
                    (self.stats["_seen_owner_ids"], "owner_id"),
                    (self.stats["_seen_catalogue_ids"], "catalogue_id"),
                    (self.stats["_seen_catalogue_versions"],
                     "catalogue_version"),
                    (self.stats["_seen_config_digests"], "config_digest")):
                if _nonempty_text(snapshot.get(field)):
                    _bounded_set_add(target_set, snapshot[field])
            if snapshot.get("overrun") is True:
                self.stats["overruns"] += 1
                self.ev.overrun_total += 1
            outcomes = snapshot.get("block_outcomes")
            if isinstance(outcomes, Mapping):
                for name, count in outcomes.items():
                    outcome_key = str(name)
                    if outcome_key not in self.stats["block_outcomes"] and \
                            len(self.stats["block_outcomes"]) >= 64:
                        outcome_key = "__outcome_overflow__"
                    self.stats["block_outcomes"][outcome_key] = (
                        self.stats["block_outcomes"].get(outcome_key, 0) +
                        int(count or 0))
            if snapshot.get("essential_failures"):
                self.stats["essential_failure_samples"] += 1
            if snapshot.get("missing_required_blocks"):
                self.stats["missing_required_block_samples"] += 1
            pcu = snapshot.get("pcu")
            if isinstance(pcu, Mapping) and pcu.get("present") is True:
                self.stats["pcu"]["samples"] += 1
                self.stats["pcu"]["withheld_blocks"] += int(
                    pcu.get("withheld_count") or 0)
                self.stats["pcu"]["verified_blocks"] += int(
                    pcu.get("verified_count") or 0)
                selected = pcu.get("selected_module")
                if _positive_int(selected):
                    if int(selected) not in self.stats["pcu"][
                            "selected_modules"]:
                        self.stats["pcu"]["selected_modules"].append(
                            int(selected))
                    serial = pcu.get("identity_serial_ascii")
                    if _nonempty_text(serial):
                        if int(selected) not in self.stats["_selected_serials"] \
                                and len(self.stats["_selected_serials"]) >= 64:
                            pass
                        else:
                            serials = self.stats[
                                "_selected_serials"].setdefault(
                                    int(selected), set())
                            if len(serials) < 16:
                                serials.add(str(serial).strip())
                reason = pcu.get("identity_reason")
                if isinstance(reason, str) and "conflict" in reason:
                    self.stats["pcu"]["identity_conflict_samples"] += 1
            dual = snapshot.get("pcu_dual")
            if isinstance(dual, Mapping) and dual.get("enabled") is True:
                modules = dual.get("modules")
                if isinstance(modules, Mapping):
                    for module_key, module in modules.items():
                        if not isinstance(module, Mapping):
                            continue
                        last_error = module.get("last_error")
                        if last_error and any(
                                token in str(last_error).lower() for token in
                                ("serial", "identity", "conflict")):
                            self.stats["pcu"]["dual_identity_errors"] += 1
                        module_id = module.get("module")
                        serial = module.get("serial_ascii")
                        if _positive_int(module_id) and \
                                _nonempty_text(serial) and \
                                module.get("fresh") is True:
                            if int(module_id) not in self.stats[
                                    "_selected_serials"] and \
                                    len(self.stats["_selected_serials"]) >= 64:
                                pass
                            else:
                                serials = self.stats[
                                    "_selected_serials"].setdefault(
                                        int(module_id), set())
                                if len(serials) < 16:
                                    serials.add(str(serial).strip())
                self._consume_snapshot_energy(snapshot, sample)
                self.stats["_dual_was_enabled"] = True
            elif isinstance(snapshot, Mapping) and \
                    self.stats["_dual_was_enabled"]:
                self.add_violation("energy_continuity",
                                   "pcu_dual_publication_disappeared", sample)
            sequence = snapshot.get("sequence")
            started_epoch = snapshot.get("cycle_started_epoch")
            completed_epoch = snapshot.get("cycle_completed_epoch")
            max_cycle_gap = float(self.ev.thresholds["max_cycle_gap_s"])
            if sample_epoch is not None and isinstance(
                    completed_epoch, (int, float)) and \
                    completed_epoch > sample_epoch + max(
                        5.0, float(self.ev.thresholds["max_collector_gap_s"])):
                self.add_violation(
                    "missing_timestamps",
                    "snapshot_cycle_completed_timestamp_in_future", sample)
            generated_epoch = snapshot.get("generated_epoch")
            if sample_epoch is not None and isinstance(
                    generated_epoch, (int, float)) and \
                    generated_epoch > sample_epoch + max(
                        5.0, float(self.ev.thresholds["max_collector_gap_s"])):
                self.add_violation(
                    "missing_timestamps",
                    "snapshot_generated_timestamp_in_future", sample)
            prev_snapshot = self.stats["_prev_snapshot"]
            if isinstance(sequence, int) and not isinstance(sequence, bool) \
                    and isinstance(started_epoch, (int, float)):
                if prev_snapshot is None:
                    self.stats["_prev_snapshot"] = {
                        "sequence": int(sequence),
                        "cycle_started_epoch": float(started_epoch),
                        "cycle_completed_epoch": completed_epoch,
                        "outcome": snapshot.get("communication_outcome"),
                        "started_at": snapshot.get("cycle_started_at"),
                    }
                else:
                    prev_seq = int(prev_snapshot["sequence"])
                    if int(sequence) < prev_seq:
                        self.add_violation(
                            "protocol",
                            f"snapshot_sequence_regressed:{prev_seq}->"
                            f"{sequence}", sample)
                    elif int(sequence) == prev_seq:
                        if completed_epoch != prev_snapshot.get(
                                "cycle_completed_epoch"):
                            self.add_violation(
                                "protocol",
                                "snapshot_sequence_reused_with_changed_cycle",
                                sample)
                    else:
                        delta_seq = int(sequence) - prev_seq
                        self.stats["new_cycles"] += delta_seq
                        self.ev.total_new_cycles += delta_seq
                        block_count = int(snapshot.get("block_count") or 0)
                        fresh_blocks = int(
                            snapshot.get("fresh_success_blocks") or 0)
                        self.stats["new_blocks"] += block_count
                        self.stats["new_measurements"] += fresh_blocks
                        self.ev.total_new_blocks += block_count
                        self.ev.total_new_measurements += fresh_blocks
                        prev_started = float(
                            prev_snapshot["cycle_started_epoch"])
                        dt_cycle = float(started_epoch) - prev_started
                        if dt_cycle < 0:
                            self.add_violation(
                                "missing_timestamps",
                                "snapshot_cycle_started_time_rollback", sample)
                        else:
                            poll_interval = None
                            scheduling = snapshot.get("scheduling")
                            if isinstance(scheduling, Mapping):
                                poll_interval = _numeric(
                                    scheduling.get("poll_interval_s"))
                            if poll_interval is not None and poll_interval > 0:
                                min_expected = max(
                                    1,
                                    int(math.floor(max(
                                        0.0, dt_cycle - max_cycle_gap
                                    ) / poll_interval + 1e-9)) + 1)
                                if delta_seq < min_expected:
                                    current_outcome = snapshot.get(
                                        "communication_outcome")
                                    previous_outcome = prev_snapshot.get(
                                        "outcome")
                                    classified = (
                                        "recorded_communication_failure"
                                        if (str(previous_outcome or "") !=
                                            "success" or
                                            str(current_outcome or "") !=
                                            "success")
                                        else "unexplained")
                                    estimated_gap = max(
                                        0.0,
                                        dt_cycle - max(0, delta_seq - 1) *
                                        poll_interval)
                                    gap = {
                                        "device_id": self.device_id,
                                        "owner": self.device_id,
                                        "source": "owner_snapshot",
                                        "previous_started_at":
                                            prev_snapshot.get("started_at"),
                                        "current_started_at":
                                            snapshot.get("cycle_started_at"),
                                        "previous_epoch": prev_started,
                                        "current_epoch": float(started_epoch),
                                        "gap_s": round(
                                            estimated_gap or dt_cycle, 3),
                                        "missing_cycles_estimated":
                                            min_expected - delta_seq,
                                        "previous_outcome": previous_outcome,
                                        "current_outcome": current_outcome,
                                        "classification": classified,
                                    }
                                    if classified == "unexplained":
                                        cause = _annotation_for_range(
                                            gap["previous_epoch"],
                                            gap["current_epoch"],
                                            self.ev.annotation_items)
                                        if cause:
                                            gap["classification"] = (
                                                f"external:{cause}")
                                    self._add_gap(gap)
                        self.stats["_prev_snapshot"] = {
                            "sequence": int(sequence),
                            "cycle_started_epoch": float(started_epoch),
                            "cycle_completed_epoch": completed_epoch,
                            "outcome": snapshot.get(
                                "communication_outcome"),
                            "started_at": snapshot.get("cycle_started_at"),
                        }
            else:
                self.add_violation(
                    "protocol",
                    "snapshot_sequence_or_cycle_started_missing", sample)
            outcome = snapshot.get("communication_outcome")
            if outcome != "success":
                snapshot_failure = True
                snapshot_unhealthy_reasons.append(
                    f"communication_outcome:{outcome}")
            essential_failures = snapshot.get("essential_failures")
            if isinstance(essential_failures, list) and essential_failures:
                snapshot_failure = True
                snapshot_unhealthy_reasons.append(
                    "essential_failures:" + ",".join(
                        str(item.get("name") if isinstance(item, Mapping)
                            else item)
                        for item in essential_failures))
            dual_summary = snapshot.get("pcu_dual")
            if isinstance(dual_summary, Mapping):
                if dual_summary.get("enabled") is True:
                    unhealthy_modules = dual_summary.get(
                        "unhealthy_modules")
                    if isinstance(unhealthy_modules, list) and \
                            unhealthy_modules:
                        snapshot_unhealthy_reasons.append(
                            "pcu_dual_not_fresh:" + ",".join(
                                str(item) for item in unhealthy_modules))
        else:
            self.stats["snapshot_unavailable_samples"] += 1
        status = owner_entry.get("status")
        status_ok = isinstance(status, Mapping) and status.get("ok")
        if status_ok:
            assert isinstance(status, Mapping)
            self.stats["status_samples"] += 1
            self.merge_violations(status, "status", sample)
            if _nonempty_text(status.get("service_version")):
                _bounded_set_add(self.stats["_seen_service_versions"],
                                 status["service_version"])
            restart_count = status.get("restart_count")
            if isinstance(restart_count, int) and not isinstance(
                    restart_count, bool):
                previous_restart_count = self.stats.get("_prev_restart_count")
                if previous_restart_count is not None and \
                        restart_count < previous_restart_count:
                    self.add_violation(
                        "protocol",
                        f"restart_count_regressed:{previous_restart_count}->"
                        f"{restart_count}", sample)
                elif previous_restart_count is not None and \
                        restart_count > previous_restart_count:
                    checkpoint = status.get("checkpoint_recovery")
                    restored = bool(
                        isinstance(checkpoint, Mapping) and
                        checkpoint.get("status") in (
                            "loaded_v2", "legacy_v1") and
                        checkpoint.get("severity") != "error")
                    event = {
                        "timestamp": sample.get("timestamp"),
                        "epoch": sample_epoch,
                        "previous_restart_count": previous_restart_count,
                        "restart_count": restart_count,
                        "checkpoint_recovery": (
                            dict(checkpoint)
                            if isinstance(checkpoint, Mapping) else None),
                        "checkpoint_restored": restored,
                    }
                    if len(self.stats["restarts"]) < 100:
                        self.stats["restarts"].append(event)
                    if not restored:
                        self.add_violation(
                            "energy_continuity",
                            f"owner_restart_checkpoint_not_restored:"
                            f"{previous_restart_count}->{restart_count}",
                            sample)
                self.stats["_prev_restart_count"] = restart_count
                self.stats["restart_count"] = restart_count
            summary_db_errors = status.get("summary_db_errors")
            if isinstance(summary_db_errors, int) and summary_db_errors > 0:
                self.ev.measurement_db_error_count += summary_db_errors
                err_record = {
                    "timestamp": sample.get("timestamp"),
                    "owner": self.device_id,
                    "error": "owner_summary_database_error",
                    "count": summary_db_errors,
                }
                if len(self.stats.get("db_errors", [])) < 500:
                    self.stats.setdefault("db_errors", []).append(err_record)
                self.ev.record_measurement_db_error(err_record)
            status_sequence = status.get("sequence")
            snapshot_sequence = (snapshot.get("sequence")
                                 if isinstance(snapshot, Mapping) else None)
            if isinstance(status_sequence, int) and \
                    isinstance(snapshot_sequence, int) and \
                    status_sequence < snapshot_sequence:
                self.add_violation(
                    "protocol",
                    f"status_sequence_behind_snapshot:{status_sequence}<"
                    f"{snapshot_sequence}", sample)
            if isinstance(snapshot, Mapping):
                status_generated = status.get("generated_epoch")
                snapshot_completed = snapshot.get("cycle_completed_epoch")
                if isinstance(status_generated, (int, float)) and \
                        isinstance(snapshot_completed, (int, float)) and \
                        status_generated < snapshot_completed - 0.001:
                    self.add_violation(
                        "protocol",
                        "status_generated_before_snapshot_completed", sample)
            checkpoint = status.get("checkpoint_recovery")
            if isinstance(checkpoint, Mapping) and (
                    checkpoint.get("severity") == "error" or
                    checkpoint.get("status") not in (
                        "absent", "loaded_v2", "legacy_v1")):
                self.stats["energy"]["checkpoint_errors"] += 1
            self._consume_status_energy(status, sample)
            self._consume_status_cycles(
                status, snapshot if snapshot_ok else None, sample)
        else:
            self.stats["status_unavailable_samples"] += 1
            if self.stats.get("_new_failure_events"):
                self.stats["_pending_failure_events"] = (
                    list(self.stats.get("_pending_failure_events") or []) +
                    list(self.stats["_new_failure_events"]))[-100:]
        ems_reasons: list[str] = []
        ems_entry = owner_entry.get("ems")
        if self.ems is not None:
            if isinstance(ems_entry, Mapping):
                ems_reasons = self.ems.consume(
                    ems_entry, sample, sample_epoch,
                    snapshot=snapshot if snapshot_ok else None,
                    status=status if status_ok else None)
            else:
                self.add_violation("ems_health", "ems_owner_entry_missing",
                                   sample)
        unhealthy_reasons = list(snapshot_unhealthy_reasons) + ems_reasons
        if unhealthy_reasons and (snapshot_ok or self.ems is not None):
            cause = _annotation_for(
                float(sample_epoch)
                if isinstance(sample_epoch, (int, float)) else None,
                self.ev.annotation_items)
            record = {
                "timestamp": sample.get("timestamp"),
                "owner": self.device_id,
                "reasons": unhealthy_reasons,
                "classification": (
                    f"external:{cause}" if cause else "unexplained"),
            }
            self.ev.record_unhealthy(self, record, classified=bool(cause))

    def finalize(self) -> dict[str, Any]:
        stats = self.stats
        max_cycle_gap = float(self.ev.thresholds["max_cycle_gap_s"])
        trailing_reference = self.ev.pre.get("planned_end_epoch")
        if not isinstance(trailing_reference, (int, float)):
            trailing_reference = self.ev.last_valid_epoch
        prev_snapshot = stats["_prev_snapshot"]
        if prev_snapshot is not None and trailing_reference is not None:
            previous_epoch = float(prev_snapshot["cycle_started_epoch"])
            trailing_gap = float(trailing_reference) - previous_epoch
            if trailing_gap > max_cycle_gap:
                outcome = prev_snapshot.get("outcome")
                classified = (
                    "recorded_communication_failure"
                    if str(outcome or "") != "success" else "unexplained")
                gap = {
                    "device_id": self.device_id,
                    "owner": self.device_id,
                    "source": "owner_snapshot",
                    "previous_started_at": prev_snapshot.get("started_at"),
                    "current_started_at": None,
                    "previous_epoch": previous_epoch,
                    "current_epoch": float(trailing_reference),
                    "gap_s": round(trailing_gap, 3),
                    "previous_outcome": outcome,
                    "current_outcome": "observation_end",
                    "classification": classified,
                    "trailing": True,
                }
                if classified == "unexplained":
                    cause = _annotation_for_range(
                        previous_epoch, float(trailing_reference),
                        self.ev.annotation_items)
                    if cause:
                        gap["classification"] = f"external:{cause}"
                self._add_gap(gap)
        for module_id, serials in stats["_selected_serials"].items():
            stats["pcu"]["identity_serials"][str(module_id)] = sorted(serials)
            if len(serials) > 1:
                stats["pcu"]["identity_changes"] += len(serials) - 1
                for extra_serial in sorted(serials)[1:]:
                    sample_for_violation = self.ev.last_sample or {}
                    self.add_violation(
                        "pcu_attribution",
                        f"pcu_serial_identity_changed:{module_id}:"
                        f"{extra_serial}", sample_for_violation)
        if len(stats["_seen_service_versions"]) > 1:
            self.ev.failures.append(
                f"owner_service_version_changed:{self.device_id}")
        if self.ems is not None:
            ems_versions = self.ems.stats.get("service_versions") or set()
            if len(ems_versions) > 1:
                self.ev.failures.append(
                    f"owner_ems_service_version_changed:{self.device_id}")
            for version in ems_versions:
                if self.ev.thresholds.get("require_managed_revision") and \
                        version != __version__:
                    self.ev.failures.append(
                        f"owner_ems_service_version_mismatch:"
                        f"{self.device_id}:{version}!={__version__}")
            for version in stats["_seen_service_versions"]:
                if self.ev.thresholds.get("require_managed_revision") and \
                        version != __version__:
                    pass
        for field, values in (
                ("owner_id", stats["_seen_owner_ids"]),
                ("catalogue_id", stats["_seen_catalogue_ids"]),
                ("catalogue_version", stats["_seen_catalogue_versions"]),
                ("config_digest", stats["_seen_config_digests"])):
            if len(values) > 1:
                self.ev.failures.append(
                    f"owner_configuration_changed:{self.device_id}:{field}")
        self.ev.all_service_versions.update(stats["_seen_service_versions"])
        stats["service_versions"] = sorted(stats["_seen_service_versions"])
        stats["owner_ids"] = sorted(stats["_seen_owner_ids"])
        stats["catalogue_ids"] = sorted(stats["_seen_catalogue_ids"])
        stats["catalogue_versions"] = sorted(
            stats["_seen_catalogue_versions"])
        stats["config_digests"] = sorted(stats["_seen_config_digests"])
        stats["energy"]["counters"] = stats["_status_counter_tracking"]
        stats["energy"]["snapshot_pcu_dual_counters"] = stats[
            "_snapshot_energy_tracking"]
        stats["unexplained_gap_count"] = stats["_unexplained_gap_count"]
        stats["classified_gaps"] = list(stats["_classified_gap_records"])
        stats["unhealthy_sample_count"] = stats["_unhealthy_sample_count"]
        stats.pop("_unhealthy_sample_count", None)
        stats["pcu"]["dual_identity_errors_detail_count"] = int(
            stats["violations"].get("pcu_attribution") or 0)
        if self.ems is not None:
            self.ems.finalize(stats)
            stats["ems"]["event_failure_events"] = []
        else:
            stats["ems"] = {
                "configured": False, "applicable": False,
                "reason": "no_ems_controller_configured",
            }
        for key in (
                "_prev_restart_count", "_prev_snapshot", "_dual_was_enabled",
                "_selected_serials", "_seen_owner_ids", "_seen_catalogue_ids",
                "_seen_catalogue_versions", "_seen_config_digests",
                "_seen_service_versions", "_seen_ems_service_versions",
                "_status_counters_prev", "_status_counter_tracking",
                "_snapshot_energy_prev", "_snapshot_energy_tracking",
                "_prev_cycle_counts", "_prev_status_epoch",
                "_prev_status_generated", "_sample_epoch",
                "_event_last_sequence", "_event_last_hash", "_event_count",
                "_event_chain_verified", "_event_sequence_gaps",
                "_new_failure_events", "_pending_failure_events",
                "_event_failure_events_total", "_classified_gap_records",
                "_gaps_total", "_unexplained_gap_count",
                "_process_segments", "_process_missing_classified",
                "_process_missing_unannotated",
                "_process_missing_classified_count",
                "_process_missing_unannotated_count",
                "_process_segments_over_cap", "_fs", "_db",
                "_expected_watch", "_expected_db", "_resource_summary",
                "_resource_failures"):
            stats.pop(key, None)
        return stats

    def finalize_resources(self) -> tuple[dict[str, Any], list[str]]:
        stats = self.stats
        # Resource state was popped in finalize(); preserve by capturing in
        # finalize_resources before finalize via evaluator call order. This
        # method is called before finalize and returns a summary plus failures.
        owner_failures: list[str] = []
        process_segments = stats["_process_segments"]
        process_samples_count = stats["_process_samples_count"]
        process_missing_unannotated = stats["_process_missing_unannotated"]
        process_missing_unannotated_count = stats[
            "_process_missing_unannotated_count"]
        process_missing_classified = stats["_process_missing_classified"]
        summary: dict[str, Any] = {
            "host_label": self.cfg.get("host_label"),
            "target_pid": self.cfg.get("pid"),
            "target_pid_file": self.cfg.get("pid_file"),
            "target_pid_source": (
                "pid_file" if self.cfg.get("pid_file") else
                "explicit" if isinstance(self.cfg.get("pid"), int) else None),
            "process_samples": process_samples_count,
            "process_segments_truncated": int(
                stats.get("_process_segments_over_cap") or 0),
            "process_missing_classified": process_missing_classified[:100],
            "process_missing_unannotated": process_missing_unannotated[:100],
        }
        pid_configured = bool(
            isinstance(self.cfg.get("pid"), int) or
            (isinstance(self.cfg.get("pid_file"), str) and
             bool(self.cfg.get("pid_file").strip())))
        if self.ev.thresholds.get("require_target_pid") and not pid_configured:
            self.ev.failures.append(
                f"target_pid_not_configured:{self.device_id}")
        if self.ev.thresholds.get("require_process_metrics"):
            if not process_samples_count and not process_missing_classified:
                self.ev.failures.append(
                    f"process_resource_metrics_missing:{self.device_id}")
            elif process_missing_unannotated_count:
                self.ev.failures.append(
                    f"process_resource_metrics_missing_for_samples:"
                    f"{self.device_id}:{process_missing_unannotated_count}")
            incomplete = 0
            for segment in process_segments:
                incomplete += (segment.full.total_count -
                               segment.full.complete_count)
            if incomplete:
                self.ev.failures.append(
                    f"process_resource_metrics_incomplete:"
                    f"{self.device_id}:{incomplete}")
        segment_summaries: list[dict[str, Any]] = []
        for segment_index, segment in enumerate(process_segments):
            chosen = (segment.after_warmup
                      if segment.after_warmup.total_count
                      else segment.full)
            warmup_excluded = (segment.full.total_count -
                               chosen.total_count)
            segment_summary = chosen.summary(
                segment.full.total_count, warmup_excluded)
            segment_summary["segment"] = segment_index
            segment_summary["pids"] = sorted(chosen.pids)
            if getattr(segment, "overflow", False):
                segment_summary["overflow_mixed_identities"] = True
            segment_summaries.append(segment_summary)
            suffix = "" if segment_index == 0 else f":segment{segment_index}"
            if chosen.complete_count and not getattr(segment, "overflow", False):
                if segment_summary["rss_growth_ratio"] > float(
                        self.ev.thresholds["max_rss_growth_ratio"]):
                    self.ev.failures.append(
                        f"rss_growth_exceeds_threshold:{self.device_id}"
                        f"{suffix}:{segment_summary['rss_growth_ratio']:.4f}>"
                        f"{self.ev.thresholds['max_rss_growth_ratio']}")
                if segment_summary["max_thread_growth"] > int(
                        self.ev.thresholds["max_thread_growth"]):
                    self.ev.failures.append(
                        f"thread_growth_exceeds_threshold:{self.device_id}"
                        f"{suffix}:{segment_summary['max_thread_growth']}>"
                        f"{self.ev.thresholds['max_thread_growth']}")
                if segment_summary["max_fd_growth"] > int(
                        self.ev.thresholds["max_fd_growth"]):
                    self.ev.failures.append(
                        f"fd_growth_exceeds_threshold:{self.device_id}"
                        f"{suffix}:{segment_summary['max_fd_growth']}>"
                        f"{self.ev.thresholds['max_fd_growth']}")
        if segment_summaries:
            summary["process"] = segment_summaries[0]
            summary["process_segments"] = segment_summaries
        filesystem_summary: dict[str, Any] = {}
        for path, track in sorted(stats["_fs"].items()):
            minimum_free = int(track["minimum_available"])
            maximum_total = int(track["maximum_total"])
            reserve = max(
                int(self.ev.thresholds["min_free_bytes"]),
                int(float(self.ev.thresholds["min_free_fraction"]) *
                    maximum_total))
            filesystem_summary[path] = {
                "minimum_available_bytes": minimum_free,
                "total_bytes": maximum_total,
                "required_reserve_bytes": reserve,
            }
            if minimum_free < reserve:
                self.ev.failures.append(
                    f"disk_reserve_below_required:{self.device_id}:{path}:"
                    f"{minimum_free}<{reserve}")
        for expected_path in stats["_expected_watch"]:
            if expected_path not in stats["_fs"] and not self.ev.owner_missing_has(
                    self.device_id, expected_path):
                self.ev.failures.append(
                    f"filesystem_metrics_missing:{self.device_id}:"
                    f"{expected_path}")
        summary["filesystems"] = filesystem_summary
        database_summary: dict[str, Any] = {}
        for path, track in sorted(stats["_db"].items()):
            baseline_size = int(track["baseline"])
            max_size = int(track["max"])
            growth_bytes = max(0, max_size - baseline_size)
            allowed_growth = max(
                int(float(self.ev.thresholds[
                    "max_database_growth_fraction"]) * baseline_size),
                int(self.ev.thresholds["max_database_growth_bytes"]))
            max_wal = int(track["max_wal"])
            database_summary[path] = {
                "baseline_bytes": baseline_size,
                "max_bytes": max_size,
                "growth_bytes": growth_bytes,
                "allowed_growth_bytes": allowed_growth,
                "max_wal_bytes": max_wal,
            }
            if growth_bytes > allowed_growth:
                self.ev.failures.append(
                    f"database_growth_exceeds_threshold:{self.device_id}:"
                    f"{path}:{growth_bytes}>{allowed_growth}")
            if max_wal > int(self.ev.thresholds["max_wal_bytes"]):
                self.ev.failures.append(
                    f"database_wal_exceeds_threshold:{self.device_id}:{path}:"
                    f"{max_wal}>{self.ev.thresholds['max_wal_bytes']}")
        for expected_database in stats["_expected_db"]:
            if expected_database not in stats["_db"] and not \
                    self.ev.owner_missing_has(self.device_id,
                                              expected_database):
                self.ev.failures.append(
                    f"database_metrics_missing:{self.device_id}:"
                    f"{expected_database}")
        summary["databases"] = database_summary
        return summary, owner_failures


class _ObservationStreamEvaluator:
    """Single-pass bounded-memory evaluator for persisted observation samples."""

    def __init__(self, pre: Mapping[str, Any], *,
                 thresholds: Mapping[str, Any],
                 annotation_items: Sequence[Mapping[str, Any]],
                 failures: list[str], directory: Path,
                 acceptance_eligible: bool,
                 write_summary: bool = False) -> None:
        self.pre = dict(pre)
        self.thresholds = thresholds
        self.annotation_items = list(annotation_items)
        self.failures = failures
        self.directory = directory
        self.acceptance_eligible = acceptance_eligible
        self.write_summary = write_summary
        self.architecture = str(
            pre.get("architecture", ARCHITECTURE_VIEWER_SQLITE))
        self.start_epoch = float(pre.get("start_epoch") or 0)
        self.malformed = 0
        self.sample_count = 0
        self.thresholds_mismatch_samples = 0
        self.first_epoch: float | None = None
        self.last_epoch: float | None = None
        self.last_valid_epoch: float | None = None
        self._previous_valid_epoch: float | None = None
        self.timestamps_monotonic = True
        self.collector_gap_count = 0
        self.collector_gaps: list[float] = []
        self.last_sample: Mapping[str, Any] | None = None
        self._empty_measurement = _empty_measurement_status()
        # Retention state is shared by both architectures.
        self.retention_failures_count = 0
        self.retention_age_failures_count = 0
        self.retention_failures: list[dict[str, Any]] = []
        self.retention_age_failures: list[dict[str, Any]] = []
        self.retention_observed_samples = 0
        self.retention_missing_samples = 0
        # Owner-mode accumulators.
        p95_threshold_ms = _numeric(thresholds.get("max_api_p95_ms"))
        if p95_threshold_ms is None:
            p95_threshold_ms = float(DEFAULT_THRESHOLDS["max_api_p95_ms"])
        self.api_p95_threshold_ms = float(p95_threshold_ms)
        self.endpoint_stats: dict[str, dict[str, Any]] = {}
        self.overall_latency = _QuantileTracker(
            threshold=self.api_p95_threshold_ms)
        self.total_requests = 0
        self.total_errors = 0
        self.total_5xx = 0
        self.unexplained_http_errors_count = 0
        self.unexplained_http_errors: list[dict[str, Any]] = []
        self.unexplained_5xx_count = 0
        self.unexplained_5xx: list[dict[str, Any]] = []
        self.write_requests = 0
        self.methods: set[str] = set()
        self.global_violations = _owner_violations()
        self.global_details: list[dict[str, Any]] = []
        self.all_gaps: list[dict[str, Any]] = []
        self.classified_gaps: list[dict[str, Any]] = []
        self.unexplained_gap_count = 0
        self.classified_events: list[dict[str, Any]] = []
        self.unhealthy_samples: list[dict[str, Any]] = []
        self.unhealthy_samples_count = 0
        self.classified_unhealthy_samples: list[dict[str, Any]] = []
        self.measurement_db_errors: list[dict[str, Any]] = []
        self.measurement_db_error_count = 0
        self.overrun_total = 0
        self.all_service_versions: set[str] = set()
        self.total_new_cycles = 0
        self.total_new_blocks = 0
        self.total_new_measurements = 0
        self.monitoring_missing_total = 0
        self.resource_missing: list[dict[str, Any]] = []
        self.missing_paths_seen: set[tuple[str, str]] = set()
        self.owner_states: dict[str, _OwnerStreamState] = {}
        # Optional Viewer probe.
        self.viewer_configured = isinstance(pre.get("viewer"), Mapping)
        self.viewer_available_samples = 0
        self.viewer_version_values: set[str] = set()
        self.viewer_outages: list[dict[str, Any]] = []
        self.viewer_current_outage: dict[str, Any] | None = None
        self.viewer_recovered_after_outage = False
        # Legacy viewer_sqlite mode accumulators.
        self.v_initialized = self.architecture == ARCHITECTURE_VIEWER_SQLITE
        if self.v_initialized:
            self.v_endpoint_stats: dict[str, dict[str, Any]] = {}
            self.v_overall_latency = _QuantileTracker(
                threshold=self.api_p95_threshold_ms)
            self.v_total_requests = 0
            self.v_total_errors = 0
            self.v_total_5xx = 0
            self.v_unexplained_errors_count = 0
            self.v_unexplained_errors: list[dict[str, Any]] = []
            self.v_unexplained_5xx_count = 0
            self.v_unexplained_5xx: list[dict[str, Any]] = []
            self.v_write_requests = 0
            self.v_methods: set[str] = set()
            self.v_versions: set[str] = set()
            self.v_revisions: set[str] = set()
            self.v_running_versions: set[str] = set()
            self.v_unhealthy_samples_count = 0
            self.v_unhealthy_samples: list[dict[str, Any]] = []
            self.v_enabled_devices: set[str] = set()
            self.v_new_cycles = 0
            self.v_new_blocks = 0
            self.v_new_measurements = 0
            self.v_decode_errors = 0
            self.v_storage_errors = 0
            self.v_overruns = 0
            self.v_violations: dict[str, int] = {}
            self.v_gap_count = 0
            self.v_unexplained_gap_count = 0
            self.v_gaps: list[dict[str, Any]] = []
            self.v_classified_gaps: list[dict[str, Any]] = []
            self.v_db_errors_count = 0
            self.v_db_errors: list[dict[str, Any]] = []
            self.v_latest_device_states: dict[str, dict[str, Any]] = {}
            self.v_latest_missing_raw = 0
            self.v_latest_missing_provenance = 0
            self.v_latest_empty_success = 0
            self.v_process_segments: list[_ProcessSegment] = []
            self.v_process_present_count = 0
            self.v_fs: dict[str, dict[str, int]] = {}
            self.v_db: dict[str, dict[str, int]] = {}
            self.v_monitoring_missing_count = 0
            self.v_monitoring_missing: list[dict[str, Any]] = []
        if self.architecture == ARCHITECTURE_OWNER_SNAPSHOTS:
            owner_configs = [
                dict(item) for item in (pre.get("owners") or [])
                if isinstance(item, Mapping) and item.get("device_id")
            ]
            if not owner_configs:
                failures.append("owner_configuration_missing")
            for cfg in owner_configs:
                self.owner_states[str(cfg.get("device_id"))] = (
                    _OwnerStreamState(self, cfg))

    # ---- global helpers -------------------------------------------------
    def add_violation(self, owner_state: _OwnerStreamState, kind: str,
                      detail: str | None,
                      sample: Mapping[str, Any]) -> None:
        owner_state.add_violation(kind, detail, sample)

    def add_gap(self, gap: dict[str, Any], owner_state: Any = None) -> None:
        if len(self.all_gaps) < 1000:
            self.all_gaps.append(gap)
        if gap.get("classification") == "unexplained":
            self.unexplained_gap_count += 1
        else:
            if len(self.classified_gaps) < 1000:
                self.classified_gaps.append(gap)

    def append_classified_event(self, record: dict[str, Any]) -> None:
        if len(self.classified_events) < 500:
            self.classified_events.append(record)

    def record_measurement_db_error(self, record: dict[str, Any]) -> None:
        if len(self.measurement_db_errors) < 500:
            self.measurement_db_errors.append(record)

    def record_resource_missing(self, record: dict[str, Any]) -> None:
        if len(self.resource_missing) < 100:
            self.resource_missing.append(record)
        owner = record.get("owner")
        for path in record.get("missing_paths") or []:
            self.missing_paths_seen.add((str(owner), str(path)))

    def owner_missing_has(self, device_id: str, path: str) -> bool:
        return (device_id, path) in self.missing_paths_seen

    def record_unhealthy(self, owner_state: _OwnerStreamState,
                         record: dict[str, Any], *, classified: bool) -> None:
        if classified:
            if len(owner_state.stats["classified_unhealthy_samples"]) < 500:
                owner_state.stats["classified_unhealthy_samples"].append(record)
            if len(self.classified_unhealthy_samples) < 500:
                self.classified_unhealthy_samples.append(record)
        else:
            owner_state.stats["_unhealthy_sample_count"] += 1
            if len(owner_state.stats["unhealthy_samples"]) < 500:
                owner_state.stats["unhealthy_samples"].append(record)
            self.unhealthy_samples_count += 1
            if len(self.unhealthy_samples) < 500:
                self.unhealthy_samples.append(record)

    def _consume_retention(self, sample: Mapping[str, Any]) -> None:
        resources = sample.get("resources")
        retention = (resources.get("retention")
                     if isinstance(resources, Mapping) else None)
        retention_state_configured = bool(self.pre.get("retention_state"))
        if retention_state_configured and not (
                isinstance(retention, Mapping) and retention.get("exists")):
            self.retention_missing_samples += 1
        if isinstance(retention, Mapping) and retention.get("exists"):
            self.retention_observed_samples += 1
            if retention.get("error") or retention.get("last_error") or \
                    retention.get("backlog") is True or \
                    int(retention.get("consecutive_failures") or 0) > 0:
                self.retention_failures_count += 1
                if len(self.retention_failures) < 100:
                    self.retention_failures.append({
                        "timestamp": sample.get("timestamp"),
                        "state": dict(retention),
                    })
            else:
                age_limit = self.thresholds.get("max_retention_success_age_s")
                if age_limit is not None:
                    success_epoch = _parse_iso(retention.get("last_success_at"))
                    sample_epoch = sample.get("epoch")
                    if success_epoch is None or not isinstance(
                            sample_epoch, (int, float)) or \
                            float(sample_epoch) - success_epoch > float(
                                age_limit):
                        self.retention_age_failures_count += 1
                        if len(self.retention_age_failures) < 100:
                            self.retention_age_failures.append({
                                "timestamp": sample.get("timestamp"),
                                "last_success_at": retention.get(
                                    "last_success_at"),
                                "max_age_s": float(age_limit),
                            })

    def _consume_viewer_probe(self, sample: Mapping[str, Any]) -> None:
        if not self.viewer_configured:
            return
        probe = sample.get("viewer")
        ok = isinstance(probe, Mapping) and probe.get("available") is True
        if ok:
            self.viewer_available_samples += 1
            if isinstance(probe.get("version"), str) and \
                    probe["version"].strip():
                self.viewer_version_values.add(probe["version"])
            if self.viewer_current_outage is not None:
                if len(self.viewer_outages) < 100:
                    self.viewer_outages.append(self.viewer_current_outage)
                self.viewer_current_outage = None
                self.viewer_recovered_after_outage = True
        else:
            if self.viewer_current_outage is None:
                self.viewer_current_outage = {
                    "start": sample.get("timestamp"),
                    "start_epoch": sample.get("epoch"),
                    "end": sample.get("timestamp"),
                    "end_epoch": sample.get("epoch"),
                    "samples": 0,
                    "last_error": (
                        probe.get("error")
                        if isinstance(probe, Mapping) else None),
                }
            self.viewer_current_outage["samples"] += 1
            self.viewer_current_outage["end"] = sample.get("timestamp")
            self.viewer_current_outage["end_epoch"] = sample.get("epoch")

    def _consume_owner_http(self, sample: Mapping[str, Any]) -> None:
        epoch = sample.get("epoch")
        sample_cause = _annotation_for(
            float(epoch) if isinstance(epoch, (int, float)) else None,
            self.annotation_items)
        for error_text in sample.get("errors") or ():
            self.total_errors += 1
            record = {
                "timestamp": sample.get("timestamp"), "path": "collector",
                "status": None, "error": str(error_text),
                "classification": (
                    f"external:{sample_cause}" if sample_cause
                    else "unexplained"),
            }
            if sample_cause is None:
                self.unexplained_http_errors_count += 1
                if len(self.unexplained_http_errors) < 500:
                    self.unexplained_http_errors.append(record)
        http = sample.get("http") if isinstance(sample.get("http"), Mapping) \
            else {}
        self.write_requests += int(http.get("write_requests") or 0)
        for method in http.get("methods") or ():
            self.methods.add(str(method))
        viewer_probe = sample.get("viewer")
        if isinstance(viewer_probe, Mapping) and viewer_probe.get("method"):
            self.methods.add(str(viewer_probe.get("method")))
            if viewer_probe.get("write_request") is True:
                self.write_requests += 1
        requests = http.get("requests") if isinstance(
            http.get("requests"), Mapping) else {}
        request_errors_this_sample = 0
        for path, item in requests.items():
            if not isinstance(item, Mapping):
                continue
            stat_key = str(path)
            if stat_key not in self.endpoint_stats and \
                    len(self.endpoint_stats) >= 64:
                stat_key = "__endpoint_overflow__"
            stats = self.endpoint_stats.setdefault(stat_key, {
                "count": 0, "ok": 0, "errors": 0, "server_errors": 0,
                "latency": _QuantileTracker(), "max_response_bytes": 0,
            })
            stats["count"] += 1
            self.total_requests += 1
            latency = _numeric(item.get("latency_ms"))
            if latency is not None:
                stats["latency"].add(latency)
                self.overall_latency.add(latency)
            stats["max_response_bytes"] = max(
                stats["max_response_bytes"],
                int(item.get("response_bytes") or 0))
            status = item.get("status")
            server_error = isinstance(status, int) and status >= 500
            if server_error:
                stats["server_errors"] += 1
                self.total_5xx += 1
            if item.get("ok"):
                stats["ok"] += 1
            else:
                stats["errors"] += 1
                request_errors_this_sample += 1
                self.total_errors += 1
                record = {
                    "timestamp": sample.get("timestamp"), "path": str(path),
                    "status": status, "error": item.get("error"),
                    "classification": (
                        f"external:{sample_cause}" if sample_cause
                        else "unexplained"),
                }
                if sample_cause is None:
                    self.unexplained_http_errors_count += 1
                    if len(self.unexplained_http_errors) < 500:
                        self.unexplained_http_errors.append(record)
                    if server_error:
                        self.unexplained_5xx_count += 1
                        if len(self.unexplained_5xx) < 500:
                            self.unexplained_5xx.append(record)
        collector_failures = max(
            0, int(http.get("errors") or 0) - request_errors_this_sample -
            len(sample.get("errors") or []))
        for _index in range(collector_failures):
            self.total_errors += 1
            record = {
                "timestamp": sample.get("timestamp"), "path": "collector",
                "status": None, "error": "collector_error_count",
                "classification": (
                    f"external:{sample_cause}" if sample_cause
                    else "unexplained"),
            }
            if sample_cause is None:
                self.unexplained_http_errors_count += 1
                if len(self.unexplained_http_errors) < 500:
                    self.unexplained_http_errors.append(record)

    # ---- legacy viewer accumulator --------------------------------------
    def _consume_viewer(self, sample: Mapping[str, Any]) -> None:
        epoch = sample.get("epoch")
        sample_epoch = float(epoch) if isinstance(epoch, (int, float)) else None
        sample_cause = _annotation_for(sample_epoch, self.annotation_items)
        http = sample.get("http") if isinstance(sample.get("http"), Mapping) \
            else {}
        self.v_write_requests += int(http.get("write_requests") or 0)
        for method in http.get("methods") or ():
            self.v_methods.add(str(method))
        for error_text in sample.get("errors") or ():
            self.v_total_errors += 1
            record = {
                "timestamp": sample.get("timestamp"), "path": "collector",
                "status": None, "error": str(error_text),
                "classification": (
                    f"external:{sample_cause}" if sample_cause
                    else "unexplained"),
            }
            if sample_cause is None:
                self.v_unexplained_errors_count += 1
                if len(self.v_unexplained_errors) < 500:
                    self.v_unexplained_errors.append(record)
        requests = http.get("requests") if isinstance(
            http.get("requests"), Mapping) else {}
        request_errors_this_sample = 0
        for path, item in requests.items():
            if not isinstance(item, Mapping):
                continue
            stat_key = str(path)
            if stat_key not in self.v_endpoint_stats and \
                    len(self.v_endpoint_stats) >= 64:
                stat_key = "__endpoint_overflow__"
            stats = self.v_endpoint_stats.setdefault(stat_key, {
                "count": 0, "ok": 0, "errors": 0, "server_errors": 0,
                "latency": _QuantileTracker(), "max_response_bytes": 0,
            })
            stats["count"] += 1
            self.v_total_requests += 1
            latency = _numeric(item.get("latency_ms"))
            if latency is not None:
                stats["latency"].add(latency)
                self.v_overall_latency.add(latency)
            stats["max_response_bytes"] = max(
                stats["max_response_bytes"],
                int(item.get("response_bytes") or 0))
            status = item.get("status")
            server_error = isinstance(status, int) and status >= 500
            if server_error:
                stats["server_errors"] += 1
                self.v_total_5xx += 1
            if item.get("ok"):
                stats["ok"] += 1
            else:
                stats["errors"] += 1
                request_errors_this_sample += 1
                self.v_total_errors += 1
                record = {
                    "timestamp": sample.get("timestamp"), "path": path,
                    "status": status, "error": item.get("error"),
                    "classification": (
                        f"external:{sample_cause}" if sample_cause
                        else "unexplained"),
                }
                if sample_cause is None:
                    self.v_unexplained_errors_count += 1
                    if len(self.v_unexplained_errors) < 500:
                        self.v_unexplained_errors.append(record)
                    if server_error:
                        self.v_unexplained_5xx_count += 1
                        if len(self.v_unexplained_5xx) < 500:
                            self.v_unexplained_5xx.append(record)
            data = item.get("data")
            if isinstance(data, Mapping):
                if path == "/api/v1/version" and isinstance(
                        data.get("version"), str):
                    _bounded_set_add(self.v_versions, data["version"])
                if path == "/api/v1/application":
                    if isinstance(data.get("running_revision"), str) and \
                            data["running_revision"]:
                        _bounded_set_add(self.v_revisions, data["running_revision"])
                    if isinstance(data.get("running_version"), str) and \
                            data["running_version"]:
                        _bounded_set_add(self.v_running_versions, data["running_version"])
            if isinstance(path, str) and path.endswith("/latest") and \
                    isinstance(data, Mapping):
                self.v_latest_missing_raw += int(
                    data.get("measurement_missing_raw") or 0)
                self.v_latest_missing_provenance += int(
                    data.get("measurement_missing_provenance") or 0)
                self.v_latest_empty_success += int(
                    data.get("successful_cycle_without_measurements") or 0)
        collector_failures = max(
            0, int(http.get("errors") or 0) - request_errors_this_sample -
            len(sample.get("errors") or []))
        for _index in range(collector_failures):
            self.v_total_errors += 1
            record = {
                "timestamp": sample.get("timestamp"), "path": "collector",
                "status": None, "error": "collector_error_count",
                "classification": (
                    f"external:{sample_cause}" if sample_cause
                    else "unexplained"),
            }
            if sample_cause is None:
                self.v_unexplained_errors_count += 1
                if len(self.v_unexplained_errors) < 500:
                    self.v_unexplained_errors.append(record)
        devices = sample.get("devices")
        if isinstance(devices, list):
            for item in devices:
                if isinstance(item, Mapping) and item.get("enabled") and \
                        item.get("id"):
                    _bounded_set_add(
                        self.v_enabled_devices, item["id"], 128)
            bad = [item for item in devices
                   if isinstance(item, Mapping) and _unhealthy_device(item)]
            if bad:
                cause = _annotation_for(sample_epoch, self.annotation_items)
                if cause is None:
                    self.v_unhealthy_samples_count += 1
                    if len(self.v_unhealthy_samples) < 500:
                        self.v_unhealthy_samples.append({
                            "timestamp": sample.get("timestamp"),
                            "devices": [item.get("id") for item in bad],
                        })
        sample_measurement = sample.get("measurement")
        if isinstance(sample_measurement, Mapping):
            for field in (
                    "new_cycles", "new_blocks", "new_measurements",
                    "decode_errors", "storage_errors", "overruns"):
                setattr(self, f"v_{field}", getattr(self, f"v_{field}") +
                        int(sample_measurement.get(field) or 0))
            for name, value in (
                    sample_measurement.get("violations") or {}).items():
                self.v_violations[name] = (
                    self.v_violations.get(name, 0) + int(value or 0))
            for gap in sample_measurement.get("gaps") or ():
                gap = dict(gap)
                if gap.get("classification") == "unexplained":
                    cause = _annotation_for_range(
                        gap.get("previous_epoch"),
                        gap.get("current_epoch"), self.annotation_items)
                    if cause:
                        gap["classification"] = f"external:{cause}"
                self.v_gap_count += 1
                if len(self.v_gaps) < 1000:
                    self.v_gaps.append(gap)
                if gap.get("classification") == "unexplained":
                    self.v_unexplained_gap_count += 1
                else:
                    if len(self.v_classified_gaps) < 1000:
                        self.v_classified_gaps.append(gap)
            for error in sample_measurement.get("db_errors") or ():
                cause = _annotation_for(sample_epoch, self.annotation_items)
                record = dict(error)
                record["timestamp"] = sample.get("timestamp")
                record["classification"] = (
                    f"external:{cause}" if cause else "unexplained")
                if cause is None:
                    self.v_db_errors_count += 1
                    if len(self.v_db_errors) < 500:
                        self.v_db_errors.append(record)
            databases = sample_measurement.get("databases")
            if isinstance(databases, Mapping):
                for report in databases.values():
                    if not isinstance(report, Mapping):
                        continue
                    cursor = report.get("cursor")
                    devices_state = (cursor.get("devices")
                                     if isinstance(cursor, Mapping) else None)
                    if not isinstance(devices_state, Mapping):
                        continue
                    for device_id, state in devices_state.items():
                        if isinstance(state, Mapping) and isinstance(
                                state.get("started_epoch"), (int, float)):
                            if str(device_id) in self.v_latest_device_states or \
                                    len(self.v_latest_device_states) < 128:
                                self.v_latest_device_states[str(device_id)] = (
                                    dict(state))
        resources = sample.get("resources")
        if not isinstance(resources, Mapping):
            resources = {}
        process = resources.get("process")
        if isinstance(process, Mapping):
            self.v_process_present_count += 1
            self.v_initialized = self.v_initialized
            segments = self.v_process_segments
            warmup = float(self.thresholds["rss_warmup_s"])
            warmup_ready = bool(
                sample_epoch is not None and
                sample_epoch >= self.start_epoch + warmup)
            if not segments:
                segments.append(_ProcessSegment(None))
            item = {"epoch": sample.get("epoch"), **dict(process)}
            segments[0].add(item, warmup_ready=warmup_ready)
        sample_fs_paths: set[str] = set()
        for item in resources.get("filesystems") or ():
            if isinstance(item, Mapping) and item.get("path"):
                path = str(item["path"])
                sample_fs_paths.add(path)
                if isinstance(item.get("available_bytes"), (int, float)):
                    available = int(item["available_bytes"])
                elif isinstance(item.get("free_bytes"), (int, float)):
                    available = int(item["free_bytes"])
                else:
                    available = 0
                total = int(item.get("total_bytes") or 0)
                if path not in self.v_fs and len(self.v_fs) >= 128:
                    path = "__resource_path_overflow__"
                track = self.v_fs.setdefault(path, {
                    "minimum_available": available, "maximum_total": total})
                track["minimum_available"] = min(
                    int(track["minimum_available"]), available)
                track["maximum_total"] = max(
                    int(track["maximum_total"]), total)
        sample_db_paths: set[str] = set()
        for item in resources.get("databases") or ():
            if isinstance(item, Mapping) and item.get("path"):
                path = str(item["path"])
                sample_db_paths.add(path)
                size = int(item.get("bytes") or 0)
                wal = int(item.get("wal_bytes") or 0)
                if path not in self.v_db and len(self.v_db) >= 128:
                    path = "__resource_path_overflow__"
                track = self.v_db.setdefault(path, {
                    "baseline": size, "max": size, "max_wal": wal})
                track["max"] = max(int(track["max"]), size)
                track["max_wal"] = max(int(track["max_wal"]), wal)
        expected_watch = [str(path) for path in self.pre.get("watch_paths") or []]
        expected_db = [str(path) for path in self.pre.get("databases") or []]
        missing_paths = (
            [path for path in expected_watch
             if path not in sample_fs_paths] +
            [path for path in expected_db
             if path not in sample_db_paths])
        if missing_paths:
            self.v_monitoring_missing_count += 1
            if len(self.v_monitoring_missing) < 100:
                self.v_monitoring_missing.append({
                    "timestamp": sample.get("timestamp"),
                    "missing_paths": missing_paths,
                })

    # ---- consume / finish ------------------------------------------------
    def consume(self, sample: Mapping[str, Any]) -> None:
        self.last_sample = sample
        self.sample_count += 1
        if sample.get("thresholds_sha256") not in (
                None, self.pre.get("thresholds_sha256")):
            self.thresholds_mismatch_samples += 1
        epoch = sample.get("epoch")
        if isinstance(epoch, (int, float)) and not isinstance(epoch, bool):
            value = float(epoch)
            if self._previous_valid_epoch is not None and \
                    value <= self._previous_valid_epoch:
                self.timestamps_monotonic = False
            if self._previous_valid_epoch is not None:
                gap = value - self._previous_valid_epoch
                if gap > float(self.thresholds["max_collector_gap_s"]):
                    self.collector_gap_count += 1
                    if len(self.collector_gaps) < 100:
                        self.collector_gaps.append(round(gap, 3))
            self._previous_valid_epoch = value
            self.last_valid_epoch = value
            if self.first_epoch is None:
                self.first_epoch = value
            self.last_epoch = value
        if self.architecture == ARCHITECTURE_OWNER_SNAPSHOTS:
            self._consume_owner_http(sample)
            owners_sample = sample.get("owners")
            for device_id, state in self.owner_states.items():
                entry = (owners_sample.get(device_id)
                         if isinstance(owners_sample, Mapping) else None)
                state.consume(sample, owner_entry=entry)
            self._consume_retention(sample)
            self._consume_viewer_probe(sample)
        else:
            self._consume_viewer(sample)
            self._consume_retention(sample)

    def _base_summary(self) -> dict[str, Any]:
        planned_end = self.pre.get("planned_end_epoch")
        observed_seconds = 0.0
        if self.first_epoch is not None and self.last_epoch is not None:
            observed_seconds = self.last_epoch - self.first_epoch
        if isinstance(planned_end, (int, float)):
            tolerance = max(
                float(self.pre.get("interval_seconds") or 1.0) * 2.0, 1.0)
            if self.last_epoch is None or \
                    float(planned_end) - self.last_epoch > tolerance:
                self.failures.append("observation_ended_early")
            if self.first_epoch is not None and \
                    self.first_epoch - float(self.pre.get("start_epoch") or 0) \
                    > tolerance:
                self.failures.append("observation_started_late")
        if self.collector_gap_count:
            self.failures.append(
                f"collector_gap_exceeds_threshold:"
                f"{self.collector_gap_count}")
        summary: dict[str, Any] = {
            "contract": SUMMARY_CONTRACT,
            "run_id": self.pre.get("run_id"),
            "profile": self.pre.get("profile"),
            "acceptance_eligible": self.acceptance_eligible,
            "started_at": self.pre.get("started_at"),
            "planned_end_at": self.pre.get("planned_end_at"),
            "duration_seconds": self.pre.get("duration_seconds"),
            "interval_seconds": self.pre.get("interval_seconds"),
            "base_url": self.pre.get("base_url"),
            "architecture": self.architecture,
            "thresholds": self.thresholds,
            "thresholds_sha256": self.pre.get("thresholds_sha256"),
            "annotations": self.annotation_items,
            "ok": False,
            "failures": self.failures,
            "evidence": {
                "samples": self.sample_count,
                "malformed_sample_lines": self.malformed,
                "pre_registration_file": str(
                    self.directory / "pre-registration.json"),
                "samples_file": str(self.directory / "samples.jsonl"),
            },
            "observation": {
                "samples": self.sample_count,
                "observed_seconds": round(observed_seconds, 3),
                "first_timestamp": (
                    _utc_iso(self.first_epoch)
                    if self.first_epoch is not None else None),
                "last_timestamp": (
                    _utc_iso(self.last_epoch)
                    if self.last_epoch is not None else None),
                "collector_gaps": self.collector_gaps[:100],
            },
            "http": {},
            "resources": {},
            "measurement": _empty_measurement_status(),
            "recovery": {},
            "read_only_boundary": {},
        }
        return summary

    def _recovery_summary(self, summary: dict[str, Any]) -> None:
        recovery_start = recovery_end = None
        for label in ("recovery-start", "recovery-end"):
            candidate = self.directory / f"{label}.json"
            if candidate.is_file():
                try:
                    value = json.loads(candidate.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    value = {"ok": False, "errors": [f"{label}_unreadable"]}
                if label == "recovery-start":
                    recovery_start = value
                else:
                    recovery_end = value
        owner_configs = [
            dict(item) for item in (self.pre.get("owners") or [])
            if isinstance(item, Mapping) and item.get("device_id")
        ]
        if self.architecture == ARCHITECTURE_OWNER_SNAPSHOTS:
            owner_checkpoints = [
                {"device_id": cfg.get("device_id"),
                 "path": cfg.get("checkpoint_path")}
                for cfg in owner_configs if cfg.get("checkpoint_path")
            ]
            recovery_configured = bool(
                self.pre.get("databases") or self.pre.get("backup_manifest") or
                owner_checkpoints)
            summary["recovery"] = {
                "configured": recovery_configured,
                "required": bool(self.pre.get("validate_recovery")),
                "start": recovery_start,
                "end": recovery_end,
                "owner_databases": {
                    str(cfg.get("device_id")): list(cfg.get("databases") or [])
                    for cfg in owner_configs
                },
                "owner_checkpoints": owner_checkpoints,
            }
            if self.thresholds.get("require_recovery_validation"):
                missing_recovery_inputs = [
                    str(cfg.get("device_id")) for cfg in owner_configs
                    if not cfg.get("databases") or not cfg.get("checkpoint_path")
                ]
                if not self.pre.get("validate_recovery") or \
                        not recovery_configured or missing_recovery_inputs:
                    self.failures.append("recovery_validation_not_configured")
                for missing_device in missing_recovery_inputs:
                    self.failures.append(
                        f"owner_recovery_inputs_missing:{missing_device}")
            check_configured = recovery_configured
        else:
            summary["recovery"] = {
                "configured": bool(
                    self.pre.get("databases") or
                    self.pre.get("backup_manifest")),
                "required": bool(self.pre.get("validate_recovery")),
                "start": recovery_start,
                "end": recovery_end,
            }
            if self.thresholds.get("require_recovery_validation") and (
                    not self.pre.get("validate_recovery") or
                    not (self.pre.get("databases") or
                         self.pre.get("backup_manifest"))):
                self.failures.append("recovery_validation_not_configured")
            check_configured = bool(
                self.pre.get("databases") or self.pre.get("backup_manifest"))
        if self.pre.get("profile") == "7d" and \
                self.thresholds.get("require_backup_manifest_for_7d") and \
                not self.pre.get("backup_manifest"):
            self.failures.append(
                "backup_manifest_required_for_7d_acceptance")
        if self.pre.get("validate_recovery") and check_configured:
            if not isinstance(recovery_start, Mapping) or \
                    recovery_start.get("ok") is not True:
                self.failures.append("recovery_start_validation_failed")
            if not isinstance(recovery_end, Mapping) or \
                    recovery_end.get("ok") is not True:
                self.failures.append("recovery_end_validation_failed")

    def _finish_owner(self, summary: dict[str, Any]) -> None:
        endpoint_summary: dict[str, Any] = {}
        for path, stats in sorted(self.endpoint_stats.items()):
            latency = stats["latency"]
            endpoint_summary[path] = {
                "count": stats["count"], "ok": stats["ok"],
                "errors": stats["errors"],
                "server_errors": stats["server_errors"],
                "p50_ms": latency.percentile(0.50),
                "p95_ms": latency.percentile(0.95),
                "p99_ms": latency.percentile(0.99),
                "p50_ms_approximate": latency.approximate,
                "p95_ms_approximate": latency.approximate,
                "p99_ms_approximate": latency.approximate,
                "percentiles_approximate": latency.approximate,
                "percentile_method": latency.percentile_method,
                "max_ms": (round(float(latency.maximum), 3)
                           if latency.maximum is not None else None),
                "max_response_bytes": stats["max_response_bytes"],
            }
        overall_p95 = self.overall_latency.percentile(0.95)
        overall_max = (round(float(self.overall_latency.maximum), 3)
                       if self.overall_latency.maximum is not None else None)
        overall_p95_within = self.overall_latency.p95_within_threshold()
        overall_approx = self.overall_latency.approximate
        if self.total_requests == 0:
            self.failures.append("no_http_requests_observed")
        if overall_p95_within is False:
            self.failures.append(
                "api_p95_latency_exceeds_threshold:"
                f"count_at_or_below_threshold="
                f"{self.overall_latency.count_at_or_below_threshold}:"
                f"total={self.overall_latency.count}:"
                f"threshold_ms={self.overall_latency.threshold}:"
                f"approx_p95_ms={overall_p95}")
        if overall_max is not None and \
                overall_max > float(self.thresholds["max_api_max_ms"]):
            self.failures.append(
                f"api_max_latency_exceeds_threshold:{overall_max}>"
                f"{self.thresholds['max_api_max_ms']}")
        if self.unexplained_http_errors_count > int(
                self.thresholds["max_unexplained_http_errors"]):
            self.failures.append(
                "unexplained_http_errors:"
                f"{self.unexplained_http_errors_count}>"
                f"{self.thresholds['max_unexplained_http_errors']}")
        if self.unexplained_5xx_count > int(
                self.thresholds["max_unexplained_5xx"]):
            self.failures.append(
                f"unexplained_http_5xx:{self.unexplained_5xx_count}>"
                f"{self.thresholds['max_unexplained_5xx']}")
        summary["http"] = {
            "total_requests": self.total_requests,
            "errors": self.total_errors,
            "server_errors": self.total_5xx,
            "error_rate": round(self.total_errors / self.total_requests, 6)
                if self.total_requests else None,
            "unexplained_errors": self.unexplained_http_errors[:500],
            "unexplained_5xx": self.unexplained_5xx[:500],
            "overall_p50_ms": self.overall_latency.percentile(0.50),
            "overall_p95_ms": overall_p95,
            "overall_p99_ms": self.overall_latency.percentile(0.99),
            "overall_p50_ms_approximate": overall_approx,
            "overall_p95_ms_approximate": overall_approx,
            "overall_p99_ms_approximate": overall_approx,
            "overall_percentiles_approximate": overall_approx,
            "overall_percentile_method": (
                self.overall_latency.percentile_method),
            "overall_p95_decision_method": "exact_threshold_count",
            "overall_p95_threshold_ms": self.overall_latency.threshold,
            "overall_p95_count_total": self.overall_latency.count,
            "overall_p95_count_at_or_below_threshold": (
                self.overall_latency.count_at_or_below_threshold),
            "overall_p95_within_threshold": overall_p95_within,
            "overall_max_ms": overall_max,
            "endpoints": endpoint_summary,
            "version_values": [],
            "running_revision_values": [],
            "running_version_values": [],
            "owner_service_versions": {},
        }
        summary["read_only_boundary"] = {
            "write_requests": self.write_requests,
            "methods_used": sorted(self.methods),
            "get_only": self.write_requests == 0 and self.methods <= {"GET"},
            "device_or_service_requests":
                "read-only owner snapshot/health/status/events GETs plus "
                "optional read-only EMS controller GETs and Viewer probe GET",
        }
        if self.thresholds.get("require_read_only_get_only") and (
                self.write_requests > 0 or not self.methods <= {"GET"}):
            self.failures.append("read_only_boundary_violation")
        owner_summaries: dict[str, Any] = {}
        owner_resources: dict[str, Any] = {}
        for device_id, state in self.owner_states.items():
            resource_summary, _resource_failures = (
                state.finalize_resources())
            owner_resources[device_id] = resource_summary
            owner_stats = state.finalize()
            owner_summaries[device_id] = owner_stats
            if self.thresholds.get("require_enabled_device"):
                if owner_stats["snapshot_samples"] == 0:
                    self.failures.append(
                        f"owner_snapshot_not_sampled:{device_id}")
                if owner_stats["status_samples"] == 0:
                    self.failures.append(
                        f"owner_status_not_sampled:{device_id}")
                if owner_stats["health_samples"] == 0:
                    self.failures.append(
                        f"owner_health_not_sampled:{device_id}")
            if self.thresholds.get("require_device_latest") and \
                    owner_stats["snapshot_samples"] == 0:
                self.failures.append(
                    f"device_latest_not_sampled:{device_id}")
            if self.acceptance_eligible and owner_stats["new_cycles"] == 0:
                self.failures.append(
                    f"no_new_acquisition_cycles_observed:{device_id}")
            if self.acceptance_eligible and \
                    owner_stats["new_measurements"] == 0:
                self.failures.append(
                    f"no_new_measurements_observed:{device_id}")
        if self.thresholds.get("require_version_consistency") and \
                len(self.all_service_versions) > 1:
            self.failures.append("owner_service_versions_inconsistent")
        if self.thresholds.get("require_managed_revision"):
            if not self.all_service_versions:
                self.failures.append("owner_service_version_missing")
            for device_id, item in owner_summaries.items():
                versions = item.get("service_versions") or []
                if not versions:
                    self.failures.append(
                        f"owner_service_version_missing:{device_id}")
                elif any(version != __version__ for version in versions):
                    self.failures.append(
                        f"owner_service_version_mismatch:{device_id}:"
                        f"{','.join(versions)}!={__version__}")
        summary["owners"] = owner_summaries
        summary["http"]["version_values"] = sorted(
            self.all_service_versions)
        summary["http"]["owner_service_versions"] = {
            device_id: item.get("service_versions") or []
            for device_id, item in owner_summaries.items()
        }
        summary["ems"] = {
            device_id: item.get("ems") or {"configured": False}
            for device_id, item in owner_summaries.items()
        }
        measurement = _empty_measurement_status()
        measurement["owner_snapshots"] = True
        measurement["new_cycles"] = self.total_new_cycles
        measurement["new_blocks"] = self.total_new_blocks
        measurement["new_measurements"] = self.total_new_measurements
        for kind in _OWNER_VIOLATION_KEYS:
            measurement["violations"][kind] = int(
                self.global_violations.get(kind) or 0)
        measurement["storage_errors"] = int(
            self.global_violations.get("storage_errors") or 0)
        measurement["decode_errors"] = 0
        measurement["overruns"] = self.overrun_total
        measurement["gaps"] = self.all_gaps[:1000]
        measurement["unexplained_gap_count"] = self.unexplained_gap_count
        measurement["classified_gaps"] = self.classified_gaps[:1000]
        measurement["classified_events"] = self.classified_events[:500]
        measurement["violation_details"] = self.global_details[:500]
        measurement["db_errors"] = self.measurement_db_errors[:500]
        measurement["api_latest_missing_raw"] = 0
        measurement["api_latest_missing_provenance"] = 0
        measurement["api_latest_success_without_measurements"] = 0
        measurement["failed_cycles_between_samples"] = sum(
            int((item.get("acquisition_cycles") or {}).get(
                "between_sample_failed_cycles") or 0)
            for item in owner_summaries.values())
        measurement["unexplained_failed_cycles_between_samples"] = sum(
            int((item.get("acquisition_cycles") or {}).get(
                "unexplained_failed_cycles") or 0)
            for item in owner_summaries.values())
        measurement["ems_configured"] = sorted(
            device_id for device_id, item in owner_summaries.items()
            if (item.get("ems") or {}).get("configured") is True)
        summary["measurement"] = measurement
        summary["devices"] = {
            "unhealthy_samples": self.unhealthy_samples[:500],
            "unhealthy_sample_count": self.unhealthy_samples_count,
            "classified_unhealthy_samples":
                self.classified_unhealthy_samples[:500],
            "enabled_device_ids": sorted(owner_summaries),
        }
        if self.unhealthy_samples_count > int(
                self.thresholds["max_unexplained_device_unhealthy_samples"]):
            self.failures.append(
                "unexplained_device_unhealthy_samples:"
                f"{self.unhealthy_samples_count}>"
                f"{self.thresholds['max_unexplained_device_unhealthy_samples']}")
        if self.global_violations["protocol"] > 0:
            self.failures.append(
                f"owner_protocol_violations:"
                f"{self.global_violations['protocol']}")
        if self.global_violations["read_only_boundary"] > 0:
            self.failures.append(
                "owner_read_only_boundary_violation:"
                f"{self.global_violations['read_only_boundary']}")
        if self.global_violations["essential_unavailable"] > 0:
            self.failures.append(
                "essential_unavailable_violations:"
                f"{self.global_violations['essential_unavailable']}")
        if self.global_violations["pcu_attribution"] > 0:
            self.failures.append(
                f"pcu_attribution_violations:"
                f"{self.global_violations['pcu_attribution']}")
        if self.global_violations["energy_continuity"] > 0:
            self.failures.append(
                f"energy_continuity_violations:"
                f"{self.global_violations['energy_continuity']}")
        for key in (
                "freshness", "capability_mask", "acquisition_continuity",
                "ems_health", "ems_regulation", "ems_ownership",
                "ems_restoration", "ems_write_history"):
            if int(self.global_violations.get(key) or 0) > 0:
                self.failures.append(
                    f"{key}_violations:{self.global_violations[key]}")
        if int(self.global_violations.get("provenance", 0)) > int(
                self.thresholds["max_provenance_violations"]):
            self.failures.append("measurement_provenance_violations")
        if int(self.global_violations.get("missing_timestamps", 0)) > int(
                self.thresholds["max_missing_timestamps"]):
            self.failures.append("measurement_missing_timestamps")
        raw_decode_violations = (
            int(self.global_violations.get("success_missing_raw", 0)) +
            int(self.global_violations.get("invalid_raw_words_json", 0)) +
            int(self.global_violations.get("failed_block_decode_success", 0)) +
            int(self.global_violations.get("failed_block_has_measurement", 0)) +
            int(self.global_violations.get(
                "success_decode_not_attempted", 0)))
        if raw_decode_violations > 0:
            self.failures.append(
                "measurement_raw_decode_integrity_violations")
        if int(self.global_violations.get("storage_errors", 0)) > int(
                self.thresholds["max_storage_errors"]):
            self.failures.append(
                f"measurement_storage_errors:"
                f"{self.global_violations['storage_errors']}>"
                f"{self.thresholds['max_storage_errors']}")
        if measurement["decode_errors"] > int(
                self.thresholds["max_decode_errors"]):
            self.failures.append(
                f"measurement_decode_errors:"
                f"{measurement['decode_errors']}>"
                f"{self.thresholds['max_decode_errors']}")
        if self.measurement_db_error_count > int(
                self.thresholds["max_measurement_db_errors"]):
            self.failures.append(
                f"measurement_database_errors:"
                f"{self.measurement_db_error_count}>"
                f"{self.thresholds['max_measurement_db_errors']}")
        if self.overrun_total > int(self.thresholds["max_overruns"]):
            self.failures.append(
                f"acquisition_overruns:{self.overrun_total}>"
                f"{self.thresholds['max_overruns']}")
        if self.unexplained_gap_count > int(
                self.thresholds["max_unexplained_gaps"]):
            self.failures.append(
                f"unexplained_measurement_gaps:"
                f"{self.unexplained_gap_count}>"
                f"{self.thresholds['max_unexplained_gaps']}")
        if self.thresholds.get("require_enabled_device") and \
                not owner_summaries:
            self.failures.append("no_enabled_devices_observed")
        if self.thresholds.get("require_measurement_database"):
            if not owner_summaries:
                self.failures.append("measurement_database_not_configured")
            for cfg in (self.pre.get("owners") or []):
                if isinstance(cfg, Mapping) and not cfg.get("databases"):
                    self.failures.append(
                        "measurement_database_not_configured:"
                        f"{cfg.get('device_id')}")
        if self.acceptance_eligible and self.total_new_cycles == 0:
            self.failures.append("no_new_acquisition_cycles_observed")
        if self.acceptance_eligible and self.total_new_measurements == 0:
            self.failures.append("no_new_measurements_observed")
        if self.monitoring_missing_total > int(
                self.thresholds["max_monitoring_missing_samples"]):
            self.failures.append(
                f"monitoring_metrics_missing_samples:"
                f"{self.monitoring_missing_total}>"
                f"{self.thresholds['max_monitoring_missing_samples']}")
        summary["resources"] = {
            "process_samples": sum(
                int(item.get("process_samples") or 0)
                for item in owner_resources.values()),
            "target_pid": None,
            "target_pid_source": "per_owner",
            "target_is_observer_self": False,
            "owners": owner_resources,
            "monitoring_missing_samples": self.resource_missing[:100],
            "retention_failure_samples": self.retention_failures_count,
            "retention_failures": self.retention_failures[:100],
            "retention_age_failures": self.retention_age_failures[:100],
            "retention_observed_samples": self.retention_observed_samples,
            "retention_missing_samples": self.retention_missing_samples,
        }
        self._retention_failures()
        if self.thresholds.get("require_target_pid") and any(
                not (isinstance(cfg.get("pid"), int) or
                     (isinstance(cfg.get("pid_file"), str) and
                      bool(cfg.get("pid_file").strip())))
                for cfg in (self.pre.get("owners") or [])
                if isinstance(cfg, Mapping)) and not any(
                item.startswith("target_pid_not_configured")
                for item in self.failures):
            self.failures.append("target_pid_not_configured")

    def _retention_failures(self) -> None:
        if bool(self.pre.get("retention_state")) and \
                self.retention_observed_samples == 0:
            self.failures.append("retention_state_missing")
        elif self.retention_missing_samples > int(
                self.thresholds["max_monitoring_missing_samples"]):
            self.failures.append(
                f"retention_state_missing_samples:"
                f"{self.retention_missing_samples}>"
                f"{self.thresholds['max_monitoring_missing_samples']}")
        if self.retention_failures_count > int(
                self.thresholds["max_retention_failure_samples"]):
            self.failures.append(
                f"retention_failure_samples:"
                f"{self.retention_failures_count}>"
                f"{self.thresholds['max_retention_failure_samples']}")
        if self.retention_age_failures_count > int(
                self.thresholds["max_retention_failure_samples"]):
            self.failures.append(
                f"retention_last_success_age_exceeded:"
                f"{self.retention_age_failures_count}")

    def _finish_viewer_probe(self, summary: dict[str, Any]) -> None:
        if not self.viewer_configured:
            summary["viewer"] = {"configured": False}
            return
        if self.viewer_current_outage is not None and \
                len(self.viewer_outages) < 100:
            self.viewer_outages.append(self.viewer_current_outage)
        summary["viewer"] = {
            "configured": True,
            "url": (self.pre.get("viewer") or {}).get("url"),
            "required": False,
            "samples": self.sample_count,
            "available_samples": self.viewer_available_samples,
            "unavailable_samples": max(
                0, self.sample_count - self.viewer_available_samples),
            "availability_ratio": (
                round(self.viewer_available_samples / self.sample_count, 6)
                if self.sample_count else None),
            "outages": self.viewer_outages[:100],
            "recovered_after_outage": self.viewer_recovered_after_outage,
            "version_values": sorted(self.viewer_version_values),
        }

    def _finish_viewer(self, summary: dict[str, Any]) -> None:
        endpoint_summary: dict[str, Any] = {}
        for path, stats in sorted(self.v_endpoint_stats.items()):
            latency = stats["latency"]
            endpoint_summary[path] = {
                "count": stats["count"], "ok": stats["ok"],
                "errors": stats["errors"],
                "server_errors": stats["server_errors"],
                "p50_ms": latency.percentile(0.50),
                "p95_ms": latency.percentile(0.95),
                "p99_ms": latency.percentile(0.99),
                "p50_ms_approximate": latency.approximate,
                "p95_ms_approximate": latency.approximate,
                "p99_ms_approximate": latency.approximate,
                "percentiles_approximate": latency.approximate,
                "percentile_method": latency.percentile_method,
                "max_ms": (round(float(latency.maximum), 3)
                           if latency.maximum is not None else None),
                "max_response_bytes": stats["max_response_bytes"],
            }
        overall_p95 = self.v_overall_latency.percentile(0.95)
        overall_max = (round(float(self.v_overall_latency.maximum), 3)
                       if self.v_overall_latency.maximum is not None else None)
        overall_p95_within = self.v_overall_latency.p95_within_threshold()
        overall_approx = self.v_overall_latency.approximate
        if self.v_total_requests == 0:
            self.failures.append("no_http_requests_observed")
        if overall_p95_within is False:
            self.failures.append(
                "api_p95_latency_exceeds_threshold:"
                f"count_at_or_below_threshold="
                f"{self.v_overall_latency.count_at_or_below_threshold}:"
                f"total={self.v_overall_latency.count}:"
                f"threshold_ms={self.v_overall_latency.threshold}:"
                f"approx_p95_ms={overall_p95}")
        if overall_max is not None and \
                overall_max > float(self.thresholds["max_api_max_ms"]):
            self.failures.append(
                f"api_max_latency_exceeds_threshold:{overall_max}>"
                f"{self.thresholds['max_api_max_ms']}")
        if self.v_unexplained_errors_count > int(
                self.thresholds["max_unexplained_http_errors"]):
            self.failures.append(
                f"unexplained_http_errors:"
                f"{self.v_unexplained_errors_count}>"
                f"{self.thresholds['max_unexplained_http_errors']}")
        if self.v_unexplained_5xx_count > int(
                self.thresholds["max_unexplained_5xx"]):
            self.failures.append(
                f"unexplained_http_5xx:{self.v_unexplained_5xx_count}>"
                f"{self.thresholds['max_unexplained_5xx']}")
        if self.thresholds.get("require_managed_revision") and \
                not self.v_revisions:
            self.failures.append("running_revision_missing")
        if len(self.v_revisions) > 1:
            self.failures.append(
                "running_revision_changed_during_observation")
        if self.thresholds.get("require_version_consistency"):
            if len(self.v_versions) > 1:
                self.failures.append("version_changed_during_observation")
            if self.v_versions and self.v_running_versions and (
                    len(self.v_versions) > 1 or
                    len(self.v_running_versions) > 1 or
                    self.v_versions != self.v_running_versions):
                self.failures.append(
                    "version_and_running_version_mismatch")
        summary["http"] = {
            "total_requests": self.v_total_requests,
            "errors": self.v_total_errors,
            "server_errors": self.v_total_5xx,
            "error_rate": round(
                self.v_total_errors / self.v_total_requests, 6)
                if self.v_total_requests else None,
            "unexplained_errors": self.v_unexplained_errors[:500],
            "unexplained_5xx": self.v_unexplained_5xx[:500],
            "overall_p50_ms": self.v_overall_latency.percentile(0.50),
            "overall_p95_ms": overall_p95,
            "overall_p99_ms": self.v_overall_latency.percentile(0.99),
            "overall_p50_ms_approximate": overall_approx,
            "overall_p95_ms_approximate": overall_approx,
            "overall_p99_ms_approximate": overall_approx,
            "overall_percentiles_approximate": overall_approx,
            "overall_percentile_method": (
                self.v_overall_latency.percentile_method),
            "overall_p95_decision_method": "exact_threshold_count",
            "overall_p95_threshold_ms": self.v_overall_latency.threshold,
            "overall_p95_count_total": self.v_overall_latency.count,
            "overall_p95_count_at_or_below_threshold": (
                self.v_overall_latency.count_at_or_below_threshold),
            "overall_p95_within_threshold": overall_p95_within,
            "overall_max_ms": overall_max,
            "endpoints": endpoint_summary,
            "version_values": sorted(self.v_versions),
            "running_revision_values": sorted(self.v_revisions),
            "running_version_values": sorted(self.v_running_versions),
        }
        summary["read_only_boundary"] = {
            "write_requests": self.v_write_requests,
            "methods_used": sorted(self.v_methods),
            "get_only": self.v_write_requests == 0 and
                        self.v_methods <= {"GET"},
            "device_or_service_requests": "read-only API GETs only",
        }
        if self.thresholds.get("require_read_only_get_only") and (
                self.v_write_requests > 0 or
                not self.v_methods <= {"GET"}):
            self.failures.append("read_only_boundary_violation")
        if self.v_unhealthy_samples_count > int(
                self.thresholds["max_unexplained_device_unhealthy_samples"]):
            self.failures.append(
                "unexplained_device_unhealthy_samples:"
                f"{self.v_unhealthy_samples_count}>"
                f"{self.thresholds['max_unexplained_device_unhealthy_samples']}")
        summary["devices"] = {
            "unhealthy_samples": self.v_unhealthy_samples[:500],
            "unhealthy_sample_count": self.v_unhealthy_samples_count,
            "enabled_device_ids": sorted(self.v_enabled_devices),
        }
        if self.thresholds.get("require_enabled_device") and \
                not self.v_enabled_devices:
            self.failures.append("no_enabled_devices_observed")
        if self.thresholds.get("require_device_latest"):
            if not self.pre.get("include_device_latest"):
                self.failures.append("device_latest_not_configured")
            else:
                for device_id in sorted(self.v_enabled_devices):
                    path = (f"/api/v1/devices/"
                            f"{urllib.parse.quote(device_id, safe='')}/latest")
                    if endpoint_summary.get(path, {}).get("count", 0) == 0:
                        self.failures.append(
                            f"device_latest_not_sampled:{device_id}")
        for path in self.pre.get("endpoints") or []:
            if endpoint_summary.get(str(path), {}).get("count", 0) == 0:
                self.failures.append(f"endpoint_not_sampled:{path}")
        # Measurement integrity/trailing silence.
        trailing_reference = self.pre.get("planned_end_epoch")
        if not isinstance(trailing_reference, (int, float)):
            trailing_reference = self.last_epoch
        for device_id, state in self.v_latest_device_states.items():
            if not isinstance(trailing_reference, (int, float)):
                continue
            previous_epoch = float(state.get("started_epoch"))
            trailing_gap_s = float(trailing_reference) - previous_epoch
            if trailing_gap_s <= float(self.thresholds["max_cycle_gap_s"]):
                continue
            outcome = state.get("outcome")
            classified = (
                "recorded_communication_failure"
                if str(outcome or "") != "success" else "unexplained")
            gap = {
                "device_id": device_id,
                "previous_started_at": state.get("started_at"),
                "current_started_at": None,
                "previous_epoch": previous_epoch,
                "current_epoch": float(trailing_reference),
                "gap_s": round(trailing_gap_s, 3),
                "previous_outcome": outcome,
                "current_outcome": "observation_end",
                "classification": classified,
                "trailing": True,
            }
            if classified == "unexplained":
                cause = _annotation_for_range(
                    previous_epoch, float(trailing_reference),
                    self.annotation_items)
                if cause:
                    gap["classification"] = f"external:{cause}"
            self.v_gap_count += 1
            if len(self.v_gaps) < 1000:
                self.v_gaps.append(gap)
            if gap.get("classification") == "unexplained":
                self.v_unexplained_gap_count += 1
            else:
                if len(self.v_classified_gaps) < 1000:
                    self.v_classified_gaps.append(gap)
        measurement = _empty_measurement_status()
        measurement["new_cycles"] = self.v_new_cycles
        measurement["new_blocks"] = self.v_new_blocks
        measurement["new_measurements"] = self.v_new_measurements
        for name, value in self.v_violations.items():
            measurement["violations"][name] = (
                measurement["violations"].get(name, 0) + int(value or 0))
        measurement["decode_errors"] = self.v_decode_errors
        measurement["storage_errors"] = self.v_storage_errors
        measurement["overruns"] = self.v_overruns
        measurement["gaps"] = self.v_gaps[:1000]
        measurement["unexplained_gap_count"] = self.v_unexplained_gap_count
        measurement["classified_gaps"] = self.v_classified_gaps[:1000]
        measurement["db_errors"] = self.v_db_errors[:500]
        violation_totals = measurement["violations"]
        if sum(int(value) for value in violation_totals.values()) > 0:
            if int(violation_totals.get("provenance", 0)) > int(
                    self.thresholds["max_provenance_violations"]):
                self.failures.append("measurement_provenance_violations")
            if int(violation_totals.get("missing_timestamps", 0)) > int(
                    self.thresholds["max_missing_timestamps"]):
                self.failures.append("measurement_missing_timestamps")
            if (int(violation_totals.get("success_missing_raw", 0)) +
                    int(violation_totals.get("invalid_raw_words_json", 0)) +
                    int(violation_totals.get("failed_block_decode_success", 0)) +
                    int(violation_totals.get("failed_block_has_measurement", 0)) +
                    int(violation_totals.get(
                        "success_decode_not_attempted", 0))) > 0:
                self.failures.append(
                    "measurement_raw_decode_integrity_violations")
        if measurement["decode_errors"] > int(
                self.thresholds["max_decode_errors"]):
            self.failures.append(
                f"measurement_decode_errors:"
                f"{measurement['decode_errors']}>"
                f"{self.thresholds['max_decode_errors']}")
        if measurement["storage_errors"] > int(
                self.thresholds["max_storage_errors"]):
            self.failures.append(
                f"measurement_storage_errors:"
                f"{measurement['storage_errors']}>"
                f"{self.thresholds['max_storage_errors']}")
        if self.v_db_errors_count > int(
                self.thresholds["max_measurement_db_errors"]):
            self.failures.append(
                f"measurement_database_errors:"
                f"{self.v_db_errors_count}>"
                f"{self.thresholds['max_measurement_db_errors']}")
        if self.thresholds.get("require_measurement_database") and \
                not (self.pre.get("databases") or []):
            self.failures.append("measurement_database_not_configured")
        if self.acceptance_eligible and measurement["new_cycles"] == 0:
            self.failures.append("no_new_acquisition_cycles_observed")
        if self.acceptance_eligible and measurement["new_measurements"] == 0:
            self.failures.append("no_new_measurements_observed")
        if measurement["overruns"] > int(
                self.thresholds["max_overruns"]):
            self.failures.append(
                f"acquisition_overruns:{measurement['overruns']}>"
                f"{self.thresholds['max_overruns']}")
        if self.v_unexplained_gap_count > int(
                self.thresholds["max_unexplained_gaps"]):
            self.failures.append(
                f"unexplained_measurement_gaps:"
                f"{self.v_unexplained_gap_count}>"
                f"{self.thresholds['max_unexplained_gaps']}")
        measurement["api_latest_missing_raw"] = self.v_latest_missing_raw
        measurement["api_latest_missing_provenance"] = (
            self.v_latest_missing_provenance)
        measurement["api_latest_success_without_measurements"] = (
            self.v_latest_empty_success)
        if self.v_latest_missing_raw > int(
                self.thresholds["max_provenance_violations"]) or \
                self.v_latest_missing_provenance > int(
                    self.thresholds["max_provenance_violations"]) or \
                self.v_latest_empty_success > int(
                    self.thresholds["max_provenance_violations"]):
            self.failures.append(
                "api_latest_measurement_provenance_violations")
        summary["measurement"] = measurement
        # Resources.
        if self.thresholds.get("require_target_pid") and not isinstance(
                self.pre.get("pid"), int):
            self.failures.append("target_pid_not_configured")
        if self.thresholds.get("require_process_metrics"):
            if self.v_process_present_count == 0:
                self.failures.append("process_resource_metrics_missing")
            elif self.v_process_present_count < self.sample_count:
                self.failures.append(
                    f"process_resource_metrics_missing_for_samples:"
                    f"{self.sample_count - self.v_process_present_count}")
            incomplete = 0
            for segment in self.v_process_segments:
                incomplete += (segment.full.total_count -
                               segment.full.complete_count)
            if incomplete:
                self.failures.append(
                    f"process_resource_metrics_incomplete:{incomplete}")
        resource_summary: dict[str, Any] = {
            "process_samples": self.v_process_present_count,
            "target_pid": self.pre.get("pid"),
            "target_pid_source": self.pre.get("pid_source"),
            "target_is_observer_self": self.pre.get("pid") is None,
        }
        if self.v_process_segments:
            segment = self.v_process_segments[0]
            chosen = (segment.after_warmup if segment.after_warmup.total_count
                      else segment.full)
            warmup_excluded = segment.full.total_count - chosen.total_count
            process_summary = chosen.summary(
                segment.full.total_count, warmup_excluded)
            resource_summary["process"] = process_summary
            if chosen.complete_count:
                if process_summary["rss_growth_ratio"] > float(
                        self.thresholds["max_rss_growth_ratio"]):
                    self.failures.append(
                        f"rss_growth_exceeds_threshold:"
                        f"{process_summary['rss_growth_ratio']:.4f}>"
                        f"{self.thresholds['max_rss_growth_ratio']}")
                if process_summary["max_thread_growth"] > int(
                        self.thresholds["max_thread_growth"]):
                    self.failures.append(
                        f"thread_growth_exceeds_threshold:"
                        f"{process_summary['max_thread_growth']}>"
                        f"{self.thresholds['max_thread_growth']}")
                if process_summary["max_fd_growth"] > int(
                        self.thresholds["max_fd_growth"]):
                    self.failures.append(
                        f"fd_growth_exceeds_threshold:"
                        f"{process_summary['max_fd_growth']}>"
                        f"{self.thresholds['max_fd_growth']}")
        if self.v_monitoring_missing_count > int(
                self.thresholds["max_monitoring_missing_samples"]):
            self.failures.append(
                f"monitoring_metrics_missing_samples:"
                f"{self.v_monitoring_missing_count}>"
                f"{self.thresholds['max_monitoring_missing_samples']}")
        expected_watch_paths = [
            str(path) for path in self.pre.get("watch_paths") or []]
        expected_databases = [
            str(path) for path in self.pre.get("databases") or []]
        for expected_path in expected_watch_paths:
            if expected_path not in self.v_fs:
                if not any(
                        expected_path in item.get("missing_paths", [])
                        for item in self.v_monitoring_missing):
                    self.failures.append(
                        f"filesystem_metrics_missing:{expected_path}")
        filesystem_summary: dict[str, Any] = {}
        for path, track in sorted(self.v_fs.items()):
            minimum_free = int(track["minimum_available"])
            maximum_total = int(track["maximum_total"])
            reserve = max(
                int(self.thresholds["min_free_bytes"]),
                int(float(self.thresholds["min_free_fraction"]) *
                    maximum_total))
            filesystem_summary[path] = {
                "minimum_available_bytes": minimum_free,
                "total_bytes": maximum_total,
                "required_reserve_bytes": reserve,
            }
            if minimum_free < reserve:
                self.failures.append(
                    f"disk_reserve_below_required:{path}:"
                    f"{minimum_free}<{reserve}")
        resource_summary["filesystems"] = filesystem_summary
        for expected_database in expected_databases:
            if expected_database not in self.v_db:
                if not any(
                        expected_database in item.get("missing_paths", [])
                        for item in self.v_monitoring_missing):
                    self.failures.append(
                        f"database_metrics_missing:{expected_database}")
        database_summary: dict[str, Any] = {}
        for path, track in sorted(self.v_db.items()):
            baseline_size = int(track["baseline"])
            max_size = int(track["max"])
            growth_bytes = max(0, max_size - baseline_size)
            allowed_growth = max(
                int(float(self.thresholds[
                    "max_database_growth_fraction"]) * baseline_size),
                int(self.thresholds["max_database_growth_bytes"]))
            max_wal = int(track["max_wal"])
            database_summary[path] = {
                "baseline_bytes": baseline_size,
                "max_bytes": max_size,
                "growth_bytes": growth_bytes,
                "allowed_growth_bytes": allowed_growth,
                "max_wal_bytes": max_wal,
            }
            if growth_bytes > allowed_growth:
                self.failures.append(
                    f"database_growth_exceeds_threshold:{path}:"
                    f"{growth_bytes}>{allowed_growth}")
            if max_wal > int(self.thresholds["max_wal_bytes"]):
                self.failures.append(
                    f"database_wal_exceeds_threshold:{path}:"
                    f"{max_wal}>{self.thresholds['max_wal_bytes']}")
        resource_summary["databases"] = database_summary
        resource_summary["retention_failure_samples"] = (
            self.retention_failures_count)
        resource_summary["retention_failures"] = (
            self.retention_failures[:100])
        resource_summary["retention_age_failures"] = (
            self.retention_age_failures[:100])
        resource_summary["retention_observed_samples"] = (
            self.retention_observed_samples)
        resource_summary["retention_missing_samples"] = (
            self.retention_missing_samples)
        resource_summary["monitoring_missing_samples"] = (
            self.v_monitoring_missing[:100])
        self._retention_failures()
        summary["resources"] = resource_summary

    def finish(self) -> dict[str, Any]:
        summary = self._base_summary()
        if self.malformed:
            self.failures.append(
                f"malformed_sample_lines:{self.malformed}")
        if not self.sample_count:
            self.failures.append("no_observation_samples")
            summary["failures"] = self.failures
            summary["ok"] = False
            if self.write_summary:
                _private_json_write(
                    self.directory / "summary.json", summary)
            return summary
        if self.thresholds_mismatch_samples:
            self.failures.append(
                f"sample_thresholds_mismatch:"
                f"{self.thresholds_mismatch_samples}")
        if not self.timestamps_monotonic:
            self.failures.append("non_monotonic_sample_timestamps")
        if self.architecture == ARCHITECTURE_OWNER_SNAPSHOTS:
            self._finish_owner(summary)
            self._finish_viewer_probe(summary)
        else:
            self._finish_viewer(summary)
        self._recovery_summary(summary)
        summary["failures"] = self.failures
        summary["ok"] = not self.failures
        if self.write_summary:
            _private_json_write(self.directory / "summary.json", summary)
        return summary


def _iter_sample_file(path: Path, stats: dict[str, int]) -> Iterable[dict[str, Any]]:
    """Yield persisted sample objects one line at a time (bounded memory)."""
    if not path.is_file():
        return
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                stats["malformed"] += 1
                continue
            if isinstance(value, dict):
                yield value
            else:
                stats["malformed"] += 1


def evaluate_run(
        run_dir: str | Path, *,
        annotations: Sequence[Mapping[str, Any]] | None = None,
        write_summary: bool = True) -> dict[str, Any]:
    """Recompute a pass/fail summary by streaming persisted evidence once."""
    directory = Path(run_dir).expanduser()
    pre_path = directory / "pre-registration.json"
    try:
        pre = json.loads(pre_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AcceptanceError(
            f"Cannot read observation pre-registration {pre_path}: {exc}") from exc
    if not isinstance(pre, dict) or pre.get("contract") != OBSERVATION_CONTRACT:
        raise AcceptanceError("Observation pre-registration contract is invalid")
    samples_path = directory / "samples.jsonl"
    profile = pre.get("profile")
    profile_seconds = {"72h": 72.0 * 3600.0, "7d": 7.0 * 24.0 * 3600.0}
    raw_duration = pre.get("duration_seconds")
    duration_valid = isinstance(raw_duration, (int, float)) and not isinstance(
        raw_duration, bool) and abs(
            float(raw_duration) - profile_seconds.get(str(profile), -1.0)) <= 1.0
    acceptance_eligible = (profile in ("72h", "7d") and duration_valid)
    raw_thresholds = pre.get("thresholds")
    failures: list[str] = []
    normalized: dict[str, Any] | None = None
    early_fail = False
    if not isinstance(raw_thresholds, Mapping):
        thresholds = dict(DEFAULT_THRESHOLDS)
        failures.append("thresholds_invalid:not_object")
        early_fail = True
    else:
        try:
            normalized = load_thresholds(
                overrides={**DEFAULT_THRESHOLDS, **dict(raw_thresholds)})
        except AcceptanceError as exc:
            thresholds = dict(DEFAULT_THRESHOLDS)
            failures.append(f"thresholds_invalid:{exc}")
            early_fail = True
        else:
            thresholds = normalized
            if _canonical_sha256(normalized) != pre.get("thresholds_sha256"):
                failures.append(
                    "thresholds_document_does_not_match_pre_registration")
                early_fail = True
    if profile in profile_seconds and not duration_valid:
        failures.append("profile_duration_mismatch")
    stored_annotations = pre.get("annotations") or []
    if not isinstance(stored_annotations, list):
        failures.append("annotations_invalid")
        stored_annotations = []
    stored_annotations = list(stored_annotations)
    if annotations:
        merged = list(stored_annotations)
        for item in annotations:
            if isinstance(item, Mapping) and item not in merged:
                merged.append(dict(item))
        stored_annotations = merged
    annotation_items: list[dict[str, Any]] = []
    for item in stored_annotations:
        if not isinstance(item, Mapping):
            failures.append("annotation_invalid")
            continue
        start = item.get("start_epoch")
        end = item.get("end_epoch")
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            start = _parse_iso(item.get("start"))
            end = _parse_iso(item.get("end"))
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) \
                and float(end) > float(start) and \
                isinstance(item.get("cause"), str) and item["cause"].strip():
            annotation_items.append({
                "start": item.get("start"), "end": item.get("end"),
                "start_epoch": float(start), "end_epoch": float(end),
                "cause": item["cause"],
            })
        else:
            failures.append("annotation_invalid")
    annotation_items.sort(key=lambda item: item["start_epoch"])
    for previous, current in zip(annotation_items, annotation_items[1:]):
        if previous["end_epoch"] > current["start_epoch"]:
            failures.append("annotations_overlap")
            break
    architecture = pre.get("architecture", ARCHITECTURE_VIEWER_SQLITE)
    if architecture not in (ARCHITECTURE_VIEWER_SQLITE,
                            ARCHITECTURE_OWNER_SNAPSHOTS):
        failures.append(f"architecture_invalid:{architecture!r}")
        early_fail = True
    if early_fail:
        summary = {
            "contract": SUMMARY_CONTRACT,
            "run_id": pre.get("run_id"),
            "profile": profile,
            "acceptance_eligible": acceptance_eligible,
            "started_at": pre.get("started_at"),
            "planned_end_at": pre.get("planned_end_at"),
            "duration_seconds": pre.get("duration_seconds"),
            "interval_seconds": pre.get("interval_seconds"),
            "base_url": pre.get("base_url"),
            "architecture": architecture,
            "thresholds": thresholds,
            "thresholds_sha256": pre.get("thresholds_sha256"),
            "annotations": annotation_items,
            "ok": False,
            "failures": failures,
            "evidence": {
                "samples": 0, "malformed_sample_lines": 0,
                "pre_registration_file": str(pre_path),
                "samples_file": str(samples_path),
            },
            "observation": {}, "http": {}, "resources": {},
            "measurement": _empty_measurement_status(),
            "recovery": {}, "read_only_boundary": {},
        }
        if write_summary:
            _private_json_write(directory / "summary.json", summary)
        return summary
    evaluator = _ObservationStreamEvaluator(
        pre, thresholds=thresholds, annotation_items=annotation_items,
        failures=failures, directory=directory,
        acceptance_eligible=acceptance_eligible,
        write_summary=bool(write_summary))
    stats = {"malformed": 0}
    for sample in _iter_sample_file(samples_path, stats):
        evaluator.consume(sample)
    evaluator.malformed = stats["malformed"]
    return evaluator.finish()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ari_sofar.acceptance",
        description="Read-only 72 h/7-day observation, synthetic/recovery "
                    "validation tooling for ARI SOFAR (WP-11/DEP-11).")
    subcommands = parser.add_subparsers(dest="command", required=True)

    observe = subcommands.add_parser(
        "observe", help="Run/read-only 72 h or 7-day observation")
    observe.add_argument("--url", default="http://127.0.0.1:8788",
                         help="Legacy Viewer read-only service base URL")
    observe.add_argument(
        "--architecture",
        choices=(ARCHITECTURE_VIEWER_SQLITE, ARCHITECTURE_OWNER_SNAPSHOTS),
        default=None,
        help="Observation architecture (inferred from --owner-config)")
    observe.add_argument(
        "--owner-config",
        help="JSON manifest of independent RAM-first local acquisition owners")
    observe.add_argument(
        "--viewer-url", default=None,
        help="Optional lightweight shared-snapshot Viewer URL (probe only; "
             "Viewer uptime is not required)")
    observe.add_argument(
        "--viewer-token-file", default=None,
        help="Optional owner-only token for the optional Viewer probe")
    observe.add_argument("--profile", choices=("72h", "7d", "custom"),
                         default="72h")
    observe.add_argument("--duration-seconds", type=float, default=None,
                         help="Explicit duration (custom/synthetic only; "
                              "production acceptance requires 72h/7d)")
    observe.add_argument("--interval", type=float, default=None,
                         help="Observation interval seconds (default 10)")
    observe.add_argument("--run-dir", required=True)
    observe.add_argument("--thresholds",
                         help="Pre-registered threshold JSON document")
    observe.add_argument("--database", action="append", default=[],
                         help="Explicit SQLite store to inspect read-only")
    observe.add_argument("--watch-path", action="append", default=[],
                         help="Explicit filesystem path for free-space reserve")
    observe.add_argument("--pid", type=int, default=None,
                         help="Target service process ID for resource metrics")
    observe.add_argument("--token-file",
                         help="Optional owner-only HTTP Basic token file")
    observe.add_argument("--timeout", type=float, default=None)
    observe.add_argument("--annotations",
                         help="JSON list of externally caused outage intervals")
    observe.add_argument("--backup-manifest",
                         help="Optional backup manifest to validate at start/end")
    observe.add_argument("--recovery-profile",
                         help="Optional WP-09 recovery profile name")
    observe.add_argument("--required-role", action="append", default=[])
    observe.add_argument("--host-label", default=None)
    observe.add_argument("--retention-state", default=None,
                         help="Optional read-only retention state JSON path")
    observe.add_argument("--no-recovery-validation", action="store_true")
    observe.add_argument("--full-recovery-check", action="store_true")
    observe.add_argument("--resume", action="store_true")

    validate = subcommands.add_parser(
        "validate", help="Recompute pass/fail summary from observation evidence")
    validate.add_argument("--run-dir", required=True)
    validate.add_argument("--annotations", default=None)
    validate.add_argument("--output", default=None,
                          help="Optional new summary JSON output path")

    recovery = subcommands.add_parser(
        "recovery", help="Validate SQLite store(s) and/or backup set read-only")
    recovery.add_argument("--database", action="append", default=[])
    recovery.add_argument("--backup-manifest", default=None)
    recovery.add_argument("--profile", default=None)
    recovery.add_argument("--required-role", action="append", default=[])
    recovery.add_argument("--full-check", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "observe":
            thresholds = load_thresholds(args.thresholds)
            if args.interval is not None:
                thresholds["interval_s"] = args.interval
            if args.timeout is not None:
                thresholds["http_timeout_s"] = args.timeout
            thresholds = load_thresholds(overrides=thresholds)
            annotations = _load_annotations(args.annotations)
            if args.profile == "72h":
                duration = 72 * 3600.0
                if args.duration_seconds is not None:
                    raise AcceptanceError(
                        "--duration-seconds is only valid with --profile custom")
            elif args.profile == "7d":
                duration = 7 * 24 * 3600.0
                if args.duration_seconds is not None:
                    raise AcceptanceError(
                        "--duration-seconds is only valid with --profile custom")
            else:
                if args.duration_seconds is None or args.duration_seconds <= 0:
                    raise AcceptanceError(
                        "--profile custom requires positive --duration-seconds")
                duration = float(args.duration_seconds)
            owners: tuple[OwnerObservationTarget | Mapping[str, Any], ...] = ()
            viewer_url = args.viewer_url
            viewer_token_file = (
                Path(args.viewer_token_file)
                if args.viewer_token_file else None)
            if args.owner_config:
                owners, configured_viewer = load_owner_config(
                    args.owner_config)
                if configured_viewer is not None:
                    if viewer_url is None:
                        viewer_url = configured_viewer.get("url")
                    if viewer_token_file is None and \
                            configured_viewer.get("token_file") is not None:
                        viewer_token_file = Path(
                            configured_viewer["token_file"])
            architecture = args.architecture
            if architecture is None and owners:
                architecture = ARCHITECTURE_OWNER_SNAPSHOTS
            options = ObservationOptions(
                base_url=args.url, run_dir=Path(args.run_dir),
                duration_seconds=duration,
                interval_seconds=float(thresholds["interval_s"]),
                profile=args.profile,
                databases=tuple(Path(item) for item in args.database),
                watch_paths=tuple(Path(item) for item in args.watch_path),
                pid=args.pid,
                token_file=Path(args.token_file) if args.token_file else None,
                timeout_seconds=float(thresholds["http_timeout_s"]),
                thresholds=thresholds,
                annotations=annotations,
                backup_manifest=(
                    Path(args.backup_manifest) if args.backup_manifest else None),
                recovery_profile=args.recovery_profile,
                required_roles=tuple(args.required_role),
                validate_recovery=not args.no_recovery_validation,
                full_recovery_check=bool(args.full_recovery_check),
                host_label=args.host_label,
                retention_state=(
                    Path(args.retention_state)
                    if args.retention_state else None),
                resume=bool(args.resume),
                architecture=architecture,
                owners=owners,
                viewer_url=viewer_url,
                viewer_token_file=viewer_token_file,
            )
            summary = run_observation(options)
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0 if summary.get("ok") else 2
        if args.command == "validate":
            annotations = _load_annotations(args.annotations)
            summary = evaluate_run(
                args.run_dir, annotations=annotations, write_summary=False)
            if args.output:
                output = Path(args.output)
                if output.exists():
                    raise AcceptanceError(
                        f"Refusing to overwrite existing output {output}")
                _private_json_write(output, summary)
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0 if summary.get("ok") else 2
        if args.command == "recovery":
            databases = tuple(Path(item) for item in args.database)
            manifest = (
                Path(args.backup_manifest) if args.backup_manifest else None)
            if not databases and manifest is None:
                raise AcceptanceError(
                    "recovery requires --database and/or --backup-manifest")
            report = validate_recovery_state(
                databases, backup_manifest=manifest, profile=args.profile,
                required_roles=args.required_role,
                full_check=bool(args.full_check))
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report.get("ok") else 2
        raise AcceptanceError(f"Unsupported command {args.command!r}")
    except AcceptanceError as exc:
        print(f"acceptance: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
