"""Transient control notifications. Only the command worker emits stages."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from itertools import count
import time
import uuid


_current = ContextVar("control_operation", default=None)
_sequence = count(1)
_labels = {
    "propose": "Preparing command", "review": "Reviewing command",
    "apply": "Validating authorization", "restore": "Preparing restoration",
    "reconcile_restored_session": "Reconciling restored configuration",
    "end_session": "Closing control session",
}


class ProgressStream:
    """Event-loop owned. Slow sockets coalesce stages independently of cycles."""

    def __init__(self):
        self.latest = {}
        self.listeners = set()

    def publish(self, event):
        device = event["device_id"]
        previous = self.latest.get(device)
        if previous and (previous["order"], previous["sequence"]) >= (
                event["order"], event["sequence"]):
            return
        self.latest[device] = event
        for wake in self.listeners:
            wake.set()

    async def send(self, ws):
        wake = asyncio.Event()
        self.listeners.add(wake)
        seen = {key: event["sequence"] for key, event in self.latest.items()
                if event["finished"]}
        try:
            while not ws.closed:
                wake.clear()
                for key, event in tuple(self.latest.items()):
                    if seen.get(key, 0) < event["sequence"]:
                        seen[key] = event["sequence"]
                        elapsed = event["elapsed_s"]
                        if not event["finished"]:
                            elapsed = time.monotonic() - event["started"]
                        payload = dict(event, elapsed_s=round(elapsed, 3))
                        del payload["started"]
                        await ws.send_json(payload)
                await wake.wait()
        except (ConnectionError, RuntimeError):
            pass
        finally:
            self.listeners.discard(wake)


def _outcome(action, result):
    if not result:
        return "Outcome unavailable — verification required"
    if result.get("outcome_unknown"):
        return "Transmission uncertain — verification required"
    if result.get("request_status") != "success":
        reason = result.get("error_category") or result.get("status") or "request failed"
        if action == "restore":
            return f"Restoration incomplete — session remains active · {reason}"
        if result.get("result_classification") == "readback_mismatch":
            return "Command failed — readback mismatch; verification required"
        if result.get("result_classification") in ("inverter_rejection", "communication_failure"):
            return f"Command failed — {reason}"
        return f"Command refused — {reason}"
    if action == "review" and (result.get("review") or {}).get("executable") is not True:
        return "Command refused — review prerequisites unmet"
    if action == "apply" and (result.get("readback") or {}).get("match") is True:
        return "Command verified"
    if action == "restore" and result.get("status") == "ALREADY_ORIGINAL_NO_WRITE":
        return "Already original — no write"
    if action == "restore" and result.get("restoration_verified") is True:
        return "Original configuration restored"
    return {"end_session": "Control session closed", "review": "Review complete",
            "propose": "Proposal prepared"}.get(action, "Request complete")


class Operation:
    def __init__(self, stream, device, action, trace=""):
        self.loop = asyncio.get_running_loop()
        self.stream = stream
        self.started = time.monotonic()
        self.timings = {}
        self.action = action
        self.event = dict(type="control_progress", device_id=device, action=action,
                          operation_id=uuid.uuid4().hex, started=self.started)
        if len(trace) == 32 and all(c in "0123456789abcdef" for c in trace):
            self.event["trace"] = trace

    def run(self, fn, *args):
        self.worker = time.monotonic()
        self.timings["executor"] = self.worker - self.started
        token = _current.set(self)
        result = None
        try:
            result = fn(*args)
            return result
        finally:
            _current.reset(token)
            self.timings["worker"] = time.monotonic() - self.worker
            try:
                if "session_id" in self.event:
                    self.emit(_outcome(self.action, result), finished=True)
            except Exception:
                pass  # The worker result/exception always takes precedence.

    def emit(self, stage, *, finished=False):
        self.loop.call_soon_threadsafe(self.stream.publish, {
            **self.event, "stage": stage, "sequence": next(_sequence),
            "finished": finished, "elapsed_s": time.monotonic() - self.started,
        })


def stage(label=None, **fields):
    op = _current.get()
    if op is None:
        return
    try:
        if "session_id" in fields:
            op.timings["session_wait"] = time.monotonic() - op.worker
            op.event["order"] = next(_sequence)
        op.event.update(fields)
        if "session_id" in op.event:
            op.emit(label or _labels[op.action])
    except Exception:
        pass


@contextmanager
def command_lock(lock):
    started = time.monotonic()
    with lock:
        op = _current.get()
        if op is not None:
            op.timings["command_lock"] = time.monotonic() - started
        yield


@contextmanager
def timed(name):
    """Accumulate an inclusive phase duration in the operation context."""
    started = time.monotonic()
    try:
        yield
    finally:
        op = _current.get()
        if op is not None:
            op.timings[name] = op.timings.get(name, 0.0) + (
                time.monotonic() - started)


def timing_values():
    op = _current.get()
    return dict(op.timings) if op is not None else {}


def measured(name, label=None):
    """Inclusive totals for nested calls, also exposed via Server-Timing."""
    def decorate(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            op = _current.get()
            if op is None:
                return fn(*args, **kwargs)
            if label:
                stage(label, step=None, steps=None, kind=None)
            started = time.monotonic()
            try:
                return fn(*args, **kwargs)
            finally:
                op.timings[name] = op.timings.get(name, 0) + time.monotonic() - started
        return wrapper
    return decorate


def operation_timing():
    op = _current.get()
    if op is None:
        return {}
    return {"operation_id": op.event["operation_id"],
            "through_execution_s": round(time.monotonic() - op.started, 3),
            "inclusive_s": {k: round(v, 4) for k, v in op.timings.items()}}
