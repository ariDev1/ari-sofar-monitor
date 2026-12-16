"""Reproducible isolated SQLite benchmark generator and query benchmark.

Usage:
  python tools/benchmarks/bench_db.py build <path> <cycles> <mode: full|reduced> <devices>
  python tools/benchmarks/bench_db.py bench <path> <cycles> <mode> <devices> <out.json>

No production database, production config, network or physical device is used.
The synthetic datasets include two device identities, varied catalogue/mask
identities, failed blocks, missing measurements, deferred operating state,
historical gaps and auxiliary snapshot evidence. The million-cycle reduced
shape is intentionally lower density than the full shape; baseline and
candidate must be measured on the identical dataset file (or identical copies).
"""
from __future__ import annotations

import json
import os
import random
import resource
import sqlite3
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ari_sofar.retention import plan_retention, storage_report  # noqa: E402
from ari_sofar.storage import Store  # noqa: E402
from ari_sofar.web.queries import EvidenceQueries  # noqa: E402

BENCH_REFERENCE = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
CATALOGUES = (
    ("sofar_hyd_g3_v05", "0.5.0"),
    ("sofar_hyd_g3", "0.2.0"),
)
DECODER_VERSION = "ari-sofar-decoder/0.1.1"
FULL_NAMES = (
    "ac_frequency", "inverter_active_power_total", "inverter_reactive_power_total",
    "inverter_apparent_power_total_reported", "pcc_active_power_total",
    "pcc_reactive_power_total", "pcc_apparent_power_total_reported",
    "ac_voltage_l1", "ac_voltage_l2", "ac_voltage_l3",
    "inverter_current_l1", "inverter_current_l2", "inverter_current_l3",
    "inverter_active_power_l1", "inverter_active_power_l2", "inverter_active_power_l3",
    "inverter_reactive_power_l1", "inverter_reactive_power_l2", "inverter_reactive_power_l3",
    "inverter_power_factor_l1_candidate", "inverter_power_factor_l2_candidate",
    "inverter_power_factor_l3_candidate", "pcc_current_l1", "pcc_current_l2", "pcc_current_l3",
    "pcc_active_power_l1", "pcc_active_power_l2", "pcc_active_power_l3",
    "pcc_reactive_power_l1", "pcc_reactive_power_l2", "pcc_reactive_power_l3",
    "pcc_power_factor_l1", "pcc_power_factor_l2", "pcc_power_factor_l3",
    "power_factor_total_reported", "active_power_external_generation_reported",
    "active_power_load_system_reported", "pv1_voltage", "pv1_current", "pv1_power",
    "pv2_voltage", "pv2_current", "pv2_power", "battery1_voltage", "battery1_current",
    "battery1_power", "battery1_soc", "battery1_soh",
)
REDUCED_NAMES = (
    "inverter_active_power_l1", "inverter_active_power_l2",
    "inverter_active_power_l3", "inverter_active_power_total",
    "inverter_operating_state", "ac_voltage_l1", "inverter_current_l1",
)
AUX_PARAMETERS = (
    "general_capability_mask", "internal_measurement_mask", "energy_statistics_mask",
    "battery_charge_daily", "battery_discharge_daily", "grid_purchase_daily",
    "grid_feed_in_daily", "pv_energy_today", "pv_energy_total",
)


def _unit_for(name: str) -> str:
    if "power" in name and "factor" not in name:
        return "W"
    if "voltage" in name:
        return "V"
    if "current" in name:
        return "A"
    if "frequency" in name:
        return "Hz"
    if "soc" in name or "soh" in name:
        return "%"
    if "energy" in name or "_daily" in name:
        return "kWh"
    if "state" in name:
        return "code"
    return "1"


def _value_for(name: str, index: int) -> float:
    unit = _unit_for(name)
    if unit == "W":
        return 1000.0 + (index % 100)
    if unit == "V":
        return 230.0 + (index % 5) * 0.1
    if unit == "A":
        return 4.0 + (index % 7) * 0.1
    if unit == "Hz":
        return 50.0
    if unit == "%":
        return 80.0
    if name == "inverter_operating_state":
        return 2.0 if index % 13 else 8.0
    if "factor" in name:
        return 0.95
    return 1.0


def _mask_words(device_index: int, catalogue_index: int) -> list[int]:
    # Both devices/catalogues keep most measurements supported; device 1 under
    # the older catalogue has a deliberately different capability mask so
    # historical qualification must come from each own block.
    if device_index == 1 and catalogue_index == 1:
        return [0xFFEF, 0xFFFF, 0xFFFF, 0xFFFF]
    return [0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF]


def build(path: str, cycles: int, mode: str, devices: int) -> None:
    if mode not in ("full", "reduced"):
        raise ValueError("mode must be full or reduced")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(target) + suffix)
        if candidate.exists():
            candidate.unlink()
    Store(target).close()
    connection = sqlite3.connect(str(target), timeout=120)
    connection.execute("PRAGMA synchronous=OFF")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA cache_size=-200000")
    rng = random.Random(0x592)

    names = FULL_NAMES if mode == "full" else REDUCED_NAMES
    batch = 500
    total_measurements = 0
    total_blocks = 0
    raw_pv = json.dumps([3500, 40, 1400, 3490, 35, 1220])
    raw_bat = json.dumps([512, 85, 430, 280, 640, 990])
    auxiliary_counter = 0
    for start in range(0, cycles, batch):
        end = min(cycles, start + batch)
        cycle_rows = []
        block_rows = []  # tuples for explicit column insert, plus metadata map
        measurement_rows = []
        for index in range(start, end):
            device = f"dev{index % devices}"
            device_index = index % devices
            # Leave deterministic two-second gaps every 997 cycles while
            # keeping the final cycle near BENCH_REFERENCE so fixed-window
            # queries end at the latest stored evidence.
            gap_before_end = 2 * ((cycles - 1) // 997)
            offset = ((cycles - index) +
                      2 * (index // 997) - gap_before_end)
            at = (BENCH_REFERENCE - timedelta(seconds=offset)).isoformat()
            # Older 10% of history carries the base catalogue identity; the
            # recent 90% (including all fixed-window benchmark ranges) carries
            # the v05 identity, preserving mixed-catalogue evidence without
            # making the measured recent window differ by dataset size.
            catalogue_index = 1 if index < cycles // 10 else 0
            catalogue_id, catalogue_version = CATALOGUES[catalogue_index]
            cycle_id = f"c{index:08d}"
            overrun = 1 if index % 10007 == 0 else 0
            failed = index % 1009 == 0
            cycle_rows.append((
                cycle_id, device, at, at, catalogue_id, catalogue_version,
                DECODER_VERSION, overrun,
                "partial_failure" if failed else "success",
                "compatible_unverified_wildcard",
            ))
            mask = _mask_words(device_index, catalogue_index)
            ac_words = json.dumps(mask + [0] * 58)
            ac_outcome = "communication_error" if failed else "success"
            ac_raw = None if failed else ac_words
            ac_decode = "not_run" if failed else "success"
            ac_id = len(block_rows)
            block_rows.append((
                cycle_id, device, "ac", 0x0480, 62, at, at, 5.25,
                ac_outcome, "synthetic timeout" if failed else None, ac_raw,
                ac_decode, "success", catalogue_id, catalogue_version,
                DECODER_VERSION, None, None,
            ))
            pv_id = None
            bat_id = None
            if mode == "full" or (index % 10 == 0 and not failed):
                pv_id = len(block_rows)
                block_rows.append((
                    cycle_id, device, "pv", 0x0584, 6, at, at, 4.75,
                    "success", None, raw_pv, "success", "success",
                    catalogue_id, catalogue_version, DECODER_VERSION, None, None,
                ))
                bat_id = len(block_rows)
                block_rows.append((
                    cycle_id, device, "battery", 0x0604, 6, at, at, 4.5,
                    "success", None, raw_bat, "success", "success",
                    catalogue_id, catalogue_version, DECODER_VERSION, None, None,
                ))
            internal_mask_id = None
            if index % 50 == 0 and not failed:
                internal_mask_id = len(block_rows)
                block_rows.append((
                    cycle_id, device, "internal_mask", 0x06C0, 4, at, at, 4.25,
                    "success", None, json.dumps([0, 504, 1, 65535]),
                    "success", "success", catalogue_id, catalogue_version,
                    DECODER_VERSION, None, None,
                ))
            if not failed:
                for name_index, name in enumerate(names):
                    # Missing measurements in every 103rd cycle exercise
                    # missingness without zero fabrication.
                    if index % 103 == 0 and name in (
                            "inverter_active_power_l2", "pv1_current"):
                        continue
                    if name == "inverter_operating_state":
                        # Deferred operating-state observations (every fifth
                        # cycle) exercise historical state freshness.
                        if index % 5 != 0:
                            continue
                        address = 0x0404
                        raw_words = "[2]" if index % 13 else "[8]"
                        block_id = ac_id
                    else:
                        address = 0x0480 + name_index
                        raw_words = f"[{index % 7}]"
                        block_id = ac_id
                    value = _value_for(name, index)
                    if name in ("pv1_voltage", "pv1_current", "pv1_power",
                                "pv2_voltage", "pv2_current", "pv2_power") and pv_id is not None:
                        block_id = pv_id
                    if name.startswith("battery1_") and bat_id is not None:
                        block_id = bat_id
                    measurement_rows.append((
                        cycle_id, device, name, address, raw_words, value,
                        _unit_for(name), DECODER_VERSION, "provisional",
                        catalogue_version, block_id, catalogue_id, at, at, 5.25,
                        "unvalidated_preserved", "provisional",
                    ))
                if mode == "full" and index % 5 == 0:
                    # Deferred operating-state observations also exist in the
                    # full-shape fixture so latest_internal/energy/state lookups
                    # exercise real stored state rows.
                    measurement_rows.append((
                        cycle_id, device, "inverter_operating_state", 0x0404,
                        "[2]" if index % 13 else "[8]",
                        2.0 if index % 13 else 8.0, "code",
                        DECODER_VERSION, "provisional", catalogue_version,
                        ac_id, catalogue_id, at, at, 5.25,
                        "unvalidated_preserved", "provisional"))
                if mode == "reduced" and pv_id is not None and bat_id is not None:
                    # Sparse PV/battery measurements keep representative
                    # evidence in the reduced scaling fixture without changing
                    # its dominant AC measurement density.
                    for extra_name, extra_address, extra_unit in (
                            ("pv1_power", 0x0584, "W"),
                            ("pv2_power", 0x0586, "W")):
                        measurement_rows.append((
                            cycle_id, device, extra_name, extra_address,
                            f"[{index % 13}]", 1200.0 + (index % 50),
                            extra_unit, DECODER_VERSION, "provisional",
                            catalogue_version, pv_id, catalogue_id, at, at,
                            4.75, "unvalidated_preserved", "provisional"))
                    for extra_name, extra_address, extra_unit in (
                            ("battery1_power", 0x0606, "W"),
                            ("battery1_soc", 0x0608, "%")):
                        measurement_rows.append((
                            cycle_id, device, extra_name, extra_address,
                            f"[{index % 7}]", 500.0 + (index % 20),
                            extra_unit, DECODER_VERSION, "provisional",
                            catalogue_version, bat_id, catalogue_id, at, at,
                            4.5, "unvalidated_preserved", "provisional"))
                if internal_mask_id is not None:
                    measurement_rows.append((
                        cycle_id, device, "internal_mask", 0x06C0, "[0, 504, 1, 65535]",
                        0.0, "1", DECODER_VERSION, "provisional",
                        catalogue_version, internal_mask_id, catalogue_id, at,
                        at, 4.25, "unvalidated_preserved", "provisional"))
                    measurement_rows.append((
                        cycle_id, device, "dc_bus_voltage", 0x06CC, f"[{6500 + index % 100}]",
                        650.0 + (index % 100) * 0.1, "V", DECODER_VERSION,
                        "provisional", catalogue_version, internal_mask_id,
                        catalogue_id, at, at, 4.25, "unvalidated_preserved",
                        "provisional"))
        connection.executemany(
            "INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,"
            "catalogue_id,catalogue_version,decoder_version,overrun,"
            "communication_outcome,catalogue_compatibility_status) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)", cycle_rows)
        connection.executemany(
            "INSERT INTO blocks(cycle_id,device_id,name,start_address,register_count,"
            "request_started_at,response_received_at,latency_ms,outcome,error,"
            "raw_words_json,decode_outcome,storage_outcome,catalogue_id,"
            "catalogue_version,decoder_version,decode_error,storage_error) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", block_rows)
        block_ids_by_device = {}
        first_id = connection.execute(
            "SELECT MIN(block_id) FROM blocks WHERE cycle_id=?",
            (cycle_rows[0][0],)).fetchone()[0]
        # Batch block ids are sequential in insertion order; resolve exact IDs
        # from the cycle/name pairs with one query per batch.
        ids_by_cycle_name = {}
        for row in connection.execute(
                "SELECT cycle_id,name,block_id FROM blocks WHERE block_id>=? "
                "AND block_id<? ORDER BY block_id",
                (first_id, first_id + len(block_rows))):
            ids_by_cycle_name[(row[0], row[1])] = row[2]
        by_cycle = {}
        for cycle_id, device, name, *_rest in block_rows:
            by_cycle.setdefault(cycle_id, {})[name] = ids_by_cycle_name[
                (cycle_id, name)]
        resolved_measurements = []
        for row in measurement_rows:
            cycle_id, device, name, address, raw_words, value, unit, dec, sem, cat_ver, local_block, cat_id, req, resp, latency, sign, val = row
            block_name = "ac"
            if name.startswith("pv"):
                block_name = "pv"
            elif name.startswith("battery1_"):
                block_name = "battery"
            elif name in ("internal_mask", "dc_bus_voltage"):
                block_name = "internal_mask"
            block_id = by_cycle[cycle_id].get(block_name, by_cycle[cycle_id]["ac"])
            resolved_measurements.append((
                cycle_id, device, name, address, raw_words, value, unit, dec,
                sem, cat_ver, block_id, cat_id, req, resp, latency, sign, val,
            ))
        connection.executemany(
            "INSERT INTO measurements(cycle_id,device_id,name,raw_address,"
            "raw_words_json,value,unit,decoder_version,semantic_status,"
            "catalogue_version,block_id,catalogue_id,request_started_at,"
            "response_received_at,communication_latency_ms,sign_status,"
            "validation_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            resolved_measurements)
        connection.commit()
        total_measurements += len(resolved_measurements)
        total_blocks += len(block_rows)

        # Auxiliary snapshot evidence every 2000 cycles (bounded fixture size).
        if start % 2000 == 0:
            snap_index = start // 2000
            when = (BENCH_REFERENCE - timedelta(seconds=cycles - start)).isoformat()
            snapshot_id = f"aux-{snap_index:06d}"
            device = f"dev{snap_index % devices}"
            connection.execute(
                "INSERT INTO auxiliary_snapshots(snapshot_id,device_id,kind,"
                "started_at,completed_at,catalogue_id,catalogue_version,"
                "decoder_version,compatibility_status,discovery_status) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (snapshot_id, device, "diagnostics_energy", when, when,
                 "sofar_g3_aux_122_research", "0.5.0-candidate6",
                 "ari-sofar-diagnostics/0.1.0",
                 "unknown_firmware_applicability", "completed"))
            for param in AUX_PARAMETERS:
                cursor = connection.execute(
                    "INSERT INTO auxiliary_blocks(snapshot_id,parameter_id,"
                    "start_address,register_count,request_started_at,"
                    "response_received_at,latency_ms,outcome,raw_words_json,"
                    "decode_outcome,storage_outcome) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (snapshot_id, param, 0x0684, 4, when, when, 2.0,
                     "success", "[0, 1, 2, 3]", "success", "success"))
                aux_block_id = cursor.lastrowid
                # Counter reset style sequence: daily counters rise then drop at
                # a deterministic boundary; lifetime counters only rise.
                value = (snap_index * 2 % 100) * 0.01 if param.endswith("_daily") \
                    else snap_index * 0.1
                if param.endswith("_today"):
                    value = (snap_index * 2 % 100) * 0.01
                elif param.endswith("_total"):
                    value = snap_index * 0.1
                value_json = json.dumps({
                    "fields": {param: {
                        "value": value, "unit": "kWh", "raw_words": [0, 1],
                        "address": 0x0684, "scale": 0.01, "data_type": "U32",
                        "semantic_status": "documented_unverified"}}})
                connection.execute(
                    "INSERT INTO auxiliary_values(block_id,value_json,unit,"
                    "interpretation,semantic_status,definition_source,"
                    "decoder_version) VALUES(?,?,?,?,?,?,?)",
                    (aux_block_id, value_json, "kWh", None,
                     "documented_unverified", "synthetic",
                     "ari-sofar-diagnostics/0.1.0"))
            connection.commit()
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.close()
    print(json.dumps({
        "path": str(target), "cycles": cycles, "mode": mode,
        "devices": devices, "blocks": total_blocks,
        "measurements": total_measurements,
        "bytes": target.stat().st_size,
    }))


def _rss_kb() -> int | None:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass
    return None


def timed(fn, repeats: int = 7, *, serialization: bool = False) -> dict:
    values = []
    serialize_values = []
    result = None
    for iteration in range(repeats):
        started = time.perf_counter()
        cpu_started = time.process_time()
        result = fn()
        values.append((time.perf_counter() - started) * 1000)
        if serialization:
            s0 = time.perf_counter()
            payload = json.dumps(result)
            serialize_values.append((time.perf_counter() - s0) * 1000)
            bytes_estimate = len(payload)
        else:
            bytes_estimate = len(json.dumps(result)) if result is not None else 0
        values[-1]  # keep cpu timing available only for last iteration
        del cpu_started
    values.sort()
    out = {
        "median_ms": round(statistics.median(values), 3),
        "min_ms": round(values[0], 3),
        "p95_ms": round(values[min(len(values) - 1, int(len(values) * 0.95))], 3),
        "max_ms": round(values[-1], 3),
        "runs": len(values),
        "result_size_estimate": bytes_estimate,
    }
    if serialization:
        serialize_values.sort()
        out["serialization_median_ms"] = round(statistics.median(serialize_values), 3)
    return out


def _plan(connection, sql: str, params) -> list[list]:
    return [[str(value) for value in row]
            for row in connection.execute("EXPLAIN QUERY PLAN " + sql, params)]


def benchmark(path: str, cycles: int, mode: str, devices: int, out_path: str) -> None:
    queries = EvidenceQueries(path)
    read_only = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    read_only.row_factory = sqlite3.Row
    end = (BENCH_REFERENCE + timedelta(seconds=1)).isoformat()
    start2 = (BENCH_REFERENCE - timedelta(minutes=2)).isoformat()
    start60 = (BENCH_REFERENCE - timedelta(minutes=60)).isoformat()
    earlier = (BENCH_REFERENCE - timedelta(hours=2)).isoformat()
    device = "dev0"
    repeats = 11 if cycles <= 10000 else (7 if cycles <= 100000 else 3)
    with queries.connect() as connection:
        dataset = {
            "path": str(path),
            "cycles": connection.execute("SELECT COUNT(*) FROM cycles").fetchone()[0],
            "blocks": connection.execute("SELECT COUNT(*) FROM blocks").fetchone()[0],
            "measurements": connection.execute(
                "SELECT COUNT(*) FROM measurements").fetchone()[0],
            "auxiliary_snapshots": connection.execute(
                "SELECT COUNT(*) FROM auxiliary_snapshots").fetchone()[0],
            "auxiliary_blocks": connection.execute(
                "SELECT COUNT(*) FROM auxiliary_blocks").fetchone()[0],
            "schema_version": connection.execute(
                "SELECT version FROM schema_info LIMIT 1").fetchone()[0],
            "bytes": Path(path).stat().st_size,
            "wal_bytes": Path(str(path) + "-wal").stat().st_size
            if Path(str(path) + "-wal").exists() else 0,
            "requested_cycles": cycles,
            "mode": mode,
            "devices": devices,
        }
        sample = connection.execute(
            """SELECT m.measurement_id,m.cycle_id,b.block_id,b.name
               FROM measurements m JOIN blocks b ON b.block_id=m.block_id
               JOIN cycles c ON c.cycle_id=m.cycle_id
               WHERE m.device_id=? AND b.name='ac'
               ORDER BY m.measurement_id DESC LIMIT 1""", (device,)).fetchone()
        snapshot = connection.execute(
            "SELECT snapshot_id FROM auxiliary_snapshots WHERE device_id=? "
            "ORDER BY started_at DESC LIMIT 1", (device,)).fetchone()
    results: dict = {
        "dataset": dataset,
        "environment": {
            "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
            "platform": sys.platform, "benchmark_reference": BENCH_REFERENCE.isoformat(),
            "peak_rss_kb": _rss_kb(),
        },
        "queries": {},
        "plans": {},
    }
    query_specs = [
        ("latest", lambda: queries.latest(device), False),
        ("latest_internal", lambda: queries.latest_internal(device), False),
        ("diagnostics", lambda: queries.diagnostics(device), False),
        ("series_l1_2min", lambda: queries.series(
            device, "inverter_active_power_l1", start2, end, 1200), True),
        ("series_l1_60min", lambda: queries.series(
            device, "inverter_active_power_l1", start60, end, 5000), True),
        ("history_l1_2min", lambda: queries.history(
            device, "inverter_active_power_l1", start2, end, 1000), False),
        ("series_failures", lambda: queries.series_failures(
            device, "inverter_active_power_l1", start2, end), False),
        ("calculated_pf_l1_2min", lambda: queries.calculated_series(
            device, "inverter_calculated_pf_l1", start2, end, 1200,
            catalogue_id="sofar_hyd_g3_v05", catalogue_version="0.5.0"), True),
        ("calculated_pf_l1_2min_compact", lambda: queries.calculated_series(
            device, "inverter_calculated_pf_l1", start2, end, 1200,
            catalogue_id="sofar_hyd_g3_v05", catalogue_version="0.5.0",
            compact=True), True),
        ("calculated_apparent_l1_60min", lambda: queries.calculated_series(
            device, "inverter_apparent_power_l1", start60, end, 5000,
            catalogue_id="sofar_hyd_g3_v05", catalogue_version="0.5.0"), True),
        ("energy_l1_60min", lambda: queries.energy(
            device, "inverter_active_power_l1", start60, end, 2.0), False),
        ("storage_report", lambda: storage_report(
            path, None, None, devices=tuple(f"dev{i}" for i in range(devices))), False),
        ("retention_plan", lambda: plan_retention(path, start60), False),
        ("exact_sample", lambda: queries.sample(device, sample[0])
         if sample else None, False),
        ("raw_block", lambda: queries.raw(device, sample[1]) if sample else None, True),
        ("auxiliary_snapshots", lambda: queries.auxiliary_snapshots(device, 30), False),
        ("auxiliary_snapshot", lambda: queries.auxiliary_snapshot(
            device, snapshot[0]) if snapshot else None, False),
        ("extended_diagnostics", lambda: queries.extended_diagnostics(device), False),
        ("operating_transitions_60min", lambda: queries.operating_transitions(
            device, start60, end, 100), False),
    ]
    # The compact option only exists in the candidate; baseline falls back to
    # the full call so baseline artifacts still record a comparable entry.
    try:
        queries.calculated_series(
            device, "inverter_calculated_pf_l1", start2, end, 1,
            catalogue_id="sofar_hyd_g3_v05", catalogue_version="0.5.0",
            compact=True)
    except TypeError:
        query_specs = [spec for spec in query_specs
                       if spec[0] != "calculated_pf_l1_2min_compact"]
    for name, fn, serialize in query_specs:
        try:
            results["queries"][name] = timed(fn, repeats, serialization=serialize)
        except Exception as exc:  # preserve machine-readable failure context
            results["queries"][name] = {
                "error": f"{type(exc).__name__}: {exc}"}
    results["plans"] = {
        "latest_cycle": _plan(read_only, """SELECT * FROM cycles WHERE device_id=?
            AND completed_at IS NOT NULL AND communication_outcome != 'paused'
            ORDER BY started_at DESC, cycle_id DESC LIMIT 1""", (device,)),
        "latest_measurement": _plan(read_only, """SELECT m.measurement_id FROM measurements m
            LEFT JOIN blocks b ON b.block_id=m.block_id
            JOIN cycles c ON c.cycle_id=m.cycle_id
            WHERE m.device_id=? AND m.name=?
            ORDER BY m.measurement_id DESC LIMIT 1""",
            (device, "inverter_operating_state")),
        "series": _plan(read_only, """SELECT m.measurement_id FROM measurements m
            JOIN cycles c ON c.cycle_id=m.cycle_id LEFT JOIN blocks b ON b.block_id=m.block_id
            WHERE m.device_id=? AND m.name=? AND m.response_received_at>=?
              AND m.response_received_at<=? ORDER BY m.measurement_id DESC LIMIT 1201""",
            (device, "inverter_active_power_l1", start2, end)),
        "series_failures": _plan(read_only, """SELECT request_started_at,outcome FROM blocks
            WHERE device_id=? AND (name=? OR name='connection') AND request_started_at>=?
              AND request_started_at<=? ORDER BY request_started_at LIMIT 2001""",
            (device, "ac", start2, end)),
        "diagnostics_recent": _plan(read_only, """SELECT outcome,decode_outcome,
            storage_outcome,latency_ms FROM blocks WHERE device_id=?
            ORDER BY block_id DESC LIMIT 120""", (device,)),
        "calculated_blocks": _plan(read_only, """SELECT b.block_id FROM blocks b
            JOIN cycles c ON c.cycle_id=b.cycle_id
            WHERE b.device_id=? AND b.name=? AND b.response_received_at>=?
              AND b.response_received_at<=? AND b.catalogue_id=?
              AND b.catalogue_version=? AND b.outcome='success'
            ORDER BY b.block_id DESC LIMIT 1201""",
            (device, "ac", start2, end, "sofar_hyd_g3_v05", "0.5.0")),
        "calculated_blocks_catalogue_aware": _plan(read_only, """SELECT b.block_id
            FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
            WHERE b.device_id=? AND b.name=? AND b.response_received_at>=?
              AND b.response_received_at<=? AND b.outcome='success'
            ORDER BY b.block_id DESC LIMIT 1201""",
            (device, "ac", start2, end)),
        "operating_state_at_or_before": _plan(read_only, """SELECT m.measurement_id
            FROM measurements m JOIN cycles c ON c.cycle_id=m.cycle_id
            LEFT JOIN blocks b ON b.block_id=m.block_id
            WHERE m.device_id=? AND m.name='inverter_operating_state'
              AND m.response_received_at IS NOT NULL AND m.response_received_at<=?
            ORDER BY m.response_received_at DESC,m.measurement_id DESC LIMIT 1""",
            (device, end)),
        "storage_history_range": _plan(read_only, """SELECT device_id,MIN(started_at),
            MAX(started_at) FROM cycles GROUP BY device_id""", ()),
        "storage_history_device_range": _plan(read_only, """SELECT MIN(started_at),
            MAX(started_at) FROM cycles WHERE device_id=?""", (device,)),
        "retention_expired_count": _plan(read_only,
            "SELECT COUNT(*) FROM cycles WHERE started_at < ?", (start60,)),
        "retention_batch_select": _plan(read_only, """SELECT cycle_id FROM cycles
            WHERE device_id=? AND started_at < ? ORDER BY started_at LIMIT ?""",
            (device, start60, 500)),
        "latest_measurements_by_cycle": _plan(read_only, """SELECT m.measurement_id
            FROM measurements m WHERE m.device_id=? AND m.cycle_id=?
            ORDER BY m.measurement_id""", (device, "c00000001")),
        "auxiliary_blocks_snapshot": _plan(read_only, """SELECT * FROM auxiliary_blocks
            WHERE snapshot_id=? ORDER BY block_id""",
            (snapshot[0] if snapshot else "missing",)),
        "energy_definition": _plan(read_only, """SELECT b.name FROM measurements m
            JOIN blocks b ON b.block_id=m.block_id
            WHERE m.device_id=? AND m.name=? ORDER BY m.measurement_id DESC LIMIT 1""",
            (device, "inverter_active_power_l1")),
    }
    results["environment"]["peak_rss_kb_after"] = _rss_kb()
    read_only.close()
    output = Path(out_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps({
        "dataset": dataset,
        "queries": {key: value.get("median_ms", value.get("error"))
                    for key, value in results["queries"].items()},
    }, indent=2))


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "build":
        build(sys.argv[2], int(sys.argv[3]), sys.argv[4], int(sys.argv[5]))
    elif command == "bench":
        benchmark(sys.argv[2], int(sys.argv[3]), sys.argv[4],
                  int(sys.argv[5]), sys.argv[6])
    else:
        raise SystemExit("command must be build or bench")
