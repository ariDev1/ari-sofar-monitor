# Auxiliary evidence storage foundation

Schema **v7** adds only `discovery_status` to auxiliary snapshots
(`legacy_unknown` for pre-existing evidence). A completed identity sequence
is `completed`; a reconnect or shutdown before all requested/skipped
definitions are recorded is `interrupted`. Discovery summaries read successful
decoded values only from completed metadata sequences and expose last-attempt
time separately. Existing original words, values, timestamps and older
snapshot kinds are untouched by this additive migration. Back up an
operational database before deployment.

Schema **v6** adds `auxiliary_snapshots`, `auxiliary_blocks` and `auxiliary_values`, leaving all v5 electrical evidence and its provenance untouched. v5→v6 is an additive transactional migration; existing v1–v4 migrations remain in sequence. Operational database backups should be taken before deployment. `auxiliary_snapshots` store device, kind, timestamps, catalogue and decoder versions and compatibility status; `auxiliary_blocks` store individual attempted register address/count, exact response words (including unexpected lengths), timestamps, latency, request outcome, error and independent decoding/storage outcomes; `auxiliary_values` separately store interpretation, original block ID, definition source and decoder identity. Repeated identical snapshots are distinct evidence.

Bounded FC03 physical snapshots have now populated these tables in the **private operational database**. There is no physical auxiliary browser route. SETTINGS/ENERGY drawers and JSON export query stored evidence; browser refresh never requests a logger. Snapshot history distinguishes *time a changed value was observed* from the unknowable time a setting actually changed, and exposes deferral/unsupported statuses rather than assuming zero. Private snapshots, serial numbers and raw exports remain outside Git.
