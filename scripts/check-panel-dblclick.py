# -*- coding: utf-8 -*-
"""check-panel-dblclick.py — 双击落在垫板上，不许把玻璃藏掉。

2026-12-11 实报：双击收起态「新消息」气泡，气泡底色整个消失，正文浮在桌面上。
根因：垫板（parity 那扇无字玻璃）的 `_wndproc` 没有接 `WM_LBUTTONDBLCLK`，落到基类
`CollapsedStrip._wndproc` —— 那是**旧折叠条**的逻辑：「发一条 expand + 把窗藏起来」。
但垫板的事件队列只有 `_poll_panel_events` 在收，它只认 `panel_expand` / `panel_close`
…，「expand」没人接：玻璃藏了、窗没展开，Tk 停在收起态，正文就露在桌面上了。

同一天的第二条（保持置顶关着）：「点一下气泡，文字暗一下又亮」。普通 band 下点透明
像素会把垫板激活（`MA_ACTIVATE`），激活把玻璃抬到 Tk 前面盖住正文，要等 120ms 的
z 序自查才缩回去。现在 `WM_ACTIVATE` 里当场 `_pin_behind()`。

这个脚本不建窗口、不碰鼠标、不读写 `~/.dsh`：用 `object.__new__(CollapsedPanel)` 造
空壳，把两边的 `user32` 换成记账的假对象，直接调真实 `_wndproc`。验四件事：

  1. `WM_LBUTTONDBLCLK` 什么都不做（不藏窗、不发事件）；
  2. `WM_ACTIVATE` 激活后当场压回 Tk 后面（失活那下不动作）；
  3. 别的消息照旧往下传（`WM_PAINT` 仍会走基类，返回 0）；
  4. 源码守卫：垫板那份 `_wndproc` 里有这两条分支，基类那条「双击=展开」还在。

跑法：python scripts/check-panel-dblclick.py   （exit 0 = 全过）
"""
import inspect
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples" / "floating-chat"))

import collapsed_panel as cp  # noqa: E402
import collapsed_strip as core  # noqa: E402
from collapsed_panel import CollapsedPanel  # noqa: E402

WM_LBUTTONDBLCLK = 0x0203
WM_PAINT = 0x000F
SW_HIDE = 0


class FakeUser32:
    """只记账；任何调用的返回值都够用（这些分支只关心「有没有调」）。"""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def call(*a, **k):
            self.calls.append((name, a))
            return 0
        return call

    def hide_calls(self):
        return [c for c in self.calls if c[0] == "ShowWindow" and c[1][1] == SW_HIDE]


def make_panel():
    p = object.__new__(CollapsedPanel)
    p._drag = None
    p._size = (480, 818)
    p._hwnd = 1
    p._state = {}
    p.events = []
    p._queue_event = lambda ev: p.events.append(ev)
    return p


class patched_user32:
    """临时换掉两个模块里的 user32（基类看 `core.user32`，垫板看 `cp.user32`）。"""

    def __enter__(self):
        self.fake = FakeUser32()
        self._old_core, self._old_cp = core.user32, cp.user32
        core.user32 = cp.user32 = self.fake
        return self.fake

    def __exit__(self, *a):
        core.user32, cp.user32 = self._old_core, self._old_cp
        return False


def test_dblclick_is_noop():
    p = make_panel()
    with patched_user32() as fake:
        r = CollapsedPanel._wndproc(p, 1, WM_LBUTTONDBLCLK, 0, 0)
    assert r == 0, r
    assert p.events == [], "双击还往队列里塞了事件：%r" % (p.events,)
    assert fake.hide_calls() == [], "双击把垫板藏起来了：%r" % (fake.calls,)


def test_other_messages_still_fall_through():
    """反向守卫：不是把所有消息都吞掉 —— WM_PAINT 仍走基类（ValidateRect）。"""
    p = make_panel()
    with patched_user32() as fake:
        r = CollapsedPanel._wndproc(p, 1, WM_PAINT, 0, 0)
    assert r == 0, r
    assert [c[0] for c in fake.calls] == ["ValidateRect"], fake.calls


def test_activate_repins_behind():
    """激活那一下会把玻璃抬到 Tk 前面 —— 必须当场压回去，别等 120ms 自查。

    2026-12-11 实报（保持置顶关）：「点一下气泡，文字暗一下又亮」。
    """
    p = make_panel()
    p._shown = True
    p.tk_hwnd = 2
    p.pins = []

    def pin():
        p.pins.append("pin")
    p._pin_behind = pin

    r = CollapsedPanel._wndproc(p, 1, 0x0006, 1, 0)      # WA_ACTIVE
    assert r == 0, r
    assert p.pins == ["pin"], "激活后没有当场压回 Tk 后面：%r" % (p.pins,)

    p.pins = []
    CollapsedPanel._wndproc(p, 1, 0x0006, 0, 0)          # WA_INACTIVE：不该动
    assert p.pins == [], p.pins


def test_source_guards():
    src = inspect.getsource(CollapsedPanel._wndproc)
    assert "0x0203" in src or "WM_LBUTTONDBLCLK" in src, "垫板没接 WM_LBUTTONDBLCLK"
    assert "0x0006" in src or "WM_ACTIVATE" in src, "垫板没接 WM_ACTIVATE"
    base = inspect.getsource(core.CollapsedStrip._wndproc)
    assert "WM_LBUTTONDBLCLK" in base and "SW_HIDE" in base, \
        "基类那条「双击=展开」被误删了（旧折叠条靠它）"


def main():
    test_dblclick_is_noop()
    test_activate_repins_behind()
    test_other_messages_still_fall_through()
    test_source_guards()
    print("check-panel-dblclick: all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
