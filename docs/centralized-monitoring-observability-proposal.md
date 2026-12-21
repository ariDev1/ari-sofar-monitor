# Centralized monitoring observability proposal (Phase A)

Status: 2026-12-21, **offline implementation and validation complete; not
deployed**. The active ARI monitoring service and both RS485 gateways continue
running unchanged. No register write, firmware change, electrical/capacitor
change, setting change, gateway configuration change or service restart was
performed for this proposal.

## 1. Reviewed ARI gateway read-allowlist correction

The existing ARI gateway read allowlist has 40 reviewed FC03 intervals. The
active ARI metadata/candidate11/diagnostics schedule contains 76 reviewed
request intervals; 33 were uncovered. Review of each interval against active
catalogues, current ARI capability masks (read-only evidence), documented
`access = "R"` / function-code-03 definitions, firmware applicability notes and
existing command rules produced a minimal exact read-only correction:

- **Add 29 read-only intervals** (total 40 → **69**), appended to the existing
  list without modifying any existing interval:
  `0x0044/1, 0x0417/1, 0x0418/11, 0x0426/6, 0x042C/6, 0x0600/4, 0x060A/1,
  0x0667/1, 0x0668/1, 0x0669/1, 0x0680/4, 0x0684/24, 0x06C4/8, 0x06CD/4,
  0x1046/1, 0x1048/1, 0x1049/1, 0x104A/1, 0x104F/1, 0x1050/1, 0x1051/1,
  0x1052/1, 0x1062/1, 0x9007/4, 0x900B/1, 0x900C/1, 0x900D/1, 0x9018/4,
  0x9022/1`.
- **Omit 4 intervals for minimality/correctness:**
  - `0x06ED/1` (rated power): mask-declared unsupported on ARI
    (`internal_measurement_mask` bit clear); monitor records
    `unsupported_by_mask` and sends no request.
  - `0x066A/1` (battery string count): mask-declared unsupported on ARI
    (`battery_totals_mask` bit clear); monitor skips by mask.
  - `0x0696/2` and `0x069A/2` (lifetime charge/discharge): exact requests are
    already covered by the added reviewed energy-counter interval
    `0x0684/24`; no duplicate allowlist interval added.
- `0x9022/1` (BMS online groups) is included as a reviewed read-only ungated
  exception; its mask bit is clear and the value remains unverified, never
  interpreted as zero-means-absent.
- `0x1060/1` remains intentionally excluded because `diagnostics_pcc_mode_exception`
  is false and V112351 leaves it unpopulated; `0x1062/1` CT ratio is included.
- **All 6 existing guarded ARI command rules are preserved exactly**, with
  command section/server/channel/serial settings unchanged. The proposed
  gateway configuration validates with `load_gateway_config`: 1 channel,
  69 allowlist intervals, 6 command rules, command section unchanged.
- Coverage after proposal: every reviewed request that the monitor can
  physically emit under current masks is covered (only the two intentionally
  mask-skipped requests and the two duplicate-covered lifetime requests are
  not separately allowlisted).

Proposal artifacts (owner-only private evidence):
`.private-evidence/centralized-monitoring-20261221/phase-a-observability/`
contains `allowlist-review.json`, `ari-gateway.toml.proposed`,
`ari-gateway.allowlist.diff` and validation results.

## 2. Fair, bounded diagnostic scheduling

Root cause of starvation: normal adaptive selection chose the first due plan
in fixed tuple order. Frequent 5/10 s plans near the head continually became
due and were selected before 60/300/3600/21600 s plans near the tail.

Implemented in `src/ari_sofar/diagnostics.py` (`DiagnosticsJob._next_plan`):

- Normal due selection is now **earliest-deadline-first (EDF)** over the fixed
  reviewed plan set. `next_due` is an absolute deadline from the last
  completed snapshot (`completion + reviewed interval × interval_scale`), stays
  unchanged while a plan is overdue, and is advanced only after that plan's
  bounded reviewed block list completes. Ties retain catalogue order.
- A short plan that completes moves its deadline into the future, so an
  overdue longer-interval plan becomes earliest and is served in bounded
  time; no new address, plan or write exists.
- Priority-refresh and control-hold deadline-aware selection are unchanged.
- One block per electrical cycle, mask-first gating, electrical-priority
  deferral, one-second core target, retention and Viewer behavior are
  unchanged.

Added focused tests in `tests/test_diagnostic_fairness.py` and updated
`docs/diagnostics-acquisition.md`. Targeted diagnostic/acquisition tests pass
(70 tests across fairness, extended diagnostics, control phase 4.1,
acquisition control, diagnostic history and diagnostic integrity).

## 3. Coverage mapping requested by the operator

| Coverage objective | Supporting read-only intervals/plans | Scheduling/validation |
|---|---|---|
| Positive/negative DC-bus voltages | `0x06C4/8` and `0x06CD/4` (internal plan; includes `0x06CD/0x06CE`), existing live `0x06CC/1` | Add intervals; EDF prevents `internal` 60 s plan starvation |
| DC-bus balance current | `0x06C5` inside `0x06C4/8` | Add interval; internal plan scheduling fix |
| Cumulative battery charge/discharge counters | `0x0680/4` mask and `0x0684/24` (subsumes `0x0696/2`, `0x069A/2`) | Add intervals; EDF prevents `energy` 300 s starvation; explicit counters preserved |
| BMS raw current, voltage, SOC | Existing `0x900E/8` and `0x9016/2`; additions `0x9007/4, 0x900B/1, 0x900C/1, 0x900D/1, 0x9018/4, 0x9022/1` | EDF prevents `bms` 10 s and `bms_version` 300 s starvation; scales/sign remain unverified |
| PCC configuration/measurement context | `0x1062/1` (CT ratio) plus existing PCC/AC/Load blocks; `0x1060` exception remains disabled | Add interval; `pcc_source` 3600 s plan no longer starved |
| Internal power regulation diagnostics | `0x06C4/8` (`internal_a`) and `0x06CD/4` (`internal_b`) | Add intervals; EDF ensures internal plan completion; no selector/write/scan |

## 4. Proposed production deployment (requires approval)

No change is active yet. Proposed controlled sequence:

1. **Back up** the current gateway config and record its SHA-256; back up the
   current deployed application/config state and record current service health.
   Confirm no physical control session/unresolved restoration exists.
2. **Apply the exact 29-interval read-only gateway addition** from the proposal
   to the ARI gateway host config (owner-only), run gateway configuration
   validation/`--check`, verify 69 intervals and unchanged 6 command rules, then
   restart only the ARI gateway service under a short controlled maintenance
   window. Keep the Labor gateway untouched and keep ARI/Labor tunnels active.
3. **Deploy the scheduler fix** through the reviewed release/lifecycle process
   (commit/release decision separately required; local commit not made here),
   preserving the current deployed snapshot/history for rollback.
4. Restart the ARI monitor service through the lifecycle manager, then observe
   at least 60 seconds: both channels optimal/full core completeness,
   zero communication errors, diagnostic plan coverage for `internal`, `energy`,
   `system`, `pcc_source`, `bms_version`, `battery_configured_limits` and
   `passive_*`, BMS gap reduction, unchanged 1 s core cadence/retention 6 h,
   Viewer/API functional and ARI guarded control intact, Labor read-only
   Self-use with zero command rules/writes.
5. **Rollback:** restore the backed-up gateway config and restart the gateway
   service; roll back the monitor deployment via the existing lifecycle
   rollback mechanism (or stop monitor and restore prior snapshot). No
   database/retention rollback is needed; evidence and audit files are
   preserved. Keep both gateways/tunnels running; never copy credentials or
   private keys.
