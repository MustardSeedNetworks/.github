# After an upgrade that is cut off, does a newer installer leave one entry and a complete
# uninstall? Every line says what was expected before the run.
# For a throwaway runner only: it kills installers.
param([Parameter(Mandatory)][ValidateSet('stop', 'stop-over-today', 'others', 'as-today', 'stop-shown', 'others-shown', 'unreadable')][string]$Case)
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

  Add-Type -Namespace Native -Name Window -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc proc, IntPtr l);
[DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr w, EnumProc proc, IntPtr l);
[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr w, System.Text.StringBuilder s, int n);
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr w, out uint id);
[DllImport("user32.dll")] public static extern bool PostMessage(IntPtr w, uint m, IntPtr a, IntPtr b);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr w);
[DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr w);
[DllImport("user32.dll")] public static extern IntPtr GetParent(IntPtr w);
public delegate bool EnumProc(IntPtr w, IntPtr l);
'@
  # What the installer's own windows say. One that asks to be confirmed is closed. Windows
  # itself asks whether to undo an upgrade that was cut off: yes.
  function Read-Windows([switch]$close) {
    $script:texts = @()
    $ids = @(Get-Process msiexec -ErrorAction SilentlyContinue | ForEach-Object Id)
    $text = { param($w) $b = [Text.StringBuilder]::new(2000); $null = [Native.Window]::GetWindowText($w, $b, 2000); $b.ToString() }
    $null = [Native.Window]::EnumWindows({ param($w, $l)
      [uint32]$id = 0; $null = [Native.Window]::GetWindowThreadProcessId($w, [ref]$id)
      if ($id -in $ids -and [Native.Window]::IsWindowVisible($w)) {
        $said = @(& $text $w); $script:button = [IntPtr]::Zero
        $null = [Native.Window]::EnumChildWindows($w, { param($c, $l) $t = & $text $c; $script:child += @($t); if ($t -eq $script:answer) { $script:button = $c }; $true }, 0)
        $said += $script:child; $script:child = @()
        $script:texts += ($said | Where-Object { $_ }) -join ' / '
        if ($close -and "$said" -match 'newer version|just undone') { $null = [Native.Window]::PostMessage($w, 0x10, 0, 0) }
        if ($close -and "$said" -match 'currently suspended') {
          $null = [Native.Window]::PostMessage($script:button, 0xF5, 0, 0) # BM_CLICK
          $null = [Native.Window]::PostMessage([Native.Window]::GetParent($script:button), 0x111, [Native.Window]::GetDlgCtrlID($script:button), $script:button)
        }
      }
      $true }, 0)
    $script:texts
  }
  $script:child = @(); $script:answer = '&Yes'
  function Go-Shown([string]$verb, [string]$msi) {
    $script:n++
    $p = Start-Process msiexec.exe -PassThru -ArgumentList $verb, "`"$msi`"", '/l*v', "`"$logs\$Case-$($script:n)-shown.log`"", 'OPENSETUP=0', $(if ($verb -eq '/x') { '/qb' } else { '/qf' }) # without /qb Windows asks first
    $null = $p.Handle; $seen = @(); $end = (Get-Date).AddMinutes(4)
    while (-not $p.HasExited) {
      if ((Get-Date) -gt $end) { throw "$verb $msi has not ended; its windows: $($seen -join ' | ')" }
      $seen += Read-Windows -close; Start-Sleep -Milliseconds 300
    }
    $script:said = @($seen | Where-Object { $_ -match 'newer version|just undone|currently suspended' } | Select-Object -Unique)
    $p.ExitCode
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
$shown = $Case -like '*-shown'
function Go-Next([string]$msi) { if ($shown) { $script:said = @(); Go-Shown '/i' $msi } else { Go '/i' $msi } }
# Everything an operator can set, and that the service answers with it.
function Set-Own {
  Set-Environment 18446
  $null = Invoke-Checked sc.exe @('failure', 'Trellis', 'reset=', '3600', 'actions=', 'restart/4000/restart/6000/restart/7000')
  $null = Invoke-Checked sc.exe @('failureflag', 'Trellis', '0')
  $null = Disable-ScheduledTask -TaskName $tasks[1]
  Restart-Service Trellis; Assert-Answer 'before the cut' 18446
  $script:settings = Get-Settings
}
function Expect-Own([string]$when) {
  Assert-Answer $when 18446
  $differ = Compare-Object $script:settings (Get-Settings)
  if ($differ) { $script:wrong++; Write-Host "::error::OTHERWISE $when, other settings: $($differ | Out-String)" } else { Write-Host "AS EXPECTED $when, the settings and tasks are the operator's, and the service answers" }
}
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
        $null = Go '/i' $first; Expect 'the old version' '0.0.1: all'; Set-Own
        Cut $upgrade; Write-Host "after the cut: $(Now)"
        $code = Go-Next $msi
        if ($next -eq 'a newer one' -and $place -ne 'before the old one leaves the list') {
          Expect 'then a newer one, which stops' '0.0.1: all'; Expect-Own 'between the two starts'
          $log = (Get-ChildItem $logs -Filter "$Case-$($script:n)-*").FullName
          if ($shown) { Write-Host "RESULT window: $($script:said -join ' | ')"; if (-not ($script:said -match 'Start this installer again')) { $script:wrong++; Write-Host '::error::OTHERWISE the window does not say it' } }
          $said = Select-String -LiteralPath $log -Pattern 'has just undone an earlier upgrade' -Quiet
          if ($code -ne 1603 -or -not $said) { $script:wrong++; Write-Host "::error::OTHERWISE it ended with $code, and the log says why: $said" }
          $code = Go-Next $msi
        }
        # The newer version is on record by then, so the older one is refused.
        $refused = $next -eq 'the old one' -and $place -eq 'just before the end'
        # With a window that comes before Windows undoes the upgrade, silently after it.
        if ($refused -and $shown) { $msi = $upgrade; $version = '0.0.2' }
        if ($code -ne $(if ($refused) { 1603 } else { 0 })) { $script:wrong++; Write-Host "::error::OTHERWISE it ended with $code" }
        Expect "then $next" "${version}: all"; Expect-Own "after $next"
        Write-Host "ended with $(Go '/x' $msi 'PURGE=1')"; Expect 'then the uninstall' 'none: nothing'
      }
    }
  }
}

switch ($Case) {
  'stop-shown' { Measure-Places 'stop' 'stop' 'a newer one' }
  'others-shown' { Measure-Places 'stop' 'stop' 'the same one', 'the old one' }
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

if ($Case -eq 'unreadable') {
  # A step that fails, as one does that cannot read the list. The install goes on and says so.
  $blind = New-Package 'cannot-read' $run "$env:SystemRoot\System32\cmd.exe /c exit 0" $atTheEnd -of (Get-Package 'stop' '0.0.1') -also "UPDATE ``CustomAction`` SET ``Target`` = 'NoSuchStep' WHERE ``Action`` = 'CheckVersions'"
  Measure-Case 'the list cannot be read' {
    $code = Go '/i' $blind; Expect "an install that ended with $code" '0.0.1: all'
    $line = Select-String -LiteralPath "$logs\$Case-$($script:n)-cannot-read.log" -Pattern 'Not every installed version could be read' | Select-Object -First 1
    Write-Host "RESULT the log: $($line.Line)"
    if (-not $line) { $script:wrong++; Write-Host '::error::OTHERWISE the log says nothing' }
  }
  # Windows cannot start the helper: something else is where it was.
  $blocked = New-Package 'cannot-start' $run "$env:SystemRoot\System32\cmd.exe /c exit 0" $atTheEnd -of (Get-Package 'stop' '0.0.2')
  Set-Content -LiteralPath "$work\not-a-program.txt" -Value 'not a program'
  $installer = New-Object -ComObject WindowsInstaller.Installer
  $database = $installer.OpenDatabase($blocked, 1)
  $view = $database.OpenView("UPDATE ``Binary`` SET ``Data`` = ? WHERE ``Name`` = 'Helper'")
  $record = $installer.CreateRecord(1); $null = $record.SetStream(1, "$work\not-a-program.txt")
  $null = $view.Execute($record); $null = $view.Close(); $null = $database.Commit()
  foreach ($object in $record, $view, $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
  Measure-Case 'the helper cannot start' {
    $null = Go '/i' (Get-Package 'stop' '0.0.1')
    $code = Go '/i' $blocked; Expect "an upgrade that ended with $code" '0.0.1: all'
    $shown = @(Select-String -LiteralPath "$logs\$Case-$($script:n)-cannot-start.log" -Pattern '^Error 17\d\d|Product: .* -- Error' | ForEach-Object Line)
    $shown | ForEach-Object { Write-Host "RESULT $_" }
    if ($code -ne 1603 -or -not ($shown -match 'Error 1721.*did not let') -or ($shown -match 'just undone')) { $script:wrong++; Write-Host '::error::OTHERWISE the text is another one' }
    $null = Go '/x' (Get-Package 'stop' '0.0.1') 'PURGE=1'; Expect 'then the uninstall' 'none: nothing'
  }
}

if ($Case -eq 'as-today') {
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
  # From here on a stop is wanted. None of the installs so far may have had one.
  $alarms = Get-ChildItem $logs -Filter 'as-today-*.log' | Select-String -Pattern 'has just undone an earlier upgrade that was interrupted|Not every installed version could be read' | Where-Object Line -notmatch 'PROPERTY CHANGE|Property\(' 
  if ($alarms) { $script:wrong++; Write-Host "::error::OTHERWISE a false alarm: $($alarms[0].Filename) $($alarms[0].Line)" } else { Write-Host 'RESULT no false alarm' }
  Measure-Case 'today''s package, then the new one' {
    foreach ($how in 'silent', 'window') {
      $null = Go '/i' (Get-Package 'shared' '0.0.1'); $code = if ($how -eq 'window') { Go-Shown '/i' (Get-Package 'stop' '0.0.2') } else { Go '/i' (Get-Package 'stop' '0.0.2') }
      Expect "over today's package, $how, ended with $code" '0.0.2: all'
      $null = Go '/x' (Get-Package 'stop' '0.0.2') 'PURGE=1'; Expect 'then the uninstall' 'none: nothing'
    }
  }
  # On a new computer Windows has found nothing, and the step gets "" for it. Without the
  # quotes it would get one argument too few and end every new install.
  Measure-Case 'an empty list without its quotes' {
    $bare = New-Package 'without-quotes' 19 'never' $atTheEnd -condition '0' -of (Get-Package 'stop' '0.0.1') -also "UPDATE ``CustomAction`` SET ``Target`` = 'CheckUndone [WIX_UPGRADE_DETECTED]' WHERE ``Action`` = 'CheckUndone'"
    $code = Go '/i' $bare; Expect "a new install without the quotes, ended with $code" 'none: nothing'
    if ($code -ne 1603) { $script:wrong++; Write-Host '::error::OTHERWISE it did not fail' }
    $code = Go '/i' (Get-Package 'stop' '0.0.1'); Expect "a new install with them, ended with $code" '0.0.1: all'
    $null = Go '/x' (Get-Package 'stop' '0.0.1') 'PURGE=1'
  }
  # Two older versions, as an earlier installer could leave them: both are found and replaced.
  Measure-Case 'two older versions on record' {
    $beside = New-Package 'beside' 19 'never' $atTheEnd -condition '0' -of (Get-Package 'stop' '0.0.2') -also 'DELETE FROM `Upgrade`', "DELETE FROM ``InstallExecuteSequence`` WHERE ``Action`` = 'CheckUndone'"
    $null = Go '/i' (Get-Package 'stop' '0.0.1'); $null = Go '/i' $beside; Expect 'both' '0.0.1+0.0.2: all'
    $code = Go '/i' (Get-Package 'stop' '0.0.3'); Expect "then a newer one, ended with $code" '0.0.3: all'
    $list = Get-ChildItem $logs -Filter "$Case-$($script:n)-*" | Select-String -Pattern 'WIX_UPGRADE_DETECTED property.*\{.*\};\{' | Select-Object -First 1
    if ($list) { Write-Host "RESULT $($list.Line)" } else { $script:wrong++; Write-Host '::error::OTHERWISE the list does not have both' }
    $null = Go '/x' (Get-Package 'stop' '0.0.3') 'PURGE=1'; Expect 'then the uninstall' 'none: nothing'
  }
  # Whoever answers No gets no install, and can start it again and answer Yes.
  Measure-Case 'cut, then a newer one with a window, and No' {
    $null = Go '/i' (Get-Package 'stop' '0.0.1')
    Cut (New-Package 'waits-no' $run $wait $places['when the old one is gone'].at -of (Get-Package 'stop' '0.0.2'))
    $was = Now
    $script:answer = '&No'; try { $code = Go-Shown '/i' (Get-Package 'stop' '0.0.3') } finally { $script:answer = '&Yes' }
    Write-Host "RESULT after No, ended with $code; window: $($script:said -join ' | ')"; Write-Host "it was $was"; Expect 'after No' '0.0.1: all'
    $code = Go-Shown '/i' (Get-Package 'stop' '0.0.3'); Expect "then again, ended with $code" '0.0.3: all'
    $null = Go '/x' (Get-Package 'stop' '0.0.3') 'PURGE=1'; Expect 'then the uninstall' 'none: nothing'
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
