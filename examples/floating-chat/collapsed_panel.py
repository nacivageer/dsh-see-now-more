# -*- coding: utf-8 -*-
"""collapsed_panel.py — 折叠条背后的无文字 layered 垫板（两窗方案，2026-12-07）。

旧 Tk 折叠条把「玻璃」和「内容」画在同一张画布上：玻璃是抓屏垫图，拖动时后台每
40ms 重抓、每 ~80ms 重传整张图。这里把玻璃拆出去：垫板是一扇独立的
`WS_EX_LAYERED` 窗，画固定磨砂材料，垫在 Tk 折叠条**下面**；Tk 画布底色本来就是
KEY（`-transparentcolor`），抠掉的地方正好露出垫板。

职责边界（任务书 `docs/tasks/collapsed-strip-parity.md`）：

- 垫板不画任何字、按钮、图标。名字 / 条数 / 会话 ID / 设置入口 / ▾ / ✕ / 气泡内容
  全部仍归 Tk 折叠条 —— 这里只补背景，做不到「重画条内容」。
- 垫板只画两块形状：标题条玻璃（slab）+（可选）新消息气泡底板。
- KEY 像素的点击会穿透到垫板：落在 ▾ / ✕ 的放大判定区（由 Tk 传进来）回
  `panel_expand` / `panel_close`，其余位置开始拖动。拖动时垫板先动，Tk 窗用
  `SWP_ASYNCWINDOWPOS` 跟上（不抢焦点、不阻塞 Tk 主线程）。
"""
import ctypes
from ctypes import wintypes

from PIL import Image, ImageDraw

import collapsed_strip as core

user32 = core.user32

SWP_NOZORDER = 0x0004
SWP_ASYNCWINDOWPOS = 0x4000
WS_EX_NOACTIVATE = 0x08000000
WM_MOUSEACTIVATE = 0x0021
MA_NOACTIVATE = 3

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
    CLASS_PREFIX = "DshSeeCollapsedPanel"

    def __init__(self, events, tk_hwnd=0, width: int = 590, height: int = 78,
                 alpha: int = PANEL_ALPHA):
        self.tk_hwnd = int(tk_hwnd or 0)
        self._cache = {}
        self._drag = None
        super().__init__(events, width=width, height=height,
                         alpha=alpha, topmost=True)

    def _apply(self, cmd) -> None:
        # `ShowWindow(SW_SHOW)` 会把 topmost 窗顶到同带最前 —— 垫板必须压回 Tk 下面，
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
                 else wintypes.HWND(-1))
        user32.SetWindowPos(self._hwnd, after, 0, 0, 0, 0,
                            core.SWP_NOMOVE | core.SWP_NOSIZE
                            | core.SWP_NOACTIVATE)

    def _ensure_surface(self) -> None:
        super()._ensure_surface()
        # 基类 resize 时 hWndInsertAfter=None 会把垫板顶到最前，这里再压回 Tk 下面
        self._set_topmost()

    def move_to(self, x: int, y: int) -> None:
        if not self._hwnd:
            return
        user32.SetWindowPos(self._hwnd, None, int(x), int(y), 0, 0,
                            core.SWP_NOSIZE | core.SWP_NOACTIVATE
                            | SWP_NOZORDER | SWP_ASYNCWINDOWPOS)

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

    def _drag_move(self) -> None:
        if not self._drag:
            return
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
        user32.SetWindowPos(self._hwnd, None, left, top, 0, 0,
                            core.SWP_NOSIZE | core.SWP_NOACTIVATE
                            | SWP_NOZORDER | SWP_ASYNCWINDOWPOS)
        self._follow_tk(left, top)

    def _follow_tk(self, left: int, top: int) -> None:
        if self.tk_hwnd:
            user32.SetWindowPos(self.tk_hwnd, None, left, top, 0, 0,
                                core.SWP_NOSIZE | core.SWP_NOACTIVATE
                                | SWP_NOZORDER | SWP_ASYNCWINDOWPOS)

    def _end_drag(self) -> None:
        if not self._drag:
            return
        self._drag = None
        user32.ReleaseCapture()
        rc = wintypes.RECT()
        user32.GetWindowRect(self._hwnd, ctypes.byref(rc))
        # 拖完把垫板压回 Tk 下面：拖动过程的 SetWindowPos 可能把 z 序打乱
        self._set_topmost()
        self._queue_event(("panel_moved", rc.left, rc.top))

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == core.WM_LBUTTONDOWN:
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
        if msg == 0x0200:          # WM_MOUSEMOVE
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
            self._drag = None
            return 0
        return core.CollapsedStrip._wndproc(self, hwnd, msg, wparam, lparam)
