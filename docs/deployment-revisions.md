# ARI deployed component revisions

Status: **verified deployment and rollback record for the Workstation Viewer,
Omarchy/home components and Toshiba/Labor components**, updated 2027-01-01 UTC
on branch `feature/history-plot-worker`. A controlled deployment of
`b598fa35574db8ec6e92a9233bca7a7cc755a692` to the two local acquisition owners
and the Viewer was attempted and then **rolled back** after operational
acceptance found a production summary-metadata race causing intermittent
full-table summary scans and high read activity. The currently running Viewer
is the preserved `4e4606b` History plotting-worker deployment; both local
acquisition owners are restored to their pre-attempt revisions; both EMS
controllers remain at isolated snapshot `058fa806c0d1eaf95fc93f50116eb800be44152c`
and both gateways are unchanged. See the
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

## Current deployed state (verified 2026-12-31 UTC)

| Component / host | User service | Executable / runtime snapshot | Verified Git revision | Deployment / process identity | Verification status |
|---|---|---|---|---|---|
| Workstation Viewer | `ari-sofar-monitor.service` (workstation) | Managed immutable snapshot `.ari-sofar-runtime/deployments/20270101T084435Z-4e4606becf26-dd1d4da5046a-847756` via `.ari-sofar-runtime/launcher.py` and `.venv/bin/python` | `4e4606becf26d38b4c170d45c02df7b639e54821` (`feature/history-plot-worker`; dense History OffscreenCanvas worker; clean, pushed) | `deployment_id=20270101T084435Z-4e4606becf26-dd1d4da5046a-847756`; listens `127.0.0.1:8788`; previous pointer `20270101T101048Z-b598fa35574d-07e30157adfb-96bde2` (`b598fa3`, **rolled back due acceptance regression; do not reactivate**) preserved; earlier `57d7f28` snapshot pruned by two-deployment retention | **Verified live after rollback** 2027-01-01 through `/api/v1/application` (`running_revision=4e4606b`, `database_schema_version=9`, matching `database_identity`), both devices `successful_acquisition`, no active sessions/unresolved restorations; `b598fa3` deployment rolled back |
| Omarchy/home EMS controller | `ari-sofar-ems-controller.service` (Omarchy) | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-058fa80` / per-revision venv `/home/rene/.local/venvs/ari-sofar-ems-058fa80/bin/python` | `058fa806c0d1eaf95fc93f50116eb800be44152c` (snapshot `ari-sofar-ems-controller-058fa80`; rollback snapshot `11fb23c` preserved) | Tarball snapshot + per-revision venv; active PID `2638138` unchanged through 2027-01-01 attempt; snapshot runtime-file hash matches `058fa80`; service reports `0.11.0`; unit backup `.bak-pre-058fa80` (pointing to `11fb23c`) preserved; `11fb23c` snapshot/venv and earlier baseline bundles preserved | **Unchanged / not restarted** 2027-01-01; active_regulation, restoration_required=true, restoration_verified=false, unresolved_write=null, original snapshot digest and active profile `3/0/100/400` unchanged; `write_count_boot=15`; config/desired/original-snapshot/authorization file hashes unchanged; gateway command-write counters unchanged (`21/21` acknowledged) |
| Omarchy/home RS-485 gateway | `ari-sofar-gateway.service` (Omarchy) | `/home/rene/Projects/ari-sofar-gateway-73dc63c` / `/home/rene/.local/venvs/ari-sofar-gateway-73dc63c/bin/ari-sofar-gateway` | Snapshot `73dc63c134b4ca2d55f0007731affda1a27fb490` | Tarball snapshot + per-revision venv; `config.py` updated to the current autonomous-rule implementation (including mode 4 and `0x1130/4` capability support) | **Unchanged / not restarted** through 2027-01-01 attempt; active PID `2231589` unchanged; command-write counters unchanged (`21` requests/`21` acknowledged, `0` failed) |
| Omarchy/home local acquisition owner | `ari-sofar-local-acquisition.service` (Omarchy) | Restored `/home/rene/Projects/ari-sofar-ram-first-local-20261228` / `/home/rene/.local/venvs/ari-sofar-ram-first-local-20261228/bin/python` | Restored pre-attempt snapshot (`f66170e`-compatible; no manifest); staged `b598fa3` snapshot/venv preserved inactive at `/home/rene/Projects/ari-sofar-local-acquisition-b598fa3` and `/home/rene/.local/venvs/ari-sofar-local-acquisition-b598fa3` | Tarball snapshot + per-revision venv; unit restored from backup `/home/rene/.config/ari-sofar-deployment-backups/history-b598fa3-20270101T100818Z/units/ari-sofar-local-acquisition.service`; active PID `2986553` after rollback | **Rolled back and verified live** 2027-01-01: active old snapshot path confirmed by systemd/process cmdline, owner status `success`/fresh, config unchanged, staged `b598fa3` inactive |
| Toshiba/Labor local acquisition owner | `ari-sofar-local-acquisition.service` (Toshiba/Labor) | Restored editable `/home/rene/ari-sofar-monitor/.venv`-independent venv `/home/rene/.local/venvs/ari-sofar-local-acquisition-local-20261228/bin/python`; `.pth` resolves to `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` (`feature/autonomous-ems-controller` editable repo, unchanged); staged `b598fa3` isolated snapshot/venv preserved inactive at `/home/rene/Projects/ari-sofar-local-acquisition-b598fa3` and `/home/rene/.local/venvs/ari-sofar-local-acquisition-b598fa3` | Unit restored from backup `/home/rene/.config/ari-sofar-deployment-backups/history-b598fa3-20270101T100818Z/units/ari-sofar-local-acquisition.service`; active PID `92826` after rollback; shared repo remains `fd827cc` for gateway/local-acquisition | **Rolled back and verified live** 2027-01-01: active old venv/editable repo confirmed, owner status `complete_success`/fresh, config unchanged, staged `b598fa3` inactive |
| Toshiba/Labor EMS controller | `ari-sofar-ems-controller.service` (Toshiba/Labor) | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-058fa80` / per-revision venv `/home/rene/.local/venvs/ari-sofar-ems-058fa80/bin/python` | `058fa806c0d1eaf95fc93f50116eb800be44152c` (rollback snapshot `11fb23c` preserved) | Running PID `52618` unchanged through 2027-01-01 attempt; snapshot runtime-file hash matches `058fa80`; isolated from the shared editable repository; service reports `0.11.0`; unit backup `.bak-pre-058fa80` (pointing to `11fb23c`) preserved; `11fb23c` snapshot/venv preserved | **Unchanged / not restarted** 2027-01-01; state `monitoring` (`restored_and_stopped`), `restoration_required=false`, `restoration_verified=true`, `unresolved_write=null`, `active_regulation=false`, ownership released, inverter Self-use mode `0` / schedule `0/0/0` / timeout `0/0` unchanged, `write_count_boot=14`, config/original-snapshot/authorization file hashes unchanged; gateway command-write counters unchanged (`6` requests/`6` acknowledged, `0` failed) |
| Toshiba/Labor RS-485 gateway | `ari-sofar-gateway.service` (Toshiba/Labor) | Editable `/home/rene/ari-sofar-monitor/.venv/bin/ari-sofar-gateway` pointing at `/home/rene/ari-sofar-monitor/src` | `fd827cc234ecb04396e8c5b593431d1c0e725b3b` | Running PID `867` unchanged; editable repo deployment; `gateway.toml` includes the `0x1130/4` command rule and all five autonomous rules | **Unchanged / not restarted** 2027-01-01; `/v1/status` reachable, command-write counters unchanged, ownership rules/authorization files unchanged, gateway command-write failures `0` |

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
test, then repeat the controlled deployment and acceptance.

## Deployment mechanism differences

- **Omarchy/home:** tarball snapshot extracted under `/home/rene/Projects/...`
  with a per-revision venv under `/home/rene/.local/venvs/...`; services run
  from the snapshot/venv paths without an immutable deployment manifest.
- **Toshiba/Labor:** the RS-485 gateway and local acquisition owner remain
  editable installs from the clean `/home/rene/ari-sofar-monitor` repository
  via `.venv`/editable `.pth` at `fd827cc`; their code is untouched so future
  restarts keep that revision. The EMS controller is now isolated in a
  per-revision snapshot under `/home/rene/Projects/ari-sofar-ems-controller-058fa80`
  and venv under `/home/rene/.local/venvs/ari-sofar-ems-058fa80`; it does not
  import the mutable shared repository. The previous isolated
  `/home/rene/Projects/ari-sofar-ems-controller-11fb23c` snapshot and venv remain
  preserved for rollback. The local acquisition venv path
  retains the historical `ari-sofar-local-acquisition-local-20261228` name but
  its editable `.pth` resolves `ari_sofar` to `/home/rene/ari-sofar-monitor/src`.
- **Workstation Viewer:** immutable snapshot deployment under
  `.ari-sofar-runtime/deployments/`, selected by `active.json`, validated and
  launched by `.ari-sofar-runtime/launcher.py`, which sets `PYTHONPATH` to the
  snapshot `src` only and never imports the mutable repository tree.

## Rollback availability

- **Workstation Viewer:** current active deployment is
  `20270101T084435Z-4e4606becf26-dd1d4da5046a-847756` (`4e4606b`). The active
  pointer's previous entry is the rolled-back `b598fa3` deployment
  (`20270101T101048Z-b598fa35574d-07e30157adfb-96bde2`); **do not run
  `--rollback` again to move forward to it** until the summary-status race is
  fixed and redeployed. The pre-attempt active pointer is preserved in
  `.ari-sofar-runtime/backups/history-b598fa3-20270101T100818Z/`. Annotated
  milestone tags remain at `09f65fb`/`11fb23c`.
- **Local acquisition owners:** active units are restored to the preserved old
  snapshot/venv (Omarchy `/home/rene/Projects/ari-sofar-ram-first-local-20261228`
  + `/home/rene/.local/venvs/ari-sofar-ram-first-local-20261228`) and Toshi
  editable repo `fd827cc` + `/home/rene/.local/venvs/ari-sofar-local-acquisition-local-20261228`.
  Backup unit copies are in the per-host `history-b598fa3-20270101T100818Z/units/`
  directories; staged inactive `b598fa3` owner snapshots/venvs are preserved
  only for a future corrected deployment.
- **Omarchy/home EMS controller:** restore
  `/home/rene/.config/systemd/user/ari-sofar-ems-controller.service` from
  `ari-sofar-ems-controller.service.bak-pre-058fa80` (which points to
  `/home/rene/Projects/ari-sofar-ems-controller-11fb23c` and
  `/home/rene/.local/venvs/ari-sofar-ems-11fb23c/bin/python`), then
  `systemctl --user daemon-reload` and restart only the EMS controller service.
  The `11fb23c` snapshot/venv are preserved and no state migration was introduced.
- **Toshiba/Labor EMS controller:** restore its unit from
  `ari-sofar-ems-controller.service.bak-pre-058fa80` (same `11fb23c` snapshot/venv
  paths), then `systemctl --user daemon-reload` and restart only the EMS
  controller service. The shared repo at `fd827cc`, gateway, local acquisition
  and gateway/local-acquisition PIDs were never changed; the isolated `11fb23c`
  snapshot/venv remain available if needed. For the older pre-11fb23c rollback
  targets, `.bak-pre-11fb23c` and the recorded baseline bundles remain preserved.
  Restoration obligations, authorization files, ownership leases and inverter
  settings are preserved untouched by these rollback steps.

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
- Toshi has no running Viewer; the Workstation Viewer at `058fa80` proxies the
  Toshi gateway, snapshot API and controller through separate Labor tunnels.
- Workstation Viewer is running immutable snapshot
  `20261231T170903Z-058fa806c0d1-96af4c79bcda-a8cdf6` (`058fa80`) with the
  `fd7b82f` deployment preserved for rollback; both installations resumed
  fresh telemetry (`successful_acquisition`) and `/api/v1/application` reports
  schema `9` with the matching database identity. The hardened lifecycle update
  confirmed no active manual session, unresolved physical write or restoration
  obligation through live authoritative control status before stopping,
  validated schema compatibility while the Viewer was running and again after
  verified quiescent stop, activated the new deployment, and verified fresh
  online telemetry for `inverter_home` and `inverter_lab`. No register write,
  settings change, gateway/acquisition change or service restart occurred
  beyond the Viewer lifecycle update and the two controller-only restarts.
  Annotated milestone tags `operator-interface-milestone-20261231-viewer`
  (`09f65fb`) and `operator-interface-milestone-20261231-controller` (`11fb23c`)
  remain preserved; historical milestone and Labor baseline records remain
  available in [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md)
  and [labor-operational-baseline-20261231](labor-operational-baseline-20261231.md).
- Home and Toshi EMS controllers now run the `058fa80` isolated snapshot/venv
  after the operator returned ARI to Local control: both were verified
  `monitoring` with no active regulation, ownership, manual session, unresolved
  write or restoration obligation before restart; after restart both remain
  `monitoring` with unchanged actual settings, desired profile and
  `write_count_boot=14`. Stored profiles/state/config/authorization hashes were
  unchanged; the `11fb23c` snapshots/venvs, `.bak-pre-058fa80` unit backups and
  earlier `d676173`/`73dc63c`/local-acquisition rollback snapshots remain
  preserved. Gateway and local-acquisition services were not restarted or
  modified.
- Post-deployment Viewer capability checks confirm recovered ARI Passive
  power-factor (`applicable`, physically verified), qualified experimental ARI
  Passive feed-in (`applicable`, electrical effectiveness unverified, effective
  bound `0..500 W` displayed), corrected Labor Self-use capability without ARI
  inheritance, unsupported/blocked extended Passive classification, blocked
  Unbalanced Support, and corrected authorization-setup mode context. The
  Viewer serves the `058fa80` `ems-controller.js` including the guarded EMS
  functions interface; no experimental command was executed.
- Save-to-EMS per-device capability/authorization and device-isolation checks
  are active in the Viewer for both `inverter_home` and `inverter_lab`; the
  read-only preview reports ARI eligible with matching stored profile and
  Labor capability/controller authorization ready but currently ineligible
  only because its verified settings are Self-use mode `0` rather than Fixed
  Passive mode `3`. No profile, inverter setting, EMS activation or
  restoration action was changed during deployment.
