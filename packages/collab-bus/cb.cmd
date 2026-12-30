@echo off
setlocal DisableDelayedExpansion
py -3 -V >nul 2>&1
if not errorlevel 1 goto launcher
python -V >nul 2>&1
if errorlevel 1 (
  echo Python 3 required. 1>&2
  exit /b 1
)
python -B "%~dp0bus.py" %*
exit /b %errorlevel%
:launcher
py -3 -B "%~dp0bus.py" %*
exit /b %errorlevel%
