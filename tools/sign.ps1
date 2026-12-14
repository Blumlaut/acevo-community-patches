# Sign the built executable with signtool.
#
# Two ways to supply the certificate:
#   -Thumbprint  a certificate already in the Windows certificate store (USB token
#                or cloud key provider such as Azure Trusted Signing / Certum
#                Cloud), or
#   -PfxPath + -PfxPassword  a PFX file (for example decoded from a CI secret).
#
# Nothing here creates or exports keys. Without a certificate the script stops
# and says so.
#
#   .\tools\sign.ps1 -Path .\dist\ACEVO-Community-Patches\ACEVO-Community-Patches.exe `
#                    -Thumbprint 0123456789ABCDEF0123456789ABCDEF01234567

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string[]] $Path,

    [string] $Thumbprint,
    [string] $PfxPath,
    [string] $PfxPassword,

    [string] $Timestamp = "http://timestamp.digicert.com",
    [string] $Description = "AC Evo Community Patches",
    [string] $Url = "https://github.com/Blumlaut/acevo-community-patches",

    [switch] $VerifyOnly
)

$ErrorActionPreference = "Stop"

function Find-SignTool {
    $command = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }

    $kits = "C:\Program Files (x86)\Windows Kits\10\bin"
    if (Test-Path $kits) {
        $candidates = Get-ChildItem -Path $kits -Directory -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending |
            ForEach-Object { Join-Path $_.FullName "x64\signtool.exe" } |
            Where-Object { Test-Path $_ }
        if ($candidates) { return $candidates[0] }
    }
    throw "signtool.exe not found. Install the Windows SDK, or add signtool to PATH."
}

$signtool = Find-SignTool

foreach ($item in $Path) {
    if (-not (Test-Path -LiteralPath $item)) { throw "Not found: $item" }
}

if (-not $VerifyOnly) {
    $certArgs = @()
    if ($Thumbprint) {
        $certArgs = @("/sha1", ($Thumbprint -replace "\s", "").ToUpper())
    }
    elseif ($PfxPath) {
        if (-not (Test-Path -LiteralPath $PfxPath)) { throw "PFX not found: $PfxPath" }
        $certArgs = @("/f", $PfxPath)
        if ($PfxPassword) { $certArgs += @("/p", $PfxPassword) }
    }
    else {
        throw "No certificate given. Pass -Thumbprint (store/token/cloud key) or -PfxPath."
    }

    foreach ($item in $Path) {
        Write-Host "Signing $item"
        & $signtool sign /fd SHA256 /td SHA256 /tr $Timestamp /d $Description /du $Url @certArgs $item
        if ($LASTEXITCODE -ne 0) { throw "signtool failed for $item (exit $LASTEXITCODE)" }
    }
}

$result = @()
foreach ($item in $Path) {
    $signature = Get-AuthenticodeSignature -LiteralPath $item
    $result += [pscustomobject]@{
        File      = (Split-Path $item -Leaf)
        Status    = $signature.Status
        Signer    = if ($signature.SignerCertificate) { $signature.SignerCertificate.Subject } else { "-" }
        Timestamp = if ($signature.TimeStamperCertificate) { $signature.TimeStamperCertificate.Subject } else { "-" }
    }
}
$result | Format-Table -AutoSize

if ($result | Where-Object { $_.Status -ne "Valid" }) {
    Write-Host ""
    Write-Host "One or more files are signed but NOT trusted (self-signed certificate, or" -ForegroundColor Yellow
    Write-Host "the certificate chain is not trusted by this machine)." -ForegroundColor Yellow
    Write-Host "Windows will still show an 'unknown publisher' prompt in that case." -ForegroundColor Yellow
    exit 1
}
