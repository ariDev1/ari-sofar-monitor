# Remote on/off `0x1104/1` — commissioning readiness, restoration review and gateway deployment

Status: 2026-12-19, branch `research/external-energy-management`. The reviewed
read-only interval and exact FC16 write rule for `0x1104/1` are deployed with
the matching gateway source patch. On 2026-12-19 the supervised ARI Self-use
commissioning session `90fd69d8-8db6-4225-b5bb-5f31e8318bfa` completed the
single `1→0→1` sequence with acknowledged FC16 writes and immediate FC03
readbacks, exact original restoration, expected fault 162 `RemoteShutdown`
only while stopped and cleared after restore, RS485 availability during
shutdown, return to grid-connected state `2`, and no unresolved restoration.
Remote on/off is now device-bound commissioned for ARI `V120005`/`01.36`
Self-use and exposed with normal Inverter AC controls; explicit
`remote_on_off` authorization remains required, and other modes/devices remain
fail-closed. The earlier readiness analysis below is retained as historical
evidence; no additional physical writes were performed during this review.

## 1. Fresh read-only acquisition (`0x1104/1`)

### Acquisition path

The monitor uses its existing single-owner communication path:
`production acquisition worker → existing authenticated SSH tunnel → existing
Omarchy RS485 gateway → inverter_1 serial channel → ARI`. No second Modbus
master or serial port is opened. On 2026-12-18T18:14:38Z the gateway read
allowlist was extended by exactly one FC03 interval (`slave_id=1`,
`address=0x1104`, `quantity=1`) after the preparation-only control session was
ended. The existing five command rules, authentication, serial parameters,
token files and channel ownership were preserved. Authenticated gateway status
verified before → after: read intervals `34 → 35`, command write rules `5 → 5`
(`0x1038/1`, `0x1105/5`, `0x1110/1`, `0x1187/6`, `0x1023/2`), serial
parameters unchanged, not quarantined, last failure category `null`, and
monitor acquisition online.

A new additive read-only diagnostics catalogue
`registers/sofar_g3_aux_122_candidate10.toml` (`0.9.0-candidate10`) extends
candidate9 with only `remote_on_off_control` (`0x1104`, U16, enum `0
power_off`, `1 power_on`). Its reviewed `remote_on_off` plan is mask-gated by
`remote1_mask` (`0x1100/4`) and requests only `0x1104/1` through the existing
owner worker. Candidate6/8/9 remain immutable/loadable.

### Verified identity, mask and value

The monitor was updated to revision
`4a05da8bafe4754e837f45681430988293caf513` (deployment
`20261218T181517Z-4a05da8bafe4-13bb08e11703-3e43f5`, version `0.9.2.1`) and
the private ARI configuration was switched from candidate9 to candidate10
(backup preserved under owner-only `.ari-sofar-runtime/backups/`; Labor config
remained candidate8).

Fresh ARI (`inverter_home`) evidence acquired through the production worker:

* **Identity:** ARI model `HYD 10KTL-3PH`; fresh metadata readback 2026-12-18
  confirmed communication-chip, DSP-master and DSP-slave firmware `V120005`;
  physical control mapping remains `remote_rs485`, channel `inverter_1`, slave
  `1` with configured software protocol identity `01.36`; gateway reachable.
* **Capability mask:** candidate10 `remote_control_mask` (`0x1100–0x1103`)
  read `2026-12-18T18:16:27.982543Z`: raw words `[15, 65535, 65535, 4095]` =
  `0x000FFFFFFFFF0FFF`; offset 4 (`0x1104`) is declared supported.
* **Fresh `0x1104/1` value:** candidate10 `remote_on_off` plan snapshot
  `66563a6b-6fe0-4012-b3d4-2e061edd8f3e` completed
  `2026-12-18T18:16:51.018787Z` (request `18:16:50.959289Z`, response
  `18:16:51.012929Z`, FC03 latency `53.64 ms`), and post-write-rule-deployment
  snapshot `aa5239bc-c59d-4a86-81fd-16960b94533f` completed
  `2026-12-18T18:23:28.015314Z` (response `18:23:28.013820Z`, FC03 latency
  `60.72 ms`): outcome `success`, raw words `[1]`, decoded U16 value `1`
  (`power_on`, enum interpretation), unit `mode`,
  `semantic_status=documented_unverified`.
* **Control API:** `remote_on_off_control.actual = 1`,
  `actual_raw_words = [1]`, `physical_readback_complete = true`,
  `gateway_capability_available = true`,
  `gateway_capability_status = verified_supported`. The authorization setup
  exposes `remote_on_off.available = true`, `offered = true`,
  `gateway_rule_verified = true`, and `remote_on_off` in `request_fields`.
  No active authorization or session exists; at that increment Labor remained
  online/read-only with candidate8 and no `remote_on_off` plan (superseded by
  the 2026-12-21 equal-access correction, which provides independent Labor
  commissioning/gateway rules without transmitting writes).
* **Boundary:** no physical Modbus write was performed. This `[1]` is fresh
  read-only evidence; the operator procedure still requires fresh preflight
  acquisition and exact immediate pre-write readback before any command.

## 2. Restoration/recovery review for the remotely stopped state

### Manufacturer documentation findings

Inspected the SOFAR HYD 5–20KTL-3PH manual V13.2 and the 2021/V1.22/V1.41/V1.43
Modbus protocol definitions:

* Manual V13.2 §7.4.3 item 10 **Switch On / Off** documents that the inverter
  can be switched on, switched off, set to standby or set to normal operating
  mode for installation/maintenance work.
* Manual V13.2 §8.1.1 **Shutdown procedure** documents the local LCD path
  `Advanced Settings - Switch On/Off - Switch Off` for safe shutdown and says
  that after a menu shutdown, re-energising still requires selecting
  `Advanced Settings - Switch On/Off - Switch On` on the inverter's main menu.
* The fault table documents fault/code `162 RemoteShutdown` (“The inverter is
  shut down remotely”); the V1.22 fault map names bit/fault 162
  `RemoteShutdown`. Its exact bit mapping on V120005/01.36 remains
  applicability-unverified like the rest of the V1.22 fault map.
* The Modbus documents define `0x1104` as `0 power off / 1 power on` and list
  `0x1104` as single-register FC16 write length 1 (V1.22 has an apparent
  `0x10A5` typo in the row note). They **do not explicitly establish that
  RS485 communication or remote restart remains available while the inverter
  is operationally stopped**. Therefore remote restart is never assumed;
  the **independent local LCD `Advanced Settings - Switch On/Off - Switch On`
  procedure** plus independent electrical shutdown/isolation must be
  immediately available to the on-site operator.

### Software restoration/recovery behavior

* Applying `0x1104=0` (power off) still requires full apply-time protections:
  verified Self-use mode, grid-connected state `2`, fresh electrical/fault/BMS
  evidence, exact mask/readback, authorization confirmations and immediate
  post-write readback.
* Restoring the captured original `0x1104=1` from a verified operational stop
  `0x1104=0` is recognized separately (`restoration_from_operational_stop`):
  - It **does not require operating state `2`**; state `2` is an apply-time
    precondition, not a valid requirement after an intentional power-off.
  - All other mandatory protections remain in force: short-lived owner
    authorization and exact scope/original binding, exact mask support,
    fresh pre-write and immediate post-write `0x1104` readback, verified
    Self-use/Passive mode readback, required electrical/fault/BMS freshness,
    fault coverage and BMS protection-word checks. If communication or any
    mandatory evidence becomes unavailable/stale while stopped, restoration
    fails closed rather than assuming remote availability.
  - Only the documented `RemoteShutdown` fault 162 is excluded from the
    restoration fault blocker, and only for this specific stopped-state
    `0→1` restoration while no other active/unmapped fault bit is present.
    Any other active/unmapped fault bit or BMS protection bit still blocks.
  - If RS485 communication or required fault/BMS/electrical evidence becomes
    unavailable/stale while stopped, remote restoration fails closed. Use the
    independent local LCD Switch On procedure and independent electrical
    shutdown; do not blindly retry commands.
* Standalone recovery (`command/recovery.py`) uses the same stopped-state
  `0x1104` restore preflight. When only remote on/off changed and the captured
  original is power-on, unchanged schedule/mode preflights that assume
  grid-connected state `2` are not required for the power-on recovery step;
  they remain in normal recovery when actual schedule/mode restoration is
  required.
* Software restoration is not an electrical isolation or an independent
  shutdown mechanism.

## 3. Gateway deployment status (read-only interval and exact write rule deployed)

Before this increment the gateway had 5 command rules
(`0x1038/1 {0,1}`, `0x1105/5`, `0x1110/1 {0,3}`, `0x1187/6`, `0x1023/2
feed_in_limit`) and 34 read intervals. The read-only interval was deployed on
2026-12-18T18:14:38Z (35 read intervals, 5 rules), with evidence in
`~/.config/ari-sofar-gateway/remote-on-off-read-20261218T180640Z/`.

On 2026-12-18T18:22:24Z the exact reviewed FC16 rule and matching source patch
were deployed from the owner-approved preparations. The deployment directory
`~/.config/ari-sofar-gateway/remote-on-off-write-deploy-20261218T182224Z/`
contains the current 35-interval/5-rule config backup, prior `config.py`
backup, proposed config/source, diffs, checksums, staged validation output and
`rollback.sh`. The earlier preparation directory
`remote-on-off-write-prep-20261218T181128Z/` remains untouched as the review
artifact. The applied gateway diff is only:

```toml
# Remote on/off 0x1104/1 reviewed power off=0 / power on=1 FC16 rule.
[[command.rules]]
register_address = 0x1104
width = 1
function_code = 16
allowed_values = [0, 1]
```

and the source diff adds `(0x1104, 1, 16): (0, 1)` to
`REVIEWED_COMMAND_RULES` plus the validation message update. Verified after
restart:

* Authenticated `/v1/status`: gateway reachable; **exactly 6 command rules** —
  existing `0x1023/2`, `0x1038/1 {0,1}`, `0x1105/5`, `0x1110/1 {0,3}`,
  `0x1187/6` all preserved plus exact `0x1104/1 {0,1}` (`register_address=4356`,
  `width=1`, `function_code=16`, `allowed_values=[0,1]`).
* **35 read intervals** unchanged, serial parameters identical, no quarantine,
  no last failure. Monitor reports ARI gateway capability
  `verified_supported`, explicit `remote_on_off` opt-in `available=true`,
  `gateway_rule_verified=true`.
* No physical Modbus write occurred. Rollback via the deploy directory's
  `rollback.sh` restores the 35-interval/5-rule config and prior source, then
  restarts the gateway; it does not require any physical write.

## 4. Concise supervised operator commissioning procedure (ARI only)

**Postponed:** do not run the supervised physical sequence until independent
local LCD recovery is available again. The gateway rule remains deployed but
uncommissioned; no physical write may be attempted while recovery is
unavailable.

**Preconditions / NO-GO resolution:** The gateway write rule is deployed and
verified read-only (`verified_supported`, explicit opt-in available); fresh
persisted and immediate pre-write `0x1104` readback is `[1]` (power on); ARI
`inverter_home` `V120005`/`01.36`, channel `inverter_1`, slave `1`; verified
Self-use `0x1110=0` and grid-connected state `2`; fresh electrical/fault/BMS/
mask evidence; `remote1_mask` valid/supporting; **independent electrical
shutdown/isolation ready** and the on-site operator has confirmed the local
LCD recovery path is currently available. Never treat `0x1104=0` as electrical
isolation.

1. **Authorize:** create a short-lived owner-only authorization with explicit
   `remote_on_off` opt-in and exact `0x1104/1 {0,1}` scope, bounded commands
   and time, `operator_on_site=true`, `independent_shutdown_ready=true`,
   `explicit_write_authorization=true`. Start one session; captured original
   must be `0x1104=1`.
2. **Apply one bounded stop:** propose only `remote_on_off=0`, review exact
   FC16 `[0]`, apply once via the viewer. Verify gateway ACK and immediate
   FC03 readback `[0]` (`verified_readback`), then observe operating state,
   PCC/inverter/battery/PV/DC-bus/fault/BMS and whether RS485 communication
   remains available over the bounded hold. Record first response/settling
   separately from readback.
3. **Restore original power-on:** use Restore & finish (or exact `[1]`
   restoration under the same session/authorization). Require immediate
   readback `[1]`; observe recovery/start behavior. If remote communication is
   unavailable or restore preflight blocks, do **not** retry blindly: use the
   independent local LCD `Advanced Settings - Switch On/Off - Switch On` path
   and independent electrical shutdown as needed; record the exact outcome.
4. **Finish and verify:** session ended after physical restoration, audit chain
   verified, authorization revoked/deleted, no unresolved/uncertain write,
   fresh readback original `[1]`. Keep Labor untouched.

**Abort conditions:** missing/invalid/expired authorization or confirmations;
gateway rule/identity mismatch or busy/timeout/uncertain outcome; fresh
pre-write readback not `[1]`; operating mode not Self-use or state not `2` for
apply; missing/stale required measurements or fault/BMS evidence; active or
unknown fault bits (except documented RemoteShutdown 162 during stopped
power-on restore as specified above); BMS protection bits; post-write
readback mismatch; unexpected electrical/protection/BMS behavior; loss of
communication with no safe remote restore; operator stop. No automatic retry.

## 5. Remaining blockers before supervised physical commissioning

Gateway write-rule and read-only acquisition blockers are resolved: six exact
rules and 35 read intervals are deployed and verified, capability is
`verified_supported`, and explicit `remote_on_off` opt-in is available.
Supervised commissioning is currently **postponed**: independent local LCD
recovery is unavailable, so no physical write may be attempted and the
commissioning procedure remains on hold.

1. **Fresh physical readback evidence:** current candidate10 acquisition at
   `2026-12-18T18:23:28Z` returned `[1]`. Fresh preflight acquisition and
   immediate pre-write readback remain mandatory immediately before
   authorization/apply; any changed/ambiguous/stale value blocks.
2. **Manufacturer documentation does not guarantee RS485/remote restart while
   stopped**; local LCD recovery and independent electrical shutdown must be
   physically available; unknown remote-stop behavior remains a supervised
   commissioning risk, not an assumed capability.
3. **V120005/01.36 FC16 acceptance and the V1.22 `0x10A5` write-address typo**
   remain to be demonstrated by the supervised single write/readback; no
   automatic retry or broad write permission exists.
4. **No physical commissioning yet:** the control remains uncommissioned with
   `physical_readback_complete=true` but `physical_commissioning_completed=false`;
   explicit short-lived owner authorization with `remote_on_off` opt-in is
   still required for every session.

## 6. Completed ARI commissioning evidence (2026-12-19, read-only audit review)

* Session `90fd69d8-8db6-4225-b5bb-5f31e8318bfa`:
  `2026-12-19T08:24:46.545870Z` → `08:26:43.298267Z`, status
  `ended_after_physical_restoration`; original/final verified values match
  across all 17 fields; recovery snapshot `3e0c7dc4-dac4-4771-8a97-f9acde072326`
  records `remote_on_off_used=true`; no active authorization or unresolved
  restoration.
* `0x1104` stop `1→0`, `08:25:56.074456Z`: request
  `01 10 11 04 00 01 02 00 00 A6 D5`, ACK response
  `01 10 11 04 00 01 45 34`, immediate FC03 readback `[0]`, match `true`.
* `0x1104` restore `0→1`, `08:26:43.058543Z`: request
  `01 10 11 04 00 01 02 00 01 67 15`, ACK response
  `01 10 11 04 00 01 45 34`, immediate FC03 readback `[1]`, match `true`;
  restoration verified, no uncertain write.
* During the stopped interval persisted cycles remained `success` and fresh
  fault/BMS/mode auxiliary reads succeeded, confirming RS485 availability.
* Fault 162 `RemoteShutdown` (word 11, `0x040F` bit 1) was active only while
  stopped (`08:25:57.965Z`–`08:26:34.834Z`) and fault words read zero after
  restore (`08:26:44.837Z`); no unknown active faults appeared.
* Operating state `2 → 0` while stopped, then `1` after restore and back to
  grid-connected `2` at `08:26:53.195Z`; conversion resumed afterward.
* **Signed AC LOAD/EPS persistence during shutdown:** persisted production
  measurements contain 44 samples of each signed LOAD channel during the
  `0x1104=0` interval (`08:25:56.074Z`–`08:26:43.058Z`). Values remained
  positive and available without interruption while the inverter was
  operationally stopped:
  - **Total (`0x0504`):** 44 samples, **160–170 W** (raw words `[16]`–`[17]`,
    e.g. `170 W / [17]` at `08:25:56.961Z` and `160 W / [16]` at
    `08:26:38.907Z`).
  - **L1 (`0x050C`):** 44 samples, **60–80 W** (raw `[6]`–`[8]`, first
    `60 W` at `08:25:57.023Z`, peak `80 W` at `08:26:09.856Z`).
  - **L2 (`0x0514`):** 44 samples, **0 W** throughout (raw `[0]`).
  - **L3 (`0x051C`):** 44 samples, **90–110 W** (raw `[9]`–`[11]`, first
    `110 W` at `08:25:57.149Z`, low `90–100 W` while stopped).
  All observed signed LOAD values were non-negative during this shutdown
  window (no negative/feedback samples); the measured total stayed around
  `160–170 W` while inverter AC conversion dropped to `0 W`, consistent with
  an externally/grid-fed AC LOAD/EPS circuit rather than an inverter-backed
  output. The local sign convention remains preserved as reported and not
  independently validated; LOAD raw values were not altered or fabricated.
* Device-specific evidence entry
  `ari-remote-on-off-0x1104_1-2026-12-19` is now in
  `CONTROL_COMMISSIONING_EVIDENCE`; Remote on/off is exposed as a commissioned
  ARI Self-use control while retaining explicit opt-in authorization,
  not-electrical-isolation labeling and all existing fault/BMS protections.
