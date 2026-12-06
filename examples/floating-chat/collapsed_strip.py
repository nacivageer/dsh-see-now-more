# -*- coding: utf-8 -*-
"""collapsed_strip.py — 折叠态的独立 layered 条窗（2026-12-07 原型落地）。

为什么单独一个原生窗：Tk Canvas 只有整窗 `-alpha`（文字跟着淡）和二值
`-transparentcolor`，做不到「垫板 alpha=210、文字 alpha=255」。这里用
`WS_EX_LAYERED` + `UpdateLayeredWindow` 显示一张 RGBA 位图：垫板半透明、文字不透明。
垫板是**固定磨砂材料**（合成底纹，不是抓屏），所以拖动只移动窗口，不抓屏、不重绘；
窗口的展开/关闭/拖动结果通过 `events` 队列交回 Tk。

线程模型：Tk 主线程通过 `show/hide/update` 下命令；本模块在自己的线程里建窗、
跑消息循环、画位图。事件回传 `("show"/"expand"/"close"/"moved", ...)` 由 Tk 轮询。
"""
import ctypes
import queue
import random
import threading
import time
from ctypes import wintypes

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_NCHITTEST = 0x0084
WM_TIMER = 0x0113
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONDBLCLK = 0x0203
WM_NCLBUTTONDOWN = 0x00A1
WM_MOVING = 0x0216
WM_EXITSIZEMOVE = 0x0232
WM_APP_WAKE = 0x8000 + 1
HTCLIENT = 1
HTCAPTION = 2
WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
CS_DBLCLKS = 0x0008
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SW_HIDE = 0
SW_SHOW = 5
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
ULW_ALPHA = 2
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
DIB_RGB_COLORS = 0

FONT = r"C:\Windows\Fonts\msyh.ttc"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HANDLE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.WORD
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HANDLE, wintypes.HANDLE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    wintypes.COLORREF, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
]
user32.UpdateLayeredWindow.restype = wintypes.BOOL
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HANDLE
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
gdi32.SelectObject.restype = wintypes.HANDLE


def _fit(font, text: str, max_w: float) -> str:
    if max_w <= 0:
        return ""
    if font.getlength(text) <= max_w:
        return text
    ell = "…"
    limit = max(0.0, max_w - font.getlength(ell))
    out = ""
    for ch in text:
        if font.getlength(out + ch) > limit:
            break
        out += ch
    return out.rstrip() + ell


def _material(w: int, h: int) -> Image.Image:
    """固定磨砂底纹：不读桌面，只做一块看起来像玻璃的深色材料。"""
    img = Image.new("RGB", (w, h), (22, 26, 30))
    d = ImageDraw.Draw(img, "RGBA")
    rng = random.Random(17)
    for _ in range(22):
        cx = rng.randint(-60, w + 60)
        cy = rng.randint(-40, h + 40)
        rx = rng.randint(40, 130)
        ry = rng.randint(25, 90)
        col = rng.choice([(62, 92, 70), (88, 104, 78), (46, 72, 88),
                          (96, 86, 62), (40, 58, 52)])
        d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry),
                  fill=col + (rng.randint(30, 68),))
    img = img.filter(ImageFilter.GaussianBlur(20))
    return ImageEnhance.Brightness(img).enhance(0.78)


class CollapsedStrip:
    # 子类可加扩展样式（`CollapsedPanel` 用它加 WS_EX_NOACTIVATE：点垫板不抢焦点）
    EXTRA_EX_STYLE = 0
    # 显示时用哪个 ShowWindow：默认 SW_SHOW；可激活的垫板要用 SW_SHOWNOACTIVATE，
    # 否则「折叠」这一下本身就会把前台抢走。
    SHOW_CMD = SW_SHOW
    CLASS_PREFIX = "DshSeeCollapsedStrip"

    def __init__(self, events, width: int = 590, height: int = 78,
                 alpha: int = 225, topmost: bool = False):
        self.events = events
        self.width = int(width)
        self.height = int(height)
        self.alpha = int(alpha)
        self.topmost = bool(topmost)
        self._state = {}
        self._cmds = queue.Queue()
        self._ready = threading.Event()
        self._thread_id = 0
        self._hwnd = None
        self._hdc = None
        self._bits = None
        self._hbmp = None
        self._size = (0, 0)
        self._shown = False
        self._material_cache = {}
        self._wndproc_cb = WNDPROC(self._wndproc)
        self._thread = threading.Thread(target=self._run, name="collapsed-strip",
                                        daemon=True)
        self._thread.start()

    # ---- Tk 侧 API ----
    def wait_ready(self, timeout: float = 3.0) -> bool:
        return self._ready.wait(timeout)

    def show(self, x: int, y: int, state: dict) -> None:
        self._post(("show", int(x), int(y), dict(state or {})))

    def hide(self) -> None:
        self._post(("hide",))

    def update(self, state: dict) -> None:
        self._post(("update", dict(state or {})))

    def set_topmost(self, on: bool) -> None:
        self._post(("topmost", bool(on)))

    def quit(self) -> None:
        self._post(("quit",))
        try:
            self._thread.join(timeout=1.0)
        except Exception:
            pass

    def _post(self, cmd) -> None:
        self._cmds.put(cmd)
        tid = self._thread_id
        if tid:
            try:
                user32.PostThreadMessageW(tid, WM_APP_WAKE, 0, 0)
            except Exception:
                pass

    # ---- 窗口线程 ----
    def _run(self) -> None:
        try:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass
        self._thread_id = kernel32.GetCurrentThreadId()
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.style = CS_DBLCLKS
        wc.lpfnWndProc = self._wndproc_cb
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
        self._class_name = "%s_%x" % (self.CLASS_PREFIX, id(self))
        wc.lpszClassName = self._class_name
        atom = user32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            print("[strip] RegisterClass failed", ctypes.GetLastError(), flush=True)
            return
        hwnd = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOOLWINDOW | self.EXTRA_EX_STYLE,
            wc.lpszClassName,
            "DshSeeCollapsedStrip", WS_POPUP, -3000, -3000, self.width,            self.height, None, None, hinst, None)
        if not hwnd:
            print("[strip] CreateWindow failed", ctypes.GetLastError(), flush=True)
            return
        self._hwnd = hwnd
        hdc = gdi32.CreateCompatibleDC(None)
        self._hdc = hdc
        self._ready.set()
        user32.SetTimer(hwnd, 1, 30, None)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _drain(self) -> None:
        while True:
            try:
                cmd = self._cmds.get_nowait()
            except queue.Empty:
                return
            try:
                self._apply(cmd)
            except Exception as exc:
                print("[strip] cmd error", repr(exc), flush=True)

    def _apply(self, cmd) -> None:
        kind = cmd[0]
        if kind == "quit":
            if self._hwnd:
                user32.DestroyWindow(self._hwnd)
            return
        if kind == "hide":
            if self._hwnd:
                user32.ShowWindow(self._hwnd, SW_HIDE)
            self._shown = False
            return
        if kind == "topmost":
            self.topmost = bool(cmd[1])
            if self._hwnd and self._shown:
                self._set_topmost()
            return
        if kind in ("show", "update"):
            if kind == "show":
                self._state = cmd[3]
                self._shown = True
            else:
                self._state = cmd[1]
            self._ensure_surface()
            if kind == "show" and self._hwnd:
                self._set_topmost()
                self._render((cmd[1], cmd[2]))
                user32.ShowWindow(self._hwnd, self.SHOW_CMD)
            else:
                rc = wintypes.RECT()
                user32.GetWindowRect(self._hwnd, ctypes.byref(rc))
                self._render((rc.left, rc.top))
            return

    def _set_topmost(self) -> None:
        hwnd = self._hwnd
        if not hwnd:
            return
        insert = wintypes.HANDLE(-1 if self.topmost else -2)
        user32.SetWindowPos(hwnd, insert, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def _ensure_surface(self) -> None:
        w = max(120, int(self._state.get("width") or self.width))
        h = max(48, int(self._state.get("height") or self.height))
        if self._size == (w, h):
            return
        self._size = (w, h)
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(self._hdc, ctypes.byref(bmi),
                                      DIB_RGB_COLORS, ctypes.byref(bits),
                                      None, 0)
        if not hbmp:
            raise RuntimeError("CreateDIBSection failed")
        gdi32.SelectObject(self._hdc, hbmp)
        self._bits = bits
        self._hbmp = hbmp
        if self._hwnd:
            user32.SetWindowPos(self._hwnd, None, 0, 0, w, h,
                                SWP_NOMOVE | SWP_NOACTIVATE)

    def _panel(self) -> Image.Image:
        w, h = self._size
        key = (w, h)
        mat = self._material_cache.get(key)
        if mat is None:
            mat = _material(w, h)
            self._material_cache[key] = mat
        # 固定材料 + 深色叠加；alpha 210，文字另画 255
        dark = Image.blend(mat, Image.new("RGB", (w, h), (8, 10, 14)), 0.42)
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((2, 2, w - 2, h - 2),
                                               radius=20, fill=self.alpha)
        img.paste(dark, (0, 0), mask)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((2, 2, w - 2, h - 2), radius=20,
                            outline=(255, 255, 255, 55), width=1)
        st = self._state
        name = str(st.get("name") or "DSH")[:12]
        sid = str(st.get("sid") or "")
        if sid.startswith("session-"):
            sid = sid[8:]
        status = str(st.get("status") or "")
        unread = bool(st.get("unread"))
        focus = str(st.get("focus") or "#8e9db2")
        f15 = ImageFont.truetype(FONT_BOLD, 15)
        f10 = ImageFont.truetype(FONT, 10)
        white = (255, 255, 255, 255)
        soft = (211, 218, 228, 255)
        # 感官点
        d.ellipse((22, 35, 32, 45), fill=focus)
        d.ellipse((24, 37, 30, 43), fill=(0, 0, 0, 60))
        d.text((40, 18), _fit(f15, name, w - 170), font=f15, fill=white)
        line = ("新消息" if unread else (status or (sid[:8] if sid else "未关联会话")))
        d.text((40, 43), _fit(f10, line, w - 170), font=f10,
               fill=((255, 180, 180, 255) if unread else soft))
        # 展开三角 / 关闭
        cx = w - 66
        d.polygon(((cx - 9, 32), (cx + 9, 32), (cx, 44)), fill=white)
        d.line((w - 42, 27, w - 30, 39), fill=white, width=2)
        d.line((w - 30, 27, w - 42, 39), fill=white, width=2)
        # 拖动提示（很淡，不抢主体）
        d.text((w - 180, 46), "拖动", font=f10, fill=(160, 170, 182, 220))
        return img

    def _render(self, dst=None) -> None:
        if not self._bits or self._size == (0, 0):
            return
        panel = self._panel()
        w, h = panel.size
        arr = np.asarray(panel, dtype=np.float32)
        a = arr[:, :, 3:4] / 255.0
        rgb = arr[:, :, :3] * a
        out = np.empty((h, w, 4), dtype=np.uint8)
        out[:, :, 0] = np.rint(rgb[:, :, 2])
        out[:, :, 1] = np.rint(rgb[:, :, 1])
        out[:, :, 2] = np.rint(rgb[:, :, 0])
        out[:, :, 3] = arr[:, :, 3].astype(np.uint8)
        ctypes.memmove(self._bits, out.ctypes.data, out.nbytes)
        screen = user32.GetDC(None)
        src = wintypes.POINT(0, 0)
        size = wintypes.SIZE(w, h)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        if dst is None:
            ok = user32.UpdateLayeredWindow(self._hwnd, screen, None, None,
                                           self._hdc, ctypes.byref(src), 0,
                                           ctypes.byref(blend), ULW_ALPHA)
        else:
            pt = wintypes.POINT(int(dst[0]), int(dst[1]))
            ok = user32.UpdateLayeredWindow(self._hwnd, screen,
                                           ctypes.byref(pt), ctypes.byref(size),
                                           self._hdc, ctypes.byref(src), 0,
                                           ctypes.byref(blend), ULW_ALPHA)
        if not ok:
            print("[strip] UpdateLayeredWindow failed",
                  ctypes.GetLastError(), flush=True)
        user32.ReleaseDC(None, screen)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_NCHITTEST:
            return HTCLIENT
        if msg == WM_LBUTTONDOWN:
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            w = self._size[0]
            if x >= w - 48:
                self._queue_event(("close",))
                user32.ShowWindow(hwnd, SW_HIDE)
                return 0
            if x >= w - 92:
                self._queue_event(("expand",))
                user32.ShowWindow(hwnd, SW_HIDE)
                return 0
            user32.ReleaseCapture()
            user32.SendMessageW(hwnd, WM_NCLBUTTONDOWN, WPARAM(HTCAPTION),
                                LPARAM(0))
            return 0
        if msg == WM_LBUTTONDBLCLK:
            self._queue_event(("expand",))
            user32.ShowWindow(hwnd, SW_HIDE)
            return 0
        if msg == WM_MOVING:
            try:
                rc = ctypes.cast(lparam, ctypes.POINTER(wintypes.RECT)).contents
                vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
                vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
                vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
                vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
                w = rc.right - rc.left
                h = rc.bottom - rc.top
                left = max(vx, min(rc.left, vx + vw - w))
                top = max(vy, min(rc.top, vy + vh - h))
                rc.left, rc.top = left, top
                rc.right, rc.bottom = left + w, top + h
            except Exception:
                pass
            return 1
        if msg == WM_EXITSIZEMOVE:
            rc = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            self._queue_event(("moved", rc.left, rc.top))
            return 0
        if msg == WM_TIMER or msg == WM_APP_WAKE:
            self._drain()
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_PAINT:
            user32.ValidateRect(hwnd, None)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _queue_event(self, ev) -> None:
        try:
            self.events.put(ev)
        except Exception:
            pass
