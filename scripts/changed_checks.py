#!/usr/bin/env python3
"""Risk-based validation for the current working tree changes.

Classifies changed/untracked files into documentation, research and application
changes, runs only the relevant checks, and selects affected-component tests.
Architectural changes retain the mandatory control-safety regression set;
complete release regression is only an explicit fallback for shared test or
packaging configuration. Never contacts devices, services or production
configuration.
"""
from __future__ import annotations

import argparse
import os
import py_compile
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "bin" / "python"
if not PY.exists():
    PY = Path(sys.executable)

WORKFLOW_SCRIPTS = {
    "scripts/test.sh",
    "scripts/changed_checks.py",
    "scripts/verify_docs.py",
    "research/verify_research.sh",
}


def git_compare_ref(root: Path = ROOT, base: str | None = None) -> str:
    """Return the commit to compare the working tree against.

    Without a base this is HEAD, covering staged and unstaged changes. With a
    branch base it is merge-base(base, HEAD), covering committed branch changes
    plus staged/unstaged working-tree changes relative to that base.
    """
    if not base:
        return "HEAD"
    result = subprocess.run(
        ["git", "merge-base", base, "HEAD"], cwd=root, capture_output=True, check=False
    )
    merge_base = result.stdout.decode().strip()
    if result.returncode != 0 or not merge_base:
        detail = result.stderr.decode().strip()
        raise SystemExit(f"Cannot resolve merge-base({base!r}, HEAD): {detail or 'unknown error'}")
    return merge_base


def git_changed_files(root: Path = ROOT, base: str | None = None) -> list[str]:
    compare = git_compare_ref(root, base)
    files: set[str] = set()
    for args in (
        ["git", "diff", "--name-only", "-z", compare],
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
    ):
        result = subprocess.run(args, cwd=root, capture_output=True, check=False)
        if result.returncode != 0:
            raise SystemExit(f"git {' '.join(args[1:])} failed: {result.stderr.decode().strip()}")
        files.update(p.decode() for p in result.stdout.split(b"\0") if p)
    return sorted(files)


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    print("+", " ".join(command), flush=True)
    return subprocess.run(command, cwd=ROOT, check=check)


def t(*names: str) -> set[str]:
    return {f"tests/{name}" for name in names}


PHYSICAL_CONTROL_TESTS = t(
    "test_interactive_control.py",
    "test_multidevice_control.py",
    "test_commissioning_baseline.py",
    "test_control_recovery.py",
    "test_command_phase5.py",
    "test_command_phase6.py",
    "test_devices.py",
    "test_unbalanced_support_physical.py",
    "test_authorization_integration.py",
    "test_authorization_template.py",
    "test_operating_modes.py",
    "test_peak_shaving_control.py",
    "test_peak_shaving_mode4_gateway_bench.py",
    "test_control_profiles.py",
    "test_control_presets_removed.py",
    "test_control_phase4.py",
    "test_control_phase41.py",
    "test_modbus_rtu.py",
    "test_remote_rtu.py",
)

# Architectural changes can alter the read-only acquisition/control boundary,
# ownership, persistence or request routing. Keep this mandatory synthetic
# safety/authorization/restoration regression set at the component level even
# when the complete release (including all browser suites) is not warranted.
MANDATORY_CONTROL_SAFETY_TESTS = PHYSICAL_CONTROL_TESTS

ARCHITECTURAL_MODULES = {
    "acquisition.py",
    "acquisition_control.py",
    "backup.py",
    "devices.py",
    "identity.py",
    "lifecycle.py",
    "migration_lock.py",
    "retention.py",
    "runtime.py",
    "scheduling.py",
    "storage.py",
}

ARCHITECTURAL_PREFIXES = (
    "ems/",
    "gateway/",
    "local_acquisition/",
    "transport/",
)


def is_architectural_source(sub: str) -> bool:
    """Return whether a src/ari_sofar path requires mandatory safety coverage."""
    if sub.startswith("web/frontend/"):
        return False
    if sub in ARCHITECTURAL_MODULES or sub.startswith(ARCHITECTURAL_PREFIXES):
        return True
    return sub.startswith("web/")

TOP_LEVEL_SOURCE = {
    "acquisition.py": t("test_acquisition.py", "test_scheduling.py", "test_state_acceptance.py",
                        "test_flexible_communication.py", "test_v091_quality_reliability.py"),
    "acquisition_control.py": t("test_acquisition_control.py", "test_retention.py"),
    "auxiliary.py": t("test_auxiliary.py", "test_extended_diagnostics.py",
                      "test_metadata_discovery.py", "test_diagnostic_comparison.py",
                      "test_diagnostic_history.py"),
    "auxiliary_probe.py": t("test_auxiliary.py", "test_metadata_discovery.py",
                            "test_diagnostics_acceptance_tool.py"),
    "backup.py": t("test_v092_backup_recovery.py", "test_v092_database_migration.py",
                   "test_storage.py"),
    "battery.py": t("test_battery_metadata.py", "test_auxiliary.py",
                    "test_metadata_discovery.py"),
    "calculations.py": t("test_calculations.py", "test_electrical_reconstruction.py",
                         "test_consistency_analysis.py", "test_corrections.py",
                         "test_v092_measurement_integrity.py"),
    "capability.py": t("test_calculations.py", "test_capability_mask.py",
                       "test_electrical_reconstruction.py", "test_consistency_analysis.py"),
    "catalogue.py": t("test_catalogue.py", "test_decoder.py", "test_capability_mask.py",
                      "test_auxiliary.py", "test_metadata_discovery.py",
                      "test_firmware_semantics.py"),
    "config_files.py": t("test_lifecycle.py", "test_devices.py"),
    "cli.py": t("test_cli.py", "test_v092_architecture.py"),
    "counters.py": t("test_calculations.py", "test_electrical_reconstruction.py",
                     "test_consistency_analysis.py", "test_v092_measurement_integrity.py"),
    "decoder.py": t("test_decoder.py", "test_catalogue.py", "test_capability_mask.py"),
    "derived.py": t("test_calculations.py", "test_electrical_reconstruction.py",
                    "test_consistency_analysis.py", "test_corrections.py",
                    "test_v092_measurement_integrity.py"),
    "devices.py": t("test_devices.py", "test_flexible_communication.py",
                    "test_v091_quality_reliability.py", "test_remote_rtu.py",
                    "test_chint_cli.py"),
    "diagnostics.py": t("test_auxiliary.py", "test_extended_diagnostics.py",
                        "test_diagnostic_comparison.py", "test_diagnostic_history.py",
                        "test_control_phase41.py", "test_regulation_probe.py"),
    "ems_research.py": t("test_ems_research.py", "test_regulation_probe.py"),
    "evidence.py": t("test_calculations.py", "test_v092_measurement_integrity.py",
                     "test_consistency_analysis.py"),
    "evidence_export.py": t("test_storage.py", "test_v092_measurement_integrity.py",
                            "test_v092_backup_recovery.py"),
    "faults.py": t("test_extended_diagnostics.py", "test_auxiliary.py",
                   "test_control_phase4.py", "test_control_phase41.py"),
    "identity.py": t("test_acquisition.py", "test_scheduling.py", "test_metadata_discovery.py"),
    "lifecycle.py": t("test_lifecycle.py", "test_shutdown.py", "test_v092_architecture.py"),
    "measurements.py": t("test_calculations.py", "test_v092_measurement_integrity.py",
                         "test_acquisition.py", "test_storage.py"),
    "metadata_discovery.py": t("test_metadata_discovery.py", "test_auxiliary.py",
                               "test_battery_metadata.py"),
    "migration_lock.py": t("test_v092_database_migration.py", "test_v092_backup_recovery.py",
                           "test_storage.py"),
    "observability.py": t("test_v092_architecture.py", "test_system_log.py"),
    "regulation_research.py": t("test_regulation_probe.py", "test_ems_research.py",
                                "test_extended_diagnostics.py"),
    "retention.py": t("test_retention.py", "test_storage.py"),
    "revision.py": t("test_lifecycle.py", "test_v092_architecture.py"),
    "runtime.py": t("test_devices.py", "test_flexible_communication.py",
                    "test_v091_quality_reliability.py", "test_modbus_rtu.py",
                    "test_remote_rtu.py"),
    "scheduling.py": t("test_scheduling.py", "test_acquisition.py", "test_state_acceptance.py"),
    "storage.py": t("test_storage.py", "test_storage_overview.py",
                    "test_v092_database_migration.py", "test_v092_backup_recovery.py",
                    "test_v092_measurement_integrity.py", "test_retention.py"),
}

FRONTEND_TESTS = {
    "inverter-control.js": t("test_interactive_control_browser.py",
                             "test_control_operator_redesign_browser.py",
                             "test_passive_controls_regression_browser.py",
                             "test_control_response_browser.py",
                             "test_peak_shaving_browser.py",
                             "test_control_progress.py", "test_ems_browser.py"),
    "ems-controller.js": t("test_ems_controller_viewer.py",
                           "test_ems_controller_panel_browser.py",
                           "test_ems_browser.py"),
    "ems-controller.css": t("test_ems_controller_viewer.py",
                            "test_ems_controller_panel_browser.py",
                            "test_ems_browser.py"),
    "control-extensions.js": t("test_control_response_browser.py",
                               "test_capability_completion_browser.py",
                               "test_interactive_control_browser.py",
                               "test_control_operator_redesign_browser.py"),
    "control-response.js": t("test_control_response_browser.py",
                             "test_capability_completion_browser.py",
                             "test_interactive_control_browser.py"),
    "control.css": t("test_interactive_control_browser.py",
                     "test_control_operator_redesign_browser.py",
                     "test_passive_controls_regression_browser.py",
                     "test_peak_shaving_browser.py", "test_control_progress.py"),
    "capabilities.css": t("test_capability_completion_browser.py",
                          "test_control_response_browser.py"),
    "history.js": t("test_history_layers_browser.py",
                    "test_history_panel_geometry_browser.py",
                    "test_workspace_browser.py", "test_focus_mode_browser.py",
                    "test_battery_history_browser.py"),
    "history-config.js": t("test_history_layers_browser.py",
                           "test_history_panel_geometry_browser.py",
                           "test_battery_history_browser.py"),
    "trend.js": t("test_history_layers_browser.py", "test_electrical_visualization_browser.py"),
    "workspace.js": t("test_workspace_browser.py", "test_focus_mode_browser.py",
                      "test_focus_dynamic_geometry_browser.py",
                      "test_compact_console_browser.py", "test_interface_hierarchy_browser.py"),
    "app.js": t("test_workspace_browser.py", "test_browser.py",
                "test_compact_console_browser.py", "test_interface_hierarchy_browser.py"),
    "index.html": t("test_workspace_browser.py", "test_compact_console_browser.py",
                    "test_theme_browser.py", "test_visual_tokens_browser.py"),
    "activity.js": t("test_activity_log_browser.py"),
    "system-log.js": t("test_system_log_browser.py", "test_compact_console_browser.py"),
    "system-log.css": t("test_system_log_browser.py", "test_compact_console_browser.py"),
    "storage.js": t("test_storage_browser.py",
                    "test_battery_history_browser.py"),
    "measurement-presentation.js": t("test_measurement_origins_browser.py",
                                     "test_history_layers_browser.py"),
    "measurements.js": t("test_measurement_origins_browser.py",
                         "test_history_layers_browser.py", "test_browser.py",
                         "test_battery_history_browser.py"),
    "chart.js": t("test_color_semantics_browser.py",
                  "test_electrical_visualization_browser.py",
                  "test_history_layers_browser.py"),
    "color-semantics.js": t("test_color_semantics_browser.py"),
    "quadrant.js": t("test_color_semantics_browser.py",
                     "test_electrical_visualization_browser.py"),
    "internal.js": t("test_internal_browser.py"),
    "drawers.js": t("test_diagnostic_browser.py", "test_diagnostic_integrity_browser.py",
                    "test_device_details_browser.py"),
    "theme.js": t("test_theme_browser.py", "test_visual_tokens_browser.py"),
    "theme-init.js": t("test_theme_browser.py", "test_visual_tokens_browser.py"),
    "baseline.js": t("test_interactive_control_browser.py",
                     "test_control_operator_redesign_browser.py"),
    "meter.js": t("test_chint_browser.py", "test_storage_browser.py"),
    "ac-persistence.js": t("test_interactive_control_browser.py",
                           "test_control_operator_redesign_browser.py",
                           "test_peak_shaving_browser.py"),
    "api.js": t("test_browser.py", "test_workspace_browser.py",
                "test_history_layers_browser.py", "test_storage_browser.py",
                "test_system_log_browser.py", "test_activity_log_browser.py"),
    "formatting.js": t("test_browser.py", "test_measurement_origins_browser.py",
                       "test_history_layers_browser.py"),
}


def referencing_tests(stem: str) -> set[str]:
    pattern = re.compile(rf"\b{re.escape(stem)}\b")
    matches = set()
    for test in sorted((ROOT / "tests").glob("test_*.py")):
        if pattern.search(test.read_text(encoding="utf-8", errors="ignore")):
            matches.add(f"tests/{test.name}")
    return matches


def select_tests(changed: list[str]) -> tuple[set[str], bool, list[str]]:
    selected: set[str] = set()
    reasons: list[str] = []
    full = False

    for rel in changed:
        if rel in WORKFLOW_SCRIPTS:
            continue
        if rel.startswith("docs/") or rel.endswith(".md"):
            continue
        if rel.startswith("research/"):
            continue
        if rel.startswith("tests/test_") and rel.endswith(".py"):
            if (ROOT / rel).exists():
                selected.add(rel)
                reasons.append(f"{rel}: changed test")
            continue
        if rel in {"tests/conftest.py", "tests/nav_helpers.py", "pyproject.toml"}:
            full = True
            reasons.append(f"{rel}: shared test/packaging configuration")
            continue
        if rel.startswith("tests/fixtures/"):
            selected |= t("test_catalogue.py", "test_decoder.py")
            reasons.append(f"{rel}: test fixture")
            continue
        if rel.startswith("src/ari_sofar/"):
            sub = rel[len("src/ari_sofar/"):]
            if is_architectural_source(sub):
                selected |= MANDATORY_CONTROL_SAFETY_TESTS
                reasons.append(f"{rel}: mandatory control-safety regression set")
            if sub.startswith("web/frontend/"):
                name = Path(sub).name
                if name in FRONTEND_TESTS:
                    selected |= FRONTEND_TESTS[name]
                    selected |= t("test_frontend_modules.py")
                    reasons.append(f"{rel}: frontend component browser tests")
                elif name.startswith(("theme-",)) or name.endswith(".css"):
                    selected |= t("test_theme_browser.py", "test_visual_tokens_browser.py",
                                  "test_color_semantics_browser.py",
                                  "test_interface_hierarchy_browser.py",
                                  "test_frontend_modules.py")
                    reasons.append(f"{rel}: shared style/theme browser tests")
                else:
                    full = True
                    reasons.append(f"{rel}: unmapped frontend asset")
                continue
            if sub in {"web/application.py", "web/routes.py", "web/queries.py",
                        "web/snapshot_views.py"}:
                selected |= t("test_web.py", "test_v092_architecture.py",
                              "test_shared_acquisition.py",
                              "test_ram_first_storage.py")
                reasons.append(f"{rel}: core web/API affected-component regression")
                continue
            if sub.startswith("web/"):
                selected |= t("test_web.py", "test_v092_architecture.py")
                reasons.append(f"{rel}: web API checks")
                continue
            if sub.startswith("local_acquisition/"):
                selected |= t("test_shared_acquisition.py",
                              "test_ram_first_storage.py",
                              "test_web.py", "test_v092_architecture.py")
                reasons.append(f"{rel}: RAM-first/shared acquisition component regression")
                continue
            if sub.startswith("control/"):
                if sub == "control/activity.py":
                    selected |= t("test_activity_log.py", "test_interactive_control.py")
                elif sub == "control/system_log.py":
                    selected |= t("test_system_log.py", "test_interactive_control.py")
                elif sub == "control/api.py":
                    selected |= t("test_interactive_control.py", "test_multidevice_control.py",
                                  "test_activity_log.py", "test_system_log.py",
                                  "test_control_recovery.py", "test_web.py")
                elif sub == "control/audit.py":
                    selected |= t("test_activity_log.py", "test_interactive_control.py",
                                  "test_control_recovery.py", "test_unbalanced_support_physical.py")
                elif sub == "control/operating_modes.py":
                    selected |= t("test_operating_modes.py", "test_commissioning_baseline.py",
                                  "test_peak_shaving_control.py", "test_control_recovery.py",
                                  "test_interactive_control.py",
                                  "test_unbalanced_support_physical.py",
                                  "test_multidevice_control.py")
                elif sub == "control/profiles.py":
                    selected |= t("test_control_profiles.py", "test_interactive_control.py",
                                  "test_commissioning_baseline.py")
                elif sub == "control/firmware_semantics.py":
                    selected |= t("test_firmware_semantics.py", "test_control_profiles.py",
                                  "test_operating_modes.py")
                elif sub == "control/inventory.py":
                    selected |= t("test_control_profiles.py", "test_interactive_control.py",
                                  "test_commissioning_baseline.py")
                else:
                    selected |= PHYSICAL_CONTROL_TESTS
                reasons.append(f"{rel}: control subsystem")
                continue
            if sub.startswith("command/"):
                selected |= PHYSICAL_CONTROL_TESTS
                reasons.append(f"{rel}: command/physical-control safety suite")
                continue
            if sub.startswith("gateway/"):
                selected |= t("test_remote_rtu.py", "test_remote_rtu_e2e.py",
                              "test_unbalanced_support_physical.py",
                              "test_authorization_integration.py",
                              "test_command_phase6.py",
                              "test_peak_shaving_mode4_gateway_bench.py",
                              "test_devices.py")
                reasons.append(f"{rel}: gateway transport/security suite")
                continue
            if sub.startswith("ems/"):
                selected |= t("test_ems_core.py", "test_ems_runtime.py",
                              "test_ems_cross_process.py", "test_ems_research.py",
                              "test_ems_phase31.py", "test_ems_supervised_regulation.py",
                              "test_supervision_integration.py", "test_emonio_independence.py",
                              "test_control_profiles.py")
                reasons.append(f"{rel}: EMS suite")
                continue
            if sub.startswith("chint/"):
                selected |= t("test_chint_cli.py", "test_chint_comparison.py",
                              "test_chint_decoder.py", "test_chint_rtu.py",
                              "test_chint_store.py", "test_chint_web.py")
                reasons.append(f"{rel}: CHINT suite")
                continue
            if sub.startswith("transport/"):
                if sub == "transport/modbus_rtu.py":
                    selected |= t("test_modbus_rtu.py", "test_modbus_rtu_integration.py",
                                  "test_command_phase5.py", "test_command_phase6.py",
                                  "test_flexible_communication.py")
                elif sub == "transport/remote_rtu.py":
                    selected |= t("test_remote_rtu.py", "test_remote_rtu_e2e.py",
                                  "test_flexible_communication.py")
                else:
                    selected |= t("test_devices.py", "test_flexible_communication.py",
                                  "test_v091_quality_reliability.py", "test_modbus_rtu.py",
                                  "test_remote_rtu.py", "test_v092_architecture.py")
                reasons.append(f"{rel}: transport/config suite")
                continue
            if sub in TOP_LEVEL_SOURCE:
                selected |= TOP_LEVEL_SOURCE[sub]
                reasons.append(f"{rel}: module subsystem")
                continue
            # Unknown application module: use direct references if any, else
            # retain the architectural check and mandatory safety set without
            # escalating to the complete release/browser suite.
            refs = referencing_tests(Path(sub).stem)
            if refs:
                selected |= refs
                reasons.append(f"{rel}: referencing tests")
            else:
                selected |= t("test_v092_architecture.py")
                reasons.append(f"{rel}: unmapped module architecture check")
            continue
        if rel.startswith("registers/"):
            selected |= t("test_catalogue.py", "test_decoder.py", "test_capability_mask.py",
                          "test_auxiliary.py", "test_metadata_discovery.py",
                          "test_battery_metadata.py", "test_firmware_semantics.py",
                          "test_ems_research.py", "test_extended_diagnostics.py")
            reasons.append(f"{rel}: register catalogue/decode tests")
            continue
        if rel.startswith("fixtures/"):
            selected |= t("test_chint_cli.py", "test_chint_comparison.py",
                          "test_chint_decoder.py", "test_chint_rtu.py",
                          "test_chint_store.py", "test_chint_web.py")
            reasons.append(f"{rel}: CHINT fixture tests")
            continue
        if rel.startswith(("config.", "config.example", "config.ems", "config.gateway")):
            selected |= t("test_devices.py", "test_lifecycle.py", "test_auxiliary.py",
                          "test_chint_web.py", "test_ems_core.py")
            reasons.append(f"{rel}: example configuration")
            continue
        if rel.endswith("-sofar-monitor.sh"):
            selected |= t("test_lifecycle.py")
            reasons.append(f"{rel}: lifecycle script")
            continue
        if rel.startswith(("tools/", "scripts/")) and rel.endswith(".py"):
            refs = referencing_tests(Path(rel).stem)
            if refs:
                selected |= refs
                reasons.append(f"{rel}: referencing tool tests")
            else:
                reasons.append(f"{rel}: compile only (no direct test references)")
            continue
        # Other repository metadata (e.g. .gitignore) needs no app tests.
        reasons.append(f"{rel}: no application test mapping")

    selected = {path for path in selected if (ROOT / path).exists()}
    return selected, full, reasons


def compile_changed_python(changed: list[str]) -> None:
    python_files = [
        rel for rel in changed
        if rel.endswith(".py")
        and not rel.startswith(("research/", "docs/"))
        and (ROOT / rel).exists()
    ]
    if not python_files:
        return
    with tempfile.TemporaryDirectory(prefix="pycache-") as tmp:
        for rel in python_files:
            target = Path(tmp) / (rel.replace("/", "_") + "c")
            py_compile.compile(str(ROOT / rel), cfile=str(target), doraise=True)
    print(f"Compiled {len(python_files)} changed Python file(s).")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run risk-based validation for changed/untracked files."
    )
    parser.add_argument(
        "--base",
        metavar="REF",
        help="validate committed branch changes plus working-tree changes against merge-base(REF, HEAD)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    changed = git_changed_files(base=args.base)
    if not changed:
        scope = f" against {args.base}" if args.base else ""
        print(f"No changed files{scope}; nothing to validate.")
        return 0
    scope = f" against {args.base}" if args.base else ""
    print(f"Changed files ({len(changed)}){scope}: {', '.join(changed)}")

    docs_changed = any(
        rel.endswith(".md") or rel.startswith("docs/") or rel == "AGENTS.md"
        for rel in changed
    )
    research_changed = any(rel.startswith("research/") for rel in changed)
    application_changed = any(
        not (rel.endswith(".md") or rel.startswith("docs/") or rel.startswith("research/"))
        and rel not in WORKFLOW_SCRIPTS
        for rel in changed
    )

    if args.base:
        compare = git_compare_ref(ROOT, args.base)
        run(["git", "diff", "--check", compare])
    else:
        run(["git", "diff", "--check"])
    if docs_changed:
        run([str(PY), "scripts/verify_docs.py"])
    if research_changed:
        research_cmd = ["bash", "research/verify_research.sh", "--changed"]
        if args.base:
            research_cmd += ["--base", args.base]
        run(research_cmd)

    compile_changed_python(changed)

    if not application_changed:
        print("No application changes: documentation/workflow checks only; pytest not required.")
        return 0

    selected, full, reasons = select_tests(changed)
    for reason in reasons:
        print(f"  select: {reason}")
    if full:
        approval = os.environ.get("ARI_FULL_REGRESSION_APPROVED", "").strip().lower()
        if approval not in {"1", "true", "yes"}:
            print(
                "Shared test/packaging configuration changed: release validation required. "
                "Full regression requires explicit operator approval; run: "
                "ARI_FULL_REGRESSION_APPROVED=1 scripts/test.sh release",
                file=sys.stderr,
            )
            return 77
        print("Shared test/packaging configuration changed: running approved release validation.")
        return run(["bash", "scripts/test.sh", "release"]).returncode
    if not selected:
        print("No affected pytest files selected; compile and consistency checks passed.")
        return 0
    test_args = sorted(selected)
    print(f"Selected {len(test_args)} test file(s): {' '.join(test_args)}")
    return run([str(PY), "-m", "pytest", "-q", *test_args]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
