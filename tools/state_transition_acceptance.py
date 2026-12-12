"""Bounded opt-in operating-state acceptance; FC03 reads only, no settings writes.

Two explicit modes compare the same acquisition worker:

* ``baseline``: sofar_hyd_g3/0.2.0, AC/PV/battery only.
* ``extended``: sofar_hyd_g3_v03/0.3.0-candidate2, plus state 0x0404/1 after
  the electrical blocks.

The acceptance database is separate from the operational database by default.
Physical execution requires explicit exclusive-ownership confirmation and
operator authorization; this tool never writes device settings.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time

from ari_sofar.acquisition import acquisition_plan, run_worker
from ari_sofar.catalogue import load_catalogue
from ari_sofar.cli import _transport
from ari_sofar.devices import load_settings
from ari_sofar.scheduling import StateScheduler
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership

ROOT = Path(__file__).resolve().parents[1]
MODES = {
    "baseline": {
        "catalogue": ROOT / "registers/sofar_hyd_g3.toml",
        "catalogue_id": "sofar_hyd_g3",
        "catalogue_version": "0.2.0",
        "plan": (("ac", 0x0480, 62), ("pv", 0x0584, 6),
                 ("battery", 0x0604, 6)),
    },
    "extended": {
        "catalogue": ROOT / "registers/sofar_hyd_g3_v03.toml",
        "catalogue_id": "sofar_hyd_g3_v03",
        "catalogue_version": "0.3.0-candidate2",
        "plan": (("ac", 0x0480, 62), ("pv", 0x0584, 6),
                 ("battery", 0x0604, 6), ("state", 0x0404, 1)),
    },
    "adaptive": {
        "catalogue": ROOT / "registers/sofar_hyd_g3_v03.toml",
        "catalogue_id": "sofar_hyd_g3_v03",
        "catalogue_version": "0.3.0-candidate2",
        "plan": (("ac", 0x0480, 62), ("pv", 0x0584, 6),
                 ("battery", 0x0604, 6), ("state", 0x0404, 1)),
    },
    "integrated": {
        "catalogue": ROOT / "registers/sofar_hyd_g3_v05.toml",
        "catalogue_id": "sofar_hyd_g3_v05",
        "catalogue_version": "0.5.0",
        "plan": (("ac", 0x0480, 62), ("pv", 0x0584, 6),
                 ("battery", 0x0604, 6), ("state", 0x0404, 1),
                 ("internal_mask", 0x06C0, 4), ("dc_bus_voltage", 0x06CC, 1)),
    },
}
ELECTRICAL = ("ac", "pv", "battery")
MAX_CYCLES = 60
MAX_INTEGRATED_CYCLES = 30
MAX_INTERFACE_CALLS = 480
MAX_INTEGRATED_INTERFACE_CALLS = 360
ADAPTIVE_MARGINS = {"inverter_home": 0.05, "inverter_lab": 0.10}
ACCEPTANCE_VERSION = "0.4.3b4"


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def summarize(values):
    values = [value for value in values if value is not None]
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": min(values),
        "median": statistics.median(values),
        "p95": percentile(values, 0.95),
        "max": max(values),
        "mean": statistics.fmean(values),
    }


def expected_plan(mode):
    return tuple(MODES[mode]["plan"])


def adaptive_margin_for(device_id):
    if device_id not in ADAPTIVE_MARGINS:
        raise ValueError(
            f"Adaptive acceptance requires known device identity, got {device_id!r}")
    return ADAPTIVE_MARGINS[device_id]


def validate_interface_budget(cycles, plan, device_count, limit=MAX_INTERFACE_CALLS):
    scheduled = cycles * len(plan) * device_count
    if scheduled > limit:
        raise ValueError(
            f"Scheduled interface calls {scheduled} exceed {limit}")
    return scheduled


def validate_catalogue(mode, catalogue):
    expected = MODES[mode]
    if catalogue.id != expected["catalogue_id"]:
        raise ValueError(f"{mode}: catalogue ID {catalogue.id!r} does not match "
                         f"{expected['catalogue_id']!r}")
    if catalogue.version != expected["catalogue_version"]:
        raise ValueError(f"{mode}: catalogue version {catalogue.version!r} does not "
                         f"match {expected['catalogue_version']!r}")
    if mode != "integrated":
        plan = tuple(acquisition_plan(catalogue))
        if plan != expected["plan"]:
            raise ValueError(f"{mode}: acquisition plan {plan!r} does not match "
                             f"{expected['plan']!r}")
    return expected["plan"]


class Recorder:
    """Monotonic per-request timing, without changing the transport contract."""

    def __init__(self):
        self.calls = []
        self.cycle_marker = 0

    def add(self, address, count, started, ended, started_utc, error=None):
        self.calls.append({
            "address": address, "count": count,
            "monotonic_started": started, "monotonic_ended": ended,
            "latency_ms": (ended - started) * 1000,
            "started_utc": started_utc.isoformat(),
            "error": error})

    def take(self):
        calls = self.calls[self.cycle_marker:]
        self.cycle_marker = len(self.calls)
        return calls


class AllowlistTransport:
    """Wrap a transport and refuse any request outside the reviewed plan."""

    def __init__(self, inner, plan, recorder, unexpected=None):
        self.inner = inner
        self.allowed = {(address, count) for _, address, count in plan}
        self.recorder = recorder
        self.out_of_plan = unexpected if unexpected is not None else []

    def read_holding_registers(self, address, count):
        if (address, count) not in self.allowed:
            self.out_of_plan.append((address, count))
            raise ValueError(
                f"request outside the reviewed plan: 0x{address:04X}/{count}")
        started = time.monotonic()
        started_utc = datetime.now(timezone.utc)
        try:
            raw = self.inner.read_holding_registers(address, count)
        except Exception as exc:
            self.recorder.add(address, count, started, time.monotonic(),
                              started_utc, f"{type(exc).__name__}: {exc}")
            raise
        self.recorder.add(address, count, started, time.monotonic(),
                          started_utc)
        return raw

    def disconnect(self):
        self.inner.disconnect()


def empty_metrics(device_id, mode, catalogue, plan):
    return {
        "device_id": device_id,
        "mode": mode,
        "catalogue_id": catalogue.id,
        "catalogue_version": catalogue.version,
        "decoder_version": None,
        "approved_plan": [
            {"name": name, "address": f"0x{address:04X}", "count": count}
            for name, address, count in plan],
        "cycles_attempted": 0,
        "cycles_completed": 0,
        "attempts_without_cycle": 0,
        "error_reports": {},
        "overruns": 0,
        "electrical": {name: {"success": 0, "failed": 0} for name in ELECTRICAL},
        "state": {"success": 0, "failed": 0, "measurements": []},
        "latency_ms": {name: [] for name, _, _ in plan},
        "request_span_ms": [],
        "cycle_start_intervals_ms": [],
        "request_offsets_ms": [],
        "response_offsets_ms": [],
        "state_request_offsets_ms": [],
        "state_response_offsets_ms": [],
        "state_age_at_cycle_start_ms": [],
        "block_outcomes": {},
        "max_cycle_ms": 0,
        "scheduler": {
            "state_policy": None,
            "eligible_cycles": 0,
            "requested_state_reads": 0,
            "deferred_cycles": 0,
            "max_consecutive_deferrals": 0,
            "deferral_threshold_events": 0,
            "failure_penalty_expirations": 0,
            "decisions": {},
            "estimated_duration_s": [],
            "available_margin_s": [],
            "metadata_reserve_applied_s": [],
            "failure_penalty_s": [],
            "state_age_s": [],
        },
        "timing_basis": {
            "request_span": ("monotonic first request start to last response "
                              "end; excludes connection setup and backoff"),
            "cycle_duration_complete": ("wall-clock persisted acquire_cycle "
                                        "started_at to completed_at; excludes "
                                        "transport connection establishment and "
                                        "worker backoff, includes requests, "
                                        "decoding and storage"),
            "latency": "BlockResult.latency_ms, monotonic around each request",
            "offsets": "original UTC request/response timestamps",
        },
    }


def run_device(device, catalogue, database, mode, cycles, *,
               transport_factory=_transport, max_consecutive_failures=3,
               adaptive_margin=None):
    """Run one bounded acceptance device and return machine-readable metrics."""
    plan = validate_catalogue(mode, catalogue)
    metrics = empty_metrics(device.id, mode, catalogue, plan)
    metrics["electrical_complete_cycles"] = 0
    from ari_sofar.decoder import DECODER_VERSION
    metrics["decoder_version"] = DECODER_VERSION
    store = Store(database)
    recorder = Recorder()
    unexpected = []
    if mode in ("adaptive", "integrated"):
        scheduled_device = replace(
            device, state_policy="adaptive",
            state_margin_s=(0.05 if adaptive_margin is None else adaptive_margin),
            state_latency_factor=2.0, state_max_deferrals=5,
            dc_bus_policy=("adaptive" if mode == "integrated" else "disabled"),
            dc_bus_margin_s=0.15, dc_bus_latency_factor=2.0,
            dc_bus_max_deferrals=5)
    else:
        scheduled_device = replace(
            device,
            state_policy=("disabled" if mode == "baseline" else "every_cycle"),
            state_interval_s=None, dc_bus_policy="disabled")
    scheduler = StateScheduler(scheduled_device, catalogue)
    metrics["scheduler"]["state_policy"] = scheduled_device.state_policy
    metrics["scheduler"]["settings"] = {
        "state_margin_s": scheduled_device.state_margin_s,
        "state_latency_factor": scheduled_device.state_latency_factor,
        "state_max_deferrals": scheduled_device.state_max_deferrals,
    }

    def factory(current_device):
        return AllowlistTransport(transport_factory(current_device), plan,
                                  recorder, unexpected)

    consecutive_failures = 0
    last_state_success = None
    threshold_latched = False
    penalty_expired_latched = False
    cycle_ids = []
    stop = threading.Event()
    terminated = {"reason": None}

    def report(cycle, blocks, overrun, **errors):
        nonlocal consecutive_failures, last_state_success
        nonlocal threshold_latched, penalty_expired_latched
        calls = recorder.take()
        if cycle is None:
            metrics["attempts_without_cycle"] += 1
            for key in errors:
                metrics["error_reports"][key] = metrics["error_reports"].get(key, 0) + 1
            consecutive_failures += 1
            if consecutive_failures >= max_consecutive_failures:
                terminated["reason"] = "repeated_communication_failures"
                stop.set()
            return
        metrics["cycles_completed"] += 1
        cycle_ids.append(cycle)
        metrics["overruns"] += int(overrun)
        if calls:
            started = min(call["monotonic_started"] for call in calls)
            ended = max(call["monotonic_ended"] for call in calls)
            duration = (ended - started) * 1000
            metrics["request_span_ms"].append(duration)
            if metrics.get("_last_start") is not None:
                metrics["cycle_start_intervals_ms"].append(
                    (started - metrics["_last_start"]) * 1000)
            metrics["_last_start"] = started
            metrics["max_request_span_ms"] = max(
                metrics.get("max_request_span_ms", 0), duration)
        request_times, response_times = [], []
        by_name = {block.name: block for block in blocks}
        starts = [block.request_started_at for block in blocks
                  if block.request_started_at is not None]
        if starts and last_state_success is not None:
            metrics["state_age_at_cycle_start_ms"].append(
                max(0.0, (min(starts) - last_state_success).total_seconds() * 1000))
        for block in blocks:
            name = block.name
            metrics["block_outcomes"][name] = metrics["block_outcomes"].get(
                name, {})
            outcomes = metrics["block_outcomes"][name]
            outcomes["communication_" + block.outcome] = outcomes.get(
                "communication_" + block.outcome, 0) + 1
            outcomes["decoding_" + block.decoding_outcome] = outcomes.get(
                "decoding_" + block.decoding_outcome, 0) + 1
            outcomes["storage_" + block.storage_outcome] = outcomes.get(
                "storage_" + block.storage_outcome, 0) + 1
            if block.latency_ms is not None:
                metrics["latency_ms"].setdefault(name, []).append(block.latency_ms)
            if block.request_started_at is not None:
                request_times.append(block.request_started_at)
            if block.response_received_at is not None:
                response_times.append(block.response_received_at)
            if name in ELECTRICAL:
                metrics["electrical"][name][
                    "success" if block.outcome == "success" else "failed"] += 1
            if name == "state":
                metrics["state"][
                    "success" if block.outcome == "success" else "failed"] += 1
        if request_times:
            metrics["request_offsets_ms"].append(
                (max(request_times) - min(request_times)).total_seconds() * 1000)
        if response_times:
            metrics["response_offsets_ms"].append(
                (max(response_times) - min(response_times)).total_seconds() * 1000)
        ac = by_name.get("ac")
        state = by_name.get("state")
        if (state is not None and state.outcome == "success"
                and ac is not None and ac.request_started_at
                and state.request_started_at):
            metrics["state_request_offsets_ms"].append(
                (state.request_started_at -
                 ac.request_started_at).total_seconds() * 1000)
        if (state is not None and state.outcome == "success"
                and ac is not None and ac.response_received_at
                and state.response_received_at):
            metrics["state_response_offsets_ms"].append(
                (state.response_received_at -
                 ac.response_received_at).total_seconds() * 1000)
        if (state is not None and state.outcome == "success"
                and state.response_received_at):
            last_state_success = state.response_received_at
        electrical_blocks = [block for block in blocks
                             if block.name in ELECTRICAL]
        if (len(electrical_blocks) == len(ELECTRICAL)
                and all(block.outcome == "success"
                        for block in electrical_blocks)):
            metrics["electrical_complete_cycles"] += 1
        if blocks and all(block.outcome != "success" for block in blocks):
            consecutive_failures += 1
            if consecutive_failures >= max_consecutive_failures:
                terminated["reason"] = "repeated_communication_failures"
                stop.set()
        else:
            consecutive_failures = 0
        decision = scheduler.last_decision
        status = decision.get("status")
        metrics["scheduler"]["decisions"][status] = metrics["scheduler"][
            "decisions"].get(status, 0) + 1
        if status in ("due", "requested", "deferred_for_electrical_priority"):
            metrics["scheduler"]["eligible_cycles"] += 1
        if decision.get("request"):
            metrics["scheduler"]["requested_state_reads"] += 1
        if status == "deferred_for_electrical_priority":
            metrics["scheduler"]["deferred_cycles"] += 1
            metrics["scheduler"]["max_consecutive_deferrals"] = max(
                metrics["scheduler"]["max_consecutive_deferrals"],
                decision.get("deferrals", 0))
        threshold = bool(decision.get("deferral_threshold_reached"))
        if threshold and not threshold_latched:
            metrics["scheduler"]["deferral_threshold_events"] += 1
        threshold_latched = threshold
        expired = bool(decision.get("failure_penalty_expired"))
        if expired and not penalty_expired_latched:
            metrics["scheduler"]["failure_penalty_expirations"] += 1
        penalty_expired_latched = expired
        for key, target in (("estimate_s", "estimated_duration_s"),
                            ("remaining_s", "available_margin_s"),
                            ("metadata_reserve_applied_s",
                             "metadata_reserve_applied_s"),
                            ("failure_penalty_s", "failure_penalty_s"),
                            ("state_age_s", "state_age_s")):
            value = decision.get(key)
            if value is not None:
                metrics["scheduler"][target].append(value)

    try:
        run_worker(scheduled_device, factory, catalogue, store, cycles=cycles,
                   stop_event=stop, report=report, state_scheduler=scheduler)
        cycle_map = {}
        if cycle_ids:
            placeholders = ",".join("?" for _ in cycle_ids)
            for row in store.db.execute(f"""
                SELECT cycle_id,started_at,completed_at FROM cycles
                WHERE device_id=? AND cycle_id IN ({placeholders})
            """, (device.id, *cycle_ids)).fetchall():
                cycle_map[row[0]] = (row[1], row[2])
            measurements = store.db.execute(f"""
                SELECT measurement_id,cycle_id,block_id,raw_words_json,value,unit,
                       decoder_version,semantic_status,request_started_at,
                       response_received_at
                FROM measurements
                WHERE device_id=? AND name='inverter_operating_state'
                  AND cycle_id IN ({placeholders})
                ORDER BY response_received_at,measurement_id
            """, (device.id, *cycle_ids)).fetchall()
        else:
            measurements = []
        metrics["state"]["measurements_stored"] = len(measurements)
        state_response_times = []
        state_age_at_completion = []
        metrics["state"]["measurements"] = []
        for row in measurements:
            completed = cycle_map.get(row[1], (None, None))[1]
            response_at = row[9]
            age_at_completion = None
            if completed and response_at:
                age_at_completion = (
                    datetime.fromisoformat(completed) -
                    datetime.fromisoformat(response_at)).total_seconds() * 1000
                state_response_times.append(datetime.fromisoformat(response_at))
                state_age_at_completion.append(age_at_completion)
            metrics["state"]["measurements"].append({
                "measurement_id": row[0], "cycle_id": row[1], "block_id": row[2],
                "raw_words": json.loads(row[3]), "value": row[4], "unit": row[5],
                "decoder_version": row[6], "semantic_status": row[7],
                "request_started_at": row[8], "response_received_at": row[9],
                "cycle_completed_at": completed,
                "state_age_at_cycle_completion_ms": age_at_completion,
            })
        metrics["cycles_attempted"] = (
            metrics["cycles_completed"] + metrics["attempts_without_cycle"])
        metrics["scheduled_block_coverage"] = {
            name: (metrics["electrical"][name]["success"] /
                   metrics["cycles_completed"]
                   if metrics["cycles_completed"] else None)
            for name in ELECTRICAL}
        metrics["temporal_acquisition_coverage"] = (
            metrics["cycles_completed"] / cycles if cycles else None)
        metrics["temporal_electrical_coverage"] = (
            metrics["electrical_complete_cycles"] / cycles if cycles else None)
        metrics["state_coverage"] = (
            metrics["state"]["success"] / metrics["cycles_completed"]
            if metrics["cycles_completed"] else None)
        metrics["same_cycle_state_coverage"] = (
            metrics["state"]["measurements_stored"] / cycles if cycles else None)
        metrics["same_cycle_state_coverage_note"] = (
            "same-cycle state measurement coverage over the requested cycle "
            "bound, not continuous temporal coverage")
        complete_durations = []
        for cycle_id in cycle_ids:
            started_at, completed_at = cycle_map.get(cycle_id, (None, None))
            if started_at and completed_at:
                complete_durations.append(
                    (datetime.fromisoformat(completed_at) -
                     datetime.fromisoformat(started_at)).total_seconds() * 1000)
        metrics["cycle_duration_complete_ms"] = complete_durations
        metrics["max_cycle_ms"] = max(complete_durations) if complete_durations else 0
        metrics["request_span_summary_ms"] = summarize(metrics["request_span_ms"])
        metrics["cycle_duration_complete_summary_ms"] = summarize(
            complete_durations)
        metrics["cycle_start_interval_summary_ms"] = summarize(
            metrics["cycle_start_intervals_ms"])
        metrics["request_offset_summary"] = summarize(
            metrics["request_offsets_ms"])
        metrics["response_offset_summary"] = summarize(
            metrics["response_offsets_ms"])
        metrics["state_request_offset_summary"] = summarize(
            metrics["state_request_offsets_ms"])
        metrics["state_response_offset_summary"] = summarize(
            metrics["state_response_offsets_ms"])
        metrics["state_age_at_cycle_start_summary_ms"] = summarize(
            metrics["state_age_at_cycle_start_ms"])
        metrics["state_age_at_cycle_completion_summary_ms"] = summarize(
            state_age_at_completion)
        metrics["timing_units_ms"] = (
            "request span, complete cycle duration, cycle-start interval, "
            "request/response offsets, state age and response intervals")
        intervals = [
            (later - earlier).total_seconds() * 1000
            for earlier, later in zip(state_response_times,
                                      state_response_times[1:])]
        metrics["state_response_interval_summary_ms"] = summarize(intervals)
        metrics["latency_summary"] = {
            name: summarize(values)
            for name, values in metrics["latency_ms"].items()}
        metrics["transport_interface_call_count"] = len(recorder.calls)
        metrics["maximum_scheduled_block_count"] = (
            metrics["cycles_completed"] * len(plan))
        metrics["interface_retry_count"] = max(
            0, metrics["transport_interface_call_count"] -
            metrics["maximum_scheduled_block_count"])
        metrics["unused_scheduled_capacity"] = max(
            0, metrics["maximum_scheduled_block_count"] -
            metrics["transport_interface_call_count"])
        metrics["wire_request_count_verified"] = False
        metrics["wire_request_count_note"] = (
            "transport-interface calls only; internal transport retries are "
            "not instrumented and are not claimed as wire-level requests")
        for key in ("estimated_duration_s", "available_margin_s",
                    "metadata_reserve_applied_s", "failure_penalty_s",
                    "state_age_s"):
            metrics["scheduler"][key + "_summary"] = summarize(
                metrics["scheduler"].pop(key))
        metrics["unexpected_requests"] = [
            {"address": f"0x{address:04X}", "count": count}
            for address, count in unexpected]
        metrics["terminated_reason"] = terminated["reason"]
    finally:
        store.close()
    # ``_last_start`` is an internal accumulator, not part of the export.
    metrics.pop("_last_start", None)
    return metrics


def default_acceptance_path(suffix, mode):
    return Path(tempfile.gettempdir()) / f"ari-sofar-state-acceptance-{mode}.{suffix}"


def resolve_acceptance_database(value, mode, operational):
    """Keep acceptance evidence separate from the operational database."""
    path = Path(value or default_acceptance_path("sqlite", mode)).resolve()
    if path == Path(operational).resolve():
        raise ValueError("Acceptance database must be separate from the operational database")
    return path


def build_report(mode, catalogue, database, cycles, devices, results,
                 started_at, completed_at, terminated_reason=None):
    return {
        "acceptance_version": ACCEPTANCE_VERSION,
        "mode": mode,
        "catalogue": {"id": catalogue.id, "version": catalogue.version},
        "approved_plan": [
            {"name": name, "address": f"0x{address:04X}", "count": count}
            for name, address, count in expected_plan(mode)],
        "database": str(database),
        "cycle_limit": cycles,
        "metadata_discovery": "disabled",
        "ownership": "exclusive_confirmed",
        "started_at": started_at,
        "completed_at": completed_at,
        "terminated_reason": terminated_reason,
        "devices": {device.id: result for device, result in zip(devices, results)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--mode", choices=sorted(MODES), required=True)
    parser.add_argument("--cycles", type=int, default=MAX_CYCLES)
    parser.add_argument("--database", help="separate acceptance SQLite database")
    parser.add_argument("--output", help="machine-readable acceptance JSON")
    parser.add_argument("--socket-timeout", type=float, default=5.0)
    parser.add_argument("--max-consecutive-failures", type=int, default=3)
    parser.add_argument("--confirm-exclusive-ownership", action="store_true",
                        required=True)
    args = parser.parse_args()
    if not args.confirm_exclusive_ownership or not 1 <= args.cycles <= MAX_CYCLES:
        parser.error(f"Confirm exclusive ownership and choose 1..{MAX_CYCLES} cycles")
    if args.mode == "integrated" and args.cycles > MAX_INTEGRATED_CYCLES:
        parser.error(f"Integrated acceptance is limited to {MAX_INTEGRATED_CYCLES} cycles")
    if not 1 <= args.max_consecutive_failures <= 10:
        parser.error("Choose 1..10 consecutive failures")
    if not 1 <= args.socket_timeout <= 30:
        parser.error("Choose a socket timeout of 1..30 seconds")
    settings = load_settings(args.config)
    devices = [device for device in settings.devices
               if device.enabled and device.address != "SET_LOCALLY"]
    if len(devices) != 2 or settings.invalid_devices:
        parser.error("Expected exactly two independent valid devices")
    catalogue = load_catalogue(MODES[args.mode]["catalogue"])
    try:
        plan = validate_catalogue(args.mode, catalogue)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        validate_interface_budget(
            args.cycles, plan, len(devices),
            limit=(MAX_INTERFACE_CALLS if args.mode != "integrated"
                   else MAX_INTEGRATED_INTERFACE_CALLS))
    except ValueError as exc:
        parser.error(str(exc))
    try:
        database = resolve_acceptance_database(
            args.database, args.mode, settings.database)
    except ValueError as exc:
        parser.error(str(exc))
    output = Path(args.output or
                  default_acceptance_path("json", args.mode)).resolve()
    print(f"mode={args.mode} catalogue={catalogue.id}/{catalogue.version}")
    print("approved plan: " + ", ".join(
        f"0x{address:04X}/{count}" for _, address, count in plan))
    print(f"database={database}")
    print("metadata discovery: disabled; one authoritative worker per device")

    started_at = datetime.now(timezone.utc).isoformat()
    results = []

    if args.mode in ("adaptive", "integrated"):
        try:
            adaptive_margins = {
                device.id: adaptive_margin_for(device.id)
                for device in devices}
        except ValueError as exc:
            parser.error(str(exc))
    else:
        adaptive_margins = {device.id: None for device in devices}

    def run(device):
        return run_device(
            device, catalogue, database, args.mode, args.cycles,
            transport_factory=lambda item: _transport(item, args.socket_timeout),
            max_consecutive_failures=args.max_consecutive_failures,
            adaptive_margin=adaptive_margins[device.id])

    try:
        with ServiceOwnership(devices):
            # Initialise/migrate the separate acceptance database once before
            # the two device workers open it; never touch the operational DB.
            initialise = Store(database)
            initialise.close()
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(run, devices))
    except KeyboardInterrupt:
        results = [empty_metrics(device.id, args.mode, catalogue, plan)
                   for device in devices]
        for result in results:
            result["terminated_reason"] = "interrupted"
    report = build_report(args.mode, catalogue, database, args.cycles, devices,
                          results, started_at,
                          datetime.now(timezone.utc).isoformat())
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"output": str(output),
                      "devices": {device.id: {
                          "cycles_completed": result["cycles_completed"],
                          "overruns": result["overruns"],
                          "state_success": result["state"]["success"],
                          "terminated_reason": result["terminated_reason"]}
                          for device, result in zip(devices, results)}},
                     indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
