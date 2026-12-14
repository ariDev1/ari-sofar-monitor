# Reactive power and power factor: stored-evidence investigation (v0.3.9, extended through v0.4.2)

This investigation answers why signed reactive power (Q) and power factor (PF)
are missing for individual phases on both connected inverters. It used the
**already stored** SQLite evidence, opened read-only (`mode=ro`,
`PRAGMA query_only=ON`). No acquisition session, register request, selector,
write or scan was started for it.

Device labels are positional. Two physical devices are involved:

| Label | Model | DSP/firmware string | Modbus protocol |
|---|---|---|---|
| device_1 | HYD 10KTL-3PH | V120005 | 01.36 |
| device_2 | HYD 8KTL-3PH | V112351 | 01.08 |

Firmware and protocol strings were previously read with FC03 from
`0x044F`/`0x0453`/`0x0457` and BCD `0x0044` and are stored privately.

## Method

`scripts/analyze_ac_evidence.py` reads the operational database and emits a
private per-register report (never committed):

```sh
.venv/bin/python scripts/analyze_ac_evidence.py \
    --database ari-sofar.sqlite --config config.toml \
    > /tmp/opencode/ac-evidence-private.json
```

For every listed register it reports: acquisition inclusion, sample count,
original hexadecimal words, decoded signed values, minimum/maximum, distinct
raw and signed values, zero frequency, time variation, capability-mask status,
decoder/storage status, decoder version, catalogue semantics and the historical
block layouts that produced the rows. Values shown below were taken while both
workers were running, so counts grow with time.

### Acquisition layouts

| Layout | Words | Mask words | Both devices |
|---|---|---|---|
| `0x0484/42` | 42 | none | 2026-12-11 until 19:50 UTC |
| `0x0480/62` | 62 | first four words | 2026-12-11 19:50 UTC onward |

Only the 62-word layout begins at the mask address `0x0480`. A missing mask in
the older layout is recorded as **mask unavailable**, never as unsupported.
Rows from the older layout are labelled `mask_unavailable` in the report.

### The capability mask is static per device

Restricting the census to `0x0480/62` blocks yields exactly **one** distinct
mask per device over 17,247 (device_1) and 16,353 (device_2) stored blocks. An
earlier count of 412/139 "masks" came from the 42-word layout, whose first four
words are electrical values (e.g. grid frequency), not mask words. The mask is a
device/firmware property, not something that changes between cycles.

The two masks differ only in four bits: device_1 additionally declares
`0x0486` (inverter Q total) and the three per-phase inverter **active** power
registers `0x048F`, `0x049A`, `0x04A5`. Neither device declares any per-phase Q,
PCC Q, reported apparent power or power factor.

## Raw statistics

### device_1 — 17,247 mask-era samples per register (6,990 additional legacy samples)

The table describes the mask era. The older 42-word layout recorded additional
Q-total values (−20, 30 and 40 var) at the same address before 2026-12-11
19:50 UTC; it carried no mask, so those rows are `mask_unavailable`.

| Register | Address | Non-zero | Original words | Decoded range | Distinct signed | Mask | UI |
|---|---|---:|---|---|---:|---|---|
| `inverter_reactive_power_total` | 0x0486 | 1,911 | 0x0000, 0x0001, 0x0002, 0xFFFF | −10 … 20 var | 4 | declared supported | shown |
| `inverter_apparent_power_total_reported` | 0x0487 | 0 | 0x0000 only | 0 … 0 VA | 1 | declared unsupported | — |
| `pcc_reactive_power_total` | 0x0489 | 0 | 0x0000 only | 0 … 0 var | 1 | declared unsupported | — |
| `pcc_apparent_power_total_reported` | 0x048A | 0 | 0x0000 only | 0 … 0 VA | 1 | declared unsupported | — |
| `inverter_reactive_power_l1/l2/l3` | 0x0490 / 0x049B / 0x04A6 | 0 | 0x0000 only | 0 … 0 var | 1 | declared unsupported | — |
| `inverter_power_factor_l1/l2/l3_candidate` | 0x0491 / 0x049C / 0x04A7 | 0 | 0x0000 only | 0 … 0 | 1 | declared unsupported | — |
| `pcc_reactive_power_l1/l2/l3` | 0x0494 / 0x049F / 0x04AA | 0 | 0x0000 only | 0 … 0 var | 1 | declared unsupported | — |
| `pcc_power_factor_l1/l2/l3` | 0x0495 / 0x04A0 / 0x04AB | 0 | 0x0000 only | 0 … 0 | 1 | declared unsupported | — |
| `power_factor_total_reported` | 0x04BD | 17,247 | 0xFC18 only | −1.000 … −1.000 | 1 | declared unsupported | — |

Mask-era Q total values are −10, 0, 10 and 20 var. The nonzero samples occur
mostly while the inverter is importing (P > 0 in 1,831 of 1,911 mask-era
nonzero samples); magnitudes do not grow with |P| and stay within the 10 var
register resolution. That is consistent with a small residual reactive flow
near unity PF, but it is **not** a validated sign convention. The legacy era
also recorded 30 and 40 var, so the value range is time-dependent and must not
be generalized.

### device_2 — 16,353 mask-era samples per register (6,623 additional legacy samples)

| Register | Address | Non-zero | Original words | Decoded range | Distinct signed | Mask | UI |
|---|---|---:|---|---|---:|---|---|
| `inverter_reactive_power_total` | 0x0486 | 10 | 0x0000, 0xFFFD…0xFFFF | −30 … 0 var | 4 | declared unsupported | — |
| `inverter_apparent_power_total_reported` | 0x0487 | 0 | 0x0000 only | 0 … 0 VA | 1 | declared unsupported | — |
| `pcc_reactive_power_total` | 0x0489 | 0 | 0x0000 only | 0 … 0 var | 1 | declared unsupported | — |
| `pcc_apparent_power_total_reported` | 0x048A | 0 | 0x0000 only | 0 … 0 VA | 1 | declared unsupported | — |
| `inverter_reactive_power_l1/l2/l3` | 0x0490 / 0x049B / 0x04A6 | 0 | 0x0000 only | 0 … 0 var | 1 | declared unsupported | — |
| `inverter_power_factor_l1/l2/l3_candidate` | 0x0491 / 0x049C / 0x04A7 | 0 | 0x0000 only | 0 … 0 | 1 | declared unsupported | — |
| `pcc_reactive_power_l1/l2/l3` | 0x0494 / 0x049F / 0x04AA | 0 | 0x0000 only | 0 … 0 var | 1 | declared unsupported | — |
| `pcc_power_factor_l1/l2/l3` | 0x0495 / 0x04A0 / 0x04AB | 0 | 0x0000 only | 0 … 0 | 1 | declared unsupported | — |
| `power_factor_total_reported` | 0x04BD | 16,353 | 0xFC19 only | −0.999 … −0.999 | 1 | declared unsupported | — |

Ten nonzero mask-era Q-total samples (−10, −20, −30 var; all with P > 0) out of
16,353, plus one legacy sample of −10 var, are the only exception to "declared
unsupported and always zero" on device_2. Their times are scattered over both
days and they do not form a trend.

Decoder and storage status are `success` for every row on both devices; the
catalogue semantics are `provisional` (Q, PCC PF, reported S) or `candidate`
(inverter PF). No row was dropped, repaired or rewritten.

## Exact explanation

1. **Acquisition includes all listed registers on both devices.** The live
   catalogue reads one FC03 block `0x0480` count 62, which covers every address
   in the request. The block succeeded in every stored mask-era cycle except two
   device_2 communication errors, which are stored as communication failures and
   therefore have no measurement rows (no zero is fabricated).
2. **Only `0x0486` on device_1 is exposed as a signed measurement.** It is
   declared supported and returns 4 distinct mask-era signed values (−10…20 var).
   The viewer therefore shows total inverter Q for device_1.
3. **Every other Q, PF and reported-S register returns the original word
   `0x0000` in every sample and is declared unsupported by the device mask.**
   The decoder (I16, scale 10 var or 0.001), storage, API and UI all work: the
   decoded row is persisted, `/latest` returns it with its raw word, and the
   viewer suppresses it only because the device's own mask declares it
   unsupported. Nothing is filtered before storage.
4. **The missing per-phase Q/PF is therefore a device/firmware exposure
   limitation, not an application decoding or storage defect.** The inverters
   answer the bulk read with zero-filled words for registers they do not
   expose and tell us so through the capability mask. `0x0487`/`0x048A`
   (reported apparent power) are in the same category, so the viewer does not
   invent S from an unsupported zero; per-phase S is calculated separately from
   co-located inverter voltage and current.
5. **`power_factor_total_reported` (`0x04BD`) has unresolved semantics.**
   It is exactly `−1.000` (device_1) or `−0.999` (device_2) in every sample,
   including cycles with P > 0, P < 0 and P = 0. The calculated ratio P/S is
   undefined only when S = 0; at P = 0 with S > 0 it is exactly 0. A device
   reported PF may also use a different sign convention. Therefore a constant
   negative near-unity value is **suspicious but not automatically invalid**;
   it may be a measured PF under an unknown convention, a setpoint or a fixed
   nominal value. The value is retained as evidence, never used as a PF input,
   and never displayed as a measurement until its meaning is established.
6. **The capability mask is not a per-register "implemented" oracle.** On
   device_2 the mask declares the three per-phase inverter active-power
   registers (`0x048F`, `0x049A`, `0x04A5`) unsupported, yet they return varying
   words whose sum stays within two 10 W register increments (±20 W) of the
   reported total over more than 16,000 stored cycles. The mask also declares
   `0x0486` unsupported on
   device_2 while ten mask-era nonzero samples exist. Treating a zero mask bit as
   "nothing was measured" would contradict the stored words. This is reported
   as an unresolved mask-semantics question; it does **not** justify relabeling
   any value. One consequence is deliberately retained: because mask-unsupported
   inputs are excluded from derived quantities, device_2 has no calculated
   per-phase PF, nonactive magnitude or ΣP/ΔP even though its per-phase active
   power is reported. That withholds a calculation rather than inventing one;
   the reported active power itself remains visible and unchanged.

## API and viewer status

* `/api/v1/devices/{id}/latest` returns every row with `raw_words`,
  `value`, `semantic_status`, `raw_address`, catalogue and decoder identity.
  `ac_capability` adds the four original mask words and, per catalogue
  definition, `supported` plus the **original word at that address in the same
  response** (`raw_word`).
* The viewer shows total inverter Q on device_1 with its value, and suppresses
  declared-unsupported rows as `—`. Row tooltips now carry the original word,
  e.g. `capability: unsupported; original word 0x0000`, and say so explicitly
  when a declared-unsupported address nevertheless returned a nonzero word.
* Per-phase apparent power, nonactive magnitude and calculated PF remain
  explicitly calculated (`*`) quantities from co-located inverter U and I;
  a measured PCC phase voltage has not been identified. Since v0.8.3 an
  experimental estimated PCC voltage and derived phase S/PF/N/`|Q|_est` may be
  reconstructed only under valid same-cycle grid-connected state and
  same-block PCC evidence, with explicit assumptions/provenance and direct
  reported voltage precedence; see
  [experimental electrical reconstruction](v0.8.3-experimental-electrical-reconstruction.md).
* Total apparent power is not substituted: `0x0487`/`0x048A` are reported
  unsupported zeros. A same-block `hypot(P, Q)` value is calculated only when
  the corresponding Q is itself declared supported (device_1 total).

## Confirmed defect corrected in v0.3.9

`EvidenceQueries.cycle()` returned derived quantities calculated **without**
annotating the response mask, unlike `latest()` and the calculated series. For a
pinned historical sample the "Same-cycle calculations" text therefore contained
`ΣQ = 0 var` and `ΔQ = …` built from declared-unsupported zero words, and
`inverter_apparent_power_total_from_pq` appeared on device_2. That contradicts
the v0.3.6 rule that unsupported decoded zeros remain evidence but never become
derived inputs. `cycle()` now annotates the mask before deriving, and a
regression test asserts that `latest` and `cycles/{id}` withhold the same
quantities.

## v0.4.1 new-source review

The previously inspected addresses were not re-censused. Instead, genuinely
different sources were reviewed:

* The 2021 protocol and V1.22 workbook describe the same `0x048x` grid and
  `0x050x` off-grid blocks. The off-grid block carries Q/S per phase, but it is
  the **EPS output**, not the grid/PCC measurement, and is only meaningful in
  off-grid operation.
* `homeassistant-solax-modbus` (`plugin_sofar.py`) declares the same inverter
  and PCC Q/PF registers at `0x0486–0x04AB`, with those entities disabled by
  default. It contains no separate meter phase-measurement block; the only
  meter-related component is a `meter_energy` counter gated at `0x0688`.
* `sofar-modbus` reads the same grid block. Its meter support is an energy
  counter, not voltage/current/P/Q phase measurements. It exposes no PCC
  voltage register.
* The documented PCC sample-source mode `0x1060` remains mask-declared
  unsupported on both devices, so the inverter does not report an external
  meter configuration through it.

No additional local signed-Q or PCC phase-voltage source was found. The
unavailable quantities remain unavailable; no substitute is derived.

## v0.4.2 measurement-source evidence

The V1.22 three-phase workbook documents additional grid/PCC words inside the
already-read `0x0480/62` block:

* `0x04B0` / `0x04B5` — grid L1-N / L2-N RMS voltage.
* `0x04B1` / `0x04B6` — L1/L2 output current.
* `0x04B2` / `0x04B7` — L1/L2 output active power.
* `0x04B3` / `0x04B8` — L1/L2 CT current.
* `0x04B4` / `0x04B9` — L1/L2 PCC active power.
* `0x04BA–0x04BC` — line voltages L1/L2/L3.

Every stored sample on both inverters contains the original word `0x0000` for
`0x04B0–0x04BC`, and the corresponding mask bits are clear. No additional
physical request is needed to establish this: the words are already in the
response. The documented grid/CT voltage path is therefore not populated on
either installation. `0x04BD` is documented as `Power_Factor` in V1.22 while the
2021 protocol leaves it empty; both devices return a constant `−1.000`/`−0.999`
with a clear mask bit. It is consistent with a default/placeholder or a unity
displacement PF and remains unresolved; it is not treated as a measured PF and
not used in any calculation.

The `0x1060` sample mode was read with operator authorization: ARI selects the
power-meter mode; Labor selects mode 0. Both installations have an
operator-confirmed CHINT DTSU666 meter, so mode 0 is not evidence of meter
absence and not a communication-status measurement. `0x1062` CT ratio is 40 on
both.
No alternative local signed-Q source was found; per-phase and PCC Q remain
unavailable, and no vector is drawn from unsigned nonactive power.

## Remaining unresolved definitions

* Whether the 64-bit AC mask describes physical implementation, calibration or
  a display/feature subset. The device_2 phase-active-power contradiction is
  unresolved and must not be "fixed" by rewriting mask bits. The BMS and battery
  masks acquired in v0.4.0 behaved as declared; see
  [capability-mask semantics](capability-mask-semantics.md).
* Signed Q origin and sign convention for `0x0486` (provisional). The viewer
  reports the signed word unchanged; no inversion is applied.
* The meaning of `0x04BD` (constant negative near-unity value).
* The ten mask-era nonzero `0x0486` samples on device_2 despite a zero mask bit.
* Whether any other AC address outside the requested `0x0480/62` range carries
  per-phase Q/PF on these firmware builds. No scan is authorized; the two
  protocol documents do not show an alternative mapping for these models.
* PCC voltage applicability remains unverified, so PCC phase S/N/PF stay
  unavailable even if PCC phase currents are present.
