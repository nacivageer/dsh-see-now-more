/**
 * input-focus.test.mjs — 拖动窗不展开输入框 + plain 模式不翻色（调 python 跑 check-input-focus.py）。
 *
 * 为什么用 python 而不是在 JS 里重写一份：状态机（`_input_active` / FocusIn / 拖动前
 * `_blur_input`）和 `TextLayer.adapt` 的准入口都长在 `window.py` 里；在 JS 里重写测的是
 * "我以为的规则"。没有 python 的机器 skip（和 topmost-toggle.test.mjs 同款）。
 * 不碰 Tk、不碰鼠标、不读写 ~/.dsh。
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
    // Windows 上 python 默认按 GBK 写 stdout，中文会变成乱码；强制 UTF-8
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
  });
}

const probe = runPy(['-c', 'import sys; print(sys.version_info[0])']);
const hasPython = !probe.error && probe.status === 0;

test('scripts/check-input-focus.py：点进来才聚焦 / 拖动前失活 / plain 不翻色',
  { skip: !hasPython && '没有 python' }, () => {
    const r = runPy([join('scripts', 'check-input-focus.py')]);
    assert.equal(r.status, 0, r.stderr || r.stdout);
    assert.match(r.stdout, /all passed/);
  });
