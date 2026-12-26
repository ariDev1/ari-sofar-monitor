# Backup, integrity verification and recovery

**Baseline:** v0.9.1 (`bc5c263`), schema v8. **Current release:** schema v9, application version 0.11.0.
**Implementation:** `src/ari_sofar/backup.py`, `src/ari_sofar/recovery.py`, CLI commands in `src/ari_sofar/cli.py` and `python -m ari_sofar.recovery`.
**Scope:** single SQLite evidence database backups plus complete per-host recovery sets (measurement/System Log/control-audit/EMS/summary/recorder/meter stores, private configs/state/tokens, directories and durable selector audit/restoration journals). Integrity verification checks database structure, stored evidence relationships, audit chains and restoration obligations; it **does not** prove physical measurement accuracy.

## Backup command

```text
ari-sofar --config /path/to/config.toml backup --output /new/path/evidence-backup.sqlite [--full-check]
```

- Uses SQLite's online backup API from a read-only source connection. It is
  safe for a WAL-mode database under active acquisition; it is not a naive copy
  of `ari-sofar.sqlite` without WAL/shm sidecars. A cleanly closed WAL-header
  main file with no `-wal`/`-shm` sidecars is snapshotted main-file-only with
  source-change checks and normalized to a self-contained rollback-journal
  backup; an inconsistent `-wal` without `-shm` is refused without creating
  sidecars.
- Preflights destination free space before creating any temporary, destination
  or metadata file. Required space is the conservative source output size
  (main plus current WAL) plus a reserve of `max(1 GiB, 5% filesystem total)`
  (`reserve_bytes`/`minimum_reserve_bytes`/`reserve_fraction` are overridable
  programmatically). Insufficient capacity fails with required/available/
  shortfall bytes and guidance to use an external or alternate destination;
  restore applies the same preflight.
- Source database comes from the resolved configuration `database` path;
  `--config` is required unless the default config path applies. The destination
  is explicit and must be a **new** file path whose parent directory exists.
  Existing destinations, SQLite sidecars, or a `*.backup.json` metadata file are
  refused with a clear error; nothing is overwritten silently.
- Writes a temporary file with mode 0600 in the destination directory, verifies
  it, fsyncs, and publishes atomically with a no-overwrite hard link. On any
  failure the temporary file and any incomplete destination/metadata are
  removed.
- Creates `<backup>.backup.json` (mode 0600) containing creation time, explicit
  source/backup path distinction, schema version, byte size, SQLite version,
  verification report, restore policy and the measurement-accuracy note.
- Default verification: `PRAGMA quick_check`, required schema tables/indexes and
  `PRAGMA foreign_key_check`. `--full-check` uses full `PRAGMA integrity_check`.
- Return/print report is JSON. Exit code 2 with concise error on failure.
- The backup command never modifies the source database or its WAL.
- Backup and restore snapshots are normalized to self-contained
  rollback-journal mode (`mode=0600`) so they remain readable without creating
  WAL/SHM sidecars.

### Offline compaction / space reclamation

```text
ari-sofar compact --source /path/to/existing.sqlite \
  --output /external/path/compacted-new.sqlite [--full-check] \
  [--enable-incremental-auto-vacuum]
```

`compact` / `compact-db` is an explicit operator-approved maintenance tool. It
refuses an existing destination or insufficient capacity before creating files,
snapshots the source read-only, runs `VACUUM` only on a private temporary copy,
verifies integrity/foreign-key/schema and deterministic evidence-digest equality,
then publishes atomically with mode `0600`. Source bytes/mtime and sidecars are
not modified. `--enable-incremental-auto-vacuum` changes only the new copy. It is
never run automatically against a live database; production maintenance still
requires a verified backup and separate authorization.

## Complete host backup, verification and restore rehearsal

Complete recovery sets use explicit per-host profiles and manifests; a set can
never report complete with a required role missing:

- `workstation_viewer`: measurement/EMS/control-audit/System Log DBs, configs,
  acquisition/retention state, tokens, restoration attempt/events/unresolved
  recovery records, authorization templates/records, catalogues, deployment
  manifests, control snapshots/profiles, systemd units and SSH/tunnel config.
- `omarchy_control`: gateway/local-acquisition/EMS-controller configs and
  tokens, local state/ownership, summaries/energy/protection checkpoints,
  events/sessions directories, PCU restoration/trial/last-verified journals,
  both durable selector audit journals (`pcu-dual-selector-audit.jsonl` and
  `pcu-commissioning-selector-audit.jsonl`), commissioning authorization and
  controller execution/original-snapshot/events state.

Directory assets (such as `control-recovery-snapshots/`, `control-profiles/`,
events and sessions trees) are copied as explicit private directory trees with
per-member hashes/sizes/modes; symlinks and unsafe paths are refused. SQLite
backups support the known companion store kinds automatically (`measurement`
with strict v8/v9 schema checks, `system_log`, `control_audit`,
`ems_research`, `summaries`, `recording`, `meter`) and explicit `store_kind`
overrides for other stores; existing measurement validation remains strict.

```bash
# Create a verified new set with capacity preflight (never overwrites)
python -m ari_sofar.recovery backup-set \
  --destination /external/ari-sofar-backup/NEW-SET \
  --profile workstation_viewer \
  --source measurement_db=/path/ari-sofar.sqlite \
  --source ems_research_db=/path/ari-sofar-ems.sqlite \
  --source control_audit_db=/path/ari-sofar-control-audit.sqlite \
  --source system_log_db=/path/ari-sofar-system-log.sqlite \
  ...explicit --source ROLE=PATH for every required role...

# Automated full verification: hashes, SQLite integrity/FK/schema, control
# audit hash chains, selector audit chains and restoration obligations
python -m ari_sofar.recovery verify \
  --manifest /external/ari-sofar-backup/NEW-SET/RECOVERY-MANIFEST.json \
  --profile workstation_viewer

# Isolated restore rehearsal into a NEW directory; restores every store to new
# paths, re-verifies hashes/modes/integrity/chains/obligations and writes a
# private RESTORE-REHEARSAL-REPORT.json
python -m ari_sofar.recovery rehearsal \
  --manifest /external/ari-sofar-backup/NEW-SET/RECOVERY-MANIFEST.json \
  --destination /external/ari-sofar-restore/NEW-REHEARSAL \
  --profile workstation_viewer
```

`backup-set` refuses insufficient capacity, same-filesystem operation when
`--require-independent` is requested, missing required roles, existing
destinations and filesystems without no-overwrite hard links before publishing
any output. `validate`/`verify` fail closed on hash/size/mode mismatches,
missing roles, corrupt databases, broken control-audit or selector-audit chains
and malformed restoration journals; manifests contain metadata and hashes only,
never credential contents. Sanitized systemd user-unit/timer placeholders for a
separately authorized scheduled backup live in
`docs/ari-sofar-backup.service.example` and
`docs/ari-sofar-backup.timer.example`; nothing is enabled automatically and
production backup execution/scheduling still requires explicit approval and an
independent external destination.

### Sidecars to back up separately

A complete installation restore also needs the local private configuration and
sidecars, backed up explicitly according to operator policy (never committed to
the repository):

- `config.toml` (device registry, retention policy, local paths) — private.
- `<database>.retention-state.json` (retention status/last counts; optional
  operational state but needed for faithful restored scheduling/status).
- `<config>.acquisition-state.json` (persisted acquisition Pause/Resume gate).
- Separate CHINT meter database (`meter_database`) and meter registry
  (`meter_registry`) if configured; the single-DB inverter backup command covers
  only the configured main evidence database, while the complete profiles include
  configured companion stores/configs explicitly.
- Assigned register catalogues under `registers/` are versioned project files;
  a deployed installation should retain the same catalogue files (and any
  custom auxiliary/catalogue paths) alongside the backup.

## Integrity verification command

```text
ari-sofar --config /path/to/config.toml check-db [--full] [--skip-foreign-keys]
ari-sofar check-db --database /path/to/evidence.sqlite [--full] [--skip-foreign-keys]
```

Checks and cost:

| Check | What it verifies | Relative cost |
|---|---|---|
| `PRAGMA quick_check` (default) | SQLite B-tree consistency, skipping full index cross-checking | Large DB scan; cheaper than full integrity_check |
| `PRAGMA integrity_check` (`--full`) | Full B-tree and index consistency | Most expensive; scans/verifies all pages and indexes |
| Schema/tables/indexes | Strict measurement `schema_info` v8/v9 tables/indexes, or known companion store schema (`system_log`, `control_audit`, `ems_research`, `summaries`, `recording`, `meter`) / explicit generic store kind | Reads `sqlite_master` only; negligible |
| `PRAGMA foreign_key_check` (default) | Declared FK consistency across stored relationships | Scans child tables/lookups; can be expensive on large databases; `--skip-foreign-keys` available |
| Backup/restore structure | Backup metadata + same checks on backup copy | Performed by backup/restore |

`check-db` opens the database read-only and does **not** migrate it. Exit code 0
means all executed checks passed; 2 means a check failed or the command errored.
Integrity checks are **not** run automatically at production startup; an
operator decides when to run the expensive full check, ideally against a
copy/backup if desired to bound acquisition I/O contention.

## Restore command and offline replacement

```text
ari-sofar restore --source /path/to/verified-backup.sqlite --destination /new/path/restored.sqlite [--quick]
```

The restore command:

- Requires explicit source and destination paths.
- Verifies the backup first (full `integrity_check` and foreign keys by default;
  `--quick` uses quick_check) and refuses invalid/corrupt/incomplete sources.
- Writes to a **new** destination only; existing destination/sidecars are
  refused. It never replaces a running or existing production database and has
  no overwrite flag.
- Uses the SQLite backup API from a read-only source, writes mode 0600
  temporary/destination files, verifies the restored copy, and cleans up on
  failure.

### Offline replacement procedure (operator-authorized)

1. Stop the production service through the operator-approved procedure and
   confirm no local worker/CLI acquisition owns the logger.
2. Take a fresh verified `backup` of the current database and copy the private
   configuration/sidecars listed above.
3. Restore the chosen backup with `ari-sofar restore --source ... --destination
   /new/path/ari-sofar.sqlite` (new path in the same directory as the intended
   config path, or an explicit path).
4. Inspect `ari-sofar check-db --database /new/path/ari-sofar.sqlite --full`
   and verify the JSON report/schema version.
5. With the service stopped, move the old database and its `-wal`/`-shm`
   sidecars aside (never delete until acceptance) and place the restored
   database at the configured path; restore matching sidecars (`config.toml`,
   retention/acquisition state) from the same point in time or intentionally
   reset operational sidecars according to operator policy.
6. Start the service and verify persisted evidence/API/export without sending
   physical requests beyond normal authorized acquisition.

**Rollback warning:** a newer application/schema (v9) is additive and older
v0.9.1 binaries refuse an unsupported schema version rather than silently
downgrading. Do not assume an older application can safely use a newer schema;
rollback to v0.9.1 requires restoring a matching v8 backup or a verified backup
taken before migration. No production migration is performed by this release;
production deployment/migration requires separate operator authorization.

## Verification fixtures

`tests/test_v092_backup_recovery.py` covers isolated synthetic databases:
backup with metadata and permissions, evidence hash equality (cycles/blocks/
measurements/auxiliary/catalogue/timestamps/values), schema version, integrity
checks, historical query and export byte equality after restore, backup while a
simulated writer is actively acquiring, refusal to overwrite existing
destinations, invalid/corrupt restore sources, incomplete-backup cleanup, and
CLI `check-db`/`backup`/`restore` flows. `tests/test_phase8_2e_recovery.py`
adds complete multi-store profile backup/validate/verify/rehearsal coverage
(directory assets, companion/generic stores, control-audit and selector-audit
chains, restoration obligations, capacity/missing-role refusal and corruption
detection). `tests/test_recovery_tooling.py` covers earlier capacity, manifest,
mode, no-hardlink and read-only inventory checks. No production
database/config/service was touched and no physical device request was made.


## Isolated upgrade/rollback rehearsal commands

Using an isolated configuration `/tmp/opencode/v092-accept/config.toml` (never production paths):

```bash
mkdir -p /tmp/opencode/v092-accept/backups /tmp/opencode/v092-accept/rollback
ari-sofar --config /tmp/opencode/v092-accept/config.toml check-db --full
ari-sofar --config /tmp/opencode/v092-accept/config.toml \
  backup --output /tmp/opencode/v092-accept/backups/pre-v9-schema8.sqlite --full-check
# Authorized migration of isolated DB (no acquisition workers):
ari-sofar --config /tmp/opencode/v092-accept/config.toml status
ari-sofar --config /tmp/opencode/v092-accept/config.toml check-db --full
# Rollback rehearsal to a new path:
ari-sofar restore \
  --source /tmp/opencode/v092-accept/backups/pre-v9-schema8.sqlite \
  --destination /tmp/opencode/v092-accept/rollback/ari-sofar.sqlite
ari-sofar check-db --database /tmp/opencode/v092-accept/rollback/ari-sofar.sqlite --full
```

Sidecars (`config.toml`, retention-state, acquisition-state, meter DB/registry, catalogue files) must be backed up separately as listed above; rollback to v0.9.1 requires the verified schema-v8 backup, not opening schema v9 with the older application. Production migration/deployment requires separate operator authorization; the GitHub v0.9.2 publication does not authorize or perform it. Migration duration and storage requirements depend on the actual database, filesystem and workload; verify backup capacity, free space and rollout duration on the actual database and see acceptance review §3.6 for measured planning headroom.
