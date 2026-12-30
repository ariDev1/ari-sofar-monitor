"""One authoritative, serialized, read-only acquisition engine."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import fcntl
import hashlib
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid

from .acquisition_control import AcquisitionPaused
from .auxiliary import mask_self_bits_set, mask_supports
from .control.freshness import DEFAULT_FRESHNESS_POLICY
from .decoder import DECODER_VERSION, decode_block
from .devices import (active_communication_interface,
                      configured_interfaces, device_has_active_interface)
from .identity import (IdentityVerificationError,
                       configured_inverter_serial_reference,
                       stored_inverter_serial, verify_inverter_identity)
from .measurements import BlockResult
from .scheduling import DcBusScheduler, StateScheduler
from .transport.channel import device_channel_key
from .transport.errors import (classify_transport_exception,
                               startup_failure_outcome, transport_error_detail)

_LOGGER = logging.getLogger("ari_sofar.acquisition")

# One documented FC03 request now starts at the grid-output capability mask
# (0x0480-0x0483) and continues through total power factor (0x04BD). This keeps
# the request count and 1 s schedule unchanged while preserving the mask words.
BLOCKS = (("ac", 0x0480, 62), ("pv", 0x0584, 6), ("battery", 0x0604, 6))
STATE_BLOCK = ("state", 0x0404, 1)
# Reviewed signed AC LOAD/EPS active-power extension (catalogue v06 only).
# The capability mask is requested first; each load address is requested only
# when the valid mask declares that exact address supported. Missing mask or
# clear self-bits means capability unknown, never "nothing supported".
LOAD_MASK_BLOCK = ("load_mask", 0x0500, 4)
LOAD_REGISTERS = (
    ("load_active_power_total", 0x0504, "load_total"),
    ("load_active_power_l1", 0x050C, "load_l1"),
    ("load_active_power_l2", 0x0514, "load_l2"),
    ("load_active_power_l3", 0x051C, "load_l3"),
)
_channel_locks_guard = threading.Lock()
_channel_locks: dict[tuple, threading.Lock] = {}
LOCK_TIMEOUT = 5.0
# Snapshot HTTP timeout/unavailable is a transport-loss signal for the monitor
# cycle (stop after the first failed fetch and apply the normal backoff),
# while remaining a distinct error category from channel/ownership errors.
_TRANSPORT_LOST_CATEGORIES = frozenset({
    "connection_lost", "gateway_unavailable", "network_timeout",
    "snapshot_unavailable", "snapshot_timeout",
})


def _transport_lost_category(category: object) -> bool:
    return category in _TRANSPORT_LOST_CATEGORIES


def _channel_lock_exempt(device) -> bool:
    """A shared-snapshot monitor read does not own the physical RS485 channel.

    The local acquisition owner on Omarchy serializes the physical channel and
    serves snapshots/on-demand reads; a workstation process must not take the
    local serial/process lock (which a running Viewer/local owner process may
    already hold for the same device channel identity).
    """
    return getattr(device, "transport", None) == "shared_snapshot"


class ChannelLockError(RuntimeError):
    """Local channel-lock failure; never report it as device communication."""


def _load_registers_for_catalogue(catalogue):
    """Return reviewed LOAD blocks only when the catalogue defines all four."""
    definitions = {definition.id: definition for definition in catalogue.definitions}
    for definition_id, address, _block_name in LOAD_REGISTERS:
        definition = definitions.get(definition_id)
        if (definition is None or definition.address != address or
                definition.count != 1 or definition.data_type != "I16" or
                definition.function_code != 3):
            return ()
    return LOAD_REGISTERS


def acquisition_plan(catalogue):
    """The reviewed request plan for a catalogue identity; no dynamic scan."""
    plan = BLOCKS
    if catalogue.id == "sofar_hyd_g3_v03":
        plan = plan + (STATE_BLOCK,)
    load_registers = _load_registers_for_catalogue(catalogue)
    if load_registers:
        plan = plan + (LOAD_MASK_BLOCK,) + tuple(
            (block_name, address, 1)
            for _definition_id, address, block_name in load_registers)
    return plan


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
    key = device_channel_key(device)
    with _channel_locks_guard:
        return _channel_locks.setdefault(key, threading.Lock())


@contextmanager
def _serialized_channel(device, *, timeout=None):
    if _channel_lock_exempt(device):
        yield
        return
    if timeout is None:
        timeout = LOCK_TIMEOUT
    key = device_channel_key(device)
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
    """Disconnect under the channel lease, with safe best-effort fallback.

    A lock timeout still reports the coordination failure, but the transport
    instance owned by this worker is closed best-effort outside the lease so a
    local contention path cannot leak its socket. Closing our own transport
    instance does not issue a device write or command.
    """
    try:
        with _serialized_channel(device):
            transport.disconnect()
    except ChannelLockError:
        try:
            transport.disconnect()
        except Exception as exc:  # pragma: no cover - defensive teardown path
            _LOGGER.debug("event=disconnect_fallback_failure error_class=%s",
                          type(exc).__name__)
        raise


def _parse_snapshot_time(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _transport_snapshot_provenance(transport, address, count,
                                   request_at, response_at, latency):
    """Preserve original timestamps when a shared snapshot supplied raw words."""
    provider = getattr(transport, "snapshot_provenance", None)
    if not callable(provider):
        return request_at, response_at, latency
    try:
        provenance = provider(address, count)
    except Exception:
        return request_at, response_at, latency
    if not isinstance(provenance, dict):
        return request_at, response_at, latency
    original_request = _parse_snapshot_time(provenance.get("request_started_at"))
    original_response = _parse_snapshot_time(provenance.get("response_received_at"))
    original_latency = provenance.get("latency_ms")
    return (
        original_request or request_at,
        original_response or response_at,
        original_latency if isinstance(original_latency, (int, float))
        and not isinstance(original_latency, bool) else latency,
    )


def _read_block(device, transport, name, address, count, *,
                wall_clock=None):
    """Read one reviewed FC03 block, returning BlockResult or None when paused."""
    def _now() -> datetime:
        value = (wall_clock() if wall_clock is not None
                 else datetime.now(timezone.utc))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    try:
        with _serialized_channel(device):
            request_at = _now()
            monotonic_start = time.monotonic()
            try:
                raw = tuple(transport.read_holding_registers(address, count))
            except AcquisitionPaused:
                return None
            except Exception as exc:
                category = classify_transport_exception(exc)
                observation_at = _now()
                latency = (time.monotonic() - monotonic_start) * 1000
                exception_code = getattr(exc, "exception_code", None)
                raw_hex = getattr(exc, "raw_hex", None)
                return BlockResult(
                    name, address, count, request_at, observation_at, latency,
                    None, "communication_error",
                    transport_error_detail(exc),
                    error_category=category,
                    exception_code=(exception_code
                                    if isinstance(exception_code, int) and
                                    not isinstance(exception_code, bool)
                                    else None),
                    raw_bytes_hex=(raw_hex if isinstance(raw_hex, str)
                                   else None))
            else:
                response_at = _now()
                latency = (time.monotonic() - monotonic_start) * 1000
                request_at, response_at, latency = _transport_snapshot_provenance(
                    transport, address, count, request_at, response_at, latency)
                if len(raw) != count:
                    return BlockResult(
                        name, address, count, request_at, response_at, latency,
                        raw, "communication_error",
                        f"Expected {count} words, received {len(raw)}",
                        error_category="invalid_response")
                return BlockResult(
                    name, address, count, request_at, response_at,
                    latency, raw, "success")
    except AcquisitionPaused:
        return None
    except ChannelLockError:
        raise


def acquire_cycle(device, transport, catalogue, store, *, state_scheduler=None,
                  optional_schedulers=None, next_deadline=None,
                  metadata_reserve=0.0, control=None, force_optional=()):
    """Acquire one cycle with raw-before-decode batching.

    Essential reads are collected sequentially, then all raw block evidence is
    committed in one transaction before any decode. Decoding/outcome updates
    for the batch are then committed in one transaction (per-block savepoints
    isolate decoded-row storage failures). This preserves the invariant that a
    successfully committed raw block survives a later decoder/storage failure,
    while reducing essentials persistence to three commits per cycle: raw
    batch, decoded/outcome batch and cycle completion.
    """
    compatible, compatibility_status = catalogue.compatibility(device.model, device.firmware)
    if not compatible:
        raise ValueError(f"{device.id}: {compatibility_status}")
    cycle_id = str(uuid.uuid4())
    started = datetime.now(timezone.utc)
    started_mono = time.monotonic()
    history_enabled = bool(getattr(store, "history_enabled", True))

    if optional_schedulers is None and state_scheduler is not None:
        optional_schedulers = [state_scheduler]
    if optional_schedulers is None:
        plan = BLOCKS + ((STATE_BLOCK,) if catalogue.id == "sofar_hyd_g3_v03" else ())
    else:
        plan = BLOCKS

    def persist_cycle_and_raw(entries):
        if not history_enabled:
            for index, entry in enumerate(entries, start=1):
                entry["block_id"] = -index
            return
        with store.transaction():
            store.begin_cycle(cycle_id, device.id, _iso(started), catalogue.id,
                              catalogue.version, DECODER_VERSION,
                              compatibility_status)
            for entry in entries:
                block = entry["block"]
                entry["block_id"] = store.add_block(
                    cycle_id, device.id, block, catalogue.id,
                    catalogue.version, DECODER_VERSION)

    def decode_and_persist(entries):
        if not entries:
            return
        if not history_enabled:
            for entry in entries:
                block = entry["block"]
                if block.outcome != "success":
                    entry["result"] = replace(
                        block, decoding_outcome="not_run",
                        storage_outcome="not_persisted")
                    continue
                try:
                    decode_block(catalogue, block.address, block.raw or ())
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    entry["result"] = replace(
                        block, decoding_outcome="error", decoding_error=error,
                        storage_outcome="not_persisted")
                else:
                    entry["result"] = replace(
                        block, decoding_outcome="success",
                        storage_outcome="not_persisted")
            entries[:] = [{"block": item["result"]} for item in entries]
            return
        prepared = []
        for entry in entries:
            communication = entry["block"]
            if communication.outcome != "success":
                prepared.append({
                    **entry, "decoded": None, "decode_outcome": "not_run",
                    "decode_error": None, "result": communication,
                })
                continue
            try:
                decoded = decode_block(catalogue, communication.address,
                                       communication.raw or ())
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                prepared.append({
                    **entry, "decoded": None, "decode_outcome": "error",
                    "decode_error": error,
                    "result": replace(
                        communication, decoding_outcome="error",
                        decoding_error=error, storage_outcome="success"),
                })
            else:
                prepared.append({
                    **entry, "decoded": decoded, "decode_outcome": "success",
                    "decode_error": None,
                    "result": replace(
                        communication, decoding_outcome="success",
                        storage_outcome="success"),
                })
        stage_transaction_active = True
        with store.transaction():
            for prepared_index, item in enumerate(prepared):
                block_id = item["block_id"]
                block = item["block"]
                if block.outcome != "success":
                    store.set_decode_outcome(block_id, "not_run")
                elif item["decoded"] is None:
                    store.set_decode_outcome(block_id, "error",
                                             item["decode_error"])
                else:
                    try:
                        with store.transaction():
                            store.set_decode_outcome(block_id, "success")
                            signs = {d.id: d.sign_status
                                     for d in catalogue.definitions}
                            store.add_measurements(
                                cycle_id, device.id, catalogue.id,
                                catalogue.version, block_id, block,
                                item["decoded"], signs)
                    except Exception as exc:
                        error = f"{type(exc).__name__}: {exc}"
                        if getattr(store, "_txn_depth", None) == 0:
                            # SQLite auto-rolled back the outer stage-2
                            # transaction (e.g. SQLITE_FULL): earlier prepared
                            # blocks lost their decoded rows/outcomes. Mark
                            # only the blocks in that lost batch; later blocks
                            # in independent top-level transactions remain
                            # committed if a subsequent failure occurs.
                            lost_reason = (
                                "storage_transaction_lost_after_failure: "
                                + error)
                            if stage_transaction_active:
                                for prior in prepared[:prepared_index]:
                                    prior_id = prior["block_id"]
                                    prior_block = prior["block"]
                                    try:
                                        if prior_block.outcome != "success":
                                            store.set_decode_outcome(
                                                prior_id, "not_run")
                                        elif prior.get("decoded") is None:
                                            store.set_decode_outcome(
                                                prior_id, "error",
                                                prior.get("decode_error"))
                                        else:
                                            store.set_decode_outcome(
                                                prior_id, "error", lost_reason)
                                            store.set_storage_outcome(
                                                prior_id, "error", lost_reason)
                                            prior["result"] = replace(
                                                prior["result"],
                                                decoding_outcome="error",
                                                decoding_error=lost_reason,
                                                storage_outcome="error",
                                                storage_error=lost_reason)
                                    except Exception:
                                        pass
                            stage_transaction_active = False
                        try:
                            store.set_decode_outcome(block_id, "success")
                            store.set_storage_outcome(
                                block_id, "decoded_insert_error", error)
                        except Exception:
                            pass
                        item["result"] = replace(
                            block, decoding_outcome="success",
                            storage_outcome="error", storage_error=error)
                    else:
                        item["result"] = replace(
                            block, decoding_outcome="success",
                            storage_outcome="success")
        entries[:] = [{"block": item["result"]} for item in prepared]

    pending = []
    connection_lost = False
    pause_observed = False
    try:
        for name, address, count in plan:
            if control is not None and not control.requested:
                break
            communication = _read_block(device, transport, name, address, count)
            if communication is None:
                pause_observed = True
                break
            pending.append({"block": communication})
            if _transport_lost_category(communication.error_category):
                connection_lost = True
                break
        # Signed AC LOAD/EPS extension: mask first, exact per-address gating.
        # This never changes the essential AC/PV/battery request sequence.
        load_registers = _load_registers_for_catalogue(catalogue)
        if load_registers and not connection_lost and not pause_observed and \
                not (control is not None and not control.requested):
            mask_block = _read_block(device, transport, *LOAD_MASK_BLOCK)
            if mask_block is None:
                pause_observed = True
            else:
                pending.append({"block": mask_block})
                if _transport_lost_category(mask_block.error_category):
                    connection_lost = True
                elif (mask_block.outcome == "success" and
                      mask_block.raw is not None and len(mask_block.raw) == 4):
                    words = tuple(mask_block.raw)
                    try:
                        usable_mask = mask_self_bits_set(words, 0x0500)
                    except ValueError:
                        usable_mask = False
                    if usable_mask:
                        for _definition_id, address, block_name in load_registers:
                            if control is not None and not control.requested:
                                pause_observed = True
                                break
                            try:
                                supported = mask_supports(words, 0x0500, address)
                            except ValueError:
                                supported = False
                            if not supported:
                                continue
                            communication = _read_block(
                                device, transport, block_name, address, 1)
                            if communication is None:
                                pause_observed = True
                                break
                            pending.append({"block": communication})
                            if _transport_lost_category(
                                    communication.error_category):
                                connection_lost = True
                                break
    except ChannelLockError:
        # Preserve any raw blocks already read, then record coordination_failure.
        if history_enabled:
            try:
                persist_cycle_and_raw(pending)
            except Exception as exc:
                _LOGGER.error("event=cycle_raw_persist_failure device=%s error_class=%s",
                              device.id, type(exc).__name__)
            store.finish_cycle(cycle_id, _iso(datetime.now(timezone.utc)), False,
                               "coordination_error")
        raise

    # Stage 1 durability boundary: cycle row + raw words committed before decode.
    persist_cycle_and_raw(pending)
    # Stage 2: decode outcomes/decoded rows in one transaction with savepoints.
    decode_and_persist(pending)
    results = [entry["block"] for entry in pending]

    def perform_optional(name, address, count):
        communication = _read_block(device, transport, name, address, count)
        if communication is None:
            return None
        block_id = (store.add_block(cycle_id, device.id, communication,
                                    catalogue.id, catalogue.version,
                                    DECODER_VERSION)
                    if history_enabled else -len(results) - 1)
        entry = [{"block": communication, "block_id": block_id}]
        decode_and_persist(entry)
        result = entry[0]["block"]
        results.append(result)
        return result

    if optional_schedulers is not None:
        for scheduler in optional_schedulers:
            if connection_lost:
                break
            if control is not None and not control.requested:
                break
            if not scheduler.enabled:
                continue
            if scheduler.requires_mask and scheduler.mask_words is None:
                mask_result = perform_optional("internal_mask", 0x06C0, 4)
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
            if (scheduler.measurement.name in set(force_optional) and
                    decision.get("status") in (
                        "not_due", "deferred_for_electrical_priority")):
                decision = {**decision, "status": "priority_refresh_requested",
                            "request": True}
            if not decision["request"]:
                continue
            scheduler.record_attempt(now)
            result = perform_optional(scheduler.measurement.name,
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
    if (control is not None and not control.requested) or pause_observed:
        communication_outcome = "paused"
    elif connection_lost:
        communication_outcome = "partial_failure"
    else:
        communication_outcome = ("success" if all(b.outcome == "success" for b in results)
                                 else "partial_failure")
    if history_enabled:
        store.finish_cycle(cycle_id, _iso(completed), overrun, communication_outcome)
    return cycle_id, tuple(results), overrun


def _should_verify_identity(device, store=None) -> bool:
    if getattr(device, "identity_policy", "provisional") == "strict":
        return True
    if configured_inverter_serial_reference(device):
        return True
    if stored_inverter_serial(store, device.id):
        return True
    return len(configured_interfaces(device)) > 1


def _verify_session_identity(device, transport, store):
    interfaces = configured_interfaces(device)
    active = active_communication_interface(device)
    interface_id = active.id if active is not None else None
    if not _should_verify_identity(device, store):
        return {
            "state": "provisional",
            "verified": False,
            "blocked": False,
            "expected_reference_present": False,
            "policy": getattr(device, "identity_policy", "provisional"),
            "interface_id": interface_id,
            "detail": ("No expected inverter identity configured for this legacy "
                       "single-interface device; identity verification not performed"),
            "observed": {"serial_observed": False, "serial_matches": None},
        }

    def read_identity_block(address, count):
        with _serialized_channel(device):
            return transport.read_holding_registers(address, count)

    return verify_inverter_identity(
        device, read_identity_block, store=store, interface_id=interface_id)


def run_worker(device, transport_factory, catalogue, store, cycles=None, stop_event=None,
               report=None, metadata_job=None, state_scheduler=None,
               diagnostics_job=None, control=None):
    """Run bounded attempts or continuous acquisition with capped reconnect backoff."""
    if cycles is not None and cycles <= 0:
        raise ValueError("cycles must be positive or None")
    if not device_has_active_interface(device):
        _LOGGER.info("event=worker_no_active_interface device=%s", device.id)
        return 0
    scheduler = state_scheduler or StateScheduler(device, catalogue)
    optional_schedulers = [scheduler]
    if device.dc_bus_policy != "disabled":
        optional_schedulers.append(DcBusScheduler(device, catalogue))
    attempts = 0
    deadline = time.monotonic()
    backoff = 1.0
    transport = None
    _LOGGER.info("event=worker_start device=%s remaining_cycles=%s",
                 device.id, cycles)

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
            owned = transport
            try:
                _disconnect(device, owned)
            except Exception as exc:
                kind = ("coordination_error" if isinstance(exc, ChannelLockError)
                        else "disconnect_error")
                _LOGGER.warning("event=disconnect_failure device=%s category=%s",
                                device.id, kind)
                notify(None, (), False, **{kind: exc})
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
                    if control is not None and hasattr(transport, "diagnostics"):
                        try:
                            control.set_transport_diagnostics(transport.diagnostics())
                        except Exception:
                            pass
                    identity_status = _verify_session_identity(device, transport, store)
                    if control is not None:
                        control.set_identity_status(identity_status)
                    if identity_status.get("blocked"):
                        state = identity_status.get("state")
                        outcome = ("identity_mismatch" if state == "mismatch"
                                   else "identity_unverified")
                        raise IdentityVerificationError(
                            identity_status.get("detail")
                            or "physical inverter identity verification failed",
                            failure_outcome=outcome, category=outcome)
                    if control is not None and hasattr(transport, "diagnostics"):
                        try:
                            control.set_transport_diagnostics(transport.diagnostics())
                        except Exception:
                            pass
                    for optional in optional_schedulers:
                        optional.invalidate_capability()
                    if metadata_job:
                        metadata_job.reconnect(store)
                    if diagnostics_job:
                        diagnostics_job.reconnect(store)
                cycle_started = time.monotonic()
                priority = (control.priority_refresh_snapshot()
                            if control is not None and
                            hasattr(control, "priority_refresh_snapshot") else None)
                priority_active = bool(priority and priority.get("pending"))
                control_hold = (control.control_hold_snapshot()
                                if control is not None and
                                hasattr(control, "control_hold_snapshot") else None)
                hold_active = bool(control_hold and control_hold.get("active"))
                demand_active = priority_active or hold_active
                pending_optional = (tuple(priority.get("remaining_optional") or ())
                                    if priority_active else ())
                hold_optional_requested = (
                    tuple(control_hold.get("force_optional") or ())
                    if hold_active else ())
                hold_optional_due = []
                if hold_optional_requested:
                    optional_by_name = {
                        optional.measurement.name: optional
                        for optional in optional_schedulers}
                    optional_definitions = {
                        "state": "inverter_operating_state",
                        "dc_bus_voltage": "dc_bus_voltage_v",
                    }
                    for name in hold_optional_requested:
                        optional = optional_by_name.get(name)
                        definition_id = optional_definitions.get(name)
                        if optional is None or definition_id is None:
                            continue
                        deadline = DEFAULT_FRESHNESS_POLICY.rule_for(
                            definition_id).control_max_age_s
                        if optional.control_refresh_due(deadline):
                            hold_optional_due.append(name)
                hold_optional = tuple(hold_optional_due)
                force_optional = tuple(dict.fromkeys(
                    pending_optional + hold_optional))
                if (not priority_active and diagnostics_job is not None and
                        hasattr(diagnostics_job, "priority_pending_names") and
                        diagnostics_job.priority_pending_names()):
                    diagnostics_job.clear_priority_refresh()
                if diagnostics_job is not None and hasattr(
                        diagnostics_job, "set_control_hold"):
                    hold_diagnostic_plans = tuple(
                        name for name in (control_hold.get("diagnostics_plans") or ())
                        if name != "energy_storage_mode") if hold_active else ()
                    diagnostics_job.set_control_hold(hold_diagnostic_plans)
                metadata_reserve = (
                    0.0 if demand_active else
                    (metadata_job.reserve_seconds() if metadata_job else 0.0))
                next_deadline = next_electrical_deadline(
                    deadline, device.poll_interval)
                cycle_id, blocks, overrun = acquire_cycle(
                    device, transport, catalogue, store,
                    optional_schedulers=optional_schedulers,
                    next_deadline=next_deadline,
                    metadata_reserve=metadata_reserve,
                    control=control,
                    force_optional=force_optional)
                attempts += 1
                notify(cycle_id, blocks, overrun)
                electrical_ok = all(block.outcome == "success" for block in blocks)
                transport_lost = any(
                    _transport_lost_category(
                        getattr(block, "error_category", None))
                    for block in blocks)
                if control is not None and hasattr(transport, "diagnostics"):
                    try:
                        control.set_transport_diagnostics(transport.diagnostics())
                    except Exception:
                        pass
                failure_block = next((block for block in blocks
                                      if block.outcome != "success"), None)
                if control is not None and not control.requested:
                    pass
                elif transport_lost:
                    error = next((block.error for block in blocks if block.error),
                                 "transport connection lost")
                    category = next((getattr(block, "error_category", None)
                                     for block in blocks
                                     if _transport_lost_category(
                                         getattr(block, "error_category",
                                                None))), None)
                    if control is not None:
                        control.mark_offline(error, category)
                elif any(block.outcome == "success" for block in blocks):
                    if control is not None:
                        control.mark_online()
                else:
                    error = next((block.error for block in blocks if block.error),
                                 "communication unsuccessful")
                    category = getattr(failure_block, "error_category", None) \
                        if failure_block is not None else None
                    if control is not None:
                        control.mark_offline(error, category)
                ancillary_ok = electrical_ok
                active = control is None or control.requested
                completed_optional = []
                if priority_active and control is not None:
                    requested_optional = list(pending_optional)
                    known_optional = {
                        optional.measurement.name for optional in optional_schedulers}
                    for name in requested_optional:
                        if name not in known_optional:
                            completed_optional.append(name)
                    for optional in optional_schedulers:
                        name = optional.measurement.name
                        if name not in requested_optional:
                            continue
                        decision = getattr(optional, "last_decision", None) or {}
                        if not optional.enabled or decision.get("status") in (
                                "disabled", "capability_unknown",
                                "mask_declared_unsupported"):
                            completed_optional.append(name)
                            continue
                        last = getattr(optional, "last_result", None)
                        if (isinstance(last, dict) and
                                last.get("status") == "acquired" and
                                last.get("at", 0.0) >=
                                float(priority.get("requested_monotonic") or 0.0)):
                            completed_optional.append(name)
                if metadata_job and electrical_ok and active and not demand_active:
                    try:
                        metadata_job.step(device, transport, store,
                                          cycle_elapsed=time.monotonic() - cycle_started)
                    except AcquisitionPaused:
                        pass
                    except Exception as exc:
                        # Metadata/storage failures are not electrical communication failures.
                        ancillary_ok = False
                        _LOGGER.warning(
                            "event=metadata_step_failure device=%s error_class=%s",
                            device.id, type(exc).__name__)
                        notify(None, (), False, metadata_error=type(exc).__name__)
                if priority_active and control is not None:
                    if diagnostics_job is not None:
                        diagnostics_job.request_priority_refresh(
                            priority.get("diagnostics_plans") or (),
                            generation=priority.get("generation"),
                            block_names=priority.get("diagnostic_blocks") or None)
                    else:
                        control.update_priority_refresh(
                            completed_optional=completed_optional,
                            remaining_diagnostics=[],
                            generation=priority.get("generation"))
                if (hold_active and electrical_ok and active and
                        diagnostics_job is not None and
                        hasattr(diagnostics_job, "step_control_mode")):
                    try:
                        diagnostics_job.step_control_mode(
                            device, transport, store)
                    except AcquisitionPaused:
                        pass
                    except Exception as exc:
                        _LOGGER.warning(
                            "event=control_mode_step_failure device=%s error_class=%s",
                            device.id, type(exc).__name__)
                        notify(None, (), False, diagnostics_error=type(exc).__name__)
                if diagnostics_job and ancillary_ok and active:
                    try:
                        diagnostics_job.step(
                            device, transport, store,
                            cycle_elapsed=time.monotonic() - cycle_started,
                            next_deadline=next_deadline,
                            metadata_reserve=metadata_reserve)
                        # An explicit on-demand priority request drains its
                        # bounded reviewed plan/block subset in this cycle
                        # instead of spending one electrical cycle per block.
                        # Periodic/adaptive diagnostics still execute at most
                        # one reviewed request per cycle; each drained request
                        # still goes through the same serialized transport and
                        # mask/allowlist checks, and a newer priority generation
                        # or pause stops the drain immediately.
                        if priority_active and control is not None:
                            priority_generation = priority.get("generation")
                            drained = 0
                            while drained < 24:
                                current_priority = (
                                    control.priority_refresh_snapshot()
                                    if hasattr(control,
                                               "priority_refresh_snapshot")
                                    else {})
                                if (not current_priority.get("pending") or
                                        current_priority.get("generation") !=
                                        priority_generation or
                                        not control.requested):
                                    break
                                if not (hasattr(
                                        diagnostics_job,
                                        "priority_pending_names") and
                                        diagnostics_job.priority_pending_names()):
                                    break
                                diagnostics_job.step(
                                    device, transport, store,
                                    cycle_elapsed=(
                                        time.monotonic() - cycle_started),
                                    next_deadline=next_deadline,
                                    metadata_reserve=metadata_reserve)
                                drained += 1
                    except AcquisitionPaused:
                        pass
                    except Exception as exc:
                        # Diagnostics are optional; never turn their failure into an
                        # electrical or metadata communication outcome.
                        _LOGGER.warning(
                            "event=diagnostics_step_failure device=%s error_class=%s",
                            device.id, type(exc).__name__)
                        notify(None, (), False, diagnostics_error=type(exc).__name__)
                if priority_active and control is not None:
                    if diagnostics_job is not None:
                        control.update_priority_refresh(
                            completed_optional=completed_optional,
                            remaining_diagnostics=(
                                diagnostics_job.priority_pending_names()
                                if ancillary_ok and active else None),
                            observations=getattr(
                                diagnostics_job, "priority_block_results", {}),
                            generation=priority.get("generation"))
                    # else already updated above
                wait = 0.0
                if transport_lost:
                    release()
                    wait = min(backoff, 60.0)
                    backoff = min(backoff * 2, 60.0)
                elif any(block.outcome == "success" for block in blocks):
                    backoff = 1.0
                else:
                    release()
                    wait = min(backoff, 60.0)
                    backoff = min(backoff * 2, 60.0)
                deadline = next_deadline
                delay = deadline - time.monotonic()
                healthy_cycle = (not transport_lost and
                                 any(block.outcome == "success" for block in blocks))
                if not healthy_cycle:
                    delay = max(delay, wait)
                elif (delay > 0 and control is not None and
                      hasattr(control, "priority_refresh_pending") and
                      control.priority_refresh_pending()):
                    delay = 0.0
                if delay > 0 and (cycles is None or attempts < cycles):
                    if control is not None:
                        control.wait(delay, stop_event,
                                     wake_on_priority=healthy_cycle)
                    elif stop_event:
                        stop_event.wait(delay)
                    else:
                        time.sleep(delay)
                elif delay <= 0:
                    # Preserve overrun and wait a full interval after rebasing; never
                    # run an immediate catch-up cycle under sustained overload.
                    deadline = time.monotonic() + device.poll_interval
            except IdentityVerificationError as exc:
                if transport is not None:
                    release()
                if control is not None:
                    control.mark_offline(exc, exc.category)
                now = datetime.now(timezone.utc).isoformat()
                _LOGGER.warning(
                    "event=identity_verification_blocked device=%s outcome=%s",
                    device.id, exc.failure_outcome)
                try:
                    store.record_connection_failure(
                        str(uuid.uuid4()), device.id, now, catalogue.id,
                        catalogue.version, DECODER_VERSION,
                        f"{type(exc).__name__}: {exc}",
                        catalogue.compatibility(device.model, device.firmware)[1],
                        exc.failure_outcome)
                    notify(None, (), False, **{exc.failure_outcome: exc})
                except Exception as storage_exc:
                    notify(None, (), False, storage_error=storage_exc)
                    if not report:
                        raise
                attempts += 1
                if cycles is not None and attempts >= cycles:
                    break
                wait = min(backoff, 60.0)
                backoff = min(backoff * 2, 60.0)
                if control is not None:
                    control.wait(wait, stop_event, wake_on_priority=False)
                elif stop_event:
                    stop_event.wait(wait)
                else:
                    time.sleep(wait)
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
                    failure_outcome = startup_failure_outcome(exc)
                    category = classify_transport_exception(exc)
                    _LOGGER.warning(
                        "event=transport_startup_failure device=%s category=%s "
                        "outcome=%s error_class=%s",
                        device.id, category, failure_outcome, type(exc).__name__)
                    try:
                        store.record_connection_failure(
                            str(uuid.uuid4()), device.id, now, catalogue.id,
                            catalogue.version, DECODER_VERSION,
                            f"{type(exc).__name__}: {exc}",
                            catalogue.compatibility(device.model, device.firmware)[1],
                            failure_outcome)
                        notify(None, (), False, **{failure_outcome: exc})
                    except Exception as storage_exc:
                        notify(None, (), False, storage_error=storage_exc)
                        if not report:
                            raise
                else:
                    _LOGGER.error("event=acquisition_storage_error device=%s error_class=%s",
                                  device.id, type(exc).__name__)
                    notify(None, (), False, storage_error=exc)
                attempts += 1
                if transport is not None:
                    release()
                if cycles is not None and attempts >= cycles:
                    break
                wait = min(backoff, 60.0)
                backoff = min(backoff * 2, 60.0)
                if control is not None:
                    control.wait(wait, stop_event, wake_on_priority=False)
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
        _LOGGER.info("event=worker_stop device=%s attempts=%d", device.id, attempts)
    return attempts
