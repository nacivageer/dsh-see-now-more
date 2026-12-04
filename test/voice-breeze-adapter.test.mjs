import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  adapterName, cacheKey, ffplayArgs, normalizeVolume, pickRegister, textForTts,
} from '../examples/voice-breeze-cli.mjs';

test('adapterName 是 breeze-cli', () => {
  assert.equal(adapterName, 'breeze-cli');
});

test('textForTts 剥掉 DSH 的语音标记，和 deepseek 适配器同一套规则', () => {
  assert.equal(textForTts('【急】快走'), '快走。');
  assert.equal(textForTts('【柔】慢一点'), '慢一点。');
  assert.equal(textForTts('他说〔重读〕这句'), '他说重读这句。');
  assert.equal(textForTts('先停一下‖再往下'), '先停一下，再往下。');
  assert.equal(textForTts('拖长~的尾音'), '拖长的尾音。');
  assert.equal(textForTts('**加粗**只排版'), '加粗只排版。');
  assert.equal(textForTts(''), '');
  assert.equal(textForTts(null), '');
});

test('textForTts 给没有终止标点的句子补句号，已有的不重复加', () => {
  assert.equal(textForTts('过来看看新消息'), '过来看看新消息。');
  assert.equal(textForTts('过来看看新消息。'), '过来看看新消息。');
  assert.equal(textForTts('你看一眼？'), '你看一眼？');
  assert.equal(textForTts('好！'), '好！');
  assert.equal(textForTts('wait'), 'wait。');
  assert.equal(textForTts('wait.'), 'wait.');
});

test('textForTts 不动正文里的方括号内容（只去掉括号本身）', () => {
  assert.equal(textForTts('看【原文】吧'), '看原文吧。');
});

test('【…】里的词翻成重读指令，其余不受影响', async () => {
  const { emphasisWords, instructionsWithEmphasis } = await import('../examples/voice-breeze-cli.mjs');
  assert.deepEqual(emphasisWords('现在只开了【视觉】'), ['视觉']);
  assert.deepEqual(emphasisWords('现在【视觉】和【听觉】都开了。'), ['视觉', '听觉']);
  assert.deepEqual(emphasisWords('现在只开了【听觉】，会【黑听抬头】'), ['听觉', '黑听抬头']);
  assert.deepEqual(emphasisWords('没有标记的句子'), []);
  assert.equal(
    instructionsWithEmphasis('基础指令。', '现在只开了【视觉】'),
    '基础指令。 重读「视觉」，其余保持平稳。',
  );
  assert.equal(instructionsWithEmphasis('', '没有标记的句子'), '');
});

test('announce 的 origin 直接指定档位，别的不受影响', async () => {
  const { registerFromOrigin } = await import('../examples/voice-breeze-cli.mjs');
  assert.equal(registerFromOrigin('announce:long'), 'long');
  assert.equal(registerFromOrigin('announce:short'), 'short');
  assert.equal(registerFromOrigin('announce:reaction'), 'reaction');
  assert.equal(registerFromOrigin('chat'), null);
  assert.equal(registerFromOrigin('announce:乱写'), null);
  assert.equal(registerFromOrigin(null), null);
  // 强制档位优先于按字数的分档
  assert.equal(pickRegister('字'.repeat(200), { origin: 'announce:short' }), 'short');
});

test('pickRegister 按 60 字分档，边界值算短句', () => {
  const s60 = '字'.repeat(60);
  assert.equal(pickRegister(s60), 'short');
  assert.equal(pickRegister(`${s60}字`), 'long');
  assert.equal(pickRegister(''), 'short');
});

test('固定播报：精炼档用对话档，其它范围用反应档', () => {
  const line = '我发了【新】消息。';
  assert.equal(pickRegister(line, { scope: 'full' }), 'short');
  assert.equal(pickRegister(line, { scope: 'notify' }), 'reaction');
  assert.equal(pickRegister(line, { scope: 'reaction' }), 'reaction');
  assert.equal(pickRegister(line, { scope: 'off' }), 'reaction');
  assert.equal(pickRegister(line), 'reaction', '没传 scope 时按非精炼算');
  // 固定句不受字数影响
  assert.equal(pickRegister('现在只开了【视觉】', { scope: 'full' }), 'short');
  // 普通短句在精炼档仍是对话档，跟固定句走同一条嗓子
  assert.equal(pickRegister('好，那就这样。', { scope: 'full' }), 'short');
});

test('陪看即时反应（speakScope=reaction）整段走反应档，不看字数', () => {
  const longText = '字'.repeat(200);
  assert.equal(pickRegister('短句', { scope: 'reaction' }), 'reaction');
  assert.equal(pickRegister(longText, { scope: 'reaction' }), 'reaction');
  // 其它范围不受影响：短句仍是对话档，长文仍是长文档
  assert.equal(pickRegister('短句', { scope: 'full' }), 'short');
  assert.equal(pickRegister(longText, { scope: 'notify' }), 'long');
  assert.equal(pickRegister('短句', { scope: 'off' }), 'short');
});

test('pickRegister 的 longAt 可调', () => {
  assert.equal(pickRegister('一二三四五', { longAt: 4 }), 'long');
  assert.equal(pickRegister('一二三四五', { longAt: 5 }), 'short');
});

test('cacheKey 只对「音色 + 指令 + 文本」敏感', () => {
  const base = { voice: 'voc_a', instructions: 'i', text: '同一句' };
  assert.equal(cacheKey(base), cacheKey({ ...base }));

  assert.notEqual(cacheKey(base), cacheKey({ ...base, voice: 'voc_b' }));
  assert.notEqual(cacheKey(base), cacheKey({ ...base, instructions: 'j' }));
  assert.notEqual(cacheKey(base), cacheKey({ ...base, text: '另一句' }));

  // 只差表演标记、剥完是同一段正文的两句，共用一个缓存（不重复扣费）
  assert.equal(
    cacheKey({ voice: 'voc_a', instructions: '', text: textForTts('【急】快走') }),
    cacheKey({ voice: 'voc_a', instructions: '', text: textForTts('快走') }),
  );

  // 空指令与没有指令同键：老配置不写 instructions 也能命中
  assert.equal(cacheKey({ ...base, instructions: '' }), cacheKey({ ...base, instructions: undefined }));
});

test('音量 clamp 0–100，缺省 / 坏值按 100', () => {
  assert.equal(normalizeVolume(undefined), 100);
  assert.equal(normalizeVolume(null), 100);
  assert.equal(normalizeVolume(''), 100);
  assert.equal(normalizeVolume('nope'), 100);
  assert.equal(normalizeVolume(0), 0, '0 是合法静音，不能退回 100');
  assert.equal(normalizeVolume('40'), 40);
  assert.equal(normalizeVolume(42.6), 43);
  assert.equal(normalizeVolume(150), 100);
  assert.equal(normalizeVolume(-5), 0);
});

test('ffplay 参数带 -volume，且音量在输入文件之前', () => {
  const args = ffplayArgs('C:/tmp/a.mp3', 40);
  const i = args.indexOf('-volume');
  assert.ok(i >= 0, args.join(' '));
  assert.equal(args[i + 1], '40');
  assert.equal(args.at(-1), 'C:/tmp/a.mp3');
  assert.ok(i < args.length - 1);
  // 缺省按 100，别把缺配置变成静音
  assert.equal(ffplayArgs('C:/tmp/a.mp3', undefined)[args.indexOf('-volume') + 1], '100');
});

test('attach 在没有 breeze 可执行文件时明确报错，而不是静默挂上', async () => {
  const { attach } = await import('../examples/voice-breeze-cli.mjs');
  const api = { onSpeech: () => () => {}, emitSpeech: () => {}, emitSpoken: () => {} };
  await assert.rejects(
    () => attach(api, { binary: 'C:/definitely/not/here/breeze.exe', voice_short: 'voc_x' }),
    /找不到能跑的 breeze CLI/,
  );
});

test('attach 在没有音色时报错（音色 id 只放本机配置，不进仓库）', async () => {
  const { attach } = await import('../examples/voice-breeze-cli.mjs');
  const api = { onSpeech: () => () => {}, emitSpeech: () => {}, emitSpoken: () => {} };
  // 用一个必存在的命令冒充 breeze：这里只验「缺音色」这条分支
  await assert.rejects(
    () => attach(api, { binary: process.execPath, voice_short: '' }),
    /没有音色/,
  );
});
