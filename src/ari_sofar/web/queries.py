"""Bounded read-only SQLite access. Each query opens an isolated RO connection."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sqlite3

from ari_sofar.diagnostics import (BLOCK_INTERPRETATIONS, MASK_DEFINITIONS,
                                   PLAN_BY_NAME, interpret_battery_total_power,
                                   supported_block_runs)
from ari_sofar.calculations import (CALCULATION_VERSION,
                                    ESTIMATED_REACTIVE_POWER_ASSUMPTION,
                                    EXPERIMENTAL_CALCULATION_ELIGIBILITY,
                                    EXPERIMENTAL_ELIGIBILITY,
                                    FORMULA_APPARENT_POWER,
                                    FORMULA_ESTIMATED_REACTIVE_POWER,
                                    FORMULA_NON_ACTIVE_POWER,
                                    FORMULA_PCC_APPARENT_POWER,
                                    FORMULA_PCC_APPARENT_POWER_DIRECT,
                                    FORMULA_PCC_ESTIMATED_REACTIVE_POWER,
                                    FORMULA_PCC_NON_ACTIVE,
                                    FORMULA_PCC_NON_ACTIVE_DIRECT,
                                    FORMULA_PCC_POWER_FACTOR,
                                    FORMULA_PCC_POWER_FACTOR_DIRECT,
                                    FORMULA_PCC_VOLTAGE_ESTIMATE,
                                    FORMULA_POWER_FACTOR,
                                    PCC_VOLTAGE_ESTIMATE_ASSUMPTION,
                                    apparent_power_va,
                                    estimated_reactive_power_var,
                                    experimental_pcc_voltage_estimate,
                                    is_finite_number,
                                    non_active_power_var,
                                    phase_power_sum, positive_rms_values,
                                    pq_vector_magnitude, pv_interface_total_power,
                                    signed_power_factor, integrate_signed_energy,
                                    total_power_difference, valid_rms_values)

PHASE_ACTIVE_POWER_NAMES = {
    "inverter_active_power_l1", "inverter_active_power_l2",
    "inverter_active_power_l3",
}
PHASES = ("l1", "l2", "l3")
UNVALIDATED_SOURCE_STATUSES = {
    "candidate", "documented_unverified", "unvalidated", "unverified",
    "legacy_unknown", "documented_candidate",
}
NON_AC_MASK_NAMES = {
    "inverter_operating_state",
}
DIRECT_PCC_VOLTAGE_PATTERNS = (
    "pcc_voltage_{phase}",
    "pcc_voltage_{phase}_reported",
    "pcc_voltage_reported_{phase}",
    "pcc_phase_voltage_{phase}",
)
# Explicitly bounded operating-state freshness for experimental PCC topology
# applicability. This is a research bound (documented in the operating-state
# acquisition investigation), not a manufacturer threshold.
PCC_OPERATING_STATE_MAX_AGE_SECONDS = 60.0
CALCULATED_HISTORY_PREFIXES = (
    "inverter_apparent_power_",
    "inverter_calculated_pf_",
    "inverter_non_active_power_",
    "inverter_estimated_reactive_power_",
    "pcc_voltage_estimated_",
    "pcc_apparent_power_",
    "pcc_calculated_pf_",
    "pcc_non_active_power_",
    "pcc_estimated_reactive_power_",
)


def is_calculated_channel(name):
    """True only for allowlisted authoritative backend calculation channels."""
    if not name:
        return False
    if name == "pv_interface_combined_power":
        return True
    return (name.startswith(CALCULATED_HISTORY_PREFIXES) and
            name.rsplit("_", 1)[-1] in PHASES)


MEASUREMENT_COLUMNS = """m.measurement_id,m.device_id,m.cycle_id,m.block_id,m.name,
 m.raw_address,m.raw_words_json,m.value,m.unit,m.decoder_version,m.semantic_status,
 m.validation_status,m.sign_status,m.catalogue_id,m.catalogue_version,
 m.request_started_at,m.response_received_at,m.communication_latency_ms,
 b.outcome AS communication_outcome,b.decode_outcome,b.storage_outcome,
 c.catalogue_compatibility_status"""
MEASUREMENT_KEYS = ("measurement_id", "device_id", "cycle_id", "block_id", "name",
                    "raw_address", "raw_words_json", "value", "unit", "decoder_version",
                    "semantic_status", "validation_status", "sign_status", "catalogue_id",
                    "catalogue_version", "request_started_at", "response_received_at",
                    "communication_latency_ms", "communication_outcome", "decode_outcome",
                    "storage_outcome", "catalogue_compatibility_status")


def _measurement(row):
    item = dict(zip(MEASUREMENT_KEYS, row))
    item["raw_words"] = json.loads(item.pop("raw_words_json"))
    return item


def _block(row):
    item = dict(row)
    item["raw_words"] = json.loads(item.pop("raw_words_json")) if item["raw_words_json"] is not None else None
    return item


def _annotate_ac_support(db, items, all_ac=False):
    """Use only the original response block's mask, never the current mask."""
    from .capability import AC_MASK_ADDRESS, AC_MASK_WORDS
    from ari_sofar.auxiliary import mask_supports

    ac_items = [m for m in items if m["block_id"] is not None and
                ("_reactive_power_" in m["name"] or all_ac and (
                    m["name"].startswith(("ac_", "inverter_", "pcc_")) and
                    m["name"] not in NON_AC_MASK_NAMES or
                    m["name"] == "power_factor_total_reported"))]
    ids = list({m["block_id"] for m in ac_items})
    if not ids:
        return
    blocks = {r[0]: {"start_address": r[1], "raw_words": r[2]} for r in db.execute(
        f"SELECT block_id,start_address,raw_words_json FROM blocks "
        f"WHERE block_id IN ({','.join('?' for _ in ids)})", ids)}
    for item in ac_items:
        block = blocks.get(item["block_id"])
        item["capability_status"] = "unknown"
        if not block or block["raw_words"] is None:
            continue
        words = json.loads(block["raw_words"])
        start = block["start_address"]
        offset = AC_MASK_ADDRESS - start
        if offset < 0 or offset + AC_MASK_WORDS > len(words):
            continue
        try:
            supported = mask_supports(tuple(words[offset:offset + AC_MASK_WORDS]),
                                      AC_MASK_ADDRESS, item["raw_address"])
        except ValueError:
            continue
        item["capability_status"] = "supported" if supported else "unsupported"
        if not supported and item["name"] in PHASE_ACTIVE_POWER_NAMES:
            # Diagnostic presentation is limited to phase active power. The
            # original mask bit remains unsupported; no reactive-power register
            # is promoted by this path.
            item["diagnostic_display"] = True
            item["diagnostic_reason"] = (
                "mask_unsupported_phase_active_power; "
                "diagnostic arithmetic only, not independently validated")


def calculation_inputs(db, measurements):
    """Copy rows and annotate their own response mask before any derivation."""
    inputs = [dict(m) for m in measurements]
    _annotate_ac_support(db, inputs, all_ac=True)
    return inputs


def _source_qualification(item):
    if not item:
        return None
    if (item.get("source") == "diagnostic" or
            item.get("diagnostic_kind") == "diagnostic" or
            item.get("diagnostic_display") is True or
            item.get("diagnostic_only") is True):
        return "diagnostic"
    if item.get("not_calculation_eligible") is True:
        return "not_calculation_eligible"
    if item.get("capability_status") == "unknown":
        return "capability_unknown"
    for key in ("semantic_status", "validation_status"):
        status = item.get(key)
        if isinstance(status, str) and status in UNVALIDATED_SOURCE_STATUSES:
            return "unvalidated"
    return None


def _source_entry(item):
    qualification = _source_qualification(item)
    return {
        "measurement_id": item.get("measurement_id"),
        "block_id": item.get("block_id"),
        "cycle_id": item.get("cycle_id"),
        "name": item["name"],
        "channel": item["name"],
        "raw_address": item.get("raw_address"),
        "register_address": item.get("raw_address"),
        "value": item.get("value"),
        "unit": item.get("unit"),
        "response_received_at": item.get("response_received_at"),
        "sign_status": item.get("sign_status"),
        "capability_status": item.get("capability_status"),
        "semantic_status": item.get("semantic_status"),
        "validation_status": item.get("validation_status"),
        "catalogue_id": item.get("catalogue_id"),
        "catalogue_version": item.get("catalogue_version"),
        "decoder_version": item.get("decoder_version"),
        "source_qualification": qualification,
        "qualified": qualification is not None,
    }


def _qualification_summary(source_entries):
    summary = []
    for source in source_entries:
        summary.append({
            "name": source.get("name"),
            "channel": source.get("channel", source.get("name")),
            "measurement_id": source.get("measurement_id"),
            "block_id": source.get("block_id"),
            "raw_address": source.get("raw_address"),
            "value": source.get("value"),
            "unit": source.get("unit"),
            "response_received_at": source.get("response_received_at"),
            "qualified": bool(source.get("qualified")),
            "qualification": source.get("source_qualification"),
            "capability_status": source.get("capability_status"),
            "semantic_status": source.get("semantic_status"),
            "validation_status": source.get("validation_status"),
        })
    return summary


def _same_recorded_sources(items):
    """Require exact same recorded block/cycle/device/timestamp when present."""
    if not items or any(item is None for item in items):
        return False
    block_ids = {item.get("block_id") for item in items}
    if None in block_ids or len(block_ids) != 1:
        return False
    for field in ("device_id", "cycle_id", "response_received_at"):
        values = [item.get(field) for item in items]
        present = [value for value in values if value is not None]
        if present and (len(present) != len(values) or len(set(present)) != 1):
            return False
    return True


def _usable_source(item):
    return (item is not None and
            item.get("capability_status") != "unsupported" and
            is_finite_number(item.get("value")))


def _same_identity_with_cycle(items):
    """Check device/cycle consistency without requiring a shared block time."""
    if not items or any(item is None for item in items):
        return False
    for field in ("device_id", "cycle_id"):
        values = [item.get(field) for item in items]
        present = [value for value in values if value is not None]
        if present and (len(present) != len(values) or len(set(present)) != 1):
            return False
    return True


def _as_datetime(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _operating_state_at_or_before(db, device_id, reference_time):
    """Latest persisted state observation at or before one cycle boundary."""
    if reference_time is None:
        return None
    row = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
        JOIN cycles c ON c.cycle_id=m.cycle_id
        LEFT JOIN blocks b ON b.block_id=m.block_id
        WHERE m.device_id=? AND m.name='inverter_operating_state'
          AND m.response_received_at IS NOT NULL
          AND m.response_received_at<=?
        ORDER BY m.response_received_at DESC,m.measurement_id DESC LIMIT 1""",
        (device_id, reference_time)).fetchone()
    return _measurement(row) if row is not None else None


def operating_state_timeline(db, device_id, min_reference, max_reference):
    """Bounded state observations needed to resolve a batch of cycles.

    Includes the latest observation at or before ``min_reference`` plus every
    observation up to ``max_reference``; never reads rows after the batch.
    """
    items = []
    seed = _operating_state_at_or_before(db, device_id, min_reference)
    if seed is not None:
        items.append(seed)
    rows = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
        JOIN cycles c ON c.cycle_id=m.cycle_id
        LEFT JOIN blocks b ON b.block_id=m.block_id
        WHERE m.device_id=? AND m.name='inverter_operating_state'
          AND m.response_received_at IS NOT NULL
          AND m.response_received_at>? AND m.response_received_at<=?
        ORDER BY m.response_received_at,m.measurement_id""",
        (device_id, min_reference, max_reference)).fetchall()
    items.extend(_measurement(row) for row in rows)
    timed = []
    for item in items:
        observed = _as_datetime(item.get("response_received_at"))
        if observed is not None:
            timed.append((observed, item))
    timed.sort(key=lambda pair: (pair[0], pair[1].get("measurement_id") or 0))
    return timed


def operating_state_for_reference(timeline, reference_time):
    """Latest state observation at or before a target cycle boundary."""
    reference = _as_datetime(reference_time)
    if reference is None or not timeline:
        return None
    low, high = 0, len(timeline)
    while low < high:
        middle = (low + high) // 2
        if timeline[middle][0] <= reference:
            low = middle + 1
        else:
            high = middle
    return timeline[low - 1][1] if low else None


def pcc_topology_applicability(state, electrical_sources, *, reference_time=None,
                               max_age_seconds=PCC_OPERATING_STATE_MAX_AGE_SECONDS):
    """Conservative grid-connected applicability for experimental PCC estimates.

    Accepts the most recent valid stored operating-state observation at or
    before the relevant measurement cycle, provided it is the documented
    grid-connected code 2 and no older than ``max_age_seconds``. Same-cycle
    state remains valid, but a separate state request is not required in every
    electrical cycle. EPS/off-grid, unknown, unsupported, future or stale state
    withholds the estimate rather than assuming topology.
    """
    base = {"max_state_age_seconds": max_age_seconds}
    if state is None:
        return {**base, "applicable": False,
                "reason": "operating_state_not_present"}
    if state.get("capability_status") == "unsupported":
        return {**base, "applicable": False,
                "reason": "operating_state_mask_unsupported"}
    if (state.get("source") == "diagnostic" or
            state.get("diagnostic_only") is True):
        return {**base, "applicable": False,
                "reason": "operating_state_diagnostic_only"}
    value = state.get("value")
    if not is_finite_number(value):
        return {**base, "applicable": False,
                "reason": "operating_state_invalid"}
    sources = list(electrical_sources)
    state_device = state.get("device_id")
    target_devices = {item.get("device_id") for item in sources
                      if item.get("device_id") is not None}
    if (state_device is not None and
            (len(target_devices) != 1 or state_device not in target_devices)):
        return {**base, "applicable": False, "reason": "device_or_cycle_mismatch",
                "operating_state": value}
    reference = _as_datetime(reference_time)
    if reference is None:
        source_times = [_as_datetime(item.get("response_received_at"))
                        for item in sources]
        source_times = [item for item in source_times if item is not None]
        if source_times:
            reference = max(source_times)
    state_time = _as_datetime(state.get("response_received_at"))
    if state_time is None:
        return {**base, "applicable": False, "reason": "operating_state_invalid"}
    source_cycles = {item.get("cycle_id") for item in sources
                     if item.get("cycle_id") is not None}
    state_cycle = state.get("cycle_id")
    same_cycle = len(source_cycles) == 1 and state_cycle in source_cycles
    common = {
        "operating_state": value,
        "measurement_id": state.get("measurement_id"),
        "block_id": state.get("block_id"),
        "cycle_id": state_cycle,
        "observation_cycle_id": state_cycle,
        "response_received_at": state.get("response_received_at"),
        "state_observed_at": state.get("response_received_at"),
        "state_relation": "same_cycle" if same_cycle else "prior_observation",
        "measurement_cycle_reference_at": (
            reference.isoformat() if reference is not None else None),
    }
    if not same_cycle and reference is not None and state_time > reference:
        return {**base, **common, "applicable": False,
                "reason": "operating_state_after_measurement"}
    if reference is None:
        return {**base, **common, "applicable": False,
                "reason": "operating_state_freshness_unknown"}
    age = max(0.0, (reference - state_time).total_seconds())
    common["state_age_seconds"] = age
    if value != 2:
        return {**base, **common, "applicable": False,
                "reason": "not_documented_grid_connected_state"}
    if age > max_age_seconds:
        return {**base, **common, "applicable": False,
                "reason": "operating_state_stale"}
    return {
        **base,
        **common,
        "applicable": True,
        "reason": "inverter_operating_state_grid_connected_within_freshness",
        "note": "Operating state is a separate timestamped block observation; "
                "the latest valid grid-connected observation at or before this "
                "measurement cycle is used within the explicit freshness bound. "
                "It is not an atomic sample with the AC block.",
    }


def _calculation_entry(*, value, unit, origin, quantity, formula, location,
                       source_location, assumption, source_entries, eligibility,
                       calculated=True, estimated=False, estimate_status=None,
                       extra=None):
    qualifications = _qualification_summary(source_entries)
    entry = {
        "value": value,
        "unit": unit,
        "origin": origin,
        "quantity": quantity,
        "formula": formula,
        "location": location,
        "source_location": source_location,
        "assumption": assumption,
        "sources": source_entries,
        "source_qualifications": qualifications,
        "source_qualified": any(item["qualified"] for item in qualifications),
        "calculation_eligibility": eligibility,
        "calculation_version": CALCULATION_VERSION,
        "calculation_origin": "calculated" if calculated else "estimated",
        "calculated": bool(calculated),
        "estimated": bool(estimated),
        "estimated_quantity": bool(estimated),
        "estimate_status": estimate_status or (
            "experimental_estimate" if estimated else "not_estimated"),
        "semantic_status": "calculated" if calculated else "estimated",
        "validation_status": "estimated" if estimated else "calculated",
    }
    if extra:
        entry.update(extra)
    return entry


def _pcc_topology_withheld_detail(topology):
    reason = topology.get("reason")
    state = topology.get("operating_state")
    age = topology.get("state_age_seconds")
    limit = topology.get("max_state_age_seconds")
    if reason == "operating_state_not_present":
        return ("No operating-state observation is available at or before "
                "this measurement cycle")
    if reason == "operating_state_mask_unsupported":
        return "The stored operating-state source is mask-declared unsupported"
    if reason == "operating_state_diagnostic_only":
        return "Only a diagnostic operating-state observation is available"
    if reason == "operating_state_invalid":
        return "The operating-state observation value is invalid or non-finite"
    if reason == "device_or_cycle_mismatch":
        return "Operating-state device identity does not match these measurements"
    if reason == "operating_state_after_measurement":
        return ("The only selected operating-state observation is after the "
                "relevant measurement cycle and is not substituted backwards")
    if reason == "not_documented_grid_connected_state":
        return (f"Operating state {state} is not the documented grid-connected "
                "state 2")
    if reason == "operating_state_stale":
        return (f"Operating-state observation is stale: age {age:.3f} s "
                f"exceeds the explicit {limit:g} s freshness bound")
    return f"Topology applicability not established ({reason})"


def _pcc_withheld_entries(phase, *, direct_basis, reason, category, detail,
                          source_entries, topology=None, missing_sources=None,
                          unsupported_sources=None, invalid_sources=None,
                          source_mismatch_sources=None,
                          direct_name=None):
    """Unavailable reconstructed PCC entries carrying the actual reason.

    No numeric value is fabricated. Each channel remains separately
    addressable so live tooltips and technical disclosures can distinguish
    missing inputs, unsupported/invalid sources, source mismatches, topology
    restrictions, incompatible states and stale state observations.
    """
    upper = phase.upper()
    withheld_meta = {
        "withheld": True,
        "withheld_reason": reason,
        "withheld_category": category,
        "withheld_detail": detail,
        "capability_status": "not_applicable",
    }
    if missing_sources:
        withheld_meta["missing_sources"] = list(missing_sources)
    if unsupported_sources:
        withheld_meta["unsupported_sources"] = list(unsupported_sources)
    if invalid_sources:
        withheld_meta["invalid_sources"] = list(invalid_sources)
    if source_mismatch_sources:
        withheld_meta["source_mismatch_sources"] = list(source_mismatch_sources)
    if topology is not None:
        withheld_meta["topology_applicability"] = topology
    if direct_name:
        withheld_meta["direct_pcc_voltage_source"] = direct_name
    entries = {}
    if direct_basis:
        voltage_extra = {
            "voltage_basis": "direct_reported_pcc_voltage",
            "voltage_source": direct_name,
            "signed_q_available": False,
        }
        entries[f"pcc_apparent_power_{phase}"] = _calculation_entry(
            value=None, unit="VA", origin="calculated",
            quantity="pcc_apparent_power",
            formula=FORMULA_PCC_APPARENT_POWER_DIRECT,
            location=f"PCC {upper}",
            source_location=(f"PCC {phase} (direct reported phase voltage "
                             "and PCC current, same AC block)"),
            assumption=("Direct reported PCC phase voltage multiplied by "
                        "co-located reported PCC phase current; PCC "
                        "measurement semantics remain provisional"),
            source_entries=source_entries,
            eligibility=EXPERIMENTAL_CALCULATION_ELIGIBILITY,
            calculated=True, estimated=False,
            extra={**voltage_extra, **withheld_meta})
        entries[f"pcc_calculated_pf_{phase}"] = _calculation_entry(
            value=None, unit="1", origin="calculated",
            quantity="pcc_power_factor",
            formula=FORMULA_PCC_POWER_FACTOR_DIRECT,
            location=f"PCC {upper}",
            source_location=(f"PCC {phase} (direct reported phase voltage, "
                             "PCC current and PCC active power, same AC block)"),
            assumption=("P_PCC / S_PCC from direct reported PCC voltage, PCC "
                        "current and signed PCC active power; unexpected |PF|>1 "
                        "preserved"),
            source_entries=source_entries,
            eligibility=EXPERIMENTAL_CALCULATION_ELIGIBILITY,
            calculated=True, estimated=False,
            extra={**voltage_extra, **withheld_meta})
        entries[f"pcc_non_active_power_{phase}"] = _calculation_entry(
            value=None, unit="VA", origin="calculated",
            quantity="pcc_non_active_power",
            formula=FORMULA_PCC_NON_ACTIVE_DIRECT,
            location=f"PCC {upper}",
            source_location=(f"PCC {phase} (direct reported phase voltage, "
                             "PCC current and PCC active power, same AC block)"),
            assumption=("N = sqrt((U*I)^2 - P^2); same-block co-located U, I "
                        "and P; magnitude only; sign unresolved; distortion "
                        "included"),
            source_entries=source_entries,
            eligibility=EXPERIMENTAL_CALCULATION_ELIGIBILITY,
            calculated=True, estimated=False,
            extra={**voltage_extra, **withheld_meta, "sign": "unresolved",
                   "sign_status": "unresolved", "signed_q_available": False})
        entries[f"pcc_estimated_reactive_power_{phase}"] = _calculation_entry(
            value=None, unit="var", origin="calculated_estimate",
            quantity="estimated_pcc_reactive_power_magnitude",
            formula=FORMULA_PCC_ESTIMATED_REACTIVE_POWER,
            location=f"PCC {upper}",
            source_location=(f"PCC {phase} (direct reported phase voltage, "
                             "PCC current and PCC active power, same AC block)"),
            assumption=ESTIMATED_REACTIVE_POWER_ASSUMPTION,
            source_entries=source_entries,
            eligibility=EXPERIMENTAL_ELIGIBILITY,
            calculated=True, estimated=True,
            estimate_status="experimental_sinusoidal_magnitude",
            extra={**voltage_extra, **withheld_meta, "sign": "unresolved",
                   "sign_status": "unresolved", "signed_q_available": False})
        return entries
    common_estimated = {
        "voltage_basis": "estimated_from_inverter_voltage",
        "signed_q_available": False,
    }
    entries[f"pcc_voltage_estimated_{phase}"] = _calculation_entry(
        value=None, unit="V", origin="estimated",
        quantity="pcc_voltage_estimate",
        formula=FORMULA_PCC_VOLTAGE_ESTIMATE,
        location=f"PCC {upper}",
        source_location=(f"PCC {phase} (experimental proxy from inverter AC "
                         f"{upper} voltage; grid-connected operating state "
                         "within freshness)"),
        assumption=PCC_VOLTAGE_ESTIMATE_ASSUMPTION,
        source_entries=source_entries,
        eligibility=EXPERIMENTAL_ELIGIBILITY,
        calculated=False, estimated=True,
        estimate_status="experimental_pcc_voltage_estimate",
        extra={**common_estimated, **withheld_meta,
               "sign_status": "not_applicable"})
    entries[f"pcc_apparent_power_{phase}"] = _calculation_entry(
        value=None, unit="VA", origin="calculated_estimate",
        quantity="pcc_apparent_power",
        formula=FORMULA_PCC_APPARENT_POWER,
        location=f"PCC {upper}",
        source_location=(f"PCC {phase} (experimental estimated phase voltage "
                         "from same-block inverter voltage × reported PCC current)"),
        assumption=(PCC_VOLTAGE_ESTIMATE_ASSUMPTION +
                    " S_PCC_est also assumes co-located PCC current and "
                    "same-block evidence."),
        source_entries=source_entries,
        eligibility=EXPERIMENTAL_ELIGIBILITY,
        calculated=True, estimated=True,
        estimate_status="experimental_pcc_voltage_estimate",
        extra={**common_estimated, **withheld_meta,
               "sign_status": "not_applicable"})
    entries[f"pcc_calculated_pf_{phase}"] = _calculation_entry(
        value=None, unit="1", origin="calculated_estimate",
        quantity="pcc_power_factor",
        formula=FORMULA_PCC_POWER_FACTOR,
        location=f"PCC {upper}",
        source_location=(f"PCC {phase} (experimental estimated phase voltage, "
                         "reported PCC current and PCC active power)"),
        assumption=("P_PCC / S_PCC_est from same-block PCC evidence and the "
                    "experimental PCC voltage estimate; unexpected |PF|>1 "
                    "preserved, never clamped"),
        source_entries=source_entries,
        eligibility=EXPERIMENTAL_ELIGIBILITY,
        calculated=True, estimated=True,
        estimate_status="experimental_pcc_voltage_estimate",
        extra={**common_estimated, **withheld_meta,
               "sign_status": "not_applicable"})
    entries[f"pcc_non_active_power_{phase}"] = _calculation_entry(
        value=None, unit="VA", origin="calculated_estimate",
        quantity="pcc_non_active_power",
        formula=FORMULA_PCC_NON_ACTIVE,
        location=f"PCC {upper}",
        source_location=(f"PCC {phase} (experimental estimated phase voltage, "
                         "reported PCC current and PCC active power)"),
        assumption=("N = sqrt((U*I)^2 - P^2); same-block co-located U, I and P; "
                    "magnitude only; sign unresolved; distortion included; "
                    "depends on experimental PCC voltage estimate"),
        source_entries=source_entries,
        eligibility=EXPERIMENTAL_ELIGIBILITY,
        calculated=True, estimated=True,
        estimate_status="experimental_pcc_voltage_estimate",
        extra={**common_estimated, **withheld_meta, "sign": "unresolved",
               "sign_status": "unresolved"})
    entries[f"pcc_estimated_reactive_power_{phase}"] = _calculation_entry(
        value=None, unit="var", origin="calculated_estimate",
        quantity="estimated_pcc_reactive_power_magnitude",
        formula=FORMULA_PCC_ESTIMATED_REACTIVE_POWER,
        location=f"PCC {upper}",
        source_location=(f"PCC {phase} (experimental estimated phase voltage, "
                         "reported PCC current and PCC active power)"),
        assumption=(ESTIMATED_REACTIVE_POWER_ASSUMPTION +
                    "; depends on experimental PCC voltage estimate"),
        source_entries=source_entries,
        eligibility=EXPERIMENTAL_ELIGIBILITY,
        calculated=True, estimated=True,
        estimate_status="experimental_sinusoidal_magnitude",
        extra={**common_estimated, **withheld_meta, "sign": "unresolved",
               "sign_status": "unresolved"})
    return entries


def _pcc_direct_voltage_name(evidence, phase):
    for pattern in DIRECT_PCC_VOLTAGE_PATTERNS:
        name = pattern.format(phase=phase)
        if name in evidence:
            return name
    return None


def derived(measurements, *, reference_time=None):
    """Only calculate explicitly co-located quantities; never reconcile measured totals.

    ``reference_time`` is the relevant measurement-cycle boundary used to bind
    historical operating-state freshness. It never comes from the live clock or
    a later cycle.
    """
    # Preserve unsupported decoded rows as evidence, but do not use them as
    # physical inputs to derived quantities (including phase sums).
    by_name = {m["name"]: m["value"] for m in measurements
               if m.get("capability_status") != "unsupported" and
               is_finite_number(m.get("value"))}
    evidence = {m["name"]: m for m in measurements}

    def sources(*names):
        return [_source_entry(evidence[name]) for name in names]

    def source_entry(name, role=None):
        value = dict(_source_entry(evidence[name]))
        if role:
            value["role"] = role
        return value

    out = {}
    for phase in PHASES:
        upper = phase.upper()
        # ---- inverter AC phase quantities ---------------------------------
        uv = evidence.get(f"ac_voltage_{phase}")
        iv = evidence.get(f"inverter_current_{phase}")
        pv = evidence.get(f"inverter_active_power_{phase}")
        voltage = by_name.get(f"ac_voltage_{phase}")
        current = by_name.get(f"inverter_current_{phase}")
        p = by_name.get(f"inverter_active_power_{phase}")
        rms_ok = (valid_rms_values(voltage, current) and
                  _same_recorded_sources([uv, iv]))
        if rms_ok:
            s = apparent_power_va(voltage, current,
                                  voltage_location=f"inverter {phase}",
                                  current_location=f"inverter {phase}")
            out[f"inverter_apparent_power_{phase}"] = {
                "value": s, "unit": "VA",
                "formula": FORMULA_APPARENT_POWER,
                "source_location": f"inverter AC {phase} (co-located U/I)",
                "calculation_eligibility": "calculation_eligible",
                "assumption": "Inverter AC voltage and inverter current are co-located",
                "sources": sources(f"ac_voltage_{phase}",
                                   f"inverter_current_{phase}")}
            diagnostic = evidence.get(f"inverter_active_power_{phase}")
            if (diagnostic and diagnostic.get("diagnostic_display") and
                    is_finite_number(diagnostic.get("value")) and
                    _same_recorded_sources([diagnostic, uv, iv])):
                diagnostic_p = diagnostic["value"]
                diagnostic_pf = signed_power_factor(diagnostic_p, s)
                out[f"inverter_diagnostic_pf_{phase}"] = {
                    "value": diagnostic_pf, "unit": "1",
                    "outside_expected_range": (diagnostic_pf is not None and
                                               abs(diagnostic_pf) > 1),
                    "diagnostic_only": True,
                    "not_calculation_eligible": True,
                    "capability_status": "unsupported",
                    "basis": "diagnostic_mask_unsupported_phase_active_power",
                    "formula": FORMULA_POWER_FACTOR,
                    "source_location": f"inverter AC {phase} (co-located U/I/P)",
                    "calculation_eligibility": "not_calculation_eligible",
                    "sources": sources(f"inverter_active_power_{phase}",
                                       f"ac_voltage_{phase}",
                                       f"inverter_current_{phase}"),
                    "assumption": ("Diagnostic P/S from mask-unsupported "
                                   "phase active power and co-located U/I; "
                                   "not physically validated"),
                }
                diagnostic_n = non_active_power_var(
                    voltage, current, diagnostic_p,
                    voltage_location=f"inverter {phase}",
                    current_location=f"inverter {phase}")
                out[f"inverter_diagnostic_non_active_power_{phase}"] = {
                    "value": diagnostic_n.value, "unit": "VA",
                    "sign": "unresolved",
                    "p_exceeds_s": diagnostic_n.p_exceeds_s,
                    "withheld_reason": diagnostic_n.withheld_reason,
                    "diagnostic_only": True,
                    "not_calculation_eligible": True,
                    "capability_status": "unsupported",
                    "basis": "diagnostic_mask_unsupported_phase_active_power",
                    "formula": FORMULA_NON_ACTIVE_POWER,
                    "source_location": f"inverter AC {phase} (co-located U/I/P)",
                    "calculation_eligibility": "not_calculation_eligible",
                    "sources": sources(f"inverter_active_power_{phase}",
                                       f"ac_voltage_{phase}",
                                       f"inverter_current_{phase}"),
                    "assumption": diagnostic_n.assumption,
                }
                diagnostic_q = estimated_reactive_power_var(
                    voltage, current, diagnostic_p,
                    voltage_location=f"inverter {phase}",
                    current_location=f"inverter {phase}")
                out[f"inverter_diagnostic_estimated_reactive_power_{phase}"] = (
                    _calculation_entry(
                        value=diagnostic_q.value, unit="var",
                        origin="calculated_estimate",
                        quantity="estimated_reactive_power_magnitude",
                        formula=FORMULA_ESTIMATED_REACTIVE_POWER,
                        location=f"inverter AC {upper}",
                        source_location=(f"inverter AC {phase} (co-located U/I/P; "
                                         "diagnostic mask-unsupported phase P)"),
                        assumption=diagnostic_q.assumption,
                        source_entries=[
                            source_entry(f"inverter_active_power_{phase}",
                                         "diagnostic_active_power"),
                            source_entry(f"ac_voltage_{phase}"),
                            source_entry(f"inverter_current_{phase}")],
                        eligibility="not_calculation_eligible",
                        calculated=True, estimated=True,
                        estimate_status="experimental_sinusoidal_magnitude",
                        extra={
                            "sign": "unresolved",
                            "sign_status": "unresolved",
                            "signed_q_available": False,
                            "p_exceeds_s": diagnostic_q.p_exceeds_s,
                            "withheld_reason": diagnostic_q.withheld_reason,
                            "diagnostic_only": True,
                            "not_calculation_eligible": True,
                            "capability_status": "unsupported",
                            "basis": "diagnostic_mask_unsupported_phase_active_power",
                        }))
            if (p is not None and pv and
                    _same_recorded_sources([pv, uv, iv])):
                pf = signed_power_factor(p, s)
                if pf is not None:
                    out[f"inverter_calculated_pf_{phase}"] = {"value": pf, "unit": "1",
                        "outside_expected_range": abs(pf) > 1,
                        "formula": FORMULA_POWER_FACTOR,
                        "source_location": f"inverter AC {phase} (co-located U/I/P)",
                        "calculation_eligibility": "calculation_eligible",
                        "sources": sources(f"inverter_active_power_{phase}",
                            f"ac_voltage_{phase}", f"inverter_current_{phase}"),
                        "assumption": "P/S from inverter-side voltage and current"}
                # Unsigned non-active magnitude, separate from any reported Q.
                n = non_active_power_var(voltage, current, p,
                                         voltage_location=f"inverter {phase}",
                                         current_location=f"inverter {phase}")
                entry = {"value": n.value, "unit": "VA", "sign": "unresolved",
                         "p_exceeds_s": n.p_exceeds_s,
                         "withheld_reason": n.withheld_reason,
                         "formula": FORMULA_NON_ACTIVE_POWER,
                         "source_location": f"inverter AC {phase} (co-located U/I/P)",
                         "calculation_eligibility": "calculation_eligible",
                         "sources": sources(f"inverter_active_power_{phase}",
                             f"ac_voltage_{phase}", f"inverter_current_{phase}"),
                         "assumption": n.assumption}
                q = by_name.get(f"inverter_reactive_power_{phase}")
                if (q is not None and
                        evidence[f"inverter_reactive_power_{phase}"]["block_id"] ==
                        evidence[f"ac_voltage_{phase}"]["block_id"]):
                    entry["reported_q_var"] = q
                    if n.value is not None:
                        tolerance = max(1.0, 0.02 * s)
                        entry["difference_from_abs_q_var"] = n.value - abs(q)
                        entry["classification"] = (
                            "reported_zero_with_material_n"
                            if abs(q) < 0.5 and n.value > tolerance else
                            "reported_q_exceeds_calculated_n"
                            if abs(q) > n.value + tolerance else
                            "within_calculated_magnitude")
                out[f"inverter_non_active_power_{phase}"] = entry
                estimated_q = estimated_reactive_power_var(
                    voltage, current, p,
                    voltage_location=f"inverter {phase}",
                    current_location=f"inverter {phase}")
                out[f"inverter_estimated_reactive_power_{phase}"] = (
                    _calculation_entry(
                        value=estimated_q.value, unit="var",
                        origin="calculated_estimate",
                        quantity="estimated_reactive_power_magnitude",
                        formula=FORMULA_ESTIMATED_REACTIVE_POWER,
                        location=f"inverter AC {upper}",
                        source_location=(f"inverter AC {phase} (same-block "
                                         "co-located U/I/P)"),
                        assumption=estimated_q.assumption,
                        source_entries=[
                            source_entry(f"inverter_active_power_{phase}"),
                            source_entry(f"ac_voltage_{phase}"),
                            source_entry(f"inverter_current_{phase}")],
                        eligibility=EXPERIMENTAL_ELIGIBILITY,
                        calculated=True, estimated=True,
                        estimate_status="experimental_sinusoidal_magnitude",
                        extra={
                            "sign": "unresolved",
                            "sign_status": "unresolved",
                            "signed_q_available": False,
                            "p_exceeds_s": estimated_q.p_exceeds_s,
                            "withheld_reason": estimated_q.withheld_reason,
                        }))
        # ---- experimental PCC phase reconstruction ------------------------
        direct_name = _pcc_direct_voltage_name(evidence, phase)
        pcc_i = evidence.get(f"pcc_current_{phase}")
        pcc_p = evidence.get(f"pcc_active_power_{phase}")
        state = evidence.get("inverter_operating_state")

        def pcc_sources(*names, include_state=False):
            entries = [source_entry(name) for name in names if name in evidence]
            if include_state and state is not None:
                entries.append(source_entry("inverter_operating_state",
                                            "topology_applicability"))
            return entries

        if direct_name is not None:
            direct = evidence[direct_name]
            direct_sources = pcc_sources(
                direct_name, f"pcc_current_{phase}",
                f"pcc_active_power_{phase}")
            # Direct reported PCC voltage strictly takes precedence: if it is
            # unusable or not co-located, no experimental estimate is substituted.
            if (_usable_source(direct) and is_finite_number(direct.get("value")) and
                    direct["value"] > 0 and pcc_i and pcc_p and
                    _usable_source(pcc_i) and _usable_source(pcc_p) and
                    _same_recorded_sources([direct, pcc_i, pcc_p]) and
                    positive_rms_values(direct["value"], pcc_i["value"])):
                u_value = direct["value"]
                i_value = pcc_i["value"]
                p_value = pcc_p["value"]
                s_value = apparent_power_va(
                    u_value, i_value, voltage_location=f"PCC {phase}",
                    current_location=f"PCC {phase}")
                base_sources = [
                    source_entry(direct_name, "direct_reported_pcc_voltage"),
                    source_entry(f"pcc_current_{phase}"),
                ]
                extra_base = {
                    "voltage_basis": "direct_reported_pcc_voltage",
                    "voltage_source": direct_name,
                    "signed_q_available": False,
                }
                out[f"pcc_apparent_power_{phase}"] = _calculation_entry(
                    value=s_value, unit="VA", origin="calculated",
                    quantity="pcc_apparent_power",
                    formula=FORMULA_PCC_APPARENT_POWER_DIRECT,
                    location=f"PCC {upper}",
                    source_location=(f"PCC {phase} (direct reported phase "
                                     "voltage and PCC current, same AC block)"),
                    assumption=("Direct reported PCC phase voltage multiplied "
                                "by co-located reported PCC phase current; PCC "
                                "measurement semantics remain provisional"),
                    source_entries=base_sources,
                    eligibility=EXPERIMENTAL_CALCULATION_ELIGIBILITY,
                    calculated=True, estimated=False,
                    extra=dict(extra_base))
                pf = signed_power_factor(p_value, s_value)
                if pf is not None:
                    out[f"pcc_calculated_pf_{phase}"] = _calculation_entry(
                        value=pf, unit="1", origin="calculated",
                        quantity="pcc_power_factor", formula=FORMULA_PCC_POWER_FACTOR_DIRECT,
                        location=f"PCC {upper}",
                        source_location=(f"PCC {phase} (direct reported phase "
                                         "voltage, PCC current and PCC active power, same AC block)"),
                        assumption=("P_PCC / S_PCC from direct reported PCC "
                                    "voltage, PCC current and signed PCC active "
                                    "power; unexpected |PF|>1 preserved"),
                        source_entries=base_sources + [
                            source_entry(f"pcc_active_power_{phase}")],
                        eligibility=EXPERIMENTAL_CALCULATION_ELIGIBILITY,
                        calculated=True, estimated=False,
                        extra={**extra_base, "outside_expected_range": abs(pf) > 1})
                n = non_active_power_var(
                    u_value, i_value, p_value,
                    voltage_location=f"PCC {phase}",
                    current_location=f"PCC {phase}")
                out[f"pcc_non_active_power_{phase}"] = _calculation_entry(
                    value=n.value, unit="VA", origin="calculated",
                    quantity="pcc_non_active_power", formula=FORMULA_PCC_NON_ACTIVE_DIRECT,
                    location=f"PCC {upper}",
                    source_location=(f"PCC {phase} (direct reported phase "
                                     "voltage, PCC current and PCC active power, same AC block)"),
                    assumption=n.assumption,
                    source_entries=base_sources + [
                        source_entry(f"pcc_active_power_{phase}")],
                    eligibility=EXPERIMENTAL_CALCULATION_ELIGIBILITY,
                    calculated=True, estimated=False,
                    extra={**extra_base, "sign": "unresolved",
                           "sign_status": "unresolved",
                           "p_exceeds_s": n.p_exceeds_s,
                           "withheld_reason": n.withheld_reason})
                q_n = estimated_reactive_power_var(
                    u_value, i_value, p_value,
                    voltage_location=f"PCC {phase}",
                    current_location=f"PCC {phase}")
                out[f"pcc_estimated_reactive_power_{phase}"] = _calculation_entry(
                    value=q_n.value, unit="var", origin="calculated_estimate",
                    quantity="estimated_pcc_reactive_power_magnitude",
                    formula=FORMULA_PCC_ESTIMATED_REACTIVE_POWER,
                    location=f"PCC {upper}",
                    source_location=(f"PCC {phase} (direct reported phase "
                                     "voltage, PCC current and PCC active power, same AC block)"),
                    assumption=q_n.assumption,
                    source_entries=base_sources + [
                        source_entry(f"pcc_active_power_{phase}")],
                    eligibility=EXPERIMENTAL_ELIGIBILITY,
                    calculated=True, estimated=True,
                    estimate_status="experimental_sinusoidal_magnitude",
                    extra={**extra_base, "sign": "unresolved",
                           "sign_status": "unresolved",
                           "p_exceeds_s": q_n.p_exceeds_s,
                           "withheld_reason": q_n.withheld_reason})
                continue
            # Direct source unusable: withhold all direct-derived quantities
            # with the exact reason; never substitute the experimental proxy.
            missing = [name for name in (f"pcc_current_{phase}",
                                         f"pcc_active_power_{phase}")
                       if evidence.get(name) is None]
            unsupported = [name for name in (direct_name, f"pcc_current_{phase}",
                                             f"pcc_active_power_{phase}")
                           if evidence.get(name) is not None and
                           evidence[name].get("capability_status") == "unsupported"]
            invalid = [name for name in (direct_name, f"pcc_current_{phase}",
                                         f"pcc_active_power_{phase}")
                       if evidence.get(name) is not None and
                       evidence[name].get("capability_status") != "unsupported" and
                       not is_finite_number(evidence[name].get("value"))]
            zero_rms = []
            if (pcc_i is not None and is_finite_number(pcc_i.get("value")) and
                    pcc_i["value"] <= 0):
                zero_rms.append(f"pcc_current_{phase}")
            if (is_finite_number(direct.get("value")) and
                    direct["value"] <= 0):
                zero_rms.append(direct_name)
            mismatch = []
            if (not missing and not unsupported and not invalid and
                    not zero_rms and not _same_recorded_sources(
                        [direct, pcc_i, pcc_p])):
                mismatch = [direct_name, f"pcc_current_{phase}",
                            f"pcc_active_power_{phase}"]
            if direct.get("capability_status") == "unsupported" or (
                    unsupported and direct_name in unsupported):
                reason, category = "direct_pcc_voltage_unsupported", "unsupported_source"
                detail = (f"Direct reported PCC voltage {direct_name} is "
                          "mask-declared unsupported; no proxy is substituted")
                unsupported = [direct_name]
            elif not is_finite_number(direct.get("value")) or direct["value"] <= 0:
                reason, category = "direct_pcc_voltage_invalid", "invalid_source"
                detail = (f"Direct reported PCC voltage {direct_name} is "
                          "missing, non-finite or non-positive; no proxy is substituted")
                invalid = [direct_name]
            elif unsupported:
                reason, category = ("unsupported_source_input",
                                    "unsupported_source")
                detail = ("Unsupported source evidence (capability mask): " +
                          ", ".join(unsupported))
            elif missing:
                reason, category = "missing_required_input", "missing_input"
                detail = "Missing required input evidence: " + ", ".join(missing)
            elif invalid:
                reason, category = "invalid_source_input", "invalid_source"
                detail = "Invalid or non-finite source evidence: " + ", ".join(invalid)
            elif zero_rms:
                reason, category = ("invalid_or_nonpositive_rms_input",
                                    "invalid_source")
                detail = ("Zero, negative or non-finite RMS source evidence: " +
                          ", ".join(zero_rms))
            else:
                reason, category = ("direct_pcc_voltage_not_colocated",
                                    "source_mismatch")
                detail = ("Direct PCC voltage and PCC current/active power do "
                          "not share one recorded device/cycle/block/timestamp")
            out.update(_pcc_withheld_entries(
                phase, direct_basis=True, reason=reason, category=category,
                detail=detail, source_entries=direct_sources,
                missing_sources=missing, unsupported_sources=unsupported,
                invalid_sources=invalid, source_mismatch_sources=mismatch,
                direct_name=direct_name))
            continue
        # No direct PCC voltage: estimate only under valid applicability.
        source_names = (f"ac_voltage_{phase}", f"pcc_current_{phase}",
                        f"pcc_active_power_{phase}")
        uv = evidence.get(source_names[0])
        present_sources = pcc_sources(*source_names, include_state=True)
        missing, unsupported, invalid, rms_invalid = [], [], [], []
        for name in source_names:
            item = evidence.get(name)
            if item is None:
                missing.append(name)
                continue
            if item.get("capability_status") == "unsupported":
                unsupported.append(name)
                continue
            if not is_finite_number(item.get("value")):
                invalid.append(name)
                continue
            if name in (source_names[0], source_names[1]) and item["value"] <= 0:
                rms_invalid.append(name)
        mismatch = []
        if not (missing or unsupported or invalid or rms_invalid):
            if not _same_recorded_sources([uv, pcc_i, pcc_p]):
                mismatch = list(source_names)
        if missing:
            reason, category = "missing_required_input", "missing_input"
            detail = "Missing required input evidence: " + ", ".join(missing)
        elif unsupported:
            reason, category = "unsupported_source_input", "unsupported_source"
            detail = ("Unsupported source evidence (capability mask): " +
                      ", ".join(unsupported))
        elif invalid:
            reason, category = "invalid_source_input", "invalid_source"
            detail = "Invalid or non-finite source evidence: " + ", ".join(invalid)
        elif rms_invalid:
            reason, category = ("invalid_or_nonpositive_rms_input",
                                "invalid_source")
            detail = ("Zero, negative or non-finite RMS source evidence: " +
                      ", ".join(rms_invalid))
        elif mismatch:
            reason, category = "source_evidence_not_colocated", "source_mismatch"
            detail = ("Source measurements do not share the same recorded "
                      "device/cycle/block/timestamp: " + ", ".join(mismatch))
        else:
            reason = category = detail = None
        if reason:
            out.update(_pcc_withheld_entries(
                phase, direct_basis=False, reason=reason, category=category,
                detail=detail, source_entries=present_sources,
                missing_sources=missing, unsupported_sources=unsupported,
                invalid_sources=invalid + rms_invalid,
                source_mismatch_sources=mismatch))
            continue
        topology = pcc_topology_applicability(
            state, [uv, pcc_i, pcc_p], reference_time=reference_time)
        if not topology["applicable"]:
            topo_reason = topology["reason"]
            category = ("stale_state" if topo_reason == "operating_state_stale"
                        else "topology_restriction")
            out.update(_pcc_withheld_entries(
                phase, direct_basis=False, reason=topo_reason,
                category=category,
                detail=_pcc_topology_withheld_detail(topology),
                source_entries=present_sources, topology=topology))
            continue
        u_value = experimental_pcc_voltage_estimate(uv["value"])
        if u_value is None:
            out.update(_pcc_withheld_entries(
                phase, direct_basis=False,
                reason="invalid_source_input", category="invalid_source",
                detail="Inverter phase voltage is not a usable positive RMS value",
                source_entries=present_sources, topology=topology,
                invalid_sources=[f"ac_voltage_{phase}"]))
            continue
        voltage_sources = [
            source_entry(f"ac_voltage_{phase}", "estimated_voltage_proxy"),
            source_entry(f"pcc_current_{phase}", "pcc_phase_evidence"),
            source_entry(f"pcc_active_power_{phase}", "pcc_phase_evidence"),
            source_entry("inverter_operating_state", "topology_applicability"),
        ]
        out[f"pcc_voltage_estimated_{phase}"] = _calculation_entry(
            value=u_value, unit="V", origin="estimated",
            quantity="pcc_voltage_estimate",
            formula=FORMULA_PCC_VOLTAGE_ESTIMATE,
            location=f"PCC {upper}",
            source_location=(f"PCC {phase} (experimental proxy from inverter "
                             f"AC {upper} voltage; grid-connected operating "
                             "state within freshness)"),
            assumption=PCC_VOLTAGE_ESTIMATE_ASSUMPTION,
            source_entries=voltage_sources,
            eligibility=EXPERIMENTAL_ELIGIBILITY,
            calculated=False, estimated=True,
            estimate_status="experimental_pcc_voltage_estimate",
            extra={
                "calculated": False,
                "calculation_origin": "estimated",
                "sign_status": "not_applicable",
                "voltage_basis": "estimated_from_inverter_voltage",
                "topology_applicability": topology,
                "sources": voltage_sources,
            })
        i_value = pcc_i["value"]
        topology_s = topology
        s_sources = [
            source_entry(f"ac_voltage_{phase}", "estimated_voltage_proxy"),
            source_entry(f"pcc_current_{phase}"),
            source_entry(f"pcc_active_power_{phase}", "pcc_phase_evidence"),
            source_entry("inverter_operating_state", "topology_applicability"),
        ]
        s_value = apparent_power_va(
            u_value, i_value, voltage_location=f"PCC {phase}",
            current_location=f"PCC {phase}")
        common_estimated = {
            "sign_status": "not_applicable",
            "voltage_basis": "estimated_from_inverter_voltage",
            "topology_applicability": topology_s,
            "signed_q_available": False,
        }
        out[f"pcc_apparent_power_{phase}"] = _calculation_entry(
            value=s_value, unit="VA", origin="calculated_estimate",
            quantity="pcc_apparent_power",
            formula=FORMULA_PCC_APPARENT_POWER,
            location=f"PCC {upper}",
            source_location=(f"PCC {phase} (experimental estimated phase voltage "
                             "from same-block inverter voltage × reported PCC current)"),
            assumption=(PCC_VOLTAGE_ESTIMATE_ASSUMPTION +
                        " S_PCC_est also assumes co-located PCC current and same-block evidence."),
            source_entries=s_sources,
            eligibility=EXPERIMENTAL_ELIGIBILITY,
            calculated=True, estimated=True,
            estimate_status="experimental_pcc_voltage_estimate",
            extra=dict(common_estimated))
        p_value = pcc_p["value"]
        topology_p = topology
        p_sources = s_sources
        common_estimated_p = {
            **common_estimated,
            "topology_applicability": topology_p,
        }
        pf = signed_power_factor(p_value, s_value)
        if pf is not None:
            out[f"pcc_calculated_pf_{phase}"] = _calculation_entry(
                value=pf, unit="1", origin="calculated_estimate",
                quantity="pcc_power_factor", formula=FORMULA_PCC_POWER_FACTOR,
                location=f"PCC {upper}",
                source_location=(f"PCC {phase} (experimental estimated phase "
                                 "voltage, reported PCC current and PCC active power)"),
                assumption=("P_PCC / S_PCC_est from same-block PCC evidence and "
                            "the experimental PCC voltage estimate; unexpected "
                            "|PF|>1 preserved, never clamped"),
                source_entries=p_sources,
                eligibility=EXPERIMENTAL_ELIGIBILITY,
                calculated=True, estimated=True,
                estimate_status="experimental_pcc_voltage_estimate",
                extra={**common_estimated_p, "outside_expected_range": abs(pf) > 1})
        n = non_active_power_var(
            u_value, i_value, p_value,
            voltage_location=f"PCC {phase}",
            current_location=f"PCC {phase}")
        out[f"pcc_non_active_power_{phase}"] = _calculation_entry(
            value=n.value, unit="VA", origin="calculated_estimate",
            quantity="pcc_non_active_power", formula=FORMULA_PCC_NON_ACTIVE,
            location=f"PCC {upper}",
            source_location=(f"PCC {phase} (experimental estimated phase "
                             "voltage, reported PCC current and PCC active power)"),
            assumption=n.assumption + "; depends on experimental PCC voltage estimate",
            source_entries=p_sources,
            eligibility=EXPERIMENTAL_ELIGIBILITY,
            calculated=True, estimated=True,
            estimate_status="experimental_pcc_voltage_estimate",
            extra={**common_estimated_p, "sign": "unresolved",
                   "p_exceeds_s": n.p_exceeds_s,
                   "withheld_reason": n.withheld_reason})
        q_n = estimated_reactive_power_var(
            u_value, i_value, p_value,
            voltage_location=f"PCC {phase}",
            current_location=f"PCC {phase}")
        out[f"pcc_estimated_reactive_power_{phase}"] = _calculation_entry(
            value=q_n.value, unit="var", origin="calculated_estimate",
            quantity="estimated_pcc_reactive_power_magnitude",
            formula=FORMULA_PCC_ESTIMATED_REACTIVE_POWER,
            location=f"PCC {upper}",
            source_location=(f"PCC {phase} (experimental estimated phase "
                             "voltage, reported PCC current and PCC active power)"),
            assumption=q_n.assumption + "; depends on experimental PCC voltage estimate",
            source_entries=p_sources,
            eligibility=EXPERIMENTAL_ELIGIBILITY,
            calculated=True, estimated=True,
            estimate_status="experimental_sinusoidal_magnitude",
            extra={**common_estimated_p, "sign": "unresolved",
                   "p_exceeds_s": q_n.p_exceeds_s,
                   "withheld_reason": q_n.withheld_reason})
    # Inverter/PCC phase sums preserve the existing reported-only rule.
    for location in ("inverter", "pcc"):
        for quantity in ("active", "reactive"):
            keys = [f"{location}_{quantity}_power_{phase}" for phase in PHASES]
            if (all(key in by_name for key in keys) and
                    len({evidence[key]["block_id"] for key in keys}) == 1 and
                    evidence[keys[0]]["block_id"] is not None):
                total = phase_power_sum(by_name[key] for key in keys)
                out[f"{location}_{quantity}_phase_sum"] = {"value": total,
                    "unit": "W" if quantity == "active" else "var",
                    "formula": ("ΣP = P_L1 + P_L2 + P_L3" if quantity == "active"
                                else "ΣQ = Q_L1 + Q_L2 + Q_L3"),
                    "source_location": f"{location} AC phases L1-L3 (same block)",
                    "calculation_eligibility": "calculation_eligible",
                    "sources": sources(*keys), "assumption": "Sum of three reported phases"}
                reported = by_name.get(f"{location}_{quantity}_power_total")
                if (reported is not None and
                        evidence[f"{location}_{quantity}_power_total"]["block_id"] ==
                        evidence[keys[0]]["block_id"]):
                    out[f"{location}_{quantity}_difference"] = {
                        "value": total_power_difference(total, reported),
                        "unit": "W" if quantity == "active" else "var",
                        "formula": ("ΔP = phase sum − reported total" if quantity == "active"
                                    else "ΔQ = phase sum − reported total"),
                        "source_location": f"{location} AC phases L1-L3 and total (same block)",
                        "calculation_eligibility": "calculation_eligible",
                        "sources": sources(*keys, f"{location}_{quantity}_power_total"),
                        "assumption": "Phase sum minus independently reported total"}
    # Total P/Q/S consistency: compare only same-block reported values. This
    # never repairs a zero word and never replaces the reported apparent power.
    p_total = by_name.get("inverter_active_power_total")
    q_total = by_name.get("inverter_reactive_power_total")
    s_total = by_name.get("inverter_apparent_power_total_reported")
    if (p_total is not None and q_total is not None and
            evidence["inverter_active_power_total"]["block_id"] is not None and
            evidence["inverter_active_power_total"]["block_id"] ==
            evidence["inverter_reactive_power_total"]["block_id"]):
        s_from_pq = pq_vector_magnitude(p_total, q_total)
        out["inverter_apparent_power_total_from_pq"] = {
            "value": s_from_pq, "unit": "VA",
            "quantity": "pq_vector_magnitude",
            "formula": "S_PQ = √(P² + Q²)",
            "source_location": "inverter AC total P/Q (same block)",
            "calculation_eligibility": "comparison_only_not_apparent_power",
            "sources": sources("inverter_active_power_total",
                               "inverter_reactive_power_total"),
            "assumption": "sqrt(P^2+Q^2) from same-block reported totals; a P/Q "
                          "vector magnitude, not automatically total RMS apparent power"}
        if (s_total is not None and
                evidence["inverter_apparent_power_total_reported"]["block_id"] ==
                evidence["inverter_active_power_total"]["block_id"]):
            difference = s_total - s_from_pq
            out["inverter_total_power_triangle"] = {
                "reported_s_va": s_total, "s_from_pq_va": s_from_pq,
                "difference_va": difference,
                "difference_fraction": (abs(difference) / max(s_total, s_from_pq)
                                        if max(s_total, s_from_pq) > 0 else None),
                "reported_s_zero_with_nonzero_p": s_total == 0 and p_total != 0,
                "formula": "ΔS = reported S − √(P² + Q²)",
                "source_location": "inverter AC total P/Q/S (same block)",
                "calculation_eligibility": "comparison_only_not_apparent_power",
                "sources": sources("inverter_active_power_total",
                                   "inverter_reactive_power_total",
                                   "inverter_apparent_power_total_reported"),
                "assumption": "Reported apparent power minus the P/Q vector magnitude "
                              "sqrt(P^2+Q^2); no reconciliation"}
    if ("pv1_power" in by_name and "pv2_power" in by_name and
            evidence["pv1_power"]["block_id"] is not None and
            evidence["pv1_power"]["block_id"] == evidence["pv2_power"]["block_id"]):
        out["pv_interface_combined_power"] = {"value": pv_interface_total_power(
            (by_name["pv1_power"], by_name["pv2_power"])), "unit": "W",
            "formula": "P_total = P_PV1 + P_PV2",
            "source_location": "DC input PV1 and PV2 (same block)",
            "calculation_eligibility": "calculation_eligible",
            "sources": sources("pv1_power", "pv2_power"),
            "assumption": "Sum of two PV-interface power channels; not solar attribution"}
    return out

class EvidenceQueries:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    def auxiliary_snapshots(self, device_id, limit=30):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                """SELECT * FROM auxiliary_snapshots WHERE device_id=?
                   ORDER BY started_at DESC,snapshot_id DESC LIMIT ?""",
                 (device_id, limit))]

    METADATA_VALUES = ("general_capability_mask", "modbus_protocol_version",
                       "system_info_capability_mask", "hardware_version",
                       "communication_chip_firmware", "dsp_master_firmware",
                       "dsp_slave_firmware", "internal_measurement_mask",
                       "inverter_rated_power", "bms_manufacturer", "bms_version",
                       "bms_cell_type", "bms_pack_layout", "bms_alarms",
                       "battery_cycle_count", "battery_power_total_raw",
                       "battery_capacity_total", "battery_soh_total",
                       "battery_charging_voltage", "battery_undervoltage_protection",
                       "battery_minimum_discharge_voltage",
                       "battery_max_charge_current", "battery_max_discharge_current",
                       "battery_configured_capacity_ah", "battery_rated_voltage",
                       "battery_config_cell_type", "battery_eps_buffer",
                       "battery_charge_total_lifetime",
                       "battery_discharge_total_lifetime", "bms_online_groups")

    def latest_metadata(self, device_id, configured_serial=""):
        """A last-successful summary; never return a serial or raw identifier.

        Each value keeps the snapshot it came from. This is a per-parameter
        last-known view; derived quantities that need one equipment state must
        use ``battery_capacity_evidence`` instead.
        """
        permitted = self.METADATA_VALUES
        with self.connect() as db:
            attempt = db.execute("""SELECT snapshot_id,started_at,completed_at,discovery_status
                FROM auxiliary_snapshots WHERE device_id=? AND kind='device_metadata'
                ORDER BY started_at DESC LIMIT 1""", (device_id,)).fetchone()
            rows = db.execute("""SELECT b.parameter_id,b.start_address,b.response_received_at,
                b.raw_words_json,
                v.value_json,v.unit,v.interpretation,v.semantic_status,v.definition_source,v.decoder_version,
                s.snapshot_id,s.completed_at,s.catalogue_id,s.catalogue_version
                FROM auxiliary_blocks b
                JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE s.device_id=? AND s.kind='device_metadata'
                AND s.discovery_status='completed' AND b.outcome='success'
                AND b.decode_outcome='success'
                ORDER BY b.response_received_at DESC,b.block_id DESC""", (device_id,)).fetchall()
            values = {}
            serial_observed = False
            serial_matches = None
            for row in rows:
                name = row["parameter_id"]
                if name == "inverter_serial_14":
                    if not serial_observed:
                        serial_observed = True
                        if configured_serial and configured_serial not in ("Not configured", "Not verified"):
                            serial_matches = json.loads(row["value_json"]) == configured_serial
                    continue
                if name not in permitted or name in values:
                    continue
                values[name] = self._metadata_value(row)
            return {"values": values,
                    "last_attempt_at": (attempt["completed_at"] or attempt["started_at"]
                                        if attempt else None),
                    "attempt": dict(attempt) if attempt else None,
                    "serial_observed": serial_observed,
                    "serial_matches_config": serial_matches}

    @staticmethod
    def _metadata_value(row):
        value = json.loads(row["value_json"])
        interpretation = row["interpretation"]
        # Targeted research snapshots store multi-field/structured payloads while
        # retaining the documented parameter_id. Expose the matching decoded
        # candidate to legacy scalar readers without changing raw block words.
        if isinstance(value, dict) and isinstance(value.get("fields"), dict):
            keys = row.keys() if hasattr(row, "keys") else ()
            parameter_id = row["parameter_id"] if "parameter_id" in keys else None
            field = value["fields"].get(parameter_id)
            if field is None and len(value["fields"]) == 1:
                field = next(iter(value["fields"].values()))
            if isinstance(field, dict) and "decoded_candidate" in field:
                value = field["decoded_candidate"]
                interpretation = field.get("interpretation", interpretation)
        return {
            "value": value, "unit": row["unit"],
            "source": "device_reported_provisional",
            "interpretation": interpretation,
            "validation_status": row["semantic_status"],
            "observed_at": row["response_received_at"],
            "register": row["start_address"],
            "raw_words": (json.loads(row["raw_words_json"])
                          if row["raw_words_json"] is not None else None),
            "snapshot_id": row["snapshot_id"],
            "snapshot_completed_at": row["completed_at"],
            "definition_source": row["definition_source"],
            "decoder_version": row["decoder_version"],
            "catalogue_id": row["catalogue_id"],
            "catalogue_version": row["catalogue_version"],
        }

    METADATA_METHODS = {
        # Same-snapshot input groups; never combine equipment states.
        "module_profile": ("bms_manufacturer", "bms_pack_layout"),
        "configured": ("battery_configured_capacity_ah", "battery_rated_voltage"),
    }

    def battery_capacity_evidence(self, device_id):
        """Capacity inputs grouped by one completed discovery snapshot.

        The newest completed snapshot containing every input of a method wins;
        inputs are never assembled from different snapshots.
        """
        names = tuple(dict.fromkeys(
            name for group in self.METADATA_METHODS.values() for name in group))
        placeholders = ",".join("?" for _ in names)
        with self.connect() as db:
            attempt = db.execute("""SELECT snapshot_id,started_at,completed_at,discovery_status
                FROM auxiliary_snapshots WHERE device_id=? AND kind='device_metadata'
                ORDER BY started_at DESC LIMIT 1""", (device_id,)).fetchone()
            rows = db.execute(f"""SELECT b.parameter_id,b.start_address,
                b.response_received_at,b.raw_words_json,
                v.value_json,v.unit,v.interpretation,v.semantic_status,v.definition_source,v.decoder_version,
                s.snapshot_id,s.started_at,s.completed_at,s.catalogue_id,s.catalogue_version
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE s.device_id=? AND s.kind='device_metadata'
                AND s.discovery_status='completed' AND b.outcome='success'
                AND b.decode_outcome='success' AND b.parameter_id IN ({placeholders})
                ORDER BY s.completed_at DESC,b.response_received_at DESC""",
                (device_id, *names)).fetchall()
            grouped = {}
            for row in rows:
                snapshot = grouped.setdefault(row["snapshot_id"], {
                    "snapshot_id": row["snapshot_id"],
                    "started_at": row["started_at"],
                    "completed_at": row["completed_at"],
                    "catalogue_id": row["catalogue_id"],
                    "catalogue_version": row["catalogue_version"],
                    "inputs": {}})
                snapshot["inputs"].setdefault(row["parameter_id"],
                                              self._metadata_value(row))
            methods = {}
            for method, required in self.METADATA_METHODS.items():
                candidates = [snapshot for snapshot in grouped.values()
                              if set(required) <= set(snapshot["inputs"])]
                candidates.sort(key=lambda s: s["completed_at"] or "", reverse=True)
                methods[method] = candidates[0] if candidates else None
            latest_completed = db.execute("""SELECT snapshot_id,completed_at
                FROM auxiliary_snapshots WHERE device_id=? AND kind='device_metadata'
                AND discovery_status='completed'
                ORDER BY completed_at DESC LIMIT 1""", (device_id,)).fetchone()
            return {"attempt": dict(attempt) if attempt else None,
                    "latest_completed_snapshot_id":
                        latest_completed["snapshot_id"] if latest_completed else None,
                    "latest_completed_at":
                        latest_completed["completed_at"] if latest_completed else None,
                    "methods": methods}

    PACK_VALUES = ("bms_served_pack", "bms_pack_remaining_ah",
                   "bms_pack_full_ah", "bms_pack_cycles")

    def battery_pack_evidence(self, device_id):
        """Served-pack observations from one snapshot; never mixes pack states."""
        placeholders = ",".join("?" for _ in self.PACK_VALUES)
        with self.connect() as db:
            snapshot = db.execute(f"""SELECT s.snapshot_id,s.started_at,s.completed_at,
                s.discovery_status,s.kind
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                WHERE s.device_id=? AND b.parameter_id='bms_served_pack'
                AND b.outcome='success'
                ORDER BY s.started_at DESC LIMIT 1""", (device_id,)).fetchone()
            if snapshot is None:
                return None
            rows = db.execute(f"""SELECT b.parameter_id,b.start_address,
                b.response_received_at,b.raw_words_json,
                v.value_json,v.unit,v.interpretation,v.semantic_status,v.definition_source,
                v.decoder_version,s.snapshot_id,s.completed_at,
                s.catalogue_id,s.catalogue_version
                FROM auxiliary_blocks b
                JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE b.snapshot_id=? AND b.parameter_id IN ({placeholders})
                AND b.outcome='success' AND b.decode_outcome='success'
                ORDER BY b.block_id""", (snapshot["snapshot_id"],
                                         *self.PACK_VALUES)).fetchall()
            served, values = [], {}
            for row in rows:
                entry = self._metadata_value(row)
                if row["parameter_id"] == "bms_served_pack":
                    served.append(entry)
                else:
                    values[row["parameter_id"]] = entry
            if not served:
                return None
            raw = [entry["value"] for entry in served]
            return {"snapshot_id": snapshot["snapshot_id"],
                    "kind": snapshot["kind"],
                    "started_at": snapshot["started_at"],
                    "completed_at": snapshot["completed_at"],
                    "discovery_status": snapshot["discovery_status"],
                    "served_pack": {"raw": raw[0], "before": raw[0],
                                    "after": raw[-1],
                                    "identical": len(set(raw)) == 1},
                    "values": values}

    PCC_SOURCE_VALUES = ("pcc_measurement_source_mode", "ct_ratio")

    def pcc_source_evidence(self, device_id):
        """Latest stored PCC sample-mode/CT-ratio observation, any snapshot kind."""
        placeholders = ",".join("?" for _ in self.PCC_SOURCE_VALUES)
        with self.connect() as db:
            snapshot = db.execute(f"""SELECT s.snapshot_id,s.started_at,s.completed_at,
                s.discovery_status,s.kind
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                WHERE s.device_id=? AND b.parameter_id='pcc_measurement_source_mode'
                AND b.outcome='success'
                ORDER BY s.started_at DESC LIMIT 1""", (device_id,)).fetchone()
            if snapshot is None:
                return None
            rows = db.execute(f"""SELECT b.parameter_id,b.start_address,
                b.response_received_at,b.raw_words_json,
                v.value_json,v.unit,v.interpretation,v.semantic_status,
                v.definition_source,v.decoder_version,s.snapshot_id,s.completed_at,
                s.catalogue_id,s.catalogue_version
                FROM auxiliary_blocks b
                JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE b.snapshot_id=? AND b.parameter_id IN ({placeholders})
                AND b.outcome='success' AND b.decode_outcome='success'
                ORDER BY b.block_id""", (snapshot["snapshot_id"],
                                         *self.PCC_SOURCE_VALUES)).fetchall()
            values = {row["parameter_id"]: self._metadata_value(row) for row in rows}
            return {"snapshot_id": snapshot["snapshot_id"],
                    "kind": snapshot["kind"],
                    "started_at": snapshot["started_at"],
                    "completed_at": snapshot["completed_at"],
                    "discovery_status": snapshot["discovery_status"],
                    "values": values}

    DIAGNOSTIC_FAILURE_OUTCOMES = ("communication_error", "connection_error",
                                   "decode_error", "storage_error")

    @staticmethod
    def _diagnostic_block_entry(block):
        entry = dict(block)
        entry["raw_words"] = (json.loads(entry.pop("raw_words_json"))
                              if entry["raw_words_json"] is not None else None)
        entry["value"] = (json.loads(entry.pop("value_json"))
                          if entry["value_json"] is not None else None)
        if isinstance(entry["value"], int) and abs(entry["value"]) > 2**53 - 1:
            entry["value"] = str(entry["value"])
        interpretations = {}
        for field, interpreter in BLOCK_INTERPRETATIONS.get(entry["parameter_id"], ()):
            candidate = interpreter(entry.get("raw_words"))
            if candidate is not None:
                interpretations[field] = candidate
        if interpretations:
            entry["interpretations"] = interpretations
        return entry

    @staticmethod
    def _plan_coverage(plan, evidence_blocks, masks):
        """Reviewed/supported/acquired word coverage for one plan.

        Coverage never treats a word that the capability mask declares
        unsupported as acquired, and never treats an unread word as a measured
        zero.  ``masks`` maps mask address to the latest successful mask words.
        """
        reviewed, supported = set(), set()
        blocks = []
        capability_known = True
        for block in plan.blocks:
            mask_words = masks.get(block.mask_address)
            runs = supported_block_runs(block, mask_words) if mask_words else ()
            if mask_words is None:
                capability_known = False
            block_supported = {address + offset for address, count in runs
                               for offset in range(count)}
            block_reviewed = set(range(block.address, block.address + block.count))
            reviewed |= block_reviewed
            supported |= block_supported
            blocks.append({"name": block.name, "address": block.address,
                           "count": block.count,
                           "supported_count": len(block_supported),
                           "unsupported_count": block.count - len(block_supported),
                           "supported_ranges": [[address, count] for address, count in runs],
                           "capacity_known": mask_words is not None})
        mask_names = {definition for definition in MASK_DEFINITIONS.values()}
        acquired = set()
        for block in evidence_blocks:
            if block["outcome"] != "success" or block["parameter_id"] in mask_names:
                continue
            acquired |= set(range(block["start_address"],
                                  block["start_address"] + block["register_count"]))
        acquired &= reviewed
        acquired_supported = acquired & supported
        for entry in blocks:
            entry["acquired_count"] = len(
                acquired_supported & set(range(entry["address"],
                                               entry["address"] + entry["count"])))
            if not entry["capacity_known"]:
                entry["state"] = "capability_unknown"
            elif entry["supported_count"] == 0:
                entry["state"] = "unsupported_by_mask"
            elif entry["acquired_count"] >= entry["supported_count"]:
                entry["state"] = "acquired"
            elif entry["acquired_count"]:
                entry["state"] = "partial"
            else:
                entry["state"] = "unread"
        if not capability_known:
            state = "capability_unknown"
        elif not evidence_blocks:
            state = "not_observed"
        elif len(acquired_supported) == len(supported) and supported:
            state = "complete"
        elif acquired_supported:
            state = "partial"
        elif supported:
            state = "unread"
        else:
            state = "unsupported_by_mask"
        return {
            "state": state,
            "capability_known": capability_known,
            "reviewed_words": len(reviewed),
            "supported_words": len(supported),
            "acquired_words": len(acquired_supported),
            "unsupported_words": len(reviewed - supported),
            "unread_words": len(supported - acquired_supported),
            "missing_words": len(reviewed - acquired_supported),
            "blocks": blocks,
        }

    def extended_diagnostics(self, device_id):
        """Per-plan integrity: attempts, evidence, coverage and fresh success.

        A newly created snapshot or a failed attempt never erases the last
        completed observation.  ``snapshot``/``blocks`` remain the evidence
        basis used by the viewer and are always the newest *terminal* snapshot;
        the newest attempt (which may still be in progress) is reported
        separately in ``latest_attempt``.
        """
        now = datetime.now(timezone.utc)
        with self.connect() as db:
            rows = db.execute("""SELECT * FROM auxiliary_snapshots
                WHERE device_id=? AND kind LIKE 'diagnostics_%'
                ORDER BY started_at DESC,snapshot_id DESC""", (device_id,)).fetchall()
            latest, evidence = {}, {}
            for row in rows:
                plan = row["kind"].removeprefix("diagnostics_")
                latest.setdefault(plan, dict(row))
                if row["completed_at"] is not None:
                    evidence.setdefault(plan, dict(row))
            plan_names = list(latest)
            plans = {}
            for plan_name in plan_names:
                attempt = latest[plan_name]
                basis = evidence.get(plan_name)
                plan = PLAN_BY_NAME.get(plan_name)
                blocks = []
                if basis is not None:
                    for block in db.execute("""SELECT b.*,v.value_json,v.unit AS value_unit,
                        v.interpretation,v.semantic_status,v.definition_source,
                        v.decoder_version AS value_decoder_version
                        FROM auxiliary_blocks b
                        LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
                        WHERE b.snapshot_id=? ORDER BY b.block_id""",
                        (basis["snapshot_id"],)):
                        blocks.append(self._diagnostic_block_entry(block))
                kind = f"diagnostics_{plan_name}"
                success = db.execute("""SELECT MAX(b.response_received_at)
                    FROM auxiliary_blocks b JOIN auxiliary_snapshots s
                    ON s.snapshot_id=b.snapshot_id
                    WHERE s.device_id=? AND s.kind=? AND b.outcome='success'""",
                    (device_id, kind)).fetchone()
                failure = db.execute("""SELECT b.parameter_id,b.outcome,b.error,
                    b.request_started_at,b.response_received_at,s.snapshot_id
                    FROM auxiliary_blocks b JOIN auxiliary_snapshots s
                    ON s.snapshot_id=b.snapshot_id
                    WHERE s.device_id=? AND s.kind=? AND (
                      b.outcome IN (%s) OR b.decode_outcome='error')
                    ORDER BY b.response_received_at DESC,b.block_id DESC LIMIT 1"""
                    % ",".join("?" for _ in self.DIAGNOSTIC_FAILURE_OUTCOMES),
                    (device_id, kind, *self.DIAGNOSTIC_FAILURE_OUTCOMES)).fetchone()
                last_successes = {}
                # One row per parameter: the newest successful observation. The
                # window function keeps this bounded as diagnostic history grows.
                for block in db.execute("""SELECT * FROM (
                    SELECT b.*,v.value_json,v.unit AS value_unit,
                      v.semantic_status,v.decoder_version AS value_decoder_version,
                      s.snapshot_id AS origin_snapshot,s.started_at AS snapshot_started_at,
                      s.completed_at AS snapshot_completed_at,
                      s.discovery_status AS snapshot_status,
                      ROW_NUMBER() OVER (PARTITION BY b.parameter_id
                        ORDER BY b.response_received_at DESC,b.block_id DESC) AS rank
                    FROM auxiliary_blocks b JOIN auxiliary_snapshots s
                    ON s.snapshot_id=b.snapshot_id
                    LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
                    WHERE s.device_id=? AND s.kind=? AND b.outcome='success')
                    WHERE rank=1 ORDER BY parameter_id""",
                    (device_id, kind)):
                    last_successes.setdefault(block["parameter_id"],
                                              self._diagnostic_block_entry(block))
                masks, mask_observed = {}, None
                for address, name in MASK_DEFINITIONS.items():
                    row = db.execute("""SELECT b.raw_words_json,b.response_received_at
                        FROM auxiliary_blocks b JOIN auxiliary_snapshots s
                        ON s.snapshot_id=b.snapshot_id
                        WHERE s.device_id=? AND b.parameter_id=? AND b.outcome='success'
                        ORDER BY b.response_received_at DESC,b.block_id DESC LIMIT 1""",
                        (device_id, name)).fetchone()
                    if row is not None and row["raw_words_json"] is not None:
                        try:
                            words = tuple(json.loads(row["raw_words_json"]))
                        except (TypeError, ValueError):
                            words = ()
                        if len(words) == 4:
                            masks[address] = words
                            if (mask_observed is None or
                                    row["response_received_at"] > mask_observed):
                                mask_observed = row["response_received_at"]
                interval = plan.interval_s if plan else None
                reference = None
                if basis is not None:
                    reference = basis["completed_at"] or basis["started_at"]
                age = None
                if reference:
                    try:
                        age = max(0.0, (now - datetime.fromisoformat(reference)).total_seconds())
                    except ValueError:
                        age = None
                attempt_in_progress = attempt["completed_at"] is None
                coverage = (self._plan_coverage(plan, blocks, masks)
                            if plan is not None else {
                                "state": "unknown_plan", "capability_known": False,
                                "reviewed_words": 0, "supported_words": 0,
                                "acquired_words": 0, "unsupported_words": 0,
                                "unread_words": 0, "missing_words": 0, "blocks": []})
                coverage["mask_observed_at"] = mask_observed
                plans[plan_name] = {
                    # Backward-compatible evidence basis (newest terminal snapshot).
                    "snapshot": basis,
                    "blocks": blocks,
                    "description": plan.description if plan else None,
                    "interval_s": interval,
                    "age_seconds": age,
                    "stale": (age is not None and interval is not None and age > 2 * interval),
                    "overdue": (age is not None and interval is not None and age > interval),
                    "evidence_status": basis["discovery_status"] if basis else None,
                    "latest_attempt": {
                        "snapshot_id": attempt["snapshot_id"],
                        "started_at": attempt["started_at"],
                        "completed_at": attempt["completed_at"],
                        "status": attempt["discovery_status"],
                        "in_progress": attempt_in_progress,
                        "blocks_recorded": db.execute(
                            "SELECT COUNT(*) FROM auxiliary_blocks WHERE snapshot_id=?",
                            (attempt["snapshot_id"],)).fetchone()[0],
                    },
                    "in_progress": attempt_in_progress,
                    "last_success_at": success[0] if success else None,
                    "last_failure": dict(failure) if failure is not None else None,
                    "latest_field_observations": last_successes,
                    "coverage": coverage,
                }
            metadata = self.latest_metadata(device_id)
            raw = metadata.get("values", {}).get("battery_power_total_raw")
            battery_total_power = None
            if raw:
                candidate = interpret_battery_total_power(raw.get("raw_words"))
                if candidate:
                    battery_total_power = {
                        **candidate,
                        "observed_at": raw.get("observed_at"),
                        "snapshot_id": raw.get("snapshot_id"),
                        "catalogue_id": raw.get("catalogue_id"),
                        "catalogue_version": raw.get("catalogue_version"),
                    }
            return {"plans": plans, "battery_total_power_candidate": battery_total_power}

    def diagnostic_history(self, device_id, kind, field, start, end, limit=2000):
        """Stored diagnostic observations of one decoded field.

        Only successful, decoded blocks are returned. Points keep their exact
        block timestamp, raw words, field address/scale/unit, snapshot identity,
        snapshot status, catalogue and decoder; nothing is synthesized for a
        missing interval.
        """
        with self.connect() as db:
            rows = db.execute("""SELECT b.block_id,b.parameter_id,b.start_address,
                b.register_count,b.latency_ms,b.raw_words_json,
                b.request_started_at,b.response_received_at,
                v.value_json,v.semantic_status AS block_semantic_status,
                s.snapshot_id,s.started_at,s.completed_at,s.discovery_status,
                s.catalogue_id,s.catalogue_version,s.decoder_version
                FROM auxiliary_blocks b
                JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE s.device_id=? AND s.kind=?
                  AND b.response_received_at>=? AND b.response_received_at<=?
                  AND b.outcome='success' AND b.decode_outcome='success'
                ORDER BY b.response_received_at,b.block_id LIMIT ?""",
                (device_id, kind, start, end, limit + 1)).fetchall()
            points = []
            for row in rows[:limit]:
                try:
                    document = json.loads(row["value_json"]) if row["value_json"] else {}
                except (TypeError, ValueError):
                    document = {}
                if not isinstance(document, dict):
                    document = {}
                entry = (document.get("fields") or {}).get(field)
                if not isinstance(entry, dict) or entry.get("value") is None:
                    continue
                points.append({
                    "observed_at": row["response_received_at"],
                    "value": entry.get("value"),
                    "unit": entry.get("unit"),
                    "raw_words": entry.get("raw_words"),
                    "address": entry.get("address"),
                    "scale": entry.get("scale"),
                    "data_type": entry.get("data_type"),
                    "semantic_status": entry.get("semantic_status") or
                        row["block_semantic_status"],
                    "block": row["parameter_id"],
                    "block_address": row["start_address"],
                    "block_count": row["register_count"],
                    "latency_ms": row["latency_ms"],
                    "snapshot_id": row["snapshot_id"],
                    "snapshot_started_at": row["started_at"],
                    "snapshot_completed_at": row["completed_at"],
                    "snapshot_status": row["discovery_status"],
                    "catalogue": f"{row['catalogue_id']}@{row['catalogue_version']}",
                    "decoder_version": row["decoder_version"],
                })
            plan = PLAN_BY_NAME.get(kind.removeprefix("diagnostics_"))
            return {"device_id": device_id, "kind": kind, "field": field,
                    "interval_s": plan.interval_s if plan else None,
                    "description": plan.description if plan else None,
                    "points": points, "count": len(points),
                    "has_more": len(rows) > limit,
                    "unit": points[0]["unit"] if points else None,
                    "semantic_status": (points[0]["semantic_status"]
                                        if points else None)}

    def auxiliary_snapshot(self, device_id, snapshot_id):
        with self.connect() as db:
            snapshot = db.execute(
                "SELECT * FROM auxiliary_snapshots WHERE device_id=? AND snapshot_id=?",
                (device_id, snapshot_id)).fetchone()
            if snapshot is None:
                return None
            blocks = []
            for row in db.execute("""SELECT b.*,v.value_id,v.value_json,v.unit,
              v.interpretation,v.semantic_status,v.definition_source,v.decoder_version
              FROM auxiliary_blocks b LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
              WHERE b.snapshot_id=? ORDER BY b.block_id""", (snapshot_id,)):
                entry = dict(row)
                entry["raw_words"] = (json.loads(entry.pop("raw_words_json"))
                                      if entry["raw_words_json"] is not None else None)
                entry["value"] = (json.loads(entry.pop("value_json"))
                                  if entry["value_json"] is not None else None)
                if isinstance(entry["value"], int) and abs(entry["value"]) > 2**53 - 1:
                    # Preserve earlier candidate1 U64 mask JSON values when
                    # crossing into JavaScript's imprecise numeric range.
                    entry["value"] = str(entry["value"])
                blocks.append(entry)
            return {"snapshot": dict(snapshot), "blocks": blocks}

    def operating_transitions(self, device_id, start, end, limit=100):
        """Adjacent observed state samples; never infer the physical edge time."""
        with self.connect() as db:
            preceding = db.execute("""SELECT m.measurement_id,m.value,m.cycle_id,
              m.response_received_at,m.raw_words_json,m.catalogue_id,m.catalogue_version
              FROM measurements m JOIN cycles c ON c.cycle_id=m.cycle_id
              WHERE m.device_id=? AND m.name='inverter_operating_state'
              AND m.response_received_at<? AND c.completed_at IS NOT NULL
              ORDER BY m.response_received_at DESC,m.measurement_id DESC LIMIT 1""",
              (device_id, start)).fetchone()
            rows = db.execute("""SELECT m.measurement_id,m.value,m.cycle_id,
              m.response_received_at,m.raw_words_json,m.catalogue_id,m.catalogue_version
              FROM measurements m JOIN cycles c ON c.cycle_id=m.cycle_id
              WHERE m.device_id=? AND m.name='inverter_operating_state'
              AND m.response_received_at>=? AND m.response_received_at<=?
              AND c.completed_at IS NOT NULL
              ORDER BY m.response_received_at,m.measurement_id LIMIT 5001""",
              (device_id, start, end)).fetchall()
        truncated = len(rows) > 5000
        previous = preceding
        events = []
        for row in rows[:5000]:
            if previous is not None and row["value"] != previous["value"]:
                events.append({"previous_state": {
                    **dict(previous), "raw_words": json.loads(previous["raw_words_json"])},
                    "first_observed_state": {
                    **dict(row), "raw_words": json.loads(row["raw_words_json"])},
                    "physical_transition_time": None,
                    "previous_completed_cycle": self.cycle(device_id, previous["cycle_id"]),
                    "first_observed_completed_cycle": self.cycle(device_id, row["cycle_id"])})
                for key in ("previous_state", "first_observed_state"):
                    events[-1][key].pop("raw_words_json")
                if len(events) >= limit:
                    truncated = True
                    break
            previous = row
        return {"device_id": device_id, "transitions": events,
                "truncated": truncated, "observation_interval": {"start": start, "end": end}}

    def auxiliary_counter_increments(self, device_id, start_id, end_id):
        """Backend-only calculated layer, separate from persisted counters/words."""
        from ari_sofar.counters import compare_counter_endpoints

        start = self.auxiliary_snapshot(device_id, start_id)
        end = self.auxiliary_snapshot(device_id, end_id)
        if start is None or end is None:
            return None
        earlier = {b["parameter_id"]: b for b in start["blocks"]}
        results = []
        for last in end["blocks"]:
            name = last["parameter_id"]
            if not name.endswith("_daily") or name not in earlier:
                continue
            first = earlier[name]
            comparison = compare_counter_endpoints(
                earlier_snapshot=start["snapshot"], later_snapshot=end["snapshot"],
                first=first, last=last)
            results.append(self._counter_continuity(
                device_id, first, last, comparison))
        return {"device_id": device_id, "start_snapshot_id": start_id,
                "end_snapshot_id": end_id, "calculation": "decimal_difference_of_stored_endpoints",
                "increments": results}

    def _counter_continuity(self, device_id, first, last, comparison):
        """Inspect intermediate observations; endpoint differences stay unverified."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT b.block_id,b.response_received_at,b.outcome,
                       v.value_json,s.catalogue_id,s.catalogue_version,
                       v.definition_source,v.decoder_version,v.unit,
                       COALESCE(b.response_received_at,s.completed_at) AS observed_at
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE s.device_id=? AND b.parameter_id=?
                  AND COALESCE(b.response_received_at,s.completed_at)>?
                  AND COALESCE(b.response_received_at,s.completed_at)<?
                ORDER BY observed_at,b.block_id
            """, (device_id, first["parameter_id"],
                  first["response_received_at"],
                  last["response_received_at"])).fetchall()
        # Compare intermediate rows against the endpoint identity actually
        # used for the pair; a different definition is not merged.
        endpoint_identity = (first.get("definition_source"),
                             first.get("decoder_version"),
                             first.get("unit"))
        values, resets, failures, incompatible = [], 0, 0, 0
        previous = first.get("value")
        for row in rows:
            if row["outcome"] != "success" or row["value_json"] is None:
                failures += 1
                continue
            if (row["definition_source"], row["decoder_version"],
                    row["unit"]) != endpoint_identity:
                incompatible += 1
            value = json.loads(row["value_json"])
            if previous is not None and value < previous:
                resets += 1
            values.append(value)
            previous = value
        if incompatible:
            status = "intermediate_incompatible_identity"
        elif resets:
            status = "intermediate_reset_observed"
        elif failures:
            status = "intermediate_failure_observed"
        elif rows:
            status = "intermediate_samples_observed"
        else:
            status = "endpoints_only"
        comparison["continuity"] = {
            "status": status,
            "intermediate_observations_examined": True,
            "intermediate_observation_count": len(values),
            "intermediate_reset_count": resets,
            "intermediate_failed_blocks": failures,
            "intermediate_incompatible_identities": incompatible,
            "continuous_increment_verified": False,
            "endpoint_difference_is_continuous_increment": False,
            "note": ("endpoint difference only; intermediate observations were "
                     "inspected and are not merged into a verified continuous "
                     "energy increment"),
        }
        return comparison

    def _latest_internal_mask(self, db, device_id):
        row = db.execute("""
            SELECT * FROM blocks WHERE device_id=? AND name='internal_mask'
              AND outcome='success' AND raw_words_json IS NOT NULL
            ORDER BY block_id DESC LIMIT 1
        """, (device_id,)).fetchone()
        return _block(row) if row is not None else None

    def _latest_measurement(self, db, device_id, name):
        row = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
            LEFT JOIN blocks b ON b.block_id=m.block_id
            JOIN cycles c ON c.cycle_id=m.cycle_id
            WHERE m.device_id=? AND m.name=?
            ORDER BY m.measurement_id DESC LIMIT 1""",
            (device_id, name)).fetchone()
        return _measurement(row) if row is not None else None

    def _latest_block(self, db, device_id, name):
        row = db.execute("""SELECT * FROM blocks WHERE device_id=? AND name=?
            ORDER BY block_id DESC LIMIT 1""", (device_id, name)).fetchone()
        return _block(row) if row is not None else None

    def latest_internal_mask(self, device_id):
        with self.connect() as db:
            return self._latest_internal_mask(db, device_id)

    def latest_measurement(self, device_id, name):
        """Latest successful persisted observation, independent of the cycle."""
        with self.connect() as db:
            return self._latest_measurement(db, device_id, name)

    def latest_block(self, device_id, name):
        """Latest request outcome for one internal block, including failures."""
        with self.connect() as db:
            return self._latest_block(db, device_id, name)

    def latest_internal(self, device_id):
        """One read-only connection for the four infrequent internal lookups.

        These values are presented with their original timestamps; combining
        the lookups changes only connection/dispatch overhead.
        """
        with self.connect() as db:
            return {
                "mask": self._latest_internal_mask(db, device_id),
                "state": self._latest_measurement(db, device_id,
                                                  "inverter_operating_state"),
                "bus": self._latest_measurement(db, device_id, "dc_bus_voltage"),
                "state_block": self._latest_block(db, device_id, "state"),
                "bus_block": self._latest_block(db, device_id, "dc_bus_voltage"),
            }

    def latest(self, device_id):
        with self.connect() as db:
            cycle = db.execute("""SELECT * FROM cycles WHERE device_id=?
                                  AND completed_at IS NOT NULL
                                  AND communication_outcome != 'paused'
                                  ORDER BY started_at DESC,
                                  cycle_id DESC LIMIT 1""", (device_id,)).fetchone()
            if cycle is None:
                return {"device_id": device_id, "cycle": None, "measurements": [],
                        "blocks": [], "derived": {}}
            measurements = [_measurement(r) for r in db.execute(
                f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                    LEFT JOIN blocks b ON b.block_id=m.block_id
                    JOIN cycles c ON c.cycle_id=m.cycle_id
                    WHERE m.device_id=? AND m.cycle_id=? ORDER BY m.measurement_id""",
                (device_id, cycle["cycle_id"]))]
            blocks = [_block(r) for r in db.execute(
                "SELECT * FROM blocks WHERE device_id=? AND cycle_id=? ORDER BY block_id",
                (device_id, cycle["cycle_id"]))]
            reference_time = cycle["completed_at"] or cycle["started_at"]
            state = _operating_state_at_or_before(db, device_id, reference_time)
            calculation_rows = list(measurements)
            if state is not None and not any(
                    item["measurement_id"] == state["measurement_id"]
                    for item in calculation_rows):
                calculation_rows.append(state)
            return {"device_id": device_id, "cycle": dict(cycle), "measurements": measurements,
                    "blocks": blocks,
                    "derived": derived(calculation_inputs(db, calculation_rows),
                                       reference_time=reference_time)}

    def history(self, device_id, name, start, end, limit, cursor=0):
        with self.connect() as db:
            rows = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
              JOIN cycles c ON c.cycle_id=m.cycle_id
              LEFT JOIN blocks b ON b.block_id=m.block_id
              WHERE m.device_id=? AND m.name=? AND m.response_received_at>=?
                AND m.response_received_at<=? AND m.measurement_id>?
              ORDER BY m.measurement_id LIMIT ?""",
              (device_id, name, start, end, cursor, limit + 1)).fetchall()
            page = [_measurement(r) for r in rows[:limit]]
            return {"device_id": device_id, "channel": name, "samples": page,
                    "next_cursor": page[-1]["measurement_id"] if len(rows) > limit else None,
                    "limit": limit}

    def series(self, device_id, name, start, end, limit, before=None, after=None):
        """Newest page or incremental tail for one exact stored channel."""
        with self.connect() as db:
            clause = "AND m.measurement_id<?" if before is not None else (
                "AND m.measurement_id>?" if after is not None else "")
            args = [device_id, name, start, end]
            if before is not None or after is not None:
                args.append(before if before is not None else after)
            rows = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.name=? AND m.response_received_at>=?
                  AND m.response_received_at<=? {clause}
                ORDER BY m.measurement_id DESC LIMIT ?""",
                (*args, limit + 1)).fetchall()
            items = [_measurement(r) for r in rows[:limit]]
            _annotate_ac_support(db, items,
                                 all_ac=name in PHASE_ACTIVE_POWER_NAMES)
            items.sort(key=lambda m: (m["response_received_at"], m["measurement_id"]))
            return {"device_id": device_id, "channel": name, "samples": items,
                    "has_more": len(rows) > limit, "limit": limit,
                    "oldest_id": min((m["measurement_id"] for m in items), default=None),
                    "newest_id": max((m["measurement_id"] for m in items), default=None)}

    def series_failures(self, device_id, name, start, end):
        """Bounded explicit missing-evidence markers, never synthetic measurements."""
        block_name = ("pv" if name == "pv_interface_combined_power" else
                      "ac" if is_calculated_channel(name) else None)
        with self.connect() as db:
            if block_name is None:
                row = db.execute("""SELECT b.name FROM measurements m
                    JOIN blocks b ON b.block_id=m.block_id WHERE m.device_id=?
                    AND m.name=?
                    ORDER BY m.response_received_at DESC,m.measurement_id DESC LIMIT 1""",
                    (device_id, name)).fetchone()
                block_name = row[0] if row else None
            blocks = db.execute("""SELECT request_started_at,outcome,decode_outcome,
                storage_outcome FROM blocks WHERE device_id=? AND
                (name=? OR name='connection') AND request_started_at>=?
                AND request_started_at<=? AND
                (outcome!='success' OR decode_outcome='error'
                  OR storage_outcome NOT IN ('success','legacy_unknown'))
                ORDER BY request_started_at LIMIT 2001""",
                (device_id, block_name, start, end)).fetchall()
            return {"markers": [{"at": r[0], "reason": "/".join(r[1:])}
                                for r in blocks[:2000]], "truncated": len(blocks) > 2000}

    def calculated_series(self, device_id, name, start, end, limit, before=None, after=None,
                          catalogue_id=None, catalogue_version=None):
        """One calculation per eligible raw block with bounded state provenance.

        Reconstruction uses only source measurements stored for that exact
        recorded cycle/block and the most recent valid operating-state
        observation at or before that cycle's completion within the explicit
        freshness bound. It never consults the latest cycle, interpolates
        across gaps or carries a later operating state backwards.
        """
        block_name = "pv" if name == "pv_interface_combined_power" else "ac"
        with self.connect() as db:
            clause = "AND b.block_id<?" if before is not None else (
                "AND b.block_id>?" if after is not None else "")
            args = [device_id, block_name, start, end, catalogue_id, catalogue_version]
            if before is not None or after is not None:
                args.append(before if before is not None else after)
            blocks = db.execute(f"""SELECT b.block_id,b.response_received_at,b.cycle_id,
                  c.completed_at,c.started_at FROM blocks b
                JOIN cycles c ON c.cycle_id=b.cycle_id
                WHERE b.device_id=? AND b.name=? AND b.response_received_at>=?
                  AND b.response_received_at<=? AND b.catalogue_id=?
                  AND b.catalogue_version=? AND b.outcome='success' {clause}
                ORDER BY b.block_id DESC LIMIT ?""", (*args, limit + 1)).fetchall()
            selected = blocks[:limit]
            if not selected:
                return {"device_id": device_id, "channel": name, "samples": [],
                        "has_more": False, "oldest_id": None, "newest_id": None}
            identifiers = [b[0] for b in selected]
            cycle_ids = list({b[2] for b in selected})
            cycle_placeholders = ",".join("?" for _ in cycle_ids)
            if name == "pv_interface_combined_power":
                phase = None
                source_names = ("pv1_power", "pv2_power")
            else:
                phase = name.rsplit("_", 1)[-1]
                if name.startswith("pcc_"):
                    source_names = (f"ac_voltage_{phase}", f"pcc_current_{phase}",
                                    f"pcc_active_power_{phase}")
                else:
                    source_names = (f"ac_voltage_{phase}", f"inverter_current_{phase}",
                                    f"inverter_active_power_{phase}")
            extras = ()
            if phase is not None:
                extras = tuple(pattern.format(phase=phase)
                               for pattern in DIRECT_PCC_VOLTAGE_PATTERNS) + (
                    "inverter_operating_state",)
            source_names = tuple(dict.fromkeys(source_names + extras))
            names_sql = ",".join("?" for _ in source_names)
            rows = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                JOIN cycles c ON c.cycle_id=m.cycle_id
                JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.cycle_id IN ({cycle_placeholders})
                AND m.name IN ({names_sql})
                ORDER BY m.cycle_id,m.block_id,m.measurement_id""",
                (device_id, *cycle_ids, *source_names))
            by_cycle = {}
            for row in rows:
                item = _measurement(row)
                if (item["catalogue_id"], item["catalogue_version"]) != (
                        catalogue_id, catalogue_version):
                    continue
                by_cycle.setdefault(item["cycle_id"], []).append(item)
            if block_name == "ac":
                _annotate_ac_support(
                    db, [item for group in by_cycle.values() for item in group],
                    all_ac=True)
            references = [row[3] or row[4] or row[1] for row in selected]
            timeline = operating_state_timeline(
                db, device_id, min(references), max(references))
            samples = []
            for block_id, at, cycle_id, completed_at, started_at in selected:
                cycle_rows = by_cycle.get(cycle_id, [])
                reference_time = completed_at or started_at or at
                measurements = [
                    item for item in cycle_rows if item["block_id"] == block_id
                ]
                state = operating_state_for_reference(timeline, reference_time)
                if state is not None and not any(
                        item["measurement_id"] == state["measurement_id"]
                        for item in measurements):
                    measurements.append(state)
                calculation = derived(
                    measurements, reference_time=reference_time).get(name)
                if calculation and not calculation.get("withheld"):
                    source = next(m for m in measurements if m["measurement_id"] ==
                                  calculation["sources"][0]["measurement_id"])
                    samples.append({
                        "device_id": device_id, "measurement_id": source["measurement_id"],
                        "series_id": name, "cycle_id": source["cycle_id"], "block_id": block_id,
                        "response_received_at": at, "value": calculation["value"],
                        "unit": calculation["unit"],
                        "calculated": calculation.get("calculated", True),
                        "series_calculated": True,
                        "estimated": bool(calculation.get("estimated")),
                        "origin": calculation.get("origin", "calculated"),
                        "estimate_status": calculation.get("estimate_status"),
                        "calculation_version": calculation.get("calculation_version"),
                        "derivation": calculation, "sources": calculation["sources"],
                        "catalogue_id": source["catalogue_id"],
                        "catalogue_version": source["catalogue_version"]})
            samples.sort(key=lambda m: (m["response_received_at"], m["block_id"]))
            return {"device_id": device_id, "channel": name, "samples": samples,
                    "has_more": len(blocks) > limit,
                    "oldest_id": min(identifiers), "newest_id": max(identifiers)}

    def sample(self, device_id, measurement_id):
        with self.connect() as db:
            row = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.measurement_id=?""",
                (device_id, measurement_id)).fetchone()
            if row:
                item = _measurement(row)
                _annotate_ac_support(db, [item])
                return item
            return None

    def cycle(self, device_id, cycle_id):
        with self.connect() as db:
            cycle = db.execute("SELECT * FROM cycles WHERE device_id=? AND cycle_id=?",
                               (device_id, cycle_id)).fetchone()
            if cycle is None:
                return None
            blocks = [_block(r) for r in db.execute(
                "SELECT * FROM blocks WHERE cycle_id=? AND device_id=? ORDER BY block_id",
                (cycle_id, device_id))]
            measurements = [_measurement(r) for r in db.execute(
                f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.cycle_id=? ORDER BY m.measurement_id""",
                (device_id, cycle_id))]
            reference_time = cycle["completed_at"] or cycle["started_at"]
            state = _operating_state_at_or_before(db, device_id, reference_time)
            calculation_rows = list(measurements)
            if state is not None and not any(
                    item["measurement_id"] == state["measurement_id"]
                    for item in calculation_rows):
                calculation_rows.append(state)
            return {"cycle": dict(cycle), "blocks": blocks, "measurements": measurements,
                    "derived": derived(calculation_inputs(db, calculation_rows),
                                       reference_time=reference_time)}

    def raw(self, device_id, cycle_id=None):
        with self.connect() as db:
            if cycle_id is None:
                row = db.execute("""SELECT cycle_id FROM cycles WHERE device_id=?
                  AND completed_at IS NOT NULL
                  ORDER BY started_at DESC,cycle_id DESC LIMIT 1""", (device_id,)).fetchone()
                cycle_id = row[0] if row else None
            if cycle_id is None:
                return {"device_id": device_id, "cycle_id": None, "blocks": []}
            if not db.execute("SELECT 1 FROM cycles WHERE cycle_id=? AND device_id=?",
                              (cycle_id, device_id)).fetchone():
                return None
            return {"device_id": device_id, "cycle_id": cycle_id,
                    "blocks": [_block(row) for row in db.execute(
                        "SELECT * FROM blocks WHERE cycle_id=? AND device_id=? ORDER BY block_id",
                        (cycle_id, device_id))]}

    def diagnostics(self, device_id, max_age_seconds=10):
        with self.connect() as db:
            cycle = db.execute("""SELECT * FROM cycles WHERE device_id=?
                ORDER BY started_at DESC,cycle_id DESC LIMIT 1""", (device_id,)).fetchone()
            last_success = db.execute("""SELECT response_received_at FROM blocks
                WHERE device_id=? AND outcome='success'
                ORDER BY block_id DESC LIMIT 1""", (device_id,)).fetchone()
            last_failure = db.execute("""SELECT request_started_at,outcome,error FROM blocks
                WHERE device_id=? AND outcome IN ('communication_error','connection_error')
                ORDER BY block_id DESC LIMIT 1""", (device_id,)).fetchone()
            recent = db.execute("""SELECT outcome,decode_outcome,storage_outcome,latency_ms
                FROM blocks WHERE device_id=? ORDER BY block_id DESC LIMIT 120""",
                (device_id,)).fetchall()
            previous_cycle = db.execute("""SELECT started_at FROM cycles WHERE device_id=?
                AND started_at<? ORDER BY started_at DESC LIMIT 1""",
                (device_id, cycle["started_at"])).fetchone() if cycle else None
            block_details = [dict(r) for r in db.execute("""SELECT name,outcome,latency_ms,
                decode_outcome,storage_outcome,error,request_started_at,response_received_at
                FROM blocks WHERE device_id=? AND cycle_id=? ORDER BY block_id""",
                (device_id, cycle["cycle_id"]))] if cycle else []
            now = datetime.now(timezone.utc)
            age = ((now - datetime.fromisoformat(last_success[0])).total_seconds()
                   if last_success and last_success[0] else None)
            # Counts are historical diagnostics, not required for every live snapshot.
            return {"device_id": device_id, "has_history": cycle is not None,
                "latest_cycle": dict(cycle) if cycle else None,
                "last_success_at": last_success[0] if last_success else None,
                "last_communication_failure": dict(last_failure) if last_failure else None,
                "age_seconds": age, "fresh": age is not None and age <= max_age_seconds,
                "previous_cycle_started_at": previous_cycle[0] if previous_cycle else None,
                "actual_cycle_interval_seconds": ((datetime.fromisoformat(cycle["started_at"]) -
                    datetime.fromisoformat(previous_cycle[0])).total_seconds()
                    if cycle and previous_cycle else None),
                "cycle_duration_seconds": ((datetime.fromisoformat(cycle["completed_at"]) -
                    datetime.fromisoformat(cycle["started_at"])).total_seconds()
                    if cycle and cycle["completed_at"] else None),
                "recent_window_blocks": len(recent),
                "recent_successful_requests": sum(r[0] == "success" for r in recent),
                "recent_failed_requests": sum(r[0] in ("communication_error","connection_error") for r in recent),
                "recent_decoder_failures": sum(r[1] == "error" for r in recent),
                "recent_storage_failures": sum(r[2] not in ("success","legacy_unknown") for r in recent),
                "recent_min_latency_ms": min((r[3] for r in recent if r[3] is not None), default=None),
                "recent_max_latency_ms": max((r[3] for r in recent if r[3] is not None), default=None),
                "blocks": block_details}

    def energy(self, device_id, name, start, end, max_interval_seconds):
        """Bounded scientific integration from original successful persisted observations."""
        with self.connect() as db:
            samples = db.execute("""SELECT response_received_at,value FROM measurements
                WHERE device_id=? AND name=? AND response_received_at>=?
                  AND response_received_at<=?
                ORDER BY response_received_at,measurement_id LIMIT 3602""",
                (device_id, name, start, end)).fetchall()
            if len(samples) > 3601:
                return {"device_id": device_id, "channel": name, "status": "window_too_dense",
                        "reason": "Reduce the interval; energy integration requires complete evidence"}
            definition = db.execute("""SELECT b.name FROM measurements m
                JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.name=? ORDER BY m.measurement_id DESC LIMIT 1""",
                (device_id, name)).fetchone()
            block_name = definition[0] if definition else None
            failures = db.execute("""SELECT request_started_at,outcome,decode_outcome,storage_outcome FROM blocks
                WHERE device_id=? AND (name=? OR name='connection')
                AND (outcome!='success' OR decode_outcome='error'
                     OR storage_outcome NOT IN ('success','legacy_unknown'))
                AND request_started_at>? AND request_started_at<?
                ORDER BY request_started_at LIMIT 3602""",
                (device_id, block_name, start, end)).fetchall()
            coordination = db.execute("""SELECT started_at,communication_outcome FROM cycles
                WHERE device_id=? AND communication_outcome='coordination_error'
                AND started_at>? AND started_at<?
                ORDER BY started_at LIMIT 3602""", (device_id, start, end)).fetchall()
            if len(failures) > 3601 or len(coordination) > 3601:
                return {"device_id": device_id, "channel": name, "status": "window_too_dense"}
            points = [(datetime.fromisoformat(r[0]), r[1]) for r in samples]
            failures = [(datetime.fromisoformat(r[0]),
                         f"{r[1]}/{r[2]}/{r[3]}") for r in failures]
            failures.extend((datetime.fromisoformat(r[0]), r[1]) for r in coordination)
            bounds = (datetime.fromisoformat(start), datetime.fromisoformat(end))
            result = integrate_signed_energy(points, max_interval=timedelta(
                seconds=max_interval_seconds), failures=failures,
                requested_start=bounds[0], requested_end=bounds[1])
            return {"device_id": device_id, "channel": name,
                "status": "calculated" if result.coverage_seconds else "no_coverage",
                "sample_count": len(points), "positive_kwh": result.positive_kwh if result.coverage_seconds else None,
                "negative_kwh": result.negative_kwh if result.coverage_seconds else None,
                "net_kwh": result.net_kwh if result.coverage_seconds else None,
                "requested_start": start, "requested_end": end,
                "first_sample_at": samples[0][0] if samples else None,
                "last_sample_at": samples[-1][0] if samples else None,
                "coverage_seconds": result.coverage_seconds, "total_seconds": result.total_seconds,
                "coverage_fraction": result.coverage_fraction,
                "excluded_intervals": [(a.isoformat(), b.isoformat(), reason)
                                       for a, b, reason in result.excluded_intervals],
                "assumption": "Linear interpolation between successful adjacent observations only; "
                              "known failures and timestamp gaps exclude intervals"}
