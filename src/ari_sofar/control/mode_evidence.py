"""Operating-mode evidence supersession for multi-command physical workflows.

A verified FC03 mode readback is authoritative evidence for the register value
at that instant.  Cached auxiliary ``energy_storage_mode`` telemetry that
predates a verified mode change must never override that readback in a later
command preflight.
"""
from __future__ import annotations

from typing import Any, Mapping

from ari_sofar.ems.models import Measurement, parse_timestamp


MODE_MEASUREMENT = "energy_management_mode"


def verified_mode_record(
        value: int, observed_at: str, *, source: str,
        request_id: str | None = None,
        raw_words: list[int] | None = None) -> dict[str, Any]:
    return {
        "value": int(value),
        "observed_at": observed_at,
        "source": source,
        "request_id": request_id,
        "raw_words": list(raw_words) if isinstance(raw_words, (list, tuple))
        else None,
    }


def _set_age(measurement: Measurement, reference_time: str | None) -> None:
    observed = parse_timestamp(measurement.observed_at)
    reference = parse_timestamp(reference_time)
    measurement.age_s = ((reference - observed).total_seconds()
                         if observed is not None and reference is not None
                         else None)


def apply_mode_evidence(
        frame, *, verified: Mapping[str, Any] | None = None,
        last_change_at: str | None = None) -> dict[str, Any]:
    """Reconcile cached mode telemetry with authoritative verified readback.

    Returns an evidence status consumed by command preflight.  Contradictions
    are never resolved silently: a newer cached observation that conflicts with
    the verified readback invalidates the measurement, and cached evidence
    older than a verified mode change is marked superseded.
    """
    reference_time = getattr(frame, "reference_time", None)
    measurement = frame.measurements.get(MODE_MEASUREMENT)
    if measurement is None:
        measurement = Measurement(
            name=MODE_MEASUREMENT, value=None, unit="mode", quality="missing",
            source=getattr(frame, "source", "unknown"))
        frame.measurements[MODE_MEASUREMENT] = measurement
    provenance = dict(measurement.provenance or {})
    cached_usable = bool(measurement.usable)
    cached_value = measurement.value if cached_usable else None
    cached_observed_at = measurement.observed_at
    cached_at = parse_timestamp(cached_observed_at)

    verified_value = None
    verified_at = None
    if isinstance(verified, Mapping):
        raw_value = verified.get("value")
        if isinstance(raw_value, int) and not isinstance(raw_value, bool):
            parsed = parse_timestamp(verified.get("observed_at"))
            if parsed is not None:
                verified_value = raw_value
                verified_at = parsed

    status = "cached" if cached_usable else "missing"
    conflict_detail: dict[str, Any] | None = None
    if verified_value is not None and verified_at is not None:
        if (cached_usable and cached_at is not None and
                cached_at >= verified_at and cached_value != verified_value):
            conflict_detail = {
                "cached_value": cached_value,
                "cached_observed_at": cached_observed_at,
                "verified_value": verified_value,
                "verified_observed_at": verified.get("observed_at"),
            }
            status = "conflict"
        elif (cached_usable and cached_at is not None and
              cached_at > verified_at and cached_value == verified_value):
            status = "confirmed_by_newer_telemetry"
        else:
            # Cached evidence predates the verified write or is absent: use the
            # authoritative immediate FC03 readback.
            old_cached = (
                {"value": cached_value, "observed_at": cached_observed_at}
                if cached_usable and cached_at is not None and
                cached_at < verified_at else None)
            measurement.value = verified_value
            measurement.raw_value = verified_value
            measurement.quality = "valid"
            measurement.source = str(
                verified.get("source") or "verified_operating_mode_readback")
            measurement.observed_at = verified.get("observed_at")
            measurement.provenance = {
                **provenance,
                "mode_evidence_status": "authoritative_verified_readback",
                "verified_readback": dict(verified),
                "superseded_cached": old_cached,
            }
            status = "authoritative_verified_readback"

    if conflict_detail is not None:
        measurement.value = None
        measurement.quality = "invalid"
        measurement.source = "conflicting_mode_evidence"
        measurement.provenance = {
            **provenance,
            "mode_evidence_status": "conflict",
            "conflict": conflict_detail,
            "verified_readback": dict(verified),
        }
        _set_age(measurement, reference_time)
        return {
            "status": "conflict",
            "measurement": measurement,
            "conflict": conflict_detail,
        }

    marker = parse_timestamp(last_change_at)
    if marker is not None:
        selected_at = parse_timestamp(measurement.observed_at)
        if (not measurement.usable or selected_at is None or
                selected_at < marker):
            superseded = {
                "cached_value": measurement.value,
                "cached_observed_at": measurement.observed_at,
                "last_verified_mode_change_at": last_change_at,
                "verified_readback": dict(verified) if verified else None,
            }
            measurement.value = None
            measurement.quality = "invalid"
            measurement.source = "superseded_mode_evidence"
            measurement.provenance = {
                **provenance,
                "mode_evidence_status": "superseded",
                "superseded": superseded,
            }
            _set_age(measurement, reference_time)
            return {
                "status": "superseded",
                "measurement": measurement,
                "superseded": superseded,
            }

    measurement.provenance = {
        **provenance,
        "mode_evidence_status": status,
    }
    if verified_value is not None and verified_at is not None:
        measurement.provenance["verified_readback"] = dict(verified)
    _set_age(measurement, reference_time)
    return {
        "status": status,
        "measurement": measurement,
        "value": measurement.value if measurement.usable else None,
        "observed_at": measurement.observed_at,
    }
