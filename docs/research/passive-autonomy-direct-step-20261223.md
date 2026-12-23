# Passive autonomy, direct-step evidence and persistent Self-use alternatives (2026-12-23)

Status: 2026-12-23, read-only research analysis on branch
`research/external-energy-management`. No physical inverter command, firmware
change, electrical modification, service restart or Emonio fetch was made.

This report incorporates the confirmed 2026-12-23 ~21:15 UTC reproduction
([separate case report](ari-passive-reproduction-restoration-20261223.md))
and extends the autonomous-operation question from the earlier
[favourable operating-point report](favourable-charging-operating-point-20261223.md).
Reusable offline analyzer/test:
`research/measurement/analyze_ari_reproduction_20261223.py` /
`test_ari_reproduction_20261223.py`.

**Evidence classes.** *Verified audit/telemetry:* exact preserved commands,
readbacks, timestamps and telemetry in the named private bundles. *Static
firmware (cited):* existing disassembly results in the linked reports.
*Inference* and *unresolved* are labelled explicitly.

## 1. Latest confirmed reproduction facts

From the preserved bundle
`.private-evidence/observation-20261223T2115Z-ari-reproduction` and follow-up
`.private-evidence/observation-20261223T2115Z-ari-reproduction-followup-20261223T212307Z`:

1. **Passive mode remained active across software sessions.** Old session
   `4b4960c1…` ended after restoring only `0x1187/6 = 0/0/0` at
   `21:13:54.709725 UTC`; mode readbacks stayed `[3]` throughout the restore,
   the gap and the new session `c45a1ec0…` (started `21:14:39.756966 UTC`).
   No mode command occurred after `20:03:03.834809 UTC`.
2. **Schedule `0/0/0` stopped battery charging for 67.6 seconds.** Battery
   power was first observed `0.0 W` at `21:13:57.059723 UTC` (+2.350 s after
   restore readback; one earlier sample at +0.463 s still showed old +100 W)
   and remained exactly `0.0 W` in all 76 samples through
   `21:15:04.645108 UTC` (span 67.585 s).
3. **Direct restoration of `−100/100/400` resumed 100 W charging within
   2.416 seconds.** New session applied raw `[65535,65436,0,100,0,400]`
   (`Gdes=−100 W, Blo=100 W, Bup=400 W`) at readback
   `21:15:05.375970 UTC`; the first subsequent sample (+0.432 s) was `0 W`;
   the first `+100.0 W` sample was `21:15:07.791942 UTC` (+2.416 s). All
   160 settled samples `21:15:15–21:17:15 UTC` and 456 follow-up samples
   through `21:23:04.376 UTC` were `+100.0 W`.
4. **No additional high-`Blo` activation occurred.** The new session had
   exactly one physical command (the direct schedule write); the last
   high-`Blo` command was `Blo=250 W` at `20:27:13.580223 UTC`, 47 min
   51.8 s earlier in the same continuous mode-3 entry.

> **Update from the ~21:48 UTC reproduction:** see
> [ARI Passive charging reproduction at ~21:48 UTC](ari-passive-reproduction-2148-20261223.md).
> After an intermediate session `0/100/400` and a second restore, the active
> 120-minute session directly applied `0/100/300` with no new high-`Blo` and
> resumed `+100 W` within 2.452 s; all 302 settled samples through
> `21:52:15.715 UTC` stayed `+100 W`. This confirms tracking survival across
> another session transition/restore and shows that `Bup` 400→300 and `Gdes`
> −100→0 did not change the `Blo=100` battery plateau. Historical fresh
> mode-3 direct low-branch cases show the direct schedule step alone is not
> generally sufficient; persistent activation/history is further favoured,
> while the internal latch/state variable remains unproven.

## 2. Historical review of direct simultaneous `0/0/0 → −100/100/400`

### 2.1 Scope and method

The full read-only preserved control-audit snapshot
(`control-audit.sqlite`, included in the reproduction follow-up bundle) was
scanned offline for all `inverter_home` physical commands from
`2026-12-17T08:46:24.778115 UTC` to `2026-12-23T21:15:05.376713 UTC`
(779 commands). Mode changes were replayed from the initial Self-use mode 0;
a high-`Blo` event was counted only when `blo_w >= 240 W` while mode 3 was
active since the most recent transition into mode 3. The target schedule was
the exact tuple `(−100, 100, 400)` and “direct simultaneous” required the
preceding schedule state to be exactly `(0, 0, 0)` before that single FC16
write.

### 2.2 Results

| Classification | Count | Details |
|---|---:|---|
| All transitions to exact `(−100/100/400)` | 17 | Includes 16 historical transitions from 2026-12-22/23 and the new reproduction |
| Direct `0/0/0 → −100/100/400` transitions | **1** | Only the `21:15:05.376713 UTC` reproduction write |
| Direct transitions with **no** prior high-`Blo` since entering Passive | **0** | The sole direct transition followed `Blo=250 W` at `20:27:13.581107 UTC` in the same mode-3 entry (`20:03:03.835310 UTC`) |
| Target transitions without prior high-`Blo` since entering Passive | 3 | All were incremental from non-zero schedules: `16:35:26` and `17:00:32` from `0/100/400`; `18:12:40` from `−50/100/400`; all known low-branch intervals (`+18.65…22.18 W`) |

The three historical low-branch transitions changed `Gdes` while `Blo=100`
was already present and started from a non-zero schedule; they are not direct
simultaneous `0/0/0 → −100/100/400` tests. There is also no preserved direct
`0/0/0 → −100/100/400` transition immediately after a fresh mode transition
into Passive without any high-`Blo` command.

### 2.3 Can existing evidence distinguish persistent internal activation from direct schedule activation?

**No.** The evidence supports both hypotheses and does not separate them:

- **Persistent internal activation:** the reproduction had a prior high-`Blo`
  (`250 W`) in the same continuous mode-3 entry 47.9 min before the direct
  re-apply, including 70.7 s of zero schedule and a software-session boundary;
  immediate +100 W tracking is consistent with a latch/state persisting for at
  least that interval. No short (<48 min) decay was observed, but the exact
  lifetime, mode-transition reset rule and internal variable remain unproven.
- **Direct schedule activation:** the only direct simultaneous
  `0/0/0 → −100/100/400` write itself produced +100 W; no preserved case with
  this exact direct step without a preceding high-`Blo` exists to rule it out
  as the activating condition. The earlier zero-PV low-branch cases do not
  isolate the direct step because they entered from `0/100/400` or
  `−50/100/400`.
- **Discriminating evidence still missing:** a supervised, separately
  authorized fresh mode-3 entry after a mode transition, followed by direct
  `0/0/0 → −100/100/400` with no prior high-`Blo` in that Passive entry,
  compared with the same direct step after a high-`Blo` trigger; optionally
  repeat after a longer zero-schedule dwell. No such command was sent in this
  investigation.

## 3. Autonomous operation without continuous Viewer communication

### 3.1 What is verified

- Mode 3 Passive remained active across the software session boundary and the
  schedule-only restoration interval; the old software session ending did not
  itself switch the inverter out of Passive. The new write took effect within
  ~2.4 s without a browser reconnect sequence or a new high-`Blo`.
- The schedule values `Gdes/Blo/Bup` are held in inverter/driver RAM and the
  mode watchdog timeout is stored as `0 s` with action `0` (disabled), so
  there is no automatic timeout fallback or mode change while the inverter is
  running. `0/0/0` did drive battery power to `0 W` and `−100/100/400` drove it
  back to `+100 W`; this is direct firmware control, not a Viewer-side display.
- The Viewer's continuous acquisition hold is read-only observation and does
  not itself produce the battery schedule; however it was active during the
  preserved operator sessions, and no long-duration service-stopped or
  inverter-power-cycle test has been performed.

### 3.2 What is not yet established / persistent-storage gaps

- Static firmware analysis reports Passive mode selection and timeout/action
  are persisted in NVM (`mode 0xB04/0x2B04`, timeout `0xB64/0x2B64`), while
  the `0x1187` `Gdes/Blo/Bup` schedule is **RAM-only** (no NVM write in the
  reviewed handlers). Therefore after an inverter power cycle an operator
  cannot assume the `−100/100/400` schedule returns; the persisted mode alone
  is not a persistent charging target.
- Passive timeout/action `0/0` disables the firmware watchdog; no automatic
  fallback to Self-use is assumed. That is useful for uninterrupted local
  operation, but requires explicit supervision/restoration and independent
  electrical shutdown; persistence across service and browser closure must not
  be confused with persistence across inverter restart.
- This reproduction does **not** prove a Viewer-free autonomous deployment:
  the Viewer/backend was running and acquired telemetry; the browser/session
  state and physical inverter RAM state were not independently manipulated.
  A standalone controller or a firmware-persisted schedule has not been
  commissioned.

### 3.3 Persistent Self-use alternatives

- **Self-use mode 0:** its mode selector is persisted, but no writable
  battery/grid setpoint exists. Historical ARI zero-PV Self-use with delta
  capacitors discharged (mean about `−51.7 W` historical window), whereas
  Labor V112 phase-C Self-use charged `+77.7 W`. The V120 `0x15A2` branch only
  caps discharge-side `Blo`; it cannot force charging, is default-disabled by
  `0x4051=1`, and its threshold is an internal polled value rather than a
  user-configurable setting. It is not a persistent autonomous +100 W
  replacement.
- **Peak Shaving mode 4:** persistent NVM thresholds exist (`0x1130/4` at NVM
  `0xB30/0x2B30`), but retained physical mode-4 tests did not reproduce the
  favourable Passive +100 W plateau; ARI/Labor mode-4 behaviour at zero PV
  remained close to Self-use/low-power rather than the explicit Passive
  charging target. Threshold write/restoration remains separately gated.
- **Passive mode 3:** the only currently verified way to obtain the sustained
  `+100 W` reported charging point is the explicit Passive schedule
  `Gdes=−100, Blo=100, Bup=400` in mode 3. It is not NVM-persisted and relies
  on the inverter remaining powered/undisturbed after the write; it is not yet
  a persistent boot/restart configuration. No supported persistent
  Self-use/Peak-Shaving register path to the same point was found.
- **Potential autonomous architecture (not deployed):** an external
  stand-alone local controller would have to re-apply and verify the explicit
  Passive schedule after any inverter restart, keep restoration/safety logic
  independent of the browser, and use calibrated metering; no firmware
  change or new deployment was made here.

## 4. Experimental boundary note — MacBook / Omarchy AC adapter

The operator reports that the MacBook running Omarchy and its continuously
connected AC power adapter are a potential additional consumer **within the
Emonio measurement boundary**, with an operator-estimated consumption of
approximately **20 W**. This is an operator estimate only: it is not a
measurement, is not subtracted from any measured Emonio/SOFAR/grid value, and
no adapter disconnection experiment was requested or performed. It remains an
additional boundary/load uncertainty alongside the Emonio/SOFAR low-PF
phase/scale discrepancy. All raw values and derived residuals in the reports
remain unadjusted.

## 5. Verified findings, inference and open questions

- **Verified:** historical audit contains 17 exact target-schedule
  transitions; only one is direct `0/0/0 → −100/100/400`, and it had a prior
  high-`Blo` in the same continuous Passive entry; zero direct transitions
  without prior high-`Blo` exist; three non-direct target transitions without
  prior high-`Blo` are the known low-branch cases. Reproduction facts in §1
  are verified audit/telemetry.
- **Inference:** Passive mode is firmware-native and does not require a
  continuous browser to maintain the current RAM schedule while the inverter
  is running; schedule RAM-only storage means restart persistence is not
  established.
- **Unresolved:** whether activation is a persistent internal latch or a
  direct-step effect; exact retention duration/reset mechanism; whether the
  Viewer/backend can be fully stopped during an active Passive hold without
  affecting acquisition/session safety; whether a restart returns mode 3 with
  zero schedule; whether any persistent Self-use/Peak-Shaving configuration
  exists that can legally reach the same operating point; calibrated AC/DC
  energy balance including the possible ~20 W MacBook/Omarchy adapter
  consumer. No new commands are authorized or proposed here beyond a
  separately reviewed future experiment.

## 6. Related documents

- [ARI Passive charging reproduction after restoration and schedule-only re-apply](ari-passive-reproduction-restoration-20261223.md)
- [Favourable charging operating point 2026-12-23 ~20:31 UTC](favourable-charging-operating-point-20261223.md)
- [Passive-mode registers](passive-mode-registers.md)
- [ARI/Labor internal power regulation, DC-bus diagnostics and PCC/fallback review](ari-labor-internal-power-regulation-dc-bus.md)
- [V120005 Self-use conditional branch 0x15A2](selfuse-conditional-branch-0x15a2-20261223.md)
- [V120005 vs V112351 DS regulation sign regions](ds-regulation-sign-regions-20261223.md)
- [Consolidated research conclusions](../../research/CONCLUSIONS.md)
