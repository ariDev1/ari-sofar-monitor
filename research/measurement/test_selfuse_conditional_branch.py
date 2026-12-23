#!/usr/bin/env python3
"""Synthetic tests for analyze_selfuse_conditional_branch.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_selfuse_conditional_branch as a  # noqa: E402


def main():
    a.self_test()
    comp = a.synthetic_ds_comparison()
    assert comp["grid_scan"]["points"] == 441
    assert comp["grid_scan"]["sign_difference_points"] == 70
    row = next(r for r in comp["rows"] if r["feedback"] == "x=-60,y=-220")
    assert row["v120_branch_blo_-7"] == 7.0
    assert row["v120_branch_blo_0"] == 0.0
    assert row["v112_selfuse"] == 320.0
    print("self-use conditional branch analyzer tests passed")


if __name__ == "__main__":
    main()
