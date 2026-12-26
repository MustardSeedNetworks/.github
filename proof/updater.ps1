# An upgrade from A to B by hand is cut off late. B runs, and updates itself to C.
param([string]$Then = '0')
$ErrorActionPreference = 'Stop'
$text = Get-Content -Raw ./scripts/test-windows-msi-upgrade.ps1
. ([scriptblock]::Create($text.Substring(0, $text.IndexOf("if (`$Part -eq 'failed-upgrade') {")))) -Part cut-off-removal
$dist = "$PWD\dist"; $wrong = 0
$a, $b, $c = "$dist\released.msi", "$dist\trellisd-99.0.0-windows-amd64.msi", "$dist\trellisd-99.0.1-windows-amd64.msi"
$data = "$env:ProgramData\Trellis\data"
function Check([string]$what, [bool]$good, $is) { if ($good) { Write-Host "RESULT as expected: $what ($is)" } else { $script:wrong++; Write-Host "::error::OTHERWISE $what ($is)" } }
function Go([string]$verb, [string]$msi, [string[]]$more = @()) {
  $script:installs++
  $p = Start-Process msiexec.exe -PassThru -Wait -ArgumentList (@($verb, "`"$msi`"", '/qn', '/norestart', 'OPENSETUP=0', '/l*v', "`"$logs\updater-$($script:installs).log`"") + $more)
  $p.ExitCode
}
function Get-Version { try { (Invoke-RestMethod https://localhost:8446/__version -SkipCertificateCheck -TimeoutSec 3).version } catch { 'nothing' } }
function Wait-Version([string]$want) { for ($i = 0; $i -lt 40; $i++) { $v = Get-Version; if ($v.TrimStart('v') -eq $want) { return $v }; Start-Sleep 2 }; $v }
function Show-State {
  Get-ChildItem $data -Force | ForEach-Object Name | Sort-Object | Join-String -Separator ' ' | ForEach-Object { "DATA $_" } | Write-Host
  Get-ChildItem "$env:ProgramData\Trellis" -Force -Recurse -Depth 2 -ErrorAction SilentlyContinue | Where-Object FullName -notlike "$data\*" | ForEach-Object { "BESIDE $($_.FullName)" } | Write-Host
}
function Run-Updater([string]$running, [string]$from = $dist) {
  # Which version answers while the updater works.
  $watch = Start-ThreadJob { $was = ''; while ($true) { try { $v = (Invoke-RestMethod https://localhost:8446/__version -SkipCertificateCheck -TimeoutSec 2).version } catch { $v = 'nothing' }; if ($v -ne $was) { "$(Get-Date -Format HH:mm:ss.f) $v"; $was = $v }; Start-Sleep -Milliseconds 100 } }
  $script:runs++; $out = "$logs\run-$($script:runs)"
  # Not through a pipe: a child that lives on would hold it open.
  $p = Start-Process "$dist\updater.exe" -PassThru -ArgumentList "`"$from`"", $running, '99.0.1' -RedirectStandardOutput "$out.out" -RedirectStandardError "$out.err"
  $null = $p.Handle
  if (-not $p.WaitForExit(720000)) { Write-Host '::error::OTHERWISE the updater does not end'; Stop-Process -Id $p.Id -Force }
  $said = "$(Get-Content -Raw "$out.err")$(Get-Content -Raw "$out.out")"
  Get-ChildItem "$env:ProgramData\Trellis" -Recurse -Force -Filter *.log -ErrorAction SilentlyContinue | ForEach-Object { Copy-Item -LiteralPath $_.FullName "$out-$($_.Name)" }
  Stop-Job $watch; Write-Host "ANSWERED: $((Receive-Job $watch) -join ' | ')"; Write-Host $said
  if ($said -match '(?m)^HANGS') {
    Get-WinEvent -FilterHashtable @{ LogName = 'Application'; StartTime = (Get-Date).AddMinutes(-8) } -ErrorAction SilentlyContinue | Where-Object ProviderName -match 'Msi|Trellis' | ForEach-Object { "EVENT $($_.TimeCreated.ToString('HH:mm:ss')) $($_.ProviderName) $($_.Id) $($_.Message -replace '\s+', ' ')" } | Write-Host
    Show-State; throw 'the updater did not end'
  }
  $said
}

$script:i = 0
$waits = New-Package 'waits-late' $run $wait $atTheEnd -of $b
Check 'A installs' ((Go '/i' $a) -eq 0) (Get-Listed)
Check 'A answers' ((Wait-Version $env:RELEASED).TrimStart('v') -eq $env:RELEASED) (Get-Version)
Set-Content "$data\note.txt" 'from A'
Stop-Install $waits
Check 'after the cut B is there' ((& "$env:ProgramFiles\Trellis\trellisd.exe" version | Out-String) -match '99\.0\.0') (Get-Service Trellis).Status
if ((Get-Service Trellis).Status -ne 'Running') { Start-Service Trellis }
Check 'B answers' ((Wait-Version '99.0.0').TrimStart('v') -eq '99.0.0') (Get-Version)
Set-Content "$data\note.txt" 'from B'
Write-Host "on record after the cut: '$(Get-Listed)'"; Show-State

$said = Run-Updater '99.0.0'
Check 'the update is undone, and says why' ($said -match 'OUTCOME rolled_back cause="cut_short"' -and $said -match 'undid an earlier installation' -and $said -match 'tries it again') ''
Check 'B is back' ((Wait-Version '99.0.0').TrimStart('v') -eq '99.0.0' -and (Get-Listed) -eq '99.0.0') "$(Get-Version), listed $(Get-Listed)"
Check 'with its data' ((Get-Content "$data\note.txt") -eq 'from B') (Get-Content "$data\note.txt")
Check 'nothing is held' (-not (Test-Path "$data\update-undone.json")) ''
Check 'the tasks are there' (@(Get-ScheduledTask -TaskName 'Trellis*').Count -eq 2) ''
Show-State

$said = Run-Updater '99.0.0'
Check 'the next update installs C' ($said -match 'OUTCOME installed') ''
Check 'C answers, alone on record' ((Wait-Version '99.0.1').TrimStart('v') -eq '99.0.1' -and (Get-Listed) -eq '99.0.1') "$(Get-Version), listed $(Get-Listed)"
Check 'with the data' ((Get-Content "$data\note.txt") -eq 'from B') (Get-Content "$data\note.txt")
Check 'nothing is held' (-not (Test-Path "$data\update-undone.json")) ''
Show-State
Check 'the uninstall' ((Go '/x' $c 'PURGE=1') -eq 0 -and -not (Get-Listed) -and -not (Test-Path "$env:ProgramFiles\Trellis\trellisd.exe")) (Get-Listed)

# The update itself is cut off, as by a power cut. The next runs try the same version again,
# and it may not stay held for something that was not its fault.
foreach ($place in 'when the older version is gone', 'just before the end') {
  Write-Host "== the update is cut off $place"
  $script:i++; $cut = "$PWD\cut-$($script:i)"; $null = New-Item -ItemType Directory $cut
  Copy-Item $b $cut
  Copy-Item (New-Package "waits-c-$($script:i)" $run $wait $(if ($place -like 'when*') { $afterRemoval } else { $atTheEnd }) -of $c) "$cut\$(Split-Path $c -Leaf)"
  Check 'B installs' ((Go '/i' $b) -eq 0) (Get-Listed)
  Check 'B answers' ((Wait-Version '99.0.0').TrimStart('v') -eq '99.0.0') (Get-Version)
  Set-Content "$data\note.txt" 'from B'
  Remove-Item -LiteralPath $marker -ErrorAction SilentlyContinue; $null = New-Item $hold -Force
  $updater = Start-Process "$dist\updater.exe" -PassThru -ArgumentList "`"$cut`"", '99.0.0', '99.0.1' -RedirectStandardError "$logs\cut-$($script:i).err" -RedirectStandardOutput "$logs\cut-$($script:i).out"
  $end = (Get-Date).AddMinutes(5)
  while (-not (Test-Path -LiteralPath $marker) -and -not $updater.HasExited -and (Get-Date) -lt $end) { Start-Sleep -Milliseconds 100 }
  Check 'it got to the cut' (Test-Path -LiteralPath $marker) "updater ended: $($updater.HasExited)"
  if (-not $updater.HasExited) { Stop-Process -Id $updater.Id -Force }
  Get-Process msiexec | Stop-Process -Force
  Remove-Item -LiteralPath $hold
  if (Test-Path -LiteralPath $marker) { Get-Process -Id ([int](Get-Content $marker)) -ErrorAction SilentlyContinue | Stop-Process -Force }
  (Get-Service msiserver).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30))
  Write-Host "on record after the cut: '$(Get-Listed)'"; Show-State
  foreach ($try in 1..3) {
    # Like the task after a start: the program that is there, or the one moved aside.
    $exe = "$env:ProgramFiles\Trellis\trellisd.exe"
    if (-not (Test-Path $exe)) {
      # As roots' ensureProgram: the task starts the one moved aside, which first copies
      # itself back under its name.
      Check 'the program moved aside and its record are there' ((Test-Path "$exe.old") -and (Test-Path "$exe.old.json")) (Get-ChildItem (Split-Path $exe) | ForEach-Object Name | Join-String -Separator ' ')
      Copy-Item "$exe.old" $exe
    }
    $is = if ((Test-Path $exe) -and ((& $exe version | Out-String) -match '99\.0\.1')) { '99.0.1' } else { '99.0.0' }
    $said = Run-Updater $is $cut
    Write-Host "RESULT try $try after the cut, run by ${is}: $(($said -split "`r?`n" | Where-Object { $_ -match '^(OUTCOME|ERROR)' }) -join ' '); answers $(Get-Version), listed '$(Get-Listed)', held $(Test-Path "$data\update-undone.json")"
    if ($try -eq 1 -and $place -like 'when*') {
      Check 'one cut is a cut, not a failure' ($said -match 'OUTCOME rolled_back cause="cut_short"' -and $said -notmatch 'update.installed_unknown') ''
      Check 'the older version is back, with its data' ((Wait-Version '99.0.0').TrimStart('v') -eq '99.0.0' -and (Get-Listed) -eq '99.0.0' -and (Get-Content "$data\note.txt") -eq 'from B') (Get-Listed)
    }
    if ((Get-Version).TrimStart('v') -eq '99.0.1' -and (Get-Listed) -eq '99.0.1') { break }
  }
  Check 'C is there in the end' ((Wait-Version '99.0.1').TrimStart('v') -eq '99.0.1' -and (Get-Listed) -eq '99.0.1') "try $try, $(Get-Version), listed $(Get-Listed)"
  Check 'with the data' ((Get-Content "$data\note.txt") -eq 'from B') (Get-Content "$data\note.txt")
  Check 'nothing is held' (-not (Test-Path "$data\update-undone.json")) ''
  $on = if ((Get-Listed) -eq '99.0.0') { $b } else { $c }
  Check 'the uninstall' ((Go '/x' $on 'PURGE=1') -eq 0 -and -not (Get-Listed)) (Get-Listed)
  Clear-Product
}
if ($wrong) { exit 1 }
