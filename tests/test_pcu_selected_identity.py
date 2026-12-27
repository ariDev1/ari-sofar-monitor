"""Focused synthetic tests for Labor read-only selected PCU identity."""
from __future__ import annotations

from pathlib import Path

import pytest

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device
from ari_sofar.local_acquisition.pcu_persistence import (
    PCU_SELECTED_IDENTITY_FILENAME, PcuPersistenceError,
    PcuSelectedIdentityStore, build_pcu_selected_identity_result,
)
from ari_sofar.transport.errors import TransportConnectionLostError
from ari_sofar.web.snapshot_views import snapshot_to_latest

from test_shared_acquisition import (
    ROOT, FakeClock, FakeReadTransport, _owner,
)


def _ascii_words(text: str) -> list[int]:
    data = text.encode("ascii").ljust(20, b"\x00")[:20]
    return [(data[index] << 8) | data[index + 1]
            for index in range(0, 20, 2)]


STAGE1_IDENTITY = [1] + _ascii_words("SQ200402K5C233091358")
STAGE1_WORDS = {
    0x6004: 2,
    **{0x6010 + index: word
       for index, word in enumerate(STAGE1_IDENTITY)},
}
STAGE1_WORDS.update({
    0x6044: 1, 0x6020: 2, 0x6021: 34, 0x6022: 29,
    0x602C: 4002, 0x602D: 527, 0x602E: 10, 0x602F: 5,
})


class _PcuIdentityTransport(FakeReadTransport):
    def __init__(self, words=None, *, connection_lost_once=None,
                 diagnostics_session=None):
        merged = dict(STAGE1_WORDS)
        if words:
            merged.update(words)
        super().__init__(merged)
        self.connection_lost_once = connection_lost_once
        self._session = diagnostics_session

    def read_holding_registers(self, address, quantity):
        if self.connection_lost_once is not None and \
                address == self.connection_lost_once:
            self.connection_lost_once = None
            self.calls.append((address, quantity))
            raise TransportConnectionLostError("synthetic connection lost")
        return super().read_holding_registers(address, quantity)

    def diagnostics(self):
        return {"last_gateway_session_id": self._session}


def _labor_owner(tmp_path: Path, transport, clock=None, **overrides):
    params = dict(
        device_id="inverter_lab",
        owner_id="toshi-local-acquisition",
        pcu_enabled=True,
        pcu_selected_identity_enabled=True,
        pcu_interval_s=30.0,
        pcu_identity_interval_s=300.0,
    )
    params.update(overrides)
    return _owner(tmp_path, transport, clock, **params)


def _viewer_device(tmp_path: Path) -> Device:
    return Device(
        id="inverter_lab", name="Labor", transport="shared_snapshot",
        address="127.0.0.1", port=18083,
        token_file=str(tmp_path / "api.token"), use_tls=False,
        enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 8KTL-3PH", firmware="V112351",
        protocol_version="01.08", poll_interval=1.0)


def test_selected_identity_readonly_acquire_persist_publish_and_energy(tmp_path):
    clock = FakeClock()
    transport = _PcuIdentityTransport()
    owner, _ = _labor_owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
        pcu_calls = [(address, quantity) for address, quantity in transport.calls
                     if 0x6000 <= address <= 0x60FF]
        assert pcu_calls == [
            (0x6044, 1), (0x6004, 1), (0x6010, 11),
            (0x6020, 3), (0x602C, 4), (0x6044, 1),
        ]
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["consistent"] is True
        assert check["attribution"] == "verified"
        assert check["identity_verified"] is True
        assert check["identity_serial_ascii"] == "SQ200402K5C233091358"
        assert check["identity_source"] == "pcu_selected_identity_last_verified"
        selected = check["selected_identity"]
        assert selected["mode"] == "read_only_selected_identity"
        assert selected["verification_performed"] is True
        assert selected["verified"] is True
        assert selected["population"] == 2
        assert selected["population_raw_words"] == [2]
        assert selected["module_id"] == 1
        assert selected["serial_ascii"] == "SQ200402K5C233091358"
        assert selected["identity_raw_words"] == STAGE1_IDENTITY
        assert selected["no_selector_write"] is True
        for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
            assert snapshot["blocks"][name]["outcome"] == "success"
            assert snapshot["blocks"][name]["fresh"] is True
        assert snapshot["blocks"]["pcu_electrical"]["raw_words"] == \
            [4002, 527, 10, 5]

        persisted = owner.pcu_selected_identity_store.path
        assert persisted.name == PCU_SELECTED_IDENTITY_FILENAME
        assert persisted.stat().st_mode & 0o077 == 0
        record = owner.pcu_selected_identity_store.load()
        assert record["selector"] == 1 and record["population"] == 2
        assert record["module_id"] == 1
        assert record["serial_ascii"] == "SQ200402K5C233091358"
        assert record["identity_raw_words"] == STAGE1_IDENTITY
        assert record["population_raw_words"] == [2]
        assert record["selector_before_raw"] == [1]
        assert record["selector_after_raw"] == [1]
        assert record["gateway_session_id"] is None

        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
        latest = snapshot_to_latest(snapshot, _viewer_device(tmp_path), catalogue)
        by_name = {item["name"]: item for item in latest["measurements"]}
        assert by_name["pcu_selector"]["value"] == 1
        assert by_name["pcu_selected_state_code"]["value"] == 2
        assert by_name["pcu_selected_internal_temperature_c"]["value"] == 34
        assert by_name["pcu_selected_radiator1_temperature_c"]["value"] == 29
        assert by_name["pcu_selected_hv_voltage_v"]["value"] == pytest.approx(400.2)
        assert by_name["pcu_selected_lv_voltage_v"]["value"] == pytest.approx(52.7)
        assert by_name["pcu_selected_lv_current_a"]["value"] == pytest.approx(1.0)
        assert by_name["pcu_selected_lv_power_w"]["value"] == pytest.approx(50.0)
        assert by_name["pcu_selected_lv_power_w"]["fresh"] is True

        # Next 30 s group reuses fresh identity (no population/identity reads).
        calls_before = len(transport.calls)
        clock.advance(30.0)
        snapshot2 = owner.run_cycle()
        next_pcu = [(address, quantity)
                    for address, quantity in transport.calls[calls_before:]
                    if 0x6000 <= address <= 0x60FF]
        assert next_pcu == [
            (0x6044, 1), (0x6020, 3), (0x602C, 4), (0x6044, 1)]
        assert snapshot2["blocks"]["pcu_selector"]["selector_check"][
            "selected_identity"]["verification_performed"] is False
        assert owner.runtime.energy.counters[
            "integrated_pcu_1_lv_charge_wh"]["value_wh"] == pytest.approx(
                50.0 * 30.0 / 3600.0)
        assert "integrated_pcu_2_lv_charge_wh" not in owner.runtime.energy.counters
    finally:
        owner.close()


def test_selected_identity_persists_reverifies_after_restart_and_expiry(tmp_path):
    clock = FakeClock()
    transport = _PcuIdentityTransport()
    owner, _ = _labor_owner(tmp_path, transport, clock)
    try:
        owner.run_cycle()
        first_record = owner.pcu_selected_identity_store.load()
    finally:
        owner.close()

    # Fresh process must reverify even though a valid persisted record exists.
    clock2 = FakeClock()
    transport2 = _PcuIdentityTransport()
    owner2, _ = _labor_owner(tmp_path, transport2, clock2)
    try:
        assert owner2._pcu_selected_identity_record is not None
        snapshot = owner2.run_cycle()
        pcu_calls = [(address, quantity)
                     for address, quantity in transport2.calls
                     if 0x6000 <= address <= 0x60FF]
        assert (0x6004, 1) in pcu_calls and (0x6010, 11) in pcu_calls
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["identity_verified"] is True
        assert check["selected_identity"]["verification_performed"] is True
        # Due at 300 s: next due group reverifies before publishing.
        calls_before = len(transport2.calls)
        clock2.advance(300.0)
        snapshot2 = owner2.run_cycle()
        due_calls = [(address, quantity)
                     for address, quantity in transport2.calls[calls_before:]
                     if 0x6000 <= address <= 0x60FF]
        assert (0x6004, 1) in due_calls and (0x6010, 11) in due_calls
        assert snapshot2["blocks"]["pcu_selector"]["selector_check"][
            "identity_verified"] is True
        assert owner2.pcu_selected_identity_store.load()["serial_ascii"] == \
            first_record["serial_ascii"]
    finally:
        owner2.close()


def test_selected_identity_withholds_invalid_population_selector_and_mismatch(
        tmp_path):
    clock = FakeClock()
    transport = _PcuIdentityTransport(words={0x6004: 0})
    owner, _ = _labor_owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["attribution"] == "withheld"
        assert check["identity_verified"] is False
        assert check["selected_identity"]["verification_performed"] is True
        assert check["selected_identity"]["verified"] is False
        for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
            block = snapshot["blocks"][name]
            assert block["outcome"] == "attribution_withheld"
            assert block["fresh"] is False
            assert block["raw_words"] is None
            assert block["withheld_raw_words"] is not None
        assert not owner.pcu_selected_identity_store.path.exists()
        # Repair population; next due group (needs verification persists) works.
        transport.words[0x6004] = 2
        calls_before = len(transport.calls)
        clock.advance(30.0)
        recovered = owner.run_cycle()
        recovered_calls = [(address, quantity)
                           for address, quantity in transport.calls[calls_before:]
                           if 0x6000 <= address <= 0x60FF]
        assert (0x6004, 1) in recovered_calls and (0x6010, 11) in recovered_calls
        assert recovered["blocks"]["pcu_selector"]["selector_check"][
            "identity_verified"] is True
        assert owner.pcu_selected_identity_store.path.exists()

        # Same selector but different serial is an identity mismatch; withhold,
        # retain the previously verified record, and never overwrite it.
        original = owner.pcu_selected_identity_store.load()
        changed = [1] + _ascii_words("SQ200402K5C999999999")
        for index, word in enumerate(changed):
            transport.words[0x6010 + index] = word
        clock.advance(300.0)
        mismatch = owner.run_cycle()
        check = mismatch["blocks"]["pcu_selector"]["selector_check"]
        assert check["attribution"] == "withheld"
        assert check["identity_verified"] is False
        assert check["selected_identity"]["verified"] is False
        assert mismatch["blocks"]["pcu_electrical"]["outcome"] == \
            "attribution_withheld"
        assert owner.pcu_selected_identity_store.load() == original
    finally:
        owner.close()


def test_selected_identity_reverifies_after_connection_loss_and_session_change(
        tmp_path):
    clock = FakeClock()
    transport = _PcuIdentityTransport(diagnostics_session="session-1")
    owner, _ = _labor_owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
        assert snapshot["blocks"]["pcu_electrical"]["fresh"] is True
        assert owner.pcu_selected_identity_store.load()["gateway_session_id"] == \
            "session-1"

        # Connection loss in an essential read immediately withholds stale
        # selected PCU blocks and schedules a fresh read-only verification on
        # the next successful cycle.
        transport.connection_lost_once = 0x0480
        clock.advance(1.0)
        failed = owner.run_cycle()
        assert failed["blocks"]["pcu_electrical"]["outcome"] == \
            "attribution_withheld"
        assert failed["blocks"]["pcu_electrical"]["fresh"] is False
        assert failed["blocks"]["pcu_electrical"]["withheld_raw_words"] == \
            [4002, 527, 10, 5]
        assert owner._pcu_selected_identity_needs_verification is True
        calls_before = len(transport.calls)
        clock.advance(1.0)
        recovered = owner.run_cycle()
        recovered_calls = [(address, quantity)
                           for address, quantity in transport.calls[calls_before:]
                           if 0x6000 <= address <= 0x60FF]
        assert (0x6004, 1) in recovered_calls and (0x6010, 11) in recovered_calls
        assert recovered["blocks"]["pcu_electrical"]["fresh"] is True
        assert recovered["blocks"]["pcu_selector"]["selector_check"][
            "selected_identity"]["verification_performed"] is True

        # Gateway session change forces reverification before publishing.
        transport._session = "session-2"
        calls_before = len(transport.calls)
        clock.advance(30.0)
        changed = owner.run_cycle()
        changed_calls = [(address, quantity)
                         for address, quantity in transport.calls[calls_before:]
                         if 0x6000 <= address <= 0x60FF]
        assert (0x6004, 1) in changed_calls and (0x6010, 11) in changed_calls
        assert changed["blocks"]["pcu_electrical"]["fresh"] is True
        assert owner.pcu_selected_identity_store.load()["gateway_session_id"] == \
            "session-2"
    finally:
        owner.close()


def test_selected_identity_requires_selector_bracket_and_example_config(tmp_path):
    from ari_sofar.local_acquisition.config import load_local_acquisition_config

    class BracketTransport(_PcuIdentityTransport):
        def __init__(self):
            super().__init__()
            self._selector_reads = 0

        def read_holding_registers(self, address, quantity):
            if address == 0x6044:
                self.calls.append((address, quantity))
                value = 1 if self._selector_reads == 0 else 2
                self._selector_reads += 1
                return [value]
            return super().read_holding_registers(address, quantity)

    clock = FakeClock()
    transport = BracketTransport()
    owner, _ = _labor_owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["consistent"] is False
        assert check["attribution"] == "withheld"
        assert snapshot["blocks"]["pcu_electrical"]["outcome"] == \
            "attribution_withheld"
        assert not owner.pcu_selected_identity_store.path.exists()
    finally:
        owner.close()

    example = load_local_acquisition_config(
        ROOT / "config.local-acquisition.example.toml")
    assert example.pcu_identity_interval_s == 300.0
    assert example.pcu_selected_identity_enabled is False


def test_selected_identity_store_rejects_tamper_and_invalid_config(tmp_path):
    clock = FakeClock()
    transport = _PcuIdentityTransport()
    owner, _ = _labor_owner(tmp_path, transport, clock)
    try:
        owner.run_cycle()
        path = owner.pcu_selected_identity_store.path
        raw = path.read_text()
        path.write_text(raw.replace('"population": 2', '"population": 3'))
        with pytest.raises(PcuPersistenceError):
            owner.pcu_selected_identity_store.load()
    finally:
        owner.close()

    bad = tmp_path / "bad"
    bad.mkdir()
    with pytest.raises(ValueError, match="pcu_selected_identity_enabled requires"):
        _labor_owner(bad, _PcuIdentityTransport(), FakeClock(),
                     pcu_enabled=False, pcu_selected_identity_enabled=True)
