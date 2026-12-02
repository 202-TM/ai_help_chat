@echo off
setlocal
set PYTHONUTF8=1
chcp 65001 >nul
cd /d "%~dp0"
set "ARCHIVE_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%ARCHIVE_PYTHON%" set "ARCHIVE_PYTHON=%~dp0..\..\.venv\Scripts\python.exe"
if not exist "%ARCHIVE_PYTHON%" (
  echo Python environment not found.
  pause
  exit /b 1
)
if not "%~4"=="" (
  set "TABLE=%~1"
  set "PEER=%~2"
  set "DATE_FROM=%~3"
  set "DATE_TO=%~4"
) else (
  set /p TABLE=会话类型 private 或 group:
  set /p PEER=对方QQ号/UID 或群号:
  set /p DATE_FROM=开始日期 YYYY-MM-DD:
  set /p DATE_TO=结束日期 YYYY-MM-DD（包含当天）:
)
"%ARCHIVE_PYTHON%" -u archive.py import --table "%TABLE%" --peer "%PEER%" --date-from "%DATE_FROM%" --date-to "%DATE_TO%"
if errorlevel 1 (
  pause
  exit /b 1
)
"%ARCHIVE_PYTHON%" -u archive.py index
pause
