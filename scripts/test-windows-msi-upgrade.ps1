<#
  What an operator set on the Windows service and the scheduled tasks has to survive
  an upgrade: a good one, one that fails, and one that is cut off. Trellis listens on a port of its
  own here, which only the operator's environment gives it, so an answer there
  proves that the running service has the settings, and one on the default port
  that it ran without them.

  This installs, breaks and kills installers: for a throwaway runner only.
#>
param([Parameter(Mandatory)][ValidateSet('failed-upgrade', 'cut-off-upgrade', 'cut-off-removal')][string]$Part)
$ErrorActionPreference = 'Stop'

$key = 'HKLM:\SYSTEM\CurrentControlSet\Services\Trellis'
# The noted settings, one value for each service.
$kept = 'HKLM:\SOFTWARE\MustardSeedNetworks\ServiceKept'
# Which services a failed upgrade left stopped, until the computer starts again.
$stopped = 'HKLM:\SOFTWARE\MustardSeedNetworks\ServiceStopped'
# How a service started that an upgrade has disabled.
$heldOff = 'HKLM:\SOFTWARE\MustardSeedNetworks\ServiceHeldOff'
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

Add-Type -TypeDefinition @'
using System; using System.IO; using System.Runtime.InteropServices;
namespace SelfTest { public static class Installer {
  delegate int Handler(IntPtr context, uint type, [MarshalAs(UnmanagedType.LPWStr)] string message);
  [DllImport("msi.dll", CharSet = CharSet.Unicode)] static extern IntPtr MsiSetExternalUIW(Handler handler, uint filter, IntPtr context);
  [DllImport("msi.dll")] static extern int MsiSetInternalUI(int level, IntPtr window);
  [DllImport("msi.dll", CharSet = CharSet.Unicode)] static extern uint MsiInstallProductW(string package, string properties);
  [DllImport("msi.dll", CharSet = CharSet.Unicode)] static extern uint MsiEnableLogW(uint mode, string file, uint attributes);
  [DllImport("kernel32.dll")] public static extern uint WTSGetActiveConsoleSessionId();
  // Answers Cancel, as the button does, to the first message after the file is there.
  public static uint InstallAndCancel(string package, string properties, string log, string file) {
    // 2 is Cancel, 1 is OK. Windows wants OK to its two messages about the interface itself.
    Handler handler = (context, type, message) => File.Exists(file) ? 2 : (type >> 24) == 0xC || (type >> 24) == 0xD ? 1 : 0;
    MsiSetInternalUI(2, IntPtr.Zero);
    MsiSetExternalUIW(handler, 0x7FFF, IntPtr.Zero);
    MsiEnableLogW(0x1FFF, log, 0);
    try { return MsiInstallProductW(package, properties); }
    finally { MsiSetExternalUIW(null, 0, IntPtr.Zero); MsiEnableLogW(0, null, 0); GC.KeepAlive(handler); }
  }
} }
'@

function Invoke-Checked([string]$program, [string[]]$arguments) {
  $said = & $program @arguments
  if ($LASTEXITCODE -ne 0) { throw "$program $arguments ended with ${LASTEXITCODE}: $said" }
  $said
}

# A copy of a package, the newer one if none is named, with one more action. Windows takes
# it for the same package, unless it gets codes of its own: a product code and a package code.
function New-Package([string]$name, [int]$type, [string]$command, [scriptblock]$place, [string]$of = $new, [string]$condition = '1', [string[]]$also, [string]$codes) {
  $msi = "$work\$name.msi"
  Copy-Item -LiteralPath $of -Destination $msi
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
  if ($codes) {
    $also += "UPDATE ``Property`` SET ``Value`` = '$codes' WHERE ``Property`` = 'ProductCode'"
    $summary = $database.GetType().InvokeMember('SummaryInformation', 'GetProperty', $null, $database, 1)
    $null = $summary.GetType().InvokeMember('Property', 'SetProperty', $null, $summary, @(9, $codes))
    $null = $summary.Persist()
    $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($summary)
  }
  $at = & $place $sequence
  $source = if ($type -eq 19) { '' } else { 'TARGETDIR' }
  foreach ($change in @($also | Where-Object { $_ }) + @("INSERT INTO ``CustomAction`` (``Action``, ``Type``, ``Source``, ``Target``) VALUES ('SelfTest', $type, '$source', '$command')",
    "INSERT INTO ``InstallExecuteSequence`` (``Action``, ``Condition``, ``Sequence``) VALUES ('SelfTest', '$condition', $at)")) {
    $view = $database.OpenView($change)
    $null = $view.Execute()
    $null = $view.Close()
    $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($view)
  }
  $null = $database.Commit()
  foreach ($object in $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
  $msi
}
# The changes that give a package the component codes of $msi.
function Get-CodesOf([string]$msi) {
  $installer = New-Object -ComObject WindowsInstaller.Installer
  $database = $installer.OpenDatabase($msi, 0)
  $view = $database.OpenView('SELECT `Component`, `ComponentId` FROM `Component`')
  $null = $view.Execute()
  while ($record = $view.Fetch()) {
    $name, $code = 1, 2 | ForEach-Object { $record.GetType().InvokeMember('StringData', 'GetProperty', $null, $record, $_) }
    if ($code) { "UPDATE ``Component`` SET ``ComponentId`` = '$code' WHERE ``Component`` = '$name'" }
    $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($record)
  }
  $null = $view.Close()
  foreach ($object in $view, $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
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

# Each case starts with Reset-Older. The next one runs after a failure too, so that one
# run shows everything that is wrong.
$script:failures = @()
function Test-Case([string]$name, [scriptblock]$case) {
  try { & $case; return } catch {
    $script:failures += $name
    Write-Host "::error::${name}: $_"
    Write-Host $_.ScriptStackTrace
  }
  try { Clear-Product } catch { Write-Host "Cleaning up after '$name' failed too: $_" }
}
function Clear-Product {
  Get-Process msiexec -ErrorAction SilentlyContinue | Stop-Process -Force
  # What was cut off would be undone by the next install, in the middle of its case.
  Remove-Item 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Installer\InProgress' -Recurse -Force -ErrorAction SilentlyContinue
  Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' |
    Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq 'Trellis' } |
    ForEach-Object { Start-Process msiexec.exe -Wait -ArgumentList '/x', $_.PSChildName, 'PURGE=1', '/qn', '/norestart' }
  foreach ($path in "$env:ProgramData\Trellis", "$env:ProgramFiles\Trellis", "$env:ProgramFiles\Trellis - left after removal.txt", $kept, $stopped, $heldOff) {
    if (-not (Test-Path -LiteralPath $path)) { continue }
    if ($path -notlike 'HK*') { $null = takeown.exe /f $path /a /r /d y; $null = icacls.exe $path /grant '*S-1-5-32-544:F' /t /q }
    Remove-Item -LiteralPath $path -Recurse -Force
  }
}

# What a package does that waits: only as long as the test wants to cut it off, because
# Windows runs the same package again afterwards.
$hold = "$work\hold"
$fail = "$work\fail"
Set-Content "$work\wait.ps1" "if (Test-Path '$hold') { Set-Content '$marker' `$PID; Start-Sleep 600 } elseif (Test-Path '$fail') { exit 1 }"
$wait = "$powershell -NoProfile -ExecutionPolicy Bypass -File `"$work\wait.ps1`""
# Starts an upgrade, and ends every installer when it waits.
function Stop-Install([string]$msi) {
  Remove-Item -LiteralPath $marker -ErrorAction SilentlyContinue
  $null = New-Item $hold -Force
  try {
    $null = Start-Install '/i' $msi
    $end = (Get-Date).AddMinutes(4)
    while (-not (Test-Path -LiteralPath $marker)) {
      if ((Get-Date) -gt $end) { Get-Content -LiteralPath $script:log -Tail 60 | Write-Host; throw "$msi did not get to where it waits" }
      Start-Sleep -Milliseconds 200
    }
  } finally { Remove-Item -LiteralPath $hold }
  Get-Process msiexec | Stop-Process -Force
  Start-Sleep 1
  Get-Process -Id ([int](Get-Content -LiteralPath $marker)) -ErrorAction SilentlyContinue | Stop-Process -Force
}

$script:installs = 0
function Start-Install([string]$verb, [string]$msi, [string[]]$more) {
  $script:installs++
  $script:log = "$logs\$Part-$($script:installs)-$([IO.Path]::GetFileNameWithoutExtension($msi)).log"
  $process = Start-Process msiexec.exe -PassThru -ArgumentList (@($verb, "`"$msi`"", '/qn', '/norestart', 'OPENSETUP=0', 'TRUSTCERT=0', '/l*v', "`"$script:log`"") + $more)
  $null = $process.Handle
  $process
}
function Install([string]$verb, [string]$msi, [int]$want, [string[]]$more = @()) {
  $process = Start-Install $verb $msi $more
  if (-not $process.WaitForExit(300000)) { throw "msiexec $verb $msi has not ended after 5 minutes" }
  if ($process.ExitCode -ne $want) {
    Get-Content -LiteralPath $script:log -Tail 60 | Write-Host
    throw "msiexec $verb $msi ended with $($process.ExitCode), want $want"
  }
  $text = Get-Content -Raw -LiteralPath $script:log
  if ($text -notmatch 'MainEngineThread is returning') { throw "$script:log cannot be read, so it proves nothing" }
  if ($text -match '127\.0\.0\.1:1844|\[b\] \{c\}') { throw "$script:log shows the environment" }
}
# An upgrade during which the service must never run without its settings.
function Install-Over([string]$msi, [int]$want, [string[]]$more = @()) {
  $watch = Start-ThreadJob {
    while ($true) {
      $client = [Net.Sockets.TcpClient]::new()
      try { $client.Connect('127.0.0.1', 8446); Get-Date -Format HH:mm:ss.fff; return } catch { Start-Sleep -Milliseconds 100 } finally { $client.Dispose() }
    }
  }
  try { Install '/i' $msi $want $more } finally { Stop-Job $watch }
  $seen = Receive-Job $watch
  Remove-Job $watch
  if ($seen) { throw "the service ran without its settings at $seen" }
}

function Get-Settings {
  $values = Get-Item -LiteralPath $key
  # Without the value a service has no delay either.
  $values.GetValueNames() | Where-Object { $_ -ne 'DelayedAutostart' -or $values.GetValue($_) } | Sort-Object | ForEach-Object { "$_ ($($values.GetValueKind($_))) = $($values.GetValue($_, $null, 'DoNotExpandEnvironmentNames') -join '|')" }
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
function Assert-Upgrade([string]$when, [string]$version, [string]$status, [int]$port = 18446, [switch]$NotesStay) {
  if ((Get-Listed) -ne $version) { throw "$when, Windows lists '$(Get-Listed)', want '$version'" }
  try { (Get-Service Trellis).WaitForStatus($status, '00:00:30') } catch { throw "$when, the service is $((Get-Service Trellis).Status), want $status" }
  Start-Sleep 3
  if ((Get-Service Trellis).Status -ne $status) { throw "$when, the service did not stay $status" }
  $differ = Compare-Object $script:settings (Get-Settings)
  if ($differ) { throw "$when, the service has other settings: $($differ | Out-String)" }
  if ((Test-Noted) -ne $NotesStay) { throw "$when, the noted settings are $(if ($NotesStay) { 'gone' } else { 'still there' })" }
  if (-not $NotesStay -and (Get-ChildItem $env:ProgramFiles -Force -Filter 'Trellis-setup-*')) { throw "$when, the installer left its own folder" }
  if ($status -eq 'Running') { Assert-Answer $when $port }
  Write-Host "OK $when"
}
function Set-Environment([int]$port) {
  Set-ItemProperty -LiteralPath $key -Name Environment -Type MultiString -Value "TRELLIS_ADDR=127.0.0.1:$port", 'MSISMOKE_DIR=D:\a [b] {c} "d"'
}
# The older version, with everything set that an upgrade has to keep.
function Reset-Older([string]$start = 'auto', [string]$status = 'Running', [string]$package = $old) {
  if (Get-Listed) { Install '/x' $(if ((Get-Listed) -eq '0.0.1') { $old } else { $new }) 0 }
  if (Test-Noted) { throw 'the uninstall left the noted settings' }
  Install '/i' $package 0
  $packaged = Get-Settings
  Set-Environment 18446
  $null = Invoke-Checked sc.exe @('failure', 'Trellis', 'reset=', '3600', 'actions=', 'restart/4000/restart/6000/restart/7000')
  $null = Invoke-Checked sc.exe @('failureflag', 'Trellis', '0')
  $null = Disable-ScheduledTask -TaskName $tasks[1]
  Restart-Service Trellis
  $null = Invoke-Checked sc.exe @('config', 'Trellis', 'start=', $start)
  if ($status -eq 'Stopped') { Stop-Service Trellis } else { Assert-Answer 'before the upgrade' 18446 }
  $script:settings = Get-Settings
  foreach ($setting in 'Environment ', 'FailureActions ', 'qfailure ', 'qfailureflag ', 'qc START_TYPE', "task $($tasks[1])") {
    $of = { param($all) ($all | Where-Object { $_.StartsWith($setting) }) -join "`n" }
    if ((& $of $packaged) -eq (& $of $script:settings)) { throw "the test did not change '$setting', so it proves nothing about it" }
  }
}
# What Windows says of a stopped service: 1077 if it has not run since the computer
# started, or since an installer made it.
function Write-ExitCode([string]$when) {
  Write-Host "${when}: Windows gives exit code $((Get-CimInstance Win32_Service -Filter "Name='Trellis'").ExitCode) for the service"
}
function Test-LeftStopped { (Test-Path -LiteralPath $stopped) -and (Get-Item -LiteralPath $stopped).GetValueNames() -contains 'Trellis' }

function Assert-LeftOff([string]$when) {
  $service = Get-Service Trellis
  if ($service.Status -ne 'Stopped' -or $service.StartType -ne 'Disabled') { throw "$when, the service is $($service.Status) and $($service.StartType), want Stopped and Disabled" }
  if (-not (Test-Noted)) { throw "$when, the noted settings are gone" }
}

if ($Part -eq 'failed-upgrade') {
  $failsEarly = New-Package 'fails-before-the-new-one-is-there' 19 'The self-test ends this upgrade.' $atTheEnd
  $failsLate = New-Package 'fails-after-the-new-one-runs' $run "$env:SystemRoot\System32\cmd.exe /c exit 1" $atTheEnd
  # Without Get-Acl, whose module Windows PowerShell does not always find here.
  Set-Content "$work\deny.ps1" @"
trap { Set-Content '$logs\deny.txt' `$_; exit 1 }
`$key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('$($kept.Substring(6))', 'ReadWriteSubTree', 'ReadPermissions, ChangePermissions')
`$acl = `$key.GetAccessControl('Access')
`$system = New-Object Security.Principal.SecurityIdentifier 'S-1-5-18'
`$acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule `$system, 'ReadKey', 'Deny'))
`$key.SetAccessControl(`$acl)
"@
  $cannotRead = New-Package 'cannot-read-the-notes' $run "$powershell -NoProfile -ExecutionPolicy Bypass -File `"$work\deny.ps1`"" $afterRemoval

  foreach ($was in 'auto Running', 'auto Stopped', 'demand Stopped', 'disabled Running') {
    $start, $status = $was.Split(' ')
    Test-Case "a service that was $start and $status" {
      Reset-Older $start $status
      foreach ($msi in $failsEarly, $failsLate) {
        Install-Over $msi 1603
        if ($status -eq 'Stopped') { Write-ExitCode "$was, after a failed upgrade" }
        Assert-Upgrade "a service that was $start and $status, after $([IO.Path]::GetFileNameWithoutExtension($msi))" '0.0.1' $status
      }
      # A good upgrade starts the service to prove the new version, and stops it again
      # if the operator had stopped it.
      Install-Over $new 0
      Assert-Upgrade "a service that was $start and $status, after a good upgrade" '0.0.2' $status
      if (Test-LeftStopped) { throw 'a good upgrade left the note that the service was stopped' }
    }
  }

  # To Windows, a service that waits for its delayed start is one that has not run yet,
  # like one that a failed upgrade left stopped. Without the note, which goes when the
  # computer starts again, it is the first.
  Test-Case 'a service whose delayed start is still to come' {
    Reset-Older 'auto' 'Stopped'
    Install-Over $failsLate 1603
    if (-not (Test-LeftStopped)) { throw 'nothing says that the service was stopped' }
    Remove-Item -LiteralPath $stopped
    Write-ExitCode 'a delayed start that is still to come'
    if ((Get-Service Trellis).Status -ne 'Stopped') { throw 'the service runs already, so this proves nothing' }
    foreach ($msi in $failsLate, $failsLate) {
      Install-Over $msi 1603
      Assert-Upgrade "a service that waited for its delayed start, after $([IO.Path]::GetFileNameWithoutExtension($msi))" '0.0.1' 'Running'
    }
    Install-Over $new 0
    Assert-Upgrade 'a service that waited for its delayed start, after a good upgrade' '0.0.2' 'Running'
  }
  Set-Content "$work\pause.ps1" "Set-Content '$marker' `$PID; Start-Sleep 5"
  # Not at the end: Windows asks nobody between the last step and the point of no return.
  $pauses = New-Package 'pauses-after-the-service-has-started' $run "$powershell -NoProfile -ExecutionPolicy Bypass -File `"$work\pause.ps1`"" { param($sequence) 1 + (& $sequence 'SettleService') }
  Test-Case 'Cancel after the new service has started' {
    Reset-Older
    Remove-Item -LiteralPath $marker -ErrorAction SilentlyContinue
    $script:log = "$logs\$Part-cancel.log"
    $code = [SelfTest.Installer]::InstallAndCancel($pauses, 'OPENSETUP=0 TRUSTCERT=0', $script:log, $marker)
    if ($code -ne 1602) { throw "the installer ended with $code after Cancel, want 1602" }
    Assert-Upgrade 'after Cancel, when the new service had started' '0.0.1' 'Running'
  }

  # With a window the installer has to end before the steps that can take a minute.
  function Get-TrustStep { @(Get-CimInstance Win32_Process -Filter "Name='trellisd.exe'" | Where-Object CommandLine -Match 'install-ca') }
  function Get-Trusted { @(Get-ChildItem Cert:\LocalMachine\Root | Where-Object Subject -Match 'trellis') }
  function Install-InWindow([string]$msi, [string]$window = '/qb', [string]$open = 'OPENSETUP=0') {
    $script:log = "$logs\$Part-window-$([IO.Path]::GetFileNameWithoutExtension($msi)).log"
    $process = Start-Process msiexec.exe -PassThru -ArgumentList '/i', "`"$msi`"", $window, '/norestart', $open, '/l*v', "`"$script:log`""
    $null = $process.Handle
    if (-not $process.WaitForExit(300000)) { throw "$msi has not ended after 5 minutes" }
    if ($process.ExitCode) { throw "$msi ended with $($process.ExitCode)" }
    $script:ended = $process.ExitTime
  }
  $slow = New-Package 'waits-for-a-certificate' 19 'never' $atTheEnd -condition '0' `
    -also "UPDATE ``CustomAction`` SET ``Target`` = '`"[#ProductExe]`" install-ca --wait 60s --cert $work\none.pem & ' WHERE ``Source`` = 'TrustAfter'"
  Test-Case 'the installer ends before the certificate is trusted' {
    Reset-Older
    if (Get-Trusted) { throw 'the certificate is trusted already, so this proves nothing' }
    Install-InWindow $slow
    if (-not (Get-TrustStep)) { throw 'the step that trusts the certificate does not run' }
    Assert-Upgrade 'while the certificate is still waited for' '0.0.2' 'Running'
    Install '/x' $slow 0
    if (Get-TrustStep) { throw 'the uninstall left the step running' }
  }
  Test-Case 'the certificate is trusted after an installer with a window' {
    Reset-Older
    Install-InWindow $new
    $end = (Get-Date).AddSeconds(60)
    while (-not (Get-Trusted)) {
      if ((Get-Date) -gt $end) { throw 'the certificate is not trusted a minute after the installer' }
      Start-Sleep 1
    }
    Assert-Upgrade 'after an installer with a window' '0.0.2' 'Running'
    Install '/x' $new 0
    if (Get-Trusted) { throw 'the uninstall left the certificate trusted' }
  }

  # Whoever uses the computer has to see the page, not the account the installer runs as.
  Test-Case 'the setup page is opened after an installer with a window' {
    Reset-Older
    Get-Process msedge, chrome, firefox -ErrorAction SilentlyContinue | Stop-Process -Force
    Install-InWindow $new '/qf' 'OPENSETUP=1'
    $end = (Get-Date).AddSeconds(90)
    do {
      if ((Get-Date) -gt $end) { throw 'no browser shows the setup page' }
      Start-Sleep -Milliseconds 200
      $page = Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'msedge.exe', 'chrome.exe', 'firefox.exe' -and $_.CommandLine -match 'https://localhost:\d+/setup' } | Select-Object -First 1
    } until ($page)
    # Nothing after the address: the rest has the setup code.
    $address = [regex]::Match($page.CommandLine, 'https://localhost:\d+/setup').Value
    $as = (Invoke-CimMethod -InputObject $page -MethodName GetOwner).User
    $console = [SelfTest.Installer]::WTSGetActiveConsoleSessionId()
    Write-Host "$($page.Name) as $as in session $($page.SessionId), console session $console, $([int]($page.CreationDate - $script:ended).TotalMilliseconds) ms after the installer ended: $address"
    if ($page.SessionId -ne $console -or $as -ne $env:USERNAME) { throw 'the page is not open for the user at the console' }
    if (-not (Get-Trusted)) { throw 'the page opened before the certificate was trusted' }
    Assert-Upgrade 'after an installer that opened the setup page' '0.0.2' 'Running'
    Stop-Process -Id $page.ProcessId -Force
    Install '/x' $new 0
  }

  Test-Case 'an uninstall after a failed upgrade' {
    Reset-Older 'auto' 'Stopped'
    Install-Over $failsLate 1603
    if (-not (Test-LeftStopped)) { throw 'nothing says that the service was stopped' }
    Install '/x' $old 0
    if (Test-LeftStopped) { throw 'the uninstall left the note that the service was stopped' }
  }

  # The service refuses to start over a data folder that Users can change. An install finds
  # that out while the older service runs.
  function Get-ServiceProcess { (Get-CimInstance Win32_Service -Filter "Name='Trellis'").ProcessId }
  $data = "$env:ProgramData\Trellis\data"
  Test-Case 'a data folder that the service would refuse' {
    Reset-Older
    $process = Get-ServiceProcess
    $null = Invoke-Checked icacls.exe @($data, '/grant', '*S-1-5-32-545:(OI)(CI)F')
    $from = Get-Date
    Install-Over $new 1603
    if ((Get-ServiceProcess) -ne $process) { throw 'the install stopped the service' }
    Assert-Upgrade 'after an install that the data folder ended' '0.0.1' 'Running'
    if ((Get-Content -Raw -LiteralPath $script:log) -notmatch 'nothing was changed\. The reason is in the Application event log') { throw 'the log does not say where the reason is' }
    $said = Get-WinEvent -FilterHashtable @{ LogName = 'Application'; ProviderName = 'Trellis'; StartTime = $from } | Where-Object Message -Match 'nothing was installed' | Select-Object -First 1
    if (-not $said) { throw 'the event log does not say why' }
    Write-Host $said.Message
    # It never keeps the product from being removed.
    Install '/x' $old 0
    $null = Invoke-Checked icacls.exe @($data, '/remove', '*S-1-5-32-545', '/t')
    Reset-Older
    Install-Over $new 0
    Assert-Upgrade 'after the data folder was put right' '0.0.2' 'Running'
  }
  # A program that an administrator runs by hand can leave such files. An install repairs
  # them while the service runs.
  $endsAfterCheck = New-Package 'fails-right-after-the-check' $run "$env:SystemRoot\System32\cmd.exe /c exit 1" { param($sequence) 1 + (& $sequence 'CheckFolders') }
  Test-Case 'files that a command left' {
    Reset-Older
    $process = Get-ServiceProcess
    Set-Content "$data\left.tar.gz" 'a backup'
    $left = "$data\left.tar.gz", "$data\certs\server.crt", "$data\certs\server.key"
    foreach ($file in $left) {
      $null = Invoke-Checked icacls.exe @($file, '/grant', "${env:USERNAME}:F")
      if ("$(icacls.exe $file)" -notmatch [regex]::Escape($env:USERNAME)) { throw "$file is as before, so this proves nothing" }
    }
    Install-Over $endsAfterCheck 1603
    if ((Get-ServiceProcess) -ne $process) { throw 'the install stopped the service' }
    foreach ($file in $left) {
      if ("$(icacls.exe $file)" -match [regex]::Escape($env:USERNAME)) { throw "$file was not repaired" }
    }
    # The older service reads its certificate and key again.
    Restart-Service Trellis
    Assert-Upgrade 'after a repair without an upgrade' '0.0.1' 'Running'
    $null = Invoke-Checked icacls.exe @("$data\certs\server.crt", '/grant', "${env:USERNAME}:F")
    Install-Over $new 0
    Assert-Upgrade 'after an upgrade over files that a command left' '0.0.2' 'Running'
  }

  # The new service refuses to start, and so does the older one until that is put right. It
  # has its settings all the same, the notes are gone, and the log says that it has to be
  # started by hand.
  Test-Case 'a new service that does not start' {
    Reset-Older
    $null = Invoke-Checked icacls.exe @($data, '/grant', '*S-1-5-32-545:(OI)(CI)F')
    # The updater looks at the folders itself, so its package does not.
    Install-Over $new 1603 'UPDATER=1'
    if ((Get-Service Trellis).Status -eq 'Running') { throw 'the older service runs over a data folder that Users can change, so this proves nothing' }
    $differ = Compare-Object $script:settings (Get-Settings)
    if ($differ) { throw "the older service did not start, and has other settings: $($differ | Out-String)" }
    if (Test-Noted) { throw 'the older service did not start, and the noted settings are still there' }
    if ((Get-Content -Raw -LiteralPath $script:log) -notmatch 'by hand') { throw 'the log does not say that the older service has to be started by hand' }
    $null = Invoke-Checked icacls.exe @("$env:ProgramData\Trellis\data", '/remove', '*S-1-5-32-545')
    Start-Service Trellis
    Assert-Upgrade 'after an upgrade whose service did not start' '0.0.1' 'Running'
  }

  # A service that does not stop must not be started by the rollback either.
  Test-Case 'a service that does not stop' {
    Reset-Older
    $process = Get-Process -Id (Get-CimInstance Win32_Service -Filter "Name='Trellis'").ProcessId
    $failed = [SelfTest.Process]::NtSuspendProcess($process.Handle)
    if ($failed) { throw "the service could not be held: $failed" }
    Install-Over $failsLate 1603
    Assert-Upgrade 'after a failed upgrade of a service that did not stop' '0.0.1' 'Running'
  }

  # The notes cannot be read: once, then once more, and each time a later install
  # uses what was noted first.
  Test-Case 'notes that cannot be read' {
    Reset-Older
    foreach ($next in $failsLate, $new) {
      $from = Get-Date
      Install-Over $cannotRead 1603
      Assert-LeftOff 'when the settings could not be put back'
      $why = Get-WinEvent -FilterHashtable @{ LogName = 'Application'; StartTime = $from; Level = 2 } -ErrorAction SilentlyContinue | Where-Object Message -Match 'Trellis.*settings'
      if (-not $why) { throw 'the event log does not say why the service is off' }
      # Set-Acl cannot open such a key.
      $locked = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($kept.Substring(6), 'ReadWriteSubTree', 'ReadPermissions, ChangePermissions')
      $acl = $locked.GetAccessControl('Access')
      $acl.SetSecurityDescriptorSddlForm('D:PAI(A;CI;KA;;;SY)(A;CI;KA;;;BA)', 'Access')
      $locked.SetAccessControl($acl)
      $locked.Dispose()
      if ($next -eq $new) {
        Install-Over $next 0
        Assert-Upgrade 'after a good upgrade that followed' '0.0.2' 'Running'
      } else {
        Install-Over $next 1603
        Assert-Upgrade 'after a failed upgrade that followed' '0.0.1' 'Running'
      }
    }
  }

  # The installer's own program fails before anything is changed, and the message says so.
  Test-Case 'the first step fails' {
    Reset-Older
    $msi = New-Package 'the-first-step-fails' 19 'never' $atTheEnd -condition '0' -also "UPDATE ``CustomAction`` SET ``Target`` = 'NoSuchStep' WHERE ``Action`` = 'Place'"
    Install-Over $msi 1603
    if (-not (Get-Content -Raw -LiteralPath $script:log).Contains("Error 1722. The installer's own program failed, and nothing was changed.")) { throw 'the message does not say that nothing was changed' }
    Assert-Upgrade 'after an upgrade whose first step failed' '0.0.1' 'Running'
  }

  # Windows neither stops nor starts the service then, because it installs no files.
  function Install-Again([int]$want, [string[]]$more = @()) {
    Install-Over $old $want $more
    if ((Get-Content -Raw -LiteralPath $script:log) -notmatch 'Component: Binary; .*Request: Null') { throw 'Windows installed the files again, so this proves nothing' }
  }
  foreach ($was in 'auto Running', 'auto Stopped', 'disabled Running') {
    $start, $status = $was.Split(' ')
    Test-Case "the same package again, with a service that was $start and $status" {
      Reset-Older $start $status
      Install-Again 0
      Assert-Upgrade "after the same package again, with a service that was $start and $status" '0.0.1' $status
    }
  }
  Test-Case 'the same package again, and the service does not start' {
    Reset-Older
    $null = Invoke-Checked icacls.exe @("$env:ProgramData\Trellis\data", '/grant', '*S-1-5-32-545:(OI)(CI)F')
    # As under the product's updater, which looks at the folders itself.
    Install-Again 1603 'UPDATER=1'
    if ((Get-Service Trellis).Status -eq 'Running') { throw 'the service runs over a data folder that Users can change, so this proves nothing' }
    $differ = Compare-Object $script:settings (Get-Settings)
    if ($differ) { throw "the service has other settings: $($differ | Out-String)" }
    if ((Get-Content -Raw -LiteralPath $script:log) -notmatch 'start the service, which ran before') { throw 'the log does not say that the service did not start' }
    $null = Invoke-Checked icacls.exe @("$env:ProgramData\Trellis\data", '/remove', '*S-1-5-32-545')
    Start-Service Trellis
    Assert-Upgrade 'after the same package again, whose service did not start' '0.0.1' 'Running'
  }

  $leftFile = "$env:ProgramFiles\Trellis - left after removal.txt"
  function Assert-Said([string]$text) {
    $said = Get-Content -Raw -LiteralPath $leftFile
    if (-not $said.Contains($text)) { throw "$leftFile does not say '$text': $said" }
    if (Get-Listed) { throw "Windows still lists '$(Get-Listed)'" }
  }
  # The message says what helps, so the test does that.
  Test-Case 'an uninstall without the installer''s own program' {
    Clear-Product
    $msi = New-Package 'no-program-to-remove-with' 19 'never' $atTheEnd -condition '0' -also "UPDATE ``CustomAction`` SET ``Target`` = 'NoSuchStep' WHERE ``Action`` = 'PlaceToRemove'"
    Install '/i' $msi 0
    Install '/x' $msi 1603
    Assert-Said 'nobody asked whether an update was unfinished'
    if (Test-Path -LiteralPath $key) { throw 'the uninstall left the service' }
    Install '/i' $new 0
    Install '/x' $new 0 @('PURGE=1')
    if (Test-Path -LiteralPath $leftFile) { throw "$leftFile is still there" }
    if (Get-ScheduledTask -TaskName 'Trellis*') { throw 'the scheduled tasks are still there' }
    Write-Host 'OK an uninstall without the installer''s own program'
  }

  # Windows keeps a removed service on its list for as long as a program has it open.
  Test-Case 'an uninstall while a program has the service open' {
    Clear-Product
    Install '/i' $new 0
    $service = Get-Service Trellis
    $open = $service.ServiceHandle
    $file = [IO.File]::Open("$env:ProgramData\Trellis\held.txt", 'Create', 'ReadWrite', 'None')
    try {
      Install '/x' $new 1603 @('PURGE=1')
      if ($open.IsClosed -or -not (Test-Path -LiteralPath $key)) { throw 'the service is off the list, so this proves nothing' }
      Assert-Said "$env:ProgramData\Trellis could not be removed"
    } finally { $file.Dispose(); $open.Dispose(); $service.Dispose() }
    Remove-Item -LiteralPath $leftFile
    Remove-Item -LiteralPath "$env:ProgramData\Trellis" -Recurse -Force
    if (Test-Path -LiteralPath $key) { throw 'the service is still there' }
    Write-Host 'OK an uninstall while a program has the service open'
  }
}

if ($Part -eq 'cut-off-upgrade') {
  $failsLate = New-Package 'fails-after-the-new-one-runs' $run "$env:SystemRoot\System32\cmd.exe /c exit 1" $atTheEnd
  $cuts = [ordered]@{
    'before the new version is there' = New-Package 'waits-before-the-new-one-is-there' $run $wait $afterRemoval
    'after the new version runs'      = New-Package 'waits-after-the-new-one-runs' $run $wait $atTheEnd
    # It fails before its service starts, for which Windows Installer would wait minutes.
    'in the rollback'                 = New-Package 'waits-in-the-rollback' $runInRollback $wait $beforeUndo -also "UPDATE ``CustomAction`` SET ``Target`` = 'NoSuchStep' WHERE ``Action`` = 'WriteService'"
  }
  function Stop-Upgrade([string]$where) {
    Stop-Install $cuts[$where]
    if ($where -eq 'in the rollback') {
      if ((Get-Item -LiteralPath $key).GetValue('Environment')) { throw 'the older service has its settings already, so this proves nothing' }
    }
    if (-not (Test-Noted)) { throw "the settings are not noted $where" }
  }
  # When the new version is registered already, Windows goes on with the package that
  # registered it, and refuses one of another name.
  $late = 'after the new version runs'
  foreach ($where in $cuts.Keys) {
    $again = if ($where -eq $late) { $cuts[$where] } else { $new }
    foreach ($start in 'auto', 'disabled') {
      Test-Case "cut off $where, $start" {
        Reset-Older $start
        Stop-Upgrade $where
        Install '/i' $again 0
        Assert-Upgrade "after an upgrade was cut off $where, with a service that was $start" '0.0.2' 'Running'
      }
    }
    # The next try fails, and Windows undoes both. The older version runs with its
    # settings again, and the one after that is good.
    Test-Case "cut off $where, then failed" {
      Reset-Older
      Stop-Upgrade $where
      if ($where -eq $late) {
        $null = New-Item $fail
        try { Install-Over $again 1603 } finally { Remove-Item -LiteralPath $fail }
      } else { Install-Over $failsLate 1603 }
      # Windows does not go on with a rollback, so the notes then stay for the next try.
      Assert-Upgrade "after an upgrade was cut off $where and the next one failed" '0.0.1' 'Running' -NotesStay:($where -eq 'in the rollback')
      Install-Over $new 0
      Assert-Upgrade "after an upgrade was cut off $where and the one after the next was good" '0.0.2' 'Running'
    }
  }

  Test-Case 'cut off twice, then failed twice' {
    Reset-Older
    Stop-Upgrade $late
    Stop-Install $cuts[$late]
    $null = New-Item $fail
    try {
      foreach ($try in 'third', 'fourth') {
        Install-Over $cuts[$late] 1603
        Assert-Upgrade "after the $try try, with two cut off before" '0.0.1' 'Running'
      }
    } finally { Remove-Item -LiteralPath $fail }
    Install-Over $new 0
    Assert-Upgrade 'after the fifth try, which was good' '0.0.2' 'Running'
  }

  # Windows has planned to start the failed service again in ten minutes, and nothing takes
  # that back. So the installer disables the service, and has to put its start type back.
  $stops = New-Package 'waits-after-the-service-is-stopped' $run $wait { param($sequence) (& $sequence 'InstallExecute') - 1 }
  function Reset-Failed([string]$start) {
    Reset-Older $start
    $null = Invoke-Checked sc.exe @('failure', 'Trellis', 'reset=', '3600', 'actions=', 'restart/600000')
    $script:settings = Get-Settings
    Stop-Process -Id (Get-CimInstance Win32_Service -Filter "Name='Trellis'").ProcessId -Force
    (Get-Service Trellis).WaitForStatus('Stopped', '00:00:15')
  }
  function Test-HeldOff { (Test-Path -LiteralPath $heldOff) -and (Get-Item -LiteralPath $heldOff).GetValueNames() -contains 'Trellis' }
  function Assert-Released([string]$when, [string]$version) {
    Assert-Upgrade $when $version 'Running'
    if (Test-HeldOff) { throw "$when, the record that the service is disabled is still there" }
  }
  foreach ($start in 'auto', 'demand') {
    Test-Case "a restart is planned, $start" {
      Reset-Failed $start
      Install-Over $new 0
      if ((Get-Content -Raw -LiteralPath $script:log) -notmatch 'so it is disabled until the upgrade is done') { throw 'the log does not say that the service was disabled' }
      Assert-Released "after an upgrade while a restart was planned, with a service that was $start" '0.0.2'
    }
    Test-Case "a restart is planned, $start, failed" {
      Reset-Failed $start
      Install-Over $failsLate 1603
      Assert-Released "after a failed upgrade while a restart was planned, with a service that was $start" '0.0.1'
    }
    Test-Case "a restart is planned, $start, cut off" {
      Reset-Failed $start
      Stop-Install $stops
      if ((Get-Service Trellis).StartType -ne 'Disabled' -or -not (Test-HeldOff)) { throw "after the cut the service is $((Get-Service Trellis).StartType), and its start type is $(if (Test-HeldOff) { 'on' } else { 'not on' }) record" }
      Install-Over $new 0
      Assert-Released "after an upgrade was cut off while a restart was planned, with a service that was $start" '0.0.2'
    }
  }

  # Windows can say that it goes on with an install when there is none to undo. The
  # notes of an earlier try stay then, but only until the next good upgrade.
  Test-Case 'told to go on, with nothing cut off' {
    Reset-Older
    Stop-Upgrade 'before the new version is there'
    $noted, $kind = (Get-Item -LiteralPath $kept).GetValue('Trellis'), (Get-Item -LiteralPath $kept).GetValueKind('Trellis')
    Install-Over $failsLate 1603
    Assert-Upgrade 'before the install that is told to go on' '0.0.1' 'Running'
    if (-not (Test-Path -LiteralPath $kept)) { $null = New-Item $kept -Force }
    $notes = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($kept.Substring(6), 'ReadWriteSubTree', 'ChangePermissions, TakeOwnership')
    $rights = [Security.AccessControl.RegistrySecurity]::new()
    $rights.SetSecurityDescriptorSddlForm('O:BAD:PAI(A;CI;KA;;;SY)(A;CI;KA;;;BA)')
    $notes.SetAccessControl($rights)
    $notes.Dispose()
    Set-ItemProperty -LiteralPath $kept -Name Trellis -Type $kind -Value $noted
    Install '/i' $failsLate 1603 'RESUME=1'
    if (-not (Test-Noted)) { throw 'the notes are gone, so this proves nothing' }
    if ((Get-Listed) -ne '0.0.1') { throw "Windows lists '$(Get-Listed)', want '0.0.1'" }
    $differ = Compare-Object $script:settings (Get-Settings)
    if ($differ) { throw "the older version has other settings: $($differ | Out-String)" }
    Assert-Answer 'after an install that was told to go on' 18446
    # The installer's own folder stays then too, and nobody else may write to it.
    $itsOwn = @(Get-ChildItem $env:ProgramFiles -Force -Filter 'Trellis-setup-*')
    if ($itsOwn.Count -ne 1) { throw "$($itsOwn.Count) folders of the installer are there, want 1" }
    foreach ($path in @($itsOwn) + @(Get-ChildItem -LiteralPath $itsOwn[0].FullName -Recurse -Force) | ForEach-Object FullName) {
      $acl = Get-Acl -LiteralPath $path
      Write-Host "RIGHTS $path $($acl.Sddl)"
      $who = @($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value) + @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) | ForEach-Object { $_.IdentityReference.Value })
      if ($who | Where-Object { $_ -notin 'S-1-5-18', 'S-1-5-32-544' }) { throw "others than administrators and the system have rights on $path" }
    }
    Install-Over $new 0
    Assert-Upgrade 'after an install that was told to go on, and a good one' '0.0.2' 'Running'
  }

  # A second download has another name. Windows refuses it once and puts the older
  # version back, and then takes it.
  Test-Case 'cut off, then installed from a file of another name' {
    Reset-Older
    Stop-Upgrade $late
    Install '/i' $new 1603
    Assert-Upgrade 'after a file of another name was refused' '0.0.1' 'Running'
    Install '/i' $new 0
    Assert-Upgrade 'after the file of another name was tried again' '0.0.2' 'Running'
  }

  # An environment that somebody set after the cut is the newer choice. The rest is
  # still what was noted.
  Test-Case 'an environment set after the cut' {
    Reset-Older
    Stop-Upgrade 'in the rollback'
    Set-Environment 18447
    $script:settings = $script:settings -replace '127\.0\.0\.1:18446', '127.0.0.1:18447'
    Install '/i' $new 0
    Assert-Upgrade 'after an environment was set on what a cut-off upgrade left' '0.0.2' 'Running' 18447
  }

  # An uninstall forgets what a cut-off upgrade noted, and the next install starts afresh.
  Test-Case 'an uninstall after the cut, and a new install' {
    if (Get-Listed) { Install '/x' $(if ((Get-Listed) -eq '0.0.1') { $old } else { $new }) 0 }
    Install '/i' $new 0
    $packaged = Get-Settings
    Install '/x' $new 0
    Reset-Older
    if (-not (Compare-Object $packaged $script:settings)) { throw 'the operator set nothing, so this proves nothing' }
    Stop-Upgrade $late
    Install '/x' $new 0
    if (Test-Noted) { throw "the uninstall left what a cut-off upgrade had noted" }
    if (Get-ChildItem $env:ProgramFiles -Force -Filter 'Trellis-setup-*') { throw 'the uninstall left the installer''s own folder' }
    Install '/i' $new 0
    $differ = Compare-Object $packaged (Get-Settings)
    if ($differ) { throw "a new install after a cut-off upgrade does not have the package's own settings: $($differ | Out-String)" }
    if (Test-Noted) { throw 'the new install left notes' }
    Assert-Answer 'after a new install that followed a cut-off upgrade' 8446
    Write-Host 'OK a new install after a cut-off upgrade and an uninstall'
    Install '/x' $new 0
  }
}

# The older version's removal takes it off Windows' list first and removes its files
# last. Whoever is cut off between the two installs again, and has to be able to remove
# everything afterwards.
if ($Part -eq 'cut-off-removal') {
  $removing = 'REMOVE~="ALL"'
  # Still on the list, and just off it.
  $listed = New-Package 'waits-before-the-older-one-goes' $run $wait { param($sequence) (& $sequence 'InstallExecute') - 1 }
  $unlisted = New-Package 'older-that-waits-when-it-is-off-the-list' $run $wait { param($sequence) 1 + (& $sequence 'ProcessComponents') } -of $old -condition $removing
  # Between leaving the list and giving up its files, Windows needs some milliseconds of
  # its own. A power cut there can hit any package, so the test makes the moment longer.
  $orphans = New-Package 'older-that-waits-with-its-files-still-owned' $run $wait { param($sequence) (& $sequence 'ProcessComponents') - 1 } -of $old -condition $removing

  function Stop-Removal([string]$older, [string]$newer, [bool]$stillListed) {
    Reset-Older 'auto' 'Running' $older
    Stop-Install $newer
    if ([bool](Get-Listed) -ne $stillListed) { throw "after the cut Windows lists '$(Get-Listed)', so this proves nothing" }
  }
  function Get-Left {
    if (Get-Listed) { "the entry in Windows' list" }
    if (Test-Path -LiteralPath $key) { 'the service' }
    foreach ($path in "$env:ProgramFiles\Trellis", "$env:ProgramData\Trellis") { if (Test-Path -LiteralPath $path) { $path } }
    Get-ScheduledTask -TaskName 'Trellis*' | ForEach-Object { "the task $($_.TaskName)" }
  }
  function Assert-RemovesAll([string]$when) {
    Install '/x' $new 0 @('PURGE=1')
    $left = @(Get-Left)
    if ($left) { throw "${when}, the uninstall left $($left -join ', ')" }
    Write-Host "OK ${when}, the uninstall removed everything"
  }

  Test-Case 'cut off before the older version leaves the list' {
    Stop-Removal $old $listed $true
    Install '/i' $new 0
    Assert-Upgrade 'after a cut before the older version left the list' '0.0.2' 'Running'
    Assert-RemovesAll 'after a cut before the older version left the list'
  }
  Test-Case 'cut off after the older version left the list' {
    Stop-Removal $unlisted $new $false
    Install '/i' $new 0
    Assert-Upgrade 'after a cut when the older version had left the list' '0.0.2' 'Running'
    Assert-RemovesAll 'after a cut when the older version had left the list'
  }
  Test-Case 'cut off before the older version gives up its files' {
    Stop-Removal $orphans $new $false
    Install '/i' $new 0
    Assert-Upgrade 'after a cut before the older version gave up its files' '0.0.2' 'Running'
    Assert-RemovesAll 'after a cut before the older version gave up its files'
  }
  # The packages released until 2026-12 have the same component codes in every version. The
  # same cut between two of them leaves files that no uninstall of theirs removes. The next
  # version has to take them over and remove them.
  $shared = New-Package 'has-the-codes-of-the-older-one' 19 'never' $atTheEnd -condition '0' -codes '{0A6B7C1E-52D9-4F3B-9E84-1D7C3A9F2B60}' -also (@(Get-CodesOf $old) +
    "UPDATE ``Property`` SET ``Value`` = '0.0.1' WHERE ``Property`` = 'ProductVersion'")
  Test-Case 'files without an owner' {
    Stop-Removal $orphans $shared $false
    Install '/i' $shared 0
    Assert-Upgrade 'after a cut between two versions with the same codes' '0.0.1' 'Running'
    Install '/i' $new 0
    if (-not (Select-String -LiteralPath $script:log -Pattern 'Disallowing uninstallation of component' -Quiet)) { throw 'the upgrade found no files that are still owned, so this proves nothing' }
    Assert-Upgrade 'after the next version was installed over files without an owner' '0.0.2' 'Running'
    Assert-RemovesAll 'after the next version was installed over files without an owner'
  }

  # Windows undoes the cut-off upgrade only after the newer installer has looked for older
  # versions, so that has to stop. The next try finds the older version.
  $other = New-Package 'an-upgrade-of-its-own' $run $wait $afterRemoval -codes '{B2C41D7E-9A05-4E6B-8F13-52C7D0E8A146}'
  Test-Case 'cut off, then a newer installer' {
    Stop-Removal $old $other $false
    Install '/i' $new 1603
    $why = 'Error 1722. Windows has just undone an earlier upgrade that was interrupted. Start this installer again to finish.'
    if (-not (Select-String -LiteralPath $script:log -SimpleMatch $why -Quiet)) { throw "the log does not say '$why'" }
    Assert-Upgrade 'after the newer installer stopped' '0.0.1' 'Running'
    Install '/i' $new 0
    Assert-Upgrade 'after the newer installer was started again' '0.0.2' 'Running'
    Assert-RemovesAll 'after a cut and a newer installer'
  }
}

if ($script:failures) { throw "failed: $($script:failures -join '; ')" }
