import json, os, time, urllib.request, urllib.error, urllib.parse
from pathlib import Path
BASE=os.environ.get('ARI_SOFAR_API_BASE', 'http://127.0.0.1:8799')
def req(path):
    t=time.perf_counter()
    try:
        with urllib.request.urlopen(BASE+path, timeout=10) as r:
            body=r.read(); status=r.status; ctype=r.headers.get('Content-Type')
    except urllib.error.HTTPError as e:
        body=e.read(); status=e.code; ctype=e.headers.get('Content-Type')
    ms=(time.perf_counter()-t)*1000
    return {'path':path,'status':status,'ms':round(ms,2),'bytes':len(body),'ctype':ctype,'preview':body[:160].decode('utf-8','replace')}
def get_json(path):
    with urllib.request.urlopen(BASE+path) as r: return json.load(r)
latest=get_json('/api/v1/devices/inverter_home/latest')
cycle_id=latest['cycle']['cycle_id']
mid=latest['measurements'][0]['measurement_id']
snaps=get_json('/api/v1/devices/inverter_home/auxiliary/snapshots')['snapshots']
sid=snaps[0]['snapshot_id'] if snaps else 'none'
now='2026-12-15T20:00:00Z'; end='2026-12-15T21:00:00Z'
paths=[
 '/', '/api/v1/version', '/api/v1/storage', '/api/v1/devices',
 '/api/v1/devices/inverter_home/latest',
 '/api/v1/devices/inverter_home/history?channel=ac_voltage_l1&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z&limit=10',
 '/api/v1/devices/inverter_home/history/series?channel=ac_voltage_l1&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z&limit=10',
 f'/api/v1/devices/inverter_home/samples/{mid}',
 f'/api/v1/devices/inverter_home/cycles/{cycle_id}',
 '/api/v1/devices/inverter_home/raw?block=all',
 '/api/v1/devices/inverter_home/catalogue',
 '/api/v1/devices/inverter_home/diagnostics',
 '/api/v1/devices/inverter_home/acquisition',
 '/api/v1/devices/inverter_home/extended-diagnostics',
 '/api/v1/devices/inverter_home/diagnostic-history?kind=diagnostics_energy&field=pv_energy_today&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z',
 '/api/v1/devices/inverter_home/derived',
 '/api/v1/devices/inverter_home/energy?channel=inverter_active_power_l1&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z',
 '/api/v1/devices/inverter_home/auxiliary/snapshots',
 f'/api/v1/devices/inverter_home/auxiliary/snapshots/{sid}',
 '/api/v1/auxiliary/comparison',
 '/api/v1/devices/inverter_home/operating-transitions?start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z',
 '/api/v1/devices/inverter_home/auxiliary/counter-increments?start_snapshot=synthetic-metadata-inverter_home&end_snapshot=synthetic-metadata-inverter_home',
 '/api/v1/meters',
 '/api/v1/meters/chint_home_synthetic/latest',
 '/api/v1/meters/chint_home_synthetic/history?channel=grid_voltage_ua&start=2026-12-13T05:00:00Z&end=2026-12-13T07:00:00Z&limit=10',
 '/api/v1/meters/chint_home_synthetic/sessions',
 f'/api/v1/meters/chint_home_synthetic/sessions/{get_json("/api/v1/meters/chint_home_synthetic/latest")["latest_session"]["session_id"]}',
 '/api/v1/meters/chint_home_synthetic/frames?limit=10',
 '/api/v1/meters/chint_home_synthetic/exchanges?limit=10',
 '/api/v1/meters/chint_home_synthetic/catalogue',
 '/api/v1/meters/comparison?meter_id=chint_home_synthetic&start=2026-12-13T05:00:00Z&end=2026-12-13T07:00:00Z',
 '/api/v1/export?device=inverter_home&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z&layer=decoded&format=csv',
 '/api/v1/export?device=inverter_home&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z&layer=raw&format=jsonl',
 # validation/error cases
 '/api/v1/devices/nope/latest',
 '/api/v1/devices/inverter_home/latest?x=1',
 '/api/v1/devices/inverter_home/history?channel=unknown&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z',
 '/api/v1/devices/inverter_home/history?channel=ac_voltage_l1&start=2026-12-15T20:00:00Z&end=2026-12-15T22:00:00Z',
 '/api/v1/devices/inverter_home/raw?block=internal',
 '/api/v1/devices/inverter_home/energy?channel=ac_voltage_l1&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z',
 '/api/v1/export?device=inverter_home&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z&layer=decoded&format=jsonl',
 '/api/v1/devices/inverter_home/diagnostic-history?kind=diagnostics_energy&field=bogus&start=2026-12-15T20:00:00Z&end=2026-12-15T21:00:00Z',
]
out=[req(p) for p in paths]
output = Path(os.environ.get('ARI_SOFAR_BENCH_OUT', '/tmp/opencode/v092-results')) / 'api_probe.json'
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text(json.dumps(out, indent=2))
for r in out:
    print(f"{r['status']} {r['ms']:7.2f}ms {r['bytes']:8d}B {r['path'][:120]}")
