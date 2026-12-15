@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo 未找到虚拟环境 .venv，请先配置依赖。
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "src\main.py"
