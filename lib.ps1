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
  Write-Host "  installed $("$((Get-FileHash "$env:ProgramFiles\Trellis\trellisd.exe" -ErrorAction SilentlyContinue).Hash)".PadRight(8).Substring(0, 8)); noted settings left: $(Test-Path 'HKLM:\SOFTWARE\Mustard Seed Networks\Trellis\ServiceKept'); environment in the log: $([bool](Select-String -Path "$logs\$name.log" -SimpleMatch 'PROOF_ADDR'))"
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
  $null = Install ($case -replace '\W', '-') '/i' 'trellis-broken.msi'
  Show-Difference $case $was (Get-Settings)
  Write-Host "  service: $((Get-Service Trellis -ErrorAction SilentlyContinue).Status)"
  sc.exe qfailure Trellis | Select-String 'RESET|RESTART' | ForEach-Object { Write-Host "  $_" }
}
$note = 'HKLM:\SOFTWARE\Mustard Seed Networks\Trellis\ServiceKept'
