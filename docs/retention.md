# Rolling measurement retention

This contract describes the legacy continuous measurement store (used by Labor
and the explicit rollback path). The default ARI shared-acquisition path is
RAM-first: 15-minute detailed history stays in RAM and only compact
minute/hour/day summaries are retained; see
[ram-first-storage](ram-first-storage.md). The rolling behavior below remains
unchanged for existing and legacy stores.

This release adds a rolling measurement recording window to the local
acquisition service. Measurement resolution is unchanged: every stored original
sample inside the window is retained. Retention removes expired history; it does
not downsample, interpolate or rewrite evidence.

Acquisition intervals, Modbus requests, register decoding, measurement
precision, signs, CT/PT handling, calculations, energy integration, catalogue
identities, diagnostic interpretation and the database schema are unchanged.
The current visual language is unchanged.

## Policy

| Configured value | Recording window |
|---|---|
| `6` | 6 hours |
| `12` | 12 hours |
| `24` | 24 hours |
| `48` | 48 hours |
| `168` | 7 days |
| `"unlimited"` / absent | Unlimited (no retention) |

`config.example.toml` sets `retention_hours = 24` for new installations. An
existing `config.toml` without the key remains **unlimited and non-destructive**
until the operator explicitly activates a finite policy. The value is stored in
the local `config.toml` as a single top-level key.

The Settings drawer writes the key atomically, preserves comments and all other
configuration, and validates that nothing except `retention_hours` changed.
Invalid values are rejected. Changing a shorter period (or activating the first
finite period) requires explicit confirmation because older measurements are
permanently removed. A longer period applies without deleting anything.

## Separate System Log retention and operational storage budget

The persistent System Log uses bounded operational storage in the dedicated
`ari-sofar-system-log.sqlite` store:

- Temporal retention **inherits `retention_hours`** (for example six hours on
  experimental systems) so no duplicate retention key is required. There is no
  separate default 30-day System Log retention.
- Optional top-level `system_log_max_size_mb = 50` bounds the combined SQLite
  main, WAL and SHM files; the oldest operational events are pruned first when
  either the time window or the size budget is reached.
- Retention/time checks run every 15 minutes and on startup; additional
  lightweight combined-size checks run during high event volume.
- Freed pages are reused via SQLite's freelist and incremental auto-vacuum;
  automatic full `VACUUM` is avoided.
- Measurement retention (`retention_hours`) does not delete System Log events,
  and System Log pruning never deletes or shortens measurement evidence or
  immutable control/physical audit chains. No archives, backups or measurement
  exports are created automatically.
- Read-only storage accounting is available at `GET /api/v1/storage/overview`
  (alias `/api/v1/system-log/storage`) and in the System Log **Storage
  overview** panel: measurement DB, EMS research DB, System Log DB, control
  audit DB, allocated main files, reusable SQLite freelist space, estimated
  occupied bytes (no dbstat), WAL/SHM, combined filesystem footprint,
  filesystem capacity, bounded in-memory physical growth observations,
  logical-generation status, configured retention periods and automatic
  pruning flags. See [system-log](system-log.md).

## Rolling semantics

The cleanup cutoff is a moving UTC timestamp:

`cutoff = current UTC time - configured duration`

A cycle is expired when its original `started_at` is strictly earlier than the
cutoff. There are no calendar-day boundaries, so midnight, month/year boundaries,
daylight-saving changes and browser inactivity need no special handling. All
application timestamps are stored as UTC with an offset.

A forward wall-clock jump is handled conservatively:

- while the service is running, a wall-clock advance that exceeds monotonic
  elapsed time by more than 5 minutes skips that cleanup run;
- the last committed cutoff is persisted in a sidecar state file, and a later
  run may advance it by at most one configured window per run. A clock jump
  therefore cannot remove an unbounded amount of history in one run.
- a system clock move backwards does not move the cutoff earlier.

## Database relationships and deletion order

The schema remains version 7. No migration was required: the existing
`cycles_device_time` and `auxiliary_device_history` indexes support per-device
cutoff queries, and `blocks_cycle` / `measurements_cycle` support child deletion.

| Layer | Historical measurement evidence | Retention action |
|---|---|---|
| `cycles` | one acquisition cycle | delete when expired, except preserved current knowledge |
| `blocks` | original request/response words for a cycle | delete with its cycle |
| `measurements` | decoded samples and exact timestamps | delete with its cycle |
| `provenance_audit` | audit rows for measurement IDs | delete with the measurement |
| `auxiliary_snapshots` | metadata/diagnostic snapshot lifecycle | delete when expired, except preserved current knowledge |
| `auxiliary_blocks` | original auxiliary words and outcomes | delete with its snapshot |
| `auxiliary_values` | decoded auxiliary observations | delete with its snapshot |

Each batch is one short `BEGIN IMMEDIATE` transaction: audit rows, measurements,
blocks and cycles are deleted child-first; auxiliary values, blocks and snapshots
are deleted child-first. Foreign keys stay enabled. A failure rolls back only the
current batch, so completed batches remain valid and cleanup resumes after a
restart. Tests run `PRAGMA foreign_key_check` and `PRAGMA integrity_check`.

### Persistent device knowledge

The following are preserved independently of the recording window:

- the latest cycle per device (the current presentation), even if older than the
  cutoff;
- the latest block per `(device, name)` and its cycle, preserving the latest
  state, capability mask, internal observation and last failure even when those
  blocks are acquired less often;
- the latest auxiliary snapshot per `(device, kind)`, the latest completed
  snapshot per `(device, kind)`, and the latest snapshot containing each
  parameter. This keeps current Device Details and diagnostic observations,
  including infrequently acquired BMS/metadata fields.
- configuration, catalogues, decoder versions, device identity and firmware
  references live in local configuration/catalogue files and are never touched
  by retention.

Retained older observations keep their original `response_received_at` and are
never presented as newly acquired. Historical charts only show what remains in
the window.

## Background cleanup

`RetentionManager` runs in the acquisition service, not the browser. It starts
with the service when workers are enabled, waits 30 seconds initially and then
runs approximately every five minutes. If a backlog remains, it wakes every
30 seconds until caught up.

Defaults chosen from measured synthetic performance:

- 500 cycles per transaction, 250 auxiliary snapshots per transaction;
- up to 80 cycle batches and 80 auxiliary batches per run;
- 6 second wall-clock budget per run, 20 ms yield between transactions;
- a single non-overlapping job lock;
- a short connection busy timeout inherited from the store (30 seconds); a
  locked database returns a recorded failure/backlog and is retried later.

A measured batch of 500 synthetic cycles (about 64 measurements each) took about
0.12 s; 2,000 cycles took about 0.43 s. These transactions are short enough to
let the 1-second acquisition writer interleave. The effective window may exceed
the configured duration by the cleanup interval or a bounded caught-up backlog,
which is intentional: acquisition is never sacrificed for an exact deletion
deadline.

## SQLite storage reuse

Existing legacy databases use WAL, 4096-byte pages and their original
`auto_vacuum` setting (usually `NONE`). New stores are created with
`auto_vacuum = INCREMENTAL` before the schema tables so bounded retention can
reclaim freed pages explicitly without a full rebuild. Every current `Store`
connection sets an explicit bounded WAL policy: `journal_mode = WAL`,
`synchronous = FULL` (unchanged durability), `wal_autocheckpoint = 4096` pages
and `journal_size_limit = 64 MiB`. A larger autocheckpoint interval reduces
repeated checkpoint rewrites of hot pages while keeping the WAL bounded; a
synthetic steady-state run measured about a 29.9% reduction in logical SQLite
write bytes versus the previous `wal_autocheckpoint = 1000` policy. Retention
runs end with one bounded non-blocking `PRAGMA wal_checkpoint(PASSIVE)` and,
for fresh/incremental-auto-vacuum stores, a bounded `PRAGMA incremental_vacuum`
step (default at most 64 pages); legacy `auto_vacuum=NONE` stores skip that
step. Full `VACUUM` is never automatic.

Deletion frees pages into the SQLite freelist; new measurements reuse them. The
database file may remain at its allocated size, but growth stabilizes after the
working window is established. No ordinary VACUUM is run and no daily rebuild
is scheduled.

### Read-only sidecar safety

Read-only SQLite query and inspection paths share a WAL/SHM sidecar guard. An
active WAL database whose `-shm` sidecar is missing is refused explicitly
(`wal_database_shm_sidecar_absent`) without creating `-wal`/`-shm` files; an
inconsistent `-wal` without `-shm` is always refused. A cleanly closed WAL-header
main file with neither sidecar at all is not a live WAL database: ordinary
application query paths may read that complete main file using SQLite
`mode=ro&immutable=1` (no sidecars created), while storage-overview occupancy,
retention status/plan inspection and RAM-first summary/session inspection report
explicit unavailable status and create no files. Manual deletion of sidecars
while a database may be live is still forbidden.

### Capacity warnings and operator-approved compaction

Storage status/overview warnings report actionable low-disk and substantial
freelist/reusable-page guidance: the measurement-store warning triggers when
reusable bytes reach 32 MiB or 20% of allocated bytes; use an external or
alternate destination with sufficient free space, never delete `-wal`/`-shm`
manually and never auto-VACUUM a live database. Backup and restore preflight
destination capacity (source
output plus a reserve of `max(1 GiB, 5% filesystem)`) and refuse before creating
any file. To reclaim space without touching the live source, an operator may use
the offline compaction command against a new path:

```bash
ari-sofar compact --source /path/to/ari-sofar.sqlite \
  --output /external/path/ari-sofar-compacted.sqlite --full-check
```

It snapshots the source read-only, runs `VACUUM` only on the private temporary
copy, verifies integrity/foreign keys/evidence digest equality and publishes the
new file atomically with mode `0600`. Optional `--enable-incremental-auto-vacuum`
sets incremental auto-vacuum on the new copy only. The source is never
modified; production maintenance still requires separate authorization and a
verified backup.

Measured synthetic evidence:

- 12,000 cycles / 768,000 measurements allocated 190,390,272 bytes;
- deleting 2,500 expired cycles/160,000 measurements in five 500-cycle batches
  took 0.58 s and left 9,531 reusable pages;
- a five-simulated-day recording test with a one-day window showed no further
  file growth after the working set was established;
- a 1,500-cycle delete-and-reinsert test reused freed pages without increasing
  the file beyond a few pages.

The Settings technical details show page count, free pages, reusable bytes, WAL
size, journal mode and auto-vacuum. Reusable page capacity is reported separately
from the allocated file size. No exact maximum file size is promised.

## Settings interface

The existing Settings drawer now starts with a compact **Measurement storage**
section:

- Recording: Continuous
- Retain measurements: 6/12/24/48 hours, 7 days or Unlimited
- Database size
- Available disk space
- Recorded history (oldest/newest and available duration)
- Last cleanup and cleanup status
- expandable SQLite storage details

No permanent dashboard panel was added. A critical disk-space warning or three
consecutive cleanup failures changes the Settings utility label to
**Storage warning** and shows the reason inside the drawer. Statistics are cached
for 15 seconds; no unrestricted measurement `COUNT` runs on every browser
refresh.

## HTTP API

All existing authentication, host-header and origin protections apply.

- `GET /api/v1/storage` — cached policy, file/disk size, available history,
  cleanup state, warnings and technical SQLite details.
- `POST /api/v1/storage/retention` — JSON
  `{"hours": 24, "confirm": true}` or `{"hours": "unlimited"}`. Only the
  documented retention values are accepted. A destructive change without
  `confirm: true` returns `409`; invalid values return `400`. The handler writes
  only the local `retention_hours` key and updates the scheduler.

No endpoint exposes arbitrary file editing, SQL execution or inverter control.

## Historical workspace

Existing samples, step traces, rolling mean/median trends, energy integration,
counter visualization, diagnostic history, pinned inspection, raw evidence and
manual axis limits continue to work for retained evidence. Requests outside the
window return no samples. If a selected sample has already expired, the inspector
now says that it is no longer retained instead of failing. Data can be exported
before it expires with the existing export interface.

## Initial activation on an existing database

The operational database must not be modified during development or synthetic
testing. For the current large database, the safe procedure is:

1. Keep the service running; no restart is required for a read-only estimate.
2. Inspect the expected effect:

   ```bash
   ari-sofar --config config.toml retention status
   ari-sofar --config config.toml retention plan --hours 24
   ```

   `plan` opens the database read-only. It reports total/expired cycles, an
   estimate of expired measurements and blocks from a bounded sample, expired
   auxiliary snapshots, database bytes and the expired fraction.

3. Ensure a recent independent backup exists if the old history is needed. The
   deletion is irreversible without one.
4. Activate 24 hours in Settings (confirm the destructive warning) or set
   `retention_hours = 24` in `config.toml` and restart the service with separate
   authorization. The Settings route applies immediately without a restart.
5. Let the scheduler catch up, or run bounded batches manually (writes only
   expired history, never inverter configuration):

   ```bash
   ari-sofar --config config.toml retention run --confirm --max-batches 20
   ari-sofar --config config.toml retention status
   ```

Deletion itself does not require a duplicate database. It writes through WAL
with bounded transactions and automatic checkpoints. As a practical minimum,
keep free disk space for the WAL and normal acquisition; for a 3.2 GB database
this is far below a full copy. Physical compaction is optional and separate.

## Optional compaction

Retention reuses pages but does not shrink the database file. `VACUUM` is never
automatic. If physical size reduction is wanted, make an independent verified
backup on a destination with capacity, choose an offline maintenance window and
prefer the new-copy compaction command above (it never modifies the live source).
`VACUUM` requires writable SQLite temporary storage in addition to the
destination working copy (the command conservatively preflights enough space for
the snapshot plus working copy plus reserve), takes a write lock for the
duration and cannot run concurrently with acquisition. It is not needed for
rolling operation. Do not manually delete WAL or SHM files.

## Verification

- Full suite: **445 passed, 2 intentionally skipped**.
- `tests/test_retention.py` covers every period, unlimited mode, exact cutoff
  boundaries, UTC and restart state, clock-jump protection, initial/partial
  cleanup, idempotency, foreign-key/integrity checks, latest metadata and
  capability evidence, busy database handling, concurrent acquisition, storage
  reuse and a compressed five-day growth simulation.
- `tests/test_storage_browser.py` covers the Settings section, destructive
  confirmation, policy persistence, warning display, expired-sample messaging
  and responsive layout.
- `tests/test_cli.py` verifies that `retention plan` is read-only and that
  `retention run` requires confirmation.
