# Feed-in limitation `0x1023/2` — verified semantics, gateway verification and supervised commissioning plan

Status: 2026-12-18, branch `research/external-energy-management`. **Read-only
diagnostics (`GET /v1/status` through the authenticated tunnel) confirm the
Omarchy gateway is already correctly configured for `0x1023/2` and must NOT be
redeployed.** Gateway status: `probe_status=ok`, healthy serial session,
`command_write_rule_count=5` including exact `0x1023/2` `kind=feed_in_limit`
FC16 mode bounds `[0,1]` and power bounds `[0,500]` W in 100 W steps,
`allowlist_interval_count=34`, serial `9600 8N1` / 20 ms gap, no quarantine.
The other four rules (`0x1038/1 {0,1}`, `0x1105/5`, `0x1110/1 {0,3}`,
`0x1187/6`) are preserved. Earlier text here describing the rule as
"not deployed" was stale and is superseded by this read-only verification.
No physical Modbus write, gateway configuration/source change, gateway restart,
authorization-file creation or deployed-permission change was performed by
this verification.

## 1. Resolved command semantics and limits of authoritative evidence

| Topic | Finding |
|---|---|
| Mode `0` | **Disabled**, consistent in 2021-10-14, V1.22, V1.41 and V1.43. Reviewed and available. |
| Mode `1` | **Default feed-in / anti-backflow**, consistent in all revisions. This is the only enabled mode offered for supervised commissioning. Manual V13.2 calls the settings Disable / Three-phase limit / Feed-in Limit; the exact app-label-to-enum map is not printed, so mode 1 is treated as the revision-consistent default feed-in mode, not as an unverified alias for a specific manual label. |
| Modes `2` / `3` | Revision-dependent meanings: 2021/V1.22 average-power / phase-power (V1.22 adds 3); V1.41/V1.43 total-power / phase-power. No authoritative manual-label mapping or V120005/01.36 confirmation exists. Raw values remain decodable for readback evidence, but **modes 2/3 are not authorized, not accepted by the gateway, not offered in the viewer and not encoded as commands**. |
| Power limit `0x1024` | 2021/V1.22: U16 ×100 W; V1.41/V1.43: I16 ×0.1 kW. For non-negative raw `0..32767` both are numerically identical (raw 1 = 100 W = 0.1 kW). Commands are restricted to non-negative multiples of 100 W with raw `0..32767`; negative values and raw `0x8000..0xFFFF` are rejected rather than guessing signedness. |
| Grouping | Atomic two-word FC16 `0x1023/2` (`mode`, `power raw`) followed by immediate FC03 readback of both words. Single-word writes are not exposed. V120005/01.36 acceptance of the grouped block remains a supervised commissioning question. |
| Zero power limit | `0x1024 = 0` encodes 0 W. In mode `0` the function is disabled. In mode `1` zero is representable but is **not documented as a special disable/unlimited sentinel**; it must be treated as a literal 0 W export ceiling, not as “no limit”. First commissioning therefore proposes a non-zero reviewed step (100 W), not an ambiguous enabled-zero command. |
| Applicable operating mode | Manual §5.11 describes feed-in limitation as a grid-connected export restriction with an external power meter/CT. Only verified **Self-use mode `0`** is applicable; Passive (`3`) and other modes remain `applicability_not_verified` and fail closed. ARI `0x1060=[1]` power-meter source and CT ratio `0x1062=40` are known configured values. |
| Interaction with other controls | Feed-in limitation is an export ceiling/curtailment loop, not a battery-charge command. This command does not modify `0x1060` PCC source, CT calibration, grid-code profile or mandatory protections. Interaction/precedence versus Passive `0x118D`/`0x118F`, real-time `0x1105` active limits, Self-use algorithm and Unbalanced Support (`0x1038`) remains unmeasured and is part of commissioning. |
| Firmware/protocol | ARI is `V120005` / protocol `01.36`; `config_basic_mask` `0x1000/4` supports `0x1023/2` in persisted evidence (`[16895, 25598, 30, 65535]`), read-verified raw `[0]`/`[0]`. This establishes register readability/mask support, not V120005 FC16 write acceptance. Labor (`V112351`/`01.08`) was on the earlier SOLARMAN V5 read-only configuration at that planning increment; the 2026-12-21 equal-access correction supports its firmware-specific command profile with independent operator commissioning and its own guarded remote-RTU gateway (SOLARMAN V5 itself is never a write transport). |
| Restoration | Capture and restore the exact two-word `0x1023/2` original block by FC16 with immediate FC03 readback verification. Remote `0x1105/5` is restored first if changed, then the feed-in original, then Passive schedule/mode. In the current state the original is `[0,0]` (disabled, 0 W). Restoration software is not electrical isolation. |

## 2. Actual register values and read-only evidence status

Latest successful persisted physical FC03 readbacks (existing
`targeted_regulation_research` evidence, mask-supported):

| Register | ARI `inverter_home` | Labor `inverter_lab` | Observed (UTC) |
|---|---|---|---|
| `0x1023` mode | raw `[0]` = disabled | raw `[0]` = disabled | ARI `2026-12-14T17:13:02.080612+00:00`; Labor `2026-12-14T17:13:04.202349+00:00` |
| `0x1024` power raw | raw `[0]` = 0 W | raw `[0]` = 0 W | ARI `2026-12-14T17:13:02.151519+00:00`; Labor `2026-12-14T17:13:04.312083+00:00` |
| `0x1110` current mode | raw `[0]` = Self-use | raw `[0]` = Self-use | live diagnostics |

**Gateway read-only status verification (2026-12-18):** the gateway status
response advertises 5 command write rules (including exact `0x1023/2`
feed-in rule with bounds mode `[0,1]`, power `[0,500]` W) and 34 allowlist
intervals. No gateway deployment or restart is required. Latest persisted
physical FC03 readback from the reviewed `regulation_refresh` acquisition
(`2026-12-18T16:39Z`) is ARI `0x1023=[0]`/`0x1024=[0]` and Labor
`0x1023=[0]`/`0x1024=[0]` (both disabled, 0 W); earlier 2026-12-14 evidence
remains historical. The command path still requires mandatory fresh exact
gateway FC03 pre-write readback and aborts if it differs from the captured
original `[0,0]`.

## 3. Verified Omarchy gateway configuration (already deployed — do not redeploy)

Verified read-only deployed facts:

* gateway process: existing user service `ari-sofar-gateway.service` on Omarchy;
* configuration: `~/.config/ari-sofar-gateway/gateway.toml` (owner-only);
* verified read allowlist: 34 intervals, channel `inverter_1`, slave `1`;
* verified command rules (5 total): exact `0x1023/2` `feed_in_limit` FC16
  bounds `{feed_in_limitation_mode=[0,1], feed_in_power_limit_w=[0,500]}`,
  `0x1038/1 {0,1}`, `0x1105/5` remote block bounds, `0x1110/1 {0,3}`,
  `0x1187/6` schedule bounds;
* serial channel healthy (`9600 8N1`, 20 ms gap, no quarantine/busy),
  credentials/serial path/channel identity unchanged.

The equivalent configuration excerpt (for audit; already deployed):

```toml
[[channel.inverter_1.allowlist]]
slave_id = 1
address = 0x1023
quantity = 2

[[command.rules]]
register_address = 0x1023
width = 2
function_code = 16
field_bounds = { feed_in_limitation_mode = [0, 1], feed_in_power_limit_w = [0, 500] }
```

* The existing rules, allowlist intervals, tokens, serial identity and channel
  ownership are preserved; no redeployment is required.
* Feed-in remains explicitly opt-in in the monitor: default authorizations
  still contain only `{operating_mode, passive_schedule, remote_power_block}`;
  `feed_in_limit` requires explicit opt-in and a short-lived owner-only
  authorization file.
* Monitor pre-write exact readback, single-owner gate, immediate post-write
  readback, hash-chained audit and exact original-word restoration are retained.

### Deployment change control (no action required for current commissioning)

The gateway source/config already contains the reviewed rule and allows
`0x1023/2`; **do not redeploy or restart it for feed-in commissioning**. If a
future independent gateway change is authorized, retain the existing backup,
validation, atomic config replacement, service-restart and rollback procedure
and verify all five rules/34 allowlist intervals plus unchanged tokens/serial
identity afterward. No physical write is part of gateway verification.

## 4. Supervised commissioning plan (preparation only; no write authorized)

Target: ARI `inverter_home`, HYD 10KTL-3PH, `V120005`/`01.36`, gateway channel
`inverter_1`, slave `1`.

| Item | Exact plan |
|---|---|
| Required operating mode | Verified **Self-use `0x1110=0`**, on-grid operating state `2`; Passive and unknown modes are not eligible (feed-in Passive applicability unverified). |
| Exact original register block | `0x1023/2` raw `[0, 0]` = mode `0` disabled, power raw `0` = 0 W. Must be re-read fresh via the reviewed gateway read path immediately before authorization and again as gateway pre-write readback; mismatch aborts. |
| Reviewed proposed command | FC16 `0x1023/2` words `[1, 1]` = mode `1` default feed-in/anti-backflow, power 100 W (raw 1 × 100 W). Non-zero reviewed step avoids assigning special meaning to zero while testing an enabled limit. Bounded to 100 W by the authorization scope `[0,1]` / `[0,100]` and gateway `[0,1]` / `[0,500]`. No other parameter change. |
| Expected electrical response | Per manual §5.11, mode `1` default feed-in/anti-backflow limits feeding-in power towards the configured ceiling while disregarding importing phases. If aggregate export remains below 100 W, little/no response is expected; if a controlled export exceeds 100 W, inverter export should be curtailed without changing battery-charge permission, PCC source, CT calibration, grid code or protections. Response magnitude/sign must be measured, not inferred from readback. |
| Independent PCC measurement | Independent Emonio/validated PCC active-power measurement (total and L1/L2/L3) time-aligned to the command; ARI inverter meter is not the independent authority. Record pre-command baseline, first response cycle and settling window. |
| Relevant observations | PCC L1/L2/L3/total active power; inverter L1/L2/L3/total active power; battery power/voltage/current/SOC/temperature; PV power; DC bus voltage; operating state `2`; energy-storage mode `0`; load/EPS power; complete supported fault words; BMS protection words; BMS alarm raw words (preserve unresolved bit 28 as warning, not assumed charge prohibition); meter/CT source `0x1060=1`, CT ratio `0x1062=40`. |
| Command acknowledgment/readback/settling | Capture exact pre-write readback `[0,0]`; send one FC16 write; require gateway write acknowledgment and immediate FC03 readback raw `[1,1]`; record write ACK/readback timing separately from HTTP/browser latency and electrical settling. Capture electrical snapshots immediately, at next cycle(s), and over a bounded settling window; readback proves register state only, never electrical settling. |
| Exact restoration and verification | FC16 `0x1023/2` raw `[0,0]` (exact captured original: mode 0 disabled, 0 W) under the same short-lived authorization/gateway path; require immediate readback `[0,0]`; verify Self-use mode remained `0`, independent PCC/inverter/battery/PV behavior returns to baseline/no-limitation observation, audit chain verified, authorization revoked/deleted, and no residual active session. If restoration readback mismatches, stop, do not retry automatically, and follow explicit operator reconciliation. |
| Abort conditions | Missing/expired/invalid authorization or operator/shutdown confirmations; authorization lacks exact `0x1023/2` bounds; gateway capability probe missing the exact rule/identity or gateway busy/timeout/uncertain outcome; fresh pre-write readback not `[0,0]` or differs from captured block; operating mode not `0` or state not `2`; missing/stale required measurements or independent PCC; active/unmapped fault bits or BMS protection bits; config_basic mask missing/unsupported; post-write readback mismatch; unexpected electrical response (unexpected import increase, export above limit + tolerance, battery/PV/DC-bus anomaly, operating state leaves `2`, inverter fault/alarm, meter loss) or operator abort/shutdown. No automatic retry. |
| Required authorization | Explicit opt-in `feed_in_limit: true` short-lived owner-only device authorization file with exact scope `0x1023/2` mode `[0,1]` power `[0,100]`, bounded command count/time and `operator_on_site`, `independent_shutdown_ready`, `explicit_write_authorization` true. None is created in this preparation. |

## 5. Readiness before supervised physical commissioning

1. ~~Gateway approval/deployment and fresh read allowlist interval~~ —
   **verified already deployed**: 5 rules including exact `0x1023/2` and 34
   allowlist intervals; no redeploy.
2. **Fresh persisted readback evidence:** ARI/Labor `0x1023/2` `[0]`/`[0]`
   observed `2026-12-18T16:39Z`; the live gateway pre-write FC03 readback must
   still confirm exact `[0,0]` immediately before any write.
3. **Monitor software activation:** activate the verified software revision
   through the existing lifecycle mechanism so the viewer exposes verified
   capability dimensions, persistent verification/timing evidence and stale-
   evidence handling.
4. **Explicit short-lived owner-only authorization/grant** for the bounded
   first command above (`feed_in_limit` opt-in; exact `0x1023/2` mode `[0,1]`
   power `[0,100]`), with independent electrical shutdown ready and independent
   Emonio PCC validation complete.
5. **Qualified operator on site**, fresh electrical/fault/BMS/meter preflight
   and monitoring health; no other control changes concurrent.
6. **Supervised execution** of one bounded apply/observe/restore sequence via
   the viewer; only then can V120005/01.36 two-word FC16 acceptance, electrical
   response and restoration be marked physically/electrically verified.

Current status: **physically command-verified and restored on ARI Self-use on
2026-12-18** (`[1,1]` mode 1 / 100 W → `[0,0]`, immediate readback, ended
session `54678d5a-5fa8-49af-a23b-371e6b45b0d2`); deployed gateway verified
supported read-only and not redeployed; explicit opt-in authorization remains
mandatory for any future feed-in session. Electrical behavior observations are
recorded separately from command/readback verification.
