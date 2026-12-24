# -*- coding: utf-8 -*-
"""check-delivery-receipts.py — 浮窗投递回执三态 + 原因提示卡（Tk / 不 Tk 两段）。

2026-12-24：
  1. 纯函数 `examples/floating-chat/delivery_receipts.py`：旧 `{at, ok}` 行兼容、
     `state`+`reason` 读取、后写覆盖先写、坏行跳过、四态文案与颜色、原因文案；
  2. `window.py` 源码守卫：读取/判定/画胶囊走新口径；只给 failed/unknown 带原因画
     可点命中区；点击开关、关闭时机（点别处 / Esc / 滚轮 / 展开收起 / 重绘 / 失焦）、
     临时层不参与排版、调试钉住入口；
  3. 用 FakeWin（不建 Tk）跑 `_toggle_delivery_tip` / `_draw_delivery_tip`：
     开卡 / 再点关 / 上方放不下翻到下方 / delivered 不给卡 / 卡片不越出视口。

跑法：python scripts/check-delivery-receipts.py   （打印 all passed，exit 0）
"""
import json
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples" / "floating-chat"))

import delivery_receipts as dr  # noqa: E402

SRC = (ROOT / "examples" / "floating-chat" / "window.py").read_text(encoding="utf-8")


def method_body(name):
    """截出 4 空格缩进的方法体（嵌套 def 是 8 空格，不会误切）。"""
    i = SRC.find("    def %s(" % name)
    assert i >= 0, "找不到方法 %s" % name
    j = SRC.find("\n    def ", i + 10)
    return SRC[i:j if j > 0 else len(SRC)]


# ---------------------------------------------------------------- 1. 纯函数

def test_parse_old_and_new_records():
    lines = [
        json.dumps({"at": 1001, "ok": True, "t": 1}),          # 旧：已送达
        json.dumps({"at": 1002, "ok": False, "t": 1}),         # 旧：发送失败（无原因）
        json.dumps({"at": 1003, "state": "unknown", "reason": "flush-failed", "ok": False, "t": 2}),
        json.dumps({"at": 1004, "state": "failed", "reason": "resolve-failed", "ok": False, "t": 2}),
        json.dumps({"at": 1005, "state": "delivered", "ok": True, "t": 2}),
        json.dumps({"at": 1006, "state": "delivered", "reason": "x", "ok": True, "t": 2}),
        json.dumps({"at": 1007, "state": "unknown", "reason": "timeout", "ok": False}),
        json.dumps({"at": 1007, "state": "delivered", "ok": True}),      # 后写覆盖先写
        "", "not json", "[1,2]", "null",
        json.dumps({"state": "unknown", "reason": "timeout", "ok": False}),   # 缺 at
        json.dumps({"at": "oops", "ok": True}),                               # 坏 at
        json.dumps({"at": 1008, "ok": False}),                                # 旧失败
        json.dumps({"at": 1009, "ok": True}),
        json.dumps({"at": 1009, "ok": False}),                                # 后写覆盖先写（旧格式）
        json.dumps({"at": 1010, "state": "bogus", "ok": False}),              # 坏 state → 按 ok 兜底
        json.dumps({"at": 1011, "state": "bogus"}),                           # 坏 state 无 ok → 跳过
        json.dumps({"at": 1012, "state": "failed"}),                          # 缺 reason → 不编原因
        json.dumps({"at": 1013, "state": "unknown", "reason": "  "}),         # 空白 reason → 不编原因
    ]
    out = dr.parse_lines(lines)
    assert out["1001"] == ("delivered", ""), out.get("1001")
    assert out["1002"] == ("failed", ""), out.get("1002")
    assert out["1003"] == ("unknown", "flush-failed"), out.get("1003")
    assert out["1004"] == ("failed", "resolve-failed"), out.get("1004")
    assert out["1005"] == ("delivered", ""), out.get("1005")
    assert out["1006"] == ("delivered", ""), "delivered 不带原因"
    assert out["1007"] == ("delivered", ""), "同 at 后写覆盖先写"
    assert "1008" in out and out["1008"][0] == "failed"
    assert out["1009"] == ("failed", ""), "旧行同 at 后写覆盖先写"
    assert out["1010"] == ("failed", ""), "坏 state 按 ok 兜底"
    assert "1011" not in out, "坏 state 无 ok 要跳过"
    assert out["1012"] == ("failed", ""), "缺 reason 不编原因"
    assert out["1013"] == ("unknown", ""), "空白 reason 不编原因"


def test_parse_record_edge_cases():
    assert dr.parse_record(None) is None
    assert dr.parse_record({}) is None
    assert dr.parse_record({"at": 0, "ok": True}) is None
    assert dr.parse_record({"at": -5, "ok": True}) is None
    assert dr.parse_record({"at": 10, "ok": True}) == ("10", "delivered", "")
    assert dr.parse_record({"at": 10, "ok": "false"}) == ("10", "delivered", ""), "旧读法 bool(str) 为真，保持一致"
    assert dr.parse_record({"at": 10, "state": "unknown", "ok": True}) == ("10", "unknown", ""), \
        "state 优先于 ok"
    long_reason = "x" * 300
    got = dr.parse_record({"at": 10, "state": "failed", "reason": long_reason})
    assert got[0] == "10" and got[1] == "failed" and len(got[2]) == 160


def test_send_view_labels_colours_and_stale():
    now = 1_800_000_000.0
    at_ms = int(now * 1000)
    # 旧 {ok:true} → 已送达（绿）；旧 {ok:false} → 发送失败（红，无原因无提示卡）
    v = dr.send_view(("delivered", ""), at_ms, now)
    assert v["state"] == "delivered" and v["label"] == "已送达" and v["color"] == "#3ddc84"
    assert v["tip"] is False
    v = dr.send_view(("failed", ""), at_ms, now)
    assert v["state"] == "failed" and v["label"] == "发送失败" and v["color"] == "#e05a5a"
    assert v["tip"] is False, "旧回执无原因 → 不给提示卡入口"
    # 新 unknown → 结果待核（灰蓝，不是红）；带原因才可点
    v = dr.send_view(("unknown", "timeout"), at_ms, now)
    assert v["state"] == "unknown" and v["label"] == "结果待核" and v["color"] == "#8e9db2"
    assert v["color"] != "#e05a5a" and v["tip"] is True and v["reason"] == "timeout"
    v = dr.send_view(("unknown", ""), at_ms, now)
    assert v["label"] == "结果待核" and v["tip"] is False
    # failed + reason → 红 + 可点
    v = dr.send_view(("failed", "resolve-failed"), at_ms, now)
    assert v["label"] == "发送失败" and v["color"] == "#e05a5a" and v["tip"] is True
    # 无记录未超 120 秒 → 发送中（橙）；超过 → 结果待核（灰蓝、无原因无提示卡）
    v = dr.send_view(None, at_ms - 119_000, now)
    assert v["state"] == "sending" and v["label"] == "发送中" and v["color"] == "#f0a020"
    assert v["tip"] is False
    v = dr.send_view(None, at_ms - 121_000, now)
    assert v["state"] == "unknown" and v["label"] == "结果待核" and v["color"] == "#8e9db2"
    assert v["tip"] is False and v["reason"] == ""
    # 非法 at → 当 0 岁（发送中），不炸
    v = dr.send_view(None, "oops", now)
    assert v["label"] == "发送中"
    # 旧未确认文案不再出现
    assert "未确认" not in dr.LABELS.values()
    # 四态颜色
    assert dr.COLORS == {"sending": "#f0a020", "delivered": "#3ddc84",
                         "failed": "#e05a5a", "unknown": "#8e9db2"}
    assert dr.LABELS == {"sending": "发送中", "delivered": "已送达",
                         "failed": "发送失败", "unknown": "结果待核"}


def test_reason_text():
    assert dr.reason_text("timeout") == "暂未收到确认，\n消息可能已送达。"
    assert dr.reason_text("flush-failed") == "消息已排队，\n保存结果未确认。"
    assert dr.reason_text("resolve-failed") == "找不到关联的会话\n请检查会话绑定。"
    assert dr.reason_text("no-session-id") == "找不到关联的会话\n请检查会话绑定。"
    assert dr.reason_text("no-session-controller") == "会话服务尚未就绪。"
    assert dr.reason_text("unknown") == "原因未知。"
    assert dr.reason_text("foo-bar") == "foo-bar"
    long_raw = "E" * 120
    got = dr.reason_text(long_raw)
    assert len(got) <= 48 and got.endswith("…"), got
    assert dr.reason_text("") == "" and dr.reason_text(None) == ""


def test_wrap_lines_and_tip_palette():
    measure = lambda s: len(s) * 10
    assert dr.wrap_lines("", measure, 100) == []
    assert dr.wrap_lines("abc", measure, 100, 2) == ["abc"]
    # 显式换行且每行放得下 → 按语义分行（不把「可能 / 已送达」拆开）
    assert dr.wrap_lines("暂未收到确认，\n消息可能已送达。", measure, 200, 2) == \
        ["暂未收到确认，", "消息可能已送达。"]
    lines = dr.wrap_lines("一二三四五六七八九十甲乙丙丁戊", measure, 100, 2)
    assert lines == ["一二三四五六七八九十", "甲乙丙丁戊"], lines
    long_lines = dr.wrap_lines("一" * 30, measure, 100, 2)
    assert len(long_lines) == 2, long_lines
    assert long_lines[0] == "一" * 10
    assert long_lines[1].endswith("…") and len(long_lines[1]) == 10
    assert measure(long_lines[1]) <= 100
    # 提示卡按状态轻微染色，unknown 不是红色系；delivered 没有卡片配色
    assert dr.TIP_FILL["unknown"] != dr.TIP_FILL["failed"]
    assert dr.TIP_EDGE["unknown"] != "#e05a5a"
    assert set(dr.TIP_FILL) == {"failed", "unknown"}
    # 可点胶囊的 info 符号：失败叹号、待核问号（颜色仍由 send_view 的状态色给）
    assert dr.TIP_GLYPH == {"failed": "!", "unknown": "?"}
    assert dr.TIP_GLYPH["failed"] == "!" and dr.TIP_GLYPH["unknown"] == "?"


def test_choose_tip_position_avoids_messages():
    bounds = (8.0, 84.0, 612.0, 560.0)
    # fixture（620 宽）里的「结果待核」：上一条助手气泡在左（x 43..365, y 238..273），
    # 本条用户气泡在右（x 195..578, y 318..380），胶囊在 (365,296,475,316)。
    # 卡 128x85：left 会压到气泡；above_left (x=365..493, y=203..288) 与助手气泡
    # 只在 x=365 处相接（无面积重叠）→ 0 重叠。
    pos = dr.choose_tip_position(
        128, 87, (365, 296, 475, 316), bounds,
        [(43, 238, 365, 273), (195, 318, 578, 380)], primary=(195, 318, 578, 380))
    assert pos["placement"] == "above_left", pos
    assert pos["score"] == 0, pos
    assert pos["pointer"] == "down" and not pos["connector"]
    assert pos["x0"] == 365 and abs(pos["y1"] - (296 - 8)) < 0.01
    # 同样布局，若把胶囊放回 560 宽真实窗的位置，above_left 仍应优先被选中（不遮气泡）
    # 「发送失败」：上一条用户气泡 y 318..382，本条用户气泡 y 445..505，都在 x 195..578；
    # 胶囊 (360,405,470,425)，卡 140x85 → 左侧贴胶囊仍会压住气泡，dock_left
    # (x=8..148) 落在左侧留白列 → 0 重叠，且需细线连到胶囊。
    pos2 = dr.choose_tip_position(
        140, 85, (360, 405, 470, 425), bounds,
        [(195, 318, 578, 382), (195, 445, 578, 505)], primary=(195, 445, 578, 505))
    assert pos2["placement"] == "dock_left", pos2
    assert pos2["score"] == 0 and pos2["connector"] is True and pos2["pointer"] == "right"
    assert pos2["x0"] == 8 and abs((pos2["y0"] + pos2["y1"]) / 2 - 415) < 0.01
    # 没有气泡：左侧贴胶囊（第一候选）0 重叠；绝不允许盖住胶囊本身
    pos3 = dr.choose_tip_position(128, 85, (365, 296, 475, 316), bounds, [], None)
    assert pos3["placement"] == "left" and pos3["score"] == 0, pos3
    assert pos3["x1"] <= 365 - 8 + 0.01
    cap = (365, 296, 475, 316)
    for p in (pos, pos2, pos3):
        r = (p["x0"], p["y0"], p["x1"], p["y1"])
        assert dr._rect_overlap(r, cap) == 0, "提示卡盖住了胶囊：%r" % (p,)
    # 实际字宽（620 窗）时 unknown 卡 168x104：above_left 会压到最上面那条用户气泡
    # （x365..533, y173..277 × y128..203 → 5040）；dock_left_top (x8..176, y285..389)
    # 落到助手气泡下方、右侧气泡左侧的留白 → 0 重叠。
    w_bubbles = [(194, 128, 582, 203), (40, 234, 360, 279),
                 (194, 310, 582, 386), (194, 416, 582, 492)]
    pos4 = dr.choose_tip_position(168, 104, (365, 285, 480, 305), (8, 84, 612, 604),
                                  w_bubbles, primary=w_bubbles[2])
    assert pos4["placement"] == "dock_left_top" and pos4["score"] == 0, pos4
    assert pos4["x0"] == 8 and pos4["y0"] == 285
    assert pos4["connector"] is True and pos4["pointer"] == "right"


# ---------------------------------------------------------------- 2. 源码守卫

def test_load_and_state_wiring():
    load = method_body("_load_delivered")
    assert "_parse_delivered_lines(lines)" in load, "读取没走纯函数（state+reason / 旧行兼容）"
    assert "bool(rec.get" not in load, "还在用旧的布尔读法"
    state = method_body("_send_view")
    assert "_delivery_send_view(self._delivered.get(str(at or \"\")), at, time.time()" in state, \
        "_send_view 没读 (state, reason) 走纯判定"
    assert 'return view["label"], view["color"]' in method_body("_send_state")
    # _poll_chat 里回执变化仍只重画气泡，不整窗重排
    poll = method_body("_poll_chat")
    assert "if self._load_delivered():\n                self._redraw_bubbles()" in poll


def test_draw_send_state_and_hits():
    draw = method_body("_draw_send_state")
    assert 'view["tip"]' in draw and '"sendstate"' in draw, "没给可点胶囊登记命中区"
    assert 'self._send_rects[key] = rect' in draw
    assert "self._hits.add(\"sendstate\", rect, key)" in draw
    assert 'stamp_ls = float(f9.metrics("linespace"))' in draw, "胶囊高度没按实际字体行高走"
    assert "icon_d = max(12.0, min(18.0, cap_h - 4.0)) if view[\"tip\"] else 0.0" in draw, \
        "info 圆标没按行高 / DPI 缩放"
    assert "cap_h = max(16.0, min(24.0, stamp_ls - 2.0))" in draw, "胶囊高度没跟 DPI 走"
    assert "ir = icon_d / 2.0" in draw, "info 圆标半径不是按直径算"
    assert "ix = x1 - icon_margin - ir" in draw, "info 圆标位置没按直径/边距算"
    assert "create_oval(ix - ir, cy - ir, ix + ir, cy + ir" in draw, "info 圆标缺圆环"
    assert '_DELIVERY_TIP_GLYPH.get(view["state"], "?")' in draw, "info 圆内符号没按状态区分"
    assert "glyph_px = max(9, int(round(icon_d * 0.72)))" in draw, "符号像素字号没跟圆标直径走"
    assert "self.canvas.create_text(ix, cy, text=glyph, fill=col" in draw, "info 圆内没画问号 / 叹号"
    assert "font=self.fonts.spec(-glyph_px, True)" in draw, "info 符号不是按像素字号居中"
    assert "create_oval(ix - dot_r" not in draw and "create_line(ix, cy - ir * 0.06" not in draw, \
        "还在画旧的几何「i」"
    assert 'self.text.draw(ix, cy, "i"' not in draw, "还在小圆里塞字体字符"
    assert "extra = (icon_margin + icon_d - 2.0) if view[\"tip\"] else 0.0" in draw, \
        "可点胶囊没按 icon 直径给圆标留位"
    paint = method_body("_paint_bubbles")
    assert 'self._hits.set_list("sendstate", [])' in paint, "每帧没重置 sendstate 命中区"
    assert "self._send_rects = {}" in paint
    assert "self._hide_delivery_tip()" in paint, "重绘 / 重排前没收提示卡"
    assert '_delivery_tip_pin' in paint, "缺受控截图的调试钉住入口"
    press = method_body("_press")
    tip_i = press.index('self._hits.pick("sendstate"')
    drag_i = press.index("self._drag = (")
    assert tip_i < drag_i, "提示卡命中必须在进入拖动之前处理"
    assert "self._toggle_delivery_tip(_tip_key)" in press and "return" in press[tip_i:tip_i + 420]
    assert "self._hide_delivery_tip()" in press, "点别处没收提示卡"
    hover = method_body("_hover")
    assert 'self._hits.pick("sendstate"' in hover and 'hand2' in hover, "可点胶囊没有手形光标提示"


def test_tip_draw_and_lifecycle():
    tip = method_body("_draw_delivery_tip")
    for expected in ('tags=("deliverytip",)', '_DELIVERY_TIP_FILL', '_DELIVERY_TIP_EDGE',
                     'fill="#dfe9f6"', 'tag_raise("deliverytip")', 'view["tip"]',
                     "_delivery_reason_text(view[\"reason\"])", "adapt=False", "per_char=False",
                     "_delivery_wrap_lines(", "bold=True", "_delivery_choose_tip(",
                     'self._hits.entries("bubble")', "primary = r",
                     'pointer == "right"', 'pointer == "down"', 'pointer == "up"',
                     'pointer == "left"', "c.create_line(x1 + 7.0"):
        assert expected in tip, "提示卡绘制缺 %s" % expected
    # 位置不再写死「左侧优先」，而是按可见气泡重叠面积选；拿不到命中表时仍有回退布局
    assert "x0 >= 8.0" not in tip and "cy_draw" not in tip, "还留着写死的左置布局"
    assert tip.index("_delivery_choose_tip(") < tip.index('pointer == "right"')
    assert "pad_x, pad_y, title_gap = 12.0, 12.0, 5.0" in tip, "提示卡内边距/标题间距被改回去了"
    assert "def entries(self, kind: str):" in SRC, "HitMap 缺 entries（提示卡避让气泡用）"
    hide_body = method_body("_hide_delivery_tip")
    assert "delete(\"deliverytip\")" in hide_body
    assert 'pin = getattr(self, "_delivery_tip_pin", "")' in hide_body and "return" in hide_body, \
        "调试钉住态会被失焦 / 重绘收掉（自动化截图会时有时无）"
    toggle = method_body("_toggle_delivery_tip")
    assert 'if getattr(self, "_delivery_tip", None) == key:' in toggle
    assert "self._hide_delivery_tip()" in toggle
    assert "self._draw_delivery_tip(key, rect)" in toggle

    # 生命周期：这些入口都要主动收掉提示卡
    for name in ("_wheel", "_toggle_expand", "_collapse_expanded",
                 "_collapse_to_strip", "_expand_from_strip", "_toggle_collapse_tk"):
        assert "self._hide_delivery_tip()" in method_body(name), "%s 没收提示卡" % name
    assert "self._hide_delivery_tip()" in method_body("_escape"), "Esc 没收提示卡"
    assert '_hide_delivery_tip' in method_body("run") and "FocusOut" in method_body("run"), \
        "点到窗外（失焦）没收提示卡"
    # 收起时命中区要一起清
    toggle_tk = method_body("_toggle_collapse_tk")
    assert '"sendstate"' in toggle_tk and "self._hits.clear((" in toggle_tk
    # 不做悬停 tooltip：_draw_send_state / 提示卡里不许出现 after 延迟触发
    assert ".after(" not in tip and ".after(" not in method_body("_draw_send_state")
    # 旧的「未确认」不再出现
    assert "未确认" not in method_body("_send_state")
    assert "未确认" not in method_body("_draw_send_state")


# ---------------------------------------------------------------- 3. FakeWin 行为

def _fake_win():
    from window import LiveGlass, HitMap
    w = object.__new__(LiveGlass)
    w._geo = types.SimpleNamespace(width=520, height=700)
    w._view = (80, 560)

    class FakeCanvas:
        def __init__(self):
            self.items = []   # (kind, kwargs)
            self.polys = []   # (pts, kwargs) for geometry asserts
            self.ovals = []   # (args, kwargs)
            self.lines = []   # (args, kwargs)

        def delete(self, tag):
            self.items = [it for it in self.items
                          if tag not in it[1].get("tags", ())]
            self.polys = [it for it in self.polys
                          if tag not in it[1].get("tags", ())]
            self.ovals = [it for it in self.ovals
                          if tag not in it[1].get("tags", ())]
            self.lines = [it for it in self.lines
                          if tag not in it[1].get("tags", ())]

        def create_polygon(self, pts, **kw):
            self.items.append(("poly", kw))
            self.polys.append((list(pts), kw))

        def create_oval(self, *a, **kw):
            self.items.append(("oval", kw))
            self.ovals.append((tuple(a), kw))

        def create_line(self, *a, **kw):
            self.items.append(("line", kw))
            self.lines.append((tuple(a), kw))

        def tag_raise(self, tag):
            pass

    class FakeFont:
        def __init__(self, size=9):
            self.size = size

        def measure(self, text):
            return len(text) * self.size

        def metrics(self, name):
            return 20 if self.size >= 10 else 18

    class FakeFonts:
        def get(self, size, bold=False):
            return FakeFont(size)

    class FakeText:
        def __init__(self):
            self.drawn = []

        def draw(self, x, y, text, **kw):
            self.drawn.append((x, y, text, kw))

    w.canvas = FakeCanvas()
    w.fonts = FakeFonts()
    w.text = FakeText()
    w._delivery_tip = None
    w._send_rects = {}
    w._hits = HitMap()

    view_map = {
        "1": {"state": "unknown", "label": "结果待核", "color": "#8e9db2",
              "reason": "timeout", "tip": True},
        "2": {"state": "failed", "label": "发送失败", "color": "#e05a5a",
              "reason": "resolve-failed", "tip": True},
        "3": {"state": "delivered", "label": "已送达", "color": "#3ddc84",
              "reason": "", "tip": False},
        "4": {"state": "unknown", "label": "结果待核", "color": "#8e9db2",
              "reason": "", "tip": False},
    }
    w._send_view = lambda at: view_map[str(at)]
    return w, LiveGlass


def test_fakewin_toggle_draw():
    w, cls = _fake_win()
    w._send_rects = {"1": (400.0, 200.0, 480.0, 216.0),
                     "2": (400.0, 300.0, 480.0, 316.0),
                     "3": (400.0, 300.0, 460.0, 316.0)}
    # 没有气泡数据时：仍可用（第一候选是胶囊左侧）+ 两行语义文案不叠字
    cls._toggle_delivery_tip(w, "1")
    assert w._delivery_tip == "1"
    polys = w.canvas.polys
    assert len(polys) == 2, "提示卡 = 圆角底板 + 指向胶囊的三角"
    card_pts, card_kw = polys[0]
    tri_pts, tri_kw = polys[1]
    assert card_kw["tags"] == ("deliverytip",) and tri_kw["tags"] == ("deliverytip",)
    assert card_kw["fill"] == dr.TIP_FILL["unknown"], card_kw
    assert card_kw["outline"] == dr.TIP_EDGE["unknown"], card_kw
    assert max(card_pts[0::2]) <= 400.0 - 8.0 + 0.01, "无气泡时提示卡在胶囊左侧"
    assert min(card_pts[1::2]) < 208 < max(card_pts[1::2]), "提示卡应垂直对到胶囊所在行"
    assert max(tri_pts[0::2]) > 400.0 - 8.0, "三角要指向胶囊"
    ovals = w.canvas.ovals
    assert len(ovals) == 1 and ovals[0][1]["fill"] == "#8e9db2", "unknown 应画灰蓝点，不是红"
    assert len(w.text.drawn) == 3
    first, second, third = w.text.drawn
    assert first[2] == "结果待核" and first[3]["fill"] == "#8e9db2"
    assert first[3]["bold"] is True and first[3]["size"] == 10
    assert second[2] == "暂未收到确认，" and third[2] == "消息可能已送达。"
    assert second[3]["fill"] == "#dfe9f6" and third[3]["fill"] == "#dfe9f6"
    assert first[3]["adapt"] is False and second[3]["adapt"] is False
    # 再点同一枚 → 关闭，tag 清空
    cls._toggle_delivery_tip(w, "1")
    assert w._delivery_tip is None
    assert not w.canvas.items and not w.canvas.polys and not w.canvas.ovals

    # 真实布局形状（620 宽）：unknown + timeout → above_left，不压任何气泡
    w3, cls = _fake_win()
    w3._geo.width = 620
    w3._view = (84.0, 620.0)
    w3._send_rects = {"1": (365.0, 296.0, 475.0, 316.0)}
    w3._hits.set_list("bubble", [])
    w3._hits.add("bubble", (43.0, 238.0, 365.0, 273.0), {"key": "assistant"})
    w3._hits.add("bubble", (195.0, 318.0, 578.0, 380.0), {"key": "1"})
    cls._toggle_delivery_tip(w3, "1")
    assert w3._delivery_tip == "1"
    card_pts, _kw = w3.canvas.polys[0]
    tri_pts, _kw = w3.canvas.polys[1]
    # 假字体量出来卡宽 100、高 85 → x=365..465, y=203..288（胶囊上方）
    assert min(card_pts[0::2]) == 365.0 and abs(max(card_pts[1::2]) - 288.0) < 0.01, card_pts
    assert max(tri_pts[1::2]) > max(card_pts[1::2]), "上方提示卡的三角应朝下指向胶囊"
    assert not w3.canvas.lines, "贴得近不需要连接线"

    # failed + resolve-failed：两侧气泡都占着，dock_left（左侧留白列）0 重叠 + 细线连到胶囊
    w4, cls = _fake_win()
    w4._geo.width = 620
    w4._view = (84.0, 620.0)
    w4._send_rects = {"2": (360.0, 405.0, 470.0, 425.0),
                      "3": (360.0, 405.0, 450.0, 425.0),
                      "4": (360.0, 405.0, 450.0, 425.0)}
    w4._hits.set_list("bubble", [])
    w4._hits.add("bubble", (195.0, 318.0, 578.0, 382.0), {"key": "other"})
    w4._hits.add("bubble", (195.0, 445.0, 578.0, 505.0), {"key": "2"})
    cls._toggle_delivery_tip(w4, "2")
    assert w4._delivery_tip == "2"
    card_pts, kw = w4.canvas.polys[0]
    assert min(card_pts[0::2]) == 8.0, "应落在左侧留白列（x0=8）"
    assert kw["fill"] == dr.TIP_FILL["failed"] and kw["outline"] == dr.TIP_EDGE["failed"]
    assert len(w4.canvas.lines) == 1, "dock_left 应画细线连到胶囊"
    line_args, line_kw = w4.canvas.lines[0]
    assert line_kw["tags"] == ("deliverytip",)
    assert max(line_args[:2]) > min(card_pts[0::2]) and line_args[2] == 360.0 - 2.0
    assert [t[2] for t in w4.text.drawn] == [
        "发送失败", "找不到关联的会话", "请检查会话绑定。",
    ], [t[2] for t in w4.text.drawn]
    assert w4.canvas.ovals[0][1]["fill"] == "#e05a5a"

    # delivered / 无原因 → 点了也不开卡
    cls._toggle_delivery_tip(w4, "3")
    assert w4._delivery_tip is None
    cls._toggle_delivery_tip(w4, "4")
    assert w4._delivery_tip is None
    assert not w4.canvas.items

    # 窄窗 + 胶囊靠左 → 左侧放不下，自动改用上方（三角朝下）；文案按语义两行
    w2, cls = _fake_win()
    w2._geo.width = 200
    w2._send_rects = {"1": (60.0, 200.0, 120.0, 216.0)}
    before = len(w2.text.drawn)
    cls._toggle_delivery_tip(w2, "1")
    assert w2._delivery_tip == "1"
    assert len(w2.canvas.polys) == 2 and len(w2.canvas.ovals) == 1
    card_pts, _kw = w2.canvas.polys[0]
    tri_pts, _kw = w2.canvas.polys[1]
    assert max(tri_pts[1::2]) > max(card_pts[1::2]), "窄窗应改放到上方，三角朝下"
    new_texts = w2.text.drawn[before:]
    assert [t[2] for t in new_texts] == ["结果待核", "暂未收到确认，", "消息可能已送达。"]


def test_fakewin_send_state_and_wiring():
    w, cls = _fake_win()
    now_ms = int(time.time() * 1000)
    w._delivered = {
        str(now_ms - 1000): ("delivered", ""),
        str(now_ms - 2000): ("failed", "resolve-failed"),
        str(now_ms - 3000): ("unknown", "flush-failed"),
        str(now_ms - 4000): ("unknown", ""),
    }
    w.SEND_STALE_SEC = 120.0
    # _send_view / _send_state 用真实实现（覆盖上面的 lambda）
    w._send_view = types.MethodType(cls._send_view, w)
    w._send_state = types.MethodType(cls._send_state, w)
    assert cls._send_state(w, now_ms - 1000) == ("已送达", "#3ddc84")
    assert cls._send_state(w, now_ms - 2000) == ("发送失败", "#e05a5a")
    assert cls._send_state(w, now_ms - 3000) == ("结果待核", "#8e9db2")
    assert cls._send_state(w, now_ms - 4000) == ("结果待核", "#8e9db2")
    # 无记录：未超 120 秒 → 发送中；超过 → 结果待核（不是「未确认」）
    assert cls._send_state(w, now_ms - 5000) == ("发送中", "#f0a020")
    assert cls._send_state(w, now_ms - 130_000) == ("结果待核", "#8e9db2")


def test_hitmap_sendstate_list():
    from window import HitMap
    h = HitMap()
    h.set_list("sendstate", [])
    h.add("sendstate", (10, 10, 80, 26), "1001")
    h.add("sendstate", (90, 10, 160, 26), "1002")
    assert h.pick("sendstate", 50, 20) == (True, "1001")
    assert h.pick("sendstate", 100, 20) == (True, "1002")
    assert h.pick("sendstate", 85, 20) == (False, None)
    # 重绘整批重置后旧坐标不再命中
    h.set_list("sendstate", [])
    assert h.pick("sendstate", 50, 20) == (False, None)
    h.set_list("sendstate", [])
    h.add("sendstate", (300, 10, 380, 26), "1003")
    assert h.pick("sendstate", 50, 20) == (False, None)
    h.clear(("sendstate",))
    assert h.pick("sendstate", 310, 20) == (False, None)


def main():
    test_parse_old_and_new_records()
    test_parse_record_edge_cases()
    test_send_view_labels_colours_and_stale()
    test_reason_text()
    test_wrap_lines_and_tip_palette()
    test_choose_tip_position_avoids_messages()
    test_load_and_state_wiring()
    test_draw_send_state_and_hits()
    test_tip_draw_and_lifecycle()
    test_fakewin_toggle_draw()
    test_fakewin_send_state_and_wiring()
    test_hitmap_sendstate_list()
    print("all passed")


if __name__ == "__main__":
    main()
