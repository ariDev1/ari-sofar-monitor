# ARI PCU telemetry: read-only validation and corrected remote measurement (2026-12-25)

Status: **completed two-stage read-only validation.** Stage 1 rejected the
firmware-derived candidate mapping at the inspected addresses and found a
consistent `+0x000D` displacement to the manufacturer-documented PCU block.
Stage 2 used the corrected manufacturer-documented FC03 registers and obtained
fresh PCU state/temperature and electrical responses. The PCU low-side power
word is **`0` (0.0 W)**, while adjacent inverter/BMS telemetry reports **100 W**
battery charging; the two are **not reconciled** and the PCU module's aggregate
scope remains unresolved. ARI only; Labor (`V112351`, gateway `18081`) was not
contacted or changed. Raw evidence stays owner-only under
`.private-evidence/pcu-candidate-read-20261225T194553Z/` (stage 1) and
`.private-evidence/pcu-corrected-read-20261225T2000Z/` (stage 2), ignored by
Git.

## Scope, authorization and preserved state

* Target: ARI `V120005/01.36`, channel `inverter_1`, slave 1.
* Approved read order: `0x6044/1 -> 0x6013/3 -> 0x601F/4 -> 0x6044/1`.
* Passive profile preserved throughout: desired/actual mode **3**, Gdes **0 W**,
  Blo **100 W**, Bup **400 W**, timeout **0 s**, timeout action **0**.
* No register writes (including no selector write), no direct serial access, no
  competing RS485 owner, no firmware update, no uncontrolled scan, no Viewer
  implementation, no full regression suite.
* The gateway allowlist change was limited to the three approved slave-1
  intervals (`0x6044/1`, `0x6013/3`, `0x601F/4`), and the gateway was restarted
  once under the approved controlled maintenance step.
* Original Passive snapshot digest
  `3c27c8a2cfbfd74d7e6b91f0bdda3597b09ffb5ac14ff03566a188a8a982f39e`
  remains present. Restoration obligation is preserved as
  `restoration_required=true`, `restoration_verified=false`; no restoration was
  performed.
* `write_count_boot` stayed **7** across deployment, restart, reads and final
  confirmation. Gateway command-write counters remained zero.

## Protocol documentation and function code

Reviewed:

* SOFAR HYD/G3 Modbus Protocol V1.39 PDF, section 5.8.1 “PCU Information data
  address” (pages 84–85) and section 5.8.2 “PCU Configuration parameter
  address” (page 86).
* SOFAR G3 Modbus Protocol English V1.22 workbook, sheet `Address Description`,
  rows 761–798 (PCU area `0x6000–0x607F`).
* Existing repository research on the ARI/Labor PCU/BMS firmware and BMS/PCU
  telemetry boundaries (for example
  [ari-firmware-inventory-and-v112351-migration-assessment](ari-firmware-inventory-and-v112351-migration-assessment.md)
  and
  [ari-labor-internal-power-regulation-dc-bus](ari-labor-internal-power-regulation-dc-bus.md)).
  No existing repository document containing the exact firmware-derived PCU
  table was found; it is treated here as the experimental candidate supplied
  for this validation.

`0x6000–0x607F` is the PCU data area in the manufacturer documentation. The
PCU information registers are documented read-only (`RO`), and the existing
gateway exposes FC03 holding-register reads
(`POST /v1/read-holding-registers`). **FC03 is therefore the appropriate
external read function code**; all four reads returned valid FC03 responses.
FC04 was not required and was not tested.

### Manufacturer definitions versus observed words

| Address(es) | Manufacturer documentation (V1.22 / V1.39) | Raw word(s) read | Documented interpretation | Candidate firmware mapping / plausibility check |
|---:|---|---|---|---|
| `0x6044` | `PCU_Inquire` / PCU query control word, `U16`, RW, range `[1, 32]`; selects PCU module 1–32 | `[1]` before and after (`0x0001`) | PCU module 1 selected; unchanged by reads | “Selected battery module, one-based” = 1: consistent with the selector readback, but it is a PCU selector, not a measurement |
| `0x6013`–`0x6015` | Within `0x6011–0x601A`, PCU serial number, ASCII; V1.22 example `0x5043` = `"PC"` (high byte first) | `[12855, 12338, 19253]` = `0x3237 0x3032 0x4B35` | ASCII substring `"2702K5"` (only six characters; not the full serial) | Claimed state/temps would decode to state `12855`, internal temp `12338 °C`, radiator temp `19253 °C`: physically impossible and clearly rejected |
| `0x601F` | V1.39: PCU protocol CAN version; V1.22: `PCU_Can2_Version`, `U16` | `[0]` | CAN version raw `0` (not an independently verified version string) | Claimed high voltage would be `0.0 V`; implausible against active ~100 W battery charging and observed ~677 V DC bus |
| `0x6020` | PCU module state, `U16`: `0` Update, `1` Check, `2` Normal, `3` Active, `4` Fault, `5` Permanent Fault | `[2]` | **Normal** (not Active, not fault) | Claimed low voltage would be `0.2 V`; implausible for the operating battery/DC bus |
| `0x6021` | Internal temperature of chassis, `U16`, scale 1 °C | `[21]` | **21 °C** | Claimed “current candidate” with unresolved scale: not independently supported |
| `0x6022` | Radiator temperature 1, `S16`, scale 1 °C | `[21]` | **21 °C** | Claimed low power `int16 × 10 W` would suggest ~210 W, inconsistent with inverter/BMS battery charging at 100 W and much more plausibly a 21 °C radiator reading |

Documented PCU electrical measurements exist at later addresses that were
**not** part of the approved sequence and were not read:

* `0x602C`: DC high-voltage side voltage, `U16 × 0.1 V`
* `0x602D`: DC low-voltage side voltage, `U16 × 0.1 V`
* `0x602E`: DC low-voltage side current, `S16 × 0.1 A`
* `0x602F`: DC low-voltage side power, `S16 × 0.01 kW` (10 W/LSB)

The candidate sequence read only `0x6013`, `0x6014`, `0x6015`, `0x601F`,
`0x6020`, `0x6021`, `0x6022` and the `0x6044` selector. It therefore did not
read any documented PCU low-side power register.

Notably, every candidate measurement address is exactly `0x000D` (13 registers)
below the corresponding manufacturer-documented position: `0x6013 -> 0x6020`
(state), `0x6014 -> 0x6021` (internal temperature), `0x6015 -> 0x6022`
(radiator temperature), `0x601F -> 0x602C` (high voltage), `0x6020 -> 0x602D`
(low voltage), `0x6021 -> 0x602E` (current), and `0x6022 -> 0x602F` (low
power). The raw words match the documented meanings at that shifted block, not
at the candidate addresses; this is consistent with an uncorrected internal
struct/index offset or an off-by-13 address translation in the firmware-derived
table, though the cause is unproven.

Freshness and module assignment: each response was a live serialized FC03
transaction (31–47 ms serial/gateway processing, no cached word), with request
and response timestamps preserved. `0x6044` read `1` before and after the block,
so the documented selector was on PCU module 1 throughout; no selector write
was made. Total PCU count (`0x6004`) and full PCU identity (`0x6010–0x601A`)
were not read, so this does not establish how many PCUs are present or identify
more than the serial substring returned at `0x6013–0x6015`.

## Gateway allowlist change and restart

Pre-change state (`.private-evidence/pcu-candidate-read-20261225T194553Z/remote-preflight.txt`):

* Gateway config SHA-256
  `e96872edcc06084b79082498a706704e0530d3dc9db3587ce8f789ef435f36df`,
  mode `0600`, allowlist count **69**, no `0x60xx` intervals.
* Backup: remote
  `/home/rene/.config/ari-sofar-gateway/backups/gateway.toml.20261225T194634Z.before-pcu-allowlist`
  and private local copy `gateway.toml.before`.

Approved minimal deployment (`.private-evidence/.../gateway-config-deployment.txt`):

* Added exactly three `[[channels.inverter_1.allowlist]]` intervals for slave 1:
  `0x6044/1`, `0x6013/3`, `0x601F/4` (69 -> **72** intervals).
* Post-change SHA-256
  `79790ab8a887e2930684abd085d02c41c635cf265269478e099918f7966be8d8`;
  atomic replacement, mode `0600`, gateway `--check` passed.
* Command write rules unchanged: `4131` (2, feed-in limit), `4152` (1),
  `4356` (1), `4357` (5, remote power block), `4368` (1), `4400` (4,
  peak-shaving thresholds), `4487` (6, passive schedule). Write-rule snapshots
  before/after are identical.
* Controlled `systemctl --user restart ari-sofar-gateway.service` at
  `2026-12-25T19:47:09.575170+00:00`. Gateway session changed from
  `bf0c164843c04699968a8495471c8c66` to
  `6c42628cfb154cf2a65d1fef581fda35`; gateway reachable, 72 intervals, not
  quarantined.
* Autonomous recovery verified by `19:47:16Z`: controller `active_regulation`,
  lease `a5b21aae0bfd4eac9c2973035dfad9db` reacquired under
  `autonomous_control` (owner `ems-autonomous:inverter_home:13`),
  `recovery_required=false`, authorization valid, `write_count_boot=7`, profile
  unchanged, original snapshot digest present.

## Rejected schema-validation attempts

Four initial POST attempts at `19:49:22–25Z` included a top-level `label` field
in addition to the allowed request fields. The gateway rejected them at schema
validation with **HTTP 400 `invalid_request`** and
`"Unsupported request field(s): label"` in 3.4–4.3 ms. They were not sent to
the serial channel. Raw request/response bodies and hex are preserved under
`candidate-sequence/`:

| Request ID | Local send (UTC) | HTTP |
|---|---|---:|
| `ari-pcu-20261225T194553Z-01-0x6044` | `19:49:22.269604` | 400 |
| `ari-pcu-20261225T194553Z-02-0x6013q3` | `19:49:23.252266` | 400 |
| `ari-pcu-20261225T194553Z-03-0x601Fq4` | `19:49:24.256774` | 400 |
| `ari-pcu-20261225T194553Z-04-0x6044` | `19:49:25.234657` | 400 |

Corrected requests used new unique request IDs and payloads containing only
`protocol`, `request_id`, `channel`, `slave_id`, `register_address`, `quantity`.

## Successful FC03 sequence

Executed at `19:49:56–19:50:00Z` through gateway session
`6c42628cfb154cf2a65d1fef581fda35`, slave 1, channel `inverter_1`
(`candidate-sequence-valid/`):

| Step | Request ID | Address / qty | Remote start -> response (UTC) | HTTP / status | Raw words (hex) | Serial / gateway ms |
|---:|---|---|---|---|---|---:|
| 1 | `ari-pcu-20261225T1950Z-01-0x6044` | `0x6044 / 1` | `19:49:56.105368` -> `19:49:56.144156` | 200 / `success` | `[1]` (`0x0001`) | 32.419 / 32.51 |
| 2 | `ari-pcu-20261225T1950Z-02-0x6013q3` | `0x6013 / 3` | `19:49:57.254226` -> `19:49:57.295947` | 200 / `success` | `[12855, 12338, 19253]` (`0x3237, 0x3032, 0x4B35`) | 34.289 / 34.333 |
| 3 | `ari-pcu-20261225T1950Z-03-0x601Fq4` | `0x601F / 4` | `19:49:58.263593` -> `19:49:58.315151` | 200 / `success` | `[0, 2, 21, 21]` (`0x0000, 0x0002, 0x0015, 0x0015`) | 47.134 / 47.24 |
| 4 | `ari-pcu-20261225T1950Z-04-0x6044` | `0x6044 / 1` | `19:49:58.520370` -> `19:49:58.558145` | 200 / `success` | `[1]` (`0x0001`) | 31.238 / 31.267 |

Selector consistency: `0x6044` returned `1` both before and after, with no
selector write. All four responses had `communication_outcome=success`, no
Modbus exception, and the gateway post-read status remained reachable with 72
intervals, no quarantine, and zero command writes.

## Simultaneous/adjacent battery and protection telemetry

The monitor and the diagnostic reads share one serialized RS485 channel, so the
battery/protection snapshots are **adjacent acquisition cycles**, not
electrically simultaneous samples. Raw block timestamps and values were
preserved for each cycle.

* Pre-read cycle `omarchy:inverter_home:98594` (battery block response
  `19:49:55.584480Z`): raw `[4012, 26, 10, 8, 68, 100]` = battery **401.2 V,
  +0.26 A, 100 W, 8 °C, SOC 68%, SOH 100%**; inverter operating state `2`.
* Around step 2: cycle `98595` battery response `19:49:56.591558Z` =
  **401.3 V, 0.26 A, 100 W, 8 °C, 68%, 100%**; cycle `98596` battery response
  `19:49:57.646195Z` = **401.5 V, 0.26 A, 100 W, 8 °C, 68%, 100%**.
* Around steps 3/4: cycle `98597` (`19:49:58.29Z`) battery block was rejected
  with `TransportGatewayBusyError: Serial channel has an active transaction`
  because the monitor's battery read overlapped our `0x601F/4` serial
  transaction; that cycle has no battery raw words. The next cycle `98598` at
  `19:49:59.579493Z` succeeded with raw `[4013, 26, 10, 8, 68, 100]` =
  **401.3 V, 0.26 A, 100 W, 8 °C, SOC 68%, SOH 100%**. The missing battery
  telemetry was a one-cycle serial-contention transient, not a write or a
  candidate-register effect.
* Protection/state raw blocks were unchanged in the surrounding successful
  cycles: all fault words `1–18` and `19–30` zero, BMS alarms `[4096, 0]`,
  battery current limits `[266, 1333]`, energy-storage mode `[3]`, passive
  schedule `[0, 0, 0, 100, 0, 400]`, timeout/action `[0, 0]`, operating state
  `[2]`.

## Post-sequence transient and recovery

The same serial contention caused a brief controller state transition rather
than an interruption of autonomous regulation:

* `19:49:59.244Z`: controller battery-status read hit `gateway_busy` (serial
  channel active transaction). Controller entered `communication_lost`,
  `active_regulation=false`, `recovery_required=true`, blockers
  `communication_unavailable:battery_status`,
  `battery_limit_voltage_unavailable`, `battery_telemetry_missing`.
  Ownership lease remained held/renewed (`a5b21aae0bfd4eac9c2973035dfad9db`) and
  `write_count_boot=7`.
* `19:50:01.108Z`: controller logged `communication_recovered`.
* `19:50:12.183Z`: controller logged `autonomous_communication_recovered`
  (`physical_transmission=false`, `writes_sent=0`, state
  `active_regulation`).
* Post-recovery confirmation (`post-read-recovery/` rounds 1–3 and final
  confirmation `19:53:14–15Z`): acquisition `online`, fresh cycle
  `omarchy:inverter_home:98793` success, controller `active_regulation` with
  reason `active_fixed_passive_verified_unchanged`, `recovery_required=false`,
  lease held/renewed, `restoration_required=true`,
  `restoration_verified=false`, `write_count_boot=7`, desired profile unchanged
  (3 / 0 / 100 / 400 / timeout 0 / action 0), battery 401.3 V / +0.26 A / 100 W /
  8 °C / SOC 68% / SOH 100%, and protection blocks unchanged.

## Stage 2: corrected manufacturer-documented validation (approved follow-up)

Evidence:
`.private-evidence/pcu-corrected-read-20261225T2000Z/` (deployment, restart,
and the `corrected-sequence-valid/` sequence).

### Corrected allowlist and single controlled restart

The two incorrect experimental intervals were replaced exactly; the selector
interval was retained:

* `0x6013/3` -> **`0x6020/3`** (PCU state, internal temperature, radiator 1
  temperature)
* `0x601F/4` -> **`0x602C/4`** (PCU high/low voltage, low current, low power)
* retained **`0x6044/1`** (PCU selector)

Config SHA-256 changed from
`79790ab8a887e2930684abd085d02c41c635cf265269478e099918f7966be8d8`
to `37f25b6dfbb6ad3046f57a42c200126954c9365dd02d432695b132f9e194ba04`;
backup
`/home/rene/.config/ari-sofar-gateway/backups/gateway.toml.20261225T200123Z.before-pcu-corrected`;
mode `0600`; allowlist count remained **72**; `--check` passed before and after
atomic replacement. Command write rules remained unchanged (`4131/2`,
`4152/1`, `4356/1`, `4357/5`, `4368/1`, `4400/4`, `4487/6`).

One controlled restart was performed at `2026-12-25T20:01:36.836645Z`
(`systemctl --user restart ari-sofar-gateway.service`, rc 0). The gateway
session changed from `6c42628cfb154cf2a65d1fef581fda35` to
`7c1445d586924df795e6952b178998b0` and reported reachable, 72 intervals, and
not quarantined. Acquisition was briefly offline while the gateway restarted
(cycle `99295` partial failure) and returned online by `20:01:44.5Z`. The
controller remained in `active_regulation`, reacquired lease
`ca3d881307e44b6c8f6b3ebbfd531fdd` at `20:01:44.559852Z` under
`autonomous_control` (`ems-autonomous:inverter_home:13`), and performed fresh
verification at `20:01:44.562Z`: `recovery_required=false`, `write_count_boot=7`,
Passive profile unchanged (3 / 0 / 100 / 400 / timeout 0 / action 0), original
snapshot digest present, and restoration obligation preserved
(`restoration_required=true`, `restoration_verified=false`).

### Signedness, scaling and units verified before decoding

Both V1.39 and V1.22 agree on the field declarations; raw words were preserved:

| Address | Field | Declared type / scale / unit | Raw | Decoded |
|---:|---|---|---:|---|
| `0x6020` | PCU module state | `U16`, enum (0 Update, 1 Check, 2 Normal, 3 Active, 4 Fault, 5 Permanent Fault) | `2` | **Normal** |
| `0x6021` | Internal chassis temperature | `U16`, scale `1`, `°C` | `21` | **21 °C** |
| `0x6022` | Radiator 1 temperature | `S16`/`I16`, scale `1`, `°C` | `21` | **+21 °C** |
| `0x602C` | DC high-voltage side voltage | `U16`, scale `0.1`, `V` | `3990` | **399.0 V** |
| `0x602D` | DC low-voltage side voltage | `U16`, scale `0.1`, `V` | `533` | **53.3 V** |
| `0x602E` | DC low-voltage side current | `S16`/`I16`, scale `0.1`, `A`; charging positive, discharging negative | `1` | **+0.1 A** (charging sign) |
| `0x602F` | DC low-voltage side power | `S16`/`I16`, scale `0.01`, `kW` (10 W/LSB); charging positive, discharging negative | `0` | **0.0 W** |

The V1.22 example strings contain apparent numeric typos for `0x602E`
(`0xFFAF`/5.1 A) and `0x602F` (`0x0F8C5`/1851 W); the declared types, scales and
sign conventions agree with V1.39, whose examples are internally consistent
(`0xFFCD` = −5.1 A; `0xF8C5` = −18.51 kW). Decoding here follows the declared
type/scale and keeps the raw signed/unsigned words.

### Coordinated FC03 reads and raw responses

Reads were issued through the persistent existing gateway session only during
monitor idle gaps after a successful acquisition cycle and inside the ~10 s
window after a controller verification poll. Every surrounding monitor cycle and
battery block succeeded; the gateway recorded **0 busy rejections, 0 recovery
rejections, 0 failed requests and 0 command-write requests** by the final
confirmation (`20:05:15Z`), and the controller's `last_failure_at` remained the
older `19:49:59.244Z` (no new communication failure).

| Step | Request ID | Address/qty | Local send (UTC) | Remote response (UTC) | Raw words | Serial / gateway ms |
|---:|---|---|---|---|---|---:|
| 1 | `ari-pcu-corrected-20261225T2004Z-01-0x6044` | `0x6044/1` | `20:04:08.646773` | `20:04:08.648597` -> `20:04:08.700920` | `[1]` | 35.356 / 35.385 |
| 2 | `ari-pcu-corrected-20261225T2004Z-02-0x6020q3` | `0x6020/3` | `20:04:11.625088` | `20:04:11.627259` -> `20:04:11.673673` | `[2, 21, 21]` | 40.681 / 40.783 |
| 3 | `ari-pcu-corrected-20261225T2004Z-03-0x602Cq4` | `0x602C/4` | `20:04:13.584472` | `20:04:13.586033` -> `20:04:13.635991` | `[3990, 533, 1, 0]` | 44.936 / 45.039 |
| 4 | `ari-pcu-corrected-20261225T2004Z-04-0x6044` | `0x6044/1` | `20:04:22.588180` | `20:04:22.591496` -> `20:04:22.647980` | `[1]` | 53.008 / 53.118 |

All four returned HTTP 200 `success`, `communication_outcome=success`, no
Modbus exception. Selector `0x6044` returned `1` before and after, confirming
no selector change. Individual request latency was 52–63 ms end-to-end locally;
monitor idle margins were 0.199–0.278 s before the next 1 s cycle start.

### Comparison with adjacent inverter, BMS and protection telemetry

* Adjacent battery block (0x0604/6) across the four reads: voltage **401.1–401.6 V**
  (raw 4011–4016), current **+0.25–+0.26 A** (raw 25–26), power **100 W**
  (raw 10), temperature **8 °C**, SOC **68%**, SOH **100%**. Protection/state
  raw blocks were unchanged: fault words 1–18 and 19–30 all zero, BMS alarms
  `[4096, 0]`, current limits `[266, 1333]`, energy-storage mode `[3]`, passive
  schedule `[0, 0, 0, 100, 0, 400]`, timeout/action `[0, 0]`, operating state
  `[2]`.
* PCU state was **Normal (`2`)**; PCU chassis and radiator temperatures were
  **21 °C / 21 °C**, versus battery 8 °C. PCU high-voltage side read **399.0 V**,
  within ~0.5–0.6 % of the inverter battery-interface voltage (401.1–401.6 V),
  and distinct from the inverter DC bus (~679 V in the pre-read snapshot).
* The served BMS realtime block (`0x900E/8`) remained constant at raw
  `[74, 533, 1, 80, 75, 100, 0, 0]`: its voltage/current words (`533`, `1`) and
  PCU low-side voltage/current raw words (`533`, `1`) are identical. Under the
  documented 0.1 V / 0.1 A scales both decode as **53.3 V / +0.1 A** (BMS
  total-voltage/current scope and scaling remain historically unverified).
  This is consistent with PCU module 1's low side referencing the served 53.3 V
  BMS branch rather than the 401 V inverter battery interface; it does not prove
  the internal topology.
* **Power comparison:** PCU low-side power is raw `0` = **0.0 W** (10 W/LSB).
  The nominal product of its decoded low-side V×I is 53.3 V × 0.1 A ≈ **5.3 W**,
  which can quantize to 0 W at 10 W/LSB and is internally consistent with raw 0;
  it is not the inverter/BMS **100 W** battery charging power (401.4 V × 0.26 A
  ≈ 104 W, power word 100 W). The PCU low-side measurement therefore **does not
  reconcile with the inverter battery charging power**. Whether this reflects
  module-1-only versus aggregate scope, architecture/measurement point, current
  quantization, or another unresolved factor cannot be decided from this
  sequence: `0x6004` (total PCUs online) and `0x6010–0x601A` (full PCU identity)
  were not read.

### Final confirmation

At `20:05:10–15Z`: monitor cycle `99508` success and acquisition `online`;
controller `active_regulation`, `recovery_required=false`,
`write_count_boot=7`, lease `ca3d881307e44b6c8f6b3ebbfd531fdd` held/renewed,
authorization valid, profile and restoration obligation preserved; battery
401.1 V / +0.26 A / 100 W / 8 °C / SOC 68% / SOH 100%; protection unchanged;
gateway session `7c1445d586924df795e6952b178998b0` reachable with 72 intervals,
not quarantined, 2299/2299 requests successful, 0 busy rejections, 0 failed, and
0 command-write requests.

## Conclusion and claim boundary

1. **External accessibility and corrected addresses:** FC03 through the existing
   gateway is confirmed for the manufacturer-documented PCU information block
   (`0x6020/3`, `0x602C/4`) and selector (`0x6044/1`). The original
   firmware-derived mapping (`0x6013/0x6014/0x6015` state/temperatures,
   `0x601F/0x6020` voltages, `0x6021` current, `0x6022` low power) is **rejected**
   at those addresses; it is displaced by a consistent **`+0x000D`** from the
   documented measurement positions, and the corrected reads returned the
   expected documented semantics.
2. **Verified decoded PCU readings (module 1, selector `1`):** state Normal,
   chassis internal 21 °C, radiator 1 21 °C, high-voltage side 399.0 V,
   low-voltage side 53.3 V, low-side current +0.1 A (charging sign), low-side
   power **0.0 W**. Raw words and HTTP responses/timestamps are preserved.
3. **Reconciliation boundary:** the PCU low-side power response (0 W) does not
   match the adjacent inverter/BMS 100 W battery charging power. The low-side
   voltage/current words match the served BMS realtime voltage/current raw words
   (53.3 V / 0.1 A), while the PCU high-voltage side is near the inverter battery
   voltage (399.0 V vs ~401–402 V). Aggregate scope and module assignment beyond
   selector `1` remain unverified; do not claim the PCU low-side power equals,
   explains or contradicts total battery charging power, and do not implement a
   Viewer channel on this result.
4. **Safety/state:** no writes occurred (`write_count_boot=7`, gateway
   command-write counters zero); selector was not changed; the approved Passive
   profile, autonomous lease, fresh verification and restoration obligation were
   preserved; no gateway_busy or new autonomous communication interruption
   occurred during the corrected reads; Labor was untouched.

Resolving the 0 W versus 100 W discrepancy would require separate approval to
read PCU population/identity context (`0x6004`, `0x6010–0x601A`) and/or
additional PCU modules/electrical context; that was outside this approved
sequence.
