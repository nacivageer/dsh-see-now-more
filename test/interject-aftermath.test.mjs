/**
 * interject-aftermath.test.mjs — 用户插话投递失败之后怎么办（P1）。
 *
 * 背景：`tick` 里插话是先 `queue.shift()` 再 `wake()`。以前 `wake` 返回 false 就只写一条
 * 「发送失败」回执，消息从内存队列消失 —— 用户说了话没反应，这一轮也不会再试。
 * 但反过来"失败就重投"也不对：超时时底层可能已经把话送出去了，重投就是双投。
 *
 * 所以判定拆成三种（`interjectAftermath`）：
 *  - delivered：成功，标 relay-seen；
 *  - unknown（超时 / flush-failed）：底层可能已送达，不重投；
 *  - requeue（确定没投出去）：放回队首。
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { interjectAftermath } from '../src/loop.js';

test('投成了：delivered', () => {
  assert.equal(interjectAftermath({ ok: true }), 'delivered');
  assert.equal(interjectAftermath({ ok: true, reason: null }), 'delivered');
});

test('超时：unknown —— 底层可能已经送出，不许重投', () => {
  assert.equal(interjectAftermath({ ok: false, reason: 'timeout' }), 'unknown');
});

test('flush 失败：unknown —— followup 已经排进宿主收件箱，同样不许重投', () => {
  assert.equal(interjectAftermath({ ok: false, reason: 'flush-failed' }), 'unknown');
});

test('queued：followup/steer 已开始调用后才抛的原始错误，也必须算 unknown（不重投）', () => {
  assert.equal(interjectAftermath({ ok: false, reason: 'wakeDriver boom', queued: true }), 'unknown');
  assert.equal(interjectAftermath({ ok: false, reason: null, queued: true }), 'unknown');
  assert.equal(interjectAftermath({ ok: false, reason: 'no-target', queued: false }), 'requeue');
});

test('确定没投出去：requeue', () => {
  for (const reason of ['no-target', 'no-session-controller', 'no-session-id', 'resolve-failed', 'boom']) {
    assert.equal(interjectAftermath({ ok: false, reason }), 'requeue', `reason=${reason}`);
  }
  assert.equal(interjectAftermath({ ok: false, reason: null }), 'requeue');
  assert.equal(interjectAftermath({ ok: false }), 'requeue');
});

test('接线：tick 里真的按判定分三条路，失败不再只写回执就完事', () => {
  const src = readFileSync(new URL('../src/loop.js', import.meta.url), 'utf8');
  const start = src.indexOf('④ 用户插话');
  const end = src.indexOf('④.5');
  assert.ok(start >= 0 && end > start, '找不到插话那一段');
  const block = src.slice(start, end);
  assert.ok(block.includes('interjectAftermath('), '没有走三态判定');
  assert.ok(block.includes("after === 'delivered'"), '没有分开"投成了"');
  assert.ok(block.includes("after === 'unknown'"), '没有分开"超时未知"');
  assert.ok(block.includes('queue.unshift(said)'), '确定失败时没有把消息放回队列');
  assert.ok(!/if \(ok\) markRelaySeen\(said\.at\);\s*return;/.test(block),
    '还留着"失败即丢弃"的老写法');
});
