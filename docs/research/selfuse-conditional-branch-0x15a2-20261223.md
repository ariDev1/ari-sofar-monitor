# V120005 Self-use conditional regulation branch (`0x15A2`) — 2026-12-23

Status: 2026-12-23, read-only offline firmware and preserved-evidence
investigation on branch `research/external-energy-management`. No Modbus write,
inverter/gateway configuration change, firmware modification/deployment,
service restart, electrical change or DC-supply removal was performed.

> **Current-baseline note (operator confirmation, 2026-12-23):** the temporary
> 200 W external DC supply was **physically disconnected** for the
> capacitor-only experiments, including the 20:31 UTC observation. The current
> ARI baseline is external DC supply physically disconnected, zero PV input,
> delta capacitors connected to AC LOAD, normal grid-connected operation. The
> DC-supported windows in this report are preserved historical evidence only;
> do not assume the former supply is connected in future investigations.

This report follows commit `c22add7` and does not repeat the completed
`0x04AF` origin research; it extends:

- [Register 0x04AF origin, control relevance and 2026-12-23 ARI DC-supported condition](register-0x04af-origin-control-relevance-20261223.md)
- [Labor Self-use phase control and matched ARI zero-PV comparison 2026-12-22](labor-selfuse-phase-control-and-ari-comparison-20261222.md)
- [ARI/Labor internal power regulation, DC-bus diagnostics and PCC/fallback review](ari-labor-internal-power-regulation-dc-bus.md)

Reusable offline analyzer: `research/measurement/analyze_selfuse_conditional_branch.py`;
synthetic test: `research/measurement/test_selfuse_conditional_branch.py`.
Follow-up DS sign-region/internal-variable/control analysis from the 70-point
comparison: [V120005 vs V112351 DS regulation sign regions](ds-regulation-sign-regions-20261223.md).

## 1. Executive findings

1. **The V120-only Self-use branch is a conditional discharge-side limit, not
   a charging booster.** In V120005, mode-0 handler `0x1574` first writes the
   normal symmetric schedule `Gdes=0`, `Bup=+Pmax`, `Blo=-Pmax`. Only if two
   conditions are both true does it replace `Blo` with
   `-min(Pmax, max(0, t_raw - threshold_raw))`, where
   `t_raw = raw_0x0485 - raw_0x0488 + raw_0x04AE`. In the DS law, `Blo` is the
   lower bound of `H` before `final_arg=-H`; a negative `Blo` permits/caps
   discharge-side request (`final_arg` positive) while leaving the charge-side
   range up to `Bup` available. Thus the branch can only reduce allowed
   discharge; it cannot force positive battery charging.
2. **Activation requires an unexposed runtime nibble AND a persisted flag**
   (plus mode 0 execution):
   - mode 0 Self-use must be selected (`0x1110=0`); Passive mode 3 never calls
     `0x1574`;
   - `((byte[0x20014292] >> 3) & 0xf) == 3`, where that byte is the low byte
     of register `0xA1` returned by the internal poll of slave 1 block
     `0x0091–0x00A3` (`0x5045C` → `0x5035C` → `0x50480`);
   - `halfword[0x200142A2] == 0` (`0x2001429C+6`), mapped from the
     manufacturer register block `0x4040–0x4053` word `0x4051`; firmware
     reset/repair default at `0x48138` is **1** (branch disabled).
3. **Threshold origin, units and nature:** `threshold_raw` is
   `int32(big-endian internal slave-1 registers 0x0093–0x0094) / 10`
   (`0x504CC`, signed `sdiv` by 10), stored at `0x20014276`
   (`0x20014228+0x4E`). It is a runtime value in 10 W/LSB (display `0x40216`
   divides the low halfword by 100 for kW display), overwritten each internal
   poll. It is **not a fixed constant and not a HYD Modbus user setting** in
   the traced path; no NVM writer for `0x20014276` was found. Its actual
   current numeric value is not exposed in acquired Modbus telemetry.
4. **Apparent units mismatch in the branch result:** `t_raw` and
   `threshold_raw` are 10 W-unit raw counts, but the resulting numeric
   `avail` is stored directly into the Watt-valued schedule `Blo` field
   (`0x04000C74+4`). With `t_raw=7` (70 W) and threshold 0, the ARM computes
   `Blo=-7` (7 W numeric), not `-70`. This is verified from the instructions;
   whether it is an intentional raw-count convention, a bug, or a legacy
   scaling assumption cannot be resolved without observing the branch active
   or manufacturer source.
5. **Historical ARI zero-PV Self-use likely did NOT have this branch active.**
   In the matched ARI window (09:25:02–10:03:45 UTC, 2,299 cycles), measured
   `t_raw` mean is `7.42` (10 W units; min `-22`, max `40`) while observed
   battery power is `-51.67 W` mean (discharge; min `-350 W`). If the branch
   were active with any non-negative threshold, the maximum numeric discharge
   bound would be `≤ t_raw` (mean `7.68 W` at threshold 0, zero for
   thresholds ≥ 5 raw), far too small to permit the observed ~52 W mean
   discharge (at threshold ≥40 raw = 400 W physical, `Blo=0` in every cycle;
   at threshold 10 raw the mean is −1.10 numeric W and most cycles clamp to
   zero). The default `0x4051=1` flag also disables it. Equally important,
   an active branch would have **reduced** ARI discharge, moving ARI toward
   Labor, opposite to the observed ARI −51.7 W vs Labor +77.7 W difference.
6. **Current DC-supported window was NOT Self-use.** The preserved
   16:35–16:45 UTC window was **mode 3 Passive**, schedule
   `Gdes=0, Blo=200 W, Bup=400 W`, timeout `0/0`, allowed feed-in/import
   `0/0`; mode 3 bypasses `0x1574` entirely. Battery stayed exactly +200 W
   (785/785 cycles), matching the Passive `Blo=200` target. Control-audit
   readback shows the session restored schedule `0/0/0` at 16:48:59 and mode
   `0` at 16:49:00. The post-restore Self-use/0/0/0 window 16:49:05–16:56:46
   has PV1 ~193 W, battery mean +90.6 W but range −140…+360 W, inverter
   +75.6 W, PCC +1.5 W, `0x04AF` 77.4 W; the −140 W discharge cycles are also
   inconsistent with an active non-negative-threshold branch cap.
7. **Offline numerical law comparison:** under identical synthetic DS
   feedback with symmetric mode-0 bounds `±10000 W`, V120 vs V112 final_arg
   signs differed in **70/441 (15.9%)** grid points; so the **DS law divergence
   (not the conditional branch)** is numerically capable of producing
   opposite signs for some internal feedback states. However no internal
   `3B7/3BD/3C4/3C5/3C6` runtime values were measured, so this is a synthetic
   capability result, not proof it caused the historical ARI/Labor sign flip.
8. **Passive mode 3 bypasses the branch and can reproduce the V112 symmetric
   schedule at the ARM→DS layer**, but it does not replace V120 DS firmware
   with V112 DS law. Current Passive `Blo=200/Bup=400` already demonstrates
   direct charge control under the DC-supported condition. The branch itself
   does not explain ARI's unfavorable opposite direction; evidence contradicts
   that hypothesis.

## 2. Exact branch conditions and gates (V120005)

Mode-0 handler `0x1574` is called by the mode dispatcher only for mode 0
(Self-use). V112351 mode 0 handler `0x159C` unconditionally writes the
symmetric record and has no equivalent conditional path; the binary contains
no `0x20014228`/`0x2001429C` references and no `0x15A2`-equivalent branch.

### 2.1 Condition 0 — operating mode

`0x1110 = 0` must select Self-use mode 0 so `0x1574` executes. Other modes use
different handlers and never execute `0x15A2`:

- Passive mode 3 (`0x2730C` V120 / `0x26968` V112) copies the user
  `0x1187/6` schedule and emits the same `B2/00` frame; it bypasses both the
  mode-0 default and the conditional branch.
- Peak Shaving mode 4 and TOU/timed modes 1/2 have their own schedule builders;
  they do not call `0x1574`. (Mode 4 remains restricted; TOU/timed remain
  uncommissioned.)

### 2.2 Condition 1 — internal device mode nibble

At `0x1592..0x159C`:

```asm
ldrb.w r0, [r4, #0x6a]       ; r4 = 0x20014228 -> byte 0x20014292
ubfx   r0, r0, #3, #4         ; bits 3..6
cmp    r0, #3
bne    default_schedule       ; other values keep Blo=-Pmax
```

The byte is written by the internal poll/copy routine `0x50480` at
`0x505A0/0x5057E` from the `0x040013A0` response buffer, which is filled by
`0x5045C`/`0x5035C` as a 19-register Modbus read starting at internal slave-1
address `0x0091` (through `0x00A3`). The byte at `0x20014292` is the low byte
of register `0xA1` (`source+0x24`). The peer/protocol physical identity is not
established (internal channel 3; likely internal BMS/PCU/auxiliary device
status, not a HYD user Modbus register); values 3/4/5 also trigger separate
status-copy branches in `0x50480` and display page `0x40168`.

### 2.3 Condition 2 — persisted configuration flag

At `0x159E..0x15A0`:

```asm
ldr   r6, [pc, ...]           ; 0x2001429C
ldrh  r0, [r6, #6]            ; halfword 0x200142A2
cbnz  r0, default_schedule    ; must be exactly 0
```

The structure at `0x2001429C` is persisted via NVM header `0xB68/0x2B68` and
four 8-byte entries `0xB70...` (`0x440B0`/`0x440D4`). It is read/written as
the manufacturer register block `0x4040–0x4053` by handler `0x4E560`
(20 words; word-to-struct map verified). Register **`0x4051`** (payload word
index 17) maps to `0x200142A2`. Default/reset initialization `0x48138` sets
`[0x2001429C+0]=0`, `+2=0`, `+4=0x3C`, `+6=1` and persists the header. Thus
the factory/default value is **1 → conditional branch disabled**; it requires
0 to enable the condition (with the other validation-compatible header and
four schedule entries). No preserved ARI readback of `0x4040–0x4053` exists
in the reviewed evidence; control-audit history contains no write to this
block.

### 2.4 Branch arithmetic and overflow guard

```text
Pmax = helper 0x4875C (table 0x5E47C + 0x30; ARI 10K row = 10000 W)
t_raw = signed16(0x0485 raw) - signed16(0x0488 raw) + unsigned16(0x04AE raw)
if (uint32(t_raw) + 0x13) carries: t_raw = 0    ; 0x15B4–0x15BA
avail = max(0, t_raw - int32(0x20014276))
Blo = -min(Pmax, avail)
```

`t_raw` is formed from raw register words, not the ×10 W displayed values.
`threshold_raw` is loaded as a 32-bit signed word (`ldr r0,[r4,#0x4E]`), and
`Pmax` is loaded as 32-bit Watts. `Bup` stays `+Pmax`, `Gdes` stays 0. The
other dirty/flag fields are cleared and the dispatch trigger byte
`0x20001054` is set even when the default schedule is used.

## 3. Threshold exact origin, units, value and configurability

| Property | Verified finding |
|---|---|
| RAM location | `0x20014276` (`0x20014228 + 0x4E`), 32-bit signed |
| Writer | `0x504CC` (`str r0,[r4,#4]` in `0x50480`, `r4=base+0x4A`) |
| Source | internal slave-1 poll response buffer `0x040013A0` bytes `0x07..0x0A` = big-endian registers `0x0093–0x0094`, read by `0x5045C` (`0x5035C`, function-3 internal read starting `0x0091`, count `0x13`) |
| Arithmetic | signed 32-bit assemble, `sdiv r0,r3,#10` (`0x504C6–0x504CC`) |
| Units | stored 10 W/LSB (display `0x40216` reads low halfword and divides by 100 for kW; same scale class as raw `0x0485/0x0488`) |
| Fixed/calculated/configurable | **calculated/runtime**, refreshed by the internal poll loop (`0x542CE` state machine calls poll state `0x5031C`/`0x5045C`/`0x506C8`); not fixed constant; not written by any HYD user Modbus handler or NVM persistence; no numeric value captured in current telemetry |
| Value | unknown/not exposed in preserved evidence; paired contiguous `/10` dwords at registers `0x0093–94` and `0x0095–96` look like two internal power/limit quantities, but exact peer/field identity is not proven |

Only other possible source writer is the internal response copy; no
manufacturer HYD register in the reviewed maps directly configures
`0x20014276`. Changing internal device settings/state was not investigated
and no write is proposed.

## 4. Manufacturer-supported settings influencing activation

1. **`0x1110` operating mode:** mode `0` is required for this branch; mode `3`
   Passive bypasses it; mode 4 / TOU/timed modes use separate handlers.
2. **Register block `0x4040–0x4053`, specifically word `0x4051`**: persisted
   flag at `0x200142A2`; condition requires `0`; reset default is `1`.
   The block is R/W and NVM-persisted in ARM (`0x4E560`, `0x48138`), but its
   product-menu/manual name is not verified here; no reviewed control-audit
   command has written it, and no preserved readback exists. Do not write it.
3. **Internal poll condition (`0xA1` low nibble = 3):** not a HYD user setting;
   depends on internal slave-1 device response/state. No documented HYD
   setting changes it directly.
4. **Indirect physical/result knobs:** `0x0485/0x0488/0x04AE`, CT/bias and
   operating point change `t_raw`, but the branch is gated by the two
   independent conditions above; changing reporting bias would not be a
   legitimate activation/charging solution.
5. **V112351 lacks the branch and the gate fields entirely**, so no V112
   setting corresponds to it.

## 5. Propagation of the resulting `Blo` into DS regulation

1. `0x1574` writes the runtime schedule record at `0x04000C74`:
   `+0 Bup=+Pmax`, `+4 Blo=-min(Pmax,avail)`, `+8 Gdes=0`; clears `+0xC` and
   `+0x10` and sets the dispatch trigger at `0x20001054`.
2. The mode dispatcher/frame builder (`0x37A54` → sender `0x2F44C`, V120)
   emits the same proto-1 `B2/00` 20-byte schedule frame
   `[Bup, Blo, Gdes, 0, 0]` used by Passive mode 3.
3. DS parser `0x8DAE5` reconstructs the signed I32 values and calls V120
   Passive handler `0x8C5E8`. Bup/Blo are clamped ±88,000 W; with flag=1,
   `Bup→3C2@36` and `Blo→3C2@18`.
4. Regulation `0x87BA5` ramps `3C6@02/04` toward Bup/Blo (0.7/pass) and
   `L=3C2@2C` toward Blo; helper bounds `B_lo` ramp toward L. The helper
   computes `H_out = clamp(arg, B_lo, B_up)` and `final_arg = -H_out*factor`.
   With `Blo=0` the lower bound is zero (`H_out≥0`, `final_arg≤0`): positive
   final_arg (discharge request) is forbidden, but negative charge requests up
   to `-Bup` remain available. With `Blo=-avail`, final_arg range is
   `[-Bup, +avail]`, i.e. discharge request capped at `avail` in numeric
   schedule units. The branch therefore **restricts discharge**, not forces
   charging.
5. Allocator V120 `0x876AA` consumes final_arg and writes `3CF@26/@28`;
   downstream channel states/factors and PWM control remain shared with
   mode 3. Hidden DS flags can further alter the output; the model's
   `final_arg` is a regulatory scalar, not a direct physical power.

## 6. Historical and current activation assessment

### 6.1 Historical ARI zero-PV Self-use windows

Analyzer output from preserved
`experiment-20261219T102453Z-production-snapshot/ari_decoded.csv.gz`:

| Window | n | battery mean / range (W) | inverter / PCC mean (W) | `t_raw` mean / range (10 W units) | Predicted `Blo` at threshold=0 (mean / range, numeric W) | Predicted `Blo` at threshold=10 raw (mean / range) |
|---|---:|---:|---:|---:|---:|---:|
| ARI Self-use 08:47:40–08:51:55 | 256 | -64.45 / -470…180 | +75.55 / -0.16 | 7.57 / -14…33 | -8.05 / -33…0 | -1.50 / -23…0 |
| ARI Self-use 09:25:02–10:03:45 | 2299 | -51.67 / -350…140 | +73.93 / -0.27 | 7.42 / -22…40 | -7.68 / -40…0 | -1.10 / -30…0 |
| ARI Passive L12 (bypasses branch) | 841 | +50.02 / +50…70 | -34.96 / -106.86 | 7.19 / 6…9 | (not used; mode3) | — |

**Assessment:** with the default `0x4051=1`, condition 2 is false → branch
disabled. Even if condition 1 were true and the flag 0, with any non-negative
threshold the branch would cap positive/discharge-side request to ≤t_raw
(mean ≤7.7 numeric W at threshold 0; mean ≤1.1 numeric W at threshold 10 raw; zero in every cycle at threshold ≥40 raw = 400 W physical). Observed
historical battery discharge mean −51.7 W (minimum −350 W) is inconsistent
with that cap. The branch therefore is unlikely to have been active during the
historical zero-PV ARI Self-use windows. If it had been active, it would have
reduced ARI discharge (the opposite of the observed Labor advantage), so it
cannot explain the ~130 W opposite battery-direction difference.

### 6.2 Current 16:35–16:45 UTC DC-supported window — actual mode and schedule

Preserved bundle `.private-evidence/ari-dc-supported-20261223T1635Z-1645Z`
contains auxiliary diagnostics at 16:35–16:45 UTC:

- `energy_storage_mode` raw `[3]` in **147/147** in-window blocks → mode **3
  Passive**;
- `passive_setpoints` raw `[0, 0, 0, 200, 0, 400]` in **46/46** in-window
  blocks → `Gdes=0 W, Blo=200 W, Bup=400 W`;
- `passive_timeout_group` raw `[0,0]`; `passive_allowed_feed_in` and
  `passive_allowed_grid_import` raw `[0,0]`;
- control audit readback: mode `0→3` at 15:55:59; schedule `0/200/400` at
  15:56:00; later after the preserved window, schedule changed to 400 at
  16:46:48, 100 at 16:48:21, 200 at 16:48:47, restored `0/0/0` at 16:48:59 and
  mode restored to `0` at 16:49:00.

**Branch execution in this window: NO.** Mode 3 Passive completely bypasses
the mode-0 `0x1574` handler; battery +200.00 W across all 785 cycles is the
direct Passive `Blo=200` target, not evidence about `0x15A2`. This corrects
the previous report's incomplete characterization of the same window (its
measurements were correct; the actual mode/schedule is now established).

### 6.3 Post-restoration Self-use DC-supported window

Preserved private bundle
`.private-evidence/ari-dc-supported-selfuse-postrestore-20261223T1649Z-1657Z`
(16:49:05–16:57:00 UTC; 460 cycles; mode `[0]` in all in-window diagnostics,
stored Passive schedule `0/0/0`): PV1 mean `193.0 W`, battery mean `+90.59 W`
(range `-140..+360 W`), inverter total `+75.59 W`, PCC `+1.46 W`, `0x04AF`
`77.43 W`. The negative discharge excursions to −140 W are again inconsistent
with an active non-negative-threshold conditional cap (default `0x4051=1`
also keeps it disabled). Therefore the branch is almost certainly inactive
under the historical DC-supported Self-use state as well; the +90 W charging is
from DC/PV energy, not from `0x15A2`. Exact runtime condition bits remain
unobserved because they are not in Modbus telemetry.

## 7. Offline numerical comparison of both firmware regulation laws

The analyzer runs the existing offline DS model (`research/models/simulate_ds_passive.py`)
with explicit synthetic internal feedback (internal `3B7/3BD/3C4/3C4` values
are not captured by telemetry; all model numbers below are synthetic
sensitivities, not fitted physical predictions).

### 7.1 ARM schedule comparison on historical measurements

Using measured `t_raw` from the windows above, the V120 conditional formula
would produce the `Blo` values in Section 6.1. V112 always writes
`Blo=-Pmax` (schedule numeric about `-10000 W` for the 10K model table row;
Pmax helper `0x4875C` scales by table voltage factor). The branch result is
highly dependent on the unobserved `threshold_raw` and the default-disabled
flag; historical battery behavior contradicts an active non-negative-threshold
branch.

### 7.2 DS law comparison under identical synthetic feedback

| Synthetic feedback `(x,y)` | V112 Self-use symmetric `±10000` final_arg | V120 Self-use default `±10000` | V120 branch `Blo=-7` | V120 branch `Blo=0` | V120 Passive `Blo=200/Bup=400` | V112 Passive `Blo=200/Bup=400` |
|---|---:|---:|---:|---:|---:|---:|
| `(0,0)` | 0 | 0 | 0 | 0 | -200 | -200 |
| `(-60,-220)` | +320 | +380 | +7 | 0 | -200 | -200 |
| `(-60,0)` | -120 | -60 | -60 | -60 | -200 | -200 |
| `(20,-20)` | +80 | +60 | +7 | 0 | -200 | -200 |
| `(60,40)` | +40 | -20 | -20 | -20 | -200 | -200 |

- Under symmetric mode-0 bounds and 441 synthetic feedback grid points
  (`x,y ∈ [-200,200]` step 20), V120 vs V112 final_arg signs differed in
  **70/441 (15.9%)** points (e.g. `(60,40)`: V112 +40 vs V120 −20). Thus the
  **DS law difference**, not the conditional branch, has the numerical
  capacity to reverse direction for some feedback states. This is a
  capability result only; it is not proof for the historical ARI/Labor
  windows because their internal feedback and hidden flags were not captured.
- Active branch `Blo=-7` or `0` clamps positive/discharge-side requests to
  +7 or 0 respectively, while leaving negative/charge-side values unchanged
  (e.g. `(-60,0)` remains −60/−60). This directly contradicts using the branch
  as a charging enhancer or as the cause of ARI's extra discharge.
- Passive `Blo=200/Bup=400` gives −200 (charge-side) for both V120/V112 under
  zero feedback; the current preserved window matches this schedule and
  observed +200 W battery mean.

### 7.3 Evidence supporting or contradicting the firmware-difference hypothesis

**Supports a broader firmware/regulation difference (not the branch):**
- V120 and V112 DS regulation truly differ (state maps, hysteresis/dwell,
  helper/factor, V112 `3B7@26` residual sentinel, V112 `absf32` on P2 phases);
  synthetic equal-feedback scans show sign differences in 15.9% of points.
- Historical matched ARI vs Labor Self-use had opposite battery/inverter signs
  despite similar reported PCC current/LOAD boundary; this is compatible with
  a DS/DM/plant/phase-boundary difference.

**Contradicts the `0x15A2` branch as explanation:**
- V120 branch requires default-disabled persisted flag `0x4051=0` (reset
  default 1); no evidence/write exists.
- Historical ARI Self-use battery discharge mean −51.7 W (range down to
  −350 W) is incompatible with the branch's nonnegative-threshold discharge
  cap (mean ≤~8 numeric W at threshold 0).
- If active, branch can only reduce discharge, which would make ARI *more
  favorable*, not explain ARI's 129 W more-negative battery relative to Labor.
- Current 16:35–16:45 window was Passive mode 3 (branch not called); post-
  restoration Self-use window also contains −140 W discharge excursions
  inconsistent with the cap.
- The observed 100 W Passive charging and 200 W DC-supported Passive charging
  track explicit `Blo` setpoints, not `0x15A2`.
- Exact unit mismatch (raw-count residual stored in Watt schedule field)
  makes the branch's practical effect even smaller/unclear when threshold is 0.

## 8. Passive/mode bypass and reproducing V112 behaviour

- **Passive mode 3 (`0x1110=3`) bypasses the branch by design** and uses the
  explicit `0x1187/6` `Gdes/Blo/Bup` schedule. This is physically evidenced in
  the current preserved window: Passive `0/200/400` produced exactly
  +200.00 W battery over 785 cycles with the DC supply connected; no
  `0x15A2` execution is possible in mode 3.
- At the ARM→DS schedule layer, Passive `Gdes=0, Blo=-Pmax, Bup=+Pmax` (if
  written with a reviewed/authorized signed schedule) would reproduce the
  V112 Self-use symmetric record; however the HYD reviewer envelope and
  safety authorization limit Passive tests (currently `Blo -200..400`,
  `Bup 0..400`, `Gdes -500..400`), and it still runs **V120 DS regulation**,
  not V112 DS law. It also writes explicit bounds rather than the mode-0
  generated record.
- Other modes 1/2/4 bypass `0x1574` via separate handlers but are not
  equivalent to V112 Self-use: TOU/timed modes are uncommissioned, Mode 4 has
  its own P4/P5/threshold state machine and is restricted, and none changes
  the V120/V112 DS law.
- **Most practical consequence:** because the branch is normally disabled and
  is not the charging cause, Passive mode 3 is the existing supported mode
  that gives direct deterministic battery targeting and bypasses any residual
  Self-use uncertainty. The most promising practical path is to use Passive
  mode with an explicit reviewed target (e.g. Blo=100 W/Bup=400 W, or the
  currently justified target) under independent AC/PCC and calibrated DC
  battery metering. Under the operator-confirmed current baseline, the former
  200 W external DC supply is physically disconnected and zero PV input applies;
  preserve earlier DC-supported windows separately and do not assume/reconnect
  the former supply. Do not write `0x4051` or `0x4052`; do not rely on the
  Self-use branch or `0x04AF`; V112 migration remains NO-GO pending written
  SOFAR confirmation.

## 9. Evidence classification and open items

- **Verified static:** addresses, conditions, default reset values, poll/copy
  path, threshold source and `/10` scaling, overflow guard, `Pmax` helper
  table row (10000 W), raw-count/Watt field mismatch, DS frame/handler/
  regulator propagation, V112 absence of the branch, Passive handler bypass.
- **Verified measured arithmetic:** historical ARI Self-use `t_raw` and
  conditional predicted Blo under thresholds; current 16:35–16:45 actual
  mode3 schedule `0/200/400` and battery +200 W; post-restore mode0/0/0 with
  DC-supported +90.6 W mean and −140 W discharge excursions; synthetic model
  comparison clearly labeled synthetic.
- **Unresolved / not claimed:** actual runtime values of internal slave-1
  register `0xA1` nibble and `0x0093–94` threshold, actual NVM `0x4040–4053`
  contents, identity/units of internal slave-1 peer, exact runtime DS
  `3B7/3BD/3C4/3C5/3C6` feedback and hidden flags, and causal uniqueness of
  historical ARI/Labor opposite battery signs. No physical command or
  configuration change was made.
