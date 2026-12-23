# ARI Passive charging reproduction at ~21:48 UTC with Bup=300 W and session-transition survival (2026-12-23)

Status: 2026-12-23, read-only preserved-evidence analysis on branch
`research/external-energy-management`. No inverter command, deployment,
restoration, service change or active-session interruption was performed by
this investigation. Raw evidence stays owner-only in `.private-evidence/`.

This is a separate reproducibility case following
[the 21:15 UTC reproduction](ari-passive-reproduction-restoration-20261223.md)
and [the 20:31 UTC favourable operating point](favourable-charging-operating-point-20261223.md).
It also updates the direct-step/history distinction in
[Passive autonomy, direct-step evidence and persistent Self-use alternatives](passive-autonomy-direct-step-20261223.md).

Reusable read-only analyzer and synthetic test:
`research/measurement/analyze_ari_reproduction_2148_20261223.py`,
`research/measurement/test_ari_reproduction_2148_20261223.py`.

## 1. Executive findings

1. **The 21:48 reproduction had no new high-`Blo` activation.** The final
   schedule write at `21:48:27.950877 UTC` read back raw
   `[0,0,0,100,0,300]` = `Gdes=0 W, Blo=+100 W, Bup=+300 W`. The last
   high-`Blo` command in the preserved audit was `Blo=250 W` at
   `20:27:13.581107 UTC` in the same continuous mode-3 entry; no high-`Blo`
   command occurred in the intermediate or new sessions.
2. **Passive mode remained continuously active.** Mode readbacks were `[3]`
   throughout `21:15–21:50 UTC`; no mode command occurred after
   `20:03:03.835310 UTC`. Software session boundaries, schedule restores and
   intermediate settings did not switch the inverter out of Passive mode.
3. **Tracking survived another session transition and an intermediate
   restore.** After the `21:15` session restored schedule `0/0/0` at
   `21:45:54.086840 UTC` (battery zero from `21:45:56.456503`), an intermediate
   session `5c1b340c…` applied `0/100/400` at `21:47:31.507400 UTC`; battery
   returned to `+100 W` at `21:47:33.942542` (+2.435 s) for all 24 samples
   (`19.245 s`) until it restored `0/0/0` at `21:47:54.138034 UTC`. The active
   session `06634157…` started `21:48:18.251779 UTC` and applied
   `0/100/300` at `21:48:27.950274 UTC`; battery rose from `0 W` to `20 W` at
   `21:48:28.402304` and reached `+100.0 W` at `21:48:30.402029` (+2.452 s),
   remaining `+100.0 W` in all 122 samples of
   `21:48:31–21:50:01 UTC` and all 181 follow-up samples through
   `21:52:15.715 UTC` (302 settled samples, `224.667 s`; continuous
   `+100 W` ≥225.3 s from first +100 W sample; the 120-minute session remained
   `in_progress` at preservation cutoff).
4. **All three recent successful reproductions share the same reported
   `+100 W` battery plateau under different schedules and activation paths.**
   The cases are `20:31` (`Gdes=−100/Blo=100/Bup=400`, triggered after the
   high-`Blo` sequence), `21:15` (`Gdes=−100/Blo=100/Bup=400`, direct
   `0/0/0` re-apply without new high-`Blo`) and `21:48`
   (`Gdes=0/Blo=100/Bup=300`, direct `0/0/0` re-apply after another session
   and intermediate `0/100/400` restore, without new high-`Blo`). Battery
   power is `+100.0 W` in all three; current `0.26 A`, temperature 7 °C,
   SOC 70 %, low-PF/high-reactive regime (`|Q|` ≈7.34–7.41 kvar) and grid
   import ≈152–160 W are consistent within the normal 10 W telemetry
   quantisation and load fluctuations.
5. **Once activated, `Blo` alone governs sustained reported charging for the
   tested range.** Changing `Gdes` from `−100 W` to `0 W` and `Bup` from
   `400 W` to `300 W` did not change the `+100 W` battery plateau; the
   intermediate `Gdes=0/Blo=100/Bup=400` also gave `+100 W`. `Bup` is an
   upper bound and `Gdes` is a grid target; neither changed the sustained
   battery charge rate above `Blo` in these cases. This is a statement about
   the reported battery power under the tested zero-PV/capacitor conditions,
   not an independent energy-balance proof or a guarantee outside these
   bounds.
6. **The two ~151 W Emonio/SOFAR discrepancies are arithmetically almost
   identical and consistent with ~1° phase-angle/CT-scale error at
   ~8.4–8.7 kvar.** At `20:31`, SOFAR import 170 W minus Emonio
   `18.8642 W` = `151.1358 W`, equivalent to `0.995034°` at
   Emonio `Q=−8701.7881 var`. At `21:48`, SOFAR import 160 W minus Emonio
   `9.0004 W` = `150.9996 W`, equivalent to `1.024025°` at
   `Q=−8447.7646 var`. The discrepancy changed only `−0.1362 W` while Emonio
   active P changed `−9.8638 W` and reactive magnitude changed `−254.02 var`;
   exactly what a near-constant ~1° phase/angle error produces at low PF
   (`|Q|·tan 1° = 151.89` and `147.46 W`). Reactive-power geometry explains
   the scale and consistency; boundary/CT phase/scale contributions cannot be
   separated without synchronized calibrated phase-resolved metering.
7. **Sustained energy exchange remains nonzero grid import.** Over
   `21:48:31–21:52:15.715 UTC` (`302` cycles, `224.667 s`), SOFAR reports
   battery `+100.0 W` → `6.24 Wh`, inverter AC draw `−86.95 W` → `5.43 Wh`,
   `0x04AF` system load `70.10 W` → `4.37 Wh`, PCC import `157.52 W` →
   `9.83 Wh`, PV `0 Wh`, with AC partition residual `+0.46 W` and
   `P_bat+P_inv−P_pv` residual `+13.05 W` (`V×I` form `+17.19 W`). The
   instantaneous Emonio screenshot (`9.0004 W` for 89.6 s ≈`0.224 Wh`) is
   far below the `2.06 Wh` inverter draw alone plus `1.72 Wh` load over that
   window; the instantaneous screenshot does not establish net energy gain.
   No Emonio raw recording covers `21:48`; the available recording still ends
   `20:53:08 UTC`.

## 2. Evidence preservation

Private bundles, owner-only and SHA-256 verified:
- `.private-evidence/observation-20261223T2148Z-ari-reproduction` — telemetry
  export request `21:15:00–latest` (2,679 cycles; 143,353 measurements;
  22,816 blocks; 4,932 auxiliary snapshots; 8,002 auxiliary blocks;
  7,996 auxiliary values; 2 System Log events), full read-only
  control-audit and System Log snapshots, window JSONL (3 sessions, 5 physical
  commands, 19 control-audit events, 21 physical-audit events), 121 recovery
  snapshots, config/state copies, and available Emonio recording snapshot.
- `.private-evidence/observation-20261223T2148Z-ari-reproduction-followup-20261223T215216Z`
  — extension `21:50:00–21:52:15.715 UTC` (181 cycles, 9,683 measurements;
  refreshed audit/System Log/recovery snapshots, 123 files total).
- Available Emonio recording snapshot remains the
  `2026-12-23T203306Z_emonio-b583fc` recording: 241 `VALID` records,
  `20:33:08.112918–20:53:08.149926 UTC`. It does **not** cover the `21:48`
  operator screenshot; that screenshot is retained as separate
  operator-supplied external evidence. No Emonio device/network fetch was
  performed.
- **Operator-estimated boundary note:** the MacBook running Omarchy and its
  continuously connected AC adapter remain a potential additional consumer
  within the Emonio measurement boundary, estimated ~20 W by the operator
  only; not a measurement, not subtracted from any value, no adapter
  disconnection experiment requested or performed.

## 3. Complete command and measurement chronology

| Time (UTC) | Event / verified state |
|---|---|
| `21:13:54.709725` | Previous session restore readback `0/0/0` |
| `21:15:05.375970` | `c45a1ec0…` apply readback raw `[65535,65436,0,100,0,400]`; battery `+100 W` until `21:45:54` |
| `21:45:54.086840` | `c45a1ec0…` restore readback `[0,0,0,0,0,0]` (request `… 00 00 00 00 75 10`); session ended `21:45:54.250453`; battery zero first sample `21:45:56.456503` |
| `21:47:13.735224` | Intermediate session `5c1b340c…` starts; mode readback `[3]` |
| `21:47:31.507400` | Intermediate apply readback raw `[0,0,0,100,0,400]` (`Gdes=0, Blo=100, Bup=400`), request `01 10 11 87 00 06 0C 00 00 00 00 00 00 00 64 00 00 01 90 05 24`, response `… F5 1E`; match=true |
| `21:47:33.942542` | Intermediate first `+100 W` battery sample (+2.435 s); 24 samples `+100 W` through `21:47:54` |
| `21:47:54.138034` | Intermediate restore readback `0/0/0`; session ends `21:47:54.299679`; battery zero by `21:47:56.474157` |
| `21:48:18.251779` | New 120-minute session `06634157…` starts; mode readback `[3]` |
| `21:48:27.950274` | New apply readback raw `[0,0,0,100,0,300]` (`Gdes=0, Blo=100, Bup=300`), request `01 10 11 87 00 06 0C 00 00 00 00 00 00 00 64 00 00 01 2C 04 95`, response `… F5 1E`; match=true; session remains `in_progress` |
| `21:48:28.402304` | First battery sample after apply: `20.0 W`, current `0.07 A`, voltage `400.2 V`, inverter `0 W`, PCC `−60 W` |
| `21:48:30.402029` | First `+100.0 W` battery sample (+2.452 s); all 302 settled samples through `21:52:15.715` are `+100.0 W` |
| `21:49:57.593474` | Auxiliary `0x1187/10` readback `[0,0,0,100,0,300,0,0,0,0]`; mode `[3]`; timeout `[0,0]` |
| `21:50:01.368223` | Latest auxiliary BMS alarms `[4096,0]` (unchanged); fault words zero; battery charge current limit `2.66 A` |

No mode command occurred between `20:03:03.835310` and preservation cutoff;
the only high-`Blo` command since entering Passive was `Blo=250` at
`20:27:13.581107` (same continuous mode-3 entry). The active session was not
interrupted by this preservation/analysis.

## 4. Comparison of the three recent successful reproductions

Windows: `20:31` full settled `20:28:00–20:38:17 UTC` (810 cycles, 616.4 s);
`21:15` settled `21:15:15–21:17:15 UTC` (160 cycles, 119.5 s); `21:48`
settled `21:48:31–21:50:01 UTC` (122 cycles, 89.6 s; extended follow-up
below).

| Quantity | 20:31 original | 21:15 direct restore | 21:48 direct Bup=300 |
|---|---:|---:|---:|
| Schedule `Gdes/Blo/Bup` (W) | `−100/100/400` | `−100/100/400` | **`0/100/300`** |
| Activation path | `Blo=250` trigger at `20:27:13`, then `Blo=160→100` | direct `0/0/0→−100/100/400`, no new high-`Blo` | intermediate `0/100/400`, restore `0`, then direct `0/0/0→0/100/300`, no new high-`Blo` |
| Battery reported power (W) | `+100.0` | `+100.0` | **`+100.0`** |
| Battery current (A) | `0.2598` | `0.260` | `0.260` |
| Battery voltage (V) | `399.60` | `399.94` | `400.46` |
| Battery temperature / SOC | `7 °C` / `70 %` | `7 °C` / `70 %` | `7 °C` / `70 %` |
| Inverter AC mean (W) | `−86.60` | `−79.94` | `−82.62` |
| PCC raw mean / import (W) | `−159.99` / `159.99` | `−153.56` / `153.56` | `−152.46` / `152.46` |
| `0x04AF` system load (W) | `73.41` | `73.63` | `69.18` |
| DC bus voltage (V) | `672.87` | `674.05` | `675.15` |
| Battery V×I (W) | `103.80` | `103.99` | `104.12` |
| Residual `P_bat+P_inv−P_pv` (W) | `+13.40` | `+20.06` | `+17.38` |
| Calculated reactive magnitude (var) | `7341` | `7369` | `7407` |
| Calculated PF total | `0.0218` | `0.0208` | `0.0206` |
| Reported PV1/PV2 (W) | `0 / 0` | `0 / 0` | `0 / 0` |

Intermediate `21:47:33–21:47:54 UTC` (`0/100/400`, 24 cycles, 19.2 s) had
battery `+100.0 W` (V×I `104.07 W`), inverter `−75.83 W`, PCC raw
`−152.08 W`, residual `+24.17 W`, with the short-window transient; this
bridges the restored `0/0/0` idle and the final `0/100/300` success.

## 5. Blo versus Gdes/Bup: what governs sustained charging

- Verified in this case: `Blo=100` stayed constant while `Gdes` changed
  `−100 → 0 W` and `Bup` changed `400 → 300 W`; battery stayed `+100 W` in
  all samples. The intermediate `Gdes=0/Blo=100/Bup=400` also gave `+100 W`.
- Prior preserved tracked windows include battery tracking `Blo=50/100/150/250`
  when the converter was activated; `Gdes` changes under the active tracking
  state did not move the battery plateau, and `Bup` above `Blo` did not bind
  at these positive values.
- Supported interpretation: **once converter tracking is activated, `Blo`
  alone is the direct sustained battery charging setpoint** in the tested
  positive range; `Gdes` is a grid/PCC target and `Bup` is a ceiling/upper
  bound, neither governing the `+100 W` plateau when non-binding. Activation
  is a separate history/state condition (see §7). This does not prove
  independence outside the tested bounds or establish independent physical
  energy balance.

## 6. Emonio/SOFAR ~151 W discrepancy and sustained energy

### 6.1 Screenshot geometry (operator-supplied external evidence)

| Quantity | 20:31 screenshot | 21:48 screenshot |
|---|---:|---:|
| Emonio active P (W) | `18.8642` | `9.0004` |
| Emonio reactive Q (var) | `−8701.7881` | `−8447.7646` |
| Emonio apparent S (VA) | `8701.8438` | `8447.8203` |
| Emonio PF | `0.0022` | `0.0011` |
| SOFAR PCC raw / import (W) | `−170` / `170` | `−160` / `160` |
| Difference `SOFAR import − Emonio P` (W) | **`151.1358`** | **`150.9996`** |
| Equivalent angle `atan2(diff, |Q|)` | **`0.995034°`** | **`1.024025°`** |
| `|Q| × tan(1°)` (W) | `151.89` | `147.46` |
| `S − hypot(P,Q)` (VA) | `0.035` (rounding) | `0.051` (rounding) |
| Calculated `P/S` vs reported PF | `0.002168` vs `0.0022` | `0.001065` vs `0.0011` |

Between screenshots, Emonio P fell `9.8638 W`, reactive magnitude fell
`254.02 var`, SOFAR import fell `10 W`, and the SOFAR−Emonio discrepancy
changed only `−0.1362 W` (angle `+0.028991°`). That is strong quantitative
consistency with a near-fixed phase-angle/CT/boundary error of about 1° at
`~8.4–8.7 kvar` reactive current; at PF≈0.001 a one-degree angle error is
~148–152 W. The two screenshots alone cannot separate a CT phase calibration
offset, boundary/loss difference, or other fixed phase-angle uncertainty;
synchronized phase-resolved calibrated AC/PCC measurements are required.
The MacBook/Omarchy adapter operator estimate (~20 W) is inside the documented
boundary uncertainty, is not a measurement and is not subtracted; it is far
too small to explain the ~151 W discrepancy.

### 6.2 Sustained energy (persisted SOFAR telemetry, separate from screenshot)

| Quantity | Main preservation `21:48:31–21:50:01` (122 cycles, 89.6 s) | With follow-up `21:48:31–21:52:15.715` (302 cycles, 224.7 s) |
|---|---:|---:|
| Battery power / reported energy | `+100.0 W` / `+2.489 Wh` | `+100.0 W` / `+6.241 Wh` |
| Battery V×I | `104.12 W` | `104.15 W` |
| Inverter AC draw / energy | `−82.62 W` / `2.057 Wh` | `−86.95 W` / `5.427 Wh` |
| `0x04AF` load / energy | `69.18 W` / `1.722 Wh` | `70.10 W` / `4.375 Wh` |
| PCC import / energy | `152.46 W` / `3.795 Wh` | `157.52 W` / `9.830 Wh` |
| PV1/PV2 | `0 / 0 W` | `0 / 0 W` |
| Residual `P_bat+P_inv−P_pv` | `+17.38 W` | `+13.05 W` |
| AC partition `inv−pcc−0x04AF` | `+0.66 W` | `+0.46 W` |
| Calculated reactive magnitude | `7407 var` | `7390 var` |

The screenshot instantaneous Emonio `9.0004 W` over 89.6 s corresponds to
only `0.224 Wh`, while SOFAR reports inverter draw `2.057 Wh` plus system
load `1.722 Wh` = `3.779 Wh` (PCC import `3.795 Wh`). The ~151 W discrepancy
corresponds to ~`3.76 Wh` over that window; therefore the instantaneous
Emonio screenshot cannot supply the reported inverter+load energy, and no
sustained net-energy gain is established. The independent Emonio recording
does not cover the interval; its earlier overlap behavior and low-PF
phase/scale sensitivity remain separate historical evidence.

## 7. Direct-step/history interpretation update

The new cases add two direct schedule activations from `0/0/0` after the
previous session restoration and an intermediate session: `0/100/400` at
`21:47:31` and `0/100/300` at `21:48:27`, both with **no new high-`Blo`** and
both producing `+100 W` within ~2.44–2.45 s. This confirms that:
- Passive mode/schedule and tracking history survived another software-session
  boundary and schedule restore (`c45a → 5c1b → 06634157`);
- direct re-application is repeatable for both `Gdes=0` and `Bup=300/400`;
- no mode transition or high-`Blo` repeat was needed during this continuous
  mode-3 epoch.

However, the broader preserved audit shows many historical direct
`0/0/0 → active schedule` commands in fresh Passive entries without prior
high-`Blo` (including the 2026-12-19 `0/50/400` direct low-branch case and
incremental `0/100/400` low-branch history), where the battery did not jump
to the same tracked plateau. The direct step alone is therefore **not
generally sufficient**; prior activation/history state is strongly favoured.
Because every successful recent direct case still lies in one continuous
mode-3 epoch containing the `20:27:13` high-`Blo` command, existing evidence
still cannot uniquely identify the internal latch versus another persistent
history/state variable; a fresh mode-3 entry with direct `0/100/300` or
`−100/100/400` and no prior high-`Blo` remains the decisive missing test.

## 8. Verified vs inference vs unresolved

- **Verified:** exact session chronology, raw requests/readbacks, mode `[3]`
  throughout, no high-`Blo` in the intermediate/new sessions, battery
  transitions and durations, three-case metrics, screenshot arithmetic,
  follow-up sustained energy, available Emonio recording ends `20:53:08` and
  does not cover `21:48`.
- **Inference:** `Blo` is the sustained battery charge target when activated;
  `Gdes` and `Bup` above `Blo` do not change the +100 W plateau in these
  tested conditions; the ~1° phase-angle/CT/boundary error is the leading
  explanation of the consistent ~151 W Emonio/SOFAR discrepancy; persistent
  internal history/state is favoured over a direct-step-only activation rule.
- **Unresolved:** exact internal latch/history variable and reset rule;
  whether the Viewer/backend can be stopped during a hold without affecting
  acquisition/restoration safety; calibrated synchronized AC/PCC/DC energy
  balance including the possible ~20 W MacBook/Omarchy adapter boundary
  estimate; whether a fresh Passive entry plus direct active schedule without
  prior high-`Blo` can reproduce +100 W; long-term persistence across inverter
  restart. No new physical command or restart was performed.

## 9. Related documents

- [Passive autonomy, direct-step evidence and persistent Self-use alternatives](passive-autonomy-direct-step-20261223.md)
- [ARI Passive charging reproduction after restoration and schedule-only re-apply](ari-passive-reproduction-restoration-20261223.md)
- [Favourable charging operating point 2026-12-23 ~20:31 UTC](favourable-charging-operating-point-20261223.md)
- [Passive-mode registers](passive-mode-registers.md)
- [Consolidated research conclusions](../../research/CONCLUSIONS.md)
