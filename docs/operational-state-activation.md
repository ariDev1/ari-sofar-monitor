# Operational operating-state activation (v0.4.3b5)

Scope: prepare, but do not apply, adaptive operating-state acquisition on the
existing `sofar_hyd_g3/0.2.0` catalogue. The private configuration is not
modified by this milestone; no service restart or physical request is authorized
here.

## 1. Why the base catalogue is sufficient

`sofar_hyd_g3/0.2.0` already contains `inverter_operating_state` at
`0x0404` (U16, FC03, provisional). The explicit per-device `state_policy`
decides whether it is scheduled:

* `state_policy = "adaptive"` enables it with the conservative deadline
  scheduler.
* The base catalogue still supplies the same 52 definitions and the same
  acquisition plan for the essential AC `0x0480/62`, PV `0x0584/6` and battery
  `0x0604/6` blocks.
* No catalogue identity change is required; state measurements retain
  `catalogue_id = sofar_hyd_g3` and `catalogue_version = 0.2.0`.

Offline tests cover the base catalogue with adaptive scheduling: the AC block
remains 62 words, the state measurement stores raw `[2]` with base-catalogue
provenance, and the existing operating-transition consumer finds it without any
v03-specific lookup. The web query resolves `inverter_operating_state` by
measurement name and returns the stored catalogue identity; no consumer was
found that requires the v03 catalogue ID for state availability.

## 2. Proposed private configuration (not applied)

Add the following fields inside each existing `[[devices]]` table, preserving
all other parameters and the existing `catalogue` assignment.

ARI (`inverter_home`):

```toml
state_policy = "adaptive"
state_margin_s = 0.05
state_latency_factor = 2.0
state_max_deferrals = 5
```

Labor (`inverter_lab`):

```toml
state_policy = "adaptive"
state_margin_s = 0.10
state_latency_factor = 2.0
state_max_deferrals = 5
```

No other configuration parameter is changed. The scheduler settings are
research heuristics; `state_max_deferrals` is diagnostic only and never
overrides the latency estimate or electrical deadline.

## 3. Reversible activation procedure

Do not run until the operator explicitly authorizes activation and confirms
ownership. The acceptance experiment is already complete; this procedure is for
productive monitoring, not another experiment.

1. Stop the graphical service and verify both logger channels are free.
2. Back up the private configuration **outside the repository**, for example:

   ```sh
   umask 077
   cp config.toml "$HOME/config.toml.backup-v0.4.3b5"
   sha256sum config.toml "$HOME/config.toml.backup-v0.4.3b5"
   ```

3. Add the two device-specific blocks above with a local editor. Do not rewrite
   other fields or change the catalogue assignment.
4. Start normal monitoring and verify:
   * both devices complete AC/PV/battery cycles;
   * state measurements appear with base catalogue provenance;
   * no service/worker conflict exists;
   * state coverage and deferrals are visible in the analysis/API;
   * essential electrical coverage remains complete.
5. Preserve the backup and observe at least a longer interval before drawing
   conclusions.

### Rollback

1. Stop the service and verify channels are free.
2. Restore the backup:

   ```sh
   umask 077
   cp "$HOME/config.toml.backup-v0.4.3b5" config.toml
   sha256sum config.toml "$HOME/config.toml.backup-v0.4.3b5"
   ```

3. Start normal monitoring and verify both devices are online with the base
   schedule and no new state measurements.

No database migration, schema change, catalogue rewrite or historical evidence
change is required for rollback.

## 4. Operational observation

The existing analysis can evaluate essential electrical success, same-cycle
state observation coverage, state-response intervals, last-known age, maximum
observation gaps, overruns, cadence, state-conditioned measurements and metadata
interaction. Intentional adaptive deferrals are **not persisted**; in historical
evidence they remain indistinguishable from other non-requested cycles unless
runtime diagnostics were captured. This limitation is accepted rather than
fixed with a schema migration.

## 5. Visualization preparation

Compact future additions only: a same-cycle state chip and age in the existing
Device/AC details, and an optional history channel when stored measurements are
available. A DC-bus value must not be shown as live unless a same-cycle
measurement exists. No UI redesign is implemented here.
