# Feed-in limitation implementation, manual V13.2 review and control inventory corrections

Status: 2026-12-18, branch `research/external-energy-management`, base commit
`8745ad5`; updated 2026-12-18 after read-only `/v1/status` verification
confirmed the Omarchy gateway **already** advertises the exact `0x1023/2`
feed-in rule and 34-interval allowlist. Earlier missing-rule evidence was
stale/superseded; no redeploy was performed. No physical Modbus write,
gateway/config deployment, Omarchy restart, production permission change,
authorization-file creation, Labor control or capacitor change was performed. All new execution paths are synthetic/offline verified
only and remain subject to explicit short-lived owner authorization, fresh
electrical/fault/BMS preflight, immediate readback and exact restoration. The
reviewed gateway deployment proposal and supervised commissioning plan are in
[feed-in-limitation-gateway-deployment-and-commissioning-plan](feed-in-limitation-gateway-deployment-and-commissioning-plan.md).

## 1. Manufacturer/manual evidence added

Inspected the current SOFAR HYD 5–20KTL-3PH manual V13.2 (2025-11-13 download):

* **§5.11 Feed-in limit function:** a power-measurement device must be
  installed. **Feed-in Limit** limits the sum of the feeding-in phases and
  disregards phases importing power; **3-phase limit** limits the sum of
  feed-in power on all three phases (balancing-meter mode, requires correct
  L1/L2/L3 CT assignment). Meter communication loss limits output to the set
  limit.
* **§7.3.3 Time-of-Use / §7.3.4 Passive / §7.3.5 Peak Shaving:** manual
  describes use cases and LCD/app labels but does not supply new Modbus
  register maps or resolve register enum semantics. Passive Mode still defers
  protocol definition to SOFAR. Peak Shaving starts battery discharge only
  when grid purchase exceeds the configured maximum.
* **§7.4.3 item 3 Set Feed-in Limit:** LCD/app labels Disable, Three phase
  limit and Feed-in Limit, with power in kW. No explicit mapping from those
  labels to `0x1023` enum values is printed.
* **§7.4.3 items 11–13:** Unbalanced Support is per-phase output-current
  response for local loads/zero-export (not a per-phase active-power target);
  PCC Purchase Control is total-power only; PCC Power Bias is ±300 W
  acquisition calibration and is not an operating mode.

The manual confirms the operational labels and the feed-in/three-phase
distinction, but does not resolve the revision conflict for `0x1023` mode 2/3
or the equivalent LCD-label-to-enum map. It also provides no new per-phase
active-power target API.

## 2. Priority A — extended Passive scheduling conflict status

No new physical writes were enabled. The existing default six-word
`0x1187/6` path is unchanged. The opt-in `0x1187/10` extended path remains
software-implemented but not offered until:

1. `0x118D`/`0x118F` sign/scope is confirmed for V120005/01.36: V1.41/V1.43
   label both as signed I32 W (+ grid import / − grid export) while the 2021
   `Gdzup`/`Gdzlo` descriptions and community usage imply opposite upper/lower
   bound roles. Both fields physically read `0 W`, which cannot distinguish
   the conventions.
2. Ten-word FC16 grouping/order acceptance is physically confirmed. Only
   six-word `0x1187/6` has been physically written on ARI.
3. The deployed gateway advertises the exact ten-word command rule; current
   backend/frontend capability negotiation still withholds the opt-in.

`0x1184`/`0x1185` timeout/action semantics also remain unresolved: action `1`
is “restore previous mode” in 2021/V1.22 and “Hold last state” in
V1.41/V1.43, and watchdog reset-frame/cadence behavior is undocumented.
Stored values remain `0/0` disabled/inert; no automatic fallback is assumed.

## 3. Priority B — feed-in limitation `0x1023/2` implemented

The existing preparation/review candidate is now a reviewed two-word FC16
command scope (`feed_in_limit`, `0x1023`, width 2), wired through the existing
authorization, preflight, single-owner acquisition gate, gateway rule,
immediate readback, audit and ordered restoration architecture:

* **Registers/fields:** `0x1023` `feed_in_limitation_mode` (U16 enum 0..3) and
  `0x1024` `feed_in_power_limit_w` (W, raw = W/100).
* **Signedness/units conflict resolution for the implemented range:** 2021/V1.22
  define `0x1024` as U16 ×100 W; V1.41/V1.43 define I16 ×0.1 kW. For
  non-negative raw `0..32767`, both encodings are numerically identical
  (raw 1 = 100 W = 0.1 kW). The implemented scope restricts power to
  non-negative multiples of 100 W with raw `0..32767`; raw `0x8000..0xFFFF`
  and negative values are rejected instead of guessing signedness.
* **Grouping:** atomic two-word `0x1023/2` FC16 write and immediate FC03
  readback. Individual-word writes are not exposed. 2021/V1.22, V1.41/V1.43
  MLD block notation and third-party `sofar-modbus` agree on grouped
  mode+power; exact V120005/01.36 acceptance remains a supervised commissioning
  question.
* **Modes:** 0 Disabled and 1 default feed-in/anti-backflow are consistent
  across 2021/V1.22/V1.41/V1.43 and are the **only** reviewed command modes.
  Modes 2/3 conflict between revisions (average vs total-power for 2;
  phase-power availability/meaning for 3) and have no authoritative
  manual-label mapping; raw readback remains decodable as evidence, but modes
  2/3 are rejected by validation, gateway, authorization bounds and viewer and
  are never exposed merely because the register can represent them.
* **Zero:** mode `0` is documented disabled; power `0` is written/read as raw
  zero and is not documented as a disable/unlimited sentinel. In enabled mode
  1 it is treated as a literal 0 W export ceiling, not as “no limit”; first
  commissioning uses a non-zero reviewed 100 W step and exact restoration
  returns the original disabled `[0,0]`. No fallback/activation semantics are
  assumed.
* **Interactions:** manual requires an external meter/CT; this command does not
  change `0x1060` PCC source, CT calibration, grid-code profile or mandatory
  electrical protections. Interaction/priority versus Passive scheduling
  `Gdes`/`0x118D`/`0x118F`, real-time `0x1105` active limits, Self-use and
  Unbalanced Support remains to be measured under supervised commissioning.
* **Persistence:** documentation does not establish EEPROM/volatile behavior
  for `0x1023/2` on V120005/01.36; change-only writes are enforced by exact
  original/current verification and no automatic retries.
* **Restoration:** captures exact original two-word block; restoration writes
  the exact captured words. When combined with remote-power/schedule/mode
  changes, remote-power block is restored first, then feed-in original, then
  schedule/mode; the restoration-only grant budget is extended only when the
  session actually used the feed-in scope (legacy session budgets remain 2/3
  commands).
* **Authorization/UI:** default authorization scopes remain unchanged
  (`operating_mode`, `passive_schedule`, `remote_power_block`). Feed-in scope is
  an explicit opt-in (`feed_in_limit: true` or UI selection) available only
  on a firmware-verified profile with implemented/registered/transport/
  mask-eligible command; it is not offered on read-only SOLARMAN devices. The
  existing AC Power Regulation section reveals a compact feed-in row only when
  the active authorization includes the scope.
* **Status and deployed-gateway finding (updated 2026-12-18):** software
  implemented and tested synthetically, including complete simulated-hardware
  gateway write/readback/restoration. Read-only authenticated `GET /v1/status`
  diagnostics now confirm the Omarchy gateway is healthy and **already
  deployed** with `command_write_rule_count=5`: existing `0x1038/1`,
  `0x1105/5`, `0x1110/1`, `0x1187/6` plus exact
  `0x1023/2` `kind=feed_in_limit` FC16 bounds mode `[0,1]`, power `[0,500]` W;
  `allowlist_interval_count=34`; serial parameters `9600 8N1`, 20 ms gap; no
  quarantine. The earlier `REFUSED_PREWRITE_READBACK_FAILED`
  (`register_not_allowed`) evidence was from before deployment and is
  superseded. Fresh persisted `0x1023/2` readback `[0]`/`[0]` on ARI and Labor
  was observed `2026-12-18T16:39Z` (disabled, 0 W). **Do not redeploy the
gateway.** Capability reporting separates software implementation, deployed
gateway availability, operating-mode applicability, physical commissioning
and active authorization. Supervised ARI Self-use physical commissioning on 2026-12-18 then verified
`[1,1]` (mode 1 / 100 W) with immediate readback and exact restoration `[0,0]`
(session `54678d5a-5fa8-49af-a23b-371e6b45b0d2`, ended after physical
restoration, no unresolved/uncertain write). Feed-in is now **physically
command-verified and restored** on ARI V120005/01.36 in Self-use mode while
remaining explicit-authorization opt-in; see
[control-commissioning-baseline](../control-commissioning-baseline.md).

## 4. Priority C — regulation dynamics `0x110A` / `0x110B`

No writable control is exposed. The revision conflict is unresolved:
2021/V1.17/V1.22 define `0x110A` `Active_Power_Limit_Speed` as U16 ×1 %
`1..65535`, while V1.41/V1.43 define `[Power Scheduling] Active power ramp
rate` as U16 `0..65535` in `1 Pn/min`. `0x110B` is consistently U16 ×0.1 s
`0..6553.5 s` reactive response time. Both are mask-supported on ARI/Labor
and had earlier readbacks `[100]` / `[1]`, but production evidence currently
lacks persisted `0x110A`/`0x110B` rows. Their interaction with Q/PF and active
power flags, and whether they alter protection parameters versus transition
response, is undocumented. Required before enabling: fresh read-only FC03
acquisition of both registers for ARI and Labor (allowlist/date evidence
separate owner approval), manufacturer confirmation of `0x110A` units/range
for V120005/01.36, and determination whether grouping requires `0x1105/7` or
separate writes. Timing evidence remains separated: HTTP/API latency, gateway
write ack, register readback, first electrical cycle, and actual settling are
distinct measurements; readback is never treated as proof of settling.

## 5. Priority D — alternative modes

* **Peak Shaving (`0x1110=4`):** mode enum is documented, but required
  parameters `0x1130/2` (max grid import) and `0x1132/2` (max grid export) are
  mask-supported yet have no persisted physical readback; 2021 field names
  conflict with V1.41/V1.43 descriptions. `0x1134/1` grid-charge enable and
  `0x1135/1` backup SOC are mask-unsupported on both devices. The mode selector
  therefore remains disabled; no configuration parameters are exposed as
  writable. Required acquisitions: explicitly authorized FC03 reads of
  `0x1130/2` and `0x1132/2`; separate reviewed mask exception for
  `0x1134/0x1135` if desired; physical verification of import/export semantics.
* **Time-of-Use (mode 1) and Timed charge/discharge (mode 2):** only
  `0x1110` mode and `0x1112` timed enable are documented/readable; selector
  `0x1111` and time/power rule blocks `0x1113–0x112F` were deliberately not
  read/acquired, and their shadow/EEPROM/selector semantics are unresolved.
  No mode selector is exposed and no register in that block is writable.
* **Off-grid/generator modes 5/6/7:** conflicting/unresolved enums remain
  unavailable.
* **Remote start/stop `0x1104`:** documented 0/1, readable `[1]` on both.
  Software implementation is now added behind explicit `remote_on_off` opt-in
  and exact gateway rule gating, kept in collapsed Commissioning and never
  presented as independent electrical isolation. The production gateway does
  **not** yet advertise the `0x1104/1` rule (no deployment was performed), so
  opt-in remains refused; physical write/readback/recovery are unverified. See
  [remote on/off 0x1104 control](remote-on-off-0x1104-control.md).
* **SVG `0x110C`:** mask-unsupported on both devices; no request or write.

## 6. Priority E — Unbalanced Support `0x1038`

The single supervised ARI physical write (`0x1038: 1 -> 0`, FC16 length 1,
valid CRC, mask-supported, Parallel Control `0x1035=0`, on-grid state 2)
returned Modbus exception `0x04` (“slave device failure”); no value changed and
no fault latched. The strongest supported explanation is device/firmware-side
refusal or configuration-storage failure on ARI `V120005/01.36`; installer
access gating or a standby/EPS state prerequisite are plausible but
unproven. Request framing/address/width/value/grouping and transport/CRC are
ruled out. The command was not retried and is not physically commissioned.
No manufacturer-documented independent per-phase active/reactive power setpoint
was found; `0x1038` is per-phase current response for local load/zero-export
support, not a signed per-phase dispatch API. Software capability now reports
Unbalanced Support as not physically commissioned (explicit legacy scope files
remain parseable for recovery/audit compatibility; default authorization does
not expose it).

## 7. Priority F — remaining mechanism inventory

* **`0x1184/0x1185` watchdog/fallback:** documented/readable, stored `0/0`;
  action-1 and watchdog-reset conflicts unresolved; read-only, no write route.
* **`0x106A/0x106B` PCC purchase limitation:** documented RW in V1.22 and
  V1.41/V1.43, research read `[0,0]` on both, but `config_battery_mask`
  declares both unsupported; no control exposed.
* **`0x1069` PCC Power Bias:** V1.22-only ±300 W calibration, mask-unsupported,
  absent from newer tables; kept strictly read-only and must not falsify PCC
  measurements or bypass export limits.
* **`0x110C` SVG:** mask-unsupported on both; not requested, not writable.

## 8. Corrected commissioning descriptions

The capability model now distinguishes firmware/profile commissioning from
per-function physical commissioning:

* ARI commissioned/physically verified commands: `operating_mode` (`0x1110`
  {0,3}), `passive_schedule` (`0x1187/6`), `remote_power_block` for reactive Q,
  power factor target, active output limitation and active input limitation,
  and `feed_in_limit` (`0x1023/2`) as explicit-authorization opt-in.
* **Power factor target**, **active output limit** and **active input limit**
  were physically command-verified and restored on ARI Self-use on 2026-12-18
  (`[6,1000,1000,0,98]`, `[1,900,1000,0,100]`, `[1,1000,900,0,100]`, each
  restored to `[0,1000,1000,0,100]`).
* **Unbalanced Support** is explicitly **not physically commissioned**
  (`0x1038` write rejected exception `0x04`).
* **Extended Passive `0x1187/10`** remains implemented but gated/not offered;
  **feed-in limitation `0x1023/2`** is physically command-verified and restored
  on ARI Self-use on 2026-12-18 (`[1,1]` mode 1 / 100 W → `[0,0]`) and remains
  explicit opt-in; its deployed gateway rule was verified read-only.
* Labor (`V112351`/`01.08`, SOLARMAN V5) has zero commissioned physical
  commands and no write transport; it remains read-only.

## 9. Required acquisitions/commissioning steps

1. Gateway feed-in deployment is **already complete and verified read-only**
   (5 rules including exact `0x1023/2`; 34 allowlist intervals at that
   verification). A later separately reviewed read-only `0x1104/1` interval
   made 35 allowlist intervals while preserving all five write rules; the
   feed-in rule itself still needs no redeployment.
2. Fresh persisted ARI/Labor `0x1023/2` readback `[0]`/`[0]` was observed
   `2026-12-18T16:39Z`; the command path still requires the mandatory exact
   fresh gateway pre-write readback. Separately authorized ARI/Labor read-only
   FC03 of `0x110A`, `0x110B` (and separately allowlisted `0x1130/2`,
   `0x1132/2`) remains outstanding.
3. Remote on/off `0x1104/1` is implemented/gated but uncommissioned. At the
   time of the feed-in inventory no `0x1104/1` read interval or rule existed.
   A later 2026-12-18 read-only increment deployed the exact FC03 interval and
   candidate10 acquisition (fresh ARI `[1]` verified at `18:16:51Z`); the
   gateway still has no `0x1104/1` write rule. A separate owner approval is
   required to deploy that exact write rule, and then for one supervised
   `[1] -> [0]` apply → observation → exact `[1]` restoration sequence. No
   `0x1104` write permission was deployed in the feed-in increment.
3. Manufacturer/V120005 confirmation for any remaining mode-to-label map,
   `0x1024` signedness/range beyond the reviewed non-negative range,
   `0x118D`/`0x118F` sign/scope and ten-word FC16 grouping, timeout action-1/
   watchdog behavior, `0x110A` units/grouping, `0x1130–0x1135` semantics, and
   `0x1038` exception cause.
4. Separate owner authorization and supervised physical commissioning for any
   new write scope (feed-in `0x1023/2`, PF/active limits, extended Passive).
   Fresh pre-write readback, immediate readback, exact original restoration,
   and independent electrical measurements remain mandatory.

## 10. Verification

Focused synthetic tests added in `tests/test_unbalanced_support_physical.py`:
`feed_in_limit` scope parsing/bounds/rejection, two-word codec with only reviewed
modes 0/1 accepted as commands (raw mode 2/3 decode retained for evidence),
gateway rule validation, complete simulated-hardware gateway FC16 write +
immediate readback + rejection of modes 2/3/non-reviewed values + exact `[0,0]`
restoration, viewer propose/review/apply/readback/exact restore, missing-gateway
capability refusal before Apply/authorization, invalid/different-scope refusal,
and authorization opt-in plus restore-only renewal preserving the captured
feed-in original. Browser coverage verifies capability dimensions, disabled
Apply with “Gateway support unavailable”, Diagnostics technical evidence,
reviewed mode options `[0,1]`, and supported gateway apply/restore. Existing
unbalanced/schedule/remote-power/mode/authorization/recovery tests are
preserved.
