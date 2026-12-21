# Extended diagnostics acquisition (v0.6.4)

This layer is **opt-in, read-only and disabled by default**. It extends the
existing owning electrical worker with a small number of reviewed FC03 block
reads after the essential AC/PV/battery cycle. It never changes the essential
1-second plan, never writes a register, never selects a firmware page and never
scans an address.

The plans are opt-in and disabled by default. Bounded physical acceptance was
completed on 2026-12-13; see the
[physical acceptance record](diagnostics-physical-evidence.md).

## Catalogue and request authority

The definitions live in the immutable research catalogue
`sofar_g3_aux_122_research@0.5.0-candidate6`, extending candidate5. Catalogue
presence is **not** request authorization. The fixed `PLANS` tuple in
`src/ari_sofar/diagnostics.py` is the reviewed allowlist; each block also
requires a successful capability-mask response and a supported bit for every
requested word.

| Plan | Interval | Capability mask | Reviewed blocks |
|---|---:|---|---|
| `fault_status` | 60 s | `0x0400` | `0x0405/18`, `0x0432/12` |
| `internal` | 60 s | `0x06C0` | `0x06C4/8`, `0x06CD/4` |
| `energy` | 300 s | `0x0680` | `0x0684/24` |
| `bms` | 300 s | `0x9000` | `0x900E/8`, `0x9018/4` |
| `system` | 300 s | `0x0400` | `0x0417/1`, `0x0418/11`, `0x0426/6`, `0x042C/6` |
| `battery_limits` | 3600 s | `0x0640` | `0x0644/2` |
| `battery_protocol` | 3600 s | `0x1040` | `0x1046/1` |
| `pcc_source` | 3600 s | `0x1040` | `0x1062/1`; `0x1060/1` only with a separately authorized mask exception |

The existing `0x06CC` DC bus remains owned by the v0.5.0 live catalogue and is
**not** duplicated here. `0x1069` PCC power deviation is documented in the
catalogue but is mask-declared unsupported on both currently known devices and
is not in any plan.

## Fault decoder

`src/ari_sofar/faults.py` contains the V1.22 fault map generated from the
manufacturer workbook sheet `Fault Bit Field Description`:

- 30 fault words, 480 numbered bits.
- 355 documented names/descriptions; unlisted numbers remain unknown.
- `CTDisconnect` is fault 45; `MeterCommFault` is fault 105.
- BMS communication faults 157–160 and the documented grid, battery, thermal
  and internal fault bits are included.
- The map version is `sofar-g3-v1.22-faults/1`.

The map is a documented candidate, not proof that protocol 1.08/1.36 uses the
same numbering. Raw words are always stored before the map is applied. The UI
distinguishes active documented bits, unknown active bits, inactive bits,
unavailable blocks and stale snapshots. It never claims that a zero bit means
fault-free or that a meter is healthy.

## Device-reported energy

The `energy` plan reads all twelve documented U32 counters at
`0x0684–0x069B` with the documented high-word-first order and scales of
0.01 kWh (today) and 0.1 kWh (total). This is a **separate device-reported
layer** from the existing sample-integrated energy. It never replaces
historical integration. Daily reset timezone, rollover and continuity remain
unresolved.

## Internal electrical diagnostics

The `internal` plan covers `0x06C4–0x06CB` and `0x06CD–0x06D0`: leakage
current, bus balance current, phase DC current/voltage components, positive
and negative bus voltages, LLC bus voltage and buck-boost current. The existing
`0x06CC` value is not redefined.

## BMS-origin measurements

The `bms` plan reads `0x900E–0x9015` and `0x9018–0x901B`. The engineering
unit of `0x900E` is not established (observed values contradict the assumed
percentage), so it is presented as an unresolved raw value. BMS remaining
capacity, total voltage/current, average cell temperature, SOC/SOH, two
protection words and the BMS version components. Inverter-origin battery
measurements remain separate; neither source replaces the other. The BMS
current sign convention and protection-bit meanings remain unresolved.

`0x0667` total battery power is handled as a separate versioned signed
interpretation (`battery-total-power/1`) of the already stored U16 raw word.
The original raw definition is not rewritten.

## System diagnostics

The `system` plan reads documented subranges only: grid-connection countdown,
ambient/heat-sink/module temperatures, generation/runtime minutes, insulation
resistance and inverter clock components. Reserved gaps are not read. The
clock does not establish a timezone or a daily-counter reset boundary.

## Battery configuration context

`0x0644`/`0x0645` are documented pack charge/discharge current limits; their
dynamic BMS authority is unverified. `0x1046` is the inverter-held BMS
communication protocol selection (code 11 documented as BTS 5K). These are
configuration context, not electrical measurements.

## PCC context

`0x1062` is a configured CT ratio, not proof of the physical CT. `0x1060` is
the inverter PCC sample-mode configuration; it is mask-declared unsupported on
both known devices and remains behind an explicit reviewed exception that is
**disabled by default**. `0x1069` is documented but mask-unsupported and is not
requested. No CT/PT correction is applied to any inverter measurement.

## Storage and scheduling

No database migration is required. Diagnostic snapshots use the existing
`auxiliary_snapshots`, `auxiliary_blocks` and `auxiliary_values` tables with
`kind = diagnostics_<plan>`. Each multi-field block stores one JSON value with
every field's address, word offset, raw words, scale, unit, source and semantic
status. Raw block words are committed before decoding.

The job processes one block per completed electrical cycle. It reads a mask
first, caches it for the worker session, skips unsupported blocks and defers
when the remaining time to the next essential start is below the conservative
latency estimate. It never opens a second connection or overlaps requests.

### Fair, bounded plan scheduling

Normal adaptive diagnostic selection uses earliest-deadline-first (EDF) over
the fixed reviewed plan tuple. Each plan's `next_due` is an absolute deadline
computed from its last completed snapshot (`completion + reviewed interval *
diagnostics_interval_scale`); while a plan is overdue its deadline stays
unchanged. When several plans are due, the earliest deadline is served first
(ties retain catalogue order). Because completion advances only that plan's
deadline into the future, frequent 5/10 s plans at the head of the catalogue
cannot starve 60/300/3600/21600 s plans at the tail. Each selected plan still
completes only its fixed reviewed block list one block per cycle, and
electrical-priority deferral still prevents diagnostics from delaying the
one-second core cycle. Priority-refresh and control-hold paths retain their
existing deadline-aware selection.

## Snapshot integrity and freshness

A started or in-progress snapshot never replaces the last completed
observation. The API reports the newest terminal snapshot as the evidence
basis, the newest attempt separately (including in-progress and recorded block
count), the newest successful observation of every block with its own
timestamp, the last failure, and per-block reviewed/supported/acquired/
unsupported/unread word coverage. Keyboard-visible technical evidence keeps the
original words, addresses, catalogue and decoder identities.

Freshness distinguishes the target interval from the actual observation age:
an observation older than its target is `overdue` but still usable, and only
older than twice the target is `stale`. A fault state is never stated without
evaluated fault words.

## Phase 4.1 read-only control-readiness schedule (candidate8)

`registers/sofar_g3_aux_122_candidate8.toml` (`0.7.0-candidate8`) is an
additive catalogue extending the immutable candidate6 definitions with
`remote3_mask`, `passive_timeout`, `passive_timeout_action`,
`passive_manual_gdes`, `passive_battery_min` and `passive_battery_max`.
Candidate6 remains loadable and retains its documented v0.6.4 schedule.
Catalogue presence is never request authorization; `DiagnosticsJob` selects
the fixed versioned `CONTROL_PLANS` schedule only for candidate8.

| Control plan | Interval | Capability mask | Reviewed FC03 blocks |
|---|---:|---|---|
| `fault_status` | 10 s | `0x0400` | `0x0405/18` split into mask-supported runs, `0x0432/12` |
| `bms` | 10 s | `0x9000` | `0x900E/8`, `0x9016/2` |
| `battery_limits` | 5 s | `0x0640` | `0x0644/2` |
| `energy_storage_mode` | 5 s | `0x1100` | `0x1110/1` |
| `passive_configuration` | 10 s | `0x1180` | `0x1184/2`, `0x1187/6` |
| `battery_configured_limits` | 3600 s | `0x1040` | `0x104B/2` |
| `bms_version` | 300 s | `0x9000` | `0x9018/4` |

The existing non-control plans (`internal`, `energy`, `system`,
`battery_protocol`, `pcc_source`) remain in the same reviewed schedule for
compatibility. `remote1_mask` (`0x1100`) and `remote3_mask` (`0x1180`) are
re-read on a bounded session TTL (`300 s`) and on reconnect; a failed periodic
revalidation fails closed rather than reusing stale capability bits. The
optional per-device `diagnostics_interval_scale` multiplier (default `1.0`) can
slow plans on a constrained transport without changing freshness deadlines.

### Remote on/off read-only addition (candidate10)

`registers/sofar_g3_aux_122_candidate10.toml` (`0.9.0-candidate10`) extends the
immutable candidate9 definitions with only `remote_on_off_control` (`0x1104/1`,
U16: `0 power_off`, `1 power_on`). `DiagnosticsJob` selects the candidate10
schedule only for that catalogue version, preserving candidate6/8/9 schedules:

| Control plan | Interval | Capability mask | Reviewed FC03 block |
|---|---:|---|---|
| `remote_on_off` | 10 s | `0x1100` | `0x1104/1` (single) |

This is read-only acquisition only; the catalogue `RW` documentation label is
never write authorization. The gateway must authorize the exact `0x1104/1`
FC03 read interval separately; a rejected read remains a transport error, not
an inverter communication failure. On 2026-12-18 the exact interval was added
to the gateway read allowlist (read intervals `34 → 35`; later the exact
`0x1104/1 {0,1}` write rule was separately deployed, making six command rules
with the prior five preserved) and production ARI candidate10 acquisition
verified fresh raw `[1]` (`power_on`) at `18:16:51Z` and post-write-rule at
`18:23:28Z`; Labor remained candidate8 on the earlier read-only configuration
at that increment (later equal-access correction prepares independent Labor
remote-RTU control/gateway rules without transmitting writes).

Auxiliary/block errors distinguish `modbus_exception`, `communication_error`
and transport/configuration rejections (`transport_error`, for example a
gateway read-allowlist rejection). A rejection is never counted as an inverter
communication failure. Multi-field blocks preserve signed I32 high-word-first
values (`Gdes/Blo/Bup`), raw words and unresolved sign status. BMS alarm words
and protection words remain raw bitfields with unresolved bit meanings; zero
is never claimed alarm-free. Fault coverage remains incomplete when a reviewed
fault word is declared unsupported by the capability mask.

## Viewer independence

Device details renders the stored essential evidence (Overview, Internal
measurements, Battery/BMS, PCC & meter, Firmware & identity, Raw evidence)
independently of the diagnostics policy. Extended diagnostics are requested in
parallel with the drawer and applied only after those sections exist, so a
disabled policy, an empty `plans` object, or a failed request cannot suppress
existing content. The diagnostic sections themselves always state their
availability: disabled by policy, configured but not yet observed, not acquired,
or unavailable. Background measurement refreshes (one per completed cycle) never
abandon an in-flight drawer render.

## Physical acceptance

Bounded physical acceptance of the mask gating and of every reviewed plan was
performed on both installations on 2026-12-13 and is recorded in the
[physical acceptance record](diagnostics-physical-evidence.md). The plans
are activated with `diagnostics_policy = "adaptive"`; the `0x1060` mask
exception remains disabled. Acceptance does not validate semantics: every new
value stays `documented_unverified` until independent validation.

## Limitations

- The fault map and all new measurements remain `documented_unverified`.
- The BMS current sign, protection bits, version formatting and cell-type codes
  remain unresolved.
- Device-reported energy is not a validated billing or accuracy measurement.
