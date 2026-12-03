/**
 * voice-edge-tts.mjs — 用微软在线语音（`edge-tts`）念 `say` 的声音适配器。
 *
 * 比 SAPI 自然得多（例如 `zh-CN-XiaoxiaoNeural`），代价是**要联网**、且需要
 * 一个装了 `edge-tts` 的 Python（见下）。断网时这条会哑，`status` 的「声音」行会报原因。
 *
 * ```json
 * // ~/.dsh/voice.json
 * { "adapter": "C:/.../examples/voice-edge-tts.mjs", "options": { "python": "H:/asr-local/.venv/Scripts/python.exe" } }
 * ```
 *
 * 设置页的「声音」行会自动写 `adapter`；`options.python` 不写时按这个顺序找：
 * `DSH_TTS_PYTHON` 环境变量 → `~/.dsh/see-window.json` 的 `listenPython` → `python`。
 *
 * 音色：`~/.dsh/tts.json` 的 `voice`（默认 `zh-CN-XiaoxiaoNeural`）。可用列表：
 * `python -m edge_tts --list-voices | findstr zh-CN`。
 *
 * 流程：先 `edge-tts` 合成一个临时 mp3，再由 `ffplay -nodisp -autoexit` 播放。
 * ffplay 起来的那一刻才发 `spoken`（展示层"字跟着声音走"），念完删临时文件。
 *
 * **语音标记怎么念**（2026-11-20 定，细节见 README「念出来之前」）：
 * `〔…〕` / `【…】` = 重读段（走 edge 原生 SSML，见 `edge-ssml-synth.py`）、`‖` = 换气口、
 * `~` = 拖音、开头 `【急】/【柔】` = 情绪；`**加粗**` 只管气泡排版，进语音前剥掉。
 * 这些都可以在 `options.emphasis` 里调（热读），例如：
 *
 * ```json
 * { "adapter": "C:/.../examples/voice-edge-tts.mjs",
 *   "options": { "python": "...", "emphasis": { "baseRate": "+10%", "strongPitch": "+15Hz" } } }
 * ```
 */

import { spawn, spawnSync } from 'node:child_process';
import { copyFileSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';

export const adapterName = 'edge-tts';

const DEFAULT_VOICE = 'zh-CN-XiaoxiaoNeural';

/**
 * 把一句话拆成「要念的段」（2026-12-04：一条消息里可以有两处重读）。
 *
 * edge 朗读接口一次最多认 **2 个** `<prosody>`（第 3 个起 `NoAudioReceived`），所以：
 * - 0–1 处重读：沿用老路径（普通段 +10%，重读段单独一段 prosody，共 2 段）；
 * - 2 处重读：两段重读各占一个 prosody，普通段按默认语速念（不再 +10%）——
 *   第三个 prosody 会失败，只能这样折中；
 * - 第 3 处起按普通念，但标记照样剥掉（不能把 `【】` 留在正文里被念出来）。
 *
 * @param {string} text 原始文本（可带 `【急】/【柔】` 前缀、`‖`、`**`）
 * @returns {{t: string, strong: boolean}[]}
 */
export function speechSegments(text) {
  const spoken = String(text ?? '')
    .replace(/^【(急|柔)】/, '')
    .replace(/‖/g, '，')
    .replace(/\*\*/g, '');
  const segs = [];
  let last = 0;
  let strong = 0;
  for (const m of spoken.matchAll(/[〔【]([^〕】]+)[〕】]/g)) {
    const pre = spoken.slice(last, m.index);
    if (pre) segs.push({ t: pre, strong: false });
    segs.push({ t: m[1], strong: strong < 2 });
    strong += 1;
    last = m.index + m[0].length;
  }
  if (last < spoken.length) segs.push({ t: spoken.slice(last), strong: false });
  return segs;
}

function homeDir(env = process.env) {
  return env.DSH_HOME || join(env.USERPROFILE || env.HOME || homedir(), '.dsh');
}

/**
 * 语音标记的参数：默认值 + `options.emphasis`。
 *
 * **每句重新算**（见 `emphasisFor`）：以前这份对象在 `attach` 里只建一次，
 * `【急】` 那句会把它改掉，下一句没有前缀也沿用快语速（跨句污染）。
 */
function resolveEmphasis(options = {}) {
  return {
    rate: typeof options?.emphasis?.rate === 'string' ? options.emphasis.rate : '+0%',
    baseRate: typeof options?.emphasis?.baseRate === 'string' ? options.emphasis.baseRate : '+10%',
    pitch: typeof options?.emphasis?.pitch === 'string' ? options.emphasis.pitch : '+0Hz',
    volume: typeof options?.emphasis?.volume === 'string' ? options.emphasis.volume : '+15%',
    pauseMs: Number.isFinite(Number(options?.emphasis?.pauseMs))
      ? Math.max(0, Math.min(600, Number(options.emphasis.pauseMs)))
      : 0,
    absorbMax: Number.isFinite(Number(options?.emphasis?.absorbMax))
      ? Math.max(0, Math.min(8, Number(options.emphasis.absorbMax)))
      : 6,
    // 段与段之间的气口（毫秒，含两侧各留的 50ms）；200ms ≈ 1.1 倍速下两个字的间隔
    gapMs: Number.isFinite(Number(options?.emphasis?.gapMs))
      ? Math.max(100, Math.min(500, Number(options.emphasis.gapMs)))
      : 200,
    // 重读段的音高（edge 在合成时渲染，不是事后移调，所以不会换嗓声）
    strongPitch: typeof options?.emphasis?.strongPitch === 'string' ? options.emphasis.strongPitch : '+15Hz',
    // 非重点段的音量（情绪预设会改它）
    baseVolume: typeof options?.emphasis?.baseVolume === 'string' ? options.emphasis.baseVolume : '+0%',
    // 整句短于这么多汉字就整句一次念（情绪短句不切段），0 = 关掉
    shortUtteranceMax: Number.isFinite(Number(options?.emphasis?.shortUtteranceMax))
      ? Math.max(0, Math.min(30, Number(options.emphasis.shortUtteranceMax)))
      : 8,
    // 加粗最多算几个汉字（超过就按普通念）
    maxStrongChars: Number.isFinite(Number(options?.emphasis?.maxStrongChars))
      ? Math.max(1, Math.min(8, Number(options.emphasis.maxStrongChars)))
      : 4,
    // 加粗段后面能并进来的尾巴字数（虚词，如「了」「的」），0 = 不并
    absorbTailMax: Number.isFinite(Number(options?.emphasis?.absorbTailMax))
      ? Math.max(0, Math.min(4, Number(options.emphasis.absorbTailMax)))
      : 2,
    breathMs: Number.isFinite(Number(options?.emphasis?.breathMs))
      ? Math.max(0, Math.min(400, Number(options.emphasis.breathMs)))
      : 200,
  };
}

/** 情绪前缀只补用户没显式写的那几个键（每句一份，不污染下一句）。 */
function emphasisFor(options, text) {
  const emp = resolveEmphasis(options);
  const emoMatch = /^【(急|柔)】/.exec(String(text ?? '').trim());
  if (!emoMatch) return emp;
  const emo = {
    急: { baseRate: '+15%', baseVolume: '+10%', volume: '+25%' },
    柔: { baseRate: '-8%', baseVolume: '-10%', volume: '-15%' },
  }[emoMatch[1]];
  for (const [k, v] of Object.entries(emo)) {
    if (typeof options?.emphasis?.[k] === 'undefined') emp[k] = v;
  }
  return emp;
}

const cleanupFile = (file) => { try { unlinkSync(file); } catch { /* 已经没了 */ } };

/** 跑一次 `python -m edge_tts`；`children` 是 attach 的活任务表（detach 时要杀）。 */
function runSynth({ python, voice, text, rate, file, pitch = '+0Hz', volume = '+0%', children = null }) {
  return new Promise((resolve) => {
    let child;
    try {
      // `--rate=-12%` 必须用等号：写成 `--rate -12%` 时 argparse 会把 -12% 当选项
      child = spawn(python, ['-m', 'edge_tts', '--voice', voice, `--rate=${rate}`,
        `--pitch=${pitch}`, `--volume=${volume}`, '--text', text, '--write-media', file],
      { stdio: 'ignore', windowsHide: true });
    } catch {
      resolve({ ok: false });
      return;
    }
    children?.add(child);
    const done = (ok) => { children?.delete(child); resolve({ ok }); };
    child.on('close', (code) => done(code === 0));
    child.on('error', () => done(false));
  });
}

/**
 * 一句话 → 一个 mp3 文件（**只合成，不播放**）。
 *
 * 从 `attach` 的 `startOne` 里抽出来的：DSH 重启告别要预渲染成 wav，
 * 走的是同一套标记处理，不能复制第二份（否则两边听起来不一样）。
 *
 * @returns {Promise<{parts:string[]}>} 成功时返回中间文件（调用方负责清理）
 */
async function synthToFile(text, file, { python, voice, emp, stamp, children = null }) {
  const parts = [];
  const runSsml = (spec) => {
    const specFile = join(tmpdir(), `dsh-say-${stamp}-spec.json`);
    parts.push(specFile);
    writeFileSync(specFile, JSON.stringify({ ...spec, voice, out: file }), 'utf8');
    const r = spawnSync(python, [join(import.meta.dirname, 'edge-ssml-synth.py'),
      '--spec', specFile], { stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true, timeout: 60000 });
    if (r.status !== 0) {
      if (process.env.DSH_VOICE_DEBUG) console.error('[edge-tts] helper stderr:', String(r.stderr).slice(-800));
      throw new Error('ssml synth failed');
    }
  };
  try {
    // **重读段 = emp.rate / strongPitch / emp.volume**；`‖` = 换气口（breathMs）。
    // 注意：`|` 会在 `stripForSpeech` 里被换成空格（表格那条规则），所以气口用 `‖`。
    // 换气口**不切段**：先把 `‖` 换成逗号让引擎自己吐一口气，合成完再把内部静音
    // 压到 breathMs —— 切段会让后半句"重新开口"（句尾下落 + 新的起音），
    // 就没有"弹簧按一下又弹回来"的连贯感了（2026-11-20 的判据）。
    const hadBreath = String(text).includes('‖');
    const spoken = String(text).replace(/^【(急|柔)】/, '').replace(/‖/g, '，').replace(/\*\*/g, '');
    const tildes = (spoken.match(/~/g) ?? []).length;
    let rate = emp.baseRate;
    if (tildes > 0) rate = `-${Math.min(45, 22 + (tildes - 1) * 8)}%`;
    // 两处重读：edge 只认 2 段 prosody，所以走「segs」这条路（普通段按默认语速）。
    // 一处 / 没有：还是原来的 pre + emph + suf（普通段能拿到 +10%）。
    const segs = speechSegments(text);
    const strongCount = segs.filter((s) => s.strong).length;
    if (strongCount >= 2) {
      runSsml({
        plain: segs.map((s) => s.t.replace(/~/g, '')).join(''),
        segs: segs.map((s) => ({ t: s.t.replace(/~/g, ''), strong: s.strong })),
        emphRate: emp.rate, emphVolume: emp.volume, emphPitch: emp.strongPitch,
      });
    } else {
      // 重读段：`〔…〕` 或 `【…】` 都收（情绪前缀 `【急】/【柔】` 已经在上面剥掉了）
      const mm = /〔([^〕]+)〕|【([^】]+)】/.exec(spoken);
      if (mm) {
        const open = mm[0][0];
        const close = open === '〔' ? '〕' : '】';
        const i = mm.index;
        const j = spoken.indexOf(close, i);
        const pre = spoken.slice(0, i).replace(/~/g, '');
        const emph = spoken.slice(i + 1, j).replace(/~/g, '');
        const suf = spoken.slice(j + 1).replace(/~/g, '');
        runSsml({
          plain: pre + emph + suf,
          pre, emph, suf,
          preRate: rate, preVolume: emp.baseVolume,
          emphRate: emp.rate, emphVolume: emp.volume, emphPitch: emp.strongPitch,
        });
      } else {
        const r = await runSynth({ python, voice, text: spoken.replace(/~/g, ''), rate, file, children });
        if (!r.ok) throw new Error('synth failed');
      }
    }
    // 换气口：把内部静音压到 breathMs（逗号那口"气"本来 300–400ms，太长就成逗号了）
    if (hadBreath) {
      const short = join(tmpdir(), `dsh-say-${stamp}-breath.mp3`);
      const r = spawnSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', '-i', file,
        '-af', `silenceremove=stop_periods=-1:stop_duration=${(emp.breathMs / 1000).toFixed(2)}`
          + ':stop_threshold=-40dB:detection=peak',
        '-c:a', 'libmp3lame', '-b:a', '48k', short], { stdio: 'ignore', windowsHide: true });
      if (r.status === 0) {
        parts.push(short);
        copyFileSync(short, file);
      }
    }
    return { parts };
  } catch (e) {
    for (const f of parts) cleanupFile(f);
    throw e;
  }
}

function readTtsConfig(env = process.env) {
  try {
    const raw = JSON.parse(readFileSync(join(homeDir(env), 'tts.json'), 'utf8'));
    return {
      voice: typeof raw?.voice === 'string' && raw.voice.trim() ? raw.voice.trim() : DEFAULT_VOICE,
    };
  } catch {
    return { voice: DEFAULT_VOICE };
  }
}

/** python 从哪来：options → 环境变量 → see-window.json 的 listenPython → PATH 里的 python。 */
function resolvePython(options = {}, env = process.env) {
  const fromOpt = String(options?.python ?? '').trim();
  if (fromOpt) return fromOpt;
  const fromEnv = String(env.DSH_TTS_PYTHON ?? '').trim();
  if (fromEnv) return fromEnv;
  try {
    const win = JSON.parse(readFileSync(join(homeDir(env), 'see-window.json'), 'utf8'));
    const listen = String(win?.listenPython ?? '').trim();
    if (listen) return listen;
  } catch { /* 没配就用 PATH */ }
  return 'python';
}

export async function attach(api, options = {}) {
  const python = resolvePython(options);
  const ffplay = String(options?.ffplay ?? process.env.DSH_FFPLAY ?? 'ffplay');
  const cfg = readTtsConfig();

  // **语音标记的参数**（2026-11-20 定，见 README「念出来之前」）：
  // 重读段走 `rate` / `volume` / `strongPitch`，其余部分用 `baseRate`（默认 +10%）——
  // 真人重读不是"只把重点拉长"，是**把非重点压缩**，对比靠 baseRate 自己出来
  // （2026-11-20 的听感：「先别急着」该快、「输出」该重）。
  // 具体默认值在模块级 `resolveEmphasis()`；**每句重新算**（`emphasisFor()`），
  // 情绪前缀只影响它自己那一句。`‖` 换气口压到 `breathMs`；`~` 拖音整句放慢；
  // `【急】/【柔】` 只补没显式写的键。**加粗进语音前剥掉**；按词切段的旧参数
  // （pauseMs / absorbMax / maxStrongChars 等）在 .19 之后已不参与朗读，保留只为兼容旧配置。

  // 接缝重叠时长（秒）：0.05 ≈ 听不出，太长会吞字
  const seam = (Number.isFinite(Number(options?.emphasis?.seamMs))
    ? Math.max(10, Math.min(150, Number(options.emphasis.seamMs)))
    : 20) / 1000;

  const silenceCache = new Map();   // 每种时长只合成一次
  const silenceFor = (ms) => {
    const key = Math.round(ms);
    if (silenceCache.has(key)) return silenceCache.get(key);
    const f = join(tmpdir(), `dsh-say-sil-${process.pid}-${key}.mp3`);
    const r = spawnSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y',
      '-f', 'lavfi', '-i', 'anullsrc=r=24000:cl=mono', '-t', String(key / 1000),
      '-c:a', 'libmp3lame', '-b:a', '48k', f], { stdio: 'ignore', windowsHide: true });
    if (r.status !== 0) throw new Error('silence failed');
    silenceCache.set(key, f);
    return f;
  };

  // 探一次：python 里没有 edge_tts 就直说，别让用户以为是"没声音"
  const probe = spawnSync(python, ['-c', 'import edge_tts'], {
    stdio: 'ignore', windowsHide: true, timeout: 20000,
  });
  if (probe.error || probe.status !== 0) {
    throw new Error(`找不到可用的 edge-tts（${python} -c "import edge_tts" 失败）：装进那个 Python，或用 options.python 指定`);
  }

  let synth = null;     // 正在合成/播放的那一条：{ synth, play, file }
  let alive = true;
  let seq = 0;
  const job_synth = new Set();
  /**
   * 正在念的时候又来的消息：**排队，不丢**（2026-12-03）。
   *
   * 以前这里是直接发 `skipped` 然后 return —— 一条三分钟的长文念到一半，
   * 这期间来的新消息永远不补，用户只能等"下一条新消息"才重新听到声音。
   * 队列上限 2：再多就丢最旧的并留 `skipped`，朗读不能永远追不上现在。
   */
  const pending = [];
  const MAX_PENDING = 2;

  const cleanup = (file) => { try { unlinkSync(file); } catch { /* 已经没了 */ } };

  // 合成在模块级 `synthToFile()`（`render` 也走同一条路，标记处理只此一份）

  // edge 每段自己带 100–200ms 起止静音；两段拼起来就变成「的｜第」之间凭空多一个停顿。
  // 拼接前把首尾静音裁到 50ms（留一点，避免硬切）。**句末的重点字可以硬切**（尾部 0ms），
  // 因为「忍不住叫出来」的尾音不能淡出、不能拖尾（2026-11-20）。
  const trimEdges = (file, tailKeepMs = 0.05) => {
    const outF = file.replace(/\.mp3$/, '-trim.mp3');
    const r = spawnSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', '-i', file,
      '-af', 'silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,'
        + `areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=${tailKeepMs},areverse`,
      '-c:a', 'libmp3lame', '-b:a', '48k', outF], { stdio: 'ignore', windowsHide: true });
    return r.status === 0 ? outF : file;
  };

  /** 当前这条念完（或合成失败）后，接上排队里的下一条。 */
  function drain() {
    if (!alive) { pending.length = 0; return; }
    const next = pending.shift();
    if (next) startOne(next);
  }

  const startOne = async (ev) => {
    const stamp = `${process.pid}-${Date.now()}-${(seq += 1)}`;
    const file = join(tmpdir(), `dsh-say-${stamp}.mp3`);
    const job = { play: null, file, parts: [] };
    synth = job;

    // 语音标记、情绪前缀、`‖` 换气口都在 `synthToFile()` 里（和 `render` 共用一份）。
    // 每句重新算 emphasis —— 情绪前缀只影响它自己那一句。
    try {
      const emp = emphasisFor(options, ev.text);
      const r = await synthToFile(ev.text, file, {
        python, voice: cfg.voice, emp, stamp, children: job_synth,
      });
      job.parts.push(...r.parts);
      if (!alive) throw new Error('detached');
      // 调试/试听用：DSH_VOICE_KEEP 指向一个路径，就把成品留一份（不改变正常流程）
      if (process.env.DSH_VOICE_KEEP) {
        try { copyFileSync(file, process.env.DSH_VOICE_KEEP); } catch { /* 留不下就算了 */ }
      }
      let play;
      try {
        play = spawn(ffplay, ['-nodisp', '-autoexit', '-loglevel', 'quiet', file],
          { stdio: 'ignore', windowsHide: true });
      } catch {
        throw new Error('play failed');
      }
      job.play = play;
      try { api.emitSpoken({ text: ev.text, at: ev.at }); } catch { /* 上报失败不影响念 */ }
      let finished = false;
      const done = () => {
        if (finished) return;      // close / error 可能都来一遍，收拾一次就够
        finished = true;
        for (const f of [file, ...job.parts]) cleanup(f);
        if (synth === job) synth = null;
        drain();
      };
      play.on('close', done);
      play.on('error', done);
    } catch (err) {
      if (process.env.DSH_VOICE_DEBUG) console.error('[edge-tts] say failed:', err);
      try { api.emitSpeech({ text: ev.text, at: ev.at ?? null, state: 'skipped' }); } catch { /* 没人听 */ }
      for (const f of [file, ...job.parts]) cleanup(f);
      if (synth === job) synth = null;
      drain();
    }
  };

  const off = api.onSpeech((ev) => {
    if (ev?.state !== 'due') return;
    const text = String(ev.text ?? '').trim();
    if (!text || !alive) return;
    if (synth) {
      // 正在念：排着，念完接着说。**别再丢掉** —— 丢了就永远不会补。
      if (pending.length >= MAX_PENDING) {
        const old = pending.shift();
        try { api.emitSpeech({ text: old.text, at: old.at ?? null, state: 'skipped' }); } catch { /* 没人听也无所谓 */ }
      }
      pending.push({ text, at: ev.at ?? null });
      return;
    }
    startOne({ text, at: ev.at ?? null });
  });

  return () => {
    alive = false;
    pending.length = 0;
    try { off?.(); } catch { /* 已经退订 */ }
    for (const c of [...job_synth]) { try { c.kill(); } catch { /* 已经没了 */ } }
    job_synth.clear();
    for (const f of silenceCache.values()) cleanup(f);
    silenceCache.clear();
    if (synth) {
      try { synth.play?.kill(); } catch { /* 已经没了 */ }
      for (const f of [synth.file, ...(synth.parts ?? [])]) cleanup(f);
      synth = null;
    }
  };
}

/**
 * 预渲染到文件（重启告别用，见 `src/restart-bye.js`）：合成 mp3 → 转 PCM wav。
 *
 * **不播放、不订阅总线**。`out` 由调用方给（宿主写 `.tmp` 再 rename，窗读不到半截）。
 * 和正常朗读共用 `synthToFile()`，所以 `【…】` 这类重读标记两边听起来一致。
 */
export async function render(text, { out, options = {} } = {}) {
  const python = resolvePython(options);
  const cfg = readTtsConfig();
  const probe = spawnSync(python, ['-c', 'import edge_tts'], {
    stdio: 'ignore', windowsHide: true, timeout: 20000,
  });
  if (probe.error || probe.status !== 0) {
    return { ok: false, reason: `找不到可用的 edge-tts（${python} -c "import edge_tts" 失败）` };
  }
  const stamp = `bye-${process.pid}-${Date.now()}`;
  const mp3 = join(tmpdir(), `dsh-say-${stamp}.mp3`);
  const wav = join(tmpdir(), `dsh-say-${stamp}.wav`);
  let parts = [];
  try {
    const r = await synthToFile(String(text ?? ''), mp3, {
      python, voice: cfg.voice, emp: emphasisFor(options, text), stamp,
    });
    parts = r.parts;
    // `winsound` 只认 PCM：统一转成 24 kHz 单声道 16-bit
    const c = spawnSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', '-i', mp3,
      '-ar', '24000', '-ac', '1', '-c:a', 'pcm_s16le', wav],
    { stdio: 'ignore', windowsHide: true, timeout: 60000 });
    if (c.status !== 0) return { ok: false, reason: 'ffmpeg 转 wav 失败' };
    copyFileSync(wav, out);
    return { ok: true };
  } catch (e) {
    return { ok: false, reason: String(e?.message ?? e).slice(0, 200) };
  } finally {
    cleanupFile(mp3);
    cleanupFile(wav);
    for (const f of parts) cleanupFile(f);
  }
}

export default attach;

