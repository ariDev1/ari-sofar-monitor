"""Workstation-local physical authorization template discovery and setup.

Templates contain local gateway endpoint and credential *paths* only; they are
never active authorizations and never contain token values.  Workstation
identity is represented by the local configuration directory/home and the
operator running the service, while the selected inverter identity is pinned
by the per-device filename and optional device_id/firmware/protocol fields.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
from typing import Any
import uuid

from .unbalanced_support import (
    PHYSICAL_DEVICE_ID,
    PhysicalCommandError,
    authorization_path,
    validate_command_token_file,
)

AUTHORIZATION_TEMPLATE_DIR_ENV = (
    "ARI_SOFAR_PHYSICAL_AUTHORIZATION_TEMPLATE_DIR")
LEGACY_ARI_TEMPLATE_NAME = "physical-authorization-template.json"
ALLOWED_TEMPLATE_FIELDS = frozenset({
    "gateway_channel", "gateway_address", "gateway_port",
    "expected_serial_path", "command_token_file",
    "device_id", "firmware", "protocol_version",
})
REQUIRED_TEMPLATE_FIELDS = frozenset({
    "gateway_channel", "gateway_address", "gateway_port",
    "expected_serial_path", "command_token_file",
})
MAX_TEXT_FIELDS = {
    "gateway_channel": 128,
    "gateway_address": 256,
    "device_id": 128,
    "firmware": 128,
    "protocol_version": 64,
}


def safe_device_identifier(device_id: Any) -> str:
    return (re.sub(r"[^A-Za-z0-9_.-]+", "_", str(device_id or "device"))
            .strip("._") or "device")


def authorization_template_directory(
    *,
    authorization_base: str | Path | None = None,
    template_dir: str | Path | None = None,
) -> Path:
    """Return the workstation-local directory containing template files."""
    if template_dir is not None:
        return Path(template_dir).expanduser()
    configured = os.environ.get(AUTHORIZATION_TEMPLATE_DIR_ENV)
    if isinstance(configured, str) and configured.strip():
        return Path(configured.strip()).expanduser()
    return authorization_path(authorization_base).parent


def authorization_template_candidates(
    device_id: str,
    *,
    authorization_base: str | Path | None = None,
    template_dir: str | Path | None = None,
) -> tuple[Path, ...]:
    """Return deterministic template candidates for the selected inverter.

    Canonical naming is per-device for every inverter.  ARI additionally keeps
    the legacy unsuffixed template name for existing workstation deployments.
    """
    directory = authorization_template_directory(
        authorization_base=authorization_base, template_dir=template_dir)
    safe = safe_device_identifier(device_id)
    canonical = directory / f"physical-authorization-template-{safe}.json"
    if str(device_id) == PHYSICAL_DEVICE_ID:
        legacy = directory / LEGACY_ARI_TEMPLATE_NAME
        return (canonical, legacy)
    return (canonical,)


def default_authorization_template_path(
    device_id: str,
    *,
    authorization_base: str | Path | None = None,
    template_dir: str | Path | None = None,
) -> Path:
    """Return the preferred new-write path for a device-specific template."""
    return authorization_template_candidates(
        device_id, authorization_base=authorization_base,
        template_dir=template_dir)[0]


def _bounded_text(value: Any, name: str, *, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise PhysicalCommandError(
            f"Physical authorization template {name} must be bounded non-empty text")
    return value


def validate_authorization_template(
    data: Any,
    *,
    device: Any = None,
    expected_device_id: str | None = None,
) -> dict[str, Any]:
    """Validate template structure and optional selected-device identity."""
    if not isinstance(data, Mapping):
        raise PhysicalCommandError(
            "Physical authorization template must be a JSON object")
    unknown = sorted(set(data) - ALLOWED_TEMPLATE_FIELDS)
    if unknown:
        raise PhysicalCommandError(
            "Physical authorization template has unsupported field(s): " +
            ", ".join(unknown))
    missing = sorted(REQUIRED_TEMPLATE_FIELDS - set(data))
    if missing:
        raise PhysicalCommandError(
            "Physical authorization template is missing required field(s): " +
            ", ".join(missing))
    for field, maximum in MAX_TEXT_FIELDS.items():
        if field in data:
            _bounded_text(data[field], field, maximum=maximum)
    port = data.get("gateway_port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise PhysicalCommandError(
            "Physical authorization template gateway_port must be 1..65535")
    serial = data.get("expected_serial_path")
    if not isinstance(serial, str) or not serial.startswith("/dev/serial/by-id/"):
        raise PhysicalCommandError(
            "Physical authorization template requires exact persistent serial path")
    token = data.get("command_token_file")
    if not isinstance(token, str) or not token.strip():
        raise PhysicalCommandError(
            "Physical authorization template requires command_token_file")

    if device is not None:
        expectations = {
            "device_id": getattr(device, "id", None),
            "firmware": getattr(device, "firmware", None),
            "protocol_version": getattr(device, "protocol_version", None),
        }
        for key, expected in expectations.items():
            observed = data.get(key)
            if observed is not None and expected and observed != expected:
                raise PhysicalCommandError(
                    f"Physical authorization template {key} does not match "
                    "the selected inverter")
        configured_channel = str(
            getattr(device, "gateway_channel", "") or "")
        template_channel = data.get("gateway_channel")
        if configured_channel and template_channel is not None and \
                template_channel != configured_channel:
            raise PhysicalCommandError(
                "Physical authorization template gateway_channel does not "
                "match the configured inverter channel")
    if expected_device_id is not None:
        observed = data.get("device_id")
        if observed is not None and observed != expected_device_id:
            raise PhysicalCommandError(
                "Physical authorization template device_id does not match "
                "the selected inverter")
    return dict(data)


def read_authorization_template(
    path: str | Path,
    *,
    device: Any = None,
    expected_device_id: str | None = None,
) -> dict[str, Any]:
    path = Path(path).expanduser()
    try:
        info = path.stat()
        if info.st_mode & 0o077:
            raise PhysicalCommandError(
                "Physical authorization template permissions must be owner-only")
        data = json.loads(path.read_text(encoding="utf-8"))
    except PhysicalCommandError:
        raise
    except (OSError, ValueError) as exc:
        raise PhysicalCommandError(
            f"Cannot read physical authorization template: {exc}") from exc
    return validate_authorization_template(
        data, device=device, expected_device_id=expected_device_id)


def provision_authorization_template(
    values: Mapping[str, Any],
    *,
    device: Any = None,
    device_id: str | None = None,
    template_dir: str | Path | None = None,
    authorization_base: str | Path | None = None,
    replace: bool = False,
    require_token_file: bool = True,
) -> dict[str, Any]:
    """Atomically create one owner-only device-specific workstation template.

    Never creates or overwrites an active authorization file and never reads,
    copies, logs or returns command-token contents.
    """
    payload = dict(values or {})
    if device_id is None:
        if device is not None and getattr(device, "id", None):
            device_id = str(device.id)
        elif isinstance(payload.get("device_id"), str):
            device_id = payload["device_id"]
    if not isinstance(device_id, str) or not device_id.strip():
        raise PhysicalCommandError(
            "Provisioning requires an explicit selected inverter device_id")
    payload["device_id"] = device_id.strip()
    if device is not None:
        if getattr(device, "id", None) != payload["device_id"]:
            raise PhysicalCommandError(
                "Provisioned template device_id does not match configured inverter")
        for key, attr in (("firmware", "firmware"), ("protocol_version", "protocol_version")):
            configured = str(getattr(device, attr, "") or "")
            if configured and payload.get(key) is None:
                payload[key] = configured
    validated = validate_authorization_template(
        payload, device=device, expected_device_id=payload["device_id"])
    if require_token_file:
        validate_command_token_file(validated["command_token_file"])
    target = default_authorization_template_path(
        payload["device_id"], authorization_base=authorization_base,
        template_dir=template_dir)
    # A template must never be written over an active authorization path.
    active_paths = {
        authorization_path(authorization_base),
        authorization_path(authorization_base).with_name(
            f"{authorization_path(authorization_base).stem}-"
            f"{safe_device_identifier(payload['device_id'])}"
            f"{authorization_path(authorization_base).suffix}"),
    }
    if target.expanduser().resolve(strict=False) in {
            path.expanduser().resolve(strict=False) for path in active_paths}:
        raise PhysicalCommandError(
            "Authorization template path must be separate from active "
            "authorization file paths")
    if target.exists() and not replace:
        raise PhysicalCommandError(
            f"Authorization template already exists: {target}; use explicit "
            "replace only after review")
    directory = target.parent
    created_parents = []
    probe = directory
    while not probe.exists():
        created_parents.append(probe)
        probe = probe.parent
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    for path in created_parents:
        try:
            path.chmod(0o700)
        except OSError:
            pass
    temp_path = target.with_name(
        target.name + f".tmp-{uuid.uuid4().hex}")
    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(validated, handle, indent=2, sort_keys=True)
            handle.write("\n")
        # Validate the exact file readback before publishing it.
        read_authorization_template(
            temp_path, device=device, expected_device_id=payload["device_id"])
        os.replace(temp_path, target)
        os.chmod(target, 0o600)
    except BaseException:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return {
        "template_path": str(target),
        "device_id": payload["device_id"],
        "fields": sorted(validated),
        "owner_only": True,
        "active_authorization_created": False,
        "physical_transmission": False,
    }


__all__ = [
    "AUTHORIZATION_TEMPLATE_DIR_ENV", "LEGACY_ARI_TEMPLATE_NAME",
    "ALLOWED_TEMPLATE_FIELDS", "REQUIRED_TEMPLATE_FIELDS",
    "safe_device_identifier", "authorization_template_directory",
    "authorization_template_candidates",
    "default_authorization_template_path", "validate_authorization_template",
    "read_authorization_template", "provision_authorization_template",
]
