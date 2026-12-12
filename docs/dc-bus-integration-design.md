# Internal DC bus integration design (v0.4.3b5)

Scope: prepare, but do not activate, regular acquisition of the documented
internal DC-bus candidate. No physical request is made for `0x06CC` in this
milestone.

## 1. Existing reviewed definition and evidence

| Item | Value |
|---|---|
| Parameter | `dc_bus_voltage` |
| Address / count | `0x06CC` / 1 |
| Encoding / scale | U16, ×0.1 V |
| Function | FC03 read-only |
| Capability | `0x06C0–0x06C3` mask, bit 12 (`0x06CC − 0x06C0`) |
| Catalogue | `sofar_g3_aux_122_research/0.3.0-candidate2`, inherited by candidate3/4/5 |
| Historical evidence | ARI raw `6843`, `6698` → 684.3/669.8 V; Labor raw `6896` → 689.6 V |
| Stored mask | `[0, 504, 1, 65535]` = `0x000001F80001FFFF`; bit 12 set |
| Semantics | Documented internal/total BUS voltage candidate; read-verified accessibility, **not independently physically validated** |

The existing versioned auxiliary definition can be reused without duplication or
silent semantic change. No new catalogue version is needed solely to repeat the
same address/type/scale.

## 2. Smallest architectural extension

Two reusable mechanisms already exist:

1. **Reviewed auxiliary metadata scheduling** (`MetadataDiscovery`) runs on the
   same worker and transport, after electrical blocks, with a reviewed
   allowlist, mask gating and a conservative cycle-slack budget. It stores
   auxiliary snapshots rather than live electrical measurements.
2. **Deadline-aware optional scheduling** (`StateScheduler`) runs after the
   essential electrical sequence and keeps per-measurement decision/latency
   diagnostics.

For a future reviewed DC-bus read, the smallest extension is to generalize the
optional scheduler to a list of explicitly reviewed optional measurements, each
with:

* catalogue identity and definition ID;
* exact address/count/FC03;
* required capability mask address/count/bit;
* its own latency history, failure state, freshness and deferral diagnostics;
* separate acquisition allowlist and enabling policy.

The existing state scheduler remains the first entry; `dc_bus_voltage` would be
a second reviewed entry only after separate authorization. There is no arbitrary
`address = ...` configuration. The essential AC/PV/battery sequence remains
authoritative, using one authoritative worker and one transport.

Capability gate:

| Situation | Required status |
|---|---|
| Mask unavailable or invalid | `capability_unknown` — do not request |
| Valid mask, bit 12 clear | `mask_declared_unsupported` — do not request |
| Valid mask, bit 12 set | eligible for a separately authorized read |
| No mask requested/read | `mask_not_acquired` — not a decoded unsupported result |

A successful bus read must retain raw words, request/response/completion
timestamps, catalogue/decoder identity, provisional semantic status and its
same-cycle electrical association. It must not be promoted to production
calculation eligibility or displayed as a live value when only historical
evidence exists.

## 3. Why not simply add it to metadata identity reads

`MetadataDiscovery` is suitable for occasional identity/configuration snapshots,
but it does not maintain independent per-measurement latency/freshness histories,
and its reviewed identity list does not include `dc_bus_voltage`. Adding it there
would conflate two different purposes. Reusing the auxiliary definition in a
future optional-measurement scheduler is architecturally cleaner, while the
existing mask helper remains the capability gate.

## 4. Proposed future activation sequence (not executed)

1. Add the reviewed DC-bus entry to the optional scheduler allowlist in source,
   with a dedicated versioned definition reference and mask gate.
2. Add deterministic tests for mask clear/unknown/valid, deferral, one request
   per cycle, raw-word preservation and no electrical displacement.
3. Obtain separate operator authorization for a bounded physical run.
4. Record mask and bus words, latency, freshness and cadence; keep the value
   provisional and out of production calculations.
5. Only after independent physical validation consider a display or calculation
   policy change.

## 5. Visualization preparation

Prefer compact additions to existing areas: a DC-bus row in an internal/DC
section and an optional historical channel, clearly marked as a documented
candidate with acquisition time and validity. Never show a previous acquisition
as a current live measurement. No UI redesign is implemented here.

No `0x06CC` request is authorized by this document.
