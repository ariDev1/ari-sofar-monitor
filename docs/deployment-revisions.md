# ARI Omarchy deployed component revisions

Status: **current deployment record for the ARI Omarchy host**, recorded
2026-12-27 UTC on branch `feature/autonomous-ems-controller`. This is a
read-only operational record; no credentials, tokens, private device addresses,
backup contents or hardware serial details are included.

## Deployed components

All components report application version `0.11.0` and run from immutable
owner-only project/venv snapshots under the service user's home directory.

| Component | User service | Runtime project snapshot | Deployed Git revision |
|---|---|---|---|
| ARI RS485 gateway | `ari-sofar-gateway.service` | `~/Projects/ari-sofar-gateway-73dc63c` / `~/.local/venvs/ari-sofar-gateway-73dc63c` | `73dc63c134b4ca2d55f0007731affda1a27fb490` |
| RAM-first local acquisition owner | `ari-sofar-local-acquisition.service` | `~/Projects/ari-sofar-ram-first-73dc63c` / `~/.local/venvs/ari-sofar-ram-first-73dc63c` | `73dc63c134b4ca2d55f0007731affda1a27fb490` |
| Autonomous ARI EMS controller | `ari-sofar-ems-controller.service` | `~/Projects/ari-sofar-ems-controller-3b1f6cf` / `~/.local/venvs/ari-sofar-ems-3b1f6cf` | `3b1f6cf8b73e5e152ca1bfd038e70fb02a45e043` |

The controller revision `3b1f6cf` is a focused compatibility hotfix on top of
`73dc63c`. Target `73dc63c` intentionally records partially mask-supported
multiword control blocks as `unsupported_by_mask`; the controller preflight
requires the supported fault-word range. The hotfix reads only a range wholly
contained in the snapshot's declared `supported_addresses` through the
existing authenticated local-acquisition on-demand endpoint. Unsupported
addresses are never requested, no direct serial/gateway path is added, and
complete fresh snapshot blocks continue without on-demand traffic. See
[EMS controller contracts](ems-controller.md) for the operational contract and
`tests/test_ems_phase8_2a.py` for focused partially-supported fault-mask
coverage.

## Verified deployment invariants

- Fixed Passive desired/actual profile `3 / 0 / 100 / 400 W` with stored
  Passive timeout/action `0/0`; automatic dual-PCU switching and PCU selector
  commissioning remain disabled.
- Original restoration snapshot and authorization remain preserved; ownership
  is held under the autonomous controller lease with renewed local and gateway
  leases.
- Execution state and energy checkpoint are checksummed v2 formats. The
  energy v2 migration preserved counters and reset only live continuity as
  designed; legacy measurement history remains untouched.
- No physical inverter write was transmitted during deployment or recovery.
- Pre-deployment rollback archives preserve previous units/config/state and
  consistent SQLite copies for the prior deployed stack.

## Source synchronization

Gateway and local-acquisition runtime projects correspond to revision
`73dc63c`; the controller runtime project corresponds to published hotfix
revision `3b1f6cf`. The branch also contains subsequent documentation and
focused regression coverage on top of the deployed controller hotfix.
