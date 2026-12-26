# Backup and Recovery Plan — Phase 8.2A Baseline

Status: **planning/assessment plus offline-verified Phase 8.2E recovery
tooling only**, updated 2026-12-26. No production backup was created; no
production database, configuration, service, backup or filesystem maintenance
was performed; no checkpoint, `VACUUM`, compaction, deletion or service restart
was run; no network, gateway, serial or Modbus request was issued. WP-00
containment remains in force. Phase 8.2E implements the complete profile
manifests (including Phase 8.2D selector audit journals, restoration state,
directory assets and companion store verification), automated integrity/audit-
chain verification and isolated restore rehearsal tooling; production capacity,
execution and sign-off obligations in Section 11 remain outstanding. This document is sanitized: it records file names, modes,
sizes and counts, not credential contents, serials, private network details or
user paths.

Related documents:

- [Backup, integrity verification and recovery](../backup-recovery.md)
- [Rolling measurement retention](../retention.md)
- [RAM-first storage architecture](../ram-first-storage.md)
- [Production reliability audit](production-readiness-audit.md)
- [Measurement integrity audit](measurement-integrity-audit.md)
- [Remediation roadmap](remediation-roadmap.md)
- [Findings register](findings-register.md)

## 1. Objective and safety boundary

The objective of WP-09/DEP-05 is a complete, verified and rehearsed recovery
set for every Workstation/Viewer store and sidecar, every Omarchy
gateway/local-acquisition/EMS-controller store and state file, configuration,
authorization/restoration evidence and deployment revision needed to restore
the system after total host loss.

This baseline establishes:

1. the current read-only storage, sidecar, permission and deployment inventory
   on the Workstation host (the Omarchy host was not contacted);
2. a repeatable consistent-backup, validation and restore-rehearsal design;
3. exact current capacity calculations showing what is possible and what
   remains impossible on the current filesystem;
4. isolated, non-destructive tooling with synthetic tests; and
5. the exact production backup/rehearsal obligations still outstanding.

Nothing in this document or its tooling authorizes physical control, a
production backup, deletion/compaction, service restart or configuration
change. Production backup and restore maintenance require separate explicit
operator authorization.

## 2. Current read-only assessment

Observation time for filesystem sizes below: **2026-12-26T14:04:58Z**.
Live acquisition writes continuously, so WAL sizes and filesystem free bytes
are point-in-time values and fluctuate.

### 2.1 Host and deployment state

| Item | Current read-only observation |
|---|---|
| Workstation/Viewer service | Active/running; user unit file state `disabled`; linger enabled. Unit file mode `0644`. |
| Tunnels | Snapshot, controller, gateway and Labor tunnel user units all `enabled` and active/running; unit modes `0644`/`0664`. The Labor tunnel remains enabled despite its prepared/disabled comment (DEP-08). |
| Tunnel ordering observed | Monitor unit `After`/`Wants` only the default gateway tunnel service; snapshot/controller tunnel ordering is not configured (DEP-07). |
| Active deployment | Revision `0c0ff375ee39…`, version `0.11.0`, schema v9, clean tree, source fingerprint recorded in the runtime active manifest; immutable deployment snapshot count **92**, total **882,104,805 B** (~841 MiB). |
| Previous deployment | Revision `b6c233347057…`, version `0.11.0`, schema v9; active+previous snapshot directories total about **26.8 MB**; all 92 snapshots are retained because pruning is not implemented (DEP-03). |
| Runtime metadata | Runtime directory is owner-only (`0700`); active/service/dependency files are `0600`; runtime backup copies (`12` files) are `0600`. |
| Backups scheduled | No `ari-sofar` backup service or timer exists in user systemd timers; only unrelated system/user timers were present. |
| SSH material | User `.ssh` directory `0700`; private key `0600`; `known_hosts` `0600`; no key/token contents were read. Installed tunnel units require hardening reconciliation per DEP-07. |

### 2.2 SQLite stores and WAL/SHM sidecars

Main-file metadata was read with SQLite URI `mode=ro&immutable=1` and
`PRAGMA query_only=ON`; this reads only the main database file, creates no
sidecars and ignores active WAL frames. WAL/SHM bytes are separate `stat`
observations. Backup decisions must use the online backup API, never a naive
main-file copy.

| Store | Main bytes | WAL bytes | SHM bytes | Freelist pages / bytes / % | Mode / header |
|---|---:|---:|---:|---|---|
| Measurement `ari-sofar.sqlite` | 10,007,539,712 | 11,919,192 (live; fluctuates) | 32,768 | 2,262,345 pages / 9,266,565,120 B / 92.6% | `0644`, WAL header (`write/read=2`), page size 4096, 2,443,247 pages, schema v9, `auto_vacuum=0` |
| EMS research `ari-sofar-ems.sqlite` | 3,171,586,048 | none | none | 742,500 pages / 3,041,280,000 B / 95.89% | `0644`, WAL header, page size 4096, 774,313 pages, `auto_vacuum=0` |
| Control audit `ari-sofar-control-audit.sqlite` | 151,252,992 | none | none | 0 pages / 0 B / 0% | `0644`, rollback-journal header, page size 4096, 36,927 pages, `auto_vacuum=0` |
| System Log `ari-sofar-system-log.sqlite` | 327,680 | 2,418,472 | 32,768 | 1 page / 4,096 B / 1.25% | `0644`, WAL header, page size 4096, 80 pages, `auto_vacuum=2` |

Combined current live SQLite files (including all observed WAL/SHM bytes):
**13,345,109,632 B**. The conservative operational backup output estimate
(main file sizes plus current WAL bytes; excludes SHM and small sidecars):
**13,345,044,096 B** (~12.43 GiB). Raw main-file sizes without WAL:
**13,330,706,432 B** (~12.42 GiB).

The main and System Log stores are live WAL databases with active writers;
`-wal` and `-shm` files change while acquisition runs. They must never be
manually deleted, moved or copied as a substitute for an online backup.

### 2.3 Other recovery-relevant files and directories

| Dependency | Current read-only inventory |
|---|---|
| Workspace directory | Mode `0775`; contains the four live stores above and sidecars/configs. Evidence DBs/sidecars are group/world-readable (`0644`/`0664`), a DEP-09 violation. |
| Private configuration | `config.toml` `0600`; `config.ems.toml` `0600`; `config.toml.acquisition-state.json` `0600`; `ari-sofar.sqlite.retention-state.json` `0664`; obsolete `config.toml.bak` `0664` (permission/rotation finding). |
| Credential material (names/modes only, contents unread) | Monitor config directory `0775` with `snapshot.token`, `controller-api.token`, `controller-config.token` all `0600`. Gateway config directory `0700` with `token`, `command_token`, `labor-token`, `labor-command-token` all `0600`. |
| Authorization records/templates | `physical-authorization-template.json` and `physical-authorization-template-inverter_lab.json` both `0600`; retained authorization records in private evidence (see below), not enabled or printed. |
| Persistent control/recovery state | User state directory `0700`: `restoration-attempt.json` `0600` (327 B), `restoration-attempt.json.events.jsonl` `0600` (1,097 B), `unresolved-session-recovery.json` `0600` (11,324 B). Presence/modes recorded; contents not printed. |
| Control recovery snapshots | Directory `0700`; **114** immutable snapshot files, total **1,696,343 B**, files `0600`. |
| Control profiles | Directory `0700`; **1** profile file (`0600`), total **10,574 B**. |
| Private configuration backups | User config backups tree **269,403 B** across phase/snapshot directories; some directories/files are `0775`/`0644`/`0664` (not all private), while token/config copies are `0600`. |
| Private research/trial evidence | `.private-evidence` tree `0700`, **59** scenario directories, total **20,650,341,513 B** (~19.23 GiB), including retained dual-PCU trial state, EMS execution/state, energy/protection checkpoints, restoration journals, gateway trial audit journal, authorization records, config before/after copies, and offline analysis artifacts. Some raw evidence files are `0644`/`0664`; contents not printed. This is retained evidence, not a live backup. |
| Existing local backups | User backup directory (same filesystem) total **12,257,084,857 B** (~11.42 GiB): an older pre-v0.6.4 acceptance backup and a `v0.10.0-20261224T131639Z` set dated 2026-12-24. The latter contains main DB (3,398,316,032 B), EMS DB (3,171,586,048 B), control-audit DB (148,525,056 B), System Log DB (233,472 B), selected configs/authorization templates/control snapshots/systemd units and checksum/report files. It predates the 2026-12-26 trial and current 10 GB main DB; it is not a current complete set. |
| Catalogues/registers | Versioned `registers/*.toml` files are present in the deployed/runtime paths; backups must record the exact catalogue files/fingerprint used by the restored deployment. |
| Systemd user units and tunnel configuration | Five `ari-sofar` user units installed (`ari-sofar-monitor`, `ari-sofar-snapshot-tunnel`, `ari-sofar-controller-tunnel`, `ari-sofar-tunnel`, `ari-sofar-tunnel-labor`), modes `0644`/`0664`; no backup timer/service. Unit/SSH hardening drift is tracked as DEP-07/DEP-08. |

Not inspected live from this host: the Omarchy gateway, local-acquisition and
EMS-controller live configuration, tokens, summaries/checkpoints/events,
sessions, PCU trial ledger/last-verified records, ownership files, restoration
journal and systemd units. No network or SSH connection was attempted. They
must be inventoried read-only on that host and included in the complete
backup manifest; retained private-evidence copies are historical evidence and
not substitutes for a live backup.

### 2.4 Permission summary

Current private material is mostly owner-only (`0600` files, `0700`
directories), including tokens, private configs, control snapshots, runtime
metadata and SSH key material. Confirmed permission defects at observation
time: SQLite main/WAL/SHM files `0644`; retention-state and obsolete
`config.toml.bak` `0664`; workspace and monitor config directories `0775`;
some private-backup and private-evidence files `0644`/`0664`; user unit files
`0644`/`0664`. Remediation (chmod, UMask and obsolete-backup rotation) requires
operator approval and is not performed here (DEP-09).

## 3. Consistent SQLite backup design

### 3.1 Required backup method

- Use SQLite's **online backup API** from a read-only source connection, as
  implemented in `src/ari_sofar/backup.py` and used by the recovery tooling.
  It captures committed WAL frames consistently while acquisition/controller
  writers remain active, without modifying or checkpointing the source.
- **Never** create a backup by naively copying only `ari-sofar.sqlite` or any
  live DB while `-wal`/`-shm` sidecars exist: committed evidence in the WAL
  would be omitted or torn. Never copy a live WAL/SHM pair as an alternative
  to the online API; never use SQLite `immutable=1` for a backup (it is only a
  sidecar-free main-file metadata inspection path).
- Each `create_backup` operation writes a private `0600` temp file in the new
  destination directory, verifies it, fsyncs and publishes with a
  no-overwrite hard link; it refuses existing destinations/sidecars/metadata
  and cleans incomplete files on failure. A `.backup.json` metadata file
  (`0600`) records source/backup distinction, schema version, bytes, SQLite
  version, verification report and restore policy. If hard links are not
  supported, refuse rather than fall back to a non-atomic/unsafe copy.
- Never call `VACUUM`, manual checkpoint/truncate, delete WAL/SHM, compact,
  prune or rewrite live production stores as part of backup or inventory.
- Back up every store and sidecar as one point-in-time set:
  - Workstation/Viewer: `ari-sofar.sqlite`, `ari-sofar-ems.sqlite`,
    `ari-sofar-control-audit.sqlite`, `ari-sofar-system-log.sqlite`, private
    configs, acquisition/retention state, tokens, authorization templates/
    records, `control-recovery-snapshots/`, `ari-sofar-control-profiles/`,
    runtime active/previous deployment manifests and required immutable
    deployment snapshots, systemd user units, SSH tunnel configuration and
    host-key verification material.
  - Omarchy gateway/local acquisition/EMS controller: gateway config/rules/
    tokens/audit, local-acquisition config/authorization/ownership state,
    `summaries.sqlite3`, `energy_state.json`, `protection_state.json`,
    `events/`, `sessions/`, PCU dual restoration journal/trial ledger/
    last-verified records, EMS controller config/execution state/original
    restoration snapshot/journal/events, remote systemd units and tunnel/key
    configuration.
- Sidecar files (config/state/checkpoints/journal/tokens) must come from the
  same maintenance point or have a documented bounded skew; plain files are
  copied atomically to new `0600` paths (temp file, fsync, no-overwrite hard
  link) with SHA-256 recorded in the recovery manifest.
- Manifest sets must record every required role and fail validation when any
  required store is missing, a hash/size/byte count differs, verification
  failed, or a private file mode is unsafe.

### 3.2 Manifest scope profiles and provenance

The recovery tooling (`src/ari_sofar/recovery.py`) enforces explicit scope
instead of treating any non-empty manifest as complete:

* `create_backup_set` accepts `profile` (`workstation_viewer` or
  `omarchy_control` role sets), explicit `required_roles`, or
  `declare_complete_scope=True`; missing required roles are refused before any
  destination directory/temp file is created. An incomplete manifest records
  `scope.complete=false`.
* `validate_backup_set` and `rehearse_restore_set` fail closed by default when
  `scope.complete` is false, required roles are missing, requested profile
  roles are not declared, provenance fields are absent, hashes/modes/sizes
  differ, or verification failed. Subset inspection requires an explicit
  `--allow-incomplete`/`require_complete=False` and is never reported as a
  complete recovery set.
* Manifests record provenance: application version, deployment revision/
  deployment ID/revision source, dependency-spec fingerprint, Python/package/
  venv fingerprint, SQLite version and creation time; SQLite `.backup.json`
  metadata records application/deployment/dependency/venv provenance in
  addition to the existing schema, bytes, SQLite version, verification report
  and hashes.
* Profile role names describe the complete per-host recovery set; directory
  contents (private evidence, snapshots, sessions/events) must be packaged as
  explicit file/archive assets under declared roles, not silently omitted.

### 3.3 Integrity verification

Per-store verification must include:

1. `PRAGMA quick_check` by default and full `PRAGMA integrity_check` for
   periodic/final verification of smaller stores or offline copies;
2. required schema/tables/indexes check for schema v9;
3. `PRAGMA foreign_key_check`;
4. backup metadata `verification.ok == true`, byte size and schema match;
5. SHA-256 match between manifest and backup file, and `0600`/`0700` mode
   checks;
6. application-level evidence/audit checks after restore: evidence exports and
   hashes, audit hash-chain continuity, control snapshot/restoration-obligation
   records, and snapshot/history semantics. Integrity checks prove structural
   and relationship consistency; they do not prove physical measurement
   accuracy.

Full live checks are expensive on the 10 GB main DB; use offline copies or
authorized maintenance windows to bound acquisition I/O contention.

## 4. Capacity requirements and current feasibility

### 4.1 Calculation policy

For a proposed backup set, average per-asset conservative estimates are:

- SQLite asset: `max(main_file_size, page_count * page_size) + current_WAL_bytes`
  (full copy estimate plus observed WAL churn; small metadata/manifest overhead
  is negligible at this scale);
- plain file asset: current file size;
- total required = `sum(estimated_output_bytes) + working_bytes + reserve_bytes`;
- default reserve policy: `max(1 GiB, 5% of destination filesystem total)`,
  matching the reliability acceptance reserve;
- preflight must calculate/refuse **before creating** any destination
  directory, temp file or backup metadata. The tooling refuses with
  `RecoveryCapacityError` and writes nothing when insufficient.

### 4.2 Current calculations (2026-12-26T14:04:58Z)

| Quantity | Current bytes | Approx. |
|---|---:|---:|
| Filesystem total | 249,793,179,648 | 232.64 GiB |
| Filesystem used | 225,729,249,280 | 210.23 GiB |
| Filesystem available | **11,300,560,896** | **10.52 GiB** (df 96% used; 4.5% available of total) |
| Operational SQLite backup output estimate (main+WAL, EMS, audit, System Log+WAL) | **13,345,044,096** | **12.43 GiB** |
| Raw main DB sizes (no WAL) | 13,330,706,432 | 12.42 GiB |
| Raw shortfall before reserve (`output − available`) | **2,044,483,200** | **1.90 GiB** |
| Default policy reserve `max(1 GiB, 5% × total)` | 12,489,658,982 | 11.63 GiB |
| Required with default reserve (`output + reserve`) | **25,834,703,078** | **24.06 GiB** |
| Shortfall with default reserve | **14,534,142,182** | **13.53 GiB** |
| Existing older local backups on same filesystem | 12,257,084,857 | 11.42 GiB |
| Private research/trial evidence on same filesystem | 20,650,341,513 | 19.23 GiB |
| Immutable deployment snapshots (92) on same filesystem | 882,104,805 | 841 MiB |

If the private research/trial evidence archive is included in the same
full-host-loss backup policy, the operational estimate plus that archive is
about **33,995,385,609 B** (~31.66 GiB) raw; with the current 5% reserve that
is about **46,485,044,591 B** (~43.29 GiB). Keeping all 92 deployment snapshots
adds another ~0.88 GB; retaining multiple backup generations, sidecars,
research evidence or future database growth requires further headroom.
Provision an independent destination with at least **~50 GiB** for an initial
complete operational+research set at current sizes, and size the final target
from the actual retention policy, generations and growth (e.g. 60–100 GiB or
more for multiple generations).

### 4.3 What remains impossible on-host

- **A complete production backup set cannot be created on the current
  filesystem.** Even the operational SQLite output alone exceeds free space by
  ~2.04 GB before any reserve; with the required reserve it exceeds free space
  by ~14.53 GB. Main DB (10.0 GB) alone would leave insufficient room for
  acquisition WAL/growth, other stores and the reserve.
- **A full offline restore rehearsal cannot be placed on-host** because
  restored copies have comparable size and there is no space for both the
  backup set and restored destinations.
- No `VACUUM`, compaction, checkpoint or deletion was performed or should be
  used to make room without a verified independent backup and explicit
  operator approval; deleting WAL/SHM manually is prohibited.
- Existing backups/private evidence are on the same filesystem and do not
  protect against total host loss. Moving/archiving them externally is a
  separately authorized operator operation, not performed here.
- Backup automation is not scheduled; no current `.backup.json` complete set
  exists for today’s stores. DEP-05 and WP-09 remain **Open**.

## 5. Atomic state/config preservation and credential permissions

- All private files should be `0600` (or stricter) and private directories
  `0700` (or stricter), with service `UMask=0077`; backup copies preserve
  owner-only permissions. Tokens, authorization templates/records and config
  backups are excluded from Git and never printed.
- Copy plain config/state/credential files to new destinations with temp file
  `0600`, fsync, no-overwrite link/atomic publish and SHA-256 in the private
  manifest; never copy over an existing file or silently merge/skew state.
- Preserve from the same point in time: `config.toml`, `config.ems.toml`,
  acquisition/retention state, authorization templates/records, restoration
  attempt/events and unresolved-session recovery records, runtime deployment
  manifest and active/previous deployment revision, control snapshots/profiles,
  systemd user units and SSH tunnel config. On Omarchy include local
  acquisition config/state/summaries/energy/protection checkpoints/events/
  sessions, PCU restoration journal/trial ledger/last-verified records, EMS
  controller state/original restoration snapshot/journal and gateway rules/
  tokens.
- Current mode violations (Section 2.4) require an approved chmod/UMask
  remediation and rotation/removal of the obsolete world-readable config
  backup; no permission changes were made here.

## 6. Independent backup destination requirements

- Destination must be a **separate physical filesystem/device**, ideally
  off-site or removable media, verified by mount/device identity and not on
  the same filesystem as any source (the tooling reports
  `independent_filesystem`; `--require-independent` refuses same-filesystem
  operation).
- It must not be inside the workspace, private evidence, runtime deployment
  tree or Git repository; keep backups out of Git and out of world-readable
  shared directories.
- Capacity must satisfy the preflight formula above before creating any
  destination; hard-link support is required for the atomic no-overwrite
  publish policy. Never fall back to silent overwrite or partial copy.
- Destination should be encrypted/access-controlled as appropriate for
  credentials and evidence, with owner-only permissions on files and
  directories; manifest/metadata must contain hashes only, never token/secret
  contents.
- A scheduled recurring backup service/timer, retention/rotation policy,
  off-site copy and periodic restore rehearsal are required but are not
  created or enabled in this baseline; enabling them needs separate operator
  approval.
- After copying to external storage, verify hashes and perform a restore
  rehearsal from that external copy before calling it a verified backup.

## 7. Restore ordering and safety (no unintended inverter commands)

Restore is an operator-authorized offline procedure; never restore over a
running or existing database (`restore` and the recovery tooling refuse
existing destinations and do not overwrite).

1. **Contain and authorize:** confirm operator approval and WP-00
   containment; stop affected services through the approved procedure; confirm
   no acquisition worker, gateway command path or EMS controller owns any
   logger/serial channel. Do not contact the inverter/logger for restore.
2. **Preserve current state:** move/copy the current database and sidecars
   aside without deleting them; record hashes. Take a fresh backup only if a
   verified destination with capacity exists; otherwise preserve files and
   record the inability to back up on-host.
3. **Restore deployment/runtime:** restore/verify the matching immutable
   deployment revision (version/schema/dependency lock/venv fingerprint) and
   catalogue files; keep active and previous verified snapshots for rollback.
   Do not mix revisions across hosts without a reviewed compatibility matrix.
4. **Restore config and credentials:** restore private configs, acquisition/
   retention state, tokens and authorization templates owner-only (`0600`/
   `0700`), systemd user units, SSH tunnel/known-hosts configuration and
   catalogue files. Review authorization records and physical credentials: do
   not re-arm physical authority automatically.
5. **Restore SQLite stores to new paths:** verify the backup metadata/manifest
   first, restore each store with `restore_backup`/`ari-sofar restore` to a
   new path, run full integrity/schema/FK checks and compare evidence/audit
   hashes and exports. Only after acceptance swap the restored files into the
   configured paths with services stopped; keep old DB/WAL/SHM aside for
   rollback.
6. **Restore sidecars and safety state safely:** restore restoration-attempt/
   events, unresolved-write records, control snapshots, Omarchy summaries/
   energy/protection checkpoints, events/sessions, PCU restoration journal/
   trial ledger/last-verified and EMS controller state. Force fail-closed
   control state: keep `[pcu_dual] enabled=false`, gateway
   `pcu_telemetry.configured=false` and no selector command rules, no active
   physical authorization, and do not replay unresolved writes. If restored
   EMS state indicates `active_regulation`, treat it as unverified/fail-closed
   and reconcile with explicit operator approval rather than silently
   resuming physical regulation.
7. **Start in read-only/control-disabled order:** bring up host networking,
   SSH tunnels (pinned host key; verify unit ordering), read-only gateway/
   local acquisition, then Viewer; verify APIs/snapshots/history/audit and
   absence of unexpected Modbus writes or selector actions. Verify selector
   restoration evidence read-only where available; do not issue physical
   selector/inverter writes during restore verification.
8. **Post-restore verification:** check DB integrity/foreign keys/schema,
   manifest SHA-256s, audit hash chains, restoration obligations, evidence
   export/hash equality, private modes, systemd unit state/linger/ordering,
   storage reserve and snapshot/API health. Only then consider a separately
   authorized physical-control re-enablement/re-trial.

## 8. Offline restore rehearsal

- **Already completed in this baseline:** isolated synthetic tests in
  `tests/test_recovery_tooling.py` create a real schema-v9 WAL database with
  committed WAL data, take a verified backup set with the existing online API,
  validate manifest sets, restore into a new directory, verify integrity/
  hashes/WAL data and assert no source mutation and no destination overwrite.
- **Not yet performed:** a full production restore rehearsal on an independent
  destination. Required once external capacity exists: copy the complete
  backup set to new storage, restore every store to new paths, run full
  checks, audit/evidence hash equality, sidecar/permission checks, startup
  with physical control disabled and no inverter writes, verify restoration
  obligations, and record elapsed time/RTO and failures.
- Tooling entry points (all take explicit paths; never default to production):

```bash
# Read-only inventory (stat + main-file immutable SQLite metadata)
python -m ari_sofar.recovery inventory --item main=/path/to/ari-sofar.sqlite

# Capacity plan/refusal (no writes); exit 2 when insufficient
python -m ari_sofar.recovery capacity \
  --destination /path/to/new-backup-dir \
  --source main=/path/to/ari-sofar.sqlite

# Create a new verified backup set + private manifest (new destination only)
python -m ari_sofar.recovery backup-set \
  --destination /path/to/new-backup-dir \
  --source main=/path/to/ari-sofar.sqlite \
  --source config=/path/to/config.toml --full-check

# Validate an existing manifest set
python -m ari_sofar.recovery validate --manifest /path/to/new-backup-dir/RECOVERY-MANIFEST.json

# Offline rehearsal into a new destination only
python -m ari_sofar.recovery rehearsal \
  --manifest /path/to/new-backup-dir/RECOVERY-MANIFEST.json \
  --destination /path/to/new-restore-dir
```

## 9. Total host loss recovery procedure

1. Confirm the independent external recovery set (manifest, all backup files,
   metadata, hashes) is available and verified on replacement hardware; keep
   original host evidence offline if accessible.
2. Rebuild the Workstation host from trusted installation media; install the
   pinned Python/runtime/dependency lock and matching immutable deployment
   revision (current baseline `0c0ff37`, `0.11.0`, schema v9; previous
   `b6c2333` for rollback only if schema-compatible). Restore catalogues and
   systemd user unit/linger/tunnel configuration.
3. Restore Workstation private config/tokens/authorizations/control snapshots/
   restoration state, then restore the four SQLite stores to new paths with
   full verification and swap offline; never restore over a running DB.
4. Rebuild/inventory the Omarchy gateway/local-acquisition/EMS controller host
   with its approved immutable revision, restore its gateway/local configs,
   tokens, authorization/ownership state, summaries/checkpoints/events/
   sessions, PCU restoration/trial/last-verified records, EMS controller
   state/original restoration snapshot/journal and systemd units/tunnels.
5. Keep automated dual-PCU and physical command authority disabled; preserve
   restoration obligations and fail-closed EMS state; verify data-path
   connectivity read-only, then obtain separate explicit owner approval before
   any physical re-enablement or trial. Never auto-replay unresolved writes.
6. Run post-restore checks from Section 7, document recovered evidence/audit
   consistency and remaining unproven items, and retain an offline copy of the
   recovery evidence.

## 10. Compatibility and rollback requirements

- Current application version is `0.11.0`, schema v9, active revision
  `0c0ff37`, previous `b6c2333`; both active and previous deployment snapshots
  must remain available for rollback (DEP-03 pruning must preserve them).
- Backup manifests/metadata must record application/revision, schema version,
  dependency lock/venv fingerprint, SQLite version, created time, hashes and
  verification reports. An older application/schema binary must not open a
  newer schema silently; rollback requires a matching verified backup
  (including pre-migration schema copies if downgrading) and verified rollback
  environment (DEP-04/DEP-06/DEP-10).
- Restore only into new paths; keep old databases and sidecars aside until
  acceptance. Version drift across hosts must be checked against the
  compatibility matrix before restore or deployment.

## 11. Exact remaining production backup requirements

The following are **not yet complete** and must remain tracked as WP-09/DEP-05
open work until verified:

- [ ] Operator-approved independent external destination with sufficient free
  space (current operational set estimate ~13.35 GB output / ~25.83 GB with
  default reserve; ~43.29 GB with current private research evidence; final
  target must include retention/generation growth headroom, e.g. ≥~50–100 GB).
- [ ] Read-only on-host inventory of the Omarchy gateway/local-acquisition/EMS
  controller dependencies (not accessible/reachable from this Workstation
  assessment) and inclusion in the complete manifest.
- [ ] Complete verified backup of all Workstation stores, private configs,
  acquisition/retention state, tokens, authorization/restoration records,
  control snapshots/profiles, active/previous deployment manifests/snapshots,
  catalogs, systemd units and SSH tunnel config, plus Omarchy stores/state/
  configs/journals/checkpoints/last-verified records; no store may be reported
  complete if missing.
- [ ] Full integrity/FK/schema/metadata/hash-chain/export hash verification,
  permission checks and manifest validation on the produced set.
- [ ] Offline restore rehearsal from the produced set to new paths on
  independent storage, including startup with physical control disabled and
  no unintended inverter commands; record durations/RTO and evidence.
- [ ] Decide and document whether the ~20.65 GB private research/trial
  evidence and all 92 immutable deployment snapshots (or only active/previous)
  are in backup scope; archive externally with retention policy as approved.
- [ ] Operator-approved permission remediation (`0600`/`0700` and UMask),
  obsolete `config.toml.bak` rotation/removal and unit/SSH hardening
  reconciliation (DEP-07/DEP-08/DEP-09).
- [ ] Separately authorized scheduled recurring backup timer/service,
  retention/rotation and off-site copy verification; none exists today.
- [ ] Deploy WP-07 backup capacity-refusal integration and verify it with the
  actual independent destination; WP-09 offline tooling is implemented and
  synthetically verified, but no production complete backup or restore
  rehearsal exists. Until an authorized external backup is produced, verified
  and rehearsed, do not claim a verified complete backup or production-ready
  restore.
- [ ] Explicitly authorize and install the placeholder backup user timer/service
  (`docs/ari-sofar-backup.service.example`,
  `docs/ari-sofar-backup.timer.example`) and decide backup generation retention;
  nothing is scheduled or enabled in code or production.

## 12. Tooling and tests

- Module: `src/ari_sofar/recovery.py` (stdlib only; imports existing
  `ari_sofar.backup` online backup/restore/check functions). It provides
  `inventory_paths`, `audit_private_permissions`, `estimate_backup_capacity`,
  `require_backup_capacity`, `create_backup_set`, `validate_backup_set`,
  `rehearse_restore_set` and a `python -m ari_sofar.recovery` CLI.
- It never defaults to production paths, never opens live SQLite databases
  writable/immutable-sidecar-mutating, never runs maintenance SQL, never
  overwrites destinations, and refuses capacity/no-hard-link conditions before
  creating output.
- Focused synthetic coverage: `tests/test_recovery_tooling.py` (capacity
  refusal before creation, WAL-aware schema-v9 backup/validate/restore
  rehearsal, missing-role/hash/mode validation, read-only inventory with no
  sidecar creation, private permission checks, no source mutation and no
  destination overwrite, CLI inventory/capacity refusal).
- Limits: inventory metadata is main-file only via immutable read-only and
  deliberately ignores active WAL frames; full evidence/audit-chain checks and
  human-reviewed restore remain required. The tooling is not itself a
  production backup and does not grant authorization to run one.

## 13. Phase 8.2E offline tooling update

- Profiles now include restoration attempt/events/unresolved-session recovery,
authorization templates/records, catalogues, deployment manifests, PCU
commissioning authorization/journal, local ownership/authorization and both
selector audit journals (`pcu_dual_selector_audit`,
`pcu_commissioning_selector_audit`). Directory roles are supported as explicit
private directory assets with per-member hashes/modes.
- `backup.py` detects/validates known companion SQLite store kinds while
preserving strict schema-v9 measurement validation; `recovery.py` adds the
`verify` CLI, read-only control-audit and selector-audit chain verification,
restoration obligation checks, and restore-rehearsal verification.
- Focused synthetic coverage: `tests/test_phase8_2e_recovery.py`; all
previous recovery/storage/migration tests still pass. No production backup,
restore, scheduling or permission remediation was performed.
