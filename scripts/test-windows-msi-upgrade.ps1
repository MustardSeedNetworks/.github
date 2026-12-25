<#
  What an operator set on the Windows service and the scheduled tasks has to survive
  an upgrade: a good one, one that fails, and one that is cut off. Trellis listens on a port of its
  own here, which only the operator's environment gives it, so an answer there
  proves that the running service has the settings, and one on the default port
  that it ran without them.

  This installs, breaks and kills installers: for a throwaway runner only.
#>
param([Parameter(Mandatory)][ValidateSet('failed-upgrade', 'cut-off-upgrade')][string]$Part)
$ErrorActionPreference = 'Stop'

$key = 'HKLM:\SYSTEM\CurrentControlSet\Services\Trellis'
# The noted settings, one value for each service.
$kept = 'HKLM:\SOFTWARE\MustardSeedNetworks\ServiceKept'
# The step that puts the older service right after a failed upgrade. It is the last
# of the rollback.
$undoStep = 'UndoServiceOnUndo'
$tasks = 'Trellis Update', 'Trellis Update after start'
$old = "$PWD\dist\trellis-selftest.msi"
$new = "$PWD\dist\trellis-selftest-newer.msi"
$work = "$env:RUNNER_TEMP\upgrade"
$logs = "$env:RUNNER_TEMP\msi-logs"
$null = New-Item -ItemType Directory -Force $work, $logs
$marker = "$work\waiting"
$powershell = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"

Add-Type -Namespace SelfTest -Name Process -MemberDefinition '[DllImport("ntdll.dll")] public static extern int NtSuspendProcess(IntPtr process);'

function Invoke-Checked([string]$program, [string[]]$arguments) {
  $said = & $program @arguments
  if ($LASTEXITCODE -ne 0) { throw "$program $arguments ended with ${LASTEXITCODE}: $said" }
  $said
}

# A copy of the newer package with one more action.
function New-Package([string]$name, [int]$type, [string]$command, [scriptblock]$place) {
  $msi = "$work\$name.msi"
  Copy-Item -LiteralPath $new -Destination $msi
  $installer = New-Object -ComObject WindowsInstaller.Installer
  $database = $installer.OpenDatabase($msi, 1)
  $sequence = {
    param($action)
    $view = $database.OpenView("SELECT ``Sequence`` FROM ``InstallExecuteSequence`` WHERE ``Action`` = '$action'")
    $null = $view.Execute()
    $record = $view.Fetch()
    if (-not $record) { throw "the package has no step $action" }
    $record.GetType().InvokeMember('IntegerData', 'GetProperty', $null, $record, 1)
    $null = $view.Close()
    foreach ($object in $record, $view) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
  }
  $at = & $place $sequence
  $source = if ($type -eq 19) { '' } else { 'TARGETDIR' }
  foreach ($change in "INSERT INTO ``CustomAction`` (``Action``, ``Type``, ``Source``, ``Target``) VALUES ('SelfTest', $type, '$source', '$command')",
    "INSERT INTO ``InstallExecuteSequence`` (``Action``, ``Sequence``) VALUES ('SelfTest', $at)") {
    $view = $database.OpenView($change)
    $null = $view.Execute()
    $null = $view.Close()
    $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($view)
  }
  $null = $database.Commit()
  foreach ($object in $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
  $msi
}
# Programs that the installer runs as the system account, and, with 256, only when it
# undoes the install.
$run = 34 + 1024 + 2048
$runInRollback = $run + 256
# Everything after the older version's removal runs once that is gone.
$afterRemoval = { param($sequence) 1 + (& $sequence 'RemoveExistingProducts') }
# The new version is installed and its service has started.
$atTheEnd = { param($sequence) (& $sequence 'InstallFinalize') - 1 }
# Of a rollback, which runs backwards: the older service is back, without its settings.
$beforeUndo = { param($sequence) 1 + (& $sequence $undoStep) }

$script:installs = 0
function Start-Install([string]$verb, [string]$msi) {
  $script:installs++
  $script:log = "$logs\$Part-$($script:installs)-$([IO.Path]::GetFileNameWithoutExtension($msi)).log"
  $process = Start-Process msiexec.exe -PassThru -ArgumentList $verb, "`"$msi`"", '/qn', '/norestart', 'OPENSETUP=0', 'TRUSTCERT=0', '/l*v', "`"$script:log`""
  $null = $process.Handle
  $process
}
function Install([string]$verb, [string]$msi, [int]$want) {
  $process = Start-Install $verb $msi
  if (-not $process.WaitForExit(300000)) { throw "msiexec $verb $msi has not ended after 5 minutes" }
  if ($process.ExitCode -ne $want) {
    Get-Content -LiteralPath $script:log -Tail 60 | Write-Host
    throw "msiexec $verb $msi ended with $($process.ExitCode), want $want"
  }
  $text = Get-Content -Raw -LiteralPath $script:log
  if ($text -notmatch 'InstallFinalize') { throw "$script:log cannot be read, so it proves nothing" }
  if ($text -match '127\.0\.0\.1:1844|\[b\] \{c\}') { throw "$script:log shows the environment" }
}
# An upgrade during which the service must never run without its settings.
function Install-Over([string]$msi, [int]$want) {
  $watch = Start-ThreadJob {
    while ($true) {
      $client = [Net.Sockets.TcpClient]::new()
      try { $client.Connect('127.0.0.1', 8446); Get-Date -Format HH:mm:ss.fff; return } catch { Start-Sleep -Milliseconds 100 } finally { $client.Dispose() }
    }
  }
  try { Install '/i' $msi $want } finally { Stop-Job $watch }
  $seen = Receive-Job $watch
  Remove-Job $watch
  if ($seen) { throw "the service ran without its settings at $seen" }
}

function Get-Settings {
  $values = Get-Item -LiteralPath $key
  $values.GetValueNames() | Sort-Object | ForEach-Object { "$_ ($($values.GetValueKind($_))) = $($values.GetValue($_, $null, 'DoNotExpandEnvironmentNames') -join '|')" }
  # What the service manager goes by, which can differ from the registry.
  foreach ($query in 'qc', 'qfailure', 'qfailureflag') { Invoke-Checked sc.exe @($query, 'Trellis') | Where-Object { $_ -match '\S' } | ForEach-Object { "$query $($_.Trim())" } }
  foreach ($task in $tasks) {
    $its = Get-ScheduledTask -TaskName $task
    "task $task on=$($its.Settings.Enabled) as=$($its.Principal.UserId) runs=$($its.Actions.Execute) $($its.Actions.Arguments)"
  }
}
function Get-Listed {
  Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' |
    Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq 'Trellis' } | ForEach-Object DisplayVersion
}
function Assert-Answer([string]$when, [int]$port) {
  for ($try = 1; ; $try++) {
    try { $null = Invoke-WebRequest "https://localhost:$port/__version" -SkipCertificateCheck -TimeoutSec 5; return }
    catch { if ($try -eq 30) { throw "$when, the service does not answer on port ${port}: $_" }; Start-Sleep 2 }
  }
}
function Test-Noted { (Test-Path -LiteralPath $kept) -and (Get-Item -LiteralPath $kept).GetValueNames() -contains 'Trellis' }
function Assert-Upgrade([string]$when, [string]$version, [string]$status, [int]$port = 18446) {
  if ((Get-Listed) -ne $version) { throw "$when, Windows lists '$(Get-Listed)', want '$version'" }
  try { (Get-Service Trellis).WaitForStatus($status, '00:00:30') } catch { throw "$when, the service is $((Get-Service Trellis).Status), want $status" }
  Start-Sleep 3
  if ((Get-Service Trellis).Status -ne $status) { throw "$when, the service did not stay $status" }
  $differ = Compare-Object $script:settings (Get-Settings)
  if ($differ) { throw "$when, the service has other settings: $($differ | Out-String)" }
  if (Test-Noted) { throw "$when, the noted settings are still there" }
  if (Get-ChildItem $env:ProgramFiles -Force -Filter 'Trellis-setup-*') { throw "$when, the installer left its own folder" }
  if ($status -eq 'Running') { Assert-Answer $when $port }
  Write-Host "OK $when"
}
function Set-Environment([int]$port) {
  Set-ItemProperty -LiteralPath $key -Name Environment -Type MultiString -Value "TRELLIS_ADDR=127.0.0.1:$port", 'MSISMOKE_DIR=D:\a [b] {c} "d"'
}
# The older version, with everything set that an upgrade has to keep.
function Reset-Older([string]$start = 'auto', [string]$status = 'Running') {
  if (Get-Listed) { Install '/x' $(if ((Get-Listed) -eq '0.0.1') { $old } else { $new }) 0 }
  if (Test-Noted) { throw 'the uninstall left the noted settings' }
  Install '/i' $old 0
  $package = Get-Settings
  Set-Environment 18446
  $null = Invoke-Checked sc.exe @('failure', 'Trellis', 'reset=', '3600', 'actions=', 'restart/60000/restart/120000/restart/300000')
  $null = Invoke-Checked sc.exe @('failureflag', 'Trellis', '0')
  $null = Disable-ScheduledTask -TaskName $tasks[1]
  Restart-Service Trellis
  $null = Invoke-Checked sc.exe @('config', 'Trellis', 'start=', $start)
  if ($status -eq 'Stopped') { Stop-Service Trellis } else { Assert-Answer 'before the upgrade' 18446 }
  $script:settings = Get-Settings
  foreach ($setting in 'Environment ', 'FailureActions ', 'qfailure ', 'qfailureflag ', 'qc START_TYPE', "task $($tasks[1])") {
    $of = { param($all) ($all | Where-Object { $_.StartsWith($setting) }) -join "`n" }
    if ((& $of $package) -eq (& $of $script:settings)) { throw "the test did not change '$setting', so it proves nothing about it" }
  }
}
function Assert-LeftOff([string]$when) {
  $service = Get-Service Trellis
  if ($service.Status -ne 'Stopped' -or $service.StartType -ne 'Disabled') { throw "$when, the service is $($service.Status) and $($service.StartType), want Stopped and Disabled" }
  if (-not (Test-Noted)) { throw "$when, the noted settings are gone" }
}

if ($Part -eq 'failed-upgrade') {
  $failsEarly = New-Package 'fails-before-the-new-one-is-there' 19 'The self-test ends this upgrade.' $atTheEnd
  $failsLate = New-Package 'fails-after-the-new-one-runs' $run "$env:SystemRoot\System32\cmd.exe /c exit 1" $atTheEnd
  Set-Content "$work\deny.ps1" @"
`$ErrorActionPreference = 'Stop'
`$acl = Get-Acl -LiteralPath '$kept'
`$system = New-Object Security.Principal.SecurityIdentifier 'S-1-5-18'
`$acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule `$system, 'ReadKey', 'Deny'))
Set-Acl -LiteralPath '$kept' -AclObject `$acl
"@
  $cannotRead = New-Package 'cannot-read-the-notes' $run "$powershell -NoProfile -ExecutionPolicy Bypass -File `"$work\deny.ps1`"" $afterRemoval

  foreach ($was in 'auto Running', 'auto Stopped', 'demand Stopped', 'disabled Running') {
    $start, $status = $was.Split(' ')
    Reset-Older $start $status
    foreach ($msi in $failsEarly, $failsLate) {
      Install-Over $msi 1603
      Assert-Upgrade "a service that was $start and $status, after $([IO.Path]::GetFileNameWithoutExtension($msi))" '0.0.1' $status
    }
    # A good upgrade starts the service to prove the new version, and stops it again
    # if the operator had stopped it.
    Install-Over $new 0
    Assert-Upgrade "a service that was $start and $status, after a good upgrade" '0.0.2' $status
  }

  # The new service refuses to start over a data folder that Users can change, and so
  # does the older one until that is put right. It has its settings all the same, the
  # notes are gone, and the log says that it has to be started by hand.
  Reset-Older
  $null = Invoke-Checked icacls.exe @("$env:ProgramData\Trellis\data", '/grant', '*S-1-5-32-545:(OI)(CI)F')
  Install-Over $new 1603
  if ((Get-Service Trellis).Status -eq 'Running') { throw 'the older service runs over a data folder that Users can change, so this proves nothing' }
  $differ = Compare-Object $script:settings (Get-Settings)
  if ($differ) { throw "the older service did not start, and has other settings: $($differ | Out-String)" }
  if (Test-Noted) { throw 'the older service did not start, and the noted settings are still there' }
  if ((Get-Content -Raw -LiteralPath $script:log) -notmatch 'by hand') { throw 'the log does not say that the older service has to be started by hand' }
  $null = Invoke-Checked icacls.exe @("$env:ProgramData\Trellis\data", '/remove', '*S-1-5-32-545')
  Start-Service Trellis
  Assert-Upgrade 'after an upgrade whose service did not start' '0.0.1' 'Running'

  # A service that does not stop must not be started by the rollback either.
  $process = Get-Process -Id (Get-CimInstance Win32_Service -Filter "Name='Trellis'").ProcessId
  $failed = [SelfTest.Process]::NtSuspendProcess($process.Handle)
  if ($failed) { throw "the service could not be held: $failed" }
  Install-Over $failsLate 1603
  Assert-Upgrade 'after a failed upgrade of a service that did not stop' '0.0.1' 'Running'

  # The notes cannot be read: once, then once more, and each time a later install
  # uses what was noted first.
  foreach ($next in $failsLate, $new) {
    $from = Get-Date
    Install-Over $cannotRead 1603
    Assert-LeftOff 'when the settings could not be put back'
    $why = Get-WinEvent -FilterHashtable @{ LogName = 'Application'; StartTime = $from; Level = 2 } -ErrorAction SilentlyContinue | Where-Object Message -Match 'Trellis.*settings'
    if (-not $why) { throw 'the event log does not say why the service is off' }
    $acl = Get-Acl -LiteralPath $kept
    $acl.SetSecurityDescriptorSddlForm('O:BAG:SYD:PAI(A;CI;KA;;;SY)(A;CI;KA;;;BA)')
    Set-Acl -LiteralPath $kept -AclObject $acl
    if ($next -eq $new) {
      Install-Over $next 0
      Assert-Upgrade 'after a good upgrade that followed' '0.0.2' 'Running'
    } else {
      Install-Over $next 1603
      Assert-Upgrade 'after a failed upgrade that followed' '0.0.1' 'Running'
    }
  }
}

if ($Part -eq 'cut-off-upgrade') {
  $failsLate = New-Package 'fails-after-the-new-one-runs' $run "$env:SystemRoot\System32\cmd.exe /c exit 1" $atTheEnd
  Set-Content "$work\wait.ps1" "Set-Content '$marker' `$PID; Start-Sleep 600"
  $wait = "$powershell -NoProfile -ExecutionPolicy Bypass -File `"$work\wait.ps1`""
  $cuts = [ordered]@{
    'before the new version is there' = New-Package 'waits-before-the-new-one-is-there' $run $wait $afterRemoval
    'after the new version runs'      = New-Package 'waits-after-the-new-one-runs' $run $wait $atTheEnd
    'in the rollback'                 = New-Package 'waits-in-the-rollback' $runInRollback $wait $beforeUndo
  }
  # The upgrade that waits in its rollback has to fail first: its service cannot start.
  function Stop-Upgrade([string]$where) {
    Remove-Item -LiteralPath $marker -ErrorAction SilentlyContinue
    if ($where -eq 'in the rollback') { $null = Invoke-Checked icacls.exe @("$env:ProgramData\Trellis\data", '/grant', '*S-1-5-32-545:(OI)(CI)F') }
    $null = Start-Install '/i' $cuts[$where]
    $end = (Get-Date).AddMinutes(4)
    while (-not (Test-Path -LiteralPath $marker)) {
      if ((Get-Date) -gt $end) { Get-Content -LiteralPath $script:log -Tail 60 | Write-Host; throw "the upgrade did not get to the point $where" }
      Start-Sleep -Milliseconds 200
    }
    Get-Process msiexec | Stop-Process -Force
    Start-Sleep 1
    Get-Process -Id ([int](Get-Content -LiteralPath $marker)) -ErrorAction SilentlyContinue | Stop-Process -Force
    if ($where -eq 'in the rollback') {
      $null = Invoke-Checked icacls.exe @("$env:ProgramData\Trellis\data", '/remove', '*S-1-5-32-545')
      if ((Get-Item -LiteralPath $key).GetValue('Environment')) { throw 'the older service has its settings already, so this proves nothing' }
    }
    if (-not (Test-Noted)) { throw "the settings are not noted $where" }
  }
  foreach ($where in $cuts.Keys) {
    foreach ($start in 'auto', 'disabled') {
      Reset-Older $start
      Stop-Upgrade $where
      Install '/i' $new 0
      Assert-Upgrade "after an upgrade was cut off $where, with a service that was $start" '0.0.2' 'Running'
    }
    # The next try fails. Which version is there then depends on where the first one
    # was cut off, but it never runs without its settings, and the one after that is good.
    Reset-Older
    Stop-Upgrade $where
    Install-Over $failsLate 1603
    Write-Host "Cut off $where, then failed: version '$(Get-Listed)', service '$((Get-Service Trellis -ErrorAction SilentlyContinue).Status)', settings noted: $(Test-Noted)"
    Install-Over $new 0
    Assert-Upgrade "after an upgrade was cut off $where and the next one failed" '0.0.2' 'Running'
  }

  # An environment that somebody set after the cut is the newer choice. The rest is
  # still what was noted.
  Reset-Older
  Stop-Upgrade 'in the rollback'
  Set-Environment 18447
  $script:settings = $script:settings -replace '127\.0\.0\.1:18446', '127.0.0.1:18447'
  Install '/i' $new 0
  Assert-Upgrade 'after an environment was set on what a cut-off upgrade left' '0.0.2' 'Running' 18447

  # An uninstall forgets what a cut-off upgrade noted.
  Reset-Older
  Stop-Upgrade 'after the new version runs'
  Install '/x' $new 0
  if (Test-Noted) { throw 'the uninstall left what a cut-off upgrade had noted' }
}
