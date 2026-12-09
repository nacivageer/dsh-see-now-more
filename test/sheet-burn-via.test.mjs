/**
 * sheet-burn-via.test.mjs — P1-5：`via:'mark'` 的格子不烧编号。
 *
 * 背景（2026-12-09 审计）：`composePacked` 里写着 `if (r.via === 'mark') continue`，
 * 但 `toRects()` 的结果根本没有 `via`（via 在 pipeline 的帧上），这是条死分支 ——
 * 积分假切点照样被编号，与注释口径相反。
 *
 * 用白色格子 + 编号区域里的非白像素数判：mark 格该是纯白，cut 格该有编号。
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { burnsIndex, composePacked } from '../src/sheet.js';

const CW = 60;
const CH = 40;

function white(w, h) {
  return Buffer.alloc(w * h * 3, 255);
}

function nonWhite(buf, W, x0, y0, w, h) {
  let n = 0;
  for (let y = y0; y < y0 + h; y += 1) {
    for (let x = x0; x < x0 + w; x += 1) {
      const p = (y * W + x) * 3;
      if (buf[p] !== 255 || buf[p + 1] !== 255 || buf[p + 2] !== 255) n += 1;
    }
  }
  return n;
}

test('P1-5：via:"mark" 的格子不烧编号；cut 仍编号', () => {
  const W = CW * 2;
  const H = CH;
  const rects = [
    { index: 1, px: 0, py: 0, pw: CW, ph: CH, seq: 0 },
    { index: 2, px: CW, py: 0, pw: CW, ph: CH, seq: 1 },
  ];
  const img = composePacked({
    frames: [
      { buffer: white(CW, CH), w: CW, h: CH, via: 'mark' },
      { buffer: white(CW, CH), w: CW, h: CH, via: 'cut' },
    ],
    rects,
    width: W,
    height: H,
    burn: 'index',
  });

  // 编号画在格子左上角（px+2, py+1）附近
  assert.equal(nonWhite(img.buffer, W, 2, 1, 12, 10), 0, 'mark 格被编号了');
  assert.ok(nonWhite(img.buffer, W, CW + 2, 1, 12, 10) > 0, 'cut 格没有编号');
});

test('burnsIndex：只有 mark 不烧；未知 via 仍然烧', () => {
  assert.equal(burnsIndex('mark'), false);
  for (const v of ['cut', 'floor', 'user', 'now', null, undefined, '']) {
    assert.equal(burnsIndex(v), true, `via=${String(v)} 应该烧编号`);
  }
});
