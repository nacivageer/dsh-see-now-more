/**
 * wake-busy.test.mjs — 回合进行中不要往宿主队列里塞唤醒（2026-12-06）。
 *
 * 现场：一场七分钟的真机验收回合里，主唤醒路径（`有新画面了`）往 `followup` 队列塞了三条；
 * 回合结束后它们一起弹进来，文案里的「上一句 say N 秒前」还是按构造时刻算的，顺序都乱了。
 * 黑听那条早就用 `targetBusy()` 挡过（2026-11-16），主路径漏了。
 *
 * 两件事分开守：
 *   1. `turnIsRunning()` 的**老化**判据 —— `turn/end` 丢了也不能永远不叫醒；
 *   2. 接线：主唤醒前必须问 `targetBusy()`，忙就落待领说明而不是投递。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { turnIsRunning, TURN_STALE_MS } from '../src/loop.js';

const now = 1_800_000_000_000;

// ---- 老化判据 ----

test('在跑：state=running 且刚有事件', () => {
  assert.equal(turnIsRunning({ state: 'running', at: now - 1000 }, { now }), true);
});

test('已经结束 / 从没起过：都不算在跑', () => {
  assert.equal(turnIsRunning({ state: 'completed', at: now }, { now }), false);
  assert.equal(turnIsRunning({ state: 'stopped', at: now }, { now }), false);
  assert.equal(turnIsRunning(null, { now }), false);
  assert.equal(turnIsRunning(undefined, { now }), false);
});

test('没有 at 的 running 不算数（拿不到时间就没法判活）', () => {
  assert.equal(turnIsRunning({ state: 'running' }, { now }), false);
  assert.equal(turnIsRunning({ state: 'running', at: 0 }, { now }), false);
});

test('漏了 turn/end：最后一条事件超过 TURN_STALE_MS → 按空闲算', () => {
  const stale = now - TURN_STALE_MS - 1;
  assert.equal(turnIsRunning({ state: 'running', at: stale }, { now }), false);
  // 边界：判据用 `<`，正好等于门槛也不算在跑（多等一毫秒和少等一毫秒没有意义）
  assert.equal(turnIsRunning({ state: 'running', at: now - TURN_STALE_MS }, { now }), false);
  assert.equal(turnIsRunning({ state: 'running', at: now - TURN_STALE_MS + 1 }, { now }), true);
});

test('长回合靠"每条事件刷新 at"活着，不是靠固定时限', () => {
  // 两小时的回合，但 10 秒前刚来过一条事件 —— 照旧算在跑
  assert.equal(turnIsRunning({ state: 'running', at: now - 10_000 }, { now }), true);
});

// ---- 接线守卫 ----

const loopSrc = readFileSync(fileURLToPath(new URL('../src/loop.js', import.meta.url)), 'utf8');
const indexSrc = readFileSync(fileURLToPath(new URL('../src/index.js', import.meta.url)), 'utf8');

test('主唤醒路径：先问 targetBusy()，忙就落待领说明并返回', () => {
  const note = loopSrc.indexOf('[看屏幕·待领]');
  assert.ok(note > 0, '找不到主唤醒路径上的待领说明');
  const before = loopSrc.slice(Math.max(0, note - 600), note);
  const after = loopSrc.slice(note, note + 300);
  assert.match(before, /if \(targetBusy\(\)\) \{/, '忙的判定要在投递之前');
  assert.match(before, /parkAsNote\(/, '忙的时候要落待领说明（信息不能丢）');
  assert.match(after, /lastKey = key/, '同一条不许每 2 秒重落一遍');
  assert.match(after, /return;/, '忙的时候不许继续往 wake() 走');
});

test('回合状态：任一事件都要刷新 at（否则老化会把长回合判死）', () => {
  assert.match(indexSrc, /cur\?\.state === 'running' && type !== 'turn\/end'\)\s*cur\.at = now/);
});

test('turnIsRunning 是唯一入口：三处判断都不许再裸比 state', () => {
  const raw = indexSrc.match(/turnStates\[[^\]]*\]\?\.state === 'running'/g) ?? [];
  assert.deepEqual(raw, [], '还有裸比 state 的地方，老化和防卡死会漏掉那几处');
});
