# CHINT DTSU666 measurement-source integration (v0.6.0)

v0.6.0 adds an independent CHINT meter evidence path without changing inverter
acquisition, device identities, schema v8 or existing eligibility policy. The
path is passive by construction and is exercised offline with synthetic fixtures
until a physical receive-only capture is authorized and available.

## Separation from the inverter path

| Layer | Inverter path | CHINT path |
|---|---|---|
| Transport | SOLARMAN V5 / FC03 to the inverter slave | Passive observation of existing RTU traffic; no requests |
| Catalogue | `sofar_hyd_g3*` | `registers/chint_dtsu666_research.toml` (`0.1.0-candidate2`, research-only) |
| Storage | operational schema v8 `ari-sofar.sqlite` | separate meter schema v1 SQLite file |
| Identity | `[[devices]]` + logger serial | explicit `[[meter]]` registry with `installation_id` |
| Source labels | device/cycle provenance | meter/session provenance; synthetic vs passive capture |
| Eligibility | existing policy | `not_calculation_eligible`, `unvalidated` |

No CHINT value is substituted for an inverter PCC value. Both sources remain
visible and comparable only through an explicit offline comparison.

## Components

| Module | Responsibility |
|---|---|
| `ari_sofar.chint.catalogue` | Load and validate the research catalogue; fixed engineering scale and primary-factor class per definition. |
| `ari_sofar.chint.rtu` | CRC-16, frame parsing, inter-frame reconstruction, request/response association, exceptions, duplicates, partial/corrupt frames, diagnostics, `PassiveRtuReceiver` and `ReceiveOnlyTap`. |
| `ari_sofar.chint.decoder` | IEEE-754 high-word-first F32, U16/I16, scale exactly once, non-finite handling, CT/PT authority, signed P/Q, PF convention, RMS S = Urms × Irms from near-time U/I, PF = P/S, unsigned N, and a separately labelled sqrt(P²+Q²) diagnostic. |
| `ari_sofar.chint.store` | Independent append-only SQLite schema v1: sources, sessions, frames, exchanges, observations. |
| `ari_sofar.chint.ingest` | Persist frames and exchanges first, then decode contained definitions; session-level ratio context; source labels and diagnostics. |
| `ari_sofar.chint.read` | Bounded read-only latest/history/session/frame/exchange queries. |
| `ari_sofar.chint.comparison` | Time-aligned offline comparison, missing/stale coverage, polarity and phase mapping, integration and counter deltas. |
| `ari_sofar.chint.registry` | Local passive meter identity registry (`meters.toml`), separate from device configuration. |
| `ari_sofar.chint.demo` | Deterministic synthetic inverter/meter databases for offline demonstration. |
| `ari_sofar.chint.capture` | Bounded receive-only raw byte capture to timestamped replay JSONL (O_RDONLY source, no transmit method, raw sidecar). |
| `ari_sofar.three_source` | Offline synchronized Emonio/CHINT/SOFAR PCC comparison with explicit clock offsets, phase-mapping uncertainty, CT/PT provenance, statistics and SVG plots. |

## Passive receive-only guarantees

* `PassiveRtuReceiver` has no `write`, `send` or transport-opening method.
* `ReceiveOnlyTap` wraps a source with `read()` only and raises `PermissionError`
  on `write()`.
* The web service never starts meter acquisition, never opens a serial interface
  and exposes GET-only evidence routes.
* The browser only queries persisted SQLite. It cannot trigger a meter read.
* Capture replay accepts pre-recorded bytes and timestamps; it cannot transmit.
* Tests assert the absence of transmit methods and the refusal of `write()`.

## Framing and association

RTU frames are reconstructed from timestamped byte chunks using a silent-gap
boundary and known FC03 lengths. The observer records:

* original bytes and direction;
* observation timestamp (not a claimed device sample instant);
* CRC validity and parse status: `complete`, `crc_error`, `malformed`, `partial`;
* slave, function code, address, count, byte count and exception code;
* request/response pairing, payload-length matching, latency, duplicates,
  timeouts and unmatched responses.

A CRC error withholds decoded words but preserves the original frame. A partial
frame at a capture boundary is retained as partial evidence. An exception is an
observed meter/bus response, not a fabricated measurement.

## Decoder and scaling authority

1. Catalogue fixed scale is applied once to produce a **secondary-side** value.
2. Dynamic CT/PT correction is a separate **candidate**:
   * voltage: `read × UrAt` (UrAt already includes its ×0.1 encoding);
   * current: `read × IrAt`;
   * active/reactive power and energy: `read × IrAt × UrAt`;
   * PF and frequency: unscaled.
3. A primary candidate is calculated only when both ratio registers were
   observed in the same passive session and are finite/positive. Otherwise the
   status is `ratios_not_observed` or `ratios_invalid`; no 1:1 assumption is made.
4. Primary candidates are labelled
   `candidate_from_observed_ratios_unvalidated`; they are never qualified.
5. Non-finite IEEE-754 values are stored with their raw words and
   `decode_status=non_finite`, not converted to zero.
6. Signed P/Q and the documented PF convention (inductive positive, capacitive
   negative) are preserved. Active/reactive power signs are not mapped to
   import/export. Energy positive/negative labels are not mapped to
   charge/discharge or import/export.

### Calculated quantities

The CHINT calculated layer follows the established measurement authority:

* **S = Urms × Irms.** CHINT phase voltage and current may be separate Modbus
  reads. S is calculated only from a near-time co-located phase pair; the exact
  timestamps and offset are returned and the result is labelled
  `calculated_near_time_not_simultaneous`, never simultaneous.
* **PF = P/S**, undefined when `S = 0`. `P = 0` with `S > 0` gives PF `0`, not a
  missing value. `|PF| > 1` is preserved and flagged as inconsistent.
* **N = sqrt(S² − P²), unsigned, in VA.** If `|P| > S` the triangle is
  inconsistent and N is withheld (`p_exceeds_s`), not clamped.
* **Signed Q remains separately reported.** It is never used as a substitute
  for S and does not alter S/PF/N.
* **sqrt(P² + Q²) is retained only as a separate diagnostic quantity.** It is
  labelled `separate_p_q_vector_magnitude_not_rms_apparent_power`, is not called
  apparent power and is never used as the PF denominator.

All calculated values remain backend calculations and `not_calculation_eligible`.

## Storage schema v1 (separate file)

The operational schema v8 database is not migrated. The meter database contains:

* `meter_schema_info(version)`
* `meter_sources` — meter identity, installation association, catalogue, model,
  measurement point and transport; serial presence is recorded but not exposed.
* `capture_sessions` — mode, source label, timestamps, interface, isolation,
  transmit capability `absent`, serial parameters, catalogue/decoder identity,
  diagnostics.
* `frames` — original bytes, direction, timestamp, CRC/parse status and fields.
* `exchanges` — request/response frame references, outcome, exception, latency,
  duplicate flag and error.
* `observations` — register identity, raw words, secondary value, fixed scale,
  primary candidate/factor/status, ratio values/status, catalogue/decoder
  identity, semantic/sign status, eligibility, validation status and decode status.

Raw frames and exchanges are committed before any observation is decoded. A
decoder or storage failure does not erase or relabel the raw traffic.

## Configuration and identity

The inverter `config.toml` continues to define only inverters. CHINT identities
are local private configuration:

```toml
[[meter]]
meter_id = "chint_home"
name = "CHINT DTSU666 · home"
installation_id = "inverter_home"
model = "CHINT DTSU666"
catalogue = "chint_dtsu666_research"
transport = "passive_rtu"
measurement_point = "pcc_meter"
slave_address = 1          # only after observation
baud = 9600                # only after observation
parity = "unknown"
data_bits = 8
stop_bits = 1
interface = "isolated receive-only tap"
notes = "local private identity"
```

Point `ARI_SOFAR_METERS` or the optional `meter_registry` setting at this file;
point `ARI_SOFAR_METER_DB` or `meter_database` at the separate meter SQLite file.
The repository does not ship a real registry or operational meter database.

## API and interface

GET-only endpoints are documented in [web-api](web-api.md). The existing Device
details drawer is unchanged. A new CHINT meter drawer shows:

* identity, installation association, catalogue and passive guarantees;
* source label and a prominent **synthetic evidence** banner when applicable;
* latest secondary values, primary candidates, raw words, timestamps,
  semantic/sign status and eligibility;
* reported PF separately from backend-calculated RMS S/PF/N;
* communication diagnostics, CRC/partial/exception/timeout/duplicate counts and
  definition coverage;
* exact historical channel points in a discrete-sample chart;
* original frames and request/response associations;
* an explicit offline comparison with inverter-reported values, including
  alignment offsets, missing coverage, sign disagreements and unqualified
  energy integration.

No UI redesign or replacement of the accepted inverter workspace was made.

### Primary-side authority in comparisons

The comparison endpoint uses only stored **secondary-side** CHINT values. It does
not use `value_primary` even when a labelled primary candidate exists, and it
never promotes a candidate because a ratio was observed. A missing ratio leaves
primary values null with `ratios_not_observed`; an invalid ratio leaves them null
with `ratios_invalid`. Consequently, an unresolved CT/PT installation cannot
produce a qualified primary measurement or a primary-side difference against
inverter PCC data. The comparison reports the secondary values, their source
timestamps and time offsets, and states that the sources are not simultaneous.

## Offline fixtures and demonstration

Committed synthetic fixtures:

* `fixtures/chint_dtsu666/meters.toml`
* `fixtures/chint_dtsu666/capture_home_synthetic.jsonl`
* `fixtures/chint_dtsu666/capture_lab_synthetic.jsonl`
* `scripts/chint_fixture_builder.py` (reproducible frame generator)

They include valid polls, a CRC-corrupted response, a partial response, a
timeout, an exception, a duplicate retransmission, signed P/Q, PF, frequency,
energy counters, ratio registers and a non-finite energy value. All are labelled
`synthetic_fixture` and must never be presented as installed-meter evidence.

Build and optionally serve a fully offline demonstration:

```bash
python scripts/chint_offline_demo.py --output /tmp/opencode/chint-demo
python scripts/chint_offline_demo.py --output /tmp/opencode/chint-demo --serve --port 8790
```

The demo service starts with acquisition workers disabled.

## Measurement classification

| Desired quantity | Documented | In captured traffic | Decodable | Physically validated | Calculation-eligible |
|---|---|---|---|---|---|
| Line/phase voltage | Yes | Yes (synthetic) | Yes | No | No |
| Phase current | Yes | Yes (synthetic) | Yes | No | No |
| Phase/total active power | Yes | Yes (synthetic) | Yes, signed | No | No |
| Phase/total reactive power | Yes | Yes (synthetic) | Yes, signed | No | No |
| Power factor | Yes | Yes (synthetic) | Yes, reported + calculated | No | No |
| Frequency | Yes | Yes (synthetic) | Yes | No | No |
| Active/reactive energy counters | Yes | Partial (synthetic) | Yes | No | No |
| Wiring mode / CT/PT ratios | Yes | Yes (synthetic) | Yes | No | Configuration only |
| Apparent power S | No register found | No | Calculated only as Urms × Irms from near-time U/I; sqrt(P²+Q²) retained separately and not labelled S | No | No |

## Limitations

* All shipped CHINT evidence is synthetic; no physical CHINT traffic exists.
* Word order remains a documented transport assumption until a physical capture
  confirms it.
* Installed CT/PT ratios and firmware ratio-correction behaviour are unresolved.
* Phase mapping A/B/C to L1/L2/L3 is a declaration; a physical capture must
  confirm polarity and phase rotation.
* Inverter PCC registers are not proven to be raw meter passthrough values.
* Comparison pairs nearest samples; it never claims simultaneity.
* No semantic status or calculation eligibility is promoted.
* Physical integration remains blocked as described in
  [CHINT physical integration](chint-physical-integration.md).
