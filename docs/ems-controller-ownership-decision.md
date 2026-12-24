# Autonomous ARI acquisition ownership decision

Status: architecture decision, 2026-12-24, branch
`feature/autonomous-ems-controller` from `ff8b9df`; Phase 3B shared acquisition
and Phase 5B gateway command ownership are implemented offline with focused
synthetic tests only (no hardware communication, deployment or production
access). Phase 5B refines gateway enforcement to an explicit per-channel
**command** lease so autonomous ownership does not interrupt normal read-only
Viewer measurements or shared acquisition while serializing physical commands;
see [phase5b-gateway-command-ownership](phase5b-gateway-command-ownership.md).
This decision resolves the acquisition/ownership question left open by
[ems-controller](ems-controller.md) and
[autonomous-ems-controller](autonomous-ems-controller.md).

## 1. Recommendation

Adopt **Option D: hybrid local-core acquisition with gateway-enforced ownership
handover**.

* The existing gateway remains the exclusive RS485 owner and exact-rule
  command endpoint.
* A small local acquisition owner on Omarchy continuously acquires the
  **shared control-critical core** (essential AC/PV/battery plus operating
  state, mode, Passive timeout/schedule, battery limits, fault and BMS evidence)
  through that gateway and publishes immutable raw blocks with original
  gateway/request timestamps and provenance.
* The EMS controller consumes the local core directly. The central monitor
  consumes the same local core snapshots for ARI instead of re-reading those
  blocks over RS485, while retaining its own SQLite history/decoding,
  diagnostics/experimental reads, controls and unchanged Labor acquisition.
* The gateway enforces an explicit per-channel command-ownership lease
  (autonomous controller vs manual operator/Viewer command session). Per
  Phase 5B, normal read-only acquisition/Viewer snapshots continue during an
  autonomous command lease while physical command dispatch is serialized and
  validated against the lease; manual handover pauses local acquisition via
  the existing local-owner handover; ambiguous/released/expired leases fail
  closed.

This preserves the existing Viewer, historical database, diagnostics,
experimental controls and Labor installation. It avoids the duplicate traffic
and contention of Option A, avoids making the gateway a stateful cache with
new timestamp/evidence semantics (Option B), and avoids moving the entire
monitor acquisition/diagnostics stack to Omarchy (Option C).

### First deployment staging

For the **read-only shadow deployment** no write authority or ownership lease
is required. Use the existing controller in loopback gateway mode with no
command credential, no gateway write rule and no gateway read-allowlist change
expected. Because it still duplicates reads until Option D is implemented, cap
it to a bounded validation period at `poll_interval_s = 5–10 s` (prefer 10 s:
~4.5% added RS485 busy time) with the monitor unchanged, and treat concurrent
contention/gateway-busy observations as acceptance data. This is a read-only
transitional deployment, not the permanent acquisition architecture.

Minimum changes before permanent autonomous operation / any active control:

1. Move shared core acquisition into a small Omarchy-local acquisition module
   or service (single local poller, loopback read token only) and expose its
   raw snapshot through the authenticated local status API.
2. Add an explicit optional monitor configuration to consume that local ARI
   core snapshot instead of issuing duplicate FC03 requests for the shared
   blocks; preserve raw words, original timestamps, catalogue/decoder and
   source provenance; keep extra diagnostics and Labor on their existing path.
3. Add the gateway-enforced durable ownership lease/reservation and manual
   handover contract before enabling any active controller writes.
4. Keep gateway allowlist/command rules unchanged until separately approved;
   the shadow controller requires no command rules and its required FC03 read
   intervals are already covered per §4 (verify the one repository-evidence
   inconsistency first).

## 2. RS485 utilization and duplicate-traffic evaluation

At 9600 baud 8N1 one character is 10 bits = **1.042 ms**. FC03 request is 8
bytes (8.33 ms); response is `5 + 2N` bytes. With the verified 20 ms frame gap,
representative transaction times are:

| Block | Words `N` | Request+response | +20 ms gap |
|---|---:|---:|---:|
| AC `0x0480` | 62 | 142.7 ms | 162.7 ms |
| 1-word state/mode | 1 | 15.6 ms | 35.6 ms |
| 2-word timeout/action/alarms/limits | 2 | 17.7 ms | 37.7 ms |
| 6-word PV/battery/schedule | 6 | 26.0 ms | 46.0 ms |
| 8-word BMS realtime | 8 | 30.2 ms | 50.2 ms |
| 12-word fault block | 12 | 38.5 ms | 58.5 ms |
| 18-word full fault block | 18 | 51.0 ms | 71.0 ms |

Repository-measured ARI baseline (Phase 4.1, 1 s poll, existing monitor):
average full cycle **0.389 s** (maximum **0.824 s**), essential latencies
AC **175.8 ms**, PV **65.4 ms**, battery **66.5 ms** (sum 307.7 ms). Thus
existing monitor averages roughly **39% RS485 busy** (theoretical essential
frame+gap minimum 254.7 ms = 25.5%; measured includes optional/diagnostic
reads and gateway overhead), with bursts up to ~82%.

Shadow controller plan (10 dynamic blocks/cycle, 5 cached masks/300 s):
~**447 ms** bus time per cycle on ARI (partial fault mask 12 of 18 words) and
~**460 ms** worst case if all 18 words supported, including frame gaps and
amortized masks. That is:

| Shadow poll interval | Requests/s | Added RS485 busy | With monitor (≈39%) |
|---|---:|---:|---:|
| 1 s | ~10.1 | ~44.7% | ~84% (unacceptable contention) |
| 5 s | ~2.02 | ~8.9–9.2% | ~48% average, burst >100% |
| 10 s | ~1.02 | ~4.5–4.6% | ~44% average |

Every shadow block duplicates a block the current monitor already reads:
battery and operating state at ~1 s, mode/limits at ~5 s, fault/BMS/Passive
configuration at ~10 s, masks at 300 s. At 5 s shadow adds ~2.0 duplicate
requests/s and ~0.45 s serial occupancy per 5 s; the gateway's non-blocking
channel (`channel_wait_timeout_s = 0`) rejects overlap as `gateway_busy`,
which existing evidence shows can cascade into monitor transport-lost/reconnect
and late-request contention. At 10 s the duplicate impact halves.

Target Option D local-core acquisition: one poller reads essentials (~1 s when
monitor is connected; configurable slower when standalone/embedded) plus the
control-critical blocks on 5/10/300 s deadlines, roughly matching the current
monitor's essential/control schedule (~38–42% busy including overhead).
Monitor extra diagnostics add only their existing small share while online;
the controller adds no serial requests. When the viewer is off, local core
continues with zero-monitor dependency (~39%, or lower with explicit relaxed
cadence). Duplicate request count on shared ARI blocks becomes zero.

## 3. Option comparison

| Criterion | A. Independent controller + monitor | B. Gateway shared cache | C. Local acquisition service for all | D. Hybrid local-core + handover |
|---|---|---|---|---|
| RS485 load | Monitor ~39% + shadow ~9% at 5 s (~45% at 10 s); duplicates | Monitor ~39%; controller mostly cache hits (~0%); controller-only ~9% | One poller ~39% (or lower adaptive); no duplicates | One core poller ~38–42%; monitor extras only; no shared duplicates |
| Duplicate requests | ~2.0/s at 5 s, all overlap monitor blocks | Coalesced with TTL/in-flight cache; misses still request | None | None for shared ARI core; Labor/extras separate |
| Latency/contention | Gateway busy/reconnect risk; controller loopback avoids tunnel latency | Cache hits fast; write invalidation and TTL/miss stampede complexity | Predictable single-owner serial; monitor no tunnel polling for core | Predictable core ownership; monitor remote feed latency only |
| Timestamps/raw/provenance | Two independent sample streams/timestamps; can differ | Must preserve original request/response timestamp, cached flag, request ID; never cache failures; monitor DB source marking | Single raw/timestamp source; monitor needs explicit source provenance | Same single raw/timestamp source for core; diagnostics remain distinct; monitor persists raw before decode |
| Viewer/workstation off | Controller continues; monitor history gap | Controller continues from cache misses/reads | Local service continues; monitor reconnects to snapshot | Local core/controller continue 24/7; monitor reconnect resumes core consumption without duplicate burst |
| Gateway restart | Both clients reconnect/backoff; no shared state | Cache empties; stampede risk; fallback reads | Local acquisition reconnects; monitor sees stale/offline explicitly | Local acquisition reconnects/backoff; gateway lease reacquired fail-closed; monitor marks source stale, no silent fallback |
| Controller restart | Independent | Independent | Acquisition continues if separate process | Core acquisition should be separate from controller lifecycle or supervised; controller restart does not drop monitor core |
| Manual control handover | Still needs new lease; controller must pause | Cache needs write invalidation; lease still needed | Acquisition must yield to command reservation | Gateway lease/reservation directly coordinates manual take-over, controller/acquire yield, write/readback and return |
| Embedded/low-power fit | Small controller+gateway, but duplicate bus load | Small RAM cache in gateway; protocol grows statefully | Best single poller, but must keep local service tiny/no full monitor DB | Best balance: tiny gateway + tiny core acquisition/controller; full Viewer/DB remains optional remote |
| Complexity / compatibility | Lowest (shadow already built); no monitor/gateway change | Medium; gateway protocol/cache/TTL/provenance changes; monitor can stay unchanged if cache only serves controller | High; new local service + monitor ingestion/API/provenance + diagnostics/Labor preservation risk | Medium, incremental; preserves monitor DB/UI/diagnostics/controls/Labor; needs local snapshot + additive monitor consumer + gateway lease |

**Why not B alone:** a gateway cache reduces controller duplicate traffic but
does not make the monitor consume locally acquired measurements, still leaves
the gateway stateful with cache-invalidation/provenance semantics, and still
requires the explicit control-ownership lease. It is a useful optional
coalescing optimization later, not the primary architecture.

**Why not C:** moving the full monitor acquisition/diagnostics/control stack to
Omarchy is the largest change and risks the existing historical DB, Viewer,
diagnostics, experimental controls and Labor path. Option D achieves the same
single-owner core and offline autonomy while keeping the existing monitor as
the history/UI owner.

## 4. Approved ARI FC03 allowlist inspection

Repository evidence: the deployed gateway read allowlist reached **40 FC03
intervals** (6 command write rules unchanged) after the 2026-12-18 TOU/timed/
Peak additions. The shadow plan requires 15 FC03 intervals:

| Required shadow read | Words | Evidence/status |
|---|---:|---|
| `0x0400/4` realtime mask | 4 | Added Phase 4.1; preserved |
| `0x0404/1` operating state | 1 | Existing before Phase 4.1; preserved |
| `0x0405/18` fault block 1 | 18 | Added Phase 4.1; controller reads mask-supported runs |
| `0x0432/12` fault block 2 | 12 | Added Phase 4.1; preserved |
| `0x0604/6` battery | 6 | Existing essential; preserved |
| `0x0640/4` battery totals mask | 4 | Added Phase 4.1; preserved |
| `0x0644/2` battery current limits | 2 | Added Phase 4.1; preserved |
| `0x9000/4` BMS mask | 4 | Added Phase 4.1; preserved |
| `0x900E/8` BMS realtime/protection | 8 | Added Phase 4.1; preserved |
| `0x9016/2` BMS alarms | 2 | Added Phase 4.1; preserved |
| `0x1100/4` remote1 mask | 4 | Added Phase 4.1; preserved |
| `0x1110/1` energy storage mode | 1 | Added Phase 4.1; preserved |
| `0x1180/4` remote3 mask | 4 | Added Phase 4.1; preserved |
| `0x1184/2` timeout/action | 2 | Added Phase 4.1; phase7 preserved count 28; **one later narrative summary omits it** — verify read-only before deployment |
| `0x1187/6` Passive schedule | 6 | Phase 4.1 added `/6`; Phase 7 widened the still-authoritative interval to `0x1187/10`; a 6-word sub-read fits inside that interval |

No gateway write rule, command credential or read allowlist addition is
required for the shadow controller **if** the deployed allowlist matches the
documented 40 intervals. The only repository-evidence inconsistency is the
`0x1184/2` omission in one later summary (phase4.1 and phase7 report it present).
Pre-deployment must verify this via read-only gateway status/config; if absent,
the minimum gateway change is one exact FC03 `0x1184/2` interval under separate
approval (no command rules).

## 5. Measurement, restart and handover invariants

* **Raw evidence first:** local core snapshots must carry raw unsigned words,
  exact request/response UTC timestamps, latency, gateway request/session ID,
  source (`local_acquisition`), capability masks and catalogue/decoder
  provenance. Monitor persists raw words before decode in its existing schema;
  cached/local source is clearly marked, never restamped as a fresh direct
  sample. Errors/timeouts/unsupported outcomes are never cached or replaced.
* **No silent fallback:** if the local snapshot is stale/unavailable, the
  controller/monitor report `cannot_verify`/missing/stale and never silently
  fall back to a second poller. Re-enabling direct acquisition is an explicit
  configuration change, preserving the no-runtime-fallback invariant.
* **Manual control:** gateway lease acquisition is exclusive per channel. A
  manual session pauses/denies local acquisition reads during command
  reservation (drain bounded), executes exact authorized command + immediate
  readback, and returns control after verified readback. Controller/acquire
  never writes while a manual lease exists; ambiguous outcomes remain
  recovery-required and unretried.
* **Restarts:** gateway restart clears transient leases/cache; clients back off
  and reacquire; writes fail closed until a new lease and fresh preflight.
  Controller restart leaves core acquisition running (separate module/service
  preferred) and does not change monitor history. Monitor restart reconnects to
  the local snapshot; missing periods stay gaps, never fabricated.
* **Future embedded target:** gateway and local core acquisition remain small
  bounded-memory, no local measurement SQLite required; full Viewer/SQLite
  history stays optional on the workstation. The local snapshot API is the
  stable boundary if the controller/local acquisition is later rewritten in a
  lighter runtime.
