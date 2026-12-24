/**
 * delivery-receipts.test.mjs — 浮窗投递回执三态 + 原因提示卡（2026-12-24）。
 *
 *   - 主机判定：ok:true → delivered；queued / flush-failed / timeout → unknown；
 *     其余 ok:false → failed 且带原因。
 *   - 回执行：{at, state, reason?, ok, t}；ok 继续写（= state==='delivered'），
 *     给未重开的旧窗口兜底；同 at 后写覆盖先写。
 *   - 三处写入：index.js relay / loop.js 插话（含迟到回调）/ runner.js 阻塞插话。
 *   - 窗口侧判定与提示卡行为由 scripts/check-delivery-receipts.py 守；
 *     这里把它接进 node --test，别让它变成「记得跑」。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { DELIVERY_STATES, deliveryOutcome, deliveredFile, markDelivered } from '../src/chat.js';
import { wakeSession } from '../src/timer.js';

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const PY = process.platform === 'win32' ? 'python' : 'python3';

function withHome(fn) {
  const home = mkdtempSync(join(tmpdir(), 'dsh-delivery-'));
  try {
    return fn({ DSH_HOME: home });
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
}

function readRecords(env) {
  const raw = readFileSync(deliveredFile(env), 'utf8');
  return raw.trim().split('\n').filter(Boolean).map((l) => JSON.parse(l));
}

test('deliveryOutcome：成功、未知三类、确定失败', () => {
  assert.deepEqual(deliveryOutcome({ ok: true }), { state: 'delivered', reason: null });
  assert.deepEqual(deliveryOutcome({ ok: true, reason: 'timeout' }), { state: 'delivered', reason: null },
    'ok:true 优先，已送达不记原因');
  for (const r of [
    { ok: false, reason: 'flush-failed', queued: true },
    { ok: false, reason: 'flush-failed' },
    { ok: false, reason: 'timeout' },
    { ok: false, reason: 'whatever', queued: true },
  ]) {
    assert.equal(deliveryOutcome(r).state, 'unknown', JSON.stringify(r));
  }
  assert.deepEqual(deliveryOutcome({ ok: false, reason: 'flush-failed', queued: true }),
    { state: 'unknown', reason: 'flush-failed' });
  assert.deepEqual(deliveryOutcome({ ok: false, reason: 'timeout' }),
    { state: 'unknown', reason: 'timeout' });

  for (const reason of ['no-session-controller', 'no-session-id', 'resolve-failed', 'no-target', 'boom']) {
    assert.deepEqual(deliveryOutcome({ ok: false, reason }),
      { state: 'failed', reason }, `reason=${reason}`);
  }
  assert.deepEqual(deliveryOutcome({ ok: false }), { state: 'failed', reason: 'unknown' });
  assert.deepEqual(deliveryOutcome({ ok: false, reason: '' }), { state: 'failed', reason: 'unknown' });
  assert.deepEqual(deliveryOutcome(null), { state: 'failed', reason: 'unknown' });
});

test('DELIVERY_STATES 白名单只有三态', () => {
  assert.deepEqual([...DELIVERY_STATES], ['delivered', 'failed', 'unknown']);
});

test('markDelivered：新协议字段、ok 兼容、原因必填规则', () => {
  withHome((env) => {
    markDelivered(1001, 'unknown', 'flush-failed', env);
    markDelivered(1002, 'failed', 'resolve-failed', env);
    markDelivered(1003, 'delivered', env);
    markDelivered(1004, 'unknown', undefined, env);       // failed/unknown 缺原因 → unknown
    markDelivered(1005, false, env);
    const recs = readRecords(env);
    assert.equal(recs.length, 5);
    assert.deepEqual({ ...recs[0], t: 0 }, { at: 1001, state: 'unknown', reason: 'flush-failed', ok: false, t: 0 });
    assert.deepEqual({ ...recs[1], t: 0 }, { at: 1002, state: 'failed', reason: 'resolve-failed', ok: false, t: 0 });
    assert.deepEqual({ ...recs[2], t: 0 }, { at: 1003, state: 'delivered', ok: true, t: 0 });
    assert.equal('reason' in recs[2], false, 'delivered 可省略原因');
    assert.equal(recs[3].state, 'unknown');
    assert.equal(recs[3].reason, 'unknown');
    assert.equal(recs[3].ok, false);
    // 旧布尔调用：false → failed + reason unknown；ok:false（旧窗口兜底不误当已送达）
    assert.equal(recs[4].state, 'failed');
    assert.equal(recs[4].ok, false);
    assert.equal(recs[4].reason, 'unknown');
    // 每一行都是新协议的基本形状
    for (const r of recs) {
      assert.ok(['delivered', 'failed', 'unknown'].includes(r.state));
      assert.equal(r.ok, r.state === 'delivered');
      assert.equal(typeof r.t, 'number');
      if (r.state !== 'delivered') assert.equal(typeof r.reason, 'string');
    }
  });
});

test('markDelivered：旧布尔 true、旧 env 第三参、非法 at / state 不写、写失败不抛', () => {
  withHome((env) => {
    const before = (() => { try { return readRecords(env).length; } catch { return 0; } })();
    assert.equal(markDelivered(2002, true, env), true, '旧签名 (at, ok, env)');
    const recs = readRecords(env);
    assert.equal(recs.length, before + 1);
    assert.equal(recs.at(-1).state, 'delivered');
    // 非法输入不写
    const n = recs.length;
    assert.equal(markDelivered('nope', 'delivered', null, env), false);
    assert.equal(markDelivered(0, 'delivered', null, env), false);
    assert.equal(markDelivered(2003, 'bogus', 'x', env), false);
    assert.equal(markDelivered(2003, null, 'x', env), false);
    assert.equal(readRecords(env).length, n);
  });
  // 写不进去（DSH_HOME 指向一个文件）不抛
  const dir = mkdtempSync(join(tmpdir(), 'dsh-delivery-'));
  try {
    const blocker = join(dir, 'afile');
    writeFileSync(blocker, 'x', 'utf8');
    assert.doesNotThrow(() => markDelivered(3001, 'delivered', null, { DSH_HOME: blocker }));
    assert.equal(markDelivered(3001, 'delivered', null, { DSH_HOME: blocker }), false);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('同 at 后写覆盖先写：unknown → delivered，最后一行是 delivered', () => {
  withHome((env) => {
    markDelivered(4001, 'unknown', 'timeout', env);
    markDelivered(4001, 'delivered', env);
    const recs = readRecords(env).filter((r) => r.at === 4001);
    assert.equal(recs.length, 2);
    assert.equal(recs[0].state, 'unknown');
    assert.equal(recs[1].state, 'delivered');
    assert.equal(recs[0].ok, false);
    assert.equal(recs[1].ok, true);
  });
});

test('wakeSession catch-all：followup 之后才抛 → queued → unknown；之前失败 → failed', async () => {
  // 1) resolveAgent 就抛：还没调 followup，确定没投出去 → failed
  const preCtx = { get: () => ({ resolveAgent: async () => { throw new Error('resolve boom'); } }) };
  const pre = await wakeSession(preCtx, { sessionId: 's1', text: 'hi' });
  assert.equal(pre.ok, false);
  assert.equal(pre.queued, undefined);
  assert.equal(deliveryOutcome(pre).state, 'failed');

  // 2) followup 里先入队再抛（wakeDriver 在 splice 之后抛的窄缝）：不能当 failed，要 queued → unknown
  const inbox = [];
  const postCtx = {
    get(name) {
      if (name === 'sessionController') {
        return {
          resolveAgent: async () => ({
            agent: {
              session: { id: 's1' },
              followup: (m) => { inbox.push(m); throw new Error('wakeDriver boom'); },
            },
          }),
        };
      }
      return null;
    },
  };
  const post = await wakeSession(postCtx, { sessionId: 's1', text: 'hi' });
  assert.equal(post.ok, false);
  assert.equal(post.queued, true, '已调用 followup 之后抛错必须标 queued');
  assert.equal(post.reason, 'wakeDriver boom');
  assert.equal(inbox.length, 1);
  assert.equal(deliveryOutcome(post).state, 'unknown', '已入队但结果不明 → 结果待核，不能写成失败');

  // 3) 抛错发生在 followup 之前（图片非法）→ 仍 failed
  const beforeCtx = {
    get(name) {
      if (name === 'sessionController') {
        return { resolveAgent: async () => ({ agent: { session: { id: 's1' }, followup: () => {} } }) };
      }
      return null;
    },
  };
  const before = await wakeSession(beforeCtx, {
    sessionId: 's1', text: 'x', images: [{ data: 'inline-not-allowed' }],
  });
  assert.equal(before.ok, false);
  assert.equal(before.queued, undefined);
  assert.equal(deliveryOutcome(before).state, 'failed');
});

test('index.js relay：按 deliveryOutcome 写三态，成功写 delivered，失败不标 relay-seen', () => {
  const src = readFileSync(join(ROOT, 'src', 'index.js'), 'utf8');
  const start = src.indexOf('const relayDeliver = async');
  const end = src.indexOf('const replayUnanswered = () =>', start);
  assert.ok(start >= 0 && end > start, '找不到 relayDeliver');
  const block = src.slice(start, end);
  assert.ok(/deliveryOutcome\s*\(\s*r\s*\)/.test(block), 'relay 失败分支没用 deliveryOutcome(r)');
  assert.ok(/markDelivered\(key,\s*outcome\.state,\s*outcome\.reason\)/.test(block),
    'relay 失败分支没写 state + reason');
  assert.ok(/markDelivered\(key,\s*['"]delivered['"]\)/.test(block), 'relay 成功没写 delivered');
  assert.ok(!/markDelivered\(key,\s*(true|false)\)/.test(block), '还在用旧布尔写回执');
  const failEnd = block.indexOf('markDelivered(key, outcome.state');
  const failStart = block.indexOf('if (!r?.ok)');
  assert.ok(failStart >= 0 && failStart < failEnd);
  const failBlock = block.slice(failStart, block.indexOf('return false;', failStart));
  assert.ok(!/markRelaySeen\(/.test(failBlock), '失败（含 unknown）不许 markRelaySeen');
});

test('loop.js 插话：按 after 三态落盘；迟到成功 / 确定失败 / 仍未知分别处理', () => {
  const src = readFileSync(join(ROOT, 'src', 'loop.js'), 'utf8');
  const start = src.indexOf('④ 用户插话');
  const end = src.indexOf('④.5 没人在看就收工', start);
  assert.ok(start >= 0 && end > start, '找不到插话那段');
  const block = src.slice(start, end);
  assert.ok(block.includes('deliveryOutcome('), '插话没走 deliveryOutcome');
  assert.ok(/markDelivered\(said\.at,\s*outcome\.state,\s*outcome\.reason\)/.test(block),
    '失败后没按 outcome 写 state + reason');
  assert.ok(!/markDelivered\(said\.at,\s*ok\)/.test(block), '还在用布尔 ok 写当拍回执');
  assert.ok(!/markDelivered\(said\.at,\s*lateOk\)/.test(block), '还在用布尔 lateOk 写迟到回执');
  // 迟到回调：仍 unknown 也要写 unknown（不落 failed），成功才 relay-seen，失败才回队
  const lateStart = block.indexOf('onLate:');
  const lateEnd = block.indexOf('\n        });', lateStart);
  assert.ok(lateEnd > lateStart, '找不到 onLate 的结尾');
  const lateBlock = block.slice(lateStart, lateEnd);
  assert.ok(/deliveryOutcome\(\{\s*ok:\s*Boolean\(late\?\.ok\)/.test(lateBlock), '迟到回调没走 deliveryOutcome');
  assert.ok(lateBlock.includes('queued: Boolean(late?.queued)'), '迟到回调丢了 queued（入队后抛错会被误当失败）');
  assert.ok(/if\s*\(outcome\.state === 'unknown'\)/.test(lateBlock), '迟到仍未知没有单独分支');
  assert.ok(/markDelivered\(said\.at,\s*'unknown',\s*outcome\.reason\)/.test(lateBlock),
    '迟到仍未知没写 unknown');
  assert.ok(lateBlock.indexOf("if (outcome.state === 'unknown')") < lateBlock.indexOf('markRelaySeen(said.at)'),
    'unknown 分支必须在 markRelaySeen 之前返回');
  assert.ok(/if\s*\(outcome\.state === 'delivered'\)/.test(lateBlock), '迟到成功分支缺失');
  assert.ok(lateBlock.includes('markRelaySeen(said.at)'), '迟到成功没标 relay-seen');
  assert.ok(lateBlock.includes('queue.unshift(said)'), '迟到确定失败没回队');
  // 当拍：delivered 只标 seen；unknown 不重投不标 seen；失败才回队。
  // 2026-12-24 晚补：queued 必须从 wake() 一路带到 interjectAftermath / deliveryOutcome，
  // 否则「followup/steer 后抛错」会被 after 判成 requeue 并重投。
  assert.ok(block.includes('interjectAftermath({ ok, reason: lastWakeReason, queued: lastWakeQueued })'),
    '当拍 interjectAftermath 丢了 queued');
  assert.ok(block.includes('deliveryOutcome({ ok: Boolean(ok), reason: lastWakeReason, queued: lastWakeQueued })'),
    '当拍 deliveryOutcome 丢了 queued');
  const wakeStart = src.indexOf('async function wake(text,');
  const wakeEnd = src.indexOf('const ticker = startTicker(', wakeStart);
  assert.ok(wakeStart >= 0 && wakeEnd > wakeStart, '找不到 wake()');
  const wakeBlock = src.slice(wakeStart, wakeEnd);
  assert.ok(wakeBlock.includes('lastWakeQueued = Boolean(r?.queued);'), 'wake() 没把 r.queued 存下来');
  assert.ok(wakeBlock.includes('(lastWakeQueued || r?.reason === \'flush-failed\') ? \'unknown\' : \'failed\''),
    'wake() 的 lastWakeOutcome 没认 queued');
  assert.ok(block.includes("if (after === 'delivered')"), '缺 delivered 分支');
  assert.ok(block.includes("else if (after === 'unknown')"), '缺 unknown 分支');
  assert.ok(block.includes('queue.unshift(said)'), '确定失败没放回队首');
});

test('runner.js 阻塞插话：回执写 delivered', () => {
  const src = readFileSync(join(ROOT, 'src', 'runner.js'), 'utf8');
  const i = src.indexOf('const interjectNow = async');
  const j = src.indexOf('const deadline = ', i);
  const block = src.slice(i, j > i ? j : i + 4000);
  assert.ok(block.includes("markDelivered(at, 'delivered')"), '阻塞插话没写 delivered');
  assert.ok(!block.includes('markDelivered(at, true)'), '还在用旧布尔写阻塞插话回执');
  assert.ok(block.includes('markRelaySeen(at)'), '阻塞插话仍要标 relay-seen');
});

test('窗口侧：scripts/check-delivery-receipts.py（纯函数 + 源码守卫 + FakeWin）', { skip: !(spawnSync(PY, ['-c', 'import sys'], { encoding: 'utf8' }).status === 0) && '没有 python' }, () => {
  const r = spawnSync(PY, [join('scripts', 'check-delivery-receipts.py')], {
    cwd: ROOT,
    encoding: 'utf8',
    timeout: 60_000,
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
  });
  assert.equal(r.status, 0, (r.stderr || '') + (r.stdout || ''));
  assert.match(r.stdout, /all passed/);
});
