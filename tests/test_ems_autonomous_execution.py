"""Focused synthetic Phase 5A autonomous execution/lifecycle tests.

All gateways, ownership leases and authorization files are loopback/in-memory
fixtures. No serial port, real gateway, inverter, production config/database
or service is touched.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import stat
import urllib.error
import urllib.request

import pytest

from ari_sofar.control.interactive import InteractiveControlManager
from ari_sofar.ems_controller import execution as execution_module
from ari_sofar.ems_controller.api import StatusApi
from ari_sofar.ems_controller.client import ReadOutcome
from ari_sofar.ems_controller.config import (
    ControllerConfigError, FIXED_PASSIVE, load_controller_config,
)
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.desired import validate_desired_payload
from ari_sofar.ems_controller.execution import (
    AUTONOMOUS_AUTHORIZATION_SCHEMA, REQUIRED_COMMISSIONING_GATES,
    STATE_ACTIVE, STATE_COMMUNICATION_LOST, STATE_FAULT,
    STATE_MANUAL_OWNERSHIP, STATE_MONITORING, STATE_PAUSED,
    STATE_RECOVERING, STATE_RECOVERY_REQUIRED,
    AutonomousAuthorizationError, AutonomousExecutionManager,
    AutonomousGatewayWriteClient,
    bms_safety_blockers, decode_schedule, encode_schedule,
    load_autonomous_authorization, _scope_words_valid,
)
from ari_sofar.gateway.security import load_owner_only_token
from ari_sofar.local_acquisition.client import SnapshotClientError
from test_ems_controller import FakeClock, ReadOnlyFakeTransport

ROOT = Path(__file__).parents[1]


class FakeAutonomousGateway:
    def __init__(self, *, write_mode: str | None = None):
        self.clock = FakeClock()
        self.blocks = {
            0x1110: [0], 0x1184: [0, 0], 0x1187: [0, 0, 0, 0, 0, 0],
            0x0404: [2], 0x0604: [4000, 0, 0, 7, 70, 99],
            0x0405: [0] * 18, 0x0432: [0] * 12,
            0x900E: [70, 4000, 0, 25, 70, 99, 0, 0],
            0x9016: [0, 0], 0x900B: [10033], 0x0644: [266, 1333],
            0x0400: [0xFFFF] * 4, 0x0640: [0xFFFF] * 4,
            0x9000: [0xFFFF] * 4, 0x1100: [0xFFFF] * 4,
            0x1180: [0xFFFF] * 4,
        }
        self.fail_read = False
        self.write_mode = write_mode
        self.reads: list[tuple[int, int]] = []
        self.write_attempts: list[tuple[int, list[int]]] = []
        self.writes: list[tuple[int, list[int]]] = []

    def read(self, address: int, count: int) -> ReadOutcome:
        self.reads.append((address, count))
        if self.fail_read:
            return ReadOutcome(
                False, None, "timeout", "synthetic gateway timeout",
                retryable_communication_error=True)
        words = list(self.blocks.get(address, [0] * count))
        if len(words) != count:
            if len(words) > count:
                words = words[:count]
            else:
                words.extend([0] * (count - len(words)))
        return ReadOutcome(True, words)

    def write_words(self, register_address: int, words: list[int], *,
                    request_id: str | None = None,
                    nonce: str | None = None) -> dict:
        words = list(words)
        self.write_attempts.append((register_address, words))
        if self.write_mode == "outcome_unknown":
            return {
                "request_status": "failure",
                "error_category": "write_outcome_unknown",
                "error_message": "synthetic write outcome unknown",
                "physical_transmission": True,
                "outcome_unknown": True,
                "write_acknowledged": True,
                "request_id": request_id,
            }
        if self.write_mode == "readback_mismatch":
            self.blocks[register_address] = words
            wrong = list(words)
            wrong[-1] ^= 1
            return {
                "request_status": "success",
                "protocol": "ari-rtu-gateway/1",
                "request_id": request_id,
                "operation": "write",
                "function_code": 16,
                "register_address": register_address,
                "quantity": len(words),
                "words": words,
                "write_acknowledged": True,
                "physical_transmission": True,
                "readback_raw_words": wrong,
            }
        self.blocks[register_address] = words
        self.writes.append((register_address, words))
        return {
            "request_status": "success",
            "protocol": "ari-rtu-gateway/1",
            "request_id": request_id,
            "operation": "write",
            "function_code": 16,
            "register_address": register_address,
            "quantity": len(words),
            "words": words,
            "write_acknowledged": True,
            "physical_transmission": True,
            "readback_raw_words": words,
        }

    def mode(self) -> int:
        return self.blocks[0x1110][0]

    def schedule(self) -> dict[str, int]:
        return decode_schedule(self.blocks[0x1187])

    def set_schedule(self, gdes: int, blo: int, bup: int) -> None:
        self.blocks[0x1187] = encode_schedule(
            {"gdes_w": gdes, "blo_w": blo, "bup_w": bup})


def make_ownership_event_row(sequence: int, timestamp: str, event: str,
                             details: dict | None = None, *,
                             prev_hash: str = "0" * 64,
                             severity: str = "info",
                             monotonic_s: float = 0.0) -> dict:
    """Build one hash-chained owner event row matching EventLog semantics."""
    from ari_sofar.ems_controller import CONTROLLER_CONTRACT, VERSION
    base = {
        "contract": CONTROLLER_CONTRACT,
        "service_version": VERSION,
        "sequence": int(sequence),
        "timestamp": str(timestamp),
        "monotonic_s": round(float(monotonic_s), 6),
        "event": str(event),
        "severity": str(severity),
        "details": dict(details or {}),
        "prev_hash": str(prev_hash),
    }
    digest = hashlib.sha256(json.dumps(
        base, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("utf-8")).hexdigest()
    return {**base, "hash": digest}


class FakeOwnership:
    def __init__(self):
        self.holder: str | None = None
        self.mode: str | None = None
        self.history: list[tuple] = []
        self.fail_release = False
        self.ownership_history_empty = False
        self.lease_id: str | None = None
        self._lease_counter = 0
        self.ownership_history_anchor = make_ownership_event_row(
            1, "2000-01-01T00:00:00+00:00", "local_acquisition_started",
            {"source": "synthetic_anchor"}, prev_hash="0" * 64)
        self.ownership_event_rows: list[dict] = [
            dict(self.ownership_history_anchor)]

    def add_ownership_event(self, timestamp: str, event: str,
                            details: dict | None = None) -> None:
        if not self.ownership_event_rows:
            self.ownership_event_rows.append(
                dict(self.ownership_history_anchor))
        previous = self.ownership_event_rows[-1]
        self.ownership_event_rows.append(make_ownership_event_row(
            int(previous["sequence"]) + 1, timestamp, event, details,
            prev_hash=previous["hash"]))

    def ownership_events(self, *, limit: int = 1000,
                         after_sequence: int | None = None,
                         before_sequence: int | None = None,
                         newest_first: bool = True) -> dict:
        if self.ownership_history_empty:
            rows = []
        else:
            rows = [dict(row) for row in self.ownership_event_rows]
        if after_sequence is not None:
            rows = [row for row in rows
                    if int(row.get("sequence", 0)) > after_sequence]
        if before_sequence is not None:
            rows = [row for row in rows
                    if int(row.get("sequence", 0)) < before_sequence]
        if newest_first:
            rows.reverse()
            selected = rows[:max(1, int(limit))]
        else:
            selected = rows[-max(1, int(limit)):]
        return {
            "contract": "ari_sofar_local_acquisition_snapshot_v1",
            "read_only": True,
            "count": len(selected),
            "events": selected,
        }

    def ownership_status(self) -> dict:
        lease = None
        if self.holder is not None:
            lease = {
                "lease_id": self.lease_id,
                "mode": self.mode,
                "owner_id": self.holder,
                "write_authority": False,
            }
        return {"ownership": {
            "active": lease is not None,
            "lease": lease,
        }}

    def acquire(self, owner_id: str, *, ttl_s: float, reason: str) -> dict:
        if self.holder is not None and (
                self.holder != owner_id or self.mode != "autonomous_control"):
            self.history.append(("conflict", owner_id, self.holder, self.mode))
            raise SnapshotClientError(
                "Active acquisition ownership lease held by "
                f"{self.mode}:{self.holder}",
                category="ownership_conflict")
        if self.holder is None:
            self._lease_counter += 1
            self.lease_id = f"local-lease-{self._lease_counter}"
        self.holder = owner_id
        self.mode = "autonomous_control"
        self.history.append(("acquire", owner_id, ttl_s, reason))
        return {"request_status": "success", "ownership": {
            "lease": {"lease_id": self.lease_id, "mode": self.mode,
                      "owner_id": owner_id, "write_authority": False}}}

    def release(self, owner_id: str) -> dict:
        if self.fail_release:
            raise SnapshotClientError(
                "simulated release failure", category="ownership_release_failed")
        if self.holder is None:
            return {"request_status": "success",
                    "ownership": {"released": False}}
        if self.holder != owner_id:
            raise SnapshotClientError(
                "Cannot release another owner's lease",
                category="ownership_conflict")
        self.history.append(("release", owner_id))
        self.holder = None
        self.mode = None
        self.lease_id = None
        return {"request_status": "success", "ownership": {"released": True}}

    def close(self) -> None:
        pass


def _authorization_payload(*, gates: dict | None = None,
                           device_id: str = "inverter_home",
                           firmware: str = "V120005",
                           protocol_version: str = "01.36") -> dict:
    gate_values = {name: True for name in REQUIRED_COMMISSIONING_GATES}
    if gates:
        gate_values.update(gates)
    return {
        "schema": AUTONOMOUS_AUTHORIZATION_SCHEMA,
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "gateway_channel": "inverter_1",
        "slave_id": 1,
        "profile": "fixed_passive",
        "issued_at": "2026-12-01T00:00:00+00:00",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "restoration_allowed_modes": [0, 3],
        "scopes": [
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16, "require_blo_le_bup": True,
             "bounds": {"gdes_w": [-500, 400], "blo_w": [-200, 400],
                        "bup_w": [0, 400]}},
        ],
        "limits": {
            "soc_min_pct": 10, "soc_max_pct": 90,
            "battery_temp_min_c": 0, "battery_temp_max_c": 45,
            "max_charge_power_w": 400, "max_discharge_power_w": 400,
        },
        "commissioning_gate": gate_values,
        "max_commands": 32,
    }


def _feed_in_limit_scope(*, bounds: dict | None = None) -> dict:
    return {
        "kind": "feed_in_limit",
        "register_address": 0x1023,
        "width": 2,
        "function_code": 16,
        "bounds": (
            {"feed_in_limitation_mode": [0, 1],
             "feed_in_power_limit_w": [0, 500]}
            if bounds is None else bounds
        ),
    }


def _remote_power_block_scope(*, bounds: dict | None = None) -> dict:
    return {
        "kind": "remote_power_block",
        "register_address": 0x1105,
        "width": 5,
        "function_code": 16,
        "bounds": (
            {"active_export_limit_w": [0, 1000],
             "active_import_limit_w": [0, 1000],
             "reactive_power_setting": [-100, 100],
             "power_factor_setting": [-100, 100]}
            if bounds is None else bounds
        ),
    }


def _peak_shaving_thresholds_scope(*, bounds: dict | None = None) -> dict:
    return {
        "kind": "peak_shaving_thresholds",
        "register_address": 0x1130,
        "width": 4,
        "function_code": 16,
        "bounds": (
            {"threshold_1_w": [100, 65535],
             "threshold_2_w": [100, 65535]}
            if bounds is None else bounds
        ),
    }


def _write_auth_with_scopes(
        tmp_path: Path, scopes: list[dict], *, device_id: str = "inverter_home",
        firmware: str = "V120005", protocol_version: str = "01.36") -> Path:
    _write_controller_config(
        tmp_path, device_id=device_id, firmware=firmware,
        protocol_version=protocol_version)
    auth_path = tmp_path / "autonomous-authorization.json"
    payload = json.loads(auth_path.read_text())
    payload["scopes"] = scopes
    auth_path.write_text(json.dumps(payload))
    auth_path.chmod(0o600)
    return tmp_path / "controller.toml"


def _write_controller_config(tmp_path: Path, *, gates: dict | None = None,
                             api_enabled: bool = False,
                             device_id: str = "inverter_home",
                             firmware: str = "V120005",
                             protocol_version: str = "01.36",
                             max_writes_per_boot: int = 10,
                             restoration_write_reserve: int | None = None) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    read_token = tmp_path / "gateway.token"
    read_token.write_text("read-token")
    read_token.chmod(0o600)
    write_token = tmp_path / "autonomous-write.token"
    write_token.write_text("autonomous-write-token")
    write_token.chmod(0o600)
    ownership_token = tmp_path / "ownership.token"
    ownership_token.write_text("ownership-token")
    ownership_token.chmod(0o600)
    auth = tmp_path / "autonomous-authorization.json"
    auth.write_text(json.dumps(_authorization_payload(
        gates=gates, device_id=device_id, firmware=firmware,
        protocol_version=protocol_version)))
    auth.chmod(0o600)
    api_token = tmp_path / "api.token"
    api_token.write_text("api-token")
    api_token.chmod(0o600)
    config_token = tmp_path / "configuration.token"
    config_token.write_text("configuration-token")
    config_token.chmod(0o600)
    path = tmp_path / "controller.toml"
    path.write_text(f'''enabled = true
device_id = "{device_id}"
profile = "fixed_passive"
source = "gateway"
poll_interval_s = 1.0
freshness_max_age_s = 15.0
mask_refresh_s = 300.0
mask_max_age_s = 360.0
comm_backoff_s = [1.0, 2.0, 5.0, 10.0, 30.0]
state_persist_interval_s = 60.0
state_dir = "{tmp_path / 'state'}"

[desired]
mode = 3
gdes_w = 0
blo_w = 100
bup_w = 400
timeout_s = 0
timeout_action = 0

[gateway]
address = "127.0.0.1"
port = 18080
channel = "inverter_1"
slave_id = 1
token_file = "{read_token}"
use_tls = false
network_timeout_s = 4.0

[execution]
enabled = true
authorization_file = "{auth}"
write_token_file = "{write_token}"
ownership_address = "127.0.0.1"
ownership_port = 18082
ownership_token_file = "{ownership_token}"
ownership_ttl_s = 30.0
write_cooldown_s = 0.0
max_writes_per_boot = {max_writes_per_boot}
{"" if restoration_write_reserve is None else f"restoration_write_reserve = {restoration_write_reserve}"}
verify_interval_s = 1.0
startup_preflight_timeout_s = 10.0
communication_loss_limit = 3

[api]
enabled = {str(api_enabled).lower()}
bind_address = "127.0.0.1"
port = 18090
token_file = "{api_token}"
configuration_token_file = "{config_token}"

[event_log]
max_bytes = 1048576
max_files = 4
fsync = false
''', encoding="utf-8")
    return path


def _controller(tmp_path: Path, *, gateway: FakeAutonomousGateway | None = None,
                ownership: FakeOwnership | None = None,
                gates: dict | None = None, api_enabled: bool = False,
                device_id: str = "inverter_home",
                firmware: str = "V120005",
                protocol_version: str = "01.36",
                max_writes_per_boot: int = 10,
                restoration_write_reserve: int | None = None):
    gateway = gateway or FakeAutonomousGateway()
    ownership = ownership or FakeOwnership()
    config = load_controller_config(
        _write_controller_config(
            tmp_path, gates=gates, api_enabled=api_enabled,
            device_id=device_id, firmware=firmware,
            protocol_version=protocol_version,
            max_writes_per_boot=max_writes_per_boot,
            restoration_write_reserve=restoration_write_reserve))
    if config.api.enabled:
        config = replace(config, api=replace(config.api, port=0))
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    return controller, gateway, ownership, clock


def test_execution_authorization_and_commissioning_gates_fail_closed(tmp_path):
    example = load_controller_config(ROOT / "config.ems-controller.example.toml")
    assert example.execution.enabled is False
    assert example.public_dict()["shadow_only"] is True
    assert example.public_dict()["physical_write_capability"] is False

    # Incomplete execution configuration is rejected at load time.
    bad = tmp_path / "bad-missing.toml"
    bad.write_text((_write_controller_config(tmp_path / "x")).read_text().replace(
        'authorization_file = ', '# authorization_file = '))
    with pytest.raises(ControllerConfigError):
        load_controller_config(bad)

    # Unresolved commissioning gates explicitly lock execution and block writes.
    controller, gateway, ownership, _ = _controller(
        tmp_path / "gates",
        gates={"bms_alarm_bit28_resolved": False})
    try:
        status = controller.execution_status()
        assert status["enabled"] is True
        assert status["configured"] is False
        assert "bms_alarm_bit28_resolved" in \
            status["authorization"]["commissioning_blockers"]
        result = controller.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "commissioning_requirements_unresolved"
        assert any("bms_alarm_bit28_resolved" in item
                   for item in result["blockers"])
        assert gateway.write_attempts == []
        assert ownership.history == []
        assert controller.execution_status()["state"] == STATE_MONITORING
    finally:
        controller.close()

    # Owner-only auth permission and identity binding are enforced.
    controller2, gateway2, ownership2, _ = _controller(tmp_path / "perm")
    try:
        (tmp_path / "perm" / "autonomous-authorization.json").chmod(0o644)
        result = controller2.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "authorization_invalid"
        assert gateway2.write_attempts == []
        assert ownership2.history == []
    finally:
        controller2.close()

    # Wrong identity fails closed before any ownership acquisition/write.
    controller3, gateway3, ownership3, _ = _controller(tmp_path / "identity")
    try:
        auth3 = tmp_path / "identity" / "autonomous-authorization.json"
        data3 = json.loads(auth3.read_text())
        data3["device_id"] = "inverter_lab"
        auth3.write_text(json.dumps(data3))
        result = controller3.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "authorization_identity_mismatch"
        assert gateway3.write_attempts == []
        assert ownership3.history == []
    finally:
        controller3.close()

    # Local write token must be owner-only when the real gateway writer is
    # constructed; the synthetic injected writer is not used here.
    write_token = tmp_path / "tok" / "autonomous-write.token"
    controller4, gateway4, ownership4, _ = _controller(tmp_path / "tok")
    try:
        write_token.chmod(0o644)
        auth4 = load_autonomous_authorization(controller4.config)
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            AutonomousGatewayWriteClient(controller4.config, auth4)
        assert exc_info.value.category == "authorization_invalid"
        assert gateway4.write_attempts == []
        assert ownership4.history == []
    finally:
        controller4.close()


def test_inverter_lab_identity_authorization_budget_and_restoration_obligation(
        tmp_path):
    controller, gateway, ownership, _ = _controller(
        tmp_path / "labor", device_id="inverter_lab",
        firmware="V112351", protocol_version="01.08",
        max_writes_per_boot=4, restoration_write_reserve=1)
    try:
        assert controller.config.device_id == "inverter_lab"
        assert controller.config.execution.restoration_write_reserve == 1
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        execution = controller.execution_status()
        assert execution["state"] == STATE_ACTIVE
        assert execution["restoration_required"] is True
        assert execution["write_count_boot"] == 2
        assert execution["max_writes_per_boot"] == 4
        assert execution["restoration_write_reserve"] == 2
        assert [(addr, words) for addr, words in gateway.writes] == [
            (0x1110, [3]),
            (0x1187, encode_schedule(FIXED_PASSIVE)),
        ]
        original_doc = json.loads(
            (tmp_path / "labor" / "state" / "original-snapshot.json").read_text())
        assert original_doc["device_id"] == "inverter_lab"
        assert original_doc["original"]["mode"] == 0
        assert len(original_doc["capture_sha256"]) == 64

        # Reapplying Fixed Passive after a RAM-only schedule loss would need
        # one normal write, but the remaining two boot slots are reserved for
        # the captured restoration obligation; refuse without writing.
        gateway.set_schedule(0, 0, 0)
        gateway.blocks[0x0404] = [1]
        transition = controller.execution.supervise()
        assert transition["state"] == STATE_RECOVERING
        gateway.blocks[0x0404] = [2]
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT, blocked
        assert blocked["reason"] == "write_budget_reserved_for_restoration"
        assert blocked["write_count_boot"] == 2
        assert len(gateway.write_attempts) == 2

        # Explicit restoration still succeeds using the reserved slot.
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.mode() == 0
        assert controller.execution_status()["restoration_required"] is False
        assert controller.execution_status()["restoration_verified"] is True
        assert controller.execution_status()["write_count_boot"] <= 4
    finally:
        controller.close()

    # Labor identity is exact: ARI firmware/protocol in the authorization is
    # rejected before any ownership acquisition or write.
    wrong_dir = tmp_path / "labor-wrong-identity"
    _write_controller_config(
        wrong_dir, device_id="inverter_lab", firmware="V112351",
        protocol_version="01.08")
    auth = wrong_dir / "autonomous-authorization.json"
    payload = json.loads(auth.read_text())
    payload["firmware"] = "V120005"
    payload["protocol_version"] = "01.36"
    auth.write_text(json.dumps(payload))
    auth.chmod(0o600)
    config = load_controller_config(wrong_dir / "controller.toml")
    gateway2 = FakeAutonomousGateway()
    ownership2 = FakeOwnership()
    clock2 = FakeClock()
    controller2 = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway2, execution_writer=gateway2,
        execution_ownership=ownership2, clock=clock2.monotonic,
        wall_clock=clock2.wall)
    try:
        refused = controller2.start_ems()
        assert refused["request_status"] == "failure"
        assert refused["error_category"] == "authorization_identity_mismatch"
        assert gateway2.write_attempts == []
        assert ownership2.history == []
    finally:
        controller2.close()


def test_start_ems_change_only_original_snapshot_and_unchanged_supervision(tmp_path):
    controller, gateway, ownership, _ = _controller(tmp_path)
    try:
        result = controller.start_ems()
        assert result["request_status"] == "success", result
        execution = controller.execution_status()
        assert execution["state"] == STATE_ACTIVE
        assert execution["active_regulation"] is True
        assert execution["ownership"]["held"] is True
        assert ownership.holder.startswith("ems-autonomous:inverter_home:")
        assert ownership.mode == "autonomous_control"
        assert [(addr, words) for addr, words in gateway.writes] == [
            (0x1110, [3]),
            (0x1187, encode_schedule(FIXED_PASSIVE)),
        ]
        assert gateway.mode() == 3
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        # Fresh read after each command/verification.
        assert gateway.reads.count((0x1110, 1)) >= 2
        assert gateway.reads.count((0x1187, 6)) >= 2

        original_path = tmp_path / "state" / "original-snapshot.json"
        assert original_path.is_file()
        assert stat.S_IMODE(original_path.stat().st_mode) == 0o600
        original_doc = json.loads(original_path.read_text())
        assert original_doc["original"]["mode"] == 0
        assert original_doc["original"]["gdes_w"] == 0
        assert original_doc["original"]["blo_w"] == 0
        assert original_doc["original"]["bup_w"] == 0
        assert original_doc["original"]["timeout_s"] == 0
        assert original_doc["original"]["timeout_action"] == 0
        assert len(original_doc["capture_sha256"]) == 64
        original_hash = original_path.read_bytes()
        assert execution["restoration_required"] is True
        assert execution["original_snapshot"]["present"] is True

        # Unchanged supervision performs zero writes (no continuous rewriting).
        writes_before = len(gateway.writes)
        writes_attempted_before = len(gateway.write_attempts)
        status = controller.execution.supervise()
        assert status["state"] == STATE_ACTIVE
        assert len(gateway.writes) == writes_before
        assert len(gateway.write_attempts) == writes_attempted_before
        assert original_path.read_bytes() == original_hash
        assert controller.execution_status()["write_count_boot"] == 2
        events = [e["event"] for e in controller.events(limit=100)["events"]]
        assert "autonomous_ems_activated" in events
        assert "autonomous_command_verified" in events
        assert "autonomous_original_snapshot_persisted" in events
    finally:
        controller.close()
    # Ordinary close releases ownership but never restores the inverter.
    assert ownership.holder is None
    assert gateway.mode() == 3


def test_transfer_activate_failed_handover_then_no_intermediate_restoration(tmp_path):
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1110] = [3]
    gateway.set_schedule(0, 100, 400)
    ownership = FakeOwnership()
    ownership.holder = "operator-manual"
    ownership.mode = "manual_control"
    controller, gateway, ownership, _ = _controller(
        tmp_path, gateway=gateway, ownership=ownership)
    original = {
        "mode": 0, "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "timeout_s": 0, "timeout_action": 0,
        "raw_words": {"mode": [0],
                      "schedule": encode_schedule(
                          {"gdes_w": 0, "blo_w": 0, "bup_w": 0}),
                      "timeout": [0, 0]},
    }
    try:
        failed = controller.transfer_and_activate_ems({
            "desired": dict(FIXED_PASSIVE), "original_snapshot": original})
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "ownership_conflict"
        assert ownership.holder == "operator-manual"
        assert ownership.mode == "manual_control"
        assert gateway.write_attempts == []
        assert not (tmp_path / "state" / "original-snapshot.json").exists()
        assert controller.execution_status()["state"] == STATE_MONITORING

        # Owner releases manual lease; Transfer & Activate adopts the durable
        # restoration obligation and sees current settings already match.
        ownership.holder = None
        ownership.mode = None
        result = controller.transfer_and_activate_ems({
            "desired": dict(FIXED_PASSIVE), "original_snapshot": original})
        assert result["request_status"] == "success", result
        assert result["no_change"] is True
        assert result["changed"] is False
        assert gateway.write_attempts == []  # no intermediate restore/no rewrite
        execution = controller.execution_status()
        assert execution["state"] == STATE_ACTIVE
        assert execution["ownership"]["held"] is True
        assert execution["restoration_required"] is True
        snapshot_doc = json.loads(
            (tmp_path / "state" / "original-snapshot.json").read_text())
        assert snapshot_doc["original"]["mode"] == 0
        assert snapshot_doc["original"]["gdes_w"] == 0
        assert snapshot_doc["original"]["blo_w"] == 0
        assert snapshot_doc["original"]["bup_w"] == 0
        digest = snapshot_doc["capture_sha256"]

        # Pause suspends regulation without changing settings/restoration.
        paused = controller.pause_ems()
        assert paused["request_status"] == "success"
        assert controller.execution_status()["state"] == STATE_PAUSED
        assert ownership.holder is None
        assert gateway.mode() == 3
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert gateway.write_attempts == []
        # Manual Control handover leaves ownership available for Inverter Control.
        manual = controller.manual_control_ems()
        assert manual["request_status"] == "success"
        assert manual["manual_handover_ready"] is True
        assert controller.execution_status()["state"] == STATE_MANUAL_OWNERSHIP
        assert ownership.holder is None
        ownership.acquire("operator-manual", ttl_s=10.0,
                          reason="manual takeover test")
        assert ownership.holder == "operator-manual"
        assert json.loads(
            (tmp_path / "state" / "original-snapshot.json").read_text()
        )["capture_sha256"] == digest
    finally:
        ownership.holder = None
        controller.close()


def test_stop_restore_ordered_fresh_verification_and_failure_no_retry(tmp_path):
    controller, gateway, ownership, _ = _controller(tmp_path / "restore")
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert gateway.mode() == 3
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
        writes_before_restore = len(gateway.writes)
        result = controller.stop_and_restore_ems()
        assert result["request_status"] == "success", result
        restore_writes = gateway.writes[writes_before_restore:]
        # Ordered restoration: schedule block while Passive mode still 3,
        # then original mode 0.  Timeout/action is never written.
        assert [addr for addr, _ in restore_writes] == [0x1187, 0x1110]
        assert restore_writes[0][1] == encode_schedule(
            {"gdes_w": 0, "blo_w": 0, "bup_w": 0})
        assert restore_writes[1][1] == [0]
        assert all(addr != 0x1184 for addr, _ in gateway.writes)
        assert gateway.mode() == 0
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 0, "bup_w": 0}
        execution = controller.execution_status()
        assert execution["state"] == STATE_MONITORING
        assert execution["restoration_required"] is False
        assert execution["restoration_verified"] is True
        assert execution["ownership"]["held"] is False
        assert ownership.holder is None
        events = [e["event"] for e in controller.events(limit=100)["events"]]
        assert "autonomous_restoration_verified" in events
    finally:
        controller.close()

    # Readback mismatch during restoration enters explicit recovery, persists
    # the unresolved write, and never retries automatically.
    controller2, gateway2, ownership2, _ = _controller(tmp_path / "fail")
    try:
        assert controller2.start_ems()["request_status"] == "success"
        gateway2.write_mode = "readback_mismatch"
        failed = controller2.stop_and_restore_ems()
        assert failed["request_status"] == "failure"
        assert controller2.execution_status()["state"] == STATE_RECOVERY_REQUIRED
        assert controller2.execution_status()["unresolved_write"] is not None
        attempts = len(gateway2.write_attempts)
        assert attempts > 0
        # Subsequent supervision/pause/stop-restore must not retry writes.
        controller2.execution.supervise()
        controller2.pause_ems()
        controller2.stop_and_restore_ems()
        assert len(gateway2.write_attempts) == attempts
        reconcile = controller2.reconcile_ems({"confirm": True})
        assert reconcile["request_status"] == "success"
        assert reconcile["physical_transmission"] is False
        assert controller2.execution_status()["unresolved_write"] is None
        assert len(gateway2.write_attempts) == attempts
    finally:
        controller2.close()


def test_autonomous_supervision_restart_comm_loss_bms_and_external_change(tmp_path):
    controller, gateway, ownership, _ = _controller(tmp_path / "supervision")
    try:
        assert controller.start_ems()["request_status"] == "success"
        initial_writes = len(gateway.writes)
        # Unchanged tick: zero writes.
        controller.execution.supervise()
        assert len(gateway.write_attempts) == initial_writes

        # Inverter restart/state transition: schedule RAM lost, state not yet
        # on-grid -> recovering with no write; on-grid fresh preflight reapplies
        # change-only schedule once and verifies.
        gateway.set_schedule(0, 0, 0)
        gateway.blocks[0x0404] = [1]
        status = controller.execution.supervise()
        assert status["state"] == STATE_RECOVERING
        assert len(gateway.write_attempts) == initial_writes
        gateway.blocks[0x0404] = [2]
        status = controller.execution.supervise()
        assert status["state"] == STATE_ACTIVE
        assert gateway.write_attempts[-1][0] == 0x1187
        assert gateway.write_attempts[-1][1] == encode_schedule(FIXED_PASSIVE)
        assert len(gateway.writes) == initial_writes + 1
        events = [e["event"] for e in controller.events(limit=100)["events"]]
        assert "inverter_restart_or_state_transition_detected" in events
        assert "autonomous_recovery_verified" in events

        # Communication loss stops writes; recovery with unchanged readings
        # requires fresh verification and sends zero writes.
        writes_before_loss = len(gateway.attempts if hasattr(
            gateway, "attempts") else gateway.write_attempts)
        gateway.fail_read = True
        status = controller.execution.supervise()
        assert status["state"] == STATE_COMMUNICATION_LOST
        assert "autonomous_communication_lost" in [
            e["event"] for e in controller.events(limit=100)["events"]]
        assert len(gateway.write_attempts) == writes_before_loss
        gateway.fail_read = False
        status = controller.execution.supervise()
        assert status["state"] == STATE_ACTIVE
        assert len(gateway.write_attempts) == writes_before_loss
        assert "autonomous_communication_recovered" in [
            e["event"] for e in controller.events(limit=100)["events"]]

        # External operator change without operating-state transition: yield,
        # never overwrite; ownership released and original obligation kept.
        gateway.set_schedule(-10, 90, 350)
        writes_before_external = len(gateway.write_attempts)
        status = controller.execution.supervise()
        assert status["state"] == STATE_MANUAL_OWNERSHIP
        assert status["reason"] == "external_operator_change_detected"
        assert len(gateway.write_attempts) == writes_before_external
        assert ownership.holder is None
        assert status["restoration_required"] is True
        assert "external_operator_change_detected" in [
            e["event"] for e in controller.events(limit=100)["events"]]
    finally:
        controller.close()

    # BMS 0x9016 bit 12 / combined U32 bit 28 is the documented low-temperature
    # charging indication.  It is eligible only with clear protection words,
    # no unknown alarm bits, identified firmware, temperature above the 0 C
    # charging boundary and fresh positive dynamic/configured current limits.
    low_temperature_protection = {
        "bms_protection_0_raw": 0, "bms_protection_1_raw": 0,
        "bms_alarms_raw": 0x10000000}
    assert "bms_alarm_bit28_unresolved" not in bms_safety_blockers(
        low_temperature_protection)
    assert "bms_alarm_bits_unresolved" in bms_safety_blockers({
        **low_temperature_protection, "bms_alarms_raw": 0x30000000})
    assert "bms_protection_active" in bms_safety_blockers({
        **low_temperature_protection, "bms_protection_0_raw": 1})
    gateway_bms = FakeAutonomousGateway()
    gateway_bms.blocks[0x9016] = [4096, 0]
    gateway_bms.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 0, 0]
    controller_bms, gateway_bms, ownership_bms, _ = _controller(
        tmp_path / "bms", gateway=gateway_bms)
    try:
        started = controller_bms.start_ems()
        assert started["request_status"] == "success", started
        assert gateway_bms.mode() == 3
        assert gateway_bms.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert ownership_bms.holder is not None
    finally:
        controller_bms.close()

    blocker_cases = [
        ("protection", {0x900E: [70, 4000, 0, 70, 70, 99, 1, 0]},
         "bms_protection_active"),
        ("unknown-alarm", {0x9016: [4096 | 8192, 0]},
         "bms_alarm_bits_unresolved"),
        ("unknown-firmware", {0x900B: [0]},
         "bms_firmware_identification_missing"),
        ("cold", {0x0604: [4000, 0, 0, 0, 70, 99],
                  0x900E: [70, 4000, 0, 0, 70, 99, 0, 0]},
         "bms_cell_temperature_below_charging_minimum"),
        ("zero-limit", {0x0644: [0, 1333]},
         "battery_current_limit_missing_or_stale"),
        ("low-limit", {0x0644: [50, 1333]},
         "proposed_battery_current_exceeds_limit"),
    ]
    for name, overrides, expected in blocker_cases:
        gateway_blocked = FakeAutonomousGateway()
        gateway_blocked.blocks[0x9016] = [4096, 0]
        gateway_blocked.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 0, 0]
        gateway_blocked.blocks.update(overrides)
        controller_blocked, gateway_blocked, ownership_blocked, _ = _controller(
            tmp_path / f"bms-{name}", gateway=gateway_blocked)
        try:
            blocked = controller_blocked.start_ems()
            assert blocked["request_status"] == "failure", (name, blocked)
            assert blocked["error_category"] == "preflight_blocked", (
                name, blocked)
            assert expected in blocked["blockers"], (
                name, blocked["blockers"])
            assert gateway_blocked.write_attempts == [], name
            assert ownership_blocked.holder is None, name
        finally:
            controller_blocked.close()

    # Uncertain write outcome: persist unresolved state, no automatic retry.
    gateway_uncertain = FakeAutonomousGateway(write_mode="outcome_unknown")
    controller_u, gateway_u, ownership_u, _ = _controller(
        tmp_path / "uncertain", gateway=gateway_uncertain)
    try:
        failed = controller_u.start_ems()
        assert failed["request_status"] == "failure"
        execution = controller_u.execution_status()
        assert execution["state"] == STATE_RECOVERY_REQUIRED
        assert execution["unresolved_write"]["no_automatic_retry"] is True
        attempts = len(gateway_u.write_attempts)
        assert attempts == 1
        controller_u.execution.supervise()
        controller_u.pause_ems()
        controller_u.stop_and_restore_ems()
        assert len(gateway_u.write_attempts) == attempts
        reconciled = controller_u.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success"
        assert reconciled["physical_transmission"] is False
        assert len(gateway_u.write_attempts) == attempts
    finally:
        controller_u.close()


def test_controller_restart_recovery_preserves_original_no_automatic_restore(tmp_path):
    controller, gateway, ownership, clock = _controller(tmp_path / "restart")
    original_path = tmp_path / "restart" / "state" / "original-snapshot.json"
    try:
        assert controller.start_ems()["request_status"] == "success"
        digest = json.loads(original_path.read_text())["capture_sha256"]
        writes_after_start = len(gateway.writes)
        controller.close()
    except Exception:
        controller.close()
        raise
    # Ordinary close releases ownership, does not restore inverter settings.
    assert ownership.holder is None
    assert gateway.mode() == 3
    assert gateway.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
    assert len(gateway.writes) == writes_after_start

    # Crash/restart: state recovers with fresh preflight; original snapshot
    # remains immutable. Simulate RAM schedule loss while controller was down.
    gateway.set_schedule(0, 0, 0)
    ownership2 = FakeOwnership()
    config = controller.config
    controller2 = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership2, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        assert controller2.execution_status()["state"] == STATE_RECOVERING
        assert controller2.execution_status()["original_snapshot"]["digest"] == \
            digest
        recovered = controller2.execution.recover_on_start()
        assert recovered["state"] == STATE_ACTIVE
        assert gateway.mode() == 3
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert json.loads(original_path.read_text())["capture_sha256"] == digest
        assert controller2.execution_status()["restoration_required"] is True
        assert ownership2.holder is not None
    finally:
        controller2.close()


def test_execution_api_action_auth_and_manual_restoration_snapshot(tmp_path):
    controller, gateway, ownership, _ = _controller(
        tmp_path / "api", api_enabled=True)
    api = StatusApi(controller.config.api, controller).start()
    base = f"http://127.0.0.1:{api.port}"
    config_token = (tmp_path / "api" / "configuration.token").read_text()
    api_token = (tmp_path / "api" / "api.token").read_text()

    def http(path, *, method="GET", token=None, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(base + path, data=data, method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        status, payload = http("/v1/status", token=api_token)
        assert status == 200
        assert payload["execution"]["state"] == STATE_MONITORING
        assert payload["shadow_only"] is False
        # Action endpoints require the separate configuration token.
        status, _ = http("/v1/actions/start", method="POST",
                         token=api_token, payload={})
        assert status == 401
        status, started = http("/v1/actions/start", method="POST",
                               token=config_token, payload={})
        assert status == 200
        assert started["request_status"] == "success"
        assert started["execution"]["state"] == STATE_ACTIVE
        assert gateway.mode() == 3
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
        status, paused = http("/v1/actions/pause", method="POST",
                              token=config_token, payload={})
        assert status == 200
        assert paused["execution"]["state"] == STATE_PAUSED
        status, _ = http("/v1/actions/unknown", method="POST",
                         token=config_token, payload={})
        assert status == 404
    finally:
        api.stop()
        controller.close()

    # Manual session snapshot extraction preserves the original obligation
    # without mutating session state.
    manager = InteractiveControlManager(type("Runtime", (), {
        "queries": type("Queries", (), {
            "path": str(tmp_path / "history.sqlite")})(),
    })())
    session = {
        "session_id": "manual-session-1", "status": "active_preparation_only",
        "original": {"energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0,
                     "bup_w": 0, "timeout_s": 0, "timeout_action": 0},
        "current_verified": {"energy_storage_mode": 3, "gdes_w": 0,
                             "blo_w": 100, "bup_w": 400, "timeout_s": 0,
                             "timeout_action": 0},
        "restoration_plan": {"steps": [{"kind": "passive_schedule"}]},
    }
    manager._sessions["inverter_home"] = session
    snapshot = manager.manual_restoration_snapshot("inverter_home")
    assert snapshot["original_snapshot"]["mode"] == 0
    assert snapshot["original_snapshot"]["blo_w"] == 0
    assert snapshot["original_snapshot"]["raw_words"]["schedule"] == \
        encode_schedule({"gdes_w": 0, "blo_w": 0, "bup_w": 0})
    assert manager._sessions["inverter_home"] is session


def test_battery_limits_block_autonomous_start_without_writes(tmp_path):
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x0604] = [4000, 0, 0, 60, 70, 99]  # 60 C > 45 C limit
    controller, gateway, ownership, _ = _controller(
        tmp_path / "battery", gateway=gateway)
    try:
        result = controller.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "preflight_blocked"
        assert "battery_temperature_out_of_bounds" in result["blockers"]
        assert gateway.write_attempts == []
        assert ownership.holder is None
    finally:
        controller.close()


def test_viewer_proxy_execution_action_contract(tmp_path):
    from ari_sofar.web.ems_controller import (
        EmsControllerProxy, EmsControllerProxyError,
        EmsControllerViewConfig,
    )
    token = tmp_path / "config.token"
    token.write_text("config-token")
    token.chmod(0o600)

    class FakeClient:
        def __init__(self):
            self.calls = []

        def request(self, method, path, *, token_file, payload=None):
            self.calls.append((method, path, token_file, dict(payload or {})))
            return {
                "request_status": "success",
                "message": "ok",
                "execution": {"state": STATE_ACTIVE,
                              "physical_write_capability": True},
            }

    client = FakeClient()
    proxy = EmsControllerProxy(EmsControllerViewConfig(
        enabled=True, config_token_file=str(token)), client=client)
    result = proxy.execution_action("start", {})
    assert result["request_status"] == "success"
    assert result["action"] == "start"
    assert result["shadow_reference_only"] is True
    assert client.calls == [
        ("POST", "/v1/actions/start", str(token), {})]
    with pytest.raises(EmsControllerProxyError) as exc_info:
        proxy.execution_action("not-an-action", {})
    assert exc_info.value.category == "invalid_action"


def test_monitoring_manual_handover_is_non_physical_and_preserves_restoration(
        tmp_path):
    controller, gateway, ownership, _ = _controller(
        tmp_path / "monitor-handover")
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert controller.stop_and_restore_ems()["request_status"] == "success"
        status = controller.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert status["restoration_failed"] is False
        assert status["ownership"]["held"] is False
        assert ownership.holder is None
        assert status["actions"]["manual-control"] == {
            "available": True, "reason": None}
        original_path = (tmp_path / "monitor-handover" / "state" /
                         "original-snapshot.json")
        original_bytes = original_path.read_bytes()
        writes_before = list(gateway.write_attempts)
        result = controller.manual_control_ems()
        assert result["request_status"] == "success", result
        assert result["manual_handover_ready"] is True
        assert result["physical_transmission"] is False
        assert gateway.write_attempts == writes_before
        after = controller.execution_status()
        assert after["state"] == STATE_MANUAL_OWNERSHIP
        assert after["reason"] == "manual_control_handover_ready"
        assert after["ownership"]["held"] is False
        assert ownership.holder is None
        assert after["restoration_required"] is False
        assert after["restoration_verified"] is True
        assert after["restoration_failed"] is False
        assert original_path.read_bytes() == original_bytes
        events = [event for event in controller.events(limit=100)["events"]
                  if event["event"] == "autonomous_manual_handover_ready"]
        assert events
        assert events[-1]["details"]["physical_transmission"] is False
        assert events[-1]["details"]["ownership_released"] is True
    finally:
        controller.close()


def test_monitoring_manual_handover_blocked_by_recovery_and_conflict(
        tmp_path):
    controller, gateway, ownership, _ = _controller(
        tmp_path / "monitor-unresolved")
    try:
        unresolved = {
            "register_address": 0x1187,
            "register_hex": "0x1187",
            "register_width": 6,
            "expected_words": [0, 0, 0, 0, 0, 0],
            "pre_write_words": [0, 0, 0, 100, 0, 400],
            "request_id": "synthetic-monitoring-unresolved",
            "no_automatic_retry": True,
        }
        controller.execution._unresolved_write = dict(unresolved)
        controller.execution._state["unresolved_write"] = dict(unresolved)
        status = controller.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["actions"]["manual-control"]["available"] is False
        assert status["actions"]["manual-control"]["reason"] == (
            "recovery_required")
        blocked = controller.manual_control_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "recovery_required"
        assert "recovery_required" in blocked["blockers"]
        assert controller.execution_status()["state"] == STATE_MONITORING
        assert gateway.write_attempts == []
        assert ownership.holder is None
    finally:
        controller.close()

    controller2, gateway2, ownership2, _ = _controller(
        tmp_path / "monitor-restoration-failed")
    try:
        controller2.execution._record_restoration_failure_state(
            "synthetic_restoration_failure", "synthetic test")
        status = controller2.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["restoration_failed"] is True
        assert status["actions"]["manual-control"]["available"] is False
        assert status["actions"]["manual-control"]["reason"] == (
            "recovery_required")
        blocked = controller2.manual_control_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "recovery_required"
        assert "restoration_failed" in blocked["blockers"]
        assert controller2.execution_status()["state"] == STATE_MONITORING
        assert gateway2.write_attempts == []
        assert ownership2.holder is None
    finally:
        controller2.close()

    class OwnershipWithStatus(FakeOwnership):
        def ownership_status(self) -> dict:
            lease = None
            if self.holder is not None:
                lease = {
                    "mode": self.mode,
                    "owner_id": self.holder,
                    "write_authority": False,
                }
            return {"ownership": {
                "lease": lease,
                "local_acquisition_allowed": (
                    lease is None or self.mode == "local_acquisition"),
                "local_acquisition_paused_for_manual": (
                    self.mode == "manual_control"),
                "control_reservation_active": (
                    self.mode in (
                        "manual_control", "diagnostics_reserved")),
            }}

    ownership3 = OwnershipWithStatus()
    ownership3.holder = "operator-manual"
    ownership3.mode = "manual_control"
    controller3, gateway3, _, _ = _controller(
        tmp_path / "monitor-ownership-conflict", ownership=ownership3)
    try:
        status = controller3.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["actions"]["manual-control"]["available"] is False
        assert status["actions"]["manual-control"]["reason"] == (
            "ownership_conflict")
        blocked = controller3.manual_control_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "ownership_conflict"
        assert "ownership_conflict" in blocked["blockers"]
        assert controller3.execution_status()["state"] == STATE_MONITORING
        assert ownership3.holder == "operator-manual"
        assert ownership3.mode == "manual_control"
        assert gateway3.write_attempts == []
    finally:
        controller3.close()


def test_manual_control_action_availability_reflects_preconditions(tmp_path):
    controller, gateway, ownership, _ = _controller(tmp_path / "advertise")
    try:
        for state in (
                STATE_ACTIVE, STATE_PAUSED, STATE_RECOVERING,
                STATE_COMMUNICATION_LOST, STATE_MONITORING):
            controller.execution._state["state"] = state
            controller.execution._state["restoration_failed"] = False
            controller.execution._state["restoration_failure"] = None
            controller.execution._state["unresolved_write"] = None
            controller.execution._unresolved_write = None
            status = controller.execution_status()
            assert status["actions"]["manual-control"]["available"] is True, (
                state, status["actions"]["manual-control"])
            assert status["actions"]["manual-control"]["reason"] is None
        controller.execution._state["state"] = STATE_FAULT
        status = controller.execution_status()
        assert status["actions"]["manual-control"]["available"] is False
        blocked = controller.manual_control_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "recovery_required"
        assert "state_fault" in blocked["blockers"]
        assert controller.execution_status()["state"] == STATE_FAULT
        assert gateway.write_attempts == []
        assert ownership.holder is None
    finally:
        controller.close()


def test_feed_in_limit_scope_parses_and_two_scope_grants_remain_unchanged(
        tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = _authorization_payload()["scopes"]
    base_config = load_controller_config(
        _write_auth_with_scopes(tmp_path / "base", list(base_scopes)))
    base_auth = load_autonomous_authorization(base_config, now=now)
    assert base_auth["scopes"] == base_scopes
    assert [scope["kind"] for scope in base_auth["scopes"]] == [
        "operating_mode", "passive_schedule"]

    extended_scopes = list(base_scopes) + [_feed_in_limit_scope()]
    extended_config = load_controller_config(
        _write_auth_with_scopes(tmp_path / "extended", extended_scopes))
    extended_auth = load_autonomous_authorization(extended_config, now=now)
    assert [scope["kind"] for scope in extended_auth["scopes"]] == [
        "operating_mode", "passive_schedule", "feed_in_limit"]
    assert extended_auth["scopes"][2] == {
        "kind": "feed_in_limit",
        "register_address": 0x1023,
        "width": 2,
        "function_code": 16,
        "bounds": {
            "feed_in_limitation_mode": [0, 1],
            "feed_in_power_limit_w": [0, 500],
        },
    }
    manager = object.__new__(AutonomousExecutionManager)
    assert manager._authorization_scope(
        extended_auth, 0x1023) == extended_auth["scopes"][2]


@pytest.mark.parametrize("bounds", [
    {"feed_in_limitation_mode": [0, 2],
     "feed_in_power_limit_w": [0, 500]},
    {"feed_in_limitation_mode": [0, 3],
     "feed_in_power_limit_w": [0, 500]},
    {"feed_in_limitation_mode": [2, 3],
     "feed_in_power_limit_w": [0, 500]},
    {"feed_in_limitation_mode": [0, 1],
     "feed_in_power_limit_w": [-100, 500]},
    {"feed_in_limitation_mode": [0, 1],
     "feed_in_power_limit_w": [0, 600]},
    {"feed_in_limitation_mode": [0, 1],
     "feed_in_power_limit_w": [0, 150]},
    {"feed_in_limitation_mode": [0, 1],
     "feed_in_power_limit_w": [50, 500]},
    {"feed_in_limitation_mode": [0, 1]},
    {"feed_in_limitation_mode": [0, 1],
     "feed_in_power_limit_w": [0, 500], "extra": [0, 1]},
    {"feed_in_limitation_mode": [0, 1],
     "feed_in_power_limit_w": [0, 500.0]},
    {"feed_in_limitation_mode": [0, 1],
     "feed_in_power_limit_w": [False, 500]},
    {"feed_in_limitation_mode": [0, 1],
     "feed_in_power_limit_w": [0]},
    None,
    "not-a-mapping",
])
def test_feed_in_limit_scope_rejects_invalid_bounds(tmp_path, bounds):
    scope = _feed_in_limit_scope()
    scope["bounds"] = bounds
    config = load_controller_config(_write_auth_with_scopes(
        tmp_path, list(_authorization_payload()["scopes"]) + [scope]))
    with pytest.raises(AutonomousAuthorizationError) as exc_info:
        load_autonomous_authorization(
            config, now=datetime(2026, 12, 30, tzinfo=timezone.utc))
    assert exc_info.value.category == "authorization_scope_mismatch"


@pytest.mark.parametrize("override", [
    {"register_address": 0x1024},
    {"width": 1},
    {"function_code": 6},
])
def test_feed_in_limit_scope_rejects_wrong_register_shape(
        tmp_path, override):
    scope = _feed_in_limit_scope()
    scope.update(override)
    config = load_controller_config(_write_auth_with_scopes(
        tmp_path, list(_authorization_payload()["scopes"]) + [scope]))
    with pytest.raises(AutonomousAuthorizationError) as exc_info:
        load_autonomous_authorization(
            config, now=datetime(2026, 12, 30, tzinfo=timezone.utc))
    assert exc_info.value.category == "authorization_scope_mismatch"


def test_authorization_rejects_unknown_scope_shape_and_duplicates(tmp_path):
    base = _authorization_payload()["scopes"]
    mode, schedule = base
    unknown = {"kind": "unknown_scope", "register_address": 0x1023,
               "width": 2, "function_code": 16}
    cases = [
        ("empty", [], "authorization_invalid"),
        ("one", [mode], "authorization_invalid"),
        ("six", base + [_feed_in_limit_scope(),
                        _remote_power_block_scope(),
                        _peak_shaving_thresholds_scope(),
                        _remote_power_block_scope()],
         "authorization_invalid"),
        ("missing-schedule", [mode, _feed_in_limit_scope()],
         "authorization_invalid"),
        ("unknown-2", [mode, unknown], "authorization_scope_mismatch"),
        ("unknown-3", base + [unknown],
         "authorization_scope_mismatch"),
        ("duplicate-mode", [mode, mode],
         "authorization_scope_mismatch"),
        ("duplicate-schedule-3", base + [schedule],
         "authorization_scope_mismatch"),
        ("duplicate-feed-3", [mode, _feed_in_limit_scope(),
                              _feed_in_limit_scope()],
         "authorization_scope_mismatch"),
        ("duplicate-remote-4", base + [_remote_power_block_scope(),
                                       _remote_power_block_scope()],
         "authorization_scope_mismatch"),
        ("duplicate-peak-5", base + [_feed_in_limit_scope(),
                                     _peak_shaving_thresholds_scope(),
                                     _peak_shaving_thresholds_scope()],
         "authorization_scope_mismatch"),
    ]
    for name, scopes, category in cases:
        config = load_controller_config(
            _write_auth_with_scopes(tmp_path / name, scopes))
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_autonomous_authorization(
                config, now=datetime(2026, 12, 30, tzinfo=timezone.utc))
        assert exc_info.value.category == category, name


def test_operating_mode_scope_allows_optional_mode_4(tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_authorization_payload()["scopes"])

    def config_with_mode_values(name: str, values: list[int]):
        scopes = [dict(base_scopes[0], allowed_values=values)] + \
            list(base_scopes[1:])
        return load_controller_config(_write_auth_with_scopes(
            tmp_path / name, scopes))

    for name, values, expected in (
            ("mode-0-3", [0, 3], [0, 3]),
            ("mode-0-3-4", [0, 3, 4], [0, 3, 4]),
            ("mode-unsorted", [4, 3, 0], [0, 3, 4])):
        auth = load_autonomous_authorization(
            config_with_mode_values(name, values), now=now)
        mode_scope = auth["scopes"][0]
        assert mode_scope["kind"] == "operating_mode"
        assert mode_scope["allowed_values"] == expected
        assert _scope_words_valid(mode_scope, [3]) is True
        assert _scope_words_valid(mode_scope, [4]) is \
            (4 in expected)
        assert _scope_words_valid(mode_scope, [5]) is False

    for index, values in enumerate((
            [0, 4], [3, 4], [0, 3, 4, 5], [0, 3, 4, 0], [0],
            [0, 3, True], "not-a-list")):
        config = config_with_mode_values(f"invalid-{index}", values)
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_autonomous_authorization(config, now=now)
        assert exc_info.value.category == "authorization_scope_mismatch"


def test_scope_words_valid_feed_in_limit_bounds_and_existing_scopes():
    scope = _feed_in_limit_scope()
    for words in ([0, 0], [0, 5], [1, 0], [1, 1], [1, 5]):
        assert _scope_words_valid(scope, words) is True, words
    for words in ([2, 0], [3, 0], [1, -100], [1, 150], [1, 600],
                  [1, 6], [0, 65535], [0], [0, 0, 0], [True, 0]):
        assert _scope_words_valid(scope, words) is False, words
    narrow = _feed_in_limit_scope(bounds={
        "feed_in_limitation_mode": [0, 1],
        "feed_in_power_limit_w": [0, 100],
    })
    assert _scope_words_valid(narrow, [1, 1]) is True
    assert _scope_words_valid(narrow, [1, 2]) is False
    mode_scope, schedule_scope = _authorization_payload()["scopes"]
    assert _scope_words_valid(mode_scope, [3]) is True
    assert _scope_words_valid(mode_scope, [4]) is False
    schedule_words = encode_schedule(
        {"gdes_w": 0, "blo_w": 100, "bup_w": 400})
    assert _scope_words_valid(schedule_scope, schedule_words) is True
    assert _scope_words_valid(schedule_scope, [0, 0, 0, 500, 0, 400]) is False


def test_write_words_feed_in_limit_mapping_and_scope_checks(tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_authorization_payload()["scopes"])
    base_config = load_controller_config(
        _write_auth_with_scopes(tmp_path / "base", base_scopes))
    base_auth = load_autonomous_authorization(base_config, now=now)
    base_writer = AutonomousGatewayWriteClient(base_config, base_auth)
    assert base_writer.write_words(
        0x1023, [1, 1])["error_category"] == "scope_not_allowed"
    assert base_writer.write_words(
        0x1105, [0, 0, 0, 0, 0])["error_category"] == "scope_not_allowed"
    assert base_writer.write_words(
        0x1110, [3])["error_category"] == "command_ownership_required"
    assert base_writer.write_words(
        0x1187, encode_schedule(
            {"gdes_w": 0, "blo_w": 100, "bup_w": 400})
    )["error_category"] == "command_ownership_required"

    extended_config = load_controller_config(_write_auth_with_scopes(
        tmp_path / "extended",
        base_scopes + [_feed_in_limit_scope()]))
    extended_auth = load_autonomous_authorization(extended_config, now=now)
    extended_writer = AutonomousGatewayWriteClient(
        extended_config, extended_auth)
    for words in ([0, 0], [1, 0], [1, 1], [1, 5]):
        assert extended_writer.write_words(
            0x1023, words)["error_category"] == "command_ownership_required"
    for words in ([2, 0], [3, 0], [1, 6], [1, 150], [1, 600]):
        assert extended_writer.write_words(
            0x1023, words)["error_category"] == "value_not_allowed"
    assert extended_writer.write_words(
        0x1023, [1])["error_category"] == "scope_not_allowed"


def test_write_client_refreshes_scopes_when_authorization_digest_changes(
        tmp_path, monkeypatch):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_authorization_payload()["scopes"])
    config = load_controller_config(
        _write_auth_with_scopes(tmp_path, base_scopes))
    auth1 = load_autonomous_authorization(config, now=now)
    writer = AutonomousGatewayWriteClient(config, auth1)
    assert writer.authorization_refresh_count == 1
    assert writer.refresh_authorization(auth1) is False
    assert writer.authorization_refresh_count == 1
    assert writer.write_words(
        0x1105, [6, 1000, 1000, 0, 95]
    )["error_category"] == "scope_not_allowed"

    auth_path = tmp_path / "autonomous-authorization.json"
    data = json.loads(auth_path.read_text())
    data["scopes"].append(_remote_power_block_scope())
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    auth2 = load_autonomous_authorization(config, now=now)
    assert auth2["authorization_sha256"] != auth1["authorization_sha256"]
    assert writer.refresh_authorization(auth2) is True
    assert writer.authorization_refresh_count == 2
    assert writer.refresh_authorization(auth2) is False
    assert writer.authorization_refresh_count == 2

    writer._ownership = {
        "lease_id": "lease-1", "owner_id": "owner-1",
        "mode": "autonomous_control"}
    calls = []

    class FakeResponse:
        status = 200

        def __init__(self, payload):
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self, limit=-1):
            return self._raw

    class FakeConnection:
        def __init__(self, host, port, *args, **kwargs):
            self.payload = None

        def request(self, method, path, body=None, headers=None):
            self.payload = json.loads(body.decode("utf-8"))
            calls.append((method, path, dict(self.payload), dict(headers or {})))

        def getresponse(self):
            payload = self.payload
            return FakeResponse({
                "request_status": "success",
                "protocol": "ari-rtu-gateway/1",
                "request_id": payload["request_id"],
                "operation": "write",
                "function_code": 16,
                "register_address": payload["register_address"],
                "quantity": payload["quantity"],
                "words": payload["words"],
                "write_acknowledged": True,
                "physical_transmission": True,
                "readback_raw_words": payload["words"],
            })

        def close(self):
            pass

    monkeypatch.setattr(
        execution_module.http.client, "HTTPConnection", FakeConnection)
    result = writer.write_words(
        0x1105, [6, 1000, 1000, 0, 95], request_id="req-1", nonce="n-1")
    assert result["request_status"] == "success", result
    assert result["readback_raw_words"] == [6, 1000, 1000, 0, 95]
    assert calls and calls[0][0] == "POST"
    assert calls[0][2]["register_address"] == 0x1105
    assert calls[0][2]["words"] == [6, 1000, 1000, 0, 95]
    assert writer.write_words(
        0x1105, [6, 1000, 1000, 0, 79]
    )["error_category"] == "value_not_allowed"
    assert writer.write_words(
        0x1110, [3])["request_status"] == "success"

    data["scopes"] = [
        scope for scope in data["scopes"]
        if scope["kind"] != "remote_power_block"]
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    auth3 = load_autonomous_authorization(config, now=now)
    assert writer.refresh_authorization(auth3) is True
    assert writer.authorization_refresh_count == 3
    assert writer.write_words(
        0x1105, [6, 1000, 1000, 0, 95]
    )["error_category"] == "scope_not_allowed"
    assert writer.write_words(
        0x1110, [3])["request_status"] == "success"

    class FakeWriter:
        def __init__(self):
            self.authorizations = []

        def refresh_authorization(self, authorization):
            self.authorizations.append(authorization["authorization_sha256"])
            return True

    manager = object.__new__(AutonomousExecutionManager)
    manager.config = config
    manager.wall_clock = lambda: now
    fake_writer = FakeWriter()
    manager._writer = fake_writer
    fresh = manager._ensure_authorization()
    assert fresh["authorization_sha256"] == auth3["authorization_sha256"]
    assert fake_writer.authorizations == [auth3["authorization_sha256"]]


def _feed_in_controller(tmp_path: Path, *, include_scope: bool = True):
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1023] = [0, 0]
    ownership = FakeOwnership()
    scopes = list(_authorization_payload()["scopes"])
    if include_scope:
        scopes.append(_feed_in_limit_scope())
    config = load_controller_config(
        _write_auth_with_scopes(tmp_path, scopes))
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    return controller, gateway, ownership, clock


def test_labor_does_not_inherit_ari_passive_feed_in_or_pf_applicability(tmp_path):
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1023] = [0, 0]
    gateway.blocks[0x1105] = [0, 1000, 1000, 0, 100]
    ownership = FakeOwnership()
    scopes = list(_authorization_payload(
        device_id="inverter_lab", firmware="V112351",
        protocol_version="01.08")["scopes"])
    scopes.extend([
        _feed_in_limit_scope(), _remote_power_block_scope(),
        _peak_shaving_thresholds_scope()])
    config = load_controller_config(_write_auth_with_scopes(
        tmp_path, scopes, device_id="inverter_lab", firmware="V112351",
        protocol_version="01.08"))
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert gateway.mode() == 3
        status = controller.execution_status()
        for action in ("apply-feed-in-limit", "apply-power-factor"):
            entry = status["actions"][action]
            assert entry["available"] is False
            assert entry["reason"] == "operating_mode_applicability_not_verified"
        attempts_before = len(gateway.write_attempts)
        feed = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert feed["error_category"] == "operating_mode_applicability_not_verified"
        pf = controller.apply_power_factor_ems({"power_factor": 0.95})
        assert pf["error_category"] == "operating_mode_applicability_not_verified"
        assert len(gateway.write_attempts) == attempts_before
        # Peak threshold apply is also blocked in the Fixed Passive active mode.
        peak = controller.apply_peak_shaving_thresholds_ems(
            {"threshold_1_w": 150, "threshold_2_w": 250})
        assert peak["error_category"] == (
            "peak_shaving_thresholds_require_self_use_mode_order")
        assert len(gateway.write_attempts) == attempts_before
    finally:
        controller.close()


def test_feed_in_limit_validation_scope_gating_and_explicit_restore(tmp_path):
    controller, gateway, _ownership, _ = _feed_in_controller(
        tmp_path / "missing-scope", include_scope=False)
    try:
        assert controller.start_ems()["request_status"] == "success"
        status = controller.execution_status()
        assert "apply-feed-in-limit" in status["actions"]
        assert "restore-feed-in-limit" in status["actions"]
        assert status["actions"]["apply-feed-in-limit"]["available"] is False
        assert status["actions"]["apply-feed-in-limit"]["reason"] == \
            "feed_in_limit_scope_missing"
        assert "feed_in_limit_scope_missing" in \
            status["actions"]["apply-feed-in-limit"]["blockers"]
        attempts_before = len(gateway.write_attempts)
        blocked = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "feed_in_limit_scope_missing"
        assert len(gateway.write_attempts) == attempts_before
    finally:
        controller.close()

    controller, gateway, _ownership, _ = _feed_in_controller(
        tmp_path / "main")
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = tmp_path / "main" / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()
        original_digest = controller.execution_status()[
            "original_snapshot"]["digest"]
        attempts_before = len(gateway.write_attempts)
        for payload in (
                {"mode": 1, "power_w": 150},
                {"mode": 1, "power_w": 600},
                {"mode": 2, "power_w": 100}):
            invalid = controller.apply_feed_in_limit_ems(payload)
            assert invalid["request_status"] == "failure"
            assert invalid["error_category"] == \
                "feed_in_limit_value_not_allowed"
        assert len(gateway.write_attempts) == attempts_before
        status = controller.execution_status()
        assert status["actions"]["apply-feed-in-limit"]["available"] is True

        gateway.blocks[0x0404] = [1]
        blocked = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert blocked["error_category"] == "preflight_blocked"
        assert "inverter_not_on_grid_operating_state_2" in blocked["blockers"]
        assert len(gateway.write_attempts) == attempts_before
        gateway.blocks[0x0404] = [2]

        controller.execution._ownership_lease_valid_for_active = \
            lambda: (False, "lease_lost")
        blocked = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert blocked["error_category"] == "ownership_conflict"
        assert "lease_lost" in blocked["blockers"]
        assert len(gateway.write_attempts) == attempts_before
        del controller.execution._ownership_lease_valid_for_active

        applied = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert applied["request_status"] == "success", applied
        assert applied["raw_words"] == [1, 1]
        assert gateway.writes[-1] == (0x1023, [1, 1])
        status = controller.execution_status()
        assert status["feed_in_limit_restoration_required"] is True
        assert status["feed_in_limit_restoration_verified"] is False
        assert status["feed_in_limit_restoration"]["raw_words"] == [0, 0]
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["original_snapshot"]["digest"] == original_digest
        assert snapshot_path.read_bytes() == original_bytes
        assert status["actions"]["apply-feed-in-limit"]["available"] is False
        assert status["actions"]["apply-feed-in-limit"]["reason"] == \
            "feed_in_limit_restoration_required"
        assert status["actions"]["restore-feed-in-limit"]["available"] is True

        attempts_before = len(gateway.write_attempts)
        second = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 200})
        assert second["error_category"] == \
            "feed_in_limit_restoration_required"
        assert len(gateway.write_attempts) == attempts_before

        restored = controller.restore_feed_in_limit_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1023] == [0, 0]
        assert gateway.writes[-1] == (0x1023, [0, 0])
        status = controller.execution_status()
        assert status["feed_in_limit_restoration_required"] is False
        assert status["feed_in_limit_restoration_verified"] is True
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["original_snapshot"]["digest"] == original_digest
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_feed_in_limit_readback_mismatch_unresolved_no_retry(tmp_path):
    controller, gateway, _ownership, _ = _feed_in_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = tmp_path / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()
        gateway.write_mode = "readback_mismatch"
        attempts_before = len(gateway.write_attempts)
        failed = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "readback_mismatch"
        assert len(gateway.write_attempts) == attempts_before + 1
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["unresolved_write"]["register_address"] == 0x1023
        assert status["unresolved_write"]["expected_words"] == [1, 1]
        assert status["unresolved_write"]["pre_write_words"] == [0, 0]
        assert status["feed_in_limit_restoration_required"] is True
        assert status["restoration_required"] is True
        assert snapshot_path.read_bytes() == original_bytes

        controller.execution.supervise()
        assert controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})["error_category"] == \
            "recovery_required"
        assert controller.restore_feed_in_limit_ems()["error_category"] == \
            "recovery_required"
        assert len(gateway.write_attempts) == attempts_before + 1

        reconciled = controller.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success"
        assert controller.execution_status()["unresolved_write"] is None
        assert len(gateway.write_attempts) == attempts_before + 1
        gateway.write_mode = None
        restored = controller.restore_feed_in_limit_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1023] == [0, 0]
        status = controller.execution_status()
        assert status["restoration_required"] is True
        assert status["feed_in_limit_restoration_required"] is False
        assert status["feed_in_limit_restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


class _FeedInReadWrapper:
    """Synthetic reader that can hide/fail 0x1023 while delegating reads."""

    def __init__(self, gateway: FakeAutonomousGateway, *,
                 fail_feed_in: bool = False):
        self.gateway = gateway
        self.fail_feed_in = fail_feed_in
        self.feed_in_reads: list[tuple[int, int]] = []
        self.reset_count = 0

    def read(self, address: int, count: int) -> ReadOutcome:
        if address == 0x1023:
            self.feed_in_reads.append((address, count))
            if self.fail_feed_in:
                return ReadOutcome(
                    False, None, "read_not_available",
                    "synthetic feed-in direct/readback failure",
                    retryable_communication_error=True)
        return self.gateway.read(address, count)

    def reset_connection(self) -> None:
        self.reset_count += 1


def _feed_in_split_controller(
        tmp_path: Path, *, direct_reader: _FeedInReadWrapper,
        readiness_reader: _FeedInReadWrapper,
        gateway: FakeAutonomousGateway | None = None):
    gateway = gateway or FakeAutonomousGateway()
    gateway.blocks[0x1023] = [0, 0]
    ownership = FakeOwnership()
    scopes = list(_authorization_payload()["scopes"]) + [
        _feed_in_limit_scope()]
    config = load_controller_config(
        _write_auth_with_scopes(tmp_path, scopes))
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership,
        execution_transaction_reader=direct_reader,
        execution_readiness_reader=readiness_reader,
        clock=clock.monotonic, wall_clock=clock.wall)
    return controller, gateway, ownership, clock


def test_remote_power_block_scope_parses_and_validates(tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_authorization_payload()["scopes"])
    remote_scope = _remote_power_block_scope()

    for name, extra_scopes in (
            ("remote-three", [remote_scope]),
            ("remote-four", [_feed_in_limit_scope(), remote_scope])):
        config = load_controller_config(_write_auth_with_scopes(
            tmp_path / name, base_scopes + extra_scopes))
        auth = load_autonomous_authorization(config, now=now)
        expected_kinds = ["operating_mode", "passive_schedule"] + [
            scope["kind"] for scope in extra_scopes]
        assert [scope["kind"] for scope in auth["scopes"]] == expected_kinds
        parsed = [scope for scope in auth["scopes"]
                  if scope["kind"] == "remote_power_block"]
        assert parsed == [remote_scope]
        manager = object.__new__(AutonomousExecutionManager)
        assert manager._authorization_scope(auth, 0x1105) == remote_scope

    with_flags = _remote_power_block_scope(bounds={
        **remote_scope["bounds"], "power_control_flags": [0, 7]})
    config = load_controller_config(_write_auth_with_scopes(
        tmp_path / "remote-flags-bound", base_scopes + [with_flags]))
    auth = load_autonomous_authorization(config, now=now)
    assert auth["scopes"][2] == with_flags

    invalid_bounds = [
        {**remote_scope["bounds"], "active_export_limit_w": [0, 1001]},
        {**remote_scope["bounds"], "active_export_limit_w": [-1, 1000]},
        {**remote_scope["bounds"], "active_import_limit_w": [0, 1001]},
        {**remote_scope["bounds"], "reactive_power_setting": [-101, 100]},
        {**remote_scope["bounds"], "reactive_power_setting": [-100, 101]},
        {**remote_scope["bounds"], "power_factor_setting": [-101, 100]},
        {**remote_scope["bounds"], "power_factor_setting": [-100, 101]},
        {**remote_scope["bounds"], "power_control_flags": [0, 8]},
        {k: v for k, v in remote_scope["bounds"].items()
         if k != "power_factor_setting"},
        {**remote_scope["bounds"], "extra": [0, 1]},
        {**remote_scope["bounds"], "active_export_limit_w": [1000, 0]},
        {**remote_scope["bounds"], "active_export_limit_w": [0, 500.0]},
        {**remote_scope["bounds"], "active_export_limit_w": [False, 500]},
        {**remote_scope["bounds"], "active_export_limit_w": [0]},
        None,
        "not-a-mapping",
    ]
    for index, bounds in enumerate(invalid_bounds):
        scope = dict(remote_scope, bounds=bounds)
        config = load_controller_config(_write_auth_with_scopes(
            tmp_path / f"remote-bounds-{index}",
            base_scopes + [scope]))
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_autonomous_authorization(config, now=now)
        assert exc_info.value.category == "authorization_scope_mismatch"

    for override in ({"register_address": 0x1106}, {"width": 1},
                     {"function_code": 6}):
        scope = dict(remote_scope, **override)
        config = load_controller_config(_write_auth_with_scopes(
            tmp_path / f"shape-{next(iter(override))}",
            base_scopes + [scope]))
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_autonomous_authorization(config, now=now)
        assert exc_info.value.category == "authorization_scope_mismatch"


def test_scope_words_valid_remote_power_block_bounds_and_modes():
    scope = _remote_power_block_scope()
    for words in (
            [0, 1000, 1000, 0, 100],
            [1, 900, 1000, 0, 100],
            [2, 1000, 1000, 0xFFF6, 100],
            [6, 1000, 1000, 0, 98],
            [6, 1000, 1000, 0, 0xFF9C],
            [2, 1000, 1000, 0x0000, 100]):
        assert _scope_words_valid(scope, words) is True, words
    for words in (
            [8, 1000, 1000, 0, 100],
            [4, 1000, 1000, 0, 100],
            [16, 1000, 1000, 0, 100],
            [6, 1000, 1000, 0xFFF6, 98],
            [2, 1000, 1000, 0xFFF6, 98],
            [1, 900, 1000, 0xFFF6, 100],
            [6, 1000, 1000, 0, 79],
            [6, 1000, 1000, 0, 0xFFB1],
            [6, 1000, 1000, 0, 0],
            [2, 1000, 1000, 101, 100],
            [2, 1000, 1000, 0xFF9B, 100],
            [2, 1001, 1000, 0, 100],
            [2, 1000, 1000, 0, 101],
            [2, 1000, 1000, 0, 0xFF9B],
            [2, 1000, 1000, 0, 100, 0],
            [2, 1000, 1000, True, 100],
            [2, 1000, 1000, -1, 100]):
        assert _scope_words_valid(scope, words) is False, words
    narrow = _remote_power_block_scope(bounds={
        "active_export_limit_w": [900, 950],
        "active_import_limit_w": [900, 1000],
        "reactive_power_setting": [-20, 20],
        "power_factor_setting": [90, 100]})
    assert _scope_words_valid(narrow, [1, 925, 950, 0, 100]) is True
    assert _scope_words_valid(narrow, [1, 899, 950, 0, 100]) is False
    assert _scope_words_valid(narrow, [1, 925, 899, 0, 100]) is False
    assert _scope_words_valid(narrow, [2, 925, 950, 21, 100]) is False
    assert _scope_words_valid(narrow, [6, 925, 950, 0, 89]) is False


def test_write_words_remote_power_block_mapping_and_scope_checks(tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_authorization_payload()["scopes"])
    base_config = load_controller_config(
        _write_auth_with_scopes(tmp_path / "base", base_scopes))
    base_auth = load_autonomous_authorization(base_config, now=now)
    base_writer = AutonomousGatewayWriteClient(base_config, base_auth)
    assert base_writer.write_words(
        0x1105, [0, 1000, 1000, 0, 100]
    )["error_category"] == "scope_not_allowed"

    extended_config = load_controller_config(_write_auth_with_scopes(
        tmp_path / "extended",
        base_scopes + [_remote_power_block_scope()]))
    extended_auth = load_autonomous_authorization(extended_config, now=now)
    extended_writer = AutonomousGatewayWriteClient(
        extended_config, extended_auth)
    for words in (
            [0, 1000, 1000, 0, 100],
            [2, 1000, 1000, 0xFFF6, 100],
            [6, 1000, 1000, 0, 98]):
        assert extended_writer.write_words(
            0x1105, words)["error_category"] == "command_ownership_required"
    for words in (
            [8, 1000, 1000, 0, 100],
            [4, 1000, 1000, 0, 100],
            [6, 1000, 1000, 0, 79],
            [2, 1000, 1001, 0, 100],
            [2, 1000, 1000, 0xFFF6, 98]):
        assert extended_writer.write_words(
            0x1105, words)["error_category"] == "value_not_allowed"
    for words in ([0, 1000, 1000, 0], [0, 1000, 1000, 0, 100, 0]):
        assert extended_writer.write_words(
            0x1105, words)["error_category"] == "scope_not_allowed"


def test_feed_in_limit_uses_direct_gateway_not_snapshot_readback(tmp_path):
    gateway_probe = FakeAutonomousGateway()
    gateway_probe.blocks[0x1023] = [0, 0]
    direct_reader = _FeedInReadWrapper(gateway_probe)
    snapshot_reader = _FeedInReadWrapper(
        gateway_probe, fail_feed_in=True)
    controller, gateway, _ownership, _ = _feed_in_split_controller(
        tmp_path, direct_reader=direct_reader,
        readiness_reader=snapshot_reader, gateway=gateway_probe)
    assert gateway is gateway_probe
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert snapshot_reader.feed_in_reads == []
        applied = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert applied["request_status"] == "success", applied
        assert gateway.writes[-1] == (0x1023, [1, 1])
        assert snapshot_reader.feed_in_reads == []
        assert direct_reader.feed_in_reads

        direct_reads_before_restore = len(direct_reader.feed_in_reads)
        restored = controller.restore_feed_in_limit_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1023] == [0, 0]
        assert snapshot_reader.feed_in_reads == []
        assert len(direct_reader.feed_in_reads) > \
            direct_reads_before_restore
        status = controller.execution_status()
        assert status["restoration_required"] is True
        assert status["feed_in_limit_restoration_required"] is False
        assert status["feed_in_limit_restoration_verified"] is True
    finally:
        controller.close()


def test_feed_in_limit_direct_read_failure_blocks_no_write(tmp_path):
    gateway_probe = FakeAutonomousGateway()
    gateway_probe.blocks[0x1023] = [0, 0]
    direct_reader = _FeedInReadWrapper(gateway_probe)
    readiness_reader = _FeedInReadWrapper(gateway_probe)
    controller, gateway, _ownership, _ = _feed_in_split_controller(
        tmp_path, direct_reader=direct_reader,
        readiness_reader=readiness_reader, gateway=gateway_probe)
    try:
        assert controller.start_ems()["request_status"] == "success"
        direct_reader.fail_feed_in = True
        attempts_before = len(gateway.write_attempts)
        blocked = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == \
            "feed_in_limit_readback_unavailable"
        assert blocked["physical_transmission"] is False
        assert len(gateway.write_attempts) == attempts_before
        assert gateway.blocks[0x1023] == [0, 0]
        assert controller.execution_status()[
            "feed_in_limit_restoration_required"] is False

        direct_reader.fail_feed_in = False
        applied = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert applied["request_status"] == "success", applied
        assert gateway.blocks[0x1023] == [1, 1]
        direct_reader.fail_feed_in = True
        attempts_before_restore = len(gateway.write_attempts)
        refused = controller.restore_feed_in_limit_ems()
        assert refused["request_status"] == "failure"
        assert refused["error_category"] == \
            "feed_in_limit_readback_unavailable"
        assert refused["physical_transmission"] is False
        assert len(gateway.write_attempts) == attempts_before_restore
        assert gateway.blocks[0x1023] == [1, 1]
        assert controller.execution_status()[
            "feed_in_limit_restoration_required"] is True

        direct_reader.fail_feed_in = False
        restored = controller.restore_feed_in_limit_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1023] == [0, 0]
        assert controller.execution_status()[
            "feed_in_limit_restoration_verified"] is True
    finally:
        controller.close()


def test_peak_shaving_thresholds_scope_parses_and_validates(tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_authorization_payload()["scopes"])
    peak_scope = _peak_shaving_thresholds_scope()

    for name, extra_scopes in (
            ("peak-three", [peak_scope]),
            ("peak-five", [_feed_in_limit_scope(),
                           _remote_power_block_scope(), peak_scope])):
        config = load_controller_config(_write_auth_with_scopes(
            tmp_path / name, base_scopes + extra_scopes))
        auth = load_autonomous_authorization(config, now=now)
        assert [scope["kind"] for scope in auth["scopes"]] == [
            "operating_mode", "passive_schedule"] + [
                scope["kind"] for scope in extra_scopes]
        parsed = [scope for scope in auth["scopes"]
                  if scope["kind"] == "peak_shaving_thresholds"]
        assert parsed == [peak_scope]
        manager = object.__new__(AutonomousExecutionManager)
        assert manager._authorization_scope(auth, 0x1130) == peak_scope

    invalid_bounds = [
        {"threshold_1_w": [99, 65535], "threshold_2_w": [100, 65535]},
        {"threshold_1_w": [100, 65536], "threshold_2_w": [100, 65535]},
        {"threshold_1_w": [100, 65535], "threshold_2_w": [99, 65535]},
        {"threshold_1_w": [100, 65535], "threshold_2_w": [100, 65536]},
        {"threshold_1_w": [65535, 100], "threshold_2_w": [100, 65535]},
        {"threshold_1_w": [100, 65535]},
        {"threshold_1_w": [100, 65535], "threshold_2_w": [100, 65535],
         "extra": [100, 65535]},
        {"threshold_1_w": [100, 65535.0], "threshold_2_w": [100, 65535]},
        {"threshold_1_w": [False, 65535], "threshold_2_w": [100, 65535]},
        None,
        "not-a-mapping",
    ]
    for index, bounds in enumerate(invalid_bounds):
        scope = dict(peak_scope, bounds=bounds)
        config = load_controller_config(_write_auth_with_scopes(
            tmp_path / f"peak-bounds-{index}", base_scopes + [scope]))
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_autonomous_authorization(config, now=now)
        assert exc_info.value.category == "authorization_scope_mismatch"

    for override in ({"register_address": 0x1131}, {"width": 3},
                     {"function_code": 6}):
        scope = dict(peak_scope, **override)
        config = load_controller_config(_write_auth_with_scopes(
            tmp_path / f"peak-shape-{next(iter(override))}",
            base_scopes + [scope]))
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_autonomous_authorization(config, now=now)
        assert exc_info.value.category == "authorization_scope_mismatch"


def test_scope_words_valid_peak_shaving_thresholds():
    scope = _peak_shaving_thresholds_scope()
    assert _scope_words_valid(scope, [0, 100, 0, 100]) is True
    assert _scope_words_valid(scope, [0, 100, 0, 65535]) is True
    assert _scope_words_valid(scope, [0, 65535, 0, 65535]) is True
    assert _scope_words_valid(scope, [1, 0, 0, 100]) is False
    for words in (
            [0, 99, 0, 100],
            [0, 100, 0, 99],
            [1, 0, 0, 100],
            [0, 100, 1, 0],
            [0, 100, 0],
            [0, 100, 0, 100, 0],
            [0, 100, True, 100],
            [0, 100, 0, -1]):
        assert _scope_words_valid(scope, words) is False, words
    narrow = _peak_shaving_thresholds_scope(bounds={
        "threshold_1_w": [150, 200], "threshold_2_w": [300, 400]})
    assert _scope_words_valid(narrow, [0, 175, 0, 350]) is True
    assert _scope_words_valid(narrow, [0, 149, 0, 350]) is False
    assert _scope_words_valid(narrow, [0, 175, 0, 299]) is False


def test_write_words_peak_shaving_thresholds_mapping_and_refresh(tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_authorization_payload()["scopes"])
    auth_path = tmp_path / "autonomous-authorization.json"
    config = load_controller_config(_write_auth_with_scopes(
        tmp_path, base_scopes))
    auth1 = load_autonomous_authorization(config, now=now)
    writer = AutonomousGatewayWriteClient(config, auth1)
    assert writer.write_words(
        0x1130, [0, 100, 0, 100])["error_category"] == "scope_not_allowed"

    data = json.loads(auth_path.read_text())
    data["scopes"].append(_peak_shaving_thresholds_scope())
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    auth2 = load_autonomous_authorization(config, now=now)
    assert writer.refresh_authorization(auth2) is True
    assert writer.authorization_refresh_count == 2
    assert writer.write_words(
        0x1130, [0, 100, 0, 100])["error_category"] == \
        "command_ownership_required"
    for words in ([0, 99, 0, 100], [0, 100, 1, 0]):
        assert writer.write_words(
            0x1130, words)["error_category"] == "value_not_allowed"
    assert writer.write_words(
        0x1130, [0, 100, 0])["error_category"] == "scope_not_allowed"


def _peak_shaving_controller(
        tmp_path: Path, *, include_scope: bool = True,
        include_feed_scope: bool = False,
        include_remote_scope: bool = False):
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1130] = [0, 100, 0, 100]
    gateway.blocks[0x1023] = [0, 0]
    gateway.blocks[0x1105] = [0, 1000, 1000, 0, 100]
    ownership = FakeOwnership()
    scopes = list(_authorization_payload()["scopes"])
    if include_scope:
        scopes.append(_peak_shaving_thresholds_scope())
    if include_feed_scope:
        scopes.append(_feed_in_limit_scope())
    if include_remote_scope:
        scopes.append(_remote_power_block_scope())
    config = load_controller_config(
        _write_auth_with_scopes(tmp_path, scopes))
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    return controller, gateway, ownership, clock


def _seed_peak_restoration_obligation(
        controller, gateway, *, pre=(0, 100, 0, 100),
        written=(0, 150, 0, 250)):
    """Simulate a legacy captured peak obligation after new apply restrictions."""
    controller.execution._capture_peak_shaving_restoration(
        list(pre), list(written))
    gateway.blocks[0x1130] = list(written)
    controller.execution._persist()


def test_peak_shaving_validation_gating_and_explicit_restore(tmp_path):
    controller, gateway, _ownership, _ = _peak_shaving_controller(
        tmp_path / "missing-scope", include_scope=False)
    try:
        assert controller.start_ems()["request_status"] == "success"
        status = controller.execution_status()
        assert "apply-peak-shaving-thresholds" in status["actions"]
        assert "restore-peak-shaving-thresholds" in status["actions"]
        assert status["actions"][
            "apply-peak-shaving-thresholds"]["available"] is False
        assert status["actions"][
            "apply-peak-shaving-thresholds"]["reason"] == \
            "peak_shaving_thresholds_scope_missing"
        attempts_before = len(gateway.write_attempts)
        blocked = controller.apply_peak_shaving_thresholds_ems(
            {"threshold_1_w": 150, "threshold_2_w": 250})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == \
            "peak_shaving_thresholds_scope_missing"
        assert len(gateway.write_attempts) == attempts_before
    finally:
        controller.close()

    controller, gateway, _ownership, _ = _peak_shaving_controller(
        tmp_path / "main")
    try:
        attempts_before = len(gateway.write_attempts)
        blocked = controller.apply_peak_shaving_thresholds_ems(
            {"threshold_1_w": 150, "threshold_2_w": 250})
        assert blocked["error_category"] == "execution_state_invalid"
        assert len(gateway.write_attempts) == attempts_before

        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = tmp_path / "main" / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()
        original_digest = controller.execution_status()[
            "original_snapshot"]["digest"]
        attempts_before = len(gateway.write_attempts)
        for payload in (
                {"threshold_1_w": 99, "threshold_2_w": 100},
                {"threshold_1_w": 100, "threshold_2_w": 65536},
                {"threshold_1_w": 100},
                {"threshold_1_w": True, "threshold_2_w": 100},
                {"threshold_1_w": 100, "threshold_2_w": 100, "extra": 1}):
            invalid = controller.apply_peak_shaving_thresholds_ems(payload)
            assert invalid["request_status"] == "failure"
            assert invalid["error_category"] == \
                "peak_shaving_thresholds_value_not_allowed"
        assert len(gateway.write_attempts) == attempts_before
        status = controller.execution_status()
        apply_action = status["actions"]["apply-peak-shaving-thresholds"]
        # Active Fixed Passive mode 3 is not verified for 0x1130/4 writes;
        # shared applicability now blocks new applies while restoration stays available.
        assert apply_action["available"] is False
        assert apply_action["reason"] == (
            "peak_shaving_thresholds_require_self_use_mode_order")
        assert apply_action["blockers"] == [
            "peak_shaving_thresholds_require_self_use_mode_order"]
        assert "peak_shaving_mode_not_4_informational" in \
            apply_action["warnings"]
        attempts_before = len(gateway.write_attempts)
        blocked = controller.apply_peak_shaving_thresholds_ems(
            {"threshold_1_w": 150, "threshold_2_w": 250})
        assert blocked["error_category"] == (
            "peak_shaving_thresholds_require_self_use_mode_order")
        assert blocked["physical_transmission"] is False
        assert len(gateway.write_attempts) == attempts_before

        # Preserve the existing restoration path for a captured obligation
        # created before the new apply restriction.
        _seed_peak_restoration_obligation(controller, gateway)
        status = controller.execution_status()
        assert status["peak_shaving_restoration_required"] is True
        assert status["peak_shaving_restoration_verified"] is False
        assert status["peak_shaving_restoration"]["raw_words"] == [
            0, 100, 0, 100]
        assert status["power_factor_restoration_required"] is False
        assert status["feed_in_limit_restoration_required"] is False
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["original_snapshot"]["digest"] == original_digest
        assert snapshot_path.read_bytes() == original_bytes
        assert status["actions"][
            "apply-peak-shaving-thresholds"]["reason"] == \
            "peak_shaving_thresholds_restoration_required"
        assert status["actions"][
            "restore-peak-shaving-thresholds"]["available"] is True

        attempts_before = len(gateway.write_attempts)
        second = controller.apply_peak_shaving_thresholds_ems(
            {"threshold_1_w": 200, "threshold_2_w": 300})
        assert second["error_category"] == \
            "peak_shaving_thresholds_restoration_required"
        assert len(gateway.write_attempts) == attempts_before

        restored = controller.restore_peak_shaving_thresholds_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1130] == [0, 100, 0, 100]
        assert gateway.writes[-1] == (0x1130, [0, 100, 0, 100])
        status = controller.execution_status()
        assert status["peak_shaving_restoration_required"] is False
        assert status["peak_shaving_restoration_verified"] is True
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_peak_shaving_readback_mismatch_unresolved_no_retry(tmp_path):
    controller, gateway, _ownership, _ = _peak_shaving_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = tmp_path / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()
        _seed_peak_restoration_obligation(controller, gateway)
        gateway.write_mode = "readback_mismatch"
        attempts_before = len(gateway.write_attempts)
        failed = controller.restore_peak_shaving_thresholds_ems()
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "readback_mismatch"
        assert len(gateway.write_attempts) == attempts_before + 1
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["unresolved_write"]["register_address"] == 0x1130
        assert status["unresolved_write"]["expected_words"] == [
            0, 100, 0, 100]
        assert status["peak_shaving_restoration_required"] is True
        assert status["power_factor_restoration_required"] is False
        assert status["feed_in_limit_restoration_required"] is False
        assert status["restoration_required"] is True
        assert snapshot_path.read_bytes() == original_bytes

        controller.execution.supervise()
        assert controller.apply_peak_shaving_thresholds_ems(
            {"threshold_1_w": 150, "threshold_2_w": 250}
        )["error_category"] == "recovery_required"
        assert controller.restore_peak_shaving_thresholds_ems()[
            "error_category"] == "recovery_required"
        assert len(gateway.write_attempts) == attempts_before + 1

        reconciled = controller.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success"
        assert controller.execution_status()["unresolved_write"] is None
        assert len(gateway.write_attempts) == attempts_before + 1
        gateway.write_mode = None
        restored = controller.restore_peak_shaving_thresholds_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1130] == [0, 100, 0, 100]
        status = controller.execution_status()
        assert status["restoration_required"] is True
        assert status["peak_shaving_restoration_required"] is False
        assert status["peak_shaving_restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()

def test_peak_shaving_restore_preserves_feed_in_and_pf_flags(tmp_path):
    controller, gateway, _ownership, _ = _peak_shaving_controller(
        tmp_path / "independent", include_feed_scope=True,
        include_remote_scope=True)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = (
            tmp_path / "independent" / "state" / "original-snapshot.json")
        original_bytes = snapshot_path.read_bytes()
        _seed_peak_restoration_obligation(controller, gateway)
        assert controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})["request_status"] == "success"
        assert controller.apply_power_factor_ems(
            {"power_factor": 0.95})["request_status"] == "success"
        status = controller.execution_status()
        assert status["peak_shaving_restoration_required"] is True
        assert status["feed_in_limit_restoration_required"] is True
        assert status["power_factor_restoration_required"] is True
        assert status["restoration_required"] is True

        restored = controller.restore_peak_shaving_thresholds_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1130] == [0, 100, 0, 100]
        status = controller.execution_status()
        assert status["peak_shaving_restoration_required"] is False
        assert status["peak_shaving_restoration_verified"] is True
        assert status["feed_in_limit_restoration_required"] is True
        assert status["feed_in_limit_restoration_verified"] is False
        assert status["power_factor_restoration_required"] is True
        assert status["power_factor_restoration_verified"] is False
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_peak_shaving_stop_and_restore_restores_obligations(tmp_path):
    controller, gateway, _ownership, _ = _peak_shaving_controller(
        tmp_path / "stop-restore", include_feed_scope=True)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = (
            tmp_path / "stop-restore" / "state" / "original-snapshot.json")
        original_bytes = snapshot_path.read_bytes()
        _seed_peak_restoration_obligation(controller, gateway)
        assert controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})["request_status"] == "success"
        status = controller.execution_status()
        assert status["actions"]["stop-restore"]["available"] is True
        writes_before = len(gateway.write_attempts)
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        restore_attempts = gateway.write_attempts[writes_before:]
        assert (0x1130, [0, 100, 0, 100]) in restore_attempts
        assert (0x1023, [0, 0]) in restore_attempts
        assert any(address == 0x1110 for address, _ in restore_attempts)
        assert any(step.get("kind") == "peak_shaving_thresholds"
                   for step in restored["completed_steps"])
        assert any(step.get("kind") == "feed_in_limit"
                   for step in restored["completed_steps"])
        assert gateway.blocks[0x1130] == [0, 100, 0, 100]
        assert gateway.blocks[0x1023] == [0, 0]
        assert gateway.mode() == 0
        status = controller.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["peak_shaving_restoration_required"] is False
        assert status["peak_shaving_restoration_verified"] is True
        assert status["feed_in_limit_restoration_required"] is False
        assert status["feed_in_limit_restoration_verified"] is True
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def _operating_mode_controller(
        tmp_path: Path, *, mode_values: tuple[int, ...] = (0, 3, 4),
        include_feed_scope: bool = False,
        include_remote_scope: bool = False,
        include_peak_scope: bool = False):
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1023] = [0, 0]
    gateway.blocks[0x1105] = [0, 1000, 1000, 0, 100]
    gateway.blocks[0x1130] = [0, 100, 0, 100]
    ownership = FakeOwnership()
    base_scopes = list(_authorization_payload()["scopes"])
    scopes = [
        dict(base_scopes[0], allowed_values=list(mode_values)),
        base_scopes[1],
    ]
    if include_feed_scope:
        scopes.append(_feed_in_limit_scope())
    if include_remote_scope:
        scopes.append(_remote_power_block_scope())
    if include_peak_scope:
        scopes.append(_peak_shaving_thresholds_scope())
    config = load_controller_config(
        _write_auth_with_scopes(tmp_path, scopes))
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    return controller, gateway, ownership, clock


def test_operating_mode_validation_gating_and_explicit_restore(tmp_path):
    controller, gateway, _ownership, _ = _operating_mode_controller(
        tmp_path / "scope-0-3", mode_values=(0, 3))
    try:
        assert controller.start_ems()["request_status"] == "success"
        attempts_before = len(gateway.write_attempts)
        blocked = controller.set_operating_mode_ems({"mode": 4})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "operating_mode_value_not_allowed"
        assert len(gateway.write_attempts) == attempts_before
        assert gateway.mode() == 3
    finally:
        controller.close()

    controller, gateway, _ownership, _ = _operating_mode_controller(
        tmp_path / "main")
    try:
        attempts_before = len(gateway.write_attempts)
        blocked = controller.set_operating_mode_ems({"mode": 4})
        assert blocked["error_category"] == "execution_state_invalid"
        assert len(gateway.write_attempts) == attempts_before
        assert controller.start_ems()["request_status"] == "success"
        schedule_before = list(gateway.blocks[0x1187])
        snapshot_path = tmp_path / "main" / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()
        original_digest = controller.execution_status()[
            "original_snapshot"]["digest"]
        attempts_before = len(gateway.write_attempts)
        for payload in (
                {"mode": 5}, {"mode": 2}, {"mode": True}, {},
                {"mode": 4, "extra": 1}):
            invalid = controller.set_operating_mode_ems(payload)
            assert invalid["request_status"] == "failure"
            assert invalid["error_category"] == \
                "operating_mode_value_not_allowed"
        assert len(gateway.write_attempts) == attempts_before
        status = controller.execution_status()
        assert "set-operating-mode" in status["actions"]
        assert "restore-operating-mode" in status["actions"]
        assert status["actions"]["set-operating-mode"]["available"] is True
        assert status["actions"]["set-operating-mode"]["blockers"] == []
        restore_action = status["actions"]["restore-operating-mode"]
        assert restore_action["available"] is False
        assert restore_action["reason"] == (
            "operating_mode_restoration_not_required")

        original_scope = controller.execution._authorization_scope
        controller.execution._authorization_scope = lambda auth, address: (
            None if address == 0x1110 else original_scope(auth, address))
        missing = controller.set_operating_mode_ems({"mode": 4})
        assert missing["error_category"] == "operating_mode_scope_missing"
        assert len(gateway.write_attempts) == attempts_before
        del controller.execution._authorization_scope
        controller.execution._authorization_scope = original_scope

        controller.execution._ownership_lease_valid_for_active = \
            lambda: (False, "lease_lost")
        blocked = controller.set_operating_mode_ems({"mode": 4})
        assert blocked["error_category"] == "ownership_conflict"
        assert "lease_lost" in blocked["blockers"]
        assert len(gateway.write_attempts) == attempts_before
        del controller.execution._ownership_lease_valid_for_active

        original_read = controller.execution._read_operating_mode_direct
        controller.execution._read_operating_mode_direct = lambda: \
            ReadOutcome(
                False, None, "timeout", "synthetic direct read failure",
                retryable_communication_error=True)
        blocked = controller.set_operating_mode_ems({"mode": 4})
        assert blocked["error_category"] == \
            "operating_mode_readback_unavailable"
        assert blocked["physical_transmission"] is False
        assert len(gateway.write_attempts) == attempts_before
        controller.execution._read_operating_mode_direct = original_read

        applied = controller.set_operating_mode_ems({"mode": 4})
        assert applied["request_status"] == "success", applied
        assert applied["raw_words"] == [4]
        assert applied["previous_words"] == [3]
        assert gateway.writes[-1] == (0x1110, [4])
        assert gateway.write_attempts[-1] == (0x1110, [4])
        assert applied["readback_raw_words"] == [4]
        assert gateway.blocks[0x1187] == schedule_before
        status = controller.execution_status()
        assert status["operating_mode_restoration_required"] is True
        assert status["operating_mode_restoration_verified"] is False
        assert status["operating_mode_restoration"]["raw_words"] == [3]
        assert status["operating_mode_restoration"]["written_words"] == [4]
        assert status["power_factor_restoration_required"] is False
        assert status["feed_in_limit_restoration_required"] is False
        assert status["peak_shaving_restoration_required"] is False
        assert status["restoration_required"] is True
        assert status["original_snapshot"]["digest"] == original_digest
        assert snapshot_path.read_bytes() == original_bytes
        assert status["actions"]["set-operating-mode"]["available"] is False
        assert status["actions"]["set-operating-mode"]["reason"] == (
            "operating_mode_restoration_required")
        assert status["actions"]["restore-operating-mode"]["available"] is True

        attempts_before = len(gateway.write_attempts)
        second = controller.set_operating_mode_ems({"mode": 0})
        assert second["error_category"] == \
            "operating_mode_restoration_required"
        assert len(gateway.write_attempts) == attempts_before

        restored = controller.restore_operating_mode_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.writes[-1] == (0x1110, [3])
        assert gateway.blocks[0x1110] == [3]
        assert gateway.blocks[0x1187] == schedule_before
        status = controller.execution_status()
        assert status["operating_mode_restoration_required"] is False
        assert status["operating_mode_restoration_verified"] is True
        assert status["operating_mode_restoration"]["raw_words"] == [3]
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["feed_in_limit_restoration_required"] is False
        assert status["power_factor_restoration_required"] is False
        assert status["peak_shaving_restoration_required"] is False
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_operating_mode_mode4_requires_configured_thresholds(tmp_path):
    controller, gateway, _ownership, _ = _operating_mode_controller(
        tmp_path / "mode4-thresholds")
    try:
        gateway.blocks[0x1130] = [0, 0, 0, 0]
        assert controller.start_ems()["request_status"] == "success"
        attempts_before = len(gateway.write_attempts)
        blocked = controller.set_operating_mode_ems({"mode": 4})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == (
            "peak_shaving_mode_4_requires_configured_thresholds")
        assert len(gateway.write_attempts) == attempts_before
        assert gateway.mode() == 3
    finally:
        controller.close()


def test_operating_mode_readback_mismatch_unresolved_no_retry(tmp_path):
    controller, gateway, _ownership, _ = _operating_mode_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = tmp_path / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()
        schedule_before = list(gateway.blocks[0x1187])
        gateway.write_mode = "readback_mismatch"
        attempts_before = len(gateway.write_attempts)
        failed = controller.set_operating_mode_ems({"mode": 4})
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "readback_mismatch"
        assert len(gateway.write_attempts) == attempts_before + 1
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["ownership"]["held"] is False
        assert status["unresolved_write"]["register_address"] == 0x1110
        assert status["unresolved_write"]["expected_words"] == [4]
        assert status["unresolved_write"]["pre_write_words"] == [3]
        assert status["operating_mode_restoration_required"] is True
        assert status["power_factor_restoration_required"] is False
        assert status["feed_in_limit_restoration_required"] is False
        assert status["peak_shaving_restoration_required"] is False
        assert status["restoration_required"] is True
        assert gateway.blocks[0x1187] == schedule_before
        assert snapshot_path.read_bytes() == original_bytes

        controller.execution.supervise()
        assert controller.set_operating_mode_ems(
            {"mode": 4})["error_category"] == "recovery_required"
        assert controller.restore_operating_mode_ems()[
            "error_category"] == "recovery_required"
        assert len(gateway.write_attempts) == attempts_before + 1

        reconciled = controller.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success"
        assert controller.execution_status()["unresolved_write"] is None
        assert len(gateway.write_attempts) == attempts_before + 1
        gateway.write_mode = None
        restored = controller.restore_operating_mode_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1110] == [3]
        assert gateway.blocks[0x1187] == schedule_before
        status = controller.execution_status()
        assert status["restoration_required"] is True
        assert status["operating_mode_restoration_required"] is False
        assert status["operating_mode_restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_operating_mode_restore_preserves_other_restoration_flags(tmp_path):
    controller, gateway, _ownership, _ = _operating_mode_controller(
        tmp_path / "independent", include_feed_scope=True,
        include_remote_scope=True, include_peak_scope=True)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = (
            tmp_path / "independent" / "state" / "original-snapshot.json")
        original_bytes = snapshot_path.read_bytes()
        schedule_before = list(gateway.blocks[0x1187])
        assert controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})["request_status"] == "success"
        assert controller.apply_power_factor_ems(
            {"power_factor": 0.95})["request_status"] == "success"
        _seed_peak_restoration_obligation(controller, gateway)
        assert controller.set_operating_mode_ems(
            {"mode": 4})["request_status"] == "success"
        status = controller.execution_status()
        assert status["operating_mode_restoration_required"] is True
        assert status["feed_in_limit_restoration_required"] is True
        assert status["power_factor_restoration_required"] is True
        assert status["peak_shaving_restoration_required"] is True
        assert status["restoration_required"] is True

        restored = controller.restore_operating_mode_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1110] == [3]
        assert gateway.blocks[0x1187] == schedule_before
        status = controller.execution_status()
        assert status["operating_mode_restoration_required"] is False
        assert status["operating_mode_restoration_verified"] is True
        assert status["feed_in_limit_restoration_required"] is True
        assert status["feed_in_limit_restoration_verified"] is False
        assert status["power_factor_restoration_required"] is True
        assert status["power_factor_restoration_verified"] is False
        assert status["peak_shaving_restoration_required"] is True
        assert status["peak_shaving_restoration_verified"] is False
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_operating_mode_stop_and_restore_restores_independent_obligations(
        tmp_path):
    controller, gateway, _ownership, _ = _operating_mode_controller(
        tmp_path / "stop-restore", include_feed_scope=True,
        include_peak_scope=True)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = (
            tmp_path / "stop-restore" / "state" / "original-snapshot.json")
        original_bytes = snapshot_path.read_bytes()
        _seed_peak_restoration_obligation(controller, gateway)
        assert controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})["request_status"] == "success"
        assert controller.set_operating_mode_ems(
            {"mode": 4})["request_status"] == "success"
        status = controller.execution_status()
        assert status["actions"]["stop-restore"]["available"] is True
        writes_before = len(gateway.write_attempts)
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        restore_attempts = gateway.write_attempts[writes_before:]
        assert (0x1110, [3]) in restore_attempts
        assert (0x1130, [0, 100, 0, 100]) in restore_attempts
        assert (0x1023, [0, 0]) in restore_attempts
        assert any(address == 0x1187 for address, _ in restore_attempts)
        assert any(step.get("kind") == "operating_mode"
                   for step in restored["completed_steps"])
        assert any(step.get("kind") == "peak_shaving_thresholds"
                   for step in restored["completed_steps"])
        assert any(step.get("kind") == "feed_in_limit"
                   for step in restored["completed_steps"])
        assert gateway.mode() == 0
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 0, "bup_w": 0}
        assert gateway.blocks[0x1130] == [0, 100, 0, 100]
        assert gateway.blocks[0x1023] == [0, 0]
        status = controller.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["operating_mode_restoration_required"] is False
        assert status["operating_mode_restoration_verified"] is True
        assert status["peak_shaving_restoration_required"] is False
        assert status["peak_shaving_restoration_verified"] is True
        assert status["feed_in_limit_restoration_required"] is False
        assert status["feed_in_limit_restoration_verified"] is True
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_transient_readback_collision_is_retried_without_write_retry(
        tmp_path, monkeypatch):
    monkeypatch.setattr(execution_module.time, "sleep",
                        lambda _seconds: None)
    controller, gateway, _ownership, _ = _operating_mode_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"
        original_read = gateway.read
        original_write = gateway.write_words
        busy = {"remaining": 0, "reads": [], "writes": 0}

        def read(address, count):
            busy["reads"].append((address, count))
            if address == 0x1110 and busy["remaining"] > 0:
                busy["remaining"] -= 1
                return ReadOutcome(
                    False, None, "gateway_busy",
                    "Serial channel has an active transaction",
                    retryable_communication_error=True)
            return original_read(address, count)

        def write_words(register_address, words, **kwargs):
            busy["writes"] += 1
            result = original_write(register_address, words, **kwargs)
            if register_address == 0x1110 and \
                    result.get("request_status") == "success":
                busy["remaining"] = 1
            return result

        gateway.read = read
        gateway.write_words = write_words
        attempts_before = len(gateway.write_attempts)
        result = controller.set_operating_mode_ems({"mode": 4})
        assert result["request_status"] == "success", result
        assert result["readback_raw_words"] == [4]
        assert busy["writes"] == 1
        assert len(gateway.write_attempts) == attempts_before + 1
        assert gateway.writes[-1] == (0x1110, [4])
        status = controller.execution_status()
        assert status["unresolved_write"] is None
        assert status["state"] == STATE_ACTIVE
    finally:
        controller.close()


def test_persistent_transient_readback_failure_keeps_fail_safe(
        tmp_path, monkeypatch):
    monkeypatch.setattr(execution_module.time, "sleep",
                        lambda _seconds: None)
    controller, gateway, _ownership, _ = _operating_mode_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"
        original_read = gateway.read
        original_write = gateway.write_words
        busy = {"remaining": 0, "reads": 0, "writes": 0}

        def read(address, count):
            if address == 0x1110 and busy["remaining"] > 0:
                busy["remaining"] -= 1
                busy["reads"] += 1
                return ReadOutcome(
                    False, None, "gateway_busy",
                    "Serial channel has an active transaction",
                    retryable_communication_error=True)
            return original_read(address, count)

        def write_words(register_address, words, **kwargs):
            busy["writes"] += 1
            result = original_write(register_address, words, **kwargs)
            if register_address == 0x1110 and \
                    result.get("request_status") == "success":
                busy["remaining"] = 99
            return result

        gateway.read = read
        gateway.write_words = write_words
        attempts_before = len(gateway.write_attempts)
        failed = controller.set_operating_mode_ems({"mode": 4})
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "fresh_readback_failed"
        assert busy["writes"] == 1
        assert len(gateway.write_attempts) == attempts_before + 1
        assert busy["reads"] >= 3
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["unresolved_write"]["register_address"] == 0x1110
        assert status["unresolved_write"]["expected_words"] == [4]
    finally:
        controller.close()


def test_start_preflight_still_blocks_device_refused_bms_mask(tmp_path):
    controller, gateway, _ownership, _ = _operating_mode_controller(
        tmp_path / "device-refused-bms")
    try:
        original_read = gateway.read

        def read(address, count):
            if address == 0x9000:
                return ReadOutcome(
                    False, None, "device_refused",
                    "bms_system_mask_device_refused_0x03",
                    exception_code=3,
                    retryable_communication_error=False)
            return original_read(address, count)

        gateway.read = read
        started = controller.start_ems()
        assert started["request_status"] == "failure"
        assert started["error_category"] == "preflight_blocked"
        assert any("bms_system_mask" in blocker
                   for blocker in started["blockers"])
        assert gateway.write_attempts == []
        status = controller.execution_status()
        assert status["state"] == STATE_FAULT
        assert status["ownership"]["held"] is False
    finally:
        controller.close()


def test_nontransient_read_refusal_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(execution_module.time, "sleep",
                        lambda _seconds: None)
    controller, gateway, _ownership, _ = _operating_mode_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"

        class RefusalReader:
            def __init__(self):
                self.calls = 0

            def read(self, address, count):
                self.calls += 1
                return ReadOutcome(
                    False, None, "register_not_allowed",
                    "register is not allowed",
                    retryable_communication_error=False)

        reader = RefusalReader()
        outcome = controller.execution._read_single(
            0x1110, 1, read_client=reader)
        assert outcome.ok is False
        assert outcome.category == "register_not_allowed"
        assert reader.calls == 1

        controller.execution._read_operating_mode_direct = lambda: ReadOutcome(
            False, None, "register_not_allowed", "register is not allowed",
            retryable_communication_error=False)
        attempts_before = len(gateway.write_attempts)
        blocked = controller.set_operating_mode_ems({"mode": 4})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == \
            "operating_mode_readback_unavailable"
        assert len(gateway.write_attempts) == attempts_before
    finally:
        controller.close()


def _power_factor_controller(
        tmp_path: Path, *, include_scopes: bool = True,
        include_feed_scope: bool = False):
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1105] = [1, 900, 950, 0, 100]
    gateway.blocks[0x1023] = [0, 0]
    ownership = FakeOwnership()
    scopes = list(_authorization_payload()["scopes"])
    if include_scopes:
        scopes.append(_remote_power_block_scope())
    if include_feed_scope:
        scopes.append(_feed_in_limit_scope())
    config = load_controller_config(
        _write_auth_with_scopes(tmp_path, scopes))
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    return controller, gateway, ownership, clock


def test_power_factor_validation_gating_and_explicit_restore(tmp_path):
    controller, gateway, _ownership, _ = _power_factor_controller(
        tmp_path / "missing-scope", include_scopes=False)
    try:
        assert controller.start_ems()["request_status"] == "success"
        status = controller.execution_status()
        assert "apply-power-factor" in status["actions"]
        assert "restore-power-factor" in status["actions"]
        assert status["actions"]["apply-power-factor"]["available"] is False
        assert status["actions"]["apply-power-factor"]["reason"] == \
            "power_factor_scope_missing"
        assert "power_factor_scope_missing" in \
            status["actions"]["apply-power-factor"]["blockers"]
        attempts_before = len(gateway.write_attempts)
        blocked = controller.apply_power_factor_ems({"power_factor": 0.95})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "power_factor_scope_missing"
        assert len(gateway.write_attempts) == attempts_before
    finally:
        controller.close()

    controller, gateway, _ownership, _ = _power_factor_controller(
        tmp_path / "main")
    try:
        attempts_before = len(gateway.write_attempts)
        blocked = controller.apply_power_factor_ems({"power_factor": 0.95})
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "execution_state_invalid"
        assert len(gateway.write_attempts) == attempts_before

        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = tmp_path / "main" / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()
        original_digest = controller.execution_status()[
            "original_snapshot"]["digest"]
        attempts_before = len(gateway.write_attempts)
        for payload in (
                {"power_factor": 0.7},
                {"power_factor": 1.1},
                {"power_factor": 0.95, "reactive_mode": "q"},
                {"power_factor": 0.95, "flags": 6}):
            invalid = controller.apply_power_factor_ems(payload)
            assert invalid["request_status"] == "failure"
            assert invalid["error_category"] == "power_factor_value_not_allowed"
        assert len(gateway.write_attempts) == attempts_before
        status = controller.execution_status()
        assert status["actions"]["apply-power-factor"]["available"] is True

        controller.execution._ownership_lease_valid_for_active = \
            lambda: (False, "lease_lost")
        blocked = controller.apply_power_factor_ems({"power_factor": 0.95})
        assert blocked["error_category"] == "ownership_conflict"
        assert "lease_lost" in blocked["blockers"]
        assert len(gateway.write_attempts) == attempts_before
        del controller.execution._ownership_lease_valid_for_active

        original_read = controller.execution._read_power_factor_block_direct
        controller.execution._read_power_factor_block_direct = lambda: \
            ReadOutcome(
                False, None, "timeout", "synthetic direct read failure",
                retryable_communication_error=True)
        blocked = controller.apply_power_factor_ems({"power_factor": 0.95})
        assert blocked["error_category"] == "power_factor_readback_unavailable"
        assert blocked["physical_transmission"] is False
        assert len(gateway.write_attempts) == attempts_before
        controller.execution._read_power_factor_block_direct = original_read

        applied = controller.apply_power_factor_ems(
            {"power_factor": 0.95, "reactive_mode": "pf"})
        assert applied["request_status"] == "success", applied
        assert applied["raw_words"] == [6, 900, 950, 0, 95]
        assert gateway.writes[-1] == (0x1105, [6, 900, 950, 0, 95])
        assert applied["readback_raw_words"] == [6, 900, 950, 0, 95]
        status = controller.execution_status()
        assert status["power_factor_restoration_required"] is True
        assert status["power_factor_restoration_verified"] is False
        assert status["power_factor_restoration"]["raw_words"] == [
            1, 900, 950, 0, 100]
        assert status["feed_in_limit_restoration_required"] is False
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["original_snapshot"]["digest"] == original_digest
        assert snapshot_path.read_bytes() == original_bytes
        assert status["actions"]["apply-power-factor"]["available"] is False
        assert status["actions"]["apply-power-factor"]["reason"] == \
            "power_factor_restoration_required"
        assert status["actions"]["restore-power-factor"]["available"] is True

        attempts_before = len(gateway.write_attempts)
        second = controller.apply_power_factor_ems({"power_factor": 0.96})
        assert second["error_category"] == "power_factor_restoration_required"
        assert len(gateway.write_attempts) == attempts_before

        restored = controller.restore_power_factor_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1105] == [1, 900, 950, 0, 100]
        assert gateway.writes[-1] == (0x1105, [1, 900, 950, 0, 100])
        status = controller.execution_status()
        assert status["power_factor_restoration_required"] is False
        assert status["power_factor_restoration_verified"] is True
        assert status["feed_in_limit_restoration_required"] is False
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["original_snapshot"]["digest"] == original_digest
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_power_factor_readback_mismatch_unresolved_no_retry(tmp_path):
    controller, gateway, _ownership, _ = _power_factor_controller(tmp_path)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = tmp_path / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()
        gateway.write_mode = "readback_mismatch"
        attempts_before = len(gateway.write_attempts)
        failed = controller.apply_power_factor_ems({"power_factor": 0.95})
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "readback_mismatch"
        assert len(gateway.write_attempts) == attempts_before + 1
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["unresolved_write"]["register_address"] == 0x1105
        assert status["unresolved_write"]["expected_words"] == [
            6, 900, 950, 0, 95]
        assert status["unresolved_write"]["pre_write_words"] == [
            1, 900, 950, 0, 100]
        assert status["power_factor_restoration_required"] is True
        assert status["feed_in_limit_restoration_required"] is False
        assert status["restoration_required"] is True
        assert snapshot_path.read_bytes() == original_bytes

        controller.execution.supervise()
        assert controller.apply_power_factor_ems(
            {"power_factor": 0.95})["error_category"] == "recovery_required"
        assert controller.restore_power_factor_ems()["error_category"] == \
            "recovery_required"
        assert len(gateway.write_attempts) == attempts_before + 1

        reconciled = controller.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success"
        assert controller.execution_status()["unresolved_write"] is None
        assert len(gateway.write_attempts) == attempts_before + 1
        gateway.write_mode = None
        restored = controller.restore_power_factor_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1105] == [1, 900, 950, 0, 100]
        status = controller.execution_status()
        assert status["restoration_required"] is True
        assert status["power_factor_restoration_required"] is False
        assert status["power_factor_restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_power_factor_restore_preserves_feed_in_and_passive_flags(tmp_path):
    controller, gateway, _ownership, _ = _power_factor_controller(
        tmp_path / "independent", include_feed_scope=True)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = (
            tmp_path / "independent" / "state" / "original-snapshot.json")
        original_bytes = snapshot_path.read_bytes()
        assert controller.apply_power_factor_ems(
            {"power_factor": 0.95})["request_status"] == "success"
        assert controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})["request_status"] == "success"
        status = controller.execution_status()
        assert status["power_factor_restoration_required"] is True
        assert status["feed_in_limit_restoration_required"] is True
        assert status["restoration_required"] is True

        restored = controller.restore_power_factor_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.blocks[0x1105] == [1, 900, 950, 0, 100]
        status = controller.execution_status()
        assert status["power_factor_restoration_required"] is False
        assert status["power_factor_restoration_verified"] is True
        assert status["feed_in_limit_restoration_required"] is True
        assert status["feed_in_limit_restoration_verified"] is False
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert snapshot_path.read_bytes() == original_bytes

        stop_restore = controller.stop_and_restore_ems()
        assert stop_restore["request_status"] == "success", stop_restore
        assert gateway.blocks[0x1023] == [0, 0]
        assert gateway.mode() == 0
        status = controller.execution_status()
        assert status["power_factor_restoration_required"] is False
        assert status["power_factor_restoration_verified"] is True
        assert status["feed_in_limit_restoration_required"] is False
        assert status["feed_in_limit_restoration_verified"] is True
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_power_factor_stop_and_restore_restores_all_obligations(tmp_path):
    controller, gateway, _ownership, _ = _power_factor_controller(
        tmp_path / "all-restore", include_feed_scope=True)
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = (
            tmp_path / "all-restore" / "state" / "original-snapshot.json")
        original_bytes = snapshot_path.read_bytes()
        assert controller.apply_power_factor_ems(
            {"power_factor": 0.95})["request_status"] == "success"
        assert controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})["request_status"] == "success"
        status = controller.execution_status()
        assert status["actions"]["stop-restore"]["available"] is True
        writes_before = len(gateway.write_attempts)
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        restore_attempts = gateway.write_attempts[writes_before:]
        assert (0x1105, [1, 900, 950, 0, 100]) in restore_attempts
        assert (0x1023, [0, 0]) in restore_attempts
        assert any(address == 0x1110 for address, _ in restore_attempts)
        assert any(step.get("kind") == "power_factor"
                   for step in restored["completed_steps"])
        assert any(step.get("kind") == "feed_in_limit"
                   for step in restored["completed_steps"])
        assert gateway.blocks[0x1105] == [1, 900, 950, 0, 100]
        assert gateway.blocks[0x1023] == [0, 0]
        assert gateway.mode() == 0
        status = controller.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["power_factor_restoration_required"] is False
        assert status["power_factor_restoration_verified"] is True
        assert status["feed_in_limit_restoration_required"] is False
        assert status["feed_in_limit_restoration_verified"] is True
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_feed_in_limit_stop_and_restore_restores_both_obligations(tmp_path):
    controller, gateway, _ownership, _ = _feed_in_controller(
        tmp_path / "stop-restore")
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = (
            tmp_path / "stop-restore" / "state" / "original-snapshot.json")
        original_bytes = snapshot_path.read_bytes()
        applied = controller.apply_feed_in_limit_ems(
            {"mode": 1, "power_w": 100})
        assert applied["request_status"] == "success", applied
        status = controller.execution_status()
        assert status["actions"]["stop-restore"]["available"] is True
        assert status["actions"]["restore-feed-in-limit"]["available"] is True
        writes_before = len(gateway.write_attempts)
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        restore_attempts = gateway.write_attempts[writes_before:]
        assert (0x1023, [0, 0]) in restore_attempts
        assert any(address == 0x1110 for address, _ in restore_attempts)
        assert any(step.get("kind") == "feed_in_limit"
                   for step in restored["completed_steps"])
        assert gateway.blocks[0x1023] == [0, 0]
        assert gateway.mode() == 0
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        status = controller.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["feed_in_limit_restoration_required"] is False
        assert status["feed_in_limit_restoration_verified"] is True
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert status["original_snapshot"]["digest"] == \
            json.loads(original_bytes)["capture_sha256"]
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        controller.close()
