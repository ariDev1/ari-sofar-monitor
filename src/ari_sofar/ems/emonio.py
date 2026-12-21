"""Read-only live feed from an existing Emonio Viewer recording.

The existing Emonio Viewer remains the sole Modbus/TCP owner.  This module only
tails the ``measurements.csv`` file that Viewer writes for an active recording
(when explicitly enabled in a separate EMS configuration).  It opens no
socket, starts no acquisition process and never writes to the recording.
"""
from __future__ import annotations

import csv
from datetime import timezone
from pathlib import Path
from typing import Any, Mapping

from .models import iso_now, parse_timestamp

EMONIO_LIVE_SOURCE = "emonio_viewer_live_recording"
DEFAULT_PHASE_MAPPING = {"A": "L1", "B": "L2", "C": "L3"}
DEFAULT_SIGN_CONVENTIONS = {
    "pcc_active": "signed_preserved_no_inversion",
    "reactive": "signed_preserved_capacitive_negative_per_meter",
    "source": "Emonio P3 meter float registers written by existing Viewer",
}

_PHASE_COLUMNS = {
    "L1": "A", "L2": "B", "L3": "C",
    "TOTAL": "T",
}
_MEASUREMENT_MAP = (
    # source suffix, normalized suffix, unit, conversion note
    ("vrms", "voltage_v", "V", "direct Emonio RMS voltage float"),
    ("irms", "current_a", "A", "direct Emonio RMS current float"),
    ("p", "active_power_w", "W", "signed Emonio active power preserved"),
    ("q", "reactive_power_var", "var", "signed Emonio reactive power preserved"),
    ("s", "apparent_power_va", "VA", "Emonio reported apparent power"),
    ("pf", "power_factor", "1", "signed Emonio power factor preserved"),
)


def _tail_line(path: Path, max_bytes: int = 131072) -> tuple[str | None, str | None]:
    """Return (header_line, last_nonempty_line) without modifying the file."""
    with path.open("rb") as handle:
        header_raw = handle.readline()
        header = header_raw.decode("utf-8", errors="replace").strip()
        if not header:
            return None, None
        handle.seek(0, 2)
        size = handle.tell()
        start = max(0, size - max_bytes)
        handle.seek(start)
        chunk = handle.read()
    lines = chunk.splitlines()
    if start > 0 and lines:
        # The first tail line may be partial; drop up to the first newline.
        lines = lines[1:]
    for raw in reversed(lines):
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        if text == header:
            continue
        return header, text
    return header, None


def discover_latest_recording(recordings_dir: str | Path) -> Path | None:
    root = Path(recordings_dir)
    if not root.is_dir():
        return None
    candidates = []
    for session_dir in root.iterdir():
        if not session_dir.is_dir():
            continue
        csv_path = session_dir / "measurements.csv"
        try:
            if csv_path.is_file():
                candidates.append((csv_path.stat().st_mtime, csv_path.name,
                                   str(csv_path), csv_path))
        except OSError:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return candidates[-1][3]


class EmonioViewerLiveSource:
    """Read-only file feed over an existing Emonio Viewer recording."""

    source_id = EMONIO_LIVE_SOURCE
    read_only_file_feed = True

    """Small read-only source over the newest existing Emonio recording row."""

    def __init__(self, *, recordings_dir: str | Path | None = None,
                 file_path: str | Path | None = None,
                 max_age_s: float = 30.0,
                 measurement_location: str = (
                     "operator_topology_upstream_of_transformer_branch_and_CHINT"),
                 phase_mapping: Mapping[str, str] | None = None,
                 sign_conventions: Mapping[str, str] | None = None,
                 synchronization_uncertainty_s: float | None = 0.75):
        if not recordings_dir and not file_path:
            raise ValueError(
                "Emonio live source requires recordings_dir or file_path")
        self.recordings_dir = Path(recordings_dir).expanduser() if recordings_dir else None
        self.file_path = Path(file_path).expanduser() if file_path else None
        self.max_age_s = float(max_age_s)
        self.measurement_location = str(measurement_location)
        self.phase_mapping = dict(phase_mapping or DEFAULT_PHASE_MAPPING)
        self.sign_conventions = dict(sign_conventions or DEFAULT_SIGN_CONVENTIONS)
        self.synchronization_uncertainty_s = synchronization_uncertainty_s
        self.last_status: dict[str, Any] = {
            "source": EMONIO_LIVE_SOURCE,
            "status": "not_read_yet",
        }

    def _select_file(self) -> Path | None:
        if self.file_path is not None:
            return self.file_path if self.file_path.is_file() else None
        return discover_latest_recording(self.recordings_dir)

    def _metadata(self, *, status: str, path: Path | None,
                  record: Mapping[str, str] | None,
                  reference: str, error: str | None = None) -> dict[str, Any]:
        record_utc = record.get("record_utc") if record else None
        observed = parse_timestamp(record_utc)
        ref = parse_timestamp(reference)
        age = ((ref - observed).total_seconds()
               if observed is not None and ref is not None else None)
        session_id = path.parent.name if path is not None else None
        metadata = {
            "source": EMONIO_LIVE_SOURCE,
            "status": status,
            "independent_measurement_source": True,
            "not_sofare_measurement": True,
            "record_timestamp": record_utc,
            "age_s": round(age, 3) if age is not None else None,
            "max_age_s": self.max_age_s,
            "fresh": bool(age is not None and age <= self.max_age_s),
            "data_quality": record.get("quality") if record else None,
            "sample_age_ms": (float(record["sample_age_ms"])
                              if record and record.get("sample_age_ms")
                              not in (None, "") else None),
            "cycle_id": record.get("cycle_id") if record else None,
            "session_id": session_id,
            "measurement_location": self.measurement_location,
            "phase_mapping": dict(self.phase_mapping),
            "sign_conventions": dict(self.sign_conventions),
            "synchronization_uncertainty_s": self.synchronization_uncertainty_s,
            "synchronization_note": (
                "Emonio recording timestamp/age is preserved independently; "
                "samples are not assumed simultaneous with SOFAR acquisition"),
            "boundary_note": (
                "Independent Emonio P3 values are kept separate from SOFAR "
                "measurements; no sign correction or boundary merging is applied."),
            "error": error,
        }
        return metadata

    def read(self, *, now: str | None = None) -> dict[str, Any]:
        reference = now or iso_now()
        path = self._select_file()
        if path is None:
            metadata = self._metadata(
                status="missing_source", path=None, record=None,
                reference=reference,
                error="Emonio Viewer recording measurements.csv not found")
            result = {"channels": {}, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        try:
            header_line, data_line = _tail_line(path)
        except OSError as exc:
            metadata = self._metadata(
                status="read_error", path=path, record=None,
                reference=reference, error=f"{type(exc).__name__}: {exc}")
            result = {"channels": {}, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        if not header_line or not data_line:
            metadata = self._metadata(
                status="empty_source", path=path, record=None,
                reference=reference, error="no measurement records in file")
            result = {"channels": {}, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        try:
            reader = csv.DictReader([header_line, data_line])
            records = list(reader)
            record = records[-1] if records else None
        except Exception as exc:
            metadata = self._metadata(
                status="parse_error", path=path, record=None,
                reference=reference, error=f"{type(exc).__name__}: {exc}")
            result = {"channels": {}, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        if not record:
            metadata = self._metadata(
                status="empty_source", path=path, record=None,
                reference=reference, error="no parsable measurement row")
            result = {"channels": {}, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        observed = parse_timestamp(record.get("record_utc"))
        ref = parse_timestamp(reference)
        if observed is None:
            metadata = self._metadata(
                status="invalid_timestamp", path=path, record=record,
                reference=reference, error="record_utc missing/invalid")
            result = {"channels": {}, "metadata": metadata, "status": metadata}
            self.last_status = metadata
            return result
        age = (ref - observed).total_seconds() if ref is not None else None
        raw_quality = (record.get("quality") or "").upper()
        if raw_quality == "VALID":
            base_quality = "valid"
        elif raw_quality == "DEGRADED":
            base_quality = "derived"
        else:
            base_quality = "invalid"
        stale = bool(age is not None and age > self.max_age_s)
        channel_quality = "stale" if stale and base_quality in (
            "valid", "derived") else base_quality
        status = ("stale" if stale and base_quality in ("valid", "derived")
                  else "available" if base_quality in ("valid", "derived")
                  else "invalid_quality")
        channels: dict[str, dict[str, Any]] = {}
        if base_quality in ("valid", "derived"):
            for phase_key, column_phase in _PHASE_COLUMNS.items():
                prefix = f"emonio_{phase_key.lower()}_" if phase_key != "TOTAL" \
                    else "emonio_total_"
                for suffix, normalized_suffix, unit, note in _MEASUREMENT_MAP:
                    column = f"{column_phase}_{suffix}"
                    raw_value = record.get(column)
                    if raw_value in (None, ""):
                        continue
                    try:
                        value = float(raw_value)
                    except (TypeError, ValueError):
                        continue
                    name = f"{prefix}{normalized_suffix}"
                    channels[name] = {
                        "value": value,
                        "unit": unit,
                        "observed_at": observed.isoformat(),
                        "quality": channel_quality,
                        "source": EMONIO_LIVE_SOURCE,
                        "raw_value": value,
                        "sign_conversion": note,
                        "provenance": {
                            "source_column": column,
                            "record_utc": observed.isoformat(),
                            "cycle_id": record.get("cycle_id"),
                            "quality": raw_quality,
                            "phase_mapping": self.phase_mapping,
                        },
                    }
            freq = record.get("T_freq")
            if freq not in (None, ""):
                try:
                    channels["emonio_frequency_hz"] = {
                        "value": float(freq), "unit": "Hz",
                        "observed_at": observed.isoformat(),
                        "quality": channel_quality,
                        "source": EMONIO_LIVE_SOURCE,
                        "sign_conversion": "direct Emonio frequency float",
                    }
                except (TypeError, ValueError):
                    pass
            kwh = record.get("T_kwh")
            if kwh not in (None, ""):
                try:
                    channels["emonio_total_energy_kwh"] = {
                        "value": float(kwh), "unit": "kWh",
                        "observed_at": observed.isoformat(),
                        "quality": channel_quality,
                        "source": EMONIO_LIVE_SOURCE,
                        "sign_conversion": "Emonio reported energy register",
                    }
                except (TypeError, ValueError):
                    pass
        metadata = self._metadata(
            status=status, path=path, record=record, reference=reference,
            error=(None if status in ("available", "stale") else
                   "record quality is not VALID/DEGRADED"))
        metadata["age_s"] = round(age, 3) if age is not None else None
        metadata["fresh"] = bool(age is not None and age <= self.max_age_s)
        result = {"channels": channels, "metadata": metadata, "status": metadata}
        self.last_status = metadata
        return result


def build_emonio_source(config):
    """Build the configured read-only Emonio source (Viewer API or CSV)."""
    if config is None or not getattr(config, "enabled", False):
        return None
    if getattr(config, "viewer_url", None):
        from ari_sofar.emonio_live import EmonioViewerApiSource
        return EmonioViewerApiSource(
            viewer_url=config.viewer_url,
            device_id=config.device_id,
            max_age_s=config.max_age_s,
            request_timeout_s=config.request_timeout_s,
            measurement_location=config.measurement_location,
            phase_mapping=dict(config.phase_mapping),
            sign_conventions=dict(config.sign_conventions),
            synchronization_uncertainty_s=config.synchronization_uncertainty_s)
    return EmonioViewerLiveSource(
        recordings_dir=config.recordings_dir,
        file_path=config.file_path,
        max_age_s=config.max_age_s,
        measurement_location=config.measurement_location,
        phase_mapping=dict(config.phase_mapping),
        sign_conventions=dict(config.sign_conventions),
        synchronization_uncertainty_s=config.synchronization_uncertainty_s)


__all__ = [
    "EMONIO_LIVE_SOURCE", "EmonioViewerLiveSource", "build_emonio_source",
    "discover_latest_recording", "DEFAULT_PHASE_MAPPING",
    "DEFAULT_SIGN_CONVENTIONS",
]
