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
