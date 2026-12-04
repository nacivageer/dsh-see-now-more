/**
 * canned-lines.test.mjs — 预渲染清单与源码里的文案不许漂移，轮换器不许连着复读。
 *
 * `scripts/prerender-voice-lines.mjs` 把固定播报提前合成进缓存。文案一旦改了而清单没跟，
 * 缓存就永远命中不了——不报错，只是悄悄每次重新花钱。这条守卫就是那道门。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import {
  ANNOUNCE, ANNOUNCE_REGISTER, CANNED_LINES, LONG_HINT_LINE, NOTIFY_RECENT_MS, NOTIFY_RECENT_ONLY,
  NOTIFY_VARIANTS, PRESET_ANNOUNCE, PRESET_REMINDER, PRESET_WANTS_VISION, RESTART_BACK_OBSERVER,
  RESTART_BACK_VARIANTS, RESTART_NOTICE, RESTART_NOTICE_VARIANTS, RESTART_OBSERVER_START,
  RESULT_KINDS, announceFor, cannedRegister, createRotator, isCannedLine, notifyLine, registersForCanned,
} from '../src/canned-lines.js';
import { MODE_ANNOUNCE } from '../src/mode-announce.js';

test('index.js 用的是清单里的常量，没有第二份硬编码文案', () => {
  const src = readFileSync(new URL('../src/index.js', import.meta.url), 'utf8');
  assert.match(src, /import \{[^}]*notifyLine[^}]*\} from '\.\/canned-lines\.js'/, '没导入 notifyLine');
  assert.match(src, /payload = notifyLine\(\)/, 'notify 档没走轮换器');
  assert.match(src, /LONG_HINT_LINE/, '超长提示没接常量');
  assert.match(src, /action === 'announce'/, 'announce 动作没有分支');
  assert.ok(!src.includes('我发了【新】消息。'), 'index.js 里又出现了硬编码的原句');
});

test('announce：每个 kind 都有句子和档位，收尾类走长文档档', () => {
  const kinds = Object.keys(ANNOUNCE);
  assert.ok(kinds.length >= 7, `kind 只有 ${kinds.length} 个`);
  for (const kind of kinds) {
    assert.ok(ANNOUNCE[kind].length > 0, `${kind} 没有句子`);
    assert.match(ANNOUNCE_REGISTER[kind], /^(short|long|reaction)$/, `${kind} 的档位不合法`);
  }
  // 好消息用干练，坏消息和带遗留的收尾用诚恳（慢、有重量）
  assert.equal(ANNOUNCE_REGISTER.done, 'short');
  for (const kind of ['partial', 'failed']) {
    assert.equal(ANNOUNCE_REGISTER[kind], 'long', `${kind} 该用诚恳档`);
  }
  assert.equal(announceFor('progress'), ANNOUNCE.progress);
  assert.equal(announceFor('没这个'), null);
});

test('模式播报钉干练档，不再跟着朗读范围走', () => {
  assert.equal(cannedRegister('现在只开了【视觉】'), 'short');
  assert.equal(cannedRegister('现在只开了视觉。'), 'short');
  assert.equal(cannedRegister(NOTIFY_VARIANTS[0]), null, '通知句不该钉档');
  assert.deepEqual(registersForCanned('现在【视觉】和【听觉】都开了。'), ['short']);
});

test('registersForCanned：通知与播报两档，announce 只渲染它自己那档', () => {
  assert.deepEqual(registersForCanned(NOTIFY_VARIANTS[0]), ['short', 'reaction']);
  assert.deepEqual(registersForCanned('现在只开了【视觉】'), ['short']);
  for (const kind of Object.keys(ANNOUNCE)) {
    assert.deepEqual(registersForCanned(ANNOUNCE[kind]), [ANNOUNCE_REGISTER[kind]]);
  }
});

test('四档模式播报一条不少地进了清单', () => {
  for (const line of Object.values(MODE_ANNOUNCE)) {
    assert.ok(CANNED_LINES.includes(line), `清单缺了模式播报「${line}」`);
  }
  assert.ok(CANNED_LINES.includes(LONG_HINT_LINE));
});

test('重启前后那几句：逐字对得上，进清单，钉干练档', () => {
  // 文案是用户定的（2026-12-04），改一个字就是改行为，所以逐字钉住
  assert.deepEqual([...RESTART_NOTICE_VARIANTS], [
    '稍等，我把dsh重启一下。',
    '我在排队等着重启了。',
    '窗里已经排上了重启的队。',
  ]);
  assert.equal(RESTART_NOTICE, RESTART_NOTICE_VARIANTS[0], '旧名要指回第一句');
  assert.deepEqual([...RESTART_BACK_VARIANTS], ['我回来了。', '看来重启成功了。', '好了，我继续。']);
  for (const line of [...RESTART_NOTICE_VARIANTS, ...RESTART_BACK_VARIANTS, RESTART_OBSERVER_START]) {
    assert.ok(CANNED_LINES.includes(line), `清单里缺「${line}」—— 预渲染不会覆盖它`);
    assert.equal(cannedRegister(line), 'short', `「${line}」该钉干练档`);
    assert.deepEqual(registersForCanned(line), ['short']);
  }
});

test('不是自己发起的那一路：开头一句「嗯？」，回来一句「看来重启成功了。」', () => {
  // 用户 2026-12-04 定：旁观者不说「我让 dsh 重启了」，也不说「我继续」
  assert.equal(RESTART_OBSERVER_START, '嗯？DSH在重启？');
  assert.ok(!RESTART_OBSERVER_START.includes('继续'));
  assert.ok(CANNED_LINES.includes(RESTART_OBSERVER_START));

  assert.equal(RESTART_BACK_OBSERVER, '看来重启成功了。');
  assert.ok(RESTART_BACK_VARIANTS.includes(RESTART_BACK_OBSERVER), '旁观回来那句取自轮换里的中性句');
  assert.ok(!RESTART_BACK_OBSERVER.includes('继续'), '旁观者不能说「继续」');
  // 别名不重复进清单（重复 = 白花一次合成费）
  assert.equal(CANNED_LINES.filter((x) => x === RESTART_BACK_OBSERVER).length, 1);
  assert.equal(CANNED_LINES.filter((x) => x === RESTART_NOTICE).length, 1);
});

test('预设四档与提醒句：逐字对得上，进清单，钉干练档', () => {
  // 文案是用户定的（2026-12-04），逐字钉住；键要和 window.py 的 PRESET_OPTIONS 对齐
  assert.deepEqual({ ...PRESET_ANNOUNCE }, {
    none: '好，预设回到默认了。',
    game: '好，切到游戏模式了。',
    text: '需要读字幕是吧，我会盯紧一点。',
    off: '读字幕关掉了。',
  });
  assert.equal(PRESET_REMINDER, '现在没在看屏幕，预设不会自己开，要看的时候说一声。');
  // 只有「像要开始看/读」的两档配提醒；无 / 关读字幕是复位和关掉，补了是啰嗦
  assert.deepEqual([...PRESET_WANTS_VISION], ['game', 'text']);
  for (const line of [...Object.values(PRESET_ANNOUNCE), PRESET_REMINDER]) {
    assert.ok(CANNED_LINES.includes(line), `清单里缺「${line}」—— 预渲染不会覆盖它`);
    assert.equal(cannedRegister(line), 'short', `「${line}」该钉干练档`);
    assert.deepEqual(registersForCanned(line), ['short']);
  }
});

test('docs/固定句.md：清单里每条都原样在文档里（发版前核文档用）', () => {
  const doc = readFileSync(new URL('../docs/固定句.md', import.meta.url), 'utf8');
  for (const line of [...CANNED_LINES, ...Object.values(ANNOUNCE)]) {
    assert.ok(doc.includes(line), `文档缺「${line}」—— 改文案时同步 docs/固定句.md`);
  }
});

test('index.js：预设变了会报一句，没在采集时补一句提醒（源码守卫）', () => {
  const src = readFileSync(new URL('../src/index.js', import.meta.url), 'utf8');
  const start = src.indexOf('const gameWatcher');
  assert.ok(start > 0, 'index.js 里找不到 gameWatcher');
  const body = src.slice(start, src.indexOf('}, 1500);', start));
  assert.match(body, /PRESET_ANNOUNCE\[presetNow\]/, '预设变化没接固定句');
  assert.match(body, /const hintVision = !watching && PRESET_WANTS_VISION\.has\(presetNow\)/,
    '提醒句的触发条件不对（只有游戏 / 读字幕该补）');
  assert.match(body, /if \(hintVision\) presetLines\.push\(PRESET_REMINDER\)/, '该补提醒时没补');
  assert.match(body, /void speakFixedLine\(presetLines, 'preset'\)/, '预设变化没有发声');
  assert.match(body, /visionTail/, '系统气泡没说明「预设不会开视觉」');
  assert.match(body, /预设只调视觉循环和读字，不会开视觉/, '给模型的 note 没说明它不碰视觉');
});

test('清单里没有重复句（重复 = 白花一次合成费）', () => {
  const seen = new Set();
  for (const line of [...CANNED_LINES, ...Object.values(ANNOUNCE)]) {
    assert.ok(!seen.has(line), `重复的固定句：${line}`);
    seen.add(line);
  }
});

test('新消息提示至少留 4 种变体', () => {
  assert.ok(NOTIFY_VARIANTS.length >= 4, `只有 ${NOTIFY_VARIANTS.length} 种`);
});

test('轮换器保证不与上两次重复', () => {
  const pick = createRotator(['a', 'b', 'c', 'd'], { avoidLast: 2 });
  let prev = '';
  let prev2 = '';
  for (let i = 0; i < 200; i += 1) {
    const got = pick();
    assert.notEqual(got, prev, `第 ${i} 次撞了上一次`);
    assert.notEqual(got, prev2, `第 ${i} 次撞了上上次`);
    prev2 = prev;
    prev = got;
  }
});

test('轮换器的池子始终留足 4 句可选', () => {
  const items = ['a', 'b', 'c', 'd', 'e', 'f'];
  const seen = new Set();
  const pick = createRotator(items, { avoidLast: 2 });
  for (let i = 0; i < 50; i += 1) seen.add(pick());
  assert.equal(seen.size, items.length, '50 次应当覆盖全部候选');
});

test('轮换器可注入 rng（确定性）', () => {
  const seq = [0, 0.9, 0.4, 0.7];
  let i = 0;
  const pick = createRotator(['a', 'b', 'c', 'd'], { avoidLast: 2, rng: () => seq[(i += 1) % seq.length] });
  const out = [pick(), pick(), pick(), pick()];
  assert.equal(new Set(out).size >= 2, true);
});

test('候选不够（< avoidLast + 2）直接报错，不悄悄退化', () => {
  assert.throws(() => createRotator(['a', 'b', 'c'], { avoidLast: 2 }), /候选句不够/);
  assert.throws(() => createRotator(['a', 'a', 'b', 'c'], { avoidLast: 2 }), /重复/);
});

test('notifyLine 隔得久时不带「刚刚 / 又」的句子', () => {
  let t = 5_000_000;
  notifyLine(t);
  const long = NOTIFY_RECENT_MS + 60_000;
  for (let i = 0; i < 60; i += 1) {
    t += long;
    const got = notifyLine(t);
    assert.ok(!NOTIFY_RECENT_ONLY.has(got), `隔了${Math.round(long / 60000)}分钟还说「${got}」`);
  }
});

test('notifyLine 间隔短时会出现「刚刚我又发了…」这类句子', () => {
  let t = 9_000_000;
  notifyLine(t);
  const seen = new Set();
  for (let i = 0; i < 80; i += 1) {
    t += 1000;
    seen.add(notifyLine(t));
  }
  assert.ok([...seen].some((line) => NOTIFY_RECENT_ONLY.has(line)), '短间隔下从未抽到「刚刚」类句子');
});

test('notifyLine 跑 100 次也不连着复读', () => {
  let prev = '';
  let prev2 = '';
  for (let i = 0; i < 100; i += 1) {
    const got = notifyLine();
    assert.ok(NOTIFY_VARIANTS.includes(got), `冒出了清单外的句子：${got}`);
    assert.notEqual(got, prev);
    assert.notEqual(got, prev2);
    prev2 = prev;
    prev = got;
  }
});

test('isCannedLine 认得出带重读标记的同一句', () => {
  assert.equal(isCannedLine('我发了【新】消息。'), true);
  assert.equal(isCannedLine('我发了新消息。'), true);
  assert.equal(isCannedLine('现在〔视觉〕和〔听觉〕都开了。'), true);
  assert.equal(isCannedLine('我发了新消息'), false, '少个句号就不是同一句了');
  assert.equal(isCannedLine('这句是我随手写的'), false);
  assert.equal(isCannedLine(''), false);
});
