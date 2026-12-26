# Writes the WiX fragment for the windows-msi action's optional inputs:
# helper binaries, the sign-in Run value, runtime directories, the Start-menu
# shortcut and the icon. product.wxs
# references its ComponentGroup, so with every input empty the fragment adds
# nothing and the MSI is what it was without them.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Output,
    [Parameter(Mandatory)][string]$BinaryName,
    [string]$ExtraBinaries = '',
    [string]$RunKeyName = '',
    [string]$RunKeyTarget = '',
    [string]$ExtraDirs = '',
    [string]$ShortcutArgs = '',
    [string]$Icon = ''
)
$ErrorActionPreference = 'Stop'

# The end of a component's GUID, whose start is this version's; product.wxs uses 1 to 4.
function Get-Code([int]$number) { 'Guid="$(var.ComponentCodes)-{0:x12}"' -f $number }

$plainName = '^[A-Za-z0-9][A-Za-z0-9 ._-]*$'

function Get-Lines([string]$value) {
    @($value -split "`r?`n" | ForEach-Object Trim | Where-Object { $_ })
}

function Split-Pair([string]$line, [string]$what) {
    $at = $line.IndexOf('=')
    if ($at -lt 1 -or $at -eq $line.Length - 1) { throw "$what line '$line' is not left=right" }
    return $line.Substring(0, $at).Trim(), $line.Substring($at + 1).Trim()
}

function Escape([string]$value) { [Security.SecurityElement]::Escape($value) }

$binaries = [ordered]@{}
foreach ($line in Get-Lines $ExtraBinaries) {
    $path, $name = Split-Pair $line 'extra-binaries'
    if ($name -notmatch $plainName) { throw "extra-binaries name '$name' is not a plain name" }
    if ($name -eq $BinaryName -or $binaries.Contains($name)) { throw "extra-binaries name '$name' is used twice" }
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "extra-binaries file '$path' not found" }
    $binaries[$name] = (Resolve-Path -LiteralPath $path).Path
}

if ([bool]$RunKeyName -ne [bool]$RunKeyTarget) { throw "run-key-name and run-key-target go together" }
if ($RunKeyName) {
    if ($RunKeyName -notmatch $plainName) { throw "run-key-name '$RunKeyName' is not a plain name" }
    if (-not $binaries.Contains($RunKeyTarget)) { throw "run-key-target '$RunKeyTarget' is not one of the extra-binaries names" }
}

$dirs = [ordered]@{}
foreach ($line in Get-Lines $ExtraDirs) {
    $name, $sddl = Split-Pair $line 'extra-dirs'
    if ($name -notmatch $plainName -or $name -match '^\.+$') { throw "extra-dirs name '$name' is not a plain name" }
    if ($dirs.Contains($name)) { throw "extra-dirs name '$name' is used twice" }
    try {
        $descriptor = [Security.AccessControl.RawSecurityDescriptor]::new($sddl)
    } catch {
        throw "extra-dirs '$name' has an invalid SDDL: $($_.Exception.Message)"
    }
    # A runtime directory must not take its access from the data directory.
    if ($null -eq $descriptor.Owner -or $null -eq $descriptor.DiscretionaryAcl -or
        -not ($descriptor.ControlFlags -band [Security.AccessControl.ControlFlags]::DiscretionaryAclProtected)) {
        throw "extra-dirs '$name' SDDL must set an owner (O:) and a protected DACL (D:P)"
    }
    $dirs[$name] = $sddl
}

# Arguments is a formatted field: brackets would expand as installer properties.
if ($ShortcutArgs -match '[\[\]\r\n]') { throw "shortcut-args '$ShortcutArgs' must be one line without [ or ]" }
if ($Icon) {
    if ($Icon -notmatch '\.ico$') { throw "icon '$Icon' is not an .ico file" }
    if (-not (Test-Path -LiteralPath $Icon -PathType Leaf)) { throw "icon '$Icon' not found" }
    $Icon = (Resolve-Path -LiteralPath $Icon).Path
}

$fileIds = @{}
$i = 0
foreach ($name in $binaries.Keys) { $fileIds[$name] = "ExtraBinary$((++$i))" }

$x = [Text.StringBuilder]::new()
[void]$x.AppendLine('<?xml version="1.0" encoding="utf-8"?>')
[void]$x.AppendLine('<Wix xmlns="http://wixtoolset.org/schemas/v4/wxs">')
[void]$x.AppendLine('  <Fragment>')

$i = 0
foreach ($name in $dirs.Keys) {
    $i++
    [void]$x.AppendLine("    <DirectoryRef Id=`"DataFolder`"><Directory Id=`"ExtraDir$i`" Name=`"$(Escape $name)`" /></DirectoryRef>")
}

if ($Icon) {
    # Add/Remove Programs shows ARPPRODUCTICON; the shortcut uses the same icon.
    [void]$x.AppendLine("    <Icon Id=`"ProductIcon.ico`" SourceFile=`"$(Escape $Icon)`" />")
    [void]$x.AppendLine('    <Property Id="ARPPRODUCTICON" Value="ProductIcon.ico" />')
}
if ($ShortcutArgs) {
    [void]$x.AppendLine('    <StandardDirectory Id="ProgramMenuFolder" />')
}

[void]$x.AppendLine('    <ComponentGroup Id="Extras">')
$i = 0
foreach ($name in $binaries.Keys) {
    $i++
    $id = $fileIds[$name]
    [void]$x.AppendLine("      <Component Id=`"$id`" $(Get-Code (0x100 + $i)) Directory=`"INSTALLFOLDER`">")
    [void]$x.AppendLine("        <File Id=`"$id`" Name=`"$(Escape $name)`" Source=`"$(Escape $binaries[$name])`" KeyPath=`"yes`" />")
    [void]$x.AppendLine('      </Component>')
}
if ($RunKeyName) {
    [void]$x.AppendLine("      <Component Id=`"RunKey`" $(Get-Code 5) Directory=`"INSTALLFOLDER`">")
    [void]$x.AppendLine("        <RegistryValue Root=`"HKLM`" Key=`"Software\Microsoft\Windows\CurrentVersion\Run`" Name=`"$(Escape $RunKeyName)`"")
    [void]$x.AppendLine("                       Value=`"&quot;[#$($fileIds[$RunKeyTarget])]&quot;`" Type=`"string`" KeyPath=`"yes`" />")
    [void]$x.AppendLine('      </Component>')
}
if ($ShortcutArgs) {
    # Directly in the Start menu's Programs, not a folder of one, so uninstall
    # removes the shortcut with nothing left to clean up. Minimized, so a
    # console binary does not open a window over the browser it starts.
    $iconAttr = if ($Icon) { ' Icon="ProductIcon.ico"' } else { '' }
    [void]$x.AppendLine("      <Component Id=`"StartMenuShortcut`" $(Get-Code 6) Directory=`"ProgramMenuFolder`">")
    [void]$x.AppendLine("        <Shortcut Id=`"StartMenuShortcut`" Name=`"`$(var.ProductName)`" Target=`"[#ProductExe]`" Arguments=`"$(Escape $ShortcutArgs)`"")
    [void]$x.AppendLine("                  WorkingDirectory=`"INSTALLFOLDER`" Show=`"minimized`"$iconAttr />")
    [void]$x.AppendLine("        <RegistryValue Root=`"HKLM`" Key=`"Software\`$(var.Manufacturer)\`$(var.ProductName)`" Name=`"StartMenuShortcut`"")
    [void]$x.AppendLine('                       Value="1" Type="integer" KeyPath="yes" />')
    [void]$x.AppendLine('      </Component>')
}
# Removal is not recursive: RemoveFile deletes the files directly in the
# directory and the directory itself goes when it is empty. Nothing below it is
# followed, so a link planted there cannot point SYSTEM's delete at another
# tree. RemoveFile cannot delete a Unix socket (msiexec logs error 1920 and
# goes on), so the product removes a stale socket of its own before it listens,
# and one left there keeps the directory after an uninstall.
$i = 0
foreach ($name in $dirs.Keys) {
    $i++
    [void]$x.AppendLine("      <Component Id=`"ExtraDir$i`" $(Get-Code (0x200 + $i)) Directory=`"ExtraDir$i`">")
    [void]$x.AppendLine("        <CreateFolder><PermissionEx Sddl=`"$(Escape $dirs[$name])`" /></CreateFolder>")
    [void]$x.AppendLine("        <RemoveFile Id=`"ExtraDirFiles$i`" Name=`"*`" On=`"both`" />")
    [void]$x.AppendLine("        <RemoveFolder Id=`"ExtraDirSelf$i`" On=`"uninstall`" />")
    [void]$x.AppendLine("        <RegistryValue Root=`"HKLM`" Key=`"Software\`$(var.Manufacturer)\`$(var.ProductName)`" Name=`"RuntimeDir:$(Escape $name)`"")
    [void]$x.AppendLine("                       Value=`"[ExtraDir$i]`" Type=`"string`" KeyPath=`"yes`" />")
    [void]$x.AppendLine('      </Component>')
}
[void]$x.AppendLine('    </ComponentGroup>')

# Every user's running helper holds its file open. Stopped as SYSTEM after the
# service, on every run that replaces or removes it, so that never needs a
# reboot; taskkill's "not found" is ignored with the rest of its exits.
foreach ($name in $binaries.Keys) {
    $id = $fileIds[$name]
    [void]$x.AppendLine("    <SetProperty Id=`"Stop$id`" Sequence=`"execute`" Before=`"Stop$id`"")
    [void]$x.AppendLine("                 Value=`"&quot;[System64Folder]taskkill.exe&quot; /F /IM &quot;$(Escape $name)&quot;`" />")
    [void]$x.AppendLine("    <CustomAction Id=`"Stop$id`" BinaryRef=`"Wix4UtilCA_X64`" DllEntry=`"WixQuietExec`" Execute=`"deferred`"")
    [void]$x.AppendLine('                  Impersonate="no" Return="ignore" />')
}
if ($RunKeyName) {
    # As the operator, after InstallFinalize, through explorer.exe so the helper
    # runs unelevated in their session, as it will from the Run value. Full UI
    # only, like the Npcap step: a silent install has no operator to start it for.
    [void]$x.AppendLine('    <CustomAction Id="StartRunKeyTarget" Directory="INSTALLFOLDER" Execute="immediate" Impersonate="yes" Return="asyncNoWait"')
    [void]$x.AppendLine("                  ExeCommand=`"&quot;[WindowsFolder]explorer.exe&quot; &quot;[#$($fileIds[$RunKeyTarget])]&quot;`" />")
}

$sequence = [Text.StringBuilder]::new()
foreach ($name in $binaries.Keys) {
    [void]$sequence.AppendLine("      <Custom Action=`"Stop$($fileIds[$name])`" After=`"StopServices`"")
    [void]$sequence.AppendLine('              Condition="NOT REMOVE~=&quot;ALL&quot; OR $Binary=2 OR UPGRADINGPRODUCTCODE" />')
}
if ($RunKeyName) {
    [void]$sequence.AppendLine('      <Custom Action="StartRunKeyTarget" After="InstallFinalize"')
    [void]$sequence.AppendLine('              Condition="UILevel &gt;= 5 AND NOT REMOVE~=&quot;ALL&quot;" />')
}
if ($sequence.Length) {
    [void]$x.AppendLine('    <InstallExecuteSequence>')
    [void]$x.Append($sequence.ToString())
    [void]$x.AppendLine('    </InstallExecuteSequence>')
}
[void]$x.AppendLine('  </Fragment>')
[void]$x.AppendLine('</Wix>')

[IO.File]::WriteAllText($Output, $x.ToString(), [Text.UTF8Encoding]::new($false))
Write-Host "Extras: $($binaries.Count) helper binaries, Run value '$RunKeyName', $($dirs.Count) runtime directories, shortcut args '$ShortcutArgs', icon '$Icon'."
