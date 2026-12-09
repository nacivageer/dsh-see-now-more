/**
 * close-window.test.mjs — P0-4：按 pid 杀之前先验身份。
 *
 * 背景（2026-12-09 审计）：`closeWindow()` 只读 pid 文件就 `process.kill(pid)`。
 * pid 会被系统复用 —— 窗早关了、pid 被浏览器/别的 python 复用时，`--close`
 * 会杀掉无关进程（已复现）。现在要求命令行里必须有 `window.py`：
 *   - 有 → 杀；
 *   - 没有 / 读不到 → **不杀、不删 pid 文件**，只记日志（留给人看）。
 *
 * 全部注入 `cmdlineOf` / `kill`，不碰真进程；`DSH_HOME` 指到临时目录，
 * pid 文件也写在临时目录。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, unlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

process.env.DSH_HOME = mkdtempSync(join(tmpdir(), 'dsh-see-close-'));

const { closeWindow, pidPath, readProcessCommandLine } = await import('../src/window.js');

function writePid(pid = 4321) {
  writeFileSync(pidPath(), String(pid), 'utf8');
  return pid;
}

test('命令行里有 window.py：杀掉并删 pid 文件', () => {
  const pid = writePid();
  const killed = [];
  const logs = [];
  const r = closeWindow({
    log: (m) => logs.push(m),
    cmdlineOf: () => '"pythonw.exe" "C:\\repo\\examples\\floating-chat\\window.py"',
    kill: (id) => killed.push(id),
  });
  assert.deepEqual(r, { ok: true, killed: true, pid });
  assert.deepEqual(killed, [pid]);
  assert.equal(existsSync(pidPath()), false, '杀掉之后 pid 文件必须删掉');
  assert.deepEqual(logs, []);
});

test('pid 被别的进程复用了：不杀、不删 pid 文件、记日志', () => {
  const pid = writePid();
  let killed = false;
  const logs = [];
  const r = closeWindow({
    log: (m) => logs.push(m),
    cmdlineOf: () => '"chrome.exe" --type=renderer',
    kill: () => { killed = true; },
  });
  assert.equal(r.ok, false);
  assert.equal(r.reason, 'not-ours');
  assert.equal(r.pid, pid);
  assert.equal(killed, false, '身份不对还杀了');
  assert.equal(existsSync(pidPath()), true, '身份不对时 pid 文件必须留着');
  assert.ok(logs.some((m) => m.includes('不是 window.py')), '没有留下日志');
});

test('命令行读不到 + 进程已经没了：当已关，删 pid 文件', () => {
  const pid = writePid();
  const r = closeWindow({
    log: () => {},
    cmdlineOf: () => null,
    kill: (id, sig) => {
      if (sig === 0) throw Object.assign(new Error('no such process'), { code: 'ESRCH' });
      throw new Error('不该杀');
    },
  });
  assert.equal(r.ok, true);
  assert.equal(r.already, true);
  assert.equal(r.pid, pid);
  assert.equal(existsSync(pidPath()), false);
});

test('命令行读不到 + 进程还在：不杀、pid 文件留着', () => {
  const pid = writePid();
  let killed = false;
  const r = closeWindow({
    log: () => {},
    cmdlineOf: () => null,
    kill: (id, sig) => { if (sig !== 0) killed = true; },   // signal 0 不抛 = 活着
  });
  assert.equal(r.ok, false);
  assert.equal(r.reason, 'unknown-identity');
  assert.equal(killed, false);
  assert.equal(existsSync(pidPath()), true);
});

test('杀失败（EPERM）：不删 pid 文件，报 kill-failed', () => {
  writePid();
  const r = closeWindow({
    log: () => {},
    cmdlineOf: () => '"pythonw.exe" "x\\window.py"',
    kill: () => { throw Object.assign(new Error('denied'), { code: 'EPERM' }); },
  });
  assert.equal(r.ok, false);
  assert.equal(r.reason, 'kill-failed');
  assert.equal(existsSync(pidPath()), true);
});

test('没有 pid 文件：当已关，不报错', () => {
  try { unlinkSync(pidPath()); } catch { /* 本来就没有 */ }
  const r = closeWindow({ log: () => {}, cmdlineOf: () => { throw new Error('不该查'); }, kill: () => {} });
  assert.equal(r.ok, true);
  assert.equal(r.already, true);
  assert.equal(r.reason, 'no-pid');
});

// ---------------------------------------------------------------- 命令行解析

test('读命令行：wmic 命中直接用；wmic 不在时退回 PowerShell CIM', () => {
  const line = '"pythonw.exe" "C:\\x\\window.py"';
  assert.equal(readProcessCommandLine(4321, {
    platform: 'win32',
    run: () => ({ status: 0, stdout: `\r\nCommandLine=${line}\r\n` }),
  }), line);

  const calls = [];
  const got = readProcessCommandLine(99, {
    platform: 'win32',
    run: (cmd) => {
      calls.push(cmd);
      if (cmd === 'wmic.exe') return { status: null, stdout: '' };
      return { status: 0, stdout: '"python.exe" "x.py"\r\n' };
    },
  });
  assert.equal(got, '"python.exe" "x.py"');
  assert.deepEqual(calls, ['wmic.exe', 'powershell.exe']);
});

test('读命令行：坏 pid 不跑任何命令', () => {
  let called = false;
  const r = readProcessCommandLine(0, {
    platform: 'win32',
    run: () => { called = true; return { status: 0, stdout: '' }; },
  });
  assert.equal(r, null);
  assert.equal(called, false);
});
