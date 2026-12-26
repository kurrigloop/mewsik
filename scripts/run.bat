@echo off
cd /d "%~dp0.."
if not exist ".venv\Scripts\pythonw.exe" call scripts\setup.bat
start "" ".venv\Scripts\pythonw.exe" "%~dp0..\mewsik.py"
