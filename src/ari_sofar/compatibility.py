"""Cross-host component version and contract compatibility declarations.

This module is the single machine-readable compatibility matrix shared by the
Viewer lifecycle status, the read-only Viewer API and the local component
clients (snapshot, EMS controller proxy and gateway).  It intentionally uses
only standard-library modules at import time so lifecycle/status code can load
it before optional runtime dependencies are installed.

Version policy (DEP-10):
* The current application version is the authoritative component version.
* Components validate the exact protocol/response contract they consume.
* A received ``service_version`` below the component's documented minimum (or
  with a different major version) is rejected explicitly.
* A missing or non-semantic synthetic version marker (for example ``"test"``)
  is reported as an unverified compatibility warning rather than breaking
  existing synthetic fixtures.
* Approved mixed-revision exceptions are listed explicitly; they are
  evidence-backed historical exceptions, not general permission to pair
  arbitrary revisions.
"""
from __future__ import annotations

from typing import Any, Mapping
import re

from . import __version__

COMPATIBILITY_CONTRACT = "ari_sofar_compatibility_matrix_v1"
CURRENT_VERSION = __version__

SNAPSHOT_CONTRACT = "ari_sofar_local_acquisition_snapshot_v1"
HISTORY_CONTRACT = "ari_sofar_local_acquisition_history_v1"
CONTROLLER_CONTRACT = "ari_sofar_ems_controller_shadow_v1"
EMONIO_MEASUREMENT_CONTRACT = "ari_sofar_emonio_measurement_v1"
GATEWAY_PROTOCOL = "ari-rtu-gateway/1"
VIEWER_API_CONTRACT = "ari_sofar_viewer_api_v1"

# Component id -> declarations.  ``minimum_version`` is the oldest receiver
# version whose documented contracts are guaranteed compatible with the
# current protocol contract; newer versions with the same major version are
# accepted (contracts are validated independently).
COMPONENTS: dict[str, dict[str, Any]] = {
    "viewer": {
        "service": "ari-sofar-monitor",
        "version": CURRENT_VERSION,
        "minimum_version": "0.11.0",
        "contracts": {
            "deployment": "ari_sofar_deployment_v1",
            "active_deployment": "ari_sofar_active_deployment_v1",
            "api": VIEWER_API_CONTRACT,
        },
    },
    "local_acquisition": {
        "service": "ari-sofar-local-acquisition",
        "version": CURRENT_VERSION,
        "minimum_version": "0.11.0",
        "contracts": {
            "snapshot": SNAPSHOT_CONTRACT,
            "history": HISTORY_CONTRACT,
            "recording_sessions": "ari_sofar_operator_recording_sessions_v1",
        },
    },
    "ems_controller": {
        "service": "ari-sofar-ems-controller",
        "version": CURRENT_VERSION,
        "minimum_version": "0.11.0",
        "contracts": {
            "status": CONTROLLER_CONTRACT,
            "execution": "ems_controller_execution_v1",
            "configuration": "ems_controller_configuration_v1",
            "measurement": EMONIO_MEASUREMENT_CONTRACT,
        },
    },
    "gateway": {
        "service": "ari-sofar-gateway",
        "version": CURRENT_VERSION,
        "minimum_version": "0.11.0",
        "contracts": {
            "protocol": GATEWAY_PROTOCOL,
        },
    },
    "config_examples": {
        "format": "toml",
        "version": CURRENT_VERSION,
        "minimum_version": "0.11.0",
        "files": [
            "config.example.toml",
            "config.viewer.example.toml",
            "config.ems.example.toml",
            "config.gateway.example.toml",
            "config.local-acquisition.example.toml",
            "config.ems-controller.example.toml",
            "config.ems-controller.snapshot.example.toml",
        ],
        "units": [
            "docs/ari-sofar-gateway.service.example",
            "docs/ari-sofar-local-acquisition.service.example",
            "docs/ari-sofar-ems-controller.service.example",
            "docs/ari-sofar-snapshot-tunnel.service.example",
            "docs/ari-sofar-controller-tunnel.service.example",
            "docs/ari-sofar-backup.service.example",
            "docs/ari-sofar-backup.timer.example",
        ],
    },
}

# Explicitly approved mixed-revision pairings with review evidence.  These are
# narrow, documented exceptions; new mixed-revision deployments require a new
# entry and offline test evidence.
APPROVED_MIXED_REVISION_EXCEPTIONS: list[dict[str, Any]] = [
    {
        "id": "phase8-2d-ari-omarchy-mixed",
        "components": ["viewer", "local_acquisition"],
        "revisions": ["0c0ff37", "4c53bc2"],
        "contracts": {
            "snapshot": SNAPSHOT_CONTRACT,
            "history": HISTORY_CONTRACT,
        },
        "approved": True,
        "evidence": (
            "Recorded in docs/reliability/production-readiness-audit.md "
            "DEP-10: manual module-diff review confirmed contract-compatible "
            "snapshot/history payloads before the next cross-component "
            "contract change."
        ),
        "scope": (
            "Historical isolated read-only snapshot consumption only; not a "
            "general mixed-version allowance and does not relax the minimum "
            "version check for future revisions."
        ),
    },
]

_SEMVER = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?(?:[.+-].*)?$")


def parse_version(value: Any) -> tuple[int, int, int] | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None
    match = _SEMVER.match(value.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)),
            int(match.group(3) or 0))


def matrix() -> dict[str, Any]:
    """Return the machine-readable compatibility matrix."""
    return {
        "contract": COMPATIBILITY_CONTRACT,
        "current_version": CURRENT_VERSION,
        "components": {
            name: {
                **declaration,
                "version": CURRENT_VERSION,
            } if "version" in declaration else dict(declaration)
            for name, declaration in COMPONENTS.items()
        },
        "approved_mixed_revision_exceptions": [
            dict(item) for item in APPROVED_MIXED_REVISION_EXCEPTIONS
        ],
        "version_policy": (
            "Exact protocol/data contracts are validated independently. "
            "service_version must be >= minimum_version with the same major "
            "version; missing or non-semantic synthetic markers produce an "
            "explicit unverified warning. Mixed revisions require a listed, "
            "evidence-backed exception."
        ),
        "compatibility_checks": {
            "same_version": "compatible",
            "below_minimum": "rejected",
            "different_major": "rejected",
            "missing_or_synthetic_version": "warning_unverified",
            "contract_mismatch": "rejected",
        },
    }


def check_component_identity(component: str, payload: Mapping[str, Any], *,
                             expected_contract: str | None = None,
                             contract_field: str = "contract",
                             version_field: str = "service_version"
                             ) -> dict[str, Any]:
    """Validate a received payload's declared component contract/version.

    Never raises; returns a structured result with ``ok``, ``status``,
    ``errors``, ``warnings`` and the declared/mimimum versions.
    """
    declaration = COMPONENTS.get(component)
    if declaration is None:
        return {
            "component": component, "ok": False, "status": "unknown_component",
            "errors": [f"Unknown compatibility component {component!r}"],
            "warnings": [], "compatible": False,
        }
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(payload, Mapping):
        return {
            "component": component, "ok": False, "status": "invalid_payload",
            "errors": ["Compatibility payload must be a mapping"],
            "warnings": [], "compatible": False,
            "minimum_version": declaration.get("minimum_version"),
        }
    declared_contract = payload.get(contract_field)
    if expected_contract is not None and declared_contract != expected_contract:
        errors.append(
            f"{component} contract mismatch: received {declared_contract!r}, "
            f"expected {expected_contract!r}")
    declared_version = payload.get(version_field)
    minimum_version = declaration.get("minimum_version")
    parsed_version = parse_version(declared_version) \
        if declared_version is not None else None
    minimum_parsed = parse_version(minimum_version)
    if declared_version is None or str(declared_version).strip() == "":
        warnings.append(
            f"{component} payload does not declare {version_field}; "
            "compatibility unverified")
    elif parsed_version is None:
        warnings.append(
            f"{component} service version {declared_version!r} is not "
            "semantic; compatibility unverified")
    elif minimum_parsed is not None:
        if parsed_version[0] != minimum_parsed[0]:
            errors.append(
                f"{component} service version {declared_version} has a "
                f"different major version than required {minimum_version}")
        elif parsed_version < minimum_parsed:
            errors.append(
                f"{component} service version {declared_version} is older "
                f"than the minimum supported version {minimum_version}")

    ok = not errors
    return {
        "component": component,
        "contract": declared_contract,
        "expected_contract": expected_contract,
        "service_version": (str(declared_version)
                            if declared_version is not None else None),
        "minimum_version": minimum_version,
        "ok": ok,
        "compatible": ok,
        "status": "compatible" if ok and not warnings else (
            "compatible_unverified" if ok else "incompatible"),
        "errors": errors,
        "warnings": warnings,
    }


def check_gateway_identity(payload: Mapping[str, Any]) -> dict[str, Any]:
    return check_component_identity(
        "gateway", payload, expected_contract=GATEWAY_PROTOCOL,
        contract_field="protocol")
