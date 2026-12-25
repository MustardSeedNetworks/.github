# Today's released package where Windows PowerShell cannot be started, or is constrained.
param([string]$How)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory C:\probe -Force | Out-Null
gh release download -R MustardSeedNetworks/stem -p '*.msi' -D C:\probe
$msi = Get-ChildItem C:\probe\*.msi | Select-Object -First 1
"PACKAGE $($msi.Name)"
if ($How -eq 'gone') {
  $key = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options\powershell.exe'
  New-Item $key -Force | Out-Null; Set-ItemProperty $key Debugger 'C:\probe\nothing.exe'
} elseif ($How -eq 'clm') { [Environment]::SetEnvironmentVariable('__PSLockdownPolicy', '4', 'Machine'); $env:__PSLockdownPolicy = '4'; Restart-Service msiserver -ErrorAction SilentlyContinue }
try { "WINDOWS POWERSHELL: $(& powershell.exe -NoProfile -Command '$ExecutionContext.SessionState.LanguageMode' 2>&1)" } catch { "WINDOWS POWERSHELL: $_" }
$code = (Start-Process msiexec.exe -Wait -PassThru -ArgumentList '/i', "`"$($msi.FullName)`"", '/qn', '/norestart', 'OPENSETUP=0', '/l*v', 'C:\probe\stem.log').ExitCode
"RESULT stem $How exit=$code service=$((Get-Service *Stem* | ForEach-Object Status))"
Select-String C:\probe\stem.log -Pattern 'returned actual error|WixQuietExec.*(Error|rror 0x)|Return value 3|Error 17' | Select-Object -First 14 | ForEach-Object { '  ' + $_.Line.Substring(0, [Math]::Min(200, $_.Line.Length)) }
Remove-Item C:\probe\*.msi
exit 0
