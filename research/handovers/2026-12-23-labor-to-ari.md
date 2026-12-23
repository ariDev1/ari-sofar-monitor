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

## 1b. Current temporary ARI DC-supported operating condition (2026-12-23)

- **Operator context / electrical condition:** ARI (SOFAR HYD 10KTL-3PH,
  V120005, protocol 01.36, permanently connected delta capacitors on AC LOAD)
  currently has approximately **200 W constant external DC input** connected
  to the PV input to maintain battery charging. This supply must remain
  connected until a viable alternative charging solution is identified and the
  operator authorizes removal. Do not request removal, issue inverter commands
  or change configuration as part of this research condition.
- **Preserved current evidence:** bounded read-only production window exported
  privately to `.private-evidence/ari-dc-supported-20261223T1635Z-1645Z`
  (2026-12-23 16:35–16:45 UTC, 785 cycles, SHA-256 manifest). This is
  DC-supported data and must never be combined with historical zero-PV
  datasets without explicitly accounting for the ~188 W PV1 DC term.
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
  discharge (−51.7 W battery) and current DC-supported +200 W battery charging,
  so it is not a physical load/DC-input/battery-charge control signal.
- **Next work with DC connected:** read-only synchronized independent metering
  (AC/PCC, native CHINT, DC input and battery shunts), and only under separate
  explicit authorization one supervised Passive `Blo=100 W/Bup=400 W/Gdes=0`
  interaction test with exact restoration; later zero-PV validation only after
  a viable solution is identified and DC removal is explicitly authorized.
- **2026-12-23 channel-state follow-up:** [Battery converter channel
  state machine](../../docs/research/battery-converter-channel-state-machine-20261223.md)
  traces F146/F15E/3C5@22 bit7/EF00 and allocator→channel current-request
  references; ARI zero-PV low branch is 4.6–27.8 W, non-triggering Blo up to
  209 W, low→tracking triggers at Blo 250–350 W (one direct 240 W), reset at
  mode0/restore; hidden bit7/F15E alternative path vs downstream
  channel-state/EF00 cap remain indistinguishable in Modbus telemetry. The
  reviewed matched-feedback contribution is corrected/integrated in
  `docs/research/sofar_feedback_findings.md` and
  `docs/research/ds-regulation-sign-regions-20261223.md` §10. Keep DC supply
  connected; no physical command performed.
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
  current ARI +200 W and Labor +44 W; the recommended supported EMS route is
  Passive mode3 `Gdes=0/Blo=100/Bup=400` with independent AC/DC metering.
  Q/PF/UBS/`0x1069` do not select the V112 law; V112 migration remains NO-GO.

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
  state-dependent behavior. ARI currently remains on the temporary ~200 W
  external DC input described in §1b; do not remove it or fold its energy into
  historical zero-PV comparisons.
- Do not enable `0x1130/4` writes, classification-B acceptance, extended
  ten-word Passive, UBS, watchdog, feed-in mode2, TOU/timed modes or firmware
  migration without separate decisions/evidence.
- ARI physical Mode 4 validation, if wanted, requires a separate authorized
  supervised experiment; today's ARI sessions were preparation-only.
