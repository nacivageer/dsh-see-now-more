/**
 * host-tts.test.mjs — 「DSH 内置」这一档的单测（2026-12-09）。
 *
 * 用一个假的 `ctx.textToSpeech`（snapshot / resolve / synthesize）和一个假的
 * `spawn`（不真的起 ffplay）把整条链路跑一遍：状态判定、分块、剥标记、播放上报、
 * 失败降级、预渲染 wav，以及 `voice.js` 那层的配置识别与挂载。
 *
 * 真引擎的合成与出声只能真机验（需要 DSH 登录态），这里不碰网络。
 */

import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { PassThrough } from 'node:stream';
import test from 'node:test';

import { HOST_VOICE_SPEC, createHostTts, pcmWav, splitForSpeech, textForHostTts } from '../src/host-tts.js';
import { __resetSpeech } from '../src/speech.js';
import {
  attachedAdapters, detachAdapters, ensureConfiguredVoice, provideHostVoice,
  renderConfiguredVoice, voiceSignature,
} from '../src/voice.js';

function makeHome() {
  const dir = mkdtempSync(join(tmpdir(), 'see-host-tts-'));
  mkdirSync(join(dir, 'see-now'), { recursive: true });
  return dir;
}

function writeJson(dir, name, value) {
  writeFileSync(join(dir, name), JSON.stringify(value, null, 2), 'utf8');
}

/** 假宿主服务：状态、音色、分块数据都可调；`fail` 非空时合成抛错。 */
function makeService({
  phase = 'ready', voice = 'stella', sampleRate = 24000,
  chunks = [Buffer.from([1, 2, 3, 4])], fail = null, maxCharacters = 5000,
} = {}) {
  const spoken = [];
  return {
    spoken,
    snapshot: () => ({
      selected: 'deepseek-tts',
      providers: [{
        id: 'deepseek-tts',
        name: 'DeepSeek',
        audio: { encoding: 'pcm-s16le', sampleRate },
        voices: ['stella', 'tide'],
        voice,
        maxCharacters,
        availability: phase === 'ready' ? { phase } : { phase, reason: 'sign-in-required' },
      }],
    }),
    resolve: ({ text, voice: wanted }) => {
      if (text.length > maxCharacters) throw new Error('text too long');
      spoken.push(text);
      return { text, voice: wanted ?? voice };
    },
    synthesize: async function* (spec, signal) {
      if (fail) throw new Error(fail);
      for (const chunk of chunks) {
        if (signal?.aborted) throw new Error('aborted');
        yield chunk;
      }
    },
  };
}

/** 假 ffplay：记下被写进 stdin 的 PCM，`finish` 时模拟播放结束。 */
function makeSpawn() {
  const state = { written: [], spawns: [], children: [] };
  const spawn = (cmd, args) => {
    const stdin = new PassThrough();
    const child = new EventEmitter();
    child.stdin = stdin;
    child.kill = () => { child.emit('close', 0); };
    stdin.on('data', (d) => state.written.push(Buffer.from(d)));
    stdin.on('finish', () => { setImmediate(() => child.emit('close', 0)); });
    state.spawns.push({ cmd, args });
    state.children.push(child);
    setImmediate(() => child.emit('spawn'));   // 真 spawn 成功后 Node 会发这个事件
    return child;
  };
  return { spawn, state };
}

/** 假总线：记 `spoken` / `skipped`，并留出手动触发 `due` 的入口。 */
function makeApi() {
  const events = [];
  let handler = null;
  return {
    events,
    api: {
      onSpeech: (fn) => { handler = fn; return () => { if (handler === fn) handler = null; }; },
      emitSpeech: (e) => events.push(e),
      emitSpoken: (e) => events.push({ ...e, state: 'spoken' }),
    },
    due: (text, at = null) => handler?.({ seq: 1, text, at, state: 'due' }),
  };
}

async function waitFor(fn, ms = 3000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if (fn()) return;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  throw new Error('timeout waiting for condition');
}

test('textForHostTts 和另外两个适配器同一套标记剥离', () => {
  assert.equal(textForHostTts('【急】快走'), '快走');
  assert.equal(textForHostTts('他说〔重读〕这句'), '他说重读这句');
  assert.equal(textForHostTts('先停一下‖再往下'), '先停一下，再往下');
  assert.equal(textForHostTts('拖长~的尾音'), '拖长的尾音');
  assert.equal(textForHostTts('**加粗**只排版'), '加粗只排版');
  assert.equal(textForHostTts(null), '');
});

test('splitForSpeech 按上限切块，尽量落在句末，拼回去等于原文', () => {
  const text = '第一句。'.repeat(90) + '最后一句没有标点';
  const parts = splitForSpeech(text, 200);
  assert.ok(parts.length > 1, `${parts.length} 块`);
  for (const p of parts) assert.ok(p.length <= 200, `${p.length} 字超了：${p.slice(0, 20)}…`);
  assert.equal(parts.join(''), text);
  // 有句号可用时不要硬切
  assert.ok(parts[0].endsWith('。'), parts[0].slice(-3));

  // 单句超长：退到逗号 / 硬切，不能丢字
  const long = '一'.repeat(900);
  const hard = splitForSpeech(long, 240);
  assert.equal(hard.join(''), long);
  assert.ok(hard.every((p) => p.length <= 240));
  assert.deepEqual(splitForSpeech('', 100), []);
});

test('pcmWav 拼出合法的 16 位单声道 wav 头', () => {
  const pcm = Buffer.alloc(4800, 7);          // 0.1 秒 @ 24 kHz
  const wav = pcmWav(pcm, 24000);
  assert.equal(wav.length, 44 + pcm.length);
  assert.equal(wav.toString('ascii', 0, 4), 'RIFF');
  assert.equal(wav.toString('ascii', 8, 12), 'WAVE');
  assert.equal(wav.readUInt16LE(20), 1);      // PCM
  assert.equal(wav.readUInt16LE(22), 1);      // 单声道
  assert.equal(wav.readUInt32LE(24), 24000);  // 采样率
  assert.equal(wav.readUInt16LE(34), 16);     // 位深
  assert.equal(wav.readUInt32LE(40), pcm.length);
});

test('status：服务不在 / 没登录 / 就绪 三种说法', () => {
  const off = createHostTts({ getService: () => null }).status();
  assert.equal(off.ok, false);
  assert.equal(off.reason, 'not-enabled');

  const needLogin = createHostTts({ getService: () => makeService({ phase: 'unavailable' }) }).status();
  assert.equal(needLogin.ok, false);
  assert.equal(needLogin.reason, 'sign-in-required');

  const ready = createHostTts({ getService: () => makeService({ voice: 'tide' }) }).status();
  assert.equal(ready.ok, true);
  assert.equal(ready.voice, 'tide');
  assert.equal(ready.sampleRate, 24000);
});

test('attach：due 到了就把 PCM 写进播放器，第一块音频到达时才报 spoken', async () => {
  const service = makeService({ chunks: [Buffer.from([1, 2]), Buffer.from([3, 4])] });
  const { spawn, state } = makeSpawn();
  const { api, events, due } = makeApi();
  const adapter = createHostTts({ getService: () => service, spawn, env: {} });
  const detach = await adapter.attach(api);
  try {
    due('你好');
    await waitFor(() => events.some((e) => e.state === 'spoken'));
    assert.deepEqual(Buffer.concat(state.written).toJSON().data, [1, 2, 3, 4]);
    assert.equal(state.spawns[0].cmd, 'ffplay');
    assert.ok(state.spawns[0].args.includes('pipe:0'));
    await waitFor(() => state.children[0].stdin.writableEnded);
  } finally {
    detach();
  }
});

test('attach：合成失败且一个字都没念 → 报 skipped，不卡住后面的句子', async () => {
  const service = makeService({ fail: '网络断了' });
  const { spawn } = makeSpawn();
  const { api, events, due } = makeApi();
  const adapter = createHostTts({ getService: () => service, spawn, env: {} });
  const detach = await adapter.attach(api);
  try {
    due('这一句会失败');
    await waitFor(() => events.some((e) => e.state === 'skipped'));
    assert.equal(events.some((e) => e.state === 'spoken'), false);
  } finally {
    detach();
  }
});

test('P2-1：ffplay 不存在（ENOENT）→ 只报 skipped，不报 spoken', async () => {
  const service = makeService();
  const spawn = () => {
    const child = new EventEmitter();
    child.stdin = new PassThrough();
    child.kill = () => {};
    // 真 spawn 在 ENOENT 时不抛，而是下一个 tick 发 error
    setImmediate(() => child.emit('error', Object.assign(new Error('spawn ffplay ENOENT'), { code: 'ENOENT' })));
    return child;
  };
  const { api, events, due } = makeApi();
  const adapter = createHostTts({ getService: () => service, spawn, env: {} });
  const detach = await adapter.attach(api);
  try {
    due('缺播放器');
    await waitFor(() => events.some((e) => e.state === 'skipped'));
    assert.equal(events.some((e) => e.state === 'spoken'), false, 'ENOENT 仍报了 spoken');
  } finally {
    detach();
  }
});

test('attach：服务不可用直接抛，原因能读（不假装挂上）', async () => {
  const adapter = createHostTts({ getService: () => makeService({ phase: 'unavailable' }) });
  await assert.rejects(() => adapter.attach(makeApi().api), /没登录 DeepSeek 账号/);
});

test('卸载（detach）掐掉正在念的那一句：job 上真的挂着 stop', async () => {
  const service = makeService();
  const spawned = [];
  // 播放器不自动结束：只有 kill 才算停 —— 这样 detach 有没有真掐掉一眼可见
  const spawn = () => {
    const stdin = new PassThrough();
    const child = new EventEmitter();
    child.stdin = stdin;
    child.killed = false;
    child.kill = () => { child.killed = true; };
    setImmediate(() => child.emit('spawn'));
    spawned.push(child);
    return child;
  };
  const { api, events, due } = makeApi();
  const adapter = createHostTts({ getService: () => service, spawn, env: {} });
  const detach = await adapter.attach(api);
  due('这句念到一半');
  await waitFor(() => events.some((e) => e.state === 'spoken'));
  detach();
  assert.equal(spawned.length, 1);
  assert.equal(spawned[0].killed, true, '以前 attach 只拿得到 r.job，job.stop 是 undefined');
});

test('render：直接写 PCM wav，不依赖 ffplay / ffmpeg', async () => {
  const dir = makeHome();
  const out = join(dir, 'bye.wav');
  const service = makeService({ chunks: [Buffer.alloc(480, 1), Buffer.alloc(480, 2)], sampleRate: 24000 });
  try {
    const adapter = createHostTts({ getService: () => service, env: {} });
    const r = await adapter.render('等我回来', { out });
    assert.equal(r.ok, true, r.reason);
    const wav = readFileSync(out);
    assert.equal(wav.toString('ascii', 0, 4), 'RIFF');
    assert.equal(wav.readUInt32LE(24), 24000);
    assert.equal(wav.readUInt32LE(40), 960);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('voice.js：host 档能识别、能挂上、签名带服务状态、能预渲染', async () => {
  const dir = makeHome();
  const service = makeService({ voice: 'stella' });
  writeJson(dir, 'voice.json', { host: 'dsh' });
  writeJson(dir, 'see-now.json', {});
  const env = { DSH_HOME: dir };
  provideHostVoice(() => service);
  try {
    assert.ok(voiceSignature(env).startsWith(`${HOST_VOICE_SPEC}|ready:stella`), voiceSignature(env));
    const r = await ensureConfiguredVoice({ env });
    assert.equal(r.ok, true, r.reason);
    assert.ok(attachedAdapters().includes(HOST_VOICE_SPEC), attachedAdapters().join(','));

    const out = join(dir, 'bye.wav');
    const rr = await renderConfiguredVoice('等我回来', out, { env });
    assert.equal(rr.ok, true, rr.reason);
    assert.equal(readFileSync(out).toString('ascii', 0, 4), 'RIFF');
  } finally {
    await detachAdapters();
    provideHostVoice(null);
    __resetSpeech();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('voice.js：服务取不到时 host 档报原因、不抛', async () => {
  const dir = makeHome();
  writeJson(dir, 'voice.json', { host: 'dsh' });
  const env = { DSH_HOME: dir };
  provideHostVoice(() => null);
  try {
    const r = await ensureConfiguredVoice({ env });
    assert.equal(r.ok, false);
    assert.match(String(r.reason), /语音朗读.*没启用|not-enabled|attach failed/);
    // 签名仍然非空（否则 restart-bye 会以为「没配声音」）
    assert.ok(voiceSignature(env).includes('down:not-enabled'), voiceSignature(env));
  } finally {
    await detachAdapters();
    provideHostVoice(null);
    rmSync(dir, { recursive: true, force: true });
  }
});
