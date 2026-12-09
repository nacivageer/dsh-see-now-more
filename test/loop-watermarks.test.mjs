/**
 * loop-watermarks.test.mjs — P2-6 里 loop.js 的三处水位 / 节奏判据。
 *
 * 1. 换管线后 `stats.sheets` 从 1 重新数，`lastMissedSeq` 不回退会让
 *    `sheetSeq > lastMissedSeq` 永远不成立，`missed.jsonl` 静默断记；
 * 2. 节奏门在消费台词之后才判，被挡回的图要等 15 分钟 idle 兜底；
 * 3. 循环自动进仅监听只 `stopVision`，不补留底 —— 黑听拿不到「抬眼」的帧。
 *
 * 1 / 2 是纯函数；2 / 3 的接线用源码守卫钉住顺序。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { lineWakeGate, missedWatermarkAfter } from '../src/loop.js';

test('missed 水位：序号往回走 = 换管线，水位归零；正常前进不归零', () => {
  assert.deepEqual(
    missedWatermarkAfter({ sheetSeq: 3, lastSheetSeq: 42, lastMissedSeq: 42 }),
    { restart: true, lastSheetSeq: 3, lastMissedSeq: 0 },
  );
  assert.deepEqual(
    missedWatermarkAfter({ sheetSeq: 43, lastSheetSeq: 42, lastMissedSeq: 42 }),
    { restart: false, lastSheetSeq: 43, lastMissedSeq: 42 },
  );
  // 第一次跑（还没见过任何序号）不算换管线
  assert.deepEqual(
    missedWatermarkAfter({ sheetSeq: 0, lastSheetSeq: -1, lastMissedSeq: 0 }),
    { restart: false, lastSheetSeq: 0, lastMissedSeq: 0 },
  );
});

test('lineWakeGate：新台词 + 间隔够才消费；被挡回时不消费', () => {
  const base = { lastWakeAt: 100_000, now: 200_000, lineGapMs: 60_000, idleWakeMs: 900_000 };

  assert.deepEqual(
    lineWakeGate({ ...base, lineTotal: 5, lastLineTotal: 4 }),
    { proceed: true, consume: true },
  );
  // 新台词，但距上次叫醒不到 60 秒、也没到 idle：这一拍不叫、不消费
  assert.deepEqual(
    lineWakeGate({ ...base, now: 120_000, lineTotal: 5, lastLineTotal: 4 }),
    { proceed: false, consume: false },
  );
  // 没有新台词，但 idle 到点：要走兜底，不消费台词
  assert.deepEqual(
    lineWakeGate({ ...base, now: 100_000 + 900_000, lineTotal: 4, lastLineTotal: 4 }),
    { proceed: true, consume: false },
  );
  // 从没叫过：idle 判 due
  assert.deepEqual(
    lineWakeGate({ lastWakeAt: 0, now: 1_000, lineTotal: 4, lastLineTotal: 4 }),
    { proceed: true, consume: false },
  );
});

test('接线：台词在叫醒成功后才消费，节奏门之前不许推进', () => {
  const src = readFileSync(new URL('../src/loop.js', import.meta.url), 'utf8');
  const pacing = src.indexOf('const nextAt = nextProactiveAt(');
  const consume = src.indexOf('lastLineTotal = consumeLineTo');
  assert.ok(pacing >= 0, '找不到节奏门');
  assert.ok(consume > pacing, '台词在节奏门之前就被消费了（被挡回后只能等 15 分钟）');
  const before = src.slice(consume - 220, consume);
  assert.match(before, /if \(ok\)/, '消费不在「叫醒成功」的分支里');
});

test('接线：循环自动进仅监听时要补留底（index 的 listen action 走另一条）', () => {
  const src = readFileSync(new URL('../src/loop.js', import.meta.url), 'utf8');
  const spots = src.match(/enterListen\(\); ensureListenCapture\(\)/g) ?? [];
  assert.equal(spots.length, 2, `自动进仅监听的两处都要补留底，实得 ${spots.length} 处`);
  assert.match(src, /runner\.listenOnly\?\.\(\{ audio: true \}\)/, 'ensureListenCapture 没调 listenOnly');
});
