$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $python)) {
    Write-Host '请先双击「QQ 聊天归档」完成首次环境初始化。' -ForegroundColor Yellow
    Read-Host '按回车退出'
    exit 1
}

Write-Host 'QQ 聊天归档 - 数据源配置' -ForegroundColor Cyan
Write-Host '需要 QQ Dump 导出的 profile_info.db 与 nt_msg.db。' -ForegroundColor DarkGray
$account = Read-Host 'QQ 号'
$dump = Read-Host 'QQ Dump 目录'
$profile = Read-Host 'profile_info.db 完整路径'
$messageDb = Read-Host 'nt_msg.db 完整路径'

if (-not $account -or -not $dump -or -not $profile -or -not $messageDb) {
    Write-Host '输入不完整，已取消。' -ForegroundColor Yellow
    Read-Host '按回车退出'
    exit 1
}

Push-Location $root
try {
    & $python -u archive.py configure --qqdump-dir $dump --account $account --profile-db $profile --message-db $messageDb
    if ($LASTEXITCODE -ne 0) {
        Write-Host '配置失败，请检查路径与 QQ Dump 是否可用。' -ForegroundColor Red
        Read-Host '按回车退出'
        exit 1
    }
} finally {
    Pop-Location
}

Write-Host '配置成功，正在启动归档服务...' -ForegroundColor Green
& (Join-Path $root 'start.ps1')
