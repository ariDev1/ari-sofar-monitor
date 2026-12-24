# Phase 5R — coordinated deployment and commissioning of EMS revision 41aac5f

Status: **deployed and accepted.** Initial preparation was on 2026-12-24,
branch `feature/autonomous-ems-controller`. Recovery, deployment and read-only
acceptance were completed under explicit operator authorization; see the
completion record below.

Deployment candidate: `bba92fa` (base `416f077` plus the focused
physical-transmission audit reconciliation, publication-freshness cap and
stale-transaction read-connection reset). Desired configuration remains Fixed
Passive **`3 / 0 / 100 / 400`** with timeout/action `0/0`. The earlier
`41aac5f` staging is superseded and must not be deployed.

## Completion record

* Operator-authorized controller-only recovery restart preserved
  `restoration_required=true`, `restoration_verified=false`,
  `unresolved_write=null`, `original-snapshot.json` digest, desired reference
  `3/0/100/400`, and fresh protection evidence; local acquisition and gateway
  were not restarted.
* One operator-authorized Stop & Restore succeeded: restoration schedule
  `[0, 0, 0, 0, 0, 0]` was physically written at `0x1187`, read back and
  verified; controller execution became `state=monitoring`,
  `reason=restored_and_stopped`, `restoration_required=false`,
  `restoration_verified=true`, `unresolved_write=null` with ownership released.
  Local acquisition subsequently reported fresh mode `3`, schedule
  `[0, 0, 0, 0, 0, 0]`, timeout/action `[0, 0]`.
* Omarchy controller and local acquisition were deployed from the verified
  `bba92fa` staging bundle; controller PID 764415 and local acquisition PID
  764363 run from
  `/home/rene/Projects/ari-sofar-ems-controller-bba92fa`. Gateway PID 172772 was
  left unchanged.
* Workstation Viewer was activated at the validated immutable `bba92fa`
  snapshot `20261224T225657Z-bba92fa-d8fa4c37edad-9a9798` (previous
  `d6ad2d1` preserved for rollback). The CLI update wrapper refused because the
  local branch is ahead of its stale upstream ref; activation used the same
  lifecycle lock, clean-tree check, control-state gate, validation, ordered
  stop/activate/start and automatic rollback path without fetching or rewriting
  history.
* All prepared live read-only acceptance checks passed, including controller and
  Viewer proxy latency, authoritative publication contract/freshness and
  `max_age_s=15.0`, acquisition cycle budget, `max_control_blocks_per_cycle=3`,
  BMS/fault block `max_age_s=12.5` advancing timestamps, restoration state,
  desired reference `3/0/100/400`, ownership release, stale-control guards,
  and both inverter devices online. Labor was not modified.
* Evidence (including restoration, deployment logs, acceptance output and final
  state) is preserved and SHA-256 verified under
  `.private-evidence/ems-coordinated-deployment-41aac5f-20261224T223834Z/`.
* A live emergency Stop & Restore exercise remains intentionally deferred to a
  separately authorized future supervised session with independent shutdown
  readiness.

## Confirmed restoration preflight defect and recovery path

Both failed live Stop & Restore attempts (`22:44:06` and `22:51:11 UTC`) had
identical blockers: `communication_unavailable:realtime_sysinfo_mask`,
fault-coverage-mask unavailable for `fault_words_1_18/19_30`,
`fault_word_coverage_incomplete` and `capability_masks_not_usable`, with no
physical write. Normal readiness/monitoring used fresh local-acquisition
snapshots and showed all masks/protection blocks fresh. Restoration evidence
acquisition is different:

1. initial restoration preflight uses the normal read path and passes;
2. `_begin_command_transaction` pauses local acquisition via the
   `manual_control` lease, then reads direct gateway FC03 evidence through a
   cached `GatewayReadClient`/`RemoteRtuTransport` keep-alive connection;
3. that cached connection had been idle since the earlier activation
   transaction. The gateway closed the idle socket; the first transaction read
   (`0x0400`/4 `realtime_sysinfo_mask`) failed on the stale socket before
   reaching the gateway (absent from gateway request audit), then the next read
   reconnected and all later masks/blocks succeeded. The missing realtime mask
   skipped fault-word reads and produced the exact blockers.

`bba92fa` adds a local read-only `reset_connection()` on the transaction client
after ownership pause and before the single bounded preflight, so the
transaction opens a fresh gateway socket without retry or protection changes.
The focused regression test
`test_supervised_restoration_resets_stale_transaction_gateway_connection`
reproduces failure on a stale keep-alive socket without the reset and validates
the complete activation→pause→transaction-preflight→write→readback→restored
transaction with it. Failed-attempt evidence is preserved under
`.private-evidence/ems-coordinated-deployment-41aac5f-20261224T223834Z/restoration-attempts/`.

### Safe recovery path for the currently deployed controller

The currently deployed controller (`2c662c9`) still holds the stale cached
transaction read client in memory. Do **not** perform another blind retry.
The safe operator-controlled recovery, requiring explicit operator
authorization, is:

1. Preserve current evidence/backups (`phase5r-bba92fa-20261224T225651Z`) and
   verify no ownership lease is active (`ownership.held=false`, gateway lease
   null), state `fault`, `restoration_required=true`,
   `restoration_verified=false`, `unresolved_write=null`, original snapshot
   digest `1e0d9cfa5f8d8cdb0f2a0baa8ac417edf0a2f1093deeb8376caf92925cab2f13`.
2. Operator-authorized **controller-only service restart on Omarchy** to clear
   the in-memory stale client (no code/config/unit change, no deployment, no
   local-acquisition/gateway/Labor restart):
   `systemctl --user restart ari-sofar-ems-controller.service`.
   The persisted `execution.json`, `original-snapshot.json`, `desired.json`,
   `restoration_required` and restoration authorization are unchanged; restart
   neither restores nor writes the inverter automatically.
3. Read-only post-restart check: state remains `fault`,
   `restoration_required=true`, `restoration_verified=false`,
   `unresolved_write=null`, `ownership.held=false`; all five capability masks
   fresh/success, fault words/BMS protection fresh, `stop-restore` available.
4. Operator explicitly authorizes and performs **one** Stop & Restore. With a
   fresh transaction client it must create a fresh gateway socket, pass all
   capability/fault-coverage preflight checks, write only the captured
   restoration schedule `[0,0,0,0,0,0]` (or ordered original restoration
   steps), verify immediate/fresh readback and final mode/schedule/timeout
   evidence, then set `restoration_required=false`,
   `restoration_verified=true`, `unresolved_write=null`, ownership released.
5. If that attempt fails or does not produce verified restoration, stop
   retrying and use the documented independent electrical shutdown/manual
   operator recovery path; never bypass protection or clear the restoration
   obligation manually.

Once recovery is verified, continue the coordinated commissioning deployment
below with the `bba92fa` staging.

## 1. Preserved active supervised experiment evidence

Read-only evidence captured before any transition:

* Archive: `.private-evidence/ems-coordinated-deployment-41aac5f-20261224T223834Z/`
  with `SHA256SUMS`, `RECONCILIATION.md` and `RECONCILIATION.json`.
* Active attempt: `0432bb6c6d114da49000be62e1e72835`, authorization
  `ari-supervised-commissioning-20261224T214022Z`, consumed once.
* Current actual/verified profile: Passive `3 / 0 / 100 / 400`; original
  restoration snapshot: mode `3`, schedule `0 / 0 / 0`, timeout/action `0/0`.
* Restoration obligation remains required; no unresolved write; write count
  this boot is 1; ownership and gateway lease are active while the session runs.
* Captured: controller/local-acquisition `/v1/status`, `/v1/execution`,
  `/v1/events`, `/v1/configuration`, `/v1/snapshot`, `/v1/ownership`; persisted
  state/events/original snapshot/desired; controller/local/gateway config paths
  and systemd units; gateway command/ownership journal audit; controller/local
  journal; live Workstation deployment manifest and proxy status.
* **Subsequent fail-closed event during preparation (22:39:39 UTC):** while
  preparation only performed read-only captures/staging (controller/local PIDs
  unchanged), the gateway logged a 1029.765 ms timeout on `0x0584` (`PV` block)
  followed by `connection_lost`; supervised monitoring then saw stale/unavailable
  protection blocks and stopped writes, released ownership and entered
  `communication_lost` with `restoration_required=true`, `restoration_verified=false`,
  `unresolved_write=null` and `write_count_boot=1` (no further writes/automatic
  restoration/reactivation). Local acquisition subsequently returned to
  `communication_outcome=success`. The original active-state capture plus this
  final-state evidence are both preserved under `final-state/` with
  `SUMMARY.json`; `Stop & Restore` is still mandatory before any deployment.

### Physical-transmission reconciliation

The active attempt summary and activation events in the currently deployed
controller show `physical_transmission: false`, while the actual audit proves
exactly one physical write:

* Gateway audit: `gateway_command_done request_id=b4c7a681-5361-487b-968f-198711495431 operation=write channel=inverter_1 slave=1 address=4487 outcome=write_acknowledged_readback_verified physical_transmission=True`.
* Controller event: `autonomous_command_verified`, `0x1187`, words
  `[0, 0, 0, 100, 0, 400]`, immediate/fresh readback matched,
  `write_count_boot=1`, `physical_transmission=true`.
* Cause: the deployed success-summary path returned only
  `request_status=success` and dropped the write result's transmission flag.
  `41aac5f` propagates `physical_transmission` across mode/schedule writes and
  adds regression assertions. The historical active evidence is preserved
  unchanged (not rewritten); reconciliation is documented in the archive.

## 2. Staged deployments and verified rollback

### Omarchy controller/local acquisition

* Staged immutable project:
  `/home/rene/Projects/ari-sofar-ems-controller-bba92fa`
  (full commit `bba92fa`; includes all fixes).
* Staged venv:
  `/home/rene/.local/venvs/ari-sofar-ems-bba92fa`
  (installed from the staged project; source/installed `execution.py` hashes
  verified equal).
* Deployment/rollback bundle:
  `/home/rene/.config/ari-sofar-deployment-backups/phase5r-bba92fa-20261224T225651Z/`
  containing:
  * `config/` — live controller/local/gateway configs and authorization copies
    captured before transition (no token values);
  * `units/` — live controller/local/gateway unit backups;
  * `state/` — pre-transition execution/state/desired/original/ownership
    evidence copies (reference only; rollback never overwrites live state);
    note this directory was captured just after the 22:39:39 UTC fail-closed
    event, while the initial active-state capture is in the private evidence
    archive above;
  * `staged-config/` — validated production configs
    (`freshness_max_age_s = 15.0`; `passive_fault_bms_interval_s = 5.0`;
    `max_control_blocks_per_cycle = 3`; existing `cycle_budget_s = 0.90`);
  * `staged-units/` — controller/local systemd units pointing to the staged
    project and venv;
  * `deploy.sh` — operator-authorized apply script with idle/restoration
    preconditions, checksum verification, `--check` validation and ordered
    controller/local stop/start;
  * `rollback.sh` — restores pre-transition controller/local units/configs and
    restarts them without overwriting restored live state/evidence;
  * `logs/config-validation.json`, staged `--check` outputs and `SHA256SUMS`.
* Staged binaries `--check` passed with the staged configs. Validated parsed
  values: controller `poll_interval_s=10.0`, `freshness_max_age_s=15.0`,
  publication max age `15.0`, desired `3/0/100/400`, execution supervised;
  local acquisition `poll_interval_s=1.0`, `cycle_budget_s=0.90`,
  `passive_fault_bms_interval_s=5.0`, `max_control_blocks_per_cycle=3`,
  protection max snapshot age `12.5 s` (capped at 15 s for older configs).
* Gateway is **unchanged** (config/unit backed up only; no gateway restart or
  command-rule change).

### Workstation Viewer

* Prepared immutable Viewer snapshot:
  `/home/rene1/ari-sofar-monitor/.ari-sofar-runtime/deployments/20261224T225657Z-bba92fa-d8fa4c37edad-9a9798`
  (validated; active pointer unchanged at `d6ad2d1`). The earlier `41aac5f`
  snapshot is superseded.
* Current Viewer rollback backup:
  `/home/rene1/.config/ari-sofar-monitor/private-backups/phase5r-viewer-d6ad2d1-20261224T224028Z/`
  (`active.json`, `release.json`, `config.toml`, `SHA256SUMS`).
* Lifecycle rollback remains `./update-sofar-monitor.sh --rollback` (restores
  preserved `d6ad2d1` deployment after activation).
* Remote read-only acceptance helper prepared:
  `/home/rene1/.config/ari-sofar-monitor/private-backups/phase5r-viewer-d6ad2d1-20261224T224028Z/acceptance.py`.

## 3. Operator-controlled transition (only after explicit authorization)

**Prerequisite: the current supervised session must be stopped and restored
before deployment.** At preparation end the controller is fail-closed in
`communication_lost` after the 22:39:39 UTC gateway timeout, with
`restoration_required=true` and no ownership; the operator must still execute
Stop & Restore. Do not deploy before verified successful restoration and
explicit deployment authorization.

1. **Stop & Restore the current supervised session (operator, current controller):**
   use the existing supervised-session `Stop & Restore` control (also the
   documented emergency restoration path) with independent electrical shutdown
   readiness. Do not start another session or consume a new authorization.
   Because the controller is in `communication_lost` with restoration still
   required, Stop & Restore is mandatory and must be verified before any
   deployment.
2. **Verify restoration (read-only, Workstation/Omarchy):**
   * controller `/v1/execution`: `state` idle/monitoring, `restoration_required=false`,
     `restoration_verified=true`, `unresolved_write=null`, `ownership.held=false`;
   * actual restored values: mode `3`, schedule `0/0/0`, timeout/action `0/0`
     with fresh readback and restoration physical-write audit evidence;
   * desired reference remains `3/0/100/400` (`/v1/configuration` and
     `desired.json`);
   * local acquisition `/v1/ownership`: `local_acquisition_allowed=true`, no
     `autonomous_control` lease;
   * Labor acquisition/facilities remain successful and untouched.
3. **Record explicit operator deployment authorization** (operator/time) and
   verify backup hashes:
   ```bash
   cd /home/rene/.config/ari-sofar-deployment-backups/phase5r-bba92fa-20261224T225651Z
   sha256sum -c SHA256SUMS
   ```
4. **Deploy Omarchy controller + local acquisition (ordered):**
   ```bash
   ARI_EMS_DEPLOY_CONFIRM=after-stop-restore-authorized \
     /home/rene/.config/ari-sofar-deployment-backups/phase5r-bba92fa-20261224T225651Z/deploy.sh
   ```
   The script refuses unless the controller is safely idle/restored and the
   confirmation token is present; it validates staged configs/binaries, stops
   controller then local acquisition, installs staged configs/units atomically,
   starts local acquisition and waits for health, starts controller and waits
   for fresh `status_publication` with `max_age_s=15.0`. Gateway is not
   restarted.
5. **Deploy Workstation Viewer (after controller/local healthy):**
   ```bash
   cd /home/rene1/ari-sofar-monitor
   ./update-sofar-monitor.sh --no-fetch --branch feature/autonomous-ems-controller
   ```
   Lifecycle refuses active/unresolved control sessions, prepares/validates the
   immutable Viewer snapshot at the checked-out revision, preserves the
   previous `d6ad2d1` deployment and verifies the running deployment.
6. **Run live read-only acceptance checks:**
   ```bash
   /home/rene1/.config/ari-sofar-monitor/private-backups/phase5r-viewer-d6ad2d1-20261224T224028Z/acceptance.py
   ```
   Checks: status latency (direct `/v1/status`, `/v1/execution`, Viewer proxy;
   p95 < 500 ms, max < 1500 ms), publication freshness/contract/timestamps and
   `max_age_s=15.0`, protection cadence/freshness (`bms_realtime`, `bms_alarms`,
   `fault_words_1_18`, `fault_words_19_30`: fresh, `max_age_s=12.5`, response
   timestamps advancing), cycle budget/max control blocks, ownership release,
   restored state, desired reference `3/0/100/400`, Labor untouched by scope,
   and deployed Viewer stale-control/emergency Stop & Restore contract.
7. **Stale controls and emergency Stop & Restore:**
   * Deployed Viewer checks verify the stale-state gate (`controlsAreStale`,
     stale publication banner, disabled mutating controls except `Stop & Restore`
     with explicit emergency confirmation and live controller revalidation).
   * Focused synthetic/static checks remain the deterministic stale-path
     validation:
     `pytest -q tests/test_ems_controller.py tests/test_shared_acquisition.py tests/test_ems_controller_viewer.py tests/test_ems_autonomous_execution.py tests/test_supervised_ems_commissioning.py`.
   * A live emergency `Stop & Restore` exercise is performed only during a
     separately authorized future supervised session with independent shutdown
     readiness: verify the button stays available, confirm emergency prompt,
     verify immediate/fresh restoration readback, physical write audit and
     `restoration_required=false`; do not induce stale state in production.
8. **If deployment validation/startup fails — rollback sequence:**
   * On Omarchy run
     `/home/rene/.config/ari-sofar-deployment-backups/phase5r-bba92fa-20261224T225651Z/rollback.sh`
     (refuses active/restoration-obligated session; restores previous
     controller/local units + configs and restarts them, preserving live state).
   * On Workstation run `./update-sofar-monitor.sh --rollback` (restores
     preserved `d6ad2d1` deployment).
   * Verify both services return to old revisions/configs, desired remains
     `3/0/100/400`, restoration state unchanged, and Labor untouched.

## 4. Explicitly out of scope for this preparation

No deployment, service restart, inverter command/write, authorization change,
new supervised attempt, gateway edit/restart, Labor change, database VACUUM or
desired-profile change was performed. The active experiment remains owned by
the currently deployed revisions until the operator completes Stop & Restore
and explicitly authorizes the transition above.
