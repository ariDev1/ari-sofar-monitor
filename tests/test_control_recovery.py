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
