#!/usr/bin/env python3
"""Read-only, bounded export of production monitoring rows to private evidence.

Uses a single SQLite read transaction (WAL snapshot) so exports are internally
consistent and do not block or interrupt the running monitoring writer. Raw rows,
raw register words and all timestamps are preserved verbatim in compressed JSONL.
No credentials/configuration files are copied. SHA-256 manifest is generated.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import io
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

TABLES_MAIN = ('cycles', 'measurements', 'blocks')
TABLES_AUX = ('auxiliary_snapshots', 'auxiliary_blocks', 'auxiliary_values')


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def write_rows_gz(path: Path, cur: sqlite3.Cursor, query: str, params: tuple) -> int:
    n = 0
    with path.open('wb') as raw:
        with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as gz:
            with io.TextIOWrapper(gz, encoding='utf-8') as f:
                for row in cur.execute(query, params):
                    f.write(json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + '\n')
                    n += 1
    return n


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--db', required=True)
    ap.add_argument('--device', required=True)
    ap.add_argument('--start', required=True, help='UTC ISO start (inclusive)')
    ap.add_argument('--end', required=True, help='UTC ISO end (inclusive)')
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--system-log-db', default=None)
    ap.add_argument('--aux-start-hours-before', type=float, default=6.0,
                    help='include auxiliary snapshots from this many hours before start')
    a = ap.parse_args()

    start = datetime.fromisoformat(a.start.replace('Z', '+00:00')).astimezone(timezone.utc)
    end = datetime.fromisoformat(a.end.replace('Z', '+00:00')).astimezone(timezone.utc)
    start_s, end_s = iso(start), iso(end)
    aux_start_s = iso(start - timedelta(hours=a.aux_start_hours_before))
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)

    con = sqlite3.connect(f'file:{a.db}?mode=ro', uri=True, timeout=30.0)
    con.row_factory = sqlite3.Row
    con.execute('BEGIN')
    cur = con.cursor()

    manifest = {
        'contract': 'private_production_window_evidence_v1',
        'created_at': datetime.now(timezone.utc).isoformat(),
        'device_id': a.device,
        'time_window_utc': {'start': start_s, 'end': end_s},
        'auxiliary_window_utc': {'start': aux_start_s, 'end': end_s},
        'source_database': Path(a.db).name,
        'note': ('Read-only WAL snapshot export; raw rows/timestamps/raw_words preserved. '
                 'No credentials or production config copied; no device/service action taken.'),
        'files': {},
        'row_counts': {},
    }

    # Main telemetry tables: rows joined to device cycles in window.
    n = write_rows_gz(out / 'cycles.jsonl.gz', cur,
                      'SELECT * FROM cycles WHERE device_id=? AND started_at>=? AND started_at<=? ORDER BY started_at, cycle_id',
                      (a.device, start_s, end_s))
    manifest['row_counts']['cycles'] = n
    # Cycle IDs are gathered from a fresh query in same transaction.
    cycle_ids = [r[0] for r in cur.execute(
        'SELECT cycle_id FROM cycles WHERE device_id=? AND started_at>=? AND started_at<=?',
        (a.device, start_s, end_s))]
    if cycle_ids:
        qmarks = ','.join('?' for _ in cycle_ids)
        n = write_rows_gz(out / 'measurements.jsonl.gz', cur,
                          f'SELECT * FROM measurements WHERE device_id=? AND cycle_id IN ({qmarks}) ORDER BY measurement_id',
                          (a.device, *cycle_ids))
        manifest['row_counts']['measurements'] = n
        n = write_rows_gz(out / 'blocks.jsonl.gz', cur,
                          f'SELECT * FROM blocks WHERE device_id=? AND cycle_id IN ({qmarks}) ORDER BY block_id',
                          (a.device, *cycle_ids))
        manifest['row_counts']['blocks'] = n
    else:
        for name in ('measurements', 'blocks'):
            n = write_rows_gz(out / f'{name}.jsonl.gz', cur, 'SELECT * FROM {} WHERE 1=0'.format(name), ())
            manifest['row_counts'][name] = n

    # Auxiliary snapshots (including diagnostics/BMS/metadata) and children.
    snap_ids = [r[0] for r in cur.execute(
        'SELECT snapshot_id FROM auxiliary_snapshots WHERE device_id=? AND completed_at>=? AND completed_at<=? ORDER BY completed_at',
        (a.device, aux_start_s, end_s))]
    # Also include open/latest snapshot whose started_at is in range but completed_at missing.
    snap_ids += [r[0] for r in cur.execute(
        'SELECT snapshot_id FROM auxiliary_snapshots WHERE device_id=? AND started_at>=? AND started_at<=? AND (completed_at IS NULL OR completed_at>?)',
        (a.device, aux_start_s, end_s, end_s))]
    snap_ids = sorted(set(snap_ids))
    n = write_rows_gz(out / 'auxiliary_snapshots.jsonl.gz', cur,
                      f'SELECT * FROM auxiliary_snapshots WHERE snapshot_id IN ({",".join("?" for _ in snap_ids)}) ORDER BY started_at' if snap_ids else 'SELECT * FROM auxiliary_snapshots WHERE 1=0',
                      tuple(snap_ids))
    manifest['row_counts']['auxiliary_snapshots'] = n
    if snap_ids:
        qmarks = ','.join('?' for _ in snap_ids)
        n = write_rows_gz(out / 'auxiliary_blocks.jsonl.gz', cur,
                          f'SELECT * FROM auxiliary_blocks WHERE snapshot_id IN ({qmarks}) ORDER BY block_id',
                          tuple(snap_ids))
        manifest['row_counts']['auxiliary_blocks'] = n
        n = write_rows_gz(out / 'auxiliary_values.jsonl.gz', cur,
                          f'SELECT av.* FROM auxiliary_values av JOIN auxiliary_blocks ab ON ab.block_id=av.block_id WHERE ab.snapshot_id IN ({qmarks}) ORDER BY av.value_id',
                          tuple(snap_ids))
        manifest['row_counts']['auxiliary_values'] = n
    else:
        for name in ('auxiliary_blocks', 'auxiliary_values'):
            n = write_rows_gz(out / f'{name}.jsonl.gz', cur, f'SELECT * FROM {name} WHERE 1=0', ())
            manifest['row_counts'][name] = n

    # Provenance audit rows for exported measurements (usually empty).
    if manifest['row_counts'].get('measurements', 0):
        n = write_rows_gz(out / 'provenance_audit.jsonl.gz', cur,
                          'SELECT * FROM provenance_audit WHERE measurement_id IN (SELECT measurement_id FROM measurements WHERE device_id=? AND cycle_id IN ({}))'.format(','.join('?' for _ in cycle_ids)),
                          (a.device, *cycle_ids)) if cycle_ids else 0
    else:
        n = 0
    manifest['row_counts']['provenance_audit'] = n if isinstance(n, int) else 0

    # Schema snapshot from source DB.
    schemas = []
    for (t,) in cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        schemas.append({'table': t,
                        'columns': [dict(r) for r in cur.execute(f'PRAGMA table_info({t})')]})
    (out / 'schema_manifest.json').write_text(json.dumps(schemas, indent=2, sort_keys=True) + '\n')
    con.rollback()
    con.close()

    # Optional system log events in the requested window (read-only).
    if a.system_log_db and Path(a.system_log_db).exists():
        con2 = sqlite3.connect(f'file:{a.system_log_db}?mode=ro', uri=True, timeout=30.0)
        con2.row_factory = sqlite3.Row
        cur2 = con2.execute('BEGIN').connection.cursor()
        n = write_rows_gz(out / 'system_log_events.jsonl.gz', cur2,
                          'SELECT * FROM system_log_events WHERE timestamp_utc>=? AND timestamp_utc<=? ORDER BY timestamp_utc, seq',
                          (start_s, end_s))
        manifest['row_counts']['system_log_events'] = n
        con2.rollback()
        con2.close()

    # Hashes and manifest. SHA256SUMS covers all exported data/schema files; manifest hash also listed.
    files = sorted(p for p in out.iterdir() if p.is_file() and p.name not in ('SHA256SUMS', 'manifest.json'))
    lines = []
    for p in files:
        h = sha256_file(p)
        manifest['files'][p.name] = {'bytes': p.stat().st_size, 'sha256': h}
        lines.append(f'{h}  {p.name}')
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    mh = sha256_file(out / 'manifest.json')
    lines.append(f'{mh}  manifest.json')
    (out / 'SHA256SUMS').write_text('\n'.join(lines) + '\n')
    print(json.dumps({'out_dir': str(out), 'row_counts': manifest['row_counts'], 'files': len(files) + 1}, indent=2))


if __name__ == '__main__':
    main()
