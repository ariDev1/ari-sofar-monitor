#!/usr/bin/env python3
"""Offline analysis of V120005 vs V112351 DS regulation sign regions.

Focus: the 70/441 synthetic operating points where the shared DS Passive
regulation functions (V120 0x87BA5, V112 0x88507) produce sign-different
field output under identical zero synthetic feedback and symmetric Self-use
bounds, plus conditional mapping of preserved ARI/Labor measurements onto the
model regions and Passive schedule control regions.

Only the offline model and preserved private evidence are read; no device,
gateway, service, production database or network is contacted.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "research" / "models", ROOT / "research" / "measurement"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import simulate_ds_passive as sim  # noqa: E402

PMAX_W = 10000.0
GRID = list(range(-200, 201, 20))
NAMES = (
    "pv1_power", "pv2_power", "battery1_power", "battery1_voltage",
    "battery1_current", "inverter_active_power_total", "pcc_active_power_total",
    "active_power_load_system_reported", "load_active_power_total",
    "active_power_external_generation_reported",
)
ACTIVE_POWER = "inverter_active_power_total"


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def sign_status(v: float, eps: float = 1e-9) -> int:
    return (v > eps) - (v < -eps)


def closed_form_final_arg(variant: str, x: float, y: float,
                          pmax: float = PMAX_W) -> float:
    """Exact steady final_arg of the simulator baseline for the 70-point scan.

    Inputs are synthetic 3B7@00 (x) and 3B7@02 (y); all other feedback
    (z,w,b,c), packet offsets, extra flags and scale state are zero, the
    schedule is Self-use symmetric [-pmax,+pmax], and Gdes=P4=P5=0.
    V120 steady final_arg = x - 2y; V112 = 2x - 2y (clamped by helper bounds).
    """
    raw = x - 2.0 * y if variant == "v120" else 2.0 * (x - y)
    return clamp(raw, -float(pmax), float(pmax))


def closed_form_with_b(variant: str, x: float, y: float, b: float,
                       pmax: float = PMAX_W) -> float:
    """Zero-scale baseline extension for nonzero 3BD@16 b (e=0, z=w=c=0)."""
    raw = (x - 2.0 * y - b) if variant == "v120" else (2.0 * (x - y) - b)
    return clamp(raw, -float(pmax), float(pmax))


def classify_region(x: float, y: float) -> dict:
    """Classify sign relation of the two baseline raw expressions.

    V120 raw = x - 2y; V112 raw = 2(x-y).  For pmax>0 the symmetric clamp
    preserves the sign of every nonzero raw expression.  Strict opposite
    directions require x strictly between y and 2y.  Boundary lines x=y
    (V112 zero) and x=2y (V120 zero) are reported separately.
    """
    a = x - 2.0 * y
    b = 2.0 * (x - y)
    sa, sb = sign_status(a), sign_status(b)
    strict_opposite = (sa * sb) < 0
    zero_vs_nonzero = (sa == 0) != (sb == 0)
    if strict_opposite:
        if y > 0:
            region = "strict_y_positive_V120_charge_V112_discharge"
        else:
            region = "strict_y_negative_V120_discharge_V112_charge"
    elif sa == 0 and sb == 0:
        region = "both_zero_origin"
    elif sa == 0:
        region = "boundary_x_eq_2y_V120_zero_V112_nonzero"
    elif sb == 0:
        region = "boundary_x_eq_y_V112_zero_V120_nonzero"
    elif sa == sb:
        region = "same_direction"
    else:  # pragma: no cover - exhaustive for scalar signs
        region = "other"
    return {
        "x": x, "y": y,
        "raw_v120": a, "raw_v112": b,
        "sign_v120": sa, "sign_v112": sb,
        "strict_opposite": strict_opposite,
        "zero_vs_nonzero": zero_vs_nonzero,
        "sign_different": sa != sb,
        "region": region,
    }


def grid_region_analysis() -> dict:
    rows = []
    counts = Counter()
    strict = 0
    boundary = 0
    formula_mismatches = 0
    for x in GRID:
        for y in GRID:
            c = classify_region(x, y)
            a = sim.steady("v120", 0.0, -PMAX_W, PMAX_W,
                           sim.RegInput(x=x, y=y, en=1, count=1),
                           passes=1500).final_arg
            b = sim.steady("v112", 0.0, -PMAX_W, PMAX_W,
                           sim.RegInput(x=x, y=y, en=1, count=1),
                           passes=1500).final_arg
            ea = closed_form_final_arg("v120", x, y)
            eb = closed_form_final_arg("v112", x, y)
            if abs(a - ea) > 1e-6 or abs(b - eb) > 1e-6:
                formula_mismatches += 1
            c.update({"model_v120": round(a, 3), "model_v112": round(b, 3),
                      "formula_v120": ea, "formula_v112": eb})
            if c["sign_different"]:
                rows.append(c)
                counts[c["region"]] += 1
                if c["strict_opposite"]:
                    strict += 1
                if c["zero_vs_nonzero"]:
                    boundary += 1
    return {
        "contract": "synthetic_internal_feedback_not_measured",
        "grid": {"x_values": GRID, "y_values": GRID, "points": len(GRID) ** 2,
                 "pmax_w": PMAX_W,
                 "bounds": "Self-use symmetric [-Pmax,+Pmax], Gdes=P4=P5=0",
                 "state": "zero feedback z=w=b=c=0, default flags, scale_3e=0"},
        "closed_forms": {
            "v120": "clamp(x - 2*y, -Pmax, +Pmax)",
            "v112": "clamp(2*(x - y), -Pmax, +Pmax)",
            "difference_v120_minus_v112_raw": "-x",
            "strict_opposite_condition": "x strictly between y and 2*y (y != 0)",
            "boundary_condition": "x == y (V112 zero) or x == 2*y (V120 zero)",
        },
        "counts": {
            "sign_difference_points": len(rows),
            "sign_difference_fraction": len(rows) / (len(GRID) ** 2),
            "strict_opposite": strict,
            "zero_vs_nonzero": boundary,
            "by_sign_pair": {
                f"{sa},{sb}": n for (sa, sb), n in sorted(
                    Counter((r["sign_v120"], r["sign_v112"]) for r in rows).items())
            },
            "by_region": dict(sorted(counts.items())),
            "formula_mismatches": formula_mismatches,
        },
        "points": rows,
    }


def _b_sensitivity() -> list[dict]:
    out = []
    for b in (-20.0, 0.0, 20.0, 50.0):
        inp = sim.RegInput(x=60.0, y=40.0, b=b, en=1, count=1)
        a = sim.steady("v120", 0.0, -PMAX_W, PMAX_W, inp, passes=1500).final_arg
        c = sim.steady("v112", 0.0, -PMAX_W, PMAX_W, inp, passes=1500).final_arg
        out.append({
            "x": 60.0, "y": 40.0, "b_3bd16": b,
            "v120_model": a, "v112_model": c,
            "v120_formula": closed_form_with_b("v120", 60.0, 40.0, b),
            "v112_formula": closed_form_with_b("v112", 60.0, 40.0, b),
        })
    return out


def control_region_sweep() -> dict:
    schedules = {
        "selfuse_symmetric_10000": (-PMAX_W, PMAX_W),
        "passive_blo100_bup400": (100.0, 400.0),
        "passive_blo50_bup400": (50.0, 400.0),
        "passive_blo200_bup400": (200.0, 400.0),
    }
    out = {}
    for label, (blo, bup) in schedules.items():
        vals = {"v120": [], "v112": []}
        for x in GRID:
            for y in GRID:
                inp = sim.RegInput(x=x, y=y, en=1, count=1)
                for variant in ("v120", "v112"):
                    s = sim.steady(variant, 0.0, blo, bup, inp, passes=1200)
                    vals[variant].append(s.final_arg)
        out[label] = {
            "blo_w": blo, "bup_w": bup,
            "v120": {"min": min(vals["v120"]), "max": max(vals["v120"]),
                     "all_negative_charge_side": all(v < 0 for v in vals["v120"])},
            "v112": {"min": min(vals["v112"]), "max": max(vals["v112"]),
                     "all_negative_charge_side": all(v < 0 for v in vals["v112"])},
            "synthetic_grid_only": True,
        }
    # Explicit mixed-feedback Passive robustness check (default flags).
    robust = []
    for variant in ("v120", "v112"):
        for x, y, b in [(-200, 200, 50), (200, -200, 50), (60, 40, -50), (0, 0, 100)]:
            s = sim.steady(variant, 0.0, 100.0, 400.0,
                           sim.RegInput(x=x, y=y, b=b, en=1, count=1), passes=1500)
            robust.append({"variant": variant, "x": x, "y": y, "b": b,
                           "helper_out": s.helper_out, "final_arg": s.final_arg})
    out["passive_100_400_mixed_feedback"] = robust
    return out


def _stats(values: list[float]) -> dict:
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return {"n": 0, "mean": None, "min": None, "max": None}
    return {"n": len(vals), "mean": statistics.mean(vals),
            "min": min(vals), "max": max(vals)}


def _direction_from_battery(mean_w: float | None) -> str | None:
    if mean_w is None:
        return None
    if mean_w > 0:
        return "charge_reported_positive_battery"
    if mean_w < 0:
        return "discharge_reported_negative_battery"
    return "zero"


def _map_window(label: str, device: str, firmware: str, classification: str,
                mode: str, schedule: str, cycles: list[dict],
                passive_bound: bool = False) -> dict:
    x_vals = [c["inverter_active_power_total"] for c in cycles
              if c.get("inverter_active_power_total") is not None]
    bat = _stats([c.get("battery1_power") for c in cycles])
    inv = _stats(x_vals)
    pcc = _stats([c.get("pcc_active_power_total") for c in cycles])
    pv = _stats([c.get("pv1_power", 0.0) for c in cycles])
    x_mean = inv["mean"]
    out = {
        "label": label, "device": device, "firmware": firmware,
        "classification": classification, "mode": mode, "schedule": schedule,
        "n_cycles": len(cycles),
        "battery_power_w": bat,
        "x_proxy_reported_inverter_total_w": inv,
        "pcc_active_power_total_w": pcc,
        "pv1_power_w": pv,
        "observed_battery_direction": _direction_from_battery(bat["mean"]),
        "passive_positive_bound_dominated": passive_bound,
    }
    if x_vals:
        pos = sum(1 for v in x_vals if v > 0)
        neg = sum(1 for v in x_vals if v < 0)
        zero = sum(1 for v in x_vals if v == 0)
        out["x_proxy_sign_counts"] = {"positive": pos, "negative": neg,
                                      "zero": zero, "n": len(x_vals)}
    if x_mean is not None and not passive_bound:
        v120_d, v112_d = x_mean / 2.0, x_mean
        # Raw baseline signs at y=0 (x-axis projection, not measured y).
        y0_v120 = closed_form_final_arg("v120", x_mean, 0.0)
        y0_v112 = closed_form_final_arg("v112", x_mean, 0.0)
        if x_mean > 0:
            div_interval = [v120_d, v112_d]
            div_dirs = {"v120": "charge", "v112": "discharge"}
        elif x_mean < 0:
            div_interval = [v112_d, v120_d]
            div_dirs = {"v120": "discharge", "v112": "charge"}
        else:
            div_interval = None
            div_dirs = None
        # Conditional y requirement for the measured device's firmware to
        # match observed reported battery direction under the baseline law.
        y_cond = None
        is_v120 = firmware.upper().startswith("V120")
        if is_v120:
            if out["observed_battery_direction"] == "charge_reported_positive_battery":
                y_cond = f"y > {v120_d:.3f} W (V120 negative/charge side)"
            elif out["observed_battery_direction"] == "discharge_reported_negative_battery":
                y_cond = f"y < {v120_d:.3f} W (V120 positive/discharge side)"
        else:
            if out["observed_battery_direction"] == "charge_reported_positive_battery":
                y_cond = f"y > {v112_d:.3f} W (V112 negative/charge side)"
            elif out["observed_battery_direction"] == "discharge_reported_negative_battery":
                y_cond = f"y < {v112_d:.3f} W (V112 positive/discharge side)"
        out["region_map_at_mean_x"] = {
            "x_mean_proxy_w": x_mean,
            "v120_zero_threshold_y_w": v120_d,
            "v112_zero_threshold_y_w": v112_d,
            "y_equals_zero_projection": {
                "final_v120": y0_v120, "final_v112": y0_v112,
                "note": "y=0 projection only; internal y=3B7@02 is unobserved",
            },
            "strict_divergence_y_interval_at_x_mean": div_interval,
            "strict_divergence_directions": div_dirs,
            "observed_direction_conditional_y": y_cond,
            "note": "conditional synthetic mapping; y=3B7@02 and hidden states unobserved",
        }
    if passive_bound:
        try:
            blo = float(schedule.split("Blo=")[1].split()[0])
        except (IndexError, ValueError):
            blo = None
        if blo is not None:
            out["default_passive_charge_side_final_arg"] = -blo
    return out


def _load_ari_historical(root: Path) -> list[dict]:
    p = root / "experiment-20261219T102453Z-production-snapshot" / "ari_decoded.csv.gz"
    if not p.exists():
        return []
    rows: dict[str, dict] = {}
    with gzip.open(p, "rt") as f:
        for r in csv.DictReader(f):
            if r["name"] not in NAMES:
                continue
            cid = r["cycle_id"]
            rows.setdefault(cid, {})[r["name"]] = float(r["value"])
            rows[cid]["_t"] = r["response_timestamp"]
    windows = [
        ("ari_selfuse_0847", "mode0 Self-use", "symmetric (default)",
         "2026-12-19T08:47:40", "2026-12-19T08:51:56", False),
        ("ari_selfuse_0925", "mode0 Self-use", "symmetric (default)",
         "2026-12-19T09:25:02", "2026-12-19T10:03:46", False),
        ("ari_passive_pre_S1_0852", "mode3 Passive", "Gdes=0 Blo=50 Bup=400",
         "2026-12-19T08:52:29", "2026-12-19T09:00:01", True),
        ("ari_passive_L12_1014", "mode3 Passive", "Gdes=0 Blo=50 Bup=400",
         "2026-12-19T10:14:02", "2026-12-19T10:25:13", True),
    ]
    out = []
    for label, mode, sched, start, end, passive in windows:
        cycles = [c for c in rows.values()
                  if c.get("_t") and start <= c["_t"][:19] < end]
        out.append(_map_window(label, "ARI", "V120005", "historical_zero_PV",
                               mode, sched, cycles, passive_bound=passive))
    return out


def _load_labor_passive(root: Path) -> list[dict]:
    p = root / "experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z" / "measurements.jsonl.gz"
    if not p.exists():
        return []
    rows: dict[str, dict] = {}
    with gzip.open(p, "rt") as f:
        for line in f:
            r = json.loads(line)
            if (r.get("device_id") == "inverter_lab" and r.get("name") in NAMES
                    and "2026-12-21T20:22:49" <= r.get("response_received_at", "")
                    <= "2026-12-21T20:26:23"):
                rows.setdefault(r["cycle_id"], {})[r["name"]] = float(r["value"])
    return [_map_window("labor_passive_20261221_2022", "Labor", "V112351",
                        "historical_zero_PV", "mode3 Passive",
                        "Gdes=0 Blo=50 Bup=400", list(rows.values()),
                        passive_bound=True)]


def _load_current_bundle(bundle: Path, label: str, mode: str,
                         schedule: str, passive: bool,
                         window: tuple[str, str] | None = None) -> list[dict]:
    if not (bundle / "measurements.jsonl.gz").exists():
        return []
    rows: dict[str, dict] = {}
    with gzip.open(bundle / "measurements.jsonl.gz", "rt") as f:
        for line in f:
            r = json.loads(line)
            if r.get("name") in NAMES:
                rows.setdefault(r["cycle_id"], {})[r["name"]] = float(r["value"])
    start, end = window or ("0000", "9999")
    # Filter by response_received_at only when window supplied; cycles rows
    # preserve all measurement rows with timestamps.
    if window:
        keep = set()
        with gzip.open(bundle / "measurements.jsonl.gz", "rt") as f:
            for line in f:
                r = json.loads(line)
                t = r.get("response_received_at", "")
                if start <= t <= end:
                    keep.add(r["cycle_id"])
        cycles = [c for cid, c in rows.items() if cid in keep]
    else:
        cycles = list(rows.values())
    return [_map_window(label, "ARI", "V120005", "current_dc_supported",
                        mode, schedule, cycles, passive_bound=passive)]


def _documented_labor_phase_c() -> dict:
    """Documented preserved Labor Self-use Phase C means (no private bundle
    present in this checkout). Values from the read-only reconstruction in
    docs/research/labor-selfuse-phase-control-and-ari-comparison-20261222.md
    §9.20.1/§9.20.7 (249 cycles, 2026-12-22 11:21:26-11:25 UTC region)."""
    cycles = [{"battery1_power": 77.67, "inverter_active_power_total": -59.64,
               "pcc_active_power_total": 0.56, "pv1_power": 0.0}] * 249
    row = _map_window("labor_selfuse_phase_c_20261222", "Labor", "V112351",
                      "historical_zero_PV_documented_means", "mode0 Self-use",
                      "symmetric (V112)", cycles, passive_bound=False)
    row["source"] = "docs/research/labor-selfuse-phase-control-and-ari-comparison-20261222.md §9.20.1"
    row["note"] = "mean-level documented target, not raw rows in this checkout"
    return row


def window_region_map(evidence_root: Path) -> list[dict]:
    rows = []
    rows.extend(_load_ari_historical(evidence_root))
    rows.extend(_load_labor_passive(evidence_root))
    rows.append(_documented_labor_phase_c())
    rows.extend(_load_current_bundle(
        evidence_root / "ari-dc-supported-20261223T1635Z-1645Z",
        "ari_current_dc_passive_0_200_400", "mode3 Passive",
        "Gdes=0 Blo=200 Bup=400", True, None))
    rows.extend(_load_current_bundle(
        evidence_root / "ari-dc-supported-selfuse-postrestore-20261223T1649Z-1657Z",
        "ari_current_dc_postrestore_selfuse", "mode0 Self-use",
        "stored Passive 0/0/0; mode-0 symmetric", False, None))
    return rows


def self_test() -> None:
    assert closed_form_final_arg("v120", 60, 40) == -20.0
    assert closed_form_final_arg("v112", 60, 40) == 40.0
    assert classify_region(60, 40)["region"] == "strict_y_positive_V120_charge_V112_discharge"
    assert classify_region(-60, -40)["region"] == "strict_y_negative_V120_discharge_V112_charge"
    assert classify_region(20, 20)["region"] == "boundary_x_eq_y_V112_zero_V120_nonzero"
    assert classify_region(40, 20)["region"] == "boundary_x_eq_2y_V120_zero_V112_nonzero"
    g = grid_region_analysis()
    assert g["grid"]["points"] == 441
    assert g["counts"]["sign_difference_points"] == 70
    assert g["counts"]["strict_opposite"] == 40
    assert g["counts"]["zero_vs_nonzero"] == 30
    assert g["counts"]["formula_mismatches"] == 0
    assert all(abs(r["v120_model"] - r["v120_formula"]) < 1e-6 and
               abs(r["v112_model"] - r["v112_formula"]) < 1e-6
               for r in _b_sensitivity())
    print("DS regulation region synthetic self-test passed")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--evidence-root", default=str(ROOT / ".private-evidence"))
    ap.add_argument("--output", default=None)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        self_test()
        return
    out = {
        "contract": "ds_regulation_sign_regions_v1",
        "read_only": True,
        "physical_control": False,
        "grid_region_analysis": grid_region_analysis(),
        "b_sensitivity_synthetic": _b_sensitivity(),
        "control_region_sweep": control_region_sweep(),
        "preserved_window_region_map": window_region_map(Path(a.evidence_root)),
    }
    text = json.dumps(out, indent=2, sort_keys=True) + "\n"
    if a.output:
        Path(a.output).write_text(text)
    else:
        print(text)


if __name__ == "__main__":
    main()
