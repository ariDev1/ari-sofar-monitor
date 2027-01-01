# Coordinated control and reliability milestone — 2026-12-31

Status: **published coordinated control and reliability milestone for the
verified deployed components**. This record documents the Local / Manual / EMS
operator architecture, SQLite database lifecycle hardening, standardized
operator message presentation, recovered control capabilities and the shared
per-device/firmware applicability model, supported transitions and restoration
behavior, Save-current-settings-to-EMS, actual deployed revisions and rollback
procedures, and the exact verification boundary. It does not claim full
physical acceptance or a full release regression run.

## Published revisions and milestone tags

| Component | Host | Verified running revision | Milestone tag | Deployment / process identity |
|---|---|---|---|---|
| Workstation Viewer | Workstation / ARI | `058fa806c0d1eaf95fc93f50116eb800be44152c` | **`coordinated-control-reliability-milestone-20261231`** | Immutable snapshot `.ari-sofar-runtime/deployments/20261231T170903Z-058fa806c0d1-96af4c79bcda-a8cdf6`; `ari-sofar-monitor.service`; verified through `/api/v1/application` |
| EMS controller | Omarchy/home (ARI) | `058fa806c0d1eaf95fc93f50116eb800be44152c` | **`coordinated-control-reliability-milestone-20261231`** | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-058fa80` and per-revision venv; active PID `2638138` at deployment verification |
| EMS controller | Toshi/Labor | `058fa806c0d1eaf95fc93f50116eb800be44152c` | **`coordinated-control-reliability-milestone-20261231`** | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-058fa80` and per-revision venv; active PID `52618` at deployment verification |

The Workstation Viewer deployment is `20261231T170903Z-058fa806c0d1-96af4c79bcda-a8cdf6`.
The previous Viewer deployment `20261231T163817Z-fd7b82f605dc-512d3246f03f-aed98e`
(`fd7b82f`) is preserved for rollback; the older `27649a6` deployment was
pruned by the minimum-two deployment retention policy. Controller rollback
targets are the preserved `11fb23c` isolated snapshot/venv on both hosts and
unit backups `.bak-pre-058fa80` (pointing to `11fb23c`); older pre-11fb23c
baseline bundles and `.bak-pre-11fb23c` remain preserved.

Both controller services were verified active from the same isolated
`058fa80` snapshot/venv; the snapshot runtime paths (`pyproject.toml`,
`requirements.lock`, `registers`, `src`) matched commit `058fa80` exactly
(LC_ALL=C file-manifest hash
`abe376eb67a9a18c486944831aa8de684b786393704487c776adf0120bbecc20`; new venv
package copies matched the snapshot with zero non-pycache differences). The
Omarchy and Toshi gateways and local-acquisition owners were not changed or
restarted by any deployment; their revisions and preserved rollback state
remain in [deployment-revisions](deployment-revisions.md) and
[labor-operational-baseline-20261231](labor-operational-baseline-20261231.md).

Previous milestone and baseline tags were preserved unchanged:
`operator-interface-milestone-20261231-viewer` (`09f65fb`),
`operator-interface-milestone-20261231-controller` (`11fb23c`),
`v0.11.0`, `labor-baseline-20261231-workstation`,
`labor-baseline-20261231-toshi`, and the 2026-12-31 `pre-11fb23c` baseline
bundles, along with `d676173`/`fd827cc` rollback targets and earlier research
findings. No branch was deleted, no history was rewritten and `main` was not
merged.

## SQLite database lifecycle hardening

The Viewer lifecycle was hardened in `fd7b82f` (documented in `1e212f0` and
[application-lifecycle](application-lifecycle.md)) after a `SIGBUS` was observed
in SQLite WAL/SHM handling while an older Viewer process was writing WAL:

- `/api/v1/application` now reports initialized `database_schema_version=9`
  and a matching `database_identity`, and the lifecycle validates running
  deployment identity/schema against authoritative service metadata and the
  active manifest.
- While the Viewer is running, update/restart/rollback checks active control
  sessions, authorization, unresolved restoration requirements and schema
  compatibility through the authoritative live control/application APIs without
  opening the live measurement/control-audit databases independently.
- After verified graceful stop and ownership release, the final read-only
  database schema check runs against the quiescent database. Failed post-stop
  validation preserves the active deployment pointer and restarts the previous
  compatible deployment; otherwise the service fails closed with explicit
  reporting.
- Legacy managed Viewers without the new metadata are supported only through
  verified active-manifest fallback; partial or mismatched metadata fails
  closed. SQLite journal/checkpoint, retention, storage architecture and control
  logic were unchanged.
- The SIGBUS investigation concluded that low disk/OOM were not the cause and
  the independent live-database lifecycle connection was a plausible trigger,
  not a conclusively proven root cause. Crash evidence
  `/var/crash/_usr_bin_python3.14.1000.crash` was preserved untouched and no
  large database backup was created during the fix or deployment.

## Standardized operator message presentation

The presentation-only revision `27649a6` (documented in `c7a0f39` and
[operator-message-standard](operator-message-standard.md)) standardized Control
and shared Viewer messages onto semantic tones: Information (neutral, no
colored border), Success (green text + green left border after confirmed
outcomes), Pending (orange text, no border), Warning (orange text + full orange
border + subtle background), and Error/Blocked (red text + full red border +
subtle background). Live operational warnings clear from authoritative state
while historical System Log/audit history remains preserved; critical warnings
remain visible and message classes no longer rely on component-specific colors.
The follow-up was presentation-only and did not change controllers, gateways,
acquisition or inverter settings.

## Recovered control capabilities and per-device applicability model

Revision `058fa80` reconciled the supervised 2026-12-30 ARI evidence and unified
control applicability across Manual Viewer preflight and EMS controller apply
actions:

- **ARI Passive mode-3 power-factor** (`2026-12-30`): command/readback verified
  `[6,1000,1000,0,95]`, `+20 var` observed on inverter AC, exact original
  `[0,1000,1000,0,100]` restored. It is `applicable` and physically verified,
  exposed through the existing Manual Inverter AC controls, and bound to exact
  device `inverter_home` / firmware `V120005` / protocol `01.36` / mode 3.
- **ARI Passive feed-in limitation** (`2026-12-30`): `[1,1]` accepted,
  readback verified and `[0,0]` restored, but electrical effectiveness was not
  observed. It is recorded as command/readback/restore verified with
  `electrical_effectiveness_verified=false` and is exposed only as an explicitly
  qualified experimental control — not proven curtailment. The effective
  research/authorization bound is displayed directly (`0..500 W` in 100 W steps
  in the current configuration), preserving — not silently expanding — the
  existing authorized limit.
- **ARI Peak Shaving mode transition** (`2026-12-30`): Passive mode 3 → Peak
  Shaving mode 4 set/readback/on-site observation and restoration to mode 3 was
  verified with thresholds and the Passive schedule unchanged; actual Peak
  Shaving electrical response was untested. Outdated capability descriptions
  and threshold information were corrected: ARI persists 100/100 W with an
  accepted classification-B decision; Labor has 0/0 W, exact restoration is not
  established and threshold writes remain unavailable pending a separate
  operator decision.
- **One authoritative per-device/firmware/protocol applicability model** is
  shared by Manual preflight and EMS controller apply actions. Unlisted
  combinations remain conservatively unverified/fail-closed and Labor inherits
  no ARI evidence. New apply restrictions are not applied to restoration actions;
  existing captured restoration paths remain available.
- **Guarded EMS actions** (feed-in limit, power factor, Peak Shaving thresholds,
  operating-mode set/restore) are exposed in the existing Viewer EMS control
  interface using the existing confirmation dialog, action-availability reasons,
  readback/status refresh and no-retry flow; no command implementation was
  duplicated.
- **Remaining classifications corrected:** extended ten-word Passive scheduling
  is unsupported/withheld for the installed firmware profiles and remains
  blocked (legacy recovery parsing preserved); Unbalanced Support remains
  uncommissioned/blocked after exception `0x04`; authorization capability context
  now resolves in the verified operating mode; Labor Peak Shaving blocker text
  distinguishes unavailable threshold configuration from missing thresholds.

## Local / Manual / EMS control architecture

The Viewer presents one Control workspace with three authoritative status
fields: **Control mode** (`Local` / `Manual` / `EMS`, or truthful
`Blocked`/`Unavailable` states), **Operating mode** (`Self-use (0)` /
`Passive (3)` / `Peak Shaving (4)`), and **EMS regulation** (`Active` /
`Inactive` / `Transitional` / `Unavailable`). Values are derived from
authoritative backend state rather than the currently selected draft or service
availability alone. Pending drafts remain in the Pending settings area.

### Local control

Local is inverter/LCD authority with Viewer monitoring only. The Viewer does
not write inverter settings while Local is active; read-only acquisition,
diagnostics, CHINT passive capture and query views remain FC03-only. EMS
regulation is `Inactive` when the EMS service is available and monitoring, or
`Unavailable` when the controller service is unavailable, unreachable or not
configured for the Viewer. Routine service availability, endpoint,
communication state and publication freshness are shown in advanced
technical details; communication failures and critical control warnings remain
visible in the operator warning area.

### Manual control

Manual control is the separately authorized interactive path: the operator
selects **Manual**, the EMS controller releases autonomous ownership to
`manual_ownership` where configured, and a short-lived owner-only manual
authorization/session is created. The Control summary contextually shows the
manual authorization state (active session/remaining validity, authorization
active with session not started, restoration-only authorization, expired or
missing authorization, or restoration authorization required to finish).
Proposals, review, explicit confirmation, fresh preflight, pause/drain of local
acquisition, exact per-device command scope, immediate FC03 readback and
hash-chained audit apply. Physical commands never retry automatically and are
forbidden without an active bound session and reviewed capability/allowlist
gates. Both ARI (`inverter_home`) and Labor (`inverter_lab`) use their own
per-device controller proxy/channel; cross-device transfer or execution fails
closed.

Manual physical editing includes operating mode, the atomic Passive schedule
(`Grid power target` / `Battery minimum` / `Maximum battery charging power`,
registers `0x1187/6`), optionally commissioned AC regulation/feed-in/remote
on-off functions, and commissioned Peak Shaving thresholds with classification
B retention when accepted for the device. Raw register terminology, raw words
and internal fields remain available in expandable technical details.

### EMS control

EMS control is the separate autonomous Fixed Passive controller service
running on Omarchy/home (ARI) and Toshi/Labor. The controller owns the gateway
control lease, evaluates fresh authoritative evidence, performs guarded
change-only writes with a per-boot restoration reserve, records an immutable
original configuration snapshot/obligation, and exposes authenticated status,
configuration, profile, transfer and execution-action APIs through the Viewer
proxy. The Viewer never opens a serial port or executes a generic register
write. Supervised commissioning remains bounded to a single explicit attempt;
ordinary autonomous monitoring performs no writes until an explicit Start or
Transfer & Activate action is confirmed. Selecting EMS from Local or Manual
invokes the guarded Start/ownership return for the persistent stored desired
reference; transferring current manual settings into EMS is a separate explicit
action and never an implicit consequence of mode selection. Automatic
controller restart/communication recovery remains distinct: it resumes the
previously verified active profile and does not adopt pending desired-reference
changes.

## Supported transitions and restoration behavior

| Transition | Supported behavior |
|---|---|
| Local → Manual | Explicit Manual selection requests controller handover/ownership where configured, opens the authorization/session workflow, and requires on-site acknowledgment and authorization before any physical command. A manual session captures the original configuration before edits. |
| Manual → Local (idle ownership) | Releasing idle manual ownership returns to clean Local monitoring without an inverter write. |
| Manual → Local (active session) | Requires exact captured-destination restoration and session finish/authorization handling. The confirmation shows current versus destination settings; restoration is verified by readback and never retried automatically. |
| Local → EMS | Explicit EMS selection uses guarded Start with fresh preflight, ownership acquisition, change-only writes to the persistent stored desired reference, immediate readback verification and restoration-obligation capture. It never activates a historical active profile or manual values implicitly. Failure/refusal leaves the previous state/obligations intact. |
| EMS → Manual | Explicit Manual control stops autonomous writes, releases ownership to `manual_ownership` and preserves the original restoration obligation. Starting EMS is blocked while an active manual session remains unfinished. |
| Manual → EMS | Selecting EMS uses the existing guarded Start/ownership return to activate the persistent stored desired reference with fresh preflight and immediate readback; it never activates the current manual profile or a different historical active profile. Transferring current manual settings into EMS remains a separate explicit operator action (**Save current settings to EMS** for the stored reference, or explicit **Transfer & Activate** with its own confirmation and destination review). Existing original restoration obligations and the write reserve are preserved. |
| EMS → Local / Stop & Restore | Explicit Stop & Restore presents the captured original destination, ordered restoration steps and snapshot digest before confirmation. It revalidates authorization, ownership, snapshot and fresh preflight live, restores the exact captured original in order with immediate readback, verifies the final state, ends EMS regulation and returns to Local control. The emergency path remains available with live validation when the displayed status is stale. |
| Pause / Reconcile / Activate reference | Pause suspends automatic regulation while preserving settings/obligations. Reconcile is read-only and never writes. Activate reference applies the stored desired reference only after explicit review with an exact expected reference/digest and change-only preflight/readback. |
| Recovery / blocked states | Unresolved writes, restoration failure, corrupted/unpersisted state, fault/recovery requirements or restoration obligations block clean Local/EMS transitions until read-only reconciliation or explicit restoration resolves them. Automatic restart and communication recovery resume the previously verified active profile and leave a pending stored desired reference pending; deliberate operator Start selects the stored desired reference. The summary preserves truthful `Blocked`/`Unavailable`/`Transitional` states and visible critical warnings. |

Restoration captures the immutable original profile/snapshot (mode, schedule,
timeout/action and commissioned command families where used) with a digest.
Restoration order restores dependent schedule/control blocks before the final
mode where required, verifies immediate FC03 readback and final original
equality, and never fabricates success or retries automatically. A restoration
reserve is preserved for normal commands; explicit Stop & Restore may consume
it only inside the reviewed authorization/preflight limits. Persistent Peak
Shaving thresholds remain NVM configuration and are retained only under the
accepted, device-specific classification B rule; they are never assumed
restorable when the accepted policy says otherwise.

## Save current settings to EMS (ARI and Labor)

Inverter Control exposes **Save current settings to EMS** in the Manual
context for both reviewed production devices, ARI (`inverter_home`) and Labor
(`inverter_lab`). It is a shadow-reference transfer, not an inverter command:

* Preview reads fresh persisted raw-word-verified FC03 evidence for operating
  mode, Grid power target, Battery minimum, Maximum battery charging power and
  command timeout/timeout action; pending drafts are not copied.
* The selected device must have matching reviewed identity/firmware/protocol
  capability and its own configured online EMS controller using the
  `fixed_passive` profile and separate configuration authorization. Cross-device
  routing, stale/mismatched observations, non-Passive verified mode,
  non-compatible timeout/action, out-of-bounds values or unresolved uncertain
  writes fail closed.
* The compact confirmation dialog shows existing EMS stored versus proposed
  verified manual settings, highlights changes, and keeps verified-readback
  evidence/rollback details in collapsible technical details.
* Confirmation re-captures fresh evidence and checks the semantic digest over
  verified values/raw words/device/profile/authorization context. An identical
  stored profile is a validated no-change success; otherwise the previous
  stored profile is preserved for rollback, the new profile is persisted
  atomically and read back, and an audit event is recorded.
* No inverter register is written, EMS is not activated, control authority is
  not changed and manual session/restoration obligations are untouched.
* At milestone verification the ARI preview was eligible with its existing
  stored profile; Labor capability/controller authorization was ready but the
  preview was ineligible because Labor's verified mode was Self-use `0` rather
  than Fixed Passive `3`. This is expected read-only eligibility behavior, not
  a transfer or physical acceptance result.

## Operator terminology, status summary and confirmation dialogs

Operator-facing terminology is consistent across the main Control workspace
and dialogs:

* `Operating mode` (not `Mode`)
* `Grid power target` (not `Gdes`)
* `Battery minimum` (not `Blo`)
* `Maximum battery charging power` (not `Bup`)
* `Command timeout` (not `Timeout`)
* `Timeout action`
* operating modes displayed with code: `Self-use (0)`, `Passive (3)`,
  `Peak Shaving (4)`
* encoded destination summaries such as `Mode 3 / 0 / 0 / 0` are replaced by
  readable descriptions, e.g. `Passive (3) · Grid power target 0 W · Battery
  minimum 0 W · Maximum battery charging power 0 W`.

Raw register terminology (`Gdes`, `Blo`, `Bup`, `0x1187/6`, `0x1110/1`, etc.),
raw words and internal diagnostic fields remain available inside expandable
technical-detail sections; operator tables remain compact and aligned with the
longer labels.

Control dialogs share one styled modal system: consistent dark-theme
typography, spacing and footer alignment; operator-facing titles and explicit
action labels; current-versus-destination tables with changed values
highlighted; technical registers/digests in collapsed details; Escape
cancellation, focus containment and duplicate-submission protection; and no
physical command dispatch on dialog open. Confirmed actions refresh and verify
the resulting authoritative state before displaying precise success messages
(e.g. `EMS regulation ended — Local control active · original settings
restored and verified`), rather than ambiguous text such as `EMS stopped`.

## Verification completed

Completed for this coordinated milestone:

- Git working tree clean on `feature/operator-interface-simplification`,
  synchronized with `origin/feature/operator-interface-simplification`; annotated
  milestone tag `coordinated-control-reliability-milestone-20261231` published,
  with all earlier tags preserved. Labor's workstation repository remote was
  verified reachable and able to see the published development branch/tag
  through Git without changing its working tree.
- Viewer revision `058fa80` verified live through `/api/v1/application`
  (`running_revision=058fa80`, deployment
  `20261231T170903Z-058fa806c0d1-96af4c79bcda-a8cdf6`, `database_schema_version=9`,
  matching `database_identity`); deployed static `ems-controller.js` includes
  the guarded EMS functions interface; fresh online telemetry confirmed for
  both `inverter_home` and `inverter_lab`.
- Both EMS controllers verified active from isolated `058fa80` snapshots/venvs
  on Omarchy and Toshi; process cwd/ExecStart paths matched the new isolated
  paths, snapshot runtime-file manifest matched commit `058fa80`, venv package
  copies matched the snapshot, and both controller processes reported
  `ari-sofar-ems-controller 0.11.0` online. Viewer compatibility matrix reported
  matching `0.11.0` contracts for Viewer, EMS controller, local acquisition and
  gateway.
- Pre-deployment gate verified both controllers `monitoring` with no active
  regulation, ownership lease, active manual session/authorization, unresolved
  write or restoration obligation. Deployment-time verification confirmed
  unchanged actual settings (ARI Passive mode 3 / schedule `0/0/0` / timeout
  `0/0`; Labor Self-use mode 0 / schedule `0/0/0` / timeout `0/0`), unchanged
  desired reference `3/0/100/400`, unchanged `write_count_boot=14` during
  deployment, and unchanged hashes of stored state/profile/config/authorization
  files. Controller restarts were limited to `ari-sofar-ems-controller.service`;
  gateways and local-acquisition services were neither restarted nor modified.
  Subsequent operator-initiated EMS activity after the deployment window is
  recorded in System Log and is outside the deployment verification boundary.
- Post-deployment capability checks confirmed: ARI Passive power-factor
  `applicable` and physically verified; ARI Passive feed-in `applicable` with
  explicit experimental qualification and `electrical_effectiveness_verified=false`;
  effective feed-in bounds `0..500 W`; reactive Q/active limits/remote on-off
  and Unbalanced Support fail-closed; extended Passive `unsupported`; Labor
  Self-use capabilities present without ARI Passive evidence inheritance;
  authorization setup resolved in verified operating mode; no experimental
  commands executed.
- Focused implementation verification passed before deployment: operating-mode
  matrix/evidence tests, commissioning baseline, EMS autonomous execution
  (including no-inheritance, mode-4 threshold gate and restoration-path tests),
  affected physical-preflight tests, interactive control, control recovery,
  authorization integration, control profiles, supervision integration,
  operator control modes, Peak Shaving control and EMS controller panel browser
  verification; changed Python files and both changed JavaScript files passed
  syntax/compile checks; documentation link checks and `git diff --check`
  passed. No exhaustive full-release regression suite was run.

## Rollback procedures

- **Viewer:** run `./update-sofar-monitor.sh --rollback` (after the hardened
  lifecycle checks and quiescent schema validation) to activate the preserved
  `20261231T163817Z-fd7b82f605dc-512d3246f03f-aed98e` (`fd7b82f`) deployment.
  The `27649a6` deployment was pruned by two-deployment retention; earlier
  operator-interface tags remain in Git history.
- **Omarchy/home EMS controller:** restore the unit from
  `/home/rene/.config/systemd/user/ari-sofar-ems-controller.service.bak-pre-058fa80`
  (which points back to `/home/rene/Projects/ari-sofar-ems-controller-11fb23c`
  and `/home/rene/.local/venvs/ari-sofar-ems-11fb23c/bin/python`), then
  `systemctl --user daemon-reload` and restart only
  `ari-sofar-ems-controller.service`. The `11fb23c` snapshot/venv are preserved
  and no state migration was introduced.
- **Toshiba/Labor EMS controller:** perform the same unit restore from
  `ari-sofar-ems-controller.service.bak-pre-058fa80` pointing to its preserved
  `11fb23c` snapshot/venv and restart only the EMS controller service. The
  shared gateway/local-acquisition installations, PIDs and pinned rollback
  targets were never changed; older `.bak-pre-11fb23c` and baseline bundles
  remain preserved for earlier rollback targets.
- Rollback steps do not automatically stop/restore inverter regulation, change
  stored EMS profiles or rewrite authorization/ownership/restoration state;
  preserve and review live control state first, especially if regulation is
  active.

## Remaining physical acceptance requirements

The following require explicit future operator authorization, independent
electrical shutdown readiness and controlled physical observation; they are not
claimed by this milestone:

1. End-to-end physical verification on ARI and Labor of each supported
   Local/Manual/EMS transition, including ownership handover, transfer-activate
   without intermediate restore, pause, read-only reconcile, explicit
   Stop & Restore and return to clean Local monitoring.
2. Real-device response/readback acceptance of operating-mode and Passive
   schedule targets (including Grid power target sign/tracking, Battery
   minimum/Maximum battery charging power bounds and timeout/action) and
   commissioned AC/feed-in/remote/Peak Shaving commands, with electrical
   measurements observed independently from command readback.
3. Physical outage/restart/recovery drills: communication loss, gateway
   unavailable, browser disconnect, expired authorization, uncertain write,
   recovery-required/failed restoration and crash/restart reconciliation;
   verify the displayed blocked/recovery/restoration states and operator
   escalation path on each installation.
4. Real-device Save-to-EMS eligibility/acceptance on ARI and Labor when both
   are in verified Fixed Passive mode, including no-change, changed-profile
   rollback and cross-device isolation checks while confirming no inverter
   write or authority change occurs.
5. Real-device end-to-end Viewer acceptance of the recovered controls: ARI
   Passive power-factor apply/readback/restore through the Manual UI;
   independent electrical verification of Passive feed-in effectiveness (still
   unverified/experimental); Peak Shaving threshold-write/restoration and
   electrical response on ARI; and the explicit operator decision for Labor
   Peak Shaving threshold capability (currently unavailable/pending decision).
6. Resolve the Unbalanced Support exception `0x04` cause and any separately
   authorized Passive-mode commissioning for reactive-Q/active limits/remote
   on-off; validate the guarded EMS actions UI end-to-end under explicit
   operator authorization.
7. Labor/ARI operator visual acceptance in the actual themes/viewports and
   acceptance of the final documentation and rollback rehearsal by the owner.

## Follow-up deployment — operator message presentation standard

A presentation-only follow-up after this milestone standardized Control and
shared Viewer message semantics in the
[operator message presentation standard](operator-message-standard.md):
Information (neutral, no colored border), Success (green text + green left
border after confirmed outcomes), Pending (orange text, no border), Warning
(orange text + full orange border + subtle background) and Error/Blocked (red
text + full red border + subtle background). Existing message classes were
consolidated onto shared theme-token rules; live operational warnings remain
separate from historical command feedback, obsolete warnings clear from
authoritative state while System Log/audit history is preserved, and critical
warnings/details remain visible without duplication.

The follow-up Viewer revision `27649a6f22b384997383c4930faae264b1dcc325` was
deployed as `20261231T161634Z-27649a6f22b3-7c918632c0b9-dd92c0` on
2026-12-31 UTC, preserving this milestone's Viewer deployment
`20261231T140320Z-09f65fb2fe71-b571fc63b302-5ce025` (`09f65fb`) as the
rollback target. The published milestone tags were not moved. No controller,
gateway, acquisition or inverter change was made. Focused synthetic browser
coverage for each severity, both Dark/Light themes, authoritative warning
resolution, retained critical warnings, no duplicates and historical-feedback
separation passed; see [deployed component revisions](deployment-revisions.md).
