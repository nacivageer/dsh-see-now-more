/**
 * window-stale-pid.test.mjs — 开窗前清旧 pid 必须验身份（P0-4 的另一半）。
 *
 * 背景：`openWindowOnce()` 以前读到 pid 文件里的数字就直接 `process.kill`，
 * 而 `closeWindow()` 早就会先读命令行确认是 `window.py`。pid 被系统复用后
 * （窗已退、pid 被浏览器拿走），重开一次悬浮窗就杀掉一个无关进程。
 *
 * 这里守四件事：
 *  - 命令行是 `window.py`：杀，并且删 pid 文件；
 *  - 命令行不是（pid 被复用）：**不杀**，只删过期的 pid 文件；
 *  - 命令行读不到（不确定）：同样不杀；
 *  - 开窗路径**真的调了这个函数**，而不是藏着一条裸 `process.kill` 回去。
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { killStaleWindowPid } from '../src/window.js';

function spy() {
  const calls = [];
  const fn = (...args) => { calls.push(args); };
  fn.calls = calls;
  return fn;
}

test('命令行是 window.py：杀掉并删掉 pid 文件', () => {
  const kill = spy();
  const unlink = spy();
  const r = killStaleWindowPid({
    pid: 4321,
    pidFile: 'C:/tmp/window.pid',
    cmdlineOf: () => '"pythonw.exe" "C:\\repo\\examples\\floating-chat\\window.py"',
    kill, unlink,
  });
  assert.equal(r, 'killed');
  assert.deepEqual(kill.calls, [[4321]]);
  assert.deepEqual(unlink.calls, [['C:/tmp/window.pid']]);
});

test('pid 被别的程序复用：不杀，但过期 pid 文件要清掉（否则卡住重开）', () => {
  const kill = spy();
  const unlink = spy();
  const logs = [];
  const r = killStaleWindowPid({
    pid: 4321,
    pidFile: 'C:/tmp/window.pid',
    cmdlineOf: () => '"chrome.exe" --type=renderer',
    kill, unlink, log: (m) => logs.push(String(m)),
  });
  assert.equal(r, 'not-ours');
  assert.deepEqual(kill.calls, [], '不是我们的窗就一个都不能杀');
  assert.deepEqual(unlink.calls, [['C:/tmp/window.pid']]);
  assert.ok(logs.some((m) => m.includes('不是 window.py')), `日志要写明原因，实际：${logs.join(' | ')}`);
});

test('命令行读不到：按不确定处理，不杀', () => {
  const kill = spy();
  const unlink = spy();
  const logs = [];
  const r = killStaleWindowPid({
    pid: 99, pidFile: 'x.pid', cmdlineOf: () => null, kill, unlink,
    log: (m) => logs.push(String(m)),
  });
  assert.equal(r, 'not-ours');
  assert.deepEqual(kill.calls, []);
  assert.deepEqual(unlink.calls, [['x.pid']]);
  assert.ok(logs.some((m) => m.includes('命令行读不到')));
});

test('pid 不合法 / 就是自己：什么都不做', () => {
  const kill = spy();
  const unlink = spy();
  const cmdlineOf = () => { throw new Error('不该查命令行'); };
  for (const pid of [0, -1, null, 'abc', process.pid]) {
    assert.equal(killStaleWindowPid({ pid, cmdlineOf, kill, unlink }), 'skipped');
  }
  assert.deepEqual(kill.calls, []);
  assert.deepEqual(unlink.calls, []);
});

test('接线：开窗路径走的是这个函数，没有留裸 process.kill(旧 pid)', () => {
  const src = readFileSync(new URL('../src/window.js', import.meta.url), 'utf8');
  const start = src.indexOf('async function openWindowOnce');
  const end = src.indexOf('for (const python of usable)');
  assert.ok(start >= 0 && end > start, '找不到 openWindowOnce / usable 循环');
  const fn = src.slice(start, end);
  assert.ok(fn.includes('killStaleWindowPid('), '开窗路径没有走身份校验');
  assert.ok(!/process\.kill\(\s*old\s*\)/.test(fn), '还留着一条按 pid 直杀的路径');
});
