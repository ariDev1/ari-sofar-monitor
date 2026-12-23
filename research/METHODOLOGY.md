# Research methodology

## Scope and safety invariants

1. **Measurement first.** Preserve raw register words, decoded values, signs,
   units, timestamps, timing, repeats, unusual values and missingness without
   adjustment or fabrication. Keep raw, decoded and calculated/estimated layers
   distinct with catalogue/decoder provenance.
2. **Read-only investigation unless separately authorized.** Static firmware
   analysis, offline simulation and preserved-evidence analysis perform no
   device I/O, no register writes, no gateway changes, no firmware migration,
   no service restart and no electrical modification.
3. **No production-data mutation.** Never point analysis scripts at a live
   production database for writes, never modify production configuration or
   credentials, and never interrupt or compete with production monitoring.
4. **Communication validity, freshness and qualification are distinct.**
   Failures never fabricate values; one device/session failure is not evidence
   about another.
5. **No uncontrolled physical assumptions.** Delta-capacitor topology,
   LOAD/EPS, system load `0x04AF`, reported PCC and internal powers are
   distinct boundaries. A reported register equality or correlation is not an
   independent calibrated measurement or proof of causality.

## Evidence classification

Every finding in `docs/research/` and `research/CONCLUSIONS.md` should be
labeled using these layers:

- **Verified static:** exact code/instruction/file-offset evidence from
  reviewed firmware; includes branch conditions, constants, message fields and
  routing. A static path proves capability, not that it was active in a
  historical window.
- **Verified measured / measured arithmetic:** raw persisted rows and direct
  arithmetic over them (counts, means, quantisation, integrations, identities),
  with the exact preserved window and script identified. Displayed telemetry is
  not automatically an independent physical sensor.
- **Probable inference:** a physical interpretation supported by code and data
  but not uniquely proven by a calibration, internal capture or independent
  meter.
- **Unresolved / unproven:** runtime internal state, hidden flags, channel
  labels, pass timing in seconds, calibration/phase mapping and causal
  uniqueness. State these plainly rather than promoting hypotheses.
- **Static-negative rule:** a capability-mask bit, register name, generic
  revision document or readback word is not proof of support; report
  `ABSENT`/`UNSUPPORTED` when no handler/consumer exists in the inspected
  firmware paths, and distinguish static write/read/consumer paths from
  physical commissioning. Never write uncommissioned registers merely because
  a mask or generic manual declares them.
- **Offline controller model rule:** label synthetic plant profiles, fitted
  SOFAR-reported relations and counterfactual proposals explicitly; never use
  Emonio/external-meter data as an input to this project's SOFAR-only model,
  never present model results as physical energy-balance or zero-grid proof,
  and keep research models disconnected from Viewer/runtime/device I/O unless
  separately authorized and engineered.

## Physical evidence vs virtual/synthetic evidence

Keep these registers explicitly separate in every report:

- **Physical:** actual inverter/gateway FC16 requests and immediate FC03
  readbacks, exact timestamps/timings, persisted telemetry, restoration events,
  observed electrical responses and any measured transients.
- **Virtual bench / synthetic:** PTY serial/Modbus gateway simulations,
  scripted fake transports, synthetic fixtures and offline invariant tests.
  They validate software contracts but are not physical observations.
- **Display/operator evidence:** LCD photographs, operator reports and
  provisional Viewer snapshots without synchronized digital readback; record
  what was displayed and what remains unverified (for example an LCD editor
  value is not proof of the stored `0x1130/4` register pair).
- **Static/documentary/inferred:** firmware branches, manuals and conditional
  hypotheses are labeled separately from measured behavior.

## Analysis workflow

1. Preserve and verify the evidence bundle (timestamps, SHA-256 manifest,
   private location outside Git); never edit or splice raw rows. Before
   retention expiry or workstation handover, export the bounded telemetry
   window from a read-only SQLite transaction, take consistent snapshots of
   control-audit/System Log, preserve recovery snapshots, private config/API
   snapshots and existing screenshots/receipts under an owner-only private
   directory, and generate a top-level manifest plus SHA-256 manifest.
2. Separate questions: what is observed, what is statically implemented, what
   is inferred, and what experiment distinguishes remaining hypotheses.
3. Trace the smallest complete causal chain: physical boundary → measurement
   layer → mailbox/packet → controller state/equation → output/reporting.
4. Build deterministic offline models from transcribed equations. Use
   synthetic/sensitivity inputs only where labelled; do not fit arbitrary
   constants to reported targets.
5. Test falsification scenarios (zero feedback, schedule sweeps, quantisation
   boundaries, hidden-state toggles, flags). Record negative results as well as
   positive ones.
6. Prefer one decisive physical validation plan over broad setting sweeps.
   Use calibrated, synchronized independent AC/DC/PCC metering when the
   question is physical energy balance.
7. Update the authoritative topic document in `docs/research/` and reusable
   code/tests in `research/`, with reproducible commands and outputs where
   outputs are small, synthetic or sanitized.
8. For research-only handovers, audit modified/untracked research files,
   preserve a pre-reconciliation private backup, commit/push sanitized docs and
   reusable tools, verify local/remote HEAD equality, and prepare a separate
   private transfer archive with SHA-256 manifest; never copy raw evidence or
   production private files into Git.

## Reproducibility and validation

- Scripts must be deterministic, standard-library where practical, and accept
  explicit evidence paths so they are not tied to one workstation path.
- Keep generated outputs out of Git unless they are small deterministic model
  outputs or sanitized summaries; never commit raw captures.
- Run focused checks appropriate to the change: Python compile checks for
  changed scripts, affected model/analyzer reproduction
  (`research/verify_research.sh` defaults to changed-file selection; use
  `--all` only for complete reproduction), documentation links,
  `git diff --check`, and targeted unit/integration/browser tests only when
  application source changed.
- Do not weaken tests, suppress failures or modify acceptance criteria to
  reduce runtime.
- Record selected tests, rationale and results in the completion report.

## Privacy, exclusions and publication

Keep the following outside Git (and verify `.gitignore` and staged content):

- credentials, authorization files, tokens, keys, `.env*`;
- production configurations (`config*.toml`, workstation/device/gateway setup);
- private measurement databases and backups (`.sqlite*`, runtime state);
- raw experimental evidence and private analysis outputs;
- manufacturer firmware binaries, extracted images and disassembly dumps;
- personal/device-identifying details (serials, private IPs, usernames,
  absolute workstation paths where practical);
- third-party binaries and dependencies (e.g. capstone, decoder executables).

Research publication and production deployment are independent operations.
Completed research findings and reusable tools are committed and pushed to the
active research branch as part of normal task completion; they do not authorize
deployment, restarts, firmware changes or inverter configuration changes.
