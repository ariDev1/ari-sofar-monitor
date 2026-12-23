#!/usr/bin/env python3
"""Synthetic tests for analyze_ds_regulation_regions.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_ds_regulation_regions as a  # noqa: E402


def main():
    a.self_test()
    g = a.grid_region_analysis()
    counts = g["counts"]
    assert counts["sign_difference_fraction"] == 70 / 441
    assert counts["by_sign_pair"] == {"-1,0": 10, "-1,1": 20, "0,-1": 5, "0,1": 5, "1,-1": 20, "1,0": 10}
    assert counts["by_region"] == {
        "boundary_x_eq_2y_V120_zero_V112_nonzero": 10,
        "boundary_x_eq_y_V112_zero_V120_nonzero": 20,
        "strict_y_negative_V120_discharge_V112_charge": 20,
        "strict_y_positive_V120_charge_V112_discharge": 20,
    }
    c = a.control_region_sweep()
    for key in ("passive_blo100_bup400", "passive_blo50_bup400", "passive_blo200_bup400"):
        assert c[key]["v120"]["all_negative_charge_side"] is True
        assert c[key]["v112"]["all_negative_charge_side"] is True
    assert c["passive_blo100_bup400"]["v120"]["min"] == -400.0
    assert c["passive_blo100_bup400"]["v120"]["max"] == -100.0
    assert all(r["final_arg"] <= -100.0 for r in c["passive_100_400_mixed_feedback"])
    print("DS regulation region analyzer tests passed")


if __name__ == "__main__":
    main()
