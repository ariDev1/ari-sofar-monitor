# CHINT passive capture and three-source electrical analysis

> **Archival draft (historical, unverified):** preserved from December 2026
> stashes on `archive/december-2026-unpublished-work`. Not accepted for
> production; see [ARCHIVE.md](../ARCHIVE.md) for status and superseded findings.

Status: implemented offline/read-only, 2026-12-19. No physical bus connection,
active Modbus request, inverter write, service interruption or production
configuration change was performed. The existing inverter gateway, acquisition
workers and control protections are unchanged.

This document covers two newly implemented offline utilities:

1. `ari-sofar meters capture` — bounded receive-only capture producing
   timestamped JSONL compatible with the existing CHINT replay pipeline.
2. `ari-sofar meters compare-three-source` — offline synchronized comparison
   of Emonio, native CHINT and SOFAR PCC measurement exports with statistics and
   comparative time-series SVG plots.

## 1. Bounded receive-only CHINT capture

### Safety model

`ari_sofar.chint.capture` and `ReadOnlyFdSource` read only from an already
isolated, hardware receive-only tap/pipe/source. They:

- open source paths with `O_RDONLY` (never `O_RDWR`), never call `os.write` or
  any Modbus request method, and expose `write`/`send` methods only to raise
  `PermissionError`;
- never use the Omarchy gateway, SOLARMAN logger or any inverter transport;
- require explicit `--confirm-receive-only` confirmation that hardware TX is
  disabled and the source is listen-only;
- enforce hard bounds matching the physical-integration procedure:
  `max_seconds <= 600`, `max_frames <= 500`, and a configurable byte bound;
- preserve every read byte in a companion raw-chunk JSONL before frame
  reconstruction, including malformed/unclassified traffic;
- reconstruct request/response frames only from observed FC03 CRC-valid frames;
  timestamps are host UTC timestamps at frame completion/read time, not claimed
  meter sample instants.

Do not connect a standard writable USB-RS485 dongle unless its driver-enable/TX
path is physically disabled and independently verified. Existing Omarchy
gateway adapters remain dedicated to their inverter channel and must not be
reused on the CHINT meter bus.

### Command

```sh
ari-sofar --config config.toml meters capture \
  --source /path/to/isolated-read-only-source \
  --output /path/to/local/ari_chint_capture.jsonl \
  --raw-output /path/to/local/ari_chint_capture.raw.jsonl \
  --max-seconds 600 --max-frames 500 \
  --confirm-receive-only
```

For a tty source whose input framing must be configured without transmitting,
optional `--baud`, `--parity {N,E,O}`, `--bytesize`, and `--stopbits` configure
input termios settings only. `--source -` reads an already-connected pipe or
stdin. The default raw sidecar is `<output>.raw.jsonl`. Existing output files
are refused rather than overwritten.

Output replay JSONL records have the existing format:

```json
{"observed_at": "2026-12-19T12:00:00.000000+00:00", "direction": "request", "hex": "01 03 00 00 00 01 84 0A", "classification": "crc_valid_request"}
```

The extra `classification` field is diagnostic; the existing replay reader
ignores unknown fields and uses `observed_at`, `direction` and `hex`. Raw
chunks use `{"observed_at": "...", "hex": "..."}` and preserve all bytes before
parsing.

The command prints a JSON summary with limits, bytes/chunks/frames counts,
direction counts, unclassified-frame count, pending bytes and stop reason
(`eof`, `max_seconds`, `max_frames`, or `max_bytes`).

### Replay into the existing CHINT evidence database

```sh
ari-sofar --config config.toml meters replay \
  --registry /path/to/local/meters.toml \
  --meter chint_home \
  --capture /path/to/local/ari_chint_capture.jsonl \
  --database /path/to/local/ari-sofar-meters.sqlite \
  --mode passive_capture --source-label passive_capture
```

The existing replay/store/decoder/comparison code is unchanged: raw frames and
exchanges are committed before decode, meter DB schema v1 remains separate from
the inverter DB, source label distinguishes real capture from synthetic
fixtures, and values remain secondary-side/unvalidated. CT/PT primary
candidates require observed ratio registers and remain labelled unvalidated;
no ratio correction is applied automatically.

## 2. Offline three-source comparison

### Inputs

The comparison accepts separate exports; it never opens a live transport or
modifies the inverter database:

- **Emonio CSV/JSONL**: columns such as `record_utc`, `quality`,
  `A_vrms`, `A_irms`, `A_p`, `A_q`, `A_s`, `A_pf`, `A_freq`, and likewise
  `B_*`, `C_*`, `T_*`. Column names are matched case-insensitively. Quality
  labels are retained; non-`VALID` rows are counted and excluded from aligned
  statistics, not treated as valid values.
- **Native CHINT**:
  - a CHINT meter SQLite database (opened `mode=ro`; `observations` table),
    optionally filtered by `--chint-meter-id`, or
  - CSV/JSONL export rows with `register_id`, `observed_at`,
    `value_secondary`, `raw_words_json` (or `raw_words`/`original_register_words`),
    `sign_status`, `semantic_status`, `primary_status`, `ratio_status`,
    `ratio_ir_at`, `ratio_ur_at`, `meter_id`, `source_label`.
  Supported native registers include phase/total voltage `grid_voltage_ua/ub/uc`,
  current `grid_current_ia/ib/ic`, active power `grid_active_power_a/b/c/total`,
  reactive power `grid_reactive_power_a/b/c/total`, power factor
  `grid_power_factor_a/b/c/total`, and `grid_frequency`.
  Comparison uses `value_secondary` only; `value_primary` is retained as
  provenance and never substituted.
- **SOFAR PCC CSV/JSONL export**: decoded measurement rows with `name`,
  `response_timestamp` (or `timestamp`/`observed_at`), `value`, and optional
  `original_register_words`/`raw_words_json`, `sign_status`, `semantic_status`,
  `communication_outcome`, `decoding_outcome`, `device_id`. Supported names:
  `pcc_active_power_l1/l2/l3/total`, `pcc_current_l1/l2/l3`,
  `pcc_reactive_power_l1/l2/l3/total`, `pcc_power_factor_l1/l2/l3`,
  `power_factor_total_reported`, `pcc_apparent_power_total_reported`, and
  `ac_frequency`. Inverter AC voltages are not silently treated as PCC voltage.

### Clock offsets, phase mapping and provenance

- **Clock offsets:** all inputs are treated as UTC-offset timestamps. Explicit
  offsets are applied as `aligned_utc = observed_utc + offset_seconds`
  (`--clock-offset-emonio-s`, `--clock-offset-chint-s`,
  `--clock-offset-sofar-s`). Both raw and aligned timestamps and the offsets
  are preserved in the report and aligned CSV. No clock repair is hidden.
- **Phase mapping uncertainty:** default mapping is `a/b/c/total ->
  L1/L2/L3/total`, always reported as
  `assumed_identity_A_to_L1_B_to_L2_C_to_L3_unverified`. An explicit
  `--phase-map '{"a":"L1","b":"L2","c":"L3","total":"total"}'` is recorded as
  operator-supplied but still unverified. Raw native phase labels are retained
  on every sample and sample pair; no phase permutation is silent.
- **Sign conventions:** Emonio reported signs, CHINT signed secondary P/Q and
  PF convention (inductive positive/capacitive negative), and SOFAR exported
  `sign_status` values are preserved separately. No physical import/export or
  charge/discharge direction is inferred or rewritten.
- **CT/PT provenance:** CHINT source metadata and every sample retain
  `ratio_status`, observed `ratio_ir_at`/`ratio_ur_at`, `primary_status` and
  raw words. Primary candidates are never used for comparison statistics.
- **Alignment:** nearest stored samples within `--tolerance` seconds around the
  chosen anchor source (`emonio`, `chint` or `sofar`); explicit
  `simultaneous: false` and `interpolation: false`. Missing counterparts remain
  missing and are reported as coverage/missingness, never interpolated.

### Command

```sh
ari-sofar --config config.toml meters compare-three-source \
  --emonio-export /path/to/local/emonio.csv \
  --chint-export /path/to/local/ari-sofar-meters.sqlite \
  --sofar-export /path/to/local/ari_decoded.csv \
  --chint-meter-id chint_home \
  --sofar-device-id inverter_home \
  --start 2026-12-19T12:00:00+00:00 \
  --end   2026-12-19T12:10:00+00:00 \
  --anchor emonio --tolerance 2.0 \
  --clock-offset-emonio-s 0 --clock-offset-chint-s 0 --clock-offset-sofar-s 0 \
  --output /path/to/local/three-source-comparison.json \
  --analysis-dir /path/to/local/three-source-analysis
```

### Outputs

- **JSON report** (`--output`): contract
  `three_source_electrical_comparison_v1`, source metadata/provenance, clock
  offsets, phase mapping, sign/CT-PT notes, alignment policy, coverage,
  independent statistics per source/phase/quantity, per-series comparisons with
  pairwise differences/sign disagreements and bounded sample pairs retaining
  raw words/provenance.
- **`--analysis-dir`**:
  - `source_statistics.csv` — per source/phase/quantity count/min/max/mean/
    median/std/p05/p95;
  - `aligned_differences.csv` — pairwise aligned differences and sign
    disagreement fractions;
  - `aligned_samples.csv` — every aligned anchor sample with raw/aligned
    timestamps, values, raw words, CHINT ratio/primary provenance;
  - `<quantity>_time_series.svg` for quantities with observations — four
    stacked panels (L1, L2, L3, total) with distinct discrete markers for
    Emonio/CHINT/SOFAR, explicit legend, time/value axes and the note
    "discrete observations, no interpolation". SVG is generated with standard
    library only (no plotting dependency).

## 3. Verification and evidence

Focused tests:

- `tests/test_chint_capture.py`: frame reconstruction/classification, raw
  sidecar preservation, bounds (`max_seconds`, `max_frames`, `max_bytes`),
  refusal to overwrite, source `write`/`send` PermissionError, CLI
  `--confirm-receive-only` enforcement, replay compatibility with existing
  `MeterStore`/`replay_file`.
- `tests/test_three_source.py`: synthetic Emonio/CHINT/SOFAR exports, clock
  offsets, phase mapping/native-label preservation, missing coverage,
  CT/PT/secondary-only provenance, sign-disagreement reporting, SVG/XML and CSV
  artifacts, CLI invocation, CHINT meter SQLite loader, and optional preserved
  evidence loads (`ari_decoded.csv`, Emonio `measurements.csv`) when present.
- Existing CHINT/CLI regression tests remain unchanged.

No physical hardware was connected and no production configuration, gateway
permission, database or service was changed during implementation or testing.
