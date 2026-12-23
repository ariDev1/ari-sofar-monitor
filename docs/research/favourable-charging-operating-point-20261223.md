# Favourable charging operating point at ARI — 2026-12-23 ~20:31 UTC

Status: 2026-12-23, read-only investigation of preserved and live-read-only
evidence on branch `research/external-energy-management`. No Modbus write,
inverter/gateway configuration change, firmware modification/deployment,
service restart, electrical change, DC-supply removal or operator-session
interruption was performed by this investigation. Raw evidence and private
configuration remain outside Git.

> **Operator confirmation update (2026-12-23, after the initial report):**
> The operator confirmed that the temporary 200 W external DC supply was
> **physically disconnected** for the capacitor-only experiments, including
> the 20:31 UTC observation. The current ARI experimental baseline is:
> external DC supply physically disconnected; zero PV input; delta capacitors
> connected to AC LOAD; normal grid-connected operation. Earlier DC-supported
> experiments (reported PV1 ~188–193 W; preserved private bundles
> `ari-dc-supported-20261223T1635Z-1645Z` and
> `ari-dc-supported-selfuse-postrestore-20261223T1649Z-1657Z`) remain
> separate historical evidence, are not part of this observation, and must
> not be assumed to be the current connection state. The 20:31 zero DC/PV
> input is now both **register-reported zero** and **operator-confirmed
> physical disconnection**; those two evidence layers remain explicitly
> distinguished below. The energy balance and hypotheses are updated
> accordingly: the former external DC supply is closed as an unmeasured
> source explanation for the 20:31 observation and must not be assumed
> connected in future investigations.

> **Reproducibility follow-up (2026-12-23 ~21:15 UTC):** see
> [ARI Passive charging reproduction after restoration and schedule-only re-apply
> 2026-12-23 ~21:15 UTC](ari-passive-reproduction-restoration-20261223.md).
> The previous successful mode-3 `−100/100/400` schedule was restored to
> `0/0/0` while mode stayed 3; the inverter returned to battery `0.0 W` for
> 76 samples (70.7 s), then a new software session directly re-applied
> `−100/100/400` with **no high-`Blo` command** and battery returned to
> `+100.0 W` within ~2.4 s. This qualifies the earlier high-`Blo`/schedule-zero
> reset statement: high-`Blo` remains a sufficient trigger, but is not
> required for every restored re-apply; either a hidden activation state
> survived schedule-only restoration in mode 3 for up to 47.9 min, or the
> direct `0/0/0 → −100/100/400` step itself activates tracking. Mode
> transitions remain the confirmed reset context; exact retention/latch
> mechanism is unresolved. The separate reproduction report and preserved
> bundle supersede the earlier claim that schedule `0/0/0` alone resets the
> tracked state.

> **Experimental boundary note (operator estimate only, 2026-12-23):** the
> MacBook running Omarchy and its continuously connected AC power adapter are
> a potential additional consumer within the Emonio measurement boundary.
> The operator estimates approximately **20 W**; this is an operator estimate,
> not a measurement, and is **not subtracted** from any measured
> Emonio/SOFAR/grid value. No adapter disconnection experiment was requested
> or performed. It remains an additional boundary/load uncertainty alongside
> the low-PF Emonio/SOFAR phase-angle/scale discrepancy.

Related authoritative documents:

- [ARI/Labor internal power regulation, DC-bus diagnostics and PCC/fallback review](ari-labor-internal-power-regulation-dc-bus.md)
- [Passive autonomy, direct-step evidence and persistent Self-use alternatives](passive-autonomy-direct-step-20261223.md)
- [Battery converter channel state machine and ARI transition 2026-12-23](battery-converter-channel-state-machine-20261223.md)
- [Register `0x04AF` origin and ARI DC-supported condition 2026-12-23](register-0x04af-origin-control-relevance-20261223.md)
- [V120005 vs V112351 DS regulation sign regions 2026-12-23](ds-regulation-sign-regions-20261223.md)
- [Energy-balance residual and regulation investigation](energy-balance-residual-and-regulation-investigation.md)
- [PCC sample mode, native CHINT evidence and synchronized measurement plan](pcc-sample-mode-chint-synchronized-comparison-plan.md)
- [ARI physical execution of the 100 W charging preset 2026-12-22](ari-charging-preset-physical-execution-20261222.md)

Reusable read-only analyzer and synthetic test:
`research/measurement/analyze_favourable_charging_20261223.py`,
`research/measurement/test_favourable_charging_20261223.py`.

**Evidence classes used below.** *Verified measured/audit:* raw persisted rows,
timestamps, raw register words, command-audit readbacks, auxiliary readbacks,
System Log events and the copied independent Emonio recording snapshot, with
the exact preserved windows named. *Verified arithmetic:* means, quantisation
ranges, identities, energy integration and equivalent phase angles computed
from those rows. *Operator-supplied evidence:* the approximate 20:31 UTC
Emonio P3 snapshot, retained separately because no raw Emonio record exists
at 20:31 UTC. *Probable inference*, *unresolved* and *static (cited)* are
marked where used. No measurement value was corrected or replaced.

## 1. Executive findings

1. **The SOFAR-reported `+100 W` battery charging point is a post-trigger
   tracked state, not a property of the final schedule alone.** The exact
   Passive schedule `Gdes=-100 W, Blo=100 W, Bup=400 W` was preserved 16 times
   in total: 15 zero-PV intervals on 2026-12-22 plus the 2026-12-23
   observation. On 2026-12-22, 12/15 gave tracked battery `+100 W`; 3/15
   gave low-branch `+18.65…+22.18 W` with nearly identical inverter/PCC
   signs. Every one of the 13 tracked intervals (12 historical plus today)
   had a preceding high-`Blo` trigger (`250…350 W`) since the current mode-3
   entry; none of the 3 low-branch intervals did (`0/3` low had a trigger,
   `13/13` tracking had one). Today the immediately preceding low-branch
   `Blo=100/Gdes=-50…+50` intervals delivered only `+4.4…+12.1 W`; the
   `Blo=250 W/Gdes=-100 W` command at `20:27:13.581 UTC` triggered tracking,
   `Blo=160 W` then delivered about `+165 W`, and the final `Blo=100 W` command
   at `20:27:44.109 UTC` held exactly `+100.0 W` for all 810 settled cycles
   (`20:28:00–20:38:16 UTC`).
2. **Mode/schedule history resets the state.** Observed low-branch outcomes
   followed a mode-3 entry without a high-`Blo` trigger, and the 2026-12-23
   context includes mode-4/mode-0/mode-3 and schedule `0/0/0` transitions
   that returned a previously tracked `Blo=50/100/150 W` state to the low
   branch (`+9…+13 W`). Mode 3 alone with a valid schedule is not sufficient;
   the tracked latch/state is history-dependent.
3. **The reported `+100 W` charging is accompanied by large reactive current,
   not by measurable zero-grid operation.** In the settled window SOFAR
   reports battery `+100.0 W`, inverter AC `-86.60 W` (`L1/L2/L3`
   `-9.01/-23.01/-43.90 W`), PCC raw total `-159.99 W` (import under the
   preserved convention), `0x04AF` system load `+73.41 W`, PV1/PV2 `0 W`, DC
   bus `672.87 V`, battery `399.60 V / 0.260 A` (`V×I = 103.80 W`). PCC
   currents are `10.97 / 10.83 / 10.85 A` at only ~`160 W` active total;
   calculated apparent power is ~`7343 VA`, PF ~`0.022`, reported PCC
   Q/S/PF fields are raw zero/mask-unsupported. The residual
   `P_bat + P_inv − P_pv` is `+13.40 W` (`V×I` form `+17.19 W`), in the same
   range as earlier zero-PV states; it is unresolved measurement/energy
   balance uncertainty, not net generation.
4. **The independent Emonio P3 snapshot shows ~19 W active import at
   ~8.7 kvar capacitive reactive power, but the active discrepancy from SOFAR
   is quantitatively consistent with a ~1° phase-angle difference at that
   reactive current.** Operator snapshot: P `+18.8642 W`, Q `-8701.7881 var`,
   S `8701.8438 VA`, PF `0.0022`; SOFAR PCC `-170 W` raw (170 W import),
   difference `151.1358 W` = `atan(151.1358/8701.7881) = 0.995°`. The
   preserved Emonio recording (which starts at `20:33:06.810 UTC`, after the
   20:31 snapshot) independently covers `20:33:08–20:39:42 UTC`: overlap
   means are Emonio P `+18.55 W`, Q `-8490.76 var`, S `8490.85 VA` versus
   SOFAR PCC import `158.95 W`, difference `140.40 W` = `0.947°` at Emonio Q.
   Per-phase equivalent phase differences are `-0.95°/-1.24°/-0.65°`;
   Emonio currents are uniformly ~`1.15×` SOFAR PCC currents
   (`1.156/1.155/1.151`) and Emonio S is `1.155×` the SOFAR V×I estimate.
   This is consistent in scale with the earlier 2026-12-14 ~`1°`/1.2× overlap
   and with a 3×50 µF delta-capacitor reactive regime (ideal `-7176 var` at
   the recording voltage; Emonio indicates `-8491 var`, implied ~`59.2 µF`
   effective including any other path).
5. **The ~19 W Emonio reading does not establish reduced real grid energy or
   net gain.** Over the 308.6 s Emonio/SOFAR overlap, Emonio active import
   corresponds to only `1.59 Wh`, while SOFAR reports inverter AC draw
   `7.45 Wh` plus system load `6.18 Wh` = PCC import `13.63 Wh`, and battery
   charging `8.57 Wh` (reported; `V×I` ~`8.9 Wh`). Emonio's 1.59 Wh cannot
   supply even the reported inverter AC draw, let alone load + battery. The
   operator has confirmed the temporary external 200 W DC supply was
   physically disconnected for this observation, and reported PV1/PV2 are
   zero; there is therefore no external DC source term in this balance. The
   discrepancy must be explained by AC measurement phase/scale/boundary/
   processing effects (or another unmeasured AC path), not by hidden DC
   input. Register-reported zero input and operator-confirmed physical
   disconnection are separately preserved evidence.
6. **Energy accumulation in the settled window:** over `616.4 s` SOFAR
   reports battery energy `+17.12 Wh` (reported power; `V×I` ≈`+17.77 Wh`),
   inverter AC draw `14.83 Wh`, system load `12.57 Wh`, PCC import
   `27.39 Wh`, PV `0 Wh`, with the external DC supply operator-confirmed
   physically disconnected. The reported AC partition closes
   (`inverter − PCC − 0x04AF = −0.025 W` mean), so about `160 W` grid import
   supplies inverter draw `~87 W` plus reported system load `~73 W`; battery
   charging exceeds inverter AC draw by the `+13.4 W` residual. No source
   in the preserved evidence supplies free energy; the reactive capacitor
   bank can only exchange reactive energy, and the former DC supply cannot
   account for the residual because it was physically disconnected.
7. **Ranked leading hypothesis for the "favourable" observation:** the
   ~19 W Emonio active indication is primarily a low-PF phase-angle/CT-scale
   measurement effect (with possible AC boundary contribution from the
   upstream measurement arrangement), while the `+100 W` battery state itself
   is a real SOFAR-reported tracked mode-3 state enabled by the preceding
   high-`Blo` trigger. The observation did not demonstrate net energy gain,
   zero-grid operation or a new inverter power-production mechanism.

## 2. Immediate evidence preservation

All raw evidence is outside Git under owner-only `.private-evidence/` with
`manifest.json` and verified `SHA256SUMS` (checked before analysis; raw files
were not edited, spliced or interpolated).

| Bundle | Window / purpose | Preserved contents (row counts) |
|---|---|---|
| `observation-20261223T2031Z-ari-favourable-charging/` | 2026-12-23 19:45:00–20:40:17 UTC export request; actual telemetry cutoff 20:38:16.7 UTC; observation ~20:31 | Telemetry: 3,351 cycles, 179,151 measurements, 29,037 blocks, 13,027 auxiliary snapshots, 22,105 auxiliary blocks, 22,067 auxiliary values, 11 System Log events. Also full read-only `audit/control-audit.sqlite` snapshot + window JSONL (4 sessions, 33 physical commands, 107 control-audit events, 109 physical-audit events), `system-log/system-log.sqlite` snapshot, immutable `recovery-snapshots/` copy, private configuration/retention/acquisition-state copies, and a snapshot of the independent Emonio P3 recording starting 20:33:06 UTC |
| `observation-20261223T2031Z-ari-favourable-charging-followup-20261223T205340Z/` | Follow-up 2026-12-23 20:38:17–20:53:40 UTC (no new operator commands) | 1,201 cycles, 64,270 measurements, 10,225 blocks, 1,356 auxiliary snapshots, 2,157 auxiliary blocks/values, 2 System Log events; 0 new physical commands/sessions; audit and System Log snapshots refreshed; updated Emonio recording snapshot through 20:53:08 UTC (241 `VALID` records from 20:33:08); SHA-256 manifest verified |
| `observation-20261223T2031Z-ari-context-1500Z-1945Z/` | Supplementary 2026-12-23 15:00:00–19:45:00 UTC context (retention still covered it at preservation time) | 17,989 cycles, 965,388 measurements, 157,377 blocks, 10,868 auxiliary snapshots, 18,422 auxiliary blocks, 18,391 auxiliary values, 70 System Log events; SHA-256 manifest verified |
| Existing preserved reference bundles | 2026-12-19, 2026-12-21, 2026-12-22 and earlier 2026-12-23 | Used read-only for all historical comparisons; SHA-256 manifests unchanged |

The Emonio recording snapshot in the observation bundle
(`emonio-recording-20261223T203306Z/`, session start `20:33:06.810216 UTC`,
application `0.4.33`, P3 `3.0.79-verified` map, read-only/write_capability
false, 2 s acquisition, 5 s recording) contains 80 `VALID` records from
`20:33:08.112918` to `20:39:42.153808 UTC`. It does **not** cover the
20:31 operator snapshot; that snapshot is preserved as operator-supplied
external evidence. The Emonio GUI screenshot showed `REC OFF`, consistent
with the recording start after the observation. No Emonio data was fetched
from the device or network by this investigation.

## 3. Observed operating point (settled window 20:28:00–20:38:16.702 UTC)

Settled window starts after the final schedule write at `20:27:44.109 UTC`;
810 cycles; span `616.425 s`; signs preserved from SOFAR telemetry. Active
power registers are 10 W quantised; duty `0x04AF` (`active_power_load_system_reported`)
is a derived reporting field, not an independent load meter.

| Quantity | Mean (min…max) | n | Notes |
|---|---:|---:|---|
| Battery power register / V×I | **+100.00 W** (100…100) / **+103.80 W** | 810 | current `+0.2598 A` (0.25…0.26), voltage `399.60 V` (398.6…400.4), SOC `70 %`, temp `7 °C`, SOH `100 %` |
| Inverter AC total | **−86.60 W** (−100…−70) | 810 | L1 `−9.01`, L2 `−23.01`, L3 `−43.90 W` (10 W steps) |
| Inverter AC currents L1/L2/L3 | `1.113 / 1.238 / 1.296 A` | 810 | much smaller than PCC currents |
| PCC raw active total | **−159.99 W** (−170…−140) | 810 | preserved convention: negative raw = import; L1/L2/L3 `−57.57 / −53.89 / −48.53 W` |
| PCC currents L1/L2/L3 | `10.967 / 10.833 / 10.848 A` | 810 | large near-reactive current at ~160 W active |
| AC voltages L1/L2/L3 / frequency | `225.46 / 223.14 / 226.10 V` / `49.997 Hz` | 810 | range L1 223.7…226.5 V, frequency 49.95…50.03 Hz |
| Calculated PCC apparent / PF / \|Q\| | `7342.73 VA` / `0.0218` / `7340.99 var` | 810 | calculated from reported V and PCC I; reported Q/S/PF registers are raw zero/unavailable |
| System load `0x04AF` | **+73.41 W** (60…90) | 810 | derived `max(0, inv − pcc_phase_sum + ext)`; reporting boundary |
| LOAD/EPS reported total | `237.30 W` (230…240) | 810 | P2-derived reporting; L1/L2/L3 `98.01/79.22/60.07 W`; not independent |
| PV1/PV2 reported | **0 W / 0 V / 0 A** all cycles | 810 | register-reported zero; operator separately confirmed the temporary external DC supply was physically disconnected |
| DC bus voltage | `672.87 V` (668.3…676.7) | 209 | stable; no midpoint imbalance seen in nearest internal snapshot |
| Derived AC partition `inv − pcc − 0x04AF` | `−0.025 W` mean | 810 | reported stream internally coherent at reporting layer |
| Derived residual `P_bat + P_inv − P_pv` | **+13.40 W** mean | 810 | `V×I` form `+17.19 W`; unresolved measurement/energy residual |

**Follow-up persistence check (20:38:17–20:53:39 UTC; 1,201 cycles, no new
commands):** mode 3 and `-100/100/400` stayed unchanged; battery remained
exactly `+100.0 W`, inverter `−88.13 W`, PCC raw `−161.16 W`, system load
`73.05 W`, PV reported `0 W`, DC bus `670.44 V`, battery `399.84 V /
0.2597 A`, PCC current L1 `10.94 A`. The tracked hold therefore persisted
from `20:27:44 UTC` through at least `20:53:39 UTC` (~25.9 min; 1,611
settled cycles with battery `+100 W`). Commands and mode/schedule did not
change. The Emonio active indication did drift independently of SOFAR (see
§6.3), reinforcing that the displayed Emonio active value is not a stable
state indicator at low PF.

### 3.1 Configuration, battery/BMS and diagnostics readbacks

Latest auxiliary values before the cutoff (timestamps preserved; no values
filled):

| Item | Latest value (UTC) | Raw words / decoded |
|---|---|---|
| Mode `0x1110` | `20:38:16.620` | `[3]` = Passive |
| Passive setpoints `0x1187/6` | `20:38:09.129` | `[65535, 65436, 0, 100, 0, 400]` = Gdes `-100 W`, Blo `+100 W`, Bup `+400 W` |
| Passive timeout/action `0x1184/2` | `20:38:09.129` | `[0, 0]` |
| Allowed feed-in / import `0x118D/2`, `0x118F/2` | `20:38:15.139` | `[0, 0]` / `[0, 0]` |
| Dynamic battery limits `0x0644/2` | `20:38:15.914` | `[266, 1333]` = `2.66 A` charge / `13.33 A` discharge (actual ~`0.26 A`) |
| Configured battery limits | `20:21:36.115` | `[3500, 3500]` = `35 A` / `35 A` |
| BMS realtime `0x900E/8` | `20:38:11.401` | `[80, 532, 0, 70, 81, 100, 0, 0]`: capacity 80 %, pack voltage raw 532 (catalogue 53.2 V, scale inconsistent with ~400 V battery, unverified), current 0.0 A, cell temp 7 °C, SOC 81 %, SOH 100 %, protection 0/0 |
| BMS alarms `0x9016/2` | `20:38:11.401` | `[4096, 0]` = bit 28 only, unchanged from prior windows; bit meanings unverified |
| Fault words 1–18 / 19–30 | `20:38:12.948` | all 24 words `0`; active/unknown lists empty under documented V1.22 map |
| Internal DC-bus/internal diagnostics `0x06C4/8`, `0x06CD/4` | **nearest `20:19:25.647`** | bus ± halves `337.0 / 337.0 V`, balance current `0 A`, leakage `1 mA`, DC currents `−6/+2/+3 mA`, bus LLC `0 V`, buck/boost current `0 A`; no snapshot fell inside 20:28–20:38 |
| Energy statistics counters | **nearest `20:14:38.364`** | battery charge daily `1.18 kWh`, discharge daily `0.64 kWh`, grid purchase daily `0.79 kWh`, feed-in daily `0.45 kWh`, load daily `2.01 kWh`, PV daily `1.87 kWh`; no later snapshot in window, so not used for 20:31 delta |
| CT ratio / remote on-off / clock | `20:04:37`, `20:18:16`, `20:14:54` | CT ratio 40; remote on/off 1; inverter clock 2026-12-23 21:14:32 (local clock, do not merge with UTC without offset) |

### 3.2 Acquisition quality and communication events

In the settled window: 809 `success` + 2 `partial_failure` cycles; max gap
`2.275 s`; one block timeout at `20:32:53.309` on `0x06CC` (`dc_bus_voltage`,
1 s timeout) followed by transport quarantine at `0x0480` on `ac` and
communication restored at `20:32:55.784` after two failed cycles. Earlier in
the bundle: telemetry stale `20:21:21.121` and recovered `20:21:26.956`.
Missing/partial cycles were preserved, not fabricated. System Log contains 11
events between 19:45 and 20:38 including four authorization grants.

## 4. Complete preceding chronology and transitions

### 4.1 Observation bundle command chronology (2026-12-23, all 33 commands)

Every command below is a physical FC16 request with immediate FC03 readback
`match=true` in the preserved audit snapshot. Intervals are from that
command to the next command (or telemetry cutoff), showing cycle count and
means (`bat / inv / pcc / 0x04AF`, W); `n/a` means no complete telemetry
interval (between rapid mode/threshold commands).

| UTC | Command and proposed value | Readback | Interval s / n | bat / inv / pcc / 0x04AF W |
|---|---|---|---:|---|
| 19:57:24.259 | Passive Gdes 0 / Blo 100 / Bup 400 | match | 31.2 / 40 | 7.0 / +2.3 / −60.0 / 62.3 |
| 19:57:55.437 | Passive 0 / 169 / 400 | match | 18.3 / 23 | 3.9 / +6.5 / −58.3 / 64.3 |
| 19:58:13.690 | Passive 0 / 256 / 400 | match | 12.1 / 14 | **242.1** / −176.7 / −270.7 / 62.0 |
| 19:58:25.785 | Passive 0 / 100 / 400 | match | 13.1 / 15 | 116.7 / −117.5 / −178.1 / 76.3 |
| 19:58:38.842 | Passive 0 / 50 / 400 | match | 3.2 / 2 | 65.0 / −85.0 / −140.0 / 75.0 |
| 19:58:42.058 | Passive 0 / 0 / 0 | match | 77.2 / 88 | 0.5 / −1.3 / −71.6 / 71.3 |
| 19:59:59.242 | Mode 0 | match | 1.6 / 0 | n/a |
| 20:00:00.874 | Peak thresholds 200 / 100 W | match | 2.6 / 0 | n/a |
| 20:00:03.479 | Mode 4 | match | 27.9 / 35 | −55.7 / +60.0 / −12.8 / 77.5 |
| 20:00:31.380 | Mode 0 | match | 1.6 / 0 | n/a |
| 20:00:33.025 | Peak thresholds 100 / 100 W | match | 2.6 / 0 | n/a |
| 20:00:35.582 | Mode 4 | match | 4.5 / 3 | −83.3 / +70.0 / +35.0 / 67.5 |
| 20:00:40.115 | Mode 3 | match | 46.8 / 44 | 3.4 / +3.4 / −59.1 / 59.8 |
| 20:01:26.960 | Mode 0 | match | 2.0 / 0 | n/a |
| 20:01:28.944 | Peak thresholds 100 / 150 W | match | 2.7 / 0 | n/a |
| 20:01:31.596 | Mode 4 | match | 44.1 / 57 | −64.6 / +74.1 / −2.2 / 79.1 |
| 20:02:15.719 | Mode 0 | match | 1.7 / 0 | n/a |
| 20:02:17.415 | Peak thresholds 150 / 100 W | match | 2.6 / 0 | n/a |
| 20:02:20.020 | Mode 4 | match | 19.7 / 24 | −62.5 / +72.4 / +2.8 / 72.0 |
| 20:02:39.689 | Mode 0 | match | 1.7 / 0 | n/a |
| 20:02:41.399 | Peak thresholds 100 / 100 W | match | 2.7 / 0 | n/a |
| 20:02:44.070 | Mode 4 | match | 19.8 / 24 | −66.3 / +67.6 / −0.8 / 76.0 |
| 20:03:03.835 | Mode 3 | match | 1.7 / 0 | n/a |
| 20:03:05.500 | Passive 0 / 50 / 100 | match | 28.7 / 36 | 8.6 / +3.0 / −58.6 / 58.6 |
| 20:03:34.170 | Passive 0 / 0 / 0 | match | 1,051.8 / 871 | 8.3 / +4.9 / −57.2 / 62.1 |
| 20:21:05.938 | Passive 0 / 0 / 400 | match | 33.7 / 6 | 5.0 / +2.9 / −57.1 / 58.6 |
| 20:21:39.657 | Passive 0 / 50 / 400 | match | 24.5 / 29 | 2.1 / +2.3 / −55.3 / 57.7 |
| 20:22:04.139 | Passive 0 / 100 / 400 | match | 15.6 / 19 | 12.1 / +2.6 / −60.0 / 62.6 |
| 20:22:19.768 | Passive −50 / 100 / 400 | match | 248.8 / 333 | 4.4 / +1.6 / −55.4 / 57.0 |
| 20:26:28.532 | Passive +50 / 100 / 400 | match | 45.0 / 54 | 7.6 / +5.4 / −59.1 / 64.1 |
| 20:27:13.581 | Passive **−100 / 250 / 400** | match | 12.2 / 14 | **217.9** / −173.3 / −266.7 / 60.7 |
| 20:27:25.776 | Passive **−100 / 160 / 400** | match | 18.3 / 22 | 165.0 / −157.4 / −227.4 / 75.7 |
| 20:27:44.109 | Passive **−100 / 100 / 400** | match | 632.6 / 830 to cutoff | **100.1** / −86.9 / −160.1 / 73.5 |

The last verified Passive schedule change is therefore `20:27:44.109 UTC`
(`0x1187=[65535,65436,0,100,0,400]`), matching the operator context. Auxiliary
readback transitions confirm the same schedule/mode states ~2 s after each
command; no mode change occurred after `20:03:03.835 UTC`. The 19:59:59–20:03:03
mode-0/4/3 and Peak-Shaving threshold sequence ended with a fresh mode-3 entry
and schedule `0/0/0` at 20:03:34; the system then stayed low-branch for
17.5 min until the 20:27:13 trigger.

### 4.2 Earlier 2026-12-23 context (15:00–19:45 UTC)

- **External DC/PV input reported history (from preserved context bundle):**
  PV1 reported nonzero from `15:05:25.720 UTC` (190 W; voltage 342.2 V), mean
  `191.54 W` over 8,975 cycles for a reported `416.28 Wh` over the 2 h 10 m
  24 s interval, then **zero from `17:15:49.843 UTC`**; PV1 voltage stayed
  nonzero until `17:16:50.843 UTC` and then read 0 V. The operator has now
  confirmed the temporary 200 W external DC supply was physically
  disconnected for the capacitor-only experiments, including the 20:31 UTC
  observation; the earlier 15:05–17:15 UTC DC-supported windows are preserved
  as separate historical evidence. The reported zero from 17:15:49–17:16:50
  UTC is consistent with removal before those zero-PV/capacitor-only tests,
  but the exact physical disconnection instant is not inferred beyond the
  reported transition and operator confirmation. The 20:31 register-reported
  zero and the operator-confirmed physical disconnection remain distinct
  evidence records.
- **Mode-3 zero-PV tracking/low tests after PV1 fell to zero:** actual
  auxiliary mode readback switched to 3 at `17:16:01 UTC` (not present as a
  local audit mode command; panel/device or another actor; actual readback
  preserved). At `17:17:36` mode 3 schedule `0/100/400` remained low
  (`9.76 W`); `0/150/400` at `17:18:10` stayed low (`10.0 W`); `0/250/400`
  at `17:18:23` triggered `234.3 W` transient; `0/100/400` at `17:18:37`
  tracked `100.9 W`; `0/50/400` at `17:19:34` tracked `50.0 W`. Mode 4/0/3
  transitions at 17:20–17:21 returned `0/50/400` to low branch (`12.8 W`).
  A later mode-3 sequence at 17:24:22 delivered `99.74 W` at `0/100/400`,
  `50.9 W` at `0/50/400`, `298.3 W` at `0/300/400`, `150.0 W` at
  `0/150/400`, and another mode-4/0/3 transition at 17:25:36–43 returned
  `0/150/400` to low branch (`12.6 W`). This independently reproduces both
  the state-dependent tracking and the mode-transition reset before the
  20:31 observation.
- **Idle period 17:26:53–19:45 and 20:03–20:27:** mode 3 schedule `0/0/0`
  with PV reported 0, battery ~`8–10 W` low branch, inverter ~`+5–10 W`,
  PCC ~`−57 W`, apparent ~`7.3–7.4 kVA` from PCC current ~11 A; earlier
  commands in the audit history included mode-4/Passive/feed-in/Q/PF/remote
  experiments at 15:42–17:26 (all preserved in context/audit history).

## 5. Phase 2 — why the operating point is not reproducible from the final settings alone

### 5.1 Identical `-100/100/400` Passive schedule history (zero PV)

All preserved intervals in mode 3 with the exact schedule
`Gdes=-100 W, Blo=100 W, Bup=400 W` across 2026-12-22 latest-manual bundles
plus the 2026-12-23 observation (5 s guard after the write; PV reported 0);
classifications: tracked `≥80 W`, low branch `≤40 W`.

| Start UTC | Preceding `Blo>=240 W` trigger since mode-3 entry | bat W | inv W | PCC raw W | `0x04AF` W | Outcome |
|---|---:|---:|---:|---:|---:|---|
| Dec22 14:55:31 | 350 W @14:48:01 (7.5 min earlier) | +100.0 | −82.57 | −153.24 | 70.76 | tracked |
| Dec22 15:09:48 | 304 W @15:09:26 | +100.0 | −85.33 | −154.44 | 70.44 | tracked |
| Dec22 15:31:35 | 350 W @15:31:23 | +100.0 | −83.66 | −155.91 | 72.01 | tracked |
| Dec22 15:58:23 | 350 W @15:58:12 | +100.0 | −79.61 | −150.39 | 70.78 | tracked |
| Dec22 16:06:36 | 350 W @16:06:23 | +100.0 | −79.33 | −150.44 | 70.00 | tracked |
| Dec22 16:24:49 | 350 W @16:24:35 | +100.0 | −74.62 | −150.06 | 75.43 | tracked |
| **Dec22 16:35:26** | **none** (mode-3 entry @16:34:38; Gdes 0→−100 only) | **+20.0** | 0.00 | −60.00 | 60.00 | **low branch** |
| Dec22 16:37:37 | 300 W @16:37:22 | +100.0 | −76.36 | −151.82 | 75.45 | tracked |
| **Dec22 17:00:32** | **none** (mode-3 entry @16:59:52; Gdes 0→−100 only) | **+22.18** | +2.97 | −58.81 | 61.88 | **low branch** |
| Dec22 17:02:17 | 250 W @17:02:07 | +100.0 | −80.75 | −154.95 | 74.01 | tracked |
| Dec22 17:21:39 | 350 W @17:20:57 | +100.0 | −81.05 | −156.32 | 75.79 | tracked |
| Dec22 17:30:58 | 350 W @17:30:47 | +100.0 | −81.50 | −154.50 | 74.00 | tracked |
| Dec22 17:58:40 | 350 W @17:58:30 | +100.0 | −75.24 | −152.22 | 76.73 | tracked |
| **Dec22 18:12:40** | **none** (mode-3 entry @18:09:41; Blo 50/100 and Gdes −50 only) | **+18.65** | +5.68 | −59.46 | 65.14 | **low branch** |
| Dec22 18:14:44 | 300 W @18:14:35 | +100.0 | −78.89 | −152.78 | 72.78 | tracked |
| **Dec23 20:27:44** | **250 W @20:27:13** (after low-branch 20:21–20:27) | **+100.0** | −86.60 | −159.99 | 73.41 | **tracked (observation)** |

Summary: 16 intervals total = 13 tracked + 3 low; all 13 tracked intervals
had a high-`Blo` trigger since the current mode-3 entry, all 3 low intervals
had none. All 3 low-branch intervals had `Gdes −100` already/just set with
`Blo=100` and showed `+18.65…+22.18 W`, inverter near zero/positive, PCC only
~`−59…−60 W`; the tracked intervals had battery equal to Blo and PCC import
about `−150…−160 W`. This is direct measured evidence that the final
register settings are not sufficient and that preceding trigger history /
hidden channel state determines the outcome.

### 5.2 Other preserved successful and unsuccessful charging situations

The 2026-12-23 16:35–16:45 and 16:49–16:56 UTC rows below are the earlier
**historical DC-supported** bundles (reported PV1 ~188–193 W), preserved
separately; they are not the current 20:31 baseline. The current baseline is
operator-confirmed external DC supply physically disconnected, zero PV input,
delta capacitors connected to AC LOAD, normal grid-connected operation.

| Reference window | Mode / schedule | DC/PV context | bat W | inv W | PCC raw W | `0x04AF` W | Calc. S VA | Residual W |
|---|---|---|---:|---:|---:|---:|---:|---:|
| Dec19 S1 08:52 | 3; 0/50/400 | zero PV; pre-trigger | +10.81 | +7.45 | −55.16 | 62.53 | 5185 | +18.27 |
| Dec19 S2 09:02 | 3; 0/100/400 | zero PV; pre-trigger | +10.97 | +9.37 | −54.50 | 63.95 | 5099 | +20.34 |
| Dec19 L12 10:14 | 3; 0/50/400 | zero PV; post-trigger | +50.02 | −34.96 | −106.86 | 71.88 | 5244 | +15.07 |
| Dec19 15:00 | 3; 0/100/400 | PV1 ~181 W reported | +100.00 | +70.12 | −0.06 | 70.18 | 5172 | −10.83 |
| Dec21 Labor 20:22 | 3; 0/50/400 | zero PV; Labor | +44.33 | −34.58 | −12.03 | 0.00 | 4731 | +9.74 |
| Dec22 original 14:55 | 3; −100/100/400 | zero PV; post-350 | +100.00 | −82.58 | −153.25 | 70.76 | 5311 | +17.43 |
| Dec22 preset 15:31 | 3; −100/100/400 | zero PV; post-350 | +100.00 | −83.62 | −155.89 | 72.02 | 5250 | +16.38 |
| Dec22 supplement 15:09 | 3; −100/100/400 | zero PV; post-338/304 | +100.00 | −85.45 | −154.55 | 69.55 | 5268 | +14.55 |
| Dec23 16:35 DC | 3; 0/200/400 | PV1 ~188 W reported | +200.00 | −17.01 | −91.73 | 74.69 | 7237 | −4.83 |
| Dec23 16:49 DC Self-use | 0; 0/0/0 | PV1 ~193 W reported | +90.29 | +75.61 | +1.61 | 77.69 | 7327 | −26.88 |
| Dec23 17:18 low | 3; 0/100/400 | zero PV; no trigger | +9.76 | +9.51 | −55.37 | 64.39 | 7374 | +19.27 |
| Dec23 17:18 trigger | 3; 0/250/400 | zero PV; trigger transient | +234.29 | −188.57 | −287.14 | 63.57 | 7389 | +45.71 |
| Dec23 17:18 track | 3; 0/100/400 | zero PV; post-trigger | +100.88 | −84.26 | −156.76 | 76.91 | 7396 | +16.62 |
| Dec23 17:19 track | 3; 0/50/400 | zero PV; post-trigger | +50.00 | −33.45 | −107.36 | 74.94 | 7380 | +16.55 |
| Dec23 17:21 low | 3; 0/50/400 | zero PV; after mode4/3 | +12.83 | +9.33 | −58.67 | 68.00 | 7327 | +22.17 |
| Dec23 17:24 track | 3; 0/100/400 | zero PV; mode 3 | +99.74 | −76.15 | −153.59 | 73.59 | 7379 | +23.59 |
| Dec23 17:25 low | 3; 0/150/400 | zero PV; after mode0/4/3 | +12.61 | +5.65 | −58.04 | 61.09 | 7385 | +18.26 |
| **Dec23 20:28** | **3; −100/100/400** | **PV reported 0; post-250** | **+100.00** | **−86.60** | **−159.99** | **73.41** | **7343** | **+13.40** |

Dec23 context `0/100/400` at 17:18–17:24 tracked `99.7–100.9 W` with
inverter `−76…−84 W` and PCC `−154…−157 W`; today’s state is the same
reported electrical regime within small load/voltage/quantisation shifts
(the larger ~`7.34 kVA` PCC apparent vs Dec22 ~`5.25 kVA` reflects higher
reactive current, not higher battery charging). Dec23 16:35 shows the
external DC input raising PV1 to ~188 W and battery to +200 W with
inverter only −17 W; after PV input dropped to zero at 17:16, zero-PV
charging again required `~−150 W` PCC import and inverter draw.

### 5.3 Systematic Phase-2 checklist

1. **Exact sequence/timing:** today’s decisive sequence is
   `20:22:04 Blo100/Gdes0` (low +12 W) → `20:22:19 Gdes−50` (low +4 W) →
   `20:26:28 Gdes+50` (low +7.6 W) → `20:27:13 Blo250/Gdes−100` (trigger
   transient mean +218 W over 12 s) → `20:27:25 Blo160` (mean +165 W over
   18 s) → `20:27:44 Blo100` (+100 W stable). Earlier same-day evidence
   showed `Blo=169` non-triggering at 19:57:55 and `Blo=256` triggering at
   19:58:13; a prior mode-0/4/3 reset sequence at 20:00–20:03 preceded the
   low branch. Settling/shift from command to reported target is ~2–5 s.
2. **Activation history/hysteresis/converter states:** measured
   state-dependent latch/tracking; trigger observed at `Blo` 240–350 W across
   preserved history (today 250, 256; Dec22 250, 300, 304, 338, 350; Dec19
   320, 330, 350), non-triggering up to 169–209 W in preserved windows.
   Once triggered, Blo steps track 1:1 down to 50 W; mode change or
   `0/0/0` reset clears it. Underlying converter channel state is hidden
   (static analysis in the linked channel-state report: candidate
   `bit7/F15E/F146` alternative helper path or downstream channel-state/EF00
   cap; no Modbus register exposes it).
3. **Previous Blo/Bup/Gdes values and dwell:** low-branch dwells: `Blo=100`
   for 248.8 s at Gdes −50 gave +4.4 W; `Blo=100` at Gdes +50 for 45 s gave
   +7.6 W; `Blo=100/Gdes0` for 15.6 s gave +12.1 W. After trigger,
   `Blo=250→160→100` dwells of ~12/18/27 s (until observation settled) held
   tracking. Dec22 low-branch intervals `17:00:32` 80.5 s and `18:12:40`
   32.9 s stayed low despite >30 s; `16:35:26` observed only 14 s before
   next command but still low. Dwell time alone does not explain
   low-vs-tracked; trigger presence does for all 16 intervals.
4. **Previous operating modes/time since entry:** low branch occurred after
   fresh mode-3 entries without high-Blo trigger; tracked states followed
   high-Blo in the same continuous mode-3 segment (up to 7.5 min after the
   trigger at Dec22 14:55). Mode-4/0/3 and schedule reset returned tracked
   states to low branch (Dec23 17:20–17:21, 17:25:36–43). Mode 3 entry time
   alone is not sufficient; high-Blo history is the distinguishing event.
5. **Capacitive current, reactive power and phase imbalance:** Emonio
   overlap Q `−8490.8 var` (~`−2.8 kvar` per phase), currents `12.68/12.54/
   12.47 A`, PF `0.0022`; SOFAR estimated S `7349 VA` at `10.97/10.86/
   10.83 A`, reported Q raw zero. Per-phase PCC active is
   `−59.6/−53.1/−46.2 W`; inverter active is `−13.1/−18.7/−44.1 W`
   (phase imbalance present but stable across the window). Large reactive
   current is present in both tracked and low-branch states (apparent S
   ~`7.3–7.4 kVA` in both), so it is not the cause of the battery-state
   difference, but it dominates the measurement-discrepancy sensitivity.
6. **DC-bus voltage and midpoint regulation:** DC bus `672.87 V`
   (range 668.3–676.7 V); nearest internal snapshot 20:19:25 has half-bus
   `337.0/337.0 V`, balance current `0 A`, LLC `0 V`, buck/boost current
   `0 A`. Dec19/Dec22 tracked states had 675–678 V; Labor reference 687–692 V;
   DC bus therefore does not distinguish tracked vs low branch within ARI.
7. **Battery voltage, SOC, temperature and current limits:** battery
   `399.60 V`, current `+0.260 A`, reported SOC 70 % (BMS SOC 81 %, BMS
   capacity 80 %, unverified scale), temp `7 °C`, SOH 100 %; dynamic charge
   limit `2.66 A`, configured 35 A; active current is far below limits and
   identical across nearby low/tracked intervals. No temperature/SOC/limit
   transition accompanies the 20:27:13 activation.
8. **Grid voltage, frequency and phase conditions:** `225.46/223.14/226.10 V`,
   `49.997 Hz` (range 49.95–50.03 Hz), stable across observation and
   preceding low-branch interval; no grid event or fault occurred at the
   trigger. Emonio frequency ~49.97 Hz; voltage ratio to SOFAR ~1.001.
9. **Actual DC input history:** reported PV1/PV2 are *exactly zero* throughout
   19:45–20:38; preserving context shows reported PV1 was ~190 W from
   15:05:25 to 17:15:49, then zero (voltage zero from 17:16:50). The operator
   confirmed the temporary 200 W external DC supply was physically
   disconnected for the capacitor-only experiments, including the 20:31
   observation. There is therefore no unmeasured external DC source term at
   20:31; the energy source for reported battery charging is AC grid through
   inverter draw (~87 W) plus the unresolved residual (measurement/reporting/
   DC-bus balance), not the former DC supply. The historical DC-supported
   windows remain separate evidence.
10. **Internal firmware states capable of retaining conditions:** static
    firmware analysis already identified unexposed DS helper/factor/channel
    state (`3C5@22 bit7`, `F15E`, `F146/F14E`, `F154/F45A`, channel states
    3/4, EF00) capable of latching a low bound independent of the final
    schedule; `0x04AF` itself is derived reporting only and has no control
    consumer. Runtime values are not in Modbus telemetry; the measured
    observable proxy is the battery/PCC response to Blo (tracking slope ~1
    vs low `~5–28 W`). No unique internal state name is claimed.

### 5.4 Ranked causal hypotheses

1. **H1 — history-dependent converter/channel state latch (supported,
   high confidence for why battery is +100 W vs low branch).** The high-`Blo`
   trigger activates a persistent tracking state; identical `-100/100/400`
   commands produce `+100 W` only after it and `+18–22 W` without it
   (13/13 vs 0/3 preserved; Dec23 context repeats). Exact internal register
   identity remains unproven (probable inference from measured + static
   evidence).
2. **H2 — mode/schedule reset clears the latch (supported, high confidence
   for loss).** Mode 4/0 transitions and `0/0/0` restore precede low-branch
   returns in Dec22/Dec23 data; this explains why attempts from a restored
   clean configuration produce only the ~10 W floor.
3. **H3 — low-PF phase-angle / CT scaling / boundary measurement effect
   (supported, high confidence for the Emonio–SOFAR 151 W active discrepancy).**
   At `Q ≈ −8.5…−8.7 kvar`, `1°` corresponds to `~148–152 W`; observed
   equivalent angles are `0.95–1.00°` total and `0.65–1.24°` per phase;
   Emonio current/S scale is uniformly `1.15×`; earlier Dec14 overlap showed
   the same scale class (~`1.2×`, ~`1°`). Cannot assign whether SOFAR PCC or
   Emonio CT/chain carries the phase/scale error without synchronized
   calibrated metering; the upstream transformer-fed boundary could also
   contribute, but explaining a 139 W lower Emonio reading solely by that
   branch would require it to export ~139 W under the preserved sign
   convention, which is not established and is unlikely for an off/disconnected
   supply.
4. **H4 — external DC supply physical state: closed/eliminated for the
   20:31 observation by operator confirmation.** The temporary 200 W supply
   was physically disconnected for the capacitor-only experiments, including
   20:31 UTC. It is not an unmeasured energy source explaining the residual
   or the battery/PCC state; it also does not explain the history-dependent
   battery/Blo tracking. Earlier 15:05–17:15 UTC DC-supported experiments are
   separate historical evidence and must not be assumed connected in future
   investigations. Any residual AC boundary contribution from an upstream
   branch still requires metering, but no DC input term exists at 20:31.
5. **H5 — battery/grid/DC-bus/SOC/temperature/limits (not discriminating).**
   These values are stable or unchanged across the 20:27:13 state change
   and across low/tracked Dec22 intervals; they do not separate outcomes.
6. **H6 — unobserved firmware timing/flags (unproven).** Pass-rate timing,
   hidden channel counters/thresholds and possible residual path differences
   could affect settling/retention; no runtime access, no unique attribution.

## 6. Phase 3 — Emonio P3 versus SOFAR measurement discrepancy

### 6.1 Operator snapshot at ~20:31 UTC (external evidence, no raw file at 20:31)

| Quantity | Emonio P3 (operator) | SOFAR / comparison | Derived check |
|---|---:|---|---|
| Total active | `+18.8642 W` (import convention) | PCC raw `−170 W` → import `170 W` | magnitude difference `151.1358 W` |
| Total reactive | `−8701.7881 var` | SOFAR reported Q raw `0`/unsupported; est. `~7.34 kvar` from V×I | `atan(151.1358/8701.7881)=0.995°` |
| Apparent / PF | `8701.8438 VA` / `0.0022` | SOFAR reported S raw `0`; est. ~7.3–7.4 kVA | `18.8642/8701.8438=0.002168`; `asin`/PF angle ~`89.876°` |
| Phase active / current | L1 `+10.7795 W / 12.9875 A`; L2 `−5.3898 W / 12.8081 A`; L3 `+13.4744 W / 12.8741 A` | PCC currents ~`10.97/10.83/10.85 A` in telemetry near 20:31 | per-phase current ratio ~`1.18–1.20` at snapshot; ~`1.15` over recording overlap |
| Device state | Passive 3; Gdes −100, Blo +100, Bup +400; battery +100 W; inverter AC −90 W; reported DC input 0 W | matches preserved telemetry/readbacks; operator confirmed external DC supply physically disconnected | register-reported zero and operator-confirmed physical disconnection kept as separate evidence |

### 6.2 Preserved Emonio recording (20:33:08–20:39:42 UTC) and overlap

All 80 records `VALID`; recording session started `20:33:06.810 UTC`.
Full snapshot means: P `+19.69 W` (7.17…35.04), Q `−8475.91 var`
(−8737.10…−8324.69), S `8476.01 VA`, PF `0.0023`. Over the common interval
with SOFAR (`20:33:08.113–20:38:16.703 UTC`, 62 Emonio records vs 408 SOFAR
cycles):

| Phase | Emonio P / Q / S / I / V | SOFAR PCC raw P / import / I | ΔP (Emonio − SOFAR import) | Equivalent angle @ Emonio Q | Current ratio Emonio/SOFAR |
|---|---|---:|---:|---:|---:|
| L1/A | `+11.86 W` / `−2868.5 var` / `2868.6 VA` / `12.682 A` / `226.19 V` | `−59.63 W` / `59.63 W` / `10.971 A` | `−47.78 W` | `−0.954°` | `1.156` |
| L2/B | `−7.53 W` / `−2804.7 var` / `2804.7 VA` / `12.537 A` / `223.71 V` | `−53.11 W` / `53.11 W` / `10.857 A` | `−60.64 W` | `−1.239°` | `1.155` |
| L3/C | `+14.22 W` / `−2817.6 var` / `2817.6 VA` / `12.468 A` / `225.98 V` | `−46.20 W` / `46.20 W` / `10.833 A` | `−31.98 W` | `−0.650°` | `1.151` |
| Total | `+18.55 W` / `−8490.76 var` / `8490.85 VA` / PF `0.0022` | `−158.95 W` / `158.95 W`; est. S `7349.34 VA`, est. Q `7347.6 var` | `−140.40 W` | **`−0.947°`** | S ratio `1.155` |

Observations:

- **Phase-angle sensitivity is dominant at PF≈0:** `151 W` at `8.70 kvar`
  is a ~`1.0°` rotation; `140 W` at `8.49 kvar` is ~`0.95°`. The earlier
  preserved 2026-12-14 Emonio recording (Q `−6244.5 var`, S `6251.1 VA`,
  currents 8.66/8.98/10.27 A, S ratio ~1.21 vs SOFAR estimate, active
  difference ~`88–117 W` depending on sign treatment) is in the same
  low-PF/phase-angle regime. Tiny CT phase/burden errors, meter phase
  calibration, sampling phase or measurement-boundary vector differences are
  quantitatively sufficient; no correction is applied.
- **Scale/current magnitude differs uniformly by ~15–19%:** Emonio current
  ratio ~`1.15` over the overlap and ~`1.18–1.20` at the operator snapshot;
  Emonio S/SOFAR estimate ratio `1.155`; voltages agree within `0.16 %`
  (`1.0006–1.0016`). This is a uniform scale/boundary effect, not a phase
  label swap (phase P patterns also differ strongly by phase, as expected at
  low PF).
- **Delta-capacitor scale check:** both installations have permanently
  connected three 50 µF delta capacitors on LOAD (installation drawing,
  2026-12-19/21 topology reconciliation). At Emonio mean phase voltage
  `225.29 V` (~`390.22 V` line-line), ideal 3×50 µF delta at 50 Hz is
  `−7175.5 var`; Emonio reads `−8490.8 var`, implying ~`59.2 µF` effective
  including any additional reactive path/harmonic/tolerance. This confirms
  the large capacitive reactive-current origin; it cannot supply net real
  energy.
- **Boundary/processing:** Emonio P3 is upstream of both the experimental
  transformer-fed DC branch and the CHINT DTSU666/inverter GRID branch;
  SOFAR PCC is an inverter-reported processed quantity (Q/S/PF unsupported
  raw zero; configured CT ratio 40 is not physical calibration proof). The
  operator confirmed the external DC supply was physically disconnected for
  this capacitor-only observation, so no external DC delivered power enters
  the Emonio sum. Any remaining AC boundary/transformer-path reactive or
  standby contribution is not independently measured; explaining Emonio
  being ~140 W lower solely by that branch would require ~`−140 W` export
  from it under preserved signs, which is not established and is inconsistent
  with an unpowered DC supply. A native receive-only CHINT capture and
  synchronized independent meter are required to assign the residual between
  meters/CTs/AC boundaries.
- **Harmonics/sampling/filtering/firmware:** not separable from the preserved
  register/CSV data; SOFAR active is 10 W quantised (one step ~6% of 160 W,
  too small alone for 140–151 W), sequential block timing (~0.1–0.4 s) and
  Emonio 2 s acquisition/5 s recording averages over stable minutes cannot
  produce a systematic 140 W shift, and firmware reporting processing may
  contribute to the low-PF PCC chain but cannot be quantified without
  calibrated reference. These remain lower-priority unresolved factors; the
  dominant quantitative scale is phase angle × reactive current plus uniform
  current/S scale.

### 6.3 Follow-up Emonio drift without any SOFAR/register change (20:38–20:53)

The follow-up Emonio snapshot (241 `VALID` records through `20:53:08.150 UTC`)
shows active power drifting from the 19–20 W regime to about 50–75 W from
`20:50:22 UTC` onward (mean over 20:45–20:50 roughly 20–30 W; 20:50:38–20:53:08
mostly 50–75 W, L1 active 35–53 W), with one isolated `VALID` sample at
`20:50:18.058 UTC` reading `T_p=482.66 W`, `A_p=471.89 W`, `A_irms=11.76 A`,
`T_q=-8141.44 var`. Over the same period SOFAR PCC raw stayed ~`−160 W`,
inverter ~`−88 W`, battery exactly `+100 W`, PV 0, no commands and no mode/
schedule change. No load/capacitor switching was recorded. This means the
Emonio-indicated active value can change by ~40–55 W (or spike) at low PF
without any corresponding inverter/register transition; it is additional
evidence that the near-zero displayed active value is measurement-sensitive
and cannot be used as the sole control/energy-gain indicator. The unusual
sample is preserved raw, not removed or corrected; its cause (sampling/
processing transient, CT/phase noise or another unmeasured path) is
unresolved.

## 7. Phase 4 — reproducibility, maintenance and energy accounting

### 7.1 Favourable versus unfavourable observable comparison

| Observable | Favourable/tracked (`+100 W` battery) | Unfavourable/low branch | Discriminates? |
|---|---|---|---|
| Final Passive schedule `-100/100/400` | Present | Present (identical) | **No** |
| Mode 3 | Present | Present | **No** |
| Preceding high-`Blo` trigger since mode-3 entry | Present in 13/13 tracked | Absent in 3/3 low | **Yes (history proxy)** |
| Battery response to Blo step | Tracks Blo ~1:1; Blo100 → +100 W | Pinned ~+4…+22 W independent/near-insensitive to Blo100 | **Yes (observable proxy)** |
| Inverter AC at Blo100 | ~`−75…−90 W` | ~`−1…+10 W` | Yes (coupled) |
| PCC raw at Blo100 | ~`−150…−160 W` | ~`−55…−60 W` | Yes (coupled) |
| PCC current / calculated S | ~`7.6–11.0 A` / `5.25–7.4 kVA` (load/voltage/reactive path dependent) | ~`7.3–11.0 A` / similar range | **No** (reactive regime present in both) |
| PV reported / external DC supply | 0 W; operator-confirmed physically disconnected (register zero separate) | 0 W; same confirmed baseline | No (no DC source term; not assumed connected) |
| DC bus | ~675–678 V today; ~672–674 V Dec23 zero-PV | ~674–676 V | No |
| Battery V / current / SOC / temp / limits | ~400 V / 0.26 A / 70 % / 7 °C / 2.66 A limit | same during low branch | No |
| Grid V / frequency | 225/223/226 V, 50.00 Hz | same | No |
| Faults / BMS alarms | zero / [4096,0] | same | No |
| Emonio indicated active | ~`+19 W` at Q ~−8.5 kvar | not synchronized in low branch | Measurement artifact/metric; not a control discriminator without calibration |

### 7.2 Proposed reproducible activation/maintenance procedure (evidence-based; not executed here)

This is a proposed procedure for a separately authorized supervised test, not
an instruction to modify the active session. It uses only existing Passive
mode/schedule controls with owner authorization, readback verification and
restoration:

1. **Preconditions/record:** record the operator-confirmed physical DC
   supply state and all AC/DC metering boundaries. The current ARI
   experimental baseline is: external DC supply physically disconnected; zero
   PV input; delta capacitors connected to AC LOAD; normal grid-connected
   operation. Do not assume the former 200 W supply is connected or reconnect
   it without separate explicit authorization. Preserve fresh mode `3`,
   current schedule, battery SOC/temp/current limits, faults/BMS alarms, DC
   bus and grid conditions. Verify no active fault/protection blocker. Record
   a baseline settled window; confirm whether battery is low branch or already
   tracking.
2. **Reset only if necessary (known baseline):** if starting from an
   unknown/old latch, restore mode 0 + schedule `0/0/0`, verify readback, then
   enter mode 3 and observe low branch ~5–12 W. This makes the starting state
   explicit (mode-0/0/0 reset is preserved as the observed latch-reset
   boundary; you may also test the current state first without reset).
3. **Activation:** in mode 3 with PV zero and operator-confirmed physical
   DC-disconnection baseline recorded, apply one
   supervisor-authorized high-`Blo` request known to trigger in preserved
   evidence (observed triggers 250–350 W; **lowest observed trigger 250 W**
   today/Dec22; non-triggering observed up to 209 W in prior windows, 169 W
   today) with `Bup=400 W` and fixed `Gdes` (e.g. `-100 W` as in the observed
   state). Verify readback. Wait for tracked battery response (~1:1 to Blo;
   today ~5 s settling) and verify independent DC/AC balance; do not proceed
   on SOFAR-reported battery alone if independent metering is required.
4. **Set target:** reduce `Blo` to `100 W` while keeping mode 3 and a fixed
   valid `Bup=400 W` (Gdes `-100 W` or as reviewed); verify readback and wait
   for settled tracking (today command 20:27:25→20:27:44→stable within ~2–5 s;
   hold ≥5–10 min for independent steady-state comparison). Keep the
   scheduled state stable; do not change mode or write `0/0/0` while
   maintaining.
5. **Maintenance/monitoring:** track battery vs Blo ratio, inverter AC/PCC,
   DC/AC energy balance, independent meter, battery SOC/temp/current limits,
   BMS/faults. Maintain mode 3 and schedule; avoid unnecessary mode changes.
   If battery falls to low branch (~5–22 W despite Blo=100), re-verify
   schedule/mode and repeat the authorized high-`Blo` trigger sequence or
   reset/restart. Automatic control should adjust only within reviewed bounds
   and never rely on SOFAR `0x04AF` as a physical load meter.
6. **Restoration:** stop only by restoring the captured prior mode/schedule
   with verified readback; record the disappearance/reset event.

**Conditions observed to make the favourable state disappear or prevent it:**

- Fresh mode-3 entry without high-`Blo` trigger (Dec22 16:35:26, 17:00:32,
  18:12:40; Dec23 17:17/17:18 low first; 20:03–20:27 low).
- Mode transitions (mode 0, 4, 3 and return) and schedule reset `0/0/0`
  (Dec23 17:20–17:21, 17:25:36–43, and 19:59–20:03; session restoration).
- Attempting to reach the state by changing `Gdes` alone or setting
  `Blo=100`/`150` from low branch (today `Gdes −50/+50`; Dec22 low branch).
- **Apparent (not actual) loss of the favourable Emonio display:** active
  Emonio indication drifted from ~19–20 W to ~50–75 W around 20:50 UTC with
  no SOFAR/register change or command (one 482.66 W outlier); the SOFAR
  tracked `+100 W` state persisted unchanged. Do not classify this as an
  inverter state loss without independent metering.
- Not yet tested/unknown: power-cycle/firmware reboot, battery reaching
  SOC/temperature/current limits, BMS protection/alarm changes, DC-bus
  excursions, grid/frequency disturbance, changing AC load/capacitor state,
  retention beyond the ~26 min observed. Do not assume or change the external
  DC supply state (current baseline: physically disconnected); any future
  DC-supported experiment is separate historical/authorized work, not the
  assumed baseline.

### 7.3 Could automatic external regulation maintain this state?

Yes in principle for maintaining a **SOFAR-reported battery target**, but
only after independent verification and with explicit limits:

- A closed-loop external EMS could hold mode 3 and adjust `Blo` (within a
  reviewed safe envelope) based on independent calibrated DC battery power
  and AC/PCC measurements, using the observable tracking ratio and
  low-branch/reset detection. It must keep Gdes/Bup constraints, watch
  BMS/faults/temperature/SOC and never exceed authorized bounds.
- It **cannot** make a low-branch state track without the high-`Blo`
  activation sequence, cannot directly set hidden DS/channel flags, and
  should not treat Emonio active power at PF≈0 as the primary control error:
  a ~1° phase error at 8.5 kvar can move indicated active by ~150 W, so
  regulating Emonio P to zero would chase a measurement artifact and could
  increase real grid import. Use independent calibrated AC/DC metering and
  verify energy balance.
- No automation was implemented, enabled or tested by this investigation;
  the existing operator-controlled recovery/restoration mechanisms remain
  unchanged.

### 7.4 Actual energy accumulation and sources

Using reported powers over the settled observation window (`616.425 s`,
rectangular mean×span; raw rows/counts preserved; no missingness imputation):

| Term | Mean W | Energy Wh | Interpretation |
|---|---:|---:|---|
| Battery charge (reported) | +100.00 | **+17.12** | stored battery energy per reported register; V×I `+103.80 W` ≈ `+17.77 Wh`; not independent shunt |
| Inverter AC (negative = draw) | −86.60 | **−14.83** | AC power drawn by inverter from grid/PCC side |
| System load `0x04AF` (derived) | +73.41 | **+12.57** | reported load partition, not independent meter |
| PCC raw (negative = import) | −159.99 | **−27.39** | reported grid import; ≈ inverter draw + `0x04AF` |
| LOAD/EPS reported total | +237.30 | +40.63 | P2-derived reporting; differs from `0x04AF`, not independent load |
| PV1/PV2 reported | 0 / 0 | **0.00** | register zero; operator-confirmed external DC supply physically disconnected (no DC source term) |
| Residual `P_bat+P_inv−P_pv` | +13.40 | +2.29 | same sign/scale as historical zero-PV residual; unresolved measurement/reporting balance |

Over the Emonio/SOFAR overlap (`308.59 s`): Emonio active import `18.55 W`
→ `1.59 Wh`; SOFAR PCC import `158.95 W` → `13.63 Wh`; inverter AC draw
`7.45 Wh`; system load `6.18 Wh`; battery `8.57 Wh` (V×I ~`8.9 Wh`).

Conclusion: **no net energy gain is established or supported.** In the
SOFAR-reported balance, grid import (~160 W) supplies inverter AC draw
(~87 W) plus reported system load (~73 W); battery charging (~100 W)
exceeds inverter AC draw by ~13 W, the unresolved residual/measurement
offset seen historically. Emonio's ~19 W active indication cannot supply
even the inverter AC draw plus load, so it cannot be accepted as proof of
near-zero grid charging without calibrated synchronized metering; the
reactive capacitor bank cannot supply net real energy. The operator has
confirmed the temporary 200 W external DC supply was physically
disconnected for this observation, so there is no external DC source term
and the former supply cannot be invoked to explain the residual. The
actual energy source for battery charging in reported terms is AC mains via
inverter draw; the positive ~13.4 W residual remains measurement/reporting/
DC-bus balance uncertainty to be resolved by independent calibrated metering
(not an external DC supply and not net generation).

## 8. Next decisive experiment (proposal only; not executed)

**Primary decisive experiment — synchronized independent energy-balance and
phase-angle capture during the existing/stable operating point (read-only,
no writes, no state change by this investigation):**

1. Keep the operator-authorized Passive state unchanged (if still active) or
   capture during a future supervised `mode 3 / -100/100/400` tracked hold
   after verified high-`Blo` activation; hold ≥5–10 min settled.
2. Simultaneously record with documented clock offsets and preserved raw
   data: (a) independent calibrated 3-phase AC meter at the CHINT/inverter
   GRID boundary; (b) Emonio P3 read-only Modbus/TCP recording with per-phase
   P/Q/S/V/I and native timestamps; (c) receive-only native CHINT DTSU666 raw
   registers (no second RS485 master/transmit); (d) calibrated DC battery
   shunt/clamp measuring battery V/I/P; (e) read-only verification of the
   operator-confirmed physical baseline (external DC supply disconnected,
   zero PV, delta capacitors on AC LOAD) and, if the upstream AC branch
   remains energized, measurement of its boundary/reactive/standby state
   without reconnecting the former DC supply; (f) preserved SOFAR Modbus
   cycles/raw words.
3. Compute matched window energy balance
   `P_AC_grid + P_DC_input_measured − P_battery_measured − P_load_measured`
   with uncertainties (current baseline: `P_DC_input_measured = 0` because
   the external supply is physically disconnected), per-phase
   active/reactive/phase-angle comparison, and CT ratio/orientation
   verification. Success criterion for the measurement question: quantify
   whether the ~140–151 W Emonio/SOFAR active difference is a ~1°
   phase/scale/processing discrepancy (and its sign/owner), or a real AC
   boundary/energy term; no zero-grid claim unless independently supported.
4. **Secondary controlled reproducibility test (only with separate owner
   authorization):** starting from verified mode 0/`0/0/0` reset, compare one
   supervised low branch (`mode 3`, `Gdes=-100`, `Blo=100`, `Bup=400`, no
   high-Blo trigger, hold ≥60 s) against one high-`Blo` trigger sequence
   (e.g. 250 or 300→150→100 W as reviewed) and restore exactly; compare
   battery response, settling, independent meter and disappearance events.
   This isolates path-history factor from grid/DC conditions. No write,
   mode change or DC-supply action was performed now.

## 9. Classification, artifacts and reproduction

- **Verified measured/audit:** two sealed private bundles (observation and
  context) SHA-256 verified; 33/33 observation-window physical commands
  acknowledged with immediate FC03 readback match; mode/schedule/fault/BMS/
  limits/internal readbacks preserved; 13/13 tracked vs 0/3 low-branch
  association across 16 preserved `-100/100/400` intervals; all comparison
  window means and energy integrals above.
- **Verified arithmetic:** equivalent phase angles `0.995°` (operator
  snapshot) and `0.947°` (recording overlap), per-phase `0.65–1.24°`, current
  and S ratios `~1.15–1.19`, delta-capacitor ideal/effective scale check,
  AC reporting partition and residual identities, rectangular energy
  integration over exact spans.
- **Verified static (cited prior work, not re-disassembled):** `0x04AF`
  formula/reporting-only role; DS helper/channel hidden-state paths; delta
  capacitor topology; `0x1110` mode 3 Passive bypasses the V120 Self-use
  conditional branch.
- **Operator-supplied external evidence:** the 20:31 Emonio P3 snapshot;
  no raw record at 20:31 exists, while the preserved recording from 20:33:06
  independently confirms the same regime.
- **Operator-confirmed physical baseline (separate from register telemetry):**
  temporary 200 W external DC supply physically disconnected for the
  capacitor-only experiments including 20:31 UTC; zero PV input; delta
  capacitors connected to AC LOAD; normal grid-connected operation. Earlier
  DC-supported 2026-12-23 windows remain separate historical evidence.
- **Unproven/unresolved:** assignment of phase-angle/CT scale error between
  Emonio/SOFAR/CHINT/upstream AC boundary; harmonics/waveform contribution;
  exact hidden DS flag/channel identity; long-duration retention and failure
  conditions; independent calibrated DC battery/AC grid energy balance (not
  yet captured). No measurement was arbitrarily corrected.

Reusable analyzer/test (read-only; synthetic test uses no private data):

```bash
python3 research/measurement/test_favourable_charging_20261223.py
python3 research/measurement/analyze_favourable_charging_20261223.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output/favourable-charging
```

The analyzer writes sanitized `summary.json`, `observation_timeline.csv`,
`identical_schedule_history.csv` and `comparison_windows.csv`; raw evidence
remains outside Git. The analyzer/tooling was produced before the operator
confirmation and its JSON retains the pre-confirmation field wording
`external_dc_supply_physical_state: requires operator confirmation` and a note
that reported zero is not proof of disconnection. This documentation-only
update leaves tooling code unchanged; the operator-confirmed physical
disconnection and current baseline above supersede that field.
