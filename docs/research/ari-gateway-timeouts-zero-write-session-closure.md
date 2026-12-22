# ARI gateway timeouts and zero-transmission session closure (2026-12-18)

## Summary

The preparation-only session `0c4565ee-a08b-4178-b1a3-4446c7ec75d2` (audit
session `7ee9bd22-898d-4495-a819-41cdb4defe30`) had **zero physical
commands/transmissions**, no verified settings differences and no uncertain or
unresolved writes, but `Restore & finish` failed with
`REFUSED_AUTHORIZATION_INVALID`. The error text was:

> Physical authorization scope remote_on_off is not available/commissioned for
> ARI: Gateway support unavailable: gateway_status_probe_failed:TimeoutError

The gateway status probe timed out briefly; `_physical_authorization_for`
treated that transient probe failure as an invalid/unsupported
`remote_on_off` authorization scope. `restore()` validated authorization
before checking whether any physical restoration was needed, so a
zero-transmission session could not be closed through the normal viewer
workflow. The episode caused **no physical write or transmission**.

## Evidence reviewed

### Session audit records

* `control_audit_events` for audit session `7ee9bd22-...`: session requested
  and continuous acquisition started only; no apply or physical command event.
* `physical_commands`: **zero rows** for the session.
* `physical_audit_events`: original snapshot preserved and one
  `physical_command_refused` restore event (authorization rejected, no
  transmission).
* `control-recovery-snapshots/0c4565ee-....json`: `original_values` equals
  `current_verified_values`; `remote_on_off_used=false`,
  `physical_execution=null`, `uncertain_physical_writes=[]`.
* Session state: no differences, `required=false`, `uncertain_writes=[]`,
  `restoration_verified=null`, last restore status `REFUSED_AUTHORIZATION_INVALID`.
* The stuck session was then safely ended without a write
  (`interactive_control_session_ended`, `ended_preparation_only`,
  `physical_transmission=false`, authorization file removed). The older
  historical `f3beadf8-...` preparation-only audit row was left untouched.

### Gateway status/statistics and logs

Authenticated `/v1/status` and gateway journal since gateway deployment showed
5 failed requests out of ~6,400 requests (not a gateway-wide outage):

| Time (UTC) | Observed client outcome | Gateway journal evidence |
|---|---|---|
| 18:25:11–12 | `dc_bus_voltage` serial response timeout after 1 s; next cycle two `connection_lost` blocks | gateway `address=1740 quantity=1 outcome=failure category=timeout processing_ms=1028.409`; conservative recovery window (`0.1 s`) rejected immediate follow-ups (`recovery_rejections=2`) |
| 18:29:19–23 | `ac` `TransportNetworkTimeoutError` after 4 s | gateway `address=1152 quantity=62 outcome=success processing_ms=168.066` at 18:29:19.725 |
| 18:30:38–42 | `battery` `TransportNetworkTimeoutError` after 4 s | gateway `address=1540 quantity=6 outcome=success processing_ms=44.231` at 18:30:38.851 |
| 18:30:51–54 | `ac` `TransportGatewayBusyError` | gateway `address=1152 quantity=62 outcome=failure category=gateway_busy processing_ms=0.023`; overlapping identity/read request was active (non-blocking `channel_wait_timeout_s=0`) |
| 18:31:06–10 | `load_l3` `TransportNetworkTimeoutError` after 4 s | gateway `address=1308 quantity=1 outcome=success processing_ms=40.202` at 18:31:06.884 |
| 18:31:15–19 | `ac` `TransportNetworkTimeoutError` after 4 s | delayed request reached gateway and hit `gateway_busy` at 18:31:19.236 while a late identity read (`address=1093 quantity=7`) completed at 18:31:19.286 |
| 18:34:20–24 | `ac` `TransportNetworkTimeoutError` after 4 s | gateway `address=1152 quantity=62 outcome=success processing_ms=160.749` at 18:34:20.507 |
| 18:35:40–44 | `dc_bus_voltage` `TransportNetworkTimeoutError` after 4 s; restore then hit gateway status probe timeout | gateway `address=1740 quantity=1 outcome=success processing_ms=43.818` at 18:35:40.848; no gateway request log for the status probe |

Expected maintenance restarts at 18:14:38Z and 18:22:24Z also produced brief
`Connection refused`/`gateway_unavailable` cycles; those were deliberate
gateway deployments, not spontaneous outages.

### Network/transport path

For the 4-second `TransportNetworkTimeoutError` events the gateway had already
completed and logged the exact register/quantity successfully, usually within
40–170 ms. The monitor client timed out waiting for the response on its
persistent SSH tunnel TCP connection. The tunnel connection's TCP state showed
retransmissions/DSACK duplicates/out-of-order packets (`retrans=201`,
`dsack_dups=186`, `rcv_ooopack=33` on the ARI SSH tunnel), and Omarchy's active
interface is Wi-Fi, while direct ICMP showed 0% loss. The evidence points to
intermittent tunnel/TCP packet loss/retransmission stalls delaying request
delivery or responses beyond the monitor's 4 s network timeout, not to gateway
serial rule/configuration failure. The SSH tunnel itself stayed established.

Why this surfaced as intermittent ARI "offline":

* the acquisition worker marks a cycle `partial_failure` when any block fails;
* `network_timeout`, `connection_lost` and `gateway_unavailable` are classified
  as `transport_lost`, which calls `control.mark_offline(...)`, releases the
  transport and reconnects with backoff; a later successful cycle marks
  `online`;
* each reconnect performs reviewed identity reads, which can overlap late
  tunnel-delivered requests and hit the gateway's non-blocking serial lock
  (`gateway_busy`), amplifying a short network stall into a longer cycle;
* actual inverter/RS485 timeout at 18:25:12 (DC-bus register) triggered the
  gateway's conservative recovery rejection for two subsequent blocks.

## Implemented correction

`control/interactive.py` now:

1. Recognizes a **zero-transmission safe-closure session** only when all of:
   no tracked differences, no uncertain writes, no recovery reconciliation,
   `command_count == 0` in both physical/restoration execution state, no
   write-usage flags, and matching audit evidence with no transmitted or
   uncertain physical-command row.
   `restore()` returns `ALREADY_ORIGINAL_NO_WRITE` for that case before
   authorization validation, gateway probing, acquisition gate use or any
   restoration write. `session/end` was already authorization-independent for
   zero-difference/zero-uncertain sessions and now completes under the same
   gateway outage.
2. Separates authorization failures via `_physical_authorization_for_detail`:
   * transient gateway status probe failure (`gateway_capability_status ==
     "probe_failed"`) is classified `gateway_status_unavailable`, not
     `physical_authorization_rejected`;
   * `restore()` returns distinct `REFUSED_GATEWAY_UNAVAILABLE` with
     `error_category=gateway_status_unavailable`, `retryable=true`,
     `transient_gateway_unavailable=true`,
     `restoration_write_attempted=false`, no authorization renewal prompt and a
     message that authorization was not rejected and no write was transmitted;
   * genuinely invalid/expired/out-of-scope authorization remains
     `REFUSED_AUTHORIZATION_INVALID` / `physical_authorization_rejected`;
   * actual restoration write/readback failures retain their existing
     failed/uncertain classifications and `restoration_verified=false`.
3. Keeps protections intact for any session with a physical command attempt,
   physical transmission, changed values or uncertain write: the no-op closure
   is never used; normal authorization, restoration preflight, readback and
   audit enforcement remain in force.
4. UI `Restore & finish` and critical alerts distinguish gateway-deferred
   restoration from authorization expiry and from restoration failure; they do
   not open the restoration-only authorization dialog for a transient gateway
   probe failure.

## Synthetic verification

Targeted suites passed (no full regression repeated):

* `tests/test_unbalanced_support_physical.py` — new zero-transmission
  timeout closure, physical-change timeout refusal/restoration, uncertain-write
  protection, and all existing physical-control tests;
* `tests/test_interactive_control.py` — updated zero-write restore expectation
  to `ALREADY_ORIGINAL_NO_WRITE` (authorization-free, no write);
* `tests/test_multidevice_control.py`, `tests/test_control_recovery.py` — 83
  passed combined;
* browser tests `test_browser_disconnect_and_expired_grant_restore_finish_workflow`
  and `test_remote_on_off_gateway_supported_commissioning_apply_and_restore_browser`
  — 2 passed;
* JS syntax check (`node --check`) and Python `compileall` passed.

## Operational notes / remaining recommendations

* Remote on/off physical commissioning is **postponed** because independent
  local LCD recovery is currently unavailable. The deployed gateway rule
  remains read-only verified only; no physical write was performed.
* The SSH tunnel runs over Omarchy Wi-Fi; a wired interface or improved Wi-Fi
  stability is recommended before relying on long uninterrupted monitoring or
  future compliant physical-control work. Gateway/transport timeouts and
  fail-closed behavior were not loosened.
* The gateway's non-blocking channel lock (`channel_wait_timeout_s=0`) rejects
  overlapping requests rather than queueing; monitor reconnect/identity reads
  can overlap a late delayed request and yield `gateway_busy`. No gateway
  configuration or serial timing change was made in this increment.
* The monitor's offline status is a transient communication-state indicator,
  not evidence of invalid authorization or a failed restoration. Raw failed
  blocks and transport diagnostics remain preserved.

## Addendum (2026-12-21) — Labor gateway/transport incident classification and control-log warning audit

Read-only evidence gathering only: no device write, gateway configuration,
service restart, database change or repository code change was made during
this analysis. Measurement/control audit databases, service journal, gateway
journals on both gateway hosts and kernel journals were inspected read-only.

### Communication/restoration incident classification (2026-12-21 UTC)

Full-day block counters read before the 6 h measurement-retention window
pruned the start of the day were: ARI 194,418 blocks (194,405 success, 13
errors = 0.0067 %); Labor 181,808 blocks (181,773 success, 35 errors =
0.0193 %). The errors separate into distinct layers:

| UTC time | Device / block | Client observation | Gateway evidence | Classification |
|---|---|---|---|---|
| 16:00:01.918 | Labor `ac` 62 regs (`0x0480`) | incomplete response 77 bytes; cycle latency 1.737 s | client incomplete-frame error; next block quarantined (gateway journal starts 17:09 UTC) | RS485/serial truncated response |
| 16:00:20.918 | ARI `state` 1 reg | RTU timeout after 1 s, no bytes | client timeout; next blocks quarantined (gateway journal starts 17:26 UTC) | RS485/device no-response |
| 16:42:01.273 | Labor `ac` | incomplete 124 bytes after 1.040 s | client incomplete-frame error; gateway journal before captured window | RS485/serial truncated response |
| 17:07:40.410 | ARI `load_l1` | RTU timeout 1 s, no bytes after 1.036 s | client timeout; next block quarantined | RS485/device no-response |
| 17:31:43.033 | Labor `load_mask` | RTU timeout 1 s | serial timeout | RS485/device no-response |
| 17:32:43.354 | Labor `ac` | incomplete 124 bytes | serial response deadline | RS485/serial truncated response |
| 17:57:10.042 | ARI `load_l1` | RTU timeout 1 s | serial timeout | RS485/device no-response |
| 18:03:09.260 | Labor `ac` | incomplete 125 bytes | serial response deadline | RS485/serial truncated response |
| 18:53:53.354 | Labor `ac` | incomplete 128 bytes | serial response deadline | RS485/serial truncated response |
| 19:12:48.956 | Labor `ac` | `GatewayUnavailable RemoteDisconnected` | Labor gateway systemd stopped/started at 20:12:48 CET | Planned/observed gateway unit restart; not serial/network fault |
| 19:19:14.348 | Labor `ac` | incomplete 125 bytes | serial response deadline | RS485/serial truncated response |
| 19:23:04.241 | ARI `pv` 6 regs | RTU timeout 1 s | gateway timeout ~1.03 s; next block quarantined | RS485/device no-response |
| 19:32:39.426 (start ~38.40) | ARI `0x1187`/6 read-only request (not in `blocks` table) | three acquisition blocks immediately quarantined (`ac`/`state`/`dc_bus_voltage`) | gateway request `address=4487 quantity=6` failed timeout after 1023 ms; 3 follow-ups `connection_lost` quarantine; recovered 19:32:42.6 | RS485/device no-response on a separate read-only request + quarantine cascade |
| 19:44:19.469 | Labor `ac` | 4 s `TransportNetworkTimeoutError` | gateway completed the delayed request successfully at 19:44:23.905 after ~4.28 s delivery delay; follow-ups hit `gateway_busy` while it ran | Network/SSH-tunnel delivery stall |
| 20:40:23.303 | Labor `ac` | incomplete 123 bytes | serial response deadline | RS485/serial truncated response |
| 20:48:16.128 | Labor `ac`, then `pv` | two consecutive 4 s network timeouts; `battery`/`load_mask` busy | delayed requests reached gateway at ~24.61 s; `ac` processed in 171 ms and succeeded; `pv` delayed ~4.5 s | Network/SSH-tunnel delivery stall + busy cascade |
| 20:48:25.133 | Labor acquisition | stale-telemetry warning | no successful cycle within 10 s of 20:48:14.9; cleared 20:48:42.2 after success | Legitimate consequence of the two failed cycles; not a separate fault |
| 20:48:28.627 | Labor `load_l1` | 4 s network timeout | delayed request processed later; `load_l3`/`internal_mask` busy | Network/SSH-tunnel delivery stall + busy cascade |
| 20:48:32.632 | Labor `load_l2` | 4 s network timeout | delayed request arrived and overlapped; busy cascade | Network/SSH-tunnel delivery stall + busy cascade |
| 21:00:02.967 | Labor `pv` | RTU timeout 1 s | serial timeout; next block quarantined | RS485/device no-response |
| 21:21:00.365 | Labor `ac` | incomplete 124 bytes | serial response deadline | RS485/serial truncated response |

Acquisition-block error-class totals for the day were: ARI — 4 RTU
timeouts + 9 quarantine cascades; Labor — 8 incomplete RTU responses (all on
62-register `ac`; seven of 123–128 bytes of expected 129, plus one 77-byte
event; none had a valid CRC), 2 RTU timeouts, 5 gateway network timeouts,
1 gateway-unavailable (unit restart), 7 gateway-busy cascades and 12
quarantine cascades. ARI had no incomplete frames and no network
timeouts/busy events in acquisition blocks. The independent ARI `0x1187/6`
request timeout above was not stored in the acquisition `blocks` table, so
the table-derived serial-primary rate is ~4/194,418 (0.0021 %) for ARI and
~10/181,808 (0.0055 %) for Labor, with that one additional ARI diagnostic
request timeout; Labor also had the separate network/tunnel class.

**Labor network/tunnel evidence.** The Labor gateway journal shows the
20:48 batch's delayed requests actually arriving after the client timeout:
for example `ac` arrived at 20:48:24.609 and completed successfully in
171.3 ms at 24.780; follow-up requests arriving at 24.68–24.71 returned
`gateway_busy` because the delayed transaction occupied the serial lock.
The same mechanism is visible in occasional successful slow blocks: Labor
`load_l1` at 20:04:34.556 took 3,195 ms while the gateway completed the
request in 41.8 ms at 20:04:37.726 (gateway start ≈37.684, ~3.13 s after
client request); `battery` at 19:52:02.720 took 3,020 ms with 46 ms gateway
processing; `load_l3` at 20:03:22.631 took 2,941 ms with 50.7 ms gateway
processing. The remote gateway hosts are on Wi-Fi (`omarchy` and `toshi`),
and the monitor reaches them through persistent SSH local-forward tunnels;
the evidence is consistent with intermittent tunnel/TCP/Wi-Fi delivery
stalls, not gateway serial processing. Outside the 21:40–21:45 UTC
read-only log-transfer window Labor had 489 successful blocks ≥500 ms
(207 ≥1 s, 11 ≥2 s, maximum 3.195 s), whereas ARI had no block ≥500 ms
outside that window (maximum 461.9 ms, p99 187.2 ms, p99.9 232.3 ms). ARI's
125 slow blocks ≥500 ms occurred entirely within 21:40:24–21:45:03 UTC while
this investigation itself pulled ~72 MB of gateway logs over the same
network (observation bias), and are excluded from the ARI baseline.

**Serial/device evidence.** The 8 Labor incomplete frames are all on the
longest regular read (`0x0480`, 62 registers). The server received 123–128
bytes (all of the 3-byte header and most/all register payload but missing
the final 1–6 bytes) in seven events and only 77 bytes in the early 16:00
event; none had a valid CRC. For the seven events covered by the captured
gateway journal, gateway processing was ~1.01 s and the response reached
the client in ~1.04 s, so they are not the 4 s network class; the early
16:00 event was before the captured journal window (client cycle latency
1.737 s). Kernel journals on both gateway hosts show no USB
disconnect/reset or serial overrun errors during the evening (earlier Labor
USB physical reconnect events were 11:39–12:23 CET, during commissioning).
No second master/bus contention capture exists, so the static evidence cannot
distinguish inverter-side FAE truncation, RS485/line integrity, or adapter
receive timing; no configuration/timeout change is justified without that
capture, and the client's conservative recovery/quarantine behavior is
working as designed.

**Stale telemetry.** The 20:48:25 warning is legitimate: the last successful
Labor cycle before the fault completed at ~20:48:14.9, and the 10 s
no-success threshold crossed at 20:48:25.1 after the two 4 s network stalls.
It cleared after the first successful cycle at 20:48:42.2. It must not be
suppressed; the underlying cause is the transport stall.

### Control restoration/session audit verification (read-only)

Read-only hash-chain verification returned `True` for both control and
physical chains on all three 2026-12-21 sessions:

* ARI `70aa7bcd-add4-4af8-989e-1bd5d4467cbf`: 8 physical commands, all
  `physical_transmission=1`, all immediate `readback.match=true`;
  `physical_restoration_sequence_completed` has
  `restoration_verified=true`, status
  `PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED`, completed steps
  `passive_schedule` and `operating_mode` both physical and readback
  verified; session status `ended_after_physical_restoration`.
* Labor `ac5fcfdc-ad78-4a74-b34c-5a522692c0c8`: 7 physical commands, all
  transmitted/readback-matched; restoration verified the same way;
  `ended_after_physical_restoration`.
* Labor failed preflight session `78ad54ca-9833-4e87-bb11-792147933f0a`:
  0 physical commands, both chains valid, apply refused with the new
  capability-specific blocker reasons; restore returned
  `ALREADY_ORIGINAL_NO_WRITE` with no write.

However, two operator-facing classification/wording defects were found:

1. **False `command_readback_unverified` WARNING on successfully verified
   software apply/restore events.** System Log/Activity maps every
   `interactive_control_apply_requested` and
   `interactive_control_restore_requested` event whose result is `verified`
   (including `result_classification=verified_readback` events and the
   zero-write `ALREADY_ORIGINAL_NO_WRITE` restore) to `WARNING` event type
   `command_readback_unverified`
   (`validation_status=verified_without_readback_match`) unless a readback
   match is present on the event. The verified apply/restore payloads carry
   `result_classification=verified_readback` (and summary text
   `physical_transmission=True`, while their top-level
   `physical_transmission` field is `false`); the corresponding independent
   `physical_commands` rows (8 ARI, 7 Labor) all have
   `physical_transmission=1` and `readback.match=true`. The mapper
   (`control/system_log.py` `_map_activity_event`) looks only for
   `details.verification_record.readback_match` or event-level
   `readback_match`; `_control_event` leaves `readback_match` null for these
   payloads and `_control_result` already classifies them as `verified`.
   This produced a spurious WARNING at 20:44:58.994 UTC for ARI restoration
   immediately followed by SUCCESS `restoration_verified` at 20:44:59.000,
   and similarly for all 11 successful apply events (Labor 5, ARI 6), the
   Labor verified restore, and the Labor zero-write restore. The failed
   Labor preflight apply (`software_refusal`/rejected) is instead mapped as
   an error `command_rejected`, not this false warning. This is a
   display/mapping defect, not a failed readback or communication problem.
   Correcting it should use the verified-readback classification/physical
   command evidence while keeping warnings for genuinely
   missing/mismatched readback; it was not changed in this read-only
   investigation.
2. **Session-ended wording is misleading after physical writes.**
   `interactive_control_session_ended` is `INFO` (not a warning) and its
   summary says `"Interactive control session ended; no physical command
   transmitted"` for sessions that did transmit 8 (ARI) / 7 (Labor) physical
   commands; the message is true only for the event itself (it did not
   transmit), not for the session. Also `control_sessions.physical_transmission`
   is forced to `0` by the schema constraint and must not be used as
   evidence of zero-transmission sessions; the authoritative count is
   `physical_commands` rows/hashes. Reword the lifecycle message (e.g.
   "session ended after verified restoration; this event transmitted no
   command") in a separate approved change.

### Recommendations (targeted, no production change now)

1. Treat Labor's separate failure classes separately: (a) transport/tunnel
   stalls — investigate Wi-Fi/SSH path or use wired connectivity before
   increasing any timeout; keep the 4 s bound and gateway recovery semantics;
   (b) long-frame incomplete RTU responses — if recurrence/impact grows,
   arrange an isolated passive RS485 capture at the Labor bus to distinguish
   inverter/FAE truncation, bus integrity/contention and adapter receive
   behavior; do not add a second master.
2. Keep the stale-telemetry warning and quarantine protections intact; they
   correctly reported consequences without fabricating data.
3. Fix only the System Log readback-warning mapping and the session-ended
   wording in a separate software change with focused tests; verify the
   physical audit chain/readback evidence remains authoritative.

### Implementation status of the audit-display correction (separate, undeployed)

The two verified display/mapping defects above were corrected only in the
working tree, with no deployment, restart, schema migration or production
change:

* `src/ari_sofar/control/system_log.py` (`_map_activity_event`) now treats
  `result_classification=verified_readback` and verified zero-write
  `ALREADY_ORIGINAL_NO_WRITE` restore events as success (`command_verified` /
  `restoration_verified`) instead of emitting a false
  `command_readback_unverified` WARNING, while still warning for genuinely
  missing or explicitly mismatched readback. Historical session-ended
  summaries containing the old "no physical command transmitted" wording are
  displayed as "this event transmitted no command".
* `src/ari_sofar/control/activity.py` applies the same legacy session-end
  display normalization without modifying immutable audit payloads.
* `src/ari_sofar/control/interactive.py` emits the clarified session-end
  wording and records `result_classification` on the zero-write restore
  event. `control_sessions.physical_transmission` remains schema-forced to
  0 for the software layer and is still not evidence of zero session
  transmission; authoritative physical-command rows/chains remain unchanged.
* Focused tests added in `tests/test_system_log.py`,
  `tests/test_activity_log.py` and `tests/test_interactive_control.py`;
  targeted run `tests/test_system_log.py tests/test_activity_log.py
  tests/test_activity_log_browser.py tests/test_system_log_browser.py
  tests/test_interactive_control.py` passed (25 passed). No full regression
  suite, production restart or deployment was performed for this research
  change.

**Related technical cross-reference (2026-12-22).** The read-only firmware
completion addendum — including correction of the V112 CHINT/PCC field map
and `0x1069` bias path — is in
[§9.16 of the internal power regulation report](ari-labor-internal-power-regulation-dc-bus.md#916-completion-addendum-arm-0x20-protocol-routes-corrected-v112-pcc-mapping-p1c26-low-power-branches-and-preserved-target-replay-2026-12-22).
It does not change the zero-write/session-closure findings or the pending
uncommitted System Log code correction described above; no device or
production action was taken.
