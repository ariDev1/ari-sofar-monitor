"""Fail-closed timestamp validation for EMS snapshot/on-demand evidence.

EMS execution preflight and continuous supervision must not accept evidence
whose response timestamp is missing, malformed, timezone-ambiguous, stale or
in the future.  This module centralizes that validation so snapshot reads,
partial-mask on-demand fallback, direct on-demand reads and downstream
preflight/supervision apply the same contract.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Any

SNAPSHOT_EVIDENCE_SOURCES = frozenset({
    "local_acquisition_snapshot",
    "local_acquisition_on_demand",
})
# A client-reported age_s may differ from the downstream recomputation only by
# ordinary execution latency between the two clock samples.
REPORTED_AGE_TOLERANCE_S = 1.0


@dataclass(frozen=True)
class TimestampCheck:
    ok: bool
    parsed: datetime | None = None
    age_s: float | None = None
    category: str | None = None
    message: str | None = None
    stale: bool = False


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_timestamp(value: Any) -> datetime | None:
    """Parse a timezone-qualified ISO-8601 timestamp to UTC.

    Naive timestamps are deliberately rejected: their timezone is ambiguous
    and cannot be safely compared with the controller clock.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _valid_max_age(max_age_s: Any) -> bool:
    return (
        isinstance(max_age_s, (int, float))
        and not isinstance(max_age_s, bool)
        and math.isfinite(float(max_age_s))
        and float(max_age_s) >= 0.0
    )


def _invalid(label: str, reason: str, *, category: str,
             parsed: datetime | None = None,
             age_s: float | None = None) -> TimestampCheck:
    return TimestampCheck(
        False, parsed=parsed, age_s=age_s, category=category,
        message=f"{label} {reason}")


def check_timestamp(
        value: Any, *, now: datetime, max_age_s: Any, label: str,
        invalid_category: str, stale_category: str = "snapshot_stale",
) -> TimestampCheck:
    if not isinstance(value, str) or not value.strip():
        return _invalid(label, "is missing", category=invalid_category)
    parsed = parse_timestamp(value)
    if parsed is None:
        return _invalid(
            label,
            "is malformed (timezone-qualified ISO-8601 required)",
            category=invalid_category)
    now_utc = as_utc(now)
    if parsed > now_utc:
        ahead = (parsed - now_utc).total_seconds()
        return _invalid(
            label, f"is in the future by {ahead:.3f}s",
            category=invalid_category, parsed=parsed)
    if not _valid_max_age(max_age_s):
        return _invalid(
            label, "max_age_s is missing or invalid",
            category=invalid_category, parsed=parsed)
    age_s = max(0.0, (now_utc - parsed).total_seconds())
    if age_s > float(max_age_s):
        return TimestampCheck(
            False, parsed=parsed, age_s=age_s, category=stale_category,
            message=f"{label} age {age_s:.3f}s exceeds {max_age_s}s",
            stale=True)
    return TimestampCheck(True, parsed=parsed, age_s=age_s)


def check_snapshot_generated_at(
        value: Any, *, now: datetime, invalid_category: str,
        label: str = "snapshot generated_at",
) -> TimestampCheck:
    if not isinstance(value, str) or not value.strip():
        return _invalid(label, "is missing", category=invalid_category)
    parsed = parse_timestamp(value)
    if parsed is None:
        return _invalid(
            label,
            "is malformed (timezone-qualified ISO-8601 required)",
            category=invalid_category)
    now_utc = as_utc(now)
    if parsed > now_utc:
        ahead = (parsed - now_utc).total_seconds()
        return _invalid(
            label, f"is in the future by {ahead:.3f}s",
            category=invalid_category, parsed=parsed)
    return TimestampCheck(True, parsed=parsed, age_s=0.0)


def check_request_timestamp(
        value: Any, *, now: datetime, response_parsed: datetime | None,
        label: str, invalid_category: str,
) -> TimestampCheck:
    """Validate optional request_started_at when present.

    Response freshness is the mandatory evidence timestamp; request time is
    validated when supplied so malformed/future/reversed timing cannot be
    accepted silently.
    """
    if value is None:
        return TimestampCheck(True)
    parsed = parse_timestamp(value)
    if parsed is None:
        return _invalid(
            label,
            "is malformed (timezone-qualified ISO-8601 required)",
            category=invalid_category)
    now_utc = as_utc(now)
    if parsed > now_utc:
        ahead = (parsed - now_utc).total_seconds()
        return _invalid(
            label, f"is in the future by {ahead:.3f}s",
            category=invalid_category, parsed=parsed)
    if response_parsed is not None and parsed > response_parsed:
        return _invalid(
            label, "is after response_received_at",
            category=invalid_category, parsed=parsed)
    return TimestampCheck(True, parsed=parsed)


def check_evidence_timestamps(
        response_received_at: Any, request_started_at: Any = None, *,
        now: datetime, max_age_s: Any, label: str,
        invalid_category: str, stale_category: str = "snapshot_stale",
        reported_age_s: Any = None,
) -> TimestampCheck:
    response = check_timestamp(
        response_received_at, now=now, max_age_s=max_age_s, label=label,
        invalid_category=invalid_category, stale_category=stale_category)
    if not response.ok:
        return response
    request = check_request_timestamp(
        request_started_at, now=now, response_parsed=response.parsed,
        label=label.replace("response_received_at", "request_started_at"),
        invalid_category=invalid_category)
    if not request.ok:
        return TimestampCheck(
            False, parsed=response.parsed, age_s=response.age_s,
            category=request.category, message=request.message)
    if reported_age_s is not None:
        if isinstance(reported_age_s, bool) or \
                not isinstance(reported_age_s, (int, float)) or \
                not math.isfinite(float(reported_age_s)) or \
                float(reported_age_s) < 0.0:
            return _invalid(
                label, "reported age_s is malformed",
                category=invalid_category, parsed=response.parsed,
                age_s=response.age_s)
        if abs(float(reported_age_s) - float(response.age_s or 0.0)) > \
                REPORTED_AGE_TOLERANCE_S:
            return _invalid(
                label, "reported age_s is inconsistent with timestamp",
                category=invalid_category, parsed=response.parsed,
                age_s=response.age_s)
    return response


def outcome_timestamp_check(
        outcome: Any, *, now: datetime, max_age_s: Any, label: str,
        invalid_category: str, stale_category: str = "snapshot_stale",
        require_timestamp: bool = True,
) -> TimestampCheck | None:
    """Check a ReadOutcome-like object; None means legacy direct-gateway read.

    Direct gateway test/transport outcomes historically carry no snapshot
    timestamp.  Snapshot and on-demand evidence always require one.
    """
    source = getattr(outcome, "source", None)
    response_present = getattr(outcome, "response_received_at", None) is not None
    request_present = getattr(outcome, "request_started_at", None) is not None
    requires = (
        require_timestamp or source in SNAPSHOT_EVIDENCE_SOURCES or
        response_present or request_present)
    if not requires:
        if not _valid_max_age(max_age_s):
            return _invalid(
                label, "max_age_s is missing or invalid",
                category=invalid_category)
        age_s = getattr(outcome, "age_s", None)
        if age_s is not None:
            if isinstance(age_s, bool) or not isinstance(age_s, (int, float)) or \
                    not math.isfinite(float(age_s)) or float(age_s) < 0.0:
                return TimestampCheck(
                    False, category=invalid_category,
                    message=f"{label} age_s is malformed")
            if float(age_s) > float(max_age_s):
                return TimestampCheck(
                    False, age_s=float(age_s), category=stale_category,
                    message=(
                        f"{label} age {float(age_s):.3f}s exceeds "
                        f"{max_age_s}s"), stale=True)
        return None
    return check_evidence_timestamps(
        getattr(outcome, "response_received_at", None),
        getattr(outcome, "request_started_at", None),
        now=now, max_age_s=max_age_s, label=label,
        invalid_category=invalid_category, stale_category=stale_category,
        reported_age_s=getattr(outcome, "age_s", None))
