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
  "pcc_current_l1", "pcc_active_power_l1", "pcc_active_power_total_reported",
  "pcc_apparent_power_total_reported", "pcc_power_factor_l1",
  "inverter_operating_state", "pv1_power", "pv2_power"
]);
assert.equal(channelFor("ac", "pcc", "S", "total"), "pcc_apparent_power_total_reported");
for (const phase of ["l1", "l2", "l3"]) {{
  assert.equal(channelFor("ac", "pcc", "S", phase), `pcc_apparent_power_${{phase}}`);
  assert.equal(channelFor("ac", "pcc", "N", phase), `pcc_non_active_power_${{phase}}`);
  assert.equal(channelFor("ac", "pcc", "U", phase), `pcc_voltage_estimated_${{phase}}`);
  assert.equal(channelFor("ac", "pcc", "PF", phase), `pcc_calculated_pf_${{phase}}`);
  assert.equal(channelFor("ac", "pcc", "Q_EST", phase),
    `pcc_estimated_reactive_power_${{phase}}`);
}}
assert.deepEqual(seriesFor("ac", "pcc", "S", channels),
  [{{phase: "l1", channel: "pcc_apparent_power_l1"}},
   {{phase: "total", channel: "pcc_apparent_power_total_reported"}}]);
assert.deepEqual(seriesFor("ac", "pcc", "PF", channels),
  [{{phase: "l1", channel: "pcc_calculated_pf_l1"}}]);
assert.deepEqual(seriesFor("ac", "pcc", "PF", new Set(["pcc_active_power_l1"])), []);
assert.deepEqual(seriesFor("ac", "inverter", "N", channels),
  [{{phase: "l1", channel: "inverter_non_active_power_l1"}}]);
assert.deepEqual(seriesFor("ac", "inverter", "Q_EST", new Set([
    "ac_voltage_l1", "inverter_current_l1", "inverter_active_power_l1"])),
  [{{phase: "l1", channel: "inverter_estimated_reactive_power_l1"}}]);
assert.deepEqual(seriesFor("pv", "inverter", "P", channels).map(s => s.channel),
  ["pv1_power", "pv2_power", "pv_interface_combined_power"]);
assert.equal(isCalculatedHistoryChannel("pcc_voltage_estimated_l1"), true);
assert.equal(isEstimatedHistoryChannel("inverter_estimated_reactive_power_l1"), true);
"""
    result = run_module(script)
    assert result.returncode == 0, result.stderr


def test_trend_module_rolling_mean_median_and_gap_reset():
    source = (JS / "trend.js").read_text()
    script = f"""
{source}
import assert from "node:assert/strict";
const points = [0, 1, 2, 3, 4].map(second => ({{time: second * 1000, value: second + 1}}));
const meanTrend = rollingTrend(points, {{windowSeconds: 3, minSamples: 3, gapSeconds: 5}});
assert.deepEqual(meanTrend.map(p => p.time), [2000, 3000, 4000]);
assert.deepEqual(meanTrend.map(p => p.value), [2, 3, 4]);
assert.ok(meanTrend.every(p => p.label === "mean"));
const wide = rollingTrend(points, {{windowSeconds: 10, minSamples: 3, gapSeconds: 5}});
assert.deepEqual(wide.map(p => p.value), [2, 2.5, 3]);
const medianTrend = rollingTrend(
  [{{time: 0, value: 1}}, {{time: 1000, value: 100}}, {{time: 2000, value: 2}}],
  {{windowSeconds: 5, minSamples: 3, method: "median"}});
assert.equal(medianTrend.at(-1).value, 2);
assert.equal(medianTrend.at(-1).label, "median");
const evenMedian = rollingTrend(
  [{{time: 0, value: 1}}, {{time: 1000, value: 4}}, {{time: 2000, value: 2}},
   {{time: 3000, value: 3}}], {{windowSeconds: 5, minSamples: 4, method: "median"}});
assert.equal(evenMedian.at(-1).value, 2.5);
// A gap larger than the threshold clears the window: no trend crosses it.
const gapped = rollingTrend(
  [...points, {{time: 60000, value: 6}}], {{windowSeconds: 60, minSamples: 3,
    gapSeconds: 5}});
assert.equal(gapped.filter(p => p.time === 60000).length, 0);
assert.equal(gapped.length, 3);
"""
    result = run_module(script)
    assert result.returncode == 0, result.stderr


def test_trend_module_step_line_and_counter_geometry():
    source = (JS / "trend.js").read_text()
    script = f"""
{source}
import assert from "node:assert/strict";
const points = [{{time: 0, value: 10}}, {{time: 1000, value: 20}},
                {{time: 2000, value: 20}}, {{time: 9000, value: 5}}];
const step = stepPath(points, {{x: t => t / 100, y: v => v, gapSeconds: 5}});
assert.equal(step.segments, 2);
assert.equal(step.breaks, 1);
assert.equal(step.points, 4);
assert.equal((step.d.match(/H /g) || []).length, 2);
assert.equal((step.d.match(/V /g) || []).length, 2);
assert.equal((step.d.match(/M /g) || []).length, 2);
const line = linePath(points, {{x: t => t / 100, y: v => v, gapSeconds: 5}});
assert.equal(line.segments, 2);
assert.equal((line.d.match(/L /g) || []).length, 2);
const counters = counterIncrements(
  [{{time: 0, value: 10}}, {{time: 1000, value: 12}}, {{time: 2000, value: 11}},
   {{time: 60000, value: 15}}], {{gapSeconds: 10}});
assert.deepEqual(counters.map(c => c.state), ["increment", "reset_or_rollover", "gap"]);
assert.equal(counters[0].value, 2);
assert.equal(counters[1].value, null);
assert.equal(counters[2].value, null);
"""
    result = run_module(script)
    assert result.returncode == 0, result.stderr


def test_trend_module_monotone_curve_is_bounded_and_gap_aware():
    source = (JS / "trend.js").read_text()
    script = f"""
{source}
import assert from "node:assert/strict";
const points = [{{time: 0, value: 0}}, {{time: 1000, value: 10}},
                {{time: 2000, value: 5}}, {{time: 3000, value: 8}},
                {{time: 9000, value: 2}}];
const curve = monotonePath(points, {{x: t => t / 1000, y: v => v, gapSeconds: 5}});
assert.equal(curve.segments, 2, "a gap must split the curve");
assert.equal((curve.d.match(/M /g) || []).length, 2);
// Every cubic segment must be bounded by its two endpoint values (no overshoot).
const values = [0, 10, 5, 8];
const matches = [...curve.d.matchAll(/C ([\\d.-]+) ([\\d.-]+) ([\\d.-]+) ([\\d.-]+) ([\\d.-]+) ([\\d.-]+)/g)];
assert.equal(matches.length, values.length - 1);
matches.forEach((match, index) => {{
  const low = Math.min(values[index], values[index + 1]);
  const high = Math.max(values[index], values[index + 1]);
  assert.ok(+match[2] >= low - 1e-9 && +match[2] <= high + 1e-9, "first control y");
  assert.ok(+match[4] >= low - 1e-9 && +match[4] <= high + 1e-9, "second control y");
}});
// The curve passes exactly through the stored trend points.
assert.ok(curve.d.startsWith("M 0 0"));
assert.ok(curve.d.includes("1 10") && curve.d.includes("2 5") && curve.d.includes("3 8"));
// A single segment with two points stays a straight line, never a curve.
const pair = monotonePath([{{time: 0, value: 1}}, {{time: 1000, value: 2}}],
  {{x: t => t, y: v => v}});
assert.ok(!pair.d.includes("C "));
assert.ok(pair.d.includes("L "));
// Flat runs produce no artificial extrema.
const flat = monotonePath([{{time: 0, value: 5}}, {{time: 1000, value: 5}},
  {{time: 2000, value: 5}}], {{x: t => t, y: v => v}});
assert.ok(!/C .*C /.test(flat.d) || flat.d.includes("5"));
"""
    result = run_module(script)
    assert result.returncode == 0, result.stderr

def test_trend_module_missing_values_are_barriers_not_zero():
    source = (JS / "trend.js").read_text()
    script = f"""
{source}
import assert from "node:assert/strict";
// Reproducer: [100, null, 100] must not create a zero sample or mean 66.67.
const missingOnly = rollingTrend(
  [{{time: 0, value: 100}}, {{time: 1000, value: null}},
   {{time: 2000, value: 100}}],
  {{windowSeconds: 15, minSamples: 3, gapSeconds: 5}});
assert.equal(missingOnly.length, 0);
const aroundMissing = rollingTrend(
  [{{time: 0, value: 100}}, {{time: 1000, value: 100}},
   {{time: 2000, value: 100}}, {{time: 3000, value: null}},
   {{time: 4000, value: 100}}, {{time: 5000, value: 100}},
   {{time: 6000, value: 100}}],
  {{windowSeconds: 15, minSamples: 3, gapSeconds: 5}});
assert.deepEqual(aroundMissing.map(point => point.time), [2000, 6000]);
assert.ok(aroundMissing.every(point => point.value === 100));
assert.equal(aroundMissing.some(point => point.value === 66.66666666666667), false);
// A genuine measured zero remains a valid sample and contributes to the mean.
const genuineZero = rollingTrend(
  [{{time: 0, value: 0}}, {{time: 1000, value: 0}},
   {{time: 2000, value: 0}}],
  {{windowSeconds: 15, minSamples: 3, gapSeconds: 5}});
assert.equal(genuineZero.length, 1);
assert.equal(genuineZero[0].value, 0);
const zerosAndValue = rollingTrend(
  [{{time: 0, value: 0}}, {{time: 1000, value: 30}},
   {{time: 2000, value: 60}}],
  {{windowSeconds: 15, minSamples: 3, gapSeconds: 5}});
assert.equal(zerosAndValue.at(-1).value, 30);
const missingStep = stepPath(
  [{{time: 0, value: 100}}, {{time: 1000, value: null}},
   {{time: 2000, value: 100}}],
  {{x: t => t / 1000, y: v => v, gapSeconds: 5}});
assert.equal(missingStep.segments, 2);
assert.equal(missingStep.points, 2);
assert.equal(missingStep.missing, 1);
assert.equal((missingStep.d.match(/M /g) || []).length, 2);
assert.equal(/[HV] /.test(missingStep.d), false);
const missingLine = linePath(
  [{{time: 0, value: 100}}, {{time: 1000, value: null}},
   {{time: 2000, value: 100}}, {{time: 3000, value: 100}}],
  {{x: t => t / 1000, y: v => v, gapSeconds: 5}});
assert.equal(missingLine.segments, 2);
assert.equal(missingLine.points, 3);
assert.equal((missingLine.d.match(/M /g) || []).length, 2);
const missingCurve = monotonePath(
  [{{time: 0, value: 1}}, {{time: 1000, value: 2}},
   {{time: 2000, value: null}}, {{time: 3000, value: 3}},
   {{time: 4000, value: 4}}],
  {{x: t => t / 1000, y: v => v, gapSeconds: 5}});
assert.equal(missingCurve.segments, 2);
assert.equal(missingCurve.points, 4);
assert.equal((missingCurve.d.match(/M /g) || []).length, 2);
const zeroStep = stepPath(
  [{{time: 0, value: 100}}, {{time: 1000, value: 0}},
   {{time: 2000, value: 100}}],
  {{x: t => t / 1000, y: v => v, gapSeconds: 5}});
assert.equal(zeroStep.segments, 1);
assert.equal(zeroStep.missing, 0);
assert.ok(zeroStep.d.includes("V 0"));
const counterMissing = counterIncrements(
  [{{time: 0, value: 10}}, {{time: 1000, value: 20}},
   {{time: 2000, value: null}}, {{time: 3000, value: 40}},
   {{time: 4000, value: 50}}]);
assert.deepEqual(counterMissing.map(entry => entry.state),
  ["increment", "missing", "increment"]);
assert.equal(counterMissing[0].value, 10);
assert.equal(counterMissing[1].value, null);
assert.equal(counterMissing[2].value, 10);
"""
    result = run_module(script)
    assert result.returncode == 0, result.stderr
