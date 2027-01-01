"""Compact bounded storage for retained raw block observations.

Raw AC/PV/state observations are small in count (one or two blocks per
acquisition cycle) but full Python dict/list representations of their 62-word
raw blocks are not: a 60-minute 1 Hz buffer with full dicts and lists costs
tens of MiB.  This module stores only packed 16-bit raw words and immutable
metadata/value references, and materialises exact observation dicts lazily when
an API response needs them.  Every original field, timestamp, catalogue
identity, outcome/error and provenance mapping is preserved.
"""
from __future__ import annotations

from array import array
from typing import Any, Mapping, Sequence

_FROZEN_MAPPING = object()
_FROZEN_SEQUENCE = object()
_FROZEN_TUPLE = object()

_SPECIAL_FIELDS = (
    "outcome", "fresh", "error_category", "error", "request_started_at",
    "response_received_at", "recorded_at", "observed_sequence",
    "catalogue_id", "catalogue_version", "provenance",
)
_KNOWN_KEYS = frozenset((
    "block_name", "raw_words", "raw_block_id", *_SPECIAL_FIELDS,
))


def pack_raw_words(words: Any) -> bytes | tuple | None:
    """Pack a raw-word list without changing its values or null distinction."""
    if not isinstance(words, list):
        return None
    try:
        return array("H", words).tobytes()
    except (TypeError, ValueError, OverflowError):
        # Preserve unusual/out-of-range test evidence exactly rather than
        # masking or silently dropping words.
        return tuple(words)


def unpack_raw_words(packed: Any) -> list | None:
    if packed is None:
        return None
    if isinstance(packed, bytes):
        return list(array("H", packed))
    if isinstance(packed, (list, tuple)):
        return list(packed)
    return None


def freeze_value(value: Any) -> Any:
    """Freeze a provenance/extra JSON-like value into a shared immutable form."""
    if isinstance(value, Mapping):
        flat: list[Any] = [_FROZEN_MAPPING]
        for key, item in value.items():
            flat.append(freeze_value(key))
            flat.append(freeze_value(item))
        return tuple(flat)
    if isinstance(value, tuple):
        return (_FROZEN_TUPLE, *(freeze_value(item) for item in value))
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes,
                                                               bytearray)):
        return (_FROZEN_SEQUENCE, *(freeze_value(item) for item in value))
    return value


def thaw_value(value: Any) -> Any:
    """Return a fresh mutable copy of a frozen value for API responses."""
    if isinstance(value, tuple) and value:
        marker = value[0]
        if marker is _FROZEN_MAPPING:
            return {thaw_value(value[index]): thaw_value(value[index + 1])
                    for index in range(1, len(value), 2)}
        if marker is _FROZEN_TUPLE:
            return tuple(thaw_value(item) for item in value[1:])
        if marker is _FROZEN_SEQUENCE:
            return [thaw_value(item) for item in value[1:]]
    return value


def share_frozen(value: Any, pool: dict[Any, Any] | None) -> Any:
    """Share equal frozen provenance objects within one acquisition cycle."""
    frozen = freeze_value(value)
    if pool is None:
        return frozen
    try:
        return pool.setdefault(frozen, frozen)
    except TypeError:
        return frozen


class CompactRawObservation:
    """Exact retained block observation with packed raw words."""

    __slots__ = (
        "block_name", "raw_words", *(_SPECIAL_FIELDS),
        "time_iso", "raw_block_id", "extra",
    )

    def __init__(self, *, block_name: str, raw_words: bytes | tuple | None,
                 outcome: Any, fresh: Any, error_category: Any, error: Any,
                 request_started_at: Any, response_received_at: Any,
                 recorded_at: Any, observed_sequence: Any,
                 catalogue_id: Any, catalogue_version: Any, provenance: Any,
                 time_iso: str | None, raw_block_id: int,
                 extra: Any = None) -> None:
        self.block_name = block_name
        self.raw_words = raw_words
        self.outcome = outcome
        self.fresh = fresh
        self.error_category = error_category
        self.error = error
        self.request_started_at = request_started_at
        self.response_received_at = response_received_at
        self.recorded_at = recorded_at
        self.observed_sequence = observed_sequence
        self.catalogue_id = catalogue_id
        self.catalogue_version = catalogue_version
        self.provenance = provenance
        self.time_iso = time_iso
        self.raw_block_id = raw_block_id
        self.extra = extra

    def as_dict(self) -> dict[str, Any]:
        observation = {
            "block_name": self.block_name,
            "raw_words": unpack_raw_words(self.raw_words),
            "outcome": self.outcome,
            "fresh": self.fresh,
            "error_category": self.error_category,
            "error": self.error,
            "request_started_at": self.request_started_at,
            "response_received_at": self.response_received_at,
            "recorded_at": self.recorded_at,
            "observed_sequence": self.observed_sequence,
            "catalogue_id": self.catalogue_id,
            "catalogue_version": self.catalogue_version,
            "provenance": (thaw_value(self.provenance)
                           if self.provenance is not None else None),
            "raw_block_id": self.raw_block_id,
        }
        if self.extra is not None:
            extra = thaw_value(self.extra)
            if isinstance(extra, dict):
                observation.update(extra)
        return observation

    def recorded_time_key(self) -> str | None:
        return self.time_iso


class CompactRawCycle:
    """One acquisition cycle's retained raw blocks and completion time."""

    __slots__ = ("records", "generated_at")

    def __init__(self, records: dict[str, Any], generated_at: float) -> None:
        self.records = records
        self.generated_at = generated_at


def compact_observation(
        name: str, value: Mapping[str, Any], *, raw_block_id: int,
        time_iso: str | None,
        provenance_pool: dict[Any, Any] | None = None,
        string_pool: dict[str, str] | None = None,
        extra_frozen: Any = None) -> CompactRawObservation:
    """Build a compact observation from a raw blocks mapping."""
    def canonical_string(item: Any) -> Any:
        if isinstance(item, str) and string_pool is not None:
            return string_pool.setdefault(item, item)
        return item

    block_name = canonical_string(value.get("block_name", name))
    raw_words_value = value.get("raw_words")
    raw_words = pack_raw_words(
        raw_words_value if isinstance(raw_words_value, list) else None)
    extra_values = {
        key: item for key, item in value.items() if key not in _KNOWN_KEYS
    }
    if extra_frozen is None and extra_values:
        extra_frozen = freeze_value(extra_values)
    provenance_value = value.get("provenance")
    provenance = (
        share_frozen(provenance_value, provenance_pool)
        if provenance_value is not None else None)
    return CompactRawObservation(
        block_name=block_name,
        raw_words=raw_words,
        outcome=canonical_string(value.get("outcome")),
        fresh=value.get("fresh"),
        error_category=canonical_string(value.get("error_category")),
        error=canonical_string(value.get("error")),
        request_started_at=canonical_string(
            value.get("request_started_at")),
        response_received_at=canonical_string(
            value.get("response_received_at")),
        recorded_at=canonical_string(value.get("recorded_at")),
        observed_sequence=value.get("observed_sequence"),
        catalogue_id=canonical_string(value.get("catalogue_id")),
        catalogue_version=canonical_string(value.get("catalogue_version")),
        provenance=provenance,
        time_iso=time_iso,
        raw_block_id=raw_block_id,
        extra=extra_frozen,
    )
