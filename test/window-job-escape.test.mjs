/**
 * 起窗「绕开 Job + 保持高权限」用的启动脚本与计划任务参数（2026-12-04）。
 *
 * 两条实报把这条路逼出来的：
 *   1. 从 DSH 里直接 spawn 的窗继承 Electron 的 Job，重启一杀 app 就把窗一起收掉；
 *   2. 改走 explorer，出了 Job 但只有 Medium，杀不动 High 的 DSH（拒绝访问）；
 *      而 `CREATE_BREAKAWAY_FROM_JOB` 实测被拒（code=5）。
 * 计划任务（`/rl HIGHEST`、当前用户）两头都对：不在 Electron 的 Job 里、在用户会话里、
 * 拿得到 High。这里只钉「生成的 .cmd 和 schtasks 参数长什么样」。
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { buildLauncherCmd, taskArgs, WINDOW_TASK_NAME } from '../src/window.js';

const base = {
  python: 'C:\\Python\\pythonw.exe',
  script: 'C:\\repo\\examples\\floating-chat\\window.py',
  logFile: 'C:\\Users\\x\\.dsh\\see-now-window.log',
  env: {
    DSH_VIDEO_CACHE_DIR: 'C:\\Users\\x\\.dsh\\see-now',
    DSH_HOME: 'C:\\Users\\x\\.dsh',
    PATH: 'C:\\Windows',
    PROBE_LOG: 'C:\\Temp\\x.txt',
  },
};

test('launcher cmd：只搬 DSH_* 环境，命令带 python / script / 日志，全 ASCII', () => {
  const cmd = buildLauncherCmd({ ...base });
  assert.ok(cmd, '正常路径应该生成');
  assert.ok(cmd.includes('set "DSH_VIDEO_CACHE_DIR=C:\\Users\\x\\.dsh\\see-now"'), cmd);
  assert.ok(cmd.includes('set "DSH_HOME=C:\\Users\\x\\.dsh"'), cmd);
  assert.ok(!cmd.includes('PATH='), '不该把整份环境搬进 .cmd（只需要 DSH_*）');
  assert.ok(!cmd.includes('PROBE_LOG'), '.cmd 里只该有 DSH_*');
  assert.ok(cmd.includes('"C:\\Python\\pythonw.exe" "C:\\repo\\examples\\floating-chat\\window.py"'), cmd);
  assert.ok(cmd.includes('>> "C:\\Users\\x\\.dsh\\see-now-window.log" 2>&1'), cmd);
  assert.ok(!/[^\x00-\x7F]/.test(cmd), '脚本里有非 ASCII，cmd 会按 OEM 代码页解析崩');
});

test('launcher cmd：非 ASCII / 引号 / % 一律返回 null（退回直连 spawn）', () => {
  assert.equal(buildLauncherCmd({ ...base, python: 'C:\\程序\\pythonw.exe' }), null);
  assert.equal(buildLauncherCmd({ ...base, env: { DSH_HOME: 'C:\\a"b' } }), null);
  assert.equal(buildLauncherCmd({ ...base, env: { DSH_HOME: 'C:\\100%' } }), null);
});

test('计划任务参数：HIGHEST + 覆盖 + 跑一次', () => {
  const { create, run } = taskArgs(WINDOW_TASK_NAME, 'C:\\Temp\\dsh-see-window-launch.cmd');
  assert.deepEqual(run, ['/run', '/tn', WINDOW_TASK_NAME]);
  assert.ok(create.includes('/rl') && create.includes('HIGHEST'), '必须是最高权限，否则杀不动 High 的 DSH');
  assert.ok(create.includes('/f'), '要覆盖同名任务，不然会越建越多');
  assert.ok(create.includes('"C:\\Temp\\dsh-see-window-launch.cmd"'), '任务要指向生成的 .cmd');
});
