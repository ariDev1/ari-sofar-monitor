# Phase 8.2B Validation Record — Measurement Integrity and Energy Accounting

Status: **implementation and isolated synthetic/offline validation complete; not
deployed and not production verified**, 2026-12-26. No production service,
database, configuration, device, ownership, authorization, operating profile,
gateway rule/token or private evidence was changed; no physical command,
Modbus/network read, selector write, production restart or deployment was
performed.

Related documents:

- [Measurement integrity contract](measurement-integrity-contract.md)
- [Energy accounting contract](energy-accounting-contract.md)
- [Measurement integrity audit](measurement-integrity-audit.md)
- [Production reliability audit](production-readiness-audit.md)
- [Remediation roadmap](remediation-roadmap.md)
- [Findings register](findings-register.md)
- [Phase 8.2A validation record](phase8-2a-validation.md)

## 1. Baseline and publication

- Branch: `feature/autonomous-ems-controller`.
- Baseline HEAD at start: `622be7c7ce455b9f885cfdb39d452ae75caf8719`
  (clean working tree, local/remote in sync; Phase 8.2A published).
- Workspace filesystem remained constrained (~11 GB free); no production
  database copy, VACUUM, checkpoint, compaction, large temp copy or private
  evidence modification was performed.
- Working-tree baseline was `622be7c`; implementation and documentation were
  committed as logically separated changes on the feature branch (see Git log):
  - `6b8a4c1` — Phase 8.2A readiness-consumer hardening
    (`pcu_commissioning.resume_autonomous`, Viewer EMS panel) and regression
    tests.
  - `2b25b33` — Phase 8.2B WP-03/WP-04 measurement integrity
    and energy accounting implementation, schema-additive summaries/checkpoints,
    API/Viewer updates and regression/reference tests.
  - `3190c2f` — EN-07 corrected historical energy-integrity analyzer,
    sanitized recalculation summary and tests.
  - Documentation commit for the contracts, this record, register update and
    documentation map (see Git log).

## 2. Containment and production boundaries

- Automatic dual-PCU remained disabled; the autonomous ARI Fixed Passive profile
  (`3/0/100/400`, timeout/action `0/0`), ownership, restoration obligation and
  Labor read-only state were untouched.
- No physical Modbus/serial/gateway/inverter/logger request, network polling,
  selector write, physical command, service restart/reload, deployment,
  production config/DB write/migration/VACUUM/compaction/checkpoint or firmware
  change was executed.
- Retained private evidence under `.private-evidence/` was read only; its
  `SHA256SUMS` verification passed and no file in it was modified or committed.
- All validation used isolated temporary SQLite databases, fake/loopback
  transports and synthetic snapshots. No full release suite was run.

## 3. WP-03 measurement integrity results

All findings were corrected at their root cause with focused synthetic
regression evidence; they are **Offline verified** only, with deployment/live
acceptance outstanding.

| ID | Original severity | Correction | Representative validation |
|---|---|---|---|
| MI-01 | P2 | Reviewed mask plan (`0x0500`, `0x06C0` internal, `0x0400`, `0x0640`, `0x9000`, `0x1100`, `0x1180`) gates LOAD/EPS, operating state `0x0404`, DC-bus and control/protection blocks; fresh four-word self-bit validation; explicit `unsupported_by_mask`/`mask_not_acquired`/`capability_unknown` skips issue no request; partial multiword masks recorded without unsupported requests; communication failures/PCU-group failures invalidate masks and recovery reacquires before trusting support; mask changes invalidate prior freshness with `last_success` preserved | `test_phase8_2b_measurement.py` mask supported/unsupported/malformed/missing/partial/change/recovery tests; `test_shared_acquisition.py`; `test_load_acquisition.py` |
| MI-03 | P1 | Owner PCU bracket requires consistent before/after selector and verified module/serial identity evidence; selector ordinal alone is withheld; inconsistent/unverified/mismatched identity records `attribution_withheld`, fresh false, raw words in `withheld_raw_words` and warning event; snapshot projection withholds selected values; recorder/RAM energy/balance withhold old-style or inconsistent selector checks; automatic dual requires decoded identity and settled restoration; historical path remains `last_verified`; Viewer shows unavailable/withheld reason | `test_phase8_2b_measurement.py` owner/projection/recorder/RAM tests; `test_phase8_2b_energy.py`; `test_energy_balance.py`; `test_pcu_telemetry.py`; browser PCU test |
| MI-04 | P2 | `0x900E` `bms_realtime_capacity` uses neutral `raw` (local recorder/summary) or `unresolved` (projection/diagnostic) unit, never `%`; raw integer/words/original-unit metadata preserved; legacy persisted `%` rows are not rewritten in storage and are exposed at API boundary with neutral unit, `original_unit="%"`, `unit_status="unresolved"` and legacy-unit markers; Viewer comparison maps capacity to raw/unresolved only and preserves legitimate BMS SOH `%` | `test_phase8_2b_measurement.py`; `test_phase8_2b_energy.py`; `test_battery_history_browser.py` |
| MI-05 | P2 | `snapshot_to_latest` validates assigned catalogue presence, snapshot catalogue id/version, config digest, gateway channel/slave/session and block provenance before decoding; mismatches/missing provenance withhold decode with explicit errors while preserving raw words/provenance; `decode_outcome` is real `success`/`decode_error`/`not_run`; failed/stale blocks never claim decode success; `last_success` preserved labelled stale/historical; measurement age uses response timestamp + snapshot reference; malformed PCU identity words are handled without projection crash; raw block references/provenance round-trip | `test_phase8_2b_measurement.py` catalogue/config/gateway/block provenance, failed/stale/age, malformed-identity tests; `test_ram_first_storage.py` snapshot diagnostics |
| MI-06 | P3 | Battery Energy Balance merges persisted `pcu_dual_last_verified` with live modules only when restoration-qualified and raw identity decoded; remains `freshness="last_verified"`, never live/combined live; automatic branches enforce same restoration/identity rules as `/latest`; balance route refuses catalogue-invalid snapshot projections | `test_energy_balance.py`; `test_phase8_2b_energy.py`; `test_ram_first_storage.py` route validation |
| MI-07 | P2 | Auxiliary probe and metadata discovery validate four-word U16 mask type/length/self-bits before gating; malformed/self-bit-clear mask yields `capability_unknown`/`mask_unavailable` and issues no gated read | `test_phase8_2b_measurement.py`; `test_auxiliary.py`; `test_metadata_discovery.py` |
| MI-08 | P2 | Partial-mask diagnostic sub-blocks retain reviewed parent `plan_block_name`/address/count plus sub-block identity/provenance in value JSON; `extended_diagnostics`, `diagnostic_history` and BMS-status queries resolve by plan identity/address fallback with exact timestamps/raw words; additive JSON-compatible change, no destructive migration | `test_phase8_2b_measurement.py`; `test_diagnostic_history.py`; `test_extended_diagnostics.py` |

## 4. WP-04 energy accounting results

| ID | Original severity | Correction | Representative validation |
|---|---|---|---|
| MI-02 | P1 | Shared central directional contract: exact piecewise-linear analytic positive/negative/net integration; `positive_kwh >= 0`, `negative_kwh <= 0`, `net = positive + negative`; directional counters for battery, inverter total/phases, PCC total/phases, LOAD total/phases, PV1/PV2/PV and signed PCU; shared-snapshot `/energy` and Labor route expose sign conventions/directional metadata and identical arithmetic | `test_phase8_2b_energy.py` route sign metadata/pagination; `test_numerical_reference_phase8_2b.py`; `test_energy_balance.py` |
| EN-01 | P1 | Half-open `[start,end)` interval semantics; minute integration splits linear segments at UTC minute boundaries so chunk bounds lie inside labelled buckets; only exact chunks fully inside requested window contribute; boundary partial chunks excluded/not proportionally allocated; additive summary interval columns/migration; legacy rows without bounds explicitly unavailable; coverage uncapped with overcoverage flagged; trial constant-100 W 873.730449 s reproduces 24.27029025 Wh when exact chunks exist, and old 24.99329486 Wh legacy row is unavailable | `test_numerical_reference_phase8_2b.py` trial/boundary/alignment tests; `test_phase8_2b_energy.py` summary migration/trial/route tests |
| EN-02 | P1 | Coverage/count/gaps/max gap from real valid source observations; missing/stale/decode-failed/attribution-withheld sources break continuity without fabricated energy; trailing observation gap to minute boundary recorded and prevents false complete; repeated snapshots/sequences or same timestamps add no energy; PCU coverage from actual capture timestamps only; per-channel/aggregate coverage fields exposed | `test_numerical_reference_phase8_2b.py` trailing gap/repeated snapshot/sparse PCU tests; `test_phase8_2b_energy.py`; `test_ram_first_storage.py` |
| EN-03 | P1 | Checksummed v2 checkpoint with device/schema/checksum, deep-copied counters/partial bucket/PCU bucket/restart markers/integrated watermarks; atomic temp/fsync/replace/dir-fsync; graceful close finalizes partial bucket once; same-minute/multiple restart merges disjoint partial buckets idempotently; corrupt/malformed/wrong-device/missing-device/newer rejected with explicit event and no runtime crash; legacy v1 accepted preserving counters with continuity reset; documented max uncheckpointed loss = checkpoint interval | `test_phase8_2b_energy.py` checkpoint/restart/corrupt tests; `test_numerical_reference_phase8_2b.py` restart/malformed-checkpoint tests; `test_ram_first_storage.py` |
| EN-04 | P2 | `checkpoint()` deep-copies under lock; no mutable aliasing across writer thread; atomic serialization verified under mutations | `test_phase8_2b_energy.py`; `test_numerical_reference_phase8_2b.py` |
| EN-05 | P2 | Removed `value`-as-`delta_wh` fallback; require `delta_wh` or explicit derived first/last consecutive basis; identical duplicate evidence deduplicates once and conflicting timestamps/intervals excluded with signatures including value/max-gap/quality details/outcome; reset/rollover excluded; partial buckets below quality threshold gated; exclusions exposed; legacy recorder duplicate/conflict/rollback baseline hardened | `test_numerical_reference_phase8_2b.py` duplicate/evidence/partial tests; `test_phase8_2b_energy.py`; `test_energy_balance.py` |
| EN-06 | P2 | Deterministic `(bucket_start, summary_id)` pagination with composite cursor, bounded pages/`has_more`/`truncated`/`complete`/error; truncated/incomplete retrieval never calculates energy; hour/day rollups account expected 3600/86400 s and expected children, propagate missing/conflict/legacy gaps and exclude conflict deltas from sums; strict common aligned timelines for battery/PCU1/PCU2/combined/residual with individual intervals and capture skew exposed; residual equals battery − combined at displayed precision; persisted last-verified merge handled as last-verified | `test_numerical_reference_phase8_2b.py` rollup conflict/legacy, >5000 pagination, common timeline, residual rounding, sparse PCU tests; `test_phase8_2b_energy.py`; `test_energy_balance.py` |
| EN-07 | P3 | Reusable offline analyzer integrates `[start,end)` with bounded-gap trapezoidal interpolation, never bridges gaps > `max_gap_s` (default 5 s), reports excluded gaps/covered time/coverage, analytic zero-crossing, deterministic duplicate policies, exact Decimal/microsecond arithmetic, bracketing samples at window edges, and refuses output paths inside preserved private evidence | `research/measurement/test_historical_energy_integrity.py` 11 tests; `scripts/test.sh research` passed |

### Trial discrepancy resolution

Requested retained trial window: 873.730449 s; constant 100 W expectation
`24.27029025 Wh`. The legacy Viewer value `24.99329486 Wh` came from whole-minute
bucket span 899.758615 s and capped coverage; it is now reported as
unavailable/legacy, never exact. Exact sample-bounded integration reproduces
24.27029025 Wh for the controlled constant-100 W synthetic case.

The corrected EN-07 analyzer (`max_gap=5 s`) on the retained trial gives
battery reported power **23.545832 Wh** over **847.649956 s** (**97.02 %**
coverage) with two explicit gaps (20.101395 s and 5.979098 s; 26.080493 s
total) and exact bracketing interpolation at the requested edges (no unobserved
trailing interval). V×I, AC, PCC and LOAD corrected magnitudes are 24.475054 Wh,
−17.676250 Wh, −35.246648 Wh and 55.008404 Wh; the V×I-minus-reported residual
is +0.929222 Wh (still quantization-limited, not efficiency). Directions and
prior non-energy trial conclusions are unchanged.

## 5. Independent numerical reference validation

`tests/test_numerical_reference_phase8_2b.py` implements an independent
`Fraction`/analytic polynomial-antiderivative reference and does not reuse the
production integration algorithm. It covers constant ±100 W/3600 s, zero,
missing unavailable, 873.730449 s × 100 W, ramps, zero crossings (25/25 Wh),
alternating/irregular intervals, missing/stale sources, duplicates/conflicts,
clock rollback/forward, restart inside a bucket and after summary persistence,
corrupt/malformed/incomplete checkpoints, sparse PCU vs repeated snapshots,
partial minute/hour/day boundaries, >5000-row pagination, differing source
coverage, combined/residual common timelines, identity loss, historical vs
current, repeated queries, Vienna DST display preserving UTC elapsed, rollup
conflict/legacy children, trailing gaps, minute-boundary alignment, rollback
overlap, stale last-verified inverter/SOC gap behavior and displayed residual
equality.

Deterministic comparisons agree with the independent reference to floating-point
tolerance (asserted ~1e-12 absolute / 1e-9 relative where applicable), well
below the **≤0.1 %** target for controlled nonzero signals; near-zero net
energy uses justified absolute tolerance. Accuracy claims apply to arithmetic
and interval semantics only: physical register/sensor quantization (e.g. 10 W/LSB
battery power, 0.1 V / 0.01 A register resolution, 10 W PCU LSB), sampling
skew and bounded linear interpolation remain separate measurement uncertainty
and are reported with coverage/gaps.

## 6. Phase 8.2A readiness-consumer audit (reported separately)

An independent check of consumers of `active_regulation`,
`regulation_confirmed` and `optional_operation_readiness` found two remaining
consumer ambiguities outside WP-03/WP-04, corrected in the readiness-consumer
commit and recorded separately as `READY-01`/`READY-02`:

1. `local_acquisition/pcu_commissioning.py` `resume_autonomous()` accepted
   `active_regulation` without enforcing the full readiness contract; it now
   validates via shared strict consistency helper (state/active/regulation
   flags, empty blockers, authorization, ownership/generation, restoration
   obligation, recovery/restoration failure, supervision, last success).
   Negative tests cover `regulation_confirmed=false`, non-empty blockers and
   restoration failure.
2. Viewer EMS panel (`web/frontend/js/ems-controller.js`) displayed raw
   `active_regulation` as confirmed active; it now requires matching
   `regulation_confirmed`, complete `ems_optional_operation_readiness_v1`
   (`ready`, empty blockers, active state/flags, authorization, autonomous
   ownership/owner/generation, restoration/recovery flags, healthy/fresh
   supervision, last success) plus execution authorization/ownership;
   otherwise displays `Active regulation unconfirmed` with warning/danger tone
   and blockers. Node behavioral test and browser panel regression cover this.

Remaining observation `READY-03`: `pcu_commissioning` preflight/commissioning
handover still triggers a manual-handover attempt when persisted state is
`active_regulation` **or** ownership is held, without requiring readiness. This
is conservative: it only asks the controller for manual ownership before
commissioning and grants no physical write or control authority; no safety
bypass was identified. It remains recorded for future readiness-consumer
cleanup.

## 7. Validation executed

All commands used isolated temp databases/loopback fixtures only; no full
release suite, production DB/config/service or real device/serial port was
touched.

- Compile and diff checks: `py_compile` on changed/new Python files, `node
  --input-type=module --check` on changed frontend modules, `git diff --check`
  — passed.
- Focused combined regression (measurement/energy/shared/PCU/EMS viewer/backup
  compatibility, 23 targeted test modules, non-browser): **341 passed, 2
  deselected in 54.42 s**.
- Targeted affected browser tests (`test_battery_history_browser.py`,
  `test_history_layers_browser.py`, `test_diagnostic_integrity_browser.py`,
  `test_battery_energy_balance_browser.py`,
  `test_ems_controller_panel_browser.py`, PCU browser test):
  `34 passed, 2 skipped in 75.74 s`.
- Historical analyzer/evidence tests: **11 passed in ~0.6 s**;
  `scripts/test.sh research` — passed (compile + research path hygiene).
- Affected-component regression (`scripts/test.sh component --base 622be7c`):
  **783 passed, 4 skipped, 3 failed in 387.08 s** (plus docs link validation
  passed in that run). Failure triage:
  - `tests/test_ram_first_storage.py::test_workstation_shared_snapshot_disables_cycle_history_by_default`
    and
    `tests/test_shared_acquisition.py::test_monitor_acquire_cycle_preserves_snapshot_timestamps_and_history`
    hit the pre-existing `/tmp/ari-sofar-monitor-channel-locks` flock held by
    the already-running production Viewer process in this workstation session;
    both passed immediately when rerun with an isolated `TMPDIR` (no production
    process or config was touched).
  - `tests/test_focus_mode_browser.py::test_focus_enter_exit_restore_escape_and_layout_preservation`
    failed identically (`scrollY` 332 vs 320, 12 px > 2 px tolerance) on a clean
    detached worktree at baseline `622be7c`, confirming it is a pre-existing
    baseline browser layout/flake unrelated to this change.
- Documentation validation (`scripts/test.sh docs`): **passed — 163 files,
  895 links**; `git diff --check` passed.

## 8. Remaining limitations and deployment gates

- **Not deployed / not production verified.** Production Omarchy/Viewer/controller
  components, schemas/checkpoints and live acceptance remain pending separate
  operator approval; no production migration/VACUUM/backup/restart was done.
- Legacy summary rows and v1 checkpoints are preserved but cannot be reported
  as exact interval energy until new interval-qualified summaries/state exist;
  legacy `0x900E` rows remain historical and are labelled at API/projection
  boundaries.
- Selected-module PCU telemetry is withheld until verified serial/module
  identity evidence is established through the reviewed read-only
  identity/commissioning path (fail-closed availability trade-off).
- Automatic dual-PCU remains disabled and its physical write/restoration path
  still requires separate authorization and live supervised validation.
- Deterministic arithmetic is validated far below 0.1 %; physical sensor/
  quantization uncertainty, sampling skew and linear-interpolation assumptions
  are separate and must be reported with coverage/gaps.
- Expanded directional summary channels increase row volume; storage/retention
  benchmarking and production soak/acceptance remain outstanding.
