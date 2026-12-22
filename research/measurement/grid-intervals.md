# Offline comparison of grid measurements

Use `python3 research/measurement/compare_grid_intervals.py` from the repository root.
This tool consumes prepared CSV interval means. It never connects to a meter,
changes inverter settings, or imports another application.

Each file must contain columns `start,end` and the indicated power column.
Use ISO 8601 timestamps with UTC offsets and half-open intervals [start, end).
Normalize the times to the same clock before export. Preserve the originals,
document offset and uncertainty, verify the physical meter boundaries and
phase assignments, and keep each site and operating state separate.

| Argument | Power column | Positive direction |
|---|---|---|
| --sofar-raw-w | sofar_raw_w | SOFAR 0x0488 export |
| --meter-import-w | meter_import_w | Independent grid import |
| --chint-import-w (optional) | chint_import_w | Native meter import |
| --dc-charge-w (optional) | dc_charge_w | Independent battery charge |

For example, one valid SOFAR **synthetic** input is

```csv
start,end,sofar_raw_w
2026-12-22T14:50:00Z,2026-12-22T14:50:01Z,-150
```

Example invocation with private files prepared outside Git

```bash
python3 research/measurement/compare_grid_intervals.py \
  --start 2026-12-22T14:50:00Z --end 2026-12-22T14:51:00Z \
  --max-seconds 2 --sofar-raw-w .private-evidence/sofar.csv \
  --meter-import-w .private-evidence/meter.csv
```

Choose the maximum interval from acquisition timing. Use one source per file
and one run per measurement boundary. Empty power values and intervals above
the duration limit are excluded from all series. Invalid times, nonfinite
values, overlap within a file or no common coverage fail the comparison.
Use only intervals with known support. Do not construct intervals by holding
a screenshot or an isolated sample across an unknown gap.

For partial overlaps the tool assumes constant mean power within each interval.
It reports covered and excluded seconds, time-weighted signed means and net Wh.
It cannot recover directional energy inside a source interval. A missing CHINT
series leaves both components of the discrepancy null. The difference between
SOFAR and native CHINT can include timing, scaling and processing effects.
The difference between CHINT and the independent meter can include boundary,
branch and phase errors. No output certifies energy origin or closed balance.

Run `python3 research/measurement/test_compare_grid_intervals.py` for synthetic checks.
