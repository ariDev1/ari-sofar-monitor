# ARI PCU population, identity, selector semantics and acquisition plan (2026-12-25)

Status: **documentation and architecture review only; no device request,
gateway change, restart, deployment, selector change or Labor modification was
performed for this investigation.** The successful ARI PCU telemetry milestone
(FC03 reads of `0x6020/3`, `0x602C/4`, `0x6044/1`, raw responses and decoded
values) is preserved in
[ari-pcu-candidate-registers-readonly-20261225](ari-pcu-candidate-registers-readonly-20261225.md)
and `.private-evidence/pcu-corrected-read-20261225T2000Z/`.

## Evidence reviewed

* SOFAR HYD/G3 Modbus Protocol V1.39 PDF:
  * §5.8.1 PCU Information data address, p. 84–86 (`0x6004`, `0x6010–0x603F`);
  * §5.8.2 PCU Configuration parameter address, p. 86 (`0x6044–0x604E`);
  * §5.10.5 Battery cluster 1 address, p. 93–96 (`0x9400–0x95FF`);
  * §5.10.6 Battery cluster 2 address, p. 97–99 (`0x9600–0x97FF`);
  * §6.4/6.5 PCU alarm and fault descriptions, p. 120–123;
  * revision history: V1.36 added Battery cluster 1/2 (listed as two entries at
    V1.36), V1.38 added BMS Current state, V1.39 added Power generation
    efficiency `0x04BF`.
* SOFAR G3 V1.22 workbook:
  * sheet `Address Description`, rows 761–798 for the PCU area
    (`0x6000–0x607F`) and row 620/`0x1110` for energy-storage mode;
  * sheet `Version update log`, including row 164 (`0x6048–0x604E` PCU
    voltage/current calibration coefficients) and row 184 (`0x6011–0x601A`
    PCU SN type `ASCII` changed to `U16`);
  * no rows for the V1.39 Battery cluster 1/2 `0x94xx/0x96xx` data areas.
* Existing research/evidence:
  * [ARI PCU telemetry milestone](ari-pcu-candidate-registers-readonly-20261225.md):
    selector `0x6044` read `1` before and after; PCU module 1 state Normal,
    internal/radiator temperatures 21 °C, high side 399.0 V, low side 53.3 V,
    low current +0.1 A, low power 0.0 W; adjacent inverter battery
    ~401–402 V / +0.26 A / 100 W; selected BMS realtime raw `[74, 533, 1, 80,
    75, 100, 0, 0]`.
  * [ARI firmware inventory and V112351 migration assessment](ari-firmware-inventory-and-v112351-migration-assessment.md)
    and [Labor firmware semantics review](ari-labor-firmware-semantics-independent-review.md):
    PCU firmware `V010033` on ARI via LCD/archive evidence; installed PCU
    identity/version was not Modbus-read in those studies; per-module BMS/PCU
    identity was previously unavailable and selector writes were excluded.
  * Current approved gateway allowlist state after the milestone (not modified
    by this investigation): 72 intervals, including PCU-area intervals
    `0x6020/3`, `0x602C/4`, `0x6044/1` only; `0x6000/4`, `0x6004/1`,
    `0x6010/11`, `0x94xx` and `0x96xx` are **not** allowlisted.
  * [RAM-first storage](../ram-first-storage.md),
    [shared acquisition](../shared-acquisition.md),
    [extended diagnostics acquisition](../diagnostics-acquisition.md) and
    `src/ari_sofar/local_acquisition/{plan.py,owner.py,recorder.py,ram_first.py}`.

## 1. Population and identity registers

### `0x6004` — total number of PCUs online

* V1.39 §5.8.1 index 1 and V1.22 row 763 both define `0x6004` as
  `Total number of PCU online` / `PCU_Number`: `U16`, `RO`, no unit.
* It is a population count, not an address-selected telemetry value. It does
  not identify which PCU numbers are online, their serials, or which one is
  selected; no per-PCU list is documented at `0x6004`.
* It has not been read on ARI yet under the preserved milestone approval.

### `0x6010` — PCU code/ID

* V1.39 §5.8.1 index 3: `PCU Code`, `U16`, `RO`, description “Code of each PCU
  in a multi machine system”.
* V1.22 row 765: `PCU_ID`, `U16`, `RO`; Chinese note says “PCU number” and
  “numbering of each PCU in a multi machine system, numbering starts from 1”.
* The two documents agree it is a small per-PCU identifier/number (one-based
  numbering described in V1.22), but the wording “Code” versus “ID” is not
  fully explicit about whether the value is the selected module's assigned
  number or a model/type code. A future approved read must preserve the raw
  U16 and not assume a decoding beyond the observed numeric value.

### `0x6011–0x601A` — PCU serial number (10 words)

* V1.39 lists `PCU Serial number`, address `0x6011–0x601A`, type `ASCII`,
  example `0x5043` = `"PC"` (high byte first). V1.22 row 766 similarly lists
  `PCU_SN0–9`, ten ASCII registers, same example.
* V1.22's own update-log row 184 says `PCU SN码类型ASCII改为U16` (“PCU SN code
  type ASCII changed to U16”), conflicting with the V1.22 address table and
  V1.39. The milestone's partial read of `0x6013–0x6015` returned words
  `0x3237 0x3032 0x4B35`, whose bytes read as ASCII `"2702K5"`; that is
  consistent with the ASCII definition but does **not** establish the full
  10-register serial or rule out U16 formatting. Future acquisition must keep
  raw words and treat ASCII/U16 as a candidate decode until the full identity
  block is read under separate approval.
* No full PCU serial, software version (`0x601B–0x601C`), hardware version
  (`0x601D`), or CAN versions (`0x601E/0x601F`) have been read on ARI. The
  milestone's `0x6013–0x6015` substring is not a complete identity.

### `0x6044` — PCU query control word / module selection semantics

* V1.39 §5.8.2 index 1 and V1.22 row 787: `PCU query control word` /
  `PCU_Inquire`, `U16`, range **`[1, 32]`**, **`RW`**.
* Description: “Select the PCU module to be read or set by setting this
  register” / “The control word is used to query the PCU module for a specific
  number.”
* Therefore the PCU information block (`0x6010–0x6039`, including identity,
  state, temperatures, alarms/faults and electrical registers) is scoped to the
  module currently selected by `0x6044`; the selector is one global register,
  not a per-module address bank. The only exception documented as aggregate is
  the population count `0x6004`.
* `0x6044` is `RW`, so changing the selected module requires a **write** to
  `0x6044`. No read-only selection alternative is documented in V1.39 or
  V1.22. The milestone confirmed selector readback `1` before and after with no
  write.
* The analogous BDU query control word `0x60C4` (`RW`, selects BDU module) is
  documented separately; it is not a PCU selection bypass.

## 2. Monitoring both installed PCU modules without selector writes

Assuming two installed PCU modules as stated by the operator:

| Capability | Accessible read-only without selector write? | Documented basis |
|---|---|---|
| Total online PCU count | Yes, once `0x6004/1` is approved/allowlisted; not yet read | V1.39/V1.22 `PCU_Number` |
| Identity/state/temps/electrical of currently selected PCU (selector readback `1` in current evidence) | Yes, for module 1 only; milestone already read state/temps/electrical; full identity pending `0x6010/11` approval | `0x6020/3`, `0x602C/4`, `0x6010–0x601A` via selector `0x6044` |
| Identity of non-selected PCU (module 2) via `0x6010–0x601A` | **No** without selector write to `0x6044=2` | Selector description applies to the PCU block |
| State/temps/electrical of non-selected PCU (module 2) | **No** without selector write to `0x6044=2` | Same selector scope; no per-module duplicate address bank in V1.39/V1.22 |
| Both PCU software versions per position | **Potentially**, via V1.39 Battery cluster 1/2 `PCU1..PCU8 Software version number` blocks (`0x9420–0x9423` through `0x9500–0x9503`, and `0x9620–0x9623` through `0x9700–0x9703`); no selector write is mentioned for these cluster blocks | V1.39 §5.10.5/5.10.6 (added V1.36); **not in V1.22**, ARI V120005/01.36 support and allowlist not verified |
| Per-position BMS high-voltage-side voltage/current/power (`BMS1..8`) | **Potentially**, via V1.39 cluster 1/2 `BMS{1..8} Voltage/Current/Power` at offsets `+0x12/+0x13/+0x14` per `0x20`-stride group (`0x9432–0x9434`, `0x9452–0x9454`, …; cluster 2 `0x9632–0x9634`, …); no selector write is mentioned for these cluster blocks | V1.39 §5.10.5/5.10.6; **BMS-side**, not PCU-side high-side current/power; V1.22 absent; ARI support/allowlist not verified |
| Full PCU telemetry (state/temperatures/electrical) for **both** modules simultaneously | **No** documented read-only path; would require switching `0x6044=2` and restoring `1` (writes forbidden without separate approval), is sequential rather than simultaneous, and changes global selector state | No second PCU telemetry bank documented |

Conclusion for dual-module monitoring: without selector writes, existing
read-only access can monitor the selected PCU (currently module 1) and the
aggregate online count; V1.39 offers position-indexed **version strings** and
**BMS-side high-voltage telemetry** in battery cluster 1/2 as possible
selector-free identity/adjacent checks, but not per-module PCU state,
temperatures or low-side electrical telemetry. Module 2 PCU telemetry remains
inaccessible without an explicitly authorized selector change and restoration
obligation; it is not part of the current read-only milestone.

## 3. High-side current/power, active-mode consumption and efficiency

### PCU high-side current and power

* V1.39 §5.8.1 and V1.22 rows 777–784 document in the PCU area:
  * `0x602C` DC high-voltage side voltage (`U16 × 0.1 V`, RO);
  * `0x602D` DC low-voltage side voltage (`U16 × 0.1 V`, RO);
  * `0x602E` DC low-voltage side current (`S16 × 0.1 A`, RO; charge positive,
    discharge negative);
  * `0x602F` DC low-voltage side power (`S16 × 0.01 kW` = 10 W/LSB, RO;
    charge positive, discharge negative);
  * `0x6030/0x6031` positive/negative bus-bar voltage (`U16 × 0.1 V`, RO);
  * `0x6032–0x6035` fly-across capacitor voltages 1–4 (`U16 × 0.1 V`, RO);
  * `0x6036–0x6039` inductive current branches 1–4 (`S16 × 0.1 A`, RO).
* **No PCU high-voltage-side current or high-voltage-side power readback
  register is documented** in either V1.39 or V1.22. `0x602C` is voltage only;
  `0x602E/0x602F` are explicitly low-voltage-side current/power. Internal
  branch currents `0x6036–0x6039` are inductive branch measurements, not a
  documented high-side output current and cannot be summed to reconstruct it
  without unprovided topology/scaling.
* V1.39/V1.22 §5.8.2 does include **RW** calibration ratios for high-voltage
  and low-voltage side voltages and charge/discharge currents:
  `0x6048` HV bus voltage, `0x6049` pbus voltage, `0x604A` HV charge current,
  `0x604B` HV discharge current, `0x604C` LV voltage, `0x604D` LV charge
  current, `0x604E` LV discharge current. These are calibration
  coefficients, not measurements, and are not read-only acquisition targets.
  Their existence suggests internal HV current sampling in firmware but
  exposes no documented readback address or scaling; no undocumented scan
  should be attempted.
* V1.39 battery cluster 1/2 provides per-position **BMS** high-voltage-side
  voltage/current/power (`0x9432–0x9434` etc., `S16 0.01 A`/`S16 0.01 kW`),
  not PCU high-side current/power. It could be considered for a future
  approved cross-check of per-module branch power, but V1.22 does not contain
  it, ARI support is unknown, and it must not be relabelled as PCU high-side
  power.

### Active-mode self-consumption and conversion efficiency

* No PCU active-mode self-consumption, standby/no-load loss, light-load
  consumption, conversion-loss or efficiency register/formula is documented in
  V1.39 or V1.22.
* The PCU module state enum (`0x6020`) includes `3: Active`; V1.22's note
  describes `Active` as “activate BMS”/BMS-active state, not an efficiency or
  active-mode loss mode. No associated power/efficiency value is documented
  for state 3. The only observed ARI state is `2: Normal`.
* V1.39's `0x04BF` **Power generation efficiency** (`U16 × 0.01 %`, RO) is an
  inverter/AC generation-efficiency register introduced in V1.39, not a PCU
  DC-DC conversion-efficiency register; using it to derive PCU high-side power
  would be invalid. V1.22 does not define `0x04BF`.
* Existing system-level self-consumption observations elsewhere in the
  repository (inverter auxiliary/no-load ~38–57 W AC-side terms) are not PCU
  measurements and cannot be attributed to a PCU module.
* Consequently PCU conversion efficiency and high-side power cannot be
  calculated from documented measurements alone: high-side current/power and
  efficiency are both absent. Only low-side V/I/P and high-side voltage are
  documented; `PCU low-side power / efficiency = hypothetical high-side power`
  cannot be evaluated without an efficiency value or independent high-side
  reference.

## 4. Lightweight RAM-first acquisition plan (proposal only)

No application, catalogue, allowlist, service or gateway change is made here.
The plan preserves the existing essential 1 s acquisition priority and adds
only optional, slow, bounded FC03 reads within existing cycle slack.

### Proposed blocks and decode

| Block / channel group | Address/count | Documented fields and decode | Suggested optional cadence | Gateway allowlist / prerequisite |
|---|---:|---|---:|---|
| `pcu_selector` | `0x6044/1` | `U16` selector/module number; raw + observed integer, never written | 30 s (or 60 s) | Already allowlisted; no write path |
| `pcu_state_temperature` | `0x6020/3` | `0x6020` state `U16` enum (0 Update, 1 Check, 2 Normal, 3 Active, 4 Fault, 5 Permanent Fault); `0x6021` chassis internal temp `U16 × 1 °C`; `0x6022` radiator 1 temp `S16 × 1 °C` | 30 s | Already allowlisted; `0x6023` reserved is intentionally not read |
| `pcu_electrical` | `0x602C/4` | `0x602C` HV voltage `U16 × 0.1 V`; `0x602D` LV voltage `U16 × 0.1 V`; `0x602E` LV current `S16 × 0.1 A` (charge positive); `0x602F` LV power `S16 × 0.01 kW` (recommend storing as `W` with scale `10.0`, preserving raw) | 30 s | Already allowlisted; `0x602F` 0 W raw is valid and must not be nulled |
| `pcu_population` | `0x6004/1` | `U16` total online PCUs (aggregate count, not per-module list) | 3600 s or on-demand | Requires separate approval to add to allowlist |
| `pcu_identity` | `0x6010/11` | `0x6010` PCU ID/code `U16` + `0x6011–0x601A` 10 serial words; preserve raw; candidate ASCII high-byte-first decode (trim NUL) and keep ASCII/U16 conflict documented | 3600 s or on-demand | Requires separate approval; selector-scoped to current `0x6044` |
| `pcu_mask` (prerequisite) | `0x6000/4` | `AddressMask_PCU1` `U64` RO per V1.22 rows 762; **omitted in V1.39**; if acquired, verify mask self-bits and requested-word support before PCU reads; preserve raw; if absent/unsupported, record `mask_not_acquired`/`unsupported_by_mask` and require reviewed decision rather than assuming support | startup / 3600 s / reconnect | Requires separate approval; V1.39 does not list it, so ARI availability must be verified |
| Optional future `pcu_faults_alarms` | `0x6024/8` | Alarm1–4 + Fault1–4 `U16` bitfields per V1.39 §6.4/6.5 and V1.22; not part of initial lightweight metrics | e.g. 60–300 s later | Separate approval; optional only |

Recommended channel names should make selection scope explicit, e.g.
`pcu_selected_state_code`, `pcu_selected_internal_temperature_c`,
`pcu_selected_radiator1_temperature_c`, `pcu_selected_hv_voltage_v`,
`pcu_selected_lv_voltage_v`, `pcu_selected_lv_current_a`,
`pcu_selected_lv_power_w`, `pcu_selector`, `pcu_online_count`,
`pcu_selected_id`, `pcu_selected_serial_raw` (or documented equivalent). They
must not be named as aggregate battery charging power.

### Scheduling compatible with the existing RAM-first owner

1. **Keep essential sequence unchanged.** Add PCU specs only to the optional
   list in `local_acquisition/plan.py` (after the existing optional
   state/DC-bus/mask/control specs), never to `ESSENTIAL_SPECS`. The 1 s
   AC/PV/battery/load sequence keeps priority.
2. **Add bounded opt-in config/cadence.** Introduce explicit intervals such as
   `pcu_interval_s` (default 30 s) and `pcu_metadata_interval_s` (default
   3600 s or on-demand) in `local_acquisition/config.py`, validated as finite
   >= poll interval; keep feature disabled/opt-in until gateway allowlist and
   deployment are separately approved. Existing `cycle_budget_s` (0.90 s),
   `max_control_blocks_per_cycle` (3), timing estimator and slack check remain
   authoritative; PCU blocks are deferred when there is no slack, never allowed
   to delay essential reads, and retain raw block timestamps across deferred
   cycles.
3. **Keep request volume lightweight.** Using measured milestone latencies
   (~35–55 ms per one-to-four-word FC03 read):
   * three 30 s reads (`selector`, state/temps, electrical) cost roughly
     150 ms per 30 s (~0.5 % of serial time, ~0.1 request/s), spread across
     optional cycles by the existing scheduler; state and electrical blocks
     have their own timestamps if split across cycles;
   * population/identity/mask hourly/on-demand reads cost ~50 ms/hour each;
   * no new poller, no second serial owner, no concurrent gateway access and
     no change to the existing serialized shared acquisition path.
4. **Respect selector provenance.** Read `0x6044` read-only at the PCU cadence
   and preserve it in the same snapshot as PCU blocks; FC03 readback does not
   change the selector. If a future observed selector differs from the previous
   value, emit a change event and associate raw PCU blocks with their actual
   timestamps/selector; do not rewrite `0x6044` or silently relabel module 1
   data as aggregate. If selector consistency is critical for a capture, use a
   bounded before/after selector pair around a diagnostic session rather than
   adding two selector reads to every continuous cycle.
5. **RAM-first storage/decoding integration.**
   * Add static decode definitions for the new blocks to
     `BLOCK_FIELDS` in `local_acquisition/recorder.py` with exact address,
     count, field offsets, types, scale, unit, `semantic_status` and
     `sign_status`; keep raw words as authority and document the V1.22
     projection/example typos and ASCII/U16 serial conflict.
   * `ram_first.LocalRuntime` will then decode them from existing snapshots,
     store raw blocks in the bounded 15-minute RAM ring, expose them in
     `/v1/snapshot` and `/v1/history` (with `include_raw`), and include them in
     explicit operator sessions through `ALL_CHANNELS`. Decode/storage failure
     must produce null decoded values with explicit error, never a fabricated
     zero or communication loss.
   * Keep `SUMMARY_CHANNELS` compact by default; if PCU minute/hour summaries
     are later wanted (e.g. low-side power/state), add only explicitly reviewed
     channels. No schema v9 migration or continuous per-poll SQLite growth is
     needed; sessions remain bounded by duration/bytes.
   * Register `pcu_mask` in the reviewed mask path; if the V1.22 mask is
     unavailable/omitted on ARI (V1.39 does not list it), do not silently treat
     an absent mask as all-supported—record the limitation and require an
     explicit reviewed decision for any PCU block activation.
6. **No write/selector functionality.** The plan uses FC03 only, never adds a
   write method, selector field, scan or direct serial path; gateway allowlist
   remains the request authority. Labor remains untouched.

### Approval-gated next steps

1. **Population/identity read-only validation (needs approval):** add bounded
   allowlist intervals for `0x6004/1`, `0x6010/11` and optionally `0x6000/4`
   (mask) under one controlled gateway restart; execute a selector-consistent
   sequence `0x6044/1 -> 0x6004/1 -> 0x6010/11 -> 0x6044/1` with raw
   responses/timestamps preserved. This would confirm ARI's online count,
   selected-module ID/serial encoding and mask availability without any
   selector write; it cannot expose module 2 telemetry.
2. **Dual-module identity/branch check (separate approval):** if both
   installed modules must be identified without selector writes, prepare a
   read-only validation of V1.39 Battery cluster 1/2 `PCU1..PCU2` version
   blocks and optionally `BMS1..BMS2` high-voltage-side V/I/P, first verifying
   protocol support on ARI V120005/01.36. Treat these as version/BMS-side
   evidence, not PCU telemetry or PCU high-side power.
3. **Module 2 PCU telemetry:** requires an explicitly authorized selector write
   (`0x6044=2`) and restoration (`0x6044=1`) with physical-control ownership,
   preflight/readback and audit; it is sequential, not simultaneous, and is not
   proposed under the current read-only constraints.
4. **High-side power/efficiency:** no manufacturer register or formula exists;
   keep the claim boundary explicit and do not scan undocumented registers. If
   vendor clarification or a validated external reference becomes available,
   revisit then.

## Claim boundary

The milestone establishes selected-module ARI PCU telemetry at selector `1`;
it does not establish total PCU population, both-module identity, module 2
telemetry, PCU high-side current/power, active-mode self-consumption or
conversion efficiency. This investigation adds documented register/identity
context and a RAM-first-compatible acquisition design only. No live read,
gateway restart, allowlist change, deployment, selector write, inverter write,
Labor change or full regression suite was performed.

## Implementation follow-up (2026-12-25)

The selected-module acquisition design was subsequently integrated into the
existing local acquisition/RAM-first path: optional `pcu_selector` (`0x6044/1`),
`pcu_state_temperature` (`0x6020/3`) and `pcu_electrical` (`0x602C/4`) blocks
at `pcu_interval_s` (default 30 s) in optional cycle slack, read as a bracketed
group `selector -> state/temperature -> electrical -> selector` with raw
before/after selector consistency preserved in `selector_check`; catalogue/
codec definitions in `sofar_hyd_g3_v06`; and module-scoped
`integrated_pcu_<module>_lv_{charge,discharge,net}_wh` counters derived from
`pcu_selected_lv_power_w` through the existing gap-safe integrator and compact
summaries (65 s bounded cadence support; only observed modules activated).
The Viewer renders a collapsible **Battery PCU** panel below DC input in the
left column while preserving **Battery** in the right column, displaying
selected-module identity/state, high-voltage, low-voltage, thermal (including
fresh-only PCU-internal minus battery delta) and integrated low-side energy
groups. It uses only existing snapshots/local-history and measurement
components; no module 2 values, high-side current/power or
conversion-efficiency estimates are fabricated. Existing Battery panel
integrated-energy fields were also corrected by requesting compact integrated
counters through the energy-only summary path instead of the mixed raw-ring
query. Deployment and live verification remain separate approval-gated steps.


## Offline selector-write transaction and commissioning preparation (2026-12-26)

The follow-up offline implementation is documented in
[ari-pcu-offline-investigation-and-commissioning-proposal-20261226](ari-pcu-offline-investigation-and-commissioning-proposal-20261226.md).
It verifies the additional identical V120005 `ESHV_ARM.bin` firmware evidence
(selector population/stale-buffer/write handler), adds only the prepared
read-only gateway allowlist additions `0x6004/1` and `0x6010/11`, implements
an offline-only one-shot transaction owned by the existing exclusive
acquisition owner, and prepares separate PCU 1 / PCU 2 Viewer measurements
that remain sequential (not simultaneous) with strictly module-scoped energy.
No live selector write, gateway change/restart, deployment or Labor change was
performed.
