# ARI PCU 2 Stage 2 production integration, deployment, rollback and supervised commissioning procedure (2026-12-26)

Status: **implemented and live-commissioned under explicit operator approval.**
The supervised single PCU 2 investigation completed with exactly two selector
writes, verified restoration to selector 1 and original PCU 1 identity, resumed
autonomous EMS regulation with the profile and restoration obligation intact,
and disabled the temporary commissioning authorization and endpoint afterward.
No gateway restart was performed in the later Viewer correction; Labor remained
untouched and no full regression suite was run. The live Stage 1 baseline
remains in ignored private evidence
`.private-evidence/pcu-stage1-20261226T090441Z/`: two PCUs online, selector 1,
PCU 1 complete serial/identity captured, permanent autonomous EMS
`3/0/100/400`, `write_count_boot=7`, restoration obligation preserved
(`restoration_required=true`, `restoration_verified=false`), 74 read-only
gateway allowlist intervals.

## 1. Gateway command ownership review and coordinated commissioning

The existing gateway command ownership model is one exclusive lease per
channel (`CommandOwnershipStore`), validated again immediately before physical
readback/FC16 dispatch under the serial channel lock. Normal FC03 monitoring is
independent. The autonomous EMS controller currently holds an
`autonomous_control` lease and renews it; changing ownership requires its
explicit controller handover action.

The commissioning mechanism respects that boundary:

* no gateway ownership bypass, revoke, steal or competing lease is added;
* a new credential mapping `commissioning_control` and ownership mode are
  added for one exact selector rule;
* `PcuLiveCommissioningCoordinator` inspects gateway ownership; if the active
  lease is `autonomous_control`, it calls the existing controller
  `manual-control` action through the existing configuration token before it
  acquires `commissioning_control`; a conflicting manual/commissioning lease is
  refused; handover failure stops before any selector write;
* after selector restoration is verified, it calls the existing controller
  `start` action to reacquire autonomous ownership only after confirming the
  desired/actual profile is still `mode 3 / Gdes 0 / Blo 100 / Bup 400 /
  timeout 0 / action 0` and that the EMS restoration obligation/verification
  fields did not change; resume is refused if the selector restoration journal
  is still pending; resume never writes the inverter operating profile;
* the live adapter uses the existing exclusive local acquisition owner for all
  FC03 reads and owner-scheduled cycle slack, and one injected dedicated
  gateway command client for the two possible selector writes. New on-demand
  reads and scheduled PCU polling are deferred while the transaction is active.
  The transaction advances the existing owner one cycle at a time without
  holding its lock across the whole sequence, yielding briefly between cycles so
  snapshot/controller readers are not starved.

## 2. Exact restricted gateway command rule and dedicated credential

Implemented in `gateway/config.py`, `gateway/protocol.py`,
`gateway/ownership.py`, `gateway/channels.py` and `gateway/server.py`:

* optional `[command] commissioning_token_file` (owner-only file; must be
  distinct from read, manual command and autonomous command tokens);
* exact rule key `(0x6044, 1, FC16)` with `allowed_values = [1, 2]` only;
* rule kind `pcu_selector`, credential scope `commissioning_control`;
* restricted configuration identity: `device_id="inverter_home"`,
  `firmware="V120005"`, `protocol_version="01.36"`, channel `inverter_1`,
  slave 1 only;
* manual and autonomous credentials cannot execute the selector rule; the
  commissioning credential cannot execute any other command rule, and cannot
  acquire manual/autonomous ownership;
* `autonomous_rule_for(0x6044,1)` returns `None`, so the autonomous credential
  has no selector-write permission;
* gateway ownership lease tracks `commissioning_selector_write_count`; the
  channel dispatch boundary atomically consumes one write and rejects a third
  selector write on the same commissioning lease with
  `commissioning_write_limit_exceeded` before serial dispatch (at most two
  selector writes per transaction/lease, including failed/uncertain attempts);
* normal FC03 reads and duplicate/replay protections are unchanged.

Exact gateway config additions after operator approval (keep all existing
read intervals, command rules and tokens byte-for-byte unchanged):

```toml
[command]
# existing token_file/autonomous_token_file/channel/slave_id/device_id/
# firmware/protocol_version/expected_serial_path and existing rules unchanged
commissioning_token_file = "~/.config/ari-sofar-gateway/pcu_commissioning.token"

[[command.rules]]
register_address = 0x6044
width = 1
function_code = 16
allowed_values = [1, 2]
```

The dedicated gateway token must be a new random owner-only file (`0600`) and
must not equal any existing token. Use the operator's real owner-only path;
example paths here use `~` and contain no credential values.

## 3. Dedicated local commissioning authorization

`local_acquisition/pcu_commissioning.py` implements a short-lived owner-only
JSON authorization (`~/.config/ari-sofar-local-acquisition/pcu-commissioning-authorization.json`,
expected path configurable). Required fields/bindings:

```json
{
  "schema": "ari_sofar_pcu_commissioning_authorization_v1",
  "authorization_id": "ari-pcu2-stage2-<timestamp>-<suffix>",
  "operator": "<operator>",
  "purpose": "ARI PCU 2 single supervised investigation",
  "device_id": "inverter_home",
  "firmware": "V120005",
  "protocol_version": "01.36",
  "gateway_channel": "inverter_1",
  "slave_id": 1,
  "gateway_address": "127.0.0.1",
  "gateway_port": 18080,
  "expected_serial_path": "/dev/serial/by-id/<ARI exact serial path>",
  "command_token_file": "~/.config/ari-sofar-gateway/pcu_commissioning.token",
  "issued_at": "<UTC ISO>",
  "expires_at": "<UTC ISO; <=3600 s validity>",
  "original_selector": 1,
  "target_selector": 2,
  "allowed_values": [1, 2],
  "max_selector_writes": 2,
  "expected_population": 2,
  "expected_pcu1_identity_raw_words": ["<11 exact Stage 1 raw words from private evidence>"],
  "explicit_write_authorization": true,
  "operator_on_site": true,
  "independent_shutdown_ready": true
}
```

An authorization is single-use for the journal: reusing the same
`authorization_id` after completion is refused; a fresh explicit authorization
is required for any future run. The gateway command token file must also be
owner-only.

## 4. Durable selector restoration journal and interrupted recovery

`SelectorRestorationJournal` stores an independent owner-only journal at
`~/.local/state/ari-sofar-local-acquisition/pcu-selector-restoration.json`
(not the EMS controller original snapshot). It is atomically written, fsynced
and directory-fsynced before each selector FC16 transmission:

* `selector_writes_used`/`remaining_selector_writes` cap the whole transaction
  at two;
* each reservation before transmission records value, action and
  `reserved_before_transmission`, sets `restoration_required=true`, and fsyncs;
* target/restore outcomes are recorded after return or exception, including
  `not_transmitted`, `outcome_uncertain` and gateway failure categories;
* the obligation clears only after fresh selector `[1]` plus original PCU 1
  identity raw-word verification; verification entries are appended;
* the journal is sha256-protected and fails closed if tampered/corrupt;
* process crash after target reservation leaves the journal pending and a new
  normal transaction refuses to start (`pcu_restoration_journal_pending`);
* supervised `recover_pending_restoration` first reads selector + identity;
  if already original/verified it clears with no write; otherwise it consumes
  the one remaining restoration write (never a third), verifies selector +
  original identity, and clears only on success. Uncertain/failed restoration
  leaves `restoration_required=true`, keeps EMS in manual ownership, and makes
  no automatic retry. If both write budget slots are consumed without
  verification, the blocker remains for operator-supervised exact restoration.

## 5. Live adapter, one-shot capture and energy-balance comparison

`PcuLiveCommissioningCoordinator` implements the live adapter over the existing
`PcuInvestigationTransaction` and `LocalAcquisitionOwner`:

* preflight verifies authorization freshness, no pending journal, gateway
  ownership state, EMS profile and restoration fields;
* captures PCU 1 identity/state/temperatures/electrical, PCU 2
  identity/state/temperatures/electrical, restored selector + PCU 1 identity,
  with raw words, request/response timestamps and full step records;
* the `before_step` pre-dispatch hook validates population=2, selector=1 and
  PCU 1 identity raw words against the authorization before journal creation;
* adjacent owner snapshots during the transaction preserve inverter battery
  and BMS realtime/alarms/protection/battery-limit/mode/schedule raw blocks and
  timestamps without additional Modbus requests;
* `build_pcu_energy_balance` produces
  `ari_sofar_pcu_energy_balance_v1`: inverter battery power, PCU 1/PCU 2
  low-side power, each module's low-side voltage × current, sum, apparent
  residual (power-word and V×I definitions), capture timestamps and maximum
  skew, per-register resolution (PCU power 10 W/LSB, current 0.1 A, voltage
  0.1 V; battery power 10 W/LSB, current 0.01 A, voltage 0.1 V) and explicit
  limitations: sequential not simultaneous, adjacent battery cycle, V×I
  quantization, no PCU high-side current/power/efficiency register, unresolved
  module aggregate scope; the residual is **not** conversion loss/efficiency.
* the consolidated result is published through the existing owner snapshot;
  the Stage 1 approved Viewer projection remains module-scoped sequential, not
  simultaneous, and does not integrate one-shot captures into continuous
  energy.

Opt-in local API endpoint (disabled by default; dedicated local commissioning
token distinct from the snapshot/read token; snapshot/controller tokens cannot
use it): `POST /v1/pcu-commissioning/{preflight,run,recover}` with empty JSON
body. Authority comes only from the owner-only authorization file; request
bodies cannot override paths/tokens. Normal monitoring endpoints and the
read-only service contract remain unchanged while disabled.

## 6. Deployment, rollback and exact supervised live commissioning procedure

### Preconditions and approval

1. Operator approval of this consolidated deployment + single Stage 2
   supervised investigation (completed under the recorded approval).
2. Confirm ARI only; Labor untouched; Stage 1 evidence still matches; permanent
   EMS `3/0/100/400`, timeout/action `0/0`, autonomous lease healthy,
   `write_count_boot=7`, restoration obligation preserved.
3. Create dedicated owner-only files (0600):
   * gateway `~/.config/ari-sofar-gateway/pcu_commissioning.token`
     (distinct from read/manual/autonomous tokens);
   * local acquisition `~/.config/ari-sofar-local-acquisition/pcu-commissioning.token`
     (distinct from snapshot API token);
   * short-lived authorization JSON bound to the Stage 1 identity raw words.
4. Back up remote gateway config and local acquisition deployment/config; record
   SHA-256 and token-file hashes (not contents).

### Deployment (separate approved maintenance window)

1. **Gateway**: add only `commissioning_token_file` and exact
   `[[command.rules]]` `0x6044/1 FC16 [1,2]`; keep all existing read intervals
   (74), command rules, credentials and server settings unchanged; validate
   with `ari-sofar-gateway --config ... --check`; atomic replace mode 0600; one
   controlled gateway restart; verify reachable session, 74 intervals, old
   command rules identical, `commissioning.configured=true`,
   `commissioning.rules` exact selector only, autonomous rules contain no
   0x6044, no quarantine, zero command writes.
2. **Local acquisition**: deploy reviewed code build containing
   `pcu_investigation.py`, `pcu_commissioning.py`, owner/api changes; back up
   previous venv/deployment; add disabled-by-default `[pcu_commissioning]`
   section with `enabled=true`, fixed paths, controller address/port and
   existing controller configuration token file path (exact path verified on
   Omarchy); ensure local commissioning token file mode 0600; validate via
   `ari-sofar-local-acquisition --config ... --check`; one controlled local
   acquisition restart under approved maintenance; verify controller returns
   `active_regulation`, `recovery_required=false`, lease reacquired, profile
   `3/0/100/400`, restoration obligation preserved, `write_count_boot=7`,
   protection blocks fresh, no persistent EMS failure.
3. **Preflight only**: `POST /v1/pcu-commissioning/preflight` with dedicated
   local commissioning token and empty body `{}`; require `ready=true`,
   `blockers=[]`, no pending journal, profile matches, gateway ownership as
   expected. If any blocker: stop and roll back deployment.

### Single supervised investigation

1. Operator present; maintain direct supervision and readiness to restore.
   Start once via dedicated local commissioning token:
   `POST /v1/pcu-commissioning/run` body `{}`. Do not resend on client timeout
   or error; inspect journal/controller/snapshot status first (same
   authorization cannot be reused).
2. Expected bounded behavior: controller manual-control handover releases
   autonomous gateway lease; commissioning lease acquired; one
   `0x6044=[2]` write; selector/identity verification; PCU 2 state/temps/
   electrical capture; one `0x6044=[1]` restore write; selector + PCU 1 identity
   verification; commissioning lease released; controller autonomous start
   resumed with profile/restoration unchanged.
3. Acceptance gates: outcome `success`, `ok=true`, `restoration_verified=true`,
   journal completed and `selector_writes_used=2` (or fewer if failure before
   transmission verified read-only), PCU 1 identity matches Stage 1 baseline,
   PCU 2 identity distinct and fresh, PCU 1/2 raw words/timestamps preserved,
   adjacent battery/BMS telemetry and energy balance present with limitations;
   gateway command-write attempts ≤2 and acknowledged as applicable; controller
   `active_regulation`, `recovery_required=false`, `write_count_boot=7`,
   profile `3/0/100/400`, restoration obligation preserved; protection fresh;
   no persistent EMS failure; Labor untouched; no continuous module-2 energy
   integration fabricated.

### Failure/recovery handling (no blind retry)

* If the request returns failure, client disconnects/times out, or process
  crashes, do **not** retry the target write or reuse the authorization.
* Inspect the durable selector restoration journal. If `restoration_required`
  is true/pending, run `POST /v1/pcu-commissioning/recover` body `{}` once under
  supervision using the dedicated local token and a valid authorization bound
  to the same PCU 1 identity. Recovery reads selector + identity first; it only
  issues the one remaining restoration write if needed, verifies selector=1 +
  original identity, and resumes autonomous EMS only after verification.
* If recovery reports no write budget or restoration/read failure, autonomous
  EMS stays in manual ownership; perform operator-supervised exact restoration
  `0x6044=[1]` via the dedicated gateway commissioning credential/ownership and
  verify selector + PCU 1 identity before any further action or rollback.
* Keep the journal until verified completion; never delete a pending journal.

### Rollback

* **Before any selector transmission**: restore previous local acquisition
  deployment/config and previous gateway config backup (Stage 1 read allowlist
  74 intervals retained; selector commissioning rule/token removed) with
  controlled restarts; verify EMS active, profile/restoration/write counters
  unchanged, no selector write occurred.
* **After success**: disable the local commissioning endpoint/config (and,
  under separate approval/rollback step, remove the gateway selector rule and
  dedicated token), keeping evidence and Stage 1 read intervals; verify EMS
  profile/lease/restoration and `write_count_boot` unchanged.
* **After failure/uncertain write**: do not roll back or delete the selector
  journal until selector=1 and original PCU 1 identity are verified. If exact
  approved restore command itself fails/uncertain, stop and keep operator
  supervision; no automatic retries.

## 7. Focused synthetic validation and remaining blockers

Focused tests cover exact gateway rule/credential scoping, autonomous
ownership conflict/no-bypass, maximum two writes per commissioning lease,
durable journal reservation/corruption/single-use authorization, crash
recovery, uncertain acknowledgement/restoration failure, live coordinator
handover/resume, identity-mismatch restore, target-write-not-transmitted
verification, energy balance/limitations, Model/Viewer projection and the
opt-in local API token separation. Command ownership, PCU telemetry and
snapshot projections were rerun; no full regression suite was run.

The supervised deployment and single PCU 2 investigation were executed with
the dedicated owner-only tokens and short-lived authorization; private raw
evidence remains outside Git under ignored `.private-evidence/`. The temporary
commissioning authorization was removed and the local endpoint disabled after
successful completion. Measurement limitations (sequential capture,
adjacent-cycle battery/BMS comparison, PCU low-side 10 W/LSB quantization,
absent PCU high-side current/power/efficiency) remain explicitly documented
and are not claimed resolved by Stage 2.
