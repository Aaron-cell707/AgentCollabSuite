@echo off
rem AHH cross-project entry point. See ahh_launcher.py for the rules.
rem Usage: ahh.cmd ^<project-root^> ^<command^> [args...]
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
>&2 echo ahh: no usable Python interpreter found (tried AHH_PYTHON, py -3, python^).
>&2 echo ahh: install Python 3.9+ or set AHH_PYTHON to a working python.exe.
exit /b 2
:probe
%PY% -c "import sys" >nul 2>nul
if errorlevel 1 goto bad_python
%PY% "%AHH_HOME%\ahh_launcher.py" %*
exit /b %ERRORLEVEL%
:bad_python
>&2 echo ahh: cannot run "%PY%" - the interpreter probe failed.
>&2 echo ahh: install Python 3.9+ or set AHH_PYTHON to a working python.exe.
exit /b 2
