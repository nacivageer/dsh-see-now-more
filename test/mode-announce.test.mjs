/**
 * mode-announce.test.mjs — 切感官模式时那句播报（2026-12-04）。
 *
 * 两个判断分开测：**哪一档念什么**、**什么朗读范围才念**。文案是给耳朵听的固定回执，
 * 改一个字就是改行为，所以这里逐字钉住；最后再守一次接线（模块写了没人调 = 白做）。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { MODE_ANNOUNCE, modeAnnounceText, shouldAnnounceMode } from '../src/mode-announce.js';

const ROOT = join(import.meta.dirname, '..');

test('四档各一句，逐字对得上', () => {
  assert.deepEqual({ ...MODE_ANNOUNCE }, {
    both: '现在【视觉】和【听觉】都开了。',
    vision: '现在只开了【视觉】',
    audio: '现在只开了【听觉】，会【黑听抬头】',
    none: '现在全部感官【关闭】了',
  });
});

test('不认识的档位不念：空串，不会念出「undefined」', () => {
  assert.equal(modeAnnounceText('off'), '', 'off 不是一档模式，没有播报词');
  assert.equal(modeAnnounceText(undefined), '');
  assert.equal(modeAnnounceText('loud'), '');
});

test('朗读范围：只有「关」不念，其余三档都念', () => {
  assert.equal(shouldAnnounceMode('off'), false);
  assert.equal(shouldAnnounceMode(undefined), false);
  for (const scope of ['notify', 'reaction', 'full']) {
    assert.equal(shouldAnnounceMode(scope), true, `${scope} 应该播报`);
  }
});

test('index.js：切档处真的接上了（源码守卫，别只写模块不接线）', () => {
  const src = readFileSync(join(ROOT, 'src', 'index.js'), 'utf8');
  const body = src.slice(src.indexOf('const applyModeLive'), src.indexOf('let lastModeAt'));
  assert.match(body, /runner\.setMode\(m\);\s*void announceMode\(m\)/,
    '设置卡切档没有在钉住模式的同时播报');
  assert.ok(src.includes("announceMode('audio')"), 'listen 切到仅听没有播报');
});

test('index.js：回复朗读前也会重挂声音（源码守卫）', () => {
  // 2026-12-04 实报：卡上换成 DeepSeek，回复还是 edge 在念 —— 回复朗读不经过工具入口，
  // 而重挂只挂在工具入口，所以这里要"念之前自己 ensure"。
  const src = readFileSync(join(ROOT, 'src', 'index.js'), 'utf8');
  const start = src.indexOf('const speakAssistantReply');
  assert.ok(start > 0, 'index.js 里找不到 speakAssistantReply');
  const body = src.slice(start, src.indexOf('const voiceKeySource', start));
  assert.match(body, /await ensureConfiguredVoice/, '回复朗读前没有重挂声音');
  assert.match(body, /emitSpeech\(/, 'speakAssistantReply 没有发声');
});

test('index.js：播报前会按 voice.json 重挂声音（源码守卫）', () => {
  // 2026-12-04 实报：把声音从 edge 换成 SAPI 后切档，播报还是旧嗓子 —— 因为重挂只发生在
  // "下一次工具调用"，而切档是从 modeWatcher 进来的。这条钉住"念之前自己先 ensure"。
  const src = readFileSync(join(ROOT, 'src', 'index.js'), 'utf8');
  const start = src.indexOf('const announceMode');
  assert.ok(start > 0, 'index.js 里找不到 announceMode');
  const body = src.slice(start, src.indexOf('const applyModeLive', start));
  assert.match(body, /await ensureConfiguredVoice/, '播报前没有重挂声音');
  assert.match(body, /emitSpeech\(/, 'announceMode 没有真的发声');
});
