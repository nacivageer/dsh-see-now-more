# -*- coding: utf-8 -*-
"""check-quote.py — 无 GUI 验「引用选中文字」的编码 / chip 几何 / 发送拼装。

不创建 Tk 窗口：用 `object.__new__(Window)` 造一个没有 `__init__` 的壳，
塞假字体和假 Entry，直接调真实方法（和 watch-together 的 check-input-select.py 同一做法）。

跑法：python scripts/check-quote.py   （exit 0 = 全过）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples" / "floating-chat"))

from quote_text import (  # noqa: E402
    format_quote_text, quote_preview, split_quote_blocks,
)
from window import HitMap, LiveGlass as Window  # noqa: E402


class FakeFont:
    """每个字符 7px、行高 15px —— 只验几何关系，不验真实字宽。"""

    def measure(self, s):
        return len(str(s)) * 7

    def metrics(self, key):
        return 15 if key == "linespace" else 15


class FakeFonts:
    def get(self, size, bold=False):
        return FakeFont()


class FakeEntry:
    def __init__(self, text="", insert=0, selected=False):
        self.text = text
        self.insert = insert
        self.selected = selected

    def get(self):
        return self.text

    def index(self, which):
        return self.insert

    def selection_present(self):
        return self.selected

    def icursor(self, idx):
        self.insert = idx

    def selection_clear(self):
        pass


def test_format():
    assert format_quote_text("你好\n世界") == "> 你好\n> 世界"
    assert format_quote_text("  你好\r\n世界  ") == "> 你好\n> 世界"
    # 空行也照 DSH 的规则写成 "> "
    assert format_quote_text("a\n\nb") == "> a\n> \n> b"
    assert format_quote_text("") == ""
    # 引用文本里本来就有的 > 再套一层
    assert format_quote_text("> x") == "> > x"


def test_split():
    assert split_quote_blocks("> a\n> b\n\n正文") == [
        ("q", "a\nb"), ("text", "\n正文")]
    # 最多 3 个前导空格；4 个空格就不是引用行了
    assert split_quote_blocks("  > a\n    > b") == [
        ("q", "a"), ("text", "    > b")]
    # 空引用块丢弃
    assert split_quote_blocks("> \n>   \n正文") == [("text", "正文")]
    # 行内 > 不算
    assert split_quote_blocks("a > b") == [("text", "a > b")]
    # 引用中间夹着正文：两段都保留，顺序不变
    assert split_quote_blocks("> a\n正文\n> b") == [
        ("q", "a"), ("text", "正文"), ("q", "b")]


def test_preview():
    assert quote_preview("a\nb  c") == "a b c"
    long = "字" * 200
    got = quote_preview(long, limit=10)
    assert got == "字" * 10 + "…"


def test_chip_layout():
    w = object.__new__(Window)
    w.fonts = FakeFonts()
    chip = Window._quote_chip_layout(w, "你好\n世界", 100, 40, 500)
    x0, y0, x1, y1 = chip["rect"]
    assert x0 == 100 and y1 - y0 == Window.CHIP_H
    assert chip["preview"] == "你好 世界", "预览把换行压成空格"
    assert x0 <= chip["close"][0] < chip["close"][1] <= x1, "× 的命中区间在 chip 内"
    assert chip["preview_x"] < chip["close"][0]
    assert chip["close"][0] - x0 <= chip["width"] <= x1 - x0

    # 窄窗：chip 宽度夹在可达范围里，不能把正文挤没
    narrow = Window._quote_chip_layout(w, "你好\n世界", 100, 40, 60)
    w_n = narrow["rect"][2] - narrow["rect"][0]
    assert 40 <= w_n <= 60.5 or w_n <= 60.5, "窄窗 chip 不应超过 max_w"

    # 超长引用：预览按像素截断，以 … 结尾，宽度有上限
    longchip = Window._quote_chip_layout(w, "很长" * 2000, 100, 40, 500)
    assert longchip["preview"].endswith("…")
    assert longchip["rect"][2] - longchip["rect"][0] <= 260.5


def test_compose():
    w = object.__new__(Window)
    w._img_refs = {"[图片1]": "![图片](C:/tmp/1.png)"}
    q1 = "\ue000"
    q2 = "\ue001"
    w._draft_quotes = {q1: {"text": "你好\n世界", "at": 0}}
    assert Window._compose_send_text(w, q1 + "这句什么意思") == (
        "> 你好\n> 世界\n\n这句什么意思")
    # 只在后面打字：引用块在前
    assert Window._compose_send_text(w, "这句什么意思" + q1) == (
        "这句什么意思\n\n> 你好\n> 世界")
    # 只引用不打字
    assert Window._compose_send_text(w, q1) == "> 你好\n> 世界"
    # 两枚 + 前后文：按出现顺序，块与块之间空一行
    w._draft_quotes = {q1: {"text": "一", "at": 0}, q2: {"text": "二", "at": 0}}
    assert Window._compose_send_text(w, "前" + q1 + "中" + q2 + "后") == (
        "前\n\n> 一\n\n中\n\n> 二\n\n后")
    # 正文里的图片标记照常展开，引用原文不展开
    w._draft_quotes = {q1: {"text": "[图片1]", "at": 0}}
    assert Window._compose_send_text(w, q1 + "看[图片1]") == (
        "> [图片1]\n\n看![图片](C:/tmp/1.png)")
    # 没有引用：逐字不变（只 strip 首尾）
    w._draft_quotes = {}
    assert Window._compose_send_text(w, " 普通 ") == "普通"
    assert Window._compose_send_text(w, "[图片1]") == "![图片](C:/tmp/1.png)"


def test_parse_and_quotes_model():
    w = object.__new__(Window)
    w._hits = HitMap()
    blocks = Window._parse_blocks(w, "> 引文\n\n正文", quote_blocks=True)
    assert blocks[0] == ("q", "引文")
    assert ("text", "\n正文") in blocks
    # assistant 的 > 不动
    assert Window._parse_blocks(w, "> 引文", quote_blocks=False) == [("text", "> 引文")]


def test_set_draft_quote_inline():
    from input_model import prune as _prune
    w = object.__new__(Window)
    w.QUOTE_MAX = 4000
    w._input_active = False

    class _Entry:
        def __init__(self, text="", pos=0):
            self.text, self.pos = text, pos
            self.sel = False

        def get(self):
            return self.text

        def index(self, which):
            return self.pos if which == "insert" else len(self.text)

        def selection_present(self):
            return self.sel

        def delete(self, a, b):
            if isinstance(a, str):
                return
            if a == 0 and b == "end":
                self.text = ""
            else:
                self.text = self.text[:a] + self.text[b:]

        def insert(self, i, s):
            self.text = self.text[:i] + s + self.text[i:]

        def icursor(self, i):
            self.pos = len(self.text) if i == "end" else i

        def selection_clear(self):
            self.sel = False

        def focus_force(self):
            pass

    w._entry = _Entry("前半后半", pos=2)
    w._draft_quotes = {}
    w._sel = None
    w._focus_input = lambda *a, **k: calls.append("focus")
    w._ensure_input_open = lambda: None
    calls = []
    Window._set_draft_quote(w, "引文")
    assert len(w._draft_quotes) == 1, "应插入一枚 chip"
    marker = next(iter(w._draft_quotes))
    assert w._entry.text == "前半" + marker + "后半", "chip 应插在光标处（内联）"
    assert w._entry.pos == 3, "光标应落在 chip 后面"
    assert calls == ["focus"], "应把焦点给输入框"
    # 再引一枚：两枚都在，按插入位置排
    w._entry.pos = len(w._entry.text)
    Window._set_draft_quote(w, "第二段")
    assert len(w._draft_quotes) == 2, "支持多枚引用"
    assert len([c for c in w._entry.text if c in w._draft_quotes]) == 2
    # 删掉一枚：prune 跟着走
    keys = list(w._draft_quotes)
    w._draft_quotes = _prune(w._entry.text.replace(keys[0], "", 1), w._draft_quotes)
    assert keys[0] not in w._draft_quotes and keys[1] in w._draft_quotes



def test_quote_from_review():
    """P2：回顾窗点「引用选中文字」→ 关回顾窗、主窗前置、焦点进输入框。

    前置那一步走 `_raise_window()`（2026-11-27 加「保持置顶」后收敛到一处）：
    替掉 `_settings_cached`，两种档都验 —— 开着才进 topmost 带。
    """
    w = object.__new__(Window)
    calls = []

    class FakeRoot:
        def lift(self):
            calls.append("lift")

        def attributes(self, *a):
            calls.append(("attributes",) + a)

    w.root = FakeRoot()
    w._set_draft_quote = lambda text: calls.append(("quote", text))
    w._close_history = lambda: calls.append("close")
    w._focus_input = lambda _e=None: calls.append("focus")
    w._settings_cached = lambda: {"keepOnTop": True}

    Window._quote_choice(w, "回顾里选的", from_review=True)
    assert calls == [("quote", "回顾里选的"), "close",
                     ("attributes", "-topmost", True), "lift", "focus"]

    # 关掉保持置顶：只 lift，不许再焊回 topmost（否则开关一碰就失效）
    calls.clear()
    w._settings_cached = lambda: {"keepOnTop": False}
    Window._quote_choice(w, "回顾里选的", from_review=True)
    assert calls == [("quote", "回顾里选的"), "close", "lift", "focus"]

    # 主窗引用：只设 chip，不关窗、不动窗口
    calls.clear()
    Window._quote_choice(w, "主窗选的")
    assert calls == [("quote", "主窗选的")]


class _Ev:
    def __init__(self, x, y):
        self.x = x
        self.y = y


def test_chip_click():
    """点内联 chip：× 删这枚、正文把光标放到 chip 后面；多枚按命中区各认各的。"""
    w = object.__new__(Window)
    w._hits = HitMap()
    calls = []
    w._focus_input = lambda *a, **k: calls.append("focus")
    w._render_input = lambda: calls.append("render")
    w._draft_quotes = {}

    class _Entry:
        def __init__(self, text="a\ue000b"):
            self.text = text
            self.insert = 0

        def get(self):
            return self.text

        def icursor(self, i):
            calls.append(("icursor", i))
            self.insert = i

        def delete(self, a, b):
            calls.append(("delete", a, b))
            self.text = self.text[:a] + self.text[b:]

        def selection_clear(self):
            pass

        def selection_present(self):
            return False

    w._entry = _Entry()
    w._hits.set_list("quote", [((10, 20, 200, 40), ("\ue000", 1))])
    w._hits.set_list("quote_close", [((180, 20, 198, 40), ("\ue000", 1))])

    # ① 点 chip 正文：光标放到 chip 后面（marker 下标 + 1 = 2）
    assert Window._input_press(w, _Ev(60, 30)) == "break"
    assert calls == [("icursor", 2), "focus"], calls

    # ② 点 ×：删掉这一枚占位符，quote 跟着 prune
    calls.clear()
    w._draft_quotes = {"\ue000": {"text": "引文", "at": 0}}
    assert Window._input_press(w, _Ev(190, 30)) == "break"
    assert ("delete", 1, 2) in calls, calls
    assert w._draft_quotes == {}, "占位符删掉后 quote 应被清掉"
    assert w._entry.text == "ab"


def main() -> int:
    for fn in (test_format, test_split, test_preview, test_chip_layout,
               test_compose, test_parse_and_quotes_model, test_set_draft_quote_inline,
               test_quote_from_review, test_chip_click):
        fn()
    print("ok: 引用编码 / 内联 chip 模型 / 发送拼装 / 多枚删除 / 回顾窗引用 全过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
