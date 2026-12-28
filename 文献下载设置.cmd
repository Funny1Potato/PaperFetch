@echo off
setlocal
set "PANEL=%~dp0.agents\skills\paper-fetch\settings.py"
if not exist "%PANEL%" (
  echo Please extract the complete PaperFetch archive, including the .agents folder.
  pause
  exit /b 1
)
where pyw.exe >nul 2>nul
if not errorlevel 1 (
  start "" pyw.exe -3 -B "%PANEL%"
  exit /b 0
)
where pythonw.exe >nul 2>nul
if not errorlevel 1 (
  start "" pythonw.exe -B "%PANEL%"
  exit /b 0
)
echo Python 3.10+ with Tk is required.
pause
exit /b 1
