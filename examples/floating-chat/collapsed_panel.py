# -*- coding: utf-8 -*-
"""collapsed_panel.py — 折叠条背后的无文字 layered 垫板（两窗方案，2026-12-07）。

旧 Tk 折叠条把「玻璃」和「内容」画在同一张画布上：玻璃是抓屏垫图，拖动时后台每
40ms 重抓、每 ~80ms 重传整张图。这里把玻璃拆出去：垫板是一扇独立的
`WS_EX_LAYERED` 窗，画固定磨砂材料，垫在 Tk 折叠条**下面**；Tk 画布底色本来就是
KEY（`-transparentcolor`），抠掉的地方正好露出垫板。

职责边界：

- 垫板不画任何字、按钮、图标。名字 / 条数 / 会话 ID / 设置入口 / ▾ / ✕ / 气泡内容
  全部仍归 Tk 折叠条 —— 这里只补背景，做不到「重画条内容」。
- 垫板只画两块形状：标题条玻璃（slab）+（可选）新消息气泡底板。
- KEY 像素的点击会穿透到垫板：落在 ▾ / ✕ 的放大判定区（由 Tk 传进来）回
  `panel_expand` / `panel_close`，其余位置开始拖动。拖动时垫板先动，Tk 窗用
  `SWP_ASYNCWINDOWPOS` 跟上（不抢焦点、不阻塞 Tk 主线程）。
"""
import ctypes
import os
import time
from ctypes import wintypes

from PIL import Image, ImageDraw

import collapsed_strip as core

# 拖动链路的调试 trace（`DSH_SEE_TRACE=1` 才开）：按下时的前台句柄、capture 有没有
# 拿到/被谁抢、第一帧 mousemove 距按下的毫秒数、跨线程批量移动的耗时与落点。
TRACE = os.environ.get("DSH_SEE_TRACE") == "1"

user32 = core.user32

SWP_NOZORDER = 0x0004
SWP_ASYNCWINDOWPOS = 0x4000
SWP_FRAMECHANGED = 0x0020
SW_SHOWNOACTIVATE = 4
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
WM_MOUSEACTIVATE = 0x0021
MA_ACTIVATE = 1
MA_NOACTIVATE = 3
GWL_EXSTYLE = -20
GW_HWNDNEXT = 2
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
# 垫板每 ~120ms 自查一次是否还紧贴在 Tk 内容窗后面；30ms 的 WM_TIMER 已经在了，
# 没必要每拍都问一次 z 序。
ZCHECK_SEC = 0.12

PANEL_ALPHA = 210           # 垫板不透明度：原型实测 210 时文字仍清晰、桌面还能透
SLAB_RADIUS = 22
NOTIF_RADIUS = 22
NOTIF_BLUE = (26, 46, 84)   # 和主窗 DSH 气泡同色 #1a2e54
# 原设计是 128（50%）：那时底下垫着一层**模糊过的**桌面，透一点没关系。两窗方案
# 下面没有模糊层，128 会把没模糊的桌面直接透进气泡，白字压在建筑/水面上读不清；
# 200 相当于 78% 不透明，桌面还剩一点，字始终能读。
NOTIF_ALPHA = 200

user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                wintypes.UINT]
user32.SetWindowPos.restype = wintypes.BOOL
user32.SetCapture.argtypes = [wintypes.HWND]
user32.SetCapture.restype = wintypes.HWND
user32.ReleaseCapture.argtypes = []
user32.ReleaseCapture.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowLongW.restype = ctypes.c_long
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.BeginDeferWindowPos.argtypes = [ctypes.c_int]
user32.BeginDeferWindowPos.restype = wintypes.HANDLE
user32.DeferWindowPos.argtypes = [wintypes.HANDLE, wintypes.HWND, wintypes.HWND,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, wintypes.UINT]
user32.DeferWindowPos.restype = wintypes.HANDLE
user32.EndDeferWindowPos.argtypes = [wintypes.HANDLE]
user32.EndDeferWindowPos.restype = wintypes.BOOL


def panel_image(width: int, height: int, slab, bubble=None,
                alpha: int = PANEL_ALPHA) -> Image.Image:
    """纯 PIL：垫板位图（RGBA）。不建窗口，测试直接调它。

    `slab` / `bubble` 是窗口内的 (x0, y0, x1, y1)；形状外全透明。
    """
    width, height = max(1, int(width)), max(1, int(height))
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    try:
        x0, y0, x1, y1 = (int(v) for v in slab)
    except Exception:
        x0, y0, x1, y1 = 12, 12, width - 12, 66
    x1 = max(x0 + 1, x1)
    y1 = max(y0 + 1, y1)
    cw, ch = x1 - x0, y1 - y0
    mat = core._material(cw, ch)
    dark = Image.blend(mat, Image.new("RGB", (cw, ch), (8, 10, 14)), 0.42)
    mask = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, cw - 1, ch - 1),
                                           radius=SLAB_RADIUS, fill=alpha)
    img.paste(dark, (x0, y0), mask)
    d = ImageDraw.Draw(img, "RGBA")
    d.rounded_rectangle((x0, y0, x1 - 1, y1 - 1), radius=SLAB_RADIUS,
                        outline=(255, 255, 255, 55), width=1)
    if bubble:
        try:
            bx0, by0, bx1, by1 = (int(v) for v in bubble)
        except Exception:
            bx0 = by0 = bx1 = by1 = 0
        if bx1 > bx0 and by1 > by0:
            d.rounded_rectangle((bx0, by0, bx1 - 1, by1 - 1),
                                radius=NOTIF_RADIUS,
                                fill=NOTIF_BLUE + (NOTIF_ALPHA,))
    return img


class CollapsedPanel(core.CollapsedStrip):
    """无文字垫板。API 和 `CollapsedStrip` 一样（show / hide / update / quit），
    另加 `move_to` / `behind` 给 Tk 跟随用。"""

    EXTRA_EX_STYLE = WS_EX_NOACTIVATE
    SHOW_CMD = SW_SHOWNOACTIVATE
    CLASS_PREFIX = "DshSeeCollapsedPanel"

    def __init__(self, events, tk_hwnd=0, width: int = 590, height: int = 78,
                 alpha: int = PANEL_ALPHA):
        self.tk_hwnd = int(tk_hwnd or 0)
        self._cache = {}
        self._drag = None
        self._zcheck_at = 0.0
        super().__init__(events, width=width, height=height,
                         alpha=alpha, topmost=True)

    def _apply(self, cmd) -> None:
        if cmd[0] == "raise":
            self._raise_pair()
            return
        # 显示那一下会把 topmost 窗顶到同带最前 —— 垫板必须压回 Tk 下面，
        # 否则它盖在文字上，字就变成半透明的灰字。
        super()._apply(cmd)
        if cmd[0] == "show":
            self._set_topmost()

    # ---- 纯绘制 ----

    def _panel(self) -> Image.Image:
        w, h = self._size
        st = self._state or {}
        slab = tuple(int(v) for v in (st.get("slab") or (12, 12, w - 12, 66)))
        bub = st.get("bubble")
        bub = tuple(int(v) for v in bub) if bub else None
        key = (w, h, slab, bub, self.alpha)
        img = self._cache.get(key)
        if img is None:
            img = panel_image(w, h, slab, bub, self.alpha)
            if len(self._cache) > 6:
                self._cache.clear()
            self._cache[key] = img
        return img

    # ---- z 序 / 位置（Tk 主线程可直调） ----

    def _set_topmost(self) -> None:
        """垫板贴在 Tk 窗正下方：插在 tk_hwnd 后面，同时继承它的置顶带。"""
        if not self._hwnd:
            return
        after = (wintypes.HWND(self.tk_hwnd) if self.tk_hwnd
                 else wintypes.HWND(HWND_TOPMOST))
        user32.SetWindowPos(self._hwnd, after, 0, 0, 0, 0,
                            core.SWP_NOMOVE | core.SWP_NOSIZE
                            | core.SWP_NOACTIVATE)
        self._apply_activation_style()

    def _tk_topmost(self) -> bool:
        try:
            return bool(user32.GetWindowLongW(self.tk_hwnd, GWL_EXSTYLE)
                        & WS_EX_TOPMOST)
        except Exception:
            return False

    def _apply_activation_style(self) -> None:
        """保持置顶关着时，垫板要能像普通窗口一样被点活；开着时继续不抢焦点。

        这不能靠 `SetForegroundWindow(tk)` 硬抢：实测从 NOACTIVATE 的垫板线程
        调它，前台并不一定让出来（2026-12-07 隔离实测）。让**这扇被点的窗**
        自己可激活最稳：激活后进程就是前台，再 `SetForegroundWindow(tk)` 把
        焦点交给内容窗；点别的窗口时也就成了正常的一次激活。
        """
        if not self._hwnd:
            return
        try:
            want_noact = self._tk_topmost()
            ex = int(user32.GetWindowLongW(self._hwnd, GWL_EXSTYLE))
            has = bool(ex & WS_EX_NOACTIVATE)
            if has == want_noact:
                return
            new_ex = ((ex | WS_EX_NOACTIVATE) if want_noact
                      else (ex & ~WS_EX_NOACTIVATE))
            user32.SetWindowLongW(self._hwnd, GWL_EXSTYLE, new_ex)
            user32.SetWindowPos(self._hwnd, None, 0, 0, 0, 0,
                                core.SWP_NOMOVE | core.SWP_NOSIZE
                                | SWP_NOZORDER | core.SWP_NOACTIVATE
                                | SWP_FRAMECHANGED)
        except Exception:
            pass

    def _pin_behind(self) -> None:
        """自查：垫板还在 Tk 内容窗正后方吗？不在就插回去。

        两扇顶层窗没有属主关系，z 序各走各的：Tk 被激活、`lift()`、`ShowWindow`
        都只动它自己。不自查的话会出现「文字和按钮在 DSH 上面、垫板还在下面」，
        要等下一次 show / 拖动结束才合上。

        **不能直接比 `GetWindow(tk, GW_HWNDNEXT)`**：输入法会给窗挂一串透明的
        `MSCTFIME UI` / `IME` 顶层窗（本机实测就夹在 Tk 和垫板之间，且被垫板
        拥有）。所以从 Tk 往下走，跳过**不可见**的窗，碰到垫板就算贴住了；
        碰到任何可见的窗（别的应用、或自己家的弹窗）就说明中间隔了东西，插回去。
        """
        if not (self._hwnd and self.tk_hwnd) or not self._shown:
            return
        try:
            if not user32.IsWindow(self.tk_hwnd):
                return
            if not user32.IsWindowVisible(self.tk_hwnd):
                return
            if not user32.IsWindowVisible(self._hwnd):
                return
            h = user32.GetWindow(self.tk_hwnd, GW_HWNDNEXT)
            n = 0
            while h and n < 64:
                if int(h) == int(self._hwnd):
                    return
                if user32.IsWindowVisible(h):
                    break
                h = user32.GetWindow(h, GW_HWNDNEXT)
                n += 1
            user32.SetWindowPos(self._hwnd, wintypes.HWND(self.tk_hwnd),
                                0, 0, 0, 0,
                                core.SWP_NOMOVE | core.SWP_NOSIZE
                                | core.SWP_NOACTIVATE)
        except Exception:
            pass

    def _raise_pair(self) -> None:
        """点折叠条时把它叫到普通窗口最前，垫板紧跟其后。

        **必须让内容窗真的拿到前台**：只做非激活的翻顶
        （`HWND_TOPMOST` → `HWND_NOTOPMOST`）能把它抬到前台窗口上面，但前台
        窗口本身没变。Windows 认为「已经在最前」的窗口再点一下不会重新抬升，
        于是之后点 DSH 压不下去，得先点一次别的窗口才行（2026-12-07 实报）。
        所以普通 band 下**先让垫板自己被这一点激活**（`_apply_activation_style`
        把 NOACTIVATE 撤掉），进程拿到前台后 `SetForegroundWindow(tk)` 把焦点
        交给内容窗；没抢到前台才退回临时翻顶。置顶开着时垫板保持 no-activate，
        只顶回同带最前，不碰前台。
        """
        tk = self.tk_hwnd
        if not tk or not self._hwnd:
            return
        try:
            if not user32.IsWindow(tk) or not user32.IsWindowVisible(tk):
                return
            topmost = bool(user32.GetWindowLongW(tk, GWL_EXSTYLE)
                           & WS_EX_TOPMOST)
            if int(user32.GetForegroundWindow() or 0) != tk:
                if topmost:
                    # 本来就在 topmost 带：顶回同带最前，不能翻 NOTOPMOST
                    user32.SetWindowPos(wintypes.HWND(tk),
                                        wintypes.HWND(HWND_TOPMOST),
                                        0, 0, 0, 0,
                                        core.SWP_NOMOVE | core.SWP_NOSIZE
                                        | core.SWP_NOACTIVATE)
                else:
                    # 真激活内容窗：前台变了，之后点别的窗口才是正常的一次激活
                    user32.SetForegroundWindow(wintypes.HWND(tk))
                    if int(user32.GetForegroundWindow() or 0) != tk:
                        # 没抢到前台（锁屏 / 别的前台进程不放）：退回临时翻顶，
                        # 至少层级先上去。这一支会有「前台在下面」的短暂病态，
                        # 下一次激活任何窗口后自愈。
                        flags = (core.SWP_NOMOVE | core.SWP_NOSIZE
                                 | core.SWP_NOACTIVATE)
                        user32.SetWindowPos(wintypes.HWND(tk),
                                            wintypes.HWND(HWND_TOPMOST),
                                            0, 0, 0, 0, flags)
                        user32.SetWindowPos(wintypes.HWND(tk),
                                            wintypes.HWND(HWND_NOTOPMOST),
                                            0, 0, 0, 0, flags)
        except Exception as exc:
            print("[panel] raise pair failed", repr(exc), flush=True)
        self._pin_behind()

    def raise_pair(self) -> None:
        """Tk 线程点中内容窗时调用：排队把这对窗一起抬到前面。"""
        self._post(("raise",))

    def _ensure_surface(self) -> None:
        super()._ensure_surface()
        # 基类 resize 时 hWndInsertAfter=None 会把垫板顶到最前，这里再压回 Tk 下面
        self._set_topmost()

    def move_to(self, x: int, y: int, sync: bool = False) -> None:
        if not self._hwnd:
            return
        flags = core.SWP_NOSIZE | core.SWP_NOACTIVATE | SWP_NOZORDER
        if not sync:
            flags |= SWP_ASYNCWINDOWPOS
        user32.SetWindowPos(self._hwnd, None, int(x), int(y), 0, 0, flags)

    def rect(self):
        """当前窗口 rect（物理像素）；句柄没了返回 None。"""
        if not self._hwnd:
            return None
        rc = wintypes.RECT()
        if user32.GetWindowRect(self._hwnd, ctypes.byref(rc)):
            return (int(rc.left), int(rc.top),
                    int(rc.right - rc.left), int(rc.bottom - rc.top))
        return None

    def dragging(self) -> bool:
        """垫板正在接管一次拖动（两侧的拖动状态是分开的）。"""
        return self._drag is not None

    def end_stale_drag(self) -> bool:
        """左键已经松开、拖动状态还挂着（松手事件丢了）→ 收掉并返回 True。

        不处理的话 `_drag_move` 不再进（没有鼠标消息），`dragging()` 永远为真，
        主窗那边的静息自愈会一直以为"正在拖"而不动手 —— 两扇窗就永久分开了。
        """
        if self._drag is None:
            return False
        try:
            if user32.GetAsyncKeyState(0x01) & 0x8000:
                return False
        except Exception:
            pass
        self._drag = None
        try:
            user32.ReleaseCapture()
        except Exception:
            pass
        return True

    def behind(self) -> None:
        if not self._hwnd:
            return
        after = (wintypes.HWND(self.tk_hwnd) if self.tk_hwnd
                 else wintypes.HWND(-1))
        user32.SetWindowPos(self._hwnd, after, 0, 0, 0, 0,
                            core.SWP_NOMOVE | core.SWP_NOSIZE
                            | core.SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)

    # ---- 命中 / 拖动 ----

    def _hit(self, x: int, y: int):
        for r in (self._state or {}).get("hits") or ():
            if len(r) >= 5 and r[0] <= x <= r[2] and r[1] <= y <= r[3]:
                return str(r[4])
        return None

    def _begin_drag(self) -> None:
        """在垫板空白处按下：自己接管拖动（不走系统 caption 移动循环）。

        为什么不发 `WM_NCLBUTTONDOWN(HTCAPTION)`：这扇窗带 `WS_EX_NOACTIVATE`
        （点它不抢焦点），系统移动循环在这种窗上不可靠 —— 2026-12-07 实测点了不跟手。
        """
        rc = wintypes.RECT()
        user32.GetWindowRect(self._hwnd, ctypes.byref(rc))
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        self._drag = (pt.x, pt.y, rc.left, rc.top)
        user32.SetCapture(self._hwnd)
        if TRACE:
            try:
                _ok = int(user32.GetCapture() or 0) == int(self._hwnd)
            except Exception:
                _ok = False
            print("[pcap]", "ok=", _ok,
                  "%.1fms" % ((time.perf_counter()
                               - getattr(self, "_trace_down_at",
                                         time.perf_counter())) * 1000),
                  time.strftime("%H:%M:%S"), flush=True)
        # 告诉 Tk 那边「开始拖了」：设置卡要立刻关掉（旧版 Tk 折叠条就是这么做的）。
        # 卡片是按「相对悬浮窗」记位置的；窗被拖走而卡片不动，那个相对量就变了。
        self._queue_event(("panel_drag_start",))

    def _drag_move(self) -> None:
        if not self._drag:
            return
        _t0 = time.perf_counter()
        sx, sy, x0, y0 = self._drag
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        w, h = self._size
        left = x0 + pt.x - sx
        top = y0 + pt.y - sy
        vx = user32.GetSystemMetrics(core.SM_XVIRTUALSCREEN)
        vy = user32.GetSystemMetrics(core.SM_YVIRTUALSCREEN)
        vw = user32.GetSystemMetrics(core.SM_CXVIRTUALSCREEN)
        vh = user32.GetSystemMetrics(core.SM_CYVIRTUALSCREEN)
        left = max(vx, min(left, max(vx, vx + vw - w)))
        top = max(vy, min(top, max(vy, vy + vh - h)))
        flags = core.SWP_NOSIZE | core.SWP_NOACTIVATE | SWP_NOZORDER
        # 两扇窗**一次批量提交**（DeferWindowPos + EndDeferWindowPos）：分开两次
        # SetWindowPos 时先到的那扇会领先 1~2 帧 —— 快速拖动看到的就是「垫板跟手、
        # 文字/图标在后面追」（2026-12-07 实报）。批量失败再退回逐扇移动。
        moved = False
        hdwp = user32.BeginDeferWindowPos(2 if self.tk_hwnd else 1)
        if hdwp:
            hdwp = user32.DeferWindowPos(hdwp, self._hwnd, None, left, top, 0, 0, flags)
            if hdwp and self.tk_hwnd:
                hdwp = user32.DeferWindowPos(hdwp, self.tk_hwnd, None, left, top, 0, 0, flags)
            if hdwp:
                moved = bool(user32.EndDeferWindowPos(hdwp))
        if not moved:
            self._follow_tk(left, top)
            user32.SetWindowPos(self._hwnd, None, left, top, 0, 0, flags)
            if TRACE:
                print("[pdrag] fallback %.1fms"
                      % ((time.perf_counter() - _t0) * 1000),
                      time.strftime("%H:%M:%S"), flush=True)
            return
        # 批量成功也要核一眼：跨线程那扇偶尔只跟上一半（EndDeferWindowPos 不报错），
        # 剩下一扇留在原地，松手时才被强行对齐 —— 看到的就是「拖完莫名弹回去」。
        if self.tk_hwnd:
            rc = wintypes.RECT()
            if (user32.GetWindowRect(self.tk_hwnd, ctypes.byref(rc))
                    and (rc.left, rc.top) != (left, top)):
                if TRACE:
                    print("[pdrag] tk miss", (int(rc.left), int(rc.top)),
                          "->", (left, top), time.strftime("%H:%M:%S"), flush=True)
                self._follow_tk(left, top)
        # 垫板自己也核一眼：EndDeferWindowPos 报成功不等于两扇都到位。
        if TRACE and self._hwnd:
            rc2 = wintypes.RECT()
            if (user32.GetWindowRect(self._hwnd, ctypes.byref(rc2))
                    and (rc2.left, rc2.top) != (left, top)):
                print("[pdrag] self miss", (int(rc2.left), int(rc2.top)),
                      "->", (left, top), time.strftime("%H:%M:%S"), flush=True)
        if TRACE:
            _dt = (time.perf_counter() - _t0) * 1000
            if _dt > 20:
                print("[pdrag] slow %.1fms" % _dt,
                      time.strftime("%H:%M:%S"), flush=True)

    def _follow_tk(self, left: int, top: int) -> None:
        """把 Tk 内容窗拽到同一坐标。**同步**（不带 SWP_ASYNCWINDOWPOS）。

        异步投递会让 Tk 窗比垫板晚 1~2 帧：快速拖动时看到的就是「垫板跟手、文字/图标
        在后面追」（2026-12-07 用户实报；实测 6600 px/s 下 14.6% 的采样点错位 ≥2px、
        最大 60px）。垫板拖动期间 Tk 线程是空闲的，同步 SetWindowPos 通常 1ms 内返回；
        要等也只等它一下 —— 等它，正是为了两扇窗在同一帧里到位。
        """
        if self.tk_hwnd:
            user32.SetWindowPos(self.tk_hwnd, None, left, top, 0, 0,
                                core.SWP_NOSIZE | core.SWP_NOACTIVATE
                                | SWP_NOZORDER)

    def _end_drag(self) -> None:
        if not self._drag:
            return
        # capture 不在自己身上 —— 这次 mouse-up 不是这次拖动收的尾（capture 被抢 /
        # 拖动态是从上一把挂下来的）。不收尾、也不发 panel_moved，否则一条旧坐标
        # 会把主窗搬回上一把的位置（2026-12-07 日志实锤）。
        try:
            if int(user32.GetCapture() or 0) != int(self._hwnd):
                if TRACE:
                    print("[pend] capture not mine",
                          time.strftime("%H:%M:%S"), flush=True)
                self._drag = None
                return
        except Exception:
            pass
        self._drag = None
        user32.ReleaseCapture()
        rc = wintypes.RECT()
        user32.GetWindowRect(self._hwnd, ctypes.byref(rc))
        if TRACE:
            print("[pup]", f"moves={getattr(self, '_trace_moves', 0)}",
                  "%.0fms" % ((time.perf_counter()
                               - getattr(self, "_trace_down_at",
                                         time.perf_counter())) * 1000),
                  f"at=({int(rc.left)},{int(rc.top)})",
                  time.strftime("%H:%M:%S"), flush=True)
        # 拖完把垫板压回 Tk 下面：拖动过程的 SetWindowPos 可能把 z 序打乱
        self._set_topmost()
        self._queue_event(("panel_moved", rc.left, rc.top))

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_MOUSEACTIVATE:
            # 置顶关着：让垫板能被这一下点活（随后 `_raise_pair` 把焦点交给 Tk）；
            # 置顶开着：留在 topmost 带，不抢前台。
            self._apply_activation_style()
            return MA_NOACTIVATE if self._tk_topmost() else MA_ACTIVATE
        if msg == 0x0006:          # WM_ACTIVATE
            # 保持置顶关着时，点透明像素会把这扇玻璃**激活**（见上面 MA_ACTIVATE）；
            # 激活本身把窗口抬到最前，玻璃就压在 Tk 正文上（半透明 → 字看着暗了
            # 一下），要等 120ms 的 z 序自查才缩回去。用户看到的就是「点一下气泡，
            # 文字暗一下又亮」（2026-12-11 实报）。激活后当场压回 Tk 后面，不等定时器。
            if wparam & 0xFFFF:
                self._pin_behind()
            return 0
        if msg == core.WM_LBUTTONDOWN:
            # 点在垫板上 = 点在这对窗上：先把它俩一起抬到普通窗口最前，
            # 再决定是拖动还是 ▾/✕。置顶关着时垫板刚被这一下点活，
            # 这一步再把焦点交给 Tk 内容窗。
            if TRACE:
                self._trace_down_at = time.perf_counter()
                self._trace_last_move = None
                self._trace_moves = 0
                try:
                    _fg = int(user32.GetForegroundWindow() or 0)
                except Exception:
                    _fg = 0
                print("[pdown]", f"fg={_fg} tk={int(self.tk_hwnd or 0)} "
                      f"me={int(self._hwnd or 0)} topmost={self._tk_topmost()}",
                      time.strftime("%H:%M:%S"), flush=True)
            _t0r = time.perf_counter()
            self._raise_pair()
            if TRACE:
                print("[pdown] raise_pair %.1fms"
                      % ((time.perf_counter() - _t0r) * 1000),
                      time.strftime("%H:%M:%S"), flush=True)
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            hit = self._hit(x, y)
            if hit:
                self._queue_event((hit,))
                return 0
            self._begin_drag()
            return 0
        if msg == 0x0202:          # WM_LBUTTONUP
            self._end_drag()
            return 0
        if msg == 0x0203:          # WM_LBUTTONDBLCLK
            # 双击会透过 Tk 的 KEY 像素落到这块玻璃上。基类把双击当成旧折叠条的
            # 「展开」：发一条 "expand" 再把垫板藏起来。可这条 "expand" 进的是
            # **垫板的**事件队列，主循环只认 panel_*，没人接它 —— 结果是玻璃整个
            # 消失、Tk 还停在收起态，气泡正文直接浮在桌面上（2026-12-11 实报：
            # 双击新消息气泡，底色没了）。垫板不是界面，双击什么都不做；
            # 旧折叠条那条「双击=展开」的路在 `_poll_strip_events` 里，不受影响。
            return 0
        if msg == 0x0200:          # WM_MOUSEMOVE
            if self._drag and TRACE:
                now = time.perf_counter()
                self._trace_moves = getattr(self, "_trace_moves", 0) + 1
                if self._trace_moves == 1:
                    print("[pmove] first %.1fms"
                          % ((now - getattr(self, "_trace_down_at", now)) * 1000),
                          time.strftime("%H:%M:%S"), flush=True)
                _prev = getattr(self, "_trace_last_move", None)
                if _prev is not None:
                    _gap = now - _prev
                    if _gap > 0.08:
                        print("[pmove] gap %.0fms" % (_gap * 1000),
                              time.strftime("%H:%M:%S"), flush=True)
                self._trace_last_move = now
            self._drag_move()
            return 0
        if msg == 0x020A:          # WM_MOUSEWHEEL
            delta = ctypes.c_short((wparam >> 16) & 0xFFFF).value
            if delta:
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                rc = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rc))
                lx, ly = pt.x - rc.left, pt.y - rc.top
                b = (self._state or {}).get("bubble")
                # 气泡正文压在 KEY 像素上时滚轮会落到垫板：这里替 Tk 接住，
                # 只认气泡矩形内（旧条 `_wheel` 的同一口径），滚一格拉 `NOTIF_SCROLL_STEP` 行
                if b and b[0] <= lx <= b[2] and b[1] <= ly <= b[3]:
                    self._queue_event(("panel_wheel", delta))
            return 0
        if msg == core.WM_EXITSIZEMOVE:
            self._end_drag()
            return 0
        if msg == 0x0215:          # WM_CAPTURECHANGED
            if TRACE and self._drag:
                try:
                    _fg = int(user32.GetForegroundWindow() or 0)
                except Exception:
                    _fg = 0
                print("[pcap-loss]", f"fg={_fg}", time.strftime("%H:%M:%S"),
                      flush=True)
            self._drag = None
            return 0
        if msg == core.WM_TIMER:
            # 30ms 的计时器顺手当 z 序看门狗：Tk 被激活 / lift / ShowWindow 都只动
            # 它自己，垫板得自己跟上去；不每拍都问，120ms 一次足够。
            now = time.time()
            if now - self._zcheck_at >= ZCHECK_SEC:
                self._zcheck_at = now
                self._pin_behind()
        return core.CollapsedStrip._wndproc(self, hwnd, msg, wparam, lparam)
