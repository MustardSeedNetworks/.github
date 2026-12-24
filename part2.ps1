. ./lib.ps1
# 2: an operator's environment, recovery and start type
$null = Install 'fresh2' '/i' 'trellis-selftest.msi'
Set-Operator
Test-FailedUpgrade 'environment'
$null = Install 'gone2' '/x' 'trellis-selftest.msi'
$null = Install 'fresh3' '/i' 'trellis-selftest.msi'
Set-Operator
sc.exe failure Trellis reset= 3600 actions= restart/60000/restart/120000/restart/300000
sc.exe config Trellis start= demand
Test-FailedUpgrade 'environment, recovery, start type'
