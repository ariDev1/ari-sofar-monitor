# Measurement and preserved-evidence analysis scripts

All scripts here are read-only over preserved private evidence; none contacts
a device, gateway, service, production database or network. Raw evidence stays
under `.private-evidence/` (ignored by Git).

## Scripts

| Script | Purpose | Expected evidence inputs |
|---|---|---|
| `compare_pcc_windows.py` | Summarize preserved ARI L12/Labor C raw windows (PCC, inverter, LOAD/EPS, `0x04AF`, phases, battery, PV, DC bus) | `experiment-20261219T102453Z-production-snapshot/ari_decoded.csv.gz`, `labor_decoded.csv.gz`; `experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z/measurements.jsonl.gz` |
| `analyze_pcc_balance.py` | Cycle-aligned balance identity, phase apparent/reactive/angle estimates and 94.831 W PCC decomposition | Same as above |
| `analyze_timing.py` | Telemetry cadence and selected command-to-reported-battery transitions | Same as above plus preserved `physical_commands.jsonl.gz` |
| `analyze_pcc_correlations.py` | Same-cycle PCC/LOAD/inverter/DC/PV/battery correlations and ARI/Labor phase-window comparison | A preserved experiment snapshot directory containing `ari_decoded.csv.gz` and `labor_decoded.csv.gz` |
| `analyze_passive_minimum.py` | Reconstruct ARI S1/L12, ARI S2 Blo=100 control and Labor C Passive windows: schedule/mode/timeout/BMS readbacks, battery/current/voltage stats, histograms, trends, gaps; supports §9.18 | `experiment-20261219T085229Z-090729Z`, `experiment-20261219T102453Z-production-snapshot`, `experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z` within `--evidence-root` |
| `preserve_production_window.py` | Read-only single-transaction SQLite WAL export of a bounded device time window (cycles, measurements, blocks, auxiliary snapshots/blocks/values, optional system log) to compressed private JSONL with `manifest.json` and `SHA256SUMS` | Live or archived SQLite database path; explicit device/time window; output directory outside Git |
| `analyze_labor_rc_experiment.py` | Automatically detect transitions, define guarded stable phases, compute full statistics/energy balance, map sparse BMS/internal/fault diagnostics, answer questions A–J and generate deterministic SVG plots for the 2026-12-22 Labor Self-use R/C experiment | Private bundle produced by `preserve_production_window.py` for `experiment-20261222T112700Z-labor-selfuse-rc-load` |
| `analyze_selfuse_phase_asymmetry.py` | Per-phase controlled-condition stats/raw words, reconnect transition detail, capability-mask qualification, P1/P2/headroom conditional analysis, LOAD/EPS provenance, zero-PV ARI Self-use/Passive window search, ARI–Labor comparison and deterministic SVG plots | Labor bundle above; optional preserved ARI snapshot directories containing `ari_decoded.csv(.gz)` and `ari_auxiliary.jsonl(.gz)` (e.g. `experiment-20261219T102453Z-production-snapshot`) |
| `analyze_state_specific_authority.py` | §9.22 correction: separate state-specific sensitivity matrices (Self-use, Passive pre-trigger zero-PV, Passive post-trigger zero-PV, PV-supported Passive) with unmeasured cells explicitly unknown, independent Gdes-change history search, verified DS firmware counterfactuals/symbolic Bup/Q assessment, minimal experiment design and deterministic matrix SVG; classifies missing measurements (B) | Same preserved audit/Dec19/Dec21 bundles as `analyze_control_authority.py`, plus private firmware-analysis artifacts for counterfactuals |
| `analyze_control_authority.py` | Read-only inventory/state replay over preserved SQLite audit, guarded command windows for Dec19 ARI and Dec21 ARI/Labor, zero-PV Self-use/Passive operating points, Gdes/Blo/Bup/Q sensitivity matrix with rank/conditioning/uncertainty, Q/PF reactive-current and active-confounding analysis, limits/feed-in/remote-off evidence, Labor Phase C reference, reachable-region model and deterministic SVG plots; classifies supported-command authority A/B/C | Control-audit snapshot, preserved Dec19 ARI decoded snapshots, Dec21 preserved measurement bundle, Dec22 Labor bundle (all under `--evidence-root`); raw evidence never committed |
| `analyze_ari_live_operating_point.py` | §9.23 live ARI analyzer over one or more private live-operating-point bundles: replays verified control-audit commands, reconstructs chronological state intervals, detects strict/relaxed sustained zero-PV positive-charge negative-inverter near-zero-PCC candidates (and retains non-candidates/transient matches), computes command-transition deltas/settling times and pre/post-trigger Gdes sensitivity, compares against the Labor Phase C reference and writes sanitized `summary.json`/CSV | `ari-live-operating-point-*` bundles containing `telemetry/*.jsonl.gz`, `audit/control-audit.sqlite`, `recovery-snapshots/`, `api/control-ari.json`; synthetic test `test_ari_live_operating_point.py` |
| `analyze_ari_charging_preset.py` | §9.24 read-only physical preset-execution reconstruction: stage timing/readback/response samples, initial/restored configuration, settled 350/150/100 W operating points, full phase/current/PF/residual/DC/BMS diagnostics, supplemental/Dec19/Labor comparisons, path-dependence evidence, classification A–F and sanitized `summary.json`/CSV outputs | Private preset bundle `ari-preset-physical-execution-20261222T153458Z` with audit snapshot; supplemental `ari-supplemental-window-20261222T150000Z-151600Z-*` bundle; `ari-live-operating-point-20261222T*` original manual bundles; Dec19 snapshots; synthetic test `test_ari_charging_preset.py` |
| `analyze_ari_historical_replay.py` | §9.26 read-only per-command reconstruction of the complete historical manual session (commands 336–347): command-to-command holds, full electrical windows (initial response, settling, 30/60 s, one-minute intervals, complete settled interval) with missingness preserved, automated-preset timing/point comparison, supplemental sessions 054ff3bb/6bc55b5a, historical replay plan (9 stages, 1004.233 s) and confirmed-vs-unproven firmware pass-count timing report; synthetic test `test_ari_historical_replay.py` | Same preserved original/preset/supplemental private bundles as above; no production database, device or network |
| `analyze_ari_manual_dec22.py` | §9.27 read-only reconstruction of the 2026-12-22 latest manual ARI/Labor experiments from the two preserved bundles (14:34–18:23 UTC): audit/session inventory and cutoff restoration state, settled operating points for every mode/Passive/remote/feed-in/on-off interval, automatic pre-trigger low-branch versus post-trigger Blo-tracking classification, session/Blo/load-matched post-trigger Gdes sensitivity (battery exactly Blo-locked; no robust PCC slope), special interventions (negative Blo, feed-in [1,0], Q/PF block, remote on/off), Labor Passive Blo=50 comparison, preset sessions e1a69fb2/586fe4c4 and ongoing session 3e9180ff; synthetic test `test_ari_manual_dec22.py` | `latest-manual-experiments-20261222T20261222T175123Z` and `...182332Z-post-edad858` bundles (`ari/`, `labor/`, `audit/control-audit.sqlite`); no device/network access |
| `analyze_labor_mode4_physical.py` | §9.35 read-only reconstruction of 2026-12-23 Labor physical mode/schedule experiment: actual FC16 requests/FC03 readbacks, timings, ordered restoration, mode timeline, stable telemetry windows and Peak-vs-Self-use / Passive comparisons; keeps LCD display, physical and virtual-bench evidence distinct; synthetic test `test_labor_mode4_physical.py` | Private handover bundle `labor-handover-evidence-20261223T141459Z` (`telemetry/labor/`, `audit/control-audit.sqlite`); no device/network access |
| `control_restriction_inventory.py` | Offline static inventory of current control numerical bounds, their source lines, effective Passive bounds under EMS limit presets, and cross-layer contradiction checks; synthetic test `test_control_restriction_inventory.py` | Repository source tree only; no device, service, database, network or private evidence |
| `analyze_selfuse_conditional_branch.py` | Offline numerical comparison of V120005 Self-use conditional branch `0x15A2` vs V112351 and both DS laws using preserved historical ARI/Labor windows, current DC-supported Passive mode/schedule and post-restore Self-use bundle; synthetic test `test_selfuse_conditional_branch.py` | Preserved `experiment-20261219T102453Z-production-snapshot`, `experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z`, `ari-dc-supported-20261223T1635Z-1645Z`, `ari-dc-supported-selfuse-postrestore-20261223T1649Z-1657Z`; no live database/device/network access |
| `analyze_channel_transition.py` | Offline ARI channel-state transition evidence: extracts zero-PV low-pinned vs Blo-tracking intervals/request bracket from preserved 2026-12-22 manual bundles, representative transition indicators, and separates current DC-supported bundle; synthetic test `test_channel_transition.py` | Preserved `latest-manual-experiments-20261222T20261222T175123Z`, `...182332Z-post-edad858` (and optional `ari-dc-supported-20261223T1635Z-1645Z`); no live access |
| `sofar_matched_feedback.py` | Reviewed restricted matched-feedback model (phase products→regulator), exact synthetic counts/bus checks and `--repo` dynamic simulator validation; regression test `test_sofar_matched_feedback.py` | Repository `research/models/simulate_ds_passive.py`; no private evidence required for tests |
| `analyze_ds_regulation_regions.py` | Offline DS `87BA5`/`88507` sign-region math: exact closed forms, 70/441 decomposition (40 strict + 30 boundary), `3BD@16` sensitivity, Passive `Blo=50/100/200/Bup=400` control sweep, and conditional map of preserved ARI/Labor windows onto `x=3B7@00` proxy regions; synthetic test `test_ds_regulation_regions.py` | Same preserved historical/current bundles as above plus documented Labor Phase C means; optional private read only, no live database/device/network access |
| `analyze_favourable_charging_20261223.py` | Read-only 2026-12-23 ~20:31 UTC ARI favourable-charging case analyzer: observation settled metrics/energy, full command/aux transitions, Emonio P3 recording overlap and low-PF phase-angle/scale check, identical `-100/100/400` history (12 tracked vs 3 low-branch 2026-12-22 intervals + observation), context PV transition/zero-PV windows, selected historical comparisons and sanitized JSON/CSV outputs; synthetic test `test_favourable_charging_20261223.py` | Private `observation-20261223T2031Z-ari-favourable-charging` and `observation-20261223T2031Z-ari-context-1500Z-1945Z` bundles plus earlier preserved Dec19/21/22/23 bundles; no device/network access |
| `analyze_ari_reproduction_20261223.py` | Separate 2026-12-23 ~21:15 UTC ARI reproduction analyzer: exact schedule-only restore / direct no-high-Blo re-apply frames and readbacks, mode/schedule readback timeline, zero-battery idle and transition latencies, transition-variable table, equal-120 s operating-point comparison, Emonio coverage check and qualified high-Blo/retention hypothesis; sanitized JSON/CSV outputs; synthetic test `test_ari_reproduction_20261223.py` | Private `observation-20261223T2115Z-ari-reproduction` + follow-up plus reference `observation-20261223T2031Z-ari-favourable-charging` bundle; also reviews full preserved audit direct 0/0/0→−100/100/400 transitions; no device/network access |
| `analyze_ari_reproduction_2148_20261223.py` | 2026-12-23 ~21:48 UTC ARI reproduction analyzer: previous restore/intermediate/new-session command chronology, mode-3 continuity, transition latencies, three-case comparison (20:31/21:15/21:48), operator screenshot ~151 W Emonio/SOFAR phase-angle geometry, available Emonio coverage and sustained-energy tables; synthetic test `test_ari_reproduction_2148_20261223.py` | Private `observation-20261223T2148Z-ari-reproduction` + follow-up plus earlier reference bundles; no device/network access |


Every script accepts explicit paths:

```bash
python3 research/measurement/compare_pcc_windows.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output
python3 research/measurement/analyze_pcc_balance.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output
python3 research/measurement/analyze_timing.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output
python3 research/measurement/analyze_pcc_correlations.py \
  --data-dir .private-evidence/experiment-20261219T144857Z-state-dependent-passive \
  --output-dir /tmp/research-output
python3 research/measurement/analyze_passive_minimum.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output
python3 research/measurement/preserve_production_window.py --help
python3 research/measurement/test_labor_mode4_physical.py
python3 research/measurement/analyze_labor_mode4_physical.py --evidence-dir .private-evidence/labor-handover-evidence-20261223T141459Z --output /tmp/research-output/labor-mode4.json
python3 research/measurement/analyze_labor_rc_experiment.py --help
python3 research/measurement/analyze_selfuse_phase_asymmetry.py --help
python3 research/measurement/analyze_control_authority.py --help
python3 research/measurement/control_restriction_inventory.py --format markdown
python3 research/measurement/test_control_restriction_inventory.py
python3 research/measurement/analyze_state_specific_authority.py --help
python3 research/measurement/analyze_ari_live_operating_point.py --help
python3 research/measurement/test_ari_live_operating_point.py
python3 research/measurement/analyze_ari_charging_preset.py --help
python3 research/measurement/test_ari_charging_preset.py
python3 research/measurement/analyze_ari_charging_preset.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output/ari-preset
python3 research/measurement/analyze_ari_historical_replay.py \
  --output /tmp/research-output/ari-historical-replay.json
python3 research/measurement/analyze_selfuse_phase_asymmetry.py \
  --evidence-dir .private-evidence/experiment-20261222T112700Z-labor-selfuse-rc-load \
  --output-dir /tmp/research-output --ari-snapshot .private-evidence/experiment-20261219T102453Z-production-snapshot
python3 research/measurement/analyze_control_authority.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output/control-authority
python3 research/measurement/analyze_ds_regulation_regions.py \
  --evidence-root .private-evidence --output /tmp/research-output/ds-regions.json
python3 research/measurement/test_ds_regulation_regions.py
python3 research/measurement/analyze_channel_transition.py \
  --evidence-root .private-evidence --output /tmp/research-output/channel-transition.json
python3 research/measurement/test_channel_transition.py
python3 research/measurement/analyze_favourable_charging_20261223.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output/favourable-charging
python3 research/measurement/test_favourable_charging_20261223.py
python3 research/measurement/analyze_ari_reproduction_20261223.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output/ari-reproduction
python3 research/measurement/test_ari_reproduction_20261223.py
python3 research/measurement/analyze_ari_reproduction_2148_20261223.py \
  --evidence-root .private-evidence --output-dir /tmp/research-output/ari-reproduction-2148
python3 research/measurement/test_ari_reproduction_2148_20261223.py
python3 research/measurement/test_sofar_matched_feedback.py
python3 research/models/simulate_ds_passive.py --channel-state
```

Defaults point to repository-relative `.private-evidence/` locations and write
under `<evidence-root>/research-analysis-output` (ignored). Do not commit raw
evidence or unsanitized outputs; commit only sanitized summaries/docs or
small synthetic expected outputs.

## Interpretation rules

- Active power registers have 10 W quantisation; battery power is typically
  inverter-derived and not an independent shunt.
- Sign conventions must be preserved and stated; raw PCC negative is treated
  as import by the preserved normalizer, but this is provisional.
- Same-cycle association is not simultaneous measurement or causality.
- Preserve raw words, timestamps, missingness and provenance; never fabricate
  or impute absent values.
- An independent calibrated AC/PCC and DC battery measurement is required to
  close the physical energy balance.
