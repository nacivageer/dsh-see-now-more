/**
 * wake-flush.test.mjs — P2-6：`sessions.flush()` 失败不能当叫醒成功。
 *
 * `agent.followup()` 只把消息放进收件箱，`sessions.flush()` 才真正推进会话。
 * 以前 `flushed` 字段全仓库没人读，flush 返回 false 时 `wakeSession` 仍报 ok:true，
 * `wakeWithRetry` 不重试 —— 用户侧就是"它没反应"。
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

test('wakeWithRetry：第一次 flush 失败会重试，第二次成功', async () => {
  const { ctx, sent } = rig({ flushes: [false, true] });
  const r = await wakeWithRetry({ ctx, sessionId: 's1', text: 'x', note: () => {} });
  assert.equal(r.ok, true);
  assert.equal(r.flushed, true);
  assert.equal(sent.length, 2, 'flush 失败后没有重试');
});
