"""Focused Phase 9C Inverter Control browser workflow regressions.

Synthetic Worker service with loopback fixtures only; no production service,
configuration, serial port, gateway or inverter is accessed.
"""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace as NS

import pytest

from test_interactive_control_browser import (
    _authorize_ui, _open_control_details, _open_control_workspace, _select_mode,
    _start_control_service,
)


class _FakeEmsExecution:
    """Minimal Viewer-proxy/controller execution double for UI coordination."""

    def __init__(self):
        self.state = "active_regulation"
        self.ownership = {
            "held": True,
            "mode": "autonomous_control",
            "owner_id": "ems-autonomous:inverter_home:27",
        }
        self.active_profile = {
            "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
            "timeout_s": 0, "timeout_action": 0,
        }
        self.actual_profile = dict(self.active_profile)
        self.desired = dict(self.active_profile)
        self.restoration_required = True
        self.calls = []

    def restoration_preview(self):
        destination = {
            "mode": 0, "gdes_w": 0, "blo_w": 0, "bup_w": 0,
            "timeout_s": 0, "timeout_action": 0,
        }
        current = dict(self.active_profile or self.actual_profile or {})
        changes = [
            {"field": key, "current": current.get(key),
             "target": destination[key]}
            for key in ("mode", "gdes_w", "blo_w", "bup_w",
                        "timeout_s", "timeout_action")
            if current.get(key) != destination[key]
        ]
        return {
            "available": bool(self.restoration_required),
            "reason": None if self.restoration_required
            else "restoration_not_required",
            "destination": destination,
            "current_profile": current,
            "steps": [
                {
                    "kind": "schedule", "target": "passive_schedule",
                    "register_address": 0x1187, "register_hex": "0x1187",
                    "words": [0, 0, 0, 0, 0, 0],
                    "values": {
                        "mode": 3, "gdes_w": 0, "blo_w": 0, "bup_w": 0,
                        "timeout_s": 0, "timeout_action": 0,
                    },
                },
                {
                    "kind": "mode", "target": "operating_mode",
                    "register_address": 0x1110, "register_hex": "0x1110",
                    "words": [0], "values": {"mode": 0},
                },
            ],
            "step_count": 2,
            "changes": changes,
            "original_snapshot_digest": "synthetic-original-digest-0123456789abcdef",
            "no_automatic_retry": True,
            "preview_only": True,
        }

    def write_management(self):
        return {
            "mode": "rolling_boot_window",
            "window_s": 600,
            "max_normal_writes_per_window": 4,
            "normal_writes_in_window": 7,
            "normal_write_headroom": max(0, 8 - 7),
            "restoration_write_reserve": 1,
            "restoration_writes_bypass_normal_window": True,
        }

    def execution_payload(self):
        active = self.state == "active_regulation"
        active_profile = (
            dict(self.active_profile)
            if isinstance(self.active_profile, dict) else None)
        pending_fields = [
            key for key in ("mode", "gdes_w", "blo_w", "bup_w",
                            "timeout_s", "timeout_action")
            if active_profile is not None and
            self.desired.get(key) != active_profile.get(key)
        ]
        return {
            "configured": True,
            "enabled": True,
            "state": self.state,
            "active_regulation": active,
            "regulation_confirmed": active,
            "ownership": {
                **self.ownership,
                "held": active,
                "mode": "autonomous_control" if active else "autonomous_control",
            } if active else {
                "held": False, "mode": "autonomous_control",
                "owner_id": "ems-autonomous:inverter_home:27",
            },
            "write_count_boot": 7,
            "max_writes_per_boot": 8,
            "restart_recovery_writes": 6,
            "restoration_write_reserve": 1,
            "restoration_required": bool(self.restoration_required),
            "restoration_verified": not bool(self.restoration_required),
            "unresolved_write": None,
            "restoration_failed": False,
            "state_persistence_failed": False,
            "execution_state_corrupt": False,
            "recovery_required": False,
            "desired": dict(self.desired),
            "active_profile": active_profile,
            "pending_reference_change": bool(pending_fields),
            "pending_reference_change_fields": pending_fields,
            "normal_write_headroom": 0,
            "write_management": self.write_management(),
            "restoration_preview": self.restoration_preview(),
            "status_publication": {
                "fresh": True,
                "execution_status_fresh": True,
                "stale": False,
                "evaluated_at": "2026-12-27T19:50:00+00:00",
                "age_s": 0.2,
                "max_age_s": 15.0,
            },
            "supervision": {
                "healthy": active, "fresh": True, "age_s": 0.2,
                "blockers": [],
            },
            "authorization": {"valid": True},
            "actions": {
                "manual-control": {
                    "available": self.state in (
                        "active_regulation", "monitoring", "paused"),
                    "reason": None if self.state in (
                        "active_regulation", "monitoring", "paused")
                        else "not_active"},
                "start": {
                    "available": self.state != "active_regulation",
                    "reason": None if self.state != "active_regulation"
                    else "already_active",
                },
                "activate-reference": {
                    "available": bool(active and pending_fields),
                    "reason": None if active and pending_fields else
                    ("no_pending_reference_change" if active else "not_active"),
                },
                "pause": {"available": active, "reason": None},
                "release-manual-ownership": {
                    "available": self.state == "manual_ownership" and
                                 not self.restoration_required,
                    "reason": None if (self.state == "manual_ownership" and
                                       not self.restoration_required)
                    else ("restoration_obligation_active"
                          if self.restoration_required else
                          "not_in_manual_ownership"),
                },
                "stop-restore": {
                    "available": bool(self.restoration_required) and
                                 self.state in (
                                     "active_regulation", "paused",
                                     "manual_ownership"),
                    "reason": None if self.restoration_required else
                    "restoration_not_available",
                },
                "reconcile": {"available": False,
                              "reason": "no_unresolved_write"},
                "transfer-activate": {
                    "available": self.state != "active_regulation",
                    "reason": None if self.state != "active_regulation"
                    else "already_active"},
            },
            "restoration_failure": None,
        }


class _FakeEmsProxy:
    def __init__(self):
        self.config = NS(enabled=True, status_token_file="synthetic",
                         config_token_file="synthetic")
        self.execution = _FakeEmsExecution()
        self.client = NS(request=self._client_request)
        self.profiles = []
        self.profile_calls = []

    def _client_request(self, method, path, token_file=None, payload=None):
        if method == "GET" and path == "/v1/execution":
            return self.execution.execution_payload()
        raise AssertionError(f"unexpected controller request {method} {path}")

    def emonio_measurement_payload(self):
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": False,
            "enabled": False,
            "online": False,
            "service_status": "not_supported",
            "not_supported": True,
            "error": {"category": "not_configured",
                      "message": "synthetic EMS proxy has no Emonio measurement"},
            "measurement": None,
            "physical_write_capability": False,
            "read_only": True,
        }

    @staticmethod
    def _profile_digest(name, desired):
        payload = {"name": name, "profile": "fixed_passive",
                   "desired": dict(desired)}
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def _preview_digest(active, target):
        payload = {
            "contract": "ems_controller_profile_preview_v1",
            "device_id": "inverter_home",
            "active_profile": dict(active),
            "target_profile": dict(target),
        }
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def execution_action(self, action, payload=None):
        payload = dict(payload or {})
        self.execution.calls.append((action, payload))
        if action == "manual-control":
            self.execution.state = "manual_ownership"
            return {
                "request_status": "success",
                "message": "Manual ownership ready; autonomous writes stopped "
                           "and ownership released to Inverter Control",
                "manual_handover_ready": True,
                "physical_transmission": False,
            }
        if action == "start":
            self.execution.state = "active_regulation"
            self.execution.restoration_required = True
            self.execution.active_profile = dict(self.execution.desired)
            self.execution.actual_profile = dict(self.execution.desired)
            return {
                "request_status": "success",
                "message": "EMS started; Fixed Passive profile active and verified",
                "physical_transmission": False,
            }
        if action == "activate-reference":
            self.execution.active_profile = dict(self.execution.desired)
            return {
                "request_status": "success",
                "message": "Stored reference activated; readback verified",
                "changed": True,
                "physical_transmission": False,
            }
        if action == "pause":
            self.execution.state = "paused"
            return {
                "request_status": "success",
                "message": "EMS paused; settings unchanged",
                "physical_transmission": False,
            }
        if action == "stop-restore":
            self.execution.state = "monitoring"
            self.execution.restoration_required = False
            return {
                "request_status": "success",
                "message": "Stop & Restore complete; original settings restored and verified",
                "changed": True,
                "physical_transmission": False,
            }
        if action == "reconcile":
            return {
                "request_status": "success",
                "message": "Reconciliation complete; no write was sent",
                "physical_transmission": False,
            }
        if action == "transfer-activate":
            self.execution.state = "active_regulation"
            self.execution.restoration_required = True
            target = dict(payload.get("desired") or self.execution.desired)
            self.execution.active_profile = dict(target)
            self.execution.actual_profile = dict(target)
            return {
                "request_status": "success",
                "message": "Manual settings transferred and autonomous regulation active",
                "physical_transmission": False,
            }
        if action == "release-manual-ownership":
            if self.execution.state != "manual_ownership" or \
                    self.execution.restoration_required:
                raise AssertionError("release-manual-ownership called in invalid synthetic state")
            self.execution.state = "monitoring"
            return {
                "request_status": "success",
                "message": "Idle manual ownership released to clean Local monitoring; no inverter write was performed",
                "physical_transmission": False,
            }
        if action == "preview-profile":
            active = dict(self.execution.active_profile)
            target = dict(payload.get("profile") or {})
            expected = payload.get("expected_active")
            if expected is not None and dict(expected) != active:
                return {
                    "contract": "ems_controller_profile_preview_v1",
                    "request_status": "failure",
                    "ready": False,
                    "blockers": ["active_profile_changed"],
                    "blocker_reason": {"message": "Active profile changed"},
                    "active_profile": active,
                    "target_profile": target,
                    "changes": [],
                    "no_change": True,
                    "write_impact": {},
                    "restoration_preview": self.execution.restoration_preview(),
                    "preview_digest": None,
                    "physical_transmission": False,
                }
            changes = [
                {"field": key, "current": active.get(key),
                 "target": target.get(key)}
                for key in ("mode", "gdes_w", "blo_w", "bup_w",
                            "timeout_s", "timeout_action")
                if active.get(key) != target.get(key)
            ]
            writes = 1 if any(item["field"] in (
                "gdes_w", "blo_w", "bup_w") for item in changes) else 0
            return {
                "contract": "ems_controller_profile_preview_v1",
                "request_status": "success",
                "ready": True,
                "blockers": [],
                "blocker_reason": None,
                "active_profile": active,
                "target_profile": target,
                "changes": changes,
                "no_change": not changes,
                "write_impact": {
                    "physical_writes_required": writes,
                    "change_only": True,
                    "manual_takeover_required": False,
                    "operating_mode_change_required": False,
                    "intermediate_restore_required": False,
                    "continues_automatic_regulation": True,
                    "write_management": self.execution.write_management(),
                },
                "restoration_preview": self.execution.restoration_preview(),
                "preview_digest": self._preview_digest(active, target),
                "physical_transmission": False,
                "no_automatic_retry": True,
                "message": "Profile change is ready for explicit confirmation",
            }
        if action == "apply-profile":
            active = dict(self.execution.active_profile)
            target = dict(payload.get("profile") or {})
            if payload.get("confirm") is not True:
                return {
                    "request_status": "failure",
                    "error_category": "profile_confirmation_required",
                    "message": "Explicit confirmation is required",
                    "blockers": ["profile_confirmation_required"],
                    "physical_transmission": False,
                }
            expected = payload.get("expected_active")
            if expected is not None and dict(expected) != active:
                return {
                    "request_status": "failure",
                    "error_category": "active_profile_changed",
                    "message": "The active profile changed since review",
                    "blockers": ["active_profile_changed"],
                    "physical_transmission": False,
                }
            expected_digest = self._preview_digest(active, target)
            if payload.get("preview_digest") != expected_digest:
                return {
                    "request_status": "failure",
                    "error_category": "profile_review_stale",
                    "message": "Profile review is missing or outdated",
                    "blockers": ["profile_review_stale"],
                    "physical_transmission": False,
                }
            changed = active != target
            self.execution.active_profile = dict(target)
            self.execution.desired = dict(target)
            return {
                "contract": "ems_controller_profile_apply_v1",
                "request_status": "success",
                "changed": changed,
                "no_change": not changed,
                "message": "Active profile already matches; no write sent"
                if not changed else
                "Automatic profile applied in place; change-only write verified",
                "active_profile": dict(target),
                "previous_active_profile": active,
                "performed_writes": 1 if changed else 0,
                "write_count_boot": 8 if changed else 7,
                "physical_transmission": False,
                "profile_name": payload.get("profile_name"),
            }
        raise AssertionError(f"unexpected action {action}")

    def profiles_payload(self):
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "error": None,
            "profiles": [dict(item) for item in self.profiles],
            "saving_never_activates": True,
            "physical_write_capability": False,
            "physical_transmission": False,
        }

    def save_profile(self, payload):
        self.profile_calls.append(("save_profile", dict(payload)))
        name = str(payload.get("name") or "").strip()
        label = str(payload.get("label") or name).strip() or name
        desired = {
            key: int(payload["desired"][key])
            for key in ("mode", "gdes_w", "blo_w", "bup_w",
                        "timeout_s", "timeout_action")
        }
        existing = next((item for item in self.profiles
                         if item["name"] == name), None)
        if existing is not None and not payload.get("overwrite"):
            raise ValueError("operating profile already exists: " + name)
        profile = {
            "name": name,
            "label": label,
            "desired": desired,
            "digest": self._profile_digest(name, desired),
            "profile": "fixed_passive",
            "activation_performed": False,
        }
        self.profiles = [item for item in self.profiles
                         if item["name"] != name] + [profile]
        self.profiles.sort(key=lambda item: item["name"])
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "saved": True,
            "profile": profile,
            "profiles": [dict(item) for item in self.profiles],
            "activation_performed": False,
            "physical_write_capability": False,
            "physical_transmission": False,
        }

    def delete_profile(self, name):
        self.profile_calls.append(("delete_profile", name))
        before = len(self.profiles)
        self.profiles = [item for item in self.profiles
                         if item["name"] != name]
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "deleted": len(self.profiles) != before,
            "profiles": [dict(item) for item in self.profiles],
            "activation_performed": False,
            "physical_write_capability": False,
            "physical_transmission": False,
        }

    def control_payload(self):
        status = self.status_payload(events_limit=50)
        controller = status["controller"]
        execution = self.execution.execution_payload()
        desired = dict(self.execution.desired)
        configuration = {
            "contract": "ems_controller_configuration_v1",
            "device_id": "inverter_home",
            "profile": "fixed_passive",
            "desired": desired,
            "editable_fields": ["gdes_w", "blo_w", "bup_w"],
            "editable_bounds": {
                "gdes_w": {"min": -500, "max": 400, "unit": "W"},
                "blo_w": {"min": -200, "max": 400, "unit": "W"},
                "bup_w": {"min": 0, "max": 400, "unit": "W"},
            },
            "fixed_fields": {"mode": 3, "timeout_s": 0, "timeout_action": 0},
            "constraints": ["blo_w <= bup_w", "integers only"],
            "storage": {"source": "test"},
            "previous_profile": None,
            "rollback_available": False,
        }
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "error": None,
            "control": {
                "contract": "ari_sofar_unified_control_v1",
                "device_id": "inverter_home",
                "service": "ems-controller",
                "service_version": "test",
                "status_publication": status["status_publication"],
                "overall_status": controller["overall_status"],
                "execution": execution,
                "configuration": configuration,
                "profiles": [dict(item) for item in self.profiles],
                "restoration_preview": self.execution.restoration_preview(),
                "evidence": controller.get("evidence") or {
                    "battery": {}, "protection": {}, "operating_state": None,
                    "faults": []},
                "communication": {"state": "online",
                                  "consecutive_failures": 0},
                "physical_write_capability": True,
                "physical_transmission": False,
            },
            "physical_write_capability": True,
            "physical_transmission": False,
        }

    def _differences(self):
        fields = (
            "mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
            "timeout_action",
        )
        actual = (self.execution.active_profile or
                  self.execution.actual_profile or {})
        return [
            {"field": key, "actual": actual.get(key),
             "desired": self.execution.desired.get(key)}
            for key in fields
            if actual.get(key) != self.execution.desired.get(key)
        ]

    def status_payload(self, *, events_limit=50):
        execution = self.execution.execution_payload()
        differences = self._differences()
        configuration_status = "differs" if differences else "matches"
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "enabled": True,
            "online": True,
            "service_status": "online",
            "status_publication": {
                "fresh": True, "evaluated_at": "2026-12-27T19:50:00+00:00",
                "age_s": 0.2, "max_age_s": 15.0, "stale": False,
            },
            "error": None,
            "events": [],
            "controller": {
                "overall_status": configuration_status,
                "status_publication": {
                    "fresh": True,
                    "evaluated_at": "2026-12-27T19:50:00+00:00",
                    "age_s": 0.2, "max_age_s": 15.0, "stale": False,
                },
                "configuration": {
                    "actual": dict(
                        self.execution.active_profile or
                        self.execution.actual_profile or {}),
                    "desired": dict(self.execution.desired),
                    "differences": differences,
                    "status": configuration_status,
                },
                "execution": execution,
                "acquisition": {
                    "source": "snapshot",
                    "snapshot": {
                        "ownership": {
                            "lease": {
                                "mode": "autonomous_control",
                                "owner_id": "ems-autonomous:inverter_home:27",
                            },
                            "local_acquisition_paused_for_manual": False,
                        },
                        "sequence": 1,
                    },
                },
                "evidence": {"battery": {}, "protection": {}},
                "blockers": [],
            },
        }

    def configuration_payload(self):
        differences = self._differences()
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "error": None,
            "configuration": {
                "desired": dict(self.execution.desired),
                "actual": dict(
                    self.execution.active_profile or
                    self.execution.actual_profile or {}),
                "differences": differences,
                "comparison_status": "differs" if differences else "matches",
                "editable_bounds": {
                    "gdes_w": {"min": -500, "max": 400, "unit": "W"},
                    "blo_w": {"min": -200, "max": 400, "unit": "W"},
                    "bup_w": {"min": 0, "max": 400, "unit": "W"},
                },
                "storage": {"source": "test"},
            },
        }

    def update_configuration(self, payload):
        self.execution.desired = dict(payload)
        configuration = self.configuration_payload()["configuration"]
        configuration["readback"] = {
            "verified": True,
            "read_back_at": "2026-12-27T19:50:00+00:00",
        }
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "updated": True,
            "configuration": configuration,
            "readback": configuration["readback"],
            "shadow_reference_only": True,
            "physical_write_capability": False,
        }


def test_inverter_control_accepts_typed_negative_passive_values(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page, max_commands="4", duration="20")
                _select_mode(page, "3")
                number = page.locator("#control-gdes-number")
                number.wait_for(state="visible", timeout=10000)
                assert number.is_enabled()
                number.click()
                number.press("Control+A")
                number.press_sequentially("-50", delay=40)
                page.wait_for_function(
                    "() => document.getElementById('control-gdes-number')"
                    "?.value === '-50'", timeout=5000)
                assert number.input_value() == "-50"
                assert "-50" in page.locator(
                    "#control-gdes-proposed").inner_text()
                assert "Grid power target" in page.locator(
                    "#control-pending-summary").inner_text()
                assert "-50 W" in page.locator(
                    "#control-pending-summary").inner_text()
                assert page.locator("#control-apply-changes").is_enabled()
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_inverter_control_explicit_ems_takeover_and_return_workflow(
        tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    fake_proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = fake_proxy
    from ari_sofar.control import interactive
    from ari_sofar.control.shared_frame import manual_guard as real_manual_guard

    def shared_guard(runtime, device):
        # Exercise the production shared-snapshot guard logic against the
        # loopback fake execution double without changing the physical
        # fixture transport used by the manual authorization path.
        return real_manual_guard(
            NS(ems_controller_proxy=runtime.ems_controller_proxy),
            NS(id=device.id, transport="shared_snapshot"))

    monkeypatch.setattr(interactive, "manual_guard", shared_guard)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)
                assert "Automatic EMS regulation" in page.locator(
                    "#unified-ownership").inner_text()
                takeover = page.locator("#ems-manual-control-open")
                assert takeover.is_visible() and takeover.is_enabled()
                assert takeover.inner_text().strip().startswith("Manual control")
                assert page.locator("#control-ems-return").count() == 0
                if not page.locator("#control-authorize-open").is_visible():
                    _open_control_details(page)
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                page.locator("#control-authorize-ack").check()
                assert page.locator("#control-authorize-start").is_disabled()
                page.locator("#control-authorize-ack").uncheck()
                page.locator("#control-auth-close").click()

                page.once("dialog", lambda dialog: dialog.accept())
                takeover.click()
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'manual'", timeout=15000)
                assert fake_proxy.execution.state == "manual_ownership"
                assert fake_proxy.execution.calls[0][0] == "manual-control"
                assert takeover.is_visible()
                assert takeover.get_attribute("aria-checked") == "true"
                return_button = page.locator("#control-ems-return")
                assert return_button.is_visible() and return_button.is_enabled()

                _authorize_ui(page, max_commands="4", duration="20")
                page.wait_for_function(
                    "() => document.getElementById('control-operator-bar')"
                    "?.dataset.operatorState === 'active_available'",
                    timeout=15000)
                assert return_button.is_visible()
                assert return_button.is_disabled()
                assert "Restore & finish" in return_button.get_attribute("title")

                ended = service["manager"].end_session(
                    service["home"].id, {"revoke_authorization": True})
                assert ended["request_status"] == "success", ended
                page.wait_for_function(
                    "() => document.getElementById('control-session-state')"
                    "?.textContent?.includes('Inactive')", timeout=15000)
                page.wait_for_function(
                    "() => document.getElementById('control-ems-return')"
                    "?.disabled === false", timeout=10000)
                page.locator("#control-ems-return").click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                page.locator("#control-confirm-action").click()
                confirm.wait_for(state="hidden", timeout=5000)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)
                assert fake_proxy.execution.state == "active_regulation"
                assert fake_proxy.execution.calls[-1][0] == "start"
                assert page.locator("#ems-manual-control-open").is_visible()
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


class _LegacyEmsProxy(_FakeEmsProxy):
    """Simulate the previous controller without the new confirmation contract."""

    def control_payload(self):
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": False,
            "error": {"category": "controller_unavailable",
                      "message": "legacy controller does not expose unified control"},
            "control": None,
            "physical_write_capability": False,
        }

    def status_payload(self, *, events_limit=50):
        payload = super().status_payload(events_limit=events_limit)
        execution = payload["controller"]["execution"]
        for key in ("active_profile", "pending_reference_change",
                    "pending_reference_change_fields"):
            execution.pop(key, None)
        execution["actions"].pop("activate-reference", None)
        return payload


def test_ems_panel_with_legacy_controller_hides_new_activation_contract(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    legacy_proxy = _LegacyEmsProxy()
    service["runtime"].ems_controller_proxy = legacy_proxy
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 960, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                page.goto(service["url"])
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                page.locator("#control-open").click()
                page.locator("#inverter-control-panel").wait_for(
                    state="visible", timeout=10000)
                page.locator("#ems-controller-actions").wait_for(
                    state="visible", timeout=10000)
                assert page.locator("#ems-manual-control-open").is_visible()
                assert page.locator("#ems-activate-reference").count() == 0
                assert page.locator("#ems-reference-status").count() == 0
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_ems_panel_save_pending_reference_and_explicit_activation(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    fake_proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = fake_proxy
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 960, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                page.goto(service["url"])
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                page.locator("#control-open").click()
                page.locator("#inverter-control-panel").wait_for(
                    state="visible", timeout=10000)
                page.locator("#control-details-diagnostics > summary").click()
                page.locator("#ems-execution-budget").wait_for(
                    state="visible", timeout=10000)
                budget_text = page.locator("#ems-execution-budget").inner_text()
                assert "7/8" in budget_text
                assert "headroom 0" in budget_text
                assert "restore reserve 1" in budget_text
                assert "restoration obligation required" in budget_text
                assert "auth valid" in budget_text
                assert page.locator("#ems-activate-reference").count() == 0

                page.locator("#unified-profile-edit-toggle").click()
                page.wait_for_timeout(150)
                editor = page.locator(
                    "details[data-section='editor']")
                editor.wait_for(state="visible", timeout=5000)
                editor.locator("summary").click()
                page.locator("#ems-config-form input[name='blo_w']").fill("150")
                page.locator("#ems-config-form input[name='bup_w']").fill("350")
                page.locator(
                    "#ems-config-form button[type='submit']").click()
                page.wait_for_function(
                    "() => /Stored reference saved and verified/.test("
                    "document.getElementById('control-body')"
                    "?.textContent || '')", timeout=15000)
                pending = page.locator("#ems-reference-status")
                pending.wait_for(state="visible", timeout=10000)
                assert "Pending reference change" in pending.inner_text()
                activate = page.locator("#ems-activate-reference")
                activate.wait_for(state="visible", timeout=10000)
                assert activate.is_enabled()
                assert fake_proxy.execution.active_profile[
                    "blo_w"] == 100
                assert fake_proxy.execution.desired["blo_w"] == 150

                activate.click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                assert "Activate the stored EMS reference?" in confirm.inner_text()
                page.locator("#control-confirm-action").click()
                confirm.wait_for(state="hidden", timeout=5000)
                page.wait_for_function(
                    "() => document.getElementById('control-body')"
                    "?.textContent?.includes('Active applied reference matches "
                    "the stored desired reference')", timeout=15000)
                assert fake_proxy.execution.calls[-1][0] == (
                    "activate-reference")
                assert fake_proxy.execution.calls[-1][1][
                    "expected_desired"]["blo_w"] == 150
                assert fake_proxy.execution.active_profile[
                    "blo_w"] == 150
                assert page.locator("#ems-activate-reference").count() == 0
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
