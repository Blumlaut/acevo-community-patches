# Signing the executable

Short answer: **yes, but it needs a certificate we do not have.** Everything on our side
is ready — `tools/sign.ps1` signs and verifies the build — so the only missing piece is the
certificate itself.

## What signing actually buys you

| It does | It does not |
| --- | --- |
| Shows a publisher name instead of "unknown publisher" | Guarantee that SmartScreen stays quiet |
| Proves the file was not modified after signing | Scan for malware |
| Keeps that proof after the certificate expires (with a timestamp) | Make an unsigned reputation appear overnight |

SmartScreen is reputation-based. A brand-new certificate — including an expensive one —
still gets warnings until enough people download the file. Extended Validation (EV)
certificates are treated more favourably sooner. So signing is a thing to do *before*
promoting a release, not a switch that removes the warning on day one.

## What a certificate costs, and the 2023 rule

Since June 2023, CAs are not allowed to hand out plain files with the private key inside.
The key has to live in an HSM or a provider's cloud. That means a USB token or a cloud
signing service, and it means CI can only sign through one of those.

| Option | Roughly | Notes |
| --- | --- | --- |
| **SignPath Foundation** | free for open source | The realistic route for this project. They hold the key and sign in CI. Requires the project to be public OSS and an application to be accepted. |
| Certum open-source certificate | ~€50–100 / year | Cheap individual option for OSS, with their cloud/token service. |
| Standard OV certificate | ~$200–400 / year | Identity validation; reputation still builds over time. |
| EV certificate | ~$300–600 / year | Fastest path to SmartScreen trust. |
| Azure Trusted Signing | ~$10 / month | Convenient cloud signing, but requires a business with ~3 years of verifiable history — not available to individuals. |

For an individual maintaining a free tool, **SignPath Foundation** is the sensible first
try. If that is declined, a Certum open-source certificate is the cheapest fallback.

## Signing locally

With a certificate in the Windows store (USB token or a cloud key provider that exposes it
to the store):

```powershell
.\tools\sign.ps1 -Path .\dist\ACEVO-Community-Patches\ACEVO-Community-Patches.exe `
                 -Thumbprint 0123456789ABCDEF0123456789ABCDEF01234567
```

With a PFX file:

```powershell
.\tools\sign.ps1 -Path .\dist\ACEVO-Community-Patches\ACEVO-Community-Patches.exe `
                 -PfxPath C:\path\to\cert.pfx -PfxPassword "…"
```

The script finds `signtool.exe` (PATH or the newest Windows SDK), signs with SHA-256, adds
a DigiCert timestamp so the signature outlives the certificate, then verifies. It exits
non-zero when the result is not trusted, which is what CI needs.

Order matters: **build → sign → zip**. Signing the zip is meaningless; the executable
inside is what Windows checks.

## Wiring it into CI

Store the certificate as a base64 secret and sign after building:

```yaml
- name: Sign
  if: ${{ secrets.SIGNING_PFX_BASE64 != '' }}
  shell: pwsh
  run: |
    $pfx = Join-Path $env:RUNNER_TEMP "sign.pfx"
    [IO.File]::WriteAllBytes($pfx, [Convert]::FromBase64String("${{ secrets.SIGNING_PFX_BASE64 }}"))
    try {
      ./tools/sign.ps1 -Path dist/ACEVO-Community-Patches/ACEVO-Community-Patches.exe `
        -PfxPath $pfx -PfxPassword "${{ secrets.SIGNING_PFX_PASSWORD }}"
    } finally {
      Remove-Item $pfx -Force
    }
```

If you go through SignPath, use their GitHub Action instead of a local key — that is the
whole point of the service, and it avoids a secret at all.

## Self-signed certificates (testing only)

A self-signed certificate proves the pipeline works, and nothing else — Windows still says
"unknown publisher" because the certificate chain is not trusted. We used exactly that to
verify the script:

```powershell
$cert = New-SelfSignedCertificate -Type CodeSigningCert `
  -Subject 'CN=Test' -CertStoreLocation Cert:\CurrentUser\My -KeyUsage DigitalSignature
.\tools\sign.ps1 -Path .\dist\...\ACEVO-Community-Patches.exe -Thumbprint $cert.Thumbprint
# exit code 1: signed, but "UnknownError" — correct, the chain is self-signed
```

To make such a signature valid on a machine you control, the certificate would have to be
installed as trusted — which is fine for internal testing and useless for distribution.

## Verifying a download

```powershell
Get-AuthenticodeSignature .\ACEVO-Community-Patches.exe | Format-List Status, SignerCertificate
signtool verify /pa /all .\ACEVO-Community-Patches.exe
```

`Status: Valid` with a sensible subject is what a user should see once a certificate is in
place. Until then the README tells people why Windows shows a warning.
