# Device metadata and configuration

The local TOML **must** specify `id`, `name`, `transport`, `address`, `port`,
`logger_serial` (required by `solarman_v5`), `slave_id`, `poll_interval`,
`enabled` and `catalogue`. User-visible name and durable ID always come from
local configuration. `model`, `firmware`, `inverter_serial`,
`logger_firmware` and `battery_capacity_kwh` are optional local references.
`installation_description` is optional free text; old
`experimental_configuration` still loads but is deprecated. Neither text
field is parsed into measurements or technical facts. A structured capacity
is a **configured reference only**, never acquired or inferred from SOC or
instantaneous voltage. Existing installation files remain readable.

Automatic identity reads are **opt-in per device** pending model/firmware and
link validation. Assign
`metadata_catalogue = "registers/sofar_g3_aux_122_candidate3.toml"` in the
private device TOML only after reviewing the physical device and the bounded
FC03 plan in `src/ari_sofar/metadata_discovery.py`. `metadata_interval_s`
defaults to 3600 and must be at least 60. The auxiliary catalogue is
explicitly assigned, version checked and checked against a separately
reviewed fixed address/word-count allowlist. It is not inferred from the
electrical catalogue, serial prefixes, browser access or other devices.

The same per-device electrical worker reuses its transport, performs its
normal cycle first, then performs **at most one** discovery request per cycle
when at least 250 ms of estimated poll slack remains. A discovery sequence
starts at application startup or reconnection; a completed sequence is
scheduled again after `metadata_interval_s`. A restart does not demand a
second connection or parallel request. Optional read timeouts may still
overrun a cycle; do not enable this on a time-critical or unvalidated link.
There is no browser-triggered refresh; browser interactions query persisted
SQLite only. A site may disable discovery by omitting `metadata_catalogue`.

The database retains all raw auxiliary response words and request outcomes
before decoding. Each decoded value references the source block, source
definition, decoder and assigned catalogue. The device API exposes
per-parameter latest successful **previous observations** only from completed
sequences, along with timestamps, provisional semantic status, source address
and `stale` when older than twice the refresh interval. A failed later
attempt does not erase older values; its attempt timestamp is separate.
Serials stay in private SQLite and are not returned; only an optional
agreement flag against a locally configured serial is exposed. Device model
and logger firmware are not inferred from controller or communication-chip
firmware. Configured references cannot replace acquired observations; if
an inverter serial disagrees, both source records remain intact and the
diagnostic agreement flag is false.

The Battery panel retains its independent electrical channels and explicitly
labels local capacity. The expandable information area reports BMS technical
information as unavailable until safe, supported, per-device acquisition is
validated. See [coverage and limitations](local-information-coverage.md).

## The installation's 10.24 kWh

The current private `config.toml` does not define `battery_capacity_kwh`.
Before this change, `web/routes.py::_metadata` matched the substring
`10.24 kWh battery` in `experimental_configuration` using the regular
expression `\b(\d+(?:\.\d+)?)\s*kWh\s+battery\b`, returned the parsed
number with source `declared_experimental_configuration`, and
`measurements.js::renderMeasurements` displayed it as configured capacity.
It did **not** come from the inverter, BMS, a database row, an implicit TOML
default, or the sample file's 10.24 value. That regex-derived promotion is
removed. The description stays as optional local text and the capacity now
appears unavailable unless a structured local reference is explicitly set
or a genuinely validated device-reported capacity becomes available.
