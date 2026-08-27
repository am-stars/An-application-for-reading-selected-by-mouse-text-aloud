"""端到端测试：真实 tkinter 窗口 + pynput 模拟鼠标拖拽/双击。

验证完整链路：模拟鼠标拖拽选中 -> grabber 监听触发 ->
模拟 Ctrl+C -> 剪贴板取到选中文本 -> 剪贴板完整恢复。

运行：.venv\\Scripts\\python.exe test_e2e.py
（会短暂弹出测试窗口并朗读一小段文字）
"""

import ctypes
import os
import sys
import threading
import time
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pynput.mouse import Button, Controller as MouseController

import clip
from grabber import SelectionGrabber

try:  # 与 app.py 相同的 DPI 声明，保证 tk 坐标与鼠标坐标同体系
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

SAMPLE = "Hello划词朗读World端到端测试123"
SENTINEL = "E2E_SENTINEL_剪贴板哨兵内容"


def run_scenario(simulate, timeout=10):
    """通用测试骨架：建窗口 -> 注入鼠标操作 -> 等待抓取结果。"""
    root = tk.Tk()
    root.title("e2e")
    root.geometry("560x120+120+120")
    entry = tk.Entry(root, font=("Microsoft YaHei UI", 14), width=40)
    entry.insert(0, SAMPLE)
    entry.pack(padx=20, pady=30)
    entry.focus_set()
    root.focus_force()
    root.update_idletasks()
    root.update()

    x0 = entry.winfo_rootx()
    y = entry.winfo_rooty() + entry.winfo_height() // 2

    results = []
    done = threading.Event()

    def on_text(text, source):
        results.append((text, source))
        done.set()

    grabber = SelectionGrabber(on_text=on_text)
    grabber.start()
    clip.set_text(SENTINEL)  # 剪贴板哨兵，用于验证恢复

    simulate(MouseController(), x0, y, root)
    root.after(12000, root.quit)  # 超时保底

    def check_done():
        if done.is_set():
            root.quit()
        else:
            root.after(60, check_done)
    root.after(60, check_done)

    try:
        root.mainloop()
    finally:
        grabber.stop()
        root.destroy()
    return results


def drag_from_left_to_right(mc, x0, y, root):
    """从文本起点拖拽到右侧，选中一段文字。"""
    start_x = x0 + 6
    end_x = x0 + 260
    mc.position = (start_x, y)
    mc.press(Button.left)
    steps = 12
    for i in range(1, steps + 1):
        mc.position = (start_x + (end_x - start_x) * i / steps, y)
        time.sleep(0.012)
    mc.release(Button.left)


def double_click_at(mc, x0, y, root):
    """在文本中部快速双击，选中一个词。"""
    target = x0 + 80
    for _ in range(2):
        mc.position = (target, y)
        mc.press(Button.left)
        mc.release(Button.left)
        time.sleep(0.06)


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

    print("E2E 拖拽选中:")
    res = run_scenario(drag_from_left_to_right)
    text = res[0][0] if res else ""
    check("触发抓取", len(res) == 1, f"res={res}")
    check("抓到非空文本", bool(text), f"text={text!r}")
    check("文本来自选区", bool(text) and text in SAMPLE, f"text={text!r}")
    check("来源为 drag", res and res[0][1] == "drag")
    check("剪贴板已恢复", clip.get_text() == SENTINEL,
          f"got={clip.get_text()!r}")

    print("E2E 双击选词:")
    res2 = run_scenario(double_click_at)
    text2 = res2[0][0] if res2 else ""
    check("触发抓取", len(res2) == 1, f"res={res2}")
    check("抓到非空文本", bool(text2), f"text={text2!r}")
    check("文本来自选区", bool(text2) and text2 in SAMPLE, f"text={text2!r}")
    check("来源为 double", res2 and res2[0][1] == "double")

    print(f"\n结果: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
