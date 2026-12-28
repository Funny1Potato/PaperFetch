@echo off
setlocal DisableDelayedExpansion
set "PANEL=%~dp0.agents\skills\paper-fetch\settings.py"
if not exist "%PANEL%" (
  echo Please extract the complete PaperFetch archive, including the .agents folder.
  pause
  exit /b 1
)

rem Probe the same interpreter that will run the panel, including a real Tcl/Tk startup.
set "CHECK=import sys; sys.exit(1) if sys.version_info < (3, 10) else None; import tkinter as tk; from tkinter import ttk; root = tk.Tk(); root.withdraw(); root.destroy()"
set "PYTHON=py.exe -3"
%PYTHON% -B -X utf8 -c "%CHECK%" >nul 2>&1
if not errorlevel 1 goto launch
set "PYTHON=python.exe"
%PYTHON% -B -X utf8 -c "%CHECK%" >nul 2>&1
if not errorlevel 1 goto launch
echo PaperFetch requires Python 3.10 or newer with Tcl/Tk.
echo Install or repair Python from python.org, select "tcl/tk and IDLE",
echo and enable the Python launcher or add Python to PATH.
pause
exit /b 1

:launch
%PYTHON% -B -X utf8 "%PANEL%"
if not errorlevel 1 exit /b 0
echo PaperFetch failed to start. Check the error above and the extracted files.
pause
exit /b 1
