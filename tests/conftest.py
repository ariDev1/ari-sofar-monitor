"""Shared offline CHINT fixtures for tests. No physical device is contacted."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from ari_sofar.chint.comparison import COMPARISONS
from ari_sofar.chint.demo import (HOME_VALUES, LAB_VALUES, build_demo,
                                  build_inverter_database, build_meter_database)
from ari_sofar.devices import load_settings

ROOT = Path(__file__).parents[1]


@pytest.fixture
def chint_demo(tmp_path):
    meter_db = tmp_path / "chint-meters.sqlite"
    inverter_db = tmp_path / "inverter.sqlite"
    demo = build_demo(ROOT, inverter_db, meter_db)
    settings = replace(load_settings(ROOT / "config.example.toml"),
                       database=str(inverter_db),
                       meter_database=str(meter_db))
    return SimpleNamespace(
        root=ROOT,
        meter_db=meter_db,
        inverter_db=inverter_db,
        settings=settings,
        catalogue=demo["catalogue"],
        registry=demo["registry"],
        ingest=demo["ingest"],
        home=demo["registry"].get("chint_home_synthetic"),
        lab=demo["registry"].get("chint_lab_synthetic"),
        mappings=COMPARISONS,
    )
