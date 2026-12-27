# Phase 8.5C lightweight acceptance harness — architecture adaptation and review (2026-12-27)

Status: **offline/synthetic implementation verification and independent review
only.** No deployment, production configuration/database/service change,
physical command, inverter/selector write, serial port access or `/mnt` access
was performed. No component/full regression was run per task constraints.

## 1. Architecture adaptation

The Phase 8.3 acceptance harness (`src/ari_sofar/acceptance.py`) remains
backward-compatible for `viewer_sqlite` evidence, but now directly supports the
deployed split architecture via `--architecture owner_snapshots` or
`--owner-config`:

- **Independent owners:** each owner target is an authenticated read-only local
  acquisition API (`/v1/health`, `/v1/snapshot`, `/v1/status`, Bearer token)
  with explicit per-owner device ID, host label, PID, summary SQLite store(s),
  checkpoint path and watch paths. ARI Omarchy and Labor Toshi are observed
  independently in the same run; no shared Viewer database is required.
- **Acquisition continuity and gaps:** snapshot sequence, cycle start/complete
  timestamps, communication outcome, poll cadence and per-owner trailing
  silence are evaluated with existing `max_cycle_gap_s`,
  `max_collector_gap_s`, `max_unexplained_gaps` and annotation semantics.
  Recorded communication failures classify gaps explicitly; unexplained gaps
  fail.
- **Measurement integrity and PCU attribution:** every successful/fresh owner
  snapshot block must carry raw words of the expected count, request/response
  timestamps, catalogue/config/gateway/owner provenance and read-only markers.
  Selected PCU blocks must have a consistent selector bracket and verified
  identity/serial whenever fresh; withheld attribution must expose no fresh raw
  value, preserve validated withheld raw evidence, and unverified selected
  identity evidence is flagged fail-closed (`pcu_attribution`). Optional dual-PCU publication
  validates restoration, module identity/serial consistency, raw blocks and
  energy counters fail-closed.
- **Energy continuity:** owner status `recording.energy` counters, checkpoint
  recovery state and optional dual-PCU energy must remain finite, non-decreasing
  and present across samples; counter decreases and explicit external
  gap/unhealthy overlaps honor documented maintenance annotations, while
  counter disappearance, malformed evidence and corrupt checkpoint recovery
  remain unconditional integrity failures.
- **Resource usage and recovery:** per-owner `/proc` RSS/peak/threads/FDs,
  filesystem reserve and summary SQLite/WAL growth use existing thresholds;
  start/end recovery validates each owner summary SQLite store, energy
  checkpoint checksum/structure and optional backup manifest.
- **Viewer independence:** continuous Viewer SQLite recording is not required;
  summary SQLite stores are the owners' compact stores, not Viewer
  `measurements.sqlite3`. An optional Viewer URL probe is informational only:
  Viewer shutdown/restart is recorded as availability/outage evidence and never
  gates acceptance.
- **Thresholds/fail-closed:** existing acceptance threshold keys/defaults,
  pre-registration immutability/resume checks, read-only GET-only boundary,
  HTTP latency/error thresholds, liveness checks, 7-day backup-manifest
  requirement and unexplained-failure rules are preserved.

Example owner manifest (paths/credentials are operator-owned and outside Git):

```json
{
  "contract": "ari_sofar_acceptance_owners_v1",
  "owners": [
    {
      "device_id": "inverter_home",
      "host_label": "ARI Omarchy",
      "url": "http://127.0.0.1:18082",
      "token_file": "/owner-only/ari-owner-api.token",
      "pid": 1234,
      "pid_file": "/owner-only/ari/state/owner.pid",
      "summary_database": "/owner-only/ari/state/summaries.sqlite3",
      "checkpoint_path": "/owner-only/ari/state/energy_state.json",
      "watch_paths": ["/owner-only/ari/state"]
    },
    {
      "device_id": "inverter_lab",
      "host_label": "Labor Toshi",
      "url": "http://127.0.0.1:18083",
      "token_file": "/owner-only/labor-owner-api.token",
      "pid": 2345,
      "pid_file": "/owner-only/labor/state/owner.pid",
      "summary_database": "/owner-only/labor/state/summaries.sqlite3",
      "checkpoint_path": "/owner-only/labor/state/energy_state.json",
      "watch_paths": ["/owner-only/labor/state"]
    }
  ],
  "viewer": {"url": "http://127.0.0.1:8788"}
}
```

The optional `viewer` section is non-gating. Continuous Viewer SQLite
measurement recording and Viewer uptime are not prerequisites. For a mandated
read-only owner restart during seven-day acceptance, configure `pid_file`
(with the same path before/after restart) so per-owner process metrics follow
the new PID without changing immutable pre-registration; the restart must show
checkpoint restoration evidence and persistent sequence/counter continuity.
Per-owner PID, summary database, checkpoint and watch paths are read locally by
the observer process (for independent hosts, run the read-only collector on
each owner host or expose only operator-approved local paths).

## 2. Focused validation

`tests/test_phase8_5c_acceptance.py` uses synthetic loopback ARI/Labor owner
APIs, temporary state directories/checkpoints, and a lightweight synthetic
Viewer that is actually stopped and restarted during observation. Coverage
includes:

- both ARI Omarchy and Labor Toshi owners observed together; per-owner
  acquisition liveness, measurement integrity, selected-PCU attribution,
  energy counters, resource metrics and start/end SQLite+checkpoint recovery;
- Viewer shutdown/restart and permanently unreachable Viewer probe both pass
  without Viewer availability gating;
- accelerated virtual-clock 72-hour and seven-day owner-snapshot profiles;
- fail-closed PCU attribution, missing raw/provenance/timestamp violations,
  energy counter reduction, unexplained versus recorded communication gaps,
  missing PID/process metrics, corrupt summary SQLite/checkpoint recovery, and
  owner configuration resume immutability;
- CLI `--owner-config` loading/wiring and owner manifest validation.

Focused validation: `scripts/test.sh targeted tests/test_phase8_5c_acceptance.py
tests/test_phase8_3_acceptance.py -q` passed **38 tests** (19 new Phase 8.5C
tests including parameterized accelerated profiles plus all 19 existing Phase
8.3 harness tests). Changed-file compilation, `git diff --check` and
`scripts/test.sh docs` passed. No component/full regression, deployment,
production access, physical command, selector/inverter write or `/mnt` access
was performed per task constraints.

## 3. Independent review disposition

An independent adversarial read-only review of the uncommitted Phase 8.5C diff
was performed with synthetic reproductions. All blocking/high findings and
relevant medium findings were addressed:

1. **Blocking — essential/communication failures and unhealthy threshold.**
   Owner snapshots now exclude legitimate capability-mask skips from essential
   failures; real essential-block failures and non-success communication
   outcomes produce unhealthy samples governed by annotations and
   `max_unexplained_device_unhealthy_samples` (zero unexplained by default).
2. **Blocking — non-object JSON responses discarded.** Non-object
   health/snapshot/status payloads now retain explicit `protocol` violations
   instead of being treated as harmless unavailable samples; malformed evidence
   fails closed.
3. **High — selected-PCU attribution evidence.** Fresh attributed PCU blocks
   now require complete valid `before_raw`/`after_raw`/selector bracket,
   successful before/after outcomes, `attribution=verified`, verified
   module/serial matching the selector block and selected identity/decoded raw
   identity where present; withheld raw tuples are validated for integer word
   range and block length.
4. **High — measurement database/recovery gating.** Owner mode requires a
   per-owner summary SQLite store when `require_measurement_database` is set;
   `require_recovery_validation` requires per-owner summary SQLite plus energy
   checkpoint inputs, and missing inputs fail explicitly. Malformed checkpoint
   paths return fail-closed recovery reports.
5. **Medium — capability-mask skips.** Legitimate `unsupported_by_mask`,
   `mask_not_acquired`, `capability_unknown` and `not_acquired` skip outcomes no
   longer count as failed essential acquisition.
6. **Medium — optional dual-PCU validation.** Enabled dual publication now
   requires both module records, explicit per-module energy mapping with
   required counters, required selector/restore raw evidence, no disappearing
   publication/counters, and marks non-fresh modules unhealthy; focused
   dual-PCU clean/failure tests added.
7. **Medium — thresholds/options semantics.** `max_measurement_db_errors`,
   retention-state options and retention thresholds are enforced in owner mode;
   `max_decode_errors` is checked but remains structurally zero from owner
   snapshot evidence because owner snapshots expose raw words, not per-block
   decode outcomes (documented architecture limitation; failed/withheld/raw
   integrity is still enforced directly). `require_managed_revision` requires
   stable owner service version matching the running package version;
   `require_enabled_device` requires observed health/snapshot/status;
   legacy-only `--database`/`--watch-path`/`--pid`/`--token-file` options are
   rejected with `--owner-config` rather than silently ignored.
8. **Medium — owner restart/PID handling.** Per-owner `pid_file` support lets
   process metrics follow an owner restart without changing immutable
   pre-registration (`pid_file` takes precedence when both `pid` and `pid_file`
   are configured and fails closed if the PID file is unreadable);
   restart_count increases record restoration evidence, require accepted
   checkpoint recovery and preserve sequence/energy continuity,
   and resource growth is evaluated per restart PID segment. A focused
   synthetic restart test covers PID handoff and checkpoint restoration.
9. **Low findings.** Programmatic `OwnerObservationTarget` values now pass the
   same normalization/path-safety checks as JSON manifests; unknown
   architectures fail closed in `evaluate_run`; status protection-state label
   and checkpoint schema cross-checks are enforced; malformed checkpoint paths
   no longer raise; documentation was corrected to state the exact annotation
   scope.
10. **Coverage added.** Focused tests cover essential failure/annotation,
    capability mask skips, non-object health/snapshot/status payloads, missing
    PCU bracket/identity/withheld raw evidence, missing DB/checkpoint recovery,
    dual-PCU missing module/energy, owner restart via PID file with checkpoint
    evidence, 7-day backup-manifest requirement, retention failures, malformed
    checkpoint paths and synthetic ARI/Labor plus Viewer shutdown/restart.


## 4. Residual non-blocking notes

- Owner snapshots do not expose per-block decoder outcomes, so owner-mode
  `decode_errors` remains zero while raw/timestamp/provenance/withheld integrity
  is validated directly.
- Per-block `selector_check` payloads are validated from the first PCU block;
  real owners copy the same selector-check object to all selected PCU blocks.
- `new_measurements` owner liveness accounting adds the sampled fresh block
  count on each observed sequence advance (a liveness indicator, not an exact
  cumulative row count).
