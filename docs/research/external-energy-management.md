# External energy management (EMS) and Passive Mode research

Date: 2026-12-16. Repository baseline: v0.9.2.1 / schema v9 (unchanged).
Branch: `research/external-energy-management`.

**Scope and safety result:** this work is read-only research plus a disabled
diagnostic/catalogue foundation. No Modbus write, Passive Mode activation,
inverter/battery/grid/firmware setting change, production database migration or
configuration edit was performed. Read-only live acquisition was executed on
both local inverters with exclusive communication ownership: the production
monitor service was stopped for the probe and restored; for ARI, only the
reviewed FC03 read intervals were temporarily added to the private Omarchy
gateway allowlist with separate operator authorization, then restored
byte-for-byte and hash-verified. No viewer/EMS was installed on Omarchy. Raw
probe evidence and private configuration remain outside Git. Details and
sanitized results are in [passive-mode-registers](passive-mode-registers.md).

## 1. Direct answers to the engineering questions

### Can the actual SOFAR inverter be controlled by an independent EMS?

**Yes in the documented protocol, but not yet physically verified for control
on these local inverters.** Both local HYD units expose documented external
control registers over Modbus (FC03 readback and manufacturer-documented FC
16/write paths): remote on/off, remote active/reactive/PF control, energy
storage mode selection including `3 = Passive`, timed/TOU/peak-shaving modes,
and the Passive Manual setpoints `Gdes`/`Blo`/`Bup` plus timeout/action.
However:

* This repository/phase implements **no write path**. The gateway protocol
  `ari-rtu-gateway/1`, transports, monitor service and browser remain FC03
  read-only. Manufacturer `RW`/`RWV` labels are documentation of device
  capability, not application permission.
* Local read-only evidence confirms that both devices currently report
  self-use mode (`0x1110=0`), remote control flags inactive (`0x1105=0`),
  neutral passive setpoints (`0x1187/0x1189/0x118B = 0 W`), passive timeout
  disabled (`0x1184=0`) and the Passive capability mask supported. No local
  write/controlled activation has been performed.
* Independent EMS control therefore requires a **separate, explicitly
  authorized write-capable controller/service**, not an extension of the
  read-only monitor UI. See [ems-architecture](../ems-architecture.md).

### Which control functions are documented (and which are only read-verified)?

| Function | Documented register(s) | Local status (2026-12-16 read-only) | Qualification |
|---|---|---|---|
| Remote on/off | `0x1104` | Both raw `[1]` → power on; mask supported | Current state read-verified; actual off/on actuation not tested |
| Remote active power export/import limits | `0x1105` bit 0 enable, `0x1106/0x1107` (0.1 %, 0..100.0 %) | Both flags `[0]`, limits `[1000]` = 100.0 % | Inactive/default; percentage semantics and priority unverified dynamically |
| Remote reactive power / power factor | `0x1105` bits 1–2, `0x1108` (I16 0.1 %), `0x1109` (I16 0.01 p.u.) | Both flags inactive, `0x1108=0`, `0x1109=100` = 1.00 p.u. | Signed semantics documented, not dynamically validated |
| SVG fixed reactive power | `0x110C` (I16 0.1 kvar, V1.22 only) | Mask **unsupported** on both; not requested | Unavailable by capability mask; not zero |
| Remote response settings | `0x110A` limit change rate %, `0x110B` response time 0.1 s | Both `[100]` = 100 %, `[1]` = 0.1 s | Inactive/default context; dynamic effect unverified |
| Energy storage modes | `0x1110` U16: 0 self-use, 1 TOU, 2 timed, 3 Passive, 4 peak shaving (V1.22 also names 5 off-grid/6 generator; community mentions 7) | Both `[0]` self-consumption; mask supported | Only mode 0 currently read; 5/6/7 intentionally unknown; mode 3/Passive not physically activated |
| Timed charge/discharge enable | `0x1112` bit0 charge/bit1 discharge; rule selector `0x1111` and blocks `0x1113–0x111F` | Both `[0]` disabled; selector intentionally not requested | Read-only; write/EOF/EEPROM behavior untested |
| Time-of-use / peak-shaving rules | `0x1120–0x112F`, `0x1130–0x113F` | Mask bits supported by Remote1 mask; **not requested** in this plan | Selector/write semantics require separate authorization |
| Passive timeout + action | `0x1184` U16 seconds (0 disables); `0x1185` 0 force standby, 1 restore previous mode | Both `0` s disabled, `0` force standby; mask supported | Read-verified; fallback timeout behavior untested |
| Passive desired grid power `Gdes` | `0x1187` I32 W, high word first | Both `[0,0]` = 0 W; mask supported | Documented sign: + import (grid→system), − export (system→grid); control effect/sign under load not locally validated |
| Passive battery minimum/maximum `Blo`/`Bup` | `0x1189/0x118B` I32 W, high word first | Both `[0,0]` = 0 W; mask supported | Documented sign: + charging, − discharging; 2021 PDF row 1189 has a copy/paste conflict; bounds/clamping/BMS interaction untested |
| Passive manual grid buy/sell bounds and Passive scheduler | `0x118D–0x11A9` (2021 PDF only; absent V1.22 table) | Mask bits supported on both; **not requested** | Conflicting/legacy definitions unresolved; must not be used without separate documentation/authorization |
| Internal phase/unbalanced support | `0x1038` (prior research; both `[1]` enabled), `0x1023/0x1024` feed-in disabled | Existing stored evidence | Not an independent EMS per-phase target; effective control behavior unresolved |

**Bottom line on “verified control functions”:** local read-only verification
covers availability/capability masks and current readback values. No
manufacturer-documented control *action* (passive mode entry, Gdes response,
battery power bound response, timeout fallback, remote power limit, phase
behavior) has been physically verified by writing to either inverter.

### Independent battery power?

**Documented, not yet physically verified.** Passive Mode defines battery
power bounds `Blo`/`Bup` (`0x1189/0x118B`, I32 W, high word first, positive
charging / negative discharging). This is the documented mechanism for an
external EMS to influence battery charge/discharge power independently of the
inverter's self-use algorithm. Limits and qualifications:

* The protocol describes battery **minimum and maximum** charge/discharge power
  in Manual/Passive mode, not a guaranteed exact battery power setpoint.
* `Gdes` simultaneously specifies a grid-power target; how the inverter
  arbitrates PV, load, battery bounds, `Gdes`, anti-reflux/feed-in limits,
  Unbalanced Support, EPS and BMS/SOC/temperature/rated limits is
  manufacturer-internal.
* `Blo ≤ Bup`, exact clamping, asymmetric window behavior and response speed
  are not documented in the inspected sources and not locally tested. The
  community “battery saver” pattern (`Gdes=0`, `Blo=0`, `Bup=max`) is a
  corroborating implementation observation only.
* No independent per-phase battery power or independent phase AC control is
  documented.

### Direct PCC power?

**Documented via Passive `Gdes`, not locally validated dynamically.** `0x1187`
is an I32 W desired grid power in Manual/Passive mode. Both inspected
manufacturer documents explicitly state positive = grid to system (import),
negative = system to grid (export). This is a direct total PCC/grid power
target in the protocol sense, not the same as remote export/import percentage
limits or anti-reflux calibration. Important caveats:

* Local readback is `[0,0] = 0 W` on both, with `0x1184` timeout disabled and
  mode self-use; no Passive activation exists.
* V1.22 marks the passive registers volatile; community experience cautions
  that EEPROM write endurance is not publicly proven, so writes must be rare
  and change-only until resolved.
* The `Gdes` sign is opposite/related to telemetry conventions and must be
  confirmed against actual import/export at a safe low power before any control
  loop; do not infer from `0x0488` raw sign (local catalogue marks sign
  unvalidated).
* Exact tracking accuracy/filtering, deadband, ramp rate, interaction with
  active export/import limits and timeout fallback remain manufacturer-internal.

### Independent AC phases?

**No documented independent per-phase external control target was found.**
Reviewed remote/passive registers provide total `Gdes` (I32 W), battery min/max
(I32 W), total reactive power/PF and active power percentages. Unbalanced
Support (`0x1038`) is an inverter-side capability/mode, not a writable
per-phase EMS command in the inspected protocol. Per-phase compensation
targets, phase prioritization and internal feedback remain
manufacturer-internal. Any claim of independent L1/L2/L3 setpoints would be
unsupported speculation.

### What remains manufacturer-internal / unresolved?

* Internal PCC feedback algorithm: source selection (`0x1060` mode 0/1/...),
  filtering, gain, deadband, delay, telemetry vs control feedback identity.
* Phase-balancing/Unbalanced Support algorithm, per-phase priority, and why
  the home app reported enabling failure while `0x1038` reads enabled.
* Exact Passive control arbiter: how `Gdes`, `Blo`, `Bup`, PV surplus, battery
  SOC/temperature/BMS limits, grid export limits, EPS and safety profile
  interact; ramp/accuracy and asymmetric-window enforcement.
* Passive timeout fallback behavior and whether the timeout action can be
  trusted as a safety watchdog under all operating states.
* Whether the passive block is truly volatile or EEPROM-backed; write endurance
  and safe command rate.
* Firmware-specific semantics: differences between documented enum values 5/6
  and community value 7; V1.22 vs 2021-only Gdz/scheduler definitions; mask
  semantics vs actual support (mask bits are declarations, not proof).
* Sign/word-order validation under real power flow and interaction with
  reactive/PF/SVG modes and grid profile/country safety settings (`0x2004/0x2005`).
* Concurrent-master/ownership arbitration and behavior when an EMS stops
  communicating while production monitoring is also configured (must remain
  single-owner by design).

### Why do ARI and Labor behave differently? What did the new comparison show?

The prior comparative study ([ari-labor-regulation-comparison](ari-labor-regulation-comparison.md))
found no single proven cause for the differing regulation observations. It
confirmed these differences:

* ARI: `V120005` / protocol `01.36`; Labor: `V112351` / protocol `01.08`.
* PCC sample mode `0x1060`: ARI `1` (power meter) vs Labor `0` (not used);
  `0x1062=40` CT ratio both.
* EPS control `0x1029`: ARI `0` disabled vs Labor `1` enabled (no cold start).
* Safety/grid profile raw `0x2005`: ARI `1008` vs Labor `608`; country code
  raw `0x2004=3328` both (mapping unresolved).
* Battery configuration: charge/discharge current limits 35 A vs 14 A; DOD/EOD
  80/80 vs 90/90; different BMS versions/cycles/SOC/temperature and converter
  excitation in the retained window.
* Capability masks differ in other blocks (`0x1012`, AC phase words, Battery2).

The new read-only external-control comparison found **no difference in the
reviewed EMS/Passive capabilities**:

* Remote1 mask identical `[15, 65535, 65535, 4095]` =
  `0x000FFFFFFFFF0FFF`; Remote3 mask identical `[0, 1023, 65535, 65535]` =
  `0x000003FFFFFFFFFF` (self-bits valid), despite firmware/protocol difference.
* Every requested external-control readback identical: remote on/off `1`,
  power-control flags `0`, active export/import `100.0 %`, reactive `0`,
  PF `1.00 p.u.`, speed `100 %`, response time `0.1 s`, mode `0` self-use,
  timed enable disabled, passive timeout `0 s` disabled, timeout action
  `force_standby`, Passive `Gdes/Blo/Bup = 0 W`.
* SVG fixed reactive setpoint `0x110C` is mask-unsupported on both.
* Both support the Passive Manual registers (`0x1184–0x118C`) and the mask
  also supports `0x118D–0x11A9`; the latter legacy/scheduler registers were not
  requested due to V1.22/2021 conflict.

Therefore there is **no evidence that an external-control setting difference
explains the ARI/Labor regulation difference**, and no evidence that capability
or current mode configuration differs in this block. The previously ranked
candidates remain: PCC measurement source/sample mode `0x1060`, effective
firmware/control algorithm/safety profile, EPS/Unbalanced Support effective
operation, battery/BMS state limits, and measurement boundary/CT/meter
interpretation; a matched observation/controlled test under identical
conditions is still needed. The previous hypothesis that a manufacturer
firmware update caused the Labor communication problem is not established (the
observed communication issue was caused by a monitoring backend retaining the
SOLARMAN TCP connection; communication is now available).

Phase 2 subsequently implemented the read-only EMS core/shadow/replay/
simulation research subsystem and hidden-by-default viewer workspace documented
in [ems.md](../ems.md); it remains physically read-only and disabled by default.

## 2. What was built in this branch (read-only foundation)

| Artifact | Purpose | Safety boundary |
|---|---|---|
| `registers/sofar_hyd_g3_ems_research.toml` (`sofar_hyd_g3_ems_research@0.1.0`) | Independent disabled-by-default research catalogue: 18 reviewed plan definitions + 15 uncertain 2021-only `0x118D–0x11A9` definitions; provenance/applicability/conflicts and signed I32 word order | `research_only=true`, `enabled_by_default=false`, `application_write_permission=false`, FC03 only; `RW` is documentation only |
| `src/ari_sofar/ems_research.py` | Fixed 18-request FC03 plan, fresh mask gating (0x1100/0x1180), conservative 0.25 s default interval, raw-before-decode storage, outcome taxonomy, read-only allowlist transport | Not imported by production worker/API/browser; no write/scan/selector method; no retries |
| `tools/ems_diagnostic.py` | Operator tool using existing transport registry for all three transports; explicit ownership confirmation; separate database required/refused if operational; optional private ledger; `--plan-only` offline mode | Acquires `ServiceOwnership` before transport/DB; refuses operational DB; serializes channel access |
| `tests/test_ems_research.py` | Synthetic-only regression coverage: catalogue/provenance/conflicts, I32/word order/width validation, masks, unsupported-vs-zero-vs-exception-vs-communication/config failure, raw storage, no writes, tool/ownership/DB refusal, loopback gateway transport compatibility | No test touches production hardware/config |
| Docs | This report, [passive-mode-registers](passive-mode-registers.md), [ems-architecture](../ems-architecture.md), docs index updates | Research/design only |

Outcome vocabulary preserves measurement integrity:

* `success` — raw words received and stored before decode; zero words remain
  zeros with `semantic_status=documented_unverified`.
* `unsupported_by_mask` — no physical request sent because mask bit clear.
* `mask_unavailable` / `capability_unknown` — mask read failed / self-bits
  invalid; no follow-up request.
* `modbus_exception` — exception response, code/text/available raw preserved, no
  retry.
* `communication_error` — timeout/connection/gateway-availability failure, no
  retry.
* `transport_error` — configuration/auth/ownership/allowlist rejection (e.g.
  gateway allowlist), kept distinct with `transport_error_category`.
* `malformed_response` — wrong word count; arrived words preserved, no decode.
* Decode/storage errors are recorded separately from acquisition outcomes.

## 3. Live read-only execution summary and operator procedure

Live results are recorded in [passive-mode-registers](passive-mode-registers.md).
Execution was operator-authorized and used exclusive ownership per physical
device:

1. Ensure no other local or cross-workstation acquisition owner exists.
2. Stop the local monitor service gracefully (or otherwise arrange exclusive
   ownership without starting a competing process); never run the probe alongside
   production acquisition.
3. For ARI `remote_rtu`, the private gateway config must explicitly authorize
   the exact reviewed FC03 read intervals. In this run an operator-approved
   temporary allowlist was added, gateway restarted while the monitor was
   stopped, probe executed, original gateway config restored byte-for-byte
   (SHA-256 verified), gateway restarted, and production monitor restarted.
   `solarman_v5` and local `modbus_rtu` do not require gateway allowlist changes
   but do require exclusive channel ownership.
4. Run with a separate private diagnostic database/ledger, never the operational
   database:

```bash
.venv/bin/python tools/ems_diagnostic.py --plan-only

.venv/bin/python tools/ems_diagnostic.py \
  --config config.toml --confirm-exclusive-ownership \
  --database /tmp/opencode/ari-sofar-ems-diagnostic.sqlite \
  --ledger /tmp/opencode/ari-sofar-ems-ledger.json \
  --min-request-interval-s 0.5
```

5. Verify production monitor/gateway services are active and fresh before
   leaving the maintenance window. Do not copy raw/private ledgers or private
   config into Git.

If safe exclusive access is unavailable, `--plan-only` and the synthetic test
suite provide offline investigation without touching devices.

## 4. Shadow-mode, CHINT passive monitoring and safety design

Detailed design is in [ems-architecture](../ems-architecture.md); key points:

* **Shadow mode first:** a future EMS controller consumes read-only SOFAR
  telemetry/config readbacks (and, only after authorized physical capture,
  independent CHINT DTSU666 secondary-side evidence via the existing passive
  receive-only path) and computes candidate `mode`/`Gdes`/`Blo`/`Bup` commands
  **without transmitting them**. It records predicted vs measured PCC/battery/
  phase behavior, latency, saturation, SOC/temperature limits and would-be
  command rate. Promotion to active control requires explicit gates.
* **CHINT separation:** v0.6.0 provides a passive receive-only parser/storage/
  comparison path with synthetic fixtures only; physical meter-side capture is
  still blocked by missing isolated listen-only hardware, unknown serial
  parameters/ratios and separate authorization. No second master, no meter
  polling from browser/viewer, no substitution of meter values for inverter PCC
  and no promotion of calculation eligibility.
* **Safety layers before any write:** separate write-capable service and
  credentials (not added to the read-only monitor/gateway protocol by stealth);
  explicit operator enable/kill switch; exclusive channel ownership; bounded
  clamps to inverter rated power/BMS/SOC/temperature/grid export limits;
  change-only rate limiting and EEPROM-wear protection; timeout/fallback plan
  verified; readback verification after every write; separate audit of raw
  requests/responses; automatic fallback to safe mode/standby on communication
  loss or fault; no broadcast, no scan, no retry storms; rollback and restoration
  plan tested on simulated/bench hardware first; no browser/API write path.

## 5. Evidence required before the first controlled physical write

At minimum, all of the following must be completed and documented before any
write is permitted:

1. **Explicit written operator authorization** for a specific bounded test,
   maintenance window, electrical safety review, rollback and restore plan;
   backup of config and database; confirmation that no other master/service
   owns the inverter bus.
2. **Read-only baseline on both devices** with the reviewed tool: fixed masks,
   all external-control readbacks, firmware/protocol/country/safety profile,
   current mode, BMS/SOC/temperature/limits, active faults, grid/PV/battery
   powers and existing export/anti-reflux/EPS settings. Preserve raw words.
3. **Resolve documentation conflicts:** confirm applicable firmware supports
   the exact registers and semantics; obtain manufacturer clarification or
   firmware-specific protocol if possible for 2021 vs V1.22 conflicts, volatile
   vs EEPROM behavior, timeout minimum/default/action, and sign/word-order.
4. **Safe first-write plan:** prefer the smallest reversible change with a
   known safe fallback. Verify before the test that `0x1184` timeout/action and
   emergency fallback work as intended (configuration of timeout itself is a
   write and must be part of the same authorized staged plan). Ensure `Blo ≤
   Bup`, values are within inverter/BMS ratings, and grid export/import limits
   and anti-reflux are not violated.
5. **Sign/scale validation test:** at low safe power or an isolated bench,
   compare commanded `Gdes`, `Blo`, `Bup` against independent PCC/battery
   measurement; verify positive import/export and charge/discharge conventions,
   I32 high-word-first decoding, deadband/ramp/accuracy, battery/pv/load
   arbitration and timeout fallback. Do not close an automatic loop until signs
   and bounds are measured.
6. **BMS/SOC/temperature/grid safety checks:** verify dynamic limits override
   requested battery power; verify SOC/temperature/full/low conditions; verify
   no unsafe export/import or grid-profile violation; test fault/alarm behavior.
7. **Write-wear and reliability checks:** change-only writes, bounded rate,
   readback confirmation, no periodic re-send unless timeout requires it,
   watchdog/loss-of-communication behavior and evidence for volatile vs
   persistent storage. Avoid writing selector/EEPROM-heavy blocks
   (`0x1111/0x111f/0x112f/0x1130`) in early tests.
8. **Independent measurement validation:** same-point/boundary audit and
   CHINT passive capture/Emonio comparison as needed; especially validate
   `Gdes` vs `0x0488`/PCC measurements and phase/unbalance behavior before
   attributing ARI/Labor differences.
9. **Simulation and shadow evidence:** deterministic simulated tests,
   shadow-mode logged decisions without writes, acceptance criteria/metrics,
   fail-safe tests, operator training and abort criteria.
10. **Controlled staged escalation:** bench/isolated inverter first, then
    low-power short-duration test under supervision with independent kill
    switch, full timestamped raw evidence, immediate restore to self-use and
    verification of no residual configuration or production impact; only then
    consider closed-loop EMS operation. Never use production monitoring as an
    experimental write controller.

## 6. References

* [passive-mode-registers](passive-mode-registers.md) — register-level map,
  conflicts, live read-only comparison.
* [ems-architecture](../ems-architecture.md) — independent ARI EMS,
  shadow-mode/CHINT/safety architecture and staged roadmap.
* [ari-labor-regulation-comparison](ari-labor-regulation-comparison.md) —
  prior comparative research.
* [chint-integration](../chint-integration.md),
  [chint-physical-integration](../chint-physical-integration.md),
  [remote-rs485-gateway](../remote-rs485-gateway.md),
  [capability-mask-semantics](../capability-mask-semantics.md).
* Manufacturer sources inspected: SOFAR G3 Modbus Protocol English V1.22 only
  3PH workbook; SOFAR HYD-3PH/SOFAR-G3 Modbus Protocol PDF 2021-10-14.
* Community corroboration only: evcc `sofarsolar-g3.yaml`; ha-solarman
  `sofar_g3hyd.yaml`; mimikm/HA-Sofar-Modbus; vbartusevicius/sofarsolar-mqtt.

## §9.27 status update (2026-12-22)

This 2026-12-16 document is preserved as the initial EMS/Passive research
baseline. Subsequent increments established supervised manual control and
physical commissioning evidence; §9.27 removed the two experimental charging
presets and restored the lean manual Inverter Control workflow. Static
V120005/V112351 verification shows the documented 2021 scheduler
`0x1191–0x11A9` and V1.41/V1.43 extended fields `0x118D/0x118F` are absent
from firmware readback/write handlers/consumers, P4/P5 are DS fields from
other ARM control paths (not Gdzup/Gdzlo), and SVG bits 3–5/8 are not consumed
in the inspected DM `0x1105` path (`0x110C` mask-unsupported) and must not be
written. Post-trigger zero-PV ARI Gdes is measured null and zero-PV supported
authority remains scalar/coupled; see
[preset-removal-latest-experiments-and-adaptive-ems-20261222](preset-removal-latest-experiments-and-adaptive-ems-20261222.md),
[professional-ems-adaptive-controller-20261222](professional-ems-adaptive-controller-20261222.md),
[passive-mode-registers](passive-mode-registers.md) §9.27 and
[ari-labor-internal-power-regulation-dc-bus](ari-labor-internal-power-regulation-dc-bus.md)
§9.27. No automatic physical control, deployment or firmware change is implied.
