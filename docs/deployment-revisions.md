# ARI deployed component revisions

Status: **verified deployment and rollback record for the Workstation Viewer,
Omarchy/home components and Toshiba/Labor components**, updated 2027-01-02 UTC
with the EMS mode-transition correction (`3b991a0`) deployed to the Workstation
Viewer and Omarchy/home EMS controller only, preserving `976dbb5`/`b1cb789`
Viewer deployments and `7ca3488`/`7d454ed` controller rollback targets, with
Emonio acquisition, gateways, acquisition owners, Emonio Viewer and Toshi/Labor
untouched. Earlier on 2027-01-01 UTC, the Viewer-only read-only External
measurements panel deployment (`976dbb5`) was recorded on branch
`feature/external-emonio-viewer`, preserving `b1cb789` as the Viewer rollback
target and making no controller, gateway, acquisition owner, Emonio Viewer,
Toshi/Labor or physical-write change. Earlier on
2027-01-01 UTC, branch `feature/emonio-readonly-measurement` recorded the
Stage 1 read-only Emonio P3 measurement deployment (`7ca3488`) on the Omarchy
EMS controller. The rejected `b598fa3` deployment
attempt and rollback remain recorded below; the summary-metadata race was
corrected by commits `62631c5`, `b338dc4` and `4e9adfe`, focused-tested, then
deployed in the required order to both local acquisition owners and the
Viewer as commit `4e9adfe3e0f1eaad232499f7420d6bd30413e2d6`. The subsequent
History audit corrective revision `06b3c03919c67a2d7493776f2ccc3a336d8db562`
was deployed **Viewer-only** at `11:20:30` UTC, preserving `4e9adfe` as the
Viewer rollback target. The compact 60-minute History revision
`5e4c7f1802cdc5fd0abfa28f4bee316cb92e3326` (`5e4c7f1`) was then deployed in
the required order to both local acquisition owners and the Workstation
Viewer, preserving the previous `4e9adfe` owner snapshots/venvs and the
`06b3c03` Viewer deployment for rollback. Both EMS controllers were left on
isolated `058fa80` during the `5e4c7f1` work and both gateways were unchanged;
the ARI controller experienced a transient ownership-API outage fault during
the owner restart and was resumed by one operator-approved Start EMS action.
The controller correction series `ce30a46`/`4d93c5b`/`7d454ed` was then
deployed to the **Toshiba/Labor EMS controller** at `15:47:49` UTC and, after
explicit approval of the documented code-only maintenance procedure, to the
**Omarchy/ARI EMS controller** at `15:49:39` UTC, preserving `058fa80` as the
controller rollback target for both hosts. No physical write, profile reset,
acquisition interruption, outage-recovery demonstration, gateway restart or
owner restart was performed by either maintenance. The Stage 1 read-only Emonio
measurement revision `7ca3488ee3c0f773e2b1ec0c7557b37569fbe4b1` was then deployed
only to the **Omarchy/ARI EMS controller** at `21:53:41` UTC (local `22:53:41`
CET), preserving `7d454ed` as the controller rollback target; no physical
write, manual takeover, restoration action, gateway/local-owner/Emonio-Viewer
change or Toshi/Labor change was performed. See the
[Viewer-only 976dbb5 External measurements panel deployment](#2027-01-01-viewer-only-976dbb5-external-emono-measurements-panel-deployment),
[Omarchy EMS controller 7ca3488 Stage 1 Emonio deployment](#2027-01-01-omarchy-ems-controller-7ca3488-stage-1-emonio-read-only-measurement-deployment)
the
[EMS mode-transition correction 3b991a0 deployment](#2027-01-02-ems-mode-transition-correction-3b991a0-deployment),
and the
[Toshi and Omarchy EMS controller 7d454ed deployment](#2027-01-01-toshi-and-omarchy-ems-controller-7d454ed-deployment),
[compact 60-minute History 5e4c7f1 deployment](#2027-01-01-compact-60-minute-history-5e4c7f1-deployment-and-controller-recovery),
[Viewer-only 06b3c03 deployment](#2027-01-01-viewer-only-06b3c03-deployment),
[regression correction and 4e9adfe deployment](#2027-01-01-b598fa3-regression-correction-and-4e9adfe-deployment)
and the
[2027-01-01 deployment attempt and rollback](#2027-01-01-b598fa3-deployment-attempt-and-rollback)
below for measured results. Annotated milestone tags
`operator-interface-milestone-20261231-viewer` (`09f65fb`) and
`operator-interface-milestone-20261231-controller` (`11fb23c`) remain unchanged;
see [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md)
and [operator-message-standard](operator-message-standard.md).
The Labor operational baseline is recorded
in [labor-operational-baseline-20261231](labor-operational-baseline-20261231.md).
This is an operational record; no credentials, tokens, private device
addresses, backup contents or hardware serial details are included.

This record supersedes earlier inspection tables for current-state reporting;
earlier deployments and verification notes remain in Git history.

## Current deployed state (verified 2027-01-02 UTC)

| Component / host | User service | Executable / runtime snapshot | Verified Git revision | Deployment / process identity | Verification status |
|---|---|---|---|---|---|
| Workstation Viewer | `ari-sofar-monitor.service` (workstation) | Managed immutable snapshot `.ari-sofar-runtime/deployments/20270101T232046Z-3b991a0a6030-2138475fe6d8-92aa6d` via `.ari-sofar-runtime/launcher.py` and `.venv/bin/python` | `3b991a0a603014423822b44a561a80f2eb02bbb6` (`fix/manual-ems-stored-reference`; Manual/Local EMS selection activates stored reference; automatic recovery resumes active profile; refresh/feedback convergence; clean, pushed) | `deployment_id=20270101T232046Z-3b991a0a6030-2138475fe6d8-92aa6d`; listens `127.0.0.1:8788`; previous pointer `20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac` (`976dbb5`), with `b1cb789` deployment also preserved by retention=3; pre-update pointer/unit backup `.ari-sofar-runtime/backups/ems-transition-correction-20270101T232041Z/`; active PID `85849` (previous `50480`) | **Deployed and operationally verified** 2027-01-02 via `/api/v1/application` (`running_revision=3b991a0`, deployment id matches, schema `9`, matching database identity, `running_dirty=false`, compatibility `compatible`); both devices online with fresh snapshots; Viewer/control/telemetry APIs responsive; deployed static `ems-controller.js` contains stored-desired Start and no implicit Manual→EMS transfer branch; no active manual session; details recorded below |
| Earlier Workstation Viewer revisions (preserved rollback/history) | `ari-sofar-monitor.service` snapshot history | Preserved deployments `20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac` (`976dbb5`, immediate rollback pointer), `20270101T200134Z-b1cb789fc62f-5f4674a9c203-1e0f98` (`b1cb789`, prior rollback preserved) and `.ari-sofar-runtime/deployments/20270101T133532Z-5e4c7f1802cd-5b79fa8fefb8-f9cd77` (`5e4c7f1`) | `976dbb5e0d8921ee825cf6f25885a826a5d7fc96` (`feature/external-emonio-viewer`), `b1cb789fc62f97d85c431179d7922d6127692c22`, `5e4c7f1802cdc5fd0abfa28f4bee316cb92e3326` | Earlier pointer/unit backups `.ari-sofar-runtime/backups/external-emonio-viewer-20270101T221054Z/`, `.ari-sofar-runtime/backups/history-5e4c7f1-20270101T133528Z/` and earlier records remain preserved | **Previously deployed and operationally verified**; preserved immutable deployments for rollback/historical evidence, not currently active |
| Omarchy/home EMS controller | `ari-sofar-ems-controller.service` (Omarchy) | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-3b991a0` / per-revision venv `/home/rene/.local/venvs/ari-sofar-ems-3b991a0/bin/python` | `3b991a0a603014423822b44a561a80f2eb02bbb6` (`fix/manual-ems-stored-reference`; explicit EMS selection vs automatic recovery distinction; includes `7ca3488` Emonio read-only measurement and `7d454ed` reliability corrections as ancestors) | Tarball snapshot + per-revision venv; unit updated only for `WorkingDirectory`/`ExecStartPre`/`ExecStart` paths; backup directory `/home/rene/.config/ari-sofar-deployment-backups/ems-transition-correction-3b991a0-20270101T232140Z/`, unit backups `.bak-pre-3b991a0` (pointing to `7ca3488`) and `.bak-pre-7ca3488` (pointing to `7d454ed`); approved controller-only restart at `23:21:47` UTC → PID `3247163→3285486`; owner PID `3053679` and gateway PID `2231589` unchanged; service reports `0.11.0` | **Deployed and operationally verified** 2027-01-02: state `monitoring` (`restored_and_stopped`), active_profile `null`, desired Fixed Passive `3/0/100/400` unchanged, restoration_required=false/restoration_verified=true, original snapshot digest `ea9c370b...` and file hash `0b545c9a...` unchanged, config/authorization hashes unchanged, `write_count_boot=22` unchanged, ownership released, no active manual session, no physical transmission; Emonio measurement `ONLINE`/fresh with cycles advancing `10→12`; rollback `7ca3488` snapshot/venv/unit and `7d454ed` rollback artifacts preserved; Toshi/Labor untouched |
| Omarchy/home RS-485 gateway | `ari-sofar-gateway.service` (Omarchy) | `/home/rene/Projects/ari-sofar-gateway-73dc63c` / `/home/rene/.local/venvs/ari-sofar-gateway-73dc63c/bin/ari-sofar-gateway` | Snapshot `73dc63c134b4ca2d55f0007731affda1a27fb490` | Tarball snapshot + per-revision venv; `config.py` updated to the current autonomous-rule implementation (including mode 4 and `0x1130/4` capability support) | **Unchanged / not restarted** through all 2027-01-01 deployments including `5e4c7f1`, controller updates and `7ca3488`; active PID `2231589` unchanged; command-write counters unchanged `23/23/0` through Stage 1 (`command_write_failed=0`, ownership rejections `0`) |
| Omarchy/home local acquisition owner | `ari-sofar-local-acquisition.service` (Omarchy) | Isolated snapshot `/home/rene/Projects/ari-sofar-local-acquisition-5e4c7f1` / per-revision venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-5e4c7f1/bin/python` | `5e4c7f1802cdc5fd0abfa28f4bee316cb92e3326` (isolated snapshot + venv); previous `4e9adfe` snapshot/venv `/home/rene/Projects/ari-sofar-local-acquisition-4e9adfe` + `/home/rene/.local/venvs/ari-sofar-local-acquisition-4e9adfe` preserved inactive | Unit updated only for WorkingDirectory/ExecStart paths; backup `/home/rene/.config/ari-sofar-deployment-backups/history-5e4c7f1-20270101T133209Z/`; controlled owner-only restart `13:32:14` UTC → PID `3053679`; controller PID `2638138` and gateway PID `2231589` unchanged | **Deployed and operationally verified** 2027-01-01: fresh successful acquisition with compact 60-minute raw retention; full 60-minute owner/UI/API acceptance results recorded below |
| Toshiba/Labor local acquisition owner | `ari-sofar-local-acquisition.service` (Toshiba/Labor) | Isolated snapshot `/home/rene/Projects/ari-sofar-local-acquisition-5e4c7f1` / per-revision venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-5e4c7f1/bin/python` | `5e4c7f1802cdc5fd0abfa28f4bee316cb92e3326` (isolated snapshot + venv); original editable repo `fd827cc234ecb04396e8c5b593431d1c0e725b3b` and previous `4e9adfe` snapshot/venv preserved inactive for local acquisition/fallback | Unit updated only for ExecStartPre/ExecStart paths; backup `/home/rene/.config/ari-sofar-deployment-backups/history-5e4c7f1-20270101T133032Z/`; controlled owner-only restart `13:30:38` UTC → PID `102094`; controller PID `52618` and gateway PID `867` unchanged | **Deployed and operationally verified** 2027-01-01: fresh successful acquisition with compact 60-minute raw retention; full 60-minute owner/UI/API acceptance results recorded below |
| Toshiba/Labor EMS controller | `ari-sofar-ems-controller.service` (Toshiba/Labor) | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-7d454ed` / per-revision venv `/home/rene/.local/venvs/ari-sofar-ems-7d454ed/bin/python` | `7d454edb786af5e074454f9841100c998c7f72bc` (`feature/history-plot-worker`; controller ownership-history and continuity correction; rollback target `058fa80` snapshot/venv preserved) | Tarball snapshot + per-revision venv; unit updated only for `WorkingDirectory`/`ExecStartPre`/`ExecStart` paths; backup directory `/home/rene/.config/ari-sofar-deployment-backups/ems-controller-7d454ed-20270101T154732Z/` and unit backup `.bak-pre-7d454ed` pointing to `058fa80`; controlled controller-only restart `15:47:49` UTC → PID `52618→108214`; owner PID `102094` and gateway PID `867` unchanged; service reports `0.11.0` | **Deployed and operationally verified** 2027-01-01: state `monitoring` (`restored_and_stopped`), unchanged Self-use settings `0/0/0/0/0/0`, controller ownership released, authorization valid, `write_count_boot=14`, gateway counters unchanged `6/6/0`, config/authorization/original-snapshot hashes unchanged, fresh owner acquisition (`sequence 440515→440518`, snapshot age `0.22 s`, `success`/`complete_success`); persisted ownership-continuity anchor remains null/absent while monitoring/no active supervision; rollback `058fa80` `--check` verified; no outage-recovery simulation or physical write performed |
| Toshiba/Labor RS-485 gateway | `ari-sofar-gateway.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv/bin/ari-sofar-gateway` pointing at `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` | Running PID `867` unchanged; editable repo deployment; `gateway.toml` includes the `0x1130/4` command rule and all five autonomous rules | **Unchanged / not restarted** through 2027-01-01 `4e9adfe`/`06b3c03`/`5e4c7f1` deployments and Toshi controller update; `/v1/status` reachable, command-write counters unchanged (`6/6/0`), ownership rules/authorization files unchanged, gateway command-write failures `0` |

## 2027-01-01 b598fa3 deployment attempt and rollback

Status: **attempted deployment rolled back after read-only operational
acceptance; not verified for production.** Target commit
`b598fa35574db8ec6e92a9233bca7a7cc755a692` was deployed in the required order
only to the two local acquisition owners and the Workstation Viewer; EMS
controllers, gateways, configurations, retention settings, authorization files
and restoration state were not modified.

### Pre-deployment verification and preserved rollback targets

- Running revisions verified before change: Viewer `4e4606b` deployment
  `20270101T084435Z-4e4606becf26-dd1d4da5046a-847756`; Omarchy local acquisition
  owner `/home/rene/Projects/ari-sofar-ram-first-local-20261228` + venv
  `/home/rene/.local/venvs/ari-sofar-ram-first-local-20261228`; Toshi local
  acquisition owner editable `/home/rene/ari-sofar-monitor/src` at `fd827cc`
  with venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-local-20261228`;
  both controllers `058fa80` (PIDs `2638138`/`52618`) and gateways unchanged
  (PIDs `2231589`/`867`).
- Control state: no active manual sessions, unresolved restorations or live
  control errors in the Viewer lifecycle control check. Omarchy/ARI EMS was
  `active_regulation` with restoration obligation true and ownership held by
  `ems-autonomous:inverter_home:78`; Toshi/Labor EMS was `monitoring`
  (`restored_and_stopped`), restoration obligation false/verified true and
  ownership released. Both local owners were acquisition-`success`/fresh.
- Backups preserved owner-only without token values:
  - Workstation: `.ari-sofar-runtime/backups/history-b598fa3-20270101T100818Z/`
    (`active.json`, active/previous release manifests, Viewer unit, config hash).
  - Omarchy and Toshi:
    `/home/rene/.config/ari-sofar-deployment-backups/history-b598fa3-20270101T100818Z/`
    (`units/`, config/state reference copies, `SHA256SUMS`; Toshi has no
    `desired.json` state file because its controller uses the persisted config
    profile).
  - Original Omarchy snapshot/venv and Toshi editable repo/venv were left in
    place throughout.

### Controlled deployment sequence (UTC)

1. **Toshi local acquisition owner** staged isolated snapshot
   `/home/rene/Projects/ari-sofar-local-acquisition-b598fa3` from exact Git
   archive `b598fa3` (archive SHA-256
   `099ad670126c5a4f6a48c4bc711bfc33403d8f001924c6300d23fc7b0cb96b6b`) and
   new venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-b598fa3`
   (new package source hashes matched `b598fa3`); `--check` passed with live
   config; only `ari-sofar-local-acquisition.service` ExecStart paths changed;
   restart `10:09:29–10:09:33` → PID `92117`. Controller/gateway PIDs and
   hashes unchanged.
2. **Toshi operational check before omaMac:** owner sequence advanced smoothly
   (`420340→420345`, 6/6 unique snapshots, `complete_success`, no new failures,
   no limitations/degraded blocks, no ownership pause); controller online/fresh,
   state `monitoring`, `write_count_boot=14`, restoration false/verified true,
   config unchanged, no new physical commands.
3. **Omarchy local acquisition owner** staged the same verified archive and new
   venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-b598fa3`;
   `--check` passed; only its unit WorkingDirectory/ExecStart paths changed;
   restart `10:10:20–10:10:23` → PID `2984535`. Controller/gateway PIDs and
   immutable config/state hashes unchanged; ARI remained `active_regulation`,
   `write_count_boot=15`, restoration obligation true/verified false, original
   snapshot digest and ownership unchanged, no new gateway command writes.
4. **Workstation Viewer** updated with
   `./update-sofar-monitor.sh --branch feature/history-plot-worker --no-fetch`
   `10:10:48–10:10:51` → deployment
   `20270101T101048Z-b598fa35574d-07e30157adfb-96bde2`, running revision
   `b598fa3`, schema `9`, matching database identity; both devices online.

### Read-only operational acceptance before rollback

Functional reconstruction and safety checks passed while `b598fa3` was active:

- Exact reconstructed missing AC channels returned
  `resolution=exact_raw_reconstructed`,
  `history_source=omarchy_raw_reconstruction`, exact block request/response/
  recorded timestamps, `raw_block_id`, `raw_address`, `raw_word`/`raw_words`,
  catalogue/decoder identity, capability-mask status and `source` provenance.
  Representative exact values on ARI included voltage L1/L2/L3 `212.9/223.3/
  227.0 V`, inverter currents `1.12/1.63/0.89 A`, PCC currents `10.58/10.29/
  11.08 A`; Toshi voltage L1/L2/L3 `230.6/232.6/231.0 V`, inverter currents
  `0.60/0.73/0.70 A`, PCC currents `7.55/7.35/6.95 A`. Phase reactive/PF
  missing registers reconstructed as exact raw values with
  `capability_status=unsupported` (zero values preserved, not promoted).
- Qualified calculated channels reconstructed with formulas/sources:
  ARI inverter apparent power L1 `238.448 VA`, calculated PF `-0.04194`,
  non-active/estimated reactive `238.238 VA/var`, PCC estimated voltage
  `212.9 V`, PCC apparent `2252.482 VA`, PV combined power `0.0 W`. Toshi
  inverter apparent L1 `138.36 VA`, PCC estimated voltage `230.6 V`, PCC
  apparent `1741.03 VA`, PV combined `0.0 W`; inverter calculated PF/non-active/
  estimated-reactive were explicitly withheld with
  `unsupported_source_evidence:inverter_active_power_l1,...` because Labor's
  phase active-power mask is unsupported (no fabricated values).
- Sixty-minute reconstructed requests disclosed
  `window.retention_truncated=true`, `oldest_available_at`/`newest_available_at`
  and `retention.raw_history_seconds=900.0` rather than silently presenting a
  short retained tail as 60 minutes; summary requests returned
  `resolution=minute`/`source=omarchy_summary` with sample-count/min/max/
  coverage fields distinct from exact reconstruction. Because both owners had
  just restarted, the raw ring oldest time was the restart time at acceptance
  (expected post-restart disclosure; configured retention remained `900 s`).
- Acquisition timing/freshness on the new owners was healthy: Toshi interval
  mean `1.003 s`, p95 `1.073 s`, max `1.118 s`; cycle duration mean `0.818 s`,
  p95 `0.863 s`, max `0.895 s`; snapshot age p95 `0.242 s`, max `0.782 s`;
  RSS `57.7 MiB`, CPU `12.73%` one core; 16/16 snapshots `success`/
  `complete_success`, no limitations/degraded blocks. Omarchy interval mean
  `1.001 s`, p95 `1.137 s`, max `1.216 s`; cycle duration mean `0.782 s`,
  p95 `0.837 s`, max `0.875 s`; snapshot age p95 `0.337 s`, max `0.955 s`;
  RSS `111.7 MiB`, CPU `28.58%` one core; 16/16 snapshots `success`/
  `complete_success`, no limitations/degraded blocks. These are short
  post-restart samples and not directly comparable to long-uptime baselines.
- EMS/gateway invariants stayed unchanged: ARI `write_count_boot=15`, active
  profile actual `3/0/100/400`, restoration required true/verified false,
  original snapshot digest unchanged, ownership held by the same autonomous
  owner; Toshi `write_count_boot=14`, monitoring/restored, restoration false/
  verified true, Self-use `0/0/0/0` unchanged, ownership released; gateway
  command-write requests/acknowledged/failed unchanged (`21/21/0` ARI,
  `6/6/0` Toshi); config/desired/original-snapshot/authorization hashes
  unchanged (only expected controller execution timestamps changed).

### Regression found (cause for rollback)

While `b598fa3` was running, repeated owner `/v1/status` polling concurrent with
the background summary writer/pruner triggered
`SummaryStore.status()`'s connection change-counter mismatch check while a
summary write/delete transaction was in flight. Each triggered refresh ran a
full-table `SELECT resolution, COUNT(*) ... GROUP BY` and
`MIN(bucket_start)/MAX(bucket_start)` scan of the ~500 MB summary database.
Measured on Omarchy:

- 136 `/v1/status` requests over 22.1 s: p50 `6.49 ms`, p95 `28.28 ms`, **max
  `357.46 ms`**, with `/proc/pid/io` `rchar` delta **238,397,674 bytes**
  (~10.8 MB/s) and `wchar` 6,050,548 bytes.
- 15 s acceptance sample: ARI status p95 `405.5 ms`/max `473.6 ms`, `rchar`
  ~19.5 MB/s; Toshi status max `246.5 ms`, `rchar` ~20.0 MB/s; summary DB size
  growth was zero.
- Synthetic pre-deployment benchmark had hidden this race because it did not
  poll status concurrently with writer/prune transactions. This fails the
  production acceptance requirement to eliminate repeated full-table summary
  scans and high storage read activity from status/history requests.

### Rollback executed and verified (UTC)

Rollback order was reverse deployment order:

1. **Viewer** `./update-sofar-monitor.sh --rollback --no-fetch` restored
   `4e4606b` deployment
   `20270101T084435Z-4e4606becf26-dd1d4da5046a-847756` (`10:14`). The
   `b598fa3` deployment remains preserved as the active pointer's previous
   snapshot but must not be reactivated until the summary-status race is fixed
   and regression-tested.
2. **Omarchy local acquisition owner** unit restored from backup and
   `systemctl --user daemon-reload` + owner-only restart `10:14:28–10:14:31` →
   PID `2986553`, old snapshot/venv active; controller PID `2638138` and
   gateway PID `2231589` unchanged.
3. **Toshi local acquisition owner** unit restored from backup and
   `systemctl --user daemon-reload` + owner-only restart `10:14:51–10:14:54` →
   PID `92826`, old editable repo/venv active; controller PID `52618` and
   gateway PID `867` unchanged.

Post-rollback verification: Viewer `4e4606b`, schema `9`, database identity
unchanged, both installations `successful_acquisition`, no active sessions/
unresolved restorations; both owners fresh/acquisition-success with config and
retention unchanged (restored old code again reports its pre-existing status
scan latency ~323 ms Toshi / ~588 ms ARI in the rollback check, reverting the
attempted improvement); ARI EMS still `active_regulation` with restoration
obligation true, write count `15`, same ownership/lease ID and original snapshot
digest; Toshi EMS still `monitoring`/restored with restoration false/verified
true, write count `14`, ownership released and Self-use settings unchanged;
gateway command-write counters still `21/21/0` ARI and `6/6/0` Toshi; all
config/desired/original-snapshot/authorization hashes identical to pre-attempt;
only `execution.json` timestamps changed as expected. Staged inactive
`b598fa3` snapshots/venvs remain owner-only for the follow-up fix; they are
not referenced by any active unit.

**Follow-up required before redeploying `b598fa3`:** synchronize the
`SummaryStore.status()` metadata check with writer/prune transactions (or
maintain metadata atomically under the store lock without opening the SQLite
connection concurrently) so concurrent status/history traffic never triggers a
full summary scan; add a focused concurrent writer + status/prune regression
test, then repeat the controlled deployment and acceptance. **Completed in
commits `62631c5`, `b338dc4` and `4e9adfe` and verified by the controlled
`4e9adfe` deployment below; do not redeploy `b598fa3` itself.**

## 2027-01-01 b598fa3 regression correction and 4e9adfe deployment

Status: **implemented, focused-tested, deployed and operationally verified**
on 2027-01-01 UTC. Corrective commits on
`feature/history-plot-worker`:

- `62631c5` — `SummaryStore` metadata is published under a short metadata lock;
  a writer/prune transaction marker prevents in-progress transactions from
  being treated as external modifications, and counts/bounds/change-counter
  updates happen only after successful commit.
- `b338dc4` — metadata writer state is always released and rolled back on
  SQLite and unexpected non-SQLite failure paths, including prune.
- `4e9adfe` — summary pruning uses the existing device/resolution/bucket index
  (`device_id=? AND resolution=? AND bucket_start<?`), eliminating scheduled
  prune full-table scans without a schema change or retention change.

Focused validation before deployment:

- Added `tests/test_summary_metadata_concurrency.py`: deterministic
  concurrent-style regression pausing real insert, commit and prune
  transactions while polling status, tracing SQL to assert zero
  `COUNT(*)`/`MIN/MAX` full-table metadata scans on ordinary polling; covers
  accurate metadata after commit/prune, SQLite and unexpected prune/write
  failures, and one-time manual-SQL refresh.
- Focused tests passed: `25 passed` across the new concurrency tests,
  `test_history_reconstruction.py`, storage/no-side-effect, migration/rollup,
  conflict, RAM-first and BMS-scaling summary tests; compile and
  `git diff --check` passed.
- Concurrent realistic benchmark (isolated 705,600-row summary DB,
  268,976,208 bytes; 4 status pollers + writer + pruner): 45 writer batches
  (3,150 rows), 3 prunes (8,400 rows removed), 5,389 status polls over 3.37 s;
  status p50 `0.244 ms`, p95 `0.645 ms`, max `7.275 ms`; **0 full-table
  metadata scans**; final metadata counts and bounds matched authoritative SQL;
  no writer/pruner errors. Synthetic prune I/O dropped from
  `435,212,413` bytes / `0.271 s` to `663,677` bytes / `0.001 s` after the
  bucket-index predicate fix.

### Controlled deployment sequence (UTC)

1. **Toshiba/Labor local acquisition owner (first):** staged exact Git archive
   `4e9adfe` (SHA-256
   `7442b79da39198039b6df8b8f3c354afb2f809c29f7c7478eb1f8503809641ff`) at
   `/home/rene/Projects/ari-sofar-local-acquisition-4e9adfe` and per-revision
   venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-4e9adfe`
   (source `ram_first.py` hash
   `e349e9a9e5932765d99b7a5ccb0e490d360f5d3babc4a790db0c7a6a1dd5c9c7`);
   `--check` passed against live config. Backup preserved at
   `/home/rene/.config/ari-sofar-deployment-backups/history-4e9adfe-20270101T102925Z/`;
   only owner unit ExecStart paths changed; restart `10:29:33` UTC → PID
   `94224`. Controller PID `52618` and gateway PID `867` unchanged.
   Intermediate correction snapshots `62631c5` and `b338dc4` were staged during
   the fix; live observation discovered that the scheduled prune still scanned
   the full table because its `DELETE` lacked the device predicate, which was
   corrected in `4e9adfe` before proceeding beyond Toshi.
2. **Toshi operational acceptance and observation (`10:29:42–10:31:58` UTC,
   136.0 s, PID `94224`):** 134 status polls p50 `7.31 ms`/p95 `14.51 ms`/max
   `28.14 ms`; 34 history polls p50 `13.98 ms`/p95 `15.66 ms`/max `17.79 ms`;
   no slow events or owner/summary/recording errors; outcomes `success` and
   `complete_success` only; generated snapshot age p50 `0.56 s`, max `1.06 s`;
   sequence `421510→421645`; summary available throughout with metadata counts
   `{minute: 531609, hour: 8976, day: 438}`, `measurement_rows=541023` (exact
   sum) advancing normally, oldest `2026-12-27T00:00:00+00:00`, newest
   `2027-01-01T10:30:00+00:00`; scheduled prunes observed at `10:30:36.77` and
   `10:31:36.79` UTC updated `last_prune_at` without read spikes;
   `/proc/<pid>/io` `rchar` delta was `47,215,332` bytes over 136 s (bounded
   status header reads + history queries + minute-rollover writes), with no
   prune-related burst. Only after this passed were omaMac and Viewer changed.
3. **Omarchy/home local acquisition owner:** staged the same verified archive
   at `/home/rene/Projects/ari-sofar-local-acquisition-4e9adfe` and venv
   `/home/rene/.local/venvs/ari-sofar-local-acquisition-4e9adfe`; backup
   `/home/rene/.config/ari-sofar-deployment-backups/history-4e9adfe-20270101T103223Z/`;
   only unit WorkingDirectory/ExecStart paths changed; controlled restart
   `10:34:08` UTC → PID `2993230`. Controller PID `2638138`, gateway PID
   `2231589`, ARI regulation/restoration/ownership and gateway counters were
   unchanged.
4. **Omarchy operational observation (`10:34:16–10:36:32` UTC, 135.9 s, PID
   `2993230`):** 134 status polls p50 `6.46 ms`/p95 `33.87 ms`/max `60.03 ms`;
   34 history polls p50 `9.09 ms`/p95 `12.46 ms`/max `49.4 ms`; no
   owner/summary/recording errors; `success`/`complete_success` only; snapshot
   age p50 `0.47 s`, max `1.19 s`; sequence `668952→669087`; summary counts
   `{minute: 648836, hour: 10929, day: 525}` with `measurement_rows=660290`
   exact sum, oldest `2026-12-25T00:00:00+00:00`, newest
   `2027-01-01T10:35:00+00:00`; scheduled prunes `10:35:09.61` (removed 60
   old minute rows, metadata decreased correctly) and `10:36:09.63` updated
   prune state without metadata errors. Owner read volume was dominated by
   normal local-browser/Viewer history-series polling; isolated owner probes
   showed bounded per-call reads: 20 status calls = 2,621,871 bytes
   (~131 KiB/call; p50 `3.51 ms`/max `21.55 ms`), 10 history calls =
   5,489,640 bytes (~549 KiB/call; p50 `6.79 ms`/max `8.54 ms`), 10 snapshot
   calls = 431 bytes total. A post-Viewer 71 s sample
   (`10:38:51–10:40:02` UTC) confirmed status p95 `12.2 ms`/max `69.34 ms`,
   history p95 `17.27 ms`/max `25.28 ms`, one scheduled prune completed, no
   errors, and fresh acquisition.
5. **Workstation Viewer:** `./update-sofar-monitor.sh --branch
   feature/history-plot-worker --no-fetch` at `10:37:44` UTC → deployment
   `20270101T103744Z-4e9adfe3e0f1-c40c1d5ce18d-7deb56` (running revision
   `4e9adfe`, previous preserved `4e4606b` deployment
   `20270101T084435Z-4e4606becf26-dd1d4da5046a-847756`, active PID `82573`),
   pre-update pointer backup
   `.ari-sofar-runtime/backups/history-4e9adfe-20270101T103743Z/`.

### Post-deployment read-only acceptance

- Viewer `/api/v1/application`: `running_revision=4e9adfe`, matching
  deployment id, schema `9`, matching database identity, branch
  `feature/history-plot-worker`, `running_dirty=false`, revision source
  `deployment_manifest`; both `active_interfaces`
  (`inverter_home`/`inverter_lab`) `successful_acquisition`.
  `./... lifecycle status --json`: control `active_sessions=[]`,
  `unresolved_restorations=[]`, `live_errors=[]`, `stale_sessions=[]`; both
  latest cycles `communication_outcome=success`,
  `cycle_outcome=complete_success`, `freshness=fresh`, no degraded blocks or
  limitations; no post-deployment Viewer traceback/errors in journal.
- Direct and calculated reconstruction remained functionally equivalent:
  representative ARI exact values (2-minute window) were voltage L1/L2/L3
  `220.1/222.3/230.8 V`, inverter currents `0.99/1.54/1.13 A`, PCC currents
  `10.91/10.38/10.96 A`; inverter apparent L1 `217.899 VA`, calculated PF L1
  `0.04589`, PCC estimated voltage L1 `220.1 V`, PCC apparent L1
  `2401.291 VA`, PV combined `0.0 W`, all with
  `resolution=exact_raw_reconstructed`,
  `history_source=omarchy_raw_reconstruction`, raw block/address/word,
  catalogue/decoder and formula/source provenance. Toshi representative exact
  values were voltage `231.3/233.2/232.6 V`, inverter currents
  `0.66/0.71/0.66 A`, PCC currents `7.54/7.37/7.02 A`, inverter apparent L1
  `152.658 VA`, PCC estimated voltage `231.3 V`, PCC apparent
  `1744.002 VA`, PV combined `0.0 W`. Unsupported direct phase reactive/PF
  registers remained explicit `capability_status=unsupported`; Labor
  inverter calculated PF/non-active/estimated-reactive remained withheld
  (`withheld_samples` matched observations; reason
  `unsupported_source_evidence:inverter_active_power_l1,inverter_reactive_power_l1`)
  rather than fabricated.
- Sixty-minute reconstructed requests on both devices returned
  `window.retention_truncated=true`, explicit `oldest_available_at`/
  `newest_available_at` and `raw_history_seconds=900.0`; summary requests
  returned `resolution=minute`, `history_source=summaries` with bounded
  sample/coverage fields distinct from exact reconstruction.
- Final EMS/gateway invariants: ARI controller still `active_regulation`,
  `write_count_boot=15`, restoration required true/verified false,
  `unresolved_write=null`, active/actual profile `3/0/100/400`, same
  ownership/lease id `5baa3137c88e47fc90f6d9010dc61dd6` and acquired time;
  Toshi still `monitoring`/`restored_and_stopped`, `write_count_boot=14`,
  restoration false/verified true, ownership released, actual Self-use
  `0` / schedule `0/0/0` / timeout `0/0`, desired `3/0/100/400`; gateway
  command-write counters unchanged at `21/21/0` (ARI) and `6/6/0` (Toshi)
  with `0` ownership rejections; controller/gateway PIDs unchanged; all
  local-acquisition config, controller config, desired, authorization,
  original-snapshot and gateway config hashes unchanged (only the expected
  owner unit path changes and live controller execution timestamps/lease
  renewal changed). No production configuration, retention setting, schema or
  physical inverter command was changed.


## 2027-01-01 Viewer-only 06b3c03 deployment

Status: **deployed and operationally verified; no operational regression
detected.** Target commit
`06b3c03919c67a2d7493776f2ccc3a336d8db562` (containing corrective commit
`6022885` and the stale control-test wording correction) was deployed only to
the Workstation Viewer. No omaMac/Toshi local acquisition owner, EMS
controller, gateway, inverter setting, retention setting or production
configuration was restarted or modified.

### Pre-deployment and rollback preservation

- Viewer pre-state: deployment
  `20270101T103744Z-4e9adfe3e0f1-c40c1d5ce18d-7deb56`, running revision
  `4e9adfe`, PID `82573`, schema `9`, matching database identity, both
  interfaces `successful_acquisition`, control `active_sessions=[]`,
  `unresolved_restorations=[]`, `live_errors=[]`, `stale_sessions=[]`.
- Pre-update pointer/unit/release-manifest backup preserved at
  `.ari-sofar-runtime/backups/history-06b3c03-20270101T112029Z/` with
  `SHA256SUMS`. The active pointer now has previous deployment
  `20270101T103744Z-4e9adfe3e0f1-c40c1d5ce18d-7deb56` (`4e9adfe`) preserved as
  the verified Viewer rollback target.
- Remote prestate (read-only): Toshi owner/controller/gateway PIDs
  `94224`/`52618`/`867`, controller `monitoring`/`write_count_boot=14`,
  gateway command counters `6/6/0`; Omarchy/ARI owner/controller/gateway PIDs
  `2993230`/`2638138`/`2231589`, controller `active_regulation`/
  `write_count_boot=15`, ownership held by the same autonomous owner, gateway
  command counters `21/21/0`.

### Controlled deployment sequence (UTC)

1. Viewer-only lifecycle update: `./update-sofar-monitor.sh --branch
   feature/history-plot-worker --no-fetch` at `11:20:30` UTC → deployment
   `20270101T112030Z-06b3c03919c6-9d2194ae3ac3-a66de1`, running revision
   `06b3c03`, new PID `106179`, dependencies unchanged; previous preserved
   `20270101T103744Z-4e9adfe3e0f1-c40c1d5ce18d-7deb56`. Only
   `ari-sofar-monitor.service` was stopped/started.
2. Live identity verified through `/api/v1/application`:
   `running_revision=06b3c03919c67a2d7493776f2ccc3a336d8db562`,
   `running_dirty=false`, matching deployment id, schema `9`, unchanged
   database identity, both interfaces `successful_acquisition`; lifecycle
   control empty; post-deployment journal shows normal service start and both
   acquisition workers running with no errors/tracebacks.

### Read-only operational acceptance

- **History rendering and inspection:** headless Playwright against the live
  Viewer rendered History for both ARI and Labor. ARI `P(t)` default plot and
  reconstructed `U(t)`/`ac_voltage_l1` (119 circles) and Labor `U(t)`/
  `ac_voltage_l1` (119 circles) rendered with no page errors; chart scale
  showed `exact raw reconstructed samples (from retained blocks)`. Clicking
  reconstructed voltage samples opened the inspector with `Exact raw
  reconstruction on Viewer from retained Omarchy block`, raw block observation
  ID, register `0x48D`, original words, catalogue `sofar_hyd_g3_v06@0.6.0`,
  decoder `ari-sofar-decoder/0.1.1`, precise recorded/request/response
  timestamps and capability/outcome evidence (ARI representative sample
  `221.7 V`, Labor `231.3 V`).
- **Incremental requests:** live History refresh emitted bounded
  `/api/v1/devices/{id}/history/series?...&after=<cursor>&limit=5000` requests
  for both devices (8 incremental requests captured in the run, all HTTP 200,
  zero History error responses). State timestamps advanced for ARI
  (`11:23:18.395→11:23:23.384` UTC) and Labor
  (`11:23:24.302→11:23:29.302` UTC) with no `historyErrors`, preserving session
  IDs (`inverter_home` `6b6bcfd...`, `inverter_lab` `8bb8281...`). Direct
  Viewer API probes additionally confirmed initial/incremental series for
  decoded `inverter_active_power_l1` and reconstructed `ac_voltage_l1` on both
  devices returned IDs strictly after the requested cursor
  (ARI decoded `93884/93916/93947 → 93979/94011/94043`, reconstructed
  `6421/6423/6425 → 6428/6430/6432`; Labor decoded
  `104454/104493/104526 → 104557/104590/104631`, reconstructed
  `7994/7996/7999 → 8001/8004/8006`), preserving resolution/source/session,
  exact timestamps and catalogue/decoder provenance. All observed browser
  requests used `GET`; no mutating request was issued.
- **Measurement provenance and functional reconstruction:** read-only API
  probe confirmed 22/22 direct channels and 28/28 calculated channels on ARI,
  22/22 direct and 19 calculated on Labor with its 9 phase-active-power-
  dependent calculated channels explicitly withheld (unsupported source
  evidence, never fabricated). Sixty-minute reconstructed requests for both
  devices returned `resolution=exact_raw_reconstructed`,
  `history_source=omarchy_raw_reconstruction`, `window.retention_truncated=true`,
  `raw_history_seconds=900.0`, exact raw block/address/word, catalogue/decoder
  identity and calculated formula/source provenance (ARI representative
  `ac_voltage_l1=221.2 V`, `raw_block_id=6393`, `raw_word=2212`; calculated
  apparent L1 `218.592 VA`, formula `S = U_RMS × I_RMS`; Labor
  `ac_voltage_l1=231.4 V`, `raw_block_id=7967`, `raw_word=2314`; apparent L1
  `143.468 VA`). Summary 60-minute requests returned 59 minute rows with
  summary resolution/source distinction intact.
- **Acquisition freshness:** both Viewer device snapshots were `fresh`,
  `degraded=false`, `limitations=[]`, `degraded_blocks=[]`,
  `communication_outcome=success`, `cycle_outcome=complete_success`,
  `last_error=null`; acquisition `actual=online`, error null. Over a 2.5 s
  wait sequences advanced ARI `671767→671770` (snapshot age `0.17 s`) and
  Labor `424595→424597` (age `1.045 s`).
- **Remote invariants:** post-deployment read-only captures confirmed all
  remote service PIDs unchanged (Toshi `94224`/`52618`/`867`; Omarchy
  `2993230`/`2638138`/`2231589`), controller execution semantic fields
  unchanged (ARI `active_regulation`, restoration required true/verified
  false, profile `3/0/100/400`, same ownership/lease ID; Toshi
  `monitoring`/restored, restoration false/verified true, Self-use settings
  unchanged), config/desired/original-snapshot/authorization hashes unchanged
  on Toshi and unchanged except live controller timestamp/lease renewal in
  `execution.json` on Omarchy, gateway command-write counters unchanged
  (`21/21/0` ARI, `6/6/0` Toshi) with zero ownership rejections, and both
  local owners continued acquiring successfully (`sequence` advanced).
- **Pre-existing observation (not a deployment regression):** opening the
  live browser History panel auto-selects the newest local-owner sample and
  attempts the existing legacy `/samples/` and `/cycles/` inspection lookup,
  producing handled 404 console resources; no page error, no History request
  failure, and reconstructed/local sample inspection works through the shared
  path. The same source-selection path is unchanged from `4e9adfe`.

## 2027-01-01 compact 60-minute History 5e4c7f1 deployment and controller recovery

Status: **deployed and operationally verified with natural 60-minute
acceptance; no deployment regression detected, with one controller fault
recovered by an approved operator action.** Target commit
`5e4c7f1802cdc5fd0abfa28f4bee316cb92e3326` was deployed in the required order
to both local acquisition owners and then the Workstation Viewer. No EMS
controller, gateway, inverter setting, supervisor/control policy, retention
setting or permanent full-resolution recording configuration was changed.

### Pre-deployment and rollback preservation

- Shared release archive `ari-sofar-5e4c7f1.tar.gz` SHA-256
  `d2c2d36c5f228d23d2e04447ebda247ba0c43dc0e238c5ca7e74fbe730101e0c`;
  extracted per-host snapshots `/home/rene/Projects/ari-sofar-local-acquisition-5e4c7f1`
  with per-revision venvs `/home/rene/.local/venvs/ari-sofar-local-acquisition-5e4c7f1`.
- Unit/config/state backups preserved per host:
  `/home/rene/.config/ari-sofar-deployment-backups/history-5e4c7f1-20270101T133032Z`
  (Toshiba/Labor) and
  `/home/rene/.config/ari-sofar-deployment-backups/history-5e4c7f1-20270101T133209Z`
  (Omarchy/home). Previous `4e9adfe` owner snapshots/venvs remain preserved
  inactive; controller/gateway PIDs and configs were unchanged.
- Viewer pre-state deployment
  `20270101T112030Z-06b3c03919c6-9d2194ae3ac3-a66de1` (`06b3c03`) preserved as
  previous pointer; pre-update backup
  `.ari-sofar-runtime/backups/history-5e4c7f1-20270101T133528Z/`.

### Controlled deployment sequence (UTC)

1. **Toshiba/Labor local acquisition owner:** archive staged and verified,
   unit updated only to `ExecStartPre`/`ExecStart` under the `5e4c7f1`
   snapshot/venv, controlled owner-only restart at `13:30:38` UTC → PID
   `94224→102094`; controller PID `52618` and gateway PID `867` unchanged;
   post-deploy acquisition fresh/success.
2. **Omarchy/home local acquisition owner:** same verified archive/venv
   layout, controlled owner-only restart at `13:32:14` UTC → PID
   `2993230→3053679`; controller PID `2638138` and gateway PID `2231589`
   unchanged; post-deploy acquisition fresh/success and config/controller/
   gateway/authorization/original hashes unchanged.
3. **Workstation Viewer:** `./update-sofar-monitor.sh --branch
   feature/history-plot-worker --no-fetch` at `13:35:31` UTC → deployment
   `20270101T133532Z-5e4c7f1802cd-5b79fa8fefb8-f9cd77`, running revision
   `5e4c7f1802cdc5fd0abfa28f4bee316cb92e3326`, branch
   `feature/history-plot-worker`, dirty `false`, schema `9`, database identity
   `edd1edfc9aefe168683137bcd9d85e20dbea8893c26a865f1bdd7fbffb9c5d58`, PID
   `151452`; previous `06b3c03` deployment preserved.

### Controller fault during owner restart and approved recovery

The owner restart at `13:32:14` UTC briefly refused the local owner snapshot
and ownership API. The deployed `058fa80` ARI controller recorded
`communication_lost` at `13:32:15.005628` UTC (`snapshot_unavailable`,
`RemoteDisconnected`), then `autonomous_ownership_release_failed` at
`13:32:16.035096` UTC (`ConnectionRefusedError`) and
`autonomous_ownership_renewal_failed` at `13:32:16.040694` UTC, entering
terminal `fault` with reason `communication_recovery_ownership_renewal_failed`
and last blocker `snapshot_unavailable`. Read-only investigation confirmed the
inverter settings remained safe and unchanged (mode `3` Passive, schedule
`Gdes 0 / Blo 100 / Bup 400`, timeout/action `0/0`, operating state `2`),
original snapshot digest
`a38a081f7dbfac6bc043d41a30da5634c925c3b33392e274332b380fc6f679ed` unchanged,
restoration obligation required true/verified false, gateway counters
`21/21/0`, `write_count_boot=15`, and no physical transmission.

The root cause was the deployed controller treating every non-conflict
ownership renewal transport exception during communication recovery as a
terminal fault instead of bounded degradation. After explicit approval of
Option A, exactly one Start EMS action was executed through the guarded Viewer
proxy `POST /api/v1/ems-controller/actions/start?device_id=inverter_home`
(HTTP 200 at `13:44:31` UTC). Post-check at `13:45:02` UTC confirmed
`active_regulation`, reason `active_fixed_passive_verified_unchanged`,
supervision fresh/healthy with no blockers, autonomous owner
`ems-autonomous:inverter_home:79` with active local lease `93d87317-...` and
gateway lease `e3206f3b...`, original digest unchanged, restoration required
true/verified false, actual settings unchanged, gateway counters still
`21/21/0`, `write_count_boot=15`, `physical_transmission=false`; no command
retry, restart or Labor change occurred. The controller/supervision correction
`ce30a46` is implemented, focused-tested and pushed on the branch but **not
deployed**; see
[autonomous EMS controller §19](autonomous-ems-controller.md#19-bounded-recovery-from-temporary-ownership-api-transport-outages).

### Post-deployment checks before full 60-minute accumulation

- `/api/v1/application` identity matched deployment/revision, dirty `false`,
  schema `9` and database identity; both latest acquisition cycles were fresh
  `success`/`complete_success`.
- Live History on both devices showed mixed per-series resolution labels
  (`raw_ram` for L1/L2/L3 and minute summary for Total, with
  `data-resolution`/`data-resolution-kind` legend attributes); clicking a
  local-owner sample inspected it from the shared local-acquisition RAM ring
  with zero legacy `/samples/`/`/cycles/` requests and no console/page errors;
  incremental `after` requests worked. Saved evidence:
  `/tmp/opencode/accept_ui_5e4c7f1.json` and
  `/tmp/opencode/accept_owner_inspection_5e4c7f1.json`.

### Natural 60-minute full-window acceptance

Buffers were allowed to accumulate naturally for a full rolling hour after
deployment; no synthetic data was inserted, upsampled or backfilled. Both
owners' `/v1/history/blocks` reported `raw_history_seconds=3600.0`,
`decoded_history_seconds=900.0`, `maximum_raw_cycles=3660`,
`retention_truncated=false` and `older_than_retained_raw_blocks=false` once the
post-deployment startup boundary aged out of the window. Observed natural
~1 Hz cadence retained **3,589** observations on ARI (oldest
`13:33:50.548`→newest `14:33:49.940`, ~3,599.4 s) and **3,585** on Labor
(`13:33:50.820`→`14:33:50.473`, ~3,599.7 s); the ~11 s/hour reduction from
nominal 3,600 is existing cycle overhead/jitter, not fabricated or hidden.

- **Labor-first UI full 60-minute load on the cold Viewer cache:** after page
  initial load (`1,150.7 ms`), Labor History was selected first with window
  `3600`, group `ac`, location `inverter`, field `P`. It loaded in
  **`1,962.1 ms`** with 4 bounded History series GETs (all HTTP 200; no
  History error responses), rendering one dense canvas with **14,336 samples**:
  `inverter_active_power_l1/l2/l3/total` each **3,584** samples,
  `exact_raw_reconstructed` / `omarchy_raw_reconstruction`. Labor L1/L2/L3
  retained the existing diagnostic-source dagger for mask-unsupported phase P
  while Total had no dagger; values and provenance were shown without
  fabrication. ARI followed in **`2,098.3 ms`** with 4 GETs and **14,352
  samples** (`l1/l2/l3/total` each **3,588** samples, same exact raw
  reconstruction/source). Both had `historyErrors=[]`, page/console errors `[]`,
  no `/samples/` or `/cycles/` legacy requests, only GET methods, and bounded
  resources (Labor JS heap 20.43 MB/DOM 5,612 nodes; ARI 19.33 MB/DOM 6,473
  nodes). Saved evidence: `/tmp/opencode/final_ui_load_5e4c7f1.json`.
- **Read-only Viewer API completeness/provenance probe:** on a stable
  full-retained inset window (`13:37:18.548`→`14:37:10.548` UTC, 3,592 s so
  sequential requests did not cross the moving 60-minute ring boundary), all
  28 channels across inverter active power L1/L2/L3/Total, PCC active power
  L1/L2/L3/Total, PV (`pv1_power`, `pv2_power`, `pv_interface_combined_power`)
  and AC voltage L1/L2/L3 returned HTTP 200 with **0 failures**. ARI had
  3,580–3,581 observations per channel and coverage `3,590.4–3,591.5 s`;
  Labor 3,575–3,576 observations and coverage `3,590.7 s` (almost all non-null;
  Labor phase-P active power retains its existing mask-unsupported diagnostic
  capability annotation while still carrying non-null reconstructed values).
  Every channel reported `resolution=exact_raw_reconstructed`,
  `history_source=omarchy_raw_reconstruction`, `exact_samples=true`,
  `raw_history_seconds=3600.0`, `retention_truncated=false`. Group totals:
  ARI active power 689.67 ms/15.57 MB/14,321 samples, PCC 651.75 ms/15.43
  MB/14,324, PV 725.91 ms/21.50 MB/10,743, voltage 368.09 ms/11.57 MB/10,743;
  Labor active 514.39 ms/17.07 MB/14,304, PCC 434.37 ms/15.24 MB/14,304,
  PV 712.95 ms/21.46 MB/10,725, voltage 333.11 ms/11.55 MB/10,728. Saved
  evidence: `/tmp/opencode/final_api_probe_5e4c7f1.json`.
- **Post-acceptance read-only owner/controller/gateway capture and 70 s
  observation:** all production PIDs remained unchanged (Toshi owner
  `102094`, controller `52618`, gateway `867`; Omarchy owner `3053679`,
  controller `2638138`, gateway `2231589`), both owners kept
  `communication_outcome=success` / `cycle_outcome=complete_success` with no
  errors and summary availability true, and both `5e4c7f1` owner processes
  remained active. Toshi observation: 70 status polls p50 `7.49 ms`/p95
  `9.80 ms`/max `29.11 ms`, 18 history polls p50 `14.06 ms`/p95 `16.58 ms`/max
  `16.72 ms`, no slow events/errors, sequence `436200→436269`, scheduled prune
  observed at `14:36:46` UTC. Omarchy observation: 69 status polls p50 `6.4
  ms`/p95 `20.28 ms`/max `89.15 ms`, 18 history polls p50 `9.44 ms`/p95
  `24.70 ms`/max `169.20 ms` (occasional bounded spikes; all HTTP 200 and no
  outcome/error changes), sequence `683401→683470`, scheduled prune at
  `14:36:22` UTC; no acquisition failures or summary errors.
- **Remote state invariants:** final read-only capture matched pre-deployment
  hashes for local-acquisition config, controller config, autonomous
  authorization, gateway config and original-restoration snapshot on both
  hosts; gateway command-write counters remained `21/21/0` (ARI) and `6/6/0`
  (Toshi) with zero ownership rejections; ARI controller stayed
  `active_regulation`/`active_fixed_passive_verified_unchanged`,
  `restoration_required=true`, `restoration_verified=false`,
  `write_count_boot=15`, active profile `3/0/100/400`, original digest
  `a38a081...` unchanged and owner `ems-autonomous:inverter_home:79` with
  gateway lease `e3206f3b...`; Toshi controller stayed
  `monitoring`/`restored_and_stopped`, `restoration_required=false`,
  `restoration_verified=true`, `write_count_boot=14`, Self-use `0/0/0/0/0/0`.
  Omarchy `execution.json` changed only as expected for live lease-renewal/
  timestamp fields; no profile, authorization, original snapshot, desired or
  gateway rule changed. Saved evidence:
  `/tmp/opencode/final_owner_{toshi,omarchy}_{capture,observe}.json`. No
  physical command, restoration, controller/gateway restart or synthetic
  prolonged test was performed during acceptance.

## 2027-01-01 Toshi and Omarchy EMS controller 7d454ed deployment

Status: **Toshiba/Labor and Omarchy/ARI EMS controllers `7d454ed` deployed and
operationally verified; `058fa80` preserved as the controller rollback target
for both hosts.** No physical write, profile reset, acquisition interruption,
outage-recovery demonstration, gateway restart or owner restart was performed
by either deployment. The Omarchy maintenance procedure was documented and
explicitly approved before execution; the observed pre-maintenance operator
Stop & Restore (external to this task) remained intact and was not repeated or
modified.

### Pre-deployment and rollback preservation

- Release archive `ari-sofar-7d454ed.tar.gz` SHA-256
  `083d04f2e1d4aa8b5c5b4dfd17010dcd32b2af696fffe232e5c6d6a64870c886`
  from commit `7d454edb786af5e074454f9841100c998c7f72bc`; isolated snapshot
  `/home/rene/Projects/ari-sofar-ems-controller-7d454ed` and per-revision venv
  `/home/rene/.local/venvs/ari-sofar-ems-7d454ed` staged and `--check`
  validated before unit switch. Staged runtime `execution.py` SHA-256 matched
  the committed file (`82f8b2ca...`).
- Unit/config/state-hash backup preserved at
  `/home/rene/.config/ari-sofar-deployment-backups/ems-controller-7d454ed-20270101T154732Z/`
  with `units/ari-sofar-ems-controller.service` and `SHA256SUMS`; current unit
  saved as `ari-sofar-ems-controller.service.bak-pre-7d454ed` pointing to
  `058fa80`. Rollback target `058fa80` snapshot/venv
  (`/home/rene/Projects/ari-sofar-ems-controller-058fa80` +
  `/home/rene/.local/venvs/ari-sofar-ems-058fa80`) and `11fb23c` artifacts
  remained untouched; old `058fa80` `--check` passed.
- Pre-deployment Toshi controller was `058fa80`, PID `52618`, state
  `monitoring` (`restored_and_stopped`), `restoration_required=false`,
  `restoration_verified=true`, ownership released, actual Settings Self-use
  mode `0` / schedule `0/0/0` / timeout `0/0`, `write_count_boot=14`, gateway
  counters `6/6/0`, owner PID `102094` fresh (`success`/`complete_success`).

### Controlled deployment sequence (UTC)

1. Verified staged snapshot/venv package path and new controller markers,
   then updated only `WorkingDirectory`, `ExecStartPre` and `ExecStart` in
   `ari-sofar-ems-controller.service` from `058fa80` to `7d454ed` paths;
   `systemctl --user daemon-reload`.
2. Restarted only `ari-sofar-ems-controller.service` at `15:47:49` UTC →
   PID `52618→108214`; owner PID `102094` and gateway PID `867` unchanged.
   Journal showed normal `controller_started`, config validation and
   `ari-sofar-ems-controller 0.11.0 shadow active: device=inverter_lab
   profile=fixed_passive poll=10s physical_write_capability=false`.

### Post-deployment verification

- **Controller/process:** unit active pointing to
  `/home/rene/Projects/ari-sofar-ems-controller-7d454ed` and
  `/home/rene/.local/venvs/ari-sofar-ems-7d454ed/bin/python`, PID `108214`,
  version `0.11.0`, no restarts.
- **State/settings:** `monitoring` (`restored_and_stopped`),
  `active_regulation=false`, `unresolved_write=null`, desired Fixed Passive
  unchanged (`3/0/100/400`), actual Self-use settings unchanged mode `0` /
  `Gdes 0 / Blo 0 / Bup 0` / timeout `0/0`; original snapshot present, digest
  `dcacb42f...` and file hash unchanged; restoration_required=false and
  restoration_verified=true preserved.
- **Ownership/authorization/write counters:** controller ownership held false,
  gateway command lease null; owner local-acquisition lease active
  (`toshi-local-acquisition`, fresh `renewed_at`); authorization valid
  (`permanent_autonomous`, SHA-256 `e51f42...`); `write_count_boot=14`;
  gateway command-write counters unchanged `6/6/0`; config/original-snapshot/
  authorization hashes unchanged. `execution.json` changed only at restart
  stop-close metadata (`updated_at`); all semantic state fields unchanged.
- **Acquisition freshness:** owner `/v1/status` sequence advanced
  `440515→440518` over a 2.5 s read-only check, both `success` /
  `complete_success`, last error null; snapshot `generated_at` age `0.22 s`,
  `paused_for_ownership=false`.
- **Persisted ownership-continuity anchor:** while monitoring with no active
  controller lease/supervision, no active continuity anchor is expected.
  `execution.json` retains the existing schema-v2 state (no stale
  `verified_ownership_continuity`/`local_ownership_lease` anchor; new-code
  defaults are null on load because no active supervision has run after
  deployment). No active anchor was fabricated.
- **Rollback capability:** `.bak-pre-7d454ed` points to the preserved
  `058fa80` snapshot/venv; rollback `058fa80` `--check` passed; active
  `7d454ed` `--check` passed; `11fb23c` and `.bak-pre-058fa80` remain
  preserved. Unit hashes: active `7d454ed` unit
  `2befaf5a...`, `.bak-pre-7d454ed` `f1bf7e35...`, `.bak-pre-058fa80`
  `5e3dac1f...`.

### Omarchy/ARI maintenance procedure (approved and executed)

Observed read-only ARI state before maintenance: controller PID `2638138` on
`058fa80`, state `monitoring` (`restored_and_stopped`), ownership held false
and gateway lease null; actual settings mode `3` Passive / schedule
`Gdes 0 / Blo 0 / Bup 0` / timeout `0/0`; original snapshot digest
`a38a081f7dbfac6bc043d41a30da5634c925c3b33392e274332b380fc6f679ed` and file
hash preserved; restoration_required=false / restoration_verified=true;
authorization valid (`9b8de71b...`); `write_count_boot=16`; gateway counters
`22/22/0`; owner PID `3053679`, gateway PID `2231589`. The controller event
journal records an externally observed operator Stop & Restore at
`15:46:29–34` UTC immediately before this maintenance capture (not executed
by this task): one physical schedule write (`0x1187`) was acknowledged and
verified, `0x1187` now reads `0/0/0`, original mode `3` unchanged, and
restoration_verified=true. No physical write or profile reset will be
performed by the maintenance itself.

ARI maintenance procedure (documented and explicitly approved before execution):

1. **Pre-checks (read-only):** confirm Toshi `7d454ed` healthy above; ARI
   controller `monitoring`/`restored_and_stopped` (or if state changed, abort
   and re-plan), no active regulation/ownership, no manual session, no
   unresolved/inflight write, no `restoration_failed`; record actual settings,
   authorization status/hash, original snapshot digest/file hash, restoration
   flags, `write_count_boot`, gateway counters (`22/22/0`), owner/gateway/
   controller PIDs, config/desired/original hashes and owner acquisition
   freshness.
2. **Stage only:** build/extract `7d454ed` isolated snapshot/venv on Omarchy,
   validate `--check` and source hash, and back up the current `058fa80` unit
   as `.bak-pre-7d454ed` plus a deployment-backup directory with unit and
   hashes; leave `058fa80` snapshot/venv and `11fb23c` preserved unchanged.
3. **Code-only switch:** change only the Omarchy
   `ari-sofar-ems-controller.service` `WorkingDirectory`/`ExecStartPre`/
   `ExecStart` paths to `7d454ed`; `daemon-reload`; restart only the EMS
   controller service. Do not call Start EMS, Pause, Stop & Restore, manual
   handover, Viewer control action, gateway action or physical command; do not
   reset or rewrite desired/active profile, original snapshot, authorization
   or ownership leases.
4. **Post-checks:** verify new PID/unit/version and state remains
   `monitoring` (`restored_and_stopped`) with actual inverter settings
   unchanged, original snapshot file hash and digest unchanged, restoration
   flags preserved, authorization hash unchanged, write counters unchanged
   (`write_count_boot=16`, gateway `22/22/0`), controller ownership released,
   owner/gateway PIDs unchanged, owner acquisition fresh/success, and
   persisted ownership-continuity anchor remains null/absent while monitoring
   (no stale anchor). Verify rollback `058fa80` `--check` still passes.
5. **Rollback:** restore the Omarchy controller unit from
   `.bak-pre-7d454ed` (or backup dir copy), `daemon-reload`, restart only the
   EMS controller service, and re-verify state/settings/snapshot hashes; no
   physical write or restoration action.

**Approval and execution outcome:** the operator approved this procedure
before any Omarchy change. The `7d454ed` snapshot/venv was staged and
`--check`/source-hash validated (`82f8b2ca...`), the current `058fa80` unit was
backed up as `.bak-pre-7d454ed` plus
`/home/rene/.config/ari-sofar-deployment-backups/ems-controller-7d454ed-20270101T154930Z/`,
and only `WorkingDirectory`/`ExecStartPre`/`ExecStart` were switched;
`daemon-reload` and controller-only restart at `15:49:39` UTC changed PID
`2638138→3118849` while owner PID `3053679` and gateway PID `2231589`
remained unchanged. Journal recorded normal controller stop/start at
`15:49:38/39` with no physical-transmission/write events.

Post-maintenance verification: state `monitoring`
(`restored_and_stopped`), `active_regulation=false`, ownership held false and
gateway lease null; actual inverter settings remained mode `3` / schedule
`0/0/0` / timeout `0/0`; original snapshot present with unchanged digest
`a38a081...` and file hash `c39d06...`; config/original-snapshot/authorization
hashes unchanged (`90f12711...`/`c39d06...`/`13ed712e...`); authorization valid
(`permanent_autonomous`, hash `9b8de71b...`); `write_count_boot=16` and
gateway counters unchanged `22/22/0` with zero command ownership rejections;
owner acquisition fresh (`sequence 687941→687943`, snapshot age `~0.28 s`,
`success`/`complete_success`) and local owner lease active; `execution.json`
retains no stale `verified_ownership_continuity`/`local_ownership_lease`
anchor (null/absent because monitoring/no active supervision after upgrade),
and its file was last updated by the stopping old controller at `15:49:38`
without semantic state changes. Rollback `058fa80` and active `7d454ed`
`--check` both passed; unit hashes active `b01d99ae...`, `.bak-pre-7d454ed`
`9397a5b4...`, `.bak-pre-058fa80` `a171eab4...`; all `7d454ed`/`058fa80`/
`11fb23c` snapshots and venvs remain present.

## 2027-01-01 Omarchy EMS controller 7ca3488 Stage 1 Emonio read-only measurement deployment

Status: **deployed and operationally verified on Omarchy/ARI only; `7d454ed`
preserved as the controller rollback target.** Stage 1 adds optional read-only
Emonio P3 measurement acquisition; no closed-loop regulation, battery control,
inverter write, manual takeover, restoration action, gateway/local-owner
restart, Emonio Viewer modification or Toshi/Labor change was performed.

### Pre-deployment verification and rollback preservation

- Branch `feature/emonio-readonly-measurement`, commit
  `7ca3488ee3c0f773e2b1ec0c7557b37569fbe4b1` (includes `7d454ed` as ancestor);
  release archive `ari-sofar-7ca3488.tar.gz` SHA-256
  `de9799e2247f9758374429e38be5dee7973d3a86121f83dc91ac846e5ff481a5`.
  Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-7ca3488` and
  per-revision venv `/home/rene/.local/venvs/ari-sofar-ems-7ca3488` staged with
  copied package source matching the snapshot exactly; staged `emonio.py`
  SHA-256 `9f1ca2e7...`, `config.py` `0a9f48e8...`, `execution.py`
  `82f8b2ca...` matching `7d454ed` for preserved reliability logic.
  `--check` valid with the original config and with the extended config.
- Assigned Emonio P3 released by the Workstation Emonio Viewer
  (`acquisition_state=DISCONNECTED`, `state=STALE`, no TCP:502 connection from
  Workstation or Omarchy to the endpoint); firmware reported
  `3.0.80-release`, register map `P3-3.0.79-verified`, endpoint resolved
  uniquely via local mDNS on Omarchy before enabling. Exact private device
  identity/address and raw live sample remain outside Git in the owner-only
  deployment backup.
- Backup directory
  `/home/rene/.config/ari-sofar-deployment-backups/emonio-stage1-7ca3488-20270101T215313Z/`
  preserved owner-only containing original unit/config copies, `SHA256SUMS`,
  `pre-restart.json`, `post-restart.json`, `post-restart-wait.json` and private
  `first-live-measurement.json`; current unit/config also preserved as
  `.bak-pre-7ca3488` pointing to `7d454ed`. Original controller config SHA-256
  `90f12711286eb83ef43e0dd4f2cbd466ec6682cf60eebec96ab5a6096edcdea7`;
  extended config SHA-256 `a2e312134487f7f455837ecf4b67676e5db08d03dfe69dd6677e1996228d3262`.
  `7d454ed` snapshot/venv and earlier rollback artifacts were not modified.

### Configuration added (sanitized)

Existing `controller.toml` only; no new config file:

- `[measurement.emonio] enabled=true`; assigned Emonio identity/address
  (private values omitted from Git), `port=502`, `unit_id=1`,
  `poll_interval_s=2.0`, `timeout_s=1.0`, `max_age_s=6.0`,
  `reconnect_backoff_s=[1.0,2.0,5.0,10.0,30.0]`,
  `register_map="P3-3.0.79-verified"`, `firmware_version="3.0.80-release"`,
  `measurement_point="heat_pump_feeder_branch_b"`,
  `phase_mapping="A=L1,B=L2,C=L3"`, `sign_convention="meter_native"`.
  `phase_mapping`/boundary remain operator-declared provenance pending electrical
  validation; no sign inversion/correction is applied.
- `profile="fixed_passive"`, `[desired]`, `[execution]`, authorization,
  gateway/snapshot/API settings and all other config fields unchanged.

### Controlled deployment sequence (UTC)

1. Pre-check confirmed ARI controller healthy: `overall_status=matches`,
   `state=active_regulation`, `active_profile=3/0/100/400` timeout `0/0`,
   `regulation_confirmed=true`, ownership held, supervision healthy,
   `restoration_required=true`, `restoration_verified=false`,
   `unresolved_write=null`, `write_count_boot=17`; gateway counters
   `23/23/0`, owner fresh, PIDs controller `3118849`, gateway `2231589`,
   owner `3053679`.
2. Backed up unit/config/hashes, appended the validated measurement table, and
   switched only `WorkingDirectory`/`ExecStartPre`/`ExecStart` in
   `ari-sofar-ems-controller.service` from `7d454ed` to `7ca3488`; only
   `ari-sofar-ems-controller.service` was restarted (PID `3118849→3247163`,
   owner/gateway PIDs unchanged) at `21:53:41` UTC.

### Post-deployment operational verification

- **Controller/health:** unit active on `7ca3488`, version `0.11.0`, no restart
  loop (`NRestarts=0`), `overall_status=matches`, blockers `[]` (unchanged
  fault-word partial-mask limitation only); state `active_regulation`
  (`recovered_fixed_passive_verified` then
  `active_fixed_passive_verified_unchanged`), active/desired Fixed Passive
  unchanged `3/0/100/400` timeout `0/0`, supervision fresh/healthy, ownership
  held by `ems-autonomous:inverter_home:82` with new gateway lease
  `6be241fa...`; restoration obligation preserved
  (`restoration_required=true`, `restoration_verified=false`,
  `unresolved_write=null`, `recovery_required=false`,
  `restoration_failed=false`); original snapshot digest `f5de5213...` and file
  hash `2f96639b...` unchanged; authorization hash `13ed712e...` and desired
  hash `2b5e079d...` unchanged; `write_count_boot=17` and
  `restart_recovery_writes=6` unchanged.
- **Existing services/writes:** gateway PID `2231589` and local-acquisition
  owner PID `3053679` unchanged with no restarts; gateway command-write
  counters unchanged `23/23/0` (`command_write_failed=0`, ownership rejections
  `0`); no physical-transmission/write events; owner acquisition fresh
  (`communication_outcome=success`, `cycle_outcome=complete_success`, sequence
  advanced `709439→709613+`, no degraded blocks/limitations,
  `paused_for_ownership=false`). Event journal shows only controller
  stop/start, restart normalization, ownership release/reacquire, autonomous
  recovery verification and Emonio start/online transitions (no failures).
- **Live Emonio measurement:** authenticated `GET /v1/measurements/emonio`
  returned contract `ari_sofar_emonio_measurement_v1`, state `ONLINE`,
  `fresh=true`, `stale=false`, quality `VALID`, warnings `[]`, cycle IDs
  advancing at ~2 s cadence (25/25 valid cycles, 1 connection, 0 failures/
  timeouts/protocol/decode/Modbus errors). Representative live cycle
  (`2027-01-01T21:54:35.853368+00:00`, sample age `0.936 s`): total
  `P=+6097.26 W`, `Q=-150.87 var`; phase P A/B/C
  `+1880.77/+2177.79/+2038.71 W`; phase Q A/B/C
  `+29.63/-56.91/-123.59 var`; signed values and meter-native signs preserved,
  phase sums matched total within measurement precision. Each phase and TOTAL
  block carried 16 raw words plus per-block/accepted timestamps and identity
  (`measurement_point=heat_pump_feeder_branch_b`, register map
  `P3-3.0.79-verified`, CDAB, `firmware_version=3.0.80-release`).
- **Resource usage (10 s steady sample):** controller PID `3247163` RSS
  `41,384 kB` (HWM `41,516 kB`), 3 threads (previous 2 + one Emonio worker),
  steady CPU `2.4%` of one core including normal controller work; gateway RSS
  `49,988 kB`/4 threads and owner RSS `170,508 kB`/11 threads essentially
  unchanged. Measurement worker used one persistent connection with no
  reconnect/failure events.
- **Limitations retained:** measurement is read-only and not used for
  regulation; no closed-loop/battery control, no Viewer UI/frontend change, no
  Toshi/Labor controller change, and physical phase/sign/CT/boundary
  validation against the heat-pump feeder remains Stage 2 work.

### Rollback procedure (documented, not executed)

1. Restore **both** the previous unit and previous controller configuration,
   because `7d454ed` does not recognize `[measurement.emonio]`:
   copy `ari-sofar-ems-controller.service.bak-pre-7ca3488` to
   `/home/rene/.config/systemd/user/ari-sofar-ems-controller.service` and
   `controller.toml.bak-pre-7ca3488` (or the copies in
   `/home/rene/.config/ari-sofar-deployment-backups/emonio-stage1-7ca3488-20270101T215313Z/`)
   to `/home/rene/.config/ari-sofar-ems-controller/controller.toml`; verify
   owner-only modes and original config hash `90f12711...`.
2. `systemctl --user daemon-reload`, then restart **only**
   `ari-sofar-ems-controller.service`; do not restart gateway/local owner and
   do not call Start/Pause/Stop & Restore/manual control or any physical
   command.
3. Verify unit/executable back on `7d454ed`, no Emonio measurement endpoint
   (`404`), no Modbus:502 connection from Omarchy to the Emonio, controller
   health/restoration/authorization hashes and Fixed Passive/ownership state
   preserved, gateway counters unchanged, owner acquisition fresh. If the
   assigned meter is to return to the Workstation Emonio Viewer, restore that
   owner only after confirming the controller no longer polls it. The staged
   `7ca3488` snapshot/venv and backup remain available for rollforward; no
   state/inverter restoration action is part of this measurement rollback.

## 2027-01-01 Viewer-only 976dbb5 External measurements panel deployment

Status: **deployed and operationally verified on the Workstation Viewer only;
`b1cb789` preserved as the Viewer rollback target.** This adds the read-only
**External measurements** panel consuming the existing authenticated Viewer
proxy `GET /api/v1/ems-controller/measurements/emonio` from the autonomous
controller's Stage 1 `ari_sofar_emonio_measurement_v1` snapshot. No controller,
EMS regulation, gateway, local acquisition owner, Emonio Viewer, Toshi/Labor
service, database/acquisition process, inverter setting or physical write was
changed or restarted; the Viewer never communicates with Emonio directly.

### Implementation and focused verification

- Branch `feature/external-emonio-viewer` based on Stage 1 commit `9332070`;
  implementation commit `976dbb5e0d8921ee825cf6f25885a826a5d7fc96` clean and
  pushed to `origin/feature/external-emonio-viewer`. Changes are limited to
  `src/ari_sofar/web/frontend/js/{external-measurements.js,api.js,workspace.js,app.js}`,
  `src/ari_sofar/web/frontend/css/{measurements.css,layout.css}`,
  `src/ari_sofar/web/ems_controller.py` (404→explicit `not_supported` wrapper),
  focused tests `tests/test_external_emonio_viewer.py`, and docs.
- Focused checks passed: `test_external_emonio_viewer.py` (`4 passed`);
  combined new/focus browser checks (`36 passed, 1 skipped`); affected
  workspace/interface/visual-token/performance/color/load-monitor browser
  suites (`26 passed`); affected proxy/web/frontend/independence suites
  (`52 passed, 1 deselected` inherited baseline literal assertion documented
  in [emonio-measurement-integration](emonio-measurement-integration.md));
  lifecycle/installation (`29 passed`); `scripts/verify_docs.py` (195 files,
  1094 links) and `git diff --check` passed; changed Python compiled and JS
  syntax checked.

### Controlled Viewer-only deployment

1. Captured pre-deployment state: Viewer was `b1cb789fc62f97d85c431179d7922d6127692c22`
   deployment `20270101T200134Z-b1cb789fc62f-5f4674a9c203-1e0f98` (PID `9095`),
   previous pointer `5e4c7f1`; saved owner-only backup
   `.ari-sofar-runtime/backups/external-emonio-viewer-20270101T221054Z/`
   containing `active.json`, `ari-sofar-monitor.service` and `SHA256SUMS`.
2. Switched the clean repository checkout from `feature/history-plot-worker`
   to `feature/external-emonio-viewer` (`976dbb5`) and ran
   `./update-sofar-monitor.sh --branch feature/external-emonio-viewer --no-fetch`
   at `22:11:00` UTC. Dependencies were unchanged; only
   `ari-sofar-monitor.service` restarted (PID `9095→50480`) and now runs
   immutable deployment
   `20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac` via launcher. Previous
   pointer is `20270101T200134Z-b1cb789fc62f-5f4674a9c203-1e0f98`.

### Live operational verification (2027-01-01 UTC)

- **Application identity:** `/api/v1/application` reported
  `running_revision=976dbb5e0d8921ee825cf6f25885a826a5d7fc96`, matching
  deployment id, version `0.11.0`, `running_dirty=false`, schema `9`, database
  identity `edd1edfc9aefe168683137bcd9d85e20dbea8893c26a865f1bdd7fbff9c5d58`.
- **Live Emonio data:** authenticated Viewer proxy returned fresh
  `emonio-d07770` data (`state=ONLINE`, `fresh=true`, `stale=false`,
  `quality=VALID`, warnings `[]`, sample age `< 1 s`, assigned
  `measurement_point=heat_pump_feeder_branch_b` rendered as
  `Heat pump · Branch B`). Cycle `611`
  (`2027-01-01T22:14:07.824352+00:00`) displayed totals
  `P=+1631 W`, `Q=-178 var`, `S=1642.4 VA`, `PF=+0.993` and per-phase P/Q
  A/B/C `+429/+595/+606 W`, `-44/-36/-98 var` matched API signed values;
  meter-native signs preserved. Expandable Details showed operator-declared
  provenance/firmware, unvalidated phase mapping, `P3-3.0.79-verified`/`CDAB`,
  cycle/block timestamps, calculated Σ/Δ residuals marked `*` separately, and
  16 raw words per A/B/C/TOTAL block matching API hex.
- **Device isolation and states:** Home displayed the panel; selecting
  `inverter_lab` (Labor/old controller without endpoint) removed the panel with
  zero `emonio-d07770` text; returning to `inverter_home` restored fresh
  `Online`/`VALID` values. Synthetic focused browser tests covered unavailable
  retention (stale/dimmed last observation, never zero/current), degraded
  warnings and no cross-device leakage.
- **Visibility/performance:** visible refresh observed at `2.0 s` cadence with
  max one concurrent request; collapsed panel made `0` requests over `2.8 s`
  with persisted state and summary (`Online · P +1620 W · Q -175 var · VALID`);
  hidden tab made `0` requests and reconciled once on return. DOM in-place
  updates and one panel instance verified.
- **Themes/responsive:** Dark→Light background changed and panel remained
  visible; at `1665×895`, `1024×900`, `768×1024`, `390×844` panel remained in
  viewport with no document overflow, table internal scrolling and zero page
  errors. A pre-existing History sample-inspector `.sample-value` long source
  text can widen the document on initial selection; unrelated to and untouched
  by this panel deployment.
- **Existing Viewer/History:** 3 AC matrices, 9 battery rows, History plot
  (476 circles/4 paths) and History series API
  (`exact_raw_reconstructed`/`omarchy_raw_reconstruction`, 20 samples) healthy.
- **Autonomous controller/unchanged boundary:** with no Viewer page open, live
  measurement cycle advanced independently `548→570→591→611→625`; controller
  `/v1/status` remained `overall_status=matches`, `state=active_regulation`,
  `active_regulation=true`, `restoration_required=true`/
  `restoration_verified=false` preserved, `write_count_boot=17` unchanged.
  No physical write, controller/EMS restart, gateway/owner/Emonio-Viewer/Toshi
  change or other remote service modification occurred.

### Rollback procedure (documented, not executed)

Run `./update-sofar-monitor.sh --rollback` to return the Workstation Viewer to
the preserved previous `b1cb789` deployment
`20270101T200134Z-b1cb789fc62f-5f4674a9c203-1e0f98`, or restore
`.ari-sofar-runtime/backups/external-emonio-viewer-20270101T221054Z/active.json`
and its unit copy if pointer/unit restoration is required, then restart only
`ari-sofar-monitor.service`. The controller, Emonio Viewer, gateways,
acquisition owners and Toshi/Labor are not involved.

## 2027-01-02 EMS mode-transition correction 3b991a0 deployment

Status: **deployed and operationally verified on the Workstation Viewer and
Omarchy/home EMS controller only; `976dbb5`/`b1cb789` Viewer deployments and
`7ca3488`/`7d454ed` controller rollback artifacts preserved.** This correction
separates deliberate Local/Manual → EMS selection (always targets the stored
desired reference) from automatic restart/communication recovery (resumes the
previously verified active profile), keeps explicit manual-settings transfer
separate, and fixes post-action refresh/stale feedback convergence. No EMS
activation, physical commissioning command, Emonio Viewer change, gateway or
local-acquisition restart, Toshi/Labor change or main-checkout strategy change
was performed.

### Pre-deployment verification and rollback preservation

- Branch `fix/manual-ems-stored-reference` commits `b86da53` and final
  `3b991a0a603014423822b44a561a80f2eb02bbb6`; release archive
  `/tmp/opencode/ari-sofar-3b991a0.tar.gz` SHA-256
  `5a87907060fa2bd73f267f4bed527fc507f92a0c52b693804c4abd7ba3c82ab6`;
  staged snapshot `execution.py` SHA-256
  `9e7342b430d8516fc01c29e2a519daa955de451b934dbe55605bd8d693e993ea`
  matching the per-revision venv copy. `--check` passed against the unchanged
  production controller configuration including `[measurement.emonio]`.
- Pre-deployment live state: Viewer `976dbb5` deployment
  `20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac`; controller `7ca3488`
  PID `3247163` in `monitoring`/`restored_and_stopped`, active_profile `null`,
  desired `3/0/100/400`, restoration_required=false/restoration_verified=true,
  original snapshot digest `ea9c370b...`, `write_count_boot=22`, ownership
  released, no active manual session; gateway PID `2231589` and owner PID
  `3053679`; Emonio measurement `ONLINE`/fresh.
- Backup `/home/rene/.config/ari-sofar-deployment-backups/ems-transition-correction-3b991a0-20270101T232140Z/`
  preserved with unit/config/authorization/state evidence and `SHA256SUMS`;
  Viewer backup `.ari-sofar-runtime/backups/ems-transition-correction-20270101T232041Z/`
  preserved pointer/unit and hashes. Existing `external-emonio-viewer`,
  `emonio-stage1-7ca3488`, `7d454ed` and earlier rollback artifacts were not
  modified.

### Controlled deployment sequence (UTC)

1. **Workstation Viewer:** immutable deployment
   `20270101T232046Z-3b991a0a6030-2138475fe6d8-92aa6d` prepared through the
   existing lifecycle path from commit `3b991a0` without touching the dirty
   main checkout’s separate strategy work; dependencies unchanged; only
   `ari-sofar-monitor.service` restarted (PID `50480→85849`); previous pointer
   is `976dbb5` and `b1cb789` retained by `ARI_SOFAR_DEPLOYMENT_RETENTION=3`.
2. **Omarchy/home EMS controller:** staged isolated snapshot/venv
   `3b991a0`; backed up unit/config/state evidence; switched only
   `WorkingDirectory`/`ExecStartPre`/`ExecStart` to `3b991a0`; `daemon-reload`
   and restarted only `ari-sofar-ems-controller.service` (PID
   `3247163→3285486`); gateway PID `2231589`, local-acquisition PID `3053679`
   and Toshi/Labor untouched.

### Post-deployment read-only verification

- **Viewer:** `/api/v1/application` reports running_revision `3b991a0`, matching
  deployment id, version `0.11.0`, branch
  `fix/manual-ems-stored-reference`, `running_dirty=false`, schema `9`,
  database identity `edd1edfc...`, compatibility `compatible`; `/` and key
  APIs responded in bounded low latency; both `inverter_home` and
  `inverter_lab` online with fresh shared-snapshot timestamps; static deployed
  `ems-controller.js` contains stored-desired Start and no implicit
  `transfer_activate` branch; no active manual session; `ems_guard` remains
  `manual_handover_required` in monitoring.
- **Controller:** `overall_status=differs` only because actual `-500/-150/400`
  differs from stored desired `3/0/100/400`; state `monitoring`
  (`restored_and_stopped`), active_profile `null`, pending_reference_change
  false, restoration_required=false/restoration_verified=true/restoration_failed=false,
  unresolved_write null, ownership released, `write_count_boot=22`,
  `max_writes_per_boot=100`, normal headroom `75`, restore reserve `0`;
  original snapshot digest `ea9c370b...` and file hash `0b545c9a...` unchanged;
  config SHA-256 `a2e31213...` and authorization SHA-256 `13ed712e...`
  unchanged; events show only controller stop/start, Emonio start/online and
  status changes, with no physical transmission.
- **Emonio and unchanged boundaries:** direct controller and Viewer proxy
  Emonio measurement remained `ONLINE`, `fresh=true`, `stale=false`,
  `worker_running=true` with sample age <2 s and cycle IDs advancing `10→12`;
  gateway/owner PIDs and WAL/state direction unchanged; no Toshi/Labor or
  Emonio Viewer change.

### Rollback procedure (documented, not executed)

- **Viewer:** `./update-sofar-monitor.sh --rollback` returns to preserved
  `976dbb5` deployment
  `20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac`; `b1cb789` deployment
  `20270101T200134Z-b1cb789fc62f-5f4674a9c203-1e0f98` and earlier backups
  remain preserved separately. Restart only `ari-sofar-monitor.service`.
- **Controller:** restore
  `/home/rene/.config/systemd/user/ari-sofar-ems-controller.service` from
  `ari-sofar-ems-controller.service.bak-pre-3b991a0` (pointing to preserved
  `7ca3488` snapshot/venv), run `systemctl --user daemon-reload`, and restart
  only `ari-sofar-ems-controller.service`. The unchanged Emonio-enabled
  `controller.toml` is compatible with `7ca3488`; the older `7d454ed` rollback
  procedure (including its config backup) remains preserved. No state,
  ownership or inverter restoration action is involved.

## Deployment mechanism differences

- **Omarchy/home:** tarball snapshot extracted under `/home/rene/Projects/...`
  with a per-revision venv under `/home/rene/.local/venvs/...`; services run
  from the snapshot/venv paths without an immutable deployment manifest.
- **Toshiba/Labor:** the RS-485 gateway remains an editable install from
  `/home/rene/ari-sofar-monitor` via `.venv`/editable `.pth` at `fd827cc` and
  was not restarted. The local acquisition owner now runs from the isolated
  snapshot/venv `/home/rene/Projects/ari-sofar-local-acquisition-4e9adfe` +
  `/home/rene/.local/venvs/ari-sofar-local-acquisition-4e9adfe`, while the
  original editable repo/venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-local-20261228`
  remains preserved inactive (its `.pth` resolves `ari_sofar` to
  `/home/rene/ari-sofar-monitor/src`). The EMS controller remains isolated in
  `/home/rene/Projects/ari-sofar-ems-controller-058fa80` + venv
  `/home/rene/.local/venvs/ari-sofar-ems-058fa80` and does not import the
  mutable shared repository; `/home/rene/Projects/ari-sofar-ems-controller-11fb23c`
  and venv remain preserved for rollback.
- **Workstation Viewer:** immutable snapshot deployment under
  `.ari-sofar-runtime/deployments/`, selected by `active.json`, validated and
  launched by `.ari-sofar-runtime/launcher.py`, which sets `PYTHONPATH` to the
  snapshot `src` only and never imports the mutable repository tree.

## Rollback availability

- **Workstation Viewer:** current active deployment is
  `20270101T232046Z-3b991a0a6030-2138475fe6d8-92aa6d` (`3b991a0`). The active
  pointer's previous entry is the preserved `976dbb5` deployment
  `20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac`; `--rollback` returns to
  that verified previous deployment. The earlier `b1cb789` deployment
  `20270101T200134Z-b1cb789fc62f-5f4674a9c203-1e0f98` and its backup are also
  preserved, together with `ems-transition-correction-20270101T232041Z/`,
  `external-emonio-viewer-20270101T221054Z/` and earlier records. Earlier
  `5e4c7f1` deployment
  `20270101T133532Z-5e4c7f1802cd-5b79fa8fefb8-f9cd77` and backups
  `history-5e4c7f1-20270101T133528Z/`,
  `history-06b3c03-20270101T112029Z/`,
  `history-4e9adfe-20270101T103743Z/` and
  `history-b598fa3-20270101T100818Z/` remain preserved historically. The
  rejected `b598fa3` deployment is not an active target; do not reactivate it.
  Annotated milestone tags remain at `09f65fb`/`11fb23c`.
- **Local acquisition owners:** active units run the isolated `5e4c7f1`
  snapshot/venv on both hosts:
  `/home/rene/Projects/ari-sofar-local-acquisition-5e4c7f1` +
  `/home/rene/.local/venvs/ari-sofar-local-acquisition-5e4c7f1`. Rollback
  copies of units/config/state are in the per-host
  `history-5e4c7f1-20270101T133032Z/units/` (Toshi) and
  `history-5e4c7f1-20270101T133209Z/units/` (Omarchy) directories. The
  preserved previous active `4e9adfe` artifacts remain inactive:
  `/home/rene/Projects/ari-sofar-local-acquisition-4e9adfe` +
  `/home/rene/.local/venvs/ari-sofar-local-acquisition-4e9adfe` (and earlier
  Omarchy `/home/rene/Projects/ari-sofar-ram-first-local-20261228` +
  `/home/rene/.local/venvs/ari-sofar-ram-first-local-20261228`, Toshi editable
  repo `fd827cc` + `/home/rene/.local/venvs/ari-sofar-local-acquisition-local-20261228`).
  Earlier backups (`history-b598fa3-...`, `history-b338dc4-...`,
  `history-4e9adfe-...` and `history-5e4c7f1-...`) and inactive intermediate
  snapshots/venvs remain owner-only for rollback; restoring an older unit
  backup plus `systemctl --user daemon-reload` and owner-only restart reverts
  the owner.
- **Omarchy/home EMS controller:** current active revision is `3b991a0`
  (`/home/rene/Projects/ari-sofar-ems-controller-3b991a0` + venv) with Stage 1
  read-only Emonio measurement still enabled. To roll back one step to
  `7ca3488`, restore only
  `/home/rene/.config/systemd/user/ari-sofar-ems-controller.service` from
  `ari-sofar-ems-controller.service.bak-pre-3b991a0` (the unchanged
  Emonio-enabled `controller.toml` is compatible), run
  `systemctl --user daemon-reload`, and restart only the EMS controller
  service. The preserved `7ca3488` snapshot/venv and the earlier `7d454ed`
  rollback target (`/home/rene/Projects/ari-sofar-ems-controller-7d454ed` +
  venv, `.bak-pre-7ca3488`, Emonio Stage 1 backup with config copy) and older
  `058fa80`/`11fb23c` artifacts remain untouched. To roll back further to
  `7d454ed`, restore **both** `.bak-pre-7ca3488` unit and
  `controller.toml.bak-pre-7ca3488` config because `7d454ed` rejects the
  `[measurement.emonio]` table. The `.bak-pre-7d454ed` (pointing to `058fa80`)
  /`.bak-pre-058fa80` (pointing to `11fb23c`) and preserved snapshots/venvs
  remain untouched. Restoration snapshot, obligations, authorization files,
  ownership leases and inverter settings are preserved by these rollbacks; no
  physical write or restoration action is part of them.
- **Toshiba/Labor EMS controller:** current active revision is `7d454ed`
  (`/home/rene/Projects/ari-sofar-ems-controller-7d454ed` + venv). Rollback
  target `058fa80` is preserved at
  `/home/rene/Projects/ari-sofar-ems-controller-058fa80` +
  `/home/rene/.local/venvs/ari-sofar-ems-058fa80` and verified with `--check`.
  To roll back, restore
  `/home/rene/.config/systemd/user/ari-sofar-ems-controller.service` from
  `ari-sofar-ems-controller.service.bak-pre-7d454ed` (or
  `/home/rene/.config/ari-sofar-deployment-backups/ems-controller-7d454ed-20270101T154732Z/units/ari-sofar-ems-controller.service`),
  then `systemctl --user daemon-reload` and restart only the EMS controller
  service. The older `.bak-pre-058fa80` (pointing to `11fb23c`) and preserved
  `11fb23c` snapshot/venv remain untouched. The shared repo at `fd827cc`,
  gateway PID `867`, local acquisition PID `102094` and gateway/local
  acquisition PIDs were never changed; restoration files, authorization files,
  ownership leases and inverter settings remain untouched by rollback.

## Toshi authorization symmetry

The Labor autonomous authorization grant now contains five scopes:
`operating_mode` (`[0,3,4]`), `passive_schedule`, `feed_in_limit`,
`remote_power_block`, and `peak_shaving_thresholds`. The gateway config and
code expose the corresponding autonomous rules. See
[Passive/Peak Shaving control and reliability work](research/passive-peak-shaving-control-20261230.md).

## Verified deployment invariants

- Labor is on the verified 2026-12-31 Self-use monitoring baseline: inverter
  mode `0` Self-use, Passive schedule `0/0/0`, EMS controller `monitoring`
  (`restored_and_stopped`), `restoration_required=false`, ownership released,
  no active faults. Controller desired configuration remains Fixed Passive and
  performs no writes while `monitoring`; do not Start EMS unless intentionally
  re-entering autonomous Passive regulation.
- Toshi has no running Viewer; the Workstation Viewer at `3b991a0` still proxies
  the Toshi gateway, snapshot API and controller through separate Labor
  tunnels. The unmodified External measurements panel remains for the ARI
  `emonio-d07770` source only; selecting Labor hides the panel because the old
  controller has no Emonio measurement endpoint.
- Workstation Viewer is running immutable snapshot
  `20270101T232046Z-3b991a0a6030-2138475fe6d8-92aa6d` (`3b991a0`,
  `fix/manual-ems-stored-reference`) with previous `976dbb5` deployment
  `20270101T221100Z-976dbb5e0d89-017d4556ad53-9219ac` preserved for rollback
  and earlier `b1cb789`/`5e4c7f1`/`06b3c03` deployments and backups preserved.
  `/api/v1/application` reports schema `9` with matching deployment/revision
  and database identity; both devices and Emonio telemetry are fresh, static
  deployed JavaScript includes the corrected explicit-start semantics, and key
  Viewer/Control APIs respond normally. Annotated milestone tags
  `operator-interface-milestone-20261231-viewer` (`09f65fb`) and
  `operator-interface-milestone-20261231-controller` (`11fb23c`) remain
  preserved; historical milestone and Labor baseline records remain available
  in [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md)
  and [labor-operational-baseline-20261231](labor-operational-baseline-20261231.md).
- Both local acquisition owners remain on `5e4c7f1` isolated snapshots/venvs;
  the previous `4e9adfe` owner snapshots/venvs remain preserved inactive for
  rollback. Toshi/Labor EMS controller remains on `7d454ed` isolated
  snapshot/venv with `058fa80` preserved as verified rollback target
  (`.bak-pre-7d454ed` and deployment backup directory; `11fb23c` and
  `.bak-pre-058fa80` also preserved), in `monitoring`/`restored_and_stopped`
  with unchanged settings, authorization/original snapshot hashes and fresh
  acquisition. Omarchy/ARI EMS controller runs `3b991a0` (including Stage 1
  read-only Emonio measurement) with `7ca3488` preserved as immediate rollback
  target and `7d454ed` preserved as earlier rollback target; it is `monitoring`
  (`restored_and_stopped`), active_profile `null`, desired Fixed Passive
  `3/0/100/400` unchanged, ownership released, no active manual session,
  restoration_required=false/restoration_verified=true, original snapshot
  digest `ea9c370b...` and file hash unchanged, authorization/desired hashes
  unchanged, `write_count_boot=22`, gateway/owner PIDs unchanged, and fresh
  read-only Emonio measurement `ONLINE`/fresh with cycles advancing. No EMS
  activation or physical write was performed during this deployment.
- Post-deployment Viewer capability checks recorded under the earlier
  `058fa80` Viewer remain preserved; the `5e4c7f1` Viewer retains the verified
  ARI/Labor capability, authorization-setup and guarded EMS functions behavior
  (this revision changed History retention/plotting and owner raw storage, not
  EMS control semantics), and no experimental command was executed.
- Save-to-EMS per-device capability/authorization and device-isolation checks
  remain active in the Viewer for both `inverter_home` and `inverter_lab`; the
  read-only preview reports ARI eligible with matching stored profile and
  Labor capability/controller authorization ready but currently ineligible
  only because its verified settings are Self-use mode `0` rather than Fixed
  Passive mode `3`. No profile, inverter setting, EMS activation or
  restoration action was changed during the `5e4c7f1` deployment/acceptance
  beyond the documented single ARI Start EMS recovery action.
