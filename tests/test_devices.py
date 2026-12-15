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


@pytest.mark.parametrize("extra", [
    "state_policy = \"bogus\"",
    "state_policy = \"fixed_interval\"",
    "state_policy = \"adaptive\"\nstate_margin_s = -1",
    "state_policy = \"adaptive\"\nstate_latency_factor = 0.5",
    "state_policy = \"adaptive\"\nstate_max_deferrals = 0",
    "state_policy = \"fixed_interval\"\nstate_interval_s = 0",
])
def test_invalid_state_schedule_configuration_is_rejected(tmp_path, extra):
    source = (Path(__file__).parents[1] / "config.example.toml").read_text()
    source = source.replace("poll_interval = 1.0",
                            "poll_interval = 1.0\n" + extra)
    source = source.replace(
        'database = "ari-sofar.sqlite"', f'database = "{tmp_path / "evidence.sqlite"}"')
    config = tmp_path / "invalid-state.toml"
    config.write_text(source)
    settings = load_settings(config)
    assert settings.devices == ()
    assert settings.invalid_devices


def test_valid_state_schedule_configuration_is_accepted(tmp_path):
    source = (Path(__file__).parents[1] / "config.example.toml").read_text()
    source = source.replace(
        "poll_interval = 1.0",
        "poll_interval = 1.0\nstate_policy = \"fixed_interval\"\nstate_interval_s = 2.0")
    source = source.replace(
        'database = "ari-sofar.sqlite"', f'database = "{tmp_path / "evidence.sqlite"}"')
    config = tmp_path / "valid-state.toml"
    config.write_text(source)
    settings = load_settings(config)
    assert len(settings.devices) == 2
    assert all(device.state_policy == "fixed_interval"
               and device.state_interval_s == 2.0 for device in settings.devices)


def test_duplicate_configured_endpoint_is_rejected(tmp_path):
    source = (Path(__file__).parents[1] / "config.example.toml").read_text()
    # Give both configured entries a real endpoint rather than the placeholder.
    source = source.replace('address = "SET_LOCALLY"', 'address = "192.0.2.10"').replace(
        'enabled = false', 'enabled = true')
    source = source.replace(
        'database = "ari-sofar.sqlite"', f'database = "{tmp_path / "evidence.sqlite"}"')
    config = tmp_path / "duplicate.toml"
    config.write_text(source)
    settings = load_settings(config)
    assert settings.devices == ()
    assert len(settings.invalid_devices) == 2
