# Phase 5P — permanent unattended Fixed Passive commissioning (417cfef)

Status: **approved, deployed, active and verified by targeted live acceptance.**
The operator confirmed independent electrical shutdown readiness and approved
the permanent unattended transition on 2026-12-24. The prior supervised session
was stopped and restored through the Viewer at `2026-12-24T23:20:08Z`; the
permanent transition then activated Fixed Passive `3 / 0 / 100 / 400`.

Branch `feature/autonomous-ems-controller`, BMS policy commit
`417cfefb35ea2c0265cc25928ef30c65fc77e0f8` plus live acceptance fix
`2af4f1c508c32a6ec70b4bd2dbab40780d110759` (permanent supervision now uses
the validated local-acquisition snapshot path instead of blocking sequential
on-demand reads, keeping background publication fresh and protection cadence
on plan). It builds on `d795f58` and changes only the documented BMS
low-temperature eligibility policy for permanent mode, monitoring read path
and focused tests/documentation.

## Completed live transition (2026-12-24T23:24Z–23:29Z)

* Operator approval installed owner-only `/home/rene/.config/ari-sofar-ems-controller/autonomous_authorization.json`
  (`ari_sofar_ems_controller_autonomous_authorization_v1`, canonical digest
  `8ab4f63c353bd411fb43a2d7d1d4a42570cdd3a56565291795cdd8fe5dfe603f`,
  valid to `2027-12-24T23:22:19Z`, all eight gates approved/true).
* Deployed `417cfef` permanent config/units, enabled
  `ari-sofar-ems-controller.service` and
  `ari-sofar-local-acquisition.service` (gateway already enabled; linger
  enabled), and activated permanent Fixed Passive `3 / 0 / 100 / 400`.
  Activation made exactly one change-only physical schedule write at `0x1187`
  (`[0,0,0,100,0,400]`), verified immediate/fresh readback; mode `3` and
  timeout/action `[0,0]` were already original and untouched.
* Captured original restoration snapshot digest
  `3c27c8a2cfbfd74d7e6b91f0bdda3597b09ffb5ac14ff03566a188a8a982f39e`
  (mode `3`, schedule `0/0/0`, timeout/action `0/0`); restoration obligation
  preserved and `stop-restore` available on the independent Omarchy API.
* Deployed `2af4f1c` controller-only after live acceptance found permanent
  supervision doing 16 blocking on-demand reads per cycle. Live validated:
  controller recovered automatically on controller-only restart
  (`recovering` → recovered fixed Passive verified), preserving the original
  snapshot and sending zero extra writes.
* Targeted live acceptance passed: publication remained fresh every sample
  (max age 10.8 s below 15 s), status p95 `8.37 ms`, execution p95 `6.08 ms`,
  local snapshot sequence advanced (`25402` → `25425`), local and gateway
  ownership leases renewed repeatedly (`23:28:43`/`53`/`23:29:03`), protection
  and fault blocks fresh, BMS eligibility `eligible` with documented
  low-temperature warning only, protection raw `0/0` and alarms `[4096,0]`.
* Omarchy services now run independently of Workstation/Viewer with
  loopback-only listeners (`127.0.0.1:8080`, `18082`, `18090`), all three
  enabled for startup with `Linger=yes`. Evidence archive:
  `.private-evidence/ems-permanent-commissioning-417cfef-20261224T2315Z/`.
* Rollback preserved at
  `/home/rene/.config/ari-sofar-deployment-backups/phase5p-2af4f1c-20261224T232743Z/`
  (restores previous `417cfef` permanent controller units/configs; earlier
  `phase5p-417cfef-20261224T232217Z` retains the pre-permanent supervised
  rollback). Gateway process/config unchanged; Labor untouched.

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
