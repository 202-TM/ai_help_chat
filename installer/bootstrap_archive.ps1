$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $python)) {
    $created = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv (Join-Path $root '.venv')
        $created = $LASTEXITCODE -eq 0
    }
    if (-not $created -and (Get-Command python -ErrorAction SilentlyContinue)) {
        & python -m venv (Join-Path $root '.venv')
        $created = $LASTEXITCODE -eq 0
    }
    if (-not $created -or -not (Test-Path -LiteralPath $python)) {
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show(
            "未找到可用的 Python 3.10+。请先安装 Python（勾选 Add to PATH），再重新打开本快捷方式。`n`n下载：https://www.python.org/downloads/",
            "QQ 聊天归档",
            'OK',
            'Warning'
        ) | Out-Null
        exit 1
    }
    & $python -m pip install --disable-pip-version-check -q -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw '依赖安装失败，请检查网络后重试。' }
}

$configPath = Join-Path $root 'config.json'
$ready = $false
if (Test-Path -LiteralPath $configPath) {
    try {
        $config = Get-Content -Raw -Encoding UTF8 -LiteralPath $configPath | ConvertFrom-Json
        $account = ([string]$config.account).Trim()
        $ready = $account -and -not $account.ToUpper().StartsWith('YOUR_') -and -not $account.ToUpper().StartsWith('CHANGE_ME')
    } catch {
        $ready = $false
    }
}

if (-not $ready) {
    $message = @"
首次使用需要先配置 QQ 数据源，配置完成后才能启动归档服务。

步骤：
1. 准备 QQ Dump，并导出 profile_info.db 与 nt_msg.db；
2. 点击开始菜单里的「配置 QQ 数据源」，按提示填写账号和两个数据库路径；
3. 配置成功后再点击「QQ 聊天归档」启动服务。

详细说明见安装目录的 README.md。
"@
    if ($env:QQ_ARCHIVE_NO_UI) {
        Write-Output $message
    } else {
        $shell = New-Object -ComObject WScript.Shell
        $shell.Popup($message, 30, 'QQ 聊天归档', 48) | Out-Null
    }
    exit 0
}

& (Join-Path $root 'start.ps1')
