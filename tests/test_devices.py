from pathlib import Path
import pytest
from ari_sofar.devices import get_device, load_settings


def test_example_registry_has_home_disabled_and_lab_enabled():
    settings = load_settings(Path(__file__).parents[1] / "config.example.toml")
    assert get_device(settings, "inverter_home").enabled is False
    assert get_device(settings, "inverter_lab").enabled is True
    assert len(settings.devices) == 2


def test_unknown_device():
    settings = load_settings(Path(__file__).parents[1] / "config.example.toml")
    with pytest.raises(KeyError):
        get_device(settings, "missing")
