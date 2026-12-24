# -*- coding: utf-8 -*-
"""check-hit-map.py — 命中区必须都走 HitMap，不许再散装成 `self._xxx_rect`。

2026-12-14 起把「画的时候顺手写命中矩形、判的时候各抄一遍区间比较」收成一张表：
画只 `put`、判只 `hit`、状态切换时 `clear` 一批、垫板进程要的 `hits` 列表走 `export`。

为什么值得钉住：`_paint_bubbles` / `_settings_paint` 那几个最大的绘制方法都是
「画的同时顺手写命中区」。不先把命中区从绘制里剥出来，换视觉模板就等于改交互——
而这类回归不会在截图里露头，只会表现为「按钮偶尔点不中」。

这个脚本不建 Tk、不碰鼠标、不读写 `~/.dsh`，验三件事：

  1. `HitMap` 的 put / get / hit / clear / export 语义（含 None、缺失 kind、边界含在内）；
  2. 源码守卫：已经迁进表的那批旧属性名不许回来（`_title_tri_rect` / `_title_close_rect` /
     `_bind_btn_rect` / `_collapse_rect` / `_jump_rect` / `_history_rect`）；
  3. 源码守卫：`_draw_header` 写完四回、`_press` 判到七回、`_toggle_collapse_tk` 用 `clear`
     一次收三样、`_panel_state` 的外部 kind 名没变。

跑法：python scripts/check-hit-map.py   （打印 all passed，exit 0）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples" / "floating-chat"))

from window import HitMap  # noqa: E402

SRC = (ROOT / "examples" / "floating-chat" / "window.py").read_text(encoding="utf-8")

# 已经迁进 HitMap 的旧属性名（还有一批 list 形状的没迁，见清单）
GONE = ("_title_tri_rect", "_title_close_rect", "_bind_btn_rect",
        "_collapse_rect", "_jump_rect", "_history_rect",
        "_bubble_hits", "_btn_hits", "_img_hits", "_notif_img_hits", "_quote_hit")


def method_body(name):
    """截出 4 空格缩进的方法体（嵌套 def 是 8 空格，不会误切）。"""
    i = SRC.find("    def %s(" % name)
    assert i >= 0, "找不到方法 %s" % name
    j = SRC.find("\n    def ", i + 10)
    return SRC[i:j if j > 0 else len(SRC)]


def main():
    # 1. 语义
    h = HitMap()
    h.put("a", (10, 10, 20, 20))
    h.put("b", None)
    assert h.get("a") == (10, 10, 20, 20)
    assert h.get("b") is None and h.get("nope") is None
    assert h.hit("a", 15, 15)
    assert h.hit("a", 10, 10) and h.hit("a", 20, 20)      # 边界含在内，和旧代码一致
    assert not h.hit("a", 9, 15) and not h.hit("a", 15, 21)
    assert not h.hit("b", 15, 15) and not h.hit("nope", 15, 15)
    assert h.export((("a", "x"), ("b", "y"), ("nope", "z"))) == [(10, 10, 20, 20, "x")]
    assert h.export((("b", "y"),)) == []

    h.clear(("a", "b", "nope"))
    assert h.get("a") is None and not h.hit("a", 15, 15)
    assert h.export((("a", "x"),)) == []

    # 2. 迁过的旧属性一律不许回来
    for old in GONE:
        assert old not in SRC, "旧属性还在：%s" % old

    # 3. 写入 / 判定 / 收尾 / 导出各就各位
    header = method_body("_draw_header")
    assert header.count("self._hits.put(") == 4, (
        "`_draw_header` 里 put 应有 4 处（tri / close / setbtn 成功 / setbtn 异常），实得 %d"
        % header.count("self._hits.put("))
    for kind in ("title_tri", "title_close", "setbtn"):
        assert 'self._hits.put("%s"' % kind in header, "`_draw_header` 少了 put(%s)" % kind
    assert 'self._hits.put("setbtn", None)' in header, "`_draw_header` 异常分支没清 setbtn"

    press = method_body("_press")
    assert press.count("self._hits.hit(") == 7, (
        "`_press` 里 hit 应有 7 处（setbtn 守卫 / close / tri / jump / history / setbtn 开关 / collapse），实得 %d"
        % press.count("self._hits.hit("))
    for kind in ("title_close", "title_tri", "jump", "history", "collapse", "setbtn"):
        assert 'self._hits.hit("%s"' % kind in press, "`_press` 少了 hit(%s)" % kind

    assert press.count("self._hits.pick(") == 4, (
        "`_press` 里 pick 应有 4 处（sendstate / btn / img / notif_img），实得 %d"
        % press.count("self._hits.pick("))
    assert 'self._hits.pick("sendstate"' in press, "`_press` 少了 pick(sendstate)（投递提示卡入口）"

    for lst in ("btn", "img", "bubble", "sendstate"):
        assert 'self._hits.set_list("%s"' % lst in method_body("_paint_bubbles"), (
            "`_paint_bubbles` 没有 set_list(%s) —— 每帧重建的列表必须整批重置" % lst)
    menu = method_body("_img_menu_open")
    assert menu.count("self._hits.pick(") == 3, (
        "`_img_menu_open` 里 pick 应有 3 处（img / notif_img / bubble），实得 %d"
        % menu.count("self._hits.pick("))

    ipress = method_body("_input_press")
    assert 'self._hits.pick("quote_close"' in ipress and 'self._hits.pick("quote",' in ipress, (
        "`_input_press` 里引用 chip 没走 pick(quote_close) / pick(quote)（内联后可有多枚）")

    toggle = method_body("_toggle_collapse_tk")
    assert 'self._hits.clear(("history", "jump", "collapse", "btn", "img", "notif_img", "sendstate"))' in toggle, (
        "`_toggle_collapse_tk` 收起时没有用 clear 一次收掉那几样")

    bar = method_body("_draw_history_bar")
    assert 'self._hits.put("history"' in bar and 'self._hits.put("jump"' in bar, (
        "`_draw_history_bar` 里底栏两个命中区没走 put")

    panel = method_body("_panel_state")
    assert "self._hits.export(" in panel, "`_panel_state` 没走 export"
    assert '"panel_expand"' in panel and '"panel_close"' in panel, (
        "垫板那侧认的两个 kind 名变了（collapsed_panel._hit 会失配）")

    print("all passed")


if __name__ == "__main__":
    main()
