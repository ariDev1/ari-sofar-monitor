"""CHINT register decoder.

Two scaling layers remain separate:

1. the fixed engineering-unit scale stored in the catalogue, applied exactly
   once to produce a **secondary-side** value; and
2. the dynamic CT/PT transformer correction, which is only calculated as a
   clearly labelled candidate when both ratio registers were observed in the
   same passive session.

No ratio is assumed and no primary value is promoted to a qualified
measurement. Power factor and frequency are not transformer-scaled.
"""
from dataclasses import dataclass
from datetime import datetime
import math
import struct

from ari_sofar.calculations import (apparent_power_va, non_active_power_var,
                                    pq_vector_magnitude, signed_power_factor)

from .catalogue import MeterRegister

CHINT_DECODER_VERSION = "ari-sofar-chint-decoder/1.0.0"


@dataclass(frozen=True)
class DecodedValue:
    value: float | None
    unit: str
    raw_value: float | None
    decode_status: str
    error: str | None = None
    interpretation: str | None = None


@dataclass(frozen=True)
class RatioContext:
    ir_at: float | None
    ur_at: float | None
    ir_register_word: int | None = None
    ur_register_word: int | None = None
    ir_observed_at: str | None = None
    ur_observed_at: str | None = None
    status: str = "not_observed"
    note: str = (
        "Installed CT/PT ratios are unresolved; no ratio is assumed and no "
        "primary-side value is qualified.")


def decode_value(definition: MeterRegister, words: tuple[int, ...] | list[int]) -> DecodedValue:
    words = tuple(words)
    if len(words) != definition.count:
        return DecodedValue(None, definition.unit, None, "length_mismatch",
                            f"expected {definition.count} word(s), received {len(words)}")
    if definition.data_type == "U16":
        raw = float(words[0])
    elif definition.data_type == "I16":
        raw = float(words[0] - 0x10000 if words[0] >= 0x8000 else words[0])
    elif definition.data_type == "F32":
        value = struct.unpack(">f", struct.pack(">HH", words[0], words[1]))[0]
        if not math.isfinite(value):
            return DecodedValue(None, definition.unit, None, "non_finite",
                                "IEEE-754 value is not finite")
        raw = float(value)
    else:  # catalogue validation should make this unreachable
        return DecodedValue(None, definition.unit, None, "unsupported_type")
    scaled = raw * definition.scale
    if not math.isfinite(scaled):
        return DecodedValue(None, definition.unit, raw, "non_finite",
                            "scaled value is not finite")
    interpretation = None
    if definition.enum:
        interpretation = definition.enum.get(int(raw), "unrecognised")
    return DecodedValue(scaled, definition.unit, raw, "ok",
                        interpretation=interpretation)


def ratio_context(observations) -> RatioContext:
    """Collect ratio registers from one session; never fill a missing ratio."""
    ir = next((o for o in observations if o["register_id"] == "meter_ct_ratio"), None)
    ur = next((o for o in observations if o["register_id"] == "meter_pt_ratio"), None)
    ir_value = ir.get("value_secondary") if ir else None
    ur_value = ur.get("value_secondary") if ur else None
    ir_word = ir.get("raw_words", [None])[0] if ir else None
    ur_word = ur.get("raw_words", [None])[0] if ur else None
    valid_ir = ir_value is not None and math.isfinite(ir_value) and ir_value > 0
    valid_ur = ur_value is not None and math.isfinite(ur_value) and ur_value > 0
    if ir is None and ur is None:
        status = "not_observed"
    elif not valid_ir or not valid_ur:
        status = "invalid"
    else:
        status = "observed"
    return RatioContext(
        ir_at=ir_value if valid_ir else None,
        ur_at=ur_value if valid_ur else None,
        ir_register_word=ir_word,
        ur_register_word=ur_word,
        ir_observed_at=ir.get("observed_at") if ir else None,
        ur_observed_at=ur.get("observed_at") if ur else None,
        status=status)


def primary_candidate(definition: MeterRegister, secondary: float | None,
                      ratios: RatioContext) -> dict:
    """Return an explicitly unvalidated primary-side candidate, or a reason."""
    kind = definition.primary_factor_kind
    if kind == "none":
        return {"value": None, "factor": None, "status": "not_applicable",
                "note": "Power factor, frequency and meter information are not "
                        "transformer-scaled."}
    if secondary is None:
        return {"value": None, "factor": None, "status": "secondary_unavailable"}
    if ratios.status == "not_observed":
        return {"value": None, "factor": None, "status": "ratios_not_observed",
                "note": "Ratio registers 0x0006/0x0007 were not observed in this session."}
    if ratios.status != "observed":
        return {"value": None, "factor": None, "status": "ratios_invalid",
                "note": "An observed CT/PT ratio was zero or non-finite."}
    if kind == "pt":
        factor = ratios.ur_at
    elif kind == "ct":
        factor = ratios.ir_at
    else:
        factor = ratios.ir_at * ratios.ur_at
    if factor is None or not math.isfinite(factor) or factor <= 0:
        return {"value": None, "factor": None, "status": "ratios_invalid"}
    return {
        "value": secondary * factor,
        "factor": factor,
        "status": "candidate_from_observed_ratios_unvalidated",
        "note": ("CT/PT correction applied once from ratio registers observed "
                 "in the same passive session; not physically validated and "
                 "not calculation-eligible."),
    }


def calculated_rms_quantities(observations, *,
                              max_pair_offset_s: float = 2.0) -> list[dict]:
    """Calculate S, PF and N from near-time CHINT voltage and current only.

    S is ``Urms * Irms``, never sqrt(P^2 + Q^2). PF is P/S and is undefined when
    S is zero. N is the unsigned sqrt(S^2 - P^2) magnitude in VA. Signed Q is
    retained separately and is never substituted into S. Voltage, current and
    active power may be separate Modbus reads; their exact timestamps and
    offsets are reported and the result is explicitly not simultaneous.
    """
    latest = {}
    for observation in observations:
        current = latest.get(observation["register_id"])
        if current is None or observation["observation_id"] > current["observation_id"]:
            latest[observation["register_id"]] = observation
    output = []
    for phase, voltage_id, current_id, power_id, q_id in (
            ("a", "grid_voltage_ua", "grid_current_ia", "grid_active_power_a",
             "grid_reactive_power_a"),
            ("b", "grid_voltage_ub", "grid_current_ib", "grid_active_power_b",
             "grid_reactive_power_b"),
            ("c", "grid_voltage_uc", "grid_current_ic", "grid_active_power_c",
             "grid_reactive_power_c")):
        voltage = latest.get(voltage_id)
        current = latest.get(current_id)
        power = latest.get(power_id)
        reactive = latest.get(q_id)
        record = {
            "phase": phase,
            "quantity": "rms_apparent_power",
            "apparent_power_va": None,
            "power_factor": None,
            "non_active_power_va": None,
            "active_power_w": power["value_secondary"] if power else None,
            "reactive_power_var_reported_separately": (
                reactive["value_secondary"] if reactive else None),
            "status": "not_calculated",
            "p_exceeds_s": False,
            "outside_expected_pf_range": False,
            "time_alignment": {
                "simultaneous": False,
                "max_pair_offset_s": max_pair_offset_s,
                "voltage_to_current_offset_s": None,
                "active_power_to_voltage_offset_s": None,
            },
            "sources": {},
            "assumption": ("S = Urms x Irms from near-time CHINT phase voltage "
                           "and current; PF = P/S; N = sqrt(S^2 - P^2) in VA, "
                           "unsigned. Signed Q is reported separately. Not "
                           "simultaneous and not calculation-eligible."),
        }
        if voltage is None:
            record["status"] = "voltage_not_observed"
            output.append(record)
            continue
        if current is None:
            record["status"] = "current_not_observed"
            output.append(record)
            continue
        if voltage["value_secondary"] is None or current["value_secondary"] is None:
            record["status"] = "secondary_value_unavailable"
            output.append(record)
            continue
        offset = abs((datetime.fromisoformat(voltage["observed_at"]) -
                      datetime.fromisoformat(current["observed_at"]))
                     .total_seconds())
        record["time_alignment"]["voltage_to_current_offset_s"] = offset
        record["sources"] = {"voltage": voltage["observation_id"],
                             "current": current["observation_id"]}
        if offset > max_pair_offset_s:
            record["status"] = "not_time_aligned"
            output.append(record)
            continue
        s = apparent_power_va(voltage["value_secondary"],
                              current["value_secondary"],
                              voltage_location=f"chint phase {phase}",
                              current_location=f"chint phase {phase}")
        record["apparent_power_va"] = s
        if s <= 0:
            record["status"] = "apparent_power_zero_pf_undefined"
            output.append(record)
            continue
        if power is None or power["value_secondary"] is None:
            record["status"] = "active_power_not_observed"
            output.append(record)
            continue
        p_offset = abs((datetime.fromisoformat(power["observed_at"]) -
                        datetime.fromisoformat(voltage["observed_at"]))
                       .total_seconds())
        record["time_alignment"]["active_power_to_voltage_offset_s"] = p_offset
        if p_offset > max_pair_offset_s:
            record["status"] = "active_power_not_time_aligned"
            output.append(record)
            continue
        p = power["value_secondary"]
        record["sources"]["active_power"] = power["observation_id"]
        record["power_factor"] = signed_power_factor(p, s)
        record["outside_expected_pf_range"] = (
            record["power_factor"] is not None and abs(record["power_factor"]) > 1)
        n = non_active_power_var(voltage["value_secondary"],
                                 current["value_secondary"], p,
                                 voltage_location=f"chint phase {phase}",
                                 current_location=f"chint phase {phase}")
        record["non_active_power_va"] = n.value
        record["p_exceeds_s"] = n.p_exceeds_s
        record["status"] = ("inconsistent_p_exceeds_s" if n.p_exceeds_s
                            else "calculated_near_time_not_simultaneous")
        output.append(record)
    return output


def pq_vector_diagnostics(observations) -> list[dict]:
    """Retain sqrt(P^2 + Q^2) only as an explicitly separate diagnostic.

    This is not RMS apparent power. It is grouped by one observed exchange so
    that P and Q from different polling cycles are never combined.
    """
    by_exchange = {}
    for observation in observations:
        by_exchange.setdefault(observation["exchange_id"], {})[
            observation["register_id"]] = observation
    output = []
    for exchange_id, values in by_exchange.items():
        for phase, p_id, q_id in (
                ("a", "grid_active_power_a", "grid_reactive_power_a"),
                ("b", "grid_active_power_b", "grid_reactive_power_b"),
                ("c", "grid_active_power_c", "grid_reactive_power_c"),
                ("total", "grid_active_power_total", "grid_reactive_power_total")):
            p, q = values.get(p_id), values.get(q_id)
            if not p or not q or p["value_secondary"] is None or q["value_secondary"] is None:
                continue
            magnitude = pq_vector_magnitude(p["value_secondary"], q["value_secondary"])
            output.append({
                "phase": phase,
                "quantity": "sqrt(P^2 + Q^2)",
                "pq_vector_magnitude_va": magnitude,
                "active_power_w": p["value_secondary"],
                "reactive_power_var": q["value_secondary"],
                "p_over_vector_magnitude": (p["value_secondary"] / magnitude
                                            if magnitude > 0 else None),
                "labelled_apparent_power": False,
                "diagnostic_only": True,
                "basis": "separate_p_q_vector_magnitude_not_rms_apparent_power",
                "exchange_id": exchange_id,
                "sources": [p["observation_id"], q["observation_id"]],
                "note": ("sqrt(P^2 + Q^2) diagnostic only; it is not S = Urms x "
                         "Irms and must not be used as PF's denominator."),
            })
    return output
