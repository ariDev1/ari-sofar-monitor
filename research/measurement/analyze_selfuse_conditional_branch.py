#!/usr/bin/env python3
"""Offline analysis of V120005 Self-use conditional branch (0x15A2) vs V112351.

Uses only preserved private evidence when present and the offline DS model; no
device, gateway, service, production database or network access.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "research" / "models"
if str(MODELS) not in sys.path:
    sys.path.insert(0, str(MODELS))

import simulate_ds_passive as sim  # noqa: E402

NAMES = (
    "pv1_power", "pv2_power", "battery1_power", "battery1_voltage",
    "battery1_current", "inverter_active_power_total", "pcc_active_power_total",
    "active_power_load_system_reported", "load_active_power_total",
    "active_power_external_generation_reported",
)


def _stats(values):
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return None
    return {
        "n": len(vals), "mean": statistics.mean(vals),
        "median": statistics.median(vals), "min": min(vals), "max": max(vals),
    }


def _branch_record(t_raw: int, threshold_raw: int, pmax_w: float = 10000.0):
    """Exact ARM V120 conditional fields as static code writes them.

    t_raw is the signed 10 W-unit raw register combination from 0x0485/0x0488/
    0x04AE. threshold_raw is the 10 W-unit value at 0x20014228+0x4E. The
    result is written directly into the Watt-valued schedule Blo field.
    """
    avail = max(0, int(t_raw) - int(threshold_raw))
    return -min(pmax_w, float(avail))


def load_ari_selfuse(evidence_root: Path):
    p = evidence_root / "experiment-20261219T102453Z-production-snapshot" / "ari_decoded.csv.gz"
    if not p.exists():
        return None
    rows = defaultdict(dict)
    with gzip.open(p, "rt") as f:
        for r in csv.DictReader(f):
            if r["name"] in NAMES:
                rows[r["cycle_id"]][r["name"]] = float(r["value"])
                rows[r["cycle_id"]]["_t"] = r["response_timestamp"]
    windows = [
        ("ari_selfuse_0847", "2026-12-19T08:47:40", "2026-12-19T08:51:56"),
        ("ari_selfuse_0925", "2026-12-19T09:25:02", "2026-12-19T10:03:46"),
        ("ari_passive_L12_1014", "2026-12-19T10:14:02", "2026-12-19T10:25:13"),
    ]
    out = {}
    for label, start, end in windows:
        win = [c for c in rows.values() if c.get("_t") and start <= c["_t"][:19] < end]
        t_vals = []
        for c in win:
            inv = c.get("inverter_active_power_total")
            pcc = c.get("pcc_active_power_total")
            ext = c.get("active_power_external_generation_reported", 0.0)
            if inv is not None and pcc is not None:
                t_vals.append(round(inv / 10.0) - round(pcc / 10.0) + round(ext / 10.0))
        out[label] = {
            "n_cycles": len(win),
            "battery_power_w": _stats(c.get("battery1_power") for c in win),
            "inverter_active_power_total_w": _stats(c.get("inverter_active_power_total") for c in win),
            "pcc_active_power_total_w": _stats(c.get("pcc_active_power_total") for c in win),
            "system_load_0x04af_w": _stats(c.get("active_power_load_system_reported") for c in win),
            "t_raw_10w_units": _stats(t_vals),
            "conditional_blo_w_by_threshold_raw": {
                str(thr): _stats(_branch_record(t, thr) for t in t_vals)
                for thr in (0, 10, 50, 100, 500, 1000)
            },
        }
    return out


def load_labor_c(evidence_root: Path):
    p = evidence_root / "experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z" / "measurements.jsonl.gz"
    if not p.exists():
        return None
    rows = defaultdict(dict)
    with gzip.open(p, "rt") as f:
        for line in f:
            r = json.loads(line)
            if r["device_id"] == "inverter_lab" and r["name"] in NAMES and \
                    "2026-12-21T20:22:49" <= r["response_received_at"] <= "2026-12-21T20:26:23":
                rows[r["cycle_id"]][r["name"]] = float(r["value"])
    win = list(rows.values())
    return {
        "n_cycles": len(win),
        "battery_power_w": _stats(c.get("battery1_power") for c in win),
        "inverter_active_power_total_w": _stats(c.get("inverter_active_power_total") for c in win),
        "pcc_active_power_total_w": _stats(c.get("pcc_active_power_total") for c in win),
        "system_load_0x04af_w": _stats(c.get("active_power_load_system_reported") for c in win),
        "note": "Labor Passive 0/50/400 preserved 2026-12-21 window; Dec22 Phase C Self-use values are in docs/research/labor-selfuse-rc-load-experiment-20261222.md",
    }


def load_current_bundle(bundle: Path, window: tuple[str, str] | None = None):
    if not bundle.exists():
        return None
    vals = defaultdict(dict)
    with gzip.open(bundle / "measurements.jsonl.gz", "rt") as f:
        for line in f:
            r = json.loads(line)
            if r["name"] in NAMES:
                vals[r["cycle_id"]][r["name"]] = float(r["value"])
    win = list(vals.values())
    mode = []
    setpoints = []
    start, end = window or ("0000", "9999")
    with gzip.open(bundle / "auxiliary_blocks.jsonl.gz", "rt") as f:
        for line in f:
            r = json.loads(line)
            t = r.get("response_received_at") or ""
            if not (start <= t <= end):
                continue
            if r.get("parameter_id") == "energy_storage_mode":
                mode.append(r.get("raw_words_json"))
            elif r.get("parameter_id") == "passive_setpoints":
                setpoints.append(r.get("raw_words_json"))
    mode_set = sorted(set(mode))
    if mode_set == ["[3]"] and sorted(set(setpoints)) == ["[0, 0, 0, 200, 0, 400]"]:
        interp = "mode 3 Passive, Gdes=0 Blo=200 Bup=400"
    elif mode_set == ["[0]"] and sorted(set(setpoints)) == ["[0, 0, 0, 0, 0, 0]"]:
        interp = "mode 0 Self-use, stored Passive schedule 0/0/0 (mode-0 branch executes only if internal conditions met)"
    else:
        interp = "see raw mode/schedule fields"
    return {
        "n_cycles": len(win),
        "pv1_power_w": _stats(c.get("pv1_power") for c in win),
        "battery_power_w": _stats(c.get("battery1_power") for c in win),
        "inverter_active_power_total_w": _stats(c.get("inverter_active_power_total") for c in win),
        "pcc_active_power_total_w": _stats(c.get("pcc_active_power_total") for c in win),
        "system_load_0x04af_w": _stats(c.get("active_power_load_system_reported") for c in win),
        "operating_mode_raw_words": mode_set,
        "passive_setpoints_raw_words": sorted(set(setpoints)),
        "schedule_interpretation": interp,
    }


def synthetic_ds_comparison():
    rows = []
    inputs = [
        ("zero", 0, 0),
        ("x=-60,y=-220", -60, -220),
        ("x=-60,y=0", -60, 0),
        ("x=20,y=-20", 20, -20),
        ("x=60,y=40", 60, 40),
    ]
    pmax = 10000.0
    for label, x, y in inputs:
        inp = sim.RegInput(x=x, y=y, en=1, count=1)
        row = {"feedback": label}
        for name, variant, blo, bup, g in [
            ("v112_selfuse", "v112", -pmax, pmax, 0.0),
            ("v120_selfuse_default", "v120", -pmax, pmax, 0.0),
            ("v120_branch_blo_-7", "v120", -7.0, pmax, 0.0),
            ("v120_branch_blo_0", "v120", 0.0, pmax, 0.0),
            ("v120_passive_200_400", "v120", 200.0, 400.0, 0.0),
            ("v112_passive_200_400", "v112", 200.0, 400.0, 0.0),
        ]:
            s = sim.steady(variant, g, blo, bup, inp, passes=1500)
            row[name] = round(s.final_arg, 2)
        rows.append(row)
    sign_diff = 0
    total = 0
    for x in range(-200, 201, 20):
        for y in range(-200, 201, 20):
            inp = sim.RegInput(x=x, y=y, en=1, count=1)
            a = sim.steady("v120", 0, -pmax, pmax, inp, passes=1500).final_arg
            b = sim.steady("v112", 0, -pmax, pmax, inp, passes=1500).final_arg
            total += 1
            if ((a > 1e-6) - (a < -1e-6)) != ((b > 1e-6) - (b < -1e-6)):
                sign_diff += 1
    return {
        "contract": "synthetic_internal_feedback_not_measured",
        "pmax_w": pmax,
        "rows": rows,
        "grid_scan": {"points": total, "sign_difference_points": sign_diff,
                      "sign_difference_fraction": sign_diff / total},
    }


def self_test():
    assert _branch_record(0, 0) == 0.0
    assert _branch_record(7, 0) == -7.0
    assert _branch_record(7, 5) == -2.0
    assert _branch_record(7, 10) == 0.0
    assert sim.selfuse_mode0_schedule("v112", 1000)["Blo"] == -1000.0
    assert sim.selfuse_mode0_schedule("v120", 1000, config_nibble=3,
                                      status_half=0, inv_total_raw=7,
                                      pcc_total_raw=0, threshold_raw=0)["Blo"] == -7.0
    assert sim.selfuse_mode0_schedule("v120", 1000, config_nibble=3,
                                      status_half=1, inv_total_raw=7)["Blo"] == -1000.0
    print("self-use conditional branch synthetic self-test passed")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--evidence-root", default=str(ROOT / ".private-evidence"))
    ap.add_argument("--current-bundle", default=None)
    ap.add_argument("--postrestore-bundle", default=None)
    ap.add_argument("--output", default=None)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        self_test()
        return
    root = Path(a.evidence_root)
    bundle = Path(a.current_bundle) if a.current_bundle else root / "ari-dc-supported-20261223T1635Z-1645Z"
    post = Path(a.postrestore_bundle) if a.postrestore_bundle else root / "ari-dc-supported-selfuse-postrestore-20261223T1649Z-1657Z"
    out = {
        "contract": "selfuse_conditional_branch_v1",
        "read_only": True,
        "physical_control": False,
        "v120_branch": {
            "address": "0x15A2",
            "conditions": [
                "ARM mode 0 Self-use handler 0x1574 executed",
                "bits3..6 of byte[0x20014292] (internal poll slave1 reg 0xA1 low byte) == 3",
                "halfword[0x200142A2] (0x4051 config flag, NVM block 0x4040..0x4053) == 0",
            ],
            "threshold": "signed dword[0x20014276] = int32(big-endian slave1 regs 0x0093-0x0094)/10, 10 W/LSB, runtime poll",
            "formula": "t_raw=raw_0x0485-raw_0x0488+raw_0x04AE; Blo=-min(Pmax,max(0,t_raw-threshold_raw)); Bup=+Pmax; Gdes=0",
            "note": "raw t/threshold counts are copied directly into the Watt-valued Blo schedule field",
        },
        "ari_historical": load_ari_selfuse(root),
        "labor_20261221_passive": load_labor_c(root),
        "current_20261223_bundle": load_current_bundle(bundle, ("2026-12-23T16:35:00", "2026-12-23T16:45:00")),
        "postrestore_selfuse_bundle": load_current_bundle(post, ("2026-12-23T16:49:05", "2026-12-23T16:57:00")),
        "synthetic_ds_comparison": synthetic_ds_comparison(),
    }
    text = json.dumps(out, indent=2, sort_keys=True) + "\n"
    if a.output:
        Path(a.output).write_text(text)
    else:
        print(text)


if __name__ == "__main__":
    main()
