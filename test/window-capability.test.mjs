/**
 * window-capability.test.mjs — status 的能力行不许和窗口行对着说。
 *
 * 2026-12-07 升级 DSH 后重启实测：`窗口：进程 20316 活着 · 心跳 0s 前 · 显示中`，
 * 下一行却是 `窗 disabled（窗没开）`。runner 只看内存里的 `windowState`，而窗可能
 * 是标题栏入口开的、或上一个宿主开的（重启后进程还活着）—— 这两种都不经过
 * `ensureWindow()`，`windowState` 就是 null。
 *
 * `DSH_HOME` 指到临时目录：`createRunner()` 会读 `~/.dsh` 的调参，不能碰真实运行数据。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

process.env.DSH_HOME = mkdtempSync(join(tmpdir(), 'dsh-see-wincap-'));

const { createRunner } = await import('../src/runner.js');
const { pidPath } = await import('../src/window.js');

const windowCap = (runner) => runner.status().capabilities.window;

test('status：窗活着但不是这个 runner 开的，也报 ready', () => {
  // pid 文件里写自己：`windowPidAlive()` 用 `process.kill(pid, 0)` 判活
  writeFileSync(pidPath(), String(process.pid), 'utf8');
  const cap = windowCap(createRunner({ log: () => {} }));
  assert.equal(cap.state, 'ready', `实际是 ${cap.state}（${cap.reason ?? ''}）`);
});

test('status：没有窗进程时说「窗没开」，不是 unavailable', () => {
  rmSync(pidPath(), { force: true });
  const cap = windowCap(createRunner({ log: () => {} }));
  assert.equal(cap.state, 'disabled');
});

test('status：DSH_SEE_NO_WINDOW=1 说被环境关掉，不是「没开过」', () => {
  process.env.DSH_SEE_NO_WINDOW = '1';
  try {
    const cap = windowCap(createRunner({ log: () => {} }));
    assert.equal(cap.state, 'unavailable');
    assert.match(cap.reason ?? '', /DSH_SEE_NO_WINDOW/);
  } finally {
    delete process.env.DSH_SEE_NO_WINDOW;
  }
});
