# Signing the executable

Short answer: **yes, but it needs a certificate we do not have.** Everything on our side
is ready — `tools/sign.ps1` signs and verifies the build — so the only missing piece is the
certificate itself.

## What signing actually buys you

| It does | It does not |
| --- | --- |
| Shows a publisher name instead of "unknown publisher" | Guarantee that SmartScreen stays quiet |
| Proves the file was not modified after signing | Scan for malware |
| Keeps that proof after the certificate expires (with a timestamp) | Carry reputation over from an unsigned build |

SmartScreen is reputation-based. An unsigned file builds its own reputation for that exact
file hash, so every release starts from zero. A signed file ties its reputation to the
publisher, so reputation built by earlier releases can carry over once enough of them have
downloaded cleanly. A brand-new certificate still warns on its first downloads. Extended
Validation (EV) certificates used to skip that wait; Microsoft no longer gives them any
SmartScreen advantage, so paying extra for EV only helps with procurement policies.

Windows 11's Smart App Control is stricter still: it blocks unsigned executables outright,
regardless of reputation. Only a trusted signature helps there.

## Ways to avoid the warning

| Option | Cost | First-download warning | Notes |
| --- | --- | --- | --- |
| **Microsoft Store (MSIX)** | free for individuals | none | Store packages are re-signed by Microsoft and carry its reputation. Needs an MSIX package, identity checks with a government ID and Store review. |
| **SignPath Foundation** | free for OSS | still possible until reputation builds | They hold the key and sign in CI. Publishes as *SignPath Foundation*. Requires a public OSS repo, an OSI licence (we have MIT), an existing release and an accepted application. |
| Azure Artifact Signing (was Trusted Signing) | ~$10 / month | still possible until reputation builds | Cloud signing with your own name, generally available since January 2026, individual identity validation through an Azure billing account. |
| Certum open-source certificate | ~€50–100 / year | still possible until reputation builds | Cheapest own-name option for OSS, with their cloud/token service. |
| Standard OV certificate | ~$200–400 / year | still possible until reputation builds | No advantage over the cheaper options for SmartScreen. |
| EV certificate | ~$300–600 / year | still possible until reputation builds | No longer treated better by SmartScreen. |
| Nothing (current state) | free | always, per release | Smart App Control blocks it on machines where that is on. |

For a free tool, the two free routes are **SignPath Foundation** (same zip download, signed
exe) and the **Microsoft Store** (no download warning at all, but MSIX packaging and Store
review). Nothing free puts a certificate in your own name: SignPath Foundation holds the key
and is the publisher, which is why they vet the project and review each signing request.

## Smaller things that help without a certificate

- **Checksums.** The release includes `ACEVO-Community-Patches-win64.zip.sha256`. Users can
  confirm the download with `Get-FileHash`, and it makes "Run anyway" a considered choice.
- **Version resource in the exe.** `tools/build.ps1` embeds product name, version, company
  and copyright in the executable. A PE with no metadata looks like a packed dropper to
  antivirus heuristics.
- **`--onedir`, no `--onefile`.** Single-file PyInstaller builds are far more often flagged.
- **Unblock the zip.** SmartScreen only inspects files carrying the download zone flag. In
  Explorer: right-click the zip → Properties → Unblock, or in PowerShell:
  `Unblock-File .\ACEVO-Community-Patches-win64.zip`, then extract. This clears the prompt
  on most machines; it does nothing where Smart App Control is enforcing signatures.
- **Stay out of antivirus verdicts.** SmartScreen leans on Defender verdicts, and PyInstaller
  bootloaders do collect false positives. If Defender flags a release, submit it at the
  [Microsoft Security Intelligence portal](https://www.microsoft.com/en-us/wdsi/filesubmission).
  That portal is for malware verdicts, not SmartScreen reputation — there is no way to
  submit a file to clear a SmartScreen prompt.
- **Package managers.** A winget or Scoop entry reaches users without a browser download,
  so the download flag usually never gets attached.
- **Repeat downloads.** Reputation for a hash builds organically with download volume. It
  takes hundreds of clean downloads over weeks, and starts over with each new build.

## What a certificate costs, and the 2023 rule

Since June 2023, CAs are not allowed to hand out plain files with the private key inside.
The key has to live in an HSM or a provider's cloud. That means a USB token or a cloud
signing service, and it means CI can only sign through one of those.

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

The release workflow (`.github/workflows/release.yml`) builds on every `v*` tag, signs
when a certificate is configured, zips the folder and creates the GitHub release. Signing
is optional: with no signing configuration the build runs unsigned and the log carries a
warning.

### SignPath Foundation

1. Apply to SignPath Foundation, create a SignPath project linked to this GitHub repository,
   and link the predefined *GitHub.com* trusted build system to it.
2. Add an artifact configuration for a single `<pe-file>` with `<authenticode-sign/>` and
   make it the project's default.

   ```xml
   <artifact-configuration xmlns="http://signpath.io/artifact-configuration/v1">
     <pe-file path="ACEVO-Community-Patches.exe">
       <authenticode-sign/>
     </pe-file>
   </artifact-configuration>
   ```

3. Set these repository values in GitHub:

   | Name | Kind | Value |
   | --- | --- | --- |
   | `SIGNPATH_API_TOKEN` | secret | API token for a SignPath user with submitter permission |
   | `SIGNPATH_ORGANIZATION_ID` | variable | the SignPath organization id |
   | `SIGNPATH_PROJECT_SLUG` | variable | the project slug |
   | `SIGNPATH_POLICY_SLUG` | variable | the signing policy slug (e.g. `release-signing`) |

Each signing request waits for an approver in SignPath unless the policy allows automatic
approval, so the release step can pause for a click.

### PFX fallback

For a certificate you already hold (Certum, Azure Artifact Signing exported to PFX):

- `SIGNING_PFX_BASE64` — the PFX file, base64 encoded
- `SIGNING_PFX_PASSWORD` — its password

The workflow decodes the PFX into the runner's temp folder, signs with `tools/sign.ps1`
and deletes the file afterwards. A SignPath token takes precedence when both are set.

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
