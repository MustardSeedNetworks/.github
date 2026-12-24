. ./lib.ps1
# 7: the settings cannot be noted
$null = Install 'fresh8' '/i' 'trellis-selftest.msi'
Set-Operator
$was = Get-Settings; $process = (Get-CimInstance Win32_Service -Filter "Name='Trellis'").ProcessId
$parent = Split-Path $note
$before = Get-Acl $parent; $acl = Get-Acl $parent
$system = New-Object Security.Principal.SecurityIdentifier 'S-1-5-18'
$acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule $system, 'CreateSubKey', 'Deny'))
Set-Acl $parent $acl
$null = Install 'cannot-note' '/i' 'trellis-selftest-newer.msi'
Set-Acl $parent $before
$acl = Get-Acl $parent; $acl.PurgeAccessRules($system); $acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule $system, 'FullControl', 'ContainerInherit', 'None', 'Allow')); Set-Acl $parent $acl
Show-Difference 'cannot be noted' $was (Get-Settings)
Write-Host "  service: $((Get-Service Trellis).Status), the same process: $($process -eq (Get-CimInstance Win32_Service -Filter "Name='Trellis'").ProcessId)"
