@echo off
setlocal
cd /d "%~dp0"
if "%~1"=="" (
  echo Drag and drop your catalogue XLSX onto this BAT file.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv
  if errorlevel 1 goto failed
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" download_images.py "%~1" --output images --report image_download_report.csv
if errorlevel 1 goto failed
pause
exit /b 0
:failed
echo Setup or download failed. Review the error above.
pause
exit /b 1
