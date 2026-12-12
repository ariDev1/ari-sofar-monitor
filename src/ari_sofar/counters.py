"""Counter endpoint comparison policy shared by the web API and offline tools.

One implementation keeps the accepted safeguards identical everywhere:
compatible catalogue/definition/decoder/unit identities, successful reads,
strictly increasing timestamps, daily-counter boundaries, and no inferred
rollover. An unexplained decrease is never reported as an energy increment.
"""
from datetime import datetime
from decimal import Decimal

DAILY_STATE = "daily_reset_boundary"
RESET_STATE = "reset_or_rollover_unresolved"
INCREMENT_STATE = "observed_increment_semantics_unverified"


def counter_identity(snapshot, block):
    """Everything that must match before two endpoints are comparable.

    ``snapshot`` supplies the catalogue identity recorded with the auxiliary
    snapshot; ``block`` supplies the definition source, decoder version,
    parameter and unit stored with the raw block.
    """
    def read(source, key):
        try:
            return source[key]
        except (KeyError, TypeError, IndexError):
            return getattr(source, key, None)
    return (read(snapshot, "catalogue_id"), read(snapshot, "catalogue_version"),
            read(block, "definition_source"), read(block, "decoder_version"),
            read(block, "parameter_id"), read(block, "unit"))


def _parse(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def compare_counter_endpoints(*, earlier_snapshot, later_snapshot, first, last):
    """Compare two stored counter endpoints without assuming continuity.

    ``first``/``last`` are mappings (or rows) with ``parameter_id``,
    ``block_id``, ``outcome``, ``raw_words``, ``value``, ``unit``,
    ``definition_source``, ``decoder_version`` and ``response_received_at``.
    """
    result = {
        "parameter_id": last["parameter_id"],
        "start_block_id": first["block_id"],
        "end_block_id": last["block_id"],
        "start_raw_words": first["raw_words"],
        "end_raw_words": last["raw_words"],
        "start_value": first["value"],
        "end_value": last["value"],
        "unit": last["unit"],
        "start_observed_at": first["response_received_at"],
        "end_observed_at": last["response_received_at"],
        "difference": None,
        "duration_seconds": None,
        "state": "unavailable",
    }
    if first["outcome"] != "success" or last["outcome"] != "success":
        return result
    if counter_identity(earlier_snapshot, first) != counter_identity(later_snapshot, last):
        result["state"] = "not_comparable"
        return result
    start, end = _parse(first["response_received_at"]), _parse(last["response_received_at"])
    if start is None or end is None or end <= start:
        result["state"] = "invalid_interval"
        return result
    # A daily counter legitimately restarts at the day boundary; crossing that
    # boundary is not an increment and not a fault.
    if (str(last["parameter_id"]).endswith("_daily")
            and start.date() != end.date()):
        result["state"] = DAILY_STATE
        result["duration_seconds"] = (end - start).total_seconds()
        return result
    if first["value"] is None or last["value"] is None:
        result["state"] = "decode_unavailable"
        return result
    difference = Decimal(str(last["value"])) - Decimal(str(first["value"]))
    result["difference"] = str(difference)
    result["duration_seconds"] = (end - start).total_seconds()
    result["state"] = (RESET_STATE if difference < 0 else INCREMENT_STATE)
    return result
