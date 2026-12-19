# EMS research subsystem (shadow mode, replay and simulation)

Status: Phase 2 research foundation, branch
`research/external-energy-management`. Application version remains `0.9.2.1`,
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
| `config.py` | Strict separate TOML configuration loader/validator |
| `api.py` | GET-only `/api/v1/ems/*` routes for the research workspace |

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
* Normal shadow operation requires no gateway allowlist change and no
  additional clients connected to either inverter/logger.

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
preserved. The runtime prunes every 5 minutes and on startup. Latest production
knowledge and measurement integrity are untouched. Phase 3 measured live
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
* `[ems.limits]` is mandatory with positive `max_charge_w`, `max_discharge_w`,
  `max_grid_import_w`, `max_grid_export_w`; optional SOC/temperature bounds.
* `[ems.validation]` configures staleness/plausibility/tolerance/mandatory
  fields with finite validation rules.
* `[ems.devices.<id>]` selects enabled flag and non-empty unique strategy IDs;
  keys must match configured production device IDs.
* `[ems.strategies.<id>]` accepts only known strategy options; unknown/write
  options are rejected.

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

## 13. Research workspace and API

The viewer exposes a hidden-by-default `EMS research` utility button and
read-only drawer workspace only when `/api/v1/ems/status` reports enabled shadow
research. It uses the existing ARI theme tokens (dark/light/instrument) and
compact instrumentation layout. The workspace DOM is mounted once per open and
updated in place (stale-while-revalidate): periodic refreshes never clear or
replace sections, tables, controls or the persistent SVG chart, preserving last
valid data, scroll, focus, selected metric/strategy/range, chart zoom and chart
cursor. Initial loading or component-level status text are used only while a
component has no valid data; fetch failures retain the previous data and mark
that component stale/temporarily unavailable. Device switching cancels
in-flight device requests, advances a generation guard and clears the previous
device's data before showing the newly selected device, so delayed old-device
responses can never appear under a new device. Closing the drawer stops timers
and aborts in-flight requests; the backend shadow runner is independent of the
browser.

Component refresh policies (no overlapping same-resource request; skipped timer
ticks while a slow request is still in flight):

| Component | Interval |
|---|---:|
| Latest electrical measurements and shadow decisions (`/latest?compact=1`) | ~1 s |
| Research status / runner evidence (`/status`) | ~4 s |
| Historical chart frames (`/history?...&compact=1`, incremental `after_frame_id`) | ~5 s |
| ARI versus Labor descriptive comparison (`/comparison`) | ~20 s |
| Capability/static device metadata | on demand/device change |

Sections show:

* Research status: selected inverter, SOFAR operating/storage mode when
  available, execution mode, measurement validity, active strategies (readable
  names such as `Autonomous reference`, `Zero PCC`, `Charge only`, `Fixed
  battery power`, `Phase-aware analysis`), decision interval, concise UTC last
  decision timestamp with precise UTC/local tooltip and availability
  limitations;
* Electrical operating conditions, grouped by physical boundary: PCC active
  power L1/L2/L3 + aggregate and phase metrics, inverter AC terminals, storage/
  PV/DC actual measurements, normalized units/signs and explicit actual versus
  hypothetical separation;
* Strategy comparison: compact human-readable strategy table with hypothetical
  Gdes/Blo/Bup targets, readable validity/constraint/feasibility states
  (`Limited validity`, `Analysis only`, `Not applicable`, `Feasibility
  unknown`), simulated acceptance explicitly labelled `Simulated accepted` and
  documented as synthetic only (not physical inverter acceptance or
  authorization), with long reasons/limitations in expandable details;
* Control readiness (read-only): persistent Phase 4 section showing `Physical
  control locked`, overall technical readiness, operating mode/state, BMS
  permissions/dynamic limits, fault/BMS alarm status, freshness, ownership,
  verified capabilities, watchdog/restoration status and blockers via GET-only
  readiness endpoint; no control buttons or physical write path (see
  [physical-control-readiness](physical-control-readiness.md));
* Historical analysis: metric/range/strategy selectors and persistent SVG trend
  visualization for PCC phases/total, actual battery power + proposed bounds/
  Gdes, proposed Gdes, phase cancellation and DC bus voltage, with exact stored
  points, preserved gaps, no interpolation/resampling, omitted dense point
  markers, incremental updates, wheel zoom/double-click reset and a cursor
  tooltip whose state survives refreshes. Existing SVG nodes and path `d`
  attributes are updated in place. When a series is dense, rendering uses a
  labelled display-only per-bucket min/max envelope that preserves global/
  bucket extrema and gap breaks; stored points and API data are never altered
  or averaged. The `strategy` API selector is validated against known and
  per-device configured strategies; unknown/unconfigured values return 400 and
  responses report `selected_strategy` plus `available_strategies`;
* ARI versus Labor descriptive comparison table with overlap/limitations,
  readable statuses and consistent normalized signs/units.

The workspace has a prominent `Shadow mode — no physical control` badge, no
physical control buttons/sliders and no write endpoints. GET-only routes:
`/api/v1/ems/status`, `/api/v1/ems/devices/{id}/latest`, `/history`,
`/annotations`, `/api/v1/ems/comparison`, `/api/v1/ems/events/{id}/analysis`.
POST/PUT are not registered (405). For bounded workspace traffic:

* `/latest?compact=1` omits bulk `input_measurements`/diagnostic decision
  payloads and returns only the frame fields and display/decision contract used
  by the workspace; default `/latest` remains the full compatibility contract.
* `/history?...&compact=1` returns `ems_history_compact_v1` frame/decision
  chart points with exact metrics/targets, `after_frame_id` incremental
  cursor, `limit_reached`/`last_frame_id`; default `/history` remains the full
  compatibility contract. Decoded compact metric records are cached in process
  memory by database path, frame identity/timestamp and noise threshold so
  5 s history refreshes avoid repeatedly z85-decompressing every stored frame.
* Comparison report aggregation reuses the same immutable frame-metric cache
  and compact decision records; no production database migration or research
  schema change is introduced.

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

Browser verification is covered by `tests/test_ems_browser.py` (synthetic
workspace screenshot outside Git at
`/tmp/opencode/ems-workspace-synthetic.png`), including continuous-refresh DOM
mutation observation, delayed/out-of-order requests, temporary API failures
with last-valid retention, device switching, range changes during refresh,
zoom/cursor/selection/scroll stability, repeated close/reopen/timer cleanup and
all three themes. Backend compact payloads/incremental queries/index plans are
covered by `tests/test_ems_phase31.py`; Phase 4 control readiness, restricted
command preparation and simulation are covered by `tests/test_control_phase4.py`
(no physical transmissions); core/runtime regressions remain in
`tests/test_ems_core.py`, `tests/test_ems_runtime.py`.
