/**
 * listen-drop-visibility.test.mjs — 转写积压时丢段要可见（P1）。
 *
 * 背景：`drain()` 在整句音频堆到 40 段以上时会删掉最老的，那几段**永远不会再转写**，
 * 等于用户说过的话没有任何回调。以前这一步是静默的 —— status 里看不出"少台词"
 * 是因为队列在丢东西。这里守三件事：
 *  - 丢了要记账（`status.dropped.count` / `lastN`）；
 *  - 留 40 段这个策略不变，且留下的是**最新**的 40 段；
 *  - 日志里能看出丢了多少、丢了哪一段区间。
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { createListener } from '../src/listen.js';

function tmpHome() {
  const home = mkdtempSync(join(tmpdir(), 'dsh-listen-drop-'));
  mkdirSync(join(home, 'see-now'), { recursive: true });
  return home;
}

/** 一段 16 kHz 单声道 PCM16 WAV（转写器是假的，静音就够）。 */
function wav(seconds = 0.1, rate = 16_000) {
  const n = Math.round(seconds * rate);
  const buf = Buffer.alloc(44 + n * 2);
  buf.write('RIFF', 0, 'latin1');
  buf.writeUInt32LE(36 + n * 2, 4);
  buf.write('WAVE', 8, 'latin1');
  buf.write('fmt ', 12, 'latin1');
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(rate, 24);
  buf.writeUInt32LE(rate * 2, 28);
  buf.writeUInt16LE(2, 32);
  buf.writeUInt16LE(16, 34);
  buf.write('data', 36, 'latin1');
  buf.writeUInt32LE(n * 2, 40);
  return buf;
}

test('整句超过 40 段：丢最老的、记账、日志写明丢了哪一段区间', async () => {
  const home = tmpHome();
  const dir = join(home, 'see-now', 'audio');
  mkdirSync(dir, { recursive: true });

  // 45 段，段名里的时间戳就是排序键（drain 按它 sort）
  const base = Date.now() - 60_000;
  const stamps = [];
  for (let i = 0; i < 45; i++) {
    const t = base + i * 1000;
    stamps.push(t);
    writeFileSync(join(dir, `seg-${t}.wav`), wav());
  }

  const logs = [];
  const listener = createListener({
    dir,
    env: { DSH_HOME: home },
    // 转写一直失败：文件不会被消费掉，才能核「哪些段被删了」
    transcriber: { kind: 'test', label: '假转写器（失败）', async transcribe() { throw new Error('asr down'); } },
    log: (m) => logs.push(String(m)),
  });
  await listener.drain();

  const st = listener.state();
  assert.equal(st.dropped.count, 5, '丢了 5 段就要记 5 段');
  assert.equal(st.dropped.lastN, 5);
  assert.ok(st.dropped.lastAt > 0);

  // 策略没变：只留最新 40 段，最老的 5 段被删
  const left = readdirSync(dir).filter((n) => /^seg-\d+\.wav$/.test(n)).sort();
  assert.equal(left.length, 40);
  assert.ok(!left.includes(`seg-${stamps[0]}.wav`), '最老的那段应该被删');
  assert.ok(left.includes(`seg-${stamps[44]}.wav`), '最新的那段必须留着');

  const hit = logs.find((m) => m.includes('转写积压') && m.includes('5 段'));
  assert.ok(hit, `日志里要有一行写明丢了 5 段，实际：${logs.join(' | ')}`);
  assert.ok(hit.includes(`seg-${stamps[0]}.wav`), '日志要带丢弃区间的起点');
  assert.ok(hit.includes(`seg-${stamps[4]}.wav`), '日志要带丢弃区间的终点');
});

test('没超过 40 段：不记丢段，也不写那行日志', async () => {
  const home = tmpHome();
  const dir = join(home, 'see-now', 'audio');
  mkdirSync(dir, { recursive: true });
  const base = Date.now() - 30_000;
  for (let i = 0; i < 40; i++) {
    writeFileSync(join(dir, `seg-${base + i * 1000}.wav`), wav());
  }
  const logs = [];
  const listener = createListener({
    dir,
    env: { DSH_HOME: home },
    // 转写一直失败：文件不会被消费掉，才能核「哪些段被删了」
    transcriber: { kind: 'test', label: '假转写器（失败）', async transcribe() { throw new Error('asr down'); } },
    log: (m) => logs.push(String(m)),
  });
  await listener.drain();

  assert.equal(listener.state().dropped.count, 0);
  assert.equal(readdirSync(dir).filter((n) => /^seg-\d+\.wav$/.test(n)).length, 40);
  assert.ok(!logs.some((m) => m.includes('转写积压')));
});
