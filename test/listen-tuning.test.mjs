/**
 * `listen` 段的读法（2026-12-06，设置页把 warnings 显示出来后发现的误报）。
 *
 * 旧实现拿 `clampNum()` 的结果跟默认值比：`silence: 0.6` 是合法值，但 0.6 ≠ 默认 0.35，
 * 于是被报成「必须在 0.15–1.5 之间（秒）」。这条只进日志，手改配置的人一直没察觉；
 * 设置页把它显示成红字才暴露。这里钉住两条：
 *   1. 合法但非默认的值 —— 接受，且**不许有 warning**；
 *   2. 真越界 —— 退回默认，并带一条 warning。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { readTuning, LISTEN_DEFAULTS } from '../src/tuning.js';

/** 用假文件读，不碰磁盘。 */
function read(raw) {
  return readTuning({
    env: { DSH_HOME: 'C:/nonexistent-see-now' },
    readFile: () => JSON.stringify(raw),
  });
}

test('合法但非默认的 listen 值：接受，且不报 warning', () => {
  const t = read({ listen: { silence: 0.6, maxSeg: 6, liveMin: 2.5, liveStep: 1.5 } });
  assert.equal(t.listen.silence, 0.6);
  assert.equal(t.listen.maxSeg, 6);
  assert.equal(t.listen.liveMin, 2.5);
  assert.equal(t.listen.liveStep, 1.5);
  assert.deepEqual(t.warnings, []);
});

test('每项都试一次非默认合法值，都不该有 warning', () => {
  const cases = [
    ['liveMin', 3],
    ['liveStep', 2],
    ['silence', 1.2],
    ['maxSeg', 10],
    ['pollMs', 250],
  ];
  for (const [key, value] of cases) {
    const t = read({ listen: { [key]: value } });
    assert.equal(t.listen[key], value, `${key}=${value} 没生效`);
    assert.deepEqual(t.warnings, [], `${key}=${value} 报了假 warning`);
  }
});

test('真越界：退回默认，并各报一条', () => {
  const t = read({ listen: { silence: 3, maxSeg: 0.1, liveMin: 0.1, liveStep: 9, pollMs: 5 } });
  assert.equal(t.listen.silence, LISTEN_DEFAULTS.silence);
  assert.equal(t.listen.maxSeg, LISTEN_DEFAULTS.maxSeg);
  assert.equal(t.listen.liveMin, LISTEN_DEFAULTS.liveMin);
  assert.equal(t.listen.liveStep, LISTEN_DEFAULTS.liveStep);
  assert.equal(t.listen.pollMs, LISTEN_DEFAULTS.pollMs);
  assert.equal(t.warnings.filter((w) => w.startsWith('listen.')).length, 5);
});

test('liveStep > maxSeg：按 maxSeg 收窄（合法值不背锅，这一条是关系约束）', () => {
  const t = read({ listen: { liveStep: 4, maxSeg: 2 } });
  assert.equal(t.listen.liveStep, 2);
  assert.equal(t.listen.maxSeg, 2);
  assert.ok(t.warnings.some((w) => w.includes('liveStep 不能大于 maxSeg')));
});

test('没写 listen 段：全默认，无 warning', () => {
  const t = read({});
  assert.deepEqual(t.listen, { ...LISTEN_DEFAULTS });
  assert.deepEqual(t.warnings, []);
});
