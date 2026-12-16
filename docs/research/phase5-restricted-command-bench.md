# Phase 5 restricted Modbus command transport and isolated bench

Status: 2026-12-16. Branch `research/external-energy-management`. Application
version remains `0.9.2.1`; production schema remains v9. **No physical Modbus
write, Passive Mode activation, production gateway write endpoint/credential,
production serial write test, service restart or database migration was
performed.** Production `ari-sofar-gateway` remains read-only and unchanged.

This document is the contract and acceptance report for the restricted command
transport and virtual-serial bench. It is a bench/development capability only;
it is not a production deployment and is not proof of SOFAR firmware or
physical inverter behaviour.

## 1. Scope and safety boundary

* New package `src/ari_sofar/command/` is separate from `src/ari_sofar/control/`
  (which remains transport-free) and from `src/ari_sofar/gateway/` (production
  read-only server, unchanged).
* `transport/modbus_rtu.py` gains FC16/FC06 framing/parsing and guarded write
  methods. Writes are disabled by default and require an explicit exact
  `(address, quantity)` allowlist; FC06 additionally requires explicit
  `allow_fc06=true`. FC03 read behaviour and default production construction
  are unchanged.
* A separate loopback-only HTTP command gateway (`ari-rtu-command-gateway/1`,
  `ari-sofar-command-gateway`) uses its own owner-only command token file,
  server-side short-lived grants, session lifecycle and active exclusive
  `bench_control` ownership. It is not imported or registered by the production
  read-only gateway.
* The bench serial endpoint must resolve to a character device under
  `/dev/pts/N`; real UART, `/dev/serial/by-id`, `/dev/ttyUSB*`, `/dev/ttyACM*`,
  `/dev/ttyS*` and any excluded production path fail closed before opening.
  The gateway configuration requires `environment = "virtual_serial_bench"` and
  `bench_only = true`, rejects production device identities
  (`inverter_home`, `inverter_lab`), and binds loopback only.
* Bench sessions reuse the existing readiness evaluator, command preparation,
  state machine, watchdog, write rate limiter, restoration plan/snapshot model
  and hash-chained audit store. Every write and readback executes through
  `client -> HTTP command gateway -> ModbusRtuTransport -> PTY -> Modbus RTU
  slave emulator`; the session never mutates the simulated register bank
  directly.
* Every record carries `execution_classification = "virtual_serial_bench"` and
  `physical_transmission = false`; the audit store accepts only
  `unit_simulation`, `virtual_serial_bench` and `isolated_hardware_bench`
  classifications and rejects `physical_inverter` or any `physical_transmission:
  true` payload.

## 2. Protocol evidence and limitations

| Source | Revision inspected (2026-12-16) | Supports | Limits |
|---|---|---|---|
| SOFAR G3 V1.22 manufacturer workbook / 2021 PDF | Already cited in [passive-mode-registers](passive-mode-registers.md) | Register addresses, widths, signed I32 encoding, timeout/action grouping `0x1184/2`, single mode `0x1110/1`, Passive block `0x1187/6` and battery bounds block `0x1189/4` | Write function code is not explicitly stated; manufacturer sequence/refresh semantics and physical effects unverified |
| `evcc-io/evcc` `templates/definition/meter/sofarsolar-g3.yaml` | repository commit `29f0b5203eb71ef14bbd3a2664a0b030126a5b00` (path latest touch) | Third-party use of `writemultiple` for `0x1110` and `0x1187`, ordering/sequence corroboration | Third-party implementation; not manufacturer validation |
| `wills106/homeassistant-solax-modbus` `plugin_sofar.py` | repository commit `d160c9687bf636d81002227e08783bd494be27ce` (path latest touch) | Third-party multi-register write usage and 6-word passive block encoding; documented EEPROM/endurance and LSE-3 response caveats | Third-party implementation/FAQ; not manufacturer validation |

The 6-word passive block is treated as one atomic write, the battery bounds
block as one 4-word write, timeout/action as one 2-word write, and mode as one
single-register write (FC16 default; FC06 optional only for isolated bench
tests). Frame correctness, slave response acknowledgement, readback and
manufacturer compatibility are deliberately kept distinct. A passing bench
test does **not** prove SOFAR physical inverter behaviour or commissioning.

## 3. Exact restricted command policy

| Group | Address/width | Command type(s) | Encoding |
|---|---:|---|---|
| `combined_passive_target` | `0x1187/6` | `prepare_combined_passive_target` | `Gdes`, `Blo`, `Bup` high-word-first signed I32 W; requires `Blo <= Bup` |
| `battery_bounds` | `0x1189/4` | `prepare_combined_battery_bounds` | `Blo`, `Bup` high-word-first signed I32 W; requires `Blo <= Bup` |
| `timeout_fallback` | `0x1184/2` | `prepare_watchdog_configuration`, `prepare_fallback_configuration` | timeout seconds U16 + fallback action 0/1 |
| `energy_storage_mode` | `0x1110/1` | `prepare_operating_mode_transition` | U16 only 0 self-use or 3 Passive |

Rejected before transmission: arbitrary addresses, partial widths, read plans,
production identities/firmware, wrong slave/broadcast address, unsupported
mode values, malformed/sign-mismatched encoded words, FC06 unless explicitly
enabled for the mode register, unreviewed readback targets, and any command
outside a grant's device/slave/function/register/value/expiry/budget/rate
limits. Conservative write policy defaults are unchanged: change-only/duplicate
suppression, minimum 5 s interval per target, maximum 6 commands/minute,
maximum 50 commands/session and 10 W change threshold; high-frequency writes
remain forbidden while EEPROM/volatile endurance is unresolved.

## 4. Gateway, client and failure semantics

* Each command request requires the separate command Bearer token, permitted
  loopback client address, matching protocol version, bounded printable
  `request_id` and unique session `nonce`. Grants are server-side, short-lived,
  revocable, device/slave-specific and command/rate/value budgeted.
* Active sessions hold exclusive `bench_control` ownership; a conflicting
  session, an external command-mode lease or active monitoring ownership fails
  closed without transmitting. Session stop, expiry and revocation release the
  lease and audit the transition.
* Duplicate `request_id` with identical payload returns the cached envelope
  without re-transmission; same `request_id` with a different payload conflicts;
  reused session nonce is rejected.
* Serial channel transactions are serialized, preserve the 20 ms minimum host
  gap, bounded timeouts and no automatic retries. Timeout, dropped response,
  corrupted/echo-mismatched/truncated/oversized response, cancellation or
  connection loss during a write produce `outcome_unknown: true` and quarantine
  the channel for a conservative recovery window. A valid Modbus exception is
  a complete response (not applied, not treated as unknown-outcome timeout).
* The client never retries; network failure or gateway timeout after a write
  request may have been sent is reported as outcome unknown. A readback failure
  or mismatch stops the session without blind retry.
* `SimulatedWatchdog` and the documented timeout/fallback group are integrated.
  The PTY emulator's optional timeout/fallback behaviour is labelled synthetic
  and physically unverified. Restoration is planned from an original snapshot
  read through the gateway and executes the reviewed timeout, setpoint and mode
  writes back through the gateway/PTY, verifying each readback.

## 5. Bench configuration and operation

Sanitized example (copy outside Git; use an isolated PTY endpoint and a new
owner-only command token file, never the production read token):

```toml
[server]
bind_address = "127.0.0.1"
port = 18081
protocol = "ari-rtu-command-gateway/1"
command_token_file = "/path/to/private/bench-command.token"
allowed_clients = ["127.0.0.1/32", "::1/128"]

[bench]
environment = "virtual_serial_bench"
bench_only = true
device_id = "bench_inverter"
firmware = "BENCH-V120005"
slave_id = 1
serial_path = "/dev/pts/N"        # live isolated PTY slave only
serial_timeout_s = 0.5
serial_min_gap_ms = 20.0
# Optional extra explicit exclusion list for known production serial paths:
# production_serial_paths = ["/dev/serial/by-id/usb-..."]
allow_fc06 = false

[[grants]]
grant_id = "bench-grant-1"
device_id = "bench_inverter"
slave_id = 1
session_id = "bench-session-1"
function_codes = [16]
register_ranges = [[0x1110, 1], [0x1184, 2], [0x1187, 6], [0x1189, 4]]
issued_at = "2026-12-16T00:00:00+00:00"
expires_at = "2026-12-16T00:15:00+00:00"
max_commands = 50
max_rate_per_minute = 6
operator = "bench-op"
experiment_id = "bench-exp"

[grants.value_ranges]
gdes_w = [-500, 500]
blo_w = [-500, 500]
bup_w = [-500, 500]
timeout_s = [0, 65535]
timeout_action = [0, 1]
energy_storage_mode = [0, 3]
```

Validate configuration/isolation without binding a socket:
`ari-sofar-command-gateway --config <file> --check`.

## 6. Acceptance evidence (synthetic PTY bench)

All evidence below was collected on 2026-12-16 using a Linux PTY
(`/dev/pts/N`) and synthetic Modbus RTU slave on this host; no physical serial
port or inverter was touched.

Completed end-to-end bench session (`BENCH_COMPLETED_RESTORED`, state
`AUTONOMOUS`, audit chain valid, bank restored to original `mode 0 / timeout 0 /
setpoints 0/0/0`):

| Step | Group | Request hex | Response hex | Host-observed gap ms | Serial latency ms |
|---|---|---|---:|---:|---:|
| Activation | `0x1184/2` timeout 300, action 0 | `01 10 11 84 00 02 04 01 2C 00 00 FA 59` | `01 10 11 84 00 02 04 DD` | 20.083 | 14.794 |
| Activation | `0x1187/6` Gdes 0 / Blo 100 / Bup 100 | `01 10 11 87 00 06 0C 00 00 00 00 00 00 00 64 00 00 00 64 05 33` | `01 10 11 87 00 06 F5 1E` | 20.077 | 16.581 |
| Activation | `0x1110/1` Passive mode 3 | `01 10 11 10 00 01 02 00 03 E5 C0` | `01 10 11 10 00 01 05 30` | 20.102 | 14.179 |
| Restoration | `0x1184/2` timeout 0, action 0 | `01 10 11 84 00 02 04 00 00 00 00 3A 6C` | `01 10 11 84 00 02 04 DD` | 22.785 | 22.330 |
| Restoration | `0x1187/6` Gdes/Blo/Bup 0/0/0 | `01 10 11 87 00 06 0C 00 00 00 00 00 00 00 00 00 00 00 00 75 10` | `01 10 11 87 00 06 F5 1E` | 20.103 | 14.459 |
| Restoration | `0x1110/1` self-use 0 | `01 10 11 10 00 01 02 00 00 A5 C1` | `01 10 11 10 00 01 05 30` | 20.102 | 13.823 |

That session made 16 PTY requests (10 FC03 readback/snapshot reads, 6 FC16
writes); serial latency min/median/max = 13.823 / 14.627 / 22.330 ms; observed
host gaps 20.077–22.785 ms. Every write and readback was audited with raw
request/response hex, timing, `execution_classification =
virtual_serial_bench` and `physical_transmission = false`.

Automated coverage in `tests/test_command_phase5.py` (18 tests) plus existing
control/modbus/remote/gateway regressions verifies: FC16/FC06 framing and
validation; disabled-by-default/allowlisted transport writes; exact policy and
production identity rejection; fail-closed PTY isolation and config loading;
production gateway only registering `READ_ENDPOINT`/`STATUS_ENDPOINT` and
rejecting write-shaped requests with read-only serial activity; separate
credential authentication, grants, expiry/revocation, ownership conflicts,
replay/duplicate suppression, budgets/rates; end-to-end PTY session,
combined battery bounds and optional bench FC06; unknown-outcome faults with no
retry/quarantine/recovery, Modbus exception continuity, delayed-response
timeout, readback mismatch/failure; watchdog timeout, restoration failure and
emulated-watchdog labelling; audit classification/separation and preserved
unit simulation.

Regression summary on the final tree: `tests/test_command_phase5.py`
18 passed; existing control/transport/gateway targeted suites passed
(`test_control_phase4.py`, `test_control_phase41.py`, `test_modbus_rtu.py`,
`test_remote_rtu.py`, `test_remote_rtu_e2e.py`); full-suite collection was
834 tests. The single full-suite command reached 807 tests (including 6
expected skips) with no failures before the environment's 600 s command
timeout; the remaining final `test_web.py` / `test_workspace_browser.py`
tests passed separately (32 passed), covering the last 27 unique tests.

## 7. Explicitly unverified / out of scope

* No physical inverter (ARI or Labor), production gateway, gateway credential,
  service or database was written, modified or restarted.
* No manufacturer confirmation of FC16/FC06 support, Passive activation order,
  refresh requirement, write endurance or timeout/fallback physical semantics.
* No claim that bench frame acceptance or readback equals physical inverter
  power response or safe autonomous behaviour.
* SOLARMAN write support was not implemented; Labor remains the autonomous
  reference; production gateway cannot accept writes.
