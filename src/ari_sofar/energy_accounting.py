"""Shared numerical energy-accounting helpers (Phase 8.2B / WP-04).

This module is the single numerical policy used by the RAM-first summary
writer, the shared-snapshot ``/energy`` route and the Battery Energy Balance
calculator.  It implements:

* half-open observation intervals ``[start, end)``;
* exact piecewise-linear directional integration of power over each segment
  (zero crossings are split analytically; clamped-endpoint trapezoids are
  never used);
* signed API semantics ``positive_kwh >= 0``, ``negative_kwh <= 0`` and
  ``net_kwh == positive_kwh + negative_kwh``;
* explicit source-convention metadata with unresolved physical
  interpretations left unqualified;
* exact summary interval selection, duplicate/conflict classification,
  boundary exclusion and truthful coverage accounting without capping
  overcoverage away.

No hardware, database or network access occurs here.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from typing import Any, Iterable, Mapping, Sequence

ENERGY_ACCOUNTING_CONTRACT = "ari_sofar_energy_accounting_v1"
INTERVAL_SEMANTICS = "half_open_[start,end)"

DIRECTIONAL_DEFINITION = {
    "interval": INTERVAL_SEMANTICS,
    "E_positive": (
        "integral of max(P(t), 0) over [start,end) using exact "
        "piecewise-linear segments with analytic zero-crossing split"
    ),
    "E_negative_magnitude": (
        "integral of max(-P(t), 0) over [start,end); stored as non-negative "
        "counter magnitude internally"
    ),
    "negative_kwh": (
        "signed API value = -E_negative_magnitude / 1000, therefore <= 0"
    ),
    "net_kwh": "positive_kwh + negative_kwh = (E_positive - E_negative)/1000",
    "units": "W*s / 3600 = Wh; Wh / 1000 = kWh",
    "zero_crossing": (
        "exact analytic triangular split at the linear zero crossing; never "
        "trapezoid of clamped endpoint transforms"
    ),
    "duplicates": (
        "identical duplicate records are deduplicated once; conflicting "
        "records for the same timestamp/interval are excluded explicitly"
    ),
}

# Source convention metadata.  Physical interpretations that are not proven
# are deliberately labelled unresolved rather than silently assigned.
SOURCE_CONVENTIONS: dict[str, dict[str, Any]] = {
    "battery1_power": {
        "register": "0x0606",
        "encoding": "I16 signed x10 W",
        "signed": True,
        "positive_component": "battery_charge",
        "negative_component": "battery_discharge",
        "physical_interpretation": "charge_positive_documented_and_empirically_supported",
        "qualification": "signed_register_documented",
    },
    "inverter_active_power_total": {
        "register": "0x0485",
        "encoding": "I16 signed x10 W",
        "signed": True,
        "positive_component": "reported_positive_active_power",
        "negative_component": "reported_negative_active_power",
        "physical_interpretation": "signed_reported_preserved_direction_unresolved",
        "qualification": "signed_register_documented",
    },
    "pcc_active_power_total": {
        "register": "0x0488",
        "encoding": "I16 signed x10 W",
        "signed": True,
        "positive_component": "pcc_positive_active_power_reported",
        "negative_component": "pcc_negative_active_power_reported",
        "physical_interpretation": "pcc_provenance_and_direction_unresolved",
        "qualification": "signed_register_documented_interpretation_unresolved",
    },
    "load_active_power_total": {
        "register": "0x0504",
        "encoding": "I16 signed x10 W",
        "signed": True,
        "positive_component": "reported_positive_load_active_power",
        "negative_component": "reported_negative_load_active_power",
        "physical_interpretation": "signed_load_eps_preserved_direction_unresolved",
        "qualification": "signed_register_documented",
    },
    "pv1_power": {
        "register": "0x0586",
        "encoding": "U16 unsigned x10 W",
        "signed": False,
        "positive_component": "pv_positive_power",
        "negative_component": "not_physically_possible_unsigned_register",
        "physical_interpretation": "unsigned_power_reported",
        "qualification": "physical_unsigned_register_documented",
    },
    "pv2_power": {
        "register": "0x0589",
        "encoding": "U16 unsigned x10 W",
        "signed": False,
        "positive_component": "pv_positive_power",
        "negative_component": "not_physically_possible_unsigned_register",
        "physical_interpretation": "unsigned_power_reported",
        "qualification": "physical_unsigned_register_documented",
    },
    "pcu_selected_lv_power_w": {
        "register": "0x602F",
        "encoding": "I16 signed x10 W",
        "signed": True,
        "positive_component": "pcu_low_side_positive_power",
        "negative_component": "pcu_low_side_negative_power",
        "physical_interpretation": "pcu_low_side_aggregate_scope_unresolved",
        "qualification": "signed_register_documented_interpretation_unresolved",
    },
}

for _phase in ("l1", "l2", "l3"):
    SOURCE_CONVENTIONS[f"inverter_active_power_{_phase}"] = {
        "encoding": "I16 signed x10 W",
        "signed": True,
        "positive_component": "reported_positive_active_power",
        "negative_component": "reported_negative_active_power",
        "physical_interpretation": "signed_reported_preserved_direction_unresolved",
        "qualification": "signed_register_documented",
    }
    SOURCE_CONVENTIONS[f"pcc_active_power_{_phase}"] = {
        "encoding": "I16 signed x10 W",
        "signed": True,
        "positive_component": "pcc_positive_active_power_reported",
        "negative_component": "pcc_negative_active_power_reported",
        "physical_interpretation": "pcc_provenance_and_direction_unresolved",
        "qualification": "signed_register_documented_interpretation_unresolved",
    }
    SOURCE_CONVENTIONS[f"load_active_power_{_phase}"] = {
        "encoding": "I16 signed x10 W",
        "signed": True,
        "positive_component": "reported_positive_load_active_power",
        "negative_component": "reported_negative_load_active_power",
        "physical_interpretation": "signed_load_eps_preserved_direction_unresolved",
        "qualification": "signed_register_documented",
    }

# Channel -> directional summary counter names.  Existing counter names are
# retained for backward compatibility where they already existed.
CHANNEL_ENERGY_COUNTERS: dict[str, dict[str, str]] = {
    "battery1_power": {
        "positive": "integrated_battery_charge_wh",
        "negative": "integrated_battery_discharge_wh",
        "net": "integrated_battery_net_wh",
    },
    "inverter_active_power_total": {
        "positive": "integrated_inverter_ac_positive_wh",
        "negative": "integrated_inverter_ac_negative_wh",
        "net": "integrated_inverter_ac_wh",
    },
    "pcc_active_power_total": {
        "positive": "integrated_pcc_export_wh",
        "negative": "integrated_pcc_import_wh",
        "net": "integrated_pcc_net_wh",
    },
    "load_active_power_total": {
        "positive": "integrated_load_positive_wh",
        "negative": "integrated_load_negative_wh",
        "net": "integrated_load_wh",
    },
    "pv1_power": {
        "positive": "integrated_pv1_positive_wh",
        "negative": "integrated_pv1_negative_wh",
        "net": "integrated_pv1_net_wh",
    },
    "pv2_power": {
        "positive": "integrated_pv2_positive_wh",
        "negative": "integrated_pv2_negative_wh",
        "net": "integrated_pv2_net_wh",
    },
    # Legacy aggregate PV counters (pv1+pv2) remain for compatibility.
    "pv_total": {
        "positive": "integrated_pv_positive_wh",
        "negative": "integrated_pv_negative_wh",
        "net": "integrated_pv_wh",
    },
}
for _phase in ("l1", "l2", "l3"):
    CHANNEL_ENERGY_COUNTERS[f"inverter_active_power_{_phase}"] = {
        "positive": f"integrated_inverter_ac_{_phase}_positive_wh",
        "negative": f"integrated_inverter_ac_{_phase}_negative_wh",
        "net": f"integrated_inverter_ac_{_phase}_net_wh",
    }
    CHANNEL_ENERGY_COUNTERS[f"pcc_active_power_{_phase}"] = {
        "positive": f"integrated_pcc_{_phase}_positive_wh",
        "negative": f"integrated_pcc_{_phase}_negative_wh",
        "net": f"integrated_pcc_{_phase}_net_wh",
    }
    CHANNEL_ENERGY_COUNTERS[f"load_active_power_{_phase}"] = {
        "positive": f"integrated_load_{_phase}_positive_wh",
        "negative": f"integrated_load_{_phase}_negative_wh",
        "net": f"integrated_load_{_phase}_net_wh",
    }


def source_convention(channel: str) -> dict[str, Any]:
    """Return a copy of explicit source-convention metadata for ``channel``."""
    entry = SOURCE_CONVENTIONS.get(channel)
    if entry is not None:
        return dict(entry)
    return {
        "signed": None,
        "physical_interpretation": "unresolved_not_documented",
        "qualification": "unresolved",
    }


def directional_metadata(channel: str) -> dict[str, Any]:
    return {
        "contract": ENERGY_ACCOUNTING_CONTRACT,
        "channel": channel,
        "source_convention": source_convention(channel),
        "directional_definition": dict(DIRECTIONAL_DEFINITION),
        "interval_semantics": INTERVAL_SEMANTICS,
        "net_sign_convention": "positive_kwh >= 0; negative_kwh <= 0; net_kwh = positive_kwh + negative_kwh",
    }


def parse_ts(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso_ts(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def finite(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def segment_directional_energy_wh(
    p0: float, p1: float, dt_seconds: float, *, signed: bool = True,
) -> dict[str, float]:
    """Exact directional energy of one linear power segment in Wh.

    Returns positive magnitude, negative magnitude (both >= 0) and signed net.
    Zero crossings are split analytically, not by trapezoid of clamped
    endpoint transforms.
    """
    p0 = float(p0)
    p1 = float(p1)
    dt = float(dt_seconds)
    if not (math.isfinite(p0) and math.isfinite(p1) and math.isfinite(dt)):
        raise ValueError("power and duration must be finite")
    if dt < 0:
        raise ValueError("segment duration must be non-negative")
    if not signed and (p0 < 0 or p1 < 0):
        raise ValueError("negative power on physically unsigned channel")
    if dt == 0:
        return {"positive_wh": 0.0, "negative_wh": 0.0, "net_wh": 0.0}
    if p0 >= 0.0 and p1 >= 0.0:
        positive = 0.5 * (p0 + p1) * dt / 3600.0
        return {"positive_wh": positive, "negative_wh": 0.0, "net_wh": positive}
    if p0 <= 0.0 and p1 <= 0.0:
        negative = -0.5 * (p0 + p1) * dt / 3600.0
        return {"positive_wh": 0.0, "negative_wh": negative, "net_wh": -negative}
    total = abs(p0) + abs(p1)
    if total == 0.0:
        return {"positive_wh": 0.0, "negative_wh": 0.0, "net_wh": 0.0}
    if p0 > 0.0:
        first_s = dt * p0 / total
        second_s = dt - first_s
        positive = 0.5 * p0 * first_s / 3600.0
        negative = 0.5 * abs(p1) * second_s / 3600.0
    else:
        first_s = dt * abs(p0) / total
        second_s = dt - first_s
        negative = 0.5 * abs(p0) * first_s / 3600.0
        positive = 0.5 * p1 * second_s / 3600.0
    return {
        "positive_wh": positive,
        "negative_wh": negative,
        "net_wh": positive - negative,
    }


def _record_interval(record: Mapping[str, Any]) -> tuple[datetime | None, datetime | None]:
    return parse_ts(record.get("delta_start_at")), parse_ts(record.get("delta_end_at"))


def _record_timestamp(record: Mapping[str, Any]) -> datetime | None:
    for key in ("recorded_at", "response_received_at", "delta_start_at"):
        parsed = parse_ts(record.get(key))
        if parsed is not None:
            return parsed
    return None


def _record_covered(record: Mapping[str, Any]) -> float:
    value = finite(record.get("covered_seconds"))
    return max(0.0, float(value)) if value is not None else 0.0


def _record_sample_count(record: Mapping[str, Any]) -> int:
    value = finite(record.get("sample_count"))
    return max(0, int(value)) if value is not None else 1


def _record_max_gap(record: Mapping[str, Any]) -> float | None:
    value = finite(record.get("max_gap_s"))
    if value is not None:
        return max(0.0, float(value))
    details = record.get("quality_details")
    if isinstance(details, Mapping):
        nested = finite(details.get("max_gap_s"))
        if nested is not None:
            return max(0.0, float(nested))
    return None


def _record_quality(record: Mapping[str, Any]) -> str:
    quality = record.get("quality")
    return str(quality) if quality is not None else ""


def _is_missing_record(record: Mapping[str, Any]) -> bool:
    quality = _record_quality(record)
    if quality in ("summary_missing", "missing") or quality.endswith("_missing"):
        return True
    if record.get("outcome") == "missing":
        return True
    value = finite(record.get("value"))
    delta = finite(record.get("delta_wh"))
    first = finite(record.get("first_value", record.get("first")))
    last = finite(record.get("last_value", record.get("last")))
    return delta is None and value is None and first is None and last is None


def _record_signature(record: Mapping[str, Any]) -> tuple[Any, ...]:
    start, end = _record_interval(record)
    details = record.get("quality_details")
    try:
        details_signature = json.dumps(
            details, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        details_signature = repr(details)
    return (
        iso_ts(start) if start else None,
        iso_ts(end) if end else None,
        finite(record.get("delta_wh")),
        _record_covered(record),
        _record_sample_count(record),
        finite(record.get("gap_count")) or 0,
        _record_quality(record),
        finite(record.get("first_value", record.get("first"))),
        finite(record.get("last_value", record.get("last"))),
        finite(record.get("value")),
        finite(record.get("max_gap_s")),
        str(record.get("outcome")),
        details_signature,
    )


def _signatures_equal(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
    if len(a) != len(b):
        return False
    for left, right in zip(a, b):
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            if not math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9):
                return False
        elif left != right:
            return False
    return True


def prepare_channel_records(
    samples: Sequence[Mapping[str, Any]], channel: str,
    start: datetime, end: datetime,
) -> dict[str, Any]:
    """Normalise one energy channel's summary/raw records.

    Exact interval bounds (``delta_start_at``/``delta_end_at``) are required;
    legacy rows without them are classified explicitly and never silently
    reinterpreted as exact requested-window energy.
    """
    exclusions: list[dict[str, Any]] = []
    legacy_records: list[Mapping[str, Any]] = []
    missing_rows: list[Mapping[str, Any]] = []
    boundary: list[dict[str, Any]] = []
    outside: int = 0
    duplicates_identical = 0
    conflicts = 0
    by_recorded_key: dict[Any, list[dict[str, Any]]] = {}

    for sample in samples:
        if not isinstance(sample, Mapping) or sample.get("name") != channel:
            continue
        recorded = _record_timestamp(sample)
        quality = _record_quality(sample)
        if "integrity_conflict" in quality or "conflict" in quality:
            conflicts += 1
            exclusions.append({
                "channel": channel, "reason": "conflicting_or_integrity_marked_row",
                "recorded_at": iso_ts(recorded) if recorded else None,
                "quality": quality,
            })
            continue
        if _is_missing_record(sample):
            if recorded is not None and start <= recorded < end:
                missing_rows.append(sample)
                exclusions.append({
                    "channel": channel,
                    "reason": "missing_source_summary_row_not_zero_energy",
                    "recorded_at": iso_ts(recorded),
                    "quality": quality,
                })
            else:
                outside += 1
            continue
        if sample.get("reset_detected") is True or "reset" in quality:
            exclusions.append({
                "channel": channel,
                "reason": "counter_reset_or_rollover_not_interval_energy",
                "recorded_at": iso_ts(recorded) if recorded else None,
                "quality": quality,
            })
            continue
        delta_probe = finite(sample.get("delta_wh"))
        first_probe = finite(sample.get("first_value", sample.get("first")))
        last_probe = finite(sample.get("last_value", sample.get("last")))
        if delta_probe is None and (first_probe is None or last_probe is None) \
                and finite(sample.get("value")) is not None:
            exclusions.append({
                "channel": channel,
                "reason": "value_only_cumulative_not_interval_energy",
                "recorded_at": iso_ts(recorded) if recorded else None,
                "value": finite(sample.get("value")),
                "quality": quality,
            })
            continue
        delta_start, delta_end = _record_interval(sample)
        if delta_start is None or delta_end is None:
            # New-schema rows with a known non-legacy integration basis but no
            # valid integrated interval are not silently reinterpreted either.
            if sample.get("integration_basis"):
                exclusions.append({
                    "channel": channel,
                    "reason": "summary_no_integrated_interval_bounds",
                    "recorded_at": iso_ts(recorded) if recorded else None,
                    "integration_basis": sample.get("integration_basis"),
                })
                continue
            # Legacy summary row: explicit boundary metadata unavailable.
            legacy_records.append(sample)
            exclusions.append({
                "channel": channel,
                "reason": "legacy_summary_missing_interval_bounds",
                "recorded_at": iso_ts(recorded) if recorded else None,
            })
            continue
        if delta_end <= delta_start:
            exclusions.append({
                "channel": channel,
                "reason": "invalid_interval_bounds",
                "delta_start_at": iso_ts(delta_start),
                "delta_end_at": iso_ts(delta_end),
            })
            continue
        delta = finite(sample.get("delta_wh"))
        derived = False
        if delta is None:
            first = finite(sample.get("first_value", sample.get("first")))
            last = finite(sample.get("last_value", sample.get("last")))
            if first is not None and last is not None:
                delta = last - first
                derived = True
        if delta is None:
            value = finite(sample.get("value"))
            reason = (
                "value_only_cumulative_not_interval_energy"
                if value is not None
                else "missing_delta_wh"
            )
            exclusions.append({
                "channel": channel,
                "reason": reason,
                "recorded_at": iso_ts(recorded) if recorded else None,
                "delta_start_at": iso_ts(delta_start),
                "delta_end_at": iso_ts(delta_end),
            })
            continue
        covered = _record_covered(sample)
        gap_count = int(finite(sample.get("gap_count")) or 0)
        span_seconds = (delta_end - delta_start).total_seconds()
        if ("partial" in quality or gap_count > 0) and \
                covered < 0.8 * span_seconds - 1e-9:
            exclusions.append({
                "channel": channel,
                "reason": "partial_bucket_coverage_below_quality_threshold",
                "recorded_at": iso_ts(recorded) if recorded else None,
                "delta_start_at": iso_ts(delta_start),
                "delta_end_at": iso_ts(delta_end),
                "covered_seconds": covered,
                "interval_seconds": span_seconds,
                "quality": quality,
                "gap_count": gap_count,
            })
            continue
        record = {
            "channel": channel,
            "recorded": recorded,
            "recorded_iso": iso_ts(recorded) if recorded else iso_ts(delta_start),
            "start": delta_start,
            "end": delta_end,
            "delta_wh": float(delta),
            "derived_first_last": derived,
            "covered_seconds": covered,
            "gap_count": gap_count,
            "sample_count": _record_sample_count(sample),
            "quality": quality,
            "max_gap_s": _record_max_gap(sample),
            "raw": dict(sample),
        }
        key = record["recorded_iso"]
        by_recorded_key.setdefault(key, []).append(record)

    deduped: list[dict[str, Any]] = []
    for key in sorted(by_recorded_key, key=lambda item: (parse_ts(item) or start, item)):
        group = by_recorded_key[key]
        if len(group) == 1:
            deduped.append(group[0])
            continue
        signatures = [_record_signature(item["raw"]) for item in group]
        if all(_signatures_equal(signatures[0], sig) for sig in signatures[1:]):
            duplicates_identical += len(group) - 1
            exclusions.append({
                "channel": channel,
                "reason": "identical_duplicate_record_deduplicated",
                "recorded_at": key,
                "count": len(group),
            })
            deduped.append(group[0])
        else:
            conflicts += len(group)
            exclusions.append({
                "channel": channel,
                "reason": "conflicting_duplicate_timestamp_excluded",
                "recorded_at": key,
                "count": len(group),
                "distinct_values": sorted({
                    json.dumps(list(sig), default=str) for sig in signatures
                }),
            })

    # Also deduplicate/conflict-check identical interval bounds with a
    # different recorded timestamp (late/out-of-order rows).
    by_interval: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in deduped:
        by_interval.setdefault(
            (iso_ts(record["start"]), iso_ts(record["end"])), []).append(record)
    unique_records: list[dict[str, Any]] = []
    for interval_key, group in by_interval.items():
        if len(group) == 1:
            unique_records.append(group[0])
            continue
        signatures = [_record_signature(item["raw"]) for item in group]
        if all(_signatures_equal(signatures[0], sig) for sig in signatures[1:]):
            duplicates_identical += len(group) - 1
            exclusions.append({
                "channel": channel,
                "reason": "identical_duplicate_interval_deduplicated",
                "delta_start_at": interval_key[0],
                "delta_end_at": interval_key[1],
                "count": len(group),
            })
            unique_records.append(group[0])
        else:
            conflicts += len(group)
            exclusions.append({
                "channel": channel,
                "reason": "conflicting_duplicate_interval_excluded",
                "delta_start_at": interval_key[0],
                "delta_end_at": interval_key[1],
                "count": len(group),
            })

    included: list[dict[str, Any]] = []
    legacy_relevant = 0
    for sample in legacy_records:
        recorded = _record_timestamp(sample)
        if recorded is None or start <= recorded < end:
            legacy_relevant += 1
    for record in sorted(
        unique_records,
        key=lambda item: (item["start"], item["end"], item["recorded_iso"]),
    ):
        if record["end"] <= start or record["start"] >= end:
            outside += 1
            continue
        if record["start"] >= start and record["end"] <= end:
            included.append(record)
            continue
        overlap_start = max(record["start"], start)
        overlap_end = min(record["end"], end)
        boundary.append({
            "channel": channel,
            "reason": "boundary_partial_chunk_excluded_not_clipped_as_exact",
            "delta_start_at": iso_ts(record["start"]),
            "delta_end_at": iso_ts(record["end"]),
            "requested_overlap_start": iso_ts(overlap_start),
            "requested_overlap_end": iso_ts(overlap_end),
            "requested_overlap_duration_s": max(
                0.0, (overlap_end - overlap_start).total_seconds()),
            "delta_wh": record["delta_wh"],
            "covered_seconds": record["covered_seconds"],
        })
        exclusions.append(boundary[-1])
    return {
        "channel": channel,
        "included": included,
        "missing_rows": missing_rows,
        "legacy_count": legacy_relevant,
        "legacy_total": len(legacy_records),
        "boundary": boundary,
        "outside": outside,
        "exclusions": exclusions,
        "duplicates_identical": duplicates_identical,
        "conflicts": conflicts,
    }


def _gap_count_between_records(records: Sequence[Mapping[str, Any]]) -> int:
    gaps = 0
    for previous, current in zip(records, records[1:]):
        if current["start"] > previous["end"]:
            gaps += 1
    return gaps


def _max_between_gap(records: Sequence[Mapping[str, Any]]) -> float | None:
    best = None
    for previous, current in zip(records, records[1:]):
        gap = (current["start"] - previous["end"]).total_seconds()
        if gap > 0 and (best is None or gap > best):
            best = gap
    return best


def _common_result_stub(reason: str, *, requested_duration: float,
                        channels: Sequence[str]) -> dict[str, Any]:
    return {
        "available": False,
        "reason": reason,
        "deltas": {channel: 0.0 for channel in channels},
        "coverage_fraction": 0.0,
        "coverage_fraction_raw": 0.0,
        "requested_duration_s": round(requested_duration, 6),
        "available_duration_s": 0.0,
        "valid_integrated_duration_s": 0.0,
        "missing_duration_s": round(max(0.0, requested_duration), 6),
        "excluded_duration_s": round(max(0.0, requested_duration), 6),
        "boundary_excluded_duration_s": 0.0,
        "capture_count": 0,
        "capture_counts_by_channel": {channel: 0 for channel in channels},
        "gap_count": 0,
        "max_gap_s": None,
        "aligned_buckets": 0,
        "union_buckets": 0,
        "aligned_bucket_ratio": 0.0,
        "common_start": None,
        "common_end": None,
        "actual_supported_interval": None,
        "actual_supported_intervals": [],
        "available_intervals": [],
        "excluded": [],
        "exclusions": [],
        "legacy_excluded": 0,
        "duplicate_identical_count": 0,
        "duplicate_conflict_count": 0,
        "boundary_excluded_count": 0,
        "overcoverage": False,
        "integrity_errors": [],
        "individual": {},
    }


def accumulate_energy_samples(
    samples: Sequence[Mapping[str, Any]], channels: Sequence[str],
    start: datetime, end: datetime, *,
    require_coverage_fraction: float = 0.0,
    min_aligned_ratio: float | None = None,
    capture_alignment_window_s: float | None = None,
) -> dict[str, Any]:
    """Accumulate exact summary intervals over [start,end).

    Individual channels are prepared via :func:`prepare_channel_records`.
    When more than one channel is passed, totals and coverage use the strict
    common aligned bucket timeline; individual channel summaries are returned
    in ``individual`` as well.
    """
    requested_duration = max(0.0, (end - start).total_seconds())
    channels = list(channels)
    if not channels:
        return _common_result_stub("no_channels_requested", requested_duration=requested_duration,
                                   channels=[])
    prepared = {
        channel: prepare_channel_records(samples, channel, start, end)
        for channel in channels
    }
    all_exclusions: list[dict[str, Any]] = []
    for channel in channels:
        all_exclusions.extend(prepared[channel]["exclusions"])

    legacy_count = sum(prepared[channel]["legacy_count"] for channel in channels)
    boundary_count = sum(len(prepared[channel]["boundary"]) for channel in channels)
    boundary_duration = sum(
        float(item.get("requested_overlap_duration_s") or 0.0)
        for channel in channels
        for item in prepared[channel]["boundary"]
    )
    duplicates_identical = sum(
        prepared[channel]["duplicates_identical"] for channel in channels)
    conflicts = sum(prepared[channel]["conflicts"] for channel in channels)
    missing_row_count = sum(
        len(prepared[channel]["missing_rows"]) for channel in channels)
    for channel in channels:
        for item in prepared[channel]["boundary"]:
            all_exclusions.append(item)

    individual: dict[str, dict[str, Any]] = {}
    for channel in channels:
        prep = prepared[channel]
        records = prep["included"]
        integrity_errors: list[str] = []
        for previous, current in zip(records, records[1:]):
            if current["start"] < previous["end"]:
                integrity_errors.append(
                    f"overlapping_exact_chunks:{channel}:"
                    f"{current['start'].isoformat()}<{previous['end'].isoformat()}")
        total_delta = sum(record["delta_wh"] for record in records)
        valid_duration = 0.0
        available_duration = 0.0
        for record in records:
            span = (record["end"] - record["start"]).total_seconds()
            covered = record["covered_seconds"]
            if covered > span + 1e-6:
                integrity_errors.append(
                    f"covered_seconds_exceeds_interval:{channel}:"
                    f"{covered:.6f}>{span:.6f}")
            valid_duration += covered
            available_duration += span
        if valid_duration > requested_duration + 1e-6:
            integrity_errors.append(
                f"overcoverage:{channel}:{valid_duration:.6f}>{requested_duration:.6f}")
        overcoverage = valid_duration > requested_duration + 1e-6
        coverage_raw = (
            valid_duration / requested_duration if requested_duration > 0 else 0.0)
        gaps = missing_row_count if len(channels) == 1 else 0
        gaps += sum(record["gap_count"] for record in records)
        gaps += _gap_count_between_records(records)
        max_gap_candidates = [
            record["max_gap_s"] for record in records
            if record["max_gap_s"] is not None
        ]
        between = _max_between_gap(records)
        if between is not None:
            max_gap_candidates.append(between)
        capture_count = sum(record["sample_count"] for record in records)
        max_gap = max(max_gap_candidates) if max_gap_candidates else None
        individual[channel] = {
            "channel": channel,
            "total_wh": total_delta,
            "available": bool(records),
            "records": records,
            "valid_integrated_duration_s": valid_duration,
            "available_duration_s": available_duration,
            "capture_count": capture_count,
            "gap_count": gaps,
            "max_gap_s": max_gap,
            "integrity_errors": integrity_errors,
            "overcoverage": overcoverage,
            "legacy_excluded": prep["legacy_count"],
            "boundary_excluded_count": len(prep["boundary"]),
            "missing_row_count": len(prep["missing_rows"]),
            "available_intervals": [
                {
                    "start": iso_ts(record["start"]),
                    "end": iso_ts(record["end"]),
                    "covered_seconds": record["covered_seconds"],
                    "delta_wh": record["delta_wh"],
                    "quality": record["quality"],
                }
                for record in records
            ],
        }

    # Single-channel aggregation keeps its own exact timeline.
    if len(channels) == 1:
        channel = channels[0]
        prep = prepared[channel]
        info = individual[channel]
        result = _common_result_stub(
            "no_exact_chunks", requested_duration=requested_duration,
            channels=channels)
        result.update({
            "deltas": {channel: info["total_wh"]},
            "valid_integrated_duration_s": info["valid_integrated_duration_s"],
            "available_duration_s": info["available_duration_s"],
            "coverage_fraction_raw": (
                info["valid_integrated_duration_s"] / requested_duration
                if requested_duration > 0 else 0.0),
            "coverage_fraction": (
                round(info["valid_integrated_duration_s"] / requested_duration, 4)
                if requested_duration > 0 else 0.0),
            "missing_duration_s": round(max(
                0.0, requested_duration - info["valid_integrated_duration_s"]), 6),
            "excluded_duration_s": round(max(
                0.0, requested_duration - info["valid_integrated_duration_s"]), 6),
            "boundary_excluded_duration_s": boundary_duration,
            "capture_count": info["capture_count"],
            "capture_counts_by_channel": {channel: info["capture_count"]},
            "gap_count": info["gap_count"],
            "max_gap_s": info["max_gap_s"],
            "aligned_buckets": len(prep["included"]),
            "union_buckets": len(prep["included"]),
            "aligned_bucket_ratio": 1.0 if prep["included"] else 0.0,
            "common_start": iso_ts(info["records"][0]["start"]) if info["records"] else None,
            "common_end": iso_ts(info["records"][-1]["end"]) if info["records"] else None,
            "actual_supported_interval": (
                {
                    "start": iso_ts(info["records"][0]["start"]),
                    "end": iso_ts(info["records"][-1]["end"]),
                } if info["records"] else None),
            "actual_supported_intervals": [
                {"start": iso_ts(record["start"]), "end": iso_ts(record["end"])}
                for record in info["records"]
            ],
            "available_intervals": info["available_intervals"],
            "legacy_excluded": legacy_count,
            "duplicate_identical_count": duplicates_identical,
            "duplicate_conflict_count": conflicts,
            "boundary_excluded_count": boundary_count,
            "overcoverage": info["overcoverage"],
            "integrity_errors": list(info["integrity_errors"]),
            "excluded": list(all_exclusions),
            "exclusions": list(all_exclusions),
            "individual": individual,
        })
        if info["integrity_errors"]:
            result["reason"] = "integrity_error:" + ";".join(info["integrity_errors"])
            return result
        if not info["records"]:
            if legacy_count:
                result["reason"] = "legacy_summary_missing_interval_bounds"
            elif boundary_count:
                result["reason"] = "only_boundary_partial_chunks_outside_requested_interval"
            elif prep["missing_rows"] or missing_row_count:
                result["reason"] = "missing_source_intervals"
            elif conflicts:
                result["reason"] = "conflicting_duplicate_records_only"
            else:
                result["reason"] = "no_exact_chunks"
            return result
        if prep["missing_rows"] and info["valid_integrated_duration_s"] <= 0:
            result["reason"] = "missing_source_intervals"
            return result
        if require_coverage_fraction and \
                result["coverage_fraction_raw"] + 1e-12 < require_coverage_fraction:
            result["reason"] = (
                f"insufficient_coverage_{result['coverage_fraction']:.3f}")
            return result
        result["available"] = True
        result["reason"] = None
        return result

    # Multi-channel strict common aligned timeline.
    keys_by_channel = {
        channel: {
            record["recorded_iso"]: record
            for record in prepared[channel]["included"]
        }
        for channel in channels
    }
    union_keys = sorted(set().union(*(set(keys) for keys in keys_by_channel.values())))
    common_keys = sorted(set.intersection(*(set(keys) for keys in keys_by_channel.values())))
    ratio = len(common_keys) / len(union_keys) if union_keys else 0.0
    result = _common_result_stub(
        "no_common_aligned_buckets", requested_duration=requested_duration,
        channels=channels)
    result.update({
        "aligned_buckets": len(common_keys),
        "union_buckets": len(union_keys),
        "aligned_bucket_ratio": round(ratio, 4),
        "aligned_bucket_ratio_raw": ratio,
        "legacy_excluded": legacy_count,
        "duplicate_identical_count": duplicates_identical,
        "duplicate_conflict_count": conflicts,
        "boundary_excluded_count": boundary_count,
        "boundary_excluded_duration_s": boundary_duration,
        "excluded": list(all_exclusions),
        "exclusions": list(all_exclusions),
        "individual": individual,
    })
    missing_channels = [
        channel for channel in channels if not keys_by_channel[channel]]
    if missing_channels:
        if legacy_count:
            result["reason"] = "legacy_summary_missing_interval_bounds"
        else:
            result["reason"] = "history_unavailable:" + ",".join(missing_channels)
        for channel in channels:
            result["deltas"][channel] = individual[channel]["total_wh"]
        return result
    if not common_keys:
        if legacy_count:
            result["reason"] = "legacy_summary_missing_interval_bounds"
        return result
    if min_aligned_ratio is not None and ratio < min_aligned_ratio:
        result["reason"] = f"misaligned_buckets_ratio_{ratio:.3f}"
        return result

    totals = {channel: 0.0 for channel in channels}
    valid_duration = 0.0
    available_duration = 0.0
    gap_count = 0
    max_gap_candidates: list[float] = []
    capture_count = 0
    per_channel_capture = {channel: 0 for channel in channels}
    intervals: list[dict[str, Any]] = []
    max_skew = 0.0
    skew_excluded = 0
    for key in common_keys:
        records = [keys_by_channel[channel][key] for channel in channels]
        starts = [record["start"] for record in records]
        ends = [record["end"] for record in records]
        skew = max(
            max((abs((start - starts[0]).total_seconds()) for start in starts), default=0.0),
            max((abs((end - ends[0]).total_seconds()) for end in ends), default=0.0),
        )
        if capture_alignment_window_s is not None and \
                skew > float(capture_alignment_window_s) + 1e-9:
            skew_excluded += 1
            all_exclusions.append({
                "reason": "capture_or_interval_skew_exceeded",
                "recorded_at": key,
                "max_observed_skew_s": round(skew, 6),
                "alignment_window_s": float(capture_alignment_window_s),
            })
            continue
        max_skew = max(max_skew, skew)
        covered = min(record["covered_seconds"] for record in records)
        valid_duration += covered
        overlap_start = max(starts)
        overlap_end = min(ends)
        overlap_s = max(0.0, (overlap_end - overlap_start).total_seconds())
        available_duration += overlap_s if overlap_s > 0 else 0.0
        gap_count += max(record["gap_count"] for record in records)
        key_min_count = min(record["sample_count"] for record in records)
        capture_count += key_min_count
        for channel in channels:
            record = keys_by_channel[channel][key]
            totals[channel] += record["delta_wh"]
            per_channel_capture[channel] += record["sample_count"]
            if record["max_gap_s"] is not None:
                max_gap_candidates.append(record["max_gap_s"])
        intervals.append({
            "recorded_bucket": key,
            "start": iso_ts(min(starts)),
            "end": iso_ts(max(ends)),
            "covered_seconds": covered,
            "max_observed_skew_s": round(skew, 6),
            "deltas": {
                channel: keys_by_channel[channel][key]["delta_wh"]
                for channel in channels
            },
        })
    if skew_excluded:
        ratio = len(intervals) / len(union_keys) if union_keys else 0.0
        result["aligned_bucket_ratio"] = round(ratio, 4)
        result["aligned_bucket_ratio_raw"] = ratio
    if gap_count == 0 and len(intervals) < len(common_keys):
        gap_count += len(common_keys) - len(intervals)
    common_missing_rows = 0
    for channel in channels:
        common_missing_rows = max(common_missing_rows, len(prepared[channel]["missing_rows"]))
    if common_missing_rows and len(intervals) < len(union_keys):
        gap_count += common_missing_rows
    # Missing keys between common buckets break continuity.
    if len(intervals) >= 2:
        for previous, current in zip(intervals, intervals[1:]):
            if current["start"] > previous["end"]:
                gap_count += 1
                gap = (parse_ts(current["start"]) - parse_ts(previous["end"])).total_seconds()
                if gap > 0:
                    max_gap_candidates.append(gap)
    coverage_raw = (
        valid_duration / requested_duration if requested_duration > 0 else 0.0)
    overcoverage = valid_duration > requested_duration + 1e-6
    integrity_errors = []
    for channel in channels:
        integrity_errors.extend(individual[channel]["integrity_errors"])
    if overcoverage:
        integrity_errors.append(
            f"overcoverage:{valid_duration:.6f}>{requested_duration:.6f}")
    result.update({
        "deltas": {channel: round(value, 12) for channel, value in totals.items()},
        "valid_integrated_duration_s": valid_duration,
        "available_duration_s": available_duration,
        "coverage_fraction_raw": coverage_raw,
        "coverage_fraction": round(coverage_raw, 4),
        "missing_duration_s": round(max(0.0, requested_duration - valid_duration), 6),
        "excluded_duration_s": round(max(0.0, requested_duration - valid_duration), 6),
        "capture_count": capture_count,
        "capture_counts_by_channel": per_channel_capture,
        "gap_count": gap_count,
        "max_gap_s": max(max_gap_candidates) if max_gap_candidates else None,
        "common_start": intervals[0]["start"] if intervals else None,
        "common_end": intervals[-1]["end"] if intervals else None,
        "actual_supported_interval": (
            {"start": intervals[0]["start"], "end": intervals[-1]["end"]}
            if intervals else None),
        "actual_supported_intervals": [
            {"start": item["start"], "end": item["end"]} for item in intervals
        ],
        "available_intervals": intervals,
        "max_observed_capture_skew_s": round(max_skew, 6),
        "skew_excluded_buckets": skew_excluded,
        "overcoverage": overcoverage,
        "integrity_errors": integrity_errors,
    })
    if integrity_errors:
        result["reason"] = "integrity_error:" + ";".join(integrity_errors)
        return result
    if not intervals:
        result["reason"] = (
            "capture_or_interval_skew_exceeded" if skew_excluded
            else "no_common_aligned_buckets")
        return result
    if min_aligned_ratio is not None and \
            result["aligned_bucket_ratio_raw"] < min_aligned_ratio:
        result["reason"] = (
            f"misaligned_buckets_ratio_{result['aligned_bucket_ratio_raw']:.3f}")
        return result
    if require_coverage_fraction and coverage_raw + 1e-12 < require_coverage_fraction:
        result["reason"] = f"insufficient_coverage_{result['coverage_fraction']:.3f}"
        return result
    result["available"] = True
    result["reason"] = None
    return result


def directional_kwh_from_counter_totals(
    positive_wh: float, negative_wh: float,
) -> dict[str, float]:
    """Convert non-negative directional Wh totals to signed kWh API values."""
    pos_wh = max(0.0, float(positive_wh))
    neg_wh = max(0.0, float(negative_wh))
    positive_kwh = pos_wh / 1000.0
    negative_kwh = -neg_wh / 1000.0
    return {
        "positive_kwh": positive_kwh,
        "negative_kwh": negative_kwh,
        "net_kwh": positive_kwh + negative_kwh,
    }
