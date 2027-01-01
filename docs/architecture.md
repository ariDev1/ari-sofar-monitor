# Architecture

Local-first SOFAR HYD monitor with **read-only acquisition** and a **separate,
independently authorized physical-control path**: one aiohttp service owns
independent per-device acquisition workers, persists original Modbus words and
decoded measurements in SQLite schema v9, serves read-only query views, and can
orchestrate explicitly enabled/commissioned physical control through the
restricted command gateway. Direct acquisition, diagnostics, CHINT passive
capture and EMS research remain FC03/read-only; physical control is off unless
every device/authorization/gateway/preflight/restoration gate is satisfied.
Current application version is in `pyproject.toml`; topic details are indexed
in [README.md](README.md).

## Runtime boundaries and source ownership

| Boundary | Authoritative source | Responsibility |
|---|---|---|
| Configuration | `devices.py`, `device_ids.py` | TOML `Device` + `CommunicationInterface`; legacy flat rows synthesize one `legacy` interface; static validation; duplicate canonical channel rejection; explicit active interface; reviewed production device identifiers |
| Construction | `runtime.py`, `transport/factory.py` | Catalogue resolution and single transport registry (`solarman_v5`, `modbus_rtu`, `remote_rtu`) |
| Transports | `transport/` | FC03 read path (SOLARMAN adapter; native RTU framing/CRC/timing/ownership/quarantine; authenticated gateway client & errors). Guarded FC16/FC06 write primitives are used only by the restricted command gateway/policy; SOLARMAN v5 has no write path |
| Acquisition | `acquisition.py`, `acquisition_control.py`, `scheduling.py`, `identity.py` | Worker loop, raw-before-decode batch commit, pause/resume persistence, adaptive optional requests, reviewed identity verification |
| Gateway | `gateway/` | Independent `ari-sofar-gateway`: local serial ownership/timing/CRC via `ModbusRtuTransport`, FC03 allowlist, JSON HTTPS/loopback protocol, auth/TLS, duplicate/busy/rate limits, graceful shutdown; optional exact-rule command mode and separate `ari-sofar-command-gateway` expose only configured device/firmware/register/value FC16/FC06 rules with owner write tokens; imports no viewer/DB/decoder/calculations |
| Data | `storage.py`, `backup.py`, `retention.py`, `migration_lock.py` | Schema v9, additive migrations/query indexes, transactions/savepoints, backup/check/restore, rolling retention |
| Domain | `catalogue.py`, `decoder.py`, `measurements.py`, `auxiliary*.py`, `metadata_discovery.py`, `faults.py`, `diagnostics.py`, `regulation_research.py`, `ems_research.py` | Immutable catalogues, decoding, auxiliary/diagnostic allowlists and scheduling helpers; separate read-only EMS/Passive Mode research plan (not imported by production) |
| Calculations/evidence | `calculations.py`, `derived.py`, `counters.py`, `capability.py`, `evidence.py`, `evidence_export.py` | Pure formulas/PCC reconstruction, counter interpretation, capability qualification, stored-row views, streaming export |
| Control/audit | `control/` (`activity.py`, `audit.py`, `system_log.py`, `storage_overview.py`, `parameter_specs.py`, `research_policy.py`, `interactive.py`, `api.py`, `capabilities.py`, `readiness.py`, `evidence.py`, `operating_modes.py`, etc.) | Read-only equipment evidence/readiness/capability catalogs; hash-chained control/physical audit, Activity/System Log, storage overview; interactive session/proposal/review/apply/restore orchestration with per-device locks, dispatch revalidation, safe shutdown, durable recovery capture, restoration obligations/verification, audit serialization |
| Physical command layer | `command/unbalanced_support.py`, `command/physical.py`, `command/recovery.py`, `command/session.py`, `command/gateway.py`, `command/policy.py` | Restricted reviewed command scopes/encodings, device/firmware binding, owner-only authorization/token validation, preflight, exact gateway client, standalone restricted command gateway, out-of-process restoration/recovery and authoritative replay/plans; no generic/unrestricted write |
| HTTP/UI | `web/application.py`, `routes.py`, `queries.py`, `ownership.py`, `capability.py`, `frontend/` | Single-owner service, query-only persisted-evidence API plus bound physical-control API/UI, local ownership, browser cards/history/themes; browser never decodes Modbus or owns a serial port |
| CLI/CHINT | `cli.py`, `chint/` | Operator commands; independent passive CHINT receive-only evidence path |
| Lifecycle/deployment | `lifecycle.py`, `revision.py`, root `start/stop/restart/status/update-sofar-monitor.sh` | Single lifecycle manager: systemd-user/standalone detection, graceful ownership-checked shutdown, restoration-safe restart/update, immutable per-revision runtime/frontend snapshots, previous-build recovery, running vs local/upstream revision reporting |
| External EMS research | `ems_research.py`, `tools/ems_diagnostic.py`, `registers/sofar_hyd_g3_ems_research.toml` | Disabled-by-default read-only external-control catalogue/probe; exclusive ownership; separate evidence DB; no write path |
| EMS research runtime | `ems/*`, `config.ems.example.toml` | Transport-free normalized frames/validation/strategies/constraints/simulator/shadow/replay engine with cross-process session locks; separate research DB and independent retention; read-only historical/inspection APIs and offline replay; dedicated Viewer recording UI and recording endpoints removed; no physical write path, disabled by default |

## Configuration and communication selection

- `Device` preserves physical identity/history (`id`, catalogue, preferences,
  model/firmware/serial reference). `CommunicationInterface` defines transport
  endpoint parameters. `[[devices.interfaces]]` lists alternatives; explicit
  `active_interface` selects one (or `"none"`). Legacy flat rows remain valid.
- Only the selected interface is opened, owned, polled and able to produce
  live errors. Inactive alternatives are statically validated but never opened
  or alarmed. No failover, simultaneous polling, fallback or duplicate workers;
  changing selection requires configuration edit + controlled restart.
- Static validation never opens serial/network devices. `ServiceOwnership`
  locks active canonical channels locally; acquisition `_serialized_channel`
  serializes requests with thread + POSIX file locks. Cross-workstation
  ownership is operational, not distributed.
- RTU/gateway timing is host-observed monotonic: minimum 20 ms gap/frame
  separation, bounded write/flush/receive, strict validation, quarantine and
  conservative recovery, no retries. Raw failure bytes are retained. Gateway
  duplicate suppression is bounded/in-memory; serial late-response ambiguity
  is documented in [modbus-rtu.md](modbus-rtu.md) and
  [remote-rs485-gateway.md](remote-rs485-gateway.md).

## Acquisition and persistence flow

1. Runtime loads assigned catalogue and builds the active transport via
   registry. Optional scheduler/metadata/diagnostics session state is refreshed
   after reconnect. Reviewed identity verification runs when configured/strict/
   multi-interface; known mismatch or strict unverifiable identity blocks
   persistence before measurement rows are written.
2. Essential plan per cycle: AC `0x0480/62`, PV `0x0584/6`, battery `0x0604/6`;
   v03/optional state `0x0404/1`, internal mask `0x06C0/4`, DC bus `0x06CC/1`
   are scheduled after essentials by `scheduling.py`. Each request is
   serialized and recorded with request/response UTC timestamps and monotonic
   latency.
3. Raw block words/outcomes commit in one transaction before decode. Decode
   outcomes + decoded rows commit next (per-block savepoints isolate storage
   errors); cycle completion commits last. Communication, decoding and storage
   outcomes are separate columns.
4. Optional metadata/diagnostic jobs run only after successful essentials and
   within cycle slack; raw auxiliary blocks/values persist separately. Failed
   requests never fabricate values; one device's failure never stops another
   worker.

## Evidence model and calculations

- `cycles` → `blocks` (raw words/outcomes/latency) → `measurements` (decoded
  values, catalogue/decoder versions, semantic/sign/validation status).
  `auxiliary_snapshots` → `auxiliary_blocks` → `auxiliary_values` hold
  metadata/diagnostic/research evidence. Schema v9 is additive; current
  migrations cover v1→v9. Local schema-v9 per-sample transport provenance is
  not stored; current configuration is labelled `current_configuration_only`.
- Decoding preserves unsigned raw words; catalogue definitions own data type,
  scale/unit, semantic/sign status. Calculations in `calculations.py`/`derived.py`
  operate on same-block stored rows and retain source IDs/provenance; unknown
  values remain null/withheld, never clamped or fabricated. Diagnostic/
  unvalidated sources never become qualified production inputs. Historical
  `/energy` uses each sample's own stored response-block capability mask.
- Counter series use backend-authoritative `counter_interpretation`
  (`counters.py`) with explicit UTC acquisition-date basis; reset timezone is
  unresolved. See [measurement-integrity.md](measurement-integrity.md),
  [measurement-source-architecture.md](measurement-source-architecture.md),
  [electrical-reconstruction.md](electrical-reconstruction.md).

## Storage, retention, backup and API/UI

- The ARI shared-acquisition path is RAM-first: Omarchy holds the authoritative
  live snapshot, bounded 15-minute RAM history, continuous RAM energy
  integration, compact minute/hour/day summaries, change-based events and
  explicit operator captures; Workstation shared-snapshot workers do not mirror
  ARI cycle/measurement history by default. See
  [ram-first-storage](ram-first-storage.md). Legacy schema-v9 continuous
  retention remains for Labor and the explicit rollback path.
- `Store` enables WAL/foreign keys, serialized migration ownership and
  rollback-safe additive migrations; newer schema versions are refused.
  `backup.py` uses SQLite online backup to new private files with verification
  metadata; `restore` writes only new destinations; `check-db` runs
  quick/full integrity, schema/index and foreign-key checks. Retention deletes
  expired cycles/auxiliary snapshots in bounded batches while preserving
  latest device knowledge. See [database-migration.md](database-migration.md),
  [backup-recovery.md](backup-recovery.md), [retention.md](retention.md).
  The persistent System Log reads existing audit/measurement evidence and
  writes only new operational events to the separate
  `ari-sofar-system-log.sqlite` store; its temporal retention inherits
  `retention_hours` and an optional `system_log_max_size_mb` (default 50 MB)
  bounds SQLite+WAL+SHM storage without pruning immutable audit or measurement
  evidence; see [system-log.md](system-log.md).
- `web/application.py` starts one worker per configured/valid device and
  local `ServiceOwnership`. `routes.py` exposes read-only `/api/v1` query
  endpoints (`web-api.md`); `queries.py` opens read-only SQLite connections for
  bounded history, samples, raw evidence, diagnostics, derived/calculated
  series, energy, exports, auxiliary/meter views. `control/api.py` adds the
  separately bound physical-control session/proposal/review/apply/restore and
  activity/system-log/storage-overview routes; read-only routes remain GET-only.
  WebSockets only notify; clients refetch persisted evidence (control progress
  is transient display metadata, never an acquisition command).
- Browser UI is static ES modules/CSS under `web/frontend/`; no build tool or
  external assets. `app.js` orchestrates device selection/refresh; `drawers.js`
  renders device/settings/diagnostics/export drawers; `history.js` draws
  persisted points with samples/trace/trend layers; `measurement-presentation.js`
  applies origin/qualification symbols; themes are CSS token sets documented in
  [theme-system.md](theme-system.md). Browser code never decodes Modbus or
  writes configuration.
- History keeps exact evidence and selection in the browser main thread.
  For at least 1,000 visible non-counter samples, `history-renderer.js`
  sends numeric series updates to one module worker (`history-worker.js`).
  The worker draws samples, gap-aware step traces and optional trends on
  OffscreenCanvas. The main thread displays the bitmap alongside SVG axes
  and annotations. Only the newest pending frame is retained and obsolete
  replies are discarded. Small plots, counters and browsers without worker
  support use SVG, as does a failed or timed-out worker. Acquisition,
  persistence, controls and exports do not depend on the plotting worker.
  The focused synthetic test is `tests/test_history_plot_worker_browser.py`.

## Read-only acquisition / physical control / EMS research boundaries

- Direct acquisition, metadata/diagnostic discovery, passive CHINT capture, the
  read-only query API and the `ari-sofar-gateway` read protocol
  (`ari-rtu-gateway/1`) remain FC03 read-only. They add no write, broadcast,
  scan, selector, allowlist bypass or device/logger configuration path.
- Independently authorized physical control is a separate opt-in workflow
  (`control/interactive.py`, `control/api.py`, `command/*`, optional command
  gateway rules and owner-only authorization/token files). It is bound to an
  exact configured device/firmware/protocol/channel/slave scope, requires fresh
  electrical/fault/BMS/capability/pre-write preflight, pauses/drains the local
  worker, records hash-chained audit evidence before/around execution, verifies
  immediate FC03 readback, never retries automatically, and requires exact
  restoration/recovery/reconciliation obligations. ARI and Labor commissioning
  is per-device explicit; read-only state/review/preflight queries do not grant
  write authority. See [interactive-physical-control.md](interactive-physical-control.md),
  [control-commissioning-baseline.md](control-commissioning-baseline.md) and
  [remote-rs485-gateway.md](remote-rs485-gateway.md).
- `registers/sofar_hyd_g3_ems_research.toml` is a separate
  disabled-by-default research catalogue (`application_write_permission=false`);
  manufacturer `RW` labels never authorize application writes.
- `tools/ems_diagnostic.py` runs a fixed read-only plan under exclusive
  `ServiceOwnership` using the existing transport registry, a separate
  diagnostic database (operational DB refused) and optional private ledger;
  capability masks gate follow-ups and unsupported/zero/exception/communication
  outcomes remain distinct.
- The EMS research runtime implements the read-only core, shadow mode (disabled
  by default; consumes persisted cycles only), simulation and historical replay
  with a separate research DB; the former hidden viewer workspace was removed
  and backend history/API remain available; see [ems.md](ems.md). It does not
  autonomously activate Passive Mode or perform physical writes.
- Automatic EMS control has since been implemented as the separate
  independently authorized `ems_controller` service and the unified
  Local/Manual/EMS operator workspace; its deployed milestone architecture,
  terminology, transition/restoration behavior, Save-to-EMS workflow and
  remaining physical acceptance requirements are in
  [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md),
  with component deployment details in
  [deployment-revisions](deployment-revisions.md) and controller contracts in
  [autonomous-ems-controller](autonomous-ems-controller.md) and
  [phase5a-autonomous-commissioning](phase5a-autonomous-commissioning.md).
  CHINT passive monitoring integration and broader future safety expansion
  remain outside that deployed milestone; [ems-architecture.md](ems-architecture.md)
  preserves the earlier design/history. Evidence and live read-only comparison
  are in [research/external-energy-management.md](research/external-energy-management.md)
  and [research/passive-mode-registers.md](research/passive-mode-registers.md).
  Existing historical research findings are preserved as evidence, including
  reports written before later supervised physical commissioning.

## Compatibility and safety invariants

- Preserve legacy flat configuration, all register catalogues (including
  historical), electrical signs/units/formulas/phase identities, catalogue and
  decoder provenance, schema v9 additive migration-chains/indexes,
  raw-before-decode durability, historical causality, retention/backup/export
  behavior, API contracts, themes, independent workers and existing safety
  restrictions, including all explicit physical-control authorization,
  device/session/review binding, restoration/recovery and audit-chain rules.
- Development/verification must use synthetic databases and simulated devices;
  production configuration, databases, credentials and services are private
  operational state.
