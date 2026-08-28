"""应用配置：加载与持久化到 %APPDATA%/SelectToSpeak/settings.json"""

import json
import os

APP_NAME = "SelectToSpeak"

DEFAULTS = {
    "enabled": True,         # 总开关：关闭时忽略所有划词与热键（Ctrl+F12 除外）
    "auto_read": True,       # 鼠标拖拽选中后自动朗读
    "dblclick_read": True,   # 双击选词后自动朗读
    "voice": "",             # 固定音色（SAPI 语音描述全名）；空 = 中英文自动切换
    "rate": 2,               # 语速 -10 ~ 10
    "volume": 100,           # 音量 0 ~ 100
    "max_chars": 2000,       # 单次朗读的最大字符数
}


class Settings:
    """简单的 JSON 配置封装，写入即持久化。"""

    def __init__(self, path=None):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        self.path = path or os.path.join(base, APP_NAME, "settings.json")
        self.data = dict(DEFAULTS)
        self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                user = json.load(f)
            if isinstance(user, dict):
                self.data.update({k: v for k, v in user.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def __getitem__(self, key):
        return self.data[key]

    def get(self, key, default=None):
        return self.data.get(key, default)

    def __setitem__(self, key, value):
        if key in DEFAULTS:
            self.data[key] = value
            self.save()
