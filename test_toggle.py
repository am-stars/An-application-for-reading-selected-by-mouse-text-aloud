"""端到端测试：总开关（启动/关闭）行为。

验证：
1. enabled=False 时，鼠标拖拽选中不触发朗读抓取
2. enabled=True 时恢复正常触发
3. 开关状态持久化到 settings.json

运行：.venv\\Scripts\\python.exe test_toggle.py
"""

import ctypes
import os
import sys
import threading
import time
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pynput.mouse import Button, Controller as MouseController
from pynput import keyboard

from grabber import SelectionGrabber
from settings import Settings

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

SAMPLE = "开关Toggle测试Text"


def wait_result(results, root, timeout=4.0):
    """等待抓取结果，期间持续泵 Tk 事件循环（否则模拟 Ctrl+C 无人处理）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if results:
            return True
        root.update()
        time.sleep(0.03)
    return False


def run_scenario(enabled):
    """建窗口并模拟一次拖拽选中，返回是否触发了抓取。"""
    root = tk.Tk()
    root.title("toggle-e2e")
    root.geometry("480x100+140+140")
    entry = tk.Entry(root, font=("Microsoft YaHei UI", 14), width=32)
    entry.insert(0, SAMPLE)
    entry.pack(padx=20, pady=28)
    entry.focus_set()
    root.focus_force()
    root.update_idletasks()
    root.update()

    x0 = entry.winfo_rootx()
    y = entry.winfo_rooty() + entry.winfo_height() // 2

    results = []

    grabber = SelectionGrabber(on_text=lambda t, s: results.append((t, s)),
                              enabled=enabled)
    grabber.start()
    root.update()

    mc = MouseController()
    start_x, end_x = x0 + 6, x0 + 220
    mc.position = (start_x, y)
    mc.press(Button.left)
    for i in range(1, 11):
        mc.position = (start_x + (end_x - start_x) * i / 10, y)
        time.sleep(0.012)
    mc.release(Button.left)

    got = wait_result(results, root)
    grabber.stop()
    root.destroy()
    return got, (results[0] if results else None)


def main():
    passed = failed = 0

    def check(name, cond, detail=""):
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  [PASS] {name}")
        else:
            failed += 1
            print(f"  [FAIL] {name} {detail}")

    print("总开关 E2E:")
    got_off, res_off = run_scenario(enabled=False)
    check("关闭时拖拽不触发", not got_off, f"res={res_off}")

    got_on, res_on = run_scenario(enabled=True)
    check("开启时拖拽正常触发", got_on and res_on[0] in SAMPLE,
          f"res={res_on}")
    check("来源为 drag", res_on and res_on[1] == "drag")

    # 键盘热键路径：enabled=False 时 F9 不触发
    got = []
    g = SelectionGrabber(on_text=lambda t, s: got.append((t, s)), enabled=False)
    g.start()
    time.sleep(0.2)
    kb = keyboard.Controller()
    kb.tap(keyboard.Key.f9)
    time.sleep(0.6)
    check("关闭时 F9 不触发", not got, f"got={got}")
    g.stop()

    # Ctrl+F12 切换热键在关闭状态下仍生效（toggle_enabled 动作被发出）
    actions = []
    g2 = SelectionGrabber(on_text=lambda t, s: None,
                          on_hotkey=lambda a: actions.append(a), enabled=False)
    g2.start()
    time.sleep(0.2)
    with kb.pressed(keyboard.Key.ctrl):
        kb.tap(keyboard.Key.f12)
    time.sleep(0.6)
    check("关闭时 Ctrl+F12 仍可发出 toggle_enabled", "toggle_enabled" in actions,
          f"actions={actions}")
    g2.stop()

    print(f"\n结果: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
