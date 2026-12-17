# -*- coding: utf-8 -*-
"""check-status-line.py — 气泡下面那行状态：小图标 + 值得关注的状态上色（2026-12-17）。

不建真窗口：用 object.__new__(LiveGlass) 造壳，塞假 canvas / text_layer / fonts。
验这些契约：
  1. `_status_info` 六种 tone 的文字与映射；没状态时返回 None；
  2. 常态（已完成 / 已分叉）保持灰，运行中 / 出错 / 已停止 / 已阻止各有不同颜色；
  3. 每个 tone 都画图标（至少一个 Canvas 图形），文字颜色与图标一致、
     `adapt=False`（否则状态色会被 TextLayer.adapt 按背景翻回黑/白）；
  4. 分叉图标是 DSH 同款：主干分两叉，两个末端是空心小圆（3 条线 + 2 个圆）；
  5. 整组（图标 + 间隔 + 文字）在 cx 处居中：图标在文字左边；
  6. 主窗 `_feed_measure` / `_paint_bubbles` 与回顾窗 `_hist_measure` / `_hist_paint`
     都把 tone 带上并走 `_paint_status`（两处画法不许再分叉写死颜色）。

不碰 Tk、不碰鼠标、不读写 ~/.dsh。
跑法：python scripts/check-status-line.py   （exit 0 = 全过）
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples" / "floating-chat"))

from window import LiveGlass  # noqa: E402

FAILED = []
TONES = ("running", "completed", "error", "stopped", "blocked", "forked")
NEUTRAL = "#7f8b9c"


def astr(s):
    return str(s).encode("ascii", "backslashreplace").decode("ascii")


def check(name, fn):
    try:
        fn()
    except AssertionError as exc:
        FAILED.append((name, str(exc)))
        print("FAIL %s: %s" % (astr(name), astr(exc)))
    except Exception as exc:  # noqa: BLE001
        FAILED.append((name, repr(exc)))
        print("ERROR %s: %s" % (astr(name), astr(repr(exc))))
    else:
        print("ok   %s" % astr(name))


class FakeCanvas:
    def __init__(self):
        self.shapes = []

    def _add(self, kind, coords, kwargs):
        self.shapes.append({"kind": kind, "coords": list(coords), "kw": kwargs})

    def create_polygon(self, *coords, **kw):
        self._add("polygon", coords, kw)

    def create_line(self, *coords, **kw):
        self._add("line", coords, kw)

    def create_rectangle(self, *coords, **kw):
        self._add("rectangle", coords, kw)

    def create_oval(self, *coords, **kw):
        self._add("oval", coords, kw)


class FakeFont:
    linespace = 16

    def measure(self, text):
        return 10 * len(text)

    def metrics(self, key):
        assert key == "linespace", key
        return self.linespace


class FakeFonts:
    def get(self, size, bold=False):
        assert size == 10, size
        return FakeFont()


class FakeTextLayer:
    def __init__(self):
        self.draws = []

    def draw(self, x, y, text, **kw):
        self.draws.append({"x": x, "y": y, "text": text, **kw})


def make_window(turn_states):
    w = object.__new__(LiveGlass)
    w._turn_states = turn_states
    w._load_turn_states = lambda: False
    w.fonts = FakeFonts()
    return w


def make_paint_window():
    return make_window({})


def paint(tone, text="x"):
    w = make_paint_window()
    c = FakeCanvas()
    t = FakeTextLayer()
    entry = {"kind": "status", "text": text, "tone": tone, "list_y": 0, "h": 28}
    w._paint_status(c, t, 200.0, 100.0, entry, ("bubbles",))
    return c, t


def test_info_mapping():
    cases = {
        "running": ({"state": "running"}, "运行中", "running"),
        "completed": ({"state": "completed", "startedAt": 1000, "endedAt": 91000},
                      "已完成，用时 1 分 30 秒", "completed"),
        "completed_zero": ({"state": "completed", "startedAt": 0, "endedAt": 90000},
                           "已完成", "completed"),
        "completed_nodur": ({"state": "completed"}, "已完成", "completed"),
        "error": ({"state": "error"}, "出错", "error"),
        "stopped": ({"state": "stopped", "reason": "aborted"}, "已停止", "stopped"),
        "max_tokens": ({"state": "stopped", "reason": "max-tokens"},
                       "已停止（超出长度）", "stopped"),
        "blocked": ({"state": "stopped", "reason": "blocked"}, "已阻止", "blocked"),
        "forked": ({"state": "stopped", "reason": "forked"}, "已分叉", "forked"),
    }
    for name, (info, text, tone) in cases.items():
        w = make_window({"sid": info})
        got = w._status_info("sid")
        assert got == {"text": text, "tone": tone}, "%s -> %r" % (name, got)
        assert w._status_text("sid") == text, "%s wrapper" % name
    w = make_window({})
    assert w._status_info("sid") is None, "没状态应返回 None"
    assert w._status_text("sid") == "", "没状态 wrapper 应为空串"


def test_colors():
    w = make_paint_window()
    colors = w.STATUS_COLORS
    assert set(colors) == set(TONES), "STATUS_COLORS 的键不是六种 tone"
    for tone in TONES:
        assert re.match(r"^#[0-9a-fA-F]{6}$", colors[tone]), "%s 颜色形状不对" % tone
    assert colors["completed"] == NEUTRAL and colors["forked"] == NEUTRAL, \
        "常态（已完成 / 已分叉）应保持灰"
    notable = ("running", "error", "stopped", "blocked")
    for tone in notable:
        assert colors[tone] != NEUTRAL, "%s 应上色" % tone
    assert len({colors[t] for t in notable}) == len(notable), "值得关注的四种状态颜色要能区分"


def test_each_tone_draws_icon_and_text():
    for tone in TONES:
        c, t = paint(tone, "已停止（超出长度）")
        color = make_paint_window().STATUS_COLORS[tone]
        assert c.shapes, "%s 没画图标" % tone
        for sh in c.shapes:
            assert sh["kw"].get("tags") == ("bubbles",), "%s 图标标签不对: %r" % (tone, sh["kw"])
            if sh["kind"] == "polygon":
                assert sh["kw"].get("fill") == color, "%s 图标颜色不对" % tone
            elif sh["kind"] == "rectangle":
                assert sh["kw"].get("fill") == color, "%s 图标颜色不对" % tone
            elif sh["kind"] == "line":
                assert sh["kw"].get("fill") == color, "%s 图标颜色不对" % tone
            elif sh["kind"] == "oval":
                assert sh["kw"].get("outline") == color, "%s 图标颜色不对" % tone
        assert len(t.draws) == 1, "%s 应只画一行文字" % tone
        d = t.draws[0]
        assert d["text"] == "已停止（超出长度）", "%s 文案不应改" % tone
        assert d["fill"] == color, "%s 文字颜色应与图标一致" % tone
        assert d["size"] == 10, "%s 字号应为 10" % tone
        assert d["adapt"] is False, "%s 状态色必须 adapt=False" % tone
        assert d["anchor"] == "w", "%s 文字应左对齐（整组靠计算居中）" % tone
        xs = [v for sh in c.shapes for v in sh["coords"][0::2]]
        assert max(xs) <= d["x"], "%s 图标应整个在文字左边（max=%r text=%r）" % (tone, max(xs), d["x"])


def test_fork_icon_matches_dsh():
    c, _ = paint("forked", "已分叉")
    kinds = [sh["kind"] for sh in c.shapes]
    assert kinds.count("line") == 3, "分叉应为 3 条线（主干 + 上下两叉），实际 %r" % kinds
    assert kinds.count("oval") == 2, "分叉末端应有 2 个空心小圆，实际 %r" % kinds
    for sh in c.shapes:
        if sh["kind"] == "oval":
            assert "fill" not in sh["kw"] or not sh["kw"].get("fill"), "分支末端应是空心圆"
    # 两圆在岔口右侧，一上一下
    ovals = [sh["coords"] for sh in c.shapes if sh["kind"] == "oval"]
    assert ovals[0][1] < ovals[1][1], "两个圆应一上一下"


def test_centered_group_and_tags():
    c, t = paint("running", "运行中")
    d = t.draws[0]
    text_w = 10 * len("运行中")
    ls = FakeFont.linespace
    s = max(9, round(ls * 0.62))
    gap = max(4, round(s * 0.45))
    left = 200.0 - (s + gap + text_w) / 2.0
    assert abs(d["x"] - (left + s + gap)) < 1e-6, "文字起点不在居中位置"
    assert d["y"] == 100.0 and d["tags"] == ("bubbles",)
    xs = [v for sh in c.shapes for v in sh["coords"][0::2]]
    assert abs(min(xs) - left) < 0.75 * s, "图标左缘应贴近整组左缘"


def test_both_surfaces_wired_to_one_painter():
    src = (ROOT / "examples" / "floating-chat" / "window.py").read_text(encoding="utf-8")
    assert src.count('self._paint_status(') >= 2, "主窗与回顾窗都应走 _paint_status"
    assert src.count('"tone": status["tone"]') == 2, "两处布局都应把 tone 带进 status 条目"
    assert src.count('fill="#7f8b9c"') <= 1, "画 status 的地方不许再写死灰色（应在 STATUS_COLORS 里）"
    assert src.count('get("kind") == "status"') >= 2, "两处绘制入口都应识别 status 条目"


for name, fn in [
    ("_status_info mapping", test_info_mapping),
    ("STATUS_COLORS", test_colors),
    ("each tone draws icon + text", test_each_tone_draws_icon_and_text),
    ("fork icon matches DSH", test_fork_icon_matches_dsh),
    ("centered group + tags", test_centered_group_and_tags),
    ("both surfaces share _paint_status", test_both_surfaces_wired_to_one_painter),
]:
    check(name, fn)

if FAILED:
    print("\n%d failed" % len(FAILED))
    sys.exit(1)
print("\nall passed")
