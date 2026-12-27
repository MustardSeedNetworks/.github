# Refuses a package with a file whose version number is not the package's own. In an
# upgrade Windows keeps an installed file with a higher number than the new one, and then
# removes it with the older version, so the file is gone. The package's number only rises.
# Windows replaces a file that has none.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Msi,
    [Parameter(Mandatory)][version]$Version
)
$ErrorActionPreference = 'Stop'

$want = [version]::new($Version.Major, $Version.Minor, $Version.Build, 0)
$installer = New-Object -ComObject WindowsInstaller.Installer
$database = $installer.OpenDatabase((Resolve-Path -LiteralPath $Msi).Path, 0)
$view = $database.OpenView('SELECT `FileName`, `Version` FROM `File`')
try {
    $null = $view.Execute()
    $wrong = while ($record = $view.Fetch()) {
        $name, $has = 1, 2 | ForEach-Object { $record.GetType().InvokeMember('StringData', 'GetProperty', $null, $record, $_) }
        $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($record)
        if ($has -and $has -ne "$want") { "$(($name -split '\|')[-1]) has version $has" }
    }
    $null = $view.Close()
} finally {
    foreach ($object in $view, $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
}
if ($wrong) {
    throw "$($wrong -join ', '), and the package has $want. Windows keeps the higher number in an upgrade, and the file can be gone afterwards. Build it with the package's number, or with none."
}
