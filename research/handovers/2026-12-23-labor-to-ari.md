# Labor → ARI research/physical-evidence handover (2026-12-23, sanitized)

This is the Git-shareable sanitized handover. Private evidence, production
configs, credentials/tokens, serials and network details remain outside Git.
No inverter setting, gateway configuration, additional experiment or physical
command was performed while preparing this handover. The local monitoring
application is gracefully stopped as the final handover action after
publication; both RS485 gateways remain running.

## 1. Completed research and evidence today

- **Physical Labor V112351 evidence** preserved and reconstructed in
  [Labor physical Peak Shaving / Passive / Self-use experiment 2026-12-23](../../docs/research/labor-mode4-physical-20261223.md)
  (private evidence bundle: `.private-evidence/labor-handover-evidence-20261223T141459Z`,
  archive `.private-evidence/labor-to-ari-handover-20261223T142721Z.tar.gz`,
  archive SHA-256 `b3ebec639e3a00474a32f2610b71346aa3a37718f65a997ef704193981436d02`).
- Preserved complete local-day windows (`2026-12-22T23:00Z–2026-12-23T14:18Z`)
  for both inverters, consistent control-audit and System Log SQLite snapshots,
  portable JSONL.gz audit/System Log exports, 9 recovery snapshots, private
  config/API snapshots and UI screenshots, with top-level `manifest.json` and
  `SHA256SUMS` verified before and after archiving.
- Reconstructed physical sessions `1fadbeb1` (10:05–10:09 UTC, Mode 0→3→0)
  and `0ff28218` (14:09–14:11 UTC, Mode 4→3 with `0x1187/6` schedule writes
  `0/0/0→0/63/400→0/127/400`, Mode 3→0/0→3, ordered restore `0/0/0` then Mode
  4). All 9/9 physical FC16 commands had immediate FC03 readback match, exact
  timing captured, and zero uncertain outcomes; the other 8 sessions were
  preparation-only with zero transmissions. No `0x1130/4` or ten-word write
  occurred.
- Distinct evidence classes are maintained: physical FC16/FC03/timing/telemetry
  vs virtual-PTY bench/synthetic tests vs private LCD display/operator
  observation. LCD `Priority Buy power 000.1 kW` is not a digital threshold
  readback; stored `0x1130/4` remains unverified (`[0,100] W` conditional only).
- Physical electrical findings: at zero PV/low reported load, Labor Mode 4 and
  Self-use reported battery/inverter/PCC means differed by ≤~1 W (~200 W load)
  and ≤~2.4 W (~260 W load); Passive `0/127/400` raised battery mean to
  `+117.75 W` and raw PCC to `−54.25 W` (import ~54 W) vs `0/63/400`, then
  restored; a short restoration transient (`14:11:39–14:11:48`, including one
  cycle battery `−220 W`/raw PCC `+220 W`) settled back. No independent
  calibrated AC/DC meter; reported telemetry is not energy-balance proof.
- Authorization/documentation corrections published/updated today include
  review-refusal/proposal preservation, independent threshold editing, Labor
  LCD observation, capability separation between Mode 4 selection/restoration
  and persistent threshold modification, separate authorization controls,
  comprehensive control-restriction audit and post-audit physical validation.
- Deployed software/config: Labor gateway software + Viewer at
  `3652833d536341c13e603e20916be5718230b1f1`; Labor gateway mode-only
  `0x1110/1` allowed values `[0,3,4]` validated/activated atomically; **no
  `0x1130/4` rule, no `peak_shaving_thresholds` commissioning, no
  classification-B acceptance**. ARI gateway/config, private configs and EMS
  limits were preserved. This handover commit adds documentation/tooling only;
  it does not deploy or restart anything on ARI.

## 1b. Historical temporary ARI DC-supported operating condition (2026-12-23 15:05–17:15 UTC; separate historical evidence)

> **Superseded current-baseline note (operator confirmation, 2026-12-23):**
> The temporary 200 W external DC supply was **physically disconnected** for
> the capacitor-only experiments, including the 20:31 UTC observation. The
> current ARI experimental baseline is: external DC supply physically
> disconnected; zero PV input; delta capacitors connected to AC LOAD; normal
> grid-connected operation. Register-reported zero input and operator-confirmed
> physical disconnection are separate evidence records. The measurements in
> this §1b are preserved **historical DC-supported evidence only**. Do not
> assume the former 200 W supply is connected or reconnect it in future
> investigations without separate explicit operator authorization. Earlier
> DC-supported experiments must not be combined with current zero-PV cases
> without an explicit historical DC term.

- **Historical operator context / electrical condition:** ARI (SOFAR HYD
  10KTL-3PH, V120005, protocol 01.36, permanently connected delta capacitors
  on AC LOAD) had approximately **200 W constant external DC input** connected
  to the PV input during the historical 15:05–17:15 UTC period to maintain
  battery charging. That connection state is superseded by the operator
  confirmation above; no removal, inverter command or configuration change was
  performed by this research investigation.
- **Preserved historical DC-supported evidence:** bounded read-only production
  window exported privately to
  `.private-evidence/ari-dc-supported-20261223T1635Z-1645Z` (2026-12-23
  16:35–16:45 UTC, 785 cycles, SHA-256 manifest). This is DC-supported
  historical data and must never be combined with current zero-PV datasets
  without explicitly accounting for the ~188 W PV1 DC term.
- **Measured DC-supported state (means):** PV1 187.82 W (PV2 0), battery
  +200.00 W (V×I 204.55 W, 401.43 V, 0.51 A, SOC 69.7 %), inverter AC
  −17.01 W, PCC active −91.73 W, reported system load `0x04AF` 74.69 W,
  external generation `0x04AE` 0, LOAD/EPS 233.15 W, DC bus 672.12 V.
  DC balance `187.8 PV + 17.0 AC rectifier ≈ 204.8 W` matches battery V×I
  204.55 W (V×I residual −0.28 W; P-word residual −4.83 W). **Actual mode/
  schedule in this preserved 16:35–16:45 UTC window:** mode `3` Passive,
  schedule `Gdes=0 / Blo=200 / Bup=400 W`, timeout `0/0`, allowed feed-in/
  import `0/0`; the +200 W battery plateau is the explicit Passive target and
  the V120 Self-use `0x15A2` branch was not executed. Control audit shows
  restoration to schedule `0/0/0` and mode `0` at 16:48:59–16:49:00 UTC;
  post-restoration Selfuse DC-supported window 16:49:05–16:56:46 UTC had PV1
  193.0 W, battery mean +90.6 W (range −140…+360 W), inverter +75.6 W,
  PCC +1.5 W, `0x04AF` 77.4 W (private bundle
  `.private-evidence/ari-dc-supported-selfuse-postrestore-20261223T1649Z-1657Z`).
  The 0x15A2 follow-up report `docs/research/selfuse-conditional-branch-0x15a2-20261223.md`
  shows the branch is gated by internal nibble `0x20014292 bits3..6==3` and
  default-disabled config word `0x4051==0`, is a discharge-side cap rather
  than a charging booster, and is unlikely active in historical/current
  Self-use; Passive bypasses it but leaves V120 DS law unchanged.
- **New static/measured `0x04AF` result:** `0x04AF` is exactly the derived
  reporting residual `max(0, inverter_total - PCC_phase_sum +
  external_generation)` in both V120005 and V112351, read only by AC response
  building and LCD formatting, with no battery/PCC/allocator control consumer.
  Full trace, evidence and recommendations:
  `docs/research/register-0x04af-origin-control-relevance-20261223.md` and
  `research/CONCLUSIONS.md`. `0x04AF` stayed ~75 W across historical zero-PV
  discharge (−51.7 W battery) and the historical DC-supported +200 W charging window,
  so it is not a physical load/DC-input/battery-charge control signal.
- **Historical next-work notes from the DC-supported period (superseded):**
  read-only synchronized independent metering (AC/PCC, native CHINT, DC input
  and battery shunts) and a supervised Passive `Blo=100 W/Bup=400 W/Gdes=0`
  interaction test were proposed while the DC supply was connected. After
  operator confirmation of physical disconnection, current next steps are in
  §1c below; do not assume the supply is connected or reconnect it.
- **2026-12-23 channel-state follow-up:** [Battery converter channel
  state machine](../../docs/research/battery-converter-channel-state-machine-20261223.md)
  traces F146/F15E/3C5@22 bit7/EF00 and allocator→channel current-request
  references; ARI zero-PV low branch is 4.6–27.8 W, non-triggering Blo up to
  209 W, low→tracking triggers at Blo 250–350 W (one direct 240 W), reset at
  mode0/restore; hidden bit7/F15E alternative path vs downstream
  channel-state/EF00 cap remain indistinguishable in Modbus telemetry. The
  reviewed matched-feedback contribution is corrected/integrated in
  `docs/research/sofar_feedback_findings.md` and
  `docs/research/ds-regulation-sign-regions-20261223.md` §10. That was written
  during the historical DC-supported period; current baseline is the
  operator-confirmed physically disconnected supply described in §1c. No
  physical command was performed.
- **2026-12-23 DS sign-region follow-up:** [DS regulation sign regions and
  internal variables](../../docs/research/ds-regulation-sign-regions-20261223.md)
  decomposes the 70/441 sign-difference points into 40 strict (`1<x/y<2`) and
  30 boundary (`x=y`/`x=2y`); root cause is the DS offset-recurrence `x`
  coefficient, not `abs(P2)`/per-phase/filtering/hysteresis. `3B7@00` is
  approximated by `0x0485`; `3B7@02` and `3BD/3C4/3C5/3C6` are unobservable in
  Modbus telemetry. Historical ARI/Labor have opposite `x` proxy signs
  (+74 W vs -60 W), so opposite battery directions do not prove the 70-point
  divergence; ARI's positive `x` strict-divergence region predicts V120
  charge (opposite historical discharge). Passive `Blo=50/100/200/Bup=400`
  forces charge-side output across the synthetic grid and physically matches
  the historical DC-supported ARI +200 W window and Labor +44 W; the
  recommended supported EMS route is Passive mode3 `Gdes=0/Blo=100/Bup=400`
  with independent AC/DC metering under the current zero-PV/disconnected-DC
  baseline (do not assume the former supply connected). Q/PF/UBS/`0x1069` do
  not select the V112 law; V112 migration remains NO-GO.

## 1c. Operator-confirmed current ARI baseline and 2026-12-23 ~20:31 favourable case

- **Current operator-confirmed baseline (post-2026-12-23 ~17:15 UTC and at
  20:31 UTC):** temporary external 200 W DC supply **physically disconnected**;
  zero PV input; delta capacitors connected to AC LOAD; normal grid-connected
  operation. Do not assume the former 200 W supply is still connected or
  reconnect it in future investigations without separate explicit operator
  authorization. Preserve earlier DC-supported experiments as separate
  historical evidence; distinguish register-reported zero input from
  operator-confirmed physical disconnection.
- **Dedicated report and tools:** [Favourable charging operating point at ARI
  2026-12-23 ~20:31 UTC](../../docs/research/favourable-charging-operating-point-20261223.md);
  consolidated findings in `research/CONCLUSIONS.md`; read-only analyzer/test
  `research/measurement/analyze_favourable_charging_20261223.py` /
  `test_favourable_charging_20261223.py`.
- **Preserved private evidence:** observation bundle
  `.private-evidence/observation-20261223T2031Z-ari-favourable-charging`
  (19:45–20:38 UTC; 3,351 cycles; 33/33 commands immediate-readback matched;
  audit/System Log/recovery/config snapshots; Emonio P3 recording snapshot
  starting 20:33:06 UTC), follow-up
  `.private-evidence/observation-20261223T2031Z-ari-favourable-charging-followup-20261223T205340Z`
  (20:38–20:53 UTC; 1,201 cycles; no new commands), and context
  `.private-evidence/observation-20261223T2031Z-ari-context-1500Z-1945Z`
  (15:00–19:45 UTC; preserves the historical PV/DC reported transition).
- **Decisive findings:** SOFAR `+100 W` battery at mode 3 `-100/100/400` was
  a post-trigger tracked state: across 16 preserved zero-PV `-100/100/400`
  intervals, 13 tracked (+100 W; all preceded by high-Blo ≥250–350 W since
  mode-3 entry) and 3 were low branch (+18.65…+22.18 W; none triggered);
  today's 20:27:13 `Blo=250/Gdes=-100` triggered after the 20:21–20:27 low
  branch, then Blo160→~165 W and Blo100→+100 W. Mode 4/0/3 and schedule
  `0/0/0` resets clear the tracking state. With operator-confirmed physical
  DC disconnection, the former 200 W supply is closed as an unmeasured energy
  source for the 20:31 observation: reported grid import (~160 W) supplies
  inverter draw (~87 W) + `0x04AF` load (~73 W); battery +100 W exceeds
  inverter draw by the unresolved +13.4 W residual, and Emonio ~18.9 W at
  Q ~−8.7 kvar is consistent with ~0.995° phase-angle + ~1.15× scale
  sensitivity (overlap 0.947°; Emonio overlap energy 1.59 Wh cannot supply
  inverter draw 7.45 Wh + load 6.18 Wh). No net energy gain is established.
  Follow-up confirmed SOFAR `+100 W` persisted ~25.9 min while Emonio
  indicated active drifted from ~19–20 W to ~50–75 W (one 482.66 W VALID
  outlier) without SOFAR/register change.
- **Next work under current baseline:** read-only synchronized calibrated
  3-phase AC at CHINT/GRID boundary, Emonio P3, receive-only native CHINT and
  calibrated DC battery shunt during a settled zero-PV hold (DC input term = 0;
  verify physical disconnection and do not reconnect the former supply);
  optional separately authorized reset/low-vs-trigger reproducibility test.
  No inverter command, service restart or DC-supply change was made by this
  research.
- **Separate reproduction case (~21:15 UTC, 2026-12-23):** report
  [ARI Passive charging reproduction after restoration and schedule-only
  re-apply](../../docs/research/ari-passive-reproduction-restoration-20261223.md),
  analyzer/test `research/measurement/analyze_ari_reproduction_20261223.py` /
  `test_ari_reproduction_20261223.py`, preserved private bundle
  `.private-evidence/observation-20261223T2115Z-ari-reproduction` (20:48–21:20
  UTC export; 2,273 cycles, 121,610 measurements; full audit/System Log
  snapshots, 102 recovery snapshots, Emonio snapshot through 20:53:08 UTC;
  SHA-256 verified). Old session restored only `0x1187/6` to `[0,0,0]` at
  `21:13:54.709725` with raw request `… 00 00 00 00 00 00 75 10`; **mode stayed
  3**, no mode write; software session ended `21:13:54.862898`. Battery was
  first observed `0.0 W` at `21:13:57.059723` (+2.350 s) and stayed zero in
  all 76 samples (67.585 s) to apply; `21:14:00–21:15:00` inverter AC
  `+5.82 W`, PCC raw `−54.18 W`, `0x04AF` `+60.45 W`, DC bus `675.92 V`,
  battery current `0.01 A`, voltage `397.38 V`, temp 7 °C. New session
  `c45a1ec0…` started `21:14:39.756966`; its only physical command at
  `21:15:05.376713` (readback `21:15:05.375970`) wrote `[65535,65436,0,100,0,400]`
  directly (`Gdes=−100, Blo=100, Bup=400`), **no high-Blo command**; last
  high-Blo (`250 W` at `20:27:13.580223`) was 2,871.796 s (47m51.8s) earlier;
  restore→apply 70.666 s; first `+100 W` sample `21:15:07.791942` (+2.416 s);
  all 160 settled `21:15:15–21:17:15` samples `+100.0 W` (`0.26 A`, `399.94 V`,
  SOC 70 %, 7 °C); follow-up bundle
  `.private-evidence/observation-20261223T2115Z-ari-reproduction-followup-20261223T212307Z`
  extends all 456 additional cycles through `21:23:04.376` at +100 W with no
  new commands and session still in progress (≥476.6 s continuous).
  Equal 120 s windows match reference (+100 W battery,
  inverter `−82.84` vs `−79.94 W`, PCC import `157.10` vs `153.56 W`, DC bus
  `673.57` vs `674.05 V`, Qcalc `7327` vs `7369 var`, PF ~0.021, residual
  `+17.16` vs `+20.06 W`); Emonio recording ends `20:53:08` and does not cover
  new case; no net gain claimed. **Hypothesis qualification:** high-Blo
  remains sufficient but not required for every restored re-apply; either
  hidden activation state survived schedule `0/0/0` for ≥47.9 min in mode 3,
  or direct `0/0/0 → −100/100/400` step triggers tracking. Mode transitions
  remain confirmed reset context; schedule `0/0/0` alone did not prevent
  re-tracking; permanent latch vs long hysteresis vs direct-step trigger is
  unresolved. No inverter command, service restart, Emonio fetch or DC-supply
  change was made by this research; operator's active session was not
  interrupted.
- **Follow-up autonomy / direct-step research (2026-12-23):** report
  [Passive autonomy, direct-step evidence and persistent Self-use alternatives](../../docs/research/passive-autonomy-direct-step-20261223.md).
  Full preserved audit (779 commands, 2026-12-17–2026-12-23) has 17 transitions
  to exact `−100/100/400`; only the 21:15:05 reproduction is direct simultaneous
  `0/0/0 → −100/100/400`, and it had the prior `Blo=250` in the same mode-3
  entry; zero direct transitions without prior high-`Blo` exist. Three target
  transitions without prior high-`Blo` were non-direct low-branch entries from
  `0/100/400` or `−50/100/400`. Existing evidence cannot distinguish persistent
  internal activation from direct-step activation; fresh mode-3 entry after
  mode transition with direct `−100/100/400` and no prior high-`Blo` is the
  missing test (not executed). Autonomous assessment: Passive mode 3 remains
  active across software sessions; mode/timeout/action are NVM-persisted
  (static), `0x1187` schedule is RAM-only and timeout `0/0` disables fallback,
  so Viewer-free operation while powered is plausible but power-cycle
  persistence is not established; Self-use has no writable charging target and
  its V120 `0x15A2` branch is a default-disabled discharge cap only; Peak
  Shaving has persistent thresholds but did not reproduce the favourable
  Passive plateau. No persistent Self-use path to +100 W found; no deployment,
  commands or restarts performed. Emonio boundary note: MacBook running Omarchy
  and continuously connected AC adapter are a potential additional consumer
  inside the Emonio measurement boundary, operator-estimated ~20 W only; not a
  measurement, not subtracted from any value, no disconnection experiment
  requested/performed.

- **21:48 UTC reproduction (Bup=300 W) and sustained energy:** report
  [ARI Passive charging reproduction at ~21:48 UTC with Bup=300 W](../../docs/research/ari-passive-reproduction-2148-20261223.md),
  analyzer/test `research/measurement/analyze_ari_reproduction_2148_20261223.py`
  / `test_ari_reproduction_2148_20261223.py`, private bundles
  `.private-evidence/observation-20261223T2148Z-ari-reproduction` and
  `...-followup-20261223T215216Z` (SHA-256 verified; active session not
  interrupted). Chronology: `c45a` restored `0/0/0` at `21:45:54.086840`;
  intermediate `5c1b340c` applied `0/100/400` at `21:47:31.507400`, battery
  `+100 W` at `21:47:33.942542` (+2.435 s, 24 samples), restored `0/0/0` at
  `21:47:54.138034`; new 120-minute session `06634157` started
  `21:48:18.251779` and applied `0/100/300` at `21:48:27.950274` raw
  `[0,0,0,100,0,300]`, battery `+100 W` at `21:48:30.402029` (+2.452 s), all
  302 settled samples through `21:52:15.715` `+100 W`. Mode `[3]` continuously
  (no mode command after `20:03:03.835310`), no new high-`Blo` (last `Blo=250`
  at `20:27:13.581107` same mode-3 entry); tracking survived session
  transition, restore and intermediate pass. Three reproductions at
  20:31/21:15/21:48 all battery `+100 W` with Gdes `−100/−100/0`, Bup
  `400/400/300`; Blo=100 governs sustained charging once activated, Bup is a
  ceiling and Gdes grid target (tested range). Screenshot Emonio discrepancy:
  20:31 `151.1358 W` = `0.995034°` at Q −8701.79 var; 21:48 `150.9996 W` =
  `1.024025°` at Q −8447.76 var (delta only `−0.1362 W` despite Emonio P
  `−9.8638 W` and Q `−254 var`), consistent with ~1° phase-angle/CT/boundary
  error at ~8.4–8.7 kvar; ~20 W MacBook/Omarchy adapter operator estimate in
  Emonio boundary not measured/subtracted, no disconnection test. Available
  Emonio recording still ends `20:53:08`, no coverage of 21:48 screenshot.
  Sustained energy 21:48:31–21:52:15.715 (302 cycles, 224.7 s): battery
  `6.24 Wh`, inverter `5.43 Wh`, load `4.37 Wh`, PCC import `9.83 Wh`, PV 0,
  residual `+13.05 W`; instantaneous 9.0004 W (`~0.224 Wh` over 89.6 s) cannot
  supply inverter+load; no net energy gain; historical fresh mode-3 direct
  commands often low branch so direct step alone not generally sufficient;
  persistent history favoured, exact internal latch still unresolved.

## 2. Workstation-specific configuration / EMS / commissioning checklist for ARI

These are sanitized field-level checks; do not copy private config files,
tokens, absolute paths, serials or network details into Git.

1. **Software:** after separate owner authorization, update the ARI Viewer with
   the official lifecycle (`./update-sofar-monitor.sh --branch
   research/external-energy-management`) to the published commit; verify the
   deployment manifest revision and served frontend match. The target includes
   the separate Mode 4 / threshold authorization controls.
2. **Labor device control commissioning in private monitor config:** ensure
   `inverter_lab` has `control_enabled = true`, `firmware = "V112351"`,
   `protocol_version = "01.08"`, active verified `remote_rtu` interface, and
   explicit `control_commissioned_commands` covering reviewed commands
   (`operating_mode`, `passive_schedule`, and the existing reviewed set
   `remote_power_block`, `feed_in_limit`, `remote_on_off` as appropriate).
   Do **not** add `peak_shaving_thresholds` and do not set
   `control_peak_shaving_persistent_configuration_accepted = true` /
   `control_peak_shaving_decision_reference` for Labor yet. Existing ARI
   device configuration and commissioning evidence remain independent.
3. **Labor gateway (already done on Toshiba):** gateway software `3652833`,
   mode-only `0x1110/1` rule `[0,3,4]`, six reviewed rules including
   `0x1187/6`, no `0x1130/4` rule. No gateway change is required on the ARI
   workstation/gateway for this handover; preserve the existing ARI gateway
   and its rules/config. Keep both gateways running.
4. **Authorization:** owner-only per-device authorization templates/tokens
   remain local; no active authorization was created. Verify the Viewer exposes
   a separate Mode 4 checkbox and no persistent-threshold opt-in for Labor;
   do not create a session or transmit commands as part of the handover.
5. **EMS settings (private `config.ems.toml` on this labor-side Viewer at
   handover):** `enabled = false`, `mode = "shadow"`,
   `recording_mode = "manual"`, limits 500 W for charge/discharge/grid import/
   grid export, SOC 10–95%, temperature 0–45 °C, regulation `enabled = false`,
   `mode = "proposal_only"`, `required_operating_mode = 3`, `target_pcc_w = 0`,
   retention 24 h. No EMS change was made for today's physical mode/schedule
   tests. ARI's existing private EMS/retention settings were preserved and must
   not be overwritten automatically; if parity is wanted, review/merge these
   values explicitly under separate owner authorization. The local monitor
   config has `retention_hours = 24` and `[service]` loopback host/port plus
   `ems_config = "config.ems.toml"`; ARI should check its own private retention
   and EMS config path without copying workstation paths or credentials.
6. **Private evidence transfer:** use an existing approved owner-to-owner
   encrypted/authenticated channel to transfer the archive above into ARI's
   private `.private-evidence/`; verify the archive SHA-256, extract
   owner-only (`0700`/`0600`), then verify `SHA256SUMS`. No direct approved
   transfer channel from this Labor session to the ARI workstation was
   available at preparation time, so the archive remains local pending secure
   transfer. Never commit the archive/extracted evidence or configs.
7. **Validation on ARI:** run `bash research/verify_research.sh`,
   `git diff --check`, verify private bundle hashes and
   `research/measurement/analyze_labor_mode4_physical.py` output; confirm no
   active sessions/unresolved restorations/uncertain writes; keep gateways
   running.

## 3. Continuation status / open work

- Mode 4 selection/restoration and six-word Passive physical paths are now
  physically evidenced on Labor; actual stored `0x1130/4` thresholds still
  require a synchronized readback-only observation if separately authorized,
  and persistent threshold writing/restoration remains gated/untested.
- Need independent calibrated AC/PCC and DC battery metering to resolve energy
  balance, restoration-transient cause, LCD label mapping and low-power
  state-dependent behavior. The temporary ~200 W external DC input described
  in §1b is **historical only** (physical disconnection operator-confirmed).
  Current ARI baseline is zero PV input, delta capacitors connected to AC
  LOAD, normal grid-connected operation, external DC supply physically
  disconnected (see §1c). Do not assume the former supply is connected or
  reconnect it; do not fold historical DC-supported energy into current
  zero-PV comparisons.
- Do not enable `0x1130/4` writes, classification-B acceptance, extended
  ten-word Passive, UBS, watchdog, feed-in mode2, TOU/timed modes or firmware
  migration without separate decisions/evidence.
- ARI physical Mode 4 validation, if wanted, requires a separate authorized
  supervised experiment; today's ARI sessions were preparation-only.
