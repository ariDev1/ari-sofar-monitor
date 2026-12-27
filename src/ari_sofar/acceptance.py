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
import base64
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
LOCAL_OWNER_ENDPOINTS = ("/v1/health", "/v1/snapshot", "/v1/status")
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
                not _positive_int(gateway.get("slave_id")):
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
    essential_failures: list[dict[str, Any]] = []
    pcu_blocks: dict[str, Mapping[str, Any]] = {}
    selector_check: Mapping[str, Any] | None = None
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
            if provenance.get("gateway_channel") != gateway.get("channel"):
                provenance_errors.append("gateway_channel")
            if provenance.get("gateway_slave_id") != gateway.get("slave_id"):
                provenance_errors.append("gateway_slave_id")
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
        }
    if isinstance(raw, Mapping):
        allowed = {
            "device_id", "base_url", "url", "token_file", "host_label",
            "pid", "pid_file", "databases", "summary_database", "database",
            "watch_paths", "checkpoint_path", "energy_checkpoint",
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
    return OwnerObservationTarget(
        device_id=device_id, base_url=base_url, token_file=token_path,
        host_label=str(host_label).strip() if host_label else None,
        pid=pid, pid_file=resolved_pid_file, databases=resolved_databases,
        watch_paths=resolved_watch, checkpoint_path=resolved_checkpoint)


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


def _collect_owner_http(
        options: "ObservationOptions",
        targets: Sequence[OwnerObservationTarget],
        tokens: Mapping[str, str | None]) -> tuple[
            dict[str, Any], dict[str, dict[str, Any]]]:
    requests: dict[str, Any] = {}
    payloads: dict[str, dict[str, Any]] = {
        target.device_id: {} for target in targets
    }
    for target in targets:
        for path in LOCAL_OWNER_ENDPOINTS:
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
                options, owners, owner_tokens or {})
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
        if not isinstance(measurement, Mapping):
            continue
        databases = measurement.get("databases")
        if not isinstance(databases, Mapping):
            continue
        for key, report in databases.items():
            if isinstance(report, Mapping) and isinstance(
                    report.get("cursor"), Mapping):
                cursors[str(key)] = dict(report["cursor"])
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
        viewer_token = (
            _token_value(Path(options.viewer_token_file).expanduser())
            if viewer_doc and viewer_doc.get("token_file") else None)
    else:
        token = _token_value(options.token_file)
        owner_tokens = {}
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
            ("endpoints", list(pre.get("endpoints") or []),
             current_endpoints),
            ("owners", list(pre.get("owners") or []), current_owners),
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
        samples = []
        malformed = 0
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
        samples, malformed = _sample_lines(samples_path)
    samples_path_exists = samples_path.exists()
    if samples_path_exists:
        # Terminate a truncated tail before appending new JSON lines.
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
    cursors = _sample_cursors(samples)
    sample_index = max(
        [int(item.get("sample") or 0) for item in samples] or [0])
    threshold_interval = float(thresholds["interval_s"])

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
            samples and isinstance(samples[-1].get("epoch"), (int, float)) and
            float(samples[-1]["epoch"]) >= end_epoch - end_tolerance)
        next_due = (float(samples[-1]["epoch"]) + float(options.interval_seconds)
                    if samples and isinstance(samples[-1].get("epoch"), (int, float))
                    else float(clock()))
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
                owner_tokens=owner_tokens, viewer_token=viewer_token)
            # Re-key measurement cursor in the saved sample for resume.
            sample.setdefault("thresholds_sha256", pre["thresholds_sha256"])
            _private_jsonl_append(samples_path, sample)
            samples.append(sample)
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
    summary = evaluate_run(run_dir, annotations=annotations, write_summary=True)
    if malformed:
        summary.setdefault("evidence", {})["malformed_sample_lines"] = malformed
    return summary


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


def _evaluate_owner_observation(
        summary: dict[str, Any], pre: Mapping[str, Any],
        samples: Sequence[Mapping[str, Any]],
        thresholds: Mapping[str, Any],
        annotation_items: Sequence[Mapping[str, Any]],
        failures: list[str], directory: Path, *,
        write_summary: bool, acceptance_eligible: bool) -> dict[str, Any]:
    """Evaluate independent RAM-first owner snapshot observation evidence."""
    owner_configs = [
        dict(item) for item in (pre.get("owners") or [])
        if isinstance(item, Mapping) and item.get("device_id")
    ]
    if not owner_configs:
        failures.append("owner_configuration_missing")

    # --- HTTP/API latency and read-only boundary ---------------------------
    endpoint_stats: dict[str, dict[str, Any]] = {}
    all_latencies: list[float] = []
    total_requests = total_errors = total_5xx = 0
    unexplained_http_errors: list[dict[str, Any]] = []
    unexplained_5xx: list[dict[str, Any]] = []
    write_requests = 0
    methods: set[str] = set()
    for sample in samples:
        epoch = sample.get("epoch")
        sample_cause = _annotation_for(
            float(epoch) if isinstance(epoch, (int, float)) else None,
            annotation_items)
        for error_text in sample.get("errors") or ():
            total_errors += 1
            record = {
                "timestamp": sample.get("timestamp"), "path": "collector",
                "status": None, "error": str(error_text),
                "classification": (
                    f"external:{sample_cause}" if sample_cause
                    else "unexplained"),
            }
            if sample_cause is None:
                unexplained_http_errors.append(record)
        http = sample.get("http") if isinstance(sample.get("http"), Mapping) else {}
        write_requests += int(http.get("write_requests") or 0)
        for method in http.get("methods") or ():
            methods.add(str(method))
        viewer_probe = sample.get("viewer")
        if isinstance(viewer_probe, Mapping) and viewer_probe.get("method"):
            methods.add(str(viewer_probe.get("method")))
            if viewer_probe.get("write_request") is True:
                write_requests += 1
        requests = http.get("requests") if isinstance(
            http.get("requests"), Mapping) else {}
        request_errors_this_sample = 0
        for path, item in requests.items():
            if not isinstance(item, Mapping):
                continue
            stats = endpoint_stats.setdefault(str(path), {
                "count": 0, "ok": 0, "errors": 0, "server_errors": 0,
                "latencies_ms": [], "max_response_bytes": 0,
            })
            stats["count"] += 1
            total_requests += 1
            latency = _numeric(item.get("latency_ms"))
            if latency is not None:
                stats["latencies_ms"].append(latency)
                all_latencies.append(latency)
            stats["max_response_bytes"] = max(
                stats["max_response_bytes"],
                int(item.get("response_bytes") or 0))
            status = item.get("status")
            server_error = isinstance(status, int) and status >= 500
            if server_error:
                stats["server_errors"] += 1
                total_5xx += 1
            if item.get("ok"):
                stats["ok"] += 1
            else:
                stats["errors"] += 1
                request_errors_this_sample += 1
                total_errors += 1
                record = {
                    "timestamp": sample.get("timestamp"), "path": str(path),
                    "status": status, "error": item.get("error"),
                    "classification": (
                        f"external:{sample_cause}" if sample_cause
                        else "unexplained"),
                }
                if sample_cause is None:
                    unexplained_http_errors.append(record)
                    if server_error:
                        unexplained_5xx.append(record)
        collector_failures = max(
            0, int(http.get("errors") or 0) - request_errors_this_sample -
            len(sample.get("errors") or []))
        for _index in range(collector_failures):
            total_errors += 1
            record = {
                "timestamp": sample.get("timestamp"), "path": "collector",
                "status": None, "error": "collector_error_count",
                "classification": (
                    f"external:{sample_cause}" if sample_cause
                    else "unexplained"),
            }
            if sample_cause is None:
                unexplained_http_errors.append(record)
    endpoint_summary = {}
    for path, stats in sorted(endpoint_stats.items()):
        latencies = stats["latencies_ms"]
        endpoint_summary[path] = {
            "count": stats["count"], "ok": stats["ok"],
            "errors": stats["errors"],
            "server_errors": stats["server_errors"],
            "p50_ms": _percentile(latencies, 0.50),
            "p95_ms": _percentile(latencies, 0.95),
            "p99_ms": _percentile(latencies, 0.99),
            "max_ms": round(max(latencies), 3) if latencies else None,
            "max_response_bytes": stats["max_response_bytes"],
        }
    overall_p95 = _percentile(all_latencies, 0.95)
    overall_max = round(max(all_latencies), 3) if all_latencies else None
    if total_requests == 0:
        failures.append("no_http_requests_observed")
    if overall_p95 is not None and \
            overall_p95 > float(thresholds["max_api_p95_ms"]):
        failures.append(
            f"api_p95_latency_exceeds_threshold:{overall_p95}>"
            f"{thresholds['max_api_p95_ms']}")
    if overall_max is not None and \
            overall_max > float(thresholds["max_api_max_ms"]):
        failures.append(
            f"api_max_latency_exceeds_threshold:{overall_max}>"
            f"{thresholds['max_api_max_ms']}")
    if len(unexplained_http_errors) > int(
            thresholds["max_unexplained_http_errors"]):
        failures.append(
            "unexplained_http_errors:"
            f"{len(unexplained_http_errors)}>"
            f"{thresholds['max_unexplained_http_errors']}")
    if len(unexplained_5xx) > int(thresholds["max_unexplained_5xx"]):
        failures.append(
            f"unexplained_http_5xx:{len(unexplained_5xx)}>"
            f"{thresholds['max_unexplained_5xx']}")
    summary["http"] = {
        "total_requests": total_requests,
        "errors": total_errors,
        "server_errors": total_5xx,
        "error_rate": round(total_errors / total_requests, 6)
            if total_requests else None,
        "unexplained_errors": unexplained_http_errors[:500],
        "unexplained_5xx": unexplained_5xx[:500],
        "overall_p50_ms": _percentile(all_latencies, 0.50),
        "overall_p95_ms": overall_p95,
        "overall_p99_ms": _percentile(all_latencies, 0.99),
        "overall_max_ms": overall_max,
        "endpoints": endpoint_summary,
        "version_values": [],
        "running_revision_values": [],
        "running_version_values": [],
        "owner_service_versions": {},
    }
    summary["read_only_boundary"] = {
        "write_requests": write_requests,
        "methods_used": sorted(methods),
        "get_only": write_requests == 0 and methods <= {"GET"},
        "device_or_service_requests":
            "read-only owner snapshot/health/status GETs only; optional Viewer probe GET",
    }
    if thresholds.get("require_read_only_get_only") and (
            write_requests > 0 or not methods <= {"GET"}):
        failures.append("read_only_boundary_violation")

    global_violations = _owner_violations()
    global_details: list[dict[str, Any]] = []
    all_gaps: list[dict[str, Any]] = []
    classified_events: list[dict[str, Any]] = []
    unhealthy_samples: list[dict[str, Any]] = []
    classified_unhealthy_samples: list[dict[str, Any]] = []
    measurement_db_errors: list[dict[str, Any]] = []
    measurement_db_error_count = 0
    overrun_total = 0
    all_service_versions: set[str] = set()
    total_new_cycles = 0
    total_new_blocks = 0
    total_new_measurements = 0
    owner_summaries: dict[str, Any] = {}

    for cfg in owner_configs:
        device_id = str(cfg.get("device_id"))
        stats: dict[str, Any] = {
            "device_id": device_id,
            "host_label": cfg.get("host_label"),
            "base_url": cfg.get("base_url"),
            "samples": len(samples),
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
                "classified_decreases": [],
                "checkpoint_errors": 0,
            },
            "gaps": [],
            "unexplained_gap_count": 0,
            "classified_gaps": [],
            "unhealthy_samples": [],
            "classified_unhealthy_samples": [],
            "unhealthy_sample_count": 0,
            "restarts": [],
            "restart_count": None,
            "_prev_restart_count": None,
        }

        def add_violation(kind: str, detail: str | None,
                          sample: Mapping[str, Any]) -> None:
            stats["violations"][kind] = stats["violations"].get(kind, 0) + 1
            global_violations[kind] = global_violations.get(kind, 0) + 1
            entry = {
                "timestamp": sample.get("timestamp"),
                "owner": device_id, "kind": kind, "detail": detail,
            }
            if len(stats["violation_details"]) < 50:
                stats["violation_details"].append(entry)
            if len(global_details) < 500:
                global_details.append(entry)

        def merge_violations(source: Mapping[str, Any] | None,
                             endpoint: str,
                             sample: Mapping[str, Any]) -> None:
            if not isinstance(source, Mapping):
                return
            violations = source.get("violations")
            if not isinstance(violations, Mapping):
                add_violation("protocol", f"{endpoint}_violations_missing", sample)
                return
            for kind in _OWNER_VIOLATION_KEYS:
                count = int(violations.get(kind) or 0)
                if count <= 0:
                    continue
                stats["violations"][kind] = (
                    stats["violations"].get(kind, 0) + count)
                global_violations[kind] = global_violations.get(kind, 0) + count
            for detail in source.get("violation_details") or []:
                if not isinstance(detail, Mapping):
                    continue
                entry = {
                    "timestamp": sample.get("timestamp"),
                    "owner": device_id, "endpoint": endpoint,
                    "kind": detail.get("kind"),
                    "detail": detail.get("detail"),
                }
                if len(stats["violation_details"]) < 50:
                    stats["violation_details"].append(entry)
                if len(global_details) < 500:
                    global_details.append(entry)

        seen_owner_ids: set[str] = set()
        seen_catalogue_ids: set[str] = set()
        seen_catalogue_versions: set[str] = set()
        seen_config_digests: set[str] = set()
        seen_service_versions: set[str] = set()
        selected_serials: dict[int, set[str]] = {}
        status_counters_prev: dict[str, tuple[float, float, str | None]] = {}
        status_counter_tracking: dict[str, dict[str, Any]] = {}
        snapshot_energy_prev: dict[str, tuple[float, float]] = {}
        snapshot_energy_tracking: dict[str, dict[str, Any]] = {}
        prev_snapshot: dict[str, Any] | None = None
        dual_was_enabled = False
        max_cycle_gap = float(thresholds["max_cycle_gap_s"])

        for sample in samples:
            epoch_val = sample.get("epoch")
            sample_epoch = (float(epoch_val)
                            if isinstance(epoch_val, (int, float)) else None)
            owners_sample = sample.get("owners")
            owner_entry = (owners_sample.get(device_id)
                           if isinstance(owners_sample, Mapping) else None)
            if not isinstance(owner_entry, Mapping):
                add_violation("protocol", "owner_sample_missing", sample)
                continue
            health = owner_entry.get("health")
            if isinstance(health, Mapping) and health.get("ok"):
                stats["health_samples"] += 1
                merge_violations(health, "health", sample)
                if _nonempty_text(health.get("service_version")):
                    seen_service_versions.add(str(health["service_version"]))
            else:
                stats["health_unavailable_samples"] += 1

            snapshot = owner_entry.get("snapshot")
            if isinstance(snapshot, Mapping) and snapshot.get("ok"):
                stats["snapshot_samples"] += 1
                merge_violations(snapshot, "snapshot", sample)
                if _nonempty_text(snapshot.get("service_version")):
                    seen_service_versions.add(str(snapshot["service_version"]))
                for target_set, field in (
                        (seen_owner_ids, "owner_id"),
                        (seen_catalogue_ids, "catalogue_id"),
                        (seen_catalogue_versions, "catalogue_version"),
                        (seen_config_digests, "config_digest")):
                    if _nonempty_text(snapshot.get(field)):
                        target_set.add(str(snapshot[field]))
                if snapshot.get("overrun") is True:
                    stats["overruns"] += 1
                    overrun_total += 1
                outcomes = snapshot.get("block_outcomes")
                if isinstance(outcomes, Mapping):
                    for name, count in outcomes.items():
                        stats["block_outcomes"][str(name)] = (
                            stats["block_outcomes"].get(str(name), 0) +
                            int(count or 0))
                if snapshot.get("essential_failures"):
                    stats["essential_failure_samples"] += 1
                pcu = snapshot.get("pcu")
                if isinstance(pcu, Mapping) and pcu.get("present") is True:
                    stats["pcu"]["samples"] += 1
                    stats["pcu"]["withheld_blocks"] += int(
                        pcu.get("withheld_count") or 0)
                    stats["pcu"]["verified_blocks"] += int(
                        pcu.get("verified_count") or 0)
                    selected = pcu.get("selected_module")
                    if _positive_int(selected):
                        if int(selected) not in stats["pcu"]["selected_modules"]:
                            stats["pcu"]["selected_modules"].append(int(selected))
                        serial = pcu.get("identity_serial_ascii")
                        if _nonempty_text(serial):
                            serials = selected_serials.setdefault(
                                int(selected), set())
                            serials.add(str(serial).strip())
                    reason = pcu.get("identity_reason")
                    if isinstance(reason, str) and "conflict" in reason:
                        stats["pcu"]["identity_conflict_samples"] += 1
                dual = snapshot.get("pcu_dual")
                if isinstance(dual, Mapping) and dual.get("enabled") is True:
                    modules = dual.get("modules")
                    if isinstance(modules, Mapping):
                        for module_key, module in modules.items():
                            if not isinstance(module, Mapping):
                                continue
                            last_error = module.get("last_error")
                            if last_error and any(
                                    token in str(last_error).lower() for token
                                    in ("serial", "identity", "conflict")):
                                stats["pcu"]["dual_identity_errors"] += 1
                            module_id = module.get("module")
                            serial = module.get("serial_ascii")
                            if _positive_int(module_id) and _nonempty_text(serial) \
                                    and module.get("fresh") is True:
                                selected_serials.setdefault(
                                    int(module_id), set()).add(str(serial).strip())
                    energy = dual.get("energy")
                    if isinstance(energy, Mapping):
                        current_energy_keys: set[str] = set()
                        for module_key, kinds in energy.items():
                            if not isinstance(kinds, Mapping):
                                continue
                            for kind, item in kinds.items():
                                if not isinstance(item, Mapping):
                                    continue
                                value = _numeric(item.get("value_wh"))
                                if value is None:
                                    continue
                                key = f"{module_key}:{kind}"
                                current_energy_keys.add(key)
                                track = snapshot_energy_tracking.setdefault(
                                    key, {
                                        "initial_wh": value, "final_wh": value,
                                        "max_wh": value, "samples": 0})
                                track["final_wh"] = value
                                track["max_wh"] = max(
                                    float(track["max_wh"]), value)
                                track["samples"] += 1
                                previous = snapshot_energy_prev.get(key)
                                if previous is not None and value < previous[0] - 1e-9:
                                    record = {
                                        "timestamp": sample.get("timestamp"),
                                        "counter": f"pcu_dual:{key}",
                                        "previous_wh": previous[0],
                                        "current_wh": value,
                                    }
                                    cause = _annotation_for_range(
                                        previous[1], sample_epoch,
                                        annotation_items)
                                    if cause:
                                        record["classification"] = f"external:{cause}"
                                        stats["energy"]["classified_decreases"].append(record)
                                        classified_events.append({
                                            **record, "owner": device_id,
                                            "kind": "energy_decrease"})
                                    else:
                                        record["classification"] = "unexplained"
                                        stats["energy"]["decreases"].append(record)
                                        add_violation(
                                            "energy_continuity",
                                            f"pcu_dual_counter_decreased:{key}:"
                                            f"{previous[0]}->{value}", sample)
                                snapshot_energy_prev[key] = (
                                    value, sample_epoch
                                    if sample_epoch is not None else 0.0)
                        for missing_key in sorted(
                                set(snapshot_energy_prev) - current_energy_keys):
                            add_violation(
                                "energy_continuity",
                                f"pcu_dual_counter_missing:{missing_key}", sample)
                sequence = snapshot.get("sequence")
                started_epoch = snapshot.get("cycle_started_epoch")
                completed_epoch = snapshot.get("cycle_completed_epoch")
                if sample_epoch is not None and isinstance(
                        completed_epoch, (int, float)) and \
                        completed_epoch > sample_epoch + max(
                            5.0, float(thresholds["max_collector_gap_s"])):
                    add_violation(
                        "missing_timestamps",
                        "snapshot_cycle_completed_timestamp_in_future", sample)
                if isinstance(sequence, int) and not isinstance(sequence, bool) \
                        and isinstance(started_epoch, (int, float)):
                    if prev_snapshot is None:
                        prev_snapshot = {
                            "sequence": int(sequence),
                            "cycle_started_epoch": float(started_epoch),
                            "cycle_completed_epoch": completed_epoch,
                            "outcome": snapshot.get("communication_outcome"),
                            "started_at": snapshot.get("cycle_started_at"),
                        }
                    else:
                        prev_seq = int(prev_snapshot["sequence"])
                        if int(sequence) < prev_seq:
                            add_violation(
                                "protocol",
                                f"snapshot_sequence_regressed:{prev_seq}->{sequence}",
                                sample)
                        elif int(sequence) == prev_seq:
                            if completed_epoch != prev_snapshot.get(
                                    "cycle_completed_epoch"):
                                add_violation(
                                    "protocol",
                                    "snapshot_sequence_reused_with_changed_cycle",
                                    sample)
                        else:
                            delta_seq = int(sequence) - prev_seq
                            stats["new_cycles"] += delta_seq
                            total_new_cycles += delta_seq
                            block_count = int(snapshot.get("block_count") or 0)
                            fresh_blocks = int(
                                snapshot.get("fresh_success_blocks") or 0)
                            stats["new_blocks"] += block_count
                            stats["new_measurements"] += fresh_blocks
                            total_new_blocks += block_count
                            total_new_measurements += fresh_blocks
                            prev_started = float(
                                prev_snapshot["cycle_started_epoch"])
                            dt_cycle = float(started_epoch) - prev_started
                            if dt_cycle < 0:
                                add_violation(
                                    "missing_timestamps",
                                    "snapshot_cycle_started_time_rollback",
                                    sample)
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
                                            if (str(previous_outcome or "") != "success" or
                                                str(current_outcome or "") != "success")
                                            else "unexplained")
                                        estimated_gap = max(
                                            0.0,
                                            dt_cycle - max(0, delta_seq - 1) *
                                            poll_interval)
                                        gap = {
                                            "device_id": device_id,
                                            "owner": device_id,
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
                                                annotation_items)
                                            if cause:
                                                gap["classification"] = (
                                                    f"external:{cause}")
                                        stats["gaps"].append(gap)
                                        all_gaps.append(gap)
                            prev_snapshot = {
                                "sequence": int(sequence),
                                "cycle_started_epoch": float(started_epoch),
                                "cycle_completed_epoch": completed_epoch,
                                "outcome": snapshot.get("communication_outcome"),
                                "started_at": snapshot.get("cycle_started_at"),
                            }
                else:
                    add_violation(
                        "protocol",
                        "snapshot_sequence_or_cycle_started_missing", sample)
            else:
                stats["snapshot_unavailable_samples"] += 1

            # Classify per-sample acquisition health (recorded failures are
            # allowed only when explicitly annotated as external maintenance).
            if isinstance(snapshot, Mapping) and snapshot.get("ok"):
                unhealthy_reasons: list[str] = []
                outcome = snapshot.get("communication_outcome")
                if outcome != "success":
                    unhealthy_reasons.append(f"communication_outcome:{outcome}")
                essential_failures = snapshot.get("essential_failures")
                if isinstance(essential_failures, list) and essential_failures:
                    unhealthy_reasons.append(
                        "essential_failures:" + ",".join(
                            str(item.get("name") if isinstance(item, Mapping)
                                else item)
                            for item in essential_failures))
                dual_summary = snapshot.get("pcu_dual")
                if isinstance(dual_summary, Mapping):
                    if dual_summary.get("enabled") is True:
                        dual_was_enabled = True
                        unhealthy_modules = dual_summary.get(
                            "unhealthy_modules")
                        if isinstance(unhealthy_modules, list) and \
                                unhealthy_modules:
                            unhealthy_reasons.append(
                                "pcu_dual_not_fresh:" + ",".join(
                                    str(item) for item in unhealthy_modules))
                    elif dual_was_enabled:
                        add_violation(
                            "energy_continuity",
                            "pcu_dual_publication_disappeared", sample)
                elif dual_was_enabled:
                    add_violation(
                        "energy_continuity",
                        "pcu_dual_publication_disappeared", sample)
                if unhealthy_reasons:
                    cause = _annotation_for(
                        sample_epoch if sample_epoch is not None else None,
                        annotation_items)
                    record = {
                        "timestamp": sample.get("timestamp"),
                        "owner": device_id,
                        "reasons": unhealthy_reasons,
                        "classification": (
                            f"external:{cause}" if cause else "unexplained"),
                    }
                    if cause:
                        stats["classified_unhealthy_samples"].append(record)
                        classified_unhealthy_samples.append(record)
                    else:
                        stats["unhealthy_samples"].append(record)
                        unhealthy_samples.append(record)

            status = owner_entry.get("status")
            if isinstance(status, Mapping) and status.get("ok"):
                stats["status_samples"] += 1
                merge_violations(status, "status", sample)
                if _nonempty_text(status.get("service_version")):
                    seen_service_versions.add(str(status["service_version"]))
                restart_count = status.get("restart_count")
                if isinstance(restart_count, int) and not isinstance(
                        restart_count, bool):
                    previous_restart_count = stats.get("_prev_restart_count")
                    if previous_restart_count is not None and \
                            restart_count < previous_restart_count:
                        add_violation(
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
                        stats["restarts"].append(event)
                        if not restored:
                            add_violation(
                                "energy_continuity",
                                f"owner_restart_checkpoint_not_restored:"
                                f"{previous_restart_count}->{restart_count}",
                                sample)
                    stats["_prev_restart_count"] = restart_count
                    stats["restart_count"] = restart_count
                summary_db_errors = status.get("summary_db_errors")
                if isinstance(summary_db_errors, int) and summary_db_errors > 0:
                    measurement_db_error_count += summary_db_errors
                    err_record = {
                        "timestamp": sample.get("timestamp"),
                        "owner": device_id,
                        "error": "owner_summary_database_error",
                        "count": summary_db_errors,
                    }
                    stats.setdefault("db_errors", []).append(err_record)
                    measurement_db_errors.append(err_record)
                status_sequence = status.get("sequence")
                snapshot_sequence = (snapshot.get("sequence")
                                     if isinstance(snapshot, Mapping) else None)
                if isinstance(status_sequence, int) and \
                        isinstance(snapshot_sequence, int) and \
                        status_sequence < snapshot_sequence:
                    add_violation(
                        "protocol",
                        f"status_sequence_behind_snapshot:{status_sequence}<"
                        f"{snapshot_sequence}", sample)
                if isinstance(snapshot, Mapping):
                    status_generated = status.get("generated_epoch")
                    snapshot_completed = snapshot.get("cycle_completed_epoch")
                    if isinstance(status_generated, (int, float)) and \
                            isinstance(snapshot_completed, (int, float)) and \
                            status_generated < snapshot_completed - 0.001:
                        add_violation(
                            "protocol",
                            "status_generated_before_snapshot_completed", sample)
                checkpoint = status.get("checkpoint_recovery")
                if isinstance(checkpoint, Mapping) and (
                        checkpoint.get("severity") == "error" or
                        checkpoint.get("status") not in (
                            "absent", "loaded_v2", "legacy_v1")):
                    stats["energy"]["checkpoint_errors"] += 1
                current_counter_names = set()
                counters = status.get("energy_counters")
                if isinstance(counters, Mapping):
                    stats["energy"]["samples"] += 1
                    for name, item in counters.items():
                        if not isinstance(item, Mapping):
                            continue
                        value = _numeric(item.get("value_wh"))
                        if value is None:
                            continue
                        name = str(name)
                        current_counter_names.add(name)
                        track = status_counter_tracking.setdefault(name, {
                            "initial_wh": value, "final_wh": value,
                            "max_wh": value, "samples": 0})
                        track["final_wh"] = value
                        track["max_wh"] = max(float(track["max_wh"]), value)
                        track["samples"] += 1
                        previous = status_counters_prev.get(name)
                        if previous is not None and value < previous[0] - 1e-9:
                            record = {
                                "timestamp": sample.get("timestamp"),
                                "counter": name,
                                "previous_wh": previous[0],
                                "current_wh": value,
                            }
                            cause = _annotation_for_range(
                                previous[1], sample_epoch, annotation_items)
                            if cause:
                                record["classification"] = f"external:{cause}"
                                stats["energy"]["classified_decreases"].append(record)
                                classified_events.append({
                                    **record, "owner": device_id,
                                    "kind": "energy_decrease"})
                            else:
                                record["classification"] = "unexplained"
                                stats["energy"]["decreases"].append(record)
                                add_violation(
                                    "energy_continuity",
                                    f"counter_decreased:{name}:"
                                    f"{previous[0]}->{value}", sample)
                        status_counters_prev[name] = (
                            value,
                            sample_epoch if sample_epoch is not None else 0.0,
                            item.get("last_sample_at"))
                    for missing_counter in sorted(
                            set(status_counters_prev) - current_counter_names):
                        add_violation(
                            "energy_continuity",
                            f"counter_missing:{missing_counter}", sample)
            else:
                stats["status_unavailable_samples"] += 1

        # Per-owner trailing silence and annotation classification.
        trailing_reference = pre.get("planned_end_epoch")
        if not isinstance(trailing_reference, (int, float)):
            trailing_reference = (
                float(samples[-1]["epoch"]) if samples and
                isinstance(samples[-1].get("epoch"), (int, float)) else None)
        if prev_snapshot is not None and trailing_reference is not None:
            previous_epoch = float(prev_snapshot["cycle_started_epoch"])
            trailing_gap = float(trailing_reference) - previous_epoch
            if trailing_gap > max_cycle_gap:
                outcome = prev_snapshot.get("outcome")
                classified = (
                    "recorded_communication_failure"
                    if str(outcome or "") != "success" else "unexplained")
                gap = {
                    "device_id": device_id,
                    "owner": device_id,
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
                        annotation_items)
                    if cause:
                        gap["classification"] = f"external:{cause}"
                stats["gaps"].append(gap)
                all_gaps.append(gap)

        for module_id, serials in selected_serials.items():
            stats["pcu"]["identity_serials"][str(module_id)] = sorted(serials)
            if len(serials) > 1:
                stats["pcu"]["identity_changes"] += len(serials) - 1
                # Serial identity changes are fail-closed attribution violations.
                for extra_serial in sorted(serials)[1:]:
                    sample_for_violation = samples[-1]
                    add_violation_for_owner = {
                        "timestamp": sample_for_violation.get("timestamp"),
                        "owner": device_id,
                        "kind": "pcu_attribution",
                        "detail": (
                            f"pcu_serial_identity_changed:{module_id}:"
                            f"{extra_serial}"),
                    }
                    stats["violations"]["pcu_attribution"] = (
                        stats["violations"].get("pcu_attribution", 0) + 1)
                    global_violations["pcu_attribution"] = (
                        global_violations.get("pcu_attribution", 0) + 1)
                    if len(stats["violation_details"]) < 50:
                        stats["violation_details"].append(add_violation_for_owner)
                    if len(global_details) < 500:
                        global_details.append(add_violation_for_owner)

        if len(seen_service_versions) > 1:
            failures.append(f"owner_service_version_changed:{device_id}")
        for field, values in (
                ("owner_id", seen_owner_ids),
                ("catalogue_id", seen_catalogue_ids),
                ("catalogue_version", seen_catalogue_versions),
                ("config_digest", seen_config_digests)):
            if len(values) > 1:
                failures.append(
                    f"owner_configuration_changed:{device_id}:{field}")
        all_service_versions.update(seen_service_versions)
        stats["service_versions"] = sorted(seen_service_versions)
        stats["owner_ids"] = sorted(seen_owner_ids)
        stats["catalogue_ids"] = sorted(seen_catalogue_ids)
        stats["catalogue_versions"] = sorted(seen_catalogue_versions)
        stats["config_digests"] = sorted(seen_config_digests)
        stats["energy"]["counters"] = status_counter_tracking
        stats["energy"]["snapshot_pcu_dual_counters"] = snapshot_energy_tracking
        stats["gaps"] = stats["gaps"][:1000]
        unexplained = [
            gap for gap in stats["gaps"]
            if gap.get("classification") == "unexplained"]
        stats["unexplained_gap_count"] = len(unexplained)
        stats["classified_gaps"] = [
            gap for gap in stats["gaps"]
            if gap.get("classification") != "unexplained"]
        stats.pop("_prev_restart_count", None)
        stats["pcu"]["dual_identity_errors_detail_count"] = int(
            stats["violations"].get("pcu_attribution") or 0)
        stats["unhealthy_sample_count"] = len(stats["unhealthy_samples"])
        stats["unhealthy_samples"] = stats["unhealthy_samples"][:500]
        stats["classified_unhealthy_samples"] = (
            stats["classified_unhealthy_samples"][:500])
        stats["restarts"] = stats["restarts"][:100]
        owner_summaries[device_id] = stats
        if thresholds.get("require_enabled_device"):
            if stats["snapshot_samples"] == 0:
                failures.append(f"owner_snapshot_not_sampled:{device_id}")
            if stats["status_samples"] == 0:
                failures.append(f"owner_status_not_sampled:{device_id}")
            if stats["health_samples"] == 0:
                failures.append(f"owner_health_not_sampled:{device_id}")
        if thresholds.get("require_device_latest") and \
                stats["snapshot_samples"] == 0:
            failures.append(f"device_latest_not_sampled:{device_id}")
        if acceptance_eligible and stats["new_cycles"] == 0:
            failures.append(f"no_new_acquisition_cycles_observed:{device_id}")
        if acceptance_eligible and stats["new_measurements"] == 0:
            failures.append(f"no_new_measurements_observed:{device_id}")

    summary["owners"] = owner_summaries
    summary["http"]["version_values"] = sorted(all_service_versions)
    summary["http"]["owner_service_versions"] = {
        device_id: item.get("service_versions") or []
        for device_id, item in owner_summaries.items()
    }
    if thresholds.get("require_version_consistency") and \
            len(all_service_versions) > 1:
        failures.append("owner_service_versions_inconsistent")
    if thresholds.get("require_managed_revision"):
        if not all_service_versions:
            failures.append("owner_service_version_missing")
        for device_id, item in owner_summaries.items():
            versions = item.get("service_versions") or []
            if not versions:
                failures.append(f"owner_service_version_missing:{device_id}")
            elif any(version != __version__ for version in versions):
                failures.append(
                    f"owner_service_version_mismatch:{device_id}:"
                    f"{','.join(versions)}!={__version__}")

    # --- Measurement integrity, gaps and liveness -------------------------
    measurement = _empty_measurement_status()
    measurement["owner_snapshots"] = True
    measurement["new_cycles"] = total_new_cycles
    measurement["new_blocks"] = total_new_blocks
    measurement["new_measurements"] = total_new_measurements
    for kind in _OWNER_VIOLATION_KEYS:
        if kind in measurement["violations"]:
            measurement["violations"][kind] = global_violations[kind]
        else:
            measurement["violations"][kind] = global_violations[kind]
    measurement["storage_errors"] = global_violations["storage_errors"]
    measurement["decode_errors"] = 0
    measurement["overruns"] = overrun_total
    measurement["gaps"] = all_gaps[:1000]
    unexplained_gaps = [
        gap for gap in all_gaps
        if gap.get("classification") == "unexplained"]
    measurement["unexplained_gap_count"] = len(unexplained_gaps)
    measurement["classified_gaps"] = [
        gap for gap in all_gaps
        if gap.get("classification") != "unexplained"]
    measurement["classified_events"] = classified_events[:500]
    measurement["violation_details"] = global_details[:500]
    measurement["db_errors"] = measurement_db_errors[:500]
    measurement["api_latest_missing_raw"] = 0
    measurement["api_latest_missing_provenance"] = 0
    measurement["api_latest_success_without_measurements"] = 0
    summary["measurement"] = measurement
    summary["devices"] = {
        "unhealthy_samples": unhealthy_samples[:500],
        "unhealthy_sample_count": len(unhealthy_samples),
        "classified_unhealthy_samples": classified_unhealthy_samples[:500],
        "enabled_device_ids": sorted(owner_summaries),
    }
    if len(unhealthy_samples) > int(
            thresholds["max_unexplained_device_unhealthy_samples"]):
        failures.append(
            "unexplained_device_unhealthy_samples:"
            f"{len(unhealthy_samples)}>"
            f"{thresholds['max_unexplained_device_unhealthy_samples']}")

    if global_violations["protocol"] > 0:
        failures.append(
            f"owner_protocol_violations:{global_violations['protocol']}")
    if global_violations["read_only_boundary"] > 0:
        failures.append(
            "owner_read_only_boundary_violation:"
            f"{global_violations['read_only_boundary']}")
    if global_violations["essential_unavailable"] > 0:
        failures.append(
            "essential_unavailable_violations:"
            f"{global_violations['essential_unavailable']}")
    if global_violations["pcu_attribution"] > 0:
        failures.append(
            f"pcu_attribution_violations:{global_violations['pcu_attribution']}")
    if global_violations["energy_continuity"] > 0:
        failures.append(
            f"energy_continuity_violations:{global_violations['energy_continuity']}")
    if int(global_violations.get("provenance", 0)) > int(
            thresholds["max_provenance_violations"]):
        failures.append("measurement_provenance_violations")
    if int(global_violations.get("missing_timestamps", 0)) > int(
            thresholds["max_missing_timestamps"]):
        failures.append("measurement_missing_timestamps")
    raw_decode_violations = (
        int(global_violations.get("success_missing_raw", 0)) +
        int(global_violations.get("invalid_raw_words_json", 0)) +
        int(global_violations.get("failed_block_decode_success", 0)) +
        int(global_violations.get("failed_block_has_measurement", 0)) +
        int(global_violations.get("success_decode_not_attempted", 0)))
    if raw_decode_violations > 0:
        failures.append("measurement_raw_decode_integrity_violations")
    if int(global_violations.get("storage_errors", 0)) > int(
            thresholds["max_storage_errors"]):
        failures.append(
            f"measurement_storage_errors:{global_violations['storage_errors']}>"
            f"{thresholds['max_storage_errors']}")
    if measurement["decode_errors"] > int(thresholds["max_decode_errors"]):
        failures.append(
            f"measurement_decode_errors:{measurement['decode_errors']}>"
            f"{thresholds['max_decode_errors']}")
    if measurement_db_error_count > int(
            thresholds["max_measurement_db_errors"]):
        failures.append(
            f"measurement_database_errors:{measurement_db_error_count}>"
            f"{thresholds['max_measurement_db_errors']}")
    if overrun_total > int(thresholds["max_overruns"]):
        failures.append(
            f"acquisition_overruns:{overrun_total}>"
            f"{thresholds['max_overruns']}")
    if len(unexplained_gaps) > int(thresholds["max_unexplained_gaps"]):
        failures.append(
            f"unexplained_measurement_gaps:{len(unexplained_gaps)}>"
            f"{thresholds['max_unexplained_gaps']}")
    if thresholds.get("require_enabled_device") and not owner_summaries:
        failures.append("no_enabled_devices_observed")
    if thresholds.get("require_measurement_database"):
        if not owner_configs:
            failures.append("measurement_database_not_configured")
        for cfg in owner_configs:
            if not cfg.get("databases"):
                failures.append(
                    "measurement_database_not_configured:"
                    f"{cfg.get('device_id')}")
    if acceptance_eligible and total_new_cycles == 0:
        failures.append("no_new_acquisition_cycles_observed")
    if acceptance_eligible and total_new_measurements == 0:
        failures.append("no_new_measurements_observed")

    # --- Owner-specific resource/storage monitoring -----------------------
    resource_missing: list[dict[str, Any]] = []
    monitoring_missing_total = 0
    owner_resource_summaries: dict[str, Any] = {}
    warmup = float(thresholds["rss_warmup_s"])
    start_epoch = float(pre.get("start_epoch") or 0)
    for cfg in owner_configs:
        device_id = str(cfg.get("device_id"))
        expected_watch = [str(item) for item in (cfg.get("watch_paths") or [])]
        expected_db = [str(item) for item in (cfg.get("databases") or [])]
        process_samples: list[dict[str, Any]] = []
        process_missing_unannotated: list[dict[str, Any]] = []
        process_missing_classified: list[dict[str, Any]] = []
        fs_samples: dict[str, list[dict[str, Any]]] = {}
        db_samples: dict[str, list[dict[str, Any]]] = {}
        for sample in samples:
            resources = sample.get("resources")
            owner_res = (resources.get("owners", {}).get(device_id)
                         if isinstance(resources, Mapping) and
                         isinstance(resources.get("owners"), Mapping)
                         else None)
            if not isinstance(owner_res, Mapping):
                monitoring_missing_total += 1
                if len(resource_missing) < 100:
                    resource_missing.append({
                        "timestamp": sample.get("timestamp"),
                        "owner": device_id, "missing_paths": ["owner_resources"],
                    })
                continue
            process = owner_res.get("process")
            sample_epoch = sample.get("epoch")
            if isinstance(process, Mapping):
                restart_count = None
                owner_sample = (sample.get("owners", {}).get(device_id)
                                if isinstance(sample.get("owners"), Mapping)
                                else None)
                if isinstance(owner_sample, Mapping):
                    status = owner_sample.get("status")
                    if isinstance(status, Mapping):
                        restart_count = status.get("restart_count")
                process_samples.append({
                    "epoch": sample_epoch,
                    "restart_count": restart_count,
                    **dict(process)})
            else:
                cause = _annotation_for(
                    float(sample_epoch)
                    if isinstance(sample_epoch, (int, float)) else None,
                    annotation_items)
                record = {
                    "timestamp": sample.get("timestamp"),
                    "owner": device_id,
                    "classification": (
                        f"external:{cause}" if cause else "unexplained"),
                }
                if cause:
                    process_missing_classified.append(record)
                else:
                    process_missing_unannotated.append(record)
            sample_fs_paths = set()
            for item in owner_res.get("filesystems") or ():
                if isinstance(item, Mapping) and item.get("path"):
                    path = str(item["path"])
                    sample_fs_paths.add(path)
                    fs_samples.setdefault(path, []).append(dict(item))
            sample_db_paths = set()
            for item in owner_res.get("databases") or ():
                if isinstance(item, Mapping) and item.get("path"):
                    path = str(item["path"])
                    sample_db_paths.add(path)
                    db_samples.setdefault(path, []).append(dict(item))
            missing_paths = (
                [path for path in expected_watch
                 if path not in sample_fs_paths] +
                [path for path in expected_db if path not in sample_db_paths])
            if missing_paths:
                monitoring_missing_total += 1
                if len(resource_missing) < 100:
                    resource_missing.append({
                        "timestamp": sample.get("timestamp"),
                        "owner": device_id, "missing_paths": missing_paths,
                    })
        pid_configured = bool(
            isinstance(cfg.get("pid"), int) or
            (isinstance(cfg.get("pid_file"), str) and
             bool(cfg.get("pid_file").strip())))
        owner_res_summary: dict[str, Any] = {
            "host_label": cfg.get("host_label"),
            "target_pid": cfg.get("pid"),
            "target_pid_file": cfg.get("pid_file"),
            "target_pid_source": (
                "pid_file" if cfg.get("pid_file") else
                "explicit" if isinstance(cfg.get("pid"), int) else None),
            "process_samples": len(process_samples),
            "process_missing_classified": process_missing_classified[:100],
            "process_missing_unannotated": process_missing_unannotated[:100],
        }
        if thresholds.get("require_target_pid") and not pid_configured:
            failures.append(f"target_pid_not_configured:{device_id}")
        if thresholds.get("require_process_metrics"):
            if not process_samples and not process_missing_classified:
                failures.append(f"process_resource_metrics_missing:{device_id}")
            elif process_missing_unannotated:
                failures.append(
                    f"process_resource_metrics_missing_for_samples:"
                    f"{device_id}:{len(process_missing_unannotated)}")
            incomplete = [
                item for item in process_samples
                if not all(isinstance(item.get(key), (int, float)) and
                           not isinstance(item.get(key), bool)
                           for key in ("rss_bytes", "threads", "fds"))]
            if incomplete:
                failures.append(
                    f"process_resource_metrics_incomplete:{device_id}:"
                    f"{len(incomplete)}")
        if process_samples:
            segments: list[list[dict[str, Any]]] = []
            current_segment: list[dict[str, Any]] = []
            previous_identity: Any = object()
            for item in process_samples:
                identity = (item.get("restart_count"), item.get("pid"))
                if current_segment and identity != previous_identity:
                    segments.append(current_segment)
                    current_segment = []
                current_segment.append(item)
                previous_identity = identity
            if current_segment:
                segments.append(current_segment)
            segment_summaries: list[dict[str, Any]] = []
            for segment_index, segment in enumerate(segments):
                after_warmup = [
                    item for item in segment
                    if isinstance(item.get("epoch"), (int, float)) and
                    float(item["epoch"]) >= start_epoch + warmup]
                evaluated = after_warmup if after_warmup else segment
                baseline = evaluated[0]
                complete_evaluated = [
                    item for item in evaluated
                    if all(isinstance(item.get(key), (int, float))
                           for key in ("rss_bytes", "threads", "fds"))]
                rss_values = [
                    int(item["rss_bytes"]) for item in complete_evaluated]
                baseline_rss = int(baseline.get("rss_bytes") or 0)
                max_rss = max(rss_values) if rss_values else baseline_rss
                growth_ratio = ((max_rss - baseline_rss) / baseline_rss
                                if baseline_rss > 0 else 0.0)
                threads_values = [
                    int(item["threads"]) for item in complete_evaluated]
                fd_values = [
                    int(item["fds"]) for item in complete_evaluated]
                baseline_threads = int(baseline.get("threads") or 0)
                baseline_fds = int(baseline.get("fds") or 0)
                max_thread_growth = max(
                    [value - baseline_threads
                     for value in threads_values] or [0])
                max_fd_growth = max(
                    [value - baseline_fds for value in fd_values] or [0])
                segment_summary = {
                    "segment": segment_index,
                    "pids": sorted({
                        int(item.get("pid"))
                        for item in complete_evaluated
                        if isinstance(item.get("pid"), int)}),
                    "baseline_timestamp": (
                        _utc_iso(float(baseline["epoch"]))
                        if isinstance(baseline.get("epoch"), (int, float))
                        else None),
                    "warmup_samples_excluded":
                        len(segment) - len(evaluated),
                    "baseline_rss_bytes": baseline_rss,
                    "max_rss_bytes": max_rss,
                    "final_rss_bytes": rss_values[-1] if rss_values else None,
                    "rss_growth_ratio": round(growth_ratio, 6),
                    "baseline_threads": baseline_threads,
                    "max_threads":
                        max(threads_values) if threads_values else None,
                    "max_thread_growth": max_thread_growth,
                    "baseline_fds": baseline_fds,
                    "max_fds": max(fd_values) if fd_values else None,
                    "max_fd_growth": max_fd_growth,
                }
                segment_summaries.append(segment_summary)
                suffix = "" if segment_index == 0 else f":segment{segment_index}"
                if complete_evaluated:
                    if growth_ratio > float(
                            thresholds["max_rss_growth_ratio"]):
                        failures.append(
                            f"rss_growth_exceeds_threshold:{device_id}{suffix}:"
                            f"{growth_ratio:.4f}>"
                            f"{thresholds['max_rss_growth_ratio']}")
                    if max_thread_growth > int(
                            thresholds["max_thread_growth"]):
                        failures.append(
                            f"thread_growth_exceeds_threshold:{device_id}{suffix}:"
                            f"{max_thread_growth}>"
                            f"{thresholds['max_thread_growth']}")
                    if max_fd_growth > int(thresholds["max_fd_growth"]):
                        failures.append(
                            f"fd_growth_exceeds_threshold:{device_id}{suffix}:"
                            f"{max_fd_growth}>{thresholds['max_fd_growth']}")
            owner_res_summary["process"] = segment_summaries[0]
            owner_res_summary["process_segments"] = segment_summaries
        filesystem_summary: dict[str, Any] = {}
        for path, items in sorted(fs_samples.items()):
            def _available(item: Mapping[str, Any]) -> int:
                if isinstance(item.get("available_bytes"), (int, float)):
                    return int(item["available_bytes"])
                if isinstance(item.get("free_bytes"), (int, float)):
                    return int(item["free_bytes"])
                return 0
            minimum_free = min(_available(item) for item in items)
            maximum_total = max(
                int(item.get("total_bytes") or 0) for item in items)
            reserve = max(
                int(thresholds["min_free_bytes"]),
                int(float(thresholds["min_free_fraction"]) * maximum_total))
            filesystem_summary[path] = {
                "minimum_available_bytes": minimum_free,
                "total_bytes": maximum_total,
                "required_reserve_bytes": reserve,
            }
            if minimum_free < reserve:
                failures.append(
                    f"disk_reserve_below_required:{device_id}:{path}:"
                    f"{minimum_free}<{reserve}")
        for expected_path in expected_watch:
            if expected_path not in fs_samples and not any(
                    expected_path in item.get("missing_paths", [])
                    for item in resource_missing
                    if item.get("owner") == device_id):
                failures.append(
                    f"filesystem_metrics_missing:{device_id}:{expected_path}")
        owner_res_summary["filesystems"] = filesystem_summary
        database_summary: dict[str, Any] = {}
        for path, items in sorted(db_samples.items()):
            sizes = [int(item.get("bytes") or 0) for item in items]
            wal_sizes = [int(item.get("wal_bytes") or 0) for item in items]
            baseline_size = sizes[0] if sizes else 0
            max_size = max(sizes) if sizes else 0
            growth_bytes = max(0, max_size - baseline_size)
            allowed_growth = max(
                int(float(thresholds["max_database_growth_fraction"]) *
                    baseline_size),
                int(thresholds["max_database_growth_bytes"]))
            max_wal = max(wal_sizes) if wal_sizes else 0
            database_summary[path] = {
                "baseline_bytes": baseline_size,
                "max_bytes": max_size,
                "growth_bytes": growth_bytes,
                "allowed_growth_bytes": allowed_growth,
                "max_wal_bytes": max_wal,
            }
            if growth_bytes > allowed_growth:
                failures.append(
                    f"database_growth_exceeds_threshold:{device_id}:{path}:"
                    f"{growth_bytes}>{allowed_growth}")
            if max_wal > int(thresholds["max_wal_bytes"]):
                failures.append(
                    f"database_wal_exceeds_threshold:{device_id}:{path}:"
                    f"{max_wal}>{thresholds['max_wal_bytes']}")
        for expected_database in expected_db:
            if expected_database not in db_samples and not any(
                    expected_database in item.get("missing_paths", [])
                    for item in resource_missing
                    if item.get("owner") == device_id):
                failures.append(
                    f"database_metrics_missing:{device_id}:{expected_database}")
        owner_res_summary["databases"] = database_summary
        owner_resource_summaries[device_id] = owner_res_summary
    retention_failures: list[dict[str, Any]] = []
    retention_age_failures: list[dict[str, Any]] = []
    retention_observed_samples = 0
    retention_missing_samples = 0
    retention_state_configured = bool(pre.get("retention_state"))
    retention_age_limit = thresholds.get("max_retention_success_age_s")
    for sample in samples:
        resources = sample.get("resources")
        retention = (resources.get("retention")
                     if isinstance(resources, Mapping) else None)
        if retention_state_configured and not (
                isinstance(retention, Mapping) and retention.get("exists")):
            retention_missing_samples += 1
        if isinstance(retention, Mapping) and retention.get("exists"):
            retention_observed_samples += 1
            if retention.get("error") or retention.get("last_error") or \
                    retention.get("backlog") is True or \
                    int(retention.get("consecutive_failures") or 0) > 0:
                retention_failures.append({
                    "timestamp": sample.get("timestamp"),
                    "state": dict(retention),
                })
            elif retention_age_limit is not None:
                success_epoch = _parse_iso(retention.get("last_success_at"))
                sample_epoch = sample.get("epoch")
                if success_epoch is None or not isinstance(
                        sample_epoch, (int, float)) or \
                        float(sample_epoch) - success_epoch > float(
                            retention_age_limit):
                    retention_age_failures.append({
                        "timestamp": sample.get("timestamp"),
                        "last_success_at": retention.get("last_success_at"),
                        "max_age_s": float(retention_age_limit),
                    })
    if monitoring_missing_total > int(
            thresholds["max_monitoring_missing_samples"]):
        failures.append(
            f"monitoring_metrics_missing_samples:"
            f"{monitoring_missing_total}>"
            f"{thresholds['max_monitoring_missing_samples']}")
    resource_summary = {
        "process_samples": sum(
            int(item.get("process_samples") or 0)
            for item in owner_resource_summaries.values()),
        "target_pid": None,
        "target_pid_source": "per_owner",
        "target_is_observer_self": False,
        "owners": owner_resource_summaries,
        "monitoring_missing_samples": resource_missing[:100],
        "retention_failure_samples": len(retention_failures),
        "retention_failures": retention_failures[:100],
        "retention_age_failures": retention_age_failures[:100],
        "retention_observed_samples": retention_observed_samples,
        "retention_missing_samples": retention_missing_samples,
    }
    if retention_state_configured and retention_observed_samples == 0:
        failures.append("retention_state_missing")
    elif retention_missing_samples > int(
            thresholds["max_monitoring_missing_samples"]):
        failures.append(
            f"retention_state_missing_samples:{retention_missing_samples}>"
            f"{thresholds['max_monitoring_missing_samples']}")
    if len(retention_failures) > int(
            thresholds["max_retention_failure_samples"]):
        failures.append(
            f"retention_failure_samples:{len(retention_failures)}>"
            f"{thresholds['max_retention_failure_samples']}")
    if len(retention_age_failures) > int(
            thresholds["max_retention_failure_samples"]):
        failures.append(
            f"retention_last_success_age_exceeded:{len(retention_age_failures)}")
    if thresholds.get("require_target_pid") and any(
            not (isinstance(cfg.get("pid"), int) or
                 (isinstance(cfg.get("pid_file"), str) and
                  bool(cfg.get("pid_file").strip())))
            for cfg in owner_configs) and not any(
                item.startswith("target_pid_not_configured")
                for item in failures):
        failures.append("target_pid_not_configured")
    summary["resources"] = resource_summary

    # --- Optional Viewer availability (informational, never acceptance gate) ---
    viewer_cfg = pre.get("viewer")
    if not isinstance(viewer_cfg, Mapping):
        summary["viewer"] = {"configured": False}
    else:
        available_samples = 0
        version_values: set[str] = set()
        outages: list[dict[str, Any]] = []
        current_outage: dict[str, Any] | None = None
        recovered_after_outage = False
        for sample in samples:
            probe = sample.get("viewer")
            ok = isinstance(probe, Mapping) and probe.get("available") is True
            if ok:
                available_samples += 1
                if isinstance(probe.get("version"), str) and                         probe.get("version").strip():
                    version_values.add(probe["version"])
                if current_outage is not None:
                    outages.append(current_outage)
                    current_outage = None
                    recovered_after_outage = True
            else:
                if current_outage is None:
                    current_outage = {
                        "start": sample.get("timestamp"),
                        "start_epoch": sample.get("epoch"),
                        "end": sample.get("timestamp"),
                        "end_epoch": sample.get("epoch"),
                        "samples": 0,
                        "last_error": (
                            probe.get("error")
                            if isinstance(probe, Mapping) else None),
                    }
                current_outage["samples"] += 1
                current_outage["end"] = sample.get("timestamp")
                current_outage["end_epoch"] = sample.get("epoch")
        if current_outage is not None:
            outages.append(current_outage)
        summary["viewer"] = {
            "configured": True,
            "url": viewer_cfg.get("url"),
            "required": False,
            "samples": len(samples),
            "available_samples": available_samples,
            "unavailable_samples": max(0, len(samples) - available_samples),
            "availability_ratio": (
                round(available_samples / len(samples), 6)
                if samples else None),
            "outages": outages[:100],
            "recovered_after_outage": recovered_after_outage,
            "version_values": sorted(version_values),
        }

    # --- Recovery validation ---------------------------------------------
    recovery_start = recovery_end = None
    for label in ("recovery-start", "recovery-end"):
        candidate = directory / f"{label}.json"
        if candidate.is_file():
            try:
                value = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                value = {"ok": False, "errors": [f"{label}_unreadable"]}
            if label == "recovery-start":
                recovery_start = value
            else:
                recovery_end = value
    owner_checkpoints = [
        {"device_id": cfg.get("device_id"),
         "path": cfg.get("checkpoint_path")}
        for cfg in owner_configs if cfg.get("checkpoint_path")
    ]
    recovery_configured = bool(
        pre.get("databases") or pre.get("backup_manifest") or
        owner_checkpoints)
    summary["recovery"] = {
        "configured": recovery_configured,
        "required": bool(pre.get("validate_recovery")),
        "start": recovery_start,
        "end": recovery_end,
        "owner_databases": {
            str(cfg.get("device_id")): list(cfg.get("databases") or [])
            for cfg in owner_configs
        },
        "owner_checkpoints": owner_checkpoints,
    }
    if thresholds.get("require_recovery_validation"):
        missing_recovery_inputs = [
            str(cfg.get("device_id")) for cfg in owner_configs
            if not cfg.get("databases") or not cfg.get("checkpoint_path")
        ]
        if not pre.get("validate_recovery") or not recovery_configured or \
                missing_recovery_inputs:
            failures.append("recovery_validation_not_configured")
        for missing_device in missing_recovery_inputs:
            failures.append(
                f"owner_recovery_inputs_missing:{missing_device}")
    if pre.get("profile") == "7d" and \
            thresholds.get("require_backup_manifest_for_7d") and \
            not pre.get("backup_manifest"):
        failures.append("backup_manifest_required_for_7d_acceptance")
    if pre.get("validate_recovery") and recovery_configured:
        if not isinstance(recovery_start, Mapping) or \
                recovery_start.get("ok") is not True:
            failures.append("recovery_start_validation_failed")
        if not isinstance(recovery_end, Mapping) or \
                recovery_end.get("ok") is not True:
            failures.append("recovery_end_validation_failed")

    summary["failures"] = failures
    summary["ok"] = not failures
    if write_summary:
        _private_json_write(directory / "summary.json", summary)
    return summary


def evaluate_run(
        run_dir: str | Path, *,
        annotations: Sequence[Mapping[str, Any]] | None = None,
        write_summary: bool = True) -> dict[str, Any]:
    """Recompute a pass/fail summary from persisted observation evidence."""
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
    samples, malformed = _sample_lines(samples_path)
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
    if not isinstance(raw_thresholds, Mapping):
        thresholds = dict(DEFAULT_THRESHOLDS)
        failures.append("thresholds_invalid:not_object")
    else:
        try:
            normalized = load_thresholds(
                overrides={**DEFAULT_THRESHOLDS, **dict(raw_thresholds)})
        except AcceptanceError as exc:
            thresholds = dict(DEFAULT_THRESHOLDS)
            failures.append(f"thresholds_invalid:{exc}")
        else:
            thresholds = normalized
            if _canonical_sha256(normalized) != pre.get("thresholds_sha256"):
                failures.append(
                    "thresholds_document_does_not_match_pre_registration")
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
    annotation_items = []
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
    summary: dict[str, Any] = {
        "contract": SUMMARY_CONTRACT,
        "run_id": pre.get("run_id"),
        "profile": profile,
        "acceptance_eligible": acceptance_eligible,
        "started_at": pre.get("started_at"),
        "planned_end_at": pre.get("planned_end_at"),
        "duration_seconds": pre.get("duration_seconds"),
        "interval_seconds": pre.get("interval_seconds"),
        "base_url": pre.get("base_url"),
        "architecture": pre.get("architecture",
                                ARCHITECTURE_VIEWER_SQLITE),
        "thresholds": thresholds,
        "thresholds_sha256": pre.get("thresholds_sha256"),
        "annotations": annotation_items,
        "ok": False,
        "failures": failures,
        "evidence": {
            "samples": len(samples),
            "malformed_sample_lines": malformed,
            "pre_registration_file": str(pre_path),
            "samples_file": str(samples_path),
        },
        "observation": {},
        "http": {},
        "resources": {},
        "measurement": _empty_measurement_status(),
        "recovery": {},
        "read_only_boundary": {},
    }
    if summary["architecture"] not in (
            ARCHITECTURE_VIEWER_SQLITE, ARCHITECTURE_OWNER_SNAPSHOTS):
        failures.append(
            f"architecture_invalid:{summary['architecture']!r}")
        summary["ok"] = False
        if write_summary:
            _private_json_write(directory / "summary.json", summary)
        return summary
    if "thresholds_invalid" in " ".join(failures) or \
            "thresholds_document_does_not_match_pre_registration" in failures:
        # Invalid/tampered threshold evidence cannot be evaluated safely; fail
        # closed with a machine-readable summary instead of raising KeyError.
        summary["ok"] = False
        if write_summary:
            _private_json_write(directory / "summary.json", summary)
        return summary
    if malformed:
        failures.append(f"malformed_sample_lines:{malformed}")
    if not samples:
        failures.append("no_observation_samples")
        summary["ok"] = False
        if write_summary:
            _private_json_write(directory / "summary.json", summary)
        return summary
    mismatch_samples = sum(
        1 for sample in samples
        if sample.get("thresholds_sha256") not in (
            None, pre.get("thresholds_sha256")))
    if mismatch_samples:
        failures.append(f"sample_thresholds_mismatch:{mismatch_samples}")

    timestamps = [float(sample["epoch"]) for sample in samples
                  if isinstance(sample.get("epoch"), (int, float))]
    if any(current <= previous
           for previous, current in zip(timestamps, timestamps[1:])):
        failures.append("non_monotonic_sample_timestamps")
    first_epoch = min(timestamps) if timestamps else None
    last_epoch = max(timestamps) if timestamps else None
    planned_end = pre.get("planned_end_epoch")
    if first_epoch is not None and last_epoch is not None:
        observed_seconds = last_epoch - first_epoch
    else:
        observed_seconds = 0.0
    if isinstance(planned_end, (int, float)):
        tolerance = max(float(pre.get("interval_seconds") or 1.0) * 2.0, 1.0)
        if last_epoch is None or \
                float(planned_end) - last_epoch > tolerance:
            failures.append("observation_ended_early")
        if first_epoch is not None and first_epoch - float(pre.get("start_epoch") or 0) > tolerance:
            failures.append("observation_started_late")
    collector_gaps = []
    for previous, current in zip(timestamps, timestamps[1:]):
        gap = current - previous
        if gap > float(thresholds["max_collector_gap_s"]):
            collector_gaps.append(round(gap, 3))
    if collector_gaps:
        failures.append(f"collector_gap_exceeds_threshold:{len(collector_gaps)}")
    summary["observation"] = {
        "samples": len(samples),
        "observed_seconds": round(observed_seconds, 3),
        "first_timestamp": _utc_iso(first_epoch) if first_epoch else None,
        "last_timestamp": _utc_iso(last_epoch) if last_epoch else None,
        "collector_gaps": collector_gaps[:100],
    }
    summary["architecture"] = pre.get(
        "architecture", ARCHITECTURE_VIEWER_SQLITE)
    if pre.get("architecture") == ARCHITECTURE_OWNER_SNAPSHOTS:
        return _evaluate_owner_observation(
            summary, pre, samples, thresholds, annotation_items, failures,
            directory, write_summary=write_summary,
            acceptance_eligible=acceptance_eligible)

    # --- HTTP/API metrics -------------------------------------------------
    endpoint_stats: dict[str, dict[str, Any]] = {}
    all_latencies: list[float] = []
    total_requests = total_errors = total_5xx = 0
    unexplained_http_errors = []
    unexplained_5xx = []
    write_requests = 0
    methods: set[str] = set()
    version_values: set[str] = set()
    revision_values: set[str] = set()
    running_versions: set[str] = set()
    for sample in samples:
        epoch = sample.get("epoch")
        http = sample.get("http") if isinstance(sample.get("http"), Mapping) else {}
        write_requests += int(http.get("write_requests") or 0)
        for method in http.get("methods") or ():
            methods.add(str(method))
        sample_cause = _annotation_for(
            float(epoch) if isinstance(epoch, (int, float)) else None,
            annotation_items)
        for error_text in sample.get("errors") or ():
            total_errors += 1
            record = {
                "timestamp": sample.get("timestamp"), "path": "collector",
                "status": None, "error": str(error_text),
                "classification": (
                    f"external:{sample_cause}" if sample_cause
                    else "unexplained"),
            }
            if sample_cause is None:
                unexplained_http_errors.append(record)
        requests = http.get("requests") if isinstance(
            http.get("requests"), Mapping) else {}
        request_errors_this_sample = 0
        for path, item in requests.items():
            if not isinstance(item, Mapping):
                continue
            stats = endpoint_stats.setdefault(path, {
                "count": 0, "ok": 0, "errors": 0, "server_errors": 0,
                "latencies_ms": [], "max_response_bytes": 0,
            })
            stats["count"] += 1
            total_requests += 1
            latency = _numeric(item.get("latency_ms"))
            if latency is not None:
                stats["latencies_ms"].append(latency)
                all_latencies.append(latency)
            stats["max_response_bytes"] = max(
                stats["max_response_bytes"], int(item.get("response_bytes") or 0))
            status = item.get("status")
            server_error = isinstance(status, int) and status >= 500
            if server_error:
                stats["server_errors"] += 1
                total_5xx += 1
            if item.get("ok"):
                stats["ok"] += 1
            else:
                stats["errors"] += 1
                request_errors_this_sample += 1
                total_errors += 1
                cause = _annotation_for(
                    float(epoch) if isinstance(epoch, (int, float)) else None,
                    annotation_items)
                record = {
                    "timestamp": sample.get("timestamp"), "path": path,
                    "status": status, "error": item.get("error"),
                    "classification": (
                        f"external:{cause}" if cause else "unexplained"),
                }
                if cause is None:
                    unexplained_http_errors.append(record)
                    if server_error:
                        unexplained_5xx.append(record)
            data = item.get("data")
            if isinstance(data, Mapping):
                if path == "/api/v1/version" and isinstance(
                        data.get("version"), str):
                    version_values.add(data["version"])
                if path == "/api/v1/application":
                    if isinstance(data.get("running_revision"), str) and \
                            data["running_revision"]:
                        revision_values.add(data["running_revision"])
                    if isinstance(data.get("running_version"), str) and \
                            data["running_version"]:
                        running_versions.add(data["running_version"])
        collector_failures = max(
            0, int(http.get("errors") or 0) - request_errors_this_sample -
            len(sample.get("errors") or []))
        for _index in range(collector_failures):
            total_errors += 1
            record = {
                "timestamp": sample.get("timestamp"), "path": "collector",
                "status": None, "error": "collector_error_count",
                "classification": (
                    f"external:{sample_cause}" if sample_cause
                    else "unexplained"),
            }
            if sample_cause is None:
                unexplained_http_errors.append(record)
    endpoint_summary = {}
    for path, stats in sorted(endpoint_stats.items()):
        latencies = stats["latencies_ms"]
        endpoint_summary[path] = {
            "count": stats["count"], "ok": stats["ok"],
            "errors": stats["errors"], "server_errors": stats["server_errors"],
            "p50_ms": _percentile(latencies, 0.50),
            "p95_ms": _percentile(latencies, 0.95),
            "p99_ms": _percentile(latencies, 0.99),
            "max_ms": round(max(latencies), 3) if latencies else None,
            "max_response_bytes": stats["max_response_bytes"],
        }
    overall_p95 = _percentile(all_latencies, 0.95)
    overall_max = round(max(all_latencies), 3) if all_latencies else None
    if total_requests == 0:
        failures.append("no_http_requests_observed")
    if overall_p95 is not None and \
            overall_p95 > float(thresholds["max_api_p95_ms"]):
        failures.append(
            f"api_p95_latency_exceeds_threshold:{overall_p95}>"
            f"{thresholds['max_api_p95_ms']}")
    if overall_max is not None and \
            overall_max > float(thresholds["max_api_max_ms"]):
        failures.append(
            f"api_max_latency_exceeds_threshold:{overall_max}>"
            f"{thresholds['max_api_max_ms']}")
    if len(unexplained_http_errors) > int(
            thresholds["max_unexplained_http_errors"]):
        failures.append(
            "unexplained_http_errors:"
            f"{len(unexplained_http_errors)}>"
            f"{thresholds['max_unexplained_http_errors']}")
    if len(unexplained_5xx) > int(thresholds["max_unexplained_5xx"]):
        failures.append(
            f"unexplained_http_5xx:{len(unexplained_5xx)}>"
            f"{thresholds['max_unexplained_5xx']}")
    if thresholds.get("require_managed_revision") and not revision_values:
        failures.append("running_revision_missing")
    if len(revision_values) > 1:
        failures.append("running_revision_changed_during_observation")
    if thresholds.get("require_version_consistency"):
        if len(version_values) > 1:
            failures.append("version_changed_during_observation")
        if version_values and running_versions and \
                (len(version_values) > 1 or len(running_versions) > 1 or
                 version_values != running_versions):
            failures.append("version_and_running_version_mismatch")
    summary["http"] = {
        "total_requests": total_requests,
        "errors": total_errors,
        "server_errors": total_5xx,
        "error_rate": round(total_errors / total_requests, 6)
            if total_requests else None,
        "unexplained_errors": unexplained_http_errors[:500],
        "unexplained_5xx": unexplained_5xx[:500],
        "overall_p50_ms": _percentile(all_latencies, 0.50),
        "overall_p95_ms": overall_p95,
        "overall_p99_ms": _percentile(all_latencies, 0.99),
        "overall_max_ms": overall_max,
        "endpoints": endpoint_summary,
        "version_values": sorted(version_values),
        "running_revision_values": sorted(revision_values),
        "running_version_values": sorted(running_versions),
    }
    summary["read_only_boundary"] = {
        "write_requests": write_requests,
        "methods_used": sorted(methods),
        "get_only": write_requests == 0 and methods <= {"GET"},
        "device_or_service_requests": "read-only API GETs only",
    }
    if thresholds.get("require_read_only_get_only") and (
            write_requests > 0 or not methods <= {"GET"}):
        failures.append("read_only_boundary_violation")

    # --- Device health ----------------------------------------------------
    unhealthy_samples = []
    enabled_devices: set[str] = set()
    for sample in samples:
        epoch = sample.get("epoch")
        devices = sample.get("devices")
        if not isinstance(devices, list):
            continue
        for item in devices:
            if isinstance(item, Mapping) and item.get("enabled") and \
                    item.get("id"):
                enabled_devices.add(str(item["id"]))
        bad = [item for item in devices
               if isinstance(item, Mapping) and _unhealthy_device(item)]
        if bad:
            cause = _annotation_for(
                float(epoch) if isinstance(epoch, (int, float)) else None,
                annotation_items)
            if cause is None:
                unhealthy_samples.append({
                    "timestamp": sample.get("timestamp"),
                    "devices": [item.get("id") for item in bad],
                })
    if len(unhealthy_samples) > int(
            thresholds["max_unexplained_device_unhealthy_samples"]):
        failures.append(
            f"unexplained_device_unhealthy_samples:{len(unhealthy_samples)}>"
            f"{thresholds['max_unexplained_device_unhealthy_samples']}")
    summary["devices"] = {
        "unhealthy_samples": unhealthy_samples[:500],
        "unhealthy_sample_count": len(unhealthy_samples),
        "enabled_device_ids": sorted(enabled_devices),
    }
    if thresholds.get("require_enabled_device") and not enabled_devices:
        failures.append("no_enabled_devices_observed")
    if thresholds.get("require_device_latest"):
        if not pre.get("include_device_latest"):
            failures.append("device_latest_not_configured")
        else:
            for device_id in sorted(enabled_devices):
                path = (f"/api/v1/devices/"
                        f"{urllib.parse.quote(device_id, safe='')}/latest")
                if endpoint_summary.get(path, {}).get("count", 0) == 0:
                    failures.append(f"device_latest_not_sampled:{device_id}")
    for path in pre.get("endpoints") or []:
        if endpoint_summary.get(str(path), {}).get("count", 0) == 0:
            failures.append(f"endpoint_not_sampled:{path}")

    # --- Measurement integrity and gaps ----------------------------------
    measurement = _empty_measurement_status()
    for sample in samples:
        sample_measurement = sample.get("measurement")
        if not isinstance(sample_measurement, Mapping):
            continue
        for field in (
                "new_cycles", "new_blocks", "new_measurements",
                "decode_errors", "storage_errors", "overruns"):
            measurement[field] += int(sample_measurement.get(field) or 0)
        for name, value in (
                sample_measurement.get("violations") or {}).items():
            measurement["violations"][name] = (
                measurement["violations"].get(name, 0) + int(value or 0))
        for gap in sample_measurement.get("gaps") or ():
            gap = dict(gap)
            if gap.get("classification") == "unexplained":
                cause = _annotation_for_range(
                    gap.get("previous_epoch"), gap.get("current_epoch"),
                    annotation_items)
                if cause:
                    gap["classification"] = f"external:{cause}"
            measurement["gaps"].append(gap)
        for error in sample_measurement.get("db_errors") or ():
            cause = _annotation_for(
                float(sample.get("epoch"))
                if isinstance(sample.get("epoch"), (int, float)) else None,
                annotation_items)
            record = dict(error)
            record["timestamp"] = sample.get("timestamp")
            record["classification"] = (
                f"external:{cause}" if cause else "unexplained")
            if cause is None:
                measurement["db_errors"].append(record)
    # Detect trailing acquisition silence: the gap analyzer only sees cycles
    # that exist, so compare each device's latest cycle against observation end.
    latest_device_states: dict[str, dict[str, Any]] = {}
    for sample in samples:
        sample_measurement = sample.get("measurement")
        if not isinstance(sample_measurement, Mapping):
            continue
        databases = sample_measurement.get("databases")
        if not isinstance(databases, Mapping):
            continue
        for report in databases.values():
            if not isinstance(report, Mapping):
                continue
            cursor = report.get("cursor")
            devices = cursor.get("devices") if isinstance(cursor, Mapping) else None
            if not isinstance(devices, Mapping):
                continue
            for device_id, state in devices.items():
                if isinstance(state, Mapping) and isinstance(
                        state.get("started_epoch"), (int, float)):
                    latest_device_states[str(device_id)] = dict(state)
    trailing_reference = pre.get("planned_end_epoch")
    if not isinstance(trailing_reference, (int, float)):
        trailing_reference = last_epoch
    for device_id, state in latest_device_states.items():
        if not isinstance(trailing_reference, (int, float)):
            continue
        previous_epoch = float(state.get("started_epoch"))
        trailing_gap_s = float(trailing_reference) - previous_epoch
        if trailing_gap_s <= float(thresholds["max_cycle_gap_s"]):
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
                previous_epoch, float(trailing_reference), annotation_items)
            if cause:
                gap["classification"] = f"external:{cause}"
        measurement["gaps"].append(gap)
    unexplained_gaps = [
        gap for gap in measurement["gaps"]
        if gap.get("classification") == "unexplained"]
    violation_totals = measurement["violations"]
    if sum(int(value) for value in violation_totals.values()) > 0:
        if int(violation_totals.get("provenance", 0)) > int(
                thresholds["max_provenance_violations"]):
            failures.append("measurement_provenance_violations")
        if int(violation_totals.get("missing_timestamps", 0)) > int(
                thresholds["max_missing_timestamps"]):
            failures.append("measurement_missing_timestamps")
        if (int(violation_totals.get("success_missing_raw", 0)) +
                int(violation_totals.get("invalid_raw_words_json", 0)) +
                int(violation_totals.get("failed_block_decode_success", 0)) +
                int(violation_totals.get("failed_block_has_measurement", 0)) +
                int(violation_totals.get("success_decode_not_attempted", 0))
                ) > 0:
            failures.append("measurement_raw_decode_integrity_violations")
    if measurement["decode_errors"] > int(thresholds["max_decode_errors"]):
        failures.append(
            f"measurement_decode_errors:{measurement['decode_errors']}>"
            f"{thresholds['max_decode_errors']}")
    if measurement["storage_errors"] > int(thresholds["max_storage_errors"]):
        failures.append(
            f"measurement_storage_errors:{measurement['storage_errors']}>"
            f"{thresholds['max_storage_errors']}")
    if len(measurement["db_errors"]) > int(
            thresholds["max_measurement_db_errors"]):
        failures.append(
            f"measurement_database_errors:{len(measurement['db_errors'])}>"
            f"{thresholds['max_measurement_db_errors']}")
    if thresholds.get("require_measurement_database") and \
            not (pre.get("databases") or []):
        failures.append("measurement_database_not_configured")
    if acceptance_eligible and measurement["new_cycles"] == 0:
        failures.append("no_new_acquisition_cycles_observed")
    if acceptance_eligible and measurement["new_measurements"] == 0:
        failures.append("no_new_measurements_observed")
    if measurement["overruns"] > int(thresholds["max_overruns"]):
        failures.append(
            f"acquisition_overruns:{measurement['overruns']}>"
            f"{thresholds['max_overruns']}")
    if len(unexplained_gaps) > int(thresholds["max_unexplained_gaps"]):
        failures.append(
            f"unexplained_measurement_gaps:{len(unexplained_gaps)}>"
            f"{thresholds['max_unexplained_gaps']}")
    measurement["unexplained_gap_count"] = len(unexplained_gaps)
    measurement["classified_gaps"] = [
        gap for gap in measurement["gaps"]
        if gap.get("classification") != "unexplained"]
    measurement["gaps"] = measurement["gaps"][:1000]
    # Device-latest measurement provenance checks from HTTP projections.
    latest_missing_raw = latest_missing_provenance = 0
    latest_empty_success = 0
    for sample in samples:
        http = sample.get("http") if isinstance(sample.get("http"), Mapping) else {}
        for path, item in (http.get("requests") or {}).items():
            if not isinstance(item, Mapping) or not path.endswith("/latest"):
                continue
            data = item.get("data")
            if not isinstance(data, Mapping):
                continue
            latest_missing_raw += int(data.get("measurement_missing_raw") or 0)
            latest_missing_provenance += int(
                data.get("measurement_missing_provenance") or 0)
            latest_empty_success += int(
                data.get("successful_cycle_without_measurements") or 0)
    measurement["api_latest_missing_raw"] = latest_missing_raw
    measurement["api_latest_missing_provenance"] = latest_missing_provenance
    measurement["api_latest_success_without_measurements"] = latest_empty_success
    if latest_missing_raw > int(thresholds["max_provenance_violations"]) or \
            latest_missing_provenance > int(
                thresholds["max_provenance_violations"]) or \
            latest_empty_success > int(thresholds["max_provenance_violations"]):
        failures.append("api_latest_measurement_provenance_violations")
    summary["measurement"] = measurement

    # --- Resource/storage metrics ----------------------------------------
    process_samples = []
    fs_samples: dict[str, list[dict[str, Any]]] = {}
    db_samples: dict[str, list[dict[str, Any]]] = {}
    retention_failures = []
    retention_age_failures = []
    retention_observed_samples = 0
    retention_missing_samples = 0
    monitoring_missing_samples: list[dict[str, Any]] = []
    retention_state_configured = bool(pre.get("retention_state"))
    retention_age_limit = thresholds.get("max_retention_success_age_s")
    expected_watch_paths = [str(path) for path in pre.get("watch_paths") or []]
    expected_databases = [str(path) for path in pre.get("databases") or []]
    for sample in samples:
        resources = sample.get("resources")
        if not isinstance(resources, Mapping):
            resources = {}
        process = resources.get("process")
        if isinstance(process, Mapping):
            process_samples.append({
                "epoch": sample.get("epoch"), **dict(process)})
        sample_fs_paths: set[str] = set()
        for item in resources.get("filesystems") or ():
            if isinstance(item, Mapping) and item.get("path"):
                sample_fs_paths.add(str(item["path"]))
                fs_samples.setdefault(str(item["path"]), []).append(dict(item))
        sample_db_paths: set[str] = set()
        for item in resources.get("databases") or ():
            if isinstance(item, Mapping) and item.get("path"):
                sample_db_paths.add(str(item["path"]))
                db_samples.setdefault(str(item["path"]), []).append(dict(item))
        missing_paths = (
            [path for path in expected_watch_paths
             if path not in sample_fs_paths] +
            [path for path in expected_databases
             if path not in sample_db_paths])
        if missing_paths:
            monitoring_missing_samples.append({
                "timestamp": sample.get("timestamp"),
                "missing_paths": missing_paths,
            })
        retention = resources.get("retention")
        if retention_state_configured and not (
                isinstance(retention, Mapping) and retention.get("exists")):
            retention_missing_samples += 1
        if isinstance(retention, Mapping) and retention.get("exists"):
            retention_observed_samples += 1
            if retention.get("error") or retention.get("last_error") or \
                    retention.get("backlog") is True or \
                    int(retention.get("consecutive_failures") or 0) > 0:
                retention_failures.append({
                    "timestamp": sample.get("timestamp"),
                    "state": dict(retention),
                })
            elif retention_age_limit is not None:
                success_epoch = _parse_iso(retention.get("last_success_at"))
                sample_epoch = sample.get("epoch")
                if success_epoch is None or not isinstance(
                        sample_epoch, (int, float)) or \
                        float(sample_epoch) - success_epoch > float(
                            retention_age_limit):
                    retention_age_failures.append({
                        "timestamp": sample.get("timestamp"),
                        "last_success_at": retention.get("last_success_at"),
                        "max_age_s": float(retention_age_limit),
                    })
    if thresholds.get("require_target_pid") and not isinstance(
            pre.get("pid"), int):
        failures.append("target_pid_not_configured")
    if thresholds.get("require_process_metrics") and not process_samples:
        failures.append("process_resource_metrics_missing")
    if thresholds.get("require_process_metrics") and process_samples and \
            len(process_samples) < len(samples):
        failures.append(
            f"process_resource_metrics_missing_for_samples:"
            f"{len(samples) - len(process_samples)}")
    incomplete_process = [
        item for item in process_samples
        if not all(isinstance(item.get(key), (int, float)) and
                   not isinstance(item.get(key), bool)
                   for key in ("rss_bytes", "threads", "fds"))]
    if thresholds.get("require_process_metrics") and incomplete_process:
        failures.append(
            f"process_resource_metrics_incomplete:{len(incomplete_process)}")
    resource_summary: dict[str, Any] = {
        "process_samples": len(process_samples),
        "target_pid": pre.get("pid"),
        "target_pid_source": pre.get("pid_source"),
        "target_is_observer_self": pre.get("pid") is None,
    }
    if process_samples:
        warmup = float(thresholds["rss_warmup_s"])
        start_epoch = float(pre.get("start_epoch") or 0)
        after_warmup = [
            item for item in process_samples
            if isinstance(item.get("epoch"), (int, float)) and
            float(item["epoch"]) >= start_epoch + warmup]
        evaluated = after_warmup if after_warmup else process_samples
        baseline = evaluated[0]
        complete_evaluated = [
            item for item in evaluated
            if all(isinstance(item.get(key), (int, float)) for key in
                   ("rss_bytes", "threads", "fds"))]
        rss_values = [int(item["rss_bytes"]) for item in complete_evaluated]
        baseline_rss = int(baseline.get("rss_bytes") or 0)
        max_rss = max(rss_values) if rss_values else baseline_rss
        growth_ratio = ((max_rss - baseline_rss) / baseline_rss
                        if baseline_rss > 0 else 0.0)
        threads_values = [int(item["threads"]) for item in complete_evaluated]
        fd_values = [int(item["fds"]) for item in complete_evaluated]
        baseline_threads = int(baseline.get("threads") or 0)
        baseline_fds = int(baseline.get("fds") or 0)
        max_thread_growth = max(
            [value - baseline_threads for value in threads_values] or [0])
        max_fd_growth = max(
            [value - baseline_fds for value in fd_values] or [0])
        resource_summary["process"] = {
            "baseline_timestamp": _utc_iso(float(baseline["epoch"]))
                if isinstance(baseline.get("epoch"), (int, float)) else None,
            "warmup_samples_excluded": len(process_samples) - len(evaluated),
            "baseline_rss_bytes": baseline_rss,
            "max_rss_bytes": max_rss,
            "final_rss_bytes": rss_values[-1] if rss_values else None,
            "rss_growth_ratio": round(growth_ratio, 6),
            "baseline_threads": baseline_threads,
            "max_threads": max(threads_values) if threads_values else None,
            "max_thread_growth": max_thread_growth,
            "baseline_fds": baseline_fds,
            "max_fds": max(fd_values) if fd_values else None,
            "max_fd_growth": max_fd_growth,
        }
        if complete_evaluated:
            if growth_ratio > float(thresholds["max_rss_growth_ratio"]):
                failures.append(
                    f"rss_growth_exceeds_threshold:{growth_ratio:.4f}>"
                    f"{thresholds['max_rss_growth_ratio']}")
            if max_thread_growth > int(thresholds["max_thread_growth"]):
                failures.append(
                    f"thread_growth_exceeds_threshold:{max_thread_growth}>"
                    f"{thresholds['max_thread_growth']}")
            if max_fd_growth > int(thresholds["max_fd_growth"]):
                failures.append(
                    f"fd_growth_exceeds_threshold:{max_fd_growth}>"
                    f"{thresholds['max_fd_growth']}")
    if len(monitoring_missing_samples) > int(
            thresholds["max_monitoring_missing_samples"]):
        failures.append(
            f"monitoring_metrics_missing_samples:"
            f"{len(monitoring_missing_samples)}>"
            f"{thresholds['max_monitoring_missing_samples']}")
    for expected_path in expected_watch_paths:
        if expected_path not in fs_samples:
            if not any(
                    expected_path in item.get("missing_paths", [])
                    for item in monitoring_missing_samples):
                failures.append(f"filesystem_metrics_missing:{expected_path}")
    filesystem_summary = {}
    min_reserve_violations = 0
    for path, items in sorted(fs_samples.items()):
        def _available(item: Mapping[str, Any]) -> int:
            if isinstance(item.get("available_bytes"), (int, float)):
                return int(item["available_bytes"])
            if isinstance(item.get("free_bytes"), (int, float)):
                return int(item["free_bytes"])
            return 0
        minimum_free = min(_available(item) for item in items)
        maximum_total = max(int(item.get("total_bytes") or 0) for item in items)
        reserve = max(int(thresholds["min_free_bytes"]),
                      int(float(thresholds["min_free_fraction"]) * maximum_total))
        filesystem_summary[path] = {
            "minimum_available_bytes": minimum_free,
            "total_bytes": maximum_total,
            "required_reserve_bytes": reserve,
        }
        if minimum_free < reserve:
            min_reserve_violations += 1
            failures.append(
                f"disk_reserve_below_required:{path}:{minimum_free}<{reserve}")
    resource_summary["filesystems"] = filesystem_summary
    for expected_database in expected_databases:
        if expected_database not in db_samples:
            if not any(
                    expected_database in item.get("missing_paths", [])
                    for item in monitoring_missing_samples):
                failures.append(
                    f"database_metrics_missing:{expected_database}")
    database_summary = {}
    for path, items in sorted(db_samples.items()):
        sizes = [int(item.get("bytes") or 0) for item in items]
        wal_sizes = [int(item.get("wal_bytes") or 0) for item in items]
        baseline_size = sizes[0] if sizes else 0
        max_size = max(sizes) if sizes else 0
        growth_bytes = max(0, max_size - baseline_size)
        allowed_growth = max(
            int(float(thresholds["max_database_growth_fraction"]) * baseline_size),
            int(thresholds["max_database_growth_bytes"]))
        max_wal = max(wal_sizes) if wal_sizes else 0
        database_summary[path] = {
            "baseline_bytes": baseline_size,
            "max_bytes": max_size,
            "growth_bytes": growth_bytes,
            "allowed_growth_bytes": allowed_growth,
            "max_wal_bytes": max_wal,
        }
        if growth_bytes > allowed_growth:
            failures.append(
                f"database_growth_exceeds_threshold:{path}:{growth_bytes}>"
                f"{allowed_growth}")
        if max_wal > int(thresholds["max_wal_bytes"]):
            failures.append(
                f"database_wal_exceeds_threshold:{path}:{max_wal}>"
                f"{thresholds['max_wal_bytes']}")
    resource_summary["databases"] = database_summary
    resource_summary["retention_failure_samples"] = len(retention_failures)
    resource_summary["retention_failures"] = retention_failures[:100]
    resource_summary["retention_age_failures"] = retention_age_failures[:100]
    resource_summary["retention_observed_samples"] = retention_observed_samples
    resource_summary["retention_missing_samples"] = retention_missing_samples
    resource_summary["monitoring_missing_samples"] = (
        monitoring_missing_samples[:100])
    if retention_state_configured and retention_observed_samples == 0:
        failures.append("retention_state_missing")
    elif retention_missing_samples > int(
            thresholds["max_monitoring_missing_samples"]):
        failures.append(
            f"retention_state_missing_samples:{retention_missing_samples}>"
            f"{thresholds['max_monitoring_missing_samples']}")
    if len(retention_failures) > int(
            thresholds["max_retention_failure_samples"]):
        failures.append(
            f"retention_failure_samples:{len(retention_failures)}>"
            f"{thresholds['max_retention_failure_samples']}")
    if len(retention_age_failures) > int(
            thresholds["max_retention_failure_samples"]):
        failures.append(
            f"retention_last_success_age_exceeded:{len(retention_age_failures)}")
    summary["resources"] = resource_summary

    # --- Recovery validation ---------------------------------------------
    recovery_start = recovery_end = None
    for label in ("recovery-start", "recovery-end"):
        candidate = directory / f"{label}.json"
        if candidate.is_file():
            try:
                value = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                value = {"ok": False, "errors": [f"{label}_unreadable"]}
            if label == "recovery-start":
                recovery_start = value
            else:
                recovery_end = value
    summary["recovery"] = {
        "configured": bool(pre.get("databases") or pre.get("backup_manifest")),
        "required": bool(pre.get("validate_recovery")),
        "start": recovery_start,
        "end": recovery_end,
    }
    if thresholds.get("require_recovery_validation") and (
            not pre.get("validate_recovery") or
            not (pre.get("databases") or pre.get("backup_manifest"))):
        failures.append("recovery_validation_not_configured")
    if pre.get("profile") == "7d" and \
            thresholds.get("require_backup_manifest_for_7d") and \
            not pre.get("backup_manifest"):
        failures.append("backup_manifest_required_for_7d_acceptance")
    if pre.get("validate_recovery") and (
            pre.get("databases") or pre.get("backup_manifest")):
        if not isinstance(recovery_start, Mapping) or \
                recovery_start.get("ok") is not True:
            failures.append("recovery_start_validation_failed")
        if not isinstance(recovery_end, Mapping) or \
                recovery_end.get("ok") is not True:
            failures.append("recovery_end_validation_failed")

    summary["failures"] = failures
    summary["ok"] = not failures
    if write_summary:
        _private_json_write(directory / "summary.json", summary)
    return summary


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
