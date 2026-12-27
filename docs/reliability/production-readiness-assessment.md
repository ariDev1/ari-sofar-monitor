# Consolidated Production Readiness Assessment — Phase 8.3

Status: **offline/read-only engineering assessment, 2026-12-26**, baseline
`f5b61a0`, application version `0.11.0`, schema v9. This assessment reviews all
findings from the [production reliability audit](production-readiness-audit.md),
[measurement integrity audit](measurement-integrity-audit.md) and the
[findings register](findings-register.md), together with the Phase 8.2A–8.3
validation records.

No production configuration, database, permission, systemd unit, service,
backup, compaction, deployment, restart, hardware communication or physical
control was performed. No full release regression or long-duration observation
was run. All implementation evidence remains **offline/synthetic verified**;
none of the remediation commits has been production deployed or production
verified in this work.

## 1. Verdict

### Production deployment: **NO-GO**

Do not deploy this branch to production services or claim unattended 24/7
monitoring/scientific acceptance today. The code-level remediation and
synthetic acceptance harness are substantially complete, but production
deployment is blocked by unresolved operational prerequisites and missing live
acceptance evidence:

1. **No production deployment or production verification** of the Phase
   8.2A–8.3 remediation commits; the production state described by the audit
   (older running revision, legacy storage footprint, custom unit drift,
   permissive existing file modes, and no verified backup) is unchanged by this
   work.
2. **No verified complete backup/restore set or restore rehearsal.** Current
   capacity is insufficient for a complete set plus the required reserve
   (~13.35 GB stores, ~11 GB free, 4.5% free vs the ≥5%/1 GiB reserve), and no
   external/off-site destination is attached.
3. **No production configuration/unit/permission/linger/launcher reconciliation.**
   Strict config validation, hardened unit/tunnel templates, owner-only
   permissions, immutable launcher units and dependency environment refresh
   have not been applied to production; the Viewer auto-start vs Labor-tunnel
   intent contradiction and installed tunnel drift remain unresolved.
4. **No live 72-hour or seven-day acceptance evidence.** No authorized
   point-in-time restart, isolated staging crash/power-loss/reboot drill,
   backup/restore drill, tunnel/browser reconnect, retention rollover,
   cross-host compatibility verification or long-duration resource/soak
   evidence exists. The Viewer <200 MB/24 h embedded-readiness target and
   embedded hardware choice remain unproven.
5. **Dependency lock artifact hashes and production mirror verification are
   incomplete**; `requirements.lock` pins exact versions and supports inline
   hashes, but production artifact hashes have not been populated/validated
   offline.
6. **Physical-control and scientific boundaries remain separately gated.**
   Automatic dual-PCU selector switching stays disabled; no physical re-trial
   or scientific energy sign-off/gateway direct-selector audit work is
   authorized by this assessment.

### Conditional GO scope

**Conditional GO only for isolated staging deployment and prerequisite
preparation** after operator approval: use the backup/verification tooling on
synthetic or isolated fixtures, apply and validate shipped templates and
permissions in staging, run deterministic/focused tests and the acceptance
harness in accelerated/staging mode, and complete the production backup and
rehearsal checks on isolated/external targets before any production
maintenance.

## 2. Findings review across all phases

All 58 original findings (P0 1, P1 21, P2 28, P3 8) plus Phase 8.2B findings
READY-01..READY-03 are tracked in the
[findings register](findings-register.md). No finding is `Production verified`.

| Work package | Findings | Current state / evidence | Remaining production gate |
|---|---|---|---|
| WP-00 | Containment | Operational safety state, no code remediation | Keep automatic dual-PCU disabled, selector `[1]`, restoration obligation intact, no new physical experiment |
| WP-01 | EMS-01..04, 09..12 (incl. P0 EMS-01) | Offline/synthetic verified, commit `198d452` | Controller/local-acquisition/gateway/Viewer deploy; coordinated consumer verification; keep physical writes disabled |
| WP-02 | EMS-05..08, 13 | Offline/synthetic verified, commit `198d452` | State/original-snapshot backup, state-format upgrade, deployment and isolated crash/restart drill; no controller restart during transition/restore until deployed |
| WP-03 | MI-01, 03..08 | Offline/synthetic verified, commit `2b25b33` | Omarchy local acquisition + Viewer deploy/restart; live attribution/mask/provenance acceptance |
| WP-04 | MI-02, EN-01..07 | Offline/synthetic verified, commit `2b25b33` (EN-07 tooling `3190c2f`) | Viewer/Omarchy deploy; historical summary/rollup labels preserved; live energy/uncertainty sign-off; no evidence rewrite |
| WP-05 | ACQ-01..04 | Offline/synthetic verified, commit `dafe055`/`8d2ebbc` | Viewer/local acquisition deploy/restart; live concurrent API/snapshot/cadence acceptance |
| WP-06 | NET-01..05, RES-01..03 | NET/ACQ offline verified; RES-01 and RES-03 remain `Implemented` | Deploy; 24 h/resource soak and embedded budget decision outstanding; slow-fsync/durability acceptance; tunnel unit update authorized maintenance |
| WP-07 | STG-01, 06, 07 | Offline/synthetic verified, commit `277cb02` | Capacity/backup first; operator-approved compaction/reclamation/rebuild decision; production write-rate/footprint soak; legacy `auto_vacuum=NONE` stays until approved rebuilt copy |
| WP-08 | STG-02..05 | Offline/synthetic verified, commit `277cb02` | Viewer/local acquisition deploy/restart; selector audit journals in backup; production disk-full/journal drill; RAM-only remote reception labels remain; direct gateway-only selector invocation outside local clients still text-logged and separately gated |
| WP-09 | DEP-05 | Offline/synthetic verified, commit `5c3c1d0` | External capacity, complete production backup set, `verify`, isolated restore rehearsal, approved backup timer/service; Omarchy live inventory and private-research retention scope decision |
| WP-10 | DEP-01..04, 06..10 | Offline/synthetic verified, commit `5c3c1d0` | Apply templates/config/units/permissions/launcher/dependency environment during authorized maintenance; resolve DEP-08 intent; verify live compatibility matrix; populate lock artifact hashes |
| WP-11 | DEP-11 | Offline/synthetic verified, Phase 8.3 implementation commit (see [Phase 8.3 validation](phase8-3-validation.md)) | Run authorized staging drills and live 72 h/7-day read-only observation with pre-registered thresholds and no unexplained failures; operator/independent sign-off |
| Phase 8.2B | READY-01..03 | READY-01/02 offline verified, commit `6b8a4c1`; READY-03 investigated | Deploy/verify readiness consumers in staging/live; READY-03 optional cleanup only |

### Notable residual limits

- **RES-01/RES-03** remain `Implemented`, not offline/production accepted:
  Viewer RSS ~848 MB with 1.0–1.8 GB peaks was only synthetically bounded; the
  24 h/<200 MB soak and embedded target are unproven, and one ~200 ms lease
  fsync plus deliberate PCU journal fsync semantics remain in the cycle.
- **STG-04** direct gateway-only selector-rule invocation outside
  local-acquisition clients remains gateway-text-logged; bringing it under the
  durable selector audit chain needs separate authorized gateway audit work and
  physical-control approval.
- **Physical hardware behavior** (real inverter power-cycle/post-restart
  Passive behavior, long-duration communication loss, BMS/pack semantics and
  any automatic dual-PCU re-trial) remains unverified and is not authorized by
  this assessment.
- **Historical evidence** is preserved without rewriting: older summaries/
  rollups/percent labels keep explicit version/label semantics; corrected
  calculations are reported separately.

## 3. Exact deployment prerequisites and blockers

### B1 — Operator approval and containment confirmation (blocker)

Before any update or maintenance:

- explicit owner authorization and maintenance window;
- read-only confirm `[pcu_dual] enabled=false`, gateway
  `pcu_telemetry.configured=false`/no selector command rules, selector `[1]`,
  no pending selector restoration obligation, and current autonomous Fixed
  Passive state/original restoration snapshot preserved;
- do not restart the controller during `starting`/`restoring` until WP-02
  state-failure fixes are deployed and verified in staging;
- freeze physical experiments and keep gateway/control write rules disabled.

### B2 — Capacity, complete backup, restore rehearsal and rollback bundle (blocker)

- Provision independent external/off-site storage with enough capacity for the
  complete private store set plus working space and reserve (planning target
  roughly 50–100 GB depending on retention/private-evidence scope; do not treat
  the target as authorization to delete evidence).
- Resolve the current capacity blocker: main measurement DB ~10.0 GB
  (~93% freelist), EMS research DB ~3.17 GB (~95.9% freelist), control audit
  ~151 MB, System Log and sidecars, with only ~11.3 GB free (4.5% vs ≥5% and
  ≥1 GiB reserve).
- Produce a complete backup set using the WP-09 inventory/profile/asset
  mechanism (including all stores/sidecars, selector audit journals,
  restoration/authorization/deployment/state directories) to the independent
  destination; run `validate`/`verify`/rehearsal to new paths on separate
  storage; verify hashes, modes, SQLite integrity/FKs, audit chains,
  restoration obligations and evidence equality.
- Preserve a verified rollback bundle; only after verified backup/restore may
  any approved compaction, legacy store rebuild, snapshot pruning (existing 92
  snapshots ~882 MB) or retention cleanup proceed. No production cleanup or
  backup execution was done here; backup service/timer examples remain
  placeholders and must not be enabled until reviewed.

### B3 — Production config, schema, units, tunnel and permissions (blocker)

- Validate and correct production main config under DEP-06 strict keys/types;
  run shipped `--check` for gateway/local-acquisition/controller configs;
  verify schema guard/version and strict compatibility matrix offline against
  production snapshots/copies before activation.
- Reconcile installed systemd **user** units to the shipped templates:
  `UMask=0077`, `StateDirectoryMode=0700`, `ExecStartPre ... --check`,
  snapshot-only launcher/`%h` paths, no `ProtectHome=yes`/User mismatch;
  update tunnel units to `NoNewPrivileges=yes`, dedicated `ari_viewer` identity
  and pinned known-host options; decide and apply DEP-08 auto-start/Labor
  tunnel intent, linger and unmanaged enabled-unit reconciliation.
- Run `audit-permissions`; after explicit confirmation remediate existing
  production evidence DBs/sidecars/retention state/old config backups to
  `0600`/`0700` without following symlinks. Ensure newly created private files
  use the deployed create-time hardening.
- Update installed launcher/unit wiring to the immutable state-owned launcher
  contract and verify dirty/corrupt working tree cannot affect the running or
  restarted snapshot. Keep logs/state private and rotate any old exposed
  backup/config copies only under approved procedure.

### B4 — Reproducible dependency environment and version/revision identity (blocker)

- Populate/approve artifact hashes for the production package mirror in
  `requirements.lock` (or explicitly document/approve the mirror constraint
  policy); verify the transactional per-digest virtual environment and exact
  pinned distributions/Python requirement against the production deployment
  mirror; do not mutate the active environment before validation.
- Confirm manifest revision/version, installed distribution metadata,
  `pyproject.toml`, `/api/v1/version`, `/api/v1/application` and
  `/api/v1/compatibility` agree after deployment. The Viewer header must show
  the actual serving manifest's seven-character revision with full hash on
  hover, never the mutable working-tree HEAD.
- Record any approved mixed-revision exception; no unapproved cross-host
  contract mismatch is allowed.

### B5 — Isolated staging drills before production maintenance (blocker)

Run isolated/staging exercises, not production stress:

- deploy candidate snapshot with shipped units/config/tokens/permissions and
  run strict config/`--check`, compatibility matrix, private-permission audit
  and backup/recovery checks;
- graceful stop/restart, SIGKILL/power-loss-like mid-transaction recovery,
  disk-full/read-only filesystem handling, corrupted/missing schema fail-closed
  behavior, dirty-root launcher restart, systemd user reboot/linger/unit order;
- WP-09 complete backup/verify/restore rehearsal to new paths;
- resource/concurrent-client load and acceptance-harness smoke/accelerated
  profiles; verify no physical writes or added device requests.

### B6 — Authorized production deployment and maintenance (blocker)

After B1–B5 and explicit approval:

- deploy the verified snapshot with writes/physical control disabled; back up
  EMS state and original restoration snapshot first; preserve existing
  evidence; follow approved service order and rollback plan;
- reconcile config/units/tunnel/token/permissions/linger and dependency
  environment as above; restart services only in the approved window; verify
  readiness/health, running revision/version, schema, private modes, storage
  reserve and deterministic reference results; do not enable automatic
  dual-PCU or any physical rule.

### B7 — Live 72-hour and seven-day acceptance (blocker)

Use the Phase 8.3 harness from a separate private run directory, with
pre-registered thresholds before start (never relaxed after a failure):

1. **Preconditions:** B1–B6 complete; verified backup/rollback bundle;
   automatic dual-PCU disabled; no unresolved restoration; approved read-only
   observer cadence and per-owner PID/URL configuration for ARI Omarchy and
   Labor Toshi (`--owner-config`, with per-owner summary database/checkpoint/
   watch paths and optional non-gating Viewer probe); database/checkpoint/backup
   recovery validation configured.
2. **72-hour run:** `python -m ari_sofar.acceptance observe --profile 72h
   --owner-config /path/to/owners.json ...` (or `ari-sofar acceptance observe
   ...`) with explicit per-owner evidence, optional `--backup-manifest`,
   `--thresholds` pre-registration and private `--run-dir`; only read-only owner
   API GETs/local SQLite queries/checkpoint validation; no write, config,
   service or maintenance action. Continuous Viewer SQLite recording and Viewer
   uptime are not required (an optional Viewer probe is informational only).
   Review evidence daily; classify any external outage explicitly with
   annotations; no unexplained gaps/errors, provenance/PCU/energy violations,
   writes, resource leak, storage reserve breach or version drift.
3. **Seven-day run:** `--profile 7d` under the same invariants after 72 h
   passes, plus authorized isolated/staging crash/power-loss/reboot drill,
   one authorized production read-only restart (no physical write), one
   browser/tunnel reconnect, one retention rollover, one complete verified
   backup/restore rehearsal, deterministic reference before/after comparison
   and live uncertainty review.
4. **Sign-off:** operator and independent reviewer evidence package with
   thresholds, raw/compact metrics, all gaps/failures classified, and explicit
   unproven-items list. Any unexplained failure fails acceptance; only then can
   the system be considered accepted for unattended read-only monitoring.

### B8 — Separately gated physical/scientific follow-ups

- Automatic dual-PCU/EMS physical re-trial requires a new explicit operator
  authorization, staged deployment of WP-01/02/03/04/08, physical safety
  readiness and bounded commissioning procedure; passing this read-only
  acceptance does not authorize physical writes.
- Gateway direct selector-rule audit/command review is separate authorized
  work (STG-04 limitation).
- Scientific energy conclusions require live deterministic/reference and
  uncertainty review including unresolved BMS/pack semantics; historical
  summaries remain labelled, not rewritten.

## 4. Acceptance harness invocation summary

```bash
# Focused synthetic acceptance suite (isolated temp fixtures, no production)
scripts/test.sh focused tests/test_phase8_3_acceptance.py

# Read-only SQLite/backup recovery validation
python -m ari_sofar.acceptance recovery --database /path/to/store.sqlite \
  [--backup-manifest /path/to/manifest.json]

# Authorized read-only observation (start only after all preconditions above)
python -m ari_sofar.acceptance observe --profile 72h \
  --owner-config /path/to/acceptance-owners.json \
  --run-dir /path/to/private/acceptance-run-72h \
  --thresholds /path/to/pre-registered-thresholds.json
# acceptance-owners.json lists independent ARI Omarchy and Labor Toshi owner
# URLs/tokens/PIDs/summary SQLite/checkpoint/watch paths; an optional Viewer
# probe URL is informational and never required for uptime.

# Recompute pass/fail without changing pre-registration
python -m ari_sofar.acceptance validate --run-dir /path/to/private/acceptance-run-72h
```

The run helper issues only GET requests and read-only SQLite opens with the
sidecar guard, writes owner-only evidence (`0700` directory, `0600` files), and
fails closed on unexplained gaps/errors, provenance/timestamp/decode/storage
violations, read-only-boundary violations, resource/disk/WAL growth, version/
revision drift or recovery-validation failure. The seven-day profile is
`--profile 7d`; `--profile custom --duration-seconds ...` is only for
synthetic/smoke validation and is marked not production-acceptance-eligible.

## 5. Final decision

**NO-GO for production deployment today.** The implementation and synthetic
acceptance evidence justify preparing an isolated staging deployment and
executing the prerequisites above. Production deployment becomes a **GO** only
when B1–B5 are evidenced, B6 maintenance is authorized and completed with a
verified backup/rollback bundle and reconciled units/permissions/dependencies,
and live 72-hour plus seven-day acceptance (B7) passes with no unexplained
failures and signed unproven-items list. Physical control re-trial and
scientific autonomy remain separate gates regardless of this decision.
