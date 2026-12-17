# Operator sheet — ARI bounded manual LCD Passive Mode transition (Phase 7)

**Decision: GO for one bounded, operator-supervised manual LCD-only transition
(≤60 s), subject to all prerequisites below. NO-GO for any physical Modbus
write, external-controller activation, 100 W target command or automatic
restoration.**

No physical write or mode change has been performed during preparation.
Evidence/report:
[phase7-extended-acquisition-and-sofar-modbus-review](phase7-extended-acquisition-and-sofar-modbus-review.md).

## Verified baseline before the experiment (re-read immediately beforehand)

ARI `inverter_home`, `V120005` / protocol `01.36`: operating state `2`
on-grid; mode `0` self-use; timeout/action `0 s`/`0`; `0x1187/10` raw all
`0x0000` (Gdes/Blo/Bup/Allowed feed-in/Allowed grid import all `0 W`); fresh
battery snapshot around `399 V`, charging ~`+90…+140 W` (protocol sign), `6 °C`,
SOC `46 %`; BMS alarm raw `[4096,0]` (bit 28 set, unresolved); protection raw
`0/0`; 24/24 mask-supported fault words zero, 6/30 mask-unsupported;
production monitoring fresh and healthy; gateway read-only.

## Operator procedure (LCD only; existing monitoring observes)

1. **Prerequisites (all required, otherwise NO-GO):** qualified operator
   physically present at the inverter with immediate LCD access; independent
   electrical shutdown/isolation arrangement confirmed ready; fresh baseline
   and `0x1187/10`/`0x118D/2`/`0x118F/2` readbacks match the verified baseline
   above; production monitor fresh with no failed cycles; no new documented
   fault/BMS alarm transition; battery SOC/temperature in approved bounds;
   operator has authority to restore Self-use via LCD immediately.
2. **Baseline capture (monitor):** record UTC start, operating state `2`,
   mode `0`, battery V/I/P/SOC/temperature, PCC/inverter/PV power and fault/BMS
   raw words for at least 30 s. Do not issue any Modbus write.
3. **Manual LCD transition:** press Back → **System Settings** → **4. Energy
   Storage Mode** → **Passive Mode** → Enter to confirm (menu labels may vary
   by firmware). Record exact UTC transition time and LCD confirmation.
4. **Bounded observation (≤60 s total in Passive):** monitor via the existing
   production viewer/API/DB: mode `0x1110` readback, operating state `0x0404`,
   battery V/I/P/SOC/temperature, PCC active power total and L1/L2/L3,
   inverter AC active power total/phase where available, experimental load/PV
   input, internal DC bus, fault words and BMS alarm raw words. Do not wait for
   timeout fallback: timeout is `0` (disabled). Expected but unconfirmed
   possibilities: battery pauses/standby due to zero Blo/Bup; Gdes/allowed-bound
   zero may idle or restrict grid exchange; grid/PV/phase behavior is
   undocumented. Battery charging alone is not success for the primary
   negative-phase-transfer objective; record per-phase compensation and
   source-energy balance. Stop immediately if any abort condition occurs.
5. **Restore immediately (≤60 s, earlier on any abort):** press Back → **System
   Settings** → **4. Energy Storage Mode** → **Self-use Mode** → Enter.
   Confirm LCD state and monitor readback mode `0x1110=0`, operating state
   `2` on-grid, and settled autonomous battery/grid behavior for ≥60 s.
6. **Record outcome** privately: actual LCD path/messages, transition UTC
   timestamps, mode/state readbacks, electrical response, whether Passive
   behaved as pause/standby/other, restoration duration, any abort trigger.
   Resume normal monitoring; no new workspace or configuration change.

## Abort conditions (initiate LCD restore immediately; independent shutdown if needed)

Any communication/measurement loss or stale production monitoring; unexpected
inverter operating state (not grid-connected `2`) or unexpected standby/fault;
battery power/current beyond approved envelope or unexpected discharge/charging
(magnitude >500 W or >0.4 A, or unapproved direction/rate); PCC aggregate or
any phase beyond ±500 W from baseline; PV/load behavior unsafe; any new or
unexpected documented fault or BMS alarm/transition; battery temperature/SOC
out of approved bounds; any unexpected grid/EPS/backup transition; operator
cannot immediately restore Self-use via LCD; any behavior that feels unsafe.

## Restoration / recovery

1. **Normal restoration:** LCD path above back to **Self-use Mode**; verify
   LCD and fresh `0x1110=0`, timeout/action still `0/0`, `0x1187/10` still all
   zero; confirm operating state `2` and autonomous charging/grid behavior
   settled on existing monitoring.
2. **If LCD restore is not confirmed or electrical behavior is unexpected:**
   execute the pre-approved independent electrical shutdown/isolation
   procedure immediately. Do not rely on Passive timeout (disabled), Modbus
   response, software watchdog or remote control.
3. **After restoration:** verify production acquisition cycles remain fresh
   and successful; archive operator notes and monitoring evidence privately;
   report any unexpected observation before considering any further control
   experiment (Modbus writes remain NO-GO).

## Why GO is limited and Modbus remains NO-GO

Actual `0x118D/2`, `0x118F/2` and `0x1187/10` readbacks are all zero, and
observed charging (+90…+140 W) coexists with BMS alarm bit 28, so the manual
LCD transition with zero setpoints and timeout disabled is bounded and
reversible by LCD. It still has unknown zero-setpoint behavior and unresolved
BMS-alarm/passive-control documentation; therefore any Modbus/external-control
write, 100 W command or automated restore remains blocked by existing safety
interlocks.
