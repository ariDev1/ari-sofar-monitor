"""Browser-test helpers for the permanent compact Viewer navigation."""
from __future__ import annotations


DRAWER_GROUPS = {
    "diagnostics": "monitoring",
    "energy-counters": "monitoring",
    "meter": "monitoring",
    "raw": "tools",
    "export": "tools",
}


def open_drawer(page, name, *, timeout=10000):
    """Click a utility control, opening its compact group or Log header first."""
    if name == "activity" and not page.locator("#system-log-panel").is_visible():
        page.locator("#system-log-open").click()
        page.locator("#system-log-panel").wait_for(state="visible", timeout=timeout)
    group = DRAWER_GROUPS.get(name)
    target = page.locator(f'[data-open="{name}"]').first
    if group and not target.is_visible():
        page.locator(f'[popovertarget="console-{group}"]').click()
        page.locator(f"#console-{group}").wait_for(state="visible", timeout=timeout)
    target.click()
