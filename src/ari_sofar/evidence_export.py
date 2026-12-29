"""Shared, bounded evidence serialization for CLI and HTTP; never changes stored data."""
import csv
from datetime import datetime, timezone
import io
import json


RAW_COLUMNS = ("device_id", "cycle_id", "block_id", "block_name", "register_address",
               "register_count", "word_offset", "original_register_word", "request_timestamp",
               "response_timestamp", "communication_latency_ms", "catalogue_id",
               "catalogue_version", "catalogue_compatibility_status", "decoder_version",
               "communication_outcome", "decoding_outcome", "storage_outcome",
               "communication_error", "decoding_error", "storage_error")
DECODED_COLUMNS = ("device_id", "cycle_id", "block_id", "measurement_id", "name", "register_address",
                   "original_register_words", "cycle_started_at", "request_timestamp",
                   "response_timestamp", "communication_latency_ms", "catalogue_id",
                   "catalogue_version", "catalogue_compatibility_status", "decoder_version",
                   "semantic_status", "validation_status", "sign_status",
                   "cycle_communication_outcome", "communication_outcome",
                   "decoding_outcome", "storage_outcome", "value", "unit")
CALCULATED_COLUMNS = ("device_id", "cycle_id", "block_id", "response_received_at",
                      "channel", "quantity", "value", "unit", "origin", "calculated",
                      "estimated", "estimate_status", "formula", "location",
                      "source_location", "assumption", "source_qualified",
                      "calculation_eligibility", "calculation_version",
                      "sources_json", "source_qualifications_json", "derivation_json")
# Appended only for shared_snapshot exports; existing SQLite exports keep the
# exact historical column contract above.
PROVENANCE_COLUMNS = ("source", "resolution")
SHARED_DECODED_COLUMNS = DECODED_COLUMNS + PROVENANCE_COLUMNS
SHARED_RAW_COLUMNS = RAW_COLUMNS + PROVENANCE_COLUMNS


def _export_ts(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _shared_sample_time(sample):
    return (_export_ts(sample.get("recorded_at")) or
            _export_ts(sample.get("response_received_at")) or
            _export_ts(sample.get("request_started_at")))


def _within_export_window(sample, start, end):
    if start is None and end is None:
        return True
    stamp = _shared_sample_time(sample)
    if stamp is None:
        return False
    start_dt = _export_ts(start)
    end_dt = _export_ts(end)
    if start_dt is not None and stamp < start_dt:
        return False
    if end_dt is not None and stamp > end_dt:
        return False
    return True


def _shared_decoded_tuple(device_id, sample):
    source = sample.get("source") or "omarchy_summary"
    resolution = sample.get("resolution") or "raw_ram"
    recorded = sample.get("recorded_at") or sample.get("response_received_at")
    response_ts = sample.get("response_received_at") or recorded
    request_ts = sample.get("request_started_at")
    if resolution in ("minute", "hour", "day"):
        cycle_id = f"summary:{resolution}:{recorded}"
    else:
        sequence = sample.get("sequence")
        if sequence is None:
            sequence = sample.get("observed_sequence")
        cycle_id = (f"omarchy:{device_id}:{sequence}"
                    if sequence is not None else f"omarchy:{device_id}:ring")
    raw_words = sample.get("raw_words")
    original_words = json.dumps(raw_words) if isinstance(raw_words, list) else None
    outcome = sample.get("outcome")
    decoding = sample.get("quality")
    if decoding == "fresh_success":
        decoding = "success"
    return (
        sample.get("device_id") or device_id,
        cycle_id,
        sample.get("block_id"),
        sample.get("measurement_id"),
        sample.get("name"),
        sample.get("raw_address"),
        original_words,
        recorded,
        request_ts,
        response_ts,
        sample.get("communication_latency_ms"),
        sample.get("catalogue_id"),
        sample.get("catalogue_version"),
        sample.get("catalogue_compatibility_status"),
        sample.get("decoder_version"),
        sample.get("semantic_status"),
        sample.get("validation_status"),
        sample.get("sign_status"),
        outcome,
        outcome,
        decoding,
        sample.get("storage_outcome") or "not_persisted",
        sample.get("value"),
        sample.get("unit"),
        source,
        resolution,
    )


def _shared_decoded_lines(device_id, start, end, shared_history):
    samples = []
    for sample in shared_history.get("summaries") or []:
        if isinstance(sample, dict) and _within_export_window(sample, start, end):
            samples.append(sample)
    for sample in shared_history.get("ram_ring") or []:
        if isinstance(sample, dict) and _within_export_window(sample, start, end):
            samples.append(sample)
    samples.sort(key=lambda sample: (
        _shared_sample_time(sample) or datetime.min.replace(tzinfo=timezone.utc),
        str(sample.get("source") or ""),
        str(sample.get("resolution") or ""),
        str(sample.get("name") or ""),
        str(sample.get("measurement_id") or ""),
    ))
    writer_buffer = io.StringIO()
    writer = csv.writer(writer_buffer)
    writer.writerow(SHARED_DECODED_COLUMNS)
    yield writer_buffer.getvalue()
    writer_buffer.seek(0)
    writer_buffer.truncate()
    for sample in samples:
        writer.writerow(_shared_decoded_tuple(device_id, sample))
        yield writer_buffer.getvalue()
        writer_buffer.seek(0)
        writer_buffer.truncate()


def _ring_raw_block_records(device_id, samples, start, end):
    from .local_acquisition.plan import SPEC_BY_NAME
    groups = {}
    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        if sample.get("resolution") in ("minute", "hour", "day") or \
                sample.get("source") == "omarchy_summary":
            continue
        if not _within_export_window(sample, start, end):
            continue
        name = sample.get("block_name")
        if not name or name == "summary":
            continue
        sequence = sample.get("sequence")
        if sequence is None:
            sequence = sample.get("observed_sequence")
        key = (sequence, name)
        if key not in groups:
            groups[key] = sample
    records = []
    for (sequence, name), sample in groups.items():
        raw_words = sample.get("raw_words")
        if isinstance(raw_words, list):
            raw_words = list(raw_words)
        else:
            raw_words = None
        spec = SPEC_BY_NAME.get(name)
        register_address = spec.address if spec is not None else None
        register_count = (len(raw_words) if raw_words is not None else
                          (spec.count if spec is not None else 0))
        quality = sample.get("quality")
        decoding = "success" if quality == "fresh_success" else (quality or "not_run")
        error = sample.get("error")
        records.append({
            "device_id": sample.get("device_id") or device_id,
            "cycle_id": (f"omarchy:{device_id}:{sequence}"
                         if sequence is not None else f"omarchy:{device_id}:ring"),
            "block_id": None,
            "block_name": name,
            "register_address": register_address,
            "register_count": register_count,
            "raw_words": raw_words,
            "cycle_started_at": (sample.get("recorded_at") or
                                 sample.get("response_received_at")),
            "request_timestamp": sample.get("request_started_at"),
            "response_timestamp": sample.get("response_received_at"),
            "communication_latency_ms": sample.get("communication_latency_ms"),
            "catalogue_id": sample.get("catalogue_id"),
            "catalogue_version": sample.get("catalogue_version"),
            "catalogue_compatibility_status": sample.get(
                "catalogue_compatibility_status"),
            "decoder_version": sample.get("decoder_version"),
            "communication_outcome": sample.get("outcome"),
            "decoding_outcome": decoding,
            "storage_outcome": "not_persisted",
            "communication_error": error,
            "decoding_error": error if quality == "decode_error" else None,
            "storage_error": None,
            "source": sample.get("source") or "local_acquisition",
            "resolution": "raw_ram",
        })
    return records


def _persisted_raw_block_records(db, device_id, start, end):
    sql = """SELECT b.device_id,b.cycle_id,b.block_id,b.name,b.start_address,
      b.register_count,b.request_started_at,b.response_received_at,b.latency_ms,
      b.raw_words_json,b.catalogue_id,b.catalogue_version,b.decoder_version,
      b.outcome,b.decode_outcome,b.storage_outcome,b.error,b.decode_error,
      b.storage_error,c.catalogue_compatibility_status,c.started_at
      FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
      WHERE b.device_id=?"""
    params = [device_id]
    if start is not None:
        sql += " AND b.request_started_at>=? AND b.request_started_at<=?"
        params.extend((start, end))
    sql += " ORDER BY b.request_started_at,b.block_id"
    records = []
    for row in db.execute(sql, params):
        words = json.loads(row[9]) if row[9] is not None else None
        records.append({
            "device_id": row[0], "cycle_id": row[1], "block_id": row[2],
            "block_name": row[3], "register_address": row[4],
            "register_count": row[5], "raw_words": words,
            "cycle_started_at": row[20], "request_timestamp": row[6],
            "response_timestamp": row[7], "communication_latency_ms": row[8],
            "catalogue_id": row[10], "catalogue_version": row[11],
            "catalogue_compatibility_status": row[19],
            "decoder_version": row[12], "communication_outcome": row[13],
            "decoding_outcome": row[14], "storage_outcome": row[15],
            "communication_error": row[16], "decoding_error": row[17],
            "storage_error": row[18], "source": "viewer_sqlite",
            "resolution": "persisted_sqlite",
        })
    return records


def _intervals_overlap(first_start, first_end, second_start, second_end):
    if first_start is None or second_start is None:
        return False
    first_end = first_end or first_start
    second_end = second_end or second_start
    return first_start <= second_end and second_start <= first_end


def _merge_shared_raw_records(db, device_id, start, end, shared_history):
    ring = _ring_raw_block_records(
        device_id, shared_history.get("raw_ring") or [], start, end)
    persisted = _persisted_raw_block_records(db, device_id, start, end)
    ring_by_name = {}
    for record in ring:
        ring_by_name.setdefault(record["block_name"], []).append(record)
    kept_persisted = []
    for record in persisted:
        persisted_start = _export_ts(record.get("request_timestamp"))
        persisted_end = (_export_ts(record.get("response_timestamp")) or
                         persisted_start)
        overlapped = any(
            _intervals_overlap(
                persisted_start, persisted_end,
                _export_ts(ring_record.get("request_timestamp")),
                _export_ts(ring_record.get("response_timestamp")))
            for ring_record in ring_by_name.get(record["block_name"], ()))
        if not overlapped:
            kept_persisted.append(record)
    records = ring + kept_persisted
    records.sort(key=lambda record: (
        _export_ts(record.get("request_timestamp")) or
        datetime.min.replace(tzinfo=timezone.utc),
        str(record.get("block_name") or ""),
        str(record.get("cycle_id") or ""),
    ))
    return records


def _shared_raw_lines(db, device_id, format_, start, end, shared_history):
    records = _merge_shared_raw_records(
        db, device_id, start, end, shared_history)
    if format_ == "csv":
        writer_buffer = io.StringIO()
        writer = csv.writer(writer_buffer)
        writer.writerow(SHARED_RAW_COLUMNS)
        yield writer_buffer.getvalue()
        writer_buffer.seek(0)
        writer_buffer.truncate()
        for record in records:
            words = record["raw_words"]
            register_count = record["register_count"] or 0
            offsets = (range(max(register_count,
                                 len(words) if words is not None else 0))
                       if register_count or words else (None,))
            for offset in offsets:
                writer.writerow((
                    record["device_id"], record["cycle_id"], record["block_id"],
                    record["block_name"],
                    (record["register_address"] + offset
                     if record["register_address"] is not None and
                     offset is not None else record["register_address"]),
                    register_count, offset,
                    (words[offset] if words is not None and offset is not None
                     and offset < len(words) else None),
                    record["request_timestamp"], record["response_timestamp"],
                    record["communication_latency_ms"], record["catalogue_id"],
                    record["catalogue_version"],
                    record["catalogue_compatibility_status"],
                    record["decoder_version"],
                    record["communication_outcome"],
                    record["decoding_outcome"], record["storage_outcome"],
                    record["communication_error"], record["decoding_error"],
                    record["storage_error"], record["source"],
                    record["resolution"]))
                yield writer_buffer.getvalue()
                writer_buffer.seek(0)
                writer_buffer.truncate()
        return
    for record in records:
        yield json.dumps({
            "device_id": record["device_id"], "cycle_id": record["cycle_id"],
            "block_id": record["block_id"], "block_name": record["block_name"],
            "register_address": record["register_address"],
            "register_count": record["register_count"],
            "raw_words": record["raw_words"],
            "cycle_started_at": record["cycle_started_at"],
            "request_timestamp": record["request_timestamp"],
            "response_timestamp": record["response_timestamp"],
            "communication_latency_ms": record["communication_latency_ms"],
            "catalogue_id": record["catalogue_id"],
            "catalogue_version": record["catalogue_version"],
            "catalogue_compatibility_status":
                record["catalogue_compatibility_status"],
            "decoder_version": record["decoder_version"],
            "communication_outcome": record["communication_outcome"],
            "decoding_outcome": record["decoding_outcome"],
            "storage_outcome": record["storage_outcome"],
            "communication_error": record["communication_error"],
            "decoding_error": record["decoding_error"],
            "storage_error": record["storage_error"],
            "source": record["source"], "resolution": record["resolution"],
        }) + "\n"


def export_lines(db, device_id, layer="decoded", format_="csv", start=None, end=None,
                 *, shared_history=None):
    """Yield complete CSV lines or one raw block per JSONL line; timestamps inclusive.

    Decoded filters use the measurement's response timestamp; raw filters use the
    block's request timestamp, so failed requests with no response remain visible.
    shared_history is supplied only by the Viewer export route for explicitly
    discovered shared_snapshot devices.
    """
    if layer not in ("raw", "decoded", "calculated") or format_ not in ("csv", "jsonl") or (
            format_ == "jsonl" and layer == "decoded"):
        raise ValueError("Unsupported evidence export")
    if (start is None) != (end is None):
        raise ValueError("Both timestamps must be specified")
    if shared_history is not None and layer == "decoded":
        yield from _shared_decoded_lines(
            device_id, start, end, shared_history)
        return
    if shared_history is not None and layer == "raw":
        yield from _shared_raw_lines(
            db, device_id, format_, start, end, shared_history)
        return
    writer_buffer = io.StringIO()
    writer = csv.writer(writer_buffer)
    if format_ == "csv":
        writer.writerow({"raw": RAW_COLUMNS, "decoded": DECODED_COLUMNS,
                         "calculated": CALCULATED_COLUMNS}[layer])
        yield writer_buffer.getvalue()
        writer_buffer.seek(0)
        writer_buffer.truncate()
    if layer == "calculated":
        yield from _calculated_export_lines(db, device_id, format_, start, end)
        return
    if layer == "decoded":
        sql = """SELECT m.device_id,m.cycle_id,m.block_id,m.measurement_id,m.name,m.raw_address,
          m.raw_words_json,c.started_at,m.request_started_at,m.response_received_at,
          m.communication_latency_ms,m.catalogue_id,m.catalogue_version,
          c.catalogue_compatibility_status,m.decoder_version,m.semantic_status,
          m.validation_status,m.sign_status,c.communication_outcome,b.outcome,
          b.decode_outcome,b.storage_outcome,m.value,m.unit
          FROM measurements m JOIN cycles c ON c.cycle_id=m.cycle_id
          LEFT JOIN blocks b ON b.block_id=m.block_id
          WHERE m.device_id=?"""
        time_column = "m.response_received_at"
        ordering = "m.response_received_at,m.measurement_id"
    else:
        sql = """SELECT b.device_id,b.cycle_id,b.block_id,b.name,b.start_address,
          b.register_count,b.request_started_at,b.response_received_at,b.latency_ms,
          b.raw_words_json,b.catalogue_id,b.catalogue_version,b.decoder_version,
          b.outcome,b.decode_outcome,b.storage_outcome,b.error,b.decode_error,
          b.storage_error,c.catalogue_compatibility_status,c.started_at
          FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
          WHERE b.device_id=?"""
        time_column = "b.request_started_at"
        ordering = "b.request_started_at,b.block_id"
    params = [device_id]
    if start is not None:
        sql += f" AND {time_column}>=? AND {time_column}<=?"
        params.extend((start, end))
    cursor = db.execute(sql + f" ORDER BY {ordering}", params)
    while rows := cursor.fetchmany(250):
        for r in rows:
            if layer == "decoded":
                writer.writerow(tuple(r))
                yield writer_buffer.getvalue()
            else:
                words = json.loads(r[9]) if r[9] is not None else None
                if format_ == "jsonl":
                    yield json.dumps({
                        "device_id": r[0], "cycle_id": r[1], "block_id": r[2],
                        "block_name": r[3], "register_address": r[4], "register_count": r[5],
                        "raw_words": words, "cycle_started_at": r[20],
                        "request_timestamp": r[6], "response_timestamp": r[7],
                        "communication_latency_ms": r[8], "catalogue_id": r[10],
                        "catalogue_version": r[11], "catalogue_compatibility_status": r[19],
                        "decoder_version": r[12], "communication_outcome": r[13],
                        "decoding_outcome": r[14], "storage_outcome": r[15],
                        "communication_error": r[16], "decoding_error": r[17],
                        "storage_error": r[18]}) + "\n"
                else:
                    offsets = range(max(r[5], len(words) if words is not None else 0)) if r[5] or words else (None,)
                    for offset in offsets:
                        writer.writerow((r[0], r[1], r[2], r[3],
                            r[4] + offset if offset is not None else r[4], r[5], offset,
                            words[offset] if words is not None and offset is not None and offset < len(words) else None,
                            r[6], r[7], r[8], r[10], r[11], r[19], r[12],
                            r[13], r[14], r[15], r[16], r[17], r[18]))
                    yield writer_buffer.getvalue()
            writer_buffer.seek(0)
            writer_buffer.truncate()


def _calculated_csv_row(record):
    return (
        record["device_id"], record["cycle_id"], record["block_id"],
        record["response_received_at"], record["channel"], record["quantity"],
        record["value"], record["unit"], record["origin"], record["calculated"],
        record["estimated"], record["estimate_status"], record["formula"],
        record["location"], record["source_location"], record["assumption"],
        record["source_qualified"], record["calculation_eligibility"],
        record["calculation_version"],
        json.dumps(record["sources"], ensure_ascii=False),
        json.dumps(record["source_qualifications"], ensure_ascii=False),
        json.dumps(record["derivation"], ensure_ascii=False))


def _calculated_export_lines(db, device_id, format_, start, end):
    """Stream authoritative calculated/estimated quantities by recorded block.

    Reconstruction uses each cycle's own stored rows and same-block responses;
    source provenance and full-precision values are retained. Missing/failed
    intervals produce no synthetic calculation rows.
    """
    from .calculations import CALCULATION_VERSION
    from .derived import derived, operating_state_for_reference
    from .evidence import (MEASUREMENT_COLUMNS, calculation_inputs,
                           measurement_row, operating_state_timeline)

    sql = """SELECT b.block_id,b.cycle_id,b.response_received_at,b.name,
          c.completed_at,c.started_at
        FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
        WHERE b.device_id=? AND b.name IN ('ac','pv') AND b.outcome='success'
          AND b.response_received_at IS NOT NULL"""
    params = [device_id]
    if start is not None:
        sql += " AND b.response_received_at>=? AND b.response_received_at<=?"
        params.extend((start, end))
    sql += " ORDER BY b.response_received_at,b.block_id"
    writer_buffer = io.StringIO()
    writer = csv.writer(writer_buffer)
    block_cursor = db.cursor()
    block_cursor.execute(sql, params)
    while batch := block_cursor.fetchmany(100):
        cycle_ids = list({row[1] for row in batch})
        placeholders = ",".join("?" for _ in cycle_ids)
        measurement_rows = db.cursor().execute(
            f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.cycle_id IN ({placeholders})
                ORDER BY m.cycle_id,m.block_id,m.measurement_id""",
            (device_id, *cycle_ids)).fetchall()
        by_cycle = {}
        for row in measurement_rows:
            item = measurement_row(row)
            by_cycle.setdefault(item["cycle_id"], []).append(item)
        cycle_references = {}
        for row in batch:
            cycle_references.setdefault(
                row[1], row[4] or row[5] or row[2])
        references = list(cycle_references.values())
        timeline = (operating_state_timeline(
            db, device_id, min(references), max(references))
            if references else [])
        derived_by_cycle = {}
        for cycle_id, items in by_cycle.items():
            reference_time = cycle_references.get(cycle_id) or (
                items[0]["response_received_at"] if items else None)
            calculation_rows = list(items)
            state = operating_state_for_reference(timeline, reference_time)
            if state is not None and not any(
                    item["measurement_id"] == state["measurement_id"]
                    for item in calculation_rows):
                calculation_rows.append(state)
            derived_by_cycle[cycle_id] = derived(
                calculation_inputs(db, calculation_rows),
                reference_time=reference_time)
        for block_id, cycle_id, response_received_at, block_name, _, _ in batch:
            calculations = derived_by_cycle.get(cycle_id, {})
            for channel, calculation in calculations.items():
                if calculation.get("withheld") is True:
                    continue
                entries = calculation.get("sources") or []
                primary_block = entries[0].get("block_id") if entries else None
                if primary_block != block_id:
                    continue
                record = {
                    "device_id": device_id,
                    "cycle_id": cycle_id,
                    "block_id": block_id,
                    "response_received_at": response_received_at,
                    "channel": channel,
                    "quantity": calculation.get("quantity", channel),
                    "value": calculation.get("value"),
                    "unit": calculation.get("unit"),
                    "origin": calculation.get("origin", "calculated"),
                    "calculated": calculation.get("calculated", True),
                    "estimated": bool(calculation.get("estimated", False)),
                    "estimate_status": calculation.get("estimate_status", "not_estimated"),
                    "formula": calculation.get("formula"),
                    "location": calculation.get("location",
                                                calculation.get("source_location")),
                    "source_location": calculation.get("source_location"),
                    "assumption": calculation.get("assumption"),
                    "source_qualified": bool(calculation.get("source_qualified", False)),
                    "calculation_eligibility": calculation.get("calculation_eligibility"),
                    "calculation_version": calculation.get(
                        "calculation_version", CALCULATION_VERSION),
                    "sources": calculation.get("sources", []),
                    "source_qualifications": calculation.get("source_qualifications", []),
                    "derivation": calculation,
                }
                if format_ == "jsonl":
                    yield json.dumps(record, ensure_ascii=False) + "\n"
                else:
                    writer.writerow(_calculated_csv_row(record))
                    yield writer_buffer.getvalue()
                    writer_buffer.seek(0)
                    writer_buffer.truncate()
