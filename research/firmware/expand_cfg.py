#!/usr/bin/env python3
"""Expand recursive C28x CFG roots after returns; writes a listing for review.

Usage: expand_cfg.py NAME BINARY BASE RESET [--work-root DIR]

Requires the private work root with c28x_ref/c28x_cfg and disassembly/ (see
build_cfg.py). Output: <work-root>/disassembly/<NAME>_cfg_expanded.txt.
The decoder binary and firmware image remain outside Git.
"""
import argparse
import os
from pathlib import Path
import re
import subprocess


def default_work_root() -> Path:
    env = os.environ.get('RESEARCH_FIRMWARE_WORK_ROOT')
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / '.private-evidence' / 'firmware-analysis-20261222'


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('name')
    ap.add_argument('binary')
    ap.add_argument('base', type=lambda x: int(x, 0))
    ap.add_argument('reset', type=lambda x: int(x, 0))
    ap.add_argument('--work-root', default=str(default_work_root()))
    args = ap.parse_args()
    root = Path(args.work_root)
    dis = root / 'disassembly'
    dis.mkdir(parents=True, exist_ok=True)
    decoder = root / 'c28x_ref' / 'c28x_cfg'
    if not decoder.exists():
        raise SystemExit(f'missing external decoder executable: {decoder}')
    path = Path(args.binary)
    name, base, reset = args.name, args.base, args.reset
    data = path.read_bytes()
    n = len(data) // 2
    targets = {reset}
    for i in range(n - 1):
        w0 = int.from_bytes(data[2 * i:2 * i + 2], 'big')
        w1 = int.from_bytes(data[2 * i + 2:2 * i + 4], 'big')
        if (w0 & 0xffc0) in (0x7640, 0x0040, 0x0080, 0x00c0):
            t = (w0 << 16 | w1) & 0x3fffff
            if base <= t < base + n:
                targets.add(t)
    targets.add(0x86100)
    roots = set(targets)
    out = ''
    for it in range(8):
        cmd = [str(decoder), str(path)] + [hex(x) for x in sorted(roots)]
        out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, timeout=120).stdout
        lines = out.splitlines()
        add = set()
        for line in lines:
            m = re.match(r'0x([0-9a-f]+)\s+([0-9a-f]{4})(?:\s+([0-9a-f]{4}))?\s+(\S+)', line)
            if not m:
                continue
            a = int(m.group(1), 16)
            size_words = 2 if m.group(3) else 1
            mn = m.group(4)
            if mn in ('lretr', 'lrete', 'lret', 'iret', 'xret', 'xretc'):
                b = a + size_words
                if base <= b < base + n:
                    add.add(b)
        decoded = {int(l.split()[0], 16) for l in lines if l.startswith('0x')}
        newadd = {x for x in add if x not in decoded}
        print(name, 'iter', it, 'decoded', len(lines), 'roots', len(roots),
              'new_after_ret', len(newadd))
        if not newadd:
            break
        roots |= newadd
    (dis / f'{name}_cfg_expanded.txt').write_text(out)


if __name__ == '__main__':
    main()
