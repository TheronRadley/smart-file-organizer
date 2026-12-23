# Releasing Smart File Organizer

Releases are versioned with [Semantic Versioning](https://semver.org/),
built on a Windows GitHub runner, and Authenticode-signed. A tag push cuts
the release; a manual workflow run builds the same artifacts without
publishing anything.

## One-time setup: code signing

Signing needs a commercial code-signing certificate (OV or EV) from a
certificate authority. GitHub-hosted runners cannot use a hardware token,
so export the certificate with its private key as a password-protected
`.pfx`, base64-encode it, and store it as repository secrets:

| Secret | Value |
|---|---|
| `WINDOWS_SIGN_PFX_BASE64` | Base64 of the `.pfx` file |
| `WINDOWS_SIGN_PASSWORD` | The `.pfx` password |
| `WINDOWS_SIGN_THUMBPRINT` | Optional: thumbprint of a certificate installed in the runner store, instead of a `.pfx` |
| `WINDOWS_SIGN_TIMESTAMP_URL` | Optional: RFC 3161 timestamp server (default DigiCert) |

Encode the certificate (PowerShell):

```powershell
[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx")) | Set-Clipboard
```

Tag releases **require** these secrets: `scripts/sign_windows.py` fails the
release when no credentials are configured, so a release can never ship
unsigned while claiming otherwise. Manual `workflow_dispatch` runs sign
only when the secrets exist and warn loudly when they do not.

Signing does not instantly remove Windows SmartScreen reputation warnings
for a new certificate; reputation accrues as signed downloads accumulate.
Until then users may need "More info -> Run anyway" on first launch. That
is expected certificate behaviour, not a broken build.

## Cutting a release

1. Move the finished work from `## [Unreleased]` into a new
   `## [X.Y.Z] - YYYY-MM-DD` section in `CHANGELOG.md`.
2. Bump the version in all three places (CI checks they agree):
   - `pyproject.toml` (`project.version`) - the source of truth
   - `src/smart_file_organizer/__init__.py` (`__version__`)
   - the README version badge
3. Run the full checklist:
   `python scripts/check_version.py`, `python -m pytest -q`,
   `ruff check .`, `ruff format --check .`, and the manual items in
   `docs/WINDOWS_SAFETY_CHECKLIST.md` that still need hardware.
4. Commit and merge to `main`. Wait for CI (Windows, Linux, macOS) to pass.
5. Tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`
   (a suffix like `v0.2.0-beta.1` publishes as a GitHub prerelease).
6. The Release workflow tests, builds, signs the executable, wraps it in
   the installer, signs the installer, writes `SHA256SUMS.txt`, extracts
   the changelog section as notes, and publishes a GitHub release with:
   - `SmartFileOrganizer-Setup-X.Y.Z.exe` (installer)
   - `SmartFileOrganizer-X.Y.Z-windows-portable.zip` (no-install build)
   - `SHA256SUMS.txt`

## Building locally (Windows)

```powershell
python -m pip install -r requirements.txt -r requirements-dev.txt
python scripts/build_windows.py            # exe + installer
# or, to sign locally first (needs the Windows SDK signtool):
$env:SFO_SIGN_PFX = "C:\path\to\cert.pfx"
$env:SFO_SIGN_PASSWORD = "..."
python scripts/build_windows.py --exe-only
python scripts/sign_windows.py dist\SmartFileOrganizer\SmartFileOrganizer.exe
python scripts/build_windows.py --installer-only
python scripts/sign_windows.py dist\SmartFileOrganizer-Setup-<version>.exe
```

Verify any download:

```powershell
Get-AuthenticodeSignature .\SmartFileOrganizer-Setup-X.Y.Z.exe
certutil -hashfile .\SmartFileOrganizer-Setup-X.Y.Z.exe SHA256
Select-String -Path SHA256SUMS.txt -Pattern SmartFileOrganizer-Setup
```

## Installer behaviour worth knowing

- Per-machine install under `Program Files` (the installer asks for
  administrator rights; the app itself never needs them afterwards).
- Uninstalling removes program files only. Settings, history and logs in
  `%APPDATA%\SmartFileOrganizer` are kept on purpose, so reinstalling does
  not destroy undo history.
- The application opens its data folder from Settings -> "Open data folder"
  regardless of install method, portable builds included.

## If a release goes wrong

- Before publishing: delete the tag (`git tag -d vX.Y.Z`, push the deletion)
  or simply do not tag. Nothing is public until the workflow succeeds.
- After publishing: do not edit binaries in place. Mark the GitHub release
  as a draft or delete it, fix forward with a new patch version, and tag
  that instead. Rebuilding under the same version would silently change
  checksums people may already have pinned.
