"""Extract one version's section from CHANGELOG.md as release notes.

    python scripts/release_notes.py --version 0.1.0 --output release-notes.md

Expects Keep-a-Changelog headings shaped like ``## [0.1.0] - 2026-10-26``.
When no section exists the script still succeeds with a short factual
placeholder, so a release is never blocked by notes formatting; CI logs a
warning in that case.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def extract_section(changelog: str, version: str) -> str | None:
    lines = changelog.splitlines()
    heading = re.compile(rf"^##\s*\[{re.escape(version)}\]\s*(?:-\s*.*)?$")
    start: int | None = None
    for index, line in enumerate(lines):
        if heading.match(line.strip()):
            start = index + 1
            break
    if start is None:
        return None
    body: list[str] = []
    for line in lines[start:]:
        if re.match(r"^##\s*\[", line):
            break
        body.append(line)
    text = "\n".join(body).strip()
    return text or None


def build_notes(root: Path, version: str) -> str:
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    section = extract_section(changelog, version)
    if section is None:
        section = (
            f"Smart File Organizer {version}.\n\n"
            "See CHANGELOG.md in the repository for details, and docs/SAFETY.md "
            "for exactly what this release guarantees."
        )
    header = (
        f"# Smart File Organizer {version}\n\n"
        "Safe, previewable file organization for Windows: scan, preview, then move "
        "with identity checks, full history, and guarded undo. Nothing is overwritten.\n\n"
    )
    footer = (
        "\n\n---\n"
        "Verify your download with SHA256SUMS.txt (see RELEASING.md). "
        "Report safety issues privately via GitHub security advisories, not public issues."
    )
    return header + section + footer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, default=Path("release-notes.md"))
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    notes = build_notes(args.root, args.version)
    args.output.write_text(notes, encoding="utf-8")
    print(f"Wrote {args.output} for version {args.version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
