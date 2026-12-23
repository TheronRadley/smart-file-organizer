# Releasing

A release is made by pushing a tag. `.github/workflows/release.yml` then tests, builds, signs,
installs and publishes it. Nothing is built or signed on a personal machine.

| Rule | Enforced by |
| --- | --- |
| The version is defined once, in `src/smart_file_organizer/__init__.py` | the app, the package, the executable and the installer all read it |
| The tag is `v` plus exactly that version, on a commit in `main` | `release.py check` and the *preflight* job |
| `CHANGELOG.md` has a dated section for the version, which becomes the release notes | `release.py check` |
| A final version (`0.1.0`) must be signed. An unsigned build can only be a pre-release (`0.1.0rc1`), and its notes say so | `release.py check` |
| The app, the uninstaller and the installer have valid, timestamped signatures | `check_signatures.ps1` |
| The finished installer installs, runs, updates and uninstalls | `smoke_installer_windows.py` |

Versions follow [Semantic Versioning](https://semver.org/), with Python's spelling for
pre-releases: `0.1.0rc1`, not `0.1.0-rc.1`. Between releases the source carries a `.dev0` version,
which cannot be released.

## Making a release

1. On a branch, set the version and date the changelog:

   ```powershell
   python scripts/release.py prepare 0.1.0rc1
   ```

2. Read the diff and update the version badge in `README.md`. Open a pull request. The **Windows
   build** workflow posts the [safety checklist](WINDOWS_SAFETY_CHECKLIST.md) record as a comment:
   every row must say *Passed*. Do the manual part of the checklist, then merge.
3. Tag the merge commit and push the tag:

   ```powershell
   git switch main; git pull
   git tag -a v0.1.0rc1 -m "Smart File Organizer 0.1.0rc1"
   git push origin v0.1.0rc1
   ```

4. Follow the **Release** workflow. It publishes the installer, a portable ZIP and
   `SHA256SUMS.txt`, each with a build attestation.
5. On a branch, set the version to the next `.dev0` and merge that.

If the workflow fails before *publish*, nothing was released. Fix the cause on `main`, delete the
tag (`git push --delete origin v0.1.0rc1; git tag -d v0.1.0rc1`) and tag again. Never move a tag that
has been published: people may already have the files. Release a new version instead.

## Turning on code signing

Without a signature, Windows shows an unknown-publisher warning, and company policies may block the
app. Certificate authorities only issue code-signing certificates after checking who you are, and
the private key has to stay in certified hardware, so it cannot be a file in the repository or in
GitHub's secrets. The realistic options (checked in December 2026; confirm before paying):

| Option | Who can get it | Work needed here |
| --- | --- | --- |
| **Azure Artifact Signing** (paid subscription) | Organizations in the US, Canada, the EU, the UK and some other countries. Individuals only in the US and Canada | None: the workflow already supports it |
| **A cloud certificate from a certificate authority**, such as Certum SimplySign (paid per year) | Individuals and organizations | Replace the signing steps in `release.yml` |
| **SignPath Foundation** (free) | Projects with an OSI-approved license. This project's [license](../LICENSE) is not one | Not available |

A valid signature shows who published the file. It does not remove the SmartScreen prompt right away:
that also depends on the reputation Windows builds up as people download the app.

### Azure Artifact Signing

1. Create an Artifact Signing account, complete identity validation, and create a **Public Trust**
   certificate profile. See [Microsoft's quickstart](https://learn.microsoft.com/azure/artifact-signing/quickstart).
2. Create an app registration in Microsoft Entra ID. Give it the role **Artifact Signing
   Certificate Profile Signer** on that profile.
3. Add a federated credential to it for GitHub Actions, with this repository and the environment
   `release`. GitHub then signs in without any stored password.
4. In the repository settings, create the environment `release`. Adding yourself as a required
   reviewer means nothing is signed without your approval.
5. Add these as **repository** variables (not environment variables, which the first job cannot see).
   None of them is a secret:

   | Variable | Value |
   | --- | --- |
   | `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` | From the app registration and subscription |
   | `AZURE_SIGNING_ENDPOINT` | The account's endpoint, such as `https://weu.codesigning.azure.net` |
   | `AZURE_SIGNING_ACCOUNT` | The Artifact Signing account name. Setting it turns signing on |
   | `AZURE_SIGNING_PROFILE` | The certificate profile name |

6. Make a pre-release first. A signed pre-release uses the same steps as a signed final version.

The certificates last only days, so every signature gets a timestamp, which keeps it valid afterwards.
The uninstaller sits inside the installer, so the installer is built twice: once to extract the
uninstaller for signing, and once with the signed copy.

Every pull request rehearses this sequence with a throwaway certificate
(`scripts/rehearse_signing.ps1`). Only the calls to Azure themselves are untested until the first
signed release.

### Another provider

Replace the *Sign in to Azure* and *Sign …* steps in `release.yml` with the provider's tool, and `SIGN`
with a condition for that provider. For a certificate in the Windows certificate store, the command is:

```powershell
signtool sign /sha1 <thumbprint> /fd SHA256 /tr <provider's timestamp URL> /td SHA256 <file>
```

Keep the order (app, uninstaller, installer) and the *Require valid signatures* step.

## Building the installer locally

On Windows, with [Inno Setup 6](https://jrsoftware.org/isinfo.php) installed:

```powershell
python scripts/build_windows.py
python scripts/build_installer.py
python scripts/smoke_installer_windows.py
```

The last command installs, updates and uninstalls the app for your user. It refuses to start if Smart
File Organizer is already installed, so it cannot remove a copy you use.

Never change `AppId` in `packaging/windows/installer.iss`. An update finds the installed copy by it.
