# Refuses a package with a file that has a version number. In an upgrade Windows keeps an
# installed file with a higher number than the new one, or with one where the new file has
# none, and then removes it with the older version, so the file is gone.
[CmdletBinding()]
param([Parameter(Mandatory)][string]$Msi)
$ErrorActionPreference = 'Stop'

$installer = New-Object -ComObject WindowsInstaller.Installer
$database = $installer.OpenDatabase((Resolve-Path -LiteralPath $Msi).Path, 0)
$view = $database.OpenView('SELECT `FileName`, `Version` FROM `File`')
try {
    $null = $view.Execute()
    $wrong = while ($record = $view.Fetch()) {
        $name, $has = 1, 2 | ForEach-Object { $record.GetType().InvokeMember('StringData', 'GetProperty', $null, $record, $_) }
        $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($record)
        if ($has) { "$(($name -split '\|')[-1]) has version $has" }
    }
    $null = $view.Close()
} finally {
    foreach ($object in $view, $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
}
if ($wrong) {
    throw "$($wrong -join ', '). Windows can keep such a file in an upgrade and then remove it with the older version. Build it without a version number."
}
