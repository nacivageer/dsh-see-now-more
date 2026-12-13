/**
 * readme-front-conditions.test.mjs — 硬条件放在第一屏，且跟着版本走。
 *
 * 2026-12-07 的公开面复盘：README 的「适用范围」在第 222 行、「已知限制」在第 876 行，
 * 装不上的人在第一分钟看不到；等装到一半才发现「要 Python / 只 Windows」，比文末写十行更伤人。
 *
 * 另一条是限制会过期：rc.5 → alpha.4 这种版本迁移，若只在「适用范围」里改一处，
 * 顶部那句还是旧版本，读者分不清哪句是当下。所以两处版本必须同值，改一处就红。
 *
 * 只读 README，不跑进程、不碰网络。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = join(import.meta.dirname, '..');
const readme = readFileSync(join(ROOT, 'README.md'), 'utf8');
const pkg = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'));

const FRONT = '## 先看：能不能装';
const FEATURES = '## 功能概览';
const SCOPE = '## 适用范围';

test('README：能不能装的硬条件排在「功能概览」之前', () => {
  const front = readme.indexOf(FRONT);
  const features = readme.indexOf(FEATURES);
  assert.ok(front > 0, `README 缺少「${FRONT.slice(3)}」一节`);
  assert.ok(features > front, '硬条件要排在「功能概览」前面（第一屏）');

  const block = readme.slice(front, features);
  for (const word of ['Windows', '源码装', 'Python', '麦克风']) {
    assert.ok(block.includes(word), `第一屏那一节没提「${word}」`);
  }
  assert.match(block, /0\.\d+\.\d+/, '第一屏要写明验证过的 DSH 版本');
});

test('README：第一屏的 DSH 版本与「适用范围」同值（限制跟着版本走）', () => {
  const front = readme.slice(readme.indexOf(FRONT), readme.indexOf(FEATURES));
  const m = front.match(/桌面版 `([^`]+)`/);
  assert.ok(m, '第一屏没写「桌面版 `x.y.z`」形式的 DSH 版本');

  const scopeStart = readme.indexOf(SCOPE);
  const scopeEnd = readme.indexOf('## 黑听抬头');
  assert.ok(scopeStart > 0 && scopeEnd > scopeStart, '找不到「适用范围」的范围');
  const scope = readme.slice(scopeStart, scopeEnd);
  assert.ok(scope.includes(`\`${m[1]}\``),
    `「适用范围」里没出现 ${m[1]} —— 顶部和适用范围两处版本要同时改`);
});

test('README：第一屏的 DSH 版本就是包版本号的前半段（号码 = 复验点 + more.N）', () => {
  const front = readme.slice(readme.indexOf(FRONT), readme.indexOf(FEATURES));
  const m = front.match(/桌面版 `([^`]+)`/);
  assert.ok(m, '第一屏没写「桌面版 `x.y.z`」形式的 DSH 版本');
  const prefix = pkg.version.replace(/-more\.\d+$/, '');
  assert.equal(m[1], prefix,
    `package.json 是 ${pkg.version}，第一屏写的是 ${m[1]} —— 号码前半段必须等于复验版本（2026-12-13 定的形状）`);
});
