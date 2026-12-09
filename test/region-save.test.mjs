/**
 * region-save.test.mjs — 取框结果落盘的单测（Kimi 交叉审计第 2 条）。
 *
 * 真取框窗要拖鼠标，没法进单测；这里验的是 `child.on('exit')` 里那次落盘调用：
 * `save` 抛错（磁盘满 / 目录只读 / saveBloodbar 失败）必须变成 `{ok:false}` 返回值，
 * 不能从 EventEmitter 回调里逃出去把宿主带崩。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { savePickedRegion } from '../src/region.js';

const REGION = { x: 10, y: 20, w: 300, h: 100 };

test('框选落盘成功：返回 ok + 原 region，save 收到 env', () => {
  const calls = [];
  const env = { DSH_HOME: 'X' };
  const out = savePickedRegion(REGION, (r, e) => calls.push({ r, e }), env);

  assert.deepEqual(out, { ok: true, region: REGION });
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].r, REGION);
  assert.deepEqual(calls[0].e, env);
});

test('框选落盘抛错：返回 save-failed，不把异常抛出回调', () => {
  // 不 assert.rejects：这里要的就是「同步调用不抛」
  const out = savePickedRegion(REGION, () => { throw new Error('磁盘满'); });

  assert.equal(out.ok, false);
  assert.equal(out.reason, 'save-failed');
  assert.match(out.detail, /磁盘满/);
});

test('默认 saveRegion：落盘只写 x/y/w/h/at 五个键（不把 sw/sh 写进 region.json）', () => {
  const home = mkdtempSync(join(tmpdir(), 'see-region-'));
  const out = savePickedRegion({ ...REGION, sw: 2560, sh: 1440 }, undefined, { DSH_HOME: home });

  assert.equal(out.ok, true);
  const raw = JSON.parse(readFileSync(join(home, 'see-now', 'region.json'), 'utf8'));
  assert.deepEqual({ x: raw.x, y: raw.y, w: raw.w, h: raw.h }, REGION);
  assert.equal(typeof raw.at, 'number');
  assert.equal(Object.hasOwn(raw, 'sw'), false);
});
