from datetime import datetime, timedelta, timezone

from ari_sofar.chint.rtu import (PassiveRtuReceiver, ReceiveOnlyTap, crc16,
                                 parse_frame)

BASE = datetime(2026, 12, 13, 9, 0, 0, tzinfo=timezone.utc)
SLAVE = 1


def request(start=0x2012, count=2, slave=SLAVE):
    body = bytes([slave, 3]) + start.to_bytes(2, "big") + count.to_bytes(2, "big")
    return body + crc16(body).to_bytes(2, "little")


def response(words=(0, 1), slave=SLAVE):
    data = b"".join(word.to_bytes(2, "big") for word in words)
    body = bytes([slave, 3, len(data)]) + data
    return body + crc16(body).to_bytes(2, "little")


def exception(code=2, slave=SLAVE):
    body = bytes([slave, 0x83, code])
    return body + crc16(body).to_bytes(2, "little")


def test_crc_matches_standard_modbus_vector():
    assert crc16(bytes.fromhex("010300000001")) == 0x0A84
    assert request(0, 1).hex() == "010300000001840a"


def test_request_and_response_parse_preserve_raw_bytes():
    raw_request = request(0x2012, 2)
    parsed = parse_frame("request", BASE, raw_request)
    assert parsed.status == "complete" and parsed.crc_valid
    assert parsed.slave == 1 and parsed.function_code == 3
    assert parsed.start_address == 0x2012 and parsed.register_count == 2
    assert parsed.raw == raw_request
    parsed_response = parse_frame("response", BASE, response((0x1234, 0x5678)))
    assert parsed_response.words == (0x1234, 0x5678)
    assert parsed_response.byte_count == 4


def test_crc_error_preserves_frame_but_withholds_words():
    raw = bytearray(response((1, 2)))
    raw[-1] ^= 0xFF
    parsed = parse_frame("response", BASE, raw)
    assert parsed.status == "crc_error"
    assert parsed.crc_valid is False
    assert parsed.words is None
    assert parsed.raw == bytes(raw)


def test_passive_receiver_pairs_requests_without_transmitting():
    receiver = PassiveRtuReceiver()
    frames, exchanges = receiver.feed(BASE, "request", request())
    assert frames[0].direction == "request" and exchanges == []
    frames, exchanges = receiver.feed(BASE + timedelta(milliseconds=40),
                                     "response", response((10, 20)))
    assert exchanges[0].outcome == "success"
    assert exchanges[0].start_address == 0x2012
    assert exchanges[0].register_count == 2
    assert exchanges[0].latency_ms == 40
    assert exchanges[0].response.words == (10, 20)
    assert not hasattr(receiver, "write")
    assert not hasattr(receiver, "send")
    assert receiver.diagnostics()["transmit_capability"] == "absent"


def test_exception_and_unmatched_response_are_evidence():
    receiver = PassiveRtuReceiver()
    receiver.feed(BASE, "request", request())
    _, exchanges = receiver.feed(BASE + timedelta(milliseconds=30),
                                 "response", exception(2))
    assert exchanges[0].outcome == "exception"
    assert exchanges[0].exception_code == 2
    _, unmatched = receiver.feed(BASE + timedelta(seconds=1), "response",
                                 response((1, 2), slave=9))
    assert unmatched[0].outcome == "unmatched_response"
    assert unmatched[0].response.slave == 9


def test_timeout_is_explicit_and_not_a_fabricated_response():
    receiver = PassiveRtuReceiver(response_timeout_s=0.2)
    receiver.feed(BASE, "request", request())
    receiver.feed(BASE + timedelta(seconds=1), "request", request(count=4))
    outcomes = [exchange.outcome for exchange in receiver.exchanges]
    assert outcomes[0] == "timeout"
    assert receiver.exchanges[0].response is None
    assert receiver.exchanges[0].request.register_count == 2


def test_duplicate_retransmission_flagged_without_dropping_evidence():
    receiver = PassiveRtuReceiver(duplicate_window_s=0.5)
    receiver.feed(BASE, "request", request())
    receiver.feed(BASE + timedelta(milliseconds=40), "response", response())
    receiver.feed(BASE + timedelta(milliseconds=50), "request", request())
    _, exchanges = receiver.feed(BASE + timedelta(milliseconds=90), "response",
                                 response())
    assert [e.outcome for e in exchanges] == ["success"]
    assert exchanges[0].duplicate is True
    assert len(receiver.frames) == 4


def test_partial_and_malformed_frames_are_preserved_on_gap():
    receiver = PassiveRtuReceiver(inter_frame_gap_s=0.05)
    full = response((1, 2, 3, 4, 5, 6))
    receiver.feed(BASE, "request", request(0x2000, 6))
    receiver.feed(BASE + timedelta(milliseconds=40), "response", full[:6])
    # Next response after a silent gap flushes the short buffer as partial.
    receiver.feed(BASE + timedelta(milliseconds=300), "request", request(0x2000, 6))
    receiver.feed(BASE + timedelta(milliseconds=340), "response", full)
    statuses = [frame.status for frame in receiver.frames]
    assert "partial" in statuses
    assert receiver.exchanges[0].outcome == "partial_response"
    assert receiver.exchanges[0].response.raw == full[:6]
    assert receiver.exchanges[1].outcome == "success"


def test_length_mismatch_is_not_decoded_as_success():
    receiver = PassiveRtuReceiver()
    receiver.feed(BASE, "request", request(0x2012, 4))
    _, exchanges = receiver.feed(BASE + timedelta(milliseconds=20),
                                 "response", response((1, 2)))
    assert exchanges[0].outcome == "length_mismatch"
    assert exchanges[0].response.words == (1, 2)


def test_receive_only_tap_refuses_write():
    class Source:
        def read(self, size=1):
            return b"\x01"

    tap = ReceiveOnlyTap(Source())
    assert tap.read() == b"\x01"
    try:
        tap.write(b"\x01")
    except PermissionError as exc:
        assert "receive-only" in str(exc)
    else:
        raise AssertionError("passive tap must refuse transmission")
