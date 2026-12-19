# Architecture

Local-first, read-only SOFAR HYD monitor: one aiohttp service owns independent
per-device acquisition workers, persists original Modbus words and decoded
measurements in SQLite schema v9, and serves a query-only browser UI. Current
application version is in `pyproject.toml`; topic details are indexed in
[README.md](README.md).

## Runtime boundaries and source ownership

| Boundary | Authoritative source | Responsibility |
|---|---|---|
| Configuration | `devices.py` | TOML `Device` + `CommunicationInterface`; legacy flat rows synthesize one `legacy` interface; static validation; duplicate canonical channel rejection; explicit active interface |
| Construction | `runtime.py`, `transport/factory.py` | Catalogue resolution and single transport registry (`solarman_v5`, `modbus_rtu`, `remote_rtu`) |
| Transports | `transport/` | FC03 reads only; SOLARMAN adapter; native RTU framing/CRC/timing/ownership/quarantine; authenticated gateway client & errors |
| Acquisition | `acquisition.py`, `acquisition_control.py`, `scheduling.py`, `identity.py` | Worker loop, raw-before-decode batch commit, pause/resume persistence, adaptive optional requests, reviewed identity verification |
| Gateway | `gateway/` | Independent `ari-sofar-gateway`: local serial ownership/timing/CRC via `ModbusRtuTransport`, FC03 allowlist, JSON HTTPS/loopback protocol, auth/TLS, duplicate/busy/rate limits, graceful shutdown; imports no viewer/DB/decoder/calculations |
| Data | `storage.py`, `backup.py`, `retention.py`, `migration_lock.py` | Schema v9, additive migrations, transactions/savepoints, backup/check/restore, rolling retention |
| Domain | `catalogue.py`, `decoder.py`, `measurements.py`, `auxiliary*.py`, `metadata_discovery.py`, `faults.py`, `diagnostics.py`, `regulation_research.py`, `ems_research.py` | Immutable catalogues, decoding, auxiliary/diagnostic allowlists and scheduling helpers; separate read-only EMS/Passive Mode research plan (not imported by production) |
| Calculations/evidence | `calculations.py`, `derived.py`, `counters.py`, `capability.py`, `evidence.py`, `evidence_export.py` | Pure formulas/PCC reconstruction, counter interpretation, capability qualification, stored-row views, streaming export |
| HTTP/UI | `web/application.py`, `routes.py`, `queries.py`, `ownership.py`, `capability.py`, `frontend/` | Single-owner service, query-only API, local ownership, browser cards/history/themes |
| CLI/CHINT | `cli.py`, `chint/` | Operator commands; independent passive CHINT receive-only evidence path |
| Lifecycle/deployment | `lifecycle.py`, `revision.py`, root `start/stop/restart/status/update-sofar-monitor.sh` | Single lifecycle manager: systemd-user/standalone detection, graceful ownership-checked shutdown, restoration-safe restart/update, immutable per-revision runtime/frontend snapshots, previous-build recovery, running vs local/upstream revision reporting |
| External EMS research | `ems_research.py`, `tools/ems_diagnostic.py`, `registers/sofar_hyd_g3_ems_research.toml` | Disabled-by-default read-only external-control catalogue/probe; exclusive ownership; separate evidence DB; no write path |
| EMS research runtime | `ems/*`, `config.ems.example.toml`, lightweight Viewer recording drawer | Transport-free normalized frames/validation/strategies/constraints/simulator/shadow/replay/recording lifecycle with cross-process session locks; separate research DB; read-only history/session API plus authenticated software-only recording start/stop; minimal recording drawer/REC indicator; no physical write path, disabled by default |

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
  local `ServiceOwnership`. `routes.py` exposes query-only `/api/v1` endpoints
  (`web-api.md`); `queries.py` opens read-only SQLite connections for bounded
  history, samples, raw evidence, diagnostics, derived/calculated series,
  energy, exports, auxiliary/meter views. WebSockets only notify; clients
  refetch persisted evidence.
- Browser UI is static ES modules/CSS under `web/frontend/`; no build tool or
  external assets. `app.js` orchestrates device selection/refresh; `drawers.js`
  renders device/settings/diagnostics/export drawers; `history.js` draws
  persisted points with samples/trace/trend layers; `measurement-presentation.js`
  applies origin/qualification symbols; themes are CSS token sets documented in
  [theme-system.md](theme-system.md). Browser code never decodes Modbus or
  writes configuration.

## External EMS / Passive Mode boundary

- The monitor service, browser, transports and existing `ari-rtu-gateway/1`
  protocol remain FC03 read-only; no write endpoint or Passive Mode activation
  path exists.
- `registers/sofar_hyd_g3_ems_research.toml` is a separate
  disabled-by-default research catalogue (`application_write_permission=false`);
  manufacturer `RW` labels never authorize application writes.
- `tools/ems_diagnostic.py` runs a fixed read-only plan under exclusive
  `ServiceOwnership` using the existing transport registry, a separate
  diagnostic database (operational DB refused) and optional private ledger;
  capability masks gate follow-ups and unsupported/zero/exception/communication
  outcomes remain distinct.
- Phase 2 implements the read-only EMS core, shadow mode (disabled by default;
  consumes persisted cycles only), simulation, historical replay, separate
  research DB; the former hidden viewer workspace was removed and backend
  history/API remain available; see [ems.md](ems.md).
- Future independent active EMS control, CHINT passive monitoring and safety
  gates remain design-only in [ems-architecture.md](ems-architecture.md);
  evidence and live read-only comparison are in
  [research/external-energy-management.md](research/external-energy-management.md)
  and [research/passive-mode-registers.md](research/passive-mode-registers.md).

## Compatibility and safety invariants

- Preserve legacy flat configuration, all register catalogues (including
  historical), electrical signs/units/formulas/phase identities, catalogue and
  decoder provenance, schema v9 migration chains, raw-before-decode durability,
  historical causality, retention/backup/export behavior, API contracts,
  themes, independent workers and existing safety restrictions.
- Development/verification must use synthetic databases and simulated devices;
  production configuration, databases, credentials and services are private
  operational state.
