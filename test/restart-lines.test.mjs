/**
 * restart-lines.test.mjs — 重启回来那句「我回来了」的轮换状态（2026-12-04）。
 *
 * 三句候选每次重启只说一句，而重启就是换进程 —— 轮换状态必须落盘，否则「不连着重复」
 * 只是进程内的错觉。这里钉两件事：**不与上两次重复**、**状态坏了也能说**。
 * 最后守一次接线（模块写了没人调 = 白做）。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { RESTART_BACK_FILE, isRestartReceiptEvent, pickRestartBack, pickRestartNotice } from '../src/restart-lines.js';
import { RESTART_BACK_OBSERVER, RESTART_BACK_VARIANTS, RESTART_NOTICE_VARIANTS, RESTART_OBSERVER_START } from '../src/canned-lines.js';
import { RESTART_RECEIPT_MARK } from '../src/host-info.js';

const freshDir = () => mkdtempSync(join(tmpdir(), 'see-restart-back-'));

test('pickRestartBack：三句轮换，不与上两次重复', () => {
  const dir = freshDir();
  // rng 恒取第一条：候选池的顺序就是「最近两次没说过」的顺序
  const got = Array.from({ length: 7 }, () => pickRestartBack({ dir, rng: () => 0 }));
  for (const line of got) assert.ok(RESTART_BACK_VARIANTS.includes(line), `挑出了清单外的句子：${line}`);
  for (let i = 2; i < got.length; i += 1) {
    assert.notEqual(got[i], got[i - 1], `第 ${i + 1} 次撞了上一次`);
    assert.notEqual(got[i], got[i - 2], `第 ${i + 1} 次撞了上上次`);
  }
  assert.equal(new Set(got).size, RESTART_BACK_VARIANTS.length, '七次应当轮遍三句');
});

test('pickRestartBack：状态只留最近两次，文件坏了也照样挑一句', () => {
  const dir = freshDir();
  pickRestartBack({ dir, rng: () => 0 });
  pickRestartBack({ dir, rng: () => 0 });
  const saved = JSON.parse(readFileSync(join(dir, RESTART_BACK_FILE), 'utf8'));
  assert.ok(Array.isArray(saved.recent));
  assert.equal(saved.recent.length, 2);

  writeFileSync(join(dir, RESTART_BACK_FILE), '{broken', 'utf8');
  const line = pickRestartBack({ dir, rng: () => 0 });
  assert.ok(RESTART_BACK_VARIANTS.includes(line));
  const reread = JSON.parse(readFileSync(join(dir, RESTART_BACK_FILE), 'utf8'));
  assert.equal(reread.recent.at(-1), line, '坏状态要被重写成新的一句');
  assert.ok(existsSync(join(dir, RESTART_BACK_FILE)));
});

test('pickRestartNotice：排上重启那三句也轮换，状态落盘', () => {
  const dir = freshDir();
  const got = Array.from({ length: 7 }, () => pickRestartNotice({ dir, rng: () => 0 }));
  for (const line of got) assert.ok(RESTART_NOTICE_VARIANTS.includes(line), `挑出了清单外的句子：${line}`);
  for (let i = 2; i < got.length; i += 1) {
    assert.notEqual(got[i], got[i - 1], `第 ${i + 1} 次撞了上一次`);
    assert.notEqual(got[i], got[i - 2], `第 ${i + 1} 次撞了上上次`);
  }
  assert.equal(new Set(got).size, RESTART_NOTICE_VARIANTS.length, '七次应当轮遍三句');
  assert.ok(existsSync(join(dir, 'restart-notice.json')));
});

test('index.js：排重启时说了提示句，收到回执时说了回来那句（源码守卫）', () => {
  const src = readFileSync(new URL('../src/index.js', import.meta.url), 'utf8');
  // 排上重启：只说一次，重复排不重复念；三句轮换走 pickRestartNotice
  assert.match(src, /const noticeLine = !q\.already && speakHere \? pickRestartNotice\(\{ dir: chatDir\(\) \}\) : null/,
    '排上重启没有走轮换（或没有防重复）');
  assert.match(src, /if \(noticeLine\) void speakFixedLine\(noticeLine, 'restart-notice'\)/,
    '排上重启没有播提示句');
  assert.match(src, /const speakHere = !bound \|\| bound === who/,
    '排上重启没判「绑定的是不是发起会话」');
  // flush 之后只登记，不立刻发声（2026-12-04 用户实报：语音比模型收到回执早 7–9 秒）
  assert.match(src, /pendingRestartBack = \{ sid, messageId: w\.messageId \?\? '', at: Date\.now\(\) \}/,
    '回执送进会话后没有登记待播状态');
  // 等回执消息自己的 user/message 事件到了才挑一句、再说
  const hook = src.slice(src.indexOf("ctx.on('session/event'"), src.indexOf('const stopLoop'));
  assert.match(hook, /isRestartReceiptEvent\(event, pendingRestartBack\)/, '事件钩子里没认回执那条消息');
  assert.match(hook, /speakFixedLine\(pickRestartBack\(\{ dir: chatDir\(\) \}\), 'restart-back'\)/,
    '认出回执后没有播「我回来了」');
  // 语音跟着窗里正在看的会话：绑的是别人就不在那语境里说「我继续」（2026-12-04 用户定）
  assert.match(hook, /const bound = boundSessionNow\(\)/, '回执发声前没看绑定会话');
  assert.match(hook, /if \(!bound \|\| bound === id\)/, '没有「绑定会话是别人就不念」的判断');
  // 两种回执：窗里那条只告知、不叫醒（投绑定会话）；带「继续」的模型回执只投发起会话
  assert.match(src, /appendNotice\(back\.text, boundSessionNow\(\) \?\? ''\)/,
    '窗里那条告知没投给绑定会话');
  assert.match(src, /const sid = String\(back\.intent\?\.session \|\| ''\)/,
    'sid 还在回退到绑定会话（会把非发起会话叫醒）');
  assert.match(src, /只留窗里那条告知，不叫醒模型/, '空 sid 分支没写清楚为什么谁都不叫');
  // 窗按钮（没有发起者）回来只说旁观那句：没人被叫停，就不能说「我继续」
  const noInitiator = src.slice(src.indexOf('只留窗里那条告知，不叫醒模型'),
    src.indexOf('只留窗里那条告知，不叫醒模型') + 600);
  assert.match(noInitiator, /speakFixedLine\(RESTART_BACK_OBSERVER, 'restart-back'\)/,
    '窗按钮回来没有旁观那句');
  // 发起会话 ≠ 绑定会话：绑定那边也要有回来那句（旁观的版本）
  assert.match(src, /if \(boundNow && boundNow !== sid\) \{\s*void speakFixedLine\(RESTART_BACK_OBSERVER, 'restart-back'\);/,
    '绑定会话不是发起者时没有出旁观那句');
  // 文案只有一份：index.js 的**代码**里不许再硬编码那几句（注释里提到不算）
  const code = src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
  for (const line of [...RESTART_BACK_VARIANTS, ...RESTART_NOTICE_VARIANTS, RESTART_OBSERVER_START]) {
    assert.ok(!code.includes(line), `index.js 里出现了硬编码的「${line}」`);
  }
});

test('窗侧：不是自己发起的重启播 hello，发起者播 bye（源码守卫）', () => {
  const win = readFileSync(new URL('../examples/floating-chat/window.py', import.meta.url), 'utf8');
  assert.match(win, /def _restart_cue\(self, by: str\)/, '缺 _restart_cue');
  assert.match(win, /if by == "window":[\s\S]{0,40}return "hello"/, '窗按钮没走 hello');
  assert.match(win, /sid == bound\) else "hello"/, '别的会话排的队没走 hello');
  assert.match(win, /restart_hello_wav\(\) if kind == "hello"/, '播放时没区分 hello / bye');
  const idx = readFileSync(new URL('../src/index.js', import.meta.url), 'utf8');
  assert.match(idx, /void ensureRestartHello\(\{ log \}\)/, '宿主没有预渲染 hello 那条 wav');
  const hello = readFileSync(new URL('../src/restart-hello.js', import.meta.url), 'utf8');
  assert.match(hello, /RESTART_OBSERVER_START/, 'hello 渲染器没用固定句常量');
});

test('isRestartReceiptEvent：认消息 id，也认回执的文字标记', () => {
  const idEvent = { type: 'user/message', data: { id: 'm-1', content: [{ type: 'text', text: '随便一句' }] } };
  assert.equal(isRestartReceiptEvent(idEvent, { messageId: 'm-1' }), true);
  // 宿主换了 id 时，退回文字标记兜底
  const markEvent = {
    type: 'user/message',
    data: { id: 'm-2', content: [{ type: 'text', text: `${RESTART_RECEIPT_MARK}已回到 v1` }] },
  };
  assert.equal(isRestartReceiptEvent(markEvent, { messageId: 'm-1' }), true);
  assert.equal(isRestartReceiptEvent({ type: 'user/message', data: { id: 'm-2', content: [{ type: 'text', text: '普通消息' }] } }, { messageId: 'm-1' }), false);
  assert.equal(isRestartReceiptEvent({ type: 'turn/start', data: {} }, { messageId: 'm-1' }), false, '别的类型不算');
  assert.equal(RESTART_RECEIPT_MARK, '（看屏幕 · 系统回执）', '标记是回执与识别两侧共用的常量');
});
