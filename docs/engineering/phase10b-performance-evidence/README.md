# Phase 10B evidence index

All measurements are from isolated synthetic fixtures; no production service,
database, config, hardware or `/mnt` path was accessed for test execution.

- `memory/prev08_full_*.json` — previous deployed baseline `08c3f8a`, 240
  concurrent full-control requests, default allocator vs `MALLOC_ARENA_MAX=2`.
- `memory/baseline_full_*.json` — integrated Phase 10 baseline `07ebc4c`,
  same concurrent workload.
- `memory/optimized_full_*.json` — candidate `38a1bd7`, same full workload.
- `memory/optimized_summary_*.json` — candidate `38a1bd7`, compact summary
  workload (48,305 B max payload).
- `memory/serialization_*.json` — direct 30-iteration serialization traces
  with tracemalloc current/peak and top allocation sites.
- `endurance-38a1bd7-superseded.json` — preserved partial checkpoint summary
  for superseded candidate `38a1bd7` (stopped when `5ed237e` froze).
- `endurance-5ed237e-initial.json` — active 24 h endurance startup metadata
  and first checkpoint snapshot for frozen candidate `5ed237e`.

Active endurance evidence directory (outside Git, 24 h rolling checkpoints):
`/tmp/opencode/phase10-endurance-5ed237e/`.
