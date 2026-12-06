/**
 * `/seenowmore` 命令（2026-12-06）。
 *
 * 为什么测：
 * 1. 命令名必须是 `seenowmore` —— 本仓和上游可能装在同一台机器上，`seen` 撞车会让
 *    `/` 菜单里只剩一个。
 * 2. `on` 的调用顺序是契约：总开关 → 开窗 → 显示 → 起采集 → 起循环 → 告诉模型。
 *    少一步、顺序反了，用户看到的就是「窗开了但没采集」或「模型不知道眼睛开了」。
 * 3. `off` 不关窗 —— 本仓的窗是聊天窗，`relayTick` 仍要接手窗里的输入。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  createSeenowCommand,
  registerSeenowCommand,
  COMMAND_NAME,
  START_NOTE,
  STOP_NOTE,
} from '../src/command.js';

const AGENT = { session: { header: { id: 'session-x' } } };

function fakeDeps(overrides = {}) {
  const calls = [];
  const deps = {
    log: () => {},
    setScreenEnabled: (on) => { calls.push(`gate:${on}`); return { enabled: on, saved: true }; },
    openWindow: async () => { calls.push('open'); return { ok: true, already: false }; },
    setWindowHidden: (hidden) => calls.push(`hidden:${hidden}`),
    startCapture: async () => { calls.push('start'); return { ok: true }; },
    ensureLoop: (owner) => { calls.push(`loop:${owner}`); return { state: () => ({}) }; },
    notifyAgent: async (sid) => { calls.push(`note:${sid}`); return { ok: true }; },
    statusText: () => 'STATUS',
    ...overrides,
  };
  return { deps, calls };
}

test('命令名是 seenowmore（不跟上游客 seenow 撞车）', () => {
  assert.equal(COMMAND_NAME, 'seenowmore');
});

test('on：总开关 → 开窗 → 显示 → 采集 → 循环 → 告诉模型', async () => {
  const { deps, calls } = fakeDeps();
  const cmd = createSeenowCommand(deps);
  const r = await cmd.handler({ rawInput: '', agent: AGENT });
  assert.equal(r.kind, 'success');
  assert.deepEqual(calls, [
    'gate:true',
    'open',
    'hidden:false',
    'start',
    'loop:session-x',
    'note:session-x',
  ]);
});

test('off：只关总开关并告诉模型；不关窗', async () => {
  const { deps, calls } = fakeDeps();
  const cmd = createSeenowCommand(deps);
  const r = await cmd.handler({ rawInput: 'off', agent: AGENT });
  assert.equal(r.kind, 'success');
  assert.deepEqual(calls, ['gate:false', 'note:session-x']);
  assert.match(r.text, /屏幕读取已关/);
});

test('status / show / hide 走各自的依赖', () => {
  const { deps, calls } = fakeDeps();
  const cmd = createSeenowCommand(deps);
  assert.deepEqual(cmd.handler({ rawInput: 'status', agent: AGENT }), { kind: 'success', text: 'STATUS' });
  assert.deepEqual(cmd.handler({ rawInput: 'show', agent: AGENT }), { kind: 'success', text: '已让悬浮窗显示出来。' });
  assert.deepEqual(cmd.handler({ rawInput: 'hide', agent: AGENT }), { kind: 'success', text: '已把悬浮窗藏起来（采集照常）。' });
  assert.deepEqual(calls, ['hidden:false', 'hidden:true']);
});

test('未知参数回用法；开窗 / 采集失败回错误', async () => {
  const { deps } = fakeDeps();
  const cmd = createSeenowCommand(deps);
  assert.equal(cmd.handler({ rawInput: 'nope', agent: AGENT }).kind, 'error');

  const openFail = createSeenowCommand(fakeDeps({
    openWindow: async () => ({ ok: false, reason: 'no-python' }),
  }).deps);
  assert.equal((await openFail.handler({ rawInput: '', agent: AGENT })).kind, 'error');

  const startFail = createSeenowCommand(fakeDeps({
    startCapture: async () => ({ ok: false, error: 'ffmpeg missing' }),
  }).deps);
  assert.equal((await startFail.handler({ rawInput: '', agent: AGENT })).kind, 'error');
});

test('registerSeenowCommand：没有 commands 服务就安静跳过，有就注册', () => {
  assert.equal(registerSeenowCommand({ get: () => undefined }, {}), null);

  let registered = null;
  const ctx = {
    get: (name) => (name === 'commands'
      ? { register: (def) => { registered = def; return () => {}; } }
      : undefined),
  };
  const dispose = registerSeenowCommand(ctx, {});
  assert.equal(typeof dispose, 'function');
  assert.equal(registered.name, 'seenowmore');
  assert.equal(registered.description.includes('/seenowmore'), true);
});

test('NOTE 文案用 /seenowmore，不用上游的 /seenow', () => {
  assert.match(START_NOTE, /\/seenowmore/);
  assert.match(STOP_NOTE, /\/seenowmore/);
  assert.equal(/\/seenow(?!more)/.test(STOP_NOTE), false);
});
