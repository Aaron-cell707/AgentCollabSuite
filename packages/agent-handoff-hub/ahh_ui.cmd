@echo off
rem AHH desktop UI entry point. Double-click this file; see ahh.cmd for the rules.
rem Usage: ahh_ui.cmd ["<project-root>"] [--smoke] [--hold <seconds>]
setlocal EnableExtensions
set "AHH_HOME=%~dp0"
if "%AHH_HOME:~-1%"=="\" set "AHH_HOME=%AHH_HOME:~0,-1%"
set "PY="
if defined AHH_PYTHON set "PY=%AHH_PYTHON%"
if defined PY goto probe
where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 -c "import sys" >nul 2>nul
if errorlevel 1 goto try_python
set "PY=py -3"
goto probe
:try_python
where python >nul 2>nul
if errorlevel 1 goto no_python
python -c "import sys" >nul 2>nul
if errorlevel 1 goto no_python
set "PY=python"
goto probe
:no_python
>&2 echo ahh_ui: no usable Python interpreter found (tried AHH_PYTHON, py -3, python).
>&2 echo ahh_ui: install Python 3.9+ with tkinter, or set AHH_PYTHON to a working python.exe.
pause
exit /b 2
:probe
%PY% -c "import tkinter" >nul 2>nul
if errorlevel 1 goto no_tk
for /f "delims=" %%I in ('%PY% -c "import sys;print(sys.executable)"') do set "PYEXE=%%I"
set "PYW=%PYEXE:python.exe=pythonw.exe%"
if not exist "%PYW%" goto launch_console
start "" "%PYW%" "%AHH_HOME%\ahh_ui.py" %*
exit /b 0
:launch_console
%PY% "%AHH_HOME%\ahh_ui.py" %*
exit /b %ERRORLEVEL%
:no_tk
>&2 echo ahh_ui: %PY% cannot import tkinter - the window cannot start.
>&2 echo ahh_ui: repair the Python installation, or set AHH_PYTHON to one that has tkinter.
pause
exit /b 2
