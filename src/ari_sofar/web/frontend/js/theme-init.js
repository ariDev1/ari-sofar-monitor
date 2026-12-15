/* Apply a stored SOFAR theme before the stylesheets paint, avoiding a flash.
   Kept as an external classic script so the service CSP needs no inline JS. */
(function () {
  try {
    var stored = window.localStorage.getItem("ari-sofar-viewer-theme");
    if (stored === "dark" || stored === "light" || stored === "instrument") {
      document.documentElement.dataset.theme = stored;
    }
  } catch (error) {
    /* Storage unavailable: the CSS dark default remains in effect. */
  }
})();
