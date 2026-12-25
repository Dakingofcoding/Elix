@echo off
title ELIX setup
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo [ELIX] First run: installing systems. This takes a few minutes...
  python -m venv .venv || (echo Python 3.10+ is required: https://python.org & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install -q --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -q --prefer-binary -r requirements.txt || (echo Install failed. & pause & exit /b 1)
)
".venv\Scripts\python.exe" -c "import fastapi, pystray, edge_tts, playwright" 2>nul || ".venv\Scripts\python.exe" -m pip install -q --prefer-binary -r requirements.txt
if not exist ".env" copy ".env.example" ".env" >nul
rem Win+R -> "elix": (re)build bin\elix.exe and keep this folder's bin on your PATH
powershell -NoProfile -ExecutionPolicy Bypass -File "launcher\build_launcher.ps1" >nul 2>&1
rem Elix now lives in the tray. Press the Apps key (or Ctrl+Alt+E), or Win+R -> elix, to call him.
start "" ".venv\Scripts\pythonw.exe" elix_tray.pyw
exit /b 0
