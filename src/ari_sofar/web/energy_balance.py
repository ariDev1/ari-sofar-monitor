"""Read-only battery/PCU instantaneous and aligned energy balance calculations.

The calculations reuse existing latest snapshots and persisted RAM-first
summaries.  They issue no Modbus requests, never combine stale/unaligned
samples, never compare cumulative counters with different integration
periods, and never label residuals as conversion loss, efficiency or excess
energy.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

BALANCE_CONTRACT = "battery_energy_balance_v1"
POWER_ALIGNMENT_WINDOW_S = 10.0
FRESHNESS_MAX_AGE_S = 15.0
MIN_ENERGY_COVERAGE_FRACTION = 0.5
MIN_ALIGNED_BUCKET_RATIO = 0.9


def _dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _round(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(float(value), digits)


def _row(value: Any, unit: str, *, reason: str | None = None,
         timestamp: str | None = None, sources: Sequence[Mapping[str, Any]] | None = None,
         formula: str | None = None, freshness: str | None = None,
         extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    number = _finite(value)
    available = number is not None
    result = {
        "value": _round(number),
        "unit": unit,
        "available": available,
        "reason": None if available else (reason or "unavailable"),
        "timestamp": timestamp,
        "sources": [dict(source) for source in (sources or [])],
        "formula": formula,
        "freshness": freshness,
    }
    if extra:
        result.update(extra)
    return result


def _latest_measurement(payload: Mapping[str, Any], name: str) -> dict[str, Any] | None:
    for item in payload.get("measurements") or ():
        if isinstance(item, Mapping) and item.get("name") == name:
            return dict(item)
    return None


def _measurement_timestamp(item: Mapping[str, Any] | None) -> str | None:
    if not isinstance(item, Mapping):
        return None
    for key in ("response_received_at", "recorded_at", "captured_at", "request_started_at"):
        value = item.get(key)
        if _dt(value) is not None:
            return str(value)
    return None


def _usable_measurement(item: Mapping[str, Any] | None, now: datetime, *,
                        require_fresh_flag: bool = False,
                        allow_last_verified: bool = False) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        return {"usable": False, "reason": "measurement_missing", "value": None}
    value = _finite(item.get("value"))
    if value is None:
        return {"usable": False, "reason": "value_missing", "value": None}
    if item.get("communication_outcome") not in (None, "success"):
        return {"usable": False, "reason": "communication_failed", "value": None}
    if item.get("decode_outcome") not in (None, "success"):
        return {"usable": False, "reason": "decode_failed", "value": None}
    timestamp = _measurement_timestamp(item)
    parsed = _dt(timestamp)
    if parsed is None:
        return {"usable": False, "reason": "timestamp_missing", "value": None}
    age = max(0.0, (now - parsed).total_seconds())
    last_verified = bool(
        item.get("fresh") is False and
        item.get("freshness") in ("last_verified", "stale") and
        (allow_last_verified or item.get("freshness") == "last_verified"))
    if item.get("fresh") is False and not last_verified:
        return {"usable": False, "reason": "stale", "value": None}
    if require_fresh_flag and item.get("fresh") is not True:
        return {"usable": False, "reason": "not_live_fresh", "value": None}
    limit = _finite(item.get("measurement_age_s"))
    effective_age = age if limit is None else max(age, float(limit))
    if not last_verified and effective_age > FRESHNESS_MAX_AGE_S and \
            item.get("fresh") is not True:
        return {"usable": False, "reason": "stale_age", "value": None}
    return {
        "usable": True, "reason": None, "value": value,
        "timestamp": timestamp, "age_s": round(age, 3),
        "live": bool(item.get("fresh") is True and
                     effective_age <= FRESHNESS_MAX_AGE_S),
        "freshness": "live" if item.get("fresh") is True and
                     effective_age <= FRESHNESS_MAX_AGE_S else "last_verified",
        "raw": dict(item),
    }


def extract_inverter_power(payload: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    power_item = _latest_measurement(payload, "battery1_power")
    voltage_item = _latest_measurement(payload, "battery1_voltage")
    current_item = _latest_measurement(payload, "battery1_current")
    power = _usable_measurement(power_item, now)
    voltage = _usable_measurement(voltage_item, now)
    current = _usable_measurement(current_item, now)
    reported = _row(
        power.get("value") if power["usable"] else None, "W",
        reason=power["reason"], timestamp=power.get("timestamp"),
        freshness="live" if power["usable"] else "unavailable",
        formula="battery1_power (0x0606)",
        sources=[{"name": "battery1_power", "value": power.get("value"),
                  "timestamp": power.get("timestamp")}])
    reason = None
    vi_value = None
    vi_timestamp = None
    if not voltage["usable"]:
        reason = f"voltage:{voltage['reason']}"
    elif not current["usable"]:
        reason = f"current:{current['reason']}"
    else:
        v_ts, i_ts = _dt(voltage["timestamp"]), _dt(current["timestamp"])
        if v_ts is None or i_ts is None or abs((v_ts - i_ts).total_seconds()) > POWER_ALIGNMENT_WINDOW_S:
            reason = "voltage_current_not_aligned"
        else:
            vi_value = voltage["value"] * current["value"]
            vi_timestamp = voltage["timestamp"]
    calculated_vi = _row(
        vi_value, "W", reason=reason, timestamp=vi_timestamp,
        freshness="live" if vi_value is not None else "unavailable",
        formula="battery1_voltage × battery1_current",
        sources=[
            {"name": "battery1_voltage", "value": voltage.get("value"),
             "timestamp": voltage.get("timestamp")},
            {"name": "battery1_current", "value": current.get("value"),
             "timestamp": current.get("timestamp")},
        ])
    return {
        "reported_power_w": reported,
        "calculated_vi_w": calculated_vi,
    }


def _module_from_measurements(payload: Mapping[str, Any], module_id: int,
                              now: datetime, *, source: str,
                              prefix: str = "pcu_module") -> dict[str, Any]:
    def get(suffix: str) -> dict[str, Any] | None:
        return _latest_measurement(payload, f"{prefix}_{module_id}_{suffix}")

    power_item = get("lv_power_w")
    voltage_item = get("lv_voltage_v")
    current_item = get("lv_current_a")
    serial_item = get("serial")
    id_item = get("id")
    power = _usable_measurement(power_item, now, allow_last_verified=True)
    voltage = _usable_measurement(voltage_item, now, allow_last_verified=True)
    current = _usable_measurement(current_item, now, allow_last_verified=True)
    serial = serial_item.get("value") if isinstance(serial_item, Mapping) else None
    module_identity = id_item.get("value") if isinstance(id_item, Mapping) else None
    try:
        module_identity = int(module_identity) if module_identity is not None else None
    except (TypeError, ValueError):
        module_identity = None
    identity_verified = bool(
        isinstance(serial, str) and serial.strip() and
        module_identity == module_id)
    live = bool(
        power["usable"] and power.get("live") is True and
        voltage["usable"] and voltage.get("live") is True and
        current["usable"] and current.get("live") is True)
    vi = None
    vi_reason = None
    vi_timestamp = None
    if not voltage["usable"]:
        vi_reason = f"voltage:{voltage['reason']}"
    elif not current["usable"]:
        vi_reason = f"current:{current['reason']}"
    else:
        v_ts, i_ts = _dt(voltage["timestamp"]), _dt(current["timestamp"])
        if v_ts is None or i_ts is None or abs((v_ts - i_ts).total_seconds()) > POWER_ALIGNMENT_WINDOW_S:
            vi_reason = "voltage_current_not_aligned"
        else:
            vi = voltage["value"] * current["value"]
            vi_timestamp = voltage["timestamp"]
    source_from_measurement = None
    for item in (power_item, voltage_item, current_item, serial_item):
        if isinstance(item, Mapping) and isinstance(item.get("source"), str):
            source_from_measurement = item["source"]
            break
    effective_source = source_from_measurement or source
    value_freshness = "live" if live else (
        "last_verified" if power["usable"] else "unavailable")
    return {
        "module": module_id,
        "source": effective_source,
        "serial_ascii": serial,
        "module_identity": module_identity,
        "identity_verified": identity_verified,
        "identity_reason": None if identity_verified else "module_identity_not_verified",
        "fresh": live,
        "freshness": "live" if live else (
            "last_verified" if power["usable"] else "stale_or_unavailable"),
        "captured_at": power.get("timestamp") or _measurement_timestamp(power_item),
        "low_side_power_w": _row(
            power.get("value") if power["usable"] else None, "W",
            reason=None if power["usable"] else power["reason"],
            timestamp=power.get("timestamp"),
            freshness=value_freshness,
            formula="pcu low-side power 0x602F",
            sources=[{"name": f"{prefix}_{module_id}_lv_power_w",
                      "value": power.get("value"),
                      "timestamp": power.get("timestamp")}]),
        "lv_voltage_v": _row(
            voltage.get("value") if voltage["usable"] else None, "V",
            reason=voltage["reason"], timestamp=voltage.get("timestamp"),
            freshness="live" if voltage.get("live") else (
                "last_verified" if voltage["usable"] else "unavailable")),
        "lv_current_a": _row(
            current.get("value") if current["usable"] else None, "A",
            reason=current["reason"], timestamp=current.get("timestamp"),
            freshness="live" if current.get("live") else (
                "last_verified" if current["usable"] else "unavailable")),
        "calculated_lv_vi_w": _row(
            vi, "W", reason=vi_reason, timestamp=vi_timestamp,
            freshness="live" if vi is not None and live else (
                "last_verified" if vi is not None else "unavailable"),
            formula="PCU low-side voltage × current",
            sources=[
                {"name": f"{prefix}_{module_id}_lv_voltage_v",
                 "value": voltage.get("value"), "timestamp": voltage.get("timestamp")},
                {"name": f"{prefix}_{module_id}_lv_current_a",
                 "value": current.get("value"), "timestamp": current.get("timestamp")},
            ]),
    }


def extract_pcu_modules(raw_snapshot: Mapping[str, Any] | None,
                        latest_payload: Mapping[str, Any] | None,
                        now: datetime) -> dict[int, dict[str, Any]]:
    snapshot = raw_snapshot if isinstance(raw_snapshot, Mapping) else {}
    latest = latest_payload if isinstance(latest_payload, Mapping) else {}
    modules: dict[int, dict[str, Any]] = {}
    dual = snapshot.get("pcu_dual")
    dual_modules = (dual.get("modules") if isinstance(dual, Mapping) and
                    dual.get("enabled") is True else None)
    if isinstance(dual_modules, Mapping) and dual_modules:
        for module_id in (1, 2):
            entry = dual_modules.get(str(module_id))
            if not isinstance(entry, Mapping):
                continue
            data = entry.get("data") if isinstance(entry.get("data"), Mapping) else {}
            electrical = data.get("electrical") if isinstance(data.get("electrical"), Mapping) else {}
            state_temp = data.get("state_temperature") if isinstance(data.get("state_temperature"), Mapping) else {}
            identity = data.get("identity") if isinstance(data.get("identity"), Mapping) else {}
            raw_blocks = entry.get("raw_blocks") if isinstance(entry.get("raw_blocks"), Mapping) else {}
            if not (data and electrical and state_temp and identity and raw_blocks):
                # No valid automatic module measurement yet; allow historical /
                # preserved last-verified fallback below.
                continue
            electrical_block = raw_blocks.get("electrical") if isinstance(raw_blocks.get("electrical"), Mapping) else {}
            state_block = raw_blocks.get("state_temperature") if isinstance(raw_blocks.get("state_temperature"), Mapping) else {}
            identity_block = raw_blocks.get("identity") if isinstance(raw_blocks.get("identity"), Mapping) else {}
            module_identity = identity.get("module_id")
            try:
                module_identity = int(module_identity) if module_identity is not None else None
            except (TypeError, ValueError):
                module_identity = None
            serial = identity.get("serial_ascii")
            identity_verified = bool(
                isinstance(serial, str) and serial.strip() and
                module_identity == module_id and
                identity_block.get("outcome") == "success")
            electrical_ok = electrical_block.get("outcome") == "success"
            state_ok = state_block.get("outcome") == "success"
            fresh = bool(entry.get("fresh") is True and
                         electrical_ok and state_ok)
            timestamp = electrical_block.get("response_received_at") or \
                state_block.get("response_received_at") or entry.get("captured_at")
            power = _finite(electrical.get("lv_power_w"))
            lv_v = _finite(electrical.get("lv_voltage_v"))
            lv_i = _finite(electrical.get("lv_current_a"))
            vi = _finite(data.get("calculated_lv_vi_w"))
            if vi is None and lv_v is not None and lv_i is not None:
                vi = lv_v * lv_i
            captured_parsed = _dt(timestamp)
            age_ok = (not fresh) or (
                captured_parsed is not None and
                max(0.0, (now - captured_parsed).total_seconds()) <= FRESHNESS_MAX_AGE_S)
            live = fresh and age_ok
            displayable = bool(identity_verified and electrical_ok and state_ok)
            power_value = power if displayable else None
            vi_value = vi if displayable else None
            modules[module_id] = {
                "module": module_id,
                "source": "omarchy_pcu_dual",
                "serial_ascii": serial,
                "module_identity": module_identity,
                "identity_verified": identity_verified,
                "identity_reason": None if identity_verified else "module_identity_not_verified",
                "fresh": live,
                "freshness": "live" if live else (
                    "last_verified" if displayable else "stale_or_unavailable"),
                "captured_at": timestamp,
                "low_side_power_w": _row(
                    power_value, "W",
                    reason=(None if displayable else
                            "module_not_fresh" if power is not None else
                            "measurement_missing"),
                    timestamp=timestamp, freshness=(
                        "live" if live else
                        "last_verified" if displayable else "unavailable"),
                    formula="pcu low-side power 0x602F",
                    sources=[{"name": f"pcu_module_{module_id}_lv_power_w",
                              "value": power, "timestamp": timestamp,
                              "raw_words": electrical_block.get("raw_words")}]),
                "lv_voltage_v": _row(lv_v, "V", timestamp=timestamp),
                "lv_current_a": _row(lv_i, "A", timestamp=timestamp),
                "calculated_lv_vi_w": _row(
                    vi_value, "W",
                    reason=(None if displayable else "module_not_fresh"),
                    timestamp=timestamp, freshness=(
                        "live" if live else
                        "last_verified" if displayable else "unavailable"),
                    formula="PCU low-side voltage × current"),
                "raw_evidence": {
                    "identity_raw_words": identity_block.get("raw_words"),
                    "state_temperature_raw_words": state_block.get("raw_words"),
                    "electrical_raw_words": electrical_block.get("raw_words"),
                    "state_temperature": {
                        "state_code": state_temp.get("state_code"),
                        "state_label": state_temp.get("state_label"),
                        "internal_temperature_c": state_temp.get("internal_temperature_c"),
                        "radiator1_temperature_c": state_temp.get("radiator1_temperature_c"),
                    },
                },
            }
        if modules:
            return modules

    # Current selected-module live telemetry plus preserved historical module
    # data (investigation one-shot) only as qualified last-verified values.
    selector_blocks = snapshot.get("blocks") if isinstance(snapshot.get("blocks"), Mapping) else {}
    selector_block = selector_blocks.get("pcu_selector") if isinstance(selector_blocks, Mapping) else None
    selector_check = selector_block.get("selector_check") if isinstance(selector_block, Mapping) else None
    selector_consistent = not isinstance(selector_check, Mapping) or \
        selector_check.get("consistent") is True
    selector_item = _latest_measurement(latest, "pcu_selector")
    selector_value = _finite(selector_item.get("value")) if selector_item else None
    selected = int(selector_value) if selector_value is not None and \
        selector_value.is_integer() and selector_consistent and \
        int(selector_value) in (1, 2) else None
    investigation = snapshot.get("pcu_investigation_last_verified") or \
        snapshot.get("pcu_investigation")
    investigation = investigation if isinstance(investigation, Mapping) else {}
    inv_modules = investigation.get("modules") if isinstance(investigation.get("modules"), Mapping) else {}
    if selected is not None:
        prefix = "pcu_selected"
        live_power = _usable_measurement(
            _latest_measurement(latest, "pcu_selected_lv_power_w"), now)
        live_voltage = _usable_measurement(
            _latest_measurement(latest, "pcu_selected_lv_voltage_v"), now)
        live_current = _usable_measurement(
            _latest_measurement(latest, "pcu_selected_lv_current_a"), now)
        summary = inv_modules.get(str(selected)) if isinstance(
            inv_modules.get(str(selected)), Mapping) else {}
        serial = summary.get("serial_ascii")
        summary_id = summary.get("module_id")
        try:
            summary_id = int(summary_id) if summary_id is not None else None
        except (TypeError, ValueError):
            summary_id = None
        identity_verified = bool(
            isinstance(serial, str) and serial.strip() and summary_id == selected)
        live = bool(live_power["usable"] and live_voltage["usable"] and live_current["usable"])
        timestamp = live_power.get("timestamp") or live_voltage.get("timestamp")
        vi = live_voltage["value"] * live_current["value"] \
            if live_voltage["usable"] and live_current["usable"] else None
        modules[selected] = {
            "module": selected,
            "source": "omarchy_snapshot",
            "serial_ascii": serial,
            "module_identity": summary_id,
            "identity_verified": identity_verified,
            "identity_reason": None if identity_verified else "module_identity_not_verified",
            "fresh": live,
            "freshness": "live" if live else "stale_or_last_verified",
            "captured_at": timestamp,
            "low_side_power_w": _row(
                live_power.get("value") if live else None, "W",
                reason=live_power["reason"] if not live else None,
                timestamp=timestamp, freshness="live" if live else "unavailable",
                formula="pcu selected low-side power 0x602F",
                sources=[{"name": "pcu_selected_lv_power_w",
                          "value": live_power.get("value"),
                          "timestamp": live_power.get("timestamp")}]),
            "lv_voltage_v": _row(
                live_voltage.get("value") if live_voltage["usable"] else None,
                "V", reason=live_voltage["reason"],
                timestamp=live_voltage.get("timestamp")),
            "lv_current_a": _row(
                live_current.get("value") if live_current["usable"] else None,
                "A", reason=live_current["reason"],
                timestamp=live_current.get("timestamp")),
            "calculated_lv_vi_w": _row(
                vi, "W", reason=None if vi is not None else "voltage_or_current_unavailable",
                timestamp=live_voltage.get("timestamp"),
                freshness="live" if vi is not None else "unavailable",
                formula="PCU low-side voltage × current"),
            "raw_evidence": {"investigation_summary": dict(summary)},
        }
    for module_id in (1, 2):
        if module_id in modules:
            continue
        historical = _module_from_measurements(latest, module_id, now,
                                               source="omarchy_pcu_investigation")
        summary = inv_modules.get(str(module_id)) if isinstance(
            inv_modules.get(str(module_id)), Mapping) else {}
        summary_serial = summary.get("serial_ascii")
        summary_id = summary.get("module_id")
        try:
            summary_id = int(summary_id) if summary_id is not None else None
        except (TypeError, ValueError):
            summary_id = None
        # Automatic last-verified measurements carry their own identity; only
        # fill missing identity from the historical investigation summary.
        if not historical.get("serial_ascii"):
            historical["serial_ascii"] = summary_serial
        if historical.get("module_identity") is None and summary_id is not None:
            historical["module_identity"] = summary_id
        historical["identity_verified"] = bool(
            isinstance(historical.get("serial_ascii"), str) and
            historical["serial_ascii"].strip() and
            historical.get("module_identity") == module_id)
        historical["identity_reason"] = None if historical["identity_verified"] else \
            "module_identity_or_serial_not_visible"
        historical["fresh"] = False
        historical["freshness"] = "last_verified"
        # Last-verified values are preserved for display but never combined as fresh.
        historical["low_side_power_w"]["freshness"] = "last_verified" if \
            historical["low_side_power_w"]["value"] is not None else "unavailable"
        historical["calculated_lv_vi_w"]["freshness"] = "last_verified" if \
            historical["calculated_lv_vi_w"]["value"] is not None else "unavailable"
        modules[module_id] = historical
    return modules


def _combined_row(values: Sequence[dict[str, Any]], unit: str, *,
                  formula: str, require_all: bool = True) -> dict[str, Any]:
    if len(values) != 2 and require_all:
        return _row(None, unit, reason="both_modules_required", formula=formula)
    reasons = []
    timestamps = []
    sources = []
    for index, row in enumerate(values, start=1):
        if not row.get("available"):
            reasons.append(f"pcu{index}:{row.get('reason') or 'unavailable'}")
        if row.get("timestamp"):
            timestamps.append(_dt(row.get("timestamp")))
        sources.extend(row.get("sources") or [])
    if reasons:
        return _row(None, unit, reason=";".join(reasons), formula=formula,
                    sources=sources)
    total = sum(float(row["value"]) for row in values)
    valid_ts = [ts for ts in timestamps if ts is not None]
    skew = (max(valid_ts) - min(valid_ts)).total_seconds() if len(valid_ts) >= 2 else None
    if skew is not None and skew > POWER_ALIGNMENT_WINDOW_S:
        return _row(None, unit,
                    reason=f"timestamps_not_aligned_skew_{skew:.3f}s",
                    formula=formula, sources=sources,
                    extra={"max_observed_skew_s": round(skew, 3)})
    timestamp = max(valid_ts).isoformat() if valid_ts else None
    return _row(total, unit, timestamp=timestamp, formula=formula,
                freshness="live", sources=sources,
                extra={"max_observed_skew_s": round(skew, 3) if skew is not None else None})


def combine_power(inverter: Mapping[str, Any],
                  modules: Mapping[int, Mapping[str, Any]]) -> dict[str, Any]:
    def combined_field(field: str, unit: str, formula: str) -> dict[str, Any]:
        rows = []
        reasons = []
        for module_id in (1, 2):
            module = modules.get(module_id)
            row = module.get(field) if isinstance(module, Mapping) else None
            row = dict(row) if isinstance(row, Mapping) else _row(
                None, unit, reason="module_data_unavailable", formula=formula)
            reasons = []
            if not module or not module.get("fresh"):
                reasons.append("module_not_fresh")
            if module and not module.get("identity_verified"):
                reasons.append("module_identity_not_verified")
            if reasons:
                row["available"] = False
                row["value"] = None
                row["reason"] = ";".join(reasons)
            rows.append(row)
        return _combined_row(rows, unit, formula=formula)

    combined_power = combined_field(
        "low_side_power_w", "W",
        "PCU 1 low-side power + PCU 2 low-side power")
    combined_vi = combined_field(
        "calculated_lv_vi_w", "W",
        "PCU 1 low-side V×I + PCU 2 low-side V×I")
    inverter_power = inverter.get("reported_power_w") or _row(None, "W")
    residual_reason = None
    residual = None
    if not inverter_power.get("available"):
        residual_reason = f"inverter_power:{inverter_power.get('reason')}"
    elif not combined_power.get("available"):
        residual_reason = f"combined_pcu_power:{combined_power.get('reason')}"
    else:
        inv_ts = _dt(inverter_power.get("timestamp"))
        mod_ts = [_dt((modules.get(module_id) or {}).get("captured_at"))
                  for module_id in (1, 2)]
        all_ts = [ts for ts in [inv_ts, *mod_ts] if ts is not None]
        if len(all_ts) < 3:
            residual_reason = "timestamp_missing"
        elif (max(all_ts) - min(all_ts)).total_seconds() > POWER_ALIGNMENT_WINDOW_S:
            residual_reason = "timestamps_not_aligned"
        else:
            residual = float(inverter_power["value"]) - float(combined_power["value"])
    residual_row = _row(
        residual, "W", reason=residual_reason,
        timestamp=inverter_power.get("timestamp"),
        formula="inverter reported battery power − combined PCU low-side power",
        freshness="live" if residual is not None else "unavailable",
        sources=[
            {"name": inverter_power.get("formula") or "inverter_reported_battery_power",
             "value": inverter_power.get("value"),
             "timestamp": inverter_power.get("timestamp")},
            {"name": "combined_pcu_low_side_power_w",
             "value": combined_power.get("value"),
             "timestamp": combined_power.get("timestamp")},
        ],
        extra={"interpretation": "apparent residual only; not conversion loss, efficiency or excess energy"})
    return {
        "combined_pcu_low_side_power_w": combined_power,
        "combined_calculated_lv_vi_w": combined_vi,
        "apparent_power_residual_w": residual_row,
    }


def _energy_delta(samples: Sequence[Mapping[str, Any]],
                  channels: Sequence[str], start: datetime, end: datetime
                  ) -> dict[str, Any]:
    duration = max(0.0, (end - start).total_seconds())
    by_channel: dict[str, dict[str, dict[str, Any]]] = {channel: {}
                                                        for channel in channels}
    raw_counts = {channel: 0 for channel in channels}
    for sample in samples:
        if not isinstance(sample, Mapping):
            continue
        channel = sample.get("name")
        if channel not in by_channel:
            continue
        raw_counts[channel] += 1
        if sample.get("quality") == "summary_missing":
            continue
        recorded = sample.get("recorded_at") or sample.get("response_received_at")
        parsed = _dt(recorded)
        if parsed is None or parsed < start or parsed > end:
            continue
        delta = _finite(sample.get("delta_wh"))
        if delta is None:
            first = _finite(sample.get("first_value", sample.get("first")))
            last = _finite(sample.get("last_value", sample.get("last")))
            if first is not None and last is not None:
                delta = last - first
        value = _finite(sample.get("value"))
        if delta is None and value is not None:
            # Raw snapshot fallback: retain a value sample; deltas are only
            # derivable across consecutive samples below.
            delta = value
        if delta is None:
            continue
        key = parsed.isoformat()
        by_channel[channel][key] = {
            "delta_wh": float(delta),
            "covered_seconds": float(_finite(sample.get("covered_seconds")) or 0.0),
            "gap_count": int(sample.get("gap_count") or 0),
            "quality": sample.get("quality"),
            "recorded_at": key,
            "sample_count": int(sample.get("sample_count") or 0),
        }
    missing_channels = [channel for channel in channels if not by_channel[channel]]
    if missing_channels:
        return {
            "available": False,
            "reason": "history_unavailable:" + ",".join(missing_channels),
            "deltas": {}, "coverage_fraction": 0.0,
            "aligned_buckets": 0, "union_buckets": 0,
            "aligned_bucket_ratio": 0.0, "gap_count": 0,
            "common_start": None, "common_end": None,
        }
    unions = sorted({key for channel in channels for key in by_channel[channel]})
    common = sorted(set.intersection(*(set(by_channel[channel]) for channel in channels)))
    ratio = len(common) / len(unions) if unions else 0.0
    if not common:
        return {
            "available": False, "reason": "no_common_aligned_buckets",
            "deltas": {}, "coverage_fraction": 0.0,
            "aligned_buckets": 0, "union_buckets": len(unions),
            "aligned_bucket_ratio": 0.0, "gap_count": 0,
            "common_start": None, "common_end": None,
        }
    totals = {channel: 0.0 for channel in channels}
    covered = 0.0
    gap_count = 0
    for key in common:
        rows = [by_channel[channel][key] for channel in channels]
        for channel, item in zip(channels, rows):
            totals[channel] += item["delta_wh"]
        covered += min(item["covered_seconds"] for item in rows)
        gap_count += max(item["gap_count"] for item in rows)
    coverage_fraction = min(1.0, covered / duration) if duration > 0 else 0.0
    if len(channels) > 1 and ratio < MIN_ALIGNED_BUCKET_RATIO:
        return {
            "available": False,
            "reason": f"misaligned_buckets_ratio_{ratio:.3f}",
            "deltas": totals, "coverage_fraction": coverage_fraction,
            "aligned_buckets": len(common), "union_buckets": len(unions),
            "aligned_bucket_ratio": ratio, "gap_count": gap_count,
            "common_start": common[0], "common_end": common[-1],
        }
    if coverage_fraction < MIN_ENERGY_COVERAGE_FRACTION:
        return {
            "available": False,
            "reason": f"insufficient_coverage_{coverage_fraction:.3f}",
            "deltas": totals, "coverage_fraction": coverage_fraction,
            "aligned_buckets": len(common), "union_buckets": len(unions),
            "aligned_bucket_ratio": ratio, "gap_count": gap_count,
            "common_start": common[0], "common_end": common[-1],
        }
    return {
        "available": True, "reason": None, "deltas": totals,
        "coverage_fraction": round(coverage_fraction, 4),
        "aligned_buckets": len(common), "union_buckets": len(unions),
        "aligned_bucket_ratio": round(ratio, 4),
        "gap_count": gap_count,
        "common_start": common[0], "common_end": common[-1],
    }


def summarize_soc_samples(samples: Sequence[Mapping[str, Any]],
                          start: datetime, end: datetime) -> dict[str, Any]:
    duration = max(0.0, (end - start).total_seconds())
    valid = []
    for sample in samples or ():
        if not isinstance(sample, Mapping):
            continue
        if sample.get("quality") == "summary_missing":
            continue
        if sample.get("communication_outcome") not in (None, "success") or \
                sample.get("decode_outcome") not in (None, "success"):
            continue
        value = _finite(sample.get("value"))
        first_value = _finite(sample.get("first_value", sample.get("first")))
        last_value = _finite(sample.get("last_value", sample.get("last")))
        if value is None and first_value is None and last_value is None:
            continue
        recorded = sample.get("recorded_at") or sample.get("response_received_at")
        parsed = _dt(recorded)
        if parsed is None or parsed < start or parsed > end:
            continue
        valid.append((parsed, sample, value, first_value, last_value))
    if len(valid) < 1:
        return {"available": False, "reason": "soc_history_unavailable",
                "value": None, "unit": "pp", "coverage_fraction": 0.0}
    valid.sort(key=lambda item: item[0])
    summary_covered = sum(float(_finite(item[1].get("covered_seconds")) or 0.0)
                          for item in valid)
    if summary_covered > 0:
        coverage = min(1.0, summary_covered / duration) if duration > 0 else 0.0
    else:
        span = (valid[-1][0] - valid[0][0]).total_seconds()
        coverage = min(1.0, span / duration) if duration > 0 else 0.0
    if len(valid) == 1 and summary_covered <= 0:
        return {"available": False, "reason": "insufficient_soc_coverage",
                "value": None, "unit": "pp", "coverage_fraction": 0.0}
    if coverage < MIN_ENERGY_COVERAGE_FRACTION:
        return {"available": False, "reason": f"insufficient_soc_coverage_{coverage:.3f}",
                "value": None, "unit": "pp", "coverage_fraction": round(coverage, 4),
                "first_timestamp": valid[0][0].isoformat(),
                "last_timestamp": valid[-1][0].isoformat()}
    first_dt, first_sample, first_value, first_first, first_last = valid[0]
    last_dt, last_sample, last_value, last_first, last_last = valid[-1]
    start_value = first_first if first_first is not None else first_value
    end_value = last_last if last_last is not None else last_value
    if start_value is None or end_value is None:
        return {"available": False, "reason": "soc_value_missing",
                "value": None, "unit": "pp", "coverage_fraction": round(coverage, 4)}
    return {
        "available": True, "reason": None,
        "value": round(end_value - start_value, 2), "unit": "pp",
        "first_value": start_value, "last_value": end_value,
        "first_timestamp": first_dt.isoformat(),
        "last_timestamp": last_dt.isoformat(),
        "coverage_fraction": round(coverage, 4),
        "sample_count": len(valid),
        "formula": "battery1_soc(last) − battery1_soc(first) over the aligned selected window",
    }


def compute_energy_balance(*, device_id: str, window_start: str, window_end: str,
                           resolution: str | None,
                           inverter: Mapping[str, Any],
                           modules: Mapping[int, Mapping[str, Any]],
                           energy_history: Sequence[Mapping[str, Any]],
                           soc: Mapping[str, Any],
                           source: Mapping[str, Any]) -> dict[str, Any]:
    start = _dt(window_start)
    end = _dt(window_end)
    if start is None or end is None:
        raise ValueError("valid window start and end are required")
    combined_power = combine_power(inverter, modules)
    inv_energy = _energy_delta(
        energy_history, ["integrated_battery_net_wh"], start, end)
    pcu1_energy = _energy_delta(
        energy_history, ["integrated_pcu_1_lv_net_wh"], start, end)
    pcu2_energy = _energy_delta(
        energy_history, ["integrated_pcu_2_lv_net_wh"], start, end)
    combined_energy = _energy_delta(
        energy_history,
        ["integrated_pcu_1_lv_net_wh", "integrated_pcu_2_lv_net_wh"],
        start, end)
    residual_energy = _energy_delta(
        energy_history,
        ["integrated_battery_net_wh", "integrated_pcu_1_lv_net_wh",
         "integrated_pcu_2_lv_net_wh"], start, end)

    def _energy_residual_row(delta: Mapping[str, Any]) -> dict[str, Any]:
        value = None
        if delta.get("available"):
            value = (delta["deltas"].get("integrated_battery_net_wh", 0.0) -
                     delta["deltas"].get("integrated_pcu_1_lv_net_wh", 0.0) -
                     delta["deltas"].get("integrated_pcu_2_lv_net_wh", 0.0))
        return _row(
            value, "Wh", reason=delta.get("reason"),
            timestamp=delta.get("common_end"),
            formula=("aligned integrated inverter battery net energy − "
                     "aligned combined PCU low-side net energy"),
            freshness="integrated_summary" if delta.get("available") else "unavailable",
            extra={
                "coverage_fraction": delta.get("coverage_fraction"),
                "aligned_buckets": delta.get("aligned_buckets"),
                "union_buckets": delta.get("union_buckets"),
                "aligned_bucket_ratio": delta.get("aligned_bucket_ratio"),
                "gap_count": delta.get("gap_count"),
                "common_start": delta.get("common_start"),
                "common_end": delta.get("common_end"),
                "resolution": resolution,
                "integration_basis": (
                    "aligned same-bucket deltas over a common observation window; "
                    "cumulative counters are never compared across different periods"),
                "interpretation": ("apparent energy residual only; not confirmed "
                                   "conversion loss, efficiency or excess energy"),
            })

    def energy_row(delta: Mapping[str, Any], channel: str | None = None,
                   *, formula: str | None = None,
                   unit: str = "Wh") -> dict[str, Any]:
        value = None
        if delta.get("available"):
            if channel is not None:
                value = delta["deltas"].get(channel)
            else:
                value = sum(delta["deltas"].values())
        return _row(
            value, unit, reason=delta.get("reason"),
            timestamp=delta.get("common_end"), formula=formula,
            freshness="integrated_summary" if delta.get("available") else "unavailable",
            extra={
                "coverage_fraction": delta.get("coverage_fraction"),
                "aligned_buckets": delta.get("aligned_buckets"),
                "union_buckets": delta.get("union_buckets"),
                "aligned_bucket_ratio": delta.get("aligned_bucket_ratio"),
                "gap_count": delta.get("gap_count"),
                "common_start": delta.get("common_start"),
                "common_end": delta.get("common_end"),
                "resolution": resolution,
                "integration_basis": (
                    "aligned same-bucket deltas over a common observation window; "
                    "cumulative counters are never compared across different periods"),
            })

    return {
        "contract": BALANCE_CONTRACT,
        "read_only": True,
        "physical_write_capability": False,
        "additional_modbus_requests": False,
        "device_id": device_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window": {
            "start": start.isoformat(), "end": end.isoformat(),
            "duration_s": round((end - start).total_seconds(), 3),
            "resolution": resolution,
        },
        "source": dict(source),
        "instantaneous": {
            "inverter_reported_battery_power_w": inverter.get("reported_power_w"),
            "inverter_calculated_battery_vi_w": inverter.get("calculated_vi_w"),
            "pcu_1_low_side_power_w": (modules.get(1) or {}).get("low_side_power_w"),
            "pcu_1_calculated_lv_vi_w": (modules.get(1) or {}).get("calculated_lv_vi_w"),
            "pcu_2_low_side_power_w": (modules.get(2) or {}).get("low_side_power_w"),
            "pcu_2_calculated_lv_vi_w": (modules.get(2) or {}).get("calculated_lv_vi_w"),
            **combined_power,
        },
        "modules": {
            str(module_id): {
                "module": module_id,
                "source": module.get("source"),
                "serial_ascii": module.get("serial_ascii"),
                "module_identity": module.get("module_identity"),
                "identity_verified": module.get("identity_verified"),
                "identity_reason": module.get("identity_reason"),
                "fresh": module.get("fresh"),
                "freshness": module.get("freshness"),
                "captured_at": module.get("captured_at"),
                "low_side_power_w": module.get("low_side_power_w"),
                "calculated_lv_vi_w": module.get("calculated_lv_vi_w"),
            }
            for module_id, module in sorted(modules.items())
        },
        "energy": {
            "integrated_inverter_battery_net_wh": energy_row(
                inv_energy, "integrated_battery_net_wh",
                formula="net integrated battery1_power Wh delta over the selected common window"),
            "integrated_pcu_1_lv_net_wh": energy_row(
                pcu1_energy, "integrated_pcu_1_lv_net_wh",
                formula="net integrated PCU 1 low-side power Wh delta over the selected common window"),
            "integrated_pcu_2_lv_net_wh": energy_row(
                pcu2_energy, "integrated_pcu_2_lv_net_wh",
                formula="net integrated PCU 2 low-side power Wh delta over the selected common window"),
            "combined_pcu_lv_net_wh": energy_row(
                combined_energy, None,
                formula="aligned PCU 1 + PCU 2 integrated low-side net energy delta over the same common buckets"),
            "apparent_energy_residual_wh": _energy_residual_row(residual_energy),
            "soc_change_pp": dict(soc),
        },
        "alignment": {
            "power_alignment_window_s": POWER_ALIGNMENT_WINDOW_S,
            "freshness_max_age_s": FRESHNESS_MAX_AGE_S,
            "energy_min_coverage_fraction": MIN_ENERGY_COVERAGE_FRACTION,
            "energy_min_aligned_bucket_ratio": MIN_ALIGNED_BUCKET_RATIO,
            "combined_requires": [
                "both module values present and live/fresh",
                "both module identities verified",
                "capture timestamps within the alignment window",
                "aligned common summary buckets with sufficient coverage",
            ],
        },
        "limitations": [
            "Inverter battery and PCU 1/PCU 2 samples are not simultaneous; combined power is withheld unless live, identity-verified and timestamp-aligned within the alignment window.",
            "PCU 2 historical one-shot captures are last-verified values, not live data, and are never combined into live aggregates.",
            "Integrated energy uses aligned same-bucket deltas from existing RAM-first summaries; cumulative counters are never compared across different integration periods.",
            "Apparent power and energy residuals are descriptive differences only; they are not confirmed conversion losses, efficiency or excess energy.",
            "No additional Modbus requests or measurement logging are performed; values reuse existing snapshots and persisted RAM-first summaries.",
        ],
    }
