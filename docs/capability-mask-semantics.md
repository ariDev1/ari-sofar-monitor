# Capability-mask semantics (v0.4.3a1)

The inverter answers every address in a bulk read, usually with zeros for
registers it does not implement. Each 64-address block therefore opens with a
four-register mask. The documented convention, implemented in
`auxiliary.mask_supports` and `web.capability`, is: four 16-bit words, most
significant word at the lowest address, bit *n* of the assembled 64-bit value
means `block_base + n`.

## What the mask is documented to mean

* The 2021 protocol and the V1.22 workbook call these address masks and show
  them as the declaration of what a block serves.
* The independent Apache-2.0 `sofar-modbus` library states that an inverter
  "answers a register it does not serve rather than refusing it, usually with
  zeros but not always, so the mask is the only dependable statement of what a
  model supports" (`masks.py`).
* The offline analysis validates the self-bits before reading individual bits
  and exports the raw words of any unusable mask.
* A mask is usable only when its own four self-bits (base+0..base+3) are set;
  otherwise it is treated as unavailable, not as "nothing supported". The rule
  is implemented as `auxiliary.mask_self_bits_set` and enforced by the offline
  electrical consistency analysis. The graphical capability annotation still
  reports the declared bits without an additional self-bit gate in this
  milestone; changing that display policy is out of scope here.

## Observed behaviour

| Observation | Evidence |
|---|---|
| One static mask per device | 17,247 / 16,353 `0x0480/62` blocks each had exactly one mask value |
| Mask-supported AC registers return data | frequency, voltages, currents, active power, totals |
| Mask-unsupported per-phase Q, PCC Q and reported S return `0x0000` in every sample | stored AC evidence |
| Mask-unsupported `0x0486` on device_2 still returned nonzero words 10 times | stored evidence |
| Mask-unsupported per-phase active power on device_2 returned changing words whose sum matches the total | ±20 W over >16,000 cycles |
| Mask-unsupported `0x04BD` returns a constant nonzero word | `−1.000` / `−0.999` |
| BMS mask supported `0x9007–0x9017` and all reads answered | v0.4.0 physical run |
| Battery totals mask supported `0x0667–0x0669`; `0x066A` unsupported and skipped | v0.4.0 physical run |
| `0x0668` agrees with the live battery SOC (`0x0608`) | 20 % / 88 % on the two devices |

The BMS identity and battery-totals masks behaved as declared; the BMS mask
still has the `0x9022` exception noted below. The AC mask does not behave as
declared on device_2: three per-phase active-power registers and occasionally
total Q contradict it. The total PF candidate `0x04BD` is mask-unsupported yet
returns a constant nonzero word — a separate unresolved exception, not proof of
a valid measured PF.

## Hypotheses (none established)

1. The mask describes physical measurement availability (channels fitted).
2. It describes implemented register accessibility (firmware map).
3. It describes a firmware feature set (e.g. per-phase reporting enabled).
4. It describes application/display permissions rather than measurement.
5. It depends on configuration (meter/PCC mode, phase regulation).
6. It marks calibrated or validated channels rather than all available words.

No document inspected distinguishes these. The contradiction is therefore an
open research observation, not a decoder bug and not proof that the mask is
wrong.

## v0.4.1 additions

* The BMS mask still declares `0x9022` clear, yet `0x9022` answered on both
  devices and returned `0x0003` (groups 1 and 2). It was read as a reviewed
  read-only exception and stored with the contradiction. This is a second
  confirmed case of a clear bit with a meaningful answer.
* The battery-configuration mask (`0x1040`) declared the configuration block
  supported, and all nine requested configuration words answered.
* The pack mask (`0x9040`) declared the served-pack values supported; they
  answered.
* The Labor phase-active-power contradiction is unchanged. No provisional
  inclusion was implemented: the values are arithmetically consistent with the
  reported total, but there is no independent physical validation of their
  scaling, phase assignment or sign. Enabling them would fill UI fields without
  establishing correctness. Required evidence: a same-point independent
  comparison during steady unbalanced load, showing per-phase magnitudes and
  phase assignment within the register quantization.

## v0.4.2 additions

* The battery-configuration mask (`0x1040`, `0x0000000407FFFFFF`) declares
  `0x1060` clear (bit 32). `0x1060` nevertheless answered `1` on ARI and `0` on
  Labor; this is the third confirmed contradiction. It is stored as a reviewed
  read-only exception and the mask declaration is preserved.
* `0x1062` (CT ratio, bit 34) is declared supported and answered `40` on both.
* The upper mask word is `0x0000` on both devices, so `0x04B0–0x04BF` are all
  declared unsupported. Every stored word in `0x04B0–0x04BC` is zero; `0x04BD`
  is a constant `0xFC18`/`0xFC19` despite the clear bit.
* Mask bits are not rewritten. A clear bit remains a declaration, not proof
  that no information exists; a nonzero word remains evidence, not a validated
  measurement.

## v0.4.2 Labor phase-power policy

The Labor per-phase active-power words are **stored and exposed** unchanged: the
original words stay in the raw block, and `/latest` reports the decoded value
with `capability_status: "unsupported"` and the original `raw_word`. In the AC
matrix the numeric cell is rendered as `—` with a tooltip stating that the
response mask declares it unsupported, because every mask-unsupported cell uses
the same renderer; there is no active-power special case. Suppression is a
**display decision**, not a claim that the word is zero or absent.

The values remain excluded from calculated PF*, nonactive power, ΣP/ΔP and
energy integration. No provisional calculation category is enabled: the
arithmetic consistency is strong (phase sum within ±20 W of the reported total
over thousands of cycles), but there is no independent validation of scale,
phase assignment or sign. Offline analysis can inspect them as diagnostic
observations without changing this policy. The policy is reversible only by a
documented change with regression tests if independent validation arrives.

## Current policy

* Do not rewrite mask bits, stored words or decoded values.
* For mask-gated reactive, apparent-power and PF rows, a mask-unsupported row
  keeps its value suppressed in the viewer, but its original word is exposed
  next to the declaration (`ac_capability.raw_word`). A nonzero word against a
  zero bit is labelled "unresolved".
* Per-phase active-power rows follow the same mask rule as every other cell:
  a clear bit renders `—` in the AC matrix. The underlying word and decoded
  value remain in stored evidence and in the API with
  `capability_status: "unsupported"`, so the contradiction (a nonzero word
  against a clear bit) stays observable without presenting an unvalidated
  value as if it were supported. These rows remain ineligible for derived
  PF/N/ΣP and energy integration; display, evidence retention and calculation
  eligibility are three separate decisions.
* Mask-unsupported inputs are excluded from derived sums and calculated
  P/S quantities. This withholds a calculation rather than inventing one; the
  consequence for device_2 is that its reported per-phase active power does not
  produce calculated PF/N/ΣP.
* Physical independent validation (same-point comparison) is the only route
  that could justify a different provisional policy. Until then, no automatic
  inclusion is implemented.

## Classification vocabulary

| Attribute | Meaning in this project |
|---|---|
| Register accessibility | The device physically answered FC03 at the address |
| Declared capability | The response mask bit for that address |
| Decoding validity | The stored words decode with the assigned type/scale |
| Documented semantics | A manufacturer/community document names the quantity |
| Arithmetic consistency | The value agrees with an independent reported total/quantity |
| Observational support | The behaviour is repeatable over a sufficiently long window |
| Independent physical validation | A same-point reference instrument confirms sign, scale and phase |
| Calculation eligibility | The value may feed derived/energy calculations under the accepted policy |

A value can be accessible, decoded, documented and arithmetically consistent
yet not independently validated or calculation-eligible. None of these
attributes automatically implies another; the Labor phase-power case is exactly
that separation.

## Independent test vectors

`tests/test_capability_mask.py` contains arithmetic vectors that do not depend
on another implementation's test data:

* low word `0x000F` supports exactly base+0…base+3;
* `0x…0001` in the last word supports base+0, not base+48;
* `0x8000…` supports base+63, not base+15;
* a word in the second position supports the 32…47 group;
* device-like masks mark known-good addresses supported and known-zero Q
  addresses unsupported;
* a declared-unsupported address with a nonzero original word is reported as
  `supported: false` with `raw_word` preserved.
