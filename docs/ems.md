# EMS research subsystem (shadow mode, replay and simulation)

Status: Phase 2 research foundation, branch
`research/external-energy-management`. Application version is `0.9.2.5`,
production schema remains v9 and production acquisition/web behaviour is
unchanged when no EMS configuration is supplied. **The EMS subsystem has no
physical Modbus write path, cannot activate Passive Mode and cannot change
inverter, battery, grid or gateway configuration.** It is disabled by default.

Related documents:

* [external-energy-management research](research/external-energy-management.md)
* [Passive Mode register research](research/passive-mode-registers.md)
* [EMS architecture and future physical-control design](ems-architecture.md)
* [Phase 3 live shadow commissioning](research/ems-live-commissioning.md)
* [Phase 4 physical control readiness](physical-control-readiness.md)
* [Measurement integrity](measurement-integrity.md) and
  [transport/gateway](remote-rs485-gateway.md) contracts.

## 1. Package boundaries

`src/ari_sofar/ems/` is a separate, transport-free subsystem:

| Module | Responsibility |
|---|---|
| `models.py` | Typed measurement, frame, validation, target, decision, constraint and simulation records |
| `normalize.py` | Source-channel mapping, explicit sign conversions, missing/unsupported quality and provenance |
| `analysis.py` | Phase-aware metrics, frame validation/quality checks and `build_frame` |
| `adapter.py` | Read-only `ProductionMeasurementAdapter`, `SyntheticMeasurementAdapter` and prepared `EmonioRecordedAdapter` |
| `strategies.py` | Common strategy interface, five initial strategies, deterministic multi-strategy engine with per-strategy state |
| `constraints.py` | Centralized operational limits, BMS/SOC/temperature/state/fault gating, `Blo <= Bup`, I32 validation |
| `simulator.py` | Pure signed-I32 high-word-first encoding/decoding and deterministic no-hardware Passive command simulation |
| `store.py` | Separate research SQLite database (`ari-sofar-ems.sqlite`, schema v1), sessions/frames/decisions/simulations/annotations/comparisons, retention |
| `reporting.py` | ARI/Labor comparison metrics, event-window analysis and history points |
| `replay.py` | Read-only historical replay from the production measurement DB |
| `shadow.py` | Shadow-mode orchestration consuming already-acquired cycles |
| `recording.py` | Operator-controlled research recording lifecycle over the existing shadow runner/store |
| `config.py` | Strict separate TOML configuration loader/validator |
| `api.py` | Read-only history routes plus authenticated software-only recording start/stop/status routes |

No module in `ems/` imports transports, acquisition workers, the gateway,
pyserial, pymodbus, sockets or HTTP clients. `tests/test_ems_runtime.py`
includes an AST-level regression test asserting no physical transport,
acquisition or write-call capability exists in this package.

## 2. Normalized measurement model and sign conventions

`Measurement` carries name, value, unit, quality
(`valid|derived|stale|missing|unsupported|invalid`), source, observed_at, age,
cycle/measurement/block reference, raw original value, sign conversion and
provenance. `MeasurementFrame` groups measurements with device identity, source,
cycle identifiers/timestamps, reference time, capabilities, metadata, timing and
`FrameValidation`. Missing, unsupported, stale and invalid values remain
distinct and are never replaced with artificial zero.

Normalized internal conventions:

| Quantity | Normalized sign | SOFAR -> normalized conversion / notes |
|---|---|---|
| PCC active power (total + L1/L2/L3) | positive = grid import; negative = export | SOFAR telemetry convention is positive export / negative import, so adapters multiply by **−1**; original value and conversion note are preserved. Local catalogue sign status is unvalidated/provisional |
| Passive `Gdes` target | positive = grid import; negative = export | Manufacturer-documented Gdes convention already matches normalized PCC sign; no inversion when encoding hypothetical targets |
| Battery power/current and Passive `Blo`/`Bup` | positive = charging; negative = discharging | SOFAR documents battery charge-positive; conversion **+1**; bounds use the same documented sign |
| PV power (PV1/PV2/combined) | positive = generation | conversion **+1**; PV interface power is not automatically asserted to be solar origin |
| Inverter AC active power (total + phases) | positive = delivered towards AC system | SOFAR output P documents discharge/output positive; conversion **+1**; sign remains provisional locally |
| Load power | positive = consumption | reported system load preserved with **+1** and explicit unvalidated-assumption provenance |
| Reactive power / power factor | reported signed value preserved | direction/sign meaning provisional; no invented conversion |
| Battery SOC/SOH/voltage/current/temperature, DC bus voltage, operating state | direct | magnitudes/codes preserved with quality and timestamps |

Boundaries are kept explicit: PCC phase powers, inverter terminal phase powers,
battery DC power, PV DC power, load (if available) and conversion losses are
different physical boundaries and are not silently interchanged. Total PCC is
not assumed equal to the sum of PCC phases; validation reports conflicts.
Independent acquisition channels are not assumed simultaneous: per-channel
timestamps/ages and `non_simultaneous_channels: true` are retained. A derived
PV total is created only from same-cycle/same-block PV1+PV2 evidence.

## 3. Measurement validation

`validate_frame` reports `valid`, `degraded`, `invalid` or `unavailable` plus
issues, errors, warnings, missing mandatory measurements, stale list, identity
and timestamp checks, cycle completeness, conflict flags and conflict details:

* mandatory measurement missing/rejected/unavailable (default
  `pcc_active_power_total_w`, configurable);
* stale channels relative to reference time / `max_age_s`;
* invalid device identity or expected device mismatch;
* invalid/missing/inconsistent timestamps (including measurement after reference
  time and cycle completion before start);
* incomplete acquisition cycle (`cycle_complete: false` from failed blocks);
* unsupported capability-mask values preserved as `unsupported`, never zero;
* non-finite values, implausible AC/battery voltage/current/temperature/SOC;
* conflicting reported total vs same-frame phase sum for PCC or inverter AC
  (configurable tolerance; conflict preserved as a warning/flag);
* missing available battery limits and missing operating state;
* active fault/warning indicators.

Strategies check required measurements and frame validity; insufficient or
invalid input produces an explicit `unavailable`/`invalid` decision with reason
and limitations, never fabricated targets.

## 4. Strategy interface and initial strategies

`Strategy.evaluate(frame, capabilities, limits, config, previous_state,
timestamp) -> StrategyDecision` receives only normalized data/configuration/state;
it has no transport access. Decisions include strategy id/version, timestamp,
validity status, reason, objective, proposed `Gdes/Blo/Bup`, input measurement
references, limitations, diagnostic payload and optional next state. The
`StrategyEngine` runs multiple strategies independently over the same frame,
applies constraints, measures per-decision computational milliseconds and keeps
per-device/per-strategy state deterministically.

| Strategy id | Objective and proposal | Notes / limitations |
|---|---|---|
| `observe_autonomous` | Characterize actual conditions; proposes **no** command | Reference observation; stateful `observations_seen` counter; no artificial targets |
| `zero_pcc` | Aggregate PCC target `target_w` (default 0 W); `Blo = permitted lower bound`, `Bup = permitted upper bound` | Uses reported aggregate PCC total or, only when complete, calculated sum of three PCC phases with basis recorded; zero aggregate does not imply zero per-phase power |
| `charge_only` | Configurable `target_grid_w`; `Blo = 0 W`, `Bup = permitted positive charging bound` | Does not guarantee actual charging; grid import, PV availability, inverter and BMS constraints remain explicit |
| `fixed_battery_power` | Configurable `target_grid_w`; `Blo = Bup = requested battery power` | Labeled research hypothesis; equal bounds do not guarantee fixed physical battery power |
| `phase_aware_research` | Calculates phase metrics; analysis-only by default | If optional `aggregate_target_w` is configured, proposes aggregate Gdes/Blo/Bup only; never fabricates per-phase commands |

Initial strategy parameters are validated strictly in `[ems.strategies.<id>]`;
unknown options (including any write/control option) are rejected.

## 5. Phase-aware electrical analysis

For normalized PCC phase active powers `P1, P2, P3`:

```text
P_total         = P1 + P2 + P3
P_import        = sum(max(Pi, 0))          # positive phase power
P_export        = sum(max(-Pi, 0))         # negative phase power magnitude
P_absolute      = sum(abs(Pi))
P_opposing      = min(P_import, P_export)
P_phase_spread  = max(Pi) - min(Pi)
C_phase         = 1 - abs(P_total) / P_absolute   if P_absolute > noise_threshold_w
                = unavailable                      otherwise
```

Example `+100, -500, +100 W`: total `-300`, imports `200`, exports `500`,
absolute `700`, opposing `200`, spread `600`, cancellation `0.5714`.
Zero/absent noise (<= threshold) yields explicit cancellation unavailable.
These are descriptive electrical indicators; phase cancellation is not an
efficiency measurement, not proof of generation and not a per-phase inverter
command. PCC phase powers are not inverter terminal powers.

## 6. Operational constraints

The centralized constraint layer consumes `[ems.limits]` required positive
research bounds (`max_charge_w`, `max_discharge_w`, `max_grid_import_w`,
`max_grid_export_w`; missing/invalid limits are configuration errors and never
default to unrestricted), optional SOC/temperature bounds, and observed
BMS/state/validation conditions.

For each proposed target it:

* validates finite integer I32 representable watts and `Blo <= Bup` before
  adjustment;
* clamps `Gdes` to `[-max_grid_export_w, +max_grid_import_w]` and battery bounds
  to `[-max_discharge_w, +max_charge_w]`;
* clamps further to observed available BMS charge/discharge power limits when
  available; when missing, records explicit limitation
  `bms_battery_limits_missing_not_invented` and feasibility
  `unknown_bms_battery_limits_missing`, never inventing limits;
* applies SOC research bounds (at/above max blocks charging; at/below min blocks
  discharging) and rejects targets outside configured battery temperature
  bounds, active fault indicators or non-grid-connected operating states;
* copies frame validation/staleness limitations and records any adjustments.

Results distinguish `requested` target, `constraint_adjusted` accepted target,
`rejected`, `analysis_only`/`not_applicable`, and `feasibility`
(`within_research_limits` vs `unknown_*`). Research limits are additional
software constraints, not replacements for inverter/BMS/grid protection and
never modify grid safety or anti-islanding settings.

## 7. Command simulation

`simulator.py` provides pure functions `encode_i32`, `decode_i32`,
`encode_passive_setpoints`, `decode_passive_setpoints` (high-word-first signed
two's complement). Encoding test vectors:

```text
 +500 W = [0x0000, 0x01F4]
 -500 W = [0xFFFF, 0xFE0C]
    0 W = [0x0000, 0x0000]
```

These are encoding/simulation tests only and are never transmitted to an
inverter. `SimulatedPassiveController` deterministically supports simulated
command acceptance, rejected constraint/invalid parameter ranges, unsupported
capability, communication timeout, stale measurement conditions, readback
mismatch, loss of simulated control authority, and simulated timeout fallback
(to standby or previous energy-storage mode). Every result states
`command_simulation_only: true`, `physical_transmission: false` and
`plant_model: not_modelled`: command simulation is not an electrical plant
model and does not claim to reproduce SOFAR's proprietary internal algorithm or
actual measured inverter behaviour.

## 8. Shadow mode

`ShadowRunner` consumes already-acquired persisted cycles through
`ProductionMeasurementAdapter` (read-only SQLite queries). It never opens a
transport, never requests Modbus reads and never starts a second acquisition
worker. It is **disabled by default**; when a separate configuration has
`enabled = true` and `mode = "shadow"`, the runtime may start it alongside the
normal acquisition workers only by explicit operator opt-in (`--ems-config`).

* Triggered by existing completed-cycle notifications and/or direct
  `evaluate_device` calls; runs independently of an open browser.
* Configurable decision interval (default 1.0 s) measured with a monotonic
  clock, plus cycle-ID deduplication so the same persisted cycle is not
  repeatedly evaluated; acquisition timestamps/cycle IDs are preserved.
* Runs all enabled strategies for the device, applies constraints, simulates
  command outcomes (no transmission), records minimal normalized frame evidence
  and decisions in the separate research DB, associates actual measurements with
  each decision and records per-frame computational overhead/averages.
* Session lifecycle: start → in-progress session → completed/partial/interrupted
  final status. Failures in EMS evaluation are logged and never stop production
  acquisition or fabricate measurements.
* Cross-process ownership: active shadow recordings and independent CLI replay
  sessions hold a per-session advisory lock file under
  `<ems-database>.locks/` in addition to the in-process registry. Independent
  maintenance/CLI processes therefore cannot classify or delete a live
  recording/replay session merely because its ID is absent from their local
  registry; the OS releases the lock automatically if the owning process
  crashes, allowing conservative `interrupted` reconciliation and cleanup.
  Normal release unlinks the lock while still holding it; stale cleanup
  acquires the lock before unlinking, and the lock directory itself is retained
  (empty after cleanup) so concurrent session creation cannot race directory
  removal/recreation.
* Normal shadow operation requires no gateway allowlist change and no
  additional clients connected to either inverter/logger.

### Operator-controlled recording lifecycle

Research recording is independent of continuous production acquisition and of
historical read access. `recording_mode` in `[ems]` selects startup behavior:

* `"automatic"` (default when the field is absent) preserves the previous
  behavior: when `enabled = true` and `mode = "shadow"`, one shadow recording
  session starts with the service.
* `"manual"` starts inactive. An operator starts/stops recording explicitly via
  `POST /api/v1/ems/recording/start` and `POST /api/v1/ems/recording/stop`
  (existing HTTP Basic/origin security applies). A manual configuration never
  silently resumes recording after a restart.

A recording may select a non-empty subset of configured enabled devices and
per-device configured strategies, plus an optional bounded duration
(`duration_s`/`duration_seconds`, maximum 24 h) with automatic stop. Start is
refused while a recording/stop transition is already active, so no duplicate
or overlapping runner/session can exist. Stop blocks new evaluations, lets an
in-flight evaluation finish safely (or skips before any write), finalizes the
session with start/end timestamps, counts and measured database footprint
delta, and preserves all history. Stopping or starting a recording never
stops/changes acquisition, transports, inverter control state, limits,
validation, retention or gateway settings. Lifecycle transitions are published
to the System Log as `ems_research_recording_started`/
`ems_research_recording_stopped`/`ems_research_recording_failed` operational
events without duplicating continuous measurements. Inactive recording emits
no research frames; GET routes never start or stop recording.

## 9. Historical replay

`run_replay` / `ari-sofar ems replay` reads cycles from the existing production
measurement database using SQLite `mode=ro` only, preserves original cycle and
measurement timestamps and gaps (no interpolation/resampling), runs selected
strategies through the same engine/constraints/simulator, and writes results
only to the separate EMS research database. Missing historical information
(battery limits, state, ranges with no frames) is reported explicitly as
limitations/partial status, never fabricated. Repeating replay with the same
inputs is deterministic for normalized decisions/targets.

## 10. Research persistence and retention

The research database path is configured separately from the production DB and
the application refuses identical paths. Schema v1 tables:

* `ems_sessions` + `ems_session_devices` — session kind (`shadow`/`replay`),
  mode (`shadow`/`offline_replay` only), timestamps/status, config snapshot,
  summary, computational timing, device/identity references;
* `ems_frames` — source/cycle references, reference/generated timestamps,
  validation status and compact normalized measurement evidence JSON (enough to
  reproduce decisions after production retention expiry). JSON columns at or
  above 512 bytes are transparently stored as `z85:` base85-encoded
  zlib-compressed payloads while older plain-JSON rows remain readable;
* `ems_decisions` — frame/session/device/strategy IDs and versions, proposed,
  constraint-adjusted/effective targets, constraint result/feasibility, reason,
  limitations, input measurement references, diagnostic payload, computational
  ms;
* `ems_simulations` — simulated-only result status/code/detail, synthetic raw
  words/readback/fallback transition, explicitly no physical transmission;
* `ems_annotations` — research event windows (label/start/end/notes);
* `ems_comparisons` — optional saved descriptive comparison reports.

There is no migration of the production measurement database (stays v9) and no
copying of millions of raw production rows. Configurable `retention_hours`
prunes expired unannotated EMS sessions (cascading to their frames/decisions/
simulations) in bounded batches, while annotations and sessions with frames
overlapping annotated experiment windows (or explicitly linked annotations) are
preserved. Actively owned/recording sessions are protected regardless of age;
eligible rows are selected after excluding active and preserved rows so pinned
old evidence cannot starve pruning of later eligible sessions. Unowned
`in_progress` sessions left by an interrupted process are reconciled to
`interrupted` (never silently `completed`) only when no cross-process lock is
held; recording starts/retention runs perform this reconciliation. Retention
runs independently of whether recording is active (every 5 minutes and on
startup) and never deletes an actively owned session row. Expired unannotated
frames/decisions/simulations inside a continuously active session are pruned in
bounded batches (cascading from expired frames), while frames overlapping
annotation windows are preserved. This keeps continuously running
automatic-mode (or long duration-less) recording bounded by retention rather
than exempting it indefinitely; completed annotated sessions remain preserved
as a whole. Latest production knowledge and measurement integrity are untouched. Phase 3 measured live
compressed growth ~146 MB/h (~28 KB/frame for two devices); see the live
commissioning report for 1 h/6 h/day/7-day/30-day estimates and the recommended
24 h-or-shorter retention on this host.

## 11. ARI versus Labor comparison and event analysis

`comparison_report` and `GET /api/v1/ems/comparison` compare stored EMS records
for two devices over requested windows or their stored ranges. They report
per-device descriptive statistics for aggregate/phase PCC powers, positive/
negative/opposing phase power, cancellation, inverter phase/total powers,
battery charge/discharge power, PV, DC bus voltage, SOC/temperature and
hypothetical strategy targets, plus overlap detection, missing coverage,
per-metric comparison status (`compared_descriptive_only_not_causal`,
`not_comparable_missing_measurement` or
`not_comparable_no_overlapping_frames`), firmware difference notes and explicit
limitations. Comparisons never infer causation.

`analyze_event_window` (API `GET /api/v1/ems/events/{id}/analysis`) uses stored
frames around an annotation to compute baseline/during/after means, changes in
phase/PCC/battery/PV quantities, residual phase imbalance, descriptive response
latency (first frame exceeding a baseline threshold with acquisition-resolution
caveat), settling statistics and explicit insufficient-frame limitations.

The prior evidence-based findings about ARI/Labor differences remain in
[ari-labor-regulation-comparison](research/ari-labor-regulation-comparison.md)
and [external-energy-management](research/external-energy-management.md); this
phase provides the reproducible software to evaluate them with new shadow/replay
data. No synthetic/private measurement results are committed.

## 12. Configuration

`config.ems.example.toml` is a sanitized separate example. Copy to a private
local file and preserve production configuration. Key rules:

* `[ems] enabled = false` by default; `mode` accepts only `shadow` or
  `disabled`; any physical/active/control/write mode is rejected explicitly.
* `decision_interval_s > 0`, `retention_hours > 0`, `database` resolves relative
  to the EMS config file and must not equal the production database path.
* `recording_mode` is `"automatic"` (default when omitted; preserves existing
  startup behavior) or `"manual"` (starts inactive, never auto-resumes).
* `[ems.limits]` is mandatory with positive `max_charge_w`, `max_discharge_w`,
  `max_grid_import_w`, `max_grid_export_w`; optional SOC/temperature bounds.
* `[ems.validation]` configures staleness/plausibility/tolerance/mandatory
  fields with finite validation rules.
* `[ems.devices.<id>]` selects enabled flag and non-empty unique strategy IDs;
  keys must match configured production device IDs.
* `[ems.strategies.<id>]` accepts only known strategy options; unknown/write
  options are rejected.

### Prepared production configuration (documented, not applied)

The intended future production configuration keeps production monitoring
continuous and records research manually only:

* Private `config.toml`: `retention_hours = 6` (measurement retention and
  inherited System Log temporal retention) and `system_log_max_size_mb = 50`.
  System Log temporal retention inherits `retention_hours`; no duplicate
  retention key is required.
* Private `config.ems.toml`: `[ems] enabled = true`, `mode = "shadow"`,
  `recording_mode = "manual"`, `retention_hours = 24`, configured separate EMS
  database path, and existing configured safety limits unchanged (no limit
  relaxation).
* Viewer research recording default remains 60 minutes; manual recordings never
  automatically resume after a service restart. Existing physical control
  capabilities/authorization and Labor autonomous/physically read-only behavior
  remain unchanged.

This preparation is documentation only: production configuration/service was
not modified by this phase, and applying it requires separate owner
authorization, a controlled restart, and confirmation that existing pinned
evidence/orphan session handling is preserved.

Practical offline research commands (no physical effect, production DB opened
read-only, separate EMS DB written):

```bash
# Offline historical replay using the disabled-by-default example config
cp config.ems.example.toml config.ems.toml  # edit private paths as needed
.venv/bin/python -m ari_sofar.cli --config config.toml ems replay \
  --ems-config config.ems.toml \
  --start 2026-12-16T00:00:00+00:00 --end 2026-12-16T00:10:00+00:00 \
  --device inverter_home

# Inspect persisted research counts/sessions
.venv/bin/python -m ari_sofar.cli --config config.toml ems status \
  --ems-config config.ems.toml

# Add a bounded event/transition annotation for event-window analysis.
# Recommended labels: experiment_start, converter_on, converter_off,
# experiment_end, operator_observation, config_change. Because end_at must be
# later than start_at, a transition point can use a short transition window.
.venv/bin/python -m ari_sofar.cli --config config.toml ems annotate \
  --ems-config config.ems.toml --device inverter_home --label converter_on \
  --start 2026-12-16T00:02:00+00:00 --end 2026-12-16T00:02:02+00:00 \
  --notes "Operator switched experimental converter on"
```

Explicitly enabling shadow mode for a future operator-approved deployment
(requires a separately planned controlled service restart; not performed in
this phase and not required for normal production monitoring):

```bash
# In the private config.ems.toml set enabled = true, then:
.venv/bin/python -m ari_sofar.cli --config config.toml serve \
  --ems-config config.ems.toml
```

When `--ems-config` is omitted the service runs exactly as before with EMS
disabled and no EMS database created. Starting shadow mode consumes existing
cycle results only; it does not alter acquisition plans, intervals, transports,
gateway allowlists or production schema.

## 13. Research API and lightweight recording drawer

The former viewer `EMS research` utility workspace was removed in commit
`b06f806` and is not restored. `tests/test_ems_browser.py` retains the
removed-workspace contract. Phase 2 integrates only one lightweight
`Research recording` drawer into the existing Viewer:

* compact layout places it under the `Monitoring` navigation group; original
  layout exposes a compact utility button without adding a dashboard panel;
* header `REC` indicator with locally updated elapsed time appears only while
  recording is active (persistent across reload/reconnect; clicking opens the
  drawer), including in compact navigation;
* the drawer provides state (Inactive/Starting/Recording/Stopping/Failed plus
  explicit Unavailable/error handling), one concise permanently visible
  explanation that recording is software-only, transmits no physical commands
  and does not interrupt acquisition, independent configured ARI/Labor device
  selection, the five configured strategies with tooltips/expandable
  scientifically qualified explanations distinguishing observation,
  hypothetical strategies, simulated model outcomes and physical inverter
  behaviour, duration presets (default 60 min) plus custom bounded duration up
  to 24 h, Start/Stop/Refresh controls with duplicate-submission protection;
* inactive layout prioritizes recording configuration; active layout prioritizes
  live statistics and the Stop recording control above disabled configuration
  fields (readable but non-interactive);
* live statistics present timestamps/elapsed/remaining and logical generated
  frames/decisions/simulations separately from storage: total EMS database
  filesystem footprint (SQLite main + WAL + SHM), database footprint change
  from the recording-start baseline (includes WAL/checkpoint/page-reuse
  effects and is explicitly not exact session payload size), available
  filesystem capacity (same read-only `shutil.disk_usage` basis as storage
  overview), and logical generated record counts (logical payload bytes are
  not scanned or persisted);
* a collapsed previous-sessions history with identity, timestamps, duration,
  devices, status and available counts loads read-only on expansion. No
  deletion/archive action exists;
* manual startup mode remains inactive on reload and is never auto-restarted
  by the browser; existing Dark/Light/Instrument themes and desktop/narrow
  layouts use existing tokens and drawer conventions. Existing monitoring,
  measurement, physical control/authorization paths and six-hour measurement /
  24-hour EMS retention are unchanged; lifecycle transitions continue to use
  existing System Log events without continuous measurements.

Backend research history, replay and APIs remain available. Functions call only
the software-only local API above the existing auth/origin middleware:

Read-only GET routes (never start/stop recording or change device state):

* `/api/v1/ems/status` — EMS configuration/mode, limits/validation, active
  devices/strategies, research DB availability/counts, shadow runner status and
  independent `recording` lifecycle status.
* `/api/v1/ems/recording` — recording state (`recording`, `state`, selected
  devices/strategies, start/end/expires timestamps, duration, remaining time,
  frame/decision/simulation counts, measured storage footprint/delta, last
  session/transition/error, explicit failure categories).
* `/api/v1/ems/recording/sessions?limit=...` — read-only bounded stored
  research session history (newest first) used by the drawer's collapsed
  previous-sessions section; includes status/counts/devices/timestamps; no
  deletion/archive.
* `/api/v1/ems/devices/{id}/latest`, `/history`, `/annotations`,
  `/api/v1/ems/comparison`, `/api/v1/ems/events/{id}/analysis` — historical
  stored research evidence, available while recording is inactive (including
  when configured `recording_mode = "manual"`). Optional `strategy` selectors
  are validated against known/per-device configured strategies; history windows
  remain ≤7 days and exact (no resampling/interpolation). Compact history and
  cached metric/decision payload contracts remain unchanged for compatibility.

State-changing POST routes (existing Basic auth, Host and Origin protection;
GET returns 405 and never changes state):

* `POST /api/v1/ems/recording/start` — JSON object with optional `devices`
  (non-empty configured subset), `strategies` (configured strategy list or
  per-device map), and durable bounded `duration_s`/`duration_seconds`. Invalid
  selections/durations return explicit 400 failures; unavailable/disabled or
  already-active requests return explicit 409 failures. Success returns
  contract `ems_research_recording_v1` plus session/lifecycle status.
* `POST /api/v1/ems/recording/stop` — empty JSON object; idempotent when
  inactive (`changed: false`, `reason: "not_recording"`), otherwise blocks new
  evaluations, finalizes the active session and returns final counts,
  timestamps and storage delta.

These routes control research recording only. They never expose register
writes, transport acquisition, physical control authorization, inverter
settings, retention changes or gateway operations.

## 14. Emonio independent-source boundary

`EmonioRecordedAdapter` is a prepared boundary accepting recorded independent
Emonio measurements with timestamp, sampling interval, CT configuration, phase
mapping, sign conventions, measurement location, synchronization uncertainty
and data quality. It is synthetic/recorded-data testable and does not depend on
a running Emonio installation or modify the Emonio Viewer repository. Its
metadata is preserved alongside normalized measurements; synchronization with
SOFAR acquisition is never assumed simultaneous.

## 15. Deployment and communication boundaries

* Production monitoring remains the only telemetry acquisition path; the EMS
  never creates another acquisition worker, logger connection or gateway
  client.
* No viewer/EMS installation on Omarchy, no gateway allowlist change during
  normal shadow mode, no automatic production service restart and no competing
  backend process.
* Separate research database and private config/evidence stay outside Git;
  credentials/private endpoints/serials/databases are never returned by EMS API
  or committed.
* No physical Modbus writes, Passive Mode activation, inverter/battery/grid
  configuration changes, firmware updates, meter spoofing or protection changes
  are implemented or permitted in this phase.

## 16. Remaining limitations and future physical control

Shadow/replay results are hypothetical and depend on available historical
measurements: currently battery BMS power limits, fault indicators and energy
storage mode are often unavailable from persistent production evidence, so
decisions record unknown feasibility/limitations. Passive Mode dynamic
semantics (Gdes sign/accuracy/tracking, equal-bound interpretation, timeout
fallback, volatile/EEPROM behavior, phase/unbalanced behavior) remain
unverified physically. A future supervised physical-control phase requires the
separate safety architecture, explicit operator authorization, evidence
checklist and staged commissioning described in
[ems-architecture](ems-architecture.md); this phase deliberately stops before
that boundary.

`tests/test_ems_browser.py` covers the removed-workspace contract and retained
API compatibility. Recording lifecycle, active retention protection,
orphan/interrupted reconciliation, annotations/starvation avoidance, manual and
automatic startup, repeated/concurrent start/stop, duration expiry, failure
recovery, graceful shutdown, inactive historical access, independent retention,
control/acquisition invariance, no transport requests and storage/count status
are covered by focused synthetic `tests/test_ems_recording.py`, including
active-session expired-frame pruning with annotation overlap and bounded
automatic-mode continuous retention. Cross-process active recording/replay
protection, concurrent create/close/maintenance lock races, stale-lock cleanup
and crash recovery are covered by `tests/test_ems_cross_process.py`; the
compact recording drawer, active/inactive prioritization, storage-unit/
accounting presentation, header REC indicator, refresh/reconnect, expiry,
concurrent browser actions, unavailable/error states, compact/original
navigation, themes, responsive layout and screenshots are covered by
`tests/test_research_recording_browser.py`.
Backend compact payloads/incremental queries/index plans are covered by
`tests/test_ems_phase31.py`; Phase 4 control readiness, restricted command
preparation and simulation are covered by `tests/test_control_phase4.py` (no
physical transmissions); core/runtime regressions remain in
`tests/test_ems_core.py`, `tests/test_ems_runtime.py`.

## 17. Live Emonio feed, supervised proposals and configuration profiles (2026-12-21)

The EMS now includes two additional disabled-by-default modules; see
[control capabilities completion](control-capabilities-completion.md) for the
full contract and audit:

* `[ems.emonio]` (`emonio.py`) tails the newest `measurements.csv` from an
  existing Emonio Viewer recording as a read-only independent-source feed. It
  creates no socket/Modbus master or competing acquisition process and never
  merges Emonio values into SOFAR PCC measurements.
* `[ems.regulation]` (`regulation.py`) produces bounded advisory aggregate
  Passive Gdes/Blo/Bup proposals with Emonio freshness/discrepancy and mode
  blockers, deadband/rate limiting, and no physical write capability. Physical
  execution remains exclusively through the existing explicit authorization,
  preflight, gateway, readback and restoration control workflow.
* Control-configuration profiles (`control/profiles.py`, API routes
  `/api/v1/control/profiles`) capture observed/verified settings with integrity,
  compare profiles and emit advisory reproduction plans while unresolved or
  uncommissioned changes remain blocked.

Firmware-aware V120005/V112351 register and measurement interpretation is
attached to capabilities, control state and EMS measurement frames without
changing stored values, signs or write authority.


## 18. Live Emonio Viewer API source, Viewer visibility and advisory inspection

The Emonio live integration supports two read-only modes (disabled by default):

* `viewer_url = "http://127.0.0.1:8787"` + explicit `device_id`: HTTP GET-only
  reads from the already-running local ARI Emonio Viewer canonical API. The
  Viewer remains the sole Modbus/TCP owner; EMS opens no Emonio connection,
  never starts/stops Viewer recording and never sends Viewer commands.
  `GET /api/v1/emonio/live` and the compact `Independent Emonio P3` Viewer strip
  expose live values, freshness, phase alignment and provenance beside SOFAR.
* `recordings_dir`/`file_path`: existing read-only `measurements.csv` tail for
  offline or recorded Viewer data.

`GET /api/v1/ems/devices/{device_id}/supervised-regulation` returns
`ems_supervised_regulation_inspection_v1`: advisory evaluation from the
runtime-persistent `SupervisedRegulationService` (when `[ems.regulation]
enabled=true`, `proposal_only`), exact blockers, config, proposal/control-
proposal body when ready, bounded evaluation/transfer history, closed-loop
metadata, Emonio supervision state and latest stored evidence. The Inverter
Control panel's `EMS advisory proposals` section displays this inspection-only
view. A proposal or eligible saved-profile reproduction can be transferred
only through the explicit operator transfer endpoints into the existing guarded
control session's proposed values; no review, apply, restore or transmission
occurs automatically and physical execution remains exclusively through the
existing explicit authorization/preflight/gateway/readback/restoration control
workflow.

`GET /api/v1/emonio/history` returns bounded in-memory fresh independent Emonio
samples (`emonio_live_history_v1`) for the Electrical response chart. Only fresh
available samples are appended; stale/offline/unavailable updates change status
without fabricating points. The chart displays independent Emonio P/Q/U/I/S/PF
channels beside SOFAR measurements with explicit provenance and stale-source
warnings.


## 19. Supervised closed-loop preparation, guarded transfer and live Emonio chart integration (2026-12-21)

This increment makes the existing advisory workflow usable end-to-end while
keeping physical execution disabled unless the operator explicitly uses the
existing authorized Inverter Control workflow.

* **Persistent supervision:** `ems/supervisor.py` keeps one
  `SupervisedRegulationService` per runtime for continuous evaluation sequence,
  rate-limit state, bounded evaluation history (240) and transfer audit (64).
  `[ems.regulation].evaluation_interval_s` (`0.5..60`, default `2`) controls the
  background evaluation cadence. Evaluation never creates a transport, writes
  the inverter or calls review/apply/restore.
* **Guarded transfer:** advisory proposals (`POST /api/v1/ems/devices/{device_id}/
  supervised-regulation/transfer`) and eligible profile reproduction
  (`POST /api/v1/control/profiles/{profile_name}/reproduce/transfer?device_id=...`)
  copy values only into the existing guarded session `propose` step. They
  require an active session, reject blocked/identity-mismatched/unchanged
  profiles and never auto-review/apply. Gdes/Blo/Bup remain clamped to reviewed
  existing control bounds; unresolved PCC bias/feed-in modes 2/3/extended
  Passive/watchdog restrictions remain blocked.
* **Emonio live history/chart:** bounded in-memory fresh Emonio history
  (`GET /api/v1/emonio/history`, max 2 h window) feeds the Electrical response
  chart as an independent source selectable alongside SOFAR channels, with
  independent provenance in the sample inspector and explicit stale/unavailable
  warnings. Requested apply/restore events appear as distinct `requested`
  markers, never as verified parameter changes.
* **Validation:** offline/stale/connection-loss/rejected/restoration/interrupted
  session cases, blocked candidate preservation, and browser acceptance for
  transfer buttons, simultaneous charts, provenance and requested markers are
  covered by `tests/test_supervision_integration.py`,
  `tests/test_control_response_browser.py` and
  `tests/test_capability_completion_browser.py` plus the full regression and
  browser acceptance suites.
