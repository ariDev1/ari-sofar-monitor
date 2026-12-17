# Signed AC LOAD acquisition and restricted Unbalanced Support commissioning

Status: 2026-12-17, branch `research/external-energy-management`. The signed
AC LOAD/EPS acquisition and restricted ARI-only FC16 command gateway are
implemented and deployed. After separate explicit owner authorization, one
supervised FC16 write attempt (`0x1038` 1 -> 0) was transmitted; the device
rejected it with Modbus exception code 0x04 (server device failure). No
configuration value changed, the fresh readback remained `1`, no restoration
write was needed, the authorization was revoked, and no retry or additional
register write was performed.

## 1. Signed AC LOAD/EPS acquisition

Reviewed definitions (SOFAR 2021 PDF, V1.22 sheet 3, V1.41/V1.43 AC LOAD active
power): `0x0504/1` total and `0x050C/1`, `0x0514/1`, `0x051C/1` phases, all
signed I16 ×0.01 kW = 10 W/LSB, load consumption positive / feedback negative,
RO. Capability mask is `0x0500/4`. Scaling/firmware applicability is documented
in the reviewed protocol sources; local physical sign validation remains
unvalidated and is preserved as `sign_status=unvalidated_preserved`.

* New immutable catalogue `registers/sofar_hyd_g3_v06.toml` (version `0.6.0`)
  extends v0.5.0 and adds only these four definitions; production ARI and Labor
  configs select it. Nested catalogue inheritance is now bounded and cycle
  checked.
* Acquisition reads essentials unchanged, then reads `0x0500/4` first. Each of
  the four LOAD addresses is requested only when the mask self bits are set and
  that exact bit is supported. Mask failure/clear self-bits request no LOAD
  registers. Raw mask and raw LOAD words are stored before decoding.
* Normalized fields `load_active_power_total_w`, `load_l1_active_power_w`,
  `load_l2_active_power_w`, `load_l3_active_power_w` preserve the signed value
  (no inversion), feed live electrical response/control panel columns, and are
  stored historically. Mask-declared unsupported LOAD fields are exposed as
  explicit `unsupported`/unavailable, never zero or fabricated.
* Gateway read allowlist deployed on Omarchy adds exactly the five authorized
  read intervals `0x0500/4`, `0x0504/1`, `0x050C/1`, `0x0514/1`, `0x051C/1`
  for channel `inverter_1` (slave 1). Existing intervals are unchanged.

Deployment verification (2026-12-17 08:19–08:20 UTC): gateway valid and active
with 33 read intervals; both ARI and Labor produced fresh `catalogue_version
0.6.0` cycles with successful `load_mask` and all four signed LOAD rows. One
ARI verification cycle reported total 180 W (L1 60 W, L2 10 W, L3 110 W) and a
later preflight snapshot total 170 W (L1 50 W, L2 0 W, L3 120 W); Labor reported
200 W (60/80/60 W). Raw retained mask words were `[0, 1, 7453, 7327]` (ARI)
and `[0, 0, 7196, 7327]` (Labor), with the reviewed self-bit/address mapping.

## 2. Restricted physical command gateway and viewer authorization

The existing Omarchy gateway process remains the single serial owner. Source
was updated with restricted FC16 write support and a new optional `[command]`
configuration; private backup
`~/.config/ari-sofar-gateway/gateway.toml.load-commissioning-bak` was preserved
outside Git.

* Separate owner-only write credential `~/.config/ari-sofar-gateway/command_token`
  (`0600`), copied privately to the monitor host at the same path. The read
  token is rejected on command endpoints; the write token is rejected on the
  read endpoint. Tokens are never logged or placed in tracked files.
* Exact command config: channel `inverter_1`, slave 1, device `inverter_home`,
  firmware `V120005`, protocol `01.36`, exact persistent serial path, register
  `0x1038`, width 1, FC16 only, value allowlist `{0, 1}`. All other
  addresses/widths/function codes/values/identities/channels are rejected
  before serial transmission.
* Endpoints `POST /v1/command/readback` and `POST /v1/command/write` reuse the
  existing channel lock/transport/quarantine/no-retry path and exact command
  register for immediate FC03 readback. Writes use request-id duplicate caching
  and a one-time nonce replay guard. No broadcasts, scans, writes to other
  registers, FC06, or automatic retries exist.
* The viewer keeps the existing session/propose/review/apply/restore panel and
  adds an owner-only short-lived authorization file contract (default
  `~/.config/ari-sofar-monitor/physical-command-authorization.json`, `0600`,
  absent until explicit confirmation). It binds exact ARI identity, channel,
  endpoint, serial path, token file, register/value scope, timestamps,
  max commands/session duration and explicit operator-on-site /
  independent-electrical-shutdown-ready confirmations.
* Apply/restore can execute only the exact `0x1038 {0,1}` change with all
  other parameters unchanged. Acquisition is briefly paused and drained before
  fresh pre-write readback/write, then resumed in `finally`. Other commands
  remain prepared-only/refused. Physical audit events/commands are recorded in
  additive hash-chained tables separately from the simulated audit tables, with
  truthful `physical_transmission` flags.

## 3. First physical command proposal (awaiting explicit confirmation)

| Field | Value |
|---|---|
| Target | ARI `inverter_home`, `HYD 10KTL-3PH`, `V120005`, protocol `01.36`, gateway channel `inverter_1`, slave 1 |
| Operation | Single-word FC16 (`0x10`) write followed by immediate FC03 readback |
| Register | `0x1038/1` Unbalanced Support (U16: 0 disabled, 1 enabled) |
| Current fresh readback | `1` enabled (gateway command readback verified 2026-12-17), matching persisted original `[1]` |
| Proposed value | `0` disabled |
| Evidence | 2021 PDF Basic Configuration `0x1038`; V1.22 row 527; V1.41/V1.43 section 4.1; manual V13.2 §3.5.7/§7.4.3 item 11; `config_basic_mask` supported on ARI (raw `[16895,25598,30,65535]`); Parallel Control `0x1035=0` readback confirmed |
| Command-specific preflight | `READY_FOR_EXPLICIT_PHYSICAL_COMMAND` in read-only preview: fresh LOAD/PCC/inverter/battery/PV/DC-bus/operating-state measurements, operating state 2 (on-grid), mode 0 self-use, complete supported fault words read zero, BMS protection words `[0,0]`, 0x0500 LOAD mask and all LOAD values fresh. Warning preserved: BMS alarm raw word bit 28 is set with unresolved meaning (not an unconditional charging prohibition; this command does not alter charging permission). |
| Expected electrical response | Unbalanced Support per-phase current/local-load response may change under unbalanced AC load/PCC conditions; LOAD/PCC/inverter AC/battery/PV/DC-bus measurements are captured before/after. Exact magnitude/behavior is not guaranteed by documentation. |
| Required authorization | Separate short-lived owner-only authorization file containing `explicit_write_authorization=true`, `operator_on_site=true`, `independent_shutdown_ready=true`, exact scope/timestamps; separate gateway write token; explicit separate owner confirmation before file creation/transmission. |
| Abort conditions | Invalid/expired authorization or missing operator/shutdown confirmations; any other proposed parameter change; pre-write fresh `0x1038` readback mismatch; missing/unsupported mask or Parallel Control != 0; active/unmapped fault bit or BMS protection bit; stale/missing required measurement or state != 2; gateway busy/unavailable/timeout or uncertain write outcome; post-write readback mismatch. No automatic retry. |
| Restoration | Restoration is the exact inverse FC16 `0x1038: 1` with immediate readback `[1]`, using the same authorization/gateway path and captured original snapshot; execute under the same supervised sequence. Software restoration is not a substitute for independent electrical shutdown. |

Current state: gateway and LOAD acquisition are deployed and verified; the
temporary monitor authorization file was removed after the supervised sequence
(`physical_write_authorized=false`), so no further physical write can transmit.

## 4. Tests and verification added

* `tests/test_load_acquisition.py`: v06 additive catalogue; signed LOAD decode
  and raw storage; mask gating (supported only, mask failure/invalid self-bits,
  unsupported unavailable); live adapter and historical series; normalizer sign.
* `tests/test_unbalanced_support_physical.py`: exact gateway config validation;
  separate token enforcement both directions; exact allowlist/identity/value
  rejection; FC16 request/response and immediate readback; duplicate request-id
  cache; nonce replay rejection; viewer authorized exact command apply/restore
  with audit/readback and LOAD electrical snapshots; refusal when other
  parameters change; refusal without authorization.
* Existing focused control/gateway/communication/browser tests rerun; full
  regression run recorded separately in the final report.


## 5. Supervised physical attempt and verified outcome (2026-12-17 UTC)

The owner supplied separate explicit authorization for the exact supervised
sequence (original `1`, experimental `0`, restoration `1`, qualified operator
on site, independent electrical shutdown available) and no other register
writes. A short-lived owner-only authorization file (`0600`, ~8 min validity,
4-command/300 s bounds) was created; after the sequence it was deleted.

Before transmission, the command-specific read-only preflight was
`READY_FOR_EXPLICIT_PHYSICAL_COMMAND` and the gateway fresh command readback was
`raw_words=[1]`. Session snapshot integrity was captured; the only proposed
change was `unbalanced_support: 0`; review showed `authorized_review_available`
with only `prepare_unbalanced_support_mode` executable (FC16, `0x1038/1`,
`raw_encoded_words=[0]`).

Executed through the deployed viewer (`POST .../control/apply`):

* Request frame (FC16, slave 1, address `0x1038`, one word `0x0000`):
  `01 10 10 38 00 01 02 00 00 B3 29`.
* Device response: `01 90 04 4D C3` — Modbus exception function `0x90`,
  exception code `0x04` (server device failure).
* Outcome: `PHYSICAL_WRITE_FAILED`, `write_acknowledged=false`,
  `applied=false`, `physical_transmission=true` (the request bytes were
  transmitted), `outcome=modbus_exception`; no automatic retry was performed.
* Gateway counters after the sequence confirmed `command_write_requests=1`,
  `command_write_acknowledged=0`, `command_write_failed=1`; no second write
  was transmitted.
* Electrical baseline around the attempt (ARI, mode 0 Self-use, state 2
  on-grid): LOAD total 170 W (L1 50 W, L2 20 W, L3 100 W); PCC total −60 W;
  inverter AC total 60 W; battery +40 W (403.9 V, 0.11 A, SOC 47%); PV 200 W;
  DC bus 674.4 V. Post-attempt observation (08:46:36–08:46:50 UTC) showed LOAD
  total steady at 170 W, state 2, mode 0, PV ~200–210 W; PCC/inverter/battery
  varied within the pre-existing operating fluctuation while no write was
  applied. No configuration change was observed.
* Restoration check through the viewer (`POST .../control/restore`) returned
  `ALREADY_ORIGINAL_NO_WRITE` after a fresh gateway readback `[1]`; no
  restoration write was transmitted because the captured original value was
  already intact. The session was ended and authorization removed; viewer state
  returned `physical_write_authorized=false`, `physical_control_locked=true`.
* Audit: control and physical hash chains both verified; the physical command
  row records truthful `physical_transmission=true`,
  `execution_classification=physical_inverter_commissioning`,
  `error_category=modbus_exception`, `modbus_exception_code=4`, raw
  request/response hex, preflight status/warning and electrical snapshots.
  Physical events record preparation and failed completion; no retry event.
* Labor remained active and unchanged (fresh catalogue v0.6.0 cycles with
  successful LOAD measurements); Self-use mode remained 0 on ARI; delta
  capacitors were not touched.

The device rejection establishes that V120005/01.36 did **not** accept this
FC16 write attempt; the previously unverified command semantics/write
acquisition remain unresolved. No additional write attempts are authorized.

Follow-up read-only analysis of the rejection hypotheses, the distinct
volatile `0x1105–0x110B` power-control block and the signed LOAD/battery/PV
correlation is in
[unbalanced-support-rejection-power-control-and-signed-load-analysis](unbalanced-support-rejection-power-control-and-signed-load-analysis.md).
