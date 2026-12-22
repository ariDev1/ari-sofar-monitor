#!/usr/bin/env python3
"""Invariant tests for the offline Peak Shaving model (research only)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import simulate_peak_shaving as m  # noqa: E402


class TestCodecAndFirmwareRange(unittest.TestCase):
    def test_high_word_first_roundtrip_and_atomic_four_words(self):
        words = m.encode_thresholds(100, 200)
        self.assertEqual(words, [0, 100, 0, 200])
        self.assertEqual(m.decode_thresholds(words), {
            m.THRESHOLD_1: 100, m.THRESHOLD_2: 200})
        self.assertEqual(m.encode_thresholds(0x12345, 65535),
                         [1, 0x2345, 0, 65535])
        with self.assertRaises(ValueError):
            m.decode_thresholds([0, 100, 0])

    def test_v120_and_v112_boundary_validation_difference(self):
        # Both builds reject > internal 655000 with exception 3.
        for variant in ("v120", "v112"):
            r = m.validate_firmware_write(variant, 655001, 200)
            self.assertFalse(r["accepted_by_firmware_handler"])
            self.assertEqual(r["exception_code"], 3)
            # 65536..655000 is accepted internally but outside manufacturer
            # safe range [100, 65535] and must never be treated as writable safe.
            r2 = m.validate_firmware_write(variant, 65536, 200)
            self.assertTrue(r2["accepted_by_firmware_handler"])
            self.assertFalse(r2["within_manufacturer_safe_range"])
        # V120 rejects <100; V112 structurally has no minimum check.
        for value in (0, 50, 99):
            r120 = m.validate_firmware_write("v120", value, 200)
            self.assertFalse(r120["accepted_by_firmware_handler"])
            self.assertEqual(r120["exception_code"], 3)
            r112 = m.validate_firmware_write("v112", value, 200)
            self.assertTrue(r112["accepted_by_firmware_handler"])
            self.assertFalse(r112["within_manufacturer_safe_range"])
        for value in (100, 101, 110, 150, 200, 300, 400):
            self.assertTrue(m.validate_firmware_write(
                "v120", value, 400)["within_manufacturer_safe_range"])
            self.assertTrue(m.validate_firmware_write(
                "v112", value, 400)["within_manufacturer_safe_range"])

    def test_boundary_sweep_covers_all_required_values(self):
        rows = m.boundary_sweep()
        seen = set()
        for row in rows:
            for key in ("threshold_1_alone_w", "threshold_2_alone_w"):
                if key in row:
                    seen.add(row[key])
        self.assertEqual(seen, set(m.BOUNDARY_VALUES_W))


class TestFramesAndOrdering(unittest.TestCase):
    def test_immediate_vs_runtime_p5_sign_and_limits(self):
        demo = m.immediate_vs_runtime_demo()
        self.assertEqual(demo["immediate_frame"]["P4"], 200)
        self.assertEqual(demo["immediate_frame"]["P5"], 100)
        self.assertEqual(demo["immediate_frame"]["Bup"], 20000)
        self.assertEqual(demo["immediate_frame"]["Blo"], -20000)
        self.assertEqual(demo["runtime_mode4_frame"]["P5"], -100)
        self.assertEqual(demo["runtime_mode4_frame"]["P4"], 200)
        self.assertEqual(demo["runtime_mode4_frame"]["Bup"], 15000)
        self.assertEqual(demo["runtime_mode4_frame"]["Blo"], -15000)
        self.assertTrue(demo["p5_sign_conflict"]["conflict"])

    def test_limit_state_byte_and_unknown_state(self):
        for byte, limit in ((0x20, 20000), (0x15, 15000), (0x10, 10000)):
            state = m.RuntimeState()
            res = m.immediate_handler_write(state, 100, 200,
                                            limit_state_byte=byte)
            self.assertTrue(res["accepted"])
            self.assertEqual(res["frame"]["Bup"], limit)
            self.assertEqual(res["frame"]["Blo"], -limit)
        unknown = m.RuntimeState()
        res = m.immediate_handler_write(unknown, 100, 200,
                                        limit_state_byte=0x99)
        self.assertTrue(res["accepted"])
        self.assertIsNone(res["frame"]["Bup"])
        self.assertIsNone(res["frame"]["Blo"])
        self.assertTrue(res["immediate_vs_runtime"][
            "unknown_state_byte_uninitialized_limits"])

    def test_persistence_partial_failure_and_mode0_does_not_clear_nvm(self):
        state = m.RuntimeState(variant="v120",
                               nvm_thresholds=(100, 100),
                               ram_thresholds=(100, 100))
        failed = m.immediate_handler_write(state, 300, 400, ack=False)
        self.assertFalse(failed["accepted"])
        self.assertEqual(failed["exception_code"], 4)
        self.assertEqual(failed["ram_thresholds"], [300, 400])
        self.assertEqual(failed["nvm_thresholds"], [100, 100])
        self.assertEqual(failed["frame"]["P5"], 300)
        # Runtime mode4 builder corrects P5 sign and sets dirty only when changed.
        state.runtime_record = dict(failed["frame"])
        state.dirty = False
        built = m.runtime_mode4_builder(state, model_base_w=15000,
                                       voltage_word=2300)
        self.assertTrue(built["p5_changed"])
        self.assertTrue(built["dirty"])
        self.assertEqual(built["frame"]["P5"], -300)
        self.assertEqual(built["frame"]["P4"], 400)
        self.assertEqual(built["frame"]["Bup"], 15000)
        # A second build with unchanged RAM thresholds does not re-dirty.
        state.dirty = False
        built2 = m.runtime_mode4_builder(state, model_base_w=15000,
                                        voltage_word=2300)
        self.assertFalse(built2["dirty"])
        # Mode 0 clears runtime P4/P5 but keeps NVM/ram thresholds.
        restored = m.mode0_restore(state)
        self.assertEqual(restored["after"]["P4"], 0)
        self.assertEqual(restored["after"]["P5"], 0)
        self.assertEqual(restored["nvm_thresholds_preserved"], [100, 100])
        dispatch = m.runtime_dispatch_send(state)
        self.assertTrue(dispatch["sent"])
        dispatch2 = m.runtime_dispatch_send(state)
        self.assertFalse(dispatch2["sent"])

    def test_pmax_voltage_scaling_math(self):
        self.assertEqual(m.pmax_from_model(15000, 1700), 15000)
        self.assertEqual(m.pmax_from_model(15000, 2300), 15000)
        # Arithmetic static formula: (15000//10)*1699/230 = 11080.43 truncated.
        self.assertEqual(m.pmax_from_model(15000, 1700 - 1), 11080)
        self.assertEqual(m.pmax_from_model(10000, 1150), 5000)


class TestRegulationBoundaries(unittest.TestCase):
    def test_strict_threshold_and_dwell_v120_v112(self):
        # Exactly 100 W does not engage the strict P4>100 / P5<-100 branches.
        for variant in ("v120", "v112"):
            r100 = m.simulate_regulation(
                variant, 200, 100, grid_feedback_w=300, passes=700)
            self.assertTrue(r100["strict_p4_gt_100"] is False)
            self.assertIsNone(r100["first_z_change_pass"])
            self.assertEqual(r100["final_z_w"], 0.0)
            r101 = m.simulate_regulation(
                variant, 200, 101, grid_feedback_w=300, passes=700)
            self.assertTrue(r101["strict_p4_gt_100"])
            if variant == "v120":
                self.assertEqual(r101["first_z_change_pass"], 601)
            else:
                self.assertEqual(r101["first_z_change_pass"], 1)
            self.assertEqual(r101["final_z_w"], -101.0)
        # Runtime negative P5=-threshold1 branch: >600 dwell both builds.
        for variant in ("v120", "v112"):
            r100 = m.simulate_regulation(
                variant, 100, 200, grid_feedback_w=-300, passes=700,
                frame_source="runtime")
            self.assertFalse(r100["strict_p5_lt_minus100"])
            self.assertIsNone(r100["first_z_change_pass"])
            r101 = m.simulate_regulation(
                variant, 101, 200, grid_feedback_w=-300, passes=700,
                frame_source="runtime")
            self.assertTrue(r101["strict_p5_lt_minus100"])
            self.assertEqual(r101["first_z_change_pass"], 601)
            self.assertEqual(r101["final_z_w"], 101.0)

    def test_filters_and_mode_flag_paths_are_bounded(self):
        # Synthetic filter response reaches the target only through the DS
        # filter/dwell; no claim of physical timing.
        early = m.simulate_regulation("v112", 200, 101,
                                      grid_feedback_w=300, passes=1)
        late = m.simulate_regulation("v112", 200, 101,
                                     grid_feedback_w=300, passes=700)
        self.assertLess(abs(early["final_f30_or_f2c"]), 300.0)
        self.assertLessEqual(abs(late["final_f30_or_f2c"]), 300.0)
        self.assertGreater(late["final_f30_or_f2c"], early["final_f30_or_f2c"])


class TestLcdEditor(unittest.TestCase):
    def test_lcd_open_seeds_second_value_100_w_without_persisting(self):
        state = m.RuntimeState(variant="v120", ram_thresholds=(0, 0),
                               nvm_thresholds=(0, 0))
        opened = m.lcd_editor_open(state)
        self.assertEqual(opened["editor"]["editor_watts"], (0, 100))
        self.assertEqual(opened["display_texts"], ["000.0 kW", "000.1 kW"])
        self.assertEqual(opened["display_kw"], [0.0, 0.1])
        self.assertEqual(opened["stored_ram_before"], [0, 0])
        self.assertEqual(opened["stored_nvm_before"], [0, 0])
        self.assertTrue(opened["stored_ram_unchanged"])
        self.assertTrue(opened["stored_nvm_unchanged"])
        # V120 and V112 init functions are structurally equivalent.
        for variant, addresses in m.LCD_EDITOR_ADDRESSES.items():
            state.variant = "v112" if variant == "V112351" else "v120"
            res = m.lcd_editor_open(state)
            self.assertEqual(res["editor"]["editor_watts"], (0, 100))
            self.assertEqual(res["display_texts"][1], "000.1 kW")
            self.assertEqual(res["addresses"], addresses)
            for key, value in addresses.items():
                if key.endswith("_file"):
                    self.assertEqual(
                        addresses[key.replace("_file", "_runtime")] - 0x8000,
                        value)
        self.assertEqual(m.LCD_EDITOR_ADDRESSES["V120005"][
            "mode_save_dispatcher_runtime"], 0x167F8)
        self.assertEqual(m.LCD_EDITOR_ADDRESSES["V112351"][
            "mode_save_dispatcher_runtime"], 0x169A0)

    def test_lcd_input_multiplies_by_100_and_confirmation_persists_mode4(self):
        state = m.RuntimeState(variant="v120", ram_thresholds=(0, 0),
                               nvm_thresholds=(0, 0))
        editor = m.LcdEditorState(**m.lcd_editor_open(state)["editor"])
        entered = m.lcd_editor_input(editor, 0, 5)  # 0.5 kW = 500 W
        self.assertEqual(entered["stored_editor_watts"], 500)
        self.assertEqual(entered["resolution_w"], 100)
        self.assertEqual(entered["display_texts"], ["000.5 kW", "000.1 kW"])
        confirmed = m.lcd_editor_confirm(state, editor)
        self.assertTrue(confirmed["accepted"])
        self.assertEqual(confirmed["mode"], 4)
        self.assertEqual(confirmed["ram_thresholds"], [500, 100])
        self.assertEqual(confirmed["nvm_thresholds"], [500, 100])
        self.assertEqual(confirmed["persisted_nvm_addresses"], [0x0B30, 0x2B30])
        self.assertFalse(confirmed["uses_modbus_immediate_handler"])
        # Confirming after an untouched open also persists the unseen 100 W seed.
        state2 = m.RuntimeState(variant="v112", ram_thresholds=(0, 0),
                                nvm_thresholds=(0, 0))
        editor2 = m.LcdEditorState(**m.lcd_editor_open(state2)["editor"])
        confirmed2 = m.lcd_editor_confirm(state2, editor2)
        self.assertEqual(confirmed2["nvm_thresholds"], [0, 100])
        # Exact restoration of observed original 0/0 remains class C; returning
        # only to Self-use leaves the persistent NVM thresholds in place.
        restore = m.classify_restoration("v120", (0, 0))
        self.assertEqual(restore["classification"], "C")
        self.assertFalse(restore["threshold_restore_exact"])
        self.assertEqual(restore["mode_restore_only_classification"], "B")
        self.assertEqual(state.nvm_thresholds, (500, 100))
        demo = m.lcd_behavior_demo()
        self.assertEqual(demo["lcd_editor"]["display_texts"][1], "000.1 kW")
        self.assertTrue(demo["mode_only_return_to_self_use"][
            "persistent_thresholds_preserved"])


class TestObjectivesAndRestoration(unittest.TestCase):
    def test_exact_and_infeasible_objective_distinction(self):
        exact = m.battery_tracking(200, 400, 250, 300)
        self.assertTrue(exact["feasible"])
        self.assertFalse(exact["saturated"])
        self.assertAlmostEqual(exact["achieved_import_w"], 150.0)
        sat = m.battery_tracking(50, 1000, 0, 200)
        self.assertFalse(sat["feasible"])
        self.assertTrue(sat["saturated"])
        self.assertAlmostEqual(sat["residual_above_limit_w"], 750.0)
        no_import = m.battery_tracking(100, 50, 100, 200)
        self.assertEqual(no_import["classification"],
                         "no_grid_import_no_discharge_needed")
        within = m.battery_tracking(500, 300, 0, 100)
        self.assertEqual(within["classification"],
                         "exact_import_below_or_at_limit")

    def test_restoration_classes_never_promote_b_c_to_exact(self):
        demo = m.restoration_demo()
        self.assertEqual(demo["valid_original"]["classification"], "A")
        self.assertTrue(demo["valid_original"]["exact_mode_and_thresholds"])
        for key in ("v120_observed_zero", "v112_observed_zero"):
            item = demo[key]
            self.assertEqual(item["classification"], "C")
            self.assertFalse(item["exact_mode_and_thresholds"])
            self.assertFalse(item["threshold_restore_exact"])
            self.assertEqual(item["mode_restore_only_classification"], "B")
        unchanged = demo["unchanged_zero_mode_restore"]
        self.assertTrue(unchanged["exact_mode_and_thresholds"])
        for key in ("accepted_v120_zero", "accepted_v112_zero"):
            accepted = demo[key]
            self.assertEqual(accepted["classification"], "B")
            self.assertFalse(accepted["exact_mode_and_thresholds"])
            self.assertTrue(accepted["mode_restore_exact"])
            self.assertFalse(accepted["threshold_restore_exact"])
            self.assertFalse(accepted["threshold_restoration_performed"])
            self.assertTrue(accepted["retains_configured_thresholds"])
            self.assertTrue(accepted["persistent_configuration_accepted"])
        # A valid captured original retains exact classification A even when
        # persistent configuration acceptance is configured on the device.
        self.assertEqual(
            demo["accepted_valid_original"]["classification"], "A")
        self.assertTrue(demo["accepted_valid_original"][
            "exact_mode_and_thresholds"])
        semantics = demo["direction_semantics"]
        self.assertEqual(semantics[m.THRESHOLD_1]["grid_direction"],
                         "import_purchase_buy")
        self.assertEqual(semantics[m.THRESHOLD_1]["battery_action"],
                         "discharge")
        self.assertEqual(semantics[m.THRESHOLD_2]["grid_direction"],
                         "export_sell")
        self.assertEqual(semantics[m.THRESHOLD_2]["battery_action"], "charge")
        plan = demo["commissioning_verification_plan"]
        sequence = "\n".join(plan["required_sequence"]).lower()
        self.assertIn("self-use mode 0", sequence)
        self.assertIn("readback", sequence)
        self.assertIn("retain configured thresholds", sequence)
        self.assertIn("do not write original [0,0]", sequence)
        self.assertTrue(plan[
            "transient_questions_requiring_physical_verification"])
        self.assertTrue(any(">600" in item for item in plan[
            "transient_questions_requiring_physical_verification"]))
        self.assertIn("none", plan["physical_claim"].lower())


if __name__ == "__main__":
    unittest.main()
