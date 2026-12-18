# ARI V120005 / 01.36 — control coverage and read-only latency check

This is a commissioning inventory, **not** a write allowlist. All addresses are
holding registers; widths are words. A capability mask and FC03 readback do not
prove FC16 write acceptance. Restore means exact captured original words,
verified by immediate physical readback; no automatic Passive fallback is assumed.
Only ARI is a control target; Labor remains read-only.

| Parameter / register (width) | Function and evidence | Status / viewer / dependencies / restoration | Priority |
|---|---|---|---|
| Mode `0x1110` (1) | U16 Self-use 0 / Passive 3; mask and readback, FC16 physically verified | **Physically commissioned**; viewer mode selector; restore captured Self-use with FC03 verification | High |
| Gdes `0x1187` (2), Blo `0x1189` (2), Bup `0x118B` (2) | Signed I32 W, exact six-word block mask/read/write verified | **Physically commissioned**; viewer sliders; Passive required, bounds Gdes/Blo −200..400 W, Bup 0..400 W, Blo≤Bup; restore six captured words before mode | High |
| Remote enable `0x1105` (1) | U16 bits 0 active, 1 reactive, 2 PF-vs-Q; documented RW volatile (V1.17/V1.22); mask and FC03 `[0]` | **Prepared for separately authorized supervised commissioning** as part of exact five-word `0x1105/5` block; viewer Advanced controls; reviewed bits 0–2 only, higher bits excluded; exact original five-word block restored **first** to disable remote control before schedule/mode | Highest |
| Active output `0x1106` / input `0x1107` (1 each) | U16 ×0.1%, 0..100.0% on older manuals; FC03 `[1000]`; aggregate inverter limits, **not** PCC-W target | **Implemented and ready for supervised commissioning** in viewer/backend/gateway inside `0x1105/5`; selectable output and input limits; bit0 required; preserves unrelated reactive/PF bits; exact five-word acceptance/electrical behavior need commissioning | High |
| Reactive Q `0x1108` (1) | I16 ×0.1%, −100..100%; positive leading/negative lagging at inverter end; FC03 `[0]` | **Prepared as recommended first supervised command** inside `0x1105/5` (Q target -10.0% words `[2,1000,1000,0xFF9C,100]`); sign/electrical effect and exact restore unverified until measured | Highest: test relation to capacitive LOAD, *not* substitute for measuring grid import |
| PF `0x1109` (1) | I16 ×0.01 p.u., −1..1; FC03 `[100]` | **Implemented and ready for supervised commissioning** in viewer/backend/gateway inside `0x1105/5`; bit1+bit2 select PF target, mutually exclusive with Q mode; preserves unrelated words; restore exact original PF/flags; not physically commissioned | Medium |
| Active ramp `0x110A` / reactive response `0x110B` (1 each) | U16: older guide 1..65535 % and ×0.1 s (0..6553.5 s); earlier FC03 `[100]` / `[1]` | **Documented and read-verified, awaiting physical commissioning**; read-only research; ramp units differ in V1.43 (`Pn/min`), so no editable setpoint yet; preserve/restore original words | Medium |
| Passive timeout/action `0x1184/0x1185` (1 each) | FC03 `[0,0]`; disabled watchdog, inert fallback | **Documented and read-verified, awaiting physical commissioning**; viewer read-only; no assumed automatic recovery; exact fallback semantics must be established before writes | Safety |
| Passive feed-in/import `0x118D/0x118F` (2 each) | I32 extension in ten-word block FC03-verified; older definitions conflict on direction/sign | **Implemented and ready for supervised commissioning** only via separate explicit `passive_schedule_extended` `0x1187/10` scope; default six-word path unchanged; exact original ten-word restoration/recovery; sign/scope and ten-word FC16 acceptance unresolved, not physically commissioned | High after conflict resolution |
| Unbalanced Support `0x1038` (1) | U16 0/1, mask and readback; earlier physical rejection recorded | **Unsupported for physical control on current evidence**; viewer research-only; not independent phase targets | Low |
| Self-use / ToU / Timing / Peak Shaving `0x1110` modes and mode-specific blocks `0x1111`, `0x1120`, `0x1130` | Manufacturer mode families; mode-specific schedules/thresholds vary by firmware | **Documented but firmware applicability unresolved** for mode-specific writes; viewer research-only; snapshot/restore and mode authorization separately required | Medium |
| Feed-in `0x1023/0x1024`, grid import `0x1069–0x106B` | Autonomous aggregate limits; config-battery mask declares `0x1069` unsupported despite FC03 `[0]`; definitions conflict | **Documented but firmware applicability unresolved** / mask-unsupported `0x1069`; viewer research-only, no writable route | High if applicable |
| Battery held charge/discharge maxima `0x104B/0x104C`, pack limits `0x0644/0x0645` | U16 ×0.01 A, configured vs measured pack limits respectively | **Read-only in this application**; never change protection settings to manufacture an effect | Safety |
| EPS, AC coupling, external EMS, remote on/off, per-phase measured registers | Documented capabilities/measurements; no verified independent per-phase power setpoint on V120005 | **Documented but firmware applicability unresolved** for EPS/AC-coupling/remote start; **read-only** per-phase measurements; no per-phase write UI | Medium |

Other mode-specific controls remain in `passive-mode-registers.md` and the
existing research catalogue; they are not independently commissioned. The next
concrete write candidate is the **separately authorized** exact five-word
`0x1105/5` block (first supervised command reactive Q -10.0%, words
`[2,1000,1000,0xFF9C,100]`) with captured original words, signed I16/readback
verification, gateway `remote_power_block` rule review, exact original block
restore first and explicit owner authorization. No new permission is enabled by
this inventory; see
[remote-power-block-0x1105-commissioning](remote-power-block-0x1105-commissioning.md).

## Control-path latency and live observability (2026-12-17)

All figures below are measured with the single existing acquisition worker
and existing WebSocket; no second acquisition worker, new physical write or
new command path was introduced. The physical command path still uses the
same authorization, command-specific preflight, fail-closed freshness and
protection evaluation, gateway owner, exact FC16 write, immediate FC03
readback and ordered restoration.

### Production read-only measurements before this deployment

- 25 local `GET /control` requests: median **98.5 ms**, p95 **118.3 ms**, max
  **129.1 ms**; response **323,439 bytes**.
- 12 local `GET /devices/inverter_home/latest?compact=1` requests: median
  **7.1 ms**, p95 **10.6 ms**; response **165,968 bytes**.
- Browser (Chromium, 1024x768, live read-only production data): click
  `control-open` to settings visible **137.1 ms**; in-page `GET /control`
  median **104.7 ms**, p95 **155 ms**; two animation frames **6.6 ms**.
  These are browser interaction and fetch/frame measurements, not a claim
  about inverter regulation.
- Persisted earlier command timing on `7641a76` (from commissioning):
  review **0.010 s**, request preparation **0.022 s**, acquisition/preflight
  **1.939 s** (worker wait **1.930 s**, evaluation **0.009 s**), physical
  pre-write readback **0.059 s**, gate pause **0.201 s**, gateway FC16 plus
  immediate FC03 readback **0.482 s** (gateway processing **473 ms**, serial
  **473 ms**), post-write refresh scheduling **0.000 s**, total **2.727 s**.
  The dominant delay was forced acquisition coordination, not the gateway or
  browser.
- Persisted gateway timing from the last physical writes at
  `2026-12-17T19:29Z`: mode apply `gateway_processing_ms=162.461`,
  `serial_latency_ms=162.404`, `serial_response_latency_ms=34.687`;
  schedule apply `gateway_processing_ms=473.040`,
  `serial_latency_ms=472.937`, `serial_response_latency_ms=34.455`.
  Both writes include immediate FC03 readback inside that gateway call; the
  historical envelope does not split write acknowledgement from readback.
  Gateway responses now add `write_transmission_ack_ms` and
  `readback_verified_ms` for future commands without changing the serial
  transaction, allowlist or ownership.
- First subsequent electrical cycle after the schedule write readback
  (`19:29:20.873Z`): cycle started `19:29:21.335Z`, completed
  `19:29:22.146Z` (**1.27 s** after verified readback). Normal production
  cycles are ~1 s apart with ~0.65–0.8 s communication duration; a cycle
  paused by the write gate completed at `19:29:20.296Z` with
  `communication_outcome=paused`. Actual inverter regulation/settling time
  was not measured by a new physical command during this correction.

### Changes and verification

- Preflight first evaluates already persisted telemetry using the unchanged
  fail-closed freshness/protection policy. Only stale or missing required
  evidence triggers the existing worker priority refresh, with bounded
  recovery wait. Real safety blockers are never retried or bypassed.
- Passive schedule preflight requests both `battery_limits` (pack measured
  limits `0x0644/0x0645`) and `battery_configured_limits` (held configuration
  `0x104B/0x104C`). Proposed charge/discharge current is checked as a P/V
  estimate at fresh measured battery voltage against both fresh numeric
  limits; missing/stale limits block and are retried only as freshness
  blockers. Restoration excludes both battery-limit plans so restoration
  remains available if limits become stale or below an earlier setpoint.
- The existing measurement WebSocket dispatches a browser event to the
  control workspace, which refreshes live electrical cards immediately while
  a command is in flight; the 1.5 s poll remains a fallback. Chart redraw is
  skipped when the sample/event signature is unchanged. A browser test holds
  a simulated physical write in flight and confirms a WebSocket-style cycle
  event triggers a `/control` refresh and live cards remain rendered.
- Isolated synthetic API timing after the change (fake gateway, no physical
  transmission): `GET /control` **20.8 ms**; mode propose **21.2 ms**, review
  **29.3 ms** (`review_s=0.010 s`), apply HTTP **115.5 ms** with
  `total_s=0.062 s`, `preflight_s=0.010 s`, evidence source
  `existing_fresh_persisted_evidence`; schedule propose **20.3 ms**, review
  **37.5 ms**, apply HTTP **84.3 ms** with `total_s=0.042 s`,
  `preflight_s=0.009 s`; two-step restore HTTP **119.3 ms**, step totals
  **0.041 s** and **0.036 s**. Real gateway serial/ack/readback and gate
  pause still add their measured components above; no new physical write was
  issued to re-measure them. The synthetic fast path uses the existing
  freshness thresholds; stale-evidence tests still exercise the bounded
  worker-refresh path and confirm protections are never bypassed.

### Deployed read-only verification (commit d681f29)

After deploying commits `6bd480d` and `d681f29`: 12 local `GET /control`
requests median **98.9 ms**, p95 **110.4 ms**, max **111.0 ms**, response
**353,150 bytes**; 12 `latest?compact=1` requests median **6.3 ms**, p95
**7.6 ms**. Chromium (1024x768) against live read-only production data:
click `control-open` to settings visible **173.8 ms**; in-page `GET /control`
median **109.4 ms**, p95 **202.1 ms**; two animation frames **28.4 ms**.
The browser verified badge `LOCKED`, no active session, “Original
configuration verified”, live measurement values, zero console/page errors,
and 18 AC Power Regulation evidence rows including the seven new read-only
remote power-scheduling entries. `/control` payload grew from 323,439 to
353,150 bytes for the added evidence rows; it remains fast and live rendering
uses the existing WebSocket-triggered refresh. No physical write occurred.

### Session bounds

Reviewed experimental authorization maxima are now **30 commands**, **120 min
(7200 s) session** and **135 min (8100 s) validity** including a 15-minute
restoration allowance (viewer defaults 20 commands / 60 min / 75 min).
Restoration-only authorization remains separately bounded at
600 s session / 900 s validity: two commands for legacy mode+schedule
sessions, or three commands when a complete captured `0x1105/5` remote block
is also present (remote block restored first, then schedule, then mode). Normal Apply reserves both
commands and time for restoration; continuous read-only control hold is
bounded to 1800 s. Longer sessions retain all owner confirmations, exact
command scopes, fresh-measurement and electrical protections, readback
verification and restoration recovery.

No additional physical writes were authorized or transmitted during this
performance investigation or deployment. The physical installation remains
restored (Self-use mode 0, Gdes/Blo/Bup 0/0/0, timeout/action 0/0).
