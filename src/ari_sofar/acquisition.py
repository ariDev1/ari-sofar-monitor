"""One authoritative, serialized, read-only acquisition engine."""
from datetime import datetime, timezone
from dataclasses import replace
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid

from .decoder import DECODER_VERSION, decode_block
from .measurements import BlockResult

BLOCKS = (("ac", 0x0484, 42), ("pv", 0x0584, 6), ("battery", 0x0604, 6))
_channel_locks_guard = threading.Lock()
_channel_locks: dict[tuple, threading.Lock] = {}


class ChannelLockError(RuntimeError):
    """Local channel-lock failure; never report it as device communication."""



def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _channel_lock(device):
    key = (device.address, device.port, device.logger_serial)
    with _channel_locks_guard:
        return _channel_locks.setdefault(key, threading.Lock())


@contextmanager
def _serialized_channel(device):
    key = (device.address, device.port, device.logger_serial)
    thread_lock = _channel_lock(device)
    lock_dir = Path(tempfile.gettempdir()) / "ari-sofar-monitor-channel-locks"
    lock_path = lock_dir / (hashlib.sha256(repr(key).encode()).hexdigest() + ".lock")
    try:
        lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise ChannelLockError(f"Unable to create local channel lock: {exc}") from exc
    with thread_lock:
        try:
            try:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
            except ImportError:
                # The in-process lock still protects threaded workers on platforms
                # without POSIX flock; cross-process serialization requires POSIX.
                pass
            except OSError as exc:
                raise ChannelLockError(f"Unable to acquire local channel lock: {exc}") from exc
            yield
        finally:
            try:
                if "fcntl" in locals():
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def acquire_cycle(device, transport, catalogue, store):
    compatible, compatibility_status = catalogue.compatibility(device.model, device.firmware)
    if not compatible:
        raise ValueError(f"{device.id}: {compatibility_status}")
    cycle_id = str(uuid.uuid4())
    started = datetime.now(timezone.utc)
    started_mono = time.monotonic()
    store.begin_cycle(cycle_id, device.id, _iso(started), catalogue.id,
                      catalogue.version, DECODER_VERSION, compatibility_status)
    results = []
    for name, address, count in BLOCKS:
        with _serialized_channel(device):
            request_at = datetime.now(timezone.utc)
            monotonic_start = time.monotonic()
            try:
                raw = tuple(transport.read_holding_registers(address, count))
            except Exception as exc:
                communication = BlockResult(
                    name, address, count, request_at, datetime.now(timezone.utc),
                    (time.monotonic() - monotonic_start) * 1000, None, "communication_error",
                    f"{type(exc).__name__}: {exc}")
            else:
                response_at = datetime.now(timezone.utc)
                latency = (time.monotonic() - monotonic_start) * 1000
                if len(raw) != count:
                    communication = BlockResult(
                        name, address, count, request_at, response_at, latency, raw,
                        "communication_error", f"Expected {count} words, received {len(raw)}")
                else:
                    communication = BlockResult(name, address, count, request_at, response_at,
                                                latency, raw, "success")

        # Persist the response before invoking any decoder. A local storage failure
        # raises as a storage error and is never converted into a communication error.
        block_id = store.add_block(cycle_id, device.id, communication, catalogue.id,
                                   catalogue.version, DECODER_VERSION)
        if communication.outcome != "success":
            store.set_decode_outcome(block_id, "not_run")
            results.append(communication)
            continue

        try:
            decoded = decode_block(catalogue, address, communication.raw or ())
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            store.set_decode_outcome(block_id, "error", error)
            results.append(replace(communication, decoding_outcome="error",
                                   decoding_error=error, storage_outcome="success"))
            continue
        store.set_decode_outcome(block_id, "success")
        try:
            signs = {d.id: d.sign_status for d in catalogue.definitions}
            store.add_measurements(cycle_id, device.id, catalogue.id, catalogue.version,
                                   block_id, communication, decoded, signs)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            store.set_storage_outcome(block_id, "decoded_insert_error", error)
            results.append(replace(communication, decoding_outcome="success",
                                   storage_outcome="error", storage_error=error))
        else:
            results.append(replace(communication, decoding_outcome="success",
                                   storage_outcome="success"))
    completed = datetime.now(timezone.utc)
    elapsed = time.monotonic() - started_mono
    overrun = elapsed > device.poll_interval
    communication_outcome = ("success" if all(b.outcome == "success" for b in results)
                             else "partial_failure")
    store.finish_cycle(cycle_id, _iso(completed), overrun, communication_outcome)
    return cycle_id, tuple(results), overrun


def run_worker(device, transport_factory, catalogue, store, cycles=None, stop_event=None,
               report=None):
    """Run bounded attempts or continuous acquisition with capped reconnect backoff."""
    if cycles is not None and cycles <= 0:
        raise ValueError("cycles must be positive or None")
    attempts = 0
    deadline = time.monotonic()
    backoff = 1.0
    transport = None
    try:
        while cycles is None or attempts < cycles:
            if stop_event and stop_event.is_set():
                break
            try:
                if transport is None:
                    transport = transport_factory(device)
                cycle_id, blocks, overrun = acquire_cycle(device, transport, catalogue, store)
                attempts += 1
                if report:
                    report(cycle_id, blocks, overrun)
                if any(block.outcome == "success" for block in blocks):
                    backoff = 1.0
                else:
                    transport.disconnect()
                    transport = None
                    backoff = min(backoff * 2, 60.0)
                deadline += device.poll_interval
                delay = deadline - time.monotonic()
                if delay > 0 and (cycles is None or attempts < cycles):
                    if stop_event:
                        stop_event.wait(delay)
                    else:
                        time.sleep(delay)
                elif delay <= 0:
                    # Preserve overrun and wait a full interval after rebasing; never
                    # run an immediate catch-up cycle under sustained overload.
                    deadline = time.monotonic() + device.poll_interval
            except Exception as exc:
                # This includes connection establishment and local storage errors,
                # reported distinctly and recorded when connection establishment failed.
                if transport is None:
                    now = datetime.now(timezone.utc).isoformat()
                    failure_outcome = ("connection_error" if isinstance(exc, OSError)
                                       else "configuration_error")
                    try:
                        store.record_connection_failure(
                            str(uuid.uuid4()), device.id, now, catalogue.id, catalogue.version,
                            DECODER_VERSION, f"{type(exc).__name__}: {exc}",
                            catalogue.compatibility(device.model, device.firmware)[1],
                            failure_outcome)
                        if report:
                            report(None, (), False, **{failure_outcome: exc})
                    except Exception as storage_exc:
                        if report:
                            report(None, (), False, storage_error=storage_exc)
                        else:
                            raise
                elif report:
                    report(None, (), False, storage_error=exc)
                attempts += 1
                if transport is not None:
                    try:
                        transport.disconnect()
                    except Exception as disconnect_exc:
                        if report:
                            report(None, (), False, disconnect_error=disconnect_exc)
                    transport = None
                if cycles is not None and attempts >= cycles:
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
    return attempts
