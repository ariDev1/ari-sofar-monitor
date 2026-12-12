# Independent electrical validation with ARI Emonio Viewer / Emonio P3

**Scope: optional development reference only.** Emonio hardware and the ARI
Emonio Viewer are laboratory instruments of this development environment. The
application does not require them, does not depend on them at startup or during
acquisition, and never substitutes their values for SOFAR measurements. This
procedure is separate from the runtime and acquisition architecture; nothing in
the core application reads Emonio data. Installations without Emonio hardware
operate normally and keep unsupported quantities unavailable.

Purpose: establish, from an independent instrument at the **same electrical
point**, whether the locally decoded SOFAR quantities have the right magnitude,
sign, phase assignment and measurement point. This is a procedure, not a
result. No automatic inversion or correction is permitted at any step.

Reference-system values (Emonio Viewer, Emonio P3, app displays, nameplates) are
**reference context**, not locally acquired Modbus evidence. The two sources
keep separate labels, timestamps and provenance. A comparison result never
changes a stored SOFAR value, sign or capability declaration, and is never
presented as a SOFAR measurement.

## 0. Preconditions

1. Confirm exclusive ownership of each logger channel; no second workstation or
   cloud poller may connect during a comparison run.
2. Record the local software version, catalogue and decoder identities, device
   firmware/protocol strings and both clocks (SOFAR logger host clock, Emonio
   clock). Note the offset; do not silently align data.
3. Keep all records private: no serials, network addresses, screenshots or
   configuration words in Git.

## 1. Prove the measurement point first

A comparison is only meaningful for quantities measured at the same point.

* State exactly where the Emonio CTs/meter are installed: inverter AC terminals,
  PCC/building entry, or a sub-board.
* State the SOFAR register's documented point: `0x0485/0x0486` are inverter AC
  totals; `0x0488/0x0489` are labelled PCC. PCC phase voltage has not been
  identified locally, so PCC-side phase comparisons are out of scope.
* Record CT orientation and phase conductor identification. If the two systems
  are not at the same point, compare only qualitative direction and do not use
  the result to change any sign convention.

## 2. Choose steady states

Run each scenario for at least three minutes so that register update and report
latency are small compared with the interval:

1. Zero or near-zero exchange (night, battery idle or steady).
2. Resistive import (controlled load, no PV).
3. PV export with a resistive load smaller than generation.
4. Battery charging at a steady rate.
5. Battery discharging at a steady rate.
6. A deliberately unbalanced single-phase load, to test phase assignment.

Do not use switching transients or rapidly varying PV to test sign or scale.

## 3. Sampling and time alignment

* The local logger stores one completed cycle per second; each AC block has its
  own response timestamp. Use only completed cycles.
* Record the Emonio sampling/reporting interval from its own configuration; do
  not assume it equals one second.
* Compare **window statistics**, not single samples: for each scenario, take the
  median over the same 60 s window from both systems, with the clock offset
  recorded. Report the window bounds and sample counts.
* Keep raw words for every compared SOFAR cycle. Do not resample, smooth or
  interpolate either source.

## 4. Compare in this order

For infant safety and interpretability, compare magnitudes before signs, and
signs before phase assignment:

| Step | Quantity | SOFAR source | Notes |
|---|---|---|---|
| 1 | RMS phase voltage | `0x048D`, `0x0498`, `0x04A3` | SOFAR AC voltages are inverter-side |
| 2 | RMS phase current | `0x048E`, `0x0499`, `0x04A4` (inverter); `0x0492`, `0x049D`, `0x04A8` (PCC) | Compare only the matching point |
| 3 | Signed active power total | `0x0485` (inverter), `0x0488` (PCC) | Sign convention must be recorded, not assumed |
| 4 | Signed active power per phase | `0x048F`, `0x049A`, `0x04A5`; `0x0493`, `0x049E`, `0x04A9` | device_2 mask question: see investigation |
| 5 | Signed reactive power total | `0x0486` only on device_1 | Not available per phase or at PCC |
| 6 | Signed reactive power per phase | unavailable | Declared unsupported, word `0x0000` |
| 7 | Apparent power | reported `0x0487`/`0x048A` unavailable (zero); per-phase S is calculated from U·I | Label calculated vs reported |
| 8 | Power factor | reported `0x04BD` is a constant, unresolved value; per-phase calculated P/S exists | Do not treat `0x04BD` as validation evidence |
| 9 | Phase assignment | per-phase P/U/I vs Emonio phase labels | Test with the unbalanced scenario |
| 10 | Sign direction | import/export and inductive/capacitive | Compare signs, never force them |

## 5. Decision rules

For each quantity and scenario, classify the outcome:

* **consistent** — magnitudes agree within the stated tolerance (suggest
  ±2 % or one register increment, whichever is larger) and signs agree.
* **scale/offset difference** — magnitudes differ systematically; record the
  ratio but do not re-scale stored evidence.
* **sign difference** — magnitudes agree, signs oppose; record as an unresolved
  convention difference. Do **not** invert the register or the display.
* **phase permutation** — values match after a phase shift; record the
  permutation, do not silently relabel phases.
* **not comparable** — different measurement point, non-steady state, clock
  offset too large, or one source lacks the quantity.

Every outcome is a research observation. A single consistent scenario does not
validate a sign convention for all operating modes.

## 6. Expected limits with current coverage

* Total inverter Q can be compared on device_1 only (7 distinct signed values,
  10 var resolution). Per-phase and PCC Q/PF cannot be compared locally at all.
* Reported apparent power is zero on both devices; only calculated per-phase S
  is available, and only for the inverter side.
* `0x04BD` is constant and must not be used as the PF reference.
* An Emonio-reported PF near unity under Q ≈ 0 is consistent with the observed
  SOFAR total Q, but consistency is not proof of the register's semantics.

## 7. Record template (private)

For each scenario: date/time window, clock offset, Emonio point and CT
orientation, Emonio interval, SOFAR cycle IDs, per-quantity medians from both
systems, sample counts, differences, classification, raw words for the SOFAR
median cycle, and any notes about switching or transients. Store it with the
operator's private research records, not in this repository.
