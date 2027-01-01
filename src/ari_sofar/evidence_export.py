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
CALCULATED_COLUMNS = ("device_id", "cycle_id", "block_id", "response_received_at",
                      "channel", "quantity", "value", "unit", "origin", "calculated",
                      "estimated", "estimate_status", "formula", "location",
                      "source_location", "assumption", "source_qualified",
                      "calculation_eligibility", "calculation_version",
                      "sources_json", "source_qualifications_json", "derivation_json")


def export_lines(db, device_id, layer="decoded", format_="csv", start=None, end=None):
    """Yield complete CSV lines or one raw block per JSONL line; timestamps inclusive.

    Decoded filters use the measurement's response timestamp; raw filters use the
    block's request timestamp, so failed requests with no response remain visible.
    """
    if layer not in ("raw", "decoded", "calculated") or format_ not in ("csv", "jsonl") or (
            format_ == "jsonl" and layer == "decoded"):
        raise ValueError("Unsupported evidence export")
    if (start is None) != (end is None):
        raise ValueError("Both timestamps must be specified")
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


def export_counts(db, device_id, layer="decoded", start=None, end=None):
    """Count records available for an export interval without materializing rows.

    Uses the same device/window/layer timestamp semantics as :func:`export_lines`.
    Decoded rows are measurements by response timestamp; raw rows are blocks by
    request timestamp; calculated exports are sourced from successful AC/PV
    blocks by response timestamp (the lightweight preflight count, not a full
    derived reconstruction). No data is modified and no synthetic rows are added.
    """
    if layer not in ("decoded", "raw", "calculated"):
        raise ValueError("Unsupported export layer")
    if (start is None) != (end is None):
        raise ValueError("Both timestamps must be specified")

    def where(column):
        clause, params = "", [device_id]
        if start is not None:
            clause = f" AND {column}>=? AND {column}<=?"
            params.extend((start, end))
        return clause, params

    decoded_clause, decoded_params = where("m.response_received_at")
    decoded = db.execute(
        "SELECT count(*) FROM measurements m WHERE m.device_id=?" + decoded_clause,
        decoded_params).fetchone()[0]
    raw_clause, raw_params = where("b.request_started_at")
    raw = db.execute(
        "SELECT count(*) FROM blocks b WHERE b.device_id=?" + raw_clause,
        raw_params).fetchone()[0]
    calc_clause, calc_params = where("b.response_received_at")
    calculated = db.execute(
        """SELECT count(*) FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
           WHERE b.device_id=? AND b.name IN ('ac','pv') AND b.outcome='success'
             AND b.response_received_at IS NOT NULL""" + calc_clause,
        calc_params).fetchone()[0]
    counts = {
        "decoded_samples": decoded,
        "raw_blocks": raw,
        "calculated_source_blocks": calculated,
    }
    count_key = {"decoded": "decoded_samples", "raw": "raw_blocks",
                 "calculated": "calculated_source_blocks"}[layer]
    unit = {"decoded": "samples", "raw": "raw blocks",
            "calculated": "calculated source blocks"}[layer]
    return {
        **counts,
        "layer": layer,
        "sample_count": counts[count_key],
        "sample_unit": unit,
    }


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
