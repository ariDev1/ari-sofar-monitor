#!/usr/bin/env python3
"""Independent offline energy-integrity analyzer for historical power evidence.

This module implements the corrected response to EN-07 (offline evidence
analysis only):

* power samples are integrated with piecewise-linear trapezoidal interpolation
  over an explicit ``[start, end)`` window;
* every interval longer than the configured maximum gap is excluded from both
  energy and covered time and is reported explicitly, never bridged;
* positive, negative (signed, <= 0) and net energy are integrated separately
  with exact analytic zero-crossing splitting;
* missing timestamps/values and duplicate/conflicting timestamps are handled by
  a documented deterministic policy;
* the corrected result carries explicit metadata comparing it with the legacy
  analyzer's unlabelled gap-bridging behavior.

The numeric implementation uses ``Decimal`` arithmetic with exact microsecond
integer durations and analytic zero-crossing geometry.  It is independent of
the production float energy integrator.  The only production imports are the
versioned catalogue/decoder used to decode preserved raw Modbus words; no
device, gateway, service, database or network access is performed.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

CONTRACT = "historical_energy_integrity_v1"
DEFAULT_MAX_GAP_S = 5.0
DEFAULT_DUPLICATE_POLICY = "reject"
VALID_DUPLICATE_POLICIES = ("reject", "first", "last", "mean")
DEFAULT_TRIAL_DIR = (
    Path(__file__).resolve().parents[2]
    / ".private-evidence"
    / "dual-pcu-trial-0c0ff37-20261226T125637Z"
)
DEFAULT_TRIAL_START = "2026-12-26T13:09:54.602773+00:00"
DEFAULT_TRIAL_END = "2026-12-26T13:24:28.333222+00:00"

UTC = timezone.utc
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_DECIMAL_PRECISION = 50


def parse_ts(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp (or datetime) into an aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(float(value)):
            return None
        return datetime.fromtimestamp(float(value), UTC)
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _to_epoch_us(dt: datetime) -> int:
    delta = dt.astimezone(UTC) - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _from_epoch_us(us: int) -> datetime:
    return _EPOCH + timedelta(microseconds=us)


def _iso_us(us: int) -> str:
    return _from_epoch_us(us).isoformat()


def _to_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        dec = Decimal(str(value))
    elif isinstance(value, str):
        try:
            dec = Decimal(value.strip())
        except (InvalidOperation, ValueError):
            return None
    else:
        return None
    return dec if dec.is_finite() else None


def _seconds(value: Any, name: str, *, allow_zero: bool = False) -> Decimal:
    dec = _to_decimal(value)
    if dec is None or dec < 0 or (not allow_zero and dec == 0):
        raise ValueError(f"{name} must be a positive finite number")
    return dec


def resolve_channel_max_gap(
    channel: str,
    default_max_gap_s: float = DEFAULT_MAX_GAP_S,
    channel_max_gap_s: Mapping[str, float] | None = None,
) -> float:
    """Resolve a channel-specific max-gap policy, falling back to the default."""
    default = _seconds(default_max_gap_s, "default_max_gap_s")
    overrides = channel_max_gap_s or {}
    raw = overrides.get(channel, default)
    return float(_seconds(raw, f"channel_max_gap_s[{channel!r}]"))


def _extract_sample(sample: Any) -> tuple[Any, Any, str | None]:
    if isinstance(sample, Mapping):
        timestamp = sample.get("timestamp")
        if timestamp is None:
            for key in ("ts", "captured_at", "response_received_at", "time"):
                if key in sample:
                    timestamp = sample.get(key)
                    break
        value = sample.get("value")
        if value is None:
            for key in ("power_w", "power", "w", "watts"):
                if key in sample:
                    value = sample.get(key)
                    break
        source = sample.get("source")
        return timestamp, value, None if source is None else str(source)
    if isinstance(sample, (tuple, list)) and len(sample) >= 2:
        source = str(sample[2]) if len(sample) >= 3 and sample[2] is not None else None
        return sample[0], sample[1], source
    return None, None, None


def normalize_samples(
    samples: Iterable[Any],
    *,
    start: Any = None,
    end: Any = None,
    duplicate_policy: str = DEFAULT_DUPLICATE_POLICY,
) -> tuple[list[tuple[int, Decimal, str | None]], dict[str, Any]]:
    """Validate, sort and deterministically resolve duplicate timestamps.

    Missing/unparseable timestamps and missing/non-finite values are counted
    and skipped.  Identical duplicate values collapse to one sample.  Conflicting
    duplicate timestamps follow ``duplicate_policy``:

    * ``reject`` (default): exclude that timestamp completely (fail closed);
    * ``first`` / ``last``: keep the first / last input occurrence;
    * ``mean``: use the arithmetic mean of conflicting values.

    The returned stats record the policy and exact conflicting timestamps.
    """
    if duplicate_policy not in VALID_DUPLICATE_POLICIES:
        raise ValueError(
            f"duplicate_policy must be one of {VALID_DUPLICATE_POLICIES!r}"
        )
    start_dt = parse_ts(start) if start is not None else None
    end_dt = parse_ts(end) if end is not None else None
    if (start is not None and start_dt is None) or (end is not None and end_dt is None):
        raise ValueError("start/end must be valid timestamps")
    if start_dt is not None and end_dt is not None and start_dt >= end_dt:
        raise ValueError("requested interval must have positive duration")
    if (start is not None) != (end is not None):
        raise ValueError("both start and end must be provided together")
    start_us = _to_epoch_us(start_dt) if start_dt is not None else None
    end_us = _to_epoch_us(end_dt) if end_dt is not None else None

    stats: dict[str, Any] = {
        "input_count": 0,
        "missing_timestamp_count": 0,
        "invalid_timestamp_count": 0,
        "invalid_value_count": 0,
        "valid_count": 0,
        "duplicate_identical_collapsed": 0,
        "duplicate_conflict_count": 0,
        "duplicate_conflict_policy": duplicate_policy,
        "duplicate_excluded_count": 0,
        "duplicate_conflict_timestamps": [],
    }
    groups: dict[int, list[tuple[Decimal, str | None, int]]] = defaultdict(list)
    for index, sample in enumerate(samples):
        stats["input_count"] += 1
        raw_ts, raw_value, source = _extract_sample(sample)
        if raw_ts is None or raw_ts == "":
            stats["missing_timestamp_count"] += 1
            continue
        ts = parse_ts(raw_ts)
        if ts is None:
            stats["invalid_timestamp_count"] += 1
            continue
        value = _to_decimal(raw_value)
        if value is None:
            stats["invalid_value_count"] += 1
            continue
        stats["valid_count"] += 1
        groups[_to_epoch_us(ts)].append((value, source, index))

    normalized: list[tuple[int, Decimal, str | None]] = []
    for us in sorted(groups):
        occurrences = groups[us]
        values = {item[0] for item in occurrences}
        if len(values) == 1:
            if len(occurrences) > 1:
                stats["duplicate_identical_collapsed"] += len(occurrences) - 1
            value, source, _ = occurrences[0]
            normalized.append((us, value, source))
            continue
        stats["duplicate_conflict_count"] += 1
        stats["duplicate_conflict_timestamps"].append(_iso_us(us))
        if duplicate_policy == "reject":
            stats["duplicate_excluded_count"] += 1
            continue
        if duplicate_policy == "first":
            value, source, _ = occurrences[0]
        elif duplicate_policy == "last":
            value, source, _ = occurrences[-1]
        else:
            with localcontext() as ctx:
                ctx.prec = _DECIMAL_PRECISION
                value = sum((item[0] for item in occurrences), Decimal(0)) / Decimal(
                    len(occurrences)
                )
            source = occurrences[0][1]
        normalized.append((us, value, source))

    if start_us is not None and end_us is not None:
        in_window = [item for item in normalized if start_us <= item[0] < end_us]
        stats["in_window_count"] = len(in_window)
        stats["first_in_window"] = _iso_us(in_window[0][0]) if in_window else None
        stats["last_in_window"] = _iso_us(in_window[-1][0]) if in_window else None
    else:
        stats["in_window_count"] = len(normalized)
        stats["first_in_window"] = _iso_us(normalized[0][0]) if normalized else None
        stats["last_in_window"] = _iso_us(normalized[-1][0]) if normalized else None
    return normalized, stats


def _segment_energy_ws(a: Decimal, b: Decimal, duration_s: Decimal) -> tuple[Decimal, Decimal]:
    """Return (positive_Ws, negative_Ws) analytically over a linear segment.

    ``a`` and ``b`` are endpoint powers in W and ``duration_s`` is seconds.
    The zero crossing is solved exactly on the linear segment, so no sampled
    time step can straddle a sign change unaccounted for.
    """
    if a >= 0 and b >= 0:
        positive = (a + b) * Decimal("0.5") * duration_s
        return positive, Decimal(0)
    if a <= 0 and b <= 0:
        negative = (a + b) * Decimal("0.5") * duration_s
        return Decimal(0), negative
    # Strict opposite signs: zero crossing occurs at fraction |a|/(|a|+|b|).
    fraction = abs(a) / (abs(a) + abs(b))
    first = duration_s * fraction
    second = duration_s - first
    if a > 0:
        positive = a * Decimal("0.5") * first
        negative = b * Decimal("0.5") * second
    else:
        negative = a * Decimal("0.5") * first
        positive = b * Decimal("0.5") * second
    return positive, negative


def _merge_intervals(intervals: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for lo, hi in sorted(intervals):
        if hi <= lo:
            continue
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def _complement_intervals(
    start_us: int, end_us: int, occupied: Sequence[tuple[int, int]]
) -> list[tuple[int, int]]:
    merged = _merge_intervals(occupied)
    result: list[tuple[int, int]] = []
    cursor = start_us
    for lo, hi in merged:
        lo = max(lo, start_us)
        hi = min(hi, end_us)
        if hi <= lo:
            continue
        if lo > cursor:
            result.append((cursor, lo))
        cursor = max(cursor, hi)
    if cursor < end_us:
        result.append((cursor, end_us))
    return result


def integrate_power_series(
    samples: Iterable[Any],
    *,
    start: Any = None,
    end: Any = None,
    max_gap_s: float = DEFAULT_MAX_GAP_S,
    duplicate_policy: str = DEFAULT_DUPLICATE_POLICY,
) -> dict[str, Any]:
    """Integrate power samples over ``[start, end)`` without bridging gaps.

    Samples may be ``(timestamp, value)`` tuples or mappings with timestamp
    and value keys.  Samples bracketing the window may be used for linear
    interpolation at the window boundary; values are never extrapolated beyond
    the first/last sample.  Every consecutive interval longer than
    ``max_gap_s`` is excluded from energy and covered time and listed under
    ``excluded_gaps``.
    """
    max_gap = _seconds(max_gap_s, "max_gap_s")
    normalized, sample_stats = normalize_samples(
        samples,
        start=start,
        end=end,
        duplicate_policy=duplicate_policy,
    )
    if start is None and end is None:
        if len(normalized) < 2:
            # No span can be integrated without an explicit window.
            start_us = end_us = normalized[0][0] if normalized else 0
        else:
            start_us = normalized[0][0]
            end_us = normalized[-1][0]
        explicit_window = False
    else:
        start_dt = parse_ts(start)
        end_dt = parse_ts(end)
        if start_dt is None or end_dt is None:
            raise ValueError("start/end must be valid timestamps")
        start_us = _to_epoch_us(start_dt)
        end_us = _to_epoch_us(end_dt)
        explicit_window = True

    window_us = end_us - start_us
    if explicit_window and window_us <= 0:
        raise ValueError("requested interval must have positive duration")

    positive_ws = Decimal(0)
    negative_ws = Decimal(0)
    covered_us = 0
    occupied: list[tuple[int, int]] = []
    excluded_gaps: list[dict[str, Any]] = []
    max_observed_interval = Decimal(0)

    with localcontext() as ctx:
        ctx.prec = _DECIMAL_PRECISION
        for (t0_us, v0, _), (t1_us, v1, _) in zip(normalized, normalized[1:]):
            dt_us = t1_us - t0_us
            if dt_us <= 0:
                continue
            dt_s = Decimal(dt_us) / Decimal(1_000_000)
            seg_lo = max(t0_us, start_us)
            seg_hi = min(t1_us, end_us)
            intersects = seg_hi > seg_lo
            if intersects:
                max_observed_interval = max(max_observed_interval, dt_s)
            if dt_s > max_gap:
                if intersects:
                    excluded_us = seg_hi - seg_lo
                    window_lo = max(seg_lo, start_us)
                    window_hi = min(seg_hi, end_us)
                    excluded_gaps.append(
                        {
                            "start": _iso_us(t0_us),
                            "end": _iso_us(t1_us),
                            "duration_s": float(dt_s),
                            "window_start": _iso_us(window_lo),
                            "window_end": _iso_us(window_hi),
                            "excluded_s": float(Decimal(excluded_us) / Decimal(1_000_000)),
                            "reason": "gap_exceeds_max_gap",
                        }
                    )
                    occupied.append((seg_lo, seg_hi))
                continue
            if not intersects:
                continue
            # Piecewise-linear endpoint values at the clipped window bounds.
            if seg_lo == t0_us:
                a = v0
            else:
                fraction = Decimal(seg_lo - t0_us) / Decimal(dt_us)
                a = v0 + (v1 - v0) * fraction
            if seg_hi == t1_us:
                b = v1
            else:
                fraction = Decimal(seg_hi - t0_us) / Decimal(dt_us)
                b = v0 + (v1 - v0) * fraction
            duration_s = Decimal(seg_hi - seg_lo) / Decimal(1_000_000)
            pos_ws, neg_ws = _segment_energy_ws(a, b, duration_s)
            positive_ws += pos_ws
            negative_ws += neg_ws
            covered_us += seg_hi - seg_lo
            occupied.append((seg_lo, seg_hi))

        positive_wh = positive_ws / Decimal(3600)
        negative_wh = negative_ws / Decimal(3600)
        net_wh = positive_wh + negative_wh
        covered_s = Decimal(covered_us) / Decimal(1_000_000)
        window_s = Decimal(window_us) / Decimal(1_000_000)
        excluded_gap_s = sum(
            (Decimal(str(gap["excluded_s"])) for gap in excluded_gaps),
            Decimal(0),
        )
        uncovered = _complement_intervals(start_us, end_us, occupied)
        uncovered_s = sum(
            (Decimal(hi - lo) / Decimal(1_000_000) for lo, hi in uncovered),
            Decimal(0),
        )
        coverage = (covered_s / window_s) if window_s > 0 else None

    uncovered_intervals = [
        {
            "start": _iso_us(lo),
            "end": _iso_us(hi),
            "duration_s": float(Decimal(hi - lo) / Decimal(1_000_000)),
            "reason": "unobserved_boundary_or_gap",
        }
        for lo, hi in uncovered
    ]

    return {
        "contract": CONTRACT,
        "result_kind": "corrected_unbridged",
        "window": {
            "start": _iso_us(start_us),
            "end": _iso_us(end_us),
            "duration_s": float(window_s),
            "explicit": explicit_window,
        },
        "policy": {
            "max_gap_s": float(max_gap),
            "gap_behavior": "exclude_intervals_longer_than_max_gap_never_bridge",
            "interpolation": "piecewise_linear_trapezoid",
            "zero_crossing": "analytic_split",
            "duplicate_policy": duplicate_policy,
            "numeric_implementation": (
                "decimal_analytic_independent_of_production_float_integrator"
            ),
            "window_boundary": "clip_to_start_end_using_bracketing_linear_interpolation",
        },
        "energy_wh": {
            "positive": float(positive_wh),
            "negative": float(negative_wh),
            "net": float(net_wh),
        },
        "positive_wh": float(positive_wh),
        "negative_wh": float(negative_wh),
        "net_wh": float(net_wh),
        "covered_s": float(covered_s),
        "window_duration_s": float(window_s),
        "coverage": None if coverage is None else float(coverage),
        "uncovered_s": float(uncovered_s),
        "gap_count": len(excluded_gaps),
        "excluded_gap_count": len(excluded_gaps),
        "excluded_gap_s": float(excluded_gap_s),
        "max_gap_s": float(max((Decimal(str(g["duration_s"])) for g in excluded_gaps), default=Decimal(0))),
        "max_observed_interval_s": float(max_observed_interval),
        "excluded_gaps": excluded_gaps,
        "uncovered_intervals": uncovered_intervals,
        "samples": sample_stats,
        "methodology_comparison": {
            "original_analyzer": {
                "source": "legacy offline trial analyzer integrate() (EN-07)",
                "gap_behavior": "bridged_all_intervals_and_counted_only_dt_gt_threshold",
                "window_behavior": "first_to_last_selected_sample",
                "coverage_behavior": "included_gap_time_in_covered_s",
            },
            "corrected_analyzer": {
                "gap_behavior": "excludes_intervals_longer_than_max_gap",
                "window_behavior": "explicit_start_end_clipped",
                "coverage_behavior": "covered_time_excludes_gaps_and_unobserved_edges",
            },
        },
    }


def _load_jsonl(path: Path) -> tuple[list[dict[str, Any]], int]:
    rows: list[dict[str, Any]] = []
    invalid = 0
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                invalid += 1
                continue
            if isinstance(row, dict):
                rows.append(row)
            else:
                invalid += 1
    return rows, invalid


def _row_generated_at(row: Mapping[str, Any]) -> datetime:
    parsed = parse_ts(row.get("generated_at"))
    if parsed is not None:
        return parsed
    return datetime.fromtimestamp(float(row.get("t", 0) or 0), UTC)


def _block_decoded(
    row: Mapping[str, Any],
    name: str,
    address: int,
    catalogue: Any,
) -> tuple[dict[str, Any] | None, datetime | None, dict[str, Any]]:
    from ari_sofar.decoder import decode_block

    block = (row.get("blocks") or {}).get(name) or {}
    raw = block.get("raw_words")
    if block.get("outcome") != "success" or not isinstance(raw, list):
        return None, None, block
    try:
        decoded = {m.measurement_id: m.value for m in decode_block(catalogue, address, raw)}
    except Exception:
        return None, None, block
    timestamp = parse_ts(block.get("response_received_at") or row.get("generated_at"))
    return decoded, timestamp, block


def _decode_trial_series(
    trial_rows: Sequence[Mapping[str, Any]], catalogue: Any
) -> tuple[dict[str, list[tuple[datetime, Decimal]]], dict[str, int]]:
    battery: list[tuple[datetime, Decimal]] = []
    battery_vi: list[tuple[datetime, Decimal]] = []
    inverter_ac: list[tuple[datetime, Decimal]] = []
    pcc: list[tuple[datetime, Decimal]] = []
    load: list[tuple[datetime, Decimal]] = []
    pv: list[tuple[datetime, Decimal]] = []
    skipped: dict[str, int] = defaultdict(int)

    for row in trial_rows:
        decoded, ts, _block = _block_decoded(row, "battery", 0x0604, catalogue)
        if decoded and ts:
            power = _to_decimal(decoded.get("battery1_power"))
            if power is not None:
                battery.append((ts, power))
            else:
                skipped["battery_reported_power"] += 1
            voltage = _to_decimal(decoded.get("battery1_voltage"))
            current = _to_decimal(decoded.get("battery1_current"))
            if voltage is not None and current is not None:
                battery_vi.append((ts, voltage * current))
            else:
                skipped["battery_vi"] += 1
        else:
            skipped["battery_reported_power"] += 1
            skipped["battery_vi"] += 1

        decoded, ts, _block = _block_decoded(row, "ac", 0x0480, catalogue)
        if decoded and ts:
            inv = _to_decimal(decoded.get("inverter_active_power_total"))
            pcc_value = _to_decimal(decoded.get("pcc_active_power_total"))
            if inv is not None:
                inverter_ac.append((ts, inv))
            else:
                skipped["inverter_active_power_total"] += 1
            if pcc_value is not None:
                pcc.append((ts, pcc_value))
            else:
                skipped["pcc_active_power_total"] += 1
        else:
            skipped["inverter_active_power_total"] += 1
            skipped["pcc_active_power_total"] += 1

        # Match the legacy trial loader: successive load blocks update the
        # row's timestamp, so the load_total value is paired with the last
        # successful load-block response time (normally load_l3).
        loads: dict[str, Any] = {}
        load_ts: datetime | None = None
        for name, address, key in (
            ("load_total", 0x0504, "load_active_power_total"),
            ("load_l1", 0x050C, "load_active_power_l1"),
            ("load_l2", 0x0514, "load_active_power_l2"),
            ("load_l3", 0x051C, "load_active_power_l3"),
        ):
            decoded, ts, _block = _block_decoded(row, name, address, catalogue)
            if decoded and ts:
                loads[key] = decoded.get(key)
                load_ts = ts
        load_value = _to_decimal(loads.get("load_active_power_total"))
        if load_ts is not None and load_value is not None:
            load.append((load_ts, load_value))
        else:
            skipped["load_active_power_total"] += 1

        decoded, ts, _block = _block_decoded(row, "pv", 0x0584, catalogue)
        if decoded and ts:
            pv1 = _to_decimal(decoded.get("pv1_power"))
            pv2 = _to_decimal(decoded.get("pv2_power"))
            if pv1 is not None or pv2 is not None:
                pv.append((ts, (pv1 or Decimal(0)) + (pv2 or Decimal(0))))
            else:
                skipped["pv_total_w"] += 1
        else:
            skipped["pv_total_w"] += 1

    return {
        "battery_reported_power": battery,
        "battery_vi": battery_vi,
        "inverter_active_power_total": inverter_ac,
        "pcc_active_power_total": pcc,
        "load_active_power_total": load,
        "pv_total_w": pv,
    }, dict(skipped)


def _original_channel_blocks(summary: Mapping[str, Any]) -> dict[str, dict[str, Any] | None]:
    electrical = summary.get("electrical") or {}
    battery = (electrical.get("inverter_battery") or {}).get(
        "sample_boundary_integral_trapezoid"
    ) or {}
    ac = ((electrical.get("inverter_ac_pcc") or {}).get(
        "sample_boundary_integral_trapezoid_wh"
    ) or {})
    load = ((electrical.get("load") or {}).get(
        "sample_boundary_integral_trapezoid_wh"
    ) or {})
    pv = (electrical.get("pv") or {}).get("sample_boundary_integral_trapezoid_wh")
    return {
        "battery_reported_power": battery.get("reported_battery_power"),
        "battery_vi": battery.get("calculated_battery_vi"),
        "inverter_active_power_total": ac.get("inverter_active_power_total"),
        "pcc_active_power_total": ac.get("pcc_active_power_total"),
        "load_active_power_total": load.get("load_active_power_total"),
        "pv_total_w": pv if isinstance(pv, dict) else None,
    }


def analyze_trial_directory(
    trial_dir: Path | str = DEFAULT_TRIAL_DIR,
    *,
    start: Any = DEFAULT_TRIAL_START,
    end: Any = DEFAULT_TRIAL_END,
    max_gap_s: float = DEFAULT_MAX_GAP_S,
    channel_max_gap_s: Mapping[str, float] | None = None,
    duplicate_policy: str = DEFAULT_DUPLICATE_POLICY,
) -> dict[str, Any]:
    """Reproduce the retained dual-PCU trial integrals read-only with EN-07 fix."""
    trial_dir = Path(trial_dir)
    local_path = trial_dir / "trial-monitor.jsonl"
    remote_path = trial_dir / "trial-monitor-remote.jsonl"
    if not local_path.is_file() or not remote_path.is_file():
        raise FileNotFoundError(
            "trial-monitor.jsonl and trial-monitor-remote.jsonl are required"
        )
    start_dt = parse_ts(start)
    end_dt = parse_ts(end)
    if start_dt is None or end_dt is None or start_dt >= end_dt:
        raise ValueError("start/end must be valid and form a positive interval")

    repo_root = Path(__file__).resolve().parents[2]
    try:
        from ari_sofar.catalogue import load_catalogue
    except ImportError:
        sys.path.insert(0, str(repo_root / "src"))
        from ari_sofar.catalogue import load_catalogue

    catalogue = load_catalogue(repo_root / "registers" / "sofar_hyd_g3_v06.toml")
    local_rows, local_invalid = _load_jsonl(local_path)
    remote_rows, remote_invalid = _load_jsonl(remote_path)

    by_sequence: dict[int, dict[str, Any]] = {}
    for row in local_rows:
        if row.get("snapshot_ok") and isinstance(row.get("sequence"), int):
            by_sequence.setdefault(row["sequence"], row)
    for row in remote_rows:
        if row.get("snapshot_ok") and isinstance(row.get("sequence"), int):
            by_sequence[row["sequence"]] = row
    rows = [by_sequence[key] for key in sorted(by_sequence)]

    margin_seconds = max(
        [float(max_gap_s), 1.0] +
        [float(value) for value in (channel_max_gap_s or {}).values()])
    selection_start = start_dt - timedelta(seconds=margin_seconds)
    selection_end = end_dt + timedelta(seconds=margin_seconds)
    trial_rows = [
        row
        for row in rows
        if selection_start <= _row_generated_at(row) <= selection_end
    ]
    series, skipped = _decode_trial_series(trial_rows, catalogue)

    summary_path = trial_dir / "trial-electrical-summary.json"
    original_blocks: dict[str, dict[str, Any] | None] = {}
    original_source: str | None = None
    if summary_path.is_file():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            original_blocks = _original_channel_blocks(summary)
            original_source = "trial-electrical-summary.json"
        except (OSError, json.JSONDecodeError):
            original_blocks = {}

    window_s = (end_dt - start_dt).total_seconds()
    channels: dict[str, Any] = {}
    for channel, points in series.items():
        resolved_max_gap = resolve_channel_max_gap(
            channel, max_gap_s, channel_max_gap_s
        )
        corrected = integrate_power_series(
            points,
            start=start_dt,
            end=end_dt,
            max_gap_s=resolved_max_gap,
            duplicate_policy=duplicate_policy,
        )
        original = original_blocks.get(channel)
        difference: dict[str, Any] | None = None
        if isinstance(original, dict) and isinstance(original.get("wh"), (int, float)):
            original_wh = float(original["wh"])
            difference = {
                "corrected_minus_original_net_wh": corrected["net_wh"] - original_wh,
                "original_wh": original_wh,
                "corrected_wh": corrected["net_wh"],
                "magnitude_change_wh": abs(corrected["net_wh"]) - abs(original_wh),
            }
        channels[channel] = {
            "original": (
                dict(original)
                if isinstance(original, dict)
                else {"available": False, "reason": "original summary channel missing"}
            ),
            "corrected": corrected,
            "difference": difference,
            "source_samples": len(points),
            "skipped_blocks": skipped.get(channel, 0),
            "resolved_max_gap_s": resolved_max_gap,
        }

    return {
        "contract": CONTRACT,
        "analysis_type": "dual_pcu_trial_historical_energy_recalculation",
        "read_only_evidence": True,
        "physical_control": False,
        "trial_window": {
            "start": start_dt.isoformat(),
            "end": end_dt.isoformat(),
            "duration_s": window_s,
            "semantics": "[start,end) clipped with piecewise-linear interpolation",
        },
        "policy": {
            "default_max_gap_s": float(max_gap_s),
            "channel_max_gap_s": dict(channel_max_gap_s or {}),
            "duplicate_policy": duplicate_policy,
            "gap_behavior": "exclude_intervals_longer_than_max_gap_never_bridge",
            "original_vs_corrected": {
                "original_source": original_source,
                "original_method": (
                    "private analyze_trial.py integrate(): sums every consecutive "
                    "sample interval and only counts dt>5 s as a gap"
                ),
                "corrected_method": (
                    "this analyzer: excludes dt>max_gap from energy and covered "
                    "time, clips to [start,end), reports excluded gaps explicitly"
                ),
            },
        },
        "source_evidence": {
            "trial_directory_name": trial_dir.name,
            "files_read": [
                name
                for name in (
                    "trial-monitor.jsonl",
                    "trial-monitor-remote.jsonl",
                    "trial-electrical-summary.json",
                )
                if (trial_dir / name).is_file()
            ],
            "local_rows": len(local_rows),
            "local_invalid_json_lines": local_invalid,
            "remote_rows": len(remote_rows),
            "remote_invalid_json_lines": remote_invalid,
            "unique_snapshot_sequences": len(rows),
            "trial_rows_selected": len(trial_rows),
        },
        "channels": channels,
        "consequences_metadata": {
            "original_reported_claim": (
                "trial report described integrals as without bridging unobserved "
                "gaps while integrate() actually bridged dt>5 s intervals"
            ),
            "corrected_claim": (
                "reported energies cover only observed intervals <= max_gap; "
                "gap intervals and unobserved window edges are excluded and listed"
            ),
            "requested_window_constant_expectation_wh": 24.27029025,
            "constant_expectation_note": (
                "100 W constant over 873.730449 s equals 24.27029025 Wh only if "
                "the full window is observed or missing intervals are assumed; "
                "corrected unbridged integration excludes gaps."
            ),
        },
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Offline EN-07 historical energy integrity analyzer (read-only over "
            "preserved evidence; never bypasses gaps)"
        )
    )
    parser.add_argument(
        "--trial-dir",
        type=Path,
        default=DEFAULT_TRIAL_DIR,
        help="retained dual-PCU trial evidence directory (default: private bundle)",
    )
    parser.add_argument("--start", default=DEFAULT_TRIAL_START)
    parser.add_argument("--end", default=DEFAULT_TRIAL_END)
    parser.add_argument("--max-gap-s", type=float, default=DEFAULT_MAX_GAP_S)
    parser.add_argument(
        "--channel-max-gap-s",
        action="append",
        default=[],
        metavar="CHANNEL=SECONDS",
        help="per-channel max-gap override; may be repeated",
    )
    parser.add_argument(
        "--duplicate-policy",
        choices=VALID_DUPLICATE_POLICIES,
        default=DEFAULT_DUPLICATE_POLICY,
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="optional path for full sanitized JSON result (default: stdout)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    channel_overrides: dict[str, float] = {}
    for item in args.channel_max_gap_s:
        if "=" not in item:
            raise SystemExit(f"invalid --channel-max-gap-s value: {item!r}")
        channel, raw = item.split("=", 1)
        try:
            channel_overrides[channel.strip()] = float(raw)
        except ValueError as exc:
            raise SystemExit(f"invalid --channel-max-gap-s value: {item!r}") from exc
    output_resolved = None
    if args.output is not None:
        output_resolved = args.output.expanduser().resolve()
        trial_resolved = Path(args.trial_dir).expanduser().resolve()
        protected_private = any(
            part == ".private-evidence" for part in output_resolved.parts)
        try:
            within_trial = output_resolved.is_relative_to(trial_resolved)
        except ValueError:
            within_trial = False
        if within_trial or protected_private:
            raise SystemExit(
                "refusing to write output inside preserved private evidence: "
                f"{args.output}")
    result = analyze_trial_directory(
        args.trial_dir,
        start=args.start,
        end=args.end,
        max_gap_s=args.max_gap_s,
        channel_max_gap_s=channel_overrides,
        duplicate_policy=args.duplicate_policy,
    )
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if output_resolved is not None:
        output_resolved.parent.mkdir(parents=True, exist_ok=True)
        output_resolved.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
