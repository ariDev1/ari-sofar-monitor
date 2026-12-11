"""Parse every shipped frontend module as ES module JavaScript."""
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).parents[1]
JS = ROOT / "src/ari_sofar/web/frontend/js"


def run_module(source):
    node = shutil.which("node")
    assert node, "Node.js is required to validate the frontend"
    return subprocess.run([node, "--input-type=module", "-"],
                          input=source, text=True, capture_output=True,
                          cwd=ROOT, timeout=15)


@pytest.mark.parametrize("module", sorted(JS.glob("*.js")), ids=lambda p: p.name)
def test_frontend_module_syntax(module):
    node = shutil.which("node")
    assert node, "Node.js is required to validate the frontend"
    result = subprocess.run([node, "--input-type=module", "--check"],
                            input=module.read_text(), text=True, capture_output=True,
                            cwd=ROOT, timeout=15)
    assert result.returncode == 0, f"{module}: {result.stderr}"


def test_history_location_mapping_and_availability():
    source = (JS / "history-config.js").read_text()
    script = f"""
{source}
import assert from "node:assert/strict";
const channels = new Set([
  "ac_voltage_l1", "inverter_current_l1", "inverter_active_power_l1",
  "pcc_active_power_l1", "pcc_apparent_power_total_reported",
  "pcc_power_factor_l1", "pv1_power", "pv2_power"
]);
assert.equal(channelFor("ac", "pcc", "S", "total"), "pcc_apparent_power_total_reported");
for (const phase of ["l1", "l2", "l3"]) {{
  assert.equal(channelFor("ac", "pcc", "S", phase), null);
  assert.equal(channelFor("ac", "pcc", "N", phase), null);
  assert.equal(channelFor("ac", "pcc", "PF", phase), `pcc_power_factor_${{phase}}`);
}}
assert.deepEqual(seriesFor("ac", "pcc", "S", channels),
  [{{phase: "total", channel: "pcc_apparent_power_total_reported"}}]);
assert.deepEqual(seriesFor("ac", "pcc", "PF", channels),
  [{{phase: "l1", channel: "pcc_power_factor_l1"}}]);
assert.deepEqual(seriesFor("ac", "pcc", "PF", new Set(["pcc_active_power_l1"])), []);
assert.deepEqual(seriesFor("ac", "inverter", "N", channels),
  [{{phase: "l1", channel: "inverter_non_active_power_l1"}}]);
assert.deepEqual(seriesFor("pv", "inverter", "P", channels).map(s => s.channel),
  ["pv1_power", "pv2_power", "pv_interface_combined_power"]);
"""
    result = run_module(script)
    assert result.returncode == 0, result.stderr
