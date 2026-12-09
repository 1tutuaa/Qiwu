@echo off
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -m uvicorn app.commerce.server:app --host 127.0.0.1 --port 8011
pause
