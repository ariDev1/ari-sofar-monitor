# RAM-first storage architecture

Phase 8.2B interval, checkpoint, coverage and attribution rules are specified in
the [energy accounting contract](reliability/energy-accounting-contract.md) and
[measurement integrity contract](reliability/measurement-integrity-contract.md);
offline validation is recorded in the
[Phase 8.2B validation record](reliability/phase8-2b-validation.md).

Status: implemented on the ARI shared-acquisition path and included in the
stable `v0.11.0` release; Labor remains on its existing Workstation path and is
not migrated by this contract.

## Runtime split

| Plane | Authority / state | Persistence |
|---|---|---|
| Live acquisition | Omarchy local owner, immutable RAM snapshot with original raw words, timestamps, freshness and provenance | Last-known protection/control raw state on change; no continuous cycle history |
| Live visualization | Viewer consumes the authenticated Omarchy snapshot API | None on Workstation |
| Regulation | Existing autonomous controller and safety/authorization gates | Existing atomic state, desired/reference, restoration snapshot, recovery and immutable command audit |
| Recent history | Omarchy RAM ring (`history_seconds`, default 900 s / 15 min) plus compact bounded 60-minute raw AC/PV/state block history enumerated independently of the decoded ring | RAM only; compact packed raw words/provenance with time (`3600 s`) and cycle (`3660`) bounds; Viewer on-demand AC/PCC/PV reconstruction and bounded cache without duplicate decoded storage or permanent recording |
| Energy/statistics | Continuous in-RAM integration from snapshot power | Compact minute/hour/day summaries with coverage, quality, gaps and separately labelled device counters |
| Events | Change-based detector in the Omarchy owner | Existing bounded rotating event journal; no per-poll or unchanged-value events |
| Research/Diagnostics | Explicit operator-started session | Isolated SQLite capture with selected channels, duration and byte quota; raw-before-decode preserved |
| Legacy measurement history | Existing SQLite schema v9 and local recorder | Explicit rollback/Labor only; existing files are preserved and never deleted or migrated destructively |

The acquisition and regulation paths perform only memory updates and enqueue
bounded persistence work. One background writer owns summary SQLite writes,
energy/protection checkpoints, event journal appends and active-session writes.
A full queue is reported as an error/counter and never blocks acquisition.

## Omarchy configuration

`config.local-acquisition.example.toml`:

```toml
[recording]
enabled = true
mode = "summaries"              # summaries | legacy | off
history_seconds = 900.0
minute_retention_days = 7
hour_retention_days = 730
day_retention_days = 3650
energy_checkpoint_interval_s = 60.0
session_max_duration_s = 3600.0
session_max_bytes = 67108864

# Explicit rollback checkpoint to the previous continuous SQLite recorder.
# mode = "legacy"               # or legacy_continuous = true
```

* `summaries`: RAM ring + continuous RAM energy integration + background
  minute/hour/day summaries (default).
* `legacy`: previous continuous `measurements.sqlite3` recorder, including its
  time/row retention settings. Only use for rollback/comparison.
* `off`: RAM live snapshot/ring only; explicit operator sessions remain
  available.

Local owner state files:

* `summaries.sqlite3` — compact summaries only (`summary_minute` rows plus
  hourly/day rollups; no raw blocks or per-sample rows).
* `energy_state.json` — atomic checksummed v2 energy/coverage/gap accumulator
  checkpoint (partial bucket state, restart markers, integrated watermarks;
  corrupt/malformed/wrong-device/newer files fail closed with an explicit
  event; legacy v1 accepted with counters preserved and continuity reset).
* `protection_state.json` — last-known protection/control raw state on change;
  explicitly marked **last-known, not current after restart**.
* `events/` — existing bounded rotated owner event journal, including
  change-based communication/state/protection events.
* `sessions/session-<id>.sqlite3` + manifest JSON — operator-started captures.

## Viewer and API

* `GET /api/v1/devices/inverter_home/latest` — for `shared_snapshot`, projected
  read-only from the Omarchy snapshot. No Workstation measurement row is needed.
* `GET /api/v1/devices/inverter_home/diagnostics` and registry `communication`
  freshness for `shared_snapshot` are projected from the authoritative Omarchy
  RAM snapshot (`freshness_source: omarchy_ram_snapshot`), not legacy persisted
  SQLite cycles/blocks. Snapshot age/outcome/block failures still mark genuine
  stale or failed communication explicitly.
* `GET /api/v1/devices/inverter_home/local-history` and
  `/omarchy-history` — 15-minute decoded RAM samples for recent windows and
  compact minute/hour/day summaries for longer windows; retained AC/PCC/PV
  channels reconstruct exact samples from the compact 60-minute raw blocks
  when requested through History (failed/missing intervals remain explicit).
* `GET /api/v1/devices/inverter_home/energy` — calculated from persisted compact
  local integration summaries for shared-snapshot ARI.
* `GET /api/v1/storage` — includes `ram_first` status/session summary when ARI
  uses `shared_snapshot`.
* `GET /v1/sessions` and `POST /v1/sessions/start|stop` on the Omarchy local
  API; the Viewer proxies these as
  `/api/v1/devices/inverter_home/recording-sessions[/start|stop]`.
* `GET /v1/sessions/{id}/history` — bounded read-only session history.
* `GET /v1/history/blocks` — bounded read-only retained raw AC/PV/state block
  observations for the compact 60-minute window with incremental `after`
  cursor, exact block timestamps, provenance/outcome and window retention facts
  (`raw_history_seconds=3600`, `decoded_history_seconds=900`); used by the
  Viewer to reconstruct AC/PCC/PV electrical and calculated measurements
  without decoded duplication or additional Modbus requests.
* Summary storage status/counts/bounds are cached and incrementally maintained
  on summary writes/prunes (with a one-time initialization and consistency
  refresh for manual SQL) so History and `/v1/status` do not scan the summary
  table on every request; missing WAL/SHM sidecars remain explicit unavailable
  without side effects.
* Settings reuses the existing measurement-storage section: it shows RAM ring,
  compact summary counts and an explicit Research/Diagnostics capture control.
  It does not add a new workspace or continuous-research UI.

All session endpoints are authenticated loopback/TLS owner-only endpoints. They
grant no inverter write authority and issue no additional Modbus requests;
capture consumes existing snapshots/on-demand responses.

## Workstation rollback checkpoint

Top-level `config.toml`:

```toml
# Default false: ARI shared_snapshot cycles are authoritative on Omarchy.
# Set true only for the explicit legacy Workstation history mirror rollback.
shared_snapshot_persist_history = false
```

With the default, a `shared_snapshot` ARI worker still evaluates the snapshot
for diagnostics/system-log behavior and may persist auxiliary diagnostic/control
evidence, but writes zero `cycles`, `blocks` or `measurements` rows. Labor’s
storage behavior is unchanged.

## Change-based events

Events are emitted on transitions only: block communication outcome/freshness
changes, essential-block initial unavailability, operating-state changes, and
protection/control raw changes in fault words, BMS alarm/protection words,
mode/timeout/schedule, battery limits and capability masks. Routine successful
polls, unchanged values and BMS telemetry (SOC/voltage/current) are not events.
Repeated failures are represented by transitions/counters rather than a row per
poll.

## Preserved safety and evidence

* Read-only FC03 acquisition, register allowlists, channel ownership, 20 ms RTU
  gap, timeouts, no-retry and no-silent-fallback behavior are unchanged.
* Physical-control authorization, gateway command rules, preflight, ownership
  handover, immediate readback, no automatic retry, restoration obligations and
  crash recovery are unchanged.
* `ari-sofar-control-audit.sqlite`, `control-recovery-snapshots/` and command
  readback/audit evidence remain immutable and are not auto-pruned.
* Read-only summary/session/status inspectors use the shared WAL/SHM sidecar
  guard: a WAL-mode database missing its `-shm` sidecar is reported unavailable
  (`wal_database_shm_sidecar_absent`) without creating `-wal`/`-shm` files; live
  WAL data is never read with unsafe immutable mode. Summary/min/hour/day
  databases are created with incremental auto-vacuum and bounded WAL/checkpoint
  policy; optional offline compaction is a separate authorized operation.
* Existing measurement, EMS research, local recorder, CHINT and audit databases
  remain in place as evidence archives. Migration never deletes, truncates or
  bulk-rewrites them.
* Existing long-form research evidence can still be read by the existing
  read-only APIs/CLI/export tools; new detailed capture is explicit and bounded.

## Migration sequence and validation

1. **Preserve/rollback:** checksum and back up existing databases; keep all
   legacy files in place. Rollback is `recording.mode = "legacy"` on Omarchy
   and/or `shared_snapshot_persist_history = true` on Workstation.
2. **Validate RAM-first path offline:** synthetic tests verify snapshot
   provenance, RAM ring bounds, energy gap non-bridging, summary coverage,
   change-only events, session channel/duration/quota limits, no Workstation ARI
   cycle rows, and viewer latest/history/energy projection.
3. **Validate Viewer:** verify latest values, battery comparison, persistent
   history window and summaries against the legacy path on synthetic replay
   data before relying on it operationally.
4. **Cut over:** enable default `summaries` and `shared_snapshot_persist_history
   = false`; confirm no `measurements.sqlite3` growth, no Workstation ARI cycle
   row growth, bounded summary/event growth and unchanged acquisition latency.
5. **Archive:** leave legacy databases untouched/read-only. Any later deletion
   or compaction is a separate authorized operation after backup review.

## Resource expectations

At 1 Hz, legacy continuous ARI history is millions of measurement rows/day and
hundreds of MB to >1 GB/day per device. The RAM-first normal path instead keeps
a bounded 15-minute decoded RAM ring (typically a few MB), a compact 60-minute
raw AC/PV/state block store (synthetically ~1.94 MB retained object graph for
15 minutes and ~6.68 MB for 60 minutes, ~+4.5 MiB owner RSS over the
15-minute baseline), compact summaries (tens of MB per bounded retention
window), a small event journal and a <1 MB atomic checkpoint. Detailed capture
is limited to explicit session quotas. The Viewer decodes/derives supported
AC/PCC/PV measurements on demand and caches bounded raw observations locally
(8 entries, max 4,096 observations per entry) without caching decoded series
or adding permanent recording. See
[history performance and reconstruction](engineering/history-performance-reconstruction.md)
for synthetic/host-baseline measurements, the compact 60-minute implementation
benchmark and its explicit non-deployment status.
