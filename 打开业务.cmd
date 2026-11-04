@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please run the environment installer first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m jupyterlab "01_库存管理.ipynb" --ServerApp.root_dir="%~dp0."
if errorlevel 1 pause
