@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" goto launch
py -3.12 -c "import sys" >nul 2>&1
if not errorlevel 1 goto create312
py -3 -c "import sys; sys.exit(not ((3,11) <= sys.version_info[:2] <= (3,14)))" >nul 2>&1
if not errorlevel 1 goto createpy
python -c "import sys; sys.exit(not ((3,11) <= sys.version_info[:2] <= (3,14)))" >nul 2>&1
if not errorlevel 1 goto createpython
echo Install Python 3.12 from https://www.python.org/downloads/windows/
echo Then reopen Windows Terminal and run .\start.cmd again.
goto failed

:create312
py -3.12 -m venv ".venv"
if errorlevel 1 goto failed
goto launch

:createpy
py -3 -m venv ".venv"
if errorlevel 1 goto failed
goto launch

:createpython
python -m venv ".venv"
if errorlevel 1 goto failed

:launch
".venv\Scripts\python.exe" -m guard.windows
if errorlevel 1 goto failed
popd
exit /b 0

:failed
popd
pause
exit /b 1
