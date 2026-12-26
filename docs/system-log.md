# System Log · persistent real-time operational console

The System Log is a read-only, persistent, real-time operational console inside
the ARI SOFAR Viewer. It centralizes application, communication, inverter,
control, battery/BMS, meter/PCC, fault/protection, acquisition, gateway/transport
and storage events without replacing the existing measurement panels,
Measurement history workspace, Activity Log drawer or immutable audit chains.

Authoritative code: `src/ari_sofar/control/system_log.py`,
`src/ari_sofar/web/application.py`, `src/ari_sofar/control/api.py`,
`src/ari_sofar/web/frontend/js/system-log.js`,
`src/ari_sofar/web/frontend/css/system-log.css`,
`src/ari_sofar/web/frontend/js/api.js`, `src/ari_sofar/web/frontend/index.html`,
`src/ari_sofar/web/frontend/js/app.js`, `src/ari_sofar/devices.py` and
`config.example.toml`.

Opening, filtering, pausing the browser display, clearing visible rows,
copying or exporting never sends a physical Modbus request, never writes an
inverter setting and never deletes stored events, audit records or measurement
evidence.

## 1. Architecture and reuse

The working tree already contained the read-only Activity Log over the
hash-chained control audit, physical-command audit and independent observed
measurement evidence. The System Log extends that implementation rather than
competing with it:

| Layer | Source | Storage / behaviour |
|---|---|---|
| Existing control/physical audit | `control_audit_events`, `physical_audit_events`, `physical_commands` (existing hash chains) | Read directly at query time; mapped to structured System Log events, never duplicated into another audit store |
| Observed inverter/fault/config/BMS transitions | Persisted measurements and auxiliary snapshots | Derived read-only from stored rows and exact timestamps; failed/missing observations never invent states or clearances |
| New operational events | Application, acquisition, communication, gateway, storage and log bridge | Written to a small dedicated SQLite store `ari-sofar-system-log.sqlite` beside the measurement/control-audit stores |
| Live delivery | In-process bounded WebSocket queues | `/ws/v1/system-log` sends stable event/update/status messages; browser recovery uses bounded HTTP catch-up |
| Retained remote sources | Omarchy local-acquisition EventLog (including hash-chained PCU selector write/restoration audit projections), autonomous EMS controller EventLog, gateway/command audit and Viewer/device communication evidence | Projected read-only at query time into the System Log response/export; **not duplicated** into another event store. Retained history is recovered with bounded multi-page sequence cursors (explicit cap/gap reporting). A bounded RAM cache records first-seen reception timestamps and polls at a bounded cadence for live clients; reception metadata is explicitly RAM-only between Viewer restarts |
| Recording pipeline | Bounded queue + background writer thread | Acquisition, transport, control and measurement persistence never wait for log storage or slow browsers |

The dedicated operational store is necessary because new runtime events have no
existing durable home, must use bounded operational storage, and must never be
mixed into the hash-chained control audit (which is never auto-pruned) or the
measurement retention window. By default its temporal retention inherits the
existing `retention_hours` value (six hours on the experimental systems) and an
optional `system_log_max_size_mb` budget (default 50 MB) covers the combined
SQLite main, WAL and SHM files. It contains only one table, `system_log_events`,
with `system_log_schema_info` version 1, indexes on time, device, severity,
category, source and aggregation key. It is **not** a second audit store, does
not duplicate measurement records and does not change the measurement database
schema v9.

## 2. Event model

Every event exposes the following stable fields (optional fields remain null):

`event_id`, `timestamp_utc`, `observation_timestamp`, `ingestion_timestamp`,
`device_id`, `device_name`, `severity`, `category`, `source`, `event_type`,
`message`, `previous_value`, `requested_value`, `observed_value`, `unit`,
`register_address`, `register_hex`, `function_code`, `verification_status`,
`session_id`, `correlation_id`, `evidence_reference`, `provenance`,
`provenance_label`, `metadata`, `details`, `occurrence_count`,
`first_occurrence_utc`, `last_occurrence_utc`, `aggregation_key`.

Timestamps are persisted as UTC ISO-8601. Operator display uses local browser
time with millisecond precision and date separators when the local calendar day
changes; the exact UTC timestamp is shown in the row tooltip and details pane.
Events sharing a timestamp are ordered by stable event ID. Exports retain UTC.

### Severity

| Level | Meaning | Visual treatment |
|---|---|---|
| `DEBUG` | Detailed diagnostics; hidden by default in the UI | Muted neutral |
| `INFO` | Normal operational events and state transitions | Blue/accent |
| `SUCCESS` | Verified action, restoration, recovery | Green/good |
| `WARNING` | Recoverable problem, degraded communication, abnormal condition | Amber/warning |
| `ERROR` | Failed operation, communication failure, rejected/failed command | Red/danger |
| `CRITICAL` | Serious failure, unresolved situation or critical protection evidence | Strong red with emphasis |

Severity is always shown as readable text as well as color. Python logging
levels map to this vocabulary; `SUCCESS` is represented as a successful event
outcome with an appropriate underlying level.

### Provenance

`provenance` distinguishes `inverter_reported`, `bms_reported`,
`meter_reported`, `operator_action`, `application`, `transport`, `gateway`,
`derived_state_transition` and `existing_audit_record`. Inverter/BMS/meter
rows are reported register evidence; application events are monitoring
software observations; transport/gateway events describe the local link; derived
state transitions are detected from periodic readback. The System Log never
claims access to internal inverter firmware logs. Observed changes carry the
observation timestamp and `physical_transition_time: null`; they are not
presented as exact physical transition instants and causality between
independent events is never inferred.

## 3. Event categories and actual source coverage

| Category | Currently observed / recorded | Source examples | Current limitations |
|---|---|---|---|
| System | Application startup/shutdown, version, configuration loaded, storage ready, EMS startup/failure, service recovery-related startup state | `MonitorRuntime`, Python log bridge | Configuration-parse errors before runtime start are not persisted because the application store is not ready; CPU/memory resource limits are not sampled |
| Communication | Connection established/interrupted/restored, timeout, Modbus exception, CRC/protocol failure, invalid response, transport failure, identity verified/mismatch, degraded cycles, stale telemetry and fresh recovery | Per-cycle block outcomes, startup errors, logging bridge | Raw wire frame capture is not logged on every cycle; repeated noise is aggregated; unexpected-response details depend on existing transport error text |
| Inverter | Operating-state transitions with documented code 2 as grid-connected and unknown codes preserved; grid connect/disconnect; observed operating-mode, mode/config and selected register changes | Persisted `inverter_operating_state` and auxiliary snapshots | Other state codes are preserved numerically because only code 2 has an authoritative local interpretation; status-bit transitions not represented by existing decoded observations are not manufactured |
| Control | Session requested/completed, proposal, review, requested/transmitted command outcome, verified readback, failed/rejected/unverified command, restoration, reconciliation, authorization grant/refusal/revocation, historical supervised charging-preset started/stage/cancel/completed/failed events (presets removed in §9.27; mapping retained for preserved audit history), observed parameter changes | Existing control/physical audit + mapped Activity events + API authorization outcomes | Proposed/requested/reviewed/transmitted/acknowledged/verified/rejected/restored/uncertain are distinct; historical preset stage completion/outcome maps to `control_preset_*` events; acknowledged alone is never labelled verified; no physical write path is added |
| Battery / BMS | BMS communication established/lost/restored, alarm-register changes/clearance, protection-word changes, reported charge/discharge current-limit changes | Auxiliary `bms_realtime`, `bms_alarms`, `battery_current_limits` outcomes/raw words | Bit meanings for alarm/protection words remain unresolved and are preserved raw; internal BMS permissions/decisions are never inferred from power or limits; continuous SOC/voltage/current samples are intentionally not logged |
| Meter / PCC | Passive meter capture session started/stopped (when a passive meter interface is configured), PCC source-mode and CT-ratio observed changes, meter-related fault words mapped to `meter_pcc` | `meter_queries` metadata and auxiliary `pcc_source`/fault snapshots | Physical CHINT wiring, native meter register traffic and availability are not observable without a configured passive capture/interface; PCC sample mode is a configuration readback, not meter presence proof |
| Faults & protection | Newly asserted known faults (`ERROR`), unknown active bits (`WARNING`), cleared faults/warnings (`SUCCESS`), original address/bit/fault ID/name/description/map version | Persisted `diagnostics_fault_status` snapshots | Missing or failed fault observation never clears a fault; firmware fault-map applicability remains explicit; unsupported/unacquired fault words are not assumed clear |
| Acquisition | Worker started/stopped/unexpected failure, pause/resume request, persistent acquisition degradation, metadata/diagnostic/control-step failures, repeated storage failures | Runtime worker lifecycle, per-cycle failure counter, logging bridge | Scheduling deferral details are not currently persisted as operational events; only reviewed logs/outcomes are bridged |
| Gateway / transport | Gateway unavailable/timeout/busy/authentication/TLS/network failures, connection interruption/failure/recovery, quarantine/late-response errors, channel ownership/lock problems, transport startup failures; serial vs gateway vs snapshot vs SSH-tunnel vs Viewer failures are classified separately where evidence permits | Per-cycle block error categories, transport path/error text, `classify_transport_failure`, Viewer middleware | The separate gateway process internal log is not streamed; only gateway effects observed by Viewer/local acquisition and hash-chained command audit are integrated |
| PCU acquisition / commissioning | PCU investigation queued/completed/failed, selector inconsistency, restoration required, scheduler blocked/blocked reason, commissioning preflight/run/recover/refused/failed lifecycle events, and read-only projection of durable hash-chained PCU selector audit entries (write reservation before transmission, ack/readback/failure, restoration verification/failure with audit sequence/hash/prev_hash) | Retained Omarchy local-acquisition EventLog events and durable PCU selector audit journal (`pcu-dual-selector-audit.jsonl` / `pcu-commissioning-selector-audit.jsonl`, projected read-only into EventLog/System Log) | Routine successful routine PCU selections are intentionally not logged; raw selector captures remain in existing PCU evidence/commissioning results; historical pre-audit writes are not backfilled |
| Storage | Storage ready, schema migration/ownership failures, acquisition storage-write failures, measurement-retention failure/recovery, System Log writer/retention health | Runtime startup, logging bridge, retention monitor, recorder health | System Log storage failure cannot persist itself by definition; it is exposed as visible health/stream warning instead of recursive logging |

The System Log intentionally does **not** log every successful poll, every
register read, continuous voltage/current/power/SOC values, repeated unchanged
states, routine successful PCU selections, routine same-lease acquisition
renewals (retained remote renewals are compacted as DEBUG), routine WebSocket
updates, browser rendering or successful HTTP requests.

### Unified retained sources, identity and reception timestamps

* **Local acquisition and PCU events**: the Viewer reads bounded retained events
  from the configured Omarchy local-acquisition `/v1/events` endpoint through
  the existing authenticated loopback/SSH-tunnel client. Events carry source
  identity `Omarchy local acquisition` or `PCU acquisition` / `PCU commissioning`
  and stable source-specific IDs
  `omarchy_local_acquisition:<device_id>:<sequence>:<hash-prefix>`.
* **Autonomous EMS controller events**: read through the existing authenticated
  controller proxy `/v1/events` endpoint and projected with stable IDs
  `ems_controller:<sequence>:<hash-prefix>`, preserving the controller's source
  identity and raw details.
* **Gateway communication and command audit**: Viewer-observed transport/cycle
  failures are classified as `Serial`, `Gateway`, `Snapshot`, `SSH tunnel` or
  `Solarmann`/device failures as evidence permits, and the hash-chained
  control/physical command audit is mapped read-only at query time. The
  separate gateway internal process log remains explicitly reported as limited
  history (not streamed).
* **Presentation qualification**: successful communication recovery
  transitions are emitted as `SUCCESS`/`communication_restored` (not warnings);
  human-readable messages remove duplicated source prefixes and repeated
  exception-class wrappers while the complete technical error string remains
  preserved in expandable metadata/remote details. Bounded remote reads and
  rotated earlier history are classified as explicit `retention_boundary`
  notes (not live acquisition failures), and derived PCU source status shares
  the local-acquisition retention gap rather than duplicating it.
* **Occurrence vs reception**: `timestamp_utc` / `observation_timestamp` preserve
  the original source occurrence/observation timestamp (UTC). The separate
  `ingestion_timestamp` records first reception by this Viewer runtime. Remote
  retained events are projected without duplicating raw storage; while retained
  in RAM, the first reception timestamp remains stable across repeated queries.
  Events that occurred while the workstation/Viewer was offline are retrieved
  from the remote retained logs on reconnection/query, with their original
  timestamps.
* **Deduplication and gaps**: deduplication uses the stable source-specific event
  IDs above plus existing audit/derived IDs; repeated communication failures are
  consolidated by aggregation key and occurrence window with occurrence counts
  and first/last timestamps. The response carries `source_status` (available,
  unavailable, disabled, bounded limit, sequence gaps, pruned earlier history)
  and `history_gaps`; the Viewer shows a **Sources & gaps** panel and a status
  warning for unavailable/truncated history rather than silently presenting an
  incomplete log. Exports include every currently available source. Remote
  projection/reception metadata is labelled
  `reception_metadata_persistence=ram_only_between_viewer_restarts` in statuses
  and projected metadata/exports so restart limitations are not hidden.
* **Remote cursor pagination**: local-acquisition and EMS-controller
  `/v1/events` endpoints accept stable sequence cursors (`after_sequence`,
  `before_sequence`, `order=desc`) and suppress routine same-lease renewal
  logging. The Viewer on-demand full retained query and live delta polling page
  forward with bounded page/event caps (`12` pages / `10,000` events on-demand;
  bounded delta catch-up) and report `pagination.complete`/`truncated_reason`
  or explicit `sequence_gaps` instead of silently omitting rows. Any cap hit,
  duplicate/no-progress full page, sequence gap or pruned-earlier range remains
  explicit in source status and `history_gaps`. These remote endpoint changes
  require a separately approved Omarchy service restart; Viewer deployment also
  remains separately authorized.
* **Configuration-change comparison**: observed configuration transitions compare
  canonical decoded semantic values, ignoring scalar-vs-structured field/block
  wrappers and raw-word/unit metadata. Raw values/evidence remain attached in
  `metadata.raw_value_evidence` and `raw_words`; genuine decoded value changes
  still notify. Repeated communication failures and routine lease renewals are
  not inflated into new events.

### Control verification distinction

System Log mappings preserve the Activity Log/audit evidence:

* A physical command is `verified` only when transmission/acknowledgement and
  an immediate matching readback are both evidenced. If `result` claims
  verification without matching readback evidence, the System Log downgrades it
  to `unverified_readback` with `WARNING` severity.
* Refused/failed command events include their concrete blocker detail in the
  displayed message when the audit record provides it (for example the exact
  required measurement and capability/staleness classification) instead of
  showing only the generic `Preconditions not satisfied` phrase; the complete
  structured blockers remain in audit details.
* `failed`, `rejected`, `unverified/uncertain`, `requested`, `proposed`,
  `reviewed`, `restored` and `verified_readback` remain distinct
  `verification_status` values.
* Previous, requested and actual readback values, unit, register address/hex,
  function code, session, correlation ID, original activity/audit reference and
  original raw audit hashes remain attached.

## 4. Noise reduction and aggregation

Suppressible repeated problems (communication errors, failed acquisition writes,
retention failures, selected bridge warnings) use an explicit aggregation key
and a 10-second window. Repeats update one event with `occurrence_count`,
`first_occurrence_utc`, `last_occurrence_utc` and a readable
`(repeated N times)` message suffix, and are delivered to live clients as an
event update. Control actions, verification outcomes, restorations and
protection events are never suppressed. DEBUG logging is optional via the
severity filter and never enabled by default in the Viewer.

## 5. HTTP and WebSocket contracts

All existing host/origin/Basic-auth protections apply. Opening the System Log
or calling these routes performs no device request.

* `GET /api/v1/system-log` and `GET /api/v1/devices/{device_id}/system-log`
  return `system_log_v1` JSON: `read_only: true`, `events`, `pagination`
  (`page`, `page_size` ≤500, `total`, `total_pages`, `has_more`,
  `has_previous`), echoed `filters`, `devices`, `facets`, `history_truncated`,
  `source_status`, `history_gaps` and `health`. Source filters include the
  unified sources (`Omarchy local acquisition`, `EMS controller`,
  `PCU acquisition`, `PCU commissioning`, `Serial`, `Gateway`, `Snapshot`,
  `SSH tunnel`, `Viewer`, `BMS`, `Inverter`, etc.).
* Filters: `device`/`device_id` (`all`, configured IDs, or `system` for
  system-wide events), `severity` (comma-separated), `min_severity`,
  `category`, `source`, `search`, `session_id`, `start`, `end`.
* Incremental/historical cursors: `before` + `before_event_id`, `after` +
  `after_event_id`; `order=desc|asc`. Timestamps require timezone-qualified
  ISO-8601; invalid/reversed bounds return HTTP 400 and unknown devices 404.
  Retained operational-store filters, cursors and matching counts are applied
  in SQL before the bounded scan; derived observed events are date-bounded and
  newest-first. If a bounded scan omits matching history,
  `history_truncated: true` is reported rather than silently presenting an
  incomplete total.
* Export: `format=txt|csv|jsonl` applies the active filters to a bounded full
  result (maximum 5,000 events; larger or truncated requests return 400 asking
  to narrow the range). Machine exports preserve UTC timestamps; CSV prefixes
  formula-like cells (`=`, `+`, `-`, `@`, tab/CR) with an apostrophe to prevent
  spreadsheet injection.
* `GET /api/v1/system-log/health` returns inherited retention, size-budget,
  combined SQLite+WAL+SHM usage, queue/writer/stream health, stored event count
  and oldest/newest range. No POST route exists; POST returns 405.
* `GET /api/v1/storage/overview` (alias `/api/v1/system-log/storage`) returns
  the read-only `storage_overview_v1` report for four monitored databases:
  measurement, EMS research (`ari-sofar-ems.sqlite`), immutable control-audit
  and System Log. For each database it reports allocated main-file bytes,
  SQLite page/freelist reusable bytes and estimated occupied bytes derived
  from inexpensive page-count/page-size/freelist PRAGMAs (never dbstat),
  WAL/SHM bytes, combined filesystem footprint, configured retention policy
  and whether automatic pruning applies. It reports filesystem
  available/used/total capacity and the total monitored database footprint.
  Growth is separated into bounded in-memory observations of physical
  allocated-main-file growth (requiring sufficient elapsed observation time)
  and explicit logical-generation status (unavailable/not inferred from
  allocation); no persistent growth-tracking database or file is created.
  Insufficient observation history is reported as `collecting` or
  `unavailable` rather than extrapolated. When a database has a SQLite WAL
  header but no `-shm` sidecar, safe no-side-effect read-only SQLite opening is
  unavailable: file sizes are reported normally while occupancy is marked
  `unavailable` without creating sidecars or using immutable mode. The response
  preserves the existing compact fields, optional 50 MB System Log budget and
  safety flags, and adds actionable `warnings`/`storage_guidance` for low disk,
  reusable freelist pages, external/alternate backup destinations and
  operator-approved offline compaction (never automatic VACUUM). It never
  creates archives, backups, exports or databases and never deletes evidence.
* The System Log toolbar includes a **Storage overview** expandable read-only
  panel showing the same fields and refreshing while open, and a **Sources &
  gaps** panel listing each integrated source, retained event count/range,
  bounded-read state, sequence gaps/pruning and explicit unavailable-history
  notes. No POST route exists; POST returns 405.
* `WS /ws/v1/system-log` is a read-only stream: initial `status` message with
  contract/health, then `event`, `event_update`, `overflow` or `health`
  messages. Client text messages are ignored; no command or logging input is
  accepted. Each subscriber has a bounded queue; overflow drops an old queued
  message and notifies that client, and the browser requests a bounded HTTP
  catch-up. Slow/disconnected browsers never affect acquisition.

## 6. Persistence, retention and configuration

* Store: `ari-sofar-system-log.sqlite` alongside the configured measurement DB
  (same directory as the control audit DB base), WAL mode, schema version 1.
* Temporal retention: the System Log inherits the existing top-level
  `retention_hours` measurement-retention configuration; there is no separate
  retention-days key to duplicate or drift. System Log pruning deletes only
  `system_log_events` older than that window and never prunes or modifies
  `ari-sofar-control-audit.sqlite` or the measurement schema v9 DB. If
  `retention_hours` is absent (unlimited measurement retention), no temporal
  System Log cutoff is applied unless the operator configures one in future;
  the optional size budget still bounds operational storage.
* Storage budget: top-level `config.toml` key `system_log_max_size_mb = 50`
  (default 50 MB; positive number up to 102400 MB). Enforcement accounts for
  the combined size of `ari-sofar-system-log.sqlite`, `-wal` and `-shm`.
  When the budget is reached, the oldest operational events are deleted in
  bounded committed batches (temporal retention also deletes in bounded
  committed batches with a capped batch count), until the combined footprint
  fits; no immutable audit or measurement row is ever touched. The store uses
  SQLite WAL with
  `wal_autocheckpoint` and `auto_vacuum=INCREMENTAL` on newly created files;
  `PRAGMA incremental_vacuum` and a WAL checkpoint reclaim freed pages under
  size pressure, with no automatic full `VACUUM` and no recurring blocking
  maintenance. Ordinary deleted pages are reused from the SQLite freelist.
* Scheduling: full time-retention and size checks run every **15 minutes**
  (`RETENTION_CHECK_INTERVAL_S = 900`) and on service startup. Additional
  lightweight size checks run during high event volume (every 64 appended
  events, 256 KiB of appended payloads, 5 seconds while appending, and on
  flush), always checking combined SQLite+WAL+SHM bytes before pruning.
* No automatic historical archives, database backups or measurement exports
  are created. The System Log never duplicates measurement rows. Immutable
  control/physical audit records are never automatically deleted by System Log
  retention.
* The recorder queue is bounded (default 1,024); dropped-event count and
  storage/retention errors are reported in `health` and live status/health
  messages. A storage failure does not raise into acquisition/control and does
  not recursively log. Failed initial store opens are retried with bounded
  exponential backoff (`store_open_failures`, `store_open_retries`,
  `store_next_retry_in_s`, `store_available`, `store_state=open_failed/available/
  degraded`, `store_recovery_count`, `dropped_storage_events`,
  `last_dropped_reason`) without requiring a restart; failed appends/updates
  increment the dropped count instead of silently disappearing, and a later
  success clears the error and records recovery. Repeated-event aggregation is
  preserved under both time and size pruning. Non-persisted derived events are
  recomputed from authoritative evidence after restart, so history remains
  available across browser, Viewer and service restarts.
* Blocked checkpoint safeguard: WAL truncation checks run with
  `busy_timeout=0` and inspect the SQLite checkpoint busy result. If a
  concurrent reader holds a WAL snapshot, size pruning stops immediately for
  that check (`wal_checkpoint_blocked: true`, `reclaim_stopped_reason:
  wal_checkpoint_blocked`) instead of repeatedly deleting events while the WAL
  cannot shrink. Recent operational events remain retained, the System Log
  writer does not stall on a blocking checkpoint, and normal acquisition is
  unaffected. After readers release their transactions, the next lightweight
  check truncates/reclaims WAL pages and resumes oldest-event pruning to the
  configured budget.
* Deployment consideration: the new SQLite file is operational diagnostic
  state, not authoritative control audit or measurement evidence. Do not delete
  or shorten control audit history through System Log retention. This change
  does not modify production services/configuration and adds no new device path.

## 7. Viewer behavior

* Header **System Log** button opens the docked bottom panel; it can be closed
  and reopened. The panel can be resized vertically by dragging the top handle
  or with keyboard arrows, collapsed (header remains, reception continues),
  expanded to the full available workspace, and restored to its previous height.
* Table columns: `TIME`, `LEVEL`, `DEVICE`, `SOURCE`, `MESSAGE`; compact rows,
  monospace technical values, millisecond local times, UTC titles, local date
  separators, severity text/colors and theme-token styling for Dark, Light and
  Instrument themes. Details distinguish **Occurrence timestamp (local/UTC)**,
  occurrence observation time and **Reception / ingestion timestamp (UTC)**.
* Source filters cover the unified remote/local/gateway/PCU/BMS/Viewer sources;
  event details preserve raw remote details, source-specific IDs and history
  gap information.
* Controls: Live Follow, Pause display, Resume display, Jump to latest, Clear
  visible log, Search, Device filter, Severity filter (DEBUG off by default),
  Category/Source filter, local From/To range, Reload, Load older, Copy selected
  event, Copy selected entries, Export TXT/CSV/JSONL, Storage overview,
  Collapse/Expand/Close and selectable event details. Pausing the display never
  pauses backend recording;
  clearing visible rows never deletes stored history; scrolling upward does not
  force the viewport to the newest event and shows a pending-event indicator.
* UI preferences (open/collapsed/height/follow/device/category/source/severity)
  are stored locally in browser storage using the existing conventions.
* Bounded frontend memory/DOM: at most 5,000 events retained in memory and at
  most 2,500 rows rendered; historical loading is incremental and bounded.

## 8. Known limitations

* Pre-runtime configuration-load errors, CPU/memory resource sampling, separate
  gateway-service internal logs (explicitly shown as limited history), native
  CHINT wire traffic/availability without a configured passive interface,
  undocumented inverter internal firmware logs/status bits, resolved BMS
  permission/bit semantics and scheduling deferral decisions are not currently
  observable in this System Log. Retained remote event recovery uses bounded
  multi-page sequence cursors with an explicit cap (12 pages / 10,000 events
  on-demand; bounded live delta catch-up); any cap hit, no-progress page,
  sequence gap or pruned-earlier range is reported explicitly rather than
  silently omitted. Remote retained event projection and reception metadata are
  RAM-only (no duplicate operational store) so first-reception timestamps reset
  after a Viewer process restart while original occurrence timestamps and raw
  remote evidence are preserved; this limitation is labelled in statuses,
  metadata and exports.
* Observed changes are detection-time observations from polling, not exact
  physical transition instants; missed/failed observations never imply
  clearance or recovery.
* Storage-overview physical growth is estimated only from bounded in-memory
  observations of allocated main-file bytes over sufficient elapsed time; it
  is not derived from total allocation divided by retention hours and is not
  a logical data-generation measurement. Logical generation remains explicitly
  unavailable unless separately tracked. Steady-state bytes are not inferred
  from allocation; per-database occupied/reusable bytes, WAL/SHM and
  configured retention policies are reported instead. The immutable control
  audit is reported as not automatically pruned. A size-budget enforcement may
  transiently report `over_budget` while a concurrent SQLite reader prevents
  WAL truncation; size pruning pauses instead of over-deleting recent events,
  and subsequent checks retry/recover without ever deleting immutable audit or
  measurement evidence.
* The System Log is a display/diagnostic aid and never replaces the
  hash-chained audit chains, raw measurement evidence, Activity Log or existing
  exports.

## 9. Acceptance checks

Backend and browser coverage: `tests/test_system_log.py` and
`tests/test_system_log_browser.py` cover normalization/severity/redaction,
aggregation, persistence/restart, retention scope, filters/pagination/cursors,
canonical scalar-vs-structured configuration comparisons and raw evidence,
control audit mapping and verification distinction, state/fault/BMS/config/
meter events, missing-observation no-clearance, serial/gateway/snapshot/SSH/
Viewer failure distinction, retained remote local-acquisition/EMS/PCU event
retrieval with stable IDs and occurrence-vs-reception timestamps, explicit
unavailable-history/source gaps, bounded export including all available
sources, communication and gateway transitions, queue overflow/storage-failure
visibility, bounded export and large history, inherited `retention_hours`,
Phase 8.2D crash-tail/rotation/short-write EventLog recovery, recorder
open/append retry-drop-recovery health, multi-page remote cursor recovery and
explicit caps, PCU selector audit chain/System Log projection,
high-volume synthetic SQLite+WAL+SHM budget enforcement and oldest-event
pruning, read-only storage overview accounting and file-size/non-mutation
checks, WebSocket live/update/reconnect behavior and read-only invariants;
browser tests cover dock open/close, live rendering, filters, details,
occurrence/reception labels, Sources & gaps panel, copy, exports, storage
overview panel, pause/resume, scrolling/pending indicator, follow, clear, load
older, resize/collapse/full/restore, all three themes, keyboard navigation,
responsive layout, large event volume, and preservation of measurement/Activity
Log functionality.

### Compact console navigation

Compact navigation is the only Viewer layout and is always active; there is no
Compact toggle or expanded alternative. The header navigation contains
**Inverter Control**, **Monitoring** (Diagnostics, Energy counters and CHINT
meter), **Log**, **Tools** (Raw registers and Data export), **Settings** and the
theme switch. Open **Log** for the live console and select **Activity Log**
there for the audit drawer. Source and time filters are under Filters. More
contains copy, clear, reload and older history. Export lists the three existing
formats. Navigation controls share consistent height, padding, border,
typography and content-appropriate widths while preserving secondary status
information. System Log rows use readable desktop event typography and
conservative human-readable labels for known technical codes and
command/restoration phrases while preserving proposed/requested/transmitted/
acknowledged/verified/observed/refused/failed/uncertain/restored distinctions
and physical-transmission qualifiers. Shortened rows keep the complete original
message in title/details, retain original severity levels, and searches,
exports, copy and audit evidence use the original records. Saved workspace
panel and System Log preferences and all themes remain unchanged.
