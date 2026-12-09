/**
 * listen-generation.test.mjs — P0-5：采集进程的 exit 回调要认代际。
 *
 * 背景（2026-12-09 审计）：`listen.js` 的 `child.on('exit')` 无守卫。旧进程的 exit
 * 晚到时，`child` 已经是新的一只，回调仍把 `child = null` / `enabled = false` /
 * `clearInterval(timer)` 全落到新进程头上 —— 新的一只在录音，插件却以为停了，
 * 下一拍又起第三只（已复现：spawn 3 只、第二只孤儿）。
 *
 * 用假子进程复现时序：start → stop → start，然后让**第一只**的 exit 晚到。
 * 没有真设备、没有真 python；`spawnChild` 是唯一注入口。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const home = mkdtempSync(join(tmpdir(), 'dsh-see-listen-gen-'));
const script = join(home, 'listen.py');
writeFileSync(script, '# fake listen.py（只为 existsSync 通过）\n', 'utf8');

const { createListener } = await import('../src/listen.js');

function fakeChild(pid) {
  const c = new EventEmitter();
  c.pid = pid;
  c.stdout = new EventEmitter();
  c.stderr = new EventEmitter();
  c.stdout.on('data', () => {});     // 占位：防止没人监听时 EventEmitter 报错
  return c;
}

function setup({ deviceDelay = 0 } = {}) {
  const calls = [];
  const spawnChild = () => {
    const c = fakeChild(9000 + calls.length);
    calls.push(c);
    // 报 device：start() 等这一行才算"在听"。`deviceDelay` 模拟真实 python 开设备的几秒
    const report = () => c.stdout.emit('data', '{"event": "device", "mode": "device", "name": "测试设备"}\n');
    if (deviceDelay > 0) setTimeout(report, deviceDelay);
    else setImmediate(report);
    return c;
  };
  const listener = createListener({
    dir: join(home, 'audio'),
    python: 'python.exe',
    script,
    env: { ...process.env, DSH_HOME: home, DSH_SEE_AUDIO: '1' },
    log: () => {},
    pollMs: 1000,
    transcriber: { kind: 'fake', label: 'fake', transcribe: async () => ({ text: '' }) },
    spawnChild,
  });
  return { calls, listener };
}

test('旧进程晚到的 exit 不打翻新进程；也不会再起第三只', async () => {
  const { calls, listener } = setup();

  assert.equal((await listener.start()).ok, true);
  assert.equal(listener.state().enabled, true);
  assert.equal(calls.length, 1);

  // 换一只：stop 让第一只作废，再 start 第二只
  listener.stop('换一只');
  assert.equal(listener.state().enabled, false);
  assert.equal((await listener.start()).ok, true);
  assert.equal(listener.state().enabled, true);
  assert.equal(calls.length, 2);

  // 第一只的 exit 现在才到（Windows 上子进程退出回调晚一拍才是常态）
  calls[0].emit('exit', 0);

  assert.equal(listener.state().enabled, true, '旧 exit 把 enabled 置 false 了');
  assert.equal(listener.state().reason, '在听', '旧 exit 覆盖了新进程的 reason');
  assert.equal(calls.length, 2, '旧 exit 之后又起了第三只');

  listener.stop('收工');
  assert.equal(listener.state().enabled, false);
});

test('当前进程自己退出：仍然要正常收状态', async () => {
  const { calls, listener } = setup();
  assert.equal((await listener.start()).ok, true);
  calls[0].emit('exit', 0);
  assert.equal(listener.state().enabled, false);
  assert.match(listener.state().reason, /采集进程退出了/);
});

test('P2-6：等 device 期间被 stop，start 返回 false 且不许把自己写回"在听"', async () => {
  const { listener } = setup({ deviceDelay: 40 });
  const starting = listener.start();          // 不 await：applyAudioMode 就是这样起的
  await new Promise((r) => setTimeout(r, 5));
  listener.stop('切到只看');
  assert.equal(listener.state().enabled, false);

  const r = await starting;
  assert.equal(r.ok, false, 'stop 之后 start 仍报 ok /「在听」');
  assert.equal(listener.state().enabled, false, 'stop 之后尾段又把 enabled 置 true 了');
  assert.notEqual(listener.state().reason, '在听');
});
