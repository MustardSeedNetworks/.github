. ./lib.ps1
# 5: the installer is ended midway, then the same again
foreach ($after in 'the old service is gone', 'the new service is there') {
  Write-Host "CUT once $after"
  $null = Install 'gone5' '/x' 'trellis-selftest.msi'
  $null = Install 'fresh6' '/i' 'trellis-selftest.msi'
  Set-Operator
  sc.exe failure Trellis reset= 3600 actions= restart/60000/restart/120000/restart/300000
  $was = Get-Settings
  $p = Start-Process msiexec.exe -PassThru -ArgumentList '/i', "`"$PWD\dist\trellis-selftest-newer.msi`"", '/qn', '/norestart', 'OPENSETUP=0', '/l*v', "`"$logs\cut.log`""
  $until = (Get-Date).AddMinutes(3)
  while ((Test-Path $key) -and (Get-Date) -lt $until) { }
  if ($after -match 'new') { while (-not (Test-Path $key) -and (Get-Date) -lt $until) { } }
  Get-Process msiexec -ErrorAction SilentlyContinue | Stop-Process -Force
  Start-Sleep 5
  Write-Host "  service key: $(Test-Path $key); noted settings: $(Test-Path 'HKLM:\SOFTWARE\Mustard Seed Networks\Trellis\ServiceKept')"
  $null = Install 'again' '/i' 'trellis-selftest-newer.msi'
  Show-Difference "cut, $after, then again" $was (Get-Settings)
  Write-Host "  service: $((Get-Service Trellis -ErrorAction SilentlyContinue).Status)"
  $null = Install 'gone6' '/x' 'trellis-selftest-newer.msi'
}
