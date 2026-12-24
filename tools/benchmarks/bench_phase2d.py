"""Offline Phase 2D ARI+Labor benchmark (synthetic, no hardware/service access).

Builds deterministic synthetic SQLite fixtures outside the repository for
6h, 24h and extended-history shapes, then measures:

* direct SQLite/EvidenceQueries timings and representative query plans;
* GET API median/p95 latency and response bytes;
* browser HTTP requests/bytes per minute, renderer CPU/heap, history render and
  refresh cost, Activity/System Log open/refresh cost, collapsed-panel and
  background-tab work.

No production database, production config, real serial/gateway interface or
network device is opened or contacted. Simulated measurement-cycle WebSocket
notifications are generated only in-process.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import random
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from aiohttp import web

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ari_sofar.catalogue import load_catalogue  # noqa: E402
from ari_sofar.control.audit import ControlAuditStore, _hash_entry  # noqa: E402
from ari_sofar.control.system_log import SystemLogStore, make_event  # noqa: E402
from ari_sofar.devices import Settings, get_device, load_settings  # noqa: E402
from ari_sofar.storage import Store  # noqa: E402
from ari_sofar.web.application import create_app  # noqa: E402
from ari_sofar.web.keys import RUNTIME  # noqa: E402
from ari_sofar.web.queries import EvidenceQueries  # noqa: E402

DEVICES = ("ari_synthetic", "labor_synthetic")
DEVICE_NAMES = {"ari_synthetic": "ARI synthetic", "labor_synthetic": "Labor synthetic"}
CHANNELS = (
    "inverter_active_power_l1", "inverter_active_power_l2",
    "inverter_active_power_l3", "inverter_active_power_total",
    "inverter_operating_state", "ac_voltage_l1",
)
DURATIONS = {
    "6h": {"seconds": 6 * 3600, "step": 1, "meta_step": 300,
           "fault_step": 120, "diag_step": 300, "log_events": 3000,
           "audit_sessions": 12},
    "24h": {"seconds": 24 * 3600, "step": 1, "meta_step": 420,
            "fault_step": 120, "diag_step": 300, "log_events": 12000,
            "audit_sessions": 48},
    "extended": {"seconds": 7 * 24 * 3600, "step": 5, "meta_step": 600,
                 "fault_step": 120, "diag_step": 600, "log_events": 30000,
                 "audit_sessions": 160},
}


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _bulk(connection: sqlite3.Connection, sql: str, rows: list[tuple], size: int = 5000):
    for start in range(0, len(rows), size):
        connection.executemany(sql, rows[start:start + size])
    connection.commit()


def _metadata_values() -> tuple[dict[str, object], dict[str, object]]:
    values = {
        "general_capability_mask": [0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF],
        "modbus_protocol_version": "01.36",
        "system_info_capability_mask": [0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF],
        "hardware_version": "SYNTHETIC-HW",
        "communication_chip_firmware": "SYNTHETIC-COMM",
        "dsp_master_firmware": "V120005",
        "dsp_slave_firmware": "V112351",
        "internal_measurement_mask": [0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF],
        "inverter_rated_power": 5000,
        "bms_manufacturer": "Synthetic BMS",
        "bms_version": 1,
        "bms_cell_type": 2,
        "bms_pack_layout": 3,
        "bms_alarms": 0,
        "battery_cycle_count": 42,
        "battery_power_total_raw": 0,
        "battery_capacity_total": 10.0,
        "battery_soh_total": 98.0,
        "battery_charging_voltage": 53.0,
        "battery_undervoltage_protection": 44.0,
        "battery_minimum_discharge_voltage": 45.0,
        "battery_max_charge_current": 25.0,
        "battery_max_discharge_current": 25.0,
        "battery_configured_capacity_ah": 100.0,
        "battery_rated_voltage": 51.2,
        "battery_config_cell_type": 2,
        "battery_eps_buffer": 10,
        "battery_charge_total_lifetime": 1234.0,
        "battery_discharge_total_lifetime": 1234.0,
        "bms_online_groups": 1,
        "bms_served_pack": 1,
        "bms_pack_remaining_ah": 80.0,
        "bms_pack_full_ah": 100.0,
        "bms_pack_cycles": 42,
        "pcc_measurement_source_mode": 0,
        "ct_ratio": 100,
    }
    meta = {key: values[key] for key in EvidenceQueries.METADATA_VALUES}
    meta["inverter_serial_14"] = "SYNTHETIC-SERIAL-NOT-REAL"
    return meta, values


def _diag_field(parameter_id: str, address: int, value, unit: str, raw,
                scale=1, data_type="U16") -> dict:
    return {
        "parameter_id": parameter_id, "address": address, "value": value,
        "decoded_candidate": value, "unit": unit,
        "raw_words": raw if isinstance(raw, list) else [raw],
        "scale": scale, "data_type": data_type,
        "semantic_status": "documented_unverified",
    }


def build_dataset(path: Path, size: str) -> dict:
    spec = DURATIONS[size]
    now = datetime.now(timezone.utc).replace(microsecond=0)
    start = now - timedelta(seconds=spec["seconds"])
    Store(path).close()
    connection = sqlite3.connect(str(path), timeout=120)
    connection.execute("PRAGMA synchronous=OFF")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA cache_size=-200000")
    connection.execute("PRAGMA foreign_keys=OFF")
    rng = random.Random(0x2D)

    cycle_sql = """INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
        catalogue_id,catalogue_version,decoder_version,overrun,communication_outcome,
        catalogue_compatibility_status) VALUES(?,?,?,?,?,?,?,?,?,?)"""
    block_sql = """INSERT INTO blocks(block_id,cycle_id,device_id,name,start_address,
        register_count,request_started_at,response_received_at,latency_ms,outcome,error,
        raw_words_json,decode_outcome,storage_outcome,catalogue_id,catalogue_version,
        decoder_version,decode_error,storage_error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
    meas_sql = """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
        raw_words_json,value,unit,decoder_version,semantic_status,catalogue_version,
        block_id,catalogue_id,request_started_at,response_received_at,
        communication_latency_ms,sign_status,validation_status)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
    cycle_rows, block_rows, meas_rows = [], [], []
    block_id = 0
    cycles = spec["seconds"] // spec["step"]
    mask_words = json.dumps([0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF] + [0] * 58)
    for index in range(cycles):
        at = start + timedelta(seconds=index * spec["step"])
        at_text = _iso(at)
        for device_index, device_id in enumerate(DEVICES):
            cycle_id = f"c-{device_id}-{index:09d}"
            catalogue_id = "sofar_hyd_g3" if index < cycles // 10 else "sofar_hyd_g3_v05"
            catalogue_version = "0.2.0" if index < cycles // 10 else "0.5.0"
            cycle_rows.append((
                cycle_id, device_id, at_text, at_text, catalogue_id,
                catalogue_version, "ari-sofar-decoder/0.1.1", 0,
                "success", "compatible_unverified_wildcard"))
            block_id += 1
            block_rows.append((
                block_id, cycle_id, device_id, "ac", 0x0480, 62, at_text,
                at_text, 4.2, "success", None, mask_words, "success", "success",
                catalogue_id, catalogue_version, "ari-sofar-decoder/0.1.1",
                None, None))
            power = 1200.0 + 100.0 * math.sin(index / 90.0) + device_index * 50
            values = (
                ("inverter_active_power_l1", 0x0484, power / 3.0, "W", 6),
                ("inverter_active_power_l2", 0x0485, power / 3.0, "W", 6),
                ("inverter_active_power_l3", 0x0486, power / 3.0, "W", 6),
                ("inverter_active_power_total", 0x0487, power, "W", 6),
                ("inverter_operating_state", 0x0200,
                 8.0 if (index // 600) % 11 == 0 else 2.0, "code", 1),
                ("ac_voltage_l1", 0x048C, 230.0 + 0.2 * math.sin(index / 45.0),
                 "V", 13),
            )
            for name, address, value, unit, words in values:
                meas_rows.append((
                    cycle_id, device_id, name, address, json.dumps([int(value) & 0xFFFF]),
                    value, unit, "ari-sofar-decoder/0.1.1", "validated",
                    catalogue_version, block_id, catalogue_id, at_text, at_text,
                    4.2, "not_applicable", "validated"))
        if len(cycle_rows) >= 6000 or index == cycles - 1:
            _bulk(connection, cycle_sql, cycle_rows)
            _bulk(connection, block_sql, block_rows)
            _bulk(connection, meas_sql, meas_rows)
            cycle_rows, block_rows, meas_rows = [], [], []

    # Auxiliary metadata and diagnostic history for metadata/diagnostic queries
    # and Activity/System Log observed-event derivation.
    aux_snapshot_sql = """INSERT INTO auxiliary_snapshots(snapshot_id,device_id,kind,
        started_at,completed_at,catalogue_id,catalogue_version,decoder_version,
        compatibility_status,discovery_status) VALUES(?,?,?,?,?,?,?,?,?,?)"""
    aux_block_sql = """INSERT INTO auxiliary_blocks(block_id,snapshot_id,parameter_id,
        start_address,register_count,request_started_at,response_received_at,
        latency_ms,outcome,error,raw_words_json,decode_outcome,decode_error,
        storage_outcome,storage_error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
    aux_value_sql = """INSERT INTO auxiliary_values(value_id,block_id,value_json,unit,
        interpretation,semantic_status,definition_source,decoder_version)
        VALUES(?,?,?,?,?,?,?,?)"""
    snapshots, aux_blocks, aux_values = [], [], []
    aux_block_id = 0
    aux_value_id = 0
    meta_map, _ = _metadata_values()

    def add_snapshot(device_id, kind, at, blocks, *, discovery="completed"):
        nonlocal aux_block_id, aux_value_id
        at_text = _iso(at)
        snapshot_id = f"aux-{device_id}-{kind}-{int(at.timestamp())}"
        snapshots.append((
            snapshot_id, device_id, kind, at_text, at_text,
            "sofar_g3_aux_122_research", "0.5.0-candidate6",
            "ari-sofar-diagnostics/0.1.0", "compatible_unverified", discovery))
        for parameter_id, address, words, value, unit in blocks:
            aux_block_id += 1
            raw_text = None if words is None else json.dumps(list(words))
            aux_blocks.append((
                aux_block_id, snapshot_id, parameter_id, address,
                len(words or [0]), at_text, at_text, 2.5,
                "success" if words is not None else "communication_error",
                None if words is not None else "synthetic timeout",
                raw_text, "success" if words is not None else "not_run",
                None, "success", None))
            if words is not None:
                aux_value_id += 1
                aux_values.append((
                    aux_value_id, aux_block_id,
                    json.dumps(value, separators=(",", ":")), unit, None,
                    "documented_unverified", "synthetic", "ari-sofar-diagnostics/0.1.0"))
        if len(snapshots) >= 1000:
            _bulk(connection, aux_snapshot_sql, snapshots)
            _bulk(connection, aux_block_sql, aux_blocks)
            _bulk(connection, aux_value_sql, aux_values)
            snapshots.clear(); aux_blocks.clear(); aux_values.clear()

    # Metadata snapshots (stress latest_metadata history scan).
    for offset in range(0, spec["seconds"], spec["meta_step"]):
        at = start + timedelta(seconds=offset)
        blocks = []
        address = 0x1000
        for index, (parameter_id, value) in enumerate(meta_map.items()):
            blocks.append((
                parameter_id, address + index,
                [1, 2] if parameter_id != "inverter_serial_14" else [0x534E],
                value, "1"))
        for device_id in DEVICES:
            add_snapshot(device_id, "device_metadata", at, blocks)
    # Fault snapshots: changes create derived fault events.
    for offset in range(0, spec["seconds"], spec["fault_step"]):
        at = start + timedelta(seconds=offset)
        active = [{
            "fault_number": 1, "address": 0x0405, "bit": 0,
            "name": "Synthetic Fault", "description": "Synthetic fixture",
            "interpreted": True,
        }] if (offset // spec["fault_step"]) % 37 == 0 else []
        value = {
            "faults": {
                "map_version": "synthetic-fault-map/1", "active": active,
                "unknown_active": [],
                "fault_map_source": "synthetic fixture",
            },
            "firmware_applicability": "unverified synthetic",
        }
        for device_id in DEVICES:
            add_snapshot(device_id, "diagnostics_fault_status", at, [
                ("fault_words_1_18_0405", 0x0405, [1 if active else 0] + [0] * 11,
                 value, "bitmask")])
    # Periodic diagnostic plan snapshots (extended diagnostics/history).
    for offset in range(0, spec["seconds"], spec["diag_step"]):
        at = start + timedelta(seconds=offset)
        index = offset // spec["diag_step"]
        for device_id in DEVICES:
            add_snapshot(device_id, "diagnostics_bms", at, [
                ("bms_system_mask", 0x9000, [0, 1, 4095, 65535], {}, "bitmask"),
                ("bms_realtime", 0x900E, [900, 525, 65386, 22, 90, 100, 0, 0], {
                    "fields": {
                        "bms_soc": _diag_field("bms_soc", 0x9012, 90 + index % 10, "%", 90),
                        "bms_soh": _diag_field("bms_soh", 0x9013, 100, "%", 100),
                    }}, "block"),
            ])
            add_snapshot(device_id, "diagnostics_internal", at, [
                ("internal_measurement_mask", 0x06C0, [0, 504, 1, 65535], {}, "bitmask"),
                ("internal_a", 0x06C4, [1, 0, 65535, 65528, 14, 168, 184, 106], {
                    "fields": {
                        "leakage_current": _diag_field(
                            "leakage_current", 0x06C4, float(index % 3), "mA", index % 3),
                    }}, "block"),
            ])
            add_snapshot(device_id, "diagnostics_system", at, [
                ("runtime", 0x0426, [956, 25, 64760, 26, 7841, 520], {
                    "fields": {
                        "insulation_resistance": _diag_field(
                            "insulation_resistance", 0x042B, 520 + index % 5, "kΩ",
                            520 + index % 5),
                    }}, "block"),
            ])
            add_snapshot(device_id, "diagnostics_energy", at, [
                ("energy_statistics_mask", 0x0680, [0, 0, 4095, 65535], {}, "bitmask"),
                ("energy_statistics", 0x0684, [0, 1000, 0, 100], {
                    "fields": {
                        "pv_energy_today": _diag_field(
                            "pv_energy_today", 0x0684, 1.0 + (index % 100) * 0.01,
                            "kWh", [0, 100], scale=0.01, data_type="U32"),
                    }}, "block"),
            ])
            add_snapshot(device_id, "diagnostics_battery_limits", at, [
                ("battery_current_limits", 0x0644, [266, 1333], {
                    "fields": {
                        "battery_charge_current_limit": _diag_field(
                            "battery_charge_current_limit", 0x0644, 2.66, "A", 266,
                            scale=0.01),
                    }}, "block"),
            ])
            add_snapshot(device_id, "diagnostics_energy_storage_mode", at, [
                ("energy_storage_mode", 0x1110, [0], {
                    "fields": {
                        "energy_storage_mode": _diag_field(
                            "energy_storage_mode", 0x1110, 0, "mode", 0),
                    }}, "block"),
            ])
            add_snapshot(device_id, "diagnostics_pcc_source", at, [
                ("pcc_measurement_source_mode", 0x1060, [0], {
                    "fields": {
                        "pcc_measurement_source_mode": _diag_field(
                            "pcc_measurement_source_mode", 0x1060, 0, "mode", 0),
                    }}, "block"),
            ])
    if snapshots:
        _bulk(connection, aux_snapshot_sql, snapshots)
        _bulk(connection, aux_block_sql, aux_blocks)
        _bulk(connection, aux_value_sql, aux_values)
    connection.execute("PRAGMA optimize")
    connection.commit()
    connection.close()

    # Activity Log audit evidence: sessions and control/physical events.
    audit_path = path.with_name("ari-sofar-control-audit.sqlite")
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(audit_path) + suffix)
        if candidate.exists():
            candidate.unlink()
    store = ControlAuditStore(audit_path)
    try:
        session_count = spec["audit_sessions"]
        for session_index in range(session_count):
            at = start + timedelta(seconds=(session_index + 1) * spec["seconds"] // (session_count + 1))
            device_id = DEVICES[session_index % len(DEVICES)]
            session_id = store.begin_session(
                device_id=device_id, firmware="V120005",
                operator="synthetic-benchmark",
                authorization={"experiment_id": f"synthetic-{session_index}",
                               "experimental_policy": "synthetic"},
                started_at=_iso(at))
            for event_index in range(4):
                store.record_event(session_id, (
                    "interactive_control_session_requested" if event_index == 0 else
                    "interactive_control_proposal_updated" if event_index == 1 else
                    "interactive_control_command_reviewed" if event_index == 2 else
                    "interactive_control_session_ended"), {
                    "display_label": "Synthetic control event",
                    "summary": f"Synthetic session {session_index} event {event_index}",
                    "status": "ended" if event_index == 3 else "requested",
                })
            store.finish_session(
                session_id, status="ended_preparation_only",
                finished_at=_iso(at + timedelta(seconds=1)))
    finally:
        store.close()

    # Persisted operational System Log events (bounded store).
    log_path = path.with_name("ari-sofar-system-log.sqlite")
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(log_path) + suffix)
        if candidate.exists():
            candidate.unlink()
    log_store = SystemLogStore(log_path)
    log_rows = []
    log_count = spec["log_events"]
    cats = ("system", "communication", "acquisition", "gateway_transport", "storage")
    for index in range(log_count):
        at = start + timedelta(seconds=(index + 1) * spec["seconds"] // (log_count + 1))
        category = cats[index % len(cats)]
        device_id = None if index % 4 == 0 else DEVICES[index % len(DEVICES)]
        event = make_event(
            event_type=f"synthetic_{category}",
            message=f"Synthetic {category} operational event {index:05d}",
            category=category,
            severity="WARNING" if index % 13 == 0 else "INFO",
            source="Application" if category == "system" else "RS485",
            device_id=device_id,
            device_name=DEVICE_NAMES.get(device_id, device_id),
            timestamp_utc=_iso(at),
            metadata={"synthetic_index": index})
        log_rows.append((
            event["event_id"], event["timestamp_utc"], event["observation_timestamp"],
            event["ingestion_timestamp"], event["device_id"], event["device_name"],
            event["severity"], event["category"], event["source"], event["event_type"],
            event["message"], None, None, None, event.get("unit"),
            event.get("register_address"), event.get("register_hex"),
            event.get("function_code"), event.get("verification_status"),
            event.get("session_id"), event.get("correlation_id"),
            event.get("evidence_reference"), event.get("provenance"),
            json.dumps(event["metadata"], sort_keys=True, separators=(",", ":")),
            json.dumps(event["details"], sort_keys=True, separators=(",", ":")),
            event.get("occurrence_count", 1), event.get("first_occurrence_utc"),
            event.get("last_occurrence_utc"), event.get("aggregation_key")))
    try:
        _bulk(log_store.db, """INSERT INTO system_log_events(
            event_id,timestamp_utc,observation_timestamp,ingestion_timestamp,
            device_id,device_name,severity,category,source,event_type,message,
            previous_value_json,requested_value_json,observed_value_json,unit,
            register_address,register_hex,function_code,verification_status,
            session_id,correlation_id,evidence_reference,provenance,
            metadata_json,details_json,occurrence_count,first_occurrence_utc,
            last_occurrence_utc,aggregation_key)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            log_rows, size=2000)
    finally:
        log_store.close()
    return {
        "size": size, "start": _iso(start), "end": _iso(now),
        "cycles_per_device": cycles, "step_seconds": spec["step"],
        "measurements_per_cycle": len(CHANNELS),
        "log_events": log_count, "audit_sessions": spec["audit_sessions"],
        "database_path_is_synthetic": True,
    }


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * fraction))], 3)


def _measure_call(fn, repeats: int) -> dict:
    durations, sizes = [], []
    error = None
    for _ in range(repeats):
        started = time.perf_counter()
        try:
            value = fn()
            sizes.append(len(json.dumps(value, default=str)))
        except Exception as exc:  # noqa: BLE001 - benchmark reports failures
            error = f"{type(exc).__name__}: {exc}"
            value = None
        durations.append((time.perf_counter() - started) * 1000)
    return {
        "calls": repeats,
        "median_ms": round(statistics.median(durations), 3) if durations else None,
        "p95_ms": _percentile(durations, 0.95),
        "max_ms": round(max(durations), 3) if durations else None,
        "json_bytes": max(sizes) if sizes else None,
        "error": error,
    }


def _sqlite_plan(database: Path, sql: str, params: tuple = ()) -> list[str]:
    db = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = db.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
        return [" ".join(str(item) for item in row[3:]) for row in rows]
    finally:
        db.close()


class _Server:
    def __init__(self, database: Path, devices, catalogues):
        self.database = database
        self.devices = devices
        self.catalogues = catalogues
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.result = {}
        self.stop_flag = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        assert self.ready.wait(20)

    def stop(self):
        self.stop_flag = True
        self.thread.join(10)
        runner = self.result.get("runner")
        if runner is not None:
            self.loop.run_until_complete(runner.cleanup())
        self.loop.close()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        loop = self.loop
        result = self.result

        async def run():
            settings = Settings(
                str(self.database), str(ROOT / "registers/sofar_hyd_g3_v05.toml"),
                tuple(self.devices))
            app = create_app(settings, self.catalogues, str(self.database),
                             start_workers=False)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            runtime = app[RUNTIME]
            runtime.loop = loop
            result.update(runner=runner, runtime=runtime, port=site._server.sockets[0].getsockname()[1])
            self.ready.set()
            while not self.stop_flag:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.05)

        try:
            loop.run_until_complete(run())
        except Exception as exc:  # noqa: BLE001
            result["error"] = repr(exc)
            self.ready.set()
        finally:
            loop.run_until_complete(loop.shutdown_asyncgens())


def _api_probe(base_url: str, path: str, repeats: int) -> dict:
    durations, sizes, statuses = [], [], []
    for _ in range(repeats):
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(base_url + path, timeout=60) as response:
                body = response.read()
                statuses.append(response.status)
        except urllib.error.HTTPError as exc:
            body = exc.read()
            statuses.append(exc.code)
        durations.append((time.perf_counter() - started) * 1000)
        sizes.append(len(body))
    return {
        "path": path.split("&", 1)[0],
        "statuses": sorted(set(statuses)),
        "median_ms": round(statistics.median(durations), 3),
        "p95_ms": _percentile(durations, 0.95),
        "max_ms": round(max(durations), 3),
        "bytes": max(sizes) if sizes else 0,
    }


def _measure_queries(database: Path, device_id: str, end: datetime) -> dict:
    queries = EvidenceQueries(database)
    start_1800 = _iso(end - timedelta(seconds=1800))
    end_text = _iso(end)
    start_300 = _iso(end - timedelta(seconds=300))
    start_hour = _iso(end - timedelta(hours=1))
    db = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    try:
        cursor_row = db.execute(
            """SELECT measurement_id FROM measurements WHERE device_id=?
               AND name='inverter_active_power_l1' AND response_received_at>=?
               AND response_received_at<=? ORDER BY measurement_id LIMIT 1""",
            (device_id, start_1800, end_text)).fetchone()
        cursor = cursor_row[0] if cursor_row else 0
    finally:
        db.close()
    repeats = 5
    result = {
        "latest": _measure_call(lambda: queries.latest(device_id), repeats),
        "latest_internal": _measure_call(
            lambda: queries.latest_internal(device_id), repeats),
        "diagnostics": _measure_call(lambda: queries.diagnostics(device_id), repeats),
        "extended_diagnostics": _measure_call(
            lambda: queries.extended_diagnostics(device_id), repeats),
        "latest_metadata": _measure_call(
            lambda: queries.latest_metadata(device_id), repeats),
        "auxiliary_snapshots": _measure_call(
            lambda: queries.auxiliary_snapshots(device_id, 30), repeats),
        "battery_capacity_evidence": _measure_call(
            lambda: queries.battery_capacity_evidence(device_id), repeats),
        "battery_pack_evidence": _measure_call(
            lambda: queries.battery_pack_evidence(device_id), repeats),
        "pcc_source_evidence": _measure_call(
            lambda: queries.pcc_source_evidence(device_id), repeats),
        "diagnostic_history_bms_1h": _measure_call(
            lambda: queries.diagnostic_history(
                device_id, "diagnostics_bms", "bms_soc", start_hour, end_text),
            repeats),
        "series_300s": _measure_call(
            lambda: queries.series(device_id, "inverter_active_power_l1",
                                   start_300, end_text, 1200),
            repeats),
        "series_1800s": _measure_call(
            lambda: queries.series(device_id, "inverter_active_power_l1",
                                   start_1800, end_text, 1200),
            repeats),
        "series_after_cursor": _measure_call(
            lambda: queries.series(device_id, "inverter_active_power_l1",
                                   start_1800, end_text, 1200, after=cursor),
            repeats),
        "series_before_page": _measure_call(
            lambda: queries.series(device_id, "inverter_active_power_l1",
                                   start_1800, end_text, 1200, before=max(0, cursor)),
            repeats),
    }
    result["plans"] = {
        "series": _sqlite_plan(
            database,
            """SELECT m.measurement_id FROM measurements m
               INDEXED BY measurements_history
               WHERE m.device_id=? AND m.name=? AND m.response_received_at>=?
               AND m.response_received_at<=? ORDER BY m.measurement_id LIMIT 1201""",
            (device_id, "inverter_active_power_l1", start_1800, end_text)),
        "measurements_latest": _sqlite_plan(
            database,
            """SELECT m.measurement_id FROM measurements m
               WHERE m.device_id=? AND m.name=? ORDER BY m.measurement_id DESC LIMIT 1""",
            (device_id, "inverter_active_power_l1")),
        "auxiliary_snapshots": _sqlite_plan(
            database,
            """SELECT snapshot_id FROM auxiliary_snapshots WHERE device_id=?
               ORDER BY started_at DESC,snapshot_id DESC LIMIT 30""",
            (device_id,)),
        "auxiliary_blocks_snapshot": _sqlite_plan(
            database,
            """SELECT b.block_id FROM auxiliary_snapshots s
               JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
               JOIN auxiliary_values v ON v.block_id=b.block_id
               WHERE s.device_id=? AND s.kind='device_metadata'
               ORDER BY b.response_received_at DESC LIMIT 64""",
            (device_id,)),
    }
    return result


def _measure_browser(base_url: str, runtime, device_ids, seconds: float) -> dict:
    from playwright.sync_api import sync_playwright

    requests: list[tuple[str, str, int]] = []
    console_errors: list[str] = []
    stop_ticker = threading.Event()
    published = {"cycles": 0, "log_events": 0}

    def ticker():
        loop = runtime.loop
        index = 0
        while not stop_ticker.is_set():
            if loop is not None:
                for device_id in device_ids:
                    try:
                        loop.call_soon_threadsafe(
                            runtime.publish, device_id, "simulated-cycle")
                    except Exception:
                        pass
            published["cycles"] += 1
            index += 1
            stop_ticker.wait(1.0)

    ticker_thread = threading.Thread(target=ticker, daemon=True)
    ticker_thread.start()

    def attach(page):
        def on_response(response):
            url = response.url
            if "/api/" not in url:
                return
            parsed = urllib.parse.urlsplit(url)
            path = parsed.path
            for device_id in device_ids:
                path = path.replace(device_id, "{device}")
            length = response.headers.get("content-length")
            try:
                size = int(length) if length else 0
            except ValueError:
                size = 0
            requests.append((path, parsed.query, size))
        page.on("response", on_response)
        page.on("pageerror", lambda error: console_errors.append(str(error)))
        page.on("console", lambda message: console_errors.append(message.text)
                if message.type == "error" else None)

    def snapshot_counts():
        counts = Counter()
        sizes = Counter()
        for path, _query, size in requests:
            counts[path] += 1
            sizes[path] += size
        return counts, sizes

    def window_metrics(page, duration_s, *, cdp):
        counts_before = Counter()
        bytes_before = Counter()
        for path, _query, size in requests:
            counts_before[path] += 1
            bytes_before[path] += size
        cdp.send("Performance.enable")
        before = {item["name"]: item["value"] for item in
                  cdp.send("Performance.getMetrics")["metrics"]}
        started = time.monotonic()
        page.wait_for_timeout(int(duration_s * 1000))
        elapsed = max(0.001, time.monotonic() - started)
        after = {item["name"]: item["value"] for item in
                 cdp.send("Performance.getMetrics")["metrics"]}
        counts_after = Counter()
        bytes_after = Counter()
        for path, _query, size in requests:
            counts_after[path] += 1
            bytes_after[path] += size
        counts = {path: counts_after[path] - counts_before[path]
                  for path in counts_after if counts_after[path] > counts_before[path]}
        sizes = {path: bytes_after[path] - bytes_before[path]
                 for path in bytes_after if bytes_after[path] > bytes_before[path]}
        scale = 60.0 / elapsed
        return {
            "window_seconds": round(elapsed, 2),
            "requests": sum(counts.values()),
            "requests_per_minute": round(sum(counts.values()) * scale, 1),
            "bytes": sum(sizes.values()),
            "bytes_per_minute": round(sum(sizes.values()) * scale, 1),
            "by_path": {path: {"requests": count,
                               "requests_per_minute": round(count * scale, 1),
                               "bytes": sizes.get(path, 0)}
                        for path, count in sorted(counts.items())},
            "cpu_task_seconds": round(after.get("TaskDuration", 0) -
                                      before.get("TaskDuration", 0), 4),
            "cpu_fraction": round((after.get("TaskDuration", 0) -
                                   before.get("TaskDuration", 0)) / elapsed, 4),
            "js_heap_used_bytes": int(after.get("JSHeapUsedSize", 0)),
            "js_heap_delta_bytes": int(after.get("JSHeapUsedSize", 0) -
                                       before.get("JSHeapUsedSize", 0)),
            "dom_nodes": int(after.get("Nodes", 0)),
        }

    result = {}
    try:
        with sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            page = context.new_page()
            attach(page)
            cdp = context.new_cdp_session(page)
            started = time.perf_counter()
            page.goto(base_url)
            page.locator("#device-select option").first.wait_for(
                state="attached", timeout=30000)
            page.locator("#footer-cycle").get_by_text("synthetic", exact=False).wait_for(
                timeout=30000)
            page.locator("#history-plot circle").first.wait_for(timeout=30000)
            result["initial_load_ms"] = round((time.perf_counter() - started) * 1000, 1)
            page.wait_for_timeout(800)

            # Live dashboard resource use.
            result["live"] = window_metrics(page, seconds, cdp=cdp)

            # History full refresh/render timing (forced fetch) and incremental
            # refresh (waits for the next 4s cadence).
            render = page.evaluate("""async () => {
              const module = await import('/static/js/history.js');
              const started = performance.now();
              await module.refreshHistory(true);
              return {
                force_ms: performance.now() - started,
                points: document.querySelectorAll('#history-plot circle').length,
                svgNodes: document.querySelectorAll('#history-plot *').length,
              };
            }""")
            result["history_render"] = render
            page.wait_for_timeout(4200)
            incremental = page.evaluate("""async () => {
              const module = await import('/static/js/history.js');
              const started = performance.now();
              await module.refreshHistory(false);
              return {call_ms: performance.now() - started,
                      lastRefreshAgeMs: Date.now() - module.state.lastRefreshAt,
                      points: document.querySelectorAll('#history-plot circle').length};
            }""")
            result["history_incremental"] = incremental

            # Activity Log open/render and auto-refresh work.
            page.locator("#system-log-open").click()
            page.locator("#system-log-panel").wait_for(state="visible", timeout=10000)
            page.locator("#activity-open").click()
            page.locator('[data-drawer="activity"]').wait_for(
                state="visible", timeout=10000)
            activity_started = time.perf_counter()
            page.locator("#activity-body .activity-event").first.wait_for(
                state="visible", timeout=30000)
            result["activity_open_ms"] = round(
                (time.perf_counter() - activity_started) * 1000, 1)
            result["activity_auto_refresh"] = window_metrics(page, 6.0, cdp=cdp)
            page.locator('[data-drawer="activity"] [data-close]').click()
            page.locator('[data-drawer="activity"]').wait_for(
                state="hidden", timeout=5000)

            # System Log reload/render and live events.
            page.locator("#system-log-refresh").evaluate("el => el.click()")
            page.locator("#system-log-rows .syslog-row").first.wait_for(
                state="visible", timeout=30000)
            result["system_log_live"] = window_metrics(page, 5.0, cdp=cdp)

            # Collapsed/closed panel work (no row rendering or extra requests).
            page.locator("#system-log-close").click()
            page.locator("#system-log-panel").wait_for(state="hidden", timeout=5000)
            result["system_log_closed"] = window_metrics(page, 5.0, cdp=cdp)
            page.locator("#system-log-open").click()
            page.locator("#system-log-panel").wait_for(state="visible", timeout=5000)
            page.wait_for_timeout(300)

            # Background-tab work: simulate hidden visibility without closing page.
            page.evaluate("""() => {
              window.__benchVisibility = 'hidden';
              Object.defineProperty(document, 'visibilityState', {
                configurable: true,
                get: () => window.__benchVisibility || 'visible',
              });
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            result["hidden_tab"] = window_metrics(page, 7.0, cdp=cdp)
            page.evaluate("""() => {
              window.__benchVisibility = 'visible';
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            page.wait_for_timeout(1500)
            result["after_visible_recovery"] = {
                "requests": len(requests),
                "history_points": page.locator("#history-plot circle").count(),
            }
            result["console_errors"] = console_errors
            context.close()
            browser.close()
    finally:
        stop_ticker.set()
        ticker_thread.join(5)
    result["simulated_cycle_ticks"] = published["cycles"]
    result["all_request_count"] = len(requests)
    result["all_request_bytes"] = sum(item[2] for item in requests)
    return result


def run_benchmark(args) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"phase2d-{args.size}-") as temp_dir:
        database = Path(temp_dir) / "synthetic-ari-labor.sqlite"
        build_started = time.perf_counter()
        metadata = build_dataset(database, args.size)
        metadata["build_seconds"] = round(time.perf_counter() - build_started, 2)
        metadata["database_bytes"] = sum(
            Path(str(database) + suffix).stat().st_size
            for suffix in ("", "-wal", "-shm")
            if Path(str(database) + suffix).exists())
        end = datetime.fromisoformat(metadata["end"])

        base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
        devices = tuple(
            replace(base, id=device_id, name=DEVICE_NAMES[device_id],
                    transport="remote_rtu", address="SET_LOCALLY",
                    enabled=True, poll_interval=1.0, catalogue="sofar_hyd_g3",
                    gateway_channel=f"ch_{index}")
            for index, device_id in enumerate(DEVICES))
        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
        catalogues = {device.id: catalogue for device in devices}

        queries = _measure_queries(database, DEVICES[0], end)
        server = _Server(database, devices, catalogues)
        server.start()
        try:
            if "error" in server.result:
                raise RuntimeError(server.result["error"])
            base_url = f"http://127.0.0.1:{server.result['port']}"
            start_1800 = urllib.parse.quote(_iso(end - timedelta(seconds=1800)))
            end_q = urllib.parse.quote(_iso(end))
            start_hour = urllib.parse.quote(_iso(end - timedelta(hours=1)))
            paths = [
                "/api/v1/devices",
                f"/api/v1/devices/{DEVICES[0]}/latest?compact=1",
                f"/api/v1/devices/{DEVICES[0]}/diagnostics",
                f"/api/v1/devices/{DEVICES[0]}/extended-diagnostics",
                f"/api/v1/devices/{DEVICES[0]}/history/series?"
                f"channel=inverter_active_power_l1&start={start_1800}&end={end_q}&limit=1200",
                f"/api/v1/devices/{DEVICES[0]}/diagnostic-history?"
                f"kind=diagnostics_bms&field=bms_soc&start={start_hour}&end={end_q}",
                f"/api/v1/activity?device={DEVICES[0]}&page=1&page_size=25",
                f"/api/v1/activity?device={DEVICES[0]}&category=observed_state&page=1&page_size=25",
                f"/api/v1/activity?device={DEVICES[0]}&start={start_hour}&end={end_q}&format=jsonl",
                "/api/v1/system-log?page_size=200",
                "/api/v1/system-log?severity=WARNING&page_size=100&search=Synthetic",
                f"/api/v1/system-log?device={DEVICES[0]}&start={start_hour}&end={end_q}&format=jsonl",
                "/api/v1/storage/overview",
            ]
            repeats = 5 if args.size == "6h" else 3
            api = [_api_probe(base_url, path, repeats) for path in paths]
            browser_result = None
            if not args.skip_browser:
                try:
                    browser_result = _measure_browser(
                        base_url + "/", server.result["runtime"], DEVICES,
                        args.browser_seconds)
                except Exception as exc:  # noqa: BLE001
                    browser_result = {"error": f"{type(exc).__name__}: {exc}"}
        finally:
            server.stop()
        return {
            "phase": "2D",
            "shape": metadata,
            "queries": queries,
            "api": api,
            "browser": browser_result,
            "isolation": {
                "synthetic_database_outside_repository": True,
                "production_database_opened": False,
                "physical_device_requests": 0,
                "service_started_or_restarted": False,
            },
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", default="6h", choices=tuple(DURATIONS))
    parser.add_argument("--output", required=True)
    parser.add_argument("--browser-seconds", type=float, default=12.0)
    parser.add_argument("--skip-browser", action="store_true")
    args = parser.parse_args()
    result = run_benchmark(args)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "shape": result["shape"],
        "query_medians_ms": {key: value.get("median_ms")
                             for key, value in result["queries"].items()
                             if isinstance(value, dict) and "median_ms" in value},
        "api_medians_ms": {item["path"]: item["median_ms"] for item in result["api"]},
        "browser": result["browser"],
    }, indent=2))


if __name__ == "__main__":
    main()
