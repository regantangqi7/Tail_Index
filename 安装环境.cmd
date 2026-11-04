@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
    python 维护\安装环境.py --bloomberg
) else (
    py -3 维护\安装环境.py --bloomberg
)
if errorlevel 1 (
    echo Installation failed. Check the message above and the usage guide.
) else (
    echo Ready. Select the Jupyter kernel: Tail_Index ^(.venv^).
)
pause
