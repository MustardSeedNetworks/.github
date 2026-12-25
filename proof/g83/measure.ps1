# One case: <way> <mode of version 1> <mode of version 2, or none>.
param([string]$Way, [string]$First, [string]$Second)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory C:\probe -Force | Out-Null
Set-Location $PSScriptRoot
foreach ($v in 1, 2) {
  go build -ldflags "-X main.version=$v" -o "startprobe-$v.exe" .
  if ($LASTEXITCODE) { throw 'go build' }
  wix build probe.wxs -arch x64 -ext WixToolset.Util.wixext -d "Version=$v" -d "Way=$Way" -o "probe-$v.msi"
  if ($LASTEXITCODE) { throw 'wix build' }
}
function Install([int]$v) {
  $log = "C:\probe\install-$v.log"
  $begun = Get-Date
  $code = (Start-Process msiexec.exe -Wait -PassThru -ArgumentList '/i', "`"$PWD\probe-$v.msi`"", '/qn', '/norestart', '/l*v', $log).ExitCode
  $took = [int]((Get-Date) - $begun).TotalSeconds
  $service = Get-Service StartProbe -ErrorAction SilentlyContinue
  $listed = @(Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' |
    Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq 'StartProbe' } | ForEach-Object DisplayVersion)
  Write-Output "RESULT way=$Way v=$v exit=$code took=${took}s service=$($service.Status) listed=$listed"
  Select-String -LiteralPath $log -Pattern 'could not start|Executing op: ServiceControl|Executing op: CustomActionSchedule\(Action=(WatchStart|AskProduct)|StartProbe could|Rollback:' |
    ForEach-Object { '  ' + $_.Line.Substring(0, [Math]::Min(170, $_.Line.Length)) }
}
Set-Content C:\probe\mode-1.txt $First
Install 1
if ($Second -ne 'none') { Set-Content C:\probe\mode-2.txt $Second; Install 2 }
Start-Sleep 45
Write-Output "AFTER 45 s: $((Get-Service StartProbe -ErrorAction SilentlyContinue).Status)"
Write-Output '--- the service itself'
Get-Content C:\probe\probe.log
Write-Output '--- service control manager'
Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Service Control Manager' } -MaxEvents 60 |
  Where-Object Message -Match StartProbe | Sort-Object TimeCreated |
  ForEach-Object { '{0:HH:mm:ss} {1} {2}' -f $_.TimeCreated.ToUniversalTime(), $_.Id, ($_.Message -split "`n")[0].Trim() }
exit 0
