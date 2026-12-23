"""Installer, signing and release plumbing (scripts/, packaging/, workflows/)."""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, relative: str) -> ModuleType:
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_windows = _load("sfo_build_windows", "scripts/build_windows.py")
sign_windows = _load("sfo_sign_windows", "scripts/sign_windows.py")
check_version = _load("sfo_check_version", "scripts/check_version.py")
make_checksums = _load("sfo_make_checksums", "scripts/make_checksums.py")
release_notes = _load("sfo_release_notes", "scripts/release_notes.py")


def test_version_is_consistent_everywhere() -> None:
    assert check_version.version_problems(ROOT) == []
    version = build_windows.get_version(ROOT)
    assert build_windows.validate_version(version) == version
    tag = f"v{version}"
    assert check_version.version_problems(ROOT, tag=tag) == []
    problems = check_version.version_problems(ROOT, tag="v9.9.9")
    assert any("does not match" in problem for problem in problems)


def test_version_tuple_and_info() -> None:
    assert build_windows.version_tuple("0.1.0") == (0, 1, 0, 0)
    assert build_windows.version_tuple("1.2.3-beta.1") == (1, 2, 3, 0)
    assert build_windows.version_tuple("2.0") == (2, 0, 0, 0)
    text = build_windows.version_info_text("0.1.0")
    assert "filevers=(0, 1, 0, 0)" in text
    assert "'FileVersion', '0.1.0'" in text
    with pytest.raises(ValueError):
        build_windows.validate_version("not-a-version")


def test_pyinstaller_command_shape(tmp_path: Path) -> None:
    command = build_windows.pyinstaller_command(ROOT, tmp_path / "version_info.txt", tmp_path / "dist")
    assert "--windowed" in command and "--onedir" in command
    assert "--collect-all" in command and "customtkinter" in command
    assert str(ROOT / "app.py") in command
    assert str(ROOT / "assets" / "app.ico") in command


def test_find_iscc_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "ISCC.exe"
    fake.write_text("fake")
    monkeypatch.setenv("SFO_ISCC", str(fake))
    assert build_windows.find_iscc() == fake


def test_installer_command_passes_version_and_dirs() -> None:
    command = build_windows.installer_command(Path("ISCC.exe"), ROOT, "0.1.0", ROOT / "dist")
    assert "/DAppVersion=0.1.0" in command
    assert any(part.endswith("SmartFileOrganizer.iss") for part in command)
    assert any("SmartFileOrganizer" in part and "SourceDir" in part for part in command)


def test_inno_script_keeps_appdata_and_stable_id() -> None:
    script = (ROOT / "packaging" / "SmartFileOrganizer.iss").read_text(encoding="utf-8")
    assert "AppId={{63350AC9-90FC-455E-9F1C-701A895DB9EE}" in script
    assert "OutputBaseFilename=SmartFileOrganizer-Setup-{#AppVersion}" in script
    assert "ArchitecturesAllowed=x64compatible" in script
    assert "SetupIconFile=..\\assets\\app.ico" in script
    # Uninstall must never delete the user's history/settings under AppData.
    assert "{userappdata}" not in script
    assert "{localappdata}" not in script
    assert "[UninstallDelete]" not in script


def test_app_icon_is_committed_and_valid() -> None:
    icon = ROOT / "assets" / "app.ico"
    assert icon.is_file() and icon.stat().st_size > 10_000
    assert icon.read_bytes()[:4] == b"\x00\x00\x01\x00"  # ICO magic


def test_sign_command_shape(tmp_path: Path) -> None:
    target = tmp_path / "app.exe"
    command = sign_windows.sign_command(
        Path("signtool.exe"), target, pfx_path=tmp_path / "cert.pfx", password="pw", timestamp_url="http://ts.example"
    )
    assert command[1] == "sign"
    assert "/fd" in command and "SHA256" in command
    assert "/tr" in command and "http://ts.example" in command
    assert str(target) in command
    verify = sign_windows.verify_command(Path("signtool.exe"), target)
    assert verify[1:4] == ["verify", "/pa", "/v"]
    with pytest.raises(sign_windows.SigningError):
        sign_windows.sign_command(Path("signtool.exe"), target)


def test_signing_without_credentials_warns_or_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SFO_SIGN_PFX_BASE64", "SFO_SIGN_PFX", "SFO_SIGN_THUMBPRINT", "SFO_SIGN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    target = tmp_path / "app.exe"
    target.write_bytes(b"exe")
    assert sign_windows.sign_files([target], require=False) is False
    with pytest.raises(sign_windows.SigningError, match="unsigned release"):
        sign_windows.sign_files([target], require=True)


def test_checksums_match_hashlib(tmp_path: Path) -> None:
    first = tmp_path / "a.exe"
    second = tmp_path / "b.zip"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    output = make_checksums.write_checksums([first, second], tmp_path / "SHA256SUMS.txt")
    lines = output.read_text(encoding="utf-8").strip().splitlines()
    assert lines[0] == f"{hashlib.sha256(b'one').hexdigest()}  a.exe"
    assert lines[1] == f"{hashlib.sha256(b'two').hexdigest()}  b.zip"


def test_release_notes_extraction() -> None:
    changelog = "# Changelog\n\n## [1.2.0] - 2026-01-02\n\n### Added\n- Thing.\n\n## [1.1.0] - 2025-01-01\n\nOld.\n"
    section = release_notes.extract_section(changelog, "1.2.0")
    assert section is not None and "- Thing." in section and "Old." not in section
    assert release_notes.extract_section(changelog, "9.9.9") is None
    notes = release_notes.build_notes(ROOT, "9.9.9")
    assert "9.9.9" in notes  # factual placeholder, never a crash


def test_release_workflow_signs_before_checksumming_and_requires_it_for_tags() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "scripts/check_version.py" in workflow
    assert "--tag" in workflow
    assert "SFO_REQUIRE_SIGNING" in workflow and "github.ref_type == 'tag'" in workflow
    assert "scripts/build_windows.py --exe-only" in workflow
    assert "scripts/sign_windows.py" in workflow
    assert "scripts/build_windows.py --installer-only" in workflow
    sign_index = workflow.index("Sign installer")
    checksum_index = workflow.index("make_checksums.py")
    assert sign_index < checksum_index, "checksums must describe the signed bytes"
    assert "gh release create" in workflow
    assert "SHA256SUMS.txt" in workflow


def test_build_workflow_builds_installer_too() -> None:
    workflow = (ROOT / ".github" / "workflows" / "build-windows.yml").read_text(encoding="utf-8")
    assert "--exe-only" in workflow
    assert "--installer-only" in workflow
    assert "SmartFileOrganizer-Setup-*.exe" in workflow


@pytest.mark.parametrize("workflow_name", ["build-windows.yml", "release.yml"])
def test_workflows_are_valid_yaml(workflow_name: str) -> None:
    yaml = pytest.importorskip("yaml")
    parsed = yaml.safe_load((ROOT / ".github" / "workflows" / workflow_name).read_text(encoding="utf-8"))
    assert parsed["name"]
    assert "jobs" in parsed
