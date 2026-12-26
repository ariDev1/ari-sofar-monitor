"""Historical measurement replay from the production database (read-only)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
from typing import Any

from ..capability import annotate_ac_measurements
from ..evidence import MEASUREMENT_COLUMNS, _measurement
from ..storage_support import (
    ReadOnlySqliteUnavailable, open_sqlite_readonly,
)
from .analysis import build_frame
from .config import EmsConfig, validate_ems_database_separation, validate_ems_devices
from .models import MeasurementFrame, iso_now, parse_timestamp
from .normalize import compute_pv_total
from .simulator import SimulatedPassiveController
from .store import EmsResearchStore, unregister_active_session
from .strategies import StrategyEngine


def _readonly_connect(path: str | Path):
    return open_sqlite_readonly(
        Path(path), timeout=10, row_factory=sqlite3.Row,
        busy_timeout_ms=10000)


def frames_from_production(readonly_db: Path, device, *, start: str, end: str,
                           validation_options: dict[str, Any],
                           max_frames: int = 10000) -> tuple[list[MeasurementFrame], list[str]]:
    """Build normalized frames from stored cycles without modifying the DB."""
    limitations: list[str] = []
    try:
        db = _readonly_connect(readonly_db)
    except ReadOnlySqliteUnavailable as exc:
        return [], [f"production_database_unavailable:{exc.reason}"]
    try:
        rows = db.execute(
            """SELECT * FROM cycles
               WHERE device_id=? AND completed_at IS NOT NULL
                 AND communication_outcome != 'paused'
                 AND started_at<=? AND COALESCE(completed_at,started_at)>=?
               ORDER BY started_at, cycle_id LIMIT ?""",
            (device.id, end, start, max_frames + 1)).fetchall()
        if len(rows) > max_frames:
            limitations.append(f"frame_limit_truncated_at_{max_frames}")
            rows = rows[:max_frames]
        frames = []
        for cycle in rows:
            cycle_dict = dict(cycle)
            measurements = [_measurement(row) for row in db.execute(
                f"""SELECT {MEASUREMENT_COLUMNS}
                    FROM measurements m INDEXED BY measurements_cycle
                    LEFT JOIN blocks b ON b.block_id=m.block_id
                    JOIN cycles c ON c.cycle_id=m.cycle_id
                    WHERE m.device_id=? AND m.cycle_id=?
                    ORDER BY m.measurement_id""",
                (device.id, cycle_dict["cycle_id"]))]
            annotate_ac_measurements(db, measurements)
            blocks = [dict(row) for row in db.execute(
                """SELECT name,outcome FROM blocks
                   WHERE device_id=? AND cycle_id=? ORDER BY block_id""",
                (device.id, cycle_dict["cycle_id"]))]
            channels: dict[str, dict[str, Any]] = {}
            for measurement in measurements:
                name = measurement.get("name")
                if not name:
                    continue
                quality = "valid"
                if measurement.get("capability_status") == "unsupported":
                    quality = "unsupported"
                elif measurement.get("value") is None:
                    quality = "invalid"
                channels[name] = {
                    "value": measurement.get("value"),
                    "unit": measurement.get("unit"),
                    "observed_at": measurement.get("response_received_at"),
                    "cycle_id": cycle_dict["cycle_id"],
                    "measurement_id": measurement.get("measurement_id"),
                    "block_id": measurement.get("block_id"),
                    "quality": quality,
                    "capability_status": measurement.get("capability_status"),
                    "source": "production_measurement_history",
                    "raw_address": measurement.get("raw_address"),
                    "raw_words": measurement.get("raw_words"),
                    "catalogue_id": measurement.get("catalogue_id"),
                    "catalogue_version": measurement.get("catalogue_version"),
                    "semantic_status": measurement.get("semantic_status"),
                    "validation_status": measurement.get("validation_status"),
                    "sign_status": measurement.get("sign_status"),
                }
            pv_total = compute_pv_total(channels)
            if pv_total is not None:
                channels["pv_interface_combined_power"] = pv_total
            reference = (cycle_dict.get("completed_at") or
                         max((item.get("response_received_at") or ""
                              for item in measurements), default="") or
                         cycle_dict.get("started_at"))
            essential = [block for block in blocks
                         if block.get("name") in ("ac", "pv", "battery")]
            complete = bool(essential) and all(
                block.get("outcome") == "success" for block in essential)
            metadata = {
                "production_database_read_only": True,
                "cycle_complete": complete,
                "cycle_communication_outcome": cycle_dict.get("communication_outcome"),
                "block_outcomes": {block["name"]: block["outcome"]
                                   for block in blocks},
                "device_model": getattr(device, "model", ""),
                "device_firmware": getattr(device, "firmware", ""),
                "catalogue": getattr(device, "catalogue", ""),
                "replay_source_cycle_id": cycle_dict["cycle_id"],
            }
            capabilities = {
                "catalogue": getattr(device, "catalogue", ""),
                "device_model": getattr(device, "model", ""),
                "device_firmware": getattr(device, "firmware", ""),
            }
            frames.append(build_frame(
                device_id=device.id, device_name=device.name,
                source="production_measurements",
                channels=channels, cycle_id=cycle_dict["cycle_id"],
                cycle_started_at=cycle_dict.get("started_at"),
                cycle_completed_at=cycle_dict.get("completed_at"),
                reference_time=reference, generated_at=reference,
                metadata=metadata, capabilities=capabilities,
                validation_options=validation_options))
    finally:
        db.close()
    return frames, limitations


def run_replay(production_database: str | Path, ems_database: str | Path,
               config: EmsConfig, devices: list[Any], *, start: str,
               end: str, strategy_ids: dict[str, list[str]] | None = None,
               annotations: list[dict[str, Any]] | None = None,
               max_frames_per_device: int = 10000,
               noise_threshold_w: float = 10.0) -> dict[str, Any]:
    """Replay historical measurements through strategies/constraints/simulator."""
    if parse_timestamp(start) is None or parse_timestamp(end) is None:
        raise ValueError("Replay start/end require timezone-qualified ISO-8601")
    if parse_timestamp(start) > parse_timestamp(end):
        raise ValueError("Replay start must not exceed end")
    validate_ems_database_separation(config, production_database)
    validate_ems_devices(config, [device.id for device in devices])
    if Path(production_database).resolve() == Path(ems_database).resolve():
        raise ValueError("EMS research database must be separate from production database")
    if not Path(production_database).is_file():
        raise FileNotFoundError("Production measurement database does not exist")
    device_by_id = {device.id: device for device in devices}
    selected_devices = [device_id for device_id, device_config in config.devices.items()
                        if device_id in device_by_id and device_config.enabled]
    if strategy_ids is not None:
        unknown = sorted(set(strategy_ids) - set(device_by_id))
        if unknown:
            raise ValueError("Unknown replay device(s): " + ", ".join(unknown))
        selected_devices = [device_id for device_id in selected_devices
                            if device_id in strategy_ids]
    if not selected_devices:
        raise ValueError("No enabled configured device selected for replay")
    engine = StrategyEngine()
    store = EmsResearchStore(ems_database)
    started_at = iso_now()
    session_id = store.begin_session(
        kind="replay", mode="offline_replay",
        devices=[{"device_id": device_id,
                  "device_name": device_by_id[device_id].name,
                  "identity": {"model": getattr(device_by_id[device_id], "model", ""),
                               "firmware": getattr(device_by_id[device_id], "firmware", ""),
                               "catalogue": getattr(device_by_id[device_id], "catalogue", "")}}
                 for device_id in selected_devices],
        config={
            "enabled": config.enabled, "mode": config.effective_mode,
            "decision_interval_s": config.decision_interval_s,
            "limits": config.limits_for_output(),
            "validation": config.validation_for_output(),
            "strategies": {device_id: (strategy_ids.get(device_id)
                                       if strategy_ids else
                                       list(config.devices[device_id].strategies))
                           for device_id in selected_devices},
            "start": start, "end": end,
            "noise_threshold_w": noise_threshold_w,
            "shadow_only": True, "physical_control": False,
        },
        source_label="production_measurements",
        started_at=started_at,
        notes="Offline historical replay read-only; no physical commands",
        claim_ownership=True)
    summary: dict[str, Any] = {
        "session_id": session_id, "kind": "replay",
        "mode": "offline_replay", "shadow_only": True,
        "physical_control": False, "start": start, "end": end,
        "devices": {}, "limitations": [],
        "computational_ms": 0.0, "frame_count": 0,
        "decision_count": 0, "simulation_count": 0,
    }
    total_compute = 0.0
    total_frames = 0
    total_decisions = 0
    total_simulations = 0
    try:
        for device_id in selected_devices:
            device = device_by_id[device_id]
            device_started = time.perf_counter()
            frames, frame_limitations = frames_from_production(
                Path(production_database), device, start=start, end=end,
                validation_options=config.validation.validation_options(),
                max_frames=max_frames_per_device)
            device_summary = {
                "device_id": device_id, "frame_count": 0,
                "decision_count": 0, "simulation_count": 0,
                "constraint_adjusted_count": 0, "rejected_count": 0,
                "unavailable_or_analysis_only_count": 0,
                "strategy_counts": {}, "limitations": list(frame_limitations),
                "computational_ms": 0.0,
            }
            if not frames:
                device_summary["limitations"].append("insufficient_historical_measurements")
                summary["limitations"].append(
                    f"device_{device_id}_has_no_completed_cycles_in_range")
            chosen = (strategy_ids.get(device_id) if strategy_ids is not None else
                      list(config.devices[device_id].strategies))
            previous_states: dict[str, dict[str, Any]] = {}
            simulator = SimulatedPassiveController(passive_mode_supported=True)
            for frame in frames:
                started = time.perf_counter()
                validated_list, next_states = engine.run(
                    frame, chosen, config.limits,
                    {sid: config.strategy_config(sid) for sid in chosen},
                    previous_states=previous_states,
                    timestamp=frame.reference_time, measure_timing=True)
                previous_states.update(next_states)
                elapsed = (time.perf_counter() - started) * 1000.0
                frame_id = store.add_frame(session_id, frame,
                                           computational_ms=round(elapsed, 4))
                device_summary["frame_count"] += 1
                total_frames += 1
                for validated in validated_list:
                    simulation = None
                    if validated.effective_target is not None:
                        sim = simulator.apply(validated)
                        simulation = sim
                        total_simulations += 1
                        device_summary["simulation_count"] += 1
                    store.add_decision(session_id, frame_id, validated,
                                       simulation=simulation,
                                       created_at=frame.reference_time)
                    total_decisions += 1
                    device_summary["decision_count"] += 1
                    sid = validated.decision.strategy_id
                    device_summary["strategy_counts"][sid] = (
                        device_summary["strategy_counts"].get(sid, 0) + 1)
                    if validated.constraint.status == "constraint_adjusted":
                        device_summary["constraint_adjusted_count"] += 1
                    elif validated.constraint.status == "rejected":
                        device_summary["rejected_count"] += 1
                    elif validated.decision.validity_status in (
                            "unavailable", "analysis_only"):
                        device_summary["unavailable_or_analysis_only_count"] += 1
                device_summary["computational_ms"] += elapsed
            device_summary["computational_ms"] = round(device_summary["computational_ms"], 4)
            device_summary["average_frame_computational_ms"] = (
                round(device_summary["computational_ms"] / len(frames), 4)
                if frames else None)
            total_compute += (time.perf_counter() - device_started) * 1000.0
            summary["devices"][device_id] = device_summary
        for annotation in annotations or []:
            store.add_annotation(
                device_id=annotation["device_id"], label=annotation["label"],
                start_at=annotation["start_at"], end_at=annotation["end_at"],
                notes=annotation.get("notes", ""), session_id=session_id)
        summary["computational_ms"] = round(total_compute, 4)
        summary["frame_count"] = total_frames
        summary["decision_count"] = total_decisions
        summary["simulation_count"] = total_simulations
        status = "partial" if summary["limitations"] else "completed"
        store.finish_session(session_id, status=status, summary=summary,
                             computational_ms=summary["computational_ms"])
        summary["status"] = status
        return summary
    except BaseException:
        try:
            store.finish_session(session_id, status="interrupted",
                                 summary={"error": "replay interrupted"})
        except Exception:
            pass
        raise
    finally:
        unregister_active_session(store.path, session_id)
        store.close()
