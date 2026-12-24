# Phase 5B — Gateway command ownership enforcement

Status: Phase 5B offline implementation and focused synthetic validation only,
2026-12-24, branch `feature/autonomous-ems-controller`. No deployment,
physical communication, gateway configuration change, production access or
unattended activation was performed. The deployed gateway and configs remain
unchanged until separate deployment authorization.

## Implemented contract

`src/ari_sofar/gateway/ownership.py` and the gateway server/channel handlers add
an independent, in-memory exclusive **command** ownership lease per configured
channel. Normal FC03 monitoring and shared acquisition are not command writes
and are not blocked by an active command lease; the serial channel lock still
serializes every individual transaction.

* Authenticated command-token endpoints:
  * `POST /v1/command/ownership/acquire` — exact device/firmware/protocol/
    channel/slave binding, `mode` `manual_control` or `autonomous_control`,
    bounded `owner_id`/TTL. Same owner+mode renews in place; any competing
    owner/mode is refused `command_ownership_conflict` (409).
  * `POST /v1/command/ownership/release` — requires matching lease id, owner,
    mode and channel; marks the lease revoked/released.
  * `POST /v1/command/ownership/revoke` — explicit operator revocation by
    command token and matching lease id.
  * `GET /v1/command/ownership` — authenticated lease/statistics status.
* `POST /v1/command/readback` and `POST /v1/command/write` require an
  `ownership` object (`lease_id`, `owner_id`, `mode`). Missing ownership fails
  `command_ownership_required`; missing active lease `command_ownership_missing`;
  stale/expired `command_ownership_expired`; released/revoked
  `command_ownership_revoked`; lease/owner/mode/identity mismatch
  `command_ownership_mismatch`. All rejections report
  `physical_transmission=false`/`write_acknowledged=false`.
* Ownership is checked before duplicate/nonce reservation for immediate
  refusal, and **again inside the channel lock immediately before physical
  serial dispatch** for command readback and FC16 write. If a lease expires,
  is released or revoked while a request waits or during transport setup, no
  serial request is transmitted.
* Gateway restart clears the transient lease store; commands fail closed until
  clients reacquire after fresh preflight. Bounded tombstones preserve
  explicit expired/revoked categories for recently released leases.
* Existing authentication separation, exact register/value/range rules,
  FC16-only writes, request-id duplicate cache, one-time nonces, immediate
  FC03 readback, quarantine/no-retry and single-channel serial lock are
  unchanged.

## Client integration

* **Manual control / restoration:** `PhysicalCommandClient` acquires/releases
  the gateway `manual_control` lease around its pre-write readback, FC16 write
  and immediate readback. `InteractiveControlManager` acquires before
  pre-write command readback in the existing local-handover path, releases on
  every success/refusal/exception, and keeps the same restoration/session
  obligation durable across ownership release or failure. Standalone
  restoration recovery (`command/recovery.py`) acquires before its ordered
  restoration/readback and releases afterwards; failed ownership handover
  refuses before any write and leaves the captured obligation available for
  explicit retry.
* **Autonomous control:** `AutonomousGatewayWriteClient` uses the same
  `autonomous_control` lease for every mode/schedule command; the execution
  manager acquires it alongside the durable local-owner lease, renews it during
  supervision/recovery, releases it on Pause/Manual Control/Stop & Restore/close
  and fails closed on conflict/expiry/revocation. No automatic retry is added.
  Optional gateway `[command] autonomous_token_file` provides a dedicated
  owner-only autonomous credential bound to `autonomous_control` ownership and
  restricted to existing `0x1110/1 {0,3}` and six-word `0x1187/6` rules; manual
  credentials retain all existing rules/families.
* **Viewer/shared acquisition:** autonomous ownership is command-only between
  commands. The local acquisition owner continues normal read-only cycles and
  snapshot updates under an `autonomous_control` lease; for each protected
  FC16 command transaction the same owner transitions atomically to the
  existing manual pause lease, drains in-flight acquisition, revalidates
  ownership/authorization/fresh preflight, executes the write and immediate
  readback, then restores `autonomous_control` and resumes acquisition on
  every exit path. Manual control retains its existing pause/drain handover.
  Local owner ownership status distinguishes
  `local_acquisition_paused_for_manual`.
* Injected synthetic clients without ownership methods retain their existing
  test-double contract; all production manual/autonomous gateway clients use
  ownership endpoints.

## Restoration and crash/handover invariants

* Autonomous original restoration snapshots remain immutable/owner-only and
  independent of lease state. A controller crash leaving a stale gateway lease
  prevents a restarted generation from writing until the stale lease expires or
  is revoked; the persisted original obligation survives and explicit
  Stop & Restore later reacquires ownership and restores with verification.
* Manual restoration obligations/capture/audit evidence are independent of
  gateway lease changes. An interrupted ownership handover leaves the
  authorization/capture intact and performs no physical read/write; explicit
  retry acquires a fresh lease and restores the original with verification.
* Gateway lease release/revocation never deletes controller original snapshots
  or manual recovery evidence; ordinary controller stop/crash still never
  restores automatically.

## Focused validation

`tests/test_gateway_command_ownership.py` covers exclusive lease lifecycle,
missing/expired/revoked/mismatched rejection, competing manual/autonomous
commands, immediate pre-dispatch revalidation, existing exact-rule/readback/
token separation, independent FC03 Viewer reads and local acquisition/snapshot
continuity during autonomous ownership, real manual/autonomous client lease
integration, controller crash + stale lease conflict preserving the autonomous
original obligation, and interrupted manual recovery handover preserving and
later restoring the original obligation. No full regression suite was run.

## Remaining deployment/commissioning requirements

1. Deploy/review the Phase 5B gateway code and verify the configured gateway
   exact rules, separate read/command tokens and ownership endpoints in the
   intended environment (no gateway config schema change was introduced).
2. Keep unattended autonomous execution disabled until all Phase 5A
   commissioning gates, BMS bit-28 decision, watchdog/crash validation,
   power-cycle test and separate owner-only credentials remain resolved and
   reviewed.
