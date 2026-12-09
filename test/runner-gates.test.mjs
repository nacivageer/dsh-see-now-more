/**
 * runner-gates.test.mjs — 两条「不该起采集」的闸门（2026-12-09 第三轮交叉审计）。
 *
 * 1. 总开关 `enabled:false` 时，`listenOnly()` 以前仍会给血条起 gdigrab（同一个坑
 *    `startLiftCapture` 在 P0-1 已经堵了，血条这一路漏了）。
 * 2. `start()` 在 `await pickEngine()` 那 0.3–2.5 秒里被收工：以前恢复后照原样 spawn，
 *    用户说不看了、屏幕还在被采。
 *
 * 全部用假采集（`spawnCapture` / `pickEngine` 钩子），不开屏、不碰真 ffmpeg。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

process.env.DSH_HOME = mkdtempSync(join(tmpdir(), 'dsh-see-gates-'));

const { createRunner } = await import('../src/runner.js');

function fakeCapture() {
  const calls = [];
  const spawn = (opts) => {
    let resolveDone;
    const done = new Promise((res) => { resolveDone = res; });
    calls.push({ opts, done });
    return { stop() { resolveDone({ frames: 0, ms: 0 }); }, done };
  };
  return { calls, spawn };
}

test('总开关关着：进仅监听也不给血条起采集', async () => {
  const cap = fakeCapture();
  const runner = createRunner({
    bloodbar: { region: { x: 0, y: 0, w: 8, h: 4 } },
    spawnCapture: cap.spawn,
    mode: 'vision',
    log: () => {},
  });
  runner.setEnabled(false);
  await runner.listenOnly({ audio: false });
  assert.equal(cap.calls.length, 0, '屏幕读取关着时不许为血条起 gdigrab');
  assert.equal(runner.status().bloodbar.capturing, false);
  runner.stop();
});

test('探测期间被收工：这次启动作废，一根采集都不起', async () => {
  const cap = fakeCapture();
  let release;
  const gate = new Promise((res) => { release = res; });
  const runner = createRunner({
    spawnCapture: cap.spawn,
    pickEngine: async () => { await gate; return 'gdigrab'; },
    mode: 'vision',
    log: () => {},
  });
  const started = runner.start({ src: { kind: 'screen' } });
  await new Promise((r) => setTimeout(r, 20));
  runner.stop();
  release();
  const r = await started;
  assert.equal(r.ok, false);
  assert.equal(r.reason, 'stopped');
  assert.equal(cap.calls.length, 0, '收工之后不许再把采集进程起回来');
  assert.equal(runner.status().running, false);
});
