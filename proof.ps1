$ErrorActionPreference = 'Stop'
$logs = "$env:RUNNER_TEMP\msi-logs"; $null = New-Item -ItemType Directory -Force $logs
$key = 'HKLM:\SYSTEM\CurrentControlSet\Services\Trellis'
$data = "$env:ProgramData\Trellis\data"
function Install([string]$name, [string]$verb, [string]$msi) {
  $from = Get-Date
  $watch = Start-ThreadJob -ArgumentList $key {
    param($key)
    $last = 0
    while ($true) {
      $now = [int](Get-CimInstance Win32_Service -Filter "Name='Trellis'" -ErrorAction SilentlyContinue).ProcessId
      if ($now -ne $last -and $now) {
        $env = (Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue).Environment
        $exe = (Get-Process -Id $now -ErrorAction SilentlyContinue).Path
        "$(Get-Date -Format HH:mm:ss.f) process $now, $(if ($exe) { (Get-FileHash $exe -ErrorAction SilentlyContinue).Hash.Substring(0, 8) }), $(@($env).Where({ $_ }).Count) variables"
      }
      $last = $now
      Start-Sleep -Milliseconds 100
    }
  }
  $p = Start-Process msiexec.exe -PassThru -ArgumentList $verb, "`"$PWD\dist\$msi`"", '/qn', '/norestart', 'OPENSETUP=0', '/l*v', "`"$logs\$name.log`""
  $null = $p.Handle
  if (-not $p.WaitForExit(420000)) { Get-Content "$logs\$name.log" -Tail 40 | Write-Host; throw "$name has not ended after 7 minutes" }
  Start-Sleep 5
  Stop-Job $watch; Receive-Job $watch | ForEach-Object { Write-Host "  START $_" }
  Write-Host "msiexec $verb $msi ($name): $($p.ExitCode) after $([int]((Get-Date) - $from).TotalSeconds) s"
  Write-Host "  installed $((Get-FileHash "$env:ProgramFiles\Trellis\trellisd.exe" -ErrorAction SilentlyContinue).Hash.Substring(0, 8)); noted settings left: $(Test-Path 'HKLM:\SOFTWARE\Mustard Seed Networks\Trellis\ServiceKept'); environment in the log: $([bool](Select-String -Path "$logs\$name.log" -SimpleMatch 'PROOF_ADDR'))"
  $p.ExitCode
}
function Get-Settings {
  $k = Get-Item -LiteralPath $key
  $all = foreach ($n in $k.GetValueNames() | Sort-Object) {
    $v = $k.GetValue($n, $null, 'DoNotExpandEnvironmentNames')
    if ($v -is [byte[]]) { $v = [BitConverter]::ToString($v) } elseif ($v -is [array]) { $v = $v -join '|' }
    "$n ($($k.GetValueKind($n))) = $v"
  }
  $all += (& sc.exe sdshow Trellis | Where-Object { $_ }) | ForEach-Object { "sddl = $_" }
  foreach ($t in 'Trellis Update', 'Trellis Update after start') {
    $x = Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
    $all += "task $t = $($x.State) $($x.Actions.Execute) $($x.Actions.Arguments) battery=$($x.Settings.DisallowStartIfOnBatteries)"
  }
  $all += "path = $([Environment]::GetEnvironmentVariable('Path','Machine') -match 'Trellis')"
  $all += "firewall = $(@(Get-NetFirewallRule -DisplayName 'Trellis web interface' -ErrorAction SilentlyContinue).Count)"
  $all
}
function Show-Difference([string]$case, $was, $is) {
  $d = @(Compare-Object $was $is)
  Write-Host "RESULT $case`: $($d.Count) differences"
  $d | ForEach-Object { Write-Host "  $(if ($_.SideIndicator -eq '<=') { 'before' } else { 'after ' }) $($_.InputObject)" }
}
function Set-Operator {
  Set-ItemProperty -LiteralPath $key -Name Environment -Type MultiString -Value @('PROOF_ADDR=127.0.0.1:1', 'PROOF_DIR=D:\a [b] {c}')
}
function Test-FailedUpgrade([string]$case) {
  Start-Service Trellis -ErrorAction SilentlyContinue
  $was = Get-Settings; Write-Host "BEFORE $case"; $was | ForEach-Object { Write-Host "  $_" }
  icacls $data /grant '*S-1-5-32-545:(OI)(CI)F' | Out-Null
  $null = Install ($case -replace '\W', '-') '/i' 'trellis-selftest-newer.msi'
  icacls $data /remove '*S-1-5-32-545' | Out-Null
  Show-Difference $case $was (Get-Settings)
  Write-Host "  service: $((Get-Service Trellis -ErrorAction SilentlyContinue).Status)"
  sc.exe qfailure Trellis | Select-String 'RESET|RESTART' | ForEach-Object { Write-Host "  $_" }
}
# 1: as installed
$null = Install 'fresh' '/i' 'trellis-selftest.msi'
Test-FailedUpgrade 'as installed'
$null = Install 'gone1' '/x' 'trellis-selftest.msi'
# 2: an operator's environment, recovery and start type
$null = Install 'fresh2' '/i' 'trellis-selftest.msi'
Set-Operator
Test-FailedUpgrade 'environment'
$null = Install 'gone2' '/x' 'trellis-selftest.msi'
$null = Install 'fresh3' '/i' 'trellis-selftest.msi'
Set-Operator
sc.exe failure Trellis reset= 3600 actions= restart/60000/restart/120000/restart/300000
sc.exe config Trellis start= demand
Test-FailedUpgrade 'environment, recovery, start type'
# 3: what a good upgrade keeps of them
$null = Install 'gone3' '/x' 'trellis-selftest.msi'
$null = Install 'fresh4' '/i' 'trellis-selftest.msi'
Set-Operator
sc.exe failure Trellis reset= 3600 actions= restart/60000/restart/120000/restart/300000
$was = Get-Settings
$null = Install 'good' '/i' 'trellis-selftest-newer.msi'
Show-Difference 'good upgrade' $was (Get-Settings)
sc.exe qfailure Trellis | Write-Host
# 4: a stopped service stays stopped when the upgrade fails
$null = Install 'gone4' '/x' 'trellis-selftest-newer.msi'
$null = Install 'fresh5' '/i' 'trellis-selftest.msi'
Set-Operator
Stop-Service Trellis
$was = Get-Settings
icacls $data /grant '*S-1-5-32-545:(OI)(CI)F' | Out-Null
$null = Install 'stopped' '/i' 'trellis-selftest-newer.msi'
icacls $data /remove '*S-1-5-32-545' | Out-Null
Show-Difference 'stopped before' $was (Get-Settings)
Write-Host "  service: $((Get-Service Trellis).Status)"
# 5: the installer is ended midway, then the same again
foreach ($after in 'the old service is gone', 'the new service is there') {
  Write-Host "CUT once $after"
  $null = Install 'gone5' '/x' 'trellis-selftest.msi'
  $null = Install 'fresh6' '/i' 'trellis-selftest.msi'
  Set-Operator
  sc.exe failure Trellis reset= 3600 actions= restart/60000/restart/120000/restart/300000
  $was = Get-Settings
  $p = Start-Process msiexec.exe -PassThru -ArgumentList '/i', "`"$PWD\dist\trellis-selftest-newer.msi`"", '/qn', '/norestart', 'OPENSETUP=0', '/l*v', "`"$logs\cut.log`""
  $until = (Get-Date).AddMinutes(3)
  while ((Test-Path $key) -and (Get-Date) -lt $until) { }
  if ($after -match 'new') { while (-not (Test-Path $key) -and (Get-Date) -lt $until) { } }
  Get-Process msiexec -ErrorAction SilentlyContinue | Stop-Process -Force
  Start-Sleep 5
  Write-Host "  service key: $(Test-Path $key); noted settings: $(Test-Path 'HKLM:\SOFTWARE\Mustard Seed Networks\Trellis\ServiceKept')"
  $null = Install 'again' '/i' 'trellis-selftest-newer.msi'
  Show-Difference "cut, $after, then again" $was (Get-Settings)
  Write-Host "  service: $((Get-Service Trellis -ErrorAction SilentlyContinue).Status)"
  $null = Install 'gone6' '/x' 'trellis-selftest-newer.msi'
}
# 6: the uninstall after a cut removes the noted settings; so does a first install that fails
$note = 'HKLM:\SOFTWARE\Mustard Seed Networks\Trellis\ServiceKept'
$null = Install 'fresh7' '/i' 'trellis-selftest.msi'
$null = New-Item $note; $null = New-ItemProperty $note -Name Was -Value Running
$null = Install 'gone7' '/x' 'trellis-selftest.msi'
# 7: the settings cannot be noted
$null = Install 'fresh8' '/i' 'trellis-selftest.msi'
Set-Operator
$was = Get-Settings; $process = (Get-CimInstance Win32_Service -Filter "Name='Trellis'").ProcessId
$parent = Split-Path $note
$before = Get-Acl $parent; $acl = Get-Acl $parent
$system = New-Object Security.Principal.SecurityIdentifier 'S-1-5-18'
$acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule $system, 'CreateSubKey', 'Deny'))
Set-Acl $parent $acl
$null = Install 'cannot-note' '/i' 'trellis-selftest-newer.msi'
Set-Acl $parent $before
$acl = Get-Acl $parent; $acl.PurgeAccessRules($system); $acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule $system, 'FullControl', 'ContainerInherit', 'None', 'Allow')); Set-Acl $parent $acl
Show-Difference 'cannot be noted' $was (Get-Settings)
Write-Host "  service: $((Get-Service Trellis).Status), the same process: $($process -eq (Get-CimInstance Win32_Service -Filter "Name='Trellis'").ProcessId)"
# 8: they cannot be written back
$deny = Start-ThreadJob -ArgumentList $note {
  param($note)
  while (-not (Get-ItemProperty $note -ErrorAction SilentlyContinue).Was) { Start-Sleep -Milliseconds 20 }
  $acl = Get-Acl $note
  $acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule (New-Object Security.Principal.SecurityIdentifier 'S-1-5-18'), 'ReadKey', 'Deny'))
  Set-Acl $note $acl
  'denied'
}
$from = Get-Date
$null = Install 'cannot-write' '/i' 'trellis-selftest-newer.msi'
Write-Host "  RESULT cannot be written back: $(Receive-Job $deny); service $((Get-Service Trellis).Status), $((Get-Service Trellis).StartType)"
Get-WinEvent -FilterHashtable @{ LogName = 'Application'; StartTime = $from; Level = 2 } -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  RESULT event: $($_.Message)" }
Stop-Job $deny
$acl = Get-Acl $note; $acl.SetSecurityDescriptorSddlForm('O:BAG:SYD:PAI(A;CI;KA;;;SY)(A;CI;KA;;;BA)'); Set-Acl $note $acl
$null = Install 'then-again' '/i' 'trellis-selftest-newer.msi'
Show-Difference 'then again' $was (Get-Settings)
Write-Host "  service: $((Get-Service Trellis).Status)"
Get-ChildItem $logs | ForEach-Object { Write-Host $_.Name }
