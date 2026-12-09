@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set PYTHONUTF8=1
set GRADIO_ANALYTICS_ENABLED=False
"%~dp0..\..\Envs\IndexTTS\main\Scripts\python.exe" app.py --open-browser
if errorlevel 1 pause
