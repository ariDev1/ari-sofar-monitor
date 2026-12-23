# ARI Passive charging reproduction after restoration and schedule-only re-apply (2026-12-23 ~21:15 UTC)

Status: 2026-12-23, read-only preserved-evidence analysis on branch
`research/external-energy-management`. No inverter command, restoration,
configuration change, service restart, Emonio action or network fetch was made
by this investigation; the operator's active control session was not
interrupted. Private evidence remains owner-only under `.private-evidence/`.

This is a **separate reproducibility case** following
[favourable charging operating point 2026-12-23 ~20:31 UTC](favourable-charging-operating-point-20261223.md).
It qualifies the previous high-`Blo` activation and reset hypothesis; see §7.
The current baseline remains: temporary 200 W external DC supply physically
disconnected, zero PV input, delta capacitors connected to AC LOAD, normal
grid-connected operation, ARI V120005/protocol 01.36. The preserved
2026-12-23 DC-supported windows are separate historical evidence.

Reusable read-only analyzer and synthetic test:
`research/measurement/analyze_ari_reproduction_20261223.py`,
`research/measurement/test_ari_reproduction_20261223.py`.

**Evidence classes.** *Verified audit:* persisted control-audit rows, exact
FC16 request/FC03 readback frames and timestamps. *Verified measured:* raw
persisted telemetry/auxiliary values in the named private bundle. *Verified
arithmetic:* means/ranges/derived reactive and residual quantities.
*Probable inference* and *unresolved* are marked explicitly.

## 1. Executive findings

1. **Restoration sequence was schedule-only (`0x1187/6 = 0/0/0`) while the
   inverter remained in mode 3 Passive.** At `21:13:54.709725 UTC` the old
   session's restore command wrote raw words `[0,0,0,0,0,0]` to `0x1187`
   (Gdes/Blo/Bup = 0/0/0 W); immediate FC03 readback matched. The restore did
   **not** write mode and did **not** reset the mode-3 session state because
   the original captured mode was already 3. Mode readback was 3 before,
   between and after both sessions; no mode command occurred after
   `20:03:03.834809 UTC`.
2. **The inverter physically returned to a zero-battery/idle state during the
   zero-schedule interval.** After the restoration readback the battery power
   was first observed at `0.0 W` at `21:13:57.059723 UTC` (+2.350 s; the
   intervening sample at +0.463 s was still the old +100 W measurement).
   Across the 76 battery samples from `21:13:57.059723` to
   `21:15:04.645108` (span 67.585 s) battery power was exactly `0.0 W` every
   sample; in the `21:14:00–21:15:00` idle window the inverter AC was
   `+5.82 W` mean (0…10 W), PCC raw was `−54.18 W` (import), system load
   `0x04AF` was `+60.45 W`, battery current `0.01 A`, battery voltage fell to
   `397.38 V` mean and DC bus was `675.92 V`. This was a real zero-target idle
   state, distinct from the earlier non-triggered low-branch `+10…22 W`
   charging state.
3. **The new software session wrote the prior successful Passive schedule
   directly, with no high-`Blo` command.** New session `c45a1ec0…` started at
   `21:14:39.756966 UTC`; its only physical command (at
   `21:15:05.376713 UTC`, readback observed `21:15:05.375970`) changed
   `0x1187/6` directly from `0/0/0` to raw `[65535,65436,0,100,0,400]`
   (`Gdes=−100 W, Blo=+100 W, Bup=+400 W`), immediate readback matched. There
   were zero high-`Blo` commands in the new session; the preceding state was
   `0/0/0` for 70.666 s. The last high-`Blo` command was `Blo=250 W` at
   `20:27:13.580223 UTC`, **2871.796 s (47 min 51.796 s)** before the new
   apply.
4. **The favourable +100 W charging behaviour was reproduced immediately.**
   The first sample after the apply (`21:15:05.808`) was still `0 W`; the next
   available battery sample (`21:15:07.791942`, +2.416 s after readback) was
   already `+100.0 W`, and all 160 samples in the settled
   `21:15:15–21:17:15 UTC` window were `+100.0 W` (battery current `0.26 A`,
   voltage `399.94 V`, SOC 70 %, temperature 7 °C). No new high-`Blo` command
   occurred. The read-only follow-up bundle extends the continuous `+100.0 W`
   record through `21:23:04.376 UTC` (456 additional cycles all +100 W, no new
   physical commands, mode 3, session still in progress), i.e. at least
   476.6 s (7 min 56.6 s) continuously from the first post-apply `+100 W`
   sample.
5. **The two successful operating points are quantitatively the same reported
   charging point, subject to normal 10 W quantisation and load fluctuation.**
   In equal 120 s windows (reference `20:28:00–20:30:00`; reproduction
   `21:15:15–21:17:15`) battery power is `+100.00 W` both times; inverter AC is
   `−82.84` vs `−79.94 W`, PCC import `157.10` vs `153.56 W`, system load
   `0x04AF` `74.20` vs `73.63 W`, DC bus `673.57` vs `674.05 V`, grid voltages
   `224.9/222.7/226.4` vs `224.8/224.4/226.7 V`, calculated reactive magnitude
   `7327` vs `7369 var`, PF ~0.021 both, battery temperature 7 °C and SOC 70 %
   both. The AC reporting partition closes (`0.0 W` equal-window residual in
   the new window); the unresolved reported battery/PV/inverter residual is
   `+17.16 W` in the reference 120 s window and `+20.06 W` in the new 120 s
   window (full reference settled window `+13.40 W`). No net energy gain is
   established.
6. **No short time-dependent decay was observed, but single-case data cannot
   distinguish a persistent latch from a direct-step trigger.** The high-`Blo`
   event preceded the new apply by 47.9 min and the zero-schedule idle interval
   by 70.7 s; charging still resumed immediately. Thus either (a) some
   activation/history state survived restoration and at least 47.9 min while
   mode 3 remained active, or (b) the direct simultaneous
   `0/0/0 → −100/100/400` step itself satisfies the activation condition.
   There is no evidence here for a short (<48 min) retention timer; a
   permanent-until-mode-change latch, a long time constant and direct-step
   activation remain unresolved.
7. **Qualification of the previous high-`Blo` hypothesis:** high-`Blo` remains
   a verified trigger in the original session, but it is **not necessary for
   every re-apply** after restoration in these preserved conditions. In
   particular, the previous statement that schedule `0/0/0` alone resets the
   tracked state is not supported: the 20:03/20:22 low-branch histories also
   involved mode transitions, whereas this restoration kept mode 3 unchanged
   and charging resumed on direct re-apply. Mode transition remains the
   best-supported reset condition; direct-step activation is an alternative
   explanation. No hidden latch register was directly read.
8. **Software session state and physical inverter regulation state are
   distinct.** The old software session ended at `21:13:54.862898 UTC`; the
   new session started `44.894 s` later (restoration readback → new session
   start `45.047 s`; restoration readback → new apply `70.666 s`). Across that
   boundary the physical mode stayed 3, the inverter executed the zero-target
   state and then the new schedule. The software session change did not reset
   the physical ability to track `+100 W` immediately; equally, the software
   "restore verified" record did not prove any internal hidden state was
   cleared, only that the schedule register was restored to `0/0/0`.

## 2. Immediate read-only evidence preservation

Private bundle (owner-only, SHA-256 manifest verified at creation and before
analysis):
`.private-evidence/observation-20261223T2115Z-ari-reproduction/`.

| Item | Preserved contents |
|---|---|
| Telemetry window `20:48:00–21:20:00 UTC` via read-only SQLite WAL snapshot | 2,273 cycles; 121,610 measurements; 19,336 blocks; 6,229 auxiliary snapshots; 10,430 auxiliary blocks; 10,414 auxiliary values; 1 System Log event |
| Control audit | Full read-only `control-audit.sqlite` backup snapshot plus bounded window JSONL: 2 overlapping sessions (old `4b4960c1…`, new `c45a1ec0…`), 2 physical commands (restore + new apply), 8 control-audit events, 9 physical-audit events |
| System Log | Full read-only SQLite backup snapshot + window JSONL + schema snapshot |
| Recovery snapshots | 102 files copied read-only from `control-recovery-snapshots/` |
| Config/state copies | Private `config.toml`, `config.ems.toml`, acquisition state, retention state, Emonio remembered-device state (never committed) |
| Available Emonio recording | Read-only snapshot copied from the live recording directory: 241 `VALID` records, `20:33:08.112918–20:53:08.149926 UTC`, session `2026-12-23T203306Z_emonio-b583fc` |

Follow-up bundle (also owner-only, SHA-256 verified):
`.private-evidence/observation-20261223T2115Z-ari-reproduction-followup-20261223T212307Z/`
contains the `21:17:00–21:23:04.376 UTC` extension (456 cycles, 24,407
measurements, 3,887 blocks, 1,979 auxiliary snapshots, 3,198 auxiliary
blocks/3,196 values; full audit/System Log snapshots, 102 recovery snapshots
and captured Emonio snapshot). It records no new physical command after the
`21:15:05` apply and all 456 cycles at battery `+100.0 W` (current `0.2596 A`,
voltage `400.36 V`, temperature 7 °C, SOC 70 %, inverter `−83.11 W` mean, PCC
raw `−157.32 W`, `0x04AF` `74.41 W`, DC bus `674.71 V`, calculated reactive
magnitude `7397 var`, residual `+16.89 W`); mode readbacks remain `[3]` and
the session remains `in_progress` at `21:23:08 UTC`.

The Emonio recording stopped at `20:53:08 UTC` and does **not** cover the
`21:13–21:23 UTC` restoration/reproduction transition. No Emonio device or
network fetch was performed; the independent-meter gap for the new case
remains.

**Additional Emonio-boundary consumer (operator estimate only):** the MacBook
running Omarchy and its continuously connected AC power adapter are a
potential additional consumer within the Emonio measurement boundary. The
operator estimates approximately **20 W**, but this is **not a measurement**
and is **not subtracted** from any measured Emonio/SOFAR/grid value; no
adapter disconnection experiment was requested or performed. It remains an
additional boundary/load uncertainty.

## 3. Exact chronology and verified register values

### 3.1 First successful session and restoration

The previous successful session `4b4960c1-e0cf-46af-9e7c-432f862f1a35`
started `20:20:20.717490 UTC` in mode 3 with schedule `0/0/0`. Its commands
included `Blo=250 W` at `20:27:13.581107 UTC` (readback
`[65535,65436,0,250,0,400]`) and final schedule `−100/100/400` at
`20:27:44.109064 UTC` (readback `[65535,65436,0,100,0,400]`). Charging stayed
`+100 W` until restoration.

| Time (UTC) | Verified action/state |
|---|---|
| `21:13:54.709725` | FC03 immediate readback of restore write: raw `[0,0,0,0,0,0]`, decoded `Gdes=0, Blo=0, Bup=0`, match=true |
| `21:13:54.710402` | Physical restore command recorded; FC16 request `01 10 11 87 00 06 0C 00 00 00 00 00 00 00 00 00 00 00 00 75 10`; response `01 10 11 87 00 06 F5 1E`; outcome `write_acknowledged_readback_verified`; gateway processing 563.332 ms |
| `21:13:54.731113` | Control event `interactive_control_restore_requested`; label `Original mode restored · thresholds retained`; physical transmission true |
| `21:13:54.862898` | Old software session ended, status `ended_after_physical_restoration` |
| `21:13:56.245787` | Auxiliary mode readback `[3]` (still Passive) |
| `21:13:57.059041` | Auxiliary `0x1187/10` readback `[0,0,0,0,0,0,0,0,0,0]`; battery sample at `21:13:57.059723` first observed `0.0 W` |
| `21:14:48.297300`, `21:15:02.409227` | Auxiliary schedule block still all-zero; mode readbacks `[3]` throughout |

The restoration changed only `0x1187/6`; **no mode write** occurred. The
mode-3 state persisted across the software session end.

### 3.2 New session direct re-apply

| Time (UTC) | Verified action/state |
|---|---|
| `21:14:39.756966` | New session `c45a1ec0-5136-4f30-b4df-3826d26170da` started; `21:14:39.760584` session-requested event; `21:14:39.770267` original physical snapshot preserved |
| `21:14:40.752367` | Auxiliary mode readback `[3]`; still schedule `0/0/0` |
| `21:15:00.926567` | Auxiliary mode readback `[3]`; schedule block still `[0,0,0,0,0,0]` |
| `21:15:04.788774` | Proposal updated to `Gdes=−100, Blo=100, Bup=400` (plus mode 3, timeout 0/0, allowed feed-in/import 0/0, unbalanced_support 1) |
| `21:15:04.867592` | Command reviewed (preparation only, no transmission) |
| `21:15:05.375970` | Immediate FC03 readback of apply write: raw `[65535,65436,0,100,0,400]`, decoded `Gdes=−100, Blo=100, Bup=400`, match=true |
| `21:15:05.376713` | Physical apply command recorded; FC16 request `01 10 11 87 00 06 0C FF FF FF 9C 00 00 00 64 00 00 01 90 AD D3`; response `01 10 11 87 00 06 F5 1E`; outcome `write_acknowledged_readback_verified`; gateway processing 189.774 ms |
| `21:15:05.402040` | Control event `interactive_control_apply_requested`; verified; physical transmission true |
| `21:15:06.769621`, `21:15:06.958946`, `21:15:10.524837` | Auxiliary mode readback `[3]` (unchanged) |
| `21:15:07.791150` | Auxiliary `0x1187/10` readback `[65535,65436,0,100,0,400,0,0,0,0]` |
| `21:15:07.791942` | First battery sample after apply: `+100.0 W`, battery current `0.26 A`, voltage `401.5 V`; +2.416 s after apply readback |

The new session contained exactly **one** physical command; the audit snapshot
had no other physical command in this session through the preserved end. The
new session remained in progress at preservation cutoff. The raw request was
identical to the earlier final `−100/100/400` write, but unlike the original
session it was issued directly from `0/0/0` without an intervening high-`Blo`
command.

## 4. Return to low-power state and transition comparison

The zero-target interval `21:13:57.059723–21:15:04.645108 UTC` contained 76
battery samples, **all exactly `0.0 W`**, span 67.585 s. One sample at
`21:13:57.059723` still had inverter `−90 W`/PCC `−120 W` as the converter
turned down; from the `21:14:00–21:15:00` idle window the inverter was at its
near-zero AC state. This confirms the inverter actually returned to a
zero-battery/low-power state, not merely a hidden software flag.

| Quantity (mean, range where useful) | Pre-restore tracked `21:12:30–21:13:50` (n=105) | Zero-target idle `21:14:00–21:15:00` (n=67) | New settled `21:15:15–21:17:15` (n=160) |
|---|---:|---:|---:|
| Battery power (W) | `+100.0` | **`0.0`** (all cycles) | `+100.0` (all cycles) |
| Battery current (A) | `0.259` | `0.0099` | `0.260` |
| Battery voltage (V) | `400.08` (399.2…400.7) | `397.38` (396.4…398.6) | `399.94` (399.3…401.1) |
| Battery temperature / SOC | `7 °C` / `70 %` | `7 °C` / `70 %` | `7 °C` / `70 %` |
| Inverter AC total (W) | `−86.76` | `+5.82` (0…10) | `−79.94` |
| PCC raw active total (W) | `−159.90` | `−54.18` | `−153.56` |
| System load `0x04AF` (W) | `+73.24` | `+60.45` | `+73.63` |
| DC bus voltage (V) | `675.06` (672.5…677.3) | `675.92` (674.8…677.7) | `674.05` (672.4…677.0) |
| Grid voltage L1/L2/L3 (V) | `225.13 / 225.16 / 226.86` | `225.33 / 225.00 / 227.32` | `224.80 / 224.44 / 226.71` |
| Grid frequency (Hz) | `49.989` | `49.986` | `49.965` |
| PCC current L1/L2/L3 (A) | `11.013 / 10.953 / 10.996` | `11.019 / 10.926 / 10.974` | `10.957 / 10.856 / 10.901` |
| Inverter current L1/L2/L3 (A) | `1.175 / 1.251 / 1.242` | `1.165 / 1.250 / 1.231` | `1.145 / 1.257 / 1.241` |
| Calculated reactive magnitude (var) | `7438.6` | `7435.7` | `7369.4` |
| Calculated apparent power (VA) | `7440.3` | `7435.9` | `7371.0` |
| Calculated PF total | `0.0215` | `0.0073` | `0.0208` |
| Residual `P_bat+P_inv−P_pv` (W) | `+13.24` | `+5.82` | `+20.06` |

SOFAR-reported reactive power/S/PF registers remain unavailable/raw zero;
the reactive values above are arithmetic `sqrt(S²−P²)` magnitudes from
reported voltages, currents and active power, with sign not independently
verified. Across the restoration and re-apply, grid voltages, frequency,
phase currents, calculated reactive magnitude and battery temperature stayed
essentially within their normal fluctuation ranges; battery voltage sagged to
`396–398 V` at zero current and rebounded to `~400–401.5 V` on current
restart; DC bus moved from `675.92 V` idle to `674.05 V` settled; battery
current switched `0.01 A → 0.26 A` in one sampling gap. During the apply
transition (`21:15:05.808–21:15:14.254`, 11 cycles, battery mean `90.91 W`,
range 0→100 W), grid voltage was `224.87/224.39/226.85 V`, frequency
`49.976 Hz`, currents near the pre-restore values, DC bus `674.35 V`, battery
voltage `396.4…401.5 V`, temperature 7 °C.

## 5. Quantitative comparison of both successful operating points

| Quantity (mean; ranges in text) | Reference full `20:28:00–20:38:17` (n=810) | Reference 120 s `20:28:00–20:30:00` (n=162) | Reproduction 120 s `21:15:15–21:17:15` (n=160) |
|---|---:|---:|---:|
| Battery power (W) | `+100.0` | `+100.0` | `+100.0` |
| Battery V×I (W) | `103.80` | `103.87` | `103.99` |
| Battery current (A) | `0.2598` | `0.260` | `0.260` |
| Battery voltage (V) | `399.60` | `399.51` | `399.94` |
| Battery temperature / SOC | `7 °C` / `70 %` | `7 °C` / `70 %` | `7 °C` / `70 %` |
| Inverter AC total (W) | `−86.60` | `−82.84` | `−79.94` |
| PCC raw / import magnitude (W) | `−159.99` / `159.99` | `−157.10` / `157.10` | `−153.56` / `153.56` |
| System load `0x04AF` (W) | `73.41` | `74.20` | `73.63` |
| Reported AC LOAD/EPS total (W) | `237.31` | `238.58` | `232.13` |
| DC bus voltage (V) | `672.87` (n=209) | `673.57` (n=40) | `674.05` (n=40) |
| Grid voltage L1/L2/L3 (V) | `225.46 / 223.14 / 226.10` | `224.89 / 222.70 / 226.39` | `224.80 / 224.44 / 226.71` |
| Grid frequency (Hz) | `49.997` | `50.0075` | `49.9653` |
| PCC current L1/L2/L3 (A) | `10.967 / 10.833 / 10.848` | `10.963 / 10.792 / 10.867` | `10.957 / 10.856 / 10.901` |
| Inverter current L1/L2/L3 (A) | `1.113 / 1.238 / 1.296` | `1.099 / 1.259 / 1.279` | `1.145 / 1.257 / 1.241` |
| Estimated S total (VA) | `7342.7` | `7329.0` | `7371.0` |
| Estimated reactive magnitude (var) | `7341.0` | `7327.3` | `7369.4` |
| Estimated PF total | `0.0218` | `0.0214` | `0.0208` |
| Residual `P_bat+P_inv−P_pv` (W) | `+13.40` | `+17.16` | `+20.06` |
| AC partition residual `inv−pcc−0x04AF` (W) | `−0.025` | `+0.062` | `0.000` |
| PV1/PV2 reported (W) | `0 / 0` | `0 / 0` | `0 / 0` |

The reference late tracked interval `20:48:00–21:13:50 UTC` (2,016 cycles,
span 1,549.37 s) also stayed at `+100.0 W` battery, mean inverter `−87.96 W`,
PCC raw `−161.58 W`, `0x04AF` `73.56 W`, residual `+12.04 W`, with grid
voltage `224.85/222.86/225.83 V` and calculated reactive magnitude
`7348 var`. Thus the new 120 s window reproduces the same reported charging
state and low-PF/high-reactive-current regime; the modest differences in
inverter/PCC/load are at the 10 W reporting quantum and normal load drift.
The reported energy balance still does not demonstrate net gain: in the new
120 s window reported battery energy is `3.32 Wh`, inverter AC draw
`2.65 Wh`, system load `2.44 Wh`, PCC import `5.10 Wh`, PV `0 Wh`; the
battery/inverter/PV residual is `+20.06 W` (`V×I` form `+24.05 W`), unresolved
without calibrated independent AC and DC metering. No new Emonio overlap
exists for this window.

## 6. Software session versus physical regulation state

- **Software state:** old session `4b4960c1…` ended
  `21:13:54.862898 UTC` (`ended_after_physical_restoration`); new session
  `c45a1ec0…` began `21:14:39.756966 UTC` (44.894 s after old end; 45.047 s
  after restore readback) and applied at `21:15:05.376713 UTC` (70.666 s after
  restore readback). New session audit has one physical command, no high-`Blo`
  command. The Viewer's restore label `Original mode restored · thresholds
  retained` reflects the captured original mode 3 already being active and
  only the schedule register being written.
- **Physical state:** mode readbacks remained `[3]` throughout; `0x1187/10`
  readback moved from `−100/100/400` to `0/0/0` at `21:13:57.059` and back to
  `−100/100/400` at `21:15:07.791`; battery power moved `+100 → 0` (first
  zero sample `21:13:57.059`, +2.350 s after restore readback) and back to
  `+100` (first `+100` sample `21:15:07.792`, +2.416 s after apply readback).
- The zero-schedule idle state proves physical output can follow `0/0/0`
  independently of the hidden activation history. Conversely, the immediate
  re-apply proves the software session boundary did not reset whatever
  allowed tracking, and the restore command did not clear it in a way that
  required a new high-`Blo` trigger.

## 7. What this means for the high-`Blo` activation / retention hypothesis

**Verified facts:**

- In the original session, low schedules `0/50/400` and `0/100/400` produced
  low-branch charging; `Blo=250 W` preceded the transition to `+100 W`
  tracking; the final `−100/100/400` held `+100 W`.
- In the new case, no high-`Blo` command occurred in the new session; the
  direct schedule write from `0/0/0` to `−100/100/400` produced `+100 W`
  within one available sampling gap (~2.4 s), after 76 zero-battery samples /
  70.7 s of zero schedule and 47.9 min after the last high-`Blo` command.
- Mode 3 was unchanged throughout restoration and between sessions; mode
  transitions (0/4/3) were present in the earlier low-branch reset histories,
  while this case had no mode transition.

**Qualified interpretation:**

- The previous statement "a new high-`Blo` is required after schedule
  `0/0/0` reset" is **too strong**. High-`Blo` is a sufficient trigger in the
  original session, but this reproduction shows either that an activation
  latch survived schedule-only restoration for at least 47.9 min in mode 3,
  or that the direct `0/0/0 → −100/100/400` step itself can activate tracking.
- The earlier claim that schedule `0/0/0` resets the tracked state should be
  narrowed: current evidence supports **mode transitions** as the confirmed
  reset context, whereas a zero schedule alone while mode 3 remains active did
  not prevent immediate tracking on re-apply. It still drove the physical
  battery target to exactly zero.
- **Time-dependent retention/hysteresis:** not directly observed. The data
  exclude a simple decay <47.9 min only if the latch explanation is correct;
  they cannot separate a permanent-until-mode-change latch, a long internal
  time constant, or direct-step activation. No hidden DS/channel state
  (`3C5`/`F15E`/`F146`/`EF00` etc.) is readable in Modbus telemetry.
- **Distinguishing next experiment (proposal only, not executed):** under a
  separately authorized supervised session, compare (i) fresh mode-3 entry
  after a mode transition with direct `0/0/0 → −100/100/400` and no high-`Blo`
  versus (ii) the same direct write after a high-`Blo` trigger, and vary the
  zero-schedule dwell; keep mode unchanged in one arm. This would separate
  mode-transition reset, long retention and direct-step activation. No such
  command was sent here; do not assume the former DC supply is connected or
  alter the active session.
- **Historical direct-transition review and autonomy assessment:** the full
  preserved audit contains 17 transitions to exact `−100/100/400`, but only
  this reproduction is a direct simultaneous `0/0/0 → −100/100/400`; it had
  the prior high-`Blo` in the same mode-3 entry, and zero direct transitions
  without prior high-`Blo` exist. The preserved evidence therefore cannot
  distinguish persistent internal activation from direct-step activation.
  Passive mode stays active across software sessions, while `0x1187` schedule
  values are RAM-only and timeout `0/0` disables fallback; no supported
  persistent Self-use target to the same +100 W point was found. See
  [Passive autonomy, direct-step evidence and persistent Self-use alternatives
  2026-12-23](passive-autonomy-direct-step-20261223.md).

## 8. Verified findings vs inference vs unresolved

- **Verified (audit/telemetry):** exact restore/apply frames, readbacks,
  mode 3 throughout, schedule 0/0/0 for 70.666 s, battery 0 W for 76 samples,
  no high-`Blo` in new session, direct `−100/100/400` apply, `+100 W` at
  first available post-apply sample and all 160 settled samples, elapsed times
  and quantitative comparison above, Emonio recording ends `20:53:08` and
  does not cover the new case.
- **Probable inference:** the +100 W state is a mode-3/Passive tracked
  regulation state rather than a property of the final schedule alone; mode
  transitions are the likely reset condition; schedule zero clears output
  target but not necessarily hidden activation memory.
- **Unresolved:** whether the persistent factor is a hardware/DS latch, a
  long hysteresis/time-constant state, or direct-step activation; exact
  internal register/flag; calibrated AC/PCC/DC energy balance and the
  `+20 W` residual; emitter/CT phase-angle effect in the new case (no Emonio
  coverage); long-term persistence after much longer zero dwell or inverter
  restart; whether the same direct re-apply works after a mode transition
  without any prior high-`Blo`.

## 9. Related documents

- [Favourable charging operating point 2026-12-23 ~20:31 UTC](favourable-charging-operating-point-20261223.md)
- [ARI/Labor internal power regulation, DC-bus diagnostics and PCC/fallback review](ari-labor-internal-power-regulation-dc-bus.md)
- [Battery converter channel state machine and ARI transition 2026-12-23](battery-converter-channel-state-machine-20261223.md)
- [V120005 vs V112351 DS regulation sign regions and internal variables 2026-12-23](ds-regulation-sign-regions-20261223.md)
- [Register `0x04AF` origin and ARI DC-supported condition 2026-12-23](register-0x04af-origin-control-relevance-20261223.md)
- [Passive autonomy, direct-step evidence and persistent Self-use alternatives](passive-autonomy-direct-step-20261223.md)
- [ARI Passive charging reproduction at ~21:48 UTC with Bup=300 W](ari-passive-reproduction-2148-20261223.md)
- [Consolidated research conclusions](../../research/CONCLUSIONS.md)
