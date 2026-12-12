# Prioritized, bounded acquisition plan (v0.3.9)

Everything below is **proposed**, read-only (FC03 only) and requires explicit
site authorization. Nothing on this page has been executed as part of v0.3.9.
No register write, selector write, schedule/page selector, reset-on-read
register or unrestricted scan is proposed.

## Rules that apply to every step

1. Reuse the existing per-device worker and serial channel. Never open a second
   connection or run a concurrent tool against the same logger.
2. Continuous electrical acquisition (`0x0480/62`, `0x0584/6`, `0x0604/6`) keeps
   absolute priority. One optional request may run after a **completed**
   electrical cycle, only when the cycle has enough slack.
3. Original words are persisted before decoding. A decode or storage failure is
   not a communication failure.
4. Capability masks are acquired first; a definition is requested only when its
   address is mask-supported for that device.
5. Every request records device, catalogue/decoder identity, start/response
   time, latency, outcome and raw words. Deferrals and mask skips are recorded
   as "not requested".
6. `unsupported_by_mask`, `mask_not_acquired` and `deferred_*` are not device
   answers and never become measurements.
7. Interpretations stay per device; equal addresses are not assumed equal
   across 1.08 and 1.36.

## Priority 0 — no new physical requests

* Keep collecting the existing electrical blocks. The AC request already
  contains every Q/PF/S address in the request; no additional Q/PF address is
  documented for these models, so there is nothing to add or scan.
* Keep the private per-register analysis
  (`scripts/analyze_ac_evidence.py`) available for re-running on demand.

## Priority 1 — BMS mask (the only new BMS request worth doing first)

| Item | Value |
|---|---|
| Address | `0x9000` |
| Count | 4 (U64 mask) |
| Protocol | Modbus function code 03 |
| Document | SOFAR Modbus Protocol – General (2021), page 28, "BMS system mask" |
| Applicability evidence | None yet for either firmware build. The region is documented, the devices have never been asked. |
| Per device | One request each, staged separately. |
| Acceptance | A valid 4-word response with outcome `success`; the mask is stored raw. A Modbus exception is stored as an exception, not as "no battery". |
| What it does **not** prove | That a BMS, a tower or particular packs are installed; that any downstream address is semantically valid. |

Only if `0x9000` responds successfully on a device, evaluate its mask bits for
the next step. If it does not respond, stop the BMS branch for that device and
report "documented, not exposed".

## Priority 2 — BMS identity, gated per word

For each device independently, and only for addresses the `0x9000` mask
declares supported:

| Parameter | Address | Count | Document | Constraint |
|---|---|---|---|---|
| Manufacturer words | `0x9007` | 4 | 2021 PDF p. 28 | ASCII encoding unverified; may be non-printable |
| BMS version | `0x900B` | 1 | 2021 PDF p. 28 | Format undocumented; keep raw |
| Cell type | `0x900C` | 1 | 2021 PDF p. 28 | Interpretation unverified |
| Pack layout | `0x900D` | 1 | 2021 PDF p. 28 | High byte parallel, low byte series; not module count until validated |
| BMS alarms | `0x9016` | 2 (`0x9016`/`0x9017`) | 2021 PDF p. 28 | Bit meanings unverified; never map unknown bits to "no alarm" |

Request at most one of these per completed electrical cycle, in the order
listed, until each is read once. Then stop; no periodic polling of the BMS area
until applicability is established.

## Priority 3 — device_2 internal mask, then rated power

device_2's `0x06C0` mask read was deferred for electrical priority, so its
rated-power status is unknown.

| Step | Address | Count | Document | Note |
|---|---|---|---|---|
| 3a | `0x06C0` | 4 | V1.22 sheet 3 row 224 | Mask only; no value request |
| 3b | `0x06ED` | 1 | V1.22 sheet 3 row 242 | U16 ×0.1 kW; request only if the mask supports it |

No rated-power request on device_1: its mask already declares `0x06ED`
unsupported, so no request is made (mask skip).

## Priority 4 — not proposed

* `0x1060` PCC sample source: masked unsupported on both devices. No request.
* `0x9020` or any pack selector: requires a write. **Excluded.**
* `0x1044` and any other battery selector: requires a write. **Excluded.**
* `0x1111` and other schedule/page selectors: excluded.
* Any undocumented, reset-on-read or scan-style block read: excluded.
* A cloud/SOLARMAN API: not required and not proposed.
* Any Q/PF address outside `0x0480/62`: none documented; do not scan.

## Priority 5 — independent electrical validation

Follow [the Emonio validation procedure](emonia-validation.md). It needs no new
register request: it compares already stored cycles with the independent
instrument and records disagreements as observations.

## Expected information gain

| Step | New information | Not established |
|---|---|---|
| 1 | Whether the BMS mask region is exposed on each firmware | Presence, model, capacity |
| 2 | Manufacturer string, BMS version, cell type, pack layout, alarm words (if supported) | Nominal/usable kWh, cycle count, cell-level data |
| 3 | device_2 rated AC power | Any battery property |
| 5 | Sign, scale and phase-assignment evidence for total Q and P | Per-phase Q/PF, because the devices do not expose them |

No step in this plan can produce per-phase Q or PF from the inverters: those
registers return `0x0000` and are mask-declared unsupported on both devices.
