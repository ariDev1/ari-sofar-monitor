"""Switch the active inverter profile at one site without polling conflicts.

The Viewer consumes authenticated local-owner snapshots.  Each physical
inverter keeps a stable device ID and its own site-owner profile/state.  This
helper selects one profile per site in the local Viewer config, installs the
matching profile on the site owner over SSH, validates it with the owner's
``--check`` entry point, restarts the owner, and starts the Viewer again.

It never opens a serial port or gateway directly and never modifies gateway
command rules, authorization files or physical-control permissions.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request

from .devices import expand_portable_path, resolve_config_path

DEFAULT_MANIFEST = "~/.config/ari-sofar-monitor/inverter-switch.json"
DEVICE_HEADER = "[[devices]]"
INTERFACE_HEADER = "[[devices.interfaces]]"
DEVICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class SwitchError(RuntimeError):
    """Operator-actionable profile switch refusal or failure."""


@dataclass(frozen=True)
class SiteSpec:
    name: str
    snapshot_port: int
    ssh_key: str
    ssh_target: str
    owner_service: str
    owner_config: str
    owner_profiles: str
    owner_python: str


@dataclass(frozen=True)
class DevicePlan:
    target_id: str
    site_ids: tuple[str, ...]
    token_file: str
    local_device: dict


def _expand(value: str) -> str:
    return str(expand_portable_path(value))


def load_manifest(path: str | Path) -> dict[str, SiteSpec]:
    manifest_path = Path(_expand(path))
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SwitchError(f"Cannot read switch manifest {manifest_path}: {exc}") from exc
    except ValueError as exc:
        raise SwitchError(f"Invalid switch manifest JSON {manifest_path}: {exc}") from exc
    sites_raw = raw.get("sites") if isinstance(raw, dict) else None
    if not isinstance(sites_raw, dict) or not sites_raw:
        raise SwitchError("Switch manifest must contain a non-empty 'sites' object")
    sites: dict[str, SiteSpec] = {}
    for name, value in sites_raw.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", name):
            raise SwitchError(f"Invalid site name {name!r}")
        if not isinstance(value, dict):
            raise SwitchError(f"Site {name!r} must be an object")
        try:
            port = int(value["snapshot_port"])
            if not 1 <= port <= 65535:
                raise ValueError
            required = ("ssh_key", "ssh_target", "owner_service",
                        "owner_config", "owner_profiles", "owner_python")
            fields = {}
            for key in required:
                item = value.get(key)
                if not isinstance(item, str) or not item.strip():
                    raise ValueError(f"missing {key}")
                fields[key] = item.strip()
            # Validate shell/path characters before composing remote commands.
            for key in ("owner_service", "owner_config", "owner_profiles",
                        "owner_python"):
                if any(ch in fields[key] for ch in ("\n", "\r", "\0")):
                    raise ValueError(f"invalid {key}")
            if not re.fullmatch(r"[A-Za-z0-9_.@:-]+", fields["ssh_target"]) or \
                    fields["ssh_target"].startswith("-"):
                raise ValueError("invalid ssh_target")
        except (KeyError, TypeError, ValueError) as exc:
            raise SwitchError(f"Invalid site {name!r}: {exc}") from exc
        sites[name] = SiteSpec(
            name=name, snapshot_port=port,
            ssh_key=fields["ssh_key"], ssh_target=fields["ssh_target"],
            owner_service=fields["owner_service"],
            owner_config=fields["owner_config"],
            owner_profiles=fields["owner_profiles"],
            owner_python=fields["owner_python"])
    return sites


def _device_snapshot_interface(row: dict, snapshot_port: int):
    for interface in row.get("interfaces") or ():
        if not isinstance(interface, dict):
            continue
        if interface.get("transport") != "shared_snapshot":
            continue
        try:
            port = int(interface.get("port", 18082))
        except (TypeError, ValueError):
            continue
        if port == snapshot_port:
            return interface
    return None


def plan_switch(config_text: str, config_path: str | Path, *,
                snapshot_port: int, target_id: str) -> DevicePlan:
    if not isinstance(target_id, str) or not DEVICE_ID_PATTERN.fullmatch(target_id):
        raise SwitchError(
            "target device id must start with an ASCII letter or digit and "
            "contain only letters, digits, '_' or '-' (max 64 chars)")
    try:
        data = tomllib.loads(config_text)
    except tomllib.TOMLDecodeError as exc:
        raise SwitchError(f"Invalid Viewer config TOML: {exc}") from exc
    devices = data.get("devices") or []
    site_ids: list[str] = []
    target_row = None
    target_interface = None
    for row in devices:
        if not isinstance(row, dict):
            continue
        device_id = row.get("id")
        if not isinstance(device_id, str) or not device_id:
            continue
        interface = _device_snapshot_interface(row, snapshot_port)
        if interface is None:
            continue
        site_ids.append(device_id)
        if device_id == target_id:
            target_row = row
            target_interface = interface
    if not site_ids:
        raise SwitchError(
            f"No Viewer devices are configured for snapshot port {snapshot_port}")
    if target_id not in site_ids:
        raise SwitchError(
            f"Device {target_id!r} is not configured for snapshot port "
            f"{snapshot_port}; available: {', '.join(site_ids)}")
    if target_row is None or target_interface is None:
        raise SwitchError(f"Device {target_id!r} has no snapshot configuration")
    if target_row.get("active_interface") != target_interface.get("id"):
        raise SwitchError(
            f"Device {target_id!r} must select its shared_snapshot interface "
            f"{target_interface.get('id')!r} as active_interface")
    if not bool(target_row.get("enabled")):
        # It may be enabled by this switch; this check is informational only.
        pass
    token = target_interface.get("token_file")
    if not isinstance(token, str) or not token.strip():
        raise SwitchError(
            f"Device {target_id!r} snapshot interface has no token_file")
    resolved_token = str(resolve_config_path(config_path, token))
    return DevicePlan(
        target_id=target_id, site_ids=tuple(site_ids),
        token_file=resolved_token, local_device=dict(target_row))


def _line_table_header(line: str) -> str:
    return line.split("#", 1)[0].strip()


def update_device_enabled_flags(config_text: str, *,
                                site_ids: set[str],
                                target_id: str) -> str:
    """Enable target_id and disable the other site profiles, preserving text."""
    lines = config_text.splitlines(keepends=True)
    starts = [
        index for index, line in enumerate(lines)
        if _line_table_header(line) == DEVICE_HEADER
    ]
    if not starts:
        raise SwitchError("Viewer config has no [[devices]] blocks")
    replacements: dict[int, str] = {}
    insertions: dict[int, str] = {}
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        for index in range(start + 1, end):
            header = _line_table_header(lines[index])
            if header.startswith("[") and header not in (
                    DEVICE_HEADER, INTERFACE_HEADER):
                end = index
                break
        block = "".join(lines[start:end])
        try:
            parsed = tomllib.loads(block)
        except tomllib.TOMLDecodeError as exc:
            raise SwitchError(f"Invalid [[devices]] block: {exc}") from exc
        rows = parsed.get("devices") or []
        if len(rows) != 1 or not isinstance(rows[0], dict):
            raise SwitchError("Malformed [[devices]] block")
        device_id = rows[0].get("id")
        if device_id not in site_ids:
            continue
        desired = device_id == target_id
        device_level_end = end
        for index in range(start + 1, end):
            if _line_table_header(lines[index]) == INTERFACE_HEADER:
                device_level_end = index
                break
        enabled_index = None
        id_index = None
        for index in range(start + 1, device_level_end):
            stripped = lines[index].split("#", 1)[0]
            if re.match(r"^\s*enabled\s*=", stripped):
                enabled_index = index
                break
            if id_index is None and re.match(r"^\s*id\s*=", stripped):
                id_index = index
        if enabled_index is not None:
            old = lines[enabled_index]
            ending = "\n" if old.endswith("\n") else ""
            body = old[:-1] if ending else old
            comment = ""
            if "#" in body:
                body, comment = body.split("#", 1)
                comment = "  #" + comment
            indent = re.match(r"^\s*", body).group(0)
            replacements[enabled_index] = (
                f"{indent}enabled = {'true' if desired else 'false'}"
                f"{comment}{ending or os.linesep}")
        elif id_index is not None:
            indent = re.match(r"^\s*", lines[id_index]).group(0)
            insertions[id_index] = (
                f"{indent}enabled = {'true' if desired else 'false'}\n")
    result: list[str] = []
    for index, line in enumerate(lines):
        result.append(replacements.get(index, line))
        if index in insertions:
            result.append(insertions[index])
    return "".join(result)


def _format_toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    raise SwitchError(f"Unsupported TOML interface value type: {type(value).__name__}")


def _device_block_ranges(lines: list[str]) -> list[tuple[int, int]]:
    starts = [
        index for index, line in enumerate(lines)
        if _line_table_header(line) == DEVICE_HEADER
    ]
    ranges = []
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        for index in range(start + 1, end):
            header = _line_table_header(lines[index])
            if header.startswith("[") and header not in (
                    DEVICE_HEADER, INTERFACE_HEADER):
                end = index
                break
        ranges.append((start, end))
    return ranges


def _parse_single_device_block(block: str) -> dict:
    parsed = tomllib.loads(block)
    rows = parsed.get("devices") or []
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise SwitchError("Malformed [[devices]] block")
    return rows[0]


def _parse_interface_block(text: str) -> dict:
    parsed = tomllib.loads(
        f'{DEVICE_HEADER}\nid = "__switch_probe__"\n{text}')
    row = parsed["devices"][0]
    interfaces = row.get("interfaces") or []
    if len(interfaces) != 1 or not isinstance(interfaces[0], dict):
        raise SwitchError("Malformed [[devices.interfaces]] block")
    return interfaces[0]


def _render_interface_block(interface: dict) -> str:
    lines = [f"{INTERFACE_HEADER}\n"]
    for key, value in interface.items():
        if value is None:
            continue
        lines.append(f"{key} = {_format_toml_value(value)}\n")
    return "".join(lines)


def device_snapshot_port(config_text: str, device_id: str) -> int | None:
    try:
        data = tomllib.loads(config_text)
    except tomllib.TOMLDecodeError as exc:
        raise SwitchError(f"Invalid Viewer config TOML: {exc}") from exc
    for row in data.get("devices") or []:
        if not isinstance(row, dict) or row.get("id") != device_id:
            continue
        for interface in row.get("interfaces") or []:
            if isinstance(interface, dict) and \
                    interface.get("transport") == "shared_snapshot":
                try:
                    return int(interface.get("port", 18082))
                except (TypeError, ValueError):
                    return None
        return None
    return None


def relocate_device_config(config_text: str, *, device_id: str,
                           snapshot_port: int) -> str:
    """Point one inverter profile at another site's snapshot/gateway endpoints.

    The target device keeps its stable identity and all non-interface device
    fields; only its shared_snapshot and remote_rtu interface blocks are copied
    from an existing profile at the target site.
    """
    if not isinstance(device_id, str) or not DEVICE_ID_PATTERN.fullmatch(device_id):
        raise SwitchError(
            "device id must start with an ASCII letter or digit and contain "
            "only letters, digits, '_' or '-' (max 64 chars)")
    try:
        data = tomllib.loads(config_text)
    except tomllib.TOMLDecodeError as exc:
        raise SwitchError(f"Invalid Viewer config TOML: {exc}") from exc
    devices = data.get("devices") or []
    target_found = False
    template_row = None
    for row in devices:
        if not isinstance(row, dict):
            continue
        if row.get("id") == device_id:
            target_found = True
        if row.get("id") != device_id and \
                _device_snapshot_interface(row, snapshot_port) is not None:
            template_row = row
    if not target_found:
        raise SwitchError(f"Viewer config has no device {device_id!r}")
    if template_row is None:
        raise SwitchError(
            f"No existing device profile is configured for snapshot port "
            f"{snapshot_port}")
    template_snapshot = template_remote = None
    for interface in template_row.get("interfaces") or []:
        if not isinstance(interface, dict):
            continue
        if interface.get("transport") == "shared_snapshot" and \
                _device_snapshot_interface({"interfaces": [interface]},
                                           snapshot_port) is not None:
            template_snapshot = interface
        elif interface.get("transport") == "remote_rtu":
            template_remote = interface
    if template_snapshot is None:
        raise SwitchError(
            f"Target site snapshot port {snapshot_port} has no shared_snapshot "
            "template interface")

    lines = config_text.splitlines(keepends=True)
    replacements: dict[int, str] = {}
    for start, end in _device_block_ranges(lines):
        block = "".join(lines[start:end])
        try:
            row = _parse_single_device_block(block)
        except tomllib.TOMLDecodeError as exc:
            raise SwitchError(f"Invalid [[devices]] block: {exc}") from exc
        if row.get("id") != device_id:
            continue
        interface_headers = [
            index for index in range(start + 1, end)
            if _line_table_header(lines[index]) == INTERFACE_HEADER
        ]
        for position, header in enumerate(interface_headers):
            sub_end = (interface_headers[position + 1]
                       if position + 1 < len(interface_headers) else end)
            sub_text = "".join(lines[header:sub_end])
            try:
                interface = _parse_interface_block(sub_text)
            except tomllib.TOMLDecodeError as exc:
                raise SwitchError(f"Invalid interface block: {exc}") from exc
            template = None
            if interface.get("transport") == "shared_snapshot":
                template = template_snapshot
            elif interface.get("transport") == "remote_rtu":
                template = template_remote
                if template is None:
                    raise SwitchError(
                        f"Target site snapshot port {snapshot_port} has no "
                        "remote_rtu template interface; refusing to leave "
                        "stale source-site gateway endpoints")
            if template is None:
                continue
            updated = dict(template)
            updated["id"] = interface.get("id", template.get("id"))
            replacement = _render_interface_block(updated)
            if not replacement.endswith("\n"):
                replacement += "\n"
            replacements[header] = (sub_end, replacement)
        break
    result: list[str] = []
    index = 0
    while index < len(lines):
        if index in replacements:
            sub_end, replacement = replacements[index]
            result.append(replacement)
            index = sub_end
        else:
            result.append(lines[index])
            index += 1
    return "".join(result)


def _write_atomic(path: Path, text: str) -> None:
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                     dir=str(path.parent))
    temp = Path(temp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        os.chmod(path, mode)
    finally:
        if temp.exists():
            temp.unlink()


def _ssh_command(site: SiteSpec, remote_script: str) -> list[str]:
    ssh_key = _expand(site.ssh_key)
    return [
        "ssh", "-i", ssh_key, "-o", "IdentitiesOnly=yes",
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "ConnectTimeout=10", "--", site.ssh_target,
        "bash", "-s",
    ]


def _run_ssh(site: SiteSpec, remote_script: str, *, input_text: str | None = None,
             timeout: float = 60.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        _ssh_command(site, remote_script),
        input=(input_text if input_text is not None else remote_script),
        text=True, capture_output=True, timeout=timeout, check=False)


def _remote_profile_path(site: SiteSpec, target_id: str) -> str:
    return f"{site.owner_profiles.rstrip('/')}/{target_id}.toml"


def _remote_shell_path(value: str) -> str:
    """Quote a remote path while allowing a leading remote ``~/`` expansion."""
    if value == "~":
        return '"$HOME"'
    if value.startswith("~/"):
        return '"$HOME/"' + shlex.quote(value[2:])
    return shlex.quote(value)


def _fetch_remote_profile(site: SiteSpec, target_id: str) -> str:
    script = f"cat {_remote_shell_path(_remote_profile_path(site, target_id))}"
    result = _run_ssh(site, script, timeout=20.0)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise SwitchError(
            f"Owner profile for {target_id!r} is unavailable on {site.name}: "
            f"{detail or 'not found'}")
    return result.stdout


def _apply_remote_profile(site: SiteSpec, target_id: str) -> str:
    profile = _remote_profile_path(site, target_id)
    config = site.owner_config
    service = site.owner_service
    python = site.owner_python
    script = f"""set -euo pipefail
umask 077
profile={_remote_shell_path(profile)}
cfg={_remote_shell_path(config)}
service={shlex.quote(service)}
py={shlex.quote(python)}
test -f "$profile"
tmp="$(mktemp "${{cfg}}.next.XXXXXX")"
backup="${{cfg}}.bak-switch-$(date -u +%Y%m%dT%H%M%S)-$$"
trap 'rm -f "$tmp"' EXIT
install -m 600 "$profile" "$tmp"
"$py" -m ari_sofar.local_acquisition.cli --config "$tmp" --check >/dev/null
cp -p "$cfg" "$backup"
chmod 600 "$backup"
rollback_remote() {{
  rc=$?
  if [ "$rc" -ne 0 ]; then
    cp -p "$backup" "$cfg"
    chmod 600 "$cfg"
    systemctl --user restart "$service" >/dev/null 2>&1 || true
  fi
  exit "$rc"
}}
trap rollback_remote EXIT
mv "$tmp" "$cfg"
chmod 600 "$cfg"
if ! systemctl --user restart "$service"; then
  echo "owner profile restart failed; previous config restored" >&2
  exit 1
fi
state=""
for _ in $(seq 1 30); do
  state=$(systemctl --user is-active "$service" 2>/dev/null || true)
  if [ "$state" = active ]; then break; fi
  sleep 0.4
done
if [ "$state" != active ]; then
  echo "owner profile activation failed; previous config restored" >&2
  exit 1
fi
trap - EXIT
printf '%s\\n' "$backup"
"""
    result = _run_ssh(site, script, timeout=60.0)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise SwitchError(
            f"Failed to activate owner profile on {site.name}: "
            f"{detail or 'remote command failed'}")
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise SwitchError(f"Owner profile activation on {site.name} returned no backup path")
    return lines[-1]


def _restore_remote_profile(site: SiteSpec, backup_path: str) -> None:
    script = f"""set -euo pipefail
umask 077
cfg={_remote_shell_path(site.owner_config)}
backup={shlex.quote(backup_path)}
service={shlex.quote(site.owner_service)}
py={shlex.quote(site.owner_python)}
test -f "$backup"
tmp="$(mktemp "${{cfg}}.restore.XXXXXX")"
trap 'rm -f "$tmp"' EXIT
install -m 600 "$backup" "$tmp"
"$py" -m ari_sofar.local_acquisition.cli --config "$tmp" --check >/dev/null
mv "$tmp" "$cfg"
chmod 600 "$cfg"
trap - EXIT
systemctl --user restart "$service"
"""
    result = _run_ssh(site, script, timeout=60.0)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise SwitchError(
            f"Failed to restore previous owner profile on {site.name}: {detail}")


def _verify_snapshot(site: SiteSpec, token_file: str, target_id: str,
                     *, timeout: float = 8.0) -> None:
    try:
        token = Path(token_file).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SwitchError(f"Cannot read snapshot token file {token_file}: {exc}") from exc
    url = f"http://127.0.0.1:{site.snapshot_port}/v1/snapshot"
    deadline = time.monotonic() + timeout
    last_error = "no response"
    while time.monotonic() < deadline:
        request = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {token}",
                          "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=3.0) as response:
                payload = json.load(response)
            if payload.get("device_id") == target_id:
                return
            last_error = f"snapshot device_id {payload.get('device_id')!r}"
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(0.25)
    raise SwitchError(
        f"Snapshot on {site.name} did not confirm device {target_id!r}: {last_error}")


def _run_root_script(root: Path, name: str, args: list[str] | None = None,
                     *, timeout: float = 120.0) -> subprocess.CompletedProcess:
    script = root / name
    if not script.is_file():
        raise SwitchError(f"Required lifecycle script is missing: {script}")
    return subprocess.run(
        [str(script), *(args or [])], cwd=str(root), text=True,
        capture_output=True, timeout=timeout, check=False)


def _viewer_running(root: Path) -> bool:
    result = _run_root_script(
        root, "status-sofar-monitor.sh", ["--json"], timeout=30.0)
    if result.returncode != 0:
        raise SwitchError(
            "Cannot inspect Viewer running state before profile switch: "
            + (result.stderr or result.stdout).strip())
    try:
        payload = json.loads(result.stdout)
        running = (payload.get("application") or {}).get("running")
    except (TypeError, ValueError, AttributeError) as exc:
        raise SwitchError(
            "Viewer status did not return valid JSON before profile switch") from exc
    if not isinstance(running, bool):
        raise SwitchError(
            "Viewer status did not report a boolean application.running state")
    return running


def _start_remote_owner(site: SiteSpec) -> None:
    service = shlex.quote(site.owner_service)
    script = f"""set -euo pipefail
systemctl --user start {service}
state=""
for _ in $(seq 1 30); do
  state=$(systemctl --user is-active {service} 2>/dev/null || true)
  if [ "$state" = active ]; then exit 0; fi
  sleep 0.2
done
echo "owner service did not become active" >&2
exit 1
"""
    result = _run_ssh(site, script, timeout=30.0)
    if result.returncode != 0:
        raise SwitchError(
            f"Could not restart previous site owner on {site.name}: "
            + (result.stderr or result.stdout).strip())


def switch_profile(*, root: str | Path, config_path: str | Path,
                   manifest_path: str | Path, site_name: str, target_id: str,
                   dry_run: bool = False, no_start: bool = False,
                   move: bool = False) -> dict:
    root_path = Path(root).expanduser().resolve()
    config_path = Path(config_path).expanduser().resolve()
    sites = load_manifest(manifest_path)
    if site_name not in sites:
        raise SwitchError(
            f"Unknown site {site_name!r}; available: {', '.join(sorted(sites))}")
    site = sites[site_name]
    try:
        original_config = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SwitchError(f"Cannot read Viewer config {config_path}: {exc}") from exc
    relocated_from: SiteSpec | None = None
    working_config = original_config
    try:
        plan = plan_switch(
            working_config, config_path, snapshot_port=site.snapshot_port,
            target_id=target_id)
    except SwitchError:
        if not move:
            raise
        source_port = device_snapshot_port(original_config, target_id)
        if source_port is None or source_port == site.snapshot_port:
            raise
        relocated_from = next(
            (item for item in sites.values()
             if item.snapshot_port == source_port), None)
        if relocated_from is None:
            raise SwitchError(
                f"Device {target_id!r} is moving from unconfigured snapshot "
                f"port {source_port}")
        working_config = relocate_device_config(
            original_config, device_id=target_id,
            snapshot_port=site.snapshot_port)
        plan = plan_switch(
            working_config, config_path, snapshot_port=site.snapshot_port,
            target_id=target_id)
    profile_text = _fetch_remote_profile(site, target_id)
    try:
        profile = tomllib.loads(profile_text)
    except tomllib.TOMLDecodeError as exc:
        raise SwitchError(f"Owner profile for {target_id!r} is invalid TOML: {exc}") from exc
    if profile.get("device_id") != target_id:
        raise SwitchError(
            f"Owner profile {target_id!r} declares device_id "
            f"{profile.get('device_id')!r}")
    local_device = plan.local_device
    for field in ("firmware", "protocol_version"):
        local_value = str(local_device.get(field) or "").strip()
        profile_value = str(profile.get(field) or "").strip()
        if local_value and profile_value and local_value != profile_value:
            raise SwitchError(
                f"Profile identity mismatch for {target_id!r}: Viewer {field} "
                f"{local_value!r} != owner {profile_value!r}")
    updated_config = update_device_enabled_flags(
        working_config, site_ids=set(plan.site_ids), target_id=target_id)

    summary = {
        "site": site_name,
        "target_device": target_id,
        "site_devices": list(plan.site_ids),
        "dry_run": bool(dry_run),
    }
    if relocated_from is not None:
        summary["relocated_from"] = relocated_from.name
    if dry_run:
        return summary

    viewer_was_running = _viewer_running(root_path)
    viewer_stopped = False
    if viewer_was_running:
        stop_result = _run_root_script(root_path, "stop-sofar-monitor.sh")
        if stop_result.returncode != 0:
            raise SwitchError(
                "Cannot safely stop Viewer before profile switch: "
                + (stop_result.stderr or stop_result.stdout).strip())
        viewer_stopped = True

    source_owner_stopped = False
    if relocated_from is not None:
        stop_source = _run_ssh(
            relocated_from,
            f"systemctl --user stop {shlex.quote(relocated_from.owner_service)}",
            timeout=30.0)
        if stop_source.returncode != 0:
            detail = (stop_source.stderr or stop_source.stdout).strip()
            if viewer_was_running and not no_start:
                _run_root_script(root_path, "start-sofar-monitor.sh")
            raise SwitchError(
                f"Cannot stop previous site owner on {relocated_from.name}: "
                f"{detail or 'remote command failed'}")
        source_owner_stopped = True

    remote_backup = None
    try:
        remote_backup = _apply_remote_profile(site, target_id)
        _verify_snapshot(site, plan.token_file, target_id)
        _write_atomic(config_path, updated_config)
        if not no_start:
            start_result = _run_root_script(root_path, "start-sofar-monitor.sh")
            if start_result.returncode != 0:
                raise SwitchError(
                    "Viewer did not start after profile switch: "
                    + (start_result.stderr or start_result.stdout).strip())
    except Exception as exc:
        rollback_errors: list[str] = []
        if remote_backup is not None:
            try:
                _restore_remote_profile(site, remote_backup)
            except Exception as restore_exc:
                rollback_errors.append(
                    f"target owner restore failed: {restore_exc}")
        if source_owner_stopped and relocated_from is not None:
            try:
                _start_remote_owner(relocated_from)
                source_owner_stopped = False
            except Exception as restart_exc:
                rollback_errors.append(str(restart_exc))
        try:
            _write_atomic(config_path, original_config)
        except Exception as config_exc:
            rollback_errors.append(
                f"Viewer config restore failed: {config_exc}")
        if viewer_was_running and not no_start:
            try:
                start_result = _run_root_script(
                    root_path, "start-sofar-monitor.sh")
                if start_result.returncode != 0:
                    rollback_errors.append(
                        "Viewer restart failed: " +
                        (start_result.stderr or start_result.stdout).strip())
            except Exception as start_exc:
                rollback_errors.append(f"Viewer restart failed: {start_exc}")
        if rollback_errors:
            raise SwitchError(
                f"{exc}; rollback incomplete: " + "; ".join(rollback_errors)
            ) from exc
        raise

    summary["owner_backup"] = remote_backup
    summary["viewer_config"] = str(config_path)
    if source_owner_stopped and relocated_from is not None:
        summary["previous_site_owner_stopped"] = relocated_from.name
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ari-sofar-switch-inverter",
        description="Select the active inverter profile for one site.")
    parser.add_argument("site", help="site name from the switch manifest")
    parser.add_argument("device_id", help="stable device ID to activate")
    parser.add_argument("--root", default=".", help="ari-sofar-monitor repository root")
    parser.add_argument("--config", default=None,
                        help="Viewer config path (default: <root>/config.toml)")
    parser.add_argument("--manifest", default=os.environ.get(
        "ARI_SOFAR_SWITCH_CONFIG", DEFAULT_MANIFEST),
                        help="private profile-switch manifest JSON")
    parser.add_argument("--dry-run", action="store_true",
                        help="validate and show the planned selection only")
    parser.add_argument("--no-start", action="store_true",
                        help="switch configs but leave Viewer stopped")
    parser.add_argument(
        "--move", action="store_true",
        help="relocate this inverter's Viewer endpoints to the target site "
             "and stop the previous site's owner service")
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    config = (Path(args.config).expanduser().resolve()
              if args.config else root / "config.toml")
    try:
        result = switch_profile(
            root=root, config_path=config, manifest_path=args.manifest,
            site_name=args.site, target_id=args.device_id,
            dry_run=args.dry_run, no_start=args.no_start, move=args.move)
    except SwitchError as exc:
        print(f"inverter profile switch failed: {exc}", file=sys.stderr)
        return 2
    except subprocess.SubprocessError as exc:
        print(f"inverter profile switch failed: {exc}", file=sys.stderr)
        return 2
    if result.get("dry_run"):
        move_note = (f" (relocating from {result['relocated_from']})"
                     if result.get("relocated_from") else "")
        print(
            f"Dry run: site {result['site']} would enable "
            f"{result['target_device']}{move_note} (alternatives: "
            f"{', '.join(result['site_devices'])})")
    else:
        move_note = (f" relocated from {result['relocated_from']}"
                     if result.get("relocated_from") else "")
        print(
            f"Switched site {result['site']} to {result['target_device']}"
            f"{move_note} (Viewer config: {result['viewer_config']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
