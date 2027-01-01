# Phase 4A/4B — EMS Controller Viewer integration and commissioning transfer

> **Current-status note (2026-12-31):** This page preserves the historical
> Phase 4A/4B integration description. The current deployed Viewer (revision
> `09f65fb`) provides the unified Local/Manual/EMS Control workspace, the
> three-field authoritative status summary (`Control mode`, `Operating mode`,
> `EMS regulation`), consistent operator terminology and the shared styled
> confirmation dialog system. Current deployed revisions, rollback references,
> ARI/Labor Save-to-EMS behavior, supported transitions/restoration and
> remaining physical acceptance requirements are in
> [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md)
> and [deployment-revisions](deployment-revisions.md). The body below remains
> historical implementation detail, not the current UI contract.

Status: Phase 4A Viewer integration plus Phase 4B operator commissioning and
EMS configuration transfer implementation with focused synthetic validation,
2026-12-24, branch `feature/autonomous-ems-controller`. No production
deployment, gateway change, inverter command, automatic correction or
regulation activation is included in that historical phase.

## Viewer panel

The existing Viewer now has a compact **EMS Controller** utility button and
panel (`web/frontend/js/ems-controller.js`, `css/ems-controller.css`,
`index.html`). Styling uses only the shared theme tokens so Dark, Light and
Instrument themes remain consistent. It communicates only with the monitor
backend proxy; the browser never talks directly to Omarchy or the controller.

The Phase 4B panel is deliberately compact (no default scrolling target at
960 px) and displays:

* primary controller/service name, connection badge and overall shadow state;
* visible protection warnings (BMS protection/alarm words and unresolved
  meanings) and a single-line battery summary (power, SOC, temperature,
  voltage, current, SOH, limits);
* compact stored-versus-actual mode, Gdes, Blo, Bup and combined timeout/action
  rows with explicit DIFFERS highlighting;
* one-line shared-acquisition health (source, outcome, fresh blocks, sequence,
  ownership) plus stale/evidence/communication warnings;
* `Manual Control` and `Transfer to EMS` actions plus Phase 5A lifecycle
  actions `Start EMS`, `Transfer & Activate`, `Pause EMS`, `Stop & Restore`
  and read-only `Reconcile`; actions fail closed and are disabled unless the
  controller has a valid owner-only autonomous authorization/commissioning
  gates. The execution badge and hero line distinguish monitoring, active
  regulation, paused, manual ownership and recovery/fault states separately
  from the stored-reference comparison;
* a visible execution-permissions line distinguishing writes used/limit,
  normal headroom, restoration reserve/obligation and authorization
  validity/limit/expiry; stored desired versus active applied profile is
  explicit, and a saved differing reference is pending until **Activate
  reference** (change-only fresh-preflight action, subject to the same budget,
  authorization and restoration reserve; requires exact `expected_desired`
  confirmation, and is unavailable with
  `write_budget_reserved_for_restoration` when headroom is insufficient);
* collapsible `Local acquisition details`, technical/communication/rollback
  details, stored-reference editor and human-readable recent events.

Raw JSON is not shown in the panel or event list. There is no generic register
write control in this panel.

Status is displayed from the controller's authoritative published evaluation
with explicit `evaluated_at`, `age_s`/`max_age_s` and `fresh` state. When the
Viewer status request times out (`transient_timeout`/`persistent_timeout`) or
the controller publication is stale, last-known state is shown read-only:
Start/Transfer & Activate/Pause/Manual Control/Reconcile, configuration save and
transfer controls are disabled, and a stale-status banner identifies the
evaluation age. The single preserved emergency path is **Stop & Restore**:
when the last authoritative state says it is available, it remains available
with an explicit emergency confirmation, and the controller still performs
live authorization, ownership, restoration-snapshot and readback validation —
the Viewer's stale display never grants authority or triggers automatic
restoration. If the Viewer/controller link is unavailable, direct authenticated
operator Stop & Restore remains the documented emergency restoration path.

## Authenticated Viewer communication

Add a dedicated SSH tunnel on the workstation forwarding local loopback port
`18090` to Omarchy `127.0.0.1:18090` (see
`docs/ari-sofar-controller-tunnel.service.example`, or create it with
`./install-sofar-monitor.sh --viewer-only --ssh-host HOST --ssh-user USER
--controller-tunnel`). Token paths shown here use portable `~` expansion; the
provisioning procedure is documented in [installation](installation.md). Controller status/events/
configuration reads use the existing owner-only status token; configuration
edits use a **separate owner-only configuration token file** configured in
both the controller (`api.configuration_token_file`) and monitor
(`[ems_controller].config_token_file`).

Monitor configuration:

```toml
[ems_controller]
enabled = true
address = "127.0.0.1"
port = 18090
status_token_file = "~/.config/ari-sofar-monitor/controller-api.token"
config_token_file = "~/.config/ari-sofar-monitor/controller-config.token"
use_tls = false
network_timeout_s = 4.0

# Optional per-device override; devices without an override use the global endpoint.
[ems_controller.devices.inverter_lab]
enabled = true
address = "127.0.0.1"
port = 18091
status_token_file = "~/.config/ari-sofar-monitor/controller-api-labor.token"
config_token_file = "~/.config/ari-sofar-monitor/controller-config-labor.token"
use_tls = false
network_timeout_s = 4.0
```

The Viewer selects the per-device proxy from the selected device ID passed as
`device_id` on the `/api/v1/ems-controller/*` routes; the global endpoint
remains the default for ARI/legacy calls without a device ID. Manual control
uses the same per-device controller for its EMS handover guard on both ARI and
Labor shared-snapshot devices. Each controller tunnel and owner-only token pair
is provisioned separately; never copy controller tokens into the repository.

Viewer backend routes (same-origin, existing local security middleware):

* `GET /api/v1/ems-controller/status?limit=20&device_id=inverter_lab` — proxy status + recent events,
  always returns explicit offline/disabled state on failure;
* `GET /api/v1/ems-controller/control` — Phase 11 unified control payload
  (controller `/v1/control`, status token) combining execution/ownership,
  active/desired profiles, pending change, named profiles, restoration preview,
  write-management limits and compact electrical/protection evidence;
* `GET /api/v1/ems-controller/measurements/emonio` — read-only proxy for the
  optional assigned Emonio P3 snapshot (`/v1/measurements/emonio`); see
  [emonio-measurement-integration](emonio-measurement-integration.md);
* `GET /api/v1/ems-controller/profiles` and `PUT /api/v1/ems-controller/profiles`
  / `DELETE /api/v1/ems-controller/profiles/{name}` — named Fixed Passive
  operating-profile presets. Saving/loading/deleting never activates or writes
  the inverter; explicit review/confirm apply is required;
* `POST /api/v1/ems-controller/actions/preview-profile` and
  `POST /api/v1/ems-controller/actions/apply-profile` — read-only review
  (`preview_digest`, exact changes, write impact, restoration preview) then
  explicit `confirm=true` + digest + `expected_active` change-only in-place
  apply while automatic regulation continues (no takeover, mode write or
  intermediate restore);
* `GET /api/v1/ems-controller/events?limit=50`;
* `GET /api/v1/ems-controller/configuration`;
* `PUT /api/v1/ems-controller/configuration` — bounded JSON, validated against
  the Fixed Passive reviewed bounds, forwarded to the controller with the
  separate configuration token and returning persisted readback (stored draft
  only; no activation);
* `GET /api/v1/ems/devices/{device_id}/control/ems-transfer` — read-only
  preview of fresh verified manual settings versus the existing EMS stored
  profile;
* `POST /api/v1/ems/devices/{device_id}/control/ems-transfer` — explicit
  `confirm=true` plus preview digest; re-captures fresh verified settings,
  rejects stale/changed/unverified/unsupported data and forwards only the
  verified Fixed Passive profile to the controller.

## Persistent desired reference values

Controller endpoint `GET/PUT /v1/configuration` requires the status token for
reads and the separate configuration token for writes. Editable fields are
`gdes_w` (`-500..400`), `blo_w` (`-200..400`), `bup_w` (`0..400`), integers
with `blo_w <= bup_w`; `mode=3`, `timeout_s=0`, `timeout_action=0` are fixed
by the Fixed Passive profile. Valid writes are persisted atomically owner-only
in `desired.json` under the controller state directory and immediately become
the stored desired reference. Every write returns configuration readback with
verification/ digest/timestamp and recomputed differences; controller restart
reloads the persisted reference. Saving the reference alone sends no inverter
write or automatic correction. While permanent autonomous regulation is active,
supervision compares actual readings against the last explicitly activated
`active_profile`; a saved differing reference is pending and does not cause an
external-change yield. Explicit `POST /v1/actions/activate-reference` applies
the stored reference through fresh preflight, ownership validation,
change-only writes, immediate/fresh readback and the same per-boot/
authorization budget and guaranteed restoration reserve, and preserves the
captured original obligation. The payload must include `expected_desired`
equal to the current stored desired reference; missing or outdated confirmation
is rejected with `reference_confirmation_mismatch` before lease/read/write,
preventing an old Viewer or stale tab from activating an unintended reference.
The restoration reserve is the maximum restore plan from both the existing
active profile and the proposed post-activation state, so saving a draft equal
to the original cannot release `Stop & Restore`'s reserved slot. Activation
planning validates both activation and restoration steps against mode/scope/
value authorization before the first physical write. A changed reference that
would consume the reserve is unavailable/refused before dispatch with
`write_budget_reserved_for_restoration`. Invalid fields/bounds/order are
rejected without changing persisted values. Pending references never alter
active supervision/BMS eligibility; deliberate operator Start/return to
autonomous activates the stored desired reference, while automatic
restart/communication recovery resumes the previously verified active profile
and leaves pending changes pending. Mixed-version behavior is fail-closed as documented in
[Phase 9C operator workflow](engineering/phase9c-operator-workflow.md).

## Verified manual settings transfer to EMS

Inverter Control includes `Save current settings to EMS` for both reviewed
production installations (`inverter_home` ARI and `inverter_lab` Labor).
Preview captures fresh persisted raw-word-verified FC03 readback for mode,
Gdes, Blo, Bup and timeout/action compatibility from the selected device's
monitor/owner evidence (manual session readbacks persist immediate FC03
schedule/mode evidence; diagnostics persist timeout/action). It resolves
per-device capability and authorization: the device must be a reviewed
production identity with matching configured firmware/protocol, explicit
operating-mode and Passive-schedule capability where configured, a supported
firmware command profile, and a capability mask that does not declare the
required registers unsupported. The selected per-device EMS controller must be
online, configured with the separate configuration token authorization, bound
to the same `device_id`, and using the `fixed_passive` profile. Cross-device
routing or a controller reporting another inverter fails closed before any
confirmation, and confirmation sends the selected `device_id` only to its
own per-device controller endpoint. Proposal/preview records, stale
observations, raw/value mismatches, non-Passive modes, non-0/0
timeout/action, out-of-bounds values and unresolved uncertain writes are
rejected. Confirmation re-captures fresh authoritative evidence and checks a semantic confirmation digest over the verified values,
raw words, device/profile identity and stable authorization context; it
deliberately excludes volatile observation timestamps, snapshot/measurement
IDs and acquisition sequence numbers so continuously refreshed evidence for
unchanged settings remains confirmable. Any genuine value/raw-word/identity or
context change invalidates the digest, and stale/unverified/uncertain settings
are rejected. Confirming:

* treats an identical already-stored profile as a validated successful
  no-change operation (no file rewrite, existing rollback profile preserved);
* otherwise persists the profile atomically owner-only on the selected
  device's EMS controller with the previous stored profile preserved for
  rollback;
* re-reads `desired.json` from disk and returns verified readback/digest;
* records a human-readable `ems_profile_transferred` event with no-change
  status;
* leaves manual session state, restoration obligations and captured original
  settings untouched and transmits no inverter command.

The compact confirmation dialog shows existing versus proposed settings with
evidence details in a collapsible section and concise human-readable results
and errors (never raw JSON errors). Controller endpoint
`PUT /v1/configuration/transfer` uses the separate configuration token and
re-validates device/profile/source, evidence raw words and Fixed Passive
bounds. It remains shadow-reference-only and rejects a payload for any
`device_id` other than the controller's own; the Viewer verifies the returned
readback belongs to the same device/profile before reporting success.

## Manual Inverter Control with shared acquisition handover

Manual Inverter Control remains a separate workspace, now available while ARI
uses `shared_snapshot` if the device has exactly one configured enabled
`remote_rtu` interface. When EMS owns control or the controller is in clean `monitoring`,
the operator status reports `manual_handover_required` and the workspace shows
an explicit **Take over manual control** action (confirmation, ownership
release/state transition to `manual_ownership`, no physical write);
authorization/session start is disabled with that exact reason until released.
The controller advertises `manual-control` only when handover preconditions
hold (no unresolved write, no restoration failure, no persistence/corruption
block, and for `monitoring` no ownership conflict); restoration obligations,
write budget/reserve state and original snapshot are preserved, and
`fault`/`recovery_required` remain fail-closed.
When manual ownership is active and no manual session is running, **Return to
autonomous regulation** provides an explicit return through the controller's
fresh-preflight Start path, targeting the persistent stored desired reference
and preserving the original restoration obligation. Restore & finish remains the required session
restoration; signed Passive Gdes/Blo numeric entry preserves intermediate
negative-entry text and strict integer/bounds validation remains unchanged.
See [Phase 9C operator workflow](engineering/phase9c-operator-workflow.md). Capability resolution reports the physical gateway
channel from that interface while shared acquisition stays active; missing or
ambiguous remote interfaces still fail closed with
`no_active_control_transport`.

Before the fresh pre-write gateway readback/write (and before reconciliation
reads), the existing acquisition gate pauses/drains the monitor worker and
the monitor calls the local owner API `POST /v1/ownership/acquire` with
`mode=manual_control`. The owner finishes any in-flight read, yields without
new gateway reads, fails queued on-demand reads with `ownership_paused` and
blocks competing control leases. Release happens after write/readback in the
existing gate cleanup, letting local acquisition resume. All existing
explicit authorization, preflight, immediate readback, restoration,
reconciliation, audit and no-retry safeguards are unchanged; there is no
config edit, service restart or competing acquisition owner.

## Focused tests

`tests/test_ems_controller_viewer.py` verifies separate configuration
authentication, validation/readback, atomic persistent storage and restart
reload, no gateway access/writes on configuration changes, Viewer proxy
online/offline/disabled behavior, HTTP proxy routes, frontend static contract
and theme-token CSS, transfer candidate stale/unverified/unsupported rejection,
transfer persistence/previous-profile/event, Viewer transfer preview/confirm
with restoration preservation, and shared-snapshot capability plus local
ownership handover/conflict/yield. `tests/test_ems_controller_panel_browser.py`
covers the compact 960 px panel, collapsible sections, disabled future slots
and verified transfer dialog when Playwright Chromium is available (otherwise
explicitly skipped).


## Phase 11 unified Control workspace and rolling write governance

The former separate Inverter Control and EMS Controller operator interfaces
are merged into one Control workspace in `index.html`,
`web/frontend/js/unified-control.js` (plus adapted manual/EMS modules), and
`control.css`. The workspace presents one ownership/operation header, applied
versus pending settings, live measurements while editing, named operating
profiles, review/confirm profile apply with clear command feedback, exact
Stop & Restore destination preview, and collapsible technical diagnostics and
manual advanced controls. All existing manual authorization/confirmation and
EMS legacy-controller guards remain in force.

The controller API adds `GET /v1/control`, `GET/PUT/DELETE /v1/profiles`,
`POST /v1/actions/preview-profile` and `POST /v1/actions/apply-profile`
(separate configuration token for mutations). The reviewed continuous-operation
write model (`[execution] write_management_mode = "rolling_window"`) uses a
bounded persisted rolling window of normal writes plus persisted cooldown;
normal commands cannot consume restoration's separate guaranteed emergency
allowance, and explicit Stop & Restore remains available even when the normal
window is full. The default remains fail-closed legacy `per_boot_legacy` until
the owner explicitly opts in to `rolling_window`; legacy counters
`write_count_boot`/`restart_recovery_writes` remain monotonic historical
telemetry. No gateway scope/rule/token, authorization gate, restoration
obligation, readback, no-retry or audit safety boundary was broadened.
