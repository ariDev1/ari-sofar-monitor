"""Reproducible control-configuration profiles (save, compare, diff/reproduce).

Profiles are owner-only local JSON snapshots of *observed/verified* inverter
control settings, firmware/protocol identity and firmware-semantics metadata.
They are research/reproducibility aids only: loading a profile never transmits
a write, and a reproduction plan is always advisory and must pass through the
existing explicit authorization -> fresh preflight -> gateway write/readback ->
ordered restoration control path.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping

from ari_sofar.ems.simulator import encode_i32

PROFILE_CONTRACT = "control_configuration_profile_v1"
PROFILE_SCHEMA_VERSION = 1
PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PROFILE_FIELDS = (
    "energy_storage_mode", "timeout_s", "timeout_action", "gdes_w", "blo_w",
    "bup_w", "allowed_feed_in_w", "allowed_grid_import_w",
    "feed_in_limitation_mode", "feed_in_power_limit_w", "unbalanced_support",
    "power_control_flags", "active_export_limit", "active_import_limit",
    "reactive_power_setpoint", "power_factor_setpoint",
    "active_power_limit_speed", "reactive_power_response_time",
    "pcc_purchase_control_enable", "pcc_purchase_power_limit_w",
    "pcc_power_bias_w", "timed_control_enable",
    "peak_shaving_max_import_power_w", "peak_shaving_max_export_power_w",
    "peak_shaving_grid_charge_enable", "peak_shaving_backup_soc_limit_pct",
    "remote_on_off_control",
)
_PASSIVE_SCHEDULE_FIELDS = ("gdes_w", "blo_w", "bup_w")
_EXTENDED_SCHEDULE_FIELDS = ("allowed_feed_in_w", "allowed_grid_import_w")
_FEED_IN_FIELDS = ("feed_in_limitation_mode", "feed_in_power_limit_w")
_UNRESOLVED_FIELD_BLOCKERS = {
    "timeout_s": ("passive_scheduling",
                   "watchdog_write_not_implemented_and_action1_cadence_unresolved"),
    "timeout_action": ("passive_scheduling",
                        "watchdog_write_not_implemented_and_action1_semantics_conflict"),
    "active_power_limit_speed": (
        "ac_power_regulation",
        "ramp_0x110A_unit_conflict_grouping_and_fresh_readback_unresolved_no_write_path"),
    "reactive_power_response_time": (
        "ac_power_regulation",
        "response_0x110B_interaction_and_fresh_readback_unresolved_no_write_path"),
    "pcc_power_bias_w": (
        "pcc_configuration",
        "pcc_bias_0x1069_mask_unsupported_calibration_must_not_falsify_read_only"),
    "pcc_purchase_control_enable": (
        "pcc_configuration",
        "pcc_purchase_0x106A_mask_unsupported_and_effective_limit_unverified"),
    "pcc_purchase_power_limit_w": (
        "pcc_configuration",
        "pcc_purchase_0x106B_mask_unsupported_raw_zero_vs_LCD_3kW_conflict"),
    "timed_control_enable": (
        "operating_mode",
        "timed_mode2_selector_rule_encoding_push_semantics_unverified_no_write_path"),
    "peak_shaving_max_import_power_w": (
        "operating_mode",
        "peak_shaving_mode4_not_offered_0x1130_name_direction_conflict_no_write_path"),
    "peak_shaving_max_export_power_w": (
        "operating_mode",
        "peak_shaving_mode4_not_offered_0x1132_name_direction_conflict_no_write_path"),
    "peak_shaving_grid_charge_enable": (
        "operating_mode",
        "peak_shaving_mode4_not_offered_0x1134_mask_unsupported_no_write_path"),
    "peak_shaving_backup_soc_limit_pct": (
        "operating_mode",
        "peak_shaving_mode4_not_offered_0x1135_mask_unsupported_no_write_path"),
    "self_use_deadband_w": (
        "firmware_behavior",
        "no_documented_modbus_register_not_configurable"),
}
_REMOTE_SESSION_KEYS = {
    "power_control_flags": ("power_control_flags", 1.0),
    "active_export_limit": ("active_export_limit_raw", 0.1),
    "active_import_limit": ("active_import_limit_raw", 0.1),
    "reactive_power_setpoint": ("reactive_power_setpoint_raw", 0.1),
    "power_factor_setpoint": ("power_factor_setpoint_raw", 0.01),
}


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      default=str)


def profile_digest(profile: Mapping[str, Any]) -> str:
    body = {key: value for key, value in profile.items()
            if key != "integrity_sha256"}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def _state_field(entry: Mapping[str, Any] | None,
                 *, override: Mapping[str, Any] | None = None,
                 key: str | None = None) -> dict[str, Any]:
    if override and key is not None:
        if key in override and override[key] is not None:
            raw_words = None
            value = override[key]
            if key in _REMOTE_SESSION_KEYS:
                raw_words = [int(value)]
            return {
                "value": value,
                "raw_words": raw_words,
                "observed_at": None,
                "source": "active_session_current_verified",
                "semantic_status": "readback_verified_session_value",
                "raw_preserved": raw_words is not None,
            }
        if key in _REMOTE_SESSION_KEYS:
            session_key, scale = _REMOTE_SESSION_KEYS[key]
            if session_key in override and override[session_key] is not None:
                raw = int(override[session_key])
                return {
                    "value": raw if scale == 1.0 else raw * scale,
                    "raw_words": [raw],
                    "observed_at": None,
                    "source": "active_session_current_verified",
                    "semantic_status": "readback_verified_session_value",
                    "raw_preserved": True,
                }
    if not isinstance(entry, Mapping):
        return {"value": None, "raw_words": None, "observed_at": None,
                "source": "not_available", "semantic_status": "missing",
                "raw_preserved": False}
    raw = entry.get("actual_raw_words")
    if raw is None:
        raw = entry.get("raw_words")
    value = entry.get("actual_physical_value")
    if value is None and "value" in entry:
        value = entry.get("value")
    return {
        "value": value,
        "raw_words": list(raw) if isinstance(raw, (list, tuple)) else raw,
        "observed_at": entry.get("actual_observed_at") or entry.get("observed_at"),
        "source": entry.get("actual_source") or entry.get("source"),
        "semantic_status": (entry.get("actual_semantic_status") or
                            entry.get("semantic_status")),
        "sign_status": entry.get("actual_sign_status") or entry.get("sign_status"),
        "block": entry.get("actual_block") or entry.get("block"),
        "raw_preserved": raw is not None,
    }


def build_control_profile(state: Mapping[str, Any], *, name: str,
                          label: str | None = None,
                          notes: str | None = None,
                          tags: list[str] | tuple[str, ...] = (),
                          use_active_session_verified: bool = False,
                          captured_at: str | None = None) -> dict[str, Any]:
    """Build a profile from one read-only control-state payload."""
    if not isinstance(name, str) or not PROFILE_NAME_RE.match(name):
        raise ValueError(
            "profile name must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}")
    if not isinstance(state, Mapping):
        raise ValueError("control state must be an object")
    session = state.get("session") if isinstance(state.get("session"), Mapping) \
        else {}
    verified_override = (dict(session.get("current_verified") or {})
                         if use_active_session_verified else {})
    if not verified_override and isinstance(
            state.get("current_verified"), Mapping):
        verified_override = dict(state["current_verified"])
    if use_active_session_verified and not verified_override:
        raise ValueError(
            "use_active_session_verified requested but no active verified session values exist")
    params = {item.get("key"): item
              for item in (state.get("parameters") or [])
              if isinstance(item, Mapping) and item.get("key")}
    ac = {item.get("key"): item
          for item in (state.get("ac_power_regulation") or [])
          if isinstance(item, Mapping) and item.get("key")}
    fields: dict[str, dict[str, Any]] = {}
    for key in PROFILE_FIELDS:
        if key in params:
            fields[key] = _state_field(
                params[key], override=verified_override, key=key)
        elif key in ac:
            fields[key] = _state_field(
                ac[key], override=verified_override, key=key)
        elif key == "remote_on_off_control":
            if verified_override.get(key) is not None:
                fields[key] = _state_field(
                    None, override=verified_override, key=key)
            else:
                record = state.get("remote_on_off_control")
                if isinstance(record, Mapping):
                    fields[key] = {
                        "value": record.get("actual"),
                        "raw_words": (list(record["actual_raw_words"])
                                      if isinstance(record.get("actual_raw_words"),
                                                    (list, tuple))
                                      else record.get("actual_raw_words")),
                        "observed_at": record.get("actual_observed_at"),
                        "source": "remote_on_off_control",
                        "semantic_status": "readback",
                        "raw_preserved": record.get("actual_raw_words") is not None,
                    }
                else:
                    fields[key] = _state_field(None, override=verified_override,
                                               key=key)
        else:
            fields[key] = _state_field(None, override=verified_override, key=key)
    # Include feed-in actual block if individual AC specs were omitted.
    feed_in = state.get("feed_in_limit_control")
    if isinstance(feed_in, Mapping):
        actual = feed_in.get("actual") or {}
        if isinstance(actual, Mapping):
            for field in _FEED_IN_FIELDS:
                if fields.get(field, {}).get("value") is None and field in actual:
                    fields[field] = {
                        "value": actual.get(field),
                        "raw_words": None,
                        "observed_at": None,
                        "source": "feed_in_limit_control_actual",
                        "semantic_status": "readback",
                        "raw_preserved": False,
                    }
    capabilities = state.get("control_capabilities") or state.get("capabilities") or {}
    firmware_profile = capabilities.get("firmware_profile") or {}
    firmware_semantics = state.get("firmware_semantics") or {}
    profile = {
        "contract": PROFILE_CONTRACT,
        "schema_version": PROFILE_SCHEMA_VERSION,
        "name": name,
        "label": label or name,
        "notes": notes,
        "tags": [str(tag) for tag in tags],
        "captured_at": captured_at or session.get("started_at") or None,
        "capture_source": ("active_session_current_verified"
                           if use_active_session_verified else
                           "current_persisted_readback"),
        "device": {
            "device_id": state.get("device_id"),
            "device_name": state.get("device_name"),
            "model": state.get("model"),
            "firmware": state.get("firmware"),
            "protocol_version": state.get("protocol_version"),
        },
        "firmware_profile": {
            "id": firmware_profile.get("id"),
            "firmware_write_verified": firmware_profile.get(
                "firmware_write_verified"),
            "implemented_commands": list(
                firmware_profile.get("implemented_commands") or ()),
        },
        "firmware_semantics": {
            "profile_id": firmware_semantics.get("profile_id"),
            "contract": firmware_semantics.get("contract"),
        },
        "fields": fields,
        "field_order": list(PROFILE_FIELDS),
        "physical_transmission": False,
        "physical_write_capability": False,
        "note": ("Observed/verified configuration profile only; does not "
                 "authorize a write or replace fresh preflight/readback."),
    }
    profile["integrity_sha256"] = profile_digest(profile)
    return profile


def compare_profiles(left: Mapping[str, Any], right: Mapping[str, Any]
                     ) -> dict[str, Any]:
    """Return a deterministic field-level comparison of two profiles."""
    left_fields = left.get("fields") if isinstance(left.get("fields"), Mapping) else {}
    right_fields = right.get("fields") if isinstance(right.get("fields"), Mapping) else {}
    all_keys = list(dict.fromkeys([*PROFILE_FIELDS, *left_fields, *right_fields]))
    differences = []
    equal_fields = []
    for key in all_keys:
        a = left_fields.get(key)
        b = right_fields.get(key)
        a_val = a.get("value") if isinstance(a, Mapping) else None
        b_val = b.get("value") if isinstance(b, Mapping) else None
        a_raw = a.get("raw_words") if isinstance(a, Mapping) else None
        b_raw = b.get("raw_words") if isinstance(b, Mapping) else None
        if a is None and b is None:
            status = "missing_both"
        elif a is None:
            status = "missing_left"
        elif b is None:
            status = "missing_right"
        elif a_val == b_val and a_raw == b_raw:
            status = "equal"
        else:
            status = "different"
        entry = {
            "field": key,
            "status": status,
            "left_value": a_val,
            "right_value": b_val,
            "left_raw_words": a_raw,
            "right_raw_words": b_raw,
            "left_observed_at": a.get("observed_at") if isinstance(a, Mapping) else None,
            "right_observed_at": b.get("observed_at") if isinstance(b, Mapping) else None,
            "left_semantic_status": (a.get("semantic_status")
                                     if isinstance(a, Mapping) else None),
            "right_semantic_status": (b.get("semantic_status")
                                      if isinstance(b, Mapping) else None),
        }
        if status == "equal":
            equal_fields.append(key)
        else:
            differences.append(entry)
    left_dev = left.get("device") or {}
    right_dev = right.get("device") or {}
    identity_match = (
        left_dev.get("device_id") == right_dev.get("device_id") and
        left_dev.get("firmware") == right_dev.get("firmware") and
        left_dev.get("protocol_version") == right_dev.get("protocol_version"))
    return {
        "contract": "control_configuration_profile_comparison_v1",
        "left": left.get("name"),
        "right": right.get("name"),
        "identity_match": identity_match,
        "left_device": dict(left_dev),
        "right_device": dict(right_dev),
        "difference_count": len(differences),
        "equal_count": len(equal_fields),
        "differences": differences,
        "equal_fields": equal_fields,
        "warnings": ([] if identity_match else [
            "profiles refer to different device identity/firmware/protocol; "
            "values are not directly interchangeable"]),
        "physical_transmission": False,
    }


class ControlProfileRepository:
    """Owner-only JSON profile store in a dedicated local directory."""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory)

    def _path(self, name: str) -> Path:
        if not isinstance(name, str) or not PROFILE_NAME_RE.match(name):
            raise ValueError(
                "profile name must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}")
        return self.directory / f"{name}.json"

    def save(self, profile: Mapping[str, Any], *, overwrite: bool = False
             ) -> dict[str, Any]:
        name = profile.get("name")
        path = self._path(name)
        if path.exists() and not overwrite:
            raise ValueError(f"profile {name!r} already exists")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = dict(profile)
        payload["integrity_sha256"] = profile_digest(payload)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{name}.", suffix=".tmp", dir=str(self.directory))
        tmp = Path(tmp_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, sort_keys=True, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        finally:
            if tmp.exists():
                tmp.unlink()
        return {
            "name": name, "path": str(path),
            "integrity_sha256": payload["integrity_sha256"],
            "saved": True,
        }

    def load(self, name: str) -> dict[str, Any]:
        path = self._path(name)
        if not path.is_file():
            raise FileNotFoundError(f"profile {name!r} not found")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("contract") != PROFILE_CONTRACT:
            raise ValueError("not a valid control configuration profile")
        expected = data.get("integrity_sha256")
        if expected and profile_digest(data) != expected:
            raise ValueError("profile integrity_sha256 mismatch")
        return data

    def list(self) -> list[dict[str, Any]]:
        if not self.directory.is_dir():
            return []
        result = []
        for path in sorted(self.directory.glob("*.json")):
            try:
                data = self.load(path.stem)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            result.append({
                "name": data.get("name"),
                "label": data.get("label"),
                "captured_at": data.get("captured_at"),
                "capture_source": data.get("capture_source"),
                "device": data.get("device"),
                "integrity_sha256": data.get("integrity_sha256"),
                "difference_relevant_fields": sum(
                    1 for field in (data.get("fields") or {}).values()
                    if isinstance(field, Mapping) and field.get("value") is not None),
            })
        return result


def build_reproduction_plan(target: Mapping[str, Any],
                            current: Mapping[str, Any], *,
                            capabilities: Mapping[str, Any] | None = None
                            ) -> dict[str, Any]:
    """Build advisory reproduction steps from current to target profile.

    Never executes or authorizes anything.  Steps map to existing exact command
    scopes; unresolved or uncommissioned mechanisms are listed as blocked.
    """
    comparison = compare_profiles(current, target)
    target_fields = target.get("fields") if isinstance(target.get("fields"), Mapping) else {}
    current_fields = current.get("fields") if isinstance(current.get("fields"), Mapping) else {}
    def value(fields, key):
        entry = fields.get(key)
        return entry.get("value") if isinstance(entry, Mapping) else None
    def raw(fields, key):
        entry = fields.get(key)
        raw_words = entry.get("raw_words") if isinstance(entry, Mapping) else None
        return list(raw_words) if isinstance(raw_words, (list, tuple)) else None
    steps: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    warnings = list(comparison.get("warnings") or [])
    changed = {item["field"]: item for item in comparison["differences"]}

    def blocked_entry(field: str, scope: str | None, reason: str, **extra):
        blocked.append({
            "field": field, "command_scope": scope,
            "blocked_reason": reason,
            "target_value": value(target_fields, field),
            "current_value": value(current_fields, field),
            "physical_transmission": False,
            **extra,
        })

    # Operating mode (0x1110/1): exact target mode.
    if "energy_storage_mode" in changed:
        mode = value(target_fields, "energy_storage_mode")
        if mode in (0, 3):
            steps.append({
                "sequence": len(steps) + 1,
                "scope": "operating_mode",
                "register": "0x1110/1",
                "values": {"energy_storage_mode": int(mode)},
                "encoded_words": [int(mode)],
                "physical_transmission": False,
                "requires_existing_control_authorization": True,
                "blocked": False,
            })
        else:
            blocked_entry("energy_storage_mode", "operating_mode",
                          "mode_not_offered_or_unverified")
    # Passive Gdes/Blo/Bup.
    schedule_changed = [field for field in _PASSIVE_SCHEDULE_FIELDS if field in changed]
    if schedule_changed:
        values = {field: value(target_fields, field)
                  for field in _PASSIVE_SCHEDULE_FIELDS}
        if all(isinstance(item, int) and not isinstance(item, bool)
               for item in values.values()) and values["blo_w"] <= values["bup_w"]:
            gdes_words = encode_i32(values["gdes_w"])
            blo_words = encode_i32(values["blo_w"])
            bup_words = encode_i32(values["bup_w"])
            steps.append({
                "sequence": len(steps) + 1,
                "scope": "passive_schedule",
                "register": "0x1187/6",
                "values": values,
                "encoded_words": [*gdes_words, *blo_words, *bup_words],
                "physical_transmission": False,
                "requires_existing_control_authorization": True,
                "requires_passive_mode": True,
                "blocked": False,
            })
        else:
            blocked_entry("gdes_w/blo_w/bup_w", "passive_schedule",
                          "target_schedule_values_missing_or_blo_gt_bup")
    # Extended Passive fields: always blocked while semantics unresolved.
    for field in _EXTENDED_SCHEDULE_FIELDS:
        if field in changed:
            blocked_entry(field, "passive_schedule_extended",
                          "extended_passive_sign_scope_and_ten_word_semantics_unresolved")
    # Feed-in limitation.
    feed_changed = [field for field in _FEED_IN_FIELDS if field in changed]
    if feed_changed:
        mode = value(target_fields, "feed_in_limitation_mode")
        power = value(target_fields, "feed_in_power_limit_w")
        if mode not in (0, 1):
            blocked_entry("feed_in_limitation_mode", "feed_in_limit",
                          "feed_in_mode_2_3_revision_conflict_unresolved")
        elif not isinstance(power, (int, float)) or power < 0 or \
                int(round(power)) % 100 != 0 or int(round(power)) // 100 > 32767:
            blocked_entry("feed_in_power_limit_w", "feed_in_limit",
                          "feed_in_power_outside_reviewed_nonnegative_100w_range")
        else:
            raw_power = int(round(power)) // 100
            steps.append({
                "sequence": len(steps) + 1,
                "scope": "feed_in_limit",
                "register": "0x1023/2",
                "values": {"feed_in_limitation_mode": int(mode),
                           "feed_in_power_limit_w": int(round(power))},
                "encoded_words": [int(mode), raw_power],
                "physical_transmission": False,
                "requires_existing_control_authorization": True,
                "requires_explicit_opt_in": "feed_in_limit",
                "blocked": False,
            })
    # Remote power block 0x1105/5.
    remote_fields = ("power_control_flags", "active_export_limit",
                     "active_import_limit", "reactive_power_setpoint",
                     "power_factor_setpoint")
    if any(field in changed for field in remote_fields):
        words = [raw(target_fields, field) for field in remote_fields]
        if all(isinstance(word, list) and len(word) == 1
               for word in words):
            steps.append({
                "sequence": len(steps) + 1,
                "scope": "remote_power_block",
                "register": "0x1105/5",
                "values": {field: value(target_fields, field)
                           for field in remote_fields},
                "encoded_words": [int(word[0]) for word in words],
                "physical_transmission": False,
                "requires_existing_control_authorization": True,
                "blocked": False,
            })
        else:
            blocked_entry("/".join(remote_fields), "remote_power_block",
                          "missing_exact_raw_words_for_reproduction")
    # Unbalanced Support is implemented but physically rejected/uncommissioned.
    if "unbalanced_support" in changed:
        blocked_entry("unbalanced_support", "unbalanced_support",
                      "not_physically_commissioned_write_rejected_exception_0x04")
    # Remote on/off.
    if "remote_on_off_control" in changed:
        target_value = value(target_fields, "remote_on_off_control")
        if target_value in (0, 1):
            steps.append({
                "sequence": len(steps) + 1,
                "scope": "remote_on_off",
                "register": "0x1104/1",
                "values": {"remote_on_off_control": int(target_value)},
                "encoded_words": [int(target_value)],
                "physical_transmission": False,
                "requires_existing_control_authorization": True,
                "requires_explicit_opt_in": "remote_on_off",
                "blocked": False,
            })
        else:
            blocked_entry("remote_on_off_control", "remote_on_off",
                          "invalid_remote_on_off_value")
    # Remaining differing read-only/unsupported/conflicting fields.
    handled = {"energy_storage_mode", *_PASSIVE_SCHEDULE_FIELDS,
               *_EXTENDED_SCHEDULE_FIELDS, *_FEED_IN_FIELDS, *remote_fields,
               "unbalanced_support", "remote_on_off_control"}
    for field in changed:
        if field in handled:
            continue
        scope, reason = _UNRESOLVED_FIELD_BLOCKERS.get(
            field, (None, "not_a_commissioned_write_scope_read_only_or_unresolved"))
        blocked_entry(field, scope, reason)
    return {
        "contract": "control_configuration_reproduction_plan_v1",
        "target_profile": target.get("name"),
        "current_profile": current.get("name"),
        "identity_match": comparison.get("identity_match"),
        "steps": steps,
        "blocked_changes": blocked,
        "unchanged_fields": comparison.get("equal_fields") or [],
        "required_authorization_scopes": list(dict.fromkeys(
            step["scope"] for step in steps)),
        "warnings": warnings,
        "physical_transmission": False,
        "physical_write_capability": False,
        "note": ("Advisory reproduction plan only. Every step requires the "
                 "existing explicit authorization, fresh preflight, deployed "
                 "gateway rule, immediate readback verification and exact "
                 "ordered restoration; blocked items remain physically blocked."),
    }


_PROFILE_REMOTE_RAW_KEYS = {
    "power_control_flags": "power_control_flags",
    "active_export_limit": "active_export_limit_raw",
    "active_import_limit": "active_import_limit_raw",
    "reactive_power_setpoint": "reactive_power_setpoint_raw",
    "power_factor_setpoint": "power_factor_setpoint_raw",
}


def eligible_profile_propose_values(
        target: Mapping[str, Any], current: Mapping[str, Any],
        *, plan: Mapping[str, Any] | None = None
) -> tuple[dict[str, int] | None, list[str]]:
    """Map an eligible saved profile to the existing guarded propose body.

    Returns ``(values, errors)``.  Values contain only existing guarded
    interactive-control proposal keys.  Any blocked, identity-mismatched or
    unsupported difference fails closed; nothing here reviews, applies or
    transmits a command.
    """
    comparison_plan = plan or build_reproduction_plan(target, current)
    errors: list[str] = []
    if comparison_plan.get("identity_match") is not True:
        errors.append("profile_identity_mismatch")
    if comparison_plan.get("blocked_changes"):
        errors.append("profile_has_blocked_changes")
        for item in comparison_plan.get("blocked_changes") or []:
            errors.append(f"{item.get('field')}: {item.get('blocked_reason')}")
    if not comparison_plan.get("steps"):
        errors.append("no_eligible_changes")
    if errors:
        return None, list(dict.fromkeys(errors))
    target_fields = target.get("fields") if isinstance(target.get("fields"), Mapping) else {}
    comparison = compare_profiles(current, target)
    changed = {item["field"] for item in comparison.get("differences") or []}

    def value(field: str):
        entry = target_fields.get(field)
        return entry.get("value") if isinstance(entry, Mapping) else None

    def raw(field: str):
        entry = target_fields.get(field)
        raw_words = entry.get("raw_words") if isinstance(entry, Mapping) else None
        return list(raw_words) if isinstance(raw_words, (list, tuple)) else None

    def integer(field: str):
        item = value(field)
        if isinstance(item, bool) or not isinstance(item, int):
            errors.append(f"{field}: non_integer_profile_value")
            return None
        return item

    values: dict[str, int] = {}
    handled: set[str] = set()
    if "energy_storage_mode" in changed:
        mode = integer("energy_storage_mode")
        if mode is not None:
            if mode not in (0, 3):
                errors.append("energy_storage_mode: mode_not_offered_or_unverified")
            else:
                values["energy_storage_mode"] = mode
        handled.add("energy_storage_mode")
    schedule_fields = ("gdes_w", "blo_w", "bup_w")
    if any(field in changed for field in schedule_fields):
        schedule_values = {field: integer(field) for field in schedule_fields}
        handled.update(schedule_fields)
        if all(item is not None for item in schedule_values.values()):
            if schedule_values["blo_w"] > schedule_values["bup_w"]:
                errors.append("schedule: blo_w_greater_than_bup_w")
            else:
                values.update({field: int(item) for field, item in schedule_values.items()})
    feed_fields = ("feed_in_limitation_mode", "feed_in_power_limit_w")
    if any(field in changed for field in feed_fields):
        mode = integer("feed_in_limitation_mode")
        power = integer("feed_in_power_limit_w")
        handled.update(feed_fields)
        if mode is not None and mode not in (0, 1):
            errors.append("feed_in_limitation_mode: modes_2_3_revision_conflict_blocked")
        if power is not None and (power < 0 or power % 100 != 0):
            errors.append("feed_in_power_limit_w: non_negative_100w_step_required")
        if mode in (0, 1) and power is not None and power >= 0 and power % 100 == 0:
            values.update({"feed_in_limitation_mode": int(mode),
                           "feed_in_power_limit_w": int(power)})
    remote_fields = tuple(_PROFILE_REMOTE_RAW_KEYS)
    if any(field in changed for field in remote_fields):
        handled.update(remote_fields)
        remote_values = {}
        for field, propose_key in _PROFILE_REMOTE_RAW_KEYS.items():
            raw_words = raw(field)
            if (not isinstance(raw_words, list) or len(raw_words) != 1 or
                    isinstance(raw_words[0], bool) or
                    not isinstance(raw_words[0], int)):
                errors.append(f"{field}: exact_raw_word_missing")
            else:
                remote_values[propose_key] = int(raw_words[0])
        if len(remote_values) == len(_PROFILE_REMOTE_RAW_KEYS):
            values.update(remote_values)
    if "remote_on_off_control" in changed:
        handled.add("remote_on_off_control")
        item = integer("remote_on_off_control")
        if item is not None:
            if item not in (0, 1):
                errors.append("remote_on_off_control: invalid_value")
            else:
                values["remote_on_off"] = item
    unhandled = sorted(changed - handled)
    if unhandled:
        errors.append("unsupported_eligible_fields: " + ", ".join(unhandled))
    if errors:
        return None, list(dict.fromkeys(errors))
    return values, []


__all__ = [
    "PROFILE_CONTRACT", "PROFILE_SCHEMA_VERSION", "PROFILE_NAME_RE",
    "PROFILE_FIELDS", "profile_digest", "build_control_profile",
    "compare_profiles", "ControlProfileRepository",
    "build_reproduction_plan", "eligible_profile_propose_values",
]
