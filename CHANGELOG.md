# Changelog

## 0.11.0 — RAM-first shared acquisition, portable installation and stable release
- Establish the stable `v0.11.0` release containing the validated RAM-first
  architecture developed after v0.10.0: Omarchy local acquisition owner,
  authenticated `shared_snapshot` monitor transport, bounded 15-minute RAM
  ring, continuous RAM energy integration, compact minute/hour/day summaries,
  change-based events, explicit bounded research/diagnostics sessions,
  shadow EMS controller and Viewer EMS Controller proxy/panel, ownership
  handover and autonomous gateway command-ownership safeguards. Application
  version is 0.11.0; database schema remains **v9** without destructive
  migration.
- Fix fresh-machine installation and configuration portability permanently:
  `./install-sofar-monitor.sh` and `./update-sofar-monitor.sh --install`
  initialize missing private configs (including a configured missing
  `config.ems.toml`) from sanitized examples owner-only without ever
  overwriting existing files; `start`/`restart`/`update` initialize only
  missing defaults and run dependency/configuration/token/TLS preflight before
  starting services with actionable remediation. Missing `config.ems.toml`
  no longer fails startup after safe initialization.
- Support portable user-relative paths (`~`, `$HOME`/`${HOME}`) and
  config-file-relative paths across monitor devices/catalogues/databases,
  EMS, gateway, local acquisition, EMS controller and Viewer-proxy configs;
  replace machine-specific `/home/...` examples/templates with portable paths
  and add `config.viewer.example.toml`.
- Add the Viewer-only installation procedure with secure owner-only token
  provisioning (`provision-token`, `--stdin`, CSPRNG generation, no overwrite
  without `--replace`, never prints values), hardened authenticated loopback
  SSH tunnel setup (`setup-tunnel`/`install --viewer-only --ssh-host ...`,
  new `ari-sofar-snapshot-tunnel.service.example`), and documentation for
  fresh installation and migration from another workstation.
- Preserve read-only FC03 acquisition boundaries, physical-control
  authorization/preflight/readback/restoration/audit safeguards, legacy
  evidence and rollback checkpoints, existing gateway/Omarchy/Labor behavior,
  and all prior release history.

## 0.10.0 — Research consolidation, independent physical control and release hardening
- Consolidates the complete `main..research/external-energy-management`
  difference since v0.9.2.1 (207 commits), including the external EMS and
  Passive Mode research foundation, the intermediate v0.9.2.2–v0.9.2.5 releases
  recorded below, and the Phase 2A–2E reliability, performance and source
  organization work. Application version is 0.10.0; database schema remains
  **v9** with additive indexes only and no automatic migration.
- Add the disabled-by-default, transport-free external EMS research foundation:
  separate reviewed read-only EMS/Passive catalogue and diagnostic tool,
  normalized measurement/validation layer, deterministic shadow, replay and
  simulation engine, separate schema-v1 research database with retention and
  cross-process session protection, offline adaptive/Peak-Shaving models and
  version-controlled research tools, models, methodology and evidence notes.
  It cannot activate Passive Mode, write Modbus registers or change inverter,
  battery, grid or gateway configuration.
- Implement the independently authorized physical-control workflow: Phase 4
  readiness and restricted simulation infrastructure, guarded FC16/FC06 bench
  primitives, an isolated restricted command gateway with exact reviewed rules
  and owner-only write tokens, software commissioning baseline and
  device-specific firmware profiles for ARI `V120005`/`01.36` and Labor
  `V112351`/`01.08`. Physical commands require explicit per-device enablement,
  commissioning scope, workstation authorization templates, fresh preflight,
  acquisition pause/drain, immediate FC03 readback, no automatic retry,
  restoration obligations, recovery/reconciliation and hash-chained audit.
- Add restricted reviewed control families: Remote on/off `0x1104/1`,
  Self-use/Passive mode `0x1110/1`, Passive scheduling `0x1187/6` and withheld
  extended scope, AC power regulation `0x1105/5` (Q, PF, output/input limits),
  feed-in limitation `0x1023/2`, and gated Peak Shaving mode 4 / `0x1130/4`
  threshold support with evidence-safe restoration. Unbalanced Support
  `0x1038/1` remains retained but not commissioned; Passive watchdog, PCC bias
  and unresolved per-phase/future mechanisms remain read-only or unavailable.
  Add read-only TOU/timed Peak Shaving diagnostics, signed AC LOAD/EPS
  monitoring, live reactive/LOAD observations and higher-priority remote power
  register exposure.
- Replace the experimental control fragments with a dedicated, device-independent
  Inverter Control workspace integrated into the unified electrical instrument:
  per-device ARI/Labor operator access, explicit mode/Passive schedule, AC
  regulation, feed-in, remote on/off, Peak Shaving, snapshots, restoration,
  owner-only authorization dialog, command progress/timing, live status,
  command-budget/permission/restoration states, compact operator toolbar and
  authoritative refusal/blocker details. Experimental charging presets
  introduced during research were removed after field evaluation to retain a
  lean manual workflow.
- Add the ARI Electrical Visualization Standard across Dark, Light and
  Instrument themes with shared electrical/channel tokens, boundary-specific
  active-power direction presentation, qualification indicators, independent
  Electrical Response samples/step-trace/trend layers, history reset-zoom,
  permanent compact navigation, Activity Log, persistent bounded System Log,
  storage overview, Viewer exports with local-time correctness and atomic CSV
  failure handling, plus graceful monitor shutdown with active WebSocket
  clients and a version-consistent application lifecycle/deployment manager.
- Add hardened CHINT passive evidence handling: history pagination/comparison
  pairing fixes, separate meter database boundaries and synchronized
  comparison diagnostics; add graceful concurrent shutdown, cross-process EMS
  storage/session accounting and read-only EMS history/inspection APIs while
  removing the temporary Viewer recording workspace and live Emonio
  integration to preserve standalone SOFAR operation.
- Phase 2A–2C safety and reliability: make recovery capture persistence durable
  and explicit, derive and freshly verify all restoration obligations,
  revalidate authorization and reserve at the dispatch boundary, isolate
  per-device locks and control API workers, coordinate safe shutdown with
  in-flight dispatches, require device/session/review binding for apply, track
  WebSocket freshness per device, reject stale device-switch responses across
  panels and verify index restart, cache invalidation, export bounds and audit
  contention.
- Phase 2D performance and query bounds: bound observed-event reads, filters,
  counts, pagination and exports in Activity/System Log; apply the Internal
  comparison filter by category; delete retained System Log events in bounded
  batches; index and prune metadata/diagnostic lookups; use chronological
  history cursors with bounded incremental catch-up; reduce duplicate requests
  and suspend hidden-tab work; cache bounded derived evidence; serialize
  hash-chain audit writes across store connections. Record reproducible
  before/after benchmark artifacts in `benchmarks/phase2d/`.
- Phase 2E source organization and maintainability: extract parameter evidence
  catalogues (`control/parameter_specs.py`), read-only storage overview helpers
  (`control/storage_overview.py`, `control/storage_support.py`) and pure
  research policy/metric calculations (`control/research_policy.py`);
  centralize reviewed production identifiers in `device_ids.py`; remove the
  duplicate raw-hex/audit path and unused imports; correct obsolete interactive
  documentation; reconcile the read-only acquisition versus authorized
  physical-control boundary in current documentation while qualifying
  historical phase records; add the additive schema-v9 index-upgrade benchmark,
  artifacts and regression coverage in `benchmarks/phase2e/`.
- Packaging and installation: include tracked register catalogues, example
  configurations and gateway service example in built wheels under the
  `share/ari-sofar-monitor` data root, keep frontend assets in the package, and
  resolve relative `registers/` assets from the installed share directory only
  as a fallback when absent beside the configuration file. The repository and
  editable-install workflow is unchanged.
- Preserve existing read-only acquisition defaults (FC03-only), legacy
  configuration compatibility, evidence/causality/provenance rules, schema-v9
  migration/backup/restore contracts, all historical release records and
  research evidence. SOLARMAN v5 remains read-only; there is no generic
  register writer, unrestricted gateway endpoint or automatic physical-command
  retry. Physical control remains disabled unless every authorization,
  commissioning, gateway, preflight, binding and restoration gate is satisfied.

## 0.9.2.5 — Compact operator toolbar corrective revision
- Replace the oversized v0.9.2.4 Inverter Control header with a compact
  three-row operator toolbar (~80–105 px at 960 px and desktop widths under
  normal conditions): row 1 inverter/device/verified mode/actions/Close; row 2
  current session, remaining time, experimental availability, restoration
  reserve and permission restriction; row 3 readiness, restoration obligation
  and latest command result. Natural wrapping is retained on smaller screens.
- Omit command-budget fields when no session is active; remove duplicate labels,
  duplicate restoration messages, oversized status containers and unnecessary
  borders.
- Move exact technical details into a compact floating formatted popover
  (state, authorization, command budget, permissions, latest command/blockers
  and restoration) that never expands the header grid or renders raw backend
  JSON.
- Fix the overlapping Operating mode verified/note/description layout seen in
  the deployed Viewer by assigning the application-note row its own grid area.
- Preserve all authoritative backend command-budget, permission, authorization,
  restoration-state and safety functionality from v0.9.2.4; no physical
  command, register allowlist, safety threshold, restoration protection,
  gateway configuration or production command limit is changed. Database schema
  remains v9.
- Add focused synthetic browser checks for toolbar geometry/no overlap at
  960/1920 px, restoration-only behavior, omitted inactive budget fields,
  formatted non-expanding popover and the Operating mode overlap; capture
  focused 960/1920 Instrument-theme screenshots outside Git.

## 0.9.2.4 — Operator status and command bar
- Redesign the Inverter Control header into a compact operator status and
  command bar with distinct selected-inverter/verified-mode, authorization and
  expiry, active-session and remaining-time, readiness, effective permission,
  command-budget, restoration and latest-command/duration areas; keep both
  original and compact layouts responsive across widths and all three themes.
- Add additive backend-authoritative `command_budget`, `command_permission`,
  `latest_command` and `operator_status` payloads to `manual_research`:
  explicitly separate total authorized, consumed, experimental-available,
  restoration-reserved and remaining capacity; classify contextual states
  (locked, authorized inactive, active available, temporarily blocked,
  restoration only/required/in progress/verified and failed/uncertain) while
  retaining exact technical/blocker evidence in expandable Details, Advanced
  diagnostics and audit logs.
- Prominently display **Restoration only** with the actual number of
  experimental commands available when the remaining budget is reserved for
  restoration; disable experimental Apply controls for definitive backend
  restrictions while never blocking authorized restoration and preserving
  mandatory backend preflight checks.
- Add focused synthetic backend/browser acceptance in
  `tests/test_control_operator_header.py` covering restoration-budget
  exhaustion, authoritative readback/duration, command/restoration progress,
  uncertain outcomes, active-blocked time reserve, session expiry/restoration,
  themes, original/compact layouts and 420/760/960/1440/1920 px widths.
- Document the operator header, budget split, budget configuration/consumption/
  restoration-reserve analysis and recommendations in
  `docs/interactive-physical-control.md` §32; vocabulary/wording kept concise
  for operators while exact implementation identifiers remain in details/audit.
- Database schema remains v9; no migration, physical command encoding,
  register allowlist, electrical safety threshold, authorization scope,
  restoration guarantee, gateway configuration, acquisition behavior or
  production command limit is changed by v0.9.2.4.

## 0.9.2.3 — ARI Electrical Visualization Standard
- Adopt the ARI Emonio Viewer v0.4.33 electrical, channel and alias tokens for
  Dark, Light and Instrument themes while retaining SOFAR-specific
  independently implemented panels, drawers and compatibility aliases.
- Implement shared boundary-specific active-power direction presentation:
  inverter AC positive red / negative green; battery charging green /
  discharging red; PV positive red; reactive Q amber for both signs; Grid PCC
  and AC LOAD/EPS neutral because local direction is unvalidated. Native
  decoded signs, values, calculations and stored raw evidence are unchanged.
- Distinguish nonzero unvalidated PCC and AC LOAD/EPS active power from
  confirmed zero using the existing subtle `†` qualification indicator and
  accessible tooltip in live tables, keys, phase sums, quadrant readouts,
  history inspection and response sample inspection; confirmed zero remains
  neutral without direction qualification. Update indicator legend/help text.
- Keep animated active-power bars, trails and peak-hold timing intact while
  snapping settled geometry to exact zero, hiding zero-geometry peak markers,
  and rendering resting zero bars/ticks in the neutral active-zero token.
- Make Electrical Response Samples, Step trace and Trend selections render
  independently in the shared chart (`showSamples`/`showTrace`), preserving
  preference persistence and Trend decluttering of Step trace with the
  operator still able to re-enable both.
- Add phase/channel marker shapes and legends, scientific plot tokens,
  direction/qualification browser acceptance coverage and authoritative
  documentation in `docs/electrical-visualization.md`; document the
  pre-existing 1665 px header overlap separately in
  `docs/header-overlap-1665.md` without mixing it into this release.
- Database schema remains v9; no migration, evidence rewrite, backend
  acquisition/control behavior change, physical command or configuration
  change is introduced by v0.9.2.3.

## 0.9.2.2 — Control latency, live command progress and operational research logging
- Optimize control API and System Log delivery by moving live audit projection
  off the request path into one bounded coalescing worker per runtime, skipped
  when no System Log subscribers exist; keep durable hash-chained audit writes
  authoritative and allow reconnect catch-up from persisted history.
- Add control-command execution timing and live backend-driven progress over
  the existing read-only measurement WebSocket: monotonic server elapsed time,
  browser-side 0.1 s local timer, per-operation IDs, stale-event rejection,
  restore step counts, distinct verified/refused/failed/uncertain outcomes,
  combined gateway transmission/acknowledgement/readback stage and a five
  second longer-than-usual indication.
- Record per-attempt preflight timing and freshness detail (measurement source,
  observation time/IDs, age at attempt and frame reference, control threshold,
  frame/evidence/validation split, and bounded diagnostic block observations)
  in existing physical/control audit timing fields; surface execution duration
  and expanded technical timing in Activity and System Log.
- Avoid repeating reviewed diagnostic plans on a preflight retry when every
  remaining blocker is solely essential electrical/optional telemetry freshness;
  retain full diagnostic plans for diagnostic-derived or non-freshness blockers
  without relaxing freshness thresholds, required measurements or authorization.
- Optimize latest internal-mask evidence lookup to use the named-block index
  instead of scanning newer successful electrical blocks; keep schema v9 and
  all stored evidence compatible.
- Fix session state wording to `Active · N min remaining` derived from existing
  session remaining time, without changing session logic.
- Add persistent read-only Activity Log and bounded real-time System Log
  (6-hour retention, 50 MiB budget) with filters, exports, storage overview,
  compact Viewer navigation, activity/system-log search and details.
- Add operator-controlled EMS research recording lifecycle and Viewer Research
  drawer with cross-process session protection, manual recording inactive by
  default, bounded recording history and storage accounting; include EMS
  research storage in overview reporting.
- Improve operational robustness: graceful monitor shutdown with active
  WebSocket clients, accurate storage accounting, recent control-audit event
  ordering, Viewer CSV local-time export fixes, and history layout cleanup.
- Database schema remains v9; no migration or evidence rewrite is introduced by
  v0.9.2.2. Focused control freshness/retry, live progress, System Log
  coalescing/reconnect/shutdown, persisted-evidence query-plan and version/UI
  checks pass without physical commands or production configuration changes.

## 0.9.2.1 — Native Modbus RTU, flexible interfaces and remote RS485 gateway
- Add native read-only Modbus RTU transport (`ari_sofar.transport.modbus_rtu`)
  and authenticated `remote_rtu` transport through the existing transport
  registry alongside `solarman_v5`; application version is 0.9.2.1 and
  database schema remains v9 with no schema change. `modbus_tcp` and raw serial
  forwarders remain explicitly unsupported.
- Implement FC03-only request/response framing with CRC-16 Modbus, strict
  address/slave/quantity/length/CRC/exception validation, preserved unsigned
  original register words and preserved available raw response bytes on failure;
  golden transaction `01 03 04 04 00 01 C4 FB` -> `01 03 02 00 02 39 85`.
- Add pyserial 3.5 as optional `[rtu]` extra with lazy import and actionable
  missing-dependency error; base/SOLARMAN application paths work without
  requiring pyserial and no new mandatory runtime dependency is added.
- Extend device configuration with static RTU validation (absolute serial path,
  slave 1–247, framing, positive finite timeout, minimum 20 ms gap, no flow
  control, explicit SOLARMAN-only field handling) without opening hardware during
  validation; disabled RTU devices need no adapter. Support mixed
  SOLARMAN/RTU configurations and reject duplicate canonical serial channels.
- Enforce host-observed monotonic inter-request spacing (configured >=20 ms or
  3.5-character RTU frame separation) at the transport/channel boundary for
  essential/optional/metadata/diagnostics/CLI requests; add bounded write, flush,
  receive and shutdown operations, quarantine failed/ambiguous sessions,
  preserve/reject pending late bytes without silent flush, enforce conservative
  recovery timing, and never retry automatically.
- Integrate canonical-path in-process/cross-process serial ownership (`flock`
  plus pyserial `exclusive=True`, which uses advisory flock on the serial fd;
  explicit Linux `TIOCEXCL` best-effort is also applied and tested) with
  worker/service serialization,
  reconnect by persistent path, capability-mask invalidation after reconnect,
  cancellation and idempotent disconnect; map serial errors to distinct existing
  taxonomy extensions.
- Add additive transport-specific API/UI metadata (`transport_parameters`,
  `transport_provenance` current-configuration-only scope, RTU serial parameters
  and timing) while preserving SOLARMAN metadata and all themes. Document schema
  v9 per-sample transport provenance limitation and additive v10 proposal for
  separate owner review in `docs/modbus-rtu.md`.
- Add flexible per-inverter communication interfaces (`[[devices.interfaces]]`):
  multiple configured alternatives with stable interface IDs, explicit
  `active_interface` (or `"none"`), legacy flat configuration synthesis and
  compatibility, transport-specific static validation without hardware/network
  access, inactive alternatives `Not selected — not polled`, no automatic
  fallback/simultaneous polling/duplicate workers, and configuration-selection +
  controlled-service-restart interface changes (runtime switching deferred).
- Add dedicated lightweight ARI RS485 gateway (`ari_sofar.gateway`,
  `ari-sofar-gateway` entry point, optional `[gateway]` pyserial extra) reusing
  `ModbusRtuTransport` directly; gateway has no viewer/SQLite/acquisition/
  decoder/calculation imports, enforces strict FC03 request allowlists, no
  broadcasts/writes/scans, bounded request/concurrency/rate limits, bounded
  request-ID duplicate suppression, explicit failure/raw-evidence envelopes,
  loopback HTTP/SSH-tunnel or private-LAN HTTPS with certificate verification and
  owner-only Bearer token, structured redacted logs, systemd example and graceful
  serial-ownership release.
- Add `remote_rtu` client (no pyserial dependency) validating complete
  protocol/request/session/channel/slave/address/quantity/raw-word envelopes,
  preserving raw failure evidence, separating network RTT/timeouts from
  gateway-reported serial timing/errors, deriving the 4.0 s default network
  deadline from the bounded worst-case gateway path, and never retrying
  automatically.
- Add reviewed fixed-bundle inverter identity verification (`identity_policy`
  provisional/strict; configured or stored expected serial reference): known
  mismatch or strict unverified blocks measurement persistence
  (`identity_mismatch`/`identity_unverified`), unavailable verification is
  explicit provisional, and historical rows are preserved.
- Add Communication interfaces viewer information (existing Device details
  Overview/Diagnostics cards, themes preserved) with selected/inactive status,
  transport-specific parameters, gateway/serial timing and failure distinction,
  credentials/logger serial withholding, no runtime switch control, and explicit
  current-configuration-only/historical schema-v9 provenance limitation.
- Treat legacy inverter identity placeholders `"Not verified"` and
  `"Not configured"` as unavailable identity references rather than expected
  serials, preserving genuine mismatch protection and legacy Labor acquisition.
- Offline verification: **737 passed, 6 skipped, 0 failed** (browser acceptance
  **180 passed, 6 skipped**; 42 new tests over the 695/179 baseline) including
  fake serial, pseudo-terminal, ownership, flexible configuration, identity,
  protocol/security/TLS/allowlist/duplicate/timeout tests, actual gateway+client
  end-to-end simulated service/viewer equivalence across all three transports,
  performance/resource checks; no physical serial, inverter, RS485, SOLARMAN or
  production database/config/service operation occurred. Installed-wheel checks
  verified base package dependency isolation, `[rtu]` extra, `[gateway]` extra
  (pyserial only above base aiohttp, no pysolarmanv5), gateway entry point and
  gateway/remote client pseudo-terminal operation outside the source checkout.
  Physical acceptance on the remote RS485 host/main workstation and production
  deployment remain separately authorized.

## 0.9.2 — Database Performance and Architectural Hardening
- Add five measured additive schema-v9 indexes only (no evidence row rewrite):
  `measurements_latest`, `blocks_calculated_series`,
  `blocks_device_block_desc`, `cycles_started_at`,
  `auxiliary_blocks_snapshot`; bounded indexed query plans remove
  full-history scans for latest state/energy definitions, diagnostics,
  calculated history, retention counts and auxiliary snapshot blocks.
- Serialize Store initialization/migration with local thread + POSIX file
  ownership, re-read schema version after ownership and inside `BEGIN
  IMMEDIATE` migration transactions, roll back failed migrations to usable
  schema v8, refuse newer schema versions, and verify before/after evidence
  hashes, foreign keys, integrity and idempotent reopening.
- Add `ari-sofar backup` (SQLite online backup API, explicit new destination,
  private permissions, metadata/verification, atomic no-overwrite/cleanup),
  `ari-sofar check-db` (quick/full integrity, schema/index and FK checks) and
  `ari-sofar restore` (verified backup to a new destination only); document
  sidecars, verification costs, offline rollback and production prerequisites.
- Batch essentials acquisition persistence from 11 commits / 79 statements to
  3 commits / 75 statements while preserving raw-before-decode durability:
  cycle + raw response batch commits before decoding; decode outcomes/decoded
  rows commit with per-block savepoints; completion commits separately.
  SQLite WAL, foreign-key enforcement and default synchronous durability are
  unchanged. Physical SSD median essentials write latency improved
  ~10.65→6.25 ms; tmpfs index-maintenance cost is documented.
- Add calculated-history block/time bounded reconstruction, catalogue-aware
  stored block/source identity reconstruction with conservative withholding,
  storage of per-sample capability qualification in historical `/energy`
  (mask-unsupported samples excluded and coverage broken explicitly), and
  compact opt-in calculated/live response contracts retaining exact sample
  identity/qualification/provenance references while full evidence and exports
  remain available.
- Add backend-authoritative counter series interpretation and frontend
  rendering (`daily_reset_boundary`, `observed_increment_semantics_unverified`,
  `reset_or_rollover_unresolved`, `gap`, `invalid_observation`); UTC acquisition
  dates are an explicit comparison basis, not confirmed physical inverter-local
  reset boundaries, and the inverter reset timezone remains unresolved.
- Preserve the frontend vector angle as explicitly display-only geometry
  (`display_only: true`, `display_only_not_calculation_eligible`), absent from
  backend derived/calculated exports; no signed reactive-power direction or
  physical voltage-current angle interpretation was added and out-of-range
  calculated PF `|PF|>1` remains preserved/unclamped rather than a validated
  conventional PF.
- Extract pure derivation/PCC domain (`ari_sofar.derived`), stored-row/state
  interpretation (`ari_sofar.evidence`) and centralized capability authority
  (`ari_sofar.capability`); remove the `cli`↔`web.application` import cycle via
  neutral `ari_sofar.runtime`; decouple export from web queries.
- Add centralized transport factory/registry (`solarman_v5` only; RTU/TCP
  remain explicit unsupported errors with no serial implementation), verified
  error taxonomy, narrowed confirmed-connection-lost short-circuit with
  failed-block evidence, safe teardown disconnect, structured redacted logging,
  and boundary type annotations.
- Reduce nominal live history refresh to ≤4 s using incremental tails
  (measured 4.000 s minimum interval, zero full-window refresh queries, zero
  physical device requests); preserve pause/resume, pinned samples, focus mode,
  device switching and export 24 h/4-concurrent/backpressure/cancellation
  protections.
- Final verification: **617 passed, 6 skipped, 0 failed** (browser acceptance
  **178 passed, 6 skipped**, 33 new targeted cases); no new mandatory runtime
  dependencies. Benchmark evidence and methodology (1M uses reduced density,
  RAM-backed tmpfs and only three repeated observations) are in
  `docs/v0.9.2-benchmark-methodology.md` and `benchmarks/v0.9.2/`.
- Accepted deferrals: F-PERF-04 inherent aggregate cycle counts remain
  index-range scans without stale caches; F-ARCH-04 external static type checker
  deferred; F-ACQ-04 persisted clock-jump diagnostics deferred. Production
  database migration/deployment is NOT part of this GitHub publication and
  requires separate operator authorization; schema v9 migration duration/storage
  depend on the actual database/disk/WAL behavior.

## 0.9.1 — Verified Quality and Reliability Improvements
- Resolve configuration-owned relative paths (`database`, `catalogue`,
  `meter_database`, `meter_registry` and per-device metadata/diagnostics
  catalogues) against the config file directory, preserve absolute/explicit
  overrides, and diagnose legacy working-directory database conflicts without
  moving or deleting evidence.
- Validate device configuration conservatively at load time: supported
  transport identifiers, strict booleans/integers/finite numbers and clear
  per-device field errors while isolated invalid devices are skipped.
- Centralize AC capability/diagnostic annotation on each measurement's own
  stored response block across `latest`, `cycles`, `samples`, `history`,
  `history/series`, derived/calculated sources and calculated exports; missing
  or invalid mask words produce `capability_status: "unknown"`.
- Bound HTTP export to 24 hours, validate ranges before database work, support
  lightweight `HEAD` validation, stream through a producer thread with a
  bounded queue/backpressure, own the read-only SQLite connection in that
  thread, clean up on client disconnect, and cap concurrent HTTP exports at
  four per process (429 for excess). CLI export remains unrestricted and
  serialization remains byte-compatible.
- Fix Raw Internal filtering (`state`, `internal_mask`, `dc_bus_voltage`),
  stale hidden Raw content/loading/cache invalidation on device switch, and
  meter registry `notes` mapping.
- Clarify browser controls and statuses: separate **Pause acquisition/Resume
  acquisition** from **Pause chart/Resume chart**, disable redundant **Return
  to live**, preserve pinned selection when resuming the chart, stop polling
  when no acquisition worker is running, remove duplicate initial
  extended-diagnostics requests, add Copy/Earlier disabled states and feedback,
  validate export form inline with server/network feedback, close obstructing
  drawers for internal-history navigation, and clarify status/quality
  terminology. Live chart follow is explicitly labelled as refreshing at most
  every 10 s.
- Document the intentional zero-RMS `non_active_power_var` contract without
  changing calculations, signs, units, phase identities, provenance,
  historical causality, energy integration, acquisition cadence, schema v8 or
  register catalogues.
- Add 28 regression tests (18 backend, 10 browser) including three-theme and
  five-viewport coverage; final verification: 584 passed, 6 skipped, 0 failed
  (browser subset 176 passed, 6 skipped, 0 failed). Quantitative export
  benchmark, configuration-upgrade compatibility and documented limitations
  are in [v0.9.1 quality and reliability](docs/v0.9.1-quality-reliability.md).
  No new mandatory runtime dependencies.

## 0.9.0 — ARI Emonio Viewer theme system
- Transfer the complete ARI Emonio Viewer v0.4.32 (testing) theme system:
  Dark, Light and Instrument themes with exact reference token values for
  surfaces, borders, text, semantic states, plots, phases, tones, trace/density
  and panel aliases in `css/base.css`.
- Add the half-filled-circle theme toggle in the status header. It cycles
  Dark → Light → Instrument with the reference accessible label/tooltip
  experience and immediate updates without reload.
- Persist the selected theme locally under `ari-sofar-viewer-theme`; restore it
  on reopen and fall back to Dark for missing, corrupt, invalid or unavailable
  storage.
- Prevent theme flashing with the synchronous external
  `/static/js/theme-init.js` loaded before stylesheets; no inline script is
  introduced, preserving the existing CSP.
- Keep SOFAR's established electrical colour authorities in every theme:
  quantity identity, active-power arithmetic sign, phase/channel identity and
  operational status. Instrument preserves the accepted palette; Dark and Light
  provide reference-matched equivalents with contrast checks. No SOFAR
  component uses the reference `--phase-a/b/c/t` tokens; no pink phase
  presentation is introduced.
- Resolve inline SVG history/quadrant colours from the active tokens and redraw
  immediately on theme change; shell, drawers, tooltips, diagnostics, raw
  tables, buttons, measurement bars and charts inherit active CSS variables.
- Consolidate overlay shadows and warning-soft backgrounds into tokens; remove
  conflicting hardcoded presentation colours.
- Presentation only: no change to acquisition, SOLARMAN/Modbus communication,
  calculations, sign conventions, measurement interpretation, configuration,
  historical acquisition, polling, diagnostics, schema or physical requests.
- Add theme browser acceptance for exact reference palettes, availability,
  cycling, persistence, no-flash initialization, component adaptation, contrast
  and responsive layouts. Existing Instrument visual baselines explicitly
  select Instrument. See [theme system](docs/v0.9.0-theme-system.md).

## 0.8.3.1 — PCC reconstruction availability correction
- Correct the experimental PCC phase reconstruction gate. v0.8.3 required
  `inverter_operating_state` in the same recorded cycle as the AC block, which
  rejected cycles where separately scheduled adaptive state acquisition was
  deferred despite a recent valid grid-connected observation. Reconstruction
  now evaluates the most recent valid operating-state observation at or before
  the relevant measurement cycle within the explicit 60 s research freshness
  bound (`PCC_OPERATING_STATE_MAX_AGE_SECONDS`).
- Preserve historical causality: each historical cycle uses only state evidence
  available at or before its own completion boundary; later/live state is never
  substituted backwards. Known incompatible states (including EPS/off-grid),
  unsupported/diagnostic/invalid state, mistimed state and stale state older
  than 60 s withhold.
- Preserve all v0.8.3 formulas, qualification symbols, unknown reactive-power
  direction, direct reported PCC voltage precedence, energy eligibility,
  retention, acquisition plans/cadence and schema v8. Calculation version is
  `ari-sofar-calculations/0.8.3.1`; no device-specific exception is added.
- Extend topology provenance with state source measurement/block/cycle IDs,
  exact observation timestamp, `state_relation` (`same_cycle` or
  `prior_observation`), `state_age_seconds` and `max_state_age_seconds`.
- Expose actual withholding reasons for unavailable reconstructed PCC channels
  as structured `withheld_reason`/`withheld_category`/`withheld_detail`,
  missing/unsupported/invalid source lists and topology applicability, shown in
  live tooltips and technical disclosures. Categories distinguish missing
  inputs, unsupported/invalid/mismatched sources, topology restrictions and
  stale state; unavailable values keep ordinary `—` presentation with no
  dominant warnings or orange diagnostic bars.
- Verify both installation profiles, continuous reconstruction between valid
  state observations, stale/incompatible/future-state withholding, historical
  provenance, live tables, Measurement History, Focus Mode, sample inspector
  and calculated exports.


## 0.8.3 — Experimental electrical quantity reconstruction
- Add additive backend-calculation layers for an explicitly experimental
  sinusoidal reactive-power magnitude on inverter phases:
  `|Q|_est ≈ √(S² − P²)` in var (`inverter_estimated_reactive_power_l1/l2/l3`,
  plus separately diagnostic `inverter_diagnostic_estimated_reactive_power_*`).
  N remains the non-active magnitude in VA and signed reactive power/direction
  is never inferred. All new estimate metadata carries `*≈` presentation and
  `*†≈` when a source qualification is inherited.
- Add an experimental PCC phase-voltage estimate `U_PCC,Lx_est ≈ U_INV,Lx`
  (`pcc_voltage_estimated_l1/l2/l3`, symbol `≈` only) requiring same-cycle,
  same-device stored `inverter_operating_state = 2` (documented grid-connected)
  plus same-block AC phase evidence. Unknown/EPS/off-grid/mismatched state or
  block timestamps withhold the estimate. A future directly reported PCC phase
  voltage strictly takes precedence over the proxy and disables the estimate.
- Add experimental PCC phase apparent power, PF, nonactive magnitude and
  estimated reactive magnitude (`pcc_apparent_power_*`,
  `pcc_calculated_pf_*`, `pcc_non_active_power_*`,
  `pcc_estimated_reactive_power_*`, `*≈` when based on the voltage proxy) from
  same-block reported PCC current and active power only. Inverter current/P is
  never substituted for PCC evidence; phases, devices, cycles and locations are
  never mixed. No total estimated PCC quantity or unsigned reactive total is
  fabricated; reported totals and existing signed phase sums are unchanged.
- Add authoritative additive provenance to every new quantity: origin,
  quantity, formula, location/source location, source measurement IDs/channels,
  register addresses, values/units, timestamps, assumptions, inherited source
  qualifications, eligibility, estimate status and calculation version.
- Extend live AC/PCC tables, Measurement History (`Q_EST`, PCC U/S/N/PF
  calculated channels), sample inspector, tooltips, centralized presentation
  helper, Four-Quadrant numerical readout and calculated-history reconstruction.
  Reconstruction uses each exact recorded cycle/block and its own state block;
  it never reads the latest cycle or interpolates across gaps. Four-Quadrant
  estimated magnitudes are numerical only and never drawn as signed vectors.
- Extend export architecture compatibly with an opt-in `calculated` layer
  (CSV/JSONL, CLI `--calculated`, browser export option) retaining full
  precision and provenance; existing raw/decoded exports remain compatible.
- Preserve existing calculations/eligibility/sign conventions, animated bars,
  Instrument theme, v0.8.2 symbol/color language, Focus Mode, history geometry,
  trend math, energy rules, retention and schema v8. No acquisition, device
  request, timer, socket, worker or database schema change.


## 0.8.2 — Measurement origin & quality indicators
- Separate electrical quantity identity, measurement origin and qualification
  into independent presentation authorities. Quantity/sign colors identify the
  electrical quantity; subtle symbols identify origin and qualification.
- Add the visual language: no symbol for directly reported unqualified
  measurements, `*` calculated by ARI SOFAR Monitor, `†` diagnostic or
  unvalidated source, `≈` estimated quantity relying on an explicit assumption
  and `—` unavailable measurement.
- Add a centralized presentation module (`measurement-presentation.js`) that
  classifies reported/calculated/diagnostic/estimated/unavailable measurements
  only from authoritative backend/stored metadata (`calculated`, `sources`,
  `derivation`, `diagnostic_display`/`diagnostic_only`, `source`,
  `capability_status`, semantic/validation status and calculation flags). No
  origin is inferred from labels or values.
- Add additive backend calculation metadata: authoritative formula labels
  (`S = U_RMS × I_RMS`, `PF = P / S`, `N = √(S² − P²)` and existing sum/
  difference/vector comparisons), source measurement names, register
  addresses, values/units and timestamps, source location and calculation
  eligibility. All numerical calculation results and eligibility decisions are
  unchanged.
- Remove permanent DIAG badges, diagnostic warning color overrides, orange
  borders/shadows and candidate diamond markers from ordinary measurement
  presentation. Diagnostic active power keeps ordinary sign/bar colors;
  diagnostic nonactive and calculated PF keep ordinary text/quantity colors;
  unavailable values remain `—`.
- Apply subtle superscript-like indicators consistently in live AC/DC/battery
  tables and AC keys, calculated phase sums, history legends and chart
  qualification, sample inspector summary/details, and Four-Quadrant
  readouts/legends. Do not add symbols to every plotted sample or confuse
  derived visualization trends with calculated electrical measurements.
- Add one concise indicator legend near the measurement workspace and
  accessible tooltip popovers (hover, keyboard focus, Escape dismissal,
  `aria-label`/`aria-describedby`) with origin, qualification, formula, source
  measurements, source location/addresses/timestamps, assumptions and
  calculation eligibility. Detailed tooltips preserve legacy raw-word,
  semantic, capability and warning information.
- Preserve raw register evidence, sample-inspector provenance, exact
  timestamps, pinned samples, Focus Mode geometry and behavior, collapsible
  panels, Device details technical evidence and machine-readable CSV/JSON
  export formats/classification fields.
- Keep all v0.7.7/v0.8.0/v0.8.1 performance safeguards: no new acquisition,
  periodic requests, refresh timers or animation loops; cached indicator
  elements update only when their state changes; no duplicate event listeners
  or repeated dashboard reconstruction.
- No acquisition, electrical calculation, sign convention, history integration,
  trend mathematics, catalogue, database schema (v8), retention or device
  Pause/Resume change. No unrelated features.

## 0.8.1 — Dynamic Focus Mode geometry
- Fix the reported Measurement History Focus Mode defect where switching from a
  power measurement with an energy summary (e.g. Battery P(t)) to a measurement
  without one (e.g. Battery I(t)) shrank the plot vertically and left a large
  unused area below it.
- Confirmed root cause: the focused history panel used a fixed five-row CSS grid
  (`auto auto auto auto minmax(0, 1fr)`). Hiding the energy section removed that
  child, so the plot workspace auto-placed into the fourth `auto` row and the
  final flexible row remained empty.
- Replace the focused history grid with a common flex-column mechanism: visible
  panel header, metadata, control rows and applicable energy summary take only
  their actual height, while the plot workspace always receives the remaining
  height. Hidden elements leave no reserved grid track or gap. No
  measurement-specific geometry rules, fixed plot heights or CSS magnification
  were introduced.
- Preserve the accepted v0.8.0 Focus Mode appearance and ordinary dashboard
  geometry. Recalculation continues through the existing SVG ResizeObserver and
  rAF coalescing; no new listener, observer, timer, chart instance or request
  was added.
- Keep the sample inspector side-by-side with the chart at equal workspace height
  on wide focused displays even when raw sample evidence expands; on narrow
  displays the inspector remains below a large plot with practical page scroll.
- Add regression coverage for Battery P(t)→I(t)→U(t)→SOC(t)→SOH(t)→TEMP(t)→P(t),
  AC/PV/internal/BMS/internal-system/device-counter groups and fields, visible
  and hidden energy summaries, counter/increment mode, delayed asynchronous
  history responses, live refreshes, device switching, browser resizes at
  1280 × 720 / 1920 × 1080 / 2560 × 1440, narrow viewports, empty/unavailable
  states, sample-inspector expansion and enter/exit restoration.
- No acquisition, electrical calculation, sign convention, history integration,
  trend mathematics, catalogue, schema (v8), retention or device Pause/Resume
  change. Four-Quadrant Focus Mode is unchanged.

## 0.8.0 — Measurement Focus Mode
- Add temporary native Focus Mode for Measurement History and the Four-Quadrant
  Diagram. Both supported panel headers now place a subtle maximize/restore
  control directly beside the existing fold arrow (`[title] … [Maximize] [Fold]`)
  with the existing muted colour, hover contrast, keyboard focus ring, accessible
  names, inline SVG diagonal-corner icon and exact tooltips `Enter focus mode`
  and `Exit focus mode (Esc)`.
- Focus Mode is an in-memory workspace state, never persisted across a full
  reload. It reuses the existing panel and chart instances, keeps the application
  header, device selector, acquisition-state controls and footer accessible,
  hides the other workspace panels, and restores the ordinary workspace in one
  click or with Escape.
- Preserve the previous layout, every panel folding state, scroll position where
  practical, selected device, visualization controls, layers, trend settings,
  counters, energy information and pinned sample. A collapsed panel can enter
  Focus Mode with its contents temporarily exposed without changing its saved
  folded preference. Escape dismisses an open drawer, dialog or context popover
  first.
- Measurement History recalculates actual SVG plot width, height, margins, grid
  spacing, tick-label density and pointer-to-sample mapping from the available
  area. No CSS scale transform is used. The sample inspector stays beside the
  plot on wide displays and follows below on narrow layouts. Responsive
  geometry is coalesced through ResizeObserver and does not replace a pinned
  sample.
- Four-Quadrant Diagram renders the largest practical proportional square plot
  inside the available space using identical pixel-per-unit scaling on both P
  and Q axes. A P = Q vector remains at 45°, and vector angles, relative
  magnitudes, origin, quadrants, sign conventions, phase identification,
  readouts, scale behaviour and measurement evidence are unchanged.
- Device switching remains inside the active Focus Mode through the existing
  data pipeline and stale-response/generation safeguards. Paused, offline,
  partially available, empty-history and expired-history devices keep their
  explicit state; no acquisition is resumed and no value is fabricated.
- Preserve v0.7.7/v0.7.8 performance and acquisition behavior: hidden workspace
  panels are not redrawn, hidden measurement-bar animation is suspended without
  pausing devices, hidden history requests are suppressed while the
  Four-Quadrant view is focused (with in-flight history aborted), and no new
  refresh timer, duplicate observer, duplicate listener, duplicate chart or
  duplicate backend request is introduced. A coalesced ResizeObserver handles
  resizing without feedback loops.
- No schema migration, retention change, register acquisition, catalogue,
  calculation, timestamp, gap, energy, counter or sign-semantic change. No new
  visual accent colour, overlay, modal or icon library.

## 0.7.8.1 — Acquisition-state UI correction
- Fix the reported defect where a Pause on the selected device appeared to do
  nothing until another inverter was selected.
- Root cause: an in-flight `/latest` response carrying older cached diagnostic
  acquisition state could complete after the pause poll and overwrite the
  Paused button, note, header and chip.
- Apply device and backend-timestamp authority to acquisition-state rendering;
  stale or cross-device snapshots are ignored. Track pending Pause/Resume
  requests separately from measurement refreshes.
- Show immediate `Requesting pause…`/`Requesting resume…` acknowledgement,
  disable the control while pending, then show only backend-confirmed
  Pausing/Paused/Resuming/Online/Offline. Failed requests restore the prior
  confirmed state and show the error.
- Update the selected-device chip from the accepted acquisition snapshot rather
  than from stale measurement status.
- Add reproduction/regression tests for delayed stale `/latest`, all devices
  paused, Resuming while all devices are paused, immediate acknowledgement and
  failed requests.
- No acquisition, measurement, retention, schema or v0.7.7 performance change.

## 0.7.8 — Individual device acquisition control
- Add per-device Pause/Resume with an atomic scheduling/request gate. A paused
  device receives zero new essential, metadata, diagnostic, BMS, capability,
  fault or reconnection requests, releases its socket and waits on an event.
- Preserve outstanding transactions to completion, commit completed evidence,
  finish interrupted auxiliary snapshots, and report Paused only when quiescent.
- Add an authoritative requested/actual state model (`online`, `pausing`,
  `paused`, `resuming`, `offline`) and a compact device-header control with
  transition states, pause note, frozen bars and last-measurement presentation.
- Persist requested state per stable device ID in an atomic
  `config.toml.acquisition-state.json` sidecar, separate from retention
  settings; missing devices default to enabled. Failed writes are reported and
  malformed state prevents silent resumption.
- Add GET/PUT acquisition endpoints with existing origin/authentication
  protections; no register writes, control actions, shell or SQL.
- Preserve genuine recording gaps, existing history/trend/energy gap semantics,
  retention for paused devices and the v0.7.7 performance safeguards.
- Add backend and browser tests for request silence, startup pause, in-flight
  completion, independent devices, persistence, idempotency, recording gaps,
  second-client consistency and invalid operations.

## 0.7.7 — Performance and resource optimization
- Profile the synthetic two-device service and the 3.4 GB operational database;
  identify the failure-marker history query as the dominant backend cost.
- Add additive schema v8 index `blocks_device_name_time
  (device_id,name,request_started_at)` and use the indexed latest-block lookup.
  Measured `series_failures` dropped from 195–298 ms to about 1 ms; no evidence
  is rewritten and a rollback test preserves data.
- Combine the four infrequent internal lookups into one read-only query
  dispatch.
- Coalesce WebSocket refreshes, remove duplicate refresh sources, throttle
  status/diagnostics/meter/drawer reads, and stop history/energy work when the
  panel is collapsed or the tab is hidden.
- Preserve one-second live measurements while limiting history refresh to 10 s
  and energy refresh to 60 s; keep pinned samples and auto-follow semantics.
- Cache animated-bar parts/titles, use transform scaling, and bound animation to
  15 fps while preserving the accepted signed bars.
- Measured synthetic improvements: backend normal viewer 5.7%→2.4%, History
  collapsed 5.7%→1.9%, two clients 16.4%→4.6%, browser renderer ~11.8%→5.4–5.7%,
  requests ~118→~34 per 20 s.
- No acquisition, Modbus, precision, sign, calculation, energy, retention,
  catalogue or visual-language change.

## 0.7.6 — Rolling measurement storage
- Add rolling retention for measurement evidence in the acquisition service:
  6/12/24/48 hours, 7 days, or unlimited; new installations default to 24 hours
  and existing configurations without the key remain non-destructive.
- Use a moving UTC cutoff and bounded, child-first SQLite transactions to delete
  expired cycles, blocks, decoded measurements, provenance audits and auxiliary
  snapshots without orphaning records.
- Preserve persistent device knowledge outside the window: latest cycle, latest
  block per device/name, and latest auxiliary snapshot per kind and parameter,
  with original timestamps.
- Run cleanup every five minutes (30 seconds while catching up), with a single
  job lock, short busy timeouts, restart-safe sidecar state and a forward
  clock-jump guard that limits cutoff advances.
- Add the compact Measurement storage section to Settings: policy selector,
  database size, available disk space, recorded history, cleanup status and
  expandable SQLite page/WAL details; destructive changes require explicit
  confirmation.
- Add `GET /api/v1/storage` and the narrowly validated
  `POST /api/v1/storage/retention`; no Modbus, inverter-control, file-editing or
  SQL endpoints are added.
- Add `retention status`, `retention plan` (read-only) and bounded
  `retention run --confirm` CLI operations.
- Indicate explicitly when a selected historical sample is no longer retained;
  existing history/export functionality continues for retained evidence.
- Verify page reuse and stable growth with synthetic accelerated multi-day
  sequences; no automatic VACUUM or database rebuild.
- No acquisition, frequency, precision, sign, calculation, energy, catalogue or
  schema change.

## 0.7.5 — Consistent measurement colour language
- Establish four independent colour authorities: electrical quantity identity,
  phase/channel identity, active-power arithmetic sign, and operational status.
- Add the approved quantity tokens in `css/base.css`: voltage `#55c7f3`,
  current `#42d6b0`, reactive `#9d94e8`, apparent `#8ba5c5`, nonactive
  `#829b9a`, PF `#b2c7b9`, frequency `#c8d9e5`, SOC `#42b8a0` and measured
  zero `#6b8a7a`.
- Apply active-power sign colours everywhere the value is presented: positive
  `#ff5348` red, negative `#2bff88` green, zero muted. Bars, peaks, instant
  markers, AC keys, collapsed summaries, sample inspections and the quadrant P
  readout follow the same convention. Red is presentation only and never raises
  a warning; green never implies health.
- Make every existing voltage bar use one voltage colour and every current bar
  use one current colour across inverter, PCC, PV, battery, BMS and internal
  locations. Current keeps its numeric signs and directional geometry without
  borrowing the power sign colours.
- Preserve phase identity on headings, phase selectors and history series with
  L1 `#35e0ff`, L2 `#6dd69c`, L3 `#ebc65b` and Total `#e2e8f0`; remove pink
  everywhere, including the Total history trace, sample markers and quadrant
  vector.
- Use stable series colours in history: phase-resolved channels keep channel
  identity, single-channel quantity history uses its quantity colour, and
  non-phase active power uses a stable silver-white series that never changes on
  a sign crossing.
- Centralise quantity and sign semantics in `js/color-semantics.js`; bars carry
  `data-quantity`/`data-sign` and CSS resolves them to tokens. Preserve all bar
  geometry, animation, scaling, zero/missing/unsupported handling, peak markers,
  calculations, signs and evidence.
- Add browser acceptance for quantity consistency, live sign changes, zero vs
  missing vs unsupported, stable history and quadrant colours, collapsed
  summaries, pink removal, preserved bars and responsive layouts; verify both
  synthetic ARI and Labor device contexts at 1665×895, 1366×900, 1024×900,
  976×1050 and 768×1024.
- No acquisition, Modbus, scheduler, polling, calculation, precision, sign,
  energy, schema, catalogue or configuration change.

## 0.7.4 — Emonio visual-language alignment
- Align the viewer with ARI Emonio Viewer v0.4.31 (Instrument theme): deeper
  charcoal/green palette, Inter/JetBrains Mono type stacks, 13.12 px bold
  tabular measurement values, 9.28 px letter-spaced labels, 8.96 px units,
  20 px measurement rows, 29 px panel headers, 3 px panel radii and 2 px control
  radii.
- Consolidate the colour, typography and geometry into documented design tokens
  in `css/base.css`; phase colours are read from the tokens by the history and
  quadrant code.
- Restyle AC, PCC, DC input, battery and internal readouts as instrumentation
  tables: surface panels with row dividers, bold tabular values and consistent
  units. The animated measurement bars keep their exact geometry, scaling,
  signed behaviour and phase association.
- Apply the reference panel/header, application-header, control, history-chart,
  quadrant and drawer styling, including inset plot surfaces, plot-token grid
  colours, 10 px axis labels, 15 px quadrant labels at 0.42 opacity and readable
  technical evidence.
- Preserve SOFAR phase identity colours, charge-positive battery convention,
  signed-power colours, measurement organization, collapsible workspace,
  information hierarchy and all technical evidence; document these intentional
  differences from the reference.
- Add browser acceptance for design tokens, computed typography and table
  geometry, panel consistency, chart/quadrant styling, controls, preserved
  animated bars, technical evidence and responsiveness at 1665×895, 1366×900,
  1024×900, 976×1050 and 768×1024, with side-by-side screenshots against the
  reference.
- No acquisition, scheduler, polling, calculation, sign, energy, catalogue,
  configuration, schema or database change.

## 0.7.3 — professional interface refinement
- Reorganise the viewer around a three-level hierarchy: measurement workspace,
  keyboard-accessible contextual explanations, and unchanged technical evidence
  in the Technical disclosures, Device details, Raw evidence and Diagnostic
  views.
- Reduce the main header to Device, Connection, Acquisition, Quality and Sample
  age, move protocol, IP, polling, firmware and request time into a keyboard
  operated Technical panel, and show quality as a compact state with the
  acquisition wording in its tooltip.
- Remove permanent developer annotations from measurement space: AC “Reported ·
  calculated”, PCC sample-mode prose, battery “Charge positive · documented”,
  the footer calculation sentence and internal acquisition boxes. Equivalent
  explanations remain focusable and accessible, and asterisked calculations keep
  a contextual explanation.
- Redesign the internal panel: one-line “Internal measurements” header with the
  chevron at the far right, a compact collapsed summary (for example
  “DC bus 684.3 V · Grid-connected”), human-readable operating state, warnings
  only for stale/unavailable/unsupported conditions, and history/Evidence/
  capability details moved inside the expanded panel.
- Unify all seven panel headers at 26 px with consistent typography, spacing and
  far-right chevrons; no title wrapping.
- Prioritise timestamp, measurement, value, unit and channel in the pinned
  sample inspector and move acquisition/source prose into expandable evidence;
  show the energy section only for active power and device counters.
- Preserve every integrity indicator: unsupported versus zero, stale age,
  diagnostic-only markers, unresolved units, calculated notation, missing
  reactive power and historical timestamps.
- Add browser acceptance for the header hierarchy and keyboard-accessible help,
  removed annotations, compact internal panel, consistent headers, inspector,
  energy visibility, responsive layout and preserved technical evidence.
- No acquisition, scheduler, polling, calculation, sign, energy, catalogue,
  configuration, schema or database change.

## 0.7.2 — collapsible workspace panels
- Make Inverter AC, Grid (PCC), DC input, Battery, Internal, Four-quadrant and
  Measurement history independently collapsible from a consistent chevron in
  each existing header. Collapsed panels release their height instead of only
  hiding content; one-column grids expand the remaining panel, and collapsing
  the quadrant gives Measurement history the full workspace width.
- Show a compact live summary in each collapsed header using existing
  measurements and formatting: total active power and frequency, PCC total
  power, calculated combined DC input power, SOC and signed battery power, DC bus
  and operating state, selected quadrant point with P/Q, and the history group,
  quantity and live/paused state. Missing, stale, provisional and
  mask-unsupported values stay explicit; nothing is fabricated.
- Add compact global Expand all, Collapse all and Reset layout controls to the
  footer, and persist per-panel state in browser-local storage
  (`ari-sofar.workspace.panels.v1`) with safe fallback for missing, corrupt or
  outdated values. Preferences are independent of the selected inverter.
- Defer history and quadrant drawing while collapsed and re-render the latest
  stored evidence on expansion, preserving the full history selection, trend and
  counter settings, manual limits, paused state and pinned sample.
- Keep acquisition, polling, Modbus requests, storage, calculations, energy
  integration, provenance and capability handling untouched. Full regression and
  browser acceptance suites pass.

## 0.7.1 — history visualization and integrity
- Repair the v0.7.0 energy-summary regression: the counter-mode control was
  never hidden (author CSS overrode the hidden attribute) and its handler ran
  counter statistics on instantaneous samples, reporting negative power
  changes as counter resets. Instantaneous active power now always shows the
  sample-integrated energy table (Series, E+, E−, Net, Coverage); counter
  statistics are impossible outside the device-counter group.
- Make every control strictly measurement-kind aware (instantaneous,
  diagnostic, counter, discrete state): counters expose cumulative/increment
  and no smoothing; discrete states expose a step trace and no trend; hidden
  controls cannot affect any calculation. The workspace publishes its
  `data-measurement-kind`.
- Render the derived trend as a shape-preserving monotone cubic curve
  (Fritsch-Carlson) through the calculated trend values, bounded between
  adjacent values, segmented at gaps and never used as evidence.
- Introduce the trend visual hierarchy: when the trend is enabled it becomes
  the dominant curve, the trace fades, samples shrink and fade, and the pinned
  sample stays prominent. Enabling the trend disables the trace once; explicit
  user re-enabling is respected.
- Compact the history controls into two wrapping rows: measured at
  1665 × 895 the control height drops from 182 px to 51 px and the chart box
  share rises from 48.4 % to 55.3 %, with no page or panel overflow at the
  tested responsive sizes.
- Document the operating-state freshness investigation: optional state reads
  are deferred by the conservative `max(latency) × factor` estimator after slow
  outliers (up to 5 s socket timeouts) and by metadata reserves, not by a
  display defect. No scheduler change was made; a bounded-estimator or
  forced-read change requires separate authorization.
- Add browser regression coverage for the operator configuration
  (AC → PCC → P → Total → 10 min), context transitions and repeated counter
  switching, trend hierarchy and selected-sample prominence, the monotone
  curve, compaction/responsive layout, and Node tests for bounded interpolation.
- No acquisition, catalogue, configuration or database schema change.

## 0.7.0 — extended measurement history and trend redesign
- Separate three display concepts in the Measurement history workspace:
  authoritative **samples** (unchanged circles), an optional **step/hold signal
  trace** (the last stored value is held until the next stored value, broken at
  gaps) and an independent **derived trend** (trailing rolling mean, optional
  rolling median, 5/15/30/60 s window) that is visibly heavier and labelled as
  derived. Samples and trace default on; the trend defaults off.
- Never smooth or connect across missing coverage: gaps break the trace and reset
  the trend window, and a trend point requires at least three contiguous stored
  samples. A channel without enough samples states that instead of drawing a
  line. The previous straight-line "trend" is removed.
- Add history for already-stored diagnostic evidence through the new
  `diagnostic-history` API: BMS SOC/SOH/voltage/current/reported capacity/
  temperature and battery current limits, internal leakage/balance/DC currents/
  DC voltages/bus halves/LLC/buck-boost, system temperatures/insulation/countdown,
  with exact raw words, addresses, scales, snapshot identity/status, catalogue
  and decoder. Unresolved fields stay raw (`0x900E` is never shown as a
  percentage). No new Modbus request is introduced.
- Present device energy counters as cumulative staircase series with exact
  markers, a derived-increment view, explicit reset/rollover and coverage-gap
  markers, and a summary that keeps device counters distinct from
  sample-integrated energy. Trend smoothing is disabled for counters.
- Preserve phase colours and visibility, pinned sample inspection, exact numeric
  evidence, keyboard navigation, pause/live and energy integration. Trace and
  trend are SVG paths, keeping the DOM small at high point counts; a 60-minute
  four-channel window with ~13.6 k stored markers settles in about 1.7 s and the
  trend toggle re-renders in about 1 s.
- Add Node-level tests for the trend/trace/geometry helpers and browser acceptance
  for every layer combination, gap breaking, diagnostic history, counter
  presentation, selection/keyboard behaviour and responsive layout.
- No acquisition, catalogue, configuration or database schema change.

## 0.6.5 — diagnostic integrity and semantic investigation
- Repair the diagnostic snapshot integrity defect that could show an empty
  fault observation: the newest snapshot per plan was selected even while it was
  still in progress, replacing the last completed observation. The API now
  reports the newest terminal snapshot as the evidence basis, the newest attempt
  separately (in progress, blocks recorded), the newest successful observation
  of every block with its own timestamp, the last failure, per-block reviewed/
  supported/acquired/unsupported/unread word coverage, and `overdue` separately
  from `stale`. Started snapshots are stored with the additive status
  `in_progress`; the schema is unchanged.
- Never state a fault conclusion without evaluated words. Fault coverage now
  distinguishes active, inactive, unknown, unsupported, unread and missing
  words; zero active bits is reported only for the words actually read.
- Present unresolved quantities honestly: `0x900E` is shown as an unresolved
  raw value with both open hypotheses instead of an implausible percentage, and
  the BMS current sign/scale/scope stays unresolved. No correction is applied.
- Add a versioned `inverter-time-of-day/1` candidate for `0x0426`, confirmed
  from per-block timestamps to equal the inverter clock's minutes since local
  midnight; the documented "generation time today" definition is retained and
  no measurement uses the candidate.
- Add the offline, read-only `tools/diagnostic_comparison.py` for
  timestamp-aligned comparisons (nearest stored observation within an explicit
  tolerance, no interpolation) and counter-versus-integrated-energy intervals
  with reset/rollover and coverage-gap separation.
- Record the semantic investigation for both installations: BMS SOC tracks
  inverter SOC with a constant offset; BMS voltage/current describe a different
  measurement scope; `0x0667` signed candidate is consistent in magnitude but
  its sign is unvalidated; energy counters are quantized at 0.01/0.1 kWh and PV
  increments agree within one quantum, while load/grid/battery scopes remain
  unestablished; no counter reset or midnight boundary was observed.
- Device details now separates a measurement summary (engineering names, values,
  source, age, status) from collapsed technical register evidence (addresses,
  raw words, scale, unit, catalogue/decoder, timestamps, capability evidence),
  with responsive tables and no horizontal page scrolling. Raw evidence and
  measurement history are unchanged.
- Add regression and browser coverage for in-progress, partial, failed and
  unsupported observations, 0/0 coverage, freshness, unresolved capacity units,
  signed current candidates, counter increments, timestamp alignment, the
  legacy API payload, all Device details tabs and responsive layout.
- No acquisition plan, transport, interval, request allowlist, catalogue,
  private configuration or database schema change. The operational service was
  not restarted during development.

## 0.6.4 — extended diagnostics physically accepted and activated
- Publish v0.6.4 after bounded physical acceptance of the mask gating and of
  every reviewed diagnostic plan on both installations, and after operational
  activation of the accepted plans with `diagnostics_policy = "adaptive"` and
  the reviewed candidate6 diagnostic catalogue. See the
  [physical acceptance record](docs/v0.6.4-physical-acceptance-record.md).
- Acquire on both installations: 24 of 30 documented inverter fault words
  (`0x0405-0x0410`, `0x0432-0x043D`; `0x0411-0x0416` are mask-declared
  unsupported), the twelve device-reported energy counters, internal electrical
  diagnostics, BMS-origin real-time/protection/version values, the supported
  system temperature/runtime/clock registers, battery current limits, the
  BMS communication protocol code and the configured CT ratio. `0x1069` is not
  requested, `0x06CC` is not duplicated, and the `0x1060` mask exception stays
  disabled because both installations already hold a stored successful
  observation and the configuration mask declares it unsupported.
- Record semantic findings without promoting them: `0x0426` matches minutes
  since midnight and the inverter clock rather than the documented
  "generation time today"; BMS-origin voltage/SOC disagree with the inverter
  battery interface on one installation; the `0x900E` capacity unit is
  implausible as a percentage; BMS current sign, protection bits, version
  formatting and cell-type codes remain unresolved. All new values stay
  `documented_unverified`.
- Fix two defects in the bounded acceptance tool that had prevented it from
  issuing its first reviewed request: allowlist ranges are normalised from
  `(name, address, count)` essential blocks to `(address, count)` intervals,
  and evidence summaries read named SQLite rows instead of assuming a mapping.
  Add offline regression tests for the allowlist, the range derivation and the
  evidence summary.
- Keep the v0.6.4rc2 Device-details rendering repair, the same request
  allowlist, storage layout and schema (no migration), and the essential 1 Hz
  electrical schedule. Rollback is removing the two diagnostic settings from
  each device block and restarting the service.

## 0.6.4rc2 — Device-details tab rendering repair (unpublished release candidate)

- Repair the v0.6.4rc1 regression in which only the Overview tab of Device
  details displayed content while every other tab stayed empty without any
  browser-console error. The shared context counter is advanced by every
  background measurement refresh (one per completed cycle); the drawer render
  used that same counter to decide whether to continue, so a cycle notification
  arriving during a render returned early and left the remaining tabs unfilled.
  Drawer renders now carry their own token and are superseded only by another
  drawer render or a device change; background measurement updates never
  abandon an in-flight render.
- Start the extended-diagnostics request together with the drawer and apply it
  only after all stored essential sections have been rendered. A disabled,
  empty (`plans: {}`), failed or slow diagnostic response can no longer remove
  or delay Overview, Internal measurements, Battery/BMS, PCC & meter, Firmware &
  identity or Raw evidence content. The previous early return inside the
  diagnostic block that skipped the meter control, identity and raw evidence is
  removed.
- State diagnostic availability explicitly: the diagnostic sections report
  `diagnostics_policy: disabled`, a configured policy with no completed snapshot
  yet, not-yet-observed plans, or an unavailable diagnostics response, and state
  that stored essential evidence is unaffected. A missing or zero fault bit
  remains distinguishable from an unread block.
- Fall back to the Overview panel if an unknown tab identifier is activated
  instead of hiding every panel.
- Add browser regression coverage over a realistic operational database fixture
  (historical cycles, completed device metadata, BMS evidence, extended
  diagnostics disabled, empty `plans` object) for ARI-like and Labor-like
  configurations. Every tab is selected programmatically and its visible content
  is asserted, including a case where a background context update follows every
  API response and a case where the extended-diagnostics endpoint fails.
- No acquisition, register, configuration, catalogue or database change. The
  operational database and private configuration are untouched; extended
  diagnostic acquisition stays disabled and the stable v0.6.4 release remains
  unpublished pending physical acceptance.

## 0.6.4rc1 — extended digital acquisition (unpublished release candidate)

- Add an opt-in, disabled-by-default diagnostic layer on the existing
  per-device worker using the immutable
  `sofar_g3_aux_122_research@0.5.0-candidate6` catalogue and a fixed reviewed
  block allowlist.
- Prepare 30 inverter fault words (`0x0405–0x0416`, `0x0432–0x043D`) and the
  V1.22 fault-bit map (480 bits, undefined bits explicit) with
  `CTDisconnect`, `MeterCommFault` and BMS communication faults. A zero bit is
  never a fault-free claim.
- Prepare all twelve device-reported energy counters `0x0684–0x069B`,
  independent of sample-integrated energy, with high-word-first U32 decoding
  and unresolved reset/rollover semantics.
- Prepare internal diagnostics `0x06C4–0x06CB`/`0x06CD–0x06D0` without
  duplicating the existing `0x06CC` live DC bus.
- Prepare BMS-origin `0x900E–0x9015`/`0x9018–0x901B` values, protection words
  and version components; BMS current sign remains unresolved.
- Prepare documented system temperatures, insulation resistance, runtime,
  countdown and inverter-clock components, plus battery limits/protocol and
  rate-limited PCC context. `0x1069` is documented but mask-unsupported and not
  requested; `0x1060` remains behind a disabled explicit mask exception.
- Store diagnostic blocks in the existing auxiliary evidence tables with no
  schema migration; raw words are persisted before decoding and each field
  keeps its word offset, scale, unit, source and semantic status.
- Add `extended-diagnostics` API and Device-details/Energy-drawer presentation,
  including active/unknown fault bits, device counters, internal diagnostics,
  BMS-origin values and the separate signed 0x0667 candidate.
- Correct coverage-matrix accounting and documentation that overstated meter
  communication availability and Labor's PCC-source meaning.
- Add synthetic regression/browser coverage and a separate bounded physical
  acceptance tool. Physical acceptance, operational activation and the stable
  v0.6.4 release remain pending; this is an unpublished release candidate.

## 0.6.3 — DC/battery animated bars and historical trend overlay
- Reuse the existing AC bar component for PV1/PV2 voltage, current and power, total DC input power, and battery voltage/current/power, with quantity-specific scales.
- Battery current and power are bidirectional; positive remains charging and negative discharging under the existing sign convention. The existing SOC bar is unchanged.
- Add a compact History “Trend” toggle. It connects actual chronological samples with thin per-channel lines, leaves original sample dots visible, breaks at missing-data gaps and failed requests, and does not smooth, average or insert points.
- Preserve sample selection, zoom, time navigation, diagnostic markings and energy calculations. Diagnostic phase-P trend segments are dashed.
- No backend, acquisition, calculation, configuration or database changes.

## 0.6.2 — diagnostic Labor phase active-power presentation
- Present Labor’s stored phase active-power values at `0x048F/0x049A/0x04A5` in the existing AC matrix despite their cleared capability bits, with a compact `diag` indicator and explanatory tooltip.
- Calculate diagnostic phase PF = P/S and N = sqrt(S²−P²) from co-located U/I/P, preserving zero-S, undefined and P>S inconsistent states without clamping.
- Keep the original mask, raw words, timestamps and provenance intact. No unsupported reactive-power register is exposed.
- Exclude diagnostic values from qualified aggregates, ΣP/ΔP, PF/N production calculations and energy integration; the energy endpoint returns `diagnostic_only_not_energy_eligible`.
- Add historical diagnostic marking and regression/browser coverage for Labor-like masks; ARI supported measurements remain unchanged.
- No register requests, acquisition changes, private configuration changes or database migration.

## 0.6.1 — measurement visibility and professional UI organization
- Add a compact main-workspace Internal area showing DC bus voltage, operating-state code/interpretation, observation age, capability, target/freshness thresholds and latest request outcome without removing existing electrical panels.
- Separate latest-cycle presence from independent latest-success evidence. The API now returns `acquired_latest_cycle`, `fresh_previous_observation`, `last_successful_observation`, `stale_observation`, `never_acquired`, `unsupported`, `capability_unknown` and `communication_failure` with exact timestamps, ages, latest-cycle and last-success measurements, target intervals and capability fields. Historical values are never relabelled as newly acquired.
- Reorganize Device details into Overview, Internal measurements, Battery/BMS, PCC & meter, Firmware & identity and Raw evidence tabs. Add a raw-register search filter that reveals matching blocks, while preserving every original word, timestamp, catalogue/decoder identity, semantic status and acquisition outcome.
- Add direct DC bus and operating-state history navigation plus CHINT/evidence access. CHINT remains explicitly awaiting physical capture when no real observations exist; synthetic fixtures are not inserted into the operational workspace.
- Preserve existing calculation eligibility, provenance, acquisition scheduling, schema and visual language.
- Verify actual operational DC-bus storage and independent presentation for both installations; regression and browser coverage updated for fresh previous, stale, missing, unsupported, device switching, raw filter and responsive layout.

## 0.6.0 — complete CHINT DTSU666 passive measurement-source integration
- Add an independent CHINT meter evidence path: passive Modbus RTU framing, CRC-16, request/response association, exception/timeout/duplicate handling, partial/corrupt frame preservation, observation timestamps and communication diagnostics. The receiver has no transmit method; a read-only tap wrapper refuses `write()`.
- Add a separate meter schema v1 SQLite store. Raw frames and exchanges are committed before decoding. Secondary values, fixed catalogue scales, unvalidated primary candidates, ratio status, catalogue/decoder identity, semantic/sign status and `not_calculation_eligible` policy are separate layers. Operational inverter schema v7 is not migrated.
- Add F32 high-word-first decoding, U16/I16, scale-once semantics, non-finite handling, signed P/Q, documented PF convention, frequency, energy counters and CT/PT authority. Primary values require observed ratio registers and remain `candidate_from_observed_ratios_unvalidated`; no ratio is assumed.
- Apply the established calculation authority to CHINT: S = Urms × Irms from near-time co-located voltage/current, PF = P/S undefined at S = 0, unsigned N = sqrt(S² − P²) in VA, and signed Q separately reported. sqrt(P² + Q²) is retained only as a distinct diagnostic and is never used as apparent power or as the PF denominator.
- Add explicit passive meter identity/installation association in a local private `meters.toml` registry, read-only meter API, and a CHINT drawer showing status, latest/history, RMS S = Urms × Irms, PF = P/S, unsigned N, a separate sqrt(P²+Q²) diagnostic, raw frames, request/response pairing and an asynchronous comparison with inverter-reported PCC values. Browsers never start meter acquisition.
- Add deterministic synthetic fixtures covering valid polls, CRC corruption, partial frames, timeout, exception, duplicate retransmission, signed phase/total P/Q, PF, frequency, energy and non-finite values. Add an offline demo builder/service with acquisition workers disabled. All synthetic evidence is labelled.
- Add offline comparison for phase voltage/current, active/reactive power, PF, frequency and integrated energy; report time offsets, missing/stale coverage, phase mapping and polarity disagreements without promoting either source.
- Add tests for passive receive-only enforcement, frame/CRC failures, decoding/scaling, source isolation, raw-first provenance, missing data, time alignment, energy and browser UI compatibility.
- No physical CHINT capture, second master, Modbus write, scan, private configuration change, operational database migration or calculation-eligibility promotion. Physical integration remains blocked by the absence of an isolated receive-only listener, authorization, exclusive ownership and observed serial parameters.

## 0.5.0 — complete internal measurement integration
- Add `sofar_hyd_g3_v05/0.5.0`, inheriting all 52 base definitions and adding only the documented `dc_bus_voltage` at `0x06CC` (U16 ×0.1 V, provisional). Base catalogue identity and existing operational adaptive state settings remain unchanged.
- Generalize the deadline-aware scheduler to multiple explicitly reviewed optional measurements with independent policy, bounded latency/failure history, freshness and deferral diagnostics. Add disabled-by-default `dc_bus_policy` settings and capability gating from the cached `0x06C0` mask (bit 12); the mask raw block is preserved and read once per worker session. No arbitrary-register configuration.
- Preserve essential AC/PV/battery priority, one worker/transport, raw-first storage, exact timestamps and catalogue/decoder provenance. Clear masks produce `mask_declared_unsupported`; unavailable masks `capability_unknown`; no bus block is fabricated.
- Expose latest state/bus evidence and capability status in the existing Device details drawer, add an Internal history group (state code and DC bus) with existing sample inspector/gaps/provenance, and keep historical bus values distinct from live measurements.
- Extend offline analysis with state observation intervals/max gaps and internal DC-bus summaries, state-conditioned values and diagnostic correlations with active power, phase current, PV/battery and unsigned non-active magnitude. No causal or qualified-Q claim.
- Add a consolidated measurement availability inventory, v0.5.0 acceptance/activation procedure and tests for base-catalogue state, v05 inheritance, mask gating/caching, multi-optional acquisition, API/UI/history and analysis.
- Integrated physical acceptance was completed under separate operator authorization and exclusive ownership: both installations returned valid capability masks and stored original DC-bus words with v05 provenance, and operational adaptive DC-bus monitoring was activated. Device-specific results and configuration remain in local private evidence and are not committed.
- No database migration, CHINT acquisition, writes, scans or production calculation-eligibility change. Regression: see the release report.

## 0.4.3b5 — operational state acquisition and DC bus integration preparation
- Verify offline that explicit adaptive state scheduling works with the existing base `sofar_hyd_g3/0.2.0` catalogue: 62-word AC layout, all 52 definitions, base catalogue provenance, state raw words, and unchanged AC measurement series. No catalogue identity change is required.
- Document exact private per-device adaptive settings for ARI/Labor, preserving all other parameters, plus an external backup and rollback procedure. Private configuration is not modified.
- Extend offline state diagnostics with observation intervals and maximum observed state gap; missing/deferred state remains non-observed and is never fabricated. Historical deferrals remain indistinguishable from not-requested cycles without runtime evidence.
- Document a capability-gated internal DC-bus integration design reusing the existing versioned `dc_bus_voltage` definition and mask bit 12, with no activation, no arbitrary address configuration and no production eligibility change.
- Document compact visualization preparation for state and future DC bus without UI changes; a previous DC bus value is never presented as live.
- Add tests for base-catalogue adaptive acquisition, existing transition-consumer compatibility and unchanged electrical series. No physical requests, config change, database migration, DC bus or CHINT acquisition. Regression: see the release report.

## 0.4.3b4 — adaptive recovery, deadline authority and adaptive acceptance preparation
- Replace the unbounded failure penalty with a 30 s bounded communication/storage penalty; decode failures add no link-latency penalty. A 0.15 s startup fallback and time-expiring history prevent an expired penalty from causing permanent scheduling lockout, while still requiring the conservative margin and never forcing a state request past the electrical deadline.
- Establish one authoritative next-start target (`deadline + poll_interval`) shared by the worker and scheduler. Rebase after overrun/backoff can only move the actual start later, so optional scheduling is conservative. No catch-up bursts or extra connections.
- Add an explicit `adaptive` acceptance mode with temporary ARI margin 0.05 and Labor margin 0.10, the existing allowlist/ownership/separate-database safeguards and a 480 interface-call ceiling. Acceptance metrics expose scheduler decisions separately from persisted measurement evidence.
- Correct timing terminology: complete cycle duration is wall-clock persisted started/completed and excludes transport connection establishment/backoff; monotonic request span remains separate.
- Add deterministic tests for penalty expiry, startup/outlier recovery, failure-type separation, past/stale deadlines, repeated deferrals with insufficient margin, adaptive acceptance diagnostics and no fabricated state evidence.
- Adaptive physical acceptance (one bounded run, 60 cycles/device) completed: all 360 essential electrical requests and all 102 requested operating-state measurements succeeded; 18 intentional deferrals were scheduling decisions, not communication failures. Same-cycle state coverage was 58/60 (ARI) and 44/60 (Labor); no continuous-temporal-coverage claim is made. Interface calls 238+224=462, below the 480 ceiling; wire-level retries are not claimed.
- Align baseline/extended/adaptive duration comparisons on persisted complete-cycle wall-clock duration, keep monotonic request spans separate, and state state-age statistics in milliseconds. These short-run observations do not justify changing the adaptive algorithm or permanently activating a policy. No policy activation, private configuration change, database migration, DC bus or CHINT acquisition. Regression: see the release report.

## 0.4.3b3 — adaptive optional-measurement scheduling
- Add `ari_sofar.scheduling.StateScheduler` and optional per-device fields (`state_policy`, `state_interval_s`, `state_margin_s`, `state_latency_factor`, `state_max_deferrals`) with validation. Defaults preserve existing behavior: base catalogue no state, v03 every-cycle state.
- Always acquire AC/PV/battery first; only then decide on the reviewed optional state read. Policies: disabled, every cycle, fixed interval and deadline-aware adaptive (monotonic margin, conservative latency estimate, recent failure penalty, metadata reserve). The deferral count is diagnostic only and never waives the conservative latency or electrical-deadline requirement; after the threshold it stops reserving metadata time. No second worker, transport or arbitrary-register mechanism.
- Bound latency history to 10 successful samples and 120 s; old outliers expire, startup uses a 0.30 s fallback, failures add a temporary penalty, and a success restores normal acquisition. The worker's next-deadline calculation protects against stale deadline rebasing/backoff.
- Correct acceptance timing terminology: wall-clock complete cycle duration excludes transport connection establishment/backoff; monotonic request span remains separate.
- Keep scheduling decisions as runtime diagnostics. Schema v7 has no safe non-request scheduling row; deferrals create no block/measurement, and communication-error outcomes are not reused for intentional deferrals.
- Integrate the existing metadata scheduler's conservative reserve; state work cannot displace essential electrical requests.
- Correct acceptance metrics: rename previous-state age at cycle start, add consecutive successful state-response intervals, use persisted cycle completion for state age, distinguish monotonic request span from complete persisted cycle duration, distinguish transport-interface calls from un-instrumented wire-level retries, and separate scheduled-block from temporal coverage.
- Add deterministic tests for policies, adaptive margin/deferral, slow electrical acquisition, failures, independent devices, metadata reserve, backward compatibility and no fabricated evidence.
- No physical requests, config changes, database migration, DC bus or CHINT activation. Regression: see the release report.

## 0.4.3b2 — bounded operating-state acquisition acceptance tooling
- Extend `tools/state_transition_acceptance.py` with explicit `baseline` (`sofar_hyd_g3/0.2.0`) and `extended` (`sofar_hyd_g3_v03/0.3.0-candidate2`) modes through the same worker, catalogue, transport and storage path. The exact acquisition plan is validated before any physical connection.
- Default the acceptance database and JSON output to separate temporary paths; refuse the operational database; keep metadata discovery and auxiliary traffic disabled.
- Enforce the approved request plan with a transport allowlist, require exclusive-ownership confirmation, bound cycles to 60, apply bounded socket timeouts and stop after repeated all-block communication failures while preserving partial evidence.
- Record monotonic per-block latency, actual cycle span, median/p95/max duration, cycle-start intervals, electrical/state coverage, overruns, request/response offsets, state raw words/decoded values/measurement IDs, freshness, catalogue/decoder identity and separate communication/decoding/storage outcomes; write machine-readable JSON. Fix the previously unused `max_cycle_ms`.
- Add offline tests for baseline/extended sequences, state-failure isolation, bounded termination, allowlist rejection, timing statistics, database isolation, ownership confirmation and absence of metadata discovery. Initialise the separate acceptance database once before the two device workers to avoid a schema-initialisation race.
- Bounded physical acceptance was executed under separate operator authorization and exclusive ownership: 60 baseline and 60 extended cycles per device. State coverage rose from 0 to 100 % with no electrical failures; ARI remained near its baseline cadence, while Labor showed increased overruns at 1 s and warrants a separately reviewed configurable scheduler. Device-specific results remain in the local private acceptance databases/JSON and are not committed. No configuration, schema, operational-database, 0x06CC, CHINT, auxiliary or write change was made. Regression: see the release report.

## 0.4.3b1 — operating-state acquisition and internal DC bus investigation
- Establish the root cause of low state coverage: both devices are assigned `sofar_hyd_g3/0.2.0`, while `acquisition.acquire_cycle` appends the `0x0404/1` state read only for the explicitly assigned `sofar_hyd_g3_v03` catalogue. The definition exists in both catalogues and historical state reads succeeded 20/20 on each device; this is not a decoder, storage or firmware failure.
- Document that configuration alone enables 1-second state acquisition: assign `sofar_hyd_g3_v03/0.3.0-candidate2`; the AC/PV/battery sequence, device identities, serialization, raw-first storage and timestamps are unchanged. The private configuration is not modified here.
- Evaluate 1 s, 2 s and 5 s state cadences against stored latency and cycle-duration evidence. No production default is selected; 2 s/5 s would require a reviewed scheduler, because deferred reads create no persisted block and no schema change is permitted.
- Extend the offline analysis with explicit state statuses (`acquired`, `failed`, `measurement_unavailable`, `not_requested`), a separate last-known state with fresh/stale counts and a 60 s research freshness heuristic, and documentation that historical deferred versus not-requested reads are indistinguishable and never inferred.
- Review `0x06CC` `Voltage_Bus`: the existing versioned `sofar_g3_aux_122_research` definition, V1.22 row 232 source, stored mask `[0, 504, 1, 65535]` (bit 12 set) and stored words `[6843]`, `[6698]`, `[6896]` are documented. Values are consistent with an internal DC bus but are not independently validated; no new request is activated.
- Prepare separate bounded physical acceptance procedures for operating-state acquisition and for `0x06CC`; neither is executed. No physical requests, writes, schema changes, UI or persistence changes.
- Regression: see the release report.

## 0.4.3b0 — operating-state-dependent analysis and counter continuity
- Extend the offline consistency analysis with operating-state-conditioned evidence: `0x0404` is mapped only for the documented code 2 (grid-connected); other codes stay `unknown_code_N` and missing state stays `state_not_observed`, never carried forward or inferred. State and electrical values are grouped by the same cycle only, with response/request alignment offsets and explicit tolerances reported.
- Add absolute-active-power bins (exact 0 W, >0–10, >10–50, >50–100, >100–250, >250–500, >500 W) with positive and negative directions separate. Per state category, phase and direction report count, coverage, voltage, current, apparent power, non-active magnitude (VA), signed PF and absolute PF with min/max/median/RMS/percentiles. Known-state cycles from the earlier `0x0484/42` layout are included only as layout-labelled diagnostic bins, never pooled with mask-qualified metrics or energy integration.
- Investigate the observed low-power current floor: the zero-power median current is compared with the 0–10 W positive median and a high-power median when available, using explicit **research heuristic** parameters (15 % median tolerance, at least 10 observations per bin; not manufacturer specifications or physical thresholds). The analysis reports an observed floor in the analysed interval; it does not perform a statistical equivalence test and does not verify temporal persistence beyond that interval. No physical cause is inferred. Physical phases are counted once even when assessed in two register layouts.
- Add total-Q transition analysis: every adjacent value change is exported with exact measurement/block/cycle IDs, timestamps, mask status and neighbouring active/apparent power, battery power, PV power and state category. Phase Q is never inferred from total Q, and zero total Q is not treated as measurement failure.
- Add reproducible operating segments by state category and catalogue/decoder identity, with gap tolerance, missing/failed block counts and alignment tolerances. Unknown states remain unknown.
- Counter continuity: a UTC acquisition-date change is a **diagnostic** boundary indicator only (`daily_boundary_status: "diagnostic_utc_date_comparison_not_confirmed_inverter_reset"`, `confirmed_inverter_local_reset_boundary: false`), the inverter reset timezone remains unresolved, and every endpoint result reports `continuous_increment_verified: false`. The web API now inspects intermediate observations and reports resets, failed reads and incompatible identities, without rewriting historical catalogue identities.
- Add analysis version/methodology, device firmware/catalogue/decoder identity, eligibility classification and anomaly references to the machine-readable exports. No physical requests, database migration, eligibility or visualization changes.
- Regression: see the release report.

## 0.4.3a1 — electrical consistency analysis integrity correction
- Correct the offline analysis apparent/non-active layer: report `P/(U·I)` (signed) and `|P|/(U·I)` (absolute) as separate statistics so absolute ratios cannot show negative percentiles, label the unsigned non-active magnitude in **VA** (Q remains var), compare `abs(P) > S`, keep positive and negative inconsistencies separate, preserve their measurement/block/cycle IDs, raw words, timestamps, values and catalogue/decoder identities, and never clamp. A negative nonactive radicand now returns **unavailable** instead of `sqrt(max(0, …))`; zero apparent power, zero current and nonzero power with zero apparent power are explicit categories with no division. Valid and measurement-qualified input counts are reported separately, and Labor's mask-unsupported phase values remain diagnostic-only.
- Use the original decoded `response_received_at` for energy integration, report request-start and response-received acquisition offsets separately, and exclude failed AC requests, cycles without blocks, incomplete measurements, legacy AC layouts and duplicate AC blocks from integration. Coverage always includes cycles without recorded blocks.
- Validate measurement context (block/cycle/device, expected block name, address range) before use, refuse to overwrite duplicate `(cycle, measurement)` identities, and require capability-mask self-bits (`base+0..base+3`) before interpreting individual bits.
- Add a shared counter comparison policy (`ari_sofar.counters.compare_counter_endpoints`) used by both the web API and the analysis: series are split by catalogue/definition/decoder/unit identity, and resets, daily boundaries, failed observations and invalid intervals close a segment without counting an increment. Mixed catalogue versions, intermediate resets and daily boundaries are reported explicitly.
- Load every device report from one read-only snapshot and emit machine-readable anomaly exports (`--anomalies`, or `<output>.anomalies.json`) containing the complete, reproducible records.
- Distinguish fixed engineering-unit scaling from dynamic CT/PT correction in the CHINT research: the catalogue stores only the fixed factors, `UrAt` already encodes its ×0.1, and primary-side formulas are applied once. Installed ratios and firmware ratio behaviour remain unresolved. The communication conclusion is an evidence-supported negative ("no documented and applicable mechanism found"), not a claim of impossibility.
- Reuse the accepted integration and mask functions; production eligibility, integration window, acquisition schedule, schema v7, device identities and UI behaviour are unchanged. No physical requests.
- Regression: see the release report.

## 0.4.3a — CHINT communication research and offline consistency
- Investigate the SOLARMAN V5/inverter route to the CHINT DTSU666: frame type `0x02` is the inverter tunnel (not an equipment-category selector); changing it or the Modbus slave ID does not cross the inverter's separate meter RS485 bus. No documented inverter/logger proxy, cached meter register or frame category was found. The only evidenced route to raw CHINT registers is a separate meter-side RS485 master, which is not implemented and remains for v0.4.3 after wiring/ownership review. No physical requests were made.
- Review and extend the isolated CHINT research catalogue (`0.1.0-candidate2`, 32 definitions): keep the documented phase/line voltage, current, active/reactive power, PF, frequency and four-quadrant reactive-energy definitions; add active-energy totals `0x101E`/`0x1028`, meter software version `0x0000`, wiring mode `0x0003`, CT ratio `0x0006` and PT ratio `0x0007`. The manual's register table is explicitly **secondary-side** data, so every definition records the primary-side factor (`× IrAt`, `× UrAt × 0.1`); PF and frequency are dimensionless/unscaled. The manual documents ABCD high-byte-first. No apparent-power register exists in the table (`0x2022–0x2028` is absent) and none was invented. Active/reactive power sign mapping and the installed ratios remain unresolved; no primary-side value is claimed.
- Remove the duplicated unreachable F32 branch from `decode_auxiliary`; reject non-finite scales, non-finite F32 values and non-finite scaled results while preserving `documented_unverified` semantics. Add tests for positive/negative values, high-word-first order, signed zero, NaN, infinities, wrong counts, invalid words, invalid scales and overflow.
- Add a read-only offline consistency utility (`scripts/analyze_electrical_consistency.py`) for persisted SQLite evidence: phase-sum vs reported totals (including Labor's mask-contradictory values as diagnostic observations), mask status, U×I, |P| vs S, nonactive eligibility, total Q variability, value grid, acquisition offsets, missing/failed cycles, signed energy integration, stored counter increments, cycle cadence and a diagnostic AC/DC residual. It reuses the accepted `integrate_signed_energy` and `mask_supports` functions, opens the database read-only, labels devices positionally and never promotes contradictions or labels residuals as losses. A synthetic-database test proves read-only behaviour and reproducibility.
- Store and display the Labor mask-unsupported per-phase active power consistently: the value and original word remain in evidence and the API (`capability_status: unsupported`), while the matrix cell renders `—`; the capability-mask policy text and a browser regression now describe that separation of evidence retention, display and calculation eligibility.
- Synchronize README/architecture/capability-mask/local-coverage wording with the accepted v0.4.2 baseline and the research additions; distinguish register accessibility, declared capability, decoding validity, documented semantics, arithmetic/observational support, independent physical validation and calculation eligibility. The coverage matrix no longer implies that meter-side rows are inverter-mask registers.
- Regression: see the release report. No commit, push or release tag; v0.4.2 tag unchanged.

## 0.4.2 — measurement-source architecture and battery direction
- Document the complete local measurement-source architecture: inverter internal AC, the inverter's PCC registers, external meter/CT source selection, BMS, energy counters and logger transport. The V1.22 protocol and the 2021 protocol are both used as evidence.
- Read the documented `0x1060` PCC sample mode and `0x1062` CT ratio on both inverters (FC03, one request each, operator-authorized). **ARI: mode 1 = power meter; Labor: mode 0 = not used; CT ratio 40 on both.** The operator confirms both installations use identical CHINT DTSU666 meters: mode 0 is inverter configuration, **not** evidence of physical meter absence or communication status. `0x1060` answered although its mask bit is clear (third confirmed contradiction). No meter manufacturer/model/address/status register exists in the inspected protocols; automatic meter identity is not supported by this interface.
- Inspect the documented grid/CT measurement words already present in the `0x0480/62` block: `0x04B0–0x04BC` (L1N/L2N voltage, CT currents, line voltages) are **zero in every stored sample** and mask-unsupported. No PCC phase-voltage source exists, so PCC phase S/N/PF remain unavailable and inverter voltage is not substituted.
- Correct the reported-PF interpretation: `0x04BD` **is** documented as total PF in V1.22 (the 2021 protocol leaves it empty); the constant `−1.000`/`−0.999` is consistent with a default/placeholder or unity displacement PF and remains unresolved. It is never used as a measurement input.
- Validate battery power/current direction from the 2021 protocol (`0x0605/0x0606`: charge positive, discharge negative) and stored observations (SOC, lifetime counters). The Battery panel now states the documented convention and shows a compact Charging/Discharging/Idle direction; stored signed values are unchanged.
- Add `candidate5` with the `0x1062` CT-ratio definition and a research inventory for the documented `0x04B0–0x04BC` candidates; include both in the coverage matrix. No live acquisition catalogue was silently rewritten.
- Add a separate CHINT DTSU666 research catalogue (26 IEEE-754/F32 definitions, high word first) for phase voltages/currents, active/reactive power, PF, frequency and four-quadrant reactive energy. It is not assigned, not read-authorized and outside the inverter address space. No documented inverter/SOLARMAN forwarding of meter-register requests was found; meter-side development is reserved for v0.4.3.
- Expose the stored PCC source observation in `/api/v1/devices` and the existing Device details / PCC matrix header. No repeated polling of the mask-exception register.
- Regression: 179 passed.

## 0.4.1 — extended battery topology, metadata integrity and scheduling
- Fix a confirmed metadata-integrity defect: battery capacity could combine a module identity and a pack layout from different discovery snapshots, and a stale calculation could look current. Capacity inputs now come from one completed snapshot with per-input snapshot IDs, timestamps, catalogue/decoder identities and explicit `current` / `last_known` / `stale` / interrupted-refresh states. A newer refresh without capacity inputs keeps the last-known value labelled as such.
- Acquire the documented online-group bitmap `0x9022` and the read-only served-pack block on both inverters, without any selector write. `0x9022` answered although the acquired BMS mask declares its bit clear; it is a group bitmap, not a module count.
- Acquire the battery-configuration block (charging/undervoltage/minimum-discharge voltage, maximum charge/discharge current, configured Ah, rated voltage, cell type, off-grid recovery buffer) and the lifetime battery charge/discharge counters.
- The configuration profile reports 200 Ah and 450 V on both devices, which contradicts the installed 2 × BTS 5K modules and the 10.24 kWh reference. It is therefore **not used** for nominal energy; the module-profile calculation remains the nominal candidate. The configuration values are shown as unresolved configuration evidence.
- Served-pack results: one pack was served before and after the sequence on both devices. ARI pack values are internally consistent (remaining ≤ full); Labor reports remaining > full-charge capacity, so its pack values are marked unresolved and not attributed. The pack-level cycle counter matches `0x060A` on both devices.
- BMS status word `0x10000000` on ARI and `0x00000000` on Labor stayed unchanged across nine completed snapshots (~1.5 h). Bit 28 remains uninterpreted; zero is not reported as alarm-free. BMS version codes 10033/10012 remain unresolved and are shown as codes.
- Replace the fixed 250 ms metadata margin with a latency-aware reserve based on the p95 of recent auxiliary responses (50 ms safety, capped at 600 ms). Electrical acquisition keeps priority; a slow-response budget defers metadata before any request.
- Present online groups, configured limits, configured capacity (unresolved), lifetime counters and the served-pack table in the existing Battery information section with provenance and freshness. The primary battery panel continues to show the module-derived nominal capacity and identification.
- Refine the duplicate-owner startup message to identify a *possible* local owner (pid/command) rather than a confirmed lock holder. No process is terminated and no lock is removed.
- Reactive-power and PCC investigation: no additional local Q, meter voltage or PCC phase-voltage source was found in the reviewed protocol revisions and implementations; unavailable quantities remain unavailable. The Labor mask contradiction policy is retained pending independent physical validation.
- Regression: see the release report.

## 0.4.0 — physical BMS discovery, battery metadata and capacity provenance
- Add an opt-in, mask-gated BMS/battery metadata path to the existing per-device electrical worker: one reviewed FC03 request per completed cycle, no writes, no selectors, no second connection. A failed or silent BMS mask is not retried every interval.
- Add an additive candidate4 auxiliary catalogue (BMS `0x9000`, module string, version, cell type, pack layout, alarms; battery block/cycle/totals) and extend the reviewed allowlist without changing stored evidence.
- **Physically read on both inverters:** BMS mask, module string `BTS 5K`, BMS version, cell type, pack layout `0x0201`, alarm words, battery block mask, cycle count, battery totals mask and total SOC/SOH. All reviewed mask-supported items answered; `0x066A` was mask-declared unsupported and not requested.
- Derive a **calculated documented-candidate** nominal capacity of 10.24 kWh (2 × BTS 5K × 5.12 kWh datasheet value), separate from the optional configured reference and from usable energy. No instantaneous voltage or SOC is used.
- Preserve original words for every BMS/battery read with catalogue/decoder identity, timestamps, latency and unresolved encodings. Bit 28 of the device_1 alarm word is not interpreted; zero is not reported as alarm-free.
- Correct the mathematical documentation: PF = P/S is undefined only at S = 0 (at P = 0 it is 0); N is unsigned non-active magnitude; √(P²+Q²) is a P/Q vector magnitude, not automatically RMS apparent power. Keep public API identifiers and label the calculated quantity explicitly.
- Add independent capability-mask vectors and document the observed mask/register contradictions; keep mask-unsupported rows suppressed but expose their original word. No mask bit or stored word is rewritten.
- Populate the existing Device details and Battery information disclosures with equipment-reported BMS/battery values and the capacity derivation; keep the accepted layout. Battery history now hides irrelevant phase selectors and names battery samples as Battery rather than Total.
- Accept trailing NUL padding in ASCII definitions only; embedded non-printable bytes still stay unresolved. Config gains optional `bms_discovery`; `installation_description` remains preferred over the deprecated `experimental_configuration` alias.
- Emonio comparison remains an optional, separate development procedure. The runtime has no Emonio dependency and never substitutes external values for SOFAR measurements.
- Show the calculated nominal capacity in the Battery panel with calculated/provisional provenance, list the optional local reference in Battery information, display the discovered module identification, and add a compact SOC bar. The power-direction warning is unchanged.
- Present discovered battery information without `raw`/`text`/`bitmask` suffixes: Battery identification, BMS version code, unresolved cell type, provisional pack layout with hexadecimal original, and BMS status words as hex plus set bits. Unknown bits are never reported as faults. Expandable diagnostics retain original words, timestamps and catalogue/decoder identity.
- Make `pyproject.toml` the single version source via installed package metadata, add `/api/v1/version`, and populate the header from the running backend. All responses are `no-store`, so an updated frontend cannot be served from an older cached bundle.
- Replace the startup traceback on a duplicate local acquisition owner with a concise message naming the device and, when available from `/proc`, the owning process. No process is terminated and no lock is removed; the success banner is printed only after ownership and server binding succeed.
- Hide the AC measurement-location control outside the AC domain and remove the duplicated "Battery · Battery" wording from the battery sample inspector. Measurement selection and energy calculations are unchanged.
- Regression: see the release report. Physical acquisition is limited to the operator-authorized sequence; no per-pack cell data, selector write or independent electrical validation is claimed.

## 0.3.9 — reactive power investigation and stored-evidence coverage
- Investigate every requested Q, PF and reported-S register on both inverters from the **already stored** read-only evidence: acquisition inclusion, samples, original words, signed range, distinct values, zero frequency, time variation, mask status, decoder/storage status and viewer visibility. No new acquisition session, request, selector or write is started.
- Confirm that per-phase Q, PCC Q, reported apparent power and per-phase PF return the original word `0x0000` in every sample and are declared unsupported by each device's static AC capability mask; this is a device/firmware exposure limit, not a decoding, storage or API defect. Only device_1 total inverter Q (`0x0486`) is exposed (7 distinct signed values, 10 var resolution).
- Identify `0x04BD` as a constant negative near-unity word (`−1.000`/`−0.999`) across import, export and zero power; keep it as unresolved evidence and never as a measured PF.
- Correct a confirmed defect: the single-cycle endpoint derived ΣQ, ΔQ and P/Q-derived apparent power without annotating the response mask, unlike `latest` and the calculated series. Both now withhold the same quantities and a regression test covers it.
- Add `raw_word` per catalogue definition to `ac_capability`, so a declared-unsupported row shows its original word in the measurement tooltip; a nonzero word against a zero mask bit is stated explicitly as an unresolved contradiction rather than hidden.
- Add a private per-register evidence report script (`scripts/analyze_ac_evidence.py`), and document the investigation, battery/BMS coverage, per-device firmware matrix, bounded acquisition plan and independent Emonio validation procedure.
- Report the unresolved capability-mask semantics found on device_2 (declared-unsupported per-phase active power still returns words consistent with the reported total). No mask bit, stored word, sign or derived value is rewritten.
- Regression tests run against synthetic data and stored evidence only; no live-device validation, sign-convention proof or per-phase Q/PF availability is claimed.

## 0.3.8 — responsive measurement workspace
- Allow the main document and science workspace to grow and scroll instead of clipping the plot, history chart or sample inspector inside a fixed-height desktop grid.
- Size plot/readout and chart/inspector arrangements from their own panel widths; reserve a readable history-chart height and keep the footer after document content.
- Give P/Q axis labels SVG breathing room, retain equal axes and establish a ±50 W/var automatic minimum from the documented 10 W/var register increment. Expand immediately, contract after three quiet updates, and keep manual limits unchanged.
- At P=Q=0 report an undefined angle and Origin; identify each signed axis separately. Measurement values, masks, acquisition and historical evidence are unchanged.
- Align Battery disclosure typography with the instrument and keep full header firmware value and provenance available in its tooltip.
- Validate geometry with synthetic Chromium viewports at 1920×1080, 1680×900, 1600×900, 1366×768, 1280×720, 1024×900, 960×960 and 768×1024, plus expanded disclosures and simulated page zoom. No live-device or actual browser-chrome fullscreen validation is claimed.

## 0.3.7 — opt-in, read-only equipment information discovery
- Permit omission of manually configured device metadata and stop interpreting battery capacity from free-form installation descriptions. Explicit local capacity remains a labeled reference; no BMS capacity is claimed.
- Add an optional device-assigned candidate3 identity plan: one reviewed, mask-gated FC03 request per completed electrical cycle when there is schedule slack, at startup/reconnect and at a low-frequency interval. Original words and decoder/catalogue provenance remain in the auxiliary evidence tables; partial sequences remain interrupted.
- Add schema v7 additive discovery lifecycle status, sanitized latest successful metadata summary with timestamps, stale and serial-reference disagreement indicators, and expandable battery availability details. The device panel separates previously acquired provisional values from local references.
- Add a complete catalogue-derived coverage matrix generator and 0x9000 BTS **research-only** definitions; no new BMS physical requests, pack selectors, writes, cloud access or logger connection are introduced.
- Physical applicability and safe request duration must be checked on each installation; no live hardware validation is claimed by this release.

## 0.3.6 — measurement consistency and instrument presentation
- Keep three reported inverter/PCC phase groups in independent columns; move inverter S/N/PF calculations beneath their co-located inputs. PCC phase voltage has not been identified, so no PCC phase S/N/PF is derived.
- Exclude mask-declared unsupported AC rows from latest-cycle and historical calculated-series inputs, including reactive sums, differences and total P/Q comparisons, without changing stored decoded zeros or register evidence. Reported totals remain independent.
- Present configured battery capacity without directional formatting, group battery status, clarify candidate PF and asterisk notation, and omit internal cycle UUID from the main footer.
- Add numerical equal-scale P/Q axes, stable display-only automatic range, correct on-axis classifications, and a compact responsive plot/readout. Signed power evidence and geometric clipping remain separate.
- Present independently integrated sample-derived energy per series with a common display unit, explicit coverage and missingness; clarify plotted-point count. Stored energy, exports and integration algorithm remain unchanged.
- Synthetic Chromium layout/interaction checks at 1920, 1600, 1280, 1024, 960 and 768 px (plus 1366/390/320); no physical PCC voltage applicability or live hardware sign validation is claimed.

## 0.3.5 — graphical refinement
- Keep the quadrant diagram and its selected-phase P/Q/S/N/PF/angle readout visible without an internal scrollbar; improve axis contrast and label size while preserving equal P/Q scaling and expandable evidence.
- Identify the calculated angle as `atan2(reported Q, reported P)`, never a measured voltage-current phase angle.
- Use compact solid discrete history markers with enlarged selection, concise phase legends and channel-ID tooltips; preserve gaps, timestamps, signed values and individual point identity.
- Group history controls into stable context/quantity/phase and window/range/navigation rows; prioritize timestamp, selected quantity, phase values, location and communication validity in the inspector. Detailed provenance remains expandable.
- Synthetic Playwright screenshots inspected at 1920×1080 and 1366×768; no live logger validation.

## 0.3.4 — visualization quality restoration
- Restore a large centered four-quadrant coordinate system with equal P/Q scaling, single-phase selector, optional manual scale and concise location-specific engineering readout; move register and capability evidence behind an expandable section.
- Show active-power-only geometry when signed Q is unavailable, without claiming a quadrant, angle or reactive zero. Suppress unsupported register values in the main measurement panel while retaining raw/decoded evidence in storage and tooltips.
- Keep coincident L3/history samples visible with concentric phase markers without shifting timestamps or changing evidence values.
- Inspect the ARI Emonio Viewer design proportions as reference only; implement SOFAR markup/styles/plot independently, without copying reference code.
- Synthetic Chromium visual scenarios at 1920×1080 and 1366×768; screenshots kept outside Git. No live hardware acceptance is claimed.

## 0.3.3 — viewer regression repair
- Repair frontend phase/total register IDs: retain provisional inverter phase PF, display reported PCC phase PF once, and show reported PCC total apparent power without inventing a PCC total PF.
- Keep inverter-derived unsigned non-active magnitude (VA) out of PCC vectors; show reported PCC PF from stored measurements and omit physical vectors for capability-declared unsupported Q.
- Keep historical Q capability labels tied to each sample's own raw AC block, with unknown when the mask was not acquired; preserve reported decoded values.
- Validate all eight JavaScript modules as ES modules and exercise real Chromium initialization, channel mappings, device switching, visualization, history controls and read-only drawers against synthetic persisted evidence. No physical hardware acceptance is claimed.

## 0.3.0 — research foundation (not full milestone acceptance)
- Add separate versioned auxiliary register candidates and source-specific decoders, capability-masked bounded FC03 investigation, additive schema-v6 raw-first auxiliary snapshots and read-only snapshot/comparison endpoints.
- Add opt-in per-cycle inverter operating-state acquisition and an exact adjacent-cycle observed-transition API; the old live catalogue and three-block schedule remain unchanged unless the new catalogue is explicitly assigned.
- Add compact, read-only SETTINGS/ENERGY drawers for persisted snapshots, evidence, comparisons and observed daily counter increments. Browser refresh only requeries SQLite; it cannot start a physical request.
- Document protocol ambiguities and user-reported On Grid isolation experiment without treating either as local proof of physical cause.
- Incomplete milestone: persistent auxiliary scheduling, broader battery/firmware interpretation, validated comparable semantics and live transition capture still need work; do not treat this version label as hardware acceptance.

## 0.2.1
- Refine the existing workstation with compact AC/PV/battery history controls, simultaneous phase/reported-total plots, stable pinned sample identities, bounded newest-first pagination and incremental live retrieval.
- Add manual/automatic vertical scaling, visible zero and missing-evidence markers, phase-consistent SVG vectors/legends, and an expandable exact-provenance inspector.
- Centralize engineering-only display formatting; preserve exact stored and exported values. Mark unexpected calculated PF without clipping or correcting it.
- Correct energy coverage to the complete requested interval, distinguishing zero coverage from zero energy, with leading/trailing gaps and channel-specific failures.
- Consolidate CLI/web exports through one bounded serializer with complete raw provenance and explicit response/request timestamp filtering. Historical catalogue definitions are never silently substituted.
- Retain SQLite schema v5 and function-03-only acquisition.

## 0.2.0
- Add a single-owner local aiohttp research service with independent persistent acquisition workers, bounded WebSocket notifications and versioned read-only SQLite API.
- Add independently implemented ARI-style native HTML/CSS/JS workstation: device selection, signed phase/PCC/PV/battery evidence, SVG P/Q vectors and discrete historical samples with exact provenance inspector.
- Add raw-word, catalogue, diagnostics and export utility drawers; backend-only derived quantities and gap/failure-aware signed energy calculation.
- Add additive schema-v5 history indexes without rewriting evidence; keep CLI acquisition/export and v0.1.2 transport unchanged.
- Add synthetic API, database-compatibility, security and Chromium interaction tests (72 passing offline tests total). Document the source-available Emonio reference licensing and cross-workstation ownership limitation.

## 0.1.2
- Serialize diagnostics, connections and teardown through bounded local channel locks; classify coordination errors separately and reconnect after all-block failures without double-counting reporting exceptions.
- Audit and repair historical provenance metadata in transactional schema v4 using complete-word, full-range, device/cycle and unique-match checks; never rewrite measurement evidence.
- Exclude explicit acquisition failures from linear signed energy interpolation and record exclusion reasons; improve freshness lookups, last success/failure and semantic uncertainty diagnostics.
- Preserve malformed response words in raw CSV/JSONL, remove misleading unmapped JSONL data and correct decoded CSV labels.
- Isolate invalid device entries and unsafe duplicate enabled channels without blocking independent configured devices.
- Verify 59 offline tests, copied operational database migration and simultaneous read-only 60-cycle acquisitions on both configured inverters.

## 0.1.1
- Persist raw blocks before decoding; separate communication, decoding and local storage outcomes and retain block-linked provenance.
- Consolidate polling through the worker engine with bounded attempts, persistent sessions, channel serialization and visible reconnect failures.
- Validate catalogue structure, per-device catalogue compatibility, data freshness states and explicit gap-aware signed energy integration.
- Add additive schema-v1/v2 to v3 migrations, provenance-rich incremental decoded exports, and complete raw CSV/JSONL exports.
- Sanitize the tracked lab fixture and ignore private configs, database variants and private exports.
- Add deterministic offline coverage for failure injection, shared-database concurrency, migration, exports, catalogue rejection, and energy gaps/zero crossings.

## 0.1.0
- Initial read-only acquisition, TOML device registry and register catalogue, SQLite evidence storage, decoder, CLI, documentation, and offline tests.
