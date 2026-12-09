/**
 * runner-wgc-watch.test.mjs — P0-2：WGC 首帧超时定时器必须跟着 teardown 一起死。
 *
 * 背景（2026-12-09 审计）：`start({src:{kind:'window'}})` 起了一个 6 秒的首帧超时，
 * 超时回调只判 `pipeline === p && frames === 0`。而 `teardown()` **刻意不清 `pipeline`**
 * （要留着把队列里剩的图发完）—— 于是「用户关窗挂断」之后 6 秒，这个钟仍然满足条件，
 * 会 teardown + `start(screen)`，而 `start()` 里 `hungUp = false` 又把挂断复位。
 * 实机表现：关掉的窗 6 秒后自己回来/采集复活。
 *
 * 这里用假采集把两件事钉住：
 *   1. 挂断后超时到点，不许再起第二路采集，`hungUp` 保持；
 *   2. 没挂断时，超时仍按设计改抓屏幕（别为了修 1 把原功能修掉）。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

process.env.DSH_HOME = mkdtempSync(join(tmpdir(), 'dsh-see-wgc-watch-'));

const { createRunner } = await import('../src/runner.js');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 假采集：`done` 永不 resolve —— 模拟"进程还活着、只是没出帧"。 */
function fakeCapture() {
  const calls = [];
  const spawn = (opts) => {
    const h = { opts, launched: true, stopped: false, stop() { h.stopped = true; } };
    h.done = new Promise(() => {});
    calls.push(h);
    return h;
  };
  return { calls, spawn };
}

function mk(cap, extra = {}) {
  return createRunner({
    mode: 'vision',          // 别让 start 顺手把耳朵拉起来
    graceSec: 0,
    log: () => {},
    spawnCapture: cap.spawn,
    spawnWindowCapture: cap.spawn,
    // 按窗口抓的三段全部假掉：测试机上没有 6 秒可等的真 WGC 会话
    resolveWgc: () => ({ ok: true, python: 'python.exe', script: 'wgc_capture.py' }),
    probeWindowFn: () => ({ ok: true, hwnd: 1, title: '某个窗口' }),
    wgcFirstFrameMs: 40,
    ...extra,
  });
}

test('挂断后首帧超时到点：不再改抓屏幕、hungUp 保持', async () => {
  const cap = fakeCapture();
  const runner = mk(cap);

  const out = await runner.start({ src: { kind: 'window', title: '某个窗口' } });
  assert.equal(out.started, true);
  assert.equal(cap.calls.length, 1);
  assert.equal(runner.status().running, true);

  runner.hangUp();
  assert.equal(runner.isHungUp(), true);
  assert.equal(runner.status().running, false);

  await sleep(150);
  assert.equal(cap.calls.length, 1, '挂断后首帧超时仍起了第二路采集（定时器没清 / 回调没守卫）');
  assert.equal(runner.isHungUp(), true, 'start() 把 hungUp 复位了');
  assert.equal(runner.status().running, false);
});

test('没挂断时首帧超时仍按设计改抓屏幕', async () => {
  const cap = fakeCapture();
  const runner = mk(cap, { pickEngine: async () => 'gdigrab' });

  await runner.start({ src: { kind: 'window', title: '某个窗口' } });
  assert.equal(cap.calls.length, 1);

  await sleep(150);
  assert.equal(cap.calls.length, 2, '首帧超时没有改抓屏幕（原功能被修掉了）');
  assert.equal(cap.calls[1].opts.source.kind, 'screen');
  assert.equal(cap.calls[0].stopped, true, '旧的那一路没有停');

  runner.stop();
  assert.equal(cap.calls[1].stopped, true);
});
