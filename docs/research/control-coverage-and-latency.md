# ARI V120005 / 01.36 — authoritative control coverage inventory and latency

This is the single authoritative commissioning inventory, **not** a write
allowlist. All addresses are holding registers; widths are words. A capability
mask and FC03 readback do not prove FC16 write acceptance. Restore means exact
captured original words, verified by immediate physical readback; no automatic
Passive fallback is assumed. Both ARI (`V120005`/`01.36`) and Labor
(`V112351`/`01.08`) firmware command profiles are now independently
operator-configurable under the 2026-12-21 equal-access correction; physical
commissioning evidence listed below is ARI-specific and is never inherited by
Labor. Labor was read-only during the earlier commissioning increments
recorded in this inventory; that installation restriction is superseded.

Evidence levels are distinct and are not interchangeable:
**documented** (manufacturer text) → **readable/FC03 verified** → **software
implemented** → **supported by deployed gateway** → **physically commissioned**
(write accepted + exact readback) → **electrical behavior verified** (measured
independent electrical response). Feed-in details and manual V13.2 findings are
recorded in
[feed-in-limitation-and-control-inventory-2026-12-18](feed-in-limitation-and-control-inventory-2026-12-18.md).

| Function / register (group width) | Meaning, units, resolution | Firmware/protocol applicability | Mask evidence / modes / prerequisites | Software & gateway status | Verified physical readback | Physical commissioning / electrical behavior | Restoration / blockers / manufacturer ref |
|---|---|---|---|---|---|---|---|
| Operating mode `0x1110` (1) | U16: 0 Self-use, 3 Passive (4 Peak Shaving documented, not exposed) | ARI V120005/01.36; Labor same read | remote1 mask supports; Passive needs stored schedule/watchdog; no automatic fallback | Implemented + gateway rule `0x1110/1` FC16 {0,3} | `[0]` both | **Physically commissioned** mode 0↔3; electrical behavior of Passive with capacitors monitored but not fully characterized | Restore captured 0 with immediate FC03; V1.22 row 620 / 2021 0x1110 / manual V13.2 §7.3.4 |
| Passive Gdes/Blo/Bup `0x1187/2,0x1189/2,0x118B/2` (6) | Signed I32 W high-word first; Gdes + import/− export; Blo/Bup + charge/− discharge; 1 W | ARI/Labor read identical; six-word FC16 physically accepted on ARI | remote3 supports; Passive required; reviewed bounds Gdes −500..400 W, Blo −200..400 W, Bup 0..400 W, Blo≤Bup | Implemented + gateway six-word rule; default six-word path unchanged | `[0,0,0,0,0,0]` both | **Physically commissioned** six-word path on ARI; `Blo/Bup` clamping/BMS priority measured only in supervised tests | Restore exact six words before mode; V1.22 rows 657–661 / 2021 / community corroboration |
| Extended Passive `0x118D/2,0x118F/2` in `0x1187/10` | V1.41/V1.43 signed I32 W Allowed feed-in/import; sign conflicts with 2021 Gdzup/Gdzlo upper/lower usage | Read via 10-word block on ARI; ten-word write grouping/firmware applicability unresolved | remote3 supports; only separate opt-in `passive_schedule_extended` scope; withheld from authorization until semantics+gateway rule verified | Software implemented + gateway ten-word rule code; not offered by default | 10-word block all zeros; field reads `[0,0]` each (ARI) | **Not physically commissioned**; zero cannot distinguish sign convention | Exact ten-word restore/recovery; unresolved sign/scope, grouping/order, FC16 acceptance; V1.41/V1.43 §5.12 + 2021 conflict |
| Passive watchdog `0x1184/2` timeout + `0x1185/1` action (2) | U16 seconds (0 disables) + U16 enum 0 standby/1 restore-previous vs hold-last-state | Read on ARI/Labor; write grouping length 2 documented; action-1 conflict | remote3 supports; stored `0/0` disabled/inert | Documented/read-only; no writable route | `[0,0]` both | **Not physically commissioned**; fallback physics/reset cadence unverified | Preserve/restore original; V1.22 rows 654–655 / V1.41 §5.11 |
| Real-time enable `0x1105/1` | U16 flags: bit0 active limits, bit1 reactive, bit2 Q/PF mode; higher bits version-dependent | Read on ARI/Labor; contiguous 5-word block; bits 0–2 reviewed | remote1 supports; part of atomic `0x1105/5` | Implemented + gateway five-word rule | `[0]` both (inactive) | **Physically commissioned** as part of Q test block; nonzero flags behavior measured only for supervised Q | Exact five-word original restored first to disable remote; V1.22 row 611 / 2021 / V1.43 |
| Reactive Q target `0x1108/1` | Signed I16 ×0.1 %, −1000..1000; positive leading/negative lagging documented at inverter end | Read on both; FC16 accepted inside 5-word block on ARI | remote1 supports; bit1 set, bit2 clear, bit0 preserved | Implemented + gateway rule + viewer/backend/gateway | `[0]` both | **Physically commissioned** (supervised -10% test with readback); electrical sign/effect relation to capacitors measured, not assumed | Restore exact original block; V1.22 row 614 / 2021 / V1.43 |
| Power factor `0x1109/1` | Signed I16 ×0.01 p.u., −100..100; positive leading/negative lagging | Read on both; bit1+bit2 mode | remote1 supports; mutually exclusive with Q target | Implemented + gateway/viewer as part of `0x1105/5`; **physically commissioned/restored 2026-12-18** | `[100]` both; ARI tested `[6,1000,1000,0,98]` → restore `[0,1000,1000,0,100]` | **Physically command-verified and restored** on ARI Self-use (session `bc19d742`); electrical behaviour observational | Restore exact original block; V1.22 row 615 / 2021 / V1.43 |
| Active output `0x1106/1` / input `0x1107/1` limits | U16 ×0.1 %, 0..1000 (V1.43 output extends 1100); aggregate inverter % limits, not PCC-W targets | Read on both | remote1 supports; bit0 required; preserves reactive/PF bits | Implemented + gateway/viewer as part of `0x1105/5`; **physically commissioned/restored 2026-12-18** | `[1000]` each both; ARI output tested `[1,900,1000,0,100]`, input `[1,1000,900,0,100]` → restore `[0,1000,1000,0,100]` | **Physically command-verified and restored** on ARI Self-use (sessions `fb7b756b`, `4291b2dd`); electrical behaviour observational | Restore exact original block; V1.22 rows 612–613 / 2021 / V1.41/V1.43 |
| Active ramp `0x110A` / reactive response `0x110B` (1 each) | `0x110A`: U16 1..65535 % (2021/V1.22) vs 0..65535 `1 Pn/min` (V1.41/V1.43); `0x110B`: U16 ×0.1 s 0..6553.5 s | Mask-supported both; earlier read `[100]`/`[1]`; current persisted rows missing | remote1 supports; interaction with Q/PF/active flags, grouping (`/7`?) unresolved | Read-only research; no editable/writable route | Earlier `[100]` / `[1]` only, not current persisted | **Not physically commissioned**; protection-vs-transition effects unknown | Preserve/restore original words; required fresh FC03 acquisition; V1.22 rows 616–617 / V1.41/V1.43 |
| Feed-in limitation `0x1023/2` mode + power (2) | Reviewed commands mode `{0,1}` only (0 disabled, 1 default feed-in/anti-backflow); unresolved revision-conflicting modes 2/3 readback-decodable as evidence but not exposed/authorized; power raw ×100 W (U16) or ×0.1 kW (I16) numerically identical non-negative raw 0..32767; W/100 resolution | Read on ARI/Labor; **two-word FC16 physically accepted on ARI V120005/01.36** | config_basic mask supports; atomic grouped write; **deployed gateway rule verified read-only 2026-12-18**: 5 command rules including exact `0x1023/2` bounds mode `[0,1]` power `[0,500]` W, 34 allowlist intervals, healthy serial | **Physically commissioned/restored 2026-12-18**; explicit opt-in `feed_in_limit` scope remains mandatory | ARI tested `[1,1]` (mode 1 / 100 W) → restore `[0,0]`; Labor read `[0]`/`[0]` | **Physically command-verified and restored** on ARI Self-use (session `54678d5a`); electrical behaviour observational/interactions unverified | Exact two-word restore `[0,0]`; blocking conflicts documented; grid-code/protection untouched; manual V13.2 §5.11/§7.4.3 item 3, V1.22 rows 506–507, V1.41/V1.43 |
| Unbalanced Support `0x1038/1` | U16 0/1 per-phase current response for local load/zero-export; not per-phase active setpoint | Read `[1]` both; Parallel Control `0x1035=0` prerequisite satisfied | config_basic supports; single-word FC16 {0,1} | Implemented legacy explicit scope; capability reports **not physically commissioned** | `[1]` both | **Physical write rejected** on ARI: exception `0x04` (slave device failure), no change/fault, not retried; not commissioned | Exact inverse restore only if ever changed; cause (firmware refusal vs installer/state gate) unresolved; manual V13.2 §3.5.7/§7.4.3 item 11 |
| Grid import/PCC purchase `0x106A/1, 0x106B/1` and bias `0x1069/1` | 0x106A enable, 0x106B max total purchase (×100 W / ×0.1 kW), 0x1069 ±300 W calibration (V1.22 only) | Research read `[0,0,0]` both | config_battery mask declares all three unsupported | Read-only/display only; no write route | `[0,0,0]` both (bounded research reads) | **Not physically usable**; mask contradiction and behavior unverified | 0x1069 strictly read-only calibration, must not falsify PCC/bypass limits; V1.22 rows 569–571 / V1.41/V1.43 §5.7 / manual item 12–13 |
| Peak Shaving mode/shape `0x1110=4`, params `0x1130/2,0x1132/2,0x1134/1,0x1135/1` | V1.41/V1.43 U32 W max import/export; 0x1134 grid-charge enable; 0x1135 backup SOC %; 2021 names conflict | Mask supports 0x1130/0x1132; 0x1134/0x1135 unsupported both | remote1 supports supported pair; mode prerequisite/parameter readback missing | Read-only/display; mode 4 disabled in selector | `0x1130/2`,`0x1132/2` not acquired; `0x1134/5` never requested | **Not available**; no mode write or params exposed | Required authorized read-only acquisition and semantic confirmation; manual V13.2 §7.3.5 / V1.41 §5.10 |
| TOU/timed modes `0x1110=1/2`, enable `0x1112`, selectors/rules `0x1111,0x1113–0x112F` | Mode-specific schedules/time-of-use rules; enable bit0 charge/bit1 discharge (0 disabled, 1 charge, 2 discharge, 3 both) | Only `0x1110` and `0x1112` readable/read; selector/rules intentionally unacquired | remote1 supports `0x1110/0x1112`; rule/selector semantics unresolved; manual V13.2 §7.3.2/7.3.3 documents only high-level rule behavior, not Modbus layout | Read-only status/display for `0x1112` added to AC regulation evidence (`timed_control_enable`); modes 1/2 disabled in selector; no TOU/timed control | `0x1112=[0]` both; rules not read | **Not available**; not exposed, read-only status only | Separate snapshot/restore/mode authorization and selector/rule evidence required; V1.22/2021 |
| Remote on/off `0x1104/1` | U16 0 power off / 1 power on; operational stop/start, not electrical isolation | Read `[1]` both historically; fresh ARI `[1]` current via candidate10; **ARI V120005/01.36 Self-use FC16 `1→0→1` physically verified 2026-12-19** with immediate readbacks `[0]`/`[1]`, RS485 available while stopped, expected fault 162 `RemoteShutdown` only while stopped and cleared after restore, grid-connected state `2` restored; V1.22 0x10A5 typo retained | remote1 supports offset 4; Self-use applicable, Passive/other modes fail closed, and other devices/firmware require their own explicit commissioning with no inherited ARI physical evidence | **Implemented/gated and physically commissioned (ARI Self-use)**; exact FC16 `0x1104/1` `{0,1}` behind explicit `remote_on_off` opt-in; read-only interval + exact gateway rule deployed (6 rules, 35 intervals); exposed with normal Inverter AC controls | Fresh ARI persisted readback `[1]` after restore; session `90fd69d8-8db6-4225-b5bb-5f31e8318bfa` ended with exact restoration/no unresolved restoration; Labor was unchanged/read-only during that earlier commissioning (later equal-access correction removes the permanent restriction) | **Physically commissioned for ARI Self-use 2026-12-19**; explicit opt-in remains mandatory; never electrical isolation; any other/unmapped fault still blocks | Preserve exact original `[1]`/`[0]` restoration, stopped-state `0→1` protections (fault 162 narrowly excluded only then), audit evidence and not-electrical-isolation labeling; see [evidence](remote-on-off-0x1104-commissioning-plan.md#6-completed-ari-commissioning-evidence-2026-12-19-read-only-audit-review); V1.22 row 610 / 2021 0x1104 |
| SVG fixed reactive `0x110C/1` | I16 ×0.1 kvar; V1.22 marks not used; absent in 2021 | Mask-unsupported on both; never requested | remote1 bit clear both | None | Not acquired | **Not available** | Do not request/write without mask exception; V1.22 row 618 |
| Battery limits `0x104B/0x104C`, pack limits `0x0644/0x0645` | U16 ×0.01 A configured vs measured pack limits | Read on ARI; authority unresolved | config_battery supports configured pair; pack mask supports | Read-only preflight evidence; never writable | configured `[3500,3500]`; pack `[266,1333]` ARI | Read-only protection evidence; never change protection settings to manufacture an effect | Preserve original; dynamic BMS authority unresolved |
| Per-phase active/reactive targets & EPS/AC-coupling | No documented independent per-phase active-power setpoint; per-phase telemetry read-only | ARI/Labor read differences; EPS 0 ARI / 1 Labor known | no documented writable per-phase API | Detector/display only; no per-phase write UI | per-phase telemetry available subject to masks | **Not available**; Unbalanced Support is current-response, not per-phase target | Investigate manufacturer confirmation; do not invent per-phase commands |

Other mode-specific controls remain in `passive-mode-registers.md` and the
existing research catalogue; they are not independently commissioned. Any new
physical commissioning still requires explicitly authorized short-lived
owner-only scope, fresh electrical/fault/BMS preflight, immediate readback,
exact ordered restoration, gateway ownership and separate owner approval.
Default authorization scopes remain operating mode, six-word schedule and
`0x1105/5`; `feed_in_limit` is explicit opt-in and physically commissioned/
restored, while its gateway rule is deployed and verified read-only.
`remote_on_off` is explicit opt-in, software-implemented and kept in the
collapsed Commissioning section; its exact read-only `0x1104/1` gateway
interval, candidate10 acquisition and exact `0x1104/1 {0,1}` FC16 gateway rule
plus matching source patch are deployed and verified read-only (6 rules, 35
intervals), fresh ARI readback `[1]` is verified, and explicit opt-in is
available/offered. It remains uncommissioned pending supervised physical
verification. See
[remote on/off 0x1104 control](remote-on-off-0x1104-control.md) and
[commissioning readiness and gateway deployment plan](remote-on-off-0x1104-commissioning-plan.md)
for the remaining mechanism inventory, blockers and supervised commissioning
steps.
See [remote-power-block-0x1105-commissioning](remote-power-block-0x1105-commissioning.md)
and [feed-in-limitation-and-control-inventory-2026-12-18](feed-in-limitation-and-control-inventory-2026-12-18.md).

## Control-path latency and live observability (2026-12-17)

### Feed-in limitation `0x1023/2` (2026-12-18)

The explicit opt-in two-word feed-in limit scope is implemented with gateway
config/endpoint validation (synthetic/simulated hardware), viewer proposal/
review/apply/readback and exact restoration/recovery. Only reviewed modes
`{0,1}` are commands; ambiguous modes 2/3 are unavailable. Capability output
distinguishes software implementation, deployed gateway availability,
operating-mode applicability, physical commissioning and active authorization.
Read-only authenticated `/v1/status` verification on 2026-12-18 confirmed the
deployed Omarchy gateway is already configured with 5 command rules including
the exact `0x1023/2` feed-in rule (modes `[0,1]`, power `[0,500]` W) and 34
allowlist intervals; **do not redeploy**. Supervised ARI Self-use physical
commissioning on 2026-12-18 verified `[1,1]` (mode 1 / 100 W) and exact
restoration `[0,0]` with immediate readback; apply/restore total timing was
`0.564 s` / `0.355 s` (gateway write+readback `115.246 ms` / `117.883 ms`).
Feed-in is physically commissioned/restored but remains explicit opt-in
authorization. The verification and commissioning plan is in
[feed-in-limitation-gateway-deployment-and-commissioning-plan](feed-in-limitation-gateway-deployment-and-commissioning-plan.md).
The existing latency figures below remain the prior measured baseline.

All figures below are measured with the single existing acquisition worker
and existing WebSocket; no second acquisition worker, new physical write or
new command path was introduced. The physical command path still uses the
same authorization, command-specific preflight, fail-closed freshness and
protection evaluation, gateway owner, exact FC16 write, immediate FC03
readback and ordered restoration.

### ARI Self-use physical commissioning results (2026-12-18)

All four functions were applied with exact Modbus acknowledgment and immediate
FC03 readback, then restored to exact captured originals in separate ended
sessions; no unresolved restoration or uncertain write remains. Apply/restore
timings (total / gateway write+readback / write-ack / readback):

- Power factor 0.98: `[6,1000,1000,0,98]`, apply `0.474 s` / `152.311 ms` /
  `88.764 ms` / `63.408 ms`; restore `[0,1000,1000,0,100]` `0.888 s` /
  `554.595 ms` / `491.353 ms` / `63.204 ms`.
- Active output 90%: `[1,900,1000,0,100]`, apply `0.903 s` / `573.311 ms` /
  `509.937 ms` / `63.261 ms`; restore `0.424 s` / `150.616 ms` / `87.310 ms` /
  `63.196 ms`.
- Active input 90%: `[1,1000,900,0,100]`, apply `0.481 s` / `161.964 ms` /
  `97.666 ms` / `64.190 ms`; restore `0.438 s` / `153.742 ms` / `90.198 ms` /
  `63.445 ms`.
- Feed-in 100 W: `[1,1]`, apply `0.564 s` / `115.246 ms` / `51.997 ms` /
  `63.097 ms`; restore `[0,0]` `0.355 s` / `117.883 ms` / `53.355 ms` /
  `64.429 ms`.

Broad readiness "Limited — BMS unverified" was confirmed to be provisional
read-only readiness disclosure (unknown BMS permission/dynamic-limit/alarm-bit
and fault-map coverage); all command preflights were READY with zero blockers
and protections were not weakened.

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

Reviewed experimental authorization maxima are now **30 commands**, **180 min
(10800 s) session** and **195 min (11700 s) validity** including a 15-minute
restoration allowance (viewer defaults 20 commands / 60 min / 75 min). The
2026-12-23 alignment also raises gateway grant validation and continuous
read-only control hold to 11700 s; restoration-only grants remain 600 s /
900 s.
Restoration-only authorization remains separately bounded at
600 s session / 900 s validity: two commands for legacy mode+schedule
sessions, or three commands when a complete captured `0x1105/5` remote block
is also present (remote block restored first, then schedule, then mode). Normal Apply reserves both
commands and time for restoration; continuous read-only control hold is
bounded to 11700 s. Longer sessions retain all owner confirmations, exact
command scopes, fresh-measurement and electrical protections, readback
verification and restoration recovery.

No additional physical writes were authorized or transmitted during this
performance investigation or deployment. The physical installation remains
restored (Self-use mode 0, Gdes/Blo/Bup 0/0/0, timeout/action 0/0).
