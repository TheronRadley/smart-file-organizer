<#
Fail unless every given file has a valid Authenticode signature with a timestamp.
A timestamp keeps a signature valid after its certificate expires, which for
short-lived cloud certificates is only days later.
#>
param(
    [Parameter(Mandatory)][string[]]$Path,
    [switch]$AllowMissingTimestamp
)
$ErrorActionPreference = "Stop"
$problems = @()
foreach ($file in $Path) {
    $signature = Get-AuthenticodeSignature -LiteralPath (Resolve-Path -LiteralPath $file).Path
    if ($signature.Status -ne "Valid") {
        $problems += "${file}: $($signature.Status) - $($signature.StatusMessage)"
    } elseif (-not $signature.TimeStamperCertificate -and -not $AllowMissingTimestamp) {
        $problems += "${file}: signed, but without a timestamp"
    } else {
        Write-Output "OK  $file  ($($signature.SignerCertificate.Subject))"
    }
}
if ($problems) {
    $problems | ForEach-Object { Write-Output "::error::$_" }
    exit 1
}
