// Presentation-only persistence for the AC measurement bars.
//
// The manager never writes authoritative measurement values: it receives the
// exact latest numbers, keeps an independent visual state per device/group and
// exposes animated levels for the bars. All timing is elapsed-time based, so a
// dropped frame does not change the attack/decay characteristics.

export const DEFAULTS = Object.freeze({
  attackMs: 120,
  decayMs: 1200,
  trailMs: 2500,
  peakHoldMs: 3000,
  scaleDelayMs: 10000,
  scaleHysteresis: 0.55,
  settledEpsilon: 0.0005,
});

const MULTIPLIERS = [1, 2, 2.5, 5, 10];

export function niceStep(value, minimum, steps = MULTIPLIERS) {
  const target = Math.max(Math.abs(value), minimum || 0);
  if (!Number.isFinite(target) || target <= 0) return minimum || 1;
  const power = 10 ** Math.floor(Math.log10(target));
  for (const multiplier of steps) {
    const candidate = multiplier * power;
    if (candidate >= target - 1e-9) return candidate;
  }
  return 10 * power;
}

function approach(current, target, dtSeconds, rise, fall) {
  const tau = Math.abs(target) > Math.abs(current) ? rise : fall;
  if (tau <= 0) return target;
  return target + (current - target) * Math.exp(-dtSeconds / tau);
}

function emptyState() {
  return {
    valid: false, unavailable: true, signed: false,
    value: 0, displayPos: 0, displayNeg: 0,
    trailPos: 0, trailNeg: 0, peakPos: 0, peakNeg: 0,
    peakUntilPos: 0, peakUntilNeg: 0, lastTargetAt: 0,
    initialized: false,
  };
}

export class AcPersistence {
  constructor(options = {}) {
    this.options = {...DEFAULTS, ...options};
    this.deviceId = null;
    this.states = new Map();
    this.scales = new Map();
    this.lastStep = 0;
    this.staleSince = null;
    this.initialized = false;
  }

  key(deviceId, group, phase) {
    return `${deviceId}|${group}|${phase}`;
  }

  reset() {
    this.states.clear();
    this.scales.clear();
    this.lastStep = 0;
    this.staleSince = null;
    this.initialized = false;
  }

  setDevice(deviceId, now = 0) {
    if (this.deviceId === deviceId) return false;
    this.reset();
    this.deviceId = deviceId;
    this.initialized = true;
    this.lastStep = now;
    return true;
  }

  markStale(now = 0) {
    if (this.staleSince == null) this.staleSince = now;
  }

  markValid(now = 0) {
    if (this.staleSince == null) return false;
    const interrupted = now - this.staleSince > 5000;
    this.staleSince = null;
    if (interrupted) this.resetForResume();
    return interrupted;
  }

  resetForResume() {
    // After a significant interruption, reinitialize from the next valid
    // values instead of animating from pre-failure levels.
    this.states.clear();
    this.scales.clear();
  }

  settle(now = 0) {
    // Used when a hidden tab becomes visible: no ghost animation from an
    // unknown interval. The next update replaces targets; the display starts
    // at rest for the values currently held.
    for (const state of this.states.values()) {
      if (!state.valid) continue;
      state.displayPos = state.value > 0 ? state.value : 0;
      state.displayNeg = state.value < 0 ? -state.value : 0;
      state.trailPos = state.displayPos;
      state.trailNeg = state.displayNeg;
      state.peakPos = state.displayPos;
      state.peakNeg = state.displayNeg;
      state.peakUntilPos = state.displayPos > 0 ? now + this.options.peakHoldMs : 0;
      state.peakUntilNeg = state.displayNeg > 0 ? now + this.options.peakHoldMs : 0;
    }
    this.lastStep = now;
  }

  /**
   * Submit one frame of authoritative values.
   *
   * entries: [{group, phase, value, signed, unit, minScale, pf}]
   * value: a finite number, or null when the measurement is unavailable.
   * Returns a Map key -> view for DOM rendering.
   */
  update(deviceId, entries, now) {
    this.setDevice(deviceId, now);
    // Start each update's elapsed-time animation from this update, not from
    // the last animation frame before an idle period.
    this.lastStep = now;
    if (this.staleSince != null) {
      // While stale, keep the last graphical state frozen; do not imply a new
      // valid acquisition. The DOM marks the section as stale.
      return this.views();
    }
    const groups = new Map();
    for (const entry of entries) {
      const key = this.key(deviceId, entry.group, entry.phase);
      let state = this.states.get(key);
      if (!state) {
        state = emptyState();
        this.states.set(key, state);
      }
      state.signed = Boolean(entry.signed);
      const value = entry.value;
      if (value == null || !Number.isFinite(value)) {
        // Unavailable values never animate toward zero and never leave a
        // misleading peak behind.
        state.valid = false;
        state.unavailable = true;
        state.value = 0;
        state.displayPos = state.displayNeg = 0;
        state.trailPos = state.trailNeg = 0;
        state.peakPos = state.peakNeg = 0;
        state.peakUntilPos = state.peakUntilNeg = 0;
        state.lastTargetAt = now;
        continue;
      }
      state.valid = true;
      state.unavailable = false;
      state.value = value;
      state.lastTargetAt = now;
      if (!state.initialized) {
        state.initialized = true;
        state.displayPos = value > 0 ? value : 0;
        state.displayNeg = value < 0 ? -value : 0;
        state.trailPos = state.displayPos;
        state.trailNeg = state.displayNeg;
        state.peakPos = state.displayPos;
        state.peakNeg = state.displayNeg;
        state.peakUntilPos = state.displayPos > 0 ? now + this.options.peakHoldMs : 0;
        state.peakUntilNeg = state.displayNeg > 0 ? now + this.options.peakHoldMs : 0;
        state.lastTargetAt = now;
      }
      if (!groups.has(entry.group))
        groups.set(entry.group, {minScale: entry.minScale || 0, pf: Boolean(entry.pf),
                                 unit: entry.unit || "", values: []});
      groups.get(entry.group).values.push(Math.abs(value));
    }
    this.refreshScales(groups, now);
    return this.views();
  }

  refreshScales(groups, now) {
    for (const [group, config] of groups) {
      let required = config.minScale || 0;
      for (const value of config.values) required = Math.max(required, value);
      const steps = config.pf ? [1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 10] : MULTIPLIERS;
      let scale = this.scales.get(group);
      if (!scale) {
        scale = {value: niceStep(required, config.minScale, steps),
                 lowSince: null, lastChange: now, unit: config.unit};
        this.scales.set(group, scale);
      }
      if (required > scale.value + 1e-9) {
        scale.value = niceStep(required, config.minScale, steps);
        scale.lowSince = null;
        scale.lastChange = now;
      } else if (required < scale.value * this.options.scaleHysteresis) {
        if (scale.lowSince == null) scale.lowSince = now;
        if (now - scale.lowSince >= this.options.scaleDelayMs) {
          const next = niceStep(Math.max(required * 1.2, config.minScale), config.minScale, steps);
          if (next < scale.value) {
            scale.value = next;
            scale.lastChange = now;
          }
          scale.lowSince = null;
        }
      } else {
        scale.lowSince = null;
      }
      scale.unit = config.unit;
    }
  }

  scaleFor(group) {
    return this.scales.get(group)?.value ?? null;
  }

  step(now) {
    if (!this.lastStep) this.lastStep = now;
    const dt = Math.max(0, (now - this.lastStep) / 1000);
    this.lastStep = now;
    if (dt === 0) return this.views();
    const {attackMs, decayMs, trailMs, peakHoldMs} = this.options;
    for (const state of this.states.values()) {
      if (!state.valid) continue;
      const targetPos = state.value > 0 ? state.value : 0;
      const targetNeg = state.value < 0 ? -state.value : 0;
      // Independent positive/negative contributions: a sign change moves the
      // instantaneous marker at once and lets the old side decay naturally.
      state.displayPos = approach(state.displayPos, targetPos, dt, attackMs / 1000, decayMs / 1000);
      state.displayNeg = approach(state.displayNeg, targetNeg, dt, attackMs / 1000, decayMs / 1000);
      state.trailPos = approach(state.trailPos, targetPos, dt, attackMs / 1000, trailMs / 1000);
      state.trailNeg = approach(state.trailNeg, targetNeg, dt, attackMs / 1000, trailMs / 1000);
      for (const side of ["Pos", "Neg"]) {
        const magnitude = side === "Pos" ? targetPos : targetNeg;
        const peakKey = `peak${side}`;
        const untilKey = `peakUntil${side}`;
        if (magnitude >= state[peakKey] - 1e-12) {
          state[peakKey] = magnitude;
          state[untilKey] = now + peakHoldMs;
        } else if (now > state[untilKey]) {
          state[peakKey] = approach(state[peakKey], magnitude, dt,
                                    decayMs / 1000, decayMs / 1000);
        }
      }
      // Snap to the exact target once within the settled tolerance so the
      // resting DOM geometry/state matches the neutral settled view.
      const settledEpsilon = this.options.settledEpsilon;
      if (Math.abs(state.displayPos - targetPos) <= settledEpsilon)
        state.displayPos = targetPos;
      if (Math.abs(state.displayNeg - targetNeg) <= settledEpsilon)
        state.displayNeg = targetNeg;
      if (Math.abs(state.trailPos - targetPos) <= settledEpsilon)
        state.trailPos = targetPos;
      if (Math.abs(state.trailNeg - targetNeg) <= settledEpsilon)
        state.trailNeg = targetNeg;
      if (Math.abs(state.peakPos - targetPos) <= settledEpsilon)
        state.peakPos = targetPos;
      if (Math.abs(state.peakNeg - targetNeg) <= settledEpsilon)
        state.peakNeg = targetNeg;
    }
    return this.views();
  }

  settled(now) {
    const eps = this.options.settledEpsilon;
    for (const state of this.states.values()) {
      if (!state.valid) continue;
      const targetPos = state.value > 0 ? state.value : 0;
      const targetNeg = state.value < 0 ? -state.value : 0;
      if (Math.abs(state.displayPos - targetPos) > eps ||
          Math.abs(state.displayNeg - targetNeg) > eps ||
          Math.abs(state.trailPos - targetPos) > eps ||
          Math.abs(state.trailNeg - targetNeg) > eps) return false;
      if (state.peakPos > targetPos + eps) return false;
      if (state.peakNeg > targetNeg + eps) return false;
    }
    return true;
  }

  views() {
    const result = new Map();
    for (const [key, state] of this.states) {
      const group = key.split("|").slice(1, -1).join("|");
      const scale = this.scaleFor(group);
      result.set(key, {
        ...state,
        scale,
        pctPos: scale ? Math.min(100, state.displayPos / scale * (state.signed ? 50 : 100)) : 0,
        pctNeg: scale ? Math.min(100, state.displayNeg / scale * 50) : 0,
        trailPctPos: scale ? Math.min(100, state.trailPos / scale * (state.signed ? 50 : 100)) : 0,
        trailPctNeg: scale ? Math.min(100, state.trailNeg / scale * 50) : 0,
        instPct: scale ? Math.min(100, Math.abs(state.value) / scale * (state.signed ? 50 : 100)) : 0,
        peakPctPos: scale ? Math.min(100, state.peakPos / scale * (state.signed ? 50 : 100)) : 0,
        peakPctNeg: scale ? Math.min(100, state.peakNeg / scale * 50) : 0,
        overRange: scale ? Math.abs(state.value) > scale * 1.0001 : false,
      });
    }
    return result;
  }
}
