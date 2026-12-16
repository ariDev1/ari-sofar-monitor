# Native Modbus RTU transport

Authoritative operating reference for the read-only native Modbus RTU transport
(v0.9.2.1 candidate, application version still 0.9.2, database schema v9).

This is a focused transport integration, not a separate acquisition pipeline.
It implements the existing `RegisterTransport` contract:

- `read_holding_registers(register_addr, quantity)`
- `disconnect()`

The transport is registered as `modbus_rtu` through the single transport factory.
Decoding, electrical formulas, signs, units, qualification, PCC reconstruction,
energy integration, raw-before-decode persistence, scheduling, retention,
backup/restore, APIs, exports and the browser interface are unchanged.

## Hardware prerequisites

- SOFAR HYD 10KTL-3PH installation with COM pins 1 and 3 wired to an RS485
  adapter (verified ARI installation reference only).
- FTDI FT232R USB/RS485 adapter, verified VID `0403`, PID `6001`, adapter
  serial `BH001F3R`.
- Persistent serial device path (for example
  `/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_<adapter-id>-if00-port0`).
  The adapter's serial and any private installation path must stay in local
  ignored configuration, never in tracked examples.
- Single bus master: the inverter's communication port is point-to-point in this
  release. Do not run another bus master or a second acquisition workstation
  against the same inverter.

## Verified SOFAR parameters

| Parameter | Verified value |
|---|---|
| Baud rate | 9600 |
| Data bits | 8 |
| Parity | None (`N`) |
| Stop bits | 1 |
| Flow control | None (hardware, software and DSR/DTR disabled) |
| Slave address | 1 (`1..247`; broadcast `0` rejected) |
| Function code | `03` only (read holding registers) |
| Minimum inter-request gap | 20 ms (experimental SOFAR requirement) |
| Response timeout | 1 second after bounded request transmission |
| Automatic retries | Disabled |
| Nominal acquisition interval | 1 second |
| Serial ownership | Exclusive |

The 20 ms minimum gap is an experimentally established operational requirement
for this SOFAR implementation. The earlier 5 ms gap produced intermittent
zero-response timeouts. The transport never reduces the configured gap to the
theoretical Modbus RTU minimum; it enforces the greater of the configured gap
and the required 3.5-character RTU frame separation for the configured framing
and baud rate.

## Commissioning evidence summary

Hardware commissioning was completed before this offline implementation and was
not repeated during development:

- Phase 3B acceptance: 900/900 complete cycles, 3,767/3,767 successful requests,
  zero timeouts, CRC errors, protocol exceptions, invalid responses, overruns
  and automatic retries. A 600-cycle endurance run measured median cycle
  354.147 ms, p95 413.673 ms, maximum 451.369 ms and approximately 21.35% bus
  utilization.
- Phase 4 transport comparison: SOLARMAN and RTU both completed 60/60 cycles and
  identified the same inverter and capability-mask words. Median cycle was
  368.401 ms (SOLARMAN) vs 353.114 ms (RTU); p95 was 764.708 ms vs 421.483 ms;
  maximum was 1188.63 ms vs 478.861 ms; overruns were 1 vs 0. Matching raw
  register words decoded identically through the shared catalogue and decoder.
  Dynamic electrical values were acquired non-simultaneously and are not claimed
  to be identical at one instant.
- Simulated serial timing in automated tests is not equivalent to measured
  physical acquisition performance. Physical acceptance remains separate and
  requires explicit authorization on the Omarchy laptop.

## Optional dependency installation

pyserial 3.5 is an **optional** RTU extra; it is not a mandatory runtime
dependency and SOLARMAN-only installations continue without pyserial. Importing
the application does not import pyserial until a `modbus_rtu` session opens.
(The upstream SOLARMAN library may itself install pyserial transitively via
uModbus depending on its package metadata; the base package and SOLARMAN
application paths do not require it, and removing pyserial still leaves
SOLARMAN imports/validation functional.)

```bash
# SOLARMAN-only installation (no pyserial required)
python -m pip install -e '.[solarman]'

# SOLARMAN + native Modbus RTU
python -m pip install -e '.[solarman,rtu]'

# RTU without SOLARMAN
python -m pip install -e '.[rtu]'

# Tests / browser tests
python -m pip install -e '.[test,solarman,rtu]'
python -m pip install -e '.[browser]'
```

From an installed wheel use the same extra name, for example
`pip install 'ari-sofar-monitor[rtu]'`. Selecting `modbus_rtu` without pyserial
fails with an actionable `missing_dependency` error naming the installation
command; dependencies are never installed automatically at runtime.

## Configuration reference

Flexible configuration supports multiple communication interfaces per physical
inverter using `[[devices.interfaces]]` and an explicit `active_interface`.
Legacy flat single-transport configuration remains valid and is synthesized as
one `legacy` interface. Active interface selection currently requires a
controlled service restart; no automatic failover or runtime switch control is
implemented. See [remote RS485 gateway and flexible interfaces](remote-rs485-gateway.md) for the full interface model, `remote_rtu` transport, gateway protocol and mixed examples.

Native RTU fields (flat legacy example; nested interface fields follow the same names):

```toml
[[devices]]
id = "inverter_rtu"
name = "Local RTU installation"
transport = "modbus_rtu"
address = "/dev/serial/by-id/usb-FTDI_...-if00-port0"  # local private path
slave_id = 1
serial_baud = 9600
serial_bytesize = 8
serial_parity = "N"
serial_stopbits = 1
serial_timeout_s = 1.0
serial_min_gap_ms = 20.0
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"
```

Validation rules (static validation never opens the serial device, and a
disabled RTU device requires no adapter access):

- `address` is an absolute serial device path; network addresses, URLs and
  `SET_LOCALLY` are rejected and never reinterpreted as serial paths.
- `slave_id` is an integer `1..247`; broadcast `0` is rejected.
- `serial_baud` is an integer `300..4000000` (verified default 9600).
- `serial_bytesize` is one of `5, 6, 7, 8`.
- `serial_parity` is one of `N, E, O, M, S`.
- `serial_stopbits` is one of `1, 1.5, 2`.
- `serial_timeout_s` is a positive finite number.
- `serial_min_gap_ms` is finite and at least `20.0` for the SOFAR profile.
- Optional `serial_xonxoff`, `serial_rtscts`, `serial_dsrdtr` default `false`;
  enabling flow control is rejected for this verified profile.
- SOLARMAN-only fields are not reused by RTU: a non-zero `logger_serial` or a
  non-default `port` (`8899`) is rejected with a clear diagnostic. RTU metadata
  and UI display serial parameters and omit meaningless TCP port/logger serial
  values.
- `modbus_tcp` and other unsupported transport identifiers remain explicit
  errors.

Mixed configuration example (target ARI RTU + Labor SOLARMAN):

```toml
[[devices]]
id = "inverter_ari"
name = "ARI installation"
transport = "modbus_rtu"
address = "/dev/serial/by-id/<local-persistent-adapter>"
slave_id = 1
serial_baud = 9600
serial_bytesize = 8
serial_parity = "N"
serial_stopbits = 1
serial_timeout_s = 1.0
serial_min_gap_ms = 20.0
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"

[[devices]]
id = "inverter_labor"
name = "Labor installation"
transport = "solarman_v5"
address = "<local-reachable-logger-address>"
logger_serial = 0
port = 8899
slave_id = 1
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"
```

Existing SOLARMAN configuration remains valid without modification. Each
configured device has an independent worker and independent Pause/Resume state.
Duplicate enabled configurations for the same canonical serial device are
rejected.

## Frame and CRC implementation

FC03 requests only:

- 1 byte slave address, 1 byte function `0x03`, 2-byte big-endian register
  address, 2-byte big-endian register quantity (`1..125`), 2-byte CRC low byte
  first. Address plus quantity must stay within the 16-bit register space.
- CRC-16 Modbus: initial `0xFFFF`, polynomial `0xA001`, wire order low byte
  first.
- Verified regression frame: request
  `01 03 04 04 00 01 C4 FB` → response `01 03 02 00 02 39 85` → `[0x0002]`.

Responses validate slave address, function code (`0x03` or FC03 exception
`0x83`), exact byte count (`2 × quantity`), exact frame length, CRC and exception
structure/code. Normal responses preserve original unsigned 16-bit words
unchanged (no sign rewriting, zero substitution or repair). Malformed,
incomplete, unexpected, trailing or unknown-function frames raise typed errors
that retain available raw response bytes (`raw_bytes`/`raw_hex`, also recorded
in persisted block error detail). Valid Modbus exception responses raise
`modbus_exception` with the exception code. No arbitrary function interface,
writes, broadcasts or register scans exist.

## Timing requirements

The transport enforces spacing at the shared serial-channel boundary, so callers
cannot bypass it. This covers essential blocks, optional state requests,
capability-mask requests, DC-bus requests, metadata, extended diagnostics, CLI
diagnostic sessions and consecutive acquisition cycles.

- Monotonic timing (`time.monotonic`) is used for every deadline and gap.
- Minimum gap is measured from host-observed response completion (or failed
  transaction completion) to the start of the next request.
- Effective gap is `max(serial_min_gap_ms, 3.5 × character time)` for the
  configured serial framing and baud rate.
- Requests on one transport are non-overlapping and there are no automatic
  retries or catch-up bursts.
- Diagnostics record configured gap, effective/required gap, observed
  host-timing gaps and last response latency. These are **host-observed timing**
  values, not measured electrical wire timing or inverter internal latency.

## Ownership rules

One authoritative serial-channel owner per canonical serial device:

- Service/CLI ownership integrates with `ServiceOwnership` and per-request
  channel serialization using a canonical path (`realpath` of persistent by-id
  aliases), so aliases of the same adapter share a lock identity and duplicate
  enabled configurations are rejected.
- The RTU transport session holds an in-process non-reentrant lock plus a
  cross-process POSIX `flock` lock keyed by the canonical serial path for the
  session lifetime, failing closed with `ownership_conflict`.
- The serial handle is opened with pyserial `exclusive=True`, which in pyserial
  3.5 acquires an advisory `flock` on the serial device descriptor. It does
  **not** itself invoke the kernel `TIOCEXCL` ioctl. The transport additionally
  applies explicit Linux `TIOCEXCL` best-effort (`diagnostics.tioclex_applied`)
  in addition to the canonical-path cross-process lock file. These mechanisms
  are distinct and complementary; none provides universal protection against
  privileged, non-cooperating processes or another physical bus master.
- Ownership is released only during idempotent `disconnect()`, after the serial
  handle has been closed best-effort within a bounded shutdown window; failed
  construction or cancellation releases ownership. Conflicting enabled devices
  are rejected; multidrop RTU scheduling is out of scope.
- Local locks cannot establish ownership across workstations. Hardware
  single-master discipline is required operationally.

## Timeout and late-response recovery

- A request is written and flushed with bounded wall-clock limits; a stalled
  write/flush is aborted by closing the handle and reported as `timeout`.
- The response deadline is `serial_timeout_s` after bounded request transmission.
  Receive reads are deadline-bounded and abort on cancellation.
- Receive handles fragmented frames, no response, partial/truncated response,
  wrong slave/function/byte count, CRC failure, valid exceptions, unexpected
  trailing bytes and multiple unexpected frames.
- Unexplained bytes are never silently flushed: pending bytes before a request
  are preserved in the error and cause the transaction to fail closed without
  transmitting.
- Modbus RTU has no transaction identifier, so a delayed response can match a
  later request's slave/function/byte count. On timeout, ambiguous partial,
  CRC/protocol/invalid response, write/connection/cancellation failure the
  session is quarantined: the serial handle is closed, subsequent reads on that
  transport raise `connection_lost` without transmitting, and ownership remains
  held until the worker calls `disconnect()` and reconnects through the normal
  worker backoff.
- A conservative recovery window (`max(effective gap, 100 ms)`) is enforced
  before a new session transaction. The commissioning bounded 100 ms late-byte
  observation window is diagnostic evidence only, not proof that no later
  response can arrive. Closing/reopening a port alone also does not guarantee an
  inverter cannot emit a delayed frame. Before a new request, any already
  buffered bytes are detected and rejected as unsolicited/late evidence.
  A response that arrives only after a new request has been transmitted cannot
  be disambiguated without a protocol transaction identifier; this remains a
  documented Modbus RTU limitation.
- No automatic request retries are performed and failed transactions are
  recorded explicitly.

## Reconnection behaviour

- Open failures distinguish missing dependency, permission error, ownership
  conflict, device unavailable and generic connection errors without turning
  every exception into a connection failure.
- Disappearance mid-session (`EIO`/`ENODEV`/pyserial readiness/disconnect
  errors) maps to `connection_lost`; the worker releases the transport, backs off
  and creates a new transport through the registry.
- Creating a new transport re-resolves the configured persistent by-id path, so
  the adapter may reappear at a different `/dev/ttyUSBn` without configuration
  changes.
- New sessions invalidate scheduler and metadata/diagnostics cached capability
  masks before gated requests; masks are never reused across unrelated device or
  transport sessions.
- Pause closes the active transport; Resume reconnects. Shutdown closes serial
  handles and releases channel/service ownership. Disconnect is idempotent.
  One device's failure never stops another device's worker.

## Error taxonomy

Existing transport categories are preserved and extended explicitly:

| Condition | Error category |
|---|---|
| Invalid RTU configuration field | `configuration_error` |
| Missing optional pyserial dependency | `missing_dependency` |
| Serial permission denied | `permission_error` |
| Ownership/channel conflict | `ownership_conflict` |
| Adapter/device path unavailable | `device_unavailable` |
| Generic connection/open error | `connection_error` |
| Established serial connection lost | `connection_lost` |
| Response timeout / bounded write timeout | `timeout` |
| CRC, wrong slave/function, unsolicited/late frame | `protocol_error` |
| Wrong byte count, partial/truncated/trailing frame | `invalid_response` |
| Valid FC03 Modbus exception | `modbus_exception` |
| Cancellation during serial operation | `cancelled` |
| Unknown/unexpected exception | preserved as raised, not silently relabelled |

Underlying exception type/message (and raw frame bytes when available) are
preserved in error detail and diagnostics.

## Historical provenance assessment

Database schema v9 does **not** contain a per-sample transport column in
`cycles`, `blocks`, `measurements` or auxiliary tables. Device configuration's
current transport is shown in the API/UI with an explicit
`current_configuration_only` scope and is never used to relabel stored history.
Changing a configured device from `solarman_v5` to `modbus_rtu` preserves all
historical SOLARMAN evidence unchanged.

No schema change (and no schema v10) is introduced by this release. If
separate owner review later requires persisted per-sample transport provenance,
the recommended additive approach is a new versioned migration adding nullable
`transport`/`transport_session` columns to raw `blocks` and
`auxiliary_blocks` (plus indexes if needed), populated only for new cycles while
older rows remain explicit `legacy_unknown`; raw words, decoded rows and
existing provenance links stay untouched.

## Known limitations

- Point-to-point single-master operation only; no multidrop scheduling.
- No transaction identifier in Modbus RTU; a late frame arriving after a new
  request has been sent cannot be absolutely disambiguated (mitigated by
  quarantine, preflight pending-byte rejection and conservative recovery).
- Local ownership locks do not coordinate distinct workstations or privileged
  non-cooperating processes; hardware single-master discipline is required.
- pyserial `exclusive=True` (`flock` on the serial fd), explicit Linux
  `TIOCEXCL` best-effort, and canonical-path lock files are cooperative
  platform mechanisms, not universal guarantees.
- Simulated serial timing is not physical performance evidence.
- Remote access is provided only through the dedicated authenticated
  `remote_rtu` gateway protocol documented in
  [remote-rs485-gateway.md](remote-rs485-gateway.md). USBIP, ser2net/raw serial
  forwarding, generic Modbus TCP gateways, distributed SQLite writes and
  database synchronization are not implemented.

## Deployment prerequisites

Recommended architecture where the adapter is on a remote host:

- One ARI SOFAR Monitor acquisition service on the main workstation (viewer,
  scheduler, decoder, calculations, SQLite schema v9, history, exports,
  backup/recovery).
- A dedicated lightweight `ari-sofar-gateway` service on the remote RS485 host
  providing only serial ownership, native RTU communication, timing/CRC/frame
  validation, authorized FC03 allowlist and authenticated network forwarding.
- Configure the inverter's active interface as `remote_rtu`; keep local
  `modbus_rtu` when the adapter is attached directly to the acquisition host,
  and existing `solarman_v5` for logger-only installations or inactive
  alternatives. One local SQLite database remains on the main workstation with
  local or authenticated private access only.
- Install `.[gateway]` on the gateway host and `.[solarman,rtu]` on the main
  host as needed. Keep private paths/config/credentials out of Git and ensure
  sole acquisition ownership. Never expose the gateway or serial/logger ports to
  the public Internet.

Alternatives requiring separate operational authorization:

- Physically relocate the adapter to the main acquisition host and use local
  `modbus_rtu`.
- Use authenticated SSH tunnelling to a loopback-bound gateway (supported) or
  private-LAN HTTPS with certificate verification and restricted clients.

Database relocation, backup, production migration, ownership transfer,
physical acceptance and deployment are separate authorization steps. During
development no physical inverter/serial/RS485/SOLARMAN request or production
database/config/service operation was performed.
