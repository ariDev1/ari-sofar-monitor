# Feed-in limitation `0x1023/2` — verified semantics, gateway deployment proposal and supervised commissioning plan

Status: 2026-12-18, branch `research/external-energy-management`. This is a
preparation increment only. **No physical Modbus write, Omarchy gateway
configuration/source change, gateway restart, authorization-file creation or
deployed-permission change was performed.** The deployed Omarchy gateway was
inspected read-only and currently has no `0x1023/2` command rule (and no
`0x1023/2` read allowlist interval). The proposed change below requires
separate explicit owner approval before deployment and before fresh read-only
acquisition.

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
| Firmware/protocol | ARI is `V120005` / protocol `01.36`; `config_basic_mask` `0x1000/4` supports `0x1023/2` in persisted evidence (`[16895, 25598, 30, 65535]`), read-verified raw `[0]`/`[0]`. This establishes register readability/mask support, not V120005 FC16 write acceptance. Labor (`V112351`/`01.08`, SOLARMAN V5) is read-only. |
| Restoration | Capture and restore the exact two-word `0x1023/2` original block by FC16 with immediate FC03 readback verification. Remote `0x1105/5` is restored first if changed, then the feed-in original, then Passive schedule/mode. In the current state the original is `[0,0]` (disabled, 0 W). Restoration software is not electrical isolation. |

## 2. Actual register values and fresh-read status

Latest successful persisted physical FC03 readbacks (existing
`targeted_regulation_research` evidence, mask-supported):

| Register | ARI `inverter_home` | Labor `inverter_lab` | Observed (UTC) |
|---|---|---|---|
| `0x1023` mode | raw `[0]` = disabled | raw `[0]` = disabled | ARI `2026-12-14T17:13:02.080612+00:00`; Labor `2026-12-14T17:13:04.202349+00:00` |
| `0x1024` power raw | raw `[0]` = 0 W | raw `[0]` = 0 W | ARI `2026-12-14T17:13:02.151519+00:00`; Labor `2026-12-14T17:13:04.312083+00:00` |
| `0x1110` current mode | raw `[0]` = Self-use | raw `[0]` = Self-use | live diagnostics |

**Fresh read-only acquisition is currently blocked without changing deployed
permissions.** The deployed Omarchy gateway read allowlist has 33 intervals and
does not include `0x1023/2` (nor `0x1000/4`); its command rules contain only
`0x1038/1`, `0x1105/5`, `0x1110/1` and `0x1187/6`. Because the task forbids
modifying deployed permissions/restarting Omarchy before owner approval, no
new physical request was issued. The proposed deployment adds exactly the
read-only `0x1023/2` interval so the existing reviewed research acquisition
tool can acquire fresh original words before any authorization/write. If the
fresh read differs from `[0,0]`, commissioning is aborted for review.

## 3. Proposed Omarchy gateway configuration (NOT deployed)

Inspect current deployment facts (read-only):

* gateway process: existing user service `ari-sofar-gateway.service` on Omarchy;
* configuration: `~/.config/ari-sofar-gateway/gateway.toml` (owner-only);
* existing read allowlist: 33 intervals, channel `inverter_1`, slave `1`;
* existing command rules: exact `0x1038/1 {0,1}`, `0x1105/5`, `0x1110/1 {0,3}`,
  `0x1187/6`;
* credentials/serial path/channel identity are already configured and must not
  be copied into tracked files or changed.

Exact additive changes only (preserve every existing line, rule, token,
credential, serial path, timeout, rate limit and channel identity):

```toml
# Read-only acquisition interval for fresh original 0x1023/2 readback.
[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x1023
quantity = 2

# Additive exact feed-in command rule; keep all four existing command rules.
[[command.rules]]
register_address = 0x1023
width = 2
function_code = 16
field_bounds = { feed_in_limitation_mode = [0, 1], feed_in_power_limit_w = [0, 500] }
```

* Gateway rule accepts only reviewed modes `0`/`1`, non-negative 100 W steps
  and `0..500 W` (the configured EMS research maximum grid import/export
  envelope), exact width 2 and FC16.
* Existing rules are unchanged; no extra register, width, function code or
  mode is representable.
* Feed-in remains explicitly opt-in in the monitor: default authorizations
  still contain only `{operating_mode, passive_schedule, remote_power_block}`;
  `feed_in_limit` requires the explicit opt-in field/selection and a
  short-lived owner-only authorization file.
* Monitor pre-write exact readback, single-owner gate, immediate post-write
  readback, hash-chained audit and exact original-word restoration are retained.
* Gateway source must be updated to the reviewed commit containing the
  `feed_in_limit` rule parser/validator (local gateway config/endpoint/server
  changes in this repository). Credentials, token files, serial path and
  channel identity remain the existing owner-only files/values.

### Backup and deployment procedure (after separate owner approval)

1. Record current gateway status (`GET /v1/status` through the authenticated
   local tunnel) and keep the existing private backup convention under an
   owner-only directory on Omarchy. Copy the current gateway config
   (`gateway.toml`) and current gateway source files (or a private source
   snapshot/tarball) with restrictive permissions; record SHA-256 of config,
   read token, command token and current source files so preservation can be
   verified. Do not print/copy token contents into Git or logs.
2. Produce the proposed config by adding only the two blocks above to a copy of
   the existing file. Confirm with a diff that no existing rule, allowlist
   interval, serial setting, token path, channel identity or server setting
   changed.
3. Validate the proposed config with the existing gateway CLI/venv:
   `ari-sofar-gateway --config <proposed-config> --check`. Require exit 0.
4. Install the reviewed gateway source revision and atomically replace only
   `gateway.toml` (preserve mode `0600`/owner). Restart only the user gateway
   service `systemctl --user restart ari-sofar-gateway`; do not change tokens,
   serial devices or channel ownership.
5. Verify authenticated `/v1/status`: `command_write_rule_count == 5` with the
   existing four rules byte-for-byte unchanged plus exact `0x1023/2` rule with
   bounds `[0,1]`/`[0,500]`; `allowlist_interval_count == 34`; read token hash,
   command token hash, serial parameters and channel identity unchanged; no
   gateway failure/quarantine.
6. Through the existing reviewed read-only acquisition mechanism, acquire fresh
   ARI `0x1023/2` raw words and persist them. Require exact `[0,0]` before
   proceeding to commissioning; any other value stops the procedure.
7. Rollback if validation or post-deploy status differs: restore the backed-up
   gateway source and config, restart only `ari-sofar-gateway`, verify the
   original four rules/33 allowlist intervals and healthy read-only
   acquisition. No physical write is part of deployment verification.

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

## 5. Remaining prerequisites before supervised physical commissioning

1. **Owner approval and separate deployment** of the exact gateway source/
   configuration changes above (including the read-only `0x1023/2` interval)
   while preserving credentials/tokens/serial/channel identity; restart only
   after approval.
2. **Fresh read-only `0x1023/2` acquisition** through the existing reviewed
   mechanism after deployment; require exact `[0,0]` and persist evidence.
3. **Deploy the updated monitor capability gating** (software implementation,
   gateway capability, mode applicability, physical commissioning and active
   authorization are separate; missing gateway rule disables Apply and shows
   “Gateway support unavailable”).
4. **Explicit short-lived owner-only authorization/grant** for the bounded
   first command above, with independent electrical shutdown ready and
   independent Emonio PCC validation complete.
5. **Qualified operator on site**, fresh electrical/fault/BMS/meter preflight
   and monitoring health; no other control changes concurrent.
6. **Supervised execution** of the one bounded apply/observe/restore sequence;
   only then can V120005/01.36 two-word FC16 acceptance, electrical response
   and restoration be marked physically/electrically verified.

Current status: **software implemented and synthetic-tested; gateway rule
prepared but not deployed; not physically commissioned; not ready to transmit
a physical write until prerequisites 1–6 are satisfied.**
