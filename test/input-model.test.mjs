/**
 * input-model.test.mjs — 输入区新模型（文字 + 内联引用 chip）。
 *
 * 调 python 跑 scripts/check-input-model.py：判据在 input_model.py 里，不在 JS 重写。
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

test('scripts/check-input-model.py：内联引用 chip 模型 / 排版 / 光标换算',
  { skip: !hasPython && '没有 python' }, () => {
    const r = runPy([join('scripts', 'check-input-model.py')]);
    assert.equal(r.status, 0, r.stderr || r.stdout);
    assert.match(r.stdout, /all passed/);
  });
