/**
 * flush-now-baseline.test.mjs — 强制出图之后，帧基准要跟着走（P1）。
 *
 * 背景：`flushNow()` 绕过 `keep()` 把「此刻那一帧」直接塞进 `frames`，以前只更新了
 * `lastKeptBuf`。于是强制帧之后：HSV 去重仍拿更早那帧当基准；`lastBound` 也还是旧时间，
 * `markMinGap` / `silentFloor` 会按旧帧算 —— 插话后很容易多补一张 floor 图。
 *
 * 这里用两帧相似的画面验两件事：
 *  - 强制帧之后、`markMinGap` 之内来的帧**不**被保留（`lastBound` 已推进）；
 *  - 过了最小间隔之后，同画面被去重丢掉（`lastKeptHsv` 已推进）。
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { createPipeline } from '../src/pipeline.js';

const W = 320;
const H = 180;

/** 黑底上一个小灰块：和「全黑」差异不大，用来触发去重而不是切点。 */
function smallChange() {
  const buf = Buffer.alloc(W * H * 3, 0);
  for (let y = 20; y < 80; y += 1) {
    for (let x = 20; x < 80; x += 1) {
      const i = (y * W + x) * 3;
      buf[i] = 100;
      buf[i + 1] = 100;
      buf[i + 2] = 100;
    }
  }
  return buf;
}

test('flushNow 推进 lastKeptHsv 与 lastBound', () => {
  const p = createPipeline({
    width: W, height: H, fps: 12, audioStrip: false, queueDepth: 0,
    cutFutureDelay: 0, maxWaitSec: 1000,
    integralSeconds: 0.001, markMinGap: 0.5,
    cutAbs: 255, cutMinScore: 255,
    cutFutureMinScore: 255, cutFutureBuildMinScore: 255,
    silentFloorSec: 100, dupMin: 8,
  });

  p.push({ t: 0, buf: Buffer.alloc(W * H * 3, 0) });
  assert.ok(p.flushNow(0, 'user'), '当前帧应该能强制出图');

  // 最小间隔之内来的这一帧：不该被保留
  p.push({ t: 0.1, buf: smallChange() });
  // 过了最小间隔：同一画面相对强制帧是近似重复，同样不该被保留
  p.push({ t: 0.6, buf: smallChange() });

  const { stats } = p.finish();
  assert.equal(stats.kept, 0, 'lastBound 没推进：最小间隔之内的帧被保留了');
  assert.equal(stats.dupSkipped, 1, 'lastKeptHsv 没推进：近似重复帧没被去重');
});
