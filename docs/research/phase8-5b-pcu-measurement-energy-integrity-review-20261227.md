# Phase 8.5B PCU measurement and energy integrity — verification and remediation (2026-12-27)

Status: **offline/synthetic implementation verification only.** No
deployment, production configuration/service/database change, physical
command, inverter/selector write, serial port access or `/mnt` access was
performed. Existing BMS firmware-scaling corrections were preserved and their
focused tests re-run.

## 1. Confirmed defects and fixes

### 1.1 Cached 30-second PCU readings integrated every snapshot tick

- **Defect:** the selected-only path (`pcu_dual.enabled=false`, used by ARI
  selected telemetry and Labor selected-identity telemetry) supplied the last
  cached `pcu_electrical` value to `EnergyIntegrator.ingest()` as a normal
  source every 1 s snapshot, using snapshot `generated_at` as the observation
  timestamp. A 30 s PCU acquisition was therefore repeatedly observed and
  linearly integrated on snapshot cadence.
- **Fix:** selected PCU observations are extracted separately and valid
  integration requires the electrical block's own
  `pcu_electrical.response_received_at`, passed through
  `record_pcu_module_sample(..., captured_at=<actual>)`. Missing electrical
  capture timestamps fail closed and break continuity; they never borrow a
  newer state/selector timestamp or snapshot cadence for cached raw words.
  Repeated cached snapshots with the same capture timestamp are deduplicated
  and add no energy or sample count; only actual new captures integrate.
  Dual-PCU scheduler events already carried actual capture timestamps and keep
  that path.

### 1.2 Invalid selector attribution did not break integration continuity

- **Defect:** the selected path relied on block freshness/values and snapshot
  tick timestamps; an invalid or withheld selector attribution could reset or
  bridge continuity at the wrong time, and switching modules did not explicitly
  close the previous selected module's continuity.
- **Fix:** invalid/withheld selected observations retain the affected block's
  actual capture timestamp and are recorded as invalid observations for
  existing module counters (without creating fabricated modules from withheld
  evidence), resetting `last_sample_at`/source continuity. A valid change of
  selected module breaks the prior module's continuity at the transition
  timestamp; the next valid capture establishes a fresh baseline. Dual-PCU
  scheduler failure/restoration events remain continuity breaks.

### 1.3 Live serial identity versus historical identity

- **Defect:** selected-identity verification compared a new live serial only
  against the persisted selected-identity record, not legacy/verified historical
  identities; `_pcu_known_identities()` preferred legacy entries with
  `setdefault`, so a conflicting historical serial could mask the freshly
  verified serial. Automatic dual-PCU restart did not load persisted dual
  capture identity into scheduler history, and startup PCU 1 probing did not
  compare live serial against that historical identity. Viewer/Energy Balance
  paths could silently prefer a live serial over a conflicting historical one.
- **Fix:** selected identity verification rejects conflicts against both the
  persisted selected record and legacy verified identities
  (`identity_conflict_historical`), never overwrites/persists the conflicting
  record, and `_pcu_known_identities()` explicitly marks cross-source conflicts
  (including conflicting legacy investigation/dual/selected records) as
  withheld. `PcuDualScheduler` receives the owner's persisted/verified known
  identities plus the persisted automatic capture/restoration history, and
  rejects live startup, PCU 1, PCU 2 and restoration conflicts
  (`startup_pcu1_identity_conflict_historical`, `pcu1_serial_changed`,
  `pcu2_serial_changed`) without accepting the conflicted live value.
  `snapshot_views` detects cross-source known-identity conflicts for selected
  attribution (including persisted dual PCU 1 restoration history and raw-word
  mismatches); `energy_balance` rejects selected live-vs-historical and dual
  live-vs-any-persisted-investigation/automatic/restoration history with
  explicit `identity_conflict_historical` withholding. Historical one-shot
  captures remain separately qualified `last_verified` and never override
  valid live automatic values.

### 1.4 15-second freshness versus 30/60-second PCU acquisition

- **Defect:** `web/energy_balance.py` applied the generic 15 s inverter
  freshness bound (`FRESHNESS_MAX_AGE_S`) to PCU selected and automatic dual
  modules, so a fresh 30 s/60 s PCU capture became unavailable after 15 s and
  combined PCU/residual displays intermittently disappeared.
- **Fix:** selected PCU freshness uses the selected block's declared
  `max_age_s` (`2 × pcu_interval_s + poll_interval_s`, currently 61 s);
  automatic dual-PCU freshness uses the module's scheduler
  `freshness_max_age_s` / `2 × interval + poll` cadence (61 s PCU 1, 121 s
  PCU 2), with generic 15 s retained only for non-PCU measurements and legacy
  snapshots lacking cadence metadata. Automatic snapshot projections also carry
  `freshness_max_age_s` so latest-measurement fallback respects the same bound.

## 2. Numerical verification

Direct linear-integration tests over exactly 30 seconds verify both transitions
produce **0.208333 Wh**:

- `50 W → 0 W` at 30 s: positive/charge = `0.5 × 50 × 30 / 3600 =
  0.2083333333 Wh`, discharge = 0, net = +0.2083333333 Wh.
- `0 W → 50 W` at 30 s: positive/charge = `0.5 × 50 × 30 / 3600 =
  0.2083333333 Wh`, discharge = 0, net = +0.2083333333 Wh.

The selected path is tested across synthetic ARI and Labor owners and snapshot
refresh frequencies 1, 5, 15 and 30 seconds; cached snapshots between captures
add zero. Direct selected `EnergyIntegrator.ingest()` and dual
`record_pcu_module_sample()` tests verify repeated same-timestamp captures add
nothing across refresh frequencies 1, 5, 15 and 30 seconds; full dual-owner
capture paths are also verified at 1 s and 5 s owner cadences. Invalid selector
attribution or a missing electrical capture timestamp between valid captures
breaks continuity and prevents bridging in both direct integrator and real
selected-owner tests.

## 3. Independent read-only review findings and dispositions

An independent read-only review of the uncommitted Phase 8.5B diff was
performed, including synthetic reproductions. All findings were addressed:

1. **High — legacy historical source conflict was last-writer-wins**
   (`owner._legacy_pcu_known_identities`). **Fixed:** all legacy
   investigation/dual/restoration entries are merged fail-closed; conflicting
   serials or raw words produce an explicit `identity_conflict_historical`
   entry rather than overwriting an earlier source. Added owner-level conflict
   test and direct helper assertion.
2. **High/Medium — Viewer/snapshot cross-source conflict gaps.**
   **Fixed:** `snapshot_views` now includes persisted dual PCU 1 restoration
   identity and detects raw-word/cross-source conflicts in
   `_snapshot_known_pcu_identities`, `_snapshot_historical_pcu_identities`,
   automatic dual candidate filtering, selected attribution and latest-payload
   projection; `energy_balance` checks selected/automatic dual live identity
   against investigation, persisted automatic capture and restoration history.
   Added selected snapshot-projection conflict, automatic dual snapshot
   projection conflict, and `extract_pcu_modules` cross-source conflict tests.
3. **Medium — scheduler cross-store historical identity.** **Fixed:**
   `PcuDualScheduler` receives owner persisted/verified known identities,
   loads its persisted capture/restoration history, and checks startup,
   periodic PCU 1/PCU 2 and restoration verification against all historical
   entries. Added owner-level cross-store conflict tests for both PCU 1
   startup and PCU 2 capture.
4. **Medium — missing electrical capture timestamp fallback.**
   **Fixed:** valid selected integration now requires
   `pcu_electrical.response_received_at`; missing timestamps are invalid
   observations that break continuity rather than integrating cached raw
   words with snapshot or other-block timestamps. Added focused continuity
   test.
5. **Missing tests identified by review.** **Added:** full dual-owner
   50→0/0→50 30 s capture energy, direct dual refresh-cadence (1/5/15/30 s)
   dedup/integration, PCU 2 persisted-history restart conflict, cross-store
   PCU 1/PCU 2 history conflicts, selected and automatic dual snapshot
   projection conflicts, owner conflicting legacy sources, and missing
   electrical timestamp continuity break.

## 4. Validation

- New focused suite `tests/test_pcu_energy_integrity_phase8_5b.py`: 50 passed.
- Combined focused run of the new suite plus existing PCU/energy/shared/BMS
  suites: 237 passed, including `test_bms_firmware_scaling.py`,
  `test_pcu_telemetry.py`, `test_pcu_selected_identity.py`,
  `test_pcu_dual_acquisition.py`, `test_pcu_dual_startup_gating.py`,
  `test_pcu_dual_commissioning_validation.py`, `test_pcu_phase8_2a.py`,
  `test_energy_balance.py`, `test_phase8_2b_energy.py`,
  `test_phase8_2b_measurement.py`, `test_numerical_reference_phase8_2b.py`,
  `test_ram_first_storage.py`, `test_shared_acquisition.py`.
- `git diff --check`, changed-file compilation and `scripts/test.sh docs`
  passed. No component/full regression, deployment, production access,
  physical command, selector/inverter write or `/mnt` access was performed per
  task constraints.
