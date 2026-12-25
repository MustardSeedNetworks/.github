# Installs version 1 with its window, and shows what the window over a refused start says.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
Add-Type -Namespace Proof -Name User -MemberDefinition '[DllImport("user32.dll")] public static extern System.IntPtr SendMessageTimeout(System.IntPtr w, uint m, System.IntPtr a, System.IntPtr b, uint f, uint t, out System.IntPtr r);'
$all = [Windows.Automation.Condition]::TrueCondition; $scope = [Windows.Automation.TreeScope]
$begun = Get-Date
$installer = Start-Process msiexec.exe -PassThru -ArgumentList '/i', "`"$PWD\probe-1.msi`"", '/norestart', '/l*v', 'C:\probe\window.log'
$null = $installer.Handle
foreach ($i in 1..600) {
  if ($installer.HasExited) { "RESULT window exit=$($installer.ExitCode) after $([int]((Get-Date) - $begun).TotalSeconds)s"; exit 0 }
  $ids = @(Get-Process msiexec -ErrorAction SilentlyContinue | ForEach-Object Id)
  foreach ($window in [Windows.Automation.AutomationElement]::RootElement.FindAll($scope::Children, $all)) {
    if ($ids -notcontains $window.Current.ProcessId) { continue }
    $parts = @($window.FindAll($scope::Descendants, $all))
    if (-not ($parts | Where-Object { $_.Current.Name -match 'could not start|ended prematurely|problem' })) { continue }
    "WINDOW after $([int]((Get-Date) - $begun).TotalSeconds)s: '$($window.Current.Name)'"
    $parts | ForEach-Object { "  $($_.Current.ControlType.ProgrammaticName): $($_.Current.Name)" }
    $area = [Windows.Forms.SystemInformation]::VirtualScreen
    $image = New-Object Drawing.Bitmap $area.Width, $area.Height
    [Drawing.Graphics]::FromImage($image).CopyFromScreen($area.Location, [Drawing.Point]::Empty, $area.Size)
    $image.Save("C:\probe\window-$i.png")
    $button = $parts | Where-Object { $_.Current.NativeWindowHandle -and ($_.Current.Name -replace '&') -in 'OK', 'Cancel', 'Finish' } | Select-Object -First 1
    $answer = [IntPtr]::Zero
    $null = [Proof.User]::SendMessageTimeout([IntPtr]$button.Current.NativeWindowHandle, 0xF5, [IntPtr]::Zero, [IntPtr]::Zero, 2, 5000, [ref]$answer)
    "pressed $($button.Current.Name)"
  }
  Start-Sleep -Milliseconds 500
}
throw 'the installer does not end'
