/**
 * binding.test.mjs — 「哪个会话驱动这扇窗，绑定就归谁」（2026-12-06）。
 *
 * 现场：DSH 重启之后会话 id 变了（重启前 `session-70943a4a…` → 重启后 `session-5a481e11…`），
 * 而 `~/.dsh/see-now.json` 的 `session` 还指着旧的。新会话的 `say` 被「别的会话」的闸
 * 静默丢掉 —— 窗里既没气泡也没声音，只有一行日志。
 *
 * 入口按钮早就是这个口径（`src/open-window.js`：从哪个会话点开窗就绑哪个），
 * 工具这边补上同一套判断。这里只钉纯函数：什么时候该抢、什么时候不许抢。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { shouldAdoptBinding, ADOPT_ACTIONS } from '../src/binding.js';

const A = 'session-aaaa';
const B = 'session-bbbb';

test('空闲时：起画面 / 起采集 / 起耳朵都把绑定改成调用方', () => {
  for (const action of ['watch', 'start', 'listen']) {
    assert.equal(shouldAdoptBinding({ action, caller: B, bound: A, loopRunning: false }), true, action);
  }
});

test('已经是它的：不动（不算 changed，免得每拍写一次盘）', () => {
  assert.equal(shouldAdoptBinding({ action: 'watch', caller: A, bound: A, loopRunning: true }), false);
});

test('窗正被另一个会话用着：不许抢', () => {
  assert.equal(shouldAdoptBinding({ action: 'watch', caller: B, bound: A, loopRunning: true }), false);
});

test('循环在跑但没绑定：仍然归调用方', () => {
  assert.equal(shouldAdoptBinding({ action: 'watch', caller: B, bound: null, loopRunning: true }), true);
});

test('看一眼不算：status / peek / say / restart / crop 都不改归属', () => {
  for (const action of ['status', 'peek', 'say', 'restart', 'crop', 'pointer', 'bloodbar']) {
    assert.equal(shouldAdoptBinding({ action, caller: B, bound: A, loopRunning: false }), false, action);
  }
  assert.deepEqual([...ADOPT_ACTIONS], ['watch', 'start', 'listen', 'window']);
});

test('window：只有 show:true 才算"开窗"', () => {
  assert.equal(shouldAdoptBinding({ action: 'window', show: true, caller: B, bound: A, loopRunning: false }), true);
  assert.equal(shouldAdoptBinding({ action: 'window', show: false, caller: B, bound: A, loopRunning: false }), false,
    '把窗藏起来不是开窗');
  assert.equal(shouldAdoptBinding({ action: 'window', show: undefined, caller: B, bound: A, loopRunning: false }), false,
    '不带 show 只是问状态');
});

test('拿不到调用方会话：不猜', () => {
  assert.equal(shouldAdoptBinding({ action: 'watch', caller: '', bound: A, loopRunning: false }), false);
  assert.equal(shouldAdoptBinding({ action: 'watch', caller: null, bound: A, loopRunning: false }), false);
  assert.equal(shouldAdoptBinding({ action: 'watch', bound: A, loopRunning: false }), false);
});

test('动作名大小写不敏感（route 里已经小写化，这里兜一层）', () => {
  assert.equal(shouldAdoptBinding({ action: 'WATCH', caller: B, bound: A, loopRunning: false }), true);
});
