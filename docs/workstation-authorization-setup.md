# Workstation-local physical authorization templates

Status: 2026-12-18, updated 2026-12-21 for independent ARI/Labor templates.
This document defines where workstation-local authorization templates live, how
they are matched to the selected inverter, why a selected inverter without its
own template shows "Physical authorization template is not configured on this
workstation", and a reusable provisioning procedure. Both `inverter_home` (ARI
`V120005`/`01.36`) and `inverter_lab` (Labor `V112351`/`01.08`) use the same
device-specific template, commissioning and guarded authorization contract;
neither is implicitly authorized by the other. It does **not** create an active
authorization, transmit physical writes, grant gateway permissions or bypass
on-site confirmations.

## 1. Three distinct identities

Do not conflate these concepts:

1. **Workstation identity** — the computer/user running the monitor service and
   its local private configuration directory (normally
   `~/.config/ari-sofar-monitor/` for the service user).  Templates and active
   authorization files are workstation-local private files; they are never
   committed, shipped with the repository or copied between workstations.
2. **Selected inverter identity** — the configured `device_id` (`inverter_home`
   = ARI, `inverter_lab` = Labor), firmware/protocol identity and gateway
   channel selected in the viewer.  One workstation can have a separate
   template for each configured inverter it is allowed to control.
3. **Operator physical location** — the explicit on-site/independent-shutdown/
   explicit-write acknowledgments entered for the selected inverter at
   authorization time.  Being physically at the Labor workstation, or selecting
   ARI there, neither makes ARI “on site” nor authorizes Labor; the operator
   must still truthfully confirm the required acknowledgments for the selected
   target, and no confirmation is pre-populated.

## 2. Expected template location and naming

Resolution is per workstation and per selected inverter:

* Workstation directory:
  * default: `~/.config/ari-sofar-monitor/` (for the user running the service);
  * if `ARI_SOFAR_PHYSICAL_AUTHORIZATION` is set to an authorization file path,
    its parent directory is used by default;
  * explicit template-directory override:
    `ARI_SOFAR_PHYSICAL_AUTHORIZATION_TEMPLATE_DIR=/path/to/private-dir`.
* Canonical device-specific template filename:
  `physical-authorization-template-<device_id>.json`
  (for example `physical-authorization-template-inverter_home.json` and
  `physical-authorization-template-inverter_lab.json`).
* Backward compatibility for ARI: the legacy unsuffixed filename
  `physical-authorization-template.json` is still accepted **only** if the
  canonical ARI file does not exist.  If both exist with identical content the
  canonical file is used; if they differ the backend fails closed with a
  conflicting-template error rather than guessing.
* Active authorizations are separate short-lived files:
  * ARI legacy path: `physical-command-authorization.json`
  * other devices: `physical-command-authorization-<device_id>.json`
  A template must never be named as, placed at, or copied from an active
  authorization path.  The backend explicitly refuses that overlap.

Template file permissions must be owner-only (`0600`); the directory should be
owner-only (`0700`).  The referenced command-token file must also already exist
separately with owner-only permissions.

## 3. Exact template schema

Only these fields are accepted; unknown fields fail closed:

| Field | Required | Meaning |
|---|---|---|
| `device_id` | recommended (required by the provisioning tool) | Must match the selected configured inverter, e.g. `inverter_home` |
| `firmware` | optional pin | Must match selected configured firmware if present |
| `protocol_version` | optional pin | Must match selected configured protocol if present |
| `gateway_channel` | yes | Existing gateway channel authorized for this inverter, e.g. `inverter_1` |
| `gateway_address` | yes | Workstation-accessible loopback/tunnel gateway endpoint |
| `gateway_port` | yes | Gateway TCP port (`1..65535`) |
| `expected_serial_path` | yes | Exact persistent `/dev/serial/by-id/...` path bound by the gateway |
| `command_token_file` | yes | Path to a separate owner-only command-token file; **never the token value** |

Example placeholder (values are workstation-specific and illustrative only):

```json
{
  "device_id": "inverter_home",
  "firmware": "V120005",
  "protocol_version": "01.36",
  "gateway_channel": "inverter_1",
  "gateway_address": "127.0.0.1",
  "gateway_port": 18080,
  "expected_serial_path": "/dev/serial/by-id/usb-REPLACE-ME-if00-port0",
  "command_token_file": "~/.config/ari-sofar-monitor/command.token"
}
```

The template contains only a path to the credential, never a credential value.
Paths support portable `~`, `$HOME`/`${HOME}` and config-relative resolution
for the service user; prefer user-relative paths over `/home/<user>/...`.
The gateway read token and command write token remain separate; this procedure
does not change gateway permission rules, allowlists, token files or the
gateway service.

## 4. Why a selected inverter needs its own workstation template

The dialog reads the workstation-local template directory of the monitor
service running on that workstation.  A template provisioned on the ARI
workstation is not visible to the Labor workstation's service, and a Labor
template (`...-inverter_lab.json` or with `device_id=inverter_lab`) does not
match selected `inverter_home`.  An active short-lived authorization file on
another workstation is also not a template and must never be copied.

The new per-device implementation now handles workstation-specific configuration
correctly by:

* using the local workstation directory (with the explicit directory env
  override above), not a repository or shared path;
* matching the selected inverter independently from workstation identity and
  from operator on-site acknowledgments;
* accepting canonical per-device ARI templates (`...-inverter_home.json`) as
  well as the legacy ARI filename, while failing closed on conflicting
  duplicates;
* validating owner-only permissions, selected-device identity pins and token
  file availability before reporting the authorization dialog configured;
* refusing any template path that overlaps the selected device's active
  authorization path.

## 5. Reusable provisioning procedure for additional workstations

Run as the **same OS user that runs the monitor service** on the workstation
being provisioned.  The tool never creates an active authorization and never
prints token contents.

1. Confirm the selected inverter's configured `device_id`, firmware, protocol
   version and `gateway_channel` from the local private `config.toml` (or pass
   `--config /path/to/config.toml` to verify them).
2. Confirm the local workstation has an already-provisioned, separate,
   owner-only command token file for the gateway command endpoint; do not paste
   its value into the template and do not copy or weaken gateway permissions.
3. Dry-run the provisioning command (default is dry-run; nothing is written):

```bash
.venv/bin/python tools/provision_authorization_template.py \
  --config config.toml \
  --device inverter_home \
  --gateway-channel inverter_1 \
  --gateway-address 127.0.0.1 \
  --gateway-port 18080 \
  --expected-serial-path /dev/serial/by-id/usb-REPLACE-ME-if00-port0 \
  --command-token-file ~/.config/ari-sofar-monitor/command.token
```

   Add `--template-dir ~/.config/ari-sofar-monitor` if
   overriding `ARI_SOFAR_PHYSICAL_AUTHORIZATION_TEMPLATE_DIR`.
4. After review, create the owner-only template (`0600`) with `--write`
   (and `--replace` only when intentionally rotating an existing local
   template after reviewing the old one):

```bash
... same arguments ... --write
```

   This writes `physical-authorization-template-<device_id>.json` atomically
   and validates it before publishing.  It refuses existing files without
   `--replace` and never writes `physical-command-authorization*.json`.
5. Refresh the viewer and confirm the authorization dialog now shows the
   authorized scope rather than "template is not configured".  The template is
   read on demand; no physical write or service restart is required for a
   template-only change.  If the service runs under another user/HOME, set
   `ARI_SOFAR_PHYSICAL_AUTHORIZATION_TEMPLATE_DIR` for that service to the
   owner-only directory containing the template.
6. Creating an active authorization remains a separate explicit on-site action
   in the viewer: acknowledgment is unchecked by default, the operator must
   check it and authorize; then sessions/restoration apply all existing safety,
   preflight, readback and restoration controls unchanged.

To provision another configured inverter on the same workstation (for example
`inverter_lab` Labor with its `V112351`/`01.08` identity, `--gateway-channel
inverter_1`, endpoint `127.0.0.1:18081`, its own gateway serial path and its own
owner-only command token file), repeat with its own `--device`, endpoint,
serial path and token path; it gets a separate device-specific template file
(`physical-authorization-template-inverter_lab.json`). Both ARI and Labor
still require their own explicit per-device commissioning, authorization
session, gateway command rules and operator confirmations, and neither
inherits ARI physical commissioning evidence. Do not copy an active
authorization from one workstation or inverter to another.
