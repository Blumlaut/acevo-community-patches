# Zip the built folder under the asset name the README links to.

[CmdletBinding()]
param(
    [string] $SourceDir,
    [string] $OutputPath
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
if (-not $SourceDir) { $SourceDir = Join-Path $root "dist\ACEVO-Community-Patches" }
if (-not $OutputPath) { $OutputPath = Join-Path $root "dist\ACEVO-Community-Patches-win64.zip" }

if (-not (Test-Path -LiteralPath $SourceDir)) { throw "Not built: $SourceDir" }
if (-not (Test-Path -LiteralPath (Join-Path $SourceDir "ACEVO-Community-Patches.exe"))) {
    throw "No executable in $SourceDir"
}

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutputPath) | Out-Null
Remove-Item -LiteralPath $OutputPath -ErrorAction SilentlyContinue

# Zip the contents, so unzipping anywhere puts the executable on top.
Compress-Archive -Path (Join-Path $SourceDir "*") -DestinationPath $OutputPath -CompressionLevel Optimal

$hash = (Get-FileHash -LiteralPath $OutputPath -Algorithm SHA256).Hash.ToLowerInvariant()
$checksumPath = "$OutputPath.sha256"
[IO.File]::WriteAllText($checksumPath, "$hash  $(Split-Path $OutputPath -Leaf)`n", [Text.UTF8Encoding]::new($false))

Write-Host "Zipped $OutputPath"
Write-Host "Wrote $checksumPath"
