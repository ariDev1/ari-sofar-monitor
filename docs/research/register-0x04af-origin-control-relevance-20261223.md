# Register `0x04AF` origin, control relevance and 2026-12-23 ARI DC-supported condition

Status: 2026-12-23, read-only firmware and preserved/live-read-only evidence
investigation on branch `research/external-energy-management`. No Modbus write,
inverter/gateway configuration change, firmware modification/deployment,
service restart, electrical change or removal of the temporary DC supply was
performed. Firmware binaries and raw evidence remain outside Git.

> **Current-baseline note (operator confirmation, 2026-12-23):** the temporary
> 200 W external DC supply was **physically disconnected** for the
> capacitor-only experiments, including the 20:31 UTC observation. The current
> ARI baseline is external DC supply physically disconnected, zero PV input,
> delta capacitors connected to AC LOAD, normal grid-connected operation. The
> DC-supported windows in this report are preserved historical evidence only;
> do not assume the former supply is connected in future investigations.

This report extends, without replacing:

- [ARI/Labor internal power regulation, DC-bus diagnostics and PCC/fallback review](ari-labor-internal-power-regulation-dc-bus.md)
- [Labor Self-use R/C load and delta-capacitor experiment 2026-12-22](labor-selfuse-rc-load-experiment-20261222.md)
- [Labor Self-use phase control and matched ARI zero-PV comparison 2026-12-22](labor-selfuse-phase-control-and-ari-comparison-20261222.md)
- [Energy-balance residual, ARI/Labor comparison and regulation-difference investigation](energy-balance-residual-and-regulation-investigation.md)

## 1. Executive findings

1. **`0x04AF` is not a physical system-load sensor.** In both V120005 and
   V112351 the ARM firmware computes it arithmetically from the reported
   inverter active-power total, the reported PCC active-power phase sum and
   the reported external-generation register:

   ```
   raw_0x04AF = max(0, inverter_total_raw - (PCC_L1_raw + PCC_L2_raw + PCC_L3_raw)
                       + external_generation_raw)
   ```

   All three terms are 10 W/LSB register words; the intermediate subtraction and
   addition are signed 32-bit operations, the result is clamped to zero, and
   the clamped 16-bit value is stored for the `0x0480/62` response. This is
   verified instruction-level static evidence in both binaries and is
   reproduced by preserved/current measurements (Section 3).
2. **Negative intermediate residuals do exist inside the calculation, but are
   not preserved as a reported value or control signal.** Both parsers branch on
   the signed intermediate, replace negative results with zero and only store
   the non-negative word. In Labor Phase C the unclamped residual was about
   `-60.2 W` in 249/249 cycles and `0x04AF` was `0` in every cycle. V120 keeps
   the full signed PCC phase sum in a 32-bit RAM word; V112 keeps the reported
   PCC total as a signed 16-bit halfword. Neither stores a negative `0x04AF`.
3. **`0x04AF` has no battery/PCC/allocator control consumer.** It is read only
   by display/formatting code (`0x9410` V120, `0x9882` V112) and by the AC
   response builder. The DS battery regulators (`0x87BA5` V120 / `0x88507`
   V112), DM active-power/grid-limit paths and the PCC/CHINT chain do not use
   it. The source registers `0x0485`, `0x0488` and `0x04AE` are read by the
   V120-only conditional Self-use mode-0 branch (`0x15A2`) but that branch reads
   the sources directly, not `0x04AF`, and its preconditions remain unproven in
   observed windows.
4. **The historical ARI–Labor battery difference is not caused by `0x04AF`.**
   The 129.34 W historical battery difference is accounted for by the
   133.57 W inverter AC difference and a 4.23 W residual difference:
   `ΔP_bat = -ΔP_inv + ΔResidual`. The `0x04AF` difference (`+75.41 W`) is an
   arithmetic consequence of the inverter/PCC sign reversal and the zero clamp,
   not an energy source or control setpoint.
5. **The 200 W temporary DC input now sustains ~200 W battery charging at ARI,
   but leaves `0x04AF` essentially unchanged (~74.7 W).** In the preserved
   current window `PV1 = 187.8 W`, `battery = +200.0 W` (`V×I = 204.5 W`),
   `inverter AC = -17.0 W`, `PCC = -91.7 W`, `0x04AF = 74.7 W`. The DC input
   is measured at the PV input registers, feeds the DC bus/battery converter,
   and is **not** an input to the `0x04AF` formula. The near-identical
   `0x04AF` value in historical zero-PV discharge and historical DC-supported
   charging is direct proof that it measures neither external DC input nor
   battery charging.
6. **The historical DC-bus difference is not the charging-sign cause.**
   ARI was at `671 V` both while discharging `-51.7 W` historically and while
   charging `+200 W` now (`672 V`); Labor Phase C was at `692 V` while charging
   `+77.7 W`. Battery voltage and a firmware/control reference/margin
   difference explain much of the ~21 V gap; the bus level cannot explain the
   opposite battery/inverter signs.

## 2. Firmware trace: where `0x04AF` is computed

All ARM addresses are file offsets; mapped addresses are file offset `+0x8000`.
Firmware image hashes match the previously audited builds:
V120005 ARM `71a34724…f2bc9`,
V112351 ARM `b35c119b…21547`.

### 2.1 V120005 ARM

- **AC block response builder.** Dispatcher `0x2A768` maps request ranges
  `0x0480..0x04BF` at `0x2A11E..0x2A140` to builder `0x203F8`. The builder
  clears a 0x80-byte stack response buffer at `sp+4` (`0x0480` base), copies
  the four mask words (`0x0480..0x0483`) from `0x4872C`, then copies AC words
  from `0x040016F0` (`0x0484` through `0x04AE`) and, at `0x2056C..0x20570`,
  copies source word `0x04001748` into response register `0x04AF`. The source
  layout skips the source word at `+0x56`; `0x04AF` is deliberately sourced from
  `0x040016E8 + 0x60 = 0x04001748` (telemetry parser base `P = 0x040016E8`,
  AC reporting base `P+8 = 0x040016F0`).
- **DM type-2 telemetry parser (writer of `P+0x60`).** Function entry
  `0x25CC8`; type-2 branch `0x25CFC..0x26020`. At `0x25D76..0x25DCC` it
  assembles the signed 16-bit inverter total from DM frame bytes
  (`r4+0x14/0x15`) with `sxth`, stores it to `P+0x0A` (`0x0485` source) and
  keeps it in `r3`. At `0x25F10..0x25F2A` it assembles the unsigned 16-bit
  external generation word from DM frame bytes (`r4+0x3C/0x3D`), stores it to
  `P+0x5C` (`0x04AE` source) and keeps it in `r7`.
- **DS type-1 telemetry parser (writer of `P+0x74`).** Same function, type-1
  branch `0x2602A..`; at `0x267A6..0x2680C` it reads three signed 16-bit PCC
  phase words from DS type-1 frame offsets `0x4E/0x50/0x52`, sign-extends each,
  stores them as `P+0x26`, `P+0x3C`, `P+0x52` (`0x0493/0x049E/0x04A9`), and
  computes their full signed sum in `P+0x74` (and its low 16-bit store at
  `P+0x10`, `0x0488`). The DS builder sources these from
  `page0x45A[0x34/0x36/0x38]` via `0x86C62..0x86CA6` (`×0.1`,
  `f32toi16`), i.e. the 10 W PCC reporting chain.
- **Exact equation (`0x25F5C..0x25F6C`).**

  ```asm
  ldr  r0, [P, #0x74]     ; signed sum of three PCC phase raw words
  subs r0, r3, r0         ; inverter_total_raw - PCC_phase_sum_raw
  add  r0, r7             ; + external_generation_raw (unsigned)
  cmp  r0, #0
  bge  store
  movs r0, #0             ; clamp negative to zero
  store:
  strh r0, [P, #0x60]     ; 0x04AF response source
  ```

  The arithmetic is 32-bit signed for the subtraction; `0x04AE` is added as a
  zero-extended unsigned word. The stored result is the low 16 bits of the
  non-negative value (upper saturation is absent; wrap above 65535 raw =
  655350 W is physically unreachable in normal operation).

### 2.2 V112351 ARM

- **AC block response builder.** Dispatcher `0x29CF4` maps `0x0480..0x04BF` at
  `0x296AE..0x296CE` to builder `0x1EFF4`. It clears a 0x80-byte buffer at
  `sp+4`, copies the mask words from `0x46504`, then sequentially copies
  `0x04002E00` (`0x0484` base) through `0x04AF`; at `0x1F158..0x1F16C` it
  copies source `0x04002E00 + 0x56 = 0x04002E56` to `0x04AF` (parser base
  `P = 0x04002DF8`, so `P+0x5E`).
- **DM type-2 parser (writer of `P+0x5E`).** Function `0x24824`; type-2
  branch `0x2486C..0x24C8C`. It reads a 32-bit big-endian inverter-total field
  (`r4+0x14..0x17`), divides by 10, sign-extends to 16 bits (`0x24946..0x2494E`)
  and keeps that signed value in `ip`. It reads a 32-bit external-generation
  field (`r4+0x44..0x47`), divides by 10, zero-extends with `uxth`, stores it
  to `P+0x5C` (`0x04AE`) and `sp+0x40` (`0x24AD6..0x24B02`).
- **DS type-1 parser (writer of `P+0x10`).** Type-1 branch `0x24C8C..`; at
  `0x255D8..0x25658` it reads three 32-bit PCC fields at parser offsets
  `0x4C..0x4F`, `0x50..0x53`, `0x54..0x57` (frame absolute offsets
  `0x4E..0x59`), stores each divided-by-10 result as signed 16-bit words at
  `P+0x26`, `P+0x3C`, `P+0x52` (`0x0493/0x049E/0x04A9`), sums the three raw
  32-bit fields, divides once by 10 and stores the signed 16-bit total at
  `P+0x10` (`0x0488`). The DS builder retains the same `page0x45A` source chain.
- **Exact equation (`0x24B5C..0x24B70`).**

  ```asm
  ldrsh.w r0, [P, #0x10]  ; signed PCC total halfword
  sub.w   r0, ip, r0      ; signed inverter total - signed PCC total
  ldr     r3, [sp, #0x40] ; unsigned external generation
  add     r0, r3
  cmp     r0, #0
  bge     store
  movs    r0, #0
  store:
  strh.w  r0, [P, #0x5E]  ; 0x04AF response source
  ```

  The formula, sign treatment and zero clamp are identical to V120005. The
  differences are intermediate width/truncation order and frame layout:
  V120 subtracts the full 32-bit sum of already-quantised signed 16-bit PCC
  phase words; V112 subtracts a signed 16-bit PCC total obtained by dividing
  the sum of three raw 32-bit fields by 10 once. V112 also reads the DM
  inverter-total/ext-gen fields as 32-bit big-endian values divided by 10,
  whereas V120 reads 16-bit fields directly. In ordinary operation these differ
  by at most 1–2 LSB (10–20 W) through rounding/layout, not in sign or clamp
  law.

### 2.3 Source values and signs

| Term | V120 source | V112 source | Units/sign | Included in `0x04AF`? |
|---|---|---|---|---|
| Inverter AC total | DM type-2 frame, signed 16-bit field → `P+0x0A` (`0x0485`) | DM type-2 32-bit field `/10` → signed 16-bit `P+0x0A` | 10 W/LSB; positive = AC output, negative = AC draw | Yes, signed |
| PCC phase L1/L2/L3 | DS type-1 signed 16-bit fields at frame `0x4E/0x50/0x52` → `P+0x26/+0x3C/+0x52` (`0x0493/0x049E/0x04A9`) | DS type-1 32-bit fields `/10` → signed 16-bit `P+0x26/+0x3C/+0x52` | 10 W/LSB; signed reporting chain (provisional sign convention; import negative in preserved windows) | Yes, via signed phase sum |
| PCC total | `P+0x10` (`0x0488`, low 16 bits) and `P+0x74` (full 32-bit phase sum); `0x04AF` uses `P+0x74` | `P+0x10` (`0x0488`, signed 16-bit total); `0x04AF` uses `ldrsh P+0x10` | 10 W/LSB; total is sum of phase words within quantisation | Yes, as phase sum/total |
| External generation | DM type-2 unsigned 16-bit → `P+0x5C` (`0x04AE`) | DM type-2 32-bit `/10`, `uxth` → `P+0x5C` (`0x04AE`) | U16 ×10 W, documented external generation; not PV1/PV2 | Yes, unsigned additive term |
| Output `0x04AF` | `P+0x60` | `P+0x5E` | U16 ×10 W | Stored only after `max(0, …)`; negative not stored |

**Important distinction:** `0x04AE` is the external-generation register; it is
not the same as PV1/PV2 DC input power. Neither V120 nor V112 includes
`0x0586`/`0x0589` (PV1/PV2 power) in the `0x04AF` equation. The currently
connected ~200 W DC supply appears as PV1 power and does not enter `0x04AF`
directly.

## 3. Measurement verification and timing nuance

### 3.1 Exact arithmetic checks

Using the raw cycle values and the formula `max(0, inv - pcc_total + ext)`,
with zero external generation:

| Window | n | Mean observed `0x04AF` (W) | Mean formula residual (`obs - pred`, W) | Cycles within ±10 W | Unclamped `inv - pcc` mean / range (W) |
|---|---:|---:|---:|---:|---|
| Current ARI DC-supported 16:35–16:45 UTC, 2026-12-23 | 785 | 74.69 | -0.04 | 95.0 % | 74.73 / 60…90 |
| ARI historical zero-PV Passive L12 (2026-12-19 10:14:02–10:25:13) | 841 | 71.88 | approx 0 (prior §9.17 result) | 94.9 % | ~71.9 |
| Labor Dec21 Passive `0/50/400` (20:22:49–20:26:23) | 271 | 0.00 | 0.00 | 100 % | -22.55 / -40…-10 |
| ARI Self-use zero-PV 09:25:02–10:03:45 | 2299 | 75.41 | -1.45 | 42.9 % | mostly positive around 75 W, wide transients |

The current window mean matches within 0.04 W and 95% of cycles within one
10 W LSB; the remaining cycles differ by 10–30 W because the three AC registers
and `0x04AF` are assembled asynchronously: `0x04AF` is computed when the DM
type-2 frame arrives, using the last DS type-1 PCC sum; the Modbus FC03 AC
block later reads the current RAM words. In fast Self-use transients the
cycle-to-cycle skew reduces exact per-cycle agreement, while the long-window
mean remains an exact arithmetic identity. This also explains why `0x04AF` can
lag the other AC registers on transitions and is not a simultaneous physical
sample.

### 3.2 Historical zero-PV ARI vs Labor Phase C

Using the documented matched zero-PV windows:

| Quantity | ARI Self-use zero-PV (09:25:02–10:03:45 UTC) | Labor Phase C (2026-12-22 11:21:36–11:25:44 UTC) | ARI − Labor |
|---|---:|---:|---:|
| Battery power (W) | -51.67 | +77.67 | **-129.34** |
| Inverter AC total (W) | +73.93 | -59.64 | **+133.57** |
| PCC raw active (W) | -0.27 | +0.56 | -0.83 |
| Reported `0x04AF` (W) | 75.41 | 0.00 | +75.41 |
| External generation `0x04AE` (W) | 0 | 0 | 0 |
| LOAD/EPS `0x0504` (W) | 171.05 | 161.08 | +9.97 |
| Battery voltage (V) | 397.02 | 405.76 | -8.74 |
| DC bus (V) | 671.06 | 692.21 | -21.15 |
| Residual `P_bat + P_inv - P_pv` (W) | +22.26 | +18.03 | +4.23 |

The arithmetic identity is exact:
`-129.34 = -133.57 + 4.23`. The `0x04AF` values are downstream outputs of
the same reported inverter/PCC terms:
- ARI: `max(0, +73.93 - (-0.27)) = 74.20 W` (reported 75.41 W within
  quantisation/timing);
- Labor: `max(0, -59.64 - (+0.56)) = 0 W`; the hidden unclamped value was
  `-60.20 W` in 249/249 cycles.

Thus the 130 W battery difference is **not explained by 0x04AF** and there is no
firmware path from `0x04AF` to battery regulation. The difference is the actual
inverter AC operating-point sign reversal plus the small DC/AC residual change.
`0x04AF` merely partitions the reported AC numbers and masks Labor's negative
residual with its zero clamp.

### 3.3 Historical Passive ARI ~72–75 W

The same formula explains the repeated ~72–75 W ARI reading in Passive
charging: at the settled 100 W preset point, inverter AC was `-83.86 W` and
reported PCC was `-155.78 W`, so `inv - pcc = +71.92 W`, observed `0x04AF
= 72.05 W`. It is not an independent ~72 W appliance load; it is the reported
difference between inverter AC and PCC in that operating point.

## 4. Control relevance and manufacturer settings

### 4.1 What reads `0x04AF` and its sources

- **`0x04AF` readers:** only the AC response builder and LCD display/formatting
  routines:
  - V120 `0x9410..0x9412` reads `P+0x60` and formats it as a displayed value.
  - V112 `0x9882..0x9884` reads `P+0x5E` and formats it.
  No DS regulation, DM active-power/grid-limit, battery converter, PCC
  correction or power-allocation routine reads the clamped `0x04AF` field.
- **Source registers (`0x0485` inverter total, `0x0488`/phase PCC, `0x04AE`
  external generation):**
  - V120 Self-use mode-0 handler `0x15A2` reads `P+0x0A` (inverter total),
    `P+0x10` (PCC total) and `P+0x5C` (external generation), not `P+0x60`.
    It applies the previously documented conditional cap:
    `t = inv - pcc + ext`; if the mode/status condition is met, `avail =
    max(0, t - threshold)` and `Blo = -min(Pmax, avail)`. Its runtime branch
    condition is not proven active in the observed ARI windows.
  - V112 Self-use mode 0 uses the symmetric `±Pmax` schedule and has no
    equivalent conditional branch.
  - DS regulation `0x87BA5`/`0x88507` receives DS internal `3B7`/`3BD`/`3C*`
    state, not ARM `0x04AF` or ARM-reported PCC telemetry. DM active power and
    CHINT processing produce the reported PCC path; they do not consume
    `0x04AF`.
- **Internal consumption/power allocation:** no verified consumer of `0x04AF`
  exists in the allocator (`0x876AA` V120 / `0x87BEB` V112), per-channel
  helpers, battery converter or self-use schedule except the direct source
  expression above. `0x04AF` cannot compensate internal consumption or allocate
  charging power.

### 4.2 Manufacturer-supported settings

| Setting/register | Verified relevance to `0x04AF` | Control relevance |
|---|---|---|
| Passive schedule `0x1187/6` + mode `0x1110=3` | Does not change the formula; changes physical operating point and therefore inverter/PCC inputs | Directly drives DS battery envelope via `B2/00` (requires separate authorization); not a `0x04AF` control |
| PCC power bias `0x1069` | Enters DM `p17` phase sums as `K/3` per phase (clamped ±300.224 W) and total `K`; shifts reported PCC and thus shifts `0x04AF` inversely | Reporting/DM limit path only; no verified direct DS battery-law consumer; observed zero/unsupported |
| PCC Meter Control `0x1060` | V120 persisted boolean no ARM consumer; V112 response word never written/placeholder | No verified effect on `0x04AF` or charging |
| CT ratio/configuration `0x1062` | Can scale/change reported PCC chain (configured 40 on both) | Metering/reporting boundary only; physical CT/phase wiring is unverified |
| External generation `0x04AE` / external PV configuration | Direct additive term in `0x04AF`; also enters V120 Self-use conditional cap | Currently 0 on both; does not represent the temporary PV-input DC supply |
| `0x1038` Unbalanced Support / reactive/PF / feed-in / `0x1105` | No verified consumer in the `0x04AF` path or audited DS active-power law | Doc/static authority incomplete; do not infer effect on charging |
| BMS/safety/protection | Not in ARM `0x04AF` formula | Constrains actual battery/converter behavior physically |

**Conclusion:** no manufacturer-supported setting makes `0x04AF` a control
target or physical load meter. `0x1069`/`0x1062` can move the reported
partition and DM limits without creating or representing real battery energy;
changing them to manipulate `0x04AF` would be a reporting distortion, not a
charging solution.

## 5. Historical temporary DC-supported ARI condition (2026-12-23 15:05–17:15 UTC; separate historical evidence)

Historical operator context at the time of this report: a temporary
approximately 200 W constant external DC supply was connected to the ARI PV
input to maintain battery charging. **Operator confirmation (2026-12-23,
after this report): that supply was physically disconnected for the
capacitor-only experiments, including the 20:31 UTC observation; current ARI
baseline is zero PV input, delta capacitors connected to AC LOAD, normal
grid-connected operation. Do not assume or reconnect the former supply.**
Labor remains zero-PV in its documented reference experiments; the datasets
are kept separate and the additional historical DC energy is accounted
explicitly below.

A bounded read-only production snapshot was preserved privately at
`.private-evidence/ari-dc-supported-20261223T1635Z-1645Z` (785 cycles,
16:35–16:45 UTC, 2026-12-23, read-only SQLite WAL transaction; SHA-256 manifest
included). **Actual mode/schedule in this preserved window (established later
in the 0x15A2 follow-up report):** mode `3` Passive with persisted schedule
`Gdes=0 W, Blo=200 W, Bup=400 W`, timeout `0/0`, allowed feed-in/import `0/0`
(in-window diagnostics: `energy_storage_mode=[3]` 147/147 blocks;
`passive_setpoints=[0,0,0,200,0,400]` 46/46 blocks). The +200 W battery plateau
is therefore the explicit Passive `Blo=200` target; the V120 Self-use
conditional branch was not executed. Control audit shows schedule/mode
restored to `0/0/0` and mode `0` at 16:48:59–16:49:00 UTC. This is current
DC-supported evidence, not a zero-PV experiment.

| Quantity (mean; range where useful) | Current ARI DC-supported (n=785) | Historical ARI zero-PV Self-use 09:25–10:03 UTC (n=2300) | Labor Phase C zero-PV 2026-12-22 (n=249) |
|---|---:|---:|---:|
| PV1 / PV2 power (W) | 187.82 (170–210) / 0 | 0 / 0 | 0 / 0 |
| External generation `0x04AE` (W) | 0 | 0 | 0 |
| Battery power P (W) | **+200.00** (constant in window) | -51.67 | +77.67 |
| Battery V / I / V×I | 401.43 V / 0.51 A / 204.55 W | 397.02 V / -0.13 A / ~-51.7 W | 405.76 V / 0.20 A / 80.36 W |
| Battery SOC (%) | 69.7 | 58.8 | 79.0 |
| Inverter AC total (W) | **-17.01** (L1 -20.97 / L2 +22.24 / L3 -18.55) | +73.93 (+28.6 / -23.9 / +68.1) | -59.64 (+25.1 / -75.0 / -9.5) |
| PCC raw total (W) | **-91.73** (L1 -30.33 / L2 -30.74 / L3 -30.66) | -0.27 | +0.56 |
| System load `0x04AF` (W) | **74.69** (median 70, 60–90) | 75.41 | 0.00 |
| LOAD/EPS `0x0504` (W) | 233.15 | 171.05 | 161.08 |
| PCC currents L1/L2/L3 (A) | 10.64 / 11.03 / 10.69 | 7.50 / 7.84 / 7.73 | ~7.45 mean |
| DC bus (V) | 672.12 (n=202) | 671.06 (n=560) | 692.21 (n=42) |
| Residual P = bat+inv-pv (W) | **-4.83** | +22.26 | +18.03 |
| Residual V×I = V×I+inv-pv (W) | **-0.28** | not tabulated here | 20.72 |

Key accounting and interpretation:

- **Additional DC energy is explicit:** PV1 supplies ~187.8 W (registers
  10 W quantised; operator nominal supply ~200 W). In the same window the
  inverter AC terminal draws ~17 W and the battery V×I charging is ~204.5 W,
  so the DC balance closes within measurement uncertainty:
  `187.8 (PV1) + 17.0 (AC rectifier) ≈ 204.8 W` versus `204.55 W` battery
  V×I (`residual V×I -0.28 W`). Using the reported 10 W battery power word,
  the residual is `-4.83 W`; the difference is battery power rounding/derating
  and quantisation, not a new energy source.
- **Grid import in this window is ~91.7 W.** It is associated with the local
  AC load/residual path (~74.7 W `inv - pcc`) plus the inverter's ~17 W AC
  draw; `0x04AF` remains ~74.7 W, essentially identical to historical zero-PV
  ARI (~75.4 W) despite battery changing from -51.7 W to +200 W. This is the
  strongest demonstration that `0x04AF` is a reporting partition residual, not
  battery/DC-input or total load power.
- **DC input changes the physical operating point, not the `0x04AF` formula.**
  It raises PV1 reported power, supplies the battery converter, changes
  inverter AC from output to a small draw, and shifts PCC to import ~92 W;
  `0x04AF` still equals `max(0, inv - pcc)` and remains ~75 W.
- **DC-bus check:** historical DC-supported ARI DC bus was 672.1 V, only ~1 V above historical
  ARI zero-PV 671.1 V and ~20 V below Labor Phase C 692.2 V. Battery voltage
  rose 4.4 V and SOC rose; nevertheless the bus stayed near the historical ARI
  level while battery charging is +200 W. The historical ~21 V ARI/Labor bus
  difference therefore reflects a firmware/model/control-reference and
  battery-voltage difference, not an absence of charging power, and it does not
  explain the historical battery sign difference.

## 6. Ranked practical solutions from the historical DC-supported period (superseded baseline; see current-baseline note)

1. **Treat `0x04AF` as derived reporting only; do not build control around
   it.** Use the verified equation and separate inverter AC/PCC/battery/DC
   measurements for any EMS or manual interpretation. In particular, do not
   try to raise battery charging by changing `0x1069`/`0x1062` to move
   `0x04AF`; that only distorts reporting/DM limits.
2. **Historical DC-supported recommendation (superseded): preserve that
   200 W DC-supplied window as separate evidence and do not assume the supply
   remains connected.** In the historical DC-supported window battery charging
   was +200 W (above the 100 W initial target), while grid import was ~92 W,
   of which ~75 W was the AC load-side residual and ~17 W the inverter AC
   draw; AC-load reduction was an interim minimization idea for that historical
   condition, not the current baseline (operator confirmed the supply is now
   physically disconnected; current ARI baseline is zero PV, delta capacitors
   on AC LOAD, normal grid-connected operation).
3. **Historical proposal: one supervised, independently metered
   Passive-schedule interaction test from the DC-supported period.** The
   original proposal assumed the DC supply remained connected; that baseline is
   superseded. Under the current zero-PV/disconnected-supply baseline, do not
   reconnect the former supply; any new test requires separate owner
   authorization, exact readback/restoration, physical-state verification and
   independent calibrated AC/PCC plus DC battery metering. The historical
   `Blo=100 W/Bup=400 W/Gdes=0` comparison remains useful context, with DC
   input term explicitly zero.
4. **Investigate the physical/control operating-point difference with existing
   hardware before considering firmware migration.** Labor matches favorable
   charging with ~7.45 A capacitive PCC current, near-zero PCC active, negative
   inverter AC, ~161 W reported LOAD/EPS, symmetric-ish phase loads, and
   V112351; ARI differs in phase load/current distribution, V120005
   sign/control (`absf32` P2 vs signed V120; DS law), and conditional V120
   Self-use cap. After independent metering, a supervised physical experiment
   with safe existing AC load/phase/capacitor-bank arrangements (without
   touching the DC supply or unprotected hardware) can test whether phase
   balance/capacitor current shifts ARI's inverter AC sign. Treat this as
   medium/uncertain, not a proven fix; electrical safety/authorization is
   required.
5. **Do not use unsupported register experiments or V112 migration as the
   next step.** There is no documented setting that switches V112 DS law to
   V120 law or turns `0x04AF` into a control input; V112351 migration remains
   NO-GO without written SOFAR compatibility/safety confirmation. `0x1038`,
   feed-in mode 2, TOU/timed modes, watchdog/ramp/response settings and SVG
   bits remain uncommissioned/unverified for this objective.

## 7. Historical DC-connected experiment proposals (superseded; current baseline disconnected, zero PV)

1. **E1 — historical synchronized energy-balance capture proposal.** The
   DC-supported version proposed recording SOFAR Modbus cycles plus native
   CHINT raw registers, calibrated 3-phase AC/PCC and DC shunts on the battery
   and temporary DC input. Under the current operator-confirmed baseline the
   external DC supply is physically disconnected (`P_DC_input = 0`): use
   synchronized AC/PCC, native CHINT and calibrated DC battery metering only,
   and do not reconnect the former supply.
2. **E2 — historical DC-supported vs zero-PV comparison.** Compare the
   preserved historical DC-supported window with current zero-PV windows while
   keeping the historical ~188 W PV1 term explicit. Do not assume a DC input
   in current data.
3. **E3 — supervised charge-target experiment (historical proposal; current
   baseline has no DC supply).** Apply any reviewed Passive target (e.g.
   `Blo=100 W/Bup=400 W/Gdes=0`) only under separate authorization with the
   DC supply physically disconnected, zero PV, verified physical state,
   synchronized independent AC/PCC and calibrated DC battery metering, and
   exact restoration; do not assume/reconnect the former supply.
4. **E4 — optional safe AC-load perturbation (historical DC-connected
   proposal).** AC-load perturbation under the current zero-PV/disconnected
   baseline remains a separate authorized passive investigation; do not
   disconnect permanently wired delta capacitors or touch the former DC supply
   without separate safety authorization.
5. **E5 — zero-PV validation (current baseline is already zero-PV/disconnected
   DC; any future validation must preserve that state and not reconnect the
   former 200 W supply).** Procedure below.

## 8. Proposed zero-PV validation procedure (current operator-confirmed baseline already has external DC supply physically disconnected)

Preconditions:

1. A candidate solution is documented and reviewed; the operator explicitly
   authorizes the supervised experiment window. The former external 200 W DC
   supply remains physically disconnected and must not be reconnected or
   assumed connected.
2. Independent calibrated meters are in place and synchronized: 3-phase
   AC/PCC meter at the CHINT/installation boundary, receive-only native CHINT
   raw tap if available, calibrated battery DC shunt/clamp and DC-bus/PV-input
   verification. Clock offsets and CT orientation/phase labels are recorded.
3. Baseline capture with the operator-confirmed disconnected DC supply is
   preserved; target state, settings, restoration procedure and
   safety/authorization constraints are documented; no automatic writes/retries.
   BMS protection words and dynamic limits are fresh and safe; `0x1029`/EPS/
   fault status checked read-only.
4. Operator verifies the DC supply remains physically disconnected and
   independent DC-input measurement ≈0 and PV1/PV2 reported ≈0 before the
   validation window begins. Keep historical DC-supported and zero-PV data
   separate with the historical DC term explicit; do not reconnect the former
   supply.

Validation run:

- Hold the identified candidate state for a sustained interval (at least
  5 minutes after all reported metrics settle, preferably 10–15 minutes), with
  matched independent AC/PCC and DC battery metering and fast synchronized
  logging; repeat once under matched load/SOC if safe.
- Compute and report:
  - battery charging power from both SOFAR and independent DC shunt
    (target sustained ≥100 W for the initial goal; no fabrication/missingness
    filling);
  - grid active energy from independent AC/PCC meter and native CHINT, with
    phase-angle/CT uncertainty bounded; compare with SOFAR reported PCC;
  - DC/AC energy balance `P_bat + P_inv - P_pv` including independent boundary
    terms, conversion losses and stated measurement uncertainty;
  - `0x04AF` vs `max(0, inv - pcc_phase_sum + ext)` check, explicitly reporting
    that it is derived reporting and not a control input;
  - repeatability, settling time, restoration exactness and preservation of
    faults/missingness.
- Success requires independent evidence of sustained ≥100 W battery charging
  with minimal grid active energy and a closed/quantified energy balance, not
  merely SOFAR `0x04AF`/reported values. If independent metering shows the
  expected ~battery+losses import or no physical charging, record the
  discrepancy (including possible phase-angle/reporting boundaries) rather than
  declaring favorable operation. Restore the prior safe state and preserve a
  private SHA-256 bundle; publish only sanitized findings.

## 9. Evidence classification and limits

- **Verified static:** ARM addresses and equations for V120/V112 `0x04AF`
  construction, signed/unsigned terms, zero clamp, 16-bit store, response
  builder source offsets, display-only readers, absence of `0x04AF` in DS/DM
  control paths, V120 Self-use conditional source read, V112 `absf32` P2
  difference and V112 total/phase truncation-order difference.
- **Verified measured arithmetic:** preserved/current formula matches,
  current 10-minute DC-supported statistics and balance, historical
  zero-PV ARI/Labor identity decomposition, battery/DC-bus comparison.
- **Probable inference:** the ~75 W `inv - pcc` residual corresponds to
  AC load/phase-boundary terms and is not an independent whole-house meter;
  the temporary DC supply power is ~188 W at the PV-input register (nominal
  ~200 W operator reference).
- **Unresolved / not claimed:** physical phase-angle/CT and native CHINT
  calibration remain unverified; exact causal explanation of Labor's favorable
  inverter sign/control state remains open; runtime DS hidden state/flags are
  unobserved; no claim is made that removing the DC supply will preserve
  favorable charging until the later zero-PV validation is performed.
