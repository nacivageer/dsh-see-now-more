/**
 * 起窗「绕开 Job」的两个启动脚本（2026-12-04）。
 *
 * 为什么要有这条路：从 DSH 里直接 spawn 的窗继承 Electron 的 Job，DSH 重启一杀 app，
 * Job 一关就把窗一起收掉 —— 实报是 `restart.log` 停在「结论：可以重启」、重启只做一半。
 * 真正起进程靠 explorer，这里只钉「生成的那两个脚本长什么样」：全 ASCII、
 * 只搬 DSH_* 环境、命令里带 python / script / 日志。
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { buildEscapeLauncher } from '../src/window.js';

const base = {
  python: 'C:\\Python\\pythonw.exe',
  script: 'C:\\repo\\examples\\floating-chat\\window.py',
  logFile: 'C:\\Users\\x\\.dsh\\see-now-window.log',
  cmdPath: 'C:\\Temp\\dsh-see-window-1.cmd',
  vbsPath: 'C:\\Temp\\dsh-see-window-1.vbs',
  env: {
    DSH_VIDEO_CACHE_DIR: 'C:\\Users\\x\\.dsh\\see-now',
    DSH_HOME: 'C:\\Users\\x\\.dsh',
    PATH: 'C:\\Windows',
    PROBE_LOG: 'C:\\Temp\\x.txt',
  },
};

test('escape launcher：只搬 DSH_* 环境，命令带 python / script / 日志，全 ASCII', () => {
  const r = buildEscapeLauncher({ ...base });
  assert.ok(r, '正常路径应该生成');
  assert.ok(r.cmd.includes('set "DSH_VIDEO_CACHE_DIR=C:\\Users\\x\\.dsh\\see-now"'), r.cmd);
  assert.ok(r.cmd.includes('set "DSH_HOME=C:\\Users\\x\\.dsh"'), r.cmd);
  assert.ok(!r.cmd.includes('PATH='), '不该把整份环境搬进 .cmd（只需要 DSH_*）');
  assert.ok(!r.cmd.includes('PROBE_LOG'), '.cmd 里只该有 DSH_*');
  assert.ok(r.cmd.includes('"C:\\Python\\pythonw.exe" "C:\\repo\\examples\\floating-chat\\window.py"'), r.cmd);
  assert.ok(r.cmd.includes('>> "C:\\Users\\x\\.dsh\\see-now-window.log" 2>&1'), r.cmd);
  assert.ok(r.vbs.includes('Run "cmd /c ""C:\\Temp\\dsh-see-window-1.cmd""", 0, False'), r.vbs);
  assert.ok(!/[^\x00-\x7F]/.test(r.cmd + r.vbs), '脚本里有非 ASCII，cmd / WSH 会解析崩');
});

test('escape launcher：非 ASCII / 引号 / % 一律返回 null（退回直连 spawn）', () => {
  assert.equal(buildEscapeLauncher({ ...base, python: 'C:\\程序\\pythonw.exe' }), null);
  assert.equal(buildEscapeLauncher({ ...base, env: { DSH_HOME: 'C:\\a"b' } }), null);
  assert.equal(buildEscapeLauncher({ ...base, env: { DSH_HOME: 'C:\\100%' } }), null);
});
