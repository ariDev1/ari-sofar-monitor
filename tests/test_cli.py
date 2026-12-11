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
