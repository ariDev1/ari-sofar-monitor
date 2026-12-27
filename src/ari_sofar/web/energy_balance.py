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

from ..energy_accounting import (
    DIRECTIONAL_DEFINITION, ENERGY_ACCOUNTING_CONTRACT, INTERVAL_SEMANTICS,
    accumulate_energy_samples, directional_metadata, source_convention,
)
from ..local_acquisition.pcu_investigation import decode_pcu_identity

BALANCE_CONTRACT = "battery_energy_balance_v1"
POWER_ALIGNMENT_WINDOW_S = 10.0
FRESHNESS_MAX_AGE_S = 15.0
MIN_ENERGY_COVERAGE_FRACTION = 0.5
MIN_ALIGNED_BUCKET_RATIO = 0.9
PCU_CAPTURE_ALIGNMENT_WINDOW_S = 65.0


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
                        allow_last_verified: bool = False,
                        max_age_s: float = FRESHNESS_MAX_AGE_S) -> dict[str, Any]:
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
        allow_last_verified and item.get("fresh") is False and
        item.get("freshness") in ("last_verified", "stale"))
    if item.get("fresh") is False and not last_verified:
        return {"usable": False, "reason": "stale", "value": None}
    if require_fresh_flag and (
            item.get("fresh") is not True or last_verified):
        return {"usable": False, "reason": "not_live_fresh", "value": None}
    limit = _finite(item.get("measurement_age_s"))
    effective_age = age if limit is None else max(age, float(limit))
    if not last_verified and effective_age > max_age_s:
        return {"usable": False, "reason": "stale_age", "value": None}
    live = bool(item.get("fresh") is True and not last_verified and
                effective_age <= max_age_s)
    return {
        "usable": True, "reason": None, "value": value,
        "timestamp": timestamp, "age_s": round(age, 3),
        "live": live,
        "freshness": "live" if live else "last_verified",
        "raw": dict(item),
    }


def extract_inverter_power(payload: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    power_item = _latest_measurement(payload, "battery1_power")
    voltage_item = _latest_measurement(payload, "battery1_voltage")
    current_item = _latest_measurement(payload, "battery1_current")
    power = _usable_measurement(
        power_item, now, require_fresh_flag=True)
    voltage = _usable_measurement(
        voltage_item, now, require_fresh_flag=True)
    current = _usable_measurement(
        current_item, now, require_fresh_flag=True)
    reported = _row(
        power.get("value") if power["usable"] else None, "W",
        reason=power["reason"], timestamp=power.get("timestamp"),
        freshness=(power.get("freshness") or "live") if power["usable"] else "unavailable",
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
    def item_max_age(item):
        if isinstance(item, Mapping):
            value = _positive_finite(
                item.get("freshness_max_age_s", item.get("max_age_s")))
            if value is not None:
                return value
        return FRESHNESS_MAX_AGE_S

    power = _usable_measurement(
        power_item, now, allow_last_verified=True,
        max_age_s=item_max_age(power_item))
    voltage = _usable_measurement(
        voltage_item, now, allow_last_verified=True,
        max_age_s=item_max_age(voltage_item))
    current = _usable_measurement(
        current_item, now, allow_last_verified=True,
        max_age_s=item_max_age(current_item))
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


def _positive_finite(value: Any) -> float | None:
    number = _finite(value)
    return number if number is not None and number > 0 else None


def _pcu_module_max_age_s(snapshot: Mapping[str, Any], module_id: int,
                          entry: Mapping[str, Any]) -> float:
    """PCU freshness follows acquisition cadence, not generic 15 s freshness."""
    explicit = _positive_finite(entry.get("freshness_max_age_s"))
    if explicit is not None:
        return explicit
    dual = snapshot.get("pcu_dual") if isinstance(
        snapshot.get("pcu_dual"), Mapping) else {}
    cadence = dual.get("cadence") if isinstance(
        dual.get("cadence"), Mapping) else {}
    interval = _positive_finite(cadence.get(f"pcu{module_id}_interval_s"))
    poll = _positive_finite(cadence.get("poll_interval_s")) or 1.0
    if interval is not None:
        return interval * 2.0 + poll
    # Default automatic PCU cadences (30 s/60 s) with one poll margin.
    return 61.0 if module_id == 1 else 121.0


def _selected_pcu_max_age_s(snapshot: Mapping[str, Any]) -> float:
    blocks = snapshot.get("blocks") if isinstance(
        snapshot.get("blocks"), Mapping) else {}
    values = []
    for name in ("pcu_electrical", "pcu_state_temperature", "pcu_selector"):
        block = blocks.get(name)
        if isinstance(block, Mapping):
            value = _positive_finite(block.get("max_age_s"))
            if value is not None:
                values.append(value)
    return max(values) if values else 61.0


def _historical_pcu_identities(
        snapshot: Mapping[str, Any]) -> dict[int, list[dict[str, Any]]]:
    """All persisted/verified historical PCU identities available in snapshot."""
    result: dict[int, list[dict[str, Any]]] = {1: [], 2: []}

    def add(module_id: Any, serial: Any, raw_words: Any, source: str) -> None:
        if isinstance(module_id, bool):
            return
        try:
            module = int(module_id)
        except (TypeError, ValueError):
            return
        if not 1 <= module <= 32:
            return
        raw = None
        if isinstance(raw_words, (list, tuple)) and len(raw_words) >= 1:
            raw = list(raw_words)
        serial_text = (serial.strip() if isinstance(serial, str) and
                       serial.strip() else None)
        conflict = False
        if raw is not None:
            try:
                decoded = decode_pcu_identity(raw)
            except Exception:
                decoded = {}
            decoded_module = decoded.get("module_id")
            decoded_serial = decoded.get("serial_ascii")
            if decoded_module is not None and decoded_module != module:
                conflict = True
            if serial_text is None and isinstance(decoded_serial, str) and \
                    decoded_serial.strip():
                serial_text = decoded_serial.strip()
            elif isinstance(decoded_serial, str) and decoded_serial.strip() and \
                    serial_text != decoded_serial.strip():
                conflict = True
        entry = {
            "module_id": module, "serial_ascii": serial_text,
            "raw_words": raw, "source": source, "conflict": conflict,
        }
        if entry not in result.setdefault(module, []):
            result[module].append(entry)

    investigation = (snapshot.get("pcu_investigation_last_verified") or
                     snapshot.get("pcu_investigation"))
    if isinstance(investigation, Mapping):
        modules = investigation.get("modules")
        if isinstance(modules, Mapping):
            for key, module in modules.items():
                if not isinstance(module, Mapping):
                    continue
                identity = (module.get("identity")
                            if isinstance(module.get("identity"), Mapping)
                            else {})
                raw = identity.get("raw_words",
                                   identity.get("serial_raw_words"))
                # Also consider summary-level raw/serial fields.
                add(identity.get("module_id", module.get("module_id", key)),
                    identity.get("serial_ascii",
                                 module.get("serial_ascii")),
                    raw if raw is not None else module.get("raw_words"),
                    "pcu_investigation")
                module_serial = module.get("serial_ascii")
                identity_serial = identity.get("serial_ascii")
                if isinstance(module_serial, str) and module_serial.strip() and \
                        isinstance(identity_serial, str) and \
                        identity_serial.strip() and \
                        module_serial.strip() != identity_serial.strip():
                    add(module.get("module_id", key), module_serial, None,
                        "pcu_investigation_conflict")
    persisted = snapshot.get("pcu_dual_last_verified")
    if isinstance(persisted, Mapping):
        capture = (persisted.get("capture") if isinstance(
            persisted.get("capture"), Mapping) else persisted)
        identity = (capture.get("identity")
                    if isinstance(capture.get("identity"), Mapping) else {})
        add(identity.get("module_id", capture.get("module")),
            identity.get("serial_ascii"), identity.get("raw_words"),
            "pcu_dual_last_verified")
        restoration = (capture.get("restoration") if isinstance(
            capture.get("restoration"), Mapping) else {})
        journal = (restoration.get("journal") if isinstance(
            restoration.get("journal"), Mapping) else {})
        raw1 = journal.get("original_pcu1_identity_raw_words")
        if isinstance(raw1, (list, tuple)) and raw1:
            add(1, None, raw1, "pcu_dual_last_verified_restoration")
    return result


def _historical_identity_conflicts(
        module_id: int, live_raw: Any, live_serial: Any,
        historical: Mapping[int, Sequence[Mapping[str, Any]]]) -> bool:
    for entry in historical.get(module_id, ()):
        if not isinstance(entry, Mapping):
            continue
        if entry.get("conflict") is True:
            return True
        historical_serial = entry.get("serial_ascii")
        if isinstance(historical_serial, str) and historical_serial.strip() and \
                isinstance(live_serial, str) and live_serial.strip() and \
                historical_serial.strip() != live_serial.strip():
            return True
        historical_raw = entry.get("raw_words")
        if isinstance(historical_raw, (list, tuple)) and \
                isinstance(live_raw, (list, tuple)) and \
                len(historical_raw) >= 2 and len(live_raw) >= 2 and \
                list(historical_raw[1:]) != list(live_raw[1:]):
            return True
    return False


def extract_pcu_modules(raw_snapshot: Mapping[str, Any] | None,
                        latest_payload: Mapping[str, Any] | None,
                        now: datetime) -> dict[int, dict[str, Any]]:
    snapshot = raw_snapshot if isinstance(raw_snapshot, Mapping) else {}
    latest = latest_payload if isinstance(latest_payload, Mapping) else {}
    modules: dict[int, dict[str, Any]] = {}
    dual = snapshot.get("pcu_dual")
    dual_map = dual if isinstance(dual, Mapping) else {}
    restoration = (dual_map.get("restoration")
                   if isinstance(dual_map.get("restoration"), Mapping) else {})
    restoration_required = restoration.get("required") is True
    restoration_verified = restoration.get("verified") is True
    dual_modules = (dual_map.get("modules") if dual_map.get("enabled") is True
                    else None)
    historical_identities = _historical_pcu_identities(snapshot)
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
            raw_identity_words = identity_block.get("raw_words")
            decoded_identity = {}
            if isinstance(raw_identity_words, (list, tuple)) and raw_identity_words:
                try:
                    decoded_identity = decode_pcu_identity(list(raw_identity_words))
                except Exception:
                    decoded_identity = {}
            identity_conflict = _historical_identity_conflicts(
                module_id, raw_identity_words, serial, historical_identities)
            identity_verified = bool(
                not identity_conflict and
                isinstance(serial, str) and serial.strip() and
                module_identity == module_id and
                identity_block.get("outcome") == "success" and
                isinstance(decoded_identity, Mapping) and
                decoded_identity.get("module_id") == module_id and
                decoded_identity.get("serial_ascii") == serial)
            identity_reason = (
                "identity_conflict_historical" if identity_conflict else
                None if identity_verified else "module_identity_not_verified")
            module_max_age_s = _pcu_module_max_age_s(
                snapshot, module_id, entry)
            electrical_ok = electrical_block.get("outcome") == "success"
            state_ok = state_block.get("outcome") == "success"
            selector_check = entry.get("selector_check")
            selector_ok = True
            if isinstance(selector_check, Mapping):
                selector_ok = bool(
                    selector_check.get("consistent") is True and
                    selector_check.get("attribution") != "withheld" and
                    selector_check.get("identity_verified") is not False and
                    selector_check.get("module_identity_verified") is not False and
                    not (selector_check.get("identity_checked") is True and
                         selector_check.get("identity_verified") is not True))
            elif selector_check is not None:
                selector_ok = False
            restoration_settled = bool(
                not restoration_required and
                (module_id == 1 or restoration_verified))
            fresh = bool(entry.get("fresh") is True and
                         electrical_ok and state_ok and selector_ok and
                         identity_verified and restoration_settled)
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
                max(0.0, (now - captured_parsed).total_seconds()) <=
                module_max_age_s)
            live = fresh and age_ok
            displayable = bool(identity_verified and electrical_ok and state_ok
                               and selector_ok)
            power_value = power if displayable else None
            vi_value = vi if displayable else None
            attribution_reason = (
                "pcu_selector_inconsistent" if not selector_ok else
                identity_reason if not identity_verified else
                "module_not_fresh" if power is not None else "measurement_missing")
            modules[module_id] = {
                "module": module_id,
                "source": "omarchy_pcu_dual",
                "serial_ascii": serial,
                "module_identity": module_identity,
                "identity_verified": identity_verified,
                "identity_reason": identity_reason,
                "attribution_withheld": not displayable,
                "attribution_reason": None if displayable else attribution_reason,
                "fresh": live,
                "freshness": "live" if live else (
                    "last_verified" if displayable else "stale_or_unavailable"),
                "captured_at": timestamp,
                "low_side_power_w": _row(
                    power_value, "W",
                    reason=(None if displayable else attribution_reason),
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
                    reason=(None if displayable else attribution_reason),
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

    # Merge persisted automatic PCU 2 last-verified evidence even when live
    # automatic modules are present (MI-06).  It remains explicitly
    # last_verified and is never promoted to live/combined.
    persisted = snapshot.get("pcu_dual_last_verified")
    if isinstance(persisted, Mapping) and persisted.get("module") == 2:
        capture = persisted.get("capture") if isinstance(
            persisted.get("capture"), Mapping) else persisted
        raw_blocks = capture.get("blocks") if isinstance(
            capture.get("blocks"), Mapping) else capture
        persisted_blocks = {
            key: raw_blocks.get(key)
            for key in ("identity", "state_temperature", "electrical")
        }
        if all(isinstance(item, Mapping) for item in persisted_blocks.values()):
            identity_block = persisted_blocks["identity"]
            electrical_block = persisted_blocks["electrical"]
            serial = identity_block.get("serial_ascii")
            try:
                module_identity = int(identity_block.get("module_id"))
            except (TypeError, ValueError):
                module_identity = None
            captured_at = capture.get("captured_at") or \
                electrical_block.get("response_received_at")
            outcomes_ok = all(
                item.get("outcome") in (None, "success")
                for item in persisted_blocks.values())
            raw_identity_words = identity_block.get("raw_words")
            decoded_persisted = {}
            if isinstance(raw_identity_words, (list, tuple)) and raw_identity_words:
                try:
                    decoded_persisted = decode_pcu_identity(list(raw_identity_words))
                except Exception:
                    decoded_persisted = {}
            persisted_restoration = (capture.get("restoration")
                                     if isinstance(capture.get("restoration"), Mapping)
                                     else {})
            restoration_qualified = bool(
                persisted_restoration.get("restoration_verified") is True and
                persisted_restoration.get("restoration_required") is not True)
            identity_verified = bool(
                outcomes_ok and restoration_qualified and
                isinstance(serial, str) and serial.strip() and
                module_identity == 2 and
                isinstance(decoded_persisted, Mapping) and
                decoded_persisted.get("module_id") == 2 and
                decoded_persisted.get("serial_ascii") == serial)
            if identity_verified:
                current = modules.get(2)
                choose = current is None
                if current is not None:
                    current_ts = _dt(current.get("captured_at"))
                    persisted_ts = _dt(captured_at)
                    choose = bool(
                        persisted_ts is not None and
                        (current_ts is None or persisted_ts > current_ts) and
                        current.get("fresh") is not True)
                if choose:
                    lv_v = _finite(electrical_block.get("lv_voltage_v"))
                    lv_i = _finite(electrical_block.get("lv_current_a"))
                    power = _finite(electrical_block.get("lv_power_w"))
                    vi = _finite(capture.get("calculated_lv_vi_w"))
                    if vi is None and lv_v is not None and lv_i is not None:
                        vi = lv_v * lv_i
                    modules[2] = {
                        "module": 2,
                        "source": "omarchy_pcu_dual_last_verified",
                        "serial_ascii": serial,
                        "module_identity": module_identity,
                        "identity_verified": True,
                        "identity_reason": None,
                        "attribution_withheld": False,
                        "attribution_reason": None,
                        "fresh": False,
                        "freshness": "last_verified",
                        "captured_at": captured_at,
                        "low_side_power_w": _row(
                            power, "W", timestamp=captured_at,
                            freshness="last_verified" if power is not None else "unavailable",
                            formula="pcu low-side power 0x602F (persisted last-verified)",
                            sources=[{"name": "pcu_module_2_lv_power_w",
                                      "value": power, "timestamp": captured_at,
                                      "raw_words": electrical_block.get("raw_words")}]),
                        "lv_voltage_v": _row(lv_v, "V", timestamp=captured_at,
                                             freshness="last_verified"),
                        "lv_current_a": _row(lv_i, "A", timestamp=captured_at,
                                             freshness="last_verified"),
                        "calculated_lv_vi_w": _row(
                            vi, "W", timestamp=captured_at,
                            freshness="last_verified" if vi is not None else "unavailable",
                            formula="PCU low-side voltage × current (persisted last-verified)"),
                        "raw_evidence": {
                            "identity_raw_words": persisted_blocks["identity"].get("raw_words"),
                            "state_temperature_raw_words": persisted_blocks["state_temperature"].get("raw_words"),
                            "electrical_raw_words": persisted_blocks["electrical"].get("raw_words"),
                            "persisted_last_verified": True,
                        },
                    }

    # Current selected-module live telemetry plus preserved historical module
    # data (investigation one-shot) only as qualified last-verified values.
    selector_blocks = snapshot.get("blocks") if isinstance(snapshot.get("blocks"), Mapping) else {}
    selector_block = selector_blocks.get("pcu_selector") if isinstance(selector_blocks, Mapping) else None
    selector_check = None
    if isinstance(selector_blocks, Mapping):
        for candidate_name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
            candidate_block = selector_blocks.get(candidate_name)
            if isinstance(candidate_block, Mapping) and isinstance(
                    candidate_block.get("selector_check"), Mapping):
                selector_check = candidate_block.get("selector_check")
                break
    if selector_check is None and isinstance(selector_block, Mapping):
        selector_check = selector_block.get("selector_check")
    if isinstance(selector_check, Mapping):
        sel_identity = (selector_check.get("identity")
                        if isinstance(selector_check.get("identity"), Mapping)
                        else {})
        sel_identity_verified = selector_check.get("identity_verified")
        if sel_identity_verified is None:
            sel_identity_verified = sel_identity.get("verified")
        sel_serial = selector_check.get(
            "identity_serial_ascii", sel_identity.get("serial_ascii"))
        selector_consistent = bool(
            selector_check.get("consistent") is True and
            selector_check.get("attribution") != "withheld" and
            selector_check.get("module_identity_verified") is not False and
            sel_identity_verified is True and
            selector_check.get("identity_checked") is not False and
            isinstance(sel_serial, str) and sel_serial.strip())
    elif isinstance(selector_blocks, Mapping) and selector_blocks:
        selector_consistent = False
    else:
        selector_consistent = True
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
        selected_max_age_s = _selected_pcu_max_age_s(snapshot)
        live_power = _usable_measurement(
            _latest_measurement(latest, "pcu_selected_lv_power_w"), now,
            max_age_s=selected_max_age_s)
        live_voltage = _usable_measurement(
            _latest_measurement(latest, "pcu_selected_lv_voltage_v"), now,
            max_age_s=selected_max_age_s)
        live_current = _usable_measurement(
            _latest_measurement(latest, "pcu_selected_lv_current_a"), now,
            max_age_s=selected_max_age_s)
        summary = inv_modules.get(str(selected)) if isinstance(
            inv_modules.get(str(selected)), Mapping) else {}
        serial = summary.get("serial_ascii")
        summary_id = summary.get("module_id")
        try:
            summary_id = int(summary_id) if summary_id is not None else None
        except (TypeError, ValueError):
            summary_id = None
        historical_serial = (serial.strip()
                             if isinstance(serial, str) and serial.strip()
                             else None)
        live_serial = None
        live_raw = None
        # The persistent selected-identity verification path (used by Labor
        # and supported on ARI) records its verified module/serial directly in
        # selector_check rather than in the older one-shot investigation
        # summary.  Prefer that verified evidence; fall back to the historical
        # summary for legacy ARI captures only, rejecting cross-source serial
        # conflicts.
        if isinstance(selector_check, Mapping):
            sel_serial_verified = selector_check.get(
                "identity_serial_ascii", sel_identity.get("serial_ascii"))
            sel_module_verified = selector_check.get(
                "identity_module_id", sel_identity.get("module_id"))
            if isinstance(sel_serial_verified, str) and \
                    sel_serial_verified.strip():
                live_serial = sel_serial_verified.strip()
                serial = sel_serial_verified
            selected_summary = selector_check.get("selected_identity")
            if isinstance(selected_summary, Mapping):
                raw_candidate = selected_summary.get("identity_raw_words")
                if isinstance(raw_candidate, (list, tuple)):
                    live_raw = list(raw_candidate)
            if live_raw is None:
                raw_candidate = selector_check.get("identity_raw_words")
                if isinstance(raw_candidate, (list, tuple)):
                    live_raw = list(raw_candidate)
            if sel_module_verified is not None:
                try:
                    summary_id = int(sel_module_verified)
                except (TypeError, ValueError):
                    summary_id = None
        identity_conflict = bool(
            (historical_serial and live_serial and
             historical_serial != live_serial) or
            _historical_identity_conflicts(
                selected, live_raw, live_serial, historical_identities))
        identity_verified = bool(
            not identity_conflict and
            isinstance(serial, str) and serial.strip() and
            summary_id == selected)
        identity_reason = (
            "identity_conflict_historical" if identity_conflict else
            None if identity_verified else "module_identity_not_verified")
        live = bool(identity_verified and live_power["usable"] and
                    live_voltage["usable"] and live_current["usable"])
        timestamp = live_power.get("timestamp") or live_voltage.get("timestamp")
        reason = (
            identity_reason if not identity_verified else
            live_power["reason"] if not live_power["usable"] else
            "not_live_fresh")
        vi = live_voltage["value"] * live_current["value"] \
            if live and live_voltage["usable"] and live_current["usable"] else None
        modules[selected] = {
            "module": selected,
            "source": "omarchy_snapshot",
            "serial_ascii": serial,
            "module_identity": summary_id,
            "identity_verified": identity_verified,
            "identity_reason": identity_reason,
            "attribution_withheld": not live,
            "attribution_reason": None if live else reason,
            "fresh": live,
            "freshness": "live" if live else "stale_or_last_verified",
            "captured_at": timestamp,
            "low_side_power_w": _row(
                live_power.get("value") if live else None, "W",
                reason=None if live else reason,
                timestamp=timestamp, freshness="live" if live else "unavailable",
                formula="pcu selected low-side power 0x602F",
                sources=[{"name": "pcu_selected_lv_power_w",
                          "value": live_power.get("value"),
                          "timestamp": live_power.get("timestamp")}]),
            "lv_voltage_v": _row(
                live_voltage.get("value") if live else None,
                "V", reason=reason if not live else live_voltage["reason"],
                timestamp=live_voltage.get("timestamp")),
            "lv_current_a": _row(
                live_current.get("value") if live else None,
                "A", reason=reason if not live else live_current["reason"],
                timestamp=live_current.get("timestamp")),
            "calculated_lv_vi_w": _row(
                vi, "W", reason=None if vi is not None else reason,
                timestamp=live_voltage.get("timestamp"),
                freshness="live" if vi is not None else "unavailable",
                formula="PCU low-side voltage × current"),
            "raw_evidence": {
                "investigation_summary": dict(summary),
                "selector_check": (dict(selector_check)
                                   if isinstance(selector_check, Mapping)
                                   else None),
            },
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
        historical["attribution_withheld"] = not historical["identity_verified"]
        historical["attribution_reason"] = (
            None if historical["identity_verified"]
            else "module_identity_not_verified")
        if not historical["identity_verified"]:
            for field, why in (
                ("low_side_power_w", "module_identity_not_verified"),
                ("lv_voltage_v", "module_identity_not_verified"),
                ("lv_current_a", "module_identity_not_verified"),
                ("calculated_lv_vi_w", "module_identity_not_verified"),
            ):
                row = historical.get(field)
                if isinstance(row, dict):
                    row["value"] = None
                    row["available"] = False
                    row["reason"] = why
                    row["freshness"] = "unavailable"
        else:
            # Last-verified values are preserved for display but never combined
            # as fresh.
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
        if parsed is None or parsed < start or parsed >= end:
            continue
        valid.append((parsed, sample, value, first_value, last_value))
    if len(valid) < 1:
        return {"available": False, "reason": "soc_history_unavailable",
                "value": None, "unit": "pp", "coverage_fraction": 0.0}
    valid.sort(key=lambda item: item[0])
    summary_covered = sum(float(_finite(item[1].get("covered_seconds")) or 0.0)
                          for item in valid)
    soc_gap_count = 0
    soc_max_gap = None
    if summary_covered > 0:
        coverage_raw = summary_covered / duration if duration > 0 else 0.0
        if coverage_raw > 1.0 + 1e-6:
            return {
                "available": False,
                "reason": f"overcoverage_integrity_error_{coverage_raw:.3f}",
                "value": None, "unit": "pp",
                "coverage_fraction": round(coverage_raw, 4),
                "overcoverage": True,
            }
        coverage = coverage_raw
        for item in valid:
            gap_seconds = _finite(item[1].get("gap_count"))
            if gap_seconds:
                soc_gap_count += int(gap_seconds)
            item_gap = _finite(item[1].get("max_gap_s"))
            if item_gap is not None:
                soc_max_gap = item_gap if soc_max_gap is None else max(
                    soc_max_gap, item_gap)
    else:
        # Raw RAM/legacy samples without summary covered_seconds: coverage is
        # the observed interval between consecutive samples bounded by the
        # freshness/max-gap policy, never just first-to-last span.
        observed_seconds = 0.0
        soc_max_gap_policy = FRESHNESS_MAX_AGE_S
        for (prev_t, _prev_sample, _pv, _pf, _pl), \
                (cur_t, _cur_sample, _cv, _cf, _cl) in zip(valid, valid[1:]):
            dt_s = (cur_t - prev_t).total_seconds()
            if dt_s <= 0:
                continue
            if dt_s <= soc_max_gap_policy:
                observed_seconds += dt_s
                soc_max_gap = dt_s if soc_max_gap is None else max(
                    soc_max_gap, dt_s)
            else:
                soc_gap_count += 1
                soc_max_gap = dt_s if soc_max_gap is None else max(
                    soc_max_gap, dt_s)
        coverage = observed_seconds / duration if duration > 0 else 0.0
        if coverage > 1.0 + 1e-6:
            return {
                "available": False,
                "reason": f"overcoverage_integrity_error_{coverage:.3f}",
                "value": None, "unit": "pp",
                "coverage_fraction": round(coverage, 4),
                "overcoverage": True,
            }
    if len(valid) == 1 and summary_covered <= 0:
        return {"available": False, "reason": "insufficient_soc_coverage",
                "value": None, "unit": "pp", "coverage_fraction": 0.0,
                "gap_count": max(1, soc_gap_count),
                "max_gap_s": round(soc_max_gap, 3)
                if soc_max_gap is not None else None}
    if coverage < MIN_ENERGY_COVERAGE_FRACTION:
        return {"available": False, "reason": f"insufficient_soc_coverage_{coverage:.3f}",
                "value": None, "unit": "pp", "coverage_fraction": round(coverage, 4),
                "coverage_fraction_raw": coverage,
                "gap_count": soc_gap_count,
                "max_gap_s": round(soc_max_gap, 3)
                if soc_max_gap is not None else None,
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
        "coverage_fraction_raw": coverage,
        "gap_count": soc_gap_count,
        "max_gap_s": round(soc_max_gap, 3) if soc_max_gap is not None else None,
        "sample_count": len(valid),
        "formula": "battery1_soc(last) − battery1_soc(first) over the aligned selected window",
    }


def _energy_row_extras(acc: Mapping[str, Any],
                       resolution: str | None) -> dict[str, Any]:
    return {
        "requested_duration_s": acc.get("requested_duration_s"),
        "available_duration_s": acc.get("available_duration_s"),
        "valid_integrated_duration_s": acc.get("valid_integrated_duration_s"),
        "missing_duration_s": acc.get("missing_duration_s"),
        "excluded_duration_s": acc.get("excluded_duration_s"),
        "boundary_excluded_duration_s": acc.get("boundary_excluded_duration_s"),
        "covered_seconds": acc.get("valid_integrated_duration_s"),
        "coverage_fraction": acc.get("coverage_fraction"),
        "coverage_fraction_raw": acc.get("coverage_fraction_raw"),
        "capture_count": acc.get("capture_count"),
        "capture_counts_by_channel": acc.get("capture_counts_by_channel"),
        "gap_count": acc.get("gap_count"),
        "max_gap_s": acc.get("max_gap_s"),
        "aligned_buckets": acc.get("aligned_buckets"),
        "union_buckets": acc.get("union_buckets"),
        "aligned_bucket_ratio": acc.get("aligned_bucket_ratio"),
        "common_start": acc.get("common_start"),
        "common_end": acc.get("common_end"),
        "actual_supported_interval": acc.get("actual_supported_interval"),
        "actual_supported_intervals": acc.get("actual_supported_intervals"),
        "available_intervals": acc.get("available_intervals"),
        "legacy_excluded": acc.get("legacy_excluded"),
        "legacy_interval_unavailable": bool(acc.get("legacy_excluded")),
        "duplicate_identical_count": acc.get("duplicate_identical_count"),
        "duplicate_conflict_count": acc.get("duplicate_conflict_count"),
        "boundary_excluded_count": acc.get("boundary_excluded_count"),
        "overcoverage": bool(acc.get("overcoverage")),
        "integrity_errors": list(acc.get("integrity_errors") or []),
        "exclusions": list(acc.get("exclusions") or []),
        "max_observed_capture_skew_s": acc.get(
            "max_observed_capture_skew_s", acc.get("max_observed_skew_s")),
        "skew_excluded_buckets": acc.get("skew_excluded_buckets"),
        "resolution": resolution,
        "half_open_interval": True,
        "exact_interval_required": True,
        "integration_basis": (
            "exact sample-bounded summary intervals fully inside [start,end); "
            "cumulative counters are never compared across different periods; "
            "legacy rows without interval bounds and boundary partial chunks "
            "are explicitly excluded"),
    }


def _energy_row_from_acc(acc: Mapping[str, Any], channel: str,
                         *, formula: str, resolution: str | None,
                         forced_reason: str | None = None,
                         value_override: float | None = None,
                         individual_acc: Mapping[str, Any] | None = None,
                         extra_fields: Mapping[str, Any] | None = None
                         ) -> dict[str, Any]:
    available = bool(acc.get("available")) and forced_reason is None
    value = None
    if available:
        value = (value_override if value_override is not None
                 else acc.get("deltas", {}).get(channel))
    extras = _energy_row_extras(acc, resolution)
    if individual_acc is not None:
        extras.update({
            "displayed_on_common_timeline": True,
            "individual_total_wh": individual_acc.get("deltas", {}).get(channel),
            "individual_available": bool(individual_acc.get("available")),
            "individual_reason": individual_acc.get("reason"),
            "individual_available_intervals": individual_acc.get(
                "available_intervals"),
            "individual_valid_integrated_duration_s": individual_acc.get(
                "valid_integrated_duration_s"),
            "individual_coverage_fraction": individual_acc.get(
                "coverage_fraction_raw"),
            "individual_common_start": individual_acc.get("common_start"),
            "individual_common_end": individual_acc.get("common_end"),
        })
    if extra_fields:
        extras.update(extra_fields)
    return _row(
        value, "Wh",
        reason=forced_reason if forced_reason is not None else acc.get("reason"),
        timestamp=acc.get("common_end"), formula=formula,
        freshness="integrated_summary" if available else "unavailable",
        extra=extras)


def compute_energy_balance(*, device_id: str, window_start: str, window_end: str,
                           resolution: str | None,
                           inverter: Mapping[str, Any],
                           modules: Mapping[int, Mapping[str, Any]],
                           energy_history: Sequence[Mapping[str, Any]],
                           soc: Mapping[str, Any],
                           source: Mapping[str, Any],
                           history_complete: bool = True,
                           pagination: Mapping[str, Any] | None = None) -> dict[str, Any]:
    start = _dt(window_start)
    end = _dt(window_end)
    if start is None or end is None:
        raise ValueError("valid window start and end are required")
    if start >= end:
        raise ValueError("window start must precede end")
    combined_power = combine_power(inverter, modules)
    battery_channel = "integrated_battery_net_wh"
    pcu1_channel = "integrated_pcu_1_lv_net_wh"
    pcu2_channel = "integrated_pcu_2_lv_net_wh"
    forced_reason = None if history_complete else "history_pagination_incomplete_or_truncated"
    inv_energy = accumulate_energy_samples(
        energy_history, [battery_channel], start, end,
        require_coverage_fraction=MIN_ENERGY_COVERAGE_FRACTION)
    pcu1_energy = accumulate_energy_samples(
        energy_history, [pcu1_channel], start, end,
        require_coverage_fraction=MIN_ENERGY_COVERAGE_FRACTION)
    pcu2_energy = accumulate_energy_samples(
        energy_history, [pcu2_channel], start, end,
        require_coverage_fraction=MIN_ENERGY_COVERAGE_FRACTION)
    combined_energy = accumulate_energy_samples(
        energy_history, [pcu1_channel, pcu2_channel], start, end,
        require_coverage_fraction=MIN_ENERGY_COVERAGE_FRACTION,
        min_aligned_ratio=MIN_ALIGNED_BUCKET_RATIO,
        capture_alignment_window_s=PCU_CAPTURE_ALIGNMENT_WINDOW_S)
    residual_energy = accumulate_energy_samples(
        energy_history, [battery_channel, pcu1_channel, pcu2_channel],
        start, end,
        require_coverage_fraction=MIN_ENERGY_COVERAGE_FRACTION,
        min_aligned_ratio=MIN_ALIGNED_BUCKET_RATIO,
        capture_alignment_window_s=PCU_CAPTURE_ALIGNMENT_WINDOW_S)

    # Display comparison rows over one explicit common timeline whenever a
    # multi-source comparison is qualified; individual available intervals and
    # totals remain exposed separately on each row.
    residual_common_active = bool(residual_energy.get("available")) and \
        forced_reason is None and residual_energy.get("deltas")
    combined_common_active = bool(combined_energy.get("available")) and \
        forced_reason is None and combined_energy.get("deltas")
    if residual_common_active:
        inv_display_acc = residual_energy
        pcu1_display_acc = residual_energy
        pcu2_display_acc = residual_energy
        combined_display_acc = residual_energy
        topology = "all_three_strict_common_exact_interval_timeline"
    elif combined_common_active:
        inv_display_acc = inv_energy
        pcu1_display_acc = combined_energy
        pcu2_display_acc = combined_energy
        combined_display_acc = combined_energy
        topology = "pcu1_pcu2_strict_common_exact_interval_timeline"
    else:
        inv_display_acc = inv_energy
        pcu1_display_acc = pcu1_energy
        pcu2_display_acc = pcu2_energy
        combined_display_acc = combined_energy
        topology = "individual_exact_interval_timelines"

    def combined_row() -> dict[str, Any]:
        available = bool(combined_display_acc.get("available")) and \
            forced_reason is None
        value = None
        if available:
            source_deltas = (combined_display_acc.get("deltas") or {})
            pcu1_display = _round(source_deltas.get(pcu1_channel, 0.0)) or 0.0
            pcu2_display = _round(source_deltas.get(pcu2_channel, 0.0)) or 0.0
            value = _round(pcu1_display + pcu2_display)
        return _row(
            value, "Wh",
            reason=forced_reason if forced_reason is not None
            else combined_display_acc.get("reason"),
            timestamp=combined_display_acc.get("common_end"),
            formula="aligned PCU 1 + PCU 2 integrated low-side net energy delta over the same strict common exact intervals",
            freshness="integrated_summary" if available else "unavailable",
            extra={
                **_energy_row_extras(combined_display_acc, resolution),
                "displayed_on_common_timeline": bool(
                    residual_common_active or combined_common_active),
                "individual_pcu_1_total_wh": pcu1_energy.get("deltas", {}).get(pcu1_channel),
                "individual_pcu_2_total_wh": pcu2_energy.get("deltas", {}).get(pcu2_channel),
                "individual_available_intervals": {
                    "pcu_1": pcu1_energy.get("available_intervals"),
                    "pcu_2": pcu2_energy.get("available_intervals"),
                },
            })

    def residual_row() -> dict[str, Any]:
        available = bool(residual_energy.get("available")) and \
            forced_reason is None
        value = None
        deltas = residual_energy.get("deltas") or {}
        battery_common = (float(deltas.get(battery_channel, 0.0))
                          if available else None)
        pcu1_common = (float(deltas.get(pcu1_channel, 0.0))
                       if available else None)
        pcu2_common = (float(deltas.get(pcu2_channel, 0.0))
                       if available else None)
        combined_common = None
        if available:
            pcu1_display = _round(pcu1_common) or 0.0
            pcu2_display = _round(pcu2_common) or 0.0
            combined_common = _round(pcu1_display + pcu2_display)
            battery_display = _round(battery_common) or 0.0
            value = _round(battery_display - combined_common)
        extras = _energy_row_extras(residual_energy, resolution)
        extras.update({
            "battery_wh_on_common_timeline": battery_common,
            "pcu_1_wh_on_common_timeline": pcu1_common,
            "pcu_2_wh_on_common_timeline": pcu2_common,
            "combined_pcu_wh_on_common_timeline": combined_common,
            "residual_equal_battery_minus_combined_on_common_timeline": bool(
                available),
            "interpretation": ("apparent energy residual only; not confirmed "
                               "conversion loss, efficiency or excess energy"),
        })
        return _row(
            value, "Wh",
            reason=forced_reason if forced_reason is not None
            else residual_energy.get("reason"),
            timestamp=residual_energy.get("common_end"),
            formula=("aligned integrated inverter battery net energy − "
                     "aligned combined PCU low-side net energy on one strict "
                     "common exact interval timeline"),
            freshness="integrated_summary" if available else "unavailable",
            extra=extras)

    source_payload = dict(source)
    if pagination is not None:
        source_payload["history_pagination"] = dict(pagination)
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
            "requested_duration_s": round(
                max(0.0, (end - start).total_seconds()), 6),
            "resolution": resolution,
            "interval_semantics": INTERVAL_SEMANTICS,
            "exact_requested_interval": True,
        },
        "source": source_payload,
        "accounting": {
            "contract": ENERGY_ACCOUNTING_CONTRACT,
            "interval_semantics": INTERVAL_SEMANTICS,
            "directional_definition": dict(DIRECTIONAL_DEFINITION),
            "source_conventions": {
                channel: source_convention(channel)
                for channel in (
                    "battery1_power", "pcu_selected_lv_power_w",
                    "inverter_active_power_total", "pcc_active_power_total",
                    "load_active_power_total", "pv1_power", "pv2_power")
            },
        },
        "source_convention": source_convention("battery1_power"),
        "source_conventions": {
            channel: source_convention(channel)
            for channel in (
                "battery1_power", "pcu_selected_lv_power_w",
                "inverter_active_power_total", "pcc_active_power_total",
                "load_active_power_total", "pv1_power", "pv2_power")
        },
        "directional_definition": dict(DIRECTIONAL_DEFINITION),
        "history_pagination": dict(pagination or {}),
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
                "attribution_withheld": module.get("attribution_withheld"),
                "attribution_reason": module.get("attribution_reason"),
                "fresh": module.get("fresh"),
                "freshness": module.get("freshness"),
                "captured_at": module.get("captured_at"),
                "low_side_power_w": module.get("low_side_power_w"),
                "calculated_lv_vi_w": module.get("calculated_lv_vi_w"),
            }
            for module_id, module in sorted(modules.items())
        },
        "energy_timeline_topology": topology,
        "energy": {
            "integrated_inverter_battery_net_wh": _energy_row_from_acc(
                inv_display_acc, battery_channel,
                formula="net integrated battery1_power Wh delta over the selected common exact window",
                resolution=resolution, forced_reason=forced_reason,
                value_override=(
                    inv_display_acc.get("deltas", {}).get(battery_channel)
                    if inv_display_acc is residual_energy else None),
                individual_acc=inv_energy),
            "integrated_pcu_1_lv_net_wh": _energy_row_from_acc(
                pcu1_display_acc, pcu1_channel,
                formula="net integrated PCU 1 low-side power Wh delta over the selected common exact window",
                resolution=resolution, forced_reason=forced_reason,
                value_override=(
                    pcu1_display_acc.get("deltas", {}).get(pcu1_channel)
                    if pcu1_display_acc is not pcu1_energy else None),
                individual_acc=pcu1_energy),
            "integrated_pcu_2_lv_net_wh": _energy_row_from_acc(
                pcu2_display_acc, pcu2_channel,
                formula="net integrated PCU 2 low-side power Wh delta over the selected common exact window",
                resolution=resolution, forced_reason=forced_reason,
                value_override=(
                    pcu2_display_acc.get("deltas", {}).get(pcu2_channel)
                    if pcu2_display_acc is not pcu2_energy else None),
                individual_acc=pcu2_energy),
            "combined_pcu_lv_net_wh": combined_row(),
            "apparent_energy_residual_wh": residual_row(),
            "soc_change_pp": dict(soc),
        },
        "alignment": {
            "power_alignment_window_s": POWER_ALIGNMENT_WINDOW_S,
            "freshness_max_age_s": FRESHNESS_MAX_AGE_S,
            "energy_min_coverage_fraction": MIN_ENERGY_COVERAGE_FRACTION,
            "energy_min_aligned_bucket_ratio": MIN_ALIGNED_BUCKET_RATIO,
            "pcu_capture_alignment_window_s": PCU_CAPTURE_ALIGNMENT_WINDOW_S,
            "common_timeline_policy": (
                "all multi-source comparisons use strict common exact summary "
                "interval buckets; individual channel available intervals are "
                "exposed separately; boundary partial chunks and legacy rows "
                "without interval bounds are excluded, never clipped or "
                "reinterpreted proportionally"),
            "combined_requires": [
                "both module values present and live/fresh",
                "both module identities verified",
                "capture timestamps within the alignment window",
                "aligned common exact summary buckets with sufficient coverage",
            ],
        },
        "limitations": [
            "Inverter battery and PCU 1/PCU 2 samples are not simultaneous; combined power is withheld unless live, identity-verified and timestamp-aligned within the alignment window.",
            "PCU 2 historical one-shot captures and persisted last-verified captures are last-verified values, not live data, and are never combined into live aggregates or promoted to live.",
            "Integrated energy uses exact sample-bounded summary intervals fully inside the requested half-open window; boundary partial chunks and legacy rows without interval bounds are explicitly excluded/unavailable and never proportionally allocated or reinterpreted as exact requested energy.",
            "PCU individual, combined and residual energies use strict common observation intervals; apparent energy residual equals battery minus combined PCU energy on that common timeline only when compatible and is never derived from incompatible windows.",
            "Cumulative counters are never compared across different integration periods.",
            "Apparent power and energy residuals are descriptive differences only; they are not confirmed conversion losses, efficiency or excess energy.",
            "No additional Modbus requests or measurement logging are performed; values reuse existing snapshots and persisted RAM-first summaries.",
        ],
    }
