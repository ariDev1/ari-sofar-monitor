"""Phase 8.2A synthetic safety/gating/recovery tests for automatic dual-PCU.

All fixtures are temporary/loopback/synthetic.  No production config, database,
service, gateway, serial port or physical device is touched.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.server
import json
from pathlib import Path
import threading

import pytest

from ari_sofar.local_acquisition.cli import main as cli_main
from ari_sofar.local_acquisition.config import (
    load_local_acquisition_config,
)
from ari_sofar.local_acquisition.ems_readiness import (
    EmsExecutionReadinessClient,
    EmsReadinessError,
    evaluate_execution_readiness,
)
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.pcu_dual import (
    PcuDualRestorationJournal, PcuDualTrialLedger,
)

from test_pcu_dual_acquisition import (
    DualPcuTransport, FakeEmsReadiness, FakeSelectorAuthority, PCU_MODULES,
    _advance, _dual_config,
)
from test_shared_acquisition import FakeClock, _write_local_config

OWNER_ID = "ems-autonomous:inverter_home:1"
GENERATION = 1


def _iso(now: datetime, age_s: float = 0.0) -> str:
    return (now - timedelta(seconds=age_s)).astimezone(timezone.utc).isoformat()


def _valid_execution_document(now: datetime, **overrides) -> dict:
    doc = {
        "contract": "ems_controller_execution_v1",
        "state": "active_regulation",
        "active_regulation": True,
        "ownership": {
            "held": True, "mode": "autonomous_control",
            "owner_id": OWNER_ID, "generation": GENERATION,
        },
        "authorization": {"valid": True},
        "unresolved_write": None,
        "recovery_required": False,
        "restoration_required": True,
        "restoration_verified": False,
        "optional_operation_readiness": {
            "contract": "ems_optional_operation_readiness_v1",
            "ready": True,
            "blockers": [],
            "state": "active_regulation",
            "active_regulation": True,
            "regulation_confirmed": True,
            "authorization_valid": True,
            "ownership_held": True,
            "ownership_mode": "autonomous_control",
            "owner_id": OWNER_ID,
            "generation": GENERATION,
            "supervision": {
                "healthy": True, "fresh": True,
                "age_s": 0.2, "max_age_s": 5.0,
            },
            "last_successful_supervision_at": _iso(now, 0.2),
            "supervision_max_age_s": 5.0,
            "normal_restoration_obligation_present": True,
            "recovery_obligation_present": False,
            "unresolved_write": None,
            "restoration_failed": False,
        },
        "status_publication": {
            "fresh": True,
            "stale": False,
            "age_s": 0.1,
            "max_age_s": 5.0,
            "evaluated_at": _iso(now, 0.1),
            "published_at": _iso(now, 0.1),
            "execution_status_fresh": True,
            "execution_status_stale": False,
            "execution_status_age_s": 0.2,
            "execution_status_max_age_s": 5.0,
            "execution_status_evaluated_at": _iso(now, 0.2),
        },
    }
    for key, value in overrides.items():
        if "." in key:
            first, rest = key.split(".", 1)
            target = doc[first]
            parts = rest.split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = value
        else:
            doc[key] = value
    return doc


def _write_token(path: Path, content: str = "controller-status-token") -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)
    return path


def _assert_no_pcu_reads_or_writes(transport: DualPcuTransport) -> None:
    assert not [call for call in transport.calls if 0x6000 <= call[0] < 0x6100]


class TimedSelectorAuthority(FakeSelectorAuthority):
    def __init__(self, transport, clock):
        super().__init__(transport)
        self.clock = clock
        self.write_times: list[datetime] = []

    def write_selector(self, value: int, *, request_id: str | None = None):
        result = super().write_selector(value, request_id=request_id)
        self.write_times.append(self.clock.wall())
        return result


class _ExecutionHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        server = self.server
        if self.path != "/v1/execution":
            self._send(404, {"error": "not_found"})
            return
        if self.headers.get("Authorization") != \
                f"Bearer {server.expected_token}":
            self._send(401, {"error": "authentication_required"})
            return
        self._send(200, server.document)

    def do_POST(self):  # noqa: N802
        self._send(405, {"error": "read_only"})


def _serve_execution(document: dict, token: str):
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), _ExecutionHandler)
    server.document = document  # type: ignore[attr-defined]
    server.expected_token = token  # type: ignore[attr-defined]
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05},
        daemon=True)
    thread.start()
    return server, thread


def _gated_owner_with_readiness(tmp_path, *, readiness=None, lease=True,
                                authority_factory=None, **overrides):
    clock = FakeClock()
    settings = {
        "max_control_blocks_per_cycle": 3, "poll_interval_s": 1.0,
        "cycle_budget_s": 0.90, "on_demand_margin_s": 0.05,
        "state_interval_s": 3.0, "dc_bus_interval_s": 3.0,
        "mode_interval_s": 5.0, "battery_limits_interval_s": 5.0,
        "passive_fault_bms_interval_s": 5.0, "pcu_interval_s": 30.0,
        "mask_refresh_s": 300.0, "snapshot_max_age_s": 3.0,
        "ownership_ttl_s": 30.0, "pcu1_interval_s": 30.0,
        "pcu2_interval_s": 60.0, "energy_max_gap_s": 90.0,
        "trial_duration_s": 900.0, "max_selector_transactions": 15,
        "max_selector_writes": 30,
        "trial_state_file": str(tmp_path / "pcu-dual-trial-gated.json"),
    }
    settings.update(overrides)
    config = _dual_config(tmp_path, **settings)
    transport = DualPcuTransport(clock)
    authority = (authority_factory(transport, clock)
                 if authority_factory else FakeSelectorAuthority(transport))
    readiness = readiness or FakeEmsReadiness()
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=readiness)
    if lease:
        owner.ownership.acquire(
            "autonomous_control", OWNER_ID, ttl_s=3600.0,
            reason="synthetic autonomous EMS ownership")
    return owner, transport, authority, clock, readiness


def _advance_until_gate_ready(owner, clock, *, max_seconds=60.0):
    deadline = clock.now + max_seconds
    snapshot = None
    while clock.now < deadline:
        snapshot = _advance(owner, clock, 1.0)
        gate = (snapshot.get("pcu_dual") or {}).get("startup_gate") or {}
        if gate.get("ready") is True:
            return snapshot
    raise AssertionError(
        "startup gate did not become ready: "
        f"{(snapshot or {}).get('pcu_dual', {}).get('startup_gate')}")


# ---------------------------------------------------------------------------
# EMS-01: authoritative EMS execution readiness gate
# ---------------------------------------------------------------------------

def test_ems_readiness_validation_accepts_only_confirmed_active_regulation():
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    valid = _valid_execution_document(now)
    result = evaluate_execution_readiness(
        valid, expected_owner_id=OWNER_ID,
        expected_generation=GENERATION, max_age_s=30.0, now=now)
    assert result["ready"] is True
    assert result["blockers"] == []
    # Controller publication metadata also names this field
    # execution_status_evaluated_age_s; both exact aliases are accepted.
    alias_doc = _valid_execution_document(now)
    alias_publication = alias_doc["status_publication"]
    alias_publication["execution_status_evaluated_age_s"] = \
        alias_publication.pop("execution_status_age_s")
    alias_result = evaluate_execution_readiness(
        alias_doc, expected_owner_id=OWNER_ID,
        expected_generation=GENERATION, max_age_s=30.0, now=now)
    assert alias_result["ready"] is True
    # Normal restoration obligation presence is allowed.
    assert valid["restoration_required"] is True
    assert valid["optional_operation_readiness"][
        "normal_restoration_obligation_present"] is True

    for state in ("fault", "starting", "activating", "restoring",
                  "communication_lost", "paused", "manual_ownership",
                  "recovery_required", "monitoring"):
        doc = _valid_execution_document(
            now, state=state,
            **{"optional_operation_readiness.state": state})
        blocked = evaluate_execution_readiness(
            doc, expected_owner_id=OWNER_ID,
            expected_generation=GENERATION, max_age_s=30.0, now=now)
        assert blocked["ready"] is False, state
        assert any("state_not_active_regulation" in item
                   for item in blocked["blockers"]), state

    mutations = [
        ("contract", "other"),
        ("active_regulation", False),
        ("optional_operation_readiness.ready", False),
        ("optional_operation_readiness.blockers", ["something"]),
        ("optional_operation_readiness.regulation_confirmed", False),
        ("optional_operation_readiness.authorization_valid", False),
        ("optional_operation_readiness.ownership_held", False),
        ("optional_operation_readiness.ownership_mode", "manual_control"),
        ("optional_operation_readiness.owner_id",
         "ems-autonomous:inverter_home:99"),
        ("optional_operation_readiness.generation", 99),
        ("optional_operation_readiness.unresolved_write", {"action": "x"}),
        ("optional_operation_readiness.recovery_obligation_present", True),
        ("optional_operation_readiness.restoration_failed", True),
        ("optional_operation_readiness.normal_restoration_obligation_present",
         False),
        ("restoration_required", False),
        ("optional_operation_readiness.supervision.healthy", False),
        ("optional_operation_readiness.supervision.fresh", False),
        ("optional_operation_readiness.supervision.age_s", 9.0),
        ("optional_operation_readiness.restoration_failed", None),
        ("status_publication.fresh", False),
        ("status_publication.stale", True),
        ("status_publication.execution_status_fresh", False),
        ("status_publication.execution_status_stale", True),
        ("status_publication.execution_status_age_s", 9.0),
        ("status_publication.age_s", 9.0),
        ("ownership.owner_id", "ems-autonomous:other:1"),
        ("authorization.valid", False),
        ("recovery_required", True),
        ("restoration_failed", True),
        ("unresolved_write", {"register": 1}),
    ]
    for key, value in mutations:
        doc = _valid_execution_document(now)
        if "." in key:
            first, rest = key.split(".", 1)
            target = doc[first]
            parts = rest.split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = value
        else:
            doc[key] = value
        blocked = evaluate_execution_readiness(
            doc, expected_owner_id=OWNER_ID,
            expected_generation=GENERATION, max_age_s=30.0, now=now)
        assert blocked["ready"] is False, key
        assert blocked["blockers"], key

    # Generation/owner binding to the local lease is mandatory.
    for expected_owner, expected_generation in (
            ("ems-autonomous:inverter_home:2", GENERATION),
            (OWNER_ID, 2),
            (OWNER_ID, None)):
        blocked = evaluate_execution_readiness(
            _valid_execution_document(now),
            expected_owner_id=expected_owner,
            expected_generation=expected_generation,
            max_age_s=30.0, now=now)
        assert blocked["ready"] is False

    # Combined publication + supervision age is bounded independently of the
    # individual publication/supervision max values.
    doc = _valid_execution_document(now)
    doc["optional_operation_readiness"]["supervision"]["age_s"] = 0.7
    doc["optional_operation_readiness"]["last_successful_supervision_at"] = \
        _iso(now, 0.7)
    doc["status_publication"]["age_s"] = 0.6
    doc["status_publication"]["execution_status_age_s"] = 0.7
    doc["status_publication"]["execution_status_evaluated_at"] = _iso(now, 0.7)
    combined = evaluate_execution_readiness(
        doc, expected_owner_id=OWNER_ID,
        expected_generation=GENERATION, max_age_s=1.0, now=now)
    assert combined["ready"] is False
    assert any("combined_supervision_publication_age_exceeded" in item
               for item in combined["blockers"])


def test_ems_readiness_client_http_is_read_only_authenticated_and_bounded(
        tmp_path):
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    token = "synthetic-controller-status-token"
    token_path = _write_token(tmp_path / "controller-api.token", token)
    server, thread = _serve_execution(
        _valid_execution_document(now), token)
    try:
        port = server.server_address[1]
        client = EmsExecutionReadinessClient(
            address="127.0.0.1", port=port, token_file=token_path,
            network_timeout_s=1.0, max_age_s=30.0,
            wall_clock=lambda: now)
        assert client.write_capability is False
        assert client.physical_write_capability is False
        for method in ("write_selector", "write_register", "start",
                       "stop_restore", "transfer_activate"):
            assert not hasattr(client, method)
        result = client.check(
            expected_owner_id=OWNER_ID,
            expected_generation=GENERATION)
        assert result["ready"] is True
        assert result["blockers"] == []
        assert result["details"]["source"] == "ems_controller_execution_api"
        assert result["details"]["write_capability"] is False
        assert token not in json.dumps(result)

        # Lease/owner mismatch fails closed through the real HTTP client.
        mismatch = client.check(
            expected_owner_id="ems-autonomous:inverter_home:2",
            expected_generation=GENERATION)
        assert mismatch["ready"] is False
        assert any("ownership_owner_id_mismatch" in item
                   for item in mismatch["blockers"])

        # Wrong token fails closed without exposing credential contents.
        wrong = _write_token(tmp_path / "wrong.token", "wrong-token")
        wrong_client = EmsExecutionReadinessClient(
            address="127.0.0.1", port=port, token_file=wrong,
            network_timeout_s=1.0, max_age_s=30.0,
            wall_clock=lambda: now)
        rejected = wrong_client.check(
            expected_owner_id=OWNER_ID,
            expected_generation=GENERATION)
        assert rejected["ready"] is False
        assert any("ems_execution_readiness_unavailable:authentication_error"
                   in item for item in rejected["blockers"])
        assert "wrong-token" not in json.dumps(rejected)
        assert "synthetic-controller-status-token" not in json.dumps(rejected)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)

    # Non-loopback endpoints and non-owner-only token files are rejected.
    with pytest.raises(EmsReadinessError):
        EmsExecutionReadinessClient(
            address="192.0.2.10", port=18090, token_file=token_path)
    open_file = tmp_path / "open.token"
    open_file.write_text("open", encoding="utf-8")
    open_file.chmod(0o644)
    with pytest.raises(EmsReadinessError):
        EmsExecutionReadinessClient(
            address="127.0.0.1", port=18090, token_file=open_file)


def test_owner_startup_waits_for_confirmed_ems_before_probe_or_trial(tmp_path):
    clock = FakeClock()
    readiness = FakeEmsReadiness(ready=False, reason="starting")
    owner, transport, authority, clock, readiness = \
        _gated_owner_with_readiness(
            tmp_path, readiness=readiness, lease=True,
            authority_factory=TimedSelectorAuthority)
    ledger_path = Path(owner.config.pcu_dual.trial_state_file)
    try:
        snapshot = _advance(owner, clock, 20.0)
        gate = snapshot["pcu_dual"]["startup_gate"]
        assert gate["ready"] is False
        assert any(
            item.startswith("ems_execution_readiness_not_confirmed:starting")
            for item in gate["blockers"])
        assert snapshot["pcu_dual"]["trial"]["status"] == "pending_readiness"
        assert snapshot["pcu_dual"]["trial"]["started_at"] is None
        assert snapshot["pcu_dual"]["trial"]["expires_at"] is None
        assert snapshot["pcu_dual"]["trial"]["transactions_started"] == 0
        assert snapshot["pcu_dual"]["trial"]["physical_selector_writes"] == 0
        assert authority.calls == []
        _assert_no_pcu_reads_or_writes(transport)
        assert not ledger_path.exists()
        # Owner binding passed the lease owner/generation to the provider.
        assert readiness.calls
        assert all(call == (OWNER_ID, GENERATION)
                   for call in readiness.calls[-5:])

        readiness.ready = True
        confirmed_wall = clock.wall()
        ready_snapshot = _advance_until_gate_ready(owner, clock)
        gate = ready_snapshot["pcu_dual"]["startup_gate"]
        assert gate["ready"] is True
        assert gate["blockers"] == []
        assert gate["selector_raw"] == [1]
        assert gate["pcu1_serial"] == "ARI-PCU-0001"
        started = datetime.fromisoformat(
            ready_snapshot["pcu_dual"]["trial"]["started_at"])
        assert started >= confirmed_wall
        assert ledger_path.is_file()
        # First physical selector write is strictly after confirmed
        # active_regulation readiness.
        deadline = clock.now + 60.0
        while clock.now < deadline and not authority.calls:
            _advance(owner, clock, 1.0)
        assert authority.calls and authority.calls[0] == 2
        assert authority.write_times
        assert authority.write_times[0] > confirmed_wall
    finally:
        owner.close()


def test_owner_predispatch_ems_loss_refuses_target_write_zero_transmission(
        tmp_path):
    readiness = FakeEmsReadiness(ready=True)
    owner, transport, authority, clock, readiness = \
        _gated_owner_with_readiness(tmp_path, readiness=readiness)

    def hook(expected_owner_id, expected_generation):  # noqa: ARG001
        scheduler = owner._pcu_dual
        if scheduler is not None and scheduler._phase == "pcu2" and \
                scheduler._step == 4:
            blocker = (
                "ems_execution_readiness_not_confirmed:predispatch_loss")
            return {
                "ready": False,
                "blockers": [blocker],
                "details": {
                    "ready": False, "blockers": [blocker],
                    "state": "fault", "write_capability": False,
                },
            }
        return None

    readiness.check_hook = hook
    try:
        deadline = clock.now + 180.0
        snapshot = None
        while clock.now < deadline:
            snapshot = _advance(owner, clock, 1.0)
            blocked = (snapshot["pcu_dual"]["blocked_reason"] or "")
            if "runtime_prerequisite_lost:" in blocked:
                break
        assert snapshot is not None
        blocked = snapshot["pcu_dual"]["blocked_reason"] or ""
        assert "runtime_prerequisite_lost:" in blocked
        assert "ems_execution_readiness_not_confirmed:" in blocked
        assert authority.calls == []
        assert transport.selector == 1
        journal_path = Path(owner.config.pcu_dual.journal_file)
        assert not journal_path.exists() or \
            PcuDualRestorationJournal(journal_path).load() is None
        assert snapshot["pcu_dual"]["trial"]["physical_selector_writes"] == 0
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        merged = [item["event"] for item in owner.events(limit=200)["events"]]
        assert "pcu_dual_target_write_refused" in merged or \
            "pcu_dual_startup_blocked" in merged
        writes = len(authority.calls)
        _advance(owner, clock, 120.0)
        assert len(authority.calls) == writes == 0
    finally:
        owner.close()


def test_owner_restores_selector_when_ems_readiness_lost_after_target_applied(
        tmp_path):
    owner, transport, authority, clock, readiness = \
        _gated_owner_with_readiness(tmp_path)
    try:
        deadline = clock.now + 120.0
        while clock.now < deadline and transport.selector != 2:
            _advance(owner, clock, 1.0)
        assert transport.selector == 2
        assert authority.calls == [2]
        readiness.ready = False
        readiness.reason = "fault_after_target"
        snapshot = None
        for _ in range(30):
            snapshot = _advance(owner, clock, 1.0)
            if transport.selector == 1 and \
                    owner._pcu_dual._phase == "idle":
                break
        assert snapshot is not None
        assert transport.selector == 1
        assert authority.calls == [2, 1]
        journal = PcuDualRestorationJournal(
            owner.config.pcu_dual.journal_file).load()
        assert journal["restoration_required"] is False
        assert journal["restoration_verified"] is True
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        assert "runtime_prerequisite_lost:" in (
            snapshot["pcu_dual"]["blocked_reason"] or "")
        writes = list(authority.calls)
        _advance(owner, clock, 120.0)
        assert authority.calls == writes == [2, 1]
    finally:
        owner.close()


# ---------------------------------------------------------------------------
# EMS-10: fresh decoded safety values in PCU prerequisites
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mutation,expected_blocker", [
    ({0x9014: 1}, "bms_charging_eligibility_blocked:bms_protection_active"),
    ({0x9016: 0x0001},
     "bms_charging_eligibility_blocked:bms_alarm_bits_unresolved"),
    ({0x0405: 1}, "inverter_fault_active:fault_words_1_18"),
    ({0x0644: 0},
     "bms_charging_eligibility_blocked:battery_current_limit_missing_or_stale"),
    ({0x0607: 0},
     "bms_charging_eligibility_blocked:"
     "bms_cell_temperature_below_charging_minimum"),
    ({0x900B: 0},
     "bms_charging_eligibility_blocked:bms_firmware_identification_missing"),
])
def test_owner_pcu_prerequisites_fail_closed_on_unsafe_values(
        tmp_path, mutation, expected_blocker):
    owner, transport, authority, clock, readiness = \
        _gated_owner_with_readiness(tmp_path)
    try:
        transport.words.update(mutation)
        snapshot = _advance(owner, clock, 15.0)
        gate = snapshot["pcu_dual"]["startup_gate"]
        assert gate["ready"] is False
        assert expected_blocker in gate["blockers"]
        assert snapshot["pcu_dual"]["trial"]["status"] == "pending_readiness"
        assert snapshot["pcu_dual"]["trial"]["started_at"] is None
        assert authority.calls == []
        _assert_no_pcu_reads_or_writes(transport)
        assert not Path(owner.config.pcu_dual.trial_state_file).exists()
        assert "safety" in gate["prerequisites"]
    finally:
        owner.close()


def test_owner_pcu_prerequisites_allow_bit28_low_temperature_indication_only(
        tmp_path):
    owner, transport, authority, clock, readiness = \
        _gated_owner_with_readiness(tmp_path)
    try:
        # Documented low-temperature indication alone (word 0 bit 12 / U32
        # bit 28) with identified firmware, clear protections, no unknown
        # alarm bits, temperature above 0 C and adequate current limit stays
        # eligible under the same policy as EMS.
        transport.words[0x9016] = 0x1000
        ready = _advance_until_gate_ready(owner, clock)
        gate = ready["pcu_dual"]["startup_gate"]
        assert gate["ready"] is True
        assert gate["blockers"] == []
        safety = gate["prerequisites"]["safety"]
        assert safety["bms_charging_eligibility"]["eligible"] is True
        assert safety["bms_charging_eligibility"][
            "low_temperature_indication"] is True
        assert safety["bms_charging_eligibility"][
            "low_temperature_indication_only"] is True
        assert safety["bms_charging_eligibility"]["warnings"] == [
            "bms_low_temperature_charging_indication"]

        # Missing BMS firmware with the same indication is blocked.
        owner2, transport2, authority2, clock2, _ = \
            _gated_owner_with_readiness(tmp_path / "missing-fw")
        try:
            transport2.words[0x9016] = 0x1000
            transport2.words[0x900B] = 0
            snapshot = _advance(owner2, clock2, 15.0)
            gate2 = snapshot["pcu_dual"]["startup_gate"]
            assert gate2["ready"] is False
            assert "bms_firmware_identification_missing" in " ".join(
                gate2["blockers"])
            assert authority2.calls == []
            _assert_no_pcu_reads_or_writes(transport2)
        finally:
            owner2.close()
    finally:
        owner.close()


# ---------------------------------------------------------------------------
# EMS-11: explicit bounded-trial vs continuous-mode authorization
# ---------------------------------------------------------------------------

def _write_pcu_dual_config(directory: Path, *, enabled: bool = True,
                           continuous_mode: bool | None = None,
                           bounded: bool = False,
                           controller_token: str = "missing.token") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = _write_local_config(directory)
    journal = directory / "pcu-dual-restoration.json"
    command_token = _write_token(directory / "pcu_telemetry.token",
                                 "pcu-telemetry-token")
    lines = [
        "[pcu_dual]",
        f"enabled = {'true' if enabled else 'false'}",
        "pcu1_interval_s = 30.0",
        "pcu2_interval_s = 60.0",
        "energy_max_gap_s = 90.0",
        f"journal_file = \"{journal}\"",
        f"command_token_file = \"{command_token}\"",
        f"controller_status_token_file = \"{directory / controller_token}\"",
    ]
    if continuous_mode is not None:
        lines.append(
            f"continuous_mode = {'true' if continuous_mode else 'false'}")
    if bounded:
        lines.extend([
            "trial_duration_s = 900.0",
            "max_selector_transactions = 15",
            "max_selector_writes = 30",
            f"trial_state_file = \"{directory / 'pcu-dual-trial.json'}\"",
        ])
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n" + "\n".join(lines) + "\n")
    return path


def test_pcu_dual_continuous_mode_requires_explicit_acknowledgment(tmp_path):
    unbounded = _write_pcu_dual_config(
        tmp_path / "unbounded-unauthorized", continuous_mode=None)
    with pytest.raises(ValueError, match="continuous_mode"):
        load_local_acquisition_config(unbounded)

    rejected = _write_pcu_dual_config(
        tmp_path / "unbounded-false", continuous_mode=False)
    with pytest.raises(ValueError, match="continuous_mode"):
        load_local_acquisition_config(rejected)

    bounded = _write_pcu_dual_config(
        tmp_path / "bounded", continuous_mode=None, bounded=True)
    bounded_config = load_local_acquisition_config(bounded)
    assert bounded_config.pcu_dual.enabled is True
    assert bounded_config.pcu_dual.continuous_mode is False
    assert bounded_config.pcu_dual.public_dict()["activation_mode"] == \
        "bounded_trial"

    authorized = _write_pcu_dual_config(
        tmp_path / "unbounded-authorized", continuous_mode=True)
    config = load_local_acquisition_config(authorized)
    public = config.pcu_dual.public_dict()
    assert config.pcu_dual.continuous_mode is True
    assert public["continuous_mode"] is True
    assert public["activation_mode"] == "continuous_unbounded"
    assert public["ems_execution_readiness_required"] is True
    assert public["execution_readiness_endpoint"] == "/v1/execution"
    assert public["readiness_timeout_s"] == 1.0
    assert public["controller_address"] == "127.0.0.1"
    assert public["controller_port"] == 18090
    assert "controller-status-token" not in json.dumps(public)


def test_pcu_dual_activation_authorization_event_and_snapshot_status(tmp_path):
    clock = FakeClock()
    continuous_path = _write_pcu_dual_config(
        tmp_path / "continuous", continuous_mode=True)
    continuous_config = load_local_acquisition_config(continuous_path)
    transport = DualPcuTransport(clock)
    authority = FakeSelectorAuthority(transport)
    readiness = FakeEmsReadiness()
    owner = LocalAcquisitionOwner(
        continuous_config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=readiness)
    try:
        events = owner.events(limit=50)["events"]
        authorized = [item for item in events
                      if item["event"] ==
                      "pcu_dual_continuous_mode_authorized"]
        assert authorized
        assert authorized[0]["details"]["activation_mode"] == \
            "continuous_unbounded"
        snapshot = _advance(owner, clock, 2.0)
        dual = snapshot["pcu_dual"]
        assert dual["continuous_mode"] is True
        assert dual["activation_mode"] == "continuous_unbounded"
        assert dual["activation_authorization"][
            "explicit_continuous_mode_acknowledged"] is True
        assert dual["trial"]["continuous_mode"] is True
        assert continuous_config.public_dict()["pcu_dual"][
            "activation_mode"] == "continuous_unbounded"
    finally:
        owner.close()

    bounded_path = _write_pcu_dual_config(
        tmp_path / "bounded", continuous_mode=None, bounded=True)
    bounded_config = load_local_acquisition_config(bounded_path)
    clock2 = FakeClock()
    transport2 = DualPcuTransport(clock2)
    authority2 = FakeSelectorAuthority(transport2)
    owner2 = LocalAcquisitionOwner(
        bounded_config, transport=transport2, clock=clock2.monotonic,
        wall_clock=clock2.wall, pcu_selector_authority=authority2,
        ems_readiness_client=FakeEmsReadiness())
    try:
        events = [item["event"]
                  for item in owner2.events(limit=50)["events"]]
        assert "pcu_dual_bounded_trial_authorized" in events
        snapshot = _advance(owner2, clock2, 2.0)
        assert snapshot["pcu_dual"]["activation_mode"] == "bounded_trial"
        assert snapshot["pcu_dual"]["activation_authorization"][
            "continuous_mode"] is False
    finally:
        owner2.close()


def test_disabled_pcu_dual_does_not_require_controller_token_or_network(
        tmp_path, capsys):
    directory = tmp_path / "disabled"
    directory.mkdir()
    path = _write_local_config(directory)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(
            "\n[pcu_dual]\n"
            "enabled = false\n"
            f'controller_status_token_file = "'
            f'{directory / "does-not-exist.token"}"\n')
    config = load_local_acquisition_config(path)
    assert config.pcu_dual.enabled is False
    assert config.pcu_dual.continuous_mode is False
    assert config.public_dict()["pcu_dual"]["activation_mode"] == "disabled"
    # Owner construction with automatic dual-PCU disabled requires neither
    # selector authority nor an EMS readiness client/token.
    clock = FakeClock()
    owner = LocalAcquisitionOwner(
        config, transport=DualPcuTransport(clock),
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        snapshot = _advance(owner, clock, 1.0)
        assert "pcu_dual" not in snapshot
    finally:
        owner.close()
    # CLI --check also does not read the new controller token when disabled.
    assert cli_main(["--config", str(path), "--check"]) == 0
    captured = capsys.readouterr()
    assert '"activation_mode": "disabled"' in captured.out
    assert "does-not-exist.token" not in captured.out


def test_cli_check_enabled_pcu_dual_validates_controller_status_token(
        tmp_path, capsys):
    path = _write_pcu_dual_config(
        tmp_path / "missing-controller-token", continuous_mode=True)
    assert cli_main(["--config", str(path), "--check"]) == 2
    captured = capsys.readouterr()
    assert "execution readiness configuration invalid" in captured.err
    assert "controller-status-token" not in captured.err

    directory = tmp_path / "valid-controller-token"
    directory.mkdir()
    _write_token(directory / "controller.token", "controller-status-token")
    valid_path = _write_pcu_dual_config(
        directory, continuous_mode=True, controller_token="controller.token")
    assert cli_main(["--config", str(valid_path), "--check"]) == 0
    output = capsys.readouterr().out
    assert '"activation_mode": "continuous_unbounded"' in output
    assert "controller-status-token" not in output


# ---------------------------------------------------------------------------
# EMS-08: uncertain target selector write bounded recovery
# ---------------------------------------------------------------------------

def test_ems08_uncertain_target_write_selector_2_restores_once(tmp_path):
    owner, transport, authority, clock = _dual_owner_simple(tmp_path)
    authority.fail_after_apply_next = True
    try:
        snapshot = _advance(owner, clock, 60.0)
        assert transport.selector == 1
        assert authority.calls == [2, 1]
        journal = PcuDualRestorationJournal(
            owner.config.pcu_dual.journal_file).load()
        assert journal["restoration_required"] is False
        assert journal["restoration_verified"] is True
        assert journal["restore_attempts"] == 1
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
    finally:
        owner.close()


def test_ems08_uncertain_target_write_selector_1_clears_without_restore_write(
        tmp_path):
    owner, transport, authority, clock = _dual_owner_simple(tmp_path)
    authority.fail_serial_attempt_values.add(2)
    try:
        snapshot = _advance(owner, clock, 60.0)
        assert transport.selector == 1
        assert authority.calls == [2]
        journal = PcuDualRestorationJournal(
            owner.config.pcu_dual.journal_file).load()
        assert journal["restoration_required"] is False
        assert journal["restoration_verified"] is True
        assert journal["restore_attempts"] == 0
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
    finally:
        owner.close()


def test_ems08_pre_transmission_target_refusal_selector_1_sends_no_restore(
        tmp_path):
    owner, transport, authority, clock = _dual_owner_simple(tmp_path)
    authority.fail_before_apply_values.add(2)
    try:
        snapshot = _advance(owner, clock, 60.0)
        assert transport.selector == 1
        assert authority.calls == [2]
        journal = PcuDualRestorationJournal(
            owner.config.pcu_dual.journal_file).load()
        assert journal["restoration_required"] is False
        assert journal["restoration_verified"] is True
        assert journal["restore_attempts"] == 0
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
    finally:
        owner.close()


class UnexpectedSelectorAuthority(FakeSelectorAuthority):
    def __init__(self, transport, selector_value):
        super().__init__(transport)
        self.selector_value = selector_value

    def write_selector(self, value: int, *, request_id: str | None = None):
        if value == 2 and self.selector_value is not None:
            self.calls.append(int(value))
            self.requests.append(request_id)
            self.transport.selector = int(self.selector_value)
            self.selector_value = None
            error = TimeoutError("synthetic uncertain target write")
            error.serial_write_attempted = True
            raise error
        return super().write_selector(value, request_id=request_id)


def test_ems08_unexpected_selector_and_failed_uncertain_restore_require_operator(
        tmp_path):
    # Unexpected selector state after uncertain target write: no restore write.
    clock = FakeClock()
    config = _dual_config(tmp_path / "unexpected")
    transport = DualPcuTransport(clock)
    authority = UnexpectedSelectorAuthority(transport, selector_value=3)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", OWNER_ID, ttl_s=3600.0,
        reason="synthetic autonomous EMS ownership")
    try:
        snapshot = _advance(owner, clock, 60.0)
        assert transport.selector == 3
        assert authority.calls == [2]
        assert snapshot["pcu_dual"]["restoration"]["blocked_reason"] == \
            "selector_mismatch_requires_operator"
        assert snapshot["pcu_dual"]["restoration"]["required"] is True
        journal = PcuDualRestorationJournal(
            config.pcu_dual.journal_file).load()
        assert journal["restore_attempts"] == 0
        writes = list(authority.calls)
        _advance(owner, clock, 60.0)
        assert authority.calls == writes == [2]
    finally:
        owner.close()

    # Failed uncertain restore consumes the single bounded restore attempt and
    # never retries beyond max_restore_attempts.
    owner2, transport2, authority2, clock2 = _dual_owner_simple(
        tmp_path / "failed-restore")
    authority2.fail_after_apply_next = True
    authority2.fail_serial_attempt_values.add(1)
    try:
        snapshot = _advance(owner2, clock2, 60.0)
        assert transport2.selector == 2
        assert authority2.calls == [2, 1]
        journal = PcuDualRestorationJournal(
            owner2.config.pcu_dual.journal_file).load()
        assert journal["restore_attempts"] == 1
        assert journal["restoration_required"] is True
        assert snapshot["pcu_dual"]["restoration"]["required"] is True
        writes = list(authority2.calls)
        _advance(owner2, clock2, 90.0)
        assert authority2.calls == writes == [2, 1]
    finally:
        owner2.close()


def _dual_owner_simple(tmp_path, **overrides):
    clock = FakeClock()
    config = _dual_config(tmp_path, **overrides)
    transport = DualPcuTransport(clock)
    authority = FakeSelectorAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", OWNER_ID, ttl_s=3600.0,
        reason="synthetic autonomous EMS ownership")
    return owner, transport, authority, clock


# ---------------------------------------------------------------------------
# EMS-13: trial ledger persistence failure must not suppress restoration
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fail_at_physical_writes", [1, 2])
def test_ems13_trial_ledger_save_error_stops_new_transactions_not_restore(
        tmp_path, fail_at_physical_writes):
    clock = FakeClock()
    config = _dual_config(
        tmp_path,
        trial_duration_s=900.0, max_selector_transactions=15,
        max_selector_writes=30,
        trial_state_file=str(tmp_path / "pcu-dual-trial.json"))
    transport = DualPcuTransport(clock)
    authority = FakeSelectorAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", OWNER_ID, ttl_s=3600.0,
        reason="synthetic autonomous EMS ownership")
    ledger = owner._pcu_dual.trial_ledger
    assert ledger is not None
    original_save = ledger.save

    def failing_save(record):
        if int(record.get("physical_selector_writes") or 0) >= \
                fail_at_physical_writes:
            raise OSError("synthetic trial ledger disk full")
        return original_save(record)

    ledger.save = failing_save
    try:
        snapshot = _advance(owner, clock, 60.0)
        assert transport.selector == 1
        assert authority.calls == [2, 1]
        journal = PcuDualRestorationJournal(
            config.pcu_dual.journal_file).load()
        assert journal["restoration_required"] is False
        assert journal["restoration_verified"] is True
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        # The trial persist error is tracked separately and must NOT set a
        # blocked_reason that suppresses restoration/recovery/verification.
        assert snapshot["pcu_dual"]["blocked_reason"] is None
        assert snapshot["pcu_dual"]["trial_persistence_error"]
        assert "synthetic trial ledger disk full" in \
            snapshot["pcu_dual"]["trial_persistence_error"]
        assert snapshot["pcu_dual"]["trial"]["persistence_error"]
        events = owner.events(limit=200)["events"]
        assert any(item["event"] == "pcu_dual_trial_persistence_failed"
                   for item in events)
        # New selector transactions are stopped.
        writes = list(authority.calls)
        _advance(owner, clock, 150.0)
        assert authority.calls == writes == [2, 1]
        assert transport.selector == 1
    finally:
        owner.close()


def test_ems13_trial_ledger_error_does_not_block_restart_recovery(tmp_path):
    # Durable journal recovery remains reachable even when trial ledger save
    # will fail during the recovery/verification path.
    clock = FakeClock()
    config = _dual_config(
        tmp_path,
        trial_duration_s=900.0, max_selector_transactions=15,
        max_selector_writes=30,
        trial_state_file=str(tmp_path / "pcu-dual-trial.json"))
    journal_path = Path(config.pcu_dual.journal_file)
    journal = PcuDualRestorationJournal(journal_path)
    journal.begin(transaction_id="synthetic-persist-failure",
                  original_identity_raw_words=list(PCU_MODULES[1]["identity"]))
    now = clock.wall()
    seed_ledger = PcuDualTrialLedger(
        config.pcu_dual.trial_state_file, wall_clock=clock.wall)
    seed_ledger.save({
        "status": "active",
        "started_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=900)).isoformat(),
        "trial_duration_s": 900.0,
        "max_selector_transactions": 15,
        "max_selector_writes": 30,
        "transactions_started": 1,
        "transactions_completed": 0,
        "physical_selector_writes": 1,
        "acknowledged_writes": 0,
        "restoration_reserved": True,
        "stopped_reason": None,
        "last_error": None,
    })
    transport = DualPcuTransport(clock)
    transport.selector = 2
    authority = FakeSelectorAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", OWNER_ID, ttl_s=3600.0,
        reason="synthetic autonomous EMS ownership")
    ledger = owner._pcu_dual.trial_ledger
    assert ledger is not None

    def fail_save(_record):
        raise OSError("synthetic trial ledger unwritable")

    ledger.save = fail_save
    try:
        snapshot = _advance(owner, clock, 20.0)
        assert transport.selector == 1
        assert authority.calls == [1]
        record = journal.load()
        assert record["restoration_required"] is False
        assert record["restoration_verified"] is True
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        assert snapshot["pcu_dual"]["blocked_reason"] is None
        assert snapshot["pcu_dual"]["trial_persistence_error"]
        assert "synthetic trial ledger unwritable" in \
            snapshot["pcu_dual"]["trial_persistence_error"]
    finally:
        owner.close()


def test_readiness_rejects_stale_timestamps_spoofed_age_and_missing_obligation():
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    base = _valid_execution_document(now)
    # Old evaluated/published timestamps with zero ages must not pass.
    spoof = _valid_execution_document(now)
    spoof["status_publication"]["published_at"] = _iso(now, 120.0)
    spoof["status_publication"]["execution_status_evaluated_at"] = \
        _iso(now, 120.0)
    result = evaluate_execution_readiness(
        spoof, expected_owner_id=OWNER_ID,
        expected_generation=GENERATION, max_age_s=30.0, now=now)
    assert result["ready"] is False
    assert any("stale" in item or "inconsistent" in item
               for item in result["blockers"])
    # Missing timestamps fail closed.
    missing = _valid_execution_document(now)
    missing["status_publication"].pop("published_at")
    result = evaluate_execution_readiness(
        missing, expected_owner_id=OWNER_ID,
        expected_generation=GENERATION, max_age_s=30.0, now=now)
    assert result["ready"] is False
    assert any("published_at_missing" in item for item in result["blockers"])
    # Normal restoration obligation must be present for active regulation.
    missing_obligation = _valid_execution_document(now)
    missing_obligation["restoration_required"] = False
    missing_obligation["optional_operation_readiness"][
        "normal_restoration_obligation_present"] = False
    result = evaluate_execution_readiness(
        missing_obligation, expected_owner_id=OWNER_ID,
        expected_generation=GENERATION, max_age_s=30.0, now=now)
    assert result["ready"] is False
    assert any("restoration_required" in item or
               "normal_restoration_obligation" in item
               for item in result["blockers"])
    assert base["restoration_required"] is True


def test_real_controller_execution_status_integrates_with_pcu_readiness():
    from test_ems_autonomous_execution import _controller
    with pytest.MonkeyPatch.context():
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            controller, gateway, ownership, clock = _controller(
                Path(directory))
            try:
                started = controller.start_ems()
                assert started["request_status"] == "success", started
                document = controller.published_execution_status()
                result = evaluate_execution_readiness(
                    document,
                    expected_owner_id=ownership.holder,
                    expected_generation=1,
                    max_age_s=30.0,
                    now=clock.wall())
                assert result["ready"] is True, result["blockers"]
                assert result["details"]["optional_operation_readiness"][
                    "normal_restoration_obligation_present"] is True
                # Advancing without supervision/refresh makes execution stale
                # even if a status publication still exists.
                clock.advance(controller.config.freshness_max_age_s + 1.0)
                stale_document = controller.published_execution_status()
                stale = evaluate_execution_readiness(
                    stale_document,
                    expected_owner_id=ownership.holder,
                    expected_generation=1,
                    max_age_s=30.0,
                    now=clock.wall())
                assert stale["ready"] is False
            finally:
                controller.close()


def test_owner_predispatch_recheck_refuses_race_when_ready_at_cycle_start(
        tmp_path):
    readiness = FakeEmsReadiness(ready=True)
    owner, transport, authority, clock, readiness = \
        _gated_owner_with_readiness(tmp_path, readiness=readiness)
    calls_at_step4: list[int] = []

    def hook(expected_owner_id, expected_generation):  # noqa: ARG001
        scheduler = owner._pcu_dual
        if scheduler is not None and scheduler._phase == "pcu2" and \
                scheduler._step == 4:
            calls_at_step4.append(1)
            if len(calls_at_step4) == 2:
                blocker = (
                    "ems_execution_readiness_not_confirmed:predispatch_race")
                return {
                    "ready": False,
                    "blockers": [blocker],
                    "details": {"ready": False, "blockers": [blocker],
                                "state": "fault", "write_capability": False},
                }
        return None

    readiness.check_hook = hook
    try:
        deadline = clock.now + 180.0
        snapshot = None
        while clock.now < deadline:
            snapshot = _advance(owner, clock, 1.0)
            if calls_at_step4 and len(calls_at_step4) >= 2:
                break
        assert snapshot is not None
        assert len(calls_at_step4) >= 2
        assert authority.calls == []
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["trial"]["physical_selector_writes"] == 0
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert not Path(owner.config.pcu_dual.journal_file).exists()
    finally:
        owner.close()


def test_background_readiness_refresh_does_not_block_acquisition_cycle(
        tmp_path):
    import threading
    import time
    block = threading.Event()
    entered = threading.Event()

    class SlowReadiness(FakeEmsReadiness):
        supports_background_refresh = True

        def check(self, *, expected_owner_id=None, expected_generation=None):
            self.calls.append((expected_owner_id, expected_generation))
            entered.set()
            if not block.wait(5.0):
                return super().check(
                    expected_owner_id=expected_owner_id,
                    expected_generation=expected_generation)
            return {
                "ready": False,
                "blockers": ["ems_execution_readiness_unavailable:timeout"],
                "details": {"ready": False,
                            "blockers": ["ems_execution_readiness_unavailable:timeout"]},
            }

    owner, transport, authority, clock, readiness = \
        _gated_owner_with_readiness(
            tmp_path, readiness=SlowReadiness())
    try:
        assert entered.wait(2.0)
        started = time.monotonic()
        snapshot = _advance(owner, clock, 3.0)
        elapsed = time.monotonic() - started
        assert elapsed < 1.0, elapsed
        gate = snapshot["pcu_dual"]["startup_gate"]
        assert gate["ready"] is False
        assert any("ems_execution_readiness_unavailable" in item
                   for item in gate["blockers"])
        assert authority.calls == []
    finally:
        block.set()
        owner.close()
