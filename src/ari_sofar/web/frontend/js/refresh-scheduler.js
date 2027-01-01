// Shared visibility-aware refresh scheduling and request coordination.
// Every panel uses this coordinator instead of independent hidden polling,
// overlapping fetches or immediate reconnect loops.

const visibilityListeners = new Set();
let visibilityBound = false;

export function pageHidden() {
  return typeof document !== "undefined" &&
    document.visibilityState === "hidden";
}

function dispatchVisibility(hidden) {
  for (const listener of [...visibilityListeners]) {
    try { listener(hidden); } catch (error) { console.error(error); }
  }
}

export function onVisibilityChange(listener) {
  if (typeof document === "undefined" || typeof listener !== "function") {
    return () => {};
  }
  visibilityListeners.add(listener);
  if (!visibilityBound) {
    visibilityBound = true;
    document.addEventListener("visibilitychange", () => {
      dispatchVisibility(pageHidden());
    });
  }
  return () => visibilityListeners.delete(listener);
}

export function backoffDelayMs(attempt, {
  baseMs = 1000,
  maxMs = 30000,
  jitter = 0.25,
} = {}) {
  const exponent = Math.max(0, Math.min(6, Number(attempt) || 0));
  const ceiling = Math.min(maxMs, baseMs * (2 ** exponent));
  const spread = Math.max(0, Math.min(1, Number(jitter) || 0));
  const factor = 1 - spread + Math.random() * spread * 2;
  return Math.min(maxMs, Math.max(200, Math.round(ceiling * factor)));
}

export function createRefreshScheduler({
  intervalMs = 5000,
  refresh,
  shouldRun = () => true,
  minIntervalMs = 0,
  onHidden = null,
  onVisibleStart = null,
  onVisibleDone = null,
  immediateOnVisible = true,
} = {}) {
  let timer = null;
  let inFlight = false;
  let pending = false;
  let pendingVisible = false;
  let pendingWaiters = [];
  let controller = null;
  let lastRunAt = 0;
  let disposed = false;
  let running = false;
  let visibleReconcile = false;

  function visibleAndAllowed() {
    return !disposed && !pageHidden() && Boolean(shouldRun());
  }

  function settleWaiters(waiters, result) {
    for (const resolve of waiters) {
      try { resolve(Boolean(result)); } catch (error) { console.error(error); }
    }
  }

  async function run({force = false, fromVisible = false} = {}) {
    if (!visibleAndAllowed()) return false;
    if (inFlight) {
      pending = true;
      if (fromVisible) pendingVisible = true;
      return false;
    }
    const now = Date.now();
    if (!force && minIntervalMs > 0 && now - lastRunAt < minIntervalMs) {
      return false;
    }
    inFlight = true;
    lastRunAt = now;
    controller = new AbortController();
    const current = controller;
    try {
      await refresh({signal: current.signal, force, fromVisible});
      return true;
    } catch (error) {
      if (error?.name !== "AbortError") throw error;
      return false;
    } finally {
      if (controller === current) controller = null;
      inFlight = false;
      if (fromVisible || pendingVisible) {
        pendingVisible = false;
        if (!pageHidden() && !disposed) {
          try { onVisibleDone?.(); } catch (error) { console.error(error); }
        }
      }
      const queuedWaiters = pendingWaiters;
      pendingWaiters = [];
      if (pending && !disposed) {
        pending = false;
        if (visibleAndAllowed()) {
          queueMicrotask(async () => {
            let result = false;
            try { result = await run({force: true}); }
            catch (error) { console.error(error); }
            settleWaiters(queuedWaiters, result);
          });
        } else {
          settleWaiters(queuedWaiters, false);
        }
      } else if (queuedWaiters.length) {
        settleWaiters(queuedWaiters, true);
      }
    }
  }

  function abort() {
    pending = false;
    pendingVisible = false;
    const waiters = pendingWaiters;
    pendingWaiters = [];
    settleWaiters(waiters, false);
    if (controller) {
      const current = controller;
      controller = null;
      current.abort();
    }
  }

  function reconcile() {
    if (disposed || pageHidden()) return;
    pendingVisible = true;
    try { onVisibleStart?.(); } catch (error) { console.error(error); }
    run({force: true, fromVisible: true}).catch(() => {});
  }

  const unsubscribe = onVisibilityChange(hidden => {
    if (disposed) return;
    if (hidden) {
      abort();
      try { onHidden?.(); } catch (error) { console.error(error); }
      return;
    }
    if (immediateOnVisible) reconcile();
  });

  return {
    start() {
      if (disposed || running) return;
      running = true;
      timer = setInterval(() => {
        if (!visibleAndAllowed()) return;
        run({force: false}).catch(() => {});
      }, intervalMs);
    },
    stop() {
      running = false;
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
      abort();
    },
    destroy() {
      disposed = true;
      this.stop();
      unsubscribe?.();
    },
    trigger(options = {}) {
      const force = options.force !== false;
      if (!visibleAndAllowed()) return Promise.resolve(false);
      if (inFlight) {
        pending = true;
        return new Promise(resolve => pendingWaiters.push(resolve));
      }
      return run({force});
    },
    reconcile,
    abort,
    isInFlight: () => inFlight,
    isRunning: () => running,
    lastRunAt: () => lastRunAt,
  };
}
