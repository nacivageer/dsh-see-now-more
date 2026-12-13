# -*- coding: utf-8 -*-
"""check-title-hits.py — 标题栏三块命中区必须都走 HitMap。

2026-12-14 把 `_title_tri_rect` / `_title_close_rect` / `_bind_btn_rect` 三个散落属性
收进 `HitMap`：画的时候 `put`、判的时候 `hit`、垫板进程要的 `hits` 列表走 `export`。

为什么值得钉住：分层表里那两个最大的绘制方法（`_paint_bubbles` / `_settings_paint`）
都是「画的同时顺手写命中区」。不先把命中区从绘制里剥出来，换视觉模板就等于改交互——
而这类回归不会在截图里露头，只会表现为「按钮偶尔点不中」。

这个脚本不建 Tk、不碰鼠标、不读写 `~/.dsh`，验三件事：

  1. `HitMap` 的 put / get / hit / export 语义（含 None 与缺失 kind）；
  2. 源码守卫：三个旧属性名不许再出现（否则等于又抄回一份散装矩形）；
  3. 源码守卫：`_draw_header` 写完三块、`_press` 判到四回（setbtn 两回：一次「算不算点在外面」、
     一次开关卡片）、`_panel_state` 用 `export` 且外部 kind 名没变。

跑法：python scripts/check-title-hits.py   （打印 all passed，exit 0）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples" / "floating-chat"))

from window import HitMap  # noqa: E402

SRC = (ROOT / "examples" / "floating-chat" / "window.py").read_text(encoding="utf-8")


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

    # 2. 旧属性一律不许回来
    for old in ("_title_tri_rect", "_title_close_rect", "_bind_btn_rect"):
        assert old not in SRC, "旧属性还在：%s" % old

    # 3. 写入 / 判定 / 导出各就各位
    header = method_body("_draw_header")
    assert header.count("self._hits.put(") == 4, (
        "`_draw_header` 里 put 应有 4 处（tri / close / setbtn 成功 / setbtn 异常），实得 %d"
        % header.count("self._hits.put("))
    for kind in ("title_tri", "title_close", "setbtn"):
        assert 'self._hits.put("%s"' % kind in header, "`_draw_header` 少了 put(%s)" % kind
    assert 'self._hits.put("setbtn", None)' in header, "`_draw_header` 异常分支没清 setbtn"

    press = method_body("_press")
    assert press.count("self._hits.hit(") == 4, (
        "`_press` 里 hit 应有 4 处（setbtn 守卫 / close / tri / setbtn 开关），实得 %d"
        % press.count("self._hits.hit("))
    for kind in ("title_close", "title_tri", "setbtn"):
        assert 'self._hits.hit("%s"' % kind in press, "`_press` 少了 hit(%s)" % kind

    panel = method_body("_panel_state")
    assert "self._hits.export(" in panel, "`_panel_state` 没走 export"
    assert '"panel_expand"' in panel and '"panel_close"' in panel, (
        "垫板那侧认的两个 kind 名变了（collapsed_panel._hit 会失配）")

    print("all passed")


if __name__ == "__main__":
    main()
