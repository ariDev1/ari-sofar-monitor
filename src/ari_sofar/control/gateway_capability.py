"""Transport-free classification of deployed gateway command-capability status.

The authenticated read-only network probe lives in
``ari_sofar.gateway.status_probe`` and is injected by the application layer.
This module only interprets the bounded status payload; it never opens a
socket, serial port, transport or write endpoint.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def unwrap_gateway_probe_result(result: Any) -> tuple[dict[str, Any] | None,
                                                       dict[str, Any]]:
    """Return (raw_gateway_status, probe_metadata) for raw or enveloped probes."""
    if not isinstance(result, Mapping):
        return None, {
            "probe_status": "invalid_response",
            "observed_at": _iso_now(),
            "error": "gateway_probe_result_not_mapping",
        }
    if "status" in result and ("probe_status" in result or "observed_at" in result):
        status = result.get("status")
        return (dict(status) if isinstance(status, Mapping) else None,
                {key: result.get(key) for key in
                 ("probe_status", "observed_at", "error", "gateway")})
    # Test/legacy injectors return the raw /v1/status JSON mapping.
    return dict(result), {
        "probe_status": "ok",
        "observed_at": None,
        "error": None,
        "gateway": None,
    }


def _rule_matches(rule: Mapping[str, Any], command_id: str) -> bool:
    address = rule.get("register_address")
    width = rule.get("width")
    function_code = rule.get("function_code")
    if function_code != 16:
        return False
    if command_id == "operating_mode":
        values = rule.get("allowed_values")
        return (address == 0x1110 and width == 1 and
                isinstance(values, list) and
                sorted(values) in ([0, 3], [0, 3, 4]))
    if command_id == "passive_schedule":
        return address == 0x1187 and width == 6 and \
            rule.get("kind") == "passive_schedule"
    if command_id == "passive_schedule_extended":
        return address == 0x1187 and width == 10 and \
            rule.get("kind") == "passive_schedule_extended"
    if command_id == "remote_power_block":
        return address == 0x1105 and width == 5 and \
            rule.get("kind") == "remote_power_block"
    if command_id == "unbalanced_support":
        values = rule.get("allowed_values")
        return (address == 0x1038 and width == 1 and
                isinstance(values, list) and sorted(values) == [0, 1])
    if command_id == "remote_on_off":
        values = rule.get("allowed_values")
        return (address == 0x1104 and width == 1 and
                isinstance(values, list) and sorted(values) == [0, 1])
    if command_id == "feed_in_limit":
        if not (address == 0x1023 and width == 2 and
                rule.get("kind") == "feed_in_limit"):
            return False
        bounds = rule.get("field_bounds")
        if not isinstance(bounds, Mapping):
            return False
        mode_bounds = bounds.get("feed_in_limitation_mode")
        power_bounds = bounds.get("feed_in_power_limit_w")
        if not isinstance(mode_bounds, (list, tuple)) or len(mode_bounds) != 2 or \
                not isinstance(power_bounds, (list, tuple)) or len(power_bounds) != 2:
            return False
        mode_low, mode_high = mode_bounds
        power_low, power_high = power_bounds
        ints = (mode_low, mode_high, power_low, power_high)
        if any(isinstance(value, bool) or not isinstance(value, int)
               for value in ints):
            return False
        return (
            mode_low <= mode_high and mode_low >= 0 and mode_high <= 1 and
            power_low <= power_high and power_low >= 0 and
            power_high <= 0x7FFF * 100 and
            power_low % 100 == 0 and power_high % 100 == 0)
    if command_id == "peak_shaving_thresholds":
        if not (address == 0x1130 and width == 4 and
                rule.get("kind") == "peak_shaving_thresholds"):
            return False
        bounds = rule.get("field_bounds")
        if not isinstance(bounds, Mapping):
            return False
        fields = ("peak_shaving_threshold_1_w",
                  "peak_shaving_threshold_2_w")
        if set(bounds) != set(fields):
            return False
        for field in fields:
            item = bounds.get(field)
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                return False
            low, high = item
            if isinstance(low, bool) or isinstance(high, bool) or \
                    not isinstance(low, int) or not isinstance(high, int):
                return False
            if low > high or low < 100 or high > 65535:
                return False
        return True
    return False


def gateway_status_command_capability(
        result: Any, command_id: str, *, device=None) -> dict[str, Any]:
    """Resolve one command's deployed gateway availability from probe result."""
    status, metadata = unwrap_gateway_probe_result(result)
    observed_at = metadata.get("observed_at")
    probe_status = metadata.get("probe_status") or "not_verified"
    if status is None:
        reason = metadata.get("error") or "deployed_gateway_status_unavailable"
        return {
            # Probe reachability/auth failure is unknown gateway capability,
            # not proof that a rule is missing. Exact feed-in capability still
            # fails closed because it requires available is True.
            "available": None,
            "status": "probe_failed" if probe_status not in (
                "not_verified", "configuration_error") else probe_status,
            "reason": reason,
            "probe_status": probe_status,
            "observed_at": observed_at,
            "gateway_rule": None,
        }
    command = status.get("command")
    if not isinstance(command, Mapping) or command.get("configured") is False:
        return {
            "available": False,
            "status": "command_not_configured",
            "reason": "deployed_gateway_command_endpoint_not_configured",
            "probe_status": probe_status,
            "observed_at": observed_at,
            "gateway_rule": None,
        }
    if device is not None:
        expected_identity = {
            "device_id": getattr(device, "id", None),
            "firmware": getattr(device, "firmware", None),
            "protocol_version": getattr(device, "protocol_version", None),
            "channel": getattr(device, "gateway_channel", None),
        }
        for key, expected in expected_identity.items():
            observed = command.get(key)
            if expected and observed is not None and observed != expected:
                return {
                    "available": False,
                    "status": "identity_mismatch",
                    "reason": f"deployed_gateway_{key}_mismatch",
                    "probe_status": probe_status,
                    "observed_at": observed_at,
                    "gateway_rule": None,
                }
    rules = command.get("rules")
    if not isinstance(rules, (list, tuple)):
        return {
            "available": False,
            "status": "rule_missing",
            "reason": "deployed_gateway_rules_not_advertised",
            "probe_status": probe_status,
            "observed_at": observed_at,
            "gateway_rule": None,
        }
    for rule in rules:
        if isinstance(rule, Mapping) and _rule_matches(rule, command_id):
            return {
                "available": True,
                "status": "verified_supported",
                "reason": None,
                "probe_status": probe_status,
                "observed_at": observed_at,
                "gateway_rule": dict(rule),
            }
    return {
        "available": False,
        "status": "rule_missing",
        "reason": "deployed_gateway_command_rule_missing",
        "probe_status": probe_status,
        "observed_at": observed_at,
        "gateway_rule": None,
    }
