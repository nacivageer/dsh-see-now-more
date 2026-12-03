/**
 * voice-say-mac.mjs — macOS 自带 `say` 的声音适配器。
 *
 * 核心（voice.js）不内置任何引擎，只 dynamic import 一个模块并调 `attach(api)`。
 * 这个文件就是那个模块：把「该念了」翻译成一次 `say` 调用。
 *
 * 装上：
 *
 * ```json
 * // ~/.dsh/voice.json
 * { "adapter": "/绝对路径/examples/voice-say-mac.mjs" }
 * ```
 *
 * 音色（可选，和 dsh-watch-together 共用同一份）：
 *
 * ```json
 * // ~/.dsh/tts.json
 * { "voice": "Tingting", "rate": 185 }
 * ```
 *
 * 不写就是这个默认值。`say -v '?' | grep zh_` 可以列出本机所有中文音色。
 *
 * ## 三条刻意的设计
 *
 * ① **一句一句排队，不抢麦克风**。`say` 同时起两个进程会抢音频设备，听起来像结巴；
 *    所以同一时刻只念一条。正在念时来的新消息排进队列（最多 2 条），念完自动接上；
 *    再多就丢最旧的并发 `skipped` —— 朗读不能永远追不上现在（2026-12-03）。
 *    以前是直接丢掉新的，长文念到一半来的消息永远不补。
 *
 * ② **`spoken` 在进程起来的瞬间发，不等念完**。展示层的规矩是"字跟着声音走"，
 *    所以要在出声**之前或同时**上报。等 exit 再报，字会比声音晚一整句。
 *
 * ③ **detach 要杀进程**。关掉悬浮窗时正在念的那句必须立刻停，否则人已经关窗了，
 *    声音还在继续说 —— 那是这个插件最容易显得"没礼貌"的地方。
 */

import { spawn, spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

export const adapterName = 'say-mac';

const DEFAULTS = Object.freeze({ voice: 'Tingting', rate: 185 });

function readTtsConfig(env = process.env) {
  const home = env.DSH_HOME || join(env.USERPROFILE || env.HOME || homedir(), '.dsh');
  try {
    const raw = JSON.parse(readFileSync(join(home, 'tts.json'), 'utf8'));
    const out = { ...DEFAULTS };
    if (typeof raw?.voice === 'string' && raw.voice.trim()) out.voice = raw.voice.trim();
    if (Number.isFinite(raw?.rate)) out.rate = Math.max(80, Math.min(400, Number(raw.rate)));
    return out;
  } catch {
    return { ...DEFAULTS };
  }
}

export async function attach(api) {
  // 先验一下 `say` 在不在：不在就别装作挂上了，让 status 有一个说得清的理由
  const probe = spawnSync('say', ['-v', '?'], { stdio: 'ignore' });
  if (probe.status !== 0) throw new Error('`say` 不可用（这个适配器只能在 macOS 上用）');

  const cfg = readTtsConfig();
  let current = null;          // 正在念的 child_process
  let alive = true;
  const pending = [];          // 正在念时又来的：排着，念完接着说
  const MAX_PENDING = 2;       // 再多丢最旧的

  /** 当前这条念完后，接上排队里的下一条。 */
  function drain() {
    if (!alive) { pending.length = 0; return; }
    const next = pending.shift();
    if (next) speakOne(next);
  }

  const speakOne = (ev) => {
    const args = [];
    if (cfg.voice) args.push('-v', cfg.voice);
    if (cfg.rate) args.push('-r', String(cfg.rate));
    args.push(ev.text);

    let child;
    try {
      child = spawn('say', args, { stdio: 'ignore' });
    } catch {
      drain();          // 起不来也要把队列往下推，别把下一条吊死
      return;
    }
    current = child;
    // 进程起来了 = 马上就要出声，此刻上报才对得上展示层的规矩
    try { api.emitSpoken({ text: ev.text, at: ev.at }); } catch { /* 上报失败不影响念 */ }

    let finished = false;
    const done = () => {
      if (finished) return;      // close / error 可能都来一遍
      finished = true;
      if (current === child) current = null;
      drain();
    };
    child.on('close', done);
    child.on('error', done);
  };

  const off = api.onSpeech((ev) => {
    if (ev?.state !== 'due') return;          // 只认"该念了"，spoken/skipped 是我们自己发的
    const text = String(ev.text ?? '').trim();
    if (!text || !alive) return;
    if (current) {
      // 正在念：排着，念完接着说。**别再丢掉** —— 丢了就永远不会补。
      if (pending.length >= MAX_PENDING) {
        const old = pending.shift();
        try { api.emitSpeech({ text: old.text, at: old.at ?? null, state: 'skipped' }); } catch { /* 没人听也无所谓 */ }
      }
      pending.push({ text, at: ev.at ?? null });
      return;
    }
    speakOne({ text, at: ev.at ?? null });
  });

  return () => {
    alive = false;
    pending.length = 0;
    try { off?.(); } catch { /* 已经退订 */ }
    if (current) {
      try { current.kill('SIGTERM'); } catch { /* 已经没了 */ }
      current = null;
    }
  };
}

export default attach;
