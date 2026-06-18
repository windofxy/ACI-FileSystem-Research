@echo off
setlocal
cd /d "%~dp0"
start "ACI-File-Tools" ".venv\Scripts\python.exe" "main.py"
