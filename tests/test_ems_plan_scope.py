"""Offline command-plan checks. Record dispatch attempts without a transport."""
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest

from ari_sofar.ems_controller.config import FIXED_PASSIVE
from ari_sofar.ems_controller.execution import AutonomousExecutionManager, _scope_words_valid


class ProfileScopeTest(unittest.TestCase):
    def setUp(self):
        manager = object.__new__(AutonomousExecutionManager)
        self.manager = manager
        manager.execution_config = SimpleNamespace(max_writes_per_boot=8)
        manager._write_count_boot = 0
        manager._state = {}
        manager.wall_clock = lambda: datetime.now(timezone.utc)
        self.original = dict(FIXED_PASSIVE, mode=0, blo_w=0, bup_w=0)
        manager._original = {"original": self.original}
        self.bounds = {"gdes_w": [-500, 400], "blo_w": [-200, 400], "bup_w": [0, 400]}
        self.auth = {"restoration_allowed_modes": [0, 3], "scopes": [
            {"kind": "operating_mode", "register_address": 0x1110,
             "allowed_values": [0, 3], "width": 1},
            {"kind": "passive_schedule", "register_address": 0x1187,
             "bounds": self.bounds, "width": 6}]}
        self.attempts = []
        bank = {}

        def dispatch(auth, address, words, **kwargs):
            if not _scope_words_valid(manager._authorization_scope(auth, address), words):
                return {"request_status": "failure", "physical_transmission": False}
            self.attempts.append(address)
            bank[address] = words
            return {"request_status": "success", "physical_transmission": True}

        manager._write_words = dispatch
        manager._read_single = lambda address, count: SimpleNamespace(
            ok=True, raw_words=bank[address])

    def apply(self, actual=None):
        return self.manager._apply_desired_profile(
            self.auth, FIXED_PASSIVE, actual or self.original)

    def test_schedule_outside_scope_blocks_before_mode(self):
        self.bounds["blo_w"] = [0, 50]
        ok, _, result = self.apply()
        self.assertEqual(self.attempts, [])
        self.assertFalse(ok)
        self.assertFalse(result["physical_transmission"])

    def test_restore_outside_scope_blocks_before_mode(self):
        self.bounds["blo_w"] = [50, 200]
        ok, _, result = self.apply()
        self.assertEqual(self.attempts, [])
        self.assertFalse(ok)
        self.assertFalse(result["physical_transmission"])

    def test_valid_plan(self):
        self.assertTrue(self.apply()[0])
        self.assertEqual(self.attempts, [0x1110, 0x1187])

    def test_no_change_at_reserve(self):
        self.original["mode"] = 3
        self.manager._write_count_boot = 7
        self.assertTrue(self.apply(FIXED_PASSIVE)[0])
        self.assertEqual(self.attempts, [])

    def test_change_at_reserve(self):
        self.original["mode"] = 3
        self.manager._write_count_boot = 7
        ok, _, result = self.apply()
        self.assertFalse(ok)
        self.assertEqual(result["error_category"], "write_budget_reserved_for_restoration")
        self.assertEqual(self.attempts, [])

    def active_with_draft(self):
        manager = self.manager
        self.original["mode"] = 3
        manager._state.update(state="active_regulation", restoration_required=True,
                              active_profile=dict(FIXED_PASSIVE))
        manager._desired_provider = lambda: dict(self.original)
        manager._write_count_boot = 7
        manager.execution_config.enabled = True
        manager._persist_failed = manager._state_corrupt = False
        manager._unresolved_write = None

    def test_draft_equal_to_original_does_not_release_live_reserve(self):
        self.active_with_draft()
        self.assertEqual(self.manager._restoration_write_reserve(), 1)

    def test_normal_activation_cannot_use_stop_restore_slot(self):
        self.active_with_draft()
        ok, _, result = self.manager._apply_desired_profile(
            self.auth, self.original, FIXED_PASSIVE)
        self.assertFalse(ok)
        self.assertEqual(result["error_category"], "write_budget_reserved_for_restoration")
        self.assertEqual(self.attempts, [])

    def test_action_unavailable_at_reserve(self):
        self.active_with_draft()
        action = self.manager._actions_status({"valid": True})["activate-reference"]
        self.assertFalse(action["available"])
        self.assertEqual(action["reason"], "write_budget_reserved_for_restoration")

    def test_stale_or_missing_confirmation_blocks_before_lease(self):
        import threading
        self.active_with_draft()
        manager = self.manager
        manager._lock = threading.RLock()
        manager._validate_ready = lambda: (self.auth, None)
        manager._is_supervised_session = lambda: False
        manager._blocked_result = lambda category, *args: category
        manager._ownership_lease_valid_for_active = lambda: self.fail("lease reached")
        for payload in ({}, {"expected_desired": FIXED_PASSIVE}):
            self.assertEqual(manager.activate_reference(payload),
                             "reference_confirmation_mismatch")

    def test_pending_high_bup_does_not_block_active_low_bup(self):
        self.active_with_draft()
        manager = self.manager
        manager._state["active_profile"] = dict(FIXED_PASSIVE, bup_w=100)
        manager._desired_provider = lambda: dict(FIXED_PASSIVE)
        manager.config = SimpleNamespace(mask_max_age_s=30)
        blocks = {
            0x1110: [3], 0x1187: [0, 0, 0, 100, 0, 100], 0x0404: [2],
            0x0604: [4000, 0, 0, 7, 70, 99], 0x900B: [10033],
            0x900E: [70, 4000, 0, 25, 70, 99, 0, 0],
            0x0644: [50, 1333],
        }
        def read(address, count, **kwargs):
            default = 65535 if address in (0x400, 0x640, 0x9000, 0x1100, 0x1180) else 0
            words = blocks.get(address, [default] * count)
            return SimpleNamespace(ok=True, raw_words=words, response_received_at=None)
        manager._original_error = None
        manager._read_single = read
        snapshot, blockers, _ = manager._read_fresh_snapshot()
        self.assertNotIn("proposed_battery_current_exceeds_limit", blockers)
        self.assertIn("proposed_battery_current_exceeds_limit",
                      manager._non_authorization_preflight_blockers(snapshot, FIXED_PASSIVE))

    def test_exact_confirmation_reaches_lease_check(self):
        import threading
        self.active_with_draft()
        manager = self.manager
        manager._lock = threading.RLock()
        manager._validate_ready = lambda: (self.auth, None)
        manager._is_supervised_session = lambda: False
        manager._blocked_result = lambda category, *args: category
        manager._ownership_lease_valid_for_active = lambda: (False, "lease_lost")
        result = manager.activate_reference({"expected_desired": dict(self.original)})
        self.assertEqual(result, "ownership_conflict")
        self.assertEqual(self.attempts, [])

    def test_return_cannot_override_active_with_request_body(self):
        import threading
        self.active_with_draft()
        manager = self.manager
        manager._state["state"] = "manual_ownership"
        self.auth["authorization_sha256"] = "synthetic"
        manager._lock = threading.RLock()
        manager._validate_ready = lambda: (self.auth, None)
        manager._blocked_result = lambda category, *args: category
        manager._persist = lambda: self.fail("attempted to change durable state")
        before = dict(manager._state)
        self.assertEqual(manager.start_ems({"desired": dict(self.original)}),
                         "start_target_mismatch")
        self.assertEqual(manager._state, before)

    def test_resume_without_target_cannot_adopt_pending_reference(self):
        from ari_sofar.ems_controller.desired import DesiredConfigError
        self.active_with_draft()
        manager = self.manager
        manager._state.pop("active_profile")
        manager._last_verified_actual = None
        for state in ("manual_ownership", "paused", "fault"):
            with self.subTest(state=state):
                manager._state["state"] = state
                with self.assertRaises(DesiredConfigError):
                    manager._start_target_profile()

    def test_normal_resume_preserves_active_target(self):
        self.active_with_draft()
        for state in ("manual_ownership", "paused", "fault"):
            self.manager._state["state"] = state
            self.assertEqual(self.manager._start_target_profile(), FIXED_PASSIVE)

    def test_recovery_without_target_never_uses_draft(self):
        self.active_with_draft()
        manager = self.manager
        manager._state.pop("active_profile")
        manager._state["state"] = "recovering"
        manager._last_verified_actual = None
        manager._restoration_obligation_valid = lambda: True
        manager._ensure_clients = lambda auth: self.fail("attempted recovery")
        manager._persist = lambda: True
        manager._emit = lambda *args: None
        manager.status = lambda: dict(manager._state)
        result = manager._supervise_recovery(self.auth)
        self.assertEqual(result["reason"], "active_profile_unavailable")
        self.assertTrue(result["restoration_required"])
