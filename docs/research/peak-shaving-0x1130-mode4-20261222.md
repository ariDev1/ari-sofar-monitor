# Peak Shaving (0x1110=4) and 0x1130/4 thresholds — §9.28 verification, implementation and commissioning gate (2026-12-22)

> **2026-12-23 update:** §15 records the deployed Labor mode-only support and
> physical Labor V112351 mode-3/0/4/schedule transitions and restoration. No
> physical `0x1130/4` threshold write or synchronized threshold readback was
> performed. Earlier "PHYSICAL — none established" statements describe the
> original 2026-12-22 preparation state.

Status: read-only static firmware/manual review + offline implementation and
virtual-bench validation. **No physical threshold write, mode-4 activation,
gateway/config change, service restart, deployment or firmware change was
performed.** Physical Peak Shaving threshold writes remain unavailable pending
a separate documented operator decision.

Evidence classes used throughout:

- **DOC** — manufacturer 2021/V1.22/V1.41/V1.43/HYD V13.2 documents (not proof
  of installed behaviour).
- **STAT** — independent static disassembly of private V120005/V112351
  `ESHV_ARM.bin` / `ESHV_DS.bin` (binaries remain outside Git).
- **READ** — persisted FC03 values preserved in private evidence (both sites
  last read `0x1130/4 = [0,0,0,0]`).
- **OFFLINE** — deterministic offline model / virtual bench / synthetic tests.
- **PHYSICAL** — real inverter behaviour: **none established for Peak Shaving.**

## 1. Firmware addresses, handler semantics and corrected preliminary claims

ARM raw file offsets map to runtime addresses at `file + 0x8000`; earlier notes
mixed the conventions. Exact handler locations verified:

| Build | Peak threshold handler | Runtime mapped | Mode-4 runtime builder | Runtime mapped |
|---|---:|---:|---:|---:|
| V120005 | file `0x23744` | `0x2B744` | file `0x2D850` | `0x35850` |
| V112351 | file `0x221C4` | `0x2A1C4` | file `0x2C9E8` | `0x349E8` |

The Mode-4 dispatch/switch addresses cited earlier as `0x3D798`/`0x3D886`
(V120) and `0x3D844`/`0x3D88C` (V112) are the runtime-mapped views of file
`0x35798`/`0x35886` and `0x35844`/`0x3588C`.

**Correction to the preliminary precondition finding (STAT):** the check at
`[0x4001880+0x68] == 1` and `[0x4001880+0x6A] == 0` (V120 base
`0x04001880`, V112 base `0x04002EB0`) is **not a required precondition**.
When true it branches to `mov r0, #1; return` (modbus status/exception 1)
before checking address/width. The default Parallel record `[0, 1, 0]`
fails that comparison and proceeds. The two halfwords are fields of the
three-word `0x1035` Parallel Control record (`0x40018E8` / `0x04002F18`,
persisted NVM `0x948`/`0x2948`), not a Peak-only enable. Passive and mode
handlers contain the same refusal branch. The exact semantic meaning of the
Parallel fields `(p0=1,p1=0)` remains inferential; the rejection direction is
deterministic.

Peak `0x1130/4` handler sequence (STAT):

1. Common Parallel refusal branch above.
2. Address must be exact `0x1130` (else status 2); width must be exact `4`
   (else status 3). Individual `0x1130/2` or `0x1132/2` writes are rejected.
3. Read helper copies four words; decode two **high-word-first U32** values
   `threshold1` (`0x1130/2`) and `threshold2` (`0x1132/2`).
4. Both builds reject either value `> 0x9FE98` (655000) with status 3.
   **V120005 additionally rejects either value `< 0x64` (100) with status 3;
   V112351 has no minimum check.**
5. Values are stored to RAM immediately (`0x20001084/+4` V120,
   `0x04000080/+4` V112).
6. A fixed symmetric limit is selected from state byte `0x04000388` (V120) /
   `0x040005DA` (V112): `0x20→±20000 W`, `0x15→±15000 W`, `0x10→±10000 W`.
   Unrecognized state bytes leave the stack limit variables uninitialized and
   are consumed as-is (STAT hazard).
7. Immediate runtime record at `0x4000C74` (V120) / `0x2000BCA8` (V112) is
   populated **and sent** as a 20-byte `B2/00` payload:
   `[Bup=+fixed_limit, Blo=-fixed_limit, Gdes=0, P4=threshold2, P5=+threshold1]`.
8. Only after ACK success are both U32 values persisted to redundant NVM at
   `0xB30` and `0x2B30`. ACK failure returns exception 4 while RAM and the
   runtime record remain changed and NVM remains old (partial-state hazard).
9. The handler is mode-independent: it sends the immediate frame in any mode,
   including Self-use/Passive/Mode-4.

Mode-4 runtime builder (STAT):

- Calls Pmax helper V120 `0x4875C` / V112 `0x46534` (base table value +0x30;
  reads voltage-like halfword `0x20017EB8+2` / `0x0400331C+2`; if `< 0x6A4`
  (1700) computes truncating `(base/10)*word/230`, else returns base).
- Writes runtime record `[Bup=+Pmax, Blo=-Pmax, Gdes=0]`; updates
  `P4=+threshold2` and `P5=-threshold1` **only when each differs from the
  existing runtime record**; sets dirty byte `0x20001054`/`0x04000060=1`
  only when P4 or P5 changed. Dispatcher sends `B2/00` only when dirty=1.
- Thus the immediate write frame's **positive P5** conflicts with the Mode-4
  runtime builder's **negative P5**, and fixed ±10/15/20 kW limits conflict
  with model-scaled Pmax. An immediate threshold write while Mode-4 is active
  can overwrite the correct runtime frame without setting dirty, leaving the
  conflicting frame until another handler re-dirties. This is why the backend
  enforces ordering: configure thresholds in verified Self-use (0) before
  entering Mode-4; never write thresholds in Mode-4; restore original mode
  before restoring thresholds.

DS consumption (STAT; existing verified model `research/models/simulate_ds_passive.py`):

- B2 parser handles `0x1130` outputs as `0x3C6@06=P4` and `0x3C6@08=P5`;
  P4 clamps `[0,88000]` (V120 `0x8C612` / V112 `0x8DCA0`), P5 stored raw.
- Strict threshold branches use `P4 > 100` and `P5 < -100` (exactly 100 or
  -100 does not engage the target branch). V120 requires >600 passes for both
  target branches; V112 applies `r1 > 0 && P4 > 100` immediately and requires
  >600 passes for `r1 < 0 && P5 < -100`. Hysteresis margins ±200 surround the
  mode-flag branch; filters/slew/saturation remain as modelled in §9.14.
- Immediate `P5=+threshold1` can satisfy the positive `P4=threshold2` branch
  but cannot engage the negative `P5<-100` branch; Mode-4 runtime
  `P5=-threshold1` can engage the negative branch after dwell.

## 2. Manufacturer documents and range/mask decisions

- **HYD user manual V13.2 §7.3.5** (English/German) documents Peak Shaving only
  as limiting maximum **purchased** grid power; excess import starts battery
  discharge to stabilise system power at the set value. It does **not**
  document grid export, grid-charge enable or backup SOC fields.
- **2021 protocol** names `0x1130` `Peak_Shaving_Discharge_Threshold` and
  `0x1132` `Peak_Shaving_Charge_Threshold`, while describing upper purchase /
  sell limits — a name/direction conflict.
- **V1.41/V1.43 §5.10** name `0x1130/2` max grid import power and `0x1132/2`
  max grid export power, both U32 W `[100,65535]`, plus `0x1134/1` grid-charge
  enable and `0x1135/1` backup SOC `[20,100]%` (absent from 2021).
- Remote1 mask on both ARI and Labor supports offsets 48–51
  (`0x1130–0x1133`) and declares `0x1134`/`0x1135` **unsupported**; never
  requested or exposed.
- **Manufacturer-safe write/UI range is 100..65535 W per threshold**, not the
  firmware internal upper comparison `655000 W`. `0x1134`/`0x1135` are never
  exposed. (The earlier neutral direction labels are superseded by the static
  reconciliation and Viewer Import/Export labels in §9.30 below.)

## 3. Exact restoration feasibility for both sites

Latest preserved snapshots through 2026-12-22 show both ARI (`inverter_home`,
V120005) and Labor (`inverter_lab`, V112351) persisted `0x1130/4 =
[0,0,0,0]` W. This equals the earlier 2026-12-18 readback.

- **V120005:** handler rejects any threshold `<100 W`; no documented mechanism
  writes 0 to the stored threshold fields. Mode 0 clears runtime P4/P5 only;
  NVM `0xB30/0x2B30` persists. Therefore after a threshold change exact
  threshold restoration is **impossible through the documented handler**.
- **V112351:** handler structurally accepts 0 (no minimum), but 0 is outside
  the documented active range `[100,65535] W`; zero/disable semantics and the
  manufacturer-intended way to return an unconfigured site to `[0,0,0,0]` are
  not established. A zero write also sends the immediate fixed-limit frame and
  persists NVM. Treating 0 as a neutral restore is not proven.
- **Classification (never report B/C as exact):**
  - **A** — exact mode + thresholds: original thresholds within the documented
    writable range and handler accepts them; restore original mode first, then
    write exact four-word block.
  - **B** — mode restored, persistent threshold change remains (not exact):
    possible on V120 by mode-only return to Self-use while changed thresholds
    persist in NVM/runtime traffic.
  - **C** — exact restoration not established: both current sites' observed
    original `[0,0,0,0]` satisfy C for full mode+threshold restoration after a
    threshold write. Mode-only restoration with no threshold change preserves
    original thresholds exactly, but is not full permission to make persistent
    threshold changes.

**Consequence:** full UI/backend/offline/virtual-bench implementation is
present, but the production manager keeps
`allow_peak_shaving_threshold_writes = False` by default. Reviews/apply are
refused with explicit blockers
(`peak_shaving_threshold_writes_unavailable_pending_operator_decision`,
`peak_shaving_threshold_restoration_not_established`); no physical write is
transmitted. A separate documented operator decision and an exact restoration
procedure are prerequisites before enabling any persistent threshold write.
No factory reset, undocumented command, unsupported value or firmware
modification is proposed.

## 4. Implemented command group and Viewer contract

- **Backend:** declarative `peak_shaving_thresholds` command/function in
  `capabilities.py`, `peak_shaving_thresholds` policy/codec/scope in
  `command/unbalanced_support.py`, one atomic FC16 `0x1130/4` block, high-word-
  first U32 encoding, manufacturer-safe bounds `[100,65535]`, preflight/readback
  persistence, audit/restore/recovery integration, mode/threshold ordering and a
  default-off persistent-write gate. `0x1134/0x1135` are never exposed. No
  gateway allowlist/deployment or production configuration was changed; the
  deployed gateway intentionally has no `0x1130/4` rule.
- **Viewer (§9.28; compact table supersedes the initial area in §8):**
  existing mode selector now offers Peak Shaving (4). Selecting it
  never transmits. A compact neutral area shows current/proposed Threshold 1
  (`0x1130/2`) and Threshold 2 (`0x1132/2`) in W, validated 100..65535 W bounds,
  direction/sign warning (labels superseded to Import/Export limits in §9.30),
  current verified mode,
  NVM persistence/restoration-class text, ordering note, `Apply settings` and
  existing `Restore & finish`. The Passive Gdes/Blo/Bup editor is hidden while
  Peak Shaving is selected. Charts/telemetry/no-extra-polling/no Emonio/no
  presets/no redesign are preserved.
- **Physical availability:** mode 4 is selectable/preparable only; gate,
  commissioning evidence and gateway rule remain absent. Apply settings is
  disabled with the explicit reason in production.

## 5. Offline simulator and validation results

`research/models/simulate_peak_shaving.py` (standard library; evidence classes
math/static/reported/physical kept separate) covers boundary values
`0/50/99/100/101/110/150/200/300/400 W`, high-word-first encoding, V120 vs
V112 handler range differences, immediate vs runtime frames, Pmax voltage
scaling, persistence/partial ACK failure, dirty dispatch, mode-0 restore, DS
strict >100/<-100 boundaries, 600-pass dwell/filter behavior, P4/P5 sign
explanation, exact vs saturated/infeasible objectives and A/B/C restoration.

Key results:

- V120 rejects 0/50/99 W and >655000 W (exception 3); V112 accepts 0/50/99 W
  but both reject >655000; all `<100` or `>65535` are outside manufacturer-
  safe range. 100 W is strict-boundary non-engaging; 101 W engages after 601
  passes (V120) or immediately for V112 positive P4 branch; negative P5 branch
  requires 601 passes on both.
- Immediate frame for thresholds 100/200 → `P4=200`, `P5=+100`, Bup/Blo
  `+20000/-20000` (state 0x20); Mode-4 runtime for RAM 100/200 with Pmax
  15000 → `P4=200`, `P5=-100`, Bup/Blo `+15000/-15000`.
- ACK failure leaves RAM/runtime changed and NVM unchanged; Mode 0 clears
  runtime P4/P5 without changing NVM. Unknown state byte yields null limits.
- Both sites' observed `[0,0,0,0]` classify C (not established); valid original
  500/600 classifies A; mode-only after threshold change is B (not exact).
- Synthetic objective example: limit 200 W, load 400 W, PV 250 W, battery
  discharge 300 W → exact 150 W import (feasible); limit 50 W, load 1000 W,
  battery max 200 W → 750 W residual (infeasible/saturated).

## 6. Virtual-bench and regression coverage

New/updated offline tests:

- `research/models/test_peak_shaving_invariants.py` — invariant tests
  (boundary sweep, codec/frames/Pmax, DS dwell/branches, objectives,
  restoration classes, LCD editor open/seed/input/confirm); included in
  `research/verify_research.sh`.
- `tests/test_peak_shaving_control.py` — codec/scope/gateway validation,
  virtual bench atomic block/firmware range (V120/V112), Viewer state/
  neutral labels/restoration C, default-off physical write gate, enabled
  synthetic apply/readback/persist/audit/ordered restore, original-zero and
  mode-3/4 ordering refusals, readback-mismatch uncertain-write reconciliation,
  timeout uncertain no-retry, expired authorization fail-closed, fault/BMS/
  stale measurement blockers, budget reservation. All synthetic; no hardware.
- `tests/test_peak_shaving_browser.py` — compact responsive UI, dropdown
  selection never transmits, Passive editor hidden while Peak Shaving selected,
  neutral labels/bounds/restoration text, disabled Apply with reason, existing
  restore/manual controls and presets-absent preservation.
- Existing targeted tests (operating modes, control profiles, multidevice
  control, interactive control/browser, capability completion, physical control)
  run with intentional assertion updates for newly available mode 4 option and
  commissioning-list count.

## 7. Physical commissioning readiness and remaining decisions

**Not ready for physical commissioning.** Remaining decisions/evidence needed:

1. Documented operator decision explicitly authorizing persistent threshold
   changes (separate from display/proposal preparation).
2. Exact restoration procedure for the observed `[0,0,0,0]` original on
   V120005 and V112351 (manufacturer confirmation whether 0 disables/clears or
   a documented reset/repair path exists); without it, no threshold change is
   permitted.
3. Manufacturer clarification of 2021 `Discharge/Charge` vs V1.41/V1.43
   `max import/export` names/directions and why V112 accepts `<100 W`.
4. Gateway/allowlist/config review and explicit deployment only if separately
   authorized; not changed here.
5. Supervised physical test plan with independent electrical shutdown, BMS/
   fault/freshness safety, readback/restoration verification, mode/threshold
   ordering validation, and confirmation of actual grid/battery response plus
   DC-bus/capacitor interaction. No physical claim is made by this report.


## 8. §9.29 LCD editor verification, compact Viewer table and commissioning decision (2026-12-22)

Status: read-only static V120005/V112351 verification, compact Viewer
redesign, offline LCD model invariants and browser/regression tests. No
physical write, mode-4 activation, gateway/config change, deployment or
firmware change was performed. Physical threshold writes remain disabled.

### 8.1 Verified LCD editor addresses and behaviour

The 2026-12-19 operator LCD photograph (private evidence, outside Git) shows
`Peak Shaving` and `Priority Buy power  000.1kW`. The preliminary mapped
addresses were independently checked against both ARM images. File offsets map
to runtime addresses at `file + 0x8000`:

| Item | V120005 mapped (file) | V112351 mapped (file) | Verification |
|---|---:|---:|---|
| LCD threshold editor init body | `0x1A43C` (`0x1243C`) | `0x19DE8` (`0x11DE8`) | Confirmed: copies stored threshold1 to editor word 0 and forces editor word 1 to `0x64` (100 W) |
| First field input setup | `0x1BE8C` (`0x13E8C`) | `0x1B8F0` (`0x138F0`) | Confirmed: displays editor word 0 divided by 100 |
| Second field input setup | `0x1BF00` (`0x13F00`) | `0x1B960` (`0x13960`) | Additional verified setup path: displays editor word 1 divided by 100 |
| Input conversion callback | `0x1BE44` (`0x13E44`) | `0x1B8A4` (`0x138A4`) | Confirmed: multiplies entered step value by 100 W and stores into editor word by field index |
| Confirmation callback | `0x1A390` (`0x12390`) | `0x19D3C` (`0x11D3C`; copy body at `0x19D46`/`0x11D46`) | Confirmed: copies both editor words to threshold RAM, then calls shared mode-apply/save dispatcher with value 4 |
| Shared mode-apply/NVM save dispatcher | `0x167F8` (`0xE7F8`) | `0x169A0` (`0xE9A0`) | Confirmed: case 4 writes eight threshold bytes to NVM `0xB30` and `0x2B30`, records mode 4 and calls mode activation; same dispatcher is called by the `0x1110` mode handler, not by the Modbus `0x1130/4` immediate handler |

Corrections to the preliminary address list: V112 confirmation callback entry
is `0x19D3C` (the cited `0x19D46` is inside that callback); both builds also
have the verified second-field setup (`0x1BF00` / `0x1B960`), and the
`0x167F8`/`0x169A0` routine is the shared mode-apply/save dispatcher rather
than a threshold-only persistence helper.

Behaviour established from the two builds:

1. **Opening the editor does not save anything.** Init copies stored
   threshold1 (RAM `0x20001084` V120 / `0x04000080` V112) into editor word 0
   (`base+8`) and unconditionally writes 100 W into editor word 1 (`base+0xC`).
   RAM thresholds and NVM remain unchanged until confirmation.
2. **Display resolution is 0.1 kW.** Each field displays its editor word
   divided by 100 as a 0.1 kW step value; the input callback multiplies the
   step value by 100 W and stores it back. Thus `000.1 kW` represents the
   100 W word seeded into editor word 1.
3. **Why the photograph shows 0.1 kW while Modbus reads `[0,0]`.** With stored
   thresholds `[0,0]`, an unedited second field displays the editor's seeded
   100 W (`000.1 kW`), not a persisted register value. The stored Modbus block
   remains `[0,0,0,0]` until the operator confirms. If the operator confirms
   without editing that field, both editor words are copied to threshold RAM
   and persisted to NVM, silently changing the stored pair to
   `[stored_threshold1, 100]` and selecting mode 4.
4. **LCD confirmation is a mode-4 configuration change.** It invokes the same
   dispatcher used by the `0x1110` mode handler, writes the eight threshold
   bytes to NVM `0xB30`/`0x2B30`, records mode 4 and calls the activation
   helper. It is distinct from the Modbus `0x1130/4` immediate fixed-limit
   frame path.
5. **LCD labels do not resolve the register semantics conflict.** Both
   `Priority Sell power` and `Priority Buy power` strings and two edit fields
   exist, but the static label-to-register mapping is not proven against the
   conflicting 2021 `Discharge/Charge` and V1.41/V1.43 max import/export
   names. The Viewer therefore keeps neutral `Threshold 1`/`Threshold 2`
   labels and place this mapping discussion in Technical details.

### 8.2 Restoration and operator-decision consequence

The LCD evidence strengthens the §9.28 restoration finding:

- **Exact restoration** of both sites' observed original `[0,0,0,0]` remains
  class **C** (not established). V120005 rejects thresholds `<100 W`; no
  documented handler/clear path to write 0 was found; V112351 structurally
  accepts 0 but its zero/disable semantics and intended unconfigured restore
  remain unproven. The LCD editor uses 0.1 kW steps and seeds a 100 W default,
  so it is not a documented zero/disable restoration path either.
- **Returning only to Self-use (mode 0)** clears runtime P4/P5 but leaves
  changed thresholds in NVM: this is class **B**, mode restored but persistent
  threshold change remains, never exact restoration. An untouched LCD open
  followed by confirm can itself create that persistent change by writing the
  100 W seed.
- **Documented operator acceptance** is viable only as an explicit acceptance
  of a *non-exact persistent change*: the operator must acknowledge that after
  a threshold change or LCD confirmation, restoring Self-use leaves changed
  NVM thresholds (including any seeded 100 W value), that exact `[0,0]`
  restoration is not available through documented software paths, and that the
  changed thresholds may affect later mode-4 operation until a manufacturer
  clear/reset procedure is established. It is not a substitute for exact
  restoration and does not satisfy the current default-off software gate by
  itself. Enabling any physical persistence path still requires a separate
  documented decision, gateway rule/deployment authorization, updated
  restoration policy and supervised test plan.
- **Supervised commissioning caution:** do not enter/confirm the local LCD
  Peak Shaving page during software commissioning unless that persistent
  change and mode-4 selection are explicitly intended; confirmation persists
  the editor values and selects mode 4 independently of the Viewer.

If exact restoration is mandatory, physical commissioning remains blocked
pending manufacturer-confirmed zero/clear semantics or a documented reset
procedure for both builds. If the owner chooses to accept non-exact persistent
state, the exact decision required is: authorize persistent `0x1130/4`
threshold changes on the named device/firmware, accept that return to Self-use
leaves changed NVM thresholds and that observed `[0,0,0,0]` cannot be restored
exactly, and separately authorize the gateway/config deployment and supervised
test plan.

### 8.3 Compact Viewer redesign and tests

The Peak Shaving area in the operating-mode card now matches the compact
Passive layout: a `Peak Shaving` heading with concise commissioning status, a
three-column `Setting / Current / Proposed` table with `Threshold 1` and
`Threshold 2` rows (`0 W` current, compact `[100]` W proposed inputs), one-line
persistent-configuration warning, `Apply settings`, inline plain-language
validation/disabled reason, and a collapsed **Technical details** disclosure.
Register addresses, atomic block/high-word-first encoding, 100..65535 W range,
protocol/direction conflict, NVM addresses, firmware immediate-vs-runtime
explanations, restoration class (readable label, not raw identifier), ordering
rules and LCD editor behaviour were moved into Technical details. Raw internal
status identifiers are not displayed. All existing manual controls, Theme
support, absence of removed presets, Passive editor behavior and no-transmit
dropdown selection are preserved.

Validation added/updated:

- `research/models/simulate_peak_shaving.py` + `test_peak_shaving_invariants.py` — LCD editor open/seed/input/confirm model and supplied step tests (13 invariant tests total).
- `tests/test_peak_shaving_browser.py` — compact table columns/rows/default
  100 W inputs, one-line warning, collapsed/expanded Technical details, edit
  and inline validation, plain-language disabled reason, no transmit on
  dropdown/edit, preserved manual/restore controls, presets absence, full
  (1440), half-screen beside Emonio Viewer (960), 720 and 390 widths across
  Dark/Light/Instrument themes, no page/table horizontal overflow.
- Existing `tests/test_peak_shaving_control.py` virtual Modbus bench and gate/
  restoration/apply/restore tests retained unchanged.


## 9. §9.30 Classification-B ARI commissioning preparation and direction reconciliation (2026-12-22)

Status: operator accepted persistent Peak Shaving threshold configuration on
ARI (`inverter_home`, `V120005`, protocol `01.36`) under restoration
classification **B**, with explicit understanding that captured original
`[0,0]` thresholds may not be recoverable and that returning to Self-use/
original mode leaves configured thresholds stored. Code/configuration/viewer/
recovery preparation and offline/virtual-bench validation were completed.
**No physical inverter command was transmitted, no live Omarchy gateway file
or service was modified/restarted, production `config.toml` was not modified,
no production service was restarted, and no production authorization file was
created automatically.**

### 9.1 Classification-B semantics and per-device acceptance

- Per-device configuration fields (never inherited across devices):
  `control_peak_shaving_persistent_configuration_accepted = true` and non-empty
  `control_peak_shaving_decision_reference` under `[devices.control]` (or flat
  `control_*`). Validation requires control enabled and
  `peak_shaving_thresholds` in that device's commissioned commands.
- When acceptance is configured on a device **and** captured original
  thresholds are outside manufacturer-safe `100..65535` W (ARI observed
  `[0,0]`), threshold apply is permitted under B; restore restores the captured
  original operating mode only, intentionally retains configured persistent
  thresholds, performs **no** `0x1130/4` write, excludes retained thresholds
  from restoration differences/end-session checks and recovery threshold
  scopes/steps, and preserves original values in session/recovery/audit history
  with explicit `persistent_peak_shaving_thresholds_retained` events.
- Valid captured originals retain the existing classification **A** exact
  restore path (original mode then exact thresholds). Without device acceptance,
  invalid originals remain refused under **C**
  (`peak_shaving_threshold_writes_unavailable_pending_operator_decision`,
  `peak_shaving_threshold_restoration_not_established`). Acceptance never
  affects Labor; its observed `[0,0]` remains C/default-disabled.
- Threshold writes still require verified Self-use mode 0, fresh electrical/
  fault/BMS protections, active exact `peak_shaving_thresholds` authorization
  scope, deployed gateway `0x1130/4` rule and readback verification. Persistent
  NVM configuration is explicitly distinguished from temporary experimental
  commands in Viewer, authorization scope and audit payloads.

### 9.2 Direction reconciliation and remaining physical timing questions

Static reconciliation resolves the 2021 vs V1.41/V1.43 naming question:
`0x1130/2` Threshold 1 is the **grid import/purchase (buy) limit** and
triggers **battery discharge** when import exceeds it; `0x1132/2` Threshold 2
is the **grid export/sell limit** and triggers **battery charge** when export
exceeds it. The 2021 `Peak_Shaving_Discharge_Threshold` /
`Peak_Shaving_Charge_Threshold` names describe the battery action; V1.41/V1.43
max import/export and HYD manual V13.2 §7.3.5 maximum purchase power agree on
grid direction. Viewer shows compact `Import limit` / `Export limit` labels and
the reconciled explanation remains in Technical details. Direction itself is
not an unresolved commissioning blocker; actual electrical direction/timing
still requires supervised measurement.

Transient/firmware sequencing remains a physical commissioning verification
question: V120 requires >600 DS passes for both target branches; V112 applies
the positive-`r1`/`P4>100` branch immediately and requires >600 passes for the
negative-`r1`/`P5<-100` branch. Immediate handler frame (`P5=+threshold1`,
fixed ±10/15/20 kW limits) differs from the mode-4 runtime frame
(`P5=-threshold1`, model-scaled Pmax), so the ordered sequence remains:
verified Self-use mode 0 → atomic threshold write → immediate readback →
enter Peak Shaving mode 4 under supervision → restore original mode only
(class B, thresholds retained). Electrical step/transient response with
capacitors/phase asymmetry, BMS transitions and ACK/readback timing are not
physically established and keep automatic physical execution blocked.

### 9.3 Implementation, proposals and validation

- Gateway: `GatewayCommandRule` supports exact four-word `0x1130/4` FC16
  `peak_shaving_thresholds` with both field bounds restricted to `[100,65535]`
  W and atomic high-word-first encoding; server/channel validation rejects
  out-of-bounds/partial blocks with explicit message; config parser requires
  exact field set and bounds. No live gateway was changed.
- Viewer/auth: compact Peak Shaving card uses Import/Export limits, explicit
  persistent-configuration warning, `Apply persistent settings`, B restoration
  text/decision reference and technical details. Session authorization has an
  explicit unchecked opt-in `Peak Shaving thresholds (persistent)` sending
  `peak_shaving_thresholds: true` only when operator checks it; restoration
  text/controls distinguish retained thresholds.
- Offline proposals (private outside Git, owner-only):
  `.private-evidence/peak-shaving-commissioning-20261222/` contains proposed
  ARI gateway rule addition and proposed ARI device configuration (acceptance
  fields + `peak_shaving_thresholds` commissioned), with redacted diffs and
  validation results. Live gateway snapshot still reports 6 command rules with
  no `0x1130/4`; production `config.toml` still lacks ARI peak commissioning and
  acceptance fields. **Neither was deployed.**
- Tests: `tests/test_peak_shaving_control.py` (codec, gateway config/endpoint,
  device acceptance validation, A apply/restore, B persistent apply/mode-only
  restore/audit retention, explicit original-zero C refusal, mode ordering,
  uncertain write/reconciliation, protections/budget); `tests/test_control_recovery.py`
  (standalone class-B mode-only recovery with retained thresholds and audit);
  `tests/test_peak_shaving_browser.py` (compact responsive UI, import/export
  labels, B warnings/technical details, explicit persistent authorization
  opt-in, no-transmit interactions); `research/models/simulate_peak_shaving.py`
  + invariant tests (direction mapping, B acceptance vs A/C, transient
  verification plan). Synthetic/offline only.

### 9.4 Remaining concrete commissioning blockers

1. Deploy reviewed `0x1130/4` rule to the Omarchy ARI gateway and restart that
   gateway through a separately authorized deployment; current live rule set
   lacks it, so physical threshold writes are unavailable.
2. Apply proposed ARI device config change (commissioned command + accepted B
   decision reference) and controlled monitor service restart only when
   authorized; keep Labor unchanged.
3. Keep physical execution blocked until supervised ARI test plan is approved:
   independent electrical shutdown, fresh protections/BMS/telemetry, verified
   Self-use mode 0, single atomic threshold write, ACK/readback verification,
   supervised mode 4 observation of import/export direction and transient/DS
   dwell behavior, then original-mode-only restore with retained thresholds.
4. Operator authorizes the session interactively in Viewer (explicit
   persistent Peak Shaving opt-in and on-site/shutdown/write acknowledgements);
   no authorization file is pre-created.


## 10. §9.31 Critical Mode 4 command-chain correction (2026-12-22)

Correction to §9.30: the first classification-B implementation still left
actual Mode 4 activation incomplete (`0x1110` gateway rule and command chain
restricted to `{0,3}`; the classification-B test entered Passive mode 3 instead
of Peak Shaving mode 4). This is corrected without any deployment, gateway
restart or physical inverter command.

### 10.1 Device-specific explicit Mode 4 command chain

- **Device configuration gate:** Mode 4 is enabled only when the selected device
  is the exact ARI identity (`inverter_home`, `V120005`, `01.36`) with control
  enabled, accepted persistent Peak Shaving configuration
  (`control_peak_shaving_persistent_configuration_accepted = true`), a non-empty
  `control_peak_shaving_decision_reference` and commissioned
  `peak_shaving_thresholds`. The helper never inherits across devices;
  uncommissioned devices and Labor retain exact `{0,3}`.
- **Command/preflight chain:** `OPERATING_MODE_ALLOWED_VALUES` now includes 4
  for device-specific callers, while base/uncommissioned scopes remain `{0,3}`.
  `evaluate_operating_mode_preflight` and `build_physical_operating_mode_plan`
  accept device-specific `{0,3,4}` only with explicit authorization scope
  containing 4 and exact ARI identity. Mode 4 apply additionally requires
  configured `0x1130/4` thresholds inside manufacturer-safe `100..65535` W
  (enforcing Self-use threshold configuration before Mode 4), fresh BMS/fault/
  electrical protections and gateway rule allowed values containing 4.
- **Authorization:** Existing `peak_shaving_thresholds` opt-in remains
  backward-compatible and, when the ARI device and gateway rule permit Mode 4,
  widens the session's operating-mode scope to explicit `[0,3,4]`; the explicit
  `peak_shaving_mode` request field allows separate opt-in/opt-out. Explicit
  mode-4 opt-in fails closed (`peak_shaving_mode_unavailable`) on
  uncommissioned devices or when the deployed gateway rule lacks value 4.
  Restoration-only renewal includes `[0,3,4]` for the configured ARI device so
  mode 4 can return to captured original Self-use 0; Original Peak thresholds
  remain excluded under class B.
- **Gateway configuration:** Production gateway config validation accepts
  `0x1110` `allowed_values = [0, 3, 4]` only for the exact ARI identity and
  retains `{0,3}` for all other/uncommissioned devices; the exact four-word
  `0x1130/4` peak rule remains bounded `[100,65535]` W. Capability matching
  recognizes both rule shapes and mode-4 availability requires the explicit
  ARI rule.
- **Viewer:** Existing compact Peak Shaving opt-in explicitly requests Mode 4
  authorization when offered and displays Self-use 0 / Passive 3 / Peak Shaving
  4 scope and restoration-B retained-threshold messaging; uncommissioned devices
  keep the prior restriction.
- **Restore/recovery:** Interactive Restore & finish and standalone recovery
  restore the captured original mode 0 only, retain configured thresholds
  300/400 W, write no thresholds, and emit retained-threshold audit/journal
  events. Failure (readback mismatch/uncertain write reconciliation),
  cancellation/expiry (fail closed before Mode 4 write), restoration renewal
  and authorization boundaries are covered by synthetic tests.

### 10.2 Actual virtual serial/Modbus gateway bench sequence

`tests/test_peak_shaving_mode4_gateway_bench.py` runs the complete sequence over
an actual PTY virtual serial port + Modbus RTU slave emulator + production
gateway HTTP command endpoint (real Modbus FC16/FC03 framing and gateway rules,
not a direct in-memory apply):

1. Self-use 0 verified readback.
2. Persistent `0x1130/4` import/export thresholds 300/400 W written over FC16
   and verified by immediate FC03 readback.
3. Peak Shaving mode 4 written via `0x1110/1` over FC16 after threshold
   verification in Self-use; immediate readback verified `[4]`; bench registers
   `0x1110=4` and thresholds remain `(300,400)`.
4. Restore & finish writes `0x1110=0`, immediate readback verified `[0]`, state
   returns to Self-use 0, thresholds remain `(300,400)`, original `[0,0]`
   preserved in audit and explicit retention event recorded; no threshold
   restoration write occurs.

Additional tests cover Mode 4 readback-mismatch failure/uncertain-write
reconciliation, expired/cancelled authorization and restoration-only renewal,
explicit authorization opt-in/opt-out/refusal on uncommissioned devices and
missing gateway mode-4 rule, standalone class-B mode-4 recovery, preflight/
plan restrictions, and compact Viewer authorization/retained-threshold text.

### 10.3 Proposed live gateway config verification and remaining blockers

The private proposed ARI gateway config
`.private-evidence/peak-shaving-commissioning-20261222/ari-gateway.toml.proposed`
was updated and validated with `load_gateway_config`: 7 rules including
`0x1110` allowed `[0, 3, 4]` and exact `0x1130/4` peak rule `[100,65535]` W,
matching the rules exercised by the real virtual gateway bench test.
Production/Omarchy were not modified or restarted. Remaining blockers are the
separately authorized deployment/restart of the updated gateway rule and ARI
device config, followed by supervised physical evaluation of real transient/
electrical/BMS/ACK behaviour; no physical inverter command was transmitted.


## 11. §9.31 Peak Shaving restoration reliability and operator workflow (2026-12-22)

Operator brief: Phase §9.31. Status: synthetic/virtual-bench and browser
validation completed; production deployment through the official lifecycle
workflow is performed only after confirming no active physical session,
unresolved restoration, uncertain write or ongoing experiment exists. No
physical inverter command, automatic experiment or gateway change is part of
this correction.

### 11.1 Incident reconstruction and actual recovery

- **22:08:31–22:10:55 UTC:** preparation-only session; proposed Mode 4 without
  configured thresholds refused (`peak_shaving_mode_4_requires_configured_thresholds`);
  restored with `ALREADY_ORIGINAL_NO_WRITE`; no inverter command transmitted.
- **22:11:02–22:15:44 UTC:** classification-B session on the accepted ARI
  device; thresholds written `[0,0] -> [100,100] -> [200,200] W`; Mode 4 and
  Passive mode exercised with schedule changes; class-B restore restored the
  original mode only and retained `200/200 W`. Thus the next session captured
  valid original thresholds `200/200 W`.
- **22:16:09–22:29:17 UTC (incident):** new session captured original Self-use
  `0x1110=0`, passive schedule `0/0/0`, thresholds `200/200 W`. Operator wrote
  thresholds `100/300 W` in Self-use, entered Mode 4, later Passive Mode 3,
  modified the passive schedule, then invoked Restore & finish.
  - `22:24:54.27Z`: passive schedule restored to `Gdes=0, Blo=0, Bup=0` with
    immediate FC03 readback verified.
  - `22:24:55.57Z`: Mode `3 -> 0` restored and immediate FC03 readback verified
    `[0]`.
  - `22:24:55.61Z`: the following threshold-restoration step was refused with
    `peak_shaving_thresholds_require_self_use_mode_order` reporting
    `observed_mode=3`; no threshold write was transmitted. The session remained
    active with thresholds `100/300 W` vs captured original `200/200 W`.
- **22:29:16–22:29:17 UTC:** operator retried Restore & finish on the still
  active session after fresh auxiliary telemetry showed mode `0`. Thresholds
  were restored `100/300 -> 200/200 W` with immediate FC03 verification and the
  session ended with `PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED`.
- **22:29:25–22:31:48 UTC:** operator verification session selected Passive
  Mode 3 and schedule values, then restored schedule `0/0/0` and mode `3 -> 0`;
  thresholds remained `200/200 W`. Final state: no active session/authorization,
  Self-use 0, passive schedule `0/0/0`, thresholds `200/200 W`, both inverters
  acquiring normally. Private evidence, audit databases and recovery snapshots
  were preserved outside Git before any code change.

### 11.2 Confirmed root causes

1. **Stale mode evidence after a verified mode write:** preflight evaluated the
   cached auxiliary `energy_storage_mode=3` observation from `22:24:52.97Z`
   (2.6 s old, still within the 10 s control freshness rule) instead of the
   authoritative immediate FC03 readback `0` from `22:24:55.57Z`. The preflight
   did not request refresh because no freshness blocker was raised, and the
   immediate verified readback was not persisted as mode telemetry.
2. **Classification B gated on invalid original range:** session classification
   selected B only when accepted persistence and original thresholds were
   outside `100..65535 W`. ARI's explicit persistent decision
   `ARI-DEC-PEAK-20261222` was ignored for valid original `200/200 W`, so the
   session reverted to classification A and queued an unwanted threshold restore.
3. **Viewer acquisition status stale after command:** physical commands pause/
   drain the acquisition gate briefly. The control panel did not refresh the
   actual `/acquisition` state after command completion/refusal, and diagnostic
   status was cached, so a transient `Paused` display could outlive the
   verified resume.
4. **Mode Apply UX gap:** Peak Shaving could be selected for Mode Apply even
   when current persisted thresholds were not configured, relying on backend
   refusal instead of disabling with an actionable explanation.

### 11.3 Implemented corrections

- **Authoritative mode evidence (`control/mode_evidence.py`, `interactive.py`):**
  every verified Mode readback (write+immediate FC03, fresh pre-write readback
  already at target, uncertain-write reconciliation) records authoritative mode
  evidence and timestamp; immediate mode readback is persisted in the existing
  additive auxiliary evidence store as `physical_command_verified_readback`.
  Preflight supersedes older cached auxiliary observations, requires mode
  evidence newer than the last verified mode change for subsequent commands,
  and fails closed with explicit `energy_management_mode_conflicting_evidence`
  or retryable `energy_management_mode_evidence_superseded` when telemetry is
  newer-contradictory or stale. No sleep-based workarounds were added.
- **Consistent multi-command workflows:** interactive restore sequences and
  standalone recovery preflights use authoritative verified mode readback;
  recovery records fresh FC03 verification in the captured state before the
  next restoration step (schedule -> mode -> thresholds where applicable).
- **Explicit persistent retention policy:** active session authorization's
  explicit `peak_shaving_thresholds` scope selects persistent retention;
  accepted device decision + explicit session selection classifies B even when
  captured original thresholds are valid (`200/200 W`). B retains configured
  thresholds, restores original mode plus all other temporary settings, writes
  no thresholds, excludes them from restoration differences/restoration scope
  and records original/retained values in session/capture/audit history.
  Exact A restoration remains when valid originals were captured without
  explicit persistent retention selection; observed-zero without explicit
  retention remains C. Historical session decisions are not altered.
- **Viewer/operator workflow:** mode Apply is disabled for Peak Shaving with
  the exact message `Apply threshold settings first.` until both persisted
  thresholds are within `100..65535 W`; persistent vs temporary distinction
  and concise refusal reasons are shown in the main panel, with full raw
  blockers/technical evidence kept in Technical details/diagnostics. After any
  command outcome (success, refusal, cancellation/failure path), one
  `/acquisition` refresh synchronizes the real backend state; no permanent
  polling was added. Unresolved restoration obligations and uncertain writes
  remain visible and are never hidden by recovery UI.
- **No gateway/config change:** the deployed gateway and reviewed config remain
  sufficient; Labor behaviour is unchanged.

### 11.4 Regression coverage

- Exact virtual serial/Modbus gateway-bench incident: valid original
  `200/200 W` -> `100/300 W` -> Mode 4 -> Passive Mode 3 -> schedule write ->
  stale older auxiliary mode telemetry -> restore schedule and Self-use with
  configured `100/300 W` retained, no second threshold write, audit retention
  event, acquisition online.
- Valid-original class-B repeated sessions; explicit A without persistent
  selection; original-zero B/C paths; stale older mode telemetry ignored after
  verified mode write; newer contradictory mode evidence blocks explicitly.
- Standalone class-B recovery with valid original thresholds retains configured
  `100/300 W`; recovery snapshots and application restart preserve recorded
  classification/selection policy.
- Existing expired authorization/recovery renewal, command-budget reservation,
  readback mismatch/uncertain-write reconciliation, ARI/Labor isolation,
  manual-control workflows and browser suites revalidated.
- Software commissioning baseline regression updated for §9.31 authoritative
  mode evidence: after a verified mode write the persisted immediate FC03
  readback supersedes older seeded mode telemetry (no obsolete stale warning),
  while a separate focused preflight case retains meaningful stale-persisted
  mode warning coverage when no authoritative readback exists; stale Passive
  schedule warning coverage remains unchanged.
- Browser checks verify disabled Mode Apply + `Apply threshold settings first.`
  and one-shot acquisition-status synchronization without extra polling.

### 11.5 Passive Mode refusal-message and hidden-proposal regression (2026-12-22)

A post-deployment Passive Mode attempt at approximately 22:53 UTC produced a
prepared-only review refusal while the Viewer displayed the generic
`prerequisites not met`. Audit reconstruction showed the session proposal still
carried an earlier Peak Shaving threshold proposal (`peak_shaving_threshold_1_w
100 W` vs captured `200 W`). Requesting Passive Mode `3` then produced two
changed command categories, so the backend correctly refused the mixed
proposal with `non_executable_reasons` / `status_reason` stating that proposals
must contain one reviewed command. The Viewer read the nonexistent
`review.blockers[0].code` field instead of those backend fields. A fresh
standard Passive session then applied Passive `0->3` and the schedule normally;
no backend electrical or authorization safeguard failed, and persistent
`200/200 W` thresholds were untouched.

Correction: the Viewer now displays `non_executable_reasons`, `status_reason`
and `applicable_blockers` (with precise reason text) for review refusals, and
Mode Apply resets any hidden stale Peak Shaving threshold proposal to its
current verified value before submitting the single mode command (proposal
update only; no physical threshold write). Explicit threshold changes remain
explicit Apply persistent settings actions. Regression coverage reproduces the
standard Passive `[0,3]` authorization without Peak Shaving opt-in, accepted
device decision/gateway `[0,3,4]` capability, persistent `200/200 W`
thresholds, stale Peak Shaving proposal residue, Self-use -> Passive ->
schedule -> restoration, and the exact non-executable review reason. Active
production sessions were inspected read-only and preserved without restart or
physical commands.


## 12. §9.32 Independent Peak Shaving threshold editing (2026-12-23)

Operator brief: Phase §9.32. Status: implementation, synthetic/virtual-bench
and browser validation completed; deployment uses the official lifecycle only
when no active session, experiment, uncertain write or restoration obligation
exists. No physical inverter command, automatic experiment or gateway change is
part of this correction.

### 12.1 Confirmed root causes

1. `control/interactive.py` recognized a Peak Shaving-only proposal with
   `set(changes) == set(PEAK_SHAVING_KEYS)`. Because `changes` contains only
   values differing from the currently verified configuration, an import-only
   or export-only edit failed this equality check and fell through to the
   generic mixed-command refusal.
2. `command/unbalanced_support.py` preflight required both threshold keys in
   `changes` via `set(PEAK_SHAVING_FIELDS).issubset(changes)`. That equivalent
   equality mistake rejected the normal single-threshold apply, restoration and
   recovery paths even though `proposed_value` already held the complete atomic
   block.
3. Proposal `changed_values` compared against the captured original instead of
   the currently verified state, so a second independent edit in the same
   session misleadingly re-listed the previously applied threshold.

### 12.2 Correction

- Review/execution now validate changed-field identity as a non-empty **subset**
  of the two threshold fields. Missing, unexpected or mixed changed fields are
  still refused.
- The FC16 `0x1130/4` command always remains the complete atomic four-word
  block: the changed threshold(s) plus the unchanged threshold preserved from
  verified current state. The gateway allowlist continues to require exact
  four-word encoding, immediate FC03 readback continues to verify both values,
  and no partial two-word write is exposed.
- Preflight rejects empty changed sets, incomplete/invalid proposed blocks,
  and contradictory changed-field `original`, `proposed` or
  `captured_original` values against the verified/proposed/captured blocks.
  Existing stale-persisted, fresh pre-write readback, mode-order, BMS/fault,
  scope, budget and classification-B protections remain unchanged.
- Proposal change reporting now compares proposed values against verified
  current state. Both Viewer threshold inputs remain independently editable;
  while verified Peak Shaving mode 4 is active the panel shows
  `Switch to Self-use before changing thresholds.` and keeps threshold Apply
  disabled without silently changing either threshold.
- Separate mode (`0x1110/1`) and threshold (`0x1130/4`) commands, standard
  Passive authorization independence and classification-B mode-only restoration
  with retained thresholds are preserved.

### 12.3 Regression coverage

- Actual virtual PTY serial/Modbus gateway bench with ARI V120005 simulator:
  import-only `200/200 -> 100/200`, repeated same-session export-only
  `100/200 -> 100/300`, both changed `100/300 -> 150/350`, neither changed
  (`no_changes`, no write), exact four-word FC16 frames and immediate readback,
  unchanged-threshold preservation, mixed threshold+mode refusal, mode-4-active
  threshold refusal, mode-4 activation after configuration and class-B
  restoration retaining `150/350 W` with only the original mode written.
- Standard Passive virtual bench without Peak Shaving authorization: mode 3,
  schedule write and ordered restoration operate normally, threshold edit is
  refused for missing explicit scope and `0x1130/4` is never transmitted.
- Direct preflight coverage for import-only, export-only, both, empty,
  incomplete, contradictory and stale persisted values, plus restore with a
  single differing threshold while sending the complete original block.
- Browser coverage for independent Import-only then Export-only UI edits in one
  session, exact write/readback messages, mode-4 activation, editable inputs
  with the exact `Switch to Self-use before changing thresholds.` explanation,
  disabled threshold Apply and class-B restoration retaining configured values.
- Existing Peak Shaving, interactive control, recovery, gateway capability and
  supporting control suites remain passing; research validation passes.

## 13. §9.33 Labor LCD Peak Shaving observation (2026-12-23)

The operator selected Peak Shaving on the Labor inverter (V112351,
protocol 01.08) using the inverter LCD and reported a response similar to
Self-use. The LCD photograph shows **Priority Buy power 000.1 kW** (100 W)
in the editor. It establishes the displayed value only. Neither a factory
default nor a saved threshold pair can be inferred. The separate Viewer
image does not show the mode register. Mode attribution rests on the
operator's report. No synchronized FC03 readback of `0x1110` or `0x1130/4`
accompanies the images.

### Snapshot

The Labor Viewer image shows provisional telemetry around 10:19 UTC.
The latest history plot sample is 10:18:57 UTC. Individual readings may
have different acquisition times.

| Quantity | Reported value |
|---|---|
| Grid PCC active power | 0 W total, 0 W on each phase |
| Grid current L1/L2/L3 | 7.39 / 7.32 / 7.00 A |
| Inverter AC | −30 W total, phases +30 / −50 / 0 W |
| AC LOAD/EPS | +200 W provisional |
| Battery | +40 W charging, 405.7 V, +0.12 A, SOC 80% |
| PV1 / PV2 | 41.3 / 99.9 V, both 0.00 A and 0 W |
| DC bus | 681.6 V, stale by 71.9 s, excluded from comparison |

Preserve the reported total and individual phase values separately. Their
sum differs from the total by 10 W. Battery V × I is about +49 W. Neither
calculation replaces the displayed measurements. The snapshot shares the
direction of Labor's 22 December capacitor-only Self-use observation
(positive reported charging, negative inverter AC, near-zero reported PCC).
One sample cannot establish equal regulation, sustained charging or physical
energy balance. The LOAD configuration at capture was not independently
verified.

### Conditional firmware explanation

Section 8.1 documents that opening the LCD editor copies the first stored
word and seeds the second at 100 W. If the earlier stored pair was still
[0, 0] and the operator confirmed without editing, the predicted pair is
[0, 100] W. The Mode 4 runtime builder would then supply P4 = 100 and
P5 = 0. Neither strict test (P4 > 100, P5 < −100) passes. This could
explain limited intervention at this operating point. It does not establish
a fallback to Self-use or identify which register the photographed label
represents. A configuration readback from the same interval would distinguish
this hypothesis from other stored settings.

This LCD observation is evidence only and does not restrict the Viewer Peak
Shaving controls on Labor. Peak Shaving remains available across all
configured inverters with the same editable threshold table and existing
authorization, commissioning, gateway and persistent-write gates. Distinguish
register readbacks from the LCD editor value; missing evidence stays
unavailable. This observation does not commission Mode 4 or threshold writes
on Labor. No private images are included in Git.


## 14. §9.34 Labor Mode 4 capability separation and mode-only restoration (2026-12-23)

Status: implementation, synthetic/virtual-serial-bench and browser validation
completed. **No production config, gateway rule, service restart, deployment or
physical command was performed.**

### 14.1 Capability separation

Operating-mode selection/restoration (0, 3, 4) and persistent Peak Shaving
`0x1130/4` threshold modification are separate authorization and commissioning
capabilities:

- **Mode 4 selection/restoration:** reviewed exact identity
  (`inverter_home`/`V120005`/`01.36` or `inverter_lab`/`V112351`/`01.08`),
  control enabled, commissioned `operating_mode`, verified `remote_rtu`
  transport, explicit per-session `peak_shaving_mode` opt-in and deployed
  gateway `0x1110/1` `[0,3,4]` rule. It does not require classification-B
  threshold acceptance, `peak_shaving_thresholds` commissioning, a
  `peak_shaving_thresholds` session scope or a `0x1130/4` gateway rule.
- **Persistent threshold modification:** reviewed exact identity plus separate
  per-device acceptance decision reference, commissioned
  `peak_shaving_thresholds`, deployed gateway `0x1130/4` `[100,65535]` W rule
  and explicit `peak_shaving_thresholds` scope. Threshold-only authorization
  keeps the `[0,3]` operating-mode scope; mode-only authorization grants no
  threshold scope.
- Authorization UI exposes separate checkboxes for Mode 4 and persistent
  thresholds. Existing `_authorization_operating_mode_scope_ok` still requires
  `[0,3,4]` whenever original/current/proposed mode 4 is involved, preserving
  exact restoration authorization.
- Restoring a captured original Mode 4 with unchanged observed thresholds
  (including Labor `[0,100]`) requires no `0x1130/4` write. Entering Mode 4
  from another mode still requires configured thresholds in verified Self-use.

### 14.2 Validation

- Actual virtual PTY serial/Modbus gateway bench (Labor V112351, original
  thresholds `[0,100]`, no threshold commissioning/acceptance and no `0x1130`
  gateway rule):
  - Peak Shaving 4 → Passive 3 with `Gdes=0 W`, `Blo=50 W`, `Bup=400 W` →
    ordered schedule/mode restoration to original mode 4.
  - Peak Shaving 4 → Self-use 0 → restored original mode 4.
  - Zero `0x1130` writes; real FC16/FC03 frames and audit chains verified.
- ARI V120005 mode-only transition with original thresholds `[0,100]` and
  threshold capability unavailable: zero `0x1130` writes, schedule/mode
  restoration verified.
- Both reviewed identities capability resolution tests confirm mode 4
  availability without threshold acceptance/commissioning and vice versa.
- Existing ARI virtual-serial threshold sequence and class-B retention suites
  remain passing.

### 14.3 Private commissioning proposals (not deployed)

Prepared under `.private-evidence/labor-mode4-commissioning-20261223/`
(ignored by Git):

- `labor-gateway-mode-only.toml.proposed` — Labor identity
  `inverter_lab`/`V112351`/`01.08`, existing rules preserved with only
  `0x1110` `allowed_values [0,3,4]`; no `0x1130` rule.
- `labor-gateway-threshold-rule.patch.toml` — separate optional `0x1130/4`
  `[100,65535]` W rule for later threshold-modification approval.
- `labor-config-threshold-modification.patch` — optional private monitor
  config change for threshold modification only; not required for Mode 4
  selection/restoration.
- `validation.json` — `load_gateway_config` validation of both proposed rule
  sets; no live gateway/config/database changed.

## 15. §9.35 Physical Labor Peak Shaving / Passive / Self-use evidence (2026-12-23)

Status: **physical evidence** from deployed Labor gateway/Viewer revision
`3652833` after the mode-only authorization correction; raw private evidence
preserved with SHA-256 manifests before retention removal. Detailed
reconstruction: [Labor physical mode experiment 2026-12-23](labor-mode4-physical-20261223.md).
No `0x1130/4` threshold write, threshold commissioning or classification-B
acceptance was performed; no synchronized `0x1130/4` FC03 readback exists in
the preserved bundle.

- **Deployment:** Labor gateway software updated to `3652833` and mode-only
  config applied atomically: only `0x1110/1` allowed values widened
  `[0,3] → [0,3,4]`; no `0x1130/4` rule. Viewer updated to `3652833` with
  separate Mode 4 / persistent threshold authorization controls. ARI gateway
  and private configs/EMS limits preserved.
- **Actual physical commands:** 9/9 FC16 commands acknowledged with immediate
  FC03 readback match and zero uncertain outcomes; 8 preparation-only sessions
  transmitted zero writes. Sessions:
  - `1fadbeb1` (`10:05:35–10:09:30 UTC`): `0x1110` `0→3` (stored schedule
    `0/0/0`), hold, restore `3→0`; readback `[3]`/`[0]`, gateway processing
    `224.192/136.712 ms`, write ACK `160.366/73.122 ms`.
  - `0ff28218` (`14:09:06–14:11:39 UTC`): `0x1110` `4→3`; six-word `0x1187`
    `0/0/0→G0/Blo63/Bup400`; `0x1110` `3→0`; `0x1110` `0→3`; `0x1187`
    `0/63/400→0/127/400`; ordered restore `0x1187` `0/127/400→0/0/0`;
    restore `0x1110` `3→4`. Raw frames, readbacks and complete timing table
    are in the detailed report. No `0x1130` write and no ten-word `0x1187/10`
    write occurred.
- **Measured reported behavior (SOFAR telemetry, zero PV, 10 W quantisation,
  no independent calibrated meter):**
  - At ~200 W reported LOAD/EPS, Mode 4 vs Self-use means were battery
    `+31.19` vs `+30.47 W`, inverter `−16.30` vs `−16.18 W`, raw PCC `−0.32`
    vs `−1.26 W` (differences ≤~1 W). At ~260 W LOAD/EPS, post-restore Mode 4
    vs Self-use means were battery `+45.19` vs `+46.90 W`, inverter `−40.49`
    vs `−38.10 W`, raw PCC `+0.63` vs `+0.34 W` (differences ≤~2.4 W). The
    observed similarity is consistent with the conditional LCD-predicted
    `[0,100] W` thresholds not engaging strict DS branches, but actual stored
    thresholds remain unverified.
  - Passive `0/63/400` gave battery `+63.62 W` mean (`+60 W` median), inverter
    `−48.72 W`, raw PCC `−0.85 W`; `0/127/400` gave battery `+117.75 W`
    (`+120 W` median), inverter `−106.75 W`, raw PCC `−54.25 W` (import
    ~54 W), showing clear Blo response and exact six-word restoration.
  - A short reported restoration transient (`14:11:39–14:11:48`) included a
    cycle with battery `−220 W`, raw PCC `+220 W`; settled post-restore
    behavior returned to the low-power Self-use-like state. No FC16/FC03
    command failure or unresolved restoration occurred.
- **LCD observation:** the private LCD photograph showed `Priority Buy power
  000.1 kW`; persisted `0x1110` diagnostics readbacks showed Mode 4 at
  `10:13:04`, `10:15:44` onward and after restoration. No synchronized
  threshold readback; display value is not a register readback.
- **Evidence distinction:** the virtual PTY bench tests remain
  synthetic/virtual validation of the software/gateway contract; the physical
  evidence above is separate and does not establish persistent threshold
  write/restoration behavior or independent energy balance.
