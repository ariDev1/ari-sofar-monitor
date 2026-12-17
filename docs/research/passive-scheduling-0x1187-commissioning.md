# Passive Power Scheduling 0x1187/6 commissioning readiness

Status: 2026-12-17, branch `research/external-energy-management`. Source and
tests are prepared for the exact six-word Passive scheduling command and the
supervised restoration/recovery workflow. **No additional physical write,
authorization file creation, production deployment, gateway/monitor restart,
Omarchy change or Labor change was performed by this preparation.** Deployment
and the experimental sequence below require separate explicit owner
authorization.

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
  block; those extended values remain captured and preserved read-only and are
  never written by this command. Gateway/viewer review accepts only the exact
  six-word FC16 rule; the ten-word candidate remains a non-executable review
  reference.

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
| Apply schedule | FC16 `0x1187/6` | `Gdes=0, Blo=0, Bup=+100 W` → words `[0,0,0,0,0,100]` | Permit battery charging in `[0,100] W` window (no discharge, max +100 W charge) while targeting zero grid exchange |
| Apply mode | FC16 `0x1110/1` | `[3]` Passive | Activate reviewed schedule |
| Restore schedule | FC16 `0x1187/6` | captured original `[0,0,0,0,0,0]` | Remove target before leaving Passive |
| Restore mode | FC16 `0x1110/1` | captured original `[0]` Self-use | Return to autonomous Self-use |

The schedule block and mode are applied as **separate reviewed viewer apply
commands** (one physical command per apply) in the order above; restoration is
ordered original schedule → original mode. Every write requires fresh exact
pre-write gateway readback, immediate exact post-write readback, and hash-
chained audit. No retries; ambiguous outcome stops for operator reconciliation.

## 3. Viewer configuration and restoration/recovery

* Existing viewer Gdes/Blo/Bup inputs are used; operator reviews the exact
  six-word `0x1187/6` candidate and applies under a multi-scope authorization
  containing both exact schedule bounds and exact `0x1110 {0,3}` mode scope.
* Session preserves immutable `original` values/raw snapshot (mode 0 and
  schedule 0/0/0) and tracks separately verified `current_verified` values
  after each successful readback-verified apply.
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
* Delta capacitors remain connected. Labor remains forbidden and untouched.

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
gdes_min_w = 0
gdes_max_w = 0
blo_min_w = 0
blo_max_w = 0
bup_min_w = 0
bup_max_w = 100
require_blo_le_bup = true
```

Gateway independently decodes the three high-word-first I32 fields, enforces
the exact bounds and `Blo <= Bup`, rejects every other address/width/function/
value/block before serial transmission, and still requires the separate
write credential. Deployment has not yet been performed; monitor service must
also be restarted to load the viewer/controller changes.

## 5. Explicit authorization requested

Separate explicit owner authorization is requested for:

1. **Deployment:** update the Omarchy gateway rules/config with the exact
   schedule rule above and restart the gateway; restart the monitor service.
2. **Supervised physical scheduling experiment:** exact scope `0x1187/6` bounds
   `Gdes [0,0] W`, `Blo [0,0] W`, `Bup [0,100] W`, `Blo <= Bup`, plus existing
   `0x1110/1 FC16 {0,3}`, with short-lived owner-only authorization file
   (`operator_on_site=true`, `independent_shutdown_ready=true`,
   `explicit_write_authorization=true`, max commands covering 4 writes/restore,
   bounded validity/session). Sequence: apply target schedule 0/0/100 → verify
   readback → apply Passive 3 → verify readback and observe measured battery
   charging/PCC response for a brief bounded hold → restore original schedule
   0/0/0 → verify → restore Self-use 0 → verify, with independent electrical
   shutdown ready. No other register writes.

## 6. Verification added

Synthetic/offline tests cover: exact gateway config parsing and bounds/order
rejection for six-word schedule plus existing scalar rules; gateway command
endpoints readback/write/readback exact six-word block and rejection of
out-of-bounds blocks/wrong widths/functions; multi-scope authorization parsing;
schedule preflight (six-word resolution, watchdog 0/0 disabled/inert, ten-word
read-only preserved warning, Gdes zero-import caveat, electrical/fault/BMS
protections); viewer schedule apply → mode apply → ordered original schedule +
mode restoration with original snapshot preserved and `current_verified`
tracking; bounded recovery wait retrying only freshness blockers and refusing
non-freshness fault blockers without transmission.
