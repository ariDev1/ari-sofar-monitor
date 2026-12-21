"""In-memory supervised regulation service for advisory closed-loop preparation.

The service periodically (or on demand) evaluates the read-only production
measurement frame plus the configured independent Emonio source and keeps
bounded evaluation/transfer history.  It has no transport, gateway client or
authorization writer; it never calls review/apply/restore and never transmits a
physical command.  Only an operator-initiated transfer endpoint may copy an
eligible proposal into the existing guarded control session's proposed values,
where the normal explicit review/apply/readback/restoration workflow remains
mandatory.
"""
from __future__ import annotations

from collections import deque
import threading
import time
from typing import Any, Mapping

from .adapter import ProductionMeasurementAdapter
from .emonio import build_emonio_source
from .models import iso_now
from .regulation import (
    REGULATION_BLOCKERS, REGULATION_CONTRACT, SupervisedRegulationConfig,
    SupervisedRegulationEngine,
)

SUPERVISION_SERVICE_CONTRACT = "ems_supervised_regulation_service_v1"
CLOSED_LOOP_CONTRACT = "ems_supervised_closed_loop_v1"


def _disabled_result(reg_config: SupervisedRegulationConfig | None) -> dict[str, Any]:
    return {
        "contract": REGULATION_CONTRACT,
        "supervised": True,
        "configured_enabled": bool(reg_config is not None and reg_config.enabled),
        "enabled": False,
        "mode": getattr(reg_config, "mode", "proposal_only"),
        "status": "disabled",
        "blockers": ["regulation_disabled"],
        "proposal": None,
        "physical_transmission": False,
        "physical_write_capability": False,
        "requires_existing_control_authorization": True,
        "control_path": ("existing_authorized_interactive_control_"
                         "review_apply_restore"),
        "generated_at": iso_now(),
    }


class SupervisedRegulationService:
    """Persistent in-memory advisory evaluator and transfer audit for one runtime."""

    def __init__(self, runtime, *, clock=time.monotonic):
        self.runtime = runtime
        self.clock = clock
        self._lock = threading.RLock()
        self._engines: dict[str, SupervisedRegulationEngine] = {}
        self._histories: dict[str, deque[dict[str, Any]]] = {}
        self._sequences: dict[str, int] = {}
        self._results: dict[str, dict[str, Any]] = {}
        self._transfers: dict[str, list[dict[str, Any]]] = {}
        self.last_emonio_metadata: dict[str, Any] | None = None

    def _config(self):
        return getattr(self.runtime, "ems_config", None)

    def _read_emonio(self, emonio_config, now: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        if emonio_config is None or not getattr(emonio_config, "enabled", False):
            return {}, None
        try:
            source = build_emonio_source(emonio_config)
            result = source.read(now=now)
        except Exception as exc:  # noqa: BLE001 - explicit blocker evidence
            metadata = {
                "source": "emonio_viewer_live_api",
                "status": "viewer_error",
                "fresh": False,
                "error": f"{type(exc).__name__}: {exc}",
                "independent_measurement_source": True,
                "not_sofare_measurement": True,
            }
            with self._lock:
                self.last_emonio_metadata = dict(metadata)
            return {}, metadata
        metadata = dict(result.get("metadata") or result.get("status") or {})
        with self._lock:
            self.last_emonio_metadata = dict(metadata)
        history = getattr(self.runtime, "emonio_live_history", None)
        if history is not None:
            try:
                history.record(result, recorded_at=now)
            except Exception:
                pass
        channels = result.get("channels") if isinstance(result.get("channels"), Mapping) else {}
        return dict(channels or {}), metadata

    def _build_frame(self, device, *, now: str, emonio_channels: Mapping[str, Any],
                     emonio_metadata: Mapping[str, Any] | None):
        config = self._config()
        options = config.validation.validation_options() if config is not None else {}
        adapter = ProductionMeasurementAdapter(self.runtime.queries)
        frame = adapter.frame_for_device(
            device, now=now, extras=emonio_channels or None,
            validation_options=options)
        if emonio_metadata is not None:
            frame.metadata["independent_emonio"] = dict(emonio_metadata)
            frame.capabilities["independent_emonio"] = {
                "available": emonio_metadata.get("status") == "available",
                "fresh": bool(emonio_metadata.get("fresh")),
                "status": emonio_metadata.get("status"),
                "source": emonio_metadata.get("source"),
                "source_type": emonio_metadata.get("source_type"),
                "not_sofare_measurement": True,
                "record_timestamp": emonio_metadata.get("record_timestamp"),
                "age_s": emonio_metadata.get("age_s"),
            }
        return frame

    def evaluate_device(self, device, *, now: str | None = None,
                        timestamp: str | None = None,
                        now_monotonic: float | None = None) -> dict[str, Any]:
        config = self._config()
        reg_config = getattr(config, "regulation", None) if config is not None else None
        emonio_config = getattr(config, "emonio", None) if config is not None else None
        if reg_config is None or not reg_config.enabled:
            result = _disabled_result(reg_config)
            result["closed_loop"] = self._closed_loop_payload(
                device.id, result, reg_config)
            with self._lock:
                self._results[device.id] = result
            return result
        reference = now or iso_now()
        emonio_channels, emonio_metadata = self._read_emonio(
            emonio_config, reference)
        try:
            frame = self._build_frame(
                device, now=reference, emonio_channels=emonio_channels,
                emonio_metadata=emonio_metadata)
        except Exception as exc:  # noqa: BLE001 - inspection reports blocker
            result = {
                "contract": REGULATION_CONTRACT,
                "supervised": True,
                "configured_enabled": True,
                "enabled": True,
                "mode": reg_config.mode,
                "status": "blocked",
                "blockers": ["frame_unusable"],
                "proposal": None,
                "physical_transmission": False,
                "physical_write_capability": False,
                "requires_existing_control_authorization": True,
                "control_path": ("existing_authorized_interactive_control_"
                                 "review_apply_restore"),
                "generated_at": timestamp or reference,
                "frame_cycle_id": None,
                "evaluation_error": f"{type(exc).__name__}: {exc}",
                "independent_emonio": {
                    "available": bool(emonio_metadata and
                                      emonio_metadata.get("status") == "available"),
                    "fresh": bool(emonio_metadata and
                                  emonio_metadata.get("fresh")),
                    "total_active_power_w": None,
                    "difference_emonio_minus_sofar_pcc_w": None,
                },
            }
            with self._lock:
                sequence = self._sequences.get(device.id, 0) + 1
                self._sequences[device.id] = sequence
                result["evaluation_sequence"] = sequence
                self._append_history(device.id, result)
                result["closed_loop"] = self._closed_loop_payload(
                    device.id, result, reg_config, sequence=sequence)
                self._results[device.id] = result
            return result
        with self._lock:
            engine = self._engines.get(device.id)
            if engine is None or engine.config != reg_config:
                engine = SupervisedRegulationEngine(reg_config)
                self._engines[device.id] = engine
            result = engine.evaluate(
                frame, limits=config.limits.to_dict(),
                now_monotonic=(now_monotonic if now_monotonic is not None
                               else self.clock()),
                timestamp=timestamp or frame.reference_time)
            result = dict(result)
            sequence = self._sequences.get(device.id, 0) + 1
            self._sequences[device.id] = sequence
            result["evaluation_sequence"] = sequence
            self._append_history(device.id, result)
            result["closed_loop"] = self._closed_loop_payload(
                device.id, result, reg_config, sequence=sequence)
            self._results[device.id] = result
            return result

    def _closed_loop_payload(self, device_id: str, result: Mapping[str, Any],
                             reg_config: SupervisedRegulationConfig | None,
                             *, sequence: int | None = None) -> dict[str, Any]:
        with self._lock:
            history = self._histories.get(device_id) or deque()
            transfers = list(self._transfers.get(device_id) or [])
            seq = sequence if sequence is not None else self._sequences.get(device_id, 0)
        proposal = result.get("proposal") if isinstance(result, Mapping) else None
        return {
            "contract": CLOSED_LOOP_CONTRACT,
            "mode": getattr(reg_config, "mode", "proposal_only"),
            "automatic_physical_execution": False,
            "requires_operator_transfer": True,
            "requires_existing_control_authorization": True,
            "uses_existing_commissioned_commands": True,
            "supported_existing_scopes": ["energy_storage_mode", "passive_schedule"],
            "evaluation_sequence": seq,
            "evaluation_history_count": len(history),
            "last_evaluation_status": result.get("status") if isinstance(result, Mapping) else None,
            "last_proposal_change_requested": bool(
                isinstance(proposal, Mapping) and proposal.get("change_requested")),
            "transfer_count": len(transfers),
            "last_transfer": transfers[-1] if transfers else None,
            "evaluation_interval_s": getattr(reg_config, "evaluation_interval_s", 2.0),
            "abort_or_block_conditions": sorted(
                set(REGULATION_BLOCKERS) | {"unsupported_regulation_mode"}),
            "fault_or_watchdog_preflight_required": True,
        }

    def _append_history(self, device_id: str, result: Mapping[str, Any]) -> None:
        history = self._histories.setdefault(device_id, deque(maxlen=240))
        proposal = result.get("proposal") if isinstance(result.get("proposal"), Mapping) else None
        history.append({
            "sequence": result.get("evaluation_sequence"),
            "evaluated_at": result.get("generated_at"),
            "status": result.get("status"),
            "blockers": list(result.get("blockers") or ()),
            "frame_cycle_id": result.get("frame_cycle_id"),
            "current_pcc_w": result.get("current_pcc_w"),
            "proposal": dict(proposal) if proposal is not None else None,
            "independent_emonio": (dict(result.get("independent_emonio") or {})
                                   if isinstance(result.get("independent_emonio"), Mapping)
                                   else None),
            "physical_transmission": False,
        })

    def record_transfer(self, device_id: str, evaluation: Mapping[str, Any],
                        control_result: Mapping[str, Any], *, success: bool) -> dict[str, Any]:
        proposal = evaluation.get("proposal") if isinstance(evaluation.get("proposal"), Mapping) else {}
        body = (evaluation.get("control_proposal_body") or {})
        record = {
            "transferred_at": iso_now(),
            "success": bool(success),
            "evaluation_sequence": evaluation.get("evaluation_sequence"),
            "request_status": control_result.get("request_status"),
            "error_category": control_result.get("error_category"),
            "error_message": control_result.get("error_message"),
            "proposal": dict(proposal),
            "values": dict(body.get("values") or {}) if isinstance(body, Mapping) else {},
            "physical_transmission": False,
            "requires_review_apply": True,
        }
        with self._lock:
            transfers = self._transfers.setdefault(device_id, [])
            transfers.append(record)
            if len(transfers) > 64:
                del transfers[:-64]
        return record

    def last_result(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            result = self._results.get(device_id)
            return dict(result) if result is not None else None

    def status_payload(self, device_id: str) -> dict[str, Any]:
        config = self._config()
        reg_config = getattr(config, "regulation", None) if config is not None else None
        with self._lock:
            history = list(self._histories.get(device_id) or ())
            transfers = list(self._transfers.get(device_id) or ())
            last = self._results.get(device_id)
            last = dict(last) if last is not None else None
            last_emonio = (dict(self.last_emonio_metadata)
                           if isinstance(self.last_emonio_metadata, Mapping) else None)
            sequence = self._sequences.get(device_id, 0)
        return {
            "contract": SUPERVISION_SERVICE_CONTRACT,
            "automatic_physical_execution": False,
            "requires_operator_transfer": True,
            "requires_existing_control_authorization": True,
            "enabled": bool(reg_config is not None and reg_config.enabled),
            "mode": getattr(reg_config, "mode", "proposal_only"),
            "config": reg_config.to_dict() if reg_config is not None else None,
            "evaluation_count": sequence,
            "evaluation_interval_s": getattr(reg_config, "evaluation_interval_s", 2.0),
            "last_evaluation": last,
            "evaluation_history": history[-20:],
            "transfer_count": len(transfers),
            "last_transfer": transfers[-1] if transfers else None,
            "last_emonio_status": last_emonio,
            "physical_transmission": False,
            "physical_write_capability": False,
        }


__all__ = [
    "SUPERVISION_SERVICE_CONTRACT", "CLOSED_LOOP_CONTRACT",
    "SupervisedRegulationService",
]
