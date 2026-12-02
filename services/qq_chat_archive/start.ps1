$ErrorActionPreference = 'Stop'
$archiveRoot = $PSScriptRoot
$pythonPath = Join-Path $archiveRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    $pythonPath = Join-Path $archiveRoot '..\..\.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Python environment not found.' }
$config = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $archiveRoot 'config.json') | ConvertFrom-Json
$url = 'http://127.0.0.1:' + $config.port

$lockPath = Join-Path $archiveRoot 'startup.lock'
$lockStream = $null
try {
    $lockStream = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
} catch {}

try {
    $healthy = $false
    try {
        $health = Invoke-RestMethod ($url + '/health') -TimeoutSec 2
        $healthy = $health.service -eq 'QQ Chat Archive'
    } catch {}
    if (-not $healthy -and $null -ne $lockStream) {
        $archiveProcess = Start-Process -FilePath $pythonPath -ArgumentList '-B -u archive.py serve' -WorkingDirectory $archiveRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $archiveRoot 'service.stdout.log') -RedirectStandardError (Join-Path $archiveRoot 'service.stderr.log') -PassThru
        for ($attempt = 0; $attempt -lt 120; $attempt++) {
            Start-Sleep -Milliseconds 300
            try {
                $health = Invoke-RestMethod ($url + '/health') -TimeoutSec 1
                if ($health.service -eq 'QQ Chat Archive') {
                    $healthy = $true
                    $archiveProcess.Id | Set-Content -Encoding ASCII -LiteralPath (Join-Path $archiveRoot 'service.pid')
                    break
                }
            } catch {}
            if ($archiveProcess.HasExited) { break }
        }
    } elseif (-not $healthy) {
        for ($attempt = 0; $attempt -lt 50; $attempt++) {
            Start-Sleep -Milliseconds 300
            try { $health = Invoke-RestMethod ($url + '/health') -TimeoutSec 1; if ($health.service -eq 'QQ Chat Archive') { $healthy = $true; break } } catch {}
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
        if (-not $groupRunning -and $null -ne $lockStream) {
            $groupLaunch = @{
                FilePath = $pythonPath
                ArgumentList = '-B -u group_bridge.py'
                WorkingDirectory = $archiveRoot
                WindowStyle = 'Hidden'
                RedirectStandardOutput = (Join-Path $archiveRoot 'group-bridge.stdout.log')
                RedirectStandardError = (Join-Path $archiveRoot 'group-bridge.stderr.log')
            }
            $bridgeProc = Start-Process @groupLaunch -PassThru
            for ($attempt = 0; $attempt -lt 30; $attempt++) {
                Start-Sleep -Milliseconds 200
                try {
                    $groupHealth = Invoke-RestMethod ($groupUrl + '/health') -TimeoutSec 1
                    if ($groupHealth.service -eq 'Jev QQ Group') {
                        $bridgeProc.Id | Set-Content -Encoding ASCII -LiteralPath (Join-Path $archiveRoot 'group-bridge.pid')
                        break
                    }
                } catch {}
                if ($bridgeProc.HasExited) { break }
            }
        }
    }
} finally {
    if ($null -ne $lockStream) { $lockStream.Dispose() }
}

$encodedToken = [uri]::EscapeDataString([string]$config.ui_token)
Start-Process ($url + '/#token=' + $encodedToken)
