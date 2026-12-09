/**
 * restart-bye.test.mjs — 「重启告别」预渲染缓存的单测（2026-12-04）。
 *
 * 测的是缓存决策，不是合成：用一个假的适配器把字节写进 `out`，看
 * `ensureRestartBye()` 什么时候渲染、什么时候复用、什么时候静默。
 * 真引擎的合成 / wav 格式由 `scripts/check-restart-bye.py` 在真机上验。
 */

import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import { ensureRestartBye, restartByeFingerprint, restartByeLine, restartByePath, restartByeText } from '../src/restart-bye.js';

const DEFAULT_TEXT = 'Uh hum，我等 dsh 重启好了再说';

function makeHome() {
  const dir = mkdtempSync(join(tmpdir(), 'see-bye-'));
  mkdirSync(join(dir, 'see-now'), { recursive: true });
  return dir;
}

function envFor(dir) {
  return { DSH_HOME: dir };
}

function writeJson(dir, name, value) {
  writeFileSync(join(dir, name), JSON.stringify(value, null, 2), 'utf8');
}

/**
 * 假的适配器：每次 render 往 `counter` 追加一行，并写出足够大的假 wav。
 * 用文件记计数（dynamic import 有模块缓存，模块级变量只在第一次执行时初始化）。
 */
function makeAdapter(dir, { name = 'voice-fake.mjs', counter = 'renders.txt', fail = false } = {}) {
  const file = join(dir, name);
  const count = join(dir, counter);
  writeFileSync(file, `
import { appendFileSync, writeFileSync } from 'node:fs';
export async function render(text, { out }) {
  appendFileSync(${JSON.stringify(count)}, '1\\n');
  if (${fail ? 'true' : 'false'}) throw new Error('合成失败');
  writeFileSync(out, Buffer.alloc(2048, 7));
  return { ok: true };
}
export default function attach() { return () => {}; }
`, 'utf8');
  return { file, count };
}

function renders(count) {
  try { return readFileSync(count, 'utf8').trim().split('\n').filter(Boolean).length; } catch { return 0; }
}

function baseConfig(dir, { adapter = null, restartBye = undefined, tts = undefined } = {}) {
  const voice = adapter ? { adapter } : {};
  writeJson(dir, 'voice.json', voice);
  if (tts !== undefined) writeJson(dir, 'tts.json', tts);
  const cfg = {};
  if (restartBye !== undefined) cfg.restartBye = restartBye;
  writeJson(dir, 'see-now.json', cfg);
}

test('指纹第 3 段是适配器路径（窗按它判断告别缓存跟没跟上）', () => {
  const dir = makeHome();
  const { file } = makeAdapter(dir);
  baseConfig(dir, { adapter: file });
  try {
    // 段序是和 host_restart.py 的契约：版本|台词|声音签名(以适配器路径开头)|变体|pid。
    // 2026-12-04 把变体插到了第 3 段，窗从此永远判「不匹配」，每次重启白等 8 秒。
    const parts = restartByeFingerprint(envFor(dir)).split('|');
    assert.equal(parts[2], file, restartByeFingerprint(envFor(dir)));
    assert.ok(['live', 'full'].includes(parts[parts.length - 2]), parts.join('|'));
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('默认开：生成缓存与 meta，返回 ok', async () => {
  const dir = makeHome();
  const { file, count } = makeAdapter(dir);
  baseConfig(dir, { adapter: file });
  try {
    const r = await ensureRestartBye({ env: envFor(dir) });
    assert.equal(r.ok, true, r.reason);
    assert.equal(existsSync(restartByePath(envFor(dir))), true);
    assert.ok(readFileSync(restartByePath(envFor(dir))).length >= 1000);
    const meta = JSON.parse(readFileSync(join(dir, 'see-now', 'restart-bye.json'), 'utf8'));
    assert.equal(meta.text, DEFAULT_TEXT);
    assert.ok(meta.fingerprint);
    assert.equal(renders(count), 1);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('缓存命中：第二次不重新渲染', async () => {
  const dir = makeHome();
  const { file, count } = makeAdapter(dir);
  baseConfig(dir, { adapter: file });
  try {
    await ensureRestartBye({ env: envFor(dir) });
    const r = await ensureRestartBye({ env: envFor(dir) });
    assert.equal(r.cached, true);
    assert.equal(renders(count), 1);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('tts.json 变了 → 指纹变 → 重新渲染', async () => {
  const dir = makeHome();
  const { file, count } = makeAdapter(dir);
  baseConfig(dir, { adapter: file, tts: { voice: 'zh-CN-XiaoxiaoNeural' } });
  try {
    await ensureRestartBye({ env: envFor(dir) });
    writeJson(dir, 'tts.json', { voice: 'zh-CN-YunxiNeural' });
    const r = await ensureRestartBye({ env: envFor(dir) });
    assert.equal(r.ok, true);
    assert.equal(r.cached, undefined);
    assert.equal(renders(count), 2);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('台词改了 → 重新渲染', async () => {
  const dir = makeHome();
  const { file, count } = makeAdapter(dir);
  baseConfig(dir, { adapter: file });
  try {
    await ensureRestartBye({ env: envFor(dir) });
    writeJson(dir, 'see-now.json', { restartBye: '我去重启一下，等我回来' });
    const r = await ensureRestartBye({ env: envFor(dir) });
    assert.equal(r.ok, true);
    assert.equal(renders(count), 2);
    assert.equal(restartByeText(envFor(dir)), '我去重启一下，等我回来');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('restartBye: null / 空串 / false 都算关：不生成、不渲染', async () => {
  for (const off of [null, '', false, '   ']) {
    const dir = makeHome();
    const { file, count } = makeAdapter(dir);
    baseConfig(dir, { adapter: file, restartBye: off });
    try {
      const r = await ensureRestartBye({ env: envFor(dir) });
      assert.equal(r.disabled, true, JSON.stringify(off));
      assert.equal(renders(count), 0);
      assert.equal(existsSync(restartByePath(envFor(dir))), false);
    } finally { rmSync(dir, { recursive: true, force: true }); }
  }
});

test('没配声音适配器 → not-configured', async () => {
  const dir = makeHome();
  baseConfig(dir, { adapter: null });
  try {
    const r = await ensureRestartBye({ env: envFor(dir) });
    assert.equal(r.ok, false);
    assert.equal(r.reason, 'not-configured');
    assert.match(restartByeLine({ env: envFor(dir) }), /没配声音/);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('适配器没有 render 导出 → no-render（静默降级，不报错）', async () => {
  const dir = makeHome();
  const file = join(dir, 'voice-no-render.mjs');
  writeFileSync(file, 'export default function attach() { return () => {}; }\n', 'utf8');
  baseConfig(dir, { adapter: file });
  try {
    const r = await ensureRestartBye({ env: envFor(dir) });
    assert.equal(r.ok, false);
    assert.equal(r.reason, 'no-render');
    assert.equal(existsSync(restartByePath(envFor(dir))), false);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('渲染抛错：不写 meta，下一次（换指纹后）还会再试', async () => {
  const dir = makeHome();
  const bad = makeAdapter(dir, { name: 'voice-bad.mjs', counter: 'bad.txt', fail: true });
  baseConfig(dir, { adapter: bad.file });
  try {
    const r = await ensureRestartBye({ env: envFor(dir) });
    assert.equal(r.ok, false);
    assert.match(String(r.reason), /合成失败/);
    assert.equal(existsSync(restartByePath(envFor(dir))), false);
    assert.equal(existsSync(join(dir, 'see-now', 'restart-bye.json')), false);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('rename 失败（目标被占）：不写 meta、不留 tmp（Kimi 误报项的回归）', async () => {
  const dir = makeHome();
  const { file } = makeAdapter(dir);
  baseConfig(dir, { adapter: file });
  const out = restartByePath(envFor(dir));
  mkdirSync(out, { recursive: true });   // 占住目标路径，renameSync(tmp, out) 必失败
  try {
    const r = await ensureRestartBye({ env: envFor(dir) });
    assert.equal(r.ok, false);
    // rename 失败说明这次缓存没换成：meta 不能指向一个不存在的 wav
    assert.equal(existsSync(join(dir, 'see-now', 'restart-bye.json')), false, 'rename 失败后仍写了 meta');
    assert.equal(existsSync(`${out}.tmp`), false, 'tmp 没清掉');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('并发调用只渲染一次', async () => {
  const dir = makeHome();
  const { file, count } = makeAdapter(dir);
  baseConfig(dir, { adapter: file });
  try {
    const [a, b] = await Promise.all([
      ensureRestartBye({ env: envFor(dir) }),
      ensureRestartBye({ env: envFor(dir) }),
    ]);
    assert.equal(a.ok, true);
    assert.equal(b.ok, true);
    assert.equal(renders(count), 1);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('restartByeLine：关闭 / 已就绪 / 没生成', async () => {
  const dir = makeHome();
  baseConfig(dir, { adapter: makeAdapter(dir).file, restartBye: null });
  try {
    assert.match(restartByeLine({ env: envFor(dir) }), /关闭/);
  } finally { rmSync(dir, { recursive: true, force: true }); }

  const dir2 = makeHome();
  const { file } = makeAdapter(dir2);
  baseConfig(dir2, { adapter: file });
  try {
    // 没有缓存
    assert.match(restartByeLine({ env: envFor(dir2) }), /没生成/);
    await ensureRestartBye({ env: envFor(dir2) });
    assert.match(restartByeLine({ env: envFor(dir2) }), /已就绪/);
  } finally { rmSync(dir2, { recursive: true, force: true }); }
});

test('切档跟随：index.js 里有周期检查（定时器 + 工具入口）', () => {
  const src = readFileSync(new URL('../src/index.js', import.meta.url), 'utf8');
  assert.match(src, /setInterval\(\(\) => \{[\s\S]{0,160}void ensureRestartBye\(/, '缺 30 秒定时器');
  assert.match(src, /重启播报的 wav 也要跟着当前档走[\s\S]{0,200}void ensureRestartBye\(/, '工具入口没顺手刷');
});

test('一组重启台词：每次挑一句，且同一次运行里保持不变', async () => {
  const dir = makeHome();
  const { file } = makeAdapter(dir);
  baseConfig(dir, { adapter: file, tts: { voice: 'x' } });
  try {
    writeJson(dir, 'see-now.json', {
      restartBye: ['第一句。', '第二句。', '第三句。'],
      speakScope: 'notify',
    });
    const { restartByeText, restartByeCandidates } = await import('../src/restart-bye.js');
    const list = restartByeCandidates(envFor(dir));
    assert.deepEqual(list, ['第一句。', '第二句。', '第三句。']);
    const first = restartByeText(envFor(dir));
    assert.ok(list.includes(first), `挑出来的「${first}」不在候选里`);
    assert.equal(restartByeText(envFor(dir)), first, '同一次运行里应当固定');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('精炼 ↔ 非精炼换念法：指纹要变，窗口才不会一直播上一档', async () => {
  const dir = makeHome();
  const { file, count } = makeAdapter(dir);
  baseConfig(dir, { adapter: file, tts: { voice: 'x' } });
  try {
    writeJson(dir, 'see-now.json', { restartBye: DEFAULT_TEXT, speakScope: 'full' });
    await ensureRestartBye({ env: envFor(dir) });
    assert.equal(renders(count), 1);
    await ensureRestartBye({ env: envFor(dir) });
    assert.equal(renders(count), 1, '同一档应命中缓存');

    // 切到非精炼：念法变了 → 必须重渲染
    writeJson(dir, 'see-now.json', { restartBye: DEFAULT_TEXT, speakScope: 'notify' });
    await ensureRestartBye({ env: envFor(dir) });
    assert.equal(renders(count), 2, '换到非精炼要重渲染');

    // notify → reaction 同属非精炼：不该再花一次
    writeJson(dir, 'see-now.json', { restartBye: DEFAULT_TEXT, speakScope: 'reaction' });
    await ensureRestartBye({ env: envFor(dir) });
    assert.equal(renders(count), 2, '非精炼内部切换不该重渲染');

    // 回精炼：又要重渲染
    writeJson(dir, 'see-now.json', { restartBye: DEFAULT_TEXT, speakScope: 'full' });
    await ensureRestartBye({ env: envFor(dir) });
    assert.equal(renders(count), 3, '回精炼要重渲染');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
