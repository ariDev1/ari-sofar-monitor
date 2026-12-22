#!/usr/bin/env python3
"""Read-only helper: extract a C28x listing range with approximate DP-page comments.

Usage: disasm_range.py LISTING START END [--no-dp]
Addresses are hex word addresses. No firmware or device state is modified.
The LISTING is a tool-generated private disassembly listing; firmware binaries
and disassembly dumps are intentionally excluded from Git.
"""
import re
import sys

PAGE_NAMES = {
    0x16: "p16", 0x17: "p17", 0x18: "p18", 0x19: "p19", 0x1A: "p1A",
    0x1B: "p1B", 0x1C: "p1C", 0x1D: "p1D", 0x1F: "p1F", 0x6: "p6",
    0x7: "p7", 0xB: "pB", 0xD: "pD", 0xE: "pE", 0xF: "pF",
    0x25A: "p25A", 0x25B: "p25B", 0x259: "p259", 0x24F: "p24F",
    0x250: "p250", 0x3B2: "p3B2", 0x3B6: "p3B6", 0x3B7: "p3B7",
    0x3B8: "p3B8", 0x3BC: "p3BC", 0x3BD: "p3BD", 0x3C1: "p3C1",
    0x3C2: "p3C2", 0x3C4: "p3C4", 0x3C5: "p3C5", 0x3C6: "p3C6",
    0x3CD: "p3CD", 0x3CE: "p3CE", 0x3CF: "p3CF", 0x3D4: "p3D4",
    0x3D8: "p3D8", 0x3DC: "p3DC", 0x3DE: "p3DE", 0x3DF: "p3DF",
    0x3E3: "p3E3", 0x3E4: "p3E4", 0x3E5: "p3E5", 0x3E6: "p3E6",
    0x3E8: "p3E8", 0x3E9: "p3E9", 0x3F: "p3F", 0x40C: "p40C",
    0x35F: "p35F", 0x35D: "p35D", 0x286: "p286", 0x285: "p285",
    0x289: "p289", 0x28A: "p28A", 0x45A: "p45A", 0x45B: "p45B",
}

PAT = re.compile(r"^(0x[0-9a-f]+)\s+(.*)$")


def load(path):
    rows = []
    for line in open(path):
        m = PAT.match(line)
        if not m:
            continue
        rows.append((int(m.group(1), 16), m.group(2).rstrip("\n")))
    return rows


def main():
    if len(sys.argv) < 4:
        raise SystemExit(__doc__)
    listing = sys.argv[1]
    start = int(sys.argv[2], 16)
    end = int(sys.argv[3], 16)
    show_dp = "--no-dp" not in sys.argv
    rows = load(listing)
    dp = None
    for addr, text in rows:
        m = re.search(r"movw dp, #0x([0-9a-f]+)", text)
        if m:
            dp = int(m.group(1), 16)
        if start <= addr <= end:
            page = PAGE_NAMES.get(dp, f"p{dp:x}") if dp is not None else "?"
            print(f"0x{addr:05x} [{page}] {text}")


if __name__ == "__main__":
    main()
