"""鼠标划词监听：拖拽选中 / 双击选词 -> 模拟 Ctrl+C -> 读取剪贴板 -> 恢复剪贴板。

工作原理（与主流划词翻译软件一致）：
1. pynput 全局监听鼠标：左键按下-移动-松开构成"拖拽选中"；
   短时间内两次小位移点击构成"双击选词"。
2. 在工作线程中先对剪贴板做全格式快照，再模拟一次 Ctrl+C，
   轮询剪贴板序列号等待目标应用写入新内容，读取其中的文本。
3. 无论成败，最后把快照恢复回剪贴板，用户原有内容不受影响。

热键：
- F9 / Ctrl+F9 : 手动朗读当前选中内容（自动朗读关闭时也可用）
- Esc          : 停止朗读（事件同时穿透给焦点应用）
- Ctrl+F11     : 切换"拖拽选中自动朗读"开关
- Ctrl+F12     : 总开关：暂停 / 恢复全部划词监听
"""

import logging
import math
import threading
import time

from pynput import keyboard, mouse

import clip

log = logging.getLogger("grabber")

DRAG_THRESHOLD_PX = 8     # 位移超过该值视为拖拽选中
DBLCLICK_WINDOW_S = 0.45  # 两次点击构成多击的时间窗口
DBLCLICK_MAX_MOVE = 6     # 多击允许的最大位移
GRAB_SETTLE_DRAG = 0.05   # 拖拽松开后等待选区稳定的时间
GRAB_SETTLE_DBL = 0.14    # 双击后等待选区稳定的时间
COPY_WAIT_TIMEOUT = 0.45  # 模拟 Ctrl+C 后等待剪贴板更新的最长时间
POLL_INTERVAL = 0.03
DUP_SUPPRESS_S = 1.5      # 相同文本在该时间内重复出现则不朗读


class SelectionGrabber:
    """划词监听器。通过 start() 启动，stop() 停止。"""

    def __init__(self, on_text, on_hotkey=None, auto_read=True, dblclick_read=True,
                 enabled=True):
        """
        :param on_text:     回调 on_text(text, source)，source in
                            {"drag", "double", "manual"}。在工作线程执行。
        :param on_hotkey:   回调 on_hotkey(action)，action in
                            {"stop", "toggle_auto", "toggle_enabled"}
        :param auto_read:   是否拖拽选中后自动朗读
        :param dblclick_read: 是否双击选词后自动朗读
        :param enabled:     总开关：关闭时忽略鼠标划词与 F9/Esc 热键
        """
        self.on_text = on_text
        self.on_hotkey = on_hotkey
        self.auto_read = auto_read
        self.dblclick_read = dblclick_read
        self.enabled = enabled

        self._kb = keyboard.Controller()
        self._pending = None
        self._wake = threading.Event()
        self._ctrl_down = False

        self._press_xy = None
        self._last_release_t = 0.0     # 上一次"小位移点击"的松开时刻
        self._last_text = ""
        self._last_text_t = 0.0

        self._worker = threading.Thread(
            target=self._grab_loop, daemon=True, name="grab-worker")
        self._worker.start()

        self._mouse = mouse.Listener(on_click=self._on_click)
        self._keys = keyboard.Listener(
            on_press=self._on_key_press, on_release=self._on_key_release)

    # ---------- 生命周期 ----------

    def start(self):
        self._mouse.start()
        self._keys.start()

    def stop(self):
        for l in (self._mouse, self._keys):
            try:
                l.stop()
            except Exception:
                pass

    def request_read(self):
        """外部主动触发一次"读取当前选中并朗读"（手动模式）。"""
        self._submit("manual")

    # ---------- 鼠标事件 ----------

    def _on_click(self, x, y, button, pressed):
        if not self.enabled:
            return
        if button != mouse.Button.left:
            return
        if pressed:
            self._press_xy = (x, y)
            return
        if self._press_xy is None:
            return
        dist = math.hypot(x - self._press_xy[0], y - self._press_xy[1])
        self._press_xy = None
        now = time.monotonic()

        if dist >= DRAG_THRESHOLD_PX:
            # 拖拽结束不参与双击判定
            self._last_release_t = 0.0
            if self.auto_read:
                self._submit("drag")
            return

        # 小位移：单击或连续多击（双击选词 / 三击选段都触发）
        if now - self._last_release_t <= DBLCLICK_WINDOW_S and dist <= DBLCLICK_MAX_MOVE:
            self._last_release_t = 0.0  # 防止四连击继续累计
            if self.dblclick_read:
                self._submit("double")
        else:
            self._last_release_t = now

    # ---------- 键盘事件 ----------

    def _on_key_press(self, key):
        # 总开关：关闭时只保留 Ctrl+F12（用于重新打开），其余热键全部忽略
        if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
            self._ctrl_down = True
            return
        if key == keyboard.Key.f12 and self._ctrl_down:
            self._fire_hotkey("toggle_enabled")
            return
        if not self.enabled:
            return
        if key == keyboard.Key.esc:
            self._fire_hotkey("stop")
            return
        if key == keyboard.Key.f9:
            self.request_read()
            return
        if key == keyboard.Key.f11 and self._ctrl_down:
            self._fire_hotkey("toggle_auto")
            return

    def _on_key_release(self, key):
        if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
            self._ctrl_down = False

    def _fire_hotkey(self, action):
        if self.on_hotkey:
            try:
                self.on_hotkey(action)
            except Exception:
                log.exception("hotkey callback failed")

    # ---------- 抓取流程 ----------

    def _submit(self, kind):
        """提交抓取请求。始终只保留最新一条（选区调整时自动去抖）。"""
        self._pending = kind
        self._wake.set()

    def _grab_loop(self):
        while True:
            self._wake.wait()
            self._wake.clear()
            kind = self._pending
            self._pending = None
            if kind is None:
                continue

            settle = GRAB_SETTLE_DBL if kind == "double" else GRAB_SETTLE_DRAG
            time.sleep(settle)
            if self._pending is not None:
                continue  # 期间来了更新的请求，丢弃本次

            try:
                text = self._grab_selected_text()
            except Exception:
                log.exception("grab failed")
                text = None

            if not text:
                continue

            now = time.monotonic()
            if (kind != "manual"
                    and text == self._last_text
                    and now - self._last_text_t < DUP_SUPPRESS_S):
                continue
            self._last_text = text
            self._last_text_t = now

            try:
                self.on_text(text, kind)
            except Exception:
                log.exception("on_text callback failed")

    def _grab_selected_text(self):
        """模拟 Ctrl+C 读取当前选中文本，全程保护剪贴板。"""
        snap = clip.snapshot()
        seq0 = clip.sequence_number()
        try:
            self._send_copy()
            # 轮询序列号，等待目标应用把选中内容写入剪贴板
            deadline = time.monotonic() + COPY_WAIT_TIMEOUT
            text = None
            while time.monotonic() < deadline:
                time.sleep(POLL_INTERVAL)
                if clip.sequence_number() != seq0:
                    text = clip.get_text()
                    break
            return text
        finally:
            clip.restore(snap)

    @staticmethod
    def _send_copy():
        kb = keyboard.Controller()
        with kb.pressed(keyboard.Key.ctrl):
            kb.tap("c")
