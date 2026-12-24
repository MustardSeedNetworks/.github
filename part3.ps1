. ./lib.ps1
# 3: what a good upgrade keeps of them
$null = Install 'gone3' '/x' 'trellis-selftest.msi'
$null = Install 'fresh4' '/i' 'trellis-selftest.msi'
Set-Operator
sc.exe failure Trellis reset= 3600 actions= restart/60000/restart/120000/restart/300000
$was = Get-Settings
$null = Install 'good' '/i' 'trellis-selftest-newer.msi'
Show-Difference 'good upgrade' $was (Get-Settings)
sc.exe qfailure Trellis | Write-Host
