# Internal DC bus voltage research (v0.4.3b1)

Scope: review the documented `0x06CC` `Voltage_Bus` candidate, the associated
`0x06C0–0x06C3` capability mask, its existing definitions and stored evidence,
and prepare a separate bounded acceptance procedure. **No physical request was
made for this document.**

## 1. Documentation and definition review

| Item | Finding |
|---|---|
| Address / type | `0x06CC`, U16, FC03, read-only |
| Scale / unit | ×0.1 V |
| Documented name | `Voltage_Bus` / internal DC bus |
| Documented source | SOFAR G3 V1.22 workbook sheet 3 row 232; SOFAR 2021 protocol internal-information area (`06CC Voltage_Bus`, “Total BUS voltage”, U16 ×0.1 V, R) |
| Existing catalogue | **Yes.** `sofar_g3_aux_122_research/0.3.0-candidate2` adds `dc_bus_voltage` at `0x06CC`; candidate3, candidate4 and candidate5 inherit it. |
| Applicability field | “unknown for both physical firmware generations” (historical candidate wording) |
| Capability mask | `internal_measurement_mask` at `0x06C0`, 4 words (MASK64), documented by V1.22 row 224 and the 2021 PDF |
| Mask support for `0x06CC` | Stored mask words `[0, 504, 1, 65535]` = `0x000001F80001FFFF`; bit 12 (`0x06CC − 0x06C0`) is set. `0x06ED` (bit 45) is clear. |
| V1.22 confirmation | The workbook row 232 confirms the address, scale and name. It does not establish firmware behavior. |
| Read-only behavior | Documented as read (`R`), FC03 only; no write path exists in the project. |
| Measurement meaning | The 2021 document names it “Total BUS voltage”. It is **not** battery voltage and **not** PV input voltage; no independent reference has verified it. |
| Related documented registers | The 2021 document also lists `0x06CD` BUS positive, `0x06CE` BUS negative and `0x06CF` LLC bus. They are **not** defined or requested in this project; no read is proposed here. |

No additional catalogue version was created: the existing versioned definition
already records the address, type, scale, source and mask dependency. Duplicating
it in a new candidate would create an incompatible identity without adding
evidence.

## 2. Stored evidence (read-only inventory)

| Device | Successful `0x06CC` reads | Original words | Decoded value | Mask words | Mask status |
|---|---|---|---|---|---|
| ARI (`inverter_home`) | 2 | `[6843]`, `[6698]` | 684.3 V, 669.8 V | `[0, 504, 1, 65535]` | supported |
| Labor (`inverter_lab`) | 1 | `[6896]` | 689.6 V | `[0, 504, 1, 65535]` | supported |

Additional observations:

* ARI’s two reads came from bounded research snapshots with catalogue versions
  `0.3.0-candidate2` and `0.3.0-candidate3`.
* Labor’s second bounded snapshot recorded the mask read as
  `deferred_for_electrical_priority` and the DC-bus read as `mask_not_acquired`;
  this is a storage-recorded deferral, not a communication failure.
* The values (≈670–690 V) are higher than the stored battery voltage (≈395–406 V)
  and PV input voltage (≈350–354 V on ARI, ≈43 V on Labor). This is
  **consistent with** an internal DC bus, but no independent DC-bus reference
  measurement exists, so the physical meaning remains a documented candidate,
  not a validated measurement.
* The register words are preserved exactly; no scaling or substitution was
  applied.

## 3. Would additional requests be necessary?

Not to establish the definition: `0x06CC` and the mask are already defined,
stored and read-verified on both devices. A bounded physical run would only be
justified to investigate **temporal behavior** (for example, whether the bus
voltage responds to operating-state transitions) or to confirm the value under a
known independent reference. That run is separate from the operating-state
acceptance run and is not authorized here.

## 4. Mask status vocabulary

| Situation | Status |
|---|---|
| Valid mask, capability bit clear | `mask_declared_unsupported` |
| Mask unavailable or invalid | `capability_unknown` |
| Valid mask, capability bit set | documented candidate eligible for a separately authorized read |
| Mask was not requested or read | `mask_not_acquired` |

`mask_not_acquired` must not be used for a successfully acquired mask whose
capability bit is clear.

## 5. Proposed bounded acceptance procedure for `0x06CC` (not executed)

**Prerequisites**

* Operator explicitly authorizes this separate run and exclusive logger
  ownership; stop the graphical service and all other workers.
* Use the existing metadata/research channel; no second Modbus master, no
  selector/page writes, no scan.

**Approved requests (per device, FC03 only)**

| Order | Address | Words | Purpose |
|---|---|---|---|
| 1 | `0x06C0` | 4 | Read `internal_measurement_mask` |
| 2 | `0x06CC` | 1 | Read `Voltage_Bus` **only if bit 12 of the mask is set** |

* Catalogue: `sofar_g3_aux_122_research/0.4.0-candidate4` (or the assigned
  reviewed candidate that contains the same definitions).
* Bound: one mask read and, if supported, one DC-bus read per device per
  bounded session; no automatic repetition.
* If the mask is valid and the capability bit is clear: record
  `mask_declared_unsupported`, do not request `0x06CC`, and stop. This is not
  `mask_not_acquired`, which is reserved for a mask that was never requested or
  read.
* If the mask is unavailable or invalid: record `capability_unknown`; do not
  request `0x06CC`.
* Only a valid mask with the capability bit set makes the documented candidate
  eligible for the separately authorized read.
* If the DC-bus read fails: record the communication outcome and keep the
  electrical baseline untouched.

**Evidence to record**

* Exact original mask and bus words, request/response timestamps, latency,
  catalogue/decoder identity.
* Cycle/block context and whether the state read was present in the same
  bounded session (prefer a run without state to keep the experiment isolated).
* Battery and PV voltages from the same persisted session as context, without
  treating them as DC-bus validation.
* No electrical/energy calculation uses the DC-bus value.

**Termination and restoration**

* Stop after the bounded request count; close the transport.
* Do not modify private configuration or the production acquisition allowlist.
* Verify the operational database schema and existing evidence are unchanged
  apart from the bounded new rows.
* Do not combine this run with the operating-state acceptance run; separate
  authorization and separate bounded sessions are required.

A physical acceptance procedure for operating-state acquisition is documented
in [operating-state acquisition](operating-state-acquisition.md).
