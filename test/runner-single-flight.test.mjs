/**
 * runner-single-flight.test.mjs — P0-3：`start()` 单飞。
 *
 * 背景（2026-12-09 审计）：`start()` 里 `if (running)` 在开头，`running = true` 在 100 多行后，
 * 中间隔着 `await pickScreenEngine()`。同一 tick 的两路调用都能通过 `if (running)`，
 * 各 spawn 一根管道；后一根覆盖 `run`，前一根成孤儿（停不下来、白烧 CPU）。
 *
 * 复用「开窗单飞」那一套做法：并发两路只许 spawn 一次，且结束之后闸要放开。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

process.env.DSH_HOME = mkdtempSync(join(tmpdir(), 'dsh-see-start-once-'));

const { createRunner } = await import('../src/runner.js');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 假采集：记录每次 spawn；`stop()` 只记标记，不 resolve done（避免多余 teardown）。 */
function fakeCapture() {
  const calls = [];
  const spawn = (opts) => {
    const h = { opts, stopped: false, stop() { h.stopped = true; } };
    h.done = new Promise(() => {});
    calls.push(h);
    return h;
  };
  return { calls, spawn };
}

function mk(cap, extra = {}) {
  return createRunner({
    mode: 'vision',
    graceSec: 0,
    log: () => {},
    spawnCapture: cap.spawn,
    // 让 await pickScreenEngine 真的挂一会儿：没有这个窗口，两路调度顺序撞不出来
    pickEngine: async () => { await sleep(30); return 'gdigrab'; },
    // 按窗口抓的探测别真跑：这台机器上 windows_capture 装没装不该决定用例走向
    resolveWgc: () => ({ ok: true, python: 'python.exe', script: 'wgc_capture.py' }),
    ...extra,
  });
}

test('同一 tick 两次 start：只 spawn 一路，后到的那一路回 starting', async () => {
  const cap = fakeCapture();
  const runner = mk(cap);

  const [a, b] = await Promise.all([
    runner.start({ src: { kind: 'screen' } }),
    runner.start({ src: { kind: 'screen' } }),
  ]);

  assert.equal(cap.calls.length, 1, `起了 ${cap.calls.length} 路采集（单飞没生效）`);
  assert.equal([a, b].filter((x) => x?.started).length, 1);
  const late = [a, b].find((x) => !x?.started);
  assert.equal(late?.starting, true, '后到的那一路没有回 starting');
  assert.equal(late?.already, true);

  runner.stop();
  assert.equal(cap.calls[0].stopped, true, 'stop 之后采集没停干净');
  assert.equal(runner.status().running, false);

  // 闸要能放开：停完再开必须真的再起一根，不能一直回 already
  const again = await runner.start({ src: { kind: 'screen' } });
  assert.equal(again.started, true);
  assert.equal(cap.calls.length, 2);
  runner.stop();
});

test('起采集失败（窗口找不到）：starting 要释放，下一次仍会尝试', async () => {
  const cap = fakeCapture();
  const runner = mk(cap, {
    probeWindowFn: () => ({ ok: false, reason: 'not-found', detail: '没这个窗口' }),
  });

  const one = await runner.start({ src: { kind: 'window', title: '不存在' } });
  const two = await runner.start({ src: { kind: 'window', title: '不存在' } });

  assert.equal(one.ok, false);
  assert.equal(two.ok, false);
  assert.equal(two.starting, undefined, '第二次仍被当成"正在起"，说明占位没在 finally 里释放');
  assert.equal(cap.calls.length, 0);
});
