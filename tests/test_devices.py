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


def test_duplicate_configured_endpoint_is_rejected(tmp_path):
    source = (Path(__file__).parents[1] / "config.example.toml").read_text()
    # Give both configured entries a real endpoint rather than the placeholder.
    source = source.replace('address = "SET_LOCALLY"', 'address = "192.0.2.10"').replace(
        'enabled = false', 'enabled = true')
    config = tmp_path / "duplicate.toml"
    config.write_text(source)
    settings = load_settings(config)
    assert settings.devices == ()
    assert len(settings.invalid_devices) == 2
