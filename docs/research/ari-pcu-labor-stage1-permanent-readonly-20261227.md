# Labor PCU Stage 1 read-only verification and permanent selected-identity integration (2026-12-27)

Status: **Labor Stage 1 read-only verification completed; permanent
selected-module read-only integration implemented and deployed to Toshi.**
No selector writes, dual-PCU switching, commissioning, inverter setting
changes, EMS installation, ARI controller changes or frontend changes were
performed. Raw evidence remains owner-only under
`.private-evidence/labor-pcu-stage1-20261227T090504Z/` and is not committed.

## 1. Stage 1 gateway change and bounded verification

Labor gateway (`inverter_lab`, `V112351`, `01.08`, channel `inverter_1`,
slave 1) allowlist was expanded from **69 to 74** intervals with exactly:

- `0x6004/1` population
- `0x6010/11` selected identity/serial
- `0x6020/3` state/temperatures
- `0x602C/4` electrical
- `0x6044/1` selector readback

Remote config backup:
`/home/rene/.config/ari-sofar-gateway/backups/gateway.toml.20261227T090504Z.before-labor-pcu-allowlist`
(SHA-256 `91ce7eba…`, mode `0600`). Post-change SHA-256 `90cf3a12…`;
`--check` passed before/after atomic replacement; command rules/server
unchanged. One controlled gateway restart at
`2026-12-27T09:05:27.895Z`; final gateway statistics were 883/883 successful
requests, 0 failed, 0 busy/recovery rejections and 0 command-write requests.

Three selector-bracketed captures were executed through the existing Toshi
local-acquisition owner `POST /v1/read` path. Each successful sequence was
`0x6044/1 -> 0x6004/1 -> 0x6010/11 -> 0x6020/3 -> 0x602C/4 -> 0x6044/1`.
Selector remained `[1]` before/after every capture; population remained `[2]`;
identity raw words were identical in all captures:

`[1, 21329, 12848, 12340, 12338, 19253, 17202, 13107, 12345, 12595, 13624]`
-> module `1`, ASCII high-byte-first candidate
`SQ200402K5C233091358`.

| Capture | Electrical UTC | State | Internal/radiator °C | HV V | LV V | LV A | LV W |
|---:|---|---|---|---:|---:|---:|---:|
| 1 | 2026-12-27T09:05:44.499942+00:00 | 2 Normal | 34 / 29 | 400.2 | 52.7 | 1.0 | 50 |
| 2 | 2026-12-27T09:06:01.641781+00:00 | 2 Normal | 34 / 29 | 406.1 | 52.6 | 0.3 | 10 |
| 3 | 2026-12-27T09:06:20.541068+00:00 | 2 Normal | 34 / 30 | 402.0 | 52.7 | 0.9 | 40 |

Adjacent battery voltage was 405.3–407.1 V, BMS total voltage 52.6 V matched
PCU LV voltage, DC bus was ~681 V (distinct from PCU HV), AC frequency was
49.99 Hz, and PV power was 0 W. PCU LV power did not reconcile with inverter
battery charging power (50/10/40 W vs 90/60/30 W), so it remains
**selected-module low-side telemetry**, not aggregate battery power. BMS
current/temperature scales remain firmware-dependent/unresolved and raw words
are preserved.

## 2. Permanent read-only selected identity path

Existing ARI PCU infrastructure is reused without adding frontend changes:

- `config.local-acquisition`: opt-in `pcu_selected_identity_enabled` (requires
  `pcu_enabled=true`) and `pcu_identity_interval_s` (default 300 s); state file
  `pcu-selected-identity.json`.
- `pcu_persistence`: canonical `ari_sofar_pcu_selected_identity_v1` record and
  `PcuSelectedIdentityStore` (owner-only atomic write/load, checksum and device
  binding validation). The record preserves selector before/after raw words and
  timestamps, population raw words/timestamps, identity raw words/timestamps,
  decoded serial/module ID, gateway session and sequence; requires sequential
  timestamps and `no_selector_write=true`, `population >= selector`, identity
  module ID == selector and printable non-empty serial.
- Owner `_run_pcu_group`: when selected identity mode is enabled, population
  `0x6004/1` and identity `0x6010/11` are read **inside** the selector bracket
  on startup, after communication loss/gateway-session change, and on the
  identity interval. Verified identity is persisted and used by the existing
  `_pcu_known_identities`/`_pcu_selector_identity` attribution checks. Selected
  measurements are withheld with raw evidence preserved if selector bracketing,
  population, serial identity, freshness, or existing-record consistency fails.
  No selector write path exists.
- Startup/reconnect/gateway session change removes cached PCU freshness and
  forces fresh read-only reverification before publishing. Existing ARI
  investigation/dual/commissioning paths remain unchanged when the new mode is
  not enabled.
- Module-scoped energy integration (`integrated_pcu_<module>_lv_*_wh`) and
  existing Viewer PCU projection are reused; no frontend changes were made.
  Labor Toshi configuration enables `pcu_enabled=true`,
  `pcu_interval_s=30.0`, `pcu_selected_identity_enabled=true`; `pcu_dual` and
  commissioning remain disabled.

## 3. Focused validation

`tests/test_pcu_selected_identity.py` covers Stage1 raw identity
decode/persistence, selector-bracketed acquisition order, withheld invalid
population/identity mismatch, startup/expiry/connection-loss/gateway-session
reverification, persisted-record tamper rejection, module-scoped energy and
existing Viewer projection. Existing `test_pcu_telemetry.py`,
`test_shared_acquisition.py` and `test_phase8_2b_measurement.py` remain green.
