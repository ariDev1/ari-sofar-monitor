# Changelog

## 0.1.2
- Serialize diagnostics, connections and teardown through bounded local channel locks; classify coordination errors separately and reconnect after all-block failures without double-counting reporting exceptions.
- Audit and repair historical provenance metadata in transactional schema v4 using complete-word, full-range, device/cycle and unique-match checks; never rewrite measurement evidence.
- Exclude explicit acquisition failures from linear signed energy interpolation and record exclusion reasons; improve freshness lookups, last success/failure and semantic uncertainty diagnostics.
- Preserve malformed response words in raw CSV/JSONL, remove misleading unmapped JSONL data and correct decoded CSV labels.
- Isolate invalid device entries and unsafe duplicate enabled channels without blocking independent configured devices.
- Verify 59 offline tests, copied operational database migration and simultaneous read-only 60-cycle acquisitions on both configured inverters.

## 0.1.1
- Persist raw blocks before decoding; separate communication, decoding and local storage outcomes and retain block-linked provenance.
- Consolidate polling through the worker engine with bounded attempts, persistent sessions, channel serialization and visible reconnect failures.
- Validate catalogue structure, per-device catalogue compatibility, data freshness states and explicit gap-aware signed energy integration.
- Add additive schema-v1/v2 to v3 migrations, provenance-rich incremental decoded exports, and complete raw CSV/JSONL exports.
- Sanitize the tracked lab fixture and ignore private configs, database variants and private exports.
- Add deterministic offline coverage for failure injection, shared-database concurrency, migration, exports, catalogue rejection, and energy gaps/zero crossings.

## 0.1.0
- Initial read-only acquisition, TOML device registry and register catalogue, SQLite evidence storage, decoder, CLI, documentation, and offline tests.
