# -*- coding: utf-8 -*-
"""check-input-focus.py — 悬浮窗的两个输入框 / 翻色回归（2026-12-07）。

两件用户实报：

1. **拖动窗不该把输入框撑开**。`_entry` 绑了 `<FocusIn>` -> 展开；而窗被激活时 Tk 会
   把焦点还给窗口里上一次的控件，于是拖一下标题栏，隐藏 Entry 就收到 FocusIn、输入框
   自己长高一截。修法是把「鼠标点进来的」和「系统还回来的」分开：`_input_active`
   只由 `_focus_input` / `_insert_draft` 置位，没有标记的 FocusIn 立刻交回 root。
2. **拖两次之后灰字变白**。`TextLayer.adapt()` 在 plain 模式下没有透明背景要适配，
   却仍会把所有非固定色刷成 `COLOR_LIGHT`；而 plain 面板只在几何变化时生成，
   翻色滞回要两帧才生效 —— 拖两次窗正好凑够两帧。修法是 plain 模式不走翻色。

做法：**不建真窗口**（root / entry 全是假对象），直接调真实方法；再加两条源码守卫钉住
接线（拖动前必须先 `_blur_input`；`text.adapt` 只许从 `_adapt_text` 一个入口进）。

跑法：python scripts/check-input-focus.py   （exit 0 = 全过）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'examples' / 'floating-chat'))

from window import LiveGlass  # noqa: E402

FAILED = []


def astr(s):
    """输出一律 ASCII：本机 stdout 是 cp936，中文过管道再按 UTF-8 解就是乱码。"""
    return str(s).encode('ascii', 'backslashreplace').decode('ascii')


def check(name, fn):
    try:
        fn()
    except AssertionError as exc:
        FAILED.append((name, str(exc)))
        print('FAIL %s: %s' % (astr(name), astr(exc)))
    except Exception as exc:  # noqa: BLE001
        FAILED.append((name, repr(exc)))
        print('ERROR %s: %s' % (astr(name), astr(repr(exc))))
    else:
        print('ok   %s' % astr(name))


class FakeRoot:
    def __init__(self, focus=None):
        self.focus = focus
        self.focus_set_calls = 0
        self.idle = []

    def focus_get(self):
        return self.focus

    def focus_set(self):
        self.focus_set_calls += 1
        self.focus = None

    def after_idle(self, fn):
        self.idle.append(fn)


class FakeText:
    def __init__(self):
        self.calls = []

    def adapt(self, frame):
        self.calls.append(frame)


def make_win(active=False, focus=None, extra=0):
    w = object.__new__(LiveGlass)
    w.root = FakeRoot(focus=focus)
    w._entry = object() if focus is None else focus
    w._input_active = active
    w._input_extra = extra
    w._plain = True
    w.text = FakeText()
    w._aux_at = 0.0
    w.events = []
    w._set_input_expanded = lambda on: w.events.append(('expand', on))
    w._draw_input_border = lambda: w.events.append(('border',))
    w._render_input = lambda: w.events.append(('render',))
    w._adapt_bar = lambda frame: w.events.append(('bar', frame))
    return w


def test_focus_in_without_click_does_not_expand():
    w = make_win(active=False, focus=Nop())
    entry = Nop()
    w._entry = entry
    w.root.focus = entry
    LiveGlass._on_input_focus(w, True)
    assert ('expand', True) not in w.events, '没有点输入框的 FocusIn 也展开了'
    assert w.root.idle, '没有把焦点交回 root（after_idle 没排）'
    w.root.idle.pop()()
    assert w.root.focus_set_calls == 1, '交点回 root 的调用次数不对'
    assert w._input_active is False, '被系统还回来的焦点把标记置成 True 了'
    assert ('border',) not in w.events, '没点输入框也刷了白框线'


def test_click_before_idle_wins_over_rejected_focus():
    """窗不活跃时点输入框：FocusIn 先到并排了 idle，ButtonPress 随后把标记置 True。

    这时 idle 里的收尾不能再把焦点抢回 root —— 否则第一次点击进不去，得点第二次。
    """
    entry = Nop()
    w = make_win(active=False, focus=entry)
    w._entry = entry
    w.root.focus = entry
    LiveGlass._on_input_focus(w, True)
    assert w.root.idle, 'rejected FocusIn 没有排 idle'
    # 模拟 ButtonPress 在 idle 之前跑完：`_focus_input` 会把标记置 True
    w._input_active = True
    w.root.idle.pop()()
    assert w.root.focus_set_calls == 0, 'idle 把刚点进来的焦点又抢走了'
    assert w._input_active is True, 'idle 把「点进来的」标记清掉了'


def test_focus_in_after_click_expands():
    w = make_win(active=True, focus=Nop())
    entry = Nop()
    w._entry = entry
    w.root.focus = entry
    LiveGlass._on_input_focus(w, True)
    assert ('expand', True) in w.events, '点进来的 FocusIn 没有展开'
    assert ('border',) in w.events and ('render',) in w.events, '点进来后没有刷新框线 / 文字'


def test_blur_clears_flag_and_focus():
    entry = Nop()
    w = make_win(active=True, focus=entry)
    w._entry = entry
    w.root.focus = entry
    LiveGlass._blur_input(w)
    assert w._input_active is False, '_blur_input 没清 _input_active'
    assert w.root.focus_set_calls == 1, '_blur_input 没把焦点交回 root'
    assert ('expand', False) not in w.events, '焦点在 Entry 上时不该再直接收一次'


def test_blur_collapses_when_flag_was_stale():
    w = make_win(active=True, focus=None, extra=72)
    LiveGlass._blur_input(w)
    assert ('expand', False) in w.events, '焦点不在 Entry、却还留着展开高度时没有收掉'
    assert w._input_active is False, '_blur_input 没清 _input_active'


def test_input_focused_requires_click_flag():
    entry = Nop()
    w = make_win(active=False, focus=entry)
    w._entry = entry
    assert LiveGlass._input_focused(w) is False, '没有点进来的标记，却判成聚焦'
    w._input_active = True
    assert LiveGlass._input_focused(w) is True, '点进来且焦点在 Entry 上，却判成没聚焦'


def test_plain_mode_skips_text_adapt():
    w = make_win()
    w._plain = True
    LiveGlass._adapt_text(w, 'frame')
    assert w.text.calls == [], 'plain 模式还在给文字翻色'
    LiveGlass._adapt_now(w, 'frame2')
    assert w.text.calls == [], 'plain 模式的 _adapt_now 还在给文字翻色'
    assert ('bar', 'frame2') in w.events, '_adapt_now 没走底栏那条（应该保留）'


def test_glass_mode_still_adapts():
    w = make_win()
    w._plain = False
    LiveGlass._adapt_text(w, 'frame')
    assert w.text.calls == ['frame'], '非 plain 模式把翻色也关了'
    LiveGlass._adapt_now(w, 'frame2')
    assert w.text.calls == ['frame', 'frame2'], '_adapt_now 没有转给 text.adapt'


class Nop:
    """只用来当 Entry / 焦点对象：不调用任何方法。"""


class FakeEntry:
    """只实现 `_focus_input` 会用到的两个方法。"""

    def __init__(self):
        self.forced = 0
        self.cursor = []

    def focus_force(self):
        self.forced += 1

    def icursor(self, idx):
        self.cursor.append(idx)


def src_between(src, start_marker, end_marker):
    start = src.index(start_marker)
    end = src.index(end_marker, start)
    return src[start:end]


def test_press_blurs_before_drag():
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    press = src_between(src, '    def _press(self, e):', '    def _motion(self, e):')
    blur = press.index('self._blur_input()')
    assert blur < press.index('self._drag = ('), '拖动赋值之前没有 _blur_input'
    # 拖边缩放要按当前高度算起点：这一支里不能半路收输入框（否则高度先塌 46px）
    assert blur > press.index('self._resize = ('), '缩放分支不该调用 _blur_input'


def test_focus_input_expands_even_without_focusin():
    """Tk 已认为焦点就在 Entry 上时不会再有 FocusIn —— 展开必须由 `_focus_input` 自己补。

    2026-12-13 实报：第一次点能展开，取消聚焦再点就不展开。日志实证的顺序是
    系统先把焦点还给 Entry（那次 FocusIn 没有 `_input_active`，被拒），ButtonPress
    随后才置标记 —— 这一次点击永远等不到 FocusIn。
    """
    entry = FakeEntry()
    w = make_win(active=False, focus=entry)
    w._entry = entry
    LiveGlass._focus_input(w)
    assert entry.forced == 1, '没有 focus_force'
    assert ('expand', True) in w.events, '焦点已在 Entry 上时点击没有展开（等不到 FocusIn）'
    assert ('border',) in w.events, '补展开之后没有刷白框线'
    assert w._input_active is True, '_focus_input 没置标记'


def test_focus_entry_points_call_ensure_open():
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    focus = src_between(src, '    def _focus_input(self, _e=None):', '    # ---- 改名 ----')
    assert '_ensure_input_open()' in focus, '_focus_input 里没有补展开'
    draft = src_between(src, '    def _insert_draft(self, text: str) -> None:',
                        '    def _layout(self, seed: bool = False) -> None:')
    assert '_ensure_input_open()' in draft, '_insert_draft 里没有补展开'


def test_focus_input_sets_flag_before_focus_force():
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    blk = src_between(src, '    def _focus_input(self, _e=None):', '    # ---- 改名 ----')
    flag = blk.index('self._input_active = True')
    force = blk.index('self._entry.focus_force()')
    assert flag < force, '_input_active 必须在 focus_force 之前置位'


def test_text_adapt_has_one_entry():
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    lines = [ln for ln in src.splitlines()
             if 'self.text.adapt(' in ln and not ln.lstrip().startswith('#')]
    assert len(lines) == 1, 'text.adapt 只许从 _adapt_text 进，实际 %d 处' % len(lines)


def main():
    check('FocusIn without click does not expand', test_focus_in_without_click_does_not_expand)
    check('click before idle wins', test_click_before_idle_wins_over_rejected_focus)
    check('FocusIn after click expands', test_focus_in_after_click_expands)
    check('blur clears flag and focus', test_blur_clears_flag_and_focus)
    check('blur collapses stale expansion', test_blur_collapses_when_flag_was_stale)
    check('_input_focused requires click flag', test_input_focused_requires_click_flag)
    check('plain mode skips text adapt', test_plain_mode_skips_text_adapt)
    check('glass mode still adapts', test_glass_mode_still_adapts)
    check('_press blurs before drag', test_press_blurs_before_drag)
    check('focus_input expands without FocusIn', test_focus_input_expands_even_without_focusin)
    check('focus entry points call _ensure_input_open', test_focus_entry_points_call_ensure_open)
    check('_focus_input sets flag first', test_focus_input_sets_flag_before_focus_force)
    check('text.adapt has one entry', test_text_adapt_has_one_entry)
    if FAILED:
        print('%d failed' % len(FAILED))
        return 1
    print('all passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
