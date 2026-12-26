# Fetches the official Npcap installer and starts it for the operator (FR-F3).
#
# Seed and NIAC capture packets through Npcap, which Mustard Seed Networks may
# not redistribute: its free edition is licensed per install and has no silent
# mode. The product MSI therefore never carries it. When Npcap is missing, the
# MSI runs this script as the operator, after the product is installed: it
# downloads the pinned release from npcap.com, refuses it unless Windows
# reports a valid Authenticode signature from Npcap's publisher, and starts
# it, which asks for elevation itself. Anything that goes wrong leaves the
# product installed; its readiness report then shows Npcap as missing.

param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^\d+\.\d+$')]
    [string]$Version
)

$ErrorActionPreference = "Stop"

# The organization Npcap's releases are signed by.
$Publisher = "Insecure.Com LLC"

$Source = "https://npcap.com/dist/npcap-$Version.exe"
$Folder = Join-Path ([IO.Path]::GetTempPath()) ("npcap-" + [Guid]::NewGuid().ToString("N"))
$Installer = Join-Path $Folder "npcap-$Version.exe"

New-Item -ItemType Directory -Path $Folder | Out-Null
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $Source -OutFile $Installer -UseBasicParsing

    $signature = Get-AuthenticodeSignature -FilePath $Installer
    if ($signature.Status -ne [Management.Automation.SignatureStatus]::Valid) {
        throw "Refusing $Source`: its signature is $($signature.Status)."
    }
    $organization = $signature.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false)
    if ($signature.SignerCertificate.Subject -notmatch ('O="?' + [Regex]::Escape($Publisher))) {
        throw "Refusing $Source`: it is signed by $organization, not $Publisher."
    }

    Start-Process -FilePath $Installer -Wait
} catch {
    Add-Type -AssemblyName System.Windows.Forms
    [Windows.Forms.MessageBox]::Show(
        "Npcap could not be installed: $($_.Exception.Message)`n`nPacket capture needs it. Install it from https://npcap.com and restart the service.",
        "Npcap", "OK", "Warning") | Out-Null
    exit 1
} finally {
    Remove-Item -LiteralPath $Folder -Recurse -Force -ErrorAction SilentlyContinue
}
