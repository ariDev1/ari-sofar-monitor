#!/usr/bin/env python3
"""Synthetic tests for analyze_channel_transition.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_channel_transition as a  # noqa: E402


def main():
    a.self_test()
    assert a.signed_i32([0, 0]) == 0
    assert a.signed_i32([0xFFFF, 0xFF00]) == -256
    assert a.signed_i32([0, 50]) == 50
    print("channel-transition analyzer tests passed")


if __name__ == "__main__":
    main()
