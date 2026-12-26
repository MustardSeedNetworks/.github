# Repeats the self-test's case "a cut-off upgrade" and says who owns the product's files
# after each step. For a throwaway runner only: it kills installers.
param([Parameter(Mandatory)][ValidateSet('as-the-test', 'held')][string]$Part, [int]$Times = 20)
$ErrorActionPreference = 'Stop'
$old = "$PWD\dist\trellisd-ci.msi"; $new = "$PWD\dist\trellisd-newer.msi"
$work = "$env:RUNNER_TEMP\loop"; $logs = "$env:RUNNER_TEMP\msi-logs"; $null = New-Item -ItemType Directory -Force $work, $logs
$hold = "$work\hold"; $marker = "$work\waiting"
Add-Type -TypeDefinition @'
using System; using System.Collections.Generic; using System.Runtime.InteropServices; using System.Text;
public static class Owners {
  [DllImport("msi.dll", CharSet = CharSet.Unicode)] static extern uint MsiEnumClientsW(string component, uint index, StringBuilder product);
  [DllImport("msi.dll", CharSet = CharSet.Unicode)] static extern int MsiQueryProductStateW(string product);
  public static List<string> Of(string component) { var all = new List<string>(); var p = new StringBuilder(39);
    for (uint i = 0; MsiEnumClientsW(component, i, p) == 0; i++) all.Add(p + "=" + MsiQueryProductStateW(p.ToString())); return all; }
}
'@
function Read-Msi([string]$msi, [string]$query) {
  $installer = New-Object -ComObject WindowsInstaller.Installer; $database = $installer.OpenDatabase($msi, 0)
  $view = $database.OpenView($query); $null = $view.Execute(); $record = $view.Fetch()
  $record.GetType().InvokeMember('StringData', 'GetProperty', $null, $record, 1); $null = $view.Close()
  foreach ($object in $record, $view, $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
}
$component = Read-Msi $new "SELECT ``ComponentId`` FROM ``Component`` WHERE ``Component`` = 'Binary'"
$code = @{ (Read-Msi $old "SELECT ``Value`` FROM ``Property`` WHERE ``Property`` = 'ProductCode'") = 'older'; (Read-Msi $new "SELECT ``Value`` FROM ``Property`` WHERE ``Property`` = 'ProductCode'") = 'newer' }
Write-Host "component $component, products $($code.Keys -join ' ')"
# "older(installed)" or "older(UNKNOWN TO WINDOWS)" for every owner of the program file's component.
function Get-Owners { (@([Owners]::Of($component)) | ForEach-Object { $id, $state = $_.Split('='); "$(if ($code[$id]) { $code[$id] } else { $id })($(if ($state -eq '5') { 'installed' } elseif ($state -eq '-1') { 'UNKNOWN TO WINDOWS' } else { "state $state" }))" }) -join ' ' }
function Get-Entries {
  @(Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -eq 'Trellis' } | ForEach-Object DisplayVersion | Sort-Object)
}
function Run([string]$name, [string[]]$arguments) {
  $p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList ($arguments + '/qn', '/l*vx', "`"$logs\$name.log`"")
  if ($p.ExitCode -ne 0) { Write-Host "  $name ended with $($p.ExitCode)" }
}
function Get-Left { @(if (Get-Service Trellis -ErrorAction SilentlyContinue) { 'service' }; if (Test-Path "$env:ProgramFiles\Trellis\trellisd.exe") { 'program' }; if (Get-ScheduledTask -TaskName 'Trellis*' -ErrorAction SilentlyContinue) { 'tasks' }; if (Get-NetFirewallRule -DisplayName 'Trellis web interface' -ErrorAction SilentlyContinue) { 'firewall' }; if (Test-Path "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Trellis*") { 'shortcut' }; if (Get-ChildItem Cert:\LocalMachine\Root | Where-Object Subject -eq 'CN=trellisd') { 'certificate' }; if ([Environment]::GetEnvironmentVariable('Path', 'Machine') -like '*\Trellis*') { 'PATH' }; if ((Get-Item 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run').GetValue('TrellisScanHelper')) { 'run value' }; if (Test-Path "$env:ProgramData\Trellis") { 'data' }) -join ',' }
if ($Part -eq 'held') {
  # The older package waits in its removal, just before it gives up its files.
  Set-Content "$work\wait.ps1" "if (Test-Path '$hold') { Set-Content '$marker' `$PID; Start-Sleep 600 }"
  $slow = "$work\older-that-waits.msi"; Copy-Item $old $slow
  # Every object is released: a package that is still open cannot be installed (1619).
  $at = [int](Read-Msi $old "SELECT ``Sequence`` FROM ``InstallExecuteSequence`` WHERE ``Action`` = 'ProcessComponents'") - 1
  $installer = New-Object -ComObject WindowsInstaller.Installer; $database = $installer.OpenDatabase($slow, 1)
  foreach ($change in "INSERT INTO ``CustomAction`` (``Action``, ``Type``, ``Source``, ``Target``) VALUES ('SelfTest', 3106, 'TARGETDIR', '$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$work\wait.ps1`"')",
    "INSERT INTO ``InstallExecuteSequence`` (``Action``, ``Condition``, ``Sequence``) VALUES ('SelfTest', 'REMOVE~=`"ALL`"', $at)") {
    $view = $database.OpenView($change); $null = $view.Execute(); $null = $view.Close(); $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($view)
  }
  $null = $database.Commit(); foreach ($object in $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
  $first = $slow
} else { $first = $old }
if ($Times -eq 0) { Write-Host "made $first, which waits"; return }
$bad = 0; $cuts = 0
if (Get-Left) { throw "before the first install there is already: $(Get-Left)" }
foreach ($i in 1..$Times) {
  Run "$i-older" '/i', "`"$first`""
  if ($Part -eq 'held') { $null = New-Item $hold -Force; Remove-Item $marker -ErrorAction SilentlyContinue }
  $upgrade = Start-Process msiexec.exe -PassThru -ArgumentList '/i', "`"$new`"", '/qn', '/l*vx', "`"$logs\$i-cut.log`""
  if ($Part -eq 'held') { while (-not (Test-Path $marker) -and -not $upgrade.HasExited) { Start-Sleep -Milliseconds 20 }; Remove-Item $hold }
  else { while ((Get-Entries) -and -not $upgrade.HasExited) { Start-Sleep -Milliseconds 10 } }
  $delay = if ($Part -eq 'spread') { ($i - 1) * 8 } else { 0 }
  if ($delay) { [Threading.Thread]::Sleep($delay) }
  Get-Process msiexec -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
  $cutAt = Get-Date -Format HH:mm:ss.fff
  if ($Part -eq 'held') { Get-Process -Id ([int](Get-Content $marker)) -ErrorAction SilentlyContinue | Stop-Process -Force }
  Get-Process msiexec -ErrorAction SilentlyContinue | Wait-Process -Timeout 30 -ErrorAction SilentlyContinue
  (Get-Service msiserver).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30))
  if (Get-Entries) { Write-Host "$i not cut between the two: $((Get-Entries) -join ',')"; Run "$i-clear" '/x', "`"$new`"", 'PURGE=1'; Run "$i-clear2" '/x', "`"$first`"", 'PURGE=1'; continue }
  $cuts++
  $afterCut = Get-Owners
  Run "$i-by-hand" '/i', "`"$new`""
  $afterHand = Get-Owners; $listed = (Get-Entries) -join ','
  $began = Get-Date
  Run "$i-purge" '/x', "`"$new`"", 'PURGE=1'
  $took = [int]((Get-Date) - $began).TotalMilliseconds
  $left = Get-Left
  Write-Host "$i delay=${delay}ms cut=$cutAt | after the cut: [$afterCut] | after the same installer: [$afterHand] listed $listed | uninstall ${took}ms, left: [$left] listed '$((Get-Entries) -join ',')' owners [$(Get-Owners)]"
  Get-Content "$logs\$i-purge.log" | Select-String '^MSI .*Component: Binary; |^MSI .*Disallowing uninstallation of component' | Select-Object -First 3 | ForEach-Object { Write-Host "    $($_.Line -replace '^MSI \(\S+\) \(\S+\) ', '')" }
  if ($left) {
    $bad++
    # The way out that G-84's test names: the older package, then the newer.
    Run "$i-way-out-older" '/i', "`"$first`""; Run "$i-way-out-newer" '/i', "`"$new`""; Run "$i-way-out-purge" '/x', "`"$new`"", 'PURGE=1'
    Write-Host "    the way out (older, newer, uninstall) leaves: [$(Get-Left)] owners [$(Get-Owners)]"
  }
}
Write-Host "RESULT ${Part}: $bad of $cuts cuts left something behind"
