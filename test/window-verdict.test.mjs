/**
 * window-verdict.test.mjs — 「窗没了」到底是用户关的，还是被杀 / 重开（2026-12-06）。
 *
 * 现场：`node bin/see-window.mjs --force` 重开窗，旧进程一死，常驻循环就判 `window-closed`
 * → 落一条「用户关它就是在说『不看了』」的挂断 + `hangUp()`，之后 `watch` 一律被硬闸拦。
 * 照文档重开一次窗，这个会话就再也回不来了。
 *
 * 区分靠**窗自己留的字条**（`window-bye.json`，`window.py` 的 `_close()` 里写）：
 *   - 有字条 = 用户点的 ✕ → `closed`（照旧挂断）
 *   - 没字条 = 被杀 / 崩 / `--force` 重开 → `gone`（停采集，**不挂断**，下一条 watch 能开回来）
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { windowVerdict, WINDOW_GONE_TICKS } from '../src/loop.js';
import { takeWindowBye } from '../src/window.js';

// ---- 判定 ----

test('用户点 ✕（有字条）：马上判 closed，照旧挂断', () => {
  assert.equal(windowVerdict({
    wasOpen: true, alive: false, pidAlive: false, goneTicks: 1, closedByUser: true,
  }), 'closed');
});

test('没字条（被杀 / 崩 / --force 重开）：先不判，够拍数判 gone', () => {
  const base = { wasOpen: true, alive: false, pidAlive: false, closedByUser: false };
  assert.equal(windowVerdict({ ...base, goneTicks: 1 }), null, '刚没的那一拍别急着判');
  assert.equal(windowVerdict({ ...base, goneTicks: WINDOW_GONE_TICKS - 1 }), null);
  assert.equal(windowVerdict({ ...base, goneTicks: WINDOW_GONE_TICKS }), 'gone');
});

test('进程还在、心跳断了：stalled 也要够拍数', () => {
  const base = { wasOpen: true, alive: false, pidAlive: true };
  assert.equal(windowVerdict({ ...base, goneTicks: 1 }), null);
  assert.equal(windowVerdict({ ...base, goneTicks: WINDOW_GONE_TICKS }), 'stalled');
});

test('窗没开过 / 还活着：一律不判（别把"开不起来"当成用户关窗）', () => {
  assert.equal(windowVerdict({ wasOpen: false, alive: false, pidAlive: false, goneTicks: 9 }), null);
  assert.equal(windowVerdict({ wasOpen: true, alive: true, pidAlive: false, goneTicks: 9 }), null);
});

test('重开那一两秒：窗回来了，goneTicks 清零后不再判', () => {
  // 模拟 --force：第一拍看见没了（不判），第二拍新窗已经活着
  assert.equal(windowVerdict({ wasOpen: true, alive: false, pidAlive: false, goneTicks: 1 }), null);
  assert.equal(windowVerdict({ wasOpen: true, alive: true, pidAlive: true, goneTicks: 2 }), null);
});

// ---- 字条本身 ----

function byeHome(at) {
  const home = mkdtempSync(join(tmpdir(), 'see-bye-'));
  mkdirSync(join(home, 'see-now'), { recursive: true });
  const p = join(home, 'see-now', 'window-bye.json');
  if (at !== null) writeFileSync(p, JSON.stringify({ at, why: 'user-close' }), 'utf8');
  return { env: { DSH_HOME: home }, path: p };
}

test('takeWindowBye：刚写的字条认，而且读一次就删掉', () => {
  const { env, path } = byeHome(Date.now());
  assert.equal(takeWindowBye({ env }), true);
  assert.equal(existsSync(path), false, '不该留着：15 秒内再来一次崩溃会被误读成用户关窗');
  assert.equal(takeWindowBye({ env }), false, '第二次读不到 = 不是用户关的');
});

test('takeWindowBye：过期字条不算用户关窗（也要删掉）', () => {
  const { env, path } = byeHome(Date.now() - 120_000);
  assert.equal(takeWindowBye({ env }), false);
  assert.equal(existsSync(path), false);
});

test('takeWindowBye：没有字条 / 坏 JSON 都不抛', () => {
  const { env } = byeHome(null);
  assert.equal(takeWindowBye({ env }), false);
  const broken = byeHome(0);
  writeFileSync(broken.path, '{不是 json', 'utf8');
  assert.equal(takeWindowBye({ env: broken.env }), false);
});
