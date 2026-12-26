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
function Run-Updater([string]$running) {
  # Which version answers while the updater works.
  $watch = Start-ThreadJob { $was = ''; while ($true) { try { $v = (Invoke-RestMethod https://localhost:8446/__version -SkipCertificateCheck -TimeoutSec 2).version } catch { $v = 'nothing' }; if ($v -ne $was) { "$(Get-Date -Format HH:mm:ss.f) $v"; $was = $v }; Start-Sleep -Milliseconds 100 } }
  $said = & "$dist\updater.exe" $dist $running 99.0.1 2>&1 | Out-String
  Stop-Job $watch; Write-Host "ANSWERED: $((Receive-Job $watch) -join ' | ')"; Write-Host $said
  $said
}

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
if ($wrong) { exit 1 }
