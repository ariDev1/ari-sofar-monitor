#!/usr/bin/env python3
"""Write DP-page annotated C28x full listing: disassembly/<NAME>_annot.txt.

Usage: dm_annot_all.py NAME [--work-root DIR]
Requires <work-root>/disassembly/<NAME>_full.txt. Decoded listings and
firmware binaries stay outside Git in the private work root.
"""
import argparse, os, re
from collections import defaultdict, deque
from pathlib import Path

def default_work_root():
    env = os.environ.get('RESEARCH_FIRMWARE_WORK_ROOT')
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / '.private-evidence' / 'firmware-analysis-20261222'

ap = argparse.ArgumentParser()
ap.add_argument('name')
ap.add_argument('--work-root', default=str(default_work_root()))
args = ap.parse_args()
ROOT = args.work_root
DIS = os.path.join(ROOT, 'disassembly')
name = args.name
# reuse cfg_annotate logic inline
lines=open(os.path.join(DIS,f'{name}_full.txt')).read().splitlines()
pat=re.compile(r'^(0x[0-9a-f]+)\s+([0-9a-f]{4})(?:\s+([0-9a-f]{4}))?\s{2,}(.*)$')
ins={}; order=[]
for l in lines:
 m=pat.match(l)
 if not m: continue
 a=int(m.group(1),16); words=m.group(2)+(m.group(3) or ''); t=m.group(4); sz=len(words)//4
 ins[a]={'addr':a,'size':sz,'asm':t,'raw':words}; order.append(a)
allset=set(order)
def successors(a):
 t=ins[a]['asm']; nxt=a+ins[a]['size']
 if re.match(r'^(lcr|lcall|call)\s+(0x|\*)',t): return [], nxt
 m=re.match(r'^([a-z0-9.]+)\s+(?:\*\+)?0x([0-9a-f]+)(?:,\s*(\S+))?',t)
 if m:
  mn=m.group(1); target=int(m.group(2),16); cond=m.group(3)
  if mn.startswith(('sb','b','bf','lb')) and not mn.startswith(('bit','buf')):
   if mn in ('sb','b','lb','bf','bf32') or mn.startswith('b'):
    uncond = cond in ('unc',None)
    tgt=[target] if target in allset else []
    if uncond: return tgt,None
    return tgt,nxt
 if t.startswith('lret') or t.startswith('iret') or re.match(r'^(lb|b)\s+\*',t): return [],None
 return [],nxt
# find function entries from lcr targets + reset addresses
entries=set([0x86000,0x86100])
for a,x in ins.items():
 m=re.search(r'\blcr\s+0x([0-9a-f]+)',x['asm'])
 if m: entries.add(int(m.group(1),16))
# also include gaps after unconditional return/branch? just use lcr + roots
states={}
for e in sorted(entries):
 if e not in ins: continue
 st=defaultdict(set); work=deque([e]); st[e].add(None)
 while work:
  a=work.popleft()
  if a not in ins: continue
  s=st[a]
  if not s: continue
  t=ins[a]['asm']; out=set()
  md=re.match(r'movw dp, #0x([0-9a-f]+)$',t)
  if md: out={int(md.group(1),16)}
  elif re.match(r'^(lcr|lcall|call)\b',t): out={None}
  elif re.match(r'^(movw|mov)\s+dp',t): out={None}
  else: out=set(s)
  tgts,fall=successors(a)
  for n in ([fall] if fall is not None else [])+tgts:
   if n not in allset: continue
   before=set(st[n]); st[n]|=out
   if st[n]!=before: work.append(n)
 for a,s in st.items(): states.setdefault(a,set()).update(s)
out=open(os.path.join(DIS,f'{name}_annot.txt'),'w')
for a in sorted(states):
 if a not in ins: continue
 t=ins[a]['asm']; st=states[a]
 def repl(m):
  off=int(m.group(1),16)
  if None in st or len(st)!=1:
   vals='/'.join(('?' if p is None else hex(p)) for p in sorted(st,key=lambda z:(z is None,z)))
   return f'@0x{off:02x}/*p{vals}*/ '
  return f'@0x{off:02x}/*p{next(iter(st)):x}*/ '
 tt=re.sub(r'@0x([0-9a-f]{2})\b',repl,t)
 out.write(f'{a:#07x} {ins[a]["raw"]:>9}  {tt}\n')
out.close()
print('entries',len(entries),'annotated',len(states))
