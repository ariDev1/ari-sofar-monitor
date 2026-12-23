# Version-controlled research directory

This directory is the reusable, GitHub-shareable research layer of
`ari-sofar-monitor`. It contains methodology, offline mathematical models,
firmware-analysis helpers, measurement-analysis scripts, consolidated
conclusions and workstation-sync instructions. Private evidence, production
configuration, credentials, raw captures, manufacturer firmware binaries and
disassembly dumps stay outside Git (see `.gitignore`, especially
`.private-evidence/`).

## Layout

| Path | Contents |
|---|---|
| [`METHODOLOGY.md`](METHODOLOGY.md) | Evidence classes, read-only rules, validation and publication workflow |
| [`CONCLUSIONS.md`](CONCLUSIONS.md) | Current consolidated experimental/static conclusions and open questions |
| [`WORKSTATION_SYNC.md`](WORKSTATION_SYNC.md) | Short ARI ↔ Labor synchronization procedure |
| [`models/`](models/README.md) | Offline DS/Passive, active-feedback, Peak Shaving and adaptive EMS models; deterministic expected output |
| [`firmware/`](firmware/README.md) | Portable ARM/C28x analysis helpers; firmware inputs remain private |
| [`measurement/`](measurement/README.md) | Preserved-evidence measurement, PCC, balance, timing and physical mode/schedule analyzers |
| [`handovers/`](handovers/2026-12-22-ari-labor.md) | Sanitized research handover/status records (2026-12-22 and [2026-12-23 Labor→ARI](handovers/2026-12-23-labor-to-ari.md)) |
| [`verify_research.sh`](verify_research.sh) | Focused offline validation for research-only changes |

Detailed topic conclusions, source maps and unresolved questions remain in
[`docs/research/`](../docs/README.md) (topic map in `docs/README.md`), especially:

- [ARI/Labor internal power regulation, DC-bus and Passive chain](../docs/research/ari-labor-internal-power-regulation-dc-bus.md)
- [Energy-balance residual and regulation investigation](../docs/research/energy-balance-residual-and-regulation-investigation.md)
- [Labor sustained charging energy balance](../docs/research/labor-sustained-charging-energy-balance.md)
- [Labor Self-use R/C load and delta-capacitor experiment 2026-12-22](../docs/research/labor-selfuse-rc-load-experiment-20261222.md)
- [Labor Self-use phase control and matched ARI zero-PV comparison 2026-12-22](../docs/research/labor-selfuse-phase-control-and-ari-comparison-20261222.md)
- [Register `0x04AF` origin, control relevance and 2026-12-23 ARI DC-supported condition](../docs/research/register-0x04af-origin-control-relevance-20261223.md)
- [V120005 Self-use conditional branch `0x15A2` 2026-12-23](../docs/research/selfuse-conditional-branch-0x15a2-20261223.md)
- [V120005 vs V112351 DS regulation sign regions, internal variables and control options 2026-12-23](../docs/research/ds-regulation-sign-regions-20261223.md)
- [Reviewed matched-feedback findings 2026-12-23](../docs/research/sofar_feedback_findings.md)
- [Battery converter channel state machine and ARI transition 2026-12-23](../docs/research/battery-converter-channel-state-machine-20261223.md)
- [Favourable ARI charging operating point 2026-12-23 ~20:31 UTC](../docs/research/favourable-charging-operating-point-20261223.md)
- [ARI Passive charging reproduction after restoration and schedule-only re-apply 2026-12-23 ~21:15 UTC](../docs/research/ari-passive-reproduction-restoration-20261223.md)
- [Passive autonomy, direct-step evidence and persistent Self-use alternatives 2026-12-23](../docs/research/passive-autonomy-direct-step-20261223.md)
- [ARI Passive charging reproduction at ~21:48 UTC with Bup=300 W 2026-12-23](../docs/research/ari-passive-reproduction-2148-20261223.md)
- [ARI supported-command control authority 2026-12-22](../docs/research/ari-supported-command-control-authority-20261222.md)
- [State-specific authority correction and V112351 migration reassessment (§9.22)](../docs/research/ari-labor-internal-power-regulation-dc-bus.md)
- [ARI physical execution of the supervised 100 W charging preset 2026-12-22](../docs/research/ari-charging-preset-physical-execution-20261222.md) (historical report; also §9.24; presets removed in §9.27)
- [Preset removal, latest manual experiments and adaptive EMS research §9.27](../docs/research/preset-removal-latest-experiments-and-adaptive-ems-20261222.md)
- [Peak Shaving 0x1110=4 / 0x1130/4 §9.28 verification, implementation and commissioning gate](../docs/research/peak-shaving-0x1130-mode4-20261222.md)
- [Labor physical Peak Shaving / Passive / Self-use experiment 2026-12-23](../docs/research/labor-mode4-physical-20261223.md) — physical FC16/FC03 command, readback, timing, telemetry and restoration reconstruction (separate from virtual-bench results)
- [V112351 migration compatibility matrix](../docs/research/assets/ari-migration-20261222/firmware_migration_compatibility_matrix.csv) and [draft SOFAR inquiry](../docs/research/sofar-v112351-support-inquiry-20261222.md)
- [Comprehensive control restriction audit 2026-12-23](../docs/research/comprehensive-control-restriction-audit-20261223.md) — full control-chain restriction matrix, numerical-limit provenance, mode/device/firmware gaps and prioritized remediation; inventory tool `research/measurement/control_restriction_inventory.py`
- [Advanced EMS phase regulation investigation](../docs/research/advanced-ems-phase-regulation-investigation.md)
- [ARI/Labor firmware semantics independent review](../docs/research/ari-labor-firmware-semantics-independent-review.md)

## Reproduce offline checks

Run from the repository root with Python 3.12:

```bash
bash research/verify_research.sh                 # affected changed-file checks only
bash research/verify_research.sh --public        # all synthetic/public checks
bash research/verify_research.sh --all           # all public + available private-evidence checks
```

`--changed` is the default and skips unrelated preserved-evidence analyses;
`--all` is for complete research reproduction (and can take roughly two minutes
with the preserved R/C/Self-use evidence). You can also run individual tools:

```bash
python3 research/models/simulate_ds_passive.py --extended
python3 research/models/simulate_ds_passive.py --active-feedback
python3 research/models/simulate_ds_passive.py --passive-minimum
python3 research/models/simulate_ds_passive.py --self-use
python3 research/models/test_ds_passive_invariants.py
python3 research/models/test_selfuse_invariants.py
python3 research/models/adaptive_ems_controller.py --scenarios
python3 research/models/adaptive_ems_controller.py --replay-evidence
python3 research/models/test_adaptive_ems_controller.py
python3 research/models/simulate_peak_shaving.py --json
python3 research/models/test_peak_shaving_invariants.py
python3 research/measurement/analyze_passive_minimum.py --help
python3 research/measurement/preserve_production_window.py --help
python3 research/measurement/analyze_labor_rc_experiment.py --help
python3 research/measurement/analyze_selfuse_phase_asymmetry.py --help
python3 research/measurement/analyze_control_authority.py --help
python3 research/measurement/analyze_state_specific_authority.py --help
python3 research/measurement/analyze_ari_live_operating_point.py --help
python3 research/measurement/test_ari_live_operating_point.py
python3 research/measurement/analyze_ds_regulation_regions.py --help
python3 research/measurement/test_ds_regulation_regions.py
python3 research/models/simulate_ds_passive.py --channel-state
python3 research/measurement/analyze_channel_transition.py --help
python3 research/measurement/test_channel_transition.py
python3 research/measurement/test_sofar_matched_feedback.py
python3 research/measurement/analyze_ari_charging_preset.py --help
python3 research/measurement/test_ari_charging_preset.py
python3 research/measurement/test_labor_mode4_physical.py
python3 research/measurement/analyze_labor_mode4_physical.py --help
python3 research/measurement/analyze_ari_reproduction_20261223.py --help
python3 research/measurement/test_ari_reproduction_20261223.py
python3 research/firmware/assess_v112351_migration.py --help
python3 research/measurement/analyze_pcc_balance.py --help
python3 research/firmware/disasm_range.py --help
```

The model scripts are pure standard library and require no device, gateway,
database or network. Measurement analyzers read preserved private evidence
only; their default output directory is
`<evidence-root>/research-analysis-output`, which is ignored by Git when
inside `.private-evidence/`.

## Publication rule

Completed research findings and reusable research tools belong in Git on the
active research branch as part of normal task completion. Committing and
pushing research documentation/tools is **research publication**, not
production deployment: it does not authorize service restarts, firmware or
inverter changes, gateway reconfiguration or deployment. Research-only
changes use focused validation (`verify_research.sh` defaults to affected
changed-file checks; `--public`/`--all` are explicit, plus documentation checks
and `git diff --check`), not the full application regression suite. See
[`docs/testing-workflow.md`](../docs/testing-workflow.md).
