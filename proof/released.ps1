# Over a product's released version: does the new package ever stop an install it should not?
param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][string]$Service)
$ErrorActionPreference = 'Stop'
$logs = "$env:RUNNER_TEMP\msi-logs"; $null = New-Item -ItemType Directory -Force $logs
$old, $new = (Resolve-Path dist\released.msi).Path, (Resolve-Path dist\new.msi).Path
$wrong = 0; $n = 0
function Go([string]$what, [int]$want, [string]$entries, [string[]]$arguments) {
  $script:n++; $log = "$logs\$Name-$($script:n).log"
  $p = Start-Process msiexec.exe -PassThru -ArgumentList ($arguments + '/qn', '/norestart', 'OPENSETUP=0', '/l*v', "`"$log`""); $null = $p.Handle
  if (-not $p.WaitForExit(480000)) { throw "$what has not ended" }
  $listed = @(Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' | Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq $Name } | ForEach-Object DisplayVersion) -join '+'
  $status = (Get-Service $Service -ErrorAction SilentlyContinue).Status
  $alarm = Select-String -LiteralPath $log -Pattern '-- .*(has just undone an earlier upgrade|Not every installed version could be read)|Info 1722' -Quiet
  $good = $p.ExitCode -eq $want -and $listed -eq $entries -and -not $alarm -and (-not $entries -or $status -eq 'Running')
  if (-not $good) { $script:wrong++; Get-Content $log -Tail 40 | Write-Host }
  Write-Host "$(if ($good) { 'RESULT as expected' } else { '::error::OTHERWISE' }) ${Name}: $what ended with $($p.ExitCode); entries '$listed', service '$status', stopped by the check: $([bool]$alarm)"
}
$was = $env:RELEASED
Go 'the released version' 0 $was '/i', "`"$old`""
Go 'the upgrade' 0 '99.0.0' '/i', "`"$new`""
Go 'a repair' 0 '99.0.0' '/fa', "`"$new`""
Go 'a downgrade' 1603 '99.0.0' '/i', "`"$old`""
Go 'the uninstall' 0 '' '/x', "`"$new`"", 'PURGE=1'
Go 'a first install' 0 '99.0.0' '/i', "`"$new`""
Go 'its uninstall' 0 '' '/x', "`"$new`"", 'PURGE=1'
if ($wrong) { exit 1 }
