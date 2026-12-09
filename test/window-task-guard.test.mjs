/**
 * window-task-guard.test.mjs — P2-4 / P2-5 的两处「起窗之前先确认」。
 *
 * P2-4：`spawnViaTask` 只等 6 秒（同文件注释写「十秒以上很常见」），超时后换解释器，
 *       下一轮先 unlink pid 再起第二个计划任务 → 双窗/孤儿。现在等待 ≥
 *       WINDOW_START_GRACE_SEC，且 pid 刚写过且进程还活着时不再起第二个。
 *
 * P2-5：`--force` 以前先杀旧窗、再 resolve script / probe python；脚本被移走时
 *       旧窗没了、新窗也没起来。现在脚本与解释器都确认可用之后才杀。这条用真进程验：
 *       让 pid 文件指向一只活着的 node，脚本不存在时它必须还活着。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { openWindow, pidPath, shouldSkipAnotherTask, WINDOW_START_GRACE_SEC } from '../src/window.js';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

test('P2-4：pid 刚写过且进程还活着才跳过第二个计划任务', () => {
  assert.equal(shouldSkipAnotherTask({ pidAlive: true, pidAgeMs: 5_000 }), true);
  assert.equal(shouldSkipAnotherTask({ pidAlive: true, pidAgeMs: WINDOW_START_GRACE_SEC * 1000 + 1 }), false);
  assert.equal(shouldSkipAnotherTask({ pidAlive: false, pidAgeMs: 5_000 }), false,
    '写完之后进程已经没了：该让下一轮重试，不是当成成功');
  assert.equal(shouldSkipAnotherTask({ pidAlive: true, pidAgeMs: Infinity }), false);
  assert.equal(shouldSkipAnotherTask({ pidAlive: true, pidAgeMs: 1_000, graceSec: 3 }), true);
  assert.equal(shouldSkipAnotherTask({ pidAlive: true, pidAgeMs: 4_000, graceSec: 3 }), false);
});

test('P2-4：spawnViaTask 的等待时长跟 WINDOW_START_GRACE_SEC 对齐，且有跳过闸', () => {
  const src = readFileSync(new URL('../src/window.js', import.meta.url), 'utf8');
  const start = src.indexOf('async function spawnViaTask');
  const end = src.indexOf('async function openWindowOnce');
  assert.ok(start >= 0 && end > start, '找不到 spawnViaTask / openWindowOnce');
  const fn = src.slice(start, end);
  assert.ok(fn.includes('WINDOW_START_GRACE_SEC'), '等待时长没有跟启动宽限对齐');
  assert.ok(fn.includes('shouldSkipAnotherTask('), '没有"已经有一个窗在启动"的跳过闸');
});

test('P2-5：脚本不存在时不杀旧窗（真进程验）', async () => {
  const home = mkdtempSync(join(tmpdir(), 'dsh-see-window-guard-'));
  const saved = process.env.DSH_HOME;
  process.env.DSH_HOME = home;
  const child = spawn(process.execPath, ['-e', 'setTimeout(() => {}, 30000)'], {
    stdio: 'ignore', windowsHide: true,
  });
  const alive = () => { try { process.kill(child.pid, 0); return true; } catch { return false; } };
  try {
    await sleep(150);
    assert.equal(alive(), true, '测试进程没起来');
    writeFileSync(pidPath(), String(child.pid), 'utf8');

    const r = await openWindow({ force: true, script: join(home, '不存在的-window.py') });
    assert.equal(r.ok, false);
    assert.match(String(r.reason), /不存在/);
    await sleep(150);
    assert.equal(alive(), true, '脚本不存在，旧窗却被杀了');
  } finally {
    try { child.kill(); } catch { /* 已经退了 */ }
    if (saved === undefined) delete process.env.DSH_HOME;
    else process.env.DSH_HOME = saved;
    rmSync(home, { recursive: true, force: true });
  }
});
