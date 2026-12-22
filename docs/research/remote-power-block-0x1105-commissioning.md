# Real-time AC power regulation 0x1105/5 commissioning readiness

Status: 2026-12-17, branch `research/external-energy-management`. The exact
contiguous five-word FC16 command `0x1105/5` is implemented in the existing
restricted physical-command framework, gateway rule validation, viewer
proposal/review/apply/restore flow, recovery/restoration and focused synthetic
tests. **No physical write, gateway/config deployment, production service
restart, authorization-file creation or Labor change was performed by this
work.** Physical acceptance and the first supervised write remain separately
authorized work.

## 1. Exact command scope and encoding

* Target: ARI `inverter_home`, `HYD 10KTL-3PH`, firmware `V120005`, protocol
  `01.36`, gateway channel `inverter_1`, slave `1`; existing owner-only gateway
  command token and existing single serial owner.
* Selected physical command: FC16, register `0x1105`, width **5** contiguous
  words `0x1105–0x1109`. `0x110A` (active limit change rate) and `0x110B`
  (reactive response time) are excluded and remain read-only/out of scope.
* Reviewed encoding (raw engineering fields in wire-address order):

| Word | Register | Field | Type / scale / reviewed bounds |
|---:|---|---|---|
| 0 | `0x1105` | `power_control_flags` | U16 flags `0..7` (only reviewed bits 0–2; higher bits never written) |
| 1 | `0x1106` | `active_export_limit_raw` | U16 ×0.1 % , raw `0..1000` = 0.0…100.0 % |
| 2 | `0x1107` | `active_import_limit_raw` | U16 ×0.1 %, raw `0..1000` = 0.0…100.0 % |
| 3 | `0x1108` | `reactive_power_setpoint_raw` | signed I16 ×0.1 %, raw `-1000..1000` = -100.0…+100.0 % |
| 4 | `0x1109` | `power_factor_setpoint_raw` | signed I16 ×0.01 p.u., raw `-100..100` = -1.00…+1.00 p.u. |

* Flag contract: bit 0 (`0x0001`) enables active export/import percentage
  limits; bit 1 (`0x0002`) enables reactive control; bit 2 (`0x0004`) selects
  reactive mode (`0` = reactive-Q target `0x1108`, `1` = PF target `0x1109`)
  and **requires bit 1**. Bits 3+ (version-dependent SVG/night bits) are
  rejected rather than guessed. Inactive-field changes are refused: active
  limits may change only while bit 0 is proposed set; reactive/PF targets may
  change only while bit 1 is set; PF target may change only in PF mode and Q
  target only in Q mode.
* Signed values are two's-complement I16 on the wire, e.g. raw `-100` is
  `0xFF9C`, raw `-95` is `0xFFA1`; negative bounds and preserved raw words are
  round-tripped without adjustment.

Evidence basis: SOFAR G3 V1.22 sheet 3 rows 611–615 and the 2021-10-14 protocol
PDF define the five fields/flags/scales; V1.17/V1.22 document contiguous remote
power-scheduling block writes; V1.43 `[Power Scheduling]` gives an FC16
`0x1105/4` example. V1.43 has a different 4-word example and unresolved
version-dependent flag bits, and exact five-word FC16 acceptance on
V120005/01.36 is **not yet physically confirmed**; that confirmation is the
purpose of supervised commissioning. `0x110A/0x110B` have conflicting
ramp/response units and lack persisted production rows, so they are not
written. The smallest contiguous reviewed block covering enable flags and the
three prioritized targets (reactive Q, PF and active import/export limits) is
chosen so untouched neighboring words remain explicit and atomically restored.

## 2. Safety, preflight and restoration contract

Every write still requires the existing short-lived owner-only authorization
file, explicit on-site/independent-shutdown/explicit-write confirmations,
exact ARI identity, exact reviewed gateway channel/endpoint/credential
separation and the existing single-owner acquisition gate (pause/drain,
fresh gateway FC03 pre-write readback, one FC16 write, immediate gateway FC03
readback, resume; no automatic retries).

Command-specific preflight for `0x1105/5` requires:

* exact `remote_power_block` authorization scope `0x1105/5 FC16` with
  per-field bounds inside the reviewed maxima above and proposed values within
  those bounds;
* `remote1_mask` declaring `0x1105–0x1109` supported (captured persisted ARI
  mask `0x000FFFFFFFFF0FFF` supports them);
* complete persisted `0x1105–0x1109` readbacks matching the session's
  immutable captured original / last-verified state (`0x110A/0x110B` are never
  required or written);
* fresh valid electrical telemetry (PCC phases/total, inverter phases/total,
  battery V/current/power/SOC/temperature, PV, DC bus, operating state),
  operating-state on-grid code `2`, no active/unmapped fault bits, complete
  supported fault-word coverage and no set BMS protection bits (existing
  unresolved BMS alarm bit 28 remains a preserved warning);
* first commissioning apply restricted to verified Self-use mode `0`; the
  manufacturer documentation describes `0x1105–0x110B` as an independent
  real-time Power Scheduling block gated by `0x1105` flags and does not state a
  Passive-mode requirement, so the first test does not combine Passive
  `Gdes`/battery bounds or `0x1038` changes. Restoration permits mode `0`/`3`
  only as needed to return the captured original mode.

Restoration writes the exact captured original five-word `0x1105–0x1109` block
**first** (flags clear remote control before any Passive schedule/mode
restoration), verified by immediate readback, then restores Passive schedule
and operating mode if those were also changed. The viewer tracks the block
with a separate remote snapshot SHA-256, `current_verified` values and audit
parameter changes. Restoration-only renewal includes the exact remote scope
(bounds equal to captured original) when the captured remote block is complete;
maximum commands become **3** only in that case (remote + schedule + mode),
preserving the existing 2-command behavior for older sessions/captures without
remote original values. The standalone recovery tool restores the remote block
first from audit-derived verified state and remains compatible with old
captures without remote fields. Existing safety protections, mandatory
electrical limits and delta capacitors remain untouched; at that earlier
commissioning increment Labor was read-only and forbidden from control. The
2026-12-21 equal-access correction supersedes that permanent restriction:
Labor is independently operator-configurable with its own firmware-specific
command profile, commissioning and guarded gateway rules, without inherited
ARI evidence or transmitted writes.

## 3. Implemented viewer and gateway surfaces

* The existing dedicated **Inverter Control** workspace (no new workspace or
  command framework) exposes one compact regulation-function selector with
  Reactive Q target, Power factor target, Active output limit and Active input
  limit controls. One **Apply AC regulation** derives the target enable flags
  (Q bit1; PF bit1+bit2; active limits bit0) while preserving unrelated
  enable bits, reads the verified current five-word block from session state,
  preserves the other setpoints and submits one reviewed five-word proposal.
  It uses the existing propose → review → apply → readback → restore flow and
  the existing authorization dialog; AC Power Regulation evidence remains
  read-only for `0x110A/0x110B` and other registers. PF/output/input are
  implemented and ready for supervised commissioning, not physically
  commissioned; see
  [ac-regulation-ui-and-extended-passive-controls](ac-regulation-ui-and-extended-passive-controls.md).
* Gateway command configuration accepts an exact reviewed
  `remote_power_block` rule (`register_address = 0x1105`, `width = 5`,
  `function_code = 16`, `field_bounds` for all five exact fields, bounds inside
  reviewed maxima). Gateway independently decodes/validates signed words, flags
  0–2 and bit-2-requires-bit-1 before any serial transmission; missing/extra
  fields, other widths/function codes, duplicate rules and out-of-bounds rules
  are rejected at config load. The existing read allowlist/token separation is
  unchanged; `0x1105/5` command access requires adding this rule to the private
  gateway configuration under separate deployment authorization.

Prepared exact gateway rule (place alongside existing reviewed rules in
`[[command.rules]]`; tokens/endpoints/serial paths stay private):

```toml
[[command.rules]]
register_address = 0x1105
width = 5
function_code = 16
field_bounds = { power_control_flags = [0, 7], active_export_limit_raw = [0, 1000], active_import_limit_raw = [0, 1000], reactive_power_setpoint_raw = [-1000, 1000], power_factor_setpoint_raw = [-100, 100] }
```

Current ARI persisted readbacks (latest successful read-only evidence):
`0x1105=[0]`, `0x1106=[1000]`, `0x1107=[1000]`, `0x1108=[0]`, `0x1109=[100]`
= flags inactive, export/import 100.0 %, Q 0.0 %, PF 1.00 p.u.; mode `0`
Self-use, on-grid state `2`, schedule `0/0/0`, timeout/action `0/0`,
Unbalanced Support `1` unchanged. These values are commissioning baseline
evidence; missing/incomplete/mismatched persisted remote readback blocks apply
rather than fabricating values. The mandatory fresh pre-write gateway FC03
readback revalidates the live five-word block before any write, so stale
persisted evidence cannot cause an unintended write. Periodic production
diagnostics do not include `0x1105–0x1109`. The later repeated-Q correction
(see `docs/interactive-physical-control.md` section 18) persists the immediate
verified gateway FC03 readback after each apply/restore and treats demonstrably
older persisted evidence as stale while still requiring fresh gateway FC03
pre-write readback; genuinely fresh persisted mismatches continue to block.
Restore the exact original block first between tests or use the separately
authorized read-only regulation probe; never edit the database to bypass
consistency checks.


## 3a. Prepared first supervised experiment (not yet authorized)

Before any authorization request, the inspected evidence supports only a tiny
reactive-power step in unchanged Self-use mode (`0x1110=0`):

* **Grid-code profile:** ARI country code raw `0x2004=0x0D00` (`3328`) is
  consistent with SOFAR country-code list entry **013-000 Austria — TOR
  Erzeuger** (13 decimal in the high byte), while safety/profile version raw
  `0x2005=1008` (`0x03F0`) remains an unresolved encoding. The SOFAR manual
  states that the selected country code controls grid monitoring/protection
  and must match the local network operator; it must not be changed. The
  inspected manual/country-code list do not define a separate Modbus reactive
  power limit for this profile, so the profile remains unchanged and the tiny
  test stays far inside the datasheet capability envelope.
* **Power base:** `0x1108` is documented as a signed I16 ×0.1 % reactive-power
  percentage (-1000..1000) with model-dependent maximum; the protocol extract
  does not explicitly define whether the percentage base is rated or maximum
  apparent power. `0x06ED` rated power is mask-unsupported and was not read.
  The HYD 5–20KTL-3PH datasheet lists HYD 10KTL-3PH rated output 10 kW, max
  apparent power 11 kVA (grid) and rated apparent power 10 kVA (backup table).
  Therefore `-1.0 %` (raw `-10`) is approximately **-100 var** at a 10 kVA
  base (about -110 var at 11 kVA); use measured `0x0486` inverter Q total to
  verify, do not assume the conversion.
* **Sign convention:** 2021 protocol/V1.22/V1.43 document `0x1108` positive as
  inverter-end leading and negative as lagging; local ARI `0x0486` sign is
  provisional/unvalidated. The proposed negative target tests the documented
  lagging direction; actual direction must be measured, not inferred.
* **Permitted range:** raw register range is -100.0..+100.0 %, but the model
  limit is unresolved and the datasheet power-factor capability is 0.8
  lagging–0.8 leading (about ±60 % reactive relative to apparent rating, i.e.
  roughly ±6.0–6.6 kvar at 10–11 kVA). The first experiment selects only
  **-1.0 % (raw -10)**, about 10× the 10 var inverter Q-total telemetry
  resolution and ~1.6 % of the previously observed ~6.2 kvar external
  capacitive reactive power, not the full prepared range.
* **Exact first command:** FC16 `0x1105/5` words `[2, 1000, 1000, 0xFFF6, 100]`
  = flags `0x0002` (reactive enable, Q mode), export 100.0 %, import 100.0 %,
  Q target -1.0 % raw -10, PF target unchanged 1.00 p.u. raw 100. All other
  fields unchanged; no mode, Passive schedule, PF mode, active limit or
  `0x110A/0x110B` change.
* **Exact restoration command:** FC16 `0x1105/5` captured original words
  `[0, 1000, 1000, 0, 100]`.
* **First authorization:** an owner-only `allowed_commands` entry can restrict
  the `remote_power_block` scope to **only** the exact original block and the
  exact reviewed target block using optional `allowed_blocks` (in addition to
  tight field bounds), with no mode/schedule/other-register scopes:

```json
{
  "kind": "remote_power_block",
  "register_address": 0x1105,
  "width": 5,
  "function_code": 16,
  "field_bounds": {
    "power_control_flags": [0, 2],
    "active_export_limit_raw": [1000, 1000],
    "active_import_limit_raw": [1000, 1000],
    "reactive_power_setpoint_raw": [-10, 0],
    "power_factor_setpoint_raw": [100, 100]
  },
  "allowed_blocks": [
    {"power_control_flags": 0, "active_export_limit_raw": 1000, "active_import_limit_raw": 1000, "reactive_power_setpoint_raw": 0, "power_factor_setpoint_raw": 100},
    {"power_control_flags": 2, "active_export_limit_raw": 1000, "active_import_limit_raw": 1000, "reactive_power_setpoint_raw": -10, "power_factor_setpoint_raw": 100}
  ]
}
```

  This scope permits only the reviewed target and exact restoration of the
  captured original block; intermediate values such as flags 2 with Q 0 or
  Q -5 are rejected before review/transmission. No authorization file is
  created until the owner explicitly approves the supervised experiment.
* **Live observation:** the existing Inverter Control live card shows Q target
  requested/verified, inverter reactive total (`0x0486`), inverter per-phase
  `|Q|est` unsigned estimates (direct per-phase Q is mask-unsupported),
  inverter P total/per phase, PCC P total/per phase, PCC Q direct status and
  per-phase `|Q|est` estimates, battery charge power, PV, DC bus, signed LOAD
  total/per phase and integrated grid import/export energy. Measure command
  acceptance/readback timing from the existing apply timing breakdown/audit,
  first subsequent persisted cycle, and inverter electrical settling from the
  timestamped live samples; matching register readback alone is not accepted
  as proof of electrical regulation.

## 4. Concrete supervised first-command procedure

No step below is authorized by this code/doc change; completed deployment and
authorization confirmations are prerequisites.

1. **Pre-check (read-only):** confirm production monitor/gateway are healthy,
   ARI mode `0` Self-use, state `2`, no active faults/BMS protection bits,
   schedule `0/0/0`, remote readbacks complete and equal the baseline above,
   and `/control` shows the `0x1105/5` scope with no active session. Confirm
   independent electrical shutdown is immediately accessible and delta
   capacitors remain permanently connected. Do not touch Labor or private
   production config/database outside the separately authorized deployment.
2. **Separately authorized deployment:** back up private gateway config;
   add the exact `0x1105/5` rule above; restart the gateway under the approved
   procedure; verify gateway status/public rules include the five-word block and
   perform only a command-endpoint **readback** of `0x1105/5` expecting
   `[0, 1000, 1000, 0, 100]`. Deploy/restart the monitor code only under
   separate authorization. No write is sent in this step.
3. **Create the short-lived owner-only authorization** (viewer dialog or
   owner-only `0600` file) with exact ARI identity, separate command token,
   short validity/session/command limits (defaults up to 30 commands / 1800 s /
   2700 s), all confirmations true, and `allowed_commands` containing
   `operating_mode 0x1110 {0,3}`, `passive_schedule 0x1187` bounds as needed,
   and exact
   `remote_power_block 0x1105/5` field bounds above. Never expose the file,
   token, serial port or gateway publicly.
4. **Open session and verify preflight:** start an authorized session in the
   existing Inverter Control workspace, open Advanced and confirm the remote
   verified line shows flags `0x0000`, Q `0 %`, PF `1 p.u.`, export `100 %`,
   import `100 %`, and the restoration preview contains exact original words
   `[0, 1000, 1000, 0, 100]`. Propose the first command below and review: it
   must be executable only with the exact scope, empty non-executable reasons
   and warnings preserved.
5. **First regulation command (recommended, one write):** select **Reactive Q
   target**, enter `-1` (`-1.0 %`, raw `-10`), verify review encodings
   `[2, 1000, 1000, 0xFFF6, 100]` (flags bit1 = reactive enable, bit2 = 0 Q
   target; export/import 100 % unchanged; PF target preserved 1.00), then press
   **Apply AC regulation** once. This is the smallest meaningful step prepared
   in section 3a; use only one reviewed command.
   Confirm immediate gateway readback equals the proposed words and the audit
   event records truthful physical transmission. Observe a brief bounded hold
   (e.g. 10–30 s; restore sooner on any unexpected condition) recording PCC
   L1/L2/L3/total, inverter AC phases/total, battery V/current/power, PV, DC
   bus and grid import versus pre-write baseline. Do not assume the negative
   sign produces a specific physical lead/lag direction until measured; do not
   claim battery charging from grid import.
6. **Restore immediately and verify:** press **Restore original configuration
   & finish** (or Restore) sending exact original `[0, 1000, 1000, 0, 100]`
   first, then any changed schedule/mode only if needed. Confirm immediate
   readback equals captured original five words, mode `0`/schedule original,
   session ends and authorization is removed. If the write is rejected or
   outcome is uncertain, do **not** retry; stop, observe fresh readback/live
   measurements, use the independent electrical shutdown if needed, and follow
   explicit reconciliation/recovery. The response itself does not prove
   physical electrical effect; record the measured result separately.
7. **Subsequent prioritized tests only after each restore to baseline:** each
   as a separate supervised command with fresh preflight/readback:
   * **PF target (not part of first authorization; only after separate review):** select Power factor, `0.95 p.u.` → proposed words
     `[6, 1000, 1000, 0, 95]` (flags bit1+bit2 = PF mode; Q preserved 0;
     export/import 100 %; PF raw 95).
   * **Active input limit (not part of first authorization; only after separate review):** select Active input limit, `50 %` → proposed words
     `[1, 1000, 500, 0, 100]` (flags bit0 active limits; export 100 %; import
     raw 500; Q/PF preserved original). This is an aggregate inverter AC input
     percentage limit, not a PCC-watt target and not a battery-charge command.
   Restore exact original after every test; never combine with Passive
   schedule/battery bounds or Unbalanced Support in the first commissioning
   scope.

## 5. Verification and open evidence gaps

Synthetic/offline coverage (`tests/test_unbalanced_support_physical.py`,
`tests/test_interactive_control_browser.py`, `tests/test_control_recovery.py`)
covers exact scope parsing/encoding/decoding, signed I16 round-trip, flag
constraints, gateway config/rule rejection and endpoint readback/FC16
write/readback/rejection, viewer Q/PF/import proposal/apply/restore with
readback and audit, inactive-field/mode/preflight refusal, restoration-only
renewal with exact remote scope and 3-command budget, standalone recovery
restoring the remote block first from audit-derived state, and browser flow in
the existing workspace. Existing assertions for scalar mode, six-word schedule,
gateway, interactive, recovery and browser tests remain passing.

Open items requiring manufacturer/supervised evidence: exact V120005/01.36
five-word FC16 acceptance and readback behavior; electrical sign/direction and
aggregate limit behavior; interaction/precedence with Self-use, Passive,
feed-in limitation and Unbalanced Support; volatility/persistence across
inverter restarts; version-dependent flags 3+ and read-only `0x110A/0x110B`
definitions. No additional physical write is authorized or transmitted by this
update.

## §9.27 static firmware/SVG addendum (2026-12-22)

Static V120005 (2025-04-14/2026-05-07 BDU identical) and V112351 analysis
confirmed the ARM `0x1105` handler (V120 `0x238FC` / V112 `0x22370`) accepts
contiguous starts in `0x1105…0x110B`, width 1…7, snapshots/forwards the seven
words to DM via proto-2 `0x80/sub2`, restores old values and returns exception
4 on handshake failure, with **no ARM bitmask/range validation and no NVM write
observed**. The inspected DM handler (V120 `0x8FF66` / V112 `0x8F571`) scales
the seven fields but consumes **only flags bits 0 (active), 1 (reactive) and 2
(reactive mode)** via `0x92463`/`0x87770` (V112 `0x91CF4`/`0x87793`), writing
RAM page `0x253@00/02/3C`, `0x24E@17` and shadows (V112 `0x35B`/`0x356`).
**Bits 3, 4, 5 and 8 are not referenced in this inspected DM path**; complete
hidden-consumer search is not exhaustive and downstream physical effect remains
unresolved. `0x110C` SVG fixed reactive setting is mask-unsupported on both
devices. Generic V1.22/V1.41/V1.43 SVG/night definitions therefore do **not**
establish V120005/V112351 SVG support: no accepted/consumed SVG path was found,
zero-PV/battery/grid/grid-code behavior is unproven, and bits 3+ must never be
written. The existing reviewed five-word command (flags bits 0–2) remains the
only allowed path; no physical commissioning of SVG bits is authorized.

Manual 2026-12-22 experiments additionally observed (SOFAR-reported, not
independent): zero-PV Self-use PF/Q raw writes (`flags 6/7`) produced reported
reactive/PF shifts without a clean active-grid control axis; active limit raw
`0/10` with flags 7 did not zero ~60–70 W inverter output in that state
(semantics/priority unresolved); `feed-in [1,0]` changed self-use dispatch with
PV 0 but mode-1/limit-0 semantics remain unresolved. See §9.27 latest
experiments report.
