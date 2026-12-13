/**
 * title-hits.test.mjs — 标题栏三块命中区必须都走 HitMap（调 python 跑 check-title-hits.py）。
 *
 * 2026-12-14 把 ▾ / ✕ / 设置胶囊三个散落矩形属性收进 `HitMap`：画只 put、判只 hit、
 * 垫板进程要的 `hits` 列表走 export。这是「命中区从绘制里剥出来」的第一刀，
 * 后面 `_paint_bubbles` / `_settings_paint` 要照这个形状推。
 *
 * 这里只做一件事：把脚本的结论带进 `node --test`，别让它变成又一个「记得跑」。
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

test('scripts/check-title-hits.py：HitMap 语义 + 三块矩形不再散装 + 垫板 kind 名不变',
  { skip: !hasPython && '没有 python' }, () => {
    const r = runPy([join('scripts', 'check-title-hits.py')]);
    assert.equal(r.status, 0, r.stderr || r.stdout);
    assert.match(r.stdout, /all passed/);
  });
