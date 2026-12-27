"""Pure experimental-policy definitions and research-envelope calculations.

These helpers define the reviewed baseline-relative grid-import observation
criteria, experimental policy metadata, bounded trapezoidal sample integration,
and remote-power display metadata. They perform no I/O or command execution;
interactive physical command safeguards remain in ``control.interactive`` and
``command.unbalanced_support``.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ari_sofar.command.unbalanced_support import (
    DEFAULT_EXPERIMENTAL_POLICY, EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID,
    EXPERIMENTAL_POLICY_INVERTER_CHARACTERIZATION, LEGACY_EXPERIMENTAL_POLICY,
    PEAK_SHAVING_FIELDS, REMOTE_ON_OFF_FIELD, REMOTE_POWER_FIELDS,
    normalize_experimental_policy,
)
from ari_sofar.ems.models import iso_now, parse_timestamp


RESEARCH_GRID_IMPORT_CRITERIA = {
    "total_margin_w": {"default": 60.0, "min": 0.0, "max": 200.0, "unit": "W"},
    "phase_margin_w": {"default": 40.0, "min": 0.0, "max": 200.0, "unit": "W"},
    "rolling_total_margin_w": {"default": 30.0, "min": 0.0, "max": 200.0, "unit": "W"},
    "rolling_phase_margin_w": {"default": 20.0, "min": 0.0, "max": 200.0, "unit": "W"},
    "energy_margin_wh": {"default": 0.25, "min": 0.0, "max": 2.0, "unit": "Wh"},
}

EXPERIMENTAL_POLICY_DEFINITIONS = {
    EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID: {
        "id": EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID,
        "label": "Battery charging without additional grid consumption",
        "short_label": "No additional grid consumption",
        "purpose": (
            "Strict baseline-relative acceptance test: determine whether "
            "increased battery charging can be sustained without increased "
            "active grid import."),
        "criteria_mode": "strict_baseline_relative_acceptance",
        "strict_grid_import_acceptance": True,
        "criteria_are_abort_criteria": True,
        "blocks_increases_on_breach": True,
        "description": (
            "Strict baseline-relative grid-import acceptance criteria apply. "
            "Measured exposures are recorded and increases in Gdes/Blo/Bup are "
            "blocked while a criterion is breached. Acceptance criteria are "
            "experimental, not electrical protections."),
    },
    EXPERIMENTAL_POLICY_INVERTER_CHARACTERIZATION: {
        "id": EXPERIMENTAL_POLICY_INVERTER_CHARACTERIZATION,
        "label": "Inverter characterization",
        "short_label": "Inverter characterization",
        "purpose": (
            "Understand inverter regulation and measure active/reactive power, "
            "battery charging, settling time and intentional grid import/export "
            "changes."),
        "criteria_mode": "observational_non_blocking",
        "strict_grid_import_acceptance": False,
        "criteria_are_abort_criteria": False,
        "blocks_increases_on_breach": False,
        "description": (
            "All power and energy flows are measured and recorded. Strict "
            "baseline-relative grid-import criteria remain available as "
            "quantitative research observations and never block changes. "
            "Physical command bounds, session limits, physical preflight and "
            "mandatory electrical/BMS/freshness protections remain in force."),
    },
}
EXPERIMENTAL_POLICY_ORDER = (
    EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID,
    EXPERIMENTAL_POLICY_INVERTER_CHARACTERIZATION,
)


def _experimental_policy_info(policy: str | None) -> dict[str, Any]:
    canonical = normalize_experimental_policy(
        policy, default=DEFAULT_EXPERIMENTAL_POLICY)
    base = EXPERIMENTAL_POLICY_DEFINITIONS[canonical]
    info = dict(base)
    info["default_criteria"] = {
        name: float(spec["default"])
        for name, spec in RESEARCH_GRID_IMPORT_CRITERIA.items()}
    info["hard_limits"] = {
        name: {"min": spec["min"], "max": spec["max"], "unit": spec["unit"]}
        for name, spec in RESEARCH_GRID_IMPORT_CRITERIA.items()}
    if canonical == EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID:
        info["limits_summary"] = (
            "Baseline-relative acceptance limits (defaults): instantaneous "
            "total grid import <= baseline + 60 W; each phase <= baseline + "
            "40 W; 3-sample rolling total <= baseline + 30 W; rolling phase <= "
            "baseline + 20 W; additional imported energy <= 0.25 Wh "
            "(configurable within reviewed max 200 W / 2 Wh).")
    else:
        info["limits_summary"] = (
            "Observational grid-import/export reference only; no baseline-relative "
            "acceptance abort or change block. Reviewed physical command bounds, "
            "session duration and command budget remain unchanged.")
    return info


def _public_experimental_policies() -> list[dict[str, Any]]:
    return [_experimental_policy_info(policy) for policy in EXPERIMENTAL_POLICY_ORDER]


def _session_experimental_policy(session: Mapping[str, Any] | None) -> str:
    policy = (session or {}).get("experimental_policy")
    if policy is None and isinstance((session or {}).get("research_envelope"), Mapping):
        policy = (session or {})["research_envelope"].get("policy")
    try:
        # Persisted sessions without an explicit policy predate the default
        # switch and were strict battery-charging sessions; never reclassify
        # historical/active sessions silently.
        return normalize_experimental_policy(
            policy, default=LEGACY_EXPERIMENTAL_POLICY)
    except ValueError:
        return LEGACY_EXPERIMENTAL_POLICY


def _archive_breach_tracking(session: dict[str, Any], reason: str) -> int:
    """Preserve recorded criterion tracking before a window reset."""
    tracking = session.get("research_breach_tracking")
    if not isinstance(tracking, Mapping) or not tracking:
        return 0
    history = session.setdefault("research_violation_history", [])
    if not isinstance(history, list):
        history = []
        session["research_violation_history"] = history
    archived = 0
    for code, entry in tracking.items():
        if not isinstance(entry, Mapping) or not entry.get("first_exceeded_at"):
            continue
        history.append({
            "reason": reason,
            "archived_at": iso_now(),
            "code": code,
            **{key: entry.get(key) for key in (
                "first_exceeded_at", "last_exceeded_at", "cleared_at",
                "currently_exceeded")},
        })
        archived += 1
    return archived
RESEARCH_ENERGY_SAMPLE_LIMIT = 1200
RESEARCH_ENERGY_MAX_GAP_S = 15.0
RESEARCH_SETTLING_WINDOW_S = 10.0


def _finite_number_or_none(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _normalized_record_usable(record: Any) -> bool:
    if not isinstance(record, Mapping):
        return True
    if record.get("control_fresh") is False:
        return False
    return record.get("quality") in (None, "valid", "derived")


def _research_values_from_live(live: Mapping[str, Any]) -> dict[str, Any]:
    computed = live.get("computed") or {}
    normalized = live.get("normalized") or {}

    def value(key, normalized_key=None):
        record = normalized.get(normalized_key or key)
        if not _normalized_record_usable(record):
            return None
        item = _finite_number_or_none(computed.get(key))
        if item is None:
            record = normalized.get(normalized_key or key)
            if isinstance(record, Mapping):
                item = _finite_number_or_none(record.get("value"))
        return item

    pcc_total = value("pcc_total_w", "pcc_active_power_total_w")
    battery = value("battery_power_w")
    derived = live.get("derived") or {}

    def derived_value(name):
        entry = derived.get(name) if isinstance(derived, Mapping) else None
        if not isinstance(entry, Mapping) or entry.get("withheld") is True:
            return None
        return _finite_number_or_none(entry.get("value"))

    return {
        "energy_management_mode": value("energy_management_mode"),
        "inverter_operating_state": value("inverter_operating_state"),
        "battery_power_w": battery,
        "battery_charge_power_w": value("battery_charge_power_w", "battery_power_w"),
        "battery_discharge_power_w": value(
            "battery_discharge_power_w", "battery_power_w"),
        "battery_voltage_v": value("battery_voltage_v"),
        "battery_current_a": value("battery_current_a"),
        "battery_soc_pct": value("battery_soc_pct"),
        "battery_temperature_c": value("battery_temperature_c"),
        "pv_power_w": value("pv_power_w"),
        "dc_bus_voltage_v": value("dc_bus_voltage_v"),
        "pcc_total_w": pcc_total,
        "pcc_l1_active_power_w": value("pcc_l1_active_power_w"),
        "pcc_l2_active_power_w": value("pcc_l2_active_power_w"),
        "pcc_l3_active_power_w": value("pcc_l3_active_power_w"),
        "inverter_active_power_total_w": value("inverter_active_power_total_w"),
        "inverter_l1_active_power_w": value(
            "inverter_l1_active_power_w", "l1_active_power_w"),
        "inverter_l2_active_power_w": value(
            "inverter_l2_active_power_w", "l2_active_power_w"),
        "inverter_l3_active_power_w": value(
            "inverter_l3_active_power_w", "l3_active_power_w"),
        "inverter_reactive_power_total_var": value("inverter_reactive_power_total_var"),
        "l1_reactive_power_var": value("l1_reactive_power_var"),
        "l2_reactive_power_var": value("l2_reactive_power_var"),
        "l3_reactive_power_var": value("l3_reactive_power_var"),
        "pcc_reactive_power_total_var": value("pcc_reactive_power_total_var"),
        "pcc_l1_reactive_power_var": value("pcc_l1_reactive_power_var"),
        "pcc_l2_reactive_power_var": value("pcc_l2_reactive_power_var"),
        "pcc_l3_reactive_power_var": value("pcc_l3_reactive_power_var"),
        "inverter_estimated_reactive_power_l1_var": derived_value(
            "inverter_estimated_reactive_power_l1"),
        "inverter_estimated_reactive_power_l2_var": derived_value(
            "inverter_estimated_reactive_power_l2"),
        "inverter_estimated_reactive_power_l3_var": derived_value(
            "inverter_estimated_reactive_power_l3"),
        "pcc_estimated_reactive_power_l1_var": derived_value(
            "pcc_estimated_reactive_power_l1"),
        "pcc_estimated_reactive_power_l2_var": derived_value(
            "pcc_estimated_reactive_power_l2"),
        "pcc_estimated_reactive_power_l3_var": derived_value(
            "pcc_estimated_reactive_power_l3"),
        "load_active_power_total_w": value("load_active_power_total_w"),
        "load_l1_active_power_w": value("load_l1_active_power_w"),
        "load_l2_active_power_w": value("load_l2_active_power_w"),
        "load_l3_active_power_w": value("load_l3_active_power_w"),
    }


def _research_energy_values(values: Mapping[str, Any]) -> dict[str, float | None]:
    pcc = _finite_number_or_none(values.get("pcc_total_w"))
    battery = _finite_number_or_none(values.get("battery_power_w"))
    return {
        "battery_charge_power_w": max(0.0, battery) if battery is not None else None,
        "battery_discharge_power_w": max(0.0, -battery) if battery is not None else None,
        "pv_power_w": _finite_number_or_none(values.get("pv_power_w")),
        "grid_import_power_w": max(0.0, pcc) if pcc is not None else None,
        "grid_export_power_w": max(0.0, -pcc) if pcc is not None else None,
        "inverter_ac_power_w": _finite_number_or_none(values.get("inverter_active_power_total_w")),
        "load_power_w": _finite_number_or_none(values.get("load_active_power_total_w")),
    }


def _new_research_energy_sample(live: Mapping[str, Any], *, at=None, cycle_id=None) -> dict[str, Any]:
    values = _research_values_from_live(live)
    timestamp = at
    if not timestamp:
        timestamp = live.get("timestamp") or iso_now()
        parsed = parse_timestamp(timestamp)
        timestamp = parsed.isoformat() if parsed is not None else iso_now()
    return {"at": timestamp, "cycle_id": cycle_id or live.get("cycle_id"),
            "values": values}


def _append_research_sample(session: dict[str, Any], live: Mapping[str, Any], *,
                            list_key: str) -> None:
    samples = session.setdefault(list_key, [])
    sample = _new_research_energy_sample(live)
    parsed = parse_timestamp(sample["at"])
    if samples:
        last = samples[-1]
        last_parsed = parse_timestamp(last.get("at"))
        if last.get("cycle_id") and sample.get("cycle_id") and \
                last.get("cycle_id") == sample.get("cycle_id"):
            return
        if parsed is not None and last_parsed is not None and parsed <= last_parsed:
            return
    samples.append(sample)
    if len(samples) > RESEARCH_ENERGY_SAMPLE_LIMIT:
        del samples[:len(samples) - RESEARCH_ENERGY_SAMPLE_LIMIT]


def _integrate_research_samples(samples: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    keys = ("battery_charge_power_w", "battery_discharge_power_w",
            "pv_power_w", "grid_import_power_w", "grid_export_power_w",
            "inverter_ac_power_w", "load_power_w")
    totals_ws = {key: 0.0 for key in keys}
    covered_s = 0.0
    for first, second in zip(samples, samples[1:]):
        t1 = parse_timestamp(first.get("at"))
        t2 = parse_timestamp(second.get("at"))
        if t1 is None or t2 is None:
            continue
        dt = (t2 - t1).total_seconds()
        if dt <= 0 or dt > RESEARCH_ENERGY_MAX_GAP_S:
            continue
        v1 = _research_energy_values(first.get("values") or {})
        v2 = _research_energy_values(second.get("values") or {})
        valid_pair = False
        for key in keys:
            if v1.get(key) is None or v2.get(key) is None:
                continue
            totals_ws[key] += (v1[key] + v2[key]) * 0.5 * dt
            valid_pair = True
        if valid_pair:
            covered_s += dt
    first_at = samples[0].get("at") if samples else None
    last_at = samples[-1].get("at") if samples else None
    duration = 0.0
    if len(samples) >= 2:
        t1 = parse_timestamp(first_at)
        t2 = parse_timestamp(last_at)
        if t1 is not None and t2 is not None:
            duration = max(0.0, (t2 - t1).total_seconds())
    energy_wh = {key: round(value / 3600.0, 6)
                 for key, value in totals_ws.items()}
    gross_import_wh = energy_wh["grid_import_power_w"]
    gross_export_wh = energy_wh["grid_export_power_w"]
    return {
        "started_at": first_at,
        "ended_at": last_at,
        "duration_s": round(duration, 3),
        "covered_s": round(covered_s, 3),
        "sample_count": len(samples),
        "energy_wh": energy_wh,
        "grid_energy": {
            "gross_import_wh": gross_import_wh,
            "gross_export_wh": gross_export_wh,
            "net_wh": round(gross_import_wh - gross_export_wh, 6),
        },
        "note": ("Trapezoidal integration of stored viewer samples; gaps > "
                 f"{RESEARCH_ENERGY_MAX_GAP_S:g} s are excluded, never fabricated"),
    }


def _default_research_envelope(session: Mapping[str, Any]) -> dict[str, Any]:
    baseline_metrics = session.get("baseline_metrics") or {}
    normalized = (session.get("baseline") or {}).get("normalized") or {}

    def baseline_value(key, normalized_key):
        record = normalized.get(normalized_key)
        if isinstance(record, Mapping) and not _normalized_record_usable(record):
            return None
        value = _finite_number_or_none(baseline_metrics.get(key))
        if value is None and isinstance(record, Mapping):
            value = _finite_number_or_none(record.get("value"))
        return value

    total = baseline_value("pcc_total_w", "pcc_active_power_total_w")
    baseline_total = max(0.0, total) if total is not None else 0.0
    phase_keys = (
        ("pcc_l1_active_power_w", "pcc_l1_active_power_w"),
        ("pcc_l2_active_power_w", "pcc_l2_active_power_w"),
        ("pcc_l3_active_power_w", "pcc_l3_active_power_w"),
    )
    baseline_phases = []
    for key, normalized_key in phase_keys:
        value = baseline_value(key, normalized_key)
        baseline_phases.append(max(0.0, value) if value is not None else 0.0)
    criteria = {name: float(spec["default"])
                for name, spec in RESEARCH_GRID_IMPORT_CRITERIA.items()}
    policy = _session_experimental_policy(session)
    policy_info = _experimental_policy_info(policy)
    return {
        **criteria,
        "policy": policy,
        "policy_label": policy_info["label"],
        "criteria_mode": policy_info["criteria_mode"],
        "strict_grid_import_acceptance":
            policy_info["strict_grid_import_acceptance"],
        "blocks_increases_on_breach": policy_info["blocks_increases_on_breach"],
        "criteria_are_abort_criteria": policy_info["criteria_are_abort_criteria"],
        "baseline_total_import_w": round(baseline_total, 3),
        "baseline_phase_import_w": [round(value, 3) for value in baseline_phases],
        "baseline_captured_at": (session.get("baseline") or {}).get("captured_at"),
        "enabled": True,
        "hard_limits": {name: {"min": spec["min"], "max": spec["max"],
                               "unit": spec["unit"]}
                        for name, spec in RESEARCH_GRID_IMPORT_CRITERIA.items()},
    }


def _ensure_research_envelope(session: dict[str, Any]) -> dict[str, Any]:
    envelope = session.get("research_envelope")
    if not isinstance(envelope, dict):
        envelope = _default_research_envelope(session)
        session["research_envelope"] = envelope
    else:
        for name, spec in RESEARCH_GRID_IMPORT_CRITERIA.items():
            if name not in envelope:
                envelope[name] = float(spec["default"])
        policy = _session_experimental_policy(session)
        policy_info = _experimental_policy_info(policy)
        envelope.update({
            "policy": policy,
            "policy_label": policy_info["label"],
            "criteria_mode": policy_info["criteria_mode"],
            "strict_grid_import_acceptance":
                policy_info["strict_grid_import_acceptance"],
            "blocks_increases_on_breach": policy_info["blocks_increases_on_breach"],
            "criteria_are_abort_criteria": policy_info["criteria_are_abort_criteria"],
        })
    return envelope


REMOTE_POWER_DISPLAY = {
    "power_control_flags": {
        "label": "Power-control flags",
        "unit": "bitmask",
        "scale": 1,
        "signed": False,
        "detail": "bits 0 active enable, 1 reactive enable, 2 reactive mode (0 Q / 1 PF)",
    },
    "active_export_limit_raw": {
        "label": "Active export limit",
        "unit": "%",
        "scale": 0.1,
        "signed": False,
        "detail": "aggregate output active-power percentage when flag bit0 is set",
    },
    "active_import_limit_raw": {
        "label": "Active import limit",
        "unit": "%",
        "scale": 0.1,
        "signed": False,
        "detail": "aggregate input active-power percentage when flag bit0 is set",
    },
    "reactive_power_setpoint_raw": {
        "label": "Reactive power target",
        "unit": "%",
        "scale": 0.1,
        "signed": True,
        "detail": "signed reactive-Q percentage (2021: positive inverter-end leading, negative lagging)",
    },
    "power_factor_setpoint_raw": {
        "label": "Power factor target",
        "unit": "p.u.",
        "scale": 0.01,
        "signed": True,
        "detail": "signed PF target when flag bit1+bit2 are set (positive leading, negative lagging)",
    },
}
REMOTE_POWER_EVIDENCE_KEYS = {
    "power_control_flags": "power_control_flags",
    "active_export_limit_raw": "active_export_limit",
    "active_import_limit_raw": "active_import_limit",
    "reactive_power_setpoint_raw": "reactive_power_setpoint",
    "power_factor_setpoint_raw": "power_factor_setpoint",
}
RESEARCH_RESTORATION_TRACKED_KEYS = (
    "energy_storage_mode", "timeout_s", "timeout_action",
    "gdes_w", "blo_w", "bup_w", "allowed_feed_in_w",
    "allowed_grid_import_w", "unbalanced_support",
    "feed_in_limitation_mode", "feed_in_power_limit_w",
    REMOTE_ON_OFF_FIELD,
    *tuple(PEAK_SHAVING_FIELDS),
    *tuple(REMOTE_POWER_FIELDS),
)


def _research_observation_active(session: Mapping[str, Any]) -> bool:
    """True only after a verified physical setting differs from original."""
    original = session.get("original") or {}
    current = session.get("current_verified") or original
    return any(original.get(key) != current.get(key)
               for key in RESEARCH_RESTORATION_TRACKED_KEYS)
