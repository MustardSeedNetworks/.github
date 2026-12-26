<#
  Upgrades a product's published package while an administrator's link stands in the
  place of the data folder, says whether the link is still there, and if it is not,
  repairs it as the troubleshooting page would say. For a throwaway runner only.
#>
param([string]$Old, [string]$New, [string]$Newest, [string]$Product, [string]$Service, [string]$Data)
$ErrorActionPreference = 'Stop'
$folder = "$env:ProgramData\$Data"
$moved = "$env:SystemDrive\moved-$Data"
$logs = "$env:RUNNER_TEMP\msi-logs"

function Install([string]$what, [string]$verb, [string]$msi, [int]$want = 0) {
  $process = Start-Process msiexec.exe -Wait -PassThru -ArgumentList @($verb, "`"$msi`"", '/qn', '/norestart', 'OPENSETUP=0', 'TRUSTCERT=0', '/l*v', "`"$logs\$Product-$what.log`"")
  "RESULT $what exit=$($process.ExitCode)"
  if ($process.ExitCode -ne $want) { throw "$what ended with $($process.ExitCode)" }
}
function New-Link {
  $null = New-Item -ItemType Junction -Path $folder -Target $moved
  icacls.exe $folder /setowner '*S-1-5-32-544' /L | Out-Null
  icacls.exe $folder /inheritance:r /grant '*S-1-5-32-544:F' '*S-1-5-18:F' /L | Out-Null
  if ($LASTEXITCODE) { throw "icacls could not change the rights of $folder" }
}
# Whether the service runs, and goes on running, on what the folder leads to.
function Test-Runs {
  Start-Service $Service -ErrorAction SilentlyContinue
  Start-Sleep 15
  (Get-Service $Service).Status -eq 'Running'
}

Install 'linked-published' '/i' $Old
Stop-Service $Service
Move-Item -LiteralPath $folder -Destination $moved
Set-Content "$moved\marker.txt" 'moved'
New-Link
$ran = Test-Runs
"LINK $Product runs on data behind an administrator's link: $ran"
if (-not $ran) { Get-WinEvent -LogName Application -MaxEvents 60 | Where-Object Message -Match $Service | Select-Object -First 4 | ForEach-Object { "EVENT $($_.Message)" } }
Install 'linked-upgrade' '/i' $New
$there = [bool](Get-Item -LiteralPath $folder -Force).LinkType
"LINK $Product after the upgrade from the published package: the link is $(if ($there) { 'there' } else { 'gone' }), the data are $(if (Test-Path "$folder\marker.txt") { 'seen' } else { 'not seen' }), $moved is $(if (Test-Path "$moved\marker.txt") { 'whole' } else { 'gone' })"
if (-not $there) {
  Stop-Service $Service
  Move-Item -LiteralPath $folder -Destination "$folder-new"
  New-Link
  $runs = Test-Runs
  "LINK $Product after the repair: runs $runs, the data are $(if (Test-Path "$folder\marker.txt") { 'seen' } else { 'not seen' })"
  if ($runs -ne $ran -or -not (Test-Path "$folder\marker.txt")) { throw 'the repair does not work' }
}
if (Test-Path -LiteralPath $Newest) {
  Install 'linked-second-upgrade' '/i' $Newest
  if (-not (Get-Item -LiteralPath $folder -Force).LinkType -or -not (Test-Path "$folder\marker.txt")) { throw 'an upgrade between two packages with this installer removed the link or the data' }
  Start-Sleep 15
  if ((Get-Service $Service).Status -ne 'Running') { throw 'the service does not run after the second upgrade' }
  "LINK $Product after an upgrade between two packages with this installer: the link is there, the data are seen, the service runs"
  $New = $Newest
}
# The product does not read its record of trusted certificates behind a link, so the
# removal says what to look at.
Install 'linked-removal' '/x' $New 1603
$left = "$env:ProgramFiles\$Product - left after removal.txt"
Get-Content -LiteralPath $left
if (-not (Get-Content -Raw -LiteralPath $left).Contains('certlm.msc')) { throw 'the removal does not say what stayed' }
if (-not (Get-Item -LiteralPath $folder -Force).LinkType -or -not (Test-Path "$folder\marker.txt")) { throw 'the new package removed the link or the data' }
"OK $Product"
