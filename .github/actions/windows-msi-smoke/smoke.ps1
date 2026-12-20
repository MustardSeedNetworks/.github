# The windows-msi-smoke action's test. Inputs arrive in the environment.
$ErrorActionPreference = 'Stop'

$msi = (Resolve-Path -LiteralPath $env:MSI).Path
$binary = Join-Path $env:ProgramFiles (Join-Path $env:INSTALL_DIR $env:BINARY_NAME)
$dataDir = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) $env:DATA_DIR
$ruleName = "$env:PRODUCT web interface"
$logs = Join-Path $env:RUNNER_TEMP 'msi-logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null

function Get-HostState {
    [ordered]@{
        root     = @(Get-ChildItem Cert:\LocalMachine\Root | ForEach-Object Thumbprint | Sort-Object)
        firewall = @(Get-NetFirewallRule | ForEach-Object { "$($_.DisplayName)|$($_.Profile)|$($_.Direction)" } | Sort-Object)
        services = @(Get-Service | ForEach-Object Name | Sort-Object)
        tasks    = @(Get-ScheduledTask | ForEach-Object { "$($_.TaskPath)$($_.TaskName)" } | Sort-Object)
        path     = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    }
}

function Compare-HostState($before, $after, [string]$when) {
    $failed = $false
    foreach ($key in $before.Keys) {
        $diff = Compare-Object @($before[$key]) @($after[$key])
        if ($diff) {
            $failed = $true
            Write-Host "::error::$when, $key differs from before the install:"
            $diff | Format-Table -AutoSize | Out-String | Write-Host
        }
    }
    if ($failed) { throw "$when the host is not as it was before the install" }
    Write-Host "$when, trust store, firewall, services, tasks and PATH match the pre-install state."
}

function Invoke-Msi([string[]]$arguments, [string]$log) {
    $p = Start-Process -FilePath msiexec.exe -ArgumentList ($arguments + @('/qn', '/l*v', "`"$log`"")) -Wait -PassThru
    if ($p.ExitCode -notin 0, 3010) {
        Get-Content -LiteralPath $log -Tail 80 | Write-Host
        throw "msiexec $($arguments -join ' ') exited $($p.ExitCode)"
    }
}

function Assert-Installed($before) {
    $service = Get-Service -Name $env:SERVICE
    if ($service.Status -ne 'Running') { throw "service $env:SERVICE is $($service.Status)" }

    $rule = @(Get-NetFirewallRule -DisplayName $ruleName)
    if ($rule.Count -ne 1) { throw "expected one firewall rule '$ruleName', found $($rule.Count)" }
    $profiles = $rule[0].Profile.ToString()
    if ($profiles -notmatch 'Domain' -or $profiles -notmatch 'Private' -or $profiles -match 'Public') {
        throw "firewall rule profiles are '$profiles'; want Domain and Private only"
    }
    $port = ($rule[0] | Get-NetFirewallPortFilter).LocalPort
    if ("$port" -ne $env:PORT) { throw "firewall rule opens port $port; want $env:PORT" }

    $acl = Get-Acl -LiteralPath $dataDir
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    $grants = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) |
        ForEach-Object { $_.IdentityReference.Value } | Sort-Object -Unique)
    if (-not $acl.AreAccessRulesProtected -or $owner -ne 'S-1-5-32-544' -or ($grants -join ',') -ne 'S-1-5-18,S-1-5-32-544') {
        throw "data directory ACL: protected=$($acl.AreAccessRulesProtected) owner=$owner grants=$($grants -join ',')"
    }

    if ($env:UPDATE_TASK -and -not (Get-ScheduledTask -TaskName $env:UPDATE_TASK -ErrorAction SilentlyContinue)) {
        throw "scheduled task '$env:UPDATE_TASK' was not registered"
    }

    $added = @(Get-ChildItem Cert:\LocalMachine\Root | Where-Object { $before.root -notcontains $_.Thumbprint })
    if ($added.Count -ne 1) { throw "expected the install to trust one certificate, it trusted $($added.Count)" }
    Write-Host "Trusted: $($added[0].Subject)"

    $link = & $binary setup link --wait 60s
    if ($LASTEXITCODE -ne 0) { throw "setup link exited $LASTEXITCODE" }
    if ($link -notmatch "^https://localhost:$env:PORT/setup#code=[A-Z0-9]+$") { throw "setup link printed an unexpected line" }
    $code = ($link -split '#code=')[1]
    if (Select-String -Path (Join-Path $logs '*.log') -SimpleMatch $code -Quiet) {
        throw "an msiexec log holds the setup code"
    }
    $https = Invoke-WebRequest -Uri "https://localhost:$env:PORT/__version" -UseBasicParsing
    if ($https.StatusCode -ne 200) { throw "/__version answered $($https.StatusCode) over a trusted TLS connection" }
    Write-Host "Service running, rule Domain+Private on $env:PORT, data directory private, certificate trusted (TLS verified), setup link printed."
}

$before = Get-HostState

Invoke-Msi @('/i', "`"$msi`"") (Join-Path $logs 'install.log')
Assert-Installed $before
Invoke-Msi @('/x', "`"$msi`"") (Join-Path $logs 'uninstall.log')
Compare-HostState $before (Get-HostState) 'After uninstall'
if (-not (Test-Path -LiteralPath $dataDir)) { throw "uninstall removed $dataDir without PURGE=1" }
Write-Host "Data kept in $dataDir."

Invoke-Msi @('/i', "`"$msi`"") (Join-Path $logs 'reinstall.log')
Assert-Installed $before
Invoke-Msi @('/x', "`"$msi`"", 'PURGE=1') (Join-Path $logs 'purge.log')
Compare-HostState $before (Get-HostState) 'After a purge'
if (Test-Path -LiteralPath $dataDir) { throw "PURGE=1 left $dataDir behind" }
Write-Host "PURGE=1 removed $dataDir."
