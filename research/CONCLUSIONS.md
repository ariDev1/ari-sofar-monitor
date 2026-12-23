# Consolidated research conclusions (as of 2026-12-23)

This is a concise index of current conclusions; authoritative derivations,
addresses and evidence classifications remain in `docs/research/`.

## Passive charging reproduction at ~21:48 UTC with Bup=300 W (2026-12-23)

Full report: [`docs/research/ari-passive-reproduction-2148-20261223.md`](../docs/research/ari-passive-reproduction-2148-20261223.md);
analyzer/test `research/measurement/analyze_ari_reproduction_2148_20261223.py`
/ `test_ari_reproduction_2148_20261223.py`.

- **Preserved evidence:** read-only SHA-256-verified bundle
  `.private-evidence/observation-20261223T2148Z-ari-reproduction` (21:15–latest
  telemetry: 2,679 cycles, 143,353 measurements, 22,816 blocks, 4,932 aux
  snapshots, 8,002 aux blocks, 7,996 aux values; full audit/System Log/recovery
  snapshots; available Emonio snapshot) plus follow-up
  `observation-20261223T2148Z-ari-reproduction-followup-20261223T215216Z`
  (181 cycles through 21:52:15.715). No active-session interruption, command,
  deployment, restoration or service change was made by this investigation.
- **Chronology/config:** old `c45a` session restored `0/0/0` at
  `21:45:54.086840`; intermediate `5c1b340c…` applied `0/100/400` at
  `21:47:31.507400`, battery `+100 W` by `21:47:33.942542` (+2.435 s) for
  24 samples, then restored `0/0/0` at `21:47:54.138034`; active 120-minute
  session `06634157…` applied `0/100/300` at `21:48:27.950274` raw
  `[0,0,0,100,0,300]` (match=true), battery `20 W` at `21:48:28.402304`,
  `+100.0 W` at `21:48:30.402029` (+2.452 s), all 302 settled samples
  `21:48:31–21:52:15.715` at `+100.0 W` (224.667 s; session still in progress).
- **Mode/activation:** mode readbacks `[3]` continuously throughout
  `21:15–21:50`; no mode command after `20:03:03.835310`; **no new high-`Blo`
  activation** in intermediate/new session; last high-`Blo` was `Blo=250` at
  `20:27:13.581107` in the same continuous mode-3 entry. Tracking survived
  session transitions, schedule restores and an intermediate schedule pass.
- **Three-case comparison:** 20:31 (`−100/100/400`, triggered after high-`Blo`),
  21:15 (`−100/100/400`, direct restore, no new high-`Blo`) and 21:48
  (`0/100/300`, direct after intermediate/restore, no new high-`Blo`) all give
  battery `+100.0 W`, current `0.26 A`, 7 °C, SOC 70 %, PCC import
  `160/153.6/152.5 W`, inverter `−86.6/−79.9/−82.6 W`, calculated reactive
  magnitude `7341/7369/7407 var`, residual `+13.4/+20.1/+17.4 W`. `Blo=100`
  alone governed the sustained battery plateau across `Gdes −100/0` and `Bup
  400/300`; `Bup` is a ceiling and `Gdes` a grid target, not the sustained
  charge setpoint. Historical fresh mode-3 low-branch cases show direct
  schedule activation alone is not generally sufficient; persistent
  activation/history is further favoured, while the exact internal state
  remains unresolved.
- **Emonio/SOFAR ~151 W discrepancy:** 20:31 screenshot difference `151.1358 W`
  (`0.995034°` at Q −8701.7881 var); 21:48 difference `150.9996 W`
  (`1.024025°` at Q −8447.7646 var). Despite Emonio P falling `9.8638 W` and
  reactive magnitude `254.02 var`, the discrepancy changed only `−0.1362 W`
  while SOFAR import fell 10 W — arithmetically consistent with a near-fixed
  ~1° phase-angle/CT/boundary error at ~8.4–8.7 kvar (1° tangent equals
  ~147–152 W). The ~20 W MacBook/Omarchy adapter operator estimate is inside
  the boundary note, not measured/subtracted and no disconnection experiment
  was requested. Available raw Emonio recording still ends `20:53:08` and does
  not cover 21:48; both screenshots are operator-supplied external evidence.
- **Sustained energy:** over `21:48:31–21:52:15.715` (302 cycles, 224.667 s),
  battery `+100 W` → `6.24 Wh`, inverter draw `5.43 Wh`, `0x04AF` load
  `4.37 Wh`, PCC import `9.83 Wh`, PV 0, residual `+13.05 W` (V×I `+17.19 W`),
  AC partition residual `+0.46 W`. The instantaneous Emonio `9.0004 W` for
  89.6 s (~0.224 Wh) cannot supply inverter+load energy; no net energy gain
  established. Decisive unresolved test remains fresh mode-3 entry with direct
  `0/100/300` or `−100/100/400` without prior high-`Blo`; no commands sent.

## Passive charging reproduction after restoration (~21:15 UTC, 2026-12-23)

Full separate-case report:
[`docs/research/ari-passive-reproduction-restoration-20261223.md`](../docs/research/ari-passive-reproduction-restoration-20261223.md);
analyzer/test `research/measurement/analyze_ari_reproduction_20261223.py` /
`test_ari_reproduction_20261223.py`.

- **Preserved private evidence:** read-only SHA-256-verified bundle
  `.private-evidence/observation-20261223T2115Z-ari-reproduction` (telemetry
  20:48–21:20 UTC export: 2,273 cycles, 121,610 measurements, 19,336 blocks,
  6,229 auxiliary snapshots, 10,430 auxiliary blocks/10,414 values; full
  control-audit/system-log SQLite snapshots; 102 recovery snapshots; config/
  state copies; Emonio snapshot 241 `VALID` rows through 20:53:08 UTC).
  No inverter command, restoration, service restart or Emonio fetch was made
  by this investigation; the active operator session was not interrupted.
- **Exact restoration and re-apply (all immediate FC03 readbacks matched):**
  old session `4b4960c1…` restored `0x1187/6` from
  `−100/100/400` to raw `[0,0,0,0,0,0]` at readback `21:13:54.709725 UTC`
  (request `… 00 00 00 00 00 00 00 00 00 00 00 00 75 10`; response
  `… F5 1E`), and ended `21:13:54.862898 UTC`. **No mode write occurred;
  mode stayed 3 Passive throughout** (auxiliary readbacks `[3]`). New
  session `c45a1ec0…` started `21:14:39.756966 UTC`; its only physical
  command at `21:15:05.376713 UTC` (readback `21:15:05.375970`) wrote
  `0x1187/6` directly to `[65535,65436,0,100,0,400]`
  (`Gdes=−100, Blo=100, Bup=400`; request
  `01 10 11 87 00 06 0C FF FF FF 9C 00 00 00 64 00 00 01 90 AD D3`),
  with **no high-`Blo` command** in the new session.
- **Elapsed / physical return:** restore readback→new session start 45.047 s;
  restore readback→new apply readback 70.666 s; last high-`Blo` (`Blo=250` at
  `20:27:13.580223`)→new apply 2,871.796 s (47 min 51.8 s). Battery power
  was first observed `0.0 W` at `21:13:57.059723` (+2.350 s; first sample
  after restore +0.463 s was still old +100 W) and stayed exactly `0.0 W` in
  all 76 samples (span 67.585 s) until apply. During `21:14:00–21:15:00`
  inverter AC was `+5.82 W` mean, PCC raw `−54.18 W`, `0x04AF` `+60.45 W`,
  battery current `0.01 A`, voltage `397.38 V`, DC bus `675.92 V`,
  temperature `7 °C`; the inverter genuinely returned to a zero-battery/
  low-power state. After apply, first post-apply sample (+0.432 s) was 0 W,
  first `+100 W` sample was `21:15:07.791942` (+2.416 s), and all 160 samples
  in `21:15:15–21:17:15` were `+100.0 W` (`0.26 A`, `399.94 V`, SOC 70 %,
  temp 7 °C). Follow-up private bundle
  `.private-evidence/observation-20261223T2115Z-ari-reproduction-followup-20261223T212307Z`
  extends continuous `+100.0 W` through `21:23:04.376 UTC` (456 cycles, all
  +100 W, no new physical commands, mode 3, session still in progress): at
  least 476.6 s / 7m56.6s continuous from first post-apply +100 W sample.
- **Quantitative reproduction:** equal 120 s windows reference
  `20:28:00–20:30:00` vs reproduction `21:15:15–21:17:15`: battery `+100 W`
  both; inverter `−82.84` vs `−79.94 W`; PCC import `157.10` vs `153.56 W`;
  `0x04AF` `74.20` vs `73.63 W`; DC bus `673.57` vs `674.05 V`; grid V
  `224.89/222.70/226.39` vs `224.80/224.44/226.71 V`; PCC currents
  `10.96/10.79/10.87` vs `10.96/10.86/10.90 A`; calculated reactive magnitude
  `7327` vs `7369 var`; PF ~`0.021` both; battery temp/SOC `7 °C`/70 % both;
  residual `P_bat+P_inv−P_pv` `+17.16` vs `+20.06 W` (full reference settled
  window `+13.40 W`). No net energy gain established; Emonio recording ends
  `20:53:08 UTC` and does not cover the new transition.
- **Hypothesis update (qualifies earlier high-`Blo` claim):** high-`Blo`
  remains a verified sufficient trigger in the original session, but is **not
  necessary for every re-apply** after schedule-only restoration in mode 3.
  Either a latent activation/history state survived schedule `0/0/0`,
  software session end/start and 70.7 s idle for ≥47.9 min while mode 3
  remained, or the direct simultaneous `0/0/0 → −100/100/400` step itself
  activates tracking. Schedule `0/0/0` alone did **not** prevent immediate
  re-tracking; mode transitions (0/4/3) remain the confirmed reset context.
  No short (<48 min) retention decay was observed; permanent-until-mode-change
  latch vs long time constant vs direct-step trigger and hidden DS/channel
  state remain unresolved. Proposed discriminating test (not executed): fresh
  mode-3 entry after mode transition with direct `−100/100/400` without prior
  high-`Blo`, compared with post-high-`Blo` direct write and varied zero dwell.
  Distinction preserved: software session state changed; physical mode 3 and
  regulation history persisted; restoration verified only `0x1187/6=0/0/0`.
- **Historical direct-step review (2026-12-23):** full audit snapshot
  (779 `inverter_home` commands, 2026-12-17–2026-12-23) has 17 transitions to
  exact `−100/100/400`; only ONE is direct simultaneous
  `0/0/0 → −100/100/400` (this 21:15:05 reproduction), and it had the prior
  `Blo=250` in the same continuous mode-3 entry. Zero direct transitions
  without prior high-`Blo` exist; the three non-direct target transitions
  without prior high-`Blo` began from `0/100/400` or `−50/100/400` (known
  low-branch cases). Existing evidence therefore **cannot distinguish** a
  persistent internal activation latch from a direct-step effect; a fresh
  mode-3 entry after mode transition with direct `−100/100/400` and no prior
  high-`Blo` remains the missing discriminating experiment.
- **Autonomous operation / persistent Self-use:** Passive mode 3 remains
  active across software sessions; mode and timeout/action are NVM-persisted
  (static firmware), while `0x1187` Gdes/Blo/Bup are RAM-only and timeout
  `0/0` disables watchdog fallback. Current +100 W operation is firmware-native
  while the inverter remains powered, not proven to survive a power cycle and
  not dependent on a continuous high-`Blo` command. Self-use mode 0 has no
  writable battery/grid target; its V120 `0x15A2` branch caps discharge only
  and is default-disabled; Peak Shaving mode 4 has persistent thresholds but
  did not reproduce the favourable Passive plateau. No supported persistent
  Self-use/Peak-Shaving path to +100 W was found; a restart-persistent
  deployment would need an external supervised controller or manufacturer
  persistent schedule support, neither deployed here. Full report:
  [`docs/research/passive-autonomy-direct-step-20261223.md`](../docs/research/passive-autonomy-direct-step-20261223.md).
- **Emonio boundary uncertainty (operator estimate only):** the MacBook running
  Omarchy and its continuously connected AC power adapter are a potential
  additional consumer within the Emonio measurement boundary, estimated ~20 W
  by operator only; not a measurement, not subtracted from raw/derived values,
  no adapter disconnection experiment requested/performed. It remains an
  additional boundary/load uncertainty alongside the low-PF Emonio/SOFAR
  discrepancy (do not adjust measured values).

## Favourable ARI charging operating point at ~2026-12-23 20:31 UTC

## Favourable ARI charging operating point at ~2026-12-23 20:31 UTC

Full report: [`docs/research/favourable-charging-operating-point-20261223.md`](../docs/research/favourable-charging-operating-point-20261223.md);
analyzer/test `research/measurement/analyze_favourable_charging_20261223.py`
/ `test_favourable_charging_20261223.py`.

- **Preserved evidence:** read-only SHA-256-verified private observation
  bundle 19:45–20:38 UTC (3,351 cycles; 179,151 measurements; 33/33 commands
  readback-matched; audit/system-log/recovery/config snapshots; Emonio P3
  recording snapshot starting 20:33:06 UTC) and supplementary context bundle
  15:00–19:45 UTC (17,989 cycles). External DC/PV1 reported ~190 W from
  15:05:25 to 17:15:49 UTC then zero; **operator confirmed the temporary
  200 W external DC supply was physically disconnected for the capacitor-only
  experiments, including 20:31 UTC.** Register-reported zero DC input and
  operator-confirmed physical disconnection remain separate evidence records.
  **Current ARI experimental baseline:** external DC supply physically
  disconnected; zero PV input; delta capacitors connected to AC LOAD; normal
  grid-connected operation. Earlier DC-supported experiments (16:35–16:45
  and 16:49–16:56 UTC preserved bundles; reported PV1 ~188–193 W) are
  separate historical evidence and must not be assumed connected in future.
- **Settled observation (20:28:00–20:38:16 UTC, 810 cycles):** Passive mode 3,
  `0x1187=[65535,65436,0,100,0,400]` (Gdes −100/Blo +100/Bup +400 W);
  battery +100.0 W (`399.60 V`, `0.260 A`, V×I 103.80 W, SOC 70 %, 7 °C);
  inverter AC −86.60 W; PCC raw −159.99 W (import); `0x04AF` +73.41 W;
  PV reported 0 W (and operator-confirmed physically disconnected supply);
  DC bus 672.87 V; PCC currents ~10.97/10.83/10.85 A → calculated S 7343 VA/
  PF 0.022; residual `P_bat+P_inv−P_pv` +13.40 W (V×I +17.19 W), with no
  external DC input term available to explain it. Nearest internal snapshot
  20:19:25: ±bus 337.0/337.0 V, balance 0 A, leakage 1 mA; dynamic charge
  limit 2.66 A; faults all zero; BMS alarms [4096,0].
- **History dependence (decisive):** exact `-100/100/400` zero-PV Passive
  occurred 16 preserved times (15 Dec22 + observation). Dec22: 12 tracked
  +100 W, 3 low branch (+18.65…+22.18 W at 16:35:26, 17:00:32, 18:12:40).
  All 13 tracked intervals (12 + today) had a preceding high-Blo ≥250–350 W
  trigger since current mode-3 entry; 0/3 low intervals did. Today
  low-branch Blo100/Gdes −50…+50 gave +4.4…+12.1 W; 20:27:13 Blo250/Gdes−100
  triggered (~+218 W transient), Blo160→~+165 W, then 20:27:44 Blo100 held
  +100 W. Mode 0/4/3 transitions and schedule 0/0/0 reset tracked states to
  low branch (Dec23 17:20/17:25 and pre-20:27 history). **Reproducibility
  follow-up (~21:15 UTC; see separate report above):** schedule-only
  0/0/0 restoration while mode stayed 3 did not prevent immediate +100 W
  re-tracking on direct re-apply without a new high-Blo; the earlier
  "schedule 0/0/0 resets" wording is qualified (mode transitions are the
  best-supported reset context, and direct-step activation is an alternative).
  Final schedule alone
  is not sufficient; hidden DS/channel latch remains not directly readable.
- **Emonio/SOFAR discrepancy:** operator 20:31 snapshot P +18.8642 W,
  Q −8701.7881 var, S 8701.8438 VA, PF 0.0022 vs SOFAR PCC −170 W raw →
  difference 151.1358 W = 0.995° at Q. Preserved Emonio recording
  (20:33:08–20:39:42, 80 VALID, after observation) overlaps SOFAR
  20:33:08–20:38:16 (62 records/408 cycles): Emonio P +18.55 W,
  Q −8490.76 var vs SOFAR PCC import 158.95 W → difference 140.40 W =
  0.947°; per-phase 0.65–1.24°; Emonio currents uniformly 1.151–1.156×
  SOFAR and S 1.155×. Consistent with low-PF CT/phase/scale/boundary
  sensitivity (~1° at 8.5 kvar ≈ 148 W), not proof of zero-grid charging.
  Delta 3×50 µF ideal Q −7176 var at 390.2 V vs observed −8491 var
  (implied ~59.2 µF including other paths); reactive bank cannot supply
  net real energy. No values corrected.
- **Energy:** over 616.4 s SOFAR reports battery +17.12 Wh (V×I ~17.77 Wh),
  inverter draw 14.83 Wh, 0x04AF system load 12.57 Wh, PCC import 27.39 Wh,
  PV 0 Wh; AC partition closes (inv−pcc−0x04AF −0.025 W). Emonio overlap
  energy 1.59 Wh cannot supply inverter draw 7.45 Wh + load 6.18 Wh; no net
  energy gain established. With the supply operator-confirmed physically
  disconnected, the former DC supply is closed/eliminated as an unmeasured
  source explanation for the 20:31 energy balance and residual; the grid
  inverter draw remains the reported source and the +13.4 W residual remains
  measurement/reporting/DC-bus uncertainty. Proposed next decisive experiment:
  read-only synchronized calibrated 3-phase AC at CHINT/GRID boundary + Emonio
  P3 + receive-only native CHINT + calibrated DC battery shunt during a
  settled zero-PV hold under the confirmed disconnected-supply baseline (no
  DC input term; do not assume/reconnect the former supply), with optional
  separately authorized reset/low-vs-trigger reproducibility test. No writes/
  restarts/DC-supply changes were made by this research. Follow-up
  20:38:17–20:53:39 UTC (1,201 cycles, no new commands) confirmed SOFAR
  `+100 W` tracking persisted ~25.9 min total (battery 100, inverter −88.1,
  PCC −161.2 W, PV 0), while Emonio indicated active drifted from ~19–20 W
  to ~50–75 W (one 482.66 W VALID outlier) without any SOFAR/register
  change—additional evidence that the low-PF Emonio active display is not a
  stable state/gain indicator.

## Matched-feedback review and battery converter channel state machine (2026-12-23)

Review report: [`docs/research/sofar_feedback_findings.md`](../docs/research/sofar_feedback_findings.md);
channel report: [`docs/research/battery-converter-channel-state-machine-20261223.md`](../docs/research/battery-converter-channel-state-machine-20261223.md);
tests/model: `research/measurement/test_sofar_matched_feedback.py`,
`research/measurement/analyze_channel_transition.py` / `test_channel_transition.py`,
`research/models/simulate_ds_passive.py --channel-state`.

- **Reviewed matched-feedback file corrected/clarified:** under restricted
  Self-use baseline (Gdes=P4=P5=0, default flags, zero scale/offsets, shared
  phase products X/S/A, common k in y only, common b>=0, no x correction),
  `F120=clamp(x-2y120-b)`, `F112=clamp(2(x-y112)-b)`; with `k=b=0`, `F112>=0`
  off-grid (cannot charge in this restricted model, not a general V112 claim);
  with common k/b, `F120-F112<=-x`, so x>=0 excludes `F120>0>F112`. 27,951
  combinations: reverse 13,520, same-positive 13,520; 120 dynamic cases match
  simulator. **F146[i]=max(3C5@04*EF00[i],0.001)**; EF00 also denominator of
  `F45A/F41A=F248*F2D6/max(EF00,1)`; both unexposed in Modbus telemetry.
- **F15E/bit7 alternative path:** only `F15E[0]/[1]` select array path;
  `bit7=1` sums all four F146 independent of Blo; F15E[0] alone combines
  `F146[0] + L`; F15E[0/1] both combine `F146[0]+F146[1]`; entries 2/3 skipped
  unless selected while path active; L<=0.9 rewrites only F14E[0/1]. New V120
  ARM `2A96C` disassembly verified flag word `0x040003E6` bit8 (→3C5@22 bit7)
  is set iff ARM byte `0x20001059` nonzero; bit9 from `[0x04000084+2]==0xB`;
  bit10 from `[0x04000084+0x18]∈{0,4,5,6}` when that word zero; inspected
  builder does not set bits11-14 (F15E/F15A likely zero absent another writer);
  `0x20001059` writer/physical meaning unproven.
- **Downstream limits→requests:** allocator `876AA/87BEB` writes signed
  `3CF/3CE@26/28` (offset ±5/pass, special ±22000 branch); only channel state
  3/4 enters body; per-channel helper `89571/891BC` counters/thresholds
  25/170/200/300/440/780, factors/limits, reciprocal ref F45A/F41A;
  V120 `91A02` bounds `3CF@24/@2A`, `91B0C` references from 3B9@1E,
  EF00/EF40/EF48, bit13/14, F440; exact PWM/current conversion unproven.
  `final_arg=-50` offset0 gives charge limit -50, so allocator alone does not
  attenuate Blo to ~10 W.
- **ARI transition evidence (reported):** zero-PV low branch 4.631-27.826 W
  for Blo>=50; non-triggering Blo up to 209 W; low→tracking triggers at
  Blo 250-350 W (one direct initial tracking at Blo240; 9 transitions;
  Dec19 pre max136/trigger320); post-trigger 1:1 tracking down to 50 W; reset
  across mode0/restore. Observable proxy: battery/inverter/PCC response
  tracking ratio; SOC/temp/DC bus/readable BMS alarms/limits/operating state
  unchanged; BMS realtime current transient unreliable; no direct Modbus
  register for bit7/F15E/F146/EF00/channel state. Two consistent hidden-state
  causes: alternative helper path (bit7/F15E/F146 ~10-28 W cleared at trigger)
  vs default U/L (-Blo) with downstream channel-state/EF00/factor cap;
  no unique attribution without internal capture/manufacturer definitions.
- **Controls:** mode3 Passive + high Blo request (verified trigger lever,
  separately authorized only); mode0/0/0 restore resets latch; Gdes below
  threshold/Bup alone not trigger; Q/PF/feed-in/remote limits/UBS/0x1069 no
  verified channel path. The earlier 2026-12-23 DC-supported Passive
  0/200/400 (+200 W, PV1 187.8 W) window is separate historical evidence;
  **current operator-confirmed baseline is external DC supply physically
  disconnected, zero PV, delta capacitors connected to AC LOAD, normal
  grid-connected operation. Do not assume the former supply is connected.**

## V120005 vs V112351 DS regulation sign regions (2026-12-23)

Full report: [`docs/research/ds-regulation-sign-regions-20261223.md`](../docs/research/ds-regulation-sign-regions-20261223.md);
offline analyzer/test `research/measurement/analyze_ds_regulation_regions.py`
/ `test_ds_regulation_regions.py`.

- **Exact 70/441 decomposition:** under the baseline synthetic conditions
  (zero feedback, default flags, scale zero, Self-use symmetric ±Pmax),
  `V120 final_arg = clamp(x - 2y, ±Pmax)` and
  `V112 final_arg = clamp(2(x - y), ±Pmax)`; model matches 441/441. Strict
  opposite directions require `1 < x/y < 2` (`y != 0`): **40/441 (9.07%)**
  points (20 y>0 V120 charge/V112 discharge; 20 y<0 V120 discharge/V112
  charge). The other **30/441 (6.80%)** are boundaries: `x=y` 20 points
  (V112 zero, V120 nonzero), `x=2y` 10 points (V120 zero, V112 nonzero).
  Raw difference is `-x`. Root cause is DS offset-recurrence coefficient on
  `x` (V120 base includes `x`, V112 does not), not `absf32` P2 (DM input),
  per-phase logic, filters or hysteresis, which affect inputs/transients.
- **Internal variables:** `3B7@00` `x` is total P1+CAN (`10*i16(0.1*...)`,
  10 W quant), approximate/direct proxy in reported `0x0485`; `3B7@02` `y`
  is `P1-P2_eff+CAN+K` (V112 `|P2_i|`, `K` clamped `0x1069`) and is not
  reconstructible from Modbus telemetry; `3B7@06/@08` (`z`/`w`, V112 `w=0`)
  and `3BD@16/@18` (`b>=0`/signed `c` from hidden channel `0xEF46`/states)
  are unexposed; `3C4` packet enable/flag/count/offset fields, `3C5` flags
  (`3C5@22` bits6/7/9, `F15A/F15E`, per-channel arrays) and `3C6` ramps
  (`@00/@02/@04`, reset ±22000; P4/P5=0 Passive; F26 latch; status bytes)
  are DS-local RAM, not Modbus; only Passive schedule inputs are known from
  readback and hidden state/flags can override.
- **Historical/current mapping (conditional):** only `x` proxy is measured.
  Historical ARI Self-use 08:47/09:25 `x` +75.55/+73.95 W with battery
  -64.45/-51.69 W discharge; V120 discharge requires `y<x/2` (37.77/36.97),
  while strict divergence interval `(x/2,x)` would predict V120 charge/
  V112 discharge (opposite observed). Labor Phase C documented `x` -59.64 W,
  battery +77.67 W charge; V112 charge requires `y>-59.64`; divergence
  `(-59.64,-29.82)` matches Labor direction but is not uniquely implied.
  Opposite `x` signs alone already give opposite output signs under either
  law at `y≈0`, so historical opposite battery directions do not prove the
  70-point divergence. Passive L12/Labor 0/50/400 and the historical ARI
  Passive 0/200/400 (+200 W, DC-supported window) are bound-dominated; ARI
  S1 +10.8 W contradicts default Passive -50, proving hidden channel/flag/
  plant state matters. The historical DC-supported post-restore Self-use
  window (+90.59 W battery, x +75.59 W, PV1 193 W) is not zero-PV; V120 charge
  needs y>37.79 (divergence `(37.79,75.59)` V120 charge/V112 discharge
  consistent) or y>75.59 common.
- **Control/external EMS:** synthetic Passive `Blo=50/100/200, Bup=400`
  returns charge-side `final_arg` in `[-400,-Blo]` across all 441 grid points
  in both versions (default helper branch; mixed feedback too), conditional
  on hidden flags/channel state; the historical ARI Passive 0/200/400 +200 W
  DC-supported window and Labor 0/50/400 +44.33 W physically support it.
  Supported external EMS can functionally reproduce Labor/V112 charging
  behavior using mode 3 Passive with reviewed `Blo=100` target and closed-loop
  independent AC/DC metering, but cannot set V112 internal law/residual/
  `abs(P2)`/hidden state without firmware change. No supported Q/PF/UBS/
  `0x1069` selector reproduces V112; do not write `0x4051`/`0x4052`; V112351
  migration remains NO-GO.
- **Decisive next experiment (proposal, not executed):** one supervised
  authorized ARI Passive mode3 `Gdes=0, Blo=100, Bup=400` under the current
  operator-confirmed zero-PV/disconnected-DC-supply baseline, with
  synchronized independent 3-phase AC/PCC and calibrated DC battery metering,
  hold ≥5 min settled, verify sustained ~100 W battery with accounted grid
  active energy, then restore exact `0/0/0` + mode0. Do not assume or
  reconnect the former 200 W DC supply; historical DC-supported experiments
  remain separate evidence.

## V120005 Self-use conditional branch 0x15A2 (2026-12-23)

Full report: [`docs/research/selfuse-conditional-branch-0x15a2-20261223.md`](../docs/research/selfuse-conditional-branch-0x15a2-20261223.md);
offline analyzer/test `research/measurement/analyze_selfuse_conditional_branch.py`
/ `test_selfuse_conditional_branch.py`.

- **Conditions:** only mode 0 Self-use handler `0x1574` executes `0x15A2`;
  it requires `bits3..6` of byte `0x20014292` (internal slave-1 poll register
  `0xA1` low byte) == 3 **and** halfword `0x200142A2` == 0 (0x2001429C+6;
  mapped from manufacturer block `0x4040–0x4053` word **`0x4051`**, reset
  default **1**). No other gate; the branch only overrides `Blo`, leaving
  `Gdes=0`, `Bup=+Pmax`.
- **Threshold:** signed dword `0x20014276` (`0x20014228+0x4E`) =
  `int32(big-endian internal slave-1 registers 0x0093–0x0094)/10` via
  `0x504CC`; 10 W/LSB, runtime-polled, not fixed/NVM/Modbus user-settable;
  numeric runtime value not in telemetry. The raw-count residual
  `max(0, t_raw-threshold_raw)` is stored directly into the Watt-valued `Blo`
  field (`t_raw` mean 7.42 for ARI historical Selfuse = ~7 numeric W, not
  70 W): verified static unit mismatch.
- **Effect:** `Blo = -min(Pmax, max(0, t_raw-threshold_raw))` is a
  **discharge-side cap** (`final_arg` range `[-Bup, avail]`), not a charging
  promoter; `Blo=0` prevents positive discharge-side request while leaving
  charge-side range.
- **Historical/current activation:** historical ARI zero-PV Self-use battery
  −51.67 W mean/min −350 W is inconsistent with any active nonnegative-
  threshold cap (threshold 0 mean cap ~7.7 numeric W); branch would make ARI
  *less* discharging, opposite to observed Labor advantage. The historical
  preserved 16:35–16:45 DC window was actually **mode 3 Passive, schedule
  0/200/400** (battery exactly +200 W; branch not called); restored at 16:49
  to mode0/0/0; historical post-restore DC-supported Selfuse has battery mean
  +90.6 W with −140 W discharge excursions (also inconsistent with active
  cap). These DC-supported windows are separate historical evidence; current
  ARI baseline has the external DC supply physically disconnected and zero
  PV. Branch almost certainly inactive / not cause of opposite ARI/Labor
  directions.
- **Offline law comparison:** synthetic equal-feedback grid under symmetric
  ±10000 W bounds gives V120/V112 `final_arg` sign differences in 70/441
  (15.9%) points; DS law divergence can reverse direction for some hidden
  states but is not proven causal (internal `3B7/3BD/3C4/3C5/3C6` unobserved).
  Passive mode 3 bypasses the branch and is the supported direct charge
  control; it does not change V120 DS law. Practical continuation: use the
  current operator-confirmed zero-PV/disconnected-DC-supply baseline with
  Passive target and independent metering; do not assume/reconnect the former
  DC supply; do not write `0x4051`/`0x4052`; V112 migration remains NO-GO.

## Register `0x04AF` origin, control relevance and historical DC-supported ARI condition (2026-12-23)

Full report: [`docs/research/register-0x04af-origin-control-relevance-20261223.md`](../docs/research/register-0x04af-origin-control-relevance-20261223.md).
Read-only instruction-level trace in V120005/V112351 ARM plus preserved
zero-PV and the historical 2026-12-23 DC-supported evidence resolves the open
`0x04AF` question:

- **Exact formula (both versions):** `raw_0x04AF = max(0, inverter_total_raw
  - (PCC_L1_raw + PCC_L2_raw + PCC_L3_raw) + external_generation_raw)`, all
  terms 10 W/LSB; signed 32-bit subtraction/addition, signed `<0 → 0` clamp,
  stored as 16-bit non-negative word. V120 parser base `0x040016E8`/AC
  source `0x040016F0` (equation `0x25F5C..0x25F6C`, store `P+0x60` = `0x04001748`);
  V112 parser base `0x04002DF8`/AC source `0x04002E00` (equation
  `0x24B5C..0x24B70`, store `P+0x5E` = `0x04002E56`). V120 sums the full
  signed 32-bit sum of reported signed-16 PCC phase words; V112 subtracts a
  signed-16 PCC total from raw 32-bit phase fields divided once by 10
  (quantization/truncation-order difference only; same sign/clamp law).
  `0x04AE` is the external-generation register, **not** PV1/PV2 DC input.
  Negative intermediates exist transiently in registers and are clamped before
  storage; no signed negative `0x04AF` is preserved or reported.
- **Control relevance:** `0x04AF` is read only by AC response construction and
  LCD display/formatting (`0x9410` V120, `0x9882` V112), not by DS battery
  regulation `0x87BA5/0x88507`, DM active-power/grid limits or the allocator.
  V120 Self-use mode-0 `0x15A2` reads the source fields `0x0485/0x0488/0x04AE`
  directly in a conditional `Blo` discharge-side cap (resolved in the 0x15A2
  section below); no path reads `0x04AF`.
  `0x1069` PCC bias / `0x1062` CT ratio can shift reported PCC and therefore
  `0x04AF` inversely without changing physical charging; `0x1060` has no ARM
  consumer and no setting makes `0x04AF` a charge controller.
- **Historical ARI/Labor difference:** the 129.34 W battery difference equals
  the 133.57 W inverter AC sign/magnitude difference plus a 4.23 W residual
  difference (`ΔP_bat = -ΔP_inv + ΔResidual`). ARI `0x04AF` 75.41 W is
  `max(0, +73.93 - (-0.27))`; Labor Phase C unclamped `-60.20 W` clamps to 0.
  The 0x04AF gap is a reporting consequence, not an energy source or control
  cause. Historical ~72–75 W ARI Passive `0x04AF` is likewise the
  `inverter - PCC` residual (e.g. 100 W state: `-83.86 - (-155.78) = +71.92 W`).
  DC-bus gap (~671 vs 692 V) is not causal: ARI was at 671 V while discharging
  historically and charged +200 W at 672 V in the historical DC-supported
  window.
- **Historical temporary 200 W DC-supported ARI condition (2026-12-23
  15:05–17:15 UTC; separate historical evidence):** preserved private
  read-only window `.private-evidence/ari-dc-supported-20261223T1635Z-1645Z`
  (16:35–16:45 UTC, 785 cycles): **actual mode 3 Passive, schedule
  Gdes=0/Blo=200/Bup=400 W**, timeout 0/0, allowed feed-in/import 0/0 (so the
  +200 W plateau is the explicit Passive target; 0x15A2 not executed);
  PV1 187.82 W (PV2 0), battery +200.00 W
  (V×I 204.55 W, 401.43 V, 0.51 A, SOC 69.7), inverter AC -17.01 W, PCC
  -91.73 W, `0x04AF` 74.69 W, external `0x04AE` 0, LOAD/EPS 233.15 W,
  DC bus 672.12 V; DC balance `187.8 PV + 17.0 AC rectifier ≈ 204.8 W` vs
  204.55 W battery V×I (residual -0.28 W; P-word residual -4.83 W).
  Restored at 16:48:59–16:49:00 UTC to schedule `0/0/0`, mode 0.
  `0x04AF` stayed ~75 W despite battery changing from -51.7 W historical
  zero-PV discharge to +200 W charging in that DC-supported window, proving
  it measures neither DC input nor battery charging. **Operator later
  confirmed the temporary 200 W external DC supply was physically
  disconnected for the capacitor-only experiments, including the 20:31 UTC
  favourable observation; current ARI baseline is disconnected supply, zero
  PV, delta capacitors on AC LOAD, normal grid-connected operation. Do not
  assume the former supply is connected.** Recommended next steps under this
  baseline: read-only synchronized independent metering (AC/PCC, native
  CHINT, calibrated DC battery shunt) without assuming DC input; supervised
  zero-PV Passive target/phase investigation; keep earlier DC-supported
  windows separate historical evidence and do not reconnect without explicit
  operator authorization.

## Control restriction audit (2026-12-23)

Read-only audit of baseline `4fd87f7` across Viewer → `computePendingPlan()`/
`applyPendingChanges()` → API → propose/review → EMS limits → authorization →
capabilities/commissioning → command planning/preflight → gateway rules →
Modbus encoding → firmware → readback/restoration is in
[`docs/research/comprehensive-control-restriction-audit-20261223.md`](../docs/research/comprehensive-control-restriction-audit-20261223.md),
with reusable source inventory `research/measurement/control_restriction_inventory.py`.
The 38-row matrix has 26 primary self-introduced C/D/E restrictions and 12
A/B manufacturer/firmware/protection entries. Highest-priority findings:
manual control is coupled to EMS shadow limits with a **1 W disabled-config
fallback** that would clip Passive bounds to ±1 W and feed-in to 0 W;
`Gdes/Blo/Bup` are software-limited to `-500..400/-200..400/0..400 W` while
installed firmware accepts signed I32 with no range/order check and DS clamps
±88000 W; AC `0x1105/5`, feed-in and remote on/off are software-blocked in
Passive because combinations are uncommissioned despite no firmware mode gate
found; Peak Shaving Mode 4 is hard-coded to literal ARI
`inverter_home/V120005/01.36` in four layers although V112351/Labor firmware
implements the handler/runtime builder; Mode 4 activation requires stored
`100..65535 W` thresholds although firmware accepts observed `[0,0]` and the
Labor LCD `[0,0]→[0,100]` state does not engage strict branches; extended
`0x1187/10` remains listed implemented even though `0x118D/0x118F` have no
readback/write/consumer in either installed firmware; legacy rate policy
(50 commands) conflicts with active authorization (30); and firmware-present
TOU/timed modes 1/2, watchdog `0x1184/2`, ramp/response `0x110A/B`, feed-in
mode2 and Unbalanced Support `0x1038` remain unexposed/uncommissioned.
Demonstrated causal assessment: the observed ARI 320–350 W activation,
low-power Blo state, null in-envelope Gdes response, capacitive LOAD/Self-use
difference and ARI/Labor regulatory differences are **not** explained by
these software caps; software limited exploration above 400 W, Bup-binding
above 400 W, Q/PF/feed-in in Passive, Viewer Peak Shaving on Labor and
synchronized LCD readback comparison. Recommended Stage-1 experimental
envelope (software authorization only, not equipment rating): Gdes
`-1000..+1000 W`, Blo `-500..+1000 W`, Bup `0..1000 W`, with existing fresh
BMS current preflight and independent AC/PCC/DC metering; Stage 2
`±2000 W`/`0..2000 W` only after BMS direction/limit and meter validation.
Priority remediation: P0 decouple manual bounds from EMS fallback, retire
obsolete extended path, parameterize mode-4 identity, fix duplicated
validation/docs; P1 staged envelope + per-combination Passive/Peak AC
commissioning + mode-only Mode4 observation; P2 Labor Peak Shaving
commissioning, UBS/watchdog/ramp/feed-in-mode2/TOU-timed evidence.

**2026-12-23 physical follow-up:** Mode 4 identity resolution was implemented,
the Viewer/Labor gateway were deployed at `3652833` with mode-only `0x1110`
`[0,3,4]` (no `0x1130/4` rule or threshold acceptance), and Labor physical
tests produced 9/9 acknowledged FC16 writes with immediate FC03 readback
match and ordered restoration. At zero PV/low reported load, Labor Mode 4 and
Self-use reported means differed by ≤~1 W (~200 W load) and ≤~2.4 W (~260 W
load) in battery/inverter/PCC; Passive `0x1187/6` `0/63/400→0/127/400`
raised battery mean `+63.62→+117.75 W` and raw PCC `−0.85→−54.25 W` (import
~54 W), then restored exactly to `0/0/0` and Mode 4. A short restoration
transient was preserved. Actual stored `0x1130/4` thresholds were not read
back (LCD `000.1 kW` is display-only; `[0,100] W` remains conditional);
persistent threshold writing/restoration remains gated and physically
untested. Report:
[`docs/research/labor-mode4-physical-20261223.md`](../docs/research/labor-mode4-physical-20261223.md),
analyzer `research/measurement/analyze_labor_mode4_physical.py`.

## Verified measured / arithmetic conclusions

- **§9.27 latest manual experiments and post-trigger Gdes resolution
  (2026-12-22):** two SHA-256-verified private bundles preserve 14:34–18:23 UTC
  for ARI/Labor (ARI 15,366 cycles, Labor 13,189; 2026-12-22 audit 20 sessions,
  225/225 commands readback-verified, 19 restored, one `3e9180ff…` session still
  `in_progress` with restoration outstanding at cutoff; untouched). Repeated
  Passive sessions confirm state-dependent trigger/low-branch behavior and
  post-trigger 1:1 Blo tracking (battery slope 0.9996 over 67 intervals ≥12 s;
  battery exactly Blo-locked to 10 W quantisation). **Post-trigger zero-PV
  Gdes is now measured null:** 10 matched groups/25 intervals with Gdes span
  ≥100 W give battery slope exactly 0, within-group inverter +0.0069±0.0091
  and raw PCC +0.0044±0.0096 W/W (Gdes −500…+154 W; Bup fixed 400). Gdes does
  not lift output toward Bup in tested zero-PV states; Bup post-trigger remains
  unmeasured. Labor Passive `0/50/400` gave ~46–50 W SOFAR-reported charging
  at raw PCC −6.1 W mean (median 0; Gdes −100 gave raw PCC 0.0 W exactly),
  contrasting ARI triggered Blo50 (50 W charge, raw PCC −104.5 W import).
  `e1a69fb2` preset reached 100 W (192 s hold) and restored; `586fe4c4`
  historical preset reached 350/150 W (150 W held 288 s) then was cancelled
  before the 100 W stage and restored; `3e9180ff` triggered at Blo300 and
  tracked Blo100/50 (Blo50 held 510 s) with no restoration in preserved
  evidence. Negative Blo −151 was transient; remote on/off 0 stopped operation
  (operational only); zero-PV small Q/PF writes altered reactive/PF without a
  clean active-grid axis; active limit raw 0/10 did not zero ~60–70 W output;
  feed-in [1,0] changed dispatch but semantics unresolved. Report:
  `docs/research/preset-removal-latest-experiments-and-adaptive-ems-20261222.md`;
  analyzer `research/measurement/analyze_ari_manual_dec22.py`.

- **§9.27 static extended Passive/SVG authority and adaptive EMS model:**
  V120005 (2025-04-14; 2026-05-07 BDU ARM/DM/DS hashes identical) and V112351
  readback only `0x1180–0x118C` and accept Passive writes only for
  `0x1184/2` (persisted timeout/action), `0x1187/6` (mode3; Gdes/Blo/Bup
  RAM-only, no range/order check) and `0x1189/4` (Blo/Bup, Gdes=0);
  `0x118D/F` and scheduler `0x1191–0x11A9` (incl. `0x11A9`) have no handler,
  readback field or runtime consumer despite mask/generic V1.41/V1.43 text;
  separate TOU/timed `0x1111`/`0x1120` handlers are consumed by mode1/2.
  P4/P5 are DS-consumed B2 payload fields populated by other ARM handlers
  (e.g. peak-shaving `0x1130`), not Gdzup/Gdzlo. Remote `0x1105–0x110B`
  forwards seven words to DM without bitmask validation; inspected DM path
  consumes flag bits 0–2 only; bits 3/4/5/8 (SVG/night) are not consumed and
  `0x110C` is mask-unsupported → **SVG excluded**, never write bits 3+.
  Offline adaptive EMS model (`research/models/adaptive_ems_controller.py`,
  not integrated in Viewer) shows budget-constrained Pareto control: ARI-like
  budget 180 W → 2 writes/100 W/147.7 W mean import; Labor-like anchored
  profile budget 60 W → 2 writes/90 W/38.2 W import (Pareto Blo50: 50 W/0 W
  synthetic); budget 0 explicitly infeasible; low-branch automatic probes
  refused; noise/fault/comm-loss/manual scenarios bounded/safe. Public EMS
  architecture and design: `docs/research/professional-ems-adaptive-controller-20261222.md`.

- **§9.27 preset cleanup:** both experimental charging presets
  (`activate_100w_charging`, `historical_100w_charging`) removed from runtime
  code/state/API/UI/orchestration/tests (4,463 net application lines plus
  2,154 preset-test lines removed); manual Inverter
  Control, historical audit mapping, offline tools and private evidence
  preserved; no deployment/restart/physical command.


- **Labor sustained zero-PV charging reproduced:** Passive `0/50/400` gave
  +44.55 W and +44.33 W battery means in two preserved Labor windows, PV = 0,
  raw PCC near the 10 W floor, LOAD/EPS ~197–200 W and system load `0x04AF` =
  0 W. Historical Labor zero-PV charging was ~30–50 W. No independent
  calibrated AC/DC energy balance exists yet; `E_battery + E_inverter` does
  not close independently.
- **Labor 2026-12-22 R/C/capacitor experiment (preserved production window):**
  with capacitors disconnected/no loads (Phase A) battery drew −38.3 W
  (V×I −40.4 W) and inverter AC read +56.8 W; adding nominal 120 W bulbs
  (Phase B, capacitors off) changed battery by −120.1 W and inverter by
  +120.3 W while LOAD/EPS reported 90 W; reconnecting capacitors with bulbs
  removed (Phase C) shifted battery to +77.7 W (V×I +80.4 W; 249/249 cycles
  charging) and inverter to −59.6 W, with PCC active near zero and PCC
  current 7.45 A. `0x04AF` behaved as unsigned/clamped
  `max(0, inverter−PCC)` (176.7 W in Phase B, 0 W in Phase C), not external
  resistive load. The P-register residual `P_bat+P_inv−P_pv` stayed
  ~17.5–19.9 W in all phases including capacitors off (Phase C−A ≈−0.5 W,
  unresolvable); DC bus stayed ~689–692 V. Phase C qualitatively reproduces
  prior Labor capacitive-charging behavior, but magnitudes and the
  reconnected vs pre-experiment baseline differ. Raw evidence is preserved
  privately with SHA-256; report:
  `docs/research/labor-selfuse-rc-load-experiment-20261222.md`.
- **Labor Self-use phase/control and ARI comparison (2026-12-22):** LABOR
  Self-use Phase C per-phase inverter registers were +25.06/−74.98/−9.52 W
  (mask-unsupported AC phase active bits; total −59.64 W) with battery
  +77.67 W; Phase B LOAD/EPS 3×30 W = 90 W is a P2-derived 10 W-truncated
  reporting value, not a direct load meter or control input. P1/P2 are
  internal CLA product sets: V120 signed P2 vs V112 per-phase
  `abs(window sum)`; headroom uses V120 filtered signed `ΣP1` vs V112
  `|ΣP1|` (39.63 W difference under Phase C, non-binding for ceiling
  `L ≥ 240.68/359.56 W`; runtime L unobserved); no traced aggregate uses
  `Σ|P1|`. Self-use mode 0 bypasses the ARM Passive handler but shares the
  DS regulation/allocator; V112 uses symmetric ±Pmax, V120 adds a
  conditional raw-count bound. ARI production snapshot contains two
  verified zero-PV Self-use connected-capacitor windows (08:47–08:52,
  09:25–10:04 UTC) with similar PCC current/LOAD/EPS but opposite battery
  (−51.7 to −63.9 W) and inverter (+73.9 to +75.8 W) signs to Labor Phase C;
  Passive ARI zero-PV windows are not substituted. Viewer cannot reproduce
  Labor Phase C at ARI via supported commands (no capacitor/load control,
  no Self-use schedule write, no firmware change, no per-phase setpoint);
  report: `docs/research/labor-selfuse-phase-control-and-ari-comparison-20261222.md`.
- **ARI live operating-point investigation (2026-12-22, §9.23):** two sealed
  private snapshots preserve 14:34:27–15:05:29 UTC (2,073 cycle rows; 2,070
  decoded; 12/12 operator commands readback-verified; session ended after
  exact restoration to mode 0 / schedule 0/0/0). **No sustained interval and
  no strict cycle matched all four desired criteria** (PV=0, battery charging,
  inverter AC negative, |reported PCC|≤10 W); only one isolated pre-session
  relaxed cycle at 14:43:47 UTC met |PCC|≤20 W (+20 W battery, −10 W
  inverter, +20 W PCC, PV 0) and was not sustained. Closest Passive charging
  states (Blo 150/100/110 W, Gdes −100, Bup 400) had battery +150/+100/+110 W,
  inverter −129/−83/−96 W, but reported PCC **−202/−153/−170 W**, far from
  Labor Phase C's +0.56 W (Blo=100 ΔA−Labor: battery +22.33 W, inverter
  −22.93 W, PCC −153.79 W, LOAD +14.61 W, DC −13.9 V, residual −0.60 W).
  Post-restoration Self-use mode 0 had near-zero PCC (+0.24 W tail-60s) but
  opposite battery/inverter signs (−60.5 W/+75.0 W) and strong oscillation.
  High-Blo=350 triggered verified post-trigger 1:1 Blo tracking (150→100→110
  changed battery −50/+10 W), whereas all independent Gdes changes occurred
  **before** the trigger in the low-charge ~9–16 W pinned state and had no
  detectable effect; zero-PV post-trigger Gdes sensitivity remains
  unresolved. No Viewer profile of this experiment was saved; profiles store
  settings only, not the required trigger sequence/hidden state. Report:
  `docs/research/ari-labor-internal-power-regulation-dc-bus.md` §9.23; tool
  `research/measurement/analyze_ari_live_operating_point.py`.
- **ARI physical execution of the supervised 100 W charging preset (2026-12-22,
  §9.24):** three SHA-256-verified private bundles preserve the execution
  (15:15–15:34:58 UTC, 16.4 min pre-activation baseline; 1,234 cycles) and
  supplemental sessions. All 4 stages ran in order with exact FC16 raw words
  and immediate FC03 readback match: mode 3, Gdes −100/Blo 350/Bup 400,
  Blo 150, Blo 100; preset succeeded at 15:31:42 (20.43 s). Command-to-
  all-metric settling matched §9.23 (5.80/4.43/3.82 s vs 5.14/4.44/3.81 s),
  but intermediate 150 W held only 5.17 s (0.73 s after settling; historical
  434.3 s) and response checks cover battery/PV only; final 100 W held 122 s
  before operator mode-0 and verified restoration to mode 0/0/0. At 100 W
  new vs historical SOFAR telemetry: battery +100 W (V×I 104.09 vs 104.53 W),
  inverter −83.86 vs −82.57 W (phases within 6.6 W), PCC raw −155.78 vs
  −153.23 W, calculated S/PF 5249.7 VA/−0.0297 vs 5311.4/−0.0289, residual
  +16.14 vs +17.43 W; 350 W and 150 W totals match within ~8 W using only
  3-cycle tails. Supplemental `054ff3bb` confirmed clean low branch
  (Blo100/Gdes0 ~+9 W), high-Blo=338 trigger (~340 W), then Blo100/Gdes
  −100 → +100/−89/−155 W; `6bc55b5a` at Blo=50 stayed low-branch +4.6 W
  (no trigger persistence across restoration). Dec19 zero-PV Blo=320/330
  triggered +320/+330 W with PCC −377/−380 W and residual +14/+25 W;
  Dec19 PV-supported near-zero PCC of −1.9 W at Blo100 depended on PV
  ~186 W. Labor Phase C reference +77.67 W battery/−59.64 W inverter/PCC
  +0.56 W/residual +18.03 W. Operator-supplied Emonio reports ~100 W grid
  import during ~100 W battery charging (vs earlier favorable ~37.69 W at
  150 W); raw timing/phase/boundary data unavailable, and 37.69 W cannot
  alone source 150 W charging at PV=0 without unmeasured path or
  timing/boundary/artifact. Classification A–F: A yes exact; B yes at
  reported telemetry (150 W brief, no DC meter); C yes reported totals/
  phases within quantisation; D reported registers yes, independent
  favorable/physical PCC point not reproduced/verified and zero-grid not
  achieved; E yes reported phase/current/PF pattern (Q mask-unsupported);
  F no/not demonstrated. Omitted pre-trigger Gdes/low-branch commands were
  not required in this run (high-Blo trigger retained); long 150 W dwell
  not required for final reported state; zero-PV post-trigger Gdes
  sensitivity remains unresolved; hidden DS flags/channel states
  unobservable. Smallest next step: read-only synchronized Emonio/native
  CHINT/DC-shunt metering during an authorized preset run with final 100 W
  state held ≥5 min (manual 150 W ≥60 s optionally). Report:
  `docs/research/ari-charging-preset-physical-execution-20261222.md` and
  §9.24; tools `research/measurement/analyze_ari_charging_preset.py`,
  `research/measurement/test_ari_charging_preset.py`.
- **ARI setpoint non-repeatability / Blo=50 discrepancy:** identical Passive
  `0/50/400` produced +10.82 W in one preserved ARI window (settled 0/10/20 W
  quantised state, 444.7 s) and +50.00 W after a `Blo=320` trigger in another;
  ARI at verified `0/100/400` still produced only +10.97 W, proving the ~11 W
  state is independent of Blo 50/100 and that Blo is not a guaranteed physical
  minimum. Labor at `0/50/400` produced +44.33 W. Static tracing found verified
  helper override paths (`bit9`, `bit7/F15E` per-channel `F146/F14E` array,
  `F26`), corrected reset U/L ±22,000 W and factor boundaries, and downstream
  allocator/channel-state limits (V120 `876AA`/V112 `87BEB` →
  `3CF/3CE@26/@28` → per-channel 3/4-state control); runtime flags/channel
  strengths remain unobserved, so no unique cause is claimed.
- **94.77 W PCC difference reconstructed:** the rounded difference
  (`−106.81 − −12.04 W`) becomes **94.831 W** in the defined raw windows.
  Battery differs only 5.69 W, inverter AC total 0.38 W, and LOAD/EPS differs
  in the opposite direction (−25.1 W). In ARI L12, `pcc_raw ≈ inverter_raw −
  0x04AF` within 10 W quantisation in 94.9% of cycles, with `0x04AF` =
  **71.88 W** (correcting an earlier 0–2 W table entry). On Labor, the
  unclamped equivalent is −22.55 W while `0x04AF` reads 0. The gap is therefore
  concentrated in the PCC/system-load reporting partition and a ~1° phase/
  current boundary in a large reactive-current regime, not battery or inverter
  AC total.
- **Timing:** preserved Modbus cadence is ~0.77 s median. Command-to-reported
  battery changes take ~2.8–4.9 s including polling/plant response. DS
  regulation is called from one free-running background loop per variant with
  no located software delay; 500/600 counters are passes, not proven seconds.

- **ARI supported-command control authority — state-specific correction
  (2026-12-22, supersedes §9.21 result C):** complete Dec18–21 ARI history (80
  sessions, 335 command rows, 333 applied writes all immediate-readback
  verified, 0 state-replay mismatches) plus zero-PV Dec19 and PV-supported
  Dec21 time series remain valid, but the §9.21 combined zero-PV matrix mixed
  pre-trigger Gdes with post-trigger Blo and over-stated result C. Corrected
  state-separated matrices: **Self-use** Passive schedule inputs inactive
  (N/A), zero-PV Q unmeasured; **Passive pre-trigger zero-PV** Gdes slope
  +0.0017 `[−0.050,+0.053]` battery (CI includes 0), Blo weak/confounded
  +0.061 `[+0.003,+0.120]`, Bup/Q unknown; **Passive post-trigger zero-PV**
  only Blo measured: battery +0.9961 `[+0.984,+1.009]`, inverter −0.9865,
  raw PCC −0.9887 W/W, while Gdes/Bup/Q are explicitly **unknown** (never
  zero; rank ≥1 only, rank-one claim withdrawn); **PV-supported Passive**
  Blo tracks +1.000 battery over 11 windows, Gdes is directional/nonlinear
  below threshold and can lift charge to Bup (Dec20 Blo350/Bup400/Gdes+300
  battery 350→400 W; negative Gdes pinned at Blo), Bup is a hard cap, Q has
  no verified independent active DS path and no zero-PV test. Verified DS
  equations (`Z=Gdes+H` upstream of `clamp(arg,B_lo,B_up)`) confirm Gdes can
  lift off an active Blo lower bound toward Bup; Bup=Blo pins output. Revised
  classification **B — missing measurements/experiments**: a small zero-PV
  post-trigger Gdes/Bup/Q test with independent calibrated AC/PCC and DC
  battery metering is designed but **not performed**; no bounded external
  control is proposed and V120→V112 is not a physical energy-balance fix.
  Reports: `docs/research/ari-supported-command-control-authority-20261222.md`
  (§9.21, corrected) and `docs/research/ari-labor-internal-power-regulation-dc-bus.md`
  §9.22, tools `research/measurement/analyze_state_specific_authority.py` and
  `research/measurement/test_state_specific_authority.py`.
- **V112351 migration compatibility reassessment (2026-12-22):** comparison of
  the three current preserved downloads archives (V112351 Austria 2024,
  V120005 2025, V120005+BDU/BMS/PCU 2026) plus historical Labor V100013 context
  against actual ARI/Labor inventories confirms **NO-GO** for migration:
  the available V112351 `-51-51 (Österreich)` archive (SHA-256 `d614acb6…597f`)
  contains V112351 ESHV_ARM/DM/DS plus `safety/013-000-1051.txt` but **no
  ESHV_SAFETY.bin, release note, BDU/BMS/PCU**, installing/referencing safety
  **1051** (not ARI `1008`, not Labor `608`), while the 2026 V010033 BMS/PCU
  and V010011 BDU release notes pair only with HYD V120005 (and ESI
  V050023), not V112351. Both units read 14-character serials, but V120005 ARM
  has explicit `%.14s`/`%.20s` serial format strings while V112351 retains
  older `Product SN` labels; serial preservation/generation is unconfirmed.
  Migration alone cannot reproduce Labor's 8K vs 10K hardware, safety608,
  battery/BDU/BMS/PCU versions, 14 vs 35 A limits, DOD 90 vs 80 %, masks,
  logger or configuration. Matrix has 1 confirmed compatible (Austria region
  identifier), 1 partial (14-char serial read format; generation unknown),
  5 confirmed incompatible and 13 unknown manufacturer requirements. Report:
  `docs/research/ari-labor-internal-power-regulation-dc-bus.md` §9.22,
  `docs/research/ari-firmware-inventory-and-v112351-migration-assessment.md`,
  draft inquiry `docs/research/sofar-v112351-support-inquiry-20261222.md`;
  tools `research/firmware/assess_v112351_migration.py`,
  `research/firmware/test_migration_assessment.py`.

## Verified static firmware conclusions

- **Passive schedule path:** `0x1110=3` + `0x1187/6` (Gdes/Blo/Bup) is sent
  ARM→DS as a `B2/00` frame; it directly drives the DS battery-side controller,
  not the DM `P2` headroom path alone.
- **V120/V112 DS law divergence:** different state maps, filter structures,
  hysteresis branches, target/dwell logic, helper bounds and allocator paths.
  V112 computes `3B7@26 = 3BD@16 − H` (negative ×1.065, `F15A` clamp,
  post-force −1.0), sends a `0x5303` word-`0x14` sentinel (`0xFFFF` for
  −10 < residual < 0) to DM `p1C@26` = −10 W, and that field only lowers a DM
  min/max bound; V120 emits word `0x14 = 0` and uses a different local
  `p1C@26` product.
- **Active-power feedback:** DS mode-0 `3B7@00/02/06/08` comes from DM `p17`
  fields through `i16(0.1*value)` → `×10 W` truncation (up to 9.9 W loss).
  V112 hardcodes packet word `0x0E = 0`, so `3B7@08 = 0`. `3B7@06` and
  `3B7@08` physical identities remain unproven. `3BD@16/@18` are hidden
  per-channel `0xEF46`/state/filter sums. `3C4/3C5/3C6/3DF/3DE/3E8/3E9`
  remain unobserved runtime inputs.
- **Reported PCC/CHINT chain:** DM is the CHINT DTSU666 Modbus master; decoded
  phase powers mix with clamped `0x1069` bias (`pf@06/0C`, ±300.224 W) in
  `p17`, average over 500 samples, pack into `0x4D03` mode-2 words and DS
  `p45A@34/36/38`, then reach ARM Modbus PCC registers in 10 W steps.
  `p45A` is a reporting/limit path, **not** an input to DS `87BA5`/`88507`.
- **No documented selector** was found that switches V112 DS regulation to
  V120 law. `0x1060` is an unpopulated V112 response word, not proof of a
  disabled meter; `0x1038`/reactive/feed-in settings have no verified active
  DS-law consumer in these routines.
- **External-control feasibility:** only the documented Passive schedule has
  direct verified authority over the charge envelope (and requires explicit
  write authorization). Read-only external AC-side control is indirect/
  unproven; bias/purchase controls affect reporting and DM limits, not the DS
  battery law directly.

- **§9.28 Peak Shaving 0x1110=4 / 0x1130/4:** static V120005/V112351 ARM
  handler `0x23744`/`0x221C4` accepts only exact four-word high-word-first U32
  thresholds, rejects >655000 W on both and <100 W on V120 only, stores RAM
  before send, sends immediate `[Bup=+fixed limit, Blo=-fixed limit, Gdes=0,
  P4=threshold2, P5=+threshold1]` with state-byte ±10/15/20 kW limits, and
  persists NVM `0xB30/0x2B30` only after ACK success. Mode-4 runtime builder
  `0x2D850`/`0x2C9E8` uses `P5=-threshold1`, model-scaled Pmax, and sets dirty
  only when P4/P5 change. The common `0x1035` Parallel-control `+0x68/+0x6A`
  check is a status-1 refusal branch, not a required precondition. DS branches
  use strict `P4>100` / `P5<-100` (V120 >600 dwell both; V112 positive branch
  immediate, negative >600). Manufacturer-safe range is `100..65535 W` (not
  internal 655000); `0x1134/0x1135` are mask-unsupported. Both ARI/Labor
  persisted `[0,0,0,0]`; mode 0 restore does not clear NVM, V120 cannot write
  0 -> exact restoration after threshold change is classification C (not
  established), never exact. Viewer mode 4, compact neutral threshold UI,
  declarative backend command/preflight/restore/audit, offline simulator and
  virtual-bench/browser tests are implemented; production physical threshold
  writes remain gated off pending a separate documented operator decision.
  See `docs/research/peak-shaving-0x1130-mode4-20261222.md`.
- **§9.27 extended register/SVG corrections:** `0x118D/F` and Passive scheduler
  `0x1191–0x11A9` (including `0x11A9`) are absent from V120005/V112351
  readback/write handlers and consumers; accepted Passive starts are only
  `0x1184/2`, `0x1187/6`, `0x1189/4`; Gdes/Blo/Bup RAM-only. P4/P5 are
  consumed by DS regulation but populated by non-Passive ARM handlers (e.g.
  peak-shaving `0x1130`), not Gdzup/Gdzlo. Remote `0x1105–0x110B` DM path
  consumes only flag bits 0–2; SVG bits 3–5/8 are not consumed and `0x110C`
  is mask-unsupported; TOU/timed handlers `0x1111`/`0x1120` are separate from
  the absent Passive scheduler. See `docs/research/passive-mode-registers.md`
  §9.27.

## Open questions / next decisive evidence

1. ~~`0x04AF` internal firmware source~~ **Resolved 2026-12-23:** it is the
   derived/clamped `max(0, inverter_total - PCC_phase_sum +
   external_generation)` reporting residual, not an independent boundary or
   whole-house load measurement and not a control input; see
   `docs/research/register-0x04af-origin-control-relevance-20261223.md`.
2. Runtime internal `3B7/3BD/3C4/3C5/3C6/3DF/3DE/3E8/3E9` states and channel
   labels are not in Modbus telemetry; runtime capture or manufacturer
   definition is required for causal uniqueness.
3. Exact physical boundary/sign/phase of CHINT-decoded power vs internal `P2`
   and capacitor current; need synchronized native CHINT + independent
   calibrated AC/PCC + DC battery metering under matched zero-PV conditions.
4. DS pass rate in seconds and internal mailbox cadence; need instrumentation
   or an authorized controlled step with fast synchronized logging.
5. Independent calibrated energy balance remains the decisive physical
   constraint; no setting, firmware or capacitor change is justified by
   current evidence alone.
6. Post-trigger zero-PV Gdes is now measured null (§9.27: battery Blo-locked,
   within-group PCC/inverter slopes consistent with zero); Bup post-trigger at
   zero PV remains unmeasured, Q/PF active decoupling is unresolved, and
   independent calibrated AC/PCC (+ native CHINT) + DC battery metering is
   still required to resolve physical active energy balance/phase-angle effects.
   The most promising next experiment (separate authorization, not performed)
   is synchronized independent metering during an authorized zero-PV ARI
   Passive charging hold (optional nested Bup=Blo vs 400 comparison). Do not
   repeat setting sweeps without independent metering; SVG bits 3+ are
   unsupported/never to be written.
7. Written SOFAR confirmation is required before any V112351 migration:
   exact HYD 10KTL-3PH hardware/serial applicability and downgrade approval,
   safety 1008/608/1051 mapping and approval, installed BDU/BMS/PCU
   V010011/V010033 compatibility, serial preservation/generation, flash/
   rollback/recovery procedure, logger 1.22/01.08 compatibility and exact
   Labor binary build identity; inquiry draft in
   `docs/research/sofar-v112351-support-inquiry-20261222.md`.
