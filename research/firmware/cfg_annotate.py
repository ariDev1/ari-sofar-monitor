#!/usr/bin/env python3
"""Annotate a C28x full listing with inferred DP pages from entry points.

Usage: cfg_annotate.py NAME ENTRY[,ENTRY...] [--work-root DIR]
Reads <work-root>/disassembly/<NAME>_full.txt and prints annotated lines.
Decoded listings are external research artifacts and are not committed.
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
ap.add_argument('entries')
ap.add_argument('--work-root', default=str(default_work_root()))
args = ap.parse_args()
ROOT = args.work_root
name = args.name
entries = [int(x, 16) for x in args.entries.split(',')]
lines = open(os.path.join(ROOT, 'disassembly', f'{name}_full.txt')).read().splitlines()
pat=re.compile(r'^(0x[0-9a-f]+)\s+([0-9a-f]{4})(?:\s+([0-9a-f]{4}))?\s{2,}(.*)$')
ins={}; order=[]
for l in lines:
 m=pat.match(l)
 if not m: continue
 a=int(m.group(1),16); words=m.group(2)+(m.group(3) or ''); t=m.group(4); sz=len(words)//4
 ins[a]={'addr':a,'size':sz,'asm':t,'raw':words}
 order.append(a)
order.sort()
allset=set(order)

def successors(a):
 x=ins[a]; t=x['asm']; nxt_ap=a+x['size']
 # returns list of targets and fallthrough flag
 tgt=[]; fall=False
 # call instructions: lcr direct, lc? don't treat as CFG call target
 m=re.match(r'^(lcr|lcall|call)\s+0x([0-9a-f]+)',t)
 if m:
  return [], nxt_ap  # fallthrough, call boundary
 # indirect call
 if re.match(r'^(lcr|lcall|call)\s+\*',t):
  return [], nxt_ap
 # branch types: sb, b, bf, etc with 0x target
 m=re.match(r'^([a-z0-9.]+)\s+(?:\*\+)?0x([0-9a-f]+)(?:,\s*(\S+))?',t)
 if m:
  mn=m.group(1); target=int(m.group(2),16); cond=m.group(3)
  if mn.startswith(('sb','b','bf','lb')) and not mn.startswith(('bit','buf')):
   # check if target is immediate data? only treat if in allset and mnemonic recognized
   if mn in ('sb','b','lb','bf','bf32') or mn.startswith('b'):
    uncond = cond in ('unc',None)
    if target in allset: tgt.append(target)
    if uncond:
     return tgt, None
    else:
     return tgt, nxt_ap
 # returns
 if t in ('lretr','lret','lrete','iret','xret','xretc') or re.match(r'^(lretr|iret|lret)\b',t):
  return [], None
 # unconditional branch through indirect? e.g. lb *xar? treat return/end
 if re.match(r'^(lb|b)\s+\*',t):
  return [], None
 return [], nxt_ap

# compute DP state per function entry (set of dp values or None unknown)
def analyze(entry):
 states=defaultdict(set); work=deque(); visited=set()
 states[entry].add(None); work.append(entry)
 while work:
  a=work.popleft()
  if a not in ins: continue
  st=states[a]
  if not st: continue
  # apply instruction DP transform
  t=ins[a]['asm']
  out=set()
  md=re.match(r'movw dp, #0x([0-9a-f]+)$',t)
  if md: out={int(md.group(1),16)}
  elif re.match(r'^(lcr|lcall|call)\b',t):
   out={None}  # callee may clobber DP
  elif re.match(r'^(movw|mov)\s+dp',t):
   out={None}
  else:
   out=set(st)
  tgts,fall=successors(a)
  for s in ([fall] if fall is not None else [])+tgts:
   if s in allset and s not in ins: continue
   if s not in allset: continue
   before=set(states[s])
   states[s] |= out
   if states[s]!=before: work.append(s)
 return states

allstates={}
for e in entries:
 st=analyze(e)
 for a,s in st.items(): allstates.setdefault(a,set()).update(s)
# annotate
for a in sorted(allstates):
 if a not in ins: continue
 t=ins[a]['asm']; st=allstates[a]
 def repl(m):
  off=int(m.group(1),16)
  if None in st or len(st)!=1:
   # include candidates
   vals='/'.join(('?' if p is None else hex(p)) for p in sorted(st, key=lambda x:(x is None,x)))
   return f'@0x{off:02x}/*p{vals}*/ '
  p=next(iter(st))
  return f'@0x{off:02x}/*p{p:x}*/ '
 tt=re.sub(r'@0x([0-9a-f]{2})\b',repl,t)
 print(f'{a:#07x} {ins[a]["raw"]:>9}  {tt}')
