@echo off
setlocal
set PYTHONUTF8=1
cd /d "%~dp0"
".venv\Scripts\python.exe" -u archive.py index
".venv\Scripts\python.exe" -u archive.py import
pause
