# Operator-interface milestone — 2026-12-31

Status: **published operator-interface milestone for the verified deployed
components**. This record documents the Local / Manual / EMS operator
architecture, supported transitions and restoration behavior, the
Save-current-settings-to-EMS workflow, operator terminology and confirmation
dialogs, actual deployed revisions and rollback procedures, and the exact
verification boundary. It is a presentation/operator-workflow milestone record;
it does not claim full physical acceptance or a full release regression run.

## Published revisions and milestone tags

| Component | Host | Verified running revision | Milestone tag | Deployment / process identity |
|---|---|---|---|---|
| Workstation Viewer | Workstation / ARI | `09f65fb2fe71ee511360e10b4400d499c65a98c5` | **`operator-interface-milestone-20261231-viewer`** | Immutable snapshot `.ari-sofar-runtime/deployments/20261231T140320Z-09f65fb2fe71-b571fc63b302-5ce025`; `ari-sofar-monitor.service`; verified through `/api/v1/application` |
| EMS controller | Omarchy/home (ARI) | `11fb23c85acc83dc3d6bac366391d6f5f589a985` | **`operator-interface-milestone-20261231-controller`** | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-11fb23c` and per-revision venv; active PID `2527093` at verification |
| EMS controller | Toshi/Labor | `11fb23c85acc83dc3d6bac366391d6f5f589a985` | **`operator-interface-milestone-20261231-controller`** | Isolated snapshot `/home/rene/Projects/ari-sofar-ems-controller-11fb23c` and per-revision venv; active PID `21141` at verification |

The Workstation Viewer deployment is `20261231T140320Z-09f65fb2fe71-b571fc63b302-5ce025`.
The previous Viewer snapshot `20261231T134845Z-4f447032d82e-2b2bcc7fd500-db3184`
(`4f447032d82ed45def8e37f607ed5d779e35acc4`) is preserved for rollback.

Both controller services were verified active from the same isolated
`11fb23c` snapshot/venv, and the snapshot's runtime paths (`pyproject.toml`,
`requirements.lock`, `registers`, `src`) were compared byte-for-byte with
commit `11fb23c` (`digest
1fb758a4bbe55bdcdfa2169c99db1261aa4525e7b17f6d5f9c1f4d1f2a259bb8`).
The Omarchy and Toshi gateways and local-acquisition owners were not changed
or restarted by the operator-interface deployments; their revisions and
preserved rollback state remain in [deployment-revisions](deployment-revisions.md)
and [labor-operational-baseline-20261231](labor-operational-baseline-20261231.md).

Existing baseline/release tags and rollback references were preserved:
`v0.11.0`, `labor-baseline-20261231-workstation`,
`labor-baseline-20261231-toshi`, the 2026-12-31 `pre-11fb23c` baseline bundles,
the `d676173` and `fd827cc` controller rollback targets, and the preserved
Workstation Viewer snapshot above. No branch was deleted, no history was
rewritten and `main` was not merged.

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
Transfer & Activate action is confirmed.

## Supported transitions and restoration behavior

| Transition | Supported behavior |
|---|---|
| Local → Manual | Explicit Manual selection requests controller handover/ownership where configured, opens the authorization/session workflow, and requires on-site acknowledgment and authorization before any physical command. A manual session captures the original configuration before edits. |
| Manual → Local (idle ownership) | Releasing idle manual ownership returns to clean Local monitoring without an inverter write. |
| Manual → Local (active session) | Requires exact captured-destination restoration and session finish/authorization handling. The confirmation shows current versus destination settings; restoration is verified by readback and never retried automatically. |
| Local → EMS | Start external EMS is a confirmed action with fresh preflight, ownership acquisition, change-only fixed-profile writes, immediate readback verification and restoration-obligation capture. Failure/refusal leaves the previous state/obligations intact. |
| EMS → Manual | Explicit Manual control stops autonomous writes, releases ownership to `manual_ownership` and preserves the original restoration obligation. Starting EMS is blocked while an active manual session remains unfinished. |
| Manual → EMS | Transfer & Activate explicitly transfers ownership and the stored Fixed Passive profile without an intermediate restoration, preserving the original restoration obligation and write reserve. It requires fresh preflight and immediate readback. |
| EMS → Local / Stop & Restore | Explicit Stop & Restore presents the captured original destination, ordered restoration steps and snapshot digest before confirmation. It revalidates authorization, ownership, snapshot and fresh preflight live, restores the exact captured original in order with immediate readback, verifies the final state, ends EMS regulation and returns to Local control. The emergency path remains available with live validation when the displayed status is stale. |
| Pause / Reconcile / Activate reference | Pause suspends automatic regulation while preserving settings/obligations. Reconcile is read-only and never writes. Activate reference applies the stored desired reference only after explicit review with an exact expected reference/digest and change-only preflight/readback. |
| Recovery / blocked states | Unresolved writes, restoration failure, corrupted/unpersisted state, fault/recovery requirements or restoration obligations block clean Local/EMS transitions until read-only reconciliation or explicit restoration resolves them. The summary preserves truthful `Blocked`/`Unavailable`/`Transitional` states and visible critical warnings. |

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

Completed for this milestone:

* Git working tree clean on `feature/operator-interface-simplification`,
  synchronized with `origin/feature/operator-interface-simplification`; local
  and remote annotated milestone tags verified.
* Workstation Viewer running revision and deployment ID verified live through
  `./status-sofar-monitor.sh` and `/api/v1/application`; deployed static assets
  checked; previous deployment snapshot preserved.
* Omarchy and Toshi controller services verified active from the isolated
  `ari-sofar-ems-controller-11fb23c` snapshot/venv, with running process paths
  and snapshot runtime-file digest matching commit `11fb23c` exactly.
* Focused synthetic/browser verification completed through the day's milestone
  work: Local/Manual/EMS authority and transitions; authoritative three-field
  status summary and equal-width layout; pending operating-mode changes in
  Pending settings; contextual manual authorization; routine service details
  in advanced diagnostics; communication/critical warnings; styled modal
  keyboard/cancel/focus/duplicate protections; terminology and table alignment;
  Save-to-EMS ARI/Labor preview/confirm/no-change/rollback and cross-device
  isolation; Phase 11 profile review/apply, named profiles, restoration preview
  and ordered steps; extended/Peak Shaving/Passive synthetic workflows; and
  targeted control-mode backend checks.
* Documentation checks (`scripts/test.sh docs`) and whitespace checks passed.

Not completed at this milestone:

* No exhaustive full-release regression suite was run for these final
  presentation refinements; focused directly affected tests were used.
* No new inverter write, controller restart, service restart, production
  configuration change, ownership change or restoration action was performed
  while publishing this milestone.
* Physical acceptance of all transitions on both ARI and Labor under real
  operating conditions remains outstanding as detailed below.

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
5. Labor/ARI operator visual acceptance in the actual themes/viewports and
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
