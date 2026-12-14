"""One authoritative, serialized, read-only acquisition engine."""
from datetime import datetime, timezone
from dataclasses import replace
from contextlib import contextmanager
import hashlib
import fcntl
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid

from .acquisition_control import AcquisitionPaused
from .decoder import DECODER_VERSION, decode_block
from .measurements import BlockResult
from .scheduling import DcBusScheduler, StateScheduler

# One documented FC03 request now starts at the grid-output capability mask
# (0x0480-0x0483) and continues through total power factor (0x04BD). This keeps
# the request count and 1 s schedule unchanged while preserving the mask words.
BLOCKS = (("ac", 0x0480, 62), ("pv", 0x0584, 6), ("battery", 0x0604, 6))
STATE_BLOCK = ("state", 0x0404, 1)
_channel_locks_guard = threading.Lock()
_channel_locks: dict[tuple, threading.Lock] = {}
LOCK_TIMEOUT = 5.0


class ChannelLockError(RuntimeError):
    """Local channel-lock failure; never report it as device communication."""



def acquisition_plan(catalogue):
    """The reviewed request plan for a catalogue identity; no dynamic scan."""
    return BLOCKS + (STATE_BLOCK,) if catalogue.id == "sofar_hyd_g3_v03" else BLOCKS


def next_electrical_deadline(deadline, poll_interval):
    """Earliest worker target for the next start.

    The worker rebases to completion+poll after an overrun/backoff, which can
    only move the actual next start later. Optional scheduling therefore uses
    this earlier target and never overestimates the remaining margin.
    """
    return deadline + poll_interval


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _channel_lock(device):
    key = (device.address, device.port, device.logger_serial)
    with _channel_locks_guard:
        return _channel_locks.setdefault(key, threading.Lock())


@contextmanager
def _serialized_channel(device, *, timeout=None):
    if timeout is None:
        timeout = LOCK_TIMEOUT
    key = (device.address, device.port, device.logger_serial)
    thread_lock = _channel_lock(device)
    lock_dir = Path(tempfile.gettempdir()) / "ari-sofar-monitor-channel-locks"
    lock_path = lock_dir / (hashlib.sha256(repr(key).encode()).hexdigest() + ".lock")
    try:
        lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise ChannelLockError(f"Unable to create local channel lock: {exc}") from exc
    deadline = time.monotonic() + timeout
    acquired = thread_lock.acquire(timeout=max(0, deadline - time.monotonic()))
    if not acquired:
        os.close(fd)
        raise ChannelLockError("Timed out waiting for local thread channel lock")
    locked = False
    try:
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ChannelLockError("Timed out waiting for local process channel lock")
                    time.sleep(min(0.02, max(0, deadline - time.monotonic())))
                except OSError as exc:
                    raise ChannelLockError(f"Unable to acquire local channel lock: {exc}") from exc
            yield
        finally:
            if locked:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        thread_lock.release()
        os.close(fd)


def diagnostic_read(device, transport, address=0x0404, count=1):
    """The same channel ownership as acquisition; function 03 only."""
    with _serialized_channel(device):
        return transport.read_holding_registers(address, count)


def diagnostic_session(device, transport_factory, address=0x0404, count=1):
    """Keep connection setup, read and teardown under one channel lease."""
    with _serialized_channel(device):
        transport = transport_factory(device)
        try:
            return transport.read_holding_registers(address, count)
        finally:
            transport.disconnect()


def _disconnect(device, transport):
    with _serialized_channel(device):
        transport.disconnect()


def acquire_cycle(device, transport, catalogue, store, *, state_scheduler=None,
                  optional_schedulers=None, next_deadline=None,
                  metadata_reserve=0.0, control=None):
    compatible, compatibility_status = catalogue.compatibility(device.model, device.firmware)
    if not compatible:
        raise ValueError(f"{device.id}: {compatibility_status}")
    cycle_id = str(uuid.uuid4())
    started = datetime.now(timezone.utc)
    started_mono = time.monotonic()
    store.begin_cycle(cycle_id, device.id, _iso(started), catalogue.id,
                      catalogue.version, DECODER_VERSION, compatibility_status)
    results = []

    def perform(name, address, count):
        try:
            with _serialized_channel(device):
                request_at = datetime.now(timezone.utc)
                monotonic_start = time.monotonic()
                try:
                    raw = tuple(transport.read_holding_registers(address, count))
                except AcquisitionPaused:
                    return None
                except Exception as exc:
                    communication = BlockResult(
                        name, address, count, request_at, datetime.now(timezone.utc),
                        (time.monotonic() - monotonic_start) * 1000, None,
                        "communication_error", f"{type(exc).__name__}: {exc}")
                else:
                    response_at = datetime.now(timezone.utc)
                    latency = (time.monotonic() - monotonic_start) * 1000
                    if len(raw) != count:
                        communication = BlockResult(
                            name, address, count, request_at, response_at, latency,
                            raw, "communication_error",
                            f"Expected {count} words, received {len(raw)}")
                    else:
                        communication = BlockResult(
                            name, address, count, request_at, response_at,
                            latency, raw, "success")

        except AcquisitionPaused:
            return None
        except ChannelLockError as exc:
            # A local contention is not a request or a response.
            store.finish_cycle(cycle_id, _iso(datetime.now(timezone.utc)), False,
                               "coordination_error")
            raise
        # Persist the response before invoking any decoder. A local storage
        # failure raises as a storage error and is never converted into a
        # communication error.
        block_id = store.add_block(cycle_id, device.id, communication, catalogue.id,
                                   catalogue.version, DECODER_VERSION)
        if communication.outcome != "success":
            store.set_decode_outcome(block_id, "not_run")
            result = communication
        else:
            try:
                decoded = decode_block(catalogue, address, communication.raw or ())
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                store.set_decode_outcome(block_id, "error", error)
                result = replace(communication, decoding_outcome="error",
                                 decoding_error=error, storage_outcome="success")
            else:
                store.set_decode_outcome(block_id, "success")
                try:
                    signs = {d.id: d.sign_status for d in catalogue.definitions}
                    store.add_measurements(cycle_id, device.id, catalogue.id,
                                           catalogue.version, block_id,
                                           communication, decoded, signs)
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    store.set_storage_outcome(block_id, "decoded_insert_error", error)
                    result = replace(communication, decoding_outcome="success",
                                     storage_outcome="error", storage_error=error)
                else:
                    result = replace(communication, decoding_outcome="success",
                                     storage_outcome="success")
        results.append(result)
        return result

    if optional_schedulers is None and state_scheduler is not None:
        optional_schedulers = [state_scheduler]
    if optional_schedulers is None:
        for name, address, count in acquisition_plan(catalogue):
            if control is not None and not control.requested:
                break
            if perform(name, address, count) is None:
                break
    else:
        # Essential electrical sequence is always attempted first.
        for name, address, count in BLOCKS:
            if control is not None and not control.requested:
                break
            if perform(name, address, count) is None:
                break
        for scheduler in optional_schedulers:
            if control is not None and not control.requested:
                break
            if not scheduler.enabled:
                continue
            if scheduler.requires_mask and scheduler.mask_words is None:
                mask_result = perform("internal_mask", 0x06C0, 4)
                if mask_result is None:
                    break
                if (mask_result.outcome == "success"
                        and mask_result.raw is not None
                        and len(mask_result.raw) == 4):
                    scheduler.set_mask(
                        mask_result.raw, mask_result.response_received_at)
                else:
                    scheduler.set_capability_unknown()
            now = scheduler.clock()
            decision = scheduler.decide(
                now, next_deadline, metadata_reserve=metadata_reserve)
            if not decision["request"]:
                continue
            scheduler.record_attempt(now)
            result = perform(scheduler.measurement.name,
                             scheduler.measurement.address,
                             scheduler.measurement.count)
            if result is None:
                break
            if result.outcome != "success":
                status = "communication_failed"
            elif result.decoding_outcome == "error":
                status = "decode_failed"
            elif result.storage_outcome == "error":
                status = "storage_failed"
            else:
                status = "acquired"
            scheduler.record_result(status, result.latency_ms)

    completed = datetime.now(timezone.utc)
    elapsed = time.monotonic() - started_mono
    overrun = elapsed > device.poll_interval
    if control is not None and not control.requested:
        communication_outcome = "paused"
    else:
        communication_outcome = ("success" if all(b.outcome == "success" for b in results)
                                 else "partial_failure")
    store.finish_cycle(cycle_id, _iso(completed), overrun, communication_outcome)
    return cycle_id, tuple(results), overrun


def run_worker(device, transport_factory, catalogue, store, cycles=None, stop_event=None,
               report=None, metadata_job=None, state_scheduler=None,
               diagnostics_job=None, control=None):
    """Run bounded attempts or continuous acquisition with capped reconnect backoff."""
    if cycles is not None and cycles <= 0:
        raise ValueError("cycles must be positive or None")
    scheduler = state_scheduler or StateScheduler(device, catalogue)
    optional_schedulers = [scheduler]
    if device.dc_bus_policy != "disabled":
        optional_schedulers.append(DcBusScheduler(device, catalogue))
    attempts = 0
    deadline = time.monotonic()
    backoff = 1.0
    transport = None
    def notify(cycle, blocks, overrun, **errors):
        if report:
            try:
                report(cycle, blocks, overrun, **errors)
            except Exception:
                # Reporting is not an acquisition attempt or a physical failure.
                pass
    def release():
        nonlocal transport
        if transport is not None:
            try:
                _disconnect(device, transport)
            except Exception as exc:
                notify(None, (), False, **({"coordination_error" if isinstance(exc, ChannelLockError)
                                           else "disconnect_error": exc}))
            finally:
                transport = None
    try:
        while cycles is None or attempts < cycles:
            if stop_event and stop_event.is_set():
                break
            if control is not None and not control.requested:
                release()
                if metadata_job:
                    metadata_job.reconnect(store)
                if diagnostics_job:
                    diagnostics_job.reconnect(store)
                control.mark_paused()
                if not control.wait_until_active(stop_event):
                    break
                control.mark_resuming()
                continue
            try:
                if transport is None:
                    with _serialized_channel(device):
                        transport = transport_factory(device)
                    if control is not None and not control.requested:
                        release()
                        continue
                    for optional in optional_schedulers:
                        optional.invalidate_capability()
                    if metadata_job:
                        metadata_job.reconnect(store)
                    if diagnostics_job:
                        diagnostics_job.reconnect(store)
                cycle_started = time.monotonic()
                metadata_reserve = (metadata_job.reserve_seconds()
                                    if metadata_job else 0.0)
                next_deadline = next_electrical_deadline(
                    deadline, device.poll_interval)
                cycle_id, blocks, overrun = acquire_cycle(
                    device, transport, catalogue, store,
                    optional_schedulers=optional_schedulers,
                    next_deadline=next_deadline,
                    metadata_reserve=metadata_reserve,
                    control=control)
                attempts += 1
                notify(cycle_id, blocks, overrun)
                electrical_ok = all(block.outcome == "success" for block in blocks)
                if control is not None and not control.requested:
                    pass
                elif any(block.outcome == "success" for block in blocks):
                    control.mark_online() if control is not None else None
                else:
                    error = next((block.error for block in blocks if block.error),
                                 "communication unsuccessful")
                    control.mark_offline(error) if control is not None else None
                ancillary_ok = electrical_ok
                active = control is None or control.requested
                if metadata_job and electrical_ok and active:
                    try:
                        metadata_job.step(device, transport, store,
                                          cycle_elapsed=time.monotonic() - cycle_started)
                    except AcquisitionPaused:
                        pass
                    except Exception as exc:
                        # Metadata/storage failures are not electrical communication failures.
                        ancillary_ok = False
                        notify(None, (), False, metadata_error=type(exc).__name__)
                if diagnostics_job and ancillary_ok and active:
                    try:
                        diagnostics_job.step(
                            device, transport, store,
                            cycle_elapsed=time.monotonic() - cycle_started,
                            next_deadline=next_deadline,
                            metadata_reserve=metadata_reserve)
                    except AcquisitionPaused:
                        pass
                    except Exception as exc:
                        # Diagnostics are optional; never turn their failure into an
                        # electrical or metadata communication outcome.
                        notify(None, (), False, diagnostics_error=type(exc).__name__)
                if any(block.outcome == "success" for block in blocks):
                    backoff = 1.0
                else:
                    release()
                    wait = min(backoff, 60.0)
                    backoff = min(backoff * 2, 60.0)
                deadline = next_deadline
                delay = deadline - time.monotonic()
                if not any(block.outcome == "success" for block in blocks):
                    delay = max(delay, wait)
                if delay > 0 and (cycles is None or attempts < cycles):
                    if control is not None:
                        control.wait(delay, stop_event)
                    elif stop_event:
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
                if isinstance(exc, AcquisitionPaused) or (
                        control is not None and not control.requested):
                    if transport is not None:
                        release()
                    continue
                if isinstance(exc, ChannelLockError):
                    notify(None, (), False, coordination_error=exc)
                elif transport is None:
                    if control is not None:
                        control.mark_offline(exc)
                    now = datetime.now(timezone.utc).isoformat()
                    failure_outcome = ("connection_error" if isinstance(exc, OSError)
                                       else "configuration_error")
                    try:
                        store.record_connection_failure(
                            str(uuid.uuid4()), device.id, now, catalogue.id, catalogue.version,
                            DECODER_VERSION, f"{type(exc).__name__}: {exc}",
                            catalogue.compatibility(device.model, device.firmware)[1],
                            failure_outcome)
                        notify(None, (), False, **{failure_outcome: exc})
                    except Exception as storage_exc:
                        notify(None, (), False, storage_error=storage_exc)
                        if not report:
                            raise
                else:
                    notify(None, (), False, storage_error=exc)
                attempts += 1
                if transport is not None:
                    release()
                if cycles is not None and attempts >= cycles:
                    break
                wait = min(backoff, 60.0)
                backoff = min(backoff * 2, 60.0)
                if control is not None:
                    control.wait(wait, stop_event)
                elif stop_event:
                    stop_event.wait(wait)
                else:
                    time.sleep(wait)
    finally:
        if metadata_job:
            metadata_job.close(store)
        if diagnostics_job:
            diagnostics_job.close(store)
        if transport is not None:
            release()
    return attempts
