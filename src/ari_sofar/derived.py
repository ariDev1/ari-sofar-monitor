"""Pure electrical derivation, qualification and PCC reconstruction domain layer.

No SQLite or aiohttp access lives here.  Inputs are already stored/decoded
measurement rows (including their authoritative capability annotation); outputs
preserve the established formulas, signs, units, provenance and withholding
rules.  The web query layer and evidence export use this single implementation.
"""
from __future__ import annotations

from datetime import datetime, timezone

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
                                    signed_power_factor,
                                    total_power_difference, valid_rms_values)

PHASES = ("l1", "l2", "l3")
UNVALIDATED_SOURCE_STATUSES = {
    "candidate", "documented_unverified", "unvalidated", "unverified",
    "legacy_unknown", "documented_candidate",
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
    # Signed AC LOAD/EPS phase sum is kept separate from the independently
    # register-reported total. Each phase is a separate sequential request in
    # the same acquisition cycle, so the assumption states that explicitly.
    load_phase_keys = [f"load_active_power_{phase}" for phase in PHASES]
    if all(key in by_name for key in load_phase_keys):
        load_sum = phase_power_sum(by_name[key] for key in load_phase_keys)
        out["load_active_phase_sum"] = {
            "value": load_sum, "unit": "W",
            "formula": "ΣP LOAD = P_L1 + P_L2 + P_L3",
            "source_location": "AC LOAD/EPS phases L1-L3 (same cycle, sequential reads)",
            "calculation_eligibility": "calculation_eligible",
            "sources": sources(*load_phase_keys),
            "assumption": ("Sum of the three reported signed AC LOAD/EPS phases "
                           "from sequential requests in one cycle; not "
                           "simultaneous; the register-reported total remains "
                           "independent")}
        reported_load = by_name.get("load_active_power_total")
        if reported_load is not None:
            out["load_active_difference"] = {
                "value": total_power_difference(load_sum, reported_load),
                "unit": "W",
                "formula": "ΔP LOAD = phase sum − reported total",
                "source_location": ("AC LOAD/EPS phases L1-L3 and total "
                                    "(same cycle, sequential reads)"),
                "calculation_eligibility": "calculation_eligible",
                "sources": sources(*load_phase_keys, "load_active_power_total"),
                "assumption": ("Phase sum minus independently reported total; "
                               "sequential requests may straddle an update")}
    return out
