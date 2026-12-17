/**
 * status-line.test.mjs — 气泡下面那行状态（图标 + 值得关注的状态上色）。
 *
 * 调 python 跑 scripts/check-status-line.py：判据长在 window.py 里，不在 JS 里重写。
 * 不碰 Tk、不碰鼠标、不读写 ~/.dsh。没有 python 的机器 skip。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const PY = process.platform === 'win32' ? 'python' : 'python3';

function runPy(args) {
  return spawnSync(PY, args, {
    cwd: ROOT,
    encoding: 'utf8',
    timeout: 60_000,
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
  });
}

const probe = runPy(['-c', 'import sys; print(sys.version_info[0])']);
const hasPython = !probe.error && probe.status === 0;

test('scripts/check-status-line.py：图标 / 颜色 / 两处共用一个画法',
  { skip: !hasPython && '没有 python' }, () => {
    const r = runPy([join('scripts', 'check-status-line.py')]);
    assert.equal(r.status, 0, r.stderr || r.stdout);
    assert.match(r.stdout, /all passed/);
  });
