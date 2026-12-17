# Phase 6 — Operator procedures, support request and matched experiment sheet

Status: 2026-12-16. Branch `research/external-energy-management`; application
version `0.9.2.1` unchanged. These are preparation documents only. **Do not
activate Passive Mode or perform any physical Modbus write.** The experiment
below is currently **NOT READY** pending the listed operator, manufacturer and
safety prerequisites. Do not send the support email automatically.

Main Phase 6 report: [phase6-physical-commissioning-preparation](phase6-physical-commissioning-preparation.md).
For the later V1.41/V1.43 ten-register Passive scheduling evidence and 100 W
charging candidate (still **NOT READY**), see
[ari-v141-100w-commissioning-preparation](ari-v141-100w-commissioning-preparation.md)
and [phase6-100w-operator-commissioning-sheet](phase6-100w-operator-commissioning-sheet.md).
V1.41/V1.43 document timeout action `1` as Hold last state, not restore
previous mode; the 100 W candidate therefore uses action `0` Standby only.

## 1. Independent Emonio P3 measurement validation (operator task)

Purpose: independently verify PCC active-power sign, phase mapping, CT
orientation, SOFAR measurement agreement, EMS sign normalization and time
alignment. Use the existing Emonio P3/Viewer; do not create another measurement
application and do not automatically operate electrical equipment. This task
cannot be completed without actual measurements.

### 1.1 Before measuring

Record in private notes (no credentials/serials in Git):

1. Date/time UTC, Emonio P3 location/firmware/software and local clock offset
   versus the monitor host; SOFAR device `inverter_home`, firmware `V120005`,
   protocol `01.36`, catalogue/decoder versions.
2. Measurement point: Emonio CT location (PCC/building entry vs inverter
   terminals), CT model/ratio, CT orientation arrow for L1/L2/L3, phase
   conductor identification, voltage reference and Emonio sampling/reporting
   interval.
3. Confirm no second Modbus/logger master is active on the ARI RS485 adapter;
   use the existing single-owner acquisition/gateway path only.
4. Do not change wiring for this validation; if CT location/orientation is
   uncertain, record it as an unresolved precondition rather than guessing.

### 1.2 Capture these exact values

For each steady window (minimum 60 s; prefer 3 min where conditions allow),
capture simultaneously from Emonio and the existing monitor/EMS evidence:

| Quantity | Emonio P3 values | SOFAR / monitor values |
|---|---|---|
| PCC active power sign | total W and L1/L2/L3 W | normalized `pcc_active_power_total_w`, `pcc_active_power_l1_w`, `_l2_w`, `_l3_w`; raw words/register `0x0488`, `0x0493`, `0x049E`, `0x04A9` where available |
| Phase assignment | per-phase P and I with CT/phase label | per-phase PCC P/I and inverter-side P/I (`0x0485/048F/049A/04A5`, `0x0492/049D/04A8`) |
| CT orientation / voltage | per-phase voltage V, current A, phase angle/PF if shown | phase voltages `0x048D/0498/04A3`; note raw catalogue sign status |
| Measurement agreement | total and per-phase W/V/A | same timestamps/windows from persisted evidence/API; report SOFAR normalized and raw words separately |
| EMS sign normalization | independent expected sign (import positive/export negative per EMS convention) | compare normalized EMS/PCC sign and state whether SOFAR raw sign differs |
| Synchronization | Emonio timestamp/report interval and clock offset | SOFAR cycle/request/response UTC timestamps and completed-cycle IDs |

### 1.3 Operating scenarios (only if naturally safe and already available)

1. **Known import**: normal site load with PV/battery not exporting; capture a
   steady window.
2. **Known export**: safe naturally occurring PV export or existing converter
   condition; do not force export or defeat grid limits.
3. **Battery charge / discharge**: ordinary steady battery charging or
   discharging if already occurring; record battery V/I/P/SOC/temperature from
   `0x0604–0x0609` alongside.
4. **Phase check**: if an existing single-phase load is safely available, note
   which phase changes; do not rewire or create an unsafe load. If not
   available, record phase mapping as unverified rather than inferring it from
   balanced data.

Do not use switching transients, rapid PV changes, or deliberate export/import
outside normal site conditions. Do not alter inverter settings or control
modes for this measurement.

### 1.4 Compare and supply evidence

For each window compute median/min/max and sample counts from both systems.
Classify each comparison as **consistent** (within ±2 % or one register
increment, whichever larger, and same sign), **scale/offset difference**,
**sign difference**, **phase permutation**, or **not comparable**, recording
the reason. Never modify stored SOFAR values, signs or calculations from this
trial.

Supply privately to the operator/experiment record (not Git):

* A CSV/JSON per window containing: window UTC bounds, scenario label, Emonio
  clock offset and sampling interval, CT/phase mapping notes, Emonio P total
  and L1/L2/L3, V/I per phase, SOFAR normalized values and raw words with
  cycle IDs/timestamps, and classifications.
* A short markdown/plain summary of the three mandatory checks:
  `pcc_sign_verified`, `phase_mapping_verified`, `ct_orientation_recorded`
  (true/false with evidence references). The physical preflight requires the
  first two true before an experiment can proceed.

## 2. First physical experiment — conservative E0 proposal (NOT READY)

### 2.1 Assessment of E0, E1, E2 and non-actuating verification

* **Non-actuating command verification before changing mode:** no
  manufacturer-supported harmless write was found. Writing an existing value
  is still a Modbus write with unknown EEPROM/shadow/cache side effects; zero
  `Gdes/Blo/Bup` is not proven electrically neutral or behavior-neutral.
  Therefore no write is approved solely as a "harmless" check.
* **E0 — Passive Mode activation and restoration:** the most conservative
  first physical experiment, but currently **NOT READY** because the exact
  V120005 activation/restoration sequence, function-code/grouping and watchdog
  behavior are not manufacturer-confirmed.
* **E1 — aggregate grid power target tracking:** only after E0 demonstrates
  command acceptance, readback, observation and safe restoration; requires
  validated `Gdes` sign/response and approved envelope.
* **E2 — battery bound characterization:** later, only after E0/E1 and resolved
  BMS permission/limit authority; requires approved battery power/current
  envelope and no unresolved BMS alarms.

### 2.2 E0 exact candidate procedure (do not execute until all prerequisites pass)

The command sequence below is the **conservative candidate** pending SOFAR's
written confirmation; if manufacturer's answer differs, update this procedure
and do not improvise during the experiment.

**Preconditions (all must be true):**

1. Manufacturer protocol/sequence/fallback/endurance/BMS/fault answers received
   and recorded; physical preflight status no longer contains
   `phase6_physical_execution_disabled` or other blockers (separate Phase 7
   authorization required to enable execution).
2. Independent Emonio validation completed: PCC sign and phase mapping
   verified; CT orientation recorded; measurement point documented.
3. Readiness for ARI `READY` under approved fault/BMS policy with fresh
   required measurements; no active fault/alarm; operating state `2` on-grid.
4. Verified raw-word original configuration snapshot (mode `0`, timeout/action
   `0/0`, Gdes/Blo/Bup `0/0/0` or current captured values) and ordered
   restoration plan validated with SHA-256.
5. Short-lived operator authorization (ARI only, device `inverter_home`,
   firmware `V120005`, protocol `01.36`, slave 1, exact serial binding) and
   grant covering only reviewed groups/values; maximum 6 physical commands
   total for E0 (timeout, setpoints, mode + 3 restoration writes), maximum
   active duration 60 s, session hard limit ≤ 10 min.
6. Qualified operator physically present; independent electrical shutdown /
   isolation arrangement confirmed and ready (not dependent on Modbus or the
   software watchdog); emergency contact/abort authority identified.
7. Single-owner coordination deployed under separate authorization: monitor
   acquisition paused/quiescent, command gateway integrated in the existing
   Omarchy owner, no competing serial master.
8. Private evidence recording ready (raw frames, timestamps, readbacks,
   independent meter values, operator notes).

**Approved operating envelope for E0 (to be confirmed by operator in the
authorization):**

* Target values: preserve original setpoints `Gdes=0`, `Blo=0`, `Bup=0` as the
  initial candidate; no aggressive charge/discharge target. Because zero-valued
  bounds are not assumed neutral, abort on any unexpected battery/grid
  behavior.
* Suggested abort thresholds for this low-power snapshot (operator adjusts only
  with documented reason): absolute PCC aggregate change > 500 W from
  pre-test baseline, or any phase |P| > 500 W, or battery power magnitude >
  500 W, or battery current > 5 A, or SOC/temperature outside approved bounds
  (snapshot was 44 % SOC, 6 °C, ~403 V), or any new documented/resolved fault
  or BMS alarm, or loss of fresh independent measurement, or unexpected
  grid/backup/EPS transition.
* Maximum active Passive hold: **60 s** unless manufacturer confirms a longer
  minimum-safe period; maximum total commands: **6**; maximum writes per
  minute 6 and no periodic high-frequency refresh.

**Sequence (candidate awaiting manufacturer confirmation):**

1. Capture fresh read-only snapshot and verify integrity; record raw words
   privately; confirm Emonio and SOFAR baselines for 60 s; confirm operator and
   independent shutdown ready.
2. Acquire exclusive single-owner reservation; confirm acquisition paused and
   quiescent; confirm no overlapping serial transaction.
3. Pre-initialize timeout/action if manufacturer requires before mode:
   write **`0x1184/2` = [300 s, fallback action 1 or manufacturer's
   recommended value]**, read back and verify (note HA readback may lag; do not
   write repeatedly). If manufacturer says timeout must be set after mode,
   follow manufacturer's order instead and record the deviation.
4. Pre-initialize or activate according to manufacturer-confirmed order:
   write **`0x1187/6` = Gdes 0, Blo current original value (0), Bup current
   original value (0)** using FC16 and verify readback; then write
   **`0x1110/1` = 3 (Passive)** using FC16 (or manufacturer-confirmed order if
   setpoints must be written while already Passive).
5. Observe for up to 60 s: record acknowledgement, readbacks, operating state,
   PCC/battery/PV/DC-bus and Emonio values; confirm expected electrical response
   or abort immediately on any threshold breach.
6. Restore in conservative candidate order: write **`0x1184/2` = original
   [timeout, action]**, verify; write **`0x1187/6` = original
   [Gdes, Blo, Bup]**, verify; write **`0x1110/1` = original mode 0
   (self-use)**, verify. If manufacturer specifies another order, use the
   manufacturer-confirmed order and record it.
7. Verify final readback equals captured snapshot (mode 0, timeout/action
   original, setpoints original), operating state on-grid `2`, no fault/BMS
   blocker, and independent measurement shows settled autonomous behavior.
8. Release reservation and resume acquisition; verify fresh production cycles
   resume for ARI; archive audit chain/raw frames privately; write operator
   debrief and whether E0 succeeded/failed/aborted.

**Expected results:** Modbus acceptance (valid FC16 response, not proof of
physical behavior); readback equal to written values; independent observable
response consistent with the approved envelope; restoration readbacks equal to
snapshot and autonomous behavior restored.

**Abort conditions:** any communication timeout/unknown outcome (stop; no blind
retry; operator reconciliation; use independent shutdown if unexpected power
flow persists), any Modbus exception or malformed response, any readback
mismatch, failure of any safety freshness measurement, unexpected fault/BMS
alarm, unexpected PCC/battery/phase power beyond envelope, loss of independent
metering, or manufacturer sequence discrepancy. Restore only while
communication is verifiably available and values are safe; otherwise execute
the independent electrical shutdown procedure immediately.

## 3. Physical recovery and restoration procedure (actual ARI snapshot)

Captured original snapshot values (private raw evidence hash
`a7e65b970d4d3b3360f648405a81435b61c3ad8361765808765a0e6f484b824b`):
energy storage mode `0` self-use; timeout `0` s (disabled); timeout action `0`
(force standby); Gdes `0 W`; Blo `0 W`; Bup `0 W`; remote on/off `1`; power
control flags `0` (older persisted snapshot); masks valid.

Four distinct recovery layers — do not conflate them:

1. **Command transport recovery:** if the command session/HTTP/serial link is
   lost, stop issuing commands, do not blindly retry (outcome may be unknown),
   record the unknown outcome and free/explicitly reconcile the reservation;
   confirm the existing production read-only owner/monitor can resume only
   after the reservation is released and serial ownership is free.
2. **Register restoration:** when communication is verifiably healthy and
   explicitly authorized, use the verified snapshot and ordered reviewed writes
   `0x1184/2` timeout/action → `0x1187/6` Gdes/Blo/Bup → `0x1110/1` mode; verify
   each readback (allow documented readback lag; never loop blind writes).
   Software restoration is prepared but physically unverified.
3. **Autonomous mode restoration:** confirm `0x1110=0` self-use readback,
   operating state `2` grid-connected, no active faults/alarms under the
   approved policy, and independent Emonio/SOFAR measurements show expected
   autonomous behavior. A successful Modbus write/readback is not proof of
   physical autonomous operation.
4. **Independent electrical shutdown:** if communication is lost, power flow is
   unexpected/dangerous, readback disagrees, or restoration is not confirmed,
   the qualified operator must use the pre-approved independent electrical
   shutdown/isolation arrangement. Do not rely on disabled timeout, standby
   request, return-to-self-use, software watchdog or Modbus response. Recovery
   actions requiring manufacturer-approved steps remain unverified until
   demonstrated under separately authorized commissioning conditions.

## 4. Manufacturer technical support request (do not send automatically)

### 4.1 English email

Subject: Technical support request — SOFAR HYD 10KTL-3PH V120005 (protocol
01.36): Passive Mode Modbus commissioning questions

Dear SOFAR Technical Support,

We operate a SOFAR HYD 10KTL-3PH hybrid inverter with firmware `V120005` and
Modbus protocol `01.36`, connected point-to-point over RS485 (slave ID 1). We
are preparing an independent energy-management research integration and need
written manufacturer confirmation before any external control write. We have
only performed FC03 readbacks; no write has been issued.

Current readback on our unit: Energy Storage Mode `0x1110 = 0` (self-use);
Passive Timeout/Action `0x1184/0x1185 = 0/0` (disabled / force standby);
`Gdes/Blo/Bup` at `0x1187/0x1189/0x118B = 0 W`; Remote1 capability mask
`0x000FFFFFFFFF0FFF`; Remote3 capability mask `0x000003FFFFFFFFFF`; pack current
limit registers `0x0644/0x0645 = 266/1333` (2.66 A / 13.33 A) while configured
inverter limits `0x104B/0x104C = 3500/3500` (35 A / 35 A); BMS alarm word
`0x9016/0x9017 = 4096/0` (bit 28 set persistently), protection words
`0x9014/0x9015 = 0/0`. The reviewed V1.22 fault map covers 30 words
`0x0405–0x0416` and `0x0432–0x043D`, but our unit's `0x0400` mask declares
`0x0411–0x0416` unsupported; supported words read zero.

Please confirm or provide the official protocol specification for
`V120005 / 01.36` covering:

1. The exact Passive Mode activation sequence (which registers in which order,
   whether `0x1184/0x1185` and `0x1187–0x118C` must be initialized before
   `0x1110=3`, and any required selector/shadow-commit write).
2. Supported Modbus write function codes (`0x10` FC16 and/or `0x06` FC06) and
   mandatory atomic register grouping for `0x1110/1`, `0x1184/2`,
   `0x1187/6`, and `0x1189/4`; whether `0x1187/6` or `0x1189/4` is required.
3. Required command refresh interval and which communication frames reset the
   Passive timeout watchdog.
4. Exact timeout fallback behavior for action `0` (standby) and `1` (restore
   previous mode), including timing/readback behavior.
5. Register persistence and write endurance (RAM/volatile vs EEPROM) and safe
   minimum write interval for `0x1110`, `0x1184/0x1185`, `0x1187–0x118C`.
6. Authoritative BMS charge/discharge permission registers or the meaning and
   dynamic authority of `0x0644/0x0645` (scale/voltage boundary/direction).
7. Meanings of BMS protection/alarm bits, specifically `0x9016` bit 28.
8. Whether Passive Mode retains Unbalanced Support (`0x1038=1`) and whether
   independent external per-phase active-power targets are available.
9. Confirmation of V120005/01.36 applicability of the V1.22 fault-bit map and
   whether capability-mask-clear fault words (`0x0411–0x0416`) are legitimately
   absent/not applicable for this firmware.

Could you also send the official Modbus protocol specification for this
firmware/protocol version and the recommended Passive deactivation/restoration
sequence? We will not enable writes until these points are confirmed.

Thank you,
[Operator name / installation contact — omit private serial/network details
until requested through your official support channel]

### 4.2 German email

Betreff: Technische Anfrage — SOFAR HYD 10KTL-3PH V120005 (Protokoll 01.36):
Fragen zur Modbus-Inbetriebnahme des Passive-Modus

Sehr geehrter SOFAR-Support,

wir betreiben einen SOFAR HYD 10KTL-3PH Hybrid-Wechselrichter mit Firmware
`V120005` und Modbus-Protokoll `01.36`, Punkt-zu-Punkt über RS485 (Slave-ID 1).
Wir bereiten eine unabhängige Energiemanagement-Forschungsanbindung vor und
benötigen vor jeder externen Steuer-Schreiboperation eine schriftliche
Herstellerbestätigung. Bisher wurden ausschließlich FC03-Lesungen durchgeführt;
es wurde kein Schreibbefehl gesendet.

Aktueller Rücklesestand: Energy Storage Mode `0x1110 = 0` (Eigenverbrauch);
Passive Timeout/Action `0x1184/0x1185 = 0/0` (deaktiviert / Force Standby);
`Gdes/Blo/Bup` bei `0x1187/0x1189/0x118B = 0 W`; Remote1-Maske
`0x000FFFFFFFFF0FFF`; Remote3-Maske `0x000003FFFFFFFFFF`; Pack-Stromgrenzen
`0x0644/0x0645 = 266/1333` (2,66 A / 13,33 A) bei konfigurierten
Wechselrichtergrenzen `0x104B/0x104C = 3500/3500` (35 A / 35 A); BMS-Alarmwort
`0x9016/0x9017 = 4096/0` (Bit 28 dauerhaft gesetzt), Schutzwerte
`0x9014/0x9015 = 0/0`. Die geprüfte V1.22-Fehlerkarte umfasst 30 Wörter
`0x0405–0x0416` und `0x0432–0x043D`; die `0x0400`-Maske unseres Geräts erklärt
`0x0411–0x0416` für nicht unterstützt, die unterstützten Wörter lesen Null.

Bitte bestätigen Sie uns bzw. stellen Sie die offizielle Protokollspezifikation
für `V120005 / 01.36` zu folgenden Punkten zur Verfügung:

1. Exakte Aktivierungssequenz des Passive-Modus (welche Register in welcher
   Reihenfolge, ob `0x1184/0x1185` und `0x1187–0x118C` vor `0x1110=3`
   initialisiert werden müssen und ob ein Selector-/Shadow-Commit-Schreibzugriff
   erforderlich ist).
2. Unterstützte Modbus-Schreibfunktionscodes (`0x10` FC16 und/oder `0x06` FC06)
   und zwingende atomare Registergruppierung für `0x1110/1`, `0x1184/2`,
   `0x1187/6` und `0x1189/4`; ob `0x1187/6` oder `0x1189/4` erforderlich ist.
3. Erforderliches Befehls-Refresh-Intervall und welche Kommunikationsframes den
   Passive-Timeout-Watchdog zurücksetzen.
4. Genaues Timeout-Fallback-Verhalten für Aktion `0` (Standby) und `1`
   (vorherigen Modus wiederherstellen), einschließlich Zeitverhalten und
   Rücklese-Verhalten.
5. Registerspeicherung und Schreib-Zyklenfestigkeit (RAM/flüchtig vs. EEPROM)
   sowie sicheres Mindest-Schreibintervall für `0x1110`, `0x1184/0x1185` und
   `0x1187–0x118C`.
6. Maßgebliche BMS-Lade-/Entlade-Freigaberegister bzw. Bedeutung und dynamische
   Autorität von `0x0644/0x0645` (Skalierung/Spannungsgrenze/Richtung).
7. Bedeutung der BMS-Schutz-/Alarmbits, insbesondere `0x9016` Bit 28.
8. Ob der Passive-Modus Unbalanced Support (`0x1038=1`) beibehält und ob
   unabhängige externe Wirkleistungs-Sollwerte je Phase verfügbar sind.
9. Bestätigung der Anwendbarkeit der V1.22-Fehlerkarte auf `V120005/01.36` und
   ob durch die Capability-Maske nicht unterstützte Fehlerwörter
   (`0x0411–0x0416`) für diese Firmware legitim nicht vorhanden/nicht
   anwendbar sind.

Bitte senden Sie uns außerdem die offizielle Modbus-Protokollspezifikation für
diese Firmware-/Protokollversion sowie die empfohlene Deaktivierungs- und
Wiederherstellungssequenz des Passive-Modus. Wir werden keine Schreibzugriffe
aktivieren, bis diese Punkte bestätigt sind.

Vielen Dank,
[Name des Betreibers / Ansprechpartner — private Seriennummern/Netzdaten erst
auf offiziellem Supportweg angeben]

## 5. Matched ARI/Labor converter experiment sheet (can proceed independently)

No automatic converter switching and no new software: use existing EMS
annotations and historical comparison/analysis. Record operator switching
times and notes privately; do not modify converter/inverter settings for the
comparison. Only proceed when the site is safe and the converter's normal
manual controls are used by the operator.

Sequence (target durations; record actual UTC timestamps):

| Phase | Action | Suggested duration |
|---|---|---:|
| 1 Baseline | Converter OFF | 5 min |
| 2 Transition | Operator turns converter ON; annotate `converter_on` | 2 min |
| 3 Steady | Converter ON steady | 10 min |
| 4 Recovery | Operator turns converter OFF; annotate `converter_off` | 5 min |

Existing annotation commands (operator-run; no automatic equipment action):

```bash
.venv/bin/python -m ari_sofar ems annotate --ems-config config.ems.toml \
  --device inverter_home --label converter_on \
  --start <UTC ISO> --end <UTC ISO> --notes "manual converter on"
.venv/bin/python -m ari_sofar ems annotate --ems-config config.ems.toml \
  --device inverter_home --label converter_off \
  --start <UTC ISO> --end <UTC ISO> --notes "manual converter off"
```

Repeat annotations for `inverter_lab` if comparing both; use existing
`/api/v1/ems/events/{id}/analysis` / comparison or `ari-sofar ems replay` for
analysis. For each phase and device record from existing persisted/EMS
evidence:

* PCC active power total and L1/L2/L3 (`pcc_active_power_*_w`).
* Opposing/negative phase power or phase cancellation indicators if present
  (keep raw/unqualified labels where catalogue marks sign unverified).
* Battery charging/discharging power (`battery1_power`, current, voltage; sign
  convention documented and not forced), SOC/temperature.
* PV power total/PV1/PV2 and inverter AC active power total/phases.
* Internal DC bus voltage.
* Operating state (`0x0404`, on-grid code 2 check) and any fault/BMS alarm
  status/raw words (do not interpret unresolved as clear).
* Reported pack current limits `0x0644/0x0645` and configured limits
  `0x104B/0x104C` as separate context fields.
* Independent Emonio P3 values per phase/total if available, with clock offset
  and CT/phase assumptions recorded by the operator.

Use comparable operating conditions where practical (similar load/PV/battery
state/time-of-day; note differences in SOC, temperature, converter state,
firmware, PCC sample mode `0x1060`, and grid/safety profile). Report phase
means/medians, transient/steady changes and recovery drift; do not claim
causality from correlation alone. Preserve raw evidence and private exports
outside Git; update only sanitized conclusions in the research documentation.
