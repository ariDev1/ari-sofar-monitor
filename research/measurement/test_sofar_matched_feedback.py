#!/usr/bin/env python3
"""Focused synthetic/model regression tests for sofar_matched_feedback.py."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sofar_matched_feedback as m  # noqa: E402


def main():
    # Exact restricted-model formulas and monotonicity/truncation cases.
    assert m.q(19.9) == 10
    assert m.q(-19.9) == -10
    assert m.matched_pair(-60, (10, 10, 10)) == (120.0, 60.0)
    assert m.matched_pair(-60, (10, 10, 10), k=40) == (40.0, -20.0)
    assert m.matched_pair(-60, (10, 10, 10), b=80) == (40.0, -20.0)
    # V112 nonnegative under k=b=0 even off-grid for random-ish X/P2 values.
    for X in range(-200, 201, 7):
        for phases in ((10, -20, 30), (-100, 100, 0), (-1, -2, -3)):
            a, c = m.matched_pair(X, phases)
            assert c >= 0.0
    # Shared k/b theorem check and exhaustive count.
    a = m.analytical()
    assert a['counts']['total'] == 27951
    assert a['counts']['V120 positive, V112 negative'] == 0
    assert a['counts']['V120 negative, V112 positive'] == 13520
    assert a['sign_pairs']['-1,1'] == 13520
    assert a['sign_pairs']['1,1'] == 13520
    assert a['nonnegative_x_cases'] == 72500
    assert a['history_checks']['Labor Phase C']['signed_residual_w'] == 18.03
    assert a['bus_scale']['equivalent_f_for_18_03w_248_507s_to_zero_v'] == 0.0187
    # Dynamic phase -> packet -> regulator equivalence against the repository
    # simulator (120 cases), plus history and allocator checks.
    d = m.dynamic(ROOT)
    assert d['phase_packet_regulator_cases'] == 120
    assert d['history']['v120_helper0_levels[50]']['pass1_pass5_pass50_pass1500'][-1] == -50.0
    assert d['history']['v112_helper1_levels[350, 150, 50]']['pass1_pass5_pass50_pass1500'][-1] == -10.0
    assert d['allocator']['v120_-50']['charge_limit'] == -50.0
    assert d['allocator']['v112_50']['discharge_limit'] == 50.0
    print("reviewed matched-feedback regression tests passed")


if __name__ == '__main__':
    main()
