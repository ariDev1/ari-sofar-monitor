# EMS live shadow-mode commissioning (Phase 3)

Status: 2026-12-16. Branch `research/external-energy-management`.
Application version remains `0.9.2.1`; production schema remains v9; EMS
research schema remains v1. This document records sanitized commissioning
results. Raw electrical measurements, private configuration/endpoints,
research databases and full-page screenshots remain outside Git.

**Control authority: shadow only — no physical control.** No Modbus write,
Passive Mode activation, inverter/battery/grid/firmware setting change,
gateway allowlist modification or production database migration was performed.

## 1. Initial operational state

* Monitoring host owns both acquisition workers; no second monitoring backend
  was started. `ari-sofar-monitor.service` and `ari-sofar-tunnel.service` were
  active; one monitoring Python process owned both configured interfaces.
* ARI (`inverter_home`): active `remote_rtu` through the existing authenticated
  Omarchy gateway/tunnel; gateway reachable through the existing tunnel.
* Labor (`inverter_lab`): active `solarman_v5`; one established SOLARMAN TCP
  connection owned by the monitoring process, no competing logger client.
* Production database: existing local SQLite, schema v9, quick check OK, about
  3.24 GiB, configured retention 6 h; available retained coverage at inspection
  start was ~5.5 h for both devices. Disk free: ~29 GiB.
* Baseline production health (5-minute window before EMS deployment):
  * ARI: 299/299 successful cycles, 1 overrun, average cycle 0.384 s, block
    latency average 88.4 ms/max 323.3 ms.
  * Labor: 265/265 successful cycles, 16 overruns, average cycle 0.691 s,
    block latency average 175.5 ms/max 3401 ms (existing timeout variance).
* No private EMS configuration or EMS research database existed before this
  phase. Systemd unit and startup command were recorded and backed up privately
  before the controlled restart.

## 2. Deployment procedure and corrections

1. Created private ignored `config.ems.toml` from `config.ems.example.toml`
   with `enabled=true`, `mode="shadow"`, `decision_interval_s=1.0`,
   `retention_hours=24`, separate `ari-sofar-ems.sqlite`, both devices enabled,
   all five strategies, and conservative research limits: max charge/discharge
   500 W, max grid import/export 500 W, zero PCC target 0 W, fixed battery
   hypothesis +100 W, phase noise threshold 10 W, SOC 10–95 %, battery temp
   0–45 °C.
2. Confirmed expected branch commits, no physical write path, production schema
   v9 compatibility and rollback (`ari-sofar-monitor.service` backup outside
   Git; original service command remains usable without `--ems-config`).
3. Adjusted only the monitoring service unit to add
   `serve --ems-config /home/rene1/ari-sofar-monitor/config.ems.toml`; did not
   restart the tunnel/gateway or change gateway allowlist.
4. First restart exposed a startup-argument placement error (`--ems-config`
   was placed before `serve`); systemd retry loop failed cleanly and no
   production DB damage occurred. Corrected placement to
   `serve --ems-config ...`, daemon-reloaded and performed a controlled
   restart; service recovered with both workers and EMS shadow session active.
5. During live workspace verification a slow latest-decision query
   (~14 s on the growing research DB) was found and corrected to an indexed
   max-id-per-strategy query (~7–25 ms); added regression coverage and
   performed the controlled restart to load the correction. Shadow decision
   interval was also measured from evaluation start rather than post-write end
   to avoid skipping every second normal ~1 s acquisition cycle.
6. Final process:
   `/home/rene1/ari-sofar-monitor/.venv/bin/python -m ari_sofar.cli --config
   /home/rene1/ari-sofar-monitor/config.toml serve --ems-config
   /home/rene1/ari-sofar-monitor/config.ems.toml --host 127.0.0.1 --port 8788`
   with one acquisition worker per device and one EMS shadow runner thread.

## 3. Historical replay using real production measurements

Read-only replay window: `2026-12-16T17:25:00Z`–`17:35:00Z` (10 min per
device), selected because both installations had retained complete cycles and
negative individual PCC phase active-power samples.

Command used:

```bash
.venv/bin/python -m ari_sofar.cli --config config.toml ems replay \
  --ems-config config.ems.toml \
  --start 2026-12-16T17:25:00+00:00 --end 2026-12-16T17:35:00+00:00
```

Results (private session evidence, sanitized aggregate):

| Item | ARI | Labor |
|---|---:|---:|
| Frames replayed | 598 | 550 |
| Decisions (5 strategies/frame) | 2,990 | 2,750 |
| Simulations (3 target strategies/frame) | 1,794 | 1,650 |
| Validation status | all `degraded` (missing battery power limits; unsupported masked AC fields) | all `degraded` (missing battery limits; unsupported masked AC fields; 349 missing-state frames) |
| Constraint-adjusted / rejected | 0 / 0 | 0 / 0 |
| Unknown feasibility | all control decisions (missing BMS power limits; some missing operating state) | same |
| Average engine frame computation | 0.185 ms | 0.207 ms |
| Negative-phase frames | 254/598 | 77/550 |
| Simultaneous import/export phase frames | 12 | 2 |
| Phase cancellation available (> noise threshold) | 333/598 | 46/550 |
| Phase cancellation status | 0.026 mean where available; descriptive only | 0.043 mean where available |

The replay used SQLite `mode=ro`; production schema stayed v9 and existing
retained window counts, timestamps, block success/latency sums and measurement
value sums were identical before/after (while normal production acquisition
continued). Replay exposed and motivated compressed research JSON storage:
uncompressed 10-min research DB was ~80 MB; compressed v1-compatible storage
reduced the same replay to ~28.3 MB (~65 % reduction) with transparent read
compatibility for existing plain JSON rows.

## 4. Live shadow-mode commissioning acceptance

Final live shadow session started `2026-12-16T18:11:02Z`. Acceptance snapshot
over the first 5 minutes (`18:11:02Z`–`18:16:02Z`):

| Item | ARI | Labor |
|---|---:|---:|
| Frames processed | 223 | 211 |
| Decisions | 1,115 | 1,055 |
| Simulations | 669 | 633 |
| Validation | degraded (real missing/unsupported/stale indicators) | degraded (same) |
| Constraint adjustments / rejections | 0 / 0 | 0 / 0 |
| Duplicate cycle skipped | 0 observed in this live window | 0 observed |
| Engine decision compute average/max | 0.015 / 0.059 ms | 0.016 / 0.049 ms |
| Total frame compute average (adapter + validation + engine, excluding DB writes) | ~11.3 ms | ~11.3 ms |

Live shadow session continued running after acceptance; total frame rate was
~1.4 frames/s combined with decision interval 1 s per device (normal cycles can
be slightly shorter than the monotonic interval so some cycles are intentionally
skipped). Both devices produced valid PCC total/phase, battery power/SOC/SOH/
temperature, PV total and load frames; ARI produced valid inverter phase powers;
Labor phase powers were mask-declared unsupported. `phase_cancellation` was
unavailable at near-zero/noise-threshold conditions and available in 141/223
ARI and 9/211 Labor frames, with zero cancellation and no simultaneous
import/export phase frames in this low-exchange acceptance window (the replay
window contained opposing phase flows).

### Production acquisition health before vs during EMS

| Window/metric | ARI before | ARI during live EMS | Labor before | Labor during live EMS |
|---|---:|---:|---:|---:|
| Cycles / success | 299/299 | 300/300 | 265/265 | 279/279 |
| Overruns | 1 | 0 | 16 | 13 |
| Average cycle duration | 0.384 s | 0.388 s | 0.691 s | 0.626 s |
| Block latency avg / max | 88.4 / 323.3 ms | 89.6 / 375.6 ms | 175.5 / 3401 ms | 173.5 / 3408 ms |
| Communication/partial failures | 0 | 0 | 0 | 0 |

Production acquisition remained healthy; no EMS error/traceback or retention
prune failure appeared in the service journal. Process RSS was ~63 MB during
live shadow; service memory remained well below previous 472 MB peak. Existing
adaptive scheduling and one-connection-per-inverter ownership were preserved.

## 5. Live measurement availability matrix

Usable = normalized quality `valid` or `derived` after age/plausibility
validation. Live 5-min acceptance snapshot; replay availability was similar
with replay-specific absence of auxiliary mappings and Labor inverter phase
powers unsupported.

| Measurement | ARI usable / frames | Labor usable / frames | Finding / action |
|---|---:|---:|---|
| PCC total + L1/L2/L3 active power | 223/223 all | 211/211 all | Excellent; sign conversion documented, physical sign validation pending independent reference |
| Inverter total active power | 223/223 | 211/211 | Available; Labor per-phase inverter P unavailable (capability-mask unsupported) |
| Inverter L1/L2/L3 active power | 223/223 | 0/211 (unsupported) | Labor mask/AC policy declares phase P unsupported; no scan/exception authorized |
| Battery voltage/current/power/SOC/SOH/temperature | 223/223 all | 211/211 all | Available each frame |
| PV interface combined power | 223/223 derived | 211/211 derived | Same-block PV1+PV2 derived; currently 0 W Labor |
| Load power (reported) | 223/223 | 211/211 | Available; normalized consumption-positive assumption unvalidated |
| DC bus voltage | 221/223 (2 stale) | 43/211 (168 stale) | Already acquired independently but sparse/stale; Labor mostly older than 5 s max age |
| Inverter operating state | 223/223 | 151/211 (60 stale) | Mostly available; Labor state block less frequent/stale |
| Energy storage mode (`0x1110`) | 0/223 (stale auxiliary evidence) | 0/211 (stale auxiliary evidence) | Exists in research auxiliary snapshot Dec 14; not assigned production acquisition/gateway allowlist; stale > max age |
| Dynamic BMS charge/discharge power limits (W) | 0/223 missing | 0/211 missing | Not in current production catalogue/flow; current limits A from persisted diagnostics are stale; no canonical power-limit source yet |
| Persisted battery charge/discharge current limits (A) | 0/223 (stale) | 0/211 (stale) | Adapter now maps persisted `battery_current_limits` diagnostics; timestamps old >5 s so stale; A units not W |
| Fault/warning indicators | 0/223 (stale) | 11/211 valid (200 stale) | Adapter now maps persisted extended-diagnostics fault words; stale snapshots not treated as confirmed fault-free; no active faults in valid snapshots |
| Operating-state / DC bus same-cycle alignment | partial | partial | Independent latest-success timestamps preserved; not simultaneous |

Prioritized software/acquisition proposals (no changes made in this phase):
1. Software/mapping: keep improved auxiliary diagnostic mappings; consider
   per-measurement freshness thresholds by acquisition cadence (e.g. slow
   diagnostics vs 1 s electrical channels) and configurable maximum age rather
   than forcing all channels through 5 s. Add persisted BMS current-limit /
   fault schema mapping to normalized fields (already mapped; watch units A).
2. Catalogue/allowlist: assign/produce a reviewed auxiliary/diagnostic mapping
   for dynamic battery power limits and energy storage mode if future authorized
   acquisition is requested; current gateway allowlist supports existing
   production diagnostics only and must not be changed in commissioning.
3. Comparative phase analysis: Labor inverter phase mask unsupported; rely on
   PCC phase powers (available both) for phase-aware comparison; do not bypass
   mask/display policy without separate approval.
4. Before physical control: fresh dynamic BMS power limits, fresh fault/state
   gating, synchronized state/DC bus timestamps and independent PCC sign
   reference remain prerequisites; no additional physical acquisition was
   performed here.

## 6. Live workspace verification

Opened the actual viewer at `http://127.0.0.1:8788/` with Playwright against
live ARI/Labor data. Verified:

* `EMS research` button visible only because EMS shadow is enabled; workspace
  hidden by default when disabled.
* `Shadow mode — no physical control` badge visible; all sections present:
  Research status, Electrical operating conditions, Strategy comparison,
  Historical analysis, ARI versus Labor.
* Strategy table showed all five strategies; actual vs hypothetical values
  separate; observe/phase analysis-only no commands; zero/charge/fixed exactly
  matched configured research limits/targets with `accepted` simulation status
  and explicit unknown feasibility limitation.
* History chart rendered live stored frames and metric switching; comparison
  table rendered descriptive status and overlap/limitations; zero sliders or
  physical-control buttons in workspace body; no browser console/page errors.
* All three themes verified with computed token colors and screenshots outside
  Git:
  * `/tmp/opencode/phase3-live-ems-dark.png`
  * `/tmp/opencode/phase3-live-ems-light.png`
  * `/tmp/opencode/phase3-live-ems-instrument.png`

Viewer access: open `http://127.0.0.1:8788/`, select device, click `EMS
research` in the top utility bar. No physical control action exists.

## 7. Research database growth and retention

Measured live growth over 60 s with both devices running: 86 new frames,
430 decisions, 2.43 MB SQLite + WAL growth = ~40.5 KB/s = ~28.3 KB/frame,
~146 MB/h. Replay compressed DB was ~28.3 MB for 1,148 frames (~24.7 KB/frame).
SQLite page allocation/WAL/index growth varies with transaction/checkpoint
timing and actual cycle rate.

Approximate storage requirements based on measured live growth (both devices,
1 s nominal interval, compressed v1-compatible JSON; uncertainty ±20–30 % from
SQLite pages/WAL/retention pruning and any annotated preserved sessions):

| Period | Estimated research DB growth |
|---:|---:|
| 1 h | ~146 MB |
| 6 h | ~0.88 GB |
| 1 day | ~3.5 GB |
| 7 days | ~24.5 GB |
| 30 days | ~105 GB |

Free disk at inspection was ~29 GiB alongside a 3.24 GiB production DB.
Practical recommendation: keep normal shadow retention at **24 h or shorter**
(6–12 h conservative) with annotated experiment sessions preserved; 7-day/30-day
continuous shadow capture is not practical on this disk without archival/export
or lower frame rate/rollup. Private `config.ems.toml` uses `retention_hours =
24`, and `ShadowRunner`/runtime prunes every 5 minutes while preserving
annotations and any session with frames overlapping annotated windows. No
production database retention change was made.

## 8. Converter experiment annotations and analysis procedure

Use the existing CLI (private EMS DB, no physical effect):

```bash
# Point/transition annotations use a short bounded transition window because
# end_at must be later than start_at.
.venv/bin/python -m ari_sofar.cli --config config.toml ems annotate \
  --ems-config config.ems.toml --device inverter_home \
  --label converter_on \
  --start 2026-12-16T18:30:00+00:00 \
  --end 2026-12-16T18:30:02+00:00 \
  --notes "Operator switched experimental converter on"

.venv/bin/python -m ari_sofar.cli --config config.toml ems annotate \
  --ems-config config.ems.toml --device inverter_home \
  --label converter_off \
  --start 2026-12-16T18:40:00+00:00 \
  --end 2026-12-16T18:40:02+00:00 \
  --notes "Operator switched experimental converter off"
```

Recommended labels: `experiment_start`, `converter_on`, `converter_off`,
`experiment_end`, `operator_observation`, `config_change`. For each experiment,
record baseline before activation, activation transition, stable active
operation, deactivation transition and recovery. Existing annotation and
analysis endpoints:

* `GET /api/v1/ems/devices/{device_id}/annotations`
* `GET /api/v1/ems/events/{annotation_id}/analysis?pre_seconds=60&post_seconds=120`

Event-window analysis reports baseline/during/after means, changes in per-phase
and aggregate PCC power, inverter total, battery charging, PV, opposing power,
phase cancellation and DC bus voltage, response latency within acquisition
resolution, settling statistics and explicit insufficient-frame limitations.
It never switches, energizes or operates the converter. A live commissioning
annotation (`phase3_shadow_commissioning`) was created on the ARI device for
the acceptance window to verify persistence and event analysis.

## 9. Remaining blockers before supervised physical control

Live shadow works, but physical control remains blocked by:

* unverified dynamic Passive Mode semantics (Gdes sign/tracking/ramp/accuracy,
  Blo/Bup bounds/equal-bound interpretation, timeout/fallback, volatile vs
  EEPROM write endurance, interaction with PV/BMS/grid/EPS/Unbalanced Support);
* missing fresh dynamic BMS charge/discharge power limits and stale fault/
  operating-state/mode evidence; current 5 s age policy makes slower diagnostic
  sources stale, so freshness design and authorized acquisition of dynamic
  limits/mode/fault gating are needed;
* independent PCC sign validation against a reference instrument/operator
  observation (normalized inversion is documented/protocol-consistent but not
  physically validated);
* no write-capable path exists by design: a separate authenticated write
  service/gateway protocol, restricted register allowlist, command readback,
  watchdog/timeout fallback, change-only write/wear policy, restoration of
  autonomous operation, independent shutdown and staged bench/low-power
  commissioning remain separate work;
* matched operating conditions / converter experiment evidence are still
  required to resolve ARI versus Labor regulation differences; the live window
  was low-exchange (no simultaneous phase import/export), while replay showed
  opposing phase flows. Comparisons are descriptive, not causal.

The live read-only EMS shadow subsystem remains running with production
monitoring active; no physical control functionality was added.


## 6. Phase 3.1 workspace responsiveness correction and live acceptance

Status: 2026-12-16. No production DB migration, EMS research schema change,
strategy semantics change, write path or gateway/allowlist change. The
shadow runner remained independent of the browser and was only restarted as
part of the controlled monitoring-service deployment; the tunnel service was
not restarted and kept the same PID.

### Reproduction and correction

Before changing code, the live workspace was observed with a browser DOM
mutation/sampling harness while the old drawer remained open. Over 24 s it took
483 samples and recorded 241 nearly-empty samples (sections dropped from 5 to 0)
with repeating `5 → 0 → 5` transitions about every 10 s: the background drawer
context refresh cleared `#ems-body` to a loading placeholder and the old
renderer rebuilt the complete workspace, tables and chart on every response.
The same renderer also fetched full latest/history/comparison payloads and
replaced chart paths every cycle.

The corrected workspace mounts its skeleton once, updates referenced nodes and
attributes in place, and keeps the persistent SVG chart instance. Independent
resource schedulers skip ticks while the same resource is in flight, abort
work on close, use generation/device guards to discard stale or delayed
responses, retain last-valid data on failures with component-level stale
messages, and stop all polling when the drawer is closed. Device switching
clears the previous device before loading the newly selected device; delayed
old-device responses cannot render under the new device. The chart preserves
metric/strategy/range/zoom/cursor and selection/scroll/focus across refreshes,
and labels dense display-only min/max-extrema rendering without altering stored
data. Presentation uses readable strategy/status/feasibility labels, compact
strategy table columns, expandable reasons/limitations, grouped actual
measurements/units, concise UTC timestamps with precise UTC/local tooltips and
explicit simulated-versus-physical/authority wording.

### Backend latency and payload measurements (live, new code)

Measured against the live private research database through the local viewer
API after controlled restart (20 repetitions unless noted; warm history cache
except the one-time cold first call):

| Endpoint | Median | p95 | Max | Payload |
|---|---:|---:|---:|---:|
| `/api/v1/ems/status` | 5.4 ms | 10.7 ms | 14.3 ms | 2,465 B |
| ARI `/latest?compact=1` | 38.8 ms | 48.1 ms | 66.1 ms | 23,150 B |
| Labor `/latest?compact=1` | 36.7 ms | 45.5 ms | 50.7 ms | 23,444 B |
| ARI `/latest` (default full contract) | 40.2 ms | 57.2 ms | 57.2 ms | 80,492 B |
| ARI `/history?...&compact=1` (15 min, 693 points, n=15) | 65.9 ms | 81.4 ms | 978.4 ms* | 2,018,022 B |
| ARI `/history?compact=1&after_frame_id=...` incremental | 2.2 ms | 3.8 ms | 4.1 ms | 515 B |
| `/comparison` (15 min, 20 metrics, n=15) | 164.4 ms | 186.4 ms | 235.7 ms | 23,154 B |

\*One cold-cache first history call after restart populated decoded compact
metric records; subsequent calls were warm. Before the correction, the same
live history call took ~1,572 ms and returned 9.14 MB; comparison took ~4,312 ms
and returned 4.06 MB. Compact latest omits bulk decision diagnostics while
preserving proposed/adjusted targets, simulation status and all metrics; default
full latest/history contracts remain compatible. EXPLAIN QUERY PLAN confirms
`ems_frames_device_time`, `ems_decisions_frame_strategy` and
`ems_decisions_device_time` indexes are used; focused regression tests are in
`tests/test_ems_phase31.py` and browser lifecycle/slow-response tests in
`tests/test_ems_browser.py`.

### Continuous live browser acceptance (5 minutes)

Final acceptance ran `2026-12-16T19:20:07Z`–`19:25:21Z` (305.1 s) in headless
Chromium against the deployed local viewer, with the workspace open,
metric/strategy/range set to battery / Zero PCC / 15 min, zoomed and cursor
active, scroll/focus positioned, and DOM/network/long-task observation active:

| Metric | Result |
|---|---:|
| DOM samples | 3,526 |
| Unexpected blank/loading samples | **0** |
| Failure-state samples | 0 |
| Chart cursor / zoom state missing samples | 0 / 0 |
| Minimum sections / strategy rows / chart series / comparison rows | 5 / 5 / 4 / 20 |
| Removed sections / strategy table / chart nodes | 0 / 0 / 0 |
| Same section / table / chart / drawer node identity | true / true / true / true |
| Chart updates (in-place path/data attribute mutations) | 285 |
| Selections / scroll / focus preserved | true / true / true |
| Latest requests (successful, overlaps) | 305 (0 failures, 0 overlaps) |
| Status requests | 76 |
| History requests (successful, overlaps) | 61 (0 failures, 0 overlaps) |
| Comparison requests | 15 |
| Browser page/console errors, failed requests | 0 / 0 |
| Browser request median/p95/max | latest 58.0/93.4/230.8 ms; status 11.3/36.2/166.4 ms; history 18.2/32.5/53.1 ms; comparison 219.6/255.2/345.9 ms |

Display-only extrema-preserving decimation was active and labelled in all
samples; stored chart data was untouched. The persistent chart and all five
sections stayed visible throughout; there were no transient structural
removals. Long-task observation recorded 63 tasks (max 146 ms) during the
observed run; a standalone 20 s baseline showed the production viewer itself
also emits periodic long tasks (~3 per 20 s, max ~98 ms), while the open EMS
workspace added roughly one long task per 20 s in that comparison.

### EMS runner and production acquisition health

The shadow runner stayed active during acceptance (`runner_running=true`,
`runner_error=null`, session `6821a811-3fda-40e1-8688-a3e9da00ca06`):
its session totals grew from 8 to 462 frames, 40 to 2,310 decisions and 24 to
1,386 simulated decisions; validation remained degraded with zero constraint
adjustments/rejections and no runner failure. Database counts grew accordingly
(EMS frames 7,379 → 7,833; research sessions 7; annotation preserved).

Production acquisition during the 5-minute window:

| Device | Cycles success/total | Non-success | Overruns | Avg cycle | Block latency avg / max |
|---|---:|---:|---:|---:|---:|
| ARI | 312/314 | 2 (one isolated `dc_bus_voltage` remote-RTU response timeout 1.03 s, then one quarantined recovery cycle) | 1 | 0.391 s | 89.7 / 1,030.2 ms |
| Labor | 287/287 | 0 | 12 | 0.627 s | 176.7 / 3,412.1 ms |

The single ARI timeout/quarantine pattern also appeared earlier in the day
(17:00, 17:39, 19:00) unrelated to EMS evaluation; acquisition recovered on the
next cycle and the conservative quarantine/no-retry safeguards behaved as
designed. Both production workers stayed active, latest frames were fresh for
both devices at acceptance end, and the service journal showed no EMS errors or
prune failures. Private acceptance JSON and theme screenshots remain outside
Git at `/tmp/opencode/phase31-live-acceptance.json` and
`/tmp/opencode/phase31-live-ems-{dark,light,instrument}.png`.
