"""Authenticode-sign Windows binaries with signtool (or verify only).

Credentials come from the environment so CI secrets never touch disk longer
than one step:

    SFO_SIGN_PFX_BASE64   base64-encoded .pfx certificate (or SFO_SIGN_PFX path)
    SFO_SIGN_PASSWORD     .pfx password (omit for thumbprint signing)
    SFO_SIGN_THUMBPRINT   installed certificate thumbprint (alternative)
    SFO_TIMESTAMP_URL     RFC 3161 timestamp server (default: DigiCert)

    python scripts/sign_windows.py dist/SmartFileOrganizer/SmartFileOrganizer.exe
    python scripts/sign_windows.py --verify-only <files...>

With no credentials this warns and succeeds (unsigned build), unless
SFO_REQUIRE_SIGNING=1 (used for tag releases), in which case it fails loudly:
a release must never silently ship unsigned while claiming to be signed.
"""

from __future__ import annotations

import argparse
import base64
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_TIMESTAMP_URL = "http://timestamp.digicert.com"


class SigningError(RuntimeError):
    pass


def find_signtool() -> Path | None:
    for name in ("signtool", "signtool.exe"):
        found = shutil.which(name)
        if found:
            return Path(found)
    kits_roots = [
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "bin",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Windows Kits" / "10" / "bin",
    ]
    candidates: list[Path] = []
    for root in kits_roots:
        if root.is_dir():
            candidates.extend(sorted(root.glob("*/x64/signtool.exe"), reverse=True))
    return candidates[0] if candidates else None


def sign_command(
    signtool: Path,
    target: Path,
    *,
    pfx_path: Path | None = None,
    password: str | None = None,
    thumbprint: str | None = None,
    timestamp_url: str = DEFAULT_TIMESTAMP_URL,
) -> list[str]:
    command = [str(signtool), "sign", "/fd", "SHA256"]
    if pfx_path is not None:
        command += ["/f", str(pfx_path)]
        if password:
            command += ["/p", password]
    elif thumbprint is not None:
        command += ["/sha1", thumbprint]
    else:
        raise SigningError("Signing needs a .pfx file or a certificate thumbprint")
    command += ["/tr", timestamp_url, "/td", "SHA256", str(target)]
    return command


def verify_command(signtool: Path, target: Path) -> list[str]:
    return [str(signtool), "verify", "/pa", "/v", str(target)]


def configured_credentials() -> tuple[Path | None, str | None, str | None, bool]:
    """(pfx path or None, password, thumbprint, pfx is temporary).

    A base64 .pfx from the environment is decoded to a temp file that the
    caller must delete; it is never written into the repository.
    """
    thumbprint = os.environ.get("SFO_SIGN_THUMBPRINT") or None
    password = os.environ.get("SFO_SIGN_PASSWORD") or None
    pfx_env = os.environ.get("SFO_SIGN_PFX") or None
    if pfx_env:
        return Path(pfx_env), password, thumbprint, False
    encoded = os.environ.get("SFO_SIGN_PFX_BASE64") or ""
    if encoded.strip():
        with tempfile.NamedTemporaryFile("wb", suffix=".pfx", delete=False) as handle:
            handle.write(base64.b64decode(encoded))
        return Path(handle.name), password, thumbprint, True
    return None, password, thumbprint, False


def _run(command: list[str]) -> None:
    # Never echo the command: it contains the signing password.
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    if completed.returncode != 0:
        raise SigningError(
            f"{Path(command[0]).name} failed ({completed.returncode}):\n{completed.stdout}\n{completed.stderr}"
        )


def sign_files(
    targets: list[Path],
    *,
    verify: bool = True,
    require: bool = False,
) -> bool:
    """Sign every target. Returns True when signing actually happened."""
    pfx_path, password, thumbprint, temporary = configured_credentials()
    try:
        if pfx_path is None and thumbprint is None:
            message = "No signing credentials configured (SFO_SIGN_PFX_BASE64 / SFO_SIGN_PFX / SFO_SIGN_THUMBPRINT)"
            if require:
                raise SigningError(f"{message}; refusing to produce an unsigned release")
            print(f"WARNING: {message}; binaries remain UNSIGNED", file=sys.stderr)
            return False
        signtool = find_signtool()
        if signtool is None:
            raise SigningError("signtool.exe not found; install the Windows SDK or add it to PATH")
        timestamp_url = os.environ.get("SFO_TIMESTAMP_URL") or DEFAULT_TIMESTAMP_URL
        for target in targets:
            if not target.is_file():
                raise SigningError(f"Cannot sign missing file: {target}")
            print(f"Signing {target} ...")
            _run(
                sign_command(
                    signtool,
                    target,
                    pfx_path=pfx_path,
                    password=password,
                    thumbprint=thumbprint,
                    timestamp_url=timestamp_url,
                )
            )
            if verify:
                _run(verify_command(signtool, target))
                print(f"Verified signature on {target}")
        return True
    finally:
        if temporary and pfx_path is not None:
            pfx_path.unlink(missing_ok=True)


def verify_files(targets: list[Path]) -> None:
    signtool = find_signtool()
    if signtool is None:
        raise SigningError("signtool.exe not found; cannot verify signatures")
    for target in targets:
        _run(verify_command(signtool, target))
        print(f"Signature valid: {target}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("targets", nargs="+", type=Path)
    parser.add_argument("--verify-only", action="store_true", help="only verify signatures")
    parser.add_argument("--no-verify", action="store_true", help="skip post-sign verification")
    parser.add_argument(
        "--require-signing",
        action="store_true",
        help="fail when no credentials are configured (default when SFO_REQUIRE_SIGNING=1)",
    )
    args = parser.parse_args(argv)
    require = args.require_signing or os.environ.get("SFO_REQUIRE_SIGNING") == "1"
    try:
        if args.verify_only:
            verify_files(args.targets)
        else:
            sign_files(args.targets, verify=not args.no_verify, require=require)
    except SigningError as exc:
        print(f"Signing failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
