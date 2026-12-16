# Phase 4.1 live read-only control commissioning

Status: 2026-12-16. Branch `research/external-energy-management`. Application
version remains `0.9.2.1`; production schema remains v9; EMS research schema
remains v1. **Physical control remains locked.** No Modbus write, FC06/FC16
transmission, Passive Mode activation, inverter/battery/grid/firmware setting
change, gateway write authorization or production database migration was
performed.

This report records the sanitized results of deploying the Phase 4 read-only
control-readiness workspace, extending the Omarchy gateway read allowlist with
the reviewed FC03 intervals, and acquiring live evidence from both inverters
through the existing owning acquisition workers. Raw words, private
configuration, credentials, databases and hardware evidence remain outside Git.

## 1. Initial operational state

| Item | Observed state |
|---|---|
| Repository | Branch `research/external-energy-management`, clean at `9f9de7e` before Phase 4.1 edits |
| Application version | `v0.9.2.1` |
| Paths | Branch `/dev/nvme0n1p2`, 28 GiB free before backups (25 GiB free after backups/observation) |
| Monitoring service | `ari-sofar-monitor.service` active, one Python process, both acquisition workers and EMS shadow runner (`--ems-config config.ems.toml --host 127.0.0.1 --port 8788`) |
| Tunnel service | `ari-sofar-tunnel.service` active, existing PID unchanged throughout |
| Gateway service | Omarchy `ari-sofar-gateway.service` active before change; FC03 read-only with owner-only Bearer token; 13 allowlist intervals; no write endpoint/credential |
| ARI (`inverter_home`) | `HYD 10KTL-3PH`, firmware `V120005`, protocol `01.36`, direct remote RS485 via authenticated SSH tunnel/gateway, preferred first control experiment target |
| Labor (`inverter_lab`) | `HYD 8KTL-3PH`, firmware `V112351`, protocol `01.08`, SOLARMAN v5 communication, autonomous reference |
| Production DB | SQLite schema v9, ~3.4 GB, `PRAGMA quick_check = ok`, retention 6 h |
| EMS DB | Separate SQLite schema v1, ~0.4 GB, `PRAGMA quick_check = ok`, annotation preserved |
| EMS shadow | Enabled shadow-only (`shadow_only=true`, `physical_control=false`, `runner_running=true`), no error before deployment |
| Gateway allowlist | Existing production intervals only (13); no write authorization |
| Baseline 5-min window | `2026-12-16T20:28:06Z`–`20:33:06Z`, captured before any additional polling |

Initial baseline (5 minutes, existing production acquisition only):

| Metric | ARI | Labor |
|---|---:|---:|
| Cycles / success / failed | 300 / 300 / 0 | 275 / 275 / 0 |
| Overruns | 0 | 21 |
| Average / max cycle | 0.389 s / 0.824 s | 0.608 s / 4.014 s |
| Essential AC latency avg | 175.8 ms | 265.1 ms |
| Essential PV / battery latency avg | 65.4 / 66.5 ms | 158.4 / 147.5 ms |
| State acquisitions | 297 | 19 |
| DC-bus acquisitions | 55 | 34 |

## 2. Gateway read-only allowlist changes

The existing private Omarchy configuration was backed up, checksummed,
diffed and validated offline with the repository's static gateway loader before
being applied atomically and loaded by a controlled gateway-service restart.
Authentication, client restrictions, serial/slave identity (`slave_id = 1`),
rate limits and all existing read intervals were preserved. No write endpoint,
write credential, broadcast address, FC06/FC16, selector or arbitrary scan was
added.

Existing allowlist had 13 intervals. Fifteen reviewed read-only intervals were
added (12 missing reviewed measurement intervals plus 3 required capability-mask
intervals used by the existing reviewed diagnostics schedule):

| Address | Words | Purpose | Class |
|---:|---:|---|---|
| `0x0400` | 4 | `realtime_sysinfo_mask` capability mask for reviewed fault blocks | capability mask |
| `0x0405` | 18 | First fault register block | reviewed measurement |
| `0x0432` | 12 | Second fault register block | reviewed measurement |
| `0x0640` | 4 | `battery_totals_mask` capability mask for pack current limits | capability mask |
| `0x0644` | 2 | Battery pack charge/discharge current limits | reviewed measurement |
| `0x9000` | 4 | BMS system capability mask | reviewed measurement/mask |
| `0x900E` | 8 | BMS real-time diagnostic information | reviewed measurement |
| `0x9016` | 2 | BMS alarm words | reviewed measurement |
| `0x1040` | 4 | `config_battery_mask` capability mask for configured limits | capability mask |
| `0x104B` | 2 | Configured battery current limits | reviewed measurement |
| `0x1100` | 4 | Remote1 capability mask | reviewed measurement/mask |
| `0x1110` | 1 | Energy storage operating mode | reviewed measurement |
| `0x1180` | 4 | Remote3 capability mask | reviewed measurement/mask |
| `0x1184` | 2 | Passive timeout and fallback action | reviewed measurement |
| `0x1187` | 6 | Passive `Gdes`, `Blo`, `Bup` | reviewed measurement |

Existing `0x0404/1` and `0x06CC/1` were already authorized. Final configured
allowlist has 28 exact intervals, all for `slave_id = 1`. Offline validation
proved the reviewed intervals are allowed while adjacent/legacy/write-like
intervals are rejected. The live gateway status reported
`allowlist_interval_count = 28`, reachable, authenticated, no failure category
and all observed gateway requests successful.

Duplicate/adjacent intervals not expanded for convenience; existing non-reviewed
diagnostic addresses remain unauthorized on the gateway and produce explicit
`transport_error` entries (not inverter communication failures).

## 3. Backup and restoration verification

Private backups were created before changing anything, with SHA-256 checksums
and read-back verification:

* Monitoring configuration, EMS configuration, acquisition-state file, service
  unit and gateway configuration were backed up outside Git; original gateway
  configuration is also retained on Omarchy with owner-only permissions.
* Original and proposed gateway configurations were both parsed by the gateway
  configuration validator; only the reviewed read intervals differ.
* Production and EMS SQLite databases were backed up online with SQLite backup
  API and `PRAGMA quick_check = ok`; schema identity and annotation preserved.
* Restoration procedure (documented in private operator notes):
  1. Stop/restart only after `systemctl --user` maintenance coordination; no
     physical inverter restart.
  2. Restore private configuration files from the verified copies and compare
     SHA-256 checksums; restore the original gateway allowlist and restart the
     gateway service if rollback of the allowlist is required.
  3. Restore `ari-sofar-monitor.service` and restart the monitoring service;
     restore databases only if a database rollback is explicitly required
     (schema was not migrated).
  4. Verify authenticated gateway status, both acquisition workers, EMS shadow
     runner, fresh cycle timestamps and read-only Control Readiness endpoint.
* No restoration was needed; deployment remained stable. Databases and
  configuration were not modified beyond the reviewed read allowlist and
  candidate8 diagnostics assignment/interval tuning in private config.

## 4. Physical read-only acquisition results

All physical requests were FC03 reads through the existing single-owner
acquisition workers. No competing acquisition process, second master or write
credential was created. New measurements were integrated into the existing
versioned diagnostics scheduler (`sofar_g3_aux_122_candidate8`, additive over
immutable candidate6) using measurement-specific cadences and capability-mask
gating:

| Measurement group | Plan cadence (ARI / Labor) | Capability gate |
|---|---|---|
| Pack current limits `0x0644/2` | 5 s / 7.5 s | `0x0640` |
| Energy storage mode `0x1110/1` | 5 s / 7.5 s | `0x1100` |
| Fault words `0x0405/18`, `0x0432/12` | 10 s / 15 s | `0x0400` (mask-supported runs only) |
| BMS realtime/alarms `0x900E/8`, `0x9016/2` | 10 s / 15 s | `0x9000` |
| Passive config `0x1184/2`, `0x1187/6` | 10 s / 15 s | `0x1180` |
| Configured battery limits `0x104B/2` | 3600 s (static) | `0x1040` |
| Remote1/Remote3 capability masks | startup, 300 s revalidation, reconnect | self-gated |
| Operating state `0x0404/1` | adaptive ~1 s / 2 s interval | documented |
| Internal DC bus `0x06CC/1` | adaptive 3 s / 4 s interval | `0x06C0` |

Configured battery limits are read as static configuration context, not dynamic
BMS permission. Remote masks are revalidated on a bounded session TTL and fail
closed if revalidation fails. Every multi-field block preserves raw words,
offset, scale, unit, signed I32 status and decoder provenance. Auxiliary errors
distinguish `modbus_exception`, `communication_error` and configuration/transport
rejections (`transport_error`).

## 5. Register availability on both inverters

Reviewed register availability and decoded observations (mask-supported
intervals only; unsupported words never requested):

| Reviewed interval | ARI | Labor | Classification |
|---|---|---|---|
| `0x1100/4` Remote1 mask | `0x000FFFFFFFFF0FFF`, self-bits valid | same | fresh read-verified; unchanged |
| `0x1110/1` energy storage mode | `0` self-use | `0` self-use | fresh; unchanged |
| `0x1180/4` Remote3 mask | `0x000003FFFFFFFFFF`, self-bits valid | same | fresh read-verified; unchanged |
| `0x1184/2` timeout/action | `0 s`, `0` force standby | same | fresh; timeout disabled / inert |
| `0x1187/6` Gdes/Blo/Bup | `0 / 0 / 0 W` raw `[0,0]` ×3 | same | fresh signed-I32 reads; semantics unverified |
| `0x0405/18` fault block 1 | 12 mask-supported words `0x0405–0x0410` success (`0x0411–0x0416` mask-unsupported) | same | partial interval; 24/30 words overall |
| `0x0432/12` fault block 2 | all 12 words success and all zero | same | fresh; firmware map applicability unverified |
| `0x0644/2` pack current limits | `2.66 A` charge / `13.33 A` discharge raw `[266,1333]` | `13.33 A` / `13.33 A` raw `[1333,1333]` | fresh; dynamic BMS authority unverified |
| `0x9000/4` BMS mask | `0x000000010FFFFFFF`, self-bits valid | same | fresh read-verified |
| `0x900E/8` BMS realtime | success; fields parsed with unresolved semantics | success | fresh; units/boundary anomalies retained |
| `0x9016/2` BMS alarms | `[4096,0]` (`0x10000000`, bit 28 set) | `[0,0]` | fresh raw evidence; bit meanings unresolved |
| `0x104B/2` configured limits | `35.0 A / 35.0 A` raw `[3500,3500]` | `14.0 A / 14.0 A` raw `[1400,1400]` | static inverter-held config; not BMS permission |
| `0x0404/1` operating state | `2` on-grid | `2` on-grid | fresh when acquired; provisional code interpretation |
| `0x06CC/1` internal DC bus | ~663–674 V | ~677–691 V | acquired independently; boundary/semantics provisional |

Unsupported/unknown remained explicit: `0x0411–0x0416` (6 of 30 reviewed fault
words) are declared unsupported by both capability masks and were not
requested; zero words in supported ranges do not prove fault-free. Existing
non-reviewed diagnostics on ARI (`0x06C4`, `0x06CD`, `0x0417+`, `0x0680`,
`0x1046`, `0x1062`, `0x9018` where applicable) returned `transport_error`
because they are outside the authorized gateway allowlist; they were not
device communication failures.

## 6. Dynamic BMS limit findings

Representative observation covered naturally varying operation over
`2026-12-16T20:37:09Z`–`21:10:39Z` including acceptance windows; values did not
change despite battery power varying from 0 to 490 W (ARI) and -80 to +140 W
(Labor), battery voltage 392.7–431.8 V / 400.8–416.2 V, SOC 44 % / 86 %
(inverter telemetry), and temperatures 6 °C / 22 °C.

* `0x0644/0x0645` were constant under these conditions:
  * ARI: `2.66 A` charge / `13.33 A` discharge (raw `266/1333`), constant in
    every observation (over 100 readings across the extended observation).
  * Labor: `13.33 A` / `13.33 A` (raw `1333/1333`), constant in every
    observation.
* Configured limits `0x104B/0x104C` are `35 A / 35 A` (ARI) and `14 A / 14 A`
  (Labor), distinct from the pack current-limit values. They are inverter-held
  configuration, not dynamic BMS permission.
* No register variation occurred, so correlation with SOC/temperature/power
  changes cannot be established. The observed constancy is compatible with a
  fixed configured/pack limit, a BMS-clamped constant permission, or an
  inverter-calculated cap; the inspected documentation does not resolve this.
* BMS realtime `0x900E` reports a different voltage boundary and scaling than
  the inverter battery interface: e.g. ARI BMS total voltage ~53.6–53.8 V while
  inverter battery voltage ~393–431 V; Labor ~52.5 V vs ~401–416 V. BMS total
  current varied (ARI raw negative/positive values ~-1.4 to +5 A; Labor
  ~-19 to +4 A) in ways not directly equal to inverter battery current; sign,
  scale and measurement boundary remain unresolved. BMS capacity raw `50`
  (ARI) / `945` (Labor) and SOC `51 %` / `95 %` also disagree with inverter
  telemetry SOC, reinforcing that these are separate unverified sources.
* **No dynamic BMS permission can be inferred from these values.** The two
  registers remain documented-unverified current limits.

### Derived battery power candidates

`control/bms.py` computes `U_battery × |I_limit|` with a separate conservative
`0.9` research factor, preserving timestamps, ages, skew, provenance, original
current and both unmodified (`raw_product_w`/`unmodified_power_limit_w`) and
derated (`conservative_power_limit_w`/`derated_power_limit_w`) values. Live
examples at the end of acceptance (voltage ~395.6 V ARI / ~404.8 V Labor):

| Candidate | ARI raw U×I | ARI ×0.9 | Labor raw U×I | Labor ×0.9 |
|---|---:|---:|---:|---:|
| Charge | ~1052 W | ~947 W | ~5396 W | ~4856 W |
| Discharge | ~5273 W | ~4746 W | ~5396 W | ~4856 W |

Candidates were explicitly `candidate_unverified` / unusable for control:
timestamp skew exceeded the 5 s contemporaneous bound in the sampled snapshot
(and even contemporaneous values retain unverified current semantics, voltage
boundary, units and direction). Nominal battery ratings were never substituted.
The `0.9` factor is a software assumption, not a manufacturer-validated margin.

## 7. BMS permission findings

| Question | Result |
|---|---|
| Explicit BMS charge/discharge permission or enable register | **Not identified/available** in inspected protocol documentation or live reviewed intervals |
| Permission inferred from pack current limits | **No** — dynamic authority unverified; fail-closed |
| BMS communication status register | **Not available**; BMS data blocks answer but there is no validated explicit communication-status register; fault-map BMS communication bits (157–160) were zero in supported fault words, but firmware applicability and incomplete coverage prevent a confirmed-ok claim |
| Battery availability | `available` from fresh inverter battery V/I/P/SOC/temperature; distinct from BMS permission |
| BMS protection state | Raw protection words `0x9014/0x9015` = `0/0` both installations; no verified bit semantics, so `unknown`, never `confirmed_clear` |
| BMS alarm state | Raw `0x9016/2`; ARI bit 28 set, Labor zero; meanings unresolved, never alarm-free |
| Current limits | Read-verified but authority/units/boundary unresolved; candidates only |
| BMS temperature/identity | Raw values and identity read-verified; temperature scale and capacity semantics unresolved |

## 8. BMS alarm and protection findings

* ARI `0x9016/2` raw `[4096, 0]` = `0x10000000`: bit 28 of the 32-bit alarm
  word set, constant across every observation and unchanged by power/SOC/temp
  drift in this interval. Labor `[0,0]`: no bits set. No vendor bit definition
  is assigned; bit 28 remains **unresolved**.
* Protection words inside `0x900E/8`: `bms_protection_0/1` = `0/0` on both
  inverters throughout; bit meanings still unpublished, so this is not a
  confirmed-clear state.
* The second alarm word `0x9017` was zero on both.
* BMS alarm/protection status remains a control-readiness blocker
  (`bms_alarm_status_unknown`/stale or unknown per freshness). Previously
  reported ARI bit 28 is now verified as persistent raw live evidence, not
  explained.

## 9. Complete fault evidence

* Reviewed fault map `sofar-g3-v1.22-faults/1` covers 30 words / 480 bits at
  `0x0405/18` and `0x0432/12`. Firmware applicability to `V120005/01.36` and
  `V112351/01.08` remains unverified.
* Both inverters declare `0x0411–0x0416` (fault words 13–18, 6 of 30 words) mask
  unsupported. The scheduler requested only contiguous mask-supported runs:
  `0x0405/12` and `0x0432/12` (24/30 words), with zero raw words on all
  acquisitions and consistent zero words between consecutive reads.
* Fault coverage is therefore **incomplete** (`coverage_complete=false`), and
  readiness classifies it as `unknown_fault_status` (never confirmed
  fault-free) even when fresh. No active documented or unknown set bits were
  observed in the 24 acquired words. No physical fault was induced.

## 10. Energy storage mode and Passive Mode configuration

Both inverters remain autonomous self-use (`0x1110 = 0`). Fresh readback on both:

| Register | ARI | Labor |
|---|---|---|
| `0x1110` energy storage mode | `0` self-use | `0` self-use |
| `0x1184` Passive timeout | `0 s` (disabled) | `0 s` (disabled) |
| `0x1185` timeout fallback action | `0` force standby | `0` force standby |
| `0x1187` `Gdes` | `0 W` raw `[0,0]` | `0 W` raw `[0,0]` |
| `0x1189` `Blo` | `0 W` raw `[0,0]` | `0 W` raw `[0,0]` |
| `0x118B` `Bup` | `0 W` raw `[0,0]` | `0 W` raw `[0,0]` |
| `0x1104` remote on/off (existing evidence) | `1` power on | `1` power on |
| `0x1105` power control flags | `0` | `0` |

Capability masks remain exactly Remote1 `0x000FFFFFFFFF0FFF` and Remote3
`0x000003FFFFFFFFFF` on both, fresh and self-bit valid with all required
targets supported. No value was modified; zero configuration readback is not
physical control proof.

## 11. Measurement freshness matrix

Freshness classes follow `control/freshness.py` (control max ages: fast
electrical/battery 5 s, operating state 5 s, fault safety 15 s, BMS safety
15 s, dynamic limit 10 s, energy-management mode 10 s, static config 7 d,
capability masks 600 s). Acceptance window `2026-12-16T21:13:35Z`–`21:18:35Z`.

| Measurement group | ARI acquisition (5 min) | ARI freshness vs control max | Labor acquisition (5 min) | Labor freshness vs control max |
|---|---|---|---|---|
| Operating state `0x0404` | 298 reads; gap p50 1.01 s, max 2.64 s | 297/297 gaps <=5 s; final age 0.96 s | 106 reads; gap p50 2.96 s, max 6.76 s | 100/105 gaps <=5 s; final age 1.58 s |
| Pack current limits `0x0644/2` | 46 reads; p50 6.01 s, p95 9.04 s, max 11.94 s | 42/45 gaps <=10 s; final age 1.9 s | 31 reads; p50 8.09 s, p95 16.08 s, max 23.91 s | 25/30 gaps <=10 s; occasional research-usable gaps |
| Energy storage mode `0x1110` | 40 reads; p50 6.98 s, p95 11.01 s, max 16.03 s | 31/39 gaps <=10 s; final age 4.9 s | 29 reads; p50 8.10 s, p95 16.39 s, max 25.11 s | 20/28 gaps <=10 s; final age 7.8 s |
| Fault words `0x0405/12` + `0x0432/12` | 26 reads each; p50 11.1-11.9 s, max 14.94 s | 25/25 gaps <=15 s; final age 6.9 s | 17 reads each; p50 16.8-16.9 s, max 23.94 s | 0/16 gaps <=15 s on SOLARMAN |
| BMS realtime/alarms `0x900E/8`, `0x9016/2` | 26 reads each; p50 11.9 s, max 14.02 s | 25/25 gaps <=15 s; final age 3.9 s | 16-17 reads; p50 17.2-17.4 s, max 26.23 s | 0/15-16 gaps <=15 s on SOLARMAN |
| Passive config `0x1184/2`, `0x1187/6` | 23-24 reads; p50 11.9-12.0 s, p95 16.0 s, max 23.0 s | ~10-12 s typical; occasional longer | 16 reads; p50 16.9 s, max 38.9 s | slower than 10 s target |
| Configured limits `0x104B/2` | static hourly/startup; final age minutes | static config control-usable (<=7 d) | static hourly/startup; final age minutes | static config control-usable (<=7 d) |
| Internal DC bus `0x06CC` | 85 reads; p50 3.98 s, max 4.10 s | 84/84 gaps <=5 s; final age 1.3 s | 34 reads; p50 5.00 s, p95 8.25 s, max 121 s | 16/33 gaps <=5 s; one slow outlier suppresses adaptive attempt |
| Capability masks `0x1100/4`, `0x1180/4` | revalidated on 300 s TTL/reconnect | fresh/control-usable; final ages 80/82 s | same | fresh/control-usable; final ages 52/66 s |
| Battery/PCC/PV fast telemetry | 299 cycles each | control-usable (<5 s) | 274 cycles each | control-usable (<5 s) |
| BMS permissions/limits (power W) | no validated source | unknown/fail-closed | no validated source | unknown/fail-closed |

Final readiness snapshot (both devices) had all required electrical/battery/
state/mode/fault/safety readings control-usable; the remaining blockers were
BMS permission/limit authority, BMS alarm/protection semantics, fault coverage,
ownership, watchdog and restoration, not missing fresh measurements at that
snapshot. Some trailing/p95 gaps above show where scheduling or SOLARMAN
transport can still produce transient `STALE`/`research_usable` evidence; those
are reported rather than hidden by relaxing deadline policy.


## 12. Control-readiness status for both inverters

| Field | ARI (`inverter_home`) | Labor (`inverter_lab`) |
|---|---|---|
| Overall status | `BLOCKED_BY_BMS` | `BLOCKED_BY_BMS` |
| Firmware / transport identity | `V120005`, remote RTU/gateway/tunnel | `V112351`, SOLARMAN v5 |
| Communication health | healthy; acceptance 299/299 cycles, 0 failed; gateway reachable/auth all success | healthy; acceptance 274/274 cycles, 0 failed |
| External-control masks | Remote1/Remote3 fresh valid, required targets supported, unchanged | identical |
| Energy storage mode | `0` self-use, control-usable (age ~4.9 s) | `0` self-use, control-usable (age ~7.8 s) |
| Operating state | `2` on-grid, control-usable (age ~1.0 s) | `2` on-grid, control-usable (age ~1.6 s) |
| Fault status | `unknown_fault_status`: fresh 24/30 supported words zero; 6 mask-unsupported; not fault-free | same |
| BMS communication status | `unknown` (no validated register) | `unknown` |
| BMS alarm/protection status | `unknown`; raw protection `0/0`, alarm `[4096,0]` bit 28 set unresolved | `unknown`; protection `0/0`, alarm `[0,0]` |
| Charging permission | `unknown` (`no_validated_bms_permission_register`) | `unknown` |
| Discharging permission | `unknown` | `unknown` |
| Pack current limits | 2.66 A charge / 13.33 A discharge, fresh raw evidence (~1.9 s age) | 13.33 A / 13.33 A; read-verified; occasional >10 s gaps |
| Config. battery current limits | 35 A / 35 A (inverter-held config) | 14 A / 14 A |
| Derived battery power candidates | charge 962 W / discharge 4822 W (raw 1069/5357 W, x0.9, skew 0.88 s; semantics unverified; not control-usable) | charge/discharge 4889 W each (raw 5432 W, x0.9, skew 9.18 s -> `timestamps_not_contemporaneous`; not control-usable) |
| Verified battery power limits | none | none |
| Measurement freshness | all required readings control-usable at final snapshot; occasional trailing gaps noted in matrix | all required readings control-usable at final snapshot; SOLARMAN p95 gaps noted |
| Communication ownership | `monitoring_acquisition_active`; exclusive control ownership false | same |
| Watchdog configuration / verification | timeout 0 s, fallback force standby; verification `unverified` | same |
| Restoration-plan readiness | `not_prepared` (read-only endpoint does not capture live snapshot) | same |
| Operator write authorization | not granted; physical control locked | same |
| Specific unresolved blockers | BMS permissions unknown; dynamic BMS limit authority unverified; BMS communication status unknown; fault coverage incomplete; BMS alarm/protection bit meanings unresolved; ownership, watchdog, restoration | identical, plus SOLARMAN freshness cadence limitations |
| Physical command authorization | none; `physical_control_locked=true`, `physical_write_authorized=false`, `physical_transmission=false` | same |


## 13. Acquisition performance before and after

Final post-deployment acceptance window `2026-12-16T21:13:35Z`–`21:18:35Z`
(300 s), compared with baseline `20:28:06Z`–`20:33:06Z`:

| Metric | Baseline ARI | Final ARI | Baseline Labor | Final Labor |
|---|---:|---:|---:|---:|
| Window | 20:28:06-20:33:06 | 21:13:35-21:18:35 | 20:28:06-20:33:06 | 21:13:35-21:18:35 |
| Cycles / success / failed | 300 / 300 / 0 | 299 / 299 / 0 | 275 / 275 / 0 | 274 / 274 / 0 |
| Overruns | 0 | 2 | 21 | 17 |
| Average / max cycle | 0.389 s / 0.824 s | 0.395 s / 1.146 s | 0.608 s / 4.014 s | 0.626 s / 3.889 s |
| Essential AC latency avg / max | 175.8 / 340.8 ms | 175.3 / 395.8 ms | 265.1 / 1953.6 ms | 271.8 / 3332.6 ms |
| Essential PV latency avg / max | 65.4 / 233.7 ms | 65.8 / 232.2 ms | 158.4 / 3403.3 ms | 134.0 / 949.6 ms |
| Essential battery latency avg / max | 66.5 / 233.9 ms | 66.2 / 232.2 ms | 147.5 / 2103.0 ms | 140.8 / 3413.5 ms |
| State acquisitions (avg latency) | 297 (51.9 ms) | 298 (53.4 ms) | 19 (166.4 ms) | 106 (113.9 ms) |
| DC-bus acquisitions (avg latency) | 55 (58.4 ms) | 85 (62.8 ms) | 34 (107.1 ms) | 34 (170.2 ms) |
| Essential block failures / Modbus exceptions | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| Reviewed control auxiliary success blocks (acceptance) | - | limits 47, mode 41, fault 53, BMS 53, passive 48 | - | limits 32, mode 30, fault 35, BMS 34, passive 33 |
| Auxiliary transport/config rejections (allowlist) | - | 18 transport_error + 1 capability_unknown | - | 0 communication failures (1 disabled mask exception) |

Additional acceptance observations: ARI adaptive deferrals did not reduce
acquisition; two overruns occurred on slow optional/essential timing (max cycle
1.146 s). Labor overruns 17 vs baseline 21 with more optional work; adaptive
scheduler deferred control optional requests when slack was insufficient and
occasional SOLARMAN timeouts still caused 3-4 s cycles and temporary adaptive
outlier suppression (e.g. one 121 s DC-bus gap). Neither installation had a
failed essential cycle or Modbus exception.

Production row writes in acceptance: 573 cycles, 2,242 blocks and 28,600
measurements (includes retention-managed history; schema unchanged). Main SQLite
file remained ~3.4 GB with WAL checkpoints; total production main+WAL delta
~11.2 MB over the 5-min sample window. EMS DB total delta ~12.0 MB over ~4.9
min (~41 KB/s); 399 new frames, 1,995 decisions, 1,197 simulations; EMS
computational time ~43 ms/frame average, ~85 ms max; process RSS 71->73 MB and
CPU ~13 % during combined load. EMS session/annotation preserved, no shadow
failures.


No essential block failures or Modbus exceptions occurred; ARI/Labor
essential failure cycles = 0. Gateway restart maintenance caused one transient
ARI partial cycle at `20:33:27Z` before final deployment; service recovered on
the next cycle. Auxiliary `transport_error` entries are gateway allowlist
rejections of existing non-reviewed diagnostics (no serial traffic), not
inverter failures. Overruns stayed comparable to baseline; Labor adaptive
scheduler deferred optional work when needed rather than delaying essentials.

_No schema migration; database health remained `quick_check=ok` and retention/annotation preserved._

EMS shadow overhead remained modest: frames processed, decisions and simulated
results continued; no EMS shadow failure after the fixed deployment (an initial
adapter `mask_self_bits_set` call bug was observed during the first restart,
fixed before final deployment and covered by tests). Computed EMS overhead
averaged ~0.043 s per frame in the 5-min window (max ~0.085 s), with process
memory/CPU bounded and no shadow failures.

## 14. Live EMS workspace verification

Playwright live verification against the running service (`http://127.0.0.1:8788`)
confirmed:

* All six workspace sections mounted once and persisted: Research status,
  Electrical operating conditions, Control readiness · read-only, Strategy
  comparison, Historical analysis, ARI versus Labor.
* Control Readiness displayed `Physical control locked`, overall status
  (`Blocked by BMS`), selected inverter, mode/states, configured battery
  current limits, pack current limits, candidate battery power limits labelled
  “Candidate unverified · research candidate … W (not manufacturer-confirmed)”,
  fault/BMS status, measurement freshness count, capability masks, watchdog
  configuration (timeout 0 s · fallback force standby), watchdog verification
  unverified, restoration plan not prepared and write authorization not granted.
* Expandable details contained raw words, observation provenance and unresolved
  semantics without cluttering the main panel; background refresh preserved
  section/field/details DOM identity and selected device.
* Switching to Labor updated fields in place; all three themes (dark, light,
  instrument) were applied and captured to private screenshots outside Git;
  no browser console/page errors; no range sliders and only the drawer Close
  button exist. No active control button/slider/write endpoint was added.
* A temporary readiness API failure retained last valid values and marked them
  stale in tests; backend stays GET-only with 405 for POST/PUT/DELETE and 404
  for unknown devices.

## 15. ARI versus Labor comparison findings

Extended comparison evidence recorded in
[ems-ari-labor-comparison](ems-ari-labor-comparison.md):

* Identical external-control capability masks and readback values (Remote1/
  Remote3 masks, self-use mode 0, passive timeout 0/action 0, Gdes/Blo/Bup 0).
* Firmware/profile identity differs (`V120005/01.36` vs `V112351/01.08`);
  configured battery current limits differ (`35 A` vs `14 A`).
* Pack current limits differ (`2.66 A charge / 13.33 A discharge` ARI vs
  `13.33 A / 13.33 A` Labor) and stayed constant under the observed conditions.
* BMS alarm raw words differ persistently (ARI word0 bit 28 set; Labor zero);
  protection words zero on both; BMS communication/permission registers not
  available; no causal attribution is made.
* Battery operating conditions differ (ARI SOC 44 %, 6 °C, power 0…+360 W in
  final acceptance, extended observation -130…+460 W; Labor SOC 86 %, 22 °C,
  power 0…+110 W in final acceptance, extended included small discharge).
  Inverter AC/PCC/DC-bus measurements differed descriptively (ARI DC bus
  ~666–674 V, Labor ~679–688 V); no causation inferred.
* Fault supported words zero on both with same incomplete coverage; firmware
  applicability unresolved.
* Freshness: ARI mostly meets control deadlines for fast measurements after
  tuning; Labor SOLARMAN is throughput-limited and occasionally has stale
  mode/fault/BMS/DC-bus intervals due adaptive deferral or slow outliers. These
  are explicit readiness limitations, not relaxed safety deadlines.

## 16. Independent measurement validation procedure (Emonio P3, pending operator execution)

Independent Emonio measurements were not captured automatically during this
session. **Status: pending operator execution**; no independent evidence is
fabricated. Concise operator procedure (consistent with
[emonia-validation](../emonia-validation.md)):

1. Confirm exclusive logger ownership; record software version/catalogue,
   device firmware/protocol, Emonio P3 location/firmware and both clocks
   (offset recorded, not silently aligned).
2. Record measurement boundary: CT location (PCC vs inverter terminals),
   CT model/ratio/orientation arrow, phase conductor mapping, voltage reference
   point and Emonio sampling interval. Do not move wiring for the test.
3. Under a known steady grid-import condition (load on, PV/battery export
   absent/controlled), capture simultaneous ≥60 s windows from Emonio P3 and
   the local viewer; record SOFAR raw PCC aggregate/phase signs from `0x0488`
   and phase registers, normalized EMS PCC signs (positive import), battery
   current/power sign/SOC and timestamps.
4. Under a known steady export condition (or safe naturally occurring reverse
   flow), repeat and verify opposite sign; repeat with steady charging and
   discharging if ordinary conditions allow; use a deliberate single-phase
   load only if already safely available to verify phase assignment.
5. Compare medians and raw words/magnitudes within stated tolerance; classify
   consistent / scale-offset / sign difference / phase permutation / not
   comparable. Never modify stored SOFAR values or sign conversion from this
   trial.
6. Preserve timestamps, raw evidence, CT/phase assumptions, uncertainty and
   operator notes privately; update only the verification status and remaining
   caveats in the authorization checklist. Complete E0–E2 independent PCC sign
   validation before any future physical control command.

## 17. Remaining manufacturer questions

Each question records existing local/documentary evidence before asking SOFAR
technical support:

| # | Question | Existing evidence before asking |
|---:|---|---|
| 1 | Does HYD firmware `V120005` (protocol `01.36`) support FC16 for the Passive Mode target block `0x1187/6`? | V1.22/2021 document I32 ordering and write grouping notes, but no explicit FC06/FC16 support statement; no writes performed. |
| 2 | Which register grouping is mandatory/atomic for `Gdes`/`Blo`/`Bup`: `0x1187/6`, `0x1189/4`, or individual writes? | V1.22 mentions length 6 at `0x1187` and 2021 mentions length 4 at `0x1189`; local readback `[0,0,0,0,0,0]`; no write test. |
| 3 | What is the documented activation sequence for Passive Mode? | `0x1110=3` and `0x1187/0x1189/0x118B` are documented RW; current mode 0 both; sequence/selector semantics unverified. |
| 4 | Is a separate selector or control flag required (e.g. `0x1105`, `0x1111`, `0x1120`, `0x1130`)? | `0x1105=0` on both; selectors deliberately never written/read as diagnostic shortcut; V1.22 notes selector/write-triggered updates. |
| 5 | Which command refresh policy is required for `Gdes/Blo/Bup`, and do values persist? | V1.22 marks setpoints volatile; community warns of EEPROM wear; endurance/refresh requirement unresolved. |
| 6 | Which communication events reset the Passive Mode watchdog (`0x1184`)? | Timeout currently 0 (disabled) and action 0 on both; documentation says timeout executes fallback if no communication arrives, but does not define which requests reset it. |
| 7 | What precisely occurs physically when the watchdog expires (force standby vs restore previous storage mode)? | Action register readback 0 on both; physical standby/fallback behavior not locally verified. |
| 8 | Are Passive Mode setpoints volatile RAM or EEPROM-backed; what is minimum safe write interval/endurance? | V1.22 says volatile but not whether EEPROM-backed; no manufacturer endurance rating; no writes performed. |
| 9 | Do `0x0644/0x0645` represent actual dynamic BMS current permissions, or fixed/clamped/derived values? | Live read-verified constant `2.66/13.33 A` ARI, `13.33/13.33 A` Labor under varying power/SOC/temp; documentation labels pack charge/discharge current limitation but does not establish dynamic BMS authority. |
| 10 | Which registers expose charge and discharge permission (or enable/disable) from the BMS? | No validated register found in inspected 2021/V1.22/BMS area; current limits and BMS realtime words are not permission; no bit definitions published. |
| 11 | Which registers expose authoritative BMS protection/alarm information, and what are the bit meanings including `0x9016` bit 28? | `0x9014/0x9015=0/0`, `0x9016` ARI `[4096,0]` bit 28 set / Labor zero; bit meanings unpublished; protection words raw. |
| 12 | How are `Gdes`, `Blo` and `Bup` prioritized when their objectives conflict, and how do BMS/SOC/temperature/grid limits override them? | Registers documented; equal-bound `Blo=Bup` and interaction not documented; no physical control test; current values zero. |
| 13 | Does Passive Mode retain the internal Unbalanced Support algorithm? | `0x1038=1` enabled on both; effective phase regulation behavior unresolved; control-mode interaction unknown. |
| 14 | Is independent external per-phase active power control supported, or only aggregate `Gdes`? | Protocol documents aggregate `Gdes`; phase powers are telemetry; no per-phase command register identified; phase cancellation descriptive only. |

## 18. Regression test results

* Full suite: **810 passed, 6 skipped, 0 failed** (`pytest -q`,
  `642.52 s`, 1 non-failing multiprocessing deprecation warning).
* New focused tests (`tests/test_control_phase41.py`, browser addition):
  candidate8 additive/immutability, reviewed interval/cadence/history mapping,
  capability-mask gating and periodic revalidation, interval scaling, signed
  I32 passive decoding, BMS alarm raw bits, pack/configured limit mapping,
  incomplete fault coverage/mask unsupported words, derived U×I×0.9 candidate
  provenance, freshness/capability staleness, device separation, GET-only
  readiness API, no write endpoint/executor, gateway exact allowlist and write
  config rejection, workspace new fields/details/persistence.
* Existing regression assertions preserved; synthetic transport responses only;
  no automated test connects to physical inverters or transmits writes.

## 19. Production safety verification

* Final running monitor is `ari-sofar-monitor.service` active with both workers
  and EMS shadow runner; tunnel service active with unchanged PID; gateway
  active with read-only 28-interval allowlist and authenticated reachable status.
* All observed inverter requests were FC03 reads through the existing gateway/
  SOLARMAN owner; no FC06/FC16, broadcast, selector write, write credential,
  generic write endpoint or physical command executor exists or was invoked.
* Physical control remains locked in API (`physical_control_locked=true`,
  `physical_write_authorized=false`, `physical_transmission=false`) and UI
  (`Physical control locked`); operator write authorization is not granted.
* Production database schema remains v9; EMS schema v1; both `quick_check=ok`;
  no migration or destructive retention change; private data ignored by Git.
* No competing acquisition process started; no inverter/battery/logger restart;
  only authorized controlled monitor/gateway service restarts occurred.

## 20. Git commits and remote synchronization

* `d9e5edb` — Add reviewed read-only control-readiness acquisition schedule
* `c9b2be5` — Surface live control-readiness evidence and freshness in workspace
* `64d0dff` — Document Phase 4.1 live read-only control commissioning
* A final synchronization commit updates this Git section; all commits are pushed
  to `origin/research/external-energy-management`. No merge into main, release
  tag, version change or history rewrite was performed.

## 21. Exact remaining physical control blockers

Resolved in Phase 4.1: Control Readiness workspace deployed and operational;
both inverters acquired reliably; external-control masks fresh/valid and
unchanged; current mode/state/passive config acquired; pack current limits and
BMS raw diagnostics/alarms acquired live; BMS alarm bit 28 freshness confirmed
as raw evidence; fault words fresh for mask-supported coverage; derived
candidate provenance exposed; gateway read allowlist extended safely; workspace
verified with real measurements.

Still unresolved (fail-closed blockers):

1. **BMS permissions/limits authority**: no validated charge/discharge
   permission registers; `0x0644/0x0645` dynamic BMS authority, units/boundary
   and direction unverified; derived power candidates not control-usable.
2. **BMS alarm/protection semantics**: `0x9016` bit 28 unresolved; protection
   words zero but bit definitions unpublished; zero not confirmed clear.
3. **Fault coverage/firmware applicability**: 6/30 fault words mask-unsupported
   (cannot claim complete fault-free); V1.22 fault map applicability to
   `V120005`/`V112351` unverified.
4. **BMS communication status**: no validated explicit register; cannot claim
   confirmed BMS communication.
5. **Freshness limitations**: Labor SOLARMAN throughput/adaptive outliers cause
   intermittent stale mode/fault/BMS/DC-bus intervals; some ARI trailing gaps
   occurred under combined load; safety freshness deadlines were not relaxed.
6. **Exclusive control ownership/handover**: monitor currently owns channel;
   coordinated acquisition pause/handover not exercised physically.
7. **Watchdog/fallback physical semantics**: timeout/action currently 0/0;
   timeout reset trigger, minimum timeout, actual standby/restore behavior
   unverified.
8. **Restoration plan**: read-only endpoint does not capture a live restoration
   snapshot; restoration/rollback not physically tested.
9. **Write capability**: existing gateway/transport are read-only FC03 with no
   write credential/write allowlist/write endpoint; a separately authorized
   write-capable gateway/controller and bench validation are required.
10. **Write function/sequence/endurance**: FC16 support, atomic grouping,
    activation sequence, refresh policy and EEPROM endurance unresolved.
11. **Independent PCC/battery sign validation**: Emonio P3 procedure pending
    operator execution; normalized PCC sign not independently validated.
12. **Electrical safety/independent shutdown**: qualified operator procedure
    and independent isolation/separation outside software rollback required.
13. **Operator authorization**: separate written ARI-only bounded experiment
    authorization (E0/E1/E2) not granted; changing operating mode may itself
    change inverter behavior; zero bounds are not assumed electrically neutral.

## 22. Recommended next development phase

1. **Documentation/semantics**: send manufacturer question list; obtain
   authoritative BMS permission/protection/alarm definitions, `0x0644/0x0645`
   authority, fault map applicability and Passive Mode write/sequence/endurance
   clarifications.
2. **BMS/fault closure**: if still unresolved, evaluate approved additional
   reviewed read-only registers or operator-approved safe envelope; do not
   invent permissions. Reduce Labor polling workload or tune per-measurement
   cadences so control deadlines are either met or explicitly reported; keep
   adaptive deferrals fail-closed.
3. **Independent validation**: execute Emonio P3 PCC/battery sign/phase
   procedure under ordinary conditions and record evidence privately.
4. **Write-path preparation (separate authorization)**: design separate
   write-capable gateway authorization and exclusive ownership handover;
   implement only after software/bench tests with no physical inverter writes
   until explicitly authorized; review E0 neutral Passive activation, E1
   Gdes tracking only, E2 battery bound behavior separately with operator
   supervision, bounded duration/magnitude, abort criteria and independent
   electrical shutdown. Do not execute E0–E2 in this read-only phase.

## Explicit answers

* **Is the new Control Readiness workspace deployed and operational?** Yes;
  process serves GET-only routes and live workspace verified with real data.
* **Are both inverters still being acquired reliably?** Yes; final acceptance
  299/299 ARI cycles and 274/274 Labor cycles, 0 failures; overruns 2/17
  comparable to baseline; both workers and EMS shadow operational.
* **Are dynamic battery current limits actually available?** As fresh read-only
  register values `0x0644/0x0645`, yes; as verified dynamic BMS permissions,
  **no**.
* **Can their BMS authority be established?** **No** from current documentation/
  observations; constant under varied battery power; unresolved semantics.
* **Can battery power limits be derived reliably?** Only labelled research
  candidates with provenance and 0.9 factor; not reliability/control-qualified;
  current samples often fail contemporaneous timestamps and semantics unverified.
* **Are complete fresh fault words available?** Supported 24/30 words fresh
  and zero/consistent, but complete 30-word coverage **no** (6 mask-unsupported);
  status unknown, never confirmed fault-free.
* **Are BMS permissions available?** **No** validated charge/discharge
  permission registers; unknown/fail-closed.
* **Is energy storage operating mode being acquired?** Yes, fresh `0x1110=0`
  self-use on both, subject to adaptive freshness gaps on Labor.
* **Are external-control capability masks fresh and valid?** Yes; both Remote1/
  Remote3 masks fresh, self-bit valid, required targets supported and unchanged.
* **Which requirements are now satisfied?** Read-only deployment/workspace,
  read allowlist extension, mask/configuration/mode/state acquisition, pack/BMS/
  fault raw acquisition, freshness visibility, derived-candidate provenance,
  gateway/auth safety and regression coverage.
* **Which requirements remain unresolved?** BMS permissions/limit authority,
  BMS protection/alarm bit semantics, complete fault coverage/firmware
  applicability, BMS communication status, Labor/occasional freshness,
  ownership handover, watchdog/restoration physical verification, write gateway/
  sequence/endurance, independent Emonio sign validation and operator/electrical
  safety authorization.
* **Can the existing RS485 hardware be retained unchanged?** Yes, the existing
  ARI FTDI/Omarchy gateway/authenticated tunnel and Labor SOLARMAN connection
  remain physically capable for read-only work; future writes require separate
  authorized gateway/controller software and ownership handover, not new wiring
  in Phase 4.1.
* **What exact work remains before a supervised physical control experiment?**
  Close all blockers in section 21: manufacturer ambiguity/write semantics,
  verified BMS permission/limit source or approved envelope, fresh complete
  fault/BMS interpretation, explicit freshness limits resolved/reported,
  ownership handover, restoration/watchdog verification, independent Emonio
  PCC/battery sign validation, separate read/write gateway authorization,
  operating-mode-change warning/abort plan, bound E0/E1/E2 protocol and
  independent electrical shutdown/operator authorization.
