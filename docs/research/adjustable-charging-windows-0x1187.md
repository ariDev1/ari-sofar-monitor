# Adjustable battery charging windows — prepared deployment and experiment

Status: prepared, not deployed or authorized for physical execution.

## Reviewed command range and limits

- Reviewed schedule command remains exact six-word FC16 `0x1187/6`; no other
  register, width or function code is added.
- Reviewed experiment range: `Gdes = 0 W`, `Blo = 0 W`, `Bup = 0..400 W`
  (`Blo <= Bup`), with progressive windows `0/0/100 W`, `0/0/200 W`,
  `0/0/300 W` and `0/0/400 W`.
- Existing production evidence shows device-reported pack charge current limit
  `0x0644 = 2.66 A` (`0x010A` raw 266 × 0.01 A) and configured maximum charge
  current `0x104B = 35.0 A`. At observed battery voltage ~395–401 V, 400 W is
  approximately 1.0 A, below the 2.66 A device-reported charge current limit
  (and far below the configured 35 A limit). The unresolved BMS alarm bit 28 is
  preserved as a warning and is not treated as an established prohibition; BMS
  protection words must remain zero.
- Passive watchdog remains stored `0/0` disabled/inert; no automatic fallback is
  assumed. Delta capacitors remain connected; Labor remains untouched.

The viewer exposes the four prepared windows directly through the existing
interactive control panel selector and constrains the Bup proposal upper bound
to 400 W. Authorization scope remains explicit per-field bounds and must cover
`Gdes [0,0]`, `Blo [0,0]`, `Bup [0,400]`.

## Observation acquisition

The existing single-owner on-demand acquisition mechanism supports a bounded
control hold (maximum 900 s) that is kept continuously active across the entire
authorized experimental sequence, including transitions between charging
windows. During each ~30 s observation window the hold is not restarted; the
viewer endpoint `POST /api/v1/ems/devices/{device_id}/control/observation-acquisition`
starts it once for the sequence and stops it after restoration:

- Deadline-aware scheduling refreshes each control measurement sufficiently
  ahead of its individual freshness deadline after accounting for measured
  acquisition latency, plan duration and poll cadence. Target completion is at
  ~40% of the allowed freshness age, preserving a substantial margin.
- Operating mode `0x1110/1` uses a direct single-register read through the
  existing reviewed auxiliary definition, capability mask and serialized
  single-owner path (`step_control_mode`), independent of diagnostics plan
  queue completion.
- Optional `state` (`inverter_operating_state`) and `dc_bus_voltage` refresh on
  their 5 s deadlines with the same deadline-aware margin instead of waiting on
  adaptive deferral.
- Reviewed control diagnostics plans (`fault_status`, `bms`,
  `passive_configuration`, `passive_scheduling`, `battery_limits`) are scheduled
  by earliest deadline slack; mode is handled by the direct read above.
- Essential electrical measurements continue every electrical cycle. Metadata
  reserve is skipped only while the bounded hold is active.
- Existing freshness thresholds and electrical protections are unchanged.
- The hold expires automatically (or is explicitly stopped), and the worker
  returns to normal adaptive acquisition. No second worker or second serial
  owner is created.

## Recording and measurement resolution

Samples are recorded at ~1 s from the existing normalized/raw viewer state:
battery charging power/voltage/current/SOC/temperature, PV power, individual
inverter AC phase powers (L1/L2/L3 and total), PCC phase and total power, signed
AC LOAD total/phases, and DC bus voltage. Battery charging energy, PV energy and
grid import/export energy are calculated separately by time integration of the
recorded signed power samples; device-reported daily/total energy counters are
recorded as corroborating device evidence, not substituted for sample layers.

Existing register resolutions: PCC, inverter AC, battery power and signed LOAD
= 10 W/LSB; DC bus = 0.1 V/LSB; battery voltage = 0.1 V/LSB; battery current =
0.01 A/LSB; device daily energy counters = 0.01 kWh/LSB (total counters 0.1
kWh/LSB). Because device energy counters are coarse relative to a 30 s window,
sample-integrated energy is primary and counter changes are recorded with their
native resolution.

## Conservative measured grid-import abort criteria

Before Passive activation, capture a 10 s Self-use baseline of PCC total and
per-phase normalized powers (`baseline_total_max`, `baseline_phase_max`). Let
`baseline_import = max(0, baseline)` in W and baseline-equivalent import energy
be the time integral of `max(0, baseline_total)` over the observation window.

Abort the observation immediately and restore original schedule then Self-use
if any of the following occurs:

1. Any 1 s sample has PCC total normalized import
   `pcc_total_w > max(0, baseline_total_max) + 60 W` (6 LSB margin) or any PCC
   phase import `pcc_lN_active_power_w > max(0, baseline_phase_max_N) + 40 W`
   (4 LSB margin).
2. A 3-sample rolling mean has PCC total import
   `> max(0, baseline_total_max) + 30 W` (3 LSB) or any phase import
   `> max(0, baseline_phase_max_N) + 20 W` (2 LSB).
3. Sample-integrated grid import energy in a window exceeds baseline-equivalent
   import energy plus `0.25 Wh` (covers quantization and integration resolution
   over ~30 samples; ~30 W average for 30 s).
4. Existing preflight protection conditions fail: active/unmapped fault bits,
   BMS protection bits, stale required measurements, operating state != 2, mode
   not Passive during a window, unacceptable DC bus/battery/temperature/SOC
   conditions, or the bounded observation acquisition hold cannot maintain fresh
   required telemetry. All existing electrical protections and independent
   electrical shutdown remain in force.

## Proposed physical sequence and authorization

Prepared physical sequence (maximum 7 physical writes):

1. Activate Passive Mode `0x1110 = 3`; verify readback.
2. For each window in order `0/0/100 → 0/0/200 → 0/0/300 → 0/0/400 W`:
   select the window in the viewer, review/apply exact six-word `0x1187/6`,
   verify immediate readback, start bounded observation hold, observe ~30 s,
   record metrics/energies and abort criteria; stop hold.
3. Restore original schedule `0/0/0` while Passive remains active.
4. Restore Self-use `0x1110 = 0` in the same session and verify complete
   restoration; end session and remove authorization file.

Requested deployment authorization: update the existing Omarchy gateway
`0x1187/6` rule from `bup_max_w = 100` to `bup_max_w = 400` (all other rules,
allowlist, tokens and serial path unchanged) and restart the monitor service to
load viewer/observation changes. Requested physical authorization: short-lived
multi-scope authorization covering `0x1110/1 FC16 {0,3}` and `0x1187/6` bounds
`Gdes [0,0]`, `Blo [0,0]`, `Bup [0,400]`, `Blo <= Bup`, max `7` writes, bounded
session duration sufficient for measured on-demand acquisitions (600 s session,
authorization expiry up to 900 s), operator on site and independent electrical
shutdown ready.
