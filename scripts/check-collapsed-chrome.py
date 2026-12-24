# -*- coding: utf-8 -*-
"""check-collapsed-chrome.py — 收起态不许画展开态那套底栏 / 消息气泡。

2026-12-10 实报：折叠态弹出「新消息」预览气泡时，底栏整条（「收藏」胶囊 + 白色
分割线 + 「N 个历史会话」）被画进了气泡正文，压在字上。

根因不在 `_draw_history_bar` 画的时机，而在**它和另外几个重画入口都没有收起态判据**：

  * `_draw_history_bar` 只在 `_layout()` 的展开分支里调，但 `_scroll_by`（滚轮落到
    列表那条）和 `_refresh_history_btn`（回顾窗开/关）也会调它；
  * `_scroll_by` / `_redraw_bubbles` 在收起态还会照常跑，于是滚轮或「投递回执变了」
    那拍会把消息气泡 + 滚动条铺到预览气泡上；
  * `_jump_rect` 收起时没清，「回到最新」的命中区留在原地 —— `_press` 先判命中再判
    状态，点在预览气泡的那块地方就会触发 `_jump_to_latest`，它又去重画底栏。

这个脚本不建 Tk、不碰鼠标、不读写 `~/.dsh`：用 `object.__new__(LiveGlass)` 造壳
（和 `check-notif-toggle.py` 同一做法），配假 canvas / 假字体，直接调真实方法，
记下这次画了哪些图元。另加两条源码守卫，钉住「收起时清 `_jump_rect`」和
「`_draw_history_bar` 有收起判据」。

跑法：python scripts/check-collapsed-chrome.py   （exit 0 = 全过）
"""
import inspect
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples" / "floating-chat"))

from window import HitMap, LiveGlass as Window  # noqa: E402


class FakeCanvas:
    """只记「这次画了什么」，不碰 Tk。"""

    def __init__(self):
        self.items = []
        self.deleted = []

    def delete(self, tag):
        self.deleted.append(tag)

    def create_line(self, *a, **k):
        self.items.append(("line", a, k))

    def create_polygon(self, *a, **k):
        self.items.append(("poly", a, k))

    def create_oval(self, *a, **k):
        self.items.append(("oval", a, k))

    def create_rectangle(self, *a, **k):
        self.items.append(("rect", a, k))

    def create_text(self, *a, **k):
        self.items.append(("text", a, k))

    def create_image(self, *a, **k):
        self.items.append(("image", a, k))

    def tag_raise(self, *_a, **_k):
        pass


class FakeFont:
    def measure(self, s):
        return len(str(s)) * 7

    def metrics(self, *_a, **_k):
        return 18


class FakeFonts:
    def get(self, *_a, **_k):
        return FakeFont()

    def spec(self, *_a, **_k):
        return "TkDefaultFont"


class FakeText:
    """`TextLayer.draw` 的替身：只记字，不画。"""

    def __init__(self):
        self.drawn = []

    def draw(self, x, y, txt, **_k):
        self.drawn.append((x, y, txt))

    def refresh(self):
        pass


def boom(*_a, **_k):
    raise AssertionError("收起态不该走到这里")


def make_window(collapsed=True, width=480, height=818):
    w = object.__new__(Window)
    w.canvas = FakeCanvas()
    w.text = FakeText()
    w.fonts = FakeFonts()
    w._geo = types.SimpleNamespace(width=width, height=height, input_extra=0)
    w._collapsed = collapsed
    w._hidden = False
    w._hist = None
    w._price_last = None
    w._hist_hint_end = 123
    w._price_chip_x0 = 456
    w._hits = HitMap()
    w._hits.put("history", (1, 2, 3, 4))
    w._hits.put("jump", (10, 690, 90, 712))
    w._new_below = False
    w._expanded = None
    # 这两样展开态真的会读盘 / 读时间，这里给固定的空值
    w._history_sessions = lambda: []
    w._price_chip_text = lambda: None
    return w


def test_history_bar_collapsed():
    """收起态调 `_draw_history_bar`：只许删自己那几样，一个图元都不许画。"""
    w = make_window(collapsed=True)
    Window._draw_history_bar(w)
    assert w.canvas.items == [], w.canvas.items
    assert w.text.drawn == [], w.text.drawn
    assert w._hits.get("history") is None, "收起态还留着「收藏」的命中矩形"
    assert w._hits.get("jump") is None, "收起态还留着「回到最新」的命中矩形"
    assert w._hist_hint_end == 0, w._hist_hint_end
    assert w._price_chip_x0 is None, w._price_chip_x0
    # 删过自己那两样（旧图元不能留）
    assert "historybtn" in w.canvas.deleted and "jumpbtn" in w.canvas.deleted


def test_history_bar_expanded_still_draws():
    """反向守卫：展开态那条路没被误伤 —— 胶囊、分割线、字样都还在。"""
    w = make_window(collapsed=False)
    Window._draw_history_bar(w)
    kinds = [it[0] for it in w.canvas.items]
    assert "line" in kinds, "分割线没了"
    assert "poly" in kinds, "「收藏」胶囊的底板没了"
    assert any(txt for _x, _y, txt in w.text.drawn), w.text.drawn
    _hr = w._hits.get("history")
    assert _hr is not None and _hr[2] > _hr[0]


def test_scroll_by_collapsed():
    """收起态滚轮落到列表那条：不许动滚动状态，也不许重画底栏。"""
    w = make_window(collapsed=True)
    w._scroll_max = 500
    w._scroll_target = 0
    w._follow_bottom = False
    w._new_below = True
    w._apply_scroll = boom
    w._draw_history_bar = boom
    Window._scroll_by(w, 120)
    assert w._scroll_target == 0, w._scroll_target
    assert w._new_below is True, "收起态不该顺手清「有新消息」标记"


def test_redraw_bubbles_collapsed():
    """收起态不许重建消息气泡层（画布上只有折叠条 + 预览气泡）。"""
    w = make_window(collapsed=True)
    w.FEED_LIST = True
    w._paint_bubbles = boom
    w._draw_scrollbar = boom
    Window._redraw_bubbles(w)
    assert w.canvas.deleted == [], w.canvas.deleted


def test_jump_to_latest_collapsed():
    """收起态点到残留的「回到最新」命中区：只收标记，不重画任何东西。"""
    w = make_window(collapsed=True)
    w._new_below = True
    w._scroll_max = 500
    w._scroll_target = 10
    w._redraw_bubbles = boom
    w._draw_history_bar = boom
    Window._jump_to_latest(w)
    assert w._new_below is False, w._new_below
    assert w._scroll_target == 10, w._scroll_target


def test_source_guards():
    """源码守卫：这三处判据和收起时那次清理必须写在那儿，不能只靠测试造壳。"""
    src = inspect.getsource
    bar = src(Window._draw_history_bar)
    assert '_collapsed' in bar and 'return' in bar, "`_draw_history_bar` 少了收起判据"
    assert 'self._hits.put("history"' in bar and 'self._hits.put("jump"' in bar, \
        "`_draw_history_bar` 收起/清命中区那两行没了"
    toggle = src(Window._toggle_collapse_tk)
    assert 'self._hits.clear(("history", "jump", "collapse", "btn", "img", "notif_img", "sendstate"))' in toggle, \
        "收起时没一次收掉那几样命中区"
    for name in ("_scroll_by", "_redraw_bubbles", "_jump_to_latest"):
        body = src(getattr(Window, name))
        assert '_collapsed' in body, "%s 少了收起判据" % name


def main():
    test_history_bar_collapsed()
    test_history_bar_expanded_still_draws()
    test_scroll_by_collapsed()
    test_redraw_bubbles_collapsed()
    test_jump_to_latest_collapsed()
    test_source_guards()
    print("check-collapsed-chrome: all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
