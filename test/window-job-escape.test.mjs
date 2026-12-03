/**
 * 起窗「绕开 Job + 保持高权限」的任务动作（2026-12-04）。
 *
 * 三条实报把这条路逼出来的：
 *   1. 从 DSH 里直接 spawn 的窗继承 Electron 的 Job，重启一杀 app 就把窗一起收掉；
 *   2. 改走 explorer，出了 Job 但只有 Medium，杀不动 High 的 DSH（拒绝访问）；
 *      而 `CREATE_BREAKAWAY_FROM_JOB` 实测被拒（code=5）；
 *   3. 动作落地成 `%TEMP%` 里的 `.cmd` 之后，360 报「有风险程序正准备运行」并默认阻止
 *      —— 窗直接起不来。所以现在**任务动作就是 pythonw 本身**，环境走一份 JSON。
 *
 * 这里钉的是「命令行长什么样、环境搬什么、schtasks 参数对不对」。
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  launchCommand, launchEnv, taskArgs, SCHTASKS_TR_MAX, WINDOW_TASK_NAME,
} from '../src/window.js';

const base = {
  python: 'C:\\Python\\pythonw.exe',
  script: 'C:\\repo\\examples\\floating-chat\\window.py',
  env: {
    DSH_VIDEO_CACHE_DIR: 'C:\\Users\\x\\.dsh\\see-now',
    DSH_HOME: 'C:\\Users\\x\\.dsh',
    DSH_SEE_WDA: '0',
    PATH: 'C:\\Windows',
    PROBE_LOG: 'C:\\Temp\\x.txt',
  },
};

test('launchCommand：就是 pythonw + window.py，环境另走 --env-file', () => {
  const cmd = launchCommand({
    python: base.python, script: base.script, envFile: 'C:\\Users\\x\\.dsh\\see-now\\wl.json',
  });
  assert.equal(cmd,
    '"C:\\Python\\pythonw.exe" "C:\\repo\\examples\\floating-chat\\window.py" '
    + '--env-file "C:\\Users\\x\\.dsh\\see-now\\wl.json"');
  // 没有 --env-file 时也要能跑（超长回退 / 手动调用）
  assert.equal(launchCommand({ python: base.python, script: base.script }),
    '"C:\\Python\\pythonw.exe" "C:\\repo\\examples\\floating-chat\\window.py"');
});

test('launchCommand：不能再出现 .cmd / .vbs —— 那两样才是被安全软件拦的原因', () => {
  const cmd = launchCommand({ python: base.python, script: base.script, envFile: 'C:\\x\\wl.json' });
  assert.ok(!/\.(cmd|bat|vbs)/i.test(cmd), cmd);
  assert.ok(!/cmd\.exe|wscript/i.test(cmd), cmd);
});

test('launchEnv：只搬 DSH_*，别把整份环境写进 JSON', () => {
  const env = launchEnv(base.env);
  assert.deepEqual(env, {
    DSH_VIDEO_CACHE_DIR: 'C:\\Users\\x\\.dsh\\see-now',
    DSH_HOME: 'C:\\Users\\x\\.dsh',
    DSH_SEE_WDA: '0',
  });
  assert.ok(!('PATH' in env) && !('PROBE_LOG' in env), '只该有 DSH_*');
  // 非字符串（比如数字）跳过：JSON 里写进去 window.py 也当不了环境变量
  assert.deepEqual(launchEnv({ DSH_X: 1, DSH_Y: 'v' }), { DSH_Y: 'v' });
});

test('计划任务参数：HIGHEST + 覆盖 + 跑一次，/tr 就是那条命令行', () => {
  const cmd = '"C:\\Python\\pythonw.exe" "C:\\repo\\window.py" --env-file "C:\\x\\wl.json"';
  const { create, run } = taskArgs(WINDOW_TASK_NAME, cmd);
  assert.deepEqual(run, ['/run', '/tn', WINDOW_TASK_NAME]);
  assert.ok(create.includes('/rl') && create.includes('HIGHEST'), '必须是最高权限，否则杀不动 High 的 DSH');
  assert.ok(create.includes('/f'), '要覆盖同名任务，不然会越建越多');
  assert.equal(create[create.indexOf('/tr') + 1], cmd, '/tr 要整条原样传进去');
  assert.ok(cmd.length <= SCHTASKS_TR_MAX, 'schtasks 的 /tr 有 261 字符硬上限');
});
