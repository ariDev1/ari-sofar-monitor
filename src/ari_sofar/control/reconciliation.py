"""Command readback/reconciliation and timeout-safety simulation.

Lifecycle stages are kept distinct: prepared, validated, authorized,
transmitted, Modbus response received, register readback matched, operating
state confirmed and physical response observed.  A timeout is treated as
unknown execution outcome and is never retried blindly.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

from ari_sofar.ems.models import iso_now
from ari_sofar.ems.simulator import decode_i32, decode_passive_setpoints
from ari_sofar.control.models import CommandType
from ari_sofar.control.simulated_transport import SimulatedReadError

LIFECYCLE_STAGES = (
    "command_prepared", "command_validated", "command_authorized",
    "command_transmitted", "modbus_response_received",
    "register_readback_matched", "operating_state_confirmed",
    "physical_response_observed",
)


class SimulatedCommandExecutor:
    def __init__(self, device, *, max_readback_polls: int = 3):
        self.device = device
        self.max_readback_polls = int(max_readback_polls)

    @staticmethod
    def _expected_values(plan) -> tuple[list[int], dict[str, Any]]:
        words = list(plan.raw_encoded_words)
        width = plan.register_width
        if width == 1:
            if plan.register_address == 0x1110:
                return words, {"energy_storage_mode": words[0]}
            return words, {"u16": words[0]}
        if width == 2:
            if plan.command_type in (
                    CommandType.PREPARE_WATCHDOG_CONFIGURATION.value,
                    CommandType.PREPARE_FALLBACK_CONFIGURATION.value):
                return words, {"timeout_s": words[0], "timeout_action": words[1]}
            field = {0x1187: "gdes_w", 0x1189: "blo_w", 0x118B: "bup_w"}.get(
                plan.register_address)
            if field:
                return words, {field: decode_i32(words)}
            return words, {"i32": decode_i32(words)}
        if width == 6:
            return words, decode_passive_setpoints(words)
        if width == 4:
            return words, {"words": words}
        raise ValueError("Unsupported plan width for reconciliation")

    @staticmethod
    def _observed_values(plan, words: list[int]) -> dict[str, Any]:
        width = plan.register_width
        if len(words) != width:
            return {"raw_words": list(words), "wrong_word_count": True}
        if width == 1:
            if plan.register_address == 0x1110:
                return {"energy_storage_mode": words[0]}
            return {"u16": words[0]}
        if width == 2:
            if plan.command_type in (
                    CommandType.PREPARE_WATCHDOG_CONFIGURATION.value,
                    CommandType.PREPARE_FALLBACK_CONFIGURATION.value):
                return {"timeout_s": words[0], "timeout_action": words[1]}
            field = {0x1187: "gdes_w", 0x1189: "blo_w", 0x118B: "bup_w"}.get(
                plan.register_address)
            if field:
                return {field: decode_i32(words)}
            return {"i32": decode_i32(words)}
        if width == 6:
            return decode_passive_setpoints(words)
        return {"words": list(words)}

    @staticmethod
    def _readback_matches(plan, observed: dict[str, Any]) -> bool:
        proposed = plan.proposed_value
        if not isinstance(proposed, Mapping):
            return observed == plan.expected_readback
        for key, expected in proposed.items():
            if key not in observed:
                return False
            if observed.get(key) != expected:
                return False
        return True

    def execute(self, plan, *, authorized: bool = True,
                state_probe: Callable[[], Mapping[str, Any] | None] | None = None,
                physical_feedback_probe: Callable[[], Mapping[str, Any] | None] | None = None
                ) -> dict[str, Any]:
        stages = {name: False for name in LIFECYCLE_STAGES}
        result: dict[str, Any] = {
            "command_id": plan.command_id, "command_type": plan.command_type,
            "device_id": plan.device_id, "timestamp": iso_now(),
            "stages": stages, "status": "not_started",
            "simulated_only": True, "physical_transmission": False,
            "retry_performed": False, "blind_retry_prohibited": True,
            "timeout_outcome_unknown": False, "notes": [],
        }
        stages["command_prepared"] = True
        try:
            expected_words, expected_values = self._expected_values(plan)
            if expected_words != list(plan.raw_encoded_words) or \
                    len(expected_words) != plan.register_width:
                raise ValueError("encoded words do not match plan width")
            stages["command_validated"] = True
        except Exception as exc:
            result.update(status="invalid_plan", error=str(exc))
            return result
        stages["command_authorized"] = bool(authorized)
        if not authorized:
            result.update(status="authorization_required")
            return result
        transaction = self.device.apply_simulated_write(
            address=plan.register_address, words=expected_words,
            function_code=plan.function_code, plan=plan)
        result["simulation_transaction"] = dict(transaction)
        if transaction.get("physical_transmission"):
            result.update(status="rejected_physical_transmission")
            return result
        outcome = transaction.get("outcome")
        if outcome in ("timeout_unknown_execution", "communication_lost"):
            result.update(status="timeout_unknown_execution_outcome",
                          timeout_outcome_unknown=True)
            result["notes"].append(
                "No automatic retry: write may or may not have executed; operator reconciliation required")
            return result
        if outcome == "modbus_exception":
            stages["modbus_response_received"] = True
            result.update(status="modbus_exception",
                          exception_code=transaction.get("exception_code"),
                          exception_text=transaction.get("exception_text"))
            return result
        if outcome == "malformed_response":
            stages["modbus_response_received"] = True
            result.update(status="malformed_response",
                          response_words=transaction.get("response_words"))
            return result
        if outcome != "accepted":
            result.update(status="simulated_device_rejected",
                          reason=transaction.get("reason"))
            return result
        stages["command_transmitted"] = True
        # Poll readback to model delayed register updates; no write retries.
        observed = None
        words = None
        for _attempt in range(max(1, self.max_readback_polls)):
            try:
                words = self.device.read_words(plan.register_address,
                                               plan.register_width)
            except SimulatedReadError as exc:
                result.update(status="communication_lost", error=str(exc))
                return result
            observed = self._observed_values(plan, words)
            if self._readback_matches(plan, observed):
                break
        stages["modbus_response_received"] = True
        result["expected_readback"] = {"raw_words": expected_words,
                                       "decoded": expected_values}
        result["observed_readback"] = {"raw_words": words, "decoded": observed}
        if not observed or not self._readback_matches(plan, observed):
            result.update(status="readback_mismatch",
                          mismatch_fields=[
                              key for key, expected in (plan.proposed_value or {}).items()
                              if observed is None or observed.get(key) != expected] if isinstance(
                                  plan.proposed_value, Mapping) else [])
            return result
        stages["register_readback_matched"] = True
        # Independent operating-state/measurement feedback, never inferred from
        # the register write acknowledgement.
        state_evidence = state_probe() if state_probe is not None else None
        state_confirmed = False
        if isinstance(state_evidence, Mapping):
            state_confirmed = bool(state_evidence.get(
                "operating_state_confirmed",
                state_evidence.get("confirmed", False)))
            result["state_evidence"] = dict(state_evidence)
            if state_evidence.get("unexpected_mode") or state_evidence.get("unexpected_state"):
                result.update(status="unexpected_operating_state")
                return result
        elif state_evidence is True:
            state_confirmed = True
        if not state_confirmed:
            result.update(status="state_not_confirmed",
                          notes=result["notes"] + [
                              "Matching readback is not proof of correct operating state"])
            return result
        stages["operating_state_confirmed"] = True
        feedback = physical_feedback_probe() if physical_feedback_probe is not None else None
        if isinstance(feedback, Mapping):
            result["physical_feedback"] = dict(feedback)
            if feedback.get("consistent") is False:
                stages["physical_response_observed"] = False
                result.update(status="inconsistent_physical_measurements")
                return result
            if feedback.get("observed"):
                stages["physical_response_observed"] = True
                result["physical_feedback_simulated"] = True
        elif feedback is True:
            stages["physical_response_observed"] = True
            result["physical_feedback_simulated"] = True
        result.update(status="simulated_verified")
        result["notes"].append(
            "Simulated acknowledgement/readback/state confirmation does not "
            "guarantee the inverter physically achieves the requested power target")
        return result
