"""Offline capture ingestion and CHINT decoding.

Raw frames and exchanges are persisted before the decoder runs. A capture can be
a synthetic fixture or a replay of traffic obtained by an external passive tap;
the source label is retained for every observation through its session.
"""
from datetime import datetime, timezone
import hashlib

from .catalogue import MeterCatalogue
from .decoder import (decode_value, primary_candidate, ratio_context)
from .registry import MeterSource
from .rtu import PassiveRtuReceiver, iter_capture_records
from .store import MeterStore


def _session_id(meter: MeterSource, source_label: str, started_at: str,
                records: list[tuple]) -> str:
    digest = hashlib.sha256()
    digest.update(meter.meter_id.encode())
    digest.update(source_label.encode())
    digest.update(started_at.encode())
    for at, direction, raw in records:
        digest.update(at.isoformat().encode())
        digest.update(direction.encode())
        digest.update(raw)
    return f"meter-session-{digest.hexdigest()[:24]}"


def ingest_capture(store: MeterStore, meter: MeterSource, catalogue: MeterCatalogue,
                   records, *, mode: str = "offline_replay",
                   source_label: str = "synthetic_fixture",
                   session_id: str | None = None,
                   notes: str | None = None,
                   interface: str | None = None,
                   isolation: str | None = None,
                   serial_parameters: dict | None = None,
                   receiver: PassiveRtuReceiver | None = None) -> dict:
    parsed_records = list(iter_capture_records(records))
    if not parsed_records:
        raise ValueError("Capture contains no frames")
    started = parsed_records[0][0]
    session = session_id or _session_id(meter, source_label, started.isoformat(),
                                        parsed_records)
    store.ensure_source(meter, catalogue)
    store.begin_session(session_id=session, meter=meter, catalogue=catalogue,
                        mode=mode, source_label=source_label,
                        started_at=started.isoformat(), interface=interface,
                        isolation=isolation, serial_parameters=serial_parameters,
                        notes=notes)
    receiver = receiver or PassiveRtuReceiver()
    frame_ids: dict[int, int] = {}
    exchange_ids: dict[int, int] = {}
    persisted_frames = persisted_exchanges = 0

    def persist():
        nonlocal persisted_frames, persisted_exchanges
        for frame in receiver.frames[persisted_frames:]:
            frame_ids[frame.seq] = store.add_frame(session, frame)
        persisted_frames = len(receiver.frames)
        for exchange in receiver.exchanges[persisted_exchanges:]:
            exchange_ids[id(exchange)] = store.add_exchange(
                session, meter.meter_id, exchange, frame_ids)
        persisted_exchanges = len(receiver.exchanges)

    for at, direction, raw in parsed_records:
        receiver.feed(at, direction, raw)
        persist()
    receiver.flush(parsed_records[-1][0])
    persist()

    # Decode only after every raw frame and association is committed.
    decoded_rows = []
    covered_addresses = set()
    for exchange in receiver.exchanges:
        if exchange.outcome != "success" or not exchange.response or \
                exchange.response.words is None or exchange.start_address is None:
            continue
        words = exchange.response.words
        definitions = catalogue.contained_in(exchange.start_address, len(words))
        for definition in definitions:
            offset = definition.address - exchange.start_address
            register_words = words[offset:offset + definition.count]
            covered_addresses.update(range(definition.address,
                                           definition.address + definition.count))
            decoded = decode_value(definition, register_words)
            decoded_rows.append({
                "exchange": exchange,
                "register": definition,
                "raw_words": register_words,
                "decoded": decoded,
            })

    ratio_rows = [{
        "register_id": row["register"].id,
        "value_secondary": row["decoded"].value,
        "raw_words": row["raw_words"],
        "observed_at": row["exchange"].response.observed_at.isoformat(),
    } for row in decoded_rows if row["register"].id in
        ("meter_ct_ratio", "meter_pt_ratio")]
    ratios = ratio_context(ratio_rows)

    stored_observations = 0
    decode_failures = 0
    for row in decoded_rows:
        exchange = row["exchange"]
        exchange_id = exchange_ids[id(exchange)]
        primary = primary_candidate(row["register"], row["decoded"].value, ratios)
        store.add_observation(
            exchange_id=exchange_id, session_id=session, meter_id=meter.meter_id,
            register=row["register"], words=row["raw_words"],
            decoded=row["decoded"], primary=primary, ratios=ratios,
            observed_at=exchange.response.observed_at.isoformat(),
            catalogue=catalogue)
        stored_observations += 1
        if row["decoded"].decode_status != "ok":
            decode_failures += 1

    observed_ids = {row["register"].id for row in decoded_rows}
    diagnostics = receiver.diagnostics()
    diagnostics.update({
        "source_label": source_label,
        "synthetic": source_label == "synthetic_fixture",
        "mode": mode,
        "ratio_status": ratios.status,
        "ratio_ir_at": ratios.ir_at,
        "ratio_ur_at": ratios.ur_at,
        "ratio_note": ratios.note,
        "observations_stored": stored_observations,
        "decode_failures": decode_failures,
        "observed_register_ids": sorted(observed_ids),
        "missing_register_ids": sorted({d.id for d in catalogue.definitions
                                        if d.id not in observed_ids}),
        "observed_definition_fraction": (len(observed_ids) /
                                         max(1, len(catalogue.definitions))),
        "observed_address_count": len(covered_addresses),
        "observations_are_synthetic": source_label == "synthetic_fixture",
        "primary_values_qualified": 0,
        "calculation_eligible_observations": 0,
    })
    store.finish_session(session, parsed_records[-1][0].isoformat(), diagnostics)
    return {
        "session_id": session,
        "meter_id": meter.meter_id,
        "mode": mode,
        "source_label": source_label,
        "started_at": started.isoformat(),
        "ended_at": parsed_records[-1][0].isoformat(),
        "frames": len(receiver.frames),
        "exchanges": len(receiver.exchanges),
        "observations": stored_observations,
        "diagnostics": diagnostics,
    }


def replay_file(store: MeterStore, meter: MeterSource, catalogue: MeterCatalogue,
                path, **kwargs) -> dict:
    import json
    from pathlib import Path
    records = []
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return ingest_capture(store, meter, catalogue, records, **kwargs)
