# Build the release folder with PyInstaller.
#
#   .\tools\build.ps1
#   .\tools\build.ps1 -ExpectedVersion v0.8.2
#
# Output lands in dist\ACEVO-Community-Patches. Sign it with tools\sign.ps1
# and zip it with tools\zip.ps1 afterwards.

[CmdletBinding()]
param(
    [string] $ExpectedVersion,
    [string] $Name = "ACEVO-Community-Patches",
    [string] $OutputDir
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot

function Read-Version([string] $Path, [string] $Pattern) {
    $match = Select-String -Path $Path -Pattern $Pattern | Select-Object -First 1
    if (-not $match) { throw "No version found in $Path" }
    return $match.Matches[0].Groups[1].Value
}

$pyproject = Read-Version (Join-Path $root "pyproject.toml") '^version\s*=\s*"([^"]+)"'
$init = Read-Version (Join-Path $root "acpatches\__init__.py") '__version__\s*=\s*"([^"]+)"'

if ($pyproject -ne $init) {
    throw "Version mismatch: pyproject.toml has $pyproject, acpatches/__init__.py has $init"
}
if ($ExpectedVersion -and ($ExpectedVersion -replace '^[vV]', '') -ne $pyproject) {
    throw "$ExpectedVersion does not match app version $pyproject"
}

if (-not $OutputDir) { $OutputDir = Join-Path $root "dist" }
$work = Join-Path $root "build"
New-Item -ItemType Directory -Force -Path $work | Out-Null

# A PE with no version resource looks like a packed dropper to antivirus heuristics.
$parts = @($pyproject -split '\.' | ForEach-Object { [int]($_ -replace '\D', '') })
while ($parts.Count -lt 4) { $parts += 0 }
$fileVersion = $parts[0..3] -join ', '
$versionFile = Join-Path $work "version-info.txt"
$versionInfo = @"
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=($fileVersion),
    prodvers=($fileVersion),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', 'Blumlaut'),
        StringStruct('FileDescription', 'AC Evo Community Patches'),
        StringStruct('FileVersion', '$pyproject'),
        StringStruct('InternalName', '$Name'),
        StringStruct('LegalCopyright', 'MIT License'),
        StringStruct('OriginalFilename', '$Name.exe'),
        StringStruct('ProductName', 'AC Evo Community Patches'),
        StringStruct('ProductVersion', '$pyproject')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@
[IO.File]::WriteAllText($versionFile, $versionInfo, [Text.UTF8Encoding]::new($false))

Push-Location $root
try {
    # --add-data wants absolute source paths, or PyInstaller resolves them next to the spec.
    python -m PyInstaller --noconfirm --clean --windowed `
        --name $Name `
        --version-file $versionFile `
        --distpath $OutputDir `
        --workpath $work `
        --specpath $work `
        --add-data "$root\patches;patches" `
        --add-data "$root\docs;docs" `
        (Join-Path $root "tools\launcher.py")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (exit $LASTEXITCODE)" }
} finally {
    Pop-Location
}

Write-Host "Built $(Join-Path $OutputDir $Name) (version $pyproject)"
