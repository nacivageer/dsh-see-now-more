/**
 * 设置页与窗卡的跨文件一致性（2026-12-06）。
 *
 * 页面是两边互相指路的：DSH 设置页列「在悬浮窗里」的项，窗卡底部列一句指向 DSH 页。
 * 这三样东西（`client.js` 的清单、`window.py` 的标签、`src/settings-api.mjs` 的路由）
 * 分居三个文件，任何一边改名，指路就成旧话。
 *
 * 为什么用源码字符串而不是跑起来看：两边不在同一个进程里（Client 在浏览器、
 * window.py 在 Tk），跑起来验「文字对不对」要截屏 + OCR；而这里要守的恰恰是
 * 「同一句话在两个文件里」，读源码更直接。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = join(import.meta.dirname, '..');
const CLIENT = readFileSync(join(ROOT, 'client.js'), 'utf8');
const WINDOW_PY = readFileSync(join(ROOT, 'examples', 'floating-chat', 'window.py'), 'utf8');
const API = readFileSync(join(ROOT, 'src', 'settings-api.mjs'), 'utf8');

/** 从 `client.js` 的 `IN_WINDOW` 数组里取标签（单引号字符串）。 */
function inWindowLabels() {
  const block = CLIENT.match(/const IN_WINDOW = \[([\s\S]*?)\n    \];/);
  assert.ok(block, 'client.js 里找不到 IN_WINDOW 清单');
  return [...block[1].matchAll(/'([^']+)'/g)].map((m) => m[1]);
}

test('Client 注册 settings.section：id / order / 显示名', () => {
  assert.match(CLIENT, /const SETTINGS_SLOT = 'settings\.section'/);
  assert.match(CLIENT, /name: SETTINGS_SLOT/);
  assert.match(CLIENT, /id: 'see-now-more'/);
  assert.match(CLIENT, /order: 43/);
  assert.match(CLIENT, /label: \(\) => 'See Now More'/);
});

test('状态路由两端一致', () => {
  const route = CLIENT.match(/const STATUS_ROUTE = '([^']+)'/);
  assert.ok(route, 'client.js 里找不到 STATUS_ROUTE');
  assert.equal(route[1], 'api/see-now-more/status');
  // Host 侧：`ROUTE_PREFIX` + `/status`，且拼出来的就是 client 那条（少一个前导斜杠）
  const prefix = API.match(/export const ROUTE_PREFIX = '([^']+)'/);
  assert.ok(prefix, 'settings-api.mjs 里找不到 ROUTE_PREFIX');
  assert.equal(`${prefix[1]}/status`.replace(/^\//, ''), route[1]);
});

test('窗卡那一行指路存在，且指向设置页', () => {
  const line = '状态与依赖：DSH 设置 → See Now More';
  assert.ok(WINDOW_PY.includes(line), `window.py 里没有指路句：${line}`);
  // 指路句里出现的名字要和设置页显示名一致
  assert.ok(CLIENT.includes('See Now More'), 'client.js 里没有显示名');
});

test('「在悬浮窗里」的每一项都在窗卡上有对应标签（不多列）', () => {
  const labels = inWindowLabels();
  assert.ok(labels.length >= 10, `清单太短：${labels.join(' / ')}`);
  const missing = labels.filter((label) => !WINDOW_PY.includes(label));
  assert.deepEqual(missing, [], `这些项窗卡上没有：${missing.join(' / ')}`);
});

test('设置页是只读的：客户端没有写配置的入口', () => {
  // 2026-12-06 改向：这一页只显示状态；`writeTuning` / `/config` 都不该出现。
  // （「打开悬浮窗」那条 POST 是开窗，不是写配置，不在此列。）
  assert.ok(!CLIENT.includes('writeTuning'), '客户端里出现了 writeTuning');
  assert.ok(!CLIENT.includes('/config'), '客户端里出现了 /config 路由');
});
