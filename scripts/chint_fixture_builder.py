"""Build deterministic synthetic CHINT passive-RTU fixtures.

This is a fixture generator, not a transmitter: it writes offline JSONL capture
records and never opens a serial port or contacts a meter. CRC and frame layout
are the same Modbus RTU encoding used by the passive parser.
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ari_sofar.chint.rtu import crc_bytes  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "fixtures" / "chint_dtsu666"
SLAVE = 1


def f32(value: float) -> tuple[int, int]:
    high, low = struct.unpack(">HH", struct.pack(">f", value))
    return high, low


def scaled(value: float, scale: float) -> tuple[int, int]:
    return f32(value / scale)


def f32_nan() -> tuple[int, int]:
    return 0x7FC0, 0x0000


def u16(value: int) -> tuple[int, int]:
    return (value,)


def request(start: int, count: int) -> bytes:
    return bytes([SLAVE, 3]) + start.to_bytes(2, "big") + count.to_bytes(2, "big") + \
        crc_bytes(bytes([SLAVE, 3]) + start.to_bytes(2, "big") +
                  count.to_bytes(2, "big"))


def response(start: int, words) -> bytes:
    data = b"".join(word.to_bytes(2, "big") for word in words)
    body = bytes([SLAVE, 3, len(data)]) + data
    return body + crc_bytes(body)


def exception(fc: int, code: int) -> bytes:
    body = bytes([SLAVE, fc | 0x80, code])
    return body + crc_bytes(body)


def at(seconds: float) -> str:
    base = datetime(2026, 12, 13, 6, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).isoformat()


def add(records, when, direction, raw):
    records.append({"observed_at": when, "direction": direction,
                    "hex": raw.hex(" ").upper()})


def poll(records, when, *, ua, ub, uc, ia, ib, ic, p_total, p_a, p_b, p_c,
         q_total, q_a, q_b, q_c, pf_total, pf_a, pf_b, pf_c, frequency,
         positive_energy, negative_energy, q1_energy,
         line_voltages=None, identities=False, bad_crc=False,
         timeout_currents=False, q1_exception=False, duplicate_frequency=False,
         partial_pf=False, q3_nan=False):
    """Append one synthetic polling exchange set."""
    blocks = []
    if identities:
        blocks.extend([
            (0x0000, [0x0102]), (0x0003, [0]), (0x0006, [1]), (0x0007, [10]),
        ])
    if line_voltages:
        blocks.append((0x2000, line_voltages))
    blocks.extend([
        (0x2006, [*scaled(ua, 0.1), *scaled(ub, 0.1), *scaled(uc, 0.1)]),
        (0x200C, [*scaled(ia, 0.001), *scaled(ib, 0.001), *scaled(ic, 0.001)]),
        (0x2012, [*scaled(p_total, 0.1), *scaled(p_a, 0.1), *scaled(p_b, 0.1),
                  *scaled(p_c, 0.1),
                  *scaled(q_total, 0.1), *scaled(q_a, 0.1), *scaled(q_b, 0.1),
                  *scaled(q_c, 0.1)]),
        (0x202A, [*scaled(pf_total, 0.001), *scaled(pf_a, 0.001),
                  *scaled(pf_b, 0.001), *scaled(pf_c, 0.001)]),
        (0x2044, [*scaled(frequency, 0.01)]),
        (0x101E, [*f32(positive_energy)]),
        (0x1028, [*f32(negative_energy)]),
        (0x1032, [*f32(q1_energy)]),
    ])
    if q3_nan:
        blocks.append((0x1046, [*f32_nan()]))
    for index, (start, words) in enumerate(blocks):
        when_request = when + index * 0.06
        when_response = when_request + 0.035
        add(records, at(when_request), "request", request(start, len(words)))
        if start == 0x200C and timeout_currents:
            continue
        if start == 0x1032 and q1_exception:
            add(records, at(when_response), "response", exception(3, 2))
            continue
        raw = response(start, words)
        if start == 0x2012 and bad_crc:
            raw = raw[:-1] + bytes([raw[-1] ^ 0xFF])
        if start == 0x202A and partial_pf:
            add(records, at(when_response), "response", raw[:6])
            continue
        add(records, at(when_response), "response", raw)
        if start == 0x2044 and duplicate_frequency:
            add(records, at(when_request + 0.01), "request", request(start, len(words)))
            add(records, at(when_response + 0.01), "response", raw)


def home_records():
    records = []
    for index in range(6):
        poll(records, index * 5.0,
             ua=230.2 + index * 0.04, ub=229.9 + index * 0.03,
             uc=230.5 - index * 0.02,
             ia=5.90 + index * 0.01, ib=5.70 + index * 0.01,
             ic=5.80 + index * 0.01,
             p_total=4050 + index * 8, p_a=1355 + index,
             p_b=1340 + index, p_c=1355 + index * 6,
             q_total=-210 - index, q_a=-70, q_b=-65, q_c=-75,
             pf_total=0.998, pf_a=0.998, pf_b=0.997, pf_c=0.998,
             frequency=50.00 + index * 0.005,
             positive_energy=12345.60 + index * 0.011,
             negative_energy=12.30, q1_energy=456.70,
             line_voltages=[*scaled(398.7, 0.1), *scaled(398.9, 0.1),
                            *scaled(399.1, 0.1)]
             if index == 0 else None,
             identities=index == 0,
             bad_crc=index == 2, timeout_currents=index == 3,
             q1_exception=index == 4, duplicate_frequency=index == 5,
             partial_pf=index == 1)
    return records


def lab_records():
    records = []
    for index in range(4):
        poll(records, index * 5.0,
             ua=229.7 + index * 0.02, ub=229.4, uc=229.9,
             ia=3.20, ib=8.70 + index * 0.02, ic=4.10,
             p_total=3600 + index * 5, p_a=1200, p_b=-100,
             p_c=2500 + index * 5,
             q_total=450, q_a=100, q_b=50, q_c=300,
             pf_total=0.992, pf_a=0.996, pf_b=-0.031, pf_c=0.993,
             frequency=49.97,
             positive_energy=9876.50, negative_energy=54.30,
             q1_energy=321.40,
             identities=index == 0,
             q3_nan=index == 3)
    return records


def write_jsonl(path, records):
    with path.open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, sort_keys=True) + "\n")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    write_jsonl(OUT / "capture_home_synthetic.jsonl", home_records())
    write_jsonl(OUT / "capture_lab_synthetic.jsonl", lab_records())
    (OUT / "meters.toml").write_text("""# Synthetic CHINT fixture registry. No real serial numbers or addresses.
# These meters are offline fixture sources, not activated physical sources.
[[meter]]
meter_id = "chint_home_synthetic"
name = "CHINT DTSU666 · synthetic home fixture"
installation_id = "inverter_home"
model = "CHINT DTSU666"
catalogue = "chint_dtsu666_research"
transport = "passive_rtu"
measurement_point = "pcc_meter"
slave_address = 1
baud = 9600
parity = "unknown"
data_bits = 8
stop_bits = 1
interface = "offline JSONL replay"
notes = "Synthetic fixture only; not a physical meter observation."

[[meter]]
meter_id = "chint_lab_synthetic"
name = "CHINT DTSU666 · synthetic lab fixture"
installation_id = "inverter_lab"
model = "CHINT DTSU666"
catalogue = "chint_dtsu666_research"
transport = "passive_rtu"
measurement_point = "pcc_meter"
slave_address = 1
baud = 9600
parity = "unknown"
data_bits = 8
stop_bits = 1
interface = "offline JSONL replay"
notes = "Synthetic fixture only; not a physical meter observation."
""", encoding="utf-8")
    print(f"wrote fixtures under {OUT}")


if __name__ == "__main__":
    main()
