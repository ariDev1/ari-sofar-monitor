# Phase 6 — ARI physical inverter commissioning preparation

Status: 2026-12-16. Branch `research/external-energy-management`. Application
version remains `0.9.2.1`; production schema remains v9; EMS research schema
remains v1. **No physical Modbus write, Passive Mode activation, inverter
configuration change, production write credential, enabled Omarchy write
endpoint, service restart, database migration or physical ownership handover
was performed.** Production monitor/tunnel services and the read-only gateway
remained running unchanged.

This is the Phase 6 preparation and acceptance report. Operator procedures,
the manufacturer support email (English/German) and the matched converter
experiment sheet are in
[phase6-operator-procedures](phase6-operator-procedures.md).

**Later protocol evidence update (2026-12-17):** V1.41/V1.43 describe a
ten-register Passive Mode Scheduling Parameter block at `0x1187` (adding
`0x118D`/`0x118F`) and change timeout action `1` to Hold last state; see
[ari-v141-100w-commissioning-preparation](ari-v141-100w-commissioning-preparation.md)
and the concise [100 W operator sheet](phase6-100w-operator-commissioning-sheet.md).
Physical execution remains disabled and **NOT READY**; this update does not
remove any Phase 6 blocker.

## 1. Decision summary

**No physically executable command sequence is established yet.** The shortest
defensible path to a first supervised physical command is not more software:

1. SOFAR must confirm the exact V120005 / protocol 01.36 Passive Mode activation
   and restoration sequence, FC16 usage/grouping, timeout/watchdog reset and
   fallback behavior, write endurance, authoritative BMS permission/limits and
   `0x9016` bit 28.
2. The operator must complete the independent Emonio P3 PCC sign/phase/CT
   validation.
3. The operator must approve a bounded ARI-only operating envelope and
   independent electrical shutdown arrangement, then resolve the listed
   readiness blockers without weakening them.
4. Only after those prerequisites should a separate controlled deployment of
   the prepared physical gateway path be authorized, followed by a single E0
   supervised test under the procedure in the operator document.

Until then the physical executable gate remains disabled and unavailable;
current ARI readiness is `BLOCKED_BY_BMS`.

## 2. Manufacturer protocol evidence and unresolved sequence

Evidence classes are kept separate:

| Class | Source | Findings | Limits |
|---|---|---|---|
| Manufacturer workbook/PDF | SOFAR G3 Modbus Protocol English V1.22 only 3PH; SOFAR HYD/G3 PDF 2021-10-14 (already cited in [passive-mode-registers](passive-mode-registers.md)) | `0x1110/1` U16 mode 0 self-use / 3 Passive; `0x1184/2` timeout seconds + action 0 force standby / 1 restore previous mode; `0x1187/6` Gdes/Blo/Bup high-word-first I32 W; `0x1189/4` bounds block conflict in 2021 PDF vs V1.22; timeout must be written with action; passive setpoints marked volatile in V1.22 | Vendor sources do not state a complete Passive activation/restoration sequence, which frames reset the timeout, physical fallback behavior, passive EEPROM endurance, or V120005/01.36-specific applicability |
| Manufacturer protocol mirror V1.17 | `SOFAR Modbus Protocol V1.17` mirror (SHA-256 `87b6450734439b8a82a743b62baec475a1d88ec8f1f4e5c0916a76967a53a3c6`) as indexed by modbusconnect.com on 2026-12-16 | Reads FC03, writes FC 0x10; 32-bit big-endian high-word-first; `0x1110` written alone length 1; passive registers `0x1187–0x118C`; notes passive setpoints are not seeded | Mirror transcription, not a local manufacturer copy; no activation sequence or firmware confirmation |
| Third-party implementation | `evcc-io/evcc` `templates/definition/meter/sofarsolar-g3.yaml` at path commit `29f0b5203eb71ef14bbd3a2664a0b030126a5b00` (inspected 2026-12-16) | Uses multi-register writes for `0x1110` and `0x1187`; battery-mode sequence writes `0x1110=3` Passive first, then writes the six-word `0x1187` block; normal restore writes `0x1110` back to the default mode. It ignores a gateway/client response-size error quirk | Third-party implementation, not manufacturer validation; no timeout/write-refresh sequence; quirk handling is not proof of inverter response semantics |
| Third-party implementation/docs | `wills106/homeassistant-solax-modbus` `plugin_sofar.py` at path commit `d160c9687bf636d81002227e08783bd494be27ce` and Sofar docs (inspected 2026-12-16) | Separate buttons write `0x1187/6` (`WRITE_MULTI_MODBUS`, three signed 32-bit values) and `0x1184/2` (timeout/action together); `0x1110` mode uses a single-register select helper; documented examples show mode/required grouping; docs warn most writable parameters may write EEPROM (≈100 000 cycles), timeout readback may take minutes, and passive values require explicit commit | Third-party integration behavior; its helper naming does not prove FC06 vs FC16; no manufacturer sequence/endurance statement |
| Local read-only evidence | Fresh production read-only snapshot 2026-12-16T22:02:37Z, private raw evidence outside Git | Mode `0x1110=0`, timeout/action `0/0`, `Gdes/Blo/Bup=0`, masks valid and supporting registers, all supported fault words zero, BMS alarm `0x9016=[4096,0]` bit 28 persistent | Readback only; no write/control action ever performed on ARI or Labor |

### 2.1 Answers to the 12 protocol questions

| # | Question | Current answer | Missing information |
|---:|---|---|---|
| 1 | Exact Passive activation sequence | **Not established by manufacturer documents.** Third-party `evcc` writes mode `3` first then `0x1187/6`; other integrations expose independent mode/setpoint/timeout controls. Do not treat either as manufacturer-approved. | Written SOFAR sequence for V120005/01.36: pre-initialize vs mode-first vs setpoint-first, and whether shadow/commit writes require a specific order |
| 2 | Required Modbus function codes | Manufacturer V1.17 mirror states write function `0x10` for writes; V1.22 does not explicitly enumerate FC support per row. Community code uses multi-register writes for `0x1187`/`0x1184` and a single-register helper for `0x1110`. Phase 6 policy permits **FC16 only**; FC06 remains unapproved. | Manufacturer confirmation that FC16 is accepted for `0x1110/1`, `0x1184/2`, `0x1187/6`, `0x1189/4` on V120005 and whether FC06 is accepted for single mode |
| 3 | Mandatory register grouping | `0x1184/2` must be written with `0x1185` (manufacturer note); `0x1187/6` is documented/community-corroborated; 2021 PDF mentions `0x1189/4` bounds block while V1.22 describes the block around `0x1187/1189/118B`. Policy supports exact atomic groups only: `0x1187/6`, `0x1189/4`, `0x1184/2`, `0x1110/1`. | Confirmation of required/atomic grouping for Gdes/Blo/Bup and whether `0x1187/6` and `0x1189/4` are interchangeable or must be used in a specific case |
| 4 | Initialize target parameters before mode activation | **Unresolved.** `evcc` activates mode first; HA exposes user-committed setpoint button and timeout button independently. V1.17 mirror notes passive setpoints are not seeded. | Manufacturer sequence and whether default-zero passive parameters are ever applied before the first setpoint write |
| 5 | Additional selector/control flag | No selector is documented for Passive `0x1187–0x118C` in the inspected sources; remote flags `0x1105=0` on ARI; legacy selectors `0x1111/0x1120/0x1130` belong to other modes and remain excluded. | Confirmation whether any selector, shadow-register commit or `0x1105` flag is required for Passive; do not invent one |
| 6 | Required command refresh interval | **Unresolved.** Timeout is currently disabled (`0`); docs say timeout triggers when the inverter does not receive communication within the configured time but do not define required refresh cadence. Phase 5/6 conservative rate limits remain (min 5 s, max 6/min, max 50/session; no automatic high-frequency refresh). | Manufacturer minimum/required refresh interval and whether it applies while Passive setpoints are constant |
| 7 | Watchdog reset conditions | **Unresolved.** Above communication-timeout sentence is the only documentary evidence; which frames (FC03 reads, FC16 writes, any Modbus traffic, specific register only) reset the timer is not specified. | Manufacturer reset-frame definition and timeout minimum/resolution |
| 8 | Exact timeout fallback behavior | Documented enum: action `0` force standby, action `1` restore previous storage mode; local readback is timeout `0` disabled / action `0`. HA docs warn readback may lag minutes. Physical behavior is unverified and must not be assumed a safe state. | Confirmation of physical behavior, transition time, behavior on power cycle/comm loss, and whether action 0/1 affects PV/grid safety limits |
| 9 | Passive deactivation sequence | Enum documents mode `0` self-use and `3` Passive; community restore writes `0x1110=0` (or default mode). No manufacturer deactivation order is documented. | Confirmed deactivation sequence and whether timeout/setpoints must be changed first or after mode |
| 10 | Restoration to original autonomous operation | Local snapshot is mode `0`, timeout/action `0/0`, Gdes/Blo/Bup `0/0/0`; software restoration plan orders timeout `0x1184/2` → setpoint block `0x1187/6` → mode `0x1110/1`, verifying each readback. This is a conservative plan, **not physically verified**. | Manufacturer-approved restoration order and confirmation that return to self-use restores autonomous behavior |
| 11 | Register persistence and write endurance | V1.22 marks passive setpoints volatile; HA docs generally warn writable parameters may write EEPROM (~100 000 cycles). Exact passive EEPROM/shadow behavior and safe interval are unresolved. | Manufacturer persistence/endurance statement for `0x1110`, `0x1184/0x1185`, `0x1187–0x118C`; minimum safe interval |
| 12 | Applicability to V120005 / protocol 01.36 | Local readback confirms availability and masks `Remote1=0x000FFFFFFFFF0FFF`, `Remote3=0x000003FFFFFFFFFF`; no V120005-specific manufacturer applicability statement or sequence was found. | Official protocol spec for V120005/01.36 and confirmation of all Passive, fault-map and BMS semantics |

**Conclusion:** an activation/restoration sequence cannot be justified from
current evidence. The exact missing information is a written SOFAR answer to
the questions in the support email (Section 8 of the operator document) plus
the V120005 protocol specification. No speculative sequence is coded or
executed.

## 3. Physical gateway preparation status

New preparation-only modules under `src/ari_sofar/command/` extend Phase 5
without changing the production read-only gateway or weakening bench isolation:

| Module | Phase 6 role |
|---|---|
| `physical.py` | Exact ARI policy (`inverter_home`, `V120005`, protocol `01.36`, slave `1`, exact `gateway_channel` and persistent `/dev/serial/by-id/...` binding); FC16-only reviewed groups; short-lived `PhysicalOperatorAuthorization` (default 900 s max, max 50 commands, max session 600 s, operator power envelope); grant validation; raw-word snapshot builder/verifier with SHA-256 integrity; restoration plan builder/validator; physical commissioning preflight that always reports execution unavailable |
| `physical_config.py` | Static `[physical]` config loader bound to the existing `GatewayConfig` channel, exact serial path, required readback allowlist intervals and separate owner-only command token file; rejects any `execution_enabled = true` or non-preparation config in Phase 6; never opens a serial port/socket |
| `physical_gateway.py` | Preparation runtime reusing Phase 5 authorization/rate/audit models. Validates/authenticates short-lived authorization, grant, exact plan, nonce/request-id, command budget and conservative rate limits; emits a labelled prepared intent then always stops at `physical_execution_disabled`; no transport or coordinator write call; audit records use `physical_inverter_preparation`, never `physical_transmission=true` |
| `coordination.py` | Transport-agnostic single-owner channel coordinator: normal read path shares one transaction owner; exclusive control reservation blocks reads, coordinates existing `AcquisitionControl` pause/drain, permits writes only under matching active lease, TTL expiry/close releases and resumes monitoring reliably |

`PHASE6_PHYSICAL_EXECUTION_AVAILABLE = False`; execution is not deployed on
Omarchy, no production write credential was issued, and the existing
`ari-rtu-gateway/1` route set remains exactly `READ_ENDPOINT`/`STATUS_ENDPOINT`.
The Phase 5 bench PTY path, credentials, allowlist and isolation checks are
unchanged and covered by the Phase 5 tests.

**Future physical deployment still requires separately authorized work:**
integrate the coordinator and a disabled-by-default physical command endpoint
into the single Omarchy gateway process/config, provision a separate
owner-only command token and explicit operator authorization/grant, verify the
existing gateway read allowlist covers the readback intervals, deploy only in
a later authorized phase, and then execute the bounded E0 procedure under
supervision.

## 4. Communication ownership architecture

**Selected architecture: one serial transaction owner — the existing ARI
gateway process on Omarchy.** The monitor remains a `remote_rtu` client; it
must never open the same RS485 adapter. Future physical commands must share
the gateway's channel/transaction owner, not introduce a second master or a
second process opening the adapter.

Minimum coordination sequence implemented and tested offline:

1. Normal acquisition continues through the existing read-only gateway path.
2. A future authorized command session requests an exclusive control
   reservation on the ARI channel through `SingleOwnerChannelCoordinator`.
3. The coordinator requests pause through the existing `AcquisitionControl`,
   blocks new normal reads (rejecting them without serial transmission), and
   waits boundedly for in-flight reads and worker in-flight count to reach zero.
4. Only while holding the non-expired matching lease may the command path issue
   a validated write. Reads during the reservation return an explicit reserved
   error and are not transmitted.
5. Release, TTL expiry, close or bounded failure resumes the acquisition gate
   so monitoring resumes reliably. A write timeout/communication loss leaves
   the reservation active for explicit operator reconciliation and performs no
   automatic retry.
6. **No physical ownership handover was performed in Phase 6.** Offline tests
   use a synthetic backend and existing `AcquisitionControl`; production
   monitor/gateway remain untouched and read-only.

## 5. Current ARI control snapshot (read-only, private raw evidence preserved)

Captured 2026-12-16T22:02:37Z from the existing production SQLite read-only
evidence path (no second physical communication process, no configuration
edits). Raw register words and provenance were saved privately outside Git
(local file `.private-evidence/phase6/ari-control-snapshot-20261216T220237Z.json`);
sanitized snapshot integrity SHA-256:
`a7e65b970d4d3b3360f648405a81435b61c3ad8361765808765a0e6f484b824b`.

| Item | Sanitized ARI value | Evidence time (UTC) |
|---|---|---|
| Device / firmware / protocol | `inverter_home` / `V120005` / `01.36`, remote RTU via gateway | reference |
| Energy storage mode `0x1110` | `0` self-use | 22:02:36 |
| Passive timeout/action `0x1184/2` | `0` s / `0` force standby (raw `[0,0]`) | 22:02:27 |
| Gdes/Blo/Bup `0x1187/6` | `0 / 0 / 0 W` raw `[0,0,0,0,0,0]` | 22:02:28 |
| Remote masks | Remote1 `0x000FFFFFFFFF0FFF`; Remote3 `0x000003FFFFFFFFFF` | persisted evidence |
| Operating state `0x0404` | `2` on-grid | 22:02:36 |
| Remote on/off + control flags | remote on `1`; power control flags `0` (older targeted snapshot) | 2026-12-14 |
| Battery V / I / P | `402.7 V` / `0.34 A` / `130 W` | 22:02:36 |
| Battery SOC / SOH / temperature | `44 %` / `100 %` / `6 °C` | 22:02:36 |
| Pack current limits `0x0644/2` | raw `[266,1333]` → `2.66 A` charge / `13.33 A` discharge (authority unverified) | 22:02:35 |
| Configured battery limits `0x104B/2` | `35 A / 35 A` (inverter-held configuration, not BMS permission) | persisted metadata |
| Fault supported words | `0x0405/12` + `0x0432/12` = 24 words all zero; `0x0411–0x0416` mask-unsupported | 22:02:31–32 |
| BMS realtime/protection | raw `[51,537,28,60,52,100,0,0]`; protection words `0/0`; meanings unresolved | 22:02:33 |
| BMS alarms `0x9016/2` | raw `[4096,0]` = `0x10000000`; bit 28 persistent; meaning unresolved | 22:02:34 |
| PCC active P total / L1 / L2 / L3 | `30 W` total (`20 / 0 / 10 W`) as normalized persisted SOFAR measurement | 22:02:36 |
| Inverter AC active P total / L1 / L2 / L3 | `40 W` total (`30 / -40 / 60 W`) | 22:02:36 |
| PV power | PV1 `200 W` (368.4 V, 0.55 A); PV2 `0 W` | 22:02:36 |
| Internal DC bus | `674.4 V` | 22:02:33 |

Readiness evaluated from persisted evidence at capture time:
`BLOCKED_BY_BMS`. Blockers: BMS charge/discharge permission unknown; dynamic
BMS charge/discharge limit candidates unverified; BMS communication status
unknown; fault status unknown (`fault_status_unknown`, 6 mask-unsupported
words + firmware map applicability unverified); BMS alarm status unknown;
`control_ownership_not_exclusive`; `watchdog_not_verified`;
`restoration_plan_not_ready`. Audit/EMS shadow remained operational.

## 6. Fault coverage policy and remaining safety prerequisites

**Fault coverage policy v1 (`sofar-hyd-g3-mask-fault-coverage/1`)** is
implemented in `control/fault_coverage.py` and attached to readiness fault
classification. It records the documented fact that the 0x0400 capability mask
declares `0x0411–0x0416` unsupported/absent for this firmware capability and
must not require them to become readable. It explicitly records
`mask_unsupported_words_treated_as_zero = false`,
`unsupported_not_proof_of_fault_free = true`, and blocks fault-free approval
until SOFAR confirms that the V1.22 fault map and mask semantics apply to
`V120005 / 01.36`. Therefore readiness still reports `fault_status_unknown`; no
blocker was removed or bypassed.

Remaining safety prerequisites (all required before physical execution):

1. **BMS operating permission/authority**: manufacturer confirmation of the
   authoritative charge/discharge permission/limit registers or an approved
   operating envelope; current `0x0644/0x0645` and configured `0x104B/0x104C`
   values are not permission. No further battery diagnostic build is proposed.
2. **BMS alarm/protection semantics**: bit definitions for `0x9014/0x9015` and
   `0x9016/0x9017` including persistent bit 28; zero protection raw words are
   not confirmed clear.
3. **Fault coverage/firmware applicability**: manufacturer-confirmed V120005
   fault map and whether mask-clear words are legitimately absent; freshness
   within policy.
4. **Independent Emonio validation**: operator procedure completion and
   recorded evidence for PCC sign, phase mapping, CT orientation and SOFAR
   agreement.
5. **Watchdog/recovery and restoration**: manufacturer confirmation plus
   separately authorized physical verification; software watchdog is not an
   independent safety shutdown.
6. **Ownership handover and deployment**: separately authorized integration of
   the single-owner coordinator into the Omarchy gateway with no competing
   master; current monitoring remains unchanged.
7. **Operator authorization/envelope/shutdown**: ARI-only written bounded
   authorization, approved maximum duration/commands/power envelope and
   qualified independent electrical shutdown/isolation arrangement.

## 7. Decision table

| Requirement | Satisfied | Evidence | Remaining action |
|---|---|---|---|
| Physical communication | **Partially / read-only** | Production read-only ARI acquisition fresh at 22:02:36Z; gateway/tunnel active; no physical write path deployed | Keep read-only production unchanged until after all prerequisites and separate deployment authorization |
| Command transport | **Yes (bench/preparation)** | Phase 5 FC16/FC06 PTY bench 18 tests passed; Phase 6 physical policy/gateway preparation validates exact plans; physical execution gate always disabled (`physical_execution_disabled`) | Later authorized integration/deployment of guarded single-owner physical gateway; no production credential/endpoint in Phase 6 |
| Manufacturer protocol | **No** | V1.22/2021/V1.17-mirror + evcc/HA third-party evidence; no manufacturer activation/restoration/refresh/fallback sequence for V120005 | Send EN/DE support request; obtain official V120005 protocol spec and written sequence/function-code/endurance confirmation |
| Physical gateway | **Prepared, unavailable** | `PhysicalCommandPolicy`, `PhysicalCommissioningConfig`, `PhysicalCommandGatewayRuntime`; execution disabled by default and config rejects enabling; exact ARI identity/serial binding; tests pass | Separate authorized deployment phase only after protocol/BMS/fault/measurement blockers resolved |
| Serial ownership | **Prepared/offline verified** | `SingleOwnerChannelCoordinator`: single owner, exclusive reservation, acquisition pause/drain, write lease, release/TTL resume; tests pass; no physical handover | Integrate coordinator into existing Omarchy gateway process under separate authorization; verify live handover only in commissioning phase |
| BMS operating permission | **No** | Readiness `BLOCKED_BY_BMS`; no validated permission register; pack/config limits authority unverified | Obtain authoritative BMS register/limit definitions from SOFAR or approved operator envelope based on verified evidence |
| Fault interpretation | **Policy defined, blocked** | `control/fault_coverage.py` treats 6 mask-unsupported words as absent/not required but not zero; V1.22 map applicability unverified; readiness remains `unknown_fault_status` | SOFAR confirm V120005 fault map applicability and mask semantics; keep freshness requirement |
| Independent measurement | **Procedure prepared; pending operator** | Emonio P3 procedure in operator doc; current snapshot only SOFAR normalized measurements | Operator execute known import/export/phase tests and supply recorded evidence; do not fabricate results |
| Watchdog and recovery | **Unverified** | Timeout `0` / action `0` readback; manufacturer semantics and HA readback caveats; no physical test; software watchdog only | SOFAR confirm reset/fallback semantics; separately authorized supervised verification; always use independent electrical shutdown for unexpected power flow |
| Restoration procedure | **Plan prepared; physical unverified** | Verified raw-word snapshot hash `a7e65b…824b`; ordered restoration plan timeout→setpoints→mode; snapshot restoration blocks mode 0/timeout 0/action 0/setpoints 0 | Manufacturer confirm order; separately authorized physical verification; preserve operator procedure and independent shutdown |
| Operator authorization | **Schema prepared; no actual execution authorization** | `PhysicalOperatorAuthorization` short-lived/revoked/expiry/envelope checks; preparation-only; tests reject expired/unauthorized/Labor/FC06; no production write credential | Operator must supply separate written ARI-only bounded authorization after prerequisites; do not auto-transition into commissioning |

## 8. Explicit answer: shortest technically defensible path

**Shortest path to transmitting our first supervised physical control command
to the ARI inverter:**

1. **SOFAR written confirmation** (support email prepared in the operator
   document, EN/DE; operator sends it) of the exact V120005 / 01.36 Passive
   sequence, FC16/grouping, timeout/watchdog reset/fallback, endurance and BMS
   permission/alarm definitions; obtain the official protocol specification.
2. **Operator Emonio P3 validation** at the PCC: verify CT location/orientation,
   phase mapping, known import/export sign and SOFAR agreement; record private
   evidence.
3. **Operator-approved bounded envelope and independent electrical shutdown
   arrangement**, plus resolution/approval of BMS permission and fault coverage
   blockers (via manufacturer answers or an approved conservative envelope that
   does not require nonexistent registers or reinterpret zeros).
4. **Separate controlled deployment authorization** for the prepared physical
   gateway path on the existing single Omarchy owner with a separate command
   token/grant, exact serial-by-id binding, and readback/audit; keep production
   read-only service until this deployment.
5. **Single E0 supervised session** per the operator procedure: snapshot,
   reservation/acquisition pause, minimal Passive activation with bounded
   timeout, observation by independent Emonio and operator, immediate ordered
   restoration/readback verification, release/resume monitoring. If any
   manufacturer answer or prerequisite is missing, the experiment remains
   **NOT READY** and no command is sent.

## 9. Implementation and regression summary

New focused tests `tests/test_command_phase6.py` (12 tests) verify:
disabled-by-default execution and impossible enable in Phase 6; exact ARI
identity/firmware/protocol/slave/serial binding; rejection of Labor, arbitrary
targets, partial widths, read plans, FC06; short-lived authorization
expiry/revocation/envelope and grant limits; raw-word snapshot integrity and
tampering rejection; ordered restoration planning; persisted read-only
snapshot extraction; preflight NOT READY blockers including fault coverage
policy; preparation audit classification and continued rejection of
`physical_inverter`/`physical_transmission=true`; single-owner coordination,
acquisition pause/drain timeout/TTL expiry/communication-loss no-retry/resume;
physical config loader and token separation; no serial/transport imports in
preparation modules; production gateway still only registers read/status
routes and rejects write requests.

Targeted regression on the final tree: `test_command_phase6.py` 12 passed;
`test_command_phase5.py` 18 passed; `test_control_phase4.py` +
`test_control_phase41.py` + `test_modbus_rtu.py` + `test_remote_rtu.py` +
`test_remote_rtu_e2e.py` all passed (153 passed combined targeted run).

Full regression: **846 collected tests covered with 840 passed, 6 skipped and
0 failed.** Because one invocation exceeded the environment command limit, the
suite was run in bounded groups on the final tree: non-browser suites 653
passed; browser groups 51 passed; 64 passed + 3 skipped; 40 passed + 3 skipped;
32 passed. No assertion was relaxed or skipped by this phase.

## 10. Production safety verification and Git

* Production monitor (`ari-sofar-monitor.service`, PID 946913) and tunnel
  (`ari-sofar-tunnel.service`) remained active; existing PID/configuration was
  not restarted during Phase 6; no production database migration or config
  edit. Fresh read-only snapshot capture used the existing persisted evidence
  only (no second physical communication process).
* No physical Modbus write/FC16/FC06/selector write/Passive activation was
  issued; no production write credential or enabled write endpoint exists.
* Existing production gateway read-only behavior and Phase 5 bench isolation
  remain intact; physical preparation modules are not imported by the
  production gateway or deployed on Omarchy.
* Raw snapshot evidence is stored only in ignored private local evidence
  outside Git; no serials, credentials, network details, screenshots or raw
  private measurements are committed.
* Commits on `research/external-energy-management` (pushed to `origin`, no main
  merge, version change or release tag):
  * `0c6d81c` — control: define firmware fault coverage policy and preparation classification
  * `25705f2` — command: prepare disabled ARI physical gateway and serial coordination
  * `ded169b` — docs: add Phase 6 physical commissioning preparation and operator procedures
  * final documentation synchronization commit records these hashes/regression counts.
