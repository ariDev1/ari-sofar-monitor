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


def test_cli_export_is_atomic_and_preserves_existing_file_on_failure(
        tmp_path, capsys, monkeypatch):
    import sys
    sys.path.insert(0, str(ROOT / "tests"))
    from test_history_layers_browser import build_history_database
    from ari_sofar.storage import Store

    database = tmp_path / "export.sqlite"
    build_history_database(database)
    config = (ROOT / "config.example.toml").read_text().replace(
        'database = "ari-sofar.sqlite"', f'database = "{database}"')
    path = tmp_path / "config.toml"
    path.write_text(config)
    target = tmp_path / "evidence.csv"
    original = "existing-evidence-must-survive\n"
    target.write_text(original)

    # Invalid option combinations are rejected before output is opened.
    assert main(["--config", str(path), "export", "--device",
                 "inverter_history", "--output", str(target),
                 "--raw", "--calculated"]) == 2
    assert target.read_text() == original
    assert "not both" in capsys.readouterr().err

    # A mid-write failure never truncates the destination or leaves a temp file.
    def failing_export(self, device_id, destination):
        destination.write("partial,row\n")
        raise RuntimeError("synthetic export failure")

    monkeypatch.setattr(Store, "export_csv", failing_export)
    assert main(["--config", str(path), "export", "--device",
                 "inverter_history", "--output", str(target)]) == 2
    assert target.read_text() == original
    assert not list(tmp_path.glob(f".{target.name}.*.tmp"))
    assert "synthetic export failure" in capsys.readouterr().err

    # Successful output is still written atomically with complete CSV content.
    monkeypatch.undo()
    assert main(["--config", str(path), "export", "--device",
                 "inverter_history", "--output", str(target)]) == 0
    content = target.read_text()
    assert content.startswith("device_id,cycle_id,block_id,measurement_id,name,")
    assert not list(tmp_path.glob(f".{target.name}.*.tmp"))


def test_retention_plan_is_read_only_and_run_requires_confirmation(tmp_path, capsys):
    import hashlib
    import json
    import sys
    sys.path.insert(0, str(ROOT / "tests"))
    from test_history_layers_browser import build_history_database
    from ari_sofar.storage import Store

    database = tmp_path / "retention.sqlite"
    build_history_database(database)
    config = (ROOT / "config.example.toml").read_text().replace(
        'database = "ari-sofar.sqlite"', f'database = "{database}"')
    path = tmp_path / "config.toml"
    path.write_text(config)
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    assert main(["--config", str(path), "retention", "plan", "--hours", "24"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["policy"]["hours"] == 24
    assert plan["total_cycles"] > 0
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    assert main(["--config", str(path), "retention", "run"]) == 2
    assert "--confirm" in capsys.readouterr().err
    assert main(["--config", str(path), "retention", "run", "--confirm",
                 "--max-batches", "1"]) == 0
    counts = json.loads(capsys.readouterr().out)
    assert "cycles" in counts
    store = Store(database)
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()
