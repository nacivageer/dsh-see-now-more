#!/usr/bin/env python3
# ⚠️ 本文件起自 dsh-watch-together 的同步，但本仓已分叉：改动直接改这里并提交（CONTRIBUTING「别跑生成链」）。别跑 npm run sync:window —— 它会把你改的盖回去。
"""陪看悬浮窗：不铺全屏背景图，实时抓窗口背后的桌面并模糊成液态玻璃。

三层，各自不知道对方的实现：

    glass_geometry.py   一套尺寸的全部贴图（不可变，尺寸/形状变了换一个新对象）
    glass_cpu.py        CPU 合成：抓屏 → 模糊 → 边缘折射 → 内框透镜 → 染色 → 色散
    glass_gpu.py        同一件事搬到 GPU（moderngl / OpenGL 3.3+）
    window.py           这个文件：Tk 窗口、聊天流、文字层、拖动/缩放/折叠/改名

`glass_capture.py` 是两条渲染路径共用的抓屏与运动判定 —— 历史上同一条判断
在 CPU / GPU 各写一份，于是同一个 bug 也要修两遍（#39、#48）。

关键点：
- Windows 10 2004+ 的 SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)：让本窗口
  从屏幕捕获里消失，于是抓自己所在区域时抓到的是「背后的桌面」，不会递归。
  代价是远程桌面/录屏/截图里整窗也看不见；用 `glass: solid` 切纯色底板，
  不抓屏、不设 WDA，任何捕获方式都能看到。
- 抓到的背景按需重合成（静止时跳帧），所以是实时模糊，不是静态截图。
- 这不是 DWM Acrylic；Acrylic 需要系统「透明效果」开启，这里是软件实时模糊。

渲染后端：默认 CPU。`DSH_GLASS_NATIVE=1` 或 `DSH_GLASS_GPU=1` 走 GPU。
"""
import ctypes
import json
import os
from datetime import datetime, timedelta, timezone
import queue
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path


def _apply_launch_env(argv=None) -> None:
    """任务计划直接起 pythonw 时，`DSH_*` 由 `--env-file` 带进来。

    为什么不再写 `.cmd`（2026-12-04 实测）：`%TEMP%` 里的批处理 + 计划任务 + 最高权限，
    是安全软件眼里的典型特征 —— 360 报「有风险程序正准备运行」并默认阻止，窗直接起不来。
    现在任务动作就是 `pythonw window.py --env-file …`，环境走一份 JSON。

    必须在 `_init_log()` 与模块级 `cache_dir()` **之前**跑 —— 它们都读 `os.environ`。
    没带这个参数就什么都不做（手动直接跑 window.py 时就是这条路）。
    """
    import json as _json
    import sys as _sys
    args = list(_sys.argv[1:] if argv is None else argv)
    path = None
    for i, a in enumerate(args):
        if a == "--env-file" and i + 1 < len(args):
            path = args[i + 1]
        elif a.startswith("--env-file="):
            path = a.split("=", 1)[1]
    if not path:
        return
    try:
        data = _json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(k, str) and k.startswith("DSH_") and isinstance(v, str):
                os.environ[k] = v


_apply_launch_env()

# 必须在 import tkinter / 创建任何窗口之前声明 per-monitor v2 DPI 感知。
_u = ctypes.windll.user32
try:
    _u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    _u.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
    _u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass
try:
    # 这几条后面要反复用来核两扇窗的真实位置（垫板跟随自愈 / 开卡前校准）。
    _u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _u.GetWindowRect.restype = wintypes.BOOL
    _u.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _u.GetAsyncKeyState.restype = ctypes.c_short
except Exception:
    pass

try:
    ctypes.windll.winmm.timeBeginPeriod(1)
except Exception:
    pass

# ---------------------------------------------------------------- 依赖预检
#
# 必须在 import mss / numpy / PIL / glass_* **之前**：pythonw 没有控制台，
# 导入失败时 Python 直接退出，用户只看到"窗口没出来"，连一行提示都没有（#76）。
# 这里用 ctypes 弹 MessageBox（不依赖 tkinter —— 它也可能缺），并把原因落盘。

def _missing_deps() -> list:
    missing = []
    for module, package in (("tkinter", "tkinter（Python 安装时勾选 tcl/tk）"),
                            ("mss", "mss"), ("numpy", "numpy"), ("PIL", "pillow")):
        try:
            __import__(module)
        except Exception:
            missing.append(package)
    return missing


def _init_log() -> None:
    """自己开日志文件，别继承父进程的 stdout/stderr。

    实报（2026-11-06）：窗口由一次性 PowerShell 拉起，那个进程退出后继承来的
    stderr 句柄失效 —— 此后**任何 print() 都抛 OSError: [Errno 22]**。
    `_show_bind_bar` 末尾那条调试 print 正好在 SetWindowPos 之后：throw 被自己的
    except 再打一次，二次抛出 → 回调崩掉、窗停在"打开"态。日志必须由本进程持有。
    """
    target = None
    try:
        base = Path(os.environ.get("DSH_VIDEO_CACHE_DIR", "")).parent
        if not str(base) or str(base) == ".":
            base = Path.home() / ".dsh"
        target = base / "see-now-window.log"
        f = open(target, "a", encoding="utf-8", buffering=1)
    except Exception:
        try:
            f = open(os.devnull, "w", encoding="utf-8", buffering=1)
        except Exception:
            return
    import sys as _sys
    _sys.stdout = f
    _sys.stderr = f
    if target is not None:
        try:
            print(f"---- window start {time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()}",
                  flush=True)
        except Exception:
            pass


def _die_missing(missing: list) -> None:
    log_path = Path.home() / ".dsh" / "watch-window-error.log"
    text = ("悬浮窗启动失败：缺少 " + "、".join(missing) + "\n\n"
            + "装一次就好：\n    pip install pillow numpy mss\n\n"
            + f"详情：{log_path}")
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(text + "\n", encoding="utf-8")
    except Exception:
        pass
    try:
        ctypes.windll.user32.MessageBoxW(None, text, "dsh-watch-together", 0x10)
    except Exception:
        print(text, flush=True)
    raise SystemExit(2)


if __name__ == "__main__":
    _missing = _missing_deps()
    if _missing:
        _die_missing(_missing)
    _init_log()

import io
import re
import tkinter as tk

import mss
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageTk

from glass_capture import CaptureSource, MotionTracker, paste_mic
from glass_cpu import CpuRenderer
from glass_geometry import (
    BAR_FRAC, BAR_THICK, BAR_Y, DEFAULT_H, DEFAULT_W, HISTORY_ROW_H, INPUT_EXPAND_H, KEY,
    MESSAGE_SLOTS, MIC_SIZE, MIN_H, MIN_W, SLAB_RADIUS, Geometry, collapsed_height,
    shapes_for,
)
from window_widgets import ChatFeed, Fonts, TextLayer
from quote_text import format_quote_text, quote_preview, split_quote_blocks
# 输入区草稿模型（2026-12-17 换）：文字 + 内联引用 chip（PUA 占位符 + quotes 表）。
# 纯 Python，不碰 Tk —— 渲染 / 光标 / 折行 / 发送拼装都按「文字 run + 原子 chip」走。
from input_model import (
    compose_draft, has_content, index_at_x, insert_quote, layout_input,
    line_for_index, prune, tokenize, unit_widths, view_indices, x_at,
)
# 纯算术 / 纯数据 / 纯 I/O 三件（2026-11-27 抽出）：落位与滚轮、行→条目→会话、
# chat.jsonl 的增量读。都不碰 Tk，能离开窗口验（check-window-math.py / check-chat-index.py /
# check-history-scroll.py）。
from window_math import clamp_into, place_dialog, wheel_scroll
# 投递回执的纯读取/判定/原因文案（2026-12-24 抽出）：三态 + 旧 {at, ok} 行兼容。
# 不碰 Tk，能离开整窗验（scripts/check-delivery-receipts.py）。
from delivery_receipts import (
    TIP_EDGE as _DELIVERY_TIP_EDGE,
    TIP_FALLBACK_EDGE as _DELIVERY_TIP_FALLBACK_EDGE,
    TIP_FALLBACK_FILL as _DELIVERY_TIP_FALLBACK_FILL,
    TIP_FILL as _DELIVERY_TIP_FILL,
    TIP_GLYPH as _DELIVERY_TIP_GLYPH,
    choose_tip_position as _delivery_choose_tip,
    parse_lines as _parse_delivered_lines,
    reason_text as _delivery_reason_text,
    send_view as _delivery_send_view,
    wrap_lines as _delivery_wrap_lines,
)
from chat_index import aggregate_sessions
from chat_log import ChatLog
try:  # 单文件拷走 window.py 时也别让整个窗起不来：读不到就退回旧的预填判据
    from session_hint import current_session as _read_dsh_current_session
    from session_hint import prefill as _bind_prefill
except Exception:
    def _read_dsh_current_session(*_a, **_k):
        return ""

    def _bind_prefill(focused, fallback=""):
        return str(focused or fallback or "")

try:  # 悬浮窗接口：插件写 window-events.jsonl，窗口回 window-outbox.jsonl
    from window_protocol import WindowProtocol
except Exception:
    WindowProtocol = None

INTERVAL_MS = 4
MAX_FPS = 120
# 静止画面下「有没有变」只能靠抓屏看，单次 grab ~7ms；空转按 60fps 就是 40% 单核。
# 降到 30fps 探针，有变化时 idle 立刻归零、下一拍恢复全速。
PROBE_FPS = 30

# 收起态标题栏：桌面背景 + 50% 黑（2026-11-06 用户要求）。
# 真透明做不到（整窗 -alpha 会把文字也一起变淡），所以照纯色模式的思路
# 「抓一次背后的桌面、预混成不透明色」；文字/按钮照旧画在帧上面，保持 100%。
# 抓屏期间临时开 WDA 排除自己：不排除就会把上一帧的半透明条再叠黑一层。
COLLAPSED_ALPHA = 0.5
# 秒；≈10fps。抓屏本身要 6~20ms（DWM 合成），再高频烧 CPU、截图也更容易拍到「条消失」。
# 调试：`DSH_SEE_REFRESH=99` 基本停掉定期重抓 —— 否则每 0.1 秒有 1/4 时间窗被 WDA 排除，
# 截图要重试好几次才拍得到（2026-11-07 实测：0x11 占比 10/40）。
COLLAPSED_REFRESH = float(os.environ.get("DSH_SEE_REFRESH") or 0.1)
COLL_PAD = 160                  # 抓背景时四周多抓一圈：拖动时从缓存里裁，位置不滞后

# 次级按钮的边框色（2026-11-06 用户要求）：关联变更/历史（未展开）、收回、返回用灰边；
# 展开或高亮态（关联变更栏打开、回顾窗开着、悬停）仍用白边，保住"当前可点/正在用"的醒目度。
BTN_EDGE = "#8a8a8a"
BTN_EDGE_ON = "#ffffff"
# 主窗文字选区（2026-11-10 用户要求「鼠标拖选 + Ctrl+C」）：气泡底板是深蓝/深棕，
# 选一块亮一点的蓝，白字压在上面仍然清楚。
SEL_FILL = "#2f5f9e"

# 调试开关（2026-11-06 用户要求）：`DSH_SEE_WDA=0` 时收起态**不常开** WDA 排除自己 ——
# 条就能被截图/录屏拍到。代价是抓垫图退回 mss（dxcam 的常驻帧会带自己，出现"叠加"），
# 抓的那几毫秒仍然临时开 WDA，所以垫图本身干净，只有极小概率截图正好撞上抓屏瞬间。
# 调完不带这个环境变量重启，就恢复「收起态常开 WDA」（第 62 条）。
DEBUG_NO_WDA = os.environ.get("DSH_SEE_WDA") == "0"
# 玻璃垫图那几行日志（2026-12-09）：折叠条「看不到背后桌面」时用它看是哪一步没成。
GLASS_DEBUG = os.environ.get("DSH_SEE_GLASS_DEBUG") == "1"
if GLASS_DEBUG:
    print("[glass] debug on", flush=True)

# ---- 价格时段（口径与 plugins/dsh-price-period 一致，2026-11-06）----
# 北京时间周一至周五 09:00–12:00、14:00–18:00 为高峰，其余（含周末与法定节假日）半价。
# 中国没有夏令时，直接按 UTC+8 算，不依赖 tzdata。
_PEAK_WINDOWS = ((9 * 60, 12 * 60), (14 * 60, 18 * 60))
_PRICE_HOLIDAYS = {
    # 元旦
    "2026-01-01", "2026-01-02", "2026-01-03",
    # 春节
    "2026-02-15", "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19",
    "2026-02-20", "2026-02-21", "2026-02-22", "2026-02-23",
    # 清明
    "2026-04-04", "2026-04-05", "2026-04-06",
    # 劳动节
    "2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04", "2026-05-05",
    # 端午
    "2026-06-19", "2026-06-20", "2026-06-21",
    # 中秋
    "2026-09-25", "2026-09-26", "2026-09-27",
    # 国庆
    "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04",
    "2026-10-05", "2026-10-06", "2026-10-07",
}
_BJ_TZ = timezone(timedelta(hours=8))


def _price_next_switch(now_dt):
    """从 now_dt 起下一次状态切换（北京时间），返回 (datetime, 切换后是否高峰)。"""
    for offset in range(0, 10):
        day = now_dt.date() + timedelta(days=offset)
        key = day.strftime("%Y-%m-%d")
        if day.weekday() >= 5 or key in _PRICE_HOLIDAYS:
            continue
        for open_m, close_m in _PEAK_WINDOWS:
            for minutes, peak in ((open_m, True), (close_m, False)):
                t = datetime(day.year, day.month, day.day,
                             minutes // 60, minutes % 60, tzinfo=_BJ_TZ)
                if t > now_dt:
                    return t, peak
    return None, False


def price_period(now=None):
    """返回 (是否高峰, 距切换秒数 | None, 切换后是否高峰, 是否节假日)。"""
    now = now or datetime.now(_BJ_TZ)
    key = now.strftime("%Y-%m-%d")
    holiday = key in _PRICE_HOLIDAYS
    workday = now.weekday() < 5 and not holiday
    minutes = now.hour * 60 + now.minute
    peak = bool(workday and any(a <= minutes < b for a, b in _PEAK_WINDOWS))
    nxt, next_peak = _price_next_switch(now)
    remain = (nxt - now).total_seconds() if nxt else None
    return peak, remain, next_peak, holiday


def _set_clipboard_image(img) -> bool:
    """把 PIL 图放进 Windows 剪贴板（CF_DIB）。返回是否成功。

    走 BMP 再砍掉 14 字节文件头 —— 剩下的就是 DIB；不依赖 pywin32。
    """
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "BMP")
    data = buf.getvalue()[14:]
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    k.GlobalAlloc.restype = ctypes.c_void_p
    k.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = [ctypes.c_void_p]
    k.GlobalUnlock.argtypes = [ctypes.c_void_p]
    u.SetClipboardData.restype = ctypes.c_void_p
    u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    if not u.OpenClipboard(None):
        return False
    try:
        u.EmptyClipboard()
        handle = k.GlobalAlloc(0x0042, len(data))      # GMEM_MOVEABLE | GMEM_ZEROINIT
        if not handle:
            return False
        ptr = k.GlobalLock(handle)
        if not ptr:
            return False
        ctypes.memmove(ptr, data, len(data))
        k.GlobalUnlock(handle)
        if not u.SetClipboardData(8, ctypes.c_void_p(handle)):   # CF_DIB
            return False
        return True
    finally:
        u.CloseClipboard()


def msg_key(sid, at) -> str:
    """气泡的稳定键 `<sid>|<at>`。主窗 / 回顾 / 收藏三处共用同一份口径。"""
    return f"{sid or ''}|{'' if at is None else at}"


def _cfhtml(fragment: str) -> bytes:
    """按 CF_HTML（"HTML Format"）规范拼剪贴板载荷：头部偏移是**字节**偏移。"""
    head = ("Version:0.9\r\n"
            "StartHTML:{:010d}\r\n"
            "EndHTML:{:010d}\r\n"
            "StartFragment:{:010d}\r\n"
            "EndFragment:{:010d}\r\n")
    pre = "<html><body>\r\n<!--StartFragment-->"
    post = "<!--EndFragment-->\r\n</body></html>"
    n_head = len(head.format(0, 0, 0, 0).encode("utf-8"))
    start_frag = n_head + len(pre.encode("utf-8"))
    end_frag = start_frag + len(fragment.encode("utf-8"))
    end_html = end_frag + len(post.encode("utf-8"))
    body = (head.format(n_head, end_html, start_frag, end_frag) + pre
            + fragment + post)
    return body.encode("utf-8")


def _clip_put(fmt: int, data: bytes) -> bool:
    """把一段字节塞进剪贴板（GlobalAlloc + SetClipboardData）。"""
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    k.GlobalAlloc.restype = ctypes.c_void_p
    k.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = [ctypes.c_void_p]
    k.GlobalUnlock.argtypes = [ctypes.c_void_p]
    u.SetClipboardData.restype = ctypes.c_void_p
    u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    handle = k.GlobalAlloc(0x0042, len(data))
    if not handle:
        return False
    ptr = k.GlobalLock(handle)
    if not ptr:
        return False
    ctypes.memmove(ptr, data, len(data))
    k.GlobalUnlock(handle)
    return bool(u.SetClipboardData(fmt, ctypes.c_void_p(handle)))


def _set_clipboard_rich(text: str, html: str, trail: bool = True) -> bool:
    """剪贴板双写：CF_UNICODETEXT + "HTML Format"（图以 file:// 内嵌）。

    粘进 Word / 微信时带图；粘进记事本退回纯文本。任一格式失败不算失败 ——
    只要纯文本进去了就算成功。

    `trail`：纯文本末尾补不补 CRLF。老的「复制内容」一直补（沿用），气泡选区
    复制传 False —— 多出来的换行粘进输入栏就是一次多余的回车。
    """
    u = ctypes.windll.user32
    try:
        html_fmt = int(u.RegisterClipboardFormatW("HTML Format"))
    except Exception:
        html_fmt = 0
    ok_text = False
    if not u.OpenClipboard(None):
        return False
    try:
        u.EmptyClipboard()
        payload = (text + ("\r\n" if trail else "")).encode("utf-16-le") + b"\x00\x00"
        ok_text = _clip_put(13, payload)                 # CF_UNICODETEXT
        if html_fmt:
            _clip_put(html_fmt, _cfhtml(html))           # "HTML Format"
        return bool(ok_text)
    finally:
        u.CloseClipboard()

# 收起态「新消息」气泡（2026-11-06 用户要求）：主窗下方一条提示 —— 头像 +「新消息」+
# 深蓝 50% 的气泡（文字白 100%、图片 100%）。只在收起时出现，新消息顶掉旧的，
# 点标题栏展开就消失。
NOTIF_TOP = 86                  # 头像上沿（收起窗 78 高，再往下 8px）
NOTIF_GAP = 8                   # 头像行与气泡之间的距离
NOTIF_PAD_X = 16                # 气泡内左右留白
NOTIF_PAD_Y = 12                # 气泡内上下留白
NOTIF_MARGIN = 20               # 气泡离窗口左右边的距离
NOTIF_RADIUS = 22
NOTIF_BLUE = (26, 46, 84)       # 和主窗 DSH 气泡同色 #1a2e54
NOTIF_ALPHA = 0.5
NOTIF_IMG_H = 360               # 气泡里图片的最大高度
NOTIF_MIN_LINES = 3             # 视口至少留几行（展开态很矮时的保底）
NOTIF_SCROLL_STEP = 3           # 滚轮一格滚几行

# 仅用于文档截图/CI 视觉检查：暂停抓屏并把 WDA 关掉，窗口才会出现在截图里
PREVIEW = os.environ.get("DSH_GLASS_PREVIEW") == "1"
# 文档截图：正常抓屏 2.5 秒后暂停并取消 WDA，保留最后一帧玻璃
SNAPSHOT = os.environ.get("DSH_GLASS_SNAPSHOT") == "1"
# GPU：native 表示全分辨率采样（边缘透镜没有 1/4 放大的像素感）
NATIVE = os.environ.get("DSH_GLASS_NATIVE") == "1"
USE_GPU = NATIVE or os.environ.get("DSH_GLASS_GPU") == "1"
# 气泡底板（和 glass_geometry.BUBBLE_PLATE 同一个开关）：关掉 = 回到逐字翻色，
# 只用来拍新旧对比图，正常别动。
PLATE = os.environ.get("DSH_GLASS_PLATE", "1") != "0"
# 几何 trace：开/关「关联变更」输入行时，把「窗口尺寸 / canvas 尺寸 / 底图尺寸」
# 每拍都记一行。黑条的判据 = 某一拍 root 比 canvas 高（多出来的那条透出桌面）。
TRACE = os.environ.get("DSH_SEE_TRACE") == "1"
# 调试用协议动作（bindbar / resize）的开关：不开时这些事件一律忽略，
# 免得上次调试留在 window-events.jsonl 里的命令在下次重启时生效。
DEBUG_CTL = os.environ.get("DSH_SEE_DEBUG") == "1"

HERE = Path(__file__).resolve().parent
# 工作区根：DSH 写进 chat.jsonl 的**相对路径**（`.tmp2/x.png`）是相对工作区的，
# 而窗口进程的 cwd 不一定是工作区（插件拉起 / 手动 Start-Process 都可能不同）。
# 图片解析要以这里为锚点，不能只看 os.path.exists 的隐式 cwd（2026-11-05 实报：全变 [图片]）。
try:
    ROOT = HERE.parents[3]
except IndexError:
    ROOT = HERE



def notify_bubble_enabled(cfg) -> bool:
    """折叠态「新消息」气泡的开关（`~/.dsh/see-now.json` 的 `collapsedBubble`）。

    默认**开**（和加这个开关之前的行为一致）。放在模块层是为了让
    `scripts/check-notif-toggle.py` 不起 Tk 也能直接测这条判据。
    **只认真正的布尔**：写成字符串 `"false"` 是真值，宁可回默认也不能静默反着来
    （和 `src/tuning.js` 里 `enabled` 的类型口径一致）。
    """
    val = (cfg or {}).get("collapsedBubble", True)
    return val if isinstance(val, bool) else True


def keep_on_top_enabled(cfg) -> bool:
    """主窗要不要保持最前（`~/.dsh/see-now.json` 的 `keepOnTop`）。

    默认**开**（和加这个开关之前的行为一致）。放在模块层是为了让
    `scripts/check-topmost-toggle.py` 不起 Tk 也能直接测这条判据。
    和 `notify_bubble_enabled` 同一套类型口径：**只认真正的布尔**，写错了宁可回默认，
    也不能让窗悄悄变成不置顶（那会让人以为「窗丢了」）。
    """
    val = (cfg or {}).get("keepOnTop", True)
    return val if isinstance(val, bool) else True


def price_chip_enabled() -> bool:
    """底栏价格标签是否显示。

    默认显示；`~/.dsh/see-now.json` 写 `"showPriceChip": false` 可关，
    环境变量 `DSH_SEE_PRICE_CHIP=0` 只对这一次启动有效。
    这段价格逻辑是本文件自带的，不依赖 `dsh-price-period`（那个是 DSH 标题栏的可选插件）。
    """
    if os.environ.get("DSH_SEE_PRICE_CHIP") == "0":
        return False
    try:
        p = Path(os.environ.get("DSH_HOME") or os.path.expanduser("~/.dsh")) / "see-now.json"
        cfg = json.loads(p.read_text(encoding="utf-8-sig"))
        return cfg.get("showPriceChip") is not False
    except Exception:
        return True



class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


# ---------------------------------------------------------------- 路径与配置

def cache_dir() -> Path:
    d = os.environ.get("DSH_VIDEO_CACHE_DIR")
    if d:
        return Path(d)
    # 没给环境变量时的兜底：和插件那边的 chatDir() 对齐（`<DSH_HOME or ~/.dsh>/see-now`）。
    # 只在命令行超过 schtasks 上限、插件回退成不带 --env-file 时才走到这里。
    home = Path(os.environ.get("DSH_HOME") or os.path.expanduser("~/.dsh"))
    return home / "see-now"


CHAT_FILE = cache_dir() / "chat.jsonl"
# 收藏 / 隐藏（2026-11-06 用户要求）：旁路清单，**不改写 chat.jsonl**。
# 收藏存快照（自动清理会把老记录从 chat.jsonl 删掉，只存引用会跟着消失）；
# 隐藏只记 key，窗口读取时过滤 —— 扣的是浮窗的显示，不是会话记录本身。
FAV_FILE = cache_dir() / "favorites.jsonl"
HID_FILE = cache_dir() / "hidden.jsonl"
HIDE_CFG = cache_dir() / "hide-confirm.json"
# 删除会话分组的确认弹窗配置（勾过「我已知晓，无需提醒」后不再弹）
DELETE_CFG = cache_dir() / "delete-confirm.json"
# 回顾列表里每组会话的自定义显示标题：{完整 sid: 标题}
TITLES_FILE = cache_dir() / "session-titles.json"
# DSH 侧标题镜像（插件按 `session/title` 事件写，窗口只读）与写回请求/回执。
# **分三个文件**：本地标题是窗口自己改的，插件整体重写镜像时不能互相覆盖。
TITLES_SYNC = cache_dir() / "title-sync.json"
TITLE_REQUEST = cache_dir() / "title-request.json"
TITLE_RESULT = cache_dir() / "title-request-result.json"
# 回合状态（插件按 turn/start、turn/end 写）与投递回执（relay/loop 写）
TURN_STATE_FILE = cache_dir() / "turn-state.json"
DELIVERED_FILE = cache_dir() / "delivered.jsonl"
# 感官状态（插件每拍写；窗口只读）：live / listen / off
FOCUS_FILE = cache_dir() / "focus.json"
CONFIG = Path(os.environ.get("DSH_HOME") or os.path.expanduser("~/.dsh")) / "watch-window.json"
MIC_SCRIPT = HERE / "mic.py"

# **心跳**：插件侧靠它区分「进程还在」和「窗口真的在画」。只看 pid 不够 ——
# pid 会被复用，进程也可能活着但界面已经卡死，那样宿主会永远认为窗还开着，
# 于是再也不重开（see-now issue #2 第 3 条）。每秒最多写一次。
HEARTBEAT = cache_dir() / "window-heartbeat"
HEARTBEAT_EVERY = 1.0


class _PanelGeo:
    """缩放预览用的极简几何：只有面板真正会读的三个字段。

    走 `Geometry.for_size` 时要建 4x 超采样的圆角遮罩、warp 网格和 overlay，
    480 宽 27ms / 900 宽 77ms（2026-11-06 bench）—— 拖手期间 40ms 一拍，等它
    就是"掉帧"。预览只需要宽高和 blocks，用这个几十微秒就构造完。

    注意：**不要**把它塞回 `self._geo` —— 后面 `_tick`/`_rebuild` 依赖完整几何。
    """
    __slots__ = ("width", "height", "shapes")

    def __init__(self, w: int, h: int, shapes):
        self.width, self.height, self.shapes = int(w), int(h), tuple(shapes)


class HitMap:
    """命中区表：按 kind 存矩形，判命中与导出都只走这里。

    2026-12-14 抽出：原来 ▾ / ✕ / 设置胶囊各存一个 `self._xxx_rect`，
    画的时候顺手写属性、判的时候各处手抄 `r[0] <= x <= r[2] and r[1] <= y <= r[3]`。
    现在画只 put、判只 hit；垫板进程要的 `hits` 列表走 `export`。
    **顺序不归这张表管**：`_press` 仍是十步首判，三块矩形不是连续判的。
    """
    __slots__ = ("_r",)

    def __init__(self):
        self._r = {}

    def put(self, kind: str, rect):
        self._r[kind] = tuple(rect) if rect else None

    def get(self, kind: str):
        return self._r.get(kind)

    def hit(self, kind: str, x: int, y: int) -> bool:
        r = self._r.get(kind)
        return bool(r and r[0] <= x <= r[2] and r[1] <= y <= r[3])

    def set_list(self, kind: str, items):
        """整批重置一份列表型命中区（每帧重建时用）。"""
        self._r[kind] = list(items)

    def add(self, kind: str, rect, payload):
        """往列表型命中区末尾追加一条（保留「边画边记」的写法）。"""
        cur = self._r.get(kind)
        if not isinstance(cur, list):
            cur = self._r[kind] = []
        cur.append((tuple(rect), payload))

    def pick(self, kind: str, x: int, y: int):
        """按列表顺序 first-match，返回 `(命中?, 负载)`。

        不能只返回负载：负载本身可以是 None / 空串，而读点对「没命中」和
        「命中但负载为空」处理不同（按钮那段不判真假，图片那段判）。
        """
        for rect, payload in self._r.get(kind) or ():
            if rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]:
                return True, payload
        return False, None

    def entries(self, kind: str):
        """列表型命中区的 `(rect, payload)` 只读副本（投递提示卡避让气泡用）。"""
        return list(self._r.get(kind) or ())

    def clear(self, kinds):
        """状态切换时把一整批命中区收掉（收起/隐藏这类，坐标已经对不上）。"""
        for k in kinds:
            self._r[k] = None

    def export(self, pairs):
        """[(kind, 外部 kind)] → [(x0, y0, x1, y1, 外部 kind)]；顺序即垫板的优先级。"""
        out = []
        for kind, ext in pairs:
            r = self._r.get(kind)
            if r:
                out.append((int(r[0]), int(r[1]), int(r[2]), int(r[3]), ext))
        return out


def read_config() -> dict:
    """读 `watch-window.json`。用 `utf-8-sig`：带 BOM 的 UTF-8 是 Windows 记事本 /
    PowerShell `Set-Content -Encoding UTF8` 的默认产物，读不动就会**静默**丢掉
    `capturable` 和 `geometry` —— 表现是窗跑到默认位置、还从截图里消失（2026-11-05 实踩）。
    """
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8-sig")) or {}
    except Exception:
        return {}


def write_config(patch: dict) -> None:
    cfg = read_config()
    cfg.update(patch or {})
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG)
    except Exception:
        pass


def capturable() -> bool:
    """录屏 / 截图能不能拍到窗口。

    默认**不能**：走 `WDA_EXCLUDEFROMCAPTURE`，窗口不会出现在截图、直播、共享屏幕里。
    要给别人看效果就在 `~/.dsh/watch-window.json` 写 `{ "capturable": true }`。
    环境变量 `DSH_GLASS_WDA=0` 只对这一次启动有效（插件拉起窗口时不传环境变量）。
    """
    if os.environ.get("DSH_GLASS_WDA") == "0":
        return True
    try:
        return read_config().get("capturable") is True
    except Exception:
        return False


# 远程控制软件不一定置 SM_REMOTESESSION；它们的窗口/类名是最稳的旁证。
# 命中任意一个就按 remote 处理，用 solid 底板，保证对面能看到整窗。
REMOTE_MARKS = (
    "gameviewer", "todesk", "sunlogin", "anydesk", "teamviewer",
    "rustdesk", "parsec", "uu远程", "向日葵",
)


def remote_capture_likely() -> bool:
    """当前是不是远程/捕获环境：RDP 标志位 + 常见远程软件窗口。"""
    try:
        if ctypes.windll.user32.GetSystemMetrics(0x1000):  # SM_REMOTESESSION
            return True
    except Exception:
        pass
    try:
        u = ctypes.windll.user32
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        hit = [False]

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def visit(hwnd, _lparam):
            if not u.IsWindowVisible(hwnd):
                return True
            n = u.GetWindowTextLengthW(hwnd)
            title = ""
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value
            cls = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(hwnd, cls, 256)
            hay = (title + " " + cls.value).lower()
            if any(mark in hay for mark in REMOTE_MARKS):
                hit[0] = True
                return False
            return True

        u.EnumWindows(visit, 0)
        return hit[0]
    except Exception:
        return False


def glass_mode() -> str:
    """玻璃背景模式：live（实时抓屏，默认）/ solid（纯色底板）。

    `WDA_EXCLUDEFROMCAPTURE` 会让窗口在远程桌面、OBS、截图工具里**整窗消失**
    （微软文档：“Everywhere else, the window does not appear at all”）。
    本机看起来正常，因为 mss 抓到的是窗口背后的像素；远程端却连文字都看不到。

    - `{ "glass": "solid" }`：不抓屏、不设 WDA，用纯色底板；任何捕获方式都能看到；
    - `{ "glass": "live" }`：原来的实时玻璃；
    - 不写 / `auto`：检测 `SM_REMOTESESSION` 和常见远程软件窗口，命中就用 solid。
    """
    if os.environ.get("DSH_GLASS_SOLID") == "1":
        return "solid"
    if os.environ.get("DSH_GLASS_LIVE") == "1":
        return "live"
    try:
        mode = str(read_config().get("glass") or "").strip().lower()
    except Exception:
        mode = ""
    if mode in ("solid", "live"):
        return mode
    # 空值 / auto：RDP 标志位或常见远程软件窗口任一命中，就用 solid。
    if remote_capture_likely():
        return "solid"
    return "live"


def _frost(img: Image.Image) -> Image.Image:
    """垫图磨砂：缩到 1/4 高斯模糊再放大 —— 玻璃感，同时把「旧照片的延迟」藏在模糊里。

    全分辨率高斯（840×820、radius≈9）要十几 ms；1/4 分辨率只要 ~1ms，视觉几乎一样
    （原版玻璃管线也是先在 1/4 分辨率上模糊的）。
    """
    try:
        w, h = img.size
        sw, sh = max(1, w // 4), max(1, h // 4)
        small = img.resize((sw, sh), Image.Resampling.BILINEAR)
        small = small.filter(ImageFilter.GaussianBlur(2.2))
        return small.resize((w, h), Image.Resampling.BILINEAR)
    except Exception:
        return img


_DXCAM = None
_DXCAM_FAILED = False


def _dxcam_grab(x0: int, y0: int, x1: int, y1: int):
    """GPU 抓屏（DXGI Desktop Duplication）：~0.3ms/帧；失败返回 None，调用方退回 mss。

    相机要常驻（内部有自己的采集线程），第一次调用时创建；颜色用 BGRA 交给 PIL 的
    BGRX 解包，不需要 cv2。WDA 排除自己仍然由调用方在抓之前设置。
    """
    global _DXCAM, _DXCAM_FAILED
    if _DXCAM_FAILED:
        return None
    try:
        if _DXCAM is None:
            import dxcam
            _DXCAM = dxcam.create(output_idx=0, output_color="BGRA")
        frame = None
        try:
            frame = _DXCAM.grab(region=(x0, y0, x1, y1), new_frame_only=False)
        except TypeError:
            frame = _DXCAM.grab(region=(x0, y0, x1, y1))
        if frame is None:
            frame = _DXCAM.get_latest_frame()
        if frame is None:
            return None
        h, w = frame.shape[:2]
        return Image.frombuffer("RGB", (w, h), frame, "raw", "BGRX", 0, 1)
    except Exception:
        _DXCAM_FAILED = True
        return None


def bound_sid_full() -> str:
    """`~/.dsh/see-now.json` 里绑定的**完整**会话 ID（没有就空串）。

    过滤聊天流要用整串：短 ID 只是显示用的前 8 位，拿来比较会和别的会话撞。
    """
    base = os.path.dirname(os.environ.get("DSH_VIDEO_CACHE_DIR", "."))
    try:
        cfg = json.loads(Path(base, "see-now.json").read_text(encoding="utf-8"))
        return str(cfg.get("session") or "").strip()
    except Exception:
        return ""


def _append_chat_line(entry: dict) -> None:
    """往 `chat.jsonl` 追加一行；写不进去时退一步「整份重写」。

    正常路径就是 append。**PermissionError 时自己修**（上游 #75，2026-11-25 抄过来）：
    社区实报 `Permission denied: '...chat.jsonl'` —— 同一台机器上 PowerShell 能写、
    Python 不能，典型的「文件 ACL 坏了 / 被某个带独占语义的进程攥着」。

    修法不是重试 append（同一个句柄还是会被拒），而是**整份读出来 + 新行，写成临时文件
    再 `os.replace()` 换掉**：新文件的 ACL 由目录继承，坏 ACL 随旧 inode 一起没了。
    并发追加的风险只在失败路径上（本来这条就写不进去），可以接受。
    """
    CHAT_FILE.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    try:
        with open(CHAT_FILE, "a", encoding="utf-8") as f:
            f.write(line)
        return
    except PermissionError as exc:
        first = exc
    old = ""
    try:
        if CHAT_FILE.exists():
            old = CHAT_FILE.read_text(encoding="utf-8")
    except OSError:
        old = ""                      # 读不出来只能丢掉历史，至少别把这一句也丢了
    tmp = CHAT_FILE.with_name(f"{CHAT_FILE.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(old + line)
        os.replace(tmp, CHAT_FILE)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise first


def _wrapped_text_height(text: str, font, width: int) -> int:
    """按像素宽度折行后，这段文字**占多高**（像素）。

    为什么需要：两个确认弹窗的正文是「一句话自动折行」，行数取决于字号 × DPI 和心理宽度。
    以前弹窗高度写死 250，正文起点也写死，复选框钉在 `h - 96` —— 150% 缩放下正文折出
    四行，第 4 行正好压在「我已知晓」上（2026-11-27 实报，截图里字串成一坨）。
    中文没有空格，`tk` 的 word wrap 在这里会按字断，所以这里也**逐字**量。
    """
    if not text:
        return 0
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if cur and font.measure(cur + ch) > width:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    try:
        line_h = int(font.metrics("linespace"))
    except Exception:
        line_h = 20
    return max(1, len(lines)) * line_h


def scaled_wav_path(src: Path, volume: int) -> Path | None:
    """按 0–100 缩放 16-bit PCM wav，写到同目录的 `.vol<N>.wav`。

    `winsound` 没有音量参数，而重启那两条 wav 是预渲染的 PCM —— 只能在窗里自己缩样本。
    `None` = 静音（不播）；读不出来 / 不是 16-bit 就原样播，音量不该把这条提示吞掉。
    """
    try:
        vol = max(0, min(100, int(round(float(volume)))))
    except (TypeError, ValueError):
        vol = 100
    if vol >= 100:
        return src
    if vol <= 0:
        return None
    try:
        import array
        import wave
        with wave.open(str(src), "rb") as r:
            channels, width, rate = r.getnchannels(), r.getsampwidth(), r.getframerate()
            raw = r.readframes(r.getnframes())
        if width != 2:
            return src
        samples = array.array("h")
        samples.frombytes(raw)
        scale = vol / 100.0
        for i, sample in enumerate(samples):
            samples[i] = int(sample * scale)
        out = src.with_name(f"{src.stem}.vol{vol}{src.suffix}")
        with wave.open(str(out), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(samples.tobytes())
        return out
    except Exception:
        return src


def append_user(text: str) -> None:
    entry = {"role": "user", "text": text, "at": int(time.time() * 1000)}
    sid = bound_sid_full()
    if sid:
        entry["sid"] = sid
    _append_chat_line(entry)


def append_notice(text: str, sid: str = "") -> None:
    """往聊天流写一条居中「系统提示」气泡（绑定变更时用）。

    和 `append_user` 同一条流：窗口重开、滚动历史都还在；`sid` 显式带上，
    这样它只出现在被关联的那个会话里（缺省取当前绑定）。
    """
    text = (text or "").strip()
    if not text:
        return
    entry = {"role": "notice", "text": text, "at": int(time.time() * 1000)}
    sid = sid or bound_sid_full()
    if sid:
        entry["sid"] = sid
    _append_chat_line(entry)


def session_title(sid: str) -> str:
    """读 DSH 会话日志里的**自定义标题**（`session/title` 记录的最后一条）。

    会话日志是 zstd 压缩的 JSONL；只解压一次、只认 `type=="session/title"`。
    拿不到（没装 zstandard / 文件不在 / 从没设过标题）就返回空串，调用方退回短 ID。
    """
    sid = (sid or "").strip()
    if not sid:
        return ""
    root = Path(os.environ.get("DSH_HOME") or os.path.expanduser("~/.dsh")) / "sessions"
    try:
        workspaces = [d for d in root.iterdir() if d.is_dir()]
    except Exception:
        return ""
    for ws in workspaces:
        f = ws / sid / "session.v4.jsonl.zstd"
        if not f.is_file():
            continue
        try:
            import zstandard
            with open(f, "rb") as fh:
                raw = zstandard.ZstdDecompressor().stream_reader(fh).read()
        except Exception:
            return ""
        title = ""
        try:
            for line in raw.decode("utf-8", "replace").splitlines():
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("type") == "session/title":
                    t = (rec.get("data") or {}).get("title")
                    if isinstance(t, str) and t.strip():
                        title = t.strip()
        except Exception:
            return ""
        return title
    return ""


def _asr_config() -> dict:
    """`~/.dsh/asr.json` 的 `manage.start`：ASR 服务的解释器与模型目录。

    麦克风要跑 `mic.py`，它需要装有 sounddevice / sherpa_onnx 的解释器。
    这台机器上 PATH 里的 python 没有这些包，直接起会 ImportError 秒退
    （用户体感就是"点一下只响很短一下"）。

    `models` 是 ASR **服务**的模型目录（SenseVoice），不是 mic.py 的 paraformer
    目录；mic 的目录由 `_mic_models_from_asr()` 从 `--vad` / `--punct` 反推。
    """
    try:
        cfg = json.loads((Path.home() / ".dsh" / "asr.json").read_text(encoding="utf-8"))
        start = (cfg.get("manage") or {}).get("start") or []
        models = None
        if "--models" in start:
            i = start.index("--models")
            if i + 1 < len(start):
                models = start[i + 1]
        return {"python": start[0] if start else None, "models": models}
    except Exception:
        return {}


def _mic_models_from_asr() -> str:
    """从 asr.json 的 `--vad` / `--punct` / `--models` 反推 mic.py 的本机模型目录。

    为什么不能直接拿 `--models`：那是 ASR 服务的 SenseVoice 目录，和 mic.py 的
    paraformer（`model.int8.onnx` + `tokens.txt` + `silero_vad.onnx`）是两套模型。
    v0.2.9 起显式目录缺文件会直接报错退出，指错反而把麦克风弄哑。
    找不到完整目录就返回空串，交给 mic.py 自己的 `DSH_ASR_MODELS` / 默认链。
    """
    try:
        cfg = json.loads((Path.home() / ".dsh" / "asr.json").read_text(encoding="utf-8"))
        start = (cfg.get("manage") or {}).get("start") or []
    except Exception:
        return ""
    need = ("model.int8.onnx", "tokens.txt", "silero_vad.onnx")

    def complete(path) -> bool:
        return bool(path) and all(os.path.isfile(os.path.join(path, f)) for f in need)

    def value(flag: str) -> str:
        if flag in start:
            i = start.index(flag)
            if i + 1 < len(start):
                return str(start[i + 1])
        return ""

    vad = value("--vad")                       # <模型目录>/silero_vad.onnx
    if vad:
        cand = os.path.dirname(vad)
        if complete(cand):
            return cand
    punct = value("--punct")                   # <模型目录>/punct/model.onnx
    if punct:
        cand = os.path.dirname(os.path.dirname(punct))
        if complete(cand):
            return cand
    models = value("--models")                 # 少数机器上服务与 mic 共用同一份
    if complete(models):
        return models
    return ""


def asr_python() -> str:
    """麦克风用 ASR 的 Python，不是带 tkinter 的这个。"""
    for key in ("DSH_ASR_PYTHON", "DSH_FLOAT_PYTHON"):
        v = os.environ.get(key)
        if v:
            return v
    py = _asr_config().get("python")
    if py:
        # pythonw 没有 stderr，换成同目录的 python.exe（有输出，方便看子进程 stderr）
        if py.lower().endswith("pythonw.exe"):
            console = py[:-len("pythonw.exe")] + "python.exe"
            if Path(console).exists():
                return console
        if Path(py).exists():
            return py
    return "python.exe" if os.name == "nt" else "python3"


def display_hz() -> int:
    try:
        u = ctypes.windll.user32
        g = ctypes.windll.gdi32
        dc = u.GetDC(0)
        hz = int(g.GetDeviceCaps(dc, 116))
        u.ReleaseDC(0, dc)
        return hz if hz > 0 else 60
    except Exception:
        return 60


# ---------------------------------------------------------------- 窗口

# 虚拟桌面 = 所有显示器拼起来的物理像素范围。主屏固定从 (0,0) 起算，
# 第二块屏可能在它左边 / 上面，那时坐标本来就是负的 —— 只拿
# winfo_screenwidth()（= 主屏宽度）当边界，窗口就永远离不开主屏（#8）。
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79


def virtual_bounds(fallback_w=0, fallback_h=0):
    """(x, y, w, h)：虚拟桌面左上角与尺寸，物理像素。

    取不到（非 Windows / 远程会话偶尔返回 0）就退回主屏 (0, 0, w, h)。
    """
    try:
        u = ctypes.windll.user32
        vx = int(u.GetSystemMetrics(SM_XVIRTUALSCREEN))
        vy = int(u.GetSystemMetrics(SM_YVIRTUALSCREEN))
        vw = int(u.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        vh = int(u.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        if vw > 0 and vh > 0:
            return vx, vy, vw, vh
    except Exception:
        pass
    return 0, 0, int(fallback_w or 0), int(fallback_h or 0)


class LiveGlass:
    def __init__(self):
        cfg = read_config()
        raw_name = cfg.get("name")
        self.name = (raw_name.strip()[:24] if isinstance(raw_name, str) and raw_name.strip()
                     else "DSH")

        self._bound_full = bound_sid_full()
        self.feed = ChatFeed(CHAT_FILE, sid=self._bound_full)
        self._mic_proc = None
        # 这次开麦的 stderr 末几行（**只在内存**：mic.py 每识别一句都会打一行，
        # 落盘等于把用户说的话全存下来）。麦挂掉时把原因搬进状态栏。
        self._mic_lines = []
        # 「用户主动停」vs「它自己崩了」—— 两者都表现为子进程退出，混在一起就只能猜
        self._mic_stopping = False
        self._mic_pump = None
        self._protocol = WindowProtocol() if WindowProtocol is not None else None
        self._collapsed = False
        # 折叠态改用独立 layered 条窗（2026-12-07）：Tk 根窗 withdraw，条窗负责
        # 半透明垫板 + 不透明文字。`_strip_active` 只表示"条窗现在是可见的"；
        # `_collapsed` 仍是状态机里的折叠态（外部协议、几何都认它）。
        self._strip = None
        self._strip_events: queue.Queue = queue.Queue()
        self._strip_active = False
        self._strip_unread = False
        self._strip_state_key = None
        # 两窗折叠条（2026-12-07）：原 Tk 折叠条内容不动，玻璃换成它背后一扇独立的
        # layered 垫板（`examples/floating-chat/collapsed_panel.py`）。`_panel` 只表示
        # 垫板窗活着；折叠状态仍看 `_collapsed`。
        self._panel = None
        self._panel_events: queue.Queue = queue.Queue()
        self._panel_polling = False
        self._panel_on = False
        self._saved_h = DEFAULT_H
        self._snapshot_done = False
        self._title_entry = None
        self._title_item = None
        self._editing = False
        self._hidden = False
        self._cfg_key = None
        self._last_raise_at = 0     # 入口按钮的「叫到前面」请求：只认比它新的 raiseAt

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.title(self.name)
        # 置顶由 `see-now.json` 的 keepOnTop 定（默认开，设置页「保持置顶」改的就是它）。
        # 关掉时主窗就是普通窗口：别的窗口能压上来，不必靠折叠腾地方（2026-11-27 要的）。
        self._topmost_on = keep_on_top_enabled(self._settings_read())
        self.root.attributes("-topmost", self._topmost_on)
        self.root.configure(bg=KEY)
        self.root.attributes("-transparentcolor", KEY)
        if TRACE:                    # 调试：谁在搬主窗（DSH_SEE_TRACE=1 时才开）
            _orig_geometry = self.root.geometry

            def _traced_geometry(*a, **_k):
                try:
                    import traceback as _tb
                    frames = _tb.extract_stack(limit=6)[-4:-1]
                    where = " <- ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames)
                    print("[geom]", a, where, time.strftime("%H:%M:%S"), flush=True)
                except Exception:
                    pass
                return _orig_geometry(*a, **_k)

            self.root.geometry = _traced_geometry
        # 半透明由"真实桌面背景 + 逐层 alpha"实现（见 _plain_frame），
        # 整窗 alpha 保持 1.0，否则文字也会跟着变淡。
        try:
            self.root.attributes("-alpha", 1.0)
        except Exception:
            pass
        self.fonts = Fonts(self.root)

        self._sw, self._sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        # 主屏尺寸只用来算默认位置；能拖到哪、抓屏能抓到哪，看虚拟桌面（多显示器）
        self._vx, self._vy, self._vw, self._vh = virtual_bounds(self._sw, self._sh)
        w, h, x, y = self._initial_geometry(cfg.get("geometry"),
                                            bump=not cfg.get("historyRow"))
        self._x, self._y = x, y
        # `_saved_h` = 用户态（展开态）高度，是写进配置的唯一来源。启动时就按恢复出来的
        # 高度初始化，否则「还没收起过就关窗」会把它记成 DEFAULT_H（2026-11-08 顺手修）。
        self._saved_h = max(MIN_H, h)
        if not cfg.get("historyRow"):
            # 底栏是新增的一行：位置不变、往下长，顺手把标记和几何一起落盘
            write_config({"historyRow": True, "geometry": f"{w}x{h}+{x}+{y}"})
        # 2026-12-06：「关联变更」那行展开条整块删掉了，`_pad` 恒为 0。
        # 字段先留着：`Geometry` 和几处 `if self._pad` 还在读它，删它要动布局数学，
        # 不在这一刀里做（真要删，等下次动窗口几何时一起）。
        self._pad = 0
        # 输入框聚焦时往下展开的那一截（2026-12-06，学 B 站弹幕输入框）：
        # 0 = 收起；非 0 时窗也跟着长高这么多（见 `_set_input_expanded`）。
        self._input_extra = 0
        self._input_expanded = False
        self._geo = Geometry.for_size(w, h, pad=self._pad)
        # 入场：从下方 22px 滑上来（不碰 -alpha，避免和抠色冲突）
        self._intro_target_y = y
        self._intro_y = y + 22
        self.root.geometry(f"{w}x{h}+{x}+{self._intro_y}")

        self.canvas = tk.Canvas(self.root, width=w, height=h, bg=KEY,
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.text = TextLayer(self.root, self.canvas, self.fonts)

        # DSH 气泡左边的小头像（时间戳那一行）。加载失败不影响窗口，只留一行日志。
        self._avatar_img = None
        self._avatar_user_img = None
        try:
            _av = Image.open(Path(__file__).with_name("avatar.png")).convert("RGBA")
            _av = _av.resize((28, 28), Image.Resampling.LANCZOS)
            self._avatar_img = ImageTk.PhotoImage(_av, master=self.root)
        except Exception as _exc:
            print("avatar load failed:", repr(_exc), flush=True)
        try:
            _uv = Image.open(Path(__file__).with_name("avatar-user.png")).convert("RGBA")
            _uv = _uv.resize((28, 28), Image.Resampling.LANCZOS)
            self._avatar_user_img = ImageTk.PhotoImage(_uv, master=self.root)
        except Exception as _exc:
            print("user avatar load failed:", repr(_exc), flush=True)

        self._img = None
        self._last_frame = None
        self._collapsed_frame = None
        # 收起态半透明标题栏：抓屏对象、圆角遮罩、上一次背景（用来跳过没变化的重绘）
        self._sct = None
        self._coll_mask = None
        self._coll_mask_key = None
        self._coll_prev = None
        self._coll_at = 0.0
        self._coll_photo = None          # 复用 PhotoImage（paste 比每帧重建便宜 20 倍）
        self._coll_photo_size = None
        self._coll_bg = None             # 带留白的桌面缓存（拖动时按新位置裁）
        self._coll_bg_origin = (0, 0)
        self._coll_move_at = 0.0
        self._coll_need_grab = False
        self._grab_lock = threading.Lock()   # 主线程/拖动抓图线程不能同时改 WDA + 抓屏
        self._drag_worker_alive = False
        self._applied_x = 0
        self._applied_y = 0
        self._bd_sync_pending = False
        # 收起态「新消息」：当前消息 / 排好的气泡（图片点击区在 `_hits` 的 notif_img 里）
        self._notif = None
        self._notif_msg = None
        self._notif_scroll = 0           # 气泡内滚动量（px，恒为行高整数倍）
        self._notif_cap_override = None  # 收起态自己拖过高度时，用拖出来的值封顶
        self._bg = None
        self._entry = None
        self._entry_item = None
        # 输入框是「鼠标点进来的」还是「窗被激活时 Tk 还回来的」（2026-12-07）：
        # 只有前者能展开 / 显示光标；拖动窗、从别的应用切回来都不算点中它。
        self._input_active = False
        # 关联变更（2026-12-06 搬进设置卡）：卡片里的 Entry + 那一行的命中矩形
        self._settings_bind_entry = None
        # 输入框"被点中"了没有：只有它能让边框变白 / 光标闪（2026-12-06 口径）
        self._settings_bind_active = False
        self._bind_err = ""
        # 标题栏命中区（▾ / ✕ / 本插件设置胶囊）统一进 HitMap（2026-12-14）：
        # 原来三个属性各存一份矩形，画的时候顺手写、判的时候各抄一遍区间比较。
        self._hits = HitMap()
        self._settings = None
        # 底部「历史记录」：弹窗句柄（弹窗是独立 Toplevel，不参与玻璃渲染）
        self._hist = None
        self._base_h = 0
        self._bar = None
        self._bar_len = 0
        self._bar_color = "#b8cbe0"
        self._aux_at = 0.0

        self._hwnd = None
        self._excluded = False
        # **plain**：不抓屏、不做折射，直接画一块深色面板（2026-11-05 用户要求）。
        # 抓屏 + 折射每帧都要重算，拖动/缩放时既掉帧、背景还跟着闪；纯色面板只剩
        # 几个圆角矩形，缩放能跟到 60 帧。
        #
        # **但它仍然要抓一次"窗口背后的桌面"当底色**（半透明是按 alpha 叠出来的）。
        # 所以 plain 模式下 WDA 必须开着：否则抓到的画面里含窗口自身，
        # 每重画一次就是"自己盖自己一层"，越叠越黑（2026-11-05 实报）。
        self._plain = True
        self._cappable = capturable()
        # solid：远程/录屏下 WDA 会让整窗在对面消失；不抓屏、不设 WDA。
        self._solid = glass_mode() == "solid"
        self._frame_done = None
        # 展开中的气泡（消息的 at 时间戳）；None = 全是两行摘要
        self._expanded = None
        # 调试入口：启动时直接展开指定消息（自动化点击在透明窗口上不可靠，见 LOCAL-CHANGES）
        if os.environ.get("DSH_SEE_EXPAND_AT"):
            self._expanded = os.environ["DSH_SEE_EXPAND_AT"]
        # 图片点击放大（2026-11-06）：每次重画气泡时记下「屏幕 rect → src」，
        # 点中就直接开原尺寸预览窗。滚动/重画都会重建，不需要额外失效逻辑。
        self._viewer = None
        self._orig_url = {}
        self._orig_busy = set()
        # 自动清理（2026-11-06）：配置独立存 see-now/cleanup.json，别和插件抢 see-now.json
        self._cleanup_at = 0.0
        self._cleanup_cache = None
        # 消息列表滚动状态（FEED_LIST 路径）：_scroll_px 0=顶部，越大越往回看
        self._scroll_px = 0
        self._scroll_target = 0
        self._scroll_max = 0
        self._scroll_at = 0.0
        self._scroll_timer = None
        self._follow_bottom = True
        self._feed_entries = []
        self._feed_total = 0
        self._view = (0, 0)
        # 回合状态（2026-11-06 用户要求 ①）：{sid: {...}}，文件变了才重读
        self._turn_states = {}
        self._turn_key = None
        # 投递回执（用户要求 ③；2026-12-24 三态）：{at: (state, reason)}，文件变了才重读
        self._delivered = {}
        self._delivered_key = None
        # 投递原因提示卡（2026-12-24）：当前打开的胶囊 key + 本帧可点胶囊矩形。
        # 临时绘制层，不参与气泡排版；`_delivery_tip_pin` 是受控截图用的调试钉住
        # （同 DSH_SEE_EXPAND_AT：把指定 at 的卡打开，方便抓图）。
        self._delivery_tip = None
        self._send_rects = {}
        self._delivery_tip_pin = str(os.environ.get("DSH_SEE_PIN_TIP") or "")
        # 「回到最新」按钮（用户要求 ②）：不在底部且来了新消息时才亮
        self._new_below = False
        # 感官状态行（用户要求）：focus.json 的读取缓存
        self._focus_key = None
        self._focus_raw = {}
        self._focus_label = None
        # 图片（气泡里的 markdown / 裸路径 / URL）：本地同步加载，网络后台下载
        self._img_cache = {}
        # 选区引用（2026-12-17 换成内联模型）：每个引用 chip 是 Entry 文本里的一枚
        # 私有区占位符，quotes 记 marker → {text, at}；可以有多枚、位置在正文流里。
        self._draft_quotes = {}
        # chip 命中在 `_hits` 里占两个列表（quote = 整块，quote_close = × 那一小块），
        # 由 `_render_input` 每次重算
        # 正文起画 x（= 输入框左内边 + 84；_input_index_at / 点击命中共用）
        self._input_text_x = None
        # 输入区文档排版状态（两种模式共用）：{lines, wrapped, x, top, ls, ...}
        self._input_layout_state = None
        self._img_pending = {}
        self._img_busy = set()
        self._seg_cache = {}
        self._charw_cache = {}
        self._probe_cache = {}
        self._drag = None
        self._resize = None
        self._preview_at = 0.0

        self._q: queue.Queue = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._geo_lock = threading.Lock()
        self._source = CaptureSource((self._sw, self._sh), cappable=self._cappable,
                                     solid=self._solid,
                                     # 窗口落在副屏时，抓屏范围要按虚拟桌面钳
                                     bounds=(self._vx, self._vy, self._vw, self._vh))
        self._renderer = self._make_renderer(self._geo)
        self._worker = threading.Thread(target=self._work, daemon=True)

        self._hz = display_hz()
        self._target_fps = min(MAX_FPS, self._hz)
        self._ema = 1.0 / max(1, self._target_fps)
        self._last_motion = 0.0

        self.feed.reload()
        self._bound_sid = self._read_bound_session()
        self._replay_protocol()      # 先跳过旧事件，别让上一轮调试命令重跑
        self._claim_pid()            # 手动启动的窗口也要被插件认成"活着"
        self._layout()
        self.root.after(120, self._poll_strip_events)

        self.root.deiconify()
        self.root.update_idletasks()
        self.text.refresh()
        self._set_exclude(False if self._plain else (not capturable() and not self._solid))
        self._worker.start()
        self.root.lift()
        self.root.after(80, self.root.lift)
        self.root.after(120, self.root.focus_set)
        self.root.after(60, self._tick)
        # 模型排的重启请求（2026-11-27）：窗每 2 秒看一眼 `restart.json` 的 `queued`。
        # 发起口在插件（`see_now({action:"restart"})`），执行端在这里 —— 窗在 DSH 进程树外，
        # 活得过重启；模型所在的那一轮等不了自己（等就是自锁）。
        threading.Thread(target=self._watch_restart_requests,
                         name="restart-watch", daemon=True).start()
        self.root.after(30, lambda: self._intro_step(0))
        self.root.after(500, self._apply_placement)
        _bind_dbg = os.environ.get("DSH_SEE_BIND_OPEN")
        if _bind_dbg in ("1", "2", "3"):
            # 2026-12-06：关联变更那行已经并进设置卡，这个调试入口改成直接弹卡片。
            self.root.after(700, self._open_settings)
        if os.environ.get("DSH_SEE_SETTINGS_OPEN") == "1":
            # 调试入口：自动弹设置卡（验收「卡会不会被主窗盖住」用，同 DSH_SEE_BIND_OPEN）
            self.root.after(1500, self._open_settings)
        if os.environ.get("DSH_SEE_INPUT_FOCUS") == "1":
            # 调试入口：开窗即聚焦主输入框，用来验「聚焦往下展开 + 白框线 + 折行」
            #（注入的鼠标点不进来，只能这样；2026-12-06）。
            # 配 DSH_SEE_INPUT_TEXT 可以灌一段测试文字，验折行 / 光标落点。
            def _dbg_focus_input():
                self._focus_input()
                # FocusIn 是异步事件：这里先同步展开一次，后面的灌字 / ↑↓ 才对得上几何
                self._set_input_expanded(True)
                txt = os.environ.get("DSH_SEE_INPUT_TEXT")
                if txt:
                    try:
                        self._entry.insert(0, txt)
                        self._entry.icursor("end")
                    except Exception:
                        pass
                    self._render_input()
                # 调试入口（2026-12-17）：插内联引用 chip，验排版 / 截图用。
                # `DSH_SEE_INPUT_QUOTE="2:第一段||5:第二段"`：at 是当前文本的绝对下标，
                # 每段写完后光标落在 chip 后面；段与段之间按当前文本位置依次插。
                quotes_dbg = os.environ.get("DSH_SEE_INPUT_QUOTE")
                if quotes_dbg:
                    for part in str(quotes_dbg).split("||"):
                        at_s, sep, qtext = part.partition(":")
                        if not sep:
                            continue
                        try:
                            cur = self._entry.get()
                            at = max(0, min(len(cur), int(at_s)))
                            self._entry.icursor(at)
                            self._set_draft_quote(qtext)
                        except Exception:
                            pass
                # 再按几下 ↑/↓（"up,down" 这种），验折行后的上下移动；
                # "shift+up" / "shift+down" 直接调函数；"press:…" 走真正的 Tk 事件链
                # （绑定 + KeyRelease 同步，验证 Shift 拉选区用这个，2026-12-07）
                keys = os.environ.get("DSH_SEE_INPUT_KEY")
                if keys:
                    for k in str(keys).split(","):
                        kk = k.strip().lower()
                        if kk.startswith("press:"):
                            seq = kk.split(":", 1)[1]
                            mod = "Shift-" if seq.startswith("shift+") else ""
                            # keysym 名区分大小写：`Up` / `Down`（小写会让 Tk 抛错被吞掉）
                            name = "Up" if seq.split("+")[-1] == "up" else "Down"
                            try:
                                self._entry.focus_force()
                                self._entry.event_generate(f"<{mod}KeyPress-{name}>")
                                self._entry.event_generate(f"<{mod}KeyRelease-{name}>")
                            except Exception:
                                pass
                        elif kk.startswith("shift+"):
                            self._input_updown(-1 if kk.endswith("up") else 1, extend=True)
                        else:
                            self._input_updown(-1 if kk == "up" else 1)
            self.root.after(1600, _dbg_focus_input)
        if os.environ.get("DSH_SEE_DELETE_OPEN") == "1":
            # 调试入口：直接弹「删除这组会话记录」确认卡 —— 验收排版用
            # （150% 缩放下正文压住复选框那次，2026-11-27）
            def _dbg_delete():
                try:
                    groups = self._history_sessions() or []
                    sid0 = str(groups[0].get("sid")) if groups else "session-debug"
                except Exception:
                    sid0 = "session-debug"
                self._show_delete_confirm(sid0)
            self.root.after(1500, _dbg_delete)
        if os.environ.get("DSH_SEE_VIEW_OPEN"):
            # 调试入口：DSH_SEE_VIEW_OPEN=<图片路径> 直接开看图窗（验排版用，2026-11-30）
            def _dbg_view():
                try:
                    path = os.environ["DSH_SEE_VIEW_OPEN"]
                    img = Image.open(path)
                    img.load()
                    self._show_viewer(img, path)
                except Exception as exc:
                    print("[viewer-dbg] failed:", repr(exc), flush=True)
            self.root.after(1500, _dbg_view)
        if os.environ.get("DSH_SEE_VIEW_HOVER"):
            # 调试入口：开图后把某个按钮的 hover + 说明标签钉住（截图验排版用）
            def _dbg_hover():
                key = os.environ["DSH_SEE_VIEW_HOVER"]
                if self._viewer:
                    self._viewer["hover"] = key
                    self._viewer_chrome()
                    self._viewer_tip(key)
            self.root.after(2200, _dbg_hover)
        if os.environ.get("DSH_SEE_VIEW_MINI"):
            # 临时调试：模拟点一下「收起」，看收起条长什么样（截完图删）
            def _dbg_mini():
                v = getattr(self, "_viewer", None)
                r = ((v or {}).get("btns") or {}).get("min")
                if v and r:
                    cx, cy = (r[0] + r[2]) // 2, v["title_h"] // 2
                    v["canvas"].event_generate("<ButtonPress-1>", x=cx, y=cy)
                    v["canvas"].event_generate("<ButtonRelease-1>", x=cx, y=cy)
            self.root.after(2200, _dbg_mini)
        if os.environ.get("DSH_SEE_START_COLLAPSED"):
            # 调试入口：启动后自己点一次「收起」，用来验折叠条长什么样
            # （隔离实例 + DSH_SEE_WDA=0 时才能截图，见 AGENTS.md）
            def _dbg_collapse():
                if GLASS_DEBUG:
                    print("[glass] debug collapse hook", flush=True)
                self._toggle_collapse_tk()
            self.root.after(1400, _dbg_collapse)
        self.root.after(250, self._poll_chat)
        self.root.after(1200, self._keep_on_top)
        if SNAPSHOT:
            self.root.after(2600, self._snapshot_mode)

    # ---- 渲染后端 ----

    def _make_renderer(self, geo: Geometry):
        if USE_GPU:
            try:
                from glass_gpu import GpuRenderer
                return GpuRenderer(geo, MotionTracker(), native=NATIVE)
            except Exception as exc:
                print("GPU 初始化失败，回落到 CPU:", repr(exc), flush=True)
        return CpuRenderer(geo)

    # ---- 尺寸 ----

    def _shapes(self, w=None, h=None):
        """`shapes_for` 的带 pad 版本：所有布局都要走它，否则「关联变更」行一开就错位。

        2026-12-06：**展开那一截也要带上** —— 不然 `_layout` 里的重算会把输入框
        改回 54 高（窗已经长高了，多出来的空间就跑到消息区去，看着像"展开的是气泡"）。
        """
        pad = getattr(self, "_pad", 0)
        return shapes_for(self._geo.width if w is None else w,
                          self._geo.height if h is None else h, pad,
                          getattr(self, "_input_extra", 0))

    def _initial_geometry(self, geo, bump: bool = False):
        sw, sh = self._sw, self._sh
        w, h = DEFAULT_W, DEFAULT_H
        # 默认位置仍是主屏居中偏右下（和以前一致）；恢复位置按虚拟桌面钳位，
        # 否则上次存在第二块屏上的坐标（负数）会被拉回主屏左上角。
        x, y = max(40, sw - w - 80), max(40, (sh - h) // 2 - 40)
        try:
            size, rest = geo.split("+", 1)
            pw, ph = (int(v) for v in size.split("x"))
            px, py = (int(v) for v in rest.split("+")[:2])
            w = max(MIN_W, min(sw - 40, pw))
            h = max(MIN_H, min(sh - 40, ph))
            # 2026-11-06 底栏：第一次跑新版本往下长 48px，消息区面积不变。
            # 用配置里的 `historyRow` 做一次性标记，不然每次重启都长高一截。
            if bump:
                h = max(MIN_H, min(sh - 40, h + HISTORY_ROW_H))
            # 钳位范围取「虚拟桌面 ∪ 主屏」：多显示器拔掉之后，注册表里那块屏还会被
            # GetSystemMetrics 报出来（比如整块在主屏左边，虚拟桌面右边缘就只剩 1133），
            # 按它钳位会把保存好的位置硬拉回左边 —— 每次重启窗都"自己跑掉"（2026-11-05 实踩）。
            x0 = min(self._vx, 0)
            x1 = max(self._vx + self._vw, sw)
            y0 = min(self._vy, 0)
            y1 = max(self._vy + self._vh, sh)
            x = max(x0, min(x1 - w, px))
            y = max(y0, min(y1 - h, py))
            print(f"geometry: saved={geo} screen={sw}x{sh} "
                  f"virtual=({self._vx},{self._vy},{self._vw},{self._vh}) -> {x},{y}", flush=True)
            print(f"flags: wda_off={DEBUG_NO_WDA} plain={PREVIEW or SNAPSHOT} "
                  f"cappable={capturable()}", flush=True)
        except Exception:
            pass
        return w, h, x, y

    def _sync_screens(self):
        """刷新虚拟桌面范围：接/拔显示器、改分辨率后不用重开窗口。

        拖动/缩放开始前调一次就够（GetSystemMetrics 很便宜，但没必要每帧问）。
        """
        vx, vy, vw, vh = virtual_bounds(self._sw, self._sh)
        if vw > 0 and vh > 0:
            self._vx, self._vy, self._vw, self._vh = vx, vy, vw, vh
            if getattr(self, "_source", None) is not None:
                self._source.bounds = (vx, vy, vw, vh)
        return self._vx, self._vy, self._vw, self._vh

    def _set_geometry(self, geo: Geometry) -> None:
        """换一套几何：渲染器跟着换，静态跳帧的签名作废。

        `_defer_canvas_size`：canvas 是 `pack(fill=both)`，改它的尺寸会顺着 pack 传播
        把 toplevel 也改大。开/关「关联变更」输入行时我们要**先在旧尺寸的画布上把新一帧
        画完，再一次性改窗口大小**，否则新长出来那条会先黑一下（2026-11-05 实报）。
        """
        self._geo = geo
        self._renderer.set_geometry(geo)
        if not getattr(self, "_defer_canvas_size", False):
            self.canvas.config(width=geo.width, height=geo.height)

    def _apply_shapes(self, shapes) -> None:
        """气泡宽度/高度变了：尺寸相关的遮罩/折射图直接复用，只重算框。"""
        with self._geo_lock:
            self._set_geometry(self._geo.with_shapes(shapes))

    # ---- 窗口外观 ----

    def _intro_step(self, n: int) -> None:
        try:
            if n >= 6:
                self._y = self._intro_target_y
            else:
                self._y = self._intro_target_y + int(22 * (1 - (n + 1) / 6.0))
            self.root.geometry(f"{self._geo.width}x{self._geo.height}+{self._x}+{self._y}")
        except Exception:
            pass
        if n < 6:
            self.root.after(26, lambda: self._intro_step(n + 1))

    def _keep_on_top(self) -> None:
        """把窗口重新顶回 topmost 带的最前面 —— **只在「保持置顶」开着时**。

        只设一次 `-topmost` 不够：游戏、截图工具自己也是 topmost 窗口，而 Windows 的
        同一个 topmost 带里**谁最后 SetWindowPos 谁在上面**。现在每 800ms 用
        `SetWindowPos(HWND_TOPMOST, SWP_NOACTIVATE)` 硬顶一次：不抢焦点、不重绘。

        关掉（`see-now.json` 的 `keepOnTop: false`）时这一套整个停：只做一次
        `HWND_NOTOPMOST`，之后主窗就是普通窗口，别的窗口能压上来 —— 目的就是不想置顶时
        不必每次都折叠。**关掉不等于藏起来**：它照常画、照常收消息，
        只是不再抢 z 序（折叠条同理）。

        **能力边界**：独占全屏下桌面不参与合成，任何普通窗口都盖不上去（只有 D3D hook
        的 overlay 做得到）；无边框窗口化 / 有边框窗口下这条看门狗有效。
        """
        try:
            self._ime_cand_seen = False
            want = keep_on_top_enabled(self._settings_cached())
            if getattr(self, "_strip_active", False):
                if bool(want) != bool(getattr(self, "_topmost_on", True)):
                    self._topmost_on = bool(want)
                    if self._strip is not None:
                        self._strip.set_topmost(bool(want))
                elif want and not self._hidden and self._strip is not None:
                    self._strip.set_topmost(True)
                self.root.after(800, self._keep_on_top)
                return
            if bool(want) != bool(getattr(self, "_topmost_on", True)):
                # 配置被**手改**（设置页那条路在 `_apply_topmost` 里当场同步过了）：
                # 已经开着的弹窗也要跟着翻面，否则关掉置顶后它们仍然压在别的应用上面。
                # 幂等：`_follow_dialogs_topmost` 只改属性 + 补链（有标记就不会叠第二条）。
                self._follow_dialogs_topmost(want)
                panel = getattr(self, "_panel", None)
                if panel is not None:
                    # 两窗折叠态：垫板的「可激活」样式跟着翻（见 `_apply_activation_style`）
                    panel.set_topmost(bool(want))
            if not want:
                # 关掉：一次属性翻转就够，不反复对同一个窗口调 SetWindowPos。
                if getattr(self, "_topmost_on", True):
                    self.root.attributes("-topmost", False)
                    self._topmost_on = False
            else:
                # 预览窗/右键菜单/确认弹窗/**设置卡**开着时都不要抢：这条每 800ms 把主窗
                # 顶回 topmost 带最前面，会把刚打开的图窗、右键菜单、确认框、设置卡挤到
                # 下面去（2026-11-06 实测；重命名/删除确认框同理）。设置卡漏了这条守卫，
                # 表现为「点开一秒内就看不见了」——其实是被主窗盖住，不是被关掉
                # （2026-11-19 实报）。
                if getattr(self, "_settings", None):
                    try:
                        self._settings["win"].lift()
                    except Exception:
                        pass
                if (not self._hidden and not self._collapsed
                        and not self._viewer_alive()
                        and not getattr(self, "_img_menu", None)
                        and not getattr(self, "_settings", None)
                        and not self._dialog_alive()):
                    hwnd = self._hwnd_root()
                    if self._ime_candidate_hwnd(hwnd):
                        # 组字期间**什么都不做**：不重设 Tk 的 `-topmost` / `lift()`，
                        # 也不去动候选窗。2026-12-13 一晚上试出来的三条（都有采样/日志）：
                        #  · 提候选窗：输入法当场把它改回去（90 秒实验 140 次全 `above=False`），
                        #    两边来回抢 = 用户看到的「候选框在闪」；
                        #  · 把主窗挂到候选窗下方：`SetWindowPos` 返回 True，但顺序纹丝不动
                        #    （256 帧采样，`cand_prev` 一次都不是主窗）—— 空转；
                        #  · 干脆不碰：不闪了，候选框照常可读。
                        # 根因是 Tk 的 restack 排在 idle 里，每拍都会把主窗顶回带首，
                        # 那 ~1Hz 的顶才是闪的来源。所以这一支只留「别顶」。
                        self._topmost_on = True
                    else:
                        if hwnd:
                            user32 = ctypes.windll.user32
                            user32.SetWindowPos.argtypes = [
                                wintypes.HWND, wintypes.HWND,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                wintypes.UINT,
                            ]
                            user32.SetWindowPos.restype = wintypes.BOOL
                            # HWND_TOPMOST=-1；SWP_NOSIZE|SWP_NOMOVE|SWP_NOACTIVATE
                            user32.SetWindowPos(
                                wintypes.HWND(hwnd), wintypes.HWND(-1), 0, 0, 0, 0,
                                0x0001 | 0x0002 | 0x0010)
                        self.root.attributes("-topmost", True)
                        self.root.lift()
                        self._topmost_on = True
        except Exception as exc:
            # 每 800ms 一次，出错不能刷屏；但第一次必须留痕（日志见 see-now-window.log）
            if not getattr(self, "_top_err_logged", False):
                self._top_err_logged = True
                print("keep_on_top error", exc, flush=True)
        try:
            # 组字期间候选框在，就把节拍提到 120ms：800ms 一拍的话，每段组字头一下
            # 敲下去到主窗让开之间最长要等 0.8 秒，用户看到的就是「第一行被压着」。
            self.root.after(120 if getattr(self, "_ime_cand_seen", False) else 800,
                            self._keep_on_top)
        except Exception:
            pass

    @staticmethod
    def _pick_ime_candidate(rows, main_rect, me):
        """从顶层窗快照里挑出「输入法候选框」那一个（挑不到返回 0）。

        `rows` 每行是 `(hwnd, pid, visible, ex_style, rect)`，`rect` = (l, t, r, b)；
        `me` 是本进程 pid。纯函数，单测直接喂假数据。

        为什么不用类名：候选窗是输入法**建在我们进程里**的（实测同 pid），类名是
        搜狗的 `SoPY_Comp`，写死类名等于只支持搜狗（微软拼音未测）。这里只用可观测特征：
        同一进程、不是主窗、可见、`WS_EX_TOPMOST`、和主窗矩形相交。
        同进程里还挂着一批 `SoPY_Hint` / `SoPY_UI` 辅助窗，它们要么不可见、要么不是
        topmost，都会被这几条挡掉（2026-12-13 采样，28/28 帧）。
        """
        ml, mt, mr, mb = main_rect
        for hwnd, pid, vis, ex, rect in rows:
            if not hwnd:
                continue
            if pid != me:
                continue
            if not vis:
                continue
            if not (ex & 0x8):          # WS_EX_TOPMOST
                continue
            l, t, r, b = rect
            if r - l <= 0 or b - t <= 0:
                continue
            if min(r, mr) - max(l, ml) <= 0 or min(b, mb) - max(t, mt) <= 0:
                continue
            return int(hwnd)
        return 0

    def _ime_candidate_hwnd(self, main_hwnd) -> int:
        """采一次本进程的顶层窗，交给 `_pick_ime_candidate` 挑（找不到返回 0）。"""
        try:
            u = _u
            u.IsWindowVisible.argtypes = [wintypes.HWND]
            u.IsWindowVisible.restype = wintypes.BOOL
            u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            u.GetWindowRect.restype = wintypes.BOOL
            u.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                   ctypes.POINTER(wintypes.DWORD)]
            u.GetWindowThreadProcessId.restype = wintypes.DWORD
            u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            me = os.getpid()
            main = int(main_hwnd)
            mr = wintypes.RECT()
            if not u.GetWindowRect(wintypes.HWND(main), ctypes.byref(mr)):
                return 0
            main_rect = (mr.left, mr.top, mr.right, mr.bottom)
            rows = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def visit(hwnd, _lparam):
                h = int(hwnd)
                if h == main:
                    return True
                pid = wintypes.DWORD()
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value != me:
                    return True
                r = wintypes.RECT()
                ok = u.GetWindowRect(hwnd, ctypes.byref(r))
                rows.append((h, pid.value, bool(u.IsWindowVisible(hwnd)),
                             int(u.GetWindowLongPtrW(hwnd, -20)),   # GWL_EXSTYLE
                             (r.left, r.top, r.right, r.bottom) if ok else (0, 0, 0, 0)))
                return True

            u.EnumWindows(visit, 0)
            cand = self._pick_ime_candidate(rows, main_rect, me)
            self._ime_cand_seen = bool(cand)
            return cand
        except Exception:
            return 0

    def _apply_topmost(self, on: bool) -> None:
        """把主窗放进 / 移出 topmost 带（设置页点一下立即生效，不用重开窗）。

        只改属性位：**开着**时「顶到同带最前面」仍交给 `_keep_on_top` 每 800ms 的那次
        `SetWindowPos`；关掉时一次 `HWND_NOTOPMOST` 就够，不需要反复顶。

        设置卡也跟着这个值（2026-11-27 反馈：设置页也要受保持置顶控制）：它是主窗的
        owned window（`transient`），不置顶时仍排在主窗上面，但别的应用能盖住它。
        设置卡开着时再 lift 一次卡 —— 开置顶那一瞬主窗可能先跳到卡上面。

        **已经开着的其它弹窗**也要一起翻面（`_follow_dialogs_topmost`）：它们各自的
        topmost 位只在创建时定过一次，不补这一下，关掉置顶后那张确认框还压在别的应用上面。
        """
        try:
            self.root.attributes("-topmost", bool(on))
            self._topmost_on = bool(on)
            if on and not getattr(self, "_settings", None):
                self.root.lift()
            if getattr(self, "_settings", None):
                try:
                    sw = self._settings["win"]
                    sw.attributes("-topmost", bool(on))
                    sw.lift()
                except Exception:
                    pass
            self._follow_dialogs_topmost(bool(on))
            if getattr(self, "_strip_active", False) and self._strip is not None:
                self._strip.set_topmost(bool(on))
            panel = getattr(self, "_panel", None)
            if panel is not None:
                # 垫板插在 Tk 窗后面，翻置顶时跟着翻（否则一块留给上面的窗看）
                panel.set_topmost(bool(on))
        except Exception as exc:
            print("apply topmost failed:", repr(exc), flush=True)

    def _raise_window(self) -> None:
        """把主窗叫到前面：**置顶开着才进 topmost 带**，关着就只 lift（不压别人）。

        「关窗后 / 隐身」重新显示、协议 `show`、引用选中文字后回主窗都走这里 ——
        以前三处各自写死 `attributes("-topmost", True)`，关掉置顶后会被重新焊回最前面。
        """
        if keep_on_top_enabled(self._settings_cached()):
            self._apply_topmost(True)
        else:
            try:
                self.root.lift()
                if getattr(self, "_panel_on", False) and self._panel is not None:
                    # 两窗折叠态：内容窗 lift 会把垫板落在后面，补一次贴回
                    self._panel.behind()
            except Exception:
                pass

    def _raise_once(self) -> None:
        """入口按钮点一下：把主窗顶到**普通窗口**的最前面，**不改**「保持置顶」开关。

        和 `_raise_window()` 分开：那个是"重新显示"用的，关着置顶时只 lift、不压别人；
        这个是用户明确点了入口，要把被别的窗口盖住的窗叫回来。

        关着置顶时 `lift()` 和 `SetWindowPos(HWND_TOP)` 都不够 —— 这个窗带
        `WS_EX_NOACTIVATE`，Windows 不让它越过前台窗口。实测可行的路是**临时翻一次
        topmost**：`HWND_TOPMOST` 把它抬到最前，紧接着 `HWND_NOTOPMOST` 退回普通带；
        两步都不激活、不抢焦点，结束时的 topmost 位是 false —— **开关本身没动**
        （`see-now.json` 的 keepOnTop 还是 false，看门狗下一拍也不会把它顶起来）。
        """
        if getattr(self, "_strip_active", False) and self._strip is not None:
            try:
                keep = keep_on_top_enabled(self._settings_cached())
                self._strip.set_topmost(True)
                self._strip.show(self._x, self._y, self._strip_state())
                if not keep:
                    # 和 Tk 那条一致：临时翻一次 topmost 抬到普通窗口最前，随后退回
                    self.root.after(160, lambda: self._strip and self._strip.set_topmost(False))
            except Exception:
                pass
            return
        if keep_on_top_enabled(self._settings_cached()):
            self._apply_topmost(True)
            return
        try:
            hwnd = int(self.root.winfo_id())
            u = ctypes.windll.user32
            top = u.GetAncestor(wintypes.HWND(hwnd), 2)      # GA_ROOT = 2
            if top:
                # 0x0001 = NOSIZE / 0x0002 = NOMOVE / 0x0010 = NOACTIVATE
                flags = 0x0001 | 0x0002 | 0x0010
                u.SetWindowPos(wintypes.HWND(top), wintypes.HWND(-1), 0, 0, 0, 0, flags)  # TOPMOST
                u.SetWindowPos(wintypes.HWND(top), wintypes.HWND(-2), 0, 0, 0, 0, flags)  # NOTOPMOST
        except Exception:
            pass
        try:
            self.root.lift()
        except Exception:
            pass
        try:
            self.root.lift()
        except Exception:
            pass
        if getattr(self, "_panel_on", False) and self._panel is not None:
            # 内容窗被临时翻顶抬到前面了，垫板要跟到它正后方
            try:
                self._panel.behind()
            except Exception:
                pass

    # ---- 协议 ----

    def _render_event(self, event) -> None:
        if not isinstance(event, dict):
            return
        if event.get("type") in ("message", "meta"):
            ev = dict(event)
            # 协议推来的消息没有 `sid`：按"当前绑定"记，否则会被主窗的会话过滤丢掉
            ev.setdefault("sid", getattr(self, "_bound_full", ""))
            msg = ChatFeed.parse(json.dumps(ev, ensure_ascii=False))
            if self.feed.add(msg):
                self._refresh_feed()
                if msg is not None and msg.get("role") == "assistant":
                    self._maybe_notify([msg])
        elif event.get("type") == "control":
            self._apply_control(event)

    def _apply_control(self, event) -> None:
        action = str(event.get("action") or "")
        value = event.get("value")
        try:
            if action == "rename" and str(value or "").strip():
                self.name = str(value).strip()[:24]
                self.root.title(self.name)
                write_config({"name": self.name})
                self._refresh_feed()
            elif action == "collapse" and not self._collapsed:
                self.toggle_collapse()
            elif action == "expand" and self._collapsed:
                self.toggle_collapse()
            elif action == "bench" and DEBUG_CTL:
                # 量"缩放掉帧"到底花在哪：几何构建 / 面板合成 / 整次 preview
                import time as _t
                pw, ph = self._geo.width, self._geo.height
                for (bw, bh) in ((480, 615), (700, 800), (900, 1000)):
                    t0 = _t.perf_counter()
                    g = Geometry.for_size(bw, bh, pad=self._pad)
                    t1 = _t.perf_counter()
                    old = self._geo
                    self._geo = g
                    self._plain_frame()
                    t3 = _t.perf_counter()
                    self._geo = old
                    self._preview_size = (0, 0)
                    self._preview_resize(bw, bh)
                    t4 = _t.perf_counter()
                    print(f"[bench] {bw}x{bh} geo={(t1-t0)*1000:.1f}ms "
                          f"frame={(t3-t1)*1000:.1f}ms "
                          f"preview_resize={(t4-t3)*1000:.1f}ms", flush=True)
                # 复原：preview 会把 canvas/toplevel 撑到最后一档，必须自己收回来
                self._preview_size = (0, 0)
                self._rebuild(pw, ph)
                self.canvas.config(width=pw, height=ph)
                self._place_now(pw, ph)
                self.root.update_idletasks()
            elif action == "simrelease" and DEBUG_CTL:
                # 复现"松手"：窗口先摆到目标尺寸（拖手时就是这样），再走真实 _release。
                # 用来量松手后到底卡在哪一步，不用手动拖。
                import types
                tw, th = int(value[0]), int(value[1])
                self._resize = ("se", 0, 0, self._x, self._y, tw, th)
                self._resize_target = (tw, th, self._x, self._y)
                self._preview_size = (0, 0)
                self.root.geometry(f"{tw}x{th}+{self._x}+{self._y}")
                self.root.update_idletasks()
                self._release(types.SimpleNamespace(x=10, y=10,
                                                   x_root=self._x + 10,
                                                   y_root=self._y + 10))
            elif action == "notif" and DEBUG_CTL:
                # 调试（要 DSH_SEE_DEBUG=1）：造一条假新消息灌进收起态气泡，
                # 用来量「封顶高度 / 气泡内滚动」，不写 chat.jsonl。
                # value = {"chars": 5000, "img": "C:\\...\\x.png"}
                v = value if isinstance(value, dict) else {}
                chars = max(0, int(v.get("chars", 300)))
                img = str(v.get("img") or "")
                if not self._collapsed:
                    self.toggle_collapse()
                body = (("很长的正文用来把气泡撑高，看它会不会顶出屏幕，能不能滚到底。"
                         * (chars // 25 + 1))[:chars] if chars else "")
                if img:
                    body = (body + "\n\n![图片](" + img + ")").strip()
                self._show_notification({"role": "assistant", "text": body,
                                         "at": f"{time.time():.3f}"})
                _n = self._notif or {}
                print(f"[notif] chars={chars} img={bool(img)} "
                      f"h={_n.get('h', 0)} inner={_n.get('inner_h', 0)} "
                      f"view={_n.get('view_h', 0)} ls={_n.get('ls', 0)} "
                      f"cap={self._notif_cap()} saved_h={self._saved_h}",
                      flush=True)
            elif action == "dump" and DEBUG_CTL:
                # 调试：把画布上真有的 item 数/类型/包围盒打出来（截图看不到窗时用）
                items = self.canvas.find_all()
                print(f"[dump] items={len(items)} collapsed={self._collapsed} "
                      f"geo={self._geo.width}x{self._geo.height} "
                      f"notif={bool(self._notif)} "
                      f"canvas={self.canvas.winfo_width()}x{self.canvas.winfo_height()} "
                      f"root={self.root.winfo_width()}x{self.root.winfo_height()} "
                      f"mapped={self.canvas.winfo_ismapped()} "
                      f"bgitem={self._bg is not None}", flush=True)
                for i in items[:14]:
                    try:
                        print("   ", self.canvas.type(i), self.canvas.bbox(i),
                              self.canvas.itemcget(i, "tags"), flush=True)
                    except Exception as exc:
                        print("    err", exc, flush=True)
            elif action in ("settings", "bindbar", "resize") and DEBUG_CTL:
                # 调试入口（要 DSH_SEE_DEBUG=1）：-transparentcolor 窗收不到 SendInput，
                # PostMessage 也进不了 Tk 的绑定，只能靠协议触发；同时挡住"重启时把
                # 上一轮调试事件重放一遍"——否则窗会自己开一下、变大一次。
                # 2026-12-06：「关联变更」展开条没了，`bindbar` 这个动作改成开合设置卡（旧名留着）。
                if action in ("settings", "bindbar"):
                    if getattr(self, "_settings", None):
                        self._close_settings()
                    else:
                        self._open_settings()
                else:
                    rw, rh = int(value[0]), int(value[1])
                    self._pad = 0
                    self._sync_pos()
                    self._rebuild(rw, rh)
                    self._place_now(rw, rh)
                    self.root.update_idletasks()
                    if not self._collapsed:
                        self._saved_h = max(MIN_H, rh)
                    self._save_geometry()
                    print(f"[trace] resize {rw}x{rh} "
                          f"root={self.root.winfo_width()}x{self.root.winfo_height()}",
                          flush=True)
            elif action == "history" and DEBUG_CTL:
                # 调试入口：协议里发 `{"action":"history"}` 打开选会话页；
                # `"value":"session-xxxx"` 直接看那个会话。透明窗没法自动化点击。
                self._open_history(value if isinstance(value, str) and value.strip() else None)
            elif action == "hide":
                self._hidden = True
                write_config({"hidden": True})
                self.root.withdraw()
            elif action == "show":
                self._hidden = False
                write_config({"hidden": False})
                self.root.deiconify()
                self._raise_window()
        except Exception as exc:
            # 静默失败查起来太贵（2026-11-06 调试 resize 时整条命令被吞）
            print("control failed:", action, repr(exc), flush=True)

    def _drain_protocol(self) -> list:
        if self._protocol is None:
            return []
        try:
            return self._protocol.read_events()
        except Exception:
            return []

    def _replay_protocol(self) -> None:
        """开场：把 `window-events.jsonl` 里已有的行**全部跳过**，只从当前末尾往后读。

        以前这里想"回放最后 60 条"，但 `read_events()` 的偏移从来没被初始化，
        第一次 `_drain_protocol` 仍然从头读 —— 上一轮调试留下的 `bench` / `simrelease`
        会在启动时整个执行一遍（2026-11-06 实测：窗口自己从 520x758 变成 820x920）。
        消息也不在这儿补：它们都在 `chat.jsonl` 里，`ChatFeed` 会读。
        """
        if self._protocol is None:
            return
        try:
            self._protocol.reset_events(0)
        except Exception:
            pass

    # ---- 聊天轮询 ----

    # ---- 回合状态 / 投递回执（2026-11-06 用户要求 ①③） ----

    def _load_turn_states(self) -> bool:
        """重读 `turn-state.json`（插件写的）。返回"变了没有"。"""
        try:
            st = TURN_STATE_FILE.stat()
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if key == self._turn_key:
            return False
        self._turn_key = key
        try:
            data = json.loads(TURN_STATE_FILE.read_text(encoding="utf-8"))
            self._turn_states = data if isinstance(data, dict) else {}
        except Exception:
            self._turn_states = {}
        return True

    def _turn_info(self, sid: str):
        if not sid:
            return None
        info = self._turn_states.get(sid)
        return info if isinstance(info, dict) else None

    @staticmethod
    def _dur_label(ms) -> str:
        try:
            sec = max(0, int(round(float(ms) / 1000.0)))
        except Exception:
            return ""
        h, rest = divmod(sec, 3600)
        m, s = divmod(rest, 60)
        if h:
            return f"{h} 小时 {m} 分"
        if m:
            return f"{m} 分 {s} 秒"
        return f"{s} 秒"

    def _status_info(self, sid: str):
        """最新气泡下面那行状态的 {text, tone}；没状态（插件没写过 / 老会话）返回 None。

        tone 决定前面的小图标和颜色（2026-12-17 用户要求：文字前加小图标，常态保持灰，
        值得关注的状态才上色；图标形状做第二重区分，不依赖颜色）。
        """
        self._load_turn_states()      # stat 一下，变了才重读
        info = self._turn_info(sid)
        if not info:
            return None
        state = str(info.get("state") or "")
        if state == "running":
            return {"text": "运行中", "tone": "running"}
        if state == "completed":
            started, ended = info.get("startedAt"), info.get("endedAt")
            try:
                if started and ended and float(ended) >= float(started):
                    return {"text": f"已完成，用时 {self._dur_label(float(ended) - float(started))}",
                            "tone": "completed"}
            except Exception:
                pass
            return {"text": "已完成", "tone": "completed"}
        if state == "error":
            return {"text": "出错", "tone": "error"}
        if state == "stopped":
            reason = str(info.get("reason") or "")
            if reason == "max-tokens":
                return {"text": "已停止（超出长度）", "tone": "stopped"}
            if reason == "blocked":
                return {"text": "已阻止", "tone": "blocked"}
            if reason == "forked":
                return {"text": "已分叉", "tone": "forked"}
            return {"text": "已停止", "tone": "stopped"}
        return None

    def _status_text(self, sid: str) -> str:
        info = self._status_info(sid)
        return info["text"] if info else ""

    def _paint_status(self, canvas, text_layer, cx, cy, entry, tags) -> None:
        """画一行状态：小图标 + 文字，整组在 cx 处居中。

        颜色固定（`adapt=False`）：状态色不许被 `TextLayer.adapt()` 按背景翻回黑/白。
        主窗和回顾窗共用这一个入口，避免两处画法漂移。
        """
        tone = str(entry.get("tone") or "completed")
        color = self.STATUS_COLORS.get(tone, self.STATUS_COLORS["completed"])
        label = str(entry.get("text") or "")
        font = self.fonts.get(10)
        tw = font.measure(label)
        ls = font.metrics("linespace")
        s = float(max(9, round(ls * 0.62)))
        gap = float(max(4, round(s * 0.45)))
        left = cx - (s + gap + tw) / 2.0
        try:
            self._status_icon(canvas, tone, left + s / 2.0, cy, color, tags, s)
        except Exception:
            pass
        text_layer.draw(left + s + gap, cy, label, anchor="w", fill=color, size=10,
                        tags=tags, adapt=False, per_char=False)

    def _status_icon(self, canvas, tone, cx, cy, color, tags, s) -> None:
        """状态图标（Canvas 线条/图形，不依赖字体）。

        running ▶ / completed ✓ / error ✕ / stopped ■ / blocked ⊘ / forked 分叉。
        分叉照 DSH「在新对话中分支」那枚图标：一条主干分成上下两叉，分支末端是空心小圆
        （2026-12-17 用户要求）。
        """
        if tone == "running":
            canvas.create_polygon(cx - s * 0.28, cy - s * 0.45, cx + s * 0.45, cy,
                                  cx - s * 0.28, cy + s * 0.45,
                                  fill=color, outline="", tags=tags)
            return
        w = max(1.6, round(s * 0.16))
        if tone == "completed":
            canvas.create_line(cx - s * 0.42, cy + s * 0.02, cx - s * 0.1, cy + s * 0.35,
                               cx + s * 0.46, cy - s * 0.38, fill=color, width=w,
                               capstyle="round", joinstyle="round", tags=tags)
        elif tone == "error":
            k = s * 0.36
            canvas.create_line(cx - k, cy - k, cx + k, cy + k, fill=color, width=w,
                               capstyle="round", tags=tags)
            canvas.create_line(cx + k, cy - k, cx - k, cy + k, fill=color, width=w,
                               capstyle="round", tags=tags)
        elif tone == "stopped":
            k = s * 0.34
            canvas.create_rectangle(cx - k, cy - k, cx + k, cy + k, fill=color,
                                    outline="", tags=tags)
        elif tone == "blocked":
            r = s * 0.43
            canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=color, width=w,
                               tags=tags)
            k = r * 0.68
            canvas.create_line(cx - k, cy + k, cx + k, cy - k, fill=color, width=w,
                               capstyle="round", tags=tags)
        elif tone == "forked":
            # 主干从左边进来，到岔口分上下两叉；末端空心圆（和 DSH 的分叉按钮同款）
            r = max(1.5, s * 0.18)
            jx = cx - s * 0.05
            ex = cx + s * 0.3
            ey = s * 0.3
            canvas.create_line(cx - s * 0.48, cy, jx, cy, fill=color, width=w,
                               capstyle="round", tags=tags)
            canvas.create_line(jx, cy, ex, cy - ey, fill=color, width=w,
                               capstyle="round", tags=tags)
            canvas.create_line(jx, cy, ex, cy + ey, fill=color, width=w,
                               capstyle="round", tags=tags)
            canvas.create_oval(ex - r, cy - ey - r, ex + r, cy - ey + r,
                               outline=color, width=w, tags=tags)
            canvas.create_oval(ex - r, cy + ey - r, ex + r, cy + ey + r,
                               outline=color, width=w, tags=tags)

    def _load_delivered(self) -> bool:
        """重读 `delivered.jsonl`：`state` + `reason`（旧 `{at, ok}` 行兼容）。

        缓存仍按 (mtime_ns, size)。`self._delivered[key] = (state, reason)`；
        坏行跳过、同 `at` 后写覆盖先写（按文件顺序）。
        """
        try:
            st = DELIVERED_FILE.stat()
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if key == self._delivered_key:
            return False
        self._delivered_key = key
        try:
            lines = DELIVERED_FILE.read_text(encoding="utf-8").splitlines()[-4000:]
            out = _parse_delivered_lines(lines)
        except Exception:
            out = {}
        self._delivered = out
        return True

    # 多久之后不能再叫「发送中」。
    #
    # 回执是**事后**才写的（循环 / relay / 阻塞等待三个消费者各写一条）。只要有一条
    # 漏写，那颗胶囊就永远是橙的 —— 用户明明已经看到回复了，气泡还挂着「发送中」，
    # 显示的是假信息（2026-11-08 实报「图2」；根因是阻塞等待那条路没写回执，已修）。
    # 这里加一条兜底：超过两分钟还没回执，说的就不是"正在发"，而是「结果待核」。
    SEND_STALE_SEC = 120.0

    def _send_view(self, at) -> dict:
        """回执视图（state / label / color / reason / tip）：三态 + 发送中/超时回退。"""
        return _delivery_send_view(self._delivered.get(str(at or "")), at, time.time(),
                                   self.SEND_STALE_SEC)

    def _send_state(self, at) -> tuple[str, str]:
        """(文字, 颜色)：橙=发送中、绿=已送达、红=发送失败、灰蓝=结果待核。"""
        view = self._send_view(at)
        return view["label"], view["color"]

    def _draw_send_state(self, e, stamp_y) -> None:
        """③ 用户气泡时间戳左边那枚小胶囊（深底圆角 + 彩点 + 彩字）。

        不参与排版：它画在时间戳那一行里，高度/宽度都不改条目尺寸，
        所以回执变化时只要 `_redraw_bubbles()` 就够，不用重排。
        仅 `failed` / `unknown` 且带 `reason` 时整枚胶囊可点（弹提示卡）。
        """
        # 主窗镜像来的用户消息不是从本窗发的：没有投递状态这回事
        if str((e.get("msg") or {}).get("origin") or "") == "dsh":
            return
        key = str(e.get("key") or "")
        view = self._send_view(e.get("key"))
        label, col = view["label"], view["color"]
        f9 = self.fonts.get(9)
        stamp_w = f9.measure(e.get("stamp") or "")
        x1 = e["stamp_tx"] - stamp_w - 10
        # 胶囊高度 / info 圆标都按 9pt 字体的实际行高走：96dpi 下 16px 胶囊 + 12px 圆标，
        # 144dpi 下 22px 胶囊 + 18px 圆标（固定 12px 在高 DPI 下会显得像小杂点）。
        try:
            stamp_ls = float(f9.metrics("linespace"))
        except Exception:
            stamp_ls = 24.0
        cap_h = max(16.0, min(24.0, stamp_ls - 2.0))
        cy = stamp_y + stamp_ls / 2.0
        y0, y1 = cy - cap_h / 2.0, cy + cap_h / 2.0
        icon_d = max(12.0, min(18.0, cap_h - 4.0)) if view["tip"] else 0.0
        icon_margin = 5.0
        # 胶囊内布局：左点 x0+8..14，文字 x0+20；右侧 icon 占 margin+直径，和文字留 6px
        extra = (icon_margin + icon_d - 2.0) if view["tip"] else 0.0
        x0 = x1 - (f9.measure(label) + 28 + extra)
        try:
            self.canvas.create_polygon(self._rounded_points(x0, y0, x1, y1, 8, 4),
                                       fill="#0f1612", outline="#243029",
                                       smooth=True, tags=("bubbles", "sendstate"))
            self.canvas.create_oval(x0 + 8, cy - 3, x0 + 14, cy + 3, fill=col,
                                    outline="", tags=("bubbles", "sendstate"))
            self.text.draw(x0 + 20, cy, label, anchor="w", fill=col, size=9,
                           tags=("bubbles", "sendstate"))
            if view["tip"]:
                # 可点提示：info 圆标随 DPI/行高缩放（144dpi = 18px）。圆内符号按状态区分：
                # 失败 = 圆圈叹号，待核 = 圆圈问号，颜色沿用状态色。
                ir = icon_d / 2.0
                ix = x1 - icon_margin - ir
                ring_w = max(1.0, round(icon_d / 10.0, 1))
                glyph = _DELIVERY_TIP_GLYPH.get(view["state"], "?")
                glyph_px = max(9, int(round(icon_d * 0.72)))
                self.canvas.create_oval(ix - ir, cy - ir, ix + ir, cy + ir,
                                        outline=col, width=ring_w,
                                        tags=("bubbles", "sendstate"))
                # 圆内用像素字号（负 size），不随 DPI 再放大，始终落在圆环内
                self.canvas.create_text(ix, cy, text=glyph, fill=col,
                                        font=self.fonts.spec(-glyph_px, True),
                                        anchor="center",
                                        tags=("bubbles", "sendstate"))
                rect = (x0, y0, x1, y1)
                self._send_rects[key] = rect
                self._hits.add("sendstate", rect, key)
        except Exception:
            pass

    def _hide_delivery_tip(self) -> None:
        """收掉回执原因提示卡（临时层：只删自己的 tag，不动气泡排版）。

        `DSH_SEE_PIN_TIP` 调试钉住期间不退场：自动化截图时窗口可能失焦 / 被重绘，
        否则抓到的图会时有时无（2026-12-24 实测）。
        """
        pin = getattr(self, "_delivery_tip_pin", "")
        if pin and getattr(self, "_delivery_tip", None) == pin:
            return
        self._delivery_tip = None
        c = getattr(self, "canvas", None)
        if c is not None:
            try:
                c.delete("deliverytip")
            except Exception:
                pass

    def _toggle_delivery_tip(self, key) -> None:
        """点投递胶囊：同一枚再点关闭，点另一枚切换。"""
        key = str(key or "")
        if not key:
            return
        if getattr(self, "_delivery_tip", None) == key:
            self._hide_delivery_tip()
            return
        rect = (getattr(self, "_send_rects", None) or {}).get(key)
        if not rect:
            return
        self._delivery_tip = key
        self._draw_delivery_tip(key, rect)

    def _draw_delivery_tip(self, key, rect) -> None:
        """画提示卡：按可见气泡的重叠面积选位置（纯函数 `choose_tip_position`）——
        左侧、上方三对齐、下方三对齐、左侧留白列，取挡正文最少者并带指向胶囊的三角 /
        细线。两行以内：状态 + 按语义折行的短原因。

        临时 Canvas 层（tag `deliverytip`），不参与气泡排版 / 滚动高度。
        只给 `failed` / `unknown` 且带原因的回执画；其它状态不画。
        """
        c = self.canvas
        try:
            c.delete("deliverytip")
        except Exception:
            return
        view = self._send_view(key)
        if not view["tip"]:
            self._delivery_tip = None
            return
        reason_line = _delivery_reason_text(view["reason"])
        if not reason_line:
            self._delivery_tip = None
            return
        try:
            f_label = self.fonts.get(10, True)
            f_reason = self.fonts.get(9)
            measure_reason = f_reason.measure
        except Exception:
            return

        ax0, ay0, ax1, ay1 = rect
        geo_w = int(getattr(self._geo, "width", 0) or 0) or 480
        pad_x, pad_y, title_gap = 12.0, 12.0, 5.0
        # 行高必须按实际字体度量取（高 DPI 下 10pt 的行高明显大于 18px，写死会两行叠字）
        try:
            label_h = max(18.0, float(f_label.metrics("linespace")))
        except Exception:
            label_h = 18.0
        try:
            reason_h = max(16.0, float(f_reason.metrics("linespace")))
        except Exception:
            reason_h = 16.0
        dot_w, dot_gap = 7.0, 6.0
        # 原因优先保留完整语义：最多两行（按实际字宽折行），再长才截断加省略号
        max_text_w = max(96.0, min(190.0, geo_w - 40.0 - 2 * pad_x))
        try:
            reason_lines = _delivery_wrap_lines(reason_line, measure_reason, max_text_w, 2) or [reason_line]
        except Exception:
            reason_lines = [reason_line]
        try:
            label_w = float(f_label.measure(view["label"]))
        except Exception:
            label_w = 0.0
        try:
            reason_w = max(float(measure_reason(t)) for t in reason_lines)
        except Exception:
            reason_w = 0.0
        card_w = max(dot_w + dot_gap + label_w, reason_w) + 2 * pad_x
        card_h = 2 * pad_y + label_h + title_gap + len(reason_lines) * reason_h
        fill = _DELIVERY_TIP_FILL.get(view["state"], _DELIVERY_TIP_FALLBACK_FILL)
        edge = _DELIVERY_TIP_EDGE.get(view["state"], _DELIVERY_TIP_FALLBACK_EDGE)
        view_top, view_bottom = getattr(self, "_view", (0, 0))
        if not view_bottom:
            view_bottom = int(getattr(self._geo, "height", 0) or 0) or 400

        # 按可见气泡的重叠面积选位置（2026-12-24 晚再改）：固定「左置」会同时盖住上下两条
        # 消息，改成避让正文：左侧、上方三对齐、下方三对齐、左侧留白列，取挡得最少者。
        try:
            bubble_items = self._hits.entries("bubble")
        except Exception:
            bubble_items = []
        bubbles = [r for r, _e in bubble_items]
        primary = None
        for r, ent in bubble_items:
            if isinstance(ent, dict) and str(ent.get("key") or "") == str(key):
                primary = r
                break
        bounds = (8.0, float(view_top) + 4.0, float(geo_w) - 8.0, float(view_bottom) - 4.0)
        try:
            pos = _delivery_choose_tip(card_w, card_h, (ax0, ay0, ax1, ay1),
                                       bounds, bubbles, primary)
        except Exception as exc:
            print("deliverytip choose failed:", repr(exc), flush=True)
            pos = None
        if os.environ.get("DSH_SEE_TIP_DEBUG"):
            print(f"[tip] key={key} cap={(ax0, ay0, ax1, ay1)} card=({card_w:.1f},{card_h:.1f}) "
                  f"pos={pos} primary={primary}", flush=True)
        if pos is None:
            x0 = max(8.0, min(float(ax0), float(geo_w) - 8.0 - card_w))
            y0 = float(ay0) - 6.0 - card_h
            if y0 < float(view_top) + 4.0:
                y0 = float(ay1) + 6.0
            y0 = max(float(view_top) + 4.0, min(y0, float(view_bottom) - 4.0 - card_h))
            pos = {"x0": x0, "y0": y0, "x1": x0 + card_w, "y1": y0 + card_h,
                   "pointer": "down", "connector": False}
        x0, y0, x1, y1 = pos["x0"], pos["y0"], pos["x1"], pos["y1"]
        pointer = pos.get("pointer") or "down"
        cap_cx = (float(ax0) + float(ax1)) / 2.0
        cap_cy = (float(ay0) + float(ay1)) / 2.0
        try:
            c.create_polygon(self._rounded_points(x0, y0, x1, y1, 10, 4),
                             fill=fill, outline=edge, smooth=True,
                             tags=("deliverytip",))
            if pointer == "right":
                py = max(y0 + 8.0, min(cap_cy, y1 - 8.0))
                c.create_polygon((x1 - 0.5, py - 6.0, x1 - 0.5, py + 6.0,
                                  x1 + 7.0, py),
                                 fill=fill, outline=edge, tags=("deliverytip",))
                if pos.get("connector"):
                    # dock_left：离胶囊较远，用细线从三角尖连到胶囊左边
                    c.create_line(x1 + 7.0, py, max(x1 + 7.0, float(ax0) - 2.0), cap_cy,
                                  fill=edge, width=1, tags=("deliverytip",))
            elif pointer == "down":
                px = max(x0 + 10.0, min(cap_cx, x1 - 10.0))
                c.create_polygon((px - 6.0, y1 - 0.5, px + 6.0, y1 - 0.5,
                                  px, y1 + 7.0),
                                 fill=fill, outline=edge, tags=("deliverytip",))
            elif pointer == "up":
                px = max(x0 + 10.0, min(cap_cx, x1 - 10.0))
                c.create_polygon((px - 6.0, y0 + 0.5, px + 6.0, y0 + 0.5,
                                  px, y0 - 7.0),
                                 fill=fill, outline=edge, tags=("deliverytip",))
            elif pointer == "left":
                py = max(y0 + 8.0, min(cap_cy, y1 - 8.0))
                c.create_polygon((x0 + 0.5, py - 6.0, x0 + 0.5, py + 6.0,
                                  x0 - 7.0, py),
                                 fill=fill, outline=edge, tags=("deliverytip",))
            ly = y0 + pad_y + label_h / 2.0
            c.create_oval(x0 + pad_x, ly - 3.0, x0 + pad_x + dot_w, ly + 3.0,
                          fill=view["color"], outline="", tags=("deliverytip",))
            self.text.draw(x0 + pad_x + dot_w + dot_gap, ly, view["label"], anchor="w",
                           fill=view["color"], size=10, bold=True, tags=("deliverytip",),
                           adapt=False, per_char=False)
            for i, line in enumerate(reason_lines):
                ry = (y0 + pad_y + label_h + title_gap + reason_h / 2.0
                      + i * reason_h)
                self.text.draw(x0 + pad_x, ry, line, anchor="w", fill="#dfe9f6",
                               size=9, tags=("deliverytip",), adapt=False, per_char=False)
            c.tag_raise("deliverytip")
        except Exception as exc:
            print("deliverytip draw failed:", repr(exc), flush=True)

    # ---- 感官状态：标题栏分割线下面那行固定小字（2026-11-06 用户要求） ----

    FOCUS_STALE_SEC = 10.0
    # 四态（2026-11-09 用户要求：视觉 / 听觉两个轴分开亮，再细出「仅开启视觉」）。
    # 插件只写 `state`（live/listen/off）+ `audio`（bool），四态由这两个量组合出来。
    FOCUS_LIVE = "#3ddc84"      # 视觉 + 听觉：两轴都开
    FOCUS_VISION = "#ffa63d"    # 仅开启视觉（橙）
    FOCUS_AUDIO = "#4da3ff"     # 仅开启听觉（蓝）
    FOCUS_OFF = "#8e9db2"       # 未启用感官聚焦（灰）
    # 标题栏那颗点外圈的描边：同色压暗一档，亮在玻璃上不糊
    FOCUS_EDGE = {FOCUS_LIVE: "#2b6b45", FOCUS_VISION: "#8a4f18",
                  FOCUS_AUDIO: "#2b4d73", FOCUS_OFF: "#4a5563"}

    # ---- 最新气泡下面那行状态（图标 + 文字）：值得关注的状态才上色 ----
    # 常态（已完成 / 已分叉）保持原来的灰；运行中 / 出错 / 已停止 / 已阻止才上色。
    STATUS_COLORS = {
        "running": FOCUS_AUDIO,      # 进行中：蓝
        "completed": "#7f8b9c",      # 常态：灰
        "error": "#ff6b6b",          # 出错：红
        "stopped": FOCUS_VISION,     # 已停止 / 超出长度：橙
        "blocked": "#ff8a5c",        # 已阻止：橙红
        "forked": "#7f8b9c",         # 已分叉：灰
    }

    def _focus_info(self) -> tuple[str, str]:
        """(文字, 颜色)。插件写的 `focus.json` 超过几秒没更新就按「未启用」处理 ——
        DSH 关掉 / 插件卸掉之后不能一直亮着绿灯。

        四态，按「视觉开没开 / 耳朵开没开」两轴判定：
          视觉 + 听觉 → 绿「实时视觉 + 听觉」
          只有视觉    → 橙「仅开启视觉」
          只有听觉    → 蓝「仅开启听觉」（原「暂时仅监听」，2026-11-09 改名）
          都没开      → 灰「未启用感官聚焦」
        两轴各自只看自己的证据：视觉 = `state == "live"`，听觉 = `audio` 为真。
        **不拿 `state == "listen"` 当耳朵开着**（2026-11-09 实测踩过：切「只听」那一下
        回环设备没打开，state 仍是 listen，灯照蓝 = 骗人）。
        """
        try:
            st = FOCUS_FILE.stat()
            key, fresh = (st.st_mtime_ns, st.st_size), (time.time() - st.st_mtime) <= self.FOCUS_STALE_SEC
        except OSError:
            key, fresh = None, False
        if key != getattr(self, "_focus_key", None):
            self._focus_key = key
            try:
                self._focus_raw = json.loads(FOCUS_FILE.read_text(encoding="utf-8")) if key else {}
            except Exception:
                self._focus_raw = {}
        raw = self._focus_raw if fresh else {}
        state = str((raw or {}).get("state") or "off")
        audio = bool((raw or {}).get("audio"))
        if state == "live":
            if audio:
                return ("实时视觉 + 听觉", self.FOCUS_LIVE)
            return ("仅开启视觉", self.FOCUS_VISION)
        # 蓝色只看 `audio`，**不看 `state == "listen"`**：2026-11-09 实测切「只听」时
        # 耳朵起不来（回环设备没打开），可 state 仍是 listen —— 灯照蓝就是骗人。
        # 转写短暂 `paused` 时 audio 会假一会儿，那时显示灰也算实话（确实没在收东西）。
        if audio:
            return ("仅开启听觉", self.FOCUS_AUDIO)
        return ("未启用感官聚焦", self.FOCUS_OFF)

    def _draw_focus_line(self) -> None:
        """固定居中画在「标题栏分割线(78+pad)」与「消息视口顶(104+pad)」之间。

        刻意**不进** `_feed_entries`：它不属于内容流，滚动、翻页、新消息都不该动它。
        """
        c = self.canvas
        try:
            c.delete("focusline")
        except Exception:
            pass
        label, col = self._focus_info()
        self._focus_label = label
        if getattr(self, "_collapsed", False) or getattr(self, "_hidden", False):
            return
        w = self._geo.width
        pad = getattr(self, "_pad", 0)
        # 字号跟【历史记录】胶囊同级（11）；这条带子只有 26px 高，上下各留 3px
        cy = 91 + pad
        try:
            f11 = self.fonts.get(11)
            tw = f11.measure(label)
            dot = 8
            x0 = (w - (tw + dot + 8)) / 2
            c.create_oval(x0, cy - dot / 2, x0 + dot, cy + dot / 2, fill=col, outline="",
                          tags=("focusline",))
            self.text.draw(x0 + dot + 6, cy, label, anchor="w", fill=col, size=11,
                           tags=("focusline",))
            c.tag_raise("focusline")
        except Exception:
            pass
        # **这行和标题栏那颗点是同一个 `_focus_info()`**：谁画了这行，谁就把点一起刷新。
        # 不绑在一起就会出现「点还是橙色、这行已经灰了」——
        # 根因是 `_layout()` 也会调 `_draw_focus_line()`，它把 `_focus_label` 更新成新值，
        # 于是 `_poll_chat` 里那句「标签变了才重画」永远判 false，标题栏再也不刷新
        # （2026-11-16 用户实报，抓图确认点 #ffa63d / 字 #8e9db2）。
        try:
            self._refresh_header()
        except Exception:
            pass

    def _poll_strip_chat(self) -> None:
        """折叠条可见时的 250ms 轮询：只收消息/协议，不重排 Tk 画布。"""
        try:
            events = self._drain_protocol()
            for event in events:
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "control":
                    self._apply_control(event)
                    continue
                if event.get("type") not in ("message", "meta"):
                    continue
                ev = dict(event)
                ev.setdefault("sid", getattr(self, "_bound_full", ""))
                msg = ChatFeed.parse(json.dumps(ev, ensure_ascii=False))
                if self.feed.add(msg) and msg is not None:
                    if str(msg.get("role") or "") == "assistant":
                        self._strip_unread = True
            n0 = len(self.feed.messages)
            if self.feed.poll():
                new = self.feed.messages[n0:]
                if any(str(m.get("role") or "") == "assistant" for m in new):
                    self._strip_unread = True
            self._strip_sync()
        except Exception as exc:
            import traceback
            print("strip poll error", exc, flush=True)
            print(traceback.format_exc(), flush=True)
        if not self._stop.is_set():
            self.root.after(250, self._poll_chat)

    def _poll_chat(self) -> None:
        try:
            self._sync_visible()
            if getattr(self, "_strip_active", False):
                self._poll_strip_chat()
                return
            for event in self._drain_protocol():
                self._render_event(event)
            if self._mic_proc is not None and self._mic_proc.poll() is not None:
                # **不要在这里直接清场**（issue #66）：这个轮询每 250ms 跑一遍，
                # 清了之后没人知道子进程是"用户停的"还是"它自己崩的"，
                # 崩溃原因就算写进 status 也会在 250ms 内被抹掉。
                self._on_mic_exit()
            n0 = len(self.feed.messages)
            if self.feed.poll():
                new = self.feed.messages[n0:]
                # 检查结果回来了（一条 notice）→ 把按钮恢复亮度
                if getattr(self, "_check_pending_at", 0) and any(
                        str(m.get("role") or "") == "notice"
                        and int(m.get("at") or 0) >= self._check_pending_at
                        for m in new):
                    self._check_pending_at = 0
                    self._settings_check_dim(False)
                # 不在底部时来了新消息 → 亮「回到最新」（2026-11-06 用户要求 ②）
                if (new and self._expanded is None
                        and not getattr(self, "_collapsed", False)
                        and not getattr(self, "_follow_bottom", True)):
                    self._new_below = True
                self._refresh_feed()
                self._maybe_notify(new)
            # 回合状态变了：重排（状态行是内容的一部分，会跟着滚）
            if self._load_turn_states():
                self._refresh_feed()
            # 投递回执变了：只重画气泡（时间戳左边那枚胶囊，不影响排版）
            if self._load_delivered():
                self._redraw_bubbles()
            # 感官状态行 + 标题栏那颗点：状态变了才重画（含"文件过期→灰"这种随时间切换）
            if self._focus_info()[0] != getattr(self, "_focus_label", None):
                self._draw_focus_line()
                self._refresh_header()
            self._feed_watchdog()
        except Exception as exc:
            import traceback
            print("chat poll error", exc, flush=True)
            print(traceback.format_exc(), flush=True)
        if not self._stop.is_set():
            self.root.after(250, self._poll_chat)

    def _feed_watchdog(self) -> None:
        """自愈：聊天流空了、但文件里确实有本会话的行 → 强制重读。

        2026-11-08 实报：换绑后主窗一直空白，头栏的短 id 却是对的。根因没抓到
        （feed 的增量游标停在了"读得到字节、但一行都没收下"的位置），但这种情况
        用一个便宜的自检就能兜住：每 5 秒看一眼，空 + 文件里有本会话的行 → reload。
        正常时（messages 非空）这一步不读盘，开销就是一次 len()。
        """
        now = time.time()
        if now - getattr(self, "_wd_at", 0.0) < 5.0:
            return
        self._wd_at = now
        if self.feed.messages:
            return
        sid = self.feed.sid
        try:
            size = CHAT_FILE.stat().st_size
        except OSError:
            return
        if size <= 0:
            return
        try:
            with open(CHAT_FILE, "r", encoding="utf-8") as f:
                tail = f.readlines()[-400:]
        except Exception:
            return
        for line in tail:
            m = ChatFeed.parse(line)
            if not m:
                continue
            if m.get("role") == "meta" or (sid and m.get("sid") == sid):
                print(f"[feed] watchdog reload sid={sid[:20]} size={size} "
                      f"oldpos={self.feed._pos}", flush=True)
                self.feed.reload()
                self._refresh_feed()
                return

    def _sync_visible(self) -> None:
        try:
            st = CONFIG.stat()
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if key == self._cfg_key:
            return
        self._cfg_key = key
        cfg = read_config()
        want = bool(cfg.get("hidden"))
        # 入口按钮点一下：宿主写一个新的 raiseAt，这里只认比上次新的值。
        # 和 hidden 分开处理 —— 它**不改**「保持置顶」，只是这一次叫到前面。
        try:
            raise_at = int(cfg.get("raiseAt") or 0)
        except (TypeError, ValueError):
            raise_at = 0
        raise_req = bool(raise_at and raise_at != self._last_raise_at)
        if raise_req:
            self._last_raise_at = raise_at
        if getattr(self, "_strip_active", False):
            if want != self._hidden:
                self._hidden = want
                try:
                    if self._strip is not None:
                        if want:
                            self._strip.hide()
                        else:
                            self._strip.show(self._x, self._y, self._strip_state())
                except Exception as exc:
                    print("strip visible sync failed:", repr(exc), flush=True)
            elif raise_req and not want and self._strip is not None:
                try:
                    self._strip.show(self._x, self._y, self._strip_state())
                except Exception:
                    pass
            return
        if want == self._hidden:
            if raise_req and not want:
                self._raise_once()
            return
        self._hidden = want
        try:
            if want:
                self._panel_hide()
                self.root.withdraw()
            else:
                self.root.deiconify()
                if self._collapsed and self._two_window_enabled():
                    # 藏起来时垫板跟着藏了；重新显示要把玻璃补回来（Tk 这边只留 KEY）
                    self._panel_show(self._x, self._y)
                self._raise_window()
                # 藏起来期间 `_draw_focus_line()` 是早退的（只记标签、不画），
                # 重新显示时那一行和标题栏的点都得补画一次，否则重新出现的第一屏
                # 会是"旧状态"（2026-11-16 与"点/字不同色"同一批修的）。
                self._draw_focus_line()
                if raise_req:
                    self._raise_once()
        except Exception:
            self._hidden = not want

    # ---- 输入 ----

    def _send(self, _event=None):
        if self._entry is None:
            return "break"
        raw = self._entry.get()
        if not has_content(raw, getattr(self, "_draft_quotes", {}) or {}):
            return "break"
        text = self._compose_send_text(raw)     # 引用块（按出现顺序）+ [图片N] → ![图片](路径)
        try:
            append_user(text)
        except Exception as exc:
            # 字**不清空**：写不进去的时候，用户最需要的就是改完环境再按一次回车。
            # `_append_chat_line` 里已经试过「换掉整份文件」这条路，还失败就真是权限/占用了。
            self.feed.status = f"写不进去：{exc}（文件被占用或权限不足；关掉多余的窗再试）"
            self._refresh_feed()
            return "break"
        try:
            self._entry.delete(0, "end")
        except Exception:
            pass
        self._img_refs = {}
        self._draft_quotes = {}
        self._hits.set_list("quote", [])
        self._hits.set_list("quote_close", [])
        # 展开着某条气泡时发新话：先把它收回来，再贴到底部（2026-11-09 用户要求）。
        # 不收的话画面还钉在展开的那条上，自己刚发的话永远在视口外 —— 展开态把
        # `_scroll_px` 锁在 0（见 `_redraw_feed_layer`），新消息进来也看不见，
        # 只能手点「收回」。40ms 后那拍轮询拿到新消息时 `_follow_bottom` 仍是 True，
        # 于是自然停在最新一条。
        try:
            self._collapse_expanded(to_latest=True)
        except Exception as exc:
            print("collapse on send failed:", repr(exc), flush=True)
        try:
            if self._protocol is not None:
                self._protocol.action("say", text=text)
        except Exception:
            pass
        self._render_input()
        self.root.after(40, self._poll_chat)
        return "break"

    def _wheel(self, e):
        # 滚轮一动就收掉回执提示卡（哪怕这一格滚不动；提示卡不能留在已滚走的锚点上）
        self._hide_delivery_tip()
        n = getattr(self, "_notif", None)
        if self._collapsed and n and n.get("overflow"):
            bx0, by0, bx1, by1 = n["bubble"]
            if bx0 <= e.x <= bx1 and by0 <= e.y <= by1:
                # 收起态长消息：滚轮滚气泡（一格 3 行），不滚背后看不见的列表
                step = NOTIF_SCROLL_STEP * max(1, n["ls"])
                self._notif_scroll_by(-step if e.delta > 0 else step)
                return
        if self.FEED_LIST:
            # 列表 / 展开态统一像素滚动，向上 = 往回看（120px/格）
            self._scroll_by(-120 if e.delta > 0 else 120)
            return
        if self._expanded is not None and getattr(self, "_expand_max", 0) > 0:
            # 旧四槽路径的展开翻页（FEED_LIST=False 时才走）
            step = -3 if e.delta > 0 else 3
            self._expand_offset = max(0, min(self._expand_max,
                                             getattr(self, "_expand_offset", 0) + step))
            self._layout()
            return
        if self.feed.scroll(1 if e.delta > 0 else -1):
            self._refresh_feed()

    def _toggle_mic(self):
        if self._mic_proc is not None and self._mic_proc.poll() is None:
            self._stop_mic()
            return
        if not MIC_SCRIPT.exists():
            self.feed.status = "找不到 mic.py"
            self._refresh_feed()
            return
        try:
            cmd = [asr_python(), str(MIC_SCRIPT), "--engine", "local"]
            # 环境变量优先：用户显式设了 DSH_ASR_MODELS 就以它为准；没设才从 asr.json
            # 的 --vad / --punct 反推本机 sherpa 目录，避免把服务的 SenseVoice 目录指给 mic。
            env = os.environ.copy()
            if not env.get("DSH_ASR_MODELS"):
                found = _mic_models_from_asr()
                if found:
                    env["DSH_ASR_MODELS"] = found
            self._mic_lines = []
            self._mic_stopping = False
            # `stderr=PIPE` 而不是 DEVNULL / 文件：以前退出原因全丢，用户看到的是"点了没反应"（#66）。
            # 也不能落盘 —— mic.py 每识别一句就打一行，写文件等于把语音转写存本地。
            si = None
            if os.name == "nt":
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = subprocess.SW_HIDE
            self._mic_proc = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env,
                creationflags=0x08000000 if os.name == "nt" else 0,
                **({"startupinfo": si} if si is not None else {}),
            )
            self._mic_pump = threading.Thread(target=self._pump_mic_stderr,
                                              args=(self._mic_proc,), daemon=True)
            self._mic_pump.start()
            # 开麦写 `feed.status = "录音中"`：标题栏在条数后面并排显示它
            # （2026-12-07 用户要求：红点亮时标题栏也要有「录音中」，但不能再
            # 把消息条数顶掉）。
            self.feed.status = "录音中"
        except Exception as exc:
            self.feed.status = f"麦起不来：{exc}"
        self._refresh_feed()
        self._draw_mic_dot()

    def _pump_mic_stderr(self, p) -> None:
        """盯着 mic.py 的 stderr，只在内存里留最后 20 行。

        **跳过 `识别` 开头的那几行**：那是用户语音的转写内容，不该出现在状态栏、
        更不该留在任何地方。
        """
        try:
            for raw in iter(p.stderr.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line or line.startswith("识别"):
                    continue
                if p is not self._mic_proc:
                    break                   # 已经换了一次开麦，别往新缓冲里塞旧日志
                self._mic_lines.append(line)
                del self._mic_lines[:-20]
        except Exception:
            pass

    def _on_mic_exit(self) -> None:
        """mic.py 退出了：分清"用户停的"和"它自己崩的"，后者把原因放到状态栏。

        为什么接管这条已有路径而不是另起一个定时器：`_poll_chat` 每 250ms 跑，
        任何"1.5 秒后再查"的写法都会在检查之前被它清掉 `_mic_proc`，
        于是崩溃被误判成手动停止（第一版就是这么写的，根本触发不了）。
        """
        p = self._mic_proc
        pump = self._mic_pump
        # 进程已经退出：先把 stderr 里剩下的行泵完再判断原因；否则最后几行（往往正是
        # 「模型不完整」「缺依赖」）可能还在管道里，状态栏只能退化成退出码。
        if pump is not None and pump.is_alive():
            pump.join(timeout=0.5)
        self._mic_pump = None
        self._mic_proc = None
        if self._mic_stopping:
            self._mic_stopping = False
            self.feed.status = ""
            self._refresh_feed()
            self._draw_mic_dot()
            return
        code = None if p is None else p.returncode
        reason = ""
        for line in reversed(self._mic_lines):
            # 关键词要覆盖 mic.py 真正会说的那几句：「模型不完整 … 缺 X」「找不到 ASR 模型」
            # 「缺依赖」「挂了」「转写失败」。漏一个就退化成只报退出码，白做。
            if any(k in line for k in
                   ("缺", "找不到", "模型不完整", "Error", "Traceback", "Exception", "failed", "挂了")):
                reason = line
                break
        # **不能拿末行兜底当原因**：正常时它是"本地模型就绪 1.4s"这种，
        # 显示成"麦没起来：本地模型就绪"比不说还糟。宁可只报退出码。
        self.feed.status = (
            f"麦没起来：{reason[:120]}" if reason
            else f"麦没起来（退出码 {code}；终端跑 python mic.py --engine local 看原因）"
        )
        self._refresh_feed()
        self._draw_mic_dot()

    def _stop_mic(self):
        p = self._mic_proc
        self._mic_stopping = True       # 先说清是"我要停"，否则 _on_mic_exit 会报成崩溃
        self._mic_proc = None
        self.feed.status = ""
        if p is not None and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass
        self._refresh_feed()
        self._draw_mic_dot()

    # ---- 选区引用（2026-11-26；2026-12-17 改成内联 chip 模型）----
    #
    # 气泡里选中文字 → 右键「引用选中文字」→ 输入区在光标处插入一枚引用 chip
    # （Entry 文本里的私有区占位符 + quotes 表，见 `input_model.py`）→ 发送时按
    # 出现顺序拼成 DSH 同款 blockquote（`quote_text.format_quote_text`）。
    #
    # 引用只是**输入草稿的一部分**：不进 `chat.jsonl`，关窗不保留（和未发送的草稿一致）。
    # chip 和文字在同一条流里：可以多枚、插在光标处、跟着正文折行 / 横向滚动；
    # 光标能跨过它，退格 / Delete / 选区删除删掉占位符时 quote 在 `prune` 里一起清掉。

    QUOTE_MAX = 4000          # 单次引用上限（超出截断并提示）
    CHIP_H = 22
    CHIP_BG = "#14202e"
    CHIP_EDGE = "#2a4057"
    CHIP_MARK = "#7fb8ff"
    CHIP_TEXT = "#c7d6e8"
    CHIP_CLOSE = "#8e9db2"

    def _set_draft_quote(self, text: str) -> None:
        """气泡右键「引用选中文字」的落点：在光标处插一枚内联引用 chip。

        光标处若有输入选区，先让位（和往编辑器里插入节点一样）；插完光标落在 chip
        后面、继续打字接在它后面。多枚引用按插入顺序排在同一条正文流里。
        """
        raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not raw or self._entry is None:
            return
        try:
            cur = self._entry.get()
            if self._entry.selection_present():
                self._entry.delete("sel.first", "sel.last")
                cur = self._entry.get()
            ins = int(self._entry.index("insert"))
        except Exception:
            return
        new_text, quotes, marker, truncated = insert_quote(
            cur, ins, raw, getattr(self, "_draft_quotes", {}) or {},
            self.QUOTE_MAX, time.time())
        if marker is None:
            return
        self._draft_quotes = quotes
        self._sel = None
        try:
            self._entry.delete(0, "end")
            self._entry.insert(0, new_text)
            self._entry.icursor(ins + 1)
            self._entry.selection_clear()
        except Exception:
            return
        self._focus_input()
        if truncated:
            self.feed.status = f"引用过长，已截到 {self.QUOTE_MAX} 字"
            self._refresh_feed()

    def _quote_choice(self, sel_text: str, from_review: bool = False) -> None:
        """菜单「引用选中文字」的落地：设 chip；来自回顾窗时先把主窗带回前面。

        回顾窗是独立 Toplevel 且同样 topmost，只设 chip 的话输入区被它盖住。
        P2 的决定是「引用完就回主窗」：关回顾窗、主窗 lift、焦点进输入框 ——
        引用本来就是为了回主窗发出去。代价是回顾页的滚动位置会丢。
        """
        self._set_draft_quote(sel_text)
        if not from_review:
            return
        self._close_history()
        try:
            self._raise_window()
        except Exception:
            pass
        self._focus_input()

    def _fit_ellipsis(self, font, text: str, maxw: float) -> str:
        """按像素宽度截断并加 `…`（二分，避免每次按键扫 4000 个字）。"""
        text = str(text or "")
        if maxw <= 0:
            return ""
        if font.measure(text) <= maxw:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font.measure(text[:mid] + "…") <= maxw:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo] + "…"

    def _quote_chip_metrics(self, raw, max_w: float) -> dict:
        """chip 的几何（不画）：宽度、预览、预览 / × 的偏移。按引用原文算。

        单独拆出来是为了无 GUI 可测（`scripts/check-quote.py` 用假字体调它）。
        """
        f12 = self.fonts.get(12)
        f11 = self.fonts.get(11)
        mark_w = f12.measure("“")
        close_w = f11.measure("”")
        cross_w = f11.measure("×")
        fixed = 8 + mark_w + 6 + close_w + 6 + cross_w + 8
        chip_max = max(60.0, min(260.0, float(max_w) * 0.55))
        preview_w = max(10.0, chip_max - fixed)
        preview = self._fit_ellipsis(f11, quote_preview(str(raw or ""), limit=self.QUOTE_MAX),
                                     preview_w)
        width = min(chip_max, fixed + f11.measure(preview))
        return {
            "width": width,
            "preview": preview,
            "preview_off": 8 + mark_w + 6,
            "close_off": (width - 24, width - 4),
        }

    def _quote_chip_metrics_fn(self, max_w: float):
        """按引用原文缓存 chip 几何（同一段被引两次不用重复量）。"""
        cache = {}

        def fn(quote):
            raw = str((quote or {}).get("text") or "")
            if raw not in cache:
                cache[raw] = self._quote_chip_metrics(raw, max_w)
            return cache[raw]
        return fn

    def _quote_chip_layout(self, raw: str, base_x: float, cy: float, max_w: float) -> dict:
        """某一段引用在 (base_x, cy) 处的 chip 几何（不画）；旧测试接口的替代。"""
        m = self._quote_chip_metrics(raw, max_w)
        x0, x1 = float(base_x), float(base_x) + m["width"]
        return {
            "rect": (x0, cy - self.CHIP_H / 2, x1, cy + self.CHIP_H / 2),
            "width": m["width"],
            "preview": m["preview"],
            "preview_x": x0 + m["preview_off"],
            "close": (x0 + m["close_off"][0], x0 + m["close_off"][1]),
        }

    def _chip_at(self, item: dict, x_abs: float, cy: float) -> dict:
        """排版 item（相对行首）→ 可画的 chip（绝对坐标）。"""
        m = item.get("chip") or {}
        w = float(item.get("w") or m.get("width") or 60.0)
        x0, x1 = float(x_abs), float(x_abs) + w
        close_off = m.get("close_off") or (w - 24, w - 4)
        return {
            "rect": (x0, cy - self.CHIP_H / 2, x1, cy + self.CHIP_H / 2),
            "width": w,
            "preview": m.get("preview", ""),
            "preview_x": x0 + float(m.get("preview_off", 20)),
            "close": (x0 + float(close_off[0]), x0 + float(close_off[1])),
        }

    def _draw_quote_chip(self, chip: dict) -> None:
        """画 chip：圆角底板 + 开引号 + 单行预览 + 闭引号 + ×（内联在正文流里）。"""
        c = self.canvas
        x0, y0, x1, y1 = chip["rect"]
        cy = (y0 + y1) / 2
        tags = ("inputtext", "inputzone", "chrome")
        try:
            c.create_polygon(self._rounded_points(x0, y0, x1, y1, 11, 5),
                             fill=self.CHIP_BG, outline=self.CHIP_EDGE,
                             smooth=True, tags=tags)
            self.text.draw(x0 + 8, cy, "“", anchor="w", fill=self.CHIP_MARK,
                           size=12, tags=tags)
            self.text.draw(chip["preview_x"], cy, chip["preview"], anchor="w",
                           fill=self.CHIP_TEXT, size=11, tags=tags)
            self.text.draw(x1 - 25, cy, "”", anchor="e", fill=self.CHIP_CLOSE,
                           size=11, tags=tags)
            self.text.draw(x1 - 8, cy, "×", anchor="e", fill=self.CHIP_CLOSE,
                           size=12, tags=tags)
        except Exception:
            pass

    def _compose_send_text(self, body: str) -> str:
        """发送正文：引用块按出现顺序插在正文流里，块与块之间空一行。

        没有引用时和原来的正文同形（只 strip 首尾）；正文里的 `[图片N]` 照常展开，
        引用原文不展开。
        """
        return compose_draft(body, getattr(self, "_draft_quotes", {}) or {},
                             self._expand_draft)

    def _sync_draft_quotes(self) -> None:
        """Entry 文本变了：把已经被删掉的 marker 对应的 quote 清掉。"""
        try:
            text = self._entry.get() if self._entry is not None else ""
        except Exception:
            text = ""
        self._draft_quotes = prune(text, getattr(self, "_draft_quotes", {}) or {})

    def _move_entry_item(self, x: float, y: float) -> None:
        """把隐藏 Entry 挪到光标处：IME 候选框跟着光标，不再钉在正文起点。"""
        try:
            if getattr(self, "_entry_item", None) is not None:
                self.canvas.coords(self._entry_item, x, y)
        except Exception:
            pass

    def _input_layout(self, font, text, maxw, wrap=True) -> dict:
        """按「文字 run + 原子 chip」排版（两种模式共用）。

        `layout_input` 给每行 items + x / w；这里只补字体度量和行高（有 chip 时行高
        抬到 CHIP_H + 4，chip 上下留 2px）。
        """
        tokens = tokenize(text, self._draft_quotes)
        cw = lambda ch: self._char_w(font, ch)
        chip_fn = self._quote_chip_metrics_fn(maxw)
        lines = layout_input(tokens, cw, chip_fn, maxw, wrap=wrap)
        ls = font.metrics("linespace")
        has_chip = any(t["kind"] == "quote" for t in tokens)
        line_h = max(ls, self.CHIP_H + 4) if has_chip else ls
        return {"lines": lines, "ls": line_h, "wrapped": bool(wrap),
                "has_chip": has_chip}

    def _paint_input_line(self, c, x_base, cy, font, line, sel, tags, visible, hits) -> None:
        """画一行输入：选区底 → 文字 run（按选区切色）→ 内联引用 chip。

        `visible` 是单行横向滚动时的可见字符区间 (start, end)，折行模式传 None。
        `hits` 收集 chip 的整块 / × 命中区（列表型命中区，支持多枚）。
        """
        cw = lambda ch: self._char_w(font, ch)
        vstart, vend = visible if visible else (None, None)
        sel_a = sel_b = None
        if sel:
            sel_a, sel_b = sel
        # ① 选区底板（文字按字切；chip 整枚罩住，只露出 2px 边）
        if sel_a is not None and sel_b > sel_a:
            for it in line["items"]:
                if it["kind"] == "text":
                    a = max(it["start"], sel_a, vstart if vstart is not None else it["start"])
                    b = min(it["end"], sel_b, vend if vend is not None else it["end"])
                    if b > a:
                        xs = x_base + it["x"] + sum(
                            cw(ch) for ch in it["text"][: a - it["start"]])
                        xe = x_base + it["x"] + sum(
                            cw(ch) for ch in it["text"][: b - it["start"]])
                        c.create_rectangle(xs - 1, cy - 11, xe + 1, cy + 11,
                                           fill="#0a64c8", outline="", tags=tags)
                elif sel_a <= it["start"] and it["end"] <= sel_b:
                    if vstart is None or (it["start"] >= vstart and it["end"] <= vend):
                        x0 = x_base + it["x"]
                        c.create_rectangle(x0 - 2, cy - 12, x0 + it["w"] + 2, cy + 12,
                                           fill="#0a64c8", outline="", tags=tags)
        # ② 正文 / chip
        for it in line["items"]:
            if it["kind"] == "text":
                a = max(it["start"], vstart) if vstart is not None else it["start"]
                b = min(it["end"], vend) if vend is not None else it["end"]
                if b <= a:
                    continue
                x = x_base + it["x"] + sum(cw(ch) for ch in it["text"][: a - it["start"]])
                i = a
                while i < b:
                    picked = bool(sel_a is not None and sel_a <= i < sel_b)
                    j = i
                    while j < b and (bool(sel_a is not None and sel_a <= j < sel_b) == picked):
                        j += 1
                    seg = it["text"][i - it["start"]: j - it["start"]]
                    self.text.draw(x, cy, seg, anchor="w",
                                   fill=("#ffffff" if picked else "#eef6ff"),
                                   size=11, tags=tags)
                    x += sum(cw(ch) for ch in seg)
                    i = j
            else:
                if vstart is not None and not (it["start"] >= vstart and it["end"] <= vend):
                    continue
                chip = self._chip_at(it, x_base + it["x"], cy)
                self._draw_quote_chip(chip)
                if hits is not None:
                    rect = chip["rect"]
                    close = chip["close"]
                    payload = (it["marker"], it["start"])
                    hits["quote"].append((rect, payload))
                    hits["quote_close"].append(
                        ((close[0], rect[1], close[1], rect[3]), payload))

    def _render_input(self) -> None:
        """输入文字画在 Canvas 上；Entry 只负责 IME/键盘，永远不可见。

        2026-12-17 换内联模型：Entry 文本里的每个引用占位符渲染成一枚 chip，和正文同流。
        """
        if self._entry is None:
            return
        c = self.canvas
        c.delete("inputtext", "inputcursor")
        try:
            text = self._entry.get()
            # 「聚焦」有两条来源：Tk 真把焦点给了 Entry，或者用户明确点进过输入框
            # （`_input_active`，失焦时由 `_on_input_focus(False)` 清掉）。只看 Tk 焦点
            # 会在「从自绘菜单里引用」这条路上漏掉：那一刻焦点还在菜单上，光标就不画，
            # 画面里留着上一次的旧光标 —— 2026-12-14 实报「引用后光标停在 chip 后面」。
            focused = (self.root.focus_get() is self._entry) or bool(
                getattr(self, "_input_active", False))
        except Exception:
            text, focused = "", False
        # Entry 文本变了（退格 / 选区删除 / 粘贴）：把已经不在文本里的 quote 清掉
        self._draft_quotes = prune(text, getattr(self, "_draft_quotes", {}) or {})
        self._hits.set_list("quote", [])
        self._hits.set_list("quote_close", [])
        x0, y0, x1, y1, _r = self._geo.input_shape
        cy = y0 + 27
        base = x0 + 84
        self._input_text_x = base
        maxw = max(60, x1 - base - 16)
        font = self.fonts.get(11)
        tags = ("inputtext", "inputzone", "chrome")
        wrapped = bool(getattr(self._geo, "input_extra", 0))
        try:
            ins = int(self._entry.index("insert"))
        except Exception:
            ins = len(text)
        if not text:
            self._input_shift = 0
            self._input_start = 0
            self._input_layout_state = {"lines": [], "wrapped": wrapped, "x": base,
                                        "top": cy, "ls": font.metrics("linespace"),
                                        "maxw": maxw, "font": font}
            self._img_refs = {}          # 草稿清空 = 图片标记作废
            if not focused:
                room = x1 - base - 14
                ph = "在这里向它输入文字或图片……"
                if font.measure(ph) > room:
                    ph = "输入文字或图片…"
                self.text.draw(base, cy, self._fit_text(font, ph, room), anchor="w",
                               fill="#8e9db2", size=11, tags=tags)
            else:
                self._caret_item(c, base + 1, cy)
            self._move_entry_item(base, cy)
            self.text.refresh()
            return
        layout = self._input_layout(font, text, maxw, wrap=wrapped)
        lines = layout["lines"]
        ls = layout["ls"]
        sel = getattr(self, "_sel", None)
        hits = {"quote": [], "quote_close": []}
        cw = lambda ch: self._char_w(font, ch)
        if wrapped:
            line_i = line_for_index(lines, ins)
            top = cy
            bottom = self._geo.input_shape[3] - 14
            room = max(1, int((bottom - top) // ls) + 1)
            first = max(0, line_i - room + 1)
            self._input_layout_state = {"lines": lines, "wrapped": True, "x": base,
                                        "top": top, "ls": ls, "maxw": maxw, "font": font,
                                        "first": first}
            self._input_wrap_state = {"lines": lines, "first": first, "x": base,
                                      "top": top, "ls": ls}
            self._input_shift = 0
            self._input_start = 0
            for i in range(first, min(len(lines), first + room)):
                ly = top + (i - first) * ls
                self._paint_input_line(c, base, ly, font, lines[i], sel, tags, None, hits)
            if focused:
                cx = base + x_at(lines, line_i, ins, cw) + 1
                ly = top + (line_i - first) * ls
                self._caret_item(c, cx, ly)
                self._move_entry_item(cx, ly)
            else:
                self._move_entry_item(base + x_at(lines, line_i, ins, cw) + 1, cy)
        else:
            units = unit_widths(text, self._draft_quotes, cw,
                                self._quote_chip_metrics_fn(maxw))
            start, end = view_indices(units, maxw, ins, getattr(self, "_input_start", 0))
            self._input_start = start
            self._input_shift = start
            self._input_layout_state = {"lines": lines, "wrapped": False, "x": base,
                                        "top": cy, "ls": ls, "maxw": maxw, "font": font,
                                        "start": start, "end": end}
            self._input_wrap_state = None
            line = lines[0] if lines else {"items": [], "w": 0, "start": 0, "end": 0}
            x_off = x_at(lines, 0, start, cw)
            x_base = base - x_off
            self._paint_input_line(c, x_base, cy, font, line, sel, tags,
                                   (start, end), hits)
            if focused:
                cx = x_base + x_at(lines, 0, ins, cw) + 1
                self._caret_item(c, cx, cy)
                self._move_entry_item(cx, cy)
            else:
                self._move_entry_item(x_base + x_at(lines, 0, ins, cw) + 1, cy)
        self._hits.set_list("quote", hits["quote"])
        self._hits.set_list("quote_close", hits["quote_close"])
        self.text.refresh()

    CARET_COLOR = "#eaf4ff"
    CARET_W = 2

    def _caret_item(self, c, cx, y) -> int:
        """输入光标：2px 亮白、上下各 10px，按 `_caret_on` 决定先画不画（闪烁）。

        2026-11-06 用户实报「光标太不显眼」：原来是 1px 的 #b9d7ff，压在深色输入条上
        基本看不见。现在加粗提亮 + 520ms 闪一次。
        """
        try:
            item = c.create_line(cx, y - 10, cx, y + 10, fill=self.CARET_COLOR,
                                 width=self.CARET_W, tags=("inputcursor", "chrome"))
        except Exception:
            return 0
        if not getattr(self, "_caret_on", True):
            try:
                c.itemconfigure(item, state="hidden")
            except Exception:
                pass
        return item

    def _caret_tick(self) -> None:
        """光标闪烁：只有输入框有焦点才翻；没焦点保持常亮，下次聚焦立刻可见。"""
        try:
            focused = self._entry is not None and (
                self.root.focus_get() is self._entry
                or getattr(self, "_input_active", False))
        except Exception:
            focused = False
        if focused:
            self._caret_on = not getattr(self, "_caret_on", True)
            try:
                self.canvas.itemconfigure(
                    "inputcursor", state=("normal" if self._caret_on else "hidden"))
            except Exception:
                pass
        else:
            self._caret_on = True
        try:
            self.root.after(520, self._caret_tick)
        except Exception:
            pass

    def _queue_input_render(self):
        """把重画排到 idle：连按时只留一个待画，一串键只画最后状态。"""
        if getattr(self, "_input_render_queued", False):
            return
        self._input_render_queued = True

        def _redraw():
            self._input_render_queued = False
            t0 = time.perf_counter() if TRACE else 0.0
            # 键盘选择（Shift+方向 / Ctrl+A）在隐藏 Entry 里发生：同步过来再画
            self._sel = self._entry_selection()
            self._render_input()
            if TRACE:
                try:
                    n = len(self._entry.get())
                except Exception:
                    n = -1
                print(f"[trace] input key n={n} {(time.perf_counter() - t0) * 1000:.1f}ms",
                      flush=True)

        try:
            self.root.after_idle(_redraw)
        except Exception:
            _redraw()

    def _on_input_key(self, _e=None):
        # 先让 Tk 把光标/文本改完，再在 idle 里重画。
        # 2026-11-07 实报：按 ← 时视图不动，要等下一次按键才补上 —— 根因是同步重画
        # 读到的还是改之前的 insert 索引（实测 trace 里连按 3 次 ← 都是 ins=5000）。
        self._queue_input_render()
        return None

    def _on_root_key(self, _e=None):
        """按住方向键时 Windows 只发重复的 KeyDown（松手才有一个 KeyUp）。

        只绑 `<KeyRelease>` 的话，按住期间一次重画都没有 —— 用户看到的是"光标
        只在松手后跳一下，看不到移动过程"（2026-11-07 实报，输入栏里有字时）。
        root 的绑定排在 Entry 类绑定之后，读到的 insert 已经是新位置。
        """
        if self._entry is None:
            return None
        try:
            if self.root.focus_get() is not self._entry:
                return None
        except Exception:
            return None
        self._queue_input_render()
        return None

    def _entry_selection(self):
        try:
            if self._entry is not None and self._entry.selection_present():
                a = int(self._entry.index("sel.first"))
                b = int(self._entry.index("sel.last"))
                return (min(a, b), max(a, b))
        except Exception:
            pass
        return None

    def _input_index_at(self, x, y=None):
        """画布 (x, y) → 文本里的字符索引（按 token 排版；chip 占位符算一个字符）。"""
        try:
            text = self._entry.get() if self._entry is not None else ""
        except Exception:
            text = ""
        if not text:
            return 0
        font = self.fonts.get(11)
        cw = lambda ch: self._char_w(font, ch)
        st = getattr(self, "_input_layout_state", None)
        if not st or not st.get("lines"):
            x0, _y0, _x1, _y1, _r = self._geo.input_shape
            base = getattr(self, "_input_text_x", None) or (x0 + 84)
            acc = 0.0
            for i, ch in enumerate(text):
                w = cw(ch)
                if base + acc + w / 2 > x:
                    return i
                acc += w
            return len(text)
        lines = st["lines"]
        base = st["x"]
        if st.get("wrapped"):
            top, ls = st["top"], st["ls"]
            yy = top if y is None else y
            first = st.get("first", 0)
            li = max(0, min(len(lines) - 1, int((yy - top) // ls) + first))
            return index_at_x(lines, li, float(x) - base, cw)
        start = st.get("start", 0)
        x_off = x_at(lines, 0, start, cw)
        return index_at_x(lines, 0, float(x) - base + x_off, cw)

    def _point_in_input(self, x, y) -> bool:
        """(x, y) 在不在输入框那一条里（点它才算「点中输入框」）。"""
        try:
            x0, y0, x1, y1, _r = self._geo.input_shape
        except Exception:
            return False
        return x0 <= x <= x1 and y0 <= y <= y1

    def _input_press(self, e=None):
        """点输入栏：先判内联引用 chip（× 删这枚、正文把光标放到 chip 后面），再放光标。"""
        if e is not None:
            ok, payload = self._hits.pick("quote_close", e.x, e.y)
            if ok and payload:
                self._delete_quote_chip(payload)
                return "break"
            ok, payload = self._hits.pick("quote", e.x, e.y)
            if ok and payload:
                try:
                    self._entry.icursor(int(payload[1]) + 1)
                    if self._entry.selection_present():
                        self._entry.selection_clear()
                except Exception:
                    pass
                self._sel = None
                self._focus_input()
                return "break"
        self._focus_input(e)

    def _delete_quote_chip(self, payload) -> None:
        """删掉一枚 chip：Entry 里删占位符 → prune quotes → 光标落回原位 → 重画。"""
        if self._entry is None:
            return
        try:
            marker, idx = payload
            text = self._entry.get()
        except Exception:
            return
        if 0 <= idx < len(text) and text[idx] == marker:
            pos = idx
        else:
            pos = text.find(marker)
        if pos >= 0:
            try:
                self._entry.delete(pos, pos + 1)
                self._entry.icursor(min(pos, len(self._entry.get())))
            except Exception:
                pass
        self._draft_quotes = prune(self._entry.get(),
                                   getattr(self, "_draft_quotes", {}) or {})
        self._focus_input()

    def _input_updown(self, delta, extend=False):
        """↑/↓ 在**折行后的可见行**之间走（展开态）；`extend=True`（Shift+↑/↓）拉选区。

        单行 Entry 的默认 ↑/↓ 是"跳到开头/结尾"，可展开以后用户看到的是多行 ——
        按一下就该上下走一行、列尽量不动（和原生多行输入框一致）。
        Shift+↑/↓ 要像原生多行输入框那样「从原来那一点开始拉选」（2026-12-07）。

        选区**写进隐藏 Entry**（`selection_from` + `selection_to`），不是只改自己画的
        `_sel`：① KeyRelease 会把 `_sel` 从 Entry 同步回来，只改自己的会被冲掉；
        ② 带选区时打字 / 退格要由 Entry 原生替换，自己画的选区不会替换文字。

        返回 "break" 吃掉默认绑定；不在展开态就返回 None，走原来的行为。
        """
        st = getattr(self, "_input_wrap_state", None)
        if not st or not getattr(self._geo, "input_extra", 0) or self._entry is None:
            return None
        lines = st["lines"]
        try:
            ins = int(self._entry.index("insert"))
        except Exception:
            return None
        font = self.fonts.get(11)
        cw = lambda ch: self._char_w(font, ch)
        line_i = line_for_index(lines, ins)
        col_x = x_at(lines, line_i, ins, cw)
        target = max(0, min(len(lines) - 1, line_i + delta))
        if target == line_i:
            return "break"
        idx = index_at_x(lines, target, col_x, cw)
        try:
            self._entry.icursor(idx)
            if extend:
                anchor = getattr(self, "_sel_anchor", None)
                # `_sel_anchor` 也被气泡/回顾页的拖选借用（那边存 tuple，这里只认 int）
                if not isinstance(anchor, int):
                    sel = getattr(self, "_sel", None)
                    if sel:
                        # 已有选区（比如此前用 Shift+← 拉的）：从不是光标那一端接着拉
                        anchor = sel[0] if ins >= sel[1] else sel[1] if ins <= sel[0] else ins
                    else:
                        anchor = ins
                self._sel_anchor = anchor
                self._entry.selection_from(anchor)
                self._entry.selection_to(idx)
                self._sel = self._entry_selection()
            else:
                self._sel_anchor = None
                self._sel = None
                if self._entry.selection_present():
                    self._entry.selection_clear()
        except Exception:
            return "break"
        if TRACE:
            print(f"[trace] input updown d={delta} extend={int(extend)} ins={ins} "
                  f"line={line_i} x={col_x:.1f} -> ins={idx} line={target} sel={self._sel}",
                  flush=True)
        self._render_input()
        return "break"

    def _input_select_to(self, x, y=None):
        anchor = getattr(self, "_sel_anchor", None)
        if anchor is None:
            return
        idx = self._input_index_at(x, y)
        self._sel_cur = idx
        self._sel = None if idx == anchor else (min(idx, anchor), max(idx, anchor))
        try:
            self._entry.icursor(idx)
        except Exception:
            pass
        self._render_input()

    def _focus_input(self, _e=None):
        # 标记必须先于 focus_force：FocusIn 在 `_on_input_focus` 里要读它（2026-12-07）
        self._input_active = True
        try:
            self._entry.focus_force()
        except Exception:
            pass
        if _e is not None and hasattr(_e, "x"):
            idx = self._input_index_at(_e.x, getattr(_e, "y", None))
            self._sel_anchor = idx
            self._sel_cur = idx
            self._sel = None
            self._sel_drag = True
            try:
                self._entry.icursor(idx)
            except Exception:
                pass
        else:
            try:
                self._entry.icursor("end")
            except Exception:
                pass
        # 焦点可能本来就在 Entry 上（这一次不会再有 FocusIn），展开得自己补
        self._ensure_input_open()
        self._render_input()

    # ---- 改名 ----

    def _edit_title(self, _event=None):
        # **收起态不许改名**：那条 78px 里没地方放 180px 的输入框，而且"按住标题拖"
        # 本来就是收起态最常用的动作 —— 双击在收起态没有第二个含义。
        if getattr(self, "_collapsed", False):
            return "break"
        # **刚拖过就不算双击**：Tk 判双击只看两次按下的时间差（500ms），不看中间位移，
        # 于是"点住标题拖一下、松手、紧接着再点一下"也会进改名 —— 输入框悬在标题上，
        # 光标就停在「DSH」后面（2026-11-08 实报「拖动标题栏后冒出迷之光标」）。
        if time.time() - getattr(self, "_drag_moved_at", 0.0) < 0.8:
            return "break"
        if self._editing:
            return "break"
        self._editing = True
        if self._title_entry is None:
            self._title_entry = tk.Entry(self.root, font=self.fonts.spec(15), relief="flat",
                                         bd=0, bg="#1b2330", fg="#f7fbff",
                                         insertbackground="#f7fbff")
            self._title_entry.bind("<Return>", self._commit_title)
            self._title_entry.bind("<Escape>", self._cancel_title)
            self._title_entry.bind("<FocusOut>", self._commit_title)
        self._title_entry.delete(0, "end")
        self._title_entry.insert(0, self.name)
        if self._title_item is not None:
            self.canvas.delete(self._title_item)
        self._title_item = self.canvas.create_window(68, 38, anchor="w",
                                                     window=self._title_entry, width=180)
        self._title_entry.focus_set()
        self._title_entry.select_range(0, "end")
        return "break"

    def _commit_title(self, _event=None):
        if not self._editing:
            return
        self._editing = False
        text = self._title_entry.get().strip()
        if self._title_item is not None:
            self.canvas.delete(self._title_item)
            self._title_item = None
        if text and text != self.name:
            self.name = text[:24]
            self.root.title(self.name)
            write_config({"name": self.name})
            try:
                if self._protocol is not None:
                    self._protocol.action("rename", value=self.name)
            except Exception:
                pass
        self._refresh_feed()
        return "break"

    def _cancel_title(self):
        self._editing = False
        if self._title_item is not None:
            self.canvas.delete(self._title_item)
            self._title_item = None
        self._refresh_feed()
        return "break"

    # ---- 折叠 ----

    # ---- 折叠态：独立 layered 条窗（2026-12-07） ----

    def _layered_strip_enabled(self) -> bool:
        """新条窗是试验路径，默认关；`DSH_SEE_LAYERED_STRIP=1` 才启用。

        2026-12-07 先回退：独立条窗只搬了名字/状态/两个按钮，原折叠条的会话 ID、
        条数、本插件设置、新消息气泡都还没搬，不能拿它顶替成品。等两窗方案
        （原 Tk 折叠条 + 独立垫板）做完再谈默认值。
        """
        return os.environ.get("DSH_SEE_LAYERED_STRIP") == "1"

    def _two_window_enabled(self) -> bool:
        """两窗折叠条：原 Tk 折叠条（内容/交互不动）+ 背后无文字 layered 垫板。

        开关在 `see-now.json` 的 `windowRender`（DSH 设置页的「窗口呈现方式」）：
        选 `parity` 才走两窗，默认 `tk` = 抓屏玻璃条。窗在**每次折叠时现读**，
        改完下一次折叠生效，不用重启 DSH。`DSH_SEE_TWO_WINDOW=1/0` 是调试用的硬覆盖
        （隔离实例验 parity 时用）。
        """
        env = os.environ.get("DSH_SEE_TWO_WINDOW")
        if env is not None:
            return env == "1"
        try:
            return str(self._settings_read().get("windowRender") or "tk") == "parity"
        except Exception:
            return False

    def _two_window_mode(self) -> bool:
        """这一帧到底走不走两窗（垫板真起来了才算，起不来退回抓屏玻璃条）。"""
        return bool(getattr(self, "_panel_on", False))

    def _panel_state(self) -> dict:
        """垫板要画什么：标题条玻璃、气泡底板、以及 ▾/✕ 的放大判定区。"""
        w, h = self._geo.width, self._geo.height
        try:
            x0, y0, x1, y1 = self._geo.slabs[0][:4]
            slab = (int(x0), int(y0), int(x1), int(y1))
        except Exception:
            slab = (12, 12, w - 12, 66)
        n = getattr(self, "_notif", None)
        bubble = tuple(int(v) for v in n["bubble"]) if n else None
        hits = self._hits.export((("title_tri", "panel_expand"),
                                  ("title_close", "panel_close")))
        return {"width": w, "height": h, "slab": slab,
                "bubble": bubble, "hits": hits}

    def _panel_show(self, x: int, y: int) -> bool:
        if not self._two_window_enabled():
            return False
        try:
            if self._panel is None:
                from collapsed_panel import CollapsedPanel
                self._panel = CollapsedPanel(
                    self._panel_events, tk_hwnd=self._hwnd_root(),
                    width=max(120, int(self._geo.width)),
                    height=max(60, int(self._geo.height)))
                if not self._panel.wait_ready(3.0):
                    raise RuntimeError("panel not ready")
            self._panel.show(int(x), int(y), self._panel_state())
            self._panel_on = True
            self._start_panel_poll()
            return True
        except Exception as exc:
            print("glass panel init failed:", repr(exc), flush=True)
            panel, self._panel = self._panel, None
            self._panel_on = False
            if panel is not None:
                try:
                    panel.quit()
                except Exception:
                    pass
            return False

    def _panel_update(self) -> None:
        panel = getattr(self, "_panel", None)
        if panel is None or not self._panel_on:
            return
        if not getattr(self, "_collapsed", False):
            return
        try:
            panel.update(self._panel_state())
        except Exception as exc:
            print("glass panel update failed:", repr(exc), flush=True)

    def _panel_hide(self) -> None:
        panel = getattr(self, "_panel", None)
        if panel is not None:
            try:
                panel.hide()
            except Exception:
                pass

    def _panel_shutdown(self) -> None:
        panel = self._panel
        self._panel = None
        self._panel_polling = False
        if panel is not None:
            try:
                panel.quit()
            except Exception:
                pass

    def _set_tk_pos(self, x, y) -> None:
        """把 Tk 记的坐标校准到 (x,y) —— **带上尺寸**。

        这台机器上纯位置的 `geometry("+x+y")` 有时不落进 Tk 的 wm 记录（同
        `_place_now` 注释里那条「纯尺寸请求被忽略」），之后光标定时器 / 卡片
        重画一刷队列，Tk 就把旧记录（拖动前的位置）套回主窗 —— 表现是松手后
        弹回原位。带上当前尺寸再发一次，Tk 才会真的更新记录。
        """
        try:
            w = max(1, int(self.root.winfo_width()))
            h = max(1, int(self.root.winfo_height()))
            self.root.geometry(f"{w}x{h}+{int(x)}+{int(y)}")
        except Exception:
            pass

    def _hold_pos(self, x, y, tries: int = 2) -> None:
        """松手后 60/180ms 各核一次位置：有东西把窗拉回旧位置就搬回来。

        2026-12-07 用户实报：设置页开着时拖完折叠条，松手会弹回拖动前的位置。
        **每次排新的兜底要作废旧的那批**（`_hold_at` 戳）：连着拖两把时，
        第一把的 180ms 检查会看到第二把把窗挪走了，照着旧目标搬回来 —— 反而
        制造出「弹回」的假象（日志里 (416,448) ↔ (373,989) 那种来回就是它）。
        """
        stamp = time.time()
        self._hold_at = stamp

        def check(left):
            try:
                if getattr(self, "_hold_at", 0) != stamp:
                    return                      # 之后的拖动又排了新兜底：旧的作废
                if getattr(self, "_drag", None) or not self._collapsed:
                    return
                hwnd = self._hwnd_root()
                rc = wintypes.RECT()
                if hwnd and _u.GetWindowRect(hwnd, ctypes.byref(rc)):
                    if (int(rc.left), int(rc.top)) != (int(x), int(y)):
                        print("[drag] hold back", (int(rc.left), int(rc.top)),
                              "->", (int(x), int(y)),
                              time.strftime("%H:%M:%S"), flush=True)
                        self._x, self._y = int(x), int(y)
                        try:
                            self._set_tk_pos(x, y)
                        except Exception:
                            pass
                        self._place_now()
                        self._panel_follow(x, y)
            finally:
                if left > 1:
                    self.root.after(120, lambda: check(left - 1))
        try:
            self.root.after(60, lambda: check(tries))
        except Exception:
            pass

    def _panel_follow(self, x, y) -> None:
        """Tk 自己拖动时把垫板挪到同一坐标。

        **同步**（`sync=True`）：异步投递会让垫板晚 1~2 帧；拖动期间 Tk 线程本来就在
        等这个调用返回，同步只等垫板线程一下（通常 1ms 内）。松手前两扇已在同一坐标，
        就不会出现「拖完被强行对齐」的弹跳。
        """
        panel = getattr(self, "_panel", None)
        if panel is None:
            return
        try:
            panel.move_to(int(x), int(y), sync=True)
            # 投过去的这一刀偶尔会丢（跨线程），回读一次；没到位再补一次。
            r = panel.rect()
            if r and (r[0], r[1]) != (int(x), int(y)):
                panel.move_to(int(x), int(y), sync=True)
                if TRACE:
                    r2 = panel.rect()
                    print("[panel-follow] miss", (r[0], r[1]),
                          "->", (int(x), int(y)),
                          "retry", (r2[0], r2[1]) if r2 else None,
                          time.strftime("%H:%M:%S"), flush=True)
                    if r2 and (r2[0], r2[1]) != (int(x), int(y)):
                        print("[panel-follow] still miss",
                              (r2[0], r2[1]), "->", (int(x), int(y)),
                              time.strftime("%H:%M:%S"), flush=True)
        except Exception as exc:
            print("[panel] follow failed:", repr(exc), flush=True)

    def _raise_strip_pair(self) -> None:
        """点折叠条（内容窗）时，把垫板一起叫到前面。

        两窗方案里 Tk 内容窗和垫板是两扇独立顶层窗：点中文字/按钮只会激活 Tk，
        垫板留在原地 —— 关掉「保持置顶」后就是「文字在 DSH 上面、垫板在下面」。
        这里交给垫板线程做：Tk 已拿到前台就只把垫板插回它后面；没拿到（垫板被点、
        或普通窗越不过前台）就临时翻一次 topmost 再退回（同 `_raise_once`）。
        """
        if not (getattr(self, "_collapsed", False)
                and getattr(self, "_panel_on", False)):
            return
        panel = getattr(self, "_panel", None)
        if panel is None:
            return
        try:
            panel.raise_pair()
        except Exception as exc:
            print("strip pair raise failed:", repr(exc), flush=True)

    def _start_panel_poll(self) -> None:
        if getattr(self, "_panel_polling", False):
            return
        self._panel_polling = True
        self.root.after(50, self._poll_panel_events)

    def _poll_panel_events(self) -> None:
        """垫板回传的事件：展开 / 关闭 / 拖完的新位置（拖动过程不回传，垫板自己走）。"""
        panel = getattr(self, "_panel", None)
        if panel is None:
            self._panel_polling = False
            return
        try:
            while True:
                ev = self._panel_events.get_nowait()
                kind = ev[0]
                if kind == "panel_expand":
                    if self._collapsed:
                        self._toggle_collapse_tk()
                elif kind == "panel_close":
                    self._close()
                    return
                elif kind == "panel_moved" and len(ev) >= 3:
                    # 用事件里的真实坐标，**不要 `_sync_pos()`**：垫板是跨线程把 Tk 窗
                    # SetWindowPos 过去的，Tk 自己记的 `winfo_x/y` 可能还停在拖动中途
                    # 某一帧，读它会把正确坐标覆盖回旧的 —— 用户拖完点【本插件设置】，
                    # 卡片就按旧位置算偏移（2026-12-07 实报）。这里反过来：把 Tk 记的
                    # 坐标校准到真实位置，再记账。
                    self._x, self._y = int(ev[1]), int(ev[2])
                    try:
                        self._set_tk_pos(self._x, self._y)
                    except Exception:
                        self._sync_pos()
                    self._save_geometry()
                    self._hold_pos(self._x, self._y)
                elif kind == "panel_drag_start":
                    # 在垫板空白处按下 = 要拖这对窗了：**设置卡立刻关掉**（旧版 Tk
                    # 折叠条一直这么做）。卡片记的是「相对悬浮窗的偏移」，窗被拖走
                    # 而卡片不动，这个相对量就变了 —— 下次打开会落在别处（用户指出）。
                    if getattr(self, "_settings", None):
                        self._close_settings()
                elif kind == "panel_wheel" and len(ev) >= 2:
                    n = getattr(self, "_notif", None)
                    if self._collapsed and n and n.get("overflow"):
                        step = NOTIF_SCROLL_STEP * max(1, n["ls"])
                        self._notif_scroll_by(-step if int(ev[1]) > 0 else step)
        except queue.Empty:
            pass
        except Exception as exc:
            print("glass panel event error:", repr(exc), flush=True)
        if TRACE:
            try:
                hwnd = self._hwnd_root()
                rc = wintypes.RECT()
                if hwnd and _u.GetWindowRect(hwnd, ctypes.byref(rc)):
                    pos = (int(rc.left), int(rc.top))
                    if pos != getattr(self, "_trace_pos", None):
                        print("[pos]", pos, time.strftime("%H:%M:%S"), flush=True)
                        self._trace_pos = pos
            except Exception:
                pass
        # 静息自愈：两扇窗必须同坐标。跨线程那一刀偶尔只挪一扇，不补会一直分着
        # （2026-12-07 用户实报：按文字拖完，垫板留在原地）。
        if (self._collapsed and getattr(self, "_panel_on", False)
                and self._panel is not None):
            now = time.time()
            if now - getattr(self, "_panel_sync_at", 0.0) > 0.2:
                try:
                    # **先收「左键已松、拖动状态还挂着」的旧拖动**——不管两扇是否同
                    # 坐标都要查。不收的话，下一次鼠标松开会被垫板当成"拖完"，发一条
                    # 旧坐标的 panel_moved 把主窗搬回去（2026-12-07 日志实锤：窗口被
                    # 反复搬回上一把的位置）。
                    btn_down = bool(_u.GetAsyncKeyState(0x01) & 0x8000)
                    if not btn_down:
                        if getattr(self, "_drag", None):
                            print("[panel] stale window drag cleared",
                                  time.strftime("%H:%M:%S"), flush=True)
                            self._drag = None
                        if (self._panel.dragging()
                                and self._panel.end_stale_drag()):
                            print("[panel] stale panel drag cleared",
                                  time.strftime("%H:%M:%S"), flush=True)
                    hwnd = self._hwnd_root()
                    rc = wintypes.RECT()
                    tk_pos = None
                    if hwnd and _u.GetWindowRect(hwnd, ctypes.byref(rc)):
                        tk_pos = (int(rc.left), int(rc.top))
                    p = self._panel.rect()
                    p_pos = (p[0], p[1]) if p else None
                    if (tk_pos and p_pos and p_pos != tk_pos
                            and not getattr(self, "_drag", None)
                            and not self._panel.dragging()):
                        self._panel_sync_at = now
                        print("[panel] resync", p_pos, "->", tk_pos,
                              time.strftime("%H:%M:%S"), flush=True)
                        self._panel.move_to(tk_pos[0], tk_pos[1], sync=True)
                except Exception as exc:
                    print("[panel] resync check failed:", repr(exc), flush=True)
        if not self._stop.is_set() and self._panel is not None:
            self.root.after(50, self._poll_panel_events)
        else:
            self._panel_polling = False

    def toggle_collapse(self, _event=None):
        if not self._layered_strip_enabled():
            return self._toggle_collapse_tk(_event)
        if getattr(self, "_strip_active", False):
            return self._expand_from_strip()
        return self._collapse_to_strip()

    def _ensure_strip(self) -> bool:
        if self._strip is not None:
            return True
        try:
            from collapsed_strip import CollapsedStrip
            self._strip = CollapsedStrip(
                self._strip_events,
                width=max(120, int(self._geo.width)),
                height=collapsed_height(),
                alpha=225,
                topmost=bool(self._topmost_on),
            )
            if not self._strip.wait_ready(3.0):
                raise RuntimeError("strip not ready")
            return True
        except Exception as exc:
            print("layered strip init failed:", repr(exc), flush=True)
            self._strip = None
            return False

    def _strip_state(self) -> dict:
        sid = str(getattr(self, "_bound_sid", "") or
                  getattr(self, "_bound_full", "") or "")
        status = str(getattr(self.feed, "status", "") or "")
        if self._strip_unread:
            status = "新消息"
        return {
            "name": str(self.name or "DSH"),
            "sid": sid,
            "status": status,
            "unread": bool(self._strip_unread),
            "focus": self._focus_info()[1],
            "width": max(120, int(self._geo.width)),
            "height": collapsed_height(),
            "topmost": bool(self._topmost_on),
        }

    def _strip_sync(self) -> None:
        if not getattr(self, "_strip_active", False) or self._strip is None:
            return
        st = self._strip_state()
        if st == getattr(self, "_strip_state_key", None):
            return
        self._strip_state_key = st
        try:
            self._strip.update(st)
        except Exception as exc:
            print("layered strip update failed:", repr(exc), flush=True)

    def _poll_strip_events(self) -> None:
        try:
            while True:
                try:
                    ev = self._strip_events.get_nowait()
                except queue.Empty:
                    break
                kind = ev[0]
                if kind == "expand":
                    self._expand_from_strip()
                elif kind == "close":
                    self._close()
                    return
                elif kind == "moved" and len(ev) >= 3:
                    self._x, self._y = int(ev[1]), int(ev[2])
                    self._save_geometry_strip()
        except Exception as exc:
            print("strip event error:", repr(exc), flush=True)
        if not self._stop.is_set():
            self.root.after(100, self._poll_strip_events)

    def _save_geometry_strip(self) -> None:
        h = max(MIN_H, int(getattr(self, "_saved_h", DEFAULT_H) or DEFAULT_H))
        write_config({"geometry": f"{max(MIN_W, int(self._geo.width))}x{h}"
                                  f"+{int(self._x)}+{int(self._y)}"})

    def _collapse_to_strip(self):
        if self._collapsed:
            return
        self._hide_delivery_tip()     # 收起不留悬挂的提示卡
        self._hits.set_list("sendstate", [])   # 收起态不设胶囊入口
        self._clear_sel()
        self._sync_pos()
        extra = getattr(self, "_input_extra", 0)
        self._saved_h = max(MIN_H, int(self._geo.height) - extra)
        w = max(MIN_W, int(self._geo.width))
        x, y = int(self._x), int(self._y)
        if not self._ensure_strip():
            return self._toggle_collapse_tk()
        self._collapsed = True
        self._strip_active = True
        self._strip_unread = False
        self._strip_state_key = None
        self._input_extra = 0
        self._input_expanded = False
        self._pause.set()
        try:
            self.root.withdraw()
            if not self._hidden:
                self._strip.show(x, y, self._strip_state())
            self._strip.set_topmost(bool(self._topmost_on))
            self._save_geometry_strip()
            try:
                if self._protocol is not None:
                    self._protocol.action("collapse")
            except Exception:
                pass
        except Exception as exc:
            print("layered strip show failed:", repr(exc), flush=True)
            self._strip_active = False
            self._collapsed = False
            try:
                self.root.deiconify()
            except Exception:
                pass
            return self._toggle_collapse_tk()

    def _expand_from_strip(self):
        if not getattr(self, "_strip_active", False):
            return
        self._hide_delivery_tip()
        self._strip_active = False
        self._collapsed = False
        if self._strip is not None:
            try:
                self._strip.hide()
            except Exception:
                pass
        self._strip_unread = False
        self._strip_state_key = None
        if self._hidden:
            return
        w = max(MIN_W, int(self._geo.width))
        h = max(MIN_H, int(getattr(self, "_saved_h", DEFAULT_H) or DEFAULT_H))
        try:
            self._set_geometry(Geometry.for_size(w, h, pad=getattr(self, "_pad", 0)))
            self.root.deiconify()
            self.root.geometry(f"{w}x{h}+{int(self._x)}+{int(self._y)}")
            self._layout(seed=True)
            self.root.update_idletasks()
            self._pause.clear()
            self._save_geometry()
            try:
                if self._protocol is not None:
                    self._protocol.action("expand")
            except Exception:
                pass
            self._raise_window()
        except Exception as exc:
            print("layered strip expand failed:", repr(exc), flush=True)
            self._pause.clear()

    def _strip_shutdown(self) -> None:
        self._strip_active = False
        strip = self._strip
        self._strip = None
        if strip is not None:
            try:
                strip.hide()
            except Exception:
                pass
            try:
                strip.quit()
            except Exception:
                pass

    def _toggle_collapse_tk(self, _event=None):
        # 旧 Tk 折叠路径（抓屏玻璃条）。DSH_SEE_LAYERED_STRIP=0 时回退到这里。
        # 收起/展开会换一整套画布，气泡选区不再对应任何字：先清掉（2026-11-10）
        self._hide_delivery_tip()
        self._clear_sel()
        # 2026-12-06：「关联变更」展开条整块删掉了，折叠时没有输入行要收。
        # 收起前先把改名输入框收掉：它会作为 canvas window item 悬在标题上，
        # 收起后没有标题栏可改，留着就是一颗凭空闪的光标（2026-11-08 实报）。
        if getattr(self, "_editing", False):
            self._editing = False
            if self._title_item is not None:
                self.canvas.delete(self._title_item)
                self._title_item = None
        # 先读真实坐标再切高度：_x/_y 只是启动时的缓存，拖动/缩放后已过期。
        self._sync_pos()
        self._collapsed = not self._collapsed
        if self._collapsed:
            # 收起前先把输入框的展开收掉：用户态高度不该带着那一截（2026-12-06）
            _extra = getattr(self, "_input_extra", 0)
            self._input_extra = 0
            self._input_expanded = False
            self._saved_h = max(MIN_H, self._geo.height - _extra)
            # 每次重新收起都按当前展开高度重新封顶，别沿用上一轮拖出来的临时高度
            self._notif_cap_override = None
            self._notif_scroll = 0
            # 收起后展开态那些点击区全部失效（坐标和现在这扇窗对不上）：
            # 不清掉的话点「新消息」里的图会先命中上一轮气泡的「展开」三角
            # `jump` 一并清：「回到最新」只在展开态画，但 `_press` 先判命中再判状态 ——
            # 留着它，收起态里点在预览气泡的那块地方就会去调 `_jump_to_latest`
            # （2026-12-10 实报：底栏被画进气泡正文的来源之一）
            self._hits.clear(("history", "jump", "collapse", "btn", "img", "notif_img", "sendstate"))
            # 先换成折叠尺寸的几何，再按它裁上一帧，否则圆角遮罩还是整窗高度
            self._set_geometry(Geometry.for_size(self._geo.width, collapsed_height()))
            _two_win = self._two_window_enabled()
            if GLASS_DEBUG:
                print(f"[glass] toggle: two_win={_two_win} collapsed={self._collapsed}", flush=True)
            self._panel_on = _two_win
            if _two_win:
                # 两窗不抓屏：把展开态可能开着的 WDA 关掉，折叠条才能被截图/录屏看见
                self._set_exclude(False)
            if not _two_win:
                # dxcam 的帧来自它自己的采集线程：必须**常开** WDA 才能把它排除掉，
                # 否则每次抓到的垫图里都带着上一帧的自己，刷新就变成"叠加"（2026-11-06 实报）。
                # 代价：收起态窗在截图/录屏里看不到（展开态不受影响）。
                # 调试（DSH_SEE_WDA=0）：不常开 —— 代价是抓垫图退回 mss（见 `_grab_backdrop`）。
                self._set_exclude(not DEBUG_NO_WDA)
                # 抓一块带留白的垫图当底（抓不到就退化成没有垫图、只剩遮罩）
                self._grab_collapsed_bg()
            self._collapsed_frame = None
            self._coll_prev = None
            self.root.geometry(f"{self._geo.width}x{self._geo.height}+{self._x}+{self._y}")
            self._layout()
            if _two_win:
                # 必须等这一帧画完再上垫板：▾/✕ 的判定区是 `_draw_header` 里产出的
                if not self._panel_show(self._x, self._y):
                    # 垫板起不来：当场退回抓屏玻璃条，别留一扇全 KEY 的透明窗
                    self._panel_on = False
                    self._set_exclude(not DEBUG_NO_WDA)
                    self._grab_collapsed_bg()
                    self._layout()
        else:
            self._panel_hide()
            self._panel_on = False
            self._clear_notification()
            self._collapsed_frame = None
            self._coll_photo = None
            self._coll_photo_size = None
            self._set_exclude(False)
            self._set_geometry(Geometry.for_size(self._geo.width, self._saved_h))
            self.root.geometry(f"{self._geo.width}x{self._geo.height}+{self._x}+{self._y}")
            self._layout(seed=True)
        try:
            if self._protocol is not None:
                self._protocol.action("collapse" if self._collapsed else "expand")
        except Exception:
            pass

    # ---- 收起态标题栏：半透明（2026-11-06 用户要求「黑色 50%，其他元素 100%」） ----
    #
    # 整窗 `-alpha` 会把文字/按钮一起变淡，所以不用它：照纯色模式的老思路，
    # 把窗口背后的桌面抓下来，和 50% 黑预混成一张不透明图当底，文字照旧画在上面。
    # 抓屏时临时开 WDA 排除自己，否则抓到的就是上一帧的半透明条，越刷越黑。

    def _collapsed_mask(self, w: int, h: int):
        """标题条那块圆角遮罩（和 `Geometry.collapsed_frame` 同一块），按尺寸缓存。"""
        key = (w, h)
        if getattr(self, "_coll_mask_key", None) != key:
            mask = Image.new("L", (w, h), 0)
            try:
                x0, y0, x1, y1 = self._geo.slabs[0][:4]
            except Exception:
                x0, y0, x1, y1 = 12, 12, w - 12, 66
            ImageDraw.Draw(mask).rounded_rectangle((x0, y0, x1, y1),
                                                   radius=SLAB_RADIUS, fill=255)
            self._coll_mask, self._coll_mask_key = mask, key
        return self._coll_mask

    def _grab_backdrop(self, x: int, y: int, w: int, h: int):
        """抓窗口背后一块**带留白**的桌面：返回 (padded 图, (gx, gy))；失败 (None, None)。

        留白是给拖动用的：窗口在留白范围内移动时，直接从缓存里裁当前窗口下面那块，
        位置永远是对的，不用每帧重抓（抓一次 6~20ms，拖动按 60fps 重抓不现实）。
        抓的时候临时 WDA 排除自己，抓完恢复。
        """
        if self._solid:
            if GLASS_DEBUG:
                print("[glass] solid mode: no capture", flush=True)
            return None, None
        fn = ctypes.windll.user32.SetWindowDisplayAffinity
        fn.argtypes = [wintypes.HWND, wintypes.DWORD]
        fn.restype = wintypes.BOOL
        try:
            hwnd = wintypes.HWND(self._hwnd_root())
        except Exception:
            return None, None
        pad = COLL_PAD
        vx, vy, vw, vh = self._vx, self._vy, self._vw, self._vh
        gx = max(vx, int(x) - pad)
        gy = max(vy, int(y) - pad)
        gr = min(vx + vw, int(x) + int(w) + pad)
        gb = min(vy + vh, int(y) + int(h) + pad)
        gw, gh = gr - gx, gb - gy
        if gw <= 0 or gh <= 0:
            return None, None
        if GLASS_DEBUG:
            print(f"[glass] grab {gx},{gy} {gw}x{gh}", flush=True)
        with self._grab_lock:
            prev = 0x11 if getattr(self, "_excluded", False) else 0
            if not fn(hwnd, 0x11):
                if GLASS_DEBUG:
                    print(f"[glass] WDA on failed err={ctypes.GetLastError()}", flush=True)
                return None, None
            try:
                # 调试（DSH_SEE_WDA=0）：dxcam 的帧来自常驻采集线程，WDA 才设下去时它拿到的
                # 还是旧帧（就是第 62 条的"叠加"根因）。调试时退回 mss —— 同步抓，WDA 已生效。
                img = None if DEBUG_NO_WDA else _dxcam_grab(gx, gy, gr, gb)
                if img is not None:
                    return _frost(img), (gx, gy)
                if self._sct is None:
                    # mss 10 起 `mss.mss()` 已弃用（会往日志里打 DeprecationWarning）
                    self._sct = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
                shot = self._sct.grab({"left": gx, "top": gy,
                                       "width": gw, "height": gh})
                if shot.size != (gw, gh):
                    if GLASS_DEBUG:
                        print(f"[glass] mss size {shot.size} != {(gw, gh)}", flush=True)
                    return None, None
                img = Image.frombytes("RGB", shot.size, shot.rgb)
                return _frost(img), (gx, gy)
            except Exception as exc:
                if GLASS_DEBUG:
                    print(f"[glass] grab failed: {exc!r}", flush=True)
                return None, None
            finally:
                fn(hwnd, prev)
                self._excluded = bool(prev)

    @staticmethod
    def _crop_bg(bg, origin, x, y, w, h):
        """从带留白的缓存里裁出窗口当前位置那块；超出缓存返回 None。"""
        if bg is None:
            return None
        left = int(x) - int(origin[0])
        top = int(y) - int(origin[1])
        if left < 0 or top < 0 or left + w > bg.width or top + h > bg.height:
            return None
        return bg.crop((left, top, left + w, top + h))

    def _collapsed_overlay(self, w: int, h: int):
        """窗口大小的 RGBA 遮罩层：形状内是 50% 色块，形状外涂 KEY（被抠成透明）。

        收起态改成「垫图 + 遮罩层」：垫图钉在桌面坐标里，拖动时只挪画布上的图，
        内容不会跟着窗口晃（2026-11-06 用户要求）。
        """
        n = getattr(self, "_notif", None)
        bub = tuple(n["bubble"]) if n else None
        key = (w, h, bub)
        if getattr(self, "_ovl_key", None) == key and getattr(self, "_ovl_img", None) is not None:
            return self._ovl_img
        img = Image.new("RGBA", (w, h), (1, 2, 3, 255))       # == KEY #010203
        d = ImageDraw.Draw(img)
        try:
            x0, y0, x1, y1 = self._geo.slabs[0][:4]
        except Exception:
            x0, y0, x1, y1 = 12, 12, w - 12, 66
        d.rounded_rectangle((x0, y0, x1, y1), radius=SLAB_RADIUS,
                            fill=(0, 0, 0, 128))
        if bub:
            bx0, by0, bx1, by1 = bub
            if by1 > by0 and bx1 > bx0:
                d.rounded_rectangle((bx0, by0, bx1, by1), radius=NOTIF_RADIUS,
                                    fill=(26, 46, 84, 128))
        self._ovl_img, self._ovl_key = img, key
        return img

    def _setup_collapsed_plain(self, c, w: int, h: int) -> None:
        """两窗折叠态的画布：什么都不铺，整块保持 KEY（透明 + 点击穿透）。

        玻璃由背后的垫板画；这里只清掉旧垫图/遮罩的引用，免得拖动同步去挪一张
        不存在的图（`_move_collapsed_backdrop` 见到 `_bg_item is None` 会直接返回）。
        """
        self._bg_photo = None
        self._bg_item = None
        self._bg = None
        self._ovl_photo = None
        self._coll_gen_shown = getattr(self, "_coll_gen", 0)

    def _setup_collapsed_layers(self, c, w: int, h: int) -> None:
        """收起态画面 = 带留白的垫图（屏幕坐标）+ 窗口大小的遮罩层。"""
        try:
            l, t, _r, _b = self._bbox()
        except Exception:
            l, t = self._x, self._y
        self._bg_photo = None
        self._bg_item = None
        bg = getattr(self, "_coll_bg", None)
        if bg is not None:
            try:
                self._bg_photo = ImageTk.PhotoImage(bg, master=c)
                self._bg_item = c.create_image(0, 0, anchor="nw",
                                               image=self._bg_photo)
            except Exception:
                self._bg_photo = None
                self._bg_item = None
        self._bg = self._bg_item
        try:
            self._ovl_photo = ImageTk.PhotoImage(self._collapsed_overlay(w, h),
                                                 master=c)
            c.create_image(0, 0, anchor="nw", image=self._ovl_photo,
                           tags=("ovl",))
        except Exception:
            self._ovl_photo = None
        self._move_collapsed_backdrop(l, t)
        self._coll_gen_shown = getattr(self, "_coll_gen", 0)

    def _move_collapsed_backdrop(self, x, y) -> None:
        """把垫图挪到「窗口在桌面上的位置」：内容钉在屏幕坐标里，不跟窗口走。"""
        item = getattr(self, "_bg_item", None)
        if item is None:
            return
        o = getattr(self, "_coll_bg_origin", (0, 0))
        try:
            self.canvas.coords(item, int(o[0]) - int(x), int(o[1]) - int(y))
        except Exception:
            pass

    def _schedule_backdrop_sync(self) -> None:
        """垫图的位移合到下一次 idle：和窗口移动同一拍上屏，不差一帧。"""
        if getattr(self, "_bd_sync_pending", False):
            return
        self._bd_sync_pending = True
        try:
            self.root.after_idle(self._sync_backdrop_now)
        except Exception:
            self._bd_sync_pending = False

    def _sync_backdrop_now(self) -> None:
        self._bd_sync_pending = False
        if not self._collapsed:
            return
        try:
            l, t, _r, _b = self._bbox()
        except Exception:
            return
        self._move_collapsed_backdrop(l, t)

    def _update_collapsed_backdrop(self, l, t) -> None:
        """换了新垫图：重建 PhotoImage、重新定位（整块上传，~10ms，别每帧做）。"""
        bg = getattr(self, "_coll_bg", None)
        if bg is None or getattr(self, "canvas", None) is None:
            return
        try:
            photo = ImageTk.PhotoImage(bg, master=self.canvas)
        except Exception:
            return
        self._bg_photo = photo
        item = getattr(self, "_bg_item", None)
        if item is None:
            self._layout()
            return
        try:
            self.canvas.itemconfigure(item, image=photo)
            self.canvas.tag_lower(item)
        except Exception:
            return
        self._move_collapsed_backdrop(l, t)
        self._coll_gen_shown = getattr(self, "_coll_gen", 0)

    def _grab_collapsed_bg(self) -> None:
        """抓一块带留白的垫图（收起 / 气泡出现 / 松手时用）。"""
        if GLASS_DEBUG:
            print(f"[glass] grab_collapsed_bg enter two_win={self._two_window_mode()}", flush=True)
        if self._two_window_mode():
            if GLASS_DEBUG:
                print("[glass] two-window mode: skip collapsed grab", flush=True)
            return          # 两窗模式没有垫图：玻璃在独立垫板里，不抓屏
        geo = self._geo
        try:
            l, t, _r, _b = self._bbox()
        except Exception as exc:
            if GLASS_DEBUG:
                print(f"[glass] bbox failed: {exc!r}", flush=True)
            return
        bg, origin = self._grab_backdrop(l, t, geo.width, geo.height)
        if bg is None:
            if GLASS_DEBUG:
                print("[glass] collapsed bg = None", flush=True)
            return
        if GLASS_DEBUG:
            print(f"[glass] collapsed bg = {bg.size}", flush=True)
        self._coll_bg, self._coll_bg_origin = bg, origin
        self._coll_gen = getattr(self, "_coll_gen", 0) + 1
        self._coll_need_grab = False

    def _refresh_collapsed(self, force: bool = False) -> None:
        """静止时定期重抓垫图：画面没变就只花一次抓屏，不重传图。"""
        if not self._collapsed or getattr(self, "_hidden", False):
            return
        if self._two_window_mode():
            return          # 两窗模式不维护垫图
        if PREVIEW or SNAPSHOT or self._solid:
            return
        now = time.time()
        if not force and now - getattr(self, "_coll_at", 0.0) < COLLAPSED_REFRESH:
            return
        self._coll_at = now
        geo = self._geo
        w, h = geo.width, geo.height
        try:
            l, t, _r, _b = self._bbox()
        except Exception:
            return
        bg, origin = self._grab_backdrop(l, t, w, h)
        if bg is None:
            return
        self._coll_bg, self._coll_bg_origin = bg, origin
        self._coll_gen = getattr(self, "_coll_gen", 0) + 1
        self._coll_need_grab = False
        crop = self._crop_bg(bg, origin, l, t, w, h)
        if crop is not None:
            prev = getattr(self, "_coll_prev", None)
            cur = np.asarray(crop, dtype=np.int16)
            if prev is not None and prev.shape == cur.shape:
                d = np.abs(cur - prev)
                if float(d.mean()) < 0.4 and int(d.max()) < 8:
                    self._coll_gen_shown = self._coll_gen   # 内容没变，不用重传
                    return
            self._coll_prev = cur
        self._update_collapsed_backdrop(l, t)

    def _apply_drag_cache(self, force: bool = False) -> None:
        """拖动中：后台抓到新垫图就换一次；窗口快出垫图边缘时**必须**换（不然会露空）。

        换图是整块上传（840×820 约 10ms），平时限速 ~80ms；加速拖动时窗口可能一瞬间
        跑出 160px 的留白，所以靠近边缘时不受限速约束。
        """
        if not self._collapsed:
            return
        if self._two_window_mode():
            return          # 两窗模式不维护垫图
        bg = getattr(self, "_coll_bg", None)
        if bg is None:
            return
        try:
            l, t, r, b = self._bbox()
        except Exception:
            return
        o = getattr(self, "_coll_bg_origin", (0, 0))
        margin = 40
        near_edge = (l - o[0] < margin or t - o[1] < margin
                     or (o[0] + bg.width) - r < margin
                     or (o[1] + bg.height) - b < margin)
        if not (force or near_edge):
            if getattr(self, "_coll_gen", 0) == getattr(self, "_coll_gen_shown", 0):
                return
            now = time.time()
            if now - getattr(self, "_drag_photo_at", 0.0) < 0.05:
                return
        self._drag_photo_at = time.time()
        self._update_collapsed_backdrop(l, t)

    def _start_drag_grab(self) -> None:
        """拖动时后台每 ~40ms 补抓一次桌面。

        拖动本身不抓屏（抓一次 6~20ms 会把拖动拖顿），但大气泡下背景不能一直冻着：
        用户实报「气泡出现后拖动还是延迟」。后台抓、主线程只负责裁+贴，互不打架。
        40ms 是用户定的：拖动本来就只拖一小会，CPU 高一点可以接受。
        """
        if self._two_window_mode():
            return          # 两窗模式拖动不抓屏：垫板固定材料，Tk 内容不动
        if getattr(self, "_drag_worker_alive", False):
            return
        try:
            self._hwnd_root()          # 先在主线程把句柄缓存好，线程里不再碰 Tk
        except Exception:
            return
        self._drag_worker_alive = True
        threading.Thread(target=self._drag_grab_loop, daemon=True).start()

    def _drag_grab_loop(self) -> None:
        try:
            while not self._stop.is_set():
                time.sleep(0.04)
                if not self._drag or not self._collapsed or self._stop.is_set():
                    break
                geo = self._geo
                try:
                    l, t, _r, _b = self._bbox()
                except Exception:
                    continue
                bg, origin = self._grab_backdrop(l, t, geo.width, geo.height)
                if bg is not None:
                    self._coll_bg, self._coll_bg_origin = bg, origin
                    self._coll_gen = getattr(self, "_coll_gen", 0) + 1
        except Exception:
            pass
        finally:
            self._drag_worker_alive = False

    # ---- 收起态「新消息」气泡（2026-11-06 用户要求） ----
    #
    # 收起时来一条 DSH 的新消息：主窗下方长出「头像 + 新消息 + 深蓝 50% 气泡」，
    # 气泡里是全文（不截断、没有展开按钮），文字白色、图片原样，图片可点开原尺寸。
    # 新消息直接顶掉旧的；点标题栏的展开（▾）就消失。
    # 气泡底同样用「抓屏背景 + 50% 深蓝预混」，所以整窗颜色和标题条是一套做法。

    def _notif_cap(self) -> int:
        """收起态气泡窗口的高度上限（口径 A，用户 2026-11-07 定）。

        取「展开态高度」`_saved_h`，让气泡底边正好压在展开窗的底边上；用户在收起态
        自己拖过边，就以拖出来的高度为准（`_notif_cap_override`，不写回展开高度）。
        最后再让屏幕底边兜底：窗口顶部在 `_y`，往下长不能越过屏幕。
        """
        cap = getattr(self, "_notif_cap_override", None) or self._saved_h or DEFAULT_H
        try:
            avail = (self._vy + self._vh) - self._y - 12
        except Exception:
            avail = cap
        return max(200, min(int(cap), int(avail)))

    def _compute_notif(self, msg):
        """把一条消息排成：segments、气泡 rect、视口、窗口高度。

        高度封顶（展开态高度 / 屏幕底边）。封不住的内容**不再从尾部删**，改为气泡
        内滚动查看（2026-11-07 用户要求：原来超长消息是被悄悄截断的）。
        段高统一对齐到行网格，滚动量恒为 `ls` 的整数倍 —— 文字永远不会出现半行。
        """
        if not msg:
            return None
        w = self._geo.width
        pad = NOTIF_PAD_X
        bx0, bx1 = NOTIF_MARGIN, w - NOTIF_MARGIN
        content_max = max(80, (bx1 - bx0) - 2 * pad)
        ls = max(1, self.fonts.get(11).metrics("linespace"))
        segs = []
        notif_is_user = str(msg.get("role") or "").lower() in ("user", "me", "human")
        for kind, payload in self._parse_blocks(str(msg.get("text") or ""),
                                                quote_blocks=notif_is_user):
            if kind in ("text", "q"):
                # 收起态气泡不做引用样式（只有主窗 / 回顾窗要竖条），但引文必须去掉 `>`
                body = payload.strip("\n")
                if not body.strip():
                    continue
                lines = self._seg_lines(body, content_max, keep_blank=True)
                while lines and not any(lines[-1]):
                    lines.pop()
                if not lines:
                    continue
                segs.append({"kind": "text", "lines": lines,
                             "h": len(lines) * ls})
                continue
            src = str(payload)
            if src.startswith(("http://", "https://")):
                got = self._img_state(src, content_max, NOTIF_IMG_H)
                size = ((got[1].width(), got[1].height())
                        if got and got[1] is not None else None)
            else:
                size = self._img_probe(src, content_max, NOTIF_IMG_H)
            if size is None:
                segs.append({"kind": "img", "src": src, "w": 0, "h": ls + 6,
                             "max_w": content_max, "max_h": NOTIF_IMG_H})
            else:
                segs.append({"kind": "img", "src": src, "w": size[0],
                             "h": size[1] + 10, "max_w": content_max,
                             "max_h": NOTIF_IMG_H})
        if not segs:
            return None
        for seg in segs:
            seg["h"] = max(ls, -(-int(seg["h"]) // ls) * ls)   # 向上取整到行高
        inner_h = sum(s["h"] for s in segs)
        bubble_top = NOTIF_TOP + 28 + NOTIF_GAP
        view_max = self._notif_cap() - bubble_top - 12 - NOTIF_PAD_Y * 2
        view_max = max(ls * NOTIF_MIN_LINES, view_max)
        view_h = min(inner_h, max(ls, (view_max // ls) * ls))
        bubble_h = view_h + NOTIF_PAD_Y * 2
        h = bubble_top + bubble_h + 12
        return {"msg": msg, "segs": segs, "ls": ls, "w": w, "h": h,
                "bubble": (bx0, bubble_top, bx1, bubble_top + bubble_h),
                "tx": bx0 + pad, "ty": bubble_top + NOTIF_PAD_Y,
                "view": (bx0 + pad, bubble_top + NOTIF_PAD_Y,
                         bx1 - pad, bubble_top + NOTIF_PAD_Y + view_h),
                "inner_h": inner_h, "view_h": view_h,
                "scroll_max": max(0, inner_h - view_h),
                "overflow": inner_h > view_h}

    def _show_notification(self, msg) -> None:
        if not self._collapsed or not msg:
            return
        self._notif_msg = msg
        self._notif_scroll = 0          # 新消息顶掉旧的：从开头读
        self._layout_notification()

    def _clear_notification(self) -> None:
        self._notif = None
        self._notif_msg = None
        self._hits.set_list("notif_img", [])
        self._notif_scroll = 0

    def _hide_notification(self) -> None:
        """立刻收回折叠态气泡、窗高回到折叠条。

        `_clear_notification` 只清状态，窗还停在气泡撑出来的高度上（`_layout_notification`
        把窗拉长过）；设置页关掉「折叠气泡」时要连窗一起缩回去，否则会留一截空框。
        """
        if getattr(self, "_notif_msg", None) is None and getattr(self, "_notif", None) is None:
            return
        self._clear_notification()
        if not self._collapsed:
            return
        self._sync_pos()
        w, h = self._geo.width, collapsed_height()
        self._defer_canvas_size = True
        try:
            self._set_geometry(Geometry.for_size(w, h))
        finally:
            self._defer_canvas_size = False
        self._grab_collapsed_bg()
        self._collapsed_frame = None
        self._coll_prev = None
        try:
            self.root.geometry(f"{w}x{h}+{self._x}+{self._y}")
        except Exception:
            pass
        self._layout()

    def _layout_notification(self) -> None:
        """按新消息重排：换几何 → 换窗高（往下长）→ 重抓底图 → 重画。"""
        if not self._collapsed or not getattr(self, "_notif_msg", None):
            return
        self._sync_pos()
        n = self._compute_notif(self._notif_msg)
        if n is None:
            return
        self._notif = n
        self._notif_scroll = max(0, min(int(getattr(self, "_notif_scroll", 0)),
                                        n["scroll_max"]))
        w, h = n["w"], n["h"]
        self._defer_canvas_size = True
        try:
            self._set_geometry(Geometry.for_size(w, h))
        finally:
            self._defer_canvas_size = False
        self._grab_collapsed_bg()
        self._collapsed_frame = None
        self._coll_prev = None
        try:
            self.root.geometry(f"{w}x{h}+{self._x}+{self._y}")
        except Exception:
            pass
        self._layout()

    def _draw_notification(self) -> None:
        """画头像 / 「新消息」/ 气泡内容；只画视口内的部分，超出靠滚动看。"""
        c = self.canvas
        try:
            dead = set(c.find_withtag("notif"))
            c.delete("notif")
        except Exception:
            dead = set()
        if dead:
            # item 删了，文字层还记着它们：顺手清掉，否则滚动多了缓存越积越大
            t = self.text
            t.items = [i for i in t.items if i not in dead]
            t._fixed.difference_update(dead)
            for i in dead:
                t._colors.pop(i, None)
                t._pending.pop(i, None)
        self._hits.set_list("notif_img", [])
        n = getattr(self, "_notif", None)
        if not self._collapsed or not n:
            return
        if self._avatar_img is not None:
            try:
                c.create_image(20, NOTIF_TOP, anchor="nw",
                               image=self._avatar_img, tags=("notif",))
            except Exception:
                pass
        self.text.draw(54, NOTIF_TOP + 14, "新消息", anchor="w", fill="#ffffff",
                       size=10, tags=("notif",), shadow=True, adapt=False,
                       per_char=False)
        self._draw_notif_hint()
        vx0, vy0, vx1, vy1 = n["view"]
        scroll = int(getattr(self, "_notif_scroll", 0))
        x = n["tx"]
        y = n["ty"] - scroll          # 内容坐标：屏幕 y = 内容 y - 滚动量
        ls = n["ls"]
        bx0, _by0, bx1, _by1 = n["bubble"]
        body_w = bx1 - bx0
        for seg in n["segs"]:
            if seg["kind"] == "text":
                for line in seg["lines"]:
                    if y + ls > vy0 and y < vy1:
                        self._draw_notif_runs(x, y, line)
                    y += ls
                continue
            got = self._img_state(seg["src"], seg["max_w"], seg["max_h"])
            pil = got[0] if got else None
            photo = got[1] if got else None
            if photo is None:
                if y + ls > vy0 and y < vy1:
                    self.text.draw(x, y, "[图片]", anchor="nw", fill="#cfe0f5",
                                   size=11, tags=("notif",), adapt=False,
                                   per_char=False)
            elif pil is not None and y + photo.height() > vy0 and y < vy1:
                # canvas image 不能裁剪：越界部分先 crop 再贴（第 42 条的同一套）
                top = max(0, int(vy0 - y))
                bot = max(0, int((y + photo.height()) - vy1))
                cut = (self._crop_photo(str(seg.get("src") or ""), pil, top, bot)
                       if (top or bot) else photo)
                if cut is not None:
                    ix = bx0 + max(0, (body_w - cut.width()) // 2)
                    iy = y + top
                    try:
                        c.create_image(ix, iy, anchor="nw", image=cut,
                                       tags=("notif",))
                        self._hits.add("notif_img",
                                       (ix, iy, ix + cut.width(), iy + cut.height()),
                                       str(seg.get("src") or ""))
                    except Exception:
                        pass
            y += seg["h"]
        if n["overflow"]:
            self._draw_notif_bar(n, scroll)

    def _draw_notif_hint(self) -> None:
        """「怎么关掉这条气泡」的提示（2026-11-07 用户要求）。

        跟「新消息」同一行，末尾的 ↑ 正对标题栏那颗展开按钮（▾ 的竖中线）——
        点它就收起、气泡跟着消失。**统一用精简句**（用户 23:1x 定：整句在窄窗会被
        截成「点击这个展…」，两种文案不如只用一种）；放不下就降字号，再不行才截断。
        """
        w = self._geo.width
        rect = self._hits.get("title_tri")
        tri_cx = ((rect[0] + rect[2]) / 2.0) if rect else (w - 91)
        cy = NOTIF_TOP + 14
        f10 = self.fonts.get(10)
        text = "要关闭预览气泡就点击这个"
        arrow = "↑"
        x0 = 54 + f10.measure("新消息") + 10            # 紧跟在「新消息」右边
        right = tri_cx - f10.measure(arrow) / 2.0 - 6   # 留 6px，别贴上箭头
        avail = right - x0
        size = 10
        for size in (10, 9, 8):
            if self.fonts.get(size).measure(text) <= avail:
                break
        else:
            size = 8
            text = self._fit_text(self.fonts.get(8), text, max(30, avail))
        self.text.draw(right, cy, text, anchor="e", fill="#dbe6f5", size=size,
                       tags=("notif",), shadow=True, adapt=False, per_char=False)
        self.text.draw(tri_cx, cy, arrow, anchor="center", fill="#ffffff",
                       size=max(11, size + 1), tags=("notif",), shadow=True,
                       adapt=False, per_char=False)

    def _draw_notif_bar(self, n, scroll: int) -> None:
        """气泡右侧细滚动条：只表示「还有多少、现在在哪」，不做拖拽。"""
        bx0, by0, bx1, by1 = n["bubble"]
        top = by0 + NOTIF_PAD_Y
        bot = by1 - NOTIF_PAD_Y
        track = max(1, bot - top)
        x = bx1 - 6
        try:
            self.canvas.create_line(x, top, x, bot, width=3, fill="#22304a",
                                    capstyle="round", tags=("notif",))
            thumb = max(24, int(track * n["view_h"] / max(1, n["inner_h"])))
            thumb = min(track, thumb)
            span = max(0, track - thumb)
            pos = (scroll / n["scroll_max"]) if n["scroll_max"] else 0.0
            y0 = top + int(span * max(0.0, min(1.0, pos)))
            self.canvas.create_line(x, y0, x, y0 + thumb, width=3,
                                    fill="#a8c0dd", capstyle="round",
                                    tags=("notif",))
        except Exception:
            pass

    def _notif_scroll_by(self, dy: int) -> bool:
        """滚气泡内容；到顶/到底也算「吃掉了这次滚轮」，别漏给背后看不见的列表。"""
        n = getattr(self, "_notif", None)
        if not self._collapsed or not n or not n.get("overflow"):
            return False
        cur = int(getattr(self, "_notif_scroll", 0))
        new = max(0, min(n["scroll_max"], cur + dy))
        if new == cur:
            return True
        self._notif_scroll = new
        self._draw_notification()
        return True

    def _draw_notif_runs(self, x, y, line) -> None:
        """气泡正文：白字 100%，粗体加粗；和主窗同一套折行宽度。"""
        cx = x
        for txt, style in line:
            if not txt:
                continue
            self.text.draw(cx, y, txt, anchor="nw", fill="#ffffff", size=11,
                           bold=(style == "b"), tags=("notif",),
                           shadow=False, adapt=False, per_char=False)
            cx += self._run_font(style).measure(txt)

    def _maybe_notify(self, msgs) -> None:
        """刚进来的消息里挑最后一条 DSH 消息 → 收起态显示气泡。

        折叠时弹不弹是用户选项（`see-now.json` 的 `collapsedBubble`，默认开）。
        **每条消息现读**：设置页点一下，下一条消息就按新值走，不用重启 DSH。
        """
        if not self._collapsed or not msgs:
            return
        if not notify_bubble_enabled(self._settings_read()):
            return
        last = None
        for m in msgs:
            if (m and str(m.get("role") or "") == "assistant"
                    and str(m.get("text") or "").strip()):
                last = m
        if last is not None:
            self._show_notification(last)

    # ---- 气泡布局 ----

    def _fit_lines(self, text, size, max_width, max_height) -> list[str]:
        """按框宽/框高折行并截断，避免文字溢出气泡。"""
        font = self.fonts.get(size)
        measure = font.measure
        ls = max(1, font.metrics("linespace"))
        max_lines = max(1, int(max_height // ls))
        no_start = "，。、；：！？）》」』…,.;:!?)]}"
        lines = []
        for para in str(text).splitlines() or [""]:
            cur = ""
            for ch in para:
                if not cur or measure(cur + ch) <= max_width:
                    cur += ch
                elif ch in no_start:
                    cur += ch          # 标点不能单独掉到下一行
                else:
                    lines.append(cur)
                    cur = ch
            lines.append(cur)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            last = lines[-1]
            while last and measure(last + "…") > max_width:
                last = last[:-1]
            lines[-1] = (last + "…") if last else "…"
        return lines or [""]

    def _message_shapes(self, shown):
        """按正文文字测量聊天气泡：**长句吃掉相邻的槽**，不越出既有槽位边界。

        2026-11-05 的两次踩坑：
          ① 原实现把四条槽写死 88px（`chat_layout`），气泡被夹住，长句只能截断；
          ② 第一版"自己算消息区坐标"的实现把**玻璃底板整块搞没了** —— `with_shapes`
             拿越界的盒子生成折射/底板贴图，整窗退化成全透明（进程活着、心跳在跳、
             屏幕上什么都没有）。所以现在只在槽位边界内分配。
        兜底：自适应路径**任何异常都退回 legacy**，并往窗口日志留一行。
        """
        try:
            if os.environ.get("DSH_BUBBLE_LEGACY") == "1":
                return self._message_shapes_legacy(shown)
            shapes, infos = self._message_shapes_adaptive(shown)
            if shown and not any(s[3] > s[1] for s in shapes[:MESSAGE_SLOTS]):
                raise RuntimeError("adaptive layout produced no bubble boxes")
            return shapes, infos
        except Exception as exc:
            if not getattr(self, "_bubble_err_logged", False):
                self._bubble_err_logged = True
                print("adaptive bubble layout failed, falling back to legacy:", repr(exc), flush=True)
            return self._message_shapes_legacy(shown)

    def _message_shapes_legacy(self, shown):
        """旧的四等分槽位布局（兜底路径）。"""
        w, h = self._geo.width, self._geo.height
        base = self._shapes(w, h)
        left, right = base[0][0], base[0][2]
        max_bubble = min(right - left, max(240, int((right - left) * 0.72)))
        min_bubble = min(110, max_bubble)
        pad = 18
        fbody = self.fonts.get(11)
        fstamp = self.fonts.get(9)
        ls = max(1, fbody.metrics("linespace"))
        shapes, infos = [], []
        for i in range(MESSAGE_SLOTS):
            if i >= len(shown):
                shapes.append((0, 0, 0, 0, 0))     # 没有这条消息：不画框
                continue
            msg = shown[i]
            x0, y0, x1, y1, _r = base[i]
            slot_h = y1 - y0
            is_user = str(msg.get("role") or "").lower() in ("user", "me", "human")
            stamp = str(msg.get("stamp") or "")
            stamp_h = fstamp.metrics("linespace") if stamp else 0
            body_avail = max(12, slot_h - stamp_h)
            content_max = max(80, max_bubble - 2 * pad)
            lines = self._fit_lines(msg.get("text") or "", 11, content_max, body_avail)
            inner = max([0] + [fbody.measure(line) for line in lines])
            bw = min(max_bubble, max(min_bubble, inner + 2 * pad))
            bh = min(body_avail, max(ls + 16, len(lines) * ls + 16))
            by0 = y0 + stamp_h
            by1 = min(y1, by0 + bh)
            if is_user:
                bx1 = right
                bx0 = bx1 - bw
                tx, ta = bx1 - pad, "ne"
            else:
                bx0 = left
                bx1 = bx0 + bw
                tx, ta = bx0 + pad, "nw"
            shape = (bx0, by0, bx1, by1, min(26, max(16, bh // 3)))
            shapes.append(shape)
            infos.append({
                "shape": shape, "is_user": is_user, "stamp": stamp,
                "tx": tx, "ta": ta, "lines": lines,
                "ty": by0 + max(4, (bh - len(lines) * ls) // 2),
                "stamp_y": y0, "ls": ls,
            })
        self._slot_roles = [bool(info.get("is_user")) for info in infos]
        shapes.extend(base[MESSAGE_SLOTS:])
        return shapes, infos

    def _message_shapes_adaptive(self, shown):
        """按文字需要的高度分配槽位：一条消息可以占相邻的好几格。

        所有盒子的边都落在既有槽位的边界上（`slots[top][1]` 与槽底），所以玻璃底板
        的生成范围不会变 —— 这是第一版越界实现弄坏整窗之后定下的硬约束。
        """
        w, h = self._geo.width, self._geo.height
        base = self._shapes(w, h)
        slots = [tuple(base[i]) for i in range(MESSAGE_SLOTS)]
        if not slots or slots[0][3] <= slots[0][1]:
            raise RuntimeError("no message slots")
        left, right = slots[0][0], slots[0][2]
        pad = 18
        fbody = self.fonts.get(11)
        fstamp = self.fonts.get(9)
        ls = max(1, fbody.metrics("linespace"))
        stamp_ls = max(0, fstamp.metrics("linespace"))
        max_bubble = min(right - left, max(240, int((right - left) * 0.72)))
        min_bubble = min(110, max_bubble)
        content_max = max(80, max_bubble - 2 * pad)

        def measure(msg):
            stamp = str(msg.get("stamp") or "")
            stamp_h = stamp_ls if stamp else 0
            lines = self._fit_lines(msg.get("text") or "", 11, content_max, 10 ** 6)
            body = max(ls + 16, len(lines) * ls + 16)
            return stamp, stamp_h, lines, body

        # 摘要模式：DSH 的气泡只显示两行，右下角给一个「展开 / 收回」小按钮；
        # 自己发的气泡不截断（自己的话一般就一两句，截了反而看不到自己说了什么）。
        expanded = getattr(self, "_expanded", None)
        shown_list = list(shown)
        if expanded is not None:
            for msg in shown_list:
                if str(msg.get("at") or "") == str(expanded):
                    shown_list = [msg]          # 展开时独占整个消息区
                    break

        picked = []          # 旧的在前，最新的在后
        bottom = MESSAGE_SLOTS - 1
        for msg in reversed(shown_list):
            if bottom < 0:
                break
            stamp, stamp_h, lines, body = measure(msg)
            key = str(msg.get("at") or "")
            is_user = str(msg.get("role") or "").lower() in ("user", "me", "human")
            is_open = expanded is not None and key == str(expanded)
            more = False
            if not is_user and not is_open and len(lines) > 2:
                more = True
                lines = lines[:2]
                last = lines[-1]
                while last and fbody.measure(last + "…") > content_max:
                    last = last[:-1]
                lines[-1] = (last + "…") if last else "…"
                # 给右下角那颗按钮留出高度，别让它压在文字上
                body = max(ls + 16, len(lines) * ls + 16) + 32
            need = stamp_h + body
            top = bottom
            while top > 0 and slots[bottom][3] - slots[top][1] < need:
                top -= 1
            span = slots[bottom][3] - slots[top][1]
            if span < need:
                room = span - stamp_h
                if room < ls + 16:
                    break
                if is_open:
                    # 展开也放不下（窗口太矮）：展开态自己带一个行偏移，滚轮往下翻，
                    # 不然"展开了却看不到后面的内容、滚动条又到底"（2026-11-05 实报）
                    cap = max(1, (room - 16) // ls)
                    start = max(0, min(getattr(self, "_expand_offset", 0),
                                       max(0, len(lines) - cap)))
                    self._expand_offset = start
                    self._expand_max = max(0, len(lines) - cap)
                    lines = lines[start:start + cap]
                    body = max(ls + 16, len(lines) * ls + 16)
                else:
                    self._expand_max = 0
                    lines = self._fit_lines(msg.get("text") or "", 11, content_max, room)
                    body = max(ls + 16, min(len(lines) * ls + 16, room))
            picked.append((msg, stamp, stamp_h, lines, body, top, more or is_open, key))
            bottom = top - 1
        picked.reverse()

        shapes = [(0, 0, 0, 0, 0) for _ in range(MESSAGE_SLOTS)]
        infos = []
        for i, (msg, stamp, stamp_h, lines, body, top, show_btn, key) in enumerate(picked):
            y0 = slots[top][1]
            is_user = str(msg.get("role") or "").lower() in ("user", "me", "human")
            inner = max([0] + [fbody.measure(line) for line in lines])
            bw = min(max_bubble, max(min_bubble, inner + 2 * pad))
            by0 = y0 + stamp_h
            by1 = by0 + body
            if is_user:
                bx1 = right
                bx0 = bx1 - bw
                tx, ta = bx1 - pad, "ne"
            else:
                bx0 = left
                bx1 = bx0 + bw
                tx, ta = bx0 + pad, "nw"
            shape = (bx0, by0, bx1, by1, min(26, max(16, body // 3)))
            shapes[i] = shape
            info = {
                "shape": shape, "is_user": is_user, "stamp": stamp,
                "tx": tx, "ta": ta, "lines": lines,
                "ty": (by0 + 8 if (show_btn and not is_user)
                       else by0 + max(4, (body - len(lines) * ls) // 2)),
                "stamp_y": y0, "ls": ls, "key": key,
            }
            if show_btn and not is_user:
                # 展开/收回按钮：气泡右下角，样式仿「发送」但更小
                info["btn"] = (bx1 - 78, by1 - 32, bx1 - 10, by1 - 6)
                info["btn_label"] = "收回" if str(expanded) == str(key) else "展开"
            infos.append(info)
        self._slot_roles = [bool(info.get("is_user")) for info in infos]
        shapes.extend(base[MESSAGE_SLOTS:])
        return shapes, infos

    # ---- 布局 ----

    def _ensure_entry(self) -> None:
        """Entry 只建一次：每次消息都销毁重建会丢输入法状态和草稿光标。"""
        if self._entry is not None:
            return
        # 2×2 的隐藏 Entry 只用来吃键盘/IME；背景和光标都必须和底板同色，
        # 否则会在输入框左上角漏出一个白点（2026-11-06 实报）。
        self._entry = tk.Entry(self.root, bg="#000000", fg="#000000",
                               insertbackground="#000000",
                               relief="flat", bd=0, font=self.fonts.spec(11),
                               insertwidth=1, highlightthickness=0)
        self._entry.bind("<KeyRelease>", self._on_input_key)
        # 按住方向键期间只有重复的 KeyDown（Windows 松手才发 KeyUp），
        # 补一条 root 级绑定，让移动过程也能实时重画（第 83 条）。
        self.root.bind("<KeyPress>", self._on_root_key, add="+")
        self._entry.bind("<Return>", self._send)
        # ↑/↓：展开态在折行的可见行之间走（单行时返回 None，走默认）
        self._entry.bind("<Up>", lambda _e: self._input_updown(-1))
        self._entry.bind("<Down>", lambda _e: self._input_updown(1))
        # Shift+↑/↓：按住 Shift 上下拉选区（2026-12-07；和原生多行输入框一致）
        self._entry.bind("<Shift-Up>", lambda _e: self._input_updown(-1, extend=True))
        self._entry.bind("<Shift-Down>", lambda _e: self._input_updown(1, extend=True))
        # 引用 chip 就是 Entry 文本里的一个占位字符：退格 / Delete / 选区删除由 Entry
        # 原生做掉，下一次 render 用 prune() 把不在文本里的 quote 清掉。
        self._entry.bind("<Control-v>", self._paste_image)
        self._entry.bind("<Control-V>", self._paste_image)
        self._entry.bind("<FocusIn>", lambda _e: self._on_input_focus(True))
        self._entry.bind("<FocusOut>", lambda _e: self._on_input_focus(False))

    def _image_dir(self) -> str:
        folder = os.path.join(os.environ.get("DSH_VIDEO_CACHE_DIR", "."), "images")
        os.makedirs(folder, exist_ok=True)
        return folder

    def _paste_image(self, _e=None):
        """Ctrl+V：剪贴板里是位图/图片文件就插成 `![图片](src)`，否则交回默认文字粘贴。

        悬浮窗里给 DSH 发图的入口：截图 → Ctrl+V，图片落到 `~/.dsh/see-now/images/`，
        消息正文里带本地路径（DSH 那边可以直接读这个路径）。
        """
        clip = None
        try:
            from PIL import ImageGrab
            clip = ImageGrab.grabclipboard()
        except Exception:
            clip = None
        exts = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")
        if isinstance(clip, list):
            for path in clip:
                if str(path).lower().endswith(exts):
                    self._insert_image(path)
                    return "break"
            return None
        if clip is not None:
            try:
                path = os.path.join(self._image_dir(),
                                    f"paste-{int(time.time() * 1000)}.png")
                clip.convert("RGB").save(path)
            except Exception:
                return None
            self._insert_image(path)
            return "break"
        return None

    def _insert_image(self, path: str) -> None:
        """输入框里只放一个短标记（[图片1]），真正发出去的还是 ![图片](路径)。

        2026-11-07 用户要求：完整路径+文件名在输入栏里太长，精简掉。
        """
        refs = getattr(self, "_img_refs", None)
        if refs is None:
            refs = self._img_refs = {}
        n = 1
        while f"[图片{n}]" in refs:
            n += 1
        token = f"[图片{n}]"
        refs[token] = f"![图片]({path})"
        self._insert_draft(token)

    def _expand_draft(self, text: str) -> str:
        """把草稿里的 [图片N] 换回 ![图片](路径)（发出去的内容一个字都不少）。"""
        for token, md in (getattr(self, "_img_refs", {}) or {}).items():
            if token in text:
                text = text.replace(token, md)
        return text

    def _insert_draft(self, text: str) -> None:
        try:
            # 程序里插字（引用 / 贴图）也是用户主动要输入，等同于点中输入框（2026-12-07）
            self._input_active = True
            self._entry.insert("insert", text)
            self._entry.focus_force()
            self._entry.icursor("end")
        except Exception:
            pass
        # 程序插字同样可能「焦点已经在 Entry 上」，一样补一次展开
        self._ensure_input_open()
        self._render_input()

    def _layout(self, seed: bool = False) -> None:
        """整窗重排：标题栏 + 气泡 + 输入区 + 滚动条，然后把上一帧贴回去。

        `seed=True` 时按新尺寸缩放上一帧先顶着（缩放/展开的过渡帧）。
        """
        if getattr(self, "_strip_active", False):
            return
        c = self.canvas
        geo = self._geo
        w, h = geo.width, geo.height
        t_start = time.perf_counter()
        c.delete("all")
        self.text.reset()
        if self._collapsed:
            if self._two_window_mode():
                # 两窗折叠态：画布保持 KEY（被 -transparentcolor 抠空），玻璃交给背后垫板
                self._setup_collapsed_plain(c, w, h)
            else:
                # 收起态：垫图 + 遮罩层（垫图钉在屏幕坐标，拖动只挪图）
                self._setup_collapsed_layers(c, w, h)
        else:
            self._bg = c.create_image(0, 0, anchor="nw")
            frame = self._last_frame
            if frame is not None and frame.size == (w, h):
                try:
                    self._img = ImageTk.PhotoImage(frame, master=c)
                    c.itemconfigure(self._bg, image=self._img)
                except Exception:
                    pass
            elif seed and self._last_frame is not None:
                preview = self._last_frame.resize((w, h), Image.Resampling.BILINEAR)
                try:
                    self._img = ImageTk.PhotoImage(preview, master=c)
                    c.itemconfigure(self._bg, image=self._img)
                except Exception:
                    pass
        if PREVIEW:
            c.create_rectangle(0, 0, w, h, fill="#0d131d", outline="", tags=("preview-bg",))
            c.tag_lower("preview-bg")

        self._draw_header()
        if self._collapsed:
            self._bind_header()
            if self._bg is not None:
                c.itemconfigure(self._bg, state="normal")
            self._bar = None
            if not self._plain:   # 纯色模式没有"玻璃高光"，这条线只会浮在标题上
                self._bar_len = max(72, int(w * BAR_FRAC))
                self._bar = c.create_line(w // 2 - self._bar_len // 2, BAR_Y,
                                          w // 2 + self._bar_len // 2, BAR_Y,
                                          width=BAR_THICK, fill=self._bar_color,
                                          capstyle="round")
            self._draw_notification()
            if self._two_window_mode():
                # 气泡 78↔188：垫板跟着长高/缩回；▾/✕ 判定区也是这次画的
                self._panel_update()
            self.text.refresh()
            return

        self._draw_feed()
        t_feed = time.perf_counter()
        self._draw_input()
        self._draw_history_bar()
        # 感官状态行：固定压在「分割线 ↔ 消息视口顶」那条带子里
        self._draw_focus_line()
        self._draw_scrollbar()
        self._bind_header()
        if TRACE:
            print(f"[trace] layout feed={(t_feed - t_start) * 1000:.0f}ms "
                  f"rest={(time.perf_counter() - t_feed) * 1000:.0f}ms", flush=True)
        c.tag_bind("send", "<Button-1>", self._send)
        c.tag_bind("inputzone", "<Button-1>", self._input_press)
        c.tag_raise("close")
        c.tag_raise("send")

        self._bar = None
        if not self._plain:       # 纯色模式没有"玻璃高光"，这条线只会浮在标题上
            self._bar_len = max(72, int(w * BAR_FRAC))
            self._bar = c.create_line(w // 2 - self._bar_len // 2, BAR_Y,
                                      w // 2 + self._bar_len // 2, BAR_Y,
                                      width=BAR_THICK, fill="#b8cbe0", capstyle="round")
        self._bar_color = "#b8cbe0"
        self.text.refresh()

    def _read_bound_session(self) -> str:
        """`~/.dsh/see-now.json` 里绑定的会话短 ID（前 8 位），标题栏用。"""
        sid = bound_sid_full()
        if sid.startswith("session-"):
            sid = sid[len("session-"):]
        return sid[:8]

    def _draw_header(self) -> None:
        c = self.canvas
        w = self._geo.width
        # 标题栏左边这颗点表示**感官状态**（2026-11-09 起四态）：
        # 绿=实时视觉 + 听觉、橙=仅开启视觉、蓝=仅开启听觉、灰=未启用；
        # 文案与颜色都出自 `_focus_info()`，这颗点只取色，别再写死一份。
        # 麦克风开关挪到输入栏图标右边那颗小点，见 `_draw_mic_dot`。
        _label, dot = self._focus_info()
        edge = self.FOCUS_EDGE.get(dot, "#4a5563")
        # 标题栏玻璃是 y=12..66，中心 39；右边 ▾/✕ 也在 38。点、名字、状态必须
        # 同一条水平中线，且字号要能完整落在条内，不能压到气泡区。
        # pad：「关联变更」输入行打开时整条标题栏往下挪 pad，屏幕位置不变。
        pad = getattr(self, "_pad", 0)
        cy, dot_x, title_x = 38 + pad, 54, 68
        c.create_oval(dot_x - 9, cy - 9, dot_x + 9, cy + 9,
                      outline=edge, width=1,
                      tags=("header",))
        c.create_oval(dot_x - 4, cy - 4, dot_x + 4, cy + 4, fill=dot, outline="",
                      tags=("header",))
        name = self.name[:10]
        # 条数只数看得见的：被隐藏的条目不再出现在流里，写在这里会自相矛盾
        hid = self._hidden_keys()
        vis = sum(1 for m in self.feed.messages
                  if msg_key(m.get("sid") or "", m.get("at")) not in hid)
        count = f"{vis} 条"
        # 状态（「录音中」/ 错误 / 复制结果）**单独画在条数右边**，不并进 count：
        # 并进去会把 `count_w` 撑大，布局判定放不下就整块 count 都不画
        # （2026-12-07 用户实报：开麦时连「18 条」一起消失）。
        status = str(self.feed.status or "").strip()
        label = "本插件设置"
        f16, f11, f10 = (self.fonts.get(16, True), self.fonts.get(11),
                         self.fonts.get(10))
        tw = f10.measure(label)
        bx1 = w - 140
        bx0 = bx1 - (tw + 18)
        sid = getattr(self, "_bound_sid", "")
        # 窄窗降级顺序（2026-11-06 实报「窗口很小时文字飞出框」）：
        # 会话全称 → 只留短 ID → 连条数一起让位 → 名字自己截断。
        # 以前这里全是绝对坐标，480 宽时会话文字直接从名字上压过去。
        right_edge = bx0 - 14
        full_sid = f"【当前关联会话：{sid}】" if sid else None
        short_sid = sid or None
        count_w = f11.measure(count)
        name_w = f16.measure(name)
        # 展开态标题栏还要放一颗「收回」（52 宽 + 间距）：排会话文字时先把它扣出来，
        # 否则窄窗里它会被 `_chip_limit` 判定撞车而**整个不画** —— 展开后就没有收回入口了
        # （2026-11-06 实报：697 宽展开一条后只能重启窗口）。
        # 展开态的「收回」已经挪到那条消息的时间戳右边（`_paint_bubbles`），
        # 标题栏不再为它让位。
        chip_reserve = 0
        chosen = None
        # 状态优先（2026-12-07 用户定）：窄窗时先给「录音中」这类状态让出宽度，
        # 会话 ID 放不下就截断 / 省略 —— 而不是把状态截成「麦…」。
        st_w = (f11.measure(status[:12]) + 8) if status else 0
        for cand in ((full_sid, short_sid) if sid else (None,)):
            if cand is None:
                continue
            for with_count in (True, False):
                sid_w = f10.measure(cand)
                limit = right_edge - sid_w - 12 - st_w
                need = (title_x + name_w + ((10 + count_w) if with_count else 0)
                        + chip_reserve)
                if need <= limit:
                    chosen = (cand, with_count)
                    break
            if chosen:
                break
        if chosen is None:
            # 连短 ID 都塞不下（480 宽就是这种）：先保条数，把 ID 截成「4f1ebd…」；
            # 条数也让不出来时，再让条数走、ID 独占剩下的宽度。
            avail = (right_edge - 12 - (title_x + name_w + 10 + count_w)
                     - chip_reserve - st_w)
            if sid and avail >= 60:
                chosen = (self._fit_text(f10, sid, avail), True)
            else:
                avail = (right_edge - 12 - (title_x + name_w)
                         - chip_reserve - st_w)
                if sid and avail >= 55:
                    chosen = (self._fit_text(f10, sid, avail), False)
                else:
                    chosen = (None, False)
        sid_text, show_count = chosen
        limit = (right_edge - (f10.measure(sid_text) + 12)) if sid_text else (bx0 - 12)
        name = self._fit_text(f16, name, limit - title_x - (count_w + 10 if show_count else 0))
        self.text.draw(title_x, cy, name, anchor="w", fill="#f7fbff", size=16,
                       bold=True, tags=("header", "title"))
        nx = title_x + f16.measure(name) + 10
        # 会话 ID 从 `bx0-14` 往左按 anchor="e" 排：它的左边界要先扣掉自己的宽度，
        # 上版只算到设置按钮左缘，状态就叠在「3d27528e」上了（2026-12-07 实报）。
        sid_left = (bx0 - 14) - (f10.measure(sid_text) if sid_text else 0) - 12
        if show_count:
            st_w = f11.measure(status) if status else 0
            sx = nx + count_w + 8
            if status and sx + st_w > sid_left:
                # 放不下两个：**状态优先、条数让位**（2026-12-07 用户定）。
                avail = max(0, sid_left - nx)
                if avail >= 30:
                    st = self._fit_text(f11, status[:12], avail)
                    self.text.draw(nx, cy, st, anchor="w",
                                   fill="#ffb4b4", size=11, tags=("header",))
            else:
                self.text.draw(nx, cy, count, anchor="w",
                               fill="#dbe6f5", size=11, tags=("header",))
                if status:
                    self.text.draw(sx, cy, status[:12], anchor="w",
                                   fill="#ffb4b4", size=11, tags=("header",))
        elif status:
            # 连条数都放不下（窄窗）：状态照样优先显示（2026-12-07 用户定）。
            avail = max(0, sid_left - nx)
            if avail >= 30:
                st = self._fit_text(f11, status[:12], avail)
                self.text.draw(nx, cy, st, anchor="w",
                               fill="#ffb4b4", size=11, tags=("header",))
        # ▾ 展开/收起：2026-11-06 用户要求「和 ✕ 一样大」+「实际是收起时用正三角」。
        # 字形 ▾ 在同等字号下只有 ✕ 一半的视觉高度，改成 Canvas 实心三角，宽高都能对齐，
        # 点击区也跟着变成一整块。方向跟着当前动作走：正常态=收起→▴，收起态=展开→▾。
        # 2026-11-06 用户要求「加大一点」：三角 16×13 → 22×17，✕ 13 → 18 号字。
        tri_cx = w - 91
        try:
            if getattr(self, "_collapsed", False):
                tri = (tri_cx - 11, cy - 9, tri_cx + 11, cy - 9, tri_cx, cy + 10)
            else:
                tri = (tri_cx - 11, cy + 9, tri_cx + 11, cy + 9, tri_cx, cy - 10)
            c.create_polygon(*tri, fill="#ffffff", outline="",
                             tags=("header", "collapse"))
        except Exception:
            pass
        self.text.draw(w - 58, cy, "✕", anchor="w", fill="#ffffff", size=18,
                       tags=("header", "close"))
        # 判定范围跟着放大：原来按字形算（三角 16×13、✕ 只有一个字宽），
        # 现在各给一整块矩形，由 `_press` 先判 —— 见 2026-11-06 用户要求。
        self._hits.put("title_tri", (tri_cx - 18, cy - 19, tri_cx + 18, cy + 19))
        self._hits.put("title_close", (w - 70, cy - 19, w - 26, cy + 19))
        # 右侧排布：会话文字 | 【关联变更】| ▾ | ✕。原来会话文字贴到 w-112，
        # 和 ▾ 之间只有 18px，塞不下按钮 —— 整体左移给按钮腾位。
        # 胶囊宽度按文字实测宽 + 左右各 9px：框正好裹住四个字，不空也不裁（2026-11-05 用户要求）
        if sid_text:
            self.text.draw(bx0 - 14, cy, sid_text, anchor="e",
                           fill="#ffffff", size=10, tags=("header", "sessionid"))
        try:
            # 上下各留 15px（原来 11px 太薄，用户要求再高一点）
            # 2026-12-06：这颗从「关联变更」改成「本插件设置」——点它开/收设置卡；
            # 卡片开着时保持高亮（原来高亮的是输入行最右那颗胶囊，那颗已经没了）。
            _set_open = bool(getattr(self, "_settings", None))
            c.create_polygon(self._rounded_points(bx0, cy - 15, bx1, cy + 15, 10, 4),
                             fill=("#17324f" if _set_open else "#000000"),
                             outline=(BTN_EDGE_ON if _set_open else BTN_EDGE), smooth=True,
                             tags=("header", "setbtn", "setbtnbg"))
            self.text.draw((bx0 + bx1) // 2, cy, label, anchor="center",
                           fill="#ffffff", size=10, tags=("header", "setbtn"))
            self._hits.put("setbtn", (bx0, cy - 15, bx1, cy + 15))
        except Exception:
            self._hits.put("setbtn", None)
        # 标题栏与消息区之间的装饰分割线：标题条下沿 66+pad、消息区 104+pad，
        # 落在 78+pad 上正好居中；两端内缩，不做成整窗宽
        try:
            dy = cy + 40
            c.create_line(40, dy, w - 40, dy, fill="#ffffff", width=1,
                          tags=("header", "divider"))
        except Exception:
            pass
        # 「收回」放标题栏：气泡右下角那颗在展开态会被正文压住，长消息还得滚到底才够得着
        self._chip_x = nx + 14 + (count_w if show_count else 0)
        self._chip_cy = cy
        self._chip_limit = limit      # 右边到这儿为止（会话文字/胶囊的左缘）
        self._refresh_chip()

    def _refresh_chip(self) -> None:
        """「收回」现在画在展开那条气泡的时间戳右边（2026-11-06 用户要求 ⑤）。

        标题栏不再放这颗胶囊；这里只负责清掉旧版残留。`collapse` 那格交给
        `_paint_bubbles` 管（它每次重画都会重建），**不能在这里清** ——
        `_toggle_expand` 是先重画气泡、再调这里的。
        """
        try:
            self.canvas.delete("chip")
        except Exception:
            pass

    def _refresh_header(self) -> None:
        """只重画标题栏：绑定会话变了、条数变了，都不该整窗重排。"""
        try:
            self.canvas.delete("header")
            self._draw_header()
            self.text.refresh()
        except Exception as exc:
            print("header refresh failed:", repr(exc), flush=True)

    def _poll_bound_session(self) -> None:
        """每 2 秒看一眼 `see-now.json` 的 `session`，变了就切聊天流 + 重画标题栏。

        绑定现在由插件热读（改完不用重载插件），窗里这几个字必须跟着变 ——
        否则"我明明改了绑定"和"窗上还写着旧 id"会同时成立。

        2026-11-06：绑定也是"哪个会话的记录算主对话"的开关。变了就 `feed.set_sid()`
        整份重读 —— 主窗只留新会话的；旧的仍在 chat.jsonl 里，进【历史记录】。
        """
        now = time.time()
        if now - getattr(self, "_sid_at", 0.0) < 2.0:
            return
        self._sid_at = now
        # 同一拍里看一眼标题源（DSH 改名、窗口改名都会让签名变）
        self._poll_titles()
        try:
            full = bound_sid_full()
        except Exception:
            return
        if full == getattr(self, "_bound_full", ""):
            return
        self._bound_full = full
        self._bound_sid = self._read_bound_session()
        self._touch_group(full)
        if full:
            self._announce_bind(full)
        self.feed.set_sid(full)
        self._refresh_feed()
        try:
            print(f"[bind] sid={full[:20]} feed_msgs={len(self.feed.messages)} "
                  f"pos={self.feed._pos} size={CHAT_FILE.stat().st_size}",
                  flush=True)
        except Exception:
            pass

    # ---- 历史记录：分组元数据 ----

    def _groups_file(self) -> Path:
        return CHAT_FILE.with_name("session-groups.json")

    def _read_groups(self) -> dict:
        """{sid: boundAt}；文件坏了就当空的，不影响主流程。"""
        try:
            data = json.loads(self._groups_file().read_text(encoding="utf-8"))
        except Exception:
            return {}
        out = {}
        for g in (data.get("order") or []):
            if not isinstance(g, dict) or not g.get("sid"):
                continue
            try:
                out[str(g["sid"])] = int(g.get("boundAt") or g.get("lastAt") or 0)
            except Exception:
                out[str(g["sid"])] = 0
        return out

    def _touch_group(self, sid: str, at: int | None = None) -> None:
        """记一笔"这个会话什么时候被关联"。历史列表的排序用它。"""
        sid = (sid or "").strip()
        if not sid:
            return
        now = int(at if at is not None else time.time() * 1000)
        try:
            data = {}
            p = self._groups_file()
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8")) or {}
                except Exception:
                    data = {}
            order = [g for g in (data.get("order") or []) if isinstance(g, dict) and g.get("sid")]
            for g in order:
                if g.get("sid") == sid:
                    g["boundAt"] = now
                    break
            else:
                order.append({"sid": sid, "boundAt": now})
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"order": order}, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, p)
        except Exception as exc:
            print("group write failed:", repr(exc), flush=True)

    def _history_sessions(self) -> list[dict]:
        """除当前会话外的所有历史分组：[{sid, short, count, lastAt, boundAt}]，最近关联在前。

        2026-11-06：迁移时有一条 `say` 在会话日志里查不到（窗里说的话不进会话记录），
        它没有 `sid` —— 单列成「未归属」，不许默默丢掉。
        """
        cur = getattr(self, "_bound_full", "")
        hid = self._hidden_keys()
        stats: dict[str, dict] = {}
        # 解析走 `_chat_entries()` 的缓存：滚一格重画一次，不能每次重读 1.7 MB
        for e in self._chat_entries():
            if e.get("role") == "meta":
                continue
            sid = str(e.get("sid") or "")
            if sid == cur:
                continue
            if hid and msg_key(sid, e.get("at")) in hid:   # 隐藏的不计数（2026-11-06）
                continue
            g = stats.setdefault(sid, {"sid": sid, "count": 0, "lastAt": 0})
            g["count"] += 1
            try:
                g["lastAt"] = max(g["lastAt"], int(e.get("at") or 0))
            except Exception:
                pass
        bound = self._read_groups()
        titles = self._session_titles()
        out = []
        for sid, g in stats.items():
            if not sid:
                out.append({"sid": "", "short": "未归属", "title": "",
                            "count": g["count"], "lastAt": g["lastAt"], "boundAt": 0})
                continue
            short = sid[len("session-"):][:8] if sid.startswith("session-") else sid[:8]
            out.append({"sid": sid, "short": short,
                        "title": titles.get(sid) or "",
                        "count": g["count"], "lastAt": g["lastAt"],
                        "boundAt": bound.get(sid) or g["lastAt"]})
        out.sort(key=lambda g: g["boundAt"], reverse=True)
        return out

    def _local_titles(self) -> dict:
        """窗口自己改的标题：{完整 sid: {"title": str, "at": ms}}。

        老格式是 `{sid: 标题}`（没有时间戳）：读的时候补 `at=0`，于是 DSH 镜像里
        任何一条都会盖过它 —— 迁移后这正是想要的（DSH 是真源，窗口只留自己的记录
        当后备）。
        """
        try:
            st = TITLES_FILE.stat()
            sig = ("local", st.st_mtime_ns, st.st_size)
        except OSError:
            return {}
        if sig == getattr(self, "_titles_sig", None):
            return {k: dict(v) for k, v in getattr(self, "_titles_cache", {}).items()}
        out = {}
        try:
            data = json.loads(TITLES_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, dict):
                    title = str(v.get("title") or "").strip()
                    at = int(v.get("at") or 0)
                else:
                    title, at = str(v or "").strip(), 0
                if title:
                    out[str(k)] = {"title": title, "at": at}
        self._titles_sig, self._titles_cache = sig, out
        return {k: dict(v) for k, v in out.items()}

    def _sync_titles(self) -> dict:
        """插件写的 DSH 标题镜像：{完整 sid: {"title", "source", "at"}}（只读）。"""
        try:
            st = TITLES_SYNC.stat()
            sig = ("sync", st.st_mtime_ns, st.st_size)
        except OSError:
            return {}
        if sig == getattr(self, "_sync_sig", None):
            return {k: dict(v) for k, v in getattr(self, "_sync_cache", {}).items()}
        out = {}
        try:
            data = json.loads(TITLES_SYNC.read_text(encoding="utf-8"))
            for sid, v in (data.get("titles") or {}).items():
                if not isinstance(v, dict):
                    continue
                title = str(v.get("title") or "").strip()
                if not title:
                    continue
                out[str(sid)] = {"title": title, "source": str(v.get("source") or ""),
                                 "at": int(v.get("at") or 0)}
        except Exception:
            out = {}
        self._sync_sig, self._sync_cache = sig, out
        return {k: dict(v) for k, v in out.items()}

    def _titles_detail(self) -> dict:
        """合并本地与 DSH 镜像，按 `at` 取新者：{sid: {title, at, source}}。

        时间戳是唯一裁判：两边都改了名时，谁改得晚听谁的；本地的老格式（`at=0`）
        自然输给 DSH 镜像。
        """
        merged = {}
        for sid, v in self._local_titles().items():
            merged[sid] = {"title": v["title"], "at": int(v["at"]), "source": "local"}
        for sid, v in self._sync_titles().items():
            cur = merged.get(sid)
            if cur is None or int(v["at"]) >= cur["at"]:
                merged[sid] = {"title": v["title"], "at": int(v["at"]),
                               "source": v.get("source") or "dsh"}
        return merged

    def _session_titles(self) -> dict:
        """回顾列表显示的标题：{完整 sid: 标题}（DSH 与本地已合并）。"""
        return {sid: v["title"] for sid, v in self._titles_detail().items()}

    def _save_titles(self, titles: dict) -> None:
        """写本地标题；值统一成 {"title", "at"}（改名时一律带时间戳）。"""
        try:
            tmp = TITLES_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(titles, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, TITLES_FILE)
        except Exception as exc:
            print("titles save failed:", repr(exc), flush=True)
        self._titles_sig = None

    # ---- 标题同步（2026-11-09 用户要求） ----
    #
    # DSH 是真源：会话日志里最新的 `session/title`。插件把事件写成 `title-sync.json`
    # 镜像，窗口这边只读它；窗口里改的标题反过来写 `title-request.json`，插件调
    # `sessionController.rename` 写回 DSH（左侧栏跟着变）。**不要**自己往会话日志塞
    # 事件 —— 那是 zstd 追加流，进不了客户端投影。

    def _poll_titles(self) -> None:
        """每 2 秒看一次标题源变了没有（`_poll_bound_session` 里调）。

        变了就做两件事：① 当前绑定会话的标题若被**用户**改过，主窗补一条居中系统
        提示（自动生成的标题不弹，否则每轮都吵）；② 回顾窗停在列表页时重画。
        """
        sig = []
        for p in (TITLES_FILE, TITLES_SYNC):
            try:
                st = p.stat()
                sig.append((st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append(None)
        sig = tuple(sig)
        first = not hasattr(self, "_titles_seen_sig")
        if sig == getattr(self, "_titles_seen_sig", None):
            return
        self._titles_seen_sig = sig
        detail = self._titles_detail()
        prev = getattr(self, "_titles_last", None)
        self._titles_last = detail
        bound = getattr(self, "_bound_full", "")
        prev_bound = getattr(self, "_titles_bound", None)
        self._titles_bound = bound
        # 开窗第一拍、或刚换绑：只记基线，不为"旧标题"弹气泡
        if first or prev is None or prev_bound != bound:
            return
        cur = detail.get(bound) if bound else None
        if not cur:
            return
        before = (prev.get(bound) or {}).get("title")
        if cur["title"] != before and cur.get("source") == "user":
            append_notice(f"会话标题已改为「{cur['title']}」", bound)
            self._refresh_feed()
        st = self._hist
        if st and st.get("page") == "list":
            try:
                self._hist_redraw()
            except Exception as exc:
                print("titles redraw failed:", repr(exc), flush=True)

    def _request_title_sync(self, sid: str, title: str) -> None:
        """请插件把标题写回 DSH（插件轮询这个文件 → `sessionController.rename`）。

        写的是"待办"不是"结果"：DSH 没开时文件留着，插件下次加载补做。
        """
        rid = int(time.time() * 1000)
        try:
            tmp = TITLE_REQUEST.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"id": rid, "sid": sid, "title": title},
                                      ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, TITLE_REQUEST)
        except Exception as exc:
            print(f"[title] request write failed: {exc!r}", flush=True)
            return
        self.root.after(2500, lambda: self._check_title_sync(rid, sid, title))

    def _check_title_sync(self, rid: int, sid: str, title: str) -> None:
        """2.5 秒后看回执：失败在主窗说一句；没回执 = 排队（DSH 没开或插件没加载）。"""
        try:
            res = json.loads(TITLE_RESULT.read_text(encoding="utf-8"))
        except Exception:
            res = None
        if not res or int(res.get("id") or 0) != rid:
            print(f"[title] queued (no plugin): {sid[:16]} -> {title}", flush=True)
            return
        if res.get("ok"):
            print(f"[title] synced to DSH: {sid[:16]} -> {title}", flush=True)
            return
        err = str(res.get("error") or "未知错误")
        print(f"[title] sync failed: {sid[:16]} -> {title}: {err}", flush=True)
        append_notice(f"「{title}」只改了浮窗：DSH 同步失败（{err}）")
        self._refresh_feed()

    def _history_entries(self, sid: str) -> list[dict]:
        """chat.jsonl 里属于 `sid` 的最近 500 条，按 `at` 排序后返回。

        回填把旧条目追加在文件尾：原来的「按写入顺序取最后 500 条」会挑中最旧
        的那批，把最近的挤出回顾页。所以必须先过滤、再按 `at` 排、最后取尾部；
        同一毫秒的条目保持写入顺序（Python 的 sort 是稳定的）。
        """
        try:
            entries = self._chat_entries()
        except Exception:
            return []
        hid = self._hidden_keys()          # 循环外问一次：它是 stat 缓存，但别问 4000 遍
        out = []
        for e in entries:
            if str(e.get("sid") or "") != sid or e.get("role") == "meta":
                continue
            if msg_key(sid, e.get("at")) in hid:
                continue
            out.append(e)
        out.sort(key=lambda e: int(e.get("at") or 0))
        return out[-500:]

    def _bind_header(self) -> None:
        c = self.canvas
        # ▴/▾ 与 ✕ 不再用 tag_bind：字形本身太小，判定范围要按整块矩形放大
        # （2026-11-06 用户要求），统一放到 `_press` 里判。
        # 双击改名：单击要留给「按住标题拖动窗口」，两者不能抢同一个事件
        c.tag_bind("title", "<Double-Button-1>", self._edit_title)

    # 消息区改成独立视口 + 自然高度列表；False = 回滚到四槽布局（2026-11-05）
    FEED_LIST = True

    def _draw_feed(self) -> None:
        if self.FEED_LIST:
            self._draw_feed_list()
        else:
            self._draw_feed_slots()

    def _draw_feed_list(self) -> None:
        """一屏一个视口：气泡按自然高度排成一条列表，滚轮只改偏移重画可见部分。

        2026-11-05 的教训：上一版把底图/几何绑在气泡盒子上，滚一次就重算
        `with_shapes` + 底图 + 全部文字，滚轮必然顿。现在 `geo.shapes` 固定成四个
        占位槽，滚动只 delete/recreate `bubbles` 这组 canvas 图元。
        """
        w, h = self._geo.width, self._geo.height
        # 隐藏过的气泡不参与排版（2026-11-06 用户要求：只扣浮窗的显示，不动会话记录）
        hid = self._hidden_keys()
        shown = [m for m in self.feed.messages
                 if msg_key(m.get("sid") or "", m.get("at")) not in hid]
        geo = self._geo
        base = self._shapes(w, h)
        view_top = base[0][1]
        view_bottom = base[MESSAGE_SLOTS - 1][3]
        self._view = (view_top, view_bottom)
        t_m0 = time.perf_counter()
        entries, total_h = self._measure_feed(shown, view_top, view_bottom)
        t_m1 = time.perf_counter()
        self._feed_entries = entries
        self._feed_total = total_h
        view_h = max(1, view_bottom - view_top)
        self._scroll_max = max(0, total_h - view_h)
        if self._expanded is not None:
            self._follow_bottom = False
            # 不重置 `_scroll_px`：异步图片加载完会重绘一次，重置就会跳回顶部
        elif getattr(self, "_follow_bottom", True):
            self._scroll_px = self._scroll_max
        self._scroll_px = max(0, min(self._scroll_max, self._scroll_px))
        self._scroll_target = self._scroll_px

        # shapes 固定：四个占位槽 + 输入框/发送。滚动期间不能再变，
        # 否则 `_work` 会按 key 重画整块底图（滚轮顿的根因）。
        shapes = tuple(base)
        plate = bool(shown)
        if tuple(geo.shapes) != shapes or geo.plate != plate:
            with self._geo_lock:
                self._set_geometry(geo.with_shapes(shapes, plate=plate))
        self._paint_bubbles(w)
        if TRACE:
            print(f"[trace] feed measure={(t_m1 - t_m0) * 1000:.0f}ms "
                  f"paint={(time.perf_counter() - t_m1) * 1000:.0f}ms "
                  f"msgs={len(shown)}", flush=True)
        if not shown:
            self.text.draw(w // 2, view_top + view_h // 2,
                           "在这里跟它说话 · 滚轮翻历史", anchor="center",
                           fill="#8e9db2", size=12, tags=("bubbles",))

    # 图片识别：markdown 语法与裸路径/URL 都认
    IMG_MD = re.compile(r'!\[([^\]]*)\]\(([^)]+)\)')
    # 行内代码区间：里面的 `![...](...)` 是示例文字，不参与图片识别（2026-11-06）
    CODE_SPAN = re.compile(r'`[^`\n]+`')
    # 裸地址只认**带图片扩展名**的：以前任何 URL 都当图，回复里贴个
    # `https://github.com/new` 就会去下 HTML、PIL 打不开、缓存成失败，
    # 下一次重排把主窗画成空白（2026-11-09 实报）。普通链接留在正文里当文字。
    IMG_RAW = re.compile(
        r'(?<![\w(])((?:https?://[^\s<>"\u3000）)]+?'
        r'\.(?:png|jpe?g|gif|webp|bmp)(?:\?[^\s<>"\u3000）)]*)?)'
        r'|[A-Za-z]:\\[^\s<>"\u3000）)]+\.(?:png|jpe?g|gif|webp|bmp))', re.I)

    def _parse_blocks(self, text, quote_blocks=False):
        """把消息正文切成 [("text", 文本) | ("img", 地址) | ("q", 引用文字)]。

        2026-11-06：**行内代码里的 `![...](...)` 是示例文字，不当图片。**
        5073c65e 22:43:15 那条回复用 `` `![图片](本地路径)` `` 解释链路，被当成
        真图片渲染成 `[图片]`，用户追问后才发现 —— 解析时必须先认出代码区间。

        2026-11-26：`quote_blocks=True` 时先按 DSH 的 `quoteRule` 切出引用块
        （`("q", 去掉 "> " 的原文)`），再对普通文本跑图片识别。**只对 user 气泡传 True**；
        assistant 正文里的 `>` 维持原样显示。
        """
        segments = split_quote_blocks(text) if quote_blocks else [("text", text)]
        out = []
        for kind, payload in segments:
            if kind == "q":
                out.append(("q", payload))
            else:
                out.extend(self._parse_image_blocks(payload))
        return out

    def _parse_image_blocks(self, text):
        """图片识别：文本 → [("text", 文本) | ("img", 地址)]（`_parse_blocks` 的一半）。"""
        spans = [(m.start(), m.end()) for m in self.CODE_SPAN.finditer(text)]

        def in_code(i, table):
            for a, b in table:
                if a <= i < b:
                    return True
            return False

        pieces = []
        pos = 0
        for m in self.IMG_MD.finditer(text):
            if in_code(m.start(), spans):
                continue
            if m.start() > pos:
                pieces.append(("text", text[pos:m.start()]))
            pieces.append(("img", m.group(2).strip()))
            pos = m.end()
        pieces.append(("text", text[pos:]))

        out = []
        for kind, payload in pieces:
            if kind == "img":
                out.append((kind, payload))
                continue
            sub = [(m.start(), m.end()) for m in self.CODE_SPAN.finditer(payload)]
            last = 0
            for m in self.IMG_RAW.finditer(payload):
                if in_code(m.start(), sub):
                    continue
                if m.start() > last:
                    out.append(("text", payload[last:m.start()]))
                out.append(("img", m.group(1)))
                last = m.end()
            if last < len(payload):
                out.append(("text", payload[last:]))
        return out

    # 行内 markdown：粗体 / 行内代码。只认成对的标记，认不出就原样当文字。
    BOLD_MD = re.compile(r"(\*\*[^*\n]+?\*\*)")
    CODE_MD = re.compile(r"(`[^`\n]+?`)")

    def _inline_runs(self, line):
        """一行切成 [(文本, 样式)]：b=粗体、c=代码、n=普通；标记本身不显示。"""
        runs = []
        for part in self.BOLD_MD.split(line):
            if not part:
                continue
            bold = len(part) > 4 and part.startswith("**") and part.endswith("**")
            body = part[2:-2] if bold else part
            for chunk in self.CODE_MD.split(body):
                if not chunk:
                    continue
                if len(chunk) > 2 and chunk.startswith("`") and chunk.endswith("`"):
                    runs.append((chunk[1:-1], "c"))
                else:
                    runs.append((chunk, "b" if bold else "n"))
        return runs

    def _run_font(self, style):
        return self.fonts.get(11, style == "b")

    def _char_w(self, font, ch):
        """单字宽度缓存：折行是逐字量的，一次 Tk `measure` ~0.1ms。

        实报（2026-11-06）：108 条消息、3 万字符，松手重排时 `_wrap_runs` 一个人
        吃掉 3.1s —— 就是这 3 万次 Tcl 调用。同样的字宽度不会变，缓一次就够。
        """
        cache = self._charw_cache
        k = (id(font), ch)
        v = cache.get(k)
        if v is None:
            v = font.measure(ch)
            if len(cache) > 20000:      # 长文本的整行 run 也会进这个表，别无限长
                cache.clear()
            cache[k] = v
        return v

    def _runs_width(self, line):
        return sum(self._char_w(self._run_font(st), txt) for txt, st in line)

    def _wrap_runs(self, text, content_max, keep_blank=False):
        """按字符折行，返回 [[(文本, 样式), …], …]。

        粗体比常规字宽，所以**不能**先按常规字宽折行再换成粗体画（会溢出气泡）；
        折行和绘制都走同一套 run，宽度才一致。
        """
        return self._wrap_runs_meta(text, content_max, keep_blank)[0]

    def _wrap_runs_meta(self, text, content_max, keep_blank=False):
        """同上，但把「每个输出行属于哪一段」也带出来（`paras`，与行一一对应）。

        复制选中文字时要用它区分**硬换行**（段落之间）和**软折行**（同一段被
        气泡宽度折断）：同一 `para` 的相邻行拼起来不加换行，跨段才加 "\\n"。
        空行（展开态 `keep_blank`）也算独立一段，拼回去正好是 "\\n\\n"。
        """
        no_start = "，。、；：！？）》」』…,.;:!?)]}"
        out, paras = [], []
        pid = 0
        for para in str(text).splitlines():
            if not para.strip():
                if keep_blank and out:
                    out.append([])          # 段落空行：只在展开态保留
                    paras.append(pid)
                    pid += 1
                continue
            para = re.sub(r"^\s{0,3}#{1,6}\s+", "", para)     # "## 小标题" 去掉 #
            cur, cur_w = [], 0.0
            for txt, style in self._inline_runs(para):
                font = self._run_font(style)
                for ch in txt:
                    w = self._char_w(font, ch)
                    if cur and cur_w + w > content_max and ch not in no_start:
                        out.append(cur)
                        paras.append(pid)
                        cur, cur_w = [], 0.0
                    if cur and cur[-1][1] == style:
                        cur[-1] = (cur[-1][0] + ch, style)
                    else:
                        cur.append((ch, style))
                    cur_w += w
            out.append(cur)
            paras.append(pid)
            pid += 1
        if not out:
            return [[]], [0]
        return out, paras

    def _draw_runs(self, x, y, line):
        """按 run 画一行：粗体加粗、行内代码换淡蓝、引用段换淡蓝灰（2026-11-26）。"""
        cx = x
        for txt, style in line:
            if not txt:
                continue
            fill = {"b": "#ffffff", "c": "#9fd6ff", "q": "#a9c4e0"}.get(style, "#edf6ff")
            self.text.draw(cx, y, txt, anchor="nw", fill=fill, size=11,
                           bold=(style == "b"), tags=("bubbles",),
                           shadow=False, adapt=not PLATE, per_char=not PLATE)
            cx += self._run_font(style).measure(txt)

    def _seg_lines(self, text, content_max, keep_blank=False):
        """按段折行并缓存（展开翻页不重折行）；结果是 [[(文本, 样式), …], …]。"""
        return self._seg_lines_meta(text, content_max, keep_blank)[0]

    def _seg_lines_meta(self, text, content_max, keep_blank=False):
        """`_seg_lines` + 每行的段落号（见 `_wrap_runs_meta`），共用同一份缓存。"""
        key = (text, content_max, keep_blank)
        cache = getattr(self, "_seg_cache", None)
        if cache is None:
            cache = self._seg_cache = {}
        hit = cache.get(key)
        if hit is None:
            hit = self._wrap_runs_meta(text, content_max, keep_blank)
            if len(cache) > 600:
                cache.clear()
            cache[key] = hit
        return hit

    def _line_text_index(self, lines, paras):
        """一段折行后的行 → (拼接文本, 每行在该文本里的起始偏移)。

        同一段（`para` 相同）的相邻行是**软折行**，拼回去不加换行；跨段才加 "\\n"。
        空行也会切一次段落，所以 "a\\n\\nb" 能原样拼回来（见 `_wrap_runs_meta`）。
        """
        parts, offs = [], []
        off = 0
        prev = None
        for i, line in enumerate(lines):
            para = paras[i] if i < len(paras) else i
            if prev is not None and para != prev:
                parts.append("\n")
                off += 1
            offs.append(off)
            t = "".join(txt for txt, _style in line)
            parts.append(t)
            off += len(t)
            prev = para
        return "".join(parts), offs

    def _segs_text_index(self, segs):
        """把一条消息的所有文字段拼成一份「展示文本」，并给每段/每行记偏移。

        复制选中时按字符偏移切；滚动、缩放、来新消息都不会改这份文本，
        所以选区只存 (消息 key, 偏移)，重排后不漂。
        """
        parts = []
        off = 0
        first = True
        for seg in segs:
            if seg.get("kind") not in ("text", "q"):
                continue
            if not first:
                parts.append("\n")
                off += 1
            first = False
            t, offs = self._line_text_index(seg["lines"], seg.get("paras") or [])
            seg["base"] = off
            seg["offs"] = offs
            parts.append(t)
            off += len(t)
        return "".join(parts)

    def _resolve_path(self, src):
        """把消息里的本地图片地址解析成真实路径。

        绝对路径原样返回；相对路径先按工作区根（`ROOT`）拼，再按当前 cwd 拼 ——
        DSH 正文里的 `.tmp2/shot.png` 是工作区相对的，窗口进程 cwd 若不是工作区，
        原来的 `os.path.exists(src)` 就全判成"文件不存在"，气泡里只剩一行 `[图片]`。

        2026-11-06（用户截图报「一堆 [图片]」）：历史消息里有被**截断**的路径，
        形如 `...paste-1793889774141.png`（前几轮生成/转述时把前缀省了）。这种按
        原样永远找不到；但只要文件名还在，就能到 `see-now/images/` 下按名字找回来。
        """
        if not src or os.path.isabs(src):
            return src
        for base in (ROOT, Path.cwd()):
            try:
                p = os.path.normpath(os.path.join(str(base), src))
            except (OSError, ValueError):
                continue
            if os.path.exists(p):
                return p
        # 截断路径兜底：`...name.png` → 去 see-now/images/ 找同名文件
        try:
            if "..." in src:
                name = src.replace("\\", "/").split("/")[-1].lstrip(".")
                cand = Path(os.environ.get("DSH_VIDEO_CACHE_DIR", "")) / "images" / name
                if name and cand.is_file():
                    return str(cand)
        except Exception:
            pass
        return src

    def _img_probe(self, src, max_w, max_h):
        """只看图片头拿显示尺寸（不解码像素）——排高度用。

        像素留给 `_paint_bubbles`，只加载真正要画的那几张（2026-11-06：
        27 张全量解码/缩放是松手卡顿的主因之一）。
        """
        try:
            p = self._resolve_path(src)
            st = os.stat(p)
        except OSError:
            return None
        key = (os.path.normcase(p), st.st_mtime_ns, max_w, max_h)
        cache = self._probe_cache
        if key in cache:
            return cache[key]
        try:
            with Image.open(p) as im:
                iw, ih = im.size
                # EXIF 里的方向会把宽高换过来（`_img_full` 会 exif_transpose），
                # 只读文件头时也必须照做，否则量出来 491×44、画出来 44×491，
                # 高度对不上就退化成 `[图片]`（2026-11-06 用户截图实报）。
                try:
                    if int(im.getexif().get(0x0112, 1) or 1) in (5, 6, 7, 8):
                        iw, ih = ih, iw
                except Exception:
                    pass
        except Exception:
            cache[key] = None
            return None
        scale = min(max_w / max(1, iw), max_h / max(1, ih), 1.0)
        got = (max(1, int(iw * scale)), max(1, int(ih * scale)))
        if len(cache) > 600:
            cache.clear()
        cache[key] = got
        return got

    def _img_full(self, src):
        """按 (路径, mtime) 缓存**解码后**的原图。

        缩放窗口时每挡尺寸的 `max_w/max_h` 都不同，`_img_state` 的 key 就全改了，
        于是整条 chat 的图（108 条消息里 34 处，含 800KB 的 PNG）每次重排都要
        重新 open+load+转 RGB —— 2026-11-06 实测：拖完松手 3.8s 里 3.5s 都花在这。
        解码结果留下来，之后每次只做一次 resize。
        """
        try:
            st = os.stat(src)
        except OSError:
            return None
        key = (os.path.normcase(src), st.st_mtime_ns)
        cache = getattr(self, "_img_full_cache", None)
        if cache is None:
            from collections import OrderedDict
            cache = self._img_full_cache = OrderedDict()
        hit = cache.get(key)
        if hit is not None:
            cache.move_to_end(key)
            return hit
        try:
            img = Image.open(src)
            img.load()
            img = ImageOps.exif_transpose(img).convert("RGB")
        except Exception:
            return None
        cache[key] = img
        while len(cache) > 16:          # 大截图 ~3MB/张，留 16 张够翻几屏了
            cache.popitem(last=False)
        return img

    def _img_state(self, src, max_w, max_h):
        """取图片 (PIL, PhotoImage)；失败返回 (None, None)，下载中返回 None。

        PIL 原图要一起留着：图片超出气泡/视口时得靠它 crop 可见部分
        （Tk 的 canvas image 本身不能裁剪）。
        """
        url = src.startswith(("http://", "https://"))
        if url:
            key = ("url", src, max_w, max_h)
        else:
            src = self._resolve_path(src)
            if not os.path.exists(src):
                return None
            try:
                st = os.stat(src)
            except OSError:
                return None
            key = ("local", os.path.normcase(src), st.st_mtime_ns, max_w, max_h)
        cache = getattr(self, "_img_cache", None)
        if cache is None:
            cache = self._img_cache = {}
        if key in cache:
            return cache[key]
        if url:
            busy = getattr(self, "_img_busy", None)
            if busy is None:
                busy = self._img_busy = set()
            if key not in busy:
                busy.add(key)
                threading.Thread(target=self._fetch_image,
                                 args=(src, key, max_w, max_h), daemon=True).start()
            return None
        full = self._img_full(src)
        if full is None:
            got = (None, None)
        else:
            try:
                img = full
                scale = min(max_w / max(1, img.width), max_h / max(1, img.height), 1.0)
                if scale < 1.0:
                    # reducing_gap：先做快速降采样再 LANCZOS，缩到 1/8 大小时快好几倍
                    # （27 张图的释放重排 317ms → 见 log）
                    img = img.resize((max(1, int(img.width * scale)),
                                      max(1, int(img.height * scale))),
                                     Image.Resampling.LANCZOS, reducing_gap=2.0)
                got = (img, ImageTk.PhotoImage(img, master=self.canvas))
            except Exception:
                got = (None, None)
        if len(cache) > 120:
            cache.clear()
        cache[key] = got
        return got

    def _crop_photo(self, src, pil, top, bot):
        """裁掉图片顶部/底部越界部分（canvas image 不能裁剪，先 crop 再转图）。"""
        top = max(0, int(top))
        bot = max(0, int(bot))
        if pil.height - top - bot <= 0:
            return None
        key = (src, pil.width, pil.height, top, bot)
        cache = getattr(self, "_crop_cache", None)
        if cache is None:
            cache = self._crop_cache = {}
        hit = cache.get(key)
        if hit is not None:
            return hit
        try:
            hit = ImageTk.PhotoImage(
                pil.crop((0, top, pil.width, pil.height - bot)),
                master=self.canvas)
        except Exception:
            hit = None
        if len(cache) > 60:
            cache.clear()
        cache[key] = hit
        return hit

    def _fetch_image(self, url, key, max_w, max_h):
        """后台线程：下载 + 缩放成 PIL 图；PhotoImage 留给主线程建。"""
        img = None
        try:
            import urllib.request
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read(10 * 1024 * 1024)      # 10MB 上限
            img = Image.open(io.BytesIO(data))
            img.load()
            img = ImageOps.exif_transpose(img).convert("RGB")
            scale = min(max_w / max(1, img.width), max_h / max(1, img.height), 1.0)
            if scale < 1.0:
                img = img.resize((max(1, int(img.width * scale)),
                                  max(1, int(img.height * scale))),
                                 Image.Resampling.LANCZOS)
        except Exception as exc:
            img = None
            # 下不下来就说一声：以前只把 `(None, None)` 塞进缓存，日志里一个字都没有，
            # 排查时只能靠主窗空白反推（2026-11-09 实报那次就是这样）。
            print(f"[img] 下载失败 {url}: {exc!r}", flush=True)
        pending = getattr(self, "_img_pending", None)
        if pending is None:
            pending = self._img_pending = {}
        pending[key] = img
        try:
            self.root.after(0, self._apply_pending_images)
        except Exception:
            pass

    def _apply_pending_images(self):
        """主线程：把后台下好的图变成 PhotoImage 并重绘一次。"""
        pending = getattr(self, "_img_pending", {})
        if not pending:
            return
        cache = getattr(self, "_img_cache", None)
        if cache is None:
            cache = self._img_cache = {}
        busy = getattr(self, "_img_busy", None)
        while pending:
            key, img = pending.popitem()
            try:
                cache[key] = ((img, ImageTk.PhotoImage(img, master=self.canvas))
                              if img is not None else (None, None))
            except Exception:
                cache[key] = (None, None)
            if busy is not None:
                busy.discard(key)
        # 收起态「新消息」里可能有 URL 图：下好了要重排气泡高度（量的时候还不知道尺寸）
        if self._collapsed:
            if getattr(self, "_notif_msg", None) is not None:
                try:
                    self._layout_notification()
                except Exception:
                    pass
        elif self.FEED_LIST and hasattr(self, "canvas"):
            try:
                self._redraw_feed_layer()
            except Exception:
                pass
        # 回顾窗开着正文页：URL 图刚下好，气泡高度要重算（量的时候还不知道尺寸）
        try:
            st = getattr(self, "_hist", None)
            if st and st.get("page") == "viewer" and st["win"].winfo_exists():
                self._hist_relayout_keep_scroll()
        except Exception:
            pass

    def _feed_measure(self, shown, view_top, view_bottom):
        """按自然高度量每条消息；返回 (entries, 总高)。不依赖四槽边界。"""
        w, h = self._geo.width, self._geo.height
        base = self._shapes(w, h)
        left, right = base[0][0], base[0][2]
        pad = 18
        fbody = self.fonts.get(11)
        fstamp = self.fonts.get(9)
        ls = max(1, fbody.metrics("linespace"))
        stamp_ls = max(0, fstamp.metrics("linespace"))
        max_bubble = min(right - left, max(240, int((right - left) * 0.72)))
        min_bubble = min(110, max_bubble)
        content_max = max(80, max_bubble - 2 * pad)
        view_h = max(1, view_bottom - view_top)

        expanded = getattr(self, "_expanded", None)
        msgs = list(shown)
        if expanded is not None:
            picked = [m for m in msgs if str(m.get("at") or "") == str(expanded)]
            msgs = picked[:1]

        entries = []
        # 展开态这条消息贴着视口顶；头像画在 `stamp_y - 4`，贴顶时会被
        # "整块在视口内才画" 的判据丢掉（2026-11-06 实报：展开后没有头像）。
        # 给展开态留 6px 顶距，头像就完整落在视口里。
        # 展开态还多留 8px：那条的时间戳右边有「收回」胶囊，胶囊要比字高出一圈
        # （2026-11-06 用户要求「框别贴着字」），不占行高就只能压到气泡上。
        y = (14 if expanded is not None else 0)
        t_txt = t_img = 0.0
        n_txt = n_img = 0
        for msg in msgs:
            key = str(msg.get("at") or "")
            # 居中「系统提示」气泡（2026-11-06 用户要求）：不带头像/时间戳，
            # 单独一条窄行，宽度随文字走、位置固定在窗口中线。
            if str(msg.get("role") or "") == "notice":
                nw = min(int((right - left) * 0.78), max(120, right - left - 24))
                nlines, nparas = self._seg_lines_meta(str(msg.get("text") or ""), nw)
                nh = len(nlines) * ls + 22
                ntext_w = max([0.0] + [self._runs_width(ln) for ln in nlines])
                ntext, noffs = self._line_text_index(nlines, nparas)
                entries.append({
                    "kind": "notice", "key": key, "lines": nlines,
                    "paras": nparas, "offset": noffs, "text": ntext, "ls": ls,
                    "bw": max(120.0, min(float(nw + 28), ntext_w + 28)),
                    "list_y": y, "h": nh + 8,
                })
                y += nh + 8
                continue
            is_user = str(msg.get("role") or "").lower() in ("user", "me", "human")
            stamp = str(msg.get("stamp") or "")
            is_open = expanded is not None and key == str(expanded)
            stamp_h = (stamp_ls + 8 if is_open else stamp_ls) if stamp else 0
            text = msg.get("text") or ""
            max_img_h = (int(view_h * 0.6) if is_open else 120)

            # 1) 切成段：文本 / 引用块（折行）/ 图片
            raw = []
            for kind, payload in self._parse_blocks(text, quote_blocks=is_user):
                if kind in ("text", "q"):
                    seg = payload.strip("\n")
                    if not seg.strip():
                        continue
                    _t0 = time.perf_counter()
                    # 引用段左侧要画 2px 竖条 + 8px 间距：折行宽度先让出 10px
                    width = content_max - 10 if kind == "q" else content_max
                    lines, paras = self._seg_lines_meta(seg, width, keep_blank=is_open)
                    raw.append((kind, lines, paras))
                    t_txt += time.perf_counter() - _t0
                    n_txt += len(seg)
                else:
                    raw.append(("img", payload, None))

            total_lines = sum(len(pl) for k, pl, _pa in raw if k in ("text", "q"))
            total_imgs = sum(1 for k, _pl, _pa in raw if k == "img")

            # 2) 摘要态：文本共 2 行 + 第一张图；展开态全给（超出靠像素滚动）
            if not is_open:
                cut = []
                text_left, img_left = 2, 1
                for kind, payload, paras in raw:
                    if kind in ("text", "q") and text_left > 0:
                        # 空行不占那两行的名额（原来段落之间的空行会把第二行吃掉，
                        # 屏幕上看就是"气泡里一行字 + 一大片空白"）
                        picked = [(ln, paras[i] if i < len(paras) else i)
                                  for i, ln in enumerate(payload) if ln][:text_left]
                        if picked:
                            cut.append((kind, [ln for ln, _p in picked],
                                        [p for _ln, p in picked]))
                            text_left -= len(picked)
                    elif kind == "img" and img_left > 0:
                        cut.append(("img", payload, None))
                        img_left -= 1
                raw = cut
            kept_lines = sum(len(pl) for k, pl, _pa in raw if k in ("text", "q"))
            kept_imgs = sum(1 for k, _pl, _pa in raw if k == "img")
            more = (not is_open) and (kept_lines < total_lines or kept_imgs < total_imgs)
            if more:
                # 截断了就要说一句：以前直接把尾巴砍掉，正文停在半句上（实报"话没说完"）
                for i in range(len(raw) - 1, -1, -1):
                    if raw[i][0] not in ("text", "q") or not raw[i][1]:
                        continue
                    lines_cut = list(raw[i][1])
                    last_cut = list(lines_cut[-1]) + [("…", "n")]
                    # 省略号也要塞回 content_max 里，不然会顶出气泡
                    while len(last_cut) > 1 and self._runs_width(last_cut) > content_max:
                        txt, st = last_cut[-2]
                        if len(txt) > 1:
                            last_cut[-2] = (txt[:-1], st)
                        else:
                            del last_cut[-2]
                    lines_cut[-1] = last_cut
                    raw[i] = (raw[i][0], lines_cut, raw[i][2])
                    break

            # 3) 图片：**只量尺寸、不加载像素**。108 条消息里 27 张图，松手重排时
            #    全量解码+缩放要 300ms+，而其中大部分根本不在视口里 —— 像素留到
            #    `_paint_bubbles` 只为真正要画的那几张加载（2026-11-06 实测）。
            segs = []
            for kind, payload, paras in raw:
                if kind in ("text", "q"):
                    segs.append({"kind": kind, "lines": payload,
                                 "paras": paras or [],
                                 "h": len(payload) * ls})
                else:
                    _t0 = time.perf_counter()
                    url = str(payload).startswith(("http://", "https://"))
                    if url:
                        # 下载失败时缓存里是 `(None, None)`：`got is not None` 只说明
                        # "有过结论"，不代表 photo 能用。以前这里直接 `photo.width()`，
                        # 只要有一条消息里的图下不下来，主窗就整片空白（2026-11-09 实报）。
                        got = self._img_state(payload, content_max, max_img_h)
                        size = None
                        if got is not None and got[1] is not None:
                            size = (got[1].width(), got[1].height())
                    else:
                        got = None
                        size = self._img_probe(payload, content_max, max_img_h)
                    t_img += time.perf_counter() - _t0
                    n_img += 1
                    if size is not None:
                        segs.append({"kind": "img", "src": payload,
                                     "photo": (got[1] if got else None),
                                     "pil": (got[0] if got else None),
                                     "w": size[0], "h": size[1] + 14,
                                     "max_w": content_max, "max_h": max_img_h})
                    else:
                        segs.append({"kind": "img", "src": payload, "photo": None,
                                     "w": 0, "h": ls + 6})
            # 展示文本：复制选中按它切；`segs` 里同时记好每行的起始偏移（见 `_segs_text_index`）
            etext = self._segs_text_index(segs)
            body = max(ls + 16, sum(s["h"] for s in segs) + 16)
            if more:
                body += 32          # 给右下角「展开」按钮留高度
            inner = max([0] + [self._runs_width(line) for s in segs
                               if s["kind"] in ("text", "q")
                               for line in s["lines"]]
                        + [s["w"] for s in segs if s["kind"] == "img"])
            bw = min(max_bubble, max(min_bubble, inner + 2 * pad))
            if is_user:
                bx1 = right
                bx0 = bx1 - bw
                # 正文左对齐（贴左内边），但时间戳仍贴右内边 —— 只改正文，没要求动时间戳
                tx, ta = bx0 + pad, "nw"
                stamp_tx, stamp_ta = bx1 - pad, "ne"
            else:
                bx0 = left
                bx1 = bx0 + bw
                tx, ta = bx0 + pad, "nw"
                stamp_tx, stamp_ta = bx0 + pad, "nw"
            by0 = y + stamp_h
            entries.append({
                "msg": msg, "key": key, "is_user": is_user, "stamp": stamp,
                "stamp_h": stamp_h, "segs": segs, "more": more, "text": etext,
                "is_open": is_open, "ls": ls, "body": body,
                "bx0": bx0, "bx1": bx1, "tx": tx, "ta": ta, "text_off": 8,
                "stamp_tx": stamp_tx, "stamp_ta": stamp_ta,
                "r": min(26, max(16, body // 3)),
                "list_y": y, "h": stamp_h + body + 6,
            })
            y += stamp_h + body + 6
        if TRACE:
            print(f"[trace] measure text={t_txt * 1000:.0f}ms({n_txt}字符) "
                  f"img={t_img * 1000:.0f}ms({n_img}张) w={w}", flush=True)
        # ① 最新气泡下面那行状态（2026-11-06 用户要求）：**排在内容流里**，所以往上翻
        # 就看不见它 —— 反过来，"看不见状态行"本身就等于"已经不在底部"。
        # 展开态不画：那时视口里只有展开的那一条，底下挂个「已完成」很怪。
        if expanded is None and entries:
            status = self._status_info(getattr(self, "_bound_full", ""))
            if status:
                y += 10
                entries.append({"kind": "status", "text": status["text"],
                                "tone": status["tone"], "list_y": y, "h": 28})
                y += 28
        return entries, y

    def _measure_feed(self, shown, view_top, view_bottom):
        """量排版；量不出来就沿用上一版排版。

        空白的主窗对用户来说等于"必须重启"（2026-11-09 实报）：`_layout` 先把
        canvas 清空、再画消息，这里一抛就只剩标题栏。宁可留着上一帧（旧排版能看），
        也不能整片黑 —— 异常照旧写进日志。
        """
        try:
            return self._feed_measure(shown, view_top, view_bottom)
        except Exception:
            import traceback
            traceback.print_exc()
            return (list(getattr(self, "_feed_entries", []) or []),
                    float(getattr(self, "_feed_total", 0) or 0))

    def _paint_bubbles(self, w) -> None:
        """只画与视口相交的部分；滚动时先 delete("bubbles") 再调它。"""
        c = self.canvas
        view_top, view_bottom = self._view
        scroll = getattr(self, "_scroll_px", 0)
        self._hide_delivery_tip()     # 重绘 / 重排先收提示卡（不让它留在已滚走的锚点上）
        self._load_delivered()        # ③ 行内小胶囊的依据（stat 一下，变了才重读）
        self._hits.set_list("btn", [])
        self._hits.set_list("img", [])
        self._hits.set_list("bubble", [])   # 气泡整块 → entry（右键菜单命中用，2026-11-06）
        self._hits.set_list("sendstate", [])  # 可点投递胶囊：每帧重建，旧坐标不残留
        self._send_rects = {}
        self._hits.put("collapse", None)
        # 文字选择的几何：这次真的画出来的行 + 每行在消息展示文本里的偏移。
        # 只收画出来的行，命中判定才不会选到视口外、看不见的字。
        self._sel_lines = []
        selmap = self._selection_ranges()
        for e in getattr(self, "_feed_entries", []):
            if e.get("kind") == "status":
                # ① 居中一行（小图标 + 文字）：整行落在视口里才画（半行字比没有更难看）
                sy = view_top + e["list_y"] - scroll
                if sy >= view_top and sy + e["h"] <= view_bottom:
                    self._paint_status(self.canvas, self.text, w // 2,
                                       sy + e["h"] / 2, e, ("bubbles",))
                continue
            if e.get("kind") == "notice":
                # 居中「系统提示」气泡：圆角底板 + 文字居中，无头像无时间戳。
                # **底板和文字都必须裁到视口**：它往上滚出去时，以前是整块照画，
                # 于是底板的圆角、正文会压到标题栏分割线和感官状态行上，和
                # 「实时视觉 + 听觉」叠成一团乱码（2026-11-08 实报「图1 叠字」）。
                # 普通气泡一直有这条裁切（见下面 `clip_top`），这里漏了。
                ny = view_top + e["list_y"] - scroll
                nh = max(20.0, e["h"] - 8)
                if ny >= view_bottom or ny + nh <= view_top:
                    continue
                cw = float(e["bw"])
                cx = w / 2.0
                ly = ny + 11
                rows = []
                for li, line in enumerate(e["lines"]):
                    # 整行落在可见区才画（和普通气泡同一条判据）
                    if ly >= view_top and ly + e["ls"] <= view_bottom:
                        rows.append((ly, line, li))
                    ly += e["ls"]
                # 顶上被切掉、正文一行也露不出来时**整块不画**：只剩一条底板残条，
                # 看着就是"凭空多出来一条横线"，正压在状态行下面（普通气泡的
                # `has_content` 是同一条道理）。滑动时它就正常滑出去。
                if not rows and ny < view_top:
                    continue
                py0, py1 = max(ny, view_top), min(ny + nh, view_bottom)
                if py1 - py0 >= 4:
                    # 顶上被切掉时不画圆角：圆角是"这块东西的边"，切一半还画圆角会
                    # 看成一颗完整的小胶囊多出来一条，方边才读得出"上面还有内容"。
                    r = 0.0 if ny < view_top else min(12.0, (py1 - py0) / 2)
                    try:
                        c.create_polygon(
                            self._rounded_points(cx - cw / 2, py0, cx + cw / 2, py1,
                                                 r, 14),
                            fill="#232c39", outline="",
                            smooth=r > 0, tags=("bubbles",))
                    except Exception:
                        pass
                for ly, line, li in rows:
                    lw = self._runs_width(line)
                    x = cx - lw / 2
                    off = e["offset"][li] if li < len(e["offset"]) else 0
                    self._paint_sel_line(x, ly, e["ls"], line, off,
                                         selmap.get(e["key"]))
                    self._draw_runs(x, ly, line)
                    self._sel_lines.append({
                        "key": e["key"], "off": off,
                        "text": "".join(t for t, _s in line),
                        "runs": line, "x": x, "top": ly, "h": e["ls"], "w": lw})
                continue
            is_open = bool(e.get("is_open"))
            top = view_top + e["list_y"] - scroll
            # 展开态（2026-11-06 用户要求 ⑥）：头像 / 时间戳 / 收回按钮钉在视口顶，
            # 只有气泡内容跟着滚；内容在 `clip_top` 以下才画，滚上去就被裁掉。
            over = max(0.0, scroll - e["list_y"]) if is_open else 0.0
            stamp_y = (view_top + e["list_y"]) if is_open else top
            clip_top = (view_top + e["list_y"] + e["stamp_h"]) if is_open else view_top
            if not is_open and (top + e["h"] <= view_top or top >= view_bottom):
                continue
            # 头像与时间戳：整行在视口内才画（被切一半的字比没有更难看）
            if (e["stamp"] and stamp_y >= view_top
                    and stamp_y + e["stamp_h"] <= view_bottom):
                if (not e["is_user"] and self._avatar_img is not None
                        and stamp_y - 4 >= view_top):
                    try:
                        c.create_image(20, stamp_y - 4, anchor="nw",
                                       image=self._avatar_img, tags=("bubbles",))
                    except Exception:
                        pass
                if (e["is_user"] and self._avatar_user_img is not None
                        and stamp_y - 4 >= view_top):
                    try:
                        c.create_image(w - 48, stamp_y - 4, anchor="nw",
                                       image=self._avatar_user_img, tags=("bubbles",))
                    except Exception:
                        pass
                self.text.draw(e["stamp_tx"], stamp_y, e["stamp"], anchor=e["stamp_ta"],
                               fill="#a8b7c9", size=9, tags=("bubbles",))
                # ③ 自己发的：时间戳左边补「发送中 / 已送达」（2026-11-06 用户要求）
                if e["is_user"]:
                    self._draw_send_state(e, stamp_y)
            # 「收回」：画在当前已展开这条消息的时间戳右边（2026-11-06 用户要求 ⑤）。
            # 标题栏不再放；放在这里展开的是哪条、收回按钮就跟着哪条。
            if e.get("is_open"):
                sw = self.fonts.get(9).measure(e["stamp"] or "")
                if e["stamp_ta"] == "nw":
                    cx0 = e["stamp_tx"] + sw + 8
                else:
                    # 自己发的那侧时间戳贴右缘，右边再放 52px 会被窗口裁掉
                    # （2026-11-06 用户气泡也能展开之后实报）→ 放到行首空位
                    cx0 = 24.0
                cy2 = stamp_y + max(8.0, (e["stamp_h"] - 8) / 2)
                cy0, cx1, cy1 = cy2 - 13, cx0 + 52, cy2 + 13
                if cy0 >= view_top and cy1 <= view_bottom:
                    try:
                        c.create_polygon(self._rounded_points(cx0, cy0, cx1, cy1, 12, 4),
                                         fill="#000000", outline=BTN_EDGE, smooth=True,
                                         tags=("bubbles", "chip2"))
                        self.text.draw((cx0 + cx1) / 2, cy2, "收回", anchor="center",
                                       fill="#ffffff", size=10,
                                       tags=("bubbles", "chip2"))
                        self._hits.put("collapse", (cx0, cy0, cx1, cy1))
                    except Exception:
                        pass
            by0 = (view_top + e["list_y"] + e["stamp_h"] - over) if is_open else (top + e["stamp_h"])
            by1 = by0 + e["body"]
            p0 = max(by0, clip_top)
            p1 = min(by1, view_bottom)
            # 右键命中区：整条气泡（裁到视口）。和 `img` 那份同款，每帧重建。
            if p1 > p0 and e["bx1"] > e["bx0"]:
                self._hits.add("bubble", (e["bx0"], p0, e["bx1"], p1), e)
            # 一条内容都没露出来的气泡就别画那层壳：滚到边上时只剩底部 6~10px 的
            # 圆角条，看着像一条凭空多出来的横线（2026-11-05 实报"消息区顶上那条线"）
            content_top = by0 + e["text_off"]
            content_bot = content_top + sum(s["h"] for s in e["segs"])
            has_content = content_bot > clip_top and content_top < view_bottom
            if p1 - p0 >= 6 and e["bx1"] > e["bx0"] and has_content:
                r = min(e["r"], (p1 - p0) // 2)
                c.create_polygon(
                    self._rounded_points(e["bx0"], p0, e["bx1"], p1, r, 14),
                    fill=("#63463a" if e["is_user"] else "#1a2e54"),
                    smooth=True, tags=("bubbles",))
            sy = by0 + e["text_off"]
            for seg in e["segs"]:
                if seg["kind"] in ("text", "q"):
                    is_quote = seg["kind"] == "q"
                    bn = 10 if is_quote else 0       # 引用段：竖条 2px + 间距 8px
                    base = seg.get("base", 0)
                    offs = seg.get("offs") or []
                    xt = e["tx"] + bn
                    if is_quote:
                        # 整段一条竖条（不是每行一段）：滚动时按视口裁
                        y0q = max(sy, clip_top)
                        y1q = min(sy + len(seg["lines"]) * e["ls"], view_bottom)
                        if y1q - y0q >= 4:
                            try:
                                c.create_rectangle(e["tx"] + 2, y0q + 2, e["tx"] + 4, y1q - 2,
                                                   fill="#7fb8ff", outline="",
                                                   tags=("bubbles",))
                            except Exception:
                                pass
                    for li, line in enumerate(seg["lines"]):
                        ly = sy
                        sy += e["ls"]
                        # 整行落在可见区才画：展开态的上界是钉住的时间戳行（clip_top）
                        if ly < clip_top or ly + e["ls"] > view_bottom:
                            continue
                        off = base + (offs[li] if li < len(offs) else 0)
                        lw = self._runs_width(line)
                        self._paint_sel_line(xt, ly, e["ls"], line, off,
                                             selmap.get(e["key"]))
                        self._draw_runs(xt, ly,
                                        [(t, "q") for t, _s in line] if is_quote else line)
                        self._sel_lines.append({
                            "key": e["key"], "off": off,
                            "text": "".join(t for t, _s in line),
                            "runs": line, "x": xt, "top": ly, "h": e["ls"], "w": lw})
                elif seg["kind"] == "img":
                    iy = sy
                    sy += seg["h"]
                    if iy >= view_bottom or iy + seg["h"] < view_top:
                        continue
                    photo = seg.get("photo")
                    pil = seg.get("pil")
                    if photo is None and seg.get("max_w") is not None:
                        # 懒加载：只有真要画的这几张才解码
                        got = self._img_state(seg["src"], seg["max_w"], seg["max_h"])
                        if got:
                            pil, photo = got
                    if photo is None:
                        # 文件不存在 / 下载失败 / 正在下载：先占一行
                        self.text.draw(e["tx"], iy, "[图片]", anchor=e["ta"],
                                       fill="#8e9db2", size=11, tags=("bubbles",),
                                       shadow=False, adapt=not PLATE, per_char=not PLATE)
                        continue
                    # 图片只能出现在气泡底板范围内：超出气泡底 / 视口的部分裁掉
                    # （canvas image 不能裁剪，得先用 PIL crop）
                    bottom_limit = min(view_bottom, by1)
                    crop_top = max(0, clip_top - iy)
                    crop_bot = max(0, (iy + seg["h"] - 14) - bottom_limit)
                    if (crop_top or crop_bot) and pil is not None:
                        photo = self._crop_photo(seg["src"], pil, crop_top, crop_bot)
                        if photo is None:
                            continue
                    ix = e["bx0"] + max(0, (e["bx1"] - e["bx0"] - seg["w"]) // 2)
                    try:
                        c.create_image(ix, iy + crop_top, anchor="nw", image=photo,
                                       tags=("bubbles",))
                        # 点击放大：记下实际画出来的 rect（裁剪过的可见部分）
                        self._hits.add("img",
                                       (ix, iy + crop_top, ix + photo.width(),
                                        iy + crop_top + photo.height())
                                       , str(seg.get("src") or ""))
                    except Exception:
                        pass
            # 展开态的「收回」在标题栏（见 `_refresh_chip`）：气泡右下角那个位置
            # 正好压在正文最后一行上，长消息还得滚到底才点得到。
            # 2026-11-06 用户实报「我自己发的气泡没有展开/收回」：这里原来写死了
            # `not e["is_user"]`，自己那侧长消息就只能截断着看。改成两侧都给。
            if e["more"] and not e["is_open"]:
                # 2026-11-06 用户要求：【展开】不再用文字胶囊，改成标题栏同款实心三角。
                tri_cx = e["bx1"] - 26
                tri_cy = by1 - 19
                if tri_cy + 7 <= view_top or tri_cy - 6 >= view_bottom:
                    continue
                if tri_cy - 6 >= view_top and tri_cy + 7 <= view_bottom:
                    try:
                        c.create_polygon(tri_cx - 8, tri_cy - 6, tri_cx + 8, tri_cy - 6,
                                         tri_cx, tri_cy + 7,
                                         fill="#8a97ab", outline="", tags=("bubbles",))
                    except Exception:
                        pass
                    # 三角本身 16×13 太小，点击区放到 32×28（人不用瞄得很准）
                    self._hits.add("btn",
                                   (tri_cx - 16, tri_cy - 14, tri_cx + 16, tri_cy + 14),
                                   e["key"])
        # 受控截图：把指定 at 的投递提示卡钉在打开态（重绘后也重开；正常运行为空）
        pin = getattr(self, "_delivery_tip_pin", "")
        if pin and not getattr(self, "_collapsed", False) and not getattr(self, "_hidden", False):
            rect = getattr(self, "_send_rects", {}).get(pin)
            if rect:
                self._delivery_tip = pin
                self._draw_delivery_tip(pin, rect)
            elif os.environ.get("DSH_SEE_TIP_DEBUG"):
                print(f"[tip-pin] no rect for {pin}; have={list(getattr(self, '_send_rects', {}))}", flush=True)

    def _redraw_bubbles(self) -> None:
        """滚动专用：只重建气泡/文字图元，不碰几何、底图和输入框。"""
        if not self.FEED_LIST or not hasattr(self, "canvas"):
            return
        # 收起态画布上只有折叠条 +「新消息」气泡：投递回执（`_poll_chat`）和滚轮都会
        # 走到这儿，照画就会把消息气泡和滚动条铺到预览气泡上。
        if getattr(self, "_collapsed", False) or getattr(self, "_hidden", False):
            return
        self.canvas.delete("bubbles")
        self._paint_bubbles(self._geo.width)
        # 重新画的气泡在图元顺序上晚于输入栏，图片会盖住它；把 chrome 提回最上
        try:
            self.canvas.tag_raise("chrome")
        except Exception:
            pass
        # 感官状态行是固定叠层，必须永远在气泡之上
        try:
            self.canvas.tag_raise("focusline")
        except Exception:
            pass
        # 不调 text.refresh()：气泡文字 adapt=False、不进翻色名单，
        # find_all 全画布扫一遍在这里纯属浪费（滚轮每格都要付一次）。
        self._draw_scrollbar()

    # ---- 气泡文字选择（2026-11-10：主窗里鼠标拖选一段字 + Ctrl+C） ----
    #
    # 气泡文字是 Canvas 自绘的（`TextLayer`），没有原生选区，所以自己记几何：
    # `_paint_bubbles` 每帧把**画出来的行**记进 `_sel_lines`（x / top / 高 / 行文本 /
    # 行首在「消息展示文本」里的偏移）。按下命中行 → 拖动按文档顺序取字符区间 →
    # 在气泡底板之上、文字之下画矩形。
    #
    # 选区只存 `(消息 key, 展示文本偏移)`，不存行号：滚动、缩放、来新消息重排之后
    # 偏移不变，高亮跟着字走。软折行和硬换行靠 `_wrap_runs_meta` 的段落号区分，
    # 复制出来不会在每个折行处多一个换行。

    def _paint_sel_line(self, x, y, h, line, line_off, span,
                        canvas=None, tag="bubbles") -> None:
        """把这一行与选区的交集画成矩形（在文字之前画，字压在上面）。

        `span` 是 (起, 止)，坐标是整条消息展示文本里的字符偏移；`line_off`
        是这一行第一个字在该文本里的偏移。`canvas`/`tag` 让回顾窗复用同一套：
        那边画在 `hbody` 层（重画时跟着一起删），主窗画在 `bubbles` 层。
        """
        if not span:
            return
        cv = canvas or self.canvas
        tags = (tag, "sel") if tag else ("sel",)
        a, b = span
        n = sum(len(txt) for txt, _style in line)
        lo, hi = line_off, line_off + n
        if b <= lo or a >= hi:
            return
        ca, cb = max(a, lo) - lo, min(b, hi) - lo
        if cb <= ca:
            return
        cx = x
        pos = 0
        for txt, style in line:
            ln = len(txt)
            r0, r1 = max(ca, pos), min(cb, pos + ln)
            if r1 > r0:
                font = self._run_font(style)
                pre = wid = 0.0
                for ch in txt[:r0 - pos]:
                    pre += self._char_w(font, ch)
                for ch in txt[r0 - pos:r1 - pos]:
                    wid += self._char_w(font, ch)
                try:
                    cv.create_rectangle(
                        cx + pre, y + 1, cx + pre + wid, y + h - 1,
                        fill=SEL_FILL, outline="", tags=tags)
                except Exception:
                    pass
            pos += ln
            # 和 `_draw_runs` 用同一个推进量，选区边界才和字对得上
            cx += self._run_font(style).measure(txt)

    @staticmethod
    def _sel_ranges_for(entries, anchor, focus, text_key="text"):
        """选区 → {消息 key: (起, 止)}；按 entries 的顺序取闭区间。

        主窗、回顾页、收藏页共用：三处条目结构一样，差别只在展示文本字段名
        （主窗 `text`；回顾窗 `sel_text`，因为它要保住原始 `text` 给「复制全文」）。
        """
        if not anchor or not focus:
            return {}
        ents = [e for e in (entries or []) if e.get("kind") != "status"]
        order = {}
        for i, e in enumerate(ents):
            k = e.get("key")
            if k is not None and k not in order:
                order[k] = i
        if anchor[0] not in order or focus[0] not in order:
            return {}
        ia, ib = order[anchor[0]], order[focus[0]]
        if ia > ib or (ia == ib and anchor[1] > focus[1]):
            anchor, focus, ia, ib = focus, anchor, ib, ia
        out = {}
        for i in range(ia, ib + 1):
            e = ents[i]
            k = e.get("key")
            t = e.get(text_key) or ""
            start = anchor[1] if i == ia else 0
            end = focus[1] if i == ib else len(t)
            start = max(0, min(len(t), start))
            end = max(0, min(len(t), end))
            if end > start:
                out[k] = (start, end)
        return out

    @staticmethod
    def _sel_text_for(entries, ranges, text_key="text"):
        """按区间切出纯文本；跨条目用 "\n" 连。"""
        if not ranges:
            return ""
        parts = []
        for e in entries or []:
            k = e.get("key")
            if k in ranges:
                a, b = ranges[k]
                parts.append((e.get(text_key) or "")[a:b])
        return "\n".join(parts)

    def _selection_ranges(self):
        """主窗当前选区 → {消息 key: (起, 止)}。"""
        return self._sel_ranges_for(getattr(self, "_feed_entries", None),
                                    getattr(self, "_sel_anchor", None),
                                    getattr(self, "_sel_focus", None), "text")

    def _feed_sel_text(self) -> str:
        """主窗当前选区对应的纯文本；没有选区 / 消息已经不在了 → 空串。"""
        entries = getattr(self, "_feed_entries", []) or []
        return self._sel_text_for(entries, self._selection_ranges(), "text")

    @staticmethod
    def _sel_line_at_in(lines, view, x, y):
        """(x, y) 落在哪一行文字上：返回行记录，否则 None（主窗/回顾窗共用）。

        只认这一帧画出来的行，且要落在该行文字的横向范围内 —— 气泡边缘、
        行间空隙、视口外都返回 None，那些地方留给拖窗（用户 2026-11-10 选的 A）。
        """
        if not lines:
            return None
        vt, vb = view or (0, 0)
        if y < vt or y >= vb:
            return None
        lo, hi = 0, len(lines)
        while lo < hi:
            mid = (lo + hi) // 2
            if lines[mid]["top"] <= y:
                lo = mid + 1
            else:
                hi = mid
        for j in (lo - 1, lo):
            if 0 <= j < len(lines):
                r = lines[j]
                if r["top"] <= y < r["top"] + r["h"]:
                    if r["x"] - 1 <= x <= r["x"] + max(1.0, r["w"]) + 1:
                        return r
        return None

    def _sel_line_at(self, x, y):
        """主窗：(x, y) 落在哪一行文字上。"""
        if getattr(self, "_collapsed", False):
            return None
        return self._sel_line_at_in(getattr(self, "_sel_lines", None),
                                    getattr(self, "_view", (0, 0)), x, y)

    def _sel_pos_at(self, lines, view, x, y):
        """(x, y) → (行记录, 行内字下标)；行外但人还在视口里就夹到最近一行。

        拖选时用：行间空隙、气泡下方留白、最后一行底下都要能继续扩选，
        否则往下拖永远停在最后一个字。
        """
        rec = self._sel_line_at_in(lines, view, x, y)
        if rec is not None:
            return rec, self._sel_char_at(rec, x)
        vt, vb = view or (0, 0)
        if not lines or y < vt or y > vb:
            return None
        rec = lines[0]
        for r in lines:
            if r["top"] <= y:
                rec = r
            else:
                break
        return rec, self._sel_char_at(rec, x)

    def _sel_char_at(self, rec, x) -> int:
        """行内 x → 字符下标（按每个字宽的一半取最近边界）。"""
        pos = 0
        cx = rec["x"]
        for txt, style in rec["runs"]:
            font = self._run_font(style)
            for ch in txt:
                w = self._char_w(font, ch)
                if x < cx + w / 2:
                    return pos
                cx += w
                pos += 1
        return pos

    def _sel_line_hit(self, x, y):
        rec = self._sel_line_at(x, y)
        if rec is None:
            return None
        return rec, self._sel_char_at(rec, x)

    def _sel_begin(self, x, y, extend=False) -> bool:
        """在文字上按下：开始新选区（Shift+点=扩选）；返回是否命中文字。"""
        hit = self._sel_line_hit(x, y)
        if hit is None:
            return False
        # 无边框窗点画布不会自动拿焦点；不抢的话用户拖完按 Ctrl+C，
        # 按键还落在别的窗口上（真窗实测的坑）。点文字 = 把焦点要过来。
        try:
            self.root.focus_force()
        except Exception:
            pass
        rec, ch = hit
        pos = (rec["key"], rec["off"] + ch)
        self._feed_sel_drag = True
        self._last_sel_xy = (x, y)
        now = time.time()
        last = getattr(self, "_last_sel_click", None)
        if (last and now - last[0] < 0.45
                and abs(x - last[1]) <= 4 and abs(y - last[2]) <= 4):
            self._sel_click_count = min(3, getattr(self, "_sel_click_count", 1) + 1)
        else:
            self._sel_click_count = 1
        self._last_sel_click = (now, x, y)
        if extend and getattr(self, "_sel_anchor", None):
            self._sel_focus = pos
        elif self._sel_click_count == 2:
            self._sel_word(rec, ch)
        elif self._sel_click_count >= 3:
            self._sel_entry(rec["key"])
        else:
            self._sel_anchor = pos
            self._sel_focus = pos
        self._redraw_bubbles()
        return True

    def _sel_word(self, rec, ch) -> None:
        """双击选词：连续的字母/数字/汉字算一个词。"""
        text = rec.get("text") or ""
        if not text:
            return
        is_word = lambda c: c.isalnum() or c == "_"
        i = min(max(ch, 0), len(text) - 1)
        if not is_word(text[i]):
            self._sel_anchor = (rec["key"], rec["off"] + i)
            self._sel_focus = (rec["key"], rec["off"] + i + 1)
            return
        a = i
        while a > 0 and is_word(text[a - 1]):
            a -= 1
        b = i + 1
        while b < len(text) and is_word(text[b]):
            b += 1
        self._sel_anchor = (rec["key"], rec["off"] + a)
        self._sel_focus = (rec["key"], rec["off"] + b)

    def _sel_entry(self, key) -> None:
        """三击选整条消息。"""
        for e in getattr(self, "_feed_entries", []) or []:
            if e.get("key") == key:
                t = e.get("text") or ""
                self._sel_anchor = (key, 0)
                self._sel_focus = (key, len(t))
                return

    def _sel_extend(self, x, y) -> None:
        if not getattr(self, "_feed_sel_drag", False):
            return
        self._last_sel_xy = (x, y)
        got = self._sel_pos_at(getattr(self, "_sel_lines", None) or [],
                               getattr(self, "_view", (0, 0)), x, y)
        if got is None:
            return
        rec, ch = got
        self._sel_focus = (rec["key"], rec["off"] + ch)
        self._queue_sel_redraw()

    def _queue_sel_redraw(self) -> None:
        """把拖选的重画合并到 ~20ms 一次。

        鼠标事件可以到 100+Hz，而重画一帧气泡要十几毫秒；每帧都画会让事件
        排队、拖起来像粘住。这里只记最新状态，定时器到点画最后一帧。
        """
        if getattr(self, "_sel_redraw_after", None):
            return
        try:
            self._sel_redraw_after = self.root.after(20, self._flush_sel_redraw)
        except Exception:
            self._sel_redraw_after = None
            self._redraw_bubbles()

    def _flush_sel_redraw(self) -> None:
        self._sel_redraw_after = None
        if (getattr(self, "_feed_sel_drag", False)
                or getattr(self, "_sel_anchor", None) is not None):
            try:
                self._redraw_bubbles()
            except Exception as exc:
                print("sel redraw failed:", repr(exc), flush=True)

    def _sel_autoscroll(self, y) -> bool:
        """拖选到视口上下边缘时自己滚一小步（展开后的长消息也能一直选下去）。"""
        vt, vb = self._view
        if y < vt + 14:
            step = -18
        elif y > vb - 14:
            step = 18
        else:
            return False
        want = max(0, min(getattr(self, "_scroll_max", 0), self._scroll_px + step))
        if want == self._scroll_px:
            return False
        self._scroll_px = want
        self._scroll_target = want
        self._follow_bottom = False
        self._queue_sel_redraw()
        return True

    def _sel_edge_tick(self) -> None:
        """按住不动、鼠标停在视口边缘时，让自动滚动继续走。"""
        if not getattr(self, "_feed_sel_drag", False):
            return
        xy = getattr(self, "_last_sel_xy", None)
        if not xy:
            return
        if self._sel_autoscroll(xy[1]):
            vt, vb = self._view
            self._sel_extend(xy[0], max(vt, min(vb - 1, xy[1])))
            try:
                self.root.after(45, self._sel_edge_tick)
            except Exception:
                pass

    def _sel_finish(self) -> None:
        if not getattr(self, "_feed_sel_drag", False):
            return
        self._feed_sel_drag = False
        self._last_sel_xy = None
        a = getattr(self, "_sel_anchor", None)
        b = getattr(self, "_sel_focus", None)
        # 只是点了一下（没拖出范围）：和普通编辑器一致，清掉旧选区
        if a and b and a == b:
            self._clear_sel()

    def _clear_sel(self) -> bool:
        if (getattr(self, "_sel_anchor", None) is None
                and getattr(self, "_sel_focus", None) is None):
            return False
        self._sel_anchor = None
        self._sel_focus = None
        self._feed_sel_drag = False
        self._last_sel_xy = None
        try:
            self.canvas.delete("sel")
        except Exception:
            pass
        return True

    def _copy_selection(self, _e=None):
        """Ctrl+C / Ctrl+Insert：复制主窗里选中的文字。

        焦点在输入栏 / 改名框时**不接管**：Ctrl+C 该由 Entry 复制它自己的选区。
        """
        try:
            focus = self.root.focus_get()
        except Exception:
            focus = None
        if isinstance(focus, (tk.Entry, tk.Text)):
            return None
        text = self._feed_sel_text()
        if not text:
            return None
        import html as _h
        html = "".join("<div>" + (_h.escape(s) if s else "<br>") + "</div>"
                       for s in text.split("\n"))
        try:
            ok = _set_clipboard_rich(text, html, trail=False)
        except Exception as exc:
            print("copy selection failed:", repr(exc), flush=True)
            ok = False
        self._flash_status("已复制选中文字" if ok else "复制失败")
        return "break"

    def _scroll_by(self, delta: int) -> None:
        # 收起态没有列表：滚轮要么滚「新消息」气泡（`_wheel` 里先走那条），要么不动。
        # 落到这儿就会去重画底栏（`_follow_bottom` 那一段），把底栏画进气泡正文。
        if getattr(self, "_collapsed", False) or getattr(self, "_hidden", False):
            return
        if self._scroll_max <= 0:
            return
        # 单次重绘已经是毫秒级（整行文字 + 只重建气泡层），不再节流：
        # 直接应用最新偏移。节流窗口本身会额外加一帧延迟（实测 200ms+）。
        self._scroll_target = max(0, min(self._scroll_max,
                                        self._scroll_target + delta))
        self._follow_bottom = self._scroll_target >= self._scroll_max - 2
        # 自己滚回底部 = 已经看到最新，不用再提示（2026-11-06 用户要求 ②）
        if self._follow_bottom and getattr(self, "_new_below", False):
            self._new_below = False
            try:
                self._draw_history_bar()
            except Exception:
                pass
        self._apply_scroll()

    def _apply_scroll(self) -> None:
        self._scroll_timer = None
        if self._scroll_px == self._scroll_target:
            return
        self._scroll_px = self._scroll_target
        self._redraw_bubbles()
        # Tk 的 canvas 重绘是 idle 任务，不主动跑一次的话这一帧要等主循环空闲
        # 才上屏（实测滚一下画面 130-400ms 后才动）。这里当场把 idle 跑掉。
        try:
            self.canvas.update_idletasks()
        except Exception:
            pass

    def _redraw_feed_layer(self, restore: int | None = None) -> None:
        """展开态翻页 / 展开收起专用：重算消息布局 + 只重画气泡层。

        以前走 `_layout()`：整窗 delete("all")、重建标题栏/输入框、重贴底图、
        全部文字重画 —— 展开一条长消息后每格滚轮都付这一遍，就是掉帧。

        `restore`：收起展开气泡时，把列表滚动偏移还原到展开前的位置
        （展开态把 `_scroll_px` 强制成 0，不还原的话一收起来就跳回最顶端）。
        """
        if not self.FEED_LIST or not hasattr(self, "canvas"):
            return
        view_top, view_bottom = self._view
        entries, total_h = self._measure_feed(list(self.feed.messages),
                                              view_top, view_bottom)
        self._feed_entries = entries
        self._feed_total = total_h
        view_h = max(1, view_bottom - view_top)
        self._scroll_max = max(0, total_h - view_h)
        if self._expanded is not None:
            self._follow_bottom = False
            self._scroll_px = max(0, min(self._scroll_max, self._scroll_px))
        elif restore is not None:
            self._scroll_px = max(0, min(self._scroll_max, restore))
            self._follow_bottom = getattr(self, "_saved_follow", True)
        else:
            self._scroll_px = max(0, min(self._scroll_max, self._scroll_px))
            # 图片是异步加载的：加载完总高会变大，原本贴底的必须重新贴底，
            # 否则新图被顶到视口外、只剩一块空白（2026-11-05 实报）。
            if getattr(self, "_follow_bottom", True):
                self._scroll_px = self._scroll_max
        self._scroll_target = self._scroll_px
        self._redraw_bubbles()
        try:
            self.canvas.update_idletasks()
        except Exception:
            pass

    def _draw_feed_slots(self) -> None:
        w = self._geo.width
        shown = self.feed.visible()
        if shown:
            shapes, infos = self._message_shapes(shown)
        else:
            shapes, infos = self._shapes(w, self._geo.height), []
        if shapes != self._geo.shapes:
            with self._geo_lock:
                self._set_geometry(self._geo.with_shapes(shapes, plate=bool(shown)))
        # 试验：气泡底板用 canvas 圆角多边形画（不做图像合成，滚动时不用重算底图）
        if self.PLATE_CANVAS:
            for info in infos:
                x0, y0, x1, y1, r = info["shape"]
                if x1 <= x0 or y1 <= y0:
                    continue
                try:
                    self.canvas.create_polygon(
                        self._rounded_points(x0, y0, x1, y1, min(r, (y1 - y0) // 2), 14),
                        fill=("#63463a" if info["is_user"] else "#1a2e54"),
                        smooth=True, tags=("feed",))
                except Exception:
                    pass

        # 每条消息只按正文占一块；时间戳贴在气泡上方，不进框
        for info in infos:
            # 来自 DSH 的气泡：左边时间戳那一行贴一个小头像
            if not info["is_user"] and self._avatar_img is not None:
                try:
                    self.canvas.create_image(20, max(2, info["stamp_y"] - 4), anchor="nw",
                                             image=self._avatar_img, tags=("feed",))
                except Exception:
                    pass
            # 自己发的气泡：镜像到时间戳右侧，尺寸和间距与左边那颗一致
            if info["is_user"] and self._avatar_user_img is not None:
                try:
                    self.canvas.create_image(w - 48, max(2, info["stamp_y"] - 4), anchor="nw",
                                             image=self._avatar_user_img, tags=("feed",))
                except Exception:
                    pass
            if info["stamp"]:
                self.text.draw(info["tx"], info["stamp_y"], info["stamp"],
                               anchor=info["ta"], fill="#a8b7c9", size=9, tags=("feed",))
            for li, line in enumerate(info["lines"]):
                # 气泡里有底板，文字颜色固定、再补一层 1px 深色偏移当描边
                self.text.draw(info["tx"], info["ty"] + li * info["ls"], line,
                               anchor=info["ta"], fill="#edf6ff", size=11, tags=("feed",),
                               shadow=PLATE, adapt=not PLATE)
        self._hits.set_list("btn", [])
        for info in infos:
            btn = info.get("btn")
            if not btn:
                continue
            x0, y0, x1, y1 = btn
            try:
                self.canvas.create_polygon(
                    self._rounded_points(x0, y0, x1, y1, 9, 5),
                    fill="#000000", outline="#ffffff", smooth=True, tags=("feed",))
                self.text.draw((x0 + x1) // 2, (y0 + y1) // 2,
                               info.get("btn_label", "展开"), anchor="center",
                               fill="#ffffff", size=11, tags=("feed",))
            except Exception:
                pass
            self._hits.add("btn", (x0, y0, x1, y1), info.get("key"))
        if not shown:
            slot = self._geo.shapes[0]
            self.text.draw(w // 2, slot[1] + (slot[3] - slot[1]) // 2,
                           "在这里跟它说话 · 滚轮翻历史", anchor="center",
                           fill="#8e9db2", size=12, tags=("feed",))

    def _draw_input(self) -> None:
        geo = self._geo
        x0, y0, x1, y1, _r = geo.input_shape
        self._ensure_entry()
        # 框线先画：未聚焦暗淡、聚焦变白（2026-12-06，学 B 站弹幕输入框）
        self._draw_input_border()
        # Entry 放到 2x2 且底色是键色：真正显示的文字画在 Canvas 上，
        # 否则玻璃里会出现一个突兀的黑条（IME 候选框仍然正常）。
        self._entry_item = self.canvas.create_window(
            x0 + 84, y0 + 27, window=self._entry, anchor="w",
            width=2, height=2, tags=("feed", "chrome"))
        self._render_input()
        sx0, sy0, sx1, sy1, _r = geo.send_shape
        self.text.draw((sx0 + sx1) // 2, sy0 + 27, "发送", tags=("send", "feed", "chrome"),
                       fill="#ffffff", size=12, bold=True)
        self._draw_mic_dot()

    INPUT_EDGE_IDLE = "#3a4759"
    INPUT_EDGE_FOCUS = "#ffffff"

    def _input_focused(self) -> bool:
        """输入框自己有没有焦点（点进去才算 —— 窗被聚焦不算）。"""
        try:
            return (bool(getattr(self, "_input_active", False))
                    and self._entry is not None
                    and self.root.focus_get() is self._entry)
        except Exception:
            return False

    def _draw_input_border(self) -> None:
        """输入框的框线：未聚焦暗淡、聚焦白色（2026-12-06，学 B 站弹幕输入框）。"""
        c = self.canvas
        try:
            c.delete("inputborder")
        except Exception:
            pass
        try:
            x0, y0, x1, y1, r = self._geo.input_shape
            if x1 <= x0 or y1 <= y0:
                return
            c.create_polygon(
                self._rounded_points(x0, y0, x1, y1, r, 12),
                fill="", width=1, smooth=True,
                outline=(self.INPUT_EDGE_FOCUS if self._input_focused() else self.INPUT_EDGE_IDLE),
                tags=("inputborder", "chrome"))
        except Exception:
            pass

    def _on_input_focus(self, on: bool) -> None:
        """输入框聚焦 / 失焦：框往下展开、框线变白、光标（2026-12-06）。

        2026-12-07 补：**只有鼠标点进输入框**才允许聚焦并展开。窗被拖动 / 从别的应用
        切回来时，Tk 会把焦点还给窗口里上一次的控件；隐藏 Entry 就在那里，于是拖一下窗
        它自己展开（用户实报）。`_input_active` 由 `_focus_input` / `_insert_draft`
        显式置位；没有这个标记的 FocusIn 一律把焦点交回 root，不展开。
        """
        if on and not getattr(self, "_input_active", False):
            try:
                self.root.after_idle(self._blur_input_unless_clicked)
            except Exception:
                self._blur_input()
            return
        if not on:
            self._input_active = False
        try:
            self._set_input_expanded(on)
        except Exception as exc:
            print("input expand failed:", repr(exc), flush=True)
        try:
            self._draw_input_border()
        except Exception:
            pass
        self._render_input()

    def _blur_input_unless_clicked(self) -> None:
        """rejected FocusIn 排到 idle 的收尾：这期间如果用户真点进了输入框，就别收。

        场景是「窗不活跃 → 点输入框」：系统先把焦点还给隐藏 Entry（触发 FocusIn），
        紧接着才是 ButtonPress。如果无条件 `_blur_input`，会把刚点进来的这一次收掉，
        用户得点第二次才进得去。`_focus_input` 已把标记置 True，这里看到它就不动手。
        """
        if not getattr(self, "_input_active", False):
            self._blur_input()

    def _blur_input(self) -> None:
        """把键盘焦点从隐藏 Entry 收回 root，并清掉「点进来的」标记（2026-12-07）。

        拖动 / 缩放窗之前调用：那两下都不是点输入框，不该让它保持聚焦或展开。
        Entry 本来就没焦点、却还留着展开那一截时（状态不一致），也顺手收掉。
        """
        self._input_active = False
        try:
            if self._entry is not None and self.root.focus_get() is self._entry:
                self.root.focus_set()
            elif getattr(self, "_input_extra", 0):
                self._set_input_expanded(False)
        except Exception:
            pass

    def _set_input_expanded(self, on: bool) -> None:
        """聚焦时把窗往下长 `INPUT_EXPAND_H`，输入框顶边不动、底边跟着长。

        为什么不改布局常量、只改高度：`chat_layout` / `slabs_for` 都按
        `h - input_extra` 算上面那些内容（见 `glass_geometry`），所以消息区不会重排；
        用户态高度记在 `_saved_h` 里，不读当前窗高（`_save_geometry` 的规矩）。
        """
        want = INPUT_EXPAND_H if on else 0
        if getattr(self, "_input_extra", 0) == want:
            return
        if getattr(self, "_collapsed", False) or getattr(self, "_hidden", False):
            return
        self._sync_pos()
        w = self._geo.width
        h = self._geo.height + (want - self._input_extra)
        self._input_extra = want
        self._input_expanded = bool(want)
        try:
            self._defer_canvas_size = True
            self._rebuild(w, h)
            self._defer_canvas_size = False
            self._place_now(w, h)
            self.canvas.config(width=w, height=h)
            self.root.update_idletasks()
        except Exception:
            self._defer_canvas_size = False
            raise

    def _ensure_input_open(self) -> None:
        """把输入框摆成「已点进来」的样子：展开 + 白框线。幂等，重复调不晃。

        为什么不能只等 Entry 的 `<FocusIn>`（2026-12-13 实报 + 日志实证）：
        `focus_force()` 在「Tk 已经认为焦点就在 Entry 上」时**不产生新的 FocusIn**。
        而窗从非活跃状态被点亮、点进输入框时恰好是这个顺序 —— 系统先把焦点还给
        Entry（那次 FocusIn 还没有 `_input_active`，被 `_on_input_focus` 拒掉，只排了
        一个 idle 收尾），紧接着的 ButtonPress 才把标记置 True。于是这一次点击
        **从来没有展开**：框聚焦了、白框线有了，高度不动；再点也还是不展开，因为
        焦点一直留在 Entry 上，后面每次点击都不会再有 FocusIn 来触发。
        用户看到的是「第一次能展开，取消聚焦再聚焦就展不开」（2026-12-13 22:5x 实报）。
        """
        try:
            self._set_input_expanded(True)
            self._draw_input_border()
        except Exception as exc:
            print("input expand failed:", repr(exc), flush=True)

    MIC_DOT_ON = "#e05a5a"
    MIC_DOT_OFF = "#6b7686"

    def _draw_mic_dot(self) -> None:
        """输入栏里麦克风图标右边那颗小圆点：灰=关、红=开（2026-11-07 用户要求）。

        麦克风图标本身烘在玻璃底图里（`paste_mic`），这颗点画在 Canvas 上，
        所以开/关要自己重画 —— 调用点是 `_draw_input` 和三个改状态的地方。
        """
        c = self.canvas
        try:
            c.delete("micdot")
        except Exception:
            pass
        if getattr(self, "_collapsed", False) or getattr(self, "_hidden", False):
            return
        try:
            mx, my = self._geo.mic_pos
        except Exception:
            return
        on = self._mic_proc is not None and self._mic_proc.poll() is None
        cx, cy = mx + MIC_SIZE + 9, my + MIC_SIZE // 2
        try:
            c.create_oval(cx - 4, cy - 4, cx + 4, cy + 4,
                          fill=(self.MIC_DOT_ON if on else self.MIC_DOT_OFF),
                          outline="", tags=("micdot", "chrome"))
        except Exception:
            pass

    # ---- 底部「历史记录」那一栏（2026-11-06） ----

    HISTORY_LABEL = "收藏/历史"
    HISTORY_LABEL_SHORT = "收藏"

    def _draw_history_bar(self) -> None:
        """输入栏上方那一行：左边一颗【历史记录】胶囊，右边一句话数。

        位置按"底块"算：底块现在从 h-130 开始（SLAB_BOT_H=118），这条占
        h-126..h-86，下面 h-80 起才是输入框，两者不重叠。
        """
        c = self.canvas
        w, h = self._geo.width, self._geo.height
        # 输入框聚焦展开的那一截不算"底部"：这一行和分割线都跟着**没展开**的高度走，
        # 否则输入框长高时它们会被顶着往下挪、压进输入框里（2026-12-06）。
        h -= getattr(self._geo, "input_extra", 0)
        # 自己那几样先删掉再画：这个函数会被「回到最新」的显隐单独重调，
        # 不删就会一层层叠上去（2026-11-06）
        try:
            c.delete("historybtn")
            c.delete("jumpbtn")
        except Exception:
            pass
        # 收起态没有底栏。`_scroll_by` / `_refresh_history_btn` 这些晚到的调用仍可能
        # 走到这儿 —— 那时 h 已经被「新消息」气泡撑高，底栏就画进气泡正文里：
        # 2026-12-10 实报，那颗「收藏」胶囊压在两行字上，旁边还浮着「N 个历史会话」。
        # 删完自己那几样就回，同时把命中矩形清掉（不能留着让下一次点击又触发）。
        self._hits.put("history", None)
        self._hits.put("jump", None)
        if getattr(self, "_collapsed", False) or getattr(self, "_hidden", False):
            self._hist_hint_end = 0
            self._price_chip_x0 = None
            return
        # 主对话区和这一栏之间的白色分割线：落在主体玻璃与底块之间的透明缝里
        # （主体到 h-142，底块从 h-130 起），和标题栏下面那条一样只做内缩的一段
        try:
            c.create_line(40, h - 136, w - 40, h - 136, fill="#ffffff", width=1,
                          tags=("historybtn", "hdivider"))
        except Exception:
            pass
        y0, y1 = h - 126, h - 86
        f = self.fonts.get(11)
        cy = (y0 + y1) // 2
        x0 = 36
        # 「收藏/历史」比原来的「历史记录」宽一点：极窄窗退成「收藏」，
        # 否则右边那串（回到最新 / 会话数 / 价格标签）就没地方了（2026-11-06）
        label = self.HISTORY_LABEL if w >= 520 else self.HISTORY_LABEL_SHORT
        x1 = x0 + f.measure(label) + 30
        try:
            # 回顾窗开着的时候按钮压成高亮，明确「再点一次就是关」
            on = self._hist_alive()
            c.create_polygon(self._rounded_points(x0, y0, x1, y1, 20, 5),
                             fill=("#17324f" if on else "#000000"),
                             outline=(BTN_EDGE_ON if on else BTN_EDGE), smooth=True,
                             tags=("historybtn", "chrome"))
            if label == self.HISTORY_LABEL:
                # 2026-11-06 用户要求：「收藏」黄字，「/历史」保持白字。
                # **adapt=False**：这颗字压在自己的黑药丸上，底板颜色是定的；
                # 交给 `TextLayer.adapt()` 翻色的话，它会按"背后暗"翻成白色 ——
                # 于是重开窗之后「收藏」变白（2026-12-06 实报）。有底板的字一律固定色。
                p1, p2 = "收藏", label[len("收藏"):]
                start = (x0 + x1) / 2 - f.measure(label) / 2
                self.text.draw(start, cy, p1, anchor="w", fill="#e8c34a", size=11,
                               tags=("historybtn", "chrome"), adapt=False, per_char=False)
                self.text.draw(start + f.measure(p1), cy, p2, anchor="w",
                               fill="#ffffff", size=11, tags=("historybtn", "chrome"),
                               adapt=False, per_char=False)
            else:
                # 窄窗只剩「收藏」两个字：整颗黄字（同样固定色）
                self.text.draw((x0 + x1) // 2, cy, label, anchor="center",
                               fill="#e8c34a", size=11, tags=("historybtn", "chrome"),
                               adapt=False, per_char=False)
        except Exception:
            self._hits.put("history", None)
            return
        self._hits.put("history", (x0, y0, x1, y1))
        # 右边：还有几个历史会话。
        # 2026-11-06 用户要求：**窄窗优先保价格标签** —— 这句可以缩成「8 条」甚至不画，
        # 但时段标签必须回来。所以先给价格标签占好位，再拿剩下的宽度挑文案。
        try:
            n = len([g for g in self._history_sessions() if g["sid"]])
        except Exception:
            n = 0
        f9 = self.fonts.get(9)
        chip = self._price_chip_text()
        chip_w = (f9.measure(chip[0]) + 34) if chip else 0
        MIN_GAP = 16
        chip_fits = bool(chip) and (w - 36 - chip_w - MIN_GAP) >= (x1 + 14)
        right_limit = (w - 36 - chip_w) if chip_fits else (w - 36)
        # ② 先给「回到最新」留位：它是功能，比「8 条」这种装饰重要，
        #    窄窗时宁可把会话数缩没，也要留得下那颗按钮（2026-11-06）
        jump_reserve = 0
        if (getattr(self, "_new_below", False) and not getattr(self, "_collapsed", False)
                and getattr(self, "_expanded", None) is None):
            room_j = (right_limit - 12) - (x1 + 14 + MIN_GAP)
            for cand in ("↓ 回到最新", "回到最新", "↓ 最新", "最新", "↓"):
                cw = f9.measure(cand) + (16 if len(cand) <= 2 else 20)
                if cw <= room_j:
                    jump_reserve = cw + MIN_GAP
                    break
        room = right_limit - MIN_GAP - jump_reserve - (x1 + 14)
        hint = ""
        for cand in ((f"{n} 个历史会话" if n else "还没有历史会话"),
                     (f"{n} 个会话" if n else "没有历史会话"),
                     (f"{n} 条" if n else "")):
            if cand and f9.measure(cand) <= room:
                hint = cand
                break
        if hint:
            # 2026-11-06 用户要求靠左：紧跟在【历史记录】胶囊右边，不再贴窗右缘
            self.text.draw(x1 + 14, cy, hint, anchor="w", fill="#8e9db2",
                           size=9, tags=("historybtn", "chrome"))
            self._hist_hint_end = x1 + 14 + f9.measure(hint)
        else:
            self._hist_hint_end = x1 + 14
        # 右端空位放价格时段标签（2026-11-06 用户要求）
        self._draw_price_chip()
        # ② 「回到最新」：价格标签左边、历史会话数右边的空位（用户 2026-11-06 指定）
        self._draw_jump_button()

    def _draw_jump_button(self) -> None:
        """② 「↓ 回到最新」：**只在**「不在底部」且「有新消息进来」时出现。

        点了 / 自己滚到底就消失（`_jump_to_latest` 与 `_scroll_by` 里清标记）。
        仅主窗展开态有这一条（收起态没有底栏）。
        """
        c = self.canvas
        self._hits.put("jump", None)
        if not getattr(self, "_new_below", False):
            return
        if getattr(self, "_collapsed", False) or getattr(self, "_hidden", False):
            return
        if getattr(self, "_expanded", None) is not None:
            return
        w, h = self._geo.width, self._geo.height
        # 同上：底栏这些贴件都按"没展开"的高度算（2026-12-06）
        h -= getattr(self._geo, "input_extra", 0)
        f9 = self.fonts.get(9)
        x0 = float(getattr(self, "_hist_hint_end", 0) or 0) + 16
        right_limit = getattr(self, "_price_chip_x0", None)
        if right_limit is None:
            right_limit = w - 36
        # 位置是"历史会话数右边 → 价格标签左边"，窄窗就这么窄：按宽度退到更短的文案，
        # 一个都放不下才不画（2026-11-06 实报 651 宽时「↓ 回到最新」塞不进去、整个按钮消失）
        avail = right_limit - 12 - x0
        label, bw = None, 0.0
        for cand in ("↓ 回到最新", "回到最新", "↓ 最新", "最新", "↓"):
            pad = 16 if len(cand) <= 2 else 20
            cw = f9.measure(cand) + pad
            if cw <= avail:
                label, bw = cand, cw
                break
        if label is None:
            return
        x1 = x0 + bw
        cy = h - 106
        try:
            c.create_polygon(self._rounded_points(x0, cy - 11, x1, cy + 11, 11, 5),
                             fill="#17324f", outline=BTN_EDGE_ON, smooth=True,
                             tags=("jumpbtn", "chrome"))
            self.text.draw((x0 + x1) / 2, cy, label, anchor="center",
                           fill="#ffffff", size=9, tags=("jumpbtn", "chrome"))
            self._hits.put("jump", (x0, cy - 11, x1, cy + 11))
        except Exception:
            self._hits.put("jump", None)

    def _jump_to_latest(self) -> None:
        """滚回底部，并把「回到最新」收掉。"""
        # 收起态的 `jump` 命中区可能是展开态留下的（`_press` 先命中它再判状态）：
        # 那时列表不可见，什么都不能画，只把标记收掉。
        if getattr(self, "_collapsed", False) or getattr(self, "_hidden", False):
            self._new_below = False
            return
        self._new_below = False
        self._follow_bottom = True
        if getattr(self, "_scroll_max", 0) > 0:
            self._scroll_px = self._scroll_max
            self._scroll_target = self._scroll_max
        try:
            self._redraw_bubbles()
        except Exception:
            pass
        try:
            self._draw_history_bar()
        except Exception:
            pass

    def _price_chip_text(self):
        """(文字, 是否高峰)；离切换不到 30 分钟时附倒计时，口径同 dsh-price-period。"""

        if not price_chip_enabled():
            return None
        try:
            peak, remain, next_peak, _holiday = price_period()
        except Exception:
            return None
        label = "高峰期" if peak else "半价期"
        if remain is not None and 0 < remain < 30 * 60:
            total = max(0, int(remain + 0.999))
            hours, rest = divmod(total, 3600)
            minutes, seconds = divmod(rest, 60)
            left = (f"{hours}:{minutes:02d}:{seconds:02d}" if hours
                    else f"{minutes:02d}:{seconds:02d}")
            label += f" · {'距高峰' if next_peak else '距半价'} {left}"
        return label, peak

    def _draw_price_chip(self) -> None:
        """底栏右侧那枚时段标签：绿=半价期、橙=高峰期，放不下就不画。"""
        c = self.canvas
        try:
            c.delete("pricechip")
        except Exception:
            pass
        if getattr(self, "_collapsed", False) or getattr(self, "_hidden", False):
            return
        info = self._price_chip_text()
        if not info:
            return
        text, peak = info
        w, h = self._geo.width, self._geo.height
        # 同上：价格标签贴在底栏那一行，别跟着输入框展开往下跑（2026-12-06）
        h -= getattr(self._geo, "input_extra", 0)
        f9 = self.fonts.get(9)
        chip_w = f9.measure(text) + 34
        x1 = w - 36
        x0 = x1 - chip_w
        if chip_w < 60 or x0 < getattr(self, "_hist_hint_end", 0) + 16:
            self._price_chip_x0 = None
            return
        self._price_chip_x0 = x0
        cy = h - 106
        col = "#f0a020" if peak else "#3ddc84"
        try:
            c.create_polygon(self._rounded_points(x0, cy - 11, x1, cy + 11, 11, 5),
                             fill="#0f1612", outline="#243029", smooth=True,
                             tags=("pricechip", "chrome"))
            c.create_oval(x0 + 10, cy - 3, x0 + 16, cy + 3, fill=col, outline="",
                          tags=("pricechip", "chrome"))
            self.text.draw(x0 + 22, cy, text, anchor="w", fill=col, size=9,
                           tags=("pricechip", "chrome"))
        except Exception:
            pass

    def _price_tick(self) -> None:
        """每秒重算一次：跨期与倒计时都靠它；文字没变就不重画。"""
        try:
            info = self._price_chip_text()
            if info != getattr(self, "_price_last", None):
                self._price_last = info
                self._draw_price_chip()
        except Exception:
            pass
        try:
            self.root.after(1000, self._price_tick)
        except Exception:
            pass

    # ---- 历史记录弹窗：先选会话，再只看那一个会话（2026-11-06 第二轮改版） ----
    #
    # 用户要求：① 和主窗同一个风格；② 列表要有上下滚动栏，关窗按钮只留右上角 ✕；
    # ③ 历史里要能看图片，含双方头像。所以不再是 Tk 控件拼的普通窗，改成和主窗
    # 同一套画法：无边框 Toplevel + `-transparentcolor` 抠圆角 + Canvas 自绘
    # （圆角面板 / 胶囊 / 气泡 / 头像 / 图片），文字走同一套 `_seg_lines` + `_run_font`
    # 折行，颜色、字体、圆角半径全部复用主窗。

    HIST_W, HIST_H = 480, 660
    # 回顾窗可拖边角缩放（2026-11-09 用户要求）：下限取「正文页折行还看得下去」的宽度，
    # 上限每次按下按虚拟桌面现算。尺寸记在 `watch-window.json` 的 `historySize`。
    HIST_MIN_W, HIST_MIN_H = 360, 420
    H_PANEL = "#0a1017"
    H_ROW = "#121c2a"
    H_ROW_HL = "#1b2839"
    H_TEXT = "#eaf3ff"
    H_MUTED = "#8e9db2"
    H_AV = 26

    def _history_window(self):
        st = getattr(self, "_hist", None)
        if st is not None:
            try:
                if st["win"].winfo_exists():
                    return st["win"]
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except Exception:
            pass
        self._dialogs_topmost(win)
        w, h = self._hist_size()
        x = self._x - w - 14
        if x < 10:
            x = min(self._x + self._geo.width + 14, self._sw - w - 10)
        x = max(10, x)
        y = max(10, min(self._y, self._sh - h - 10))
        win.geometry(f"{w}x{h}+{x}+{y}")
        canvas = tk.Canvas(win, bg=KEY, highlightthickness=0, bd=0, width=w, height=h)
        canvas.pack(fill="both", expand=True)
        self._hist = {
            "win": win, "canvas": canvas, "w": w, "h": h,
            "text": TextLayer(self.root, canvas, self.fonts),
            "page": None, "sid": None, "scroll": 0, "total": 0, "max": 0,
            "view": None, "rows": [], "close": None, "back": None,
            "track": None, "thumb": None, "drag": None, "sb_drag": None,
            "hover_sid": None,
            # 拖边角缩放（2026-11-09）：`resize` = 这次拖的是哪条边/哪个角，
            # `resize_target` = 节流后要落到的最终框，松手按它补最后一帧。
            "resize": None, "resize_target": None, "resize_at": 0.0,
            # 标题栏那两口（短 id / 标题）：拖手期间重画标题栏时不用再去读标题文件
            "h_head": ("", ""),
            # 2026-11-06：正文里的「展开某条」状态（按 at 认），展开后标题栏出【收回】
            "expanded": None, "chip": None, "expand_hits": [],
            # 气泡文字选择（2026-11-10，主窗同款）：状态都挂在这个 dict 上，关窗即丢
            "sel_lines": [], "sel_anchor": None, "sel_focus": None,
            "sel_drag": False, "sel_last_xy": None, "sel_after": None,
            "sel_click": None, "sel_count": 0,
        }
        canvas.bind("<MouseWheel>", self._hist_wheel)
        canvas.bind("<ButtonPress-1>", self._hist_press)
        canvas.bind("<Button-3>", self._hist_menu_open)   # 气泡图片右键菜单（2026-11-06）
        canvas.bind("<B1-Motion>", self._hist_motion)
        canvas.bind("<ButtonRelease-1>", self._hist_release)
        canvas.bind("<Motion>", self._hist_hover)
        # 复制选区 / 清选区：绑在 Toplevel 上（canvas 的 bindtags 里含 toplevel，
        # 焦点在窗或画布上都能收到）
        for seq in ("<Control-c>", "<Control-C>", "<Control-Insert>"):
            win.bind(seq, self._hist_copy_selection)
        win.bind("<Escape>", self._hist_escape)
        win.protocol("WM_DELETE_WINDOW", self._close_history)
        return win

    # ---- 回顾窗尺寸：记忆 + 拖边角缩放（2026-11-09 用户要求） ----

    def _hist_size(self):
        """回顾窗该用多大：`watch-window.json` 的 `historySize`（"WxH"），解不出用默认。

        只记尺寸不记位置（用户 2026-11-09 选的口径）：位置每次打开都按主窗现摆。
        """
        w, h = self.HIST_W, self.HIST_H
        try:
            raw = read_config().get("historySize")
            if isinstance(raw, str):
                a, b = raw.lower().split("x", 1)
                w, h = int(float(a)), int(float(b))
        except Exception:
            w, h = self.HIST_W, self.HIST_H
        vw = int(self._vw or self._sw or 0)
        vh = int(self._vh or self._sh or 0)
        if vw > self.HIST_MIN_W + 20:
            w = min(w, vw - 20)
        if vh > self.HIST_MIN_H + 20:
            h = min(h, vh - 20)
        return int(max(self.HIST_MIN_W, w)), int(max(self.HIST_MIN_H, h))

    def _save_hist_size(self, w: int, h: int) -> None:
        """写回 `watch-window.json`。`write_config` 是读-改-写，不会碰 geometry /
        capturable 那些键。"""
        try:
            write_config({"historySize": f"{int(w)}x{int(h)}"})
        except Exception as exc:
            print("history size save failed:", repr(exc), flush=True)

    def _hist_edge_at(self, x, y):
        """鼠标在回顾窗的哪条边 / 哪个角上；`None` = 窗内。

        两个必须知道的坑：
        ① 面板自己缩进 5px（`_hist_chrome` 的 `_rounded_points(5, 5, w-5, h-5, 30, 6)`），
           外面那圈是 `-transparentcolor` 的 KEY 色 —— 那几像素**点不到**（鼠标穿透 /
           命中 DWM 非客户区），所以命中带要按「面板边缘」往里量，不是按窗口外沿；
        ② 右边 `w-23` 是滚动条轨道、底部 `h-32` 是「自动清理」那一行，边带放宽到 20px
           会把它们吃掉。所以边只有 8px，靠四个角（34px）给用户好抓的地方。
        """
        st = self._hist
        if not st:
            return None
        w, h = st["w"], st["h"]
        inset, edge, corner = 5, 8, 34
        if x <= corner and y <= corner:
            return "nw"
        if x >= w - corner and y <= corner:
            return "ne"
        if x <= corner and y >= h - corner:
            return "sw"
        if x >= w - corner and y >= h - corner:
            return "se"
        if y <= inset + edge:
            return None          # 顶部中间只拖动，不缩放（和主窗同一条规矩）
        if x <= inset + edge:
            return "w"
        if x >= w - inset - edge:
            return "e"
        if y >= h - inset - edge:
            return "s"
        return None

    def _hist_live_frame(self) -> None:
        """拖边角期间的一帧：只画底板 + 标题栏。

        正文要按新宽度重折行（`_hist_measure` → `_seg_lines` 按 `(文本, 宽度)` 缓存，
        **每一个新宽度都是全量重算**），拖手时 20fps 重排必掉帧 —— 而且它和主窗共用
        一个 Tk 主循环，卡住的就是主窗那边的画面。这里每拍只重建十几个 item，
        松手 `_hist_finish_resize()` 再整体重排。
        """
        st = self._hist
        if not st:
            return
        st["canvas"].delete("all")
        st["text"].reset()
        st["rows"] = []
        st["bubble_hits"] = []
        st["img_hits"] = []
        st["del_hits"] = []
        st["expand_hits"] = []
        sid, title = st.get("h_head") or ("", "")
        self._hist_chrome(sid, title)

    def _hist_apply_size(self, w: int, h: int, x: int, y: int,
                         live: bool = True) -> None:
        st = self._hist
        if not st:
            return
        w, h = int(w), int(h)
        st["w"], st["h"] = w, h
        st["win"].geometry(f"{w}x{h}+{int(x)}+{int(y)}")
        try:
            # canvas 是 `pack(fill=both)`：窗口变大时它自己会跟着长，缩小时不跟，
            # 所以显式改一次请求尺寸，让画布坐标和 `st["w"]/["h"]` 始终一致。
            st["canvas"].config(width=w, height=h)
        except Exception:
            pass
        if live:
            self._hist_live_frame()

    def _hist_finish_resize(self) -> None:
        """松手：补最后一帧尺寸 → 记盘 → 按新尺寸整体重排。"""
        st = self._hist
        if not st:
            return
        target = st.get("resize_target")
        st["resize_target"] = None
        st["resize_at"] = 0.0
        if target:
            self._hist_apply_size(target[0], target[1], target[2], target[3],
                                  live=False)
        w, h = int(st["w"]), int(st["h"])
        self._save_hist_size(w, h)
        self._hist_rebuild()
        print(f"[hist] resize {w}x{h} saved", flush=True)

    def _hist_rebuild(self) -> None:
        """按当前 `st["w"]/["h"]` 重排这一页（只在松手后走一次）。"""
        st = self._hist
        if not st:
            return
        try:
            if st.get("page") in ("viewer", "fav"):
                self._hist_relayout_keep_scroll()
            else:
                st["canvas"].delete("all")
                st["text"].reset()
                st["rows"] = []
                self._hist_draw_list()
        except Exception as exc:
            print("history relayout failed:", repr(exc), flush=True)

    def _hist_clear(self):
        st = self._hist
        st["canvas"].delete("all")
        st["text"].reset()
        st["rows"] = []
        st["close"] = None
        st["back"] = None
        st["latest"] = None
        st["hover_latest"] = False
        st["hover_sid"] = None
        st["track"] = None
        st["thumb"] = None
        st["view"] = None
        st["drag"] = None
        st["sb_drag"] = None
        st["img_hits"] = []
        st["bubble_hits"] = []
        st["del_hits"] = []
        st["fav_hit"] = None
        st["sort"] = None
        st["cleanup_rect"] = None
        st["cleanup_days_rect"] = None
        st["expand_hits"] = []
        st["chip"] = None
        # 清页/换页：文字选区一起清（旧偏移不属于新一页的展示文本）
        st["sel_lines"] = []
        st["sel_anchor"] = None
        st["sel_focus"] = None
        st["sel_drag"] = False
        st["sel_last_xy"] = None
        st["sel_after"] = None
        st["sel_click"] = None
        st["sel_count"] = 0
        if "expanded" not in st:
            st["expanded"] = None

    def _close_history(self) -> None:
        st = getattr(self, "_hist", None)
        self._hist = None
        try:
            if st is not None:
                # 松手已经记过一次；这里再记一次是兜底（拖到一半就被程序化关窗）
                self._save_hist_size(st.get("w") or self.HIST_W,
                                     st.get("h") or self.HIST_H)
                st["win"].destroy()
        except Exception:
            pass
        self._refresh_history_btn()

    def _open_history(self, sid: str | None = None) -> None:
        """点【历史记录】：`sid` 为空 → 选会话列表；给了 → 直接看那个会话。"""
        if sid:
            self._history_show_session(sid)
        else:
            self._history_show_list()
        self._refresh_history_btn()

    def _hist_alive(self) -> bool:
        """回顾窗现在是不是开着（底栏按钮拿它做「开/关」切换）。"""
        st = getattr(self, "_hist", None)
        if not st:
            return False
        try:
            return bool(st["win"].winfo_exists())
        except Exception:
            return False

    def _toggle_history(self) -> None:
        if self._hist_alive():
            self._close_history()
        else:
            self._open_history()

    def _refresh_history_btn(self) -> None:
        """开/关回顾窗之后只重画底栏那颗按钮（不整窗重排）。"""
        try:
            self.canvas.delete("historybtn")
            self._draw_history_bar()
            self.text.refresh()
        except Exception as exc:
            print("history btn refresh failed:", repr(exc), flush=True)

    def _bind_to(self, sid: str) -> bool:
        """把主窗关联切到 `sid`：等同窗内【关联变更】确定，只是不用手打 ID。"""
        try:
            self._write_bound_session(sid)
        except Exception as exc:
            print("bind failed:", repr(exc), flush=True)
            return False
        self._bound_full = sid
        self._bound_sid = self._read_bound_session()
        self._clear_sel()          # 换会话 = 整条消息流都换了，旧选区没有意义
        self._touch_group(sid)
        self.feed.set_sid(sid)
        self._follow_bottom = True
        self._refresh_feed()
        self._refresh_header()
        return True

    def _back_to_latest(self) -> None:
        """「返回最新对话」：把主窗切回最新那个会话，关掉回顾窗，落回最新一条。

        这条专门救"用【关联变更】切到旧对话之后回不去了"——不用再记/输会话 ID。
        """
        st = self._hist or {}
        sid = st.get("latest_sid") or ""
        if sid:
            self._bind_to(sid)
        self._close_history()
        try:
            if getattr(self, "_expanded", None) is not None:
                self._expanded = None
                self._refresh_chip()
            self._follow_bottom = True
            self._scroll_px = getattr(self, "_scroll_max", 0)
            self._scroll_target = self._scroll_px
            self._redraw_feed_layer(None)
        except Exception as exc:
            print("back to latest failed:", repr(exc), flush=True)
        self._refresh_header()

    # ---- 公共外观：圆角面板 + 标题栏（蓝点 / 名字 / ✕）+ 分割线 ----

    def _hist_chrome(self, sid: str = "", title: str = "") -> None:
        """标题栏：蓝点 +「回顾」（和主窗「DSH」同款）+ 会话标题（没有标题就用短 ID）。"""
        st = self._hist
        # 记下这两口：拖边角期间 `_hist_live_frame()` 要重画标题栏，但不能再去读标题文件
        st["h_head"] = (sid or "", title or "")
        c, w, h = st["canvas"], st["w"], st["h"]
        c.create_polygon(self._rounded_points(5, 5, w - 5, h - 5, 30, 6),
                         fill=self.H_PANEL, outline="", smooth=True, tags=("panel",))
        c.create_oval(40, 34, 52, 46, outline="#2b4d73", width=1, tags=("hhead",))
        c.create_oval(43, 37, 49, 43, fill="#0a84ff", outline="", tags=("hhead",))
        c.create_text(62, 40, text="回顾", anchor="w", fill="#f7fbff",
                      font=self.fonts.spec(16, True), tags=("hhead",))
        if sid:
            # 和主窗标题栏里的会话 ID 同一档：10px、灰蓝、紧跟在名字后面（这段靠左）
            nx = 62 + self.fonts.get(16, True).measure("回顾") + 10
            label = self._fit_text(self.fonts.get(10), title or sid,
                                   max(20.0, (w - 60) - nx))
            c.create_text(nx, 40, text=label, anchor="w", fill="#8e9db2",
                          font=self.fonts.spec(10), tags=("hhead",))
        # 2026-11-06 用户要求 ⑤：「收回」不再放标题栏，改画在已展开那条的时间戳右边
        # （见 `_hist_paint`）。标题栏这里只负责把旧值清掉。
        st["chip"] = None
        c.create_text(w - 40, 40, text="✕", anchor="center", fill="#9fb0c8",
                      font=self.fonts.spec(13), tags=("hhead",))
        st["close"] = (w - 58, 22, w - 22, 58)
        c.create_line(28, 76, w - 28, 76, fill="#ffffff", width=1, tags=("hhead",))

    def _chat_log(self) -> ChatLog:
        """`chat.jsonl` 的增量读（`chat_log.py`）。窗里所有「最近 4000 行」共用它。"""
        log = getattr(self, "_chat_log_obj", None)
        if log is None:
            log = ChatLog(CHAT_FILE)
            self._chat_log_obj = log
        return log

    def _chat_entries(self) -> list[dict]:
        """`chat.jsonl` 最近 4000 行的解析结果（`ChatLog` 增量缓存）。

        为什么要有它（2026-11-27 实测）：回顾列表每滚一格都会重画整页，而画之前要同时问
        `_history_sessions()`（列有哪些会话）和 `_chat_sessions()`（谁最新）—— 两个函数各自
        把 1.7 MB / 2236 行整份 `json.loads` 一遍，**各 47 ms**，一滚就是近百毫秒，
        手感就是「卡手」。文件没变就不该再解析。

        2026-11-27 再进一步：旧版按 `(mtime_ns, size)` 缓存**整份解析结果**，文件一变
        （正常追加也算）就整份重读。现在追加只读新追加的那截 —— 默认清理关着、文件只增
        不减，复盘 `see_now/chat.jsonl` 已经 1.8 MB，每来一条消息重付一次没有道理。
        """
        log = self._chat_log()
        log.refresh()
        return log.entries()

    def _chat_sessions(self) -> dict:
        """{sid: {sid, firstAt, lastAt}} —— 从 chat.jsonl 现算（最多 4000 行）。

        和 `_chat_entries()` 同一个版本号：滚一格重画一次，不能每次再扫 2240 行
        （`_latest_other_session` 每画一次就要问它一遍）。
        """
        log = self._chat_log()
        log.refresh()
        if getattr(self, "_chat_sess_ver", None) == log.version:
            return self._chat_sess_cache
        out = aggregate_sessions(log.entries())
        self._chat_sess_ver = log.version
        self._chat_sess_cache = out
        return out

    def _latest_other_session(self) -> dict | None:
        """「最新对话」= 首条消息时间最新的那个会话。

        用它的场景（用户 2026-11-06 补充）：主窗【关联变更】切到了旧对话之后，
        想回到"原本的新对话"却懒得再输一遍会话 ID。所以：
        - 当前已经绑在最新那个上（或者当前会话还一条记录都没有）→ 返回 None，那一行不画；
        - 否则返回 {sid, short}，点一下就把主窗关联切回去（等同【关联变更】确定）。
        """
        cur = getattr(self, "_bound_full", "")
        stats = self._chat_sessions()
        if not stats or cur not in stats:
            return None
        newest = max(stats.values(), key=lambda g: (g["firstAt"], g["lastAt"]))
        if newest["sid"] == cur:
            return None
        sid = newest["sid"]
        short = sid[len("session-"):][:8] if sid.startswith("session-") else sid[:8]
        return {"sid": sid, "short": short}

    def _hist_draw_list(self) -> None:
        st = self._hist
        st["del_hits"] = []
        st["fav_hit"] = None
        self._hist_chrome()
        c, w, h = st["canvas"], st["w"], st["h"]
        # ① 置顶：收藏内容（2026-11-06 用户要求）。样式同普通列表行，但右侧
        #    没有时间戳、没有红 ✕ —— 钉在列表顶上，不随会话列表滚动。
        #    2026-11-06 用户要求：和底栏「收藏」一起用黄字。
        fy0, fy1 = 88, 136
        hf = bool(st.get("hover_fav"))
        c.create_polygon(self._rounded_points(28, fy0, w - 30, fy1, 16, 5),
                         fill=(self.H_ROW_HL if hf else self.H_ROW),
                         outline="", smooth=True, tags=("hfav",))
        c.create_text(46, (fy0 + fy1) // 2, text="收藏内容", anchor="w",
                      fill="#e8c34a", font=self.fonts.spec(12, True))
        st["fav_hit"] = (28, fy0, w - 30, fy1)
        y = fy1 + 8
        latest = self._latest_other_session()
        if latest:
            # 「<最新会话短id> 返回最新对话」：一键把主窗切回新对话，不用手打 ID
            label = "返回最新对话"
            f10 = self.fonts.get(10)
            pw = (self.fonts.get(11).measure(label) + 32
                  + f10.measure(latest["short"]) + 10)
            lx0, ly0, lx1, ly1 = 28, y, min(w - 30, 28 + pw), y + 40
            hl = bool(st.get("hover_latest"))
            c.create_polygon(self._rounded_points(lx0, ly0, lx1, ly1, 20, 5),
                             fill=("#17324f" if hl else "#000000"),
                             outline=(BTN_EDGE_ON if hl else BTN_EDGE), smooth=True,
                             tags=("hlatest",))
            tx = lx0 + 16
            cy = (ly0 + ly1) // 2
            c.create_text(tx, cy, text=latest["short"], anchor="w", fill="#8e9db2",
                          font=self.fonts.spec(10))
            tx += f10.measure(latest["short"]) + 10
            c.create_text(tx, cy, text=label, anchor="w", fill="#ffffff",
                          font=self.fonts.spec(11))
            st["latest"] = (lx0, ly0, lx1, ly1)
            st["latest_sid"] = latest["sid"]
            y = ly1 + 8
        else:
            st["latest"] = None
            st["latest_sid"] = ""
        title_y, sub_y, top = y + 14, y + 48, y + 78
        c.create_text(28, title_y, text="选择已有会话记录", anchor="nw",
                      fill=self.H_TEXT, font=self.fonts.spec(12, True))
        # 窄窗（缩放后 360 左右）这句会顶出面板右缘：按可用宽度裁一下
        c.create_text(28, sub_y, anchor="nw", fill=self.H_MUTED, font=self.fonts.spec(9),
                      text=self._fit_text(self.fonts.get(9),
                                          "按关联时间从新到旧 · 点一行只看那个会话",
                                          max(60.0, w - 56)))
        bottom = h - 62
        st["view"] = (top, bottom)
        # 列表底下固定一行：自动清理选项（2026-11-06 用户要求）
        self._hist_draw_cleanup_row()
        row_h, gap = 52, 8
        items = self._history_sessions()
        total = len(items) * (row_h + gap)
        st["total"] = total
        st["max"] = max(0, total - (bottom - top))
        st["scroll"] = max(0, min(st["scroll"], st["max"]))
        if not items:
            c.create_text(w // 2, (top + bottom) // 2, text="还没有其它会话的记录",
                          fill=self.H_MUTED, font=self.fonts.spec(10))
            self._hist_scrollbar()
            return
        y = top - st["scroll"]
        for g in items:
            if y + row_h >= top and y <= bottom:
                # `clip_top` / `clip_bottom`：行是按"和视口相交"判定的，所以首行会
                # 伸到视口上边（滚 30px 就压住「选择已有会话记录」和副标题 —— 用户
                # 2026-11-09 截图报「往下滚动这些选项往上飘」），末行会伸出底边压到
                # 「自动清理超过 N 天」上。两头都按视口裁掉。
                self._hist_draw_row(g, y, row_h, clip_top=top, clip_bottom=bottom)
            y += row_h + gap
        self._hist_scrollbar()

    def _hist_draw_row(self, g, y, row_h, clip_top=None, clip_bottom=None) -> None:
        st = self._hist
        c, w = st["canvas"], st["w"]
        x0, x1 = 28, w - 30
        y0 = y if clip_top is None else max(y, clip_top)
        y1 = y + row_h
        if clip_bottom is not None and y1 > clip_bottom:
            y1 = clip_bottom
        # 只剩几像素的残行不画：半个圆角看着像脏像素，滚动时还会闪
        if y1 - y0 < 10:
            return
        full = (y1 - y0) >= row_h
        # 文字按「这一行的自然位置」排（不跟着裁切上下跳）；被上边裁掉时整行不落字
        cy = (y + y1) // 2
        hl = st.get("hover_sid") == g["sid"]
        c.create_polygon(self._rounded_points(x0, y0, x1, y1, 16 if full else 4, 5),
                         fill=(self.H_ROW_HL if hl else self.H_ROW),
                         outline="", smooth=True, tags=("hrow",))
        # 被裁到很矮的行只留一条色块，硬塞文字更难看 —— 够 30px 才画字
        if y1 - y0 >= 30 and (clip_top is None or cy - 10 >= clip_top):
            meta = f'{g["count"]} 条 · {self._clock(g["lastAt"])}'
            mw = self.fonts.get(9).measure(meta)
            title = str(g.get("title") or g["short"])
            room = max(20.0, (x1 - 44 - mw - 14) - (x0 + 18))
            if room < 90:
                # 窄窗（缩到 360 左右）里时间戳会把标题挤成「his…」：这一行只留条数
                meta = f'{g["count"]} 条'
                mw = self.fonts.get(9).measure(meta)
                room = max(20.0, (x1 - 44 - mw - 14) - (x0 + 18))
            label = self._fit_text(self.fonts.get(12, True), title, room)
            c.create_text(x0 + 18, cy, text=label, anchor="w",
                          fill=self.H_TEXT, font=self.fonts.spec(12, True))
            c.create_text(x1 - 44, cy, text=meta,
                          anchor="e", fill=self.H_MUTED, font=self.fonts.spec(9))
        st["rows"].append(((x0, y0, x1, y1), g))

    # ---- 自动清理（2026-11-06） ----
    #
    # 状态存在 `see-now/cleanup.json`，**不写 see-now.json**：那个文件是插件的
    # 绑定配置，两边都写迟早互相覆盖。删记录前一律先整份备份到 `see-now/trash/`，
    # 误删能捞回来；超过 20 份才清旧的。

    CLEANUP_DEFAULT = 30
    # 天数分档（2026-11-27，`0.1.1-more.41`）：原来只能手改 cleanup.json 的 days，
    # 而 30 天对常用的窗太宽容 —— 一周就攒满几千行。
    # **30 必须留**：不是谁都会高频用窗，不常用的人几周才翻一次，默认值取"谁会被伤害"，
    # 所以默认仍是 30；常用、量大的自己点短档。
    CLEANUP_TIERS = (3, 7, 14, 30)

    def _cleanup_file(self) -> Path:
        return CHAT_FILE.parent / "cleanup.json"

    def _cleanup_cfg(self) -> dict:
        """读配置（2 秒缓存：列表页每次重画都会问一次）。"""
        now = time.time()
        hit = getattr(self, "_cleanup_cache", None)
        if hit and now - hit[1] < 2.0:
            return dict(hit[0])
        cfg = {"enabled": False, "days": self.CLEANUP_DEFAULT}
        try:
            data = json.loads(self._cleanup_file().read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k in ("enabled", "days"):
                    if k in data:
                        cfg[k] = data[k]
        except Exception:
            pass
        try:
            cfg["days"] = max(1, int(cfg.get("days") or self.CLEANUP_DEFAULT))
        except Exception:
            cfg["days"] = self.CLEANUP_DEFAULT
        cfg["enabled"] = bool(cfg.get("enabled"))
        self._cleanup_cache = (dict(cfg), now)
        return cfg

    def _cleanup_save(self, cfg: dict) -> None:
        try:
            p = self._cleanup_file()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, p)
        except Exception as exc:
            print("cleanup save failed:", repr(exc), flush=True)
        self._cleanup_cache = (dict(cfg), time.time())

    def _toggle_cleanup(self) -> None:
        cfg = self._cleanup_cfg()
        cfg["enabled"] = not bool(cfg.get("enabled"))
        self._cleanup_save(cfg)
        try:
            self._hist_redraw()
        except Exception as exc:
            print("cleanup redraw failed:", repr(exc), flush=True)
        if cfg["enabled"]:
            self._run_cleanup(int(cfg.get("days") or self.CLEANUP_DEFAULT))

    def _maybe_cleanup(self) -> None:
        """`_tick` 里每 60 秒问一次；开了就删，没开什么都不做。"""
        now = time.time()
        if now - getattr(self, "_cleanup_at", 0.0) < 60:
            return
        self._cleanup_at = now
        cfg = self._cleanup_cfg()
        if cfg.get("enabled"):
            self._run_cleanup(int(cfg.get("days") or self.CLEANUP_DEFAULT))

    def _cleanup_count(self, days: int) -> int:
        """先数一遍「按这个档会删几条」，**不真删** —— 改短档的确认文案要用它。

        口径和 `_run_cleanup` 逐条一致：只按 `at` 算；坏行、没有 `at` 的行不算
        （它们本来就不会被删，别在确认框里虚报条数）。
        """
        cutoff = int((time.time() - days * 86400) * 1000)
        try:
            lines = CHAT_FILE.read_text(encoding="utf-8").splitlines()
        except Exception:
            return 0
        gone = 0
        for line in lines:
            try:
                e = json.loads(line)
                at = int(e.get("at") or 0)
            except Exception:
                continue
            if at and at < cutoff:
                gone += 1
        return gone

    def _show_cleanup_tiers(self, x_root, y_root) -> None:
        """「超过 N 天」点开的小菜单：3 / 7 / 14 / 30（当前那档标出来）。

        复用 `_menu_popup`（和设置页「一行点开摊几档」同款），不新开交互通道。
        """
        cfg = self._cleanup_cfg()
        cur = max(1, int(cfg.get("days") or self.CLEANUP_DEFAULT))
        items = []
        for d in self.CLEANUP_TIERS:
            items.append((f"{d} 天" + ("（当前）" if d == cur else ""), d))
        self._menu_popup(x_root, y_root, items, self._set_cleanup_days)

    def _set_cleanup_days(self, days: int) -> None:
        """改天数档。**从长改到短、且真会删**时先弹确认（取消 = 原档不动）。

        关着开关时改档不弹：这时一条都不会删，文案里说"会删 N 条"反而吓人。
        """
        try:
            days = int(days)
        except Exception:
            return
        if days not in self.CLEANUP_TIERS:
            return
        cfg = self._cleanup_cfg()
        old = max(1, int(cfg.get("days") or self.CLEANUP_DEFAULT))
        if days == old:
            return
        if days < old and cfg.get("enabled"):
            gone = self._cleanup_count(days)
            if gone > 0:
                self._show_cleanup_confirm(days, old, gone)
                return
        self._apply_cleanup_days(days)

    def _apply_cleanup_days(self, days: int) -> None:
        """真写盘（确认过、或根本删不到东西）。开着就立刻按新档跑一次，不等下一拍。"""
        cfg = self._cleanup_cfg()
        cfg["days"] = int(days)
        self._cleanup_save(cfg)
        try:
            self._hist_redraw()
        except Exception as exc:
            print("cleanup redraw failed:", repr(exc), flush=True)
        if cfg.get("enabled"):
            self._run_cleanup(int(days))

    def _show_cleanup_confirm(self, days: int, old: int, gone: int) -> None:
        """改短档前的确认卡：文案带**实际条数**，取消则原档、开关都不动。

        高度按正文实际折行算（和「删除这组会话」「隐藏气泡」同款）；没有勾选项，
        底栏只留两颗按钮。
        """
        w = 460
        pad = 24
        body = (f"现在会删掉 {days} 天前的 {gone} 条记录。\n"
                f"（从 {old} 天改短到 {days} 天；删前整份备份到 trash/，可从那里找回。）")
        _f10 = self.fonts.get(10)
        body_h = _wrapped_text_height(body, _f10, w - pad * 2) + int(_f10.metrics("linespace"))
        h = max(210, pad + 34 + body_h + 92)
        x, y = place_dialog(self._x, self._y, self._geo.width, self._geo.height,
                           w, h, (self._vx, self._vy, self._vw, self._vh))
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        # 圆角是**抠出来**的（同主窗 / 设置卡）：只画圆角不抠色，压在浅色窗口上四角是黑方块
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except Exception:
            pass
        self._dialogs_topmost(win)
        win.geometry(f"{w}x{h}+{x}+{y}")
        self._cleanup_dlg = win
        c = tk.Canvas(win, bg=KEY, highlightthickness=0, bd=0, width=w, height=h)
        c.pack()
        c.create_polygon(self._rounded_points(0, 0, w, h, 16, 6),
                         fill="#0f1319", outline="#2a3546", smooth=True)
        c.create_text(pad, pad, text=f"自动清理改成 {days} 天？", anchor="nw",
                      fill="#e6eef8", font=self.fonts.spec(14, True))
        c.create_text(pad, pad + 34, anchor="nw", fill="#9fb0c8",
                      font=self.fonts.spec(10), width=w - pad * 2, text=body)
        # 按钮宽度按标签实际量，不写死（2026-12-13 实报：11pt 的「改成 3 天」在 150% 缩放下
        # 量到 94px，比原来固定 88px 的胶囊还宽；「改成 30 天」108px，文字直接压在白描边上）
        bh, by = 32, h - 52
        fbtn = self.fonts.get(11, True)
        gap = 10
        w_no = max(88, fbtn.measure("取消") + 34)
        w_yes = max(88, fbtn.measure(f"改成 {days} 天") + 34)
        no = (w - pad - w_no, by, w - pad, by + bh)
        yes = (no[0] - w_yes - gap, by, no[0] - gap, by + bh)
        for (bx0, b0, bx1, b1), label, tag in (
            ((yes, f"改成 {days} 天", "cyes")),
            ((no, "取消", "cno")),
        ):
            c.create_polygon(self._rounded_points(bx0, b0, bx1, b1, 14, 5),
                             fill=("#17324f" if tag == "cyes" else "#000000"),
                             outline=(BTN_EDGE_ON if tag == "cyes" else BTN_EDGE),
                             smooth=True, tags=(tag,))
            c.create_text((bx0 + bx1) / 2, (b0 + b1) / 2, text=label,
                          anchor="center", fill="#ffffff",
                          font=self.fonts.spec(11, True), tags=(tag,))
        state = {"done": False}

        def close():
            if state["done"]:
                return
            state["done"] = True
            if getattr(self, "_cleanup_dlg", None) is win:
                self._cleanup_dlg = None
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

        def hit(box, e):
            return box[0] <= e.x <= box[2] and box[1] <= e.y <= box[3]

        def click(e):
            if hit(yes, e):
                close()
                self._apply_cleanup_days(days)
            elif hit(no, e):
                close()

        c.bind("<Button-1>", click)
        win.bind("<Escape>", lambda _e: close())
        try:
            win.grab_set()
        except Exception:
            pass
        try:
            win.lift()
            win.focus_force()
        except Exception:
            pass
        # 主窗的 topmost 看门狗每 800ms 顶一次（见 `_keep_on_top`），会把这张卡挤到
        # 主窗下面 —— 和重命名/删除框一样，弹窗存续期间自己每 400ms 顶回来
        # （2026-11-27 真机第一版就是这样：卡确实存在，只是被主窗盖住了）
        self._pin_topmost(win)

    def _run_cleanup(self, days: int) -> None:
        cutoff = int((time.time() - days * 86400) * 1000)
        try:
            lines = CHAT_FILE.read_text(encoding="utf-8").splitlines()
        except Exception:
            return
        keep, gone = [], 0
        for line in lines:
            try:
                e = json.loads(line)
            except Exception:
                keep.append(line)          # 坏行原样保留，不因清理丢数据
                continue
            try:
                at = int(e.get("at") or 0)
            except Exception:
                at = 0
            if at and at < cutoff:
                gone += 1
                continue
            keep.append(line)
        if not gone:
            return
        self._backup_chat("auto")
        self._write_chat_lines(keep)
        self.feed.reload()
        try:
            self._refresh_feed()
            st = self._hist
            if st and st.get("page") == "viewer" and st.get("sid"):
                self._hist_relayout_keep_scroll()
            elif st and st.get("page") == "list":
                self._hist_redraw()
            self._refresh_history_btn()
        except Exception as exc:
            print("cleanup refresh failed:", repr(exc), flush=True)
        print(f"cleanup: removed {gone} entries older than {days}d", flush=True)

    def _backup_chat(self, tag: str = "del") -> None:
        """删任何记录前先整份备份：删错了还能从 trash/ 捞回来。"""
        try:
            folder = CHAT_FILE.parent / "trash"
            folder.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            dst = folder / f"chat-{stamp}-{tag}.jsonl"
            dst.write_bytes(CHAT_FILE.read_bytes())
            olds = sorted(folder.glob("chat-*.jsonl"))
            for old in olds[:-20]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except Exception as exc:
            print("chat backup failed:", repr(exc), flush=True)

    def _write_chat_lines(self, lines: list) -> None:
        tmp = CHAT_FILE.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        os.replace(tmp, CHAT_FILE)

    def _delete_skip(self) -> bool:
        try:
            return bool(json.loads(DELETE_CFG.read_text(encoding="utf-8")).get("skip"))
        except Exception:
            return False

    def _set_delete_skip(self, on: bool) -> None:
        try:
            DELETE_CFG.write_text(json.dumps({"skip": bool(on)}, ensure_ascii=False),
                                  encoding="utf-8")
        except Exception as exc:
            print("delete cfg failed:", repr(exc), flush=True)

    def _ask_delete(self, sid: str) -> None:
        if self._delete_skip():
            self._delete_session(sid)
            return
        self._show_delete_confirm(sid)

    def _show_delete_confirm(self, sid: str) -> None:
        """删除整组会话前的确认弹窗：同「隐藏气泡」那款——实际影响、是/否、免提醒。"""
        n = 0
        try:
            for g in self._history_sessions():
                if str(g.get("sid") or "") == sid:
                    n = int(g.get("count") or 0)
                    break
        except Exception:
            pass
        w = 500
        pad = 24
        body = (f"将删除这组会话在浮窗里的全部 {n} 条记录，"
                "并从回顾列表移除。DSH 会话本身不受影响，"
                "删除前会整份备份到 trash/（可在那里找回）。")
        # **弹窗高度按正文实际折行算**（2026-11-27 实报：写死 250 在 150% 缩放下正文折出
        # 四行，第 4 行正好压在「我已知晓」上，字叠成一坨）
        _f10 = self.fonts.get(10)
        # Tk 的 canvas 折行**优先断在词边界**（拉丁词/路径整段不拆），逐字量会比实际少一行；
        # 所以补一行余量 —— 2026-11-27 实测 body_h=81(3 行) 而 Tk 画了 4 行。
        body_h = _wrapped_text_height(body, _f10, w - pad * 2) + int(_f10.metrics('linespace'))
        h = max(250, pad + 34 + body_h + 112)
        if os.environ.get("DSH_SEE_SET_DEBUG") == "1":
            try:
                _f = self.fonts.get(10)
                print(f"[delete-dlg] body_h={body_h} h={h} ls={_f.metrics('linespace')}"
                      f" measure={_f.measure(body)}", flush=True)
            except Exception:
                pass
        x, y = place_dialog(self._x, self._y, self._geo.width, self._geo.height,
                           w, h, (self._vx, self._vy, self._vw, self._vh))
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        # 圆角是**抠出来**的（同主窗 / 设置卡）：只画圆角不抠色，压在浅色窗口上四角是黑方块
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except Exception:
            pass
        self._dialogs_topmost(win)
        win.geometry(f"{w}x{h}+{x}+{y}")
        self._delete_dlg = win
        c = tk.Canvas(win, bg=KEY, highlightthickness=0, bd=0, width=w, height=h)
        c.pack()
        c.create_polygon(self._rounded_points(0, 0, w, h, 16, 6),
                         fill="#0f1319", outline="#2a3546", smooth=True)
        c.create_text(pad, pad, text="删除这组会话记录？", anchor="nw",
                      fill="#e6eef8", font=self.fonts.spec(14, True))
        c.create_text(pad, pad + 34, anchor="nw", fill="#9fb0c8",
                      font=self.fonts.spec(10), width=w - pad * 2, text=body)
        cb = (pad, h - 96, pad + 16, h - 80)
        c.create_rectangle(*cb, outline="#6b7d95", width=1, fill="#111a24")
        c.create_text(pad + 24, h - 88, text="我已知晓，无需提醒", anchor="w",
                      fill="#9fb0c8", font=self.fonts.spec(10))
        bw, bh, by = 78, 32, h - 56
        no = (w - pad - bw, by, w - pad, by + bh)
        yes = (no[0] - bw - 10, by, no[0] - 10, by + bh)
        for (bx0, b0, bx1, b1), label, tag in (((yes, "是", "dyes")),
                                               ((no, "否", "dno"))):
            c.create_polygon(self._rounded_points(bx0, b0, bx1, b1, 14, 5),
                             fill=("#17324f" if tag == "dyes" else "#000000"),
                             outline=(BTN_EDGE_ON if tag == "dyes" else BTN_EDGE),
                             smooth=True, tags=(tag,))
            c.create_text((bx0 + bx1) / 2, (b0 + b1) / 2, text=label,
                          anchor="center", fill="#ffffff",
                          font=self.fonts.spec(11, True), tags=(tag,))
        state = {"skip": False, "done": False}

        def draw_tick():
            c.delete("dtick")
            if state["skip"]:
                c.create_line(cb[0] + 3, cb[1] + 8, cb[0] + 7, cb[1] + 12,
                              cb[0] + 13, cb[1] + 3, fill="#7fc4ff", width=2,
                              tags=("dtick",))

        def close():
            if state["done"]:
                return
            state["done"] = True
            if getattr(self, "_delete_dlg", None) is win:
                self._delete_dlg = None
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

        def hit(box, e):
            return box[0] <= e.x <= box[2] and box[1] <= e.y <= box[3]

        def click(e):
            if hit((cb[0] - 6, cb[1] - 8, cb[0] + 140, cb[3] + 8), e):
                state["skip"] = not state["skip"]
                draw_tick()
                return
            if hit(yes, e):
                skip = state["skip"]
                close()
                if skip:
                    self._set_delete_skip(True)
                self._delete_session(sid)
            elif hit(no, e):
                close()

        c.bind("<Button-1>", click)
        win.bind("<Escape>", lambda _e: close())
        try:
            win.grab_set()
        except Exception:
            pass
        try:
            win.lift()
            win.focus_force()
        except Exception:
            pass
        self._pin_topmost(win)

    def _show_rename_dialog(self, sid: str) -> None:
        """重命名这组会话的标题：本地立即生效，同时写回 DSH（左侧栏跟着变）。"""
        cur = self._session_titles().get(sid) or ""
        w, h = 500, 250
        x, y = place_dialog(self._x, self._y, self._geo.width, self._geo.height,
                           w, h, (self._vx, self._vy, self._vw, self._vh))
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        # 圆角是**抠出来**的（同主窗 / 设置卡）：只画圆角不抠色，压在浅色窗口上四角是黑方块
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except Exception:
            pass
        self._dialogs_topmost(win)
        win.geometry(f"{w}x{h}+{x}+{y}")
        self._rename_dlg = win
        c = tk.Canvas(win, bg=KEY, highlightthickness=0, bd=0, width=w, height=h)
        c.pack()
        pad = 24
        c.create_polygon(self._rounded_points(0, 0, w, h, 16, 6),
                         fill="#0f1319", outline="#2a3546", smooth=True)
        c.create_text(pad, pad, text="重命名标题", anchor="nw",
                      fill="#e6eef8", font=self.fonts.spec(14, True))
        c.create_text(pad, pad + 34, anchor="nw", fill="#9fb0c8",
                      font=self.fonts.spec(10), width=w - pad * 2,
                      text="会同时改成 DSH 会话标题（左侧栏跟着变）。留空只清掉浮窗里的"
                           "自定义名，DSH 那边不动。")
        ent = tk.Entry(win, font=self.fonts.spec(12), relief="flat", bd=0,
                       bg="#111a24", fg="#e6eef8", insertbackground="#eaf4ff")
        ent.insert(0, cur)
        c.create_window(pad, pad + 104, anchor="nw", window=ent,
                        width=w - pad * 2, height=30)
        bw, bh, by = 78, 32, h - 56
        no = (w - pad - bw, by, w - pad, by + bh)
        yes = (no[0] - bw - 10, by, no[0] - 10, by + bh)
        for (bx0, b0, bx1, b1), label, tag in (((yes, "确定", "ryes")),
                                               ((no, "取消", "rno"))):
            c.create_polygon(self._rounded_points(bx0, b0, bx1, b1, 14, 5),
                             fill=("#17324f" if tag == "ryes" else "#000000"),
                             outline=(BTN_EDGE_ON if tag == "ryes" else BTN_EDGE),
                             smooth=True, tags=(tag,))
            c.create_text((bx0 + bx1) / 2, (b0 + b1) / 2, text=label,
                          anchor="center", fill="#ffffff",
                          font=self.fonts.spec(11, True), tags=(tag,))
        state = {"done": False}

        def close():
            if state["done"]:
                return
            state["done"] = True
            if getattr(self, "_rename_dlg", None) is win:
                self._rename_dlg = None
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

        def commit(_e=None):
            text = ent.get().strip()
            titles = self._local_titles()
            if text:
                titles[sid] = {"title": text[:40], "at": int(time.time() * 1000)}
            else:
                titles.pop(sid, None)
            self._save_titles(titles)
            # 写回 DSH（留空只清浮窗本地名：DSH 没有"删除标题"的接口，硬刷新会把
            # 自动生成的标题再写回来，不如不动）
            if text:
                self._request_title_sync(sid, text[:40])
            close()
            try:
                st = self._hist or {}
                if st.get("page") == "viewer" and st.get("sid"):
                    self._history_show_session(st.get("sid"))
                else:
                    self._hist_redraw()
            except Exception as exc:
                print("rename redraw failed:", repr(exc), flush=True)

        def hit(box, e):
            return box[0] <= e.x <= box[2] and box[1] <= e.y <= box[3]

        def click(e):
            if hit(yes, e):
                commit()
            elif hit(no, e):
                close()

        c.bind("<Button-1>", click)
        ent.bind("<Return>", commit)
        win.bind("<Escape>", lambda _e: close())
        try:
            win.grab_set()
        except Exception:
            pass
        try:
            win.lift()
            win.focus_force()
            ent.focus_force()
            ent.select_range(0, "end")
        except Exception:
            pass
        self._pin_topmost(win)

    def _delete_session(self, sid: str) -> None:
        """删掉一个会话的全部记录（先备份；当前绑定会话不从历史里删）。"""
        if sid and sid == getattr(self, "_bound_full", ""):
            print("delete session: refuse current session", flush=True)
            return
        try:
            lines = CHAT_FILE.read_text(encoding="utf-8").splitlines()
        except Exception as exc:
            print("delete read failed:", repr(exc), flush=True)
            return
        keep, gone = [], 0
        for line in lines:
            try:
                raw = json.loads(line)
            except Exception:
                keep.append(line)          # 坏行原样保留
                continue
            if str(raw.get("sid") or "") == sid:
                gone += 1
                continue
            keep.append(line)
        if not gone:
            print("delete session: nothing matched", flush=True)
            return
        self._backup_chat("del-session")
        self._write_chat_lines(keep)
        try:
            titles = self._local_titles()
            if sid in titles:
                titles.pop(sid, None)
                self._save_titles(titles)
        except Exception:
            pass
        try:
            st = self._hist
            if st and st.get("page") == "viewer" and st.get("sid") == sid:
                self._history_show_list()
            elif st and st.get("page") == "list":
                st["scroll"] = 0
                self._hist_redraw()
            self._refresh_history_btn()
        except Exception as exc:
            print("delete session refresh failed:", repr(exc), flush=True)
        print(f"delete session: removed {gone} entries sid={sid}", flush=True)

    def _hist_draw_cleanup_row(self) -> None:
        """列表底下那一行：「☐ 自动清理超过 N 天的记录」。

        两个可点的区（2026-11-27，`.41`）：
          - 勾选框 + 其余文字 = 开关（老习惯不变；右边的「的记录」也算开关区）；
          - 「超过 N 天」= 点开 3 / 7 / 14 / 30 的档位菜单（`cleanup_days_rect`）。
        点击时**先判天数区**（它是整行里的一小块），否则会先被整行的开关吃掉。
        """
        st = self._hist
        c, h = st["canvas"], st["h"]
        cfg = self._cleanup_cfg()
        days = max(1, int(cfg.get("days") or self.CLEANUP_DEFAULT))
        on = bool(cfg.get("enabled"))
        cy = h - 32
        x0 = 28
        st["cleanup_days_rect"] = None
        try:
            c.create_rectangle(x0, cy - 9, x0 + 18, cy + 9, outline="#5c6b80",
                               fill=("#0a84ff" if on else "#000000"), width=1,
                               tags=("hclean",))
            if on:
                c.create_text(x0 + 9, cy, text="✓", fill="#ffffff",
                              font=self.fonts.spec(10, True), tags=("hclean",))
            f10 = self.fonts.get(10)
            head, tail = "自动清理", "的记录"
            span = f"超过 {days} 天"
            x = x0 + 28
            c.create_text(x, cy, text=head, anchor="w", fill=self.H_MUTED,
                          font=f10, tags=("hclean",))
            x += f10.measure(head)
            # 天数那截给一点颜色 + 下划线：不点开看不出它是菜单
            c.create_text(x, cy, text=span, anchor="w", fill="#7fc4ff",
                          font=f10, tags=("hclean", "hclean_days"))
            wspan = f10.measure(span)
            c.create_line(x, cy + 10, x + wspan, cy + 10, fill="#3a6b93",
                          tags=("hclean", "hclean_days"))
            st["cleanup_days_rect"] = (x - 6, cy - 15, x + wspan + 6, cy + 15)
            x += wspan
            c.create_text(x, cy, text=tail, anchor="w", fill=self.H_MUTED,
                          font=f10, tags=("hclean",))
            tw = f10.measure(head + span + tail)
            st["cleanup_rect"] = (x0 - 6, cy - 15, x0 + 28 + tw + 6, cy + 15)
        except Exception:
            st["cleanup_rect"] = None
            st["cleanup_days_rect"] = None

    def _hist_scrollbar(self) -> None:
        st = self._hist
        c, w, h = st["canvas"], st["w"], st["h"]
        top, bottom = st.get("view") or (88, h - 22)
        st["track"] = None
        st["thumb"] = None
        got = self._sb_paint(c, w - 23, top, bottom, st["total"],
                             max(1, bottom - top), st["scroll"], st["max"], ())
        if not got:
            return
        st["track"], st["thumb"] = got

    # ---- 会话正文：气泡 + 头像 + 图片 ----

    def _hist_draw_runs(self, cx, y, line) -> None:
        """和主窗 `_draw_runs` 同一套 run（粗体/行内代码）画法，只是落在弹窗画布上。"""
        t = self._hist["text"]
        for txt, style in line:
            if not txt:
                continue
            fill = {"b": "#ffffff", "c": "#9fd6ff", "q": "#a9c4e0"}.get(style, "#edf6ff")
            t.draw(cx, y, txt, anchor="nw", fill=fill, size=11,
                   bold=(style == "b"), tags=("hbody",),
                   shadow=False, adapt=False, per_char=False)
            cx += self._run_font(style).measure(txt)

    def _hist_measure(self, entries, source: bool = False):
        """把条目排成气泡：返回 (布局, 总高)。折行/图片尺寸都复用主窗那套缓存。

        2026-11-06（用户要求）：和主窗一样先给摘要（2 行文本 + 1 张图），
        点气泡右下角三角展开整条，展开后标题栏出【收回】。默认不再整段铺开。
        `source=True` 是收藏页：每条气泡下面多一行「来源 <短 id>」。
        """
        st = self._hist
        w = st["w"]
        ls = self.fonts.get(11).metrics("linespace")
        stamp_ls = self.fonts.get(9).metrics("linespace")
        pad = 14
        left, right = 28, w - 28
        max_bubble = (right - left) - 34
        content_max = max_bubble - pad * 2
        expanded = st.get("expanded")
        # 展开态只排这一条（和主窗一致）：时间戳钉得住，其他消息也不会从上面滚过来
        if expanded is not None:
            picked = [e for e in entries
                      if str(e.get("_key") or e.get("at") or "") == str(expanded)][:1]
            if picked:
                entries = picked
        # 展开态多留 10px：给「收回」胶囊的上下留白（2026-11-06 用户要求）
        out, y = [], (10 if expanded is not None else 0)
        for e in entries:
            is_user = str(e.get("role") or "").lower() in ("user", "me", "human")
            stamp = self._clock(e.get("at")) if e.get("at") else ""
            key = str(e.get("_key") or e.get("at") or "")
            is_open = expanded is not None and key == str(expanded)
            raw = []
            for kind, payload in self._parse_blocks(e.get("text") or "",
                                                    quote_blocks=is_user):
                if kind in ("text", "q"):
                    seg = payload.strip("\n")
                    if not seg.strip():
                        continue
                    width = content_max - 10 if kind == "q" else content_max
                    lines, paras = self._seg_lines_meta(seg, width)
                    raw.append((kind, lines, paras))
                else:
                    raw.append(("img", payload, None))

            total_lines = sum(len(pl) for k, pl, _pa in raw if k in ("text", "q"))
            total_imgs = sum(1 for k, _pl, _pa in raw if k == "img")
            more = False
            if not is_open:
                cut = []
                text_left, img_left = 2, 1
                for kind, payload, paras in raw:
                    if kind in ("text", "q") and text_left > 0:
                        # 空行不占那两行的名额（主窗同款：不然摘要只剩一行字）
                        picked = [(ln, paras[i] if i < len(paras) else i)
                                  for i, ln in enumerate(payload) if ln][:text_left]
                        if picked:
                            cut.append((kind, [ln for ln, _p in picked],
                                        [p for _ln, p in picked]))
                            text_left -= len(picked)
                    elif kind == "img" and img_left > 0:
                        cut.append(("img", payload, None))
                        img_left -= 1
                kept_lines = sum(len(pl) for k, pl, _pa in cut if k in ("text", "q"))
                kept_imgs = sum(1 for k, _pl, _pa in cut if k == "img")
                more = kept_lines < total_lines or kept_imgs < total_imgs
                if more:
                    # 截断了就补省略号：以前直接砍断，正文停在半句上
                    for i in range(len(cut) - 1, -1, -1):
                        if cut[i][0] not in ("text", "q") or not cut[i][1]:
                            continue
                        lines_cut = list(cut[i][1])
                        last_cut = list(lines_cut[-1]) + [("…", "n")]
                        while len(last_cut) > 1 and self._runs_width(last_cut) > content_max:
                            txt, sty = last_cut[-2]
                            if len(txt) > 1:
                                last_cut[-2] = (txt[:-1], sty)
                            else:
                                del last_cut[-2]
                        lines_cut[-1] = last_cut
                        cut[i] = (cut[i][0], lines_cut, cut[i][2])
                        break
                raw = cut

            segs = []
            for kind, payload, paras in raw:
                if kind in ("text", "q"):
                    segs.append({"kind": kind, "lines": payload,
                                 "paras": paras or [],
                                 "h": len(payload) * ls})
                else:
                    src = str(payload)
                    size = None
                    if src.startswith(("http://", "https://")):
                        # 网络图先触发下载；下好之前量不到尺寸，先占一行，
                        # 下载完 `_apply_pending_images` 会重新量（否则气泡按占位高，
                        # 图却按真实大小画出来 → 图直接溢出气泡，2026-11-06 实报）
                        got = self._img_state(src, content_max, 210)
                        if got and got[1] is not None:
                            size = (got[1].width(), got[1].height())
                    else:
                        size = self._img_probe(src, content_max, 210)
                    if size:
                        segs.append({"kind": "img", "src": payload, "w": size[0],
                                     "h": size[1] + 10, "max_w": content_max,
                                     "max_h": 210})
                    else:
                        segs.append({"kind": "img", "src": payload, "w": 0,
                                     "h": ls + 6, "max_w": content_max, "max_h": 210})
            # 展示文本（文字选择/复制用）；`text` 仍保留原始消息给「复制全文」
            sel_text = self._segs_text_index(segs)
            body = max(ls + 16, sum(s["h"] for s in segs) + 16)
            if more:
                body += 26          # 给右下角展开三角留高度
            src_short = ""
            if source:
                # 收藏页：气泡下面那行「来源 <短 id>」（2026-11-06 用户要求）
                sid_full = str(e.get("sid") or "")
                src_short = (sid_full[len("session-"):][:8] if sid_full.startswith("session-")
                             else (sid_full[:8] or "未归属"))
            inner = max([0] + [self._runs_width(ln) for s in segs
                               if s["kind"] in ("text", "q")
                               for ln in s["lines"]]
                        + [s["w"] for s in segs if s["kind"] == "img"])
            bw = min(max_bubble, max(140, inner + pad * 2))
            if is_user:
                bx1 = right - 34
                bx0 = bx1 - bw
                stamp_x, stamp_a = bx1, "ne"
            else:
                bx0 = left + 34
                bx1 = bx0 + bw
                stamp_x, stamp_a = bx0, "nw"
            # 展开态的时间戳行多留 8px，给「收回」胶囊（主窗同款，2026-11-06）
            stamp_h = (stamp_ls + 8 if is_open else stamp_ls) if stamp else 0
            out.append({"is_user": is_user, "stamp": stamp, "stamp_h": stamp_h,
                        "stamp_x": stamp_x, "stamp_a": stamp_a,
                        "segs": segs, "body": body, "bx0": bx0, "bx1": bx1,
                        "pad": pad, "r": min(18, max(12, body // 3)),
                        "key": key, "more": more, "is_open": is_open,
                        "text": str(e.get("text") or ""), "sel_text": sel_text,
                        "sid": str(e.get("sid") or ""),
                        "at": e.get("at"), "src": src_short,
                        "list_y": y, "h": stamp_h + body + (30 if source else 10)})
            y += stamp_h + body + (30 if source else 10)
        # ① 回顾窗同样在最新气泡下面挂一行状态（用户 2026-11-06 要求：主窗 + 回顾窗）
        if st.get("expanded") is None and out:
            status = self._status_info(str(st.get("sid") or ""))
            if status:
                y += 10
                out.append({"kind": "status", "text": status["text"],
                            "tone": status["tone"], "list_y": y, "h": 28})
                y += 28
        return out, y

    def _hist_paint(self, layout) -> None:
        st = self._hist
        c = st["canvas"]
        top, bottom = st["view"]
        scroll = st["scroll"]
        c.delete("hbody")
        st["text"].reset()
        # 文字选择的几何：这一帧画出来的行（主窗同款，2026-11-10 按用户要求铺到回顾/收藏）
        st["sel_lines"] = []
        selmap = self._sel_ranges_for(layout, st.get("sel_anchor"), st.get("sel_focus"),
                                      "sel_text")
        ls = self.fonts.get(11).metrics("linespace")
        st["img_hits"] = []
        st["bubble_hits"] = []
        st["del_hits"] = []
        st["expand_hits"] = []
        st["chip"] = None
        for e in layout:
            if e.get("kind") == "status":
                sy = top + e["list_y"] - scroll
                if sy >= top and sy + e["h"] <= bottom:
                    self._paint_status(c, st["text"], st["w"] // 2,
                                       sy + e["h"] / 2, e, ("hbody",))
                continue
            is_open = bool(e.get("is_open"))
            # 展开态（2026-11-06 用户要求 ⑥）：时间戳 / 收回钉在视口顶，内容从它下面滚
            y = (top + e["list_y"]) if is_open else (top + e["list_y"] - scroll)
            over = max(0.0, scroll - e["list_y"]) if is_open else 0.0
            clip_top = (top + e["list_y"] + e["stamp_h"]) if is_open else top
            if not is_open and (y + e["h"] <= top or y >= bottom):
                continue
            if e["stamp"] and y >= top and y + e["stamp_h"] <= bottom:
                ax = (e["bx1"] + 6) if e["is_user"] else (e["bx0"] - 34)
                img = self._avatar_user_img if e["is_user"] else self._avatar_img
                if img is not None and y - 4 >= top:
                    try:
                        c.create_image(ax, y - 4, anchor="nw", image=img, tags=("hbody",))
                    except Exception:
                        pass
                st["text"].draw(e["stamp_x"], y, e["stamp"], anchor=e["stamp_a"],
                                fill="#a8b7c9", size=9, tags=("hbody",),
                                shadow=False, adapt=False, per_char=False)
            # 「收回」：画在当前已展开这条的时间戳右边（2026-11-06 用户要求 ⑤，回顾同理）
            if e.get("is_open"):
                sw = self.fonts.get(9).measure(e["stamp"] or "")
                if e["stamp_a"] == "nw":
                    cx0 = e["stamp_x"] + sw + 8
                else:
                    cx0 = 28.0      # 自己发的那侧同理：贴右缘放不下，放行首
                cy2 = y + max(8.0, (e["stamp_h"] - 8) / 2)
                cy0, cx1, cy1 = cy2 - 13, cx0 + 52, cy2 + 13
                if cy0 >= top and cy1 <= bottom:
                    try:
                        c.create_polygon(self._rounded_points(cx0, cy0, cx1, cy1, 12, 4),
                                         fill="#000000", outline=BTN_EDGE, smooth=True,
                                         tags=("hbody", "hchip2"))
                        c.create_text((cx0 + cx1) / 2, cy2, text="收回", anchor="center",
                                      fill="#ffffff", font=self.fonts.spec(10),
                                      tags=("hbody", "hchip2"))
                        st["chip"] = (cx0, cy0, cx1, cy1)
                    except Exception:
                        pass
            by0 = (top + e["list_y"] + e["stamp_h"] - over) if is_open else (y + e["stamp_h"])
            by1 = by0 + e["body"]
            p0, p1 = max(by0, clip_top), min(by1, bottom)
            if p1 > p0 and e["bx1"] > e["bx0"]:
                st["bubble_hits"].append(((e["bx0"], p0, e["bx1"], p1), e))
            if p1 - p0 >= 8:
                r = min(e["r"], (p1 - p0) // 2)
                c.create_polygon(
                    self._rounded_points(e["bx0"], p0, e["bx1"], p1, r, 14),
                    fill=("#63463a" if e["is_user"] else "#1a2e54"),
                    smooth=True, tags=("hbody",))
            sy = by0 + 8
            for seg in e["segs"]:
                if seg["kind"] in ("text", "q"):
                    is_quote = seg["kind"] == "q"
                    xq = e["bx0"] + e["pad"] + (10 if is_quote else 0)
                    base = seg.get("base", 0)
                    offs = seg.get("offs") or []
                    if is_quote:
                        y0q = max(sy, clip_top)
                        y1q = min(sy + len(seg["lines"]) * ls, bottom)
                        if y1q - y0q >= 4:
                            try:
                                c.create_rectangle(e["bx0"] + e["pad"] + 2, y0q + 2,
                                                   e["bx0"] + e["pad"] + 4, y1q - 2,
                                                   fill="#7fb8ff", outline="",
                                                   tags=("hbody",))
                            except Exception:
                                pass
                    for li, line in enumerate(seg["lines"]):
                        ly = sy
                        sy += ls
                        if ly < clip_top or ly + 20 > bottom:
                            continue
                        off = base + (offs[li] if li < len(offs) else 0)
                        self._paint_sel_line(xq, ly, ls, line, off,
                                             selmap.get(e["key"]),
                                             canvas=c, tag="hbody")
                        self._hist_draw_runs(xq, ly,
                                             [(t, "q") for t, _s in line] if is_quote else line)
                        st["sel_lines"].append({
                            "key": e["key"], "off": off,
                            "text": "".join(t for t, _s in line),
                            "runs": line, "x": xq, "top": ly, "h": ls,
                            "w": self._runs_width(line)})
                else:
                    iy = sy
                    sy += seg["h"]
                    if iy >= bottom or iy + seg["h"] < top:
                        continue
                    got = self._img_state(seg["src"], seg["max_w"], seg["max_h"])
                    if not got or got[1] is None:
                        # 占位**必须**带 hbody tag：不带的话 `delete("hbody")` 删不掉，
                        # 每滚一次留一行，最后满屏都是 [图片]（2026-11-06 用户截图实报）。
                        c.create_text(e["bx0"] + e["pad"], iy, text="[图片]",
                                      anchor="nw", fill="#8e9db2",
                                      font=self.fonts.spec(11), tags=("hbody",))
                        continue
                    pil, photo = got
                    if TRACE:
                        print(f"[hist] img iy={iy:.0f} segh={seg['h']:.0f} "
                              f"photo={photo.width()}x{photo.height()} "
                              f"by1={by1:.0f} bottom={bottom} scroll={scroll}", flush=True)
                    # 兜底：量的时候图还没下好、占位只有一行高，这时哪怕图已经到了
                    # 也不能按原尺寸画（会顶出气泡）；先留着占位，等重新量过再画。
                    if photo is not None and photo.height() > max(1, seg["h"] - 10) + 2:
                        if TRACE:
                            print("[hist] img height mismatch -> placeholder", flush=True)
                        c.create_text(e["bx0"] + e["pad"], iy, text="[图片]",
                                      anchor="nw", fill="#8e9db2",
                                      font=self.fonts.spec(11), tags=("hbody",))
                        continue
                    crop_top = max(0, clip_top - iy)
                    crop_bot = max(0, (iy + seg["h"] - 10) - min(bottom, by1))
                    if crop_top or crop_bot:
                        photo = self._crop_photo(seg["src"], pil, crop_top, crop_bot)
                        if photo is None:
                            continue
                    ix = e["bx0"] + max(0, (e["bx1"] - e["bx0"] - seg["w"]) // 2)
                    try:
                        c.create_image(ix, iy + crop_top, anchor="nw", image=photo,
                                       tags=("hbody",))
                        # 点击放大：和主窗同一套 rect → src
                        st["img_hits"].append(
                            ((ix, iy + crop_top, ix + photo.width(),
                              iy + crop_top + photo.height()),
                             str(seg.get("src") or "")))
                    except Exception:
                        pass
            # 收藏页：气泡下面一行「来源 <短 id>」（2026-11-06 用户要求）
            if e.get("src"):
                ly = p1 + 3
                if ly + 12 <= bottom:
                    try:
                        st["text"].draw(e["bx0"] + 2, ly, "来源 " + e["src"],
                                        anchor="nw", fill="#7f8b9c", size=9,
                                        tags=("hbody",), shadow=False, adapt=False,
                                        per_char=False)
                    except Exception:
                        pass
            # 展开三角：气泡右下角（和主窗标题栏同款），整块在视口内才画
            if e.get("more") and not e.get("is_open"):
                tri_cx = e["bx1"] - 24
                tri_cy = by1 - 17
                if tri_cy - 6 >= top and tri_cy + 7 <= bottom:
                    try:
                        c.create_polygon(tri_cx - 8, tri_cy - 6, tri_cx + 8, tri_cy - 6,
                                         tri_cx, tri_cy + 7,
                                         fill="#8a97ab", outline="",
                                         tags=("hbody", "hexpand"))
                        st["expand_hits"].append(
                            ((tri_cx - 16, tri_cy - 14, tri_cx + 16, tri_cy + 14),
                             e["key"]))
                    except Exception:
                        pass
        self._hist_scrollbar()

    def _history_show_list(self) -> None:
        self._history_window()
        self._hist_clear()
        st = self._hist
        st["page"] = "list"
        st["sid"] = None
        st["scroll"] = 0
        st["expanded"] = None       # 回列表就收起展开态
        self._hist["win"].title("回顾")
        self._hist_draw_list()
        st["win"].deiconify()
        st["win"].lift()

    def _history_show_session(self, sid: str) -> None:
        self._history_window()
        prev = (self._hist or {}).get("sid")
        # 同一页重新排（图片下载完 / 拖边松手）时把选区带过去：偏移是按文本算的，
        # 重排不改变它。换会话才丢。
        keep_sel = None
        if prev == sid and sid:
            st0 = self._hist
            keep_sel = (st0.get("sel_anchor"), st0.get("sel_focus"))
        self._hist_clear()
        st = self._hist
        if prev != sid:
            st["expanded"] = None       # 换会话不继承展开态
        st["page"] = "viewer"
        st["sid"] = sid
        st["scroll"] = 0
        short = ("未归属" if not sid else
                 (sid[len("session-"):][:8] if sid.startswith("session-") else sid[:8]))
        title = self._session_titles().get(sid) or ""
        self._hist["win"].title(f"回顾 · {title or short}")
        self._hist_chrome(short, title)
        c, w, h = st["canvas"], st["w"], st["h"]
        c.create_polygon(self._rounded_points(28, 90, 118, 124, 14, 5),
                         fill="#000000", outline=BTN_EDGE, smooth=True, tags=("hback",))
        c.create_text(73, 107, text="← 返回", anchor="center", fill="#ffffff",
                      font=self.fonts.spec(10), tags=("hback",))
        st["back"] = (28, 90, 118, 124)
        entries = self._history_entries(sid)
        c.create_text(w - 28, 107, text=f"{len(entries)} 条", anchor="e",
                      fill=self.H_MUTED, font=self.fonts.spec(9))
        top, bottom = 134, h - 22
        st["view"] = (top, bottom)
        layout, total = self._hist_measure(entries)
        st["layout"] = layout
        st["total"] = total
        st["max"] = max(0, total - (bottom - top))
        st["scroll"] = st["max"]          # 打开就停在最新一条
        if keep_sel and keep_sel[0] and keep_sel[1]:
            st["sel_anchor"], st["sel_focus"] = keep_sel
        self._hist_paint(layout)
        st["win"].deiconify()
        st["win"].lift()

    def _fav_entries_view(self) -> list:
        """收藏页要排的条目：按**消息本身的时间**排（2026-11-06 用户改口径：
        收藏行为发生的时间会让回顾变乱），「最新在上 / 最早在上」也是指消息时间。"""
        items = list(self._fav_list())
        newest = (self._hist or {}).get("fav_order", "new") != "old"
        items.sort(key=lambda e: (int(e.get("at") or 0), int(e.get("fav_at") or 0)),
                   reverse=newest)
        out = []
        for e in items:
            key = str(e.get("key") or "")
            out.append({"key": key, "_key": key,
                        "sid": str(e.get("sid") or ""),
                        "at": e.get("at"),
                        "role": str(e.get("role") or "assistant"),
                        "text": str(e.get("text") or "")})
        return out

    def _history_show_favorites(self) -> None:
        """收藏页：跨会话、按收藏时间排，每条气泡下面带来源短 id（2026-11-06 用户要求）。"""
        self._history_window()
        prev = (self._hist or {}).get("page")
        keep_sel = None
        if prev == "fav":
            st0 = self._hist
            keep_sel = (st0.get("sel_anchor"), st0.get("sel_focus"))
        self._hist_clear()
        st = self._hist
        if prev != "fav":
            st["expanded"] = None       # 从别的页切进来不继承展开态
        st["page"] = "fav"
        st["sid"] = None
        st["scroll"] = 0
        self._hist["win"].title("回顾 · 收藏")
        self._hist_chrome("")           # 标题栏没有单个会话 id
        c, w, h = st["canvas"], st["w"], st["h"]
        c.create_polygon(self._rounded_points(28, 90, 118, 124, 14, 5),
                         fill="#000000", outline=BTN_EDGE, smooth=True, tags=("hback",))
        c.create_text(73, 107, text="← 返回", anchor="center", fill="#ffffff",
                      font=self.fonts.spec(10), tags=("hback",))
        st["back"] = (28, 90, 118, 124)
        entries = self._fav_entries_view()
        c.create_text(128, 107, text=f"{len(entries)} 条", anchor="w",
                      fill=self.H_MUTED, font=self.fonts.spec(9))
        # 排序切换：默认最新收藏在上，点一下翻成最早在上（2026-11-06 用户要求）
        label = "最新在上" if st.get("fav_order", "new") != "old" else "最早在上"
        bw = self.fonts.get(10).measure(label) + 44
        bx1 = w - 28
        bx0 = bx1 - bw
        c.create_polygon(self._rounded_points(bx0, 90, bx1, 124, 14, 5),
                         fill="#000000", outline=BTN_EDGE, smooth=True, tags=("hsort",))
        c.create_text((bx0 + bx1) / 2, 107, text=label, anchor="center",
                      fill="#ffffff", font=self.fonts.spec(10), tags=("hsort",))
        st["sort"] = (bx0, 90, bx1, 124)
        top, bottom = 134, h - 22
        st["view"] = (top, bottom)
        layout, total = self._hist_measure(entries, source=True)
        st["layout"] = layout
        st["total"] = total
        st["max"] = max(0, total - (bottom - top))
        st["scroll"] = 0
        if not entries:
            c.create_text(w // 2, (top + bottom) // 2, text="还没有收藏",
                          fill=self.H_MUTED, font=self.fonts.spec(10))
        if keep_sel and keep_sel[0] and keep_sel[1]:
            st["sel_anchor"], st["sel_focus"] = keep_sel
        self._hist_paint(layout)
        st["win"].deiconify()
        st["win"].lift()

    def _fav_toggle_order(self) -> None:
        st = self._hist
        if not st:
            return
        st["fav_order"] = "old" if st.get("fav_order", "new") != "old" else "new"
        self._history_show_favorites()

    # ---- 交互：点击 / 滚轮 / 拖动 ----

    def _hist_hit_row(self, x, y):
        for rect, g in self._hist.get("rows") or []:
            if rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]:
                return g
        return None

    def _hist_hover(self, e) -> None:
        st = self._hist
        if not st:
            return
        # 拖边角时光标跟着边角换形状。无边框 Tk 窗的 `<Motion>` 不一定派发（按下才准），
        # 所以 `_hist_press` 里也会设一次 —— 这里成了就是免费的预览。
        if not st.get("resize"):
            try:
                mode = self._hist_edge_at(e.x, e.y)
                # 悬停在画得出的文字行上换 I 型光标（2026-11-10，主窗同款）
                if (not mode and st.get("page") in ("viewer", "fav")
                        and self._hist_sel_line_at(e.x, e.y) is not None):
                    st["canvas"].config(cursor="xterm")
                else:
                    st["canvas"].config(cursor=self._cursor_for(mode))
            except Exception:
                pass
        if st["page"] != "list":
            return
        r = st.get("latest")
        over_latest = bool(r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3])
        fr = st.get("fav_hit")
        over_fav = bool(fr and fr[0] <= e.x <= fr[2] and fr[1] <= e.y <= fr[3])
        hit = None if (over_latest or over_fav) else self._hist_hit_row(e.x, e.y)
        sid = hit["sid"] if hit else None
        if (over_latest != st.get("hover_latest")
                or over_fav != st.get("hover_fav")
                or sid != st.get("hover_sid")):
            st["hover_latest"] = over_latest
            st["hover_fav"] = over_fav
            st["hover_sid"] = sid
            self._hist_redraw()

    def _hist_menu_open(self, e) -> None:
        """回顾窗右键：列表行出「查看/重命名标题/删除」，正文页图片/气泡走各自菜单。

        2026-11-06 用户要求：列表行原来的红色 ✕ 去掉，全部收进这个右键菜单。
        """
        st = getattr(self, "_hist", None)
        if not st or st.get("page") not in ("viewer", "fav", "list"):
            return
        if st.get("page") == "list":
            g = self._hist_hit_row(e.x, e.y)
            if g:
                self._show_row_menu(e.x_root, e.y_root, g)
            return
        for rect, src in st.get("img_hits") or []:
            if src and rect[0] <= e.x <= rect[2] and rect[1] <= e.y <= rect[3]:
                self._show_img_menu(e.x_root, e.y_root, src)
                return
        for rect, ent in st.get("bubble_hits") or []:
            if rect[0] <= e.x <= rect[2] and rect[1] <= e.y <= rect[3]:
                self._bubble_menu(e.x_root, e.y_root, ent,
                                  in_fav=(st.get("page") == "fav"),
                                  sel_text=self._hist_sel_text(),
                                  on_copy_sel=self._hist_copy_selection,
                                  allow_quote=True,
                                  from_review=True)
                return

    def _show_row_menu(self, x_root, y_root, g) -> None:
        """回顾列表一行的右键菜单：查看 / 重命名标题 / 删除（删除项红字）。"""
        sid = str(g.get("sid") or "")
        items = [("查看", "view")]
        if sid:
            items.append(("重命名标题", "rename"))
        items.append(("删除", "del", "#e05a5a"))

        def pick(action):
            if action == "view":
                self._history_show_session(sid)
            elif action == "rename":
                self._show_rename_dialog(sid)
            elif action == "del":
                self._ask_delete(sid)

        self._menu_popup(x_root, y_root, items, pick)

    def _hist_press(self, e) -> None:
        st = self._hist
        if not st:
            return
        # 右上角 ✕
        r = st.get("close")
        if r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
            self._close_history()
            return
        # 标题栏【收回】：展开某条之后才有（2026-11-06）
        r = st.get("chip")
        if r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
            self._hist_toggle_expand(st.get("expanded"))
            return
        if st["page"] in ("viewer", "fav"):
            r = st.get("back")
            if r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
                self._history_show_list()
                return
            if st["page"] == "fav":
                r = st.get("sort")
                if r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
                    self._fav_toggle_order()
                    return
            # 气泡右下角三角：展开/收回这一条
            for rect, key in st.get("expand_hits") or []:
                if rect[0] <= e.x <= rect[2] and rect[1] <= e.y <= rect[3]:
                    self._hist_toggle_expand(key)
                    return
            # 图片点击放大（原尺寸）
            for rect, src in st.get("img_hits") or []:
                if src and rect[0] <= e.x <= rect[2] and rect[1] <= e.y <= rect[3]:
                    self._open_image(src)
                    return
            # 气泡文字：文字行上按下 = 拖选（Shift+点扩选）；按在别处清掉旧选区
            if self._hist_sel_begin(e.x, e.y, extend=bool(e.state & 0x1)):
                return
            self._hist_clear_sel()
        # 滚动条：按在滑块上拖，按在轨道上跳
        tr, th = st.get("track"), st.get("thumb")
        if tr and th and tr[0] - 4 <= e.x <= tr[2] + 4:
            top, bottom = st["view"]
            th_h = th[3] - th[1]
            span = (bottom - top) - th_h
            if th[1] <= e.y <= th[3]:
                st["sb_drag"] = e.y - th[1]
            else:
                st["sb_drag"] = th_h // 2
                self._hist_scroll_to(e.y - th_h // 2)
            return
        # 拖边角改窗口大小（2026-11-09 用户要求）。放在滚动条/列表行之后：
        # 那条判定带会被它先吃掉，右侧滚动条就点不动了。
        mode = self._hist_edge_at(e.x, e.y)
        if mode:
            self._sync_screens()          # 拖动前重读虚拟桌面（多显示器/改分辨率）
            st["resize"] = (mode, e.x_root, e.y_root,
                            st["win"].winfo_x(), st["win"].winfo_y(),
                            st["w"], st["h"])
            st["resize_target"] = None
            st["resize_at"] = 0.0
            st["drag"] = None
            st["sb_drag"] = None
            try:
                st["canvas"].config(cursor=self._cursor_for(mode))
            except Exception:
                pass
            return
        # 列表行 / 「返回最新对话」/ 底部自动清理
        if st["page"] == "list":
            # **天数那一小块先判**（`.41`）：它落在整行开关区里面，反过来判就永远开不了菜单
            r = st.get("cleanup_days_rect")
            if r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
                self._show_cleanup_tiers(e.x_root, e.y_root)
                return
            r = st.get("cleanup_rect")
            if r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
                self._toggle_cleanup()
                return
            r = st.get("fav_hit")
            if r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
                self._history_show_favorites()
                return
            r = st.get("latest")
            if r and r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
                self._back_to_latest()
                return
            g = self._hist_hit_row(e.x, e.y)
            if g:
                self._history_show_session(g["sid"])
                return
        # 标题栏拖动
        if e.y < 76:
            st["drag"] = (e.x_root - st["win"].winfo_x(),
                          e.y_root - st["win"].winfo_y())
            return

    def _hist_motion(self, e) -> None:
        st = self._hist
        if not st:
            return
        if st.get("sel_drag"):
            # 回顾/收藏页选字：扩选 + 到视口边缘自己滚（和主窗同一条路）
            self._hist_sel_extend(e.x, e.y)
            if self._hist_sel_autoscroll(e.y):
                vt, vb = st["view"]
                self._hist_sel_extend(e.x, max(vt, min(vb - 1, e.y)))
                try:
                    st["win"].after(45, self._hist_sel_edge_tick)
                except Exception:
                    pass
            return
        if st.get("resize"):
            mode, sx, sy, x0, y0, w0, h0 = st["resize"]
            dx, dy = e.x_root - sx, e.y_root - sy
            # 缩放边界 = 虚拟桌面（第二块屏在主屏左边时坐标本来是负的）
            vx, vy, vw, vh = self._vx, self._vy, self._vw, self._vh
            nw, nh, nx, ny = w0, h0, x0, y0
            if "e" in mode:
                nw = max(self.HIST_MIN_W,
                         min(max(self.HIST_MIN_W, vx + vw - x0), w0 + dx))
            if "w" in mode:
                nw = max(self.HIST_MIN_W,
                         min(max(self.HIST_MIN_W, x0 + w0 - vx), w0 - dx))
                nx = x0 + w0 - nw
            if "s" in mode:
                nh = max(self.HIST_MIN_H,
                         min(max(self.HIST_MIN_H, vy + vh - y0), h0 + dy))
            if "n" in mode:
                nh = max(self.HIST_MIN_H,
                         min(max(self.HIST_MIN_H, y0 + h0 - vy), h0 - dy))
                ny = y0 + h0 - nh
            nx = max(vx, min(nx, max(vx, vx + vw - nw)))
            ny = max(vy, min(ny, max(vy, vy + vh - nh)))
            # 合并尺寸变更：鼠标事件 ~100Hz，而改一次尺寸 + 重画底板本身要几毫秒。
            # 每次都发 `geometry` 只会让队列越堆越长（主窗那边 2026-11-05 真踩过），
            # 这里 50ms 合并一次，永远应用最新目标，松手补最后一帧。
            st["resize_target"] = (nw, nh, nx, ny)
            now = time.time()
            if now - st.get("resize_at", 0.0) >= 0.05:
                st["resize_at"] = now
                self._hist_apply_size(nw, nh, nx, ny)
            return
        if st.get("drag"):
            dx, dy = st["drag"]
            st["win"].geometry(f"+{e.x_root - dx}+{e.y_root - dy}")
            return
        if st.get("sb_drag") is not None and st.get("thumb"):
            self._hist_scroll_to(e.y - st["sb_drag"])

    def _hist_release(self, _e=None) -> None:
        st = self._hist
        if not st:
            return
        if st.get("sel_drag"):
            self._hist_sel_finish()
            return
        st["drag"] = None
        st["sb_drag"] = None
        if st.get("resize"):
            st["resize"] = None
            try:
                st["canvas"].config(cursor="")
            except Exception:
                pass
            self._hist_finish_resize()

    def _hist_scroll_to(self, thumb_y: float) -> None:
        st = self._hist
        tr, th = st.get("track"), st.get("thumb")
        if not tr or not th:
            return
        top, bottom = st["view"]
        th_h = th[3] - th[1]
        span = (bottom - top) - th_h
        if span <= 0:
            return
        ratio = max(0.0, min(1.0, (thumb_y - top) / span))
        st["scroll"] = int(ratio * st["max"])
        self._hist_redraw()

    def _hist_wheel(self, e) -> None:
        """滚轮：按 `e.delta` 的**大小**走，不是只看方向（2026-11-27 改）。

        以前一格固定 70px、只看符号 —— 精密触控板一次只发 15/30 这种小 delta，也被当成
        一整格，滚起来要么冲过头、要么一顿一顿。现在按 120 = 一格换算成浮点，余量积在
        `wheel_acc` 里，攒够 1px 再走；普通滚轮（±120 的整数倍）行为和以前一样。
        """
        st = self._hist
        if not st or st["max"] <= 0:
            return
        # 换算和余量在 `window_math.wheel_scroll`（纯算术，不开窗也能验）。余量在
        # 「没走满一格」时也已经变了，所以要**先写回**再判 stepped；撞到头时函数
        # 已经把余量清零（否则往回滚要先把「撞墙」那几格空走完才动）。
        st["scroll"], st["wheel_acc"], stepped = wheel_scroll(
            e.delta, st.get("wheel_acc"), st["scroll"], st["max"])
        if not stepped:
            return
        # 快速滚动时 Windows 一帧能塞好几个事件：合并成一次重画（12ms 内只画最后一格），
        # 免得重画排队、越滚越落后。偏移已经逐个累加，画面停在最终位置。
        if st.get("wheel_pending"):
            return
        st["wheel_pending"] = True

        def flush() -> None:
            cur = self._hist
            if not cur:
                return
            cur["wheel_pending"] = False
            self._hist_redraw()

        try:
            st["canvas"].after(12, flush)
        except Exception:
            st["wheel_pending"] = False
            self._hist_redraw()

    @staticmethod
    def _clock(ms) -> str:
        try:
            return time.strftime("%m-%d %H:%M", time.localtime(float(ms) / 1000.0))
        except (TypeError, ValueError, OSError):
            return ""

    def _hist_relayout_keep_scroll(self) -> None:
        """图片下载完之后重排回顾正文；保持"离底部多远"不变（否则会跳回顶部/底部）。"""
        st = self._hist
        if not st or st.get("page") not in ("viewer", "fav"):
            return
        if st.get("resize"):
            # 拖边角期间不改布局；松手时 `_hist_finish_resize()` 会整体重排一次
            return
        from_bottom = max(0, (st.get("max") or 0) - (st.get("scroll") or 0))
        if st.get("page") == "fav":
            self._history_show_favorites()
        else:
            self._history_show_session(st.get("sid") or "")
        st = self._hist
        if st:
            st["scroll"] = max(0, (st.get("max") or 0) - from_bottom)
            self._hist_paint(st.get("layout") or [])

    def _hist_toggle_expand(self, key) -> None:
        """展开/收回一条回顾消息（2026-11-06 用户要求）。

        「收回」画在那条的时间戳右边（见 `_hist_paint`），所以**展开时要把这条
        滚到视口顶**，否则它撑高之后时间戳整行已经在视口上方，收回按钮就看不见了。
        收回时保持离底部距离，不跳回顶部。
        """
        st = self._hist
        if not st or st.get("page") not in ("viewer", "fav"):
            return
        # 展开/收回会换一套展示文本（整条 vs 两行摘要），旧偏移不再对应同一段字
        self._hist_clear_sel()
        opening = str(st.get("expanded") or "") != str(key)
        if key is None or not opening:
            st["expanded"] = None
            self._hist_relayout_keep_scroll()
            return
        st["expanded"] = str(key)
        self._hist_relayout_keep_scroll()
        st = self._hist
        if st:
            # 展开后从这条的顶部看起（时间戳已钉住，内容从下面滚）
            st["scroll"] = 0
            self._hist_paint(st.get("layout") or [])

    # ---- 回顾/收藏页的文字选择（2026-11-10；主窗同款，按用户要求铺到回顾与收藏） ----

    def _hist_sel_line_at(self, x, y):
        st = self._hist
        if not st or st.get("page") not in ("viewer", "fav"):
            return None
        return self._sel_line_at_in(st.get("sel_lines") or [],
                                    st.get("view") or (0, 0), x, y)

    def _hist_sel_begin(self, x, y, extend=False) -> bool:
        """在回顾/收藏页的文字上按下：开始选区（Shift+点扩选）。"""
        st = self._hist
        if not st:
            return False
        rec = self._hist_sel_line_at(x, y)
        if rec is None:
            return False
        # 和主窗一样：无边框窗点画布不会自动拿焦点，点字就要过来，否则 Ctrl+C 落在外面
        try:
            st["win"].focus_force()
        except Exception:
            pass
        st["sel_drag"] = True
        st["sel_last_xy"] = (x, y)
        ch = self._sel_char_at(rec, x)
        pos = (rec["key"], rec["off"] + ch)
        now = time.time()
        last = st.get("sel_click")
        if (last and now - last[0] < 0.45
                and abs(x - last[1]) <= 4 and abs(y - last[2]) <= 4):
            st["sel_count"] = min(3, st.get("sel_count", 1) + 1)
        else:
            st["sel_count"] = 1
        st["sel_click"] = (now, x, y)
        if extend and st.get("sel_anchor"):
            st["sel_focus"] = pos
        elif st["sel_count"] == 2:
            self._hist_sel_word(st, rec, ch)
        elif st["sel_count"] >= 3:
            self._hist_sel_entry(st, rec["key"])
        else:
            st["sel_anchor"] = pos
            st["sel_focus"] = pos
        self._hist_paint(st.get("layout") or [])
        return True

    def _hist_sel_word(self, st, rec, ch) -> None:
        text = rec.get("text") or ""
        if not text:
            return
        is_word = lambda c: c.isalnum() or c == "_"
        i = min(max(ch, 0), len(text) - 1)
        if not is_word(text[i]):
            st["sel_anchor"] = (rec["key"], rec["off"] + i)
            st["sel_focus"] = (rec["key"], rec["off"] + i + 1)
            return
        a = i
        while a > 0 and is_word(text[a - 1]):
            a -= 1
        b = i + 1
        while b < len(text) and is_word(text[b]):
            b += 1
        st["sel_anchor"] = (rec["key"], rec["off"] + a)
        st["sel_focus"] = (rec["key"], rec["off"] + b)

    def _hist_sel_entry(self, st, key) -> None:
        for e in st.get("layout") or []:
            if e.get("key") == key:
                t = e.get("sel_text") or ""
                st["sel_anchor"] = (key, 0)
                st["sel_focus"] = (key, len(t))
                return

    def _hist_sel_extend(self, x, y) -> None:
        st = self._hist
        if not st or not st.get("sel_drag"):
            return
        st["sel_last_xy"] = (x, y)
        got = self._sel_pos_at(st.get("sel_lines") or [],
                               st.get("view") or (0, 0), x, y)
        if got is None:
            return
        rec, ch = got
        st["sel_focus"] = (rec["key"], rec["off"] + ch)
        self._hist_queue_sel_redraw()

    def _hist_queue_sel_redraw(self) -> None:
        st = self._hist
        if not st:
            return
        if st.get("sel_after"):
            return
        try:
            st["sel_after"] = st["win"].after(20, self._hist_flush_sel_redraw)
        except Exception:
            st["sel_after"] = None
            self._hist_paint(st.get("layout") or [])

    def _hist_flush_sel_redraw(self) -> None:
        st = self._hist
        if not st:
            return
        st["sel_after"] = None
        if st.get("sel_drag") or st.get("sel_anchor"):
            try:
                self._hist_paint(st.get("layout") or [])
            except Exception as exc:
                print("hist sel redraw failed:", repr(exc), flush=True)

    def _hist_sel_autoscroll(self, y) -> bool:
        st = self._hist
        if not st:
            return False
        vt, vb = st.get("view") or (0, 0)
        if y < vt + 14:
            step = -18
        elif y > vb - 14:
            step = 18
        else:
            return False
        cur = st.get("scroll", 0)
        want = max(0, min(st.get("max", 0), cur + step))
        if want == cur:
            return False
        st["scroll"] = want
        self._hist_queue_sel_redraw()
        return True

    def _hist_sel_edge_tick(self) -> None:
        st = self._hist
        if not st or not st.get("sel_drag"):
            return
        xy = st.get("sel_last_xy")
        if not xy:
            return
        if self._hist_sel_autoscroll(xy[1]):
            vt, vb = st.get("view") or (0, 0)
            self._hist_sel_extend(xy[0], max(vt, min(vb - 1, xy[1])))
            try:
                st["win"].after(45, self._hist_sel_edge_tick)
            except Exception:
                pass

    def _hist_sel_finish(self) -> None:
        st = self._hist
        if not st:
            return
        st["sel_drag"] = False
        st["sel_last_xy"] = None
        a, b = st.get("sel_anchor"), st.get("sel_focus")
        if a and b and a == b:
            self._hist_clear_sel()

    def _hist_clear_sel(self) -> bool:
        st = self._hist
        if not st:
            return False
        if st.get("sel_anchor") is None and st.get("sel_focus") is None:
            return False
        st["sel_anchor"] = None
        st["sel_focus"] = None
        st["sel_drag"] = False
        st["sel_last_xy"] = None
        try:
            st["canvas"].delete("sel")
        except Exception:
            pass
        return True

    def _hist_sel_text(self) -> str:
        st = self._hist
        if not st:
            return ""
        entries = st.get("layout") or []
        ranges = self._sel_ranges_for(entries, st.get("sel_anchor"),
                                      st.get("sel_focus"), "sel_text")
        return self._sel_text_for(entries, ranges, "sel_text")

    def _hist_copy_selection(self, _e=None):
        """Ctrl+C / Ctrl+Insert：复制回顾/收藏页里选中的文字。"""
        text = self._hist_sel_text()
        if not text:
            return None
        import html as _h
        html = "".join("<div>" + (_h.escape(s) if s else "<br>") + "</div>"
                       for s in text.split("\n"))
        try:
            ok = _set_clipboard_rich(text, html, trail=False)
        except Exception as exc:
            print("hist copy selection failed:", repr(exc), flush=True)
            ok = False
        self._flash_status("已复制选中文字" if ok else "复制失败")
        return "break"

    def _hist_escape(self, _e=None):
        if self._hist_clear_sel():
            return "break"
        return None

    def _hist_redraw(self) -> None:
        st = self._hist
        if not st:
            return
        # 拖边角期间一律不重排：每拍按新宽度重新折行就是掉帧（见 `_hist_live_frame`）
        if st.get("resize"):
            return
        if st["page"] == "list":
            st["canvas"].delete("all")
            st["text"].reset()
            st["rows"] = []
            self._hist_draw_list()
        elif st["page"] in ("viewer", "fav"):
            self._hist_paint(st.get("layout") or [])

    def _place_now(self, w: int | None = None, h: int | None = None) -> None:
        """按 `self._x/_y`（物理像素）摆位置，可选同时改尺寸。

        **尺寸和位置都走 SetWindowPos**：这台机器上 `root.geometry("909x1100")`
        （不带位置的纯尺寸请求）会被 Tk 忽略 —— 实测 `winfo_height()` 还是 1040
        （2026-11-05 实报"点关联变更窗移动/错位"）。带位置的 geometry 又会按另一种
        DPI 解释把窗挪走。所以两件事都不交给 Tk，交给 Win32。
        """
        try:
            hwnd = self._hwnd_root()
            if not hwnd:
                return
            if TRACE:
                import traceback as _tb
                frames = _tb.extract_stack(limit=5)[-4:-1]
                where = " <- ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames)
                print("[place]", self._x, self._y, where,
                      time.strftime("%H:%M:%S"), flush=True)
            user32 = ctypes.windll.user32
            flags = 0x0004 | 0x0010          # SWP_NOZORDER | SWP_NOACTIVATE
            sw = int(w or 0)
            sh = int(h or 0)
            if not sw or not sh:
                flags |= 0x0001              # SWP_NOSIZE
            user32.SetWindowPos(wintypes.HWND(hwnd), None, int(self._x), int(self._y),
                                sw, sh, flags)
        except Exception as exc:
            print("place failed:", repr(exc), flush=True)

    def _sessions_root(self) -> Path:
        return Path(os.environ.get("DSH_HOME") or os.path.expanduser("~/.dsh")) / "sessions"

    @staticmethod
    def _session_header(sdir: Path) -> dict:
        """只解压会话日志的第一行（header）——拿 `delegationDepth` / `createdAt`。

        整份 6MB 全解压太贵；zstd 流式读前几 KB 就够第一行了。
        """
        f = sdir / "session.v4.jsonl.zstd"
        try:
            import zstandard
            with open(f, "rb") as fh:
                reader = zstandard.ZstdDecompressor().stream_reader(fh)
                try:
                    head = reader.read(4096)
                finally:
                    try:
                        reader.close()
                    except Exception:
                        pass
            line = head.split(b"\n", 1)[0]
            obj = json.loads(line.decode("utf-8", "replace"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _session_has_user(sdir: Path, max_bytes: int = 96 * 1024) -> bool:
        """这个会话里有没有**人说过话**（至少一条 user 消息）。

        为什么要它：新开一个空会话（点「新对话」、还没发消息就关掉）也会在
        sessions 目录里留一份只有 header 的日志；按 `createdAt` 预填时它永远最新，
        于是【关联变更】会填进一个从没用过的会话（2026-11-20 实报）。
        读不了就返回 True —— 宁可多一个候选，也别把真的会话全筛掉。
        """
        f = sdir / "session.v4.jsonl.zstd"
        try:
            import zstandard
            with open(f, "rb") as fh:
                # 会话日志是**多帧**追加（每次写盘一个 frame）：默认只读第一帧，
                # 拿到的永远只有 header（实测 242 字节）。必须跨帧读。
                reader = zstandard.ZstdDecompressor().stream_reader(
                    fh, read_across_frames=True)
                try:
                    head = reader.read(max_bytes)
                finally:
                    try:
                        reader.close()
                    except Exception:
                        pass
        except Exception:
            return True
        return b'"role":"user"' in head or b'"role": "user"' in head

    def _dsh_focused_session(self) -> str:
        """DSH 主窗**当前打开**的会话（全 ID）；拿不到就空串。

        两个来源，按可靠性排序（细节见 `session_hint.py`）：
        1. 插件从渲染层推来的 `see-now/current-session.json` —— 即时，没有落盘延迟；
        2. 读不到才扫 Electron 的 Local Storage（`dsh.sessions.current`）—— 磁盘副本，
           刚切会话时可能还没写下去。
        拿到之后还要在 sessions 目录里对得上：删掉的会话不该被预填进来，对不上就当没拿到。
        """
        try:
            sid = _read_dsh_current_session()
        except Exception:
            return ""
        if not sid:
            return ""
        full, err = self._resolve_session(sid)
        return full if full and not err else ""

    def _latest_unbound_session(self) -> str:
        """「最新未绑定会话」的短 ID —— 给【关联变更】输入框的**兜底**预填。

        首选是 `_dsh_focused_session()`（DSH 主窗当前会话）；只有读不到它时才用这里。
        判据不是"最近写过盘"（当前会话自己一直在写，永远是它最新），而是
        **header 的 `createdAt` 比当前绑定的会话更晚** —— 也就是"之后才建的会话"；空会话
        （一条 user 消息都没有）不算，子代理会话（`delegationDepth > 0`）也不算。
        找不到（或 header 读不了）就返回空串，保持手输。
        """
        cur = getattr(self, "_bound_full", "")
        root = self._sessions_root()
        cur_dir = None
        items = []
        try:
            profs = [p for p in root.iterdir() if p.is_dir()]
        except Exception:
            return ""
        for prof in profs:
            try:
                dirs = [d for d in prof.iterdir() if d.is_dir()
                        and d.name.startswith("session-")]
            except Exception:
                continue
            for sdir in dirs:
                if sdir.name == cur:
                    cur_dir = sdir
                    continue
                try:
                    mt = (sdir / "session.v4.jsonl.zstd").stat().st_mtime
                except OSError:
                    try:
                        mt = sdir.stat().st_mtime
                    except OSError:
                        continue
                items.append((mt, sdir))
        if cur_dir is not None:
            # 同一个工作区（cwd）优先：别的 workspace 的对话不该被预填进来
            items = [it for it in items if it[1].parent == cur_dir.parent]
        items.sort(key=lambda it: it[0], reverse=True)
        cur_created = int(self._session_header(cur_dir).get("createdAt") or 0) if cur_dir else 0
        best_ca, best_sid = 0, ""
        for _mt, sdir in items[:12]:
            if not self._session_has_user(sdir):
                continue
            h = self._session_header(sdir)
            if int(h.get("delegationDepth") or 0) != 0:
                continue
            ca = int(h.get("createdAt") or 0)
            if ca and ca > cur_created and ca > best_ca:
                best_ca, best_sid = ca, sdir.name
        if not best_sid:
            return ""
        return (best_sid[len("session-"):][:8]
                if best_sid.startswith("session-") else best_sid[:8])

    def _resolve_session(self, text):
        """长短 ID 都认：前缀在 `~/.dsh/sessions/*/session-<id>` 里唯一命中才算数。"""
        raw = str(text or "").strip()
        if not raw:
            return None, "先填一个会话 ID"
        want = raw if raw.startswith("session-") else f"session-{raw}"
        hits = set()
        try:
            for ws in self._sessions_root().iterdir():
                if not ws.is_dir():
                    continue
                for d in ws.iterdir():
                    if d.is_dir() and d.name.startswith(want):
                        hits.add(d.name)
        except Exception:
            pass
        if len(hits) == 1:
            return hits.pop(), None
        if not hits:
            return None, f"没找到会话 {raw}"
        return None, f"匹配到 {len(hits)} 个，再多输几位"

    def _write_bound_session(self, sid: str) -> None:
        base = os.path.dirname(os.environ.get("DSH_VIDEO_CACHE_DIR", "."))
        path = Path(base, "see-now.json")
        try:
            cfg = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        except Exception:
            cfg = {}
        if not isinstance(cfg, dict):
            cfg = {}
        cfg["session"] = sid
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _confirm_bind(self, _e=None):
        """只有这一下才动状态：解析 → 写 see-now.json → 标题栏刷新。

        2026-12-06：输入框从「标题栏上方那行」搬进【本插件设置】卡，这里改成
        读卡片里的 Entry（`_settings_bind_entry`），结果回写到卡片那行（不再收起什么）。
        """
        text = ""
        try:
            _e = getattr(self, "_settings_bind_entry", None)
            text = _e.get() if _e else ""
        except Exception:
            pass
        sid, err = self._resolve_session(text)
        if err:
            self._bind_err = err
            self._settings_bind_render()
            return "break"
        try:
            self._write_bound_session(sid)
        except Exception as exc:
            self._bind_err = f"写不进 see-now.json：{exc}"
            self._settings_bind_render()
            return "break"
        old = getattr(self, "_bound_full", "")
        self._bound_full = sid
        self._bound_sid = sid[len("session-"):][:8] if sid.startswith("session-") else sid[:8]
        # 上一段对话从主窗消失、按短 ID 归到【历史记录】：它的消息本来就带着自己的
        # `sid`，这里只要把主窗切到新会话，再补一笔"关联时间"。
        self._touch_group(sid)
        if sid and old != sid:
            self._announce_bind(sid)
        self.feed.set_sid(sid)
        self._bind_err = ""
        self._refresh_header()
        self._settings_bind_render()
        return "break"

    def _announce_bind(self, sid: str) -> None:
        """绑定变更后落两条居中系统提示（2026-11-06 用户要求）。

        第一条写「关联会话 <短id> 已成功」；第二条同步 DSH 里这个会话的自定义
        标题（`session/title` 记录）。标题读不到时退回「当前会话 <短id>」。
        """
        short = sid[len("session-"):][:8] if sid.startswith("session-") else sid[:8]
        try:
            append_notice(f"关联会话 {short} 已成功", sid)
            title = session_title(sid)
            append_notice(title or f"当前会话 {short}", sid)
        except Exception as exc:
            print("bind announce failed:", repr(exc), flush=True)

    def _sb_paint(self, canvas, x, top, bottom, total, view, offset, max_off,
                  tags) -> tuple | None:
        """统一的滚动条：细轨 + 圆头滑块（主窗与历史弹窗同一套，2026-11-06 用户要求）。

        返回 (轨道 rect, 滑块 rect) 或 None，历史弹窗拿它做点击/拖动命中；
        主窗只需要画，不管返回值。
        """
        if total <= view or max_off <= 0 or bottom - top < 40:
            return None
        w = 6
        half = w / 2.0
        canvas.create_polygon(
            self._rounded_points(x - half, top, x + half, bottom, half, 6),
            fill="#1b2839", outline="", smooth=True, tags=tags)
        thumb_h = max(30.0, (bottom - top) * (view / float(total)))
        span = (bottom - top) - thumb_h
        t = max(0.0, min(1.0, offset / float(max_off)))
        y0 = top + span * t
        canvas.create_polygon(
            self._rounded_points(x - half, y0, x + half, y0 + thumb_h, half, 6),
            fill="#8d95a4", outline="", smooth=True, tags=tags)
        return ((x - half, top, x + half, bottom),
                (x - half, y0, x + half, y0 + thumb_h))

    def _draw_scrollbar(self) -> None:
        """滚动条放在主体玻璃靠右内侧；导轨+滑块的样子与历史弹窗一致。"""
        c = self.canvas
        c.delete("sbar")
        if self.FEED_LIST:
            # 连续滑块：按内容总高 / 视口高算，不再按"第几条"
            if self._expanded is not None:
                return          # 展开态滚动是条内翻页，列表滚动条不适用
            total = getattr(self, "_feed_total", 0)
            view_top, view_bottom = getattr(self, "_view", (0, 0))
            view_h = max(1, view_bottom - view_top)
            if self._sb_paint(c, self._geo.width - 18, view_top + 8, view_bottom - 8,
                              total, view_h, getattr(self, "_scroll_px", 0),
                              getattr(self, "_scroll_max", 0), ("sbar",)):
                c.tag_raise("sbar")
            return
        total = len(self.feed.messages)
        visible = MESSAGE_SLOTS
        body = self._geo.slabs[1]
        view_h = max(1, body[3] - body[1] - 16)
        max_off = max(1, total - visible)
        # 旧槽位布局：offset 越大越往回看，滑块方向要反过来
        if self._sb_paint(c, self._geo.width - 18, body[1] + 8, body[3] - 8,
                          total, visible, max_off - max(0, min(max_off, self.feed.offset)),
                          max_off, ("sbar",)):
            c.tag_raise("sbar")

    def _refresh_feed(self) -> None:
        """聊天流变了就重排；Entry 的草稿和焦点要保住（它在 _layout 里复用）。"""
        if not hasattr(self, "canvas"):
            return
        if getattr(self, "_strip_active", False):
            self._strip_sync()
            return
        self._layout()
        if self._last_frame is not None:
            self._adapt_now(self._last_frame)

    def _adapt_now(self, frame) -> None:
        self._aux_at = 0.0
        self._adapt_text(frame)
        self._adapt_bar(frame)

    def _adapt_text(self, frame) -> None:
        """按文字背后的明暗翻色 —— **plain 模式不翻**（2026-12-07）。

        plain 模式下整窗是一块固定深色面板，没有「背后明暗」要适配；继续翻色只会把
        语义色（灰提示 / 绿价格 / 黄标签）统一刷成 `TextLayer.COLOR_LIGHT`。而且
        plain 面板只在几何变化时生成，翻色滞回要两帧才生效 —— 拖两次窗 = 两帧 =
        颜色正好在那时变白（用户实报）。透明玻璃那条路保留原行为。
        """
        if getattr(self, "_plain", True):
            return
        if self._two_window_mode() and getattr(self, "_collapsed", False):
            return          # 两窗折叠态的"背景"是固定材料垫板，没有明暗可翻
        self.text.adapt(frame)

    def _adapt_bar(self, frame) -> None:
        """最上面细条随背景切换深浅（同样要滞回，理由见 TextLayer.adapt）。"""
        if frame is None or self._bar is None:
            return
        now = time.time()
        if now - self._aux_at < 0.25:
            return
        self._aux_at = now
        mid = self._geo.width // 2
        half = max(50, self._bar_len // 2)
        try:
            arr = np.asarray(frame.convert("L"))
        except Exception:
            return
        patch = arr[max(0, BAR_Y - 6):BAR_Y + 12, max(0, mid - half):mid + half]
        if patch.size == 0:
            return
        p50 = float(np.median(patch)) / 255.0
        cur = self._bar_color
        if cur == "#4e6278":
            fill = "#b8cbe0" if p50 < 0.36 else cur      # 已很深：要够暗才翻浅
        else:
            fill = "#4e6278" if p50 > 0.60 else cur
        if fill != cur:
            self._bar_color = fill
            try:
                self.canvas.itemconfigure(self._bar, fill=fill)
            except Exception:
                pass

    # ---- 预览 / 重建 ----

    @staticmethod
    def _fit_text(font, text: str, max_w: float) -> str:
        """单行截断：放不下就按字砍、结尾补「…」。

        窄窗（MIN_W=480）时标题栏/输入栏里的字会直接画到框外（2026-11-06 实报），
        所以凡是不换行的地方都得先量一遍再决定画多少。逐字累加，避免 O(n²) 次
        Tcl measure —— 这些字段每帧都可能重画。
        """
        if max_w <= 0:
            return ""
        try:
            if font.measure(text) <= max_w:
                return text
            ell = "…"
            room = max_w - font.measure(ell)
            if room <= 0:
                return ""
            out, used = [], 0.0
            for ch in text:
                cw = font.measure(ch)
                if used + cw > room:
                    break
                out.append(ch)
                used += cw
            return ("".join(out) + ell) if out else ell
        except Exception:
            return text

    @staticmethod
    def _rounded_points(x0, y0, x1, y1, r, steps: int = 7):
        """圆角矩形的多边形近似（Tk canvas 没有圆角矩形图元）。"""
        import math
        pts = []
        for cx, cy, a0 in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0),
                           (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)):
            for i in range(steps + 1):
                a = math.radians(a0 + 90 * i / steps)
                pts.extend((cx + r * math.cos(a), cy + r * math.sin(a)))
        return pts

    def _preview_resize(self, w: int, h: int) -> None:
        """拖手期间只画一块**纯色占位面板**，不生成位图、不重排文字。

        为什么不是"缩放上一帧"（2026-11-05 实报"20fps 但有 1 秒迟滞"）：
        每个 motion 事件都要 `ImageTk.PhotoImage` 生成一张新位图 + 清空并重建 canvas，
        主线程被这些活占满，`root.geometry()` 的更新排在后面 —— 表现就是帧率看着还行、
        但窗口追不上手。占位面板只有一次画多边形，毫秒级，几何更新立刻就能落地。
        松手的 `_rebuild()` 再一次性重建玻璃、文字和抓屏线程。
        """
        if w < MIN_W or h < MIN_H:
            return
        if w == getattr(self, "_preview_size", (0, 0))[0] and h == getattr(self, "_preview_size", (0, 0))[1]:
            return
        self._preview_size = (w, h)
        try:
            self.canvas.config(width=w, height=h)
            frame = None
            if self._plain:
                # 只算 blocks 的几何（shapes_for 是纯算术），不建遮罩/折射图 ——
                # `Geometry.for_size` 在这台机上 480 宽就要 27ms、900 宽 77ms，
                # 预览按 40ms 节流跑，它一进场就是"掉帧"的主因（2026-11-06 实测）。
                frame = self._plain_frame(
                    _PanelGeo(w, h, shapes_for(w, h, getattr(self, "_pad", 0))),
                    mic=False)
            self.canvas.delete("all")
            if frame is not None:
                self._last_frame = frame
                self._img = ImageTk.PhotoImage(frame, master=self.canvas)
                self._bg = self.canvas.create_image(0, 0, anchor="nw", image=self._img)
            else:
                self._bg = self.canvas.create_image(0, 0, anchor="nw")
                self.canvas.create_polygon(
                    self._rounded_points(1, 1, w - 1, h - 1, 26),
                    fill="#1b2734", outline="#2b3a4a", smooth=True)
        except Exception:
            # 预览画不出来只会"空白一下"，不能让缩放死掉
            pass

    # 试验开关：气泡底板改由 canvas 多边形绘制（判断毛边能不能接受）
    PLATE_CANVAS = True

    # 配色：**预先混好的不透明色**（等价于"30% / 70% 叠在中性深色桌面上"）。
    # 等透明的方案定下来，再把这里换成"抓屏背景 + 真 alpha"的版本。
    PLAIN_BG = (20, 22, 26)           # 本体：黑 30% 预混
    PLAIN_TITLE = (16, 18, 21)        # 标题条
    PLAIN_DSH = (24, 39, 67)          # DSH 的气泡：深蓝 70% 预混
    PLAIN_USER = (75, 56, 41)         # 我发的气泡：咖啡色 70% 预混
    PLAIN_INPUT = (6, 7, 8)           # 输入栏：黑 70% 预混
    PLAIN_SEND = (0, 0, 0)            # 发送按钮底：黑 100%
    PLAIN_LINE = (255, 255, 255)      # 白色描边 / 麦克风

    def _backdrop(self, w: int, h: int):
        """窗口背后那块桌面（只抓一次，按位置+尺寸缓存）。

        拖动期间窗口在动，但底色只是一层 30% 的黑，底下那张"冻结"的背景看不出差别；
        松手后 `_sync_pos` 改了位置，key 变了就会重抓。
        """
        try:
            x, y = self.root.winfo_x(), self.root.winfo_y()
        except Exception:
            x, y = 0, 0
        key = (x, y, w, h)
        if getattr(self, "_backdrop_key", None) == key and getattr(self, "_backdrop_img", None) is not None:
            return self._backdrop_img
        try:
            import mss
            with mss.mss() as sct:
                shot = sct.grab({"left": x, "top": y, "width": w, "height": h})
            img = Image.frombytes("RGB", shot.size, shot.rgb).resize((w, h))
        except Exception:
            img = Image.new("RGB", (w, h), (32, 36, 42))
        self._backdrop_img, self._backdrop_key = img, key
        return img

    def _plain_frame(self, geo=None, mic: bool = True):
        """纯色面板：不抓屏、不影响截图。

        2026-11-05 用户要求"先把 WDA 关了做得差不多再说透明" —— 所以这里**完全不抓屏**，
        背景是固定的深灰；你要的 30% / 70% 不透明度按比例预先混好写死在这几个常量里
        （等价于"叠在一张中性深色桌面上"）。等透明那件事定了再换回抓屏版本。

        `geo` 可以传一个只有 width/height/shapes 的轻量对象（缩放预览用）：
        拖手期间每次都要一张新面板，走 `Geometry.for_size` 光建遮罩/折射图就要
        27–77ms（2026-11-06 实测 bench），预览根本不需要那些东西。
        """
        geo = geo or self._geo
        w, h = int(geo.width), int(geo.height)
        if w <= 0 or h <= 0:
            return None
        img = Image.new("RGB", (w, h), KEY)
        d = ImageDraw.Draw(img)
        pad = getattr(self, "_pad", 0)
        d.rounded_rectangle((0, 0, w - 1, h - 1), radius=26, fill=self.PLAIN_BG[:3])
        # 标题条跟着 pad 下移：「关联变更」输入行占掉最上面那条
        d.rounded_rectangle((0, pad, w - 1, pad + 46), radius=26, fill=self.PLAIN_TITLE[:3])
        roles = getattr(self, "_slot_roles", [])
        for i, (x0, y0, x1, y1, r) in enumerate(geo.shapes):
            if x1 <= x0 or y1 <= y0:
                continue
            if i >= MESSAGE_SLOTS:
                fill = self.PLAIN_SEND if i == MESSAGE_SLOTS + 1 else self.PLAIN_INPUT
                d.rounded_rectangle((x0, y0, x1, y1), radius=r, fill=fill[:3],
                                    outline=self.PLAIN_LINE[:3], width=1)
                continue
            # 列表布局的气泡由 canvas 自己画多边形，这里的槽只是四槽时代留下的板子。
            # 纯色模式下画出来就是消息区顶部那条 2px 的深蓝细线（槽高被压到几个像素
            # 时尤其明显，2026-11-05 实报"顶上多一条线"）。旧四槽路径还要靠它当底色。
            if self.FEED_LIST:
                continue
            if self.PLATE_CANVAS:
                continue          # 底板交给 canvas 画（毛边试验）
            is_user = bool(roles[i]) if i < len(roles) else False
            color = self.PLAIN_USER if is_user else self.PLAIN_DSH
            d.rounded_rectangle((x0, y0, x1, y1), radius=r, fill=color[:3])
        try:
            final = img
            if mic:
                # 麦克风：底子是深色，paste_mic 会自动选浅色（近白）那版
                final = paste_mic(geo, final)
        except Exception as exc:
            if not getattr(self, "_mic_err_logged", False):
                self._mic_err_logged = True
                print("mic paste failed:", repr(exc), flush=True)
            final = img
        return final

    def _rebuild(self, w: int, h: int) -> None:
        """松手后按最终尺寸重建（含遮罩/折射图）。"""
        t0 = time.perf_counter()
        self._pause.set()
        with self._geo_lock:
            self._set_geometry(Geometry.for_size(w, h, pad=getattr(self, '_pad', 0),
                                                 input_extra=getattr(self, '_input_extra', 0)))
        t1 = time.perf_counter()
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        if self._plain:
            # 先把最终尺寸的面板画好再排文字，避免松手瞬间露出上一帧的旧尺寸
            try:
                self._last_frame = self._plain_frame()
                self._frame_done = (self._geo.width, self._geo.height, tuple(self._geo.shapes))
            except Exception:
                pass
        t2 = time.perf_counter()
        self._layout(seed=True)
        t3 = time.perf_counter()
        self._pause.clear()
        self._rebuild_at = time.perf_counter()
        if TRACE:
            print(f"[trace] rebuild {w}x{h} extra={getattr(self, '_input_extra', 0)} "
                  f"input={self._geo.input_shape[:4]} geo={(t1 - t0) * 1000:.1f}ms "
                  f"frame={(t2 - t1) * 1000:.1f}ms layout={(t3 - t2) * 1000:.1f}ms",
                  flush=True)

    # ---- 截屏 / 心跳 ----

    def _snapshot_mode(self) -> None:
        """只给文档截图：停抓取、关 WDA，保留最后一帧（不改变正常路径）。"""
        self._snapshot_done = True
        self._pause.set()
        if self._excluded:
            self._set_exclude(False)

    def _claim_pid(self) -> None:
        """把当前进程号写进插件认的那份 pid 文件。

        插件侧 `windowAlive()` 先看 pid 文件里的进程还在不在，再看心跳。窗口不是由
        插件 `openWindow()` 拉起时（手动起、调试起），这份文件不会更新 → 插件一直
        以为窗死了 → relay 不投递，"窗里打的字没人理"（2026-11-05 实报）。
        """
        base = os.path.dirname(os.environ.get("DSH_VIDEO_CACHE_DIR", "."))
        try:
            with open(os.path.join(base, "see-now-window.pid"), "w",
                      encoding="utf-8") as f:
                f.write(str(os.getpid()))
        except Exception:
            pass

    def _beat(self) -> None:
        """写心跳（每秒最多一次）。插件侧 `windowAlive()` 读它的 mtime。"""
        now = time.time()
        if now - getattr(self, "_beat_at", 0.0) < HEARTBEAT_EVERY:
            return
        self._beat_at = now
        try:
            HEARTBEAT.parent.mkdir(parents=True, exist_ok=True)
            HEARTBEAT.write_bytes(b"")
        except Exception:
            pass

    # ---- 主循环 ----

    def _tick(self) -> None:
        self._beat()
        if getattr(self, "_strip_active", False):
            if not self._hidden:
                self._poll_bound_session()
                self._strip_sync()
            self.root.after(500, self._tick)
            return
        # 隐藏时**没有画面要贴**：主循环从 `INTERVAL_MS`（4ms）放到 100ms。
        # `_poll_chat` 是另一条独立链（250ms），读协议、读配置、检测"重新显示"都不受影响；
        # 不放慢的话，光这一条空转就吃掉 ~13% 的一个核（2026-11-16 实测：隐藏前后
        # pythonw 都是 1.3s CPU / 10s，抓屏停了它还在跑，等于"关"只关了一半）。
        if self._hidden:
            self.root.after(100, self._tick)
            return
        # 自动清理（30 天 / 测试期 1 天）：内部 60 秒节流，没开就什么都不做
        self._maybe_cleanup()
        # 绑定会话可以热改（插件每 2 秒重读 see-now.json），标题栏这几字也要跟上，
        # 否则窗里显示的还是上一个会话的短 id —— 会让人以为"改了没用"。
        self._poll_bound_session()
        if SNAPSHOT and self._snapshot_done:
            self._pause.set()
            if self._excluded:
                self._set_exclude(False)
            self.root.after(100, self._tick)
            return
        if PREVIEW:
            self._pause.set()
            if self._excluded:
                self._set_exclude(False)
            self.root.after(100, self._tick)
            return
        # 收起态的标题条是半透明的：背景要跟着桌面刷新（没变时内部会跳过重绘）
        if self._collapsed:
            if self._drag:
                # 拖动中：位置每帧靠挪图（_move_collapsed_backdrop），只在后台抓到新垫图时换图
                self._apply_drag_cache()
            else:
                self._refresh_collapsed()
            self.root.after(INTERVAL_MS, self._tick)
            return
        # 缩放/拖动拖拽期间由预览负责画面：这里**不能**清 `_pause`，
        # 否则抓屏线程会立刻恢复、旧帧把预览盖掉（拖动时也白烧一次全窗合成）
        if self._resize or self._drag:
            self.root.after(INTERVAL_MS, self._tick)
            return
        if not self._excluded and not self._cappable and not self._solid:
            self._set_exclude(True)
        self._pause.clear()

        try:
            out = self._q.get_nowait()
        except queue.Empty:
            out = None
        # **尺寸对不上的帧一律丢弃**：开/关「关联变更」输入行时窗口会在一帧之内变高 60px，
        # 而抓屏线程可能正好在旧尺寸上合成完、把那张 1040 高的图塞进队列。主线程拿它去
        # 贴 `_bg`，窗底部就会少 60px —— 表现就是"一条黑带 + 下方输入栏消失再出现"
        # （2026-11-05 实报，两次都以为是自己重画慢，真凶是这张迟到的旧帧）。
        if out is not None and out.size != (self._geo.width, self._geo.height):
            if TRACE:
                print(f"[trace] drop stale frame {out.size} "
                      f"geo=({self._geo.width},{self._geo.height})", flush=True)
            out = None
        if TRACE:
            rh, ch = self.root.winfo_height(), self.canvas.winfo_height()
            gap = (rh, ch) if rh != ch else None
            if gap != getattr(self, "_trace_gap", None):
                self._trace_gap = gap
                if gap:
                    print(f"[trace] gap root={self.root.winfo_width()}x{rh} "
                          f"canvas={self.canvas.winfo_width()}x{ch}", flush=True)
        if out is not None:
            try:
                self._last_frame = out
                self._img = ImageTk.PhotoImage(out, master=self.canvas)
                self.canvas.itemconfigure(self._bg, image=self._img)
                self.canvas.tag_lower(self._bg)
                self._adapt_text(out)
                self._adapt_bar(out)
                if TRACE and getattr(self, "_rebuild_at", 0):
                    ra = self._rebuild_at
                    dt = (time.perf_counter() - ra) * 1000
                    if 0 < dt < 15000:
                        self._rebuild_at = 0
                        print(f"[trace] first frame after rebuild +{dt:.0f}ms", flush=True)
            except Exception as exc:
                print("draw error", exc, flush=True)

        self.root.after(INTERVAL_MS, self._tick)

    def _work(self) -> None:
        """抓取 + 合成全在后台，主线程只负责显示最新一帧。"""
        # 一行启动标记：这是"抓屏线程到底起没起、起的哪条路"唯一的现场证据
        # （2026-11-16 排查"隐藏后还在抓屏"时加的；每进程只打一次）。
        print(f"[work] start plain={self._plain} hidden={self._hidden}", flush=True)
        if self._plain:
            # 纯色面板：不抓屏、不模糊、不折射。只有几何/内框变了才重画一张，
            # 其余时间这个线程在睡觉 —— 拖动时窗口本身跟着鼠标走就是满帧。
            while not self._stop.is_set():
                try:
                    # 隐藏（withdraw）之后没有任何人看得见这层玻璃，继续算就是纯烧 CPU。
                    # 睡长一点：恢复显示时下一拍立刻接着抓，不必拆线程。
                    if self._hidden:
                        time.sleep(0.2)
                        continue
                    if self._pause.is_set() or self._collapsed:
                        time.sleep(0.05)
                        continue
                    key = (self.root.winfo_x(), self.root.winfo_y(),
                           self._geo.width, self._geo.height, tuple(self._geo.shapes))
                    if key == self._frame_done:
                        time.sleep(0.05)
                        continue
                    out = self._plain_frame()
                    self._frame_done = key
                    if out is None:
                        continue
                    # 合成期间几何又变了（开/关输入行就是这种）：这张已经过期，
                    # 贴上去会"底部少一截 / 顶部黑一条"，直接丢掉，下一拍重画。
                    if (self.root.winfo_x(), self.root.winfo_y(),
                            self._geo.width, self._geo.height,
                            tuple(self._geo.shapes)) != key:
                        continue
                    if out.size != (self._geo.width, self._geo.height):
                        continue
                    try:
                        self._q.get_nowait()
                    except queue.Empty:
                        pass
                    self._q.put(out)
                except Exception as exc:
                    if not getattr(self, "_plain_err_logged", False):
                        self._plain_err_logged = True
                        print("plain frame error", exc, flush=True)
                    time.sleep(0.1)
            return

        import mss

        idle = 0
        with mss.mss() as sct:
            while not self._stop.is_set():
                # 隐藏之后窗口已经 withdraw，抓到的帧没人看得见 —— 上游 0.2.4 的社区实报是
                # 「状态位早就是关，窗口还在全速抓屏，4 秒吃掉 5 秒 CPU」。这里按 0.2 秒
                # 一拍睡过去：mss 句柄留着（恢复显示不用重新建），抓屏/模糊/合成一次都不做。
                if self._hidden:
                    # 只在**状态翻转**时打一行：这是"关到底了没有"唯一的可观测证据，
                    # 每帧打会把日志刷爆（这一行是 2026-11-16 排查时加的，别删）。
                    if not getattr(self, "_work_hidden", False):
                        self._work_hidden = True
                        print("[work] hidden → 暂停抓屏", flush=True)
                    time.sleep(0.2)
                    continue
                if getattr(self, "_work_hidden", False):
                    self._work_hidden = False
                    print("[work] visible → 恢复抓屏", flush=True)
                if self._pause.is_set() or self._collapsed:
                    time.sleep(0.03)
                    continue
                t0 = time.perf_counter()
                try:
                    out = self._renderer.render(self._source, sct, self._bbox())
                    if out is not None:
                        idle = 0
                        try:
                            self._q.get_nowait()
                        except queue.Empty:
                            pass
                        self._q.put(out)
                    else:
                        idle += 1
                except Exception as exc:
                    print("capture error", exc, flush=True)
                    # GPU 起不来（没有 moderngl / 显卡不支持 GL3.3）就换回 CPU，
                    # 不然后台线程每帧刷一条，用户只看到一块永远不刷新的玻璃。
                    if getattr(self._renderer, "broken", False):
                        print("GPU 不可用，切换到 CPU 渲染", flush=True)
                        self._renderer = CpuRenderer(self._geo)
                dt = time.perf_counter() - t0
                self._ema = self._ema * 0.9 + dt * 0.1
                if self._ema > 0.026:
                    self._target_fps = 45
                elif self._ema > 0.016:
                    self._target_fps = 60
                elif self._ema > 0.011:
                    self._target_fps = 90
                else:
                    self._target_fps = min(MAX_FPS, self._hz)
                # 静态画面：合成已经跳过，但「有没有变」只能靠抓屏看，单次 grab
                # 就要 ~7ms —— 按 60fps 空转等于白烧 40% 单核。探针降到 30fps，
                # 有变化时 idle 立刻归零、下一拍就恢复全速（最坏多等 33ms，
                # 拖动/滚动/播视频这类真的在动的情况根本进不到这个分支）。
                fps = self._target_fps if idle <= 20 else min(self._target_fps, PROBE_FPS)
                time.sleep(max(0.004, 1 / max(1, fps) - dt))

    # ---- 窗口句柄 ----

    def _hwnd_root(self):
        if self._hwnd is None:
            self._hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2)
        return self._hwnd

    def _set_exclude(self, on: bool) -> None:
        hwnd = self._hwnd_root()
        fn = ctypes.windll.user32.SetWindowDisplayAffinity
        fn.argtypes = [wintypes.HWND, wintypes.DWORD]
        fn.restype = wintypes.BOOL
        ok = bool(fn(hwnd, 0x11 if on else 0))
        self._excluded = ok and on
        if GLASS_DEBUG:
            print(f"[glass] WDA on={on} ok={ok}", flush=True)
        if not ok:
            print("WDA failed", ctypes.GetLastError(), flush=True)

    def _bbox(self):
        # **必须用 `wintypes.RECT`**：模块顶部给 `_u.GetWindowRect` 设了
        # `argtypes=[HWND, POINTER(wintypes.RECT)]`（垫板跟随自愈那批加的），
        # 这里再传自定义的 `_RECT` 会被 ctypes 的类型检查拒掉（ArgumentError），
        # 而 `_grab_collapsed_bg` 把这次异常吞掉 → 收起态永远抓不到垫图，
        # 折叠条只剩 50% 遮罩 = 「仿玻璃效果没了」（2026-12-09 实报，隔离实例复现）。
        rc = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(self._hwnd_root(), ctypes.byref(rc))
        return (rc.left, rc.top, rc.right, rc.bottom)

    def _apply_placement(self) -> None:
        """窗口映射之后，用 SetWindowPos 把位置钉到算好的坐标上。

        Tk 在窗口**还没映射**时接的 `geometry(+x+y)` 在这种 DPI 环境里会被吞掉：
        2026-11-05 实测，算出来是 `2931,898`（右缘，日志里有），系统落点却在屏左侧
        `340,828`；映射之后从外面挪一次是能站住的。所以这里补一枪物理坐标。
        """
        if self._drag or self._resize:
            return                  # 用户已经在拖了，别抢
        try:
            hwnd = self._hwnd_root()
            if not hwnd:
                return
            user32 = ctypes.windll.user32
            # SWP_NOSIZE(0x1) | SWP_NOZORDER(0x4)
            user32.SetWindowPos(wintypes.HWND(hwnd), None, int(self._x), int(self._y),
                                0, 0, 0x0001 | 0x0004)
            self._sync_pos()
        except Exception as exc:
            print("placement failed:", repr(exc), flush=True)

    def _sync_pos_real(self) -> None:
        """把 `_x/_y` 同步成**窗口真实 rect**（`GetWindowRect`，不信 Tk 的 `winfo`）。

        拖动时窗是被 `SetWindowPos` 挪过去的；Tk 自己记的 `winfo_x/y` 可能还停在
        拖动前某一帧。开设置卡前必须用真实 rect —— 否则卡片按旧坐标落位，而且
        Tk 在建 Toplevel 时可能把主窗拉回旧位置（2026-12-07 用户实报：拖完点设置，
        条跳回拖动前的位置）。
        """
        try:
            hwnd = self._hwnd_root()
            if not hwnd:
                return
            rc = wintypes.RECT()
            if _u.GetWindowRect(hwnd, ctypes.byref(rc)):
                self._x, self._y = int(rc.left), int(rc.top)
        except Exception:
            pass

    def _sync_pos(self) -> None:
        """把 Tk 当前左上角同步回 _x/_y。

        拖动/缩放只改了 root.geometry，没改这两个缓存；折叠时如果继续用旧坐标，
        窗口会被拉回拖动前的位置（用户看到的就是「点收起位置跳回」）。
        """
        try:
            self._x = int(self.root.winfo_x())
            self._y = int(self.root.winfo_y())
        except Exception:
            pass

    def _save_geometry(self) -> None:
        """记账**只记用户态高度**，不读当前窗高。

        输入行（pad）和新消息气泡都是临时长高：写进配置，下次启动/展开就会带着
        一截空白（2026-11-05 输入行实踩）或矮一截（2026-11-07 收起态气泡实踩，
        693x1025 被写成 693x998）。用户态高度只由 `_saved_h` 维护 —— 收起时从
        展开几何取，展开态拖边松手时更新 —— 这里只读它，任何临时尺寸都进不来。
        """
        pad = getattr(self, "_pad", 0)
        h = max(MIN_H, int(getattr(self, "_saved_h", 0) or DEFAULT_H))
        y = self.root.winfo_y() + (pad or 0)
        write_config({"geometry": f"{self.root.winfo_width()}x{h}"
                                  f"+{self.root.winfo_x()}+{y}"})
        if TRACE:
            print(f"[save] geom={self.root.winfo_width()}x{h}"
                  f"+{self.root.winfo_x()}+{y} collapsed={self._collapsed} "
                  f"pad={pad} saved_h={self._saved_h} "
                  f"root_h={self.root.winfo_height()} "
                  f"notif={bool(getattr(self, '_notif_msg', None))}", flush=True)

    # ---- 图片查看器：点气泡里的图片按原尺寸打开（2026-11-06） ----
    #
    # 用户要求：主窗与回顾窗里的图片都能点开看原尺寸，右上角一颗关闭。
    # 实现和回顾窗同一套思路：无边框 Toplevel + Canvas 自绘（一张图 + 一条标题）。
    # **不做玻璃/抓屏**：看图的重点就是图片本身，背景抓屏只会多一层开销。
    # 只有原图大于屏幕可用区域时才等比缩小（否则整张图根本看不全），标题里写明。

    VIEW_TOP = 68            # 顶部标题条高度（用户要求标题/按钮都 ×2）
    VIEW_BTN_GAP = 30        # 100% 与 ↓ 之间额外拉开，别让人看成「这张图已下载完」
    VIEW_MAX = 0.92          # 最多占虚拟桌面的比例
    VIEW_MIN_W = 560         # 窗口最窄：五颗按钮 + 一段文件名都放得下
    VIEW_PAD = 10            # 图片区离面板边缘的内衬（2026-11-30 统一圆角面板）
    VIEW_RADIUS = 18         # 面板圆角
    VIEW_TIPS = {"100": "回到 100%", "save": "保存图片", "min": "收起（只留顶栏）",
                 "max": "铺满屏幕", "close": "关闭（Esc）"}

    def _open_image(self, src: str) -> None:
        """打开一张图的原尺寸预览。同一时间只留一个窗，重复点就是换图。"""
        if not src:
            return
        if src.startswith(("http://", "https://")):
            img = getattr(self, "_orig_url", {}).get(src)
            if img is None:
                self._fetch_original(src)      # 后台下原图，下完自己弹出来
                return
        else:
            img = self._load_original(src)
        if img is None:
            print("open image failed: cannot load", src, flush=True)
            return
        self._show_viewer(img, src)

    def _load_original(self, src: str):
        """本地原图（不解码缩放）。读不到就返回 None，由调用方打日志。"""
        try:
            p = self._resolve_path(src)
            img = Image.open(p)
            img.load()
            return ImageOps.exif_transpose(img).convert("RGB")
        except Exception:
            return None

    def _fetch_original(self, url: str, then=None) -> None:
        """URL 图单独下一次原图；`then(img)` 给右键菜单用，不给就弹预览窗。"""
        busy = getattr(self, "_orig_busy", None)
        if busy is None:
            busy = self._orig_busy = set()
        if url in busy:
            return
        busy.add(url)
        cache = getattr(self, "_orig_url", None)
        if cache is None:
            cache = self._orig_url = {}

        def work():
            img = None
            try:
                import urllib.request
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = resp.read(20 * 1024 * 1024)
                got = Image.open(io.BytesIO(data))
                got.load()
                img = ImageOps.exif_transpose(got).convert("RGB")
            except Exception as exc:
                print("viewer fetch failed:", repr(exc), flush=True)
            busy.discard(url)
            if img is None:
                return
            cache[url] = img
            while len(cache) > 8:               # 原图可能几 MB，别无限攒
                cache.pop(next(iter(cache)))
            try:
                if then is not None:
                    self.root.after(0, lambda: then(img))
                else:
                    self.root.after(0, lambda: self._show_viewer(img, url))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    # ---- 气泡图片右键菜单（2026-11-06）----
    #
    # 右键气泡里的图 → 查看 / 复制 / 下载图片。菜单是自绘的（和主窗一个风格），
    # 抓起鼠标抓（grab）：点到菜单外面就关，不用管焦点跑哪儿去了。

    def _img_menu_open(self, e):
        hit, src = self._hits.pick("img", e.x, e.y)
        if hit and not src:
            hit, src = self._hits.pick("notif_img", e.x, e.y)
        if hit and src:
            self._show_img_menu(e.x_root, e.y_root, src)
            return
        # 图片之外：落在气泡上就弹气泡菜单（2026-11-06 用户要求）
        hit, ent = self._hits.pick("bubble", e.x, e.y)
        if hit:
            self._bubble_menu(e.x_root, e.y_root, ent, allow_quote=True)
            return

    def _show_img_menu(self, x_root, y_root, src: str) -> None:
        items = (("查看", "view"), ("复制图片", "copy"), ("下载图片", "save"))

        def pick(action):
            if action == "view":
                self._open_image(src)
            elif action == "copy":
                self._copy_image(src)
            elif action == "save":
                self._save_image_ui(src)

        self._menu_popup(x_root, y_root, items, pick)

    # ---- 本插件设置（2026-11-19：入口是「关联变更」行最右那颗胶囊）----
    #
    # 为什么直接写 `~/.dsh/see-now.json`：这些键都在插件 apply 时读一次
    # （`readTuning()`），窗口没法把它们「即时推给宿主」——写了就明确告诉用户
    # 「重启 DSH 后生效」，比做一个看起来即时、实际不生效的开关诚实。
    # 以后要即时生效，得走 window-outbox 那条通道 + 宿主侧接。

    # 四选一（2026-11-19 用户要求：别在一个格子里循环，摊成四行、选中打勾）。
    MODE_OPTIONS = (("both", "视听都开"), ("vision", "仅看"),
                    ("audio", "仅听（使用黑听抬头机制）"), ("none", "无"))
    # 声音：写 ~/.dsh/voice.json，**热读**（下一次工具调用就换，不用重启 DSH）
    # `dsh` 这一档（2026-12-09）不是适配器：核心改用宿主自己的朗读服务（ctx.textToSpeech），
    # 写的是 voice.json 的 `host: "dsh"`，**不占 `adapter`** —— 那份配置和陪看共用，
    # 塞个哨兵值会让陪看 import 失败。
    VOICE_MODES = ("off", "edge", "deepseek", "sapi", "dsh")
    VOICE_OPTIONS = (("off", "关"), ("edge", "edge-tts（在线）"),
                     ("deepseek", "DeepSeek（海星）"), ("sapi", "SAPI（系统）"),
                     ("dsh", "DSH 内置（账号登录）"))
    VOICE_LABELS = {"off": "关", "sapi": "SAPI", "edge": "edge-tts",
                    "deepseek": "DeepSeek", "dsh": "DSH 内置", "custom": "自定义"}
    # 朗读范围（写 see-now.json，重启生效）：关 / 固定句 / 简短正文 / 长文精炼
    # `full` 这个值保留是为了兼容旧配置；显示名 2026-12-03 从「全文」改成「精炼」，
    # 2026-12-06 定名「长文精炼」——「可指定朗读某轮发言全文」是点播能力，不进档位名。
    # `notify` 的显示名 2026-12-04 改成「固定句提示」：这一档现在装的是全部固定句，不只是新消息。
    # `reaction` 2026-12-06 去掉「陪看循环在跑才出声」的门槛，显示名定名「简短正文」。
    SPEAK_OPTIONS = (("off", "关"), ("notify", "固定句提示"),
                     ("reaction", "简短正文"),
                     ("full", "长文精炼"))
    SPEAK_LABELS = {"off": "关", "notify": "固定句提示",
                    "reaction": "简短正文",
                    "full": "长文精炼"}
    # 切换朗读范围时弹一条居中系统提示（2026-12-06 用户要）：README 太长，用户不会翻，
    # 「200 字边界」「能不能点播全文」这类信息必须在切的那一刻看得见。
    SPEAK_HINTS = {
        "off": "回复和 say 都不出声，只写进窗里",
        "notify": "只念「我发了新消息」这类固定句，不念正文",
        "reaction": "念回复正文；超过 200 字换成一句长文提醒",
        "full": "只念开头、判断和提问；想听全文说一句「把前面的话全部读出来」",
    }

    def _speak_short_label(self, val: str) -> str:
        """收起那一行的显示名：只留括号前那半截（2026-12-04）。

        收起行是右对齐的单行字，早先的长显示名（「精炼（可指定朗读某轮发言全文）」）会一路顶到
        左边的「朗读范围」，两个字都快贴上了；现在名字短了，这段逻辑留着防以后再变长。
        **从 `SPEAK_LABELS` 派生**、不手写第二份：改一处漏另一处，两处就开始漂。
        """
        label = self.SPEAK_LABELS.get(val, val)
        return label.split("（", 1)[0].strip() or label

    # 值 → 颜色：跟标题栏那颗感官点**用同一套**（FOCUS_LIVE / FOCUS_VISION /
    # FOCUS_AUDIO / FOCUS_OFF），这样窗上和设置页不会出现两种绿。
    MODE_COLORS = {"both": FOCUS_LIVE, "vision": FOCUS_VISION,
                   "audio": FOCUS_AUDIO, "none": FOCUS_OFF}

    # 横向分组（2026-11-30）：设置页改成两栏。单列 1442px 在 1080p 上放不下
    # （底部「检查 / 重启」会被顶出屏幕）；两栏各 456px、间距 16 → 卡片 928 宽、~830 高。
    # 列宽沿用原来单列的最窄档，文字宽度守卫（check-settings-card.py）不用重调。
    SETTINGS_COLW = 456
    SETTINGS_GAP = 16
    # 音量滑条的旋钮半径：2026-12-04 用户要「像绿框那样大」，12px 的圆点太小；36px 直径
    # 在 56px 的行高里上下各留 10px。轨道右端也按它留位，别让 100% 压到旋钮。
    SETTINGS_VOLUME_KNOB_R = 18
    # 右栏「开关」里的行；其余 SETTINGS_ROWS 归左栏「节奏与画质」（2026-11-30）。
    SETTINGS_SWITCH_KEYS = ("enabled", "onWindowClose", "collapsedBubble", "keepOnTop",
                            "pointer.enabled")

    SETTINGS_ROWS = (
        # key, 标题, 可选值, 显示名, 默认（None = 未写过，显示「默认」），可选的第 6 项 = 每档小字
        #
        # 头两项是**安全闸**（2026-11-25 档 B）：
        # - 「屏幕读取」是用户侧总开关：关掉后 watch / start / peek / region 一律硬拒，
        #   模型调不动它，只有这张卡片能打开（插件 1.5 秒内读到，**不用重启**）。
        # - 「关窗后」决定窗被关掉之后还听不听；四档的小字必须写清实际功能，
        #   「收工 / 隐身」这种短名单看不出区别。
        # - 「折叠气泡」是窗自己的显示开关（`_maybe_notify` 每条消息现读），不用重启；
        #   关掉只影响折叠时弹不弹预览，历史 / 收藏 / 朗读都不受影响。
        # - 「保持置顶」也是窗自己的开关（`_keep_on_top` 每 800ms 现读）：关掉后主窗
        #   就是普通窗口，别的窗口能压上来 —— 不想让它挡着时不必再折叠腾地方
        #   （2026-11-27 要的）。折叠条同样不再置顶。
        ("enabled", "屏幕读取", (True, False), {True: "开", False: "关"}, True,
         {True: "模型能看屏幕（watch / peek / region）",
          False: "关掉后一律拒绝；模型自己打不开，只有这里能开"}),
        ("onWindowClose", "关窗后", ("stop", "ears", "rise", "ghost"),
         {"stop": "收工", "ears": "留耳", "rise": "留耳·会回来", "ghost": "隐身"}, "stop",
         {"stop": "停画面、停听觉；之后不会自己开窗",
          "ears": "停画面、留听觉；有料只在会话里说",
          "rise": "停画面、留听觉；有料自己重开窗",
          "ghost": "窗收起，画面和听觉都继续"}),
        ("collapsedBubble", "折叠气泡", (True, False), {True: "开", False: "关"}, True,
         {True: "折叠时收到新消息，弹出预览气泡",
          False: "折叠时不弹；消息照常进历史 / 收藏"}),
        ("keepOnTop", "保持置顶", (True, False), {True: "开", False: "关"}, True,
         {True: "窗总在最前面，不会被别的窗口压住",
          False: "别的窗口可以盖住它（不必再折叠腾地方）"}),
        # 「指针」和「屏幕读取」同属用户侧安全闸：会往屏幕上画东西并阻塞一次调用，
        # 模型自己打不开，只能在这张卡上开（`write-guard` 第一条）。默认关，点开即生效
        # —— 宿主 `pointerEnabled()` 每次调用现读 see-now.json，不用重启。2026-11-30 要的。
        ("pointer.enabled", "指针", (True, False), {True: "开", False: "关"}, False,
         {True: "屏幕上画圈、等你点（「指给我看」）",
          False: "关掉后一律拒绝；模型自己打不开"}),
        ("defaultPace", "节奏", ("calm", "normal", "dense", "game-economic"),
         {"calm": "省", "normal": "常规", "dense": "密", "game-economic": "游戏"}, "normal"),
        ("quality", "清晰度", ("low", "standard", "high", "ultra"),
         {"low": "低", "standard": "标准", "high": "高", "ultra": "超高"}, None),
        ("packStretch", "排布容差", (0, 0.1, 0.2, 0.3),
         {0: "不裁", 0.1: "10%", 0.2: "20%", 0.3: "30%"}, 0),
    )

    # 「预设」n 选 1（2026-11-27 用户要求，跟上面的感官模式同一种交互）。
    # 值是**写哪一组配置**的名字，不是某个配置键：点一下会把 gameMode / text.enabled /
    # text.fps 一起改掉，所以不能用 SETTINGS_ROWS 那种「一个键一个值」的形态。
    PRESET_OPTIONS = (
        ("none", "无（默认）"),
        ("game", "游戏模式"),
        ("text", "读字幕模式"),
        ("off", "关读字幕"),
    )


    def _live_mode(self) -> str | None:
        """当前实际在用的模式（focus.json）。读不到 / 过期就当没有。"""
        try:
            d = json.loads((cache_dir() / "focus.json").read_text(encoding="utf-8-sig"))
        except Exception:
            return None
        at = int(d.get("at") or 0)
        if at and (time.time() * 1000 - at) > 8000:
            return None
        v, a = bool(d.get("vision")), bool(d.get("audio"))
        if v and a:
            return "both"
        if v:
            return "vision"
        if a:
            return "audio"
        return "none"

    def _settings_path(self) -> Path:
        return cache_dir().parent / "see-now.json"

    def _settings_read(self) -> dict:
        try:
            raw = self._settings_path().read_text(encoding="utf-8-sig")
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _settings_cached(self) -> dict:
        """`see-now.json` 的 mtime 缓存：看门狗每 800ms 要问一次 keepOnTop。

        文件没变就不重解析（和 `_sync_visible` 同一套路）；手改配置也能在下一次
        stat 变化时被看到。设置页点的那一刻不依赖它 —— `_settings_cycle` 直接
        调 `_apply_topmost()` 立即生效。
        """
        try:
            st = self._settings_path().stat()
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if key is not None and key == getattr(self, "_settings_stamp", None):
            return getattr(self, "_settings_snapshot", {})
        self._settings_stamp = key
        self._settings_snapshot = self._settings_read()
        return self._settings_snapshot

    def _settings_write(self, key: str, value) -> None:
        data = self._settings_read()
        # 支持 "text.enabled" 这种点路径：读字幕开关存在 `text` 段里（宿主按
        # `t.text.enabled` 轮询，改完 1.5 秒生效），不能只写顶层键。
        parts = key.split(".")
        node = data
        for p in parts[:-1]:
            nxt = node.get(p)
            if not isinstance(nxt, dict):
                nxt = {}
                node[p] = nxt
            node = nxt
        node[parts[-1]] = value
        try:
            p = self._settings_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            # 2026-11-27：`os.replace` 在 Windows 上撞见「目标正被读 / 被扫」会抛
            # PermissionError —— 宿主的 1.5 秒轮询、杀毒扫描、重启时两个窗进程都碰到过
            # （`see-now-window.log` 里实测漏过一次写）。重试两次就够，别把 UI 线程拖长。
            for i in range(3):
                try:
                    os.replace(tmp, p)
                    break
                except PermissionError:
                    if i == 2:
                        raise
                    time.sleep(0.03)
        except Exception as exc:
            print("settings write failed:", repr(exc), flush=True)

    def _settings_value(self, row, data: dict):
        # 第 6 项（每档小字）只在画的时候用，取值只看前五项
        key, _label, options, _names, default = row[:5]
        # 支持 "pointer.enabled" 这种点路径：写盘那边一直支持（`_settings_write`），
        # 读这边以前只认平铺键 —— 带点的行会永远显示默认值，点了才在内存里翻面，
        # 重开卡片又变回去（2026-11-30 加「指针」行时补的）。
        cur = data
        for part in key.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                break
        if cur is None:
            cur = default
        return cur if cur in options else default

    def _settings_volume(self, data: dict) -> int:
        """当前音量（0–100）。存在 `see-now.json` 的 `volume`：TTS 和窗播 wav 都按它。"""
        try:
            v = int(round(float(data.get("volume", 100))))
        except (TypeError, ValueError):
            v = 100
        return max(0, min(100, v))

    def _settings_volume_at(self, x: int, row: dict) -> int:
        """把画布 x 换算成 0–100；轨道外的坐标夹到两端。"""
        tx0, tx1 = row.get("track") or (0, 1)
        span = max(1, tx1 - tx0)
        return int(round(max(0.0, min(1.0, (x - tx0) / span)) * 100))

    def _settings_volume_paint(self, v: int, row: dict) -> None:
        """只改滑条那几件 item，不重画整张卡（拖动时每次重画会闪）。"""
        st = self._settings
        if not st:
            return
        c = st["canvas"]
        tx0, tx1 = row.get("track") or (0, 0)
        cy = row.get("cy") or 0
        kr = row.get("knob_r") or self.SETTINGS_VOLUME_KNOB_R
        kx = tx0 + (tx1 - tx0) * v / 100.0
        try:
            c.coords("volumefill", tx0, cy, kx, cy)
            c.coords("volumeknob", kx - kr, cy - kr, kx + kr, cy + kr)
            c.itemconfigure("volumevalue", text=f"{v}%",
                            fill=("#8fd3ff" if v > 0 else "#77859a"))
        except Exception:
            pass

    def _settings_offset_saved(self):
        """上次拖到的卡片位置，记的是**相对悬浮窗左上角的偏移**（跨打开记着；坏值当没记过）。

        2026-11-27 定的口径：要保留的是**设置页相对悬浮窗**的位置，不是屏幕上的绝对坐标 ——
        悬浮窗挪到别的显示器，卡片跟着保持同一个相对位置，而不是留在原地。

        只认两个整数、不做范围判断 —— 范围交给 `_settings_paint`：它拿到**当次**的
        卡片尺寸后再夹一遍，那时才知道高度（展开声音 / 朗读范围会变高），多显示器也才准。
        """
        v = self._settings_read().get("settingsCardOffset")
        if isinstance(v, (list, tuple)) and len(v) == 2:
            try:
                return (int(v[0]), int(v[1]))
            except Exception:
                return None
        return None

    def _settings_clamp_pos(self, x, y, cw: int, ch: int) -> tuple:
        """把卡片左上角夹进虚拟桌面（多显示器取总范围）。

        顶 / 左边优先；右边、底边放不下就往回挪。卡片高度会变（展开声音 / 朗读范围），
        所以夹取按**这一次**的尺寸算。算术在 `window_math.clamp_into`（同一份夹取
        对话框也在用，边距不同），这里只把窗口边界递进去。
        """
        return clamp_into(x, y, cw, ch, (self._vx, self._vy, self._vw, self._vh), margin=4)

    def _open_settings(self) -> None:
        # 开卡前先把主窗坐标校准成真实 rect，再把 Tk 记的坐标也校准过去：
        # 拖动刚结束时 Tk 的 `winfo` 可能还是拖动前的位置，建 Toplevel 会把它拉回去。
        self._sync_pos_real()
        try:
            self._set_tk_pos(self._x, self._y)
        except Exception:
            pass
        self._close_settings()
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        # 圆角是**抠出来**的，不是画出来的：窗口底色和 Canvas 底色都用 KEY，面板外的 KEY
        # 像素透明（像主窗 / 回顾窗那样）。不抠的话，卡片压在别的窗口上时四角是两块黑方块
        # —— 2026-11-30 用户报的「丢失圆角」。KEY 是 #010203，和按钮的 #000000 不冲突。
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except Exception:
            pass
        # 卡片是主窗的 owned window，且**跟随「保持置顶」**：关掉置顶时它也能被别的应用
        # 盖住（2026-11-27 反馈：设置页也要受保持置顶控制）；owner 关系保证它仍排在
        # 自己的主窗上面。细节见 `_dialogs_topmost`。
        self._dialogs_topmost(win)
        c = tk.Canvas(win, bg=KEY, highlightthickness=0, bd=0, width=10, height=10)
        c.pack()
        # `pos`：拖动后的卡片左上角。**必须跨重画记着** —— 改选项 / 展开菜单都会重画，
        # 以前每画一次就按主窗位置重算，用户拖走了也照样弹回去（2026-11-27 用户报的）。
        # 2026-11-27 再补一步：**跨打开**也记着 —— 存的是 `settingsCardOffset`（相对悬浮窗
        # 左上角的偏移，不是屏幕绝对坐标：窗挪了卡跟着走），松手时写、这里读回来。
        self._settings = {"win": win, "canvas": c, "cw": 0, "ch": 0, "head": 68,
                          "pos": None, "off": self._settings_offset_saved(),
                          "rows": [], "hits": [], "mode": None, "drag": None,
                          "moved": False,
                          "bind_rect_abs": None}
        self._settings_bind_active = False   # 新开一张卡：输入框未点中（边框暗、无光标）
        # **只绑 canvas**：canvas 与 Toplevel 同绑 <Button-1> 会一次点击跑两遍，
        # 一格跳两档（2026-11-19 实报）。拖动另绑 Motion。
        c.bind("<Button-1>", self._settings_click)
        for w in (c, win):
            w.bind("<B1-Motion>", self._settings_drag)
            w.bind("<ButtonRelease-1>", self._settings_drag_end)
        win.bind("<Escape>", lambda _e: self._close_settings())
        # 「关联变更」输入框（2026-12-06 从标题栏上方那行搬进来）：卡片每次打开重建一次
        self._ensure_settings_bind_entry()
        self._settings_bind_prefill()
        self._settings_paint()
        # 光标闪烁：代次每开一张 +1，旧链醒来会对不上代次自己断掉
        self._settings_gen = getattr(self, "_settings_gen", 0) + 1
        self._settings_caret_on = True
        try:
            win.after(self.SETTINGS_CARET_MS, lambda: self._settings_caret_tick(self._settings_gen))
        except Exception:
            pass
        # 调试入口（和 DSH_SEE_SETTINGS_OPEN 配套）：开卡即"点中"输入框，
        # 用来验光标和白色边框 —— 注入的鼠标点不进来，只能这样。
        if os.environ.get("DSH_SEE_SETTINGS_FOCUS") == "1":
            self._settings_bind_focus()

    def _settings_paint(self) -> None:
        """按当前状态重画卡片内容。

        **复用同一个 Toplevel**：以前展开/收起是"关掉再开一张"，用户能看到整页闪一次
        （2026-11-19 实报）。现在只 resize + 清 canvas 重画，窗口本身不动。
        """
        st = self._settings
        if not st:
            return
        win, c = st["win"], st["canvas"]
        data = self._settings_read()
        # 选中项要跟**当前实际在用的**一致：focus.json 是宿主每秒写一次的真相，
        # 配置里的 mode 只是"下次启动用什么"（2026-11-19 用户要求）。
        mode_now = self._live_mode() or data.get("mode", "both")
        if mode_now not in self.MODE_COLORS:
            mode_now = "both"
        # 左栏「看」：关联变更 / 感官模式 / 预设 / 声音 / 朗读 / 节奏与画质
        # 2026-12-06：卡片最上面加「关联变更」（输入框 + 确定变更）。它原来是标题栏上方
        # 单独一行（点标题栏那颗按钮展开），用户要求并进卡片、放在感官模式上方。
        left = [{"kind": "header", "text": "关联变更（主窗的话投给它）", "h": 36},
                {"kind": "bindrow", "h": 56},
                {"kind": "sep", "h": 8},
                {"kind": "header", "text": "点击选项即可变更当前感官模式", "h": 40}]
        # 标题下面那句：切档会用声音报一遍当前模式（2026-12-04 要求）。
        # **一句断成两行**：卡片是自绘 Canvas，提示行不折行、不省略，这一句排成单行
        # 要 720px，而栏内可用宽度只有 414px —— 断在「每次 / 感官模式」之间。
        left.append({"kind": "hint", "text": "（若朗读范围不是【关】的状态，每次", "h": 24})
        left.append({"kind": "hint", "text": "感官模式变更后都会语音提示当前模式。）", "h": 24})
        for val, label in self.MODE_OPTIONS:
            left.append({"kind": "mode", "value": val, "label": label, "h": 48})
        # 这句只约束下面三项（模式是即时生效的，见标题行）—— 2026-11-19 用户要求
        # 预设（游戏 / 读字幕）：跟上面的感官模式一样是 **n 选 1**，选一个就把对应的
        # 一组配置写下去（2026-11-27 用户要求：不要开/关两态）。
        _text = data.get("text") if isinstance(data.get("text"), dict) else {}
        try:
            _fps = int(_text.get("fps")) if _text.get("fps") is not None else 1
        except Exception:
            _fps = 1
        if bool(data.get("gameMode")):
            preset_now = "game"
        elif _text.get("enabled") is False:
            preset_now = "off"
        elif _fps >= 2:
            preset_now = "text"
        else:
            preset_now = "none"
        left.append({"kind": "sep", "h": 8})
        # 小标题：这两栏都是「预设开关」，不属于感官模式（2026-11-27 用户要求）
        left.append({"kind": "hint", "text": "点击以下选项即可变更对应预设配置", "h": 24})
        for _val, _label in self.PRESET_OPTIONS:
            left.append({"kind": "preset", "value": _val, "label": _label,
                         "sel": _val == preset_now, "h": 48})
        left.append({"kind": "sep", "h": 8})
        left.append({"kind": "header", "text": "节奏与画质（重启 DSH 后生效）", "h": 40})
        # 右栏「开关 / 声音 / 维护」：五个即时开关 + 声音与朗读 + 检查 / 重启
        right = [{"kind": "header", "text": "开关（即时生效）", "h": 40}]
        for row in self.SETTINGS_ROWS:
            # 带小字的行高 68（标题上层、说明下层）；两行文字只能这么排，Tk 没有 tooltip
            has_hint = len(row) > 5 and bool(row[5])
            item = {"kind": "setting", "row": row,
                    "value": self._settings_value(row, data),
                    "h": 68 if has_hint else 56}
            (right if row[0] in self.SETTINGS_SWITCH_KEYS else left).append(item)
        right.append({"kind": "sep", "h": 8})
        right.append({"kind": "header", "text": "声音与朗读", "h": 40})
        # 声音是即时项（voice.json 热读），收起时只占一行、点开才把三档摊在它下面
        # （2026-11-19 用户要"小展开列表"）
        _vmode, _vadapter = self._voice_mode()
        right.append({"kind": "voice", "value": _vmode,
                      "open": bool(getattr(self, "_voice_menu", False)), "h": 56})
        if getattr(self, "_voice_menu", False):
            for _val, _label in self._voice_options():
                right.append({"kind": "voiceopt", "value": _val, "label": _label, "h": 44})
        # 朗读范围：同样是收起一行、点开才摊开（2026-11-20 用户要求）
        _scope = str(data.get("speakScope") or "off")
        if _scope not in self.SPEAK_LABELS:
            _scope = "off"
        right.append({"kind": "scope", "value": _scope,
                      "open": bool(getattr(self, "_scope_menu", False)), "h": 56})
        if getattr(self, "_scope_menu", False):
            for _val, _label in self.SPEAK_OPTIONS:
                right.append({"kind": "scopeopt", "value": _val, "label": _label, "h": 44})
        # 音量（0–100，写 see-now.json，热读）：TTS 与两条窗播 wav 都按它；拖动只改画布，
        # 松手才落盘 —— 免得每一次 Motion 都重写整份配置。
        right.append({"kind": "volume", "value": self._settings_volume(data), "h": 56})
        right.append({"kind": "sep", "h": 8})
        # 「检查当前选项是否生效」：点了给宿主一个时间戳，结果由宿主落成居中气泡
        right.append({"kind": "header", "text": "维护", "h": 40})
        right.append({"kind": "checkbtn", "text": "检查当前选项是否生效", "h": 64})
        # 重启 DSH（2026-11-27，`0.1.1-more.39`）：改完插件必须让宿主重新组合，
        # 而这件事只能由一个**不在 DSH 进程树里**的进程做 —— 就是这颗窗（detached 起的）。
        # 细节在 `host_restart.py`；这里只放一个入口，点击后由后台线程跑完整条链路。
        right.append({"kind": "hint", "text": "改完插件：点下面重启 DSH", "h": 24})
        _rphase = self._restart_phase()
        if _rphase in ("queued", "waiting-idle"):
            right.append({"kind": "restartbtn", "text": "取消重启排队", "mode": "cancel", "h": 64})
        elif _rphase in ("requested", "killing", "launched"):
            right.append({"kind": "restartbtn", "text": "重启进行中", "mode": "busy", "h": 64})
        else:
            right.append({"kind": "restartbtn", "text": "重启 DSH", "h": 64})
        # 2026-12-06 指路：状态页在 DSH 设置里，这一行是**唯一的反向入口**（不做按钮：
        # 桌面端是 Electron，`start http://…` 可能开成浏览器）。改这句要同步
        # `client.js` 的「在悬浮窗里」清单，`test/settings-refs.test.mjs` 守两边。
        right.append({"kind": "hint", "text": "状态与依赖：DSH 设置 → See Now More", "h": 24})
        for _r in left:
            _r["col"] = 0
        for _r in right:
            _r["col"] = 1
        cols = (left, right)
        rows = left + right
        head, hint_h = 68, 18
        colw, gap = self.SETTINGS_COLW, self.SETTINGS_GAP
        cw = 2 * colw + gap
        # 屏幕比卡还窄（很小的副屏 / 竖屏）时按屏收；收窄时列宽跟着缩
        maxw = max(560, int(getattr(self, "_vw", 0) or 3840) - 8)
        if cw > maxw:
            cw = maxw
            colw = max(300, (cw - gap) // 2)
        ch = head + max(sum(r["h"] for r in col) for col in cols) + hint_h
        # 位置：拖过就用拖到的位置，**重画不能再算回默认位置**。没拖过才用默认
        # （主窗中间偏上）；两种都夹进虚拟桌面，高度变了也不会把卡底顶到屏幕外。
        # `off` 是**相对悬浮窗**的偏移（跨打开记着的那个）：按主窗当前位置还原，
        # 于是窗挪到别的显示器时，卡跟着保持同一个相对位置。
        pos = st.get("pos")
        off = st.get("off")
        if pos:
            x, y = self._settings_clamp_pos(pos[0], pos[1], cw, ch)
        elif off:
            x, y = self._settings_clamp_pos(self._x + off[0], self._y + off[1], cw, ch)
        else:
            x, y = self._settings_clamp_pos(
                self._x + (self._geo.width - cw) // 2, self._y + 80, cw, ch)
        try:
            win.geometry(f"{cw}x{ch}+{x}+{y}")
            c.configure(width=cw, height=ch)
        except Exception:
            pass
        st["pos"] = (x, y)
        st["ch"] = ch
        # 位置也打出来：验排版的脚本要按这个坐标裁图（2026-11-30 加）
        if os.environ.get("DSH_SEE_SET_DEBUG") == "1":
            print(f"[settings] size {cw}x{ch} at {x},{y} rows={len(rows)}"
                  f" geo={self._geo.width}x{self._geo.height}", flush=True)
        c.delete("all")
        try:
            c.create_polygon(self._rounded_points(0, 0, cw, ch, 16, 10),
                             fill="#0c1118", outline="#3a4759", width=1, smooth=True)
            c.create_line(22, head, cw - 22, head, fill="#1e2836")
        except Exception:
            c.configure(bg="#0c1118")
        f10 = self.fonts.get(10)
        f11 = self.fonts.get(11)
        f11b = self.fonts.get(11, True)
        f12b = self.fonts.get(12, True)
        f16b = self.fonts.get(16, True)
        c.create_text(24, head // 2 - 2, text="本插件设置", anchor="w",
                      fill="#f4f9ff", font=f16b)
        # 关闭按钮：18 号粗体（2026-11-19 用户要求「大一点」）
        c.create_text(cw - 26, head // 2 - 3, text="✕", anchor="e",
                      fill="#c3d0e2", font=self.fonts.get(18, True))
        # 两栏画法（2026-11-30）：每行仍按**列宽**坐标画（右对齐用 colw），画完整行再整行
        # 平移到它那一栏的 x0。这样 300 行自绘代码一行没改，只是坐标系从「卡片」换成「列」；
        # 命中区跟着记下 x 范围（原来只有 y，两栏会串）。
        hits = []
        card_w = cw
        cw = colw
        x_of = (0, colw + gap)
        yy = {0: head, 1: head}
        pending = None           # (x0, 本行新建的 items)：下一行开始前平移
        for idx, r in enumerate(rows):
            ci = r["col"]
            x0 = x_of[ci]
            if pending is not None:
                for item in pending[1]:
                    c.move(item, pending[0], 0)
                pending = None
            before = set(c.find_all())
            y0 = yy[ci]
            y1 = y0 + r["h"]
            yy[ci] = y1
            kind = r["kind"]
            if kind == "header":
                # 小标题要和「说明文字」分开（2026-11-30 报：和选项下面的小字差不多）：
                # 12 号加粗 + 冷蓝，比设置标题（11 常规、近白）和 hint（10 灰）都显眼一档。
                c.create_text(28, (y0 + y1) // 2, text=r["text"], anchor="w",
                              fill="#9dc1e8", font=f12b)
                pending = (x0, set(c.find_all()) - before)
                continue
            if kind == "sep":
                c.create_line(22, (y0 + y1) // 2, cw - 22, (y0 + y1) // 2, fill="#1b2431")
                pending = (x0, set(c.find_all()) - before)
                continue
            if kind == "hint":
                c.create_text(28, (y0 + y1) // 2, text=r["text"], anchor="w",
                              fill="#8fa0b6", font=f10)
                pending = (x0, set(c.find_all()) - before)
                continue
            hits.append((x0, x0 + colw, y0, y1, r))
            if kind == "bindrow":
                # 输入框（左）＋【确定变更】（右）——**按主输入框的样式来**（2026-12-06 口径：
                # "跟悬浮窗输入框统一一下，现在有点粗糙"）：同字号 11、同留白 18、
                # 同占位色 #8e9db2、聚焦时画那颗 2px 闪烁光标。
                iy0, iy1 = y0 + 5, y1 - 5
                inp = (24, iy0, cw - 152, iy1)
                ok = (cw - 138, iy0, cw - 16, iy1)
                r["input"], r["ok"] = inp, ok
                st["bind_rect_abs"] = (x0 + inp[0], inp[1], x0 + inp[2], inp[3])
                c.create_polygon(self._rounded_points(inp[0], iy0, inp[2], iy1, 23, 12),
                                 fill="#060708",
                                 outline=("#ffffff" if getattr(self, "_settings_bind_active", False)
                                          else "#3a4759"),
                                 smooth=True, tags=("settbindbox",))
                c.create_polygon(self._rounded_points(ok[0], iy0, ok[2], iy1, 23, 12),
                                 fill="#000000", outline="#ffffff", smooth=True)
                c.create_text((ok[0] + ok[2]) // 2, (iy0 + iy1) // 2, text="确定变更",
                              anchor="center", fill="#ffffff", font=f12b)
                self._settings_bind_text(inp, f11)
                self._settings_bind_caret(c, inp)
                _be = getattr(self, "_settings_bind_entry", None)
                if _be is not None:
                    # 只有 2×2 是"看不见的输入焦点"，字由 `_settings_bind_text` 画
                    c.create_window(inp[0] + 18, (iy0 + iy1) // 2,
                                    window=_be, anchor="w",
                                    width=2, height=2)
            elif kind == "mode":
                sel = r["value"] == mode_now
                c.create_rectangle(16, y0 + 2, cw - 16, y1 - 2,
                                   fill=("#16202c" if sel else ""), outline="",
                                   tags=(f"modeband_{r['value']}",))
                # 左边那条 4px 色条：选中才有颜色，切换时只改 fill（每行都建，别按需建，
                # 否则换选后旧条留在原地、新行没有条）
                c.create_rectangle(16, y0 + 3, 20, y1 - 3,
                                   fill=(self.MODE_COLORS[r["value"]] if sel else ""),
                                   outline="", tags=(f"modebar_{r['value']}",))
                c.create_text(36, (y0 + y1) // 2, text=r["label"], anchor="w",
                              fill=(self.MODE_COLORS[r["value"]] if sel else "#b9c6d6"),
                              font=(f11b if sel else f11),
                              tags=(f"modelabel_{r['value']}",))
                c.create_text(cw - 30, (y0 + y1) // 2, text=("✓" if sel else ""),
                              anchor="e", fill=self.MODE_COLORS[r["value"]],
                              font=f11b, tags=(f"modecheck_{r['value']}",))
            elif kind == "voice":
                vm = r["value"]
                c.create_text(36, (y0 + y1) // 2, text="声音", anchor="w",
                              fill="#dfe9f6", font=f11,
                              tags=("voicerow",))
                c.create_text(cw - 46, (y0 + y1) // 2,
                              text=self.VOICE_LABELS.get(vm, vm), anchor="e",
                              fill=("#8fd3ff" if vm != "off" else "#77859a"),
                              font=f11b, tags=("voicerow",))
                c.create_text(cw - 26, (y0 + y1) // 2,
                              text=("▴" if r.get("open") else "▾"), anchor="e",
                              fill="#8fa0b6", font=f10, tags=("voicerow",))
            elif kind == "scope":
                sv = r["value"]
                c.create_text(36, (y0 + y1) // 2, text="朗读范围", anchor="w",
                              fill="#dfe9f6", font=f11, tags=("scoperow",))
                c.create_text(cw - 46, (y0 + y1) // 2,
                              text=self._speak_short_label(sv), anchor="e",
                              fill=("#8fd3ff" if sv != "off" else "#77859a"),
                              font=f11b, tags=("scoperow",))
                c.create_text(cw - 26, (y0 + y1) // 2,
                              text=("▴" if r.get("open") else "▾"), anchor="e",
                              fill="#8fa0b6", font=f10, tags=("scoperow",))
            elif kind == "scopeopt":
                v = r["value"]
                sel = r["value"] == _scope
                c.create_rectangle(16, y0 + 2, cw - 16, y1 - 2,
                                   fill=("#16202c" if sel else ""), outline="",
                                   tags=(f"scopeband_{v}",))
                c.create_rectangle(16, y0 + 3, 20, y1 - 3,
                                   fill=("#8fd3ff" if sel else ""), outline="",
                                   tags=(f"scopebar_{v}",))
                c.create_text(36, (y0 + y1) // 2, text=r["label"], anchor="w",
                              fill=("#8fd3ff" if sel else "#b9c6d6"),
                              font=(f11b if sel else f11), tags=(f"scopelabel_{v}",))
                c.create_text(cw - 30, (y0 + y1) // 2, text=("✓" if sel else ""),
                              anchor="e", fill="#8fd3ff", font=f11b,
                              tags=(f"scopecheck_{v}",))
            elif kind == "volume":
                v = max(0, min(100, int(r.get("value") or 0)))
                cy = (y0 + y1) // 2
                r["cy"] = cy
                # 轨道右端给百分比留出「三位数宽 + 旋钮半径 + 间距」：150% DPI 下 100%
                # 会顶到旋钮上（2026-12-04 实报）。按字体量，不写死像素。
                kr = self.SETTINGS_VOLUME_KNOB_R
                tx0 = 120
                tx1 = max(tx0 + 80, cw - 30 - f11b.measure("100%") - (kr + 12))
                # 命中 / 拖动都用**画布绝对坐标**：这一行最后会被 pending 整体右移 x0。
                r["track"] = (x0 + tx0, x0 + tx1)
                r["knob_r"] = kr
                kx = tx0 + (tx1 - tx0) * v / 100.0
                c.create_text(36, cy, text="音量", anchor="w", fill="#dfe9f6",
                              font=f11, tags=("volumerow", "volumelabel"))
                c.create_line(tx0, cy, tx1, cy, fill="#2a3a4f", width=4,
                              capstyle="round", tags=("volumerow", "volumetrack"))
                c.create_line(tx0, cy, kx, cy, fill="#8fd3ff", width=4,
                              capstyle="round", tags=("volumerow", "volumefill"))
                c.create_oval(kx - kr, cy - kr, kx + kr, cy + kr, fill="#8fd3ff",
                              outline="#0c1118", width=1, tags=("volumerow", "volumeknob"))
                c.create_text(cw - 30, cy, text=f"{v}%", anchor="e",
                              fill=("#8fd3ff" if v > 0 else "#77859a"),
                              font=f11b, tags=("volumerow", "volumevalue"))
            elif kind == "voiceopt":
                sel = r["value"] == _vmode
                v = r["value"]
                c.create_rectangle(16, y0 + 2, cw - 16, y1 - 2,
                                   fill=("#16202c" if sel else ""), outline="",
                                   tags=(f"voiceband_{v}",))
                c.create_rectangle(16, y0 + 3, 20, y1 - 3,
                                   fill=("#8fd3ff" if sel else ""), outline="",
                                   tags=(f"voicebar_{v}",))
                c.create_text(36, (y0 + y1) // 2, text=r["label"], anchor="w",
                              fill=("#8fd3ff" if sel else "#b9c6d6"),
                              font=(f11b if sel else f11),
                              tags=(f"voicelabel_{v}",))
                c.create_text(cw - 30, (y0 + y1) // 2, text=("✓" if sel else ""),
                              anchor="e", fill="#8fd3ff", font=f11b,
                              tags=(f"voicecheck_{v}",))
            elif kind == "gmode":
                on = bool(r["on"])
                c.create_text(36, (y0 + y1) // 2, text="游戏模式", anchor="w",
                              fill=("#f4f9ff" if on else "#b9c6d6"),
                              font=(f11b if on else f11), tags=("gmodelabel",))
                c.create_text(cw - 30, (y0 + y1) // 2, text=("开" if on else "关"),
                              anchor="e", fill=(self.MODE_COLORS["both"] if on else "#8e9db2"),
                              font=f11b, tags=("gmodeval",))
            elif kind == "preset":
                sel = bool(r["sel"])
                c.create_rectangle(16, y0 + 2, cw - 16, y1 - 2,
                                   fill=("#16202c" if sel else ""), outline="")
                c.create_rectangle(16, y0 + 3, 20, y1 - 3,
                                   fill=(self.MODE_COLORS["both"] if sel else ""), outline="")
                c.create_text(36, (y0 + y1) // 2, text=r["label"], anchor="w",
                              fill=(self.MODE_COLORS["both"] if sel else "#b9c6d6"),
                              font=(f11b if sel else f11))
                c.create_text(cw - 30, (y0 + y1) // 2, text=("✓" if sel else ""),
                              anchor="e", fill=self.MODE_COLORS["both"], font=f11b)
            elif kind == "textmode":
                on = bool(r["on"])
                c.create_text(36, (y0 + y1) // 2, text="读字幕模式", anchor="w",
                              fill=("#f4f9ff" if on else "#b9c6d6"),
                              font=(f11b if on else f11), tags=("textmodelabel",))
                c.create_text(cw - 30, (y0 + y1) // 2, text=("开" if on else "关"),
                              anchor="e", fill=(self.MODE_COLORS["both"] if on else "#8e9db2"),
                              font=f11b, tags=("textmodeval",))
            elif kind == "checkbtn":
                bh = 40
                by0 = (y0 + y1) // 2 - bh // 2
                bw = min(cw - 48, 260)
                bx0 = (cw - bw) // 2
                c.create_polygon(
                    self._rounded_points(bx0, by0, bx0 + bw, by0 + bh, 14, 8),
                    fill="#000000", outline="#ffffff", smooth=True,
                    tags=("checkbtn", "checkbtnbg"))
                c.create_text(cw // 2, (y0 + y1) // 2, text=r["text"], anchor="center",
                              fill="#ffffff", font=f11b, tags=("checkbtn", "checkbtnlabel"))
            elif kind == "restartbtn":
                mode = r.get("mode")
                if mode in ("cancel", "busy"):
                    # 排队中只留一行灰字：不再画那颗"会关掉 DSH"的暖色按钮，
                    # 但点击区还在（命中按行 y，不靠 item）。
                    c.create_text(cw // 2, (y0 + y1) // 2, text=r["text"], anchor="center",
                                  fill=("#7a8699" if mode == "cancel" else "#5b6678"),
                                  font=f11b, tags=("restartbtn", "restartbtnlabel"))
                else:
                    # 和「检查」同一套尺寸，但描边用暖色：这颗会关掉整个 DSH，不能和普通按钮长得一样
                    bh = 40
                    by0 = (y0 + y1) // 2 - bh // 2
                    bw = min(cw - 48, 260)
                    bx0 = (cw - bw) // 2
                    c.create_polygon(
                        self._rounded_points(bx0, by0, bx0 + bw, by0 + bh, 14, 8),
                        fill="#000000", outline="#b9873f", smooth=True,
                        tags=("restartbtn", "restartbtnbg"))
                    c.create_text(cw // 2, (y0 + y1) // 2, text=r["text"], anchor="center",
                                  fill="#e8c07a", font=f11b, tags=("restartbtn", "restartbtnlabel"))
            elif kind == "setting":
                _key, label, _options, names, _default = r["row"][:5]
                hints = r["row"][5] if len(r["row"]) > 5 else None
                if hints:
                    # 标题在上、小字在下（行高 68）。小字必须写实际功能 ——
                    # 「收工 / 隐身」这种短名单用户看不出区别。
                    c.create_text(34, y0 + 24, text=label, anchor="w",
                                  fill="#dfe9f6", font=f11)
                    c.create_text(34, y1 - 20, text=hints.get(r["value"], ""), anchor="w",
                                  fill="#8fa0b6", font=f10)
                    c.create_text(cw - 30, y0 + 24,
                                  text=names.get(r["value"], "默认"), anchor="e",
                                  fill=("#8fd3ff" if r["value"] is not None else "#77859a"),
                                  font=f11b, tags=(f"setval_{_key}",))
                else:
                    c.create_text(34, (y0 + y1) // 2, text=label, anchor="w",
                                  fill="#dfe9f6", font=f11)
                    c.create_text(cw - 30, (y0 + y1) // 2,
                                  text=names.get(r["value"], "默认"), anchor="e",
                                  fill=("#8fd3ff" if r["value"] is not None else "#77859a"),
                                  font=f11b, tags=(f"setval_{_key}",))
            pending = (x0, set(c.find_all()) - before)
        if pending is not None:
            for item in pending[1]:
                c.move(item, pending[0], 0)
        cw = card_w

        st["cw"], st["head"] = cw, head
        st["rows"], st["hits"], st["mode"] = rows, hits, mode_now
        # 胶囊衬底跟着"展开态"走（跟「收藏/历史」一致，2026-11-19 用户要求）
        try:
            self.canvas.itemconfigure("setbtnbg", fill="#17324f")
        except Exception:
            pass
        try:
            win.update_idletasks()
            win.lift()
        except Exception:
            pass

    def _settings_click(self, e) -> None:
        st = self._settings
        if os.environ.get("DSH_SEE_SET_DEBUG") == "1":
            print(f"[settings] click {e.x},{e.y} have={bool(st)}"
                  + (f" hits={[(r.get('kind'), r.get('value')) for *_box, r in st['hits']]}" if st else ""),
                  flush=True)
        if not st:
            return
        # 2026-12-06 口径：**只有真点到输入框才算聚焦**。点卡片别处 = 输入框失活
        # （边框回暗、光标停、占位回来）。放在最前面：拖标题、点选项都算"别处"。
        if getattr(self, "_settings_bind_active", False):
            _on_input = False
            for _hx0, _hx1, _hy0, _hy1, _r in st["hits"]:
                if _r.get("kind") == "bindrow":
                    _ix0, _iy0, _ix1, _iy1 = _r.get("input") or (0, 0, 0, 0)
                    _on_input = (_hx0 + _ix0 <= e.x <= _hx0 + _ix1 and _iy0 <= e.y <= _iy1)
                    break
            if not _on_input:
                self._settings_bind_blur()
        if e.y < st["head"]:
            if e.x >= st["cw"] - 64:
                self._close_settings()
                return
            # 标题栏按下 = 准备拖动（记录指针在窗内的偏移）
            try:
                st["drag"] = (e.x_root - st["win"].winfo_rootx(),
                              e.y_root - st["win"].winfo_rooty())
            except Exception:
                st["drag"] = None
            return
        for x0, x1, y0, y1, r in st["hits"]:
            if not (y0 <= e.y <= y1 and x0 <= e.x <= x1):
                continue
            if r["kind"] == "bindrow":
                # 行内矩形是**列坐标**，换算成卡片坐标要加列起点 x0（两栏时左栏才是 0）
                ox0, oy0, ox1, oy1 = r.get("ok") or (0, 0, 0, 0)
                ix0, iy0, ix1, iy1 = r.get("input") or (0, 0, 0, 0)
                if x0 + ox0 <= e.x <= x0 + ox1 and oy0 <= e.y <= oy1:
                    self._confirm_bind()
                elif x0 + ix0 <= e.x <= x0 + ix1 and iy0 <= e.y <= iy1:
                    self._focus_settings_bind()
                return
            if r["kind"] == "mode":
                self._settings_pick_mode(r["value"])
            elif r["kind"] == "gmode":
                self._settings_toggle_game(r)
            elif r["kind"] == "preset":
                self._settings_pick_preset(r["value"])
            elif r["kind"] == "textmode":
                self._settings_toggle_text(r)
            elif r["kind"] == "voice":
                self._voice_menu = not bool(getattr(self, "_voice_menu", False))
                self._settings_rebuild()
            elif r["kind"] == "voiceopt":
                self._settings_pick_voice(r["value"])
            elif r["kind"] == "scope":
                self._scope_menu = not bool(getattr(self, "_scope_menu", False))
                self._settings_rebuild()
            elif r["kind"] == "scopeopt":
                if not r.get("disabled"):
                    self._settings_pick_scope(r["value"])
            elif r["kind"] == "volume":
                tx0, tx1 = r.get("track") or (0, 0)
                kr = r.get("knob_r") or 6
                if tx0 - kr <= e.x <= tx1 + kr:
                    st["vol_drag"] = True
                    v = self._settings_volume_at(e.x, r)
                    r["value"] = v
                    st["volume"] = v
                    self._settings_volume_paint(v, r)
            elif r["kind"] == "checkbtn":
                self._settings_check()
            elif r["kind"] == "restartbtn":
                mode = r.get("mode")
                if mode == "cancel":
                    self._settings_cancel_restart()
                elif mode == "busy":
                    append_notice("重启 DSH：已经在进行中，不能取消")
                else:
                    self._settings_restart_dsh()
            elif r["kind"] == "setting":
                self._settings_cycle(r)
            return

    def _settings_pick_mode(self, value: str) -> None:
        st = self._settings
        if os.environ.get("DSH_SEE_SET_DEBUG") == "1":
            print(f"[settings] pick? {value} cur={st and st.get('mode')}", flush=True)
        if not st:
            return
        # **同一个值也要写一次**：宿主靠 modeAt 判断"用户又点了一次"，
        # 只看 mode 值变没变的话，点已选中的那档就是"点了没反应"（2026-11-19 实报）。
        self._settings_write("mode", value)
        self._settings_write("modeAt", int(time.time() * 1000))
        st["mode"] = value
        if os.environ.get("DSH_SEE_SET_DEBUG") == "1":
            print(f"[settings] pick {value}", flush=True)
        c = st["canvas"]
        f11 = self.fonts.get(11)
        f11b = self.fonts.get(11, True)
        for val, _label in self.MODE_OPTIONS:
            sel = val == value
            try:
                c.itemconfigure(f"modeband_{val}", fill=("#16202c" if sel else ""))
                c.itemconfigure(f"modebar_{val}",
                                fill=(self.MODE_COLORS[val] if sel else ""))
                c.itemconfigure(f"modelabel_{val}",
                                fill=(self.MODE_COLORS[val] if sel else "#b9c6d6"),
                                font=(f11b if sel else f11))
                c.itemconfigure(f"modecheck_{val}", text=("✓" if sel else ""))
            except Exception:
                pass

    def _voice_path(self) -> Path:
        return cache_dir().parent / "voice.json"

    def _voice_mode(self) -> tuple[str, str]:
        """当前 voice.json 用的是哪一档：off / sapi / edge / deepseek / dsh / custom。"""
        try:
            d = json.loads(self._voice_path().read_text(encoding="utf-8-sig"))
        except Exception:
            return "off", ""
        # 宿主 TTS（2026-12-09）：没有 adapter 路径，靠独立键认
        if str(d.get("host") or "").strip() == "dsh":
            return "dsh", ""
        a = str(d.get("adapter") or "").strip()
        if not a:
            return "off", ""
        name = Path(a).name.lower()
        if name == "voice-sapi-win.mjs":
            return "sapi", a
        if name == "voice-edge-tts.mjs":
            return "edge", a
        if name == "voice-deepseek-tts.mjs":
            return "deepseek", a
        return "custom", a

    def _voice_adapter_path(self, mode: str) -> str:
        root = Path(__file__).resolve().parents[2]
        names = {"sapi": "voice-sapi-win.mjs",
                 "edge": "voice-edge-tts.mjs",
                 "deepseek": "voice-deepseek-tts.mjs"}
        return str(root / "examples" / names.get(mode, "voice-edge-tts.mjs"))

    def _custom_adapter(self) -> str:
        """用户自己的适配器路径（「自定义」这一档指什么）。

        两个来源：`voice.json` 的 `customAdapter`（切走时记下的），或**当前就是自定义**时
        正在用的那个 `adapter`。都没有 = 没有自定义档可回，菜单里就不出现它
        （2026-12-04 用户要：当前显示「自定义」，列表里却选不回来）。
        """
        try:
            d = json.loads(self._voice_path().read_text(encoding="utf-8-sig"))
        except Exception:
            d = {}
        saved = str(d.get("customAdapter") or "").strip() if isinstance(d, dict) else ""
        if saved:
            return saved
        mode, adapter = self._voice_mode()
        return adapter if mode == "custom" else ""

    def _voice_options(self) -> tuple:
        """声音菜单：固定的四档 + **有自定义适配器时**才多一条「自定义」。"""
        opts = list(self.VOICE_OPTIONS)
        if self._custom_adapter():
            opts.append(("custom", "自定义"))
        return tuple(opts)

    def _settings_rebuild(self) -> None:
        """就地重画：行数变了（展开/收起、选中态）时重新算一遍，但不关窗——
        关掉重开会整页闪一下（2026-11-19 实报）。"""
        self._settings_paint()

    def _settings_pick_scope(self, value: str) -> None:
        """朗读范围写进 see-now.json（重启生效），收起展开项并重画。

        切完弹一条系统提示说明这一档到底怎么念 —— 名字（「简短正文」）说不清 200 字边界，
        而 README 没人会通读（2026-12-06 用户要）。
        """
        self._settings_write("speakScope", value)
        self._scope_menu = False
        self._settings_rebuild()
        hint = self.SPEAK_HINTS.get(value)
        if hint:
            append_notice(f"朗读范围：{self.SPEAK_LABELS.get(value, value)}。{hint}。")

    def _settings_pick_voice(self, value: str) -> None:
        """声音单选：写 ~/.dsh/voice.json（热读，下一句就换），收起展开项并重建卡片。"""
        cur, _ = self._voice_mode()
        if value != cur:
            self._voice_apply(value)
        self._voice_menu = False
        self._settings_rebuild()

    def _voice_apply(self, mode: str) -> None:
        path = self._voice_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        # 切走之前先把「自定义」记住：否则换成 edge / deepseek 之后，那条路径就再也找不回
        cur_mode, cur_adapter = self._voice_mode()
        custom = str(data.get("customAdapter") or "").strip()
        if cur_mode == "custom" and cur_adapter:
            custom = custom or cur_adapter
        if mode == "custom":
            if not custom:
                return          # 没有可回到的适配器：保持原状（菜单里也不该有这一项）
            data.pop("host", None)
            data["adapter"] = custom
            data["customAdapter"] = custom
        elif mode == "dsh":
            # 宿主内置朗读：写独立键、清掉 adapter（陪看只认 adapter，不能让它去 import "dsh"）
            if custom:
                data["customAdapter"] = custom
            data.pop("adapter", None)
            data["host"] = "dsh"
        elif mode == "off":
            if custom:
                data["customAdapter"] = custom
            data.pop("adapter", None)
            data.pop("host", None)
        else:
            data.pop("host", None)
            if custom:
                data["customAdapter"] = custom
            data["adapter"] = self._voice_adapter_path(mode)
            # deepseek：默认海星；key 留给用户填（options.apiKey 或环境变量）
            if mode == "deepseek":
                opts = data.get("options")
                if not isinstance(opts, dict):
                    opts = {}
                opts.setdefault("voice_id", "stella")
                data["options"] = opts
            # edge-tts 要一个装了 edge_tts 的 Python：默认借 see-window.json 的 listenPython
            if mode == "edge":
                opts = data.get("options")
                if not isinstance(opts, dict):
                    opts = {}
                try:
                    win = json.loads((cache_dir().parent / "see-window.json").read_text(encoding="utf-8-sig"))
                    py = str(win.get("listenPython") or "").strip()
                except Exception:
                    py = ""
                if py and not opts.get("python"):
                    opts["python"] = py
                if opts:
                    data["options"] = opts
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    def _settings_check(self) -> None:
        """请求宿主核对一次"配置值 vs 运行值"，结果会以居中系统气泡回来。

        点下去先把按钮压暗，等那条气泡真的出现在聊天流里再恢复（2026-11-19 用户要求），
        否则点了没反馈，用户会以为没生效。
        """
        self._settings_write("checkAt", int(time.time() * 1000))
        self._check_pending_at = int(time.time() * 1000)
        self._settings_check_dim(True)
        if os.environ.get("DSH_SEE_SET_DEBUG") == "1":
            print("[settings] check requested", flush=True)

    def _restart_phase(self) -> str:
        """`restart.json` 的相位；文件不在 / 读坏了都当 none。"""
        try:
            it = json.loads((cache_dir() / "restart.json").read_text(encoding="utf-8-sig"))
            return str(it.get("phase") or "none") if isinstance(it, dict) else "none"
        except Exception:
            return "none"

    def _settings_cancel_restart(self) -> None:
        """取消还没动进程的重启：写 `cancelled`，等待线程下一次检查就会退出。"""
        phase = self._restart_phase()
        if phase not in ("queued", "waiting-idle"):
            append_notice("重启 DSH：已经在进行中，不能取消")
            return
        try:
            import host_restart
            path = cache_dir() / "restart.json"
            it = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(it, dict):
                it = {}
            it.update({"phase": "cancelled", "cancelledAt": int(time.time() * 1000),
                       "reason": "用户取消"})
            host_restart.write_json(path, it)
        except Exception as e:
            append_notice(f"重启 DSH：取消失败（{e}）")
            return
        append_notice("重启 DSH：已取消排队")
        try:
            self._settings_paint()
        except Exception:
            pass

    def _settings_restart_dsh(self) -> None:
        """重启 DSH 的入口：防连点、起后台线程；编排全在 `host_restart.py`。

        **为什么窗口能做这件事**：它是 `detached: true` 起的（`src/window.js`），
        不在 DSH 进程树里 —— 宿主重启它还在，所以它杀得掉、也拉得起来。

        **不关卡片**（2026-12-06）：点完按钮就地变成「取消重启排队」，用户才有地方
        反悔；关掉卡片等于把唯一的取消入口一起关掉。
        """
        if getattr(self, "_restart_running", False):
            append_notice("重启 DSH：已经在重启中，别连点")
            return
        self._restart_running = True
        # 先写一条 queued：卡片重绘时按钮才能读成「取消重启排队」。
        # `perform_restart` 随后把它改写成 requested（窗按钮没有 session，不继承）。
        try:
            import host_restart
            host_restart.write_json(cache_dir() / "restart.json", {
                "v": 1, "at": int(time.time() * 1000), "by": "window", "phase": "queued",
            })
        except Exception:
            pass
        append_notice("重启 DSH：开始了（改完插件要让宿主重新组合，这条只能由窗发起）")
        threading.Thread(target=self._restart_worker, name="dsh-restart", daemon=True).start()
        try:
            self._settings_paint()
        except Exception:
            pass

    def _restart_queue_notice(self, sid: str, bound: str) -> str:
        """排上重启时那条系统提示：谁排的、是不是本会话、回执进谁（2026-12-04 用户要求）。

        文案本体在 `host_restart.restart_queue_notice`（纯函数，离线可测、有 check 脚本守）。
        这里只补「这个会话叫什么」：标题读不到就退回短 id —— 别为了一个标题把提示挡掉。
        """
        try:
            import sys
            here = str(Path(__file__).resolve().parent)
            if here not in sys.path:
                sys.path.insert(0, here)
            import host_restart
            title = session_title(sid) if sid else ""
            return host_restart.restart_queue_notice(sid, bound, title)
        except Exception:
            # 文案函数读不到（极少数：host_restart 导入失败）也别把这条提示吞掉
            return "重启 DSH：收到一条排队的重启，等这一轮跑完就重启（会话信息没读到）"

    def _watch_restart_requests(self) -> None:
        """轮询模型排的重启请求（`restart.json` 的 `queued`）。

        为什么是文件、为什么是这里：模型不能重启自己（会掐断回合），插件也不能 ——
        所以它只写一条请求就返回；由这个**在 DSH 进程树外面**的窗在回合结束后执行。
        做完相位就变了（requested → killing → launched → done），不会重复触发。
        """
        path = cache_dir() / "restart.json"
        # **上一扇窗在「等空闲」时被关掉**：新窗启动时把它写回 queued，接管这一刀。
        # 只认 waiting-idle —— 已经进入 requested / killing / launched 的相位不碰：
        # 那一刀可能已经在动进程，重新执行比卡住更危险。
        try:
            import host_restart
            it0 = json.loads(path.read_text(encoding="utf-8-sig"))
            if (isinstance(it0, dict) and str(it0.get("phase")) == "waiting-idle"
                    and not getattr(self, "_restart_running", False)):
                it0["phase"] = "queued"
                it0["reclaimedAt"] = int(time.time() * 1000)
                host_restart.write_json(path, it0)
                print("[restart] 接手上次 waiting-idle 的排队：改回 queued", flush=True)
        except Exception:
            pass
        try:
            print(f"[restart] watch 起（等 queued 请求）：{path}", flush=True)
        except Exception:
            pass
        while True:
            try:
                it = json.loads(path.read_text(encoding="utf-8-sig"))
                if (isinstance(it, dict) and str(it.get("phase")) == "queued"
                        and not getattr(self, "_restart_running", False)):
                    self._restart_running = True
                    by = str(it.get("by") or "agent")
                    append_notice(self._restart_queue_notice(
                        str(it.get("session") or ""), bound_sid_full()))
                    threading.Thread(target=self._restart_worker, args=(by,),
                                     name="dsh-restart", daemon=True).start()
            except FileNotFoundError:
                pass
            except Exception:
                pass
            time.sleep(2.0)

    def _restart_cue(self, by: str) -> str:
        """这一刀开头该播哪一条：`bye`（自己发起的告别）还是 `hello`（旁观那句）。

        判据和宿主侧同一条：**发起会话是不是窗里正在看的这个**。窗按钮没有发起者、
        别的会话排的队与绑定不一致 —— 两种都算旁观（2026-12-04 用户定：不是自己发起的
        重启，开头只说「嗯？DSH在重启？」，不说「我让 dsh 重启了」那种发起者口吻）。
        """
        if by == "window":
            return "hello"
        try:
            it = json.loads((cache_dir() / "restart.json").read_text(encoding="utf-8-sig"))
        except Exception:
            return "bye"
        sid = str(it.get("session") or "")
        if not sid:
            return "hello"
        bound = bound_sid_full()
        return "bye" if (not bound or sid == bound) else "hello"

    def _say_restart_cue(self, kind: str = "bye") -> None:
        """杀完旧进程后播预渲染的那一条（宿主按当前声音档渲染，窗零依赖）。

        **为什么由窗播**：它不在 DSH 进程树里，宿主这一刀下去正在念的那句已经断了；
        wav 是宿主活着时按当前声音档预渲染的（`restart-bye.wav` / `restart-hello.wav`），
        音色一致、零延迟。播放走 winsound，异步、不挡重启；缓存不在 / 用户关掉播报就静默。

        **两个开关都要过**（2026-12-04 补）：朗读范围是「关」时不响（用户明确说过不要声音，
        这条 wav 也是声音）；`restartBye` 空 / null 时也不响。
        """
        try:
            import sys
            here = str(Path(__file__).resolve().parent)
            if here not in sys.path:
                sys.path.insert(0, here)
            import host_restart
            cfg = self._settings_read()
            if not self._restart_cue_scope_ok(cfg):
                return
            if not host_restart.restart_bye_enabled(cfg):
                return
            wav = (host_restart.restart_hello_wav() if kind == "hello"
                   else host_restart.restart_bye_wav())
            if not wav:
                return
            # `winsound` 没有音量参数：按当前 volume 缩 16-bit PCM；0 = 静音，直接不播。
            play = scaled_wav_path(wav, self._settings_volume(cfg))
            if not play:
                return
            import winsound
            winsound.PlaySound(
                str(play),
                winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
        except Exception:
            pass   # 一句提示不值得把重启流程搅乱

    @staticmethod
    def _restart_cue_scope_ok(cfg) -> bool:
        """朗读范围是不是允许出声（`speakScope` 缺省按「关」，和宿主的判定一致）。"""
        if not isinstance(cfg, dict):
            return False
        return str(cfg.get("speakScope") or "off") != "off"

    def _say_restart_bye(self) -> None:
        """兼容旧名：仍按告别句播。"""
        self._say_restart_cue("bye")

    def _restart_worker(self, by: str = "window") -> None:
        """后台跑完整条重启。**只写文件**（append_notice / restart.log），不碰 Tk。"""
        log_path = cache_dir() / "restart.log"

        def _log(msg: str) -> None:
            try:
                with log_path.open("a", encoding="utf-8") as f:
                    f.write(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
            except Exception:
                pass

        try:
            import sys
            here = str(Path(__file__).resolve().parent)
            if here not in sys.path:
                sys.path.insert(0, here)
            import host_restart
            # 等空闲**不设上限**（2026-11-27 真机跑通后改）：回合多长不可预知，
            # 用 15 分钟封顶会让长回合变成"点了没成"；等待期间窗口什么都不用做。
            # 开头那一句按「是不是本会话发起的」选：告别（bye）/「嗯？DSH在重启？」（hello）。
            cue = self._restart_cue(by)
            _log(f"开头播报：{cue}（by={by}，绑定={bound_sid_full()[:20] or '无'}）")
            res = host_restart.perform_restart(
                wait_idle=True, wait_idle_sec=None, back_timeout=120, by=by,
                notify=append_notice, log=_log, speak=lambda: self._say_restart_cue(cue))
            if not res.get("ok"):
                if res.get("phase") == "cancelled":
                    _log("取消：用户取消排队")
                else:
                    append_notice("重启 DSH 没成：" + str(res.get("reason") or res.get("phase") or "未知原因")
                                  + "（细节见 ~/.dsh/see-now/restart.log）")
        except Exception as e:
            _log(f"worker 出错：{e}")
            append_notice(f"重启 DSH 出错：{e}（细节见 ~/.dsh/see-now/restart.log）")
        finally:
            self._restart_running = False

    def _settings_drag(self, e) -> None:
        """按住标题栏拖卡片：`geometry("+x+y")` 只挪位置、不改尺寸。

        边拖边把位置记进 `st["pos"]` —— 下一次重画（改选项、展开菜单）按它放，
        不再算回默认位置。
        """
        st = self._settings
        if not st:
            return
        if st.get("vol_drag"):
            rows = [r for r in (st.get("rows") or []) if r.get("kind") == "volume"]
            if rows:
                row = rows[0]
                v = self._settings_volume_at(e.x, row)
                if v != row.get("value"):
                    row["value"] = v
                    st["volume"] = v
                    self._settings_volume_paint(v, row)
            return
        if not st.get("drag"):
            return
        dx, dy = st["drag"]
        x, y = int(e.x_root - dx), int(e.y_root - dy)
        try:
            st["win"].geometry(f"+{x}+{y}")
            st["pos"] = (x, y)
            st["moved"] = True
        except Exception:
            pass

    def _settings_drag_end(self, _e=None) -> None:
        """松手：把卡片夹回虚拟桌面，并记住这个位置。

        位置会被记住（`st["pos"]` → `see-now.json` 的 `settingsCardOffset`，**相对悬浮窗**），
        拖出屏幕就再也点不到了 —— 以前靠「改选项就回默认位置」兜住，现在不能指望那条，
        所以松手时夹一次。**夹和不夹都要写盘**：拖回原处（坐标没变）也是一次"我就想放这儿"。
        """
        st = self._settings
        if not st:
            return
        if st.get("vol_drag"):
            st["vol_drag"] = False
            self._settings_write("volume", int(st.get("volume", 100)))
            return
        st["drag"] = None
        # **只有真拖过才写盘**：点一下卡片（改选项、点标题）也会走到这里，以前它照样把
        # `settingsCardOffset` 重写一遍 —— 主窗坐标一旦是旧的（拖动后 Tk 记的坐标没校准），
        # 点一下就把偏移记歪（2026-12-07 实报：拖完折叠条点设置，卡片位置不对）。
        moved = bool(st.get("moved"))
        st["moved"] = False
        pos = st.get("pos")
        cw, ch = st.get("cw") or 0, st.get("ch") or 0
        if not pos or not cw or not ch:
            return
        if not moved:
            return
        x, y = self._settings_clamp_pos(pos[0], pos[1], cw, ch)
        if (x, y) != (int(pos[0]), int(pos[1])):
            try:
                st["win"].geometry(f"+{x}+{y}")
                st["pos"] = (x, y)
            except Exception:
                pass
        # 存相对偏移而不是屏幕坐标：窗挪了（换显示器 / 拖到别处），卡跟着保持同一个相对位置
        self._settings_write("settingsCardOffset", [int(x - self._x), int(y - self._y)])

    def _settings_check_dim(self, dim: bool) -> None:
        st = getattr(self, "_settings", None)
        if not st:
            return
        try:
            c = st["canvas"]
            c.itemconfigure("checkbtnbg", outline=("#5a6675" if dim else "#ffffff"))
            c.itemconfigure("checkbtnlabel", fill=("#5a6675" if dim else "#ffffff"))
        except Exception:
            pass

    def _settings_toggle_game(self, r) -> None:
        """游戏模式开关：只写 gameMode/modeAt 式的标记，**不碰 defaultPace** ——
        宿主那边临时把节奏换成 game-economic，关掉时恢复它自己记着的旧值。"""
        on = not bool(r.get("on"))
        r["on"] = on
        self._settings_write("gameMode", on)
        self._settings_write("gameModeAt", int(time.time() * 1000))
        st = self._settings
        try:
            c = st["canvas"]
            f11, f11b = self.fonts.get(11), self.fonts.get(11, True)
            c.itemconfigure("gmodelabel", fill=("#f4f9ff" if on else "#b9c6d6"),
                            font=(f11b if on else f11))
            c.itemconfigure("gmodeval", text=("开" if on else "关"),
                            fill=(self.MODE_COLORS["both"] if on else "#8e9db2"))
        except Exception as exc:
            if os.environ.get("DSH_SEE_SET_DEBUG") == "1":
                print("[settings] gmode redraw failed:", repr(exc), flush=True)

    def _settings_pick_preset(self, value: str) -> None:
        """预设 n 选 1：一次点击改写一组配置（2026-11-27 用户要求，形态与感官模式一致）。

        - 无：游戏模式关、读字幕开在 1 fps；
        - 游戏模式：节奏临时换 `game-economic`（宿主记着旧值、关掉时恢复）、读字幕 1 fps；
        - 读字幕模式：读字幕 2 fps、游戏模式关（两者互斥，选了就谁生效谁）；
        - 关读字幕：`text.enabled = false`，条带 OCR 全停（采集与出图不受影响）。
        """
        now = int(time.time() * 1000)
        self._settings_write("gameMode", value == "game")
        self._settings_write("gameModeAt", now)
        self._settings_write("text.enabled", value != "off")
        self._settings_write("text.fps", 2 if value == "text" else 1)
        self._settings_rebuild()

    def _settings_toggle_text(self, r) -> None:
        """读字幕模式开关：写 `text.enabled`（点路径进 `text` 段）。

        宿主那边 1.5 秒轮询到就 `setEnabled()`——**即时生效，不用重启**；关掉时
        会把条带 OCR 的 sidecar 也停掉，采集与出图完全不受影响。
        """
        on = not bool(r.get("on"))
        r["on"] = on
        self._settings_write("text.enabled", on)
        st = self._settings
        try:
            c = st["canvas"]
            f11, f11b = self.fonts.get(11), self.fonts.get(11, True)
            c.itemconfigure("textmodelabel", fill=("#f4f9ff" if on else "#b9c6d6"),
                            font=(f11b if on else f11))
            c.itemconfigure("textmodeval", text=("开" if on else "关"),
                            fill=(self.MODE_COLORS["both"] if on else "#8e9db2"))
        except Exception as exc:
            if os.environ.get("DSH_SEE_SET_DEBUG") == "1":
                print("[settings] textmode redraw failed:", repr(exc), flush=True)

    def _settings_cycle(self, r) -> None:
        st = self._settings
        if not st:
            return
        _key, _label, options, names, _default = r["row"][:5]
        hints = r["row"][5] if len(r["row"]) > 5 else None
        cur = r["value"]
        nxt = options[(options.index(cur) + 1) % len(options)] if cur in options else options[0]
        r["value"] = nxt
        self._settings_write(_key, nxt)
        # 折叠气泡关掉时，把正在飘的那条预览也收回去（正常路径下设置卡只在展开态
        # 能开、那时本来就没有气泡；这条兜住协议折叠等边角）。
        if _key == "collapsedBubble" and not nxt:
            self._hide_notification()
        # 保持置顶：写盘后**当场**生效，不等看门狗那一拍（800ms 也能等，但点了就该翻面）。
        if _key == "keepOnTop":
            self._apply_topmost(bool(nxt))
        if hints:
            # 带小字的行：值和说明都要换，就地重画整张卡（行数不变，不闪）
            self._settings_rebuild()
            return
        try:
            st["canvas"].itemconfigure(f"setval_{_key}", text=names.get(nxt, str(nxt)),
                                       fill="#8fd3ff")
        except Exception:
            pass

    def _close_settings(self) -> None:
        st = getattr(self, "_settings", None)
        self._settings = None
        # 输入框是卡片的子控件：卡片没了它必须一起死，否则留着抢键盘焦点
        try:
            if getattr(self, "_settings_bind_entry", None) is not None:
                self._settings_bind_entry.destroy()
        except Exception:
            pass
        self._settings_bind_entry = None
        self._settings_bind_active = False
        self._bind_err = ""
        # 标题栏那颗【本插件设置】的高亮跟着关（2026-12-06 起高亮在标题栏，不在输入行）
        try:
            self._refresh_header()
        except Exception:
            pass
        if not st:
            return
        try:
            st["win"].destroy()
        except Exception:
            pass

    # ---- 关联变更（卡片里那一行；2026-12-06 从「标题栏上方那行」搬进来）----

    def _ensure_settings_bind_entry(self) -> None:
        """卡片里的会话 ID 输入框：隐藏 Entry + 字画在 Canvas 上（和主输入框同一套）。

        为什么用真的 Entry：粘贴 / 全选 / Home / End 都是 Tk 现成的，自己搓键处理要漏
        一堆边角。会话 ID 是 ASCII，不需要输入法候选窗。
        """
        st = self._settings
        if not st:
            return
        e = getattr(self, "_settings_bind_entry", None)
        try:
            if e is not None and e.winfo_exists():
                return
        except Exception:
            pass
        e = tk.Entry(st["win"], bg=KEY, fg=KEY, insertbackground=KEY, relief="flat", bd=0,
                     font=self.fonts.spec(11), insertwidth=0, highlightthickness=0)
        # KeyRelease 重画整张卡：输入框里的字是画在 Canvas 上的，不重画就看不到自己打的字
        e.bind("<KeyRelease>", lambda _ev: self._settings_bind_render())
        # **不绑 FocusIn**：卡片被聚焦不等于输入框被点（2026-12-06 口径）。
        # 只有点进输入框（`_settings_bind_focus`）才置 active；FocusOut 负责收回。
        e.bind("<FocusOut>", lambda _ev: self._settings_bind_blur())
        e.bind("<Return>", self._confirm_bind)
        e.bind("<Escape>", lambda _ev: self._close_settings())
        self._settings_bind_entry = e

    def _settings_bind_prefill(self) -> None:
        """预填「DSH 主窗当前打开的会话」（原来那行也是这么填的）。

        首选 `current-session.json`（插件从渲染层推来的，即时），读不到才退回
        「最新未绑定会话」。填错了只是多改几个字。
        """
        e = getattr(self, "_settings_bind_entry", None)
        if e is None:
            return
        try:
            e.delete(0, "end")
            cur = ""
            try:
                cur = self._dsh_focused_session()
            except Exception:
                cur = ""
            fallback = ""
            if not cur:
                try:
                    fallback = self._latest_unbound_session()
                except Exception:
                    fallback = ""
            pre = _bind_prefill(cur, fallback)
            if pre:
                e.insert(0, pre)
        except Exception as exc:
            print("bind prefill failed:", repr(exc), flush=True)

    def _settings_bind_text(self, rect, font) -> None:
        """输入框里那行字：错误（红）→ 已填 → 占位。"""
        st = self._settings
        if not st:
            return
        c = st["canvas"]
        x0, y0, x1, y1 = rect
        room = max(20, (x1 - x0) - 18 - 14)
        text = ""
        try:
            _e = getattr(self, "_settings_bind_entry", None)
            text = _e.get().strip() if _e else ""
        except Exception:
            text = ""
        err = getattr(self, "_bind_err", "")
        cy = (y0 + y1) // 2
        # 聚焦且为空：**只画光标，不画占位** —— 和主输入框同一条规矩。
        # 两样都画的话，2px 的光标正好压在「输」字上，看起来就是一颗迷之白点（2026-12-06 实报）。
        # 「聚焦」看显式的 active 标记（只有真点到输入框才置位，见 `_settings_bind_focus`）。
        active = bool(getattr(self, "_settings_bind_active", False))
        if err:
            c.create_text(x0 + 18, cy, text=self._fit_text(font, err, room),
                          anchor="w", fill="#ff9b9b", font=font)
        elif not text:
            if not active:
                ph = "输入会话 Session ID（长短都行）"
                c.create_text(x0 + 18, cy, text=self._fit_text(font, ph, room),
                              anchor="w", fill="#8e9db2", font=font,
                              tags=("settbindph",))
        else:
            shown = text
            while shown and font.measure(shown) > room:
                shown = shown[1:]
            c.create_text(x0 + 18, cy, text=shown, anchor="w", fill="#eef6ff", font=font)

    # 和主输入框同一颗光标：2px 亮白、上下各 10px、520ms 闪一次（`_caret_item` 那套的卡片版）
    SETTINGS_CARET_MS = 520

    def _settings_bind_caret(self, c, rect) -> None:
        """在插入点画光标。`rect` 用**画这张卡时的坐标系**（列坐标，由 pending 平移）。

        2026-12-06 口径：**只有鼠标真点到输入框才算聚焦** —— 光标的开关看
        `_settings_bind_active`，不看窗口焦点。否则卡片一被聚焦（拖一下、点别处）
        光标就在那儿闪，像是输入框抢着要人打字。
        """
        try:
            c.delete("settbindcaret")
        except Exception:
            pass
        if not rect:
            return
        e = getattr(self, "_settings_bind_entry", None)
        st = getattr(self, "_settings", None)
        if e is None or not st or not getattr(self, "_settings_bind_active", False):
            return
        if not getattr(self, "_settings_caret_on", True):
            return
        try:
            text = e.get()
            idx = max(0, min(len(text), int(e.index("insert"))))
        except Exception:
            return
        font = self.fonts.get(11)
        x = rect[0] + 18 + sum(self._char_w(font, ch) for ch in text[:idx])
        cy = (rect[1] + rect[3]) // 2
        try:
            c.create_line(x, cy - 10, x, cy + 10, fill="#eaf4ff", width=2,
                          tags=("settbindcaret",))
        except Exception:
            pass

    def _settings_caret_tick(self, gen=None) -> None:
        """卡片开着才继续排下一拍（关掉就断链，不留空转的 after）。

        `gen` 是这一张卡的代次：`_open_settings` 每开一张 +1。旧的 `after` 链即使
        晚一拍醒来，代次对不上就自己断了 —— 否则重开卡片会叠出两条闪烁链。
        """
        st = getattr(self, "_settings", None)
        if not st or (gen is not None and gen != getattr(self, "_settings_gen", 0)):
            return
        self._settings_caret_on = not getattr(self, "_settings_caret_on", True)
        try:
            self._settings_bind_caret(st["canvas"], st.get("bind_rect_abs"))
        except Exception:
            pass
        try:
            st["win"].after(self.SETTINGS_CARET_MS, lambda: self._settings_caret_tick(gen))
        except Exception:
            pass

    def _settings_bind_focus(self) -> None:
        """**鼠标真点到输入框**才算聚焦：边框变白 + 光标开始闪 + 占位让位。

        2026-12-06 口径：不能"卡片被聚焦就算输入框聚焦" —— 拖一下卡片、点一下标题，
        光标就跟着闪，像在催人打字。所以这里立一个显式的 active 标记，只有点击
        （和 FocusOut）能改它，窗口焦点不管用。

        占位也必须撤：2px 光标和占位文案都从 x0+18 起画，不撤的话光标压在「输」字上
        就是一颗白点（2026-12-06 实报）。
        """
        e = getattr(self, "_settings_bind_entry", None)
        try:
            e.focus_force()
            e.icursor("end")
        except Exception:
            return
        self._settings_bind_active = True
        self._settings_caret_on = True
        # 整张重画：边框换白、占位撤掉、光标按 active 画出来
        self._settings_bind_render()

    def _settings_bind_blur(self) -> None:
        """失焦（点别处 / 切到别的窗口）：边框回暗色、光标停、占位回来。"""
        if not getattr(self, "_settings_bind_active", False):
            return
        self._settings_bind_active = False
        self._settings_bind_render()

    def _settings_bind_render(self) -> None:
        """重画卡片（输入框文字 / 错误提示都在 paint 里画）。"""
        try:
            self._settings_rebuild()
        except Exception:
            pass

    def _focus_settings_bind(self) -> None:
        """点输入框 = 聚焦并把光标画出来（实现见 `_settings_bind_focus`）。"""
        self._settings_bind_focus()

    def _menu_popup(self, x_root, y_root, items, on_pick) -> None:
        """通用右键弹层（图片菜单 / 气泡菜单共用）。

        深色无边框 Toplevel + Canvas 自绘，hover 高亮、点外面 / Esc / 失焦都关。
        `items` = ((文案, 动作), ...)，点中后回调 `on_pick(动作)`。
        """
        self._close_img_menu()
        f = self.fonts.get(10)
        try:
            w = max(f.measure(it[0]) for it in items) + 44
        except Exception:
            w = 140
        row, pad = 34, 6
        h = row * len(items) + pad * 2
        x = max(self._vx + 2, min(int(x_root), self._vx + self._vw - w - 4))
        y = max(self._vy + 2, min(int(y_root), self._vy + self._vh - h - 4))
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        # 圆角是**抠出来**的（同主窗 / 设置卡）：只画圆角不抠色，压在浅色窗口上四角是黑方块
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except Exception:
            pass
        self._dialogs_topmost(win)
        win.geometry(f"{w}x{h}+{x}+{y}")
        c = tk.Canvas(win, bg=KEY, highlightthickness=0, bd=0,
                      width=w, height=h)
        c.pack()
        try:
            c.create_polygon(self._rounded_points(0, 0, w, h, 10, 6),
                             fill="#0f1319", outline="#2a3546", smooth=True)
        except Exception:
            c.configure(bg="#0f1319")
        for i, item in enumerate(items):
            yy = pad + i * row
            label = item[0]
            # 第三项可选：文字颜色（删除项红字，2026-11-06 用户要求）
            color = item[2] if len(item) >= 3 else "#e6eef8"
            c.create_text(16, yy + row // 2, text=label, anchor="w",
                          fill=color, font=f, tags=(f"mrow{i}",))
        self._img_menu = {"win": win, "canvas": c, "w": w,
                          "row": row, "pad": pad, "items": items, "hover": None,
                          "t0": time.time(), "on_pick": on_pick}
        c.bind("<Button-1>", self._img_menu_click)
        # **必须也绑在 Toplevel 上**：grab 激活后，落在菜单外面的点击会被投给
        # 「抓鼠标的那个窗口」（win），而不是它的 canvas —— 只绑 canvas 的话，
        # 点浮窗其它地方什么都不发生（2026-11-06 用户实报「关不掉」）。
        win.bind("<Button-1>", self._img_menu_click)
        c.bind("<Motion>", self._img_menu_hover)
        c.bind("<Leave>", lambda _e: self._img_menu_hover(None))
        win.bind("<Escape>", lambda _e: self._close_img_menu())
        # 点桌面/别的应用时，Tk 的 grab 收不到那个点击（只在应用内生效），
        # 靠焦点丢失兜底关掉；刚弹出的 300ms 内忽略，免得 focus_force 本身把菜单关了。
        win.bind("<FocusOut>", lambda _e: self.root.after(160, self._img_menu_focus_lost))
        # 2026-11-06 用户实报：「菜单能开，但点浮窗哪儿都关不掉」。
        # 根因：`grab_set()` 在窗口还没映射时会抛 TclError("window not viewable")，
        # 原来那个裸 except 把它吞了 —— 菜单看着在，其实根本没抓住鼠标，
        # 点击全落到下面的主窗上。先等窗口真正可见再抓，抓不到 30ms 后补一次。
        def _grab(n=0):
            try:
                win.grab_set()
            except Exception as exc:
                if n == 0:
                    self.root.after(30, lambda: _grab(1))
                else:
                    print("menu grab failed:", repr(exc), flush=True)

        try:
            win.update_idletasks()
            win.wait_visibility()
        except Exception:
            pass
        _grab()
        try:
            win.lift()
            win.focus_force()
        except Exception:
            pass

    def _img_menu_focus_lost(self) -> None:
        m = getattr(self, "_img_menu", None)
        if not m:
            return
        if time.time() - m.get("t0", 0) < 0.3:
            return          # 刚弹出来，忽略这次焦点变化
        self._close_img_menu()

    def _close_img_menu(self) -> None:
        m = getattr(self, "_img_menu", None)
        self._img_menu = None
        if not m:
            return
        try:
            m["win"].grab_release()
        except Exception:
            pass
        try:
            m["win"].destroy()
        except Exception:
            pass

    def _img_menu_hover(self, e) -> None:
        m = getattr(self, "_img_menu", None)
        if not m:
            return
        idx = -1
        if e is not None:
            i = int((e.y - m["pad"]) // m["row"])
            if 0 <= i < len(m["items"]) and m["pad"] <= e.y <= m["pad"] + m["row"] * len(m["items"]):
                idx = i
        if idx == m.get("hover"):
            return
        m["hover"] = idx
        c, w, row, pad = m["canvas"], m["w"], m["row"], m["pad"]
        try:
            c.delete("mhl")
            if idx >= 0:
                y0 = pad + idx * row
                c.create_polygon(self._rounded_points(4, y0, w - 4, y0 + row, 8, 4),
                                 fill="#1b2431", outline="", smooth=True,
                                 tags=("mhl",))
                c.tag_lower("mhl")
        except Exception:
            pass

    def _img_menu_click(self, e) -> None:
        m = getattr(self, "_img_menu", None)
        if not m:
            return
        inside = (0 <= e.x <= m["w"] and 0 <= e.y <= m["row"] * len(m["items"]) + m["pad"] * 2)
        if not inside:
            self._close_img_menu()
            return
        i = int((e.y - m["pad"]) // m["row"])
        if not (0 <= i < len(m["items"])):
            self._close_img_menu()
            return
        action = m["items"][i][1]
        on_pick = m.get("on_pick")
        self._close_img_menu()
        try:
            if on_pick:
                on_pick(action)
        except Exception as exc:
            print("menu action failed:", repr(exc), flush=True)

    # ---- 气泡右键 / 收藏 / 隐藏（2026-11-06 用户要求） ----
    #
    # 两份旁路清单都在 `~/.dsh/see-now/`：收藏是**快照**（自动清理把老记录从
    # chat.jsonl 删掉时，收藏里那条还在），隐藏只存 key（读取时过滤，不动记录）。

    def _hidden_keys(self) -> set:
        try:
            st = HID_FILE.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return set()
        if sig == getattr(self, "_hid_sig", None):
            return self._hid_cache
        keys = set()
        try:
            for line in HID_FILE.read_text(encoding="utf-8").splitlines():
                try:
                    keys.add(str(json.loads(line).get("key") or ""))
                except Exception:
                    continue
        except Exception:
            pass
        self._hid_sig, self._hid_cache = sig, keys
        return keys

    def _fav_list(self) -> list:
        """收藏记录（按写入顺序 = 收藏时间正序）。"""
        try:
            st = FAV_FILE.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return []
        if sig == getattr(self, "_fav_sig", None):
            return self._fav_cache
        out = []
        try:
            for line in FAV_FILE.read_text(encoding="utf-8").splitlines():
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if isinstance(e, dict) and e.get("key"):
                    out.append(e)
        except Exception:
            pass
        self._fav_sig, self._fav_cache = sig, out
        return out

    def _fav_keys(self) -> set:
        return {str(e.get("key") or "") for e in self._fav_list()}

    def _fav_invalidate(self) -> None:
        self._fav_sig, self._fav_cache = None, []

    def _fav_add(self, sid: str, at, ent: dict) -> None:
        key = msg_key(sid, at)
        if key in self._fav_keys():
            self._flash_status("已经在收藏里了")
            return
        rec = {"key": key, "sid": sid, "at": at,
               "role": str(ent.get("role") or "assistant"),
               "text": str(ent.get("text") or ""),
               "fav_at": int(time.time() * 1000)}
        try:
            with open(FAV_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as exc:
            print("favorite failed:", repr(exc), flush=True)
            self._flash_status("收藏失败")
            return
        self._fav_invalidate()
        self._flash_status(f"已收藏 · 共 {len(self._fav_list())} 条")
        if self._hist_alive() and (self._hist or {}).get("page") == "fav":
            try:
                self._history_show_favorites()
            except Exception:
                pass

    def _fav_remove(self, key: str) -> None:
        items = [e for e in self._fav_list() if str(e.get("key") or "") != key]
        try:
            tmp = FAV_FILE.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                for e in items:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
            os.replace(tmp, FAV_FILE)
        except Exception as exc:
            print("unfavorite failed:", repr(exc), flush=True)
            self._flash_status("取消收藏失败")
            return
        self._fav_invalidate()
        self._flash_status(f"已取消收藏 · 还剩 {len(items)} 条")
        if self._hist_alive() and (self._hist or {}).get("page") == "fav":
            try:
                self._history_show_favorites()
            except Exception:
                pass

    def _src_uri(self, src: str) -> str:
        """复制用：本地图转 file:/// URI，网络图原样；找不到文件就返回空。"""
        src = str(src or "").strip()
        if not src:
            return ""
        if src.startswith(("http://", "https://")):
            return src
        try:
            p = Path(self._resolve_path(src))
            if p.exists():
                return p.resolve().as_uri()
        except Exception:
            pass
        return ""

    def _bubble_html(self, text: str, quote_blocks: bool = False) -> str:
        """气泡正文 → CF_HTML 片段：一行一个 div，图片用 file:/// 内嵌。

        `quote_blocks=True`（user 气泡）：引用块在富文本里按普通段落输出（去掉 `>`）；
        **纯文本剪贴板仍是原始 Markdown**（`_copy_bubble` 的另一个参数）。
        """
        import html as _h
        parts = []
        for kind, payload in self._parse_blocks(str(text or ""), quote_blocks=quote_blocks):
            if kind in ("text", "q"):
                for line in str(payload).split("\n"):
                    s = line.strip()
                    parts.append("<div>" + (_h.escape(s) if s else "<br>") + "</div>")
            else:
                uri = self._src_uri(payload)
                if uri:
                    parts.append('<div><img src="' + _h.escape(uri)
                                 + '" style="max-width:560px"></div>')
                else:
                    parts.append("<div>[图片]</div>")
        return ('<div style="font-family:Microsoft YaHei,Segoe UI;'
                'font-size:13px;color:#1a1a1a">' + "".join(parts) + "</div>")

    def _copy_bubble(self, sid: str, at, text: str, role: str = "") -> None:
        quote = str(role or "").lower() in ("user", "me", "human")
        try:
            ok = _set_clipboard_rich(str(text or ""),
                                     self._bubble_html(text, quote_blocks=quote))
        except Exception as exc:
            print("copy bubble failed:", repr(exc), flush=True)
            ok = False
        self._flash_status("已复制全文" if ok else "复制失败")

    def _bubble_menu(self, x_root, y_root, ent: dict, in_fav: bool = False,
                     sel_text=None, on_copy_sel=None, allow_quote: bool = False,
                     from_review: bool = False) -> None:
        """气泡右键：引用选中文字 / 复制选中文字 / 复制全文 / 隐藏这条（红）/ 收藏（黄）。

        图片上右键仍走图片菜单。主窗和回顾窗共用：回顾窗把 `sel_text` /
        `on_copy_sel` 传进来，否则默认读主窗的选区。`allow_quote` 主窗与回顾窗都传 True
        （2026-11-27 P2）；`from_review=True` 时点完引用会关回顾窗、把主窗带回前面 ——
        回顾窗是独立 Toplevel，不这样做 chip 会被它盖住。
        """
        src = ent.get("msg") or ent
        sid = str(src.get("sid") or ent.get("sid") or self._bound_full or "")
        at = src.get("at", ent.get("at"))
        key = str(ent.get("_key") or msg_key(sid, at))
        fav = key in self._fav_keys()
        if sel_text is None:
            sel_text = self._feed_sel_text()
        copy_sel = on_copy_sel or self._copy_selection
        # 2026-11-06 用户要求：从上到下 = 复制全文（白）/ 隐藏这条（红）/ 收藏（黄）
        # 2026-11-10：有选区时最上面多一项「复制选中文字」（和 Ctrl+C 同一条路）；
        # 「复制内容」按用户当天要求改名「复制全文」（有选区时两项并存，语义不撞）。
        items = []
        if sel_text:
            if allow_quote:
                items.append(("引用选中文字", "quote"))
            items.append(("复制选中文字", "copysel"))
        items.append(("复制全文", "copy"))
        if in_fav:
            items.append(("取消收藏", "unfav", "#e8c34a"))
        else:
            items.append(("隐藏这条", "hide", "#e05a5a"))
            items.append(("取消收藏" if fav else "收藏", "unfav" if fav else "fav",
                          "#e8c34a"))

        def pick(action):
            if action == "quote":
                self._quote_choice(sel_text, from_review=from_review)
            elif action == "copysel":
                copy_sel()
            elif action == "copy":
                self._copy_bubble(sid, at, str(src.get("text") or ""),
                                  role=str(src.get("role") or ""))
            elif action == "fav":
                self._fav_add(sid, at, src)
            elif action == "unfav":
                self._fav_remove(key)
            elif action == "hide":
                self._ask_hide(sid, at)

        self._menu_popup(x_root, y_root, items, pick)

    def _hide_skip(self) -> bool:
        try:
            return bool(json.loads(HIDE_CFG.read_text(encoding="utf-8")).get("skip"))
        except Exception:
            return False

    def _set_hide_skip(self, on: bool) -> None:
        try:
            HIDE_CFG.write_text(json.dumps({"skip": bool(on)}, ensure_ascii=False),
                                encoding="utf-8")
        except Exception as exc:
            print("hide cfg failed:", repr(exc), flush=True)

    def _ask_hide(self, sid: str, at) -> None:
        if self._hide_skip():
            self._hide_entry(sid, at)
            return
        self._show_hide_confirm(sid, at)

    def _dialog_alive(self) -> bool:
        """确认/重命名这类模态弹窗是否开着（主窗的 topmost 看门狗要给它们让路）。"""
        for name in ("_hide_dlg", "_delete_dlg", "_rename_dlg", "_cleanup_dlg"):
            w = getattr(self, name, None)
            if not w:
                continue
            try:
                if w.winfo_exists():
                    return True
            except Exception:
                pass
        return False

    @staticmethod
    def _win_alive(win) -> bool:
        """Tk 窗口还活着吗？注册表修剪和开关翻面都用它（销毁后调方法会抛 TclError）。"""
        try:
            return bool(win.winfo_exists())
        except Exception:
            return False

    def _follow_dialogs_topmost(self, on: bool) -> None:
        """开关翻面时，把**已经开着**的弹窗一起改档（2026-11-27 漏的那角）。

        弹窗的 topmost 位原本只在创建那一刻按配置定一次，于是「先开确认框、再去设置页
        关掉保持置顶」之后，那张确认框还留在 topmost 带里 —— 而且再没有代码会去撤它
        （`_pin_topmost` 关着时只是不再排下一拍，不会主动 `-topmost False`）。

        - 关：立刻退出 topmost 带；在跑的那条 pin 链下一拍看到配置关了会自己停；
        - 开：进 topmost 带 + 补一条 pin 链（`win._see_now_pin` 防叠出第二条）。
        设置卡不在这里改档 —— 它由 `_apply_topmost` 单独管（还多一次 lift，要保持在
        自己主窗上面）。`self._dlgs` 是 `_dialogs_topmost` 登记的活弹窗表。
        """
        card = (getattr(self, "_settings", None) or {}).get("win")
        for win in list(getattr(self, "_dlgs", None) or []):
            if win is card or not self._win_alive(win):
                continue
            try:
                win.attributes("-topmost", bool(on))
            except Exception:
                pass
            if on and not getattr(win, "_see_now_pin", False):
                self._pin_topmost(win)
        self._dlgs = [w for w in (getattr(self, "_dlgs", None) or []) if self._win_alive(w)]

    def _dialogs_topmost(self, win) -> None:
        """给弹窗定级：**跟随「保持置顶」** + 永远排在自己的主窗上面。

        两层：
        - owner（Win32 的 `GWLP_HWNDPARENT`）：owned window 永远在 owner 上面，于是点
          自己的主窗不会把弹窗压住；
        - `topmost` 只看配置：关掉置顶时弹窗也退出 topmost 带，别的应用能盖住它
          （2026-11-27 要求统一；以前弹窗一律无条件 topmost）。

        **不用 Tk 的 `transient`**：它只给「Tk 自己管理」的窗设 owner，`overrideredirect`
        的窗是空操作（2026-11-27 实测 `GetWindow(GW_OWNER)=0`），还会让窗口在 master
        没映射时迟迟不 map。所以直接在窗口映射后补 Win32 owner（`_own_dialog`）。

        同时把窗口登记进 `self._dlgs`：开关可能在**弹窗开着的时候**被翻面，
        那张弹窗得跟着改档（`_follow_dialogs_topmost`），不登记就没有第二个入口能找到它。
        """
        try:
            live = [w for w in (getattr(self, "_dlgs", None) or []) if self._win_alive(w)]
            if win not in live:
                live.append(win)
            self._dlgs = live
        except Exception:
            pass
        try:
            win.attributes("-topmost", keep_on_top_enabled(self._settings_cached()))
        except Exception:
            pass
        # 有真 HWND 才能在 Win32 上设 owner；`after(60)` 等它上屏（销毁了就自己退出）
        try:
            win.after(60, lambda w=win: self._own_dialog(w))
        except Exception:
            pass

    def _own_dialog(self, win) -> None:
        """把 `win` 的 Win32 owner 设成主窗（一次性；失败就让它当普通弹窗）。"""
        try:
            if not win.winfo_exists():
                return
            u = ctypes.windll.user32
            u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            u.GetAncestor.restype = wintypes.HWND
            top = u.GetAncestor(wintypes.HWND(win.winfo_id()), 2)      # GA_ROOT
            owner = self._hwnd_root()
            if not top or not owner or int(top) == int(owner):
                return
            u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            # GWLP_HWNDPARENT = -8：设上 owner 之后 Windows 保证它排在 owner 上面
            u.SetWindowLongPtrW(wintypes.HWND(top), -8, ctypes.c_ssize_t(int(owner)))
            if not keep_on_top_enabled(self._settings_cached()):
                # owner 关系只定"相对 owner"的位置；关着置顶时补一次 lift，
                # 免得弹窗刚出来被别的普通窗压住（开着时看门狗负责）
                win.lift()
        except Exception:
            pass

    def _force_topmost(self, win) -> None:
        """把 `win` 的**顶层** HWND 顶到 topmost 带最前面 —— 只在「保持置顶」开着时。

        无边框 Toplevel 的 `attributes("-topmost")` 不保证排在同带最前：
        主窗和弹窗都在 topmost 带里，谁最后 SetWindowPos 谁在上。弹窗刚弹出来时
        主窗可能刚被看门狗顶过，于是重命名/删除框会被主窗压住（2026-11-06 实测
        「弹窗右半被底栏盖住」）。用 GetAncestor 拿 Toplevel 的真实顶层 HWND。

        关着置顶时弹窗是主窗的 owned window，排在自己主窗上面就够了；
        再 SetWindowPos(HWND_TOPMOST) 等于把开关废掉（2026-11-27 统一）。
        """
        if not keep_on_top_enabled(self._settings_cached()):
            return
        try:
            hwnd = int(win.winfo_id())
            u = ctypes.windll.user32
            top = u.GetAncestor(wintypes.HWND(hwnd), 2)   # GA_ROOT = 2
            if top:
                u.SetWindowPos(wintypes.HWND(top), wintypes.HWND(-1), 0, 0, 0, 0,
                               0x0001 | 0x0002 | 0x0010)
        except Exception:
            pass

    def _pin_topmost(self, win) -> None:
        """弹窗存续期间每 400ms 顶一次（焦点/系统事件都可能把它压到主窗下面）。

        关着置顶时不排下一拍：没有要跟主窗看门狗赛跑的 topmost 带，owner 关系已经够。

        `win._see_now_pin` 是**这条链是否已经在跑**的标记 —— 链自己 `after` 自己，
        外面看不见它在不在。没有这个标记，开关翻面时给已开弹窗补一次就叠出第二条
        400ms 链，两条链各自再续，越点越多（`_follow_dialogs_topmost` 靠它去重）。
        """
        try:
            if not win.winfo_exists():
                return
        except Exception:
            return
        if not keep_on_top_enabled(self._settings_cached()):
            try:
                win._see_now_pin = False
            except Exception:
                pass
            return
        try:
            win._see_now_pin = True
        except Exception:
            pass
        self._force_topmost(win)
        try:
            win.after(400, lambda: self._pin_topmost(win))
        except Exception:
            pass

    def _hide_dlg_alive(self) -> bool:
        w = getattr(self, "_hide_dlg", None)
        if not w:
            return False
        try:
            return bool(w.winfo_exists())
        except Exception:
            return False

    def _show_hide_confirm(self, sid: str, at) -> None:
        """确认弹窗：不可恢复 + 不动会话记录 +「我已知晓，无需提醒」。"""
        w = 460
        pad = 24
        body = ("本操作不可恢复，但不会删除\n"
                "DSH 会话里的对应记录，\n"
                "只是在这个浮窗里不再显示。")
        # 同「删除这组会话」那款：高度按正文行数算，别写死（2026-11-27）
        _f10 = self.fonts.get(10)
        # Tk 的 canvas 折行**优先断在词边界**（拉丁词/路径整段不拆），逐字量会比实际少一行；
        # 所以补一行余量 —— 2026-11-27 实测 body_h=81(3 行) 而 Tk 画了 4 行。
        body_h = _wrapped_text_height(body, _f10, w - pad * 2) + int(_f10.metrics('linespace'))
        h = max(250, pad + 34 + body_h + 112)
        x, y = place_dialog(self._x, self._y, self._geo.width, self._geo.height,
                           w, h, (self._vx, self._vy, self._vw, self._vh))
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        # 圆角是**抠出来**的（同主窗 / 设置卡）：只画圆角不抠色，压在浅色窗口上四角是黑方块
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except Exception:
            pass
        self._dialogs_topmost(win)
        win.geometry(f"{w}x{h}+{x}+{y}")
        self._hide_dlg = win
        c = tk.Canvas(win, bg=KEY, highlightthickness=0, bd=0, width=w, height=h)
        c.pack()
        c.create_polygon(self._rounded_points(0, 0, w, h, 16, 6),
                         fill="#0f1319", outline="#2a3546", smooth=True)
        c.create_text(pad, pad, text="隐藏这条气泡？", anchor="nw",
                      fill="#e6eef8", font=self.fonts.spec(14, True))
        c.create_text(pad, pad + 34, anchor="nw", fill="#9fb0c8",
                      font=self.fonts.spec(10), text=body)
        cb = (pad, h - 96, pad + 16, h - 80)
        c.create_rectangle(*cb, outline="#6b7d95", width=1, fill="#111a24")
        c.create_text(pad + 24, h - 88, text="我已知晓，无需提醒", anchor="w",
                      fill="#9fb0c8", font=self.fonts.spec(10))
        bw, bh, by = 78, 32, h - 56
        no = (w - pad - bw, by, w - pad, by + bh)
        yes = (no[0] - bw - 10, by, no[0] - 10, by + bh)
        for (bx0, b0, bx1, b1), label, tag in (((yes, "是", "hyes")),
                                               ((no, "否", "hno"))):
            c.create_polygon(self._rounded_points(bx0, b0, bx1, b1, 14, 5),
                             fill=("#17324f" if tag == "hyes" else "#000000"),
                             outline=(BTN_EDGE_ON if tag == "hyes" else BTN_EDGE),
                             smooth=True, tags=(tag,))
            c.create_text((bx0 + bx1) / 2, (b0 + b1) / 2, text=label,
                          anchor="center", fill="#ffffff",
                          font=self.fonts.spec(11, True), tags=(tag,))
        state = {"skip": False, "done": False}

        def draw_tick():
            c.delete("htick")
            if state["skip"]:
                c.create_line(cb[0] + 3, cb[1] + 8, cb[0] + 7, cb[1] + 12,
                              cb[0] + 13, cb[1] + 3, fill="#7fc4ff", width=2,
                              tags=("htick",))

        def close():
            if state["done"]:
                return
            state["done"] = True
            if getattr(self, "_hide_dlg", None) is win:
                self._hide_dlg = None
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

        def hit(box, e):
            return box[0] <= e.x <= box[2] and box[1] <= e.y <= box[3]

        def click(e):
            if hit((cb[0] - 6, cb[1] - 8, cb[0] + 140, cb[3] + 8), e):
                state["skip"] = not state["skip"]
                draw_tick()
                return
            if hit(yes, e):
                skip = state["skip"]
                close()
                if skip:
                    self._set_hide_skip(True)
                self._hide_entry(sid, at)
            elif hit(no, e):
                close()

        c.bind("<Button-1>", click)
        win.bind("<Escape>", lambda _e: close())
        try:
            win.grab_set()
        except Exception:
            pass
        try:
            win.lift()
            win.focus_force()
        except Exception:
            pass

    def _hide_entry(self, sid: str, at) -> None:
        key = msg_key(sid, at)
        try:
            with open(HID_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps({"key": key, "sid": sid, "at": at,
                                    "hid_at": int(time.time() * 1000)},
                                   ensure_ascii=False) + "\n")
        except Exception as exc:
            print("hide failed:", repr(exc), flush=True)
            self._flash_status("隐藏失败")
            return
        self._hid_sig = None
        if str(getattr(self, "_expanded", None)) == str(at):
            self._expanded = None
        try:
            self._refresh_feed()
        except Exception:
            pass
        if self._hist_alive():
            st = self._hist or {}
            try:
                if st.get("page") == "fav":
                    self._history_show_favorites()
                elif st.get("page") == "viewer":
                    self._history_show_session(st.get("sid") or "")
            except Exception:
                pass
        self._flash_status("已隐藏这条 · 会话记录没动")

    def _with_original(self, src: str, cb) -> None:
        """拿到原图再回调：本地直接读，URL 走缓存/后台下载。"""
        if not src.startswith(("http://", "https://")):
            img = self._load_original(src)
            if img is None:
                self._flash_status("读不到这张图")
                return
            cb(img)
            return
        img = getattr(self, "_orig_url", {}).get(src)
        if img is not None:
            cb(img)
            return
        self._flash_status("正在下载原图…")
        self._fetch_original(src, then=cb)

    def _copy_image(self, src: str) -> None:
        def done(img):
            try:
                ok = _set_clipboard_image(img)
            except Exception as exc:
                print("clipboard failed:", repr(exc), flush=True)
                ok = False
            self._flash_status("已复制图片" if ok else "复制失败")

        self._with_original(src, done)

    def _save_image_ui(self, src: str) -> None:
        name = os.path.basename(str(src).split("?")[0].rstrip("/")) or "image.png"
        ext = os.path.splitext(name)[1] or ".png"
        if not os.path.splitext(name)[1]:
            name += ext
        try:
            from tkinter import filedialog
            path = filedialog.asksaveasfilename(
                parent=self.root, title="保存图片", initialfile=name,
                initialdir=str(Path.home() / "Downloads"),
                defaultextension=ext)
        except Exception as exc:
            print("save dialog failed:", repr(exc), flush=True)
            self._flash_status("打不开保存框")
            return
        if not path:
            return

        def done(img):
            try:
                if not src.startswith(("http://", "https://")):
                    import shutil
                    shutil.copyfile(self._resolve_path(src), path)
                else:
                    fmt = (os.path.splitext(path)[1] or ".png").lstrip(".").upper()
                    if fmt == "JPG":
                        fmt = "JPEG"
                    img.save(path, format=fmt)
            except Exception as exc:
                print("save image failed:", repr(exc), flush=True)
                self._flash_status("保存失败")
                return
            self._flash_status(f"已保存 {os.path.basename(path)}")

        self._with_original(src, done)

    def _flash_status(self, text: str, ms: int = 2200) -> None:
        """标题栏状态位闪一句（复制/保存的结果），几秒后复原。"""
        try:
            self.feed.status = str(text)
            self._refresh_header()
        except Exception:
            return

        def clear():
            try:
                if self.feed.status == str(text):
                    self.feed.status = ""
                    self._refresh_header()
            except Exception:
                pass

        try:
            self.root.after(ms, clear)
        except Exception:
            pass

    def _viewer_alive(self) -> bool:
        v = getattr(self, "_viewer", None)
        if not v:
            return False
        try:
            return bool(v["win"].winfo_exists())
        except Exception:
            return False

    def _close_viewer(self) -> None:
        self._viewer_tip_cancel()
        v = getattr(self, "_viewer", None)
        self._viewer = None
        try:
            if v is not None:
                v["win"].destroy()
        except Exception:
            pass

    def _show_viewer(self, img, src: str) -> None:
        """无边框 Lightbox：原尺寸起，滚轮缩放、放大后拖动平移，✕ / Esc 关。

        （2026-11-06 重做）原来只会把超大图等比缩到 92% 屏、没有缩放/平移，
        4K 截图里的字根本看不清；顶栏也只有一行尺寸小字。现在：
        - 顶栏：文件名 · 原始尺寸 · 缩放百分比，右侧 ✕（判定 38×顶栏高）；
        - 滚轮以光标为锚点缩放（下限 = 适应窗口的一半，上限 400%）；
        - 双击在「适应窗口 ↔ 100%」之间切（图本身比屏小则切 200%）；
        - 图比窗口大时拖动 = 平移图片；否则拖动 = 移动窗口（顶栏拖动始终移窗）。
        """
        self._close_viewer()
        iw, ih = img.size
        title_h = self.VIEW_TOP
        pad = self.VIEW_PAD
        # 内衬要算进窗口尺寸：图片可用区 = 窗口宽 - 2*pad、窗口高 - title_h - pad
        avail_w = max(200.0, self._vw * self.VIEW_MAX - 8 - 2 * pad)
        avail_h = max(160.0, self._vh * self.VIEW_MAX - title_h - 8 - pad)
        fit = min(1.0, avail_w / max(1, iw), avail_h / max(1, ih))
        dw, dh = max(1, round(iw * fit)), max(1, round(ih * fit))
        w = int(min(avail_w + 2 * pad, max(dw + 2 * pad, self.VIEW_MIN_W)))
        h = int(title_h + min(avail_h + pad, max(dh, 120) + pad))
        x, y = place_dialog(self._x, self._y, self._geo.width, self._geo.height,
                           w, h, (self._vx, self._vy, self._vw, self._vh),
                           margin=0, y_div=2)
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        # 圆角面板（2026-11-30 和设置卡 / 弹窗统一）：KEY 底色 + 抠角。图片区有 10px 内衬，
        # 照片不会被圆角裁到；面板外那点 KEY 像素透明、点不到。
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except Exception:
            pass
        self._dialogs_topmost(win)
        win.geometry(f"{w}x{h}+{x}+{y}")
        canvas = tk.Canvas(win, bg=KEY, highlightthickness=0, bd=0,
                           width=w, height=h)
        canvas.pack(fill="both", expand=True)
        self._viewer = {"win": win, "canvas": canvas, "photo": None, "img": img,
                        "src": src, "w": w, "h": h, "title_h": title_h,
                        "scale": fit, "fit": fit, "ox": 0.0, "oy": 0.0,
                        "drag": None, "close": None, "btns": {},
                        "maxed": False, "prev": None, "hover": None}
        # 最小化不靠系统任务栏：overrideredirect 窗被 Win32 最小化后会缩成
        # 一条意义不明的标题条、还还原不回来（2026-11-06 实报），改成收成顶栏（见 `_viewer_min`）。
        self._viewer_chrome()
        self._viewer_render()
        canvas.bind("<ButtonPress-1>", self._viewer_press)
        canvas.bind("<Motion>", self._viewer_hover_move)
        canvas.bind("<B1-Motion>", self._viewer_motion)
        canvas.bind("<ButtonRelease-1>", self._viewer_release)
        canvas.bind("<MouseWheel>", self._viewer_wheel)
        canvas.bind("<Double-Button-1>", self._viewer_double)
        canvas.bind("<Leave>", self._viewer_leave)
        win.bind("<Escape>", lambda _e: self._close_viewer())
        try:
            win.focus_force()
        except Exception:
            pass
        # 主窗也是 topmost：不显式抬一次，预览窗会被压在它下面（2026-11-06 实测）
        try:
            win.lift()
        except Exception:
            pass

    def _viewer_chrome(self) -> None:
        """面板 + 顶栏：圆角边框、标题、100% / 下载 / 收起 / 最大化 / 关闭。

        2026-11-30 和悬浮窗 / 设置卡统一：圆角面板 + 1px 边、图片区 10px 内衬；
        按钮加 hover 胶囊底（之前 `"hover": None` 根本没用上，裸图标没有反馈）。
        图标仍是 PIL 超采样画的（28×28 基准），描边 / 颜色同一套。
        """
        v = getattr(self, "_viewer", None)
        if not v:
            return
        c, w, h = v["canvas"], v["w"], v["h"]
        top = v["title_h"]
        pad = self.VIEW_PAD
        c.delete("chrome")
        c.delete("vboard")
        # 底板：圆角面板 + 1px 边。角落的 KEY 像素由 -transparentcolor 抠掉。
        c.create_polygon(self._rounded_points(1, 1, w - 1, h - 1, self.VIEW_RADIUS, 10),
                         fill="#0b0f16", outline="#3a4759", width=1, smooth=True,
                         tags=("vboard",))
        # 图片区：内衬 + 1px 细边；收起态（只剩顶栏）不画
        if h > top + pad * 2:
            c.create_rectangle(pad, top + 0.5, w - pad, h - pad,
                               fill="#05080c", outline="#1d2735",
                               tags=("vboard",))
        # 顶栏分隔线（22px 留白和设置卡同款）；收起条没有下半截，不画
        if not v.get("mini"):
            c.create_line(22, top, w - 22, top, fill="#1d2735", tags=("chrome",))
        # 从左到右：100% ↓ — □ ✕（2026-11-06 用户要求）
        # 尺寸：标题条 68、按钮图标 28、槽位 68（判定范围同步 ×2）。
        keys, slot, gap = self._viewer_btn_layout(w)
        n = len(keys)
        icon = max(14, min(28, slot - 12))
        f100 = max(11, round(15 * slot / 68))
        btns = {}
        hover = v.get("hover")
        for i, key in enumerate(keys):
            cx = w - slot * (n - i) + slot // 2 - (gap if key == "100" else 0)
            btns[key] = (cx - slot // 2, 0, cx + slot // 2, top)
            if key == "100":
                # 文字按钮：常驻浅胶囊，hover 再亮一档
                c.create_polygon(
                    self._rounded_points(cx - 32, top / 2 - 16,
                                         cx + 32, top / 2 + 16, 8, 6),
                    fill=("#1c2b3d" if hover == key else "#121b26"),
                    outline="", smooth=True, tags=("chrome",))
                c.create_text(cx, top / 2, text=f"{int(round(v['scale'] * 100))}%",
                              anchor="center", fill="#cfd9e6",
                              font=self.fonts.spec(f100), tags=("chrome", "vzoom"))
                continue
            if hover == key:
                c.create_polygon(
                    self._rounded_points(cx - 24, top / 2 - 22,
                                         cx + 24, top / 2 + 22, 10, 6),
                    fill="#16202c", outline="", smooth=True, tags=("chrome",))
            c.create_image(cx, top / 2,
                           image=self._viewer_icon_photo(key, icon),
                           tags=("chrome",))
        # 缩放标签与窗口按钮之间一条细分隔线（落在加宽的那段空隙里）
        if gap:
            sx = w - slot * 4 - gap / 2
            c.create_line(sx, top * 0.24, sx, top * 0.76, fill="#2b3748",
                          width=1, tags=("chrome",))
        v["btns"] = btns
        self._viewer_title()
        # 底板压到最下、顶栏浮在最上；图片在 render 里插到两者之间
        c.tag_lower("vboard")
        c.tag_raise("chrome")

    def _viewer_btn_layout(self, w: int):
        """按钮布局：返回 (键列表, 槽位, 100% 与 ↓ 的额外间距)。

        宽窗槽 68、间距 30；窗口窄了槽缩到 44、间距缩到 18 —— 五颗始终都在，
        只是挤一点，别把 100% 藏起来让人找不到。
        **收起态只留「展开 ▾」「铺满 □」「关闭 ✕」**（2026-11-30 要的：和主对话窗那条
        一样，展开是那颗 ▾，不是点条上任意处）。
        """
        v = self._viewer
        if v is not None and v.get("mini"):
            # 收起条：展开 ▾ / 铺满 □ / 关闭 ✕（2026-11-30 定的三颗）
            return ("min", "max", "close"), 52, 18
        keys = ("100", "save", "min", "max", "close")
        slot = 68 if w >= 1000 else (52 if w >= 700 else 44)
        gap = self.VIEW_BTN_GAP if slot >= 60 else 18
        return keys, slot, gap

    def _viewer_icon_photo(self, key: str, size: int = 28):
        """抗锯齿图标（4 倍超采样再缩）：描边粗细、颜色、状态都同一套。

        颜色跟着 hover 走；`maxed` 时「最大化」换成「还原」两个方框。带缓存。
        """
        v = self._viewer
        cache = v.setdefault("icons", {})
        ck = (key, size, bool(v.get("maxed")), bool(v.get("mini")))
        hit = cache.get(ck)
        if hit is not None:
            return hit
        S = 4
        px = size * S
        img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        col = (207, 217, 230, 255)
        wd = max(2, round(size / 7)) * S
        cx = cy = px / 2
        k = size / 28.0 * S          # 以 28×28 为基准设计，按 size 缩放
        if key == "save":
            d.line([(cx, cy - 12 * k / 1.0), (cx, cy + 6 * k / 1.0)],
                   fill=col, width=wd)
            d.line([(cx - 9 * k / 1.0, cy - 3 * k / 1.0), (cx, cy + 6 * k / 1.0),
                    (cx + 9 * k / 1.0, cy - 3 * k / 1.0)], fill=col, width=wd,
                   joint="curve")
            d.line([(cx - 12 * k / 1.0, cy + 13 * k / 1.0),
                    (cx + 12 * k / 1.0, cy + 13 * k / 1.0)], fill=col, width=wd)
        elif key == "min":
            # 方向和主窗标题栏那颗三角一致：正常态=收起→▴，收起态=展开→▾。
            # 2026-11-30 指出做反了：朝下是展开、朝上才是收起。
            if v.get("mini"):
                d.line([(cx - 9 * k, cy - 4 * k), (cx, cy + 5 * k),
                        (cx + 9 * k, cy - 4 * k)],
                       fill=col, width=wd, joint="curve")
            else:
                d.line([(cx - 9 * k, cy + 4 * k), (cx, cy - 5 * k),
                        (cx + 9 * k, cy + 4 * k)],
                       fill=col, width=wd, joint="curve")
        elif key == "max":
            if v.get("maxed"):
                d.rectangle([cx - 12 * k / 1.0, cy - 12 * k / 1.0,
                             cx + 1 * k / 1.0, cy + 1 * k / 1.0],
                            outline=col, width=wd)
                d.line([(cx - 2 * k / 1.0, cy + 12 * k / 1.0),
                        (cx + 12 * k / 1.0, cy + 12 * k / 1.0),
                        (cx + 12 * k / 1.0, cy - 2 * k / 1.0)],
                       fill=col, width=wd, joint="curve")
            else:
                d.rectangle([cx - 12 * k / 1.0, cy - 12 * k / 1.0,
                             cx + 12 * k / 1.0, cy + 12 * k / 1.0],
                            outline=col, width=wd)
        elif key == "close":
            d.line([(cx - 10 * k / 1.0, cy - 10 * k / 1.0),
                    (cx + 10 * k / 1.0, cy + 10 * k / 1.0)], fill=col, width=wd)
            d.line([(cx - 10 * k / 1.0, cy + 10 * k / 1.0),
                    (cx + 10 * k / 1.0, cy - 10 * k / 1.0)], fill=col, width=wd)
        img = img.resize((size, size), Image.LANCZOS)
        ph = ImageTk.PhotoImage(img, master=v["canvas"])
        cache[ck] = ph
        return ph

    def _viewer_title(self) -> None:
        v = getattr(self, "_viewer", None)
        if not v:
            return
        c = v["canvas"]
        iw, ih = v["img"].size
        name = os.path.basename(v["src"].split("?")[0].rstrip("/")) or "图片"
        keys, slot, gap = self._viewer_btn_layout(v["w"])
        avail = max(24, v["w"] - (len(keys) * slot + gap) - 24 - 12)
        pct = int(round(v["scale"] * 100))
        if v.get("mini"):
            head, info = name, " · 已收起"
        elif avail >= 300:
            head, info = name, f" · {iw}×{ih}"
        else:
            # 窄窗只留文件名；缩放百分比在右边那颗按钮上（2026-11-30 去重）
            head, info = name, ""
        # 字号跟着可用宽度走：窄窗还用 18pt，一行只放得下三四个字（2026-11-06 实测）
        # 2026-11-30：文件名 18 加粗（原 22，比设置卡标题还大）、信息 11 灰，层级拉平。
        if avail >= 420:
            fh, fi = self.fonts.get(18, True), self.fonts.get(11)
        elif avail >= 300:
            fh, fi = self.fonts.get(15, True), self.fonts.get(11)
        else:
            fh, fi = self.fonts.get(13, True), self.fonts.get(10)
        if fh.measure(head) + fi.measure(info) > avail:
            head = self._fit_text(fh, head, max(50, avail - min(fi.measure(info), avail // 2)))
            info = self._fit_text(fi, info, max(30, avail - fh.measure(head)))
        left = 24                          # 左边留白（2026-11-30 和设置卡统一）
        c.delete("vtitle")
        c.create_text(left, v["title_h"] / 2, text=head, anchor="w",
                      fill="#ffffff", font=fh, tags=("chrome", "vtitle"))
        c.create_text(left + fh.measure(head), v["title_h"] / 2, text=info,
                      anchor="w", fill="#9fb0c8", font=fi,
                      tags=("chrome", "vtitle"))
        # 右边那颗百分比按钮显示**当前**缩放（点它回 100%）——标题里不再重复一遍
        try:
            c.itemconfigure("vzoom", text=f"{pct}%")
        except Exception:
            pass

    def _viewer_flash(self, text: str, ms: int = 2500) -> None:
        """顶栏临时顶一句提示（保存成功/失败），几秒后恢复。"""
        v = getattr(self, "_viewer", None)
        if not v:
            return
        c = v["canvas"]
        c.delete("vflash")
        c.create_text(24, v["title_h"] / 2, text=text, anchor="w",
                      fill="#9fe0a8", font=self.fonts.get(18),
                      tags=("chrome", "vflash"))
        c.itemconfigure("vtitle", state="hidden")

        def restore():
            if not self._viewer_alive():
                return
            try:
                v["canvas"].delete("vflash")
                v["canvas"].itemconfigure("vtitle", state="normal")
            except Exception:
                pass

        v["win"].after(ms, restore)

    def _viewer_min(self) -> None:
        """收起 / 还原：收起后只留一条顶栏，**拖它挪位置、点 ▾ 展开**。

        不再「点条上任意处还原」——2026-11-30 用户报：想挪它，结果点哪儿都展开。
        Win32 的 `ShowWindow(SW_MINIMIZE)` 对 overrideredirect 窗是假的 ——
        会缩成一条意义不明的标题条、也没有任务栏入口能还原（2026-11-06 实报）。
        """
        v = getattr(self, "_viewer", None)
        if not v:
            return
        self._viewer_tip_cancel()
        v["hover"] = None
        if v.get("mini"):
            w, h, _px, _py = v["mini_prev"]
            # 收起条可能被拖到别处：展开用**当前条的位置**，别跳回收起前的位置
            x, y = v["win"].winfo_x(), v["win"].winfo_y()
            v["mini"] = False
            v["w"], v["h"] = int(w), int(h)
            x = max(self._vx, min(int(x), self._vx + self._vw - v["w"] - 4))
            y = max(self._vy, min(int(y), self._vy + self._vh - v["h"] - 4))
            v["win"].geometry(f"{v['w']}x{v['h']}+{x}+{y}")
            v["canvas"].config(width=v["w"], height=v["h"])
            self._viewer_chrome()
            self._viewer_render()
        else:
            x, y = v["win"].winfo_x(), v["win"].winfo_y()
            v["mini_prev"] = (v["w"], v["h"], x, y)
            v["mini"] = True
            v["canvas"].delete("vimg")
            v["w"] = min(v["w"], 560)      # 收起成一条窄的，别横贯整屏
            v["h"] = v["title_h"]
            v["win"].geometry(f"{v['w']}x{v['h']}+{x}+{y}")
            v["canvas"].config(width=v["w"], height=v["h"])
            self._viewer_chrome()

    def _monitor_work(self, x: int, y: int):
        """点 (x, y) 所在显示器的可用区域（已扣掉任务栏）。"""
        try:
            u = ctypes.windll.user32

            class MONITORINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD),
                            ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT),
                            ("dwFlags", wintypes.DWORD)]

            hmon = u.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcWork
                return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
        return self._vx, self._vy, self._vx + self._vw, self._vy + self._vh

    def _viewer_max_toggle(self) -> None:
        """最大化 = 铺满当前显示器的可用区域（扣任务栏）；再点回到原尺寸。"""
        v = getattr(self, "_viewer", None)
        if not v:
            return
        if v.get("mini"):
            # 收起条上点「铺满」：先按条的位置还原成窗口，再走最大化
            mw, mh, _mx, _my = v["mini_prev"]
            v["mini"] = False
            v["hover"] = None
            v["w"], v["h"] = int(mw), int(mh)
            v["maxed"] = False
            v["prev"] = (v["w"], v["h"], v["win"].winfo_x(),
                         v["win"].winfo_y(), v["scale"])
        if v.get("maxed") and v.get("prev"):
            w, h, x, y, scale = v["prev"]
            v["maxed"] = False
            v["scale"] = scale
        else:
            w, h = v["w"], v["h"]
            x, y = v["win"].winfo_x(), v["win"].winfo_y()
            v["prev"] = (w, h, x, y, v["scale"])
            l, t, r, b = self._monitor_work(x + 40, y + 40)
            x, y, w, h = l, t, r - l, b - t
            v["maxed"] = True
            iw, ih = v["img"].size
            pad = self.VIEW_PAD
            v["fit"] = min(1.0, max(1.0, w - 2 * pad) / iw,
                           max(1.0, h - v["title_h"] - pad) / ih)
            v["scale"] = v["fit"]
            v["ox"] = v["oy"] = 0.0
        v["w"], v["h"] = max(200, int(w)), max(120, int(h))
        v["win"].geometry(f"{v['w']}x{v['h']}+{int(x)}+{int(y)}")
        v["canvas"].config(width=v["w"], height=v["h"])
        self._viewer_chrome()
        self._viewer_render()

    def _viewer_save(self) -> None:
        """存到本地：本地图原样复制，URL 图用缓存里的原图另存。"""
        v = getattr(self, "_viewer", None)
        if not v:
            return
        src = v["src"]
        name = os.path.basename(src.split("?")[0].rstrip("/")) or "image.png"
        ext = os.path.splitext(name)[1] or ".png"
        if not os.path.splitext(name)[1]:
            name += ext
        try:
            from tkinter import filedialog
            path = filedialog.asksaveasfilename(
                parent=v["win"], title="保存图片", initialfile=name,
                initialdir=str(Path.home() / "Downloads"),
                defaultextension=ext)
        except Exception as exc:
            self._viewer_flash(f"打不开保存框：{exc}")
            return
        if not path:
            return
        try:
            if not src.startswith(("http://", "https://")):
                import shutil
                shutil.copyfile(self._resolve_path(src), path)
            else:
                fmt = (os.path.splitext(path)[1] or ".png").lstrip(".").upper()
                if fmt == "JPG":
                    fmt = "JPEG"
                v["img"].save(path, format=fmt)
        except Exception as exc:
            self._viewer_flash(f"保存失败：{exc}")
            return
        self._viewer_flash(f"已保存：{os.path.basename(path)}")

    def _viewer_area(self) -> tuple:
        """图片可用区 (x0, y0, x1, y1)：圆角面板内衬以内（2026-11-30）。"""
        v = self._viewer
        p = self.VIEW_PAD
        return p, v["title_h"], v["w"] - p, v["h"] - p

    def _viewer_clamp(self) -> None:
        """图片比可用区小就居中；大就把偏移钳住，别拖到只剩一条边。"""
        v = self._viewer
        iw, ih = v["img"].size
        s = v["scale"]
        dw, dh = iw * s, ih * s
        x0, y0, x1, y1 = self._viewer_area()
        aw, ah = x1 - x0, y1 - y0
        v["ox"] = (x0 + (aw - dw) / 2 if dw <= aw
                   else min(float(x0), max(x1 - dw, v["ox"])))
        v["oy"] = (y0 + (ah - dh) / 2 if dh <= ah
                   else min(float(y0), max(y1 - dh, v["oy"])))

    def _viewer_render(self, fast: bool = False) -> None:
        """只裁当前可见那块再缩放：4K 图放大到 400% 也不会整张解码/上传。"""
        v = getattr(self, "_viewer", None)
        if not v:
            return
        c = v["canvas"]
        self._viewer_clamp()
        img = v["img"]
        iw, ih = img.size
        s = v["scale"]
        ox, oy = v["ox"], v["oy"]
        x0, y0, x1, y1 = self._viewer_area()
        sx0 = max(0.0, (x0 - ox) / s)
        sy0 = max(0.0, (y0 - oy) / s)
        sx1 = min(float(iw), (x1 - ox) / s)
        sy1 = min(float(ih), (y1 - oy) / s)
        if sx1 - sx0 <= 0.5 or sy1 - sy0 <= 0.5:
            c.delete("vimg")
            return
        box = (int(sx0), int(sy0),
               int(min(iw, sx1 + 1)), int(min(ih, sy1 + 1)))
        crop = img.crop(box)
        tw = max(1, round(crop.width * s))
        th = max(1, round(crop.height * s))
        if (tw, th) != crop.size:
            crop = crop.resize((tw, th),
                               Image.Resampling.BILINEAR if fast
                               else Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(crop, master=c)
        c.delete("vimg")
        c.create_image(ox + box[0] * s, oy + box[1] * s, anchor="nw",
                       image=photo, tags=("vimg",))
        v["photo"] = photo          # 不存引用的话 Tk 会把图回收成空白
        # 图片夹在底板和顶栏之间：压在 matte 上、标题/按钮之下
        if c.find_withtag("vboard"):
            c.tag_raise("vimg", "vboard")
        else:
            c.tag_raise("vimg")

    def _viewer_zoom(self, target: float, ax=None, ay=None) -> None:
        v = getattr(self, "_viewer", None)
        if not v or v.get("mini"):
            return
        lo = max(0.05, min(v["fit"], 1.0) * 0.5)
        target = max(lo, min(4.0, float(target)))
        s = v["scale"]
        if abs(target - s) < 1e-4:
            return
        x0, y0, x1, y1 = self._viewer_area()
        ax = (x0 + x1) / 2 if ax is None else ax
        ay = (y0 + y1) / 2 if ay is None else ay
        ix = (ax - v["ox"]) / s        # 光标下的图像坐标，缩放后还贴着光标
        iy = (ay - v["oy"]) / s
        v["scale"] = target
        v["ox"] = ax - ix * target
        v["oy"] = ay - iy * target
        self._viewer_render()
        self._viewer_title()

    def _viewer_wheel(self, e) -> None:
        v = getattr(self, "_viewer", None)
        if not v:
            return
        self._viewer_zoom(v["scale"] * (1.12 if e.delta > 0 else 1 / 1.12),
                          e.x, e.y)

    def _viewer_double(self, e) -> None:
        v = getattr(self, "_viewer", None)
        if not v or e.y < v["title_h"]:
            return
        fit = v["fit"]
        if abs(v["scale"] - fit) > 0.02:
            target = fit
        else:
            target = 2.0 if fit > 0.95 else 1.0
        self._viewer_zoom(target, e.x, e.y)

    def _viewer_press(self, e) -> None:
        v = getattr(self, "_viewer", None)
        if not v:
            return
        self._viewer_tip_cancel()
        for key, r in (v.get("btns") or {}).items():
            if r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
                if key == "close":
                    self._close_viewer()
                elif key == "min":
                    self._viewer_min()
                elif key == "max":
                    self._viewer_max_toggle()
                elif key == "save":
                    self._viewer_save()
                elif key == "100":
                    self._viewer_zoom(1.0)
                return
        if v.get("mini"):
            # 收起条：按住拖它挪位置；展开靠右边的 ▾（原来点哪都展开，2026-11-30 用户报）
            v["drag"] = {"mode": "move", "sx": e.x_root, "sy": e.y_root,
                         "wx": v["win"].winfo_x(), "wy": v["win"].winfo_y()}
            return
        # 边缘 / 四角：拖动改窗口大小（2026-11-06 用户要求）
        edge = self._viewer_edge_at(e.x, e.y)
        if edge:
            v["drag"] = {"mode": "resize", "edge": edge,
                         "sx": e.x_root, "sy": e.y_root,
                         "wx": v["win"].winfo_x(), "wy": v["win"].winfo_y(),
                         "ww": v["w"], "wh": v["h"]}
            try:
                v["canvas"].configure(cursor="sizing")
            except Exception:
                pass
            return
        iw, ih = v["img"].size
        s = v["scale"]
        x0, y0, x1, y1 = self._viewer_area()
        big = (iw * s > (x1 - x0) + 1) or (ih * s > (y1 - y0) + 1)
        mode = "pan" if (e.y >= v["title_h"] and big) else "move"
        v["drag"] = {"mode": mode, "sx": e.x_root, "sy": e.y_root,
                     "wx": v["win"].winfo_x(), "wy": v["win"].winfo_y(),
                     "ox": v["ox"], "oy": v["oy"]}
        if mode == "pan":
            try:
                v["canvas"].configure(cursor="fleur")
            except Exception:
                pass

    def _viewer_edge_at(self, x, y) -> str:
        """命中边缘/四角返回 "n"/"s"/"e"/"w"/"nw"...（无则空串）。"""
        v = self._viewer
        w, h = v["w"], v["h"]
        edge, corner = 12, 28
        if x <= corner and y <= corner:
            return "nw"
        if x >= w - corner and y <= corner:
            return "ne"
        if x <= corner and y >= h - corner:
            return "sw"
        if x >= w - corner and y >= h - corner:
            return "se"
        if y <= edge:
            return "n"
        if y >= h - edge:
            return "s"
        if x <= edge:
            return "w"
        if x >= w - edge:
            return "e"
        return ""

    def _viewer_resize(self, d, e) -> None:
        """按拖动方向改窗口大小；左上角反向长，右下角正向长。"""
        v = self._viewer
        now = time.time()
        if now - v.get("_rz_at", 0.0) < 0.035:      # ~28fps，别把主线程压满
            return
        v["_rz_at"] = now
        dx, dy = e.x_root - d["sx"], e.y_root - d["sy"]
        x, y, w, h = d["wx"], d["wy"], d["ww"], d["wh"]
        edge = d["edge"]
        if "e" in edge:
            w += dx
        if "w" in edge:
            w -= dx
            x += dx
        if "s" in edge:
            h += dy
        if "n" in edge:
            h -= dy
            y += dy
        w, h = max(280, w), max(160, h)
        vx, vy, vw, vh = self._vx, self._vy, self._vw, self._vh
        x = max(vx, min(x, vx + vw - 280))
        y = max(vy, min(y, vy + vh - 160))
        v["w"], v["h"] = int(w), int(h)
        v["win"].geometry(f"{v['w']}x{v['h']}+{int(x)}+{int(y)}")
        v["canvas"].config(width=v["w"], height=v["h"])
        self._viewer_chrome()
        self._viewer_render(fast=True)

    def _viewer_hover_move(self, e) -> None:
        """鼠标在顶栏上移动：维护按钮 hover 和 350ms 后的小标签。

        **必须绑 `<Motion>`**（不是 `<B1-Motion>`）——2026-11-30 第一版绑错了，真机上
        hover 永远不触发（只有调试钉住能出标签），实测报「没生效」。
        """
        v = getattr(self, "_viewer", None)
        if not v or v.get("drag"):
            return
        key = None
        if e.y < v["title_h"]:
            for k, r in (v.get("btns") or {}).items():
                if r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]:
                    key = k
                    break
        if key != v.get("hover"):
            self._viewer_tip_cancel()
            v["hover"] = key
            self._viewer_chrome()
            try:
                v["canvas"].configure(cursor="hand2" if key else "")
            except Exception:
                pass
            if key:
                try:
                    v["tip_job"] = v["win"].after(
                        350, lambda k=key: self._viewer_tip(k))
                except Exception:
                    pass

    def _viewer_motion(self, e) -> None:
        v = getattr(self, "_viewer", None)
        if not v or not v.get("drag"):
            return
        d = v["drag"]
        if d["mode"] == "resize":
            self._viewer_resize(d, e)
            return
        dx, dy = e.x_root - d["sx"], e.y_root - d["sy"]
        if d["mode"] == "move":
            v["win"].geometry(f"+{d['wx'] + dx}+{d['wy'] + dy}")
        else:
            v["ox"] = d["ox"] + dx
            v["oy"] = d["oy"] + dy
            self._viewer_render(fast=True)

    def _viewer_leave(self, _e=None) -> None:
        """指针离开窗：清掉按钮 hover 和手形光标。"""
        v = getattr(self, "_viewer", None)
        if not v:
            return
        self._viewer_tip_cancel()
        if v.get("hover") is not None:
            v["hover"] = None
            self._viewer_chrome()
        try:
            v["canvas"].configure(cursor="")
        except Exception:
            pass

    def _viewer_tip_cancel(self) -> None:
        """收掉悬浮说明标签（and 取消还没到点的 after）。"""
        v = getattr(self, "_viewer", None)
        if not v:
            return
        job = v.pop("tip_job", None)
        if job:
            try:
                v["win"].after_cancel(job)
            except Exception:
                pass
        try:
            v["canvas"].delete("vtip")
        except Exception:
            pass

    def _viewer_tip(self, key: str) -> None:
        """按钮的悬浮说明小标签（2026-11-30 要的）：画在顶栏下面，换按钮/离开就收。

        「100%」和「下载」光看图标/文字第一眼不确定是什么意思，所以五颗都配一句。
        """
        v = getattr(self, "_viewer", None)
        if not v or v.get("hover") != key or v.get("drag") or v.get("mini"):
            return
        r = (v.get("btns") or {}).get(key)
        tip = self.VIEW_TIPS.get(key)
        if not r or not tip:
            return
        if key == "max":
            tip = "还原窗口" if v.get("maxed") else "铺满屏幕"
        if key == "min":
            tip = "展开" if v.get("mini") else "收起（只留顶栏）"
        c = v["canvas"]
        f = self.fonts.get(10)
        tw, th = f.measure(tip) + 24, 26
        x1 = min(v["w"] - 8, r[2] + 6)
        x0 = max(8, x1 - tw)
        y0 = v["title_h"] + 8
        y1 = y0 + th
        c.delete("vtip")
        c.create_polygon(self._rounded_points(x0, y0, x1, y1, 8, 6),
                         fill="#16202c", outline="#2a3546", smooth=True,
                         tags=("chrome", "vtip"))
        c.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=tip,
                      fill="#dfe9f6", font=f, tags=("chrome", "vtip"))

    def _viewer_release(self, _e=None) -> None:
        v = getattr(self, "_viewer", None)
        if not v:
            return
        was = v.get("drag")
        v["drag"] = None
        try:
            v["canvas"].configure(cursor="")
        except Exception:
            pass
        if was and was.get("mode") == "resize":
            # 尺寸变了：fit 跟着重算，双击「适应」才符合新窗口
            iw, ih = v["img"].size
            v["fit"] = min(1.0, max(1, v["w"] - 8) / iw,
                           max(1, v["h"] - v["title_h"] - 8) / ih)
            self._viewer_render()
        elif was and was.get("mode") == "pan":
            self._viewer_render()      # 松手再按 LANCZOS 出一张清晰的

    # ---- 关闭 / 隐藏 ----

    def _show_restart_close_confirm(self) -> None:
        """排队重启时关窗：先问一句（2026-12-06 用户要求）。

        文案逐字保留：关窗会杀掉等待线程；重新开窗后由启动接管继续。
        只在 `queued` / `waiting-idle` 时弹；已经在动进程的相位不弹（拦不住）。
        """
        w, h = 520, 210
        x, y = place_dialog(self._x, self._y, self._geo.width, self._geo.height,
                            w, h, (self._vx, self._vy, self._vw, self._vh))
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except Exception:
            pass
        self._dialogs_topmost(win)
        win.geometry(f"{w}x{h}+{x}+{y}")
        c = tk.Canvas(win, bg=KEY, highlightthickness=0, bd=0, width=w, height=h)
        c.pack()
        c.create_polygon(self._rounded_points(0, 0, w, h, 16, 6),
                         fill="#0f1319", outline="#2a3546", smooth=True)
        c.create_text(24, 22, text="关窗前确认", anchor="nw",
                      fill="#e6eef8", font=self.fonts.spec(14, True))
        body = ("已经通过悬浮窗排队重启dsh，关窗后需要重新开窗才能继续自动重启dsh，"
                "是否确认关闭？")
        c.create_text(24, 58, anchor="nw", fill="#9fb0c8",
                      font=self.fonts.spec(10), width=w - 48, text=body)
        bw, bh, by = 78, 32, h - 52
        no = (w - 24 - bw, by, w - 24, by + bh)
        yes = (no[0] - bw - 10, by, no[0] - 10, by + bh)
        for (bx0, b0, bx1, b1), label, tag in (((yes, "关闭", "rcyes"), (no, "取消", "rcno"))):
            c.create_polygon(self._rounded_points(bx0, b0, bx1, b1, 14, 5),
                             fill=("#17324f" if tag == "rcyes" else "#000000"),
                             outline=(BTN_EDGE_ON if tag == "rcyes" else BTN_EDGE),
                             smooth=True, tags=(tag,))
            c.create_text((bx0 + bx1) / 2, (b0 + b1) / 2, text=label, anchor="center",
                          fill="#ffffff", font=self.fonts.spec(11, True), tags=(tag,))

        def done(close: bool) -> None:
            try:
                win.destroy()
            except Exception:
                pass
            if close:
                # 防递归：_close 再跑一遍时会看到这个标志，跳过确认直接走关闭流程。
                self._close_confirmed = True
                self.root.after(0, self._close)

        c.tag_bind("rcyes", "<Button-1>", lambda _e: done(True))
        c.tag_bind("rcno", "<Button-1>", lambda _e: done(False))

    def _close(self, _e=None):
        # 排队重启中关窗：先确认（2026-12-06 用户要求）。确认后 `_close_confirmed`
        # 为真，再进来时跳过这一问，直接走原关闭流程。
        if not getattr(self, "_close_confirmed", False):
            try:
                if self._restart_phase() in ("queued", "waiting-idle"):
                    self._show_restart_close_confirm()
                    return "break"
            except Exception:
                pass
        # **留一张「是我关的」字条**（2026-12-06）：插件靠它区分「用户点 ✕」和
        # 「进程被杀 / 被 `see-window.mjs --force` 重开」。后者以前也被当成"用户不看了"，
        # 会落一条挂断说明并 `hangUp()`，之后 `watch` 一律被硬闸拦 —— 重开一次窗，
        # 这个会话就再也回不来了。没有字条的"窗没了"只停采集、不挂断。
        try:
            (cache_dir() / "window-bye.json").write_text(
                json.dumps({"at": int(time.time() * 1000), "why": "user-close"}),
                encoding="utf-8")
        except Exception:
            pass
        # 预览窗 / 设置卡都是独立 Toplevel：主窗关掉时必须一起走，否则留一张图/一块面板挂在桌面上
        self._close_viewer()
        self._close_settings()
        was_strip = getattr(self, "_strip_active", False)
        self._strip_shutdown()
        self._panel_shutdown()
        try:
            if was_strip:
                self._save_geometry_strip()
            else:
                self._save_geometry()
            self._stop_mic()
            self._stop.set()
            self._pause.set()
            self._set_exclude(False)
            self._worker.join(timeout=0.3)
            try:
                self._renderer.close()
            except Exception:
                pass
            ctypes.windll.winmm.timeEndPeriod(1)
        finally:
            self.root.destroy()
        return "break"

    # ---- 边缘缩放 / 拖动 ----

    def _edge_at(self, x, y):
        w, h = self.root.winfo_width(), self.root.winfo_height()
        # 圆角是透明的，鼠标落在最外侧时命中的是 DWM 非客户区；
        # 命中带放宽到 20px，用户不必精确到 1px 也能拖边缘/四角。
        edge, corner = 20, 32
        if x <= corner and y <= corner:
            return "nw"
        if x >= w - corner and y <= corner:
            return "ne"
        if x <= corner and y >= h - corner:
            return "sw"
        if x >= w - corner and y >= h - corner:
            return "se"
        if y <= edge:
            return None          # 顶部中间只拖动，不缩放
        if x <= edge:
            return "w"
        if x >= w - edge:
            return "e"
        if y >= h - edge:
            return "s"
        return None

    @staticmethod
    def _cursor_for(mode):
        return {"nw": "size_nw_se", "se": "size_nw_se",
                "ne": "size_ne_sw", "sw": "size_ne_sw",
                "w": "size_we", "e": "size_we",
                "n": "size_ns", "s": "size_ns"}.get(mode, "")

    def _hover(self, e):
        if self._resize:
            return
        try:
            mode = self._edge_at(e.x, e.y)
            # 悬停在气泡文字上换成 I 型光标：提示"这里能拖选"（2026-11-10）
            # 悬停在可点的投递胶囊上换成手形（提示「可以点开看原因」，2026-12-24）
            _tip_hit = self._hits.pick("sendstate", e.x, e.y)[0]
            if not mode and _tip_hit:
                self.canvas.config(cursor="hand2")
            elif not mode and self._sel_line_at(e.x, e.y) is not None:
                self.canvas.config(cursor="xterm")
            else:
                self.canvas.config(cursor=self._cursor_for(mode))
        except Exception:
            pass

    def _leave(self, _e):
        if not self._resize:
            self.canvas.config(cursor="")

    def _toggle_expand(self, key) -> None:
        """点气泡右下角的「展开 / 收回」：一次只展开一条，收起后回到两行摘要。"""
        # 展开/收回会换成"整条 vs 两行摘要"两种展示文本，旧偏移不再对应同一段字
        self._hide_delivery_tip()
        self._clear_sel()
        if str(self._expanded) == str(key):
            self._collapse_expanded()        # 收回：回到展开前的位置
            return
        # 记住展开前的列表位置，收起时还原（否则一收就跳回最顶端）
        self._saved_scroll = self._scroll_px
        self._saved_follow = getattr(self, "_follow_bottom", True)
        self._scroll_px = 0
        self._scroll_target = 0
        self._expanded = key
        self._expand_offset = 0
        self._expand_max = 0
        try:
            if self.FEED_LIST:
                self._redraw_feed_layer(None)
            else:
                self._layout()
        except Exception as exc:
            print("expand layout failed:", repr(exc), flush=True)
        self._after_expand_change()

    def _collapse_expanded(self, to_latest: bool = False) -> bool:
        """把「展开某条气泡」收回来；返回这次是否真的从展开态退出。

        `to_latest=True`（发新话时）：收完直接贴到底部，不还原展开前的位置 ——
        用户 2026-11-09 要求「发出去就跳到最新消息」。
        默认（点「收回」）：还原到展开前的滚动位置。
        """
        if self._expanded is None:
            return False
        self._hide_delivery_tip()
        self._clear_sel()
        self._expanded = None
        self._expand_offset = 0
        self._expand_max = 0
        if to_latest:
            self._follow_bottom = True
            self._new_below = False
            self._scroll_px = 0      # `_redraw_feed_layer` 会按「贴底」重设偏移
            self._scroll_target = 0
        restore = None if to_latest else getattr(self, "_saved_scroll", 0)
        try:
            if self.FEED_LIST:
                self._redraw_feed_layer(restore)
            else:
                self._layout()
        except Exception as exc:
            print("collapse expanded failed:", repr(exc), flush=True)
        self._after_expand_change()
        return True

    def _after_expand_change(self) -> None:
        """展开/收起之后标题栏与「收回」胶囊要跟着重排（两边共用）。"""
        try:
            # 展开/收起会改变标题栏要不要给「收回」让位，必须重排一次标题栏
            self._refresh_header()
        except Exception:
            pass
        try:
            self._refresh_chip()
        except Exception:
            pass

    def _press(self, e):
        # 每次按下都清掉上一把的拖动目标。点一下（没走到底下的拖动分支）时
        # `_release` 会读 `_drag_target`；它若残留着上一把拖动的目标，松手就把
        # 窗搬回上一次拖动的位置（2026-12-07 日志实锤：点设置按钮后主窗被搬回
        # 23:03:50 的位置，来回跳了三次）。
        self._drag_target = None
        # 点在折叠条上 = 点在这对窗上：先让垫板跟上（两窗模式下 Tk 被激活时
        # 垫板不会自己动，见 `_raise_strip_pair`）。
        self._raise_strip_pair()
        self._close_img_menu()
        # 投递状态胶囊：整枚胶囊是命中区（只有 failed/unknown 带原因时才有）→ 开/关提示卡。
        # 必须在任何拖动 / 选中 / 输入判定之前处理并 return，不设 `_drag_target`。
        _tip_hit, _tip_key = self._hits.pick("sendstate", e.x, e.y)
        if (_tip_hit and not getattr(self, "_collapsed", False)
                and not getattr(self, "_hidden", False)):
            self._toggle_delivery_tip(_tip_key)
            return
        self._hide_delivery_tip()     # 点别处：先收掉上次的提示卡
        # 点在主窗上 = 点在设置卡外面（卡片是独立 Toplevel，命中不会走到这儿）。
        # 卡片自己不绑 FocusOut 自动关（那样会「闪一下就没了」），靠这一条收。
        # **但点在标题栏那颗【本插件设置】上不算"外面"**：那一下要留给下面那个 toggle
        #（2026-11-19 用户要求：再点一次应该收起，而不是重开）。2026-12-06 改到标题栏之后，
        # 判定矩形也换成标题栏那颗的 —— 原来挂在输入行最右那颗胶囊上（那颗已经没了）。
        _on_set_btn = self._hits.hit("setbtn", e.x, e.y)
        if getattr(self, "_settings", None) and not _on_set_btn:
            self._close_settings()
        self._sel_drag = False
        # 标题栏 ▴/▾ 与 ✕：整块矩形判定（2026-11-06 用户要求判定范围同步加大）
        if self._hits.hit("title_close", e.x, e.y):
            self._close()
            return
        if self._hits.hit("title_tri", e.x, e.y):
            self.toggle_collapse()
            return
        # 先看有没有点中气泡上的「展开 / 收回」按钮
        _hit, key = self._hits.pick("btn", e.x, e.y)
        if _hit:
            self._toggle_expand(key)
            return
        # 点气泡里的图片：原尺寸预览（2026-11-06）
        _hit, src = self._hits.pick("img", e.x, e.y)
        if _hit and src:
            self._open_image(src)
            return
        # 收起态「新消息」气泡里的图片：同样原尺寸预览
        _hit, src = self._hits.pick("notif_img", e.x, e.y)
        if _hit and src:
            self._open_image(src)
            return
        # 「回到最新」（2026-11-06 用户要求 ②）
        if self._hits.hit("jump", e.x, e.y):
            self._jump_to_latest()
            return
        # 底部那一栏【历史记录】：开/关回顾列表
        if self._hits.hit("history", e.x, e.y):
            self._toggle_history()
            return
        # 标题栏那颗【本插件设置】（2026-12-06 从「关联变更」改过来）：
        # 开着就收起，没开就打开。关联变更多了一行输入，挪进卡片里了。
        if self._hits.hit("setbtn", e.x, e.y):
            if getattr(self, "_settings", None):
                self._close_settings()
            else:
                self._open_settings()
            return
        # 标题栏那颗「收回」
        if self._hits.hit("collapse", e.x, e.y):
            self._toggle_expand(self._expanded)
            return
        # 每次按下先把屏幕布局重新读一遍：拖动前插/拔显示器也能立刻生效
        self._sync_screens()
        # 麦克风图标画在玻璃里，不在 Canvas 上单独建控件；点它不能当拖窗
        mx, my = self._geo.mic_pos
        if abs(e.x - (mx + MIC_SIZE // 2)) <= 22 and abs(e.y - (my + MIC_SIZE // 2)) <= 22:
            self._toggle_mic()
            return
        if self._point_in_input(e.x, e.y):
            self._input_press(e)
            return
        # 气泡文字：按在字上 = 拖选（Shift+点扩选）；按在别处 = 照旧拖窗。
        # 2026-11-10 用户选的分工 A：只有文字行抢这个手势，气泡边缘/空隙不抢。
        if self._sel_begin(e.x, e.y, extend=bool(e.state & 0x1)):
            return
        self._clear_sel()
        mode = self._edge_at(e.x, e.y)
        if mode:
            w0, h0 = self.root.winfo_width(), self.root.winfo_height()
            # 拿不到真实尺寸都别开始缩放：`_motion` / `_release` 里的 `max(MIN_*, …)` 会把异常值
            # 洗成「合法的小尺寸」，再经 `_save_geometry` 写进配置 —— 「点一下边框就缩到 480x420」
            # 那个现象就是这么来的。判据只收「还没映射」和「尺寸是 Tk 的未映射值 1」这两种：
            # 收起态本来就可能比 MIN_H 矮（那时拖边改的是气泡封顶高度），按 MIN 拦会把这个正常
            # 功能一起废掉。
            if (not self.root.winfo_ismapped()) or w0 <= 1 or h0 <= 1:
                print(f"[resize] refuse start size={w0}x{h0} mode={mode} "
                      f"mapped={self.root.winfo_ismapped()}", flush=True)
                return
            self._resize = (mode, e.x_root, e.y_root,
                            self.root.winfo_x(), self.root.winfo_y(), w0, h0)
            # 新手势开始就清掉上一次的目标：`_release` 会无条件读 `_resize_target`，
            # 上一次手势没走到 release（中断 / 异常）时旧值会被这一次误用。
            self._resize_target = None
            self._drag = None
            self._preview_size = (0, 0)
            self._pause.set()
            return
        # 2026-12-07：拖动不是「点中输入框」，先把隐藏 Entry 的焦点交回 root。
        # 否则窗一被激活，Tk 把焦点还给它，输入框就自己展开（用户实报）。
        # 只在这一支里收：拖边缩放要按当前窗口高度算起点，半路塌掉 46px 会把拖拽算歪。
        self._blur_input()
        if TRACE:
            try:
                _fg = int(_u.GetForegroundWindow() or 0)
            except Exception:
                _fg = 0
            print("[press]", (int(e.x_root), int(e.y_root)),
                  f"fg={_fg} tk={self._hwnd_root()} "
                  f"collapsed={self._collapsed} topmost={self._topmost_on}",
                  time.strftime("%H:%M:%S"), flush=True)
            self._trace_press_at = time.perf_counter()
            self._trace_moves = 0
        self._drag = (e.x_root - self.root.winfo_x(),
                      e.y_root - self.root.winfo_y())
        # **每次按下都要清掉上一次的拖动目标**：没有鼠标移动的点击（松手事件照样来）
        # 会走到 `_release`，那里若还留着上一把的 `_drag_target`，就会把窗搬回上一次
        # 拖动的位置 —— 用户看到的是「点一下就弹回原位」（2026-12-07 实报）。
        self._drag_target = None
        self._press_root = (e.x_root, e.y_root)
        self._applied_x = self.root.winfo_x()
        self._applied_y = self.root.winfo_y()
        # 拖动期间**停掉抓屏线程**：背景只是"窗后面那张模糊"，跟着手走的是窗口本身，
        # 不需要每帧重抓重合成。以前这里不停，一次拖动就是几十次全窗抓屏+合成，
        # 用户体感就是掉帧（2026-11-05 实报）。松手后 `_release` 再恢复。
        self._pause.set()
        if self._collapsed:
            self._start_drag_grab()

    def _motion(self, e):
        if getattr(self, "_feed_sel_drag", False):
            # 主窗选字：先按鼠标位置扩选；停在视口上下边缘时自己滚，滚完再补一次
            self._sel_extend(e.x, e.y)
            if self._sel_autoscroll(e.y):
                vt, vb = self._view
                self._sel_extend(e.x, max(vt, min(vb - 1, e.y)))
                try:
                    self.root.after(45, self._sel_edge_tick)
                except Exception:
                    pass
            return
        if getattr(self, "_sel_drag", False):
            self._input_select_to(e.x, getattr(e, "y", None))
            return
        if self._resize:
            mode, sx, sy, x0, y0, w0, h0 = self._resize
            dx, dy = e.x_root - sx, e.y_root - sy
            nw, nh, nx, ny = w0, h0, x0, y0
            # 缩放边界 = 虚拟桌面（多显示器），不是主屏
            vx, vy, vw, vh = self._vx, self._vy, self._vw, self._vh
            if "e" in mode:
                nw = max(MIN_W, min(max(MIN_W, vx + vw - x0), w0 + dx))
            if "w" in mode:
                nw = max(MIN_W, min(max(MIN_W, x0 + w0 - vx), w0 - dx))
                nx = x0 + w0 - nw
            if "s" in mode:
                nh = max(MIN_H, min(max(MIN_H, vy + vh - y0), h0 + dy))
            if "n" in mode:
                nh = max(MIN_H, min(max(MIN_H, y0 + h0 - vy), h0 - dy))
                ny = y0 + h0 - nh
            nx = max(vx, min(nx, max(vx, vx + vw - nw)))
            ny = max(vy, min(ny, max(vy, vy + vh - nh)))
            # 合并尺寸变更：鼠标事件 ~100Hz，而分层窗口改一次尺寸本身就要几十毫秒。
            # 每次都发 `geometry` 只会让队列越堆越长 —— 表现是"帧率看着有 20，但窗口落后手 1 秒"
            # （2026-11-05 实报）。这里按 60ms 合并：丢掉中间帧，永远应用最新的目标尺寸。
            self._resize_target = (nw, nh, nx, ny)
            now = time.time()
            if now - getattr(self, "_resize_apply_at", 0.0) >= 0.06:
                self._resize_apply_at = now
                self.root.geometry(f"{nw}x{nh}+{nx}+{ny}")
                if now - self._preview_at >= 0.04:
                    self._preview_at = now
                    self._preview_resize(nw, nh)
            return
        if self._drag:
            if TRACE:
                self._trace_moves = getattr(self, "_trace_moves", 0) + 1
                _t0p = getattr(self, "_trace_press_at", 0.0)
                if self._trace_moves == 1 and _t0p:
                    print("[motion] first %.1fms"
                          % ((time.perf_counter() - _t0p) * 1000),
                          time.strftime("%H:%M:%S"), flush=True)
            # 记一次"真的拖过"：`_edit_title` 靠它把「拖完再点一下」排除在双击之外。
            pr = getattr(self, "_press_root", None)
            if pr and max(abs(e.x_root - pr[0]), abs(e.y_root - pr[1])) > 3:
                self._drag_moved_at = time.time()
            # 拖到屏幕外时窗口坐标会变负，抓屏区域随之越界（高度算出负数），
            # 背景永远画不出来 —— 表现为花屏。必须钳位。
            # 边界是虚拟桌面而不是主屏：第二块屏在主屏左边时坐标本来就是负的，
            # 老代码 max(0, …) 等于把窗口钉死在一块屏里。
            vx, vy, vw, vh = self._vx, self._vy, self._vw, self._vh
            nx = e.x_root - self._drag[0]
            ny = e.y_root - self._drag[1]
            nx = max(vx, min(nx, max(vx, vx + vw - self.root.winfo_width())))
            ny = max(vy, min(ny, max(vy, vy + vh - self.root.winfo_height())))
            self._drag_target = (nx, ny)
            if self._collapsed:
                # 手拖时鼠标事件是上百 Hz、每步可能只有 1px；半透明条里内容钉在桌面上，
                # 窗口 1px 抖一下、内容反向抖一下，看起来就是"抖动被放大"。
                # 只吃掉 1px 的抖动：不合并、不节流 —— 骤然加速时每个事件都立刻应用，
                # 否则窗口会比手慢半拍（2026-11-06 实报「加速拖动还是有延迟」）。
                if (abs(nx - getattr(self, "_applied_x", nx)) < 2
                        and abs(ny - getattr(self, "_applied_y", ny)) < 2):
                    return
            if self._collapsed and self._two_window_mode():
                # 两窗模式：内容窗也走 SetWindowPos，和垫板在同一个鼠标事件里到位。
                # `root.geometry` 要排进 Tcl 队列，快速拖时垫板先走、文字/图标在后面追
                # （2026-12-07 实报；垫板走的是 SetWindowPos，见 collapsed_panel.move_to）。
                # 松手时 _release 还会再发一次 geometry，把 Tk 记的坐标校准回真实位置。
                self._x, self._y = nx, ny
                self._place_now()
            else:
                self.root.geometry(f"+{nx}+{ny}")
            self._applied_x, self._applied_y = nx, ny
            if self._collapsed:
                self._move_collapsed_backdrop(nx, ny)
                _t0f = time.perf_counter()
                self._panel_follow(nx, ny)
                if TRACE:
                    _dtf = (time.perf_counter() - _t0f) * 1000
                    if _dtf > 20:
                        print("[motion] panel_follow %.1fms" % _dtf,
                              time.strftime("%H:%M:%S"), flush=True)

    def _release(self, e):
        t0 = time.perf_counter()
        if TRACE and getattr(self, "_drag", None):
            print("[release]", f"moves={getattr(self, '_trace_moves', 0)}",
                  "%.0fms" % ((t0 - getattr(self, "_trace_press_at", t0)) * 1000),
                  time.strftime("%H:%M:%S"), flush=True)
        if getattr(self, "_feed_sel_drag", False):
            self._sel_finish()
            return
        if getattr(self, "_sel_drag", False):
            # 鼠标框选结束：把选区推进隐藏 Entry，后续打字才能整段替换
            self._sel_drag = False
            sel = getattr(self, "_sel", None)
            if sel:
                try:
                    self._entry.selection_range(sel[0], sel[1])
                    self._entry.icursor(sel[1])
                except Exception:
                    pass
        if self._resize:
            target = getattr(self, "_resize_target", None)
            # 抓幽灵：把这一次缩放事务的全部输入留一行。2026-12-13 那次「点一下边框就缩到
            # 480x420」至今没能稳定复现；下次再现时，只有这条能把「按下读到的尺寸 / 有没有
            # motion 生成 target / 实时尺寸 / 用户态高度 / 映射状态 / 下限有没有被触发」一次对上。
            # `clamp=True` 就是有值被 `max(MIN_*, …)` 洗成下限了。
            try:
                w_now, h_now = self.root.winfo_width(), self.root.winfo_height()
                print(f"[resize] release mode={self._resize[0]} "
                      f"start={self._resize[5]}x{self._resize[6]} target={target} "
                      f"actual={w_now}x{h_now} geom={self.root.winfo_geometry()} "
                      f"saved_h={getattr(self, '_saved_h', None)} "
                      f"pad={getattr(self, '_pad', 0)} extra={getattr(self, '_input_extra', 0)} "
                      f"mapped={self.root.winfo_ismapped()} "
                      f"clamp={w_now < MIN_W or h_now < MIN_H}", flush=True)
            except Exception:
                pass
            if target:
                # 合并节流会丢掉最后一帧，松手时把最终尺寸补上
                self.root.geometry(f"{target[0]}x{target[1]}+{target[2]}+{target[3]}")
            self._resize = None
            self._resize_target = None
            self._resize_apply_at = 0.0
            self._preview_at = 0.0
            self._preview_size = (0, 0)
            self.root.update_idletasks()
            t1 = time.perf_counter()
            self._rebuild(max(MIN_W, self.root.winfo_width()),
                          max(MIN_H, self.root.winfo_height()))
            t2 = time.perf_counter()
            self._sync_pos()
            if not self._collapsed:
                # 展开态拖边改的就是用户态高度：先更新 `_saved_h` 再记账（收起态
                # 拖边只是这次气泡的封顶高度 `_notif_cap_override`，不动用户态高度）
                pad = getattr(self, "_pad", 0)
                # 输入框展开的那一截不是用户态高度（2026-12-06）：拖边时窗高里含着它
                extra = getattr(self, "_input_extra", 0)
                self._saved_h = max(MIN_H, self.root.winfo_height() - pad - extra)
                if pad:
                    # 输入行开着时拖边：关输入行要回到同一个用户态高度
                    self._base_h = self._saved_h
            self._save_geometry()     # 拖完就记账：下次重启（插件拉起也算）回到同一处
            if self._collapsed:
                # 收起态手动拖高了：这一次的气泡按拖出来的高度重排（不写回展开高度）
                self._notif_cap_override = max(200, self.root.winfo_height())
                if getattr(self, "_notif_msg", None) is not None:
                    try:
                        self._layout_notification()
                    except Exception:
                        pass
            self._hover(e)
            if TRACE:
                print(f"[trace] release idle={(t1 - t0) * 1000:.1f}ms "
                      f"rebuild={(t2 - t1) * 1000:.1f}ms "
                      f"tail={(time.perf_counter() - t2) * 1000:.1f}ms",
                      flush=True)
            return
        # 拖动结束：恢复抓屏线程，让它按新位置重新抓背景
        # **只有本次按下真的进入过拖动才校准**：点一下时 `_drag_target` 可能残留
        # 上一把的值，拿它搬窗就是把窗拽回旧位置（2026-12-07 实锤）。
        had_drag = getattr(self, "_drag", None) is not None
        target = getattr(self, "_drag_target", None)
        if TRACE and (had_drag or target is not None):
            print("[release-tail]", f"had_drag={had_drag} target={target}",
                  time.strftime("%H:%M:%S"), flush=True)
        self._drag = None
        self._drag_target = None
        if had_drag and target is not None and self._collapsed:
            try:                       # 合并/死区可能吞掉最后几帧，松手补到最终位置
                self._set_tk_pos(target[0], target[1])
                self._panel_follow(target[0], target[1])
            except Exception:
                pass
            self._hold_pos(target[0], target[1])
        self._sync_pos()
        self._save_geometry()
        self._pause.clear()
        if self._collapsed:
            self._refresh_collapsed(force=True)

    def _escape(self, _e=None):
        """Esc：清气泡选区 → 关看图窗。

        **不关整窗**（2026-11-30 定：没必要让 Esc 关悬浮窗；关窗只走标题栏 ✕）。
        设置卡自己绑了 Esc（卡片是独立 Toplevel）。
        """
        if getattr(self, "_delivery_tip", None) is not None:
            self._hide_delivery_tip()
            return "break"
        if self._clear_sel():
            return "break"
        if self._viewer_alive():
            self._close_viewer()
            return "break"
        return "break"

    def run(self):
        self.root.bind("<Escape>", self._escape)
        # Alt+F4 / 任务栏「关闭」也走 `_close()`：那条路才会留「是我关的」字条
        #（2026-12-06，见 `_close` 里写 window-bye.json 那一段）。
        try:
            self.root.protocol("WM_DELETE_WINDOW", self._close)
        except Exception:
            pass
        self.root.after(1000, self._price_tick)     # 价格时段标签：跨期/倒计时
        self.root.bind("<MouseWheel>", self._wheel)
        # 焦点不在输入框时也能贴图（root 级兜底；Entry 有焦点时走 Entry 那条）
        self.root.bind("<Control-v>", self._paste_image)
        self.root.bind("<Control-V>", self._paste_image)
        # 复制气泡选区（2026-11-10）：Ctrl+C 和 Windows 惯例的 Ctrl+Insert 都认；
        # 输入栏有焦点时 `_copy_selection` 会主动让位给 Entry 自己的复制。
        self.root.bind("<Control-c>", self._copy_selection)
        self.root.bind("<Control-C>", self._copy_selection)
        self.root.bind("<Control-Insert>", self._copy_selection)
        self.root.bind("<Motion>", self._hover, add="+")
        self.root.bind("<Leave>", self._leave, add="+")
        # 点到窗外（窗失焦）也收掉投递提示卡（2026-12-24）；不拦截，照常冒泡
        self.root.bind("<FocusOut>", lambda _e: self._hide_delivery_tip(), add="+")
        self.root.bind("<ButtonPress-1>", self._press, add="+")
        self.root.bind("<Button-3>", self._img_menu_open, add="+")
        self.root.bind("<B1-Motion>", self._motion, add="+")
        self.root.bind("<ButtonRelease-1>", self._release, add="+")
        # 输入光标闪烁（2026-11-06：用户说光标太不显眼）
        try:
            self.root.after(520, self._caret_tick)
        except Exception:
            pass
        self.root.mainloop()


if __name__ == "__main__":
    LiveGlass().run()
