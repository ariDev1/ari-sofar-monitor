"""Out-of-process recovery is exact-original, single-owner and opt-in."""
import json
from datetime import datetime, timezone

import pytest

from ari_sofar.command import recovery
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.command.unbalanced_support import load_physical_command_authorization
from ari_sofar.command.physical import build_physical_snapshot_from_readback


def _capture(tmp_path):
    payload = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-1", "audit_session_id": "audit-1",
        "device_id": "inverter_home", "snapshot_integrity_sha256": "a" * 64,
        "original_values": {"energy_storage_mode": 0, "gdes_w": 0,
                            "blo_w": 0, "bup_w": 0},
        "current_verified_values": {"energy_storage_mode": 3, "gdes_w": -22,
                                    "blo_w": 41, "bup_w": 209},
    }
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0],
                      0x1187: [0] * 6}})
    payload["physical_snapshot"] = snapshot
    payload["snapshot_integrity_sha256"] = snapshot["integrity_sha256"]
    payload["capture_sha256"] = recovery._digest(payload)
    path = tmp_path / "captured.json"
    recovery._atomic_new(path, payload)
    return recovery.load_capture(path)


def _authorization(tmp_path, capture):
    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    path = tmp_path / "restoration-authorization.json"
    with pytest.raises(recovery.RecoveryRefused):
        recovery.prepare_authorization(
            capture, template_path=template, authorization_path=path,
            operator="owner", operator_on_site=True,
            independent_shutdown_ready=False,
            explicit_write_authorization=True)
    assert not path.exists()
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True,
        explicit_write_authorization=True)
    assert auth.max_commands == 2 and auth.purpose == "restore_only"
    assert auth.recovery_original == capture["original_values"]
    assert path.stat().st_mode & 0o077 == 0
    raw = json.loads(path.read_text())
    raw["recovery_original"]["blo_w"] = 20
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="exact captured original"):
        load_physical_command_authorization(path)
    raw["recovery_original"]["blo_w"] = 0
    path.write_text(json.dumps(raw))
    path.chmod(0o600)
    return path


def test_standalone_restores_original_with_gateway_and_audit(tmp_path, monkeypatch):
    capture = _capture(tmp_path)
    auth_path = _authorization(tmp_path, capture)
    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner", started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    registers = {
        0x1187: [0xFFFF, 0xFFEA, 0, 41, 0, 209],
        0x1110: [3]}
    actions = []

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "GET":
            return {"requested": True, "actual": "online", "in_flight": 0}
        actions.append(body["action"])
        return {"requested": body["action"] == "resume"}

    class Client:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            assert len(registers[register_address]) == register_width
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            assert actions[-1] == "pause"
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words), "readback_match": True,
                    "request_id": "synthetic-request"}

    # Distinguish the monitor gate status read from the gateway readback.
    acquisition = {"requested": True, "actual": "online"}
    def api_with_gate(base, method, path, body=None):
        if path.endswith("/acquisition"):
            if method == "PUT":
                acquisition.update(requested=body["action"] == "resume",
                                   actual="online" if body["action"] == "resume" else "paused")
                actions.append(body["action"])
            return {**acquisition, "in_flight": 0}
        return api(base, method, path, body)

    monkeypatch.setattr(recovery, "_api", api_with_gate)
    monkeypatch.setattr(recovery, "PhysicalCommandClient", Client)
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1187, 0x1110]
    assert actions == ["pause", "resume", "pause", "resume"]
    assert registers == {0x1187: [0] * 6, 0x1110: [0]}
    assert not auth_path.exists()
    with pytest.raises(recovery.RecoveryRefused, match="grant is not bound"):
        recovery.recover(
            capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
            audit_path=audit, journal_path=tmp_path / "attempt.json",
            preflight_check=lambda *_: None)
    store = ControlAuditStore(audit)
    assert store.verify_physical_chain(capture["audit_session_id"])
    store.close()


def _class_b_capture(tmp_path):
    capture = dict(_capture(tmp_path))
    capture.pop("capture_sha256")
    capture["original_values"] = {
        **capture["original_values"],
        "peak_shaving_threshold_1_w": 0,
        "peak_shaving_threshold_2_w": 0}
    capture["current_verified_values"] = {
        **capture["current_verified_values"],
        "peak_shaving_threshold_1_w": 300,
        "peak_shaving_threshold_2_w": 400}
    capture["peak_shaving_thresholds_used"] = True
    capture["peak_shaving_persistent_configuration_accepted"] = True
    capture["peak_restoration_classification"] = (
        "B_persistent_threshold_change_accepted_mode_only_restore")
    capture["peak_shaving_decision_reference"] = "ARI-DEC-PEAK-20261222"
    capture["capture_sha256"] = recovery._digest(capture)
    path = tmp_path / "captured-class-b.json"
    recovery._atomic_new(path, capture)
    return recovery.load_capture(path)


def test_standalone_class_b_restoration_restores_mode_only_retains_thresholds(
        tmp_path, monkeypatch):
    capture = _class_b_capture(tmp_path)
    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-b-authorization.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert auth.recovery_original == {
        "energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0, "bup_w": 0}
    assert {item.kind for item in auth.command_scopes} == {
        "operating_mode", "passive_schedule"}
    assert all(item["kind"] != "peak_shaving_thresholds"
               for item in json.loads(auth_path.read_text())["allowed_commands"])

    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner")
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    registers = {
        0x1187: [0xFFFF, 0xFFEA, 0, 41, 0, 209],
        0x1110: [3],
        0x1130: [0, 300, 0, 400]}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {
                "session": {
                    "session_id": capture["session_id"],
                    "audit_session_id": capture["audit_session_id"],
                    "snapshot_integrity_sha256": capture[
                        "snapshot_integrity_sha256"],
                    "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if path.endswith("/acquisition"):
            if method == "PUT":
                acquisition.update(requested=body["action"] == "resume",
                                   actual="online" if body["action"] == "resume"
                                   else "paused")
                actions.append(body["action"])
            return {**acquisition, "in_flight": 0}
        return {"requested": True, "actual": "online", "in_flight": 0}

    class Client:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            assert len(registers[register_address]) == register_width
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            assert actions[-1] == "pause"
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words), "readback_match": True,
                    "request_id": "synthetic-request"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient", Client)
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1187, 0x1110]
    assert 0x1130 not in checked
    assert registers[0x1130] == [0, 300, 0, 400]
    assert registers[0x1187] == [0] * 6
    assert registers[0x1110] == [0]
    events = [
        json.loads(line) for line in
        (tmp_path / "attempt.json.events.jsonl").read_text().splitlines()]
    retained = [item for item in events
                if item["event"] == "persistent_peak_shaving_thresholds_retained"]
    assert len(retained) == 1
    assert retained[0]["original_thresholds"] == {
        "peak_shaving_threshold_1_w": 0,
        "peak_shaving_threshold_2_w": 0}
    assert retained[0]["retained_thresholds"] == {
        "peak_shaving_threshold_1_w": 300,
        "peak_shaving_threshold_2_w": 400}
    assert retained[0]["threshold_write_issued"] is False
    assert retained[0]["decision_reference"] == "ARI-DEC-PEAK-20261222"
    store = ControlAuditStore(audit)
    try:
        assert store.verify_physical_chain(capture["audit_session_id"])
        physical = store.physical_events(capture["audit_session_id"])
        assert any(item["event_type"] ==
                   "persistent_peak_shaving_thresholds_retained"
                   for item in physical)
    finally:
        store.close()
    assert not auth_path.exists()


def test_standalone_class_b_mode4_recovery_restores_self_use_retains_thresholds(
        tmp_path, monkeypatch):
    capture = dict(_capture(tmp_path))
    capture.pop("capture_sha256")
    capture["original_values"] = {
        **capture["original_values"],
        "peak_shaving_threshold_1_w": 0,
        "peak_shaving_threshold_2_w": 0}
    capture["current_verified_values"] = {
        "energy_storage_mode": 4, "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "peak_shaving_threshold_1_w": 300,
        "peak_shaving_threshold_2_w": 400}
    capture["peak_shaving_thresholds_used"] = True
    capture["peak_shaving_persistent_configuration_accepted"] = True
    capture["peak_restoration_classification"] = (
        "B_persistent_threshold_change_accepted_mode_only_restore")
    capture["peak_shaving_decision_reference"] = "ARI-DEC-PEAK-20261222"
    capture["capture_sha256"] = recovery._digest(capture)
    capture_path = tmp_path / "captured-class-b-mode4.json"
    recovery._atomic_new(capture_path, capture)
    capture = recovery.load_capture(capture_path)
    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-b-mode4-authorization.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert auth.recovery_original == {
        "energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0, "bup_w": 0}
    mode_scope = next(scope for scope in auth.command_scopes
                      if scope.kind == "operating_mode")
    assert mode_scope.allowed_values == (0, 3, 4)
    assert all(item.kind != "peak_shaving_thresholds"
               for item in auth.command_scopes)

    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner")
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    registers = {0x1187: [0] * 6, 0x1110: [4], 0x1130: [0, 300, 0, 400]}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {
                "session": {
                    "session_id": capture["session_id"],
                    "audit_session_id": capture["audit_session_id"],
                    "snapshot_integrity_sha256": capture[
                        "snapshot_integrity_sha256"],
                    "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if path.endswith("/acquisition"):
            if method == "PUT":
                acquisition.update(requested=body["action"] == "resume",
                                   actual="online" if body["action"] == "resume"
                                   else "paused")
                actions.append(body["action"])
            return {**acquisition, "in_flight": 0}
        return {"requested": True, "actual": "online", "in_flight": 0}

    class Client:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            assert len(registers[register_address]) == register_width
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            assert actions[-1] == "pause"
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words), "readback_match": True,
                    "request_id": "synthetic-request"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient", Client)
    writes = []
    original_write_words = Client.write_words
    def record_write(self, words, *, register_address, register_width):
        writes.append((register_address, list(words)))
        return original_write_words(self, words,
                                    register_address=register_address,
                                    register_width=register_width)
    Client.write_words = record_write
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt-mode4.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1187, 0x1110]
    assert writes == [(0x1110, [0])]
    assert registers[0x1110] == [0]
    assert registers[0x1130] == [0, 300, 0, 400]
    events = [
        json.loads(line) for line in
        (tmp_path / "attempt-mode4.json.events.jsonl").read_text().splitlines()]
    retained = [item for item in events
                if item["event"] == "persistent_peak_shaving_thresholds_retained"]
    assert len(retained) == 1
    assert retained[0]["retained_thresholds"] == {
        "peak_shaving_threshold_1_w": 300,
        "peak_shaving_threshold_2_w": 400}
    assert retained[0]["original_thresholds"] == {
        "peak_shaving_threshold_1_w": 0,
        "peak_shaving_threshold_2_w": 0}
    assert not auth_path.exists()


def test_standalone_preflight_refusal_never_pauses_or_writes(tmp_path, monkeypatch):
    capture = _capture(tmp_path)
    auth_path = _authorization(tmp_path, capture)
    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner")
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    monkeypatch.setattr(recovery, "_api", lambda *_a, **_kw: {
        "session": {"session_id": capture["session_id"],
                    "audit_session_id": capture["audit_session_id"],
                    "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                    "original_values": capture["original_values"]},
        "physical_write_authorized": False})
    monkeypatch.setattr(recovery, "PhysicalCommandClient", lambda **_kw: object())
    with pytest.raises(recovery.RecoveryRefused, match="fault"):
        recovery.recover(
            capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
            audit_path=audit, journal_path=tmp_path / "attempt.json",
            preflight_check=lambda *_: (_ for _ in ()).throw(
                recovery.RecoveryRefused("fault")))


def test_standalone_readback_mismatch_stops_without_retry_or_revocation(
        tmp_path, monkeypatch):
    capture = _capture(tmp_path)
    auth_path = _authorization(tmp_path, capture)
    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner")
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    registers = {
        0x1187: [0xFFFF, 0xFFEA, 0, 41, 0, 209],
        0x1110: [3]}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume" else "paused")
            actions.append(body["action"])
        return {**acquisition, "in_flight": 0}

    class MismatchClient:
        def __init__(self, **_kwargs):
            self.writes = []

        def readback(self, *, register_address, register_width):
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            self.writes.append((register_address, list(words)))
            registers[register_address] = list(words)
            return {"readback_raw_words": [0] * register_width,
                    "readback_match": False, "request_id": "mismatch"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient",
                        lambda **_kw: MismatchClient())
    journal = tmp_path / "attempt.json"
    with pytest.raises(recovery.RecoveryRefused, match="immediate FC03"):
        recovery.recover(
            capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
            audit_path=audit, journal_path=journal,
            preflight_check=lambda *_: None)
    events = [json.loads(line) for line in
              (tmp_path / "attempt.json.events.jsonl").read_text().splitlines()]
    assert [event["event"] for event in events][-2:] == [
        "write_readback_mismatch", "recovery_stopped_or_failed"]
    assert registers[0x1110] == [3]
    assert auth_path.exists()
    assert actions == ["pause", "resume"]
    store = ControlAuditStore(audit)
    assert store.verify_physical_chain(capture["audit_session_id"])
    store.close()


def test_standalone_remote_power_block_restored_first_from_audit_derivation(
        tmp_path, monkeypatch):
    from ari_sofar.command.unbalanced_support import (
        decode_remote_power_block, encode_remote_power_block,
    )
    from ari_sofar.ems.simulator import encode_passive_setpoints
    original_remote = {
        "power_control_flags": 0,
        "active_export_limit_raw": 1000,
        "active_import_limit_raw": 1000,
        "reactive_power_setpoint_raw": 0,
        "power_factor_setpoint_raw": 100,
    }
    changed_remote = {**original_remote, "power_control_flags": 2,
                      "reactive_power_setpoint_raw": -100}
    original = {"energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0,
                "bup_w": 0, **original_remote}
    payload = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-remote-1", "audit_session_id": "audit-remote-1",
        "device_id": "inverter_home", "snapshot_integrity_sha256": "a" * 64,
        "original_values": original,
        "original_raw_words": {},
        "original_observed_at": {},
        "current_verified_values": dict(original),
    }
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0],
                      0x1187: [0] * 6}})
    payload["physical_snapshot"] = snapshot
    payload["snapshot_integrity_sha256"] = snapshot["integrity_sha256"]
    payload["capture_sha256"] = recovery._digest(payload)
    capture_path = tmp_path / "captured-remote.json"
    recovery._atomic_new(capture_path, payload)
    capture = recovery.load_capture(capture_path)

    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-authorization.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True,
        explicit_write_authorization=True)
    assert auth.max_commands == 3 and auth.purpose == "restore_only"
    assert auth.recovery_original == original
    assert {scope.kind for scope in auth.command_scopes} == {
        "operating_mode", "passive_schedule", "remote_power_block"}
    remote_scope = auth.scope_for(0x1105, 5)
    assert remote_scope is not None
    assert all(remote_scope.bounds_dict[field] ==
               (original_remote[field], original_remote[field])
               for field in original_remote)
    raw = json.loads(auth_path.read_text())
    raw["max_commands"] = 2
    auth_path.write_text(json.dumps(raw))
    auth_path.chmod(0o600)
    with pytest.raises(ValueError, match="at most 3"):
        load_physical_command_authorization(auth_path)
    raw["max_commands"] = 3
    auth_path.write_text(json.dumps(raw))
    auth_path.chmod(0o600)

    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner", started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.record_physical_command(
        capture["audit_session_id"],
        command={"command_id": "remote-cmd", "command_type":
                 "prepare_remote_power_block", "device_id": "inverter_home",
                 "firmware": "V120005"},
        readback={"register_address": 0x1105, "register_width": 5,
                  "decoded": changed_remote, "match": True,
                  "raw_words": encode_remote_power_block(changed_remote)},
        physical_transmission=True)
    store.record_physical_command(
        capture["audit_session_id"],
        command={"command_id": "schedule-cmd", "command_type":
                 "prepare_combined_passive_target",
                 "device_id": "inverter_home", "firmware": "V120005"},
        readback={"register_address": 0x1187, "register_width": 6,
                  "decoded": {"gdes_w": 0, "blo_w": 100, "bup_w": 200},
                  "match": True},
        physical_transmission=True)
    store.record_physical_command(
        capture["audit_session_id"],
        command={"command_id": "mode-cmd", "command_type":
                 "prepare_operating_mode_transition",
                 "device_id": "inverter_home", "firmware": "V120005"},
        readback={"register_address": 0x1110, "value": 3, "match": True},
        physical_transmission=True)
    derived = recovery.derive_verified_from_audit(capture, store)
    assert {field: derived[field] for field in original_remote} == changed_remote
    assert (derived["gdes_w"], derived["blo_w"], derived["bup_w"]) == (0, 100, 200)
    assert derived["energy_storage_mode"] == 3
    store.close()

    registers = {
        0x1187: encode_passive_setpoints(0, 100, 200),
        0x1110: [3],
        0x1105: encode_remote_power_block(changed_remote)}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume"
                               else "paused")
            actions.append(body["action"])
        return {**acquisition, "in_flight": 0}

    class RemoteClient:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            assert len(registers[register_address]) == register_width
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            assert actions[-1] == "pause"
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words), "readback_match": True,
                    "request_id": "synthetic-request"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient",
                        lambda **_kw: RemoteClient())
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt-remote.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1105, 0x1187, 0x1110]
    assert actions == ["pause", "resume", "pause", "resume", "pause", "resume"]
    assert registers[0x1105] == encode_remote_power_block(original_remote)
    assert decode_remote_power_block(registers[0x1105]) == original_remote
    assert registers[0x1187] == [0] * 6
    assert registers[0x1110] == [0]
    assert not auth_path.exists()


def test_standalone_extended_ten_word_schedule_recovery(tmp_path, monkeypatch):
    from ari_sofar.ems.simulator import (
        encode_passive_scheduling, encode_passive_setpoints,
    )
    original = {
        "energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "allowed_feed_in_w": 0, "allowed_grid_import_w": 0,
    }
    changed = {
        "gdes_w": 0, "blo_w": 100, "bup_w": 100,
        "allowed_feed_in_w": -100, "allowed_grid_import_w": 200,
    }
    payload = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-ext-1", "audit_session_id": "audit-ext-1",
        "device_id": "inverter_home", "snapshot_integrity_sha256": "a" * 64,
        "extended_schedule_used": True,
        "original_values": dict(original),
        "original_raw_words": {}, "original_observed_at": {},
        "current_verified_values": dict(original),
    }
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0],
                      0x1187: [0] * 6}})
    payload["physical_snapshot"] = snapshot
    payload["snapshot_integrity_sha256"] = snapshot["integrity_sha256"]
    payload["capture_sha256"] = recovery._digest(payload)
    capture_path = tmp_path / "captured-ext.json"
    recovery._atomic_new(capture_path, payload)
    capture = recovery.load_capture(capture_path)

    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-authorization.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert auth.max_commands == 2
    assert auth.recovery_original == original
    assert {scope.kind for scope in auth.command_scopes} == {
        "operating_mode", "passive_schedule_extended"}
    assert auth.scope_for(0x1187, 10) is not None

    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner",
                              started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.record_physical_command(
        capture["audit_session_id"],
        command={"command_id": "ext-cmd", "command_type":
                 "prepare_extended_passive_scheduling_block",
                 "device_id": "inverter_home", "firmware": "V120005"},
        readback={"register_address": 0x1187, "register_width": 10,
                  "decoded": changed, "match": True,
                  "raw_words": encode_passive_scheduling(
                      changed["gdes_w"], changed["blo_w"], changed["bup_w"],
                      changed["allowed_feed_in_w"],
                      changed["allowed_grid_import_w"])},
        physical_transmission=True)
    store.record_physical_command(
        capture["audit_session_id"],
        command={"command_id": "mode-cmd", "command_type":
                 "prepare_operating_mode_transition",
                 "device_id": "inverter_home", "firmware": "V120005"},
        readback={"register_address": 0x1110, "value": 3, "match": True},
        physical_transmission=True)
    derived = recovery.derive_verified_from_audit(capture, store)
    assert {field: derived[field] for field in changed} == changed
    assert derived["extended_schedule_used"] is True
    store.close()

    registers = {
        0x1187: encode_passive_scheduling(
            changed["gdes_w"], changed["blo_w"], changed["bup_w"],
            changed["allowed_feed_in_w"], changed["allowed_grid_import_w"]),
        0x1110: [3],
    }
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume"
                               else "paused")
            actions.append(body["action"])
        return {**acquisition, "in_flight": 0}

    class ExtendedClient:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            assert len(registers[register_address]) == register_width
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            assert actions[-1] == "pause"
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words), "readback_match": True,
                    "request_id": "synthetic-request"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient",
                        lambda **_kw: ExtendedClient())
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt-ext.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1187, 0x1110]
    assert registers[0x1187] == [0] * 10
    assert registers[0x1110] == [0]
    assert not auth_path.exists()


def test_standalone_feed_in_limit_restoration_recovery(tmp_path, monkeypatch):
    from ari_sofar.command.unbalanced_support import (
        decode_feed_in_limit_block, encode_feed_in_limit_block,
    )
    from ari_sofar.ems.simulator import encode_passive_setpoints
    original_feed = {"feed_in_limitation_mode": 0,
                     "feed_in_power_limit_w": 0}
    changed_feed = {"feed_in_limitation_mode": 1,
                    "feed_in_power_limit_w": 200}
    original = {"energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0,
                "bup_w": 0, **original_feed}
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0], 0x1187: [0] * 6}})
    payload = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-feed-1", "audit_session_id": "audit-feed-1",
        "device_id": "inverter_home", "snapshot_integrity_sha256": "a" * 64,
        "feed_in_limit_used": True,
        "original_values": original,
        "current_verified_values": dict(original),
        "physical_snapshot": snapshot,
    }
    payload["snapshot_integrity_sha256"] = snapshot["integrity_sha256"]
    payload["capture_sha256"] = recovery._digest(payload)
    capture_path = tmp_path / "captured-feed.json"
    recovery._atomic_new(capture_path, payload)
    capture = recovery.load_capture(capture_path)
    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-feed-auth.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert auth.max_commands == 3
    assert "feed_in_limit" in {scope.kind for scope in auth.command_scopes}
    assert auth.recovery_original == original
    audit = tmp_path / "control-audit-feed.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner",
                              started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.record_physical_command(
        capture["audit_session_id"],
        command={"command_id": "feed-cmd",
                 "command_type": "prepare_ac_feed_in_limit_block",
                 "device_id": "inverter_home", "firmware": "V120005"},
        readback={"register_address": 0x1023, "register_width": 2,
                  "decoded": changed_feed, "match": True,
                  "raw_words": encode_feed_in_limit_block(changed_feed)},
        physical_transmission=True)
    derived = recovery.derive_verified_from_audit(capture, store)
    store.close()
    assert {key: derived[key] for key in original_feed} == changed_feed
    registers = {0x1187: encode_passive_setpoints(0, 0, 0), 0x1110: [0],
                 0x1023: encode_feed_in_limit_block(changed_feed)}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume"
                               else "paused")
            actions.append(body["action"])
        return {**acquisition, "in_flight": 0}

    class FeedClient:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words),
                    "readback_match": True, "request_id": "synthetic-feed"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient",
                        lambda **_kw: FeedClient())
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt-feed.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1023, 0x1187, 0x1110]
    assert registers[0x1023] == encode_feed_in_limit_block(original_feed)
    assert decode_feed_in_limit_block(registers[0x1023]) == original_feed
    assert registers[0x1187] == [0] * 6
    assert registers[0x1110] == [0]


def test_audit_derived_obligation_restores_feed_in_without_capture_flag(
        tmp_path, monkeypatch):
    from ari_sofar.command.unbalanced_support import (
        decode_feed_in_limit_block, encode_feed_in_limit_block,
    )
    from ari_sofar.ems.simulator import encode_passive_setpoints
    original_feed = {"feed_in_limitation_mode": 0,
                     "feed_in_power_limit_w": 0}
    changed_feed = {"feed_in_limitation_mode": 1,
                    "feed_in_power_limit_w": 200}
    original = {"energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0,
                "bup_w": 0, **original_feed}
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0], 0x1187: [0] * 6}})
    payload = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-audit-feed-1",
        "audit_session_id": "audit-audit-feed-1",
        "device_id": "inverter_home",
        "snapshot_integrity_sha256": snapshot["integrity_sha256"],
        # Deliberately stale/missing mutable capture flag: the immutable audit
        # row below is the authoritative evidence of the feed-in attempt.
        "feed_in_limit_used": False,
        "original_values": original,
        "original_raw_words": {},
        "original_observed_at": {},
        "current_verified_values": dict(original),
        "physical_snapshot": snapshot,
    }
    payload["capture_sha256"] = recovery._digest(payload)
    capture_path = tmp_path / "captured-audit-feed.json"
    recovery._atomic_new(capture_path, payload)
    capture = recovery.load_capture(capture_path)

    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    old_auth_path = tmp_path / "restoration-auth-without-audit.json"
    old_auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=old_auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert old_auth.max_commands == 2
    assert all(scope.kind != "feed_in_limit"
               for scope in old_auth.command_scopes)

    audit = tmp_path / "control-audit-feed-flag.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner",
                              started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.record_physical_event(
        capture["audit_session_id"], "physical_command_attempt_prepared", {
            "action": "apply", "request_id": "feed-request-1",
            "command": {
                "command_type": "prepare_ac_feed_in_limit_block",
                "register_address": 0x1023, "register_width": 2,
                "device_id": "inverter_home", "firmware": "V120005"},
            "physical_transmission": False,
            "execution_classification": "physical_inverter_commissioning"})
    store.record_physical_command(
        capture["audit_session_id"],
        command={"command_id": "feed-audit-cmd-1",
                 "command_type": "prepare_ac_feed_in_limit_block",
                 "device_id": "inverter_home", "firmware": "V120005",
                 "register_address": 0x1023, "register_width": 2},
        readback={"register_address": 0x1023, "register_width": 2,
                  "decoded": changed_feed, "match": True,
                  "raw_words": encode_feed_in_limit_block(changed_feed)},
        physical_transmission=True)
    store.record_physical_event(
        capture["audit_session_id"], "physical_command_completed", {
            "action": "apply", "request_id": "feed-request-1",
            "status": "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED",
            "physical_transmission": True, "write_acknowledged": True,
            "outcome_unknown": False,
            "readback": {"register_address": 0x1023,
                         "register_width": 2,
                         "decoded": changed_feed, "match": True},
            "execution_classification": "physical_inverter_commissioning"})
    obligations = recovery.derive_restoration_obligations_from_audit(
        capture, store)
    assert "feed_in_limit" in obligations["families"]
    assert obligations["uncertain_writes"] == []
    store.close()

    new_auth_path = tmp_path / "restoration-auth-with-audit.json"
    new_auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=new_auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True,
        audit_path=audit)
    assert new_auth.max_commands == 3
    assert "feed_in_limit" in {scope.kind for scope in new_auth.command_scopes}
    assert new_auth.recovery_original == original

    registers = {0x1187: encode_passive_setpoints(0, 0, 0), 0x1110: [0],
                 0x1023: encode_feed_in_limit_block(changed_feed)}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume"
                               else "paused")
            actions.append(body["action"])
        return {**acquisition, "in_flight": 0}

    class FeedClient:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            assert len(registers[register_address]) == register_width
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words),
                    "readback_match": True, "request_id": "synthetic-audit-feed"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient",
                        lambda **_kw: FeedClient())
    # The pre-audit grant does not cover the audit-derived feed-in obligation.
    with pytest.raises(recovery.RecoveryRefused, match="audit-derived"):
        recovery.recover(
            capture, base="http://127.0.0.1:8788",
            authorization_path=old_auth_path, audit_path=audit,
            journal_path=tmp_path / "attempt-old-auth.json",
            preflight_check=lambda *_: None)
    assert actions == [] and registers[0x1023] == encode_feed_in_limit_block(
        changed_feed)

    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788",
        authorization_path=new_auth_path, audit_path=audit,
        journal_path=tmp_path / "attempt-new-auth.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1023, 0x1187, 0x1110]
    assert decode_feed_in_limit_block(registers[0x1023]) == original_feed
    assert registers[0x1187] == [0] * 6
    assert registers[0x1110] == [0]
    assert not new_auth_path.exists()


def test_audit_attempt_only_creates_uncertain_obligation_and_refuses_unknown_state(
        tmp_path, monkeypatch):
    from ari_sofar.command.unbalanced_support import encode_feed_in_limit_block
    from ari_sofar.ems.simulator import encode_passive_setpoints
    original = {"energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0,
                "bup_w": 0, "feed_in_limitation_mode": 0,
                "feed_in_power_limit_w": 0}
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0], 0x1187: [0] * 6}})
    payload = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-attempt-only-1",
        "audit_session_id": "audit-attempt-only-1",
        "device_id": "inverter_home",
        "snapshot_integrity_sha256": snapshot["integrity_sha256"],
        "original_values": original,
        "original_raw_words": {}, "original_observed_at": {},
        "current_verified_values": dict(original),
        "physical_snapshot": snapshot,
    }
    payload["capture_sha256"] = recovery._digest(payload)
    capture_path = tmp_path / "captured-attempt-only.json"
    recovery._atomic_new(capture_path, payload)
    capture = recovery.load_capture(capture_path)
    audit = tmp_path / "control-audit-attempt-only.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner")
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.record_physical_event(
        capture["audit_session_id"], "physical_command_attempt_prepared", {
            "action": "apply", "request_id": "crash-window-1",
            "command": {
                "command_type": "prepare_ac_feed_in_limit_block",
                "register_address": 0x1023, "register_width": 2,
                "device_id": "inverter_home", "firmware": "V120005"},
            "physical_transmission": False,
            "execution_classification": "physical_inverter_commissioning"})
    obligations = recovery.derive_restoration_obligations_from_audit(
        capture, store)
    assert "feed_in_limit" in obligations["families"]
    assert any(item.get("family") == "feed_in_limit" and
               item.get("status") == "ATTEMPT_WITHOUT_COMPLETED_OUTCOME"
               for item in obligations["uncertain_writes"])
    store.close()

    token = tmp_path / "token-attempt-only"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template-attempt-only.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-auth-attempt-only.json"
    recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True,
        audit_path=audit)

    # The audited attempt has no readback proof; if the device value differs
    # from the captured original, recovery must refuse rather than guess.
    registers = {0x1187: encode_passive_setpoints(0, 0, 0), 0x1110: [0],
                 0x1023: encode_feed_in_limit_block(
                     {"feed_in_limitation_mode": 1,
                      "feed_in_power_limit_w": 200})}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume"
                               else "paused")
            actions.append(body["action"])
        return {**acquisition, "in_flight": 0}

    class UnknownClient:
        def __init__(self, **_kwargs):
            self.writes = []

        def readback(self, *, register_address, register_width):
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            self.writes.append((register_address, list(words)))
            return {"readback_raw_words": list(words),
                    "readback_match": True, "request_id": "unexpected"}

    client = UnknownClient()
    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient",
                        lambda **_kw: client)
    with pytest.raises(recovery.RecoveryRefused,
                       match="does not match verified state or original"):
        recovery.recover(
            capture, base="http://127.0.0.1:8788",
            authorization_path=auth_path, audit_path=audit,
            journal_path=tmp_path / "attempt-uncertain.json",
            preflight_check=lambda *_: None)
    assert client.writes == []
    assert actions == ["pause", "resume"]
    assert auth_path.exists()


def test_standalone_unbalanced_support_restoration_recovery(
        tmp_path, monkeypatch):
    from ari_sofar.ems.simulator import encode_passive_setpoints
    original = {"energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0,
                "bup_w": 0, "unbalanced_support": 1}
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0], 0x1187: [0] * 6}})
    payload = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-unbalanced-1",
        "audit_session_id": "audit-unbalanced-1",
        "device_id": "inverter_home",
        "snapshot_integrity_sha256": snapshot["integrity_sha256"],
        "original_values": original,
        "original_raw_words": {}, "original_observed_at": {},
        "current_verified_values": dict(original),
        "physical_snapshot": snapshot,
    }
    payload["capture_sha256"] = recovery._digest(payload)
    capture_path = tmp_path / "captured-unbalanced.json"
    recovery._atomic_new(capture_path, payload)
    capture = recovery.load_capture(capture_path)
    audit = tmp_path / "control-audit-unbalanced.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner")
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.record_physical_command(
        capture["audit_session_id"],
        command={"command_id": "unbalanced-cmd",
                 "command_type": "prepare_unbalanced_support_mode",
                 "device_id": "inverter_home", "firmware": "V120005",
                 "register_address": 0x1038, "register_width": 1},
        readback={"register_address": 0x1038, "register_width": 1,
                  "value": 0, "raw_words": [0], "match": True},
        physical_transmission=True)
    obligations = recovery.derive_restoration_obligations_from_audit(
        capture, store)
    assert "unbalanced_support" in obligations["families"]
    store.close()
    token = tmp_path / "token-unbalanced"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template-unbalanced.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-auth-unbalanced.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True,
        audit_path=audit)
    assert auth.max_commands == 3
    assert "unbalanced_support" in {scope.kind for scope in auth.command_scopes}
    registers = {0x1187: encode_passive_setpoints(0, 0, 0), 0x1110: [0],
                 0x1038: [0]}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume"
                               else "paused")
            actions.append(body["action"])
        return {**acquisition, "in_flight": 0}

    class UnbalancedClient:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words),
                    "readback_match": True, "request_id": "synthetic-unbalanced"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient",
                        lambda **_kw: UnbalancedClient())
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt-unbalanced.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1187, 0x1110, 0x1038]
    assert registers[0x1038] == [1]
    assert registers[0x1187] == [0] * 6
    assert registers[0x1110] == [0]


def test_standalone_remote_on_off_restoration_recovery(tmp_path, monkeypatch):
    from ari_sofar.ems.simulator import encode_passive_setpoints
    original = {"energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0,
                "bup_w": 0, "remote_on_off": 1}
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0], 0x1187: [0] * 6}})
    payload = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-roo-1", "audit_session_id": "audit-roo-1",
        "device_id": "inverter_home", "snapshot_integrity_sha256": "a" * 64,
        "remote_on_off_used": True,
        "original_values": original,
        "current_verified_values": dict(original),
        "physical_snapshot": snapshot,
    }
    payload["snapshot_integrity_sha256"] = snapshot["integrity_sha256"]
    payload["capture_sha256"] = recovery._digest(payload)
    capture_path = tmp_path / "captured-roo.json"
    recovery._atomic_new(capture_path, payload)
    capture = recovery.load_capture(capture_path)
    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-roo-auth.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert auth.max_commands == 3
    assert "remote_on_off" in {scope.kind for scope in auth.command_scopes}
    assert auth.recovery_original == original
    audit = tmp_path / "control-audit-roo.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner",
                              started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.record_physical_command(
        capture["audit_session_id"],
        command={"command_id": "roo-cmd",
                 "command_type": "prepare_remote_on_off_control",
                 "device_id": "inverter_home", "firmware": "V120005"},
        readback={"register_address": 0x1104, "register_width": 1,
                  "value": 0, "raw_words": [0], "match": True},
        physical_transmission=True)
    derived = recovery.derive_verified_from_audit(capture, store)
    store.close()
    assert derived["remote_on_off"] == 0
    registers = {0x1187: encode_passive_setpoints(0, 0, 0), 0x1110: [0],
                 0x1104: [0]}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume"
                               else "paused")
            actions.append(body["action"])
        return {**acquisition, "in_flight": 0}

    class RemoteOnOffClient:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words),
                    "readback_match": True, "request_id": "synthetic-roo"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient",
                        lambda **_kw: RemoteOnOffClient())
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt-roo.json",
        preflight_check=lambda address, *_: checked.append(address))
    # Restoring power-on from verified operational stop does not require
    # unchanged schedule/mode preflights that assume grid-connected state 2.
    assert checked == [0x1104]
    assert registers[0x1104] == [1]
    assert registers[0x1187] == [0] * 6
    assert registers[0x1110] == [0]


def test_standalone_class_b_valid_original_recovery_retains_configured_thresholds(
        tmp_path, monkeypatch):
    capture = dict(_class_b_capture(tmp_path))
    capture.pop("capture_sha256")
    capture["original_values"] = {
        **capture["original_values"],
        "peak_shaving_threshold_1_w": 200,
        "peak_shaving_threshold_2_w": 200}
    capture["current_verified_values"] = {
        **capture["current_verified_values"],
        "peak_shaving_threshold_1_w": 100,
        "peak_shaving_threshold_2_w": 300}
    capture["peak_shaving_persistent_retention_selected"] = True
    capture["capture_sha256"] = recovery._digest(capture)
    path = tmp_path / "captured-class-b-valid.json"
    recovery._atomic_new(path, capture)
    capture = recovery.load_capture(path)
    assert capture["peak_restoration_classification"].startswith("B_")
    assert capture["original_values"]["peak_shaving_threshold_1_w"] == 200

    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template-valid.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-b-valid-authorization.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert {item.kind for item in auth.command_scopes} == {
        "operating_mode", "passive_schedule"}
    assert all(item["kind"] != "peak_shaving_thresholds"
               for item in json.loads(auth_path.read_text())["allowed_commands"])

    audit = tmp_path / "control-audit-valid.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner")
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    registers = {
        0x1187: [0xFFFF, 0xFFEA, 0, 41, 0, 209],
        0x1110: [3],
        0x1130: [0, 100, 0, 300]}
    actions = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {
                "session": {
                    "session_id": capture["session_id"],
                    "audit_session_id": capture["audit_session_id"],
                    "snapshot_integrity_sha256": capture[
                        "snapshot_integrity_sha256"],
                    "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if path.endswith("/acquisition"):
            if method == "PUT":
                acquisition.update(requested=body["action"] == "resume",
                                   actual="online" if body["action"] == "resume"
                                   else "paused")
                actions.append(body["action"])
            return {**acquisition, "in_flight": 0}
        return {"requested": True, "actual": "online", "in_flight": 0}

    class Client:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            assert len(registers[register_address]) == register_width
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            assert actions[-1] == "pause"
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words), "readback_match": True,
                    "request_id": "synthetic-valid-b"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient", Client)
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt-valid.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1187, 0x1110]
    assert registers[0x1110] == [0]
    assert registers[0x1187] == [0] * 6
    assert registers[0x1130] == [0, 100, 0, 300]
    events = [
        json.loads(line) for line in
        (tmp_path / "attempt-valid.json.events.jsonl").read_text().splitlines()]
    retained = [item for item in events
                if item["event"] == "persistent_peak_shaving_thresholds_retained"]
    assert retained
    assert retained[-1]["original_thresholds"] == {
        "peak_shaving_threshold_1_w": 200,
        "peak_shaving_threshold_2_w": 200}
    assert retained[-1]["retained_thresholds"] == {
        "peak_shaving_threshold_1_w": 100,
        "peak_shaving_threshold_2_w": 300}
    assert retained[-1]["persistent_retention_selected"] is True
    assert actions == ["pause", "resume", "pause", "resume"]


def test_labor_mode4_capture_authorization_includes_reviewed_mode_scope(tmp_path):
    capture = dict(_class_b_capture(tmp_path))
    capture.pop("capture_sha256")
    capture["device_id"] = "inverter_lab"
    capture["firmware"] = "V112351"
    capture["protocol_version"] = "01.08"
    capture["original_values"] = {
        **capture["original_values"], "energy_storage_mode": 4}
    capture["current_verified_values"] = {
        **capture["current_verified_values"], "energy_storage_mode": 3}
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 4, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [4], 0x1184: [0, 0],
                      0x1187: [0] * 6}},
        device_id="inverter_lab", firmware="V112351",
        protocol_version="01.08")
    capture["physical_snapshot"] = snapshot
    capture["snapshot_integrity_sha256"] = snapshot["integrity_sha256"]
    capture["peak_shaving_decision_reference"] = "LABOR-DEC-PEAK-20261223"
    capture["capture_sha256"] = recovery._digest(capture)
    capture_path = tmp_path / "captured-labor-mode4.json"
    recovery._atomic_new(capture_path, capture)
    capture = recovery.load_capture(capture_path)
    token = tmp_path / "token-labor"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template-labor.json"
    recovery._atomic_new(template, {
        "device_id": "inverter_lab", "firmware": "V112351",
        "protocol_version": "01.08",
        "gateway_address": "127.0.0.1", "gateway_port": 18081,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC-LABOR",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-labor-mode4-authorization.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert auth.device_id == "inverter_lab"
    assert auth.firmware == "V112351"
    assert auth.protocol_version == "01.08"
    assert auth.recovery_original["energy_storage_mode"] == 4
    mode_scope = next(scope for scope in auth.command_scopes
                      if scope.kind == "operating_mode")
    assert mode_scope.allowed_values == (0, 3, 4)
    assert all(item.kind != "peak_shaving_thresholds"
               for item in auth.command_scopes)


def test_standalone_recovery_inserts_temporary_passive_for_changed_schedule(
        tmp_path, monkeypatch):
    from ari_sofar.ems.simulator import encode_passive_setpoints
    payload = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-passive-step", "audit_session_id": "audit-passive-step",
        "device_id": "inverter_home", "snapshot_integrity_sha256": "a" * 64,
        "original_values": {"energy_storage_mode": 0, "gdes_w": 0,
                            "blo_w": 0, "bup_w": 0},
        "current_verified_values": {"energy_storage_mode": 0, "gdes_w": 0,
                                    "blo_w": 100, "bup_w": 200},
    }
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0],
                      0x1187: [0] * 6}})
    payload["physical_snapshot"] = snapshot
    payload["snapshot_integrity_sha256"] = snapshot["integrity_sha256"]
    payload["capture_sha256"] = recovery._digest(payload)
    capture_path = tmp_path / "captured-passive-step.json"
    recovery._atomic_new(capture_path, payload)
    capture = recovery.load_capture(capture_path)
    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "gateway_channel": "inverter_1",
        "expected_serial_path": "/dev/serial/by-id/usb-SYNTHETIC",
        "command_token_file": str(token)})
    auth_path = tmp_path / "restoration-authorization.json"
    auth = recovery.prepare_authorization(
        capture, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert auth.max_commands == 3
    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner",
                              started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    registers = {
        0x1187: encode_passive_setpoints(0, 100, 200),
        0x1110: [0]}
    writes = []
    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume"
                               else "paused")
        return {**acquisition, "in_flight": 0}

    class Client:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            writes.append((register_address, list(words)))
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words), "readback_match": True,
                    "request_id": "synthetic-request"}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient", lambda **_kw: Client())
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788", authorization_path=auth_path,
        audit_path=audit, journal_path=tmp_path / "attempt-passive.json",
        preflight_check=lambda *_: None)
    assert writes == [
        (0x1110, [3]),
        (0x1187, encode_passive_setpoints(0, 0, 0)),
        (0x1110, [0]),
    ]


def test_standalone_recovery_reloads_revoked_authorization_before_write(
        tmp_path, monkeypatch):
    capture = _capture(tmp_path)
    auth_path = _authorization(tmp_path, capture)
    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(device_id="inverter_home", firmware="V120005",
                              operator="owner",
                              started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                     (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    registers = {0x1187: [0xFFFF, 0xFFEA, 0, 41, 0, 209], 0x1110: [3]}
    writes = []
    acquisition = {"requested": True, "actual": "online"}
    removed = {"done": False}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {"session": {
                "session_id": capture["session_id"],
                "audit_session_id": capture["audit_session_id"],
                "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if method == "PUT":
            acquisition.update(requested=body["action"] == "resume",
                               actual="online" if body["action"] == "resume"
                               else "paused")
        return {**acquisition, "in_flight": 0}

    class Client:
        def __init__(self, **_kwargs):
            pass

        def readback(self, *, register_address, register_width):
            if not removed["done"]:
                auth_path.unlink()
                removed["done"] = True
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, **kwargs):
            writes.append(list(words))
            return {"readback_raw_words": list(words), "readback_match": True}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient", lambda **_kw: Client())
    with pytest.raises(recovery.RecoveryRefused, match="removed|changed|revoked"):
        recovery.recover(
            capture, base="http://127.0.0.1:8788",
            authorization_path=auth_path, audit_path=audit,
            journal_path=tmp_path / "attempt-revoked.json",
            preflight_check=lambda *_: None)
    assert writes == []


def test_physical_command_rows_are_hash_chained(tmp_path):
    path = tmp_path / "audit-chain.sqlite"
    store = ControlAuditStore(path)
    try:
        sid = store.begin_session(
            device_id="inverter_home", firmware="V120005", operator="owner")
        store.record_physical_command(
            sid, command={"command_id": "c1", "command_type": "test",
                          "device_id": "inverter_home"},
            readback={"match": True}, physical_transmission=True)
        assert store.verify_physical_chain(sid) is True
        store.db.execute(
            "UPDATE physical_commands SET readback_json=? WHERE session_id=?",
            ('{"match":false}', sid))
        store.db.commit()
        assert store.verify_physical_chain(sid) is False
    finally:
        store.close()
