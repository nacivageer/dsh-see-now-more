# -*- coding: utf-8 -*-
"""check-ime-candidate.py — 输入法候选窗的识别 / 挂靠接线（2026-12-13）。

背景：保持置顶时，搜狗的候选框（建在本进程里的独立 topmost 窗）被主窗压掉最上面一行。
量到的三件事决定了做法：

1. 候选窗 `owner=0x0`，**不是**主窗的 owned popup；
2. 候选窗本来就是 `WS_EX_TOPMOST`，输的是 topmost 带内的**排序**；
3. 对它调 `SetWindowPos(HWND_TOPMOST)` 会被输入法当场改回去（90 秒实验 140 次全复现），
   两边来回抢 = 候选框在闪。

所以做法反过来：**只动主窗，而且在组字期间什么都不做** —— 不重设 Tk 的 `-topmost`、
不 `lift()`、也不碰候选窗。这里守两件事：筛选条件（不写死类名、不误提辅助窗）和接线
（候选窗在时那一支不许出现任何「顶窗」调用）。

> 注意「挂到候选窗正下方」这条当晚也试过、已被实测否掉（`SetWindowPos` 返回 True 但顺序
> 不动，256 帧一次没成），代码里已删；2026-12-13 晚补测又确认：真正会压掉候选框第一行的
> 就是主窗那一次 `SetWindowPos(HWND_TOPMOST)`，见 `docs/决策记录.md`「候选框那行到底被什么压」。

跑法：python scripts/check-ime-candidate.py   （exit 0 = 全过）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'examples' / 'floating-chat'))

from window import LiveGlass  # noqa: E402

FAILED = []
ME = 4242
MAIN = (141, 336, 542, 959)          # 主窗矩形（逻辑坐标，2026-12-13 实测）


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
        print('ERROR %s: %s' % (astr(name), astr(exc)))
    else:
        print('ok   %s' % astr(name))


def row(hwnd, pid=ME, vis=True, ex=0x80088, rect=(221, 897, 372, 1256)):
    return (hwnd, pid, vis, ex, rect)


def pick(rows):
    return LiveGlass._pick_ime_candidate(rows, MAIN, ME)


def test_picks_visible_topmost_overlapping():
    assert pick([row(0xC1)]) == 0xC1, '正常的候选窗没被挑出来'


def test_skips_other_process():
    assert pick([row(0xC2, pid=ME + 1)]) == 0, '别的进程的窗被当成候选窗了'


def test_skips_not_topmost():
    assert pick([row(0xC3, ex=0x80000)]) == 0, '非 topmost 的辅助窗被提了'


def test_skips_invisible():
    assert pick([row(0xC4, vis=False)]) == 0, '不可见的窗被当成候选窗了'


def test_skips_no_overlap():
    assert pick([row(0xC5, rect=(2000, 897, 2100, 1256))]) == 0, '不相交的窗被当成候选窗了'


def test_skips_zero_size():
    assert pick([row(0xC6, rect=(0, 0, 0, 0))]) == 0, '零尺寸的窗被当成候选窗了'


def test_skips_hint_and_ui_windows():
    """同一份快照里混着 SoPY_Hint / SoPY_UI：不可见的、不 topmost 的都不能中。"""
    rows = [
        row(0x101, vis=False, ex=0x80008),
        row(0x102, vis=False, ex=0x8),
        row(0x103, vis=False, ex=0x80000, rect=(782, 869, 782, 869)),
        row(0xC7),
    ]
    assert pick(rows) == 0xC7, '辅助窗混进来时没有挑到真正的候选窗'


def test_candidate_branch_touches_nothing():
    """候选窗在时这一支只许「什么都不做」：不顶主窗、不调 Tk restack、不动候选窗。

    2026-12-13 三条实测：提候选窗会被输入法改回去（抢 = 闪）；把主窗挂到候选窗下方
    返回 True 但顺序不变（256 帧一次没成）；不碰就不闪。所以这一支只留 `_topmost_on`。
    """
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    start = src.index('    def _keep_on_top(self) -> None:')
    end = src.index('@staticmethod', start)
    blk = src[start:end]
    i = blk.index('if self._ime_candidate_hwnd(hwnd):')
    j = blk.index('else:', i)
    branch = blk[i:j]
    # 只看代码行：注释里要写清楚试过什么（含 `SetWindowPos` 这些字样），不算违规
    code = [ln for ln in branch.splitlines() if not ln.lstrip().startswith('#')]
    branch = '\n'.join(code)
    for bad in ('SetWindowPos', 'root.lift()', 'attributes("-topmost"'):
        assert bad not in branch, '候选窗在时这一支不该出现 %s' % bad


def test_keep_on_top_ticks_faster_while_candidate_seen():
    src = (ROOT / 'examples' / 'floating-chat' / 'window.py').read_text(encoding='utf-8')
    start = src.index('    def _keep_on_top(self) -> None:')
    end = src.index('@staticmethod', start)
    blk = src[start:end]
    assert '_ime_cand_seen' in blk, '看门狗没有按候选窗调整节拍'


def main():
    check('picks visible topmost overlapping', test_picks_visible_topmost_overlapping)
    check('skips other process', test_skips_other_process)
    check('skips not-topmost', test_skips_not_topmost)
    check('skips invisible', test_skips_invisible)
    check('skips no-overlap', test_skips_no_overlap)
    check('skips zero-size', test_skips_zero_size)
    check('skips hint/ui windows', test_skips_hint_and_ui_windows)
    check('candidate branch touches nothing', test_candidate_branch_touches_nothing)
    check('keep_on_top faster tick with candidate',
          test_keep_on_top_ticks_faster_while_candidate_seen)
    if FAILED:
        print('%d failed' % len(FAILED))
        return 1
    print('all passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
