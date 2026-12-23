"""Fail loudly when the version disagrees with itself.

A release is only coherent when pyproject.toml, the package ``__version__``,
the README badge, and (for a tag push) the git tag all name the same
version. Run before building release artifacts:

    python scripts/check_version.py              # tree consistency
    python scripts/check_version.py --tag v0.1.0 # also the tag must match
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version(root: Path) -> str:
    with open(root / "pyproject.toml", "rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


def _package_version(root: Path) -> str | None:
    text = (root / "src" / "smart_file_organizer" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return match.group(1) if match else None


def _readme_version(root: Path) -> str | None:
    text = (root / "README.md").read_text(encoding="utf-8")
    match = re.search(r"img\.shields\.io/badge/Version-([0-9A-Za-z.\-+]+)-", text)
    return match.group(1) if match else None


def version_problems(root: Path, tag: str | None = None) -> list[str]:
    """All version disagreements found under ``root`` (empty list means OK)."""
    problems: list[str] = []
    pyproject = _pyproject_version(root)
    package = _package_version(root)
    if package != pyproject:
        problems.append(f"__init__.__version__ is {package!r} but pyproject.toml says {pyproject!r}")
    readme = _readme_version(root)
    if readme is None:
        problems.append("README.md has no Version badge to check")
    elif readme != pyproject:
        problems.append(f"README badge says {readme!r} but pyproject.toml says {pyproject!r}")
    if tag is not None:
        tag_version = tag[1:] if tag.startswith("v") else tag
        if tag_version != pyproject:
            problems.append(f"Tag {tag!r} does not match version {pyproject!r}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default=None, help="git tag to compare, e.g. v0.1.0")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    problems = version_problems(args.root, tag=args.tag)
    if problems:
        for problem in problems:
            print(f"Version mismatch: {problem}", file=sys.stderr)
        return 1
    print(f"Version consistent: {_pyproject_version(args.root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
