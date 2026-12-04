/**
 * canned-lines.test.mjs — 预渲染清单和源码里的文案不许漂移。
 *
 * `scripts/prerender-voice-lines.mjs` 把固定播报（新消息提示 / 超长提示 / 四档模式播报）
 * 提前合成进缓存。文案一旦在 `src/index.js` 里改了而清单没跟，缓存就永远命中不了——
 * 不报错，只是悄悄每次重新花钱。这条守卫就是那道门。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { CANNED_LINES, NOTIFY_LINES, isCannedLine } from '../src/canned-lines.js';
import { MODE_ANNOUNCE } from '../src/mode-announce.js';

test('index.js 里硬编码的两句提示还在清单里', () => {
  const src = readFileSync(new URL('../src/index.js', import.meta.url), 'utf8');
  for (const line of NOTIFY_LINES) {
    assert.ok(
      src.includes(line),
      `src/index.js 里找不到「${line}」：文案改了就把 src/canned-lines.js 的 NOTIFY_LINES 一起改`,
    );
  }
});

test('四档模式播报一条不少地进了清单', () => {
  for (const line of Object.values(MODE_ANNOUNCE)) {
    assert.ok(CANNED_LINES.includes(line), `清单缺了模式播报「${line}」`);
  }
});

test('清单里没有重复句（重复 = 白花一次合成费）', () => {
  const seen = new Set();
  for (const line of CANNED_LINES) {
    assert.ok(!seen.has(line), `重复的固定句：${line}`);
    seen.add(line);
  }
});

test('isCannedLine 认得出带重读标记的同一句', () => {
  assert.equal(isCannedLine('我发了【新】消息。'), true);
  assert.equal(isCannedLine('我发了新消息。'), true);
  assert.equal(isCannedLine('现在是〔视听〕都开着'), true);
  assert.equal(isCannedLine('我发了新消息'), false, '少个句号就不是同一句了');
  assert.equal(isCannedLine('这句是我随手写的'), false);
  assert.equal(isCannedLine(''), false);
});
