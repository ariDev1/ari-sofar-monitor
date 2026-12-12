"""Offline electrical consistency report from persisted SQLite evidence.

Read-only. Never contacts a device. Devices are labelled positionally. Every
aggregate is diagnostic: contradictions (for example Labor mask-unsupported
phase active power) are preserved as observations and never promoted to
production calculations or energy integration.

Usage:
  .venv/bin/python scripts/analyze_electrical_consistency.py \
      --database ari-sofar.sqlite --config config.toml \
      --start 2026-12-12T12:00:00Z --end 2026-12-12T17:00:00Z \
      --output /tmp/opencode/consistency.json \
      --anomalies /tmp/opencode/consistency-anomalies.json
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import math
import sqlite3
import statistics

from ari_sofar.auxiliary import mask_self_bits_set, mask_supports
from ari_sofar.calculations import integrate_signed_energy
from ari_sofar.counters import (CONTINUITY_NOTE, DAILY_STATE, RESET_STATE,
                                RESET_TIMEZONE_NOTE, RESET_TIMEZONE_STATUS,
                                compare_counter_endpoints, counter_identity)
from ari_sofar.devices import load_settings

ANALYSIS_VERSION = "0.4.3b0"
MASK_ADDRESS = 0x0480
AC_LAYOUT = (0x0480, 62)
CURRENT_LAYOUT_LABEL = f"0x{AC_LAYOUT[0]:04X}/{AC_LAYOUT[1]}"
STATE_ADDRESS = 0x0404
STATE_LABELS = {
    2: {"category": "grid_connected",
        "source": ("SOFAR 2021 protocol: SysState 0x0404, 2 = grid-connected; "
                   "semantic status provisional"),
        "semantic_status": "provisional"},
}
POWER_BINS = (
    ("zero", 0.0, 0.0),
    ("0-10", 0.0, 10.0),
    ("10-50", 10.0, 50.0),
    ("50-100", 50.0, 100.0),
    ("100-250", 100.0, 250.0),
    ("250-500", 250.0, 500.0),
    (">500", 500.0, math.inf),
)
PHASE_POWER_NAMES = ("inverter_active_power_l1", "inverter_active_power_l2",
                     "inverter_active_power_l3")
PHASE_ADDRESSES = dict(zip(PHASE_POWER_NAMES, (0x048F, 0x049A, 0x04A5)))
MEASUREMENT_NAMES = (
    "inverter_active_power_total", *PHASE_POWER_NAMES,
    "pcc_active_power_total", "pcc_active_power_l1",
    "pcc_active_power_l2", "pcc_active_power_l3",
    "pcc_current_l1", "pcc_current_l2", "pcc_current_l3",
    "ac_voltage_l1", "ac_voltage_l2", "ac_voltage_l3",
    "inverter_current_l1", "inverter_current_l2", "inverter_current_l3",
    "inverter_reactive_power_total",
    "inverter_apparent_power_total_reported",
    "pcc_apparent_power_total_reported",
    "pv1_power", "pv2_power", "pv1_voltage", "pv1_current",
    "pv2_voltage", "pv2_current",
    "battery1_voltage", "battery1_current", "battery1_soc",
    "battery1_power", "inverter_operating_state", "dc_bus_voltage",
)
EXPECTED_BLOCKS = {"pv1_power": "pv", "pv2_power": "pv",
                   "pv1_voltage": "pv", "pv1_current": "pv",
                   "pv2_voltage": "pv", "pv2_current": "pv",
                   "battery1_voltage": "battery", "battery1_current": "battery",
                   "battery1_power": "battery", "battery1_soc": "battery",
                   "inverter_operating_state": "state",
                   "dc_bus_voltage": "dc_bus_voltage"}
AC_ONLY_NAMES = set(MEASUREMENT_NAMES) - set(EXPECTED_BLOCKS)
COUNTER_NAMES = (
    "battery_charge_daily", "battery_discharge_daily",
    "battery_charge_total_lifetime", "battery_discharge_total_lifetime",
    "grid_purchase_daily", "grid_feed_in_daily",
)
ANOMALY_EXAMPLE_LIMIT = 25


def parse_time(value):
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def summary(values):
    values = [v for v in values if v is not None and math.isfinite(v)]
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": min(values),
        "max": max(values),
        "median": statistics.median(values),
        "mean": statistics.fmean(values),
        "rms": math.sqrt(sum(v * v for v in values) / len(values)),
        "p05": percentile(values, 0.05),
        "p95": percentile(values, 0.95),
        "distinct": len(set(values)),
    }


def quantization_report(counts):
    """Describe the observed value grid without changing any value."""
    values = sorted(counts)
    steps = sorted({round(b - a, 9) for a, b in zip(values, values[1:])})
    return {
        "distinct_values": len(values),
        "sample_count": sum(counts.values()),
        "min": values[0] if values else None,
        "max": values[-1] if values else None,
        "observed_steps": steps[:10],
        "smallest_nonzero_step": next((s for s in steps if s), None),
        "note": "observed value grid in raw units; no smoothing applied",
    }


class Anomalies:
    """Machine-readable anomaly records with provenance and a bounded inline copy."""

    def __init__(self, limit=ANOMALY_EXAMPLE_LIMIT):
        self.limit = limit
        self.entries = {}
        self.all_records = {}

    def add(self, kind, record):
        entry = self.entries.setdefault(
            kind, {"count": 0, "records": [], "truncated": False})
        entry["count"] += 1
        if len(entry["records"]) < self.limit:
            entry["records"].append(record)
        else:
            entry["truncated"] = True
        self.all_records.setdefault(kind, []).append(record)

    def export(self):
        """Bounded inline examples for the main report."""
        return json.loads(json.dumps(self.entries))

    def full_export(self):
        """Complete records for reproducible anomaly analysis."""
        return json.loads(json.dumps(self.all_records))


def open_read_only(database):
    db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def load_evidence(database, device, start, end):
    """Load every input from one consistent read-only snapshot."""
    db = open_read_only(database)
    try:
        # A deferred read transaction gives all queries below one snapshot.
        db.execute("BEGIN")
        cycles = db.execute("""
            SELECT cycle_id, started_at, completed_at, overrun,
                   communication_outcome, catalogue_id, catalogue_version,
                   decoder_version
            FROM cycles
            WHERE device_id=? AND started_at>=? AND started_at<=?
            ORDER BY started_at, cycle_id
        """, (device, start, end)).fetchall()
        blocks = db.execute("""
            SELECT b.block_id, b.cycle_id, b.device_id, b.name, b.start_address,
                   b.register_count, b.request_started_at, b.response_received_at,
                   b.outcome, b.error, b.raw_words_json, b.decode_outcome,
                   b.storage_outcome, b.catalogue_id, b.catalogue_version,
                   b.decoder_version
            FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
            WHERE b.device_id=? AND c.started_at>=? AND c.started_at<=?
            ORDER BY c.started_at, b.block_id
        """, (device, start, end)).fetchall()
        placeholders = ",".join("?" for _ in MEASUREMENT_NAMES)
        measurements = db.execute(f"""
            SELECT m.measurement_id, m.cycle_id, m.device_id, m.block_id,
                   m.name, m.value, m.unit, m.raw_address, m.raw_words_json,
                   m.request_started_at, m.response_received_at,
                   m.catalogue_id, m.catalogue_version, m.decoder_version,
                   m.semantic_status, m.sign_status, m.validation_status,
                   b.name AS block_name, b.cycle_id AS block_cycle_id,
                   b.device_id AS block_device_id, b.start_address,
                   b.register_count, b.outcome AS block_outcome,
                   b.raw_words_json AS block_raw_words_json
            FROM measurements m
            LEFT JOIN blocks b ON b.block_id=m.block_id
            WHERE m.device_id=? AND m.response_received_at>=?
              AND m.response_received_at<=?
              AND m.name IN ({placeholders})
        """, (device, start, end, *MEASUREMENT_NAMES)).fetchall()
        null_timestamps = db.execute(f"""
            SELECT COUNT(*) FROM measurements m
            JOIN cycles c ON c.cycle_id=m.cycle_id
            WHERE m.device_id=? AND c.started_at>=? AND c.started_at<=?
              AND m.name IN ({placeholders})
              AND m.response_received_at IS NULL
        """, (device, start, end, *MEASUREMENT_NAMES)).fetchone()[0]
        placeholders = ",".join("?" for _ in COUNTER_NAMES)
        counters = db.execute(f"""
            SELECT s.snapshot_id, s.catalogue_id, s.catalogue_version,
                   s.decoder_version AS snapshot_decoder, s.completed_at,
                   s.compatibility_status,
                   b.block_id, b.parameter_id, b.start_address,
                   b.register_count, b.request_started_at,
                   b.response_received_at, b.outcome, b.error,
                   b.raw_words_json, b.decode_outcome,
                   v.value_json, v.unit, v.interpretation,
                   v.semantic_status, v.definition_source, v.decoder_version
            FROM auxiliary_snapshots s
            JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
            LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
            WHERE s.device_id=? AND s.completed_at>=? AND s.completed_at<=?
              AND b.parameter_id IN ({placeholders})
            ORDER BY COALESCE(b.response_received_at, s.completed_at), b.block_id
        """, (device, start, end, *COUNTER_NAMES)).fetchall()
        return cycles, blocks, measurements, counters, null_timestamps
    finally:
        db.close()


def measurement_provenance(row):
    return {
        "measurement_id": row["measurement_id"],
        "cycle_id": row["cycle_id"],
        "block_id": row["block_id"],
        "name": row["name"],
        "raw_address": f"0x{row['raw_address']:04X}",
        "raw_words": json.loads(row["raw_words_json"]),
        "value": row["value"],
        "unit": row["unit"],
        "request_started_at": row["request_started_at"],
        "response_received_at": row["response_received_at"],
        "catalogue_id": row["catalogue_id"],
        "catalogue_version": row["catalogue_version"],
        "decoder_version": row["decoder_version"],
        "semantic_status": row["semantic_status"],
        "sign_status": row["sign_status"],
        "validation_status": row["validation_status"],
    }


def index_measurements(measurements, blocks_by_id, device, anomalies):
    """Index decoded rows, validating context and refusing silent overwrites."""
    by_cycle = defaultdict(dict)
    ambiguous = set()
    used = 0
    for row in measurements:
        block = blocks_by_id.get(row["block_id"])
        problems = []
        if block is None:
            problems.append("block_not_in_interval")
        else:
            if block["cycle_id"] != row["cycle_id"]:
                problems.append("block_cycle_mismatch")
            if block["device_id"] != device or row["device_id"] != device:
                problems.append("device_mismatch")
            expected = EXPECTED_BLOCKS.get(row["name"], "ac")
            if block["name"] != expected:
                problems.append("block_name_mismatch")
            if not (block["start_address"] <= row["raw_address"] <
                    block["start_address"] + block["register_count"]):
                problems.append("address_outside_block")
        if problems:
            anomalies.add("measurement_context_mismatch", {
                **measurement_provenance(row), "problems": problems,
                "block_name": block["name"] if block else None})
            continue
        key = (row["cycle_id"], row["name"])
        if key in ambiguous:
            anomalies.add("duplicate_measurement_identity", {
                **measurement_provenance(row),
                "resolution": "already ambiguous; this row is excluded too"})
            continue
        if row["name"] in by_cycle[row["cycle_id"]]:
            existing = by_cycle[row["cycle_id"]][row["name"]]
            ambiguous.add(key)
            by_cycle[row["cycle_id"]][row["name"]] = None
            anomalies.add("duplicate_measurement_identity", {
                "cycle_id": row["cycle_id"], "name": row["name"],
                "measurement_ids": [existing["measurement_id"],
                                    row["measurement_id"]],
                "block_ids": [existing["block_id"], row["block_id"]],
                "resolution": "both excluded; neither is silently chosen"})
            continue
        by_cycle[row["cycle_id"]][row["name"]] = row
        used += 1
    return by_cycle, used, len(ambiguous)


def mask_interpretation(block, anomalies):
    """Validate the mask's own self-bits before reading individual bits."""
    raw = json.loads(block["raw_words_json"]) if block["raw_words_json"] else None
    if raw is None or len(raw) < 4:
        return {"state": "unavailable", "words": None, "value": None}
    words = tuple(raw[:4])
    try:
        usable = mask_self_bits_set(words, MASK_ADDRESS)
    except ValueError:
        usable = False
    value = sum(word << (16 * (3 - index)) for index, word in enumerate(words))
    if not usable:
        anomalies.add("invalid_capability_mask", {
            "block_id": block["block_id"], "cycle_id": block["cycle_id"],
            "mask_address": f"0x{MASK_ADDRESS:04X}",
            "raw_words": list(words), "mask_value": f"0x{value:016X}",
            "self_bits": f"0x{value & 0xF:X}",
            "reason": "self-bits base+0..base+3 are not all set",
            "resolution": "capability unknown; individual bits not interpreted"})
        return {"state": "self_bits_clear", "words": words,
                "value": f"0x{value:016X}"}
    return {"state": "available", "words": words, "value": f"0x{value:016X}"}


def capability_of(row, mask):
    if row is None or mask["state"] != "available":
        return None
    try:
        return mask_supports(mask["words"], MASK_ADDRESS, row["raw_address"])
    except ValueError:
        return None


def record_inconsistency(anomalies, kind, *, phase, power, apparent,
                         power_row, voltage_row, current_row, block,
                         capability, qualified):
    anomalies.add(kind, {
        "phase": phase,
        "sign": "positive" if power > 0 else "negative",
        "power_value": power, "apparent_value": apparent,
        "power": measurement_provenance(power_row),
        "voltage": measurement_provenance(voltage_row),
        "current": measurement_provenance(current_row),
        "block_id": block["block_id"], "cycle_id": block["cycle_id"],
        "capability": capability,
        "calculation_eligibility": ("mask_supported_diagnostic"
                                    if qualified else "diagnostic_only"),
    })


def state_classification(values, state_block=None):
    """Map only documented codes; missing/failed/deferred stay explicit."""
    row = values.get("inverter_operating_state")
    if row is None:
        status = "not_requested"
        if state_block is not None:
            status = ("failed" if state_block["outcome"] != "success"
                      else "measurement_unavailable")
        return {"category": "state_not_observed", "code": None,
                "measurement_id": None, "response_received_at": None,
                "semantic_status": None, "status": status,
                "state_block_id": state_block["block_id"]
                if state_block is not None else None,
                "state_block_outcome": state_block["outcome"]
                if state_block is not None else None}
    try:
        code = int(row["value"])
    except (TypeError, ValueError):
        code = None
    if code in STATE_LABELS:
        definition = STATE_LABELS[code]
        return {"category": definition["category"], "code": code,
                "measurement_id": row["measurement_id"],
                "response_received_at": row["response_received_at"],
                "semantic_status": row["semantic_status"],
                "source": definition["source"], "status": "acquired",
                "state_block_id": state_block["block_id"]
                if state_block is not None else None,
                "state_block_outcome": state_block["outcome"]
                if state_block is not None else None}
    return {"category": (f"unknown_code_{code}" if code is not None
                         else "unknown_code_unreadable"),
            "code": code, "measurement_id": row["measurement_id"],
            "response_received_at": row["response_received_at"],
            "semantic_status": row["semantic_status"],
            "source": "no documented interpretation for this code",
            "status": "acquired",
            "state_block_id": state_block["block_id"]
            if state_block is not None else None,
            "state_block_outcome": state_block["outcome"]
            if state_block is not None else None}


def power_bin(power):
    """Return (absolute-power bin label, direction) without smoothing."""
    magnitude = abs(power)
    if magnitude == 0:
        return "zero", "zero"
    direction = "positive" if power > 0 else "negative"
    for label, low, high in POWER_BINS[1:]:
        if low < magnitude <= high:
            return label, direction
    return ">500", direction


def bin_distribution(values, unit):
    return {"unit": unit, **summary(values)}


def accumulate_bin(bin_data, state_phase_totals, layout, state_category,
                   phase, voltage, current, power):
    """Record one phase observation in its absolute-power/direction bin."""
    apparent = voltage * current
    label, direction = power_bin(power)
    entry = bin_data[(layout, state_category, phase, direction, label)]
    state_phase_totals[(layout, state_category, phase)] += 1
    entry["count"] += 1
    entry["voltage"].append(voltage)
    entry["current"].append(current)
    entry["apparent"].append(apparent)
    if apparent > 0:
        entry["pf_signed"].append(power / apparent)
        entry["pf_absolute"].append(abs(power) / apparent)
        radicand = apparent ** 2 - power ** 2
        if radicand >= 0:
            entry["nonactive"].append(math.sqrt(radicand))
        else:
            entry["nonactive_unavailable"] += 1
    elif power == 0:
        entry["nonactive"].append(0.0)
    else:
        entry["nonactive_unavailable"] += 1
    return apparent


def current_floor_report(bin_data, state_phase_totals):
    """Per-phase power bins; no clamping and no physical-cause inference."""
    bins, assessment = [], []
    for key in sorted(bin_data):
        layout, state_category, phase, direction, label = key
        entry = bin_data[key]
        denominator = state_phase_totals[(layout, state_category, phase)]
        bins.append({
            "block_layout": layout,
            "capability_status": ("mask_words_in_block"
                                  if layout == CURRENT_LAYOUT_LABEL
                                  else "unavailable_mask_not_in_block"),
            "eligibility": ("mask_and_measurement_qualified"
                            if layout == CURRENT_LAYOUT_LABEL
                            else "diagnostic_only"),
            "state_category": state_category,
            "phase": phase,
            "direction": direction,
            "absolute_power_bin_w": label,
            "observations": entry["count"],
            "coverage_fraction": (entry["count"] / denominator
                                  if denominator else None),
            "voltage_v": bin_distribution(entry["voltage"], "V"),
            "current_a": bin_distribution(entry["current"], "A"),
            "apparent_power_va": bin_distribution(entry["apparent"], "VA"),
            "nonactive_power_va": {
                **bin_distribution(entry["nonactive"], "VA"),
                "unavailable_count": entry["nonactive_unavailable"]},
            "pf_signed": bin_distribution(entry["pf_signed"], "1"),
            "pf_absolute": bin_distribution(entry["pf_absolute"], "1"),
        })
    for layout, state_category, phase in sorted(state_phase_totals):
        def entry(direction, label):
            return bin_data.get((layout, state_category, phase, direction, label))
        zero = entry("zero", "zero")
        low = entry("positive", "0-10")
        high = entry("positive", ">500")
        row = {
            "block_layout": layout,
            "state_category": state_category, "phase": phase,
            "zero_observations": zero["count"] if zero else 0,
            "low_observations": low["count"] if low else 0,
            "high_observations": high["count"] if high else 0,
            "zero_current_median": (statistics.median(zero["current"])
                                    if zero and zero["current"] else None),
            "low_current_median": (statistics.median(low["current"])
                                   if low and low["current"] else None),
            "high_current_median": (statistics.median(high["current"])
                                    if high and high["current"] else None),
        }
        zero_median = row["zero_current_median"]
        low_median = row["low_current_median"]
        high_median = row["high_current_median"]
        relative = (abs(zero_median - low_median) / low_median
                    if zero_median is not None and low_median else None)
        row["zero_vs_low_relative_difference"] = relative
        row["criteria"] = ("research heuristic, not a manufacturer "
                           "specification or physical threshold: zero and "
                           "0-10 W bins each >= 10 observations; zero median "
                           "> 0; zero median within 15% of the 0-10 W positive "
                           "median. A >500 W median, when available, is "
                           "reported for contrast and must be higher.")
        if (row["zero_observations"] >= 10 and row["low_observations"] >= 10
                and zero_median is not None and low_median):
            supported = (zero_median > 0 and relative is not None
                         and relative <= 0.15)
            if high_median is not None:
                supported = supported and zero_median < high_median
            row["current_floor_supported"] = bool(supported)
        else:
            row["current_floor_supported"] = None
            row["reason"] = "insufficient_zero_or_low_power_observations"
        assessment.append(row)
    supported = [row for row in assessment
                 if row["current_floor_supported"] is True]
    insufficient = [row for row in assessment
                    if row["current_floor_supported"] is None]
    return {
        "bins": bins,
        "assessment": assessment,
        "provenance": {
            "phase_active_power": "inverter_active_power_<phase>",
            "phase_voltage": "ac_voltage_<phase>",
            "phase_current": "inverter_current_<phase>",
            "operating_state": "inverter_operating_state (0x0404)",
            "layout_labels": sorted({key[0] for key in bin_data}),
            "note": ("bins are aggregates; individual measurement IDs are in "
                     "the persisted evidence and the anomaly export"),
        },
        "summary": {
            "supported_phase_assessments": len(supported),
            "supported_phases": sorted({row["phase"] for row in supported}),
            "supported_phase_count": len({row["phase"] for row in supported}),
            "insufficient_phase_assessments": len(insufficient),
            "conclusion": ("evidence_supports_an_observed_low_power_current_"
                           "floor" if supported else
                           "insufficient_observations_for_conclusion"),
            "scope": "observed_interval_only",
            "temporal_persistence_verified": False,
            "heuristic_parameters": {
                "median_tolerance_fraction": 0.15,
                "minimum_observations_per_bin": 10,
                "status": ("research heuristic, not a manufacturer "
                           "specification or physical threshold"),
            },
            "note": ("support means the zero-power median current is positive "
                     "and within 15% of the 0-10 W positive median. This is a "
                     "descriptive assessment of the analysed interval; it is "
                     "not a statistical equivalence test and does not verify "
                     "temporal persistence beyond this interval. No physical "
                     "cause is inferred."),
        },
        "note": ("absolute power bins retain direction; apparent and "
                 "non-active magnitudes are VA; non-active power is not "
                 "signed reactive power")}


def operating_state_report(cycles, by_cycle, cycle_block_names,
                           window, anomalies):
    categories, codes, observations = Counter(), Counter(), []
    statuses = Counter()
    for cycle in cycles:
        classification = state_classification(
            by_cycle.get(cycle["cycle_id"], {}),
            cycle_block_names.get(cycle["cycle_id"], {}).get("state"))
        categories[classification["category"]] += 1
        statuses[classification["status"]] += 1
        if classification["code"] is not None:
            codes[str(classification["code"])] += 1
        if classification["measurement_id"] is not None:
            observations.append({
                "cycle_id": cycle["cycle_id"],
                "measurement_id": classification["measurement_id"],
                "code": classification["code"],
                "category": classification["category"],
                "status": classification["status"],
                "state_block_id": classification["state_block_id"],
                "observed_at": classification["response_received_at"]})
    state_offsets, state_request_spreads = [], []
    for cycle in cycles:
        names = cycle_block_names.get(cycle["cycle_id"], {})
        state_block = names.get("state")
        if state_block is None:
            continue
        state_at = state_block["response_received_at"]
        if state_at:
            for name in ("ac", "pv", "battery"):
                other = names.get(name)
                if other is not None and other["response_received_at"]:
                    state_offsets.append(
                        (parse_time(state_at) -
                         parse_time(other["response_received_at"])).total_seconds())
        requests = [parse_time(names[name]["request_started_at"])
                    for name in ("ac", "pv", "battery", "state")
                    if name in names]
        if len(requests) >= 2:
            state_request_spreads.append(
                (max(requests) - min(requests)).total_seconds())
    observation_intervals = [
        (parse_time(later["observed_at"]) -
         parse_time(earlier["observed_at"])).total_seconds()
        for earlier, later in zip(observations, observations[1:])]
    transitions = []
    for earlier, later in zip(observations, observations[1:]):
        if earlier["code"] != later["code"]:
            record = {"from": earlier, "to": later,
                      "delta_seconds": (
                          parse_time(later["observed_at"]) -
                          parse_time(earlier["observed_at"])).total_seconds()}
            transitions.append(record)
            anomalies.add("operating_state_transition", record)
    segments, current = [], None
    previous_at, previous_key = None, None
    for cycle in cycles:
        cycle_id = cycle["cycle_id"]
        classification = state_classification(
            by_cycle.get(cycle_id, {}),
            cycle_block_names.get(cycle_id, {}).get("state"))
        identity = (cycle["catalogue_id"], cycle["catalogue_version"],
                    cycle["decoder_version"])
        key = (classification["category"], identity)
        at = parse_time(cycle["started_at"])
        gap = ((at - previous_at).total_seconds()
               if previous_at is not None else None)
        broken = (current is None or key != previous_key
                  or (gap is not None and gap > window))
        if broken and current is not None:
            current["end_cycle_id"] = current["last_cycle_id"]
            current["end"] = current["last_at"].isoformat()
            current["duration_seconds"] = (
                current["last_at"] - current["first_at"]).total_seconds()
            del current["last_at"], current["first_at"], current["last_cycle_id"]
            segments.append(current)
            current = None
        if current is None:
            current = {
                "state_category": classification["category"],
                "state_categories": set(),
                "state_codes": set(),
                "state_statuses": set(),
                "identity": {"catalogue_id": identity[0],
                             "catalogue_version": identity[1],
                             "decoder_version": identity[2]},
                "start_cycle_id": cycle_id,
                "start": at.isoformat(),
                "first_at": at, "last_at": at,
                "cycles": 0, "state_observations": 0,
                "ac_success_cycles": 0, "ac_current_layout_cycles": 0,
                "ac_missing_or_failed_cycles": 0,
                "failed_blocks": 0, "last_cycle_id": cycle_id,
            }
        current["cycles"] += 1
        current["last_at"] = at
        current["last_cycle_id"] = cycle_id
        current["state_categories"].add(classification["category"])
        current["state_statuses"].add(classification["status"])
        if classification["code"] is not None:
            current["state_codes"].add(classification["code"])
        if classification["measurement_id"] is not None:
            current["state_observations"] += 1
        names = cycle_block_names.get(cycle_id, {})
        ac_block = names.get("ac")
        if ac_block is not None and ac_block["outcome"] == "success":
            current["ac_success_cycles"] += 1
            if (ac_block["start_address"], ac_block["register_count"]) == AC_LAYOUT:
                current["ac_current_layout_cycles"] += 1
        else:
            current["ac_missing_or_failed_cycles"] += 1
        current["failed_blocks"] += sum(
            1 for block in cycle_block_names.get(cycle_id, {}).values()
            if block["outcome"] != "success")
        previous_at, previous_key = at, key
    if current is not None:
        current["end_cycle_id"] = cycles[-1]["cycle_id"] if cycles else None
        current["end_cycle_id"] = current["last_cycle_id"]
        current["end"] = current["last_at"].isoformat()
        current["duration_seconds"] = (
            current["last_at"] - current["first_at"]).total_seconds()
        del current["last_at"], current["first_at"], current["last_cycle_id"]
        segments.append(current)
    for segment in segments:
        segment["state_categories"] = sorted(segment["state_categories"])
        segment["state_codes"] = sorted(segment["state_codes"])
        segment["state_statuses"] = sorted(segment["state_statuses"])

    condition_values = defaultdict(lambda: defaultdict(list))
    condition_cycles = Counter()
    condition_layouts = defaultdict(Counter)
    for cycle in cycles:
        classification = state_classification(
            by_cycle.get(cycle["cycle_id"], {}),
            cycle_block_names.get(cycle["cycle_id"], {}).get("state"))
        category = classification["category"]
        values = by_cycle.get(cycle["cycle_id"], {})
        condition_cycles[category] += 1
        for name, key in (
                ("battery1_voltage", "battery_voltage_v"),
                ("battery1_current", "battery_current_a"),
                ("battery1_power", "battery_power_w"),
                ("battery1_soc", "battery_soc_percent"),
                ("pv1_voltage", "pv_input_voltage_v"),
                ("pv1_current", "pv_input_current_a"),
                ("pv1_power", "pv_input_power_w"),
                ("inverter_active_power_total", "total_active_power_w"),
                ("inverter_reactive_power_total", "total_reactive_power_var"),
                ("dc_bus_voltage", "dc_bus_voltage_v"),
                ("inverter_apparent_power_total_reported",
                 "inverter_reported_apparent_power_va"),
                ("pcc_apparent_power_total_reported",
                 "pcc_reported_apparent_power_va"),
                ("pcc_active_power_total", "pcc_total_active_power_w"),
                ("pcc_current_l1", "pcc_current_l1_a"),
                ("pcc_current_l2", "pcc_current_l2_a"),
                ("pcc_current_l3", "pcc_current_l3_a")):
            row = values.get(name)
            if row is not None and isinstance(row["value"], (int, float)):
                condition_values[category][key].append(row["value"])
        names = cycle_block_names.get(cycle["cycle_id"], {})
        block = names.get("ac")
        if block is not None:
            condition_layouts[category][
                f"0x{block['start_address']:04X}/{block['register_count']}"] += 1
    conditions = {
        category: {
            "cycles": condition_cycles[category],
            "ac_block_layouts": dict(condition_layouts[category]),
            "battery": {
                "voltage_v": summary(values.get("battery_voltage_v", [])),
                "current_a": summary(values.get("battery_current_a", [])),
                "power_w": summary(values.get("battery_power_w", [])),
                "soc_percent": summary(values.get("battery_soc_percent", [])),
            },
            "dc_input": {
                "voltage_v": summary(values.get("pv_input_voltage_v", [])),
                "current_a": summary(values.get("pv_input_current_a", [])),
                "power_w": summary(values.get("pv_input_power_w", [])),
            },
            "ac": {
                "total_active_power_w": summary(
                    values.get("total_active_power_w", [])),
                "total_reactive_power_var": summary(
                    values.get("total_reactive_power_var", [])),
                "dc_bus_voltage_v": summary(
                    values.get("dc_bus_voltage_v", [])),
                "inverter_reported_apparent_power_va": summary(
                    values.get("inverter_reported_apparent_power_va", [])),
            },
            "pcc": {
                "total_active_power_w": summary(
                    values.get("pcc_total_active_power_w", [])),
                "reported_apparent_power_va": summary(
                    values.get("pcc_reported_apparent_power_va", [])),
                "current_l1_a": summary(values.get("pcc_current_l1_a", [])),
                "current_l2_a": summary(values.get("pcc_current_l2_a", [])),
                "current_l3_a": summary(values.get("pcc_current_l3_a", [])),
            },
        }
        for category, values in condition_values.items()
    } if condition_values else {}

    freshness_tolerance = 60.0
    last_known = {"freshness_tolerance_seconds": freshness_tolerance,
                  "cycles_with_last_known": 0,
                  "fresh_last_known_cycles": 0,
                  "stale_last_known_cycles": 0,
                  "cycles_without_last_known": 0,
                  "ages_seconds": [],
                  "note": ("last-known values are diagnostic context only and are "
                           "never promoted to same-cycle observations or used in "
                           "state-conditioned bins")}
    previous_state = None
    for cycle in cycles:
        cycle_id = cycle["cycle_id"]
        classification = state_classification(
            by_cycle.get(cycle_id, {}),
            cycle_block_names.get(cycle_id, {}).get("state"))
        if classification["status"] == "acquired":
            previous_state = (parse_time(classification["response_received_at"]),
                              classification["code"],
                              classification["category"], cycle_id)
            continue
        if previous_state is None:
            last_known["cycles_without_last_known"] += 1
            continue
        age = (parse_time(cycle["started_at"]) - previous_state[0]).total_seconds()
        last_known["cycles_with_last_known"] += 1
        last_known["ages_seconds"].append(max(0.0, age))
        if age <= freshness_tolerance:
            last_known["fresh_last_known_cycles"] += 1
        else:
            last_known["stale_last_known_cycles"] += 1
    last_known["ages_seconds"] = summary(last_known["ages_seconds"])
    last_known["last_known_state"] = (
        {"code": previous_state[1], "category": previous_state[2],
         "cycle_id": previous_state[3],
         "observed_at": previous_state[0].isoformat()}
        if previous_state is not None else None)
    return {
        "mapping": {str(code): definition["category"]
                    for code, definition in STATE_LABELS.items()},
        "mapping_sources": {str(code): definition["source"]
                            for code, definition in STATE_LABELS.items()},
        "coverage": {
            "cycles": len(cycles),
            "state_observations": len(observations),
            "observation_fraction": (len(observations) / len(cycles)
                                     if cycles else None),
            "same_cycle_observation_coverage": (
                len(observations) / len(cycles) if cycles else None),
            "by_category": dict(categories),
            "by_code": dict(codes),
            "by_status": dict(statuses),
        },
        "observation_intervals_seconds": summary(observation_intervals),
        "max_observation_gap_seconds": (
            max(observation_intervals) if observation_intervals else None),
        "transitions": transitions,
        "segments": segments,
        "conditions": conditions,
        "last_known_state": last_known,
        "provenance": {
            "state_measurement": "inverter_operating_state (0x0404)",
            "state_mapping_source": (
                "SOFAR 2021 protocol: 2 = grid-connected, provisional"),
            "note": ("segments aggregate persisted cycles; measurement IDs are "
                     "preserved in the transition records and anomaly export"),
        },
        "alignment": {
            "grouping": ("state and electrical values are grouped by the same "
                         "cycle only; no carry-forward and no interpolation"),
            "state_vs_ac_response_offset_seconds": summary(state_offsets),
            "all_block_request_spread_with_state_seconds":
                summary(state_request_spreads),
            "segmentation_tolerance_seconds": window,
            "note": ("blocks are acquired sequentially, not simultaneously; "
                     "the tolerance is the maximum allowed cycle-start gap "
                     "inside one segment"),
        },
    }


def reactive_power_report(q_records, anomalies):
    """Total-Q transitions per block layout; phase Q is never inferred."""
    def mask_status(flag):
        return "supported" if flag is True else (
            "unsupported" if flag is False else "unknown")

    def context(record):
        return {
            "total_power_w": record["total_power"],
            "pv_power_w": record["pv_power"],
            "battery_power_w": record["battery_power"],
            "apparent_power_va": record["apparent_power"],
            "state_category": record["state"],
        }

    by_layout = defaultdict(list)
    for record in q_records:
        by_layout[record["layout"]].append(record)
    transitions, counters = [], Counter()
    deltas_q, deltas_p = [], []
    layout_report = {}
    for layout, records in sorted(by_layout.items()):
        records.sort(key=lambda item: (
            item["measurement"]["response_received_at"],
            item["measurement"]["measurement_id"]))
        local = Counter()
        for earlier, later in zip(records, records[1:]):
            if later["value"] == earlier["value"]:
                continue
            delta = later["value"] - earlier["value"]
            item = {
                "block_layout": layout,
                "from": {
                    "measurement_id": earlier["measurement"]["measurement_id"],
                    "cycle_id": earlier["cycle_id"],
                    "block_id": earlier["block_id"],
                    "value_var": earlier["value"],
                    "observed_at":
                        earlier["measurement"]["response_received_at"],
                    "mask_status": mask_status(earlier["mask_flag"]),
                },
                "to": {
                    "measurement_id": later["measurement"]["measurement_id"],
                    "cycle_id": later["cycle_id"],
                    "block_id": later["block_id"],
                    "value_var": later["value"],
                    "observed_at":
                        later["measurement"]["response_received_at"],
                    "mask_status": mask_status(later["mask_flag"]),
                },
                "delta_var": delta,
                "direction": "increase" if delta > 0 else "decrease",
                "context_before": context(earlier),
                "context_after": context(later),
                "active_power_changed": (
                    earlier["total_power"] is not None
                    and later["total_power"] is not None
                    and earlier["total_power"] != later["total_power"]),
            }
            transitions.append(item)
            anomalies.add("total_q_transition", item)
            local["increase" if delta > 0 else "decrease"] += 1
            local[f"mask_{mask_status(later['mask_flag'])}"] += 1
            if earlier["value"] == 0 and later["value"] != 0:
                local["zero_to_nonzero"] += 1
            elif earlier["value"] != 0 and later["value"] == 0:
                local["nonzero_to_zero"] += 1
            elif earlier["value"] != 0 and later["value"] != 0:
                local["nonzero_to_nonzero"] += 1
            if item["active_power_changed"]:
                local["with_active_power_change"] += 1
                deltas_p.append(abs(later["total_power"] - earlier["total_power"]))
            apparent_before = earlier["apparent_power"]
            apparent_after = later["apparent_power"]
            if (apparent_before is not None and apparent_after is not None
                    and apparent_before != apparent_after):
                local["with_apparent_power_change"] += 1
            for label, record in (("before", earlier), ("after", later)):
                pv = record["pv_power"]
                if pv is None:
                    local[f"pv_unavailable_{label}"] += 1
                elif pv > 0:
                    local[f"pv_active_{label}"] += 1
                else:
                    local[f"pv_zero_{label}"] += 1
            battery = later["battery_power"]
            if battery is None:
                local["battery_unavailable"] += 1
            elif battery > 0:
                local["battery_charge"] += 1
            elif battery < 0:
                local["battery_discharge"] += 1
            else:
                local["battery_idle"] += 1
            if later["state"] != "state_not_observed":
                local["state_observed"] += 1
            if (earlier["state"] != "state_not_observed"
                    and later["state"] != "state_not_observed"
                    and earlier["state"] != later["state"]):
                local["state_transition"] += 1
            deltas_q.append(abs(delta))
        counters.update(local)
        layout_report[layout] = {
            "samples": len(records),
            "distinct_values": sorted({record["value"] for record in records}),
            "nonzero": sum(1 for record in records if record["value"] != 0),
            "mask_status": dict(Counter(mask_status(record["mask_flag"])
                                        for record in records)),
            "transition_count": sum(local.get(key, 0) for key in (
                "increase", "decrease")),
            "summary": dict(local),
        }
    return {
        "total_q_values": {
            "samples": len(q_records),
            "distinct_values": sorted({record["value"] for record in q_records}),
            "nonzero": sum(1 for record in q_records if record["value"] != 0),
            "mask_status": dict(Counter(mask_status(record["mask_flag"])
                                        for record in q_records)),
        },
        "by_layout": layout_report,
        "provenance": {
            "total_reactive_power": "inverter_reactive_power_total (0x0486)",
            "layouts": sorted(by_layout),
            "note": ("transitions are per layout; exact measurement/block/"
                     "cycle IDs and timestamps are recorded in every transition "
                     "and in the anomaly export"),
        },
        "transitions": {
            "count": len(transitions),
            "summary": dict(counters),
            "absolute_delta_q_var": summary(deltas_q),
            "absolute_delta_total_power_w": summary(deltas_p),
            "records": transitions,
            "note": ("transitions are compared only within the same block "
                     "layout; associations only, phase Q is never inferred "
                     "from total Q, a zero total Q is not evidence that no "
                     "reactive or non-active phenomenon exists, and the "
                     "register resolution is 10 var"),
        },
        "note": ("mask-unsupported total-Q observations are preserved as "
                 "mask-contradictory evidence and are not promoted"),
    }


def analyze(database, device, start, end, poll_interval, firmware=""):
    cycles, blocks, measurements, counters, null_timestamps = load_evidence(
        database, device, start, end)
    interval_start, interval_end = parse_time(start), parse_time(end)
    anomalies = Anomalies()
    blocks_by_id = {b["block_id"]: b for b in blocks}
    by_cycle, used_measurements, ambiguous_names = index_measurements(
        measurements, blocks_by_id, device, anomalies)

    cycle_ids = {c["cycle_id"] for c in cycles}
    cycle_block_names = defaultdict(dict)
    for block in blocks:
        cycle_block_names[block["cycle_id"]][block["name"]] = block
    block_counts = Counter(b["name"] for b in blocks)
    failed_blocks = Counter(b["name"] for b in blocks if b["outcome"] != "success")

    # AC blocks in the current 0x0480/62 layout; a duplicate per cycle is an
    # ambiguity, not a choice.
    ac_by_cycle, duplicate_ac_cycles = {}, set()
    other_ac = 0
    current_layout_blocks = 0
    for block in blocks:
        if block["name"] != "ac":
            continue
        if (block["start_address"], block["register_count"]) != AC_LAYOUT:
            other_ac += 1
            continue
        current_layout_blocks += 1
        if block["cycle_id"] in ac_by_cycle:
            duplicate_ac_cycles.add(block["cycle_id"])
            anomalies.add("duplicate_ac_block", {
                "cycle_id": block["cycle_id"],
                "block_ids": [ac_by_cycle[block["cycle_id"]]["block_id"],
                              block["block_id"]],
                "resolution": "cycle excluded from AC metrics"})
            continue
        ac_by_cycle[block["cycle_id"]] = block

    reported_mismatches = set()

    def ac_row(values, name, block):
        row = values.get(name)
        if row is None:
            return None
        if row["block_id"] != block["block_id"]:
            key = (name, row["measurement_id"], block["block_id"])
            if key not in reported_mismatches:
                reported_mismatches.add(key)
                anomalies.add("measurement_block_mismatch", {
                    **measurement_provenance(row),
                    "expected_block_id": block["block_id"]})
            return None
        return row

    p_sum, p_diff, p_sum_sup, p_diff_sup = [], [], [], []
    p_sum_diag, p_diff_diag = [], []
    phase_support = Counter()
    ratio_values, ratio_qualified = [], []
    pcc_ratio = []
    pcc_sum, pcc_diff = [], []
    p_over_positive = p_over_negative = 0
    p_over_positive_qualified = p_over_negative_qualified = 0
    valid_inputs = qualified_inputs = 0
    zero_current = zero_voltage = zero_apparent_nonzero_power = 0
    zero_apparent_zero_power = 0
    invalid_radicand = 0
    nonactive_values, nonactive_qualified = [], []
    q_values, q_support = [], Counter()
    s_reported, pcc_s_reported = [], []
    quantization = Counter()
    energy_samples = []
    offsets_request, offsets_response = [], []
    mask_counts = Counter()
    ac_block_outcomes = Counter()
    ac_blocks_used = 0
    state_phase_totals = Counter()
    bin_data = defaultdict(lambda: {
        "count": 0, "voltage": [], "current": [], "apparent": [],
        "nonactive": [], "nonactive_unavailable": 0,
        "pf_signed": [], "pf_absolute": []})
    q_records = []

    for cycle_id, block in sorted(ac_by_cycle.items(),
                                  key=lambda item: item[1]["block_id"]):
        if cycle_id in duplicate_ac_cycles:
            continue
        values = by_cycle.get(cycle_id, {})
        ac_block_outcomes[block["outcome"]] += 1
        if block["outcome"] != "success":
            continue
        ac_blocks_used += 1
        state = state_classification(
            values, cycle_block_names.get(cycle_id, {}).get("state"))
        mask = mask_interpretation(block, anomalies)
        mask_counts[mask["state"]] += 1
        flags = {name: capability_of(ac_row(values, name, block), mask)
                 for name in PHASE_POWER_NAMES}
        for flag in flags.values():
            phase_support["supported" if flag else
                          "unsupported" if flag is False else "unknown"] += 1

        phase_rows = [ac_row(values, name, block) for name in PHASE_POWER_NAMES]
        total_row = ac_row(values, "inverter_active_power_total", block)
        if all(row is not None for row in phase_rows):
            phase_values = [row["value"] for row in phase_rows]
            if all(math.isfinite(v) for v in phase_values):
                reported_sum = sum(phase_values)
                p_sum.append(reported_sum)
                if total_row is not None and math.isfinite(total_row["value"]):
                    p_diff.append(reported_sum - total_row["value"])
                if all(flag is True for flag in flags.values()):
                    p_sum_sup.append(reported_sum)
                    if total_row is not None and math.isfinite(total_row["value"]):
                        p_diff_sup.append(reported_sum - total_row["value"])
                if any(flag is False for flag in flags.values()):
                    p_sum_diag.append(reported_sum)
                    if total_row is not None and math.isfinite(total_row["value"]):
                        p_diff_diag.append(reported_sum - total_row["value"])

        pcc_rows = [ac_row(values, name, block) for name in
                    ("pcc_active_power_l1", "pcc_active_power_l2",
                     "pcc_active_power_l3")]
        if all(row is not None for row in pcc_rows):
            pcc_values = [row["value"] for row in pcc_rows]
            if all(math.isfinite(v) for v in pcc_values):
                pcc_sum.append(sum(pcc_values))
                pcc_total_row = ac_row(values, "pcc_active_power_total", block)
                if pcc_total_row is not None and math.isfinite(pcc_total_row["value"]):
                    pcc_diff.append(sum(pcc_values) - pcc_total_row["value"])

        for phase in ("l1", "l2", "l3"):
            voltage_row = ac_row(values, f"ac_voltage_{phase}", block)
            current_row = ac_row(values, f"inverter_current_{phase}", block)
            power_row = ac_row(values, f"inverter_active_power_{phase}", block)
            pcc_current_row = ac_row(values, f"pcc_current_{phase}", block)
            pcc_power_row = ac_row(values, f"pcc_active_power_{phase}", block)
            if None in (voltage_row, current_row, power_row):
                continue
            voltage, current, power = (voltage_row["value"],
                                       current_row["value"],
                                       power_row["value"])
            if not all(math.isfinite(v) for v in (voltage, current, power)):
                continue
            apparent = voltage * current
            if current == 0:
                zero_current += 1
            if voltage == 0:
                zero_voltage += 1
            flags_for_input = [flags[f"inverter_active_power_{phase}"],
                               capability_of(voltage_row, mask),
                               capability_of(current_row, mask)]
            qualified = all(flag is True for flag in flags_for_input)
            accumulate_bin(
                bin_data, state_phase_totals, CURRENT_LAYOUT_LABEL,
                state["category"], phase, voltage, current, power)
            nonactive = None
            if apparent > 0:
                valid_inputs += 1
                if qualified:
                    qualified_inputs += 1
                ratio_values.append(power / apparent)
                if qualified:
                    ratio_qualified.append(power / apparent)
                if abs(power) > apparent:
                    if power > 0:
                        p_over_positive += 1
                        p_over_positive_qualified += int(qualified)
                    else:
                        p_over_negative += 1
                        p_over_negative_qualified += int(qualified)
                    record_inconsistency(
                        anomalies, "power_magnitude_exceeds_apparent",
                        phase=phase, power=power, apparent=apparent,
                        power_row=power_row, voltage_row=voltage_row,
                        current_row=current_row, block=block,
                        capability={"power": flags_for_input[0],
                                    "voltage": flags_for_input[1],
                                    "current": flags_for_input[2],
                                    "mask_state": mask["state"]},
                        qualified=qualified)
                radicand = apparent ** 2 - power ** 2
                if radicand < 0:
                    invalid_radicand += 1
                    anomalies.add("negative_nonactive_radicand", {
                        "phase": phase, "power_value": power,
                        "apparent_value": apparent,
                        "radicand": radicand,
                        "power": measurement_provenance(power_row),
                        "voltage": measurement_provenance(voltage_row),
                        "current": measurement_provenance(current_row),
                        "block_id": block["block_id"],
                        "cycle_id": block["cycle_id"],
                        "resolution": ("non-active magnitude unavailable; "
                                       "not clamped")})
                else:
                    nonactive = math.sqrt(radicand)
                    nonactive_values.append(nonactive)
                    if qualified:
                        nonactive_qualified.append(nonactive)
            elif power == 0:
                zero_apparent_zero_power += 1
            else:
                zero_apparent_nonzero_power += 1
                # Still an abs(P) > S inconsistency, but apparent power is zero:
                # count the sign, never divide and never invent a ratio.
                if power > 0:
                    p_over_positive += 1
                    p_over_positive_qualified += int(qualified)
                else:
                    p_over_negative += 1
                    p_over_negative_qualified += int(qualified)
                record_inconsistency(
                    anomalies, "nonzero_power_zero_apparent", phase=phase,
                    power=power, apparent=apparent, power_row=power_row,
                    voltage_row=voltage_row, current_row=current_row,
                    block=block,
                    capability={"power": flags_for_input[0],
                                "voltage": flags_for_input[1],
                                "current": flags_for_input[2],
                                "mask_state": mask["state"]},
                    qualified=qualified)
            if None not in (pcc_current_row, pcc_power_row):
                pcc_current = pcc_current_row["value"]
                pcc_power = pcc_power_row["value"]
                pcc_apparent = voltage * pcc_current
                if (math.isfinite(pcc_current) and math.isfinite(pcc_power)
                        and pcc_apparent > 0):
                    # Mixed source: inverter phase voltage with PCC phase
                    # current. Diagnostic only, never a qualified PF.
                    pcc_ratio.append(pcc_power / pcc_apparent)

        q_row = ac_row(values, "inverter_reactive_power_total", block)
        q_flag = None
        if q_row is not None and math.isfinite(q_row["value"]):
            q_values.append(q_row["value"])
            q_flag = capability_of(q_row, mask)
            q_support["supported" if q_flag else
                      "unsupported" if q_flag is False else "unknown"] += 1
        pv1 = values.get("pv1_power")
        pv2 = values.get("pv2_power")
        pv_power = (pv1["value"] + pv2["value"]
                    if pv1 is not None and pv2 is not None and
                    math.isfinite(pv1["value"]) and math.isfinite(pv2["value"])
                    else None)
        battery_power = (values["battery1_power"]["value"]
                         if values.get("battery1_power") is not None
                         and math.isfinite(values["battery1_power"]["value"])
                         else None)
        total_power = (total_row["value"] if total_row is not None
                       and math.isfinite(total_row["value"]) else None)
        if q_row is not None and math.isfinite(q_row["value"]):
            phase_apparent = []
            for phase in ("l1", "l2", "l3"):
                voltage_row = ac_row(values, f"ac_voltage_{phase}", block)
                current_row = ac_row(values, f"inverter_current_{phase}", block)
                if voltage_row is not None and current_row is not None:
                    phase_apparent.append(
                        voltage_row["value"] * current_row["value"])
            q_records.append({
                "layout": CURRENT_LAYOUT_LABEL,
                "cycle_id": cycle_id, "block_id": block["block_id"],
                "started_at": block["request_started_at"],
                "measurement": q_row, "value": q_row["value"],
                "mask_flag": q_flag, "state": state["category"],
                "total_power": total_power, "pv_power": pv_power,
                "battery_power": battery_power,
                "apparent_power": (sum(phase_apparent)
                                   if phase_apparent else None)})
        for name, target in (
                ("inverter_apparent_power_total_reported", s_reported),
                ("pcc_apparent_power_total_reported", pcc_s_reported)):
            row = ac_row(values, name, block)
            if row is not None and math.isfinite(row["value"]):
                target.append(row["value"])
        if total_row is not None and math.isfinite(total_row["value"]):
            quantization[total_row["value"]] += 1

        names = cycle_block_names.get(cycle_id, {})
        request_times = [parse_time(names[name]["request_started_at"])
                         for name in ("ac", "pv", "battery") if name in names]
        response_times = [parse_time(names[name]["response_received_at"])
                          for name in ("ac", "pv", "battery")
                          if name in names and names[name]["response_received_at"]]
        if len(request_times) >= 2:
            offsets_request.append(
                (max(request_times) - min(request_times)).total_seconds())
        if len(response_times) >= 2:
            offsets_response.append(
                (max(response_times) - min(response_times)).total_seconds())

    # Legacy AC layout (0x0484/42): no mask words in the block, so capability is
    # unavailable. These observations are used only for state-conditioned
    # diagnostic bins, never for mask-qualified metrics or energy integration.
    legacy_ac_blocks = 0
    legacy_observations = 0
    for block in blocks:
        if (block["name"] != "ac"
                or (block["start_address"], block["register_count"]) == AC_LAYOUT
                or block["outcome"] != "success"):
            continue
        legacy_ac_blocks += 1
        values = by_cycle.get(block["cycle_id"], {})
        legacy_state = state_classification(
            values, cycle_block_names.get(block["cycle_id"], {}).get("state"))
        layout_label = f"0x{block['start_address']:04X}/{block['register_count']}"
        for phase in ("l1", "l2", "l3"):
            voltage_row = ac_row(values, f"ac_voltage_{phase}", block)
            current_row = ac_row(values, f"inverter_current_{phase}", block)
            power_row = ac_row(values, f"inverter_active_power_{phase}", block)
            if None in (voltage_row, current_row, power_row):
                continue
            values_triplet = (voltage_row["value"], current_row["value"],
                              power_row["value"])
            if not all(math.isfinite(value) for value in values_triplet):
                continue
            accumulate_bin(bin_data, state_phase_totals, layout_label,
                           legacy_state["category"], phase, *values_triplet)
            legacy_observations += 1
        q_row = ac_row(values, "inverter_reactive_power_total", block)
        if q_row is not None and math.isfinite(q_row["value"]):
            phase_apparent = []
            for phase in ("l1", "l2", "l3"):
                voltage_row = ac_row(values, f"ac_voltage_{phase}", block)
                current_row = ac_row(values, f"inverter_current_{phase}", block)
                if voltage_row is not None and current_row is not None:
                    phase_apparent.append(
                        voltage_row["value"] * current_row["value"])
            pv1 = values.get("pv1_power")
            pv2 = values.get("pv2_power")
            pv_power = (pv1["value"] + pv2["value"]
                        if pv1 is not None and pv2 is not None and
                        math.isfinite(pv1["value"]) and math.isfinite(pv2["value"])
                        else None)
            battery_row = values.get("battery1_power")
            q_records.append({
                "layout": layout_label,
                "cycle_id": block["cycle_id"], "block_id": block["block_id"],
                "started_at": block["request_started_at"],
                "measurement": q_row, "value": q_row["value"],
                "mask_flag": None, "state": legacy_state["category"],
                "total_power": (values["inverter_active_power_total"]["value"]
                                if values.get("inverter_active_power_total")
                                and math.isfinite(values["inverter_active_power_total"]["value"])
                                else None),
                "pv_power": pv_power,
                "battery_power": (battery_row["value"]
                                  if battery_row is not None
                                  and math.isfinite(battery_row["value"]) else None),
                "apparent_power": (sum(phase_apparent)
                                   if phase_apparent else None)})

    # ---- Energy integration -------------------------------------------------
    # Samples use the original decoded measurement timestamp, not the request
    # time, and only successful current-layout AC measurements.
    for cycle_id, block in sorted(ac_by_cycle.items(),
                                  key=lambda item: item[1]["block_id"]):
        if cycle_id in duplicate_ac_cycles or block["outcome"] != "success":
            continue
        values = by_cycle.get(cycle_id, {})
        row = ac_row(values, "inverter_active_power_total", block)
        if row is None or not math.isfinite(row["value"]):
            continue
        observed_at = parse_time(row["response_received_at"])
        if observed_at is None or not interval_start <= observed_at <= interval_end:
            continue
        energy_samples.append((observed_at, row["value"],
                               row["measurement_id"], row["block_id"]))
    energy_samples.sort(key=lambda item: (item[0], item[2]))
    for (t0, _, _, _), (t1, _, _, _) in zip(energy_samples, energy_samples[1:]):
        if t1 < t0:
            raise ValueError("Energy samples are not ordered")

    failures, failure_counts = [], Counter()
    for cycle in cycles:
        cycle_id = cycle["cycle_id"]
        reason = None
        if cycle_id not in cycle_block_names:
            reason = "cycle_without_blocks"
        elif cycle["completed_at"] is None:
            reason = "cycle_incomplete"
        elif cycle_id in duplicate_ac_cycles:
            reason = "duplicate_ac_block"
        else:
            block = ac_by_cycle.get(cycle_id)
            if block is None:
                reason = ("ac_block_other_layout"
                          if cycle_block_names[cycle_id].get("ac") else
                          "ac_block_absent")
            elif block["outcome"] != "success":
                reason = "ac_request_failed"
            else:
                values = by_cycle.get(cycle_id, {})
                row = ac_row(values, "inverter_active_power_total", block)
                if row is None or not math.isfinite(row["value"]):
                    reason = "ac_measurement_unavailable"
        if reason:
            at = parse_time(cycle["started_at"])
            if at is not None:
                failures.append((at, reason))
                failure_counts[reason] += 1

    cycle_intervals = sorted(
        (parse_time(b["started_at"]) - parse_time(a["started_at"])).total_seconds()
        for a, b in zip(cycles, cycles[1:]))
    median_cadence = statistics.median(cycle_intervals) if cycle_intervals else None
    nominal_window = float(poll_interval) * 2
    adaptive_window = (max(nominal_window, 1.5 * median_cadence)
                       if median_cadence else nominal_window)

    def integrate(window):
        if len(energy_samples) < 2:
            return None
        result = integrate_signed_energy(
            [(at, value) for at, value, _, _ in energy_samples],
            max_interval=timedelta(seconds=window), failures=failures,
            requested_start=interval_start, requested_end=interval_end)
        if result is None:
            return None
        return {
            "max_interval_seconds": window,
            "positive_kwh": result.positive_kwh,
            "negative_kwh": result.negative_kwh,
            "net_kwh": result.net_kwh,
            "coverage_seconds": result.coverage_seconds,
            "coverage_fraction": result.coverage_fraction,
            "missing_intervals": len(result.missing_intervals),
            "excluded_intervals": [
                {"start": start_at.isoformat(), "end": end_at.isoformat(),
                 "reason": reason}
                for start_at, end_at, reason in result.excluded_intervals],
        }

    energy = {
        "samples": {
            "count": len(energy_samples),
            "first_response_at": (energy_samples[0][0].isoformat()
                                  if energy_samples else None),
            "last_response_at": (energy_samples[-1][0].isoformat()
                                 if energy_samples else None),
            "timestamp_source": "measurement.response_received_at",
            "first_measurement_id": (energy_samples[0][2]
                                     if energy_samples else None),
            "first_block_id": (energy_samples[0][3]
                               if energy_samples else None),
            "last_measurement_id": (energy_samples[-1][2]
                                    if energy_samples else None),
            "last_block_id": (energy_samples[-1][3] if energy_samples else None),
        },
        "failures": {
            "count": len(failures),
            "reasons": dict(failure_counts),
            "note": ("failed AC requests, cycles without blocks, incomplete "
                     "measurements and duplicate AC blocks exclude their "
                     "interval; missing coverage is never treated as zero"),
        },
        "nominal_policy": integrate(nominal_window),
        "adaptive_diagnostic": integrate(adaptive_window),
        "note": ("nominal = 2 x configured poll interval, the accepted graphical "
                 "policy; adaptive is diagnostic only and is not a production "
                 "policy"),
    }

    # ---- Cycles, gaps and offsets -------------------------------------------
    gaps_nominal, gaps_adaptive = [], []
    previous = None
    for cycle in cycles:
        at = parse_time(cycle["started_at"])
        if previous is not None:
            seconds = (at - previous).total_seconds()
            if seconds > nominal_window:
                gaps_nominal.append(seconds)
            if seconds > adaptive_window:
                gaps_adaptive.append(seconds)
        previous = at

    # ---- Counters ------------------------------------------------------------
    counter_report = analyze_counters(counters, anomalies)

    # ---- Candidate AC/DC residual (sequential blocks) ------------------------
    residuals = []
    for cycle_id, block in sorted(ac_by_cycle.items(),
                                  key=lambda item: item[1]["block_id"]):
        if cycle_id in duplicate_ac_cycles or block["outcome"] != "success":
            continue
        values = by_cycle.get(cycle_id, {})
        p_total = ac_row(values, "inverter_active_power_total", block)
        pv1 = values.get("pv1_power")
        pv2 = values.get("pv2_power")
        battery = values.get("battery1_power")
        if None in (p_total, pv1, pv2, battery):
            continue
        components = [p_total["value"], pv1["value"], pv2["value"],
                      battery["value"]]
        if not all(math.isfinite(v) for v in components):
            continue
        residuals.append(p_total["value"] - ((pv1["value"] + pv2["value"])
                                             - battery["value"]))

    def correlation(left, right):
        pairs = [(a, b) for a, b in zip(left, right)
                 if a is not None and b is not None]
        if len(pairs) < 2:
            return {"count": len(pairs), "pearson": None}
        xs = [a for a, _ in pairs]
        ys = [b for _, b in pairs]
        mx, my = statistics.fmean(xs), statistics.fmean(ys)
        dx = sum((x - mx) ** 2 for x in xs)
        dy = sum((y - my) ** 2 for y in ys)
        if not dx or not dy:
            return {"count": len(pairs), "pearson": None}
        covariance = sum((x - mx) * (y - my) for x, y in pairs)
        return {"count": len(pairs),
                "pearson": covariance / (dx ** 0.5 * dy ** 0.5)}

    bus_values, bus_p, bus_current, bus_pv, bus_battery, bus_nonactive = ([] for _ in range(6))
    bus_by_state = defaultdict(list)
    for cycle_id, block in ac_by_cycle.items():
        if block["outcome"] != "success":
            continue
        values = by_cycle.get(cycle_id, {})
        bus_row = values.get("dc_bus_voltage")
        if bus_row is None or not math.isfinite(bus_row["value"]):
            continue
        bus = bus_row["value"]
        total = values.get("inverter_active_power_total")
        battery = values.get("battery1_power")
        pv1 = values.get("pv1_power")
        pv2 = values.get("pv2_power")
        currents = [values.get(f"inverter_current_{phase}") for phase in
                    ("l1", "l2", "l3")]
        phase_nonactive = []
        for phase in ("l1", "l2", "l3"):
            voltage = values.get(f"ac_voltage_{phase}")
            current = values.get(f"inverter_current_{phase}")
            power = values.get(f"inverter_active_power_{phase}")
            if None in (voltage, current, power):
                continue
            apparent = voltage["value"] * current["value"]
            radicand = apparent ** 2 - power["value"] ** 2
            if radicand >= 0:
                phase_nonactive.append(math.sqrt(radicand))
        state = state_classification(
            values, cycle_block_names.get(cycle_id, {}).get("state"))
        bus_by_state[state["category"]].append(bus)
        bus_values.append(bus)
        if total is not None and math.isfinite(total["value"]):
            bus_p.append((bus, total["value"]))
        if all(row is not None and math.isfinite(row["value"]) for row in currents):
            if len(currents) == 3:
                bus_current.append((bus, sum(row["value"] for row in currents)))
        if pv1 is not None and pv2 is not None and math.isfinite(pv1["value"]) and math.isfinite(pv2["value"]):
            bus_pv.append((bus, pv1["value"] + pv2["value"]))
        if battery is not None and math.isfinite(battery["value"]):
            bus_battery.append((bus, battery["value"]))
        if phase_nonactive:
            bus_nonactive.append((bus, sum(phase_nonactive)))

    internal = {
        "dc_bus_voltage": {
            "samples": len(bus_values),
            "summary": summary(bus_values),
            "by_state": {category: summary(values)
                         for category, values in bus_by_state.items()},
            "correlations": {
                "total_active_power_w": correlation(
                    [value for value, _ in bus_p], [p for _, p in bus_p]),
                "phase_current_sum_a": correlation(
                    [value for value, _ in bus_current],
                    [current for _, current in bus_current]),
                "pv_power_w": correlation(
                    [value for value, _ in bus_pv], [p for _, p in bus_pv]),
                "battery_power_w": correlation(
                    [value for value, _ in bus_battery],
                    [p for _, p in bus_battery]),
                "diagnostic_nonactive_sum_va": correlation(
                    [value for value, _ in bus_nonactive],
                    [n for _, n in bus_nonactive]),
            },
            "note": ("documented internal DC-bus candidate; provisional "
                     "semantics; correlations are diagnostic and not causal; "
                     "the non-active sum is unsigned and not qualified Q"),
        },
    }

    difference_signs = Counter()
    for value in p_diff:
        difference_signs["positive" if value > 0 else
                         "negative" if value < 0 else "zero"] += 1

    current_floor = current_floor_report(bin_data, state_phase_totals)
    segment_window = max(10.0, 10 * median_cadence) if median_cadence else 10.0
    operating_state = operating_state_report(
        cycles, by_cycle, cycle_block_names, segment_window, anomalies)
    reactive_power = reactive_power_report(q_records, anomalies)
    catalogue_identities = sorted({
        (cycle["catalogue_id"], cycle["catalogue_version"])
        for cycle in cycles})
    decoder_versions = sorted({cycle["decoder_version"] for cycle in cycles})

    return {
        "interval": {"start": start, "end": end},
        "analysis_version": ANALYSIS_VERSION,
        "identity": {
            "firmware": firmware or "not_configured",
            "catalogue_identities": [
                {"catalogue_id": item[0], "catalogue_version": item[1]}
                for item in catalogue_identities],
            "decoder_versions": decoder_versions,
            "state_register": f"0x{STATE_ADDRESS:04X}",
        },
        "operating_state": operating_state,
        "current_floor": current_floor,
        "reactive_power": reactive_power,
        "internal_measurements": internal,
        "anomaly_summary": {
            kind: entry["count"] for kind, entry in anomalies.entries.items()},
        "classification": {
            "production_consistent": ["energy_integration.nominal_policy"],
            "diagnostic_only": [
                "phase_power.mask_unsupported_diagnostic",
                "apparent_power.power_over_apparent",
                "apparent_power.nonactive",
                "pcc_mixed_source_ratio",
                "ac_dc_residual_w",
                "counter_increments",
                "current_floor",
                "reactive_power.transitions",
            ],
            "measurement_qualified_diagnostic": [
                "phase_power.mask_supported",
                "apparent_power.measurement_qualified_inputs",
                "apparent_power.nonactive.measurement_qualified_value",
            ],
            "note": ("classification is about this report only; it never changes "
                     "production measurement qualification or eligibility"),
        },
        "coverage": {
            "cycles": len(cycles),
            "cycles_complete": sum(1 for c in cycles if c["completed_at"]),
            "overrun_cycles": sum(1 for c in cycles if c["overrun"]),
            "blocks": dict(block_counts),
            "failed_blocks": dict(failed_blocks),
            "failed_blocks_total": sum(failed_blocks.values()),
            "cycles_without_blocks": len(cycle_ids - set(cycle_block_names)),
            "cycles_without_ac": sum(1 for names in cycle_block_names.values()
                                     if "ac" not in names),
            "cycles_with_ac_other_layout": len({
                block["cycle_id"] for block in blocks if block["name"] == "ac"
                and (block["start_address"], block["register_count"]) != AC_LAYOUT}),
            "cycles_without_pv": sum(1 for names in cycle_block_names.values()
                                     if "pv" not in names),
            "cycles_without_battery": sum(1 for names in cycle_block_names.values()
                                          if "battery" not in names),
            "measurements_loaded": len(measurements),
            "measurements_without_response_timestamp": null_timestamps,
            "measurements_used": used_measurements,
            "duplicate_measurement_names": ambiguous_names,
            "ac_blocks_current_layout": current_layout_blocks,
            "ac_blocks_analysed": ac_blocks_used,
            "ac_block_outcomes": dict(ac_block_outcomes),
            "ac_blocks_other_layout": other_ac,
            "legacy_ac_blocks_in_state_bins": legacy_ac_blocks,
            "legacy_phase_observations_in_state_bins": legacy_observations,
            "ac_blocks_other_layout_note": (
                "historical AC blocks with a different start address/count are "
                "outside the current 0x0480/62-word layout and were not pooled"),
            "ac_failed_blocks": failed_blocks.get("ac", 0),
            "duplicate_ac_cycles": len(duplicate_ac_cycles),
        },
        "capability": {
            "mask_states": dict(mask_counts),
            "phase_register_status": dict(phase_support),
            "total_q_register_status": dict(q_support),
            "self_bits_rule": ("a mask is interpreted only when base+0..base+3 "
                               "are all set; otherwise capability stays unknown"),
        },
        "cycle_cadence_seconds": {
            "median": median_cadence,
            "p95": percentile(cycle_intervals, 0.95),
            "max": cycle_intervals[-1] if cycle_intervals else None,
        },
        "gaps_exceeding_coverage_window": {
            "nominal_policy": {"threshold_seconds": nominal_window,
                               "count": len(gaps_nominal),
                               "max_seconds": max(gaps_nominal) if gaps_nominal else None},
            "adaptive_diagnostic": {
                "threshold_seconds": adaptive_window,
                "count": len(gaps_adaptive),
                "max_seconds": max(gaps_adaptive) if gaps_adaptive else None},
        },
        "phase_power": {
            "reported": {"sum": summary(p_sum),
                         "difference_vs_total": summary(p_diff)},
            "mask_supported": {"sum": summary(p_sum_sup),
                               "difference_vs_total": summary(p_diff_sup)},
            "mask_unsupported_diagnostic": {
                "sum": summary(p_sum_diag),
                "difference_vs_total": summary(p_diff_diag),
                "note": ("reported words whose capability mask declares one or "
                         "more phase registers unsupported; diagnostic only")},
            "difference_signs": dict(difference_signs),
            "note": ("phase sum and independently reported total are preserved "
                     "separately; the difference is not a correction"),
        },
        "pcc_phase_power": {"sum": summary(pcc_sum),
                            "difference_vs_total": summary(pcc_diff)},
        "apparent_power": {
            "valid_inputs": valid_inputs,
            "measurement_qualified_inputs": qualified_inputs,
            "power_over_apparent": {
                "positive": p_over_positive,
                "negative": p_over_negative,
                "total": p_over_positive + p_over_negative,
                "percent_of_valid_inputs": (
                    100 * (p_over_positive + p_over_negative) / valid_inputs
                    if valid_inputs else None),
                "positive_measurement_qualified": p_over_positive_qualified,
                "negative_measurement_qualified": p_over_negative_qualified,
                "comparison": "abs(P) > S",
                "resolution": ("preserved with sign and provenance; values are "
                               "not clamped or rescaled"),
            },
            "zero_apparent": {
                "zero_current": zero_current,
                "zero_voltage": zero_voltage,
                "nonzero_power_with_zero_apparent": zero_apparent_nonzero_power,
                "zero_power_with_zero_apparent": zero_apparent_zero_power,
            },
            "ratio": {
                "signed": {
                    "note": ("P / (U x I); the sign follows active power and "
                             "negative percentiles are expected"),
                    "all_valid": summary(ratio_values),
                    "measurement_qualified": summary(ratio_qualified),
                },
                "absolute": {
                    "note": ("|P| / (U x I); non-negative by construction, so "
                             "every percentile is non-negative"),
                    "all_valid": summary([abs(v) for v in ratio_values]),
                    "measurement_qualified": summary(
                        [abs(v) for v in ratio_qualified]),
                },
            },
            "pcc_mixed_source_ratio": {
                "note": ("PCC phase power / (inverter phase voltage x PCC phase "
                         "current); mixed source, diagnostic only"),
                "value": summary(pcc_ratio)},
            "nonactive": {
                "unit": "VA",
                "quantity": "unsigned non-active magnitude sqrt(S^2 - P^2)",
                "valid_radicand_count": len(nonactive_values),
                "measurement_qualified_count": len(nonactive_qualified),
                "invalid_radicand_count": invalid_radicand,
                "unavailable_note": ("a negative radicand returns unavailable "
                                     "non-active magnitude; nothing is clamped"),
                "value": summary(nonactive_values),
                "measurement_qualified_value": summary(nonactive_qualified),
            },
        },
        "reactive_power_total": {
            **summary(q_values),
            "changes": sum(1 for a, b in zip(q_values, q_values[1:]) if a != b),
            "nonzero": sum(1 for v in q_values if v != 0),
            "note": ("a zero total Q is an observation, not by itself evidence "
                     "of measurement failure"),
        },
        "p_total_quantization": quantization_report(quantization),
        "reported_s_total": summary(s_reported),
        "reported_pcc_s_total": summary(pcc_s_reported),
        "energy_integration": energy,
        "counter_increments": counter_report,
        "acquisition_offsets_seconds": {
            "request_start": summary(offsets_request),
            "response_received": summary(offsets_response),
            "note": ("AC/PV/battery blocks are sequential; these are acquisition "
                     "offsets, not proof of simultaneity"),
        },
        "ac_dc_residual_w": summary(residuals),
        "residual_note": ("P_ac - (P_pv - P_battery) from sequentially acquired "
                          "blocks; diagnostic candidate only, never labelled a "
                          "conversion loss"),
    }, anomalies


def analyze_counters(counters, anomalies):
    """Split series by identity, close segments on any reset, never net across."""
    grouped = defaultdict(list)
    failed = defaultdict(list)
    for row in counters:
        if row["outcome"] == "success" and row["value_json"] is not None:
            grouped[row["parameter_id"]].append(row)
        else:
            failed[row["parameter_id"]].append(row)
    report = {}
    for parameter in sorted(set(grouped) | set(failed)):
        series = defaultdict(list)
        for row in grouped.get(parameter, []):
            snapshot = {"catalogue_id": row["catalogue_id"],
                        "catalogue_version": row["catalogue_version"]}
            series[counter_identity(snapshot, {
                "definition_source": row["definition_source"],
                "decoder_version": row["decoder_version"],
                "parameter_id": row["parameter_id"], "unit": row["unit"]})].append(row)
        output = {
            "identities": [{"catalogue_id": key[0], "catalogue_version": key[1],
                            "definition_source": key[2], "decoder_version": key[3],
                            "parameter_id": key[4], "unit": key[5]}
                           for key in series],
            "not_comparable_identities": len(series) > 1,
            "failed_blocks": len(failed.get(parameter, [])),
            "series": [],
            "note": ("identities are never merged; each series is compared only "
                     "within itself and no reset is counted as an increment"),
        }
        if len(series) > 1:
            anomalies.add("incompatible_counter_definitions", {
                "parameter_id": parameter,
                "identities": output["identities"],
                "resolution": "series kept separate; no cross-identity increment"})
        failed_times = sorted(
            parse_time(row["response_received_at"] or row["request_started_at"]
                       or row["completed_at"])
            for row in failed.get(parameter, []))
        for key, samples in series.items():
            samples.sort(key=lambda row: (row["response_received_at"] or "",
                                          row["block_id"]))
            run = None
            segments, events = [], []
            unpaired = 0
            for earlier, later in zip(samples, samples[1:]):
                start_at = parse_time(earlier["response_received_at"])
                end_at = parse_time(later["response_received_at"])
                interrupted = any(
                    at is not None and start_at is not None and end_at is not None
                    and start_at < at < end_at for at in failed_times)
                comparison = compare_counter_endpoints(
                    earlier_snapshot={"catalogue_id": key[0],
                                      "catalogue_version": key[1]},
                    later_snapshot={"catalogue_id": key[0],
                                    "catalogue_version": key[1]},
                    first=_counter_endpoint(earlier), last=_counter_endpoint(later))
                if interrupted:
                    if run is not None:
                        segments.append(_segment(run, "failed_observation_between"))
                    events.append({"kind": "failed_observation_between",
                                   "from_block_id": earlier["block_id"],
                                   "to_block_id": later["block_id"],
                                   "from_observed_at": earlier["response_received_at"],
                                   "to_observed_at": later["response_received_at"]})
                    run = _new_run(later)
                    continue
                if run is None:
                    run = _new_run(earlier)
                if comparison["state"] == "observed_increment_semantics_unverified":
                    run["difference"] += Decimal(comparison["difference"])
                    run["end"] = later
                    run["count"] += 1
                    continue
                segments.append(_segment(run, comparison["state"]))
                if comparison["state"] in (RESET_STATE, DAILY_STATE):
                    events.append({"kind": comparison["state"],
                                   "from_block_id": earlier["block_id"],
                                   "to_block_id": later["block_id"],
                                   "from_value": comparison["start_value"],
                                   "to_value": comparison["end_value"],
                                   "difference": comparison["difference"],
                                   "from_observed_at": comparison["start_observed_at"],
                                   "to_observed_at": comparison["end_observed_at"],
                                   "daily_boundary_basis":
                                       comparison["daily_boundary_basis"],
                                   "daily_boundary_status":
                                       comparison["daily_boundary_status"],
                                   "confirmed_inverter_local_reset_boundary":
                                       False,
                                   "reset_timezone_status": RESET_TIMEZONE_STATUS,
                                   "reset_timezone_note": RESET_TIMEZONE_NOTE})
                run = _new_run(later)
            if run is not None:
                if run["end"] is run["start"]:
                    unpaired += 1
                else:
                    segments.append(_segment(run, None))
            output["series"].append({
                "identity": {"catalogue_id": key[0],
                             "catalogue_version": key[1],
                             "definition_source": key[2],
                             "decoder_version": key[3],
                             "parameter_id": key[4], "unit": key[5]},
                "sample_count": len(samples),
                "unpaired_observations": unpaired,
                "segments": segments,
                "events": events,
            })
        report[parameter] = output
    return report


def _counter_endpoint(row):
    return {"parameter_id": row["parameter_id"], "block_id": row["block_id"],
            "outcome": row["outcome"],
            "raw_words": json.loads(row["raw_words_json"]),
            "value": _counter_value(row), "unit": row["unit"],
            "definition_source": row["definition_source"],
            "decoder_version": row["decoder_version"],
            "response_received_at": row["response_received_at"]}


def _new_run(row):
    return {"start": row, "end": row, "difference": Decimal("0"), "count": 1}


def _counter_value(row):
    return json.loads(row["value_json"]) if row["value_json"] is not None else None


def _segment(run, state):
    if run is None:
        return None
    start, end = run["start"], run["end"]
    return {
        "start": {"block_id": start["block_id"],
                  "snapshot_id": start["snapshot_id"],
                  "value": _counter_value(start),
                  "raw_words": json.loads(start["raw_words_json"]),
                  "unit": start["unit"],
                  "observed_at": start["response_received_at"] or start["completed_at"]},
        "end": {"block_id": end["block_id"],
                "snapshot_id": end["snapshot_id"],
                "value": _counter_value(end),
                "raw_words": json.loads(end["raw_words_json"]),
                "unit": end["unit"],
                "observed_at": end["response_received_at"] or end["completed_at"]},
        "state": state or "observed_increment_semantics_unverified",
        "difference": str(run["difference"]),
        "reset_timezone_status": RESET_TIMEZONE_STATUS,
        "reset_timezone_note": RESET_TIMEZONE_NOTE,
        "confirmed_inverter_local_reset_boundary": False,
        "continuity": {
            "status": ("observed_samples_no_reset" if run["count"] > 1
                       else "single_observation"),
            "observation_count": run["count"],
            "continuous_increment_verified": False,
            "note": CONTINUITY_NOTE,
        },
        "note": ("observed increment only; endpoint semantics unverified"
                 if state is None else
                 "no increment counted across this segment"),
    }


def resolve_interval(database, start, end):
    if start is not None and end is not None:
        return start, end
    db = open_read_only(database)
    try:
        first, last = db.execute(
            "SELECT MIN(started_at), MAX(started_at) FROM cycles").fetchone()
    finally:
        db.close()
    return start or first, end or last


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--start", help="inclusive UTC ISO interval start")
    parser.add_argument("--end", help="inclusive UTC ISO interval end")
    parser.add_argument("--output")
    parser.add_argument("--anomalies",
                        help="write the complete anomaly export to this path")
    args = parser.parse_args()
    start, end = resolve_interval(args.database, args.start, args.end)
    start = parse_time(start).isoformat()
    end = parse_time(end).isoformat()
    if parse_time(start) >= parse_time(end):
        raise SystemExit("Interval end must be after start")
    settings = load_settings(args.config)
    if not settings.devices:
        raise SystemExit("No configured devices")
    report = {
        "provenance": {
            "source": "persisted SQLite evidence",
            "read_only": True,
            "snapshot": "one deferred read transaction per device",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "device_labels": "positional; no serials or network identifiers",
            "analysis_version": ANALYSIS_VERSION,
            "interval": {"start": start, "end": end},
            "classification": ("diagnostic; no value is promoted to production "
                               "qualification or energy integration"),
            "qualification": ("every aggregate here is diagnostic. Production "
                              "measurement eligibility, mask policy, integration "
                              "window and the graphical energy endpoint are "
                              "unchanged; mask-unsupported words are reported as "
                              "observations, never as qualified inputs"),
        },
        "methodology": {
            "analysis_version": ANALYSIS_VERSION,
            "state_mapping": {
                str(code): definition["category"]
                for code, definition in STATE_LABELS.items()},
            "state_mapping_sources": {
                str(code): definition["source"]
                for code, definition in STATE_LABELS.items()},
            "power_bins_w": [
                {"label": label, "low_exclusive": low,
                 "high_inclusive": (None if math.isinf(high) else high)}
                for label, low, high in POWER_BINS],
            "units": {"active_power": "W", "reactive_power": "var",
                      "apparent_power": "VA", "nonactive_magnitude": "VA",
                      "voltage": "V", "current": "A", "pf": "1"},
            "state_grouping": ("same persisted cycle only; a missing state "
                               "observation is state_not_observed and is never "
                               "carried forward, interpolated or inferred"),
            "unknown_states": ("only documented codes are mapped; other codes "
                               "remain unknown_code_N and are not interpreted"),
            "eligibility": ("mask-supported and measurement-qualified values "
                            "are separated from diagnostic-only observations; "
                            "no production policy is changed"),
            "counter_policy": (
                "endpoint differences are not verified continuous increments; "
                "the inverter daily-reset timezone is unresolved and UTC "
                "acquisition dates are only a comparison basis"),
            "limitations": [
                "blocks are sequential, not simultaneous",
                "a zero total Q or low power factor is not automatically a "
                "measurement failure",
                "unsigned non-active magnitude is not signed reactive power",
                "operating-state transitions between polls are not observed",
            ],
        },
        "devices": {},
        "anomalies": {},
    }
    exports = {}
    for index, device in enumerate(settings.devices, 1):
        label = f"device_{index}"
        result, anomalies = analyze(
            args.database, device.id, start, end, device.poll_interval,
            getattr(device, "firmware", "") or "")
        result["identity"]["device_label"] = label
        report["devices"][label] = result
        export = anomalies.export()
        report["anomalies"][label] = export
        exports[label] = anomalies.full_export()
    output = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as stream:
            stream.write(output + "\n")
    else:
        print(output)
    anomaly_path = args.anomalies
    if anomaly_path is None and args.output:
        anomaly_path = args.output + ".anomalies.json"
    if anomaly_path:
        payload = {"provenance": report["provenance"], "devices": exports}
        with open(anomaly_path, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
