. ./lib.ps1
# 8: they cannot be written back
$deny = Start-ThreadJob -ArgumentList $note {
  param($note)
  while (-not (Get-ItemProperty $note -ErrorAction SilentlyContinue).Was) { Start-Sleep -Milliseconds 20 }
  $acl = Get-Acl $note
  $acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule (New-Object Security.Principal.SecurityIdentifier 'S-1-5-18'), 'ReadKey', 'Deny'))
  Set-Acl $note $acl
  'denied'
}
$from = Get-Date
$null = Install 'cannot-write' '/i' 'trellis-selftest-newer.msi'
Write-Host "  RESULT cannot be written back: $(Receive-Job $deny); service $((Get-Service Trellis).Status), $((Get-Service Trellis).StartType)"
Get-WinEvent -FilterHashtable @{ LogName = 'Application'; StartTime = $from; Level = 2 } -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  RESULT event: $($_.Message)" }
Stop-Job $deny
$acl = Get-Acl $note; $acl.SetSecurityDescriptorSddlForm('O:BAG:SYD:PAI(A;CI;KA;;;SY)(A;CI;KA;;;BA)'); Set-Acl $note $acl
$null = Install 'then-again' '/i' 'trellis-selftest-newer.msi'
Show-Difference 'then again' $was (Get-Settings)
Write-Host "  service: $((Get-Service Trellis).Status)"
