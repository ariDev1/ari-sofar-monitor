# Documentation and source map

Current version is authoritative in `pyproject.toml`; database schema is v9.
This tree documents current contracts only. Superseded release/acceptance reports
and cleanup history remain available from Git tags/history (e.g. `v0.9.2`,
`v0.9.2.1`), not in active documentation.

## Start here

- [AGENTS.md](../AGENTS.md) — concise agent entry point, invariants and commands.
- [Architecture](architecture.md) — runtime boundaries, source ownership, data flow and invariants.
- [README](../README.md) — installation, operation, CLI, backup and security overview.
- [Web API](web-api.md) — `/api/v1` and WebSocket contracts, compact/full modes and exports.
- Configuration examples: [config.example.toml](../config.example.toml), [config.gateway.example.toml](../config.gateway.example.toml), [config.ems.example.toml](../config.ems.example.toml), [gateway service example](ari-sofar-gateway.service.example).

## Task → authority map

| Task | Authoritative source | Reference docs | Tests |
|---|---|---|---|
| Measurement formulas, signs, units, PCC/energy | `calculations.py`, `derived.py`, `capability.py`, `evidence.py` | [measurement-integrity](measurement-integrity.md), [measurement-source-architecture](measurement-source-architecture.md), [electrical-reconstruction](electrical-reconstruction.md), [pcc-reconstruction-availability](pcc-reconstruction-availability.md), [reactive-power-investigation](reactive-power-investigation.md) | `test_calculations.py`, `test_electrical_reconstruction.py`, `test_consistency_analysis.py`, `test_corrections.py` |
| Origin/qualification presentation | `web/frontend/js/measurement-presentation.js`, backend metadata | [measurement-presentation](measurement-presentation.md), [web-api](web-api.md) | `test_measurement_origins_browser.py`, `test_web.py` |
| Register catalogues/decoding/semantics | `catalogue.py`, `decoder.py`, `registers/*.toml` | [register-validation](register-validation.md), [capability-mask-semantics](capability-mask-semantics.md), [firmware-compatibility](firmware-compatibility.md), [unresolved-register-definitions](unresolved-register-definitions.md) | `test_catalogue.py`, `test_decoder.py`, `test_capability_mask.py` |
| Device/interface configuration, active selection | `devices.py`, `runtime.py`, `transport/factory.py`, `transport/channel.py` | [remote-rs485-gateway](remote-rs485-gateway.md), [architecture](architecture.md) | `test_devices.py`, `test_flexible_communication.py`, `test_v091_quality_reliability.py` |
| SOLARMAN/local RTU/remote RTU transports | `transport/*`, `gateway/*` | [modbus-rtu](modbus-rtu.md), [remote-rs485-gateway](remote-rs485-gateway.md) | `test_v092_architecture.py`, `test_modbus_rtu*.py`, `test_remote_rtu*.py`, `test_flexible_communication.py` |
| Acquisition worker, scheduling, pause/resume | `acquisition.py`, `acquisition_control.py`, `scheduling.py`, `identity.py` | [acquisition-plan](acquisition-plan.md), [adaptive-acquisition-scheduling](adaptive-acquisition-scheduling.md), [acquisition-control](acquisition-control.md) | `test_acquisition.py`, `test_acquisition_control.py`, `test_scheduling.py`, `test_dc_bus.py`, `test_state_acceptance.py` |
| Auxiliary/metadata/diagnostics research | `auxiliary.py`, `auxiliary_probe.py`, `metadata_discovery.py`, `diagnostics.py`, `faults.py`, `regulation_research.py` | [auxiliary-acquisition](auxiliary-acquisition.md), [diagnostics-acquisition](diagnostics-acquisition.md), [diagnostic-integrity](diagnostic-integrity.md), [diagnostics-physical-evidence](diagnostics-physical-evidence.md), [operating-state-acquisition](operating-state-acquisition.md), [operational-state-activation](operational-state-activation.md), [internal-dc-bus-research](internal-dc-bus-research.md), [dc-bus-integration-design](dc-bus-integration-design.md), [device-discovery](device-discovery.md) | `test_auxiliary.py`, `test_metadata_discovery.py`, `test_battery_metadata.py`, `test_extended_diagnostics.py`, `test_diagnostic_comparison.py`, `test_diagnostic_history.py`, `test_regulation_probe.py` |
| Registers/coverage research | catalogues + stored evidence analyses | [inverter-configuration-registers](inverter-configuration-registers.md), [local-information-coverage](local-information-coverage.md), [battery-bms-coverage](battery-bms-coverage.md), [measurement-availability-inventory](measurement-availability-inventory.md), [hardware-evidence](hardware-evidence.md), [home-lab-configuration-comparison](home-lab-configuration-comparison.md), [on-grid-transition-research](on-grid-transition-research.md), [electrical-consistency-analysis](electrical-consistency-analysis.md), [research/ari-labor-regulation-comparison](research/ari-labor-regulation-comparison.md) | `test_auxiliary.py`, `test_capability_mask.py`, `test_catalogue.py` |
| External EMS / Passive Mode research | `registers/sofar_hyd_g3_ems_research.toml`, `src/ari_sofar/ems_research.py`, `tools/ems_diagnostic.py` | [research/external-energy-management](research/external-energy-management.md), [research/passive-mode-registers](research/passive-mode-registers.md), [research/ems-ari-labor-comparison](research/ems-ari-labor-comparison.md), [research/ems-live-commissioning](research/ems-live-commissioning.md), [ems-architecture](ems-architecture.md) | `test_ems_research.py` |
| EMS research engine, shadow/replay/simulation (backend/history retained; workspace UI removed) | `src/ari_sofar/ems/*`, `config.ems.example.toml` | [ems](ems.md), [ems-architecture](ems-architecture.md), [web-api](web-api.md) | `test_ems_core.py`, `test_ems_runtime.py`, `test_ems_browser.py` |
| Phase 4 physical control readiness and restricted command simulation | `src/ari_sofar/control/*`, read-only readiness workspace section | [physical-control-readiness](physical-control-readiness.md), [ems-architecture](ems-architecture.md), [passive-mode-registers](research/passive-mode-registers.md) | `test_control_phase4.py`, `test_ems_browser.py` |
| Phase 4.1 live read-only control commissioning | `diagnostics.py` candidate8 control schedules, persisted readiness evidence | [phase4.1-live-control-commissioning](research/phase4.1-live-control-commissioning.md), [diagnostics-acquisition](diagnostics-acquisition.md), [physical-control-readiness](physical-control-readiness.md) | `test_control_phase41.py` |
| Phase 5 restricted command transport and isolated bench | `src/ari_sofar/command/*`, guarded FC16/FC06 in `transport/modbus_rtu.py`, `ari-sofar-command-gateway` | [phase5-restricted-command-bench](research/phase5-restricted-command-bench.md), [passive-mode-registers](research/passive-mode-registers.md), [modbus-rtu](modbus-rtu.md) | `test_command_phase5.py`, `test_modbus_rtu.py`, `test_remote_rtu.py` |
| Phase 6 physical ARI commissioning preparation (disabled execution) | `command/physical*.py`, `command/coordination.py`, `control/fault_coverage.py` | [phase6-physical-commissioning-preparation](research/phase6-physical-commissioning-preparation.md), [phase6-operator-procedures](research/phase6-operator-procedures.md), [V1.41 100 W preparation](research/ari-v141-100w-commissioning-preparation.md), [100 W operator sheet](research/phase6-100w-operator-commissioning-sheet.md) | `test_command_phase6.py`, `test_control_phase4.py`, `test_control_phase41.py` |
| Phase 7 extended physical readbacks, sofar-modbus review, manual LCD plan and negative-phase transfer authority | `registers/sofar_g3_aux_122_candidate9.toml`, `diagnostics.py` | [phase7 review](research/phase7-extended-acquisition-and-sofar-modbus-review.md), [phase7 manual LCD plan](research/phase7-manual-lcd-commissioning-plan.md), [primary-objective control authority](research/primary-objective-negative-phase-transfer-control-authority.md) | `test_control_phase41.py` |
| Dedicated Inverter Control workspace | `control/interactive.py`, `control/api.py`, `web/frontend/js/inverter-control.js`, `web/frontend/js/history.js` | [interactive-physical-control](interactive-physical-control.md), [control coverage and latency](research/control-coverage-and-latency.md), [web-api](web-api.md) | `test_interactive_control.py`, `test_interactive_control_browser.py`, `test_ems_browser.py` |
| AC Power Regulation, manual V13.2 findings and command-specific readiness | `control/interactive.py`, `control/evidence.py`, `control/commands.py` | [ac-power-regulation-and-command-readiness](research/ac-power-regulation-and-command-readiness.md), [interactive-physical-control](interactive-physical-control.md) | `test_interactive_control.py`, `test_interactive_control_browser.py` |
| AC retrofit, external AC generation, AC charging and Labor Self-use transition | retained measurements/register catalogues; no code change | [ac-retrofit-external-generation-and-labor-transition](research/ac-retrofit-external-generation-and-labor-transition.md) | retained-history read-only analysis |
| Real-time AC power regulation 0x1105/5 restricted physical command and complete Q/PF/output/input controls | `command/unbalanced_support.py`, `control/interactive.py`, `gateway/*`, `web/frontend/js/inverter-control.js` | [remote-power-block-0x1105-commissioning](research/remote-power-block-0x1105-commissioning.md), [AC regulation UI and extended Passive controls](research/ac-regulation-ui-and-extended-passive-controls.md), [feed-in limitation and control inventory](research/feed-in-limitation-and-control-inventory-2026-12-18.md), [authorization contract regression](research/authorization-contract-regression.md), [interactive-physical-control](interactive-physical-control.md) | `test_unbalanced_support_physical.py`, `test_interactive_control_browser.py`, `test_authorization_integration.py`, `test_control_recovery.py` |
| Feed-in limitation 0x1023/2 explicit opt-in command and authoritative control coverage inventory | `command/unbalanced_support.py`, `control/interactive.py`, `control/capabilities.py`, `gateway/config.py`, `gateway/server.py`, `web/frontend/js/inverter-control.js` | [feed-in limitation and control inventory](research/feed-in-limitation-and-control-inventory-2026-12-18.md), [control coverage and latency](research/control-coverage-and-latency.md), [interactive-physical-control](interactive-physical-control.md) | `test_unbalanced_support_physical.py`, `test_interactive_control.py`, `test_interactive_control_browser.py`, `test_multidevice_control.py` |
| Passive Power Scheduling 0x1187/6 commissioned path and explicit 0x1187/10 extended scope | `command/unbalanced_support.py`, `control/interactive.py`, `gateway/*`, `web/frontend/js/inverter-control.js` | [passive-scheduling-0x1187-commissioning](research/passive-scheduling-0x1187-commissioning.md), [AC regulation UI and extended Passive controls](research/ac-regulation-ui-and-extended-passive-controls.md), [interactive-physical-control](interactive-physical-control.md) | `test_unbalanced_support_physical.py`, `test_interactive_control.py`, `test_remote_rtu.py` |
| Operating-mode 0x1110 restricted physical command readiness | `command/unbalanced_support.py`, `control/interactive.py`, `gateway/*`, `web/frontend/js/inverter-control.js` | [operating-mode-0x1110-commissioning](research/operating-mode-0x1110-commissioning.md), [interactive-physical-control](interactive-physical-control.md) | `test_unbalanced_support_physical.py`, `test_interactive_control.py`, `test_remote_rtu.py` |
| Signed AC LOAD acquisition and restricted Unbalanced Support commissioning | `registers/sofar_hyd_g3_v06.toml`, `acquisition.py`, `ems/*`, `gateway/*`, `command/unbalanced_support.py`, `control/interactive.py` | [load-acquisition-and-unbalanced-support-commissioning](research/load-acquisition-and-unbalanced-support-commissioning.md) | `test_load_acquisition.py`, `test_unbalanced_support_physical.py` |
| Unbalanced Support rejection, real-time power controls and signed LOAD correlation | retained protocol sources, measurements and audit evidence; no code change | [unbalanced-support-rejection-power-control-and-signed-load-analysis](research/unbalanced-support-rejection-power-control-and-signed-load-analysis.md) | retained-history read-only analysis |
| Database schema/migrations/evidence export | `storage.py`, `migration_lock.py`, `evidence.py`, `evidence_export.py` | [database-migration](database-migration.md), [backup-recovery](backup-recovery.md), [configuration-evidence](configuration-evidence.md) | `test_storage.py`, `test_v092_database_migration.py`, `test_v092_backup_recovery.py`, `test_v092_measurement_integrity.py` |
| Retention and device Pause/Resume | `retention.py`, `acquisition_control.py` | [retention](retention.md), [acquisition-control](acquisition-control.md) | `test_retention.py`, `test_acquisition_control.py` |
| API, frontend history/workspace/themes | `web/application.py`, `routes.py`, `queries.py`, `frontend/` | [web-api](web-api.md), [history-display](history-display.md), [theme-system](theme-system.md), [design-compatibility](design-compatibility.md) | `test_web.py`, `test_history_layers_browser.py`, `test_workspace_browser.py`, `test_theme_browser.py`, `test_focus_mode_browser.py`, `test_performance_browser.py` |
| CHINT DTSU666 passive evidence | `chint/*`, `fixtures/chint_dtsu666/` | [chint-integration](chint-integration.md), [chint-communication-research](chint-communication-research.md), [chint-physical-integration](chint-physical-integration.md) | `test_chint_*.py` |
| Independent validation/research tooling | `tools/*`, `scripts/*` | [emonia-validation](emonia-validation.md), [benchmark-methodology](benchmark-methodology.md), [ems-architecture](ems-architecture.md), `benchmarks/v0.9.2/README.md` | `test_diagnostics_acceptance_tool.py`, `test_regulation_probe.py`, `test_ems_research.py` |

## Test entry points

```bash
scripts/test.sh fast                                  # fast control/config smoke subset (~6 s)
scripts/test.sh control                               # control/auth/physical synthetic suite (~1 min)
scripts/test.sh targeted tests/test_interactive_control.py
scripts/test.sh unit                                  # non-browser regression
scripts/test.sh full                                  # full regression + browser (xdist when installed)
.venv/bin/python -m pytest -q                         # full regression + browser tests
.venv/bin/python -m pytest -q tests/test_ems_research.py tests/test_regulation_probe.py
.venv/bin/python -m pytest -q tests/test_ems_core.py tests/test_ems_runtime.py tests/test_ems_browser.py
.venv/bin/python -m pytest -q tests/test_control_phase4.py
.venv/bin/python -m pytest -q tests/test_command_phase5.py
.venv/bin/python -m pytest -q tests/test_command_phase6.py
.venv/bin/python -m pytest -q tests/test_modbus_rtu.py tests/test_remote_rtu.py
.venv/bin/python -m pytest -q tests/test_modbus_rtu.py tests/test_remote_rtu.py
.venv/bin/python -m pytest -q tests/test_acquisition.py tests/test_flexible_communication.py
.venv/bin/python -m pytest -q tests/test_web.py tests/test_storage.py
.venv/bin/python -m pytest -q tests/test_browser.py   # browser/theme subset
```

## Historical material

Release history is summarized in [CHANGELOG.md](../CHANGELOG.md). Older version-
prefixed reports, physical acceptance records and implementation summaries are
recoverable from Git tags (`v0.5.0` … `v0.9.2.1`) and commit history; do not
duplicate them into the active tree. Unique research evidence, hardware
observations, register definitions and unresolved semantics are retained in the
topic documents above.
