#!/usr/bin/env python3
"""Offline inventory of control restrictions in the current repository tree.

Reads source files only (no device, gateway, service, database or network) and
extracts the numerical control limits, where they are defined, effective
Passive schedule bounds under representative EMS limit configurations, and
known cross-layer contradictions. Intended for repeatable research audits.
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Any


def _const_eval(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if isinstance(node, ast.Tuple):
        return tuple(_const_eval(item, env) for item in node.elts)
    if isinstance(node, ast.List):
        return [_const_eval(item, env) for item in node.elts]
    if isinstance(node, ast.Dict):
        return {_const_eval(k, env): _const_eval(v, env)
                for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _const_eval(node.operand, env)
        return -value if isinstance(node.op, ast.USub) else +value
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
        left, right = _const_eval(node.left, env), _const_eval(node.right, env)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        return left * right
    if isinstance(node, ast.JoinedStr):
        return "".join(str(_const_eval(v.value, env)) if isinstance(v, ast.FormattedValue)
                       else str(_const_eval(v, env)) for v in node.values)
    raise ValueError(f"unsupported constant expression: {ast.dump(node)}")


def extract_constants(
        path: Path,
        initial_env: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    env: dict[str, Any] = dict(initial_env or {})
    locations: dict[str, dict[str, Any]] = {}
    for node in tree.body:
        targets: list[ast.expr] = []
        value = None
        if isinstance(node, ast.Assign):
            targets, value = list(node.targets), node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        for target in targets:
            if not isinstance(target, ast.Name):
                continue
            try:
                evaluated = _const_eval(value, env)
            except (ValueError, TypeError, KeyError):
                continue
            env[target.id] = evaluated
            locations[target.id] = {
                "file": str(path),
                "line": node.lineno,
                "value": evaluated,
            }
    return env, locations


def _default_disabled_limits(path: Path) -> dict[str, Any]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "default_disabled_config":
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    func = child.func
                    name = func.id if isinstance(func, ast.Name) else None
                    if name == "EmsLimits":
                        result = {}
                        for keyword in child.keywords:
                            if keyword.arg and isinstance(keyword.value, ast.Constant):
                                result[keyword.arg] = keyword.value.value
                        if result:
                            result["_file"] = str(path)
                            result["_line"] = child.lineno
                            return result
    raise RuntimeError("default_disabled_config EmsLimits call not found")


def _rate_policy(path: Path) -> dict[str, Any]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "WriteRatePolicy":
            result = {}
            for item in node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    if isinstance(item.value, ast.Constant):
                        result[item.target.id] = item.value.value
                elif isinstance(item, ast.Assign) and item.value is not None:
                    for target in item.targets:
                        if isinstance(target, ast.Name):
                            try:
                                result[target.id] = ast.literal_eval(item.value)
                            except ValueError:
                                pass
            result["_file"] = str(path)
            result["_line"] = node.lineno
            return result
    raise RuntimeError("WriteRatePolicy not found")


def effective_schedule_bounds(reviewed: dict[str, tuple[int, int]],
                              limits: dict[str, int]) -> dict[str, list[int]]:
    gdes_low, gdes_high = reviewed["gdes_w"]
    blo_low, blo_high = reviewed["blo_w"]
    bup_low, bup_high = reviewed["bup_w"]
    return {
        "gdes_w": [max(-int(limits["max_grid_export_w"]), gdes_low),
                   min(int(limits["max_grid_import_w"]), gdes_high)],
        "blo_w": [max(-int(limits["max_discharge_w"]), blo_low),
                  min(int(limits["max_charge_w"]), blo_high)],
        "bup_w": [bup_low, min(int(limits["max_charge_w"]), bup_high)],
    }


def _find_line(path: Path, needle: str) -> int | None:
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if needle in line:
            return index
    return None


def build_inventory(root: Path) -> dict[str, Any]:
    files = {
        "interactive": root / "src/ari_sofar/control/interactive.py",
        "unbalanced": root / "src/ari_sofar/command/unbalanced_support.py",
        "gateway_config": root / "src/ari_sofar/gateway/config.py",
        "ems_config": root / "src/ari_sofar/ems/config.py",
        "operating_modes": root / "src/ari_sofar/control/operating_modes.py",
        "capabilities": root / "src/ari_sofar/control/capabilities.py",
        "rate_limit": root / "src/ari_sofar/control/rate_limit.py",
        "frontend": root / "src/ari_sofar/web/frontend/js/inverter-control.js",
        "passive_doc": root / "docs/research/passive-scheduling-0x1187-commissioning.md",
    }
    envs: dict[str, dict[str, Any]] = {}
    locations: dict[str, dict[str, dict[str, Any]]] = {}
    device_ids = root / "src/ari_sofar/device_ids.py"
    device_env, _ = extract_constants(device_ids)
    for key in ("interactive", "unbalanced", "gateway_config", "ems_config"):
        envs[key], locations[key] = extract_constants(files[key])
    envs["operating_modes"], locations["operating_modes"] = extract_constants(
        files["operating_modes"], device_env)

    def pick(env_key: str, names: list[str]) -> dict[str, Any]:
        result = {}
        for name in names:
            if name in envs[env_key]:
                result[name] = {
                    "value": envs[env_key][name],
                    "file": str(files[env_key].relative_to(root)),
                    "line": locations[env_key][name]["line"],
                }
        return result

    reviewed_bounds = envs["interactive"]["REVIEWED_SCHEDULE_BOUNDS"]
    disabled_ems = _default_disabled_limits(files["ems_config"])
    ems_presets = {
        "disabled_default_1w": {
            "max_charge_w": disabled_ems["max_charge_w"],
            "max_discharge_w": disabled_ems["max_discharge_w"],
            "max_grid_import_w": disabled_ems["max_grid_import_w"],
            "max_grid_export_w": disabled_ems["max_grid_export_w"],
        },
        "documented_local_500w": {
            "max_charge_w": 500, "max_discharge_w": 500,
            "max_grid_import_w": 500, "max_grid_export_w": 500,
        },
        "tracked_example_2000_5000w": {
            "max_charge_w": 2000, "max_discharge_w": 2000,
            "max_grid_import_w": 5000, "max_grid_export_w": 5000,
        },
    }
    effective = {name: effective_schedule_bounds(reviewed_bounds, limits)
                 for name, limits in ems_presets.items()}

    frontend_text = files["frontend"].read_text(encoding="utf-8")
    passive_doc_text = files["passive_doc"].read_text(encoding="utf-8")
    capabilities_text = files["capabilities"].read_text(encoding="utf-8")
    operating_text = files["operating_modes"].read_text(encoding="utf-8")
    gateway_text = files["gateway_config"].read_text(encoding="utf-8")
    passive_registers_doc = (
        root / "docs/research/passive-mode-registers.md").read_text(encoding="utf-8")
    unsupported_extended_doc = (
        "0x118D" in passive_registers_doc and "ABSENT" in passive_registers_doc
        and "no write handler" in passive_registers_doc)
    profile_section = capabilities_text[
        capabilities_text.find("ARI_FIRMWARE_PROFILE"):capabilities_text.find("GENERIC_FIRMWARE_PROFILE")]
    extended_in_profiles = "passive_schedule_extended" in profile_section

    rate_policy = _rate_policy(files["rate_limit"])
    checks = {
        "disabled_ems_1w_fallback_clips_manual_schedule": {
            "value": True,
            "detail": ("default_disabled_config 1 W limits clip reviewed schedule "
                       "bounds to ±1 W / 0..1 W and feed-in max to 0 W"),
            "evidence": [
                f"{files['ems_config'].relative_to(root)}:{disabled_ems['_line']}",
                f"{files['interactive'].relative_to(root)}:"
                f"{_find_line(files['interactive'], 'def _theme_limit_values')}",
            ],
        },
        "extended_passive_semantics_resolved": {
            "value": envs["interactive"].get("EXTENDED_PASSIVE_SEMANTICS_RESOLVED"),
            "evidence": f"{files['interactive'].relative_to(root)}:"
                        f"{_find_line(files['interactive'], 'EXTENDED_PASSIVE_SEMANTICS_RESOLVED =')}",
        },
        "extended_passive_listed_in_firmware_profiles": {
            "value": extended_in_profiles,
            "detail": "ARI/Labor firmware profile implemented_commands still include extended path",
        },
        "extended_passive_firmware_absent_documented": {
            "value": unsupported_extended_doc,
            "evidence": "docs/research/passive-mode-registers.md",
        },
        "peak_mode4_ari_identity_hardcoded": {
            "value": ('str(device_id or "") == "inverter_home"' in operating_text and
                      'raw["device_id"].strip() == "inverter_home"' in gateway_text),
            "detail": ("post-2026-12-23 correction parameterizes reviewed ARI/Labor "
                       "Mode 4 identities; baseline hardcode no longer present"),
            "evidence": [
                f"{files['operating_modes'].relative_to(root)}:"
                f"{_find_line(files['operating_modes'], 'PEAK_SHAVING_MODE4_IDENTITY_PROTOCOLS')}",
                f"{files['gateway_config'].relative_to(root)}:"
                f"{_find_line(files['gateway_config'], 'peak_shaving_mode4_identity_supported')}",
            ],
        },
        "peak_mode4_reviewed_dual_identity_present": {
            "value": (
                envs["operating_modes"].get(
                    "PEAK_SHAVING_MODE4_IDENTITY_PROTOCOLS") == {
                        ("inverter_home", "V120005"): "01.36",
                        ("inverter_lab", "V112351"): "01.08",
                    } and
                "inverter_home/V120005/01.36 or inverter_lab/V112351/01.08"
                in gateway_text),
            "detail": "both reviewed identities are explicit in capability/gateway validation",
            "evidence": [
                f"{files['operating_modes'].relative_to(root)}:"
                f"{_find_line(files['operating_modes'], 'PEAK_SHAVING_MODE4_IDENTITY_PROTOCOLS')}",
                f"{files['gateway_config'].relative_to(root)}:"
                f"{_find_line(files['gateway_config'], 'inverter_home/V120005/01.36 or inverter_lab')}",
            ],
        },
        "peak_100w_is_strict_boundary_non_engaging": {
            "value": envs["unbalanced"].get("PEAK_SHAVING_MIN_W") == 100,
            "detail": "validation allows 100 W; firmware strict branches use >100 / <-100",
        },
        "gateway_schedule_abs_cap_wider_than_reviewed_envelope": {
            "value": (envs["gateway_config"].get("MAX_PASSIVE_SCHEDULE_ABS_W") == 500
                      and reviewed_bounds != {"gdes_w": (-500, 500),
                                              "blo_w": (-500, 500),
                                              "bup_w": (-500, 500)}),
            "evidence": f"{files['gateway_config'].relative_to(root)}:"
                        f"{locations['gateway_config']['MAX_PASSIVE_SCHEDULE_ABS_W']['line']}",
        },
        "legacy_rate_policy_session_50_vs_active_30": {
            "value": (rate_policy.get("max_session_commands") == 50 and
                      envs["unbalanced"].get("MAX_SESSION_COMMANDS") == 30),
            "detail": {"legacy_rate_policy": rate_policy.get("max_session_commands"),
                       "active_authorization": envs["unbalanced"].get("MAX_SESSION_COMMANDS")},
        },
        "frontend_schedule_fallback_matches_reviewed": {
            "value": ("bounds.gdes_w || [-500, 400]" in frontend_text and
                      "bounds.blo_w || [-200, 400]" in frontend_text and
                      "bounds.bup_w || [0, 400]" in frontend_text),
            "detail": ("frontend hardcodes reviewed schedule fallback literals "
                       "in scheduleBoundsFromSetup/scheduleProposalBounds"),
        },
        "stale_doc_gdes_minus200_present": {
            "value": "Gdes [-200,+400]" in passive_doc_text,
            "detail": "docs/research/passive-scheduling-0x1187-commissioning.md",
        },
        "frontend_mode4_always_rendered": {
            "value": all(token in frontend_text for token in
                         ('["0", "Self-use"]', '["3", "Passive"]', '["4", "Peak Shaving"]')),
            "detail": "modes 0/3/4 remain visible on all devices regardless of capability",
        },
    }

    constants = {
        "interactive": pick("interactive", [
            "REVIEWED_BUP_MAX_CHARGE_W", "REVIEWED_SCHEDULE_BOUNDS",
            "MAX_RECOVERY_WAIT_S", "RESTORATION_TIME_RESERVE_S",
            "EXTENDED_PASSIVE_SEMANTICS_RESOLVED"]),
        "unbalanced": pick("unbalanced", [
            "PASSIVE_SCHEDULE_MAX_ABS_W", "PASSIVE_EXTENDED_MAX_ABS_W",
            "REMOTE_POWER_MAX_BOUNDS", "FEED_IN_LIMIT_MAX_POWER_RAW",
            "FEED_IN_LIMIT_REVIEWED_MODES", "FEED_IN_LIMIT_MAX_BOUNDS",
            "PEAK_SHAVING_MIN_W", "PEAK_SHAVING_MAX_W",
            "PEAK_SHAVING_MAX_BOUNDS", "MAX_SESSION_COMMANDS",
            "MAX_SESSION_DURATION_S", "DEFAULT_SESSION_COMMANDS",
            "DEFAULT_SESSION_DURATION_S", "MAX_AUTHORIZATION_VALIDITY_S",
            "RESTORATION_VALIDITY_ALLOWANCE_S", "RESTORATION_MAX_COMMANDS",
            "RESTORATION_MAX_SESSION_DURATION_S", "RESTORATION_MAX_VALIDITY_S"]),
        "gateway_config": pick("gateway_config", [
            "MAX_PASSIVE_SCHEDULE_ABS_W", "REMOTE_POWER_MAX_BOUNDS",
            "FEED_IN_LIMIT_MAX_BOUNDS", "PEAK_SHAVING_MAX_BOUNDS"]),
    }

    return {
        "contract": "control_restriction_inventory_v1",
        "read_only": True,
        "physical_control": False,
        "files": {key: str(path.relative_to(root)) for key, path in files.items()},
        "reviewed_schedule_bounds": reviewed_bounds,
        "ems_limits_default_disabled": {
            key: value for key, value in disabled_ems.items()
            if not key.startswith("_")},
        "effective_schedule_bounds_by_ems_preset": effective,
        "rate_policy_legacy": {key: value for key, value in rate_policy.items()
                               if not key.startswith("_")},
        "constants": constants,
        "checks": checks,
    }


def _markdown(inventory: dict[str, Any]) -> str:
    lines = [
        "# Control restriction inventory (generated offline)",
        "",
        f"Contract: `{inventory['contract']}` · read-only={inventory['read_only']}",
        "",
        "## Effective Passive schedule bounds by EMS preset",
        "",
        "| EMS preset | Gdes W | Blo W | Bup W |",
        "|---|---:|---:|---:|",
    ]
    for name, bounds in inventory["effective_schedule_bounds_by_ems_preset"].items():
        lines.append(
            f"| {name} | {bounds['gdes_w'][0]}..{bounds['gdes_w'][1]} | "
            f"{bounds['blo_w'][0]}..{bounds['blo_w'][1]} | "
            f"{bounds['bup_w'][0]}..{bounds['bup_w'][1]} |")
    lines += ["", "## Cross-layer checks", "",
              "| Check | Value | Detail / evidence |", "|---|---|---|"]
    for name, item in inventory["checks"].items():
        detail = item.get("detail") or item.get("evidence")
        if isinstance(detail, list):
            detail = "; ".join(str(part) for part in detail)
        elif isinstance(detail, dict):
            detail = json.dumps(detail, sort_keys=True)
        lines.append(f"| `{name}` | `{item.get('value')}` | {detail or ''} |")
    lines += ["", "## Extracted constants", ""]
    for section, constants in inventory["constants"].items():
        lines.append(f"### {section}")
        lines.append("")
        lines.append("| Constant | Value | Location |")
        lines.append("|---|---|---|")
        for name, entry in constants.items():
            value = json.dumps(entry["value"], sort_keys=True)
            if len(value) > 180:
                value = value[:177] + "..."
            lines.append(f"| `{name}` | `{value}` | `{entry['file']}:{entry['line']}` |")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path,
                        default=Path(__file__).resolve().parents[2])
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    args = parser.parse_args(argv)
    inventory = build_inventory(args.root.resolve())
    if args.format == "markdown":
        print(_markdown(inventory))
    else:
        print(json.dumps(inventory, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
