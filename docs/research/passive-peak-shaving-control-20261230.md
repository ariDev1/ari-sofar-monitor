# Passive feed-in, remote power-block and Peak Shaving control experiments — 2026-12-30

Status: **record of code changes, guarded live home experiments and Labor
degradation findings.** This note separates what was physically verified,
what was verified as accepted-but-not-effective, and what remains untested.
No credentials, tokens, private configs or raw private evidence are included.

## 1. Scope of the work

The autonomous EMS controller/gateway path was extended beyond the original
Fixed Passive mode/schedule pair so the same reviewed control primitives are
available to autonomous regulation and restoration:

- Added authorization scopes:
  - `feed_in_limit` — `0x1023/2`, FC16, bounds
    `feed_in_limitation_mode [0,1]` / `feed_in_power_limit_w [0,500]`
  - `remote_power_block` — `0x1105/5`, FC16, bounds for flags, active
    export/import limits, reactive-power setting and power-factor setting
  - `peak_shaving_thresholds` — `0x1130/4`, FC16, bounds
    `threshold_1_w [100,65535]` / `threshold_2_w [100,65535]`
- Extended `operating_mode` (`0x1110/1`) authorization `allowed_values` from
  `[0,3]` to `[0,3,4]` (mode 4 = Peak Shaving).
- Added guarded controller actions following the existing action pattern:
  - `apply-feed-in-limit` / `restore-feed-in-limit`
  - `apply-power-factor` / `restore-power-factor`
  - `apply-peak-shaving-thresholds` / `restore-peak-shaving-thresholds`
  - `set-operating-mode` / `restore-operating-mode`
- Each action uses fresh direct FC03 readback before/after the write, independent
  restoration state, fail-closed refusal when preflight/ownership/readback fails,
  and unresolved-write/no-retry behavior. Stop & Restore integrates the
  independent obligations while preserving the captured passive original
  snapshot.

Relevant implementation commits on `feature/autonomous-ems-controller`:
`de372ed` (peak-shaving scope/actions), `eaa11a7` (mode 4 allowed in
controller/gateway), `546ce9f` (guarded set/restore operating-mode actions),
`d676173` (bounded read-only retry), and `fd827cc` (device-refused Modbus 0x03
stable degraded limitation).

## 2. Gateway autonomous rules and per-credential restriction

The gateway command model has an explicit `manual_control` rule set in
`gateway.toml` and an `autonomous_control` rule set derived by
`GatewayCommandConfig.autonomous_rule_for` / `autonomous_rules` in
`gateway/config.py`. The two credentials are deliberately distinct: the
autonomous credential is restricted to the reviewed autonomous subset and
cannot use rules that are only configured for manual operation.

Previously the autonomous derivation hardcoded only `0x1110/1` (values
`{0,3}`) and `0x1187/6`; other manual rules were not available to the
autonomous credential even if present in configuration. The current code
advertises the five autonomous rules:

- `0x1110/1` — single U16, allowed values `[0,3,4]`
- `0x1187/6` — passive schedule with reviewed bounds and `require_blo_le_bup`
- `0x1023/2` — feed-in limitation
- `0x1105/5` — remote power block
- `0x1130/4` — Peak Shaving thresholds

Both the Workstation/Home and Labor gateways were verified to expose this full
autonomous rule set and the corresponding manual command rules. Labor's
gateway additionally needed the missing `0x1130/4` manual `[[command.rules]]`
block; its read allowlist already contained `0x1130/4`.

## 3. Home physical experiments (inverter_home)

Hardware/identity: `inverter_home`, HYD 10KTL-3PH, firmware `V120005`,
protocol `01.36`. All physical writes were performed only through the guarded
EMS controller actions/authorized gateway path, with fresh readback and
restoration; the passive schedule/original restoration obligation was preserved.

### 3.1 Feed-in limitation `0x1023/2` — verified accepted, not physically effective in Passive

- Written in Passive mode (`0x1110=3`):
  `0x1023/2 = [1, 1]` (mode 1, 100 W).
- Readback: verified `[1, 1]`.
- Physical observation: no energy-flow change was observed under the tested
  conditions.
- Restored to `[0, 0]`, readback verified.
- Classification: **verified accepted/readback-verified, not physically
  effective in the tested Passive-mode experiment**.

### 3.2 Power factor / remote power block `0x1105/5` — physically verified in Passive

- Written in Passive mode (`0x1110=3`):
  `0x1105/5 = [6, 1000, 1000, 0, 95]`
  - flags `6` = reactive enable + PF mode
  - PF setting `95` = 0.95 p.u.
- Readback: verified `[6, 1000, 1000, 0, 95]`.
- Physical observation: `+20 var` on inverter AC was observed after the write.
- Restored to `[0, 1000, 1000, 0, 100]`, readback verified.
- Classification: **physically verified** (PF/reactive mode change observed in
  Passive mode).

### 3.3 Peak Shaving thresholds `0x1130/4` and mode 4 — control path verified, physical effect untested

- The guarded threshold control path was built and authorized.
- Live threshold value before the experiment: `0x1130/4 = [0, 100, 0, 100]`.
- Peak Shaving thresholds were not changed during the mode-4 physical test.
- Mode 4 (`0x1110=4`) was set through the guarded `set-operating-mode` action,
  verified by direct readback, observed on site, and restored to mode 3 with
  `restore-operating-mode`; the six-word passive schedule remained
  `[0, 0, 0, 100, 0, 400]` and was not rewritten by the mode change.
- Classification:
  - **Mode 4 set/readback/restore is physically verified.**
  - **Peak Shaving threshold physical effect is untested**: there was no load
    on the inverter output to exercise the Peak Shaving energy-flow response.
    No claim of physical Peak Shaving effectiveness is made.

## 4. Reliability fixes

### 4.1 Bounded read-only retry for transient gateway/serial collisions (`d676173`)

Direct read paths used by apply/restore actions and supervision preflight were
single-attempt reads and treated `gateway_busy`, HTTP 503 or transient
gateway-session inconsistencies as hard read failures. Repeated live incidents
showed writes succeeding but post-write readback colliding with local
acquisition, and gateway restarts producing brief read blips.

Implemented:

- Bounded read-only retry (3 attempts, 150 ms then 250 ms backoff) in the shared
  read clients (`GatewayReadClient`, `SnapshotReadClient`,
  `LocalAcquisitionReadClient`) and `_read_single`.
- Snapshot preflight retries the whole coherent snapshot when failed block
  categories are transient; cached snapshots are discarded between retries.
- Refusals such as `register_not_allowed` and genuine protocol/auth errors are
  not retried.
- Writes remain single-attempt and are never retried.

### 4.2 Device-refused Modbus exception 0x03 blocks (`fd827cc`)

On Labor the inverter rejected `0x9000/4` (BMS system mask) with FC03 Modbus
exception `0x03` (illegal data value; raw response bytes
`01 83 03 01 31`), causing every acquisition cycle to be counted as failed,
mask invalidation, controller communication lost/restored flapping and
repeated gateway/Viewer failure logs.

Implemented:

- Modbus exception `0x03` on an allowlisted block is recorded as
  `outcome: device_refused` with raw failure evidence and a 60 s per-block
  cooldown.
- Refused blocks are not FC03-polled every cycle; they are re-probed after
  cooldown expiry.
- Device refusal does not invalidate unrelated masks or fail the whole cycle as
  a communication failure. Snapshots distinguish `complete_success`,
  `degraded` and `communication_failure`; device-refused blocks are stable
  degraded limitations (e.g. `bms_system_mask_device_refused_0x03`).
- Controller communication becomes stable `degraded` with
  `consecutive_failures=0` rather than lost/restored flapping; Viewer backend
  reports a stable degraded warning while other blocks remain fresh.
- Fail-closed safety is preserved: a device-refused mandatory BMS mask still
  blocks start/active-regulation preflight.

## 5. Labor current state (inverter_lab)

Hardware/identity: `inverter_lab`, V112351, protocol `01.08`.

Observed condition since `2026-12-30T15:26Z`:

- The inverter rejects FC03 reads of `0x9000/4` (`bms_system_mask`) and
  `0x9016/2` (`bms_alarms`) with Modbus exception `0x03` (illegal data value,
  raw bytes `01 83 03 01 31`). Gateway journal showed the onset at
  `15:26:07Z` for `0x9000/4` and continuous retries until the device-refused
  cooldown fix was deployed.
- The ordinary battery status block `0x0604/6` remains readable/fresh but
  reports near-zero values: `1.3 V`, `0 A`, `0% SOC`, `0% SOH`, `0 °C`.
  BMS realtime/alarms/version blocks are withheld because the BMS system mask
  is unavailable.
- Toshi was aligned to the current software (`fd827cc`) with the gateway
  `0x1130/4` command rule, five-scope authorization grant
  (`operating_mode [0,3,4]`, `passive_schedule`, `feed_in_limit`,
  `remote_power_block`, `peak_shaving_thresholds`) and stable degraded local
  acquisition/controller status.
- Controller state is `monitoring` (`restored_and_stopped`),
  `authorization.valid=true`, `restoration_required=false`,
  `unresolved_write=null`, `write_count_boot=9`, communication stable
  `degraded` with `consecutive_failures=0`; `start` remains blocked by BMS
  preflight (`preflight_blocked`) until the inverter BMS reply is restored.
- Labor is software-symmetric with Home for the new scopes/rules/actions and
  reliability behavior, but no home hardware writes or Omarchy service changes
  were made as part of the Labor deployment.

## 6. Verification classification summary

| Item | Status |
|---|---|
| Feed-in limitation `0x1023/2 = [1,1]` in Passive | **Verified accepted/readback; no physical energy-flow effect observed** |
| Power factor `0x1105/5 = [6,1000,1000,0,95]` in Passive | **Physically verified (+20 var on inverter AC)** |
| Mode 4 `0x1110=4` set/restore, schedule untouched | **Physically verified via readback and on-site observation; no load-side Peak Shaving effect test** |
| Peak Shaving thresholds `0x1130/4` | **Control path implemented/authorized; live value `[0,100,0,100]`; physical effect untested** |
| Bounded read-only retry | **Implemented/tested; writes never retried** |
| Device-refused Modbus `0x03` cooldown/degraded status | **Implemented/tested and deployed; Labor BMS preflight still blocks start** |
