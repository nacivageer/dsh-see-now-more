/**
 * audit-false-positives.test.mjs — Kimi 交叉审计里「判为误报」那几条的回归面（2026-12-09）。
 *
 * 为什么单独一组：这些路径当时确认「不是 bug」，但审计模型的说法都很有迷惑性
 * （越界、泄漏、每次循环都 push）。没有测试守着，下次重构很容易顺手改成真问题，
 * 或者被人照着误报复述一遍又改回去。
 *
 * 对照表（报告 `docs/tasks/kimi-cross-audit-2026-12-09.md`「被否掉的高置信」）：
 *   capture.js window 分支 → windowCaptureArgs 用例 + 既有 window-source.test.mjs
 *   cuts.js 小宽度越界     → 本文件（真跑 gridRgb）
 *   cuts.js hsv 复用缓冲   → 本文件（pipeline 落盘前复制）
 *   listen.js drain 重入   → 本文件（先判 busy 再置 busy）
 *   loop.js race 超时      → 本文件（timer unref）
 *   restart-bye/hello meta → 本文件（结构）+ restart-bye.test.mjs（rename 失败行为）
 *   text-stream 每行 push  → 本文件（push 在逐行循环之外）
 *   window.js errFd 泄漏   → 本文件（存活分支也必须 close）
 *   ocr.js pop 丢最新      → test/ocr-fifo.test.mjs（超时后迟到行被吞、下一帧拿自己的结果）
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { gridRgb } from '../src/cuts.js';
import { windowCaptureArgs } from '../src/capture-window.js';

const src = (name) => readFileSync(fileURLToPath(new URL(`../src/${name}`, import.meta.url)), 'utf8');

test('cuts：width < 64 的小帧也不越界（gridRgb 的取整索引）', () => {
  const w = 40;
  const h = 30;
  const rgb = new Float32Array(w * h * 3).fill(100);
  const out = new Float32Array(64 * 36 * 3);
  assert.doesNotThrow(() => gridRgb(rgb, w, h, out));
  for (const v of out) {
    // 越界会读到 undefined，写进 Float32Array 就是 NaN
    assert.ok(Number.isFinite(v) && v >= 0 && v <= 255, `网格值越界：${v}`);
  }
});

test('capture：window 源走 sidecar argv，不拼 ffmpeg 参数', () => {
  const argv = windowCaptureArgs({
    python: 'py.exe', script: 'wgc_capture.py', source: { title: '某个窗口' }, size: [1280, 720], fps: 5,
  });
  assert.equal(argv[0], 'py.exe');
  assert.ok(argv.includes('--title'), argv.join(' '));
  assert.equal(argv.some((a) => /gdigrab|ddagrab|video_size/.test(a)), false, argv.join(' '));

  // 接线：capture.js 给了 argv 就用 argv（完全跳过 captureArgs 的 sourceArgs 分支）
  assert.match(src('capture.js'), /Array\.isArray\(argv\) && argv\.length/);
  // 接线：按窗口抓那条路确实把 argv 交给 spawnFrames
  assert.match(src('capture-window.js'), /spawnFrames\(\{[\s\S]*?argv,/);
});

test('pipeline：落盘的 hsv 是复制快照，不是 scorer 的复用缓冲', () => {
  assert.match(src('pipeline.js'), /hsv: Float32Array\.from\(r\.hsv\)/);
  // scorer 自己返回的 prevHsv 也是复制出来的
  assert.match(src('cuts.js'), /const prevHsv = prev \? Float32Array\.from\(prev\) : null;/);
});

test('text-stream：textSpans 每帧只在逐行循环外 push 一次', () => {
  const s = src('text-stream.js');
  const push = s.indexOf('textSpans.push(');
  const loop = s.indexOf('for (const raw of lines)');
  assert.ok(push > 0, '找不到 textSpans.push');
  assert.ok(loop > push, 'push 必须先在循环外发生：push 在循环里就成了"每行一条"');
});

test('listen：drain 先判 busy 再置 busy（不可重入）', () => {
  const s = src('listen.js');
  const guard = s.indexOf('if (busy || !transcriber) return;');
  const set = s.indexOf('busy = true;', guard);
  assert.ok(guard > 0, '找不到 drain 的 busy 守卫');
  assert.ok(set > guard, '置 busy 必须在守卫之后');
});

test('loop：叫醒超时的 timer 要 unref，不拦进程退出', () => {
  const s = src('loop.js');
  const timer = s.indexOf('setTimeout(() => res({ timeout: true }), WAKE_TIMEOUT_MS)');
  const unref = s.indexOf('t.unref?.()', timer);
  assert.ok(timer > 0, '找不到叫醒超时的 timer');
  assert.ok(unref > timer && unref - timer < 120, '超时 timer 必须 unref（审计误报项）');
});

test('window.js：fd 在「窗活着」分支也会关（误报：只在 dead 分支关）', () => {
  const s = src('window.js');
  const wait = s.indexOf('const dead = await waitExit(child, settleMs);');
  const close = s.indexOf('closeSync(errFd)', wait);
  const branch = s.indexOf('if (dead) {', wait);
  assert.ok(wait > 0 && close > wait, '找不到 waitExit/closeSync');
  assert.ok(close < branch, 'closeSync 必须在 if (dead) 之前无条件执行');
});

test('restart-bye / restart-hello：meta 只在 rename 成功之后写', () => {
  for (const file of ['restart-bye.js', 'restart-hello.js']) {
    const s = src(file);
    const rename = s.indexOf('renameSync(tmp, out);');
    const meta = s.indexOf('writeFileSync(metaPath(', rename);
    assert.ok(rename > 0, `${file} 找不到 renameSync`);
    assert.ok(meta > rename, `${file}: meta 写在了 rename 之前（审计误报项的关键顺序）`);
  }
});
