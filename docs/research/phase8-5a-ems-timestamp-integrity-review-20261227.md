# Phase 8.5A EMS timestamp integrity — independent verification and remediation (2026-12-27)

Status: **read-only/synthetic implementation verification only.** No controller
deployment, production configuration/service/database change, physical command,
inverter write, selector change or `/mnt` access was performed. All new
regression tests use synthetic in-memory snapshots, proxies and clocks.

## 1. Scope and invariants

The review covered EMS evidence paths that admit snapshot or on-demand reads:

- `SnapshotReadClient` complete snapshot blocks;
- `SnapshotReadClient` partial-mask fallback through the authenticated
  local-acquisition on-demand endpoint;
- `LocalAcquisitionReadClient` direct on-demand execution reads/readbacks;
- downstream execution preflight, supervision, recovery and restoration
  verification in `execution.py`;
- shadow monitoring/status publication in `controller.py`.

Required invariant: evidence is accepted only when its freshness timestamp is
complete and trustworthy. A missing, malformed, timezone-naive, stale or future
`response_received_at` must fail closed. Snapshot `generated_at` must be valid
and non-future; optional `request_started_at` must be valid, non-future and not
after the response; `max_age_s` must be present, numeric, finite and
non-negative. Downstream consumers must independently recompute age from the
timestamp against their own clock rather than trusting a client-supplied
`age_s`. Existing safety and restoration behavior must remain intact.

## 2. Confirmed pre-fix defects

1. **Snapshot block timestamp bypass:** `SnapshotReadClient.read()` only
   computed `age_s` when `_parse_ts()` succeeded. Missing or malformed
   `response_received_at` left `age_s=None` and was accepted. Future timestamps
   were clamped with `max(0.0, now - parsed)`, so they became age `0`.
   Missing/non-numeric `max_age_s` also bypassed the stale check. `_parse_ts`
   silently treated timezone-naive input as UTC.
2. **Partial-mask fallback bypass:** `_read_supported_partial()` repeated the
   same optional-age/future-clamping logic for on-demand responses triggered by
   `unsupported_by_mask`; missing/invalid block `max_age_s` disabled the stale
   check.
3. **Direct on-demand read bypass:** `LocalAcquisitionReadClient.read()` never
   enforced a maximum age and accepted missing/malformed/future
   `response_received_at`; `_age_s()` used the same future-clamping `max(0, …)`
   pattern. These reads are used by execution readbacks/preflight paths.
4. **Downstream preflight/supervision trusted optional age:** execution
   `_read_fresh_snapshot()` only rejected when `outcome.age_s is not None and
   > freshness_max_age_s`. Missing age/timestamp, malformed timestamp and
   future timestamps were accepted; partial fault supported-run reads repeated
   the same check; mask reads had no timestamp/age validation at all.
   `_read_single()` also dropped timestamp/provenance fields when converting a
   mapping outcome, and timestamps were never independently revalidated.
5. **Shadow controller monitoring trusted client timestamp metadata:**
   `_outcome_observation()` trusted `response_received_at`/`age_s` supplied by
   the client; a snapshot-source client returning missing/invalid/future
   timestamps could be recorded as a successful fresh block.
6. **Clock-instance inconsistency in local owner evidence:** local owner block
   reads used real `datetime.now()` while snapshot `generated_at` used the
   injected wall clock. Production uses the real clock for both, but the
   inconsistency created future/malformed evidence under synthetic clocks and
   made timestamp validation ambiguous. `_read_block()` now accepts the owner's
   wall clock and all owner call sites pass it; the default direct acquisition
   path remains unchanged.

## 3. Implemented fixes

- Added `src/ari_sofar/ems_controller/timestamp_integrity.py` as the single
  fail-closed contract:
  - strict timezone-qualified ISO-8601 parsing (naive timestamps rejected);
  - future rejection against the caller clock (no clamping);
  - required valid finite non-negative `max_age_s` and stale rejection;
  - snapshot `generated_at` validation;
  - optional `request_started_at` validation/order check;
  - reported `age_s` consistency check (±1 s execution tolerance);
  - helper distinguishing timestamped snapshot/on-demand outcomes from legacy
    direct-gateway outcomes without timestamps.
- `SnapshotReadClient` now validates snapshot `generated_at` on load and every
  complete block response; partial-mask fallback applies the same timestamp,
  request-time and block `max_age_s` checks. Failures return explicit
  `snapshot_invalid_response`/`snapshot_stale` or `invalid_response` outcomes
  and never return raw words.
- `LocalAcquisitionReadClient` uses the same validator with configured maximum
  age (`freshness_max_age_s`, passed by execution; explicit default 15 s for
  direct construction), rejecting missing/malformed/naive/future/stale
  timestamps and bad request timing.
- Execution `_read_single()` preserves all timestamp/provenance metadata;
  `_read_fresh_snapshot()` independently validates every mask, normal block and
  partial-fault supported run against its own wall clock. Missing/malformed/
  naive/future/mismatched-age evidence produces `invalid_evidence:<name>`;
  stale evidence produces `stale_evidence:<name>`. Timestamp-invalid client
  failures map to the same evidence blockers. No write is issued on any of
  these blockers.
- ShadowController independently validates snapshot-source outcomes before
  recording success/mask freshness; stale parseable evidence is retained with
  its computed age so the existing `_block_state` stale path and
  `<block>_stale` blocker remain unchanged, while missing/malformed/future
  timestamps fail the block as `snapshot_invalid_response`.
- Execution `_read_single()` now centralizes timestamp validation for every
  direct readback/restoration/reconciliation read as well as fresh snapshots:
  snapshot/on-demand-sourced or timestamp-bearing outcomes are validated
  against the configured age; legacy direct-gateway outcomes with no timestamp
  remain accepted. Mask reads use `mask_max_age_s` while ordinary blocks use
  `freshness_max_age_s`. Invalid fresh readback or final restoration
  verification fails closed into the existing unresolved-write/restoration
  failure paths and preserves the restoration obligation.
- Snapshot `generated_at` is validated as present, timezone-qualified,
  non-future and consistent with complete block `response_received_at` (block
  response may not postdate snapshot generation by more than 1 s). Invalid
  generated-at snapshot-load failures are classified non-retryable invalid
  evidence rather than communication loss. Supervision no longer interprets a
  missing `operating_state` from invalid snapshot evidence as an inverter
  restart transition; it remains fail-closed in fault/preflight-blocked state.
- Existing safety and restoration behavior is preserved: supervised/active
  timestamp-invalid supervision releases ownership into fault/blocked state
  without writes and retains the restoration obligation; existing
  communication-loss stale behavior remains unchanged; direct legacy
  `GatewayReadClient` FC03 path is not redefined by this snapshot/on-demand
  contract.

## 4. Focused regression coverage

`tests/test_ems_timestamp_integrity.py` adds synthetic coverage for:

- complete snapshot block response timestamp cases: missing, empty, malformed,
  naive, future, stale, missing/invalid `max_age_s`, malformed/future/
  reversed `request_started_at` and valid `Z` timestamp;
- snapshot `generated_at` missing/malformed/naive/future;
- partial-mask fallback invalid response timestamps and missing block
  `max_age_s`, plus proof unsupported ranges are still never requested;
- direct `LocalAcquisitionReadClient` invalid timestamps, custom max age,
  malformed request time and valid acceptance;
- execution preflight fail-closed and no-write behavior for missing,
  malformed, naive, future and stale outcomes;
- execution partial-mask fault fallback invalid timestamps fail coverage;
- active supervision after timestamp corruption (missing/malformed/future/
  stale) stops writes and preserves restoration;
- shadow controller monitoring rejects all invalid timestamp classes with
  explicit blockers and no usable values.

## 5. Independent review findings and dispositions

An independent read-only review of the working-tree diff was performed after
the initial implementation. All findings were dispositioned:

| Severity | Finding | Disposition |
|---|---|---|
| High | Execution revalidated snapshot masks against `freshness_max_age_s` instead of `mask_max_age_s`, rejecting valid masks older than the short freshness threshold but within the mask contract (local masks default 600 s / controller 360 s). | Fixed: mask reads use `mask_max_age_s`; added `test_execution_accepts_aged_valid_mask_within_mask_max_age`. |
| Medium | Invalid snapshot `generated_at` was returned as retryable communication error, routing active supervision to communication-lost rather than invalid-evidence fault. | Fixed: non-retryable classification for invalid snapshot response; added `test_active_supervision_generated_at_corruption_fails_closed`; invalid snapshot no longer masquerades as inverter restart transition. |
| Medium/Low | Timestamp validation applied only in `_read_fresh_snapshot`, not command fresh readback/restoration/reconciliation reads. | Fixed: centralized validation in `_read_single()` while preserving no-timestamp direct-gateway legacy outcomes; added invalid fresh-readback and restoration final-readback fail-closed tests. |
| Low | Snapshot `generated_at` had no stale/consistency validation. | Fixed: complete block response must be consistent with snapshot generation; added stale/inconsistent `generated_at` regression. |
| Low | Legacy non-required age fallback did not validate `max_age_s`; empty `request_started_at` was treated as absent. | Fixed with fail-closed validation and regression coverage. |
| Test gaps | Duplicate future request case; missing reversed/naive request, aged mask, generated-at supervision, readback/restoration and legacy max-age coverage. | Added focused cases in `tests/test_ems_timestamp_integrity.py`. |
| Minor | Unused `SNAPSHOT_EVIDENCE_SOURCES` imports. | Removed. |

No unresolved review findings remain within the Phase 8.5A snapshot/on-demand
scope. Legacy direct `GatewayReadClient` FC03 outcomes do not carry snapshot
timestamps and remain explicitly outside this timestamp contract; no direct
gateway path was weakened or broadened.

## 6. Validation

- Existing affected suites (`test_ems_phase8_2a.py`,
  `test_ems_controller.py`, `test_ems_autonomous_execution.py`,
  `test_supervised_ems_commissioning.py`, `test_shared_acquisition.py`,
  `test_ems_controller_viewer.py`) pass with the new timestamp checks.
- New focused suite `tests/test_ems_timestamp_integrity.py` passes all cases
  (including reviewer-requested regressions).
- `scripts/test.sh component` selects the affected component and mandatory
  control-safety coverage; no full release suite was run (explicitly out of
  scope for this task).
- `scripts/test.sh docs` verifies documentation links; `git diff --check`
  verifies patch cleanliness.
- No deployment, production configuration/database/service change, physical
  command, inverter write, selector change or `/mnt` access was performed.
