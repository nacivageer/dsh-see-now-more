/**
 * hit-map.test.mjs — 命中区必须都走 HitMap（调 python 跑 check-hit-map.py）。
 *
 * 2026-12-14 起把「画的时候顺手写命中矩形、判的时候各抄一遍区间比较」收成一张表：
 * 画只 put、判只 hit、状态切换时 clear 一批、垫板进程要的 hits 列表走 export。
 *
 * 这是「命中区从绘制里剥出来」的第一批（标题栏三块 + 底栏「回到最新」「历史记录」+「收回」）。
 * 剩下的是 list 形状那批（`_bubble_hits` / `_img_hits` / `_btn_hits` / `_notif_img_hits`）和
 * `_quote_hit`，形状定下来之后按同一套推。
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

test('scripts/check-hit-map.py：HitMap 语义 + 旧矩形属性不再散装 + 收起时一次收三样',
  { skip: !hasPython && '没有 python' }, () => {
    const r = runPy([join('scripts', 'check-hit-map.py')]);
    assert.equal(r.status, 0, r.stderr || r.stdout);
    assert.match(r.stdout, /all passed/);
  });
