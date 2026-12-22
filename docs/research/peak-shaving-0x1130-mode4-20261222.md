# Peak Shaving (0x1110=4) and 0x1130/4 thresholds — §9.28 verification, implementation and commissioning gate (2026-12-22)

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
  exposed. Direction/sign labels remain neutral in the Viewer because 2021 and
  V1.41/V1.43 names conflict.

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
- **Viewer:** existing mode selector now offers Peak Shaving (4). Selecting it
  never transmits. A compact neutral area shows current/proposed Threshold 1
  (`0x1130/2`) and Threshold 2 (`0x1132/2`) in W, validated 100..65535 W bounds,
  neutral 2021 vs V1.41/V1.43 direction/sign warning, current verified mode,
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

- `research/models/test_peak_shaving_invariants.py` — 11 invariant tests
  (boundary sweep, codec/frames/Pmax, DS dwell/branches, objectives,
  restoration classes); included in `research/verify_research.sh`.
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
