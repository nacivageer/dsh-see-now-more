/**
 * tuning-bom.test.mjs — 带 BOM 的 `see-now.json` 不许静默回默认（2026-12-09 交叉审计）。
 *
 * 记事本 / PowerShell 5.1 的 `Set-Content -Encoding UTF8` 会写 BOM，`JSON.parse` 直接抛；
 * `readTuning` 的 catch 把整份配置当成空对象 —— 用户写的 `enabled:false` 就静默失效了。
 * 同仓 region.js / tuning.js:393 早就各自剥 BOM，这里是运行时读取入口。
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { readTuning } from '../src/tuning.js';

const env = { DSH_HOME: 'C:/nonexistent-dsh-home-for-test' };

test('readTuning：带 BOM 的配置照常读，隐私总开关不丢', () => {
  const withBom = `\uFEFF${JSON.stringify({ enabled: false, mode: 'vision', maxAutonomousWakes: 2 })}`;
  const t = readTuning({ env, readFile: () => withBom });
  assert.equal(t.enabled, false, 'BOM 让 JSON.parse 抛 → 以前会回默认 true');
  assert.equal(t.mode, 'vision');
  assert.equal(t.maxAutonomousWakes, 2);
  assert.deepEqual(t.warnings, []);
});

test('readTuning：没有 BOM 的老文件行为不变', () => {
  const t = readTuning({ env, readFile: () => JSON.stringify({ mode: 'audio' }) });
  assert.equal(t.mode, 'audio');
});
