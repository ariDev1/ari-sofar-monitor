"""Isolated acquisition write/concurrency/failure benchmarks (no physical devices)."""
import json, os, sqlite3, sys, threading, time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
from ari_sofar.acquisition import acquire_cycle, run_worker
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.queries import EvidenceQueries

OUT = Path(os.environ.get('ARI_SOFAR_BENCH_OUT', '/tmp/opencode/v092-bench-work/bench'))
OUT.mkdir(parents=True, exist_ok=True)
cat = load_catalogue(ROOT / 'registers/sofar_hyd_g3.toml')
base = get_device(load_settings(ROOT / 'config.example.toml'), 'inverter_lab')
dev_a = replace(base, id='dev_a', name='DEV A', address='127.0.0.1', port=1, poll_interval=0.05)
dev_b = replace(base, id='dev_b', name='DEV B', address='127.0.0.2', port=2, poll_interval=0.05)

class Good:
    def __init__(self, delay=0.0): self.delay = delay; self.calls = 0
    def read_holding_registers(self, address, count):
        self.calls += 1
        if self.delay: time.sleep(self.delay)
        words = [0] * count
        if address == 0x0480:
            words[:4] = [0xFFFF] * 4
            words[5] = 1000; words[15] = 1000
        return words
    def disconnect(self): pass

class Short:
    def read_holding_registers(self, address, count):
        return [1, 2]
    def disconnect(self): pass

class Fail:
    def __init__(self): self.calls = 0
    def read_holding_registers(self, address, count):
        self.calls += 1
        raise ConnectionRefusedError('synthetic network interruption')
    def disconnect(self): pass

def rss_kb():
    for line in open('/proc/self/status'):
        if line.startswith('VmRSS:'): return int(line.split()[1])
    return None

def db_sizes(path):
    return {s: (Path(str(path)+s).stat().st_size if Path(str(path)+s).exists() else 0)
            for s in ('', '-wal', '-shm')}

results = {}
# 1. Store initialization
p0 = OUT / 'perf-write.sqlite'
for s in ('', '-wal', '-shm'):
    q = Path(str(p0)+s)
    if q.exists(): q.unlink()
t0 = time.perf_counter(); st = Store(p0); init_ms = (time.perf_counter()-t0)*1000
# Count SQL statements/COMMITs in one cycle via trace callback
statements = []
def trace(sql):
    statements.append(sql.strip().split()[0].upper() if sql.strip() else '')
st.db.set_trace_callback(trace)
transport = Good()
acquire_cycle(dev_a, transport, cat, st)
st.db.set_trace_callback(None)
results['write_cycle_sql_trace'] = {
    'statement_count': len(statements),
    'commits': statements.count('COMMIT'),
    'inserts': statements.count('INSERT'),
    'updates': statements.count('UPDATE'),
    'begins': statements.count('BEGIN'),
    'statements_head': statements[:15],
}
rss0 = rss_kb()
t0 = time.perf_counter()
n = 500
latencies = []
for i in range(n):
    c0 = time.perf_counter()
    acquire_cycle(dev_a, Good(), cat, st)
    latencies.append((time.perf_counter()-c0)*1000)
elapsed = (time.perf_counter()-t0)
rss1 = rss_kb()
sizes = db_sizes(p0)
counts = {t: st.db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
          for t in ('cycles','blocks','measurements')}
st.close()
latencies.sort()
results['write_benchmark'] = {
    'cycles': n, 'elapsed_s': round(elapsed,3),
    'cycles_per_s': round(n/elapsed,1),
    'cycle_median_ms': round(latencies[n//2],2),
    'cycle_p95_ms': round(latencies[int(n*0.95)],2),
    'cycle_max_ms': round(latencies[-1],2),
    'store_init_ms': round(init_ms,2),
    'rss_kb_before': rss0, 'rss_kb_after': rss1,
    'db_bytes': sizes[''], 'wal_bytes': sizes['-wal'], 'shm_bytes': sizes['-shm'],
    'rows': counts,
    'trace': results['write_cycle_sql_trace'],
}
del results['write_cycle_sql_trace']

# 2. Concurrency: writer + 4 readers on isolated DB
p1 = OUT / 'perf-concurrent.sqlite'
for s in ('', '-wal', '-shm'):
    q = Path(str(p1)+s)
    if q.exists(): q.unlink()
seed = Store(p1)
for i in range(100):
    acquire_cycle(dev_a, Good(), cat, seed)
seed.close()
stop = threading.Event()
read_stats = {}
errors = []
def writer():
    st = Store(p1)
    try:
        i = 0
        while not stop.is_set() and i < 300:
            acquire_cycle(dev_a, Good(), cat, st); i += 1
    except Exception as e:
        errors.append(f'writer: {type(e).__name__}: {e}')
    finally:
        st.close(); stop.set()
def reader(name):
    q = EvidenceQueries(p1)
    vals = []
    try:
        while not stop.is_set():
            t0 = time.perf_counter()
            q.latest('dev_a')
            q.series('dev_a', 'inverter_active_power_l1',
                     '2000-01-01T00:00:00+00:00', '2100-01-01T00:00:00+00:00', 1200)
            vals.append((time.perf_counter()-t0)*1000)
    except Exception as e:
        errors.append(f'{name}: {type(e).__name__}: {e}')
    finally:
        read_stats[name] = vals
threads = [threading.Thread(target=writer)] + [
    threading.Thread(target=reader, args=(f'r{i}',), daemon=True) for i in range(4)]
t0 = time.perf_counter()
for t in threads: t.start()
for t in threads: t.join(timeout=60)
elapsed = time.perf_counter()-t0
allv = sorted(v for vals in read_stats.values() for v in vals)
results['concurrency'] = {
    'duration_s': round(elapsed,3), 'errors': errors,
    'reader_rounds': {k: len(v) for k,v in read_stats.items()},
    'reader_latency_ms_median': round(allv[len(allv)//2],2) if allv else None,
    'reader_latency_ms_p95': round(allv[int(len(allv)*0.95)],2) if allv else None,
    'reader_latency_ms_max': round(allv[-1],2) if allv else None,
}

# 3. Failure isolation: healthy device and failing device in parallel bounded workers
p2 = OUT / 'perf-isolation.sqlite'
for s in ('', '-wal', '-shm'):
    q = Path(str(p2)+s)
    if q.exists(): q.unlink()
store = Store(p2)
reports = {'dev_a': [], 'dev_b': []}
calls = {'dev_a': Good(), 'dev_b': Fail()}
def worker(dev, factory):
    s = Store(p2)
    try:
        run_worker(dev, factory, cat, s, cycles=3, stop_event=threading.Event(),
                   report=lambda cycle, blocks, overrun, **kw:
                       reports[dev.id].append((cycle is not None,
                           [b.outcome for b in blocks], kw)))
    except Exception as e:
        reports[dev.id].append(('worker_exception', type(e).__name__, str(e)))
    finally:
        s.close()
t0 = time.perf_counter()
ta = threading.Thread(target=worker, args=(dev_a, lambda d: Good()))
tb = threading.Thread(target=worker, args=(dev_b, lambda d: Fail()))
ta.start(); tb.start(); ta.join(); tb.join()
elapsed = time.perf_counter()-t0
rows = {}
with sqlite3.connect(p2) as db:
    for r in db.execute('SELECT device_id, communication_outcome, COUNT(*) FROM cycles GROUP BY device_id, communication_outcome'):
        rows[f'{r[0]}:{r[1]}'] = r[2]
    for r in db.execute('SELECT device_id, COUNT(*) FROM blocks WHERE outcome != "success" GROUP BY device_id'):
        rows[f'{r[0]}:failed_blocks'] = r[1]
    measurements_b = db.execute('SELECT COUNT(*) FROM measurements WHERE device_id="dev_b"').fetchone()[0]
store.close()
results['failure_isolation'] = {
    'elapsed_s': round(elapsed,3), 'cycle_outcomes': rows,
    'dev_b_measurements_stored': measurements_b,
    'dev_a_reports': reports['dev_a'], 'dev_b_reports': reports['dev_b'],
    'dev_a_calls': calls['dev_a'].calls,
}

# 4. Malformed response and bounded reconnect backoff timing
p3 = OUT / 'perf-malformed.sqlite'
store = Store(p3)
cid, blocks, overrun = acquire_cycle(dev_a, Short(), cat, store)
stored = store.db.execute('SELECT outcome, error, raw_words_json, decode_outcome FROM blocks').fetchall()
meas = store.db.execute('SELECT COUNT(*) FROM measurements').fetchone()[0]
store.close()
results['malformed_response'] = {
    'cycle_id_present': bool(cid), 'blocks': [
        {'name': b.name, 'outcome': b.outcome, 'error': b.error,
         'raw': list(b.raw) if b.raw else None, 'decode': b.decoding_outcome}
        for b in blocks],
    'stored_blocks': stored, 'measurements_inserted': meas,
}

# 5. Graceful worker stop loop (bounded latency)
p4 = OUT / 'perf-stop.sqlite'
store = Store(p4)
stop_event = threading.Event()
report_times = []
def rep(cycle, blocks, overrun, **kw):
    report_times.append(time.monotonic())
th = threading.Thread(target=lambda: run_worker(
    dev_a, lambda d: Good(), cat, store, cycles=None, stop_event=stop_event, report=rep))
th.start()
time.sleep(1.2)
t0 = time.monotonic(); stop_event.set(); th.join(timeout=5)
results['graceful_stop'] = {
    'stop_latency_s': round(time.monotonic()-t0,3), 'thread_alive': th.is_alive(),
    'cycles_completed_in_1_2s': len(report_times),
}
store.close()
f = OUT / 'stability_bench.json'
f.write_text(json.dumps(results, indent=2, default=str))
print(json.dumps(results, indent=2, default=str))
