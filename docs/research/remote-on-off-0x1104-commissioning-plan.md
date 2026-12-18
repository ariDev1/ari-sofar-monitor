# Remote on/off `0x1104/1` — commissioning readiness, restoration review and gateway deployment plan

Status: 2026-12-18, branch `research/external-energy-management`. This is a
**preparation and read-only evidence** increment. No physical Modbus write was
performed. The reviewed gateway **write** rule for `0x1104/1` is prepared but
**not deployed and requires Rene's explicit approval before deployment**.
Labor remains read-only/autonomous and no viewer layout changes were made.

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
  `18:16:51.012929Z`, FC03 latency `53.64 ms`): outcome `success`, raw words
  `[1]`, decoded U16 value `1` (`power_on`, enum interpretation), unit `mode`,
  `semantic_status=documented_unverified`. Earlier candidate10 cycles at
  `18:16:29.983Z` and `18:16:39.988Z` also returned `[1]` successfully.
* **Control API:** `remote_on_off_control.actual = 1`,
  `actual_raw_words = [1]`, `physical_readback_complete = true`;
  gateway write capability remains `available = false` / `rule_missing`
  (`deployed_gateway_command_rule_missing`) because the `0x1104` write rule is
  intentionally not deployed. No active authorization or session exists; Labor
  remains online/read-only with candidate8 and no `remote_on_off` plan.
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

## 3. Gateway deployment status (read-only applied; write permission NOT deployed)

Before this increment the gateway had 5 command rules
(`0x1038/1 {0,1}`, `0x1105/5`, `0x1110/1 {0,3}`, `0x1187/6`, `0x1023/2
feed_in_limit`) and 34 read intervals. The read-only proposal (35 read
intervals; still 5 command rules) was applied and verified on
2026-12-18T18:14:38Z; backup, diff, checksum and validation evidence are in
the owner-only `~/.config/ari-sofar-gateway/remote-on-off-read-20261218T180640Z/`
directory on Omarchy. The full write-capable proposal, source patch, backup of
the deployed source/config, diff and staged validation output are retained
separately in the owner-only
`~/.config/ari-sofar-gateway/remote-on-off-write-prep-20261218T181128Z/`
directory; **that write-capable directory was not applied**, and no gateway
write permission is deployed.

### Prepared full config change (NOT APPLIED)

Preserve all five existing `[[command.rules]]` unchanged and append only:

```toml
# Remote on/off 0x1104/1 read-only acquisition interval (reviewed; FC03 only).
[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x1104
quantity = 1

# Remote on/off 0x1104/1 reviewed power off=0 / power on=1 FC16 rule.
[[command.rules]]
register_address = 0x1104
width = 1
function_code = 16
allowed_values = [0, 1]
```

Deployment also requires the exact reviewed gateway source update for
`config.py`: add `(0x1104, 1, 16): (0, 1)` to `REVIEWED_COMMAND_RULES` and
extend the validation error message. No other gateway source behavior changes.
The production Omarchy source currently predates this rule and would reject
it until that exact file is updated.

### Backup, validation and rollback procedure (for after explicit approval)

Before deployment, on Omarchy:

1. Create an owner-only timestamped directory under
   `~/.config/ari-sofar-gateway/remote-on-off-write-<UTC>/`.
2. Copy `gateway.toml` to `gateway.toml.before`; record `before.sha256`;
   back up `src/ari_sofar/gateway/config.py` too.
3. Write `gateway.toml.proposed` containing the current five rules plus exact
   `0x1104/1` rule and the already-present 35 read intervals; diff and
   validate with the **updated** gateway source:
   `ari-sofar-gateway --config .../gateway.toml.proposed --check`.
4. Apply atomically (owner-only temp file in same directory, `chmod 600`,
   rename), restart `ari-sofar-gateway.service`, and verify authenticated
   `GET /v1/status`: exactly 6 command rules including exact `0x1104/1
   {0,1}`, five prior rules preserved, 35 allowlist intervals, serial
   parameters/tokens unchanged, not quarantined, and monitor acquisition
   resumed. Gateway status does not itself perform a register read/write.
5. Rollback if validation/restart/status fails: restore
   `gateway.toml.before` and the prior `config.py`, restart
   `ari-sofar-gateway.service`, verify the original 5 rules/35 intervals and
   monitor acquisition. Gateway rollback does not require any physical write.

## 4. Concise supervised operator commissioning procedure (ARI only)

**Preconditions / NO-GO resolution:** Rene explicitly approves and deploys the
gateway write rule; fresh persisted and immediate pre-write `0x1104` readback
is `[1]` (power on); ARI `inverter_home` `V120005`/`01.36`, channel
`inverter_1`, slave `1`; verified Self-use `0x1110=0` and grid-connected state
`2`; fresh electrical/fault/BMS/mask evidence; `remote1_mask` valid/supporting;
**independent electrical shutdown/isolation ready** and the on-site operator
has confirmed the local LCD recovery path. Never treat `0x1104=0` as
electrical isolation.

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

## 5. Blockers before supervised physical commissioning

1. **Gateway write rule + matching gateway `config.py` not yet deployed** —
   awaiting Rene's explicit approval. Production gateway currently has the
   read-only `0x1104/1` interval (35 read intervals) and only the original five
   write rules, so viewer authorization opt-in remains unavailable. The
   prepared write-capable config is validated against the exact patched gateway
   source only in a temporary staged copy.
2. **Fresh physical readback evidence:** current candidate10 acquisition at
   `2026-12-18T18:16:51Z` returned `[1]`. Fresh preflight acquisition and
   immediate pre-write readback remain mandatory immediately before
   authorization/apply; any changed/ambiguous/stale value blocks.
3. **Manufacturer documentation does not guarantee RS485/remote restart while
   stopped**; local LCD recovery and independent electrical shutdown must be
   physically available; unknown remote-stop behavior remains a supervised
   commissioning risk, not an assumed capability.
4. **V120005/01.36 FC16 acceptance and the V1.22 `0x10A5` write-address typo**
   remain to be demonstrated by the supervised single write/readback; no
   automatic retry or broad write permission exists.
