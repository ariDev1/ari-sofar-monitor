#!/usr/bin/env python3
"""Explicit, read-only, bounded acceptance; never run concurrently on two hosts."""
import argparse
import asyncio
import json
import sqlite3

from aiohttp import web

from ari_sofar.cli import _load_device_catalogue
from ari_sofar.devices import load_settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME


async def run(config, cycles, port):
    settings = load_settings(config)
    if settings.invalid_devices:
        raise RuntimeError(f"Invalid device entries: {settings.invalid_devices}")
    selected = [d for d in settings.devices if d.enabled and d.address != "SET_LOCALLY"]
    if len(selected) != 2:
        raise RuntimeError("Acceptance requires two independently enabled configured devices")
    catalogues = {d.id: _load_device_catalogue(settings, d, config) for d in selected}
    store = Store(settings.database)
    before = store.db.execute("SELECT coalesce(max(rowid),0) FROM cycles").fetchone()[0]
    store.close()
    app = create_app(settings, catalogues, settings.database, cycles=cycles)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    try:
        await site.start()
        print(f"READ-ONLY HARDWARE ACCEPTANCE listening http://127.0.0.1:{port}/",
              flush=True)
        await asyncio.gather(*app[RUNTIME].workers.values())
        with sqlite3.connect(settings.database) as db:
            for d in selected:
                ids = [row[0] for row in db.execute(
                    "SELECT cycle_id FROM cycles WHERE rowid>? AND device_id=?",
                    (before, d.id))]
                if len(ids) != cycles:
                    raise RuntimeError(f"{d.id}: expected {cycles} persisted cycles, found {len(ids)}")
                query = ",".join("?" * len(ids))
                cycle = db.execute(f"""SELECT count(*),sum(communication_outcome='success'),
                    sum(overrun) FROM cycles WHERE cycle_id IN ({query})""", ids).fetchone()
                blocks = db.execute(f"""SELECT outcome,raw_words_json,latency_ms,decode_outcome,
                    storage_outcome,request_started_at,response_received_at
                    FROM blocks WHERE cycle_id IN ({query})""", ids).fetchall()
                measurements = db.execute(f"""SELECT m.value,m.raw_address,m.raw_words_json,
                    b.start_address,b.raw_words_json,m.response_received_at FROM measurements m
                    JOIN blocks b USING(block_id) WHERE m.cycle_id IN ({query})""", ids).fetchall()
                bad_words = sum(json.loads(m[2]) != json.loads(m[4])[
                    m[1]-m[3]:m[1]-m[3]+len(json.loads(m[2]))] for m in measurements)
                report = {"device_id": d.id, "cycles": cycle[0], "successful_cycles": cycle[1],
                    "overruns": cycle[2], "blocks": len(blocks),
                    "successful_requests": sum(b[0] == "success" for b in blocks),
                    "failed_requests": sum(b[0] != "success" for b in blocks),
                    "raw_words": sum(len(json.loads(b[1])) for b in blocks if b[1] is not None),
                    "measurements": len(measurements),
                    "negative_values": sum(m[0] < 0 for m in measurements),
                    "provenance_mismatches": bad_words,
                    "missing_timestamps": sum(not b[5] or (b[0] == "success" and not b[6])
                                              for b in blocks),
                    "latency_min_ms": min((b[2] for b in blocks if b[2] is not None), default=None),
                    "latency_max_ms": max((b[2] for b in blocks if b[2] is not None), default=None),
                    "decoder_errors": sum(b[3] == "error" for b in blocks),
                    "storage_errors": sum(b[4] not in ("success", "legacy_unknown") for b in blocks)}
                print(json.dumps(report), flush=True)
            print("sqlite_integrity", db.execute("PRAGMA integrity_check").fetchone()[0],
                  "foreign_key_violations", len(db.execute("PRAGMA foreign_key_check").fetchall()),
                  flush=True)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--cycles", type=int, default=60)
    parser.add_argument("--port", type=int, default=8788)
    args = parser.parse_args()
    if args.cycles <= 0:
        parser.error("--cycles must be positive")
    asyncio.run(run(args.config, args.cycles, args.port))
