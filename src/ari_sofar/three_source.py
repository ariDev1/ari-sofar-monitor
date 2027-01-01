"""Offline three-source electrical comparison: Emonio, CHINT DTSU666, SOFAR PCC.

This module is deliberately read-only and offline.  It consumes measurement
exports (CSV/JSONL, plus a stored CHINT meter SQLite database) and never opens
a transport, logger, serial port or inverter/gateway connection.

Source separation is preserved explicitly:

* SOFAR values are inverter-reported PCC registers from an export; their
  original sign status and raw words are retained and no physical import/export
  direction is inferred.
* CHINT values are native meter secondary-side observations; signed P/Q and
  PF conventions are retained; observed CT/PT ratios only produce separately
  labelled unvalidated candidates and are never used for comparison values.
* Emonio values are independent reference measurements; quality/quadrant
  metadata is retained and no sign correction is applied.

Clock offsets are explicit user-declared alignment parameters.  Alignment is
nearest-time matching within a tolerance, never interpolation and never a claim
of simultaneity.  Phase mapping defaults to the documented A/B/C -> L1/L2/L3
assumption but is always reported as unverified unless the operator supplies a
mapping, and even then raw native phase labels are preserved.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
from typing import Any, Iterable, Mapping
from xml.sax.saxutils import escape

CANONICAL_PHASES = ("L1", "L2", "L3", "total")
CANONICAL_QUANTITIES = (
    "voltage", "current", "active_power", "reactive_power",
    "apparent_power", "power_factor", "frequency",
)
DEFAULT_PHASE_MAP = {"a": "L1", "b": "L2", "c": "L3", "total": "total"}

SOFAR_QUANTITIES = {
    "pcc_active_power_l1": ("L1", "active_power", "W"),
    "pcc_active_power_l2": ("L2", "active_power", "W"),
    "pcc_active_power_l3": ("L3", "active_power", "W"),
    "pcc_active_power_total": ("total", "active_power", "W"),
    "pcc_current_l1": ("L1", "current", "A"),
    "pcc_current_l2": ("L2", "current", "A"),
    "pcc_current_l3": ("L3", "current", "A"),
    "pcc_reactive_power_l1": ("L1", "reactive_power", "var"),
    "pcc_reactive_power_l2": ("L2", "reactive_power", "var"),
    "pcc_reactive_power_l3": ("L3", "reactive_power", "var"),
    "pcc_reactive_power_total": ("total", "reactive_power", "var"),
    "pcc_power_factor_l1": ("L1", "power_factor", "1"),
    "pcc_power_factor_l2": ("L2", "power_factor", "1"),
    "pcc_power_factor_l3": ("L3", "power_factor", "1"),
    "power_factor_total_reported": ("total", "power_factor", "1"),
    "pcc_apparent_power_total_reported": ("total", "apparent_power", "VA"),
    "ac_frequency": ("total", "frequency", "Hz"),
}

CHINT_QUANTITIES = {
    "grid_voltage_ua": ("a", "voltage", "V"),
    "grid_voltage_ub": ("b", "voltage", "V"),
    "grid_voltage_uc": ("c", "voltage", "V"),
    "grid_current_ia": ("a", "current", "A"),
    "grid_current_ib": ("b", "current", "A"),
    "grid_current_ic": ("c", "current", "A"),
    "grid_active_power_a": ("a", "active_power", "W"),
    "grid_active_power_b": ("b", "active_power", "W"),
    "grid_active_power_c": ("c", "active_power", "W"),
    "grid_active_power_total": ("total", "active_power", "W"),
    "grid_reactive_power_a": ("a", "reactive_power", "var"),
    "grid_reactive_power_b": ("b", "reactive_power", "var"),
    "grid_reactive_power_c": ("c", "reactive_power", "var"),
    "grid_reactive_power_total": ("total", "reactive_power", "var"),
    "grid_power_factor_a": ("a", "power_factor", "1"),
    "grid_power_factor_b": ("b", "power_factor", "1"),
    "grid_power_factor_c": ("c", "power_factor", "1"),
    "grid_power_factor_total": ("total", "power_factor", "1"),
    "grid_frequency": ("total", "frequency", "Hz"),
    "grid_apparent_power_a": ("a", "apparent_power", "VA"),
    "grid_apparent_power_b": ("b", "apparent_power", "VA"),
    "grid_apparent_power_c": ("c", "apparent_power", "VA"),
    "grid_apparent_power_total": ("total", "apparent_power", "VA"),
}

EMONIO_QUANTITIES = {
    "vrms": "voltage",
    "irms": "current",
    "p": "active_power",
    "q": "reactive_power",
    "s": "apparent_power",
    "pf": "power_factor",
    "freq": "frequency",
}
EMONIO_UNITS = {
    "voltage": "V", "current": "A", "active_power": "W",
    "reactive_power": "var", "apparent_power": "VA",
    "power_factor": "1", "frequency": "Hz",
}
EMONIO_PHASES = {"a": "a", "b": "b", "c": "c", "t": "total"}


def _parse_timestamp(value: Any, *, field: str = "timestamp") -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    else:
        raise ValueError(f"{field} missing or invalid: {value!r}")
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a UTC offset: {value!r}")
    return parsed.astimezone(timezone.utc)


def _parse_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text or text.lower() in ("none", "null", "nan", "na"):
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    return number if math.isfinite(number) else None


def _parse_raw_words(value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
            return parsed
        except (ValueError, TypeError):
            return text
    return value


def _parse_phase_mapping(value: Mapping[str, str] | None,
                         status: str | None = None) -> tuple[dict[str, str], str]:
    mapping = dict(DEFAULT_PHASE_MAP)
    if value is not None:
        if not isinstance(value, Mapping):
            raise ValueError("phase mapping must be an object")
        normalized = {}
        for key, target in value.items():
            native = str(key).strip().lower()
            if native not in ("a", "b", "c", "total"):
                raise ValueError(f"unknown source phase key in phase mapping: {key!r}")
            target_text = str(target).strip()
            target_norm = ("total" if target_text.lower() == "total"
                           else target_text.upper())
            if target_norm not in ("L1", "L2", "L3", "total"):
                raise ValueError(f"invalid target phase in phase mapping: {target!r}")
            normalized[native] = target_norm
        if set(normalized) != {"a", "b", "c", "total"} or sorted(
                normalized[k] for k in ("a", "b", "c")) != ["L1", "L2", "L3"] or \
                normalized["total"] != "total":
            raise ValueError("phase mapping must be a permutation of a,b,c -> L1,L2,L3 and total->total")
        mapping = normalized
        mapping_status = status or "operator_supplied_phase_mapping_unverified"
    else:
        mapping_status = status or "assumed_identity_A_to_L1_B_to_L2_C_to_L3_unverified"
    return mapping, mapping_status


def _filter_window(aligned_at: datetime, start: datetime | None,
                   end: datetime | None) -> bool:
    if start is not None and aligned_at < start:
        return False
    if end is not None and aligned_at > end:
        return False
    return True


def _read_table(path: str | Path) -> tuple[list[dict], str]:
    """Read CSV or JSONL rows without interpreting values."""
    path = Path(path)
    lower = path.name.lower()
    if lower.endswith(".jsonl") or lower.endswith(".ndjson"):
        rows = []
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                line = line.strip()
                if line:
                    row = json.loads(line)
                    if isinstance(row, dict):
                        rows.append(row)
        return rows, "jsonl"
    if lower.endswith(".json"):
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if isinstance(data, list):
            return [row for row in data if isinstance(row, dict)], "json"
        if isinstance(data, dict) and isinstance(data.get("observations"), list):
            return [row for row in data["observations"] if isinstance(row, dict)], "json"
        raise ValueError("JSON measurement export must be an array or {observations:[...]}")
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream)), "csv"


def _first(row: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in row and row[name] not in (None, ""):
            return row[name]
    return None


def _make_sample(*, source: str, phase_native: str, phase: str,
                 quantity: str, unit: str, observed_at: datetime,
                 aligned_at: datetime, value: float,
                 raw_words: Any = None, raw_fields: Mapping[str, Any] | None = None,
                 sign_status: str | None = None, semantic_status: str | None = None,
                 provenance: Mapping[str, Any] | None = None) -> dict:
    return {
        "source": source,
        "phase_native": phase_native,
        "phase": phase,
        "quantity": quantity,
        "unit": unit,
        "value": value,
        "observed_at": observed_at.isoformat(),
        "aligned_at": aligned_at.isoformat(),
        "raw_words": raw_words,
        "raw_fields": dict(raw_fields or {}),
        "sign_status": sign_status,
        "semantic_status": semantic_status,
        "provenance": dict(provenance or {}),
    }


def load_emonio_export(path: str | Path, *, start: datetime | None = None,
                       end: datetime | None = None, clock_offset_s: float = 0.0,
                       phase_map: Mapping[str, str] | None = None) -> tuple[list[dict], dict]:
    mapping, mapping_status = _parse_phase_mapping(phase_map)
    rows, fmt = _read_table(path)
    samples: list[dict] = []
    quality_counts: dict[str, int] = {}
    skipped_non_valid = 0
    skipped_missing = 0
    rows_selected = 0
    for row in rows:
        lower_row = {str(key).lower(): value for key, value in row.items()}

        def efirst(*names):
            for name in names:
                value = lower_row.get(name.lower())
                if value not in (None, ""):
                    return value
            return None

        quality = str(efirst("quality") or "VALID").strip().upper()
        quality_counts[quality] = quality_counts.get(quality, 0) + 1
        timestamp_raw = efirst("record_utc", "timestamp", "observed_at")
        if timestamp_raw is None:
            skipped_missing += 1
            continue
        try:
            observed = _parse_timestamp(timestamp_raw, field="record_utc")
        except ValueError:
            skipped_missing += 1
            continue
        aligned = observed + _seconds(clock_offset_s)
        if not _filter_window(aligned, start, end):
            continue
        rows_selected += 1
        if quality != "VALID":
            skipped_non_valid += 1
            continue
        raw_fields = {
            "record_utc": timestamp_raw,
            "cycle_id": efirst("cycle_id"),
            "sample_age_ms": efirst("sample_age_ms"),
            "quality": quality,
        }
        for prefix, native_phase in EMONIO_PHASES.items():
            phase = mapping[native_phase]
            # Quadrant and per-phase raw fields are preserved per phase.
            phase_raw = {
                **raw_fields,
                f"{prefix}_quadrant": efirst(f"{prefix}_quadrant"),
                f"{prefix}_p": efirst(f"{prefix}_p"),
                f"{prefix}_q": efirst(f"{prefix}_q"),
            }
            for suffix, quantity in EMONIO_QUANTITIES.items():
                raw = efirst(f"{prefix}_{suffix}")
                value = _parse_number(raw)
                if value is None:
                    continue
                samples.append(_make_sample(
                    source="emonio", phase_native=native_phase, phase=phase,
                    quantity=quantity, unit=EMONIO_UNITS[quantity],
                    observed_at=observed, aligned_at=aligned, value=value,
                    raw_words=None, raw_fields=phase_raw,
                    sign_status="reported_sign_preserved_not_mapped",
                    semantic_status="independent_reference_unvalidated",
                    provenance={"row_quality": quality, "export_quadrant":
                                efirst(f"{prefix}_quadrant")},
                ))
    meta = {
        "source": "emonio",
        "kind": f"emonio_{fmt}_export",
        "input": str(Path(path)),
        "rows_total": len(rows),
        "rows_in_window": rows_selected,
        "samples_loaded": len(samples),
        "skipped_missing_timestamp": skipped_missing,
        "skipped_non_valid_quality": skipped_non_valid,
        "quality_counts": quality_counts,
        "clock_offset_s": float(clock_offset_s),
        "clock_offset_definition": "aligned_utc = observed_utc + offset_seconds",
        "phase_mapping": mapping,
        "phase_mapping_status": mapping_status,
        "sign_convention": ("Emonio reported signs preserved; no mapping to "
                            "import/export or charge/discharge; quadrant retained"),
        "raw_preservation": ("original Emonio export rows remain unmodified; "
                             "quality/quadrant/record_utc retained per sample"),
        "synthetic": "synthetic" in str(Path(path)).lower(),
    }
    return samples, meta


def load_chint_export(path: str | Path, *, start: datetime | None = None,
                      end: datetime | None = None, clock_offset_s: float = 0.0,
                      phase_map: Mapping[str, str] | None = None,
                      meter_id: str | None = None) -> tuple[list[dict], dict]:
    mapping, mapping_status = _parse_phase_mapping(phase_map)
    path = Path(path)
    is_sqlite = path.name.lower().endswith((".sqlite", ".db", ".sqlite3"))
    if not is_sqlite and path.is_file():
        try:
            with path.open("rb") as stream:
                is_sqlite = stream.read(16) == b"SQLite format 3\x00"
        except OSError:
            is_sqlite = False
    rows: list[dict] = []
    fmt = "csv"
    if is_sqlite:
        import sqlite3
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            query = """SELECT o.observation_id,o.register_id,o.observed_at,
                              o.value_secondary,o.value_primary,o.raw_words_json,
                              o.unit,o.sign_status,o.semantic_status,o.primary_status,
                              o.ratio_status,o.ratio_ir_at,o.ratio_ur_at,o.meter_id,
                              s.source_label
                       FROM observations o
                       LEFT JOIN capture_sessions s ON s.session_id=o.session_id"""
            clauses, params = [], []
            if meter_id:
                clauses.append("o.meter_id=?")
                params.append(meter_id)
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            query += " ORDER BY o.observed_at,o.observation_id"
            rows = [dict(row) for row in db.execute(query, params)]
        finally:
            db.close()
        fmt = "meter_sqlite_read_only"
    else:
        rows, fmt = _read_table(path)
        if fmt == "jsonl" or fmt == "json":
            fmt = f"chint_{fmt}_export"

    samples: list[dict] = []
    skipped_missing = 0
    skipped_nonfinite = 0
    ratio_statuses: dict[str, int] = {}
    primary_statuses: dict[str, int] = {}
    sign_statuses: dict[str, int] = {}
    source_labels: set[str] = set()
    rows_selected = 0
    for row in rows:
        row_meter = _first(row, "meter_id")
        if meter_id and row_meter is not None and str(row_meter) != str(meter_id):
            continue
        register_id = _first(row, "register_id", "name", "channel")
        if register_id not in CHINT_QUANTITIES:
            continue
        timestamp_raw = _first(row, "observed_at", "response_timestamp", "timestamp")
        if timestamp_raw is None:
            skipped_missing += 1
            continue
        try:
            observed = _parse_timestamp(timestamp_raw, field="observed_at")
        except ValueError:
            skipped_missing += 1
            continue
        aligned = observed + _seconds(clock_offset_s)
        if not _filter_window(aligned, start, end):
            continue
        rows_selected += 1
        raw_value = _first(row, "value_secondary", "secondary_value")
        value_layer = "secondary_side"
        if raw_value is None:
            raw_value = _first(row, "value")
            value_layer = "export_value_unspecified"
        value = _parse_number(raw_value)
        if value is None:
            skipped_nonfinite += 1
            continue
        native_phase, quantity, unit = CHINT_QUANTITIES[register_id]
        phase = mapping[native_phase]
        raw_words = _parse_raw_words(_first(row, "raw_words_json", "raw_words",
                                            "original_register_words"))
        ratio_status = _first(row, "ratio_status") or "not_observed_or_unspecified"
        primary_status = _first(row, "primary_status") or "not_provided"
        sign_status = _first(row, "sign_status") or "signed_direction_not_mapped_to_import_export"
        semantic_status = _first(row, "semantic_status") or "provisional_research"
        ratio_statuses[str(ratio_status)] = ratio_statuses.get(str(ratio_status), 0) + 1
        primary_statuses[str(primary_status)] = primary_statuses.get(str(primary_status), 0) + 1
        sign_statuses[str(sign_status)] = sign_statuses.get(str(sign_status), 0) + 1
        label = _first(row, "source_label")
        if label is not None:
            source_labels.add(str(label))
        raw_fields = {
            "register_id": register_id,
            "observed_at": timestamp_raw,
            "value_layer": value_layer,
            "raw_words": raw_words,
            "unit": _first(row, "unit") or unit,
            "primary_candidate_value": _parse_number(_first(row, "value_primary")),
            "ratio_ir_at": _parse_number(_first(row, "ratio_ir_at")),
            "ratio_ur_at": _parse_number(_first(row, "ratio_ur_at")),
        }
        samples.append(_make_sample(
            source="chint", phase_native=native_phase, phase=phase,
            quantity=quantity, unit=unit, observed_at=observed,
            aligned_at=aligned, value=value, raw_words=raw_words,
            raw_fields=raw_fields, sign_status=str(sign_status),
            semantic_status=str(semantic_status),
            provenance={
                "register_id": register_id,
                "meter_id": row_meter,
                "value_layer": value_layer,
                "primary_status": primary_status,
                "ratio_status": ratio_status,
                "ratio_ir_at": _parse_number(_first(row, "ratio_ir_at")),
                "ratio_ur_at": _parse_number(_first(row, "ratio_ur_at")),
                "source_label": label,
            },
        ))
    synthetic = "synthetic_fixture" in source_labels or "synthetic" in str(path).lower()
    meta = {
        "source": "chint",
        "kind": fmt,
        "input": str(path),
        "meter_id": meter_id,
        "rows_total": len(rows),
        "rows_in_window": rows_selected,
        "samples_loaded": len(samples),
        "skipped_missing_timestamp": skipped_missing,
        "skipped_nonfinite_value": skipped_nonfinite,
        "ratio_status_counts": ratio_statuses,
        "primary_status_counts": primary_statuses,
        "sign_status_counts": sign_statuses,
        "source_labels": sorted(source_labels),
        "clock_offset_s": float(clock_offset_s),
        "clock_offset_definition": "aligned_utc = observed_utc + offset_seconds",
        "phase_mapping": mapping,
        "phase_mapping_status": mapping_status,
        "ct_pt_provenance": {
            "comparison_uses": "value_secondary only; primary candidates not used",
            "primary_status_counts": primary_statuses,
            "ratio_status_counts": ratio_statuses,
            "ratios_are_unvalidated_and_not_applied": True,
        },
        "sign_convention": ("CHINT native signed active/reactive power preserved; "
                            "not mapped to import/export; PF inductive positive/"
                            "capacitive negative; energy positive/reverse not mapped"),
        "raw_preservation": ("raw words, raw export values, secondary/primary "
                             "status and observed CT/PT ratio fields retained; "
                             "no primary correction applied"),
        "synthetic": synthetic,
    }
    return samples, meta


def load_sofar_pcc_export(path: str | Path, *, start: datetime | None = None,
                          end: datetime | None = None, clock_offset_s: float = 0.0,
                          device_id: str | None = None) -> tuple[list[dict], dict]:
    rows, fmt = _read_table(path)
    samples: list[dict] = []
    rows_selected = 0
    skipped_non_success = 0
    skipped_missing = 0
    skipped_nonfinite = 0
    sign_statuses: dict[str, int] = {}
    semantic_statuses: dict[str, int] = {}
    source_devices: set[str] = set()
    timestamp_field = None
    for row in rows:
        name = _first(row, "name", "measurement_name")
        if name not in SOFAR_QUANTITIES:
            continue
        row_device = _first(row, "device_id")
        if device_id and row_device is not None and str(row_device) != str(device_id):
            continue
        comm = _first(row, "communication_outcome")
        decode = _first(row, "decoding_outcome")
        storage = _first(row, "storage_outcome")
        if any(value is not None and str(value).lower() != "success"
               for value in (comm, decode, storage)):
            skipped_non_success += 1
            continue
        timestamp_raw = _first(row, "response_timestamp", "timestamp",
                               "observed_at", "cycle_started_at")
        if timestamp_raw is None:
            skipped_missing += 1
            continue
        if timestamp_field is None:
            for candidate in ("response_timestamp", "timestamp", "observed_at",
                              "cycle_started_at"):
                if timestamp_raw == row.get(candidate) or candidate in row:
                    timestamp_field = candidate
                    break
        try:
            observed = _parse_timestamp(timestamp_raw, field="response_timestamp")
        except ValueError:
            skipped_missing += 1
            continue
        aligned = observed + _seconds(clock_offset_s)
        if not _filter_window(aligned, start, end):
            continue
        rows_selected += 1
        value = _parse_number(_first(row, "value", "value_numeric"))
        if value is None:
            skipped_nonfinite += 1
            continue
        phase, quantity, unit = SOFAR_QUANTITIES[name]
        sign_status = _first(row, "sign_status") or "unvalidated_preserved"
        semantic_status = _first(row, "semantic_status") or "provisional"
        sign_statuses[str(sign_status)] = sign_statuses.get(str(sign_status), 0) + 1
        semantic_statuses[str(semantic_status)] = semantic_statuses.get(str(semantic_status), 0) + 1
        if row_device is not None:
            source_devices.add(str(row_device))
        raw_words = _parse_raw_words(_first(row, "original_register_words",
                                            "raw_words_json", "raw_words"))
        samples.append(_make_sample(
            source="sofar", phase_native=phase, phase=phase,
            quantity=quantity, unit=unit, observed_at=observed,
            aligned_at=aligned, value=value, raw_words=raw_words,
            raw_fields={
                "name": name,
                "measurement_id": _first(row, "measurement_id"),
                "cycle_id": _first(row, "cycle_id"),
                "response_timestamp": timestamp_raw,
                "raw_words": raw_words,
                "unit": _first(row, "unit") or unit,
            },
            sign_status=str(sign_status), semantic_status=str(semantic_status),
            provenance={
                "register_name": name,
                "register_address": _first(row, "register_address", "raw_address"),
                "device_id": row_device,
                "semantic_status": semantic_status,
                "sign_status": sign_status,
            },
        ))
    meta = {
        "source": "sofar",
        "kind": f"sofar_pcc_{fmt}_export",
        "input": str(Path(path)),
        "rows_total": len(rows),
        "rows_in_window": rows_selected,
        "samples_loaded": len(samples),
        "skipped_non_success": skipped_non_success,
        "skipped_missing_timestamp": skipped_missing,
        "skipped_nonfinite_value": skipped_nonfinite,
        "timestamp_field": timestamp_field or "response_timestamp",
        "device_ids": sorted(source_devices),
        "sign_status_counts": sign_statuses,
        "semantic_status_counts": semantic_statuses,
        "clock_offset_s": float(clock_offset_s),
        "clock_offset_definition": "aligned_utc = observed_utc + offset_seconds",
        "sign_convention": ("SOFAR inverter-reported PCC values; source export "
                            "sign_status preserved; no assumed physical import/"
                            "export direction; not proven native CHINT passthrough"),
        "raw_preservation": "original raw words/sign/semantic status retained per sample",
        "synthetic": "synthetic" in str(Path(path)).lower(),
    }
    return samples, meta


def _seconds(value: float):
    from datetime import timedelta
    return timedelta(seconds=float(value))


def _percentile(ordered: list[float], fraction: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    index = fraction * (len(ordered) - 1)
    low = math.floor(index)
    high = math.ceil(index)
    return ordered[low] + (ordered[high] - ordered[low]) * (index - low)


def _value_stats(values: Iterable[float]) -> dict | None:
    vals = [float(value) for value in values if value is not None and math.isfinite(value)]
    if not vals:
        return None
    ordered = sorted(vals)
    return {
        "count": len(vals),
        "min": min(vals),
        "max": max(vals),
        "mean": statistics.mean(vals),
        "median": statistics.median(vals),
        "std": statistics.pstdev(vals) if len(vals) > 1 else 0.0,
        "p05": _percentile(ordered, 0.05),
        "p95": _percentile(ordered, 0.95),
    }


def _nearest(samples: list[dict], at: datetime, tolerance_s: float) -> dict | None:
    if not samples:
        return None
    # Lists are sorted by aligned timestamp; use a small window around at.
    lo, hi = 0, len(samples)
    while lo < hi:
        mid = (lo + hi) // 2
        if _parse_timestamp(samples[mid]["aligned_at"]) < at:
            lo = mid + 1
        else:
            hi = mid
    candidates = []
    for index in (lo - 1, lo):
        if 0 <= index < len(samples):
            offset = abs((_parse_timestamp(samples[index]["aligned_at"]) - at).total_seconds())
            candidates.append((offset, index, samples[index]))
    if not candidates:
        return None
    offset, _, sample = min(candidates, key=lambda item: (item[0], item[1]))
    if offset > tolerance_s:
        return None
    return {"offset_s": offset, "sample": sample}


def _source_sample_brief(sample: dict | None) -> dict | None:
    if sample is None:
        return None
    return {
        "native_phase": sample["phase_native"],
        "phase": sample["phase"],
        "value": sample["value"],
        "unit": sample["unit"],
        "observed_at_raw": sample["observed_at"],
        "aligned_at": sample["aligned_at"],
        "raw_words": sample["raw_words"],
        "sign_status": sample["sign_status"],
        "semantic_status": sample["semantic_status"],
        "provenance": sample["provenance"],
    }


def _render_svg_time_series(*, quantity: str, unit: str,
                            series: Mapping[str, Mapping[str, list[dict]]],
                            start: datetime, end: datetime,
                            width: int = 1120, panel_height: int = 190,
                            margin_left: int = 78, margin_right: int = 28,
                            margin_top: int = 56, margin_bottom: int = 38) -> str:
    phases = list(CANONICAL_PHASES)
    sources = [("emonio", "#1f77b4", "circle"), ("chint", "#d62728", "square"),
               ("sofar", "#2ca02c", "triangle")]
    height = margin_top + panel_height * len(phases) + margin_bottom
    plot_width = width - margin_left - margin_right
    duration_s = max((end - start).total_seconds(), 1e-6)
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(quantity)} three-source comparison">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{margin_left}" y="24" font-family="sans-serif" font-size="16" '
        f'font-weight="600" fill="#111">{escape(quantity)} ({escape(unit)}) — discrete observations, no interpolation</text>',
    ]
    # Legend
    lx = margin_left
    for source, color, marker in sources:
        out.append(
            f'<g><line x1="{lx}" y1="40" x2="{lx + 18}" y2="40" stroke="{color}" stroke-width="2"/>'
            f'<text x="{lx + 24}" y="44" font-family="sans-serif" font-size="12" fill="#222">{source}</text></g>')
        lx += 130
    out.append(f'<text x="{width - margin_right - 340}" y="44" font-family="sans-serif" '
               f'font-size="11" fill="#555">aligned UTC: {escape(start.isoformat())} .. {escape(end.isoformat())}</text>')
    for panel_index, phase in enumerate(phases):
        top = margin_top + panel_index * panel_height
        bottom = top + panel_height - 24
        all_series = []
        for source, color, marker in sources:
            data = series.get(source, {}).get(phase, [])
            all_series.append((source, color, marker, data))
        values = [item["value"] for _, _, _, data in all_series for item in data]
        y_min = min(values) if values else -1.0
        y_max = max(values) if values else 1.0
        if math.isclose(y_min, y_max):
            pad = max(abs(y_min) * 0.1, 1.0)
            y_min -= pad
            y_max += pad
        else:
            pad = (y_max - y_min) * 0.08
            y_min -= pad
            y_max += pad

        def xpos(aligned_at: datetime) -> float:
            return margin_left + ((aligned_at - start).total_seconds() / duration_s) * plot_width

        def ypos(value: float) -> float:
            return bottom - ((value - y_min) / (y_max - y_min)) * (bottom - top - 16)

        out.append(f'<rect x="{margin_left}" y="{top + 14}" width="{plot_width}" '
                   f'height="{bottom - top - 14}" fill="none" stroke="#bbbbbb"/>')
        out.append(f'<text x="12" y="{top + 30}" font-family="sans-serif" font-size="13" '
                   f'font-weight="600" fill="#111">{escape(phase)}</text>')
        # y ticks
        for tick in range(5):
            value = y_min + (y_max - y_min) * tick / 4
            y = ypos(value)
            out.append(f'<line x1="{margin_left - 4}" y1="{y:.2f}" x2="{margin_left}" y2="{y:.2f}" stroke="#888"/>')
            out.append(f'<text x="{margin_left - 7}" y="{y + 3:.2f}" text-anchor="end" '
                       f'font-family="sans-serif" font-size="10" fill="#555">{value:.2f}</text>')
        if y_min <= 0 <= y_max:
            y0 = ypos(0.0)
            out.append(f'<line x1="{margin_left}" y1="{y0:.2f}" x2="{margin_left + plot_width}" '
                       f'y2="{y0:.2f}" stroke="#999" stroke-dasharray="3 3"/>')
        # x ticks
        for tick in range(5):
            fraction = tick / 4
            x = margin_left + fraction * plot_width
            dt = start + _seconds(duration_s * fraction)
            out.append(f'<line x1="{x:.2f}" y1="{bottom}" x2="{x:.2f}" y2="{bottom + 4}" stroke="#888"/>')
            label = dt.strftime("%H:%M:%S")
            out.append(f'<text x="{x:.2f}" y="{bottom + 17}" text-anchor="middle" '
                       f'font-family="sans-serif" font-size="10" fill="#555">{label}</text>')
        out.append(f'<text x="12" y="{bottom + 3}" font-family="sans-serif" font-size="10" '
                   f'fill="#555">{escape(unit)}</text>')
        if not values:
            out.append(f'<text x="{margin_left + plot_width / 2:.1f}" y="{(top + bottom) / 2:.1f}" '
                       f'text-anchor="middle" font-family="sans-serif" font-size="12" '
                       f'fill="#777">no observations</text>')
        for source, color, marker, data in all_series:
            # Discrete markers only; no lines/interpolation across gaps.
            for item in data:
                x = xpos(_parse_timestamp(item["aligned_at"]))
                y = ypos(item["value"])
                if marker == "circle":
                    out.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="3" fill="none" stroke="{color}" stroke-width="1.3"/>')
                elif marker == "square":
                    out.append(f'<rect x="{x - 3:.2f}" y="{y - 3:.2f}" width="6" height="6" '
                               f'fill="none" stroke="{color}" stroke-width="1.3"/>')
                else:
                    out.append(f'<path d="M {x:.2f} {y - 3.5:.2f} L {x + 3.2:.2f} {y + 3:.2f} '
                               f'L {x - 3.2:.2f} {y + 3:.2f} Z" fill="none" stroke="{color}" stroke-width="1.3"/>')
    out.append("</svg>\n")
    return "\n".join(out)


def compare_three_sources(*, emonio_export: str | Path | None = None,
                          chint_export: str | Path | None = None,
                          sofar_export: str | Path | None = None,
                          emonio_path: str | Path | None = None,
                          chint_path: str | Path | None = None,
                          sofar_path: str | Path | None = None,
                          start: str | datetime | None = None,
                          end: str | datetime | None = None,
                          anchor: str = "emonio",
                          tolerance_s: float = 2.0,
                          phase_map: Mapping[str, str] | None = None,
                          phase_mapping_status: str | None = None,
                          clock_offsets_s: Mapping[str, float] | None = None,
                          chint_meter_id: str | None = None,
                          sofar_device_id: str | None = None,
                          output_json: str | Path | None = None,
                          analysis_dir: str | Path | None = None,
                          max_sample_pairs: int = 20,
                          plot_width: int = 1120) -> dict:
    """Load three exports, align by nearest timestamps, compute stats and plots."""
    emonio_export = emonio_export or emonio_path
    chint_export = chint_export or chint_path
    sofar_export = sofar_export or sofar_path
    missing = [name for name, value in (("emonio_export", emonio_export),
                                        ("chint_export", chint_export),
                                        ("sofar_export", sofar_export))
               if not value]
    if missing:
        raise ValueError(f"missing required exports: {', '.join(missing)}")
    if anchor not in ("emonio", "chint", "sofar"):
        raise ValueError("anchor must be emonio, chint or sofar")
    if tolerance_s < 0:
        raise ValueError("tolerance_s must be non-negative")
    start_at = _parse_timestamp(start, field="start") if start is not None else None
    end_at = _parse_timestamp(end, field="end") if end is not None else None
    if start_at is not None and end_at is not None and start_at > end_at:
        raise ValueError("start must not be after end")
    offsets = {name: float((clock_offsets_s or {}).get(name, 0.0))
               for name in ("emonio", "chint", "sofar")}
    mapping, mapping_status = _parse_phase_mapping(phase_map, phase_mapping_status)

    em_samples, em_meta = load_emonio_export(
        emonio_export, start=start_at, end=end_at,
        clock_offset_s=offsets["emonio"], phase_map=mapping)
    ch_samples, ch_meta = load_chint_export(
        chint_export, start=start_at, end=end_at,
        clock_offset_s=offsets["chint"], phase_map=mapping,
        meter_id=chint_meter_id)
    so_samples, so_meta = load_sofar_pcc_export(
        sofar_export, start=start_at, end=end_at,
        clock_offset_s=offsets["sofar"], device_id=sofar_device_id)

    all_samples = {"emonio": em_samples, "chint": ch_samples, "sofar": so_samples}
    metas = {"emonio": em_meta, "chint": ch_meta, "sofar": so_meta}
    if start_at is None or end_at is None:
        all_times = [_parse_timestamp(s["aligned_at"]) for samples in all_samples.values()
                     for s in samples]
        if all_times:
            derived_start = min(all_times)
            derived_end = max(all_times)
        else:
            derived_start = derived_end = datetime(1970, 1, 1, tzinfo=timezone.utc)
        if start_at is None:
            start_at = derived_start
        if end_at is None:
            end_at = derived_end
        window_source = "derived_from_loaded_samples"
    else:
        window_source = "user_specified_aligned_utc"

    # Filter again after derived bounds (loaders already filtered user bounds).
    for source, samples in all_samples.items():
        all_samples[source] = [
            s for s in samples
            if start_at <= _parse_timestamp(s["aligned_at"]) <= end_at
        ]
        all_samples[source].sort(key=lambda s: (
            _parse_timestamp(s["aligned_at"]), s["phase"], s["quantity"]))
    indexed: dict[str, dict[tuple[str, str], list[dict]]] = {}
    for source, samples in all_samples.items():
        idx: dict[tuple[str, str], list[dict]] = {}
        for sample in samples:
            idx.setdefault((sample["phase"], sample["quantity"]), []).append(sample)
        indexed[source] = idx

    comparison_rows: list[dict] = []
    aligned_rows_all: list[dict] = []
    for quantity in CANONICAL_QUANTITIES:
        for phase in CANONICAL_PHASES:
            key = (phase, quantity)
            anchor_samples = indexed[anchor].get(key, [])
            rows_for_key = []
            for anchor_sample in anchor_samples:
                at = _parse_timestamp(anchor_sample["aligned_at"])
                row = {
                    "quantity": quantity,
                    "phase": phase,
                    "unit": anchor_sample["unit"],
                    "anchor_source": anchor,
                    "anchor_native_phase": anchor_sample["phase_native"],
                    "anchor_observed_at": anchor_sample["observed_at"],
                    "anchor_aligned_at": anchor_sample["aligned_at"],
                    "sources": {},
                }
                for source in ("emonio", "chint", "sofar"):
                    if source == anchor:
                        matched = {"offset_s": 0.0, "sample": anchor_sample}
                    else:
                        matched = _nearest(indexed[source].get(key, []), at, tolerance_s)
                    row["sources"][source] = (
                        None if matched is None else {
                            "offset_s": matched["offset_s"],
                            **_source_sample_brief(matched["sample"]),
                        })
                rows_for_key.append(row)
                aligned_rows_all.append(row)

            if not rows_for_key and not any(indexed[s].get(key) for s in indexed):
                continue
            comparisons = {}
            for source in ("emonio", "chint", "sofar"):
                values = [row["sources"][source]["value"]
                          for row in rows_for_key
                          if row["sources"][source] is not None]
                matched_offsets = [row["sources"][source]["offset_s"]
                                   for row in rows_for_key
                                   if row["sources"][source] is not None]
                comparisons[source] = {
                    "aligned_present": len(values),
                    "aligned_missing": len(rows_for_key) - len(values),
                    "source_samples_in_window": len(indexed[source].get(key, [])),
                    "aligned_value_stats": _value_stats(values),
                    "matched_offset_s": _value_stats(matched_offsets),
                }
            pairwise = {}
            for left, right in (("emonio", "chint"), ("emonio", "sofar"),
                                ("chint", "sofar")):
                pairs = [
                    (row["sources"][left]["value"], row["sources"][right]["value"])
                    for row in rows_for_key
                    if row["sources"][left] is not None and
                    row["sources"][right] is not None
                ]
                diffs = [a - b for a, b in pairs]
                signs = sum(1 for a, b in pairs
                            if abs(a) > 0 and abs(b) > 0 and (a > 0) != (b > 0))
                pairwise[f"{left}_minus_{right}"] = {
                    "paired_count": len(pairs),
                    "difference_stats": _value_stats(diffs),
                    "sign_disagreements": signs,
                    "sign_disagreement_fraction": (signs / len(pairs) if pairs else None),
                }
            sample_pairs = []
            for row in rows_for_key[:max_sample_pairs]:
                sample_pairs.append({
                    "anchor_observed_at": row["anchor_observed_at"],
                    "anchor_aligned_at": row["anchor_aligned_at"],
                    "sources": {
                        source: (None if row["sources"][source] is None else {
                            "value": row["sources"][source]["value"],
                            "native_phase": row["sources"][source]["native_phase"],
                            "phase": row["sources"][source]["phase"],
                            "observed_at_raw": row["sources"][source]["observed_at_raw"],
                            "aligned_at": row["sources"][source]["aligned_at"],
                            "offset_s": row["sources"][source]["offset_s"],
                            "raw_words": row["sources"][source]["raw_words"],
                            "sign_status": row["sources"][source]["sign_status"],
                            "semantic_status": row["sources"][source]["semantic_status"],
                            "provenance": row["sources"][source]["provenance"],
                        })
                        for source in ("emonio", "chint", "sofar")
                    },
                })
            unit = next((indexed[s][key][0]["unit"] for s in ("emonio", "chint", "sofar")
                         if indexed[s].get(key)), "")
            comparison_rows.append({
                "quantity": quantity,
                "phase": phase,
                "unit": unit,
                "anchor": anchor,
                "anchor_samples": len(rows_for_key),
                "sources": comparisons,
                "pairwise": pairwise,
                "sample_pairs": sample_pairs,
                "alignment": {
                    "method": "nearest stored sample at or around anchor timestamp",
                    "tolerance_s": tolerance_s,
                    "simultaneous": False,
                    "interpolation": False,
                },
            })

    # Independent window statistics for all source/phase/quantity combinations.
    independent_stats: dict[str, dict[str, dict]] = {}
    for source in ("emonio", "chint", "sofar"):
        independent_stats[source] = {}
        for phase in CANONICAL_PHASES:
            for quantity in CANONICAL_QUANTITIES:
                subset = indexed[source].get((phase, quantity), [])
                if not subset:
                    continue
                stats = _value_stats(s["value"] for s in subset)
                independent_stats[source][f"{quantity}:{phase}"] = {
                    "quantity": quantity, "phase": phase,
                    "unit": subset[0]["unit"],
                    "sample_count": len(subset),
                    **stats,
                }

    report = {
        "contract": "three_source_electrical_comparison_v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "read_only_offline": True,
        "window": {
            "start": start_at.isoformat(),
            "end": end_at.isoformat(),
            "applied_to": "aligned_utc",
            "source": window_source,
        },
        "sources": metas,
        "clock_offsets_s": offsets,
        "clock_offset_definition": "aligned_utc = observed_utc + offset_seconds",
        "phase_mapping": {
            "mapping": mapping,
            "status": mapping_status,
            "raw_native_phase_preserved": True,
            "verified_physical_wiring": False,
            "note": ("A/B/C -> L1/L2/L3 is an assumed mapping unless explicitly "
                     "supplied; no phase relabeling of raw evidence is performed."),
        },
        "sign_conventions": {
            "emonio": "reported signs preserved; not mapped to import/export or charge/discharge",
            "chint": "signed P/Q preserved; not mapped to import/export; PF inductive +, capacitive -",
            "sofar": "exported sign_status preserved; not assumed equal to physical import/export",
        },
        "ct_pt_provenance": {
            "chint": ch_meta.get("ct_pt_provenance"),
            "note": ("CHINT comparison uses secondary-side values only; observed "
                     "CT/PT ratios are provenance and never applied automatically."),
        },
        "alignment": {
            "anchor": anchor,
            "tolerance_s": tolerance_s,
            "method": "nearest stored sample within tolerance",
            "simultaneous": False,
            "interpolation": False,
            "note": ("Nearest-time alignment is an offline convenience; offsets "
                     "are reported and no interpolation or clock repair is hidden."),
        },
        "coverage": {
            "samples_by_source": {s: len(all_samples[s]) for s in all_samples},
            "rows_by_source": {s: metas[s]["rows_in_window"] for s in metas},
            "missingness_preserved": True,
        },
        "independent_statistics": independent_stats,
        "comparisons": comparison_rows,
        "limitations": [
            "No source is substituted for or promoted above another.",
            "Nearest-time pairing is not simultaneous measurement.",
            "Phase mapping and physical CT/measurement points remain unverified.",
            "Emonio and CHINT exports may contain different requested quantities or cadence.",
            "Statistics and plots are descriptive, not causal or calibration proof.",
        ],
    }

    if analysis_dir:
        _write_analysis_artifacts(
            Path(analysis_dir), report, aligned_rows_all,
            indexed, start_at, end_at, plot_width=plot_width)
    if output_json:
        out = Path(output_json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
        report["output_json"] = str(out)
    return report


def _write_analysis_artifacts(analysis_dir: Path, report: dict,
                              aligned_rows: list[dict],
                              indexed: dict[str, dict[tuple[str, str], list[dict]]],
                              start: datetime, end: datetime,
                              *, plot_width: int = 1120) -> None:
    analysis_dir.mkdir(parents=True, exist_ok=True)
    # Statistics CSVs
    with (analysis_dir / "source_statistics.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["source", "phase", "quantity", "unit", "sample_count",
                         "min", "max", "mean", "median", "std", "p05", "p95"])
        for source, datasets in report["independent_statistics"].items():
            for item in sorted(datasets.values(),
                               key=lambda x: (x["quantity"], x["phase"])):
                writer.writerow([
                    source, item["phase"], item["quantity"], item["unit"],
                    item.get("sample_count"), item.get("min"), item.get("max"),
                    item.get("mean"), item.get("median"), item.get("std"),
                    item.get("p05"), item.get("p95"),
                ])
    with (analysis_dir / "aligned_differences.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["quantity", "phase", "unit", "pair", "paired_count",
                         "diff_min", "diff_max", "diff_mean", "diff_median",
                         "diff_std", "diff_p05", "diff_p95", "sign_disagreements",
                         "sign_disagreement_fraction"])
        for item in report["comparisons"]:
            for pair, details in item["pairwise"].items():
                stats = details.get("difference_stats") or {}
                writer.writerow([
                    item["quantity"], item["phase"], item["unit"], pair,
                    details.get("paired_count"), stats.get("min"), stats.get("max"),
                    stats.get("mean"), stats.get("median"), stats.get("std"),
                    stats.get("p05"), stats.get("p95"),
                    details.get("sign_disagreements"),
                    details.get("sign_disagreement_fraction"),
                ])
    with (analysis_dir / "aligned_samples.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow([
            "quantity", "phase", "unit", "anchor_source",
            "emonio_observed_at", "emonio_aligned_at", "emonio_value", "emonio_raw_words",
            "chint_observed_at", "chint_aligned_at", "chint_value", "chint_raw_words",
            "chint_ratio_status", "chint_ratio_ir_at", "chint_ratio_ur_at",
            "chint_primary_status",
            "sofar_observed_at", "sofar_aligned_at", "sofar_value", "sofar_raw_words",
        ])
        for row in aligned_rows:
            srcs = row["sources"]
            def col(source, field, default=""):
                item = srcs.get(source)
                if item is None:
                    return default
                if field == "raw_words":
                    return json.dumps(item.get(field), sort_keys=True) if item.get(field) is not None else ""
                if field.startswith("provenance."):
                    return item.get("provenance", {}).get(field.split(".", 1)[1], default)
                return item.get(field, default)
            writer.writerow([
                row["quantity"], row["phase"], row["unit"], row["anchor_source"],
                col("emonio", "observed_at_raw"), col("emonio", "aligned_at"),
                col("emonio", "value"), col("emonio", "raw_words"),
                col("chint", "observed_at_raw"), col("chint", "aligned_at"),
                col("chint", "value"), col("chint", "raw_words"),
                col("chint", "provenance.ratio_status"),
                col("chint", "provenance.ratio_ir_at"),
                col("chint", "provenance.ratio_ur_at"),
                col("chint", "provenance.primary_status"),
                col("sofar", "observed_at_raw"), col("sofar", "aligned_at"),
                col("sofar", "value"), col("sofar", "raw_words"),
            ])
    # One multi-panel SVG per quantity (L1, L2, L3, total).
    for quantity in CANONICAL_QUANTITIES:
        series: dict[str, dict[str, list[dict]]] = {
            source: {phase: [] for phase in CANONICAL_PHASES}
            for source in ("emonio", "chint", "sofar")
        }
        unit = ""
        any_data = False
        for source in ("emonio", "chint", "sofar"):
            for phase in CANONICAL_PHASES:
                data = indexed[source].get((phase, quantity), [])
                series[source][phase] = data
                if data:
                    any_data = True
                    unit = data[0]["unit"] or unit
        if not any_data:
            continue
        svg = _render_svg_time_series(
            quantity=quantity, unit=unit, series=series,
            start=start, end=end, width=plot_width)
        (analysis_dir / f"{quantity}_time_series.svg").write_text(svg, encoding="utf-8")
