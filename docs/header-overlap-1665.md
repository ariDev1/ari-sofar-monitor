# Pre-existing 1665 px header overlap (separate known issue)

Status: **pre-existing, confirmed on clean baseline and not caused by the
electrical-visualization implementation.** Recorded separately during focused
visual acceptance; not fixed in the presentation changes to avoid altering
unrelated layout geometry.

## Observed behavior

At approximately **1665 × 895 px** (and at widths where the utility row exceeds
the available status-bar space), the `Technical` summary inside
`.status-items` overflows its collapsed middle grid column and overlaps the
utility buttons. Pointer clicks on `[data-open="diagnostics"]` are intercepted
by `<summary>Technical</summary>`.

Measured at 1665 px with the synthetic two-device fixture:

- `.status-bar` width ~1649 px
- `.identity` column minimum 170 px
- `.utility-controls` max-content width ~1429 px (11 utility/theme/compact
  buttons)
- Remaining space for `.status-items` collapses to ~0 px; its grid contents
  overflow into the utility area
- `document.elementFromPoint()` over the Diagnostics button resolves to
  `<summary>Technical</summary>`

Relevant baseline CSS in `src/ari_sofar/web/frontend/css/layout.css`:

```css
.status-bar {
  display: grid;
  grid-template-columns: minmax(170px, .7fr) minmax(0, 4fr) auto;
}
.utility-controls { display: flex; gap: 5px; align-items: stretch; }
```

## Evidence and reproduction

- Baseline revision verified before changes:
  `f234304` on `research/external-energy-management`, clean working tree.
- Reproduced identically in an unmodified detached worktree at `f234304`:
  `test_v091_ui_browser.py::test_worker_absent_no_acquisition_poll_and_one_diagnostics_request`
  fails at the `page.locator("[data-open=diagnostics]").click()` step because
  `<summary>Technical</summary>` intercepts pointer events.
- The same failure occurs after the electrical-visualization changes; all
  other tests in `test_v091_ui_browser.py` pass (10 passed when that single
  pre-existing case is excluded).

## Scope and impact

- Presentation/interaction issue in the application header at this width.
- Does not affect acquisition, stored measurements, decoding, calculations,
  electrical visualization data, physical controls, gateway rules or
  authorization/restoration safeguards.
- Operators at wider viewports (e.g. 1920 px) or after a future targeted header
  layout remediation are unaffected.
- A separate header-layout fix (wrapping/shrinking utility controls or
  allocating minimum width to the status items column) can be reviewed on its
  own without mixing it into electrical visualization acceptance.
