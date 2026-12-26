# What is there after an upgrade: files that are the same in both versions, and a
# program whose newer package has a lower file version than the older one.
$ErrorActionPreference = 'Stop'
$folder = "$env:ProgramFiles\Trellis"
$logs = "$env:RUNNER_TEMP\msi-logs"
$null = New-Item -ItemType Directory -Force $logs
function Install([string]$verb, [string]$msi, [string]$name) {
  $log = "$logs\$name.log"
  $exit = (Start-Process msiexec.exe -Wait -PassThru -ArgumentList $verb, "`"$PWD\dist\$msi.msi`"", '/qn', '/norestart', 'OPENSETUP=0', 'TRUSTCERT=0', '/l*v', "`"$log`"").ExitCode
  if ($exit -ne 0) { throw "msiexec $verb $msi ended with $exit" }
  Select-String -LiteralPath $log -Pattern 'Disallowing', 'keyfile exists' | ForEach-Object { "  log: $($_.Line)" }
}
function Get-Version([string]$file) { $v = (Get-Item -LiteralPath $file).VersionInfo; if ($v.FileVersion) { '{0}.{1}.{2}.{3}' -f $v.FileMajorPart, $v.FileMinorPart, $v.FileBuildPart, $v.FilePrivatePart } else { 'no version' } }
$packed = [ordered]@{ 'trellisd.exe' = 'dist\trellisd.exe'; 'install-npcap.ps1' = '.github\actions\windows-msi\install-npcap.ps1'; 'same.exe' = 'dist\same.exe'; 'lower.exe' = 'dist\lower\lower.exe'; 'higher.exe' = 'dist\higher\higher.exe' }
$bad = @()
foreach ($pair in @('today-0.0.1', 'today-0.0.2'), @('today-0.0.1', 'own-0.0.2'), @('own-0.0.1', 'own-0.0.2')) {
  $what = $pair -join ' to '
  Write-Host "== $what"
  Install '/i' $pair[0] "$($pair[0])-before-$($pair[1])" | Write-Host
  Install '/i' $pair[1] "$($pair[0])-to-$($pair[1])" | Write-Host
  foreach ($name in $packed.Keys) {
    $file = Join-Path $folder $name
    $said = if (-not (Test-Path -LiteralPath $file)) { 'MISSING' }
    elseif ((Get-FileHash $file).Hash -ne (Get-FileHash $packed[$name]).Hash) { "NOT THE PACKAGE'S OWN ($(Get-Version $file))" }
    else { "right ($(Get-Version $file))" }
    Write-Host "$what | $name | $said"
    if ($said -notlike 'right*') { $bad += "$what | $name | $said" }
  }
  Install '/x' $pair[1] "$($pair[1])-removed-after-$($pair[0])" | Write-Host
  Write-Host "$what | after the uninstall | $(if (Test-Path -LiteralPath $folder) { "LEFT: $((Get-ChildItem $folder -Recurse -Name) -join ', ')" } else { 'nothing left' })"
}
$bad | ForEach-Object { Write-Host "::error::$_" }
if ($bad) { exit 1 }
