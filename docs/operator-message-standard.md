# Operator message presentation standard

Status: **implemented in the Viewer frontend, verified with focused synthetic
browser tests and deployed in Viewer revision
`27649a6f22b384997383c4930faae264b1dcc325`** (deployment
`20261231T161634Z-27649a6f22b3-7c918632c0b9-dd92c0`), with the
operator-interface milestone deployment `09f65fb` preserved for rollback. See
[deployed component revisions](deployment-revisions.md). This document is the
authoritative presentation standard for Control messages and shared Viewer
message surfaces. It changes presentation only; safety gates, authorization,
command verification, restoration rules and warning conditions remain unchanged.

## Semantic severities

Classify a message by its actual meaning and authoritative state, never by the
originating component, text pattern or color alone. The same severity must look
the same everywhere.

| Severity | Meaning | Presentation |
|---|---|---|
| **Information** | Neutral context, unchanged state, user cancellation, already-current values or instructions with no active problem | Ordinary neutral text (`--muted` / neutral foreground), no colored border, transparent background |
| **Success** | Confirmed successful outcome after authoritative verification/readback (for example `applied and verified`, `restored and verified`, saved profile, verified transfer) | Green text (`--good`) with a green **left** border only; no full border or tinted background |
| **Pending** | Work in progress, a draft not yet applied, preview loading or a waiting state | Orange text (`--warning`), no colored border, transparent background |
| **Warning** | Active operational condition requiring attention or caution (for example provisional quality, unconfirmed regulation, restore deferred, expiry approaching) | Orange text (`--warning`), **full** orange border, subtle orange background (`--warn-soft`) |
| **Error / Blocked** | Refusal, validation failure, blocked action, communication loss, failed/unverified outcome or critical fault/recovery condition | Red text (`--danger`), **full** red border, subtle red background (`--danger-soft`) |

Use theme tokens only (`--good`, `--warning`, `--danger`, `--muted`,
`--warn-soft`, `--danger-soft`, standard surfaces). Do not introduce hard-coded
colors; the standard must work in Dark, Light and Instrument themes.

## Shared implementation

The shared semantic rules live in `web/frontend/css/control.css` and cover the
consolidated message surfaces:

* `.control-note`
* `.control-message`
* `.unified-feedback`
* `.operator-action-message`
* `.operator-pending`
* `.operator-warning-item`
* `.control-warning-banner`
* `.control-breach`
* `.control-critical-alert`
* `.control-transfer-success`
* `.control-transfer-error`
* `.operator-authority-note`
* `.ui-message`

`ems-controller.js` exports `normalizeMessageSeverity()` and
`applyMessageSeverity()`. They map explicit tones (`good` → success, `danger` →
error, etc.) to `data-severity="info|success|pending|warning|error"` and
preserve a compatible `data-tone` value. `inverter-control.js` uses the same
helpers and tracks the explicit severity of `#control-message` with
`setControlMessage(text, severity)`; direct neutral messages default to
information.

Component styles must not redefine semantic colors or borders. Component CSS
may only supply layout, typography, spacing, wrapping and compact sizing.

## Live operational warnings versus historical feedback

Keep these two concepts visually and structurally distinct:

* **Live operational warnings** are rendered from current authoritative state in
  `#operator-active-warnings` (`operator-warning-item`, `data-live-warning`) and
  in critical/warning surfaces (`#control-critical-alerts`,
  `#control-warning-banner`, `#control-grid-breach`). Each render replaces the
  live warning list from authoritative state; when authoritative verification
  confirms resolution, the obsolete warning disappears. Critical/fault,
  recovery, unresolved-write and communication-loss warnings remain visible
  until their authoritative state resolves them.
* **Historical command feedback** is rendered in `#control-message` or
  `#unified-feedback` (or the EMS transfer modal) and records the latest command
  outcome or user cancellation. It is not an active warning and must not clear
  live warnings, hide critical warnings or duplicate a warning as a second
  message. Refreshing or resolving a live warning does not erase historical
  command feedback.

Historical events, audit evidence and warning/recovery history remain in the
existing System Log/audit stores; UI warning cleanup must never delete or
rewrite those records.

Preserve expandable technical details (`.operator-warning-detail`, modal
technical details and transfer evidence details). Keep messages compact and
readable: warning/error boxes use a subtle background and full border, success
uses only a left accent border, pending and information use no colored border,
and duplicate messages must not be added for the same state.

## Verification

Focused browser coverage in
`tests/test_operator_interface_simplification_browser.py` verifies:

* each severity's text color, border and background using computed CSS in both
  Dark and Light themes;
* pending drafts and verified success outcomes;
* authoritative resolution of live warnings while historical command feedback
  remains separate;
* retained critical/blocked warnings, expandable warning details, no duplicate
  warning entries and information-level cancellation.
