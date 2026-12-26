#!/usr/bin/env python3
"""Offline synthetic Phase 8.2D storage write-amplification benchmark.

Compares steady-state synthetic SQLite write bytes under the legacy
``wal_autocheckpoint=1000`` policy against the Phase 8.2D Store policy
(``wal_autocheckpoint=4096``, ``journal_size_limit=64 MiB``,
``synchronous=FULL``).  Each policy runs in an isolated subprocess with an
isolated temporary database so ``/proc/self/io`` ``wchar`` covers only that
workload.  No production database, config, service, device or network is used.

Generated JSON is diagnostic only and must not be committed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def _wchar_bytes() -> int | None:
    try:
        for line in Path("/proc/self/io").read_text(encoding="utf-8").splitlines():
            if line.startswith("wchar:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _worker(policy: str, *, iterations: int, rows: int, rows_per_txn: int) -> dict:
    from ari_sofar.storage import Store

    directory = Path(tempfile.mkdtemp(prefix="ari-sofar-phase8-2d-"))
    try:
        database = directory / "bench.sqlite"
        store = Store(database)
        try:
            if policy == "baseline":
                store.db.execute("PRAGMA wal_autocheckpoint=1000")
            store.db.execute(
                "CREATE TABLE bench_payload("
                "id INTEGER PRIMARY KEY, body TEXT NOT NULL, n INTEGER NOT NULL)")
            body = "x" * 3000
            store.db.executemany(
                "INSERT INTO bench_payload(id, body, n) VALUES(?,?,0)",
                [(index + 1, body) for index in range(rows)])
            store.db.commit()
            store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            configured = {
                "journal_mode": str(store.db.execute(
                    "PRAGMA journal_mode").fetchone()[0]).lower(),
                "synchronous": int(store.db.execute(
                    "PRAGMA synchronous").fetchone()[0]),
                "wal_autocheckpoint": int(store.db.execute(
                    "PRAGMA wal_autocheckpoint").fetchone()[0]),
                "journal_size_limit": int(store.db.execute(
                    "PRAGMA journal_size_limit").fetchone()[0]),
                "auto_vacuum": int(store.db.execute(
                    "PRAGMA auto_vacuum").fetchone()[0]),
            }
            before = _wchar_bytes()
            updated = "y" * 3000
            for index in range(iterations):
                base = (index * rows_per_txn) % rows
                ids = [((base + offset) % rows) + 1
                       for offset in range(rows_per_txn)]
                store.db.executemany(
                    "UPDATE bench_payload SET body=?, n=n+1 WHERE id=?",
                    [(updated, item) for item in ids])
                store.db.commit()
            after = _wchar_bytes()
            wal_path = Path(str(database) + "-wal")
            main_bytes = database.stat().st_size
            wal_bytes = wal_path.stat().st_size if wal_path.is_file() else 0
        finally:
            store.close()
        write_bytes = (after - before
                       if before is not None and after is not None else None)
        return {
            "policy": policy,
            "configured_pragmas": configured,
            "write_bytes": write_bytes,
            "write_bytes_method": (
                "proc_self_io_wchar" if write_bytes is not None else "unavailable"),
            "iterations": iterations,
            "rows": rows,
            "rows_per_transaction": rows_per_txn,
            "main_bytes_before_close": main_bytes,
            "wal_bytes_before_close": wal_bytes,
        }
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _run_policy(policy: str, *, iterations: int, rows: int,
                rows_per_txn: int) -> dict:
    command = [
        sys.executable, str(Path(__file__).resolve()),
        "--worker", policy, "--json",
        "--iterations", str(iterations),
        "--rows", str(rows),
        "--rows-per-transaction", str(rows_per_txn),
    ]
    result = subprocess.run(
        command, check=True, capture_output=True, text=True, timeout=120)
    return json.loads(result.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Synthetic Phase 8.2D storage write-amplification benchmark")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--worker", choices=("baseline", "new"))
    parser.add_argument("--iterations", type=int, default=2500)
    parser.add_argument("--rows", type=int, default=2000)
    parser.add_argument("--rows-per-transaction", type=int, default=4)
    args = parser.parse_args(argv)
    if args.worker:
        print(json.dumps(_worker(
            args.worker, iterations=args.iterations, rows=args.rows,
            rows_per_txn=args.rows_per_transaction), sort_keys=True))
        return 0
    baseline = _run_policy(
        "baseline", iterations=args.iterations, rows=args.rows,
        rows_per_txn=args.rows_per_transaction)
    new = _run_policy(
        "new", iterations=args.iterations, rows=args.rows,
        rows_per_txn=args.rows_per_transaction)
    baseline_bytes = baseline.get("write_bytes")
    new_bytes = new.get("write_bytes")
    reduction_bytes = None
    reduction_fraction = None
    if baseline_bytes is not None and new_bytes is not None:
        reduction_bytes = baseline_bytes - new_bytes
        reduction_fraction = (reduction_bytes / baseline_bytes
                              if baseline_bytes else 0.0)
    payload = {
        "contract": "ari-sofar-phase8-2d-storage-benchmark/1",
        "synthetic_offline": True,
        "baseline": baseline,
        "new": new,
        "reduction_bytes": reduction_bytes,
        "reduction_fraction": (
            round(reduction_fraction, 6)
            if reduction_fraction is not None else None),
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
