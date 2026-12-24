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
    assert dr.reason_text("timeout") == "暂未收到确认，消息可能已送达。"
    assert dr.reason_text("flush-failed") == "消息已排队，保存结果尚未确认。"
    assert dr.reason_text("resolve-failed") == "找不到关联的会话，请检查会话绑定。"
    assert dr.reason_text("no-session-id") == "找不到关联的会话，请检查会话绑定。"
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
    assert 'extra = 15 if view["tip"] else 0' in draw, "可点胶囊没给 info 标记留位"
    assert "create_oval(ix - 4.5" in draw and 'self.text.draw(ix, cy, "i"' in draw, \
        "可点胶囊缺小型 info 标记"
    assert "stamp_y - 1, stamp_y + 19" in draw, "胶囊高度还是偏紧的 16px"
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
                     "_delivery_wrap_lines(", "x0 >= 8.0", "x1 = float(ax0) - gap",
                     "c.create_polygon((x1 - 0.5, cy_draw - 6.0", "bold=True"):
        assert expected in tip, "提示卡绘制缺 %s" % expected
    # 先试左侧，左侧放不下才走「上方 / 下方」回退
    assert tip.index("x0 >= 8.0") < tip.index("y0 = float(ay0) - 6.0 - card_h"), \
        "提示卡没有优先放左侧"
    assert "pad_x, pad_y, title_gap = 14.0, 12.0, 5.0" in tip, "提示卡内边距/标题间距没放宽"
    assert "delete(\"deliverytip\")" in method_body("_hide_delivery_tip")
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

        def delete(self, tag):
            self.items = [it for it in self.items
                          if tag not in it[1].get("tags", ())]
            self.polys = [it for it in self.polys
                          if tag not in it[1].get("tags", ())]
            self.ovals = [it for it in self.ovals
                          if tag not in it[1].get("tags", ())]

        def create_polygon(self, pts, **kw):
            self.items.append(("poly", kw))
            self.polys.append((list(pts), kw))

        def create_oval(self, *a, **kw):
            self.items.append(("oval", kw))
            self.ovals.append((tuple(a), kw))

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
    # 开卡：unknown + timeout → 优先放胶囊左侧，带指向胶囊的三角；灰蓝点不是红
    cls._toggle_delivery_tip(w, "1")
    assert w._delivery_tip == "1"
    polys = w.canvas.polys
    assert len(polys) == 2, "左侧提示卡 = 圆角底板 + 指向胶囊的三角"
    card_pts, card_kw = polys[0]
    tri_pts, tri_kw = polys[1]
    assert card_kw["tags"] == ("deliverytip",) and tri_kw["tags"] == ("deliverytip",)
    assert card_kw["fill"] == dr.TIP_FILL["unknown"], card_kw
    assert card_kw["outline"] == dr.TIP_EDGE["unknown"], card_kw
    assert max(card_pts[0::2]) <= 400.0 - 8.0 + 0.01, "提示卡应在胶囊左侧"
    assert min(card_pts[1::2]) < 208 < max(card_pts[1::2]), "提示卡应垂直对到胶囊所在行"
    assert max(tri_pts[0::2]) > 400.0 - 8.0, "三角要指向胶囊"
    ovals = w.canvas.ovals
    assert len(ovals) == 1 and ovals[0][1]["fill"] == "#8e9db2", "unknown 应画灰蓝点，不是红"
    assert len(w.text.drawn) == 2
    first, second = w.text.drawn
    assert first[2] == "结果待核" and first[3]["fill"] == "#8e9db2"
    assert first[3]["bold"] is True and first[3]["size"] == 10
    assert second[2] == "暂未收到确认，消息可能已送达。" and second[3]["fill"] == "#dfe9f6"
    assert first[3]["adapt"] is False and second[3]["adapt"] is False
    # 再点同一枚 → 关闭，tag 清空
    cls._toggle_delivery_tip(w, "1")
    assert w._delivery_tip is None
    assert not w.canvas.items and not w.canvas.polys and not w.canvas.ovals
    # 点另一枚：failed + resolve-failed → 红点、暗红底/边 + 新文案
    cls._toggle_delivery_tip(w, "2")
    assert w._delivery_tip == "2"
    oval = w.canvas.ovals[0][1]
    assert oval["fill"] == "#e05a5a"
    assert w.text.drawn[-1][2] == "找不到关联的会话，请检查会话绑定。"
    assert w.canvas.polys[0][1]["fill"] == dr.TIP_FILL["failed"]
    assert w.canvas.polys[0][1]["outline"] == dr.TIP_EDGE["failed"]
    assert len(w.canvas.items) == 3, "左侧提示卡 = 底板 + 三角 + 状态点（文字走 FakeText）"
    # delivered / 无原因 → 点了也不开卡
    cls._toggle_delivery_tip(w, "3")
    assert w._delivery_tip is None
    cls._toggle_delivery_tip(w, "4")
    assert w._delivery_tip is None
    assert not w.canvas.items

    # 窄窗 + 胶囊靠左 → 左侧放不下，回退到上方/下方，不出三角；原因折成两行
    w2, cls = _fake_win()
    w2._geo.width = 200
    w2._send_rects = {"1": (120.0, 200.0, 180.0, 216.0)}
    before = len(w2.text.drawn)
    cls._toggle_delivery_tip(w2, "1")
    assert w2._delivery_tip == "1"
    assert len(w2.canvas.polys) == 1, "回退布局不应画指向三角"
    assert len(w2.canvas.ovals) == 1
    new_texts = w2.text.drawn[before:]
    assert len(new_texts) == 3, "回退布局：标题 1 行 + 原因折 2 行，实得 %r" % ([t[2] for t in new_texts],)
    assert new_texts[0][2] == "结果待核"
    assert "".join(t[2] for t in new_texts[1:]) == "暂未收到确认，消息可能已送达。"
    assert all(t[2] != "" for t in new_texts)
    body = method_body("_draw_delivery_tip")
    assert "if y0 < float(view_top) + 4.0:" in body and "y0 = float(ay1) + 6.0" in body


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
    test_load_and_state_wiring()
    test_draw_send_state_and_hits()
    test_tip_draw_and_lifecycle()
    test_fakewin_toggle_draw()
    test_fakewin_send_state_and_wiring()
    test_hitmap_sendstate_list()
    print("all passed")


if __name__ == "__main__":
    main()
