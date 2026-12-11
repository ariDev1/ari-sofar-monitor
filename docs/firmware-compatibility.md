# Firmware and protocol applicability

The SOFAR application observations supplied by the user show two distinct inverter firmware and protocol generations. Private inverter serials and site wiring details belong in ignored local reference metadata, **not** this document, tracked fixtures, or example configuration. The application observations are **not locally acquired Modbus values**.

| Device | User-reported model | User-reported DSP/ARM | User-reported protocol | Register compatibility |
|---|---|---|---|---|
| `inverter_home` | HYD 10KTL-3PH | V120005 | 1.36 | Unknown for V1.22 definitions |
| `inverter_lab` | HYD 8KTL-3PH | V112351 | 1.08 | Unknown for V1.22 definitions |

The manufacturer-looking 2021 G3 protocol and V1.22 workbook are **documented candidates**, not firmware release notes. The [manufacturer download center](https://downloads.sofarsolar.eu/) has product/firmware materials, but no verified mapping from these protocol documents to both physical firmware builds or the Austrian safety profile has been established. Auxiliary candidate1/2/3 snapshots retain *unknown firmware applicability* despite successful local reads. Bounded FC03 reads of 0x0044 and the master/slave and communication-chip version blocks matched the user's previously reported protocol/DSP strings on both devices; the communication-chip value also matched those strings but is **not proof** of an ARM firmware identity. The historical live electrical catalogue `sofar_hyd_g3/0.1.0` is unchanged. Reject cross-revision physical-semantic comparison when interpretation or units diverge. Documented mask accessibility alone does not establish physical correctness.

An application error when attempting to enable Unbalanced Support at home does **not** prove the current stored state, reveal the rejecting component, or prove firmware causation. Disabled Parallel Control is already satisfied as a reported prerequisite. No repeated operation, writes, firmware change, or physical setting change is proposed.
