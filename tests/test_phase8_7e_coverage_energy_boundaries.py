"""Phase 8.7E measurement coverage and energy boundary regressions (AUD-20/21).

Synthetic in-memory/temporary fixtures only. No serial port, gateway,
production database/config/service or /mnt access is used.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import tempfile
from pathlib import Path

import pytest

from ari_sofar.local_acquisition.ram_first import EnergyIntegrator
from test_phase8_2b_energy import _snapshot
from test_shared_acquisition import FakeClock, FakeReadTransport, _owner

BASE = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


def _owner_minutes(*, offset_s: int) -> dict[str, dict]:
    base = BASE + timedelta(seconds=offset_s)
    with tempfile.TemporaryDirectory() as directory:
        clock = FakeClock(base=base)
        owner, _ = _owner(
            Path(directory), FakeReadTransport(), clock,
            poll_interval_s=1.0, passive_fault_bms_interval_s=5.0)
        try:
            owner.run_cycle()
            for _ in range(245):
                clock.advance(1.0)
                owner.run_cycle()
            owner.runtime.flush(timeout=3.0)
            rows = owner.runtime.store.db.execute(
                """SELECT bucket_start, sample_count, covered_seconds,
                          gap_count, quality, first_seen_at, last_seen_at,
                          max_gap_s
                   FROM summary_rows WHERE resolution='minute'
                     AND channel='bms_soc' ORDER BY bucket_start""").fetchall()
            return {row["bucket_start"]: dict(row) for row in rows}
        finally:
            owner.close()


def test_aud20_uninterrupted_bms_acquisition_offsets_have_equal_bracketed_coverage():
    rows_00 = _owner_minutes(offset_s=0)
    rows_02 = _owner_minutes(offset_s=2)
    # Minute 1 and 2 are fully bracketed by captures before and after each
    # half-open minute start/end for both acquisition offsets.
    for minute in (
            BASE + timedelta(minutes=1), BASE + timedelta(minutes=2)):
        row_00 = rows_00[minute.isoformat()]
        row_02 = rows_02[minute.isoformat()]
        assert row_00["sample_count"] == row_02["sample_count"] == 12
        assert row_00["covered_seconds"] == pytest.approx(60.0)
        assert row_02["covered_seconds"] == pytest.approx(60.0)
        assert row_00["gap_count"] == row_02["gap_count"] == 0
        assert row_00["quality"] == row_02["quality"] == "complete"


def _capture_snapshot(sequence: int, capture_at: datetime,
                      generated: datetime, power_w: float) -> dict:
    snapshot = _snapshot(sequence, generated, battery_power=power_w)
    for block in snapshot["blocks"].values():
        if not isinstance(block, dict):
            continue
        block["request_started_at"] = capture_at.isoformat()
        block["response_received_at"] = capture_at.isoformat()
        block["observed_sequence"] = sequence
    return snapshot


def _ref_segment(p0: float, p1: float, dt: float) -> tuple[float, float]:
    """Independent analytic linear positive/negative energy in Wh."""
    if dt <= 0:
        return 0.0, 0.0
    if p0 >= 0 and p1 >= 0:
        return (p0 + p1) * dt / 2.0 / 3600.0, 0.0
    if p0 <= 0 and p1 <= 0:
        return 0.0, -(p0 + p1) * dt / 2.0 / 3600.0
    if p0 > 0 > p1:
        split = dt * p0 / (p0 - p1)
        return (p0 * split / 2.0 / 3600.0,
                (-p1) * (dt - split) / 2.0 / 3600.0)
    split = dt * (-p0) / (p1 - p0)
    return (p1 * (dt - split) / 2.0 / 3600.0,
            (-p0) * split / 2.0 / 3600.0)


def _reference_minute(captures: list[tuple[datetime, float]],
                      start: datetime, end: datetime,
                      *, max_gap_s: float = 5.0) -> tuple[float, float]:
    positive = negative = 0.0
    for (t0, p0), (t1, p1) in zip(captures, captures[1:]):
        total = (t1 - t0).total_seconds()
        if total <= 0 or total > max_gap_s:
            continue
        low = max(t0, start)
        high = min(t1, end)
        if high <= low:
            continue
        pa = p0 + (p1 - p0) * ((low - t0).total_seconds() / total)
        pb = p1 if high == t1 else (
            p0 + (p1 - p0) * ((high - t0).total_seconds() / total))
        pos, neg = _ref_segment(pa, pb, (high - low).total_seconds())
        positive += pos
        negative += neg
    return positive, negative


def test_aud21_publication_delay_energy_attribution_and_half_open_windows():
    # Captures at -2.2, -1.2, -0.2, 0.8, 1.8, 2.8 seconds around the minute
    # boundary; each snapshot is published 700 ms after physical capture, so
    # capture at -0.2 is published at +0.5 in the next minute.
    capture_powers = [
        (BASE - timedelta(seconds=2.2), 250.0),
        (BASE - timedelta(seconds=1.2), 250.0),
        (BASE - timedelta(seconds=0.2), 250.0),
        (BASE + timedelta(seconds=0.8), -50.0),
        (BASE + timedelta(seconds=1.8), -100.0),
        (BASE + timedelta(seconds=2.8), -100.0),
    ]
    integrator = EnergyIntegrator(device_id="inverter_home")
    completed = []
    prev_key = (BASE - timedelta(seconds=1)).replace(second=0).isoformat()
    for index, (capture_at, power_w) in enumerate(capture_powers, start=1):
        generated = capture_at + timedelta(seconds=0.7)
        rows, _ = integrator.ingest(
            _capture_snapshot(index, capture_at, generated, power_w),
            [], generated)
        completed.extend(rows)
        emitted_prev = [
            row for row in completed
            if row["channel"] == "integrated_battery_charge_wh" and
            row["bucket_start"] == prev_key]
        if capture_at < BASE:
            # Published late at +0.5 s, but no physical capture has yet
            # reached the minute end: the previous bucket must stay open.
            assert emitted_prev == []
        elif capture_at > BASE:
            # The first capture after the boundary brackets the tail and
            # seals the previous bucket exactly once.
            assert len(emitted_prev) == 1
    completed.extend(integrator.flush())
    rows = {row["bucket_start"]: row for row in completed
            if row["channel"] == "integrated_battery_charge_wh"}
    discharge_rows = {row["bucket_start"]: row for row in completed
                      if row["channel"] == "integrated_battery_discharge_wh"}
    prev_minute = (BASE - timedelta(seconds=1)).replace(second=0)
    next_minute = BASE.replace(second=0)
    for minute_start, minute_end in (
            (prev_minute, BASE), (next_minute, next_minute + timedelta(minutes=1))):
        key = minute_start.isoformat()
        ref_pos, ref_neg = _reference_minute(
            capture_powers, minute_start, minute_end)
        row = rows[key]
        dis = discharge_rows[key]
        assert row["delta_wh"] == pytest.approx(ref_pos, abs=1e-12)
        assert dis["delta_wh"] == pytest.approx(ref_neg, abs=1e-12)
        assert row["delta_start_at"] >= minute_start.isoformat()
        assert row["delta_end_at"] <= minute_end.isoformat()
        assert dis["delta_start_at"] >= minute_start.isoformat()
        assert dis["delta_end_at"] <= minute_end.isoformat()
    total_pos = (_reference_minute(
        capture_powers, prev_minute, BASE)[0] +
        _reference_minute(capture_powers, next_minute, next_minute +
                          timedelta(minutes=1))[0])
    total_neg = (_reference_minute(
        capture_powers, prev_minute, BASE)[1] +
        _reference_minute(capture_powers, next_minute, next_minute +
                          timedelta(minutes=1))[1])
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(total_pos, abs=1e-12)
    assert integrator.counters["integrated_battery_discharge_wh"]["value_wh"] == \
        pytest.approx(total_neg, abs=1e-12)
    assert sum(row["delta_wh"] for row in rows.values()) == pytest.approx(
        integrator.counters["integrated_battery_charge_wh"]["value_wh"],
        abs=1e-12)


# --- Phase 8.7E property checks against an independent reference ------------
from collections import defaultdict
from fractions import Fraction
import random

from ari_sofar.local_acquisition.ram_first import SummaryStore


def _exact_seconds(delta: timedelta) -> Fraction:
    return (Fraction(delta.days * 86400 + delta.seconds) +
            Fraction(delta.microseconds, 1_000_000))


def _exact_power(value: float) -> Fraction:
    return Fraction(str(float(value)))


def _linear_integral(p0: Fraction, p1: Fraction,
                     a: Fraction, b: Fraction) -> Fraction:
    slope = p1 - p0
    return p0 * (b - a) + slope * (b * b - a * a) / 2


def _exact_directional(p0: float | Fraction, p1: float | Fraction,
                       seconds: Fraction) -> tuple[Fraction, Fraction]:
    """Independent exact analytic piecewise-linear directional energy."""
    if seconds <= 0:
        return Fraction(0), Fraction(0)
    p0f = p0 if isinstance(p0, Fraction) else _exact_power(p0)
    p1f = p1 if isinstance(p1, Fraction) else _exact_power(p1)
    zero = Fraction(0)
    one = Fraction(1)
    factor = seconds / 3600
    if p0f >= 0 and p1f >= 0:
        return _linear_integral(p0f, p1f, zero, one) * factor, zero
    if p0f <= 0 and p1f <= 0:
        return zero, -_linear_integral(p0f, p1f, zero, one) * factor
    root = -p0f / (p1f - p0f)
    if p0f > 0:
        pos = _linear_integral(p0f, p1f, zero, root) * factor
        neg = -_linear_integral(p0f, p1f, root, one) * factor
    else:
        neg = -_linear_integral(p0f, p1f, zero, root) * factor
        pos = _linear_integral(p0f, p1f, root, one) * factor
    return pos, neg


def _reference_energy_minutes(
        captures: list[tuple[datetime, float]],
        *, max_gap_s: float = 5.0
) -> dict[datetime, dict]:
    result: dict[datetime, dict] = {}
    for (t0, p0), (t1, p1) in zip(captures, captures[1:]):
        total = _exact_seconds(t1 - t0)
        if total <= 0 or float(total) > max_gap_s:
            continue
        cursor = t0
        cursor_p = _exact_power(p0)
        boundary = t0.replace(second=0, microsecond=0) + timedelta(minutes=1)
        while cursor < t1:
            end = min(t1, boundary)
            if end <= cursor:
                boundary += timedelta(minutes=1)
                continue
            if end == t1:
                end_p = _exact_power(p1)
            else:
                fraction = _exact_seconds(end - t0) / total
                end_p = (_exact_power(p0) +
                         (_exact_power(p1) - _exact_power(p0)) * fraction)
            seconds = _exact_seconds(end - cursor)
            pos, neg = _exact_directional(cursor_p, end_p, seconds)
            minute = cursor.replace(second=0, microsecond=0)
            entry = result.setdefault(minute, {
                "positive": Fraction(0), "negative": Fraction(0),
                "net": Fraction(0), "covered": Fraction(0),
                "start": cursor, "end": end,
            })
            entry["positive"] += pos
            entry["negative"] += neg
            entry["net"] += pos - neg
            entry["covered"] += seconds
            entry["start"] = min(entry["start"], cursor)
            entry["end"] = max(entry["end"], end)
            cursor = end
            cursor_p = end_p
            if cursor >= boundary:
                boundary += timedelta(minutes=1)
    return result


def _capture_at(sequence: int, capture_at: datetime,
                generated: datetime, power_w: float) -> dict:
    return _capture_snapshot(sequence, capture_at, generated, power_w)


COUNTER_CHANNELS = (
    "integrated_battery_charge_wh",
    "integrated_battery_discharge_wh",
    "integrated_battery_net_wh",
)


@pytest.mark.parametrize("anchor", [
    datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc),   # minute
    datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc),   # hour
    datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc),    # day
    datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc),      # year
])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_property_energy_minute_hour_day_attribution_matches_reference(
        anchor, seed):
    rng = random.Random(seed * 1009 + anchor.toordinal())
    cadences = [0.25, 0.5, 1.0, 1.5, 2.0, 2.5, 4.0, 5.0]
    latencies = [0.0, 0.05, 0.7, 1.3, 2.6]
    cadence = cadences[(seed * 3 + anchor.hour + anchor.day) % len(cadences)]
    latency = latencies[(seed * 2 + anchor.month) % len(latencies)]
    before_s = rng.choice([0.1, 0.7, 2.3, 4.9, 7.4])
    start = anchor - timedelta(seconds=before_s)
    end = anchor + timedelta(seconds=127.3)
    pattern = (seed + anchor.month + anchor.day) % 4
    captures: list[tuple[datetime, float]] = []
    sequence = 0
    at = start
    while at <= end:
        sequence += 1
        if pattern == 0:
            power = 250.0
        elif pattern == 1:
            power = -180.0
        elif pattern == 2:
            # Signed ramp crossing zero multiple times across boundaries.
            fraction = (at - start).total_seconds() / (end - start).total_seconds()
            power = float(round((240.0 - 480.0 * fraction) / 10.0) * 10)
        else:
            power = float(rng.choice([-300, -120, -10, 0, 10, 150, 320]))
        captures.append((at, power))
        at += timedelta(seconds=cadence)
    integrator = EnergyIntegrator(device_id="inverter_home")
    completed_rows: list[dict] = []
    for index, (capture_time, power) in enumerate(captures, start=1):
        generated = capture_time + timedelta(seconds=latency)
        rows, _ = integrator.ingest(
            _capture_at(index, capture_time, generated, power),
            [], generated)
        for row in rows:
            if row["channel"] in COUNTER_CHANNELS:
                bucket_start = datetime.fromisoformat(row["bucket_start"])
                assert capture_time >= bucket_start + timedelta(minutes=1)
        completed_rows.extend(rows)
    completed_rows.extend(integrator.flush())
    by_channel: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in completed_rows:
        if row["channel"] in COUNTER_CHANNELS:
            assert row["bucket_start"] not in by_channel[row["channel"]]
            by_channel[row["channel"]][row["bucket_start"]] = row
    reference = _reference_energy_minutes(captures)
    assert reference
    first_minute = captures[0][0].replace(second=0, microsecond=0)
    last_minute = captures[-1][0].replace(second=0, microsecond=0)
    minutes = []
    cursor = first_minute
    while cursor <= last_minute:
        minutes.append(cursor)
        cursor += timedelta(minutes=1)
    for minute in minutes:
        key = minute.isoformat()
        minute_start = minute
        minute_end = minute + timedelta(minutes=1)
        expected = reference.get(minute)
        covered_expected = (float(expected["covered"])
                            if expected is not None else 0.0)
        for channel, field in (
                ("integrated_battery_charge_wh", "positive"),
                ("integrated_battery_discharge_wh", "negative"),
                ("integrated_battery_net_wh", "net")):
            row = by_channel[channel].get(key)
            if expected is None:
                # Minutes before the first or after the last capture have no
                # reference interval. A count-only boundary sample may still
                # produce a truthful zero-energy row, never fabricated energy.
                if row is not None:
                    assert row["delta_wh"] is None or \
                        row["delta_wh"] == pytest.approx(0.0, abs=1e-15)
                    assert row["covered_seconds"] == pytest.approx(0.0)
                continue
            assert row is not None, (anchor, seed, channel, minute)
            assert row["delta_wh"] == pytest.approx(
                float(expected[field]), abs=1e-12, rel=1e-9)
            assert row["covered_seconds"] == pytest.approx(
                covered_expected, abs=1e-6)
            if expected["end"] < minute_end:
                assert row["gap_count"] >= 1
            else:
                assert row["gap_count"] == 0
            if covered_expected >= 60.0 - 1e-9:
                assert row["quality"] == "complete"
                assert row["delta_start_at"] == minute_start.isoformat()
                assert row["delta_end_at"] == minute_end.isoformat()
            else:
                assert row["quality"] == "partial"
                parsed_start = datetime.fromisoformat(row["delta_start_at"])
                parsed_end = datetime.fromisoformat(row["delta_end_at"])
                assert parsed_start >= minute_start
                assert parsed_end <= minute_end
                assert parsed_start < parsed_end
                assert parsed_start == expected["start"]
                assert parsed_end == expected["end"]
            net_row = by_channel["integrated_battery_net_wh"][key]
            charge_row = by_channel["integrated_battery_charge_wh"][key]
            discharge_row = by_channel["integrated_battery_discharge_wh"][key]
            assert net_row["delta_wh"] == pytest.approx(
                charge_row["delta_wh"] - discharge_row["delta_wh"],
                abs=1e-12)
    for channel in COUNTER_CHANNELS:
        row_total = sum(
            row["delta_wh"] for row in by_channel[channel].values())
        assert row_total == pytest.approx(
            integrator.counters[channel]["value_wh"],
            abs=1e-12, rel=1e-9)
    assert by_channel["integrated_battery_net_wh"]
    assert sum(
        row["delta_wh"]
        for row in by_channel["integrated_battery_net_wh"].values()) == \
        pytest.approx(
            sum(row["delta_wh"]
                for row in by_channel["integrated_battery_charge_wh"].values()) -
            sum(row["delta_wh"]
                for row in by_channel["integrated_battery_discharge_wh"].values()),
            abs=1e-12)


@pytest.mark.parametrize("anchor,seed", [
    (datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc), 0),
    (datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc), 1),
    (datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc), 2),
    (datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc), 3),
])
def test_property_hour_day_rollups_preserve_exact_boundary_energy(
        tmp_path, anchor, seed):
    rng = random.Random(seed * 7919 + anchor.toordinal())
    cadence = 1.0
    latency = [0.0, 0.7, 1.3, 0.05][seed % 4]
    start = anchor - timedelta(seconds=rng.choice([0.4, 1.7, 3.2]))
    end = anchor + timedelta(seconds=126.5)
    captures: list[tuple[datetime, float]] = []
    at = start
    while at <= end:
        power = float(rng.choice([-260, -90, 0, 70, 210, 330]))
        captures.append((at, power))
        at += timedelta(seconds=cadence)
    integrator = EnergyIntegrator(device_id="inverter_home")
    rows: list[dict] = []
    for index, (capture_time, power) in enumerate(captures, start=1):
        generated = capture_time + timedelta(seconds=latency)
        completed, _ = integrator.ingest(
            _capture_at(index, capture_time, generated, power),
            [], generated)
        rows.extend(completed)
    rows.extend(integrator.flush())
    reference = _reference_energy_minutes(captures)
    store = SummaryStore(
        tmp_path / f"rollup-{seed}.sqlite3", device_id="inverter_home")
    try:
        store.write_minute(rows)
        for channel, field in (
                ("integrated_battery_charge_wh", "positive"),
                ("integrated_battery_discharge_wh", "negative")):
            # Sum reference over each UTC hour/day window and compare against
            # the persisted rollup rows (including year/day boundary anchor).
            for resolution, duration in (("hour", timedelta(hours=1)),
                                         ("day", timedelta(days=1))):
                db_rows = store.db.execute(
                    """SELECT * FROM summary_rows WHERE resolution=?
                       AND channel=? ORDER BY bucket_start""",
                    (resolution, channel)).fetchall()
                assert db_rows
                for db_row in db_rows:
                    bucket_start = datetime.fromisoformat(db_row["bucket_start"])
                    bucket_end = bucket_start + duration
                    expected = sum(
                        (float(entry[field])
                         for minute, entry in reference.items()
                         if bucket_start <= minute < bucket_end),
                        0.0)
                    assert float(db_row["delta_wh"]) == pytest.approx(
                        expected, abs=1e-11, rel=1e-9)
                    parsed_start = datetime.fromisoformat(
                        db_row["delta_start_at"])
                    parsed_end = datetime.fromisoformat(db_row["delta_end_at"])
                    assert parsed_start >= bucket_start
                    assert parsed_end <= bucket_end
                    assert parsed_start < parsed_end
            minute_rows = store.db.execute(
                """SELECT * FROM summary_rows WHERE resolution='minute'
                   AND channel=? ORDER BY bucket_start""",
                (channel,)).fetchall()
            assert sum(float(row["delta_wh"]) for row in minute_rows) == \
                pytest.approx(
                    integrator.counters[channel]["value_wh"],
                    abs=1e-11, rel=1e-9)
    finally:
        store.close()


def _bms_block(capture_at: datetime, observed_sequence: int, *,
               valid: bool) -> dict:
    return {
        "name": "bms_realtime", "address": 0x900E, "count": 8,
        "outcome": "success" if valid else "stale",
        "fresh": bool(valid),
        "raw_words": [70, 4000, 0, 25, 70, 99, 0, 0] if valid else None,
        "request_started_at": (capture_at.isoformat() if valid else None),
        "response_received_at": capture_at.isoformat(),
        "observed_sequence": observed_sequence,
    }


def _reference_coverage_minutes(
        events: list[tuple[datetime, bool]],
        minute_starts: list[datetime],
        *, max_gap_s: float = 5.0
) -> dict[datetime, dict]:
    coverage = {minute: Fraction(0) for minute in minute_starts}
    sample_counts = {minute: 0 for minute in minute_starts}
    gap_events: dict[datetime, bool] = {minute: False for minute in minute_starts}
    last_covered_end: dict[datetime, datetime | None] = {
        minute: None for minute in minute_starts}
    previous_valid: datetime | None = None

    def add_overlap(t0: datetime, t1: datetime) -> None:
        for minute in minute_starts:
            start = max(t0, minute)
            end = min(t1, minute + timedelta(minutes=1))
            if end > start:
                coverage[minute] += _exact_seconds(end - start)
                current = last_covered_end[minute]
                if current is None or end > current:
                    last_covered_end[minute] = end

    for event_time, valid in events:
        minute = event_time.replace(second=0, microsecond=0)
        if not valid:
            if previous_valid is not None:
                previous_minute = previous_valid.replace(
                    second=0, microsecond=0)
                gap_events.setdefault(previous_minute, False)
                gap_events[previous_minute] = True
            previous_valid = None
            continue
        if minute in sample_counts:
            sample_counts[minute] += 1
        if previous_valid is not None:
            delta = _exact_seconds(event_time - previous_valid)
            if 0 < float(delta) <= max_gap_s:
                add_overlap(previous_valid, event_time)
            else:
                gap_events.setdefault(minute, False)
                gap_events[minute] = True
        previous_valid = event_time
    return {
        minute: {
            "covered": float(coverage[minute]),
            "sample_count": sample_counts[minute],
            "gap_event": gap_events[minute],
            "last_covered_end": last_covered_end[minute],
        }
        for minute in minute_starts
    }


@pytest.mark.parametrize("anchor", [
    datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc),
    datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc),
    datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc),
])
@pytest.mark.parametrize("bms_cadence_s,offset_s,cycle_s,latency_s", [
    (5.0, 0.0, 1.0, 0.0),
    (5.0, 2.0, 1.0, 0.7),
    (2.5, 0.7, 0.5, 1.3),
    (4.0, 1.0, 1.0, 0.0),
    (7.0, 2.0, 1.0, 0.7),
])
def test_property_bms_coverage_offsets_latency_cadence_match_reference(
        anchor, bms_cadence_s, offset_s, cycle_s, latency_s):
    cycle_start = (anchor - timedelta(seconds=12.0) +
                   timedelta(seconds=offset_s))
    cycle_end = anchor + timedelta(seconds=132.0)
    events: list[tuple[datetime, bool]] = []
    integrator = EnergyIntegrator(device_id="inverter_home")
    completed_rows: list[dict] = []
    latest_bms_capture: datetime | None = None
    next_due = cycle_start
    observed_sequence = 0
    last_bms_at: datetime | None = None
    last_bms_valid = True
    cycle = 0
    cycle_time = cycle_start
    while cycle_time <= cycle_end:
        cycle += 1
        due = cycle_time + timedelta(microseconds=1) >= next_due
        if due:
            next_due += timedelta(seconds=bms_cadence_s)
            observed_sequence += 1
            last_bms_at = cycle_time
            last_bms_valid = True
            events.append((last_bms_at, True))
            if (latest_bms_capture is None or
                    last_bms_at > latest_bms_capture):
                latest_bms_capture = last_bms_at
        assert last_bms_at is not None
        snapshot = _snapshot(
            cycle, cycle_time + timedelta(seconds=latency_s),
            battery_power=100.0)
        generated = cycle_time + timedelta(seconds=latency_s)
        snapshot["generated_at"] = generated.isoformat()
        snapshot["blocks"]["bms_realtime"] = _bms_block(
            last_bms_at, observed_sequence, valid=last_bms_valid)
        samples = [{
            "name": "bms_soc", "value": 70.0,
            "outcome": "success", "fresh": True,
            "quality": "fresh_success",
            "response_received_at": last_bms_at.isoformat(),
        }] if last_bms_valid else [{
            "name": "bms_soc", "value": None,
            "outcome": "stale", "fresh": False,
            "quality": "stale",
            "response_received_at": last_bms_at.isoformat(),
        }]
        completed, _ = integrator.ingest(snapshot, samples, generated)
        for row in completed:
            if row["channel"] != "bms_soc":
                continue
            assert latest_bms_capture is not None
            assert latest_bms_capture >= (
                datetime.fromisoformat(row["bucket_start"]) +
                timedelta(minutes=1))
        completed_rows.extend(completed)
        cycle_time += timedelta(seconds=cycle_s)
    completed_rows.extend(integrator.flush())
    rows = {row["bucket_start"]: row for row in completed_rows
            if row["channel"] == "bms_soc"}
    minute_starts = []
    cursor = cycle_start.replace(second=0, microsecond=0)
    last_minute = (cycle_time - timedelta(seconds=cycle_s)).replace(
        second=0, microsecond=0)
    while cursor <= last_minute:
        minute_starts.append(cursor)
        cursor += timedelta(minutes=1)
    reference = _reference_coverage_minutes(events, minute_starts)
    for minute in minute_starts:
        key = minute.isoformat()
        expected = reference[minute]
        row = rows.get(key)
        if row is None:
            assert expected["covered"] == 0.0
            assert expected["sample_count"] == 0
            continue
        assert row["covered_seconds"] == pytest.approx(
            expected["covered"], abs=1e-6)
        assert row["sample_count"] == expected["sample_count"]
        if expected["covered"] > 0:
            parsed_start = datetime.fromisoformat(row["delta_start_at"])
            parsed_end = datetime.fromisoformat(row["delta_end_at"])
            assert parsed_start >= minute
            assert parsed_end <= minute + timedelta(minutes=1)
        trailing_gap = (
            expected["last_covered_end"] is None or
            expected["last_covered_end"] <
            minute + timedelta(minutes=1))
        if expected["gap_event"] or trailing_gap:
            assert row["gap_count"] >= 1
        if (row["gap_count"] == 0 and
                row["covered_seconds"] >= 48.0 - 1e-9):
            assert row["quality"] == "complete"
        else:
            assert row["quality"] != "complete"
    # Fully bracketed minute away from simulation edges is complete for every
    # offset/cadence <= 5 s/latency combination (AUD-20 property).
    for full_minute in (anchor, anchor + timedelta(minutes=1)):
        expected = reference[full_minute]
        if (bms_cadence_s <= 5.0 and
                expected["covered"] >= 60.0 - 1e-9 and
                not expected["gap_event"]):
            row = rows[full_minute.isoformat()]
            assert row["covered_seconds"] == pytest.approx(60.0)
            assert row["gap_count"] == 0
            assert row["quality"] == "complete"


def test_absent_source_block_explicitly_seals_open_channel_frame():
    anchor = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    capture_at = anchor - timedelta(seconds=10.0)
    integrator = EnergyIntegrator(device_id="inverter_home")
    snapshot = _snapshot(1, capture_at, battery_power=100.0)
    snapshot["blocks"]["bms_realtime"] = _bms_block(
        capture_at, 1, valid=True)
    samples = [{
        "name": "bms_soc", "value": 70.0,
        "outcome": "success", "fresh": True,
        "quality": "fresh_success",
        "response_received_at": capture_at.isoformat(),
    }]
    completed, _ = integrator.ingest(snapshot, samples, capture_at)
    # Block omitted in context snapshots after the minute boundary is explicit
    # missing evidence and seals the stale open frame instead of retaining it
    # indefinitely.
    for index in range(2, 8):
        generated = anchor + timedelta(seconds=index)
        later = _snapshot(index, generated, battery_power=100.0)
        rows, _ = integrator.ingest(later, [], generated)
        completed.extend(rows)
    previous_bucket = (anchor - timedelta(seconds=1)).replace(
        second=0, microsecond=0).isoformat()
    rows = [row for row in completed
            if row["channel"] == "bms_soc" and
            row["bucket_start"] == previous_bucket]
    assert len(rows) == 1
    assert rows[0]["sample_count"] == 1
    assert rows[0]["covered_seconds"] == 0.0
    assert rows[0]["gap_count"] >= 1
    assert rows[0]["quality"] == "partial"
    assert len(integrator._open_buckets) <= 1


def test_property_failed_bms_capture_and_gap_do_not_bridge_coverage():
    anchor = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    cycle_start = anchor - timedelta(seconds=10.0)
    cycle_end = anchor + timedelta(seconds=132.0)
    bms_cadence_s = 4.0
    failures = {
        anchor + timedelta(seconds=2.0),
        anchor + timedelta(seconds=66.0),
    }
    integrator = EnergyIntegrator(device_id="inverter_home")
    rows_completed: list[dict] = []
    events: list[tuple[datetime, bool]] = []
    next_due = cycle_start
    observed_sequence = 0
    last_bms_at: datetime | None = None
    last_valid = True
    cycle_time = cycle_start
    cycle = 0
    while cycle_time <= cycle_end:
        cycle += 1
        if cycle_time + timedelta(microseconds=1) >= next_due:
            next_due += timedelta(seconds=bms_cadence_s)
            observed_sequence += 1
            last_bms_at = cycle_time
            last_valid = cycle_time not in failures
            events.append((last_bms_at, last_valid))
        assert last_bms_at is not None
        generated = cycle_time
        snapshot = _snapshot(cycle, generated, battery_power=100.0)
        snapshot["blocks"]["bms_realtime"] = _bms_block(
            last_bms_at, observed_sequence, valid=last_valid)
        samples = [{
            "name": "bms_soc", "value": 70.0 if last_valid else None,
            "outcome": "success" if last_valid else "stale",
            "fresh": bool(last_valid),
            "quality": "fresh_success" if last_valid else "stale",
            "response_received_at": last_bms_at.isoformat(),
        }]
        completed, _ = integrator.ingest(snapshot, samples, generated)
        rows_completed.extend(completed)
        cycle_time += timedelta(seconds=1.0)
    rows_completed.extend(integrator.flush())
    rows = {row["bucket_start"]: row for row in rows_completed
            if row["channel"] == "bms_soc"}
    minute_starts = []
    cursor = cycle_start.replace(second=0, microsecond=0)
    last_minute = (cycle_time - timedelta(seconds=1.0)).replace(
        second=0, microsecond=0)
    while cursor <= last_minute:
        minute_starts.append(cursor)
        cursor += timedelta(minutes=1)
    reference = _reference_coverage_minutes(events, minute_starts)
    for minute in minute_starts:
        expected = reference[minute]
        row = rows.get(minute.isoformat())
        if row is None:
            assert expected["covered"] == 0.0
            assert expected["sample_count"] == 0
            continue
        assert row["covered_seconds"] == pytest.approx(
            expected["covered"], abs=1e-6)
        assert row["sample_count"] == expected["sample_count"]
        trailing_gap = (
            expected["last_covered_end"] is None or
            expected["last_covered_end"] <
            minute + timedelta(minutes=1))
        if expected["gap_event"] or trailing_gap:
            assert row["gap_count"] >= 1
        if (row["gap_count"] == 0 and
                row["covered_seconds"] >= 48.0 - 1e-9):
            assert row["quality"] == "complete"
        else:
            assert row["quality"] != "complete"
    assert sum(row["covered_seconds"] for row in rows.values()) < 180.0


def _counter_rows(rows: list[dict], channel: str) -> list[dict]:
    return [row for row in rows
            if row["channel"] == channel]


def test_rollback_and_out_of_order_captures_never_emit_duplicate_rows():
    anchor = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    # Cross-minute rollback after 12:02:10 back to 12:01:30, then 12:02:05.
    integrator = EnergyIntegrator(device_id="inverter_home")
    rows: list[dict] = []
    for sequence, (capture, generated) in enumerate([
            (anchor + timedelta(seconds=50), anchor + timedelta(seconds=50)),
            (anchor + timedelta(minutes=1, seconds=10),
             anchor + timedelta(minutes=1, seconds=10)),
            (anchor + timedelta(minutes=2, seconds=10),
             anchor + timedelta(minutes=2, seconds=10)),
            (anchor + timedelta(minutes=1, seconds=30),
             anchor + timedelta(minutes=1, seconds=30)),
            (anchor + timedelta(minutes=2, seconds=5),
             anchor + timedelta(minutes=2, seconds=5)),
    ], start=1):
        completed, _ = integrator.ingest(
            _capture_at(sequence, capture, generated, 100.0),
            [], generated)
        rows.extend(completed)
    rows.extend(integrator.flush())
    for channel in COUNTER_CHANNELS:
        channel_rows = _counter_rows(rows, channel)
        buckets = [row["bucket_start"] for row in channel_rows]
        assert len(buckets) == len(set(buckets)), (channel, buckets)
        assert sum(row["delta_wh"] for row in channel_rows) == pytest.approx(
            integrator.counters[channel]["value_wh"], abs=1e-12)
    # Out-of-order block capture (generated forward, capture timestamp older
    # than an already emitted minute) must not recreate/duplicate that minute.
    out_of_order = EnergyIntegrator(device_id="inverter_home")
    ooo_rows: list[dict] = []
    for sequence, (capture, generated) in enumerate([
            (anchor + timedelta(seconds=50), anchor + timedelta(seconds=50)),
            (anchor + timedelta(minutes=1, seconds=5),
             anchor + timedelta(minutes=1, seconds=5)),
            (anchor + timedelta(seconds=30),
             anchor + timedelta(minutes=1, seconds=10)),
    ], start=1):
        completed, _ = out_of_order.ingest(
            _capture_at(sequence, capture, generated, -100.0),
            [], generated)
        ooo_rows.extend(completed)
    ooo_rows.extend(out_of_order.flush())
    charge = _counter_rows(ooo_rows, "integrated_battery_discharge_wh")
    buckets = [row["bucket_start"] for row in charge]
    assert len(buckets) == len(set(buckets)), buckets
    assert buckets.count((anchor).isoformat()) == 1
    current = next(row for row in charge
                   if row["bucket_start"] == (
                       anchor + timedelta(minutes=1)).isoformat())
    details = current["quality_details"]
    assert current["gap_count"] >= 1 or details["reset_count"] >= 1
    assert sum(row["delta_wh"] for row in charge) == pytest.approx(
        out_of_order.counters[
            "integrated_battery_discharge_wh"]["value_wh"],
        abs=1e-12)


def test_pcu_bucket_finalization_is_not_reemitted_while_other_frame_open():
    anchor = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    integrator = EnergyIntegrator(device_id="inverter_home")
    integrator.record_pcu_module_sample(
        1, 50.0, captured_at=anchor + timedelta(seconds=30),
        valid=True, max_gap_s=90.0)
    snapshot1 = _snapshot(1, anchor + timedelta(seconds=30), battery_power=100.0)
    snapshot1["pcu_dual"] = {
        "enabled": True, "modules": {"1": {"data": {"identity": {}}}}}
    rows, _ = integrator.ingest(
        snapshot1, [], anchor + timedelta(seconds=30))
    # Seal PCU capture bucket with next capture but keep non-PCU frame open
    # by republishing cached blocks at later generated times.
    integrator.record_pcu_module_sample(
        1, 50.0, captured_at=anchor + timedelta(seconds=70),
        valid=True, max_gap_s=90.0)
    completed: list[dict] = list(rows)
    for sequence, generated in (
            (2, anchor + timedelta(seconds=71)),
            (3, anchor + timedelta(seconds=72))):
        cached = json.loads(json.dumps(snapshot1))
        cached["sequence"] = sequence
        cached["generated_at"] = generated.isoformat()
        completed_now, _ = integrator.ingest(cached, [], generated)
        completed.extend(completed_now)
    pcu_rows = [row for row in completed
                if row["channel"] == "integrated_pcu_1_lv_net_wh" and
                row["bucket_start"] == anchor.isoformat()]
    assert len(pcu_rows) == 1
    assert pcu_rows[0]["quality"] != "missing"
    completed.extend(integrator.flush())
    pcu_final = [row for row in completed
                 if row["channel"] == "integrated_pcu_1_lv_net_wh" and
                 row["bucket_start"] == anchor.isoformat()]
    assert len(pcu_final) == 1


@pytest.mark.parametrize("outcome", ["stale", "unsupported_by_mask"])
def test_present_stale_or_gated_block_does_not_retain_frames_forever(outcome):
    anchor = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    old_capture = anchor - timedelta(seconds=10.0)
    integrator = EnergyIntegrator(device_id="inverter_home")
    first = _snapshot(1, old_capture, battery_power=100.0)
    first["blocks"]["bms_realtime"] = _bms_block(
        old_capture, 1, valid=True)
    samples = [{
        "name": "bms_soc", "value": 70.0,
        "outcome": "success", "fresh": True,
        "quality": "fresh_success",
        "response_received_at": old_capture.isoformat(),
    }]
    completed, _ = integrator.ingest(first, samples, old_capture)
    stale_block = _bms_block(old_capture, 1, valid=False)
    stale_block.update({
        "outcome": outcome,
        "fresh": False,
        "raw_words": None,
        "request_started_at": None,
        "response_received_at": old_capture.isoformat(),
        "observed_sequence": 1,
    })
    rows: list[dict] = list(completed)
    for sequence in range(2, 12):
        generated = anchor + timedelta(seconds=(sequence - 2) * 30.0)
        snapshot = _snapshot(sequence, generated, battery_power=100.0)
        snapshot["blocks"]["bms_realtime"] = dict(stale_block)
        completed_now, _ = integrator.ingest(
            snapshot, [{
                "name": "bms_soc", "value": None,
                "outcome": outcome, "fresh": False,
                "quality": "stale",
                "response_received_at": old_capture.isoformat(),
            }], generated)
        rows.extend(completed_now)
    assert len(integrator._open_buckets) <= 1
    bms_rows = [row for row in rows if row["channel"] == "bms_soc"]
    bucket_list = [row["bucket_start"] for row in bms_rows]
    assert len(bucket_list) == len(set(bucket_list))
    assert bms_rows


def test_checkpoint_roundtrips_open_frames_and_absent_evidence(tmp_path):
    from ari_sofar.local_acquisition.ram_first import (
        _energy_checkpoint_checksum, load_energy_checkpoint,
    )
    anchor = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    integrator = EnergyIntegrator(device_id="inverter_home")
    capture_at = anchor + timedelta(seconds=10)
    snapshot = _snapshot(1, capture_at, battery_power=100.0)
    snapshot["blocks"]["bms_realtime"] = _bms_block(
        capture_at, 1, valid=True)
    integrator.ingest(snapshot, [{
        "name": "bms_soc", "value": 70.0,
        "outcome": "success", "fresh": True,
        "quality": "fresh_success",
        "response_received_at": capture_at.isoformat(),
    }], capture_at)
    # Absence evidence in same minute remains pending for checkpoint.
    absent_at = anchor + timedelta(seconds=20)
    integrator.ingest(
        _snapshot(2, absent_at, battery_power=100.0), [], absent_at)
    checkpoint = integrator.checkpoint()
    assert checkpoint["open_buckets"]
    assert checkpoint["channel_last_seen_at"]
    assert checkpoint["channel_absent_after"]["bms_soc"] == absent_at.isoformat()
    path = tmp_path / "energy.json"
    path.write_text(json.dumps(checkpoint))
    loaded, recovery = load_energy_checkpoint(path, "inverter_home")
    assert recovery["status"] == "loaded_v2" and loaded is not None
    restored = EnergyIntegrator(device_id="inverter_home", checkpoint=loaded)
    assert restored.bucket_start == anchor
    completed = restored.flush()
    bms = [row for row in completed if row["channel"] == "bms_soc"]
    assert len(bms) == 1
    assert bms[0]["covered_seconds"] == 0.0
    # Legacy v2 payload with only single-bucket state still restores.
    legacy = json.loads(json.dumps(checkpoint))
    legacy.pop("open_buckets")
    legacy.pop("channel_last_seen_at")
    legacy.pop("channel_absent_after", None)
    legacy["checksum"] = _energy_checkpoint_checksum(legacy)
    legacy_path = tmp_path / "legacy-v2.json"
    legacy_path.write_text(json.dumps(legacy))
    loaded_legacy, recovery_legacy = load_energy_checkpoint(
        legacy_path, "inverter_home")
    assert recovery_legacy["status"] == "loaded_v2"
    restored_legacy = EnergyIntegrator(
        device_id="inverter_home", checkpoint=loaded_legacy)
    assert restored_legacy.bucket_start == anchor
    assert restored_legacy.bucket_stats
    # Non-minute frame keys are rejected fail-closed.
    malformed = json.loads(json.dumps(checkpoint))
    malformed["open_buckets"] = {
        (anchor + timedelta(seconds=30)).isoformat(): {
            "bucket_stats": {}, "bucket_observed": True,
            "bucket_failed": False, "finalized": [],
        }
    }
    malformed["checksum"] = _energy_checkpoint_checksum(malformed)
    bad_path = tmp_path / "malformed.json"
    bad_path.write_text(json.dumps(malformed))
    loaded_bad, recovery_bad = load_energy_checkpoint(
        bad_path, "inverter_home")
    assert loaded_bad is None
    assert recovery_bad["status"] == "corrupt_structure"


def test_pcu_late_capture_into_finalized_minute_does_not_rewind_continuity():
    anchor = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    integrator = EnergyIntegrator(device_id="inverter_home")
    rows: list[dict] = []
    integrator.record_pcu_module_sample(
        1, 0.0, captured_at=anchor, valid=True, max_gap_s=90.0)
    integrator.record_pcu_module_sample(
        1, 60.0, captured_at=anchor + timedelta(minutes=1),
        valid=True, max_gap_s=90.0)
    completed, _ = integrator.ingest(
        _snapshot(1, anchor + timedelta(minutes=1, seconds=5)),
        [], anchor + timedelta(minutes=1, seconds=5))
    rows.extend(completed)
    integrator.record_pcu_module_sample(
        1, 60.0, captured_at=anchor + timedelta(minutes=2),
        valid=True, max_gap_s=90.0)
    completed, _ = integrator.ingest(
        _snapshot(2, anchor + timedelta(minutes=2, seconds=5)),
        [], anchor + timedelta(minutes=2, seconds=5))
    rows.extend(completed)
    channel = "integrated_pcu_1_lv_charge_wh"
    expected_before = 0.5 + 1.0
    assert integrator.counters[channel]["value_wh"] == pytest.approx(
        expected_before, abs=1e-12)
    # Late capture belongs to the already-finalized 12:01 minute.
    integrator.record_pcu_module_sample(
        1, 100.0, captured_at=anchor + timedelta(minutes=1, seconds=30),
        valid=True, max_gap_s=90.0)
    integrator.record_pcu_module_sample(
        1, 60.0, captured_at=anchor + timedelta(minutes=2, seconds=10),
        valid=True, max_gap_s=90.0)
    expected_extra = 60.0 * 10.0 / 3600.0
    assert integrator.counters[channel]["value_wh"] == pytest.approx(
        expected_before + expected_extra, abs=1e-12)
    rows.extend(integrator.flush())
    pcu_rows = [row for row in rows if row["channel"] == channel]
    buckets = [row["bucket_start"] for row in pcu_rows]
    assert len(buckets) == len(set(buckets)), buckets
    assert sum(row["delta_wh"] for row in pcu_rows) == pytest.approx(
        integrator.counters[channel]["value_wh"], abs=1e-12)
    late_minute = next(
        row for row in pcu_rows
        if row["bucket_start"] == (
            anchor + timedelta(minutes=2)).isoformat())
    assert (late_minute["gap_count"] >= 1 or
            late_minute["quality_details"].get("reset_count", 0) >= 1)
