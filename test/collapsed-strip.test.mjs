/**
 * collapsed-strip.test.mjs — 折叠条 layered 位图 / 两窗 z 序（调 python 跑 check-collapsed-strip.py）。
 *
 * 不建窗口、不碰鼠标：验垫板 alpha=225 / 文字 alpha=255 / 宽度 / 截断 / 接线，
 * 以及两窗垫板的 `_pin_behind` / `_raise_pair` Win32 调用序列（假 user32）。
 * 没有 python 的机器 skip（和 topmost-toggle.test.mjs 同款）。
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

test('scripts/check-collapsed-strip.py：垫板 alpha / 宽度 / 截断 / 两窗 z 序序列',
  { skip: !hasPython && '没有 python' }, () => {
    const r = runPy([join('scripts', 'check-collapsed-strip.py')]);
    assert.equal(r.status, 0, r.stderr || r.stdout);
    assert.match(r.stdout, /all passed/);
  });
