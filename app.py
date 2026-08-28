"""划词朗读 - 主程序

鼠标拖拽选中文本 / 双击选词后自动朗读；支持系统托盘后台运行。

模块组装：
    grabber  划词监听（模拟 Ctrl+C 获取选中文本，剪贴板全程保护）
    speaker  TTS 朗读（SAPI，中英文自动切换语音）
    settings 用户配置持久化
    ui/tray  tkinter 状态窗 + 系统托盘

线程模型：tkinter 只在主线程操作；pynput / TTS / 托盘线程的请求
统一通过 UI 队列转发到主循环执行。
"""

import ctypes
import logging
import logging.handlers
import os
import queue
import socket
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw
import pystray

from grabber import SelectionGrabber
from settings import Settings
from speaker import (Speaker, STATE_IDLE, STATE_SPEAKING, STATE_STOPPED,
                     list_system_voices)

log = logging.getLogger("app")

APP_TITLE = "划词朗读"
APP_DIR = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), "SelectToSpeak")
INSTANCE_PORT = 47613  # 单实例保护端口（仅本机回环）

# ---------- 深色配色 ----------
BG = "#1e1f22"
CARD = "#2b2d31"
CARD_HOVER = "#34373d"
FG = "#e8eaed"
SUB = "#9aa0a6"
ACCENT = "#5b8cff"
GREEN = "#4ade80"
YELLOW = "#fbbf24"
DANGER_BG = "#3a2530"
DANGER_ACTIVE = "#4a2f3c"
FONT = ("Microsoft YaHei UI", 10)
FONT_SMALL = ("Microsoft YaHei UI", 9)
FONT_TITLE = ("Microsoft YaHei UI", 12, "bold")


def enable_dpi_awareness():
    """让窗口与鼠标坐标体系一致（pynput 是物理像素），同时 UI 更清晰。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def setup_logging():
    os.makedirs(APP_DIR, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        handlers=[logging.handlers.RotatingFileHandler(
            os.path.join(APP_DIR, "app.log"),
            maxBytes=1_000_000, backupCount=1, encoding="utf-8")],
    )


class SharedState:
    """跨线程共享的展示状态（UI 线程轮询读取）。"""

    def __init__(self, auto=True, dbl=True, enabled=True):
        self._lock = threading.Lock()
        self.tts = STATE_IDLE
        self.text = ""
        self.auto = auto
        self.dbl = dbl
        self.enabled = enabled
        self.msg = ""
        self.msg_t = 0.0

    def set_tts(self, state, text=None):
        with self._lock:
            self.tts = state
            if text is not None:
                self.text = text
            if state == STATE_IDLE:
                self.text = ""

    def set_flags(self, auto=None, dbl=None, enabled=None):
        with self._lock:
            if auto is not None:
                self.auto = auto
            if dbl is not None:
                self.dbl = dbl
            if enabled is not None:
                self.enabled = enabled

    def flash(self, msg):
        with self._lock:
            self.msg = msg
            self.msg_t = time.monotonic()

    def snapshot(self):
        with self._lock:
            return dict(tts=self.tts, text=self.text, auto=self.auto,
                        dbl=self.dbl, enabled=self.enabled,
                        msg=self.msg, msg_t=self.msg_t)


def _try_bind_instance_port():
    """绑定单实例端口。失败（端口已被占用）返回 None，表示已有实例。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.bind(("127.0.0.1", INSTANCE_PORT))
        srv.listen(1)
        return srv
    except OSError:
        srv.close()
        return None


def _wake_existing_instance():
    """通知已运行的实例把主窗口弹到前台。"""
    try:
        with socket.create_connection(
                ("127.0.0.1", INSTANCE_PORT), timeout=1.0) as c:
            c.sendall(b"SHOW")
        return True
    except OSError:
        return False


class App:
    def __init__(self):
        self.settings = Settings()
        self.state = SharedState(
            auto=self.settings["auto_read"],
            dbl=self.settings["dblclick_read"],
            enabled=self.settings["enabled"])
        self._ui_queue = queue.Queue()

        self.root = tk.Tk()

        # ---- 单实例保护：已有实例则唤醒其窗口并退出本次启动 ----
        self._instance_srv = _try_bind_instance_port()
        if self._instance_srv is None:
            log.info("already running: waking existing instance and exiting")
            _wake_existing_instance()
            self.root.destroy()
            raise SystemExit(0)
        threading.Thread(target=self._instance_listener,
                         daemon=True, name="instance-guard").start()

        self.speaker = Speaker(self.settings, on_state=self._on_tts_state)
        self.grabber = SelectionGrabber(
            on_text=self._on_text,
            on_hotkey=self._on_hotkey,
            auto_read=self.settings["auto_read"],
            dblclick_read=self.settings["dblclick_read"],
            enabled=self.settings["enabled"])

        self._build_ui()
        self.tray = self._build_tray()
        self._last_ui = None
        self._poll()

    def _instance_listener(self):
        """监听后续实例的唤醒请求，弹出主窗口。"""
        while True:
            try:
                conn, _ = self._instance_srv.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.recv(64)
                except OSError:
                    pass
            self.post(self.show_window)

    # ---------- 线程边界：其他线程 -> UI 队列 ----------

    def post(self, fn):
        self._ui_queue.put(fn)

    def _on_text(self, text, source):
        log.info("speak(%s, %d chars)", source, len(text))
        self.speaker.speak(text)

    def _on_tts_state(self, state, text):
        self.state.set_tts(state, text if state == STATE_SPEAKING else None)

    def _on_hotkey(self, action):
        if action == "stop":
            self.speaker.stop()
        elif action == "toggle_auto":
            self.post(self.toggle_auto)
        elif action == "toggle_enabled":
            self.post(self.toggle_enabled)

    # ---------- UI ----------

    def _build_ui(self):
        r = self.root
        r.title(APP_TITLE)
        r.configure(bg=BG)
        r.attributes("-topmost", True)
        r.geometry("430x396")
        r.minsize(430, 396)
        r.protocol("WM_DELETE_WINDOW", self.hide_window)

        # 头部：状态点 + 标题 + 总开关 + 提示消息
        head = tk.Frame(r, bg=BG)
        head.pack(fill="x", padx=16, pady=(14, 8))
        self.dot = tk.Label(head, text="\u25cf", fg=SUB, bg=BG,
                            font=("Microsoft YaHei UI", 14))
        self.dot.pack(side="left")
        self.status_var = tk.StringVar(value="监听中 · 划词即朗读")
        tk.Label(head, textvariable=self.status_var, fg=FG, bg=BG,
                 font=FONT_TITLE).pack(side="left", padx=(8, 0))
        self.msg_var = tk.StringVar(value="")
        tk.Label(head, textvariable=self.msg_var, fg=ACCENT, bg=BG,
                 font=FONT_SMALL).pack(side="right", padx=(8, 0))
        # 总开关（启动 / 关闭）
        self.btn_enabled = tk.Button(
            head, text="\u25b6 启动", command=self.toggle_enabled,
            bg=ACCENT, fg="white", activebackground="#7298ff",
            activeforeground="white", relief="flat", bd=0, cursor="hand2",
            font=FONT_SMALL, padx=12, pady=3)
        self.btn_enabled.pack(side="right")

        # 朗读内容展示区
        self.text_box = tk.Text(
            r, height=5, bg=CARD, fg=FG, wrap="word", relief="flat",
            font=FONT, padx=12, pady=10, state="disabled",
            insertbackground=FG)
        self.text_box.pack(fill="both", expand=True, padx=16, pady=(0, 10))

        # 第一行按钮
        row1 = tk.Frame(r, bg=BG)
        row1.pack(fill="x", padx=16)
        self.btn_stop = self._mkbtn(row1, "\u23f9 停止朗读", self.do_stop)
        self.btn_auto = self._mkbtn(row1, "", self.toggle_auto)
        self.btn_dbl = self._mkbtn(row1, "", self.toggle_dbl)
        self.btn_enabled_row = self._mkbtn(row1, "", self.toggle_enabled)

        # 第二行：语速 / 音量
        row2 = tk.Frame(r, bg=BG)
        row2.pack(fill="x", padx=16, pady=(10, 0))
        self._mk_stepper(row2, "语速", -10, 10, "rate")
        tk.Frame(row2, bg=BG, width=18).pack(side="left")
        self._mk_stepper(row2, "音量", 0, 100, "volume", step=10, fmt="{:d}%")

        # 第三行：音色选择
        row3 = tk.Frame(r, bg=BG)
        row3.pack(fill="x", padx=16, pady=(10, 0))
        tk.Label(row3, text="音色", fg=SUB, bg=BG,
                 font=FONT_SMALL).pack(side="left")
        self._build_voice_combo(row3)

        # 底部：热键说明 + 窗口按钮
        foot = tk.Frame(r, bg=BG)
        foot.pack(fill="x", padx=16, pady=(10, 14))
        hint = "Ctrl+F12 开关监听 · F9 手动朗读 · Esc 停止 · Ctrl+F11 开关自动朗读"
        tk.Label(foot, text=hint, fg=SUB, bg=BG, font=FONT_SMALL).pack(side="left")
        self._mkbtn(foot, "隐藏到托盘", self.hide_window, small=True)
        self._mkbtn(foot, "退出", self.quit_app, small=True, danger=True)

        self._refresh_toggle_labels()

    def _mkbtn(self, parent, text, cmd, small=False, danger=False):
        bg = DANGER_BG if danger else CARD
        active = DANGER_ACTIVE if danger else CARD_HOVER
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=FG,
                      activebackground=active, activeforeground=FG,
                      relief="flat", bd=0, cursor="hand2",
                      font=FONT_SMALL if small else FONT,
                      padx=12 if small else 14, pady=4 if small else 6)
        b.pack(side="left", padx=(0, 8))
        return b

    def _mk_stepper(self, parent, label, lo, hi, key, step=1, fmt="{:+d}"):
        tk.Label(parent, text=label, fg=SUB, bg=BG,
                 font=FONT_SMALL).pack(side="left")
        state = {"val": int(self.settings[key])}

        def apply():
            show.config(text=fmt.format(state["val"]))
            self.settings[key] = state["val"]  # 写入即持久化

        def dec():
            state["val"] = max(lo, state["val"] - step)
            apply()

        def inc():
            state["val"] = min(hi, state["val"] + step)
            apply()

        for txt, cmd in (("\u2212", dec), ("+", inc)):
            b = tk.Button(parent, text=txt, command=cmd, bg=CARD, fg=FG,
                          activebackground=CARD_HOVER, activeforeground=FG,
                          relief="flat", bd=0, width=2, cursor="hand2",
                          font=FONT_SMALL)
            b.pack(side="left", padx=(6, 0))
            b.bind("<Enter>", lambda e, w=b: w.config(bg=CARD_HOVER))
            b.bind("<Leave>", lambda e, w=b: w.config(bg=CARD))
        show = tk.Label(parent, text=fmt.format(state["val"]), fg=FG, bg=BG,
                        width=6, font=FONT_SMALL)
        show.pack(side="left", padx=(6, 0))

    def _build_voice_combo(self, parent):
        """音色下拉框：自动 + 系统全部 SAPI 语音（含后装的）。"""
        self._voice_auto_label = "自动（中英文切换）"
        # 启动时枚举一次系统语音；失败时仅剩"自动"选项
        self._voices = list_system_voices()  # [(desc, index)]
        # 显示名：取描述中 ' - ' 前的短名，便于下拉框展示
        display_of = {}
        for desc, _idx in self._voices:
            display_of[desc] = desc.split(" - ")[0].strip()
        # 显示名 -> 全描述（还原用）
        self._display_to_desc = {v: k for k, v in display_of.items()}
        options = [self._voice_auto_label] + list(self._display_to_desc)

        # 深色 ttk.Combobox 样式
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Voice.TCombobox",
                        fieldbackground=CARD, background=CARD_HOVER,
                        foreground=FG, arrowcolor=FG, bordercolor=CARD,
                        lightcolor=CARD, darkcolor=CARD, padding=3)
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "white")
        self.root.option_add("*TCombobox*Listbox.font", FONT_SMALL)

        current = str(self.settings.get("voice") or "")
        if current not in display_of:
            current = ""  # 语音已被卸载等 -> 回退自动
        self._voice_var = tk.StringVar(
            value=display_of.get(current, self._voice_auto_label))

        combo = ttk.Combobox(
            parent, textvariable=self._voice_var, values=options,
            state="readonly", style="Voice.TCombobox", font=FONT_SMALL,
            width=30, cursor="hand2")
        combo.pack(side="left", padx=(8, 0), fill="x", expand=True)
        combo.bind("<<ComboboxSelected>>", self._on_voice_selected)

    def _on_voice_selected(self, _event=None):
        display = self._voice_var.get()
        desc = self._display_to_desc.get(display, "")
        self.settings["voice"] = desc  # 写入即持久化，下次朗读生效
        if desc:
            self.state.flash(f"音色：{display}")
        else:
            self.state.flash("音色：自动切换")

    # ---------- 动作（以下方法均在主线程 UI 队列中执行） ----------

    def do_stop(self):
        self.speaker.stop()
        self.state.flash("已停止")

    def toggle_auto(self):
        self.grabber.auto_read = not self.grabber.auto_read
        self.settings["auto_read"] = self.grabber.auto_read
        self.state.set_flags(auto=self.grabber.auto_read)
        on = self.grabber.auto_read
        self.state.flash("自动朗读：开" if on else "自动朗读：关")
        self._refresh_toggle_labels()
        self._tray_notify("自动朗读：开" if on else "自动朗读：关")

    def toggle_dbl(self):
        self.grabber.dblclick_read = not self.grabber.dblclick_read
        self.settings["dblclick_read"] = self.grabber.dblclick_read
        self.state.set_flags(dbl=self.grabber.dblclick_read)
        on = self.grabber.dblclick_read
        self.state.flash("双击朗读：开" if on else "双击朗读：关")
        self._refresh_toggle_labels()

    def toggle_enabled(self):
        """总开关：关闭时停止朗读并忽略所有划词/热键（Ctrl+F12 除外）。"""
        self.grabber.enabled = not self.grabber.enabled
        self.settings["enabled"] = self.grabber.enabled
        self.state.set_flags(enabled=self.grabber.enabled)
        on = self.grabber.enabled
        if on:
            self.state.flash("监听已启动")
            self._tray_notify("监听已启动")
        else:
            self.speaker.stop()          # 关闭时立即静音
            self.state.flash("监听已关闭")
            self._tray_notify("监听已关闭（Ctrl+F12 重新启动）")
        self._refresh_toggle_labels()

    def _refresh_toggle_labels(self):
        self.btn_auto.config(
            text="自动朗读：开" if self.grabber.auto_read else "自动朗读：关")
        self.btn_dbl.config(
            text="双击朗读：开" if self.grabber.dblclick_read else "双击朗读：关")
        if self.grabber.enabled:
            self.btn_enabled.config(text="\u23f8 关闭", bg=ACCENT,
                                    activebackground="#7298ff")
            self.btn_enabled_row.config(
                text="监听：开", bg=ACCENT, activebackground="#7298ff")
        else:
            self.btn_enabled.config(text="\u25b6 启动", bg="#4a3b2a",
                                    activebackground="#5a4a37")
            self.btn_enabled_row.config(text="监听：关", bg="#4a3b2a",
                                        activebackground="#5a4a37")

    def hide_window(self):
        self.root.withdraw()

    def show_window(self):
        self.root.deiconify()
        self.root.lift()

    def quit_app(self):
        log.info("quit")
        try:
            self.grabber.stop()
        except Exception:
            pass
        try:
            self.speaker.stop()
        except Exception:
            pass
        try:
            self._instance_srv.close()
        except Exception:
            pass
        try:
            self.tray.stop()
        except Exception:
            pass
        self.root.destroy()

    # ---------- 托盘 ----------

    @staticmethod
    def _tray_image(color):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([2, 2, 62, 62], 16, fill=color)
        d.polygon([(18, 27), (25, 27), (34, 17), (34, 47), (25, 37), (18, 37)],
                  fill="white")
        d.arc([36, 24, 46, 40], -55, 55, fill="white", width=4)
        d.arc([33, 18, 55, 46], -50, 50, fill="white", width=3)
        return img

    def _build_tray(self):
        self._icon_idle = self._tray_image("#5b8cff")
        self._icon_speaking = self._tray_image("#31c48d")
        self._icon_off = self._tray_image("#6b7280")

        menu = pystray.Menu(
            pystray.MenuItem("显示主窗口",
                             lambda *_: self.post(self.show_window), default=True),
            pystray.MenuItem(
                "停止监听 / 启动监听（Ctrl+F12）",
                lambda *_: self.post(self.toggle_enabled),
                checked=lambda item: self.grabber.enabled),
            pystray.MenuItem("停止朗读", lambda *_: self.speaker.stop()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "拖拽选中自动朗读",
                lambda *_: self.post(self.toggle_auto),
                checked=lambda item: self.grabber.auto_read),
            pystray.MenuItem(
                "双击选词朗读",
                lambda *_: self.post(self.toggle_dbl),
                checked=lambda item: self.grabber.dblclick_read),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda *_: self.post(self.quit_app)),
        )
        icon = pystray.Icon("select_to_speak", self._icon_idle,
                            APP_TITLE, menu)
        icon.run_detached()
        return icon

    def _tray_notify(self, msg):
        try:
            self.tray.notify(msg, APP_TITLE)
        except Exception:
            log.debug("tray notify failed", exc_info=True)

    # ---------- 状态轮询（主线程） ----------

    def _poll(self):
        try:
            while True:
                try:
                    fn = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                fn()
            snap = self.state.snapshot()
            if snap != self._last_ui:
                self._last_ui = snap
                self._apply_state(snap)
        except Exception:
            log.exception("poll failed")
        if self.root.winfo_exists():
            self.root.after(150, self._poll)

    def _apply_state(self, snap):
        if not snap["enabled"]:
            # 总开关关闭：优先展示，托盘灰色
            self.dot.config(fg="#6b7280")
            self.status_var.set("已关闭 · Ctrl+F12 启动")
            self._tray_set_icon("off")
            self._show_text("")
        elif snap["tts"] == STATE_SPEAKING:
            self.dot.config(fg=GREEN)
            self.status_var.set("朗读中")
            self._tray_set_icon(True)
            self._show_text(snap["text"])
        elif snap["tts"] == STATE_STOPPED:
            self.dot.config(fg=YELLOW)
            self.status_var.set("已停止")
            self._tray_set_icon(False)
        else:
            self.dot.config(fg=SUB)
            self.status_var.set("监听中 · 划词即朗读")
            self._tray_set_icon(False)
            self._show_text("")

        if snap["msg"] and time.monotonic() - snap["msg_t"] < 2.5:
            self.msg_var.set(snap["msg"])
        else:
            self.msg_var.set("")

    def _show_text(self, text):
        display = (text or "")[:500].strip()
        self.text_box.config(state="normal")
        self.text_box.delete("1.0", "end")
        if display:
            self.text_box.insert("1.0", display)
        self.text_box.config(state="disabled")

    def _tray_set_icon(self, speaking):
        """speaking: True=朗读中 / False=监听中 / "off"=已关闭。"""
        try:
            if speaking == "off":
                icon = self._icon_off
            elif speaking:
                icon = self._icon_speaking
            else:
                icon = self._icon_idle
            self.tray.icon = icon
        except Exception:
            pass

    # ---------- 入口 ----------

    def run(self):
        self.grabber.start()
        log.info("started: enabled=%s auto_read=%s dblclick=%s rate=%s vol=%s",
                 self.grabber.enabled, self.grabber.auto_read,
                 self.grabber.dblclick_read,
                 self.settings["rate"], self.settings["volume"])
        if not self.grabber.enabled:
            # 上次退出时总开关是关的：明确提醒，避免"划词没反应"的困惑
            self.root.after(800, lambda: self._tray_notify(
                "监听处于关闭状态 · 按 Ctrl+F12 或点窗口「启动」开始朗读"))
        self.root.mainloop()


def main():
    enable_dpi_awareness()
    setup_logging()
    try:
        App().run()
    except SystemExit:
        raise
    except Exception:
        # pythonw 无控制台，任何崩溃必须落盘否则完全不可见
        log.exception("app crashed")
        raise


if __name__ == "__main__":
    main()
