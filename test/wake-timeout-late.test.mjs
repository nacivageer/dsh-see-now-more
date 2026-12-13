/**
 * wake-timeout-late.test.mjs — 超时之后迟到的投递结果必须被接住（P1）。
 *
 * 背景：`wake()` 用 `Promise.race` 等 10 秒，输掉的那次 `wakeWithRetry()` 照样会跑完。
 * 以前没人接它的结果 —— 界面停在「发送失败」、`relay-seen` 也不写，而消息其实已经到了。
 * 现在由 `raceWake()` 把迟到结果按原样回调一次。
 *
 * 守三件事：迟到成功只回调一次、准时落定不触发迟到回调、迟到失败也要回调（调用方好重排）。
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { raceWake } from '../src/timer.js';

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const tick = () => new Promise((r) => setImmediate(r));

test('超时后迟到成功：回调一次，且带原始结果', async () => {
  const d = deferred();
  const late = [];
  const timeout = new Promise((res) => setTimeout(() => res({ timeout: true }), 5));
  const r = await raceWake(d.promise, timeout, (v) => late.push(v));
  assert.equal(r.timeout, true);
  assert.deepEqual(late, [], '超时当拍还不该有迟到回执');

  d.resolve({ r: { ok: true, messageId: 'm1' } });
  await tick();
  assert.deepEqual(late, [{ r: { ok: true, messageId: 'm1' } }]);

  // 再推一次也不会有第二份回执（同一条消息只记账一次）
  await tick();
  assert.equal(late.length, 1);
});

test('准时落定：不触发迟到回调', async () => {
  const late = [];
  const timeout = new Promise((res) => setTimeout(() => res({ timeout: true }), 100));
  const r = await raceWake(Promise.resolve({ r: { ok: true } }), timeout, (v) => late.push(v));
  assert.deepEqual(r, { r: { ok: true } });
  await tick();
  assert.deepEqual(late, []);
});

test('超时后迟到失败：也要回调（调用方据此把消息放回队列）', async () => {
  const d = deferred();
  const late = [];
  const timeout = new Promise((res) => setTimeout(() => res({ timeout: true }), 5));
  const r = await raceWake(d.promise, timeout, (v) => late.push(v));
  assert.equal(r.timeout, true);

  d.resolve({ r: { ok: false, reason: 'flush-failed' } });
  await tick();
  assert.deepEqual(late, [{ r: { ok: false, reason: 'flush-failed' } }]);
});

test('底层抛错：迟到回调收到带 error 的对象，不把异常漏出去', async () => {
  const d = deferred();
  const late = [];
  const timeout = new Promise((res) => setTimeout(() => res({ timeout: true }), 5));
  const r = await raceWake(d.promise, timeout, (v) => late.push(v));
  assert.equal(r.timeout, true);

  d.reject(new Error('boom'));
  await tick();
  assert.equal(late.length, 1);
  assert.match(String(late[0].error?.message ?? late[0].error), /boom/);
});
