"""单元测试：语言检测、剪贴板快照/恢复、TTS 状态流转。

运行：.venv\\Scripts\\python.exe test_units.py
"""

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import clip
from settings import Settings
from speaker import Speaker, STATE_SPEAKING, STATE_IDLE, STATE_STOPPED, detect_language

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def test_detect_language():
    print("detect_language:")
    check("纯中文 -> zh", detect_language("你好，世界") == "zh")
    check("纯英文 -> en", detect_language("Hello world") == "en")
    check("中英混合 -> zh", detect_language("使用 Python 编程") == "zh")
    check("数字符号 -> zh", detect_language("12345 +-=") == "zh")
    check("空串 -> zh", detect_language("") == "zh")


def test_clipboard():
    print("clipboard snapshot/restore:")
    sentinel = "SENTINEL_剪贴板哨兵_12345"
    clip.set_text(sentinel)
    check("set/get text", clip.get_text() == sentinel)

    snap = clip.snapshot()
    check("snapshot 捕获文本格式",
          snap.get(clip.CF_UNICODETEXT, b"").decode("utf-16-le", "ignore")
          .split("\x00")[0] == sentinel)

    clip.set_text("OVERWRITTEN_TEMP")
    check("临时覆盖生效", clip.get_text() == "OVERWRITTEN_TEMP")

    clip.restore(snap)
    check("restore 还原旧内容", clip.get_text() == sentinel)

    # 空快照不动剪贴板
    clip.restore({})
    check("空快照无副作用", clip.get_text() == sentinel)


def test_speaker():
    print("speaker state machine:")
    tmp = Settings(path=os.path.join(tempfile.mkdtemp(), "s.json"))
    events = []
    cv = threading.Condition()

    def on_state(state, text):
        with cv:
            events.append(state)
            cv.notify_all()

    sp = Speaker(tmp, on_state=on_state)

    def wait_for(target, timeout=8.0):
        deadline = time.monotonic() + timeout
        with cv:
            while target not in events:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    return False
                cv.wait(remain)
            return True

    sp.speak("这是划词朗读功能的第一段语音合成测试。Reading test.")
    ok1 = wait_for(STATE_SPEAKING)
    ok2 = wait_for(STATE_IDLE)
    check("speaking -> idle 流转", ok1 and ok2, f"events={events}")

    # 打断测试：长文本 + stop -> stopped
    events.clear()
    sp.speak("很长的一段话。" * 40)
    ok3 = wait_for(STATE_SPEAKING)
    time.sleep(0.2)
    sp.stop()
    ok4 = wait_for(STATE_STOPPED)
    check("stop 可打断朗读", ok3 and ok4, f"events={events}")

    # 打断后可继续朗读
    events.clear()
    sp.speak("打断后再次朗读。")
    ok5 = wait_for(STATE_SPEAKING) and wait_for(STATE_IDLE)
    check("打断后可恢复朗读", ok5, f"events={events}")

    sp.stop()


def test_voice_selection():
    print("voice selection:")
    from speaker import list_system_voices

    voices = list_system_voices()
    check("枚举到系统语音", len(voices) >= 2, f"voices={voices}")
    descs = [d for d, _ in voices]
    check("包含中文语音 Huihui",
          any("Huihui" in d for d in descs), f"descs={descs}")
    check("包含英文语音 Zira",
          any("Zira" in d for d in descs), f"descs={descs}")

    # 固定音色朗读：状态机正常流转 + 持久化
    tmp = Settings(path=os.path.join(tempfile.mkdtemp(), "v.json"))
    events = []
    cv = threading.Condition()

    def on_state(state, text):
        with cv:
            events.append(state)
            cv.notify_all()

    sp = Speaker(tmp, on_state=on_state)
    tmp["voice"] = voices[0][0]   # 固定为第一个语音

    def wait_for(target, timeout=8.0):
        deadline = time.monotonic() + timeout
        with cv:
            while target not in events:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    return False
                cv.wait(remain)
            return True

    sp.speak("固定音色朗读测试。Voice override test.")
    ok = wait_for(STATE_SPEAKING) and wait_for(STATE_IDLE)
    check("固定音色朗读正常", ok, f"events={events}")

    # 切回自动模式
    events.clear()
    tmp["voice"] = ""
    sp.speak("切回自动模式测试。")
    ok2 = wait_for(STATE_SPEAKING) and wait_for(STATE_IDLE)
    check("切回自动正常", ok2, f"events={events}")

    # 无效音色名容错（回退自动，不崩溃）
    events.clear()
    tmp["voice"] = "不存在的语音NoSuchVoice"
    sp.speak("无效音色容错测试。")
    ok3 = wait_for(STATE_SPEAKING) and wait_for(STATE_IDLE)
    check("无效音色名容错", ok3, f"events={events}")

    # settings 持久化
    tmp["voice"] = voices[0][0]
    tmp2 = Settings(path=tmp.path)
    check("voice 持久化", tmp2["voice"] == voices[0][0])
    check("voice 默认空(自动)", Settings(
        path=os.path.join(tempfile.mkdtemp(), "v2.json"))["voice"] == "")

    sp.stop()


if __name__ == "__main__":
    test_detect_language()
    test_clipboard()
    test_speaker()
    test_voice_selection()
    print(f"\n结果: {PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)
