#!/usr/bin/env python3
"""Check relative links in active repository documentation.

Historical CHANGELOG entries may point at release reports intentionally kept
only in Git history, so CHANGELOG.md is excluded. No network access.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")


def markdown_files() -> list[Path]:
    files = [ROOT / "AGENTS.md", ROOT / "README.md"]
    for directory in ("docs", "research"):
        files.extend(sorted((ROOT / directory).rglob("*.md")))
    return [path for path in files if path.exists()]


def main() -> int:
    broken: list[str] = []
    checked = 0
    for path in markdown_files():
        text = path.read_text(encoding="utf-8")
        for match in LINK.finditer(text):
            checked += 1
            target = match.group(1).strip("<>")
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target = target.split("#", 1)[0]
            if not target:
                continue
            resolved = (path.parent / target.replace("%20", " ")).resolve()
            if not resolved.exists():
                broken.append(f"{path.relative_to(ROOT)}: {match.group(1)}")
    if broken:
        print("Broken relative documentation links:", file=sys.stderr)
        for item in broken:
            print(f"  {item}", file=sys.stderr)
        return 1
    print(f"Documentation links ok ({len(markdown_files())} files, {checked} links).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
