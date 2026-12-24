# Activity Log · read-only ARI / Labor history

The Activity Log is a permanent, read-only history view in the Viewer header
next to **Diagnostics** and **Raw registers**. It normalizes the existing
hash-chained control audit, physical-command audit and persisted measurement
evidence without transmitting to or writing to an inverter, logger, gateway or
audit database. It exposes completed sessions after session end and after a
service restart, and never fabricates missing history. The persistent real-time
System Log extends this evidence into a docked operational console with
severity/source filters, live WebSocket delivery, aggregation and independent
operational-event retention; see [system-log](system-log.md).

Authoritative code: `src/ari_sofar/control/activity.py`,
`src/ari_sofar/control/audit.py` (`activity_snapshot`, read-only store mode),
`src/ari_sofar/control/interactive.py` (`activity_log`),
`src/ari_sofar/control/api.py`, `src/ari_sofar/web/frontend/js/activity.js`
and `src/ari_sofar/web/frontend/css/control.css`.

## Canonical events and preserved identities

Each persisted row remains the canonical source record. `activity_id` is a
stable composite identifier; `source_table`, `source_id`, `audit_chain`,
`sequence`, `previous_hash` and `entry_hash` preserve the original database
identity and hash chain.

| View / layer | Source | Meaning |
|---|---|---|
| `physical_command` | `physical_commands` | Actual physical write/readback command record (one canonical row per command). |
| `physical_event` | `physical_audit_events` (non-command events) | Original snapshot preserved, restoration sequence completed, refused command, recovery and restoration-authorization events. |
| `software_event` | `control_audit_events` | Session request/end, proposal updates, command reviews, software apply/restore records, acquisition hold start/stop, and historical supervised charging-preset start/stage/cancel/completion/failure events (`interactive_control_preset_*`; presets removed in §9.27, mappings retained for preserved audit history). |
| `observed_state` | Measurements and auxiliary snapshots | Independently observed operating-state transitions (`measurement_history.exact_stored_measurement: true`) and persisted fault-status words with active/unknown bits. |

Per-command physical bookkeeping events (`physical_command_attempt_prepared`,
`physical_command_completed`, `physical_command_verification_recorded`) are
folded into the canonical physical-command event as
`details.related_audit_events`, retaining each original event ID, sequence,
timestamp, payload, previous hash and entry hash. They are not duplicated as
top-level rows. If a physical event cannot be associated with a command row it
remains a separate canonical event so no audit record is dropped.

## Results and categories

Results distinguish:

* `verified` — write acknowledged and immediate readback matched
  (`PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED`,
  `PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED`, verified restore
  readback, verified recovery, verified restoration sequence).
* `failed` — transmitted attempt failed (for example Modbus exception
  `0x04`/`0x01`, communication exception).
* `rejected` — refused/blocked/validation-rejected command or apply/restore
  request with no physical transmission.
* `unverified` — transmitted outcome unknown, timeout, or readback not
  verified/missing.
* `warning` / `info` — observed fault/warning evidence and informational
  software/session lifecycle records.

Categories include `session`, `authorization`, `configuration`, `review`,
`apply`, `restore`, `physical_command`, `command_refusal`, `restoration`,
`acquisition`, `recovery`, `observed_state`, `fault`, `warning` and `other`.

Physical commands expose old/new values (derived from the pre-write readback
and proposed/expected values, preserving the recorded captured original),
register hex/address/width/function code, encoded and readback raw words,
Modbus acknowledgement/exception/raw request-response hex, immediate readback
source/timestamp/match, verification record, electrical snapshots, restoration
action/plan, warnings/blockers and folded audit events in expandable details.

## HTTP contracts (GET-only)

* `GET /api/v1/activity` — combined activity across configured devices, or
  restricted by `device`/`device_id` (`all` or comma-separated IDs).
* `GET /api/v1/devices/{device_id}/activity` — activity for one device.
* `GET /api/v1/devices/{device_id}/control-events?view=activity` — extended
  read-only view on the existing history-marker route. Without `view=activity`,
  the original `interactive_control_events_v1` marker response remains
  backward-compatible for the Measurement history chart.

Query parameters:

* `device`, `device_id` — configured device ID(s) or `all` (combined view).
* `category` (comma-separated), `result` (comma-separated), `session_id` (alias
  `session`), `event_class` (alias `kind`), `search`.
* `start`, `end` — timezone-qualified ISO-8601 inclusive bounds; invalid or
  reversed bounds return HTTP 400.
* `page` (1-based, default 1), `page_size` (default 25, maximum 200).
* `order` — `desc` (default, newest first) or `asc`.
* `format` — `csv` or `jsonl` for a full filtered export (no pagination),
  bounded to a maximum of 5,000 events; a larger result is refused with HTTP
  400 asking to narrow the filters or range rather than silently exporting an
  incomplete history. Download content type and filename are set by the server.
* Observed operating-state/fault queries are date-bounded and newest-first with
  a per-query bound; if older derived events are omitted the response reports
  `history_truncated: true` explicitly (and export refuses a truncated full
  result). Normal audit/command evidence is never dropped.

Response contract `interactive_activity_log_v1` includes `read_only: true`,
`events`, `pagination` (`page`, `page_size`, `total`, `total_pages`,
`has_more`, `has_previous`), `history_truncated`, echoed `filters`, `devices`,
`physical_transmission`
for the returned page, and `facets` with every persisted session (including
completed sessions and status/experiment/command counts), category counts,
result counts and event-class counts. Each event carries
`measurement_history: {available, timestamp, device_id, window_seconds,
exact_stored_measurement, ...}` so the Viewer can open the Measurement history
chart around that timestamp when stored measurement evidence is available near
it; observed state transitions carry the exact stored measurement ID/cycle.

CSV columns cover normalized identity, timestamp UTC, device, session status,
event class/layer/category/type/result, physical-transmission flag, register,
old/new values, raw words, Modbus/readback status, audit hashes, warnings,
blockers and full `details_json`. JSONL emits one complete canonical event per
line.

## Viewer behavior

* Header **Activity Log** button opens the `activity` drawer.
* Filters: device (including **All devices (combined)** for ARI + Labor),
  category, session, result and local-time From/To date range.
* Pagination (Previous/Next), manual Refresh and automatic refresh every 5 s
  while the drawer is visible (can be disabled). Auto-refresh preserves
  expanded details by `activity_id`.
* Expandable per-event technical details show local browser time plus exact
  UTC, original audit identity/hashes, register/old-new values/raw words/raw
  Modbus hex, readback and folded physical audit records.
* **Open measurement history at this time** closes the drawer, reveals the
  Measurement history panel, selects a historical 300 s window centered on the
  event timestamp (leaving live acquisition unchanged) and pins the nearest
  stored sample when available.
* CSV and JSONL export buttons call the GET export contract with the current
  filters.
* Labor is displayed with its persisted device-scoped software/observed and
  physical-command history; the Activity Log remains a read-only query/export
  view and adds no physical-command controls or write endpoints.

Opening, filtering, auto-refreshing and exporting perform GET/read-only SQLite
queries only (`mode=ro`, `PRAGMA query_only=ON` for the audit database). They
never transmit to a device, modify audit chains or create a new control path.

## Acceptance checks

Backend coverage in `tests/test_activity_log.py` and browser coverage in
`tests/test_activity_log_browser.py` verify: completed-session visibility,
all eight verified physical commands and final Mode 3 -> 0 restoration
identification, verified/failed/rejected/unverified differentiation, folded
physical evidence with original hashes, observed-state/fault evidence, filters,
pagination, local/UTC details, CSV/JSONL export, measurement-history linking,
auto-refresh, combined ARI + Labor view, Labor preparation/software event presentation, all three
themes, responsive layout and no writes/POSTs on read paths.
