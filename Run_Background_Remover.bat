@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
set "VENV=%~dp0.venv"
set "VPY=%VENV%\Scripts\python.exe"
echo ImporterUnc - Bulk Background Remover
if exist "%VPY%" goto dependencies
py -3.12 -c "import sys" >nul 2>&1
if not errorlevel 1 (
    py -3.12 -m venv "%VENV%"
    goto checkvenv
)
py -3.11 -c "import sys" >nul 2>&1
if not errorlevel 1 (
    py -3.11 -m venv "%VENV%"
    goto checkvenv
)
py -3.13 -c "import sys" >nul 2>&1
if not errorlevel 1 (
    py -3.13 -m venv "%VENV%"
    goto checkvenv
)
python -c "import sys; sys.exit(not ((3,11) <= sys.version_info[:2] <= (3,13)))" >nul 2>&1
if not errorlevel 1 (
    python -m venv "%VENV%"
    goto checkvenv
)
echo Python 3.11, 3.12 or 3.13 is required. Python 3.12 is recommended.
echo Install 64-bit Python from https://www.python.org/downloads/ and run again.
goto failed
:checkvenv
if not exist "%VPY%" goto failed
:dependencies
"%VPY%" -c "import rembg; import PIL; import onnxruntime" >nul 2>&1
if not errorlevel 1 goto run
echo Installing local background removal dependencies...
"%VPY%" -m pip install "rembg[cpu]" Pillow
if errorlevel 1 goto failed
:run
"%VPY%" "%~dp0remove_backgrounds.py" %*
if errorlevel 1 goto failed
echo.
echo Done.
pause
exit /b 0
:failed
echo.
echo Finished with errors. See the messages above and the CSV report if created.
pause
exit /b 1
