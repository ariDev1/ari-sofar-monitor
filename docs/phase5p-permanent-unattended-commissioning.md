# Phase 5P — permanent unattended Fixed Passive commissioning (417cfef)

Status: **prepared and staged; awaiting consolidated operator approval.** No
live controller config, unit, authorization, service enablement or inverter
activation change has been applied by this preparation. The previous supervised
session was stopped and restored through the Viewer at `2026-12-24T23:20:08Z`;
the inverter is currently in its restored original state (mode `3`, schedule
`0/0/0`, timeout/action `0/0`) and the desired reference remains Fixed Passive
`3 / 0 / 100 / 400`.

Branch `feature/autonomous-ems-controller`, candidate commit
`417cfefb35ea2c0265cc25928ef30c65fc77e0f8`. It builds on `d795f58` and changes
only the documented BMS low-temperature eligibility policy for permanent mode
plus focused tests/documentation.

## BMS low-temperature indication resolution

`0x9016` word-0 bit 12 / combined U32 bit 28 is the firmware-identified
`Battery low-temperature charging indication` (V010033 defaults: activation
<= 5.0 C, release > 10.9 C; V010012 release > 5.9 C; defaults only, runtime
configuration not asserted). The known bit is not by itself a charging
prohibition or a confirmed fault. Both supervised and permanent Fixed Passive
modes now use the shared documented eligibility policy:

* actual BMS protection words must be present and clear (`0x9014/0x9015`);
* no unknown alarm bits may be set;
* the BMS firmware profile must be identified when the low-temperature flag is
  asserted;
* available cell/battery temperature must be above the 0 C charging boundary;
* fresh positive dynamic/configured current limits must cover the proposed
  Fixed Passive current.

Genuine protection bits, unknown alarm bits, missing firmware, cold
temperature, missing/stale limits and over-limit proposed current remain
fail-closed. Focused validation: `tests/test_ems_autonomous_execution.py`
and `tests/test_bms_temperature_flag.py` (**15 passed**), plus the existing
supervised suite (`19 passed`). Live restored-idle snapshot evidence during
preparation: protection `0/0`, alarms raw `[4096,0]` (only documented bit 28),
BMS version `10033` (`V010033`), battery/cell temperature `7 C`, dynamic charge
limit `2.66 A` vs approximately `1.01 A` at `400 W`, timeout/action `[0,0]`,
eligibility `eligible` with zero blockers and warning
`bms_low_temperature_charging_indication`.

## Permanent commissioning gate status

| Gate | Staged value | Evidence / status |
|---|---|---|
| `bms_alarm_bit28_resolved` | true | Documented firmware semantics + live actual protection/limits + focused tests |
| `bms_protection_and_limits_verified` | true | Live protection `0/0`, dynamic `2.66 A` limit covering proposed `~1.01 A`, existing 100 W plateau evidence, focused blocker tests |
| `passive_watchdog_disabled_failure_mode_accepted` | true | Fresh timeout/action `[0,0]`; documented no-fallback behavior; existing permanent comm-loss tests and prior live gateway-timeout fail-closed evidence |
| `inverter_restart_behavior_verified` | true | Existing static firmware evidence (mode 3 NVM-persisted, schedule RAM-only) + existing targeted synthetic operating-state transition/schedule-loss recovery test; physical inverter power cycle not repeated |
| `communication_loss_behavior_verified` | true | Existing targeted permanent comm-loss/fault/recovery tests and prior live gateway-timeout fail-closed evidence; no disruptive live outage injected |
| `controller_restart_recovery_verified` | true | Existing targeted permanent restart recovery test and prior live controller restart evidence; post-transition live controller restart verification is included in the transition |
| `independent_electrical_shutdown_ready` | **false — operator confirmation required** | Site/electrical readiness cannot be verified by software; request explicit confirmation in consolidated approval |
| `operator_commissioning_approved` | **false — operator approval required** | Consolidated approval of permanent transition requested |

Existing evidence is reused rather than repeated: prior supervised activation,
ownership renewal, fail-closed timeout behavior, controller restart handling,
verified Stop & Restore and worktree/Viewer independence checks remain in
`.private-evidence/`; no full regression suite was re-run for this focused
policy change.

## Staged artifacts

* Omarchy immutable project:
  `/home/rene/Projects/ari-sofar-ems-controller-417cfef`
* Omarchy venv:
  `/home/rene/.local/venvs/ari-sofar-ems-417cfef`
  (source/installed `execution.py` hash verified equal).
* Deployment/rollback bundle:
  `/home/rene/.config/ari-sofar-deployment-backups/phase5p-417cfef-20261224T232217Z/`
  containing current supervised config/units/state backups, staged permanent
  `controller.toml` (`mode = "permanent_autonomous"`, separate
  `autonomous_authorization.json` path, desired `3/0/100/400` unchanged),
  staged owner-only units pointing to `417cfef`, rollback script, checksums,
  and `staged-auth/autonomous_authorization.approval-pending.json` with only
  the two operator gates false.
* Permanent auth schema validation passed in-memory with the two operator gates
  enabled: `ari_sofar_ems_controller_autonomous_authorization_v1`, exact ARI
  identity/scopes/limits/restoration modes, `max_commands=32`, 365-day window.

## Consolidated approval requested

Approval is requested for the live transition on Omarchy:

1. Confirm `independent_electrical_shutdown_ready` and approve
   `operator_commissioning_approved`.
2. Install the approved owner-only `autonomous_authorization.json`, deploy
   `417cfef` controller/local-acquisition staging with permanent `controller.toml`
   and hardened units, preserving the rollback bundle.
3. Enable `ari-sofar-ems-controller.service` and
   `ari-sofar-local-acquisition.service` (gateway already enabled; linger
   already enabled) for automatic startup.
4. Explicitly Start permanent unattended EMS on Omarchy: change-only activation
   of Fixed Passive `3 / 0 / 100 / 400` from restored original state, preserve
   original restoration snapshot, verify ownership renewals, protection
   monitoring and independent local Stop & Restore availability.
5. Perform a controller-only restart while active to verify safe recovery
   (`recovering` -> fresh preflight -> active), original snapshot preservation
   and no blind restore/retry; confirm Workstation shutdown leaves Omarchy
   operating unattended.
