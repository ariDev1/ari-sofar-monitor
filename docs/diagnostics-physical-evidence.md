# Diagnostic physical evidence record

This record documents the bounded physical acceptance of the extended
diagnostic plans on the two configured installations and the subsequent
operational activation. It contains no device addresses, logger or inverter
serials, private configuration values, raw measurement snapshots or
installation photographs. The raw acceptance evidence (original words,
timestamps, request records) remains in a private acceptance database and is
not published.

## Authorization and exclusive ownership

- The operator authorized bounded physical acquisition and confirmed that the
  competing acquisition process on the other workstation had been stopped for
  the duration. Local process locks were treated as local only; they were not
  used as evidence of cross-workstation ownership.
- The local graphical service was stopped before acceptance; no unrelated
  process was terminated.
- The operational SQLite database and the private configuration were backed up
  (integrity-checked copy plus SHA-256) before any physical request.
- The configured electrical catalogue, device identity and essential schedule
  were not modified for acceptance.

## Method

Acceptance used the separate tool `tools/diagnostics_acceptance.py`, which

- opens one connection per device and never runs concurrently against the same
  logger;
- wraps every transport in a reviewed allowlist and refuses any request outside
  the approved ranges (violations are reported separately and abort review);
- uses a dedicated acceptance database, never the operational database;
- reads the capability masks first and splits a reviewed block into contiguous
  mask-supported runs, so a word whose mask bit is clear is never requested;
- performs FC03 reads only: no write, no selector, no scan, no page selection,
  no configuration change.

Stage 1 read the missing `0x0400` system/status capability mask plus the
existing essential AC/PV/battery blocks (5 cycles per device). Stage 2 read the
reviewed diagnostic plans (30 cycles for one device; 45 additional cycles for
the second device to complete the sequential plan queue within one bounded
pass, which used fewer total device interactions than two 30-cycle passes).

Two defects in the acceptance tool itself were found and fixed before any
diagnostic plan was read: the reviewed ranges were normalised incorrectly
(`BLOCKS` names its ranges as triples), and the evidence summary assumed named
SQLite rows. Both are now covered by offline tests
(`tests/test_diagnostics_acceptance_tool.py`). The first attempt therefore
produced no Modbus request at all; it is retained privately as a tool-bug run
and is not part of the acceptance evidence.

## Stage 1 — capability mask

| Device | Cycles | Essential requests | Essential failures | Overruns | Mask outcome | Mask latency |
|---|---:|---:|---:|---:|---|---:|
| Installation A (ARI-like) | 5 | 15 | 0 | 0 | success | 79 ms |
| Installation B (Labor-like) | 5 | 15 | 0 | 0 | success | 110 ms |

Both installations returned the same four mask words, the mask self-bits were
set, and the mask is stable across repeated reads. Electrical acquisition
stayed within the expected cycle cadence during the mask read.

## Stage 2 — reviewed diagnostic plans

All reviewed plans were physically read on both installations, except the
register ranges that the capability mask declares unsupported and the one
block that requires a disabled explicit mask exception.

| Plan | Supported range(s) | Unsupported (mask) | Result |
|---|---|---|---|
| `fault_status` | `0x0405-0x0410`, `0x0432-0x043D` | `0x0411-0x0416` | 24 of 30 fault words read; all zero; coverage blocks success |
| `internal` | `0x06C4-0x06CB`, `0x06CD-0x06D0` | — | complete |
| `energy` | `0x0684-0x069B` | — | complete (12 counters) |
| `bms` | `0x900E-0x9015`, `0x9018-0x901B` | — | complete |
| `system` | `0x0417-0x0418`, `0x041A`, `0x0420`, `0x0426-0x0431` | `0x0419`, `0x041B-0x041F`, `0x0421-0x0422` | complete for supported registers |
| `battery_limits` | `0x0644-0x0645` | — | complete |
| `battery_protocol` | `0x1046` | — | complete |
| `pcc_source` | `0x1062` | `0x1060` | partial: CT-ratio configuration read, mode block is a disabled mask exception |
| `0x1069` | — | declared unsupported | never requested |
| `0x06CC` | — | — | not duplicated (existing live DC bus) |

Observed request duration during acceptance: essential AC/PV/battery 60–430 ms;
diagnostic blocks 60–190 ms (installation A), 89–207 ms (installation B).

Skipped blocks are recorded with an explicit reason
(`unsupported_by_mask`, `capability_unknown`, `mask_exception_not_authorized`)
and never as a measured zero. No request fell outside the reviewed allowlist.
No all-block communication failure occurred; individual plan snapshots were
`completed`, except one `interrupted` snapshot that was superseded by the
bounded cycle limit and re-acquired complete in the completion pass, and the
expected `partial` `pcc_source` snapshot.

### Semantic findings (not promoted at v0.6.4)

*Follow-up: v0.6.5 confirmed with per-block timestamps that `0x0426` is
minutes since local midnight and kept the `0x900E` unit unresolved; see
[v0.6.5 diagnostic integrity](diagnostic-integrity.md).*

Physical responses do not validate semantics. The following observations are
recorded as `documented_unverified` and remain open research topics:

- `0x0426` returned the same value on both devices at the same moment and
  equals minutes since midnight, matching the inverter clock read in the same
  pass. The documented "generation time today" interpretation is therefore not
  supported by this evidence. The U32 lifetime counters and the insulation
  resistance returned plausible but unvalidated values.
- The BMS-origin block reports a low-voltage battery (about 53 V) while the
  inverter battery interface reports a high-voltage battery (about 400 V) on
  installation A. The two sources are presented separately and are never
  combined.
- `0x900E` (capacity) returned values that are implausible as a percentage on
  one installation (hundreds of "%" with a per-cent unit). Its unit and scale
  remain unresolved.
- BMS current sign, protection-bit meanings, version-component formatting,
  cell-type codes and the BMS communication protocol code remain unresolved.
- The inverter clock reports local time; no timezone or counter-reset boundary
  is established.
- `0x1046` returned a documented BMS protocol code; dynamic BMS authority is
  not established.
- `0x1062` is a configured CT ratio. It is not proof of an installed CT and is
  not applied to any measurement.

### `0x1060` assessment

The `0x1060` mask exception remains **disabled by default** and was not used.
Separate authorization would not currently add information: both installations
already hold a successful stored bounded-research observation of `0x1060` with
its original words and provenance, and the configuration mask declares the
register unsupported. Enabling the exception would repeat a mask-declared
unsupported read without new evidence.

## Operational activation

After acceptance, both devices were configured with
`diagnostics_policy = "adaptive"` and the reviewed candidate6 diagnostic
catalogue. All other configuration values were preserved, the PCC mode
exception stayed disabled, the essential 1 Hz electrical schedule was
unchanged, and the existing deadline-aware, rate-limited diagnostic scheduler
is used. Unsupported ranges stay inactive.

The authoritative local service was restarted after activation. Rollback is to
remove the two diagnostic settings from each device block and restart the
service; no schema migration, data deletion or catalogue change is involved,
and stored diagnostic evidence remains readable.

## Operational verification

Verified against the running service, not synthetic fixtures:

- Both workers report running and fresh; the viewer streams updates, and the
  status bar reports `Online`, `Running`, `Connected`, `Received · Provisional`
  with sample ages below 0.2 s.
- All Device details tabs (Overview, Faults & status, Internal measurements,
  Battery / BMS, PCC & meter, Firmware & identity, Raw evidence) render
  meaningful content for both devices while background acquisition continues;
  no browser console or page errors were observed.
- The Energy drawer renders the device-reported counters separately from
  sample-integrated energy.
- Newly acquired values appear with original words, catalogue/decoder identity,
  semantic status and observation time; unsupported ranges are reported as
  unsupported rather than as zero.
- No CT/PT correction is applied anywhere in the viewer.

The measured operational window, sampled cycle counts, overrun rate, diagnostic
request counts and latency percentiles are reported with the release notes for
this build rather than in this static record, because they depend on the
operational state at activation time.

## Limitations

- Documented-unverified semantics are not physically validated metrology.
- Coverage is limited by each device's capability mask; ARI and Labor agree on
  the reviewed ranges observed here, but that is not a general assumption.
- Fault words returning zero are not a fault-free or meter-healthy claim.
- Device-reported energy is not a validated billing measurement.
- Diagnostic acquisition is optional and must never delay essential electrical
  acquisition.
- Physical acceptance was performed on two installations only.
