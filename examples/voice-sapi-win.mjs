/**
 * voice-sapi-win.mjs — Windows 自带 SAPI（`System.Speech`）的声音适配器。
 *
 * 核心（voice.js）不内置任何引擎，只 dynamic import 一个模块并调 `attach(api)`。
 * 这个文件把「该念了」翻译成一次 PowerShell + `SpeechSynthesizer.Speak()`。
 *
 * 装 上：
 *
 * ```json
 * // ~/.dsh/voice.json
 * { "adapter": "C:/.../see-now-more/examples/voice-sapi-win.mjs" }
 * ```
 *
 * 设置页的「声音」那一行会自动写这份配置。
 *
 * 音色（可选，和 dsh-watch-together 共用同一份 `~/.dsh/tts.json`）：
 *
 * ```json
 * { "voice": "Microsoft Huihui Desktop", "rate": 0 }
 * ```
 *
 * `rate` 两种写法都收：`-10..10` 当 SAPI 原生语速；其它值按「每分钟词数」折算
 * （例如 mac 那边的 `185` 会折成 0）。本机中文音色一般是 `Microsoft Huihui Desktop`。
 *
 * ## 和 mac 版一样的三条设计
 *
 * ① **不排队，正在念就丢掉新的** —— 看屏幕时"等它念完"比漏一句更糟。
 * ② **`spoken` 在进程起来的瞬间发**，不等念完（展示层是"字跟着声音走"）。
 * ③ **detach 要杀进程** —— 关窗就闭嘴，别让声音拖在人已经走了之后。
 */

import { spawn, spawnSync } from 'node:child_process';
import { readFileSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

export const adapterName = 'sapi-win';

const DEFAULTS = Object.freeze({ voice: '', rate: 0 });

function readTtsConfig(env = process.env) {
  const home = env.DSH_HOME || join(env.USERPROFILE || env.HOME || homedir(), '.dsh');
  try {
    const raw = JSON.parse(readFileSync(join(home, 'tts.json'), 'utf8'));
    const out = { ...DEFAULTS };
    if (typeof raw?.voice === 'string' && raw.voice.trim()) out.voice = raw.voice.trim();
    if (Number.isFinite(raw?.rate)) out.rate = Number(raw.rate);
    return out;
  } catch {
    return { ...DEFAULTS };
  }
}

/** tts.json 的 rate → SAPI 的 -10..10（容忍 mac 那种"每分钟词数"）。 */
function toSapiRate(rate) {
  if (!Number.isFinite(rate)) return 0;
  const r = Math.abs(rate) <= 10 ? rate : Math.round((rate - 185) / 15);
  return Math.max(-10, Math.min(10, r));
}

const PS_SCRIPT = [
  'Add-Type -AssemblyName System.Speech',
  '$s = New-Object System.Speech.Synthesis.SpeechSynthesizer',
  'if ($env:DSH_SAY_VOICE) { try { $s.SelectVoice($env:DSH_SAY_VOICE) } catch { } }',
  'try { $s.Rate = [int]$env:DSH_SAY_RATE } catch { }',
  // SpeakSsml 才支持 <prosody>（重读）；纯文本走 Speak 会被当标记念出来
  'if ($env:DSH_SAY_SSML) { $s.SpeakSsml($env:DSH_SAY_SSML) } else { $s.Speak($env:DSH_SAY_TEXT) }',
].join('; ');

/**
 * 语音标记 → SSML（2026-11-20，对齐 edge 档）：
 *
 * - `〔顺〕` / `【顺】` → `<prosody rate="+0%" volume="loud">顺</prosody>`，其余部分各套一段
 *   `<prosody rate="+10%">`：**非重点快 10%、重读段回到原速**。SAPI 是一次合成，三段
 *   prosody 都能单独设（edge 受「最多 2 段」限制），所以能精确落到「顺」而不切断「顺时针」。
 *   （实测 `rate="+10%"` 有效：同一句 5.42s → 4.87s。）
 * - `‖` → `<break time="200ms"/>`：换气口，SAPI 自己就能精确插。
 * - `X~` → 把 X 套进 `<prosody rate="x-slow">`：拖音。
 * - `**加粗**` 只管气泡排版，这里先剥掉。
 */
export function toSsml(text, { baseRate = '+10%', strongRate = '+0%', strongVolume = 'loud' } = {}) {
  const esc = (x) => String(x).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const plain = String(text).replace(/\*\*/g, '');
  const body = plain.split('‖').map((chunk) => {
    const slowTilde = (s) => esc(s).replace(/([^，。、！？；：…\s])~/g, '<prosody rate="x-slow">$1</prosody>');
    // 一段里可以有**多处**重读（2026-12-04）：逐处切，普通部分各套一段 baseRate。
    // SAPI 是一次合成，能挂多少段 prosody 都行（edge 那边受「最多 2 段」限制）。
    let out = '';
    let last = 0;
    for (const m of chunk.matchAll(/[〔【]([^〕】]+)[〕】]/g)) {
      const pre = chunk.slice(last, m.index);
      if (pre) out += `<prosody rate="${baseRate}">${slowTilde(pre)}</prosody>`;
      out += `<prosody rate="${strongRate}" volume="${strongVolume}">${esc(m[1])}</prosody>`;
      last = m.index + m[0].length;
    }
    const rest = chunk.slice(last);
    if (rest || !out) out += `<prosody rate="${baseRate}">${slowTilde(rest)}</prosody>`;
    return out;
  }).join('<break time="200ms"/>');
  return `<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="zh-CN">${body}</speak>`;
}

/**
 * 一条 `say` → 交给 SAPI 的两份文本：纯文本回退（`Speak`）与 SSML（`SpeakSsml`）。
 *
 * 为什么要先过这一遍：SSML 只在有标记时生成 —— 以前的触发条件只有 `**` / `‖` / `~`，
 * 于是单独一个 `〔顺〕` 不触发 SSML，重读静默失效（2026-11-20 修）。情绪前缀
 * `【急】/【柔】` 在这里剥掉并换成语速（SAPI 没有 edge 那套音量/音高预设）。
 */
export function prepareSpeech(text) {
  const src = String(text ?? '').trim();
  const emo = /^【(急|柔)】/.exec(src);
  const body = src.replace(/^【(急|柔)】/, '');
  const baseRate = emo ? { 急: '+15%', 柔: '-8%' }[emo[1]] : '+10%';
  // `**` 不进 SSML 触发条件：加粗只排版，剥掉即可；情绪前缀要触发（语速得生效）
  const needsSsml = Boolean(emo) || /(‖|~|[〔【])/.test(body);
  return {
    text: body.replace(/[〔【]([^〕】]*)[〕】]/g, '$1').replace(/‖/g, '，').replace(/~/g, '').replace(/\*\*/g, ''),
    ssml: needsSsml ? toSsml(body, { baseRate }) : '',
  };
}
export async function attach(api, options = {}) {
  if (process.platform !== 'win32') {
    throw new Error('`System.Speech` 只在 Windows 上可用（macOS 用 voice-say-mac.mjs）');
  }
  // 探一次：没装 .NET 语音组件的机器要有个说得清的理由，别装作挂上了
  const probe = spawnSync('powershell.exe',
    ['-NoProfile', '-NonInteractive', '-Command', 'Add-Type -AssemblyName System.Speech'],
    { stdio: 'ignore', windowsHide: true, timeout: 15000 });
  if (probe.status !== 0) throw new Error('PowerShell 里加载不了 System.Speech（本机缺少语音组件？）');

  const cfg = { ...readTtsConfig(), ...(options && typeof options === 'object' ? options : {}) };
  const rate = toSapiRate(cfg.rate);
  let current = null;
  let alive = true;
  /**
   * 正在念的时候又来的消息：排队，念完接着说（2026-12-03）。
   * 以前直接发 `skipped` 丢掉，长文念到一半来的新消息永远不补。
   * 上限 2：再多丢最旧的，朗读不能永远追不上现在。
   */
  const pending = [];
  const MAX_PENDING = 2;

  /** 当前这条念完后，接上排队里的下一条。 */
  function drain() {
    if (!alive) { pending.length = 0; return; }
    const next = pending.shift();
    if (next) speakOne(next);
  }

  const speakOne = (ev) => {
    const speech = prepareSpeech(ev.text);
    let child;
    try {
      child = spawn('powershell.exe',
        ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', PS_SCRIPT],
        {
          stdio: 'ignore',
          windowsHide: true,
          env: {
            ...process.env,
            DSH_SAY_TEXT: speech.text,
            DSH_SAY_SSML: speech.ssml,
            DSH_SAY_VOICE: cfg.voice || '',
            DSH_SAY_RATE: String(rate),
          },
        });
    } catch {
      drain();          // 起不来也要把队列往下推，别把下一条吊死
      return;
    }
    current = child;
    // 进程起来了 = 马上就出声，此刻上报才对得上展示层
    try { api.emitSpoken({ text: ev.text, at: ev.at }); } catch { /* 上报失败不影响念 */ }

    let finished = false;
    const done = () => {
      if (finished) return;        // close / error 可能都来一遍
      finished = true;
      if (current === child) current = null;
      drain();
    };
    child.on('close', done);
    child.on('error', done);
  };

  const off = api.onSpeech((ev) => {
    if (ev?.state !== 'due') return;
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
      try { current.kill(); } catch { /* 已经没了 */ }
      current = null;
    }
  };
}

/**
 * 预渲染到文件（重启告别用，见 `src/restart-bye.js`）：`SetOutputToWaveFile` 直接写 PCM，
 * 不需要再转码。**不播放**。和 `speakOne` 共用 `prepareSpeech()`，标记处理只有一份。
 */
export async function render(text, { out, options = {} } = {}) {
  if (process.platform !== 'win32') return { ok: false, reason: '`System.Speech` 只在 Windows 上可用' };
  const probe = spawnSync('powershell.exe',
    ['-NoProfile', '-NonInteractive', '-Command', 'Add-Type -AssemblyName System.Speech'],
    { stdio: 'ignore', windowsHide: true, timeout: 15000 });
  if (probe.status !== 0) return { ok: false, reason: 'PowerShell 里加载不了 System.Speech' };

  const cfg = { ...readTtsConfig(), ...(options && typeof options === 'object' ? options : {}) };
  const speech = prepareSpeech(text);
  const ps = [
    'Add-Type -AssemblyName System.Speech',
    '$s = New-Object System.Speech.Synthesis.SpeechSynthesizer',
    'if ($env:DSH_SAY_VOICE) { try { $s.SelectVoice($env:DSH_SAY_VOICE) } catch { } }',
    'try { $s.Rate = [int]$env:DSH_SAY_RATE } catch { }',
    // winsound 只认 PCM：指定 24 kHz / 16-bit / 单声道；个别系统上这个构造失败就退回默认格式
    'try {',
    '  $fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(24000, '
      + '[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, '
      + '[System.Speech.AudioFormat.AudioChannel]::Mono)',
    '  $s.SetOutputToWaveFile($env:DSH_OUT, $fmt)',
    '} catch { $s.SetOutputToWaveFile($env:DSH_OUT) }',
    'if ($env:DSH_SAY_SSML) { $s.SpeakSsml($env:DSH_SAY_SSML) } else { $s.Speak($env:DSH_SAY_TEXT) }',
    '$s.Dispose()',
  ].join('; ');

  const r = spawnSync('powershell.exe',
    ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', ps],
    {
      stdio: 'ignore', windowsHide: true, timeout: 60000,
      env: {
        ...process.env,
        DSH_OUT: out,
        DSH_SAY_TEXT: speech.text,
        DSH_SAY_SSML: speech.ssml,
        DSH_SAY_VOICE: cfg.voice || '',
        DSH_SAY_RATE: String(toSapiRate(cfg.rate)),
      },
    });
  if (r.status !== 0) return { ok: false, reason: `PowerShell 退出码 ${r.status}` };
  try {
    if (!statSync(out).size) return { ok: false, reason: '写出来的 wav 是空的' };
  } catch {
    return { ok: false, reason: '没有生成输出文件' };
  }
  return { ok: true };
}

export default attach;

