#!/usr/bin/env python3
"""Read-only ARM Thumb-2 disassembler with PC-relative literal annotation.

Usage: disarm.py BINARY START END
START/END are integers or 0x-prefixed offsets into the binary. Requires the
third-party capstone Python package (install separately; not vendored in Git).
"""
import sys, struct, re
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
if len(sys.argv) != 4:
    raise SystemExit('usage: disarm.py BINARY START END')
path=sys.argv[1]; start=int(sys.argv[2],0); end=int(sys.argv[3],0)
d=open(path,'rb').read(); md=Cs(CS_ARCH_ARM,CS_MODE_THUMB)
for i in md.disasm(d[start:end],start):
    extra=''
    if i.mnemonic.startswith('ldr') and '[pc' in i.op_str:
        m=re.search(r'#(0x[0-9a-f]+)',i.op_str)
        if m:
            la=((i.address+4)&~3)+int(m.group(1),16)
            val=struct.unpack_from('<I',d,la)[0] if la+4<=len(d) else 0
            extra=f' ; [0x{la:x}]={val:08x}'
    print(f'0x{i.address:x}: {i.mnemonic} {i.op_str}{extra}')
