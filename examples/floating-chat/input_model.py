# -*- coding: utf-8 -*-
"""input_model.py — 输入区草稿模型：文字 + 内联引用 chip（不 import Tk）。

隐藏的 Tk Entry 仍是键盘 / IME 宿主，但它存的文字里每个引用 chip 是一枚私有区
占位字符（PUA，U+E000–U+F8FF，每枚唯一）；`quotes` 字典记占位符 → {text, at}。
这样 chip 和正文在同一条文本流里：

  - 渲染：`tokenize` 把文本切成 text run 与 quote 节点，再按宽度排成行
    （`layout_input`）；chip 是原子节点，放不下就整枚折到下一行；
  - 编辑：和普通字符一样被光标跨过、被选区包住、被退格 / Delete 删掉；删掉的
    占位符由 `prune` 连对应的 quote 一起清掉；
  - 发送：`compose_draft` 按出现顺序拼成 DSH 同款 Markdown —— 引用块与相邻正文 /
    引用之间空一行（和 DSH composer 的 QuoteNode 序列化同口径）。

纯 Python、不碰 Tk：`scripts/check-input-model.py` 直接用假字体调这些函数。
"""
from quote_text import format_quote_text

MARK_LO = 0xE000          # 私有区起点（每枚 chip 一枚唯一字符）
MARK_HI = 0xF8FF


def is_marker(ch) -> bool:
    return len(ch) == 1 and MARK_LO <= ord(ch) <= MARK_HI


def new_marker(text, quotes):
    """找一枚当前文本 / quotes 都没用过的占位字符；用完了返回 None。"""
    used = {ch for ch in str(text or "") if is_marker(ch)}
    used.update((quotes or {}).keys())
    for code in range(MARK_LO, MARK_HI + 1):
        ch = chr(code)
        if ch not in used:
            return ch
    return None


def insert_quote(text, ins, quote_text, quotes, limit=4000, now=None):
    """在 ins 处插一枚引用 chip。

    返回 `(新文本, 新 quotes, marker, 是否截断)`；空引用返回 `(原文本, 原 quotes, None, False)`。
    文本里其它 chip 原样保留，marker 插在光标处 —— chip 在正文流里的位置就是插入点。
    """
    text = str(text or "")
    quotes = dict(quotes or {})
    raw = str(quote_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return text, quotes, None, False
    truncated = bool(limit) and len(raw) > limit
    if truncated:
        raw = raw[:limit] + "…"
    marker = new_marker(text, quotes)
    if marker is None:
        return text, quotes, None, False
    ins = max(0, min(len(text), int(ins)))
    quotes[marker] = {"text": raw, "at": now}
    return text[:ins] + marker + text[ins:], quotes, marker, truncated


def prune(text, quotes):
    """只留下还在文本里的 marker 对应的引用（占位符被删掉，引用自动跟着走）。"""
    present = set(str(text or ""))
    return {k: v for k, v in (quotes or {}).items() if k in present}


def tokenize(text, quotes):
    """把草稿切成 `[{kind:'text'|'quote', start, end, ...}]`，索引按原始文本算。"""
    text = str(text or "")
    quotes = quotes or {}
    out = []
    buf = []
    buf_start = 0
    for i, ch in enumerate(text):
        if ch in quotes:
            if buf:
                out.append({"kind": "text", "text": "".join(buf),
                            "start": buf_start, "end": i})
                buf = []
            out.append({"kind": "quote", "marker": ch, "start": i, "end": i + 1,
                        "quote": quotes[ch]})
            buf_start = i + 1
        else:
            if not buf:
                buf_start = i
            buf.append(ch)
    if buf:
        out.append({"kind": "text", "text": "".join(buf),
                    "start": buf_start, "end": len(text)})
    return out


def compose_draft(text, quotes, expand=None):
    """草稿 → 发出去的正文；没有引用时和原来的正文逐字同形（只 strip 首尾）。

    每个 text run 先过 `expand`（图片标记 `[图片N]` → Markdown），再 strip 首尾；
    quote 节点按出现顺序 `format_quote_text`；块与块之间空一行（DSH composer 同口径）。
    """
    blocks = []
    for tok in tokenize(text, quotes):
        if tok["kind"] == "quote":
            s = format_quote_text(str(tok["quote"].get("text") or ""))
        else:
            s = expand(tok["text"]) if expand else tok["text"]
            s = str(s or "").strip()
        if s:
            blocks.append(s)
    return "\n\n".join(blocks)


def has_content(text, quotes=None):
    """有非空白正文，或挂着引用 chip，才算能发。"""
    t = str(text or "")
    if prune(t, quotes or {}):
        return True
    return bool("".join(ch for ch in t if not is_marker(ch)).strip())


# ---------------------------------------------------------------- 排版

def layout_input(tokens, char_w, chip_metrics, max_w, wrap=True):
    """把 token 流排成行。

    `char_w(ch)` 给单字宽度；`chip_metrics(quote)` 给 `{"width": ...}`（其余字段原样
    带着走，画的时候用）。`max_w` 为 None 或 `wrap=False` 时排成单行。

    返回 lines：[{items: [...], w, start, end}]；item 是
      text  : {kind:'text', text, start, end, x, w}
      quote : {kind:'quote', marker, start, end, x, w, chip}
    x 相对行首，start/end 是原始文本里的字符索引（含占位符）。
    """
    lines = []

    def new_line():
        ln = {"items": [], "w": 0.0, "start": None, "end": None}
        lines.append(ln)
        return ln

    cur = new_line()

    def touch(idx):
        if cur["start"] is None:
            cur["start"] = idx
        cur["end"] = idx + 1

    def add_text(ch, idx, cw):
        nonlocal cur
        if wrap and max_w is not None and cur["items"] and cur["w"] + cw > max_w:
            cur = new_line()
        last = cur["items"][-1] if cur["items"] else None
        if (last is not None and last["kind"] == "text"
                and last["end"] == idx and last["start"] + len(last["text"]) == idx):
            last["text"] += ch
            last["end"] = idx + 1
            last["w"] += cw
        else:
            cur["items"].append({"kind": "text", "text": ch, "start": idx,
                                 "end": idx + 1, "x": cur["w"], "w": cw})
        cur["w"] += cw
        touch(idx)

    for tok in tokens:
        if tok["kind"] == "text":
            for j, ch in enumerate(tok["text"]):
                add_text(ch, tok["start"] + j, char_w(ch))
            continue
        idx = tok["start"]
        m = chip_metrics(tok["quote"])
        w = float(m["width"])
        if max_w is not None and w > max_w:
            w = float(max_w)
        if wrap and max_w is not None and cur["items"] and cur["w"] + w > max_w:
            cur = new_line()
        cur["items"].append({"kind": "quote", "marker": tok["marker"], "start": idx,
                             "end": idx + 1, "x": cur["w"], "w": w, "chip": m})
        cur["w"] += w
        touch(idx)
    if len(lines) == 1 and not lines[0]["items"]:
        lines[0]["start"] = 0
        lines[0]["end"] = 0
    return lines


def line_for_index(lines, ins):
    """索引落在哪一行：按旧口径，行边界（上一行末 == 下一行首）算上一行。"""
    if not lines:
        return 0
    for i, ln in enumerate(lines):
        if ln["start"] <= ins <= ln["end"]:
            return i
    return len(lines) - 1


def x_at(lines, li, idx, char_w):
    """索引在本行内的 x 偏移（相对行首）；边界落在上一项末尾。"""
    if not lines:
        return 0.0
    ln = lines[max(0, min(len(lines) - 1, li))]
    x = 0.0
    for it in ln["items"]:
        if idx >= it["end"]:
            x = it["x"] + it["w"]
            continue
        if idx <= it["start"]:
            return it["x"]
        if it["kind"] == "text":
            return it["x"] + sum(char_w(ch) for ch in it["text"][: idx - it["start"]])
        return it["x"]
    return x


def index_at_x(lines, li, x, char_w):
    """本行内 x（相对行首）→ 字符索引；按中点判归属。"""
    if not lines:
        return 0
    ln = lines[max(0, min(len(lines) - 1, li))]
    if x <= 0:
        return ln["start"] if ln["items"] else ln["start"]
    for it in ln["items"]:
        if x < it["x"] + it["w"] / 2:
            if it["kind"] == "text":
                acc = it["x"]
                for j, ch in enumerate(it["text"]):
                    cw = char_w(ch)
                    if x < acc + cw / 2:
                        return it["start"] + j
                    acc += cw
                return it["end"]
            return it["start"]
        if x <= it["x"] + it["w"]:
            if it["kind"] == "quote":
                return it["end"]
    return ln["end"]


def unit_widths(text, quotes, char_w, chip_metrics):
    """每个字符位置占的宽度：普通字按字宽，chip 占位符按整个 chip 宽。"""
    text = str(text or "")
    quotes = quotes or {}
    out = []
    for ch in text:
        if ch in quotes:
            out.append(float(chip_metrics(quotes[ch])["width"]))
        else:
            out.append(float(char_w(ch)))
    return out


def view_indices(units, max_w, ins, prev_start):
    """单行横向滚动：返回可见区间 [start, end)。按旧 `_input_view` 的规矩，单位换成 token 宽度。"""
    n = len(units)
    if n <= 0:
        return 0, 0
    ins = max(0, min(n, ins))

    def end_from(s):
        e, w = s, 0.0
        while e < n:
            c = units[e]
            if w + c > max_w:
                break
            w += c
            e += 1
        return e

    start = max(0, min(n - 1, int(prev_start or 0)))
    end = end_from(start)
    if ins < start:
        start = max(0, ins - 1)
    elif ins >= end:
        s, w = ins, 0.0
        while s > 0:
            c = units[s - 1]
            if w + c > max_w - 2:
                break
            w += c
            s -= 1
        start = s
    elif end == n and start > 0:
        w = sum(units[start:n])
        while start > 0:
            c = units[start - 1]
            if w + c > max_w:
                break
            w += c
            start -= 1
    return start, end_from(start)
