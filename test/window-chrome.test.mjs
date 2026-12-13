/**
 * window-chrome.test.mjs — 底栏「收藏/历史」的颜色（2026-12-06 实报）。
 *
 * 病：重开悬浮窗之后，「收藏」变成白字。那颗字压在自己的黑药丸上，颜色本来是写死的
 * `#e8c34a`；但 `TextLayer.adapt()` 会按"文字背后的明暗"把**所有没登记的** text item
 * 翻成白/深两色 —— 药丸是黑的，于是黄色被翻成白色。而 adapt 什么时候跑取决于背景帧，
 * 所以时白时黄：重开窗之后必白。
 *
 * 规矩：**有底板的字一律 `adapt=False`**（登记进 TextLayer 的 `_fixed`，不参与翻色）。
 * 这条只守底栏这颗按钮 —— 它是最容易漏的一处；别处的固定色由各自的底板保证。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const src = readFileSync(new URL('../examples/floating-chat/window.py', import.meta.url), 'utf8');

test('「收藏/历史」的每一次 draw 都带 adapt=False', () => {
  const start = src.indexOf('if label == self.HISTORY_LABEL:');
  assert.ok(start > 0, '找不到底栏那颗按钮的绘制分支');
  const end = src.indexOf('self._hits.put("history", (x0, y0, x1, y1))', start);
  assert.ok(end > start, '找不到分支的结尾');
  const seg = src.slice(start, end)
    .split('\n')
    .filter((line) => !line.trim().startsWith('#'))   // 注释里也会提到 adapt=False，别算进去
    .join('\n');
  const draws = seg.match(/self\.text\.draw\(/g) ?? [];
  const fixed = seg.match(/adapt=False/g) ?? [];
  assert.ok(draws.length >= 2, `这一支至少两笔 draw（收藏 / 历史），实际 ${draws.length}`);
  assert.equal(fixed.length, draws.length,
    '有底板的字必须 adapt=False，否则 adapt() 会把黄色翻成白色');
});

test('底栏那颗字仍然是黄字（颜色别被顺手改掉）', () => {
  const start = src.indexOf('if label == self.HISTORY_LABEL:');
  const seg = src.slice(start, src.indexOf('self._hits.put("history", (x0, y0, x1, y1))', start));
  assert.match(seg, /fill="#e8c34a"/, '「收藏」不再是黄字了');
});
