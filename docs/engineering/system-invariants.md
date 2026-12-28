# System and engineering invariants

Permanent cross-cutting rules for the ARI SOFAR monitor. `AGENTS.md` is the
concise agent entry point; topic contracts and validation detail remain in the
linked documents. Preserve existing behavior and architecture unless a change
is explicitly scoped to alter them.

## Change discipline and status vocabulary

- Preserve working functionality, public contracts and architectural
  boundaries; make minimal, scoped changes and avoid speculative rewrites.
- Reproduce a confirmed defect with a focused synthetic regression test before
  correcting it. Every confirmed incident requires a relevant regression test.
- Targeted tests are mandatory by default. `scripts/test.sh component` and
  `scripts/test.sh full` / `release` require explicit operator approval for
  each run; never start them automatically because a diff is broad or a
  repository guideline suggests it. Operator instructions override repository
  defaults.
- Never repeat successful tests when neither the relevant source nor its
  dependencies changed. Rerun only checks directly affected by later edits.
- Documentation-only changes require `scripts/test.sh docs` and
  `git diff --check` only; no pytest or compile.
- Distinguish status precisely in records and reports:
  - **Implemented**: source/configuration exists.
  - **Tested**: named synthetic/focused/offline checks passed.
  - **Deployed**: installed in the named runtime/deployment revision.
  - **Operationally verified**: observed in live operation with recorded
    evidence and acceptance conditions satisfied.
  Never report one status as another.
- Never access `/mnt` for backups, evidence, cleanup, temporary files or any
  other purpose. Use approved temporary paths outside the repository when
  needed.
- Do not open production configuration, databases, credentials, services,
  serial ports, gateways, inverters or loggers during development or testing;
  use isolated temporary databases and fake/loopback fixtures. Never commit
  secrets, serials, private evidence or databases.

## Safety boundary

- **Read-only acquisition is the default and FC03-only.** Acquisition,
  diagnostics, metadata discovery, CHINT passive capture, EMS research and
  browser/API views never write to an inverter or logger. Only reviewed
  allowlists plus fresh capability masks authorize optional reads; a catalogue
  entry or manufacturer `RW` label is not write authority.
- **Physical control is separate, explicit and opt-in.** It requires
  per-device configuration and commissioning, exact device/firmware/channel/
  slave/scope binding, owner-only short-lived authorization, separate gateway
  write rules/tokens, fresh preflight evidence, acquisition pause/drain, scope
  revalidation, immediate FC03 readback, hash-chained audit and durable
  restoration/recovery obligations. SOLARMAN v5 is never a write transport;
  there is no generic register write or unrestricted gateway endpoint.
- Physical commands never retry automatically. Unknown/uncertain outcomes fail
  closed for read-only reconciliation; no blind replay or invented authority.
- Fail closed on missing, stale, malformed, inconsistent, unauthorized or
  ambiguous evidence. Missingness is never zero, an unavailable block is never
  proof of a clear state, and one device's failure never stops another worker.
- Keep register definitions, limits, command policies, authorization
  requirements and device permissions unchanged without separate explicit
  approval.

## Ownership and single-owner access

- One local acquisition owner owns each active channel; browser/WebSocket
  clients are query/display only except explicit operator-authorized physical
  control requests through the bound control API/command gateway.
- Only the configured active interface is opened, owned and polled. Inactive
  interfaces are never polled; there is no automatic fallback or runtime
  switching. Preserve RS485 20 ms gap, serialization, bounded timeouts,
  quarantine/late-response safeguards and no automatic retries.
- Gateway read/command ownership, local leases, per-device locks, manual
  priority and conflict yield behavior are safety controls. Verify ownership
  before active readiness and immediately before protected dispatch; never
  bypass, steal, broaden or weaken ownership.

## Restoration and recovery

- Capture and preserve an immutable original-configuration snapshot with
  provenance/digest before physical writes. The standing restoration
  obligation remains distinct from an unresolved write or failed restoration.
- Writes are change-only, ordered, readback-verified and bounded by reviewed
  write-management limits (explicit legacy per-boot budget or reviewed rolling
  normal-write window plus cooldown; restoration is a separate guaranteed
  emergency allowance); timeout/action remains untouched unless separately
  authorized. Preserve restoration obligations across errors, restarts and
  communication loss. Normal profile edits while active are explicit
  review/confirm change-only operations that do not require takeover, mode
  changes or intermediate restoration.
- `Stop & Restore` is the explicit emergency restoration path; it revalidates
  authorization, ownership and captured original state live. Failed/uncertain
  restoration requires durable failure/recovery state, read-only reconciliation
  or fresh-preflight restoration as applicable, never blind retry.
- Preserve hash-chained audit, recovery capture durability and incident/
  evidence records. See [EMS safety and recovery](../reliability/ems-safety-and-recovery.md).

## Bounded communication recovery

- Communication failures, timeouts, unexpected/late bytes and ambiguous frames
  are bounded, explicit outcomes; preserve raw failure evidence and never
  fabricate values. Gateway/channel quarantine is conservative and bounded.
- Temporary mask reacquisition, missing/stale communication evidence and
  missing operating state are bounded recoverable degradation, not an inverter
  transition and not an immediate terminal fault. Writes remain suspended and
  regulation stays unconfirmed while degraded.
- Require fresh, coherent preflight evidence from one acquisition generation;
  reject mixed or unknown snapshot generations and never accept unsupported or
  malformed contract evidence as transient. Resume automatically only after
  complete, validated, matching evidence; confirmed safety/configuration
  failures and exhausted recovery limits remain terminal faults.
- Preserve ownership, write budgets and restoration obligations during
  degradation and release ownership on terminal fault/limit exhaustion. See
  [EMS controller](../ems-controller.md) and the
  [Phase 8.6 review](../research/phase8-6-ems-transient-resilience-review-20261227.md).

## Measurement integrity

- Measurement first: persist raw unsigned words before decode, preserving
  exact response bytes/words, timestamps, timing, repeats and unusual/missing
  values. Separate raw, decoded and calculated/estimated layers with
  catalogue/decoder provenance; decode/storage failure is not communication
  failure.
- Preserve signs, units, formulas, phase identities, historical causality and
  catalogue/decoder versions. Missing/stale/unsupported/withheld values remain
  explicit and distinct; no clamping, zero-fill or retrospective rewriting.
- Schema v9 migrations are additive/versioned with evidence-preservation tests.
  Retain acquisition/retention/backup/export contracts and read-only query
  behavior. See [Measurement integrity](../measurement-integrity.md) and the
  [contract](../reliability/measurement-integrity-contract.md).

## Firmware semantics and capability masks

- Register meaning is firmware/catalogue-specific. Preserve raw words and
  unknown enum/bit values numerically; inferred mappings, firmware-default
  thresholds and provisional semantics remain explicitly qualified.
- Capability masks gate reads and supported calculations; unsupported words
  are never requested or treated as measured zero, and absence by mask is not
  proof of fault-free or physically absent state. Unverified firmware
  applicability and unknown alarm bits remain fail-closed blockers.
- Do not silently promote diagnostic/research/unverified values into
  production measurements, control inputs or energy totals. See
  [Firmware compatibility](../firmware-compatibility.md),
  [capability masks](../capability-mask-semantics.md) and
  [register validation](../register-validation.md).

## Energy accounting

- Use the shared `energy_accounting.py` contract: half-open `[start, end)`
  intervals, only fully contained source chunks, explicit coverage/exclusions,
  no extrapolation, and no integration across invalid/stale/failed/gapped
  evidence.
- Preserve directional semantics: positive/negative magnitudes integrate exact
  piecewise-linear segments with analytic zero-crossing split, never trapezoids
  of clamped endpoints; `net = positive + negative` with signed API
  convention. Unsigned channels reject negative values. Keep reported and
  phase-summed quantities distinct.
- Repeated snapshots/captures add no energy; invalid attribution, stale data,
  conflicts and restarts break continuity. PCM/PCU energy uses actual capture
  timestamps and per-module independence, never cached snapshot cadence.
  Device-reported counters never replace sample-integrated energy. See
  [Energy accounting contract](../reliability/energy-accounting-contract.md)
  and [Energy balance](../energy-balance.md).

## Lightweight, local-first operation

- Keep autonomous/owner operation independent of Workstation/Viewer
  availability. Prefer RAM-first bounded live state, compact summaries,
  checkpoints and local loopback authenticated APIs owned by the acquisition
  host; no heavyweight services or unnecessary polling loops.
- Bound memory, disk, history, logs, queues, retries, timeouts and worker
  counts. Preserve independent workers and isolation so one failed device,
  optional feature or browser client cannot stall essential acquisition,
  protection monitoring or restoration.
- Optional features remain disabled by default unless explicitly commissioned
  and approved. Keep local owner persistence/evidence owner-only. See
  [RAM-first storage](../ram-first-storage.md) and
  [shared acquisition](../shared-acquisition.md).

## Deployment and compatibility

- Preserve legacy configuration readability, compatibility wrappers, schema
  migration chains, API/UI contracts, themes, catalogs, historical evidence
  and existing safety authorization/restoration/recovery behavior.
- Deployment uses immutable, version-consistent owner-only runtime snapshots
  with revision reporting and rollback/backup evidence. Deployment, restart,
  configuration changes and physical commissioning require separate explicit
  authorization; committing code or research never authorizes deployment.
- Never rewrite published history/tags or force-push; review and stage explicit
  files individually. Keep research publication independent of production
  deployment. Report implemented/tested/deployed/operationally verified status
  precisely, including any remaining deployment or acceptance gates.
