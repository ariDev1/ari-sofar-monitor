# Documentation index

Authoritative release history is maintained in [CHANGELOG.md](../CHANGELOG.md);
current application version is 0.9.2.1 with database schema v9. Historical
version-prefixed reports removed from the current tree remain available from
their original Git release tags below and in Git history.

## Getting started and operations

- [README](../README.md) — installation, startup, workstation, CLI and security.
- [Architecture](architecture.md) — service architecture, evidence layers and release architecture.
- [Native Modbus RTU transport](modbus-rtu.md) — verified SOFAR parameters, optional `[rtu]` installation, configuration, timing, ownership, late-response recovery, provenance limits and deployment prerequisites.
- [Remote RS485 gateway and flexible interfaces](remote-rs485-gateway.md) — multiple configured interfaces per inverter, explicit active selection, legacy compatibility, `remote_rtu` client, dedicated gateway protocol/security/allowlist/timeouts, identity verification, viewer communication info and deployment prerequisites.
- [Web API](web-api.md) — `/api/v1` and WebSocket contracts, compact/full modes and export policy.
- [Configuration evidence](configuration-evidence.md) — auxiliary/schema-v6/v7 evidence and migration history.
- [Rolling measurement retention](v0.7.6-rolling-retention.md) — retention policy, deletion order and operational semantics.
- [Device acquisition control](v0.7.8-device-acquisition-control.md) — per-device Pause/Resume persistence and status model.
- [Theme system](v0.9.0-theme-system.md) — Dark, Light and Instrument themes and token contract.
- [Design compatibility](design-compatibility.md) — reference/licensing boundary and design compatibility.
- [Backup and recovery](v0.9.2-backup-recovery.md) — isolated backup, `check-db`, restore and rollback procedures.
- [Database migration v9](v0.9.2-database-migration.md) — additive indexes, migration ownership, WAL requirements and rollback.
- [v0.9.2 performance and architecture](v0.9.2-performance-architecture.md) — measured improvements, semantics and limitations.
- [v0.9.2 benchmark methodology](v0.9.2-benchmark-methodology.md) — datasets, isolation, iterations and reproducibility.
- [v0.9.2 implementation report](v0.9.2-implementation-report.md) — finding closure matrix and release evidence.
- [v0.9.2 acceptance review](v0.9.2-acceptance-review.md) — final acceptance evidence and verification results.
- [Repository maintenance report](repository-maintenance.md) — v0.9.2 hygiene audit, cleanup rationale and before/after metrics.

## Measurement semantics, integrity and provenance

- [Measurement integrity](measurement-integrity.md) — formulas, signs, units, provenance, qualification and limits.
- [Measurement source architecture](measurement-source-architecture.md) — measured/calculated/estimated source locations and assumptions.
- [Measurement availability inventory](measurement-availability-inventory.md) — availability and validation classification.
- [Energy counter semantics](energy-counter-semantics.md) — counter increments, UTC boundaries and unresolved reset timezone.
- [Capability-mask semantics](capability-mask-semantics.md) — mask interpretation and diagnostic qualification.
- [Energy counters and diagnostic phase power (v0.6.2)](v0.6.2-diagnostic-phase-power.md) — diagnostic phase-power separation.
- [Diagnostic integrity (v0.6.5)](v0.6.5-diagnostic-integrity.md) — `0x0426`, BMS scope and snapshot-integrity findings.
- [Reactive power investigation](reactive-power-investigation.md) — stored-evidence investigation of Q/PF semantics.
- [Measurement origin and quality (v0.8.2)](v0.8.2-measurement-origin-quality.md) — symbol/origin/qualification presentation.
- [Experimental electrical reconstruction (v0.8.3)](v0.8.3-experimental-electrical-reconstruction.md) — estimated magnitudes, formulas and withholding.
- [PCC reconstruction availability (v0.8.3.1)](v0.8.3.1-pcc-reconstruction-availability.md) — 60 s prior-state eligibility gate.
- [Hardware evidence](hardware-evidence.md) — sanitized physical evidence and limits.
- [Home/lab configuration comparison](home-lab-configuration-comparison.md) — evidence status of configuration differences.
- [Electrical consistency analysis](electrical-consistency-analysis.md) — offline diagnostic methodology and tool.

## Registers, acquisition and diagnostics

- [Acquisition plan](acquisition-plan.md) — bounded request plan and historical acquisition milestones.
- [Adaptive acquisition scheduling](adaptive-acquisition-scheduling.md) — optional-read scheduler and freshness semantics.
- [Auxiliary acquisition](auxiliary-acquisition.md) — safety, allowlists and auxiliary scheduling.
- [Operating-state acquisition](operating-state-acquisition.md) — state investigation and acceptance plan.
- [Operational state activation](operational-state-activation.md) — activation/rollback procedure evidence.
- [Internal DC bus research](internal-dc-bus-research.md) and [integration design](dc-bus-integration-design.md).
- [On-grid transition research](on-grid-transition-research.md) — observation vs local measurement.
- [Battery and BMS coverage](battery-bms-coverage.md) — battery/BMS register and capacity evidence.
- [Local information coverage](local-information-coverage.md) — coverage matrix and safe acquisition limits.
- [Inverter configuration registers](inverter-configuration-registers.md) — protocol/candidate register evidence.
- [Register validation](register-validation.md) — catalogue validation rules.
- [Firmware and protocol applicability](firmware-compatibility.md) — firmware/protocol limits.
- [Unresolved register definitions](unresolved-register-definitions.md) — open semantic questions.
- [Device discovery](device-discovery.md) — metadata/discovery behavior.
- [Diagnostics acquisition](diagnostics-acquisition.md) — opt-in plans, allowlist and mask gating.
- [v0.6.4 physical acceptance procedure](v0.6.4-physical-acceptance.md) and [record](v0.6.4-physical-acceptance-record.md).
- [Emonio validation procedure](emonia-validation.md) — optional independent validation.
- [v0.5.0 acceptance procedure](v0.5.0-acceptance.md) — historical bounded integrated-acceptance plan.

## CHINT DTSU666 passive evidence

- [CHINT integration](chint-integration.md) — passive meter store, API and offline demo.
- [CHINT communication research](chint-communication-research.md) — protocol/RTU research.
- [CHINT physical integration](chint-physical-integration.md) — receive-only capture procedure.
- [Synthetic CHINT fixtures](../fixtures/chint_dtsu666/README.md).

## History, trends and research

- [History and trend design (v0.7.0)](v0.7.0-history-trends.md) — samples, trace, trend and counter presentation.
- [History integrity (v0.7.1)](v0.7.1-history-integrity.md) — measurement-kind controls, trend hierarchy and freshness findings.
- [ARI/Labor regulation comparison](research/ari-labor-regulation-comparison.md) — extended comparative research evidence.

## Historical release reports

These concise historical reports were removed from the current tree during
repository maintenance; their content remains at the original release tags:

| Report | Original tagged location |
|---|---|
| [v0.5.0 browser acceptance](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.5.0/docs/v0.5.0-browser-acceptance.md) | `v0.5.0` |
| [v0.6.0 offline acceptance](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.6.0/docs/v0.6.0-offline-acceptance.md) | `v0.6.0` |
| [v0.6.1 UI acceptance](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.6.1/docs/v0.6.1-ui-acceptance.md) | `v0.6.1` |
| [v0.6.3 visual upgrade](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.6.3/docs/v0.6.3-visual-upgrade.md) | `v0.6.3` |
| [v0.7.2 workspace panels](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.7.2/docs/v0.7.2-workspace-panels.md) | `v0.7.2` |
| [v0.7.3 interface hierarchy](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.7.3/docs/v0.7.3-interface-hierarchy.md) | `v0.7.3` |
| [v0.7.4 Emonio visual alignment](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.7.4/docs/v0.7.4-emonio-visual-alignment.md) | `v0.7.4` |
| [v0.7.5 measurement colour language](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.7.5/docs/v0.7.5-measurement-color-language.md) | `v0.7.5` |
| [v0.7.7 performance optimization](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.7.7/docs/v0.7.7-performance-optimization.md) | `v0.7.7` |
| [v0.7.8.1 acquisition-state UI correction](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.7.8.1/docs/v0.7.8.1-acquisition-state-ui-correction.md) | `v0.7.8.1` |
| [v0.8.0 Focus Mode](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.8.0/docs/v0.8.0-focus-mode.md) | `v0.8.0` |
| [v0.8.1 dynamic Focus Mode geometry](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.8.1/docs/v0.8.1-dynamic-focus-geometry.md) | `v0.8.1` |
| [v0.9.1 implementation report](https://github.com/ariDev1/ari-sofar-monitor/blob/v0.9.1/docs/v0.9.1-implementation-report.md) | `v0.9.1` |
