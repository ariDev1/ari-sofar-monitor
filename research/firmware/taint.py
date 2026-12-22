#!/usr/bin/env python3
"""Lightweight symbolic data-flow helper for C28x listing ranges.

Usage: taint.py LISTING START_WORD END_WORD
Reads a generated listing only; prints inferred p3B6/p3B7/p3B8 field
expressions for the requested range. No firmware binary is included in Git.
"""
import re,sys
if len(sys.argv) != 4:
    raise SystemExit('usage: taint.py LISTING START_WORD END_WORD')
fn=sys.argv[1]; start=int(sys.argv[2],16); end=int(sys.argv[3],16)
lines=[]
for line in open(fn):
 m=re.match(r'0x([0-9a-f]+)\s+(?:[0-9a-f]{4}(?: [0-9a-f]{4})?\s+)?(.*)$',line)
 if m:
  a=int(m.group(1),16)
  if start<=a<=end: lines.append((a,m.group(2).strip()))
regs={f'r{i}h':f'r{i}h_0' for i in range(8)}
dp=0
mem={} # (page,off)->expr
def page_name(dp):
 return {0x16:'p16',0x17:'p17',0x3b6:'p3b6',0x3b7:'p3b7',0x3b8:'p3b8',0xf:'pF',0x19:'p19',0x1c:'p1c',0x18:'p18',0x1a:'p1a',0x1b:'p1b',0x15:'p15'}.get(dp,hex(dp))
for a,ins in lines:
 s=ins
 if s.startswith('movw dp'):
  dp=int(re.search(r'#0x([0-9a-f]+)',s).group(1),16); continue
 # split parallel
 parts=[p.strip() for p in s.split('||')]
 ops=[]
 for p in parts:
  if p.startswith('addf32'):
   m=re.match(r'addf32 (r\d+h), (r\d+h), (r\d+h)',p)
   dst,src1,src2=m.groups(); ops.append(('set',dst,f'({regs[src1]}+{regs[src2]})'))
  elif p.startswith('mpyf32'):
   # only avg scale or constant maybe
   m=re.match(r'mpyf32 (r\d+h), (r\d+h), (r\d+h)',p)
   if m:
    dst,s1,s2=m.groups(); ops.append(('set',dst,f'({regs[s1]}*{regs[s2]})'))
   else:
    m=re.match(r'mpyf32 (r\d+h), (#0x[0-9a-f]+), (r\d+h)',p)
    if m:
     dst,c,s=m.groups(); ops.append(('set',dst,f'({c}*{regs[s]})'))
    else: print('??mpy',hex(a),p)
  elif p.startswith('mov32'):
   m=re.match(r'mov32 (r\d+h), @0x([0-9a-f]+)(?:/\*[^*]*\*/)?',p)
   if m:
    dst,off=m.groups(); off=int(off,16); key=(page_name(dp),off)
    ops.append(('set',dst,str(key)))
   else:
    m=re.match(r'mov32 @0x([0-9a-f]+)(?:/\*[^*]*\*/)?, (r\d+h)',p)
    if m:
     off,dst=m.groups(); off=int(off,16); key=(page_name(dp),off)
     ops.append(('store',key,regs[dst]))
    else:
     # ignore other mov32 e.g sp
     pass
  elif p.startswith('lcr'):
   # function return unknown
   ops.append(('set','r0h','CALL('+p.split()[1]+')'))
  elif p.startswith('mov '):
   pass
  elif p.startswith('inc') or p.startswith('cmp') or p.startswith('sb') or p.startswith('nop') or p.startswith('movw') or p.startswith('movl') or p.startswith('zero') or p.startswith('moviz') or p.startswith('movxi'):
   pass
  else:
   print('??',hex(a),p)
 # execute ops sequentially? Parallel ops use old regs; our ops list computed exprs from old regs, but stores of parallel using regs old okay; multiple sets simultaneously fine if we read all first. stores should use old reg values? In C28x parallel store reads old dest before set. Our ops created store expr from old regs; then apply sets then stores? stores of parallel use old regs captured. good.
 stores=[]
 for op in ops:
  if op[0]=='set':
   # delay sets until all computed? already computed; apply after stores
   pass
 for op in ops:
  if op[0]=='store': mem[op[1]]=op[2]
 for op in ops:
  if op[0]=='set': regs[op[1]]=op[2]
# print final mem for pages of interest
for key in sorted(mem):
 if key[0] in ('p3b6','p3b7','p3b8'):
  print(f'{key[0]}@{key[1]:02x} = {mem[key]}')
