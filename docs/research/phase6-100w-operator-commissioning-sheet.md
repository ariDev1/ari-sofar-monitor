# Operator commissioning sheet — ARI 100 W battery charging (candidate, NOT READY)

**Status: DO NOT EXECUTE ON PHYSICAL ARI.** Preparation/bench only. No physical
write, Passive activation or production change has been performed. Detailed
evidence: [ari-v141-100w-commissioning-preparation](ari-v141-100w-commissioning-preparation.md).

## Baseline (fresh read-only snapshot 2026-12-17T06:48:10Z)

Device `inverter_home`, ARI HYD 10KTL-3PH, firmware `V120005`, protocol `01.36`;
snapshot SHA-256 `a7e65b97…f484b824b`; operating state `2` grid-connected;
mode `0` self-use; timeout/action `0 s` / `0` standby; Gdes/Blo/Bup `0/0/0 W`;
Remote3 mask `0x000003FFFFFFFFFF` declares `0x118D–0x1190` supported (values
not directly acquired; gateway allowlist covers `0x1187/6` only);
battery `401.1 V`, `+0.35 A` (raw `[35]`), `+140 W` (raw `[14]`), `6 °C`,
SOC `46 %`, SOH `100 %`; pack limits `2.66 A` charge / `13.33 A` discharge
(authority unverified); configured limits `35/35 A`; BMS alarms
`[4096,0]` (bit 28 set, unresolved); protection raw `0/0` (semantics
unresolved); 24/24 mask-supported fault words zero, 6/30 mask-unsupported;
readiness `BLOCKED_BY_BMS`, execution disabled. **No confirmed physical fault
observed; fault-free cannot be certified.**

## Proposed commands (FC16 only; exact candidate)

Target power `+100 W` charging; calculated current at `401.1 V`:
`100 / 401.1 = 0.24931 A ≈ 249 mA` (telemetry increment `0.25 A` = raw 25).

Target 10-word schedule at `0x1187/10`:
`Gdes 0 W`, `Blo +100 W`, `Bup +100 W`, Allowed feed-in power `−500 W`,
Allowed grid import power `+500 W`
→ words `[0, 0, 0, 100, 0, 100, 65535, 65036, 0, 500]`
(`0x118D/0x118F` sign/order is unresolved; see blockers).

| Time | Step | Command | Exact request hex (with CRC) | Readback required |
|---:|---|---|---|---|
| 0 s | Set watchdog | FC16 `0x1184/2` `[30, 0]` (`30 s`, action `0` Standby) | `01 10 11 84 00 02 04 00 1E 00 00 5A 6A` | `[30,0]` |
| 10 s | Target schedule | FC16 `0x1187/10` target words | `01 10 11 87 00 0A 14 00 00 00 00 00 00 00 64 00 00 00 64 FF FF FE 0C 00 00 01 F4 D1 73` | exact 10 words |
| 20 s | Enter Passive | FC16 `0x1110/1` `[3]` | `01 10 11 10 00 01 02 00 03 E5 C0` | `[3]`; operating state still `2` |
| 25–40 s | Observe | FC03 `0x1187/10` every 5 s | `01 03 11 87 00 0A` (+ CRC) | target words |
| 45 s | Watchdog refresh | FC16 `0x1187/10` unchanged target | same as 10 s | exact 10 words |
| 50 s | Observe | FC03 `0x1187/10` | `01 03 11 87 00 0A` (+ CRC) | target words |
| 55 s | Restore watchdog | FC16 `0x1184/2` `[0, 0]` | `01 10 11 84 00 02 04 00 00 00 00 3A 6C` | `[0,0]` |
| 65 s | Restore schedule | FC16 `0x1187/10` = captured original 10 words (must pre-read `0x118D–0x1190`; bench baseline zeros: `…00 81 56`) | `01 10 11 87 00 0A 14 00…00 81 56` | exact original 10 words |
| 75 s | Restore self-use | FC16 `0x1110/1` `[0]` | `01 10 11 10 00 01 02 00 00 A5 C1` | `[0]` |
| 77–79 s | Verify | FC03 `0x1110/1`, `0x1184/2`, `0x1187/10` | FC03 | `[0]`, `[0,0]`, original block |

Max 7 writes over ~75 s (≤6/min; refresh 35 s after previous identical write
to respect 30 s duplicate suppression); active hold ~35 s; hard session limit
≤5 min. All writes require a short-lived ARI-only FC16 authorization/grant
covering `0x1110/1`, `0x1184/2`, `0x1187/10` — **not currently enabled**.

## Expected electrical response

* Battery power moves toward `+100 W` charging (protocol sign `+ = charging`;
  SOC rises slowly); current approximately `0.25 A` at `401 V` (varies with
  voltage). Grid/PCC remains near the pre-test target (net `Gdes ~0 W`, within
  load/PV response), inverter remains on-grid; no unexpected grid/EPS transfer.
* Watchdog refresh keeps the candidate hold alive; on communication loss,
  timeout `30 s` action `0` is expected to request standby (physical behavior
  unverified; timeout action `1` in V1.41/V1.43 means Hold last state, not
  restore previous mode). Software timeout is not an independent shutdown.

## Acceptance criteria (all must hold)

1. Every FC16 accepted, valid CRC/response, and readback exactly equals the
   written words; operating state remains `2` on-grid.
2. Independent Emonio and SOFAR battery telemetry show steady charging near
   `+100 W` (suggested tolerance ±20 W after settling; current `0.25 ±0.05 A`)
   for the hold window, with no material unintended grid/PCC excursion
   (suggested envelope ±500 W aggregate/per phase).
3. Battery SOC/temperature remain inside the approved operating envelope
   (suggested 10–95 % / 0–45 °C), no new documented fault/BMS alarm or
   unexpected alarm transition.
4. All restoration readbacks equal the captured original snapshot; mode `0`
   self-use, operating state `2` and autonomous behaviour confirmed by
   independent measurement; monitoring resumed and reservation released.

## Abort conditions

Any of: communication timeout/unknown outcome (stop; **no blind retry**);
Modbus exception/malformed response; readback mismatch; unexpected watchdog
standby/timeout; any new/unresolved fault or BMS alarm transition; battery
power outside `+100 W ± tolerance` or absolute battery/phase/PCC excursion
beyond approved envelope (>500 W suggested); battery current >0.4 A or
unexpected discharge; SOC/temperature outside bounds; loss of fresh
measurement or independent Emonio data; unexpected grid/EPS/backup transition;
manufacturer/sign/sequence discrepancy; operator request. Restore only while
communication is verifiably available and behaviour is safe; otherwise use
the pre-approved **independent electrical shutdown/isolation immediately**.
Do not rely on timeout/standby, software restoration or Modbus response.

## Restoration procedure (ordered)

1. Stop issuing new target/refresh writes; do not retry ambiguous writes.
2. With verified communication: restore `0x1184/2` timeout/action → verify;
   restore `0x1187/10` captured original words → verify; restore `0x1110/1`
   original mode `0` → verify all three blocks.
3. Confirm mode `0` self-use, grid-connected state `2`, no new fault/alarm
   blocker, and settled autonomous battery/grid behaviour on Emonio/SOFAR.
4. Release exclusive reservation and resume normal monitoring; verify fresh
   production cycles; archive raw frames/readbacks privately.
5. If communication is lost, readback disagrees, power flow is unexpected or
   restoration cannot be confirmed, execute the independent electrical
   shutdown/isolation procedure. Software rollback is not an electrical
   safety shutdown.

## Outstanding blockers before any physical execution

**Documentation:** V1.36/V120005 applicability; 10-word write length/grouping/
order; `0x118D`/`0x118F` sign/order conflict; watchdog reset frames/refresh
rule and physical fallback; timeout action `1` = Hold last state; register
endurance; authoritative BMS permissions/limits and alarm bits including
`0x9016` bit 28; fault-map applicability and mask semantics; passive
unbalanced-support behavior; independent Emonio sign/phase/CT validation.

**Software/readiness:** physical execution disabled (`PHASE6_PHYSICAL_EXECUTION_
AVAILABLE=False`); policy/snapshot/restoration only cover 6-word block; gateway
read allowlist lacks `0x118D/4` so original extended values are not captured;
no deployed physical write endpoint/credential; ownership handover not
integrated; readiness `BLOCKED_BY_BMS`; no operator authorization, approved
envelope or independent shutdown confirmation. **Confirmed physical faults:
none observed, but fault-free is not certified for the reasons above.**
