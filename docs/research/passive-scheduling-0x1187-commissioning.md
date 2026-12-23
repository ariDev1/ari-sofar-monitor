# Passive Power Scheduling 0x1187/6 commissioning readiness

Status: 2026-12-17, branch `research/external-energy-management`. Source and
tests are prepared for the exact six-word Passive scheduling command and the
supervised restoration/recovery workflow. The earlier Self-use attempt of
FC16 `0x1187/6` was rejected with exception `0x01` illegal function; external
evidence supplied by the operator establishes **Passive Mode `0x1110=3` as a
prerequisite** for the scheduling write. The corrected sequence activates and
verifies Passive Mode first. **No additional physical write, authorization
file creation, production deployment or Labor change was performed by this
correction.** Deployment and the corrected experiment require separate
explicit owner authorization.

## 1. Command-specific uncertainty resolved

### Six-word versus ten-word block

The reviewed physical write is the **six-word** block `0x1187/6` FC16 covering
`0x1187/2` Gdes, `0x1189/2` Blo, `0x118B/2` Bup (three high-word-first signed
I32 fields in W). Reasons:

* V1.22 and the 2021-10-14 manufacturer definitions document the 0x1187/6
  Gdes/Blo/Bup grouping; multiple community implementations (`evcc`,
  `ha-solarman`, `sofar-modbus`, HA Sofar) corroborate six-word FC16 writes;
  third-party field reports indicate partial/single writes fail and one
  six-word FC16 block is accepted.
* V1.41/V1.43 add a ten-word block with `0x118D` Allowed feed-in power and
  `0x118F` Allowed grid import power, but their names/sign/scope conflict with
  the 2021 `Gdzup`/`Gdzlo` definitions, and no V120005/01.36 write grouping,
  order or acceptance is confirmed. Writing four extra ambiguous registers is
  unnecessary for the Gdes/Blo/Bup objective.
* Existing physical FC03 acquisition already reads the complete `0x1187/10`
  block; this six-word command preserves them unchanged. A separate explicit
  `passive_schedule_extended` scope now implements the ten-word `0x1187/10`
  path without changing this default six-word command; its 0x118D/0x118F
  sign/scope conflict remains unresolved and it is not physically commissioned.
  See
  [ac-regulation-ui-and-extended-passive-controls](ac-regulation-ui-and-extended-passive-controls.md).

### Watchdog / fallback semantics

Stored Passive timeout/action is `0/0` on ARI. `timeout=0` disables the Passive
communication timeout and action `0` (force standby) is inert while disabled.
The review resolves this for the scheduling experiment as follows:

* Do **not** write `0x1184/0x1185`; this command is restricted to `0x1187/6`.
* Preflight requires stored timeout/action to remain fresh `0/0`; any other
  stored watchdog configuration blocks as outside the reviewed policy.
* No automatic timeout fallback is assumed or relied upon. The experiment is
  brief, supervised, manually restored through the viewer, and backed by
  independent electrical shutdown. A timeout/fallback test is out of scope.

### Grid target caveat

`Gdes=0 W` is a desired grid-exchange target (+ import / − export), **not a
guarantee of zero actual grid import**. Preflight and review explicitly warn;
the operator/independent measurement must monitor measured PCC import/export
and abort/restore on unintended import or outside the approved envelope.

## 2. Bounded first experiment target

Preserved original ARI baseline (fresh read-only evidence): mode `0` Self-use;
timeout/action `0/0`; `Gdes/Blo/Bup = 0/0/0 W`; extended read-only
`Allowed feed-in/import = 0/0 W`; masks support `0x1187/6` and `0x118D/4`;
state `2` on-grid; faults/BMS protection clean (unresolved BMS alarm bit 28
warning preserved).

Reviewed physical target and restoration:

| Step | Command | Exact encoding | Purpose |
|---|---|---|---|
| Activate Passive | FC16 `0x1110/1` | `[3]` Passive | Passive Mode prerequisite for scheduling write |
| Apply schedule | FC16 `0x1187/6` | `Gdes=0, Blo=0, Bup=+100 W` → words `[0,0,0,0,0,100]` | Permit battery charging in `[0,100] W` window (no discharge, max +100 W charge) while targeting zero grid exchange |
| Restore schedule | FC16 `0x1187/6` | captured original `[0,0,0,0,0,0]` | Remove target while Passive Mode remains active |
| Restore mode | FC16 `0x1110/1` | captured original `[0]` Self-use | Return to autonomous Self-use |

The mode and schedule block are applied as **separate reviewed viewer apply
commands** (one physical command per apply) in the corrected order: Passive
first, schedule second. Preflight requires verified Passive Mode `3` before
allowing `0x1187/6`; ten-word blocks and alternative function codes remain
forbidden. If the scheduling write fails, verify the unchanged schedule and
proceed with authorized safe restoration of Self-use Mode. Restoration is
ordered original schedule while Passive remains active → original mode `0`.
Every write requires fresh exact pre-write gateway readback, immediate exact
post-write readback, and hash-chained audit. No retries; ambiguous outcome
stops for operator reconciliation.

## 3. Viewer configuration and restoration/recovery

* Existing viewer Gdes/Blo/Bup inputs are used; operator reviews the exact
  six-word `0x1187/6` candidate and applies under a multi-scope authorization
  containing both exact schedule bounds and exact `0x1110 {0,3}` mode scope.
* Session preserves immutable `original` values/raw snapshot (mode 0 and
  schedule 0/0/0) and tracks separately verified `current_verified` values
  after each successful readback-verified apply. Restoration compares the
  current physical readback against `current_verified` (or the restoration
  target), not against the immutable `original`; an unexpected physical
  difference still blocks restore inside the original authorized session.
* After each acknowledged, readback-verified write the viewer resumes the
  single-owner acquisition gate and requests a bounded priority refresh of
  required electrical and reviewed diagnostic measurements through the
  existing worker; freshness thresholds and protections are unchanged. A
  subsequent apply re-evaluates preflight after those measurements are fresh,
  with bounded freshness-only recovery wait.
* **Restoration recovery procedure:** `Restore original configuration` builds an
  ordered restoration plan from `current_verified` back to the captured
  original (schedule block then mode), requiring authorization for every needed
  scope. If preflight is blocked **only** by transient freshness codes
  (`required_measurement_not_control_fresh`, `passive_schedule_readback_stale`,
  `persisted_passive_schedule_mismatch`), the viewer polls fresh acquisition
  for a bounded period (default 90 s, maximum 120 s) and re-evaluates the full
  preflight; no protection, measurement, authorization or fault/BMS check is
  bypassed or weakened. Any non-freshness blocker refuses immediately.
* If a multi-step restoration fails partway, completed steps are recorded in
  `current_verified`/audit and the sequence stops without retrying the failed
  write; a repeated supervised restore only writes remaining steps under the
  same valid authorization. Communication loss/unconfirmed restoration uses the
  pre-approved independent electrical shutdown.
* Delta capacitors remain connected. At that 2026-12-18 ARI commissioning
  increment Labor was forbidden and untouched; the 2026-12-21 equal-access
  correction supersedes the permanent Labor prohibition with independent
  operator commissioning/gateway preparation and no transmitted writes.

## 4. Prepared gateway deployment configuration

The Omarchy gateway command section must be updated (under separate deployment
authorization) to add the exact six-word schedule rule alongside existing
reviewed rules. Tokens and serial path remain private/unchanged:

```toml
[[command.rules]]
register_address = 0x1038
width = 1
function_code = 16
allowed_values = [0, 1]

[[command.rules]]
register_address = 0x1110
width = 1
function_code = 16
allowed_values = [0, 3]

[[command.rules]]
register_address = 0x1187
width = 6
function_code = 16
gdes_min_w = -200
gdes_max_w = 400
blo_min_w = -200
blo_max_w = 400
bup_min_w = 0
bup_max_w = 400
require_blo_le_bup = true
```

> Historical note (added 2026-12-23 audit): this section preserves the initial
> 2026-12-17 commissioning envelope (`Gdes -200..+400 W`). The later reviewed
> code bound extended Gdes export to `-500 W` in commit `f234304`
> (`REVIEWED_SCHEDULE_BOUNDS`); current authorization/viewer bounds are
> `Gdes -500..+400 W`, `Blo -200..+400 W`, `Bup 0..+400 W`. See
> [comprehensive control restriction audit](comprehensive-control-restriction-audit-20261223.md).

Gateway independently decodes the three high-word-first I32 fields, enforces
the exact bounds and `Blo <= Bup`, rejects every other address/width/function/
value/block before serial transmission, and still requires the separate
write credential. Gdes positive means grid import / negative export; Blo
positive means battery charging / negative discharging; Bup is the positive
maximum charge bound `0..400 W`. The viewer authorization envelope and
restoration tracking cover all three schedule words; restoration writes the
original Gdes/Blo/Bup block while Passive Mode remains active and then restores
the original operating mode. Deployment/restart of the Omarchy gateway rule
and monitor service is required before physical commissioning; no physical
writes were performed by this code change.

## 5. Explicit authorization requested

Separate explicit owner authorization is requested for:

1. **Deployment:** update the Omarchy gateway rules/config with the exact
   schedule rule above and restart the gateway; restart the monitor service.
2. **Supervised physical scheduling experiment:** exact scope `0x1187/6` bounds
   `Gdes [-200,+400] W`, `Blo [-200,+400] W`, `Bup [0,400] W`, `Blo <= Bup`,
   plus existing `0x1110/1 FC16 {0,3}`, with short-lived owner-only authorization file
   (`operator_on_site=true`, `independent_shutdown_ready=true`,
   `explicit_write_authorization=true`, max commands covering 4 writes/restore,
   bounded validity/session). Corrected sequence: activate Passive 3 → verify
   readback → apply target schedule 0/0/100 → verify readback and observe
   measured battery charging/PCC response for a brief bounded hold → restore
   original schedule 0/0/0 while Passive remains active → verify → restore
   Self-use 0 → verify, with independent electrical shutdown ready. If the
   schedule write fails, verify unchanged schedule and restore Self-use safely.
   No other register writes, no ten-word block and no alternative function
   codes.

## 6. Verification added

Synthetic/offline tests cover: exact gateway config parsing and bounds/order
rejection for six-word schedule plus existing scalar rules; gateway command
endpoints readback/write/readback exact six-word block and rejection of
out-of-bounds blocks/wrong widths/functions; multi-scope authorization parsing;
schedule preflight (Passive Mode 3 prerequisite, six-word resolution, watchdog
0/0 disabled/inert, ten-word read-only preserved warning, Gdes zero-import
caveat, electrical/fault/BMS protections); viewer corrected mode apply →
schedule apply → ordered original schedule while Passive + mode restoration
with original snapshot preserved and `current_verified` tracking; schedule
write failure followed by safe Self-use restoration with unchanged schedule;
bounded recovery wait retrying only freshness blockers and refusing
non-freshness fault blockers without transmission.

## §9.27 static firmware addendum (2026-12-22)

V120005 and V112351 static firmware verification confirms exactly the three
accepted Passive write starts `0x1184/2`, `0x1187/6` and `0x1189/4` with the
mode-3 prerequisite for schedule writes; Gdes/Blo/Bup are RAM-only (no NVM
write observed) with no firmware range/`Blo≤Bup` check. Readback only fills
`0x1180–0x118C`; the V1.41/V1.43 ten-word fields `0x118D/0x118F` and the 2021
scheduler `0x1191–0x11A9` have no handler/readback field/consumer in either
build. `0x11A9` has no runtime consumer. The existing reviewed six-word
`0x1187/6` path and its physical evidence remain valid; the extended ten-word
path is implemented but not offered/commissioned and must not be treated as
firmware-supported. See [passive-mode-registers](passive-mode-registers.md)
§9.27.

## 2026-12-23 physical Labor 0x1187/6 validation and authorization corrections

Physical Labor V112351 evidence (private handover bundle preserved with SHA-256;
detailed report [labor-mode4-physical-20261223](labor-mode4-physical-20261223.md))
confirms the exact six-word `0x1187/6` path after the authorization/UI
corrections:

- Session `1fadbeb1` (`10:05:35–10:09:30 UTC`) wrote only `0x1110` `0→3` with
  stored schedule `0/0/0` and restored `3→0`; both FC16 writes returned
  immediate FC03 readback match (`[3]`, `[0]`). No schedule write was sent.
- Session `0ff28218` (`14:09:06–14:11:39 UTC`) wrote six-word `0x1187/6`:
  `0/0/0 → [0,0,0,63,0,400]` (`01 10 11 87 00 06 0C 00 00 00 00 00 00 00 3F
  00 00 01 90 60 E9`, readback `[0,0,0,63,0,400]`) and then
  `0/63/400 → [0,0,0,127,0,400]` (`... 00 7F ...`, readback
  `[0,0,0,127,0,400]`). The ten-word candidate shown at review was **not**
  transmitted; raw FC16 length was exactly six words.
- Ordered restoration wrote `0x1187/6` back to `[0,0,0,0,0,0]` (readback match)
  before restoring `0x1110` to original Mode 4 (readback `[4]`); no unresolved
  restoration or uncertain outcome remained.
- Reported telemetry (zero PV, 10 W quantisation, no independent meter) showed
  a clear schedule response: at ~260 W reported LOAD/EPS, `0/63/400` gave
  battery mean `+63.62 W` (median `+60 W`) and raw PCC `−0.85 W`; raising Blo
  to `127 W` with `0/127/400` gave battery `+117.75 W` (median `+120 W`),
  inverter `−106.75 W`, raw PCC `−54.25 W` (import ~54 W). Mode 0 Self-use
  with stored schedule inactive gave battery `+46.90 W`, inverter `−38.10 W`,
  raw PCC `+0.34 W`.
- Authorization corrections separated Mode 4 selection/restoration
  (`peak_shaving_mode`) from persistent threshold modification
  (`peak_shaving_thresholds`), exposed independent checkboxes and ensured a
  mode-only session grants no threshold scope. Preparation-only sessions
  transmitted zero writes; threshold capability/acceptance remained
  unavailable on Labor and no `0x1130/4` rule was deployed.
