# The windows-msi-smoke action's test. Inputs arrive in the environment.
$ErrorActionPreference = 'Stop'

if ($env:PART -notin 'all', 'install', 'unfinished', 'never') { throw "there is no part '$env:PART'" }
$msi = $firstMsi = (Resolve-Path -LiteralPath $env:MSI).Path
$lastMsi = if ($env:NEWER_MSI) { (Resolve-Path -LiteralPath $env:NEWER_MSI).Path } else { $firstMsi }
$binary = Join-Path $env:ProgramFiles (Join-Path $env:INSTALL_DIR $env:BINARY_NAME)
$dataDir = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) $env:DATA_DIR
$ruleName = "$env:PRODUCT web interface"
$installDir = Split-Path -Parent $binary
$logs = Join-Path $env:RUNNER_TEMP 'msi-logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$runKey = 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run'
$shortcut = Join-Path ([Environment]::GetFolderPath('CommonPrograms')) "$env:PRODUCT.lnk"
# What an uninstall that could not remove everything writes, and the next one that
# can takes away.
$leftFile = Join-Path $env:ProgramFiles "$env:PRODUCT - left after removal.txt"

function Get-Lines([string]$value) {
    @($value -split "`r?`n" | ForEach-Object Trim | Where-Object { $_ })
}
$helpers = @(Get-Lines $env:EXTRA_BINARIES | ForEach-Object { $_.Substring($_.IndexOf('=') + 1).Trim() })
$runtimeDirs = [ordered]@{}
foreach ($line in Get-Lines $env:EXTRA_DIRS) {
    $at = $line.IndexOf('=')
    $runtimeDirs[$line.Substring(0, $at).Trim()] = $line.Substring($at + 1).Trim()
}

function Get-HostState {
    [ordered]@{
        root     = @(Get-ChildItem Cert:\LocalMachine\Root | ForEach-Object Thumbprint | Sort-Object)
        # Not by DisplayName: Windows looks up those of its own apps, and has
        # not found them all yet on a machine that has just started.
        firewall = @(Get-NetFirewallRule | ForEach-Object { "$($_.Name)|$($_.Profile)|$($_.Direction)" } | Sort-Object)
        services = @(Get-Service | ForEach-Object Name | Sort-Object)
        sources  = @(Get-ChildItem HKLM:\SYSTEM\CurrentControlSet\Services\EventLog\Application | ForEach-Object PSChildName | Sort-Object)
        tasks    = @(Get-ScheduledTask | ForEach-Object { "$($_.TaskPath)$($_.TaskName)" } | Sort-Object)
        path     = [Environment]::GetEnvironmentVariable('Path', 'Machine')
        runkey   = @((Get-Item -LiteralPath $runKey).GetValueNames() | Sort-Object)
    }
}

function Compare-HostState($before, $after, [string]$when) {
    $failed = $false
    foreach ($key in $before.Keys) {
        $diff = Compare-Object @($before[$key]) @($after[$key])
        if ($diff) {
            $failed = $true
            Write-Host "::error::$when, $key differs from before the install:"
            $diff | Format-Table -AutoSize | Out-String | Write-Host
            if ($key -eq 'firewall') {
                $names = $diff.InputObject | ForEach-Object { $_.Split('|')[0] }
                Get-NetFirewallRule | Where-Object Name -In $names | Format-List Name, DisplayName | Out-String | Write-Host
            }
        }
    }
    if ($failed) { throw "$when the host is not as it was before the install" }
    Write-Host "$when, trust store, firewall, services, event sources, tasks, PATH and Run values match the pre-install state."
}

function Assert-Removed([string]$when) {
    if (Get-Process | Where-Object Path -EQ $binary) { throw "$when, a copy of $binary is still running" }
    foreach ($name in $helpers) {
        if (Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($name)) -ErrorAction SilentlyContinue) {
            throw "$when, $name is still running"
        }
    }
    if (Test-Path -LiteralPath $installDir) {
        $left = @(Get-ChildItem -LiteralPath $installDir -Recurse -Force | ForEach-Object FullName)
        throw "$when, $installDir is still there: $($left -join ', ')"
    }
    foreach ($name in $runtimeDirs.Keys) {
        if (Test-Path -LiteralPath (Join-Path $dataDir $name)) { throw "$when, runtime directory $name is still there" }
    }
    if (Test-Path -LiteralPath $shortcut) { throw "$when, the Start-menu shortcut $shortcut is still there" }
    if (Get-ChildItem $env:ProgramFiles -Force -Filter "$env:PRODUCT-setup-*") { throw "$when, the installer left its own folder" }
    if (Test-Path -LiteralPath $updateRecord) { throw "$when, $updateRecord still names the folder of an update" }
}

# Where an unfinished update keeps the service's settings. Undoing an update
# replaces the package, and needs it after that.
$updateRecord = "HKLM:\SOFTWARE\MustardSeedNetworks\$env:SERVICE"
function Set-UpdateRecord {
    New-Item -Path $updateRecord -Force | Out-Null
    # As the product makes it. Otherwise it can get rights for this logon session, and the
    # product takes no record that others can change. Set-Acl cannot open such a key.
    $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($updateRecord.Substring(6), 'ReadWriteSubTree', 'FullControl')
    $acl = New-Object Security.AccessControl.RegistrySecurity
    $acl.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;;KA;;;SY)(A;;KA;;;BA)(A;;KR;;;BU)')
    $key.SetAccessControl($acl)
    $key.Dispose()
    Set-ItemProperty -LiteralPath $updateRecord -Name UpdateFolder -Value (Join-Path $programData 'smoke')
}

function Assert-UpdateRecord([string]$when) {
    if (-not (Test-Path -LiteralPath $updateRecord)) { throw "$when, $updateRecord is gone" }
}

# The service's own environment, where an operator's settings for it live. The
# second value holds the characters Windows Installer gives a meaning to.
$serviceKey = "HKLM:\SYSTEM\CurrentControlSet\Services\$env:SERVICE"
$operatorEnvironment = [string[]]@('MSISMOKE_ADDR=127.0.0.1:1', 'MSISMOKE_DIR=D:\a [b] {c}')

function Assert-ServiceEnvironment([string]$when) {
    $have = @((Get-ItemProperty -LiteralPath $serviceKey).Environment)
    if (($have -join "`n") -cne ($operatorEnvironment -join "`n")) {
        throw "$when, the service's environment is '$($have -join "', '")'; want '$($operatorEnvironment -join "', '")'"
    }
}

# An in-place update leaves the executables it replaced beside the new one.
function New-ReplacedBinaries {
    foreach ($suffix in '.old', '.old1') { Copy-Item -LiteralPath $binary -Destination "$binary$suffix" }
}

# What the updater keeps beside the data: a rollback point and an attempt that
# holds copies of it, for the system and administrators alone. Where that is
# depends on the product, so the test fills both places it can be.
$updaterName = [IO.Path]::GetFileNameWithoutExtension($env:BINARY_NAME)
$programData = Split-Path -Parent $dataDir
$updaterCopy = Join-Path $programData ".$updaterName-rollback"
function New-UpdaterFolder([string]$path) {
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetSecurityDescriptorSddlForm('O:BAG:SYD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
    New-Item -ItemType Directory -Force -Path $path | Out-Null
    Set-Acl -LiteralPath $path -AclObject $acl
    Set-Content -LiteralPath (Join-Path $path 'copy.db') -Value 'x'
}

# Puts a program in the product's place that answers `update --unfinished` with
# $status: 3, as one with a cut-off update does, or 4, as one that cannot tell. What
# makes it so is the product's own test. With 'never' it hangs, whatever it is asked,
# and with 'fails' it ends with an error.
# Anything else it hands to the product, which keeps running under a name that an
# in-place update leaves behind.
function Set-Unfinished([string]$status = '3') {
    $standIn = Join-Path $env:RUNNER_TEMP "unfinished-$status.exe"
    if (-not (Test-Path -LiteralPath $standIn)) {
        $source = @'
using System; using System.Diagnostics;
public static class StandIn {
    public static int Main(string[] args) {
        FIRST
        if (string.Join(" ", args) == "update --unfinished") {
            Console.Error.WriteLine("smoke: the update answers STATUS");
            ProcessStartInfo ask = new ProcessStartInfo("powershell.exe", "-NoProfile -NonInteractive -Command \"Get-ScheduledTask | ForEach-Object { 'smoke: task ' + $_.TaskName + ' is ' + $_.State }\"");
            ask.UseShellExecute = false;
            using (Process tasks = Process.Start(ask)) { tasks.WaitForExit(); }
            return STATUS;
        }
        string quoted = args.Length == 0 ? "" : "\"" + string.Join("\" \"", args) + "\"";
        ProcessStartInfo start = new ProcessStartInfo(Process.GetCurrentProcess().MainModule.FileName + ".old9", quoted);
        start.UseShellExecute = false;
        using (Process product = Process.Start(start)) { product.WaitForExit(); return product.ExitCode; }
    }
}
'@
        $file = Join-Path $env:RUNNER_TEMP "unfinished-$status.cs"
        $first = switch ($status) { 'never' { 'System.Threading.Thread.Sleep(-1);' } 'fails' { 'if (args.Length >= 0) return 1;' } default { '' } }
        Set-Content -LiteralPath $file -Value $source.Replace('FIRST', $first).Replace('STATUS', "$([int]($status -as [int]))")
        # Only Windows PowerShell can write an executable.
        powershell.exe -NoProfile -NonInteractive -Command "Add-Type -Path '$file' -OutputAssembly '$standIn' -OutputType ConsoleApplication"
        if ($LASTEXITCODE -ne 0) { throw "could not build the stand-in" }
    }
    Move-Item -LiteralPath $binary -Destination "$binary.old9" -Force
    Copy-Item -LiteralPath $standIn -Destination $binary
}
function Clear-Unfinished {
    Remove-Item -LiteralPath $binary -Force
    Move-Item -LiteralPath "$binary.old9" -Destination $binary
}

# An update that was cut off has to be finished before the product goes, and an
# uninstall says so before it stops or removes anything. So does one that cannot
# tell.
function Assert-RefusedMidUpdate([int]$status) {
    $served = (Get-CimInstance Win32_Service -Filter "Name='$env:SERVICE'").ProcessId
    Set-Unfinished $status
    $log = Join-Path $logs "refused-$status.log"
    $exit = (Start-Process msiexec.exe -ArgumentList @('/x', "`"$msi`"", '/qn', '/l*v', "`"$log`"") -Wait -PassThru).ExitCode
    if ($exit -ne 1603) { throw "the uninstall exited $exit when the product answered $status, not 1603" }
    if (-not (Select-String -LiteralPath $log -SimpleMatch "smoke: the update answers $status" -Quiet)) {
        throw "refused-$status.log does not hold what the product said"
    }
    foreach ($name in @($env:UPDATE_TASK, $env:BOOT_TASK) | Where-Object { $_ }) {
        if (-not (Select-String -LiteralPath $log -SimpleMatch "smoke: task $name is Disabled" -Quiet)) {
            throw "scheduled task '$name' could start an update while the uninstall asked about one"
        }
        $state = (Get-ScheduledTask -TaskName $name).State
        if ($state -ne 'Ready') { throw "the refused uninstall left scheduled task '$name' $state" }
    }
    $still = (Get-CimInstance Win32_Service -Filter "Name='$env:SERVICE'").ProcessId
    if (-not $still -or $still -ne $served) { throw "the refused uninstall stopped the service (process $served, now $still)" }
    Clear-Unfinished
    Write-Host "The answer $status held the uninstall back with 1603 and its reason in the log; the service ran on."
}

# Whether the service listens before it has been stopped for three seconds.
function Test-ServiceStarts {
    $stopped = 0
    foreach ($try in 1..60) {
        if (Get-NetTCPConnection -LocalPort $env:PORT -State Listen -ErrorAction SilentlyContinue) { return $true }
        $stopped = if ((Get-Service $env:SERVICE).Status -eq 'Stopped') { $stopped + 1 } else { 0 }
        if ($stopped -eq 3) { return $false }
        Start-Sleep -Seconds 1
    }
    $false
}

function Assert-Shortcut {
    if (-not $env:SHORTCUT_ARGS) {
        if (Test-Path -LiteralPath $shortcut) { throw "the MSI made a shortcut it was not asked for: $shortcut" }
        return
    }
    if (-not (Test-Path -LiteralPath $shortcut)) { throw "Start-menu shortcut $shortcut was not created" }
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcut)
    # 7 is SW_SHOWMINNOACTIVE, what Show="minimized" writes.
    if ($link.TargetPath -ne $binary -or $link.Arguments -ne $env:SHORTCUT_ARGS -or $link.WindowStyle -ne 7) {
        throw "shortcut runs '$($link.TargetPath)' '$($link.Arguments)' style $($link.WindowStyle); want '$binary' '$env:SHORTCUT_ARGS' style 7"
    }
    if (($env:ICON -eq 'true') -ne ($link.IconLocation -match 'ProductIcon\.ico')) {
        throw "shortcut icon is '$($link.IconLocation)' (icon: $env:ICON)"
    }
    Write-Host "Start-menu shortcut runs $binary $env:SHORTCUT_ARGS, minimized."
}

# Windows Installer registers ARPPRODUCTICON as the product's ProductIcon under
# Installer\Products\<packed ProductCode>, which Add/Remove Programs reads; it
# writes no DisplayIcon to the Uninstall key for an MSI (the install log shows
# ProductInfo(...ProductIcon=ProductIcon.ico) and IconCreate).
function Assert-ArpIcon {
    $entry = Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' |
        Where-Object { $_.DisplayName -eq $env:PRODUCT }
    if (@($entry).Count -ne 1) { throw "expected one Add/Remove Programs entry for $env:PRODUCT, found $(@($entry).Count)" }
    # The packed form: the first three GUID groups reversed, then each byte of
    # the last two with its nibbles swapped.
    $hex = $entry.PSChildName.Trim('{}').Replace('-', '')
    $reverse = { param($s) -join $s[($s.Length - 1)..0] }
    $packed = (& $reverse $hex.Substring(0, 8)) + (& $reverse $hex.Substring(8, 4)) + (& $reverse $hex.Substring(12, 4)) +
        (-join (16..30 | Where-Object { $_ % 2 -eq 0 } | ForEach-Object { "$($hex[$_ + 1])$($hex[$_])" }))
    $icon = (Get-ItemProperty "HKLM:\SOFTWARE\Classes\Installer\Products\$packed" -Name ProductIcon -ErrorAction SilentlyContinue).ProductIcon
    if ($env:ICON -eq 'true') {
        if ($icon -notmatch 'ProductIcon\.ico$' -or -not (Test-Path -LiteralPath $icon)) {
            throw "Add/Remove Programs icon (Installer\Products\$packed ProductIcon) is '$icon'"
        }
    } elseif ($icon -or $entry.DisplayIcon) {
        throw "Add/Remove Programs has icon '$icon$($entry.DisplayIcon)' the MSI was not given"
    }
}

# A second copy of the product, left open in an operator's console: it writes
# its help to a pipe with no buffer that nobody reads, so it holds the
# executable open whichever product it is. `start` sets its directory to the
# data directory, to hold that too, and leaves no cmd.exe behind.
function Start-SecondCopy {
    if ($script:unread) { $script:unread.Dispose() }
    $pipe = "msi-smoke-$([guid]::NewGuid().ToString('N'))"
    $script:unread = [IO.Pipes.NamedPipeServerStream]::new($pipe, [IO.Pipes.PipeDirection]::In, 1,
        [IO.Pipes.PipeTransmissionMode]::Byte, [IO.Pipes.PipeOptions]::None, 0, 0)
    $line = "start `"`" /b /d `"$dataDir`" `"$binary`" --help > \\.\pipe\$pipe 2>&1"
    Start-Process -FilePath cmd.exe -ArgumentList "/d /s /c `"$line`"" -WindowStyle Hidden
    Start-Sleep -Seconds 3
    $copy = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -eq $binary -and $_.CommandLine -match '--help' })
    if ($copy.Count -ne 1) { throw "expected one second copy of $binary left running, found $($copy.Count)" }
    $script:secondCopy = $copy[0].ProcessId
    Write-Host "A second copy of $env:BINARY_NAME runs as pid $script:secondCopy."
}

# Another program, such as a virus scanner, reading the executable. It lets go
# 3 s after the second copy is stopped, so an MSI that waits only for its own
# processes to end finds the file in use and asks for a restart. Its mark is
# renamed into place, so that nobody still writes to it once it is there.
function Start-Reader {
    $read = '$f = [IO.File]::Open($env:READ_FILE, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read); Set-Content -LiteralPath ($env:READ_MARK + ''.new'') -Value open; ' +
        'Move-Item -LiteralPath ($env:READ_MARK + ''.new'') -Destination $env:READ_MARK; ' +
        'Wait-Process -Id $env:READ_UNTIL -ErrorAction SilentlyContinue; Start-Sleep -Seconds 3; $f.Dispose()'
    $env:READ_FILE = $binary
    $env:READ_MARK = Join-Path $logs 'reader.txt'
    $env:READ_UNTIL = $script:secondCopy
    $reader = Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList '-NoProfile', '-Command', $read -PassThru
    Remove-Item Env:READ_FILE, Env:READ_UNTIL
    $deadline = (Get-Date).AddSeconds(30)
    while (-not (Test-Path -LiteralPath $env:READ_MARK)) {
        if ($reader.HasExited -or (Get-Date) -gt $deadline) { throw "no reader opened $binary" }
        Start-Sleep -Milliseconds 100
    }
    Remove-Item -LiteralPath $env:READ_MARK
    Remove-Item Env:READ_MARK
}

# The product and each helper running, as they would be in a signed-in user's
# session, so the MSI has to stop them before it can replace or remove a file.
function Start-Copies {
    Start-SecondCopy
    foreach ($name in $helpers) {
        Start-Process -FilePath (Join-Path $installDir $name) | Out-Null
    }
}

# A socket file whose owner is gone, as a crashed service leaves it. .NET 11
# deletes the file when the socket that bound it is disposed, so a child binds
# it and is killed: termination runs no cleanup, and the file stays.
function New-StaleSocket([string]$path) {
    $bind = '$s = [Net.Sockets.Socket]::new([Net.Sockets.AddressFamily]::Unix, [Net.Sockets.SocketType]::Stream, ' +
        '[Net.Sockets.ProtocolType]::Unspecified); $s.Bind([Net.Sockets.UnixDomainSocketEndPoint]::new($env:STALE_SOCKET)); ' +
        'Start-Sleep -Seconds 300'
    $env:STALE_SOCKET = $path
    $binder = Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList '-NoProfile', '-Command', $bind -PassThru
    Remove-Item Env:STALE_SOCKET
    try {
        $deadline = (Get-Date).AddSeconds(30)
        while (-not (Test-Path -LiteralPath $path)) {
            if ($binder.HasExited -or (Get-Date) -gt $deadline) { throw "could not leave a stale socket at $path" }
            Start-Sleep -Milliseconds 100
        }
    } finally {
        Stop-Process -Id $binder.Id -Force -ErrorAction SilentlyContinue
        $binder.WaitForExit()
    }
    if (-not (Test-Path -LiteralPath $path)) { throw "the stale socket at $path went with its binder" }
}

# A directory left with the wrong ACL and a stale file and socket in it. The
# reinstall must correct the ACL and clear the file before the service starts.
# Windows Installer cannot delete the socket, so it stays, and the service must
# start and listen beside it.
function Set-StaleRuntimeDirs {
    foreach ($name in $runtimeDirs.Keys) {
        $dir = Join-Path $dataDir $name
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        $acl = Get-Acl -LiteralPath $dir
        $acl.SetAccessRuleProtection($false, $false)
        Set-Acl -LiteralPath $dir -AclObject $acl
        Set-Content -LiteralPath (Join-Path $dir 'stale.txt') -Value 'stale'
        New-StaleSocket (Join-Path $dir 'stale.sock')
    }
}

# The ACEs of a descriptor's DACL, sorted. Windows stores a DACL in its own
# order, not the order of the SDDL that set it (the Trellis run directory came
# back with the inherit-only ACE first), and among allow ACEs the order changes
# nothing, so the check compares which ACEs are there.
function Get-AceSet([Security.AccessControl.RawSecurityDescriptor]$descriptor) {
    ([regex]::Matches($descriptor.GetSddlForm('Access'), '\([^)]*\)') | ForEach-Object Value | Sort-Object) -join ''
}

function Assert-RuntimeDirs {
    foreach ($name in $runtimeDirs.Keys) {
        $dir = Join-Path $dataDir $name
        $want = [Security.AccessControl.RawSecurityDescriptor]::new($runtimeDirs[$name])
        $have = [Security.AccessControl.RawSecurityDescriptor]::new((Get-Acl -LiteralPath $dir).Sddl)
        $protected = [Security.AccessControl.ControlFlags]::DiscretionaryAclProtected
        if ($have.Owner -ne $want.Owner -or -not ($have.ControlFlags -band $protected) -or
            (Get-AceSet $have) -ne (Get-AceSet $want)) {
            throw "runtime directory $name has $($have.GetSddlForm('Owner, Access')); want $($want.GetSddlForm('Owner, Access'))"
        }
        if (Test-Path -LiteralPath (Join-Path $dir 'stale.txt')) { throw "the install left stale.txt in runtime directory $name" }
    }
}

# 3010 means a file in use waits for a restart: the MSI must stop what holds it
# instead, so only 0 passes. No /norestart here: the MSI itself must never
# restart the machine, and Assert-NoRestart checks that it says so.
# $left is what an uninstall has to leave: it ends with 1603 then, and its message
# names the file that says what that is.
function Invoke-Msi([string[]]$arguments, [string]$log, [string[]]$left = @()) {
    $all = $arguments + @('/qn', '/l*v', "`"$log`"")
    $p = Start-Process -FilePath msiexec.exe -ArgumentList $all -Wait -PassThru
    # 1601: Windows Installer's service could not be reached, so nothing of the package has run.
    if ($p.ExitCode -eq 1601) {
        Write-Host "::warning::msiexec $($arguments -join ' ') exited 1601: Windows Installer's service did not answer. Repeating it once."
        $p = Start-Process -FilePath msiexec.exe -ArgumentList $all -Wait -PassThru
    }
    $pending = @(Get-PendingRenames)
    $want = if ($left) { 1603 } else { 0 }
    if ($p.ExitCode -eq $want -and -not $pending) {
        if (-not $left) {
            if (Test-Path -LiteralPath $leftFile) { throw "$leftFile is there after ${log}: $(Get-Content -Raw -LiteralPath $leftFile)" }
            return
        }
        $said = Get-Content -Raw -LiteralPath $leftFile
        if ($said -notmatch "^$([regex]::Escape($env:PRODUCT)) \d+\.\d+\.\d+ was removed on \d{4}-") { throw "$leftFile does not say first that the product is removed: $said" }
        foreach ($text in $left) { if (-not $said.Contains($text)) { throw "$leftFile does not say '$text': $said" } }
        $message = "Error 1722. $env:PRODUCT was removed, but something of it stayed. What it is, and what to do about it, is in this file:`n`n$leftFile"
        if (-not (Get-Content -Raw -LiteralPath $log).Replace("`r", '').Contains($message)) { throw "$log does not have the message that something stayed" }
        # What it cannot remove or check is all that stays.
        if (Get-Entries) { throw "after ${log}, Windows still lists $env:PRODUCT" }
        if (Test-Path -LiteralPath $serviceKey) { throw "after ${log}, $serviceKey is still there" }
        if (Test-Path -LiteralPath $installDir) { throw "after ${log}, $installDir is still there" }
        return
    }
    # 1903 and 1904 name what waits for the restart, 1603 what held it.
    $held = @(Select-String -LiteralPath $log -Pattern 'Info 190[34]\.', 'Info 1603\.', 'other copies of', 'Stopping ', 'RESTART MANAGER: ' |
        ForEach-Object Line | Select-Object -Unique)
    Write-Host "What the log says about files in use:`n$($held -join "`n")"
    Write-Host "Running from ${installDir}: $(@(Get-CimInstance Win32_Process | Where-Object { "$($_.ExecutablePath)".StartsWith($installDir) } | ForEach-Object { "$($_.ProcessId) $($_.CommandLine)" }) -join '; ')"
    throw "msiexec $($arguments -join ' ') exited $($p.ExitCode), files left to a restart: $($pending -join ', ')"
}

# What Windows will delete or replace at the next start, of the product's own
# files or of Windows Installer's copies of them. The machine may have others.
function Get-PendingRenames {
    $key = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager'
    $names = (Get-ItemProperty -LiteralPath $key -Name PendingFileRenameOperations -ErrorAction SilentlyContinue).PendingFileRenameOperations
    $names | Where-Object { $_ -and ($_.Contains($installDir) -or $_.Contains($dataDir) -or $_ -match '\\Config\.Msi\\') -and $pendingBefore -notcontains $_ }
}

function Get-MsiValue([string]$query) {
    # Windows Installer's objects carry no type information, so PowerShell can
    # only reach their members by name.
    $call = { param($on, $member, $kind, $with) $on.GetType().InvokeMember($member, $kind, $null, $on, $with) }
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $database = & $call $installer 'OpenDatabase' 'InvokeMethod' @($msi, 0)
    $view = & $call $database 'OpenView' 'InvokeMethod' @($query)
    & $call $view 'Execute' 'InvokeMethod' $null | Out-Null
    $row = & $call $view 'Fetch' 'InvokeMethod' $null
    if ($row) { & $call $row 'StringData' 'GetProperty' @(1) }
    & $call $view 'Close' 'InvokeMethod' $null | Out-Null
    # An open database would lock the MSI against the install that follows.
    foreach ($object in $row, $view, $database, $installer) {
        if ($object) { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
    }
}

function Assert-NoRestart {
    $value = Get-MsiValue "SELECT ``Value`` FROM ``Property`` WHERE ``Property`` = 'REBOOT'"
    if ($value -ne 'ReallySuppress') { throw "the MSI's REBOOT property is '$value'; want ReallySuppress, or a silent run can restart the machine" }
}

# When the service does not start, the installer's window gives a command that
# shows the service's last entry in the event log, and names the log's folder.
function Assert-ReasonIsShown {
    $text = Get-MsiValue "SELECT ``Message`` FROM ``Error`` WHERE ``Error`` = 1920"
    $command = @($text -split "`r?`n" | Where-Object { $_ -match 'Get-WinEvent' })
    if ($command.Count -ne 1) { throw "the MSI's text for a service that does not start has no command: '$text'" }
    if ($text -notmatch '%ProgramData%\\\S+\\logs' -or
        -not (Test-Path -LiteralPath ([Environment]::ExpandEnvironmentVariables($Matches[0])) -PathType Container)) {
        throw "the MSI's text for a service that does not start names no log folder that exists: '$text'"
    }
    $reason = "smoke $(New-Guid)"
    [Diagnostics.EventLog]::WriteEntry($env:SERVICE, $reason, 'Error', 1)
    foreach ($shell in 'powershell.exe', 'pwsh.exe') {
        $said = (& $shell -NoProfile -NonInteractive -Command $command[0] | Out-String).Trim()
        if ($said -ne $reason) { throw "$shell -Command '$($command[0])' says '$said'; want the last entry, '$reason'" }
    }
}

function Assert-Installed($before) {
    $service = Get-Service -Name $env:SERVICE
    if ($service.Status -ne 'Running') { throw "service $env:SERVICE is $($service.Status)" }
    $config = & sc.exe qc $env:SERVICE | Out-String
    if ($config -notmatch 'AUTO_START\s+\(DELAYED\)') {
        Write-Host $config
        throw "service $env:SERVICE is not delayed automatic start"
    }
    $recovery = & sc.exe qfailureflag $env:SERVICE | Out-String
    if ($recovery -notmatch 'FAILURE_ACTIONS_ON_NONCRASH_FAILURES\s*:\s*TRUE') {
        Write-Host $recovery
        throw "Windows does not restart service $env:SERVICE when it stops with an error"
    }

    Assert-ReasonIsShown

    $rule = @(Get-NetFirewallRule -DisplayName $ruleName)
    if ($rule.Count -ne 1) { throw "expected one firewall rule '$ruleName', found $($rule.Count)" }
    $profiles = $rule[0].Profile.ToString()
    if ($profiles -notmatch 'Domain' -or $profiles -notmatch 'Private' -or $profiles -match 'Public') {
        throw "firewall rule profiles are '$profiles'; want Domain and Private only"
    }
    $port = ($rule[0] | Get-NetFirewallPortFilter).LocalPort
    if ("$port" -ne $env:PORT) { throw "firewall rule opens port $port; want $env:PORT" }

    $acl = Get-Acl -LiteralPath $dataDir
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    $grants = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) |
        ForEach-Object { $_.IdentityReference.Value } | Sort-Object -Unique)
    if (-not $acl.AreAccessRulesProtected -or $owner -ne 'S-1-5-32-544' -or ($grants -join ',') -ne 'S-1-5-18,S-1-5-32-544') {
        throw "data directory ACL: protected=$($acl.AreAccessRulesProtected) owner=$owner grants=$($grants -join ',')"
    }

    foreach ($name in $helpers) {
        if (-not (Test-Path -LiteralPath (Join-Path $installDir $name) -PathType Leaf)) { throw "helper $name was not installed" }
    }
    if ($env:RUN_KEY_NAME) {
        $value = (Get-ItemProperty -LiteralPath $runKey -Name $env:RUN_KEY_NAME -ErrorAction SilentlyContinue).$env:RUN_KEY_NAME
        $want = '"' + (Join-Path $installDir $env:RUN_KEY_TARGET) + '"'
        if ($value -ne $want) { throw "Run value $env:RUN_KEY_NAME is '$value'; want '$want'" }
    }
    Assert-RuntimeDirs
    Assert-Shortcut
    Assert-ArpIcon
    if (-not (Test-Path -LiteralPath (Join-Path $installDir 'LICENSE'))) { throw "$installDir has no LICENSE" }
    $wanted = $env:THIRD_PARTY -eq 'all' -or ($env:THIRD_PARTY -eq 'newer' -and $msi -eq $lastMsi)
    $listed = Test-Path -LiteralPath (Join-Path $installDir 'third-party-licenses.txt')
    if ($listed -ne $wanted) { throw "third-party-licenses.txt in ${installDir}: $listed, want $wanted" }
    Write-Host "$(Split-Path -Leaf $msi) is installed; third-party-licenses.txt there: $listed, as built."

    foreach ($name in @($env:UPDATE_TASK, $env:BOOT_TASK) | Where-Object { $_ }) {
        $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if (-not $task) { throw "scheduled task '$name' was not registered" }
        # On a laptop it has to start, and to go on, without mains power.
        if ($task.Settings.DisallowStartIfOnBatteries -or $task.Settings.StopIfGoingOnBatteries) {
            throw "scheduled task '$name' depends on mains power"
        }
    }
    if ($env:BOOT_TASK) {
        # Products on a later roots also run it every five minutes, without an end.
        $boot, $other = @((Get-ScheduledTask -TaskName $env:BOOT_TASK).Triggers).Where({ $_.CimClass.CimClassName -eq 'MSFT_TaskBootTrigger' }, 'Split')
        if ($boot.Count -ne 1 -or $boot[0].Delay -ne 'PT2M') {
            throw "scheduled task '$env:BOOT_TASK' does not run two minutes after a start: $($boot | Out-String)"
        }
        if ($other.Count -gt 1 -or ($other.Count -and ($other[0].CimClass.CimClassName -ne 'MSFT_TaskTimeTrigger' -or $other[0].Repetition.Interval -ne 'PT5M' -or $other[0].Repetition.Duration))) {
            throw "scheduled task '$env:BOOT_TASK' runs at times that it should not: $($other | Out-String)"
        }
        # With nothing to finish it has to succeed, and quietly.
        $result = Invoke-BootTask
        if ($result -ne 0) { throw "scheduled task '$env:BOOT_TASK' returned $result" }
        # While an update is unfinished the task starts the program that was moved
        # aside. The stand-in for it always fails.
        Copy-Item "$env:SystemRoot\System32\whoami.exe" "$binary.old"
        $result = Invoke-BootTask
        if ($result -ne 0) { throw "scheduled task '$env:BOOT_TASK' returned $result with a replaced program left behind" }
        Copy-Item "$env:SystemRoot\System32\whoami.exe" "$binary.old" # the product clears it away
        New-Item "$binary.old.json" | Out-Null
        $result = Invoke-BootTask
        if ($result -eq 0) { throw "scheduled task '$env:BOOT_TASK' did not start the program that an update moved aside" }
        Remove-Item "$binary.old"
        $result = Invoke-BootTask
        if ($result -ne 0) { throw "scheduled task '$env:BOOT_TASK' returned $result with a record and no program beside it" }
        Remove-Item "$binary.old.json" -ErrorAction SilentlyContinue
    }

    $added = @(Get-ChildItem Cert:\LocalMachine\Root | Where-Object { $before.root -notcontains $_.Thumbprint })
    if ($added.Count -ne 1) { throw "expected the install to trust one certificate, it trusted $($added.Count)" }
    Write-Host "Trusted: $($added[0].Subject)"

    $link = & $binary setup link --wait 60s
    if ($LASTEXITCODE -ne 0) { throw "setup link exited $LASTEXITCODE" }
    if ($link -notmatch "^https://localhost:$env:PORT/setup#code=[A-Z0-9]+$") { throw "setup link printed an unexpected line" }
    $code = ($link -split '#code=')[1]
    if (Select-String -Path (Join-Path $logs '*.log') -SimpleMatch $code -Quiet) {
        throw "an msiexec log holds the setup code"
    }
    $https = Invoke-WebRequest -Uri "https://localhost:$env:PORT/__version" -UseBasicParsing
    if ($https.StatusCode -ne 200) { throw "/__version answered $($https.StatusCode) over a trusted TLS connection" }
    Write-Host "Service running, rule Domain+Private on $env:PORT, data directory private, certificate trusted (TLS verified), setup link printed."
}

function Invoke-BootTask {
    Start-ScheduledTask -TaskName $env:BOOT_TASK
    $end = (Get-Date).AddSeconds(60)
    do {
        Start-Sleep -Seconds 1
        $state = (Get-ScheduledTask -TaskName $env:BOOT_TASK).State
    } while ($state -eq 'Running' -and (Get-Date) -lt $end)
    if ($state -eq 'Running') { throw "scheduled task '$env:BOOT_TASK' is still running" }
    (Get-ScheduledTaskInfo -TaskName $env:BOOT_TASK).LastTaskResult
}

# PURGE=1 leaves nothing of the data, whatever the service wrote last.
function Assert-Purged([string]$when, [string]$log) {
    if (Test-Path -LiteralPath $dataDir) {
        Get-ChildItem -LiteralPath $dataDir -Recurse -Force | ForEach-Object FullName | Write-Host
        Select-String -LiteralPath $log -Pattern 'QuietExec|Not removed' | ForEach-Object Line | Write-Host
        throw "$when, $dataDir is still there"
    }
    if (-not (Select-String -LiteralPath $log -SimpleMatch "QuietExec:  Removed $dataDir" -Quiet)) { throw "$when, the log does not say that it removed $dataDir" }
}

# Some of a service's files are open to the system alone.
function Remove-Data([string]$path) {
    takeown.exe /f $path /a /r /d y | Out-Null
    icacls.exe $path /grant '*S-1-5-32-544:F' /t /q | Out-Null
    Remove-Item -LiteralPath $path -Recurse -Force
}

function Get-Entries {
    # An entry may go while they are read.
    @(Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -eq $env:PRODUCT } | ForEach-Object DisplayVersion | Sort-Object)
}
function Get-Running {
    @(Get-CimInstance Win32_Process | Where-Object { "$($_.ExecutablePath)".StartsWith($installDir) } |
        ForEach-Object { "$($_.ProcessId) $($_.Name)" } | Sort-Object)
}

# Compiled before it is needed: a program may let go again within that second.
Add-Type -Namespace Smoke -Name Holders -UsingNamespace Microsoft.Win32.SafeHandles -MemberDefinition @'
[DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
static extern SafeFileHandle CreateFileW(string path, uint access, uint share, IntPtr security, uint how, uint flags, IntPtr template);
[DllImport("ntdll")]
static extern int NtQueryInformationFile(SafeFileHandle file, [Out] IntPtr[] status, [Out] IntPtr[] ids, int size, int kind);
public static int[] Of(string path) {
    // To read attributes only, which no other program can refuse; links are not followed.
    using (SafeFileHandle file = CreateFileW(path, 0x80, 7, IntPtr.Zero, 3, 0x02200000, IntPtr.Zero)) {
        IntPtr[] ids = new IntPtr[256];
        // FileProcessIdsUsingFileInformation: a count, then the ids.
        if (file.IsInvalid || NtQueryInformationFile(file, new IntPtr[2], ids, ids.Length * IntPtr.Size, 47) != 0) return new int[0];
        int[] found = new int[(int)(ids[0].ToInt64() & 0xffffffff)];
        for (int i = 0; i < found.Length; i++) found[i] = (int)ids[i + 1];
        return found;
    }
}
'@
# The programs that have a file or a directory under $path open, this one left out.
function Get-Holders([string]$path) {
    foreach ($file in @($path) + @(Get-ChildItem -LiteralPath $path -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object FullName)) {
        foreach ($id in [Smoke.Holders]::Of($file) | Where-Object { $_ -ne $PID }) { "$((Get-Process -Id $id -ErrorAction SilentlyContinue).Name) ($id) has $file" }
    }
}

# Windows refuses to move a directory while a program has something in it open, and a
# virus scan may. So this waits, and says for how long and for what. Not Move-Item: that
# copies what it cannot move, and stops halfway at the open file.
function Move-Data([string]$to) {
    $took = [Diagnostics.Stopwatch]::StartNew()
    $holders = @()
    for ($try = 1; ; $try++) {
        try { [IO.Directory]::Move($dataDir, $to); break } catch {
            $why = $_.Exception.InnerException.Message
            $holders = @($holders + @(Get-Holders $dataDir) | Select-Object -Unique)
            if ($took.Elapsed.TotalSeconds -ge 10) { throw "$dataDir could not be moved, $try tries in $($took.ElapsedMilliseconds) ms: $why Open: $($holders -join '; ')" }
            Start-Sleep -Milliseconds 100
        }
    }
    if ($try -gt 1) { Write-Host "::warning::$dataDir could be moved at try $try, after $($took.ElapsedMilliseconds) ms. Windows said: $why Open: $($holders -join '; ')" }
}

# What the installer wrote since $began. An uninstall that ends well can still have left
# files alone: the log names each one, and why.
function Show-Logs([datetime]$began) {
    $written = @(Get-ChildItem -LiteralPath $logs -File | Where-Object LastWriteTime -GE $began | Sort-Object LastWriteTime)
    foreach ($log in $written) {
        $said = @(Select-String -LiteralPath $log.FullName -Pattern 'Disallowing (un)?installation of component', 'Component: .*; Installed: Local; .*Request: Absent; .*Action: Null', 'Return value 3\.' | ForEach-Object Line)
        if ($said) { Write-Host "$($log.Name) says what was refused or failed:`n$($said -join "`n")" }
    }
    if ($written) {
        Write-Host "The end of $($written[-1].Name):"
        Get-Content -LiteralPath $written[-1].FullName -Tail 80 | Write-Host
    }
}

# A case that starts and ends without the product. The next one runs after a failure
# too, so that one run shows everything that is wrong.
$script:failures = @()
function Test-Case([string]$name, [scriptblock]$case) {
    $began = Get-Date
    try { & $case; return } catch {
        $script:failures += $name
        Write-Host "::error::${name}: $_"
        Write-Host $_.ScriptStackTrace
    }
    Show-Logs $began
    try { Clear-Product } catch { Write-Host "Cleaning up after '$name' failed too: $_" }
}
function Clear-Product {
    Get-CimInstance Win32_Process | Where-Object { "$($_.ExecutablePath)".StartsWith($installDir) -and $_.ExecutablePath } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | Where-Object { $_.DisplayName -eq $env:PRODUCT } |
        ForEach-Object { Start-Process msiexec.exe -Wait -ArgumentList '/x', $_.PSChildName, 'PURGE=1', '/qn', '/norestart' }
    if (Test-Path -LiteralPath $dataDir) {
        if ((Get-Item -LiteralPath $dataDir -Force).LinkType) { (Get-Item -LiteralPath $dataDir -Force).Delete() } else { Remove-Data $dataDir }
    }
    Get-ChildItem -LiteralPath $programData -Force -Filter ".$updaterName-*" | ForEach-Object { if ($_.LinkType) { $_.Delete() } else { Remove-Data $_.FullName } }
    if (Test-Path -LiteralPath "$dataDir-moved") { Remove-Data "$dataDir-moved" }
    foreach ($path in $leftFile, $installDir, $updateRecord) { if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force } }
}

$pendingBefore = @()
$pendingBefore = @(Get-PendingRenames)
$before = Get-HostState

# Each part starts on a machine without the product and leaves it so. A job may
# run one of them, so none may use what another left.
if ($env:PART -in 'all', 'install') {
    Test-Case 'install, repair, upgrade and remove' {
        Assert-NoRestart
        Invoke-Msi @('/i', "`"$msi`"") (Join-Path $logs 'install.log')
        Assert-Installed $before
        Assert-RefusedMidUpdate 3
        Assert-RefusedMidUpdate 4
        Start-Copies
        New-ReplacedBinaries
        New-UpdaterFolder $updaterCopy
        Set-UpdateRecord
        Invoke-Msi @('/x', "`"$msi`"") (Join-Path $logs 'uninstall.log')
        Compare-HostState $before (Get-HostState) 'After uninstall'
        Assert-Removed 'After uninstall'
        if (-not (Test-Path -LiteralPath $dataDir)) { throw "uninstall removed $dataDir without PURGE=1" }
        if (-not (Test-Path -LiteralPath $updaterCopy)) { throw "uninstall removed $updaterCopy without PURGE=1" }
        Write-Host "Data kept in $dataDir."

        Set-StaleRuntimeDirs
        Invoke-Msi @('/i', "`"$msi`"") (Join-Path $logs 'reinstall.log')
        foreach ($name in $runtimeDirs.Keys) {
            if (-not (Test-Path -LiteralPath (Join-Path $dataDir $name 'stale.sock'))) {
                throw "the stale socket in runtime directory $name is gone, so the check below no longer starts the service beside one"
            }
        }
        Assert-Installed $before
        Write-Host "Service started and listens beside a stale socket."
        Set-ItemProperty -LiteralPath $serviceKey -Name Environment -Value $operatorEnvironment -Type MultiString
        if ($env:NEWER_MSI) {
            Start-Copies
            $msi = $lastMsi
            # The product drops a record whose folder is not there, and the new package
            # asks it for the service's settings before the service is registered again.
            $settingsFolder = Join-Path $programData 'smoke'
            New-UpdaterFolder $settingsFolder
            $settings = Join-Path $settingsFolder 'service.json'
            @{ environment = $operatorEnvironment } | ConvertTo-Json | Set-Content -LiteralPath $settings
            $acl = Get-Acl -LiteralPath $settings
            $acl.SetOwner([Security.Principal.SecurityIdentifier]'S-1-5-32-544')
            Set-Acl -LiteralPath $settings -AclObject $acl
            Set-UpdateRecord
            # An upgrade removes the older version too, and must not purge with it.
            Invoke-Msi @('/i', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'upgrade.log')
            Assert-UpdateRecord 'After an upgrade'
            # The rest has no update to finish.
            Remove-Item -LiteralPath $updateRecord, $settingsFolder -Recurse -Force
            Assert-Installed $before
            Assert-ServiceEnvironment 'After an upgrade'
            Write-Host "The upgrade kept the service's environment."
        }
        Start-Copies
        Start-Reader
        Invoke-Msi @('/fa', "`"$msi`"") (Join-Path $logs 'repair.log')
        Assert-Installed $before
        Assert-ServiceEnvironment 'After a repair'
        # Windows Installer cannot delete the planted socket, and the product only
        # replaces its own, so the test takes back what it planted.
        foreach ($name in $runtimeDirs.Keys) { Remove-Item -LiteralPath (Join-Path $dataDir $name 'stale.sock') -Force }
        Start-Copies
        # One of a similar name is not the updater's. Of a link, only the link goes.
        $notOurs = Join-Path $programData ".$updaterName-notes"
        New-UpdaterFolder $notOurs
        New-UpdaterFolder (Join-Path $programData ".$updaterName-update-smoke")
        New-UpdaterFolder (Join-Path $programData ".$updaterName-updating")
        # What a write of the updater's mark leaves when it is cut off.
        $halfMark = Join-Path $programData "..$updaterName-taken-0123456789abcdef.tmp-ABCDEFGHIJKLMNOPQRSTUVW234"
        Set-Content -LiteralPath $halfMark -Value '{'
        $acl = Get-Acl -LiteralPath $halfMark
        $acl.SetOwner([Security.Principal.SecurityIdentifier]'S-1-5-32-544')
        Set-Acl -LiteralPath $halfMark -AclObject $acl
        $linked = Join-Path $programData ".$updaterName-update-link"
        New-Item -ItemType Junction -Path $linked -Target $notOurs | Out-Null
        # One that others may write to stays, though administrators own it.
        $shared = Join-Path $programData ".$updaterName-update-shared"
        New-UpdaterFolder $shared
        $acl = Get-Acl -LiteralPath $shared
        $acl.SetSecurityDescriptorSddlForm('O:BAG:SYD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1301bf;;;BU)')
        Set-Acl -LiteralPath $shared -AclObject $acl
        # And a link in the data itself.
        New-Item -ItemType Junction -Path (Join-Path $dataDir 'link') -Target $notOurs | Out-Null
        Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'purge.log') "$shared was not removed"
        Assert-Purged 'After a purge' (Join-Path $logs 'purge.log')
        Compare-HostState $before (Get-HostState) 'After a purge'
        Assert-Removed 'After a purge'
        if (Test-Path -LiteralPath $serviceKey) { throw "the uninstall left $serviceKey behind" }
        $left = @(Get-ChildItem -LiteralPath $programData -Force -Filter ".$updaterName-*" | ForEach-Object Name)
        if (($left -join ' ') -ne ".$updaterName-notes .$updaterName-update-shared") { throw "PURGE=1 left the updater's copies of the data, or took too much: '$($left -join ' ')'" }
        if (Test-Path -LiteralPath $halfMark) { throw "PURGE=1 left $halfMark behind" }
        if (-not (Test-Path -LiteralPath (Join-Path $notOurs 'copy.db'))) { throw "PURGE=1 deleted through a link" }
        Remove-Item -LiteralPath $shared -Recurse -Force
        Remove-Item -LiteralPath $notOurs -Recurse -Force
        Write-Host "PURGE=1 removed $dataDir and the updater's copies of it."
    }

    if ($env:NEWER_MSI) {
        Test-Case 'an upgrade and the way back' {
            # As the products' updater goes back: it removes the newer package first.
            Invoke-Msi @('/i', "`"$firstMsi`"") (Join-Path $logs 'back-older.log')
            $msi = $lastMsi
            Invoke-Msi @('/i', "`"$msi`"") (Join-Path $logs 'back-upgrade.log')
            Assert-Installed $before
            Invoke-Msi @('/x', "`"$msi`"") (Join-Path $logs 'back-remove.log')
            Assert-Removed 'After removing the newer version'
            $msi = $firstMsi
            Invoke-Msi @('/i', "`"$msi`"") (Join-Path $logs 'back.log')
            Assert-Installed $before
            Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'back-purge.log')
            Compare-HostState $before (Get-HostState) 'After going back and a purge'
            Assert-Removed 'After going back and a purge'
            Assert-Purged 'After going back and a purge' (Join-Path $logs 'back-purge.log')
            Write-Host 'An upgrade and the way back left nothing behind.'
        }
    }

    # The package names the folders that the service checks, and a wrong name would check
    # nothing. So the service itself says which files it refuses, and the installer has to
    # refuse at least those, while the service runs. It may refuse more, as the product's
    # updater does: a file that the service passes over, or a folder that ordinary accounts
    # can change and that the service would put right by itself.
    Test-Case 'the installer refuses what the service refuses' {
        Invoke-Msi @('/i', "`"$msi`"", 'TRUSTCERT=0') (Join-Path $logs 'folders-install.log')
        if (-not (Test-ServiceStarts)) { throw 'the service does not run after the install' }
        $folders = @($dataDir) + @(Get-ChildItem -LiteralPath $dataDir -Directory -Force | Where-Object { -not $_.LinkType } | ForEach-Object FullName)
        $refusals = 0
        foreach ($folder in $folders) {
            $planted = Join-Path $folder 'planted.txt'
            Set-Content -LiteralPath $planted -Value 'planted'
            icacls.exe $planted /grant '*S-1-5-32-545:M' | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "icacls could not change the rights of $planted" }
            $served = (Get-CimInstance Win32_Service -Filter "Name='$env:SERVICE'").ProcessId
            $log = Join-Path $logs "folders-$(Split-Path -Leaf $folder).log"
            $exit = (Start-Process msiexec.exe -ArgumentList @('/fa', "`"$msi`"", '/qn', '/l*v', "`"$log`"") -Wait -PassThru).ExitCode
            if ($exit -notin 0, 1603) { throw "with $planted, the repair exited $exit" }
            # The installer empties the folders in extra-dirs, so the service never sees a file there.
            $there = Test-Path -LiteralPath $planted
            if ($exit -and -not $there) { throw "the refused repair removed $planted" }
            $still = (Get-CimInstance Win32_Service -Filter "Name='$env:SERVICE'").ProcessId
            if ($exit -and $still -ne $served) { throw "with $planted, the refused repair stopped the service (process $served, now $still)" }
            Stop-Service $env:SERVICE -WarningAction SilentlyContinue
            Start-Service $env:SERVICE -ErrorAction SilentlyContinue
            $starts = Test-ServiceStarts
            if (-not $starts -and -not $exit) { throw "with $planted, the service does not start and the installer let it pass" }
            Write-Host "With ${planted}: the service $(if ($starts) { 'starts' } else { 'refuses' }), the installer exited $exit$(if (-not $there) { ' and removed the file' })."
            $refusals += [int][bool]$exit
            if (Test-Path -LiteralPath $planted) { Remove-Item -LiteralPath $planted -Force }
            if (-not $starts) {
                Start-Service $env:SERVICE -ErrorAction SilentlyContinue
                if (-not (Test-ServiceStarts)) { throw "the service does not start again without $planted" }
            }
        }
        if (-not $refusals) { throw 'the installer refuses none of these files, so this proves nothing' }
        Invoke-Msi @('/fa', "`"$msi`"") (Join-Path $logs 'folders-repair.log')
        if (-not (Test-ServiceStarts)) { throw 'the service does not run after a repair with nothing planted' }
        Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'folders-remove.log')
    }

    Test-Case 'PURGE=1 while the service writes' {
        # A service may make files until it stops. Which ones depends on the product and
        # the moment, so the test makes some of its own for as long as the service runs.
        Invoke-Msi @('/i', "`"$msi`"", 'TRUSTCERT=0') (Join-Path $logs 'written-install.log')
        $write = '$n = 0; while ((Get-Service $env:WRITE_WHILE).Status -eq ''Running'') { Set-Content -LiteralPath (Join-Path $env:WRITE_TO (''late-'' + ++$n + ''.txt'')) -Value x; Start-Sleep -Milliseconds 20 }'
        $env:WRITE_WHILE = $env:SERVICE
        $env:WRITE_TO = $dataDir
        $writer = Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList '-NoProfile', '-Command', $write -PassThru
        Remove-Item Env:WRITE_WHILE, Env:WRITE_TO
        $deadline = (Get-Date).AddSeconds(30)
        while (-not (Test-Path -LiteralPath (Join-Path $dataDir 'late-1.txt'))) {
            if ($writer.HasExited -or (Get-Date) -gt $deadline) { throw "nothing writes to $dataDir" }
            Start-Sleep -Milliseconds 100
        }
        Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'written.log')
        $writer.WaitForExit()
        Assert-Purged 'After a purge of files made until the service stopped' (Join-Path $logs 'written.log')
    }

    Test-Case 'PURGE=1 with a file in use' {
        # Nobody can move the data directory. An install that names another folder goes
        # as always, and nothing happens to that folder, not even in a purge. A file
        # that another program holds stays, and the uninstall says so.
        $elsewhere = Join-Path $env:RUNNER_TEMP 'not-the-products'
        New-Item -ItemType File -Path (Join-Path $elsewhere 'keep.txt') -Force | Out-Null
        $access = (Get-Acl -LiteralPath $elsewhere).Sddl
        Invoke-Msi @('/i', "`"$msi`"", "DATADIR=`"$elsewhere`"") (Join-Path $logs 'held-install.log')
        Assert-Installed $before
        $heldFile = Join-Path $dataDir 'held.txt'
        $held = [IO.File]::Open($heldFile, 'Create', 'ReadWrite', 'None')
        try { Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'held.log') "$dataDir could not be removed" } finally { $held.Dispose() }
        $names = @(Get-ChildItem -LiteralPath $elsewhere -Recurse -Force | ForEach-Object Name)
        if (($names -join ' ') -ne 'keep.txt' -or (Get-Acl -LiteralPath $elsewhere).Sddl -ne $access) { throw "the installer used $elsewhere, which DATADIR named: $($names -join ', ')" }
        # With the start of the line, since the log holds the text of the command too.
        if (-not (Select-String -LiteralPath (Join-Path $logs 'held.log') -SimpleMatch "QuietExec:  Not removed: $heldFile" -Quiet)) { throw "held.log does not name $heldFile" }
        $left = @(Get-ChildItem -LiteralPath $dataDir -Recurse -Force | ForEach-Object FullName)
        if (($left -join ' ') -ne $heldFile) { throw "PURGE=1 left more than the file in use: $($left -join ', ')" }
        Remove-Item -LiteralPath $dataDir, $elsewhere -Recurse -Force
    }

    # A link in the place of the data directory leads to what may not be the product's.
    # It stays, whoever made it, and the message says where it leads.
    foreach ($owner in 'S-1-5-32-545', 'S-1-5-32-544') {
        Test-Case "PURGE=1 with a link of $owner in the place of the data" {
            Invoke-Msi @('/i', "`"$msi`"", 'TRUSTCERT=0') (Join-Path $logs "linked-install-$owner.log")
            Stop-Service $env:SERVICE
            $moved = "$dataDir-moved"
            Move-Data $moved
            New-Item -ItemType File -Path (Join-Path $moved 'keep.txt') | Out-Null
            $access = (Get-Acl -LiteralPath $moved).Sddl
            New-Item -ItemType Junction -Path $dataDir -Target $moved | Out-Null
            icacls.exe $dataDir /setowner "*$owner" /L | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "icacls could not change the owner of the link at $dataDir" }
            if ((Get-Acl -LiteralPath $moved).Sddl -ne $access) { throw "icacls changed $moved and not the link to it" }
            $log = Join-Path $logs "linked-$owner.log"
            Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') $log "$dataDir was not removed", "it leads to $moved"
            if (-not (Test-Path -LiteralPath (Join-Path $moved 'keep.txt'))) { throw "PURGE=1 deleted through a link in the place of $dataDir" }
            if (-not (Test-Path -LiteralPath $dataDir)) { throw "PURGE=1 removed the link at $dataDir" }
            (Get-Item -LiteralPath $dataDir -Force).Delete()
            Remove-Data $moved
        }
    }

    # An administrator can keep the data on another disk. The link has to be there after
    # an uninstall, or the next version would start without the data. Trellis itself does
    # not start behind one, and nobody can say what it left trusted.
    Test-Case 'a link in the place of the data that only administrators can change' {
        Invoke-Msi @('/i', "`"$msi`"", 'TRUSTCERT=0') (Join-Path $logs 'elsewhere-install.log')
        Stop-Service $env:SERVICE
        $moved = "$dataDir-moved"
        Move-Data $moved
        New-Item -ItemType File -Path (Join-Path $moved 'keep.txt') | Out-Null
        New-Item -ItemType Junction -Path $dataDir -Target $moved | Out-Null
        icacls.exe $dataDir /setowner '*S-1-5-32-544' /L | Out-Null
        icacls.exe $dataDir /inheritance:r /grant '*S-1-5-32-544:F' '*S-1-5-18:F' /L | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "icacls could not change the rights of the link at $dataDir" }
        Invoke-Msi @('/x', "`"$msi`"") (Join-Path $logs 'elsewhere-remove.log') 'certlm.msc'
        if (-not (Test-Path -LiteralPath $dataDir) -or -not (Get-Item -LiteralPath $dataDir -Force).LinkType) { throw "after an uninstall, the link at $dataDir is gone" }
        if (-not (Test-Path -LiteralPath (Join-Path $dataDir 'keep.txt'))) { throw "after an uninstall, the data at $moved are gone" }
        (Get-Item -LiteralPath $dataDir -Force).Delete()
        Remove-Data $moved
    }

    # Anyone can make a folder of that name, so one that somebody else owns stays.
    Test-Case 'PURGE=1 with a data directory that somebody else owns' {
        Invoke-Msi @('/i', "`"$msi`"", 'TRUSTCERT=0') (Join-Path $logs 'owned-install.log')
        Stop-Service $env:SERVICE
        icacls.exe $dataDir /setowner '*S-1-5-32-545' | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "icacls could not change the owner of $dataDir" }
        Set-Unfinished 'fails'
        Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'owned.log') "$dataDir belongs to BUILTIN\Users, so it was left", 'certlm.msc'
        if (-not (Get-ChildItem -LiteralPath $dataDir -Force)) { throw "PURGE=1 deleted what is in $dataDir, which somebody else owned" }
        Remove-Data $dataDir
    }
}

$msi = $lastMsi
if ($env:PART -in 'all', 'never') {
    Test-Case 'a program that never answers' {
        # A program that never answers must not hold an uninstall for good.
        # Its certificate is not trusted here, because it could not take that back. Only
        # the product knows that, so the uninstall says where to look.
        Invoke-Msi @('/i', "`"$msi`"", 'TRUSTCERT=0') (Join-Path $logs 'never-install.log')
        Set-Unfinished 'never'
        $log = Join-Path $logs 'never.log'
        $took = [Diagnostics.Stopwatch]::StartNew()
        Invoke-Msi @('/x', "`"$msi`"") $log 'certlm.msc'
        Compare-HostState $before (Get-HostState) 'After a program that never answers'
        Assert-Removed 'After a program that never answers'
        foreach ($line in 'The product did not say whether an update is unfinished', 'Windows may still trust a certificate') {
            if (-not (Select-String -LiteralPath $log -Pattern "QuietExec:  $line.*it did not finish in time" -Quiet)) { throw "never.log does not say '$line'" }
        }
        Write-Host "A program that never answers was ended, and the uninstall went on: $([int]$took.Elapsed.TotalSeconds) seconds."
    }
}

if ($env:PART -in 'all', 'unfinished') {
    Test-Case 'an unfinished update' {
        # The updater runs the installer in the middle of an update, which looks
        # unfinished too, so that must never hold an upgrade back. Nor may it hold back
        # PURGE=1, the way to remove everything without finishing.
        Invoke-Msi @('/i', "`"$firstMsi`"") (Join-Path $logs 'unfinished-install.log')
        if ($env:NEWER_MSI) {
            Set-Unfinished
            Invoke-Msi @('/i', "`"$msi`"") (Join-Path $logs 'unfinished-upgrade.log')
            Assert-Installed $before
            Write-Host "An unfinished update did not hold the upgrade back."
        }
        Set-Unfinished
        Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'unfinished-purge.log')
        Compare-HostState $before (Get-HostState) 'After a purge during an unfinished update'
        Assert-Removed 'After a purge during an unfinished update'
        Assert-Purged 'After a purge during an unfinished update' (Join-Path $logs 'unfinished-purge.log')
        Write-Host "PURGE=1 removed everything during an unfinished update."
    }

    # An upgrade that is cut off is put right by the same installer.
    #
    # The packages released until 2026-12 took the old version off the record before
    # they installed the new one, and a cut-off upgrade of theirs could leave both
    # there. The older entry shares every file with the newer one, so removing it,
    # even with PURGE=1, may touch nothing that the newer version runs on.
    if ($env:NEWER_MSI) {
        Test-Case 'a cut-off upgrade' {
            Invoke-Msi @('/i', "`"$firstMsi`"") (Join-Path $logs 'older.log')
            $upgrade = Start-Process msiexec.exe -ArgumentList @('/i', "`"$msi`"", '/qn') -PassThru
            # Cut off any earlier, the older version is still on record in good order, and
            # the next install replaces it. Between leaving the record and giving up its
            # files there is a moment in which a cut leaves the later uninstall incomplete:
            # https://github.com/MustardSeedNetworks/.github/issues/646. So this waits until
            # the older program is gone, which comes after both.
            while ((Test-Path -LiteralPath $binary) -and -not $upgrade.HasExited) { Start-Sleep -Milliseconds 5 }
            Get-Process msiexec -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
            Get-Process msiexec -ErrorAction SilentlyContinue | Wait-Process -Timeout 30 -ErrorAction SilentlyContinue
            # Windows may still list the service as running after its process is gone. An
            # install that started in that gap once waited two minutes, then exited 1601.
            (Get-Service msiserver).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30))
            if (Get-Entries) { throw "the upgrade was not cut off between the two versions: '$((Get-Entries) -join ', ')' on record" }
            Invoke-Msi @('/i', "`"$msi`"") (Join-Path $logs 'by-hand.log')
            $entries = Get-Entries
            if ($entries.Count -ne 1) { throw "expected one version on record after a cut-off upgrade, found '$($entries -join ', ')'" }
            Assert-Installed $before
            Write-Host "The same installer put a cut-off upgrade right."
            Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'cut-off-purge.log')
            Compare-HostState $before (Get-HostState) 'After removing what a cut-off upgrade left'
            Assert-Removed 'After removing what a cut-off upgrade left'
            Assert-Purged 'After removing what a cut-off upgrade left' (Join-Path $logs 'cut-off-purge.log')
        }

        Test-Case 'two versions on record' {
            # The newer package, except that it looks for no other version and, like the
            # packages of that time, has the older one's component codes. CheckUndone
            # would stop it: here Windows is meant to miss a version that is installed.
            $besides = Join-Path $env:RUNNER_TEMP 'besides.msi'
            Copy-Item -LiteralPath $msi -Destination $besides
            $installer = New-Object -ComObject WindowsInstaller.Installer
            $database = $installer.OpenDatabase($besides, 1)
            $older = $installer.OpenDatabase($firstMsi, 0)
            $codes = $older.OpenView('SELECT `Component`, `ComponentId` FROM `Component`')
            $null = $codes.Execute()
            $changes = @(
                'DELETE FROM `Upgrade`'
                "DELETE FROM ``InstallExecuteSequence`` WHERE ``Action`` = 'CheckUndone'"
                while ($row = $codes.Fetch()) {
                    $name, $code = 1, 2 | ForEach-Object { $row.GetType().InvokeMember('StringData', 'GetProperty', $null, $row, $_) }
                    if ($code) { "UPDATE ``Component`` SET ``ComponentId`` = '$code' WHERE ``Component`` = '$name'" }
                    $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($row)
                }
            )
            $null = $codes.Close()
            foreach ($change in $changes) {
                $view = $database.OpenView($change)
                $null = $view.Execute()
                $null = $view.Close()
                $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($view)
            }
            $null = $database.Commit()
            foreach ($object in $codes, $older, $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }
            Invoke-Msi @('/i', "`"$firstMsi`"") (Join-Path $logs 'older-of-two.log')
            Invoke-Msi @('/i', "`"$besides`"") (Join-Path $logs 'besides.log')
            $entries = Get-Entries
            if ($entries.Count -ne 2) { throw "expected two versions on record, found '$($entries -join ', ')'" }

            Start-Copies
            New-UpdaterFolder $updaterCopy
            Set-UpdateRecord
            $was = Get-HostState
            $ran = Get-Running
            Invoke-Msi @('/x', "`"$firstMsi`"", 'PURGE=1') (Join-Path $logs 'older-entry.log')
            $runs = Get-Running
            if (($ran -join ', ') -ne ($runs -join ', ')) { throw "removing the older entry stopped or restarted something: '$($ran -join ', ')', then '$($runs -join ', ')'" }
            if (((Get-Entries) -join ', ') -ne $entries[1]) { throw "on record after removing the older entry: '$((Get-Entries) -join ', ')'" }
            Compare-HostState $was (Get-HostState) 'After removing the older entry'
            if (-not (Test-Path -LiteralPath $updaterCopy)) { throw "removing the older entry took the updater's copies" }
            Assert-UpdateRecord 'After removing the older entry'
            Assert-Installed $before
            Write-Host "Removing the older entry left $($runs -join ', ') running."

            Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'newer-entry.log')
            Compare-HostState $before (Get-HostState) 'After removing the newer entry too'
            Assert-Removed 'After removing the newer entry too'
            Assert-Purged 'After removing the newer entry too' (Join-Path $logs 'newer-entry.log')
            if (Test-Path -LiteralPath $updaterCopy) { throw "removing the last entry with PURGE=1 left $updaterCopy behind" }
            Write-Host "Removing the newer entry after it removed everything."
        }
    }
}

if ($script:failures) { throw "failed: $($script:failures -join '; ')" }
