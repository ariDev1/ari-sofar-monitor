"""Shared, bounded evidence serialization for CLI and HTTP; never changes stored data."""
import csv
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


def export_lines(db, device_id, layer="decoded", format_="csv", start=None, end=None):
    """Yield complete CSV lines or one raw block per JSONL line; timestamps inclusive.

    Decoded filters use the measurement's response timestamp; raw filters use the
    block's request timestamp, so failed requests with no response remain visible.
    """
    if layer not in ("raw", "decoded") or format_ not in ("csv", "jsonl") or (
            format_ == "jsonl" and layer != "raw"):
        raise ValueError("Unsupported evidence export")
    if (start is None) != (end is None):
        raise ValueError("Both timestamps must be specified")
    writer_buffer = io.StringIO()
    writer = csv.writer(writer_buffer)
    if format_ == "csv":
        writer.writerow(RAW_COLUMNS if layer == "raw" else DECODED_COLUMNS)
        yield writer_buffer.getvalue()
        writer_buffer.seek(0)
        writer_buffer.truncate()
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
