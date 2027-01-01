# Home / laboratory configuration comparison — evidence status

Initial table below records **user-supplied reference information only**. Subsequently, bounded FC03-only mask-gated snapshots were acquired into the **private** operational database; the SETTINGS drawer exposes exact words, decoder/source/version and observation time locally, while `/api/v1/auxiliary/comparison` distinguishes an observed word difference from a confirmed comparable semantic difference. Do not copy private configuration snapshots into public Git. The actual side-by-side findings belong in the operator's private research report and task response, not in this tracked file. No private serial, logger identity, or installation-specific connection details are published here.

| Research question | Home | Laboratory | Current evidence |
|---|---|---|---|
| Inverter power rating | 10 kW | 8 kW | User-reported; model difference, not a proven cause |
| DSP/ARM firmware | V120005 | V112351 | Locally read master/slave candidate blocks matched these strings; communication-chip string also matched, but ARM identity is not proven |
| Protocol version | 1.36 | 1.08 | User-reported and locally read via BCD candidate (`01.36`/`01.08`); compatibility with inspected documents unresolved |
| Battery firmware | Different versions | Different versions | User-reported; no local BMS firmware evidence |
| Unbalanced Support stored state | Locally readable | Locally readable | See private snapshot for exact words; physical-semantic applicability and app FAIL cause unknown |
| Parallel Control | Locally read candidate | Locally read candidate | Both raw candidate values in private evidence; app equivalence unverified |
| Energy Storage Mode | Self Use as physically inspected | Locally read candidate | Local `0x1110` read on both; exact values in private evidence, unknown firmware applicability |
| EPS Mode | **Physically confirmed enabled by operator LCD photographs dated 2026-12-19**; exact enum pending fresh read | 2026-12-14 digital `1`; fresh read pending | ARI's earlier 2026-12-14 digital `0` is historical only and must not be presented as current configuration. Operator-supplied schematic (provided by the operator) places Emonio upstream of the experimental DC circuit supply and CHINT inverter branch (operator-provided topology, not independently verified wiring). |
| Feed-In Limitation Mode | Disabled as physically inspected | Locally read candidate | Local `0x1023` read on both; exact values in private evidence; equivalence to app terminology unverified |
| PCC Power Bias / Purchase Control | Unknown | Unknown | No applicable register definition located |
| Reactive / PF settings | Locally read candidates | Locally read candidates | Remote control flags/setpoints read; not proof of all grid-profile reactive functions |
| Battery charging limits | Unknown | Unknown | DOD/EOD candidates read, not BMS charging permission/current/power limits |
| Meter ConnectNum | App displays 0 | Unknown | Meaning unresolved; **not evidence of failed communication** |

The user's independently verified phase assignments and physical isolation observations are reference context, not a basis for asserting equivalent complete electrical operating conditions. Firmware and installation-generation differences are investigation candidates, not demonstrated causes of signed active-power behavior. Raw/decoded live electrical readings from earlier releases retain their original provisional semantics. No conclusion can yet explain the home app's FAIL response.

The user's later **On Grid isolation experiment** is separately documented in [transition research](on-grid-transition-research.md): the imbalance did not require the external experimental circuit or output loads. It is not a recorded local state transition.
