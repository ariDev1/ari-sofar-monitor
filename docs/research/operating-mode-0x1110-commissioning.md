# Operating-mode 0x1110 physical command readiness

Status: 2026-12-17, branch `research/external-energy-management`. The exact
restricted physical command path for register `0x1110` (FC16, width 1, values
`{0, 3}`) is implemented, tested and now deployed under separate explicit owner
deployment authorization. **No physical Modbus write, authorization file
creation or Labor change was performed.** The Omarchy gateway was restarted
with exact `0x1038` and `0x1110` command rules and the monitor service was
restarted; both installations continue acquiring measurements and read-only
command readback of `0x1110` returned `[0]`.

## 1. Exact command policy

* Target: ARI `inverter_home`, `HYD 10KTL-3PH`, firmware `V120005`, protocol
  `01.36`, gateway channel `inverter_1`, slave `1`, existing serial owner and
  authenticated command token.
* Register: `0x1110/1` Energy_Storage_Mode_Control.
* Function/width: FC16, one register.
* Allowed values: `0` Self-use, `3` Passive. Original captured mode `0`;
  proposed mode `3`; restoration mode `0`.
* Gateway command configuration accepts exact reviewed rules only:
  `0x1038/1 FC16 {0,1}` and/or `0x1110/1 FC16 {0,3}` (legacy single-rule
  config remains accepted). No other register, width, function code or value
  is representable.
* The viewer authorization file retains its short-lived owner-only schema;
  `allowed_register_address` and `allowed_values` must be either exact
  `0x1038`/`[0,1]` or exact `0x1110`/`[0,3]`. A `0x1110` authorization cannot
  execute `0x1038` and vice versa. No automatic retries; every write is
  preceded by a fresh exact-register FC03 readback and followed immediately by
  exact-register FC03 readback under the existing single-owner gate.

Example deployed gateway command section (tokens/endpoints remain private):

```toml
[command]
token_file = "<owner-only-write-token>"
channel = "inverter_1"
slave_id = 1
device_id = "inverter_home"
firmware = "V120005"
protocol_version = "01.36"
expected_serial_path = "<exact persistent /dev/serial/by-id/... channel path>"

[[command.rules]]
register_address = 0x1038
width = 1
function_code = 16
allowed_values = [0, 1]

[[command.rules]]
register_address = 0x1110
width = 1
function_code = 16
allowed_values = [0, 3]
```

## 2. Transition prerequisites resolved for this operation

These are the command-specific requirements for the single `0x1110` write;
the rejected `0x1038` installer-configuration write and Passive block write
width/grouping are **not** prerequisites.

| Area | Finding / implemented requirement |
|---|---|
| Capability | Remote1 mask `0x1100/4 = 0x000FFFFFFFFF0FFF` declares `0x1110` supported; Remote3 mask `0x1180/4 = 0x000003FFFFFFFFFF` declares the stored timeout/scheduling registers supported. Both are required by preflight. |
| Current mode | ARI reads `0x1110 = [0]` Self-use; preflight requires captured original `0`/proposed `3` or inverse `3`/`0`, and for apply the fresh frame mode must match the captured original. Any other proposed parameter change is refused. |
| Stored schedule | Fresh persisted physical readbacks currently read `Gdes/Blo/Bup = 0/0/0 W`, `Allowed feed-in/Allowed grid import = 0/0 W`, `timeout/action = 0/0`. These values are captured and required fresh (`<=60 s`) by preflight; missing/stale readback blocks. **Zero is not treated as electrically neutral:** `Gdes=0` targets zero grid exchange, `Blo=Bup=0` gives a zero-watt battery charge/discharge window, and zero `0x118D/0x118F` bounds have conflicting sign/scope semantics that may constrain grid exchange. Entering Passive can therefore stop autonomous charging/PV export rather than preserve Self-use behavior. |
| Timeout / fallback | `timeout=0` disables the Passive watchdog; there is **no automatic standby or previous-mode fallback** on communication loss. Action `0` is inert while timeout is disabled. Preflight returns this explicitly in `timeout_fallback_restoration` and warns on entry. |
| Restoration | Restoration is the exact inverse FC16 `0x1110 -> 0` under the same short-lived authorization/gateway path, immediately followed by readback `[0]`. It is manual because the timeout is disabled and is **not** an independent electrical shutdown. |
| BMS / electrical protections | Preflight requires fresh PCC/load/battery/PV/DC-bus/state measurements, operating state `2` on-grid, complete supported fault words with no active/unknown bits, and BMS protection words `[0,0]` with no set protection bits. Unresolved BMS alarm bit 28 is preserved as a warning, not treated as an unconditional charging prohibition; zero stored Passive bounds are not validated BMS charge/discharge permission. `0x1038=1` is left unchanged. |
| Safety boundaries | Delta capacitors remain permanently connected. At that earlier ARI commissioning increment Labor was forbidden and untouched; the 2026-12-21 equal-access correction supersedes that permanent restriction with independent Labor commissioning/gateway preparation. No unrestricted write endpoint, selector write, protection override, or automatic retry exists. |

## 3. Read-only preflight result

Read-only evaluation at `2026-12-17T09:09:44Z` using the existing persisted
production evidence and fresh frame (the in-memory scope-check authorization
below is a local diagnostic object, **not** a file or physical authorization):

* `0x1110` current raw `[0]` = Self-use; masks valid/supporting; schedule
  readbacks fresh zeros; timeout/action `0/0`; state `2`; faults/protection
  clean; measurements control-fresh.
* Evaluating with an in-memory authorization scope `0x1110 {0,3}` returned
  `READY_FOR_EXPLICIT_PHYSICAL_COMMAND` with no blockers.
* Without an authorization file the same preflight returns `BLOCKED` with
  `physical_authorization_missing`.
* Warnings preserved: `passive_mode_stored_schedule_not_assumed_neutral`,
  `passive_zero_schedule_not_electrically_neutral`,
  `passive_timeout_disabled_no_automatic_fallback`,
  `bms_alarm_bits_unresolved`.

## 4. Exact outstanding prerequisites before any physical write

1. **Deployment (completed 2026-12-17):** the Omarchy gateway source/config
   was updated with exact reviewed rules `0x1038/1 FC16 {0,1}` and
   `0x1110/1 FC16 {0,3}` (private config/source backup retained) and restarted;
   the monitor service was restarted. Gateway status reports both rules; the
   command readback endpoint physically read `0x1110 = [0]`; viewer state
   exposes `0x1110 {0,3}`; ARI and Labor cycles continue advancing.
2. **Separate explicit operator authorization:** after deployment and
   read-only viewer preflight, create the short-lived owner-only file (default
   `~/.config/ari-sofar-monitor/physical-command-authorization.json`, mode
   `0600`, absent now) with exact scope `allowed_register_address = 4368`
   (`0x1110`), `allowed_values = [0, 3]`, `function_code = 16`, exact ARI
   identity/channel/endpoint/serial/token path, bounded timestamps
   (`<=900 s`), bounded `max_commands`/`max_session_duration_s`, and
   `operator_on_site`, `independent_shutdown_ready`,
   `explicit_write_authorization` all `true`.
3. **Supervised viewer sequence:** operator opens ARI → EMS workspace →
   Interactive physical control, requests a session, selects `3 · Passive`,
   reviews the exact single FC16 `0x1110/1` raw `[3]` candidate, applies once,
   verifies readback `[3]`, observes the electrical response, then uses
   Restore original configuration to send exact inverse `0x1110/1` raw `[0]`
   and verifies readback `[0]`. Independent electrical shutdown remains ready;
   no retry is automatic.

## 5. Verification performed

Synthetic/offline tests cover: exact gateway config parsing for `0x1110 {0,3}`
and combined rules, rejection of other addresses/widths/FC/values and duplicate
rules, command endpoints with separate tokens/readback/old-value validation,
viewer `0x1110` authorization scope, review/apply/restore with readback and
hash-chained audit, refusal of unsupported mode `4` and mixed changes, and
preflight reporting of non-neutral zero stored schedule/timeout/restoration
conditions. Existing `0x1038`, interactive, browser, gateway and remote RTU
tests remain passing.
