/**
 * ocr-fifo.test.mjs — sidecar 应答配对的单测（Kimi 交叉审计第 1 条）。
 *
 * 这里不跑真 Python：`spawnFn` 注入一个假 sidecar，只验 Node 侧队列——
 * 「超时 / 丢帧之后，迟到的那一行有没有被吃掉，后面的结果会不会整体错位一帧」。
 * 真 sidecar 的端到端链在 `ocr.test.mjs`，那组依赖 winrt。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';

import { startOcr, OCR_ABANDONED_LIMIT } from '../src/ocr.js';

const W = 2;
const H = 2;
const FRAME = Buffer.alloc(W * H * 4, 1);

function fakeSidecar() {
  const child = new EventEmitter();
  child.stdout = new EventEmitter();
  child.stdout.setEncoding = () => {};
  child.stderr = new EventEmitter();
  child.stderr.setEncoding = () => {};
  child.stdin = new EventEmitter();
  child.stdin.frames = [];
  child.stdin.write = (buf) => { child.stdin.frames.push(buf); return true; };
  child.stdin.end = () => {};
  child.kill = () => {};
  // 模拟 sidecar 回一行：严格一帧一行
  child.reply = (obj) => child.stdout.emit('data', `${JSON.stringify(obj)}\n`);
  return child;
}

function make({ timeoutMs = 5000 } = {}) {
  const child = fakeSidecar();
  const o = startOcr({ w: W, h: H, python: 'fake-python', timeoutMs, spawnFn: () => child });
  return { o, child };
}

test('ocr：一帧超时后，迟到的那行被占位吞掉，下一帧仍配给自己', async () => {
  const { o, child } = make({ timeoutMs: 25 });

  const p1 = o.recognize(FRAME);
  await assert.rejects(p1, /ocr-timeout/);

  const p2 = o.recognize(FRAME);
  assert.equal(child.stdin.frames.length, 2, '两帧都应该写给 sidecar');

  // 第 1 行是 p1 迟到的应答：不能落到 p2 头上
  child.reply({ text: 'frame-1', cur: 1, max: 2, ms: 1 });
  await new Promise((r) => setTimeout(r, 5));
  child.reply({ text: 'frame-2', cur: 2, max: 3, ms: 1 });

  const out = await p2;
  assert.equal(out.text, 'frame-2', 'p2 拿到了上一帧的结果 = 审计里的错位一帧');
  o.stop();
});

test('ocr：连续两帧超时，第三帧仍拿回自己的结果', async () => {
  const { o, child } = make({ timeoutMs: 20 });

  await assert.rejects(o.recognize(FRAME), /ocr-timeout/);
  await assert.rejects(o.recognize(FRAME), /ocr-timeout/);

  const p3 = o.recognize(FRAME);
  child.reply({ text: 'late-1' });
  child.reply({ text: 'late-2' });
  child.reply({ text: 'frame-3' });

  const out = await p3;
  assert.equal(out.text, 'frame-3');
  o.stop();
});

test('ocr：超过三帧在飞时丢最旧的活请求，后面的响应仍按帧对齐', async () => {
  const { o, child } = make();

  const p1 = o.recognize(FRAME);
  const p2 = o.recognize(FRAME);
  const p3 = o.recognize(FRAME);
  const p4 = o.recognize(FRAME);

  // 第 4 帧进来时队列里已有 3 条活请求：丢最旧的 p1（不是最新的 p3）
  await assert.rejects(p1, /ocr-busy/);
  assert.equal(child.stdin.frames.length, 4, '被丢弃的帧也已经写给 sidecar 了');

  for (let i = 1; i <= 4; i += 1) child.reply({ text: `frame-${i}` });
  const outs = await Promise.all([p2, p3, p4]);
  assert.deepEqual(outs.map((x) => x.text), ['frame-2', 'frame-3', 'frame-4']);
  o.stop();
});

test('ocr：sidecar 卡住不回行，占位堆到上限就判死并杀进程', async () => {
  // 这条对应 GLM 复核指出的边界：卡住但不退出的 sidecar 不会触发 close，
  // 占位会一秒一个地涨；上限之后必须有人判死，否则队列只增不减。
  const child = fakeSidecar();
  let killed = 0;
  child.kill = () => { killed += 1; };
  const o = startOcr({ w: W, h: H, python: 'fake-python', timeoutMs: 5, spawnFn: () => child });

  for (let i = 0; i <= OCR_ABANDONED_LIMIT; i += 1) {
    await assert.rejects(o.recognize(FRAME), /ocr-timeout/);
  }
  assert.equal(killed, 1, '越过上限要杀子进程（不然它一直占着一个 Python）');

  // 判死之后不再收帧，立刻以 ocr-hung 拒绝（不写进 sidecar，也就不再新增占位）
  const before = child.stdin.frames.length;
  await assert.rejects(o.recognize(FRAME), (e) => e.code === 'ocr-hung');
  assert.equal(child.stdin.frames.length, before, '判死之后不许再往 sidecar 写帧');
  o.stop();
});

test('ocr：stdin 异步 error（EPIPE）不再从 libuv 回调里逃出去', async () => {
  // 写 pipe 失败是异步 'error'，recognize 里的 try/catch 抓不到；没有监听者时
  // 这种 error 会从事件回调里抛出去，打包后的宿主会整只挂掉。
  const { o, child } = make();
  const p = o.recognize(FRAME);
  child.stdin.emit('error', new Error('EPIPE'));
  await assert.rejects(p, /EPIPE/);
  // 已经判死：后续请求直接拒绝，不再往坏掉的管道里写
  const before = child.stdin.frames.length;
  await assert.rejects(o.recognize(FRAME), /EPIPE/);
  assert.equal(child.stdin.frames.length, before);
  o.stop();
});
