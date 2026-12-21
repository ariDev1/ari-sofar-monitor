# Centralized monitoring observability proposal (Phase A)

Status: 2026-12-21, **deployed and under production verification**. The
reviewed 29-interval ARI gateway read-allowlist correction was applied and the
ARI gateway restarted once (69 intervals, 6 guarded command rules preserved);
the scheduler correction plus a minimal Viewer topbar layout fix was deployed
through the existing lifecycle update process as revision
`f205c2dd015f22550459bfde964f108f1e48c5cf`, deployment
`20261221T144631Z-f205c2dd015f-82ade8c3152e-2070dd`. The previous deployment
and original gateway configuration are preserved for rollback. No register
write, firmware change, electrical/capacitor change or inverter setting change
was performed at that increment; Labor remained read-only at that time, which
is superseded by the 2026-12-21 equal-access correction enabling independent
Labor operator control without transmitting physical commands.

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
   Self-use with zero command rules/writes at that increment (later equal-access
   correction enables independent Labor commissioning/gateway preparation with
   no transmitted writes).
5. **Rollback:** restore the backed-up gateway config and restart the gateway
   service; roll back the monitor deployment via the existing lifecycle
   rollback mechanism (or stop monitor and restore prior snapshot). No
   database/retention rollback is needed; evidence and audit files are
   preserved. Keep both gateways/tunnels running; never copy credentials or
   private keys.


## 5. Deployment record and verification (2026-12-21)

### 5.1 Executed changes

- **Pre-maintenance evidence preservation:** complete production tables
  (`cycles`, `blocks`, `measurements`, `auxiliary_snapshots`,
  `auxiliary_blocks`, `auxiliary_values`, `schema_info`) exported read-only
  owner-only with SHA-256 manifest under
  `.private-evidence/centralized-monitoring-20261221/pre-maintenance-raw-20261221T1416Z/`.
- **Pre-deployment control check:** no active physical control session and no
  outstanding restoration (`status-sofar-monitor.sh` and control GET agreed).
- **ARI gateway:** original configuration backed up owner-only on the gateway
  host (`gateway.toml.backup-phaseA-20261221T141612Z`, SHA-256
  `52e4f190...8516c`); proposed 29-interval read-only addition installed
  atomically (new SHA-256 `130fa1af...27041`), `--check` passed with 69
  intervals/6 command rules; only `ari-sofar-gateway.service` restarted.
- **Full regression suite:** initial run exposed 3 pre-existing browser failures
  caused by the topbar status summary overlapping the Diagnostics button at
  desktop widths; a minimal `layout.css` wrap/grid correction fixed the
  overlap. Final full suite: **1085 passed, 6 skipped, 0 failed**.
- **Monitor release:** committed and pushed revision `f205c2d` (fair
  diagnostic scheduling, layout fix, tests and documentation); deployed using
  `./update-sofar-monitor.sh` with previous snapshot preserved. Live
  `config.toml` remained unchanged (SHA-256 `eff441203a08c626c91a3d2dd8150b3f3ae996e4b7429e4b094068585d8fbaf9`, backup under
  `.ari-sofar-runtime/backups/config.toml.before-phaseA-20261221T144541Z`).
- **Lifecycle/restarts:** only the ARI gateway and ARI monitor service were
  restarted. Labor gateway, both SSH tunnels and Labor workstation monitor/tunnel
  states were untouched; Labor remained read-only, autonomous Self-use, with
  zero command rules at that increment (superseded by the 2026-12-21
  equal-access correction).
- **Retention/Viewer:** 6-hour retention remains active; Viewer index and read
  APIs returned 200; ARI guarded control capability remains available; Labor
  control remained disabled/uncommissioned at that increment, later superseded
  by the independent Labor operator-control and gateway-rule preparation.

### 5.2 Coverage verification results

Initial 60+ s and 30-minute production observation results (split DC-bus,
balance current, energy counters, BMS, system/temperature/clock, Passive/TOU
settings, unsupported/skipped/overdue/failed classification) are recorded in
the final deployment record and appended observation report under
`.private-evidence/centralized-monitoring-20261221/phase-a-production-observation-20261221T144634Z/`
(`final-observation.json`, `final-coverage-classification.json`,
`final-observation-report.md`, `viewer-api-smoke.json`, `manifest.json`).
Detailed post-deployment analysis is in
`.private-evidence/centralized-monitoring-20261221/analysis/phase-a-post-deployment-results.json`;
full retained-table raw evidence was exported read-only before 6 h expiry to
`.private-evidence/centralized-monitoring-20261221/post-observation-raw-20261221T1523Z/`
(SHA-256 manifest; 10,779 cycles, 579,290 measurements, 94,545 blocks, 3,660
auxiliary snapshots).

### 5.3 30-minute post-deployment observation (2026-12-21 14:46:34-15:17:39 UTC)

- **Core acquisition:** ARI 1,842 cycles / 1,840 core-complete (2 isolated
  partial-failure cycles), median cadence 1.0 s (p95 1.0002 s, max 3.44 s),
  18 overruns, 0 decode/storage errors. Labor 1,641 cycles / 1,640
  core-complete (1 partial-failure cycle), median 1.0 s (p95 2.0002 s, max
  7.51 s), 111 overruns, 0 decode/storage errors; its remote link produced
  frequent 2 s cycles and one isolated 7.5 s gap at 15:10:27 (gateway network
  timeout). Final 65 s: ARI 65/65 core-complete with 0 errors/overruns; Labor
  48/48 core-complete with 0 errors (8 overruns, p95 2.26 s).
- **Diagnostics coverage:** all 15 configured ARI plans and all 14 configured
  Labor candidate10 plans were present and acquired. ARI 973 snapshots =
  969 completed, 3 `pcc_source` partial, 1 `passive_configuration`
  interrupted (15:00:23 reconnect after a core timeout); Labor 42 snapshots =
  38 completed, 2 `pcc_source` partial, 2 interrupted (device_metadata and
  fault_status at 15:10:35 reconnect). Auxiliary blocks: ARI 1,749 = 1,740
  success, 6 `unsupported_by_mask` (`battery_string_count`,
  `inverter_rated_power`), 3 `mask_exception_not_authorized`
  (`pcc_measurement_source_mode`); Labor 103 = 101 success, 2
  `mask_exception_not_authorized` (`pcc_measurement_source_mode`); zero
  failed/decode/storage errors. `ct_ratio` 0x1062 read 40 on both devices;
  `pcc_source` partial is the expected explicit mask-exception skip, not a
  failure.
- **Values acquired:** split DC-bus `internal_a`/`internal_b` (ARI 26 snapshots,
  Labor 3) with balance current raw 0 and LLC/buck-boost raw 0 placeholders;
  positive+negative bus sum vs live DC-bus mean difference +0.21 V ARI /
  -1.90 V Labor; energy counters/statistics (ARI resolution-limited deltas
  0.01-0.10 kWh vs 44-45 Wh integration over 25.65 min); BMS realtime,
  version and protocol (ARI 1.33.86/11, Labor 1.12.86/11); configured/current
  battery limits; passive timeout/setpoints and scheduling/allowed feed-in/
  import; fault words; system/temperature/runtime/clock; remote on/off;
  ARI TOU/timed/Peak Shaving read-only blocks (3 snapshots).
- **Control/gateway/Viewer/retention:** ARI gateway reachable with 69
  intervals and 6 unchanged command rules; Labor gateway 0 command rules at
  that observation; both no quarantine/recovery, session inactive. ARI control
  enabled/allowed/locked with no physical write authorized/transmitted;
  Labor control disabled/uncommissioned/locked at that increment (superseded
  by equal operator access 2026-12-21). Viewer index HTTP 200 and all
  34 Viewer API smoke endpoints HTTP 200; all final-capture API endpoints
  `ok=true`. Six-hour retention policy active with healthy cleanup (cutoff
  2026-12-21T09:17:04Z, no backlog/errors).
- **Research reproduction:** 30-min `R_dc = P_battery + P_inverter - P_pv`
  was ARI -12.37 W (P) / -9.43 W (V×I) and Labor +17.29 W / +19.43 W,
  reproducing the opposite-sign ARI/Labor residual over a longer window.
- **Residual findings:** (1) Labor `device_metadata` discovery did not
  complete: after the first slow (~1.06 s) `general_capability_mask` read the
  metadata reserve rose to the 0.6 s cap; subsequent blocks were deferred by
  the Labor remote-link cycle time, and the snapshot was interrupted on the
  15:10:35 reconnect without a new completed metadata snapshot in the window
  (prior completed metadata remains stored). Follow-up should review slow-link
  metadata reserve/deferral; no production change was made. (2) Labor 1 s
  cadence is not fully held despite 1.0 s median and 100% core completeness;
  link latency vs diagnostic reserve needs review before tuning. (3) Isolated
  transport timeouts (2 ARI blocks, 1 Labor network timeout) caused explicit
  partial-failure/interrupted records and automatic recovery; no fabrication
  or retry occurred. (4) A historical Labor `tou_timed_peak` entry appears in
  extended diagnostics from a previous catalogue; it is not a configured
  Labor plan. No physical experiment/write, gateway change, service restart or
  new-software deployment occurred; coordination with the owner is required
  before deploying worktree changes.
