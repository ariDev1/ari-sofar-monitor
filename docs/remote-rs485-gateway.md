# Remote RS485 Gateway and Flexible Communication Interfaces

> **Phase 2E reconciliation note:** The default `ari-sofar-gateway` read protocol
> and all acquisition/research paths remain FC03 read-only. The optional
> separately configured `[command]` mode and standalone
> `ari-sofar-command-gateway` described near the end of this document add only
> exact owner-authorized, device-bound FC16/FC06 rules for the independently
> authorized physical-control workflow. They are never selected by direct
> acquisition, diagnostics, CHINT capture or EMS research.

Authoritative reference for v0.11.0: native `modbus_rtu`,
existing `solarman_v5`, and the authenticated `remote_rtu` transport.

Application version is 0.11.0; database schema remains **v9**. No schema
v10 or runtime interface-switching control is implemented in this release.

## Supported transports

| Transport | Where serial/logger hardware is attached | Read-only mechanism |
|---|---|---|
| `solarman_v5` | Network SOLARMAN logger | Existing pysolarmanv5 adapter |
| `modbus_rtu` | Local host running ARI SOFAR Monitor | Native FC03 serial adapter (pyserial) |
| `remote_rtu` | Another host running the dedicated ARI gateway | Versioned JSON HTTPS or SSH-tunnelled HTTP client |

`modbus_tcp` and generic Modbus TCP/raw-RTU-over-TCP gateways remain
unsupported transport identifiers. `remote_rtu` uses the dedicated ARI gateway
protocol, not Modbus TCP.

## Physical inverter and communication interface model

One physical `Device` keeps stable identity (`id`, name, model, expected
inverter serial, catalogue, acquisition preferences, historical DB identity).
It may own multiple `CommunicationInterface` entries configured with
`[[devices.interfaces]]`. Changing the selected interface does not create a new
device/history, change register definitions/formulas/signs/units, or relabel
historical rows.

Each interface has: stable `id`, human-readable `name`, `transport`,
`enabled`, and transport-specific fields. One explicit `active_interface` is
selected per inverter:

- new multi-interface configuration requires explicit `active_interface`;
- `active_interface = "none"` is valid and performs no acquisition for that
  physical inverter;
- unknown or disabled selected interfaces are rejected statically;
- legacy flat single-transport rows remain valid unchanged and are represented
  internally with one synthesized `legacy` interface;
- mixing legacy flat transport fields with nested `interfaces` is rejected as
  ambiguous;
- duplicate interface IDs and conflicting enabled channel assignments are
  rejected;
- validation never opens serial ports or network connections;
- disabled devices and inactive interfaces require no hardware.

Example mixed configuration (sanitized placeholders; keep private endpoints,
paths and credentials out of tracked files):

```toml
[[devices]]
id = "inverter_1"
name = "Inverter 1"
model = "HYD 10KTL-3PH"
enabled = true
poll_interval = 1.0
catalogue = "sofar_hyd_g3"
active_interface = "remote_rs485"

[[devices.interfaces]]
id = "logger"
name = "SOLARMAN"
transport = "solarman_v5"
enabled = true
address = "LOGGER_HOST"
port = 8899
logger_serial = 0
slave_id = 1

[[devices.interfaces]]
id = "remote_rs485"
name = "Remote RS485"
transport = "remote_rtu"
enabled = true
address = "GATEWAY_HOST"
port = 8443
gateway_channel = "inverter_1"
slave_id = 1
use_tls = true
ca_file = "/etc/ari-sofar-monitor/gateway-ca.pem"
token_file = "/etc/ari-sofar-monitor/gateway.token"
network_timeout_s = 4.0
```

Local native RTU interface fields:

```toml
[[devices.interfaces]]
id = "local_rs485"
name = "Local RS485"
transport = "modbus_rtu"
enabled = true
address = "/dev/serial/by-id/usb-FTDI_PLACEHOLDER-if00-port0"
slave_id = 1
serial_baud = 9600
serial_bytesize = 8
serial_parity = "N"
serial_stopbits = 1
serial_timeout_s = 1.0
serial_min_gap_ms = 20.0
```

## Active interface selection

- Exactly one active acquisition interface per enabled inverter (or explicit
  `"none"`).
- Only the selected interface is validated for runtime connection, opens a
  connection, owns a channel, initiates requests, produces acquisition errors,
  or updates live measurement state.
- Alternative configured interfaces are inactive: they are not polled, not
  owned, and must not generate communication alarms. The viewer labels them
  `Not selected — not polled`.
- No automatic failover, no simultaneous polling, no silent fallback, no
  duplicate workers. An unavailable selected interface produces an explicit
  communication error.
- **Changing `active_interface` currently requires editing configuration and a
  controlled service restart.** Runtime switching through the viewer is
  deliberately deferred to a later controlled stage; no incomplete switch
  control is exposed.

## Gateway installation and packaging

The gateway is an independent entry point in the same repository/package:

```bash
# Monitor host with remote client (and existing SOLARMAN/local RTU as needed)
python -m pip install -e '.[solarman,rtu]'          # or '.[solarman,rtu,gateway]'
# Gateway host (only pyserial extra on top of base aiohttp dependency)
python -m pip install -e '.[gateway]'
ari-sofar-gateway --config /etc/ari-sofar-gateway/gateway.toml --check
ari-sofar-gateway --config /etc/ari-sofar-gateway/gateway.toml
```

Installed wheel equivalents: `pip install 'ari-sofar-monitor[gateway]'` and the
`ari-sofar-gateway` console script. The base package metadata includes `aiohttp`
as the monitor's mandatory runtime dependency; the `gateway` extra adds only
`pyserial==3.5` (no `pysolarmanv5`). The gateway process starts no viewer,
SQLite storage, acquisition worker, decoder, electrical calculation or
frontend; it imports only gateway modules, `aiohttp`, and the native RTU
transport/error modules, and imports pyserial only when a serial channel opens.

The gateway requires a separate local configuration contract
(`config.gateway.example.toml`), never the monitor configuration. It exposes no
viewer/DB and no autonomous scheduler: it executes only authorized FC03
requests received from a client.

## Gateway configuration reference

`config.gateway.example.toml` is sanitized. Local operator configuration owns:

- `[server]`: explicit `bind_address`, `port`, `protocol`
  (`ari-rtu-gateway/1`), required owner-only `token_file`, `allowed_clients`
  IP/CIDR allowlist, optional TLS cert/key, `max_request_bytes`,
  `max_concurrent_requests`, rate limits, bounded channel wait, duplicate-cache
  TTL/capacity, request timeout;
- `[channels.<id>]`: persistent `serial_path`, exactly one authorized
  `slave_id` in this point-to-point release (`slave_ids` accepted only with one
  entry), serial parameters, timeout, minimum gap (>=20 ms), recovery window,
  and explicit `[[channels.<id>.allowlist]]` FC03 intervals
  (`slave_id`, `address`, `quantity`).

A network client cannot change serial settings, choose an arbitrary OS device
path, or add allowlist entries. Representative blocks in the example
(AC `0x0480/62`, PV `0x0584/6`, battery `0x0604/6`, state `0x0404/1`,
internal mask `0x06C0/4`, DC bus `0x06CC/1`) are configuration examples, not
hardcoded gateway/transport definitions. Add reviewed metadata/diagnostic or
identity intervals explicitly only when authorized for that installation.

## Read-only register allowlist

- Structural FC03-only endpoint: there is no function-code field and no write,
  broadcast, arbitrary function, serial-command or register-scan endpoint.
- Rejects writes/unsupported methods, broadcast slave 0, unauthorized slaves
  and channels, invalid addresses/quantities, address-space overflow, requests
  outside configured intervals, and requests crossing unauthorized gaps
  (request must fit completely within one configured interval).
- The main workstation retains capability-mask gating and register scheduling;
  the gateway only enforces its locally configured authorization.

## Network protocol specification

Version string: `ari-rtu-gateway/1`.

`POST /v1/read-holding-registers`

```json
{
  "protocol": "ari-rtu-gateway/1",
  "request_id": "unique-request-id",
  "channel": "inverter_1",
  "slave_id": 1,
  "register_address": 1156,
  "quantity": 1
}
```

All fields are required with strict types; unknown fields are rejected; body
size is bounded before parsing. Request ID is required for correlation and
duplicate suppression.

Success response (`HTTP 200`):

```json
{
  "protocol": "ari-rtu-gateway/1",
  "request_id": "unique-request-id",
  "gateway_session_id": "...",
  "request_status": "success",
  "communication_outcome": "success",
  "channel": "inverter_1",
  "slave_id": 1,
  "register_address": 1156,
  "quantity": 1,
  "raw_words": [2],
  "timing": {
    "gateway_processing_ms": 1.2,
    "serial_latency_ms": 0.8,
    "serial_response_latency_ms": 0.5,
    "configured_min_gap_ms": 20.0,
    "effective_min_gap_ms": 20.0,
    "observed_host_gap_ms": 20.1
  },
  "serial_parameters": {
    "serial_baud": 9600,
    "serial_bytesize": 8,
    "serial_parity": "N",
    "serial_stopbits": 1,
    "serial_timeout_s": 1.0,
    "serial_min_gap_ms": 20.0,
    "flow_control": "none"
  }
}
```

Processed communication failure responses include matching request ID/protocol/
session/channel/slave/address/quantity, `request_status: "failure"`, explicit
`error_category`, safe `error_message`, optional `raw_bytes_hex`,
`modbus_exception_code`, `quarantined`, `recovery_remaining_ms`, timing and
serial parameters. They never contain fabricated successful `raw_words`.
Gateway/protocol failures use bounded HTTP statuses (`400`, `401`, `403`, `409`,
`413`, `429`, `503`, `504`, `500`) with the same failure envelope.

`GET /v1/status` is authenticated and returns gateway session/channel status,
configured serial parameters, allowlist counts, recovery/session state and
bounded duplicate-registry statistics. It never initiates a physical inverter
read; gateway reachability does not prove inverter responsiveness.

The remote client validates the complete envelope before accepting raw words:
protocol, request ID, gateway session, channel, slave, address, quantity,
success/failure status, exact `raw_words` count and register word bounds.
Mismatched/malformed responses raise invalid-response/protocol errors and are
never converted into measurements. Original unsigned raw words and available
raw failure bytes are preserved.

## Authentication and network security

Default listening is loopback (`127.0.0.1`) with explicit bind address required
for LAN mode.

### Mode A — Private HTTPS gateway

- Explicit private-LAN bind address, `allowed_clients` restricted to the main
  acquisition host IP/CIDR, firewall allowlist, server certificate/key
  configured (`tls_cert_file`, `tls_key_file`), client verifies server
  certificate against system/configured `ca_file` (hostname and certificate
  verification are never disabled).
- Authenticated Bearer token from required `token_file` validated with
  constant-time comparison. Credentials stay outside tracked configuration;
  token files must be owner-only (`0600`), never appear in examples, logs or API
  responses.

### Mode B — Authenticated SSH tunnel

- Gateway binds `127.0.0.1` without TLS (plaintext HTTP is rejected on
  non-loopback addresses).
- Access uses authenticated SSH port forwarding with existing host-key/client
  authentication; gateway Bearer-token authentication remains enabled.
- Remote client interface uses `use_tls = false` only with a loopback gateway
  address.

Other controls: bounded request body size, bounded concurrency with explicit
`gateway_busy`, per-client rate limits compatible with the 1 s workload, no
public Internet exposure, no arbitrary serial-command interface, no write
operations, redacted structured logging, safe shutdown. No certificate
enrollment, cloud auth or enterprise identity infrastructure is included.

## Serial ownership and permissions

- Gateway service runs as a dedicated local user with serial device access via
  group/udev (for example `dialout`) and persistent by-id serial path.
- One authoritative owner per canonical serial channel; aliases resolving to
  the same device conflict; gateway startup/channel use fails closed on
  ownership conflict.
- Native RTU session ownership combines an in-process canonical-path lock, a
  cross-process POSIX advisory `flock` lock file, and serial-port `flock`
  through pyserial `exclusive=True`. pyserial `exclusive=True` itself uses
  `flock` on the serial fd (it does **not** invoke the `TIOCEXCL` ioctl). The
  transport additionally applies explicit Linux `TIOCEXCL` best-effort when
  available (`diagnostics.tioclex_applied`), and pty tests verify the ioctl
  blocks non-exclusive opens.
- `flock`/`TIOCEXCL` are cooperative/advisory OS mechanisms; they do not provide
  universal protection from privileged/non-cooperating processes or another
  physical bus master. Single-master hardware discipline remains required.
- Local locks do not coordinate different workstations. Only the gateway host
  owns the attached serial adapter.

## Timeout, recovery and duplicate policy

- Gateway serial timing is enforced locally by `ModbusRtuTransport`: monotonic
  20 ms minimum gap (and 3.5-character framing separation), bounded write,
  flush and receive deadlines, no retries, strict response/CRC validation,
  pending-byte rejection without silent flush, quarantine after ambiguous
  failure, conservative recovery window (`>=0.1 s`), and preserved raw bytes.
- Late-response safety remains on the serial leg because Modbus RTU has no
  transaction identifier; network `request_id` correlation does not remove
  serial-bus delayed-response ambiguity. The 100 ms observation/recovery window
  is diagnostic/conservative handling, not proof that no later frame can arrive.
- `network_timeout_s` default is derived from the bounded worst-case gateway
  path: `3 * serial_timeout_s` (bounded write + flush + response deadline) +
  effective gap + recovery window + channel wait + processing margin (0.5 s) =
  3.62 s for verified defaults, rounded to **4.0 s**. Gateway
  `request_timeout_s` default is derived similarly (`max(4.0, worst_case +
  0.25)`); configuration rejects a request timeout below its bounded worst-case
  path. Channel wait defaults to `0` (immediate explicit `gateway_busy`).
- A client network timeout closes only the client socket and does not release
  gateway serial ownership while the bounded physical operation is executing.
  The gateway task continues to completion/quarantine and records outcome in
  its cache; subsequent overlapping requests get explicit
  `gateway_busy`/`duplicate_in_flight`/quarantined failure, never overlap.
- Duplicate suppression reserves `request_id` atomically before dispatch:
  in-flight identical duplicates return `duplicate_in_flight` without a second
  serial request; completed identical duplicates within the TTL return the
  recorded outcome with `duplicate_of_cached: true`; same ID with different
  payload returns `request_id_conflict`. Cache size/TTL are bounded.
- In-memory duplicate suppression cannot provide unlimited exactly-once
  guarantees across gateway restarts/cache expiry. If a client disconnects
  after transmission, uncertainty is explicit and client code never
  automatically retransmits.
- Only gateway shutdown/cancellation safely cancels or waits for the bounded
  in-flight serial operation before releasing ownership.

## Remote RTU client (`ari_sofar.transport.remote_rtu`)

- Implements `RegisterTransport`, registered through the authoritative factory
  as `remote_rtu`; never imports pyserial and requires no local serial hardware.
- Loads Bearer token from owner-only `token_file`; validates endpoint, channel,
  slave, TLS mode and timeout.
- Generates unique request IDs per transaction; validates full response
  envelope; preserves original unsigned raw words and available failure raw
  bytes; maps gateway failure categories to existing transport errors
  (`timeout`, `network_timeout`, `gateway_unavailable`, `device_unavailable`,
  `authentication_error`, `tls_error`, `gateway_busy`, `gateway_timeout`,
  `modbus_exception`, `protocol_error`, `invalid_response`, `connection_lost`,
  `ownership_conflict`, `cancelled`, configuration errors).
- Distinguishes client-measured network RTT/overhead from gateway-reported
  serial response latency and serial parameters. Never retries automatically;
  worker reconnect/backoff policy handles new cycles. Supports bounded
  cancellation, keep-alive connection reuse, idempotent disconnect.
- Free of pyserial import on SOLARMAN/remote-only workstations.

## Identity verification

Reviewed identity definitions already supported by the project (general and
system capability masks, inverter serial, hardware version, communication chip
firmware, DSP master/slave firmware) are used only as a fixed reviewed bundle,
never as a register scan. Verification runs at initial connection when an
expected identity (`device.inverter_serial` or stored reviewed serial metadata)
exists, under strict policy, or when multiple interfaces are configured.

- Known observed identity mismatch blocks measurement persistence; no rows are
  appended to that device history and failure evidence records
  `identity_mismatch`.
- Missing/unreadable/invalid identity is explicitly `unavailable`/provisional;
  provisional policy allows acquisition with explicit unverified status, while
  `identity_policy = "strict"` requires successful verification and records
  `identity_unverified` without measurements.
- Verified identity compares normalized reviewed serial; configured expected
  serial is never silently updated. Hardware/firmware/masks status is optional
  supporting evidence and never fabricated.
- Legacy single-interface installations without expected identity remain
  compatible and report provisional/unverified rather than claiming confirmed
  identity. Gateway allowlists must explicitly include reviewed identity
  intervals if verification reads are required through `remote_rtu`.

## Viewer communication information

The existing Device details interface (Overview and Diagnostics drawer, existing
cards/themes) adds a concise **Communication interfaces** section showing:
physical identity/catalogue context, configured interfaces, selected interface,
transport type, communication state, endpoint, last successful acquisition,
last failure, identity verification status, and transport-specific parameters.
Inactive alternatives display **`Not selected — not polled`**. SOLARMAN shows
logger address/port/slave and whether logger serial is configured (actual serial
remains withheld per existing privacy policy); local RTU shows path/slave/
9600 8N1/timeout/minimum gap/flow control; remote RTU shows gateway endpoint,
TLS/loopback mode, gateway channel, reported serial parameters, network RTT and
gateway serial latency, and distinguishes gateway reachable from inverter/serial
unavailable. No token/credential path or value is exposed. No runtime switching
button exists; the UI states that changing active interface requires
configuration selection and controlled service restart.

States remain distinct: configured, selected, inactive/not polled, connecting,
successful acquisition, paused, measurement stale, gateway unavailable,
gateway reachable/inverter unavailable, authentication failure, serial ownership
conflict, identity mismatch, configuration error. A successful health request
does not prove inverter response.

## Historical provenance limitations (schema v9)

Schema v9 has no per-cycle/interface/transport provenance columns. All
historical measurements, raw words, decoded values, catalogue/decoder identities
and signs are preserved unchanged across configuration-based interface changes
and remain under the same physical device ID. Current interface metadata is
explicitly labelled `current_configuration_only`; historical SOLARMAN evidence
is never relabelled as RTU. Operational transition logs are not authoritative
per-cycle measurement provenance.

No schema v10 is introduced. The architecture report's proposed future additive
migration (optional `acquisition_sessions` / `interface_transitions` tables and
nullable session/interface/transport snapshot references on cycles and
auxiliary snapshots, with legacy rows untouched) remains pending separate owner
approval.

## Gateway shutdown and sanitized systemd example

`ari-sofar-gateway` handles SIGTERM/SIGINT through aiohttp server shutdown:
stops accepting requests, waits for bounded in-flight serial operations (or
safely cancels/quarantines them), closes transport sessions and releases serial
ownership before exit. Disconnect is idempotent.

A sanitized unit example is provided at `docs/ari-sofar-gateway.service.example`.
It is documentation only; do not install or activate it in this development
assignment. Install on the gateway host only after separate deployment
authorization, using a dedicated unprivileged user, serial device group/udev
permissions, owner-only token/certificate files, private bind/firewall rules,
and no public Internet exposure.

## Offline simulated resource and overhead observations

Representative offline measurements on the development workstation using the
actual gateway and `remote_rtu` client over loopback HTTP with an injected fake
serial implementation (20 ms serial gap enforced; no physical hardware/LAN):

- 50 sequential reads: client wall median 21.1 ms / p95 21.6 ms / max 21.7 ms;
  gateway processing median 20.24 ms (dominated by the deliberate 20 ms gap);
  serial-call median 20.23 ms; client network overhead median ~0.83 ms.
- 100 warm completed-duplicate responses (no serial execution): median 0.54 ms,
  p95 0.65 ms.
- 100 authenticated health/status responses (no serial/inverter read): median
  ~0.49 ms, p95 ~0.63 ms.
- Bounded duplicate cache test with max 4 entries: consistent evictions, entries
  never exceeded the configured bound; in-flight registry count returned to 0.
- Idle gateway in-process RSS delta ~0.1 MB and one dedicated server thread;
  executor thread count returned to baseline after graceful cleanup (Python
  allocator may retain a sub-MB working-set increase).

These are simulated transport/overhead observations only and do not claim
physical LAN, TLS handshake, pyserial/USB or electrical serial performance.

## Known limitations and physical acceptance prerequisites

- Runtime interface switching is deferred; selection requires controlled
  service restart.
- Point-to-point single authorized slave per serial channel in this release;
  multidrop scheduling is out of scope.
- Modbus RTU delayed-response ambiguity remains on the serial leg despite
  network request IDs.
- In-memory duplicate cache is bounded and not durable across restarts.
- Local OS locks do not protect against privileged non-cooperating processes or
  other bus masters; hardware single-master discipline required.
- Simulated tests do not represent physical LAN/serial latency; actual
  end-to-end performance requires separate authorization.
- Physical acceptance prerequisites: isolated gateway host with authorized
  adapter/inverter, persistent serial path and permissions, private
  bind/firewall, TLS cert/token or authenticated SSH tunnel, explicit reviewed
  allowlist, temporary schema-v9 test DB on main host, separate authorization
  before any hardware/production operation; never expose gateway publicly.


## Restricted physical command endpoint (exact reviewed rules, device-bound)

An optional `[command]` configuration adds a separate owner-only command write
token file and exact command binding. The identity fields are configurable per
gateway: channel, slave 1, `device_id`, `firmware`, `protocol_version`,
expected serial path and the exact selected `[[command.rules]]` (unique
register addresses). ARI production uses `device_id = "inverter_home"`,
`firmware = "V120005"`, `protocol_version = "01.36"`, port `18080`; Labor
production uses `device_id = "inverter_lab"`, `firmware = "V112351"`,
`protocol_version = "01.08"`, port `18081`. Both use the same reviewed exact
rule families: scalar `0x1038/1` FC16 `allowed_values = [0, 1]`;
scalar `0x1104/1` FC16 `allowed_values = [0, 1]`; scalar `0x1110/1` FC16
`allowed_values = [0, 3]`, or explicitly reviewed `[0, 3, 4]` only for the
configured ARI identity (`inverter_home`, `V120005`, `01.36`) to permit
supervised Mode 4 activation while other/uncommissioned devices stay `[0, 3]`;
six-word `0x1187/6` FC16 with
`gdes`/`blo`/`bup` bounds (`require_blo_le_bup`); contiguous five-word
`0x1105/5` FC16 `remote_power_block` with exact `field_bounds` for
`power_control_flags` `0..7`, `active_export_limit_raw` `0..1000`,
`active_import_limit_raw` `0..1000`, signed `reactive_power_setpoint_raw`
`-1000..1000` and signed `power_factor_setpoint_raw` `-100..100`; and exact
two-word `0x1023/2` FC16 `feed_in_limit` with
`feed_in_limitation_mode` `[0, 1]` and `feed_in_power_limit_w` `[0, 500]` W in
100 W steps. Optional exact four-word `0x1130/4` FC16
`peak_shaving_thresholds` rules require both `field_bounds`
`peak_shaving_threshold_1_w` (grid import/purchase limit / battery discharge
threshold) and `peak_shaving_threshold_2_w` (grid export/sell limit / battery
charge threshold) within manufacturer-safe `100..65535` W; the block is atomic
high-word-first U32 pair, is persistent NVM configuration, and is only
enabled for a device with explicit operator acceptance of restoration
classification B (restore original mode only; retain configured thresholds).
The ten-word extended schedule and all other addresses remain unavailable. The read token is rejected on command endpoints and the command
token is rejected on the read endpoint. `POST /v1/command/readback` performs
exact-range FC03; `POST /v1/command/write` performs one exact-range FC16 write
under the existing single channel lock and immediately reads back the same
range. Request-id duplicate caching and a one-time nonce registry prevent
duplicate/replayed writes; no automatic retries, broadcasts, FC06, addresses
outside configured reviewed rules or unrestricted writes exist. Gateway
independently validates schedule bounds/order, five-word signed/flags semantics,
feed-in mode/power bounds and four-word Peak Shaving threshold field bounds
before serial transmission. Phase 5B additionally requires an authenticated
exclusive per-channel command ownership lease (`POST
/v1/command/ownership/acquire`, `/release`, `/revoke`; `GET
/v1/command/ownership`) carrying `manual_control` or `autonomous_control`
mode; every command readback/write must include the matching
`ownership {lease_id, owner_id, mode}` and is revalidated inside the channel
lock immediately before serial dispatch. Missing, expired, revoked and
mismatched leases fail closed with zero transmission; normal FC03
`/v1/read-holding-registers` monitoring/local acquisition does not require or
get blocked by the command lease. Optional
`[command] autonomous_token_file` adds a separate owner-only autonomous
command credential (distinct from read and manual command tokens) bound to
`autonomous_control` ownership. It is restricted at the gateway to existing
reviewed rules: `0x1110/1` values `{0,3}` only (mode 4 remains manual-only)
and six-word `0x1187/6` Passive schedule bounds; all other command families
and ownership modes are rejected, and status reports its narrower rules.
Manual command credentials and rule families are unchanged. Gateway `/v1/status`
reports the configured identity and rules; the monitor refuses mismatched
`device_id`, `firmware`, `protocol_version`, channel or missing rules. The
existing read-only allowlist contract is unchanged except for the five reviewed
LOAD intervals (`0x0500/4`, `0x0504/1`, `0x050C/1`, `0x0514/1`, `0x051C/1`).
Adding or changing command rules/tokens is a separate explicitly authorized
configuration/restart action; see
[remote-power-block-0x1105-commissioning](research/remote-power-block-0x1105-commissioning.md)
for the exact rule and supervised procedure. No physical write was transmitted
while preparing the Labor command configuration/token/template.
