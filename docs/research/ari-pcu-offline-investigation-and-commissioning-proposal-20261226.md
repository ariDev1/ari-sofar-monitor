# ARI PCU selector firmware semantics, offline one-shot investigation and minimal live commissioning proposal (2026-12-26)

Status: **offline implementation and operator-approval preparation only.**
No live selector write, gateway change, gateway restart, deployment, inverter
operating-parameter change, production database/config access, or Labor access
was performed. The permanent autonomous EMS profile remains **mode 3, Gdes 0 W,
Blo 100 W, Bup 400 W**, and all existing restoration obligations remain intact.

## 1. Manufacturer definitions, supported write function and firmware semantics

### Manufacturer documents

Reviewed SOFAR HYD/G3 Modbus Protocol **V1.39** §5.8.1/§5.8.2 and the **V1.22**
workbook (`Address Description` PCU area and `Version update log`), together
with the prior PCU research documents:

| Register | Definition in V1.39 / V1.22 | Access | Finding |
|---|---|---|---|
| `0x6004/1` | Total number of PCUs online (`PCU_Number`), `U16` | RO | Aggregate online population count; not a per-module list |
| `0x6010/1` | PCU code/ID (`PCU Code` / `PCU_ID`), `U16`, V1.22 notes one-based module numbering | RO | Selected-module identifier ordinal; firmware echoes the selected ordinal |
| `0x6011–0x601A` (10 words) | PCU serial number, ASCII high-byte first in both tables; V1.22 update log conflicts by saying `ASCII -> U16` | RO | V1.22/V1.39 addressed table is ASCII; keep raw words authoritative and treat ASCII decoding as a documented candidate |
| `0x6020/3` | State `U16`, internal chassis temperature `U16 ×1 °C`, radiator 1 temperature `S16 ×1 °C` | RO | Selected-module telemetry only |
| `0x602C/4` | HV voltage `U16 ×0.1 V`, LV voltage `U16 ×0.1 V`, LV current `S16 ×0.1 A` charge positive, LV power `S16 ×0.01 kW` (10 W/LSB) charge positive | RO | Selected-module low-side only; no PCU high-side current/power register exists |
| `0x6044/1` | PCU query control word / `PCU_Inquire`, `U16`, range `[1, 32]` | RW | Global selected-module selector; readback is selector state, not a measurement |

Write function: V1.39/V1.22 mark `0x6044` RW but do not enumerate FC06 versus
FC16 per row; the reviewed later protocol statements and repository command
policy document **FC `0x10` (FC16) only** for writes. The gateway has no
generic write endpoint and no `0x6044` command rule. No FC06 or selector write
rule is added by this work. Any future selector write must be an exact,
separately approved FC16 single-register rule and must never be usable by the
autonomous EMS credential.

### Additional firmware evidence (identical V120005 packages)

Both `V120005` firmware packages contain the same `ESHV_ARM.bin`:

SHA-256 `71a34724dd18dc0f6175c824ac4dd7a92b3d550404abec79e0d3a77eaf9f2bc9`.

Static ARM Thumb-2 inspection at the supplied offsets confirms:

* **`0x39174` selected PCU telemetry population.** The routine receives a
  zero-based selector index, computes `selector + 1` (one-based served number),
  reads the module table online count at `[module_table + 4]`, and populates the
  response block. It writes the selected serial words from the selected module
  slot (high-byte-first byte pairs) at the `0x6011–0x601A` positions.
* **`0x39180` population validation.** It compares the one-based selector with
  the online count byte (`count < selector + 1` branches to `0x392b2`), then
  maps the ordinal to an online slot via the module bitmap (`0x3ebd8`); an
  out-of-range slot (`>= 8`) also branches to `0x392b2`. The failure path is a
  bare return: it **does not clear or rewrite the response buffer**, so an
  invalid selection can serve the previous module's telemetry/identity words.
* **`0x39196` online count.** Stores the module-table online count `[r4 + 4]`
  into the response word for `0x6004`.
* **`0x3919A` served module identity.** Stores `selector + 1` into the response
  word for `0x6010`. This value echoes the selector/ordinal; it is **not** an
  independently read hardware identity. The `0x6011–0x601A` serial words are
  populated from the selected slot but are also stale if validation fails.
* **`0x29D72` selector-dependent telemetry preparation.** Reads the selector
  byte from the firmware RAM mirror at `0x4001A10 + 8`, subtracts one, and calls
  `0x39174`; the response assembly then copies that buffer. An invalid value
  leaves previous telemetry in the response buffer.
* **`0x29F36` selector readback.** Copies the halfword selector mirror at
  `0x4001A10 + 8` into the selector response word. It is a firmware RAM mirror
  readback, not an independent PCU hardware confirmation and not proof that a
  different physical module is being served.
* **`0x236F8` selector write handling.** Accepts only exact register `0x6044`,
  requires a single-word request, rejects zero, extracts the request word via
  `0x5536c`, checks it is `<=` the firmware runtime limit byte at
  `0x3ec1c + 0x5000 + 0xE19`, then stores the U16 value into the RAM mirror at
  `0x4001A10 + 8` and returns success. It performs no independent module
  identity confirmation.

Consequence for acquisition: selector readback equals the requested value and
`0x6010` equals the same ordinal are necessary but insufficient evidence of
module identity. A transaction must also verify the population gate, require a
fresh post-write serial/identity response (`0x6011–0x601A`) that differs from
the captured original module, reject stale timestamps, and restore/verify both
the original selector and original serial identity. The minimal gateway
read-only additions prepared for approval are only `0x6004/1` and
`0x6010/11`; the deployed PCU monitoring intervals `0x6020/3`, `0x602C/4` and
`0x6044/1` remain unchanged.

## 2. Offline one-shot investigation transaction (implemented)

`src/ari_sofar/local_acquisition/pcu_investigation.py` implements an
offline-only, transport-agnostic state machine. It refuses construction with
`offline=False`; there is no API endpoint, gateway write credential, command
rule or production transport write method added. It records every request and
response with raw words, outcome, error category, latency and UTC timestamps.

Sequence:

1. Read original selector `0x6044/1`; require it to be PCU 1; no write if not.
2. Read online population `0x6004/1`; require `>= 2` and valid range; no write
   otherwise.
3. Capture PCU 1 identity `0x6010/11`, state/temperatures `0x6020/3`, and
   electrical `0x602C/4`; require `0x6010` module ID to match selector 1.
4. Issue exactly one offline FC16 selector write `0x6044/1 = [2]`.
5. Read selector `0x6044/1` and require `[2]`.
6. Read PCU 2 identity `0x6010/11`; require module ID 2, response timestamps
   after the target write, and serial/identity words distinct from PCU 1
   (rejecting the firmware stale-buffer case where selector reads 2 but old
   identity returns).
7. Capture PCU 2 state/temperatures `0x6020/3` and electrical `0x602C/4`.
8. Issue exactly one FC16 restoration write `0x6044/1 = [1]`.
9. Read restored selector `0x6044/1` and require `[1]`.
10. Read restored identity `0x6010/11` and require exact match to the PCU 1
    identity captured before selection.

Explicit failure handling: no read/write is retried; at most one target write
and one restoration write are issued. A communication failure, stale response
(timestamp before step/previous response/selector write), selector mismatch,
identity mismatch, or synthetic interruption after the target write transitions
to the restore-once verification path. A restoration write failure, selector
mismatch, identity mismatch or unavailable restoration produces
`outcome="restoration_failure"` or `"interrupted"` with
`restoration_required`/`restoration_verified` flags; no automatic repeated
write is attempted. The result preserves `selector_writes`, all `steps`, raw
words, module blocks, verification flags, errors and
`sequential=true`/`simultaneous=false`.

Exclusive-owner integration: `LocalAcquisitionOwner.queue_pcu_investigation`
and `run_pcu_investigation_offline` accept only an offline transaction bound to
the owner's existing transport. The owner rejects competing transports, checks
ownership before starting, and advances at most **one** transaction action per
cycle only after the unchanged essential acquisition and due protection/control
reads, only when cycle-budget slack remains and the per-cycle control cap
allows it. Scheduled select-module PCU polling is suspended while the
transaction is active so it cannot race the selector; essential 1 s acquisition
and protection cadence keep priority. No second poller or gateway client is
created.

## 3. Viewer and module-scoped energy support (prepared)

The existing Battery PCU panel remains the selected-module panel for normal
read-only acquisition. When a successful offline/approved one-shot result with
restoration verification is present in the snapshot, `snapshot_to_latest`
projects separate module-scoped channels
`pcu_module_1_*` and `pcu_module_2_*` (identity, candidate serial, state,
temperature, HV/LV/current/power) with each module's own raw words, capture
order/timestamp and `source="omarchy_pcu_investigation"`. The Viewer renders
two module cards inside the existing Battery PCU panel, labels the capture
**sequential one-shot · not simultaneous**, keeps each module's timestamp
separate, and never computes a cross-module aggregate or a simultaneous claim.
An investigation result with failed restoration or interrupted/non-success
outcome is not projected as fresh dual-module measurements.

Integrated PCU energy remains strictly module-scoped:
`integrated_pcu_<module>_lv_{charge,discharge,net}_wh` continues to be fed only
from the continuous selected-module low-side power sample with gap-safe
integration, never from sequential one-shot captures and never blended across
modules. The existing PCU 1 monitoring and energy path is unchanged.

## 4. Minimal gateway allowlist additions (prepared; not applied live)

Repository example `config.gateway.example.toml` now contains the exact two
additional read-only intervals (relative to the deployed 72-interval ARI
allowlist which already contains `0x6020/3`, `0x602C/4`, `0x6044/1`):

```toml
[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x6004
quantity = 1

[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x6010
quantity = 11
```

No `0x6000/4` mask interval, `0x6024/8` alarm/fault block, write rule,
command credential, autonomous token change or Labor change is proposed.
Expected post-change allowlist count if applied to the current ARI config:
**74** intervals. Gateway command write rules must remain byte-for-byte
unchanged.

## 5. Exact minimal live commissioning proposal for operator approval

**Nothing below is authorized or executed by this task.** It is the minimal
staged proposal; each stage requires explicit operator approval and a separate
maintenance window/evidence record.

### Stage 1 — read-only population and identity validation (no selector write)

1. Preflight: confirm ARI only (`inverter_home`, `V120005/01.36`, channel
   `inverter_1`, slave 1); Labor untouched; permanent EMS desired/actual
   `3 / 0 / 100 / 400` with timeout 0/action 0 and restoration obligation
   preserved; autonomous lease healthy; gateway command-write counters
   unchanged; back up remote gateway config with mode `0600` and record SHA-256.
2. Add **only** `0x6004/1` and `0x6010/11` to
   `[[channels.inverter_1.allowlist]]` slave 1 (72 → 74 intervals); keep
   `0x6020/3`, `0x602C/4`, `0x6044/1` and all command rules/credentials
   unchanged; validate config before and after atomic replacement; one
   controlled `ari-sofar-gateway.service` restart; verify session, reachable
   status, 74 intervals, no quarantine, EMS reacquired/active and
   `write_count_boot` unchanged.
3. Execute the bounded read-only sequence through the **existing exclusive
   local acquisition owner** (no new gateway client/poller), only in idle
   acquisition slack: `0x6044/1 -> 0x6004/1 -> 0x6010/11 -> 0x6044/1`.
   Preserve raw words, request/response timestamps and gateway session ID.
   Gate to Stage 2: online population ≥ 2; selector unchanged at 1;
   `0x6010 == 1`; full serial/identity captured; no selector write occurred.
   If any gate fails, stop and revert the allowlist/restart under approval.

### Stage 2 — single offline-designed selector-switch transaction (requires separate explicit approval)

Prerequisites: Stage 1 passed and independently confirms PCU population and
PCU 1 identity; separate code review approval adds an exact gateway FC16 rule
`0x6044/1` with `allowed_values = [1, 2]` bound only to a distinct manual
commissioning token (never the autonomous credential), plus a live adapter to
the same owner-scheduled transaction and a durable restoration-obligation
record before the first live selector write. No generic write, FC06, scan or
automatic retry is permitted.

1. Maintenance preflight: re-confirm EMS `3/0/100/400`, lease/restoration
   state, Labor untouched, no competing serial owner; record baseline gateway
   status, audit/write counters and raw selector/identity.
2. Run the implemented one-shot sequence once:
   `actual selector=1 -> population 0x6004/1 -> PCU 1 identity/state/electrical
   -> single FC16 0x6044=2 -> verify selector=2 + fresh distinct PCU 2
   identity -> PCU 2 state/electrical -> single FC16 0x6044=1 -> verify
   selector=1 + original PCU 1 identity`.
3. Acceptance gates: exactly two selector write acknowledgements (one target,
   one restore); no automatic retry; PCU 2 identity differs from PCU 1;
   restored selector=1 and restored identity equals original PCU 1; raw
   evidence/timestamps complete; protection acquisition cadence/budget
   preserved; permanent EMS profile/lease/restoration obligation unchanged;
   no inverter operating parameter write; Labor untouched.
4. Stop/recovery: on any stale response, identity mismatch, interruption or
   restoration failure, stop immediately; do not repeat the target write or
   auto-retry. If restoration is not verified, perform operator-supervised
   restoration of `0x6044=1` through the exact approved rule and verify
   selector+PCU 1 identity before exiting maintenance; preserve failure event
   and raw evidence.

Only after Stage 2 acceptance may the separately authorized Viewer dual-module
display be considered for live presentation; normal monitoring continues to
use the existing selected-module read-only path until then.

## 6. Focused synthetic regression tests (offline only)

`tests/test_pcu_telemetry.py` covers: bracket/selector read-only group and
30 s module energy; module-scoped energy separation; offline one-shot happy
path with exact read/write order, raw words/timestamps and restoration;
population gate with zero writes; live-mode refusal; stale response and identity
mismatch restore-once behavior; interrupted transaction restoration; restoration
write failure/stuck selector with explicit `restoration_failure` and no repeated
writes; owner priority (essential reads first, bounded cycles, one step per
cycle, protection/control preserved, no second client); snapshot projection into
separate `pcu_module_1_*`/`pcu_module_2_*` Viewer channels with sequential/not
simultaneous flags and no module-2 energy from one-shot captures; and minimal
read-only gateway example allowlist checks. Results are reported in the task
completion response after the focused run.


## Stage 1 live result and Stage 2 production integration follow-up (2026-12-26)

Stage 1 was executed read-only on ARI and confirmed two PCUs online, selector
1, complete PCU 1 identity, permanent EMS `3/0/100/400`, `write_count_boot=7`,
and preserved restoration obligation (private evidence:
`.private-evidence/pcu-stage1-20261226T090441Z/`). Stage 2 production
integration (dedicated commissioning credential/rule, durable selector
restoration journal, live owner adapter, adjacent battery/BMS capture, energy
balance and deployment/rollback/supervised procedure) is documented in
[ari-pcu-stage2-production-integration-commissioning-20261226](ari-pcu-stage2-production-integration-commissioning-20261226.md).
The single supervised PCU 2 investigation subsequently completed with exactly
two selector writes, verified restoration, resumed autonomous EMS and the
temporary commissioning endpoint disabled; private raw evidence remains
outside Git.
