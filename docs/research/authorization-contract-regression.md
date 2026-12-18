# Authorization regression: frontend/backend contract mismatch and capability gating

Status: 2026-12-18. Branch `research/external-energy-management`.

## Root cause

The production monitor process had been started at 11:19:51 from commit
`438818c` (before the AC-regulation/extended-passive change). Later commit
`f6102fa` changed both Python backend code and static frontend assets, but
the running process was not restarted. The web application serves frontend
assets with `web.FileResponse` directly from disk on every request, so the
browser received the new `inverter-control.js` while the long-lived Python
process still loaded the old `InteractiveControlManager`.

The new frontend unconditionally included
`extended_passive_schedule: false/true` in every authorization POST. The old
backend's strict authorization whitelist did not contain that field and
correctly rejected both options with:

`Unknown authorization field(s): extended_passive_schedule`

The old backend also did not expose extended-schedule capability information,
yet the new frontend rendered the extended-schedule select unconditionally.
Both conditions — the schema addition and the lack of capability negotiation —
were required for the production failure.

## Fix

1. **Explicit authorization contract negotiation.** Backend reports:
   - `authorization_contract: "interactive_authorization_v2"`
   - `request_fields` including `extended_passive_schedule`
   - `extended_passive_schedule` capability status including explicit-opt-in,
     default-off, physical-semantics, gateway-rule and availability fields.

2. **Frontend compatibility fallback.**
   - A backend with no contract field is treated as a legacy-compatible
     backend: the frontend omits `extended_passive_schedule` entirely, keeps
     six-word authorization working, hides the extended option and shows a
     contract-mismatch notice.
   - An unrecognized non-null contract disables authorization until frontend
     and backend versions match.
   - A matching v2 backend receives the field only when the backend advertises
     support; its value is `true` only when the capability is explicitly
     available and the operator selected it, otherwise `false`.

3. **Strict backend capability gate.** The backend still rejects unknown
   authorization fields. `extended_passive_schedule=true` is refused with
   `extended_passive_schedule_unavailable` unless both:
   - the unresolved `0x118D`/`0x118F` physical semantics are explicitly marked
     resolved, and
   - a gateway status capability probe advertises the exact ten-word
     `0x1187/10` `passive_schedule_extended` FC16 rule for the device.

   Production defaults remain `physical_semantics_resolved=false` and
   `gateway_rule_verified=false`, so the extended option is not offered. The
   live gateway status was checked read-only and advertises only the four
   existing command rules (`0x1038/1`, `0x1105/5`, `0x1110/1`, `0x1187/6`),
   not the ten-word rule. Backend/session/preflight/restoration code for the
   extended path remains present for separately verified deployments and
   restoration of any captured extended session, but the authorization UI and
   default API do not offer it.

## Regression coverage added

* Authorization without the new field (legacy) succeeds; `false` succeeds;
  `true` is refused while unavailable and succeeds only when both capability
  gates are explicitly verified in synthetic tests.
* Both new and legacy authorization flows create sessions; legacy
  restoration-only renewal remains six-word/remote-compatible and does not add
  an extended scope.
* Unknown authorization fields still fail closed with `invalid_request`.
* Browser test simulates a legacy backend serving the new static frontend and
  asserts the request omits `extended_passive_schedule` and still authorizes.
* Isolated subprocess integration test runs the real CLI service against a
  temporary SQLite database and loopback fake gateway/fake serial hardware,
  exercising `/control`, static frontend asset, legacy/`false`/`true`
  authorization, session start/end and authorization cleanup.
* Frontend/backend contract mismatch tests verify the extended option is never
  offered while gateway or physical semantics are unverified.

## Why 922 tests missed it

All prior tests ran the current backend and current frontend in the same
in-process Python runtime; they could not reproduce a long-lived old Python
module serving newly edited static files. The browser tests also assumed a
matching backend contract and always-rendered extended option, and there was
no explicit frontend/backend contract handshake or subprocess-level
integration test of the actual CLI server and authorization workflow.
