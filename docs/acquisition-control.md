# Device acquisition control

This release adds independent Pause/Resume control for every configured
acquisition device. It changes only local monitoring communication. No inverter
setting, register write, control action or physical operating condition is
changed, and all communication remains read-only FC03.

## Acquisition state model

| Field | Meaning |
|---|---|
| `requested` | Operator intent, persisted independently per configured device |
| `actual` | Backend-confirmed acquisition state |
| communication health | Latest actual request outcome for an enabled device |

User-visible `actual` values:

- `online` — acquisition enabled and the latest cycle succeeded.
- `pausing` — the gate is closed; an outstanding transaction is finishing.
- `paused` — communication is quiescent; no socket and no scheduled request.
- `resuming` — the gate is open and the worker is re-establishing communication.
- `offline` — acquisition is enabled but the latest attempt did not succeed.

A paused device is never reported as offline merely because its stored sample is
old. It is not reported as physically online because no request verifies that.
The backend is authoritative; the browser does not display Paused until the
backend reports it.

## Safe pause

1. The requested state is persisted as paused.
2. `AcquisitionControl.request_pause()` closes the scheduling gate and reports
   `pausing`.
3. `GatedTransport.begin_request()` atomically refuses every new physical read
   after the gate is closed. A read already in progress may finish or reach its
   transport timeout.
4. The worker finishes/commits the current evidence, skips every undispatched
   block, releases the transport, finishes interrupted auxiliary snapshots via
   their existing `reconnect()` path, and only then reports `paused`.
5. The worker waits on an event; it does not poll a device or busy-wait.

This gate covers essential AC/PV/battery/state and DC-bus reads, metadata
discovery, BMS/battery protocol reads, diagnostics, fault/capability reads and
reconnection requests. A paused device starts with no transport and makes zero
requests until Resume.

## Safe resume

1. The requested state is persisted as enabled.
2. The worker wakes from its event, reports `resuming`, validates/creates its
   existing transport and acquires the same local channel ownership.
3. It resumes the normal scheduler and bounded reconnect/backoff behaviour.
4. The actual state becomes `online` or `offline` from real results.
5. Repeated Resume is idempotent; the worker is never duplicated. A failed
   connection remains offline and uses existing retry behaviour.

Local channel ownership remains held while a device is paused. This prevents a
second local process from taking the same logger, but ownership is only a local
host lock: it does not provide cross-workstation exclusivity.

## Persistent operator state

The requested state is stored atomically in a sidecar next to the local
configuration:

`<config.toml>.acquisition-state.json`

Example:

```json
{
  "version": 1,
  "devices": {
    "inverter_home": false,
    "inverter_lab": true
  }
}
```

- Missing devices default to enabled; newly configured devices acquire normally.
- Existing installations without the sidecar continue acquiring.
- Browser reload/close, service restart and computer restart do not resume a
  paused device.
- The sidecar is separate from `config.toml` and from retention state, so a
  retention setting update cannot overwrite it. Both use atomic replacement.
- A malformed sidecar fails startup with a clear message rather than silently
  resuming a device. A failed write returns an API error and leaves the live gate
  unchanged; success is never reported before persistence.

## API

All existing host/origin/authentication protections apply.

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/v1/devices/{device_id}/acquisition` | Authoritative requested/actual state, error, timestamp and in-flight count |
| PUT | `/api/v1/devices/{device_id}/acquisition` | JSON `{"action":"pause"}` or `{"action":"resume"}` |
| GET | `/api/v1/devices` | Includes each device's acquisition snapshot |
| GET | `/api/v1/devices/{device_id}/diagnostics` | Includes the same acquisition snapshot |

Unknown devices return 404; invalid actions return 400; local persistence or
configuration failures return 409. No arbitrary Modbus, register-write,
configuration, shell, process or SQL operation is exposed.

## Interface

A compact `Ⅱ Pause` / `▶ Resume` control sits beside the selected-device
selector and never changes selection or panel state.

- Online / normal: `Online`, Pause control.
- Pausing: amber `Pausing…`, control disabled.
- Paused: amber `Paused`, Resume control, note
  “Acquisition paused. Showing last recorded measurements.”
- Resuming: accent `Resuming…`, control disabled.
- Communication failure while enabled: red `Offline`.

During transitions the browser polls only the authoritative acquisition state at
0.5 s intervals, with a 30 s explanation timeout. A second browser observes the
same state within the normal status refresh. The existing animated bars freeze
at their last geometry when paused and resume when acquisition resumes.

## Historical and retention behaviour

A pause creates a genuine recording gap. No cycles or measurements are
fabricated, interpolated or merged. Existing history gap segmentation, step
traces, rolling trends, counter display, sample inspection and energy coverage
rules apply to the gap unchanged. Energy is not integrated across an unobserved
interval. Device-reported cumulative counters remain valid at their actual
observation times.

Rolling retention continues for paused devices. The six-hour policy is
unchanged. Latest retained device knowledge remains available with original
timestamps; expired history is not fabricated or extended.

## Measured request and resource evidence

Synthetic two-device service, 1 s acquisition, test transports:

- Startup paused: exactly **0** transport requests until Resume.
- Pause after active acquisition: request count unchanged for 1.3–1.8 s while
  the other device continued increasing.
- Resume: requests increase again with the same worker thread; no duplicate
  worker.
- Pause during a blocked in-flight read: exactly that one read completed; no
  subsequent read started.
- Paused recording gap: zero cycles/measurements in the interval between
  confirmed Paused and Resume.
- CPU of the synthetic service without a browser: **0.0%** with zero active
  devices, **0.25%** with one active device and **0.42%** with two active devices.
- All devices paused with the browser open: backend **0.27%**, browser **0.67%**
  in the measured sample. The paused worker is idle on an event.
- Retention cleanup continues independently during pause.

## Visual acceptance captures

Local synthetic captures (not committed):

- `/tmp/opencode/v078-active.png`
- `/tmp/opencode/v078-pausing.png`
- `/tmp/opencode/v078-paused.png`
- `/tmp/opencode/v078-resuming.png`
- `/tmp/opencode/v078-resumed.png`

They show the selected-device control, amber Pausing/Paused states, the concise
pause note, frozen last measurements and history, and return to Online.

## Verification

- Full suite: **459 passed, 2 intentionally skipped**.
- Acquisition-control tests cover request silence, startup pause, in-flight
  completion, independent devices, persistence, idempotency, persistence
  failure, recording gaps, browser transitions, second-client consistency,
  invalid operations and responsive layout.
- Database schema remains **8**; no acquisition-control schema migration.
- All v0.7.7 performance safeguards (coalesced refresh, watchdog, collapsed
  history, hidden-tab handling, bar caches/frame bound and history indexes)
  remain in place.
