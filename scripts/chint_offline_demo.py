"""Build and optionally serve a completely offline CHINT demonstration.

No logger, meter or serial interface is opened. The service is started with
acquisition workers disabled; it only reads the synthetic SQLite evidence.
"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ari_sofar.catalogue import load_catalogue  # noqa: E402
from ari_sofar.chint.comparison import compare  # noqa: E402
from ari_sofar.chint.demo import build_demo  # noqa: E402
from ari_sofar.chint.read import MeterReadQueries  # noqa: E402
from ari_sofar.devices import load_settings  # noqa: E402
from ari_sofar.web.application import create_app  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="/tmp/opencode/chint-demo")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args(argv)
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    inverter_db = output / "inverter.sqlite"
    meter_db = output / "meters.sqlite"
    for path in (inverter_db, meter_db):
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(path) + suffix)
            if candidate.exists():
                candidate.unlink()
    demo = build_demo(ROOT, inverter_db, meter_db)
    catalogue = demo["catalogue"]
    registry = demo["registry"]
    comparisons = {}
    for meter in registry.meters:
        if meter.installation_id not in ("inverter_home", "inverter_lab"):
            continue
        comparisons[meter.meter_id] = compare(
            meter_db, inverter_db, meter.meter_id, meter.installation_id,
            catalogue, "2026-12-13T05:59:00+00:00",
            "2026-12-13T06:01:00+00:00", tolerance_s=2.0)
    (output / "offline-comparison.json").write_text(
        json.dumps(comparisons, indent=2, sort_keys=True), encoding="utf-8")
    metadata = {
        "source": "synthetic_fixture",
        "physical_request": False,
        "note": ("All values are synthetic fixture evidence. No meter, inverter or "
                 "serial interface was contacted."),
        "inverter_database": str(inverter_db),
        "meter_database": str(meter_db),
        "ingest": demo["ingest"],
        "comparison": str(output / "offline-comparison.json"),
    }
    (output / "demo-metadata.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(metadata, indent=2, sort_keys=True))
    if not args.serve:
        return 0

    settings = replace(load_settings(ROOT / "config.example.toml"),
                       database=str(inverter_db), meter_database=str(meter_db))
    catalogues = {}
    for device in settings.devices:
        path = ROOT / "registers" / f"{device.catalogue}.toml"
        if path.is_file():
            catalogues[device.id] = load_catalogue(path)
    app = create_app(
        settings, catalogues, settings.database, start_workers=False,
        meters=registry.meters,
        meter_catalogues={m.meter_id: catalogue for m in registry.meters},
        meter_queries=MeterReadQueries(meter_db))
    from aiohttp import web

    def announce(_banner):
        print(f"Offline CHINT demonstration: http://127.0.0.1:{args.port}/ "
              f"(no acquisition workers)", flush=True)

    web.run_app(app, host="127.0.0.1", port=args.port, print=announce)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
