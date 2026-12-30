"""Offline Viewer regressions. All owner and gateway responses are synthetic."""
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS

import pytest

from ari_sofar.control import interactive
from ari_sofar.control.research_policy import _new_research_energy_sample
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.ems.models import Measurement
from ari_sofar.web import snapshot_views
from test_shared_acquisition import FakeClock, ROOT, _owner, load_catalogue


@pytest.fixture
def shared(tmp_path, monkeypatch):
    clock = FakeClock(datetime.now(timezone.utc) - timedelta(seconds=1))
    owner, _ = _owner(tmp_path, clock=clock)
    try:
        snapshot = owner.run_cycle()
    finally:
        owner.close()
    snapshot["gateway"]["gateway_session_id"] = "test-session"
    for b in snapshot["blocks"].values():
        b["provenance"]["gateway_session_id"] = "test-session"
    cat = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    device = NS(id="inverter_home", name="ARI", transport="shared_snapshot",
                model="HYD 10KTL-3PH", firmware="V120005", catalogue=cat.id)
    runtime = NS(catalogues={device.id: cat}, queries=None)
    client = NS(fetch_snapshot=lambda: snapshot, close=lambda: None)
    monkeypatch.setattr(snapshot_views, "snapshot_client_for_device", lambda _: client)
    manager = object.__new__(interactive.InteractiveControlManager)
    manager.runtime = runtime
    return manager, device, snapshot, client


def test_no_viewer_db(shared):
    manager, device, _, _ = shared
    frame = manager._fresh_frame_for_physical(device)
    assert frame.measurements["battery_voltage_v"].value == 400
    assert frame.measurements["fault_indicators"].value["read_word_count"] == 30
    assert frame.measurements["inverter_operating_state"].value == 2


def test_no_stale_baseline():
    live = {"normalized": {"battery_power_w": {"quality": "stale", "value": 100}},
            "timestamp": datetime.now(timezone.utc).isoformat()}
    assert _new_research_energy_sample(live)["values"]["battery_power_w"] is None


def test_recheck_age():
    m = Measurement("battery_voltage_v", 401, "V", "valid",
                    observed_at="2026-12-27T18:23:06Z", age_s=4.8)
    assert not DEFAULT_FRESHNESS_POLICY.classify(
        m, m.name, reference_time="2026-12-27T18:23:13Z").usable_for_control


def _partial(snapshot, client):
    mask = snapshot["blocks"]["realtime_sysinfo_mask"]["raw_words"]
    mask[2] &= ~0x7e
    block = snapshot["blocks"]["fault_words_1_18"]
    block.update(outcome="unsupported_by_mask", fresh=False, raw_words=None)
    block["capability_mask"].update(partial=True, supported_addresses=list(range(1029,1041)))
    calls = []

    def request(address, count, **kw):
        calls.append((address, count))
        return dict(request_id=kw["request_id"], request_status="success", address=address,
                    quantity=count, raw_words=[0]*count, snapshot_sequence=snapshot["sequence"]+1,
                    provenance=block["provenance"], response_received_at=snapshot["generated_at"])
    client.request_read = request
    return calls


def test_partial_fault_group(shared):
    manager, device, snapshot, client = shared
    calls = _partial(snapshot, client)
    frame = manager._fresh_frame_for_physical(device)
    assert calls == [(0x405, 12)]
    assert frame.measurements["fault_indicators"].value["read_word_count"] == 24


def test_transfer_owner_without_sqlite(shared):
    from ari_sofar.control.ems_transfer import capture_candidate_from_runtime
    manager, device, _, _ = shared
    candidate = capture_candidate_from_runtime(manager.runtime, device)
    assert not candidate["blockers"], candidate


def test_retry_only_when_evidence_missing():
    stale = [{"code":"required_measurement_not_control_fresh",
              "measurement":"inverter_operating_state"},
             {"code":"operating_state_not_grid_connected"}]
    assert interactive._retryable_evidence(stale)
    assert not interactive._retryable_evidence(stale[1:])
    assert not interactive._retryable_evidence(stale + [{"code":"confirmed_or_unknown_fault_active"}])


def test_lease_guard():
    from ari_sofar.control.shared_frame import manual_guard
    result = {"status_publication":{"fresh":True,"execution_status_fresh":True}, "active_regulation":False, "state":"active_regulation", "ownership":{"held":True},
              "write_count_boot":7, "max_writes_per_boot":8, "restoration_required":True}
    proxy = NS(config=NS(enabled=True,status_token_file="test"),
               client=NS(request=lambda *args,**kw:result))
    runtime = NS(ems_controller_proxy=proxy)
    device = NS(id="inverter_home", transport="shared_snapshot")
    assert manual_guard(runtime,device)["blocked"]
    result.update(state="manual_ownership", ownership={"held":False})
    assert manual_guard(runtime,device)["blocked"]
    result.update(unresolved_write=None, restoration_failed=False)
    assert not manual_guard(runtime,device)["blocked"]
    result.update(unresolved_write={"command":"uncertain"})
    assert manual_guard(runtime,device)["blocked"]


def test_labor_lease_guard_routes_to_labor_controller_and_home_to_home():
    from ari_sofar.control.shared_frame import manual_guard

    calls = []

    def proxy(tag, status_box):
        def request(method, path, **kwargs):
            calls.append((tag, method, path, kwargs.get("token_file")))
            return status_box["status"]
        return NS(config=NS(enabled=True, status_token_file=f"{tag}.token"),
                  client=NS(request=request))

    home_status = {
        "device_id": "inverter_home",
        "status_publication": {
            "fresh": True, "execution_status_fresh": True},
        "state": "active_regulation", "active_regulation": True,
        "ownership": {"held": True}, "write_count_boot": 7,
        "max_writes_per_boot": 8, "restoration_required": True,
    }
    lab_status = {
        "device_id": "inverter_lab",
        "status_publication": {
            "fresh": True, "execution_status_fresh": True},
        "state": "active_regulation", "active_regulation": True,
        "ownership": {"held": True}, "write_count_boot": 2,
        "max_writes_per_boot": 8, "restoration_write_reserve": 1,
        "restoration_required": True,
    }
    home_box = {"status": home_status}
    lab_box = {"status": lab_status}
    runtime = NS(
        ems_controller_proxy=proxy("home", home_box),
        ems_controller_proxies={"inverter_lab": proxy("lab", lab_box)},
    )
    home = NS(id="inverter_home", transport="shared_snapshot")
    lab = NS(id="inverter_lab", transport="shared_snapshot")
    other = NS(id="inverter_other", transport="shared_snapshot")

    lab_blocked = manual_guard(runtime, lab)
    assert lab_blocked["blocked"] is True
    assert lab_blocked["state"] == "active_regulation"
    assert lab_blocked["held"] is True
    assert lab_blocked["used"] == 2
    assert lab_blocked["reserve"] == 1
    assert calls == [("lab", "GET", "/v1/execution", "lab.token")]

    assert manual_guard(runtime, home)["blocked"] is True
    assert calls[-1] == ("home", "GET", "/v1/execution", "home.token")
    assert manual_guard(runtime, other) == {}

    lab_box["status"] = {
        **lab_status,
        "state": "manual_ownership",
        "active_regulation": False,
        "ownership": {"held": False},
        "unresolved_write": None,
        "restoration_failed": False,
        "state_persistence_failed": False,
        "execution_state_corrupt": False,
        "recovery_required": False,
    }
    released = manual_guard(runtime, lab)
    assert released["blocked"] is False
    assert released["state"] == "manual_ownership"
    assert released["held"] is False
    # A mismatched controller device identity fails closed.
    lab_box["status"]["device_id"] = "inverter_home"
    assert manual_guard(runtime, lab)["blocked"] is True


@pytest.mark.parametrize("problem", [None, "expired", "mode", "session", "handover"])
def test_shared_apply(shared, tmp_path, monkeypatch, problem):
    import asyncio
    from dataclasses import replace
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import CommunicationInterface
    from test_commissioning_baseline import _control_service, _phase2c_bound_apply_post
    _, _, snap, owner = shared
    app, home, db, manager, gateway, auth = _control_service(tmp_path)
    import sqlite3
    _partial(snap, owner)
    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE cycles SET started_at=?,completed_at=?", (old, old))
        for table in ("blocks", "measurements"):
            conn.execute(f"UPDATE {table} SET request_started_at=?,response_received_at=?", (old, old))
        conn.execute(
            "UPDATE auxiliary_snapshots SET started_at=?,completed_at=?",
            (old, old))
        conn.execute(
            "UPDATE auxiliary_blocks SET request_started_at=?,response_received_at=?",
            (old, old))
    runtime = manager.runtime
    remote = CommunicationInterface("direct", transport="remote_rtu", address="127.0.0.1",
                                    port=18080, gateway_channel="inverter_1", use_tls=False)
    local = CommunicationInterface("owner", transport="shared_snapshot", address="127.0.0.1",
                                   port=18082, use_tls=False)
    device = replace(home, transport="shared_snapshot", interfaces=(remote, local),
                     active_interface="owner", port=18082)
    runtime.settings = replace(runtime.settings, devices=(device,runtime.settings.devices[1]))
    gateway.registers.update({0x1110:[3], 0x1187:[0,0,0,100,0,400]})
    original_read = gateway.readback
    def read(**kwargs):
        envelope = original_read(**kwargs)
        envelope["gateway_session_id"] = "different" if problem == "session" else "test-session"
        if problem == "mode" and kwargs["register_address"] == 0x1110:
            envelope["raw_words"] = [0]
        if problem == "expired":
            monkeypatch.setattr(interactive, "iso_now", lambda: (
                datetime.now(timezone.utc) + timedelta(seconds=12)).isoformat())
        return envelope
    gateway.readback = read
    status = dict(unresolved_write=None, restoration_failed=False, state="active_regulation", ownership={"held":True},
                  active_regulation=True, status_publication={"fresh":True,"execution_status_fresh":True})
    from ari_sofar.control.shared_frame import manual_guard
    monkeypatch.setattr(interactive, "manual_guard", lambda rt,d: manual_guard(
        NS(ems_controller_proxy=NS(config=NS(enabled=True,status_token_file="fake"),
           client=NS(request=lambda *a, **k: status))),d))
    def acquire_ownership(*args, **kwargs):
        if problem == "handover":
            from ari_sofar.local_acquisition.client import SnapshotClientError
            raise SnapshotClientError(
                "Active acquisition ownership lease held by "
                "autonomous_control:ems-autonomous:inverter_home:1",
                category="ownership_conflict")
        return {"mode": "manual_control"}

    owner.acquire_ownership = acquire_ownership
    owner.release_ownership = lambda *a, **kw: {}
    monkeypatch.setattr(manager, "_local_ownership_client", lambda d: owner)
    if problem is None:
        frame = manager._fresh_frame_for_physical(device)
        dynamic = frame.measurements["battery_charge_limit_a"]
        configured = frame.measurements["battery_configured_charge_limit_a"]
        assert dynamic.source == "local_acquisition_snapshot"
        assert configured.source in (
            "production_diagnostic_evidence", "production_metadata_evidence")
        assert configured.value == 35.0
    url = f"/api/v1/ems/devices/{device.id}/control/"
    async def run():
        async with TestClient(TestServer(app)) as client:
            async def post(path, body):
                return await (await client.post(url+path,json=body)).json()
            started = await post("session",dict(operator="test",experiment_id="shared"))
            assert started["request_status"] == "success", str(started)[:300]
            if problem is None:
                readiness = await (await client.get(
                    f"/api/v1/control/readiness/{device.id}")).json()
                assert not any(
                    str(code).startswith("remote")
                    for code in readiness.get("readiness_reasons") or []), \
                    readiness.get("readiness_reasons")
                masks = readiness["register_capability_evidence"]
                assert masks["remote1_mask"]["freshness"] == "control_usable"
                assert masks["remote3_mask"]["freshness"] == "control_usable"
                assert started["state"]["session"]["original_values"]["blo_w"] == 100
                assert started["state"]["session"]["original_values"]["bup_w"] == 400
                assert started["state"]["manual_research"]["ems_guard"][
                    "blocked"] is True
            for value in (197,400):
                await post("propose",{"values":{"blo_w":value}})
                review = await post("review",{})
                assert review["review"]["executable"], str(review["review"])[:500]
                result = await (await _phase2c_bound_apply_post(client,home.id,{"recovery_wait_s":0})).json()
                if status["active_regulation"]:
                    assert not gateway.writes
                    assert "manual_handover_required" in str(result), str(result)[:700]
                    status.update(state="manual_ownership",ownership={"held":False},active_regulation=False)
                    await post("review",{})
                    result = await (await _phase2c_bound_apply_post(client,home.id,{"recovery_wait_s":0})).json()
                if problem:
                    assert result["request_status"] != "success"
                    assert not gateway.writes
                    expected = {
                        "expired": "control_evidence_expired",
                        "mode": "prewrite_readback_failed",
                        "session": "prewrite_readback_failed",
                        "handover": "local_acquisition_ownership_handover_failed",
                    }[problem]
                    assert expected in str(result), str(result)[:600]
                    return
                assert result["request_status"] == "success", str(result)[:1200]
                assert gateway.writes[-1] == (0x1187,[0,0,0,value,0,400])
                assert result["result_classification"] == "verified_readback"
                snap["blocks"]["passive_schedule"]["raw_words"] = gateway.registers[0x1187]
            if problem is None:
                # Restoration stays available even if EMS ownership status is
                # unavailable/active; local+gateway leases still enforce exclusivity.
                status.update(state="active_regulation", ownership={"held": True},
                              active_regulation=True)
            restored = await post("restore", {"recovery_wait_s":0})
            assert restored.get("restoration_verified") is True, str(restored)[:1000]
            assert gateway.writes[-1] == (0x1187,[0,0,0,100,0,400])
    asyncio.run(run())


@pytest.mark.parametrize("stale_optional_after_pause", [False, True])
def test_shared_apply_revalidates_owner_telemetry_after_acquisition_pause(
        shared, tmp_path, monkeypatch, stale_optional_after_pause):
    """A monitor pause/drain may consume control freshness while the local
    acquisition owner keeps publishing. Apply must rebuild command preflight
    from the fresh owner snapshot after the gate is held instead of refusing
    or dispatching stale handover evidence."""
    import asyncio
    import sqlite3
    from dataclasses import replace
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import CommunicationInterface
    from test_commissioning_baseline import (
        _control_service, _phase2c_bound_apply_post)

    _, _, snap, owner = shared
    app, home, db, manager, gateway, authorization = _control_service(tmp_path)
    _partial(snap, owner)
    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE cycles SET started_at=?,completed_at=?", (old, old))
        for table in ("blocks", "measurements"):
            conn.execute(
                f"UPDATE {table} SET request_started_at=?,response_received_at=?",
                (old, old))
        conn.execute(
            "UPDATE auxiliary_snapshots SET started_at=?,completed_at=?",
            (old, old))
        conn.execute(
            "UPDATE auxiliary_blocks SET request_started_at=?,response_received_at=?",
            (old, old))

    def retimestamp_snapshot(age_s):
        now = datetime.now(timezone.utc)
        observed = (now - timedelta(seconds=age_s)).isoformat()
        snap["generated_at"] = now.isoformat()
        snap["cycle_completed_at"] = now.isoformat()
        for block in snap["blocks"].values():
            if isinstance(block, dict) and block.get("response_received_at"):
                block["response_received_at"] = observed
                if block.get("request_started_at"):
                    block["request_started_at"] = observed

    retimestamp_snapshot(2.5)
    runtime = manager.runtime
    remote = CommunicationInterface(
        "direct", transport="remote_rtu", address="127.0.0.1", port=18080,
        gateway_channel="inverter_1", use_tls=False)
    local = CommunicationInterface(
        "owner", transport="shared_snapshot", address="127.0.0.1",
        port=18082, use_tls=False)
    device = replace(home, transport="shared_snapshot",
                     interfaces=(remote, local), active_interface="owner",
                     port=18082)
    runtime.settings = replace(
        runtime.settings, devices=(device, runtime.settings.devices[1]))
    gateway.registers.update({0x1110: [3], 0x1187: [0, 0, 0, 100, 0, 400]})
    original_readback = gateway.readback

    def readback(**kwargs):
        envelope = original_readback(**kwargs)
        envelope["gateway_session_id"] = "test-session"
        return envelope

    gateway.readback = readback
    owner.acquire_ownership = lambda *a, **kw: {"mode": "manual_control"}
    owner.release_ownership = lambda *a, **kw: {}
    monkeypatch.setattr(manager, "_local_ownership_client", lambda d: owner)
    monkeypatch.setattr(
        interactive, "manual_guard",
        lambda rt, d: {"blocked": False, "reason": None})

    from ari_sofar.ems import models as ems_models
    real_iso_now = ems_models.iso_now
    clock_shift = {"s": 0.0}

    def shifted_iso_now():
        return (real_iso_now_datetime() +
                timedelta(seconds=clock_shift["s"])).isoformat()

    def real_iso_now_datetime():
        return datetime.fromisoformat(real_iso_now())

    monkeypatch.setattr(interactive, "iso_now", shifted_iso_now)
    original_gate = manager._acquire_acquisition_gate

    def pause_and_publish(device_id):
        result = original_gate(device_id)
        # Simulate 3 s of pause/drain during which the local acquisition
        # owner publishes a fresh snapshot.
        clock_shift["s"] = 3.0
        retimestamp_snapshot(0.05)
        return result

    monkeypatch.setattr(manager, "_acquire_acquisition_gate", pause_and_publish)
    post_pause_calls = {"n": 0}
    if stale_optional_after_pause:
        original_preflight = manager._physical_preflight

        def flaky_post_pause_preflight(*args, **kwargs):
            preflight, frame = original_preflight(*args, **kwargs)
            if clock_shift["s"] > 0 and post_pause_calls["n"] == 0:
                post_pause_calls["n"] += 1
                modified = dict(preflight)
                modified.update(
                    ready=False,
                    status="BLOCKED",
                    blockers=[{
                        "code": "required_measurement_not_control_fresh",
                        "measurement": "dc_bus_voltage_v",
                        "quality": "valid",
                        "classification": "research_usable",
                        "detail": "Optional dc-bus telemetry stale after pause",
                    }],
                    blocker_codes=["required_measurement_not_control_fresh"])
                return modified, frame
            return preflight, frame

        monkeypatch.setattr(manager, "_physical_preflight",
                            flaky_post_pause_preflight)

    url = f"/api/v1/ems/devices/{device.id}/control/"

    async def run():
        async with TestClient(TestServer(app)) as client:
            async def post(path, body):
                return await (await client.post(url + path, json=body)).json()
            started = await post(
                "session", dict(operator="test", experiment_id="shared"))
            assert started["request_status"] == "success", str(started)[:300]
            proposed = await post("propose", {"values": {"blo_w": 197}})
            assert proposed["request_status"] == "success", proposed
            review = await post("review", {})
            assert review["review"]["executable"], str(review["review"])[:500]
            result = await (await _phase2c_bound_apply_post(
                client, home.id, {"recovery_wait_s": 0})).json()
            assert result["request_status"] == "success", str(
                result.get("blockers") or result)[:1600]
            assert result["result_classification"] == "verified_readback"
            assert gateway.writes[-1] == (0x1187, [0, 0, 0, 197, 0, 400])
            timing = result["timing"]
            assert timing["dispatch_preflight_s"] >= 0
            assert timing["dispatch_preflight_attempts"] == (
                2 if stale_optional_after_pause else 1)
            assert timing["dispatch_preflight_reserve_s"] == 1.0
            assert timing["dispatch_preflight_margin_blockers"] == []

    asyncio.run(run())


def test_fault_aliases(shared):
    from ari_sofar.control.shared_frame import OwnerFrame
    manager, device, _, _ = shared
    adapter = OwnerFrame(manager.runtime, device)
    adapter.records.pop("fault_words_19_30")
    record = adapter.records["fault_words_1_18"]
    part = dict(record, raw_words=[0]*12, value={"faults":{"read_word_count":12}})
    adapter.records["fault_words_1_18_0405"] = part
    value = adapter.frame_for_device(device).measurements["fault_indicators"].value
    assert value["read_word_count"] < 24


@pytest.mark.parametrize("change", ["session", "device", "age", "future", "mask", "fault"])
def test_failed_owner_evidence(shared, change):
    manager, device, snap, client = shared
    if change == "session":
        snap["blocks"]["battery"]["provenance"]["gateway_session_id"] = "different"
    if change == "device":
        snap["device_id"] = "inverter_lab"
    if change == "age":
        snap["generated_at"] = (datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
    if change == "future":
        snap["generated_at"] = (datetime.now(timezone.utc)+timedelta(seconds=5)).isoformat()
    if change == "mask":
        snap["blocks"]["realtime_sysinfo_mask"]["raw_words"] = [0]*4
    if change == "fault":
        snap["blocks"]["fault_words_19_30"]["raw_words"][0] = 1
    frame = manager._fresh_frame_for_physical(device)
    fault = frame.measurements.get("fault_indicators")
    if change == "fault":
        assert fault.value["active"] or fault.value["unknown_active"]
    else:
        assert not fault or fault.quality != "valid" or fault.value["read_word_count"] < 24


def test_overlay_owner_masks_provenance_and_fail_closed_on_owner_error(
        shared, monkeypatch):
    from ari_sofar.control.shared_frame import overlay
    from ari_sofar.local_acquisition.client import SnapshotClientError

    manager, device, snap, client = shared
    frame = interactive._viewer_frame(manager.runtime, device)
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    evidence = {
        "configuration_readback": {
            "energy_management_mode": {
                "value": 0, "raw_words": [0], "observed_at": old,
                "kind": "diagnostics_passive_configuration"},
            "passive_manual_gdes": {
                "value": 0, "raw_words": [0, 0], "observed_at": old,
                "kind": "diagnostics_passive_configuration"},
            "passive_battery_min": {
                "value": 50, "raw_words": [0, 50], "observed_at": old,
                "kind": "diagnostics_passive_configuration"},
            "passive_battery_max": {
                "value": 150, "raw_words": [0, 150], "observed_at": old,
                "kind": "diagnostics_passive_configuration"},
            "passive_timeout": {
                "value": 0, "raw_words": [0], "observed_at": old,
                "kind": "diagnostics_passive_configuration"},
            "passive_timeout_action": {
                "value": 0, "raw_words": [0], "observed_at": old,
                "kind": "diagnostics_passive_configuration"},
        },
        "capability_evidence": {
            "remote1_mask": [15, 65535, 65535, 4095],
            "remote3_mask": [0, 1023, 65535, 65535],
            "provenance": {
                "remote_control_mask": {
                    "observed_at": old, "raw_words": [15, 65535, 65535, 4095]},
                "remote3_mask": {
                    "observed_at": old, "raw_words": [0, 1023, 65535, 65535]},
            },
        },
        "provenance": {"database_available": True},
    }
    overlaid = overlay(evidence, frame)
    masks = overlaid["capability_evidence"]
    owner_words = frame.metadata["owner_masks"]
    assert masks["remote1_mask"] == owner_words["remote_control_mask"]
    assert masks["remote3_mask"] == owner_words["remote3_mask"]
    provenance = masks["provenance"]
    expected_at = frame.metadata["owner_mask_provenance"][
        "remote_control_mask"]["observed_at"]
    assert provenance["remote_control_mask"]["observed_at"] == expected_at
    assert provenance["remote1_mask"]["observed_at"] == expected_at
    assert provenance["remote3_mask"]["observed_at"] == (
        frame.metadata["owner_mask_provenance"]["remote3_mask"]["observed_at"])
    config = overlaid["configuration_readback"]
    assert config["energy_management_mode"]["value"] == 3
    assert config["passive_battery_min"]["value"] == 100
    assert config["passive_battery_max"]["value"] == 400

    def fail_fetch():
        raise SnapshotClientError(
            "synthetic owner offline", category="snapshot_unavailable")

    monkeypatch.setattr(client, "fetch_snapshot", fail_fetch)
    failed = interactive._viewer_frame(manager.runtime, device)
    assert failed.metadata["owner_error"] == "SnapshotClientError"
    failed_overlay = overlay(evidence, failed)
    failed_config = failed_overlay["configuration_readback"]
    for key in ("energy_management_mode", "passive_manual_gdes",
                "passive_battery_min", "passive_battery_max",
                "passive_timeout", "passive_timeout_action"):
        assert key not in failed_config
    failed_masks = failed_overlay["capability_evidence"]
    assert failed_masks["remote1_mask"] is None
    assert failed_masks["remote3_mask"] is None
    assert "remote_control_mask" not in (failed_masks.get("provenance") or {})
    assert "remote3_mask" not in (failed_masks.get("provenance") or {})


def test_newer_verified_manual_readback_survives_owner_overlay(shared):
    from ari_sofar.control.shared_frame import overlay
    from ari_sofar.ems.simulator import encode_passive_setpoints

    manager, device, snap, _client = shared
    frame = interactive._viewer_frame(manager.runtime, device)
    persisted = {}
    for key, record in frame.metadata["owner_configuration"].items():
        persisted[key] = dict(record, kind="physical_command_verified_readback",
                              observed_at=datetime.now(timezone.utc).isoformat())
    words = encode_passive_setpoints(0, 150, 300)
    persisted["passive_manual_gdes"].update(value=0, raw_words=words[0:2])
    persisted["passive_battery_min"].update(value=150, raw_words=words[2:4])
    persisted["passive_battery_max"].update(value=300, raw_words=words[4:6])
    evidence = {
        "configuration_readback": persisted,
        "capability_evidence": {},
        "provenance": {},
    }
    overlaid = overlay(evidence, frame)
    config = overlaid["configuration_readback"]
    assert config["passive_battery_min"]["value"] == 150
    assert config["passive_battery_max"]["value"] == 300
    assert config["passive_battery_min"]["kind"] == (
        "physical_command_verified_readback")

    # An older verified readback is superseded by the owner publication.
    older = {}
    for key, record in persisted.items():
        older[key] = dict(
            record,
            observed_at=(datetime.now(timezone.utc) - timedelta(minutes=5)
                         ).isoformat())
    overlaid_old = overlay(
        {"configuration_readback": older, "capability_evidence": {},
         "provenance": {}}, frame)
    assert overlaid_old["configuration_readback"]["passive_battery_min"][
        "value"] == 100
    assert overlaid_old["configuration_readback"]["passive_battery_max"][
        "value"] == 400


def test_owner_snapshot_failure_fails_transfer_closed(shared, monkeypatch):
    from ari_sofar.control.ems_transfer import capture_candidate_from_runtime
    from ari_sofar.local_acquisition.client import SnapshotClientError

    manager, device, _snap, client = shared

    def fail_fetch():
        raise SnapshotClientError(
            "synthetic owner offline", category="snapshot_unavailable")

    monkeypatch.setattr(client, "fetch_snapshot", fail_fetch)
    candidate = capture_candidate_from_runtime(manager.runtime, device)
    assert candidate["ready"] is False
    assert any(str(blocker).startswith("missing_evidence_")
               for blocker in candidate["blockers"])


def test_real_owner_partial_fault_mask_on_demand_and_no_state_serial(
        tmp_path, monkeypatch):
    import threading
    import time
    from ari_sofar.local_acquisition.config import load_local_acquisition_config
    from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
    from ari_sofar.web import snapshot_views
    from test_shared_acquisition import (
        FakeReadTransport, _write_local_config, load_catalogue)

    class FixedWallClock:
        def __init__(self):
            self.wall_now = datetime.now(timezone.utc)

        def monotonic(self):
            return 0.0

        def wall(self):
            return self.wall_now

    transport = FakeReadTransport()
    transport.diagnostics = lambda: {
        "last_gateway_session_id": "owner-session-partial"}
    # ARI firmware mask: 0x0405..0x0410 (12/18) supported; 0x0411..0x0416 absent.
    transport.words[0x0400] = 16383
    transport.words[0x0401] = 65473
    transport.words[0x0402] = 1409
    transport.words[0x0403] = 65535
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir()
    config = load_local_acquisition_config(
        _write_local_config(owner_dir, pcu_enabled=False))
    clock = FixedWallClock()
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall)
    owner.run_cycle()
    snapshot = owner.snapshot()
    assert snapshot["blocks"]["fault_words_1_18"]["outcome"] == (
        "unsupported_by_mask")
    assert snapshot["blocks"]["fault_words_1_18"]["supported_addresses"] == (
        list(range(0x0405, 0x0411)))
    calls = []

    class RealOwnerSnapshotClient:
        def fetch_snapshot(self):
            return owner.snapshot()

        def request_read(self, address, quantity, *, timeout_s=4.0,
                         request_id=None):
            calls.append((address, quantity))
            holder = {}

            def worker():
                holder["result"] = owner.request_read(
                    address, quantity, timeout_s=timeout_s,
                    request_id=request_id)

            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not owner._pending:
                time.sleep(0.001)
            assert owner._pending, "on-demand read did not queue"
            sequence_before = owner.sequence
            owner.run_cycle()
            if "result" not in holder and owner._pending:
                assert owner.process_pending_read(
                    deadline_mono=owner.clock() + 10.0)
            thread.join(2.0)
            assert not thread.is_alive()
            result = holder["result"]
            assert result["snapshot_sequence"] == owner.sequence
            assert owner.sequence == sequence_before + 1
            assert result["provenance"]["gateway_session_id"] == (
                "owner-session-partial")
            return result

        def close(self):
            pass

    cat = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    device = NS(id="inverter_home", name="ARI", transport="shared_snapshot",
                model="HYD 10KTL-3PH", firmware="V120005", catalogue=cat.id)
    runtime = NS(catalogues={device.id: cat}, queries=None)
    client = RealOwnerSnapshotClient()
    monkeypatch.setattr(snapshot_views, "snapshot_client_for_device",
                        lambda _: client)
    try:
        frame = interactive._viewer_frame(runtime, device, partial=True)
        assert calls == [(0x0405, 12)]
        assert (0x0405, 12) in transport.calls
        fault = frame.measurements["fault_indicators"]
        assert fault.quality == "valid"
        assert fault.value["read_word_count"] == 24
        assert fault.value["source_blocks"] == [
            "fault_words_19_30", "fault_words_1_18_0405"]
        assert fault.value["mask_evidence"]["supported_fault_words"] == 24
        assert fault.value["mask_evidence"]["unsupported_fault_words"] == [
            f"0x{address:04X}" for address in range(0x0411, 0x0417)]
        assert fault.provenance["gateway_session_id"] == "owner-session-partial"
        # Once the owner publishes the supported prefix in its snapshot,
        # read-only state frames use that evidence without an on-demand read.
        before = list(calls)
        state_frame = interactive._viewer_frame(runtime, device)
        assert calls == before
        state_fault = state_frame.measurements["fault_indicators"]
        assert state_fault.value["read_word_count"] == 24
        # Mask-declared absent words remain an explicit mask/semantics caveat;
        # the supported words are complete and available to physical preflight.
        assert state_fault.value["coverage_complete"] is False
        assert state_fault.value["mask_evidence"][
            "supported_fault_words"] == 24
    finally:
        owner.close()


def test_fault_alias_records_deduplicate_word_count_and_active_entries(tmp_path):
    from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
    from ari_sofar.ems.adapter import ProductionMeasurementAdapter
    from ari_sofar.storage import Store
    from ari_sofar.web.queries import EvidenceQueries
    from test_interactive_control import _add_aux
    from test_commissioning_baseline import _control_service

    app, home, db, _manager, _gateway, _auth = _control_service(tmp_path)
    at = datetime.now(timezone.utc)
    store = Store(db)
    try:
        active_entry = {
            "fault_number": 1, "address": 0x0405, "bit": 0,
            "name": "GridOVP", "description": "Grid over-voltage",
            "interpreted": True}
        _add_aux(store, home.id, at, "diagnostics_fault_status", [
            ("fault_words_1_18", 0x0405, 18, tuple([1] + [0] * 17), {
                "faults": {"active": [active_entry], "unknown_active": [],
                           "read_word_count": 18}}, "success"),
            ("fault_words_1_18_0405", 0x0405, 12, tuple([1] + [0] * 11), {
                "faults": {"active": [dict(active_entry)],
                           "unknown_active": [], "read_word_count": 12}},
             "success"),
            ("fault_words_19_30", 0x0432, 12, (0,) * 12, {
                "faults": {"active": [], "unknown_active": [],
                           "read_word_count": 12}}, "success"),
        ])
    finally:
        store.close()
    adapter = ProductionMeasurementAdapter(EvidenceQueries(db))
    frame = adapter.frame_for_device(
        home, now=(at + timedelta(seconds=1)).isoformat(),
        validation_options={"freshness_policy": DEFAULT_FRESHNESS_POLICY})
    faults = frame.measurements["fault_indicators"].value
    assert faults["read_word_count"] == 30
    assert len(faults["active"]) == 1
    assert faults["active"][0]["fault_number"] == 1
    assert faults["coverage_complete"] is True
    assert faults["source_blocks"] == [
        "fault_words_19_30", "fault_words_1_18", "fault_words_1_18_0405"]

    # Conflicting alias words are never silently reconciled into complete coverage.
    later = at + timedelta(seconds=1)
    store = Store(db)
    try:
        _add_aux(store, home.id, later, "diagnostics_fault_status", [
            ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12, {
                "faults": {"active": [], "unknown_active": [],
                           "read_word_count": 12}}, "success"),
        ])
    finally:
        store.close()
    conflict_frame = adapter.frame_for_device(
        home, now=(later + timedelta(seconds=1)).isoformat(),
        validation_options={"freshness_policy": DEFAULT_FRESHNESS_POLICY})
    conflict = conflict_frame.measurements["fault_indicators"].value
    assert conflict["read_word_count"] == 0
    assert conflict["coverage_complete"] is False


def test_manual_guard_uses_real_published_execution_and_budget_separation(
        tmp_path):
    from test_ems_autonomous_execution import _controller
    from ari_sofar.control.shared_frame import manual_guard

    controller, gateway, ownership, clock = _controller(tmp_path / "ems")
    device = NS(id="inverter_home", transport="shared_snapshot")
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        writes_after_start = len(gateway.write_attempts)
        assert writes_after_start == 2
        original_snapshot_path = controller.state_store.path.parent / (
            "original-snapshot.json")
        original_snapshot_bytes = original_snapshot_path.read_bytes()
        active = controller.published_execution_status()
        box = {"status": active}
        proxy = NS(
            config=NS(enabled=True, status_token_file="synthetic"),
            client=NS(request=lambda *a, **k: box["status"]))
        runtime = NS(ems_controller_proxy=proxy)
        blocked = manual_guard(runtime, device)
        assert blocked["blocked"] is True
        assert blocked["state"] == "active_regulation"
        assert blocked["held"] is True
        assert blocked["limit"] == 10
        assert blocked["used"] == 2
        assert blocked["reserve"] == 2
        assert "Manual Control" in blocked["reason"]
        assert len(gateway.write_attempts) == writes_after_start

        manual = controller.manual_control_ems()
        assert manual["request_status"] == "success", manual
        assert manual["manual_handover_ready"] is True
        box["status"] = controller.published_execution_status()
        fresh_status = box["status"]
        released = manual_guard(runtime, device)
        assert released["blocked"] is False
        assert released["state"] == "manual_ownership"
        assert released["held"] is False
        assert released["used"] == 2
        assert isinstance(released["reserve"], int)
        assert released["reserve"] > 0
        assert ownership.holder is None
        # Manual handover does not consume or reset the autonomous budget.
        assert controller.execution_status()["write_count_boot"] == 2
        assert len(gateway.write_attempts) == writes_after_start
        # The autonomous controller's restoration snapshot remains separate.
        assert original_snapshot_path.read_bytes() == original_snapshot_bytes

        # Stale execution publication blocks manual control until re-evaluated.
        clock.advance(100.0)
        box["status"] = controller.published_execution_status()
        assert manual_guard(runtime, device)["blocked"] is True
        # An unresolved write likewise blocks even in manual ownership.
        box["status"] = dict(fresh_status, unresolved_write={"register": 1})
        assert manual_guard(runtime, device)["blocked"] is True
        # Disabled/unavailable proxy fails closed.
        assert manual_guard(NS(ems_controller_proxy=NS(
            config=NS(enabled=False))), device)["blocked"] is True
    finally:
        gateway.write_attempts.clear()
        ownership.holder = None
        controller.close()


def test_research_baseline_and_live_metrics_exclude_stale_values():
    from ari_sofar.control.interactive import _fresh_live_metrics
    from ari_sofar.control.research_policy import (
        _default_research_envelope, _new_research_energy_sample,
        _research_values_from_live)

    stale = {"quality": "stale", "control_fresh": False}
    normalized = {}
    for name in (
            "pcc_active_power_total_w", "pcc_l1_active_power_w",
            "pcc_l2_active_power_w", "pcc_l3_active_power_w",
            "battery_power_w", "battery_voltage_v", "battery_current_a",
            "battery_soc_pct", "battery_temperature_c", "pv_power_w",
            "dc_bus_voltage_v", "l1_active_power_w", "l2_active_power_w",
            "l3_active_power_w", "inverter_active_power_total_w",
            "load_power_w", "load_active_power_total_w",
            "load_l1_active_power_w", "load_l2_active_power_w",
            "load_l3_active_power_w"):
        normalized[name] = {"value": 100.0, **stale}
    computed = {
        "pcc_total_w": 100.0, "pcc_l1_active_power_w": 30.0,
        "pcc_l2_active_power_w": 30.0, "pcc_l3_active_power_w": 40.0,
        "battery_power_w": 90.0, "battery_charge_power_w": 90.0,
        "battery_discharge_power_w": 0.0, "inverter_l1_active_power_w": 50.0,
        "inverter_l2_active_power_w": 50.0, "inverter_l3_active_power_w": 50.0,
        "inverter_active_power_total_w": 150.0, "pv_power_w": 20.0,
        "load_active_power_total_w": 10.0, "pcc_positive_phase_power_w": 100.0,
        "phase_cancellation": "none",
    }
    live = {"timestamp": datetime.now(timezone.utc).isoformat(),
            "normalized": normalized, "computed": computed}
    values = _research_values_from_live(live)
    assert values["pcc_total_w"] is None
    assert values["battery_power_w"] is None
    assert values["battery_charge_power_w"] is None
    assert values["battery_discharge_power_w"] is None
    assert values["inverter_l1_active_power_w"] is None
    assert values["battery_voltage_v"] is None
    samples = _new_research_energy_sample(live)
    assert all(value is None for value in samples["values"].values())
    metrics = _fresh_live_metrics(live)
    assert metrics["pcc_total_w"] is None
    assert metrics["battery_power_w"] is None
    assert metrics["pcc_positive_phase_power_w"] is None
    session = {
        "original": {},
        "baseline_metrics": {"pcc_total_w": 123.0,
                             "pcc_l1_active_power_w": 40.0,
                             "pcc_l2_active_power_w": 40.0,
                             "pcc_l3_active_power_w": 43.0},
        "baseline": {
            "captured_at": live["timestamp"],
            "normalized": {
                "pcc_active_power_total_w": {"value": 123.0, **stale},
                "pcc_l1_active_power_w": {"value": 40.0, **stale},
                "pcc_l2_active_power_w": {"value": 40.0, **stale},
                "pcc_l3_active_power_w": {"value": 43.0, **stale},
            },
        },
    }
    envelope = _default_research_envelope(session)
    assert envelope["baseline_total_import_w"] == 0.0
    assert envelope["baseline_phase_import_w"] == [0.0, 0.0, 0.0]

    fresh_normalized = {
        name: {"value": 100.0, "quality": "valid", "control_fresh": True}
        for name in normalized}
    fresh_live = {"timestamp": live["timestamp"],
                  "normalized": fresh_normalized, "computed": computed}
    fresh_values = _research_values_from_live(fresh_live)
    assert fresh_values["pcc_total_w"] == 100.0
    assert fresh_values["battery_charge_power_w"] == 90.0
    assert fresh_values["inverter_l1_active_power_w"] == 50.0


def test_shared_schedule_apply_without_operating_mode_scope(
        shared, tmp_path, monkeypatch):
    import asyncio
    import json
    from dataclasses import replace
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import CommunicationInterface
    from ari_sofar.control.shared_frame import manual_guard
    from test_commissioning_baseline import (
        _control_service, _phase2c_bound_apply_post)

    _manager, _device, snap, client = shared
    app, home, db, manager, gateway, auth = _control_service(tmp_path)
    authorization = json.loads(auth.read_text())
    authorization["allowed_commands"] = [
        scope for scope in authorization["allowed_commands"]
        if scope.get("kind") == "passive_schedule"]
    auth.write_text(json.dumps(authorization))
    auth.chmod(0o600)
    runtime = manager.runtime
    remote = CommunicationInterface(
        "direct", transport="remote_rtu", address="127.0.0.1",
        port=18080, gateway_channel="inverter_1", use_tls=False)
    local = CommunicationInterface(
        "owner", transport="shared_snapshot", address="127.0.0.1",
        port=18082, use_tls=False)
    device = replace(home, transport="shared_snapshot",
                     interfaces=(remote, local), active_interface="owner",
                     port=18082)
    runtime.settings = replace(
        runtime.settings, devices=(device, runtime.settings.devices[1]))
    gateway.registers.update({0x1110: [3], 0x1187: [0, 0, 0, 100, 0, 400]})
    readbacks = []
    original_read = gateway.readback

    def read(**kwargs):
        readbacks.append((kwargs["register_address"], kwargs["register_width"]))
        envelope = original_read(**kwargs)
        envelope["gateway_session_id"] = "test-session"
        return envelope

    gateway.readback = read
    status = dict(
        unresolved_write=None, restoration_failed=False,
        state="manual_ownership", ownership={"held": False},
        active_regulation=False,
        status_publication={"fresh": True, "execution_status_fresh": True},
        write_count_boot=0, max_writes_per_boot=10,
        restoration_write_required=False)
    monkeypatch.setattr(interactive, "manual_guard", lambda rt, d: manual_guard(
        NS(ems_controller_proxy=NS(
            config=NS(enabled=True, status_token_file="fake"),
            client=NS(request=lambda *a, **k: status))), d))
    client.acquire_ownership = lambda *a, **kw: {"mode": "manual_control"}
    client.release_ownership = lambda *a, **kw: {}
    monkeypatch.setattr(manager, "_local_ownership_client", lambda d: client)
    url = f"/api/v1/ems/devices/{device.id}/control/"

    async def run():
        async with TestClient(TestServer(app)) as client_http:
            async def post(path, body):
                return await (await client_http.post(
                    url + path, json=body)).json()
            started = await post("session", {
                "operator": "test", "experiment_id": "schedule-only"})
            assert started["request_status"] == "success", str(started)[:300]
            await post("propose", {"values": {"blo_w": 197}})
            review = await post("review", {})
            assert review["review"]["executable"], str(review["review"])[:600]
            result = await (await _phase2c_bound_apply_post(
                client_http, home.id, {"recovery_wait_s": 0})).json()
            assert result["request_status"] == "success", str(result)[:1000]
            assert gateway.writes[-1] == (
                0x1187, [0, 0, 0, 197, 0, 400])
            assert (0x1110, 1) not in readbacks
            snap["blocks"]["passive_schedule"]["raw_words"] = (
                gateway.registers[0x1187])
            restored = await post("restore", {"recovery_wait_s": 0})
            assert restored.get("restoration_verified") is True, str(
                restored)[:1000]
            assert gateway.writes[-1] == (
                0x1187, [0, 0, 0, 100, 0, 400])
            assert (0x1110, 1) not in readbacks
    asyncio.run(run())


def test_shared_verify_control_preflight_does_not_wake_viewer_on_demand(
        shared, tmp_path):
    manager, device, _snap, _client = shared
    priority_calls = []

    class ControlStub:
        def request_priority_refresh(self, *args, **kwargs):
            priority_calls.append((args, kwargs))
            raise AssertionError("shared snapshot must not wake worker on-demand")

        def priority_refresh_pending(self):
            return False

        def snapshot(self):
            return {"actual": "online", "requested": True, "in_flight": 0}

    import threading
    manager._lifecycle_condition = threading.RLock()
    manager._shutting_down = False
    manager._lock = threading.RLock()
    manager._sessions = {}
    manager.physical_refresh_wait_s = 1.0
    runtime = manager.runtime
    runtime.settings = NS(devices=(device,))
    runtime.ownership = object()
    runtime.queries = NS(path=str(tmp_path / "legacy-unused.sqlite"))
    runtime.controls = {device.id: ControlStub()}
    device.poll_interval = 1.0
    result = manager.verify_control_preflight(
        device.id, {"iterations": 1, "restoration_iterations": 0,
                    "refresh_wait_s": 0.5})
    assert result["request_status"] == "success", result
    assert priority_calls == []
    assert result["all_telemetry_fresh"] is True, result
    assert result["normal_acquisition_resumed"] is True
    assert result["results"], result


def test_recovery_capture_flag_update_rejects_corrupted_digest(tmp_path):
    from ari_sofar.command.physical import build_physical_snapshot_from_readback
    from ari_sofar.command.recovery import _digest
    manager = object.__new__(interactive.InteractiveControlManager)
    db_path = tmp_path / "viewer.sqlite"
    db_path.write_text("", encoding="utf-8")
    manager.runtime = NS(queries=NS(path=str(db_path)))
    captures = tmp_path / "control-recovery-snapshots"
    captures.mkdir()
    snapshot = build_physical_snapshot_from_readback({
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "raw_words": {0x1110: [0], 0x1184: [0, 0], 0x1187: [0] * 6}})
    original_values = {"energy_storage_mode": 0, "gdes_w": 0,
                       "blo_w": 0, "bup_w": 0}
    capture = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-digest-audit",
        "audit_session_id": "audit-digest-audit",
        "device_id": "inverter_home",
        "original_values": original_values,
        "current_verified_values": dict(original_values),
        "physical_snapshot": snapshot,
        "snapshot_integrity_sha256": snapshot["integrity_sha256"],
        "feed_in_limit_used": False,
        "extended_schedule_used": False,
        "remote_on_off_used": False,
        "peak_shaving_thresholds_used": False,
    }
    capture["capture_sha256"] = _digest(capture)
    path = captures / (capture["session_id"] + ".json")
    path.write_text(__import__("json").dumps(capture), encoding="utf-8")
    path.chmod(0o600)
    original = path.read_bytes()
    corrupted = dict(capture)
    corrupted["feed_in_limit_used"] = True
    path.write_text(__import__("json").dumps(corrupted), encoding="utf-8")
    path.chmod(0o600)
    before = path.read_bytes()
    with pytest.raises(interactive.RecoveryCapturePersistenceError,
                       match="digest mismatch"):
        manager._mark_recovery_capture(
            {"session_id": capture["session_id"]}, "feed_in_limit_used")
    assert path.read_bytes() == before
    # A valid owner-only capture is updated and re-signed atomically.
    path.write_bytes(original)
    path.chmod(0o600)
    manager._mark_recovery_capture(
        {"session_id": capture["session_id"]}, "feed_in_limit_used")
    updated = __import__("json").loads(path.read_text(encoding="utf-8"))
    assert updated["feed_in_limit_used"] is True
    digest = updated.pop("capture_sha256")
    assert digest == _digest(updated)


def test_physical_command_audit_exception_releases_gate_and_channel_lock(
        tmp_path, monkeypatch):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from test_commissioning_baseline import (
        _control_service, _phase2c_bound_apply_post,
    )
    from test_unbalanced_support_physical import _refresh_telemetry_timestamps
    from ari_sofar.web.keys import RUNTIME

    app, home, _production, manager, _gateway, _auth = _control_service(tmp_path)
    runtime = app[RUNTIME]
    control = runtime.controls[home.id]
    original_event = manager._physical_audit_event

    def failing_event(session, event_type, payload):
        if event_type == "physical_command_attempt_prepared":
            raise RuntimeError("synthetic audit persistence failure")
        return original_event(session, event_type, payload)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "gate-release-audit"})).json()
            assert started["request_status"] == "success", started
            _refresh_telemetry_timestamps(
                runtime.queries.path, home.id)
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"blo_w": 100, "bup_w": 400}})).json()
            assert proposed["request_status"] == "success", proposed
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            monkeypatch.setattr(
                manager, "_physical_audit_event", failing_event)
            response = await _phase2c_bound_apply_post(
                client, home.id, {"recovery_wait_s": 0})
            assert response.status >= 400 or (
                await response.json()).get("request_status") != "success"
            assert control.requested is True
            assert control.actual == "online"
            lock = manager._physical_channel_lock_for(home)
            assert lock.acquire(blocking=False) is True
            lock.release()
        finally:
            await client.close()
    asyncio.run(run())


def test_labor_manual_apply_blocked_before_local_handover_until_controller_release(
        shared, tmp_path, monkeypatch):
    import asyncio
    import copy
    import json
    from dataclasses import replace
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import CommunicationInterface
    from ari_sofar.local_acquisition.client import SnapshotClientError
    from ari_sofar.web import snapshot_views
    from test_commissioning_baseline import (
        _control_service, _phase2c_bound_apply_post, _seed_zero_schedule)
    from test_unbalanced_support_physical import RecordingAcquisitionControl

    _manager, _device, snap, _owner_client = shared
    app, home, production, manager, gateway, auth_path = _control_service(
        tmp_path)
    _seed_zero_schedule(production, "inverter_lab")
    runtime = manager.runtime
    lab = next(device for device in runtime.settings.devices
               if device.id == "inverter_lab")
    remote = CommunicationInterface(
        "direct", transport="remote_rtu", address="127.0.0.1",
        port=18080, gateway_channel="inverter_1", use_tls=False)
    local = CommunicationInterface(
        "owner", transport="shared_snapshot", address="127.0.0.1",
        port=18082, use_tls=False)
    lab_device = replace(
        lab, name="Labor synthetic", model="HYD 10KTL-3PH",
        firmware="V112351", protocol_version="01.08",
        transport="shared_snapshot", interfaces=(remote, local),
        active_interface="owner", address="127.0.0.1", port=18082,
        control_enabled=True,
        control_commissioned_commands=(
            "operating_mode", "passive_schedule", "remote_power_block",
            "feed_in_limit", "remote_on_off"))
    runtime.settings = replace(
        runtime.settings, devices=(home, lab_device))
    runtime.controls[lab_device.id] = RecordingAcquisitionControl()
    lab_snapshot = copy.deepcopy(snap)
    lab_snapshot["device_id"] = "inverter_lab"
    for block in (lab_snapshot.get("blocks") or {}).values():
        provenance = block.get("provenance")
        if isinstance(provenance, dict) and "device_id" in provenance:
            provenance["device_id"] = "inverter_lab"
    client_snapshot = NS(
        fetch_snapshot=lambda: lab_snapshot, close=lambda: None)
    monkeypatch.setattr(
        snapshot_views, "snapshot_client_for_device",
        lambda _device: client_snapshot)

    authorization = json.loads(auth_path.read_text())
    authorization.update(
        device_id="inverter_lab", firmware="V112351",
        protocol_version="01.08")
    lab_auth_path = auth_path.with_name(
        f"{auth_path.stem}-inverter_lab{auth_path.suffix}")
    lab_auth_path.write_text(json.dumps(authorization))
    lab_auth_path.chmod(0o600)
    gateway.registers.update({
        0x1110: [3], 0x1187: [0, 0, 0, 100, 0, 400],
    })
    lab_status_box = {"status": {
        "device_id": "inverter_lab",
        "status_publication": {
            "fresh": True, "execution_status_fresh": True},
        "state": "active_regulation", "active_regulation": True,
        "ownership": {"held": True}, "write_count_boot": 2,
        "max_writes_per_boot": 8, "restoration_write_reserve": 1,
        "restoration_required": True, "unresolved_write": None,
        "restoration_failed": False,
        "state_persistence_failed": False,
        "execution_state_corrupt": False, "recovery_required": False,
    }}
    lab_proxy = NS(
        config=NS(enabled=True, status_token_file="toshi-status.token"),
        client=NS(request=lambda *args, **kwargs: lab_status_box["status"]))
    runtime.ems_controller_proxies = {"inverter_lab": lab_proxy}

    handover_calls = []

    class LocalOwnershipClient:
        def acquire_ownership(self, *args, **kwargs):
            handover_calls.append((args, kwargs))
            raise SnapshotClientError(
                "synthetic local acquisition ownership conflict",
                category="ownership_conflict")

        def release_ownership(self, *args, **kwargs):
            return {}

        def close(self):
            return None

    monkeypatch.setattr(
        manager, "_local_ownership_client",
        lambda _device: LocalOwnershipClient())

    original_preflight = manager._physical_preflight

    def ready_preflight(*args, **kwargs):
        preflight, frame = original_preflight(*args, **kwargs)
        ready = dict(preflight)
        ready.update(ready=True, status="READY",
                     blockers=[], blocker_codes=[])
        return ready, frame

    monkeypatch.setattr(manager, "_physical_preflight", ready_preflight)
    monkeypatch.setattr(
        interactive, "_dispatch_required_measurements",
        lambda *args, **kwargs: ())
    url = f"/api/v1/ems/devices/{lab_device.id}/control/"

    async def run():
        async with TestClient(TestServer(app)) as client:
            async def post(path, body):
                return await (await client.post(
                    url + path, json=body)).json()

            started = await post("session", {
                "operator": "test", "experiment_id": "labor-handover"})
            assert started["request_status"] == "success", str(started)[:500]
            assert started["state"]["manual_research"]["ems_guard"][
                "blocked"] is True
            await post("propose", {"values": {"blo_w": 197}})
            review = await post("review", {})
            assert review["review"]["executable"], str(review)[:1200]
            blocked = await (await _phase2c_bound_apply_post(
                client, lab_device.id, {"recovery_wait_s": 0})).json()
            assert blocked["request_status"] == "failure"
            assert blocked["status"] == "REFUSED_LOCAL_ACQUISITION_HANDOVER"
            assert blocked["error_category"] == "manual_handover_required"
            assert blocked["physical_transmission"] is False
            assert handover_calls == []
            assert not gateway.writes

            # Simulate verified release by Toshi's controller. Only now may
            # the apply proceed to the local-acquisition lease handover.
            lab_status_box["status"].update(
                state="manual_ownership", active_regulation=False,
                ownership={"held": False})
            await post("review", {})
            after_release = await (await _phase2c_bound_apply_post(
                client, lab_device.id, {"recovery_wait_s": 0})).json()
            assert after_release["request_status"] == "failure"
            assert handover_calls, (
                after_release.get("status"),
                after_release.get("error_category"),
                after_release.get("message"),
                [item.get("code") for item in
                 (after_release.get("blockers") or [])])
            assert after_release["error_category"] == (
                "local_acquisition_ownership_handover_failed")
            assert not gateway.writes

    asyncio.run(run())


def test_published_partial_fault_snapshot_serves_viewer_while_paused(
        tmp_path, monkeypatch):
    from ari_sofar.local_acquisition.ownership import MANUAL_CONTROL
    from ari_sofar.web import snapshot_views
    from test_shared_acquisition import FakeReadTransport

    clock = FakeClock(datetime.now(timezone.utc) - timedelta(seconds=2))
    transport = FakeReadTransport()
    transport.diagnostics = lambda: {
        "last_gateway_session_id": "owner-session-partial"}
    transport.words[0x0400] = 16383
    transport.words[0x0401] = 65473
    transport.words[0x0402] = 1409
    transport.words[0x0403] = 65535
    (tmp_path / "owner").mkdir()
    owner, _ = _owner(tmp_path / "owner", transport, clock, pcu_enabled=False)
    calls = []
    box = {}

    class Client:
        def fetch_snapshot(self):
            return box["snapshot"]

        def request_read(self, address, quantity, **_kwargs):
            calls.append((address, quantity))
            return {
                "request_status": "failure",
                "error_category": "ownership_paused",
                "error": "local acquisition yielded to manual ownership",
                "raw_words": None,
                "source": "local_acquisition",
            }

        def close(self):
            pass

    monkeypatch.setattr(snapshot_views, "snapshot_client_for_device",
                        lambda _: Client())
    cat = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    device = NS(id="inverter_home", name="ARI", transport="shared_snapshot",
                model="HYD 10KTL-3PH", firmware="V120005", catalogue=cat.id)
    runtime = NS(catalogues={device.id: cat}, queries=None)
    try:
        owner.run_cycle()
        clock.advance(1.0)
        owner.run_cycle()
        owner.ownership.acquire(
            MANUAL_CONTROL, "operator", ttl_s=30.0,
            reason="synthetic manual control")
        clock.advance(1.0)
        paused = owner.run_cycle()
        assert paused["paused_for_ownership"] is True
        assert paused["blocks"]["fault_words_1_18"]["outcome"] == (
            "unsupported_by_mask")
        child = paused["blocks"]["fault_words_1_18_0405"]
        assert child["outcome"] == "success"
        assert child["fresh"] is True
        box["snapshot"] = paused
        for partial in (False, True):
            frame = interactive._viewer_frame(
                runtime, device, partial=partial)
            assert calls == []
            fault = frame.measurements["fault_indicators"]
            assert fault.quality == "valid"
            assert fault.value["read_word_count"] == 24
            assert fault.value["coverage_complete"] is False
            assert fault.value["source_blocks"] == [
                "fault_words_19_30", "fault_words_1_18_0405"]
            assert fault.value["mask_evidence"][
                "supported_fault_words"] == 24
        # Absent partial evidence remains explicitly incomplete/fail-closed.
        missing = dict(paused)
        missing["blocks"] = dict(paused["blocks"])
        missing["blocks"].pop("fault_words_1_18_0405")
        box["snapshot"] = missing
        frame_missing = interactive._viewer_frame(
            runtime, device, partial=True)
        missing_fault = frame_missing.measurements["fault_indicators"]
        assert missing_fault.value["read_word_count"] < 24
        assert missing_fault.value["coverage_complete"] is False
        assert calls == [(0x0405, 12)]
    finally:
        owner.close()
