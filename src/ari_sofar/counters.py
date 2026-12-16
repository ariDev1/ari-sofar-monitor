"""Counter endpoint/series interpretation policy shared by API and tools.

One implementation keeps the accepted safeguards identical everywhere:
compatible catalogue/definition/decoder/unit identities, successful reads,
strictly increasing timestamps, daily-counter boundaries, and no inferred
rollover or device-restart attribution. An unexplained decrease is never
reported as an energy increment.

The inverter's daily-reset timezone is not documented. UTC acquisition dates
are used only as an explicit comparison basis; they are not assumed to be the
inverter's local day.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

DAILY_STATE = "daily_reset_boundary"
RESET_STATE = "reset_or_rollover_unresolved"
INCREMENT_STATE = "observed_increment_semantics_unverified"
INVALID_STATE = "invalid_observation"
GAP_STATE = "gap"
RESET_TIMEZONE_STATUS = "unresolved"
RESET_TIMEZONE_NOTE = (
    "The inverter's daily counter-reset timezone is not documented. UTC "
    "acquisition dates are used only as an explicit comparison basis; they "
    "are not assumed to be the inverter's local day. A decrease is not "
    "attributed to a device restart, and counter rollover is not assumed.")
CONTINUITY_NOTE = (
    "An endpoint difference is not a verified continuous energy increment. "
    "Intermediate observations, resets, failed reads and identity changes "
    "must be inspected separately.")
DAILY_BOUNDARY_BASIS = "utc_acquisition_date"
DAILY_BOUNDARY_STATUS = (
    "diagnostic_utc_date_comparison_not_confirmed_inverter_reset")

COUNTER_DAILY_FIELDS = frozenset({
    "pv_energy_today", "load_energy_today", "grid_purchase_daily",
    "grid_feed_in_daily", "battery_charge_daily", "battery_discharge_daily",
})
COUNTER_LIFETIME_FIELDS = frozenset({
    "pv_energy_total", "load_energy_total", "grid_purchase_total",
    "grid_feed_in_total", "battery_charge_total_lifetime",
    "battery_discharge_total_lifetime",
})
COUNTER_FIELDS = COUNTER_DAILY_FIELDS | COUNTER_LIFETIME_FIELDS


def counter_is_daily(name: str | None) -> bool:
    if not name:
        return False
    return (name in COUNTER_DAILY_FIELDS or
            str(name).endswith("_daily") or str(name).endswith("_today"))


def counter_kind(name: str | None) -> str | None:
    if not name:
        return None
    if counter_is_daily(name):
        return "daily"
    if (name in COUNTER_LIFETIME_FIELDS or
            str(name).endswith("_total") or
            str(name).endswith("_total_lifetime")):
        return "lifetime"
    return None


def counter_identity(snapshot, block):
    """Everything that must match before two endpoints are comparable.

    ``snapshot`` supplies the catalogue identity recorded with the auxiliary
    snapshot; ``block`` supplies the definition source, decoder version,
    parameter and unit stored with the raw block.
    """
    def read(source, key):
        try:
            return source[key]
        except (KeyError, TypeError, IndexError):
            return getattr(source, key, None)
    return (read(snapshot, "catalogue_id"), read(snapshot, "catalogue_version"),
            read(block, "definition_source"), read(block, "decoder_version"),
            read(block, "parameter_id"), read(block, "unit"))


def _parse(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _state_fields() -> dict[str, Any]:
    return {
        "daily_boundary_basis": DAILY_BOUNDARY_BASIS,
        "daily_boundary_status": DAILY_BOUNDARY_STATUS,
        "confirmed_inverter_local_reset_boundary": False,
        "reset_timezone_status": RESET_TIMEZONE_STATUS,
        "reset_timezone_note": RESET_TIMEZONE_NOTE,
    }


def compare_counter_endpoints(*, earlier_snapshot, later_snapshot, first, last):
    """Compare two stored counter endpoints without assuming continuity.

    ``first``/``last`` are mappings (or rows) with ``parameter_id``,
    ``block_id``, ``outcome``, ``raw_words``, ``value``, ``unit``,
    ``definition_source``, ``decoder_version`` and ``response_received_at``.
    """
    result = {
        "parameter_id": last["parameter_id"],
        "start_block_id": first["block_id"],
        "end_block_id": last["block_id"],
        "start_raw_words": first["raw_words"],
        "end_raw_words": last["raw_words"],
        "start_value": first["value"],
        "end_value": last["value"],
        "unit": last["unit"],
        "start_observed_at": first["response_received_at"],
        "end_observed_at": last["response_received_at"],
        "difference": None,
        "duration_seconds": None,
        "state": "unavailable",
        "daily_boundary_basis": None,
        "daily_boundary_status": None,
        "confirmed_inverter_local_reset_boundary": False,
        "reset_timezone_status": RESET_TIMEZONE_STATUS,
        "reset_timezone_note": RESET_TIMEZONE_NOTE,
        "continuity": {
            "status": "endpoints_only",
            "intermediate_observations_examined": False,
            "continuous_increment_verified": False,
            "note": CONTINUITY_NOTE,
        },
    }
    if first["outcome"] != "success" or last["outcome"] != "success":
        return result
    if counter_identity(earlier_snapshot, first) != counter_identity(later_snapshot, last):
        result["state"] = "not_comparable"
        return result
    start, end = _parse(first["response_received_at"]), _parse(last["response_received_at"])
    if start is None or end is None or end <= start:
        result["state"] = "invalid_interval"
        return result
    # A daily counter legitimately restarts at the day boundary; crossing that
    # boundary is not an increment and not a fault.
    if counter_is_daily(str(last["parameter_id"])):
        result["daily_boundary_basis"] = DAILY_BOUNDARY_BASIS
        result["daily_boundary_status"] = DAILY_BOUNDARY_STATUS
        if (start.astimezone(timezone.utc).date()
                != end.astimezone(timezone.utc).date()):
            # The date comparison is an explicit UTC basis, not proof of the
            # inverter's reset instant or reset timezone.
            result["state"] = DAILY_STATE
            result["duration_seconds"] = (end - start).total_seconds()
            return result
    if first["value"] is None or last["value"] is None:
        result["state"] = "decode_unavailable"
        return result
    try:
        difference = Decimal(str(last["value"])) - Decimal(str(first["value"]))
    except (InvalidOperation, ValueError):
        result["state"] = "decode_unavailable"
        return result
    result["difference"] = str(difference)
    result["duration_seconds"] = (end - start).total_seconds()
    result["state"] = (RESET_STATE if difference < 0 else INCREMENT_STATE)
    return result


def _label(state: str, kind: str | None) -> str:
    return {
        DAILY_STATE: "Daily boundary (UTC basis; inverter reset timezone unresolved)",
        RESET_STATE: "Unexplained intra-day decrease (reset/rollover unresolved)",
        INCREMENT_STATE: "Observed increment (semantics unverified)",
        GAP_STATE: "Missing observations across interval",
        INVALID_STATE: "Invalid or unavailable observation",
    }.get(state, state)


def interpret_counter_series(points: Iterable[dict[str, Any]], *,
                             field: str | None = None,
                             gap_seconds: float | None = None) -> dict[str, Any]:
    """Backend-authoritative interpretation of one stored counter series.

    Points are ordered observations with ``observed_at`` (or
    ``response_received_at``) and decoded ``value``.  The same daily-boundary,
    reset, gap and invalid-value policy is returned to every client so the
    frontend does not independently reclassify normal daily resets.
    """
    kind = counter_kind(field)
    daily = kind == "daily"
    normalized = list(points)
    intervals = []
    previous = None
    for index, point in enumerate(normalized):
        observed_raw = (point.get("observed_at") or
                        point.get("response_received_at"))
        try:
            observed = _parse(observed_raw)
        except (TypeError, ValueError):
            observed = None
        value = point.get("value")
        if previous is not None:
            prev_raw, prev_dt, prev_value = previous
            interval: dict[str, Any] = {
                "time": observed_raw if isinstance(observed_raw, str)
                else (observed.isoformat() if observed else None),
                "previous": prev_raw if isinstance(prev_raw, str)
                else (prev_dt.isoformat() if prev_dt else None),
                "value": None,
                "difference": None,
                "state": INVALID_STATE,
                "label": _label(INVALID_STATE, kind),
                "duration_seconds": None,
                "daily_boundary_basis": DAILY_BOUNDARY_BASIS if daily else None,
                "daily_boundary_status": DAILY_BOUNDARY_STATUS if daily else None,
                "confirmed_inverter_local_reset_boundary": False,
                "reset_timezone_status": RESET_TIMEZONE_STATUS,
                "reset_timezone_note": RESET_TIMEZONE_NOTE,
            }
            if prev_dt is not None and observed is not None:
                duration = (observed - prev_dt).total_seconds()
                interval["duration_seconds"] = duration
                if duration < 0:
                    interval["state"] = INVALID_STATE
                    interval["label"] = _label(INVALID_STATE, kind)
                elif gap_seconds is not None and duration > float(gap_seconds):
                    interval["state"] = GAP_STATE
                    interval["label"] = _label(GAP_STATE, kind)
                elif _invalid_counter_value(prev_value) or _invalid_counter_value(value):
                    interval["state"] = INVALID_STATE
                    interval["label"] = _label(INVALID_STATE, kind)
                elif (daily and
                      prev_dt.astimezone(timezone.utc).date()
                      != observed.astimezone(timezone.utc).date()):
                    interval["state"] = DAILY_STATE
                    interval["label"] = _label(DAILY_STATE, kind)
                else:
                    try:
                        difference = (Decimal(str(value)) -
                                      Decimal(str(prev_value)))
                    except (InvalidOperation, ValueError):
                        interval["state"] = INVALID_STATE
                        interval["label"] = _label(INVALID_STATE, kind)
                    else:
                        interval["difference"] = str(difference)
                        if difference < 0:
                            interval["state"] = RESET_STATE
                            interval["label"] = _label(RESET_STATE, kind)
                            interval["reset_reason"] = (
                                "unresolved_not_attributed_to_device_restart")
                        else:
                            interval["state"] = INCREMENT_STATE
                            interval["label"] = _label(INCREMENT_STATE, kind)
                            interval["value"] = float(difference)
            else:
                interval["state"] = INVALID_STATE
                interval["label"] = _label(INVALID_STATE, kind)
            intervals.append(interval)
        previous = (observed_raw, observed, value)

    summary = {
        "increments": sum(entry["state"] == INCREMENT_STATE
                          for entry in intervals),
        "daily_reset_boundary": sum(entry["state"] == DAILY_STATE
                                    for entry in intervals),
        "reset_or_rollover_unresolved": sum(entry["state"] == RESET_STATE
                                            for entry in intervals),
        "gaps": sum(entry["state"] == GAP_STATE for entry in intervals),
        "invalid_observations": sum(entry["state"] == INVALID_STATE
                                    for entry in intervals),
    }
    return {
        "policy": "backend_authoritative_counter_policy",
        "field": field,
        "counter_kind": kind,
        "daily_boundary_basis": DAILY_BOUNDARY_BASIS if daily else None,
        "daily_boundary_status": DAILY_BOUNDARY_STATUS if daily else None,
        "confirmed_inverter_local_reset_boundary": False,
        "reset_timezone_status": RESET_TIMEZONE_STATUS,
        "reset_timezone_note": RESET_TIMEZONE_NOTE,
        "gap_seconds": gap_seconds,
        "interval_states": [entry["state"] for entry in intervals],
        "intervals": intervals,
        "summary": summary,
        "continuity_note": CONTINUITY_NOTE,
    }


def _invalid_counter_value(value) -> bool:
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return False
    if isinstance(value, str):
        try:
            Decimal(value)
        except InvalidOperation:
            return True
        return False
    return True
