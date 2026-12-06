# -*- coding: utf-8 -*-
"""check-collapsed-strip.py — 折叠条 / 两窗垫板的位图 alpha / 尺寸 / 截断（2026-12-07）。

不建窗口：`CollapsedStrip._panel()` 与 `collapsed_panel.panel_image()` 都是纯 PIL，
可直接验。重点：
- 独立条窗：垫板 alpha=225、圆角外 alpha=0、文字 alpha=255（文字不能被一起淡）；
- 两窗垫板：标题条 alpha=210、形状外 0、气泡底板 200、**不能有 255 的字**（字归 Tk）；
- 宽度变化后尺寸跟着走；`_fit` 截断不会把字画出右边界；
- 两窗 z 序：用假 user32 记录 `_pin_behind` / `_raise_pair` 的 Win32 调用序列
  （输入法透明窗跳过、可见窗隔开要重插、翻顶顺序、topmost 不降级）；
- window.py 的接线（回退开关 / 两窗开关 / 面板 show / 点条 raise）。
"""
import ctypes
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'examples' / 'floating-chat'))

import collapsed_panel  # noqa: E402
from collapsed_strip import CollapsedStrip, _fit  # noqa: E402
from collapsed_panel import panel_image, CollapsedPanel  # noqa: E402
from PIL import ImageFont  # noqa: E402

FAILED = []


def check(name, fn):
    try:
        fn()
    except AssertionError as exc:
        FAILED.append((name, str(exc)))
        print('FAIL %s: %s' % (name.encode('ascii', 'backslashreplace').decode(),
                               str(exc).encode('ascii', 'backslashreplace').decode()))
    except Exception as exc:  # noqa: BLE001
        FAILED.append((name, repr(exc)))
        print('ERROR %s: %r' % (name, exc))
    else:
        print('ok   %s' % name)


def make(width=590, height=78, **state):
    w = object.__new__(CollapsedStrip)
    w._size = (width, height)
    w.alpha = 225
    w._material_cache = {}
    st = {"name": "梁月", "sid": "session-0493a6f0", "status": "",
          "unread": False, "focus": "#8e9db2", "width": width, "height": height}
    st.update(state)
    w._state = st
    return w


def test_alpha_layers():
    w = make()
    p = w._panel()
    a = np.asarray(p)[:, :, 3]
    assert p.size == (590, 78), 'panel size %r' % (p.size,)
    assert int(a[2, 2]) == 0, '圆角外不是全透明'
    assert int(a[39, 295]) == 225, '中心垫板 alpha=%d，不是 225' % int(a[39, 295])
    assert int(a.max()) == 255, '文字/边框没有 alpha=255 的像素'
    # 白色文字芯：alpha=255 且 RGB 都 > 235
    rgb = np.asarray(p)[:, :, :3]
    white = (a == 255) & (rgb[:, :, 0] > 235) & (rgb[:, :, 1] > 235) & (rgb[:, :, 2] > 235)
    assert int(white.sum()) > 100, '没找到白色文字像素（文字可能被垫板 alpha 污染）'


def test_width_follows_state():
    w = make(width=760)
    p = w._panel()
    assert p.size == (760, 78), '宽度变化后 panel 仍是 %r' % (p.size,)


def test_fit_truncates():
    f = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 12)
    s = _fit(f, '这是一个很长很长的会话标题', 60)
    assert s.endswith('…'), '截断没有省略号: %r' % s
    assert f.getlength(s) <= 61, '截断后仍超宽: %.1f' % f.getlength(s)


def test_panel_alpha():
    p = panel_image(590, 78, (12, 12, 578, 66))
    a = np.asarray(p)[:, :, 3]
    assert p.size == (590, 78), 'panel size %r' % (p.size,)
    assert int(a[2, 2]) == 0, '标题条圆角外不是全透明'
    assert int(a[39, 295]) == 210, '标题条 alpha=%d，不是 210' % int(a[39, 295])
    assert int(a.max()) == 210, '垫板里出现 alpha=%d 的像素（不该有字/不透明块）' % int(a.max())


def test_panel_bubble_and_height():
    p = panel_image(590, 188, (12, 12, 578, 66), (20, 122, 570, 176))
    a = np.asarray(p)[:, :, 3]
    assert p.size == (590, 188), '气泡高度没跟上: %r' % (p.size,)
    assert int(a[150, 295]) == 200, '气泡底板 alpha=%d，不是 200' % int(a[150, 295])
    assert int(a[39, 295]) == 210, '气泡出现后标题条 alpha 变了'
    assert int(a[100, 295]) == 0, '标题条与气泡之间不是透明（会挡住桌面）'


def test_unread_changes_text_but_not_alpha():
    w = make(unread=True, status='新消息')
    p = w._panel()
    a = np.asarray(p)[:, :, 3]
    assert int(a[39, 295]) == 225, '未读状态把垫板 alpha 改了'
    assert int(a.max()) == 255, '未读状态没有不透明文字'


def test_source_wiring():
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    assert 'DSH_SEE_LAYERED_STRIP' in src, '没有回退开关'
    assert 'def _collapse_to_strip' in src and 'def _expand_from_strip' in src
    assert 'self._strip.show(' in src, '折叠条没有 show 接线'
    # 两窗方案（2026-12-07）：原 Tk 条 + 背后无文字垫板，默认关
    assert 'DSH_SEE_TWO_WINDOW' in src, '没有两窗开关'
    assert 'CollapsedPanel' in src and 'def _panel_show' in src, '两窗垫板没有接线'
    assert 'self._panel.show(' in src, '两窗垫板没有 show 接线'
    assert 'def _setup_collapsed_plain' in src, '两窗折叠态没有 KEY 背景分支'
    # z 序成对（2026-12-07）：垫板自查 + 点条时把两扇窗一起抬到前面
    panel_src = (ROOT / 'examples' / 'floating-chat' /
                 'collapsed_panel.py').read_text(encoding='utf-8')
    assert 'def _pin_behind' in panel_src, '垫板没有 z 序自查'
    assert 'def _raise_pair' in panel_src and 'def raise_pair' in panel_src, \
        '垫板没有「两扇一起抬前」'
    assert 'ZCHECK_SEC' in panel_src, 'z 序自查没接进 WM_TIMER'
    assert 'def _apply_activation_style' in panel_src and 'MA_ACTIVATE' in panel_src, \
        '垫板没按 keepOnTop 切换「可激活」样式'
    assert 'def _raise_strip_pair' in src and 'panel.raise_pair()' in src, \
        'Tk 窗没有把 raise 交给垫板'
    assert 'self._raise_strip_pair()' in src, '内容窗被点时没叫垫板一起上来'
    assert 'panel.set_topmost(bool(want))' in src and \
        'getattr(self, "_panel", None)' in src, \
        '手改 keepOnTop 时垫板的可激活样式没跟着翻'
    # 关窗时要先记条窗位置，再记 Tk 根窗（否则拖过条后关窗会写回旧位置）
    close = src[src.index('    def _close(self, _e=None):'):]
    close = close[:close.index('    # ---- 边缘缩放')]
    assert 'was_strip' in close and '_save_geometry_strip' in close
    assert '_panel_shutdown' in close, '关窗没把垫板一起收掉'


# ---- 两窗 z 序：Win32 调用序列（不建窗，假 user32 记录调用） ----

TK = 0x1001
PANEL = 0x1002
IME1 = 0x1003
IME2 = 0x1004
MOCK = 0x1005
OTHER = 0x9999


def _hw(v):
    if v is None:
        return 0
    if isinstance(v, ctypes.c_void_p):
        n = int(v.value or 0)
    else:
        n = int(v or 0)
    if n >= 1 << 63:
        n -= 1 << 64
    return n


class FakeUser32:
    def __init__(self, chain, visible, topmost=False, fg=OTHER, allow_fg=True,
                 panel_ex=0):
        self.chain = dict(chain)
        self.visible = dict(visible)
        self.topmost = bool(topmost)
        self.fg = int(fg)
        self.allow_fg = bool(allow_fg)
        self.panel_ex = int(panel_ex)
        self.calls = []

    def IsWindow(self, h):
        return True

    def IsWindowVisible(self, h):
        return bool(self.visible.get(_hw(h), True))

    def GetWindow(self, h, cmd):
        self.calls.append(('GetWindow', _hw(h), int(cmd)))
        return self.chain.get(_hw(h), 0)

    def GetWindowLongW(self, h, idx):
        hh = _hw(h)
        if hh == PANEL:
            return self.panel_ex
        return 0x8 if self.topmost else 0

    def SetWindowLongW(self, h, idx, val):
        self.calls.append(('SetWindowLongW', _hw(h), int(val) & 0xffffffff))
        if _hw(h) == PANEL:
            self.panel_ex = int(val) & 0xffffffff
        return 0

    def GetForegroundWindow(self):
        return self.fg

    def SetForegroundWindow(self, h):
        self.calls.append(('SetForegroundWindow', _hw(h)))
        if not self.allow_fg:
            return False
        self.fg = _hw(h)
        return True

    def SetWindowPos(self, h, after, *rest):
        self.calls.append(('SetWindowPos', _hw(h), _hw(after)))
        return True


class _Patched:
    def __init__(self, fake):
        self.fake = fake

    def __enter__(self):
        self.old = collapsed_panel.user32
        collapsed_panel.user32 = self.fake
        return self.fake

    def __exit__(self, *exc):
        collapsed_panel.user32 = self.old
        return False


def fake_panel():
    p = object.__new__(CollapsedPanel)
    p._hwnd = PANEL
    p.tk_hwnd = TK
    p._shown = True
    return p


def setpos(fake):
    return [c for c in fake.calls if c[0] == 'SetWindowPos']


def test_pin_ok_with_ime():
    f = FakeUser32({TK: IME1, IME1: IME2, IME2: PANEL},
                   {TK: True, PANEL: True, IME1: False, IME2: False})
    with _Patched(f):
        fake_panel()._pin_behind()
    assert not setpos(f), '输入法透明窗夹在中间时不该重插: %r' % (setpos(f),)


def test_pin_repins_after_visible_window():
    f = FakeUser32({TK: MOCK, MOCK: PANEL},
                   {TK: True, PANEL: True, MOCK: True})
    with _Patched(f):
        fake_panel()._pin_behind()
    assert setpos(f) == [('SetWindowPos', PANEL, TK)], setpos(f)


def test_pin_skips_hidden_panel():
    f = FakeUser32({TK: MOCK, MOCK: PANEL},
                   {TK: True, PANEL: False, MOCK: True})
    p = fake_panel()
    p._shown = False
    with _Patched(f):
        p._pin_behind()
    assert not setpos(f), '垫板收起时不该动 z 序'


def test_raise_pair_activates_tk():
    f = FakeUser32({TK: IME1, IME1: PANEL},
                   {TK: True, PANEL: True, IME1: False},
                   topmost=False, fg=OTHER)
    with _Patched(f):
        fake_panel()._raise_pair()
    assert [c for c in f.calls if c[0] == 'SetForegroundWindow'] == \
        [('SetForegroundWindow', TK)], f.calls
    assert not setpos(f), '激活成功时不该再翻 topmost: %r' % (setpos(f),)


def test_raise_pair_falls_back_when_activation_denied():
    f = FakeUser32({TK: IME1, IME1: PANEL},
                   {TK: True, PANEL: True, IME1: False},
                   topmost=False, fg=OTHER, allow_fg=False)
    with _Patched(f):
        fake_panel()._raise_pair()
    assert setpos(f) == [('SetWindowPos', TK, -1),
                         ('SetWindowPos', TK, -2)], setpos(f)


def test_raise_pair_topmost_does_not_demote():
    f = FakeUser32({TK: IME1, IME1: PANEL},
                   {TK: True, PANEL: True, IME1: False},
                   topmost=True, fg=OTHER)
    with _Patched(f):
        fake_panel()._raise_pair()
    assert setpos(f) == [('SetWindowPos', TK, -1)], setpos(f)
    assert not [c for c in f.calls if c[0] == 'SetForegroundWindow'], \
        'topmost 带里不抢前台'


def test_raise_pair_when_tk_foreground_only_pins():
    f = FakeUser32({TK: MOCK, MOCK: PANEL},
                   {TK: True, PANEL: True, MOCK: True},
                   topmost=False, fg=TK)
    with _Patched(f):
        fake_panel()._raise_pair()
    assert setpos(f) == [('SetWindowPos', PANEL, TK)], setpos(f)
    assert not [c for c in f.calls if c[0] == 'SetForegroundWindow']


def test_raise_pair_repins_split():
    f = FakeUser32({TK: MOCK, MOCK: PANEL},
                   {TK: True, PANEL: True, MOCK: True},
                   topmost=False, fg=OTHER)
    with _Patched(f):
        fake_panel()._raise_pair()
    assert setpos(f) == [('SetWindowPos', PANEL, TK)], setpos(f)
    assert f.fg == TK, '没把内容窗设成前台: %r' % (f.fg,)


def test_activation_style_cleared_when_not_topmost():
    f = FakeUser32({TK: PANEL}, {TK: True, PANEL: True},
                   topmost=False, panel_ex=0x08000000)
    with _Patched(f):
        fake_panel()._apply_activation_style()
    assert not (f.panel_ex & 0x08000000), hex(f.panel_ex)
    assert [c for c in f.calls if c[0] == 'SetWindowLongW'], f.calls


def test_activation_style_set_when_topmost():
    f = FakeUser32({TK: PANEL}, {TK: True, PANEL: True},
                   topmost=True, panel_ex=0)
    with _Patched(f):
        fake_panel()._apply_activation_style()
    assert f.panel_ex & 0x08000000, hex(f.panel_ex)


def test_activation_style_noop_when_matched():
    f = FakeUser32({TK: PANEL}, {TK: True, PANEL: True},
                   topmost=False, panel_ex=0)
    before = len(f.calls)
    with _Patched(f):
        fake_panel()._apply_activation_style()
    assert len(f.calls) == before, f.calls[before:]


def test_mouseactivate_follows_topmost():
    f = FakeUser32({TK: PANEL}, {TK: True, PANEL: True},
                   topmost=False, panel_ex=0)
    with _Patched(f):
        ret = fake_panel()._wndproc(PANEL, collapsed_panel.WM_MOUSEACTIVATE, 0, 0)
    assert ret == collapsed_panel.MA_ACTIVATE, ret

    f = FakeUser32({TK: PANEL}, {TK: True, PANEL: True},
                   topmost=True, panel_ex=0x08000000)
    with _Patched(f):
        ret = fake_panel()._wndproc(PANEL, collapsed_panel.WM_MOUSEACTIVATE, 0, 0)
    assert ret == collapsed_panel.MA_NOACTIVATE, ret


def main():
    check('alpha layers', test_alpha_layers)
    check('width follows state', test_width_follows_state)
    check('fit truncates', test_fit_truncates)
    check('unread keeps alpha', test_unread_changes_text_but_not_alpha)
    check('panel alpha', test_panel_alpha)
    check('panel bubble', test_panel_bubble_and_height)
    check('window.py wiring', test_source_wiring)
    check('pair: ime windows are skipped', test_pin_ok_with_ime)
    check('pair: visible window forces re-pin', test_pin_repins_after_visible_window)
    check('pair: hidden panel is left alone', test_pin_skips_hidden_panel)
    check('pair: raise activates content window', test_raise_pair_activates_tk)
    check('pair: activation denied falls back to flip',
          test_raise_pair_falls_back_when_activation_denied)
    check('pair: topmost raise does not demote', test_raise_pair_topmost_does_not_demote)
    check('pair: foreground tk only pins', test_raise_pair_when_tk_foreground_only_pins)
    check('pair: raise re-pins a split', test_raise_pair_repins_split)
    check('activation: keepOnTop off makes panel clickable',
          test_activation_style_cleared_when_not_topmost)
    check('activation: keepOnTop on keeps panel no-activate',
          test_activation_style_set_when_topmost)
    check('activation: matched style does nothing',
          test_activation_style_noop_when_matched)
    check('activation: WM_MOUSEACTIVATE follows topmost',
          test_mouseactivate_follows_topmost)
    if FAILED:
        print('%d failed' % len(FAILED))
        return 1
    print('all passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
