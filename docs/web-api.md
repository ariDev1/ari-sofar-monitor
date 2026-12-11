# Local read-only API v1

The aiohttp service listens on `127.0.0.1:8788` by default. All response evidence originates from SQLite. It does not expose a register read/write operation, arbitrary SQL, a control action, or a firmware action. Routes are GET-only.

| Route | Purpose |
|---|---|
| `/api/v1/devices` | Sanitized registry, invalid-device reports, worker identities |
| `/api/v1/devices/{device_id}/latest` | Latest **completed** cycle, its independently timed blocks, decoded rows and separately calculated values |
| `/api/v1/devices/{device_id}/history?channel=...&start=...&end=...&limit=...&cursor=...` | Exact persisted observations; 1–1,000 per page, stable measurement-ID cursor |
| `/api/v1/devices/{device_id}/samples/{measurement_id}` | Exact stored decoded row and raw-word evidence |
| `/api/v1/devices/{device_id}/cycles/{cycle_id}` | One device's cycle, blocks and decoded rows |
| `/api/v1/devices/{device_id}/raw?cycle_id=...&block=all\|ac\|pv\|battery` | All original received words (including unmapped and malformed-length responses); by default latest completed cycle |
| `/api/v1/devices/{device_id}/catalogue` | Assigned compatible versioned register definitions, read-only |
| `/api/v1/devices/{device_id}/diagnostics` | Latest cycle, last success and failure independently; recent 120-block diagnostics window |
| `/api/v1/devices/{device_id}/derived` | Separate backend-calculated quantities from latest completed cycle |
| `/api/v1/devices/{device_id}/energy?channel=...&start=...&end=...` | Reported active-power channel: signed energy, coverage, excluded intervals; requires complete bounded evidence |
| `/api/v1/export?device=...&start=...&end=...&layer=decoded\|raw&format=csv\|jsonl` | Incrementally streamed decoded CSV, raw CSV or raw JSONL |
| `/ws/v1/measurements` | Bounded **cycle notifications** (`type`, `device_id`, `cycle_id`); fetch persisted evidence via HTTP. No device commands accepted. |

Use timezone-qualified ISO-8601 timestamps (UTC recommended). The default interval for bounded history and exports is the previous ten minutes; history windows cannot exceed 60 minutes. Failed cycles do not fabricate measurements. Null denotes unavailable evidence; zero is a measured value. Full original words are present as `raw_words`; `signed_i16_candidate` in raw inspection is explicitly an interpretation candidate, not an authoritative sign correction. The assigned catalogue and decoder identities are retained with each decoded row. Each WebSocket client has a queue of two notifications; a dropped notification never removes stored evidence. Refresh on reconnect.

The registry endpoint omits logger and inverter serials. Historical raw-register mapping is shown only when the block's catalogue identity matches the currently assigned catalogue; stored historical decoded rows remain visible independently when identities differ. **HTTP endpoints still expose private measurement data and network addresses**; do not bind publicly. Non-loopback binding requires `ARI_SOFAR_WEB_TOKEN`, used as HTTP Basic password. Basic over HTTP is unencrypted: use only trusted networks or a secure tunnel. Same-origin checks, unexpected Host rejection on explicit binds, and whitelisted packaged static paths limit browser cross-origin and path access. No CORS permission is granted.

Query read connections use SQLite `mode=ro`; the service initializes/migrates the database before workers start. Schema v5 adds `measurements_history(device_id,name,response_received_at,measurement_id)` and `measurements_cycle(cycle_id,measurement_id)`. Historical query limits and energy density limits prevent unbounded browser reads. Exports intentionally stream the requested interval in bounded batches.
