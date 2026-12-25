@echo off
setlocal
cd /d "%~dp0"

rem Pick the first working Python 3.10+ interpreter. Prefer the default
rem Windows py launcher, then py -3, then python from PATH.
set "PY_CMD="
py -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY_CMD=py"
if defined PY_CMD goto :have_python

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY_CMD=py -3"
if defined PY_CMD goto :have_python

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY_CMD=python"
if not defined PY_CMD goto :no_python

:have_python
%PY_CMD% -c "import tkinter" >nul 2>nul
if errorlevel 1 goto :no_tkinter

rem Install anything listed in requirements.txt. Cortex currently has no
rem third-party dependencies, so this is normally a quick no-op.
echo Installing requirements...
%PY_CMD% -m pip --version >nul 2>nul
if errorlevel 1 %PY_CMD% -m ensurepip --upgrade >nul 2>nul
%PY_CMD% -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :pip_failed

echo Starting Cortex...
rem Resolve pythonw.exe next to the Python that just installed the
rem requirements, so we launch with the same console-less interpreter.
set "LAUNCHER="
for /f "usebackq delims=" %%I in (`%PY_CMD% -c "import pathlib, sys; p = pathlib.Path(sys.executable).with_name('pythonw.exe'); print(p if p.is_file() else sys.executable)"`) do set "LAUNCHER=%%I"
if not defined LAUNCHER goto :launch_error
if not exist "%LAUNCHER%" goto :launch_error
start "" "%LAUNCHER%" "%~dp0cortex.pyw"
exit /b 0

:no_python
echo.
echo Cortex needs Python 3.10 or newer, but a suitable Python was not found.
echo Install it from:
echo   https://www.python.org/downloads/
echo Tick "Add python.exe to PATH" during setup, then run this file again.
echo.
pause
exit /b 1

:no_tkinter
echo.
echo Cortex needs Tkinter, but it is not available in this Python installation.
echo Reinstall Python with the "tcl/tk and IDLE" option enabled.
echo.
pause
exit /b 1

:pip_failed
echo.
echo Could not install the requirements from requirements.txt.
echo Check your internet connection and try again.
echo.
pause
exit /b 1

:launch_error
echo.
echo Could not find a Python window launcher. Run "python cortex.py" manually.
echo.
pause
exit /b 1
