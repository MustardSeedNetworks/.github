. ./lib.ps1
# 6: the uninstall after a cut removes the noted settings; so does a first install that fails
$note = 'HKLM:\SOFTWARE\Mustard Seed Networks\Trellis\ServiceKept'
$null = Install 'fresh7' '/i' 'trellis-selftest.msi'
$null = New-Item $note; $null = New-ItemProperty $note -Name Was -Value Running
$null = Install 'gone7' '/x' 'trellis-selftest.msi'
