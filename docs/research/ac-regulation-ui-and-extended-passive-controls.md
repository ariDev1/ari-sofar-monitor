# Complete AC regulation controls and explicit ten-word Passive scheduling

Status: 2026-12-18, branch `research/external-energy-management`, development
baseline `438818c`. **No physical Modbus write, gateway/config deployment,
production service restart, authorization-file creation or Labor change was
performed by this increment.** Supervised physical commissioning remains
separately authorized work.

## 1. Real-time AC power regulation `0x1105/5`

The existing compact Inverter Control panel now exposes all four reviewed
functions in the existing five-word `0x1105/5` block through one regulation
function selector and one explicit Apply:

| Function | Target register | Flags written | UI behaviour |
|---|---|---|---|
| Reactive Q target | `0x1108` signed I16 ×0.1 % | bit1 set, bit2 clear; bit0 preserved | commissioned; unchanged 0.1 % steps / fine slider |
| Power factor target | `0x1109` signed I16 ×0.01 p.u. | bit1 + bit2 set; bit0 preserved | selectable, verified value, explicit Apply |
| Active output limit | `0x1106` U16 ×0.1 % | bit0 set; reactive/PF mode bits preserved | selectable, verified value, explicit Apply |
| Active input limit | `0x1107` U16 ×0.1 % | bit0 set; reactive/PF mode bits preserved | selectable, verified value, explicit Apply |

Every Apply still uses the single reviewed `remote_power_block` scope and
gateway rule, proposes the complete five-word block preserving unrelated
words, validates mutual exclusion (PF mode requires bit1; only one of Q/PF is
selected), runs command-specific preflight (fresh telemetry/fault/BMS/mask
checks, Self-use/on-grid commissioning restriction, authorization bounds),
performs one FC16 write plus immediate gateway FC03 readback, and restores the
exact captured original five-word block first. The UI marks Q as physically
commissioned and PF/active limits as implemented/ready for supervised
commissioning, not physically commissioned.

## 2. Explicit ten-word Passive scheduling `0x1187/10`

The functioning six-word path `0x1187/6` (Gdes/Blo/Bup) is unchanged and
remains the default. An additional, separately authorized scope kind
`passive_schedule_extended` (`register_address=0x1187`, `width=10`,
`function_code=16`) implements the V1.41/V1.43 five-field block atomically:

* Fields: `gdes_w` `0x1187/2`, `blo_w` `0x1189/2`, `bup_w` `0x118B/2`,
  `allowed_feed_in_w` `0x118D/2`, `allowed_grid_import_w` `0x118F/2`; all
  high-word-first signed I32 W, bounds reviewed ±500 W with `Blo <= Bup`.
* Gateway config accepts an exact ten-word rule with per-field bounds, decodes
  all five signed I32 fields and rejects missing/extra fields, out-of-bounds
  values or `Blo > Bup` before serial transmission. The same session,
  preflight, single-owner gate, write-then-immediate-readback, audit and
  restore contracts apply.
* Session captures all five original values, tracks verified values, marks the
  session as extended-scheduled, restores exact original ten words before
  restoring Passive/Self-use mode, and includes the exact ten-word scope in
  restoration-only renewal. Standalone recovery derives ten-word readbacks from
  the audit chain and supports the extended restoration path for new captures;
  legacy captures stay six-word.
* The authorization UI offers the ten-word extended scope only when the
  backend contract matches and both physical semantics and deployed gateway
  rule capability are explicitly verified; by default and in current
  production it is not offered (see
  [authorization-contract-regression](authorization-contract-regression.md)).
  The compact extended subsection appears only in Passive mode and only when
  the active authorization explicitly includes the ten-word scope. Its status
  is **implemented · not offered for authorization until semantics/gateway
  capability are verified; not physically commissioned**, and preserves the
  revision conflict warning:
  V1.41/V1.43 label `0x118D` allowed feed-in and `0x118F` allowed grid import as
  signed I32 W (+ import / − export), while 2021 `Gdzup`/`Gdzlo` and community
  usage conflict on direction/upper-lower bound roles. Raw signed values are
  written/read back exactly as entered; physical sign/scope acceptance and
  ten-word FC16 grouping on `V120005/01.36` require supervised measurement.
* The authorization dialog offers an explicit opt-in (default off) to include
  the ten-word scope; default authorizations remain exact `{operating_mode,
  passive_schedule, remote_power_block}` and do not broaden permissions.

## 3. Remaining manufacturer functions — exact blockers

These are intentionally not exposed as executable writes because evidence is
insufficient or the device rejected the write; preserving them read-only is a
contract, not an interface omission:

* `0x110A` active ramp / `0x110B` reactive response: unit conflict for
  `0x110A` (`%` vs `Pn/min`), missing current persisted rows for both, and
  unresolved grouping (separate vs `0x1105/7`); read-only research until fresh
  read-only acquisition and manufacturer confirmation.
* `0x1184`/`0x1185` Passive timeout/action: action `1` semantics conflict
  (restore previous mode vs hold last state) and watchdog refresh/fallback
  physics unverified; timeout remains stored `0/0` in reviewed experiments.
* `0x1023`/`0x1024` feed-in limitation: now implemented as explicit opt-in
  two-word `feed_in_limit` scope with non-negative 100 W steps within signed-safe
  raw `0..32767`; mode 2/3 and manual-label mapping conflicts remain, and it is
  not physically commissioned; `0x1038` Unbalanced Support was physically
  rejected once with exception `0x04`, is not physically commissioned and must
  not be retried blindly; `0x106A`/`0x106B` PCC purchase are mask-declared
  unsupported; `0x1069` PCC bias remains read-only calibration.
* Peak Shaving/TOU/timed modes: `0x1130`/`0x1132` have no persisted physical
  readback and `0x1134`/`0x1135` are mask-unsupported; TOU/timed rule blocks
  are unread. The mode selector therefore keeps these disabled/unavailable.
* Remote on/off `0x1104`: readable `[1]` and documented `0/1`, but no reviewed
  physical command route is enabled; it would never be presented as independent
  electrical isolation.

## 4. Verification

Focused synthetic/offline coverage added:

* `tests/test_interactive_control_browser.py`: complete PF, active output,
  active input and Q selection/apply/readback with preserved mode flags, plus
  opt-in ten-word Passive schedule application, readback and ordered
  restoration in the existing panel.
* `tests/test_unbalanced_support_physical.py`: exact ten-word extended scope
  validation/encoding/apply/readback/restoration and restore-only renewal
  preserving extended original values; gateway exact ten-word config/endpoint
  acceptance and rejection.
* Existing six-word schedule, remote-power, gateway, recovery, interactive and
  browser assertions were preserved.

## §9.27 firmware-status addendum (2026-12-22)

Static V120005/V112351 verification found no readback fill or write handler for
`0x118D/0x118F` or `0x1191–0x11A9`; readback returns zero-buffer residue beyond
`0x118C`. Only `0x1184/2`, `0x1187/6` and `0x1189/4` are accepted Passive
write starts; Passive Gdes/Blo/Bup are RAM-only, with no firmware range/order
validation. The ten-word `passive_schedule_extended` UI/scope remains
implemented but **not offered in production, not physically commissioned and
unsupported by the inspected target firmware**; it must not be broadened or
treated as an available production capability. The firmware's real TOU/timed
handlers `0x1111`/`0x1120` are separate from the absent Passive scheduler.
SVG bits 3–5/8 are not consumed in the inspected DM `0x1105` path; see
[passive-mode-registers](passive-mode-registers.md) §9.27 and
[remote-power-block-0x1105-commissioning](remote-power-block-0x1105-commissioning.md)
§9.27. No physical writes were authorized or performed by this addendum.
