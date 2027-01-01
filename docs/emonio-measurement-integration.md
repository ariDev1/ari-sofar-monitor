# Optional read-only Emonio P3 measurement source (Stage 1)

Status: **implemented and focused-tested (`7ca3488`) and operationally deployed
for read-only Stage 1 on the Omarchy/ARI EMS controller on 2027-01-01; not
deployed on Toshi/Labor and not connected to inverter regulation.** See the
[Stage 1 deployment record](deployment-revisions.md#2027-01-01-omarchy-ems-controller-7ca3488-stage-1-emonio-read-only-measurement-deployment).
Stage 1 adds only read-only measurement acquisition and exposure. No closed-loop
power regulation, inverter write, new systemd service, new configuration file,
database schema or runtime dependency is added. Existing Fixed Passive
regulation, ownership, authorization, restoration and command safeguards are
unchanged.

## 1. Scope and boundary

The autonomous `ari-sofar-ems-controller` on Omarchy/omaMac can optionally own
one explicitly assigned Emonio P3 over Modbus/TCP. It runs an isolated
measurement worker in the existing controller process and exposes the latest
snapshot through the existing authenticated controller API and Viewer proxy.
It never transmits to the Emonio or inverter from this path, never uses the
measurement in Fixed Passive preflight/regulation, and never makes an Emonio
failure a blocker for existing inverter control or restoration behavior.

The module `src/ari_sofar/ems_controller/emonio.py` is an original standard-
library implementation based on documented/verified protocol facts. No
source-available ARI Emonio Viewer source code is copied or imported. The
legacy monitor EMS research runtime (`config.ems.toml` /
`config.ems.example.toml`, `/api/v1/emonio/*`) remains independent and
unchanged; the separate offline `EmonioRecordedAdapter` boundary is preserved.

## 2. Configuration

The existing controller `controller.toml` accepts one optional table,
disabled by default:

```toml
[measurement.emonio]
enabled = false
id = "emonio_ari_pcc"                 # measurement identity / provenance
address = "emonio.example.invalid"    # operator-assigned host or IP; required when enabled
port = 502
unit_id = 1
poll_interval_s = 2.0                 # 0.25..3600 s
timeout_s = 1.0                       # 0.05..60 s; must be <= poll_interval_s
max_age_s = 6.0                       # >= poll_interval_s; stale threshold
reconnect_backoff_s = [1.0, 2.0, 5.0, 10.0, 30.0]  # 1..8 values, 0.05..300 s
register_map = "P3-3.0.79-verified"
firmware_version = "unknown"          # operator-declared provenance; no device probe
measurement_point = "pcc"             # operator-confirmed boundary
phase_mapping = "A=L1,B=L2,C=L3"      # operator-confirmed mapping
sign_convention = "meter_native"      # only supported value; signs preserved
```

Validation is strict: unsupported fields, multiple/non-table devices, invalid
port/unit/bounds, unknown register maps, `timeout_s > poll_interval_s`,
`max_age_s < poll_interval_s`, empty backoff lists and sign-inversion rules are
rejected before startup. Loading/`--check` never opens a socket or creates state.
Existing controller configurations without `[measurement.emonio]` load
identically, including Labor configurations without an Emonio; an existing
config may omit the whole `[measurement]` table or disable it explicitly.
The shipped `config.ems-controller.example.toml` contains a disabled example
section. Changing the assignment requires an owner-only controller config edit
and an approved controller maintenance/startup; there is no live reload or new
configuration file.

## 3. Protocol, decoding and measurement contract

The worker uses one persistent Modbus/TCP TCP connection and only **FC03**
(Read Holding Registers) against the four 16-register measurement blocks:

| Block | Base register | Register count |
|---|---:|---:|
| A | 0 | 16 |
| B | 100 | 16 |
| C | 200 | 16 |
| TOTAL | 300 | 16 |

Each block decodes the eight two-register quantities at offsets `0, 2, 4, 6, 8,
10, 12, 14`: `vrms`, `irms`, `p`, `q`, `s`, `frequency`, `energy`, `pf`, using
the verified `P3-3.0.79-verified` CDAB word order (low word at the lower
address). Non-finite values, wrong block lengths and malformed MBAP/PDU
responses are rejected explicitly. Signed per-phase and total `P`/`Q` values
are preserved without inversion, scaling correction, clamping or substitution.
Intrinsic warnings (negative RMS/S, PF outside ±1, non-finite) produce explicit
`DEGRADED` quality; phase-sum/total residuals are always calculated and
preserved without inventing a warning threshold. Raw 16-word evidence per block
is retained in every snapshot.

The controller endpoint is authenticated with the existing owner-only status
bearer token and uses the existing loopback/tunnel deployment boundary:

- `GET /v1/measurements/emonio` (alias `/v1/measurement/emonio`) returns
  `ari_sofar_emonio_measurement_v1` with:
  - `configured`, `enabled`, `state`
    (`DISABLED/STARTING/ONLINE/DEGRADED/STALE/OFFLINE/STOPPED`), `fresh`,
    `stale`, `stale_reason`, `sample_age_s`, `worker_running`;
  - `assigned_device`: id, address/port/unit, firmware provenance, measurement
    point, phase mapping, sign convention;
  - `communication`: transport, read-only flags, poll/timeout/max-age/backoff,
    register map, word order, block bases and field offsets;
  - `acquisition`: cycle counters, timeouts/transport/protocol/Modbus
    exception/decode/internal error counters, connection/reconnect counts,
    consecutive failures, last attempt/success/recovery timestamps and the last
    bounded failure record;
  - `latest_sample`: cycle id, phase measurements, total measurement, derived
    sums/residuals, quality/warnings, identity binding, cycle start/completed
    UTC and monotonic timestamps, per-block request/acquired timestamps,
    monotonic acquisition timestamps and raw 16-word blocks; `null` before the
    first successful cycle.

The Viewer backend exposes the same read-only snapshot through the existing
per-device controller proxy:

- `GET /api/v1/ems-controller/measurements/emonio` (alias
  `/api/v1/ems-controller/measurement/emonio`, optional existing `?device_id=`)
  returns `ems_controller_viewer_v1` with `measurement` containing the
  controller contract, plus `read_only=true` and
  `physical_write_capability=false`. Disabled/offline controllers return the
  existing explicit offline/disabled semantics with `measurement=null`.

A future Emonio Viewer integration should consume this same authenticated
controller/Viewer-API snapshot (or a bounded read-only subscription built on it)
instead of opening a competing direct Modbus/TCP connection. The contract is
versioned by `ari_sofar_emonio_measurement_v1`; raw evidence and provenance
remain available for a downstream viewer to display without re-polling the
device.

## 4. Acquisition worker, failure isolation and stale handling

- The worker runs on one dedicated daemon thread with one socket per controller.
  It performs at most four sequential 16-register FC03 reads per cycle and no
  automatic retry inside a cycle. `timeout_s` bounds connect/socket operations;
  a complete cycle failing at any block is discarded (last sample retained only
  as explicitly aged/stale evidence) and the socket is closed.
- On failure the worker enters `OFFLINE`, records a bounded failure record and
  category, and reconnects after the configured bounded backoff sequence.
  Successful recovery resets consecutive failures, increments reconnect count
  and publishes a new fresh cycle. Repeated failures update counters without
  unbounded event-log growth; controller events record state transitions only.
- No worker or snapshot call holds the controller cycle lock, gateway lock or
  status-publication lock across network I/O. A hung Emonio cannot delay
  inverter acquisition, supervision, status/configuration requests or
  restoration; status reads are served from the in-memory snapshot with no
  network I/O.
- Missing/stale/invalid Emonio data never blocks existing Fixed Passive
  strategies, manual control or `Stop & Restore`. A future strategy that
  explicitly selects Emonio as a feedback source must apply its own fail-closed
  freshness/quality policy; this Stage 1 path does not alter any existing
  strategy or safety gate.
- No measurement is persisted to SQLite or a new database. Only the latest
  bounded in-memory snapshot and transition events are retained; a controller
  restart does not reuse a stale pre-restart sample.

## 5. Single-owner handover procedure

Emonio Modbus/TCP provides no ownership lease. The controller enforces one
assigned device and one local worker, but cross-host exclusivity is an
operational cutover requirement:

1. Select the exact Emonio P3 and record its IP/hostname, firmware/register-map
   applicability, physical measurement point, CT orientation and phase mapping.
   Confirm no other acquisition client (workstation Viewer, Home Assistant,
   cloud poller or script) is configured to poll it.
2. On the current owner (for example the Workstation Emonio Viewer), stop or
   disable **only the assigned device's** polling worker. Note that the Viewer
   merges `remembered-devices.json` into runtime configuration; editing only a
   disabled TOML example is not sufficient. Verify no TCP:502 session to that
   device remains from any host.
3. On the controller host, make a backed-up owner-only `controller.toml` change
   enabling `[measurement.emonio]` with the confirmed identity/endpoint, run
   `ari-sofar-ems-controller --config ... --check`, and perform the separately
   approved controller maintenance/restart. Confirm
   `GET /v1/measurements/emonio` shows `ONLINE`/`DEGRADED`, fresh timestamps,
   expected identity and raw words, while controller status/restoration state is
   unchanged and no Modbus writes occur.
4. Rollback: disable the table (or restore the backed-up config) and restart
   only the controller as approved; confirm no controller Emonio connection
   remains, then restore ownership in the Emonio Viewer if required.
5. Later, if the Emonio Viewer is repointed to consume snapshots from the
   autonomous acquisition owner, remove its direct device polling for the
   assigned meter first and keep a single owner at all times.

## 6. Limitations and intentionally deferred work

- One assigned Emonio per controller; no multi-device aggregation, scanning,
  discovery or commissioning probes (no Telnet/HTTP/SCOPE/CT configuration).
- Latest snapshot only; no measurement-history database, retention policy or
  Viewer frontend panel in Stage 1. Downstream consumers must treat the
  snapshot as read-only and version-check the contract.
- No closed-loop regulation, no external-meter preflight, no automatic action
  from Emonio values and no change to `fixed_passive`, authorization scopes,
  gateway rules, timeout/action `0/0` or restoration behavior.
- Operator-declared firmware/measurement-point/phase-mapping fields are
  provenance, not device-verified facts; sign/phase/CT/boundary validation and
  independent comparison with SOFAR measurements remain required before any
  control use.
- Modbus/TCP ownership is not protocol-enforced; concurrent clients are not
  supported by this design and must be prevented operationally.
- No authentication/encryption on the Emonio device link itself (as with the
  existing read-only Emonio measurement path); the controller API remains
  owner-authenticated and loopback/tunnel-scoped. The device is expected to be
  on the isolated local network; no new public exposure is created.

## 7. Focused verification and remaining operational acceptance

Implemented focused tests (synthetic/in-memory plus isolated loopback fake
Modbus/TCP server; no physical Emonio, service, production config or database):

- `tests/test_ems_emonio_measurement.py`: configuration compatibility/defaults/
  validation/`--check` without network, signed CDAB decoding/raw words/quality,
  protocol request/response validation including exceptions, loopback FC03-only
  acquisition, peer-disconnect reconnection, stale detection, timeout/failure/
  recovery counters and events, degraded quality, failure isolation with
  controller/status API/Viewer proxy, disabled behavior and bounded snapshot/
  event/memory resource checks.
- Directly affected existing focused checks were run for controller/config/
  Viewer-proxy/compatibility/independence/installation behavior.
- **Inherited baseline test issue (not introduced by Stage 1):**
  `tests/test_ems_controller_viewer.py::test_viewer_config_validation_and_frontend_panel_static_contract`
  fails identically on unmodified base revision `b1cb789` because the unchanged
  `src/ari_sofar/web/frontend/js/ems-controller.js` does not contain the literal
  `emergency: true` asserted by that test. Stage 1 does not modify that
  frontend file; the test was deselected only in the focused Viewer-proxy
  rerun and remains an unrelated follow-up.
- **Operational Stage 1 deployment (Omarchy/ARI only, 2027-01-01):** deployed
  and operationally verified with the assigned heat-pump-feeder Emonio P3 on
  Branch B, firmware `3.0.80-release`, register map `P3-3.0.79-verified`,
  released from the Workstation Viewer with no competing Modbus session. Live
  authenticated API returned `ONLINE`/`VALID` fresh cycles with signed
  per-phase/total P/Q, timestamps and 16 raw words per block; controller
  remained `active_regulation` Fixed Passive `3/0/100/400` timeout `0/0` with
  ownership, restoration obligation, authorization/desired/original hashes,
  `write_count_boot=17`, gateway counters `23/23/0` and owner acquisition
  healthy/unchanged; only controller PID changed (`3118849→3247163`), gateway
  and owner PIDs unchanged. Controller steady sample ~41 MB RSS, 3 threads
  (+1 worker), ~2.4% of one core. See the
  [deployment record](deployment-revisions.md#2027-01-01-omarchy-ems-controller-7ca3488-stage-1-emonio-read-only-measurement-deployment)
  for exact revision/backup/verification and rollback.

**Remaining beyond Stage 1 operational verification:** long-duration soak and
network/DNS/clock observation, independent electrical validation of heat-pump
feeder phase mapping/CT orientation/P-Q sign/scale and SOFAR timing/boundary
offsets, Viewer UI integration, eventual Emonio Viewer consumption of this
owner's snapshot, Toshi/Labor enablement only under separate approval, and
Stage 2 read-only validation/Stage 3 shadow strategy/Stage 4 supervised
closed-loop regulation (all unimplemented and unauthorized).

## 8. Operational commissioning and rollback checklist for omaMac

This checklist was executed for the Omarchy/ARI Stage 1 deployment on
2027-01-01 under explicit approval; see the
[deployment record](deployment-revisions.md#2027-01-01-omarchy-ems-controller-7ca3488-stage-1-emonio-read-only-measurement-deployment).
For any repeat or further assignment it still requires explicit operator
maintenance approval and confirmed single-owner handover.

### Information required to assign the physical Emonio

- Exact device identity and stable network endpoint (`address`, `port`,
  `unit_id`), preferably DHCP-reserved; confirm the address is reachable from
  omaMac without opening a competing Modbus session beforehand.
- Confirmed firmware version and register-map applicability
  (`P3-3.0.79-verified`; verify any newer reported firmware such as
  `3.0.80-release` against it).
- Physical measurement point/boundary, CT model/rating/orientation, phase
  conductor mapping/phase sequence, voltage reference, and P/Q sign convention
  observed under known import/export/charge/discharge conditions. Record other
  loads inside the boundary (for example any Omarchy adapter load).
- Desired `id`, `firmware_version`, `measurement_point`, `phase_mapping`,
  `poll_interval_s`, `timeout_s`, `max_age_s` and `reconnect_backoff_s`, plus
  expected steady-state comparisons with SOFAR measurements and clock/timezone
  alignment.
- Current acquisition owner (for example Workstation Emonio Viewer), exact
  cutover/rollback window, confirmation that no other client polls the device,
  and the on-site operator authorizing the controller config change/restart.

### Commissioning steps

1. Verify current ARI controller health and restoration state read-only
   (`/v1/control`, `/v1/status`); record `active_profile`, `write_count_boot`,
   original snapshot identity and gateway counters. Do not proceed with
   unresolved writes/faults.
2. Confirm sole-owner cutover from the Workstation Emonio Viewer (stop/disable
   only the assigned device and its remembered-registry entry or stop that
   Viewer); verify no TCP:502 session to the assigned device from any host.
3. Back up the owner-only controller configuration outside Git. Edit only
   `/home/rene/.config/ari-sofar-ems-controller/controller.toml` (or the
   approved deployed config path): set `[measurement.emonio] enabled = true`
   and the confirmed identity/endpoint/freshness/provenance values. Keep
   `profile = "fixed_passive"`, `[desired]`, execution authorization and all
   other controller settings unchanged.
4. Run the controller configuration check with its deployed executable:
   `ari-sofar-ems-controller --config <controller.toml> --check` (or the
   preserved snapshot/venv equivalent). Confirm valid output with measurement
   enabled and no state creation/network connection.
5. Perform the separately approved restart of **only**
   `ari-sofar-ems-controller.service` on omaMac; do not restart the gateway,
   local-acquisition owner, Viewer or tunnel services.
6. Verify the authenticated controller status and measurement snapshot as
   described below; verify `fixed_passive` status/restoration/ownership fields
   are unchanged and no inverter write occurred. Confirm no controller error
   loops in the controller event journal and only expected read-only traffic.

### Live verification through the authenticated controller API

On omaMac, using the owner-only status token (no token in command-line
arguments), read the snapshot from the loopback controller API:

```bash
python3 - <<'PY'
import json, urllib.request
token = open(
    "/home/rene/.config/ari-sofar-ems-controller/api.token",
    encoding="utf-8").read().strip()
req = urllib.request.Request(
    "http://127.0.0.1:18090/v1/measurements/emonio",
    headers={"Authorization": f"Bearer {token}"})
with urllib.request.urlopen(req, timeout=5) as response:
    data = json.load(response)
print(json.dumps({k: data.get(k) for k in (
    "contract", "service_version", "state", "fresh", "stale",
    "stale_reason", "sample_age_s", "worker_running")}, indent=2))
sample = data.get("latest_sample") or {}
print("identity:", sample.get("identity"))
print("quality/warnings:", sample.get("quality"), sample.get("warnings"))
for name in ("A", "B", "C"):
    block = (sample.get("phases") or {}).get(name, {})
    print(name, {k: block.get(k) for k in (
        "vrms", "irms", "p", "q", "s", "frequency", "energy", "pf")},
        "raw_words:", len(block.get("raw_words") or []))
total = sample.get("total") or {}
print("TOTAL", {k: total.get(k) for k in (
    "vrms", "irms", "p", "q", "s", "frequency", "energy", "pf")},
    "raw_words:", len(total.get("raw_words") or []))
PY
```

From the Workstation, the same request is available through the existing
`ari-sofar-controller-tunnel.service` loopback `127.0.0.1:18090`, or through
the Viewer proxy `GET /api/v1/ems-controller/measurements/emonio?device_id=inverter_home`.
Check:
- contract `ari_sofar_emonio_measurement_v1`, `state=ONLINE/DEGRADED`,
  `fresh=true`, recent timestamps and expected `stale_reason=null`;
- assigned identity/provenance and `P3-3.0.79-verified` CDAB map;
- signed phase/total P/Q values match expected direction; each block has 16
  raw words and explicit quality/warnings;
- after temporarily waiting past `max_age_s` or during an approved bounded
  communication-loss test, `fresh=false`, `stale=true` and explicit reason are
  reported without fabricated values;
- controller `/v1/control` remains healthy/unchanged and no controller/command
  write occurred.

### Rollback

1. Restore the backed-up controller configuration or set
   `[measurement.emonio] enabled = false`; run `--check`.
2. Restart only `ari-sofar-ems-controller.service` under the approved
   maintenance procedure.
3. Confirm `/v1/measurements/emonio` reports `DISABLED`/not fresh and no
   Modbus:502 connection exists from omaMac to the Emonio.
4. Confirm ARI Fixed Passive status/restoration/ownership and Labor status are
   unchanged. If a controller code regression remains, use the previously
   preserved controller snapshot/unit rollback documented in
   [deployment revisions](deployment-revisions.md); never perform an automatic
   inverter restore or physical write as part of this measurement rollback.
5. Restore the Workstation Emonio Viewer as sole owner for the assigned device
   if it had been disabled, and verify no concurrent session exists.
