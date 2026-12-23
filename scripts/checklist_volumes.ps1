<#
Create scratch FAT32 and exFAT disks (as VHD files) and an SMB share for section 6
of docs/WINDOWS_SAFETY_CHECKLIST.md, and print their paths as environment variables.

Needs an administrator prompt. In GitHub Actions the variables are exported to later steps.
Remove everything again with -Remove.
#>
param(
    [string]$Folder = (Join-Path ([IO.Path]::GetTempPath()) "sfo-volumes"),
    [string]$Fat32Letter = "R",
    [string]$ExfatLetter = "S",
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$share = "sfo-checklist"

function Invoke-DiskPart([string[]]$Commands) {
    $script = Join-Path $Folder "diskpart.txt"
    $Commands | Set-Content -Encoding ascii $script
    $output = diskpart /s $script
    if ($LASTEXITCODE -ne 0) { throw "diskpart failed:`n$($output -join "`n")" }
}

if ($Remove) {
    foreach ($name in "fat32", "exfat") {
        $disk = Join-Path $Folder "$name.vhd"
        if (Test-Path $disk) { Invoke-DiskPart "select vdisk file=`"$disk`"", "detach vdisk" }
    }
    Get-SmbShare -Name $share -ErrorAction SilentlyContinue | Remove-SmbShare -Force
    Remove-Item -Recurse -Force $Folder -ErrorAction SilentlyContinue
    return
}

New-Item -ItemType Directory -Force (Join-Path $Folder "share") | Out-Null
foreach ($disk in @{ Name = "fat32"; Letter = $Fat32Letter }, @{ Name = "exfat"; Letter = $ExfatLetter }) {
    if (Test-Path "$($disk.Letter):\") { throw "Drive $($disk.Letter): is already in use; pass another letter." }
    $file = Join-Path $Folder "$($disk.Name).vhd"
    Invoke-DiskPart @(
        "create vdisk file=`"$file`" maximum=256 type=expandable",
        "select vdisk file=`"$file`"",
        "attach vdisk",
        "create partition primary",
        "format fs=$($disk.Name) label=SFOTEST quick",
        "assign letter=$($disk.Letter)"
    )
    $actual = (Get-Volume -DriveLetter $disk.Letter).FileSystem
    if ($actual -ne $disk.Name) { throw "Expected $($disk.Name) on $($disk.Letter): but found $actual" }
}
New-SmbShare -Name $share -Path (Join-Path $Folder "share") -FullAccess "$env:USERDOMAIN\$env:USERNAME" | Out-Null

$variables = @(
    "SFO_CHECKLIST_FAT32=$($Fat32Letter):\",
    "SFO_CHECKLIST_EXFAT=$($ExfatLetter):\",
    "SFO_CHECKLIST_FAT32_DISK=$(Join-Path $Folder 'fat32.vhd')",
    "SFO_CHECKLIST_EXFAT_DISK=$(Join-Path $Folder 'exfat.vhd')",
    "SFO_CHECKLIST_SMB=\\localhost\$share"
)
$variables
if ($env:GITHUB_ENV) { $variables | Add-Content $env:GITHUB_ENV }
