import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ari_sofar.chint.capture import (CaptureLimits, PassiveFrameAssembler,
                                     ReceiveOnlyByteSource, capture_records_from_chunks,
                                     capture_stream, open_read_only_source)
from ari_sofar.chint.catalogue import load_meter_catalogue
from ari_sofar.chint.ingest import replay_file
from ari_sofar.chint.registry import load_meter_registry
from ari_sofar.chint.rtu import crc16
from ari_sofar.chint.store import MeterStore
from ari_sofar.cli import main

ROOT = Path(__file__).parents[1]


def request(start=0x2012, count=2, slave=1):
    body = bytes([slave, 3]) + start.to_bytes(2, "big") + count.to_bytes(2, "big")
    return body + crc16(body).to_bytes(2, "little")


def response(words=(0, 1), slave=1):
    data = b"".join(word.to_bytes(2, "big") for word in words)
    body = bytes([slave, 3, len(data)]) + data
    return body + crc16(body).to_bytes(2, "little")


def response_exception(code=2, slave=1):
    body = bytes([slave, 0x83, code])
    return body + crc16(body).to_bytes(2, "little")


class FakeClock:
    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class ChunkSource(ReceiveOnlyByteSource):
    """Synthetic receive-only source; explicitly has no transmit capability."""

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.closed = False

    def read_chunk(self, timeout_s: float, size: int = 4096) -> bytes | None:
        if not self._chunks:
            return b""
        return self._chunks.pop(0)[:size]

    def read(self, size: int = 1) -> bytes:
        return b""

    def close(self):
        self.closed = True


def test_assembler_splits_combined_stream_and_preserves_timestamps():
    base = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    assembler = PassiveFrameAssembler(inter_frame_gap_s=0.02)
    req = request()
    resp = response((0x1234, 0x5678))
    out = []
    out.extend(assembler.feed(base, req[:3]))
    out.extend(assembler.feed(base + timedelta(milliseconds=10), req[3:] + resp[:4]))
    out.extend(assembler.feed(base + timedelta(milliseconds=20), resp[4:]))
    assert [item["direction"] for item in out] == ["request", "response"]
    assert out[0]["classification"] == "crc_valid_request"
    assert out[1]["classification"] == "crc_valid_response"
    assert out[0]["observed_at"] == (base + timedelta(milliseconds=10)).isoformat()
    assert bytes.fromhex(out[0]["hex"].replace(" ", "")) == req
    assert bytes.fromhex(out[1]["hex"].replace(" ", "")) == resp
    assert assembler.pending_bytes == 0


def test_assembler_preserves_exception_and_unclassified_bytes():
    base = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    assembler = PassiveFrameAssembler(inter_frame_gap_s=0.02)
    exc = response_exception(2)
    frames = assembler.feed(base, exc)
    assert frames[0]["direction"] == "response"
    assert frames[0]["classification"] == "crc_valid_response"
    # Invalid CRC cannot be decoded; it is retained with explicit heuristic status.
    bad = bytearray(response((1, 2)))
    bad[-1] ^= 0xFF
    frames = assembler.feed(base + timedelta(seconds=1), bytes(bad))
    assert frames == []
    flushed = assembler.flush(base + timedelta(seconds=2))
    assert len(flushed) == 1
    assert flushed[0]["classification"].startswith("unclassified")
    assert bytes.fromhex(flushed[0]["hex"].replace(" ", "")) == bytes(bad)


def test_capture_stream_writes_replay_compatible_jsonl_and_raw_sidecar(tmp_path):
    base = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    clock = FakeClock(base)
    req = request()
    resp = response((0x1234, 0x5678))
    # Existing synthetic fixture frames are split into chunks per source read.
    source = ChunkSource([req[:2], req[2:] + resp[:3], resp[3:]])
    out = tmp_path / "capture.jsonl"
    summary = capture_stream(source, out, limits=CaptureLimits(
        max_seconds=10, max_frames=10, max_bytes=10000,
        inter_frame_gap_s=0.02), clock=clock)
    assert summary["receive_only"] is True
    assert summary["transmit_capability"] == "absent"
    assert summary["frames_written"] == 2
    assert summary["frames_by_direction"] == {"request": 1, "response": 1}
    assert summary["stopped_reason"] == "eof"
    assert summary["source_label"] is None
    assert source.closed is True
    rows = [json.loads(line) for line in out.read_text().splitlines() if line]
    assert [row["direction"] for row in rows] == ["request", "response"]
    assert all(set(("observed_at", "direction", "hex")) <= set(row) for row in rows)
    raw_path = Path(summary["raw_output"])
    raw_rows = [json.loads(line) for line in raw_path.read_text().splitlines()]
    assert len(raw_rows) == 3
    assert raw_rows[0]["hex"].replace(" ", "") == req[:2].hex()

    # Replay through the existing offline meter pipeline without any hardware.
    catalogue = load_meter_catalogue(ROOT / "registers/chint_dtsu666_research.toml")
    registry = load_meter_registry(ROOT / "fixtures/chint_dtsu666/meters.toml")
    meter = registry.get("chint_home_synthetic")
    store = MeterStore(tmp_path / "meters.sqlite")
    try:
        result = replay_file(store, meter, catalogue, out,
                             mode="passive_capture",
                             source_label="passive_capture")
    finally:
        store.close()
    assert result["source_label"] == "passive_capture"
    assert result["diagnostics"]["synthetic"] is False
    assert result["diagnostics"]["transmit_capability"] == "absent"
    assert result["diagnostics"]["successful_exchanges"] == 1


def test_capture_bounds_and_refusals(tmp_path):
    with pytest.raises(ValueError):
        CaptureLimits(max_seconds=601).validate()
    with pytest.raises(ValueError):
        CaptureLimits(max_frames=501).validate()
    with pytest.raises(ValueError):
        CaptureLimits(max_bytes=0).validate()

    base = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    clock = FakeClock(base)
    source = ChunkSource([request(), response(), request()])
    out = tmp_path / "limit.jsonl"
    summary = capture_stream(source, out, limits=CaptureLimits(max_frames=1),
                             clock=clock)
    assert summary["frames_written"] == 1
    assert summary["stopped_reason"] == "max_frames"
    assert len(out.read_text().splitlines()) == 1

    # Byte bound truncates/limits reads and preserves raw chunks observed so far.
    source2 = ChunkSource([request() + response()])
    out2 = tmp_path / "bytes.jsonl"
    summary2 = capture_stream(source2, out2, limits=CaptureLimits(max_bytes=8),
                              clock=FakeClock(base))
    assert summary2["bytes_read"] == 8
    assert summary2["stopped_reason"] == "max_bytes"
    assert Path(summary2["raw_output"]).exists()

    # Time bound uses the injected clock without needing sleeps.
    clock3 = FakeClock(base)

    class TickingSource(ChunkSource):
        def read_chunk(self, timeout_s, size=4096):
            clock3.advance(1.0)
            return super().read_chunk(timeout_s, size)

    source3 = TickingSource([request(), response(), request()])
    out3 = tmp_path / "time.jsonl"
    summary3 = capture_stream(source3, out3,
                              limits=CaptureLimits(max_seconds=1.0), clock=clock3)
    assert summary3["stopped_reason"] == "max_seconds"

    # Existing output is refused rather than overwriting evidence.
    with pytest.raises(Exception):
        capture_stream(ChunkSource([request()]), out, clock=FakeClock(base))


def test_capture_source_has_no_transmit_method_and_cli_requires_confirmation(tmp_path):
    raw = tmp_path / "raw.bin"
    raw.write_bytes(request() + response())
    source = open_read_only_source(str(raw))
    try:
        with pytest.raises(PermissionError):
            source.write(b"x")
        with pytest.raises(PermissionError):
            source.send(b"x")
    finally:
        source.close()

    out = tmp_path / "capture.jsonl"
    common = ["--config", str(ROOT / "config.example.toml")]
    assert main(common + ["meters", "capture", "--source", str(raw),
                          "--output", str(out)]) == 2
    assert not out.exists()
    assert main(common + ["meters", "capture", "--source", str(raw),
                          "--output", str(out),
                          "--confirm-receive-only", "--max-frames", "2"]) == 0
    lines = [json.loads(line) for line in out.read_text().splitlines() if line]
    assert len(lines) == 2
    assert {line["direction"] for line in lines} == {"request", "response"}


def test_capture_records_helper_is_pure_and_bounded():
    base = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    result = capture_records_from_chunks(
        [(base, request()), (base + timedelta(milliseconds=30), response())],
        limits=CaptureLimits(max_frames=1))
    assert len(result["records"]) == 1
    assert result["stopped_reason"] == "max_frames"
    assert result["receive_only"] is True
    assert result["transmit_capability"] == "absent"
    assert len(result["raw_chunks"]) >= 1
