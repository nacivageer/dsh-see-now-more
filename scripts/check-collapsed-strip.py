# -*- coding: utf-8 -*-
"""check-collapsed-strip.py — 折叠条 / 两窗垫板的位图 alpha / 尺寸 / 截断（2026-12-07）。

不建窗口：`CollapsedStrip._panel()` 与 `collapsed_panel.panel_image()` 都是纯 PIL，
可直接验。重点：
- 独立条窗：垫板 alpha=225、圆角外 alpha=0、文字 alpha=255（文字不能被一起淡）；
- 两窗垫板：标题条 alpha=210、形状外 0、气泡底板 200、**不能有 255 的字**（字归 Tk）；
- 宽度变化后尺寸跟着走；`_fit` 截断不会把字画出右边界；
- window.py 的接线（回退开关 / 两窗开关 / 面板 show）。
"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'examples' / 'floating-chat'))

from collapsed_strip import CollapsedStrip, _fit  # noqa: E402
from collapsed_panel import panel_image  # noqa: E402
from PIL import ImageFont  # noqa: E402

FAILED = []


def check(name, fn):
    try:
        fn()
    except AssertionError as exc:
        FAILED.append((name, str(exc)))
        print('FAIL %s: %s' % (name.encode('ascii', 'backslashreplace').decode(),
                               str(exc).encode('ascii', 'backslashreplace').decode()))
    except Exception as exc:  # noqa: BLE001
        FAILED.append((name, repr(exc)))
        print('ERROR %s: %r' % (name, exc))
    else:
        print('ok   %s' % name)


def make(width=590, height=78, **state):
    w = object.__new__(CollapsedStrip)
    w._size = (width, height)
    w.alpha = 225
    w._material_cache = {}
    st = {"name": "梁月", "sid": "session-0493a6f0", "status": "",
          "unread": False, "focus": "#8e9db2", "width": width, "height": height}
    st.update(state)
    w._state = st
    return w


def test_alpha_layers():
    w = make()
    p = w._panel()
    a = np.asarray(p)[:, :, 3]
    assert p.size == (590, 78), 'panel size %r' % (p.size,)
    assert int(a[2, 2]) == 0, '圆角外不是全透明'
    assert int(a[39, 295]) == 225, '中心垫板 alpha=%d，不是 225' % int(a[39, 295])
    assert int(a.max()) == 255, '文字/边框没有 alpha=255 的像素'
    # 白色文字芯：alpha=255 且 RGB 都 > 235
    rgb = np.asarray(p)[:, :, :3]
    white = (a == 255) & (rgb[:, :, 0] > 235) & (rgb[:, :, 1] > 235) & (rgb[:, :, 2] > 235)
    assert int(white.sum()) > 100, '没找到白色文字像素（文字可能被垫板 alpha 污染）'


def test_width_follows_state():
    w = make(width=760)
    p = w._panel()
    assert p.size == (760, 78), '宽度变化后 panel 仍是 %r' % (p.size,)


def test_fit_truncates():
    f = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 12)
    s = _fit(f, '这是一个很长很长的会话标题', 60)
    assert s.endswith('…'), '截断没有省略号: %r' % s
    assert f.getlength(s) <= 61, '截断后仍超宽: %.1f' % f.getlength(s)


def test_panel_alpha():
    p = panel_image(590, 78, (12, 12, 578, 66))
    a = np.asarray(p)[:, :, 3]
    assert p.size == (590, 78), 'panel size %r' % (p.size,)
    assert int(a[2, 2]) == 0, '标题条圆角外不是全透明'
    assert int(a[39, 295]) == 210, '标题条 alpha=%d，不是 210' % int(a[39, 295])
    assert int(a.max()) == 210, '垫板里出现 alpha=%d 的像素（不该有字/不透明块）' % int(a.max())


def test_panel_bubble_and_height():
    p = panel_image(590, 188, (12, 12, 578, 66), (20, 122, 570, 176))
    a = np.asarray(p)[:, :, 3]
    assert p.size == (590, 188), '气泡高度没跟上: %r' % (p.size,)
    assert int(a[150, 295]) == 200, '气泡底板 alpha=%d，不是 200' % int(a[150, 295])
    assert int(a[39, 295]) == 210, '气泡出现后标题条 alpha 变了'
    assert int(a[100, 295]) == 0, '标题条与气泡之间不是透明（会挡住桌面）'


def test_unread_changes_text_but_not_alpha():
    w = make(unread=True, status='新消息')
    p = w._panel()
    a = np.asarray(p)[:, :, 3]
    assert int(a[39, 295]) == 225, '未读状态把垫板 alpha 改了'
    assert int(a.max()) == 255, '未读状态没有不透明文字'


def test_source_wiring():
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    assert 'DSH_SEE_LAYERED_STRIP' in src, '没有回退开关'
    assert 'def _collapse_to_strip' in src and 'def _expand_from_strip' in src
    assert 'self._strip.show(' in src, '折叠条没有 show 接线'
    # 两窗方案（2026-12-07）：原 Tk 条 + 背后无文字垫板，默认关
    assert 'DSH_SEE_TWO_WINDOW' in src, '没有两窗开关'
    assert 'CollapsedPanel' in src and 'def _panel_show' in src, '两窗垫板没有接线'
    assert 'self._panel.show(' in src, '两窗垫板没有 show 接线'
    assert 'def _setup_collapsed_plain' in src, '两窗折叠态没有 KEY 背景分支'
    # 关窗时要先记条窗位置，再记 Tk 根窗（否则拖过条后关窗会写回旧位置）
    close = src[src.index('    def _close(self, _e=None):'):]
    close = close[:close.index('    # ---- 边缘缩放')]
    assert 'was_strip' in close and '_save_geometry_strip' in close
    assert '_panel_shutdown' in close, '关窗没把垫板一起收掉'


def main():
    check('alpha layers', test_alpha_layers)
    check('width follows state', test_width_follows_state)
    check('fit truncates', test_fit_truncates)
    check('unread keeps alpha', test_unread_changes_text_but_not_alpha)
    check('panel alpha', test_panel_alpha)
    check('panel bubble', test_panel_bubble_and_height)
    check('window.py wiring', test_source_wiring)
    if FAILED:
        print('%d failed' % len(FAILED))
        return 1
    print('all passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
