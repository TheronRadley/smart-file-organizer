"""Release rules: the tag, version and changelog must agree, and unsigned stable releases are refused."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

import smart_file_organizer
from smart_file_organizer.core.instance import RUNNING_MUTEX_NAME

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("release_script", ROOT / "scripts" / "release.py")
assert _SPEC is not None and _SPEC.loader is not None
release = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release)

CHANGELOG = "# Changelog\n\n## [Unreleased]\n\n### Added\n- New things.\n\n## [0.0.9] - 2026-01-01\n\n- Old things.\n"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "__init__.py").write_text('"""App."""\n__version__ = "0.1.0.dev0"\n', encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    monkeypatch.setattr(release, "VERSION_FILE", tmp_path / "__init__.py")
    monkeypatch.setattr(release, "CHANGELOG", tmp_path / "CHANGELOG.md")
    return tmp_path


def test_prepare_then_check_produces_the_notes_of_that_version_only(project: Path) -> None:
    release.prepare("0.1.0", today="2026-12-23")
    changelog = (project / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [Unreleased]\n\n## [0.1.0] - 2026-12-23\n\n### Added" in changelog
    values = release.check("v0.1.0", signed=True, notes=project / "notes.md")
    assert values == {"version": "0.1.0", "prerelease": "false", "signed": "true"}
    notes = (project / "notes.md").read_text(encoding="utf-8")
    assert "New things" in notes and "Old things" not in notes and "gh attestation verify" in notes


def test_unsigned_builds_may_only_be_prereleases_and_must_say_so(project: Path) -> None:
    release.prepare("0.1.0rc1", today="2026-12-23")
    assert release.check("v0.1.0rc1", signed=False, notes=project / "notes.md")["prerelease"] == "true"
    assert "no Authenticode signature" in (project / "notes.md").read_text(encoding="utf-8")
    (project / "__init__.py").write_text('__version__ = "0.0.9"\n', encoding="utf-8")
    with pytest.raises(release.ReleaseError, match="signing is not configured"):
        release.check("v0.0.9", signed=False)


@pytest.mark.parametrize("tag", ["v0.2.0", "0.1.0", "v0.1.0.dev0"])
def test_mismatched_or_development_tags_are_refused(project: Path, tag: str) -> None:
    with pytest.raises(release.ReleaseError):
        release.check(tag, signed=True)


def test_an_undocumented_version_is_refused(project: Path) -> None:
    (project / "__init__.py").write_text('__version__ = "0.3.0"\n', encoding="utf-8")
    with pytest.raises(release.ReleaseError, match="no dated section"):
        release.check("v0.3.0", signed=True)


@pytest.mark.parametrize("version", ["0.1", "0.1.0-rc1", "v0.1.0", "0.1.0.dev1", "0.0.9"])
def test_prepare_refuses_unusable_versions_without_changing_files(project: Path, version: str) -> None:
    before = [(project / name).read_bytes() for name in ("__init__.py", "CHANGELOG.md")]
    with pytest.raises(release.ReleaseError):
        release.prepare(version)
    assert before == [(project / name).read_bytes() for name in ("__init__.py", "CHANGELOG.md")]


def test_prepare_refuses_an_empty_release(project: Path) -> None:
    (project / "CHANGELOG.md").write_text("## [Unreleased]\n\n## [0.0.9] - 2026-01-01\n\n- Old.\n", encoding="utf-8")
    with pytest.raises(release.ReleaseError, match="empty"):
        release.prepare("0.1.0")


def test_real_project_files_are_consistent() -> None:
    assert release.current_version() == smart_file_organizer.__version__
    assert len(release.numeric_version(release.current_version())) == 4
    assert release.CHANGELOG.read_text(encoding="utf-8").count(release.UNRELEASED) == 1


def test_installer_watches_for_the_running_app() -> None:
    """If these drift apart, an update could replace files in the middle of a move."""
    script = (ROOT / "packaging" / "windows" / "installer.iss").read_text(encoding="utf-8")
    found = re.search(r"^AppMutex=(.+)$", script, re.MULTILINE)
    assert found is not None and found[1] == RUNNING_MUTEX_NAME
