"""Authoritative read-only EMS execution-readiness gate for automatic PCU.

The local acquisition owner must not perform automatic PCU selector switching
until the EMS controller publishes a fresh, verified ``active_regulation``
execution state that matches the currently held autonomous ownership lease.
An ownership lease alone (or a newly refreshed publication carrying an old
execution evaluation) is never sufficient.

This module is read-only by construction: the client performs only an
authenticated ``GET /v1/execution`` to the loopback controller status API and
has no command, configuration or register write capability.
"""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
import math
from pathlib import Path
import socket
import ssl
from typing import Any, Callable, Mapping

from ..gateway.security import TokenFileError, load_owner_only_token
from ..transport.channel import is_loopback_host

EXECUTION_CONTRACT = "ems_controller_execution_v1"
OPTIONAL_OPERATION_READINESS_CONTRACT = "ems_optional_operation_readiness_v1"
READINESS_BLOCKER_PREFIX = "ems_execution_readiness_not_confirmed:"
READINESS_UNAVAILABLE_PREFIX = "ems_execution_readiness_unavailable:"
ACTIVE_REGULATION_STATE = "active_regulation"
AUTONOMOUS_OWNERSHIP_MODE = "autonomous_control"
MAX_EXECUTION_RESPONSE_BYTES = 512 * 1024


class EmsReadinessError(RuntimeError):
    """Read-only EMS execution readiness client/configuration failure."""

    def __init__(self, message: str, *, category: str = "ems_readiness_error"):
        super().__init__(message)
        self.category = category


def _finite_number(value: Any, *, minimum: float = 0.0,
                   positive: bool = False) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if positive:
        return number if number > 0.0 else None
    return number if number >= minimum else None


def _present(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, (list, tuple, str)):
        return bool(value)
    return True


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _safe_text(value: Any, limit: int = 160) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().replace("\n", " ")[:limit]
    return cleaned or None


def evaluate_execution_readiness(
    document: Any,
    *,
    expected_owner_id: str,
    expected_generation: int | None,
    max_age_s: float = 30.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Strictly evaluate a controller ``/v1/execution`` document.

    Returns ``{"ready": bool, "blockers": [...], "details": {...}}``.  Every
    malformed, stale, transitional, mismatched or obligation-bearing state
    fails closed with an explicit blocker.  Normal restoration-obligation
    presence (``restoration_required`` / ``normal_restoration_obligation_present``)
    is allowed while ``active_regulation`` remains otherwise verified; recovery,
    restore failure and unresolved writes are always blocking.
    """
    blockers: list[str] = []
    details: dict[str, Any] = {
        "contract": document.get("contract") if isinstance(document, Mapping)
        else None,
        "expected_owner_id": expected_owner_id,
        "expected_generation": expected_generation,
        "max_age_s": max_age_s,
        "write_capability": False,
    }

    def block(reason: str) -> None:
        blocker = f"{READINESS_BLOCKER_PREFIX}{reason}"
        if blocker not in blockers:
            blockers.append(blocker)

    outer_max = _finite_number(max_age_s, positive=True)
    if outer_max is None:
        block("readiness_max_age_invalid")
        outer_max = 30.0
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)

    if not isinstance(expected_owner_id, str) or not expected_owner_id.strip():
        block("expected_owner_id_missing")
        expected_owner_id = ""
    if isinstance(expected_generation, bool) or \
            not isinstance(expected_generation, int) or expected_generation < 0:
        block("expected_generation_missing")
        expected_generation = None

    if not isinstance(document, Mapping):
        block("response_not_object")
        return {"ready": False, "blockers": blockers, "details": details}

    contract = document.get("contract")
    details["contract"] = contract
    if contract != EXECUTION_CONTRACT:
        block("execution_contract_mismatch")

    state = document.get("state")
    details["state"] = state
    if state != ACTIVE_REGULATION_STATE:
        block(f"state_not_active_regulation:{_safe_text(state) or 'unknown'}")

    active_regulation = document.get("active_regulation")
    details["active_regulation"] = active_regulation
    if active_regulation is not True:
        block("active_regulation_not_confirmed")

    # Top-level ownership/authorization must agree with the nested readiness
    # view and bind to the locally held autonomous lease.
    ownership = document.get("ownership")
    if not isinstance(ownership, Mapping):
        block("ownership_missing")
    else:
        if ownership.get("held") is not True:
            block("ownership_not_held")
        if ownership.get("mode") != AUTONOMOUS_OWNERSHIP_MODE:
            block("ownership_mode_mismatch")
        owner_id = ownership.get("owner_id")
        if not isinstance(owner_id, str) or owner_id != expected_owner_id:
            block("ownership_owner_id_mismatch")
        if "generation" in ownership:
            generation_value = ownership.get("generation")
            if isinstance(generation_value, bool) or \
                    not isinstance(generation_value, int) or \
                    generation_value != expected_generation:
                block("ownership_generation_mismatch")

    authorization = document.get("authorization")
    if not isinstance(authorization, Mapping):
        block("authorization_missing")
    elif authorization.get("valid") is not True:
        block("authorization_invalid")

    if _present(document.get("unresolved_write")):
        block("unresolved_write_present")
    if document.get("recovery_required") is True:
        block("recovery_required")
    if "recovery_required" in document and \
            not isinstance(document.get("recovery_required"), bool):
        block("recovery_required_invalid")
    if "restoration_required" in document and \
            not isinstance(document.get("restoration_required"), bool):
        block("restoration_required_invalid")
    if document.get("restoration_failed") is True:
        block("restoration_failed")
    if document.get("recovery_obligation_present") is True:
        block("recovery_obligation_present")

    optional = document.get("optional_operation_readiness")
    if not isinstance(optional, Mapping):
        block("optional_operation_readiness_missing")
    else:
        if optional.get("contract") != OPTIONAL_OPERATION_READINESS_CONTRACT:
            block("optional_operation_readiness_contract_mismatch")
        if optional.get("ready") is not True:
            block("optional_operation_readiness_not_ready")
        optional_blockers = optional.get("blockers")
        if not isinstance(optional_blockers, list):
            block("optional_operation_readiness_blockers_invalid")
        elif optional_blockers:
            names = ",".join(
                _safe_text(item, 80) or type(item).__name__
                for item in optional_blockers[:5])
            block(f"optional_operation_blockers_present:{names}")
        if optional.get("state") != ACTIVE_REGULATION_STATE:
            block("optional_operation_state_not_active_regulation")
        if optional.get("active_regulation") is not True:
            block("optional_operation_active_regulation_not_confirmed")
        if optional.get("regulation_confirmed") is not True:
            block("regulation_not_confirmed")
        if optional.get("authorization_valid") is not True:
            block("optional_authorization_invalid")
        if optional.get("ownership_held") is not True:
            block("optional_ownership_not_held")
        if optional.get("ownership_mode") != AUTONOMOUS_OWNERSHIP_MODE:
            block("optional_ownership_mode_mismatch")
        optional_owner = optional.get("owner_id")
        if not isinstance(optional_owner, str) or \
                optional_owner != expected_owner_id:
            block("optional_owner_id_mismatch")
        generation = optional.get("generation")
        if isinstance(generation, bool) or not isinstance(generation, int) or \
                generation < 0:
            block("generation_missing_or_invalid")
        elif expected_generation is None or generation != expected_generation:
            block("generation_mismatch")
        if _present(optional.get("unresolved_write")):
            block("optional_unresolved_write_present")
        if optional.get("recovery_obligation_present") is not False:
            block("recovery_obligation_present_or_unknown")
        if optional.get("restoration_failed") is not False:
            block("restoration_failed_or_unknown")
        if optional.get("normal_restoration_obligation_present") is not True:
            block("normal_restoration_obligation_missing_or_invalid")
        if document.get("restoration_required") is not True:
            block("restoration_required_not_confirmed")

        supervision = optional.get("supervision")
        supervision_age: float | None = None
        if not isinstance(supervision, Mapping):
            block("supervision_missing")
            supervision = {}
        else:
            if supervision.get("healthy") is not True:
                block("supervision_not_healthy")
            if supervision.get("fresh") is not True:
                block("supervision_not_fresh")
            supervision_age = _finite_number(
                supervision.get("age_s"), minimum=0.0)
            supervision_max = _finite_number(
                supervision.get("max_age_s"), positive=True)
            if supervision_age is None:
                block("supervision_age_missing_or_invalid")
            if supervision_max is None:
                block("supervision_max_age_missing_or_invalid")
            if supervision_age is not None and supervision_max is not None:
                if supervision_age > supervision_max:
                    block("supervision_age_exceeded")
            if supervision_age is not None and supervision_age > outer_max:
                block("supervision_age_exceeds_readiness_max")
            details["supervision"] = {
                "healthy": supervision.get("healthy"),
                "fresh": supervision.get("fresh"),
                "age_s": supervision.get("age_s"),
                "max_age_s": supervision.get("max_age_s"),
            }

        top_supervision_max = _finite_number(
            optional.get("supervision_max_age_s",
                         supervision.get("supervision_max_age_s")),
            positive=True)
        if top_supervision_max is None:
            block("supervision_max_age_missing_or_invalid")
        elif supervision_age is not None and \
                supervision_age > top_supervision_max:
            block("supervision_age_exceeds_top_level_max")
        if top_supervision_max is not None:
            details["supervision_max_age_s"] = top_supervision_max

        last_success_raw = optional.get(
            "last_successful_supervision_at",
            supervision.get("last_successful_supervision_at"))
        last_success = _parse_ts(last_success_raw)
        details["last_successful_supervision_at"] = last_success_raw
        if last_success is None:
            block("last_successful_supervision_missing_or_invalid")
        else:
            age = (current - last_success).total_seconds()
            details["last_successful_supervision_age_s"] = round(age, 3)
            if age < -1.0:
                block("last_successful_supervision_in_future")
            if age >= 0.0:
                if top_supervision_max is not None and \
                        age > top_supervision_max:
                    block("last_successful_supervision_stale")
                if age > outer_max:
                    block("last_successful_supervision_exceeds_readiness_max")

    publication = document.get("status_publication")
    publication_age: float | None = None
    if not isinstance(publication, Mapping):
        block("status_publication_missing")
    else:
        if publication.get("fresh") is not True:
            block("status_publication_not_fresh")
        if publication.get("stale") is True:
            block("status_publication_stale")
        if "stale" in publication and \
                not isinstance(publication.get("stale"), bool):
            block("status_publication_stale_invalid")
        publication_age = _finite_number(
            publication.get("age_s"), minimum=0.0)
        publication_max = _finite_number(
            publication.get("max_age_s"), positive=True)
        if publication_age is None:
            block("status_publication_age_missing_or_invalid")
        if publication_max is None:
            block("status_publication_max_age_missing_or_invalid")
        if publication_age is not None and publication_max is not None and \
                publication_age > publication_max:
            block("status_publication_age_exceeded")
        if publication_age is not None and publication_age > outer_max:
            block("status_publication_age_exceeds_readiness_max")
        if publication.get("execution_status_fresh") is not True:
            block("execution_status_not_fresh")
        if publication.get("execution_status_stale") is True:
            block("execution_status_stale")
        if "execution_status_stale" in publication and \
                not isinstance(publication.get("execution_status_stale"), bool):
            block("execution_status_stale_invalid")
        execution_age_raw = publication.get("execution_status_age_s")
        if execution_age_raw is None:
            # Controller publication metadata uses the explicit
            # "execution_status_evaluated_age_s" name; accept both exact
            # aliases while keeping strict numeric validation.
            execution_age_raw = publication.get(
                "execution_status_evaluated_age_s")
        execution_age = _finite_number(execution_age_raw, minimum=0.0)
        execution_max = _finite_number(
            publication.get("execution_status_max_age_s"), positive=True)
        if execution_age is None:
            block("execution_status_age_missing_or_invalid")
        if execution_max is None:
            block("execution_status_max_age_missing_or_invalid")
        if execution_age is not None and execution_max is not None and \
                execution_age > execution_max:
            block("execution_status_age_exceeded")
        if execution_age is not None and execution_age > outer_max:
            block("execution_status_age_exceeds_readiness_max")
        evaluated_at = publication.get("execution_status_evaluated_at")
        evaluated_dt = _parse_ts(evaluated_at)
        if evaluated_dt is None:
            block("execution_status_evaluated_at_missing_or_invalid")
        else:
            evaluated_ts_age = (current - evaluated_dt).total_seconds()
            details["execution_status_evaluated_timestamp_age_s"] = round(
                evaluated_ts_age, 3)
            if evaluated_ts_age < -2.0:
                block("execution_status_evaluated_at_in_future")
            if execution_max is not None and \
                    evaluated_ts_age > execution_max + 2.0:
                block("execution_status_evaluated_at_stale")
            if execution_age is not None and \
                    abs(evaluated_ts_age - execution_age) > 2.5:
                block("execution_status_age_timestamp_inconsistent")
        published_at_dt = _parse_ts(publication.get("published_at"))
        evaluated_publication_dt = _parse_ts(publication.get("evaluated_at"))
        if published_at_dt is None:
            block("status_publication_published_at_missing_or_invalid")
        else:
            published_ts_age = (current - published_at_dt).total_seconds()
            details["published_timestamp_age_s"] = round(published_ts_age, 3)
            if published_ts_age < -2.0:
                block("status_publication_published_at_in_future")
            if publication_max is not None and \
                    published_ts_age > publication_max + 2.0:
                block("status_publication_published_at_stale")
            if publication_age is not None and \
                    abs(published_ts_age - publication_age) > 2.5:
                block("status_publication_age_timestamp_inconsistent")
        if evaluated_publication_dt is None:
            block("status_publication_evaluated_at_missing_or_invalid")
        else:
            publication_eval_age = (
                current - evaluated_publication_dt).total_seconds()
            if publication_eval_age < -2.0:
                block("status_publication_evaluated_at_in_future")
            if publication_max is not None and \
                    publication_eval_age > publication_max + 2.0:
                block("status_publication_evaluated_at_stale")
        details["status_publication"] = {
            "fresh": publication.get("fresh"),
            "stale": publication.get("stale"),
            "age_s": publication.get("age_s"),
            "max_age_s": publication.get("max_age_s"),
            "execution_status_fresh": publication.get(
                "execution_status_fresh"),
            "execution_status_stale": publication.get(
                "execution_status_stale"),
            "execution_status_age_s": execution_age_raw,
            "execution_status_evaluated_age_s": publication.get(
                "execution_status_evaluated_age_s"),
            "execution_status_max_age_s": publication.get(
                "execution_status_max_age_s"),
            "execution_status_evaluated_at": evaluated_at,
        }
        details["execution_status_age_s"] = execution_age
        if supervision_age is not None and publication_age is not None:
            combined = supervision_age + publication_age
            details["combined_age_s"] = round(combined, 3)
            if combined > outer_max:
                block("combined_supervision_publication_age_exceeded")

    if isinstance(optional, Mapping):
        details["optional_operation_readiness"] = {
            "ready": optional.get("ready"),
            "blockers": list(optional.get("blockers"))
            if isinstance(optional.get("blockers"), list) else None,
            "state": optional.get("state"),
            "active_regulation": optional.get("active_regulation"),
            "regulation_confirmed": optional.get("regulation_confirmed"),
            "authorization_valid": optional.get("authorization_valid"),
            "ownership_held": optional.get("ownership_held"),
            "ownership_mode": optional.get("ownership_mode"),
            "owner_id": optional.get("owner_id"),
            "generation": optional.get("generation"),
            "recovery_obligation_present": optional.get(
                "recovery_obligation_present"),
            "normal_restoration_obligation_present": optional.get(
                "normal_restoration_obligation_present"),
            "restoration_failed": optional.get("restoration_failed"),
            "unresolved_write": optional.get("unresolved_write"),
        }

    ready = not blockers
    details["ready"] = ready
    details["blockers"] = list(blockers)
    return {"ready": ready, "blockers": blockers, "details": details}


def evaluate_optional_readiness_consistency(
    execution: Any,
) -> dict[str, Any]:
    """Strict consistency check for an execution payload used by consumers.

    Mirrors the optional-operation readiness gates of
    :func:`evaluate_execution_readiness` without requiring the full
    ``/v1/execution`` HTTP envelope.  A consumer must not accept an isolated
    ``ready=true`` flag when blockers/flags/ownership/authorization disagree.
    """
    blockers: list[str] = []

    def block(reason: str) -> None:
        if reason not in blockers:
            blockers.append(reason)

    if not isinstance(execution, Mapping):
        block("execution_not_object")
        return {"ready": False, "blockers": blockers}
    if execution.get("state") != ACTIVE_REGULATION_STATE:
        block("state_not_active_regulation")
    if execution.get("active_regulation") is not True:
        block("active_regulation_not_confirmed")
    if execution.get("regulation_confirmed") is not True:
        block("regulation_confirmed_not_true")
    if execution.get("recovery_required") not in (False, None):
        block("recovery_required")
    if execution.get("restoration_failed") is True:
        block("restoration_failed")
    if execution.get("restoration_required") is not True:
        block("restoration_obligation_missing_or_unknown")
    if _present(execution.get("unresolved_write")):
        block("unresolved_write_present")
    authorization = execution.get("authorization")
    if not isinstance(authorization, Mapping) or authorization.get("valid") is not True:
        block("authorization_invalid")
    ownership = execution.get("ownership")
    if not isinstance(ownership, Mapping):
        block("ownership_missing")
    else:
        if ownership.get("held") is not True:
            block("ownership_not_held")
        if ownership.get("mode") != AUTONOMOUS_OWNERSHIP_MODE:
            block("ownership_mode_mismatch")
        if not isinstance(ownership.get("owner_id"), str) or \
                not ownership.get("owner_id").strip():
            block("ownership_owner_id_missing")

    optional = execution.get("optional_operation_readiness")
    if not isinstance(optional, Mapping):
        block("optional_operation_readiness_missing")
        return {"ready": False, "blockers": blockers}
    if optional.get("contract") != OPTIONAL_OPERATION_READINESS_CONTRACT:
        block("optional_operation_readiness_contract_mismatch")
    if optional.get("ready") is not True:
        block("optional_operation_readiness_not_ready")
    optional_blockers = optional.get("blockers")
    if not isinstance(optional_blockers, list):
        block("optional_operation_readiness_blockers_invalid")
    elif optional_blockers:
        block("optional_operation_readiness_blockers_present")
    if optional.get("state") != ACTIVE_REGULATION_STATE:
        block("optional_operation_state_not_active_regulation")
    if optional.get("active_regulation") is not True:
        block("optional_operation_active_regulation_not_confirmed")
    if optional.get("regulation_confirmed") is not True:
        block("optional_operation_regulation_not_confirmed")
    if optional.get("authorization_valid") is not True:
        block("optional_operation_authorization_invalid")
    if optional.get("ownership_held") is not True:
        block("optional_operation_ownership_not_held")
    if optional.get("ownership_mode") != AUTONOMOUS_OWNERSHIP_MODE:
        block("optional_operation_ownership_mode_mismatch")
    optional_owner = optional.get("owner_id")
    if not isinstance(optional_owner, str) or not optional_owner.strip():
        block("optional_operation_owner_id_missing")
    elif isinstance(ownership, Mapping) and \
            isinstance(ownership.get("owner_id"), str) and \
            ownership.get("owner_id") != optional_owner:
        block("optional_operation_owner_id_mismatch")
    generation = optional.get("generation")
    if isinstance(generation, bool) or not isinstance(generation, int) or \
            generation < 0:
        block("optional_operation_generation_invalid")
    if _present(optional.get("unresolved_write")):
        block("optional_operation_unresolved_write_present")
    if optional.get("recovery_obligation_present") is not False:
        block("recovery_obligation_present_or_unknown")
    if optional.get("restoration_failed") is not False:
        block("optional_operation_restoration_failed_or_unknown")
    if optional.get("normal_restoration_obligation_present") is not True:
        block("normal_restoration_obligation_missing_or_invalid")
    supervision = optional.get("supervision")
    if not isinstance(supervision, Mapping):
        block("supervision_missing")
    else:
        if supervision.get("healthy") is not True:
            block("supervision_not_healthy")
        if supervision.get("fresh") is not True:
            block("supervision_not_fresh")
        age = _finite_number(supervision.get("age_s"), minimum=0.0)
        max_age = _finite_number(supervision.get("max_age_s"), positive=True)
        if age is None:
            block("supervision_age_missing_or_invalid")
        if max_age is None:
            block("supervision_max_age_missing_or_invalid")
        if age is not None and max_age is not None and age > max_age:
            block("supervision_age_exceeded")
    last_success = _parse_ts(optional.get(
        "last_successful_supervision_at",
        supervision.get("last_successful_supervision_at")
        if isinstance(supervision, Mapping) else None))
    if last_success is None:
        block("last_successful_supervision_missing_or_invalid")
    return {"ready": not blockers, "blockers": blockers}


class EmsExecutionReadinessClient:
    """Strict read-only GET /v1/execution client for the local controller.

    The client has no write, action or configuration capability.  Each
    :meth:`check` call performs one bounded fresh loopback HTTP GET and applies
    :func:`evaluate_execution_readiness` with the caller's expected lease
    owner/generation binding.
    """

    write_capability = False
    physical_write_capability = False
    # Safe to call from the owner's single bounded background refresher; the
    # acquisition cycle itself reads only the in-memory evaluated cache.
    supports_background_refresh = True

    def __init__(self, *, address: str = "127.0.0.1", port: int = 18090,
                 token_file: str | Path,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 1.0,
                 max_age_s: float = 30.0,
                 wall_clock: Callable[[], datetime] | None = None):
        if not isinstance(address, str) or not address.strip():
            raise EmsReadinessError("controller address is required",
                                    category="configuration_error")
        address = address.strip()
        if not is_loopback_host(address):
            raise EmsReadinessError(
                "EMS readiness controller endpoint must be loopback",
                category="configuration_error")
        if isinstance(port, bool) or not isinstance(port, int) or \
                not 1 <= port <= 65535:
            raise EmsReadinessError("controller port must be 1..65535",
                                    category="configuration_error")
        timeout = _finite_number(network_timeout_s, positive=True)
        if timeout is None:
            raise EmsReadinessError(
                "readiness_timeout_s must be a positive finite number",
                category="configuration_error")
        max_age = _finite_number(max_age_s, positive=True)
        if max_age is None:
            raise EmsReadinessError(
                "readiness_max_age_s must be a positive finite number",
                category="configuration_error")
        if not isinstance(use_tls, bool):
            raise EmsReadinessError("use_tls must be a boolean",
                                    category="configuration_error")
        ca_file_text = (str(ca_file).strip()
                        if ca_file is not None else None)
        if use_tls and not ca_file_text:
            raise EmsReadinessError(
                "ca_file is required when controller TLS is enabled",
                category="configuration_error")
        try:
            token = load_owner_only_token(token_file)
        except TokenFileError as exc:
            raise EmsReadinessError(
                f"controller status token invalid: {exc}",
                category="configuration_error") from exc
        self.address = address
        self.port = port
        self.use_tls = use_tls
        self.ca_file = ca_file_text
        self.network_timeout_s = timeout
        self.max_age_s = max_age
        self._wall_clock = wall_clock or (
            lambda: datetime.now(timezone.utc))
        self._token = token
        self._ssl_context = None
        if self.use_tls:
            try:
                context = ssl.create_default_context(cafile=self.ca_file)
                context.check_hostname = True
                context.verify_mode = ssl.CERT_REQUIRED
                self._ssl_context = context
            except (OSError, ssl.SSLError) as exc:
                raise EmsReadinessError(
                    f"controller TLS configuration invalid: {exc}",
                    category="configuration_error") from exc

    def public_dict(self) -> dict[str, Any]:
        return {
            "endpoint": "/v1/execution",
            "address": self.address,
            "port": self.port,
            "use_tls": self.use_tls,
            "ca_file": self.ca_file,
            "network_timeout_s": self.network_timeout_s,
            "readiness_max_age_s": self.max_age_s,
            "credential": "owner_only_controller_status_token_file",
            "read_only": True,
            "write_capability": False,
            "physical_write_capability": False,
        }

    def fetch_execution(self) -> dict[str, Any]:
        """Perform one bounded authenticated read-only GET /v1/execution."""
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "Connection": "close",
        }
        connection = None
        try:
            if self.use_tls:
                connection = http.client.HTTPSConnection(
                    self.address, self.port,
                    timeout=self.network_timeout_s,
                    context=self._ssl_context)
            else:
                connection = http.client.HTTPConnection(
                    self.address, self.port,
                    timeout=self.network_timeout_s)
            connection.request("GET", "/v1/execution", headers=headers)
            response = connection.getresponse()
            raw = response.read(MAX_EXECUTION_RESPONSE_BYTES + 1)
            status = response.status
        except (socket.timeout, TimeoutError) as exc:
            raise EmsReadinessError(
                f"controller execution readiness timeout: {exc}",
                category="timeout") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise EmsReadinessError(
                "controller execution readiness transport failure: "
                f"{type(exc).__name__}: {exc}",
                category="unavailable") from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        if len(raw) > MAX_EXECUTION_RESPONSE_BYTES:
            raise EmsReadinessError(
                "controller execution readiness response exceeded bound",
                category="invalid_response")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise EmsReadinessError(
                "controller execution readiness returned invalid JSON",
                category="invalid_response") from exc
        if status == 401:
            raise EmsReadinessError(
                "controller execution readiness authentication failed",
                category="authentication_error")
        if status != 200:
            raise EmsReadinessError(
                f"controller execution readiness HTTP {status}",
                category="unavailable")
        if not isinstance(document, dict):
            raise EmsReadinessError(
                "controller execution readiness response must be an object",
                category="invalid_response")
        return document

    def check(self, *, expected_owner_id: str,
              expected_generation: int | None) -> dict[str, Any]:
        """Fetch and strictly evaluate fresh controller execution readiness."""
        try:
            document = self.fetch_execution()
        except EmsReadinessError as exc:
            blocker = f"{READINESS_UNAVAILABLE_PREFIX}{exc.category}"
            return {
                "ready": False,
                "blockers": [blocker],
                "details": {
                    "ready": False,
                    "blockers": [blocker],
                    "error": str(exc),
                    "error_category": exc.category,
                    "expected_owner_id": expected_owner_id,
                    "expected_generation": expected_generation,
                    "read_only": True,
                    "write_capability": False,
                },
            }
        result = evaluate_execution_readiness(
            document,
            expected_owner_id=expected_owner_id,
            expected_generation=expected_generation,
            max_age_s=self.max_age_s,
            now=self._wall_clock())
        result["details"]["checked_at"] = self._wall_clock().isoformat()
        result["details"]["source"] = "ems_controller_execution_api"
        result["details"]["endpoint"] = "/v1/execution"
        return result

    # Explicit read-only aliases for provider-style injection.
    evaluate = check

    def close(self) -> None:
        """No persistent connection/session is retained."""
        return None
