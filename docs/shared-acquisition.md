# Phase 3B shared acquisition (Option D implementation)

Status: implementation and focused synthetic validation, released in stable
`v0.11.0` (2026-12-25); originally documented 2026-12-24 on branch
`feature/autonomous-ems-controller`. **No gateway change, inverter write or
Labor modification is part of this release.**
This implements the accepted
[ownership decision](ems-controller-ownership-decision.md).

## Components

| Path | Role |
|---|---|
| `src/ari_sofar/local_acquisition/` | Lightweight Omarchy-local ARI acquisition owner: existing `acquisition` block plan/read helper, `scheduling` timing constants, gateway `RemoteRtuTransport`, snapshot/status lifecycle, on-demand read-only diagnostics proxy |
| `config.local-acquisition.example.toml`, `docs/ari-sofar-local-acquisition.service.example` | Sanitized owner configuration and systemd template (not installed) |
| `src/ari_sofar/ems_controller/snapshot_client.py`, `config.ems-controller.snapshot.example.toml` | Shadow controller snapshot source (`source = "snapshot"`); original timestamps/provenance preserved; direct gateway source remains selectable rollback |
| `src/ari_sofar/transport/shared_snapshot.py` | Optional monitor transport `shared_snapshot`: shared blocks from latest snapshot, non-shared diagnostics via owner on-demand proxy; never calls the gateway directly |
| `src/ari_sofar/local_acquisition/ownership.py` | Owner-only durable acquisition/control lease; manual/diagnostic reservations preempt local acquisition (which yields and resumes), while command-only `autonomous_control` ownership leaves normal local acquisition/Viewer snapshots running and serialized through the gateway; write authority remains false |
| `src/ari_sofar/local_acquisition/ram_first.py`, `recorder.py` | Default RAM-first runtime: bounded 15-minute live ring, continuous RAM energy integration, compact minute/hour/day summaries, change-based events, small protection/energy checkpoints and explicit channel-selective, time/quota-bounded operator sessions consuming existing snapshots only. The previous continuous SQLite recorder remains selectable as `recording.mode = "legacy"` for rollback; no additional Modbus requests are issued. |
| `src/ari_sofar/local_acquisition/api.py`, `client.py` | Authenticated ownership endpoints `GET /v1/ownership`, `POST /v1/ownership/acquire`, `POST /v1/ownership/release`, bounded `GET /v1/history` plus client methods for coordinated handover and Viewer history retrieval |
| `src/ari_sofar/control/interactive.py`, `control/capabilities.py` | Manual Inverter Control resolves a configured enabled `remote_rtu` interface as physical gateway target while `shared_snapshot` remains active, acquires a manual local ownership lease around pre-write readback/write/reconciliation and releases it afterwards |
| `tests/test_shared_acquisition.py`, `tests/test_ems_controller_viewer.py` | Focused synthetic tests for duplicate prevention, stale snapshots, reconnect/workstation absence, rollback config, history/timestamps, ownership conflicts/yield and handover |

## Scheduling based on Phase 3A measurements

The Phase 3A live measurement (ARI, 9600 baud, monitor 1 s cadence) was avg
cycle **0.668 s** (0.594–0.782 s), avg inter-cycle gap **0.092 s**, AC
**179.9 ms**, PV **64.2 ms**, battery **64.3 ms**, each LOAD block **62–64 ms**,
state **50.6 ms**, DC bus **60.7 ms**. The local owner therefore:

* keeps the existing essential AC/PV/battery + LOAD plan at a default 1 s target;
* defaults estimates to those measured block values and updates with a robust
  bounded recent latency statistic (median of the retained samples, lower of
  two samples, and a twice-default cap for a single sample) so one slow
  successful read cannot inflate the scheduling estimate for the whole
  `scheduling.py` latency window and starve a block for 120 s; repeated slow
  successful reads still raise the estimate, while failed reads are never
  recorded as latency successes;
* uses remaining slack under `cycle_budget_s = 0.90 s` for optional control
  work, with at most `max_control_blocks_per_cycle = 3`; safety-critical
  BMS/fault/protection blocks plus state/DC-bus and required EMS control
  blocks are deadline-prioritised (critical protection/state first, required
  control blocks next) and may use the bounded hard poll-interval budget
  instead of being silently excluded by the soft cycle budget. Genuinely slow
  reads are still attempted by their freshness deadline, bounded by the
  per-cycle control cap; no read bursts or fabricated freshness occur;
* bounds BMS/protection snapshot freshness to 10..15 s (`max(10, min(15,
  interval * 2.5))`), so older configurations cannot expose protection
  evidence longer than 15 s;
* reports overrun, observed cycle duration, estimated duration and
  `latency_estimator` in the snapshot/status; failed reads remain explicit
  error/stale evidence with no current raw words.

## Snapshot and on-demand API

The owner exposes an authenticated loopback API (bearer owner-only token,
default `127.0.0.1:18082`; optional TLS/tunnel):

* `GET /v1/snapshot` — raw shared blocks with original `request_started_at` /
  `response_received_at`, `latency_ms`, outcome, error/category, observed
  sequence, `max_age_s`/`age_s`/freshness, complete provenance (device, owner,
  gateway channel/slave/session, catalogue identity, config digest, sequence),
  read-only/no-command-capability markers and ownership state. Failed/stale
  blocks expose no current raw words; previous success is separate/stale.
* `GET /v1/status`, `GET /v1/events`, `GET /v1/health`.
* Gateway command ownership lease enforcement (Phase 5B, outside Git-external
  deployment) is documented in
  [phase5b-gateway-command-ownership](phase5b-gateway-command-ownership.md);
  normal shared acquisition remains independent of that command-only lease.
* `GET /v1/ownership` — current durable lease state; authenticated
  `POST /v1/ownership/acquire` and `POST /v1/ownership/release` coordinate
  manual/autonomous/diagnostic ownership handover. Manual/diagnostic
  acquisition waits for any in-flight gateway read to finish before returning;
  owner reads check the lease before every block, queued on-demand reads fail
  `ownership_paused`, competing control leases conflict, and release lets local
  acquisition resume. Autonomous command ownership does not pause local
  acquisition or snapshot updates (Phase 5B); gateway-side command ownership
  is enforced independently on command endpoints. These endpoints grant no
  register-write authority (`write_authority=false`).
* `POST /v1/read` — bounded **read-only** address/quantity/timeout request for
  workstation-specific diagnostic blocks not in the shared snapshot. The
  owner executes it only in available timing slack (never against an active
  manual/control lease) and returns raw words with original timestamps and
  provenance. Write-like fields/methods are rejected.

## Persistent local measurement recording and Viewer retrieval

The default local owner is **RAM-first** and persists only compact summaries,
change events and small checkpoints; detailed history is limited to the
15-minute RAM ring unless an operator starts an explicit bounded session. It
consumes already-acquired snapshots and on-demand responses without a second
poller or additional Modbus requests. See
[ram-first-storage](ram-first-storage.md). The previous continuous recorder
configuration (`[recording] mode = "legacy"`, `retention_hours = 48.0`,
`max_rows = 4000000`, `prune_interval_s = 60.0`, SQLite at
`state_dir/measurements.sqlite3`) remains available only as an explicit
rollback checkpoint; raw-before-decode and quality/outcome semantics are
unchanged in that mode and in explicit operator sessions.
Recorded decoded channels include battery voltage/signed current/signed power/
SOC/SOH/temperature, BMS SOC/capacity/SOH/voltage/current/protection, PV
voltage/current/power, PCC active/reactive/apparent power totals and active
phases (AC voltage/phase current/phase reactive/phase PF fields are not
duplicated as decoded rows; they are reconstructed on demand on the Viewer
from the retained raw AC/PV blocks), inverter AC power/phases/frequency,
LOAD/EPS active power/phases and system load, operating state, DC-bus voltage,
and the twelve device energy counters when the reviewed `energy_statistics`
block is present. Local integrated counters
(`integrated_battery_charge_wh`, `integrated_battery_discharge_wh`,
`integrated_battery_net_wh`, `integrated_pv_wh`, `integrated_inverter_ac_wh`,
`integrated_pcc_import_wh`, `integrated_pcc_export_wh`, `integrated_load_wh`)
are also derived from the recorded snapshot power samples without additional
Modbus traffic; integration never bridges missing blocks or gaps >5 s and
history rows are emitted at most once per minute. Rolling time and row-count
retention bound disk use; the service status exposes `recording` storage
health/rows/oldest-newest timestamps and last error. Recording failures never
block acquisition, controller monitoring or physical-control safeguards.

Authenticated `GET /v1/history` returns `ari_sofar_local_acquisition_history_v1`
with bounded `start`/`end`, optional `channel`/`channels` allowlist, `limit`
(1–5000), `after` measurement-ID cursor and optional `include_raw`; failed/
stale rows carry null values and explicit quality, and missing intervals are
not interpolated. Authenticated `GET /v1/history/blocks` returns the bounded
retained raw AC/PV/state observations directly (initial/`after` incremental
cursors, exact block timestamps/provenance/outcomes and window retention
facts) without duplicating decoded channel storage on the acquisition host.
The Viewer reconstructs supported missing AC/PV electrical and calculated
channels on demand from those blocks using the existing decoder/calculation
functions, with a bounded per-device raw observation cache and incremental
tail requests. Cache entries claim complete coverage only when continuity is
proven; an incremental cursor beyond the cached newest observation invalidates
coverage rather than stitching across an unknown gap, so a later complete request
refetches the missing range while ordinary valid tails remain incremental.
Ordinary shared-snapshot series incremental requests also use the owner's
bounded `after`/limit pagination instead of fetching the full window first. The Viewer exposes the same read-only authenticated history
through `GET /api/v1/devices/{device_id}/local-history` (alias
`/api/v1/devices/{device_id}/omarchy-history`) for both configured devices,
using the configured `shared_snapshot` endpoint/token after Workstation
reconnection. The Viewer battery comparison uses this shared local-acquisition
history and integrated energy path for both ARI and Labor; legacy Toshi rows
decoded with the documented baseline BMS scales are corrected at the Viewer
history boundary from preserved raw words (or legacy summary ratio), while new
local-owner summary rows carry per-row scaling profile/provenance markers and
are never double-scaled. Summary rows from a pre-scaling database generation
are classified by that generation; rows from the old global-marker-only
database are explicitly flagged ambiguous instead of inferred from magnitude,
with their stored value withheld at the display boundary and preserved in the
stored evidence. Firmware-specific BMS scaling (V120005 vs V112351) is verified
from the inverter response builders; capacity unit and BMS current sign remain
explicitly unresolved.

The shadow controller with `source = "snapshot"` reads monitoring snapshots
only (never the gateway and never on-demand reads). For active execution
preflight, readback and continuous monitoring, the execution manager routes
its read-only FC03 evidence through the local owner's authenticated on-demand
proxy instead of issuing direct gateway reads that would collide with the
continuously running local acquisition service; gateway access is used only
for exact command ownership/writes. Both snapshot and on-demand EMS reads fail
closed on missing, malformed/timezone-naive, stale or future
`response_received_at` timestamps (and partial-mask fallback applies the same
check); downstream execution preflight/supervision independently revalidates
the timestamp and age against its own clock before accepting evidence or
issuing writes. The monitor transport
`shared_snapshot` serves shared blocks from snapshots and routes missing
diagnostic blocks through `POST /v1/read`, preserving existing decoding,
SQLite raw-before-decode history, diagnostic capabilities and timestamps via
transport provenance hooks.

## Compatibility and rollback

* Existing direct `remote_rtu` gateway acquisition and controller
  `source = "gateway"` (or absent source) remain unchanged and explicitly
  selectable; `supported_transport_ids()` retains the historical three IDs
  while `shared_snapshot` is an opt-in monitor source transport.
* Labor is supported by the same read-only local-owner and `shared_snapshot`
  contract (for example a lightweight Toshi Labor owner with its own gateway,
  token, state directory and SSH tunnel). Labor-specific capability handling is
  preserved: `pcu_enabled` defaults false for `inverter_lab`, and ARI-only PCU
  selector commissioning/dual switching remains rejected for Labor. When the
  reviewed Labor gateway PCU allowlist and `pcu_enabled=true` are separately
  enabled, `pcu_selected_identity_enabled=true` uses the read-only selected
  identity path: selector-bracketed population `0x6004/1` and identity
  `0x6010/11` captured inside the existing optional 30 s PCU group, persisted
  owner-only as `pcu-selected-identity.json`, reverified after startup,
  reconnect and gateway-session change (and on `pcu_identity_interval_s`), with
  selected measurements withheld whenever selector, population, live serial
  identity versus persisted/verified historical identity, or freshness
  validation fails. Selected PCU integrated energy uses actual acquisition
  timestamps and deduplicates repeated cached snapshots; invalid selector
  attribution breaks continuity. No selector write or dual-PCU switching is
  performed. Existing Labor direct-gateway/SOLARMAN paths remain selectable
  rollback options.
* Existing viewer/API/storage schema v9 contracts are unchanged; provenance
  timestamps are stored in existing block/measurement timestamp fields.
* Physical write authority is absent from the local owner, shadow controller
  and ownership lease (`write_authority=false`). Manual Inverter Control keeps
  its existing explicit per-device authorization/preflight/readback/
  restoration safeguards and now uses the ownership lease handover while
  shared acquisition remains installed; no configuration switch or service
  restart is required.

## Multiple inverters per site and profile switching

A site may test different physical inverters on the same battery or gateway
without reusing an old device identity or causing a second gateway poller:

* Each physical inverter has its own stable device ID (ASCII letters, digits,
  `_` or `-`, max 64 characters). Existing `inverter_home`/`inverter_lab`
  keep their documented default firmware mappings; a new ID should declare
  `firmware` and `protocol_version` explicitly in both owner and Viewer
  configuration so BMS scaling and provenance stay unambiguous.
* The site local-acquisition owner keeps one profile per inverter under its
  private config directory (`profiles/<device_id>.toml`) with a matching
  `device_id`, explicit identity fields and a separate `state_dir` for each
  inverter. History, energy checkpoints and PCU identity files therefore do
  not mix when hardware is swapped.
* The Viewer lists all inverter profiles for the site, but only one is enabled
  at a time. Every profile selects its `shared_snapshot` interface; the
  configured `remote_rtu` interface remains an inactive control target and
  never competes with the owner for normal acquisition.
* `./switch-inverter.sh <site> <device_id>` (with `--dry-run` for a
  validation-only plan) uses the private
  `~/.config/ari-sofar-monitor/inverter-switch.json` manifest to stop the
  Viewer safely, validate/install the matching site-owner profile, restart and
  verify the owner snapshot identity, update the Viewer profile flags (and
  restart/verify the Viewer). On failure it restores the previous owner and
  Viewer configuration. Gateway rules, tokens, authorization files and
  physical-control permissions are never changed by this switch; an
  uncommissioned inverter keeps `control_enabled = false`.
* When the same physical inverter moves to another site, keep its stable
  device ID and create the matching owner profile on the target site. After
  stopping the old owners and physically rewiring, run
  `./switch-inverter.sh <target-site> <device_id> --move` (or `--dry-run
  --move` first). The move variant copies the target site's
  `shared_snapshot`/`remote_rtu` interface endpoints into that inverter's
  Viewer profile, stops the previous site's owner service, then performs the
  normal validation/activation/verification flow. The previous site's owner
  profile and state remain available for switching back later.

Focused synthetic coverage: `tests/test_shared_acquisition.py` and
`tests/test_inverter_switch.py`.

## Focused validation

`tests/test_shared_acquisition.py` covers snapshot contract/provenance, stale
and failed blocks never substituted, measured-timing budget/max-control
spreading, the overnight 269 ms slow-success `bms_alarms` regression and
deadline-priority rescue without fabricated freshness, duplicate request
prevention, API auth/read-only rejection and
on-demand read, controller snapshot consumption without gateway polling,
monitor shared-block/timestamp/history preservation and on-demand diagnostic
proxy, Workstation/API absence while local acquisition continues and
reconnection recovery, ownership manual preemption/yield/resume/expiry, and
explicit direct-gateway rollback configuration.

## Proposed deployment sequence (not performed)

1. Install the local owner in an isolated Omarchy environment; keep the
   existing gateway and its allowlist unchanged. Validate `--check` and run one
   `--once` cycle; verify snapshot sequence/timings and zero writes.
2. Start the local owner under a supervised unit (no boot autostart yet) and
   verify snapshot freshness/overhead against the Phase 3A baseline.
3. Add a separate authenticated SSH tunnel forward for the snapshot API (no
   gateway change), configure the monitor's ARI interface as
   `shared_snapshot` with a fallback plan to switch `active_interface` back to
   `remote_rtu` (direct gateway) if diagnostics/history verification fails.
4. Verify monitor cycles, original timestamps/raw words, diagnostics on-demand
   reads and no duplicate gateway requests; then switch the shadow controller
   to `source = "snapshot"` and verify `matches`/matches-with-provenance.
5. Stop before any active control; future writes require the gateway/lease
   safety gates and separate authorization.
