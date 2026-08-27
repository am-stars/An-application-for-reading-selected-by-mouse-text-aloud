@echo off
rem 划词朗读 - 一键启动（无控制台窗口后台运行）
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo [!] 未找到虚拟环境，请先执行:
    echo     python -m venv .venv
    echo     .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "app.py"
