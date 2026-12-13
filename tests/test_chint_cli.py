import json
from pathlib import Path

from ari_sofar.cli import main

ROOT = Path(__file__).parents[1]


def test_cli_meter_replay_status_and_frames(tmp_path, capsys):
    database = tmp_path / "meters.sqlite"
    registry = ROOT / "fixtures/chint_dtsu666/meters.toml"
    capture = ROOT / "fixtures/chint_dtsu666/capture_home_synthetic.jsonl"
    common = ["--config", str(ROOT / "config.example.toml")]
    assert main(common + [
        "meters", "replay", "--registry", str(registry),
        "--meter", "chint_home_synthetic", "--capture", str(capture),
        "--database", str(database)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["source_label"] == "synthetic_fixture"
    assert result["frames"] > 0 and result["observations"] > 0
    assert result["diagnostics"]["synthetic"] is True

    assert main(common + [
        "meters", "status", "--registry", str(registry),
        "--database", str(database)]) == 0
    status = capsys.readouterr().out
    assert "chint_home_synthetic: 1 session(s)" in status
    assert "source synthetic" in status

    assert main(common + [
        "meters", "frames", "--registry", str(registry),
        "--meter", "chint_home_synthetic", "--database", str(database),
        "--limit", "3"]) == 0
    frames = capsys.readouterr().out.splitlines()
    assert len(frames) == 3
    assert {line.split("\t")[2] for line in frames} == {"request", "response"}
