"""Version and changelog rules for a release.

``prepare`` sets the version and dates the changelog on a branch. ``check`` proves
that a tag, the version and the changelog agree, and writes the release notes.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "src" / "smart_file_organizer" / "__init__.py"
CHANGELOG = ROOT / "CHANGELOG.md"
UNRELEASED = "## [Unreleased]"

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)\d+|\.dev\d+)?")
_VERSION_LINE = re.compile(r'^__version__ = "([^"]+)"$', re.MULTILINE)


class ReleaseError(ValueError):
    """The release cannot go ahead as described."""


def current_version() -> str:
    found = _VERSION_LINE.search(VERSION_FILE.read_text(encoding="utf-8"))
    if found is None:
        raise ReleaseError(f"No __version__ line in {VERSION_FILE}")
    return found[1]


def _parse(version: str) -> re.Match[str]:
    parsed = _VERSION.fullmatch(version)
    if parsed is None:
        raise ReleaseError(f"'{version}' is not a version like 1.2.3, 1.2.3rc1 or 1.2.3.dev0")
    return parsed


def is_prerelease(version: str) -> bool:
    return _parse(version)[0] != ".".join(_parse(version).groups()[:3])


def numeric_version(version: str) -> tuple[int, int, int, int]:
    """The four numbers Windows stores in file properties."""
    major, minor, patch = (int(part) for part in _parse(version).groups()[:3])
    return major, minor, patch, 0


def changelog_section(version: str, changelog: str) -> str:
    """The text under ``## [version] - date``, without the heading."""
    heading = re.compile(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", re.MULTILINE)
    found = heading.search(changelog)
    if found is None:
        raise ReleaseError(f"CHANGELOG.md has no dated section for {version}")
    following = re.search(r"^## \[", changelog[found.end() :], re.MULTILINE)
    body = changelog[found.end() : found.end() + following.start() if following else None].strip()
    if not body:
        raise ReleaseError(f"The changelog section for {version} is empty")
    return body


def prepare(version: str, *, today: str | None = None) -> None:
    if _parse(version)[0].count("dev"):
        raise ReleaseError("A .dev version is for development only; choose a release or a pre-release such as rc1")
    changelog = CHANGELOG.read_text(encoding="utf-8")
    if f"## [{version}]" in changelog:
        raise ReleaseError(f"CHANGELOG.md already describes {version}")
    if changelog.count(UNRELEASED) != 1:
        raise ReleaseError(f"CHANGELOG.md needs exactly one '{UNRELEASED}' heading")
    dated = f"{UNRELEASED}\n\n## [{version}] - {today or datetime.now(UTC).date().isoformat()}"
    changelog = changelog.replace(UNRELEASED, dated)
    changelog_section(version, changelog)  # Refuse an empty release before changing any file.
    source = VERSION_FILE.read_text(encoding="utf-8")
    VERSION_FILE.write_text(_VERSION_LINE.sub(f'__version__ = "{version}"', source), encoding="utf-8")
    CHANGELOG.write_text(changelog, encoding="utf-8")


def check(tag: str | None, *, signed: bool, notes: Path | None = None) -> dict[str, str]:
    """Validate a release. Without a tag this is a rehearsal, which only needs a valid version."""
    version = current_version()
    prerelease = is_prerelease(version)
    if tag is None:
        text = f"Rehearsal build of {version}; not a release.\n"
    else:
        if tag != f"v{version}":
            raise ReleaseError(f"Tag {tag} does not match the version in the source, {version}")
        if ".dev" in version:
            raise ReleaseError(f"{version} is a development version; run 'release.py prepare' first")
        if not signed and not prerelease:
            raise ReleaseError(
                "Code signing is not configured, and an unsigned build may only be published as a pre-release "
                "(for example 0.1.0rc1). See docs/RELEASING.md."
            )
        text = changelog_section(version, CHANGELOG.read_text(encoding="utf-8")) + "\n\n" + _verification(signed)
    if notes is not None:
        notes.write_text(text, encoding="utf-8")
    return {"version": version, "prerelease": str(prerelease).lower(), "signed": str(signed).lower()}


def _verification(signed: bool) -> str:
    signature = (
        "The installer, the app and the uninstaller carry an Authenticode signature with a timestamp."
        if signed
        else "**This pre-release has no Authenticode signature**, so Windows shows an unknown-publisher warning."
    )
    return (
        "### Verifying this download\n\n"
        f"{signature} Every file also has a build attestation that ties it to this repository and commit:\n\n"
        "```\ngh attestation verify <file> --repo TheronRadley/smart-file-organizer\n```\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_command = commands.add_parser("prepare", help="Set the version and date the changelog")
    prepare_command.add_argument("version")
    check_command = commands.add_parser("check", help="Validate the release and write its notes")
    check_command.add_argument("--tag")
    check_command.add_argument("--signed", action="store_true", help="Code signing is configured")
    check_command.add_argument("--notes", type=Path)
    options = parser.parse_args()
    try:
        if options.command == "prepare":
            prepare(options.version)
            print(f"Prepared {options.version}. Review the changes, merge them, then tag v{options.version}.")
            return 0
        values = check(options.tag or None, signed=options.signed, notes=options.notes)
    except ReleaseError as exc:
        print(f"::error::{exc}" if os.environ.get("GITHUB_ACTIONS") else f"Error: {exc}", file=sys.stderr)
        return 1
    lines = "\n".join(f"{key}={value}" for key, value in values.items())
    print(lines)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(lines + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
