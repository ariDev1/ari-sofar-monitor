# Emonio Viewer design compatibility — v0.2.1 baseline, v0.3.0 research additions

**v0.3.0 research additions:** SETTINGS and ENERGY use the existing right-side native-JavaScript utility drawer and dark instrumentation typography; the accepted phase/PV/battery chart grid is unchanged. Read-only data retrieval is explicit, and the settings comparison remains neutral when definition/firmware semantics are unverified. Serial identifiers are withheld from the DEVICE/SETTINGS views even though they remain in local evidence. No new external assets or reference code were copied. Synthetic browser regressions and private checks at 1366×768 and 1920×1080 showed no page errors; formal visual acceptance of the v0.3.0 milestone is still pending.

Pinned reference: `ari-emonio-viewer` commit `a0c19118f5a83fb61c559c1470b6aeb0950f058e` (v0.4.14 Candidate). A separate, unmodified checkout was inspected, including `frontend/index.html`, the listed CSS and JS modules, backend aiohttp/WebSocket sources, launcher, tests, README, LICENSE and `ari-emonio-viewer_v047.png`. The reference `AGENTS.md` does not exist.

**Licensing boundary:** the reference is under the *ARI Emonio Viewer Source-Available License 1.0*, which withholds company-use permission without a commercial license. No CSS, JavaScript, HTML, screenshot or backend implementation was copied into this repository. The exact design-token values were supplied by the SOFAR project brief. All SOFAR components were implemented independently. Obtain licensing advice/permission before reusing reference code or deploying derivative work on behalf of a separate company.

| Reference concept | SOFAR adaptation |
|---|---|
| Compact status bar / target strip | Fixed-config inverter selector; no user-supplied device connection or network discovery |
| Four compact phase measurement panels | L1/L2/L3/independent TOTAL with visibly separate inverter AC and PCC quantities and separately labeled calculations |
| P/Q scientific quadrant | Measured P/Q at selected electrical location; no inferred Q or P-flow direction; shared axis scale |
| Discrete SVG history / sample inspector | Database-backed bounded pages of exact measurement rows, block timestamps and raw words; UTC, signed axes, keyboard inspection |
| Right-hand utility drawers | DIAG, RAW, EXPORT, CATALOGUE and device experiment metadata; no CT, SCOPE, recording control or register scan |
| Dark tokens / monospace alignment | User-specified ARI tokens, three-pixel panels, two-pixel controls, six-pixel layout gaps, compact uppercase labels |

**Directly reused source components:** none. **Justified differences:** no waveform SCOPE (SOFAR has no waveform evidence), no CT/Telnet controls, no Emonio network discovery, no acquisition lifecycle button in the browser, and PV is described as *interface* power rather than solar production. Electrical color semantics now follow the published ARI Electrical Visualization Standard (Emonio v0.4.33) and the SOFAR boundary-specific implementation in [electrical-visualization](electrical-visualization.md): red/green active-power direction is applied only at verified measurement boundaries, while unvalidated boundaries remain neutral with explicit qualification; stored/displayed arithmetic signs are unchanged.

Visual screenshots were captured from headless Chromium at identical viewport dimensions for both projects:

| Viewport | Emonio reference (static preview; no physical acquisition) | SOFAR (explicitly synthetic offline preview) |
|---|---|---|
| 1920 × 1080 | `/tmp/opencode/emonio-reference-1920x1080.png` | `/tmp/opencode/sofar-v020-final-synthetic-1920x1080.png` |
| 1366 × 768 | `/tmp/opencode/emonio-reference-1366x768.png` | `/tmp/opencode/sofar-v020-final-synthetic-1366x768.png` |

The Emonio reference static preview has no backend and shows a startup error, so it is **only a layout/typography comparison**, not an operational comparison. Screenshots are local and untracked; synthetic SOFAR samples are clearly labeled SYNTHETIC. At 1366 × 768 the SOFAR page scrolls to retain all four phase, PV/battery, quadrant, history and inspector regions; it does not clip evidence. At 1920 × 1080 the complete workspace fits the viewport with internal inspector scrolling for its full provenance list. The inspector remains compact but uses a vertical provenance list rather than Emonio's four-phase aggregate, because SOFAR raw blocks are independently timestamped.

**Remaining visual limitations:** the CSS/JS are original implementations rather than licensed copies and are not pixel-identical. Dense adjacent points can overlap visually; keyboard navigation resolves every exact stored sample. Browser tests cover responsive rendering, signed values, raw unmapped words, device switching, pause, and multiple tabs without starting workers.

## v0.2.1 refinement (same accepted layout)

The pinned reference's `frontend/css/history.css`, `phase-panels.css`, `quadrant.css`, `frontend/js/history.js`, `measurements.js`, `quadrant.js` and `index.html` were reviewed again for compact controls, four phase identity colors and sample-inspector structure. The implementation is **independent**: no reference code/assets were copied. The SOFAR history now uses AC/PV/BATTERY group controls, INVERTER AC/PCC location, P/Q/U/I/S/PF/f buttons, four independent phase-visibility checkboxes and short time windows. Calculated values remain explicitly labeled; unsupported PCC electrical quantities are disabled, not inferred. The plot overlays discrete measured samples and same-block calculated points with phase colors unchanged at sign crossings. The inspector has a compact phase/cycle summary and expandable original evidence. The four-quadrant plot retains exact endpoints with arrowheads and displaced labels for overlaps.

Synthetic offline screenshots, expressly **not physical evidence**: `/tmp/opencode/sofar-v021-synthetic-1920x1080.png` and `/tmp/opencode/sofar-v021-synthetic-1366x768.png`. Live private screenshots (untracked): `/tmp/opencode/sofar-v021-live-inverter_home-1366x768.png`, `/tmp/opencode/sofar-v021-live-inverter_lab-1366x768.png`, `/tmp/opencode/sofar-v021-live-home-1920x1080.png`. The 1920 × 1080 layout remains a single viewport; at 1366 × 768 the page scrolls to retain all evidence. Compared to v0.2.0 screenshots above, the four phase/PV/battery panel arrangement remains unchanged; compact history controls take one additional line at narrow width and the inspector uses considerably less default vertical space. Dense dots may still coincide at screen resolution; arrow navigation and exact IDs remain authoritative.
