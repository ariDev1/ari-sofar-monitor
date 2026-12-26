# Database schema v9 migration and index design

**Baseline:** v0.9.1 (`bc5c263b3a91534f2742aed698495fd107c04d1c`), schema v8.
**Release:** v0.9.2 — Database Performance and Architectural Hardening (branch `feature/v0.9.2-performance-architecture`, tagged `v0.9.2`).
**Schema:** v9 (additive indexes only). **Application version:** 0.9.2. Existing production deployments remain on schema v8 until a separate operator-authorized migration.

No production database or production configuration is opened, migrated or modified by this work. All migration tests and benchmarks use isolated synthetic databases.

## Final index definitions

v9 index SQL (all `CREATE INDEX IF NOT EXISTS`, transactional in one v9 migration):

```sql
CREATE INDEX IF NOT EXISTS measurements_latest
  ON measurements(device_id, name, measurement_id DESC);
CREATE INDEX IF NOT EXISTS blocks_calculated_series
  ON blocks(device_id, name, outcome, response_received_at, block_id);
CREATE INDEX IF NOT EXISTS blocks_device_block_desc
  ON blocks(device_id, block_id DESC);
CREATE INDEX IF NOT EXISTS cycles_started_at
  ON cycles(started_at);
CREATE INDEX IF NOT EXISTS auxiliary_blocks_snapshot
  ON auxiliary_blocks(snapshot_id);
```

| Name | Table | Column order | Target query | Existing overlap | Expected / measured benefit | Storage overhead & write cost |
|---|---|---|---|---|---|---|
| `measurements_latest` | measurements | `(device_id, name, measurement_id DESC)` | Latest internal state/DC bus (`_latest_measurement`) and energy block-definition lookup `WHERE device_id=? AND name=? ORDER BY measurement_id DESC LIMIT 1` | `measurements_history(device_id,name,response_received_at,measurement_id)` cannot supply measurement-ID order; needed temp sort over whole channel | Query plan changes from `SEARCH ... measurements_history` + `USE TEMP B-TREE FOR ORDER BY` to index-ordered `SEARCH ... measurements_latest`; latest_internal at 1M reduced 630 ms → 0.52 ms; energy 60-min 996 ms → 27 ms | Part of +21.1 MB (10k full), +212.6 MB (100k full), +384.0 MB (1M reduced) total v9 index growth; adds one index entry per measurement on insert |
| `blocks_calculated_series` | blocks | `(device_id, name, outcome, response_received_at, block_id)` | Calculated history block selection by device/name/outcome/time window | `blocks_device_outcome_latest(device_id,outcome,block_id DESC)` scanned all successful blocks for device and time-filtered | Plan becomes bounded range `SEARCH ... blocks_calculated_series (device_id=? AND name=? AND outcome=? AND response_received_at>? AND response_received_at<?)`; calculated 2-min 1M reduced 2,643 ms → 12 ms; 100k full 414 ms → 14 ms | One index entry per block; small relative to measurement index; blocks inserted once per response |
| `blocks_device_block_desc` | blocks | `(device_id, block_id DESC)` | Recent diagnostics `WHERE device_id=? ORDER BY block_id DESC LIMIT 120` | Existing per-name/outcome indexes cannot provide global device block-ID order | Plan becomes `SEARCH blocks USING INDEX blocks_device_block_desc` with no temp sort; diagnostics at 1M reduced 520 ms → 1.5 ms | One index entry per block; write cost small; no duplicate of per-name index |
| `cycles_started_at` | cycles | `(started_at)` | Global retention expired count/range (`started_at < ?`), storage statistics/planning | `cycles_device_time(device_id,started_at)` cannot lead with global time | Plan for expired count changes from full `cycles_device_time` scan to `SEARCH cycles USING COVERING INDEX cycles_started_at (started_at<?)`; storage report device ranges use ordered `cycles_device_time` index lookups instead of GROUP BY scan | One index entry per cycle; low write cost |
| `auxiliary_blocks_snapshot` | auxiliary_blocks | `(snapshot_id)` | Snapshot block lookup/detail/retention deletion joins | No index existed on FK column snapshot_id | Plan changes from `SCAN auxiliary_blocks` to `SEARCH ... auxiliary_blocks_snapshot (snapshot_id=?)` for snapshot, diagnostics, retention | One index entry per auxiliary block; auxiliary tables much smaller than electrical tables |

Query plans are asserted in `tests/test_v092_database_migration.py::test_query_plans_use_v9_indexes`. The migration itself does not drop, rewrite or replace existing indexes/columns/rows.

### Additive post-v9 control-evidence index (startup, no version bump)

The control workspace's persisted readback lookup (`read_persisted_control_evidence`) uses the same indexed best-effort pattern over the auxiliary tables. An additional idempotent index is applied at startup (and included in fresh schemas) without changing `schema_info.version` or rewriting evidence:

```sql
CREATE INDEX IF NOT EXISTS auxiliary_blocks_control_latest
  ON auxiliary_blocks(parameter_id,outcome,decode_outcome,
      response_received_at DESC,block_id DESC,snapshot_id);
```

`auxiliary_snapshots` already has the device-prefixed `auxiliary_device_history` index and a primary key on `snapshot_id`; `auxiliary_values` has the unique `block_id` index. Existing v9 databases receive the missing block composite index through the additive startup check when absent; existing rows and schema version stay unchanged.

### Viewer background additive index build

The Viewer service (`ari-sofar serve`) validates the schema version synchronously
but defers missing post-v9 additive index creation to a bounded background
thread started after the application runtime and workers are initialized.
Each index is built in its own `BEGIN IMMEDIATE` transaction under local
migration ownership, using `CREATE INDEX IF NOT EXISTS`, with a stop check
between indexes. The HTTP server can therefore bind and serve `/api/v1/version`
and read-only routes while a large historical database finishes building
missing additive indexes; completed indexes are preserved if a later index is
interrupted and remaining indexes resume on the next startup. Schema-version
migrations (for example v8→v9) remain synchronous and fail-closed before the
server starts. CLI/diagnostic `Store` initialization remains synchronous by
default unless deferral is explicitly requested.

Isolated representative verification (`tests/test_phase8_2d_deferred_indexes.py`)
exercises a schema-v9 database with all six post-v9 additive indexes dropped and
realistic seeded measurement volume while a synthetic acquisition writer
(`acquire_cycle`) concurrently commits new cycles through a deferred `Store`.
The production background-builder path builds every index in per-index
transactions under SQLite's busy timeout without losing seeded evidence,
corrupting the database, or failing acquisition; schema version stays 9 and a
second attempt is an idempotent no-op. A stop-between-indexes test confirms
partial progress is preserved and remaining indexes resume without rewriting
evidence.

### Avoided redundant indexes

- No second measurement timestamp index was added: `measurements_history` already serves bounded time-range series and operating-state timeline queries; `measurements_latest` specifically serves identity-ordered latest lookup.
- No general `(device_id,measurement_id)` index is needed for cycle lookups: existing `measurements_cycle(cycle_id,measurement_id)` is explicitly selected for cycle-scoped rows.
- New block indexes have distinct leading column orders matched to diagnostics vs calculated-series queries; existing `blocks_device_name_time` remains for failure markers and `blocks_device_name_latest`/`blocks_device_outcome_latest` for other latest queries.

## Migration architecture (v8 → v9 and chains from v1)

Implemented in `src/ari_sofar/storage.py` with local migration ownership in `src/ari_sofar/migration_lock.py`:

1. **Local migration ownership** — a per-database thread lock plus POSIX advisory file lock (hashed path under a 0700 temp lock directory) serializes local threads/processes before initialization/migration. It does not claim cross-workstation ownership. Timeout raises `MigrationLockError` with a clear message stating that another local process/thread owns schema initialization/migration and no schema change was made.
2. **Schema version re-check** — after ownership is acquired, `_initialize()` re-reads `schema_info`; current v9 returns without DDL. Each additive step runs under `BEGIN IMMEDIATE` inside `_run_migration`, re-reads the version inside that transaction, applies only its additive SQL, updates `schema_info.version`, and commits. A crash/failure rolls back both DDL/index creation and version.
3. **Fresh databases** — created directly with the complete v9 schema/indexes and `schema_info.version=9` in one transaction.
4. **Legacy chains** — supported additive chains v1→v2→…→v9 remain; v1/v4/v5/v6/v7 legacy test fixtures pass through the chain to v9. Existing evidence columns are not rewritten; provenance audit behavior is retained.
5. **Newer schemas** — `schema_info.version > 9` raises `SchemaVersionError` ("Unsupported database schema version … newer than supported v9; refusing to downgrade or replace") without changing files or replacing the database.
6. **Failure behavior** — migration failure propagates cleanly after rollback; next startup retries from unchanged previous schema. Incomplete/incompatible database is never silently replaced.
7. **Startup/CLI diagnostics** — `SchemaVersionError`/`MigrationLockError` are `RuntimeError` subclasses handled by existing CLI error path; migration events log structured `schema_migration`/`migration_ownership_failure` entries without private values.

### Evidence preservation strategy

The v9 migration only creates indexes and bumps the version. Deterministic evidence hashes (cycles, raw blocks, measurements including raw words/values/timestamps/catalogue identity, auxiliary rows) are compared before and after migration in tests for populated and empty v8 databases, v1/v4/v5/v6/v7 chains, failed migration rollback, and concurrent migration attempts. `PRAGMA integrity_check`/`foreign_key_check` and schema/index presence are verified after migration; reopening is idempotent.

## Measured migration duration and disk requirements

Synthetic benchmark datasets migrated once in place from v8 to v9 on this workstation (8 CPU cores, 15 GiB RAM, Python 3.14.4, SQLite 3.46.1). Times include all five index builds and commit/close. Storage before/after includes main DB; WAL was 0 after clean close.

| Dataset | Storage | Schema size before | Schema size after | Growth | Migration time |
|---|---|---:|---:|---:|---:|
| 10,000 full | tmpfs | 175,505,408 B | 196,612,096 B | +21,106,688 B (+12.0%) | 556 ms |
| 10,000 full | SSD | 175,505,408 B | 196,612,096 B | +21,106,688 B (+12.0%) | 770 ms |
| 100,000 full | SSD | 1,775,497,216 B | 1,988,071,424 B | +212,574,208 B (+12.0%) | 8,308 ms |
| 1,000,000 reduced | tmpfs | 3,102,117,888 B | 3,486,072,832 B | +383,954,944 B (+12.4%) | 11,887 ms |

Measured peak temporary storage/WAL during v8→v9 migration (isolated synthetic, size polling every 2–5 ms; WAL checkpointed to 0 on clean close):

| Dataset | Before DB | Main growth | Peak WAL | Peak SHM | Peak total growth | Share of original DB |
|---|---:|---:|---:|---:|---:|---:|
| 100k full | 1,775,497,216 B | 212,574,208 B | 213,832,152 B | 425,984 B | 425,738,712 B | ~24.0% |
| 1M reduced | 3,102,117,888 B | 383,954,944 B | 386,217,072 B | 753,664 B | 765,293,680 B | ~24.7% |

Migration uses WAL only (`-journal` remained 0); temporary storage peaks at roughly the final index growth plus a similar WAL size before checkpoint/close. Provision at least ~30–40% of DB size free beyond existing data for migration, plus space for the pre-migration verified backup (about one DB copy on its destination, or DB size + headroom if same volume). For the production-sized ~3.4 GB database plan roughly ~4.5 GB free if backup and migration share a volume, with safety margin. The migration still uses no evidence-row rewrite. Migration runs as one transaction per additive step; readers on a WAL database may continue reading the previous committed schema while the index build runs, but a second local initializer waits for migration ownership. Production migration is not authorized or performed by the v0.9.2 release publication; schedule it separately with operational backup and downtime/ownership plan. Migration duration and storage requirements depend on the actual production database, schema content, filesystem and WAL behavior; synthetic measurements are planning evidence only, so measure on the actual dataset before deployment.

## Upgrade and rollback procedure

1. Take a verified backup with `ari-sofar backup` (see `docs/backup-recovery.md`) and record schema version/row/evidence hashes; copy private configuration/sidecars.
2. Stop the acquisition service/CLI workers for the database (operator authorization).
3. Run the new application against the database only after backup verification. Startup runs the additive v8→v9 migration under migration ownership; confirm `check-db` report / schema v9 and required indexes.
4. Start normal service and verify latest/history/energy/export behavior. Production deployment requires separate explicit authorization and a verified schema-v8 backup; the GitHub release publication does not migrate or deploy production.

**Rollback:** schema v9 is additive; an older v0.9.1 application will refuse v9 (`Unsupported database schema version 9`) and will not downgrade it. To roll back to v0.9.1, restore the matching v8 backup taken before migration (or a verified pre-migration copy) and its sidecars. Never assume an older binary can safely open a newer schema. No migration/downgrade is performed automatically by this release.


## CLI upgrade, verification and rollback commands (isolated paths)

The isolated test-path command sequence is: backup v8 → check v8 → authorized
migration via `status` → check v9 → restore v8 to a new path for rollback. Key points:

- `ari-sofar --config <isolated>/config.toml backup --output <isolated>/backups/pre-v9-schema8.sqlite --full-check` creates the verified v8 backup without migrating.
- `ari-sofar --config <isolated>/config.toml check-db --full` is read-only and accepts v8 or v9 required indexes.
- `ari-sofar --config <isolated>/config.toml status` is the non-acquisition Store-initialization command that performs the additive migration; stop all workers/CLI owners first. There is no separate `migrate` subcommand.
- `ari-sofar restore --source <backup> --destination <new-path>` restores only to a new non-existing path; rollback requires restoring the verified v8 backup and sidecars, never opening schema v9 with v0.9.1.
