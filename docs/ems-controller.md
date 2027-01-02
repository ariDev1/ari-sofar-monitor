# ARI EMS controller — Phase 2 read-only shadow implementation

> **Current-status note (2026-12-31):** This page preserves the historical
> Phase 2 read-only shadow implementation. The deployed controller has since
> progressed through gated autonomous Fixed Passive execution, ownership,
> restoration and the operator-interface milestone; the verified deployed
> controller revision is `11fb23c` on Omarchy/home and Toshi/Labor, documented
> in [deployment-revisions](deployment-revisions.md) and
> [operator-interface-milestone-20261231](operator-interface-milestone-20261231.md).
> The separate controller remains architecturally distinct from read-only
> acquisition and has no serial access or generic write endpoint; the original
> "no write path" statements below describe the historical shadow phase only.
>
> **Stage 1 Emonio measurement addition:** the controller now also supports an
> optional, disabled-by-default read-only Emonio P3 measurement source
> (`[measurement.emonio]`, `POST`/write capabilities absent, exposed at
> `GET /v1/measurements/emonio`). It is isolated from Fixed Passive
> acquisition/control and adds no closed-loop regulation; see
> [emonio-measurement-integration](emonio-measurement-integration.md).

Status: 2026-12-24, branch `feature/autonomous-ems-controller`. This is the
implemented read-only shadow service described by
[autonomous-ems-controller](autonomous-ems-controller.md). It has **no write
path, no command credential, no serial access and no Viewer/monitor-database
dependency**; it does not correct inverter settings.

## Components

| Path | Purpose |
|---|---|
| `src/ari_sofar/ems_controller/` | Standalone daemon library: config, FC03 read-only gateway client, fixed plan/decoders, freshness/status comparison, persistent state, bounded hash-chained event journal, loopback status API and CLI; optional read-only Emonio measurement module `emonio.py` |
| `config.ems-controller.example.toml` | Sanitized human-readable configuration example; disabled by default and Fixed Passive only, with disabled `[measurement.emonio]` example |
| `docs/ari-sofar-ems-controller.service.example` | Hardened systemd template; no serial group and no command token |
| `ari-sofar-ems-controller` console script | `--config`, `--check`, `--once`, `--version` |
| `tests/test_ems_controller.py` | Focused synthetic tests: matches/differs/cannot_verify, missing/stale/unsupported evidence, communication loss/backoff/recovery, restart/persistence, bounded log rotation, authenticated loopback API, loopback gateway FC03 end-to-end and static zero-write checks |
| `tests/test_ems_emonio_measurement.py` | Focused synthetic tests for optional read-only Emonio config compatibility, signed decoding, loopback FC03 read-only communication, stale/failure/reconnection, failure isolation and bounded resources |

## Fixed shadow profile and read plan

The only supported profile is `fixed_passive`: mode `3`, `Gdes=0 W`,
`Blo=100 W`, `Bup=400 W`, stored timeout/action `0/0` as a verified
precondition. Configuration rejects other targets/profiles, Labor/other
devices, non-loopback API binds, non-loopback plaintext gateway endpoints,
unknown fields and any command/write-credential field.

The fixed existing approved read plan covers:

* remote/realtime/BMS/battery masks (`0x0400/4`, `0x0640/4`, `0x9000/4`,
  `0x1100/4`, `0x1180/4`), cached for `mask_refresh_s` (default 300 s);
* energy storage mode `0x1110/1`, Passive timeout/action `0x1184/2`, Passive
  `Gdes/Blo/Bup` `0x1187/6`;
* operating state `0x0404/1`, battery voltage/current/power/temperature/SOC/SOH
  `0x0604/6`;
* 30 inverter fault words `0x0405/18`, `0x0432/12` (partial mask-supported runs
  preserved and marked);
* BMS realtime SOC/SOH/protection `0x900E/8`, BMS alarm words `0x9016/2` and
  inverter-held battery current limits `0x0644/2`.

Every block is read atomically or reported unavailable; missing, denied,
unsupported or stale evidence is never replaced with a zero or guessed value.
Status reports `matches`, `differs` or `cannot_verify` for configuration and an
overall conservative status; the actual state includes per-block outcome,
timestamps/ages, raw words where available, decoded values and blockers.

## Gateway and polling

The controller uses only the existing authenticated `ari-rtu-gateway/1`
read endpoint through `RemoteRtuTransport` (read token only, loopback HTTP or
existing TLS). It never opens RS485. The gateway allowlist must already include
the intervals listed in the example configuration; missing intervals are
reported as `cannot_verify`/refusal and no gateway permissions are changed.

Default polling is one compact cycle every 5 s (10 dynamic reads after mask
cache refresh). Masks refresh every 300 s. A communication failure backs off
`1, 2, 5, 10, 30 s`, logs `communication_lost` only on the transition and
`communication_recovered` on recovery, and performs no retry write. Idle
traffic adds serial bus requests through the gateway; gateway serialization
prevents concurrent serial transmission, but formal read-priority/ownership
coordination with the central monitor remains an unresolved Phase 3 item (see
architecture §7/§17). No exclusive control lease exists in shadow mode because
the controller has no write authority.

## Persistence and status API

State is an atomic owner-only JSON file (`state.json`) with restart count,
counters and last report; old inverter values are not treated as fresh after a
restart. The event journal is owner-only JSONL segments with sequence numbers,
`prev_hash`/`hash`, fsync option, size/file-count rotation and bounded reads
(defaults 8 MiB × 8 files). No credentials or private endpoints are logged.

When enabled, the loopback-only authenticated API (owner-only bearer token)
serves `GET /v1/health`, `GET /v1/status` and `GET /v1/events?limit=N` (plus
the execution/configuration/action routes described in the Viewer/Phase 5A
contracts). It exposes no generic write endpoint.

Status is **published as an immutable evaluated snapshot** by the background
cycle, startup, configuration updates and completed actions. Every report
contains `status_publication` (`contract = ems_controller_status_publication_v1`)
with `authoritative`, `source`, `sequence`, `evaluated_at`, `published_at`,
`age_s`, `max_age_s`, `fresh`, `stale` and `stale_reason`. The publication
max age is `min(freshness_max_age_s, max(5 s, 2 * poll_interval_s))`.
`GET /v1/status` and
`GET /v1/execution` build their response only from this cached publication
using the current clock; they perform no network I/O, readiness evaluation,
ownership queries or controller-cycle lock waits. Cached evidence still ages
honestly: blocks past `freshness_max_age_s` become `stale`, and the overall
publication becomes `fresh=false` past its own max age rather than pretending
to be current. For `source="snapshot"` the background loop interleaves a
lightweight loopback snapshot publication refresh (`source="snapshot_refresh"`,
default max(0.5 s, min(2 s, freshness_max_age_s/8))) between full poll cycles.
This refreshes local-acquisition snapshot evidence without serial/gateway reads
or state/event writes, so locally fresh evidence does not transiently age past
`freshness_max_age_s` solely because a full cycle is 10 s away; genuine
stale/unavailable snapshot evidence is still reported normally and thresholds
are unchanged. Complete fresh snapshot blocks never trigger on-demand reads.
When local acquisition explicitly marks a multiword block
`unsupported_by_mask` because only part of its address range is declared by a
fresh capability mask, the snapshot reader may request only a range wholly
contained in the block's declared `supported_addresses` through the existing
authenticated local-acquisition on-demand endpoint (read-only, serialized by
the sole local owner). Unsupported addresses remain unrequested, failures stay
explicit, and no direct gateway/serial access is introduced.
Snapshot and on-demand evidence is accepted only when its timestamp is
intact (Phase 8.5A): `response_received_at` must be present, timezone-qualified
ISO-8601, not in the future, and within the applicable `max_age_s`; snapshot
`generated_at` must also be valid, not in the future and consistent with the
complete block response, and
`request_started_at` when present must be valid and not after the response.
Missing, malformed, timezone-naive, stale, future, missing/invalid `max_age_s`
and inconsistent reported-age evidence fails closed for ordinary snapshot
blocks, partial-mask on-demand fallback and direct on-demand reads. Downstream
execution preflight/supervision independently revalidates the timestamp
against its own clock and emits `invalid_evidence:<block>` or
`stale_evidence:<block>` blockers without transmitting writes.
On-demand responses are also identity-bound before raw words are accepted:
the response must echo the exact generated `request_id`, requested `address`
and `quantity`, and local-acquisition provenance `device_id` and
`gateway_session_id`. Partial-mask fallback additionally requires the pinned
snapshot device identity and at least one snapshot/block gateway-session
provenance to be present, mutually consistent where both exist, and matching
the response session; direct reads match the configured expected device when
known. Missing or mismatched identity fails closed as `invalid_response` with
no raw words accepted. Normal autonomous
Start/Transfer/recovery writes retain a guaranteed per-boot restoration
reserve equal to the ordered writes required to restore the captured original
profile: commands are refused before dispatch with
`write_budget_reserved_for_restoration` if they would consume that reserve,
while explicit `Stop & Restore` may use it. Restoration planning simulates
the intermediate inverter state (Phase 8.7D): when the original mode is 0, the
current mode is already 0 and the Passive schedule differs, the ordered plan
explicitly enters mode 3, restores the schedule and then returns to mode 0 so
final readback verifies the original mode and schedule. The restoration
reserve is computed from the captured original profile and the normal Fixed
Passive target profile, covering the exact ordered restoration plan from that
normal target state (including the mode-3 schedule restore and original-mode
return). Explicit `Stop & Restore` additionally prechecks remaining per-boot
slots and authorization commands against the actual steps planned from the
currently observed state before its first write, so an externally changed
state that needs more than the reserved budget fails closed without a partial
restoration. The authorization `max_commands`
limit preserves the same reserve: normal commands that would consume it are
refused before dispatch with
`authorization_command_limit_reserved_for_restoration`, while explicit
`Stop & Restore` prechecks remaining per-boot slots and authorization commands
before its first write so an insufficient budget cannot cause a partial
restoration. Zero-write change-only/restart
recovery does not increment `restart_recovery_writes` and cannot fault merely
because the configured recovery-write limit was previously reached; that
counter advances only by actual physical recovery writes.

Phase 11 adds optional reviewed continuous-operation write governance:
`[execution] write_management_mode = "rolling_window"`, `write_window_s`
(default 3600 s), `max_normal_writes_per_window` (default 60) and persisted
`write_cooldown_s`. Normal profile edits and activation/recovery writes are
bounded by the persisted rolling window and transaction-level cooldown;
explicit Stop & Restore is exempt from the normal window because restoration is
the emergency backstop, while still enforcing fresh preflight, ownership,
authorization command limits/reserve, immediate and fresh readback, and no
retry of uncertain writes. `write_count_boot` and `restart_recovery_writes`
remain monotonic historical telemetry. Legacy `per_boot_legacy` remains the
default until explicitly configured, preserving fail-closed compatibility.
Named operating profiles (`operating_profiles.json`, `/v1/profiles`) and
confirmed in-place active profile apply (`/v1/actions/preview-profile` and
`/v1/actions/apply-profile`) allow editing Blo 100→150 while active regulation
continues without takeover, mode write or intermediate restoration; saving a
profile never activates it and all existing restoration obligations remain
immutable. Config-file `[desired]` now accepts the same reviewed Fixed Passive
bounds as the configuration API instead of only hard-coded 0/100/400.

Temporary mask reacquisition and missing/stale communication evidence (for
example a local-owner snapshot with `capability_unknown` blocks during
conservative mask revalidation or a short serial timeout/quarantine) are
treated as **bounded recoverable degradation**, not an inverter transition or
an immediate terminal fault. A preflight evaluation pins one coherent
snapshot generation for all snapshot-derived mask/block reads. Explicit
partial-mask on-demand reads are serialized fresh reads by the local owner;
they may legitimately complete in the same or a later owner cycle
(`snapshot_sequence` at or after the pinned snapshot generation) while the
snapshot session remains pinned, with the same timestamp/freshness checks
still enforced. Mixed snapshot generations, unknown/missing generations, or
an on-demand generation older than the pinned snapshot are rejected with
`evidence_generation_incoherent`. Missing operating state is
never compared as an inverter state transition. During degradation the
controller enters `communication_lost` with writes suspended and
`active_regulation=false`/`regulation_confirmed=false`, retains ownership,
restoration obligations and write counters, and retries with the existing
bounded `communication_loss_limit`. Safety-supervision recovery runs on its
own bounded `recovery_retry_interval_s` (default 10 s, clamped to a third of
`ownership_ttl_s` for timely lease renewal) rather than the unrelated shadow
communication backoff; failure counting advances at that interval and a
transient degradation must persist for at least `recovery_grace_s` (default
35 s, tolerating realistic 20–30 s stale protection evidence) before the
failure limit can latch a terminal fault. It returns automatically to
`active_regulation` only after complete, coherent, fresh, validated evidence
matches the desired profile; confirmed safety failures, explicit
configuration mismatches (for example nonzero timeout/action), manual
takeover/ownership conflicts, uncertain writes and genuinely exhausted
recovery limits remain terminal or fail closed immediately and release
ownership where required. During recovery, transient evidence degradation
stays in bounded `recovering` and resumes the existing change-only recovery
only after coherent preflight succeeds. Execution status exposes the active
`communication_recovery` policy/counters (`retry_interval_s`, `grace_s`,
`limit`, `consecutive_failures`, `degraded_since`, `degraded_elapsed_s`). Consumers must
gate controls on `status_publication.fresh` and on live action validation; `Stop & Restore` remains the explicit emergency
restoration path even when the displayed status is stale because the
controller revalidates authorization, ownership and the captured restoration
snapshot live. The status API uses loopback-only threaded HTTP handling so a
slow unrelated request does not queue status reads; controller/execution locks
and live command validation remain authoritative.

## Runtime and first deployment proposal (not installed)

Permanent acquisition ownership is decided in
[ems-controller-ownership-decision](ems-controller-ownership-decision.md):
hybrid local-core acquisition on Omarchy with gateway-enforced manual/autonomous
ownership; this shadow controller is the bounded read-only first step.

1. Validate the locally copied config and owner-only token files with
   `ari-sofar-ems-controller --config ... --check` (no network).
2. Keep `enabled = false` and run one isolated `--once` read-only shadow cycle
   against a loopback/synthetic gateway or the existing local gateway only
   after the operator has verified the reviewed read allowlist is present.
3. Authorize/install only the read-only token access and the service template
   on Omarchy as a separate deployment step; start the shadow controller with
   `enabled = true`, observe status/events and monitor acquisition latency.
4. Do not deploy or add command rules until Phase 3/4 separate authorization.
