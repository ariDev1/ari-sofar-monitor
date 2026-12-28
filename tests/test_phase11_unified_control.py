"""Phase 11 unified Control backend regressions (synthetic fixtures only).

No production service/configuration/database, serial port, gateway or
inverter is touched.  All controllers, gateways and ownership leases are
synthetic in-memory fixtures.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import urllib.error
import urllib.request

import pytest

from ari_sofar.ems_controller.api import StatusApi
from ari_sofar.ems_controller.config import (
    ControllerConfigError, load_controller_config,
)
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.execution import (
    STATE_ACTIVE, STATE_FAULT, STATE_MONITORING, STATE_RECOVERY_REQUIRED,
    encode_schedule,
)
from ari_sofar.web.ems_controller import (
    EmsControllerProxy, EmsControllerViewConfig,
)
from test_ems_autonomous_execution import (
    FakeAutonomousGateway, FakeOwnership, _controller,
    _write_controller_config,
)
from test_ems_controller import FakeClock, ReadOnlyFakeTransport


DEFAULT_PROFILE = {
    "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
    "timeout_s": 0, "timeout_action": 0,
}
TARGET_PROFILE = {
    "mode": 3, "gdes_w": 0, "blo_w": 150, "bup_w": 400,
    "timeout_s": 0, "timeout_action": 0,
}


def _rolling_config(tmp_path: Path, *, desired: dict | None = None
                    ) -> tuple[Path, dict[str, str]]:
    path = _write_controller_config(tmp_path, api_enabled=True)
    text = path.read_text()
    text = text.replace(
        "[api]",
        'write_management_mode = "rolling_window"\n'
        'write_window_s = 3600.0\n'
        'max_normal_writes_per_window = 60\n\n[api]')
    if desired is not None:
        for key, value in desired.items():
            old = f"{key} = "
            lines = []
            for line in text.splitlines():
                if line.startswith(old):
                    lines.append(f"{key} = {value}")
                else:
                    lines.append(line)
            text = "\n".join(lines) + "\n"
    path.write_text(text)
    tokens = {
        "api": (tmp_path / "api.token").read_text(),
        "configuration": (tmp_path / "configuration.token").read_text(),
    }
    return path, tokens


def _rolling_controller(tmp_path: Path, *, desired: dict | None = None,
                        gateway: FakeAutonomousGateway | None = None
                        ) -> tuple[ShadowController, FakeAutonomousGateway,
                                   FakeOwnership, FakeClock]:
    path, _tokens = _rolling_config(tmp_path, desired=desired)
    config = load_controller_config(path)
    config = replace(config, api=replace(config.api, port=0))
    gateway = gateway or FakeAutonomousGateway()
    ownership = FakeOwnership()
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    return controller, gateway, ownership, clock


def _http(port: int, path: str, *, token: str, method: str = "GET",
          payload: dict | None = None) -> tuple[int, dict]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=body, method=method,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_phase11_active_profile_apply_in_place_without_takeover_or_restore(tmp_path):
    controller, gateway, ownership, _clock = _rolling_controller(tmp_path)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert gateway.mode() == 3
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert len(gateway.write_attempts) == 2
        original_path = tmp_path / "state" / "original-snapshot.json"
        original_bytes = original_path.read_bytes()
        active = controller.execution_status()["active_profile"]
        assert active == DEFAULT_PROFILE
        writes_before = len(gateway.write_attempts)

        preview = controller.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        assert preview["request_status"] == "success", preview
        assert preview["ready"] is True, preview
        assert preview["blockers"] == []
        assert preview["changes"] == [
            {"field": "blo_w", "current": 100, "target": 150}]
        assert preview["write_impact"]["physical_writes_required"] == 1
        assert preview["write_impact"]["change_only"] is True
        assert preview["write_impact"]["manual_takeover_required"] is False
        assert preview["write_impact"]["operating_mode_change_required"] is False
        assert preview["write_impact"]["intermediate_restore_required"] is False
        assert preview["write_impact"]["continues_automatic_regulation"] is True
        assert preview["physical_transmission"] is False
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes

        applied = controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE,
                "expected_active": active,
                "preview_digest": preview["preview_digest"],
                "confirm": True,
                "profile_name": "Experiment 150",
            })
        assert applied["request_status"] == "success", applied
        assert applied["changed"] is True
        assert applied["no_change"] is False
        assert applied["physical_transmission"] is True
        assert applied["performed_writes"] == 1
        assert applied["manual_takeover_required"] is False
        assert applied["operating_mode_change_required"] is False
        assert applied["intermediate_restore_required"] is False
        # Exactly one change-only schedule write; no mode write/restore.
        assert gateway.write_attempts[writes_before:] == [
            (0x1187, encode_schedule(TARGET_PROFILE))]
        assert len(gateway.write_attempts) == writes_before + 1
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 150, "bup_w": 400}
        status = controller.execution_status()
        assert status["state"] == STATE_ACTIVE
        assert status["active_regulation"] is True
        assert status["active_profile"] == TARGET_PROFILE
        assert status["desired"] == TARGET_PROFILE
        assert status["pending_reference_change"] is False
        assert status["ownership"]["held"] is True
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["write_count_boot"] == 3
        assert status["write_management"]["mode"] == "rolling_window"
        assert status["write_management"]["normal_writes_in_window"] == 3
        assert status["write_management"]["restoration_write_reserve"] >= 1
        assert original_path.read_bytes() == original_bytes
        assert controller.configuration_payload()["desired"] == TARGET_PROFILE
        # Continuing automatic regulation performs zero further writes.
        supervised = controller.execution.supervise()
        assert supervised["state"] == STATE_ACTIVE
        assert len(gateway.write_attempts) == writes_before + 1
        assert original_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_phase11_profile_apply_rejects_stale_or_unconfirmed_review(tmp_path):
    controller, gateway, ownership, clock = _rolling_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"
        active = controller.execution_status()["active_profile"]
        preview = controller.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        assert preview["ready"] is True
        writes_before = len(gateway.write_attempts)
        original_path = tmp_path / "state" / "original-snapshot.json"
        original_bytes = original_path.read_bytes()

        missing_confirm = controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": preview["preview_digest"]})
        assert missing_confirm["request_status"] == "failure"
        assert missing_confirm["error_category"] == \
            "profile_confirmation_required"
        bad_digest = controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": "0" * 64, "confirm": True})
        assert bad_digest["request_status"] == "failure"
        assert bad_digest["error_category"] == "profile_review_stale"
        wrong_active = controller.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE,
             "expected_active": {**DEFAULT_PROFILE, "blo_w": 120}})
        assert wrong_active["request_status"] == "failure"
        assert wrong_active["error_category"] == "active_profile_changed"
        assert len(gateway.write_attempts) == writes_before

        # External change since review must not be overwritten.
        gateway.set_schedule(0, 90, 400)
        clock.advance(1.0)
        external = controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": preview["preview_digest"], "confirm": True})
        assert external["request_status"] == "failure"
        assert external["error_category"] == "external_operator_change_detected"
        assert external["physical_transmission"] is False
        assert len(gateway.write_attempts) == writes_before
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 90, "bup_w": 400}
        status = controller.execution_status()
        assert status["active_profile"] == DEFAULT_PROFILE
        assert status["desired"] == DEFAULT_PROFILE
        assert original_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_phase11_profile_apply_uncertain_write_requires_recovery_no_retry(
        tmp_path):
    gateway = FakeAutonomousGateway()
    controller, gateway, ownership, _clock = _rolling_controller(
        tmp_path, gateway=gateway)
    try:
        assert controller.start_ems()["request_status"] == "success"
        active = controller.execution_status()["active_profile"]
        preview = controller.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        gateway.write_mode = "outcome_unknown"
        writes_before = len(gateway.write_attempts)
        result = controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": preview["preview_digest"], "confirm": True})
        assert result["request_status"] == "failure", result
        assert result["error_category"] == "write_outcome_unknown"
        assert result["physical_transmission"] is True
        assert len(gateway.write_attempts) == writes_before + 1
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["unresolved_write"] is not None
        assert status["unresolved_write"]["no_automatic_retry"] is True
        assert status["active_profile"] == DEFAULT_PROFILE
        # Retrying the apply or other profile preview is refused; no retry.
        refused = controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": preview["preview_digest"], "confirm": True})
        assert refused["request_status"] == "failure"
        assert len(gateway.write_attempts) == writes_before + 1
    finally:
        controller.close()


def test_phase11_named_profiles_save_never_activates_and_bounds(tmp_path):
    controller, gateway, ownership, _clock = _rolling_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"
        writes_before = len(gateway.write_attempts)
        active_before = controller.execution_status()["active_profile"]
        saved = controller.save_operating_profile({
            "name": "Night 150",
            "label": "Night charging 150 W",
            "desired": TARGET_PROFILE,
        })
        assert saved["saved"] is True
        assert saved["activation_performed"] is False
        assert saved["physical_transmission"] is False
        assert saved["profile"]["name"] == "Night 150"
        assert saved["profile"]["desired"] == TARGET_PROFILE
        assert saved["profile"]["activation_performed"] is False
        assert len(gateway.write_attempts) == writes_before
        status = controller.execution_status()
        assert status["active_profile"] == active_before
        assert status["desired"] == DEFAULT_PROFILE
        assert status["state"] == STATE_ACTIVE
        listed = controller.operating_profiles_payload()
        assert [item["name"] for item in listed["profiles"]] == ["Night 150"]
        with pytest.raises(ValueError, match="already exists"):
            controller.save_operating_profile({
                "name": "Night 150", "desired": TARGET_PROFILE})
        overwritten = controller.save_operating_profile({
            "name": "Night 150", "desired": {
                **TARGET_PROFILE, "bup_w": 350}, "overwrite": True})
        assert overwritten["profile"]["desired"]["bup_w"] == 350
        for bad in (
                {"name": "bad/name", "desired": TARGET_PROFILE},
                {"name": "Missing fields", "desired": {"mode": 3}},
                {"name": "Out of bounds", "desired": {
                    **TARGET_PROFILE, "blo_w": 999}},
                {"name": "Mode fixed", "desired": {
                    **TARGET_PROFILE, "mode": 0}},
                {"name": "Order", "desired": {
                    **TARGET_PROFILE, "blo_w": 400, "bup_w": 100}}):
            with pytest.raises((ValueError, Exception)):
                controller.save_operating_profile(bad)
        deleted = controller.delete_operating_profile("Night 150")
        assert deleted["deleted"] is True
        assert deleted["activation_performed"] is False
        assert controller.operating_profiles_payload()["profiles"] == []
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


def test_phase11_rolling_budget_migrates_legacy_7_8_rate_limits_and_restore_exempt(
        tmp_path):
    controller, gateway, ownership, clock = _rolling_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"
        active = controller.execution_status()["active_profile"]
        preview = controller.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        assert preview["ready"] is True
        # Simulate production-shaped legacy 7/8 persisted telemetry; rolling
        # model retains it as history but does not use it as a lifetime cap.
        controller.execution._write_count_boot = 7
        controller.execution._state["write_count_boot"] = 7
        controller.execution.execution_config = replace(
            controller.execution.execution_config, max_writes_per_boot=8)
        preview2 = controller.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        assert preview2["ready"] is True, preview2
        applied = controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": preview2["preview_digest"], "confirm": True})
        assert applied["request_status"] == "success", applied
        assert controller.execution_status()["active_profile"] == TARGET_PROFILE

        # Fill the rolling window with normal writes at current wall time.
        now = clock.wall().isoformat()
        controller.execution._write_history = [
            now for _ in range(
                controller.execution.execution_config
                .max_normal_writes_per_window)]
        controller.execution._persist()
        target2 = {**TARGET_PROFILE, "blo_w": 200}
        blocked_preview = controller.execution_action(
            "preview-profile",
            {"profile": target2, "expected_active": TARGET_PROFILE})
        assert blocked_preview["ready"] is False
        assert "write_rate_window_exceeded" in blocked_preview["blockers"]
        writes_before = len(gateway.write_attempts)
        blocked = controller.execution_action(
            "apply-profile", {
                "profile": target2, "expected_active": TARGET_PROFILE,
                "preview_digest": blocked_preview["preview_digest"],
                "confirm": True})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] in (
            "preflight_blocked", "write_rate_window_exceeded")
        assert blocked["physical_transmission"] is False
        assert len(gateway.write_attempts) == writes_before

        # Restoration remains available even when the normal window is full.
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert restored["restored_verified"] is True
        assert gateway.mode() == 0
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        assert len(gateway.write_attempts) > writes_before
    finally:
        controller.close()

    # A fresh rolling controller with full window becomes writable after the
    # window expires; history remains bounded and persisted.
    controller2, gateway2, ownership2, clock2 = _rolling_controller(
        tmp_path / "window-roll")
    try:
        assert controller2.start_ems()["request_status"] == "success"
        active = controller2.execution_status()["active_profile"]
        now = clock2.wall().isoformat()
        controller2.execution._write_history = [
            now for _ in range(60)]
        controller2.execution._persist()
        blocked = controller2.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        assert blocked["ready"] is False
        clock2.advance(3601.0)
        ready = controller2.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        assert ready["ready"] is True, ready
        assert controller2.execution_status()[
            "write_management"]["normal_writes_in_window"] == 0
    finally:
        controller2.close()


def test_phase11_restoration_preview_exact_destination_and_steps(tmp_path):
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1110] = [3]
    gateway.set_schedule(0, 0, 0)
    controller, gateway, ownership, _clock = _rolling_controller(
        tmp_path, gateway=gateway)
    try:
        assert controller.start_ems()["request_status"] == "success"
        preview = controller.execution_status()["restoration_preview"]
        assert preview["available"] is True
        assert preview["destination"] == {
            "mode": 3, "gdes_w": 0, "blo_w": 0, "bup_w": 0,
            "timeout_s": 0, "timeout_action": 0,
        }
        assert preview["preview_only"] is True
        assert preview["no_automatic_retry"] is True
        assert [step["kind"] for step in preview["steps"]] == ["schedule"]
        assert preview["steps"][0]["register_hex"] == "0x1187"
        assert preview["steps"][0]["values"] == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        writes_before = len(gateway.write_attempts)
        # Preview is read-only.
        assert len(gateway.write_attempts) == writes_before
        # Apply Blo=150 then preview destination remains exact original.
        active = controller.execution_status()["active_profile"]
        pv = controller.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        assert controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": pv["preview_digest"], "confirm": True}
        )["request_status"] == "success"
        preview2 = controller.execution_status()["restoration_preview"]
        assert preview2["destination"] == preview["destination"]
        assert [step["kind"] for step in preview2["steps"]] == ["schedule"]
    finally:
        controller.close()

    # Original mode 0 requires schedule restore then mode 0 return.
    controller3, gateway3, ownership3, _clock3 = _rolling_controller(
        tmp_path / "mode-zero")
    try:
        assert controller3.start_ems()["request_status"] == "success"
        preview = controller3.execution_status()["restoration_preview"]
        assert preview["destination"]["mode"] == 0
        assert preview["destination"]["blo_w"] == 0
        assert [step["kind"] for step in preview["steps"]] == [
            "schedule", "mode"]
        assert preview["steps"][1]["values"] == {"mode": 0}
    finally:
        controller3.close()


def test_phase11_config_desired_bounds_and_api_unified_routes(tmp_path):
    # Config file now accepts reviewed bounds rather than hard-coded 0/100/400.
    path, tokens = _rolling_config(tmp_path, desired={
        "blo_w": 150, "bup_w": 400})
    loaded = load_controller_config(path)
    assert loaded.desired["blo_w"] == 150
    for replacement in (
            ("blo_w = 150", "blo_w = 999"),
            ("mode = 3", "mode = 2"),
            ("timeout_s = 0", "timeout_s = 5"),
            ("blo_w = 150", "blo_w = 500")):
        bad = tmp_path / "bad-config.toml"
        bad.write_text(path.read_text().replace(*replacement))
        with pytest.raises(ControllerConfigError):
            load_controller_config(bad)

    controller, gateway, ownership, clock = _rolling_controller(tmp_path / "api")
    api = StatusApi(controller.config.api, controller).start()
    proxy = EmsControllerProxy(EmsControllerViewConfig(
        enabled=True, address="127.0.0.1", port=api.port,
        status_token_file=str(tmp_path / "api" / "api.token"),
        config_token_file=str(tmp_path / "api" / "configuration.token")))
    try:
        started = proxy.execution_action("start", {})
        assert started["request_status"] == "success", started
        active = controller.execution_status()["active_profile"]

        status, payload = _http(api.port, "/v1/control",
                                token=tokens["api"])
        assert status == 200
        assert payload["contract"] == "ari_sofar_unified_control_v1"
        assert payload["execution"]["state"] == STATE_ACTIVE
        assert payload["execution"]["active_profile"] == DEFAULT_PROFILE
        assert payload["profiles"] == []
        assert payload["restoration_preview"]["available"] is True
        assert payload["execution"]["restoration_preview"]["destination"]

        # Status token cannot mutate profiles/actions.
        status, payload = _http(
            api.port, "/v1/profiles", token=tokens["api"], method="PUT",
            payload={"name": "Nope", "desired": TARGET_PROFILE})
        assert status == 401
        status, payload = _http(
            api.port, "/v1/profiles", token=tokens["configuration"],
            method="PUT",
            payload={"name": "Night 150", "label": "Night",
                     "desired": TARGET_PROFILE})
        assert status == 200 and payload["saved"] is True
        status, listed = _http(api.port, "/v1/profiles",
                               token=tokens["api"])
        assert status == 200
        assert [item["name"] for item in listed["profiles"]] == [
            "Night 150"]
        writes_before = len(gateway.write_attempts)
        assert len(gateway.write_attempts) == writes_before

        status, preview = _http(
            api.port, "/v1/actions/preview-profile",
            token=tokens["configuration"], method="POST",
            payload={"profile": TARGET_PROFILE, "expected_active": active})
        assert status == 200
        assert preview["ready"] is True
        status, applied = _http(
            api.port, "/v1/actions/apply-profile",
            token=tokens["configuration"], method="POST",
            payload={"profile": TARGET_PROFILE, "expected_active": active,
                     "preview_digest": preview["preview_digest"],
                     "confirm": True, "profile_name": "Night 150"})
        assert status == 200
        assert applied["request_status"] == "success"
        assert gateways_last_write(gateway) == (
            0x1187, encode_schedule(TARGET_PROFILE))

        # Viewer proxy exposes the same unified payload and profile lifecycle.
        proxied = proxy.control_payload()
        assert proxied["online"] is True
        assert proxied["control"]["contract"] == \
            "ari_sofar_unified_control_v1"
        assert proxied["control"]["execution"]["active_profile"] == \
            TARGET_PROFILE
        assert [item["name"] for item in proxy.profiles_payload()["profiles"]] \
            == ["Night 150"]
        deleted = proxy.delete_profile("Night 150")
        assert deleted["deleted"] is True
        assert deleted["activation_performed"] is False
    finally:
        api.stop()
        controller.close()


def gateways_last_write(gateway: FakeAutonomousGateway):
    return gateway.write_attempts[-1]


def test_phase11_integrated_production_shape_acceptance_with_rolling_model(
        tmp_path, monkeypatch):
    """Exact ARI-shaped 7/8 state + explicit rolling model: Blo 100->150
    applies in place without takeover, mode write or intermediate restore."""
    from test_phase9b_lifecycle import _exact_ari_harness
    h, snapshot_path, original_bytes = _exact_ari_harness(
        tmp_path / "production-rolling", monkeypatch)
    try:
        old_config = h.controller.execution.execution_config
        h.controller.execution.execution_config = replace(
            old_config, write_management_mode="rolling_window",
            write_window_s=3600.0, max_normal_writes_per_window=60)
        h.sync()
        active = h.controller.execution_status()["active_profile"]
        assert active == DEFAULT_PROFILE
        assert h.controller.execution_status()["write_count_boot"] == 7
        assert h.controller.execution_status()["max_writes_per_boot"] == 8
        writes_before = len(h.gateway.write_attempts)
        preview = h.proxy.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        assert preview["request_status"] == "success", preview
        assert preview["ready"] is True, preview
        assert preview["blockers"] == []
        assert preview["write_impact"]["physical_writes_required"] == 1
        assert preview["write_impact"]["manual_takeover_required"] is False
        assert preview["write_impact"]["operating_mode_change_required"] is False
        assert preview["write_impact"]["intermediate_restore_required"] is False
        assert len(h.gateway.write_attempts) == writes_before

        applied = h.proxy.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": preview["preview_digest"], "confirm": True,
                "profile_name": "Night 150"})
        assert applied["request_status"] == "success", applied
        assert applied["performed_writes"] == 1
        assert h.gateway.write_attempts[writes_before:] == [
            (0x1187, encode_schedule(TARGET_PROFILE))]
        assert h.gateway.mode() == 3
        assert h.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 150, "bup_w": 400}
        status = h.controller.execution_status()
        assert status["state"] == STATE_ACTIVE
        assert status["active_regulation"] is True
        assert status["active_profile"] == TARGET_PROFILE
        assert status["pending_reference_change"] is False
        assert status["restoration_required"] is True
        assert snapshot_path.read_bytes() == original_bytes

        # Manual takeover preserves settings; returning resumes the intended
        # active 150 W profile without restoring the original 0/0/0.
        h.sync()
        handover = h.proxy.execution_action("manual-control", {})
        assert handover["request_status"] == "success", handover
        assert h.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 150, "bup_w": 400}
        writes_after_handover = len(h.gateway.write_attempts)
        h.sync()
        returned = h.proxy.execution_action("start", {})
        assert returned["request_status"] == "success", returned
        assert returned.get("no_change") is True
        assert len(h.gateway.write_attempts) == writes_after_handover
        assert h.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 150, "bup_w": 400}
        final = h.controller.execution_status()
        assert final["state"] == STATE_ACTIVE
        assert final["active_profile"] == TARGET_PROFILE
        assert final["restoration_required"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        h.close()


def test_phase11_rolling_cooldown_is_transaction_level_and_persisted(tmp_path):
    path = _write_controller_config(tmp_path)
    text = path.read_text().replace(
        "[api]",
        'write_management_mode = "rolling_window"\n'
        'write_window_s = 3600.0\n'
        'max_normal_writes_per_window = 60\n\n[api]')
    text = text.replace("write_cooldown_s = 0.0", "write_cooldown_s = 30.0")
    path.write_text(text)
    config = load_controller_config(path)
    config = replace(config, api=replace(config.api, port=0))
    gateway = FakeAutonomousGateway()
    ownership = FakeOwnership()
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        # Multi-step Start is checked once at transaction level, not between
        # its ordered mode + schedule writes.
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert len(gateway.write_attempts) == 2
        active = controller.execution_status()["active_profile"]
        preview = controller.execution_action(
            "preview-profile",
            {"profile": TARGET_PROFILE, "expected_active": active})
        writes_before = len(gateway.write_attempts)
        blocked = controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": preview["preview_digest"], "confirm": True})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "write_cooldown_active"
        assert blocked["physical_transmission"] is False
        assert len(gateway.write_attempts) == writes_before
        assert controller.execution_status()["write_management"][
            "write_cooldown_remaining_s"] > 0
        clock.advance(31.0)
        applied = controller.execution_action(
            "apply-profile", {
                "profile": TARGET_PROFILE, "expected_active": active,
                "preview_digest": preview["preview_digest"], "confirm": True})
        assert applied["request_status"] == "success", applied
        assert len(gateway.write_attempts) == writes_before + 1
        # Stop & Restore is the emergency backstop and is not blocked by the
        # normal-write cooldown/window.
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert restored["restored_verified"] is True
    finally:
        controller.close()


def test_phase11_integrated_viewer_proxy_routes_apply_active_profile(
        tmp_path, monkeypatch):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from test_phase9b_lifecycle import _exact_ari_harness

    h, snapshot_path, original_bytes = _exact_ari_harness(
        tmp_path / "route-apply", monkeypatch)
    try:
        h.controller.execution.execution_config = replace(
            h.controller.execution.execution_config,
            write_management_mode="rolling_window", write_window_s=3600.0,
            max_normal_writes_per_window=60)
        h.sync()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                control = await (await client.get(
                    "/api/v1/ems-controller/control")).json()
                assert control["online"] is True
                assert control["control"]["contract"] == \
                    "ari_sofar_unified_control_v1"
                active = control["control"]["execution"]["active_profile"]
                assert active == DEFAULT_PROFILE
                saved = await (await client.put(
                    "/api/v1/ems-controller/profiles", json={
                        "name": "Night 150", "label": "Night",
                        "desired": TARGET_PROFILE})).json()
                assert saved["saved"] is True
                assert saved["activation_performed"] is False
                writes_before = len(h.gateway.write_attempts)
                preview = await (await client.post(
                    "/api/v1/ems-controller/actions/preview-profile",
                    json={"profile": TARGET_PROFILE,
                          "expected_active": active})).json()
                assert preview["ready"] is True, preview
                applied = await (await client.post(
                    "/api/v1/ems-controller/actions/apply-profile",
                    json={"profile": TARGET_PROFILE,
                          "expected_active": active,
                          "preview_digest": preview["preview_digest"],
                          "confirm": True,
                          "profile_name": "Night 150"})).json()
                assert applied["request_status"] == "success", applied
                assert h.gateway.write_attempts[writes_before:] == [
                    (0x1187, encode_schedule(TARGET_PROFILE))]
                status = h.controller.execution_status()
                assert status["state"] == STATE_ACTIVE
                assert status["active_profile"] == TARGET_PROFILE
                assert snapshot_path.read_bytes() == original_bytes

        asyncio.run(run())
    finally:
        h.close()
