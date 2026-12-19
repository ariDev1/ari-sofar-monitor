"""v0.9.1 stabilization regressions: configuration, qualification, raw, export.

Isolated temporary databases and synthetic devices only; no physical requests.
"""
import asyncio
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import threading
import time

from aiohttp.test_utils import TestClient, TestServer
import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.calculations import non_active_power_var
from ari_sofar.catalogue import load_catalogue
from ari_sofar.decoder import DECODER_VERSION
from ari_sofar.devices import Settings, get_device, load_settings
from ari_sofar.evidence_export import DECODED_COLUMNS
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.queries import EvidenceQueries
from ari_sofar.web.keys import RUNTIME

ROOT = Path(__file__).parents[1]
CAT = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
BASE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")


def _minimal_config(database='"evidence.sqlite"', extra_top=""):
    return f'''database = {database}
catalogue = "registers/sofar_hyd_g3.toml"
retention_hours = 6
{extra_top}

[[devices]]
id = "synthetic"
name = "Synthetic"
logger_serial = 0
transport = "solarman_v5"
address = "SET_LOCALLY"
port = 8899
slave_id = 1
poll_interval = 1.0
enabled = false
catalogue = "sofar_hyd_g3"
'''


def _mask_words(value):
    return [(value >> shift) & 0xFFFF for shift in (48, 32, 16, 0)]


class MaskTransport:
    def __init__(self, mask_value, p_l1_word=30):
        self.mask_value = mask_value
        self.p_l1_word = p_l1_word

    def read_holding_registers(self, address, count):
        words = [0] * count
        if address == 0x0480:
            words[:4] = _mask_words(self.mask_value)
            words[5] = 100            # 0x0485 total P = 10 W
            words[15] = self.p_l1_word  # 0x048F phase L1 P
            words[0x48D - 0x480] = 2300  # L1 voltage = 230 V
            words[0x48E - 0x480] = 100   # L1 current = 1 A
            words[6] = 0
        return words

    def disconnect(self):
        pass


def test_config_relative_paths_retention_and_legacy_conflict(tmp_path, monkeypatch):
    config_dir = tmp_path / "configdir"
    work_dir = tmp_path / "workdir"
    config_dir.mkdir()
    work_dir.mkdir()
    config = config_dir / "config.toml"
    config.write_text(_minimal_config(database='"evidence.sqlite"',
                                      extra_top='meter_database = "meters.sqlite"\n'
                                                'meter_registry = "meters.toml"'))
    settings = load_settings(config)
    assert settings.database == str(config_dir / "evidence.sqlite")
    assert settings.catalogue_path == str(config_dir / "registers/sofar_hyd_g3.toml")
    assert settings.meter_database == str(config_dir / "meters.sqlite")
    assert settings.meter_registry == str(config_dir / "meters.toml")
    # Atomic retention updates resolve the same database/state location.
    from ari_sofar.cli import (_meter_database_path, _meter_registry_path, main)
    from types import SimpleNamespace
    assert _meter_database_path(
        settings, SimpleNamespace(database="explicit.sqlite")) == Path("explicit.sqlite")
    assert _meter_registry_path(
        settings, SimpleNamespace(registry="explicit-meters.toml")) == Path(
            "explicit-meters.toml")
    monkeypatch.setenv("ARI_SOFAR_METER_DB", "env-meters.sqlite")
    monkeypatch.setenv("ARI_SOFAR_METERS", "env-registry.toml")
    assert _meter_database_path(settings, SimpleNamespace(database=None)) == Path(
        "env-meters.sqlite")
    assert _meter_registry_path(settings, SimpleNamespace(registry=None)) == Path(
        "env-registry.toml")
    monkeypatch.delenv("ARI_SOFAR_METER_DB")
    monkeypatch.delenv("ARI_SOFAR_METERS")
    monkeypatch.chdir(work_dir)
    assert main(["--config", str(config), "status"]) == 0
    assert (config_dir / "evidence.sqlite").is_file()
    assert not (work_dir / "evidence.sqlite").exists()

    # Absolute paths are preserved verbatim.
    absolute = tmp_path / "absolute.sqlite"
    config.write_text(_minimal_config(database=f'"{absolute}"'))
    assert load_settings(config).database == str(absolute)

    # A legacy CWD-relative database must be diagnosed, not silently bypassed.
    legacy_work = tmp_path / "legacy-work"
    legacy_work.mkdir()
    config.write_text(_minimal_config(database='"legacy.sqlite"'))
    legacy = legacy_work / "legacy.sqlite"
    legacy.write_bytes(b"legacy-evidence-sentinel")
    monkeypatch.chdir(legacy_work)
    with pytest.raises(ValueError) as error:
        load_settings(config)
    message = str(error.value)
    assert "Legacy working-directory-relative database" in message
    assert "No files were moved, copied or deleted" in message
    assert legacy.read_bytes() == b"legacy-evidence-sentinel"
    assert not (config_dir / "legacy.sqlite").exists()


def test_device_metadata_and_diagnostics_paths_resolve_beside_config(tmp_path):
    config_dir = tmp_path / "configdir"
    config_dir.mkdir()
    config = config_dir / "config.toml"
    source = (ROOT / "config.example.toml").read_text().replace(
        'database = "ari-sofar.sqlite"', f'database = "{tmp_path / "evidence.sqlite"}"')
    source = source.replace(
        "# metadata_catalogue = \"registers/sofar_g3_aux_122_candidate4.toml\"",
        'metadata_catalogue = "registers/meta.toml"', 1).replace(
        "# diagnostics_catalogue = \"registers/sofar_g3_aux_122_candidate6.toml\"",
        'diagnostics_catalogue = "registers/diag.toml"', 1)
    config.write_text(source)
    settings = load_settings(config)
    device = get_device(settings, "inverter_home")
    assert device.metadata_catalogue == str(config_dir / "registers/meta.toml")
    assert device.diagnostics_catalogue == str(config_dir / "registers/diag.toml")


@pytest.mark.parametrize("extra, phrase", [
    ('transport = "modbus_tcp"\n', "unsupported transport"),
    ('port = true\n', "port must be an integer"),
    ('slave_id = true\n', "slave_id must be an integer"),
    ('logger_serial = true\n', "logger_serial must be an integer"),
    ('poll_interval = true\n', "poll_interval must be a finite number"),
    ('enabled = "false"\n', "enabled must be a boolean"),
    ('bms_discovery = 1\n', "bms_discovery must be a boolean"),
    ('state_max_deferrals = true\n', "state_max_deferrals must be an integer"),
])
def test_conservative_config_validation_rejects_invalid_types_and_transport(
        tmp_path, extra, phrase):
    config = tmp_path / "config.toml"
    # Avoid overriding keys already present in the base device row by placing
    # duplicates in TOML: build a single row instead.
    source = '''database = "evidence.sqlite"
[[devices]]
id = "bad"
name = "Bad"
logger_serial = 0
transport = "solarman_v5"
address = "SET_LOCALLY"
port = 8899
slave_id = 1
poll_interval = 1.0
enabled = false
catalogue = "sofar_hyd_g3"
'''
    # Override the targeted field in the row text (duplicate TOML keys reject).
    key = extra.split("=")[0].strip()
    lines = [line for line in source.splitlines()
             if not line.startswith(key + " =")]
    lines.append(extra.strip())
    config.write_text("\n".join(lines) + "\n")
    settings = load_settings(config)
    assert settings.devices == ()
    assert settings.invalid_devices
    assert phrase in settings.invalid_devices[0][1]


def _cross_endpoint_fixture(tmp_path):
    database = tmp_path / "qualification.sqlite"
    device = replace(BASE, id="synthetic_qual", name="SYNTHETIC QUAL",
                     address="SET_LOCALLY")
    store = Store(database)
    # Cycle 1: phase L1 active power supported by mask, value 30 W.
    cycle1, _, _ = acquire_cycle(device, MaskTransport((1 << 64) - 1, 30), CAT, store)
    # Cycle 2: same measurement is declared unsupported by its own mask bit
    # (address 0x048F, offset 15), but still decoded as 40 W.
    unsupported_mask = ((1 << 64) - 1) & ~(1 << 15)
    cycle2, _, _ = acquire_cycle(device, MaskTransport(unsupported_mask, 40), CAT, store)
    cycles = [cycle1, cycle2]
    store.close()
    settings = Settings(str(database), "", (device,))
    return settings, database, device, cycles, CAT


def test_capability_annotation_is_identical_across_all_read_paths(tmp_path):
    settings, database, device, cycles, catalogue = _cross_endpoint_fixture(tmp_path)
    queries = EvidenceQueries(database)
    history_start = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    history_end = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()

    latest = queries.latest(device.id)
    latest_measurement = next(m for m in latest["measurements"]
                              if m["name"] == "inverter_active_power_l1")
    assert latest_measurement["capability_status"] == "unsupported"
    assert latest_measurement["diagnostic_display"] is True
    assert "mask_unsupported_phase_active_power" in latest_measurement["diagnostic_reason"]

    cycle1 = queries.cycle(device.id, cycles[0])
    cycle2 = queries.cycle(device.id, cycles[1])
    c1 = next(m for m in cycle1["measurements"]
              if m["name"] == "inverter_active_power_l1")
    c2 = next(m for m in cycle2["measurements"]
              if m["name"] == "inverter_active_power_l1")
    assert c1["capability_status"] == "supported" and "diagnostic_display" not in c1
    assert c2["capability_status"] == "unsupported" and c2["diagnostic_display"] is True

    sample1 = queries.sample(device.id, c1["measurement_id"])
    sample2 = queries.sample(device.id, c2["measurement_id"])
    assert sample1["capability_status"] == "supported"
    assert sample2["capability_status"] == "unsupported"
    assert sample2["diagnostic_display"] is True
    # The sample row carries the exact same annotation as latest/cycle.
    assert {k: sample2[k] for k in ("capability_status", "diagnostic_display",
                                    "diagnostic_reason")} == {
        k: c2[k] for k in ("capability_status", "diagnostic_display",
                           "diagnostic_reason")}

    history = queries.history(device.id, "inverter_active_power_l1",
                              history_start, history_end, 10)["samples"]
    assert [(m["measurement_id"], m["capability_status"], m.get("diagnostic_display"))
            for m in history] == [
        (c1["measurement_id"], "supported", None),
        (c2["measurement_id"], "unsupported", True)]
    series = queries.series(device.id, "inverter_active_power_l1",
                            history_start, history_end, 10)["samples"]
    assert [(m["measurement_id"], m["capability_status"], m.get("diagnostic_display"))
            for m in series] == [
        (c1["measurement_id"], "supported", None),
        (c2["measurement_id"], "unsupported", True)]
    # Voltage/current AC quantities in the same mask span are annotated too.
    voltage = queries.sample(
        device.id,
        next(m["measurement_id"] for m in cycle1["measurements"]
             if m["name"] == "ac_voltage_l1"))
    assert voltage["capability_status"] == "supported"
    # Direct HTTP endpoints expose the same persisted measurement annotation.
    async def check():
        async with TestClient(TestServer(create_app(
                settings, {device.id: catalogue}, database, start_workers=False))) as client:
            base = f"/api/v1/devices/{device.id}"
            latest_http = await (await client.get(f"{base}/latest")).json()
            sample_http = await (await client.get(
                f"{base}/samples/{c2['measurement_id']}")).json()
            history_http = await (await client.get(f"{base}/history", params={
                "channel": "inverter_active_power_l1", "start": history_start,
                "end": history_end})).json()
            series_http = await (await client.get(f"{base}/history/series", params={
                "channel": "inverter_active_power_l1", "start": history_start,
                "end": history_end})).json()
            cycle_http = await (await client.get(
                f"{base}/cycles/{cycles[1]}")).json()
            assert next(m for m in latest_http["measurements"]
                        if m["name"] == "inverter_active_power_l1")[
                "capability_status"] == "unsupported"
            assert sample_http["capability_status"] == "unsupported"
            assert sample_http["diagnostic_display"] is True
            assert [m["capability_status"] for m in history_http["samples"]] == [
                "supported", "unsupported"]
            assert [m["capability_status"] for m in series_http["samples"]] == [
                "supported", "unsupported"]
            assert next(m for m in cycle_http["measurements"]
                        if m["name"] == "inverter_active_power_l1")[
                "capability_status"] == "unsupported"
            derived_sources = latest_http["derived"].get(
                "inverter_diagnostic_pf_l1", {}).get("sources", [])
            phase = next(source for source in derived_sources
                         if source["name"] == "inverter_active_power_l1")
            assert phase["capability_status"] == "unsupported"
    asyncio.run(check())
    # Calculated history/export reconstruct from annotated own-block sources.
    calculated = queries.calculated_series(
        device.id, "inverter_apparent_power_l1", history_start, history_end, 10,
        catalogue_id=catalogue.id, catalogue_version=catalogue.version)["samples"]
    assert calculated
    for sample in calculated:
        source = next(s for s in sample["sources"]
                      if s["name"] == "ac_voltage_l1")
        assert source["capability_status"] == "supported"
    calculated_pf = queries.calculated_series(
        device.id, "inverter_calculated_pf_l1", history_start, history_end, 10,
        catalogue_id=catalogue.id, catalogue_version=catalogue.version)["samples"]
    assert len(calculated_pf) == 1
    assert next(s for s in calculated_pf[0]["sources"]
                if s["name"] == "inverter_active_power_l1")[
        "capability_status"] == "supported"
    store = Store(database)
    try:
        jsonl = io.StringIO()
        store.export_calculated_jsonl(device.id, jsonl)
        records = [json.loads(line) for line in jsonl.getvalue().splitlines()]
        assert any(
            source["name"] == "inverter_active_power_l1" and
            source["capability_status"] == "unsupported"
            for record in records
            for source in record.get("sources", []))
    finally:
        store.close()


def test_missing_or_invalid_mask_words_are_unknown_not_supported(tmp_path):
    settings, database, device, cycles, catalogue = _cross_endpoint_fixture(tmp_path)
    with database_open(database) as db:
        block_id = db.execute("""SELECT block_id FROM blocks WHERE device_id=?
            AND name='ac' AND cycle_id=?""", (device.id, cycles[1])).fetchone()[0]
        raw = json.loads(db.execute(
            "SELECT raw_words_json FROM blocks WHERE block_id=?", (block_id,)).fetchone()[0])
        raw[:4] = ["invalid", 0, 0, 0]
        db.execute("UPDATE blocks SET raw_words_json=? WHERE block_id=?",
                   (json.dumps(raw), block_id))
    queries = EvidenceQueries(database)
    cycle2 = queries.cycle(device.id, cycles[1])
    measurement = next(m for m in cycle2["measurements"]
                       if m["name"] == "inverter_active_power_l1")
    assert measurement["capability_status"] == "unknown"
    assert "diagnostic_display" not in measurement
    assert queries.sample(device.id, measurement["measurement_id"])[
        "capability_status"] == "unknown"


@contextmanager
def database_open(path):
    import sqlite3
    connection = sqlite3.connect(path)
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def test_non_active_power_docstring_matches_zero_rms_policy():
    doc = " ".join((non_active_power_var.__doc__ or "").split())
    assert "Zero RMS is a legitimate measured zero" in doc
    assert "Strictly positive RMS is instead required" in doc
    result = non_active_power_var(0.0, 0.0, 0.0,
                                  voltage_location="same",
                                  current_location="same")
    assert result.value == 0.0
    assert result.p_exceeds_s is False


def test_export_policy_preflight_and_event_loop_nonblocking(tmp_path, monkeypatch):
    settings, database, device, _cycles, catalogue = _cross_endpoint_fixture(tmp_path)
    now = datetime.now(timezone.utc)
    params = {"device": device.id,
              "start": (now - timedelta(minutes=1)).isoformat(),
              "end": (now + timedelta(minutes=1)).isoformat(),
              "layer": "decoded", "format": "csv"}

    async def check():
        async with TestClient(TestServer(create_app(
                settings, {device.id: catalogue}, database,
                start_workers=False))) as client:
            # Validation before any streamed response.
            allowed = await client.head("/api/v1/export", params=params)
            assert allowed.status == 204
            too_wide = await client.get("/api/v1/export", params={
                **params, "start": "2020-01-01T00:00:00Z",
                "end": "2040-01-01T00:00:00Z"})
            assert too_wide.status == 400
            assert "24 hours" in await too_wide.text()
            assert "CLI export" in await too_wide.text()
            bad_combo = await client.get("/api/v1/export", params={
                **params, "layer": "decoded", "format": "jsonl"})
            assert bad_combo.status == 400
            oversized_head = await client.head("/api/v1/export", params={
                **params, "start": "2020-01-01T00:00:00Z",
                "end": "2040-01-01T00:00:00Z"})
            assert oversized_head.status == 400

            started = threading.Event()

            def slow_export_lines(db, device_id, layer, format_, start, end):
                yield "header\n"
                started.set()
                time.sleep(0.35)
                yield "row\n"

            monkeypatch.setattr("ari_sofar.evidence_export.export_lines",
                                slow_export_lines)
            export_task = asyncio.create_task(
                client.get("/api/v1/export", params=params))
            entered = await asyncio.to_thread(started.wait, 3)
            assert entered
            started_at = time.monotonic()
            version = await client.get("/api/v1/version")
            elapsed = time.monotonic() - started_at
            assert version.status == 200
            assert elapsed < 0.2
            response = await export_task
            assert response.status == 200
            assert await response.text() == "header\nrow\n"
    asyncio.run(check())


def test_export_early_producer_failure_returns_clean_http_error(tmp_path, monkeypatch):
    settings, database, device, _cycles, catalogue = _cross_endpoint_fixture(tmp_path)
    entered, exited = threading.Event(), threading.Event()
    original_connect = EvidenceQueries.connect

    @contextmanager
    def tracking_connect(self):
        entered.set()
        try:
            with original_connect(self) as db:
                yield db
        finally:
            exited.set()

    def failing_export_lines(db, device_id, layer, format_, start, end):
        yield ""  # make it a generator without emitting data
        raise RuntimeError("synthetic early export failure")

    monkeypatch.setattr(EvidenceQueries, "connect", tracking_connect)
    monkeypatch.setattr("ari_sofar.evidence_export.export_lines",
                        failing_export_lines)
    now = datetime.now(timezone.utc)
    params = {"device": device.id,
              "start": (now - timedelta(minutes=1)).isoformat(),
              "end": (now + timedelta(minutes=1)).isoformat(),
              "layer": "decoded", "format": "csv"}

    async def check():
        app = create_app(settings, {device.id: catalogue}, database,
                         start_workers=False)
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/v1/export", params=params)
            assert response.status == 500
            assert "Export failed before data was sent" in await response.text()
            assert entered.is_set()
            for _ in range(100):
                if exited.is_set():
                    break
                await asyncio.sleep(0.02)
            assert exited.is_set()
            assert app[RUNTIME].active_exports == 0
    asyncio.run(check())


def test_export_disconnect_cancels_producer_and_closes_connection(tmp_path, monkeypatch):
    settings, database, device, _cycles, catalogue = _cross_endpoint_fixture(tmp_path)
    original_connect = EvidenceQueries.connect
    entered, exited = threading.Event(), threading.Event()

    @contextmanager
    def tracking_connect(self):
        entered.set()
        try:
            with original_connect(self) as db:
                yield db
        finally:
            exited.set()

    monkeypatch.setattr(EvidenceQueries, "connect", tracking_connect)
    large = ("a" * (70 * 1024)) + "\n"

    def endless_export_lines(db, device_id, layer, format_, start, end):
        for index in range(500):
            yield large if index == 0 else f"line-{index}\n"
            time.sleep(0.02)

    monkeypatch.setattr("ari_sofar.evidence_export.export_lines",
                        endless_export_lines)
    now = datetime.now(timezone.utc)
    params = {"device": device.id,
              "start": (now - timedelta(minutes=1)).isoformat(),
              "end": (now + timedelta(minutes=1)).isoformat(),
              "layer": "decoded", "format": "csv"}

    async def check():
        app = create_app(settings, {device.id: catalogue}, database, start_workers=False)
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/v1/export", params=params)
            assert response.status == 200
            chunk = await response.content.read(1024)
            assert chunk
            response.close()
            await asyncio.sleep(0.25)
            assert entered.is_set()
            for _ in range(100):
                if exited.is_set():
                    break
                await asyncio.sleep(0.05)
            assert exited.is_set(), "producer DB connection was not closed after disconnect"
    asyncio.run(check())


def test_raw_internal_filter_returns_stored_internal_blocks(tmp_path):
    database = tmp_path / "internal-raw.sqlite"
    device = replace(BASE, id="synthetic_internal_raw", name="SYNTHETIC INTERNAL",
                     address="SET_LOCALLY")
    store = Store(database)
    now = datetime.now(timezone.utc)
    cycle_id = "internal-raw-cycle"
    store.begin_cycle(cycle_id, device.id, now.isoformat(), CAT.id,
                      CAT.version, DECODER_VERSION)
    for name, address, words in (
            ("ac", 0x0480, tuple(range(62))),
            ("state", 0x0404, (2,)),
            ("internal_mask", 0x06C0, (0, 504, 1, 65535)),
            ("dc_bus_voltage", 0x06CC, (6843,))):
        store.add_block(cycle_id, device.id,
                        BlockResult(name, address, len(words), now, now, 1.0,
                                    words, "success"),
                        CAT.id, CAT.version, DECODER_VERSION)
    store.finish_cycle(cycle_id, now.isoformat(), False, "success")
    store.close()
    settings = Settings(str(database), "", (device,))

    async def check():
        async with TestClient(TestServer(create_app(
                settings, {device.id: CAT}, database, start_workers=False))) as client:
            base = f"/api/v1/devices/{device.id}/raw"
            internal = await client.get(base, params={"block": "internal"})
            assert internal.status == 200
            payload = await internal.json()
            assert [b["name"] for b in payload["blocks"]] == [
                "state", "internal_mask", "dc_bus_voltage"]
            assert payload["blocks"][1]["raw_words"] == [0, 504, 1, 65535]
            assert payload["blocks"][2]["raw_words"] == [6843]
            for name in ("state", "internal_mask", "dc_bus_voltage", "ac", "all"):
                assert (await client.get(base, params={"block": name})).status == 200
            unknown = await client.get(base, params={"block": "not_a_block"})
            assert unknown.status == 400
    asyncio.run(check())


def test_decoded_export_column_contract_is_unchanged(tmp_path):
    settings, database, device, _cycles, catalogue = _cross_endpoint_fixture(tmp_path)
    now = datetime.now(timezone.utc)
    async def check():
        async with TestClient(TestServer(create_app(
                settings, {device.id: catalogue}, database,
                start_workers=False))) as client:
            response = await client.get("/api/v1/export", params={
                "device": device.id,
                "start": (now - timedelta(minutes=1)).isoformat(),
                "end": (now + timedelta(minutes=1)).isoformat(),
                "layer": "decoded", "format": "csv"})
            assert response.status == 200
            first = (await response.text()).splitlines()[0].split(",")
            assert tuple(first) == DECODED_COLUMNS
    asyncio.run(check())


def test_concurrent_http_exports_are_bounded_and_release_slots(tmp_path, monkeypatch):
    settings, database, device, _cycles, catalogue = _cross_endpoint_fixture(tmp_path)
    started = 0
    started_lock = threading.Lock()
    release = threading.Event()

    def blocked_lines(db, device_id, layer, format_, start, end):
        nonlocal started
        with started_lock:
            started += 1
        assert release.wait(5)
        yield "export-body\n"

    monkeypatch.setattr("ari_sofar.evidence_export.export_lines", blocked_lines)
    now = datetime.now(timezone.utc)
    params = {"device": device.id,
              "start": (now - timedelta(minutes=1)).isoformat(),
              "end": (now + timedelta(minutes=1)).isoformat(),
              "layer": "decoded", "format": "csv"}

    async def check():
        app = create_app(settings, {device.id: catalogue}, database,
                         start_workers=False)
        async with TestClient(TestServer(app)) as client:
            runtime = app[RUNTIME]
            tasks = [asyncio.create_task(client.get("/api/v1/export", params=params))
                     for _ in range(4)]
            for _ in range(200):
                if runtime.active_exports == 4 and started == 4:
                    break
                await asyncio.sleep(0.01)
            assert runtime.active_exports == 4
            assert started == 4
            rejected = await client.get("/api/v1/export", params=params)
            assert rejected.status == 429
            assert "Too many concurrent HTTP exports" in await rejected.text()
            rejected_head = await client.head("/api/v1/export", params=params)
            assert rejected_head.status == 429
            release.set()
            responses = await asyncio.gather(*tasks)
            assert all(response.status == 200 for response in responses)
            bodies = [await response.text() for response in responses]
            assert all(body == "export-body\n" for body in bodies)
            await asyncio.sleep(0.05)
            assert runtime.active_exports == 0
    asyncio.run(check())
