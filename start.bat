@echo off
rem Starts Find With Me on this computer: double-click, then use http://localhost:8080
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto python_ok
echo First start: preparing Python...
python -m venv .venv
if errorlevel 1 (
  echo Python was not found. Install Python 3.11 or newer from python.org, then run this again.
  goto failed
)
:python_ok

".venv\Scripts\python.exe" -c "import duckdb, fastapi, uvicorn" 2>nul
if not errorlevel 1 goto packages_ok
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo The Python packages could not be installed. Check the internet connection and run this again.
  echo If Python is older than 3.11, install a newer one and delete the .venv folder first.
  goto failed
)
:packages_ok

if exist "frontend\dist\index.html" goto page_ok
echo Building the page...
pushd frontend
call npm ci && call npm run build
popd
if not exist "frontend\dist\index.html" (
  echo The page could not be built. Install Node.js 22 or newer from nodejs.org, then run this again.
  goto failed
)
:page_ok

".venv\Scripts\python.exe" server.py --open
if not errorlevel 1 exit /b 0

:failed
pause
exit /b 1
