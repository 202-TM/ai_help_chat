param([string]$GradleCommand = 'gradle')
$ErrorActionPreference = 'Stop'
if (-not $env:ANDROID_HOME) { $env:ANDROID_HOME = Join-Path $env:LOCALAPPDATA 'Android/Sdk' }
if (-not $env:JAVA_HOME -and (Test-Path 'C:/Program Files/Android/Android Studio/jbr')) {
    $env:JAVA_HOME = 'C:/Program Files/Android/Android Studio/jbr'
}
$sourceHash = [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($PSScriptRoot))).Substring(0,12)
$outputRoot = Join-Path $env:TEMP "ai-help-chat-build-$sourceHash"
Push-Location $PSScriptRoot
try {
    & $GradleCommand "-PchatBuildRoot=$outputRoot" testDebugUnitTest assembleDebug lintDebug --console=plain
    if ($LASTEXITCODE -ne 0) { throw 'Android build or checks failed' }
    $deliveryRoot = Join-Path $PSScriptRoot '../../work/android'
    New-Item -ItemType Directory -Force -Path $deliveryRoot | Out-Null
    Copy-Item -LiteralPath (Join-Path $outputRoot 'app/outputs/apk/debug/app-debug.apk') -Destination (Join-Path $deliveryRoot 'ai-help-chat-android-debug.apk')
    Write-Output (Join-Path $deliveryRoot 'ai-help-chat-android-debug.apk')
} finally { Pop-Location }
