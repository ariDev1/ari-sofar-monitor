"""Synthetic-only discovery tests; no device addresses are probed by tests."""
from dataclasses import replace
from datetime import datetime, timezone
import asyncio
import json
from pathlib import Path
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.devices import get_device, load_settings
from ari_sofar.metadata_discovery import IDENTITY_READS, MetadataDiscovery
from ari_sofar.storage import Store
from ari_sofar.measurements import BlockResult
from ari_sofar.web.queries import EvidenceQueries
from ari_sofar.web.routes import _metadata
from ari_sofar.web.application import create_app
from ari_sofar.catalogue import load_catalogue

ROOT = Path(__file__).parents[1]
CAT = load_auxiliary(ROOT / "registers/sofar_g3_aux_122_candidate3.toml")
CAT4 = load_auxiliary(ROOT / "registers/sofar_g3_aux_122_candidate4.toml")
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")


class Fake:
    def __init__(self, *, deny=None, fail=None):
        self.calls = []
        self.deny = deny
        self.fail = fail

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if address == self.fail:
            raise OSError("Synthetic communication failure")
        if address in (0x0040, 0x0440, 0x06C0):
            mask = (1 << 64) - 1
            if self.deny is not None and address <= self.deny < address + 64:
                mask &= ~(1 << (self.deny - address))
            return [(mask >> shift) & 0xffff for shift in (48, 32, 16, 0)]
        if address == 0x0044:
            return [0x0136]
        if address == 0x06ED:
            return [10000]
        return [0x3030] * count


def run_steps(job, store, transport, count=len(IDENTITY_READS)):
    for _ in range(count):
        job.step(DEVICE, transport, store, cycle_elapsed=0)


class BmsFake(Fake):
    """Synthetic BMS area; no device address is contacted by tests."""

    def __init__(self, *, layout=0x0104, mask=0x0000000000FFFFFF, manufacturer=None,
                 fail=None, **kwargs):
        super().__init__(fail=fail, **kwargs)
        self.layout = layout
        self.mask = mask
        self.manufacturer = manufacturer or [0x534F, 0x4641, 0x5220, 0x2020]

    def read_holding_registers(self, address, count):
        if address == self.fail:
            self.calls.append((address, count))
            raise OSError("Synthetic communication failure")
        if address == 0x9000:
            self.calls.append((address, count))
            return [(self.mask >> shift) & 0xffff for shift in (48, 32, 16, 0)]
        if address == 0x9007:
            self.calls.append((address, count))
            return self.manufacturer
        if address == 0x900B:
            self.calls.append((address, count))
            return [7]
        if address == 0x900C:
            self.calls.append((address, count))
            return [2]
        if address == 0x900D:
            self.calls.append((address, count))
            return [self.layout]
        if address == 0x9016:
            self.calls.append((address, count))
            return [0, 1]
        return super().read_holding_registers(address, count)


def test_bms_discovery_reads_mask_first_then_supported_items(tmp_path):
    database = tmp_path / "evidence.sqlite"
    store = Store(database)
    try:
        fake = BmsFake()
        job = MetadataDiscovery(CAT4, 3600, include_bms=True)
        from ari_sofar.auxiliary_probe import BMS_READS
        assert job._reads() == IDENTITY_READS + BMS_READS
        assert "bms_pack_full_ah" not in job._reads()  # pack block is manual only
        run_steps(job, store, fake, count=len(job._reads()) + 1)
        bms_calls = [call for call in fake.calls if call[0] >= 0x9000]
        assert bms_calls == [(0x9000, 4), (0x9007, 4), (0x900B, 1),
                             (0x900C, 1), (0x900D, 1), (0x9016, 2),
                             (0x9022, 1)]
        summary = EvidenceQueries(database).latest_metadata(DEVICE.id)
        assert summary["values"]["bms_manufacturer"]["value"] == "SOFAR   "
        assert summary["values"]["bms_version"]["value"] == 7
        assert summary["values"]["bms_version"]["raw_words"] == [7]
        assert summary["values"]["bms_pack_layout"]["value"] == 0x0104
        assert summary["values"]["bms_pack_layout"]["register"] == 0x900D
        assert summary["values"]["bms_alarms"]["value"] == 1
    finally:
        store.close()


def test_bms_mask_denial_skips_identity_without_requests(tmp_path):
    database = tmp_path / "evidence.sqlite"
    store = Store(database)
    try:
        fake = BmsFake(mask=0x000000000000000F)  # mask itself only
        job = MetadataDiscovery(CAT4, 3600, include_bms=True)
        run_steps(job, store, fake, count=len(job._reads()) + 1)
        assert not any(address >= 0x9007 and address <= 0x9017 for address, _ in fake.calls)
        with sqlite3.connect(database) as db:
            outcomes = dict(db.execute(
                "SELECT parameter_id,outcome FROM auxiliary_blocks "
                "WHERE parameter_id LIKE 'bms_%'"))
        assert outcomes["bms_system_mask"] == "success"
        assert outcomes["bms_manufacturer"] == "unsupported_by_mask"
        assert outcomes["bms_alarms"] == "unsupported_by_mask"
    finally:
        store.close()


def test_failed_bms_mask_is_not_retried_every_interval(tmp_path):
    database = tmp_path / "evidence.sqlite"
    store = Store(database)
    try:
        fake = BmsFake(fail=0x9000)
        job = MetadataDiscovery(CAT4, 3600, include_bms=True)
        run_steps(job, store, fake, count=len(job._reads()))
        assert job.bms_state is False
        job.next_due = 0
        run_steps(job, store, fake)
        assert sum(1 for address, _ in fake.calls if address == 0x9000) == 1
        with sqlite3.connect(database) as db:
            outcomes = dict(db.execute(
                "SELECT parameter_id,outcome FROM auxiliary_blocks "
                "WHERE parameter_id LIKE 'bms_%'"))
        assert outcomes["bms_system_mask"] == "communication_error"
        assert outcomes["bms_manufacturer"] == "mask_unavailable"
    finally:
        store.close()


def test_bms_discovery_requires_reviewed_definitions():
    with pytest.raises(ValueError):
        MetadataDiscovery(CAT, 3600, include_bms=True)


def test_metadata_is_one_request_per_electrical_cycle_and_preserves_sources(tmp_path):
    database = tmp_path / "evidence.sqlite"
    store = Store(database)
    try:
        job = MetadataDiscovery(CAT, 3600)
        fake = Fake()
        job.reconnect(store)
        run_steps(job, store, fake)
        assert len(fake.calls) == len(IDENTITY_READS)
        run_steps(job, store, fake)
        assert len(fake.calls) == len(IDENTITY_READS)
        summary = EvidenceQueries(database).latest_metadata(DEVICE.id)
        protocol = summary["values"]["modbus_protocol_version"]
        assert protocol["value"] == "01.36"
        assert protocol["register"] == 0x0044
        assert protocol["source"] == "device_reported_provisional"
        assert summary["serial_observed"]
        assert "inverter_serial_14" not in summary["values"]
    finally:
        store.close()


def test_mask_denial_and_failed_mask_cannot_trigger_optional_read(tmp_path):
    database = tmp_path / "evidence.sqlite"
    store = Store(database)
    try:
        fake = Fake(deny=0x06ED, fail=0x0440)
        job = MetadataDiscovery(CAT, 3600)
        run_steps(job, store, fake)
        assert (0x0445, 7) not in fake.calls
        assert (0x06ED, 1) not in fake.calls
        with sqlite3.connect(database) as db:
            outcomes = dict(db.execute(
                "SELECT parameter_id,outcome FROM auxiliary_blocks"))
        assert outcomes["inverter_serial_14"] == "mask_unavailable"
        assert outcomes["inverter_rated_power"] == "unsupported_by_mask"
        assert not EvidenceQueries(database).latest_metadata(DEVICE.id)["serial_observed"]
    finally:
        store.close()


def test_interrupted_refresh_never_publishes_partial_identity(tmp_path):
    database = tmp_path / "evidence.sqlite"
    store = Store(database)
    try:
        fake = Fake()
        job = MetadataDiscovery(CAT, 3600)
        run_steps(job, store, fake, 2)
        job.close(store)
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT discovery_status FROM auxiliary_snapshots").fetchone()[0] == "interrupted"
        assert EvidenceQueries(database).latest_metadata(DEVICE.id)["values"] == {}
    finally:
        store.close()


def test_insufficient_electrical_slack_defers_all_metadata(tmp_path):
    store = Store(tmp_path / "evidence.sqlite")
    try:
        fake = Fake()
        job = MetadataDiscovery(CAT, 3600)
        job.step(replace(DEVICE, poll_interval=0.25), fake, store, cycle_elapsed=0.1)
        assert not fake.calls
        assert not EvidenceQueries(store.path).auxiliary_snapshots(DEVICE.id)
    finally:
        store.close()


def test_metadata_budget_reserves_time_for_slow_auxiliary_responses(tmp_path):
    store = Store(tmp_path / "evidence.sqlite")
    try:
        fake = Fake()
        job = MetadataDiscovery(CAT, 3600)
        job.recent_latencies.extend([380.0, 400.0, 420.0])
        assert 0.4 <= job._budget_seconds() <= 0.6
        job.step(DEVICE, fake, store, cycle_elapsed=0.6)  # 0.4 s left, ~0.45 reserved
        assert not fake.calls
        job.recent_latencies.clear()
        job.recent_latencies.extend([60.0, 70.0])
        assert job._budget_seconds() == 0.25
        job.step(DEVICE, fake, store, cycle_elapsed=0.6)
        assert fake.calls
    finally:
        store.close()


def test_local_capacity_and_legacy_description_are_only_reference():
    legacy = replace(DEVICE, experimental_configuration="10.24 kWh battery")
    assert _metadata(legacy)["battery_capacity_kwh"] is None
    explicit = replace(legacy, battery_capacity_kwh=10.24)
    assert _metadata(explicit)["battery_capacity_source"] == "configured_reference"
    assert _metadata(explicit)["battery_capacity_kwh"] == 10.24
    assert _metadata(legacy)["installation_description"] == "10.24 kWh battery"


def test_minimal_device_configuration_and_old_fields(tmp_path):
    base = """database = "local.sqlite"
[[devices]]
id = "test_device"
name = "Test device"
transport = "solarman_v5"
address = "SET_LOCALLY"
port = 8899
logger_serial = 0
slave_id = 1
poll_interval = 1.0
enabled = false
catalogue = "sofar_hyd_g3"
"""
    config = tmp_path / "minimal.toml"
    config.write_text(base)
    loaded = load_settings(config)
    assert not loaded.invalid_devices
    minimal = loaded.devices[0]
    assert minimal.model == minimal.firmware == ""
    assert minimal.battery_capacity_kwh is None
    config.write_text(base + 'experimental_configuration = "10.24 kWh battery"\n')
    legacy = load_settings(config).devices[0]
    assert legacy.experimental_configuration == "10.24 kWh battery"
    assert _metadata(legacy)["battery_capacity_kwh"] is None


def test_sanitized_http_identity_and_reference_disagreement(tmp_path):
    database = tmp_path / "evidence.sqlite"
    store = Store(database)
    try:
        run_steps(MetadataDiscovery(CAT, 3600), store, Fake())
        with sqlite3.connect(database) as raw_db:
            serial_value = json.loads(raw_db.execute(
                """SELECT v.value_json FROM auxiliary_blocks b
                   JOIN auxiliary_values v ON v.block_id=b.block_id
                   WHERE b.parameter_id='inverter_serial_14'""").fetchone()[0])
        configured = replace(DEVICE, inverter_serial="DIFFERENT")
        from ari_sofar.devices import Settings
        settings = Settings(str(database), "", (configured,))
        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")

        async def check():
            async with TestClient(TestServer(create_app(
                    settings, {configured.id: catalogue}, database, start_workers=False))) as client:
                listing = await (await client.get("/api/v1/devices")).json()
                discovery = listing["devices"][0]["discovery"]
                assert discovery["serial_observed"]
                assert discovery["serial_matches_config"] is False
                assert discovery["values"]["modbus_protocol_version"]["stale"] is False
                rendered = str(discovery)
                assert "inverter_serial_14" not in rendered
                assert str(serial_value) not in rendered
                snapshots = await (await client.get(
                    f"/api/v1/devices/{configured.id}/auxiliary/snapshots")).json()
                sid = snapshots["snapshots"][0]["snapshot_id"]
                snapshot = await (await client.get(
                    f"/api/v1/devices/{configured.id}/auxiliary/snapshots/{sid}")).json()
                serial = next(b for b in snapshot["blocks"]
                              if b["parameter_id"] == "inverter_serial_14")
                assert serial["value"] is None and serial["raw_words"] is None

        asyncio.run(check())
    finally:
        store.close()


def test_stale_discovery_is_not_presented_as_current(tmp_path):
    database = tmp_path / "evidence.sqlite"
    store = Store(database)
    try:
        run_steps(MetadataDiscovery(CAT, 3600), store, Fake())
        with sqlite3.connect(database) as db:
            db.execute("UPDATE auxiliary_blocks SET response_received_at=?",
                       ("2020-01-01T00:00:00+00:00",))
        observed = EvidenceQueries(database).latest_metadata(DEVICE.id)
        details = _metadata(DEVICE, observed)["discovery"]["values"]
        assert details["modbus_protocol_version"]["stale"] is True
        assert details["modbus_protocol_version"]["value"] == "01.36"
    finally:
        store.close()


def test_identity_plan_rejects_unassigned_or_altered_catalogue():
    with pytest.raises(ValueError, match="reviewed"):
        MetadataDiscovery(replace(CAT, version="unreviewed"), 3600)
    modified = tuple(replace(d, address=0x9000) if d.id == "inverter_rated_power" else d
                     for d in CAT.definitions)
    with pytest.raises(ValueError, match="reviewed"):
        MetadataDiscovery(replace(CAT, definitions=modified), 3600)


def test_v6_to_v7_migration_preserves_auxiliary_raw_words(tmp_path):
    database = tmp_path / "old.sqlite"
    store = Store(database)
    now = datetime.now(timezone.utc)
    store.begin_auxiliary("old", DEVICE.id, "bounded_research", now.isoformat(),
                          CAT.id, CAT.version, "old-decoder")
    store.add_auxiliary_block("old", "modbus_protocol_version", BlockResult(
        "modbus_protocol_version", 0x0044, 1, now, now, 0.1, (0x0136,), "success", None))
    store.finish_auxiliary("old", now.isoformat())
    store.db.execute("ALTER TABLE auxiliary_snapshots DROP COLUMN discovery_status")
    store.db.execute("UPDATE schema_info SET version=6")
    store.db.commit()
    store.close()
    migrated = Store(database)
    try:
        assert migrated.db.execute("SELECT version FROM schema_info").fetchone()[0] == 9
        assert migrated.db.execute(
            "SELECT discovery_status FROM auxiliary_snapshots WHERE snapshot_id='old'"
        ).fetchone()[0] == "legacy_unknown"
        assert migrated.db.execute(
            "SELECT raw_words_json FROM auxiliary_blocks WHERE snapshot_id='old'"
        ).fetchone()[0] == "[310]"
    finally:
        migrated.close()
