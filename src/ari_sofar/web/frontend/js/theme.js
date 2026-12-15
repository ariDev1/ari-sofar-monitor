// Presentation-only theme switcher matching the ARI Emonio Viewer themes.
// Theme state is local to this browser; it never touches acquisition or data.
export const THEME_STORAGE_KEY = "ari-sofar-viewer-theme";
export const THEMES = Object.freeze(["dark", "light", "instrument"]);
const LABELS = Object.freeze({
  dark: "DARK", light: "LIGHT", instrument: "INSTRUMENT",
});
const handlers = new Set();
let lastNotified = null;
let observer = null;

function readStoredTheme() {
  try {
    const stored = localStorage.getItem(THEME_STORAGE_KEY);
    if (THEMES.includes(stored)) return stored;
  } catch (error) {
    /* Storage unavailable: fall through to the default theme. */
  }
  return THEMES[0];
}

export function currentTheme() {
  return readStoredTheme();
}

export function nextTheme(theme) {
  const index = THEMES.indexOf(theme);
  return THEMES[(index < 0 ? 0 : index + 1) % THEMES.length];
}

export function onThemeChange(handler) {
  if (typeof handler !== "function") return () => {};
  handlers.add(handler);
  return () => handlers.delete(handler);
}

function notify(theme, previous) {
  for (const handler of handlers) {
    try { handler(theme, previous); }
    catch (error) { console.error("theme change handler", error); }
  }
}

function updateToggle(theme) {
  const button = document.getElementById("theme-toggle");
  if (!button) return;
  const next = nextTheme(theme);
  button.setAttribute("aria-label", `Theme: ${LABELS[theme]}. Switch to ${LABELS[next]}`);
  button.title = `Theme: ${LABELS[theme]} · Next: ${LABELS[next]}`;
  button.dataset.theme = theme;
}

export function applyTheme(theme, {persist = true} = {}) {
  const resolved = THEMES.includes(theme) ? theme : THEMES[0];
  const previous = document.documentElement.dataset.theme || null;
  if (document.documentElement.dataset.theme !== resolved)
    document.documentElement.dataset.theme = resolved;
  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, resolved);
    } catch (error) {
      /* Storage unavailable: the theme still applies for this session. */
    }
  }
  updateToggle(resolved);
  if (lastNotified !== resolved) {
    lastNotified = resolved;
    notify(resolved, previous);
  }
  return resolved;
}

export function initializeThemeToggle() {
  if (globalThis.__ariSofarThemeToggleInitialized) return;
  globalThis.__ariSofarThemeToggleInitialized = true;
  applyTheme(currentTheme());
  const button = document.getElementById("theme-toggle");
  if (button) {
    button.addEventListener("click", () => {
      applyTheme(nextTheme(document.documentElement.dataset.theme || currentTheme()));
    });
  }
  if (typeof MutationObserver !== "undefined") {
    observer = new MutationObserver(() => {
      const theme = document.documentElement.dataset.theme;
      const resolved = THEMES.includes(theme) ? theme : THEMES[0];
      if (!THEMES.includes(theme)) {
        applyTheme(resolved);
        return;
      }
      if (lastNotified !== resolved) {
        lastNotified = resolved;
        updateToggle(resolved);
        notify(resolved, null);
      }
    });
    observer.observe(document.documentElement, {
      attributes: true, attributeFilter: ["data-theme"],
    });
  }
}
