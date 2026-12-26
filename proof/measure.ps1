# What Windows Installer does with Cancel, a cut and a second installer while a commit
# step runs. For a throwaway runner only.
param([Parameter(Mandatory)][ValidateSet('cancel', 'cut', 'second', 'window', 'nowait', 'control', 'real')][string]$Part)
$ErrorActionPreference = 'Stop'
$old = "$PWD\dist\trellis-selftest.msi"; $new = "$PWD\dist\trellis-selftest-newer.msi"; $other = "$PWD\dist\other.msi"
$work = "$env:RUNNER_TEMP\measure"; $logs = "$env:RUNNER_TEMP\msi-logs"
$null = New-Item -ItemType Directory -Force $work, $logs
$hold = "$work\hold"; $marker = "$work\waiting"; $release = "$work\release"
$key = 'HKLM:\SYSTEM\CurrentControlSet\Services\Trellis'
$inProgress = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Installer\InProgress'
Set-Content "$work\wait.ps1" @"
if (Test-Path '$hold') {
  Set-Content '$marker' `$PID
  `$end = (Get-Date).AddSeconds([int](Get-Content '$hold'))
  while ((Get-Date) -lt `$end -and -not (Test-Path '$release')) { Start-Sleep -Milliseconds 200 }
}
"@
$command = "`"$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe`" -NoProfile -ExecutionPolicy Bypass -File `"$work\wait.ps1`""

Add-Type -TypeDefinition @'
using System; using System.IO; using System.Runtime.InteropServices; using System.Text; using System.Collections.Generic; using System.Threading;
public static class Msi {
  delegate int Handler(IntPtr context, uint type, [MarshalAs(UnmanagedType.LPWStr)] string message);
  [DllImport("msi.dll", CharSet = CharSet.Unicode)] static extern IntPtr MsiSetExternalUIW(Handler handler, uint filter, IntPtr context);
  [DllImport("msi.dll")] static extern int MsiSetInternalUI(int level, IntPtr window);
  [DllImport("msi.dll", CharSet = CharSet.Unicode)] static extern uint MsiInstallProductW(string package, string properties);
  [DllImport("msi.dll", CharSet = CharSet.Unicode)] static extern uint MsiEnableLogW(uint mode, string file, uint attributes);
  // Answers Cancel to whatever Windows Installer says while the file cancel is there, as its button does.
  public static uint Install(string package, string properties, string log, string cancel, List<string> said) {
    bool cancelled = false;
    Handler handler = (context, type, message) => {
      bool now = File.Exists(cancel);
      lock (said) said.Add(DateTime.Now.ToString("HH:mm:ss.fff") + " " + (type >> 24).ToString("X") + (now ? " CANCEL " : " ") + message);
      if (!now) return (type >> 24) == 0xC || (type >> 24) == 0xD ? 1 : 0;
      cancelled = true; return 2;
    };
    MsiSetInternalUI(2, IntPtr.Zero);
    MsiSetExternalUIW(handler, 0x7FFF, IntPtr.Zero);
    MsiEnableLogW(0x1FFF, log, 0);
    uint code = MsiInstallProductW(package, properties);
    MsiSetExternalUIW(null, 0, IntPtr.Zero); GC.KeepAlive(handler);
    lock (said) said.Add("answered Cancel: " + cancelled);
    return code;
  }
}
public static class Win {
  delegate bool Each(IntPtr window, IntPtr parameter);
  [DllImport("user32.dll")] static extern bool EnumWindows(Each each, IntPtr parameter);
  [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent, Each each, IntPtr parameter);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowTextW(IntPtr window, StringBuilder text, int size);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassNameW(IntPtr window, StringBuilder text, int size);
  [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr window);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
  [DllImport("user32.dll")] static extern bool PostMessageW(IntPtr window, uint message, IntPtr w, IntPtr l);
  static string Text(IntPtr w) { var s = new StringBuilder(1024); GetWindowTextW(w, s, 1024); return s.ToString(); }
  static string Class(IntPtr w) { var s = new StringBuilder(256); GetClassNameW(w, s, 256); return s.ToString(); }
  // Lists every window of the process; presses the button press if it is not empty.
  public static List<string> Look(uint process, string press) {
    var seen = new List<string>();
    EnumWindows((w, p) => { uint of; GetWindowThreadProcessId(w, out of); if (of != process || !IsWindowVisible(w)) return true;
      seen.Add("window [" + Class(w) + "] " + Text(w));
      EnumChildWindows(w, (c, q) => { if (!IsWindowVisible(c)) return true; seen.Add("  [" + Class(c) + "] enabled=" + IsWindowEnabled(c) + " " + Text(c));
        if (press != "" && Text(c).Replace("&", "") == press && IsWindowEnabled(c)) { PostMessageW(c, 0x00F5, IntPtr.Zero, IntPtr.Zero); seen.Add("  pressed " + press); } return true; }, IntPtr.Zero);
      return true; }, IntPtr.Zero);
    return seen;
  }
}
'@

# The newer package with one more step, run as the package's own are, through WixQuietExec.
# 1 is a DLL in the package, 64 ignores a failure, 1024 is deferred, 2048 as the system, 512 a commit.
function New-Package([string]$name, [string]$kind) {
  $msi = "$work\$name.msi"
  Copy-Item -LiteralPath $new -Destination $msi
  $installer = New-Object -ComObject WindowsInstaller.Installer
  $database = $installer.OpenDatabase($msi, 1)
  $at = { param($action)
    $view = $database.OpenView("SELECT ``Sequence`` FROM ``InstallExecuteSequence`` WHERE ``Action`` = '$action'"); $null = $view.Execute(); $record = $view.Fetch()
    $record.GetType().InvokeMember('IntegerData', 'GetProperty', $null, $record, 1); $null = $view.Close()
    foreach ($object in $record, $view) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) } }
  $source, $target = 'Wix4UtilCA_X64', 'WixQuietExec'
  if ($kind -eq 'commit') { $type = 1 + 64 + 1024 + 2048 + 512; $sequence = (& $at 'ForgetServiceAtEnd') - 1 }
  elseif ($kind -eq 'nowait') {
    # A program that the installer starts and does not wait for: 34, and 128 with 64.
    $type = 34 + 64 + 128 + 1024 + 2048 + 512; $sequence = (& $at 'ForgetServiceAtEnd') - 1
    $source, $target = 'TARGETDIR', $command
  }
  elseif ($kind -eq 'before the last') { $type = 1 + 64 + 1024 + 2048; $sequence = (& $at 'SettleService') - 1 }
  else { $type = 1 + 64 + 1024 + 2048; $sequence = (& $at 'InstallFinalize') - 1 }
  foreach ($change in "INSERT INTO ``CustomAction`` (``Action``, ``Type``, ``Source``, ``Target``) VALUES ('SelfTest', $type, '$source', '$target')",
    "INSERT INTO ``CustomAction`` (``Action``, ``Type``, ``Source``, ``Target``) VALUES ('SetSelfTest', 51, 'SelfTest', '$command')",
    "INSERT INTO ``InstallExecuteSequence`` (``Action``, ``Condition``, ``Sequence``) VALUES ('SetSelfTest', '1', $((& $at 'CostFinalize') + 1))",
    "INSERT INTO ``InstallExecuteSequence`` (``Action``, ``Condition``, ``Sequence``) VALUES ('SelfTest', '1', $sequence)") {
    $view = $database.OpenView($change); $null = $view.Execute(); $null = $view.Close(); $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($view)
  }
  $null = $database.Commit()
  foreach ($object in $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
  Write-Host "$name waits at sequence $sequence, type $type"
  $msi
}
function Run([string[]]$arguments) {
  $script:n++; $log = "$logs\$Part-$($script:n).log"
  $process = Start-Process msiexec.exe -PassThru -ArgumentList ($arguments + '/norestart', 'OPENSETUP=0', 'TRUSTCERT=0', '/l*v', "`"$log`"")
  $null = $process.Handle; $script:log = $log; $process
}
function End($process, [string]$what) {
  if (-not $process.WaitForExit(300000)) { throw "$what has not ended" }
  Write-Host "RESULT ${what}: exit $($process.ExitCode)"
}
function Wait-Marker {
  $end = (Get-Date).AddMinutes(4)
  while (-not (Test-Path $marker)) { if ((Get-Date) -gt $end) { throw 'the step did not begin' }; Start-Sleep -Milliseconds 100 }
}
function Show([string]$when) {
  $listed = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' | Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -in 'Trellis', 'Other Product' } | ForEach-Object { "$($_.DisplayName) $($_.DisplayVersion)" }
  $service = Get-Service Trellis -ErrorAction SilentlyContinue
  $folder = Get-ChildItem $env:ProgramFiles -Force -Filter 'Trellis-setup-*' | ForEach-Object Name
  $notes = (Test-Path 'HKLM:\SOFTWARE\MustardSeedNetworks\ServiceKept') -and (Get-Item 'HKLM:\SOFTWARE\MustardSeedNetworks\ServiceKept').GetValueNames() -contains 'Trellis'
  Write-Host "STATE ${when}: listed=[$($listed -join ', ')] service=$($service.Status) helper-folder=[$folder] notes=$notes in-progress=$(Test-Path $inProgress) program=$(Test-Path "$env:ProgramFiles\Trellis\trellisd.exe")"
}
function Reset([bool]$older) {
  Remove-Item $hold, $marker, $release, "$work\cancel" -ErrorAction SilentlyContinue
  Get-Process msiexec -ErrorAction SilentlyContinue | Stop-Process -Force
  Remove-Item $inProgress -Recurse -Force -ErrorAction SilentlyContinue
  Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' | Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -in 'Trellis', 'Other Product' } |
    ForEach-Object { (Run '/x', $_.PSChildName, '/qn', 'PURGE=1').WaitForExit() }
  if ($older) { End (Run '/i', "`"$old`"", '/qn') 'the older version' }
}
function Case([string]$name, [scriptblock]$case) {
  Write-Host "`n======== $name"
  try { & $case } catch { $script:broken = $true; Write-Host "::error::${name}: $_"; Write-Host $_.ScriptStackTrace }
}

$commit = New-Package 'commit' 'commit'
$deferred = New-Package 'deferred' 'deferred'
$kinds = [ordered]@{ deferred = $deferred; commit = $commit }

if ($Part -eq 'cancel') {
  foreach ($kind in $kinds.Keys) { foreach ($older in $true, $false) { Case "Cancel in a $kind step, older version there: $older" {
    Reset $older
    Set-Content $hold 20
    $watch = Start-ThreadJob { param($marker, $cancel) while (-not (Test-Path $marker)) { Start-Sleep -Milliseconds 100 }; Start-Sleep 3; Set-Content $cancel 1 } -ArgumentList $marker, "$work\cancel"
    $said = [Collections.Generic.List[string]]::new()
    $code = [Msi]::Install($kinds[$kind], 'OPENSETUP=0 TRUSTCERT=0 REBOOT=ReallySuppress', "$logs\cancel-$kind-$older.log", "$work\cancel", $said)
    $null = Receive-Job $watch -Wait -AutoRemoveJob
    Write-Host "RESULT the installer answers $code"
    $said | Select-Object -Last 25 | ForEach-Object { Write-Host "  $_" }
    Show 'after'
  } } }
}

if ($Part -eq 'cut') {
  foreach ($kind in $kinds.Keys) { foreach ($older in $true, $false) { foreach ($next in 'other', 'same', 'nothing but the installer service', 'uninstall') { Case "a cut in a $kind step, older version there: $older, then: $next" {
    Reset $older
    Set-Content $hold 600
    $null = Run '/i', "`"$($kinds[$kind])`"", '/qn'
    Wait-Marker
    Show 'in the step'
    Remove-Item $hold
    Get-Process msiexec | Stop-Process -Force
    Start-Sleep 1
    Get-Process -Id ([int](Get-Content $marker)) -ErrorAction SilentlyContinue | Stop-Process -Force
    Show 'after the cut'
    switch ($next) {
      'other' { End (Run '/i', "`"$other`"", '/qn') 'another product' }
      'same' { End (Run '/i', "`"$($kinds[$kind])`"", '/qn') 'the same package' }
      'uninstall' { End (Run '/x', "`"$($kinds[$kind])`"", '/qn') 'the uninstall' }
      default { Start-Service msiserver; Start-Sleep 20 }
    }
    Show "after $next"
    if ($next -eq 'other') { End (Run '/i', "`"$($kinds[$kind])`"", '/qn') 'the same package after that'; Show 'after the same package too' }
    $service = Get-Service Trellis -ErrorAction SilentlyContinue
    if ($service -and $service.Status -ne 'Running') { try { Start-Service Trellis; Show 'after the service was started' } catch { Write-Host "the service does not start: $_" } }
  } } } }
}

if ($Part -eq 'second') {
  foreach ($kind in $kinds.Keys) { foreach ($level in '/qn', '/qb') { Case "another product during a $kind step of 60 s, $level" {
    Reset $true
    Set-Content $hold 60
    $first = Run '/i', "`"$($kinds[$kind])`"", '/qn'
    Wait-Marker
    $began = Get-Date
    $second = Run '/i', "`"$other`"", $level
    $log = $script:log
    while (-not $second.HasExited -and ((Get-Date) - $began).TotalSeconds -lt 50) {
      Start-Sleep 10
      [Win]::Look($second.Id, '') | ForEach-Object { Write-Host "  $([int]((Get-Date) - $began).TotalSeconds)s $_" }
    }
    $press = $null
    if (-not $second.HasExited) { $press = [Win]::Look($second.Id, 'Retry'); $press | ForEach-Object { Write-Host "  $_" } }
    End $first 'the first'
    if (-not $second.WaitForExit(90000)) { [Win]::Look($second.Id, 'Cancel') | ForEach-Object { Write-Host "  at the end $_" }; $null = $second.WaitForExit(20000) }
    Write-Host "RESULT the second: ended=$($second.HasExited) exit=$(if ($second.HasExited) { $second.ExitCode }) after $([int]((Get-Date) - $began).TotalSeconds)s"
    Get-Content $log | Select-String '1618|1500|Another installation|already in progress' | Select-Object -First 6 | ForEach-Object { Write-Host "  log: $_" }
    Show 'after both'
  } } }
}

if ($Part -eq 'window') {
  foreach ($kind in $kinds.Keys) { foreach ($level in '/qb', '/qf') { Case "the window during a $kind step, $level" {
    Reset $true
    Set-Content $hold 25
    $install = Run '/i', "`"$($kinds[$kind])`"", $level
    Wait-Marker
    Start-Sleep 5
    [Win]::Look($install.Id, 'Cancel') | ForEach-Object { Write-Host "  in the step $_" }
    foreach ($second in 1..14) { Start-Sleep 3; if ($install.HasExited) { break }; [Win]::Look($install.Id, $(if ($second -gt 9) { 'Yes' } else { '' })) | ForEach-Object { Write-Host "  +$($second * 3)s $_" } }
    if (-not $install.WaitForExit(60000)) { [Win]::Look($install.Id, 'OK') | ForEach-Object { Write-Host "  at the end $_" }; $null = $install.WaitForExit(20000) }
    Write-Host "RESULT ended=$($install.HasExited) exit=$(if ($install.HasExited) { $install.ExitCode })"
    Show 'after'
  } } }
}
if ($Part -eq 'nowait') {
  $nowait = New-Package 'nowait' 'nowait'
  foreach ($older in $true, $false) { foreach ($next in 'nothing', 'other', 'uninstall') { Case "the installer does not wait, older version there: $older, then: $next" {
    Reset $older
    Set-Content $hold 60
    $began = Get-Date
    $install = Run '/i', "`"$nowait`"", '/qn'
    Wait-Marker
    Write-Host "  the step began after $([int]((Get-Date) - $began).TotalSeconds)s"
    End $install 'the installer'
    Write-Host "  the installer ended after $([int]((Get-Date) - $began).TotalSeconds)s"
    $running = Get-CimInstance Win32_Process -Filter "ProcessId=$([int](Get-Content $marker))"
    Write-Host "RESULT the step still runs: $([bool]$running), as $(if ($running) { (Invoke-CimMethod -InputObject $running -MethodName GetOwner).User })"
    Show 'right after the installer'
    # A cut now: everything of the installer, and the step, is ended.
    Get-Process msiexec -ErrorAction SilentlyContinue | Stop-Process -Force
    if ($next -eq 'other') {
      if ($running) { Stop-Process -Id $running.ProcessId -Force }
      End (Run '/i', "`"$other`"", '/qn') 'another product'
    }
    if ($next -eq 'uninstall') { End (Run '/x', "`"$nowait`"", '/qn') 'the uninstall while the step runs' }
    if ($next -eq 'nothing') { New-Item $release | Out-Null; Start-Sleep 3; Write-Host "RESULT the step ended by itself: $(-not (Get-Process -Id $running.ProcessId -ErrorAction SilentlyContinue))" }
    Show "after $next"
  } } }
}

if ($Part -eq 'control') {
  $before = New-Package 'before-the-last' 'before the last'
  foreach ($older in $true, $false) { foreach ($level in '/qb', '/qf') { Case "Cancel pressed in the step where the slow ones are today, $level, older version there: $older" {
    Reset $older
    Set-Content $hold 15
    $install = Run '/i', "`"$before`"", $level
    Wait-Marker
    Start-Sleep 5
    [Win]::Look($install.Id, 'Cancel') | Select-String 'pressed' | ForEach-Object { Write-Host "  $_" }
    if (-not $install.WaitForExit(120000)) { [Win]::Look($install.Id, 'OK') | ForEach-Object { Write-Host "  at the end $_" }; $null = $install.WaitForExit(20000) }
    Write-Host "RESULT ended=$($install.HasExited) exit=$(if ($install.HasExited) { $install.ExitCode })"
    Show 'after'
  } } }
}
if ($Part -eq 'real') {
  Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices; using System.Security.Principal;
public static class Token {
  [DllImport("kernel32.dll", SetLastError=true)] static extern IntPtr OpenProcess(uint access, bool inherit, uint id);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool OpenProcessToken(IntPtr p, uint access, out IntPtr t);
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool GetTokenInformation(IntPtr t, int kind, IntPtr data, int size, out int need);
  // Who the process runs as, its session, and its integrity: 8192 is a normal user, 12288 an elevated one, 16384 the system.
  public static string Of(uint id) {
    IntPtr p = OpenProcess(0x1000, false, id), t; if (p == IntPtr.Zero) return "gone";
    try { if (!OpenProcessToken(p, 8, out t)) return "no token";
      try { var who = new WindowsIdentity(t).Name; int need; GetTokenInformation(t, 25, IntPtr.Zero, 0, out need); var b = Marshal.AllocHGlobal(need);
        try { GetTokenInformation(t, 25, b, need, out need); var sid = new SecurityIdentifier(Marshal.ReadIntPtr(b)); var parts = sid.Value.Split('-'); return who + " integrity=" + parts[parts.Length - 1]; }
        finally { Marshal.FreeHGlobal(b); } } finally { CloseHandle(t); } } finally { CloseHandle(p); } }
}
"@
  Write-Host "signed in here: $env:USERNAME, session $((Get-Process -Id $PID).SessionId), user account control: $((Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System').EnableLUA)"
  $exe = "$env:ProgramFiles\Trellis\trellisd.exe"
  function Get-Ours { @(Get-CimInstance Win32_Process -Filter "Name='trellisd.exe' OR Name='cmd.exe'" | Where-Object { $_.CommandLine -match 'install-ca|setup link' }) }
  function Get-Trusted { @(Get-ChildItem Cert:\LocalMachine\Root | Where-Object Subject -Match 'trellis').Count }
  function Show-Left([string]$when) {
    $pending = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager').PSObject.Properties['PendingFileRenameOperations']
    Write-Host "LEFT ${when}: trusted=$(Get-Trusted) steps running=$((Get-Ours).Count) program folder=$(Test-Path "$env:ProgramFiles\Trellis") files that wait for a restart=$(@($pending.Value | Where-Object { $_ -match 'Trellis' }).Count)"
  }
  # Every program that belongs to the two steps, and whoever opens the page. Never the link: it has the code.
  function Watch([scriptblock]$until, [int]$seconds, $seen) {
    $end = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $end -and -not (& $until)) {
      foreach ($p in Get-CimInstance Win32_Process -Filter "Name='trellisd.exe' OR Name='rundll32.exe' OR Name='msedge.exe' OR Name='chrome.exe' OR Name='iexplore.exe'") {
        if ($seen.ContainsKey($p.ProcessId)) { continue }
        $what = if ($p.CommandLine -match 'install-ca') { 'install-ca' } elseif ($p.CommandLine -match 'setup link') { 'setup link' } elseif ($p.CommandLine -match 'service run') { 'the service' } elseif ($p.CommandLine -match 'FileProtocolHandler') { 'opens the link' } elseif ($p.CommandLine -match ':8446') { 'the page' } else { continue }
        $seen[$p.ProcessId] = $true
        Write-Host "  $(Get-Date -Format HH:mm:ss.fff) $($p.Name) ($what) as $([Token]::Of($p.ProcessId)), session $($p.SessionId)"
      }
      Start-Sleep -Milliseconds 60
    }
  }
  function Start-Msi([string[]]$arguments, $credential) {
    $script:n++; $script:log = "$logs\$Part-$($script:n).log"
    $more = if ($credential) { @{ Credential = $credential; WorkingDirectory = $env:SystemRoot } } else { @{} }
    $p = Start-Process msiexec.exe -PassThru -ArgumentList ($arguments + '/norestart', '/l*v', "`"$script:log`"") @more
    $null = $p.Handle; $p
  }
  function Clear-Trust { Reset $false; Get-ChildItem Cert:\LocalMachine\Root | Where-Object Subject -Match 'trellis' | Remove-Item; Get-Process msedge, chrome -ErrorAction SilentlyContinue | Stop-Process -Force }
  # The package with other words in the two commands, so that they take long.
  function New-Slow([string]$name, [string]$of) {
    $msi = "$work\$name.msi"; Copy-Item -LiteralPath $of -Destination $msi
    $installer = New-Object -ComObject WindowsInstaller.Installer; $database = $installer.OpenDatabase($msi, 1)
    $view = $database.OpenView("SELECT ``Action``, ``Target`` FROM ``CustomAction`` WHERE ``Source`` = 'TrustAfter'"); $null = $view.Execute(); $record = $view.Fetch()
    $action = $record.GetType().InvokeMember('StringData', 'GetProperty', $null, $record, 1); $target = $record.GetType().InvokeMember('StringData', 'GetProperty', $null, $record, 2); $null = $view.Close()
    $slow = $target.Replace('--wait 60s', "--wait 60s --cert $work\none.pem")
    if ($slow -eq $target) { throw 'the command has changed' }
    $view = $database.OpenView("UPDATE ``CustomAction`` SET ``Target`` = '$slow' WHERE ``Action`` = '$action'"); $null = $view.Execute(); $null = $view.Close(); $null = $database.Commit()
    foreach ($object in $record, $view, $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
    $msi
  }
  $password = -join ((1..24 | ForEach-Object { [char](Get-Random -Minimum 97 -Maximum 122) })) + 'A1!'
  $null = New-LocalUser other-admin -Password (ConvertTo-SecureString $password -AsPlainText -Force)
  Add-LocalGroupMember Administrators other-admin
  $other_ = [pscredential]::new("$env:COMPUTERNAME\other-admin", (ConvertTo-SecureString $password -AsPlainText -Force))

  foreach ($who in 'the signed-in user', 'another administrator') { Case "in a window, started by $who" {
    Clear-Trust
    $began = Get-Date; $seen = @{}
    $p = Start-Msi '/i', "`"$new`"", '/qf' $(if ($who -like 'another*') { $other_ })
    Watch { $p.HasExited } 180 $seen
    Write-Host "RESULT the installer ended with $($p.ExitCode) after $([int]((Get-Date) - $began).TotalSeconds)s"
    Show-Left 'as the installer ended'
    Watch { (Get-Ours).Count -eq 0 } 75 $seen; Watch { $false } 8 $seen
    Show-Left 'when the steps had ended'; Show 'then'
    End (Start-Msi '/x', "`"$new`"", '/qn', 'PURGE=1') 'the uninstall'
    Show-Left 'after the uninstall'
  } }

  foreach ($choice in 'TRUSTCERT=1', 'TRUSTCERT=0') { Case "silent, $choice" {
    Clear-Trust; $seen = @{}
    $p = Start-Msi '/i', "`"$new`"", '/qn', $choice
    Watch { $p.HasExited } 180 $seen
    Write-Host "RESULT exit $($p.ExitCode), trusted as it ended: $(Get-Trusted)"
    Watch { $false } 5 $seen
  } }

  $slowOld = New-Slow 'slow-older' $old; $slowNew = New-Slow 'slow-newer' $new
  foreach ($code in 'the code is there', 'the code is gone') { foreach ($then in 'uninstall', 'upgrade') { Case "$then while the steps run, $code" {
    Clear-Trust; $seen = @{}
    $first = if ($then -eq 'upgrade') { $slowOld } else { $slowNew }
    End (Start-Msi '/i', "`"$first`"", '/qf') 'the installer'
    Show-Left 'before'
    if ((Get-Ours).Count -eq 0) { throw 'no step runs, so this proves nothing' }
    if ($code -like '*gone') { Get-ChildItem "$env:ProgramData\Trellis" -Recurse -Force -Filter 'setup-code' | Remove-Item -Force }
    $began = Get-Date
    $p = if ($then -eq 'upgrade') { Start-Msi '/i', "`"$new`"", '/qb', 'TRUSTCERT=0', 'OPENSETUP=0' } else { Start-Msi '/x', "`"$first`"", '/qb' }
    $windows = @{}
    while (-not $p.HasExited -and ((Get-Date) - $began).TotalSeconds -lt 240) { foreach ($line in [Win]::Look($p.Id, '')) { if ($line -match '\S' -and $line -notmatch 'Time remaining|progress32' -and -not $windows.ContainsKey($line)) { $windows[$line] = 1; Write-Host "  window: $line" } }; Watch { $true } 1 $seen; Start-Sleep -Milliseconds 300 }
    Write-Host "RESULT the $then ended=$($p.HasExited) exit=$(if ($p.HasExited) { $p.ExitCode }) after $([int]((Get-Date) - $began).TotalSeconds)s"
    Get-Content $script:log | Select-String 'Ending |still in use|could not be ended|In-use|being held in use' | Select-Object -First 8 | ForEach-Object { Write-Host "  log: $_" }
    Show-Left "after the $then"; Show 'then'
    Watch { $false } 70 $seen
    Show-Left 'a minute later'
  } } }
}
if ($script:broken) { exit 1 }
