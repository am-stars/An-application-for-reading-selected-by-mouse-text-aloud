# 划词朗读（SelectToSpeak）

用鼠标选中文本，立即自动朗读的 Windows 桌面小工具。
看文档、读代码、查资料时，选中即读，解放眼睛。

## 安装（推荐）

从 [GitHub Releases](https://github.com/am-stars/An-application-for-reading-selected-by-mouse-text-aloud/releases)
下载 `SelectToSpeak-Setup-1.0.0.exe`，双击安装即可：

- 安装到用户目录（`%LocalAppData%\SelectToSpeak`），**无需管理员权限**
- 可选创建桌面快捷方式、开机自启
- 自带卸载程序：设置 → 应用，或开始菜单「卸载 划词朗读」
- 重复运行安装包会覆盖升级，用户配置（`%APPDATA%\SelectToSpeak`）不受影响

## 快速开始（源码方式）

双击 `启动划词朗读.bat`，或命令行启动：

```bash
.venv\Scripts\python.exe app.py        # 带控制台（调试）
.venv\Scripts\pythonw.exe app.py       # 后台运行
```

源码运行需先安装依赖：

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## 使用方法

| 操作 | 效果 |
| --- | --- |
| 鼠标拖拽选中一段文字，松开 | 立即朗读选中内容 |
| 双击一个词 / 三击选整段 | 朗读选中的词或段落 |
| `Ctrl+F12` | **总开关**：关闭 / 启动全部划词监听（关闭时托盘图标变灰） |
| `F9`（或 `Ctrl+F9`） | 手动朗读当前选中（自动朗读关闭时也可用） |
| `Esc`（或 `Ctrl+F10` 同 Esc 路径） | 停止当前朗读 |
| `Ctrl+F11` | 开/关“拖拽选中自动朗读” |
| 关闭主窗口 | 隐藏到系统托盘，继续后台运行 |
| 托盘右键菜单 | 显示主窗 / 停止监听 / 停止朗读 / 开关项 / 退出 |

主窗口头部右侧有 **启动 / 关闭** 大按钮，与 `Ctrl+F12` 等效；
关闭监听时立即静音、忽略所有划词和热键（仅 `Ctrl+F12` 可重新启动）。
主窗口中还可实时调整：**语速**（-10 ~ 10）、**音量**（0~100%）、
**音色**（下拉选择：默认“自动”按中英文智能切换语音，也可固定为系统任意
已装语音——在 Windows 设置 → 时间和语言 → 语音 里加装的语音会一并列出）、
自动朗读 / 双击朗读开关，所有设置（含总开关状态）自动持久化，下次启动保持。

## 工作原理

```
鼠标拖拽/双击 ──► 全局监听(pynput)
                     │
                     ▼
          ① 快照剪贴板（全格式字节级）
          ② 模拟 Ctrl+C（目标应用复制选中内容）
          ③ 轮询剪贴板序列号，读取新文本
          ④ 恢复原剪贴板（文本/图片/文件列表均不受影响）
                     │
                     ▼
        TTS 朗读(SAPI SpVoice, 独立COM线程)
        中文→Huihui / 英文→Zira 自动切换
        新朗读自动打断旧朗读
```

关键设计：

- **剪贴板零破坏**：复制前做全格式快照（含图片 `CF_DIB`、文件列表
  `CF_HDROP`、HTML 等），读取后原样恢复，用户复制的任何内容不受影响。
- **双通道去抖**：选区调整时只保留最后一次请求；相同文本 1.5 秒内
  重复选中不重读。
- **托盘常驻**：关窗即隐藏，托盘图标朗读时变绿，气泡提示开关状态。

## 文件结构

| 文件 | 说明 |
| --- | --- |
| `app.py` | 主程序：UI（tkinter 深色卡片）+ 托盘 + 模块组装 |
| `grabber.py` | 鼠标/键盘监听、划词抓取、剪贴板保护流程 |
| `speaker.py` | TTS 朗读器（SAPI、中英文切换、可打断） |
| `clip.py` | 剪贴板全格式快照/恢复（ctypes 直调 Win32） |
| `settings.py` | 配置持久化（`%APPDATA%\SelectToSpeak\settings.json`） |
| `test_units.py` | 单元测试：语言检测 / 剪贴板 / TTS 状态机（13 项） |
| `test_e2e.py` | 端到端测试：真实窗口模拟拖拽/双击（9 项） |

日志位于 `%APPDATA%\SelectToSpeak\app.log`。

## 已知限制

- 依赖“模拟 Ctrl+C”获取选区，个别程序对 Ctrl+C 有特殊定义
  （如部分终端把 Ctrl+C 当中断，Windows Terminal 有选中时默认是复制、无影响）。
  在这些程序里可用 `Ctrl+F11` 临时关闭自动朗读，或只用 `F9` 手动模式。
- 桌面上框选图标会触发一次“复制文件”，程序检测到非文本会静默跳过。
- 语音来自 Windows 系统 SAPI（默认已含 Huihui/Zira）；
  想要更多音色可在 系统设置 → 时间和语言 → 语音 中添加。

## 测试

```bash
.venv\Scripts\python.exe test_units.py   # 13 项单元测试
.venv\Scripts\python.exe test_e2e.py     # 9 项端到端测试（会弹测试窗口）
```
