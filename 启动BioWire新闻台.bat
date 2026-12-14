@echo off
setlocal
set "APP=%~dp0app.py"
if exist "C:\Python314\pythonw.exe" (
  start "BioWire News Desk" "C:\Python314\pythonw.exe" "%APP%"
  exit /b 0
)
where pyw.exe >nul 2>nul
if not errorlevel 1 (
  start "BioWire News Desk" pyw.exe -3 "%APP%"
  exit /b 0
)
where pythonw.exe >nul 2>nul
if not errorlevel 1 (
  start "BioWire News Desk" pythonw.exe "%APP%"
  exit /b 0
)
echo Python 3 with Tkinter was not found. Install Python or update this launcher.
pause
