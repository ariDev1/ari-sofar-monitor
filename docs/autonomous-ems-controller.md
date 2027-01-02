# Autonomous ARI EMS Controller — Phase 1 architecture

> **Current-status note (2026-12-31):** This page preserves the Phase 1
> architecture and early implementation roadmap. Autonomous Fixed Passive
> execution and the operator-interface milestone have since been implemented
> and deployed for both ARI/Omarchy and Labor/Toshi; see
> [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md)
> and [deployment-revisions](deployment-revisions.md) for the actual deployed
> revisions, supported transitions/restoration, Save-to-EMS workflow and
> remaining physical acceptance requirements. Statements below about Phase 2
> not being deployed or later phases remaining design-only describe the
> historical starting point, not current deployment state.

Status: architecture and Phase 2 read-only shadow implementation, 2026-12-24,
branch `feature/autonomous-ems-controller`, baseline `v0.10.0`
(`c9c6953eb2dfc85fc8134dc858b852fff101c3b4`). Phase 2 implementation details
are in [ems-controller](ems-controller.md). **No physical command, gateway
permission change, command credential, service installation, production
database access or deployment is part of this historical phase.** ARI is the
only control target in this early phase; Labor is read-only and unchanged in
that phase; Emonio remains optional.

Phase 5A gated autonomous Fixed Passive execution/lifecycle, ownership
handover, restoration, failure handling, BMS alarm bit 28 review and remaining
commissioning requirements are documented in
[phase5a autonomous commissioning](phase5a-autonomous-commissioning.md).
Unattended execution remains disabled by default until those commissioning
requirements are explicitly resolved.

This document designs a lightweight, independent, local EMS controller that can
run continuously on the Omarchy laptop without the Viewer, browser, monitor
database or network. It follows the read-only/physical-control separation in
[architecture](architecture.md), the safety boundary in
[ems-architecture](ems-architecture.md) and the reviewed command contracts in
[interactive physical control](interactive-physical-control.md).

## 1. Recommendation in brief

* Add a separate Python daemon, **`ari-sofar-ems-controller`**, packaged in the
  same repository but with its own entry point, owner-only TOML configuration,
  state directory, systemd unit and authenticated local API. It uses only the
  standard library for its core loop; it imports no Viewer, web application,
  measurement database or frontend.
* **Do not open RS485 from the controller.** The existing ARI gateway remains
  the single serial transaction owner. The controller reads reviewed FC03
  intervals and sends only exact, gateway-allowlisted FC16 commands over the
  gateway's authenticated local protocol. The controller therefore needs no
  serial-device access and no broadened Modbus endpoint.
* Reuse the existing reviewed command/preflight/planning/encoding code,
  readback verification, no-retry and audit semantics, and the established
  Passive command sequence: mode `0x1110/1 = 3` first, then the exact six-word
  `0x1187/6` block `Gdes=0 W, Blo=+100 W, Bup=+400 W`. Never use the ten-word
  extended block or uncommissioned registers.
* Run the controller as a hardened systemd service that starts before or
  independently of the Viewer. Viewer/browser/network loss has no effect on an
  active controller; controller status is consumed read-only when the Viewer is
  available. `Pause EMS` stops controller writes without restoring; `Stop &
  Restore` is the only normal path that explicitly writes the captured original
  configuration back.
* Initial operating profile is the operator-confirmed **Fixed Passive** only:
  mode 3, `Gdes=0 W`, `Blo=100 W`, `Bup=400 W`, stored timeout/action `0/0`
  untouched and treated as a precondition. Changes are **change-only**:
  verify, write only when readback differs, verify readback immediately, then
  re-verify periodically. Never poll-rewrite already matching values.

## 2. Target architecture and boundaries

```text
                 ┌──────────────────────────────────────────┐
                 │ Viewer / Workstation (optional)          │
                 │ browser → monitor backend → controller   │
                 │ authenticated loopback API               │
                 └───────────────────┬──────────────────────┘
                                     │ status / commands (no direct RS485)
                                     ▼
┌──────────────────────────────────────────────────────────────────────┐
│ Omarchy host (also suitable for a small low-power Linux computer)    │
│  ari-sofar-ems-controller.service                                    │
│    config + persisted state + bounded hash-chained event journal     │
│    ownership lease / manual-handover gate / fault & restoration FSM  │
│          │ exact FC03 reads + exact FC16 rules                       │
│          ▼                                                           │
│  ari-sofar-gateway.service (existing; sole RS485/channel owner)      │
│    auth, allowlists/rules, serialization, no automatic retries       │
│          │ RS485 9600 8N1, 20 ms gap, bounded timeout                │
│          ▼                                                           │
│  ARI inverter (V120005 / protocol 01.36), mode 3 Passive             │
└──────────────────────────────────────────────────────────────────────┘

  Optional read-only consumers: monitor acquisition/Viewer DB, System Log,
  Control Activity Log, Emonio (independent, never required or merged).
```

Invariants:

* The controller is a **separate process and configuration** from the monitor.
  It never imports acquisition workers, the production monitor database, the
  browser or the EMS research runtime for control decisions.
* Only the gateway transacts with RS485. The controller never constructs raw
  serial requests, never uses broadcast/scan/arbitrary function codes and never
  talks `solarman_v5`.
* No write occurs without a fresh preflight, active local authority and
  exclusive ownership. No write is automatically retried after an ambiguous
  outcome.
* The controller must remain useful with the monitor service stopped. The
  gateway is its only infrastructure dependency; gateway loss is handled as an
  explicit communication fault, not by bypassing the gateway.
* Labor is rejected by device identity. Emonio is an optional out-of-band
  observation source only and is never required for control or safety.
* Displayed controller state is derived from verified controller state, not
  from the presence of a browser session.

## 3. Reusable component inventory

| Existing component | Reuse in the controller | Boundary / caveat |
|---|---|---|
| `gateway/` (`server.py`, `protocol.py`, `channels.py`, `security.py`, `config.py`, `ownership.py`) | Sole serial owner, `ari-rtu-gateway/1` authenticated API, exact FC03 allowlists and exact FC16 command rules, replay protection, no retries, bounded timing, Phase 5B exclusive command ownership leases validated under the channel lock immediately before serial dispatch | Gateway command rules cover `0x1110/1 {0,3}` and six-word `0x1187/6`; controller uses its own credential and `autonomous_control` gateway lease, not a broadened endpoint. Normal FC03 monitoring/shared acquisition remains independent of command leases. |
| `transport/modbus_rtu.py`, `transport/channel.py` | Serial timing, CRC, 20 ms gap, quarantine and write primitives through the gateway | Not used directly by the controller. |
| `command/client.py`, `command/physical*.py`, `command/unbalanced_support.py` | Exact command encoding/decoding, signed high-word-first I32, Passive schedule/mode plans, value bounds, preflight evaluation, command verification records, no-retry behavior | Current client is bench-oriented/loopback and authorization-file oriented; extract reusable pure validation/planning helpers or wrap them without importing Viewer state. |
| `command/recovery.py` | Ordered restoration model, immutable capture/digest discipline, unresolved-session reconciliation and no-blind-retry rules | Current tool is a Viewer/API operator recovery tool; controller needs its own service-owned recovery state and an explicit manual escalation path. |
| `control/ownership.py`, `command/coordination.py`, `acquisition_control.py` | Ownership lease/conflict semantics, acquisition pause/drain, exclusive control reservation, rejection classes | Existing implementations are in-memory/simulation or Viewer-coordinated; production controller needs a durable cross-process lease enforced at the gateway/acquisition boundary. |
| `control/state_machine.py`, `control/readiness.py`, `control/freshness.py`, `control/rate_limit.py`, `control/restoration.py` | Session states, readiness blockers, freshness policy, write-rate limits, original snapshot/restoration plan patterns | Controller has its own continuous-service FSM; do not reuse simulated-only execution restrictions as a substitute for production authorization. |
| `control/audit.py`, `control/interactive.py`, `control/system_log.py` | Hash-chained audit convention, command/readback event schema, redaction, bounded event retention, operator labels | Reuse schemas/conventions; controller owns a separate small event store. Do not write the production measurement DB or require the Viewer System Log service. |
| `ems/research.py` / `ems_research.py`, `ems/models.py`, `ems/adapter.py`, `ems/constraints.py`, `ems/shadow.py` | Normalized model conventions, measurement freshness/quality checks, shadow evaluation concepts, unit/sign handling | Shadow runtime is read-only, database/monitor-coupled and not imported by control. Controller shadow mode must be transport-read-only and independent of monitor DB availability. |
| `registers/sofar_hyd_g3_ems_research.toml`, `registers/sofar_hyd_g3_v06.toml`, catalogue/decoder | Provenance, exact register definitions, signed decoding, capability masks and raw-word preservation | Catalogue labels are not authorization. Use reviewed read intervals and exact command policy, not generic catalogue writes. |
| `lifecycle.py` and existing systemd examples | Service unit conventions, stop timeouts, hardening, version-consistent deployment, no service churn during updates | Controller gets its own unit; monitor lifecycle must not restart/stop it implicitly. Shared deployment packaging is optional. |
| `docs/research/passive-mode-registers.md`, `passive-scheduling-0x1187-commissioning.md`, `passive-autonomy-direct-step-20261223.md`, `ari-passive-reproduction-*.md`, `comprehensive-control-restriction-audit-20261223.md` | Firmware/register facts, bounds, restoration order, observed operating point, sign traps and unresolved claims | Physical claims remain scoped to exact device/firmware and evidence class. |

## 4. Service architecture and module boundaries

Suggested package `src/ari_sofar/ems_controller/` (name illustrative; final
layout in Phase 2) and console script `ari-sofar-ems-controller`:

| Module | Responsibility | Must not do |
|---|---|---|
| `config.py` | Parse/validate owner-only TOML, fixed ARI identity, profile bounds, intervals, paths; disable by default | Accept Labor, unknown commands, unbounded values or write-enabling defaults |
| `state.py` | Durable atomic state snapshot: desired state, captured original snapshot, last verified actual, session generation, ownership, unresolved write marker, restoration status | Treat a cached value as measured truth or overwrite the original snapshot |
| `gateway_client.py` | Authenticated FC03/FC16 calls to local gateway using existing protocol; request IDs; no retries; classify refusal vs inverter rejection vs comm failure vs unknown outcome | Open serial ports, scan registers, use a generic write path or switch transports |
| `preflight.py` | Reuse pure command/plan checks: identity/firmware, masks, mode-3 prerequisite for schedule, `Blo<=Bup`, bounds, fresh electrical/fault/BMS data, timeout/action `0/0`, no conflicting owner | Weaken readiness checks because the controller is autonomous |
| `ownership.py` | Cross-process exclusive lease acquisition/renewal/release, manual override, pause/drain coordination | Share ownership with an operator session or fight a human takeover |
| `controller.py` | Continuous FSM (`DISABLED → RECOVERING → IDLE/PAUSED → ACTIVATING/ACTIVE → RESTORING → FAULT/RECOVERY_REQUIRED`), change-only reconciliation, scheduling | Restore automatically on ordinary service stop or retry ambiguous writes |
| `monitor.py` | Periodic exact reads, verification, restart/divergence detection, freshness and protection monitoring | Poll-rewrite already matching values or fabricate missing data |
| `events.py` | Bounded owner-only append-only event journal, hash chain, redaction and rotation | Store secrets/tokens/credentials; grow unbounded |
| `api.py` | Small authenticated local API (Unix socket/loopback) for status, configuration, Start/Pause/Stop&Restore, read/apply and event queries; idempotent command IDs | Bind publicly by default, accept browser origin requests directly or expose generic register writes |
| `__main__.py` / `cli.py` | systemd entry point, `--check`, read-only status/inspection commands | Perform destructive actions by CLI flags during startup |

The service has no aiohttp frontend, no browser assets, no measurement schema
and no third-party runtime dependency beyond what the package already requires
for the gateway/client protocol (and optional stdlib JSON/TOML/SQLite support).
Its steady-state work is one small polling/verification loop and a small event
journal.

## 5. Persistent local configuration and state

Use separate, owner-only paths (exact installation paths finalized in Phase 2):

* `/etc/ari-sofar-ems/controller.toml` (mode `0600`, root/service-owner readable)
  or `~/.config/ari-sofar-ems/controller.toml` for a user service.
* State directory `~/.local/state/ari-sofar-ems/` (or
  `/var/lib/ari-sofar-ems/`): `state.json`, `original-snapshot.json`, `events/`,
  ownership/lease metadata. Atomic write + fsync + directory fsync for state
  transitions.
* Private credential files: gateway read token, gateway command token (distinct
  from the Viewer operator command token if provisioned), Viewer↔controller
  token. Never in Git or logs; mode `0600`.

Minimum configuration fields:

```toml
enabled = false                    # disabled by default
device_id = "inverter_home"        # ARI only; exact reviewed identity
firmware = "V120005"
protocol_version = "01.36"
gateway = { url = "http://127.0.0.1:18081", command_token_file = "...", read_token_file = "..." }
profile = "fixed_passive"
mode = 3
gdes_w = 0
blo_w = 100
bup_w = 400
bounds = { gdes_min_w = -500, gdes_max_w = 400,
           blo_min_w = -200, blo_max_w = 400,
           bup_min_w = 0, bup_max_w = 400 }
read_interval_s = 2.0
verify_interval_s = 10.0
startup_preflight_timeout_s = 60
write_cooldown_s = 30
comm_backoff_s = [1, 2, 5, 10, 30]
event_log = { max_bytes = 8_388_608, max_files = 8, retention_days = 30 }
```

The config loader validates exact local identity and refuses unknown fields,
out-of-range values, `Blo > Bup`, unsupported profiles or write-enabling flags
when `enabled=false`. Configuration changes are versioned locally with an
`applied_at`/digest record; a malformed or partially written file never enables
control. The controller never reads the monitor database or `config.toml` as
control truth.

## 6. Authenticated communication with the Viewer

The controller exposes a deliberately small API, default bound to a **Unix
domain socket** on the same host or loopback TLS/HTTP, never a LAN/public
interface by default. If a remote Viewer is used later, it must connect over
an explicitly configured authenticated TLS endpoint or existing tunnel with
owner-provisioned token/mTLS; the browser never connects to the controller
directly.

* Viewer backend authenticates with its own owner-only credential; commands
  carry an idempotency key, expected controller generation/revision and
  operator identity. No token is returned to the browser.
* Read endpoints: controller status/health, configuration, actual verified
  inverter state (with timestamps/raw words/provenance), captured restoration
  snapshot, ownership/manual state, fault/blocker codes and bounded event log.
* Command endpoints: `start_ems`, `pause_ems`, `stop_and_restore`,
  `read_configuration`, `apply_configuration`, `take_manual_control`,
  `return_control` (see §11). Every command is durable: accepted commands are
  journaled before acknowledgement and cannot be duplicated by a retried HTTP
  request.
* A normal command response distinguishes accepted/queued vs completed and
  always returns final verification state. A lost Viewer connection never
  cancels a running controller transition; a browser that closes before the
  next request does not issue further steps.
* Viewer outage is **not** a controller fault and does not stop the active
  profile. Conversely, Viewer start/stop does not acquire or release inverter
  ownership on the controller's behalf.
* The monitor backend should only **read** controller status/logs for the
  Viewer proxy and forward explicit operator commands through the authenticated
  controller client; it must not write registers itself while the controller is
  active. Existing manual Viewer control remains available only through the
  explicit manual-handover flow.

## 7. Exclusive control ownership and manual handover

Preserve single ownership per inverter/channel:

1. **Normal read-only monitoring** coexists as serialized FC03 reads through
   the gateway, while any physical command requires exclusive command
   ownership: the controller acquires the durable local-owner lease and the
   independent Phase 5B gateway-side `autonomous_control` command lease. Normal
   Viewer/shared-acquisition FC03 reads remain independent of that command-only
   gateway lease; no second controller/session can acquire the command lease
   for the same channel simultaneously.
2. **Manual handover:** an operator clicks `Take manual control` / starts a
   Viewer control session. The controller first stops issuing writes, enters
   `PAUSED_MANUAL` and releases its control reservation; the Viewer's existing
   authorization/review/apply/restore workflow then owns the device. The
   controller may continue read-only status if permitted, but never writes
   while a manual lease exists. The `manual-control` action is a non-physical
   ownership/state transition advertised for `active_regulation`, `paused`,
   `recovering`, `communication_lost`, and clean `monitoring` states (for
   example after a verified Stop & Restore). It is refused while an unresolved
   write, `restoration_failed`, corruption/persistence failure, `fault`, or
   `recovery_required` exists, and `monitoring` handover additionally requires
   no local/gateway ownership conflict and available ownership status. It never
   writes inverter settings and preserves `restoration_required`,
   `restoration_verified`, `restoration_failed`, write-count/budget/reserve
   state and the captured original snapshot; if the controller still holds an
   autonomous lease it persists handover intent before releasing it and fails
   closed if release fails.
3. **Return to controller:** release of the manual session triggers a fresh
   readback capture by the controller. It does not blindly resume from stale
   state: it verifies actual mode/schedule, preflight, then applies the
   configured profile change-only under a new controller generation.
4. **Lease behavior:** leases have bounded TTL and are renewed only while the
   controller is alive and healthy; expiry/contention fails closed. Phase 5B
   implements gateway-side per-channel command leases
   (`manual_control`/`autonomous_control`) and validates lease id, owner, mode,
   identity and expiry inside the channel lock immediately before serial
   command dispatch; missing/expired/revoked/mismatched leases are rejected
   with zero transmission. See
   [phase5b-gateway-command-ownership](phase5b-gateway-command-ownership.md).
5. **Manual commands always win.** If the gateway detects another authorized
   command session, or an operator opens manual control, controller writes are
   refused with an ownership-conflict event; the controller never retries or
   overwrites the operator's change.

## 8. Control profile, preflight and change-only verification

Initial profile — Fixed Passive:

| Parameter | Register | Value | Write group |
|---|---:|---:|---|
| Energy storage mode | `0x1110/1` | `3` Passive | FC16 `[3]` |
| Desired grid power `Gdes` | `0x1187/2` | `0 W` | part of FC16 `0x1187/6` |
| Battery lower bound `Blo` | `0x1189/2` | `+100 W` | part of FC16 `0x1187/6` |
| Battery upper bound `Bup` | `0x118B/2` | `+400 W` | part of FC16 `0x1187/6` |
| Passive timeout/action | `0x1184/2` | stored `0/0` | **not written; precondition** |

Ordered activation: fresh readback and preflight → capture/persist baseline if
this is the first authority → verify/write mode `3` only if needed → verify
mode `3` readback → verify/write six-word schedule only if differs → immediate
FC03 readback must match exact words → operate in `ACTIVE` with periodic
verification. A schedule write is refused unless verified mode is 3. Never
write `0x1184/0x1185`, `0x1187/10`, timeout/action changes, Peak Shaving, TOU,
feed-in, reactive/PF or any uncommissioned block.

Preflight must require: exact ARI identity/firmware/protocol/channel/slave,
active exclusive ownership, valid capability masks/readback, active verified
gateway rule/capability, stored timeout/action `0/0`, fresh valid electrical
telemetry and fault/BMS state within the existing control freshness policy,
`Blo<=Bup`, values inside both controller and gateway bounds, no manual
session/conflict, no unresolved write/restoration state. The controller adopts
the existing fail-closed readiness blockers rather than inventing weaker ones.

Intervals and write policy (defaults, configurable within safe bounds):

* Electrical/telemetry/fault/BMS/protection read: ~2 s; stale/failed sample
  produces a blocker and never a fabricated value.
* Mode + `0x1187/6` schedule verification read: ~10 s, and immediately after
  any write, reconnect, manual handover return or restart evidence.
* Viewer status heartbeat/read: ~5 s (Viewer polls; controller does not require
  a Viewer heartbeat to stay `ACTIVE`).
* Startup wait for fresh preflight: up to 60 s, then fail closed to
  `FAULT/PREFLIGHT_BLOCKED`, no write.
* Change-only writes: only on initial Start, verified inverter restart or
  unexpected divergence while controller still owns authority, or explicit
  Apply/Return-control; minimum write cooldown (30 s) and per-boot/bounded
  write budget to protect NVM/EEPROM. Matching readback causes zero writes.
* Ambiguous write outcome (timeout/connection lost after transmission or any
  unverified response) never retries. Enter `RECOVERY_REQUIRED`, record the
  expected words and pre-write readback, and require readback reconciliation.

## 9. Startup, shutdown and restart behaviour

* **systemd unit:** separate `ari-sofar-ems-controller.service`, hardened
  (`NoNewPrivileges=yes`, `PrivateTmp=yes`, `ProtectSystem=strict`, explicit
  config/state/token paths, no `dialout`/serial access needed), `After=` and
  `Wants=ari-sofar-gateway.service`, `Restart=on-failure` with backoff, bounded
  `TimeoutStopSec`. Works unchanged on a small low-power Linux host; no display
  session or browser dependency. Installation is deferred to a later
  authorized phase.
* **Startup:** load config (disabled by default), validate identity/state,
  open event journal, acquire lease only if persisted desired state is active
  or an operator explicitly starts it, recover unresolved state first, verify
  actual registers and freshness; then activate change-only or report
  `PREFLIGHT_BLOCKED/FAULT`.
* **Service stop/restart:** graceful SIGTERM stops accepting new commands,
  allows only bounded in-flight work, flushes state/event log and releases
  ownership. **Ordinary service stop/restart does not restore the inverter**;
  the last verified Passive configuration remains in the inverter until an
  explicit `Stop & Restore` or operator action. An in-flight write interrupted
  by crash/stop is marked outcome-unknown and reconciled on next startup; it is
  never replayed blindly.
* **Crash recovery:** systemd restarts the daemon; it reloads `state.json`,
  verifies the inverter against the persisted target, and continues according
  to the restoration/unresolved-write rules. If no valid state/original
  snapshot exists for an active desired state, it refuses writes and reports
  recovery required.
* **Update/rollback:** controller state/config schema versions are explicit;
  incompatible updates refuse startup rather than silently migrating control
  authority. Monitor lifecycle/update scripts must not stop the controller.

## 10. Communication loss and inverter restart handling

* **Gateway/RS485/network loss:** no writes are attempted while communication
  is unavailable; backoff `1→2→5→10→30 s` (maximum 30 s), bounded reads only,
  no transport switching/fallback. The controller remains the owner only while
  its lease is valid; if the gateway/inverter is unreachable long enough that
  ownership/health cannot be confirmed, it enters `FAULT/COMM_LOST` and reports
  the last verified state separately from actual state. Restoring
  communication with no unsettled write triggers fresh preflight/verification,
  then resumes read-only monitoring and normal reconciliation. If a write was
  in flight, the outcome-unknown rule applies first.
* **Inverter restart / power cycle:** static firmware evidence says mode 3 is
  NVM-persisted while `Gdes/Blo/Bup` are RAM-only and timeout `0/0` is disabled;
  therefore a restart may return mode 3 with zero/unknown schedule and no
  automatic firmware fallback. The controller detects this from readback
  (e.g. mode still 3 with schedule mismatch/zero and/or operating-state
  cycle), enters `RECOVERING`, runs fresh preflight, then applies the exact
  Fixed Passive target once in the reviewed order (mode verify → schedule) and
  verifies readback. Reapplication is autonomous only while the operator's
  active controller authority and healthy protections remain valid; it is
  bounded by cooldown/restart-recovery budget so a restart loop cannot cause a
  write loop. The exact post-power-cycle state and whether fresh direct
  Fixed Passive reproduces `+100 W` without prior history require physical
  verification (see §13).
* **Inverter continues without communication:** with timeout `0/0` disabled,
  no firmware watchdog restore is assumed. If the protocol/RS485 path is lost
  while Passive remains active, the inverter holds its RAM schedule until
  restart/operator action. Loss of the controller/Viewer is not by itself an
  inverter shutdown; independent electrical shutdown and external monitoring
  remain the out-of-band safety backstop.
* **Manual divergence:** if readback differs from controller target while a
  manual operator/session is active, the controller treats it as intentional
  manual ownership, records the divergence and does not write it back.

## 11. Fault handling and explicit restoration policy

**Restoration target is captured once and immutable** (`original-snapshot`):
before the first autonomous write, read and verify the complete reviewed
original state required by restoration (mode, `0x1187/6`, timeout/action and
provenance) and persist it atomically with digest. Controller restarts and
manual sessions never overwrite this baseline; a new explicit operator snapshot
is required to change it. `Stop & Restore` builds an ordered restoration plan
from current verified state back to the captured original: restore schedule
block while Passive remains active, verify readback, then restore original mode,
verify readback (and timeout/action only if it ever differed; normally
unchanged `0/0`). `Gdes=0` does **not** guarantee zero grid import; restoration
is not an electrical guarantee.

Fault policy is fail-closed and explicit:

| Condition | Controller behavior | Automatic write? |
|---|---|---|
| Gateway/inverter comm lost | `COMM_LOST`, bounded reads, no writes; unknown write → `RECOVERY_REQUIRED` | No |
| Stale/invalid electrical telemetry, fault/BMS protection, unknown capability/semantics | Block preflight/activation; if active, stop autonomous writes and report blocker; keep last verified state visible | No |
| Precondition mismatch (timeout/action not `0/0`, unsupported mask, wrong identity/firmware) | Refuse activation/keep read-only; report exact code | No |
| Readback mismatch after acknowledged write | `FAULT/READBACK_MISMATCH`, preserve evidence, no retry | No |
| Rejected command/Modbus exception | Record category/exception/readback; stop; no retry | No |
| Ownership conflict/manual takeover | Yield immediately, `PAUSED_MANUAL`, never compete | No |
| `Stop & Restore` fails/ambiguous partway | `RESTORATION_FAILED/RECOVERY_REQUIRED`, record completed steps/current verified state; stop and require operator reconciliation | No automatic retry |
| Service crash/restart | Persist state, reconcile; unknown writes block writes | Only reconciling valid state per policy |
| Ordinary service stop/restart | Leave inverter as-is; release ownership | No restore |
| Viewer/network unavailable | Continue active profile; buffer status/events locally | Not applicable |

No automatic restoration on generic fault is proposed: a restoration write
itself requires fresh preflight and may be unsafe/ambiguous during a fault.
`Stop & Restore` is operator-initiated and remains the explicit emergency
restoration path even when Viewer status is stale or timed out: the controller
revalidates live authorization, ownership, captured restoration snapshot and
readback on every step, the Viewer never sends an automatic restoration, and
no other stale-state-dependent mutating control remains enabled. The operator
may also use the existing
manual/recovery workflow and independent electrical shutdown. All fault and
restoration outcomes are journaled with raw words, request IDs, timestamps,
verification result and exact categories (refusal, communication failure,
inverter rejection, readback mismatch, verified).

## 12. Autonomous authorization and operating limits

Autonomous service operation is pre-authorized by an owner-provisioned local
configuration plus an explicit durable `Start EMS` action; it is not granted by
the browser, monitor DB, gateway presence or a stale authorization file. The
controller enforces authorization itself in addition to gateway rules:

* exact device identity `inverter_home` / ARI `V120005` / protocol `01.36`,
  exact active gateway channel/slave and exact firmware-bound commissioning;
  Labor or unknown identities are refused;
* profile allowlist: only Fixed Passive mode `3` + six-word `0x1187/6` within
  reviewed envelope (`Gdes [-500,+400]`, `Blo [-200,+400]`, `Bup [0,400] W`,
  `Blo<=Bup`; initial target `0/100/400`), and only reviewed mode `{0,3}` for
  restoration; no timeout/action writes, no ten-word block, no other scopes;
* bounds enforced independently at controller config, preflight, plan and
  gateway rule; never inherit the EMS shadow `default_disabled_config` 1 W
  fallback as control bounds; fail closed if configured bounds are absent;
* no generic write API, no dynamic scope widening from Viewer, no automatic
  retry, no fallback transport, no automatic Labor/Emonio involvement;
* write-rate/cooldown/change-only budget and restoration-command reserve;
* gateway rules still require exact `register_address`, width, function code
  and allowed values, with a separate command credential; the controller's
  credential should be distinct from the Viewer operator credential and
  restricted to the controller's exact scopes where the gateway version allows;
* owner-only tokens/config/state and redacted logs; physical safety still
  relies on the inverter/BMS/grid limits and independent electrical shutdown
  procedure; software bounds are not a substitute for those protections.

## 13. Confirmed firmware behaviour versus assumptions requiring physical verification

### Confirmed or strongly evidenced (scope-limited)

* Static V120005/V112351 firmware verification: Passive mode selection
  (`0x1110`) and timeout/action (`0x1184/2`) are NVM-persisted; schedule
  `Gdes/Blo/Bup` (`0x1187/6`) are RAM-only with no NVM write; Passive schedule
  writes require stored mode `3`; firmware accepts exactly `0x1184/2`,
  `0x1187/6`, `0x1189/4`; `0x118D/0x118F` and scheduler `0x1191–0x11A9` have
  no implemented handlers/readback/consumer; firmware performs no range or
  `Blo<=Bup` check; timeout action 0 is standby and action 1 restores previous
  mode in V120/V112 static paths; no firmware retry policy should be relied on
  by software.
* Read-only live/local evidence: ARI and Labor masks support Passive block;
  baseline ARI mode 0, timeout/action `0/0`, schedule `0/0/0`; six-word FC16
  write + immediate FC03 readback verified on hardware for mode 3 and Passive
  schedules.
* Physical ARI/Labor experiments: mode 3 schedule `Blo=100` produced the
  reproducible `+100 W` reported battery plateau under preserved zero-PV
  conditions; schedule writes take effect within ~2.4 s; schedule-only
  `0/0/0` drives battery to zero; Passive mode survives software-session and
  browser transitions; `Gdes=0 W` does not guarantee zero grid import; Passive
  timeout `0/0` disables the firmware timeout, so no automatic fallback is
  available; schedule values are not persistent across an inverter power cycle
  (inferred strongly from RAM-only firmware; still needs direct restart test).
* Unresolved activation mechanism: whether the `+100 W` tracking depends on a
  persistent latch from prior high-`Blo` or direct step activation is not
  settled; mode transitions are the best-supported reset context; Fixed
  Passive `0/100/400` is operator-confirmed reproducible in the tested
  conditions, not a universal guarantee.

### Assumptions requiring physical verification before promotion

1. Actual ARI state after a real inverter power cycle: persisted mode 3 with
   zero schedule? Does fresh direct `0/0/0 → 0/100/400` reproduce sustained
   charging without a prior high-`Blo`? Does mode need re-selection?
2. Behavior of the inverter during controller/gateway communication loss for
   minutes/hours with timeout `0/0`: schedule hold, any internal timeout,
   faults, restart or BMS intervention.
3. Exact Passive timeout/action behavior (`0x1184/2`) if it is ever proposed;
   currently out of scope and must not be written.
4. BMS/SOC/temperature/grid/fault overrides and interaction with `Blo=100,
   Bup=400` and `Gdes=0`, including low SOC/temperature and grid outage;
   existing readiness limits are software precautions, not measured limits of
   all internal firmware paths.
5. Write endurance/NVM wear for mode writes and any accidental repeated
   writes; change-only policy is safety policy even where schedule is RAM-only.
6. Whether readback match alone is sufficient for autonomous verification or
   whether an independent electrical/PCC check is required before declaring
   operating-point confirmation (readback is not proof of electrical effect).
7. Exact startup/restart behavior of the planned systemd service under power
   loss, gateway unavailable, monitor running/stopped and manual takeover,
   including whether the controller can reliably distinguish an inverter
   restart from a manual change.
8. Any future expansion beyond Fixed Passive (other schedules, timeout/action,
   modes, phase control) requires its own firmware evidence, commissioning and
   authorization; not implied by this design.

## 14. Local bounded event logging

Use a separate controller-owned append-only journal (JSON Lines segments or a
small owner-only SQLite audit store reusing existing audit conventions; final
choice in Phase 2). Requirements:

* record boundary: state transitions, ownership acquire/renew/release, manual
  handover, command accept/refuse, preflight blockers, exact register/words
  requested, gateway request ID, raw request/response hashes or safe words,
  readback match/mismatch, restoration step/outcome, communication faults,
  restart/recovery detection, config load/change digest and service
  start/stop; never record token values or private endpoints/serials;
* each record includes monotonic/wall UTC timestamps, sequence number, event
  code/severity, controller/config/database version, device/firmware/gateway
  identity binding and `prev_hash`/`hash` for tamper-evident chaining;
* bounded by size/segment count and retention (e.g. 8 MiB × 8 segments or 30
  days, whichever first), rotated locally without affecting active operation;
  disk-space/IO failures are recorded/fail-safe and never cause fabricated
  control state or silent write continuation;
* Viewer can read a bounded/filterable event query and export, but the
  controller remains functional and logs locally when the Viewer/network is
  down. Existing monitor System Log/Activity Log may project controller events
  read-only when available; it is not the controller's source of truth.

## 15. Future Viewer EMS Controller panel

Add an independent Viewer section that talks only to the monitor backend
(which proxies authenticated controller API); no browser direct controller
connection, no token exposure:

* **Controller status:** service state (`DISABLED/IDLE/RECOVERING/ACTIVATING/
  ACTIVE/PAUSED_MANUAL/FAULT/RESTORATION_FAILED`), last verified actual vs
  desired profile, verification freshness/age, ownership lease/manual owner,
  gateway/inverter communication health, unresolved write/recovery count,
  last event/fault/blockers, controller/config version and explicit timeout
  `0/0` precondition state.
* **Configuration:** Fixed Passive target values and bounds (initial profile
  shown read-only/validated; edits require explicit Apply), identity/profile
  binding, intervals, and captured original restoration snapshot; show
  `applies only when controller is authoritative` and never expose generic
  register editing.
* **Buttons/actions:** `Start EMS` (arm/acquire/preflight/change-only apply);
  `Pause EMS` (stop controller writes, release ownership/manual handover, no
  restoration); `Stop & Restore` (ordered verified restoration to captured
  original, then stop/release; disabled/refused when manual owner owns device);
  `Apply Configuration` and `Read Configuration` (read actual readback with
  timestamps/raw words; apply saves desired config and, if active, schedules a
  guarded change-only transition with confirmation); `Take manual control` /
  `Return control` (ownership handover); **Event Log** (bounded filterable
  controller journal, export, no secrets).
* **Operator feedback:** show progress/stage and final verification; if the
  Viewer or browser disconnects, controller continues and state is read from
  the controller on reconnect; never resend uncertain writes. Distinguish
  readback verification from electrical confirmation and display any
  unresolved fault/restoration prominently.

## 16. Phased implementation roadmap

| Phase | Content | Gate / status |
|---|---|---|
| 1 | Architecture, reusable inventory, firmware assumptions split, panel design, roadmap | **This document; documentation only, no writes/deployment** |
| 2 | **Read-only shadow controller** service skeleton: config/state/freshness/event journal, gateway FC03-only client, ownership/read-only shadow status, no write or command credential; records what it would do/verify and exposes local status | **Implemented on feature branch (not deployed)**; no write method/credential/import path, loopback synthetic and static zero-write checks pass; formal cross-process ownership/contention remains Phase 3 |
| 3 | Hardened controller daemon with cross-process ownership/manual handover, authenticated Viewer API, bounded event journal, systemd unit packaging (not installed) and comprehensive synthetic tests for every FSM transition, comm loss, unknown outcome, restart, restoration and lease conflict | Loopback/simulated gateway only; no production deployment; review auth/lease/event contracts |
| 4 | Controlled ARI bench/field supervised commissioning of Fixed Passive only: gateway separate controller credential/exact rules (separately approved), explicit Start/Pause/Stop&Restore, capture/restore verification, communication-loss observation and one controlled inverter restart test under written authorization and independent electrical shutdown readiness | Requires owner authorization and physical evidence checklist; Labor untouched; no expansion beyond Fixed Passive |
| 5 | Production enablement of lightweight systemd service on Omarchy with Viewer proxy/panel, monitoring/backup/update procedures, shadow/active observation metrics, documented recovery drills | Only after Phase 4 passes all safety/restoration/comm-loss/restart evidence and owner approves deployment; no automatic expansion to other schedules/devices |

Phase 2 implementation should begin with a strict no-write build: no command
token, no FC16 method in its gateway client, no command endpoints, and tests
that assert the shadow controller emits only FC03 allowlisted reads and is
independent of monitor DB/Viewer/browser. Later phases add write capability
only behind explicit separate authorization and the ownership/preflight/
readback/restoration gates above.

## 17. Unresolved technical decisions

1. Cross-process ownership/lease enforcement point: extend the existing gateway
   with an explicit control reservation/lease contract versus coordinating
   through the monitor acquisition API/file lock; decide how monitor
   acquisition workers yield when the Viewer is absent.
2. Separate controller gateway credential/rule set versus reusing the existing
   command token; prefer distinct least-privilege credential but requires
   gateway configuration review and deployment authorization.
3. Viewer↔controller transport for same-host vs future remote Viewer
   (Unix socket vs loopback TLS/mTLS/tunnel) and token rotation/replay
   handling.
4. Controller event journal format: append-only JSONL segments vs small
   SQLite hash-chained store; retention/size defaults and fsync/I/O failure
   behavior on constrained flash.
5. Exact post-restart and post-communication-loss ARI behavior (§13);
   especially whether direct Fixed Passive after a fresh power cycle reliably
   reproduces `+100 W` and whether mode 3 is guaranteed persisted.
6. Whether an independent electrical/PCC measurement confirmation is required
   before the controller declares Active/restored, or readback + existing
   telemetry freshness is sufficient for Phase 4.
7. Address of timeout/action safety if timeout `0/0` assumption ever changes,
   and whether any future explicit restoration should use timeout/action as a
   fallback (currently not authorized).
8. Service installation layout/packaging across Omarchy and small low-power
   Linux: user vs system unit, state/config paths, dedicated service user,
   deployment/versioning with existing lifecycle tooling.
9. **Resolved — manual handover from non-active states:** `manual-control`
   now provides a documented, non-physical handover from clean
   `monitoring` to `manual_ownership` (in addition to the existing
   `active_regulation`, `paused`, `recovering`, and `communication_lost`
   states). The advertised action is available only when authorization is
   configured, there is no unresolved write, no `restoration_failed`, no
   state corruption/persistence failure, and (for `monitoring`) local/gateway
   ownership status is available with no conflicting lease. Handover preserves
   all restoration fields and the original snapshot, does not write inverter
   settings, and releases any controller-held autonomous lease with explicit
   fail-closed handling. `fault` and `recovery_required` remain intentionally
   excluded until resolved by the controller's explicit recovery/reconciliation
   or restoration path; the Viewer must not use manual apply while controller
   state is unresolved.

## 18. Phase 1 verification

Documentation-only change. Relevant check: `scripts/test.sh docs`
(`git diff --check` plus relative-link verification); no pytest, browser,
regression suite, physical command, service change, production database access
or deployment.

## 19. Bounded recovery from temporary ownership-API transport outages

Status: **implemented and focused-tested on `feature/history-plot-worker`;
not deployed to production controllers** (production controllers remain on
`058fa80`). No production service restart, configuration change, inverter
command or ownership mutation is part of this correction.

### Root cause

During a brief local-acquisition owner restart/outage, the owner snapshot and
ownership API can refuse connections or time out while its state and the
inverter remain safe. The controller's active supervision renewal failure set
`communication_lost` with `ownership_renewal_failed`, and the next
communication-recovery cycle's `_renew_communication_recovery_ownership()`
caught every non-conflict transport exception and immediately latched terminal
`fault`/`communication_recovery_ownership_renewal_failed`, calling ownership
release on the first transport failure. That bypassed the existing bounded
degradation path (`communication_loss_limit`) even though no ownership conflict,
authorization failure or inverter safety fault had occurred.

### Corrected behavior

* Ownership/lease API failures are classified explicitly. Temporary transport
  unavailability (`snapshot_unavailable`, `network_timeout`,
  `transport_error`, connection/timeout categories) enters/continues the
  existing bounded degradation path (`_enter_or_continue_degradation`) using
  the configured `communication_loss_limit`; writes stay suspended and
  ownership/restoration obligations/write counters are preserved until
  recovery or the bounded limit latches terminal
  `communication_lost_limit_exceeded` (or the recovery-state equivalent).
  Genuine ownership conflicts/manual takeovers yield to `manual_ownership`;
  authorization/configuration errors, malformed responses and confirmed
  safety/configuration preflight faults remain terminal and released.
* No recovery write or automatic physical command retry is performed. Automatic
  return to `active_regulation` still requires valid authorization, a valid
  original restoration snapshot obligation/digest, one fresh coherent snapshot
  generation with clean preflight, unchanged inverter settings/profile,
  verified local and gateway command ownership leases, and immediate
  validation before reporting active.
* Communication recovery derives the required history coverage interval from
  the **last verified supervision** anchor (the conservative earliest valid
  `last_successful_supervision_at`/`last_execution_verified_at`; missing,
  future or invalid anchors are unverifiable), not merely from the first
  detected communication failure. It verifies the complete local owner
  hash-chained control-ownership event journal from that anchor through the
  current retained head before renewing leases or reading and again
  immediately before reporting `active_regulation`: the response must declare
  the expected contract/read-only state and matching count, every row must
  have matching contract, positive sequence, valid timestamp/details and a
  recomputed valid hash/`prev_hash`, and sequences/hash links must be strictly
  contiguous within and across pages until a row at or before the verified
  supervision anchor. Any manual/conflicting control ownership
  acquisition/release or yield event in that interval yields to
  `manual_ownership` (`ownership_conflict_history`) and never auto-activates.
  **Empty, incomplete, discontinuous, corrupted, pagination-exhausted or
  otherwise unverifiable ownership history never authorizes automatic
  recovery** and remains blocked as terminal
  `communication_recovery_ownership_history_uncertain` (with the specific
  category such as `ownership_history_empty`, `ownership_history_incomplete`,
  `ownership_history_discontinuous` or `ownership_history_corrupted`).
  Transient history/ownership-status API transport failure stays in bounded
  `communication_lost` (`ownership_history_unavailable`).
* Automatic communication recovery requires **proven continuity of both
  original ownership leases** in addition to the intact non-empty event
  journal: the local owner `/v1/ownership` active lease and the enforced
  gateway command-ownership active lease must both remain present with the
  last verified supervision anchor's original `lease_id`, owner, mode and
  unchanged `acquired_at`, checked both before renewal and again after final
  renewal immediately before reporting `active_regulation`. An active lease
  held by another owner/mode yields to manual ownership
  (`ownership_conflict`); a changed lease identity/acquisition time blocks
  terminal uncertainty (`ownership_continuity_discontinuous`); a missing/
  absent local or gateway original lease blocks terminal uncertainty
  (`ownership_continuity_missing`); missing/malformed/unverifiable status or
  anchor evidence blocks (`ownership_continuity_unverifiable`). **Missing
  original leases are never accepted solely on the basis of the event
  journal**, because the journal is not guaranteed to record every failed
  append. Supervised commissioning continues to fail closed without automatic
  reactivation.
* The same transport/conflict/safety classification is applied to active
  supervision lease renewal and controller-restart recovery ownership handover;
  malformed history or uncertain authority is never treated as permission to
  activate. The bounded communication-recovery failure counter (`_comm_failures`)
  is reset **only** after successful final recovery verification and the
  transition to `active_regulation` (in `_mark_supervision_success`); failures
  at snapshot, preflight, profile, final lease, final history/continuity or
  activation checks do not reset it, so consecutive recovery failures continue
  to consume `communication_loss_limit` and eventually latch terminal fault.
* Safety-supervision recovery ticks are decoupled from the shadow controller's
  unrelated `comm_backoff_s`: active/recovering cycles use
  `recovery_retry_interval_s` (default 10 s, bounded by
  `ownership_ttl_s / 3` so leases renew timely), failure increments occur at
  most once per retry interval, and terminal fault requires both
  `communication_loss_limit` consecutive counted failures **and** at least
  `recovery_grace_s` (default 35 s) of continuous transient degradation.
  Temporary 20–30 s protection-evidence staleness therefore recovers
  automatically with writes suspended and ownership retained; sustained
  failures still latch a bounded safe fault/release; confirmed safety,
  configuration, ownership-conflict and uncertain-write failures bypass the
  transient path and remain immediate.

### Focused synthetic regressions

`tests/test_ems_transient_resilience.py` covers short owner API outages,
owner-restart combined history/lease transport failures, prolonged outage
limit exhaustion, lease loss (local expiry and gateway command-lease loss),
manual takeover history (including released takeovers), empty/incomplete/
discontinuous/corrupted/uncertain/malformed history responses, takeover between
last verified supervision and first communication failure, authoritative local
and gateway lease continuity discontinuities, missing original local/gateway
leases despite an intact event journal, recovery failure-counter reset only on
final transition to active, external configuration changes during outage,
invalid authorization during outage, gateway ownership transport timeout, and
confirmed BMS protection faults during recovery. Results: all 42 tests in
`tests/test_ems_transient_resilience.py` pass; targeted existing checks pass
(`tests/test_ems_phase8_2a.py` communication-recovery/persistence selection: 4
passed; `tests/test_ems_autonomous_execution.py` autonomous
supervision/manual-handover selection: 3 passed;
`tests/test_gateway_command_ownership.py` crash/ownership-conflict: 1 passed;
`tests/test_phase9b_lifecycle.py` manual-return reconnection: 1 passed;
`tests/test_supervised_ems_commissioning.py`
restart/communication-loss-no-auto-reactivation: 1 passed); changed Python
files compile and `git diff --check` passes. All fixtures are
in-memory/temporary synthetic state; no serial port, gateway, inverter or
production state is accessed.
