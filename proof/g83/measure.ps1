# One case: <way> <mode of version 1> <mode of version 2, or none> [extra ...].
#   old=<way>     version 1 is packaged another way, as an upgrade from today's package
#   first=<mode>  version 1's mode from the upgrade on, for the way back
#   repair=<mode> a repair of version 1 afterwards, in that mode
#   gone, clm     Windows PowerShell cannot be started, or runs in Constrained Language
#   window        version 1 is installed with its window
param([string]$Way, [string]$First, [string]$Second, [Parameter(ValueFromRemainingArguments)][string[]]$Extra = @())
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory C:\probe -Force | Out-Null
Set-Location $PSScriptRoot
function Get-Extra([string]$name) { $Extra | Where-Object { $_ -like "$name=*" } | ForEach-Object { $_.Substring($name.Length + 1) } }
foreach ($v in 1, 2) {
  go build -ldflags "-X main.version=$v" -o "startprobe-$v.exe" .
  if ($LASTEXITCODE) { throw 'go build' }
  $use = if ($v -eq 1 -and (Get-Extra old)) { Get-Extra old } else { $Way }
  wix build probe.wxs -arch x64 -ext WixToolset.Util.wixext -d "Version=$v" -d "Way=$use" -o "probe-$v.msi"
  if ($LASTEXITCODE) { throw 'wix build' }
}
if ($Extra -contains 'gone') {
  $key = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options\powershell.exe'
  New-Item $key -Force | Out-Null; Set-ItemProperty $key Debugger 'C:\probe\nothing.exe'
}
if ($Extra -contains 'clm') { [Environment]::SetEnvironmentVariable('__PSLockdownPolicy', '4', 'Machine'); $env:__PSLockdownPolicy = '4'; Restart-Service msiserver -ErrorAction SilentlyContinue }
if ($Extra -contains 'gone' -or $Extra -contains 'clm') {
  try { "WINDOWS POWERSHELL: $(& powershell.exe -NoProfile -Command '$ExecutionContext.SessionState.LanguageMode' 2>&1)" } catch { "WINDOWS POWERSHELL: $_" }
}
function Show-Log([string]$log) {
  Select-String -LiteralPath $log -Pattern 'could not start|Action=1,Wait|CustomActionSchedule\(Action=(WatchStart|AskProduct|LogStart|FollowStart)|Quiet|THE REASON|it serves|cannot tell|Error 17|returned actual error' |
    ForEach-Object { '  ' + $_.Line.Substring(0, [Math]::Min(170, $_.Line.Length)) }
}
function Install([string]$what, [string[]]$arguments) {
  $log = "C:\probe\$what.log"; $begun = Get-Date
  $code = (Start-Process msiexec.exe -Wait -PassThru -ArgumentList ($arguments + '/qn', '/norestart', '/l*v', $log)).ExitCode
  $took = [int]((Get-Date) - $begun).TotalSeconds
  $listed = @(Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' |
    Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq 'StartProbe' } | ForEach-Object DisplayVersion)
  "RESULT $what way=$Way exit=$code took=${took}s service=$((Get-Service StartProbe -ErrorAction SilentlyContinue).Status) listed=$listed"
  Show-Log $log
}
Set-Content C:\probe\mode-1.txt $First
if ($Extra -contains 'window') { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File window.ps1; Show-Log C:\probe\window.log }
else { Install 'install-1' '/i', "`"$PWD\probe-1.msi`"" }
if ($Second -ne 'none') {
  if (Get-Extra first) { Set-Content C:\probe\mode-1.txt (Get-Extra first) }
  Set-Content C:\probe\mode-2.txt $Second
  Install 'install-2' '/i', "`"$PWD\probe-2.msi`""
}
foreach ($mode in Get-Extra repair) { Set-Content C:\probe\mode-1.txt $mode; Install "repair-$($mode -replace ':', '-')" '/f', "`"$PWD\probe-1.msi`"" }
Start-Sleep 45
"AFTER 45 s: $((Get-Service StartProbe -ErrorAction SilentlyContinue).Status)"
if (Get-Service StartProbe -ErrorAction SilentlyContinue) {
  $last = if ($Second -ne 'none') { 2 } else { 1 }
  Install 'removal' '/x', "`"$PWD\probe-$last.msi`""
}
'--- the service itself'
Get-Content C:\probe\probe.log
exit 0
