. ./lib.ps1
# 1: as installed
$null = Install 'fresh' '/i' 'trellis-selftest.msi'
Test-FailedUpgrade 'as installed'
$null = Install 'gone1' '/x' 'trellis-selftest.msi'
