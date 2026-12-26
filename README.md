# 梦幻模拟战助手

基于 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 的 Windows 桌面助手。支持《梦幻模拟战》Windows 客户端和雷电模拟器 14，可勾选日常任务、调整顺序、保存预设，并逐项查看执行结果。

**[下载 Windows x64 绿色版 ZIP](https://github.com/MasterSuo4J/maa-lanssiger/releases/latest/download/maa-lanssiger-windows-x64.zip)**　[版本说明](https://github.com/MasterSuo4J/maa-lanssiger/releases/latest)　[SHA-256 校验文件](https://github.com/MasterSuo4J/maa-lanssiger/releases/latest/download/SHA256SUMS.txt)

适用于 Windows 10 / 11 x64，内置 Python、MaaFramework、中文 OCR 模型和运行库。**完整解压到可写的本地目录，双击「梦幻模拟战助手.exe」**。请保留同目录的 `app` 文件夹。分享给朋友时请发送原始 ZIP。

### 从旧版迁移

绿色版直接使用解压目录中的 `app`，不会自动读取旧安装版的数据。迁移前请关闭助手，备份正在使用的数据目录。

- 旧安装版的数据目录为 `%LOCALAPPDATA%\LangrisserAssistant\app`。旧绿色版的数据目录为原解压目录下的 `app`。
- 如需沿用配置和账本，在新版本首次运行前，将原数据目录中已有的 `config.json`、`configs` 和 `runs` 完整复制到新解压的 `app` 下。仅迁移这三项，不要覆盖新版程序和运行库。
- 同一账号请继续使用同一份账本，避免在不同副本间轮流执行或合并多份账本。

### 下载或启动时收到 Windows 提示

[v2026.12.16 绿色版](https://github.com/MasterSuo4J/maa-lanssiger/releases/tag/v2026.12.16) 的启动程序**没有代码签名**。下载时的「不常下载」和启动时的「Windows 已保护你的电脑」可能来自 [Microsoft Defender SmartScreen](https://learn.microsoft.com/windows/apps/package-and-deploy/smartscreen-reputation) 的信誉检查。

请核对下载来源与版本。下载后可在文件所在目录打开 PowerShell，运行下列命令，将结果与同一版本的 `SHA256SUMS.txt` 比对。

```powershell
Get-FileHash .\maa-lanssiger-windows-x64.zip -Algorithm SHA256
```

摘要一致只能确认文件与发布副本一致，无法验证发布者身份或保证文件安全。若摘要不符、Windows 报出具体威胁名称或文件被隔离，请停止运行，保留提示原文和版本号。无需关闭系统防护。需要审阅代码的用户可以[从源码运行](#从源码运行)。

## 快速开始

1. 首次使用时先登录游戏，选好账号和区服，确认能正常进入游戏。Windows 客户端请停在浮空城或世界地图并关闭弹窗。
2. 在主窗口选择客户端。打开「更多 → 连接设置」核对目标，模拟器已启动且游戏在横屏时可用「连接检查（无输入）」。
3. 点击任务左侧的方框勾选，拖动任务或选中后点「上移」「下移」排序。双击任务名打开详细配置，修改会自动保存。兄贵和律定可以添加关卡、调整关卡顺序并逐关设置次数上限。
4. 点击「开始执行」，需要中止时点击「停止」。运行期间请勿手动操作同一游戏窗口。执行中修改配置只影响下一次运行。

「更多 → 计划与预设」可以查看执行顺序和资源估算、保存或载入预设、离线检查计划。点击其中的「设备预览（不消费）」会切换游戏页面。

点击「日志」可打开或收起独立窗口，在「逐关结果」中双击一行查看详情。「记录界面日志」默认开启，关闭后停止追加界面日志，重启后保留开关选择。运行结果、失败提示和本机账本仍会保留。

| 客户端 | 连接设置 |
| --- | --- |
| Windows 游戏客户端 | 只保留一个标题为「梦幻模拟战」的游戏窗口。若游戏以管理员身份运行，按提示打开同权限助手，在新窗口重新点击操作。 |
| 安卓模拟器（雷电 14） | 基础分辨率设为 720 × 1280，DPI 设为 320，游戏横屏为 1280 × 720。点击「刷新设备」，未找到设备时手动选择雷电目录中的 `adb.exe`。 |

### 雷电自动启动（本仓源码）

选择雷电后点「开始执行」。助手会按保存的模拟器地址查找雷电 14，默认实例为 `emulator-5554`。可从关闭状态启动，或接手已在运行的实例。助手使用游戏当前登录状态和区服，识别公告、签到自动发奖、签到页与活动广告，或从能辨认的游戏子页退出。确认主页、世界地图或秘境日常列表稳定后才交给任务队列。

连接检查和设备预览不会自动启动、登录或关机。只有助手本次启动的雷电实例才会执行以下冷启动恢复。

1. 安卓开机后，助手多等约 12 秒再打开游戏。登录前，若厂商画面或游戏加载页连续 45 秒完全静止，助手会复核画面和前台进程，尝试重启一次游戏。进度仍在变化时会继续等待。
2. 若重启游戏后又停在与第一次完全相同的加载画面，连续 45 秒无变化，助手会再次核对画面、前台和实例归属，最多重启一次雷电。重连后重新核对设备和显示设置。此时日常任务还未开始。

若安卓提示游戏无响应，随后游戏进程退出并回到桌面，助手也可尝试重新打开游戏。登录前的游戏重启机会与第 1 步共用。已打开的模拟器不会被重启。

队列跑到末尾且没有未决消费时，助手只关闭本次启动且进程身份一致的雷电实例。原本开着的实例会保留。用户停止、登录失效、未知弹窗或中途无法恢复时，保留现场和记录供核对。助手不会切换账号、接受协议、处理验证码或替你选择奖励。

## 支持的 15 项任务

| 分组 | 内容 |
| --- | --- |
| 秘境扫荡 | 兄贵健身房、安杰丽卡特训屋、女神的试炼、逃跑的宝藏、羁绊之地、永恒的神殿、律定之途 |
| 委托和领取 | 超时空试炼、极星的国度 |
| 挑战和事件 | 命运之扉扫荡、竞技场快速战斗、世界地图事件扫荡 |
| 好友和任务 | 友情值赠送领取、友情券召唤、任务奖励一键领取 |

**执行会消耗游戏内资源。** 秘境扫荡受所选上限、实际剩余奖励和关卡限制约束，宝藏按剩余挑战钥匙判断。支持补体力的任务会按需逐个使用已有汉堡，同一份本机账本按北京时间每天最多 20 个，结果未知也占额度。助手不购买资源，不追加奖励次数。

## 从源码运行

使用带 Tcl/Tk 的 64 位 Python 3.11，在项目根目录打开 PowerShell。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe setup_ocr.py
.\.venv\Scripts\python.exe -m ui
```

`setup_ocr.py` 按[资源清单](resource/model/ocr/manifest.json)下载约 15 MB 的中文模型和字典，校验 SHA-256 后写入本地。也可将同一版本绿色版的 `app/resource/model/ocr` 复制到源码的 `resource/model/ocr` 目录，再运行脚本校验。需要构建 ZIP 时参阅[打包说明](tools/README.md)。

可用以下命令离线检查示例预设，无需连接游戏。

```powershell
.\.venv\Scripts\python.exe -m ui --check configs/ui/example-default-three-v3.json
```

## 本地数据

- 设备配置保存在 `config.json`，上次的任务选择保存在 `configs/last-ui.json`。源码首次运行使用 [默认配置](config.example.json)。
- `runs/` 保存本机执行记录、截图和消费账本。请勿公开上传，也请保留正在使用的账本。源码与绿色版默认使用各自目录，避免在同一天切换目录重复执行。
- 仓库中的 `verification/` 和 `capture-provenance.json` 是任务校验需要的匿名摘要和素材指纹。原始截图和账号记录留在本机。

本项目为非官方工具。游戏更新可能影响识别，建议先预览。MaaFramework 的许可文本见 [LGPL v3](licenses/MaaFramework-LGPL-3.0.md) 和 [GPL v3](licenses/GPL-3.0.txt)。OCR 资源来自 [MaaCommonAssets](https://github.com/MaaXYZ/MaaCommonAssets)，附[许可文本](resource/model/ocr/LICENSE)。
