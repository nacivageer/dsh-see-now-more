# -*- coding: utf-8 -*-
"""check-input-model.py — 输入区新模型（文字 + 内联引用 chip）的纯函数契约（2026-12-17）。

不碰 Tk：直接调 `input_model` 的 insert / prune / tokenize / compose / layout /
x_at / index_at_x / unit_widths / view_indices。

跑法：python scripts/check-input-model.py   （exit 0 = 全过）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples" / "floating-chat"))

from input_model import (  # noqa: E402
    MARK_HI, MARK_LO, compose_draft, has_content, index_at_x, insert_quote,
    layout_input, line_for_index, prune, tokenize, unit_widths, view_indices, x_at,
)

FAILED = []
Q1 = "\ue000"
Q2 = "\ue001"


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


def test_insert_and_prune():
    text, quotes, m1, tr = insert_quote("前半后半", 2, "  引文\n第二行 ", {}, limit=4000, now=1)
    assert not tr and m1 is not None and Q1 <= m1 <= chr(MARK_HI)
    assert text == "前半" + m1 + "后半", "chip 应在光标处内联"
    assert quotes[m1] == {"text": "引文\n第二行", "at": 1}, "引用原文应 strip、换行归一"
    # 第二枚：marker 唯一，插在末尾；顺序按出现位置
    text2, quotes2, m2, _ = insert_quote(text, len(text), "第二段", quotes, now=2)
    assert m2 and m2 != m1 and len(quotes2) == 2
    assert text2 == text + m2
    # 空引用不插
    t3, q3, m3, _ = insert_quote("abc", 1, "   ", {}, now=3)
    assert t3 == "abc" and q3 == {} and m3 is None
    # 超长截断
    t4, q4, m4, tr4 = insert_quote("", 0, "字" * 10, {}, limit=4, now=4)
    assert tr4 and q4[m4]["text"] == "字" * 4 + "…"
    # 删掉一枚 marker：prune 把对应的 quote 清掉，另一枚保留
    t5 = text2.replace(m1, "", 1)
    q5 = prune(t5, quotes2)
    assert m1 not in q5 and m2 in q5
    # 复制一份 marker（粘贴）：仍留在 quotes 里（同一个 marker 出现两次）
    q6 = prune(text2 + m1, quotes2)
    assert m1 in q6 and m2 in q6


def test_tokenize_offsets():
    text = "ab" + Q1 + "cd" + Q2 + "e"
    quotes = {Q1: {"text": "一", "at": 1}, Q2: {"text": "二", "at": 2}}
    toks = tokenize(text, quotes)
    assert [t["kind"] for t in toks] == ["text", "quote", "text", "quote", "text"]
    assert [(t["start"], t["end"]) for t in toks] == [(0, 2), (2, 3), (3, 5), (5, 6), (6, 7)]
    assert toks[1]["marker"] == Q1 and toks[1]["quote"]["text"] == "一"
    assert toks[2]["text"] == "cd"
    assert tokenize("", {}) == []
    # 未知 marker 当普通字符
    assert tokenize("x" + Q2, {}) == [{"kind": "text", "text": "x" + Q2, "start": 0, "end": 2}]


def test_compose_and_has_content():
    quotes = {Q1: {"text": "甲\n乙", "at": 1}, Q2: {"text": "丙", "at": 2}}
    assert compose_draft(Q1, quotes) == "> 甲\n> 乙"
    assert compose_draft("问" + Q1 + "补充" + Q2 + "尾", quotes) == (
        "问\n\n> 甲\n> 乙\n\n补充\n\n> 丙\n\n尾")
    assert compose_draft(Q1 + Q2, quotes) == "> 甲\n> 乙\n\n> 丙"
    assert compose_draft(" 普通 ", {}) == "普通"
    # expand 只作用于 text run，不作用于引用原文
    assert compose_draft("看[图]" + Q1, {Q1: {"text": "[图]", "at": 1}},
                         expand=lambda s: s.replace("[图]", "![图](p)")) == (
        "看![图](p)\n\n> [图]")
    assert has_content(Q1, quotes) and has_content(Q1 + "   ", quotes)
    assert not has_content("", {}) and not has_content("   ", {})
    assert has_content("字", {}) and has_content("x" + Q1, {})


def test_layout_wrap_and_atomic_chip():
    quotes = {Q1: {"text": "引文", "at": 1}}
    text = "abcd" + Q1 + "efgh"
    toks = tokenize(text, quotes)
    cw = lambda ch: 7.0
    cm = lambda q: {"width": 50.0, "preview": "引文", "preview_off": 20, "close_off": (26, 46)}
    lines = layout_input(toks, cw, cm, 60, wrap=True)
    # abcd=28；chip 50 放不下 28+50>60 → 换行；chip 50 + e(7)=57 ≤60；
    # 再放 f 就 64 > 60 → 换行，第三行 fgh
    assert len(lines) == 3, [ln["w"] for ln in lines]
    assert "".join(it.get("text", "") for it in lines[0]["items"]) == "abcd"
    assert lines[1]["items"][0]["kind"] == "quote", "chip 必须是原子节点，不拆开"
    assert lines[1]["items"][0]["w"] == 50.0
    assert "".join(it.get("text", "") for it in lines[1]["items"][1:]) == "e"
    assert "".join(it.get("text", "") for it in lines[2]["items"]) == "fgh"
    assert (lines[0]["start"], lines[0]["end"]) == (0, 4)
    assert (lines[1]["start"], lines[1]["end"]) == (4, 6)
    assert (lines[2]["start"], lines[2]["end"]) == (6, 9)
    # 单行（不折行）：全在一行，x 累加
    one = layout_input(toks, cw, cm, 60, wrap=False)
    assert len(one) == 1
    kinds = [it["kind"] for it in one[0]["items"]]
    assert kinds == ["text", "quote", "text"]
    assert [it["x"] for it in one[0]["items"]] == [0.0, 28.0, 78.0]
    assert one[0]["w"] == 106.0
    # chip 比整行还宽：封顶到 max_w（不溢出）
    tiny = layout_input(toks, cw, cm, 30, wrap=True)
    assert all(it["w"] <= 30 for ln in tiny for it in ln["items"])


def test_index_geometry():
    quotes = {Q1: {"text": "引文", "at": 1}}
    text = "ab" + Q1 + "cd"
    toks = tokenize(text, quotes)
    cw = lambda ch: 7.0
    cm = lambda q: {"width": 50.0, "preview": "引文", "preview_off": 20, "close_off": (26, 46)}
    lines = layout_input(toks, cw, cm, 200, wrap=False)
    # x 偏移：a=0,b=7,chip 14..64,c=64,d=71
    assert x_at(lines, 0, 0, cw) == 0.0
    assert x_at(lines, 0, 2, cw) == 14.0
    assert x_at(lines, 0, 3, cw) == 64.0, "chip 后边界应在 chip 右缘"
    assert x_at(lines, 0, 5, cw) == 78.0
    assert index_at_x(lines, 0, 3.0, cw) == 0
    assert index_at_x(lines, 0, 20.0, cw) == 2, "点在 chip 左半 → chip 前"
    assert index_at_x(lines, 0, 50.0, cw) == 3, "点在 chip 右半 → chip 后"
    assert index_at_x(lines, 0, 66.0, cw) == 3
    assert index_at_x(lines, 0, 75.0, cw) == 5
    # 折行后行边界算上一行
    lines2 = layout_input(toks, cw, cm, 60, wrap=True)
    assert line_for_index(lines2, 4) == 1, "行边界（上一行末 == 下一行首）算上一行"
    assert line_for_index(lines2, 5) == 2


def test_unit_widths_and_view():
    quotes = {Q1: {"text": "引文", "at": 1}}
    text = "abcdef" + Q1 + "ghij"
    cw = lambda ch: 7.0
    cm = lambda q: {"width": 50.0, "preview": "引文", "preview_off": 20, "close_off": (26, 46)}
    units = unit_widths(text, quotes, cw, cm)
    assert len(units) == len(text)
    assert units[6] == 50.0 and units[0] == 7.0
    # 光标在末尾：可视窗口把 chip 和尾部文字装进来（chip 是一整枚单位）
    start, end = view_indices(units, 100, len(text), 0)
    assert start > 0 and end == len(text)
    assert sum(units[start:end]) <= 100
    # 光标在头：start=0
    s2, e2 = view_indices(units, 100, 0, 0)
    assert s2 == 0 and e2 > 0
    # 空文本
    assert view_indices([], 100, 0, 0) == (0, 0)


for name, fn in [
    ("insert_quote / prune", test_insert_and_prune),
    ("tokenize offsets", test_tokenize_offsets),
    ("compose / has_content", test_compose_and_has_content),
    ("layout wrap + atomic chip", test_layout_wrap_and_atomic_chip),
    ("x_at / index_at_x / line_for_index", test_index_geometry),
    ("unit_widths / view_indices", test_unit_widths_and_view),
]:
    check(name, fn)

if FAILED:
    print("\n%d failed" % len(FAILED))
    sys.exit(1)
print("\nall passed")
