# Changelog

## 0.1.1
- Persist raw blocks before decoding; separate communication, decoding and local storage outcomes and retain block-linked provenance.
- Consolidate polling through the worker engine with bounded attempts, persistent sessions, channel serialization and visible reconnect failures.
- Validate catalogue structure, per-device catalogue compatibility, data freshness states and explicit gap-aware signed energy integration.
- Add additive schema-v1/v2 to v3 migrations, provenance-rich incremental decoded exports, and complete raw CSV/JSONL exports.
- Sanitize the tracked lab fixture and ignore private configs, database variants and private exports.
- Add deterministic offline coverage for failure injection, shared-database concurrency, migration, exports, catalogue rejection, and energy gaps/zero crossings.

## 0.1.0
- Initial read-only acquisition, TOML device registry and register catalogue, SQLite evidence storage, decoder, CLI, documentation, and offline tests.
