. ./lib.ps1
# 4: a stopped service stays stopped when the upgrade fails
$null = Install 'gone4' '/x' 'trellis-selftest-newer.msi'
$null = Install 'fresh5' '/i' 'trellis-selftest.msi'
Set-Operator
Stop-Service Trellis
$was = Get-Settings
$null = Install 'stopped' '/i' 'trellis-broken.msi'
Show-Difference 'stopped before' $was (Get-Settings)
Write-Host "  service: $((Get-Service Trellis).Status)"
