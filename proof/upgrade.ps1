<#
  Upgrades a product's published package to one that this branch builds around the
  same program: once it fails, and once, from the published package again, it is good.
  Then a removal with the data.
  What an operator set has to be there after each. For a throwaway runner only.
#>
param([string]$Old, [string]$New, [string]$Product, [string]$Service, [string]$Program, [string]$Data, [int]$Port)
$ErrorActionPreference = 'Stop'
$key = "HKLM:\SYSTEM\CurrentControlSet\Services\$Service"
$tasks = "$Product Update", "$Product Update after start"
$logs = "$env:RUNNER_TEMP\msi-logs"
$null = New-Item -ItemType Directory -Force $logs

function Install([string]$what, [string]$verb, [string]$msi, [int]$want, [string[]]$more = @()) {
  $log = "$logs\$Product-$what.log"
  $begun = Get-Date
  $process = Start-Process msiexec.exe -PassThru -ArgumentList (@($verb, "`"$msi`"", '/qn', '/norestart', 'OPENSETUP=0', '/l*v', "`"$log`"") + $more)
  $null = $process.Handle
  if (-not $process.WaitForExit(600000)) { throw "$what has not ended after 10 minutes" }
  "RESULT $what exit=$($process.ExitCode) took=$([int]((Get-Date) - $begun).TotalSeconds)s"
  Select-String -LiteralPath $log -Pattern 'QuietExec\w*:  |Error 17|returned actual error' | Select-Object -First 60 | ForEach-Object { '  ' + $_.Line.Substring(0, [Math]::Min(300, $_.Line.Length)) }
  if ($process.ExitCode -ne $want) { throw "$what ended with $($process.ExitCode), want $want" }
}
function Get-Listed {
  Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' |
    Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq $Product } | ForEach-Object DisplayVersion
}
function Get-Set {
  $values = Get-Item -LiteralPath $key
  $values.GetValueNames() | Sort-Object | ForEach-Object { "service $_ = $($values.GetValue($_, $null, 'DoNotExpandEnvironmentNames') -join '|')" }
  foreach ($query in 'qc', 'qfailure', 'qfailureflag') { sc.exe $query $Service | Where-Object { $_ -match '\S' } | ForEach-Object { "$query $($_.Trim())" } }
  foreach ($name in $tasks) {
    $task = Get-ScheduledTask -TaskName $name
    "task $name on=$($task.Settings.Enabled) as=$($task.Principal.UserId) triggers=$(@($task.Triggers | ForEach-Object { "$($_.CimClass.CimClassName) $($_.Delay)" }) -join ',')"
  }
  Get-ChildItem Cert:\LocalMachine\Root | ForEach-Object { "trusts $($_.Thumbprint) $($_.Subject)" } | Sort-Object
  "PATH $([Environment]::GetEnvironmentVariable('Path', 'Machine'))"
  Get-NetFirewallRule -DisplayName "$Product web interface" | ForEach-Object { "firewall $($_.Profile) $($_.Direction)" }
}
# Over TLS with the certificate that Windows trusts.
function Assert-Answers([string]$when) {
  for ($try = 1; ; $try++) {
    try { $null = Invoke-WebRequest "https://localhost:$Port/__version" -TimeoutSec 5; return }
    catch { if ($try -eq 45) { throw "$when, the service does not answer over trusted TLS: $_" }; Start-Sleep 2 }
  }
}
function Assert-Kept([string]$when, [string]$version) {
  if ((Get-Listed) -ne $version) { throw "$when, Windows lists '$(Get-Listed)', want '$version'" }
  if ((Get-Service $Service).Status -ne 'Running') { throw "$when, the service is $((Get-Service $Service).Status)" }
  Assert-Answers $when
  $differ = Compare-Object $script:was @(Get-Set)
  if ($differ) { throw "$when, this differs: $($differ | Out-String -Width 400)" }
  if (Get-ChildItem $env:ProgramFiles -Force -Filter "$Product-setup-*") { throw "$when, the installer left its own folder" }
  "OK $when"
}

$trusted = @(Get-ChildItem Cert:\LocalMachine\Root | ForEach-Object Thumbprint)
# The published version, with what an operator set.
function Install-Published([string]$before) {
Install "published-$before" '/i' $Old 0
$script:published = Get-Listed
Assert-Answers 'with the published version'
if (@(Get-ChildItem Cert:\LocalMachine\Root).Count -ne $trusted.Count + 1) { throw 'the published version did not have one certificate trusted' }
Set-ItemProperty -LiteralPath $key -Name Environment -Type MultiString -Value 'UPGRADE_PROOF=D:\a [b] {c} "d"'
$null = sc.exe failure $Service reset= 3600 actions= restart/60000/restart/120000/restart/300000
$null = sc.exe failureflag $Service 0
$null = sc.exe config $Service start= auto
$null = Disable-ScheduledTask -TaskName $tasks[1]
Restart-Service $Service
$script:was = @(Get-Set)
if (-not ($script:was -match "task .* on=False")) { throw 'no task is switched off, so this proves nothing about it' }
"BEFORE $published"; $script:was | Where-Object { $_ -notmatch '^(PATH|trusts)' }
}

# The new package with one more step at its end, which fails.
$fails = "$env:RUNNER_TEMP\fails.msi"
Copy-Item -LiteralPath $New -Destination $fails
$installer = New-Object -ComObject WindowsInstaller.Installer
$database = $installer.OpenDatabase($fails, 1)
$view = $database.OpenView("SELECT ``Sequence`` FROM ``InstallExecuteSequence`` WHERE ``Action`` = 'InstallFinalize'")
$null = $view.Execute()
$record = $view.Fetch()
$at = $record.GetType().InvokeMember('IntegerData', 'GetProperty', $null, $record, 1) - 1
$null = $view.Close()
foreach ($change in "INSERT INTO ``CustomAction`` (``Action``, ``Type``, ``Source``, ``Target``) VALUES ('Proof', 3106, 'TARGETDIR', '$env:SystemRoot\System32\cmd.exe /c exit 1')",
  "INSERT INTO ``InstallExecuteSequence`` (``Action``, ``Sequence``) VALUES ('Proof', $at)") {
  $change = $database.OpenView($change)
  $null = $change.Execute()
  $null = $change.Close()
  $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($change)
}
$null = $database.Commit()
foreach ($object in $record, $view, $database, $installer) { $null = [Runtime.InteropServices.Marshal]::FinalReleaseComObject($object) }

Install-Published 'fails'
Install 'fails' '/i' $fails 1603
Assert-Kept 'after an upgrade that failed' $published
Install 'published-removal' '/x' $Old 0 @('PURGE=1')
Install-Published 'good'
Install 'good' '/i' $New 0
Assert-Kept 'after a good upgrade' '99.0.0'

# Each task still does what it is for.
$null = Enable-ScheduledTask -TaskName $tasks[1]
Start-ScheduledTask -TaskName $tasks[1]
$end = (Get-Date).AddSeconds(90)
do { Start-Sleep 1; $state = (Get-ScheduledTask -TaskName $tasks[1]).State } while ($state -eq 'Running' -and (Get-Date) -lt $end)
"TASK '$($tasks[1])' $state, result $((Get-ScheduledTaskInfo -TaskName $tasks[1]).LastTaskResult)"
if ((Get-ScheduledTaskInfo -TaskName $tasks[1]).LastTaskResult -ne 0) { throw "'$($tasks[1])' fails" }

Install 'removal' '/x' $New 0 @('PURGE=1')
$left = @()
if (Get-Listed) { $left += 'the entry' }
if (Get-Service $Service -ErrorAction SilentlyContinue) { $left += 'the service' }
foreach ($name in $tasks) { if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { $left += "task $name" } }
foreach ($path in "$env:ProgramData\$Data", "$env:ProgramFiles\$Product", "$env:ProgramFiles\$Product - left after removal.txt") { if (Test-Path -LiteralPath $path) { $left += $path } }
if (Compare-Object $trusted @(Get-ChildItem Cert:\LocalMachine\Root | ForEach-Object Thumbprint)) { $left += 'a change in the trusted certificates' }
if ($left) { throw "after the removal there is still: $($left -join ', ')" }
'OK after the removal nothing is left'
