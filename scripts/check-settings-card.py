# -*- coding: utf-8 -*-
"""check-settings-card.py — 离屏画设置卡：拦「文字挤出列」和「拖走了又弹回原位」。

为什么要有它：设置卡是自绘 Canvas，**文字没有折行、没有省略号**，越过右边界就直接被截断。
2026-11-26 格在实机上看到过一次，2026-11-27 加「折叠气泡」时又差点重犯（拼回一行会超宽）；
同一天加「保持置顶」时顺手量出另外两行本来就
已经超了（卡片最窄 456px 时 `模型能看屏幕（watch / peek / region 都可用）`
右缘 467、重启提示右缘 517）。

2026-11-30 起卡片是**两栏**（各 456px、间距 16，共 928 宽）：横向分组是为了压高度 ——
单列 1442px 在 1080p 上会把底部按钮顶出屏幕。所以这里除了量每列右边界，还量卡片高度
（≤1040），并检查命中区带 x（两栏 y 重叠，只按 y 判会串栏）。

另一条同一天用户报的：卡片能拖，但**每改一个选项就跳回默认位置** —— `_settings_paint`
原来每次都按主窗位置重算 x/y。现在位置记在 `st["pos"]`，重画 / 展开菜单都按它放；
这条也在这里验（拖动 → 重画 → 位置不动 → 拖出屏幕松手被夹回来）。

做法：**不显示窗口** —— 建一个 withdrawn 的 Tk 根 + withdrawn 的 Toplevel 画布，
直接调真实的 `LiveGlass._settings_paint`，再量每个 text item 的 bbox（标题栏跨整张卡，
按卡宽量；两栏的行按各自列的右边界量）。

2026-11-30 加「指针」行时补了一条：`SETTINGS_ROWS` 第一次出现带点键
（`pointer.enabled`），而 `_settings_value` 原来只做平铺 `data.get(key)` —— 不补点路径的话，
行会永远显示默认值、点开后在内存里翻面、重开卡片又变回去。这里同时守读和写。

不读写 `~/.dsh`（DSH_VIDEO_CACHE_DIR 指到临时目录）；不碰鼠标、不弹窗。

跑法：python scripts/check-settings-card.py   （exit 0 = 全过；2 = 没有 Tk）
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
MIN_WIN_W = 480          # glass_geometry.MIN_W
CARD_PAD = 14            # 文字右缘至少留这么多空

try:
    import tkinter as tk
except Exception:        # noqa: BLE001 —— 没 Tk 就 SKIP，别把无桌面环境判红
    tk = None


def astr(s):
    """输出一律 ASCII：本机 stdout 是 cp936，中文过管道再按 UTF-8 解就是乱码。"""
    return str(s).encode('ascii', 'backslashreplace').decode('ascii')


class FakeMainCanvas:
    def itemconfigure(self, *_a, **_k):
        pass


class FakeSettingsWin:
    def __init__(self):
        self.calls = []

    def geometry(self, s):
        self.calls.append(s)

    def lift(self):
        pass

    def update_idletasks(self):
        pass


def paint(tmp, cfg_value, extra=None, main_xy=(300, 200)):
    """按给定 keepOnTop 值画一遍卡，返回 (root, canvas, settings, 卡片几何)。

    `main_xy` 是假主窗左上角：验「跨打开记的是**相对**位置」时把它挪开再看卡落在哪。
    """
    (tmp / 'see-now').mkdir(parents=True, exist_ok=True)
    cfg = {} if cfg_value is None else {'keepOnTop': cfg_value}
    cfg.update(extra or {})
    (tmp / 'see-now.json').write_text(json.dumps(cfg), encoding='utf-8')
    os.environ['DSH_VIDEO_CACHE_DIR'] = str(tmp / 'see-now')

    sys.path.insert(0, str(ROOT / 'examples' / 'floating-chat'))
    from window import Fonts, LiveGlass

    root = tk.Tk()
    root.withdraw()
    win = tk.Toplevel(root)
    win.withdraw()
    c = tk.Canvas(win, bg='#000000', highlightthickness=0, bd=0, width=10, height=10)
    c.pack()
    fake_win = FakeSettingsWin()

    w = object.__new__(LiveGlass)
    w._settings_path = lambda: tmp / 'see-now.json'
    w._vx, w._vy, w._vw, w._vh = 0, 0, 3840, 2160
    w._x, w._y = main_xy
    w._geo = SimpleNamespace(width=MIN_WIN_W, height=935)
    w.fonts = Fonts(root)
    w.canvas = FakeMainCanvas()
    w._voice_menu = False
    w._scope_menu = False
    # `off` 和 `_open_settings` 一样先读存下来的偏移（这里不建真弹窗，就照它的写法摆）
    w._settings = {'win': fake_win, 'canvas': c, 'cw': 0, 'ch': 0, 'head': 68,
                   'pos': None, 'off': LiveGlass._settings_offset_saved(w),
                   'rows': [], 'hits': [], 'mode': None, 'drag': None}

    LiveGlass._settings_paint(w)
    return root, c, w, w._settings, fake_win.calls


def assert_no_overflow(c, st, colw, gap, cw, label):
    """卡片上**每一条**文字都不能越过所在列的右边界（标题栏按整张卡量）。

    判列的规则：`bb[0]` 落在右栏左边界右边的算右栏 —— 两栏的 y 是重叠的，只按 y 判会串栏。
    """
    bad = []
    for item in c.find_all():
        if c.type(item) != 'text':
            continue
        bb = c.bbox(item)
        if not bb:
            continue
        if bb[1] < st['head']:
            limit = cw - CARD_PAD          # 标题栏（标题 / ✕）跨整张卡
        else:
            ci = 1 if bb[0] >= colw + gap // 2 else 0
            limit = (colw if ci == 0 else 2 * colw + gap) - CARD_PAD
        if bb[2] > limit:
            bad.append((c.itemcget(item, 'text'), bb[2], limit))
    assert not bad, '%s: %d 处文字越过列右边界: %s' % (label, len(bad), bad)


def test_close_mode_rows(tmp):
    """`onWindowClose` 四档**每一档都画一遍**：默认那一档不一定是最长的那一档（2026-12-04）。

    这一条是从一个真漏掉的地方补回来的：`check_state` 只按默认值 `stop` 画，于是
    `ears` / `rise` 两行的说明文字从来没被量过 —— 「留耳」那句在 456 宽的栏里
    右缘到 947（列边界 914），实机上被截在「不开窗」中间，而守卫一直报 all passed。
    """
    for value in ('stop', 'ears', 'rise', 'ghost'):
        root, c, w, st, _calls = paint(tmp, None, extra={'onWindowClose': value})
        try:
            assert_no_overflow(c, st, w.SETTINGS_COLW, w.SETTINGS_GAP, st['cw'],
                               'onWindowClose=%s' % value)
        finally:
            root.destroy()


def check_state(tmp, label, value):
    root, c, w, st, geo = paint(tmp, value)
    try:
        cw = st['cw']
        colw, gap = w.SETTINGS_COLW, w.SETTINGS_GAP
        want_cw = 2 * colw + gap
        assert cw == want_cw, 'card width %r (want %r)' % (cw, want_cw)
        # 横向分组的目的就是高度：单列 1442px 在 1080p 上放不下
        assert st['ch'] <= 1040, '卡片高 %r 超过 1080p 可用高度（横向分组没生效？）' % (st['ch'],)
        assert geo, 'paint 没有设置卡片几何'
        keep = [r for r in st['rows']
                if r.get('kind') == 'setting' and r['row'][0] == 'keepOnTop']
        assert len(keep) == 1, '%s: 设置卡里没有 keepOnTop 行' % label
        want = True if value is None else value
        assert keep[0]['value'] == want, '%s: keepOnTop 行显示 %r' % (label, keep[0]['value'])
        hit = [h for h in st['hits'] if h[4] is keep[0]]
        assert hit, '%s: keepOnTop 行点不到' % label
        # 命中区要带 x：右栏的行不能从左栏的坐标点中（两栏 y 是重叠的）
        assert hit[0][0] >= colw + gap - 1, (
            '%s: keepOnTop 命中区落在左栏（x0=%r）' % (label, hit[0][0]))
        assert_no_overflow(c, st, colw, gap, cw, label)
    finally:
        root.destroy()


def parse_xy(geo):
    """从 Tk 的 `456x1374+312+280` / `+900+400` 里取 (x, y)。"""
    import re
    m = re.search(r'\+(-?\d+)\+(-?\d+)$', str(geo))
    assert m, 'bad geometry: %r' % (geo,)
    return int(m.group(1)), int(m.group(2))


def test_drag_and_repaint(tmp):
    """拖走卡片之后改选项（= 重画）**不许弹回默认位置** —— 2026-11-27 用户报的。

    以前 `_settings_paint` 每次都按主窗位置重算 x/y，所以拖动只在下一次点击之前有效。
    现在位置记在 `st["pos"]`，重画 / 展开菜单都按它放；拖出屏幕时松手夹回桌面。
    """
    root, _c, w, st, calls = paint(tmp, None)
    try:
        before = parse_xy(calls[-1])
        assert st['pos'] == before, (st['pos'], before)
        assert st['ch'] > 0, st['ch']

        # 拖到 (900, 400)：几何只带位置，pos 跟着记
        st['drag'] = (0, 0)
        w.__class__._settings_drag(w, SimpleNamespace(x_root=900, y_root=400))
        assert parse_xy(calls[-1]) == (900, 400), calls[-1]
        assert st['pos'] == (900, 400), st['pos']

        # 改一个选项 = 重画：位置不变
        w.__class__._settings_paint(w)
        assert parse_xy(calls[-1]) == (900, 400), calls[-1]

        # 展开「声音」（多几行、卡片变高）：左上角仍然不动
        h0 = st['ch']
        w._voice_menu = True
        w.__class__._settings_paint(w)
        assert st['ch'] > h0, (h0, st['ch'])
        assert parse_xy(calls[-1]) == (900, 400), calls[-1]

        # 拖出屏幕：松手夹回虚拟桌面（3840x2160，卡 456 宽）
        st['drag'] = (0, 0)
        w.__class__._settings_drag(w, SimpleNamespace(x_root=5000, y_root=5000))
        w.__class__._settings_drag_end(w)
        x, y = parse_xy(calls[-1])
        assert (x, y) == st['pos'], (x, y, st['pos'])
        assert x >= 4 and y >= 4, (x, y)
        assert x + st['cw'] <= 3840 - 4, (x, st['cw'])
        assert y + st['ch'] <= 2160 - 4, (y, st['ch'])

        # 再画一遍：停在夹好的位置，不会又飘走
        w.__class__._settings_paint(w)
        assert parse_xy(calls[-1]) == (x, y), calls[-1]
    finally:
        root.destroy()


def test_saved_offset(tmp):
    """拖过的位置要**跨打开**记着，且记的是**相对悬浮窗**的偏移（2026-11-27 定的口径）。

    上半截修的是「改选项弹回默认」，下半截是「关掉再开又回默认」：偏移写在
    `see-now.json` 的 `settingsCardOffset`，松手时落盘、打开时按主窗当前位置还原。
    要坏得出来的四种：
    - 只写不读：打开还是默认位置（B 组反着验：读回坏值要回默认）；
    - 读回用的是**屏幕绝对坐标**：主窗一挪，卡就留在原地（C 组把主窗挪开再看）；
    - 读回不夹：上次在 4K 上拖到右边，换到 1080p 就整张卡在屏幕外，点不到（D 组）；
    - 写盘丢：`os.replace` 撞锁时静默失败（另见 `test_write_retry`）。
    """
    # A. 记过偏移：打开就摆在「主窗 + 偏移」那儿
    root, _c, _w, st, calls = paint(tmp, None, extra={'settingsCardOffset': [600, 200]})
    try:
        assert st['off'] == (600, 200), st['off']
        assert parse_xy(calls[-1]) == (900, 400), (calls[-1], 'main=(300,200)+off')
    finally:
        root.destroy()

    # B. 坏值当没记过：回到默认位置（跟着主窗）
    root, _c, _w, st, calls = paint(tmp, None, extra={'settingsCardOffset': 'oops'})
    try:
        assert st['off'] is None, st['off']
        assert parse_xy(calls[-1]) == st['pos'], (calls[-1], st['pos'])
    finally:
        root.destroy()

    # C. 主窗挪到 (1000, 300)：同一个偏移 → 卡跟着走，**不是**留在 (900, 400)
    root, _c, _w, st, calls = paint(tmp, None, extra={'settingsCardOffset': [600, 200]},
                                    main_xy=(1000, 300))
    try:
        assert parse_xy(calls[-1]) == (1600, 500), (
            '存的是相对偏移，主窗挪了卡要跟着走（现在落在 %r）' % (parse_xy(calls[-1]),))
    finally:
        root.destroy()

    # D. 松手写盘：写的是相对偏移（夹过的），不是屏幕坐标
    root, _c, w, st, _calls = paint(tmp, None)
    try:
        st['drag'] = (0, 0)
        w.__class__._settings_drag(w, SimpleNamespace(x_root=700, y_root=500))
        w.__class__._settings_drag_end(w)
        data = json.loads((tmp / 'see-now.json').read_text(encoding='utf-8'))
        assert data.get('settingsCardOffset') == [400, 300], (
            'want [700-300, 500-200]; got %r' % (data.get('settingsCardOffset'),))
        assert 'settingsCardPos' not in data, '旧键名还在写（绝对坐标口径）: %r' % (data,)
    finally:
        root.destroy()

    # E. 拖出屏幕松手：写进去的是**夹过**的偏移
    root, _c, w, st, _calls = paint(tmp, None)
    try:
        st['drag'] = (0, 0)
        w.__class__._settings_drag(w, SimpleNamespace(x_root=5000, y_root=5000))
        w.__class__._settings_drag_end(w)
        dx, dy = json.loads((tmp / 'see-now.json').read_text(encoding='utf-8'))['settingsCardOffset']
        x, y = 300 + dx, 200 + dy
        assert x + st['cw'] <= 3840 - 4, (x, st['cw'])
        assert y + st['ch'] <= 2160 - 4, (y, st['ch'])
    finally:
        root.destroy()

    # F. 源码守卫：`_open_settings` 真要把它交给卡片，只写不读等于白记
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    assert '_settings_offset_saved()' in src, (
        '_open_settings 没读回 settingsCardOffset（只写不读 = 打开还是默认位置）')


def test_write_retry(tmp):
    """写盘撞上「文件正被读」要重试，别把设置悄悄丢掉 —— 2026-11-27 日志里漏过一次。

    `os.replace` 在 Windows 上遇到目标被占用会抛 PermissionError（宿主 1.5 秒轮询、
    杀毒扫描、重启时两个窗进程）。设置页每一项都走同一条写路径，丢一次就是「点了没记住」。
    """
    import window as winmod

    root, _c, w, _st, _calls = paint(tmp, None)
    # paint 会把配置重写成空对象：要合并的旧键得在它之后写
    (tmp / 'see-now.json').write_text('{"a": 1}', encoding='utf-8')
    state = {'n': 0}
    real = winmod.os.replace

    def flaky(src, dst):
        state['n'] += 1
        if state['n'] < 3:
            raise PermissionError(13, 'access denied')
        return real(src, dst)

    winmod.os.replace = flaky
    try:
        w.__class__._settings_write(w, 'x', 1)
        data = json.loads((tmp / 'see-now.json').read_text(encoding='utf-8'))
        assert data.get('x') == 1, data
        assert data.get('a') == 1, '读改写把别的键抹掉了: %r' % (data,)
        assert state['n'] == 3, '没有重试（os.replace 只试了 %d 次）' % state['n']
    finally:
        winmod.os.replace = real
        root.destroy()


def test_pointer_row(tmp):
    """「指针」行要读到 `pointer.enabled` 的真值，点一下要写回（2026-11-30）。

    这行第一次把带点键放进 `SETTINGS_ROWS`。要坏得出来的两种：
    - 读只认平铺键：配置里开着也显示「关/默认」，点完重画又弹回默认（B/C 反着验）；
    - 写没写进嵌套：点了「开」只改内存，`pointerEnabled()` 那边永远读不到（C 看落盘）。
    """
    def _row(rows):
        hit = [r for r in rows
               if r.get('kind') == 'setting' and r['row'][0] == 'pointer.enabled']
        assert len(hit) == 1, '设置卡里没有 pointer.enabled 行'
        return hit[0]

    # A. 配置里开着：显示「开」，且点得到
    root, _c, _w, st, _calls = paint(tmp, None, extra={'pointer': {'enabled': True}})
    try:
        row = _row(st['rows'])
        assert row['value'] is True, 'pointer.enabled=true 显示成了 %r' % (row['value'],)
        assert any(h[4] is row for h in st['hits']), '指针行点不到'
    finally:
        root.destroy()

    # B. 没配：显示默认「关」
    root, _c, _w, st, _calls = paint(tmp, None)
    try:
        assert _row(st['rows'])['value'] is False, '没配时没显示默认「关」'
    finally:
        root.destroy()

    # C. 点一下：写进 JSON 的 pointer.enabled，重画后仍是「开」
    root, _c, w, st, _calls = paint(tmp, None)
    try:
        w.__class__._settings_cycle(w, _row(st['rows']))
        data = json.loads((tmp / 'see-now.json').read_text(encoding='utf-8'))
        assert data.get('pointer', {}).get('enabled') is True, (
            '点「开」没写进 pointer.enabled: %r' % (data,))
        assert _row(st['rows'])['value'] is True, '点完重画又显示成「关」'
    finally:
        root.destroy()


def test_speak_scope_row(tmp):
    """收起那一行只显示短名「精炼」，括号说明只在展开列表里出现（2026-12-04）。

    要坏得出来的两种：
    - 收起行照抄展开列表的显示名：右对齐的单行字一路顶到左边的「朗读范围」，两个字贴在一起；
    - 为了收起行短，把 `SPEAK_OPTIONS` 也一起改短：展开列表里就再也看不到「可指定朗读某轮发言全文」。
    """
    root, c, w, st, _calls = paint(tmp, None, extra={'speakScope': 'full'})
    try:
        def texts(tag):
            return [c.itemcget(i, 'text') for i in c.find_all()
                    if c.type(i) == 'text' and tag in c.gettags(i)]

        row = texts('scoperow')
        assert '长文精炼' in row, '收起行没显示「长文精炼」：%r' % (row,)
        assert not [t for t in row if '（' in t], '收起行还带着括号说明：%r' % (row,)

        # 展开：实例里那一档仍然带说明（短名只属于收起行）
        w._scope_menu = True
        w.__class__._settings_paint(w)
        opt = texts('scopelabel_full')
        assert opt == ['长文精炼'], (
            '展开列表里的 full 档改短了：%r' % (opt,))
    finally:
        root.destroy()


def test_speak_scope_paid_voice(tmp):
    """付费音色（DeepSeek）下「精炼」不再置灰（2026-12-04）。

    以前 full = 念全文，DeepSeek 按字符计费，所以这一档带 disabled + 右端「需免费声音」；
    现在 full = 精炼（挑着念），放开。要坏得出来的两种：又把 disabled 加回来；或行还画着
    那句提示（提示和长档名会挤在一起）。
    """
    (tmp / 'voice.json').write_text(
        json.dumps({'adapter': str(ROOT / 'examples' / 'voice-deepseek-tts.mjs')}),
        encoding='utf-8')
    root, c, w, st, _calls = paint(tmp, None)
    try:
        w._scope_menu = True
        w.__class__._settings_paint(w)
        rows = [r for r in st['rows'] if r.get('kind') == 'scopeopt']
        full = [r for r in rows if r.get('value') == 'full']
        assert len(full) == 1, '展开列表里没有 full 档: %r' % (rows,)
        assert not full[0].get('disabled'), '付费音色下「精炼」又置灰了'
        notes = [c.itemcget(i, 'text') for i in c.find_all()
                 if c.type(i) == 'text' and 'scopenote_full' in c.gettags(i)]
        assert not notes, '还在画「需免费声音」：%r' % (notes,)
    finally:
        root.destroy()
        try:
            (tmp / 'voice.json').unlink()
        except OSError:
            pass


def test_volume_row(tmp):
    """朗读范围下面那条音量滑条（2026-12-04）：位置、取值、拖动落盘。

    要坏得出来的三种：
    - 行插到「维护」下面 / 左栏：绿线标的位置不对；
    - 拖动只改画布不写盘：下一句还是旧音量；
    - 写盘整份覆盖：把 speakScope 这些一起抹掉。
    """
    root, c, w, st, _calls = paint(tmp, None, extra={'speakScope': 'notify', 'volume': 40})
    try:
        rows = st['rows']
        kinds = [r.get('kind') for r in rows]
        vi = kinds.index('volume')
        si = max(i for i, r in enumerate(rows) if r.get('kind') == 'scope')
        hi = next(i for i, r in enumerate(rows)
                  if r.get('kind') == 'header' and r.get('text') == '维护')
        assert si < vi < hi, ('音量行不在朗读范围与维护之间', kinds[si:hi + 1])

        row = rows[vi]
        assert row['value'] == 40, row
        assert any(h[4] is row for h in st['hits']), '音量行点不到'
        tx0, tx1 = row['track']
        assert st['cw'] // 2 < tx0 < tx1 < st['cw'], ('轨道跑到左栏 / 出界', row['track'], st['cw'])

        def shown():
            return [c.itemcget(i, 'text') for i in c.find_all()
                    if c.type(i) == 'text' and 'volumevalue' in c.gettags(i)]

        assert shown() == ['40%'], shown()

        # 点轨道正中：画布立即变 50%，但还没写盘
        before = (tmp / 'see-now.json').read_text(encoding='utf-8')
        mid = (tx0 + tx1) // 2
        w.__class__._settings_click(w, SimpleNamespace(x=mid, y=row['cy']))
        assert 49 <= row['value'] <= 51, ('点中间不是 50%%', row['value'])
        assert shown() == ['50%'], shown()
        assert (tmp / 'see-now.json').read_text(encoding='utf-8') == before, '拖动过程中就写盘了'

        # 松手才写；别把 speakScope 抹掉
        w.__class__._settings_drag_end(w, None)
        data = json.loads((tmp / 'see-now.json').read_text(encoding='utf-8'))
        assert data.get('volume') == row['value'], data
        assert data.get('speakScope') == 'notify', ('写盘抹掉了别的键', data)

        # 拖到两端夹住
        w.__class__._settings_click(w, SimpleNamespace(x=tx0 - 4, y=row['cy']))
        w.__class__._settings_drag_end(w, None)
        assert row['value'] == 0, row
        w.__class__._settings_click(w, SimpleNamespace(x=tx1 + 4, y=row['cy']))
        w.__class__._settings_drag_end(w, None)
        assert row['value'] == 100, row
        data = json.loads((tmp / 'see-now.json').read_text(encoding='utf-8'))
        assert data.get('volume') == 100, data
    finally:
        root.destroy()

    # 100% 时旋钮不许顶到「100%」这几个字上（2026-12-04 实报：轨道画到了数字底下）
    root, c, _w, st, _calls = paint(tmp, None, extra={'volume': 100})
    try:
        knob = next(c.bbox(i) for i in c.find_all()
                    if c.type(i) == 'oval' and 'volumeknob' in c.gettags(i))
        pct = next(c.bbox(i) for i in c.find_all()
                   if c.type(i) == 'text' and 'volumevalue' in c.gettags(i))
        assert knob[2] - knob[0] >= 30, ('旋钮太小（用户要求像绿框那样大）', knob)
        assert knob[2] <= pct[0] - 4, ('100% 顶到旋钮', knob, pct)
    finally:
        root.destroy()

    # 坏值 / 越界值：显示时夹到 0–100
    for bad, want in ((150, 100), (-5, 0), ('x', 100)):
        root, _c, _w, st, _calls = paint(tmp, None, extra={'volume': bad})
        try:
            row = next(r for r in st['rows'] if r.get('kind') == 'volume')
            assert row['value'] == want, ('volume=%r 显示成 %r' % (bad, row['value']))
        finally:
            root.destroy()


def test_cue_wav_volume(tmp):
    """窗播重启 wav 按 volume 缩 PCM（winsound 没有音量参数）。"""
    import array
    import wave

    sys.path.insert(0, str(ROOT / 'examples' / 'floating-chat'))
    from window import scaled_wav_path

    p = tmp / 'cue.wav'
    with wave.open(str(p), 'wb') as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(24000)
        f.writeframes(array.array('h', [10000, -20000, 30000, -30000]).tobytes())

    assert scaled_wav_path(p, 100) == p, '100% 不该另写一份'
    assert scaled_wav_path(p, 0) is None, '0% 应该静音（不播）'
    out = scaled_wav_path(p, 50)
    with wave.open(str(out), 'rb') as f:
        got = array.array('h')
        got.frombytes(f.readframes(f.getnframes()))
    assert list(got) == [5000, -10000, 15000, -15000], list(got)
    # 坏文件 / 非 16-bit：原样播，不能因为音量把提示吞掉
    assert scaled_wav_path(tmp / 'nope.wav', 50).name == 'nope.wav'


def test_mode_announce_hint(tmp):
    """「点击选项即可变更当前感官模式」下面要有"切档会语音提示"那句（2026-12-04）。

    这句在自绘 Canvas 里排成单行要 720px、栏内可用只有 414px，所以断成两行；
    这里把两行拼回去对原句 —— 断行位置或措辞被改，都要一眼看得出来。
    """
    root, _c, _w, st, _calls = paint(tmp, None)
    try:
        rows = st['rows']
        i = next(k for k, r in enumerate(rows)
                 if r.get('kind') == 'header' and '感官模式' in r.get('text', ''))
        tail = rows[i + 1:i + 3]
        assert [r.get('kind') for r in tail] == ['hint', 'hint'], (
            '模式标题下面没有那条说明：%r' % ([r.get('text') for r in rows[i:i + 3]],))
        got = tail[0]['text'] + tail[1]['text']
        assert got == '（若朗读范围不是【关】的状态，每次感官模式变更后都会语音提示当前模式。）', (
            '说明的文字对不上：%r' % (got,))
    finally:
        root.destroy()


def test_round_corners_source():
    """设置卡必须**抠**圆角：只把圆角画在黑色 Canvas 上，压在浅色窗口上四角是两块黑方块
    （2026-11-30 用户报的「丢失圆角框」）。和主窗 / 回顾窗同一套：Toplevel + Canvas 都用
    KEY 色，`-transparentcolor` 把面板外的 KEY 像素抠掉。
    """
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    body = src[src.index('def _open_settings'):src.index('def _settings_paint')]
    assert 'attributes("-transparentcolor", KEY)' in body, (
        '_open_settings 没设 -transparentcolor：圆角只是画出来的，压在浅色窗口上会露黑角')
    assert 'bg=KEY' in body, '_open_settings 的 Toplevel / Canvas 底色不是 KEY，抠不干净'


def test_header_style_source():
    """小标题必须是另一档字号/颜色（2026-11-30 用户报：和选项下面的介绍文字差不多）。

    原先 header 和 hint 都是 10 号灰字，两组文字看不出层级。现在 header 是 12 号加粗冷蓝。
    """
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    assert 'fill="#9dc1e8"' in src and 'font=f12b' in src, (
        '小标题又变回和说明文字同一档了（应为 12 号加粗 #9dc1e8）')


def test_dialog_round_source():
    """其余圆角弹窗也要抠角（2026-11-30 一起收）。

    只把圆角画在黑色 Canvas 上、窗口底色用黑，压在浅色窗口上四角就是黑方块。这里按函数名
    逐个查：每个圆角弹窗都要有 `-transparentcolor KEY` 和 KEY 底色。看图窗故意不在列
    （矩形、图片铺满，抠角会把没铺满时的黑底变透明）。
    """
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    for fn in ('_show_cleanup_confirm', '_show_delete_confirm', '_show_rename_dialog',
               '_menu_popup', '_show_hide_confirm'):
        start = src.index('def %s(' % fn)
        end = src.find('\n    def ', start + 1)
        body = src[start:end if end != -1 else len(src)]
        assert 'attributes("-transparentcolor", KEY)' in body, (
            '%s 没抠圆角：压在浅色窗口上四角会露黑方块' % fn)
        assert 'bg=KEY' in body, '%s 的窗口 / Canvas 底色不是 KEY，抠不干净' % fn


def test_viewer_round_source():
    """看图窗 2026-11-30 也改成圆角面板了（以前是矩形 + 纯黑底 + 裸图标）。

    别退回直角：`_show_viewer` 要抠角、`_viewer_chrome` 要画圆角底板（vboard）。
    """
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    body = src[src.index('def _show_viewer'):src.index('def _viewer_chrome')]
    assert 'attributes("-transparentcolor", KEY)' in body, '看图窗没抠圆角'
    # hover 必须绑 <Motion>；绑成 <B1-Motion> 只有按住拖动时才触发（2026-11-30 踩过：
    # 标签在调试钉住时能画出来，真机划过却永远不出现）。
    assert 'bind("<Motion>", self._viewer_hover_move)' in body, (
        '看图窗的 hover 没绑在 <Motion> 上：真机划过不会出说明标签')
    chrome = src[src.index('def _viewer_chrome'):src.index('def _viewer_btn_layout')]
    assert 'VIEW_RADIUS' in chrome and 'vboard' in chrome, '看图窗没有圆角底板'


def test_close_behavior_source():
    """✕ 是唯一的关窗入口；Esc 不关整窗（2026-11-30 定：没必要）。

    以前 `_escape` 最后调 `_close()`，输入框里的 Esc 还会因为焦点链把整窗关掉。
    2026-12-06：「关联变更」展开条删掉了（输入框并进设置卡），所以原来那条
    「✕ 前先 `_hide_bind_bar(save=False)`」的守卫换成：✕ 必须把设置卡一起收掉
    （否则留一块面板挂在桌面上），并且**不许**再出现收输入行高度的动作。
    """
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    esc = src[src.index('def _escape'):src.index('def run(')]
    assert '_close()' not in esc, 'Esc 又在关整窗了（定：没必要，关窗只走 ✕）'
    close = src[src.index('def _close'):src.index('def _edge_at')]
    assert 'self._close_settings()' in close, '✕ 关窗时没把设置卡一起收掉'
    assert '_hide_bind_bar' not in src, '关联变更展开条已经删了，别留着旧调用'


def test_dialog_owner(tmp):
    """弹窗的 Win32 owner 必须真的设到主窗上 —— 统一「弹窗跟随保持置顶」的前提。

    2026-11-27 踩出来的：Tk 只给**非 override** 的窗设 owner，`overrideredirect(True)`
    的窗 `transient` 是空操作（实测 `GetWindow(GW_OWNER)=0`）。不补 `GWLP_HWNDPARENT`，
    关掉置顶后弹窗会被自己的主窗盖住。这里用真 Win32 验：
    owner == 主窗顶层 HWND；`keepOnTop=false` 时弹窗没有 WS_EX_TOPMOST，`true` 时有。
    """
    import ctypes
    from ctypes import wintypes

    u = ctypes.windll.user32
    u.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    u.GetAncestor.restype = wintypes.HWND
    u.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    u.GetWindow.restype = wintypes.HWND
    u.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    WS_EX_TOPMOST = 0x8
    GA_ROOT, GW_OWNER, GWL_EXSTYLE = 2, 4, -20

    sys.path.insert(0, str(ROOT / 'examples' / 'floating-chat'))
    from window import LiveGlass

    os.environ['DSH_VIDEO_CACHE_DIR'] = str(tmp / 'see-now')
    root = tk.Tk()
    root.withdraw()                  # 主窗不显示；弹窗摆屏幕外（+5000），不闪
    w = object.__new__(LiveGlass)
    w.root = root
    w._hwnd = None
    w._settings = None
    w._settings_path = lambda: tmp / 'see-now.json'

    def open_dialog():
        win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.geometry('200x100+5000+5000')
        w.__class__._dialogs_topmost(w, win)
        win.deiconify()
        root.update()
        time.sleep(0.15)             # 让 after(60) 的 _own_dialog 跑掉
        root.update()
        top = int(u.GetAncestor(wintypes.HWND(win.winfo_id()), GA_ROOT) or 0)
        owner = int(u.GetWindow(wintypes.HWND(top), GW_OWNER) or 0)
        ex = int(u.GetWindowLongPtrW(wintypes.HWND(top), GWL_EXSTYLE) or 0)
        return win, owner, ex

    try:
        (tmp / 'see-now.json').write_text(json.dumps({'keepOnTop': False}), encoding='utf-8')
        win, owner, ex = open_dialog()
        want_owner = int(w._hwnd_root() or 0)
        assert owner == want_owner, 'owner=0x%X want=0x%X（override 窗的 transient 是空操作）' % (
            owner, want_owner)
        assert not (ex & WS_EX_TOPMOST), 'keepOnTop=false 时弹窗还带 topmost: ex=0x%X' % ex
        assert not bool(win.attributes('-topmost')), win.attributes('-topmost')
        win.destroy()

        (tmp / 'see-now.json').write_text(json.dumps({'keepOnTop': True}), encoding='utf-8')
        win, owner, ex = open_dialog()
        assert owner == int(w._hwnd_root() or 0), 'owner=0x%X' % owner
        assert ex & WS_EX_TOPMOST, 'keepOnTop=true 时弹窗没有 topmost: ex=0x%X' % ex
        assert bool(win.attributes('-topmost')), win.attributes('-topmost')
        win.destroy()
    finally:
        root.destroy()

def test_voice_custom_option(tmp):
    """自定义声音档：有自定义适配器时菜单多一条，切走再切回能回到原路径（2026-12-04 用户要）。

    实情：`voice.json` 的 `adapter` 是一个不属于三个内置文件的路径 —— 卡片上显示「自定义」，
    但菜单里原来没有这一项，一旦切成 edge 就回不去。这里验：菜单有这一项、
    切走时记住路径（`customAdapter`）、切回滞原。
    """
    custom = str(ROOT / 'examples' / 'voice-breeze-cli.mjs')
    vp = tmp / 'voice.json'
    vp.write_text(json.dumps({'adapter': custom}), encoding='utf-8')
    root, c, w, st, calls = paint(tmp, None)
    try:
        w._voice_menu = True
        w.__class__._settings_paint(w)
        opts = [r['value'] for r in st['rows'] if r.get('kind') == 'voiceopt']
        assert 'custom' in opts, opts
        # 当前就是自定义：再选一次不改任何东西
        w._settings_pick_voice('custom')
        assert json.loads(vp.read_text(encoding='utf-8'))['adapter'] == custom
        # 切到 edge：把自定义那条记住
        w._settings_pick_voice('edge')
        d = json.loads(vp.read_text(encoding='utf-8'))
        assert Path(d['adapter']).name == 'voice-edge-tts.mjs', d
        assert d.get('customAdapter') == custom, d
        # 切回自定义：回到原路径
        w._settings_pick_voice('custom')
        d = json.loads(vp.read_text(encoding='utf-8'))
        assert d['adapter'] == custom, d
    finally:
        root.destroy()
        vp.unlink(missing_ok=True)
    # 没有自定义适配器时，菜单里不该出现它
    root, c, w, st, calls = paint(tmp, None)
    try:
        w._voice_menu = True
        w.__class__._settings_paint(w)
        opts = [r['value'] for r in st['rows'] if r.get('kind') == 'voiceopt']
        assert 'custom' not in opts, opts
    finally:
        root.destroy()

def test_voice_dsh_option(tmp):
    """DSH 内置声音档（2026-12-09）：写 `host` 键、清 `adapter`，切走再切回都干净。

    为什么不能把 `adapter` 写成 "dsh" 之类的哨兵：`voice.json` 和 `dsh-watch-together`
    共用，陪看会把 `adapter` 当模块路径 import，塞假值等于让它报 import failed。
    """
    custom = str(ROOT / 'examples' / 'voice-breeze-cli.mjs')
    vp = tmp / 'voice.json'
    vp.write_text(json.dumps({'adapter': custom, 'customAdapter': custom}), encoding='utf-8')
    root, c, w, st, calls = paint(tmp, None)
    try:
        w._voice_menu = True
        w.__class__._settings_paint(w)
        opts = [r['value'] for r in st['rows'] if r.get('kind') == 'voiceopt']
        assert 'dsh' in opts, opts
        # 切到 DSH 内置：host 键写上、adapter 清掉、自定义路径留给切回
        w._settings_pick_voice('dsh')
        d = json.loads(vp.read_text(encoding='utf-8'))
        assert d.get('host') == 'dsh', d
        assert 'adapter' not in d, d
        assert d.get('customAdapter') == custom, d
        # 收起行显示「DSH 内置」
        w._voice_menu = True
        w.__class__._settings_paint(w)
        labels = [c.itemcget(i, 'text') for i in c.find_withtag('voicerow')]
        assert 'DSH 内置' in labels, labels
        # 再切走：host 必须清掉，否则核心会一直走宿主服务
        w._settings_pick_voice('edge')
        d = json.loads(vp.read_text(encoding='utf-8'))
        assert 'host' not in d, d
        assert Path(d['adapter']).name == 'voice-edge-tts.mjs', d
    finally:
        root.destroy()
        vp.unlink(missing_ok=True)


def test_restart_cue_scope():
    """重启那两条窗播 wav 也要受朗读范围「关」控制（2026-12-04 用户定）。

    这两条不走 speakFixedLine（声音层已经死了），所以阀门要在窗侧自己守一遍。
    """
    sys.path.insert(0, str(ROOT / 'examples' / 'floating-chat'))
    from window import LiveGlass
    ok = LiveGlass._restart_cue_scope_ok
    assert ok({'speakScope': 'notify'}) is True
    assert ok({'speakScope': 'reaction'}) is True
    assert ok({'speakScope': 'full'}) is True
    assert ok({'speakScope': 'off'}) is False, '关了还响'
    assert ok({}) is False, '缺省按关（和宿主一致）'
    assert ok(None) is False
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    i = src.index('def _say_restart_cue')
    j = src.index('def _restart_cue_scope_ok')
    assert '_restart_cue_scope_ok(cfg)' in src[i:j], '播报前没判朗读范围'


def test_scope_notice_source():
    """切朗读范围要弹一条系统提示说明这一档怎么念（2026-12-06 用户要）。

    名字（「简短正文」）说不清 200 字边界；README 太长没人通读，所以说明必须在切换
    那一刻出现。这里只守接线：切换方法要调 `append_notice`，且四档都有文案。
    """
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    body = src[src.index('def _settings_pick_scope'):src.index('def _settings_pick_voice')]
    assert 'append_notice' in body, '切朗读范围没弹系统提示'
    assert 'SPEAK_HINTS' in body, '提示文案没查表'
    start = src.index('SPEAK_HINTS = {')
    hints = src[start:src.index('}', start)]
    for value in ('off', 'notify', 'reaction', 'full'):
        assert '"%s"' % value in hints, '档位 %s 没有说明文案' % value


def test_bind_row(tmp):
    """「关联变更」那一行（2026-12-06 从标题栏上方搬进卡片）。

    钉三件：
      1. 它在卡片里、且**排在感官模式之前**（用户指定的位置）；
      2. 输入和「确定变更」各有自己的命中区，都在列内、不重叠；
      3. 接线：点输入框聚焦 Entry、点按钮走 `_confirm_bind`（源码守卫 —— 离屏里不模拟点击）。
    """
    root, c, w, st, _calls = paint(tmp, None)
    try:
        rows = st['rows']
        kinds = [r['kind'] for r in rows]
        assert 'bindrow' in kinds, '卡片里没有关联变更那一行'
        i_bind = kinds.index('bindrow')
        i_mode = kinds.index('mode')
        assert i_bind < i_mode, '关联变更应该在感官模式上方（用户指定）'
        row = rows[i_bind]
        ix0, iy0, ix1, iy1 = row['input']
        ox0, oy0, ox1, oy1 = row['ok']
        colw = w.SETTINGS_COLW
        assert 0 <= ix0 < ix1 <= ox0 < ox1 <= colw, (row['input'], row['ok'], colw)
        assert iy0 < iy1 and oy0 == iy0 and oy1 == iy1, '输入框和按钮不在同一条水平线上'
        hit = [h for h in st['hits'] if h[4] is row]
        assert hit, '关联变更这一行没有登记命中区，点不到'
        src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
        click = src[src.index('def _settings_click'):src.index('def _settings_pick_mode')]
        assert 'self._confirm_bind()' in click, '点「确定变更」没有走 _confirm_bind'
        assert 'self._focus_settings_bind()' in click, '点输入框没有聚焦 Entry'
    finally:
        root.destroy()


def test_bind_focus_caret(tmp):
    """输入框的「点中」状态：占位让位给光标、边框变白（2026-12-06）。

    三件一起守：
      1. 占位文案和 2px 光标都从 +18 起画，两样都画 = 光标压字，放大看是一颗白点；
      2. **只有点到输入框才算聚焦** —— 卡片窗口被聚焦不算（active 是显式标记）；
      3. 聚焦时边框从暗色 #3a4759 变白，失焦回到暗色。
    """
    root, c, w, st, _calls = paint(tmp, None)
    try:
        box = c.find_withtag('settbindbox')
        assert box, '找不到输入框的边框'
        assert c.itemcget(box[0], 'outline').lower() == '#3a4759', '未点中时边框应该是暗色'
        assert c.find_withtag('settbindph'), '未点中时应该有占位文案'
        assert not c.find_withtag('settbindcaret'), '未点中时不该有光标'

        class FakeEntry:
            def focus_force(self):
                pass

            def icursor(self, _):
                pass

            def get(self):
                return ''

            def index(self, _):
                return 0

        fe = FakeEntry()
        from window import LiveGlass       # paint() 里才把 examples/floating-chat 加进 sys.path
        w._settings_bind_entry = fe
        w._settings_caret_on = True
        # 只是"窗口有焦点"什么都不该发生（2026-12-06 格定）
        st['win'].focus_get = lambda: fe
        LiveGlass._settings_bind_render(w)
        assert not c.find_withtag('settbindcaret'), '卡片被聚焦 ≠ 输入框被点中，不该出光标'
        # 真的点进去
        LiveGlass._settings_bind_focus(w)
        assert c.find_withtag('settbindbox'), '重画后边框丢了'
        assert c.itemcget(c.find_withtag('settbindbox')[0], 'outline').lower() == '#ffffff', \
            '点中后边框应该变白'
        assert not c.find_withtag('settbindph'), '点中后占位必须撤掉（否则光标压字成白点）'
        assert c.find_withtag('settbindcaret'), '点中后应该画出光标'
        # 点别处 / 失焦
        LiveGlass._settings_bind_blur(w)
        assert not c.find_withtag('settbindcaret'), '失焦后光标应该停'
        assert c.find_withtag('settbindph'), '失焦后占位应该回来'
        assert c.itemcget(c.find_withtag('settbindbox')[0], 'outline').lower() == '#3a4759', \
            '失焦后边框应该回到暗色'
    finally:
        root.destroy()


def main():
    if tk is None:
        print('SKIP no tkinter')
        return 2
    try:
        with tempfile.TemporaryDirectory(prefix='seenow-card-') as td:
            tmp = Path(td)
            check_state(tmp, 'keepOnTop=默认', None)
            check_state(tmp, 'keepOnTop=true', True)
            check_state(tmp, 'keepOnTop=false', False)
            test_close_mode_rows(tmp)
            test_drag_and_repaint(tmp)
            test_saved_offset(tmp)
            test_write_retry(tmp)
            test_pointer_row(tmp)
            test_speak_scope_row(tmp)
            test_speak_scope_paid_voice(tmp)
            test_scope_notice_source()
            test_voice_custom_option(tmp)
            test_voice_dsh_option(tmp)
            test_restart_cue_scope()
            test_volume_row(tmp)
            test_cue_wav_volume(tmp)
            test_mode_announce_hint(tmp)
            test_round_corners_source()
            test_header_style_source()
            test_dialog_round_source()
            test_viewer_round_source()
            test_close_behavior_source()
            test_bind_row(tmp)
            test_bind_focus_caret(tmp)
            test_dialog_owner(tmp)
    except Exception as exc:  # noqa: BLE001
        if 'Tcl' in repr(exc) or 'display' in repr(exc):
            print(astr('SKIP no display: %r' % (exc,)))
            return 2
        raise
    print('check-settings-card: all passed (two columns, none over column edge; drag stays put)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
