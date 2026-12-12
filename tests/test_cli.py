from pathlib import Path
from ari_sofar.cli import _display_number, main


ROOT = Path(__file__).parents[1]


def test_display_format_suppresses_float_representation_noise():
    assert _display_number(49.980000000000004) == "49.98"
    assert _display_number(230.20000000000002) == "230.2"


def test_unconfigured_device_fails_without_retry(tmp_path, capsys):
    # Point the example DB outside the repository so the test stays isolated.
    config = (ROOT / "config.example.toml").read_text().replace(
        'database = "ari-sofar.sqlite"', f'database = "{tmp_path / "test.sqlite"}"')
    config_path = tmp_path / "config.toml"
    config_path.write_text(config)
    result = main(["--config", str(config_path), "acquire", "--device",
                   "inverter_lab", "--once"])
    assert result == 2
    assert "reachable logger address" in capsys.readouterr().err


def test_serve_ownership_failure_is_concise_and_never_announces_success(
        tmp_path, capsys, monkeypatch):
    from ari_sofar.web.application import main as serve_main
    from ari_sofar.web.ownership import ServiceOwnershipError
    config = (ROOT / "config.example.toml").read_text().replace(
        'database = "ari-sofar.sqlite"', f'database = "{tmp_path / "db.sqlite"}"')
    config = config.replace('address = "SET_LOCALLY"', 'address = "192.0.2.19"')
    path = tmp_path / "config.toml"
    path.write_text(config)

    def fail(*_args, **_kwargs):
        raise ServiceOwnershipError(
            "inverter_home: local acquisition service or CLI already owns this "
            "channel (pid 123: synthetic owner)")

    monkeypatch.setattr("ari_sofar.web.application.web.run_app", fail)
    assert serve_main(["--config", str(path)]) == 2
    captured = capsys.readouterr()
    assert "cannot start" in captured.err
    assert "inverter_home" in captured.err and "pid 123" in captured.err
    assert "No process was terminated and no lock file was removed" in captured.err
    assert "Traceback" not in captured.err
    assert "ARI SOFAR Monitor v" not in captured.out


def test_cli_acquisition_respects_local_service_owner(tmp_path, capsys, monkeypatch):
    from ari_sofar.devices import get_device, load_settings
    from ari_sofar.web.ownership import ServiceOwnership
    config = (ROOT / "config.example.toml").read_text().replace(
        'database = "ari-sofar.sqlite"', f'database = "{tmp_path / "test.sqlite"}"')
    config = config.replace('address = "SET_LOCALLY"', 'address = "192.0.2.19"')
    path = tmp_path / "config.toml"
    path.write_text(config)
    device = get_device(load_settings(path), "inverter_lab")
    monkeypatch.setattr("ari_sofar.cli._transport",
                        lambda _device: (_ for _ in ()).throw(AssertionError("must not connect")))
    with ServiceOwnership([device]):
        assert main(["--config", str(path), "acquire", "--device", device.id, "--once"]) == 2
        assert main(["--config", str(path), "devices", "test", "--device", device.id]) == 2
    assert "already owns" in capsys.readouterr().err
