"""Bounded, read-only acceptance for the v0.6.4 diagnostic plans.

Never started by a browser or by the operational service.  The operator must
confirm exclusive cross-workstation logger ownership before any connection.
The tool uses a separate database by default and refuses the configured
operational database.  Stage ``mask`` reads only the missing 0x0400 mask;
stage ``full`` uses the reviewed diagnostic block plans after mask gating.

This tool is prepared for a later authorized physical acceptance phase.  It is
not executed by the offline test suite.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

from ari_sofar.acquisition import BLOCKS, run_worker
from ari_sofar.cli import _load_device_catalogue, _transport
from ari_sofar.devices import load_settings
from ari_sofar.diagnostics import (DiagnosticsJob, PLANS, load_diagnostic_catalogue)
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership

ROOT = Path(__file__).resolve().parents[1]
MAX_CYCLES = 60
DEFAULT_DATABASE = Path("/tmp/opencode/ari-sofar-diagnostics-acceptance.sqlite")
DEFAULT_JSON = Path("/tmp/opencode/ari-sofar-diagnostics-acceptance.json")


class AllowlistTransport:
    """Refuse any request outside reviewed essential or diagnostic ranges."""

    def __init__(self, inner, ranges, recorder, on_violation=None):
        normalized = []
        for item in ranges:
            try:
                address, count = item
            except (TypeError, ValueError) as exc:
                # A malformed allowlist is a local programming error, never a
                # device communication outcome.
                raise ValueError(
                    f"reviewed ranges must be (address, count) pairs, got {item!r}") from exc
            normalized.append((int(address), int(count)))
        self.inner = inner
        self.ranges = tuple(normalized)
        self.recorder = recorder
        self.out_of_plan = []
        self.on_violation = on_violation

    def _allowed(self, address, count):
        end = address + count
        return any(start <= address and end <= start + length
                   for start, length in self.ranges)

    def read_holding_registers(self, address, count):
        if not self._allowed(address, count):
            self.out_of_plan.append((address, count))
            if self.on_violation is not None:
                self.on_violation(address, count)
            raise ValueError(
                f"request outside the reviewed diagnostic plan: 0x{address:04X}/{count}")
        started = time.monotonic()
        started_utc = datetime.now(timezone.utc)
        try:
            words = self.inner.read_holding_registers(address, count)
        except Exception as exc:
            self.recorder.append({
                "address": address, "count": count,
                "started_at": started_utc.isoformat(),
                "latency_ms": (time.monotonic() - started) * 1000,
                "outcome": "communication_error",
                "error": f"{type(exc).__name__}: {exc}"})
            raise
        self.recorder.append({
            "address": address, "count": count,
            "started_at": started_utc.isoformat(),
            "latency_ms": (time.monotonic() - started) * 1000,
            "outcome": "success", "words": len(words)})
        return words

    def disconnect(self):
        self.inner.disconnect()


def reviewed_ranges(stage):
    """Reviewed (address, count) intervals for the selected stage.

    ``BLOCKS`` names essential blocks as ``(name, address, count)`` triples; the
    allowlist compares intervals only, so the name is dropped here.
    """
    ranges = [(address, count) for _name, address, count in BLOCKS]
    if stage == "mask":
        ranges.append((0x0400, 4))
        return tuple(dict.fromkeys(ranges))
    for plan in PLANS:
        for block in plan.blocks:
            ranges.append((block.address, block.count))
            # The mask is requested before the block and is not part of the
            # block range when the block starts later in the same mask area.
            ranges.append((block.mask_address, 4))
    return tuple(dict.fromkeys(ranges))


def refused_database(path, operational):
    return Path(path).resolve() == Path(operational).resolve()


def device_evidence(store, device_id):
    """Per-device acceptance evidence read back from the acceptance database.

    ``Store`` connections return plain tuples; name the columns explicitly so
    the evidence summary can never silently mis-shape its own output.
    """
    previous = store.db.row_factory
    store.db.row_factory = sqlite3.Row
    try:
        snapshots = store.db.execute(
            "SELECT snapshot_id,kind,started_at,completed_at,discovery_status "
            "FROM auxiliary_snapshots WHERE device_id=? ORDER BY started_at",
            (device_id,)).fetchall()
        blocks = store.db.execute(
            "SELECT b.parameter_id,b.start_address,b.register_count,b.outcome,"
            "b.error,b.raw_words_json,b.decode_outcome,b.decode_error,"
            "b.latency_ms,b.request_started_at,b.response_received_at,"
            "v.value_json,v.unit,v.semantic_status"
            " FROM auxiliary_blocks b"
            " JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id"
            " LEFT JOIN auxiliary_values v ON v.block_id=b.block_id"
            " WHERE s.device_id=? ORDER BY b.block_id", (device_id,)).fetchall()
        cycles_row = store.db.execute(
            "SELECT COUNT(*),SUM(overrun) FROM cycles WHERE device_id=?",
            (device_id,)).fetchone()
    finally:
        store.db.row_factory = previous
    return {
        "cycles": cycles_row[0], "overruns": cycles_row[1] or 0,
        "diagnostic_snapshots": [dict(row) for row in snapshots],
        "diagnostic_blocks": [dict(row) for row in blocks],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Bounded FC03-only extended diagnostics acceptance")
    parser.add_argument("--config", required=True)
    parser.add_argument("--confirm-exclusive-ownership", action="store_true",
                        required=True)
    parser.add_argument("--stage", choices=("mask", "full"), default="mask")
    parser.add_argument("--cycles", type=int, default=None)
    parser.add_argument("--database", default=str(DEFAULT_DATABASE))
    parser.add_argument("--json", default=str(DEFAULT_JSON))
    parser.add_argument("--device", action="append")
    args = parser.parse_args(argv)
    if not args.confirm_exclusive_ownership:
        parser.error("Operator must confirm no other workstation owns either logger")
    settings = load_settings(args.config)
    if settings.invalid_devices:
        parser.error("Configuration contains invalid devices; resolve them before acceptance")
    if refused_database(args.database, settings.database):
        parser.error("Acceptance must use a separate database, not the operational database")
    devices = [device for device in settings.devices
               if device.enabled and device.address and device.address != "SET_LOCALLY"
               and (not args.device or device.id in args.device)]
    if not devices:
        parser.error("No eligible configured device")
    cycles = args.cycles if args.cycles is not None else (5 if args.stage == "mask" else 30)
    if not 1 <= cycles <= MAX_CYCLES:
        parser.error(f"cycles must be 1..{MAX_CYCLES}")
    electrical = {device.id: _load_device_catalogue(settings, device, args.config)
                  for device in devices}
    diagnostic_catalogue = load_diagnostic_catalogue(
        ROOT / "registers/sofar_g3_aux_122_candidate6.toml")
    ranges = reviewed_ranges(args.stage)
    # Fail before any socket is opened if the allowlist itself is malformed.
    AllowlistTransport(None, ranges, [])
    results = {}

    def run(device):
        from dataclasses import replace
        acceptance_device = replace(
            device, state_policy="disabled", dc_bus_policy="disabled",
            metadata_catalogue=None, diagnostics_policy="adaptive",
            diagnostics_catalogue="registers/sofar_g3_aux_122_candidate6.toml")
        recorder = []
        violations = []
        store = Store(args.database)
        plan_names = ("fault_status",) if args.stage == "mask" else None
        job = DiagnosticsJob(
            diagnostic_catalogue, plan_names=plan_names,
            mask_only=args.stage == "mask", allow_pcc_mode_exception=False)
        def factory(dev):
            return AllowlistTransport(
                _transport(dev), ranges, recorder,
                on_violation=lambda address, count: violations.append((address, count)))
        try:
            run_worker(acceptance_device, factory, electrical[device.id], store,
                       cycles=cycles, diagnostics_job=job)
            return {
                "device_id": device.id,
                # ``cycles`` in the evidence summary counts every stored cycle
                # for this device in the acceptance database (cumulative when a
                # device is re-run); the requested bound is recorded separately.
                "cycles_requested": cycles,
                **device_evidence(store, device.id),
                "requests": recorder,
                "request_count": len(recorder),
                "out_of_plan": [f"0x{address:04X}/{count}"
                                for address, count in violations],
            }
        finally:
            store.close()

    with ServiceOwnership(devices):
        # Complete one additive schema check before parallel workers open SQLite.
        Store(args.database).close()
        with ThreadPoolExecutor(max_workers=max(1, len(devices))) as pool:
            futures = {pool.submit(run, device): device for device in devices}
            for future in futures:
                device = futures[future]
                try:
                    results[device.id] = future.result()
                except Exception as exc:
                    results[device.id] = {"device_id": device.id,
                                          "error": f"{type(exc).__name__}: {exc}"}
    output = {
        "acceptance_version": "0.6.4-candidate1",
        "stage": args.stage,
        "cycles": cycles,
        "database": str(Path(args.database).resolve()),
        "ranges": [[f"0x{address:04X}", count] for address, count in ranges],
        "devices": results,
        "limitations": [
            "FC03 only; no write, selector, scan or configuration change.",
            "Physical response does not establish semantic validation.",
            "Do not run while another workstation owns either logger.",
            "Do not use the operational database.",
        ],
    }
    Path(args.json).write_text(json.dumps(output, indent=2, default=str) + "\n")
    print(json.dumps({device: {
        "error": result.get("error"),
        "cycles": result.get("cycles"),
        "requests": result.get("request_count"),
        "snapshots": len(result.get("diagnostic_snapshots", [])),
        "blocks": len(result.get("diagnostic_blocks", [])),
    } for device, result in results.items()}, indent=2))
    print(f"Wrote {args.json}", file=sys.stderr)
    return 0 if all("error" not in result for result in results.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
