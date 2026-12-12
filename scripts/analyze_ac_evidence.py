"""Private, read-only AC evidence report. Never commit generated output.

Usage: .venv/bin/python scripts/analyze_ac_evidence.py --database ari-sofar.sqlite \
    --config config.toml > /tmp/opencode/ac-evidence-private.json

Device labels are positional (device_1, device_2); no serials, network settings
or whole raw blocks are included. Keep the output private operational evidence.

Mask status is reported per stored measurement block:

* ``declared_supported`` / ``declared_unsupported`` — the block started at
  0x0480 and contained the four capability-mask words.
* ``mask_unavailable`` — an older 0x0484/42 layout without mask words; the
  absence of a mask is NOT evidence of unsupported.
"""
import argparse
from collections import Counter
import json
import sqlite3

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import load_settings

ADDRESSES = (
    0x0486, 0x0490, 0x049B, 0x04A6, 0x0489, 0x0494, 0x049F, 0x04AA,
    0x0491, 0x049C, 0x04A7, 0x04BD, 0x0495, 0x04A0, 0x04AB,
    0x0487, 0x048A,
)
MASK_ADDRESS = 0x0480
MASK_WORDS = 4


def mask_supports(words, target):
    offset = target - MASK_ADDRESS
    return bool((sum(word << (16 * (3 - i)) for i, word in enumerate(words))
                 >> offset) & 1)


def report(database, devices, catalogue):
    definitions = {d.id: d for d in catalogue.definitions if d.address in ADDRESSES}
    results = {}
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        for index, device in enumerate(devices, 1):
            layouts = Counter()
            masks = Counter()
            for start, count, layout_count in db.execute(
                    "SELECT start_address,register_count,COUNT(*) FROM blocks "
                    "WHERE device_id=? AND name='ac' AND outcome='success' "
                    "GROUP BY start_address,register_count", (device.id,)):
                layouts[f"0x{start:04X}/{count}"] = layout_count
            for (raw,) in db.execute(
                    "SELECT raw_words_json FROM blocks WHERE device_id=? AND name='ac' "
                    "AND outcome='success' AND start_address=0x0480 "
                    "AND register_count>=4", (device.id,)):
                masks[tuple(json.loads(raw)[:MASK_WORDS])] += 1
            per_name = {
                name: {"address": f"0x{definition.address:04X}",
                       "data_type": definition.data_type, "scale": definition.scale,
                       "unit": definition.unit,
                       "catalogue_semantics": definition.semantic_status,
                       "samples": 0, "zeros": 0, "changes": 0,
                       "minimum": None, "maximum": None,
                       "mask_status_counts": Counter(),
                       "raw_hex_counts": Counter(), "signed_values": Counter(),
                       "decode_status_counts": Counter(),
                       "storage_status_counts": Counter(),
                       "decoder_versions": Counter(),
                       "historical_layouts": Counter()}
                for name, definition in definitions.items()
            }
            seen = {}
            placeholders = ",".join("?" for _ in per_name)
            rows = db.execute(f"""SELECT m.name,m.raw_words_json,m.value,m.decoder_version,
                b.start_address,b.register_count,b.decode_outcome,b.storage_outcome,
                json_extract(b.raw_words_json,'$[0]'),
                json_extract(b.raw_words_json,'$[1]'),
                json_extract(b.raw_words_json,'$[2]'),
                json_extract(b.raw_words_json,'$[3]')
                FROM measurements m JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.name IN ({placeholders})
                ORDER BY m.name,m.response_received_at,m.measurement_id""",
                (device.id, *per_name))
            for name, raw_json, value, decoder, start, count, decoded, stored, *mask in rows:
                row = per_name[name]
                words = json.loads(raw_json)
                row["samples"] += 1
                if value == 0:
                    row["zeros"] += 1
                if name in seen and seen[name] != value:
                    row["changes"] += 1
                seen[name] = value
                row["minimum"] = value if row["minimum"] is None else min(row["minimum"], value)
                row["maximum"] = value if row["maximum"] is None else max(row["maximum"], value)
                row["raw_hex_counts"][" ".join(f"0x{w:04X}" for w in words)] += 1
                row["signed_values"][value] += 1
                row["decode_status_counts"][decoded] += 1
                row["storage_status_counts"][stored] += 1
                row["decoder_versions"][decoder] += 1
                row["historical_layouts"][f"0x{start:04X}/{count}"] += 1
                address = definitions[name].address
                if (start == MASK_ADDRESS and count >= MASK_WORDS and
                        all(isinstance(word, int) for word in mask)):
                    supported = mask_supports(tuple(mask), address)
                    row["mask_status_counts"][
                        "declared_supported" if supported else "declared_unsupported"] += 1
                else:
                    row["mask_status_counts"]["mask_unavailable"] += 1
            for row in per_name.values():
                row["distinct_raw_values"] = len(row["raw_hex_counts"])
                row["distinct_signed_values"] = len(row["signed_values"])
                row["nonzero_samples"] = row["samples"] - row["zeros"]
                row["zero_fraction"] = row["zeros"] / row["samples"] if row["samples"] else None
                row["changed_over_time"] = row["changes"] > 0
                row["raw_hex_counts"] = dict(sorted(row["raw_hex_counts"].items()))
                row["signed_values"] = {str(k): v for k, v in sorted(
                    row["signed_values"].items(), key=lambda item: item[0])}
                for key in ("mask_status_counts", "decode_status_counts",
                            "storage_status_counts", "decoder_versions",
                            "historical_layouts"):
                    row[key] = dict(row[key])
            results[f"device_{index}"] = {
                "ac_block_layouts": dict(layouts),
                "distinct_capability_masks": len(masks),
                "capability_masks": [
                    {"raw_words": [f"0x{word:04X}" for word in words],
                     "mask_value": f"0x{sum(w << (16 * (3 - i)) for i, w in enumerate(words)):016X}",
                     "blocks": count}
                    for words, count in masks.most_common()],
                "registers": per_name}
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--catalogue", default="registers/sofar_hyd_g3.toml")
    args = parser.parse_args()
    print(json.dumps(report(args.database, load_settings(args.config).devices,
                            load_catalogue(args.catalogue)), indent=2))
