@echo off
rem 划词朗读 - 一键启动
rem 重复双击不会叠加多个实例：会唤醒已运行实例的主窗口
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo [!] 未找到虚拟环境，请先执行:
    echo     python -m venv .venv
    echo     .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)
rem pythonw 无控制台：把启动期错误重定向到日志，启动失败时可查看
start "" /B cmd /c ".venv\Scripts\pythonw.exe app.py 2>>%TEMP%\select_to_speak_error.log"
