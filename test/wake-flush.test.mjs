/**
 * wake-flush.test.mjs — `sessions.flush()` 失败既不能当成功，也不能当「没投出去」。
 *
 * 2026-12-13 对着宿主源码核过：`agent.followup()` → `send(msg,'next-turn',true)` →
 * `inbox.splice(...)` + `wakeDriver()`，消息直接进收件箱并叫醒驱动；`sessions.flush()`
 * 只是把 `session/flush` 派发给监听者、等它们落盘（`dsh-session-store` 的 `flush()`）。
 * 所以 flush 失败 = 消息已经在队里、但可能没写进盘。
 *
 * 两条结论：`wakeSession` 要报 `ok:false`（别当成功），但要带 `queued:true`；
 * `wakeWithRetry` 看到 `queued` 就不许换新 id 重发（那是双发）。
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { wakeSession, wakeWithRetry } from '../src/timer.js';

function rig({ flushes = [true] } = {}) {
  const sent = [];
  let i = 0;
  const agent = {
    session: { id: 's1' },
    followup: (m) => sent.push(m),
    steer: (m) => sent.push({ ...m, via: 'steer' }),
  };
  const ctx = {
    get(name) {
      if (name === 'sessionController') return { resolveAgent: async () => ({ agent }) };
      if (name === 'sessions') {
        return {
          flush: async () => {
            const v = flushes[Math.min(i, flushes.length - 1)];
            i += 1;
            return v;
          },
        };
      }
      return null;
    },
  };
  return { ctx, sent, flushCount: () => i };
}

test('flush 返回 false：wakeSession 报 ok:false（不再当成功）', async () => {
  const { ctx } = rig({ flushes: [false] });
  const r = await wakeSession(ctx, { sessionId: 's1', text: '有画面' });
  assert.equal(r.ok, false);
  assert.equal(r.reason, 'flush-failed');
  assert.equal(r.flushed, false);
  assert.equal(r.queued, true, 'followup 已经进了收件箱，要标出来');
});

test('宿主没有 flush（老环境）：仍按成功，别把它当失败', async () => {
  const sent = [];
  const ctx = {
    get(name) {
      if (name === 'sessionController') {
        return {
          resolveAgent: async () => ({
            agent: { session: { id: 's1' }, followup: (m) => sent.push(m) },
          }),
        };
      }
      return null;
    },
  };
  const r = await wakeSession(ctx, { sessionId: 's1', text: 'x' });
  assert.equal(r.ok, true);
  assert.equal(r.flushed, null);
  assert.equal(sent.length, 1);
});

test('wakeWithRetry：flush 失败时不再重发（消息已在收件箱，重发会双发）', async () => {
  const { ctx, sent } = rig({ flushes: [false, true] });
  const r = await wakeWithRetry({ ctx, sessionId: 's1', text: 'x', note: () => {} });
  assert.equal(r.ok, false);
  assert.equal(r.reason, 'flush-failed');
  assert.equal(r.queued, true);
  assert.equal(sent.length, 1, 'flush 失败后不要换新 id 再发一次');
});

test('wakeWithRetry：投递前就失败（没进收件箱）仍然重试一次', async () => {
  let calls = 0;
  const sent = [];
  const agent = { session: { id: 's1' }, followup: (m) => sent.push(m) };
  const ctx = {
    get(name) {
      if (name === 'sessionController') {
        return {
          resolveAgent: async () => {
            calls += 1;
            if (calls === 1) return { error: new Error('agent not ready') };
            return { agent };
          },
        };
      }
      return null;
    },
  };
  const r = await wakeWithRetry({ ctx, sessionId: 's1', text: 'x', note: () => {} });
  assert.equal(r.ok, true);
  assert.equal(sent.length, 1, '第二次才真投出去，只该有一条');
  assert.equal(calls, 2);
});
