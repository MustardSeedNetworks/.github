# Ends an update, its undoing or a rollback after each change to the updater's records, then
# does what the next start of the computer does, and looks at what is there. Throwaway runner only.
param([Parameter(Mandatory)][ValidateSet('update', 'undo', 'rollback', 'second', 'download')][string]$Part, [int]$First = 1, [int]$Last = 60)
$ErrorActionPreference = 'Stop'
$place = 'C:\cutproof'
$data = "$env:ProgramData\Widget"
$program = "$env:ProgramFiles\Widget\widget.exe"
$logs = "$env:RUNNER_TEMP\cut-logs"
$null = New-Item -ItemType Directory -Force $logs
$failures = @(); $cuts = 0

function Invoke-Msi([string[]]$arguments) {
  $log = "$logs\msi-$([DateTime]::UtcNow.ToString('HHmmssfff')).log"
  $code = (Start-Process msiexec.exe -Wait -PassThru -ArgumentList ($arguments + '/qn', '/norestart', '/l*v', "`"$log`"")).ExitCode
  if ($code -ne 0) {
    Get-Content $log | Select-String 'Error [0-9]{4}|return value 3' | Select-Object -Last 10 | Out-Host
    Get-Content "$place\widget.log" -Tail 20 -ErrorAction Ignore | Out-Host
    Get-WinEvent -FilterHashtable @{ LogName = 'Application', 'System'; StartTime = (Get-Date).AddMinutes(-6) } -ErrorAction Ignore |
      Where-Object { $_.Message -match 'widget' } | Select-Object -First 12 TimeCreated, ProviderName, Message | Format-List | Out-Host
    throw "msiexec $arguments ended with $code"
  }
}
function Get-Listed { @(Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq 'Widget' } | ForEach-Object DisplayVersion) }
function Get-Answer {
  try { (Invoke-RestMethod "https://127.0.0.1:9123/__version" -SkipCertificateCheck -TimeoutSec 5).version } catch { "none: $($_.Exception.Message)" }
}
function Invoke-Task([string]$name, [int]$seconds = 240) {
  Start-ScheduledTask -TaskName $name
  $end = (Get-Date).AddSeconds($seconds)
  do { Start-Sleep 1; $state = (Get-ScheduledTask -TaskName $name).State } while ($state -eq 'Running' -and (Get-Date) -lt $end)
  if ($state -eq 'Running') { throw "'$name' still runs after $seconds s" }
}
function Get-Settings {
  # What an operator has set, and the task that is not the package's default.
  $service = 'HKLM:\SYSTEM\CurrentControlSet\Services\Widget'
  ((Get-ItemProperty $service).Environment -join ',')
  [Convert]::ToBase64String((Get-ItemProperty $service).FailureActions)
  (Get-Service Widget).StartType
  (Get-NetFirewallRule -DisplayName 'Widget*' | ForEach-Object { "$($_.DisplayName) $($_.Enabled) $($_.Profile)" }) -join ','
}
function Reset-Widget {
  foreach ($found in Get-Listed) {
    $code = (Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq 'Widget' })[0].PSChildName
    Invoke-Msi '/x', $code, 'PURGE=1'
  }
  Get-ChildItem $env:ProgramData -Force -Filter '.widget-*' | Remove-Item -Recurse -Force
  if (Test-Path $data) { Remove-Item $data -Recurse -Force }
  Remove-Item "$place\cut-at", "$place\was-cut", "$place\widget.log" -ErrorAction Ignore
  Set-Content "$place\latest" 'v2.0.0' -NoNewline
  Invoke-Msi '/i', "$place\widget-1.0.0-windows-amd64.msi", 'TRUSTCERT=0', 'OPENSETUP=0'
  Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Widget' -Name Environment -Type MultiString -Value 'PROOF=an operator set this'
  Restart-Service Widget
  Wait-Answer '1.0.0'
  Set-Content "$data\notes.txt" 'written before the update' -NoNewline
}
function Wait-Answer([string]$want) {
  $end = (Get-Date).AddSeconds(30)
  do { $is = Get-Answer; if ($is -eq $want) { return }; Start-Sleep 1 } while ((Get-Date) -lt $end)
  throw "$is answers, want $want"
}
function Invoke-Checked { & $program @args; if ($LASTEXITCODE -ne 0) { throw "widget $args ended with $LASTEXITCODE" } }

# The state of the host before the run that is cut.
function Start-Case {
  Reset-Widget
  switch ($Part) {
    'undo' { Set-Content "$place\latest" 'v3.0.0' -NoNewline } # never healthy
    'rollback' {
      Invoke-Checked ask install
      Invoke-Task 'Widget Update'
      Wait-Answer '2.0.0'
      Set-Content "$data\later.txt" 'written after the update' -NoNewline
    }
  }
  $script:settings = Get-Settings
  Invoke-Checked ask $(if ($Part -eq 'rollback') { 'rollback' } else { 'install' })
}

function Test-Cut([string]$at) {
  Start-Case
  Set-Content "$place\cut-at" $at -NoNewline
  Invoke-Task 'Widget Update'
  if (-not (Test-Path "$place\was-cut")) { return $false }
  $script:cuts++
  $where = Get-Content "$place\was-cut" -Raw
  Write-Host "cut $at, after: $where"
  $left = "program $(Test-Path $program), listed '$(Get-Listed)', service $((Get-Service Widget -ErrorAction Ignore).Status)"
  Write-Host "  left: $left; request waits: $(Test-Path "$data\update-request.json")"
  # The next start of the computer: Windows tries the service, then the task after start runs.
  # What Windows keeps in memory only is gone then, and the updater tells one start from
  # another by that.
  $rounds = 0
  do {
    $rounds++
    Remove-Item 'HKLM:\SOFTWARE\MustardSeedNetworks boot' -Recurse -ErrorAction Ignore
    try { Start-Service Widget } catch { Write-Host "  Windows could not start the service: $($_.Exception.Message)" }
    Invoke-Task 'Widget Update after start'
    Start-Sleep 5
    while ((Get-ScheduledTask -TaskName 'Widget Update').State -eq 'Running') { Start-Sleep 1 }
    $open = @(Get-ChildItem $env:ProgramData -Force -Filter '.widget-update-*' | Where-Object { Test-Path "$($_.FullName)\attempt.json" })
  } while (($open -or (Get-Service Widget -ErrorAction Ignore).Status -ne 'Running') -and $rounds -lt 4)
  Remove-Aside
  Test-Whole "cut $at ($where), after $rounds rounds"
  $true
}

# The nightly run takes a request whose download was cut off. A run cannot delete the program
# it was started as, so the first run after the next start does.
function Remove-Aside {
  if (Test-Path "$data\update-request.json") { Write-Host '  the nightly run'; Invoke-Task 'Widget Update' }
  Remove-Item 'HKLM:\SOFTWARE\MustardSeedNetworks boot' -Recurse -ErrorAction Ignore
  Invoke-Task 'Widget Update after start'
}

function Test-Whole([string]$when) {
  $wrong = @()
  $listed = @(Get-Listed)
  $answers = Get-Answer
  if ($listed.Count -ne 1) { $wrong += "Windows lists '$listed'" }
  if ($answers -ne $listed[0]) { $wrong += "$answers answers, and $($listed[0]) is listed" }
  if ($answers -notin '1.0.0', '2.0.0') { $wrong += "the release that runs is $answers" }
  $said = & $program --version
  if ($said -ne "widget $answers") { $wrong += "the program is '$said'" }
  if ((Get-Content "$data\notes.txt" -Raw) -ne 'written before the update') { $wrong += 'the data from before the update are gone' }
  if ($Part -eq 'rollback' -and $answers -eq '2.0.0' -and -not (Test-Path "$data\later.txt")) { $wrong += 'what was saved since the update is gone, and the later release is still on' }
  $differ = Compare-Object @($script:settings) @(Get-Settings)
  if ($differ) { $wrong += "other settings: $($differ | Out-String)" }
  if (@(Get-ChildItem $env:ProgramData -Force -Filter '.widget-update-*' | Where-Object { Test-Path "$($_.FullName)\attempt.json" })) { $wrong += 'an attempt is still on record' }
  if (Get-ChildItem "$env:ProgramFiles\Widget" -Filter '*.old*') { $wrong += 'the program that was moved aside is still there' }
  if (Get-ChildItem $env:ProgramFiles -Force -Filter 'Widget-setup-*') { $wrong += 'the installer left its folder' }
  $kept = Get-Item 'HKLM:\SOFTWARE\MustardSeedNetworks\ServiceKept' -ErrorAction Ignore
  if ($kept -and $kept.GetValueNames() -contains 'Widget') { $wrong += 'the noted settings are still there' }
  $request = Test-Path "$data\update-request.json"
  $status = Get-Content "$data\update-status.json" -Raw -ErrorAction Ignore
  Write-Host "  now: $answers, request waits: $request, status $status"
  if ($answers -eq '1.0.0' -and $Part -eq 'update' -and -not $request -and $status -notmatch 'rolled_back|failed') { $wrong += 'the request is gone, and the status says nothing of it' }
  Copy-Item "$place\widget.log" "$logs\widget-$Part-$($script:cuts).log"
  if ($wrong) {
    $script:failures += "${when}: $($wrong -join '; ')"
    Write-Host "::error::${when}: $($wrong -join '; ')"
  } else { Write-Host "  OK" }
}

if ($Part -eq 'download') {
  # The updater is ended during its download, by the installed tasks. The time between two
  # runs of the task after start is waited for here, as its trigger needs a real start.
  function Get-Downloads { @(Select-String 'msg=download .*asset=widget-2' "$place\widget.log").Count }
  function Wait-Downloads([int]$count, [int]$seconds) {
    $end = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $end) { if ((Get-Downloads) -eq $count) { return $true }; Start-Sleep 1 }
    $false
  }
  function Stop-Updater { Stop-ScheduledTask 'Widget Update'; Get-Process widget | Where-Object Id -ne (Get-CimInstance Win32_Service -Filter "Name='Widget'").ProcessId | Stop-Process -Force; Start-Sleep 2 }
  function Assert([bool]$good, [string]$what) { if (-not $good) { Get-Content "$place\widget.log" -Tail 40 | Out-Host; throw "not so: $what" }; Write-Host "$([DateTime]::UtcNow.ToString('HH:mm:ss')) $what" }
  Reset-Widget
  $script:settings = Get-Settings
  $request = "$data\update-request.json"
  Set-Content "$place\hang" ''
  Invoke-Checked ask install
  Start-ScheduledTask 'Widget Update'
  Assert (Wait-Downloads 1 60) 'the download is on'
  Stop-Updater
  Assert (Test-Path $request) 'ended there, and the request waits'
  foreach ($round in 1, 2) {
    Remove-Item 'HKLM:\SOFTWARE\MustardSeedNetworks boot' -Recurse -ErrorAction Ignore
    if ($round -eq 2) { Remove-Item "$place\hang" }
    Invoke-Task 'Widget Update after start'
    Assert (-not (Wait-Downloads ($round + 1) 160)) "start ${round}: the first run began no download"
    Invoke-Task 'Widget Update after start'
    Assert (Wait-Downloads ($round + 1) 60) "start ${round}: the next run started the updater"
    if ($round -eq 1) {
      Stop-Updater
      Start-Sleep 160
      Invoke-Task 'Widget Update after start'
      Assert (-not (Wait-Downloads 3 30)) 'ended again, and not begun once more'
      Assert (Test-Path $request) 'the request waits'
    }
  }
  Wait-Answer '2.0.0'
  while ((Get-ScheduledTask -TaskName 'Widget Update').State -eq 'Running') { Start-Sleep 1 }
  Assert (-not (Test-Path $request)) 'the request is answered'
  Remove-Aside
  Test-Whole 'after the download was ended twice'
  if ($failures) { throw ($failures -join "`n") }
  Reset-Widget
  exit 0
}

if ($Part -eq 'second') {
  # The run that settles the first cut is cut as well.
  foreach ($at in '3 1', '4 1', '6 1', '6 3', '9 2', '9 5', '12 2', '12 4' | Select-Object -First $Last) { $null = Test-Cut $at }
} else {
  $ended = $false
  for ($at = $First; $at -le $Last; $at++) { if (-not (Test-Cut "$at")) { $ended = $true; break } }
  if (-not $ended) { Write-Host "::notice::stopped at cut $Last, and there are more" }
  if ($ended) { Remove-Aside; Test-Whole 'without a cut' }
}
if ($cuts -lt 3) { throw "only $cuts cuts, so this proves little" }
Reset-Widget
Write-Host "$cuts cuts, $($failures.Count) with something wrong"
if ($failures) { throw ($failures -join "`n") }
