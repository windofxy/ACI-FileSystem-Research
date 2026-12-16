@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto setup_needed
".venv\Scripts\python.exe" -c "import nicegui, webview, freetype, rpack, PIL" >nul 2>&1
if errorlevel 1 goto setup_needed
".venv\Scripts\python.exe" -m app.main %*
if errorlevel 1 pause
exit /b

:setup_needed
echo Install the requirements in .venv first. See README.md in the repository root.
pause
exit /b 1
