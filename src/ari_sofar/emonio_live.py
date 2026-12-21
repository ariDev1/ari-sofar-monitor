"""Read-only client for the *existing* local ARI Emonio Viewer HTTP API.

The Emonio Viewer remains the sole owner of Emonio Modbus/TCP acquisition.
This module performs only HTTP GET requests against the Viewer's local
read-only API and never opens a Modbus connection, starts a poller, starts or
stops recording, or sends any command to the Viewer or Emonio device.

The source keeps every raw Viewer value and sign unchanged and exposes the
Viewer's quality, cycle identity/timestamps, phase mapping, derived
block-arithmetic sums and provenance separately from SOFAR measurements.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import math
import re
import threading
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from ari_sofar.ems.models import iso_now, parse_timestamp

EMONIO_API_SOURCE = "emonio_viewer_live_api"
DEFAULT_PHASE_MAPPING = {"A": "L1", "B": "L2", "C": "L3"}
DEFAULT_SIGN_CONVENTIONS = {
    "pcc_active": "signed_preserved_no_inversion",
    "reactive": "signed_preserved_capacitive_negative_per_meter",
    "source": "Emonio P3 meter float registers read by the existing Viewer; "
              "no sign correction or averaging applied",
}
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_BLOCK_FIELDS = (
    ("vrms", "voltage_v", "V", "direct Emonio RMS voltage float"),
    ("irms", "current_a", "A", "direct Emonio RMS current float"),
    ("p", "active_power_w", "W", "signed Emonio active power preserved"),
    ("q", "reactive_power_var", "var", "signed Emonio reactive power preserved"),
    ("s", "apparent_power_va", "VA", "Emonio reported apparent power"),
    ("pf", "power_factor", "1", "signed Emonio power factor preserved"),
)
_PHASE_BLOCKS = (
    ("l1", "L1", "phase_a", "A"),
    ("l2", "L2", "phase_b", "B"),
    ("l3", "L3", "phase_c", "C"),
    ("total", "TOTAL", "total", "TOTAL"),
)


def validate_viewer_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("ems.emonio.viewer_url must be a non-empty URL string")
    url = value
    if url != url.strip() or any(ch.isspace() for ch in url):
        raise ValueError("ems.emonio.viewer_url must not contain whitespace")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("ems.emonio.viewer_url must use http or https")
    if parsed.username or parsed.password:
        raise ValueError("ems.emonio.viewer_url must not contain credentials")
    if parsed.hostname not in _LOOPBACK_HOSTS:
        raise ValueError(
            "ems.emonio.viewer_url must point to the local Emonio Viewer "
            "(localhost/127.0.0.1/::1 only)")
    if parsed.query or parsed.fragment:
        raise ValueError(
            "ems.emonio.viewer_url must not contain a query or fragment")
    if parsed.path not in ("", "/"):
        raise ValueError(
            "ems.emonio.viewer_url must be the Viewer base URL without a path")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("ems.emonio.viewer_url port must be 1..65535")
    return f"{parsed.scheme}://{parsed.netloc}"


def validate_device_id(value: str) -> str:
    if not isinstance(value, str) or not _DEVICE_ID_RE.match(value):
        raise ValueError(
            "ems.emonio.device_id must match [A-Za-z0-9][A-Za-z0-9._-]{0,127}")
    return value


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class EmonioViewerApiSource:
    """Read the latest live sample from an already-running Emonio Viewer."""

    source_id = EMONIO_API_SOURCE
    read_only_file_feed = False

    def __init__(self, *, viewer_url: str, device_id: str,
                 max_age_s: float = 30.0, request_timeout_s: float = 2.5,
                 measurement_location: str = (
                     "operator_topology_upstream_of_transformer_branch_and_CHINT"),
                 phase_mapping: Mapping[str, str] | None = None,
                 sign_conventions: Mapping[str, str] | None = None,
                 synchronization_uncertainty_s: float | None = 0.75):
        self.viewer_url = validate_viewer_url(viewer_url)
        self.device_id = validate_device_id(device_id)
        self.max_age_s = float(max_age_s)
        self.request_timeout_s = float(request_timeout_s)
        if not math.isfinite(self.max_age_s) or self.max_age_s <= 0:
            raise ValueError("Emonio Viewer max_age_s must be positive")
        if not math.isfinite(self.request_timeout_s) or not (
                0.1 <= self.request_timeout_s <= 30.0):
            raise ValueError("Emonio Viewer request_timeout_s must be 0.1..30")
        self.measurement_location = str(measurement_location)
        self.phase_mapping = dict(phase_mapping or DEFAULT_PHASE_MAPPING)
        self.sign_conventions = dict(sign_conventions or DEFAULT_SIGN_CONVENTIONS)
        self.synchronization_uncertainty_s = synchronization_uncertainty_s
        self.last_status: dict[str, Any] = {
            "source": EMONIO_API_SOURCE,
            "source_type": "viewer_api",
            "status": "not_read_yet",
            "read_only_http_get_only": True,
        }

    def _get_json(self, path: str) -> Any:
        request = Request(
            f"{self.viewer_url}{path}",
            headers={"Accept": "application/json",
                     "User-Agent": "ari-sofar-monitor/emonio-viewer-read-only"},
            method="GET")
        with urlopen(request, timeout=self.request_timeout_s) as response:
            if getattr(response, "status", 200) != 200:
                raise OSError(f"Viewer HTTP status {response.status}")
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise OSError("Viewer response exceeded bounded size")
        return json.loads(raw.decode("utf-8"))

    def _metadata(self, *, status: str, reference: str,
                  device_id: str | None = None,
                  record: Mapping[str, Any] | None = None,
                  viewer_state: str | None = None,
                  acquisition_state: str | None = None,
                  error: str | None = None,
                  available_devices: list[dict[str, Any]] | None = None,
                  extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        ref = parse_timestamp(reference)
        record_utc = record.get("record_timestamp") if record else None
        observed = parse_timestamp(record_utc) if record_utc else None
        age = ((ref - observed).total_seconds()
               if ref is not None and observed is not None else None)
        fresh = bool(age is not None and -5.0 <= age <= self.max_age_s)
        metadata: dict[str, Any] = {
            "source": EMONIO_API_SOURCE,
            "source_type": "viewer_api",
            "status": status,
            "independent_measurement_source": True,
            "not_sofare_measurement": True,
            "read_only_http_get_only": True,
            "competing_transport_created": False,
            "viewer_url": self.viewer_url,
            "device_id": device_id or self.device_id,
            "viewer_state": viewer_state,
            "acquisition_state": acquisition_state,
            "record_timestamp": record_utc,
            "age_s": round(age, 3) if age is not None else None,
            "max_age_s": self.max_age_s,
            "fresh": fresh,
            "measurement_location": self.measurement_location,
            "phase_mapping": dict(self.phase_mapping),
            "sign_conventions": dict(self.sign_conventions),
            "synchronization_uncertainty_s": self.synchronization_uncertainty_s,
            "synchronization_note": (
                "Viewer cycle timestamps and sample age are preserved "
                "independently; no timestamp alignment or interpolation is "
                "applied against SOFAR acquisition"),
            "boundary_note": (
                "Independent Emonio P3 values are kept separate from SOFAR "
                "measurements; the configured point is not assumed equal to "
                "the SOFAR PCC boundary and no sign/boundary merging is applied"),
            "error": error,
        }
        if available_devices is not None:
            metadata["available_devices"] = available_devices
        if extra:
            metadata.update(extra)
        return metadata

    def read(self, *, now: str | None = None) -> dict[str, Any]:
        reference = now or iso_now()
        base = {"channels": {}, "viewer_derived": {}}
        try:
            devices = self._get_json("/api/v1/devices")
        except HTTPError as exc:
            metadata = self._metadata(
                status="viewer_unavailable", reference=reference,
                error=f"HTTPError {exc.code}: {exc.reason}")
            result = {**base, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        except (URLError, OSError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            metadata = self._metadata(
                status="viewer_unavailable", reference=reference,
                error=f"{type(exc).__name__}: {exc}")
            result = {**base, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        if not isinstance(devices, list):
            metadata = self._metadata(
                status="viewer_error", reference=reference,
                error="Viewer /api/v1/devices response is not a list")
            result = {**base, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        summaries: list[dict[str, Any]] = []
        selected = None
        for item in devices:
            if not isinstance(item, Mapping):
                continue
            summary = {
                "device_id": item.get("device_id"),
                "state": item.get("state"),
                "acquisition_state": item.get("acquisition_state"),
                "quality": item.get("quality"),
                "sample_age_s": item.get("sample_age_s"),
                "transport": item.get("transport"),
            }
            summaries.append(summary)
            if item.get("device_id") == self.device_id:
                selected = summary
        if selected is None:
            metadata = self._metadata(
                status="device_not_found", reference=reference,
                error=("Configured Emonio Viewer device_id is not present in "
                       "the running Viewer"),
                available_devices=summaries)
            result = {**base, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        try:
            device_payload = self._get_json(
                f"/api/v1/devices/{quote(self.device_id, safe='')}")
        except (HTTPError, URLError, OSError, TimeoutError, ValueError,
                json.JSONDecodeError) as exc:
            metadata = self._metadata(
                status="viewer_error", reference=reference,
                viewer_state=selected.get("state"),
                acquisition_state=selected.get("acquisition_state"),
                error=f"{type(exc).__name__}: {exc}")
            result = {**base, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        if not isinstance(device_payload, Mapping):
            metadata = self._metadata(
                status="viewer_error", reference=reference,
                viewer_state=selected.get("state"),
                acquisition_state=selected.get("acquisition_state"),
                error="Viewer device response is not an object")
            result = {**base, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        viewer_state = device_payload.get("state") or selected.get("state")
        acquisition_state = (device_payload.get("acquisition_state") or
                             selected.get("acquisition_state"))
        sample = device_payload.get("sample")
        if not isinstance(sample, Mapping):
            metadata = self._metadata(
                status="no_sample", reference=reference,
                viewer_state=viewer_state, acquisition_state=acquisition_state,
                error="Viewer has no acquired sample for the configured device")
            result = {**base, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        cycle_finished = sample.get("cycle_finished_utc")
        cycle_started = sample.get("cycle_started_utc")
        observed = parse_timestamp(cycle_finished)
        if observed is None:
            metadata = self._metadata(
                status="invalid_timestamp", reference=reference,
                viewer_state=viewer_state, acquisition_state=acquisition_state,
                error="Viewer sample cycle_finished_utc is missing/invalid")
            result = {**base, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        raw_quality = str(device_payload.get("quality") or "").upper()
        if raw_quality == "VALID":
            base_quality = "valid"
        elif raw_quality == "DEGRADED":
            base_quality = "derived"
        else:
            base_quality = "invalid"
        ref = parse_timestamp(reference)
        age = (ref - observed).total_seconds() if ref is not None else None
        stale = bool(age is not None and age > self.max_age_s)
        future_beyond_bound = bool(age is not None and age < -5.0)
        offline = str(viewer_state or "").upper() != "ONLINE"
        record = {
            "record_timestamp": cycle_finished,
            "cycle_started_at": cycle_started,
            "cycle_finished_at": cycle_finished,
            "cycle_id": sample.get("cycle_id") or device_payload.get("cycle_id"),
            "quality": raw_quality,
            "sample_age_s": _finite(device_payload.get("sample_age_s")),
            "warnings": list(device_payload.get("warnings") or ()),
            "device_name": device_payload.get("device_name"),
            "firmware_version": device_payload.get("firmware_version"),
            "transport": device_payload.get("transport"),
            "derived": (dict(sample.get("derived"))
                        if isinstance(sample.get("derived"), Mapping) else {}),
            "timing": {
                "cycle_span_ms": _finite(sample.get("cycle_span_ms")),
                "schedule_lag_ms": _finite(sample.get("schedule_lag_ms")),
            },
        }
        diagnostics: dict[str, Any] = {}
        try:
            diag = self._get_json(
                f"/api/v1/diagnostics/{quote(self.device_id, safe='')}")
            if isinstance(diag, Mapping):
                diagnostics = {
                    "register_map_id": diag.get("register_map_id"),
                    "event_deliveries_dropped": diag.get("event_deliveries_dropped"),
                    "last_failure": diag.get("last_failure"),
                }
        except (HTTPError, URLError, OSError, TimeoutError, ValueError,
                json.JSONDecodeError):
            diagnostics = {}
        if offline:
            status = "offline"
        elif base_quality not in ("valid", "derived"):
            status = "invalid_quality"
        elif future_beyond_bound:
            status = "invalid_timestamp"
        elif stale:
            status = "stale"
        else:
            status = "available"
        channels: dict[str, dict[str, Any]] = {}
        if status in ("available", "stale", "offline") and base_quality in (
                "valid", "derived"):
            channel_quality = ("stale" if status in ("stale", "offline")
                               else base_quality)
            for key, mapped, block_name, viewer_phase in _PHASE_BLOCKS:
                block = sample.get(block_name)
                if not isinstance(block, Mapping):
                    continue
                for field, normalized, unit, note in _BLOCK_FIELDS:
                    value = _finite(block.get(field))
                    if value is None:
                        continue
                    channel_name = f"emonio_{key}_{normalized}"
                    channels[channel_name] = {
                        "value": value,
                        "unit": unit,
                        "observed_at": observed.isoformat(),
                        "quality": channel_quality,
                        "source": EMONIO_API_SOURCE,
                        "raw_value": value,
                        "sign_conversion": note,
                        "provenance": {
                            "source_endpoint": (
                                f"/api/v1/devices/{self.device_id}"),
                            "source_block": block_name,
                            "viewer_phase": viewer_phase,
                            "mapped_phase": mapped,
                            "source_field": field,
                            "cycle_id": record["cycle_id"],
                            "cycle_finished_utc": cycle_finished,
                            "quality": raw_quality,
                            "phase_mapping": dict(self.phase_mapping),
                            "sign_conventions": dict(self.sign_conventions),
                        },
                    }
                if key == "total":
                    frequency = _finite(block.get("frequency"))
                    energy = _finite(block.get("energy"))
                    if frequency is not None:
                        channels["emonio_frequency_hz"] = {
                            "value": frequency, "unit": "Hz",
                            "observed_at": observed.isoformat(),
                            "quality": channel_quality,
                            "source": EMONIO_API_SOURCE,
                            "raw_value": frequency,
                            "sign_conversion": "direct Emonio frequency float",
                            "provenance": {
                                "source_endpoint": (
                                    f"/api/v1/devices/{self.device_id}"),
                                "source_block": block_name,
                                "viewer_phase": viewer_phase,
                                "mapped_phase": mapped,
                                "source_field": "frequency",
                                "cycle_id": record["cycle_id"],
                                "cycle_finished_utc": cycle_finished,
                                "quality": raw_quality,
                            },
                        }
                    if energy is not None:
                        channels["emonio_total_energy_kwh"] = {
                            "value": energy, "unit": "kWh",
                            "observed_at": observed.isoformat(),
                            "quality": channel_quality,
                            "source": EMONIO_API_SOURCE,
                            "raw_value": energy,
                            "sign_conversion": "Emonio reported energy register",
                            "provenance": {
                                "source_endpoint": (
                                    f"/api/v1/devices/{self.device_id}"),
                                "source_block": block_name,
                                "viewer_phase": viewer_phase,
                                "mapped_phase": mapped,
                                "source_field": "energy",
                                "cycle_id": record["cycle_id"],
                                "cycle_finished_utc": cycle_finished,
                                "quality": raw_quality,
                            },
                        }
        derived = record["derived"]
        viewer_derived = {
            "sum_p_w": _finite(derived.get("sum_p")),
            "sum_q_var": _finite(derived.get("sum_q")),
            "sum_s_va": _finite(derived.get("sum_s")),
            "delta_p_w": _finite(derived.get("delta_p")),
            "delta_q_var": _finite(derived.get("delta_q")),
            "delta_s_va": _finite(derived.get("delta_s")),
            "note": ("Viewer-reported phase-arithmetic comparison; stored "
                     "separately and never substituted for meter-reported TOTAL"),
        }
        metadata = self._metadata(
            status=status, reference=reference,
            record=record, viewer_state=viewer_state,
            acquisition_state=acquisition_state,
            error=(None if status == "available" else
                   ("Emonio Viewer device state is not ONLINE" if status == "offline"
                    else "Viewer sample quality is not VALID/DEGRADED"
                    if status == "invalid_quality" else
                    "Viewer sample timestamp is in the future beyond tolerance"
                    if status == "invalid_timestamp" else
                    "Viewer sample age exceeds max_age_s")),
            extra={
                "record_timestamp": cycle_finished,
                "cycle_started_at": cycle_started,
                "cycle_finished_at": cycle_finished,
                "cycle_id": record["cycle_id"],
                "sample_age_s": record["sample_age_s"],
                "data_quality": raw_quality,
                "warnings": record["warnings"],
                "device_name": record["device_name"],
                "firmware_version": record["firmware_version"],
                "transport": record["transport"],
                "viewer_derived": viewer_derived,
                "diagnostics": diagnostics,
                "phase_alignment": [
                    {"viewer_phase": viewer_phase, "viewer_block": block_name,
                     "mapped_phase": self.phase_mapping.get(viewer_phase, mapped)}
                    for _, mapped, block_name, viewer_phase in _PHASE_BLOCKS],
                "provenance": {
                    "source": EMONIO_API_SOURCE,
                    "source_type": "existing_emonio_viewer_local_http_api",
                    "viewer_url": self.viewer_url,
                    "device_endpoint": f"/api/v1/devices/{self.device_id}",
                    "transport": record["transport"],
                    "read_only_http_get_only": True,
                    "competing_transport_created": False,
                },
            })
        metadata["age_s"] = round(age, 3) if age is not None else None
        metadata["fresh"] = status == "available"
        result = {"channels": channels, "viewer_derived": viewer_derived,
                  "metadata": metadata, "status": metadata}
        self.last_status = metadata
        return result


class EmonioLiveHistory:
    """Bounded in-memory history of fresh independent Emonio Viewer samples.

    Only fresh, valid/derived samples are appended; stale/offline/connection
    loss updates ``last_status`` and never fabricates or repeats points.
    Values, signs, timestamps and provenance are retained untouched.
    """

    def __init__(self, max_samples: int = 1800):
        if isinstance(max_samples, bool) or not isinstance(max_samples, int) or \
                max_samples < 1:
            raise ValueError("max_samples must be a positive integer")
        self._samples: deque[dict[str, Any]] = deque(maxlen=max_samples)
        self._lock = threading.RLock()
        self.last_status: dict[str, Any] = {
            "source": EMONIO_API_SOURCE,
            "source_type": "viewer_api",
            "status": "not_sampled",
            "fresh": False,
        }
        self.last_recorded_at: str | None = None

    @staticmethod
    def _timestamp(value: Any) -> datetime | None:
        return parse_timestamp(value) if value is not None else None

    def record(self, result: Mapping[str, Any] | None, *,
               recorded_at: str | None = None) -> bool:
        if not isinstance(result, Mapping):
            return False
        metadata = result.get("metadata") or result.get("status") or {}
        if not isinstance(metadata, Mapping):
            metadata = {}
        status = str(metadata.get("status") or "unknown")
        with self._lock:
            self.last_status = dict(metadata)
            self.last_recorded_at = recorded_at or datetime.now(timezone.utc).isoformat()
            if status != "available" or metadata.get("fresh") is not True:
                return False
            timestamp = metadata.get("record_timestamp")
            observed = self._timestamp(timestamp)
            if observed is None:
                return False
            cycle_id = metadata.get("cycle_id")
            if self._samples:
                last = self._samples[-1]
                if last.get("record_timestamp") == timestamp and \
                        last.get("cycle_id") == cycle_id:
                    return False
            raw_channels = result.get("channels")
            if not isinstance(raw_channels, Mapping) or not raw_channels:
                return False
            channels: dict[str, dict[str, Any]] = {}
            for name, channel in raw_channels.items():
                if not isinstance(channel, Mapping):
                    continue
                channels[str(name)] = {
                    "value": channel.get("value"),
                    "unit": channel.get("unit"),
                    "quality": channel.get("quality"),
                    "observed_at": channel.get("observed_at"),
                    "source": channel.get("source"),
                    "raw_value": channel.get("raw_value"),
                    "sign_conversion": channel.get("sign_conversion"),
                    "provenance": (dict(channel.get("provenance"))
                                   if isinstance(channel.get("provenance"), Mapping)
                                   else None),
                }
            self._samples.append({
                "record_timestamp": timestamp,
                "timestamp_epoch": observed.timestamp(),
                "cycle_id": cycle_id,
                "data_quality": metadata.get("data_quality"),
                "sample_age_s": metadata.get("sample_age_s"),
                "source": metadata.get("source"),
                "source_type": metadata.get("source_type"),
                "device_id": metadata.get("device_id"),
                "channels": channels,
            })
            return True

    @property
    def sample_count(self) -> int:
        with self._lock:
            return len(self._samples)

    def clear(self) -> None:
        with self._lock:
            self._samples.clear()
            self.last_status = {
                "source": EMONIO_API_SOURCE,
                "source_type": "viewer_api",
                "status": "not_sampled",
                "fresh": False,
            }
            self.last_recorded_at = None

    def query(self, *, start: str | None = None, end: str | None = None,
              channels: list[str] | tuple[str, ...] | None = None
              ) -> dict[str, Any]:
        start_dt = self._timestamp(start) if start else None
        end_dt = self._timestamp(end) if end else None
        start_epoch = start_dt.timestamp() if start_dt is not None else None
        end_epoch = end_dt.timestamp() if end_dt is not None else None
        requested = ([str(item) for item in channels]
                     if channels is not None else None)
        with self._lock:
            metadata = dict(self.last_status)
            samples = list(self._samples)
            last_recorded = self.last_recorded_at
        selected = []
        for sample in samples:
            epoch = sample["timestamp_epoch"]
            if start_epoch is not None and epoch < start_epoch:
                continue
            if end_epoch is not None and epoch > end_epoch:
                continue
            selected.append(sample)
        names = sorted({name for sample in selected
                        for name in sample["channels"]})
        if requested is not None:
            names = [name for name in names if name in set(requested)]
        series: dict[str, dict[str, Any]] = {}
        for name in names:
            points = []
            unit = None
            for sample in selected:
                channel = sample["channels"].get(name)
                if channel is None:
                    continue
                if unit is None:
                    unit = channel.get("unit")
                points.append({
                    "timestamp": sample["record_timestamp"],
                    "value": channel.get("value"),
                    "unit": channel.get("unit"),
                    "quality": channel.get("quality"),
                    "cycle_id": sample["cycle_id"],
                    "observed_at": channel.get("observed_at"),
                    "source": channel.get("source"),
                    "raw_value": channel.get("raw_value"),
                    "sign_conversion": channel.get("sign_conversion"),
                    "provenance": channel.get("provenance"),
                })
            if points:
                series[name] = {"unit": unit, "points": points}
        return {
            "metadata": metadata,
            "last_recorded_at": last_recorded,
            "sample_count": len(selected),
            "available_sample_count": len(samples),
            "series": series,
            "channels": names,
            "start": start_dt.isoformat() if start_dt is not None else None,
            "end": end_dt.isoformat() if end_dt is not None else None,
        }


__all__ = [
    "EMONIO_API_SOURCE", "EmonioViewerApiSource", "EmonioLiveHistory",
    "validate_viewer_url", "validate_device_id", "DEFAULT_PHASE_MAPPING",
    "DEFAULT_SIGN_CONVENTIONS",
]
