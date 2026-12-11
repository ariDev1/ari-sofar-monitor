"""Serialized block acquisition with independent device worker loops."""
from datetime import datetime, timezone
import time
import uuid
from .decoder import DECODER_VERSION, decode_block
from .measurements import BlockResult

BLOCKS = (("ac", 0x0484, 42), ("pv", 0x0584, 6), ("battery", 0x0604, 6))


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def acquire_cycle(device, transport, catalogue, store):
    cycle_id = str(uuid.uuid4())
    started = datetime.now(timezone.utc)
    store.begin_cycle(cycle_id, device.id, _iso(started), catalogue.id,
                      catalogue.version, DECODER_VERSION)
    results = []
    # One physical channel is used serially. Partial failures are persisted; no retry
    # happens inside the cycle and the other blocks are still attempted.
    for name, address, count in BLOCKS:
        request_at = datetime.now(timezone.utc)
        monotonic_start = time.monotonic()
        try:
            raw = tuple(transport.read_holding_registers(address, count))
            if len(raw) != count:
                raise IOError(f"Expected {count} words, received {len(raw)}")
            response_at = datetime.now(timezone.utc)
            block = BlockResult(name, address, count, request_at, response_at,
                                (time.monotonic() - monotonic_start) * 1000,
                                raw, "success")
        except Exception as exc:
            block = BlockResult(name, address, count, request_at, datetime.now(timezone.utc),
                                (time.monotonic() - monotonic_start) * 1000,
                                None, "error", f"{type(exc).__name__}: {exc}")
        if block.outcome == "success":
            try:
                store.add_measurements(cycle_id, device.id, catalogue.version,
                                       decode_block(catalogue, address, raw))
            except Exception as exc:
                # The Modbus response remains valid evidence even if local decoding fails.
                block = BlockResult(name, address, count, request_at, response_at,
                                    (time.monotonic() - monotonic_start) * 1000,
                                    raw, "success", f"decoder error: {type(exc).__name__}: {exc}")
        store.add_block(cycle_id, device.id, block)
        results.append(block)
    completed = datetime.now(timezone.utc)
    elapsed = (completed - started).total_seconds()
    store.finish_cycle(cycle_id, _iso(completed), elapsed > device.poll_interval)
    return cycle_id, tuple(results), elapsed > device.poll_interval


def run_worker(device, transport_factory, catalogue, store, cycles=None, stop_event=None):
    """Device-isolated monotonic polling loop with bounded exponential reconnect backoff."""
    completed = 0
    deadline = time.monotonic()
    backoff = 1.0
    transport = None
    try:
        while cycles is None or completed < cycles:
            if stop_event and stop_event.is_set():
                break
            try:
                if transport is None:
                    transport = transport_factory(device)
                _, blocks, _ = acquire_cycle(device, transport, catalogue, store)
                completed += 1
                if any(block.outcome == "success" for block in blocks):
                    backoff = 1.0
                else:
                    transport.disconnect()
                    transport = None
                deadline += device.poll_interval
                delay = deadline - time.monotonic()
                if delay > 0 and not (cycles is not None and completed >= cycles):
                    if stop_event:
                        stop_event.wait(delay)
                    else:
                        time.sleep(delay)
                elif delay <= 0:
                    # Preserve the measured overrun; rebase to prevent a busy catch-up loop.
                    deadline = time.monotonic()
            except Exception:
                if transport is not None:
                    try:
                        transport.disconnect()
                    except Exception:
                        pass
                    transport = None
                if cycles is not None and completed >= cycles:
                    break
                wait = min(backoff, 60.0)
                backoff = min(backoff * 2, 60.0)
                if stop_event:
                    stop_event.wait(wait)
                else:
                    time.sleep(wait)
    finally:
        if transport is not None:
            transport.disconnect()
    return completed
