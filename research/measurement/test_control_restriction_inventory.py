#!/usr/bin/env python3
"""Deterministic synthetic checks for control_restriction_inventory.py."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import control_restriction_inventory as audit  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


class TestControlRestrictionInventory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inventory = audit.build_inventory(ROOT)

    def test_contract_and_read_only_flags(self):
        self.assertEqual(self.inventory["contract"], "control_restriction_inventory_v1")
        self.assertTrue(self.inventory["read_only"])
        self.assertFalse(self.inventory["physical_control"])

    def test_effective_schedule_bounds_presets(self):
        effective = self.inventory["effective_schedule_bounds_by_ems_preset"]
        self.assertEqual(effective["disabled_default_1w"], {
            "gdes_w": [-1, 1], "blo_w": [-1, 1], "bup_w": [0, 1]})
        self.assertEqual(effective["documented_local_500w"], {
            "gdes_w": [-500, 400], "blo_w": [-200, 400], "bup_w": [0, 400]})
        self.assertEqual(effective["tracked_example_2000_5000w"], {
            "gdes_w": [-500, 400], "blo_w": [-200, 400], "bup_w": [0, 400]})

    def test_extracted_reviewed_and_gateway_constants(self):
        self.assertEqual(self.inventory["reviewed_schedule_bounds"], {
            "gdes_w": (-500, 400), "blo_w": (-200, 400), "bup_w": (0, 400)})
        constants = self.inventory["constants"]
        self.assertEqual(
            constants["interactive"]["REVIEWED_BUP_MAX_CHARGE_W"]["value"], 400)
        self.assertEqual(
            constants["unbalanced"]["PEAK_SHAVING_MIN_W"]["value"], 100)
        self.assertEqual(
            constants["unbalanced"]["PEAK_SHAVING_MAX_W"]["value"], 65535)
        self.assertEqual(
            constants["gateway_config"]["MAX_PASSIVE_SCHEDULE_ABS_W"]["value"], 500)
        self.assertEqual(
            constants["unbalanced"]["MAX_SESSION_COMMANDS"]["value"], 30)

    def test_known_cross_layer_checks(self):
        checks = self.inventory["checks"]
        self.assertTrue(checks["disabled_ems_1w_fallback_clips_manual_schedule"]["value"])
        self.assertFalse(checks["extended_passive_semantics_resolved"]["value"])
        self.assertTrue(checks["extended_passive_listed_in_firmware_profiles"]["value"])
        self.assertTrue(checks["extended_passive_firmware_absent_documented"]["value"])
        self.assertFalse(checks["peak_mode4_ari_identity_hardcoded"]["value"])
        self.assertTrue(checks["peak_mode4_reviewed_dual_identity_present"]["value"])
        self.assertTrue(checks["peak_100w_is_strict_boundary_non_engaging"]["value"])
        self.assertTrue(checks["gateway_schedule_abs_cap_wider_than_reviewed_envelope"]["value"])
        self.assertTrue(checks["legacy_rate_policy_session_50_vs_active_30"]["value"])
        self.assertTrue(checks["stale_doc_gdes_minus200_present"]["value"])

    def test_cli_json_and_markdown_are_deterministic(self):
        first = subprocess.check_output(
            [sys.executable, str(ROOT / "research/measurement/control_restriction_inventory.py")],
            cwd=ROOT, text=True)
        second = subprocess.check_output(
            [sys.executable, str(ROOT / "research/measurement/control_restriction_inventory.py")],
            cwd=ROOT, text=True)
        self.assertEqual(first, second)
        self.assertEqual(json.loads(first)["contract"], "control_restriction_inventory_v1")
        markdown = subprocess.check_output(
            [sys.executable, str(ROOT / "research/measurement/control_restriction_inventory.py"),
             "--format", "markdown"], cwd=ROOT, text=True)
        self.assertIn("# Control restriction inventory", markdown)
        self.assertIn("disabled_default_1w", markdown)


if __name__ == "__main__":
    unittest.main()
