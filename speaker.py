"""TTS 朗读器：基于 Windows SAPI SpVoice。

- 独立 COM 线程：SAPI 的 COM 接口必须始终在同一线程使用，
  外部（UI / 监听线程）只通过线程安全的方法交互。
- 中英文自动检测并切换语音（中文优先用 Huihui，英文用 Zira）。
- 音色可固定：settings["voice"] 存语音描述（空 = 自动切换），
  每次朗读前读取，切换即时生效。
- 新朗读会立即打断旧朗读；stop() 可随时停止。
- 语速 / 音量在每次朗读前从 settings 读取，改动即时生效。
"""

import logging
import threading
import time

import pythoncom
import win32com.client

log = logging.getLogger("speaker")

SVSFLAGS_ASYNC = 1
SVSFPurgeBeforeSpeak = 2

STATE_IDLE = "idle"
STATE_SPEAKING = "speaking"
STATE_STOPPED = "stopped"


def detect_language(text):
    """极简语言检测：有中文字符按中文读，纯 ASCII 字母按英文读。

    SAPI 的中文语音可以直接朗读夹杂的英文单词，因此混合文本统一走中文。
    """
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    latin = sum(1 for c in text if c.isascii() and c.isalpha())
    if cjk == 0 and latin > 0:
        return "en"
    return "zh"


def list_system_voices():
    """枚举系统 SAPI 语音（可在任意线程调用一次，如 UI 启动时）。

    返回 [(描述, 名称)] 列表，如
    [("Microsoft Huihui Desktop - Chinese (Simplified)", "Microsoft Huihui Desktop"), ...]
    失败时返回空列表。
    """
    voices = []
    try:
        pythoncom.CoInitialize()
        try:
            v = win32com.client.Dispatch("SAPI.SpVoice")
            vs = v.GetVoices()
            for i in range(vs.Count):
                item = vs.Item(i)
                desc = item.GetDescription() or f"Voice {i}"
                voices.append((desc, i))
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        log.exception("list_system_voices failed")
    return voices


class Speaker:
    """朗读器。用法：speaker.speak("你好") / speaker.stop()"""

    def __init__(self, settings, on_state=None):
        """
        :param settings: Settings 实例，朗读时实时读取 rate / volume / max_chars
        :param on_state: 回调 on_state(state, text)。state 为
                         STATE_SPEAKING / STATE_IDLE / STATE_STOPPED。
                         回调在 TTS 线程执行，UI 侧需自行转线程。
        """
        self.settings = settings
        self.on_state = on_state

        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._queue = []      # 最多保留 1 条待朗读文本
        self._gen = 0         # 代际号：每次请求自增，使旧朗读失效

        self._thread = threading.Thread(
            target=self._run, daemon=True, name="tts-worker")
        self._thread.start()

    # ---------- 对外接口（线程安全） ----------

    def speak(self, text):
        text = (text or "").strip()[: int(self.settings["max_chars"])]
        if not text:
            return
        with self._cv:
            self._gen += 1
            self._queue = [text]
            self._cv.notify_all()

    def stop(self):
        with self._cv:
            self._gen += 1        # 使当前朗读失效（TTS 线程会执行 Skip）
            self._queue.clear()
            self._cv.notify_all()

    # ---------- 内部实现 ----------

    def _notify(self, state, text=""):
        if self.on_state:
            try:
                self.on_state(state, text)
            except Exception:  # 回调异常不能影响 TTS 线程
                log.exception("on_state callback failed")

    def _run(self):
        pythoncom.CoInitialize()
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voices = self._collect_voices(voice)
            log.info("SAPI voices: %s", voices)
            while True:
                with self._cv:
                    while not self._queue:
                        self._cv.wait()
                    text = self._queue.pop(0)
                    gen = self._gen

                self._speak_once(voice, voices, text, gen)
        finally:
            pythoncom.CoUninitialize()

    @staticmethod
    def _collect_voices(voice):
        """收集可用语音。

        返回 {"zh": index, "en": index, "all": {描述: index}}。
        "all" 供固定音色选择使用（含用户在 Windows 语音设置中加装的全部语音）。
        """
        found = {"zh": None, "en": None, "all": {}}
        try:
            vs = voice.GetVoices()
            for i in range(vs.Count):
                desc = vs.Item(i).GetDescription() or f"Voice {i}"
                name = (vs.Item(i).GetAttribute("Name") or "")
                found["all"][desc] = i
                blob = f"{desc} {name}".lower()
                if "chinese" in blob or "中文" in desc or "zh" in blob.lower():
                    if found["zh"] is None:
                        found["zh"] = i
                elif "english" in blob:
                    if found["en"] is None:
                        found["en"] = i
        except Exception:
            log.exception("collect voices failed")
        return found

    def _speak_once(self, voice, voices, text, gen):
        # 音色选择：settings["voice"] 非空则固定使用该音色，否则按语言自动
        override = str(self.settings.get("voice") or "")
        try:
            voice.Rate = int(self.settings["rate"])
            voice.Volume = int(self.settings["volume"])
            if override and override in voices["all"]:
                idx = voices["all"][override]
            else:
                idx = voices.get(detect_language(text))
            if idx is not None:
                voice.Voice = voice.GetVoices().Item(idx)
        except Exception:
            log.exception("apply voice settings failed")

        self._notify(STATE_SPEAKING, text)
        try:
            # 异步 + 清除旧队列；之后轮询完成状态或打断信号
            voice.Speak(text, SVSFLAGS_ASYNC | SVSFPurgeBeforeSpeak)
        except Exception:
            log.exception("Speak failed")
            self._notify(STATE_IDLE)
            return

        interrupted = False
        deadline = time.monotonic() + 600  # 超长文本保底，避免永久挂起
        while time.monotonic() < deadline:
            with self._lock:
                stale = self._gen != gen
            if stale:
                try:
                    voice.Skip("Sentence", 0x7FFFFFFF)
                except Exception:
                    log.exception("Skip failed")
                interrupted = True
                break
            try:
                # True = 本次朗读已自然完成（每轮最多阻塞 40ms 以响应打断）
                if voice.WaitUntilDone(40):
                    break
            except Exception:
                log.exception("WaitUntilDone failed")
                break
            time.sleep(0.01)

        self._notify(STATE_STOPPED if interrupted else STATE_IDLE)
