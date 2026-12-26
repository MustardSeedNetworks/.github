# After an upgrade that is cut off, does a newer installer leave one entry and a complete
# uninstall? Every line says what was expected before the run.
# For a throwaway runner only: it kills installers.
param([Parameter(Mandatory)][ValidateSet('stop', 'stop-over-today', 'others', 'as-today')][string]$Case)
$ErrorActionPreference = 'Stop'
# The hand test's own helpers: everything before its first part.
$text = Get-Content -Raw ./scripts/test-windows-msi-upgrade.ps1
. ([scriptblock]::Create($text.Substring(0, $text.IndexOf("if (`$Part -eq 'failed-upgrade') {")))) -Part cut-off-removal
function Get-Package([string]$kind, [string]$version) { "$PWD\dist\$kind-$version.msi" }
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

# Waits at five places of the upgrade, and once where the old one has left the list and
# still has its claims.
$places = [ordered]@{
  'before the old one leaves the list' = @{ of = 'new'; at = { param($sequence) (& $sequence 'InstallExecute') - 1 }; when = '1' }
  'when the old one has left the list, not its claims' = @{ of = 'old'; at = { param($sequence) (& $sequence 'ProcessComponents') - 1 }; when = 'REMOVE~="ALL"' }
  'when the old one has left the list and its claims' = @{ of = 'old'; at = { param($sequence) 1 + (& $sequence 'ProcessComponents') }; when = 'REMOVE~="ALL"' }
  'when the old one is gone' = @{ of = 'new'; at = { param($sequence) 1 + (& $sequence 'RemoveExistingProducts') }; when = '1' }
  'when the new files are there' = @{ of = 'new'; at = { param($sequence) 1 + (& $sequence 'InstallServices') }; when = '1' }
  'just before the end' = @{ of = 'new'; at = { param($sequence) (& $sequence 'InstallFinalize') - 1 }; when = '1' }
}
$i = 0
function Measure-Places([string]$old, [string]$new, [string[]]$nexts) {
  foreach ($place in $places.Keys) {
    $script:i++; $p = $places[$place]
    $of = if ($p.of -eq 'old') { Get-Package $old '0.0.1' } else { Get-Package $new '0.0.2' }
    $waits = New-Package "waits-$($script:i)" $run $wait $p.at -of $of -condition $p.when
    $first, $upgrade = if ($p.of -eq 'old') { $waits, (Get-Package $new '0.0.2') } else { (Get-Package $old '0.0.1'), $waits }
    foreach ($next in $nexts) {
      $msi, $version = switch ($next) {
        'a newer one' { (Get-Package $new '0.0.3'), '0.0.3' }
        'the same one' { $upgrade, '0.0.2' }
        'the old one' { $first, '0.0.1' }
      }
      Measure-Case "old $old, new $new, cut $place, then $next" {
        $null = Go '/i' $first; Expect 'the old version' '0.0.1: all'
        Cut $upgrade; Write-Host "after the cut: $(Now)"
        $code = Go '/i' $msi
        if ($next -eq 'a newer one' -and $place -ne 'before the old one leaves the list') {
          Expect 'then a newer one, which stops' '0.0.1: all'
          $said = Select-String -LiteralPath "$logs\$Case-$($script:n)-$([IO.Path]::GetFileNameWithoutExtension($msi)).log" -Pattern 'has just undone an earlier upgrade' -Quiet
          if ($code -ne 1603 -or -not $said) { $script:wrong++; Write-Host "::error::OTHERWISE it ended with $code, and the log says why: $said" }
          $code = Go '/i' $msi
        }
        if ($code) { $script:wrong++; Write-Host "::error::OTHERWISE it ended with $code" }
        Expect "then $next" "${version}: all"
        Write-Host "ended with $(Go '/x' $msi 'PURGE=1')"; Expect 'then the uninstall' 'none: nothing'
      }
    }
  }
}

switch ($Case) {
  'stop' {
    Measure-Places 'stop' 'stop' 'a newer one'
    # The undone upgrade puts a version back that is newer than the installer.
    $waits = New-Package 'waits-0.0.3' $run $wait $places['when the old one is gone'].at -of (Get-Package 'stop' '0.0.3')
    Measure-Case 'cut on the way from 0.0.2 to 0.0.3, then 0.0.1' {
      $null = Go '/i' (Get-Package 'stop' '0.0.2'); Cut $waits; Write-Host "after the cut: $(Now)"
      foreach ($try in 'first', 'second') {
        $code = Go '/i' (Get-Package 'stop' '0.0.1'); Expect "the $try try ended with $code" '0.0.2: all'
        if ($code -ne 1603) { $script:wrong++; Write-Host "::error::OTHERWISE the $try try ended with $code" }
      }
      $null = Go '/x' (Get-Package 'stop' '0.0.2') 'PURGE=1'; Expect 'then the uninstall' 'none: nothing'
    }
  }
  'stop-over-today' { Measure-Places 'shared' 'stop' 'a newer one' }
  'others' { Measure-Places 'stop' 'stop' 'the same one', 'the old one'; Measure-Places 'shared' 'stop' 'the same one', 'the old one' }
}

if ($Case -eq 'as-today') {
  Add-Type -Namespace Native -Name Window -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc proc, IntPtr l);
[DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr w, EnumProc proc, IntPtr l);
[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr w, System.Text.StringBuilder s, int n);
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr w, out uint id);
[DllImport("user32.dll")] public static extern bool PostMessage(IntPtr w, uint m, IntPtr a, IntPtr b);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr w);
public delegate bool EnumProc(IntPtr w, IntPtr l);
'@
  # What the installer's own windows say. One that asks to be confirmed is closed.
  function Read-Windows([switch]$close) {
    $script:texts = @()
    $ids = @(Get-Process msiexec -ErrorAction SilentlyContinue | ForEach-Object Id)
    $text = { param($w) $b = [Text.StringBuilder]::new(2000); $null = [Native.Window]::GetWindowText($w, $b, 2000); $b.ToString() }
    $null = [Native.Window]::EnumWindows({ param($w, $l)
      [uint32]$id = 0; $null = [Native.Window]::GetWindowThreadProcessId($w, [ref]$id)
      if ($id -in $ids -and [Native.Window]::IsWindowVisible($w)) {
        $said = @(& $text $w)
        $null = [Native.Window]::EnumChildWindows($w, { param($c, $l) $script:child += @(& $text $c); $true }, 0)
        $said += $script:child; $script:child = @()
        $script:texts += ($said | Where-Object { $_ }) -join ' / '
        if ($close -and "$said" -match 'newer version|just undone') { $null = [Native.Window]::PostMessage($w, 0x10, 0, 0) }
      }
      $true }, 0)
    $script:texts
  }
  $script:child = @()
  function Go-Shown([string]$verb, [string]$msi) {
    $script:n++
    $p = Start-Process msiexec.exe -PassThru -ArgumentList $verb, "`"$msi`"", '/l*v', "`"$logs\$Case-$($script:n)-shown.log`"", 'OPENSETUP=0', $(if ($verb -eq '/x') { '/qb' } else { '/qf' }) # without /qb Windows asks first
    $null = $p.Handle; $seen = @(); $end = (Get-Date).AddMinutes(4)
    while (-not $p.HasExited) {
      if ((Get-Date) -gt $end) { throw "$verb $msi has not ended; its windows: $($seen -join ' | ')" }
      $seen += Read-Windows -close; Start-Sleep -Milliseconds 300
    }
    $script:said = @($seen | Where-Object { $_ -match 'newer version|just undone' } | Select-Object -Unique)
    $p.ExitCode
  }
  function Get-Pid { (Get-CimInstance Win32_Service -Filter "Name='Trellis'").ProcessId }
  foreach ($kind in 'shared', 'stop') {
    foreach ($shown in $false, $true) {
      $how = "$kind, $(if ($shown) { 'with a window' } else { 'silent' })"
      $run1 = if ($shown) { ${function:Go-Shown} } else { ${function:Go} }
      Measure-Case $how {
        $times = @()
        foreach ($step in @('/i', '0.0.1', 'install'), @('/i', '0.0.2', 'upgrade'), @('/fa', '0.0.2', 'repair')) {
          $began = Get-Date; $code = & $run1 $step[0] (Get-Package $kind $step[1]); $times += "$($step[2]) $([int]((Get-Date) - $began).TotalSeconds) s"
          Write-Host "$($step[2]) ended with $code"; Expect "$how, $($step[2])" "$($step[1]): all"
        }
        $before = Get-Pid; $script:said = @()
        $code = & $run1 '/i' (Get-Package $kind '0.0.1')
        Write-Host "RESULT $how, downgrade ended with $code; service $before then $(Get-Pid); window: $($script:said -join ' | ')"
        if ($code -ne 1603 -or $before -ne (Get-Pid)) { $script:wrong++; Write-Host "::error::OTHERWISE $how, the downgrade ended with $code, or the service changed" }
        $log = Get-ChildItem $logs -Filter "$Case-*" | Sort-Object LastWriteTime | Select-Object -Last 1
        if (-not (Select-String -LiteralPath $log.FullName -Pattern 'A newer version of Trellis is already installed' -Quiet)) { $script:wrong++; Write-Host "::error::OTHERWISE $how, the log does not say why" }
        Expect "$how, after the refused downgrade" '0.0.2: all'
        $began = Get-Date; $code = & $run1 '/x' (Get-Package $kind '0.0.2'); $times += "uninstall $([int]((Get-Date) - $began).TotalSeconds) s"
        Write-Host "uninstall ended with $code; now $(Now)"
        if ((Get-Listed) -or (Now) -ne 'none: only data') { $script:wrong++; Write-Host "::error::OTHERWISE $how, the uninstall leaves $(Now), expected only the data" }
        Write-Host "RESULT $how times: $($times -join ', ')"
      }
    }
  }
  Measure-Case 'cut, then a newer one with a window' {
    $null = Go '/i' (Get-Package 'stop' '0.0.1')
    Cut (New-Package 'waits-shown' $run $wait $places['when the old one is gone'].at -of (Get-Package 'stop' '0.0.2'))
    foreach ($want in '0.0.1: all', '0.0.3: all') {
      $script:said = @(); $code = Go-Shown '/i' (Get-Package 'stop' '0.0.3')
      Write-Host "RESULT with a window, ended with $code; window: $($script:said -join ' | ')"
      Expect 'with a window' $want
      if (($want -like '0.0.1*') -ne [bool]($script:said -match 'Start this installer again')) { $script:wrong++; Write-Host '::error::OTHERWISE the window says something else' }
    }
    $null = Go '/x' (Get-Package 'stop' '0.0.3') 'PURGE=1'; Expect 'then the uninstall' 'none: nothing'
  }
}
Clear-Product
Write-Host "RESULT ${Case}: $wrong not as expected"
if ($wrong) { exit 1 }
