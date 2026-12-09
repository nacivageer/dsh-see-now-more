/**
 * host-tts.js — 用 **DSH 宿主自己的语音合成服务**（`ctx.textToSpeech`）念 `say`。
 *
 * 为什么要有这一档（2026-12-09，DSH 0.2.3-alpha.3 起内置「语音朗读」之后）：
 *
 * - 宿主里的 read-aloud bundle 注册了一个实验性的 `ctx.textToSpeech`；它的
 *   `deepseek-tts` provider 用 `ctx.deepseekAuth` 鉴权，**优先 DeepSeek 账号登录**，
 *   其次 API Key。
 * - 本仓自己的 `voice-deepseek-tts.mjs` 只认开放平台的 `sk-` key，而 DSH 托管的那把
 *   从 `ctx.credentials` 只能读到 ID（见 `docs/决策记录.md`「声音的 key 为什么不进设置页」）。
 *   结果就是：只登录、没建 `sk-` 的人，窗这条声音是哑的，而 DSH 自带的朗读能出声。
 * - 这一档把宿主服务包成**和适配器同一种形状**（`attach(api)` / `render(text, {out})`），
 *   声音层（`voice.js`）不用知道它和外部模块有什么区别。
 *
 * 边界（都要在 status / README 里说清）：
 *
 * - 服务只在 read-aloud bundle 打开时存在；关掉就是 `not-enabled`，不是报错。
 * - 音色只有 provider 报的（当前 `stella` / `tide`），语速不可调（接口不收 SSML）；
 *   `voice.json` 的 `options.voice` 可以指定，但必须是 provider 提供的那两个之一。
 * - 计费按**提交的字符数**走 DeepSeek 账号，和 DSH 那个朗读按钮同一条账。
 * - `voice.json` 和 `dsh-watch-together` 共用：这一档用独立键 `host: "dsh"`，
 *   **不占 `adapter`** —— 陪看把 `adapter` 当模块路径 `import()`，塞哨兵值会让它报
 *   `import failed`（所以设置卡切到这一档时要把 `adapter` 清掉）。
 *
 * 音频格式：provider 只吐 16 位单声道小端 PCM（当前 24 kHz，采样率从 `info.audio` 读）。
 * 播放交给 `ffplay`（和 edge / DeepSeek 两个适配器同一条路，`DSH_FFPLAY` 可覆盖）；
 * 重启告别要的是文件，直接把 PCM 拼上 RIFF 头写成 wav，**不需要 ffmpeg 转码**。
 */

import { spawn as nodeSpawn } from 'node:child_process';
import { writeFileSync } from 'node:fs';

/**
 * 这一档在 `voice.js` 的「已挂载」表里的键，也是 status 里显示的名字。
 * 用固定串而不是路径：它没有模块文件可指。
 */
export const HOST_VOICE_SPEC = 'dsh-host';

/** `voice.json` 里 `host` 字段认的值（以后宿主若有多套合成服务，再在这里分派）。 */
export const HOST_VOICE_ID = 'dsh';

/** 单次请求的默认上限。provider 报 `maxCharacters` 时以它为准（当前 5000）。 */
const DEFAULT_MAX_CHARS = 4000;

/** 预渲染（重启告别）整段的死线：合成失败最多等这么久，不能让重启卡住。 */
const RENDER_TIMEOUT_MS = 60_000;

/** 把 `voice.json` 里那一档的原因码翻成人话（status / 检查卡片直接用）。 */
export function hostVoiceReason(code) {
  switch (code) {
    case 'not-enabled':
      return '当前 DSH 没有语音合成服务（需要 0.2.3-alpha.3+ 的「语音朗读」bundle）';
    case 'sign-in-required':
      return '没登录 DeepSeek 账号，也没配 API Key';
    case 'unavailable':
      return 'DSH 的语音合成暂时不可用';
    case 'no-provider':
      return 'DSH 的语音合成没有注册 provider';
    default:
      return String(code || '不可用');
  }
}

/**
 * 送进合成接口前的文本：**和 DeepSeek 适配器、Breeze 适配器同一套规则**。
 *
 * 宿主服务把文本原样发给 DeepSeek（`filter_markdown: false`），所以 `say` 里的
 * 语音标记必须在这里剥掉 —— 不然会听见「左花括号」「竖线」。
 * 2026-11-20 起 `**加粗**` 只负责气泡排版，也一起剥掉。
 */
export function textForHostTts(text) {
  return String(text ?? '')
    .replace(/^【(急|柔)】/, '')
    .replace(/[〔【]([^〕】]*)[〕】]/g, '$1')
    .replace(/‖/g, '，')
    .replace(/~/g, '')
    .replace(/\*\*/g, '');
}

/**
 * 按 provider 的字符上限切块：优先在句末断开，单句太长才退到逗号/硬切。
 *
 * 为什么需要：provider 的 `resolve()` 会拒绝超过 `maxCharacters` 的请求，而 `repeat`
 * 点播的全文可能上千字；切块后每块仍是一次独立合成（和宿主朗读按钮的分段一样）。
 * 段边界上语调会重新起头，所以尽量切在句号后面。
 *
 * @param {string} text
 * @param {number} maxCharacters
 * @returns {string[]}
 */
export function splitForSpeech(text, maxCharacters = DEFAULT_MAX_CHARS) {
  const limit = Math.max(200, Number(maxCharacters) || DEFAULT_MAX_CHARS);
  const src = String(text ?? '');
  if (!src) return [];
  if (src.length <= limit) return [src];

  const out = [];
  let rest = src;
  while (rest.length > limit) {
    // 往回找最近的句末标点（最多回 800 字 —— 再远就会把块切得过短）
    let cut = -1;
    for (let i = Math.min(limit, rest.length) - 1; i >= Math.max(0, limit - 800); i -= 1) {
      if ('。！？；…\n'.includes(rest[i])) { cut = i + 1; break; }
    }
    if (cut <= 0) {
      // 没有句末标点：退到逗号 / 顿号 / 空格，再不行硬切
      for (let i = Math.min(limit, rest.length) - 1; i >= Math.max(0, limit - 200); i -= 1) {
        if ('，、, '.includes(rest[i])) { cut = i + 1; break; }
      }
    }
    if (cut <= 0) cut = limit;
    out.push(rest.slice(0, cut));
    rest = rest.slice(cut);
  }
  if (rest) out.push(rest);
  return out.filter((s) => s.trim().length > 0);
}

/**
 * 16 位单声道 PCM → wav 字节（44 字节 RIFF 头 + 原始 PCM）。
 * 窗的 `winsound.PlaySound` 只认 PCM wav，宿主朗读服务又只给裸 PCM，所以头自己拼。
 * @param {Buffer|Uint8Array} pcm
 * @param {number} sampleRate
 * @returns {Buffer}
 */
export function pcmWav(pcm, sampleRate = 24000) {
  const data = Buffer.isBuffer(pcm) ? pcm : Buffer.from(pcm ?? []);
  const rate = Number(sampleRate) > 0 ? Math.round(Number(sampleRate)) : 24000;
  const header = Buffer.alloc(44);
  header.write('RIFF', 0, 'ascii');
  header.writeUInt32LE(36 + data.length, 4);
  header.write('WAVE', 8, 'ascii');
  header.write('fmt ', 12, 'ascii');
  header.writeUInt32LE(16, 16);          // fmt 块长度
  header.writeUInt16LE(1, 20);           // PCM
  header.writeUInt16LE(1, 22);           // 单声道
  header.writeUInt32LE(rate, 24);        // 采样率
  header.writeUInt32LE(rate * 2, 28);    // 字节率 = 采样率 × 块对齐
  header.writeUInt16LE(2, 32);           // 块对齐（16 位单声道）
  header.writeUInt16LE(16, 34);          // 位深
  header.write('data', 36, 'ascii');
  header.writeUInt32LE(data.length, 40);
  return Buffer.concat([header, data]);
}

/**
 * 造一个「宿主 TTS 适配器」。形状和 `examples/voice-*.mjs` 一样：
 * `{ id, status(), attach(api, options), render(text, {out, options}) }`。
 *
 * @param {{
 *   getService: () => any,
 *   env?: NodeJS.ProcessEnv,
 *   log?: (msg: string) => void,
 *   spawn?: typeof nodeSpawn,
 * }} o
 */
export function createHostTts({ getService, env = process.env, log = () => {}, spawn = nodeSpawn } = {}) {
  const service = () => {
    try { return getService?.() ?? null; } catch { return null; }
  };

  /** 当前服务状态。**不抛**：读不到服务 / provider 没就绪都只是这一档不可用。 */
  function status() {
    const svc = service();
    if (!svc || typeof svc.snapshot !== 'function') return { ok: false, reason: 'not-enabled' };
    let snap;
    try { snap = svc.snapshot(); } catch (e) {
      return { ok: false, reason: `snapshot 失败：${String(e?.message ?? e).slice(0, 120)}` };
    }
    const provider = snap?.providers?.find?.((p) => p?.id === snap?.selected);
    if (!provider) return { ok: false, reason: 'no-provider' };
    if (provider.availability?.phase !== 'ready') {
      return {
        ok: false,
        reason: provider.availability?.reason === 'sign-in-required' ? 'sign-in-required' : 'unavailable',
      };
    }
    return {
      ok: true,
      provider: provider.id,
      voice: String(provider.voice ?? provider.voices?.[0] ?? ''),
      voices: Array.isArray(provider.voices) ? [...provider.voices] : [],
      sampleRate: Number(provider.audio?.sampleRate) || 24000,
      maxCharacters: Number(provider.maxCharacters) || 5000,
    };
  }

  /** 用哪把嗓子：`options.voice` 必须是 provider 提供的那几个之一，否则退回它当前的。 */
  function pickVoice(st, options = {}) {
    const wanted = String(options?.voice ?? options?.voice_id ?? '').trim();
    return wanted && st.voices.includes(wanted) ? wanted : st.voice;
  }

  /** 把一句话拆块，直到 provider 的字符上限（留 1000 字余量给标点 / 代理对）。 */
  function chunksFor(text, st) {
    const limit = Math.max(200, Math.min(st.maxCharacters - 1000, DEFAULT_MAX_CHARS));
    return splitForSpeech(textForHostTts(text), limit);
  }

  /**
   * 合成一句并交给 ffplay 播。**边合成边播**：第一块 PCM 一到就写 stdin，
   * 长句不用等整段网络往返（这是它比本仓 DeepSeek 适配器快的地方 —— 那个适配器
   * 要等整个 wav 回来才起播放器）。
   */
  function speakWith(api, ev, options = {}) {
    const svc = service();
    const st = status();
    const text = String(ev?.text ?? '').trim();
    if (!text) return { skipped: true, reason: 'empty-text' };
    if (!st.ok) return { skipped: true, reason: st.reason };
    const parts = chunksFor(text, st);
    if (!parts.length) return { skipped: true, reason: 'empty-text' };

    const voice = pickVoice(st, options);
    const ffplay = String(options?.ffplay ?? env.DSH_FFPLAY ?? 'ffplay');
    const ac = new AbortController();
    const job = { ac, play: null, stopped: false };
    let spoken = false;
    let failed = null;

    let child;
    try {
      child = spawn(ffplay, [
        '-autoexit', '-nodisp', '-loglevel', 'quiet',
        '-f', 's16le', '-ar', String(st.sampleRate), '-ac', '1', '-i', 'pipe:0',
      ], { stdio: ['pipe', 'ignore', 'ignore'], windowsHide: true });
    } catch (e) {
      return { skipped: true, reason: `ffplay 起不来：${String(e?.message ?? e).slice(0, 120)}` };
    }
    job.play = child;

    const fail = (why) => {
      if (!failed) failed = why;
      try { child.kill(); } catch { /* 已经没了 */ }
    };
    if (typeof child?.on === 'function') child.on('error', (e) => fail(String(e?.message ?? e)));

    /**
     * 播放器真的结束（关掉 / 播完 / 被杀）才让出下一条：
     * 合成写完 ≠ 念完，ffplay 还在播。按「写完」就 drain 会让两条声音叠在一起。
     */
    const closed = new Promise((resolve) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        job.stopped = true;
        resolve();
      };
      if (typeof child?.on !== 'function') return finish();
      child.on('close', finish);
      child.on('error', finish);
    });

    /**
     * **`spawn` 成功之前不许报 `spoken`**（P2-1）：`spawn(ffplay, …)` 找不到 ffplay 时
     * 不会同步抛，而是下一个 tick 发 `error`（ENOENT）。以前第一块 PCM 一到就发
     * `spoken`，于是"缺 ffplay"也显示成"念了"，`voiceState` 还报 speakers=1。
     */
    const spawned = new Promise((resolve) => {
      if (typeof child?.once !== 'function') { resolve(true); return; }
      child.once('spawn', () => resolve(true));
      child.once('error', () => resolve(false));
    });

    const run = (async () => {
      try {
        if (!(await spawned)) return;   // 播放器都没起来：一个字也别报
        for (const chunk of parts) {
          if (ac.signal.aborted || job.stopped) break;
          const spec = svc.resolve({ text: chunk, voice });
          for await (const buf of svc.synthesize(spec, ac.signal)) {
            if (ac.signal.aborted || job.stopped) break;
            const bytes = Buffer.isBuffer(buf) ? buf : Buffer.from(buf);
            if (!bytes.length) continue;
            if (typeof child.stdin?.write !== 'function') { fail('播放器 stdin 不可用'); break; }
            let wrote = false;
            try {
              wrote = child.stdin.write(bytes);
            } catch (e) {
              fail(String(e?.message ?? e));
              break;
            }
            if (!spoken) {
              // **第一块 PCM 真的写进去了**才报 `spoken`：展示层按它把字摆出来
              //
              // 已知残留（Kimi 交叉审计第 3 条，低）：播放器起来之后**中途**死掉时，
              // 这一块 PCM 可能没真的出声，而 spoken 已经置真。ffplay / SDL 没有
              // "真的响了"的回执，把标记往后挪到任何可观测点（drain、close、退出码）
              // 都只是把窗口换个位置；这里只保证"不是没起来 / 没写进去"，不冒充"听到了"。
              spoken = true;
              try { api.emitSpoken({ text: ev.text, at: ev.at }); } catch { /* 上报失败不影响念 */ }
            }
            if (!wrote) {
              // 播放器消费不过来：等它 drain（或它已经关了），别把整段 PCM 堆在内存里
              await Promise.race([
                new Promise((resolve) => {
                  if (typeof child.stdin?.once !== 'function') return resolve();
                  let done = false;
                  const finish = () => { if (!done) { done = true; child.stdin.off?.('drain', finish); resolve(); } };
                  child.stdin.once('drain', finish);
                  child.stdin.once?.('error', finish);
                }),
                closed,
              ]);
            }
          }
        }
      } catch (e) {
        if (!ac.signal.aborted) fail(String(e?.message ?? e));
      } finally {
        try { child.stdin?.end?.(); } catch { /* 已经关了 */ }
      }
    })();

    const stop = () => {
      ac.abort();
      try { child.kill(); } catch { /* 已经没了 */ }
    };
    /**
     * **`job` 也要带上 `stop`**：`attach()` 的卸载分支只拿得到 `r.job`
     * （`job?.stop?.()`），以前那里永远是 undefined —— 换声音档 / 卸载时
     * 正在念的 ffplay 不会被掐，新旧两句会叠在一起。
     */
    job.stop = stop;

    return {
      job,
      spoken: () => spoken,
      failed: () => failed,
      // 写完 PCM（run）之后还要等播放器真的结束（closed）
      done: Promise.all([run, closed]).then(() => undefined),
      stop,
    };
  }

  /**
   * 挂上总线。**服务不可用就抛**（带人话原因）：
   * `voice.js` 会把这条原因记进 `lastError`，`status` / 检查卡片就有一行可读的「为什么没声音」。
   */
  async function attach(api, options = {}) {
    const st = status();
    if (!st.ok) throw new Error(hostVoiceReason(st.reason));

    let job = null;
    const pending = [];
    const MAX_PENDING = 2;
    let alive = true;

    const drain = () => {
      if (!alive) { pending.length = 0; return; }
      const next = pending.shift();
      if (next) startOne(next);
    };

    const startOne = (ev) => {
      const r = speakWith(api, ev, options);
      if (r.skipped) {
        try { api.emitSpeech({ text: ev.text, at: ev.at ?? null, state: 'skipped' }); } catch { /* 没人听 */ }
        drain();
        return;
      }
      job = r.job;
      r.done.then(() => {
        if (r.failed() || !r.spoken()) {
          // 一个字都没说出来才报 skipped；已经念了一半就让它安静结束（和别的适配器一致）
          if (!r.spoken()) {
            try { api.emitSpeech({ text: ev.text, at: ev.at ?? null, state: 'skipped' }); } catch { /* 没人听 */ }
          }
          if (r.failed()) log(`[host-tts] 这句没念成：${r.failed()}`);
        }
        if (job === r.job) job = null;
        drain();
      });
    };

    const off = api.onSpeech((ev) => {
      if (ev?.state !== 'due') return;
      const text = String(ev.text ?? '').trim();
      if (!text || !alive) return;
      if (job) {
        // 正在念：排队，念完接上；上限 2，再多丢最旧的（和 DeepSeek / edge 适配器一致）
        if (pending.length >= MAX_PENDING) {
          const old = pending.shift();
          try { api.emitSpeech({ text: old.text, at: old.at ?? null, state: 'skipped' }); } catch { /* 没人听也无所谓 */ }
        }
        pending.push({ text, at: ev.at ?? null, origin: ev.origin });
        return;
      }
      startOne({ text, at: ev.at ?? null, origin: ev.origin });
    });

    log(`[host-tts] attached: ${st.provider} / ${pickVoice(st, options)} @ ${st.sampleRate} Hz`);

    return () => {
      alive = false;
      pending.length = 0;
      try { off?.(); } catch { /* 已经退订 */ }
      try { job?.stop?.(); } catch { /* 已经没了 */ }
      job = null;
    };
  }

  /**
   * 预渲染到文件（重启告别用）：整段合成完，拼 RIFF 头写成 PCM wav。
   * 不需要 ffplay、不需要 ffmpeg —— 宿主服务给的就是窗要的格式。
   */
  async function render(text, { out, options = {} } = {}) {
    const st = status();
    if (!st.ok) return { ok: false, reason: hostVoiceReason(st.reason) };
    const svc = service();
    const body = String(text ?? '').trim();
    if (!body) return { ok: false, reason: 'empty-text' };
    const parts = chunksFor(body, st);
    if (!parts.length) return { ok: false, reason: 'empty-text' };
    const voice = pickVoice(st, options);
    const ac = new AbortController();
    const timer = setTimeout(() => ac.abort(), RENDER_TIMEOUT_MS);
    try {
      const bufs = [];
      for (const chunk of parts) {
        const spec = svc.resolve({ text: chunk, voice });
        for await (const buf of svc.synthesize(spec, ac.signal)) {
          const bytes = Buffer.isBuffer(buf) ? buf : Buffer.from(buf);
          if (bytes.length) bufs.push(bytes);
        }
      }
      const pcm = Buffer.concat(bufs);
      if (!pcm.length) return { ok: false, reason: 'empty-audio' };
      writeFileSync(out, pcmWav(pcm, st.sampleRate));
      return { ok: true };
    } catch (e) {
      return { ok: false, reason: String(e?.message ?? e).slice(0, 200) };
    } finally {
      clearTimeout(timer);
    }
  }

  return { id: HOST_VOICE_SPEC, status, attach, render };
}
