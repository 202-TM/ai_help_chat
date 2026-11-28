$ErrorActionPreference = 'Stop'
$archiveRoot = $PSScriptRoot
$config = Get-Content -Raw -LiteralPath (Join-Path $archiveRoot 'config.json') | ConvertFrom-Json
$url = 'http://127.0.0.1:' + $config.port
$healthy = $false
try {
    $health = Invoke-RestMethod ($url + '/health') -TimeoutSec 2
    $healthy = $health.service -eq 'QQ Chat Archive'
} catch {}
if (-not $healthy) {
    $archiveProcess = Start-Process -FilePath (Join-Path $archiveRoot '.venv\Scripts\python.exe') -ArgumentList '-B -u archive.py serve' -WorkingDirectory $archiveRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $archiveRoot 'service.stdout.log') -RedirectStandardError (Join-Path $archiveRoot 'service.stderr.log') -PassThru
    $archiveProcess.Id | Set-Content -LiteralPath (Join-Path $archiveRoot 'service.pid')
    for ($attempt = 0; $attempt -lt 120; $attempt++) {
        Start-Sleep -Milliseconds 300
        try { $health = Invoke-RestMethod ($url + '/health') -TimeoutSec 1; if ($health.service -eq 'QQ Chat Archive') { $healthy = $true; break } } catch {}
        if ($archiveProcess.HasExited) { break }
    }
}
if (-not $healthy) { throw 'Archive failed to start. See service.stderr.log.' }
if ($config.jev_group) {
    $groupUrl = 'http://127.0.0.1:' + $config.jev_group.port
    $groupRunning = $false
    try {
        $groupHealth = Invoke-RestMethod ($groupUrl + '/health') -TimeoutSec 2
        $groupRunning = $groupHealth.service -eq 'Jev QQ Group'
    } catch {}
    if (-not $groupRunning) {
        $groupLaunch = @{
            FilePath = (Join-Path $archiveRoot '.venv\Scripts\python.exe')
            ArgumentList = '-B -u group_bridge.py'
            WorkingDirectory = $archiveRoot
            WindowStyle = 'Hidden'
            RedirectStandardOutput = (Join-Path $archiveRoot 'group-bridge.stdout.log')
            RedirectStandardError = (Join-Path $archiveRoot 'group-bridge.stderr.log')
        }
        Start-Process @groupLaunch
    }
}
Start-Process ($url + '/?token=' + $config.ui_token)
