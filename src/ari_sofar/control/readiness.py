"""Fail-closed control-readiness evaluator consuming verified measurements.

This evaluator is strictly read-only.  Even when every technical check is
READY, physical control remains locked and physical write authorization is
always false in Phase 4.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from ari_sofar.ems.models import iso_now, parse_timestamp
from ari_sofar.control.bms import evaluate_bms
from ari_sofar.control.faults import classify_bms_alarm_status, classify_fault_status
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY, FreshnessPolicy
from ari_sofar.control.models import (ControlReadinessStatus, ReadinessBlocker,
                     ReadinessReport)
from ari_sofar.control.operating_modes import (
    device_peak_shaving_mode4_supported,
)
from ari_sofar.control.registers import (REMOTE1_MASK_ADDRESS, REMOTE3_MASK_ADDRESS,
                        mask_self_bits_set, mask_supports_address,
                        parse_mask_evidence)

REQUIRED_CONTROL_MEASUREMENTS = (
    "pcc_active_power_total_w",
    "battery_power_w",
    "battery_voltage_v",
    "battery_current_a",
    "battery_soc_pct",
    "battery_temperature_c",
    "dc_bus_voltage_v",
    "inverter_operating_state",
    "energy_management_mode",
    "fault_indicators",
)

REQUIRED_CAPABILITY_TARGETS = (
    (0x1110, 1, "energy_storage_mode"),
    (0x1184, 2, "passive_timeout_group"),
    (0x1187, 2, "passive_manual_gdes"),
    (0x1189, 2, "passive_battery_min"),
    (0x118B, 2, "passive_battery_max"),
)

_OWNERSHIP_READY = frozenset({
    "exclusive_available", "control_owner", "exclusive_control_ownership",
    "acquired_exclusive", "simulated_exclusive", "bench_exclusive",
})
_WATCHDOG_READY = frozenset({"verified", "simulation_verified", "ready"})
_RESTORATION_READY = frozenset({"ready", "verified", "prepared"})

CAPABILITY_MASK_CONTROL_MAX_AGE_S = 600.0

_STATUS_PRIORITY = [
    ControlReadinessStatus.BLOCKED_BY_FAULT.value,
    ControlReadinessStatus.BLOCKED_BY_BMS.value,
    ControlReadinessStatus.BLOCKED_BY_OWNERSHIP.value,
    ControlReadinessStatus.BLOCKED_BY_CONFIGURATION.value,
    ControlReadinessStatus.UNSUPPORTED.value,
    ControlReadinessStatus.STALE.value,
    ControlReadinessStatus.UNKNOWN.value,
    ControlReadinessStatus.NOT_READY.value,
]


def _field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _freshness_status(evaluation) -> str:
    if evaluation is None:
        return "unknown"
    classification = evaluation.classification
    if classification == "unsupported":
        return ControlReadinessStatus.UNSUPPORTED.value
    if classification == "stale":
        return ControlReadinessStatus.STALE.value
    if classification == "invalid":
        return ControlReadinessStatus.NOT_READY.value
    if classification in ("unknown",):
        return ControlReadinessStatus.UNKNOWN.value
    if classification in ("display_usable", "research_usable"):
        return ControlReadinessStatus.STALE.value
    return "ok"


def _capability_evidence(evidence: Mapping[str, Any] | None,
                         now: datetime | None = None) -> dict[str, Any]:
    source = dict(evidence or {})
    provenance = source.get("provenance")
    if not isinstance(provenance, Mapping):
        provenance = {}
    result: dict[str, Any] = {
        "remote1_mask": {"address": REMOTE1_MASK_ADDRESS, "status": "missing",
                         "words": None, "self_bits_valid": False,
                         "required_targets": {}},
        "remote3_mask": {"address": REMOTE3_MASK_ADDRESS, "status": "missing",
                         "words": None, "self_bits_valid": False,
                         "required_targets": {}},
    }
    masks = {
        "remote1_mask": (source.get("remote1_mask", source.get("remote_control_mask")),
                         REMOTE1_MASK_ADDRESS, 0x1100, 0x1140),
        "remote3_mask": (source.get("remote3_mask", source.get("remote3_mask_words")),
                         REMOTE3_MASK_ADDRESS, 0x1180, 0x11C0),
    }
    provenance_keys = {
        "remote1_mask": ("remote_control_mask", "remote1_mask"),
        "remote3_mask": ("remote3_mask", "remote3_mask_words"),
    }
    for key, (raw, base, lower, upper) in masks.items():
        words = parse_mask_evidence(raw)
        item = result[key]
        item["words"] = words
        record = None
        for candidate in provenance_keys[key]:
            value = provenance.get(candidate)
            if isinstance(value, Mapping):
                record = value
                break
        observed_at = record.get("observed_at") if record else None
        item["observed_at"] = observed_at
        item["age_s"] = None
        item["freshness"] = "unknown_not_supplied"
        item["max_age_control_s"] = CAPABILITY_MASK_CONTROL_MAX_AGE_S
        if record is not None:
            observed = parse_timestamp(observed_at)
            reference = now or datetime.now(timezone.utc)
            if observed is None:
                item["freshness"] = "invalid_timestamp"
            else:
                age = (reference - observed).total_seconds()
                item["age_s"] = round(age, 3)
                if age < -1.0:
                    item["freshness"] = "invalid_timestamp"
                elif age <= CAPABILITY_MASK_CONTROL_MAX_AGE_S:
                    item["freshness"] = "control_usable"
                else:
                    item["freshness"] = "stale"
        if words is None:
            item["status"] = "missing"
            continue
        item["self_bits_valid"] = mask_self_bits_set(words)
        item["status"] = "valid" if item["self_bits_valid"] else "capability_unknown"
        if base == REMOTE1_MASK_ADDRESS:
            targets = [(addr, width, name) for addr, width, name in REQUIRED_CAPABILITY_TARGETS
                       if lower <= addr < upper]
            if not any(addr == 0x1110 for addr, _w, _n in targets):
                targets.append((0x1110, 1, "energy_storage_mode"))
        else:
            targets = [(addr, width, name) for addr, width, name in REQUIRED_CAPABILITY_TARGETS
                       if lower <= addr < upper]
        item["required_targets"] = {
            name: {
                "address": addr, "address_hex": f"0x{addr:04X}",
                "width": width,
                "supported": bool(item["self_bits_valid"] and
                                  mask_supports_address(words, base, addr, width)),
            }
            for addr, width, name in targets
        }
        item["all_required_supported"] = bool(
            item["self_bits_valid"] and item["required_targets"] and
            all(entry["supported"] for entry in item["required_targets"].values()))
    return result


def _authorization_status(authorization: Any, device_id: str,
                          now: datetime) -> dict[str, Any]:
    if authorization is None:
        return {
            "status": "not_granted",
            "authorized": False,
            "physical_write_authorized": False,
            "reason": "no_operator_authorization_present",
        }
    if hasattr(authorization, "to_public_dict"):
        data = authorization.to_public_dict()
    elif isinstance(authorization, Mapping):
        data = {key: value for key, value in authorization.items()
                if not any(token in key.lower() for token in
                           ("token", "secret", "password", "credential"))}
    else:
        return {"status": "invalid", "authorized": False,
                "physical_write_authorized": False,
                "reason": "unrecognized_authorization_object"}
    status = "granted"
    reasons = []
    if data.get("revoked"):
        status = "revoked"; reasons.append("authorization_revoked")
    if data.get("device_id") not in (None, device_id):
        status = "wrong_device"; reasons.append("authorization_device_mismatch")
    expires = parse_timestamp(data.get("expires_at"))
    if expires is None:
        status = "invalid"; reasons.append("authorization_expiry_missing_or_invalid")
    elif expires <= now:
        status = "expired"; reasons.append("authorization_expired")
    issued = parse_timestamp(data.get("issued_at"))
    if issued is not None and issued > now:
        status = "not_yet_valid"; reasons.append("authorization_not_yet_valid")
    authorized = status == "granted"
    data.update({
        "status": status if status != "granted" else "valid",
        "authorized": authorized,
        "physical_write_authorized": False,
        "reason": reasons or ["operator_authorization_valid_for_simulation_only"],
        "note": "Control readiness is independent of operator write authorization",
    })
    return data


def evaluate_control_readiness(
    frame,
    *,
    policy: FreshnessPolicy | None = None,
    reference_time: str | None = None,
    device: Any = None,
    transport: str | None = None,
    firmware: str | None = None,
    capability_evidence: Mapping[str, Any] | None = None,
    operator_authorization: Any = None,
    ownership_status: str | Mapping[str, Any] | None = None,
    ownership_detail: Mapping[str, Any] | None = None,
    watchdog_status: str | Mapping[str, Any] | None = None,
    restoration_plan_status: str | Mapping[str, Any] | None = None,
    communication_health: Mapping[str, Any] | None = None,
    current_semantics_verified: bool = False,
    voltage_boundary_verified: bool = False,
    units_verified: bool = False,
    required_measurements: tuple[str, ...] = REQUIRED_CONTROL_MEASUREMENTS,
    device_identity: Mapping[str, Any] | None = None,
    configuration_readback: Mapping[str, Any] | None = None,
) -> ReadinessReport:
    policy = policy or DEFAULT_FRESHNESS_POLICY
    reference = reference_time or frame.reference_time
    now = parse_timestamp(reference) or datetime.now(timezone.utc)
    freshness = policy.evaluate_frame(frame, reference_time=reference)
    device_id = frame.device_id
    device_name = frame.device_name or device_id
    metadata = dict(frame.metadata or {})
    capabilities = dict(frame.capabilities or {})
    firmware_value = (firmware if firmware is not None else
                      (metadata.get("device_firmware") or
                       capabilities.get("device_firmware") or
                       _field(device, "firmware")))
    transport_value = (transport if transport is not None else
                       (_field(device, "transport") or metadata.get("transport")))
    blockers: list[ReadinessBlocker] = []

    def block(code: str, status: str | ControlReadinessStatus, category: str,
              detail: str, **evidence) -> None:
        blockers.append(ReadinessBlocker(
            code=code, status=status.value if isinstance(status, ControlReadinessStatus) else status,
            category=category, detail=detail, evidence=dict(evidence)))

    # Identity and evidence validity.
    identity = {
        "device_id": device_id,
        "device_name": device_name,
        "model": metadata.get("device_model") or _field(device, "model"),
        "firmware": firmware_value,
        "protocol_version": metadata.get("protocol_version") or _field(device, "protocol_version"),
        "catalogue": metadata.get("catalogue") or capabilities.get("catalogue"),
        "source": getattr(frame, "source", None),
        "cycle_id": getattr(frame, "cycle_id", None),
        "device_identity_supplied": dict(device_identity or {}),
    }
    validation = getattr(frame, "validation", None)
    if validation is None:
        block("validation_missing", "UNKNOWN", "identity",
              "measurement frame has no validation result")
    else:
        identity["identity_valid"] = validation.identity_valid
        identity["timestamp_consistent"] = validation.timestamp_consistent
        if not validation.identity_valid:
            block("device_identity_invalid", "NOT_READY", "identity",
                  "device identity validation failed")
        if not validation.timestamp_consistent:
            block("timestamp_inconsistent", "STALE", "time",
                  "measurement timestamp consistency check failed")
    if not firmware_value:
        block("firmware_identity_missing", "UNKNOWN", "identity",
              "firmware identity is required before control readiness")
    if not transport_value:
        block("transport_identity_missing", "UNKNOWN", "identity",
              "transport identity is required before control readiness")

    # Communication health.
    comm = dict(communication_health or {})
    cycle_outcome = metadata.get("cycle_communication_outcome")
    cycle_complete = metadata.get("cycle_complete")
    comm.update({
        "frame_validation_status": validation.status if validation else None,
        "cycle_communication_outcome": cycle_outcome,
        "cycle_complete": cycle_complete,
        "errors": list(validation.errors) if validation else ["validation_missing"],
        "source": metadata.get("production_database_read_only", False),
    })
    validation_errors = list(validation.errors) if validation else ["validation_missing"]
    if validation_errors:
        block("communication_or_validation_errors", "NOT_READY",
              "communication", "frame validation errors present",
              errors=validation_errors)
    if cycle_outcome not in (None, "success"):
        block("cycle_communication_not_success", "NOT_READY",
              "communication", f"latest cycle outcome is {cycle_outcome!r}",
              outcome=cycle_outcome)
    if cycle_complete is False:
        block("acquisition_cycle_incomplete", "NOT_READY",
              "communication", "latest acquisition cycle is incomplete")

    # Capability evidence.
    capability = _capability_evidence(capability_evidence, now=now)
    for name, item in capability.items():
        if item["status"] == "missing":
            block(f"{name}_missing", "UNSUPPORTED", "capability",
                  f"{name} capability evidence is missing", mask=name)
        elif not item["self_bits_valid"]:
            block(f"{name}_invalid_self_bits", "UNSUPPORTED", "capability",
                  f"{name} self capability bits are not valid",
                  raw_words=item.get("words"))
        elif not item.get("all_required_supported"):
            unsupported = [key for key, value in item["required_targets"].items()
                           if not value["supported"]]
            block(f"{name}_targets_unsupported", "UNSUPPORTED", "capability",
                  f"{name} does not declare required control registers",
                  unsupported=unsupported)
        if item.get("freshness") in ("stale", "invalid_timestamp"):
            block(f"{name}_{item['freshness']}", "STALE", "capability",
                  f"{name} capability evidence is {item['freshness']}",
                  observed_at=item.get("observed_at"), age_s=item.get("age_s"),
                  max_age_control_s=CAPABILITY_MASK_CONTROL_MAX_AGE_S)

    # Required control measurement freshness.
    measurement_freshness: dict[str, Any] = {}
    measurement_timestamps: dict[str, Any] = {}
    for name, evaluation in freshness.items():
        if evaluation.usable_for_control or name in required_measurements or name in {
                "battery_charge_limit_w", "battery_discharge_limit_w",
                "battery_charge_limit_w_derived", "battery_discharge_limit_w_derived"}:
            measurement_freshness[name] = evaluation.to_dict()
        if evaluation.observed_at is not None or name in required_measurements:
            measurement_timestamps[name] = {
                "observed_at": evaluation.observed_at,
                "age_s": (None if evaluation.age_s is None
                          else round(evaluation.age_s, 3)),
                "freshness": evaluation.classification,
            }
    for name in required_measurements:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None:
            block(f"required_measurement_missing_{name}", "UNKNOWN",
                  "measurement_freshness", f"required measurement {name} is missing",
                  measurement=name)
            continue
        if evaluation.usable_for_control:
            continue
        if evaluation.classification == "unsupported":
            status = ControlReadinessStatus.UNSUPPORTED
        elif evaluation.classification in ("stale", "display_usable", "research_usable"):
            status = ControlReadinessStatus.STALE
        elif evaluation.classification == "invalid":
            status = ControlReadinessStatus.NOT_READY
        else:
            status = ControlReadinessStatus.UNKNOWN
        block(f"required_measurement_not_control_usable_{name}", status,
              "measurement_freshness",
              f"required measurement {name} is {evaluation.classification} "
              f"({evaluation.reason})",
              measurement=name, age_s=evaluation.age_s,
              max_age_control_s=evaluation.max_age_control_s)

    # Operating mode.
    mode_measurement = frame.measurements.get("energy_management_mode")
    mode_eval = freshness.get("energy_management_mode")
    operating_mode: dict[str, Any] = {
        "documented_register": "0x1110",
        "value": mode_measurement.value if mode_measurement else None,
        "observed_at": mode_measurement.observed_at if mode_measurement else None,
        "age_s": mode_eval.age_s if mode_eval else None,
        "freshness": mode_eval.classification if mode_eval else "unknown",
        "status": "unknown",
    }
    mode_names = {0: "self_use", 1: "time_of_use_tariff",
                  2: "timed_charge_discharge", 3: "passive",
                  4: "peak_shaving"}
    mode_value = getattr(mode_measurement, "value", None)
    if (isinstance(mode_value, (int, float)) and
            not isinstance(mode_value, bool) and int(mode_value) in mode_names):
        operating_mode["mode_name"] = mode_names[int(mode_value)]
        operating_mode["passive_mode_active"] = int(mode_value) == 3
    if mode_measurement is None or mode_measurement.value is None:
        block("energy_management_mode_missing", "UNKNOWN", "operating_mode",
              "energy storage mode is unavailable")
    elif mode_eval is None or not mode_eval.usable_for_control:
        block("energy_management_mode_not_control_fresh",
              _freshness_status(mode_eval), "operating_mode",
              f"energy storage mode is {mode_eval.classification if mode_eval else 'unknown'}",
              age_s=mode_eval.age_s if mode_eval else None)
    elif mode_measurement.value not in (0, 1, 2, 3, 4):
        operating_mode["status"] = "unknown_enumeration"
        block("energy_management_mode_unknown_enumeration", "UNKNOWN",
              "operating_mode", f"unknown energy storage mode {mode_measurement.value!r}")
    else:
        operating_mode.update(
            status="available",
            mode_name=mode_names[int(mode_measurement.value)],
            passive_mode_active=(int(mode_measurement.value) == 3),
            peak_shaving_mode_active=(int(mode_measurement.value) == 4))
        allowed_modes = ((0, 3, 4) if device_peak_shaving_mode4_supported(device)
                         else (0, 3))
        if int(mode_measurement.value) not in allowed_modes:
            block("energy_management_mode_not_supported_for_control",
                  "BLOCKED_BY_CONFIGURATION", "operating_mode",
                  "only self-use (0) baseline or Passive (3) is in the "
                  "uncommissioned command scope; mode 4 requires explicit "
                  "device-specific reviewed configuration/commissioning",
                  value=mode_measurement.value)

    # Operating state.
    state_measurement = frame.measurements.get("inverter_operating_state")
    state_eval = freshness.get("inverter_operating_state")
    operating_state: dict[str, Any] = {
        "documented_register": "0x0404",
        "value": state_measurement.value if state_measurement else None,
        "observed_at": state_measurement.observed_at if state_measurement else None,
        "age_s": state_eval.age_s if state_eval else None,
        "freshness": state_eval.classification if state_eval else "unknown",
        "grid_connected": False,
        "standby": None,
        "fault": None,
        "warning": None,
        "status": "unknown",
        "state_name": None,
    }
    if (state_measurement is not None and state_measurement.value == 2):
        operating_state["state_name"] = "grid_connected_on_grid"
    elif (state_measurement is not None and state_measurement.value is not None):
        operating_state["state_name"] = "not_grid_connected"
    if state_measurement is None or state_measurement.value is None:
        block("operating_state_missing", "UNKNOWN", "operating_state",
              "inverter operating state is unavailable")
    elif state_eval is None or not state_eval.usable_for_control:
        block("operating_state_not_control_fresh",
              _freshness_status(state_eval), "operating_state",
              f"operating state is {state_eval.classification if state_eval else 'unknown'}",
              age_s=state_eval.age_s if state_eval else None)
    elif state_measurement.value == 2:
        operating_state.update(status="grid_connected_on_grid",
                               grid_connected=True)
    else:
        operating_state.update(status="not_grid_connected",
                               grid_connected=False)
        block("operating_state_not_grid_connected", "NOT_READY",
              "operating_state",
              f"operating state code {state_measurement.value!r} is not documented on-grid code 2",
              value=state_measurement.value)

    # BMS permissions and dynamic limits.
    bms = evaluate_bms(
        frame, freshness,
        current_semantics_verified=current_semantics_verified,
        voltage_boundary_verified=voltage_boundary_verified,
        units_verified=units_verified)
    for key, label in (("charge_permission", "charge"),
                       ("discharge_permission", "discharge")):
        item = bms[key]
        if item["status"] == "permitted":
            continue
        status = ControlReadinessStatus.BLOCKED_BY_BMS
        if item["status"] == "stale":
            status = ControlReadinessStatus.STALE
        elif item["status"] == "unsupported":
            status = ControlReadinessStatus.UNSUPPORTED
        elif item["status"] in ("unknown", "denied"):
            status = ControlReadinessStatus.BLOCKED_BY_BMS
        block(f"bms_{label}_permission_{item['status']}", status, "bms",
              f"BMS {label} permission is {item['status']}",
              source=item.get("source"), reasons=item.get("reasons"))
    for key, label in (("charge_limit", "charge"), ("discharge_limit", "discharge")):
        item = bms[key]
        if item["usable_for_control"]:
            continue
        status = ControlReadinessStatus.BLOCKED_BY_BMS
        if item["status"] == "stale":
            status = ControlReadinessStatus.STALE
        elif item["status"] == "unsupported":
            status = ControlReadinessStatus.UNSUPPORTED
        elif item["status"] == "unknown":
            status = ControlReadinessStatus.UNKNOWN
        block(f"dynamic_bms_{label}_limit_{item['status']}", status, "bms",
              f"dynamic BMS {label} power limit is {item['status']}",
              reasons=item.get("reasons"),
              derived_candidate_status=(item.get("derived_candidate") or {}).get(
                  "validation_status"))

    comm_bms = bms.get("communication_status") or {"status": "unknown"}
    if comm_bms.get("status") == "confirmed_fault":
        block("bms_communication_fault", "BLOCKED_BY_BMS", "bms",
              "BMS communication status reports fault",
              reasons=comm_bms.get("reasons"))
    elif comm_bms.get("status") in ("stale", "unsupported", "unknown", "invalid"):
        status = (ControlReadinessStatus.STALE if comm_bms.get("status") == "stale"
                  else ControlReadinessStatus.UNSUPPORTED if comm_bms.get("status") == "unsupported"
                  else ControlReadinessStatus.BLOCKED_BY_BMS)
        block(f"bms_communication_status_{comm_bms.get('status')}", status, "bms",
              f"BMS communication status is {comm_bms.get('status')}",
              reasons=comm_bms.get("reasons"))

    # Fault status.
    fault_status = classify_fault_status(frame, freshness)
    if fault_status["status"] == "confirmed_fault":
        block("confirmed_fault_active", "BLOCKED_BY_FAULT", "fault",
              "documented active fault bits present",
              active=fault_status["active"][:20],
              unknown_active=fault_status["unknown_active"][:20])
    elif fault_status["status"] == "unknown_fault_status":
        status = (ControlReadinessStatus.BLOCKED_BY_FAULT
                  if fault_status["unknown_active"] else
                  ControlReadinessStatus.UNKNOWN)
        block("fault_status_unknown", status, "fault",
              "fault status is not confirmed fault-free",
              reasons=fault_status["reasons"],
              coverage_complete=fault_status["coverage_complete"])
    elif fault_status["status"] == "stale_fault_information":
        block("fault_information_stale", "STALE", "fault",
              "fault word evidence is not control-fresh",
              age_s=fault_status["age_s"])
    elif fault_status["status"] == "unsupported_fault_information":
        block("fault_information_unsupported", "UNSUPPORTED", "fault",
              "fault information is unsupported/unavailable")

    # BMS alarm/protection evidence.
    bms_alarm = classify_bms_alarm_status(frame, freshness)
    if bms_alarm["status"] == "confirmed_fault":
        block("bms_protection_active", "BLOCKED_BY_BMS", "bms_alarm",
              "BMS protection state indicates active protection")
    elif bms_alarm["status"] == "unknown":
        low_temperature = bms_alarm.get("low_temperature_charging") or {}
        block("bms_alarm_status_unknown", "BLOCKED_BY_BMS", "bms_alarm",
              "BMS alarm/protection status is unknown or unresolved; raw alarm "
              "bits are preserved and not suppressed. Word-0 bit 12 / combined "
              "U32 bit 28 is firmware-identified as 'Battery low-temperature "
              "charging indication' with firmware-default hysteresis "
              "(V010033 activate <=5.0 C / release >10.9 C; V010012 <=5.0 C / "
              ">5.9 C; defaults only, runtime configuration unverified). "
              "Observed battery charging while the flag is set shows it is not "
              "an established unconditional charging prohibition, and it is "
              "not treated as harmless; exact charging-permission interaction "
              "remains unverified.",
              reasons=bms_alarm["reasons"],
              low_temperature_charging_indication=low_temperature,
              not_established_unconditional_charging_prohibition=True,
              observed_charging_while_bit28_set=True)
    elif bms_alarm["status"] == "stale":
        block("bms_alarm_status_stale", "STALE", "bms_alarm",
              "BMS alarm/protection evidence is not control-fresh")
    elif bms_alarm["status"] == "unsupported":
        block("bms_alarm_status_unsupported", "UNSUPPORTED", "bms_alarm",
              "BMS alarm/protection evidence is unsupported")
    elif bms_alarm["status"] == "invalid":
        block("bms_alarm_status_invalid", "NOT_READY", "bms_alarm",
              "BMS alarm/protection evidence is invalid")

    # Exclusive ownership.
    ownership = dict(ownership_detail or {})
    if isinstance(ownership_status, Mapping):
        ownership = {**dict(ownership_status), **ownership}
        own_status = ownership.get("status") or ownership.get("ownership_status")
    else:
        own_status = ownership_status if ownership_status is not None else ownership.get("status")
    ownership.update({"status": own_status or "not_established",
                      "exclusive_control_ownership": own_status in _OWNERSHIP_READY,
                      "note": ("Future physical control requires exclusive "
                               "coordination with the normal acquisition worker")})
    if own_status not in _OWNERSHIP_READY:
        block("control_ownership_not_exclusive", "BLOCKED_BY_OWNERSHIP",
              "ownership", "exclusive control ownership is not established",
              ownership_status=own_status)

    # Watchdog readiness.
    watchdog = (dict(watchdog_status) if isinstance(watchdog_status, Mapping)
                else {"status": watchdog_status if watchdog_status is not None
                      else "unverified"})
    watchdog_ready = watchdog.get("status") in _WATCHDOG_READY
    readback = dict(configuration_readback or {})
    watchdog_configuration = {}
    for key in ("passive_timeout", "passive_timeout_action"):
        if key in readback:
            watchdog_configuration[key] = readback[key]
    watchdog.update({"ready": watchdog_ready, "physical_verification": False,
                     "configuration": watchdog_configuration,
                     "configuration_read_only": True,
                     "note": ("Manufacturer timeout/fallback semantics and "
                              "physical behaviour remain unverified")})
    if not watchdog_ready:
        block("watchdog_not_verified", "UNKNOWN", "watchdog",
              f"watchdog readiness is {watchdog.get('status')}",
              simulation_only=True)

    # Restoration plan readiness.
    restoration = (dict(restoration_plan_status)
                   if isinstance(restoration_plan_status, Mapping)
                   else {"status": restoration_plan_status
                         if restoration_plan_status is not None else "not_prepared"})
    restoration_ready = restoration.get("status") in _RESTORATION_READY
    restoration.update({"ready": restoration_ready,
                        "software_rollback_not_independent_electrical_shutdown": True})
    if not restoration_ready:
        block("restoration_plan_not_ready", "NOT_READY", "restoration",
              f"restoration plan status is {restoration.get('status')}")

    authorization = _authorization_status(operator_authorization, device_id, now)
    if blockers:
        present = {item.status for item in blockers}
        overall = next((status for status in _STATUS_PRIORITY if status in present),
                       ControlReadinessStatus.NOT_READY.value)
    else:
        overall = ControlReadinessStatus.READY.value
    reasons = [item.code for item in blockers]
    notes = [
        "Phase 4 physical control is locked; readiness is not authorization to write",
        "A successful Modbus acknowledgement and matching readback do not prove physical power response",
    ]
    if not authorization["authorized"]:
        notes.append("Operator authorization is not active; no write could be armed")
    if watchdog.get("status") == "simulation_verified":
        notes.append("Watchdog verified in simulation only; physical semantics unverified")
    return ReadinessReport(
        device_id=device_id, device_name=device_name,
        firmware=firmware_value, transport=transport_value,
        evaluation_time=iso_now(), overall_status=overall,
        physical_control_locked=True, physical_write_authorized=False,
        physical_transmission=False, readiness_reasons=reasons,
        blockers=blockers, identity=identity,
        measurement_freshness=measurement_freshness,
        measurement_timestamps=measurement_timestamps,
        operating_mode=operating_mode, operating_state=operating_state,
        bms=bms, dynamic_power_limits={
            "charge": bms["charge_limit"],
            "discharge": bms["discharge_limit"],
        },
        fault_status=fault_status, bms_alarm_status=bms_alarm,
        communication_health=comm,
        register_capability_evidence=capability,
        configuration_readback=readback,
        operator_authorization=authorization,
        control_ownership=ownership, watchdog=watchdog,
        restoration_plan=restoration, notes=notes)
