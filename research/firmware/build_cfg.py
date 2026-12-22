#!/usr/bin/env python3
"""Build a recursive C28x control-flow listing from a firmware binary.

Usage: build_cfg.py NAME BINARY RESET [--work-root DIR]

The private work root must contain:
  - disassembly/               (output directory; created if missing)
  - c28x_ref/c28x_cfg          (external decoder executable; not in Git)
and the firmware binary supplied as BINARY (not in Git). Base word address is
0x86000 for the DM/DS images used by this project. Output:
  <work-root>/disassembly/<NAME>_cfg_full.txt
The work root defaults to $RESEARCH_FIRMWARE_WORK_ROOT or
<repo>/.private-evidence/firmware-analysis-20261222.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys


def default_work_root() -> Path:
    env = os.environ.get('RESEARCH_FIRMWARE_WORK_ROOT')
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / '.private-evidence' / 'firmware-analysis-20261222'


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('name')
    ap.add_argument('binary')
    ap.add_argument('reset', help='reset root word address, e.g. 0x90ea9')
    ap.add_argument('--work-root', default=str(default_work_root()))
    args = ap.parse_args()
    root = Path(args.work_root)
    dis = root / 'disassembly'
    dis.mkdir(parents=True, exist_ok=True)
    decoder = root / 'c28x_ref' / 'c28x_cfg'
    if not decoder.exists():
        raise SystemExit(f'missing external decoder executable: {decoder}')
    path = Path(args.binary)
    base = 0x86000
    reset = int(args.reset, 0)
    data = path.read_bytes()
    n = len(data) // 2
    targets = {reset, 0x86100}
    i = 0
    while i < n:
        if data[2 * i:2 * i + 2] == b'\xff\xff':
            j = i
            while j < n and data[2 * j:2 * j + 2] == b'\xff\xff':
                j += 1
            if j - i > 0x100 and j < n:
                targets.add(base + j)
            i = j
        else:
            i += 1
    for i in range(n - 1):
        w0 = int.from_bytes(data[2 * i:2 * i + 2], 'big')
        w1 = int.from_bytes(data[2 * i + 2:2 * i + 4], 'big')
        if (w0 & 0xffc0) in (0x7640, 0x0040, 0x0080, 0x00c0):
            t = (w0 << 16 | w1) & 0x3fffff
            if base <= t < base + n:
                targets.add(t)
    cmd = [str(decoder), str(path)] + [hex(x) for x in sorted(targets)]
    out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, timeout=120)
    print(args.name, 'roots', len(targets), out.stderr.strip())
    (dis / f'{args.name}_cfg_full.txt').write_text(out.stdout)


if __name__ == '__main__':
    main()
