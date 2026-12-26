@echo off
rem Run Mewsik from source (for development). Normal users: use the installer from Releases.
setlocal
cd /d "%~dp0.."

where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo Python 3 was not found. Install it from https://www.python.org/downloads/
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  %PY% -m venv .venv || (echo Failed to create venv & pause & exit /b 1)
)
echo Installing packages...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install --upgrade -r requirements.txt || (echo Package install failed & pause & exit /b 1)
".venv\Scripts\python.exe" -c "import static_ffmpeg; static_ffmpeg.add_paths()"
echo.
echo Done. Start it with scripts\run.bat
pause
