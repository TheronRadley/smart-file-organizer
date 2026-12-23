<#
Rehearse the signed-release build with a throwaway certificate, so that every step
except the call to the real signing service is tested on each pull request.

Only for CI: it makes this machine trust the throwaway certificate for a moment.
#>
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true
if ($env:GITHUB_ACTIONS -ne "true") { throw "This changes the machine's trusted certificates; run it in CI only." }

$root = Split-Path $PSScriptRoot
$app = Join-Path $root "dist\SmartFileOrganizer\SmartFileOrganizer.exe"
$pending = Join-Path $root "build\signed-uninstaller"
$check = Join-Path $PSScriptRoot "check_signatures.ps1"
$signtool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" | Select-Object -Last 1
$certificate = New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=Signing rehearsal, not a release" `
    -CertStoreLocation Cert:\CurrentUser\My -NotAfter (Get-Date).AddDays(1)

function Test-Signature([string]$File) {
    pwsh -NoProfile -File $check -Path $File -AllowMissingTimestamp
}
function Add-Signature([string]$File) {
    & $signtool.FullName sign /q /fd SHA256 /sha1 $certificate.Thumbprint $File
}

try {
    $public = Join-Path $root "build\rehearsal.cer"
    Export-Certificate -Cert $certificate -FilePath $public | Out-Null
    Import-Certificate -FilePath $public -CertStoreLocation Cert:\LocalMachine\Root | Out-Null

    # The gate must reject an unsigned file, or passing it below would mean nothing.
    $PSNativeCommandUseErrorActionPreference = $false
    Test-Signature $app
    if ($LASTEXITCODE -eq 0) { throw "check_signatures.ps1 accepted an unsigned file" }
    $PSNativeCommandUseErrorActionPreference = $true

    Add-Signature $app
    python (Join-Path $PSScriptRoot "build_installer.py") --prepare-uninstaller $pending
    $uninstaller = (Get-ChildItem $pending -Filter "uninst*.e32").FullName
    Add-Signature $uninstaller
    python (Join-Path $PSScriptRoot "build_installer.py") --signed-uninstaller $pending
    $setup = (Get-ChildItem (Join-Path $root "dist\installer") -Filter "*-setup.exe").FullName
    Add-Signature $setup

    # Install it and look at what actually lands on the disk, including the uninstaller.
    $target = Join-Path ([IO.Path]::GetTempPath()) "sfo-signed"
    $quiet = "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"
    Start-Process $setup -ArgumentList ($quiet + "/CURRENTUSER", "/DIR=`"$target`"") -Wait
    foreach ($file in $setup, "$target\SmartFileOrganizer.exe", "$target\unins000.exe") { Test-Signature $file }
    Start-Process "$target\unins000.exe" -ArgumentList $quiet -Wait
    Write-Output "Signing rehearsal passed for the app, the uninstaller and the installer."
} finally {
    Get-ChildItem Cert:\LocalMachine\Root, Cert:\CurrentUser\My |
        Where-Object Thumbprint -eq $certificate.Thumbprint | Remove-Item
}
