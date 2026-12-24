$ErrorActionPreference = 'Stop'
$logs = "$env:RUNNER_TEMP\msi-logs"; $null = New-Item -ItemType Directory -Force $logs
$key = 'HKLM:\SYSTEM\CurrentControlSet\Services\Trellis'
$data = "$env:ProgramData\Trellis\data"
function Install([string]$name, [string]$verb, [string]$msi) {
  $code = (Start-Process msiexec.exe -Wait -PassThru -ArgumentList $verb, "`"$PWD\dist\$msi`"", '/qn', '/norestart', 'OPENSETUP=0', '/l*v', "`"$logs\$name.log`"").ExitCode
  Write-Host "msiexec $verb $msi ($name): $code"; $code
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
# 3: what a good upgrade keeps of them, and a failed one after it
$null = Install 'gone3' '/x' 'trellis-selftest.msi'
$null = Install 'fresh4' '/i' 'trellis-selftest.msi'
Set-Operator
sc.exe failure Trellis reset= 3600 actions= restart/60000/restart/120000/restart/300000
$was = Get-Settings
$null = Install 'good' '/i' 'trellis-selftest-newer.msi'
Show-Difference 'good upgrade' $was (Get-Settings)
Get-ChildItem $logs | ForEach-Object { Write-Host $_.Name }
