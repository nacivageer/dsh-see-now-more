/**
 * 左上角入口：窗本来就在、只是被别的窗口压住时，点一下要把它叫到前面（2026-12-03）。
 *
 * 两半都要守：
 *   1. Host 侧 `setWindowRaise()` 写 `raiseAt`，且**不动** `keepOnTop` / `hidden` / 其它键；
 *   2. Python 侧 `_sync_visible()` 真的读 `raiseAt` 并调 `_raise_once()` ——
 *      起 Tk 太重，用源码守卫钉住（和 client 三处一致性的那条同一路数）。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { setWindowRaise, windowHidden } from '../src/window.js';

const ROOT = join(import.meta.dirname, '..');

test('setWindowRaise 写 raiseAt，保留其它键、不动保持置顶', () => {
  const home = mkdtempSync(join(tmpdir(), 'see-now-raise-'));
  try {
    const env = { DSH_HOME: home };
    const path = join(home, 'watch-window.json');
    writeFileSync(path, JSON.stringify({
      hidden: false, geometry: '909x1100+10+20', keepOnTop: true, script: 'x.py',
    }), 'utf8');

    const r = setWindowRaise({ env });
    assert.equal(r.ok, true);
    assert.ok(Number.isInteger(r.raiseAt) && r.raiseAt > 0);

    const raw = readFileSync(path, 'utf8');
    assert.ok(!raw.startsWith('\uFEFF'), '写出来不能带 BOM：两边都用 json.load / JSON.parse 读');
    const cfg = JSON.parse(raw);
    assert.equal(cfg.raiseAt, r.raiseAt);
    assert.equal(cfg.geometry, '909x1100+10+20', '不能把 geometry 抹掉');
    assert.equal(cfg.script, 'x.py', '不能把 script 抹掉');
    assert.equal(cfg.keepOnTop, true, '入口只叫到前面，不改「保持置顶」');
    assert.equal(cfg.hidden, false);
    assert.equal(windowHidden(env), false);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});

test('open 路由开窗成功后会写 raiseAt（源码守卫：接线不能断）', () => {
  const src = readFileSync(join(ROOT, 'src', 'open-window.js'), 'utf8');
  assert.match(src, /setWindowRaise\(\{ log \}\)/,
    'open 路由里没有 setWindowRaise：窗在但被压住时，点入口不会叫到前面');
  assert.match(src, /raised: Boolean\(raised\?\.ok\)/, '响应里要能看出这一次有没有叫到前面');
});

test('window.py：_sync_visible 认 raiseAt 且 _raise_once 不改 topmost 开关', () => {
  const py = readFileSync(join(ROOT, 'examples', 'floating-chat', 'window.py'), 'utf8');
  assert.match(py, /self\._last_raise_at/);
  assert.match(py, /cfg\.get\("raiseAt"\)/, '_sync_visible 没有读 raiseAt');
  assert.match(py, /def _raise_once/);

  const start = py.indexOf('    def _raise_once');
  assert.ok(start > 0, '找不到 _raise_once');
  const body = py.slice(start, py.indexOf('# ---- 协议 ----', start));
  assert.match(body, /SetWindowPos\(wintypes\.HWND\(top\), wintypes\.HWND\(-1\)/,
    '关着置顶时要先临时进 topmost 带才抬得动（WS_EX_NOACTIVATE 挡 HWND_TOP）');
  assert.match(body, /SetWindowPos\(wintypes\.HWND\(top\), wintypes\.HWND\(-2\)/,
    '抬完必须立刻退回普通带，不能把「保持置顶」焊成常开');
  assert.ok(!body.includes('attributes("-topmost"'),
    '_raise_once 不许改 topmost 属性：那等于把「保持置顶」开关改掉');
});
