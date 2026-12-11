"""Command-line entry point."""
import argparse
import csv
import os
from pathlib import Path
import sys
import threading
from datetime import datetime, timezone

from . import __version__
from .acquisition import acquire_cycle, run_worker
from .catalogue import load_catalogue
from .decoder import decode_block
from .devices import get_device, load_settings
from .storage import Store
from .transport.solarman_v5 import SolarmanV5Transport


def _transport(device):
    if device.transport != "solarman_v5":
        raise ValueError(f"Unsupported transport: {device.transport}")
    if device.address == "SET_LOCALLY":
        raise ValueError(f"Set a reachable logger address for {device.id} in your local config.toml")
    return SolarmanV5Transport(device.address, device.logger_serial, device.port, device.slave_id)


def parser():
    root = argparse.ArgumentParser(prog="ari-sofar")
    root.add_argument("--version", action="version", version=__version__)
    root.add_argument("--config", default=os.environ.get("ARI_SOFAR_CONFIG", "config.toml"))
    commands = root.add_subparsers(dest="command", required=True)
    devices = commands.add_parser("devices").add_subparsers(dest="devices_command", required=True)
    devices.add_parser("list")
    test = devices.add_parser("test")
    test.add_argument("--device", required=True)
    registers = commands.add_parser("registers").add_subparsers(dest="registers_command", required=True)
    registers.add_parser("list")
    acquire = commands.add_parser("acquire")
    acquire.add_argument("--device")
    acquire.add_argument("--all", action="store_true")
    acquire.add_argument("--once", action="store_true")
    acquire.add_argument("--cycles", type=int)
    acquire.add_argument("--raw", action="store_true")
    commands.add_parser("status")
    export = commands.add_parser("export")
    export.add_argument("--device", required=True)
    export.add_argument("--output")
    return root


def _print_cycle(cycle_id, blocks, overrun, raw=False):
    print(f"cycle {cycle_id}" + (" [overrun]" if overrun else ""))
    for block in blocks:
        if block.outcome != "success":
            print(f"  {block.name}: COMMUNICATION ERROR: {block.error}")
            continue
        decoded = decode_block(_PRINT_CATALOGUE, block.address, block.raw or ())
        if decoded:
            print(f"  {block.name} ({block.latency_ms:.1f} ms)")
            for value in decoded:
                print(f"    {value.measurement_id}: {_display_number(value.value)} {value.unit} "
                      f"[{value.semantic_status}]")
        if raw:
            print(f"    raw @0x{block.address:04X}: {list(block.raw or ())}")


_PRINT_CATALOGUE = None


def _display_number(value):
    """Render scaled register values without exposing binary-float representation noise."""
    return format(value, ".12g")


def main(argv=None):
    global _PRINT_CATALOGUE
    args = parser().parse_args(argv)
    try:
        settings = load_settings(args.config)
        catalogue_path = Path(args.config).parent / settings.catalogue_path
        if not catalogue_path.exists():
            catalogue_path = Path(settings.catalogue_path)
        catalogue = load_catalogue(catalogue_path)
        _PRINT_CATALOGUE = catalogue
        if args.command == "devices":
            if args.devices_command == "list":
                for d in settings.devices:
                    print(f"{d.id}\t{d.name}\t{'enabled' if d.enabled else 'disabled'}\t{d.address}")
                return 0
            device = get_device(settings, args.device)
            transport = _transport(device)
            try:
                values = transport.read_holding_registers(0x0404, 1)
                print(f"{device.id}: function 03 read 0x0404 returned {values}; "
                      "operating-state semantics are not validated by connectivity alone")
            finally:
                transport.disconnect()
            return 0
        if args.command == "registers":
            for d in catalogue.definitions:
                print(f"0x{d.address:04X}\t{d.id}\t{d.data_type} x{d.count}\t"
                      f"{d.scale} {d.unit}\t{d.semantic_status}\t{d.sign_status}")
            print(f"{len(catalogue.definitions)} definitions; catalogue {catalogue.id} {catalogue.version}")
            return 0
        store = Store(settings.database)
        if args.command == "status":
            for row in store.status():
                print(f"{row[0]}: {row[1]} cycles; last started {row[2]}")
            if not store.status():
                print("No acquisition cycles stored.")
            store.close()
            return 0
        if args.command == "export":
            output = open(args.output, "w", newline="", encoding="utf-8") if args.output else sys.stdout
            try:
                store.export_csv(args.device, output)
            finally:
                if args.output:
                    output.close()
                store.close()
            return 0
        if args.command == "acquire":
            if args.cycles is not None and args.cycles <= 0:
                raise ValueError("--cycles must be positive")
            if args.device and args.all:
                raise ValueError("Choose --device or --all, not both")
            if args.once and args.cycles is not None:
                raise ValueError("Choose --once or --cycles, not both")
            selected = ([get_device(settings, args.device)] if args.device else
                        [d for d in settings.devices if d.enabled] if args.all or not args.device else [])
            if not selected:
                raise ValueError("Select --device or --all; --all uses enabled devices only")
            for device in selected:
                if not device.address or device.address == "SET_LOCALLY":
                    raise ValueError(
                        f"Set a reachable logger address for {device.id} in {args.config} "
                        "(the example configuration uses SET_LOCALLY)."
                    )
            count = 1 if args.once else args.cycles
            if len(selected) == 1:
                device = selected[0]
                transport = None
                try:
                    done = 0
                    import time
                    deadline = time.monotonic()
                    reconnect_backoff = 1.0
                    while count is None or done < count:
                        if transport is None:
                            try:
                                transport = _transport(device)
                            except Exception as exc:
                                print(f"{device.id}: connection unavailable: {exc}", file=sys.stderr)
                                wait = min(reconnect_backoff, 60.0)
                                reconnect_backoff = min(reconnect_backoff * 2, 60.0)
                                time.sleep(wait)
                                continue
                        cycle_id, blocks, overrun = acquire_cycle(device, transport, catalogue, store)
                        _print_cycle(cycle_id, blocks, overrun, args.raw)
                        done += 1
                        if any(block.outcome == "success" for block in blocks):
                            reconnect_backoff = 1.0
                        else:
                            transport.disconnect()
                            transport = None
                            reconnect_backoff = min(reconnect_backoff * 2, 60.0)
                        if count is None or done < count:
                            deadline += device.poll_interval
                            delay = deadline - time.monotonic()
                            if delay > 0:
                                time.sleep(delay)
                            else:
                                deadline = time.monotonic()
                            if transport is None:
                                time.sleep(min(reconnect_backoff, 60.0))
                finally:
                    if transport is not None:
                        transport.disconnect()
            else:
                threads = []
                stop = threading.Event()
                for device in selected:
                    worker_store = Store(settings.database)
                    def work(d=device, s=worker_store):
                        try:
                            run_worker(d, _transport, catalogue, s, count, stop)
                        finally:
                            s.close()
                    thread = threading.Thread(target=work, daemon=True)
                    threads.append(thread)
                    thread.start()
                try:
                    for thread in threads:
                        thread.join()
                except KeyboardInterrupt:
                    stop.set()
                    for thread in threads:
                        thread.join()
                    print("Graceful shutdown requested.", file=sys.stderr)
            store.close()
            return 0
    except KeyboardInterrupt:
        print("Acquisition stopped.", file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"ari-sofar: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
