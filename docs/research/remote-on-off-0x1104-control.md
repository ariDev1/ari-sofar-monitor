# Remote on/off control `0x1104/1` — software implementation, evidence and blockers

Status: 2026-12-19, branch `research/external-energy-management`. The reviewed
single-word remote on/off control path is implemented, and the reviewed
read-only acquisition interval plus exact FC16 `0x1104/1 {0,1}` gateway rule
and matching gateway source patch are deployed. On 2026-12-19 the supervised
ARI Self-use commissioning session `90fd69d8-8db6-4225-b5bb-5f31e8318bfa`
verified `1→0→1` with acknowledged FC16 writes, immediate FC03 readbacks,
RS485 availability during shutdown, expected fault 162 `RemoteShutdown` only
while stopped and cleared after restore, return to grid-connected state `2`,
and exact restoration with no unresolved restoration. The control is now
device-bound physically commissioned for ARI `inverter_home` `V120005`/`01.36`
Self-use and exposed with normal Inverter AC controls; explicit
`remote_on_off` opt-in authorization remains required, and Labor/other
modes/devices remain fail-closed. It is never electrical isolation. See
[commissioning plan section 6](remote-on-off-0x1104-commissioning-plan.md#6-completed-ari-commissioning-evidence-2026-12-19-read-only-audit-review).

## 1. Manufacturer and local evidence

| Item | Evidence |
|---|---|
| Address / type | `0x1104`, single U16 holding register, `Remote_On_Off_Control` (V1.22 row 610; 2021-10-14 PDF row 1104) |
| Enum | `0 = power off`, `1 = power on`; documented in 2021 PDF and V1.22 workbook and listed in newer remote-control tables |
| Local readback | Physically read `[1]` (`power on`) on both ARI (`V120005`/`01.36`) and Labor (`V112351`/`01.08`) during the 2026-12-16 read-only research run. On 2026-12-18 the reviewed read-only candidate10 `remote_on_off` plan and the exact `0x1104/1` gateway read interval were deployed; fresh ARI persisted acquisition read raw `[1]` (`power_on`) at `18:16:51Z` and again post-write-rule at `18:23:28Z`, with capability mask `0x000FFFFFFFFF0FFF` supporting offset 4. Labor remained candidate8/read-only during that earlier increment and did not acquire `0x1104` then; the 2026-12-21 equal-access correction supersedes the permanent Labor read-only restriction with independent operator commissioning and gateway preparation, without transmitting writes or inheriting ARI evidence. Fresh preflight acquisition and immediate pre-write readback remain mandatory before any command. |
| Capability mask | `remote1_mask` `0x1100–0x1103` = `0x000FFFFFFFFF0FFF` on both devices; offset 4 (`0x1104`) is declared supported |
| Write note conflict | V1.22 row 610 prints write address `0x10A5`; this is inconsistent with the readable/documented `0x1104` and is treated as an apparent documentation typo, not an alternate write target. No `0x10A5` access is implemented. |
| Unverified items | V120005/01.36 FC16 single-word acceptance, exact grouping expectations, interaction/priority with Passive scheduling, feed-in limitation, real-time `0x1105/5` regulation, BMS limits and recovery after power-off are unverified locally |
| Safety boundary | This is an **operational power on/off control**, not electrical isolation, a protection setting or an independent shutdown device. Manual/grid-code protections and battery BMS limits are not modified. |

The `0x1104` implementation is therefore narrower than the remaining
conflicting mechanisms: its scalar type, enum and readable address are
consistent across revisions, while write acceptance and electrical/recovery
behaviour require supervised verification.

## 2. Software mechanism implemented

The new command scope is `remote_on_off`, register `0x1104`, width `1`, FC16,
allowed values exact `{0, 1}`. It is wired through the existing restricted
control architecture rather than a parallel interface:

* **Command module** (`command/unbalanced_support.py`): exact scope parser,
  value validator, persisted-readback parser, command-specific preflight,
  plan builder, gateway client scope support and restoration-only binding.
* **Capabilities** (`control/capabilities.py`, `control/operating_modes.py`):
  device/firmware-bound command and function entry; Self-use applicability is
  marked verified while Passive/other modes fail closed; physical commissioning
  remains false until supervised evidence exists. A deployed exact
  `0x1104/1 {0,1}` gateway rule is required before availability.
* **Authorization** (`control/interactive.py`): explicit opt-in request field
  `remote_on_off`, ignored by default and rejected on restoration-only
  requests. When the deployed gateway rule and firmware profile are present,
  opt-in adds only the exact `0x1104/1 {0,1}` scope; default and legacy
  authorizations remain unchanged. Restoration-only renewal adds the scope only
  when the captured session actually used remote on/off.
* **Preflight**: requires exact authorization/identity/current grant, only
  `remote_on_off` changed, `remote1_mask` support, persisted/fresh pre-write
  `0x1104` readback, verified Self-use mode for apply, on-grid state `2`,
  control-fresh required electrical evidence, complete fault-word coverage
  with no active/unmapped bits, and no BMS protection-word bits. Existing
  unresolved BMS alarm bit 28 remains a warning; protections are not weakened.
  Preflight explicitly warns that the command is not electrical isolation and
  that power-off recovery/interactions are unverified.
* **Execution/readback**: one atomic FC16 single-word `0x1104` write followed
  by immediate FC03 readback; exact match is required. The verified readback
  is persisted as auxiliary evidence (`remote_on_off_control`), exposed in the
  control state and captured in the hash-chained physical audit with the same
  verification/timing record format as other commands. No automatic retry is
  performed.
* **Restoration/recovery**: exact captured original value is restored. Ordered
  restoration is prepared as remote power block (`0x1105/5`) → feed-in
  limitation (`0x1023/2`) → remote on/off (`0x1104/1`) → Passive schedule/mode
  → Unbalanced Support where present; the order for the new command is a
  software plan only and requires physical verification. Restoring original
  power-on `0x1104=1` from a verified operational stop `0x1104=0` does not
  require grid-connected state `2` (an apply-time precondition); all other
  authorization, mask, readback, freshness, fault and BMS protections remain.
  Only documented `RemoteShutdown` fault 162 is excluded from the restore
  blocker for that specific stopped-state restore; any other active/unmapped
  fault or BMS protection bit still blocks. Uncertain-write reconciliation
  decodes fresh `0x1104` readback, and standalone recovery
  (`command/recovery.py`) supports exact `0x1104` restoration bound to the
  captured session and authorization without requiring unrelated unchanged
  schedule/mode preflights while recovering from a remote stop.
* **Gateway rule deployed**: `gateway/config.py` accepts exact
  `(0x1104, 1, 16)` with `allowed_values = [0, 1]`, rejects other widths or
  values and advertises the rule to capability negotiation. On
  2026-12-18T18:22:24Z the exact rule and matching source patch were deployed
  on Omarchy with backups, checksums, staged validation and rollback script in
  `~/.config/ari-sofar-gateway/remote-on-off-write-deploy-20261218T182224Z/`.
  Authenticated `/v1/status` verified exactly 6 command rules (all five prior
  rules preserved plus exact `0x1104/1 {0,1}`), 35 read intervals, unchanged
  serial/auth/channel ownership and no quarantine. The monitor reports
  `gateway_capability_available = true`, `gateway_capability_status =
  verified_supported`, and explicit `remote_on_off` opt-in
  `available = true`/`offered = true`.
* **UI**: a compact **Remote on/off (0x1104/1)** block lives inside the
  collapsed **Commissioning** section, never in normal AC regulation. It shows
  fresh power state, gateway/physical-commissioning status and the “not
  electrical isolation” warning. Authorization opt-in is offered because the
  backend reports exact gateway support; the control remains uncommissioned
  until supervised physical verification.

## 3. Synthetic verification

Focused tests cover exact scope/codec validation, gateway config rule
validation and capability matching, missing-gateway refusal before
authorization, explicit opt-in authorization and restoration-only renewal,
Self-use apply/readback/persisted evidence/audit, Passive-mode refusal,
exact restoration and standalone recovery, plus a simulated-hardware gateway
FC16 write + immediate FC03 readback path. Browser tests verify the collapsed
Commissioning placement and disabled missing-gateway state, and a supported
gateway path through apply/restore with zero registry writes to Labor.

All new execution remains synthetic/offline verified only.

## 4. Remaining blockers and next supervised commissioning requirements

See [remote on/off 0x1104 commissioning readiness and deployment plan](remote-on-off-0x1104-commissioning-plan.md)
for fresh read-only acquisition results, the stopped-state restoration review,
the prepared gateway source/config diff with backup/rollback procedure, and the
concise supervised operator procedure.

1. **Gateway write rule deployed and verified read-only**: production Omarchy
   gateway was read-only verified after deployment with exactly 6 command
   rules including exact `register_address = 0x1104`, `width = 1`,
   `function_code = 16`, `allowed_values = [0, 1]`, 35 read intervals, all
   prior rules/serial/auth/ownership preserved, no quarantine. Backups,
   diffs, checksums and `rollback.sh` are in
   `~/.config/ari-sofar-gateway/remote-on-off-write-deploy-20261218T182224Z/`.
   The control remains uncommissioned; do not add broad permissions or a
   generic write route.
2. **Fresh physical readback `[1]` (power on)** is persisted for ARI through
   the deployed candidate10 `remote_on_off` plan and exact read-only
   `0x1104/1` gateway interval (latest verified `2026-12-18T18:23:28Z`).
   Confirm freshness and no external change immediately before any supervised
   command; without a fresh original readback the proposal/restoration path
   correctly refuses to invent one.
3. **Confirm write acceptance/grouping**: V120005/01.36 single-word FC16
   acceptance and the V1.22 `0x10A5` typo remain to be demonstrated by one
   supervised write with immediate readback. Start with the original value
   `[1]` and target `[0]` (power off), verify exact `[0]` readback, observe
   inverter/PCC/battery/PV/DC-bus/fault/BMS behaviour, then restore exact
   original `[1]` and verify readback; no automatic retry.
4. **Treat power-off as an operational stop only**: keep independent electrical
   shutdown ready, do not rely on `0x1104=0` for isolation, do not change
   grid-code/protection settings, and stop on any unexpected state, fault, BMS,
   meter or recovery behaviour.
5. **Resolve interaction/priority questions** with Passive scheduling,
   feed-in limitation, `0x1105/5` active/reactive regulation and BMS limits
   before enabling in other modes or relying on recovery after power-off.

## 5. Remaining mechanism inventory after this increment

| Mechanism | Current evidence / software state | Remaining blocker |
|---|---|---|
| Remote on/off `0x1104/1` | **Implemented/gated and physically commissioned (ARI Self-use 2026-12-19)**; read-only gateway interval, candidate10 acquisition and exact `0x1104/1 {0,1}` gateway write rule/patch deployed; `1→0→1` FC16 ACK + immediate FC03 readbacks verified, expected fault 162 only while stopped and cleared after restore, RS485 available during shutdown, state returned to grid-connected `2`, session ended with no unresolved restoration | Explicit `remote_on_off` opt-in remains mandatory; Operational stop/start only, not electrical isolation; Passive/other modes and other devices remain fail-closed, other faults still block |
| Extended Passive `0x1187/10` (`0x118D`/`0x118F`) | Implemented behind explicit scope/recovery; withheld | `0x118D`/`0x118F` sign/scope conflict and ten-word FC16 grouping/order unverified; gateway rule not deployed |
| Unbalanced Support `0x1038/1` | Legacy explicit scope retained; not commissioned | Single ARI FC16 write rejected exception `0x04`; cause unresolved; no retry without new evidence |
| Regulation dynamics `0x110A`/`0x110B` | Read-only research/display | `0x110A` units/range conflict (`%` vs Pn/min), missing current persisted rows, grouping/interaction and protection-vs-transition effects unresolved |
| Passive watchdog `0x1184/2` + `0x1185/1` | Read-only; stored `0/0` | Action-1 semantics conflict and watchdog reset/fallback physics undocumented; keep timeout 0 disabled |
| Peak Shaving `0x1110=4`, `0x1130–0x1135` | Display/matrix only | `0x1130/2`/`0x1132/2` values unacquired and names conflict; `0x1134`/`0x1135` mask-unsupported |
| TOU `0x1110=1` / timed `0x1110=2`, `0x1112`, rules `0x1113–0x112F` | Display/matrix only | Selector/rule semantics and shadow/EEPROM behavior unacquired; modes not exposed |
| PCC purchase `0x106A`/`0x106B`, bias `0x1069` | Display/research only | Mask unsupported; `0x1069` calibration strictly read-only; no write route |
| SVG `0x110C/1` | Not acquired/writable | Mask-unsupported on both devices |
| Per-phase active/reactive targets | None documented | No reviewed API; Unbalanced Support is current response, not a per-phase dispatch target |
