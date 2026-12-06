/**
 * listen-source.test.mjs — 声源（`listen.source`）从配置到 `listen.py` 的那一段（2026-12-06）。
 *
 * 为什么要有这一组：旧行为是**整机回环 + 装聋**（`quiet-until` 窗口），
 * 每念一句就整段不听 —— 40 字聋 16 秒，视频台词和用户说话一起丢。
 * 按进程抓（`--source process`）之后自己的 TTS 进不来，那个窗口才关得掉。
 *
 * 三条都不适合"起个真进程听一段"来验（要音频设备、要一个正在出声的进程）：
 *   1. 配置怎么读 —— 写错一个词就悄悄退回整机回环，最坏的情况是用户以为开了；
 *   2. 参数怎么拼 —— 少一个 `--process` 就还是整机回环，日志上看不出来；
 *   3. Python 报的 `device` 事件怎么翻成 status 的声源行。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { readTuning, LISTEN_DEFAULTS } from '../src/tuning.js';
import { buildListenArgs, sourceFromEvent } from '../src/listen.js';

/** 用假文件读，不碰磁盘。 */
function read(raw) {
  return readTuning({
    env: { DSH_HOME: 'C:/nonexistent-see-now' },
    readFile: () => JSON.stringify(raw),
  });
}

// ---- 配置 ----

test('默认 source=auto、targetProcess 为空：旧配置仍按回落链走', () => {
  const t = read({});
  assert.equal(t.listen.source, 'auto');
  assert.equal(t.listen.targetProcess, '');
  assert.deepEqual(t.warnings, []);
});

test('source 三个值都收，且不报 warning', () => {
  for (const source of ['auto', 'device', 'process']) {
    const t = read({ listen: { source } });
    assert.equal(t.listen.source, source);
    assert.deepEqual(t.warnings, [], `${source} 报了假 warning`);
  }
});

test('source 写错：退回 auto 并报一条（静默退回等于用户以为开了）', () => {
  const t = read({ listen: { source: 'proc' } });
  assert.equal(t.listen.source, LISTEN_DEFAULTS.source);
  assert.ok(t.warnings.some((w) => w.includes('listen.source')));
});

test('targetProcess：字符串去空白；不是字符串就报错并保持空', () => {
  const ok = read({ listen: { targetProcess: '  chrome.exe ' } });
  assert.equal(ok.listen.targetProcess, 'chrome.exe');
  assert.deepEqual(ok.warnings, []);

  const bad = read({ listen: { targetProcess: 42 } });
  assert.equal(bad.listen.targetProcess, '');
  assert.ok(bad.warnings.some((w) => w.includes('listen.targetProcess')));
});

// ---- 参数 ----

test('默认参数：带 --source auto，不带 --process', () => {
  const args = buildListenArgs({ ...LISTEN_DEFAULTS }, { out: 'C:/audio' });
  assert.deepEqual(args.slice(0, 4), ['--out', 'C:/audio', '--source', 'auto']);
  assert.equal(args.includes('--process'), false);
  assert.equal(args[args.indexOf('--silence') + 1], String(LISTEN_DEFAULTS.silence));
});

test('指定进程：--process 带原样名字（空格去掉，不猜后缀）', () => {
  const args = buildListenArgs({ ...LISTEN_DEFAULTS, source: 'process', targetProcess: ' chrome ' });
  assert.equal(args[args.indexOf('--source') + 1], 'process');
  assert.equal(args[args.indexOf('--process') + 1], 'chrome');
});

test('关掉临时字幕：--live 0，不带 live-min/step', () => {
  const args = buildListenArgs({ ...LISTEN_DEFAULTS, live: false });
  assert.equal(args[args.indexOf('--live') + 1], '0');
  assert.equal(args.includes('--live-min'), false);
});

// ---- 事件 → status ----

test('device 事件：按进程抓 / 整机回环 / 回落原因', () => {
  assert.deepEqual(
    sourceFromEvent({ event: 'device', name: 'chrome.exe (pid 42)', source: 'process' }),
    { mode: 'process', name: 'chrome.exe (pid 42)', fallback: null },
  );
  assert.deepEqual(
    sourceFromEvent({ event: 'device', name: '扬声器 [Loopback]', source: 'device' }),
    { mode: 'device', name: '扬声器 [Loopback]', fallback: null },
  );
  // 回落：Python 会带 fallback，status 必须写得出来（否则用户以为自己在不漏听的模式里）
  assert.deepEqual(
    sourceFromEvent({ event: 'device', name: '扬声器 [Loopback]', source: 'device', fallback: '没找到正在出声的进程' }),
    { mode: 'device', name: '扬声器 [Loopback]', fallback: '没找到正在出声的进程' },
  );
});

test('不是 device 事件：一律 null（别把 seg/skip 当成声源切换）', () => {
  for (const ev of [{ event: 'seg' }, { event: 'skip' }, { event: 'source-lost' }, null, 'device']) {
    assert.equal(sourceFromEvent(ev), null);
  }
});
