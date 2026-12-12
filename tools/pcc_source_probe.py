"""Bounded read-only PCC-source configuration probe.

Reads the battery-configuration mask, the documented PCC sample mode and the
CT ratio. 0x1060 is a reviewed exception to its clear mask bit: it is the only
documented local indication of the configured PCC measurement source. No write,
selector or meter configuration is performed. Operator ownership confirmation
is mandatory.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ari_sofar.acquisition import _serialized_channel
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.auxiliary_probe import bounded_investigation
from ari_sofar.cli import _load_device_catalogue, _transport
from ari_sofar.devices import load_settings
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership

IDS = ("config_battery_mask", "pcc_measurement_source_mode", "ct_ratio")
EXCEPTIONS = ("pcc_measurement_source_mode",)


def main():
    parser = argparse.ArgumentParser(description="Bounded FC03-only PCC-source probe")
    parser.add_argument("--config", required=True)
    parser.add_argument("--confirm-exclusive-ownership", action="store_true", required=True)
    args = parser.parse_args()
    if not args.confirm_exclusive_ownership:
        parser.error("Operator must confirm no other workstation owns either logger")
    settings = load_settings(args.config)
    devices = [d for d in settings.devices if d.enabled and d.address != "SET_LOCALLY"]
    if len(devices) != 2 or settings.invalid_devices:
        parser.error("Expected two valid, independent configured devices")
    electrical = {d.id: _load_device_catalogue(settings, d, args.config) for d in devices}
    auxiliary = load_auxiliary(Path(__file__).parents[1] /
                               "registers/sofar_g3_aux_122_candidate5.toml")

    def run(device):
        store = Store(settings.database)
        transport = _transport(device)
        try:
            sid, outcomes = bounded_investigation(
                device, transport, electrical[device.id], auxiliary, store,
                ids=IDS, ignore_mask_for=EXCEPTIONS)
            values = store.db.execute(
                "SELECT b.parameter_id,b.start_address,b.raw_words_json,v.value_json,"
                "v.unit,v.interpretation,v.semantic_status FROM auxiliary_blocks b "
                "LEFT JOIN auxiliary_values v ON v.block_id=b.block_id "
                "WHERE b.snapshot_id=? ORDER BY b.block_id", (sid,)).fetchall()
            return device.id, sid, outcomes, values
        finally:
            try:
                with _serialized_channel(device):
                    transport.disconnect()
            except Exception:
                pass
            store.close()

    with ServiceOwnership(devices):
        migrated = Store(settings.database)
        migrated.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            for future in [pool.submit(run, device) for device in devices]:
                device_id, sid, outcomes, values = future.result()
                print(device_id, "snapshot", sid, "outcomes", outcomes, flush=True)
                for row in values:
                    print("  ", row, flush=True)


if __name__ == "__main__":
    main()
