/**
 * flush-now-queue.test.mjs — P1-3：插话交付过的帧要从判定队列 `q` 里拿掉。
 *
 * 背景（2026-12-09 审计）：`flushNow()` 把 `lastSeen` 直接塞进 `frames`（绕过 `keep()`），
 * 但同一帧还在 `q` 里等下一次 `decide()`。之后那一拍会再 keep 它一次：
 * 同一帧进第二张图，或者下一张的 `from` 比上一张的 `to` 还早。
 *
 * 用一段慢速移动的白块（只走积分，不制造切点）喂出第一张，再继续喂、收尾，
 * 检查第二张不含第一张已经交付过的帧。
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { createPipeline } from '../src/pipeline.js';

const W = 320;
const H = 180;

/** 60×100 的白块以 45px/s 横移：无切点、靠积分留帧。 */
function frame(t) {
  const b = Buffer.alloc(W * H * 3, 0);
  const pos = Math.round(45 * t);
  for (let y = 40; y < 140; y += 1) {
    for (let x = pos; x < pos + 60; x += 1) {
      if (x < 0 || x >= W) continue;
      const p = (y * W + x) * 3;
      b[p] = 255; b[p + 1] = 255; b[p + 2] = 255;
    }
  }
  return b;
}

test('P1-3：插话交出去的帧不再进下一张，第二张的 from 不早于第一张的 to', () => {
  const p = createPipeline({
    width: W, height: H, fps: 12, audioStrip: false, cutFutureDelay: 0, queueDepth: 0,
    integralSeconds: 0.15, maxFrames: 8,
  });

  for (let k = 0; k < 6; k += 1) p.push({ t: k / 12, buf: frame(k / 12) });
  const first = p.flushNow(0.5, 'user');
  assert.ok(first, '插话这一张要出来');
  const lastDelivered = first.frames[first.frames.length - 1].t;
  assert.equal(p.queuedForDecide, 0, 'flushNow 之后 q 里还留着已交付的帧（下一拍会被再判一次）');

  for (let k = 7; k < 30; k += 1) p.push({ t: k / 12, buf: frame(k / 12) });
  const { sheets } = p.finish();
  const second = sheets[0];
  assert.ok(second, '后面应该还有一张（不然这条用例没验到 q）');

  assert.ok(second.from >= first.to - 1e-6,
    `第二张从 ${second.from} 开始，早于第一张的结束 ${first.to}`);
  const dup = second.frames.filter((f) => Math.abs(f.t - lastDelivered) < 0.02);
  assert.equal(dup.length, 0, `同一帧 t=${lastDelivered} 又进了第二张图`);
});
