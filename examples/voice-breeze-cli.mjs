/**
 * voice-breeze-cli.mjs — 用 BreezeBlue 官方 CLI（`breeze tts`）念 `say` 的声音适配器。
 *
 * 为什么不直接调 API：CLI 就是官方给脚本/agent 的边界，它自己管 key（`~/.breeze`）、
 * 超时、错误码和 JSON 输出。适配器只负责「一句话 → 一个文件 → 播出来」。
 *
 * ```json
 * // ~/.dsh/voice.json —— 音色 id 是账号里的，只存在本机配置，不进仓库
 * {
 *   "adapter": "C:/…/examples/voice-breeze-cli.mjs",
 *   "options": {
 *     "voice_short": "voc_…",                 // 对话档（短句）
 *     "voice_long":  "voc_…",                 // 长文档（精炼稿 / 旁白）
 *     "voice_reaction": "voc_…",              // 陪看即时反应
 *     "instructions_short": "…",              // 语气指令没有默认值，自己写；不写就只靠音色
 *     "instructions_long":  "…",
 *     "instructions_reaction": "…",
 *     "binary": "C:/Users/…/Programs/Breeze/bin/breeze.exe"
 *   }
 * }
 * ```
 *
 * 三档：
 *  - **对话**（`voice_short`）：`say`、新消息提示这类短句；
 *  - **长文**（`voice_long`）：超过 `longAt`（默认 60 字）的精炼稿 / 旁白；
 *  - **反应**（`voice_reaction`）：`speakScope` 是 `reaction`（陪看即时反应）时整段都用它 ——
 *    即时反应要的是「人在旁边接一句」，语速和情绪都比交代进度松。
 * 哪一档都不填就都跟着 `voice_short` 走，只换语气指令。
 *
 * ## 固定句先渲染好（`prerender`）
 *
 * 插件里有一批**每次都一字不差**的播报：新消息提示、超长消息提示、四档模式播报。
 * 它们复用率高、永远不变，没必要每次现买一遍。`scripts/prerender-voice-lines.mjs`
 * 会把这批句子按当前音色渲染进缓存目录；之后运行时命中缓存，**不再扣费、也没有网络往返**。
 *
 * 三件默认：
 *  - **缓存**：同一句 + 同一档 → 直接播上次的文件（缓存键是音色 + 指令 + 正文的哈希）。
 *  - **不设每日上限**（`dailyCharBudget` 默认 0 = 不限）：余额就是边界，用光时 Breeze 自己
 *    返回 `quota`。这个选项只在你想防「一次烧穿」时填正数，当保险丝用，不是预算。
 *    字数照记，每天一个 `budget-YYYY-MM-DD.json`，日志里能看今天说了多少字。
 *  - **念完就删**临时文件（缓存命中的除外）。
 *
 * 播放用 `ffplay -nodisp -autoexit`；它起来的那一刻才发 `spoken`，展示层的字跟着声音走。
 */

import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  existsSync, mkdirSync, readFileSync, readdirSync, renameSync, statSync, unlinkSync, writeFileSync,
} from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';

import { cannedRegister, isCannedLine } from '../src/canned-lines.js';

export const adapterName = 'breeze-cli';

/**
 * 语气指令**不给默认值**（2026-12-04 定）：这是每次说话的口气，属于使用者自己的设定，
 * 示例代码不该替谁决定。三档都在 `options.instructions_*` 里写；不写就只靠音色本身。
 */
export const DEFAULT_INSTRUCTIONS = { short: '', long: '', reaction: '' };

const DEFAULT_LONG_AT = 60;
/**
 * 每日字数上限的默认值：**0 = 不限**（2026-12-04 定）。
 *
 * 真正的边界是账户余额：积分用完时 Breeze 自己返回 `quota`（exit 4），适配器跳过这句。
 * 再加一道按字数的上限，等于同一件事设两次边界，而且更早、更隐蔽——账户里还有钱，
 * 它先不说话了，只在控制台留一行。所以默认关，只当**保险丝**用：真遇循环播报 /
 * 一整天挂着精炼那种事故，正数才有意义。
 */
const DEFAULT_DAILY_CHARS = 0;
const MAX_PENDING = 2;
const CACHE_MAX_FILES = 400;
const SYNTH_TIMEOUT_MS = 90000;

function homeDir(env = process.env) {
  return env.DSH_HOME || join(env.USERPROFILE || env.HOME || homedir(), '.dsh');
}

/** 默认找 `%LOCALAPPDATA%\Programs\Breeze\bin\breeze.exe`，找不到就交回 PATH。 */
function defaultBinary(env = process.env) {
  const local = env.LOCALAPPDATA
    ? join(env.LOCALAPPDATA, 'Programs', 'Breeze', 'bin', 'breeze.exe')
    : '';
  if (local && existsSync(local)) return local;
  return 'breeze';
}

/**
 * 送进合成前的文本：Breeze 的 `say` 标记不认，全剥掉。
 *
 * DSH 的语音标记（`【急】` `〔…〕` `‖` `~` `**…**`）是给说话的**表演提示**，念出来就是噪音；
 * 和 `voice-deepseek-tts.mjs` 同一条规则 —— 两个适配器对同一句话应该念出同一段正文。
 *
 * **末尾没有句读就补一个「。」**（2026-12-04 实测）：没有终止标点时，模型念完最后一个音
 * 就停，尾音是硬断的（`又来了` 3.26 s / 结尾仍有 25% 能量）；补上句号后同一句 3.02 s、
 * 结尾衰减到 9%、多出 100 ms 收尾。听感差别就是「尾音残缺」与「说完了」。
 */
export function textForTts(text) {
  const body = String(text ?? '')
    .replace(/^【(急|柔)】/, '')
    .replace(/[〔【]([^〕】]*)[〕】]/g, '$1')
    .replace(/‖/g, '，')
    .replace(/~/g, '')
    .replace(/\*\*/g, '')
    .trim();
  return !body || /[。！？…!?.]$/.test(body) ? body : `${body}。`;
}

/**
 * 分档：
 *  - **固定播报**（通知 / 四档模式播报）看朗读范围：`full`（精炼）时用对话档 —— 整段都在
 *    交代进度，混一句「在旁边接一句」会跳戏；其余范围用反应档，通知就该是接一句话的口气。
 *  - `reaction`（陪看即时反应）整段走反应档。
 *  - 其余按字数分：长句（精炼稿 / 旁白）走长文档，短句走对话档。
 *
 * 为什么不看 `origin`：插件里回复朗读和 `say` 都发 `origin: 'chat'`，分不出场景；
 * `speakScope` 才是「现在是哪种说法」的真凭据（读 `~/.dsh/see-now.json`，热读）。
 */
/**
 * `announce:<register>` 这种 origin 是插件在替 agent 指定念法（`action:"announce"`）；
 * 别的 origin 不管。
 */
export function registerFromOrigin(origin) {
  const m = /^announce:(short|long|reaction)$/.exec(String(origin ?? ''));
  return m ? m[1] : null;
}

export function pickRegister(text, { longAt = DEFAULT_LONG_AT, scope = 'off', origin = null } = {}) {
  const forced = registerFromOrigin(origin);
  if (forced) return forced;
  // 固定句里钉死档位的（模式播报）优先：它报的是事实，不该被反应档的松口气带飘
  const pinned = cannedRegister(text);
  if (pinned) return pinned;
  const canned = isCannedLine(text);
  if (canned) return String(scope) === 'full' ? 'short' : 'reaction';
  if (String(scope) === 'reaction') return 'reaction';
  return String(text ?? '').length > longAt ? 'long' : 'short';
}

/** 缓存键：音色 + 指令 + 正文，任一变化就重合成。 */
export function cacheKey({ voice, instructions, text }) {
  return createHash('sha256')
    .update(JSON.stringify({ voice, instructions: instructions || '', text }))
    .digest('hex')
    .slice(0, 32);
}

function todayKey(d = new Date()) {
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/**
 * 当前朗读范围（`off` / `notify` / `reaction` / `full`）：陪看即时反应用另一把嗓子，
 * 这个值决定整段走哪一档。**每句热读**，改完设置下一句就换，不用重启。
 */
function readSpeakScope(env = process.env) {
  try {
    const cfg = JSON.parse(readFileSync(join(homeDir(env), 'see-now.json'), 'utf8'));
    return String(cfg?.speakScope ?? 'off');
  } catch {
    return 'off';
  }
}

/**
 * 音量（0–100），缺省 / 坏值按 100。
 *
 * 读 `~/.dsh/see-now.json` 的 `volume`，**每句热读**：设置卡拖完松手就写盘，
 * 下一句即生效，不重挂适配器。放在 see-now.json 而不是 voice.json，是因为它
 * 属于「怎么说」的当下状态，不是适配器的启动参数；窗播的重启 wav 也读同一份。
 */
export function normalizeVolume(raw) {
  if (raw === undefined || raw === null || raw === '') return 100;
  const v = Number(raw);
  return Number.isFinite(v) ? Math.max(0, Math.min(100, Math.round(v))) : 100;
}

export function readVolume(env = process.env) {
  try {
    const cfg = JSON.parse(readFileSync(join(homeDir(env), 'see-now.json'), 'utf8'));
    return normalizeVolume(cfg?.volume);
  } catch {
    return 100;
  }
}

/** ffplay 参数：`-volume` 只认 0–100，且必须放在输入文件之前。 */
export function ffplayArgs(file, volume) {
  return ['-nodisp', '-autoexit', '-loglevel', 'quiet',
    '-volume', String(normalizeVolume(volume)), String(file)];
}

/** 预算按自然日重置；文件坏了就当今天还没用。 */
function readBudget(file, today) {
  try {
    const j = JSON.parse(readFileSync(file, 'utf8'));
    if (j?.date === today && Number.isFinite(j.chars)) return j.chars;
  } catch { /* 没有 / 坏了：从 0 算 */ }
  return 0;
}

function bumpBudget(file, today, chars) {
  try { writeFileSync(file, JSON.stringify({ date: today, chars })); } catch { /* 记不上不影响念 */ }
}

function pruneCache(dir) {
  try {
    const files = readdirSync(dir)
      .filter((n) => n.endsWith('.mp3'))
      .map((n) => ({ n, t: statSync(join(dir, n)).mtimeMs }))
      .sort((a, b) => b.t - a.t);
    for (const f of files.slice(CACHE_MAX_FILES)) {
      try { unlinkSync(join(dir, f.n)); } catch { /* 删不掉就算了 */ }
    }
  } catch { /* 目录还没建 */ }
}

/** 读 + 校验配置；`attach` / `prerender` / `render` 共用一份，错误信息也一致。 */
function resolveConfig(options = {}) {
  const env = process.env;
  const binary = String(options?.binary ?? '').trim() || defaultBinary(env);
  const voiceShort = String(options?.voice_short ?? options?.voice_id ?? '').trim();
  const voiceLong = String(options?.voice_long ?? '').trim() || voiceShort;
  const voiceReaction = String(options?.voice_reaction ?? '').trim() || voiceShort;
  const instructions = {
    short: String(options?.instructions_short ?? DEFAULT_INSTRUCTIONS.short),
    long: String(options?.instructions_long ?? DEFAULT_INSTRUCTIONS.long),
    reaction: String(options?.instructions_reaction ?? DEFAULT_INSTRUCTIONS.reaction),
  };
  const longAt = Number.isFinite(Number(options?.longAt)) ? Number(options.longAt) : DEFAULT_LONG_AT;
  const dailyChars = Number.isFinite(Number(options?.dailyCharBudget))
    ? Math.max(0, Number(options.dailyCharBudget))
    : DEFAULT_DAILY_CHARS;
  const cacheDir = String(options?.cacheDir ?? '').trim()
    || join(homeDir(env), 'see-now', 'breeze-cache');
  return {
    binary,
    voiceShort,
    voiceLong,
    voiceReaction,
    instructions,
    longAt,
    dailyChars,
    cacheDir,
    // 测试/排查用：写死朗读范围，不去读 see-now.json（`notify` / `reaction` / `full` / `off`）
    scope: String(options?.scope ?? '').trim() || null,
    ffplay: String(options?.ffplay ?? env.DSH_FFPLAY ?? 'ffplay'),
    play: options?.play !== false,
  };
}

/**
 * `【…】` / `〔…〕` 里圈的是**要重读的词**（DSH 的语音标记约定）。
 *
 * Breeze 不走 SSML，标记剥掉就等于没强调（2026-12-04 实听：「现在只开了【视觉】」
 * 念得和「视觉」两个字一样平）。所以把圈出来的词翻成一句语气指令交给合成。
 */
export function emphasisWords(text) {
  const out = [];
  String(text ?? '').replace(/[〔【]([^〕】]*)[〕】]/g, (m, inner) => {
    const word = String(inner).trim();
    if (word) out.push(word);
    return m;
  });
  return out;
}

/** 基础指令 + 重读提示；没有标记时原样返回。 */
export function instructionsWithEmphasis(base, text) {
  const words = emphasisWords(text);
  if (!words.length) return base || '';
  const hint = `重读「${words.join('」「')}」，其余保持平稳。`;
  return base ? `${base} ${hint}` : hint;
}

/** 配一次就为所有调用点算好：这一句用哪把嗓子、什么指令、缓存在哪。 */
function planFor(rawText, cfg, scope = 'off', forced = null) {
  const text = textForTts(rawText).trim();
  const reg = forced || pickRegister(rawText, { longAt: cfg.longAt, scope });
  const voice = reg === 'long' ? cfg.voiceLong
    : reg === 'reaction' ? cfg.voiceReaction
      : cfg.voiceShort;
  const ins = instructionsWithEmphasis(cfg.instructions[reg] || '', rawText);
  const key = cacheKey({ voice, instructions: ins, text });
  return { text, reg, voice, ins, file: join(cfg.cacheDir, `${key}.mp3`) };
}

/** 真的调一次 CLI 写文件。失败返回 false（调用方决定报什么）。 */
async function runSynth({ binary, text, voice, instructions, outFile }) {
  const tmp = `${outFile}.part.mp3`;
  const args = ['tts', '--text', text, '--voice', voice, '--format', 'mp3',
    '-o', tmp, '--no-play', '--output', 'json', '--non-interactive', '--timeout', '60s'];
  if (instructions) args.push('--instructions', instructions);

  const ok = await new Promise((resolve) => {
    let done = false;
    const child = spawn(binary, args, { stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
    let err = '';
    const timer = setTimeout(() => { try { child.kill(); } catch { /* 已经没了 */ } }, SYNTH_TIMEOUT_MS);
    child.stderr?.on('data', (d) => { err += String(d).slice(0, 400); });
    child.on('error', () => { clearTimeout(timer); if (!done) { done = true; resolve(false); } });
    child.on('close', (code) => {
      clearTimeout(timer);
      if (done) return;
      done = true;
      if (code !== 0) {
        if (err) console.log(`[breeze-cli] 合成失败：${err.trim().slice(0, 200)}`);
        resolve(false);
        return;
      }
      resolve(existsSync(tmp) && statSync(tmp).size > 0);
    });
  });
  if (!ok) {
    try { unlinkSync(tmp); } catch { /* 已经没了 */ }
    return false;
  }
  try { renameSync(tmp, outFile); } catch { /* 目标被占用：留 .part，下次重来 */ return false; }
  return true;
}

export async function attach(api, options = {}) {
  const cfg = resolveConfig(options);

  // 先报配置错，再报环境错：少一个 voice_id 比少一个 exe 更常见，也更该只改配置
  if (!cfg.voiceShort) {
    throw new Error('没有音色：在 ~/.dsh/voice.json 的 options.voice_short 填一个 voice_id（`breeze voice list --voice-type personal --agent` 能查到）');
  }
  const probe = spawnSync(cfg.binary, ['version', '--agent'], { encoding: 'utf8', timeout: 15000, windowsHide: true });
  if (probe.error || probe.status !== 0) {
    throw new Error(`找不到能跑的 breeze CLI（${cfg.binary}）：装 https://breezeblue.ai/cli ，或在 options.binary 里指定路径`);
  }

  try { mkdirSync(cfg.cacheDir, { recursive: true }); } catch { /* 建不了就退回临时文件 */ }
  /** 预算文件按自然日命名：进程跨零点也不会把昨天的账带进今天。 */
  const budgetPath = () => join(cfg.cacheDir, `budget-${todayKey()}.json`);

  const pending = [];
  let job = null;
  let alive = true;

  /** 合成（或命中缓存）；返回 {file, cached} / {skipped}。 */
  async function synth(ev) {
    if (!textForTts(ev.text).trim()) return { skipped: 'empty' };
    const raw = String(ev.text ?? '');
    const plan = planFor(raw, cfg, cfg.scope || readSpeakScope(), registerFromOrigin(ev.origin));
    const text = plan.text;
    if (existsSync(plan.file)) return { ...plan, cached: true };

    const used = readBudget(budgetPath(), todayKey());
    if (cfg.dailyChars > 0 && used + text.length > cfg.dailyChars) {
      return { skipped: `daily-budget ${used}/${cfg.dailyChars}` };
    }

    const ok = await runSynth({
      binary: cfg.binary, text, voice: plan.voice, instructions: plan.ins, outFile: plan.file,
    });
    if (!ok) return { skipped: 'synth-failed' };
    bumpBudget(budgetPath(), todayKey(), used + text.length);
    pruneCache(cfg.cacheDir);
    return { ...plan, cached: false };
  }

  function drain() {
    if (!alive) { pending.length = 0; return; }
    const next = pending.shift();
    if (next) void startOne(next);
  }

  const startOne = async (ev) => {
    job = { play: null, file: null };
    const out = await synth(ev);
    if (out.skipped) {
      if (out.skipped !== 'empty') console.log(`[breeze-cli] 跳过一句（${out.skipped}）`);
      try { api.emitSpeech({ text: ev.text, at: ev.at ?? null, state: 'skipped' }); } catch { /* 没人听 */ }
      job = null;
      drain();
      return;
    }
    if (!alive) { job = null; return; }
    if (!cfg.play) {
      // 只在测试/无喇叭环境用：不出声，但按"念了"记一次
      try { api.emitSpoken({ text: ev.text, at: ev.at }); } catch { /* 上报失败不影响 */ }
      job = null;
      drain();
      return;
    }
    let child;
    try {
      child = spawn(cfg.ffplay, ffplayArgs(out.file, readVolume()),
        { stdio: 'ignore', windowsHide: true });
    } catch {
      try { api.emitSpeech({ text: ev.text, at: ev.at ?? null, state: 'skipped' }); } catch { /* 没人听 */ }
      job = null;
      drain();
      return;
    }
    job = { play: child };
    // ffplay 起来 = 马上出声
    try { api.emitSpoken({ text: ev.text, at: ev.at }); } catch { /* 上报失败不影响念 */ }
    let finished = false;
    const done = () => {
      if (finished) return;
      finished = true;
      if (job?.play === child) job = null;
      drain();
    };
    child.on('close', done);
    child.on('error', done);
  };

  const off = api.onSpeech((ev) => {
    if (ev?.state !== 'due') return;
    const text = String(ev.text ?? '').trim();
    if (!text || !alive) return;
    if (job) {
      if (pending.length >= MAX_PENDING) {
        const old = pending.shift();
        try { api.emitSpeech({ text: old.text, at: old.at ?? null, state: 'skipped' }); } catch { /* 没人听也无所谓 */ }
      }
      pending.push({ text, at: ev.at ?? null });
      return;
    }
    void startOne({ text, at: ev.at ?? null });
  });

  return () => {
    alive = false;
    pending.length = 0;
    try { off?.(); } catch { /* 已经退订 */ }
    if (job) {
      try { job.play?.kill(); } catch { /* 已经没了 */ }
      job = null;
    }
  };
}

/**
 * 把一批**固定台词**预渲染进缓存（`scripts/prerender-voice-lines.mjs` 用）。
 *
 * 固定句每次一字不差，买一次就够；预热之后运行时命中缓存，零扣费、零网络往返。
 * 已经有的跳过，不会因为重跑而重复花钱。
 *
 * 固定句按范围分两种念法：`full`（精炼）用对话档，其余范围用反应档（见 `pickRegister`）。
 * 所以默认把每条按**对话档 + 反应档**各渲染一份；预热之后运行时命中缓存，零扣费、零网络往返。
 * 已经有的跳过，重跑不重复花钱。
 *
 * @param {string[]} texts 原样台词（`【…】` 这类标记在这里统一剥，和运行时同一套规则）
 * @param {{options?: object, budget?: boolean, registers?: string[]}} [o]
 * @returns {Promise<{rendered: number, cached: number, failed: string[], chars: number}>}
 */
export async function prerender(texts, { options = {}, budget = true, registers = null } = {}) {
  const cfg = resolveConfig(options);
  if (!cfg.voiceShort) throw new Error('没有音色（options.voice_short）');
  try { mkdirSync(cfg.cacheDir, { recursive: true }); } catch { /* 建不了就报失败 */ }

  const regs = Array.isArray(registers) && registers.length ? registers : ['short', 'reaction'];
  const report = { rendered: 0, cached: 0, failed: [], chars: 0 };
  // 按「剥完标记的正文」去重，但**保留原文**：`【…】` 里的重读词要翻译成语气指令
  const seen = new Set();
  const unique = [];
  for (const t of texts ?? []) {
    const stripped = textForTts(t).trim();
    if (!stripped || seen.has(stripped)) continue;
    seen.add(stripped);
    unique.push(String(t));
  }
  const budgetFile = join(cfg.cacheDir, `budget-${todayKey()}.json`);
  let used = readBudget(budgetFile, todayKey());

  for (const raw of unique) {
    for (const reg of regs) {
      const plan = planFor(raw, cfg, 'off', reg);
      const text = plan.text;
      if (existsSync(plan.file)) { report.cached += 1; continue; }
      if (budget && cfg.dailyChars > 0 && used + text.length > cfg.dailyChars) { report.failed.push(`${reg}: ${text}`); continue; }
      const ok = await runSynth({
        binary: cfg.binary, text, voice: plan.voice, instructions: plan.ins, outFile: plan.file,
      });
      if (!ok) { report.failed.push(`${reg}: ${text}`); continue; }
      used += text.length;
      report.chars += text.length;
      report.rendered += 1;
      bumpBudget(budgetFile, todayKey(), used);
    }
  }
  pruneCache(cfg.cacheDir);
  return report;
}

/**
 * 预渲染到文件（重启告别用）：合成后转成 **PCM 24 kHz 单声道**（窗用 `winsound` 播，只认 PCM）。
 * 不播放。念法和固定播报同一条规则：**精炼档用对话档，其余范围用反应档** —— 精炼整段都在
 * 交代进度，告别句跟着收；平时是「在旁边接一句」。
 *
 * 换范围要重渲染：这件事由宿主的指纹负责（`src/restart-bye.js` 的指纹带念法变体）。
 */
export async function render(text, { out, options = {} } = {}) {
  const cfg = resolveConfig(options);
  if (!cfg.voiceShort) return { ok: false, reason: '没有音色（options.voice_short）' };
  const body = textForTts(text).trim();
  if (!body) return { ok: false, reason: '空台词' };
  // 告别句固定用干练档（2026-12-04 实听）：它不是「随口接一句」，是正式宣告一次中断。
  // 反应档那把嗓子起伏大，念「Uh hum」会像唱歌。
  const reg = 'short';
  const voice = reg === 'reaction' ? cfg.voiceReaction : cfg.voiceShort;
  const ins = cfg.instructions[reg] || '';
  const raw = `${out}.raw.mp3`;
  try {
    const r = spawnSync(cfg.binary, ['tts', '--text', body, '--voice', voice,
      '--format', 'mp3', '-o', raw, '--no-play', '--output', 'json', '--non-interactive',
      '--timeout', '60s', ...(ins ? ['--instructions', ins] : [])],
    { timeout: SYNTH_TIMEOUT_MS, windowsHide: true });
    if (r.status !== 0 || !existsSync(raw)) return { ok: false, reason: `breeze 合成失败（exit ${r.status}）` };
    // 显式 `-f wav`：调用方给的文件名可能不是 .wav（宿主用 `restart-bye.wav.tmp`），
    // 靠扩展名猜格式会直接失败 —— 2026-12-04 实报。
    const conv = spawnSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', '-i', raw,
      '-ar', '24000', '-ac', '1', '-c:a', 'pcm_s16le', '-f', 'wav', out],
    { timeout: 60000, windowsHide: true });
    if (conv.status !== 0) return { ok: false, reason: 'ffmpeg 转 PCM wav 失败' };
    return { ok: true };
  } catch (e) {
    return { ok: false, reason: String(e?.message ?? e).slice(0, 200) };
  } finally {
    try { unlinkSync(raw); } catch { /* 已经没了 */ }
  }
}

export default attach;
