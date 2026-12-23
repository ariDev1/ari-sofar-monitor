# Battery converter channel state machine and ARI low-charge → Blo-tracking transition

Status: 2026-12-23, read-only offline firmware/model/preserved-evidence
investigation on branch `research/external-energy-management`, following
commit `e39d46b` and the reviewed matched-feedback contribution. No physical
command, configuration change, firmware modification/deployment, service
restart, electrical change or DC-supply removal was performed.

> **Current-baseline note (operator confirmation, 2026-12-23):** the temporary
> 200 W external DC supply was **physically disconnected** for the
> capacitor-only experiments, including the 20:31 UTC observation. The current
> ARI baseline is external DC supply physically disconnected, zero PV input,
> delta capacitors connected to AC LOAD, normal grid-connected operation. This
> report's DC-supported measurements are preserved historical evidence only;
> do not assume the former supply is connected in future investigations.

Related authoritative documents:

- [V120005/V112351 DS regulation sign regions](ds-regulation-sign-regions-20261223.md)
- [Reviewed matched-feedback findings](sofar_feedback_findings.md)
- [ARI/Labor internal power regulation and DC bus](ari-labor-internal-power-regulation-dc-bus.md) §9.14–§9.26
- [V120005 Self-use branch 0x15A2](selfuse-conditional-branch-0x15a2-20261223.md)

Reusable tools/tests added or extended:

- `research/models/simulate_ds_passive.py --channel-state`
- `research/measurement/analyze_channel_transition.py` / `test_channel_transition.py`
- `research/measurement/sofar_matched_feedback.py` / `test_sofar_matched_feedback.py`
- `research/models/test_ds_passive_invariants.py` (23 focused tests)

## 1. Executive findings

1. **F146 is a four-slot non-negative array populated from a shared scale and
   four per-channel inputs:** `F146[i] = max(3C5@04 * EF00[i], 0.001)`.
   `EF00[0..3]` and `3C5@04` are DS-internal values not exposed by Modbus
   telemetry; `EF00` also appears as the denominator of the reciprocal
   per-channel reference `F45A/F41A = F248*F2D6/max(EF00,1)`. Individual slot
   contributions are therefore real, unbounded/unknown in telemetry, and any
   non-positive EF00/E product collapses to the 0.001 floor rather than zero.
2. **F15E is an asymmetric selector, not a simple 4-bit mask.** Only
   `F15E[0]` or `F15E[1]` selects the alternative helper path. In that path:
   - `bit7=1` sums all four `F146[i]` (cap 22,000 W), independent of `Blo`;
   - `F15E[0]=1` alone adds `F146[0] + F14E[1]` (F14E[1]=L when L>0.9);
   - `F15E[0]=F15E[1]=1` adds `F146[0]+F146[1]`, independent of Blo;
   - `F15E[2]` alone does not select the path; entries 2/3 are skipped unless
     `bit7` or their own F15E bit selects them while the path is active;
   - when L<=0.9, F14E[0/1] are recomputed as
     `max(arg-F146[1],0)`/`max(arg-F146[0],0)`; entries 2/3 retain old values.
3. **`3C5@22 bit7` is the alternative-regulation-path flag.** New ARM
   disassembly of V120 `2A96C` confirms its periodic protocol-1 command-`0x20`
   flag word `0x040003E6`: bit8 (`0x100`, decoded to `3C5@22 bit7`) is set
   when ARM byte `0x20001059` is nonzero and cleared otherwise; bit9 is set
   only when `[0x04000084+2] == 0xB`; bit10 is set when that word is zero and
   `[0x04000084+0x18]` is in `{0,4,5,6}`. The same builder touches only bits
   8–10; it does **not** set bits 11–14, so `F15E[0/1]` and `F15A[0/1]` are
   not driven by this inspected periodic builder (possible other writers
   remain outside this result). `0x20001059`'s writer/physical meaning was not
   located in the present trace; runtime `bit7` remains unverified.
4. **The verified regulation chain stops at intermediate limits, not at
   measured battery current.** `final_arg -> 876AA/87BEB` writes signed
   charge/discharge limits `3CF@26/@28` (V112 `3CE@26/@28`) and updates offset
   state `3C2@3A/@22`; only channels with state byte 3 or 4 enter the
   channel body; per-channel helpers `89571/891BC` maintain counters,
   thresholds 25/170/200/300/440/780 W-scale, factors/limits and reciprocal
   reference `F45A/F41A = F248*F2D6/max(EF00,1)`; V120 `91A02` bounds
   `3CF@24/@2A` from `3CF@26/@28`, and `91B0C` computes per-channel reference
   values from `3B9@1E`, `EF00/EF40/EF48`, `3C5@22 bit13/14` and F440 records.
   Exact conversion to PWM/current telemetry remains unproven.
5. **ARI's preserved transition is bracketable at the request level but not
   uniquely attributable to one hidden variable.** Across 2026-12-19 and
   2026-12-22 zero-PV Passive intervals, low-pinned charging spans roughly
   **4.6–27.8 W** with non-triggering `Blo` requests up to **209 W**; minimum
   observed low→tracking trigger `Blo` is **250 W** (with direct initial
   tracking at `Blo=240 W` in one session). Once triggered, battery tracks
   `Blo` approximately 1:1 down to 50 W and the latch resets across the
   mode-0/restore boundary. Two mechanisms remain consistent with this
   evidence: (a) `bit7/F15E/F146` alternative path active before the trigger
   and cleared afterwards, giving a Blo-independent low bound; or (b) default
   `U/L` path (`final_arg ~ -Blo`) with downstream channel-state/EF00/factor
   regulation limiting actual converter request to a small value until the
   high request crosses a channel-state transition. No existing Modbus
   telemetry exposes the distinguishing internal state.
6. **Observable state proxy:** response of battery power/current to the
   Passive `Blo` request (tracking ratio ≈1 versus pinned ~5–28 W), together
   with coupled inverter AC/PCC changes, identifies the state externally.
   SOC, temperature, DC bus, readable BMS alarms/limits and operating state
   did not explain the transition; BMS realtime current showed only a
   transient 4.5→2.5→0 A spike while charging continued. There is no direct
   Modbus register for `bit7`, `F15E`, `F146`, `EF00`, F14E or channel
   state/substate.
7. **Supported control/restoration:** mode 3 Passive plus a high `Blo` request
   (observed bracket 209 W < trigger ≤240–250 W; tested triggers 250–350 W,
   `Bup=400`) is the only verified manufacturer-supported trigger; `Gdes`
   variations below threshold and `Bup` changes below triggering request did
   not trigger; restoring mode 0/schedule `0/0/0` clears the triggered state.
   Q/PF, feed-in, remote/active limits, UBS and `0x1069` have no verified path
   to these internal channels. Do not write undocumented flags or remove the
   DC supply.

## 2. F146 individual channel contributions and EF00 scaling inputs

Static population `0x887C0` V120 / `0x889D0` V112:

```text
F146[i] = max(3C5@04 * EF00[i], 0.001)        i = 0..3
```

- `3C5@04` is a shared internal scaling value; `EF00[0..3]` are four
  per-channel inputs; the floor constant is `0x3A83126F = 0.001`.
- `EF00[i]` and `3C5@04` are not in Modbus telemetry; their units/physical
  meaning (power/current/reference base) are inferred from downstream use, not
  symbol-proven. `EF00` also appears in the reciprocal reference
  `F45A/F41A = F248*F2D6/max(EF00,1)`, so it is not a harmless alias: it
  scales both the alternative helper contributions and channel-reference
  normalization.
- A zero/negative/scaled-to-≤0.001 entry contributes the floor 0.001, not
  exactly zero. If all four channels are active with equal `3C5@04*EF00`, the
  total is four times one entry; if only one slot is non-floor, the lower
  source is one slot's contribution. The model outputs these individual
  slot values explicitly (`--channel-state`); all examples are synthetic.

Examples from the verified population formula (all synthetic):

| `3C5@04` | `EF00[0..3]` | `F146[0..3]` | Total |
|---:|---|---|---:|
| 1.0 | `[10, 5, 0, -5]` | `[10, 5, 0.001, 0.001]` | 15.002 |
| 2.0 | `[10, 5, 0, 3]` | `[20, 10, 0.001, 6]` | 36.001 |
| 0.25 | `[12.5, 12.5, 12.5, 12.5]` | `[3.125]*4` | 12.500 |
| 1.0 | `[12.5, 0, 0, 0]` | `[12.5, 0.001, 0.001, 0.001]` | 12.503 |

The last two illustrate why the preserved low branch (≈4.6–27.8 W) cannot
identify `3C5@04`/`EF00`: many combinations of one/few active channels or
smaller scale produce the same observed tens-of-watts range. No fitted value
is claimed.

## 3. F15E selection and the `3C5@22 bit7` alternative regulation path

### 3.1 Exact helper branch order and per-slot selection

Helper bound source order (`8AF8C` V120 / `8AF50` V112):

1. `3C5@22 bit9` set → upper = lower = +22,000 W.
2. else `bit7` set **or** `F15E[0]`/`F15E[1]` nonzero → per-channel
   `F146/F14E` path, upper +22,000 W.
3. else `F26 != 0` → upper = lower = 0.
4. else `3C2@38==0`/`3C2@2A==0` or `3E9/3E8@38!=0` or `L>0.9` → `U/L`
   (schedule `Bup/Blo` ramps).
5. else → `±3E6/3E5@08` scale source.

Exact array-path per-slot behavior (verified and regression-tested):

- Path selection prerequisite is `bit7 != 0 or F15E[0] != 0 or F15E[1] != 0`;
  `F15E[2]/[3]` alone do **not** select it.
- If `L > 0.9`, all four `F14E` entries are written with `L`. If `L <= 0.9`,
  only entries 0 and 1 are rewritten:
  `F14E[0] = max(arg - F146[1], 0)`,
  `F14E[1] = max(arg - F146[0], 0)`; entries 2/3 retain prior values.
- Summation loop `r=0..3`: add `F146[r]` if `bit7` or `F15E[r]` is nonzero;
  else add `F14E[r]` only when `r` is 0 or 1 (mask `(r & 0xFFFE) == 0`);
  entries 2/3 are skipped when their F146 is not selected. Total is capped at
  22,000 W and becomes the lower source; upper source is +22,000 W.

Illustrative per-slot matrix for synthetic `F146=[12.5,7.5,5,2.5]`, `L=50`:

| Flags | Contributions `[r0,r1,r2,r3]` | Total | Dependence on Blo |
|---|---|---:|---|
| `bit7=1` | `[12.5,7.5,5,2.5]` | 27.5 | none |
| `F15E=[1,0,0,0]` | `[12.5, L, 0,0]` | 62.5 | `F146[0] + Blo` (when L>0.9) |
| `F15E=[1,1,0,0]` | `[12.5,7.5,0,0]` | 20.0 | none |
| `F15E=[1,1,1,1]` | `[12.5,7.5,5,2.5]` | 27.5 | none |
| `F15E=[0,0,1,0]` | path not selected; default U/L | 50.0 (at Blo=50) | Blo |
| `F15E=[1,0,1,0]`, L=0.5, arg=20 | `[12.5,7.5,5,0]` | 25.0 | depends on arg/F146/F14E |

### 3.2 Newly verified ARM flag source (V120)

Disassembly of `ESHV_ARM.bin` `0x2A96C..0x2AD78` (read-only, capstone; no
device access) confirms the periodic protocol-1 command-`0x20` builder:

- It copies current `0x04000C74` schedule words (`Gdes/Blo/Bup`) into frame
  bytes and builds flag word `0x040003E6`.
- `0x20001059 != 0` sets bit `0x100` (bit 8); zero clears it. DS parser
  `0x8C0CA` maps flag bit8 to `3C5@22 bit7`.
- `0x04000084` halfword at `+2 == 0xB` sets bit `0x200` (bit 9); otherwise
  clears it. With that halfword zero, `+0x18` in `{0,4,5,6}` sets bit
  `0x400` (bit 10); otherwise clears it.
- Bits 11–14 (`F15E`/`F15A` source bits per §9.18.6) are not written by this
  builder in the inspected path. `0x20001059` is read once here; its writer
  and physical meaning were not located in this pass, so runtime `bit7`
  cannot be reconstructed from Modbus telemetry.
- `0x2000105F` (`!=5`/`==5`/`==6` control of bytes `0x13/0x14`) affects
  frame mode/status bytes, not the bit8-10 flag bits directly.

This establishes the only located ordinary writer of `bit7` is ARM status
byte `0x20001059`, not the Modbus schedule magnitude. That makes a direct
"Blo>threshold clears bit7" link unproven; if `bit7` is the pre-trigger path,
its change must come from an ARM status/state change or another writer, or
from a downstream channel-state transition rather than helper bit7.

## 4. Downstream maps: regulation limits → converter current requests

The verified static chain beyond `final_arg`:

```text
final_arg = -H * factor                         (87BA5/88507)
        │
        ▼
allocator 876AA (V120) / 87BEB (V112)
  special branch: 3B7@1E!=0/V112 3B7@16, 3DF/3DE bits5/6, mode==1
                  -> 3CF/3CE@26=-22000, @28=+22000, offset=0
  else offset 3C2@3A / 3C2@22 updates ±5/pass [0,22000]
       from 3B9@1E > 3B7@2C-10 (V112 3B7@24)
  final_arg > 0  -> 3CF@28=min(final_arg,22000), @26=-440-offset
  final_arg <=0  -> 3CF@28=+440, @26=max(final_arg-offset,-22000)
        │
        ▼
4-channel allocator/feedback loop
  only channel state byte (F47F/F43F stride 0x40) == 3 or 4 enters body
  helper 89571 (V120) / 891BC (V112):
    counters F0F4/F0EC/F0F0/F0F8/F0C8/F110; thresholds
    25/170/200/300/440/780 W-scale constants; limits/factors
    F2C8/F2D8/F2D6/F296/F1C8/F108; F257/F217 flags
  global state 3C6@0C updates ±0.05/pass from EF08 > F19C over state-4
  reciprocal reference F45A/F41A = F248 * F2D6 / max(EF00,1)
        │
        ▼
V120 91A02: bounds 3CF@24/@2A from 3CF@26/@28 (base 3CF@2E*3CF@20;
             mode 3DF@33==1 substitutes fixed 360/-120 bounds)
V120 91B0C and related loops: per-channel current/power references from
  3B9@1E, EF00/EF40/EF48, 3C5@22 bit13/14, F440 records
V112 parallel path around 891BC/3CE
        │
        ▼
 physical converter/PWM and reported battery power/current
 (exact mapping not symbolically proven; battery telemetry is separate)
```

Important consequences:

- `final_arg` is not battery watts. At zero offset, `final_arg=-50` gives
  `3CF@26=-50` (charge limit) and `+440` discharge limit; the allocator itself
  does **not** reduce Blo=50 to ~10 W. A ~10 W pre-trigger output therefore
  requires either an alternative helper output (~10 W) or attenuation in the
  channel loop/current-request stage/plant.
- Only state-3/4 channels enter the allocator body; illustrative equal-share
  counterfactual (`channel_allocation_counterfactual`) for total 50 W and
  count 4 gives 12.5 W structural delivered with `[4,0,0,0]` versus 50 W with
  `[4,4,4,4]`. Equal split is a stated scenario assumption, not a proven
  sharing equation; actual per-channel factors/EF00/state/counters can
  attenuate or redistribute.
- `EF00` is doubly important: it sets nonnegative `F146` weights via
  `3C5@04*EF00` and appears in the reciprocal reference denominator
  `max(EF00,1)`. `F45A/F41A` is an intermediate reciprocal reference, not the
  reported battery current; no Modbus telemetry exposes `F248`, `F2D6`, `EF00`,
  channel factors, counters or state bytes.
- V112 has parallel relocated channel logic and the additional `3B7@26=b-H`
  residual/DM `p1C@26` path; V112 cannot be treated as identical downstream.

## 5. What causes ARI's ~10 W → sustained Blo tracking transition?

### 5.1 Preserved evidence (reported telemetry; zero-PV Dec 2026 sessions)

`analyze_channel_transition.py` over the preserved 2026-12-22 manual ARI
bundles (plus the already documented 2026-12-19 snapshot) finds:

- **Low-pinned branch:** 42 Passive intervals with `Blo >= 50 W` and battery
  means **4.631–27.826 W** (mostly ~9–23 W; still low even at `Blo=209 W`).
  Examples: `Blo=50/100/166/200/207/209` with battery ~4.6–26.3 W.
- **Trigger observations:** 9 same-session low→tracking transitions:
  trigger `Blo` values `250, 300, 300, 321, 323, 338, 350, 350, 350` W (all
  with `Bup=400`). One session (`c1ccb248`) starts with `Blo=240` tracking
  directly (no preceding low interval sampled). Thus observed low-pinned max
  request is **209 W** and observed low→tracking minimum trigger is **250 W**;
  the true internal transition threshold/state lies in the hidden state and
  cannot be narrowed to an exact firmware constant from this evidence.
- **Post-trigger tracking:** subsequent `Blo` steps down to 50/90/100/110/150
  W track battery ~1:1; it is not a static function of the initial high
  request (e.g. `350→150→100→50` tracks each). A clean mode-0/schedule restore
  followed by a new Passive session returns to the low branch (e.g. `Blo=50`
  ~4.6 W in `6bc55b5a`), showing the triggered state resets at the
  mode/restoration boundary.
- **Current DC-supported window is separate:** preserved 2026-12-23
  16:35–16:45 UTC mode 3 Passive `0/200/400` has battery exactly +200 W
  while PV1 is 187.82 W. It is already in tracking at Blo=200, but this is
  not zero-PV evidence and cannot establish a lower trigger threshold; it is
  explicitly separated in the analyzer (`current_DC_supported_not_zero_PV`).
- Dec 2026-12-19 snapshot independently shows the same pattern: pre-trigger
  Blo up to 136 W (battery ~10.8–11.1 W), then `Blo=320/Bup=400` triggers
  +320 W within ~3.6 s and later Blo 240/66/50 tracks +240/+69.3/+50 W.

### 5.2 Candidate firmware mechanisms and discrimination

| Candidate | Consistent with low branch / trigger / tracking? | Missing proof / discriminating evidence |
|---|---|---|
| **A. Alternative helper path `3C5@22 bit7` (or F15E/F146) active pre-trigger, cleared/reset at trigger** | `bit7=1` gives Blo-independent lower bound = sum(`F146`), easily ~10–28 W; switching to default `U/L` gives exact Blo tracking after trigger; F15E unlikely due builder zero bits 11–12. | No static link from high `Blo` request to `0x20001059`/bit8/bit7; `bit7` writer/meaning not traced; F146/EF00 varying definitions unknown. Pre-trigger if bit7 active, helper/final_arg should be ~10–28 W rather than -Blo; `3CF@26` limit should also be ~10–28 W. |
| **B. Default `U/L` helper (`final_arg ~ -Blo`) plus downstream channel-state / EF00/factor/current-request cap** | Allocator/current-request stage can attenuate; channel state/counters/thresholds 25/170/200/300/440/780 W-scale can latch a high-request transition; after trigger later lower Blo tracks; saved state resets at mode restore. | Exact channel transition rule/threshold and whether pre-trigger final_arg is -Blo are not exposed; `EF00`/F146/F15E/bit7/channel state unobserved. Predicts internal `3CF@26 ~ -Blo` pre-trigger and attenuation downstream in per-channel references. |
| **C. `3C5@22 bit9` or `F26`/scale branch alone** | `bit9=1` forces ±22,000 W; `F26=1` forces 0/0; else scale branch only if L≤0.9 and flag gates. | Counterfactual model rules out each alone for stable ~10–28 W low branch; not a primary cause. |
| **D. Downstream channel state/plant ceiling only with Blocker helper** | Channel states 3/4 count/factors/plant could cap visible battery response; no helper path change needed. | Does not by itself explain Blo-independent ~4.6–27.8 W across Blo 50→209 unless EF00/factor ceiling is fixed; high-request transition still needs a channel state latch/threshold. |

**Honest conclusion:** existing static and reported evidence does not uniquely
identify A (helper bit7/F146 switch) versus B/D (downstream channel state /
EF00 current-request transition). Both require hidden DS state that is not in
Modbus telemetry. The new ARM result narrows the `bit7` writer to ARM status
byte `0x20001059` (not schedule magnitude), slightly disfavouring a direct
"Blo clears bit7" mechanism, while the observed request bracket (209→~250 W)
is compatible with a channel-state threshold near the documented 200/300
W-scale constants. The decisive internal capture/definition needs
`3C5@22` bits 7/9/12-14, `F15E/F15A`, `F146/EF00/3C5@04`, `F257/F217`,
channel states/substates/counters, `3CF/3CE@26/28`, and `F45A/F41A` — or
manufacturer definitions of these fields.

### 5.3 Observable indicators at the transition

From preserved raw/reported cycles (Dec 19 and Dec 22):

| Indicator | Pre-trigger low branch | At/after trigger | Reliability |
|---|---|---|---|
| Battery power/current vs Blo | ~4.6–27.8 W, weak/not 1:1; battery current ~0.01–0.05 A | ~1:1 tracking of Blo (e.g. +320 W at Blo320; +100 W at Blo100; +50 W at Blo50); battery current ≈P/V (~0.13 A at 50 W, 0.81 A at 320 W) | **Primary observable state proxy**, reported 10 W power quantization/0.01 A current quantization |
| Battery voltage | ~394–400 V baseline | rises ~5–6 V with charge current (e.g. ~394→400 V); not a state bit | Secondary physical correlate; not unique |
| Inverter AC total | near +10 W output or small; phases mixed | large negative absorption (~−306 W at320, −35 W at50; phases negative except residual asymmetry) | Coupled with battery; reported total 10 W |
| Reported PCC raw total | ~−50 to −60 W baseline | scales with charge/import (~−377 W at320, −107 W at50) | Coupled; not independent meter |
| DC bus voltage | ~674–680 V | no step (~677–679 V) | Not explanatory |
| SOC/temperature/operating state | stable | unchanged (each session; e.g. SOC58%, temp7°C, state2) | Not trigger |
| BMS alarms/limits/protection words | unchanged `[4096,0]` alarm, `[266,1333]` current limits, zero fault/protection | unchanged | Readable BMS state does not show trigger; unread dynamic permissions remain gap |
| BMS realtime current | 0.0 A before Dec19 trigger | transient 4.5 A @+2.1 s →2.5 A →0 A while battery charging continued | Coincident transient, not reliable indicator |
| Timing | first telemetry change ~2.8–2.9 s after write; settle ~3.6–5.1 s (Dec19); Dec22 first fresh ~1.25 s, settle 3.8–5.1 s | — | Includes acquisition/plant latency; not DS pass rate |

No Modbus register exposes bit7/F15E/F146/EF00/F14E/channel state; an external
observer can only classify the effective state from response to a Passive
request (tracking ratio) and coupled electrical changes.

## 6. Manufacturer-supported controls influencing the transition

- **Verified control:** mode 3 Passive + `0x1187/6` schedule with a high `Blo`
  request (`Bup=400`) is the only observed trigger; preserved non-triggering
  requests reached Blo=209 W and observed low→tracking triggers were
  Blo=250–350 W (with one direct initial tracking at Blo=240 W). Raising Blo
  above the hidden bracket while in mode 3 is therefore the documented
  lever—but it requires explicit owner authorization and exact readback,
  and is not performed here.
- **Restoration/reset:** return to mode 0 and schedule `0/0/0` resets the
  triggered state; a new Passive session at Blo=50 returned to low branch.
  This is a supported operational reset (not a hidden flag write).
- **`Gdes`/`Bup`:** Gdes variations −500…+200 W below trigger did not trigger
  or lift the low branch materially; Bup=238 vs 400 at Blo100 remained low;
  post-trigger zero-PV Gdes sweeps are measured null. `Bup` can cap output at
  400 W when PV-supported and Gdes positive above threshold; not a trigger.
- **Not verified/unsupported as channel controls:** Q/PF (`0x1108/9`/remote
  flags), feed-in `0x1023/2`, active/export/import limits, remote on/off,
  UBS `0x1038`, PCC bias `0x1069`, `0x1060`. None has a traced path to
  `F146/F15E/bit7/EF00`/channel state; do not write them to influence this
  transition. Mode 4 Peak Shaving is restricted/uncommissioned and not
  equivalent; TOU/timed modes uncommissioned.
- **External operating conditions:** PV/DC input, load/capacitor topology,
  battery SOC/voltage/current/BMS limits, phase currents, DC-bus level and
  temperature alter physical feedback and voltage/current response. The
  historical 200 W DC-supported window changed PV1/DC operating point and must
  remain separate from zero-PV trigger evidence; that supply is now
  operator-confirmed physically disconnected (current baseline: zero PV,
  delta capacitors on AC LOAD, normal grid-connected operation). Do not assume
  it connected. No readable BMS permission change explains the preserved
  zero-PV trigger; unread dynamic BMS permissions are an explicit gap.

## 7. Proposed next discriminating investigation (offline/authorized only)

1. **Manufacturer/internal definition request (no physical action):** request
   definitions/units/causal rules for `EF00[0..3]`, `3C5@04`, `F146/F14E`,
   `F15E/F15A`, `3C5@22` bits 7/9/12–14, per-channel state/substate and
   `F0F4/F0EC/F0F0/F0F8/F0C8/F110`, `F2C8/F2D8/F2D6`, `F45A/F41A`, `F248`,
   and the ARM byte `0x20001059`/protocol-1 command-`0x20` flags; ask whether
   any documented register selects or resets the channel state.
2. **Read-only internal capture if accessible** during an already-authorized
   Passive trigger comparison: record pre-trigger helper source
   (`3C5@22 bit7`/F15E/F146/EF00), `3CF/3CE@26/28`, allocator offset, channel
   states/counters/factors and `F45A/F41A`; this alone distinguishes Candidate
   A (pre-trigger `final_arg`~10–28 W, bit7/F15E active) from Candidate B
   (pre-trigger `final_arg~-Blo`, attenuation downstream).
3. **If physical testing is later separately authorized:** one matched
   `Blo=200` (known low branch) vs `Blo=250/300` (trigger) zero-PV comparison
   with synchronized independent AC/PCC and DC battery metering, preserving
   exact readbacks/restoration and keeping DC disconnected only if explicitly
   authorized. Do not perform further blind threshold sweeps without internal
   state capture or independent metering.

## 8. Evidence classification

- **Firmware-proven static:** F146 population/floor; F15E per-slot selection
  and F14E update; helper branch order; `3C5@22 bit7` source mapping; ARM
  builder `2A96C` flag bits8–10 sources and absence of bits11–14 writes;
  allocator `876AA/87BEB` limits/offset/special branch; channel state-3/4
  eligibility; per-channel helper/factors/reciprocal reference; `91A02`/`91B0C`
  downstream references; no Modbus selector for `F146/F15E/bit7/EF00` or
  channel state.
- **Synthetic model:** F146 slot examples, F15E/bit7 contribution matrices,
  synthetic bit7→default transition sequence, EF00 scaling/reciprocal
  reference, equal-share channel eligibility counterfactual; not measured
  runtime state.
- **Verified measured/reported arithmetic:** 2026-12-22 and 2026-12-19
  low-branch/trigger/tracking intervals, request bracket, transition deltas,
  timing, BMS/aux unchanged states, historical DC-supported 0/200/400 +200 W
  window kept separate; all reported telemetry unless marked independent;
  no independent calibrated AC/DC meter exists.
- **Unproven/unavailable:** runtime bit7/F15E/F146/F14E/EF00/3C5@04,
  channel states/counters/factors, ARM byte `0x20001059` writer/semantics,
  exact channel transition threshold/rule, conversion from limits to PWM/
  physical current, and unique causal attribution of the ARI transition.
