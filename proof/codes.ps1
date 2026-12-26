# Does an upgrade that is cut off leave a complete uninstall when each version has its
# own component codes? Every line says what was expected before the run.
# For a throwaway runner only: it kills installers.
param([Parameter(Mandatory)][ValidateSet('gap', 'points', 'two')][string]$Case)
$ErrorActionPreference = 'Stop'
# The hand test's own helpers: everything before its first part.
$text = Get-Content -Raw ./scripts/test-windows-msi-upgrade.ps1
. ([scriptblock]::Create($text.Substring(0, $text.IndexOf("if (`$Part -eq 'failed-upgrade') {")))) -Part cut-off-removal
$shared = "$PWD\dist\shared-0.0.1.msi"; $shared2 = "$PWD\dist\shared-0.0.2.msi"
$own1 = "$PWD\dist\own-0.0.1.msi"; $own2 = "$PWD\dist\own-0.0.2.msi"; $own3 = "$PWD\dist\own-0.0.3.msi"; $again2 = "$PWD\dist\own-0.0.2-rebuilt.msi"
$wrong = 0

# Like a user's silent install, so with the certificate.
$script:n = 0
function Go([string]$verb, [string]$msi, [string[]]$more = @()) {
  $script:n++
  $log = "$logs\$Case-$($script:n)-$([IO.Path]::GetFileNameWithoutExtension($msi)).log"
  $p = Start-Process msiexec.exe -PassThru -ArgumentList (@($verb, "`"$msi`"", '/qn', '/l*v', "`"$log`"") + $more)
  $null = $p.Handle
  if (-not $p.WaitForExit(300000)) { throw "$verb $msi has not ended" }
  $p.ExitCode
}
function Cut([string]$msi) {
  Remove-Item $marker -ErrorAction SilentlyContinue; $null = New-Item $hold -Force
  $script:n++
  $null = Start-Process msiexec.exe -ArgumentList '/i', "`"$msi`"", '/qn', '/l*v', "`"$logs\$Case-$($script:n)-cut.log`""
  $end = (Get-Date).AddMinutes(3)
  while (-not (Test-Path $marker)) { if ((Get-Date) -gt $end) { Remove-Item $hold; throw "$msi did not get to where it waits" }; Start-Sleep -Milliseconds 50 }
  Remove-Item $hold
  Get-Process msiexec | Stop-Process -Force; Start-Sleep 1
  Get-Process -Id ([int](Get-Content $marker)) -ErrorAction SilentlyContinue | Stop-Process -Force
  (Get-Service msiserver).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30))
}
$parts = [ordered]@{
  service     = { (Get-Service Trellis -ErrorAction SilentlyContinue).Status -eq 'Running' }
  stopped     = { $s = Get-Service Trellis -ErrorAction SilentlyContinue; $s -and $s.Status -ne 'Running' }
  program     = { Test-Path "$env:ProgramFiles\Trellis\trellisd.exe" }
  helper      = { Test-Path "$env:ProgramFiles\Trellis\trellis-scanhelper.exe" }
  shortcut    = { Test-Path "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Trellis.lnk" }
  runvalue    = { (Get-Item 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run').GetValue('TrellisScanHelper') }
  firewall    = { Get-NetFirewallRule -DisplayName 'Trellis web interface' -ErrorAction SilentlyContinue }
  tasks       = { Get-ScheduledTask -TaskName 'Trellis*' }
  path        = { [Environment]::GetEnvironmentVariable('Path', 'Machine') -like '*\Trellis*' }
  eventsource = { Test-Path 'HKLM:\SYSTEM\CurrentControlSet\Services\EventLog\Application\Trellis' }
  registry    = { Test-Path 'HKLM:\Software\Mustard Seed Networks\Trellis' }
  certificate = { Get-ChildItem Cert:\LocalMachine\Root | Where-Object Subject -eq 'CN=trellisd' }
  data        = { Test-Path "$env:ProgramData\Trellis" }
}
# "0.0.2: all", "none: nothing", or what is there.
function Now {
  $there = @($parts.Keys | Where-Object { & $parts[$_] })
  $all = @($parts.Keys | Where-Object { $_ -ne 'stopped' })
  $what = if (-not $there) { 'nothing' } elseif (-not (Compare-Object $there $all)) { 'all' } else { "only $($there -join ',')" }
  $listed = (@(Get-Listed) | Sort-Object) -join '+'
  "$(if ($listed) { $listed } else { 'none' }): $what"
}
function Expect([string]$when, [string]$want) {
  $is = Now
  if ($is -eq $want) { Write-Host "AS EXPECTED $when -> $is" } else { $script:wrong++; Write-Host "::error::OTHERWISE $when -> $is, expected $want" }
}
function Measure-Case([string]$name, [scriptblock]$do) {
  Write-Host "--- $name"
  try { Clear-Product; & $do } catch { $script:wrong++; Write-Host "::error::${name}: $_"; Write-Host $_.ScriptStackTrace }
}
function Hold-InGap([string]$name, [string]$of) { New-Package $name $run $wait { param($sequence) (& $sequence 'ProcessComponents') - 1 } -of $of -condition 'REMOVE~="ALL"' }
$sharedWaits = Hold-InGap 'shared-that-waits' $shared
$own1Waits = Hold-InGap 'own-1-that-waits' $own1

if ($Case -eq 'gap') {
  foreach ($old in @{ is = 'shared codes'; msi = $sharedWaits }, @{ is = 'own codes'; msi = $own1Waits }) {
    foreach ($next in @{ is = 'the same installer'; msi = $own2; version = '0.0.2' }, @{ is = 'a newer installer'; msi = $own3; version = '0.0.3' }) {
      Measure-Case "cut in the gap, old with $($old.is), then $($next.is)" {
        $null = Go '/i' $old.msi; Expect 'the old version' '0.0.1: all'
        Cut $own2; Write-Host "after the cut: $(Now)"
        Write-Host "ended with $(Go '/i' $next.msi)"; Expect "then $($next.is)" "$($next.version): all"
        Write-Host "ended with $(Go '/x' $next.msi 'PURGE=1')"; Expect 'then the uninstall' 'none: nothing'
      }
    }
    Measure-Case "cut in the gap, old with $($old.is), then the old one again" {
      $null = Go '/i' $old.msi; Cut $own2; Write-Host "after the cut: $(Now)"
      Write-Host "ended with $(Go '/i' $old.msi)"; Expect 'then the old one' '0.0.1: all'
      Write-Host "ended with $(Go '/x' $old.msi 'PURGE=1')"; Expect 'then the uninstall' 'none: nothing'
    }
  }
  # The fault without the change, seen by the same check.
  Measure-Case 'control: both with shared codes' {
    $null = Go '/i' $sharedWaits; Cut $shared2
    $null = Go '/i' $shared2; Expect 'then the same installer' '0.0.2: all'
    $null = Go '/x' $shared2 'PURGE=1'
    $is = Now; Write-Host "control, the uninstall leaves: $is"
    if ($is -eq 'none: nothing') { $script:wrong++; Write-Host '::error::the control shows no fault, so the cases above prove nothing' }
  }
}

if ($Case -eq 'points') {
  # Can a cut anywhere leave two entries on record? Expected: never, and the same installer
  # always ends with the new version alone.
  $places = [ordered]@{
    'before the old one leaves the list' = @{ of = 'new'; at = { param($sequence) (& $sequence 'InstallExecute') - 1 }; when = '1' }
    'when the old one has left the list and its claims' = @{ of = 'old'; at = { param($sequence) 1 + (& $sequence 'ProcessComponents') }; when = 'REMOVE~="ALL"' }
    'when the old one is gone' = @{ of = 'new'; at = { param($sequence) 1 + (& $sequence 'RemoveExistingProducts') }; when = '1' }
    'when the new files are there' = @{ of = 'new'; at = { param($sequence) 1 + (& $sequence 'InstallServices') }; when = '1' }
    'just before the end' = @{ of = 'new'; at = { param($sequence) (& $sequence 'InstallFinalize') - 1 }; when = '1' }
  }
  $i = 0
  foreach ($old in @{ is = 'shared'; msi = $shared }, @{ is = 'own'; msi = $own1 }) {
    foreach ($place in $places.Keys) {
      $i++; $p = $places[$place]
      $waits = New-Package "waits-$i" $run $wait $p.at -of $(if ($p.of -eq 'old') { $old.msi } else { $own2 }) -condition $p.when
      $first, $upgrade = if ($p.of -eq 'old') { $waits, $own2 } else { $old.msi, $waits }
      Measure-Case "cut $place, old with $($old.is) codes" {
        $null = Go '/i' $first; Cut $upgrade
        $listed = @(Get-Listed); Write-Host "after the cut: $(Now)"
        if ($listed.Count -gt 1) { $script:wrong++; Write-Host "::error::OTHERWISE two entries after the cut: $($listed -join '+')" }
        Write-Host "ended with $(Go '/i' $upgrade)"; Expect 'then the same installer' '0.0.2: all'
        Write-Host "ended with $(Go '/x' $upgrade 'PURGE=1')"; Expect 'then the uninstall' 'none: nothing'
      }
    }
  }
}

if ($Case -eq 'two') {
  # A package that looks for no other version.
  function New-Besides([string]$of, [string]$name) {
    $msi = "$work\$name.msi"; Copy-Item $of $msi
    $installer = New-Object -ComObject WindowsInstaller.Installer; $database = $installer.OpenDatabase($msi, 1)
    $view = $database.OpenView('DELETE FROM `Upgrade`'); $null = $view.Execute(); $null = $view.Close(); $null = $database.Commit()
    foreach ($object in $view, $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
    $msi
  }
  $besides2 = New-Besides $own2 'besides-own-2'
  $sharedBesides = New-Besides $shared2 'besides-shared-2'
  # What has to hold. My guess before the run is that it does not: both own the same paths.
  foreach ($old in @{ is = 'shared'; msi = $shared }, @{ is = 'own'; msi = $own1 }) {
    Measure-Case "two entries, old with $($old.is) codes and new with its own, the older removed" {
      $null = Go '/i' $old.msi; $null = Go '/i' $besides2; Expect 'two entries' '0.0.1+0.0.2: all'
      Write-Host "ended with $(Go '/x' $old.msi)"; Expect 'the older one removed (guess: fails)' '0.0.2: all'
      Write-Host "repair ended with $(Go '/fa' $besides2)"; Expect 'then a repair' '0.0.2: all'
    }
  }
  # Two entries can be on a computer from releases until 2026-12, both with shared codes.
  foreach ($pair in @{ is = 'both with shared codes'; a = $shared; b = $sharedBesides }, @{ is = 'with shared and own codes'; a = $shared; b = $besides2 }) {
    Measure-Case "two entries, $($pair.is), then a newer version" {
      $null = Go '/i' $pair.a; $null = Go '/i' $pair.b; Expect 'two entries' '0.0.1+0.0.2: all'
      Write-Host "ended with $(Go '/i' $own3)"; Expect 'then the newer version' '0.0.3: all'
      Write-Host "ended with $(Go '/x' $own3 'PURGE=1')"; Expect 'then the uninstall' 'none: nothing'
    }
  }
  Measure-Case 'one version built twice' {
    $null = Go '/i' $own2; Write-Host "ended with $(Go '/i' $again2)"; Write-Host "now: $(Now)"
    Write-Host "ended with $(Go '/x' $own2)"; Expect 'the first build removed' '0.0.2: all'
    Write-Host "ended with $(Go '/x' $again2 'PURGE=1')"; Expect 'then the second' 'none: nothing'
  }
  Measure-Case 'the older installer over the newer version' {
    $null = Go '/i' $own2; Write-Host "ended with $(Go '/i' $shared)"; Expect 'refused' '0.0.2: all'
    $null = Go '/i' $own2; Expect 'the same package again' '0.0.2: all'
    Write-Host "repair ended with $(Go '/fa' $own2)"; Expect 'a repair' '0.0.2: all'
    $null = Go '/x' $own2 'PURGE=1'; Expect 'then the uninstall' 'none: nothing'
  }
}
Clear-Product
Write-Host "RESULT ${Case}: $wrong not as expected"
if ($wrong) { exit 1 }
