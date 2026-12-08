/**
 * voice.js — 按路径挂一个外部声音适配器。**核心不内置任何引擎**。
 * 照搬 `dsh-watch-together/src/voice-adapter.js`，只做三件事：
 * 从配置读出"装哪个适配器"、dynamic import 它、记住 attach(api) 拿到的 detach。
 * 失败一律不抛 —— 声音是可选能力，装坏了最多没声音，不能让看屏幕起不来。
 *
 * ```json
 * // ~/.dsh/voice.json —— **和陪看共用同一份配置**
 * { "adapter": "D:/code/my-voice.mjs" }
 * ```
 *
 * 共用配置是有意的：用户装一个适配器，两个插件都能用。代价是同一时刻只该有一个在说话，
 * 所以两边都用同一个 `~/.dsh/tts.json` 音色，引擎串行由适配器自己保证。
 *
 * 适配器模块导出 `attach(api)`（或 default 导出同名函数），`api` 是
 * `{ onSpeech, speechSubscribers, emitSpeech, emitSpoken, lastSpeech }`。
 */

import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

import { createHostTts, HOST_VOICE_SPEC } from './host-tts.js';
import { emitSpeech, emitSpoken, lastSpeech, onSpeech, speechSubscribers } from './speech.js';

/**
 * 已挂载的适配器：specifier → { detach, subscriptions }。
 *
 * subscriptions 是这个适配器通过 `onSpeech` 建立的订阅。适配器自己返回 detach 也好、
 * 没返回也好，卸载时都必须清掉；否则 `speechSubscribers()` 会一直 > 0，
 * 我们会一直等一个永远不会来的 `spoken`。
 *
 * @type {Map<string, {detach: Function|null, subscriptions: Set<Function>}>}
 */
const attached = new Map();

/** 正在挂载中的 specifier → Promise，避免并发重复 attach。 */
const pending = new Map();

/**
 * 宿主 TTS 服务（`ctx.textToSpeech`）—— 由 `index.js` 在 apply 时注入一个 getter。
 *
 * 为什么用 getter 而不是直接存服务：profile 的 bundle 顺序里 read-aloud 可能排在
 * see-now 后面（这台机器上就是），apply 那一刻服务还没注册；而且用户可以在插件页
 * 随时关掉它。每次要用时现取，才对得上「关掉就是没声音」。
 */
let hostVoiceGetter = null;

/** 注册宿主 TTS 的取法（`index.js` 只调一次）。 */
export function provideHostVoice(getter) {
  hostVoiceGetter = typeof getter === 'function' ? getter : null;
}

function hostVoiceService() {
  try { return hostVoiceGetter?.() ?? null; } catch { return null; }
}

/**
 * 宿主 TTS 当前状态（status / 检查卡片用；不抛）。
 * @returns {{ok:boolean, reason?:string, voice?:string, voices?:string[], sampleRate?:number, provider?:string, maxCharacters?:number}}
 */
export function hostVoiceStatus(env = process.env) {
  return createHostTts({ getService: hostVoiceService, env }).status();
}

/** 读 `~/.dsh/voice.json`（和 `dsh-watch-together` 共用同一份）；读不到 / 坏了都当没配。 */
function voiceConfig(env = process.env) {
  const home = env.DSH_HOME || join(env.USERPROFILE || env.HOME || homedir(), '.dsh');
  try {
    const cfg = JSON.parse(readFileSync(join(home, 'voice.json'), 'utf8'));
    return cfg && typeof cfg === 'object' && !Array.isArray(cfg) ? cfg : null;
  } catch {
    return null;   // 没配就算了：这是可选能力
  }
}

/**
 * 声音从哪来：外部适配器还是 **DSH 宿主自己的 TTS**（2026-12-09）。
 *
 * `voice.json` 的形状（和陪看共用，所以宿主这一档用独立键，**不占 `adapter`** ——
 * 陪看会把 `adapter` 当模块路径 import，塞 `"dsh"` 这种哨兵值会让它报 import failed）：
 *
 * ```json
 * { "adapter": "C:/…/voice-edge-tts.mjs" }   // 外部适配器（旧行为）
 * { "host": "dsh" }                          // DSH 内置朗读服务（ctx.textToSpeech）
 * ```
 *
 * 优先 `DSH_VOICE_ADAPTER` 环境变量：那是给测试 / 临时换档用的显式覆盖。
 *
 * @returns {{kind:'host', id:string}|{kind:'adapter', spec:string}|null}
 */
export function configuredVoiceSource(env = process.env) {
  const fromEnv = String(env.DSH_VOICE_ADAPTER ?? '').trim();
  if (fromEnv) return { kind: 'adapter', spec: fromEnv };
  const cfg = voiceConfig(env);
  const host = String(cfg?.host ?? '').trim();
  if (host) return { kind: 'host', id: host };
  const spec = String(cfg?.adapter ?? '').trim();
  return spec ? { kind: 'adapter', spec } : null;
}

/**
 * 读 `~/.dsh/voice.json` 里的 `adapter`（外部适配器路径或包名）。
 * **只读"装哪个适配器"这一个字段** —— 音色、语速、引擎路径都是适配器自己的事。
 * 宿主内置那一档返回 `null`：它没有模块路径可指（要判档用 `configuredVoiceSource()`）。
 */
export function configuredVoiceAdapter(env = process.env) {
  const source = configuredVoiceSource(env);
  return source?.kind === 'adapter' ? source.spec : null;
}

/**
 * `voice.json` 里给适配器的 `options`（对象，可选）。
 *
 * **为什么加这个**：核心不内置引擎，引擎路径/模型目录该由用户决定；但以前除了
 * "用哪个适配器"没有任何透传入口，适配器只能把模型路径写死在自己代码里 ——
 * 用户换一个自己训的模型就得改别人的源码（2026-11-03 社区反馈原话：
 * "语音写死了一个地方去找那个模型，我明明自己搞过语音模型，能不能支持自定义"）。
 *
 * 现在 `{ "adapter": "...", "options": { "model": "D:/my/model" } }` 会原样交给
 * `attach(api, options)`。**老适配器不受影响**：它们本来就只接一个参数。
 */
export function configuredVoiceOptions(env = process.env) {
  const cfg = voiceConfig(env);
  const opts = cfg?.options;
  return opts && typeof opts === 'object' && !Array.isArray(opts) ? opts : null;
}

/** `D:/code/x.mjs`、`./x.mjs`、`/opt/x.mjs` 当路径；`my-voice-adapter` 当包名 */
function toImportSpecifier(spec) {
  const s = String(spec).trim();
  if (/^([a-zA-Z]:[\\/]|\\\\|\/|\.{1,2}[\\/])/.test(s)) {
    return pathToFileURL(s).href;
  }
  return s;
}

/** 在 attach 期间给 onSpeech 加一层记录，失败时才能精确回滚。 */
function trackedApi(api, subscriptions) {
  return {
    ...api,
    onSpeech(handler, options) {
      const off = onSpeech(handler, options);
      let active = true;
      const trackedOff = () => {
        if (!active) return false;
        active = false;
        subscriptions.delete(trackedOff);
        return off();
      };
      subscriptions.add(trackedOff);
      return trackedOff;
    },
  };
}

/**
 * 最后一次挂载失败的原因。
 *
 * 为什么留着：`status` 要能回答"配了适配器为什么没声音"。没有这个字段，
 * 现场只能靠猜（"是不是没重启？"），而真实原因往往是 import 路径写错了、
 * 或者适配器 `attach` 里探测引擎时抛了。
 */
let lastError = null;
/** 上一次失败属于哪个 spec —— 不记这个，切到别的适配器后会把旧错误安到新适配器头上。 */
let lastErrorSpec = null;

export function lastVoiceError() {
  return lastError;
}

/** 上一次失败是哪个 spec 的（跟 `lastVoiceError()` 配对用）。 */
export function lastVoiceErrorSpec() {
  return lastErrorSpec;
}

/**
 * 已经 import 好的适配器（或宿主 TTS 那种内置对象）共用的挂载流程：
 * 调 `attach(api, options)`、记订阅、成功清错、失败精确退订。
 *
 * @param {string} key 已挂载表里的键（外部适配器是路径，宿主 TTS 是 `dsh-host`）
 * @param {{attach?:Function, default?:Function, adapterName?:string}} mod
 */
async function mountAdapter(key, mod, { log = () => {}, options = null } = {}) {
  const attach = mod?.attach ?? mod?.default;
  if (typeof attach !== 'function') {
    const reason = 'module does not export attach(api) (or a default function)';
    log(`[voice] ${key}: ${reason}`);
    lastError = reason; lastErrorSpec = key; return { ok: false, reason };
  }

  const subscriptions = new Set();
  try {
    const detach = await attach(trackedApi({
      onSpeech, speechSubscribers, emitSpeech, emitSpoken, lastSpeech,
    }, subscriptions), options ?? {});
    attached.set(key, {
      detach: typeof detach === 'function' ? detach : null,
      subscriptions,
    });
    // 模块没有自报名字时用路径末段 —— `attach.name` 永远是 "attach"，没有信息量
    const name = String(mod?.adapterName ?? key).split(/[\\/]/).filter(Boolean).pop() || key;
    log(`[voice] adapter attached: ${name}`);
    lastError = null; lastErrorSpec = null;                       // 成功了就别再报旧错
    return { ok: true, name };
  } catch (e) {
    // attach 可能已经订阅后才抛。只返回失败还不够：那些订阅还挂在总线上，
    // 这里精确退订，不碰其他订阅者。
    for (const off of [...subscriptions]) {
      try { off(); } catch { /* 退订本身失败也要继续清 */ }
    }
    const reason = `attach failed: ${String(e?.message ?? e).slice(0, 200)}`;
    log(`[voice] ${key}: ${reason}`);
    lastError = reason; lastErrorSpec = key; return { ok: false, reason };
  }
}

/**
 * 挂载一个外部适配器。**核心只做 dynamic import，不内置任何引擎**。
 *
 * @param {string} spec 模块名或文件路径
 * @param {{ log?: (msg:string)=>void }} [o]
 * @returns {Promise<{ok:boolean, reason?:string, cached?:boolean, name?:string}>}
 */
export async function loadVoiceAdapter(spec, { log = () => {}, options = null } = {}) {
  const raw = String(spec ?? '').trim();
  if (!raw) { lastError = 'empty-specifier'; return { ok: false, reason: 'empty-specifier' }; }
  if (attached.has(raw)) return { ok: true, cached: true, name: raw };
  if (pending.has(raw)) return pending.get(raw);

  const work = (async () => {
    let mod = null;
    try {
      mod = await import(toImportSpecifier(raw));
    } catch (e) {
      const reason = `import failed: ${String(e?.message ?? e).slice(0, 200)}`;
      log(`[voice] ${raw}: ${reason}`);
      lastError = reason; lastErrorSpec = raw; return { ok: false, reason };
    }
    return mountAdapter(raw, mod, { log, options });
  })();

  pending.set(raw, work);
  try {
    return await work;
  } finally {
    pending.delete(raw);
  }
}

/**
 * 挂载宿主 TTS（`voice.json` 的 `host: "dsh"`）。失败原因会进 `lastError`，
 * 由 status / 检查卡片读出来 —— 「插件页没开朗读」「没登录」都不该让用户去猜。
 */
export async function loadHostVoice({ env = process.env, log = () => {}, options = null } = {}) {
  if (attached.has(HOST_VOICE_SPEC)) return { ok: true, cached: true, name: HOST_VOICE_SPEC };
  if (pending.has(HOST_VOICE_SPEC)) return pending.get(HOST_VOICE_SPEC);

  const work = (async () => {
    const adapter = createHostTts({ getService: hostVoiceService, env, log });
    return mountAdapter(HOST_VOICE_SPEC, adapter, { log, options });
  })();

  pending.set(HOST_VOICE_SPEC, work);
  try {
    return await work;
  } finally {
    pending.delete(HOST_VOICE_SPEC);
  }
}

/** 按配置挂载（没配就是 no-op）。**这是核心唯一碰声音的地方**。 */
export async function attachConfiguredVoice({ env = process.env, log = () => {} } = {}) {
  const source = configuredVoiceSource(env);
  if (!source) return { ok: false, reason: 'not-configured' };
  if (source.kind === 'host') {
    return loadHostVoice({ env, log, options: configuredVoiceOptions(env) });
  }
  return loadVoiceAdapter(source.spec, { log, options: configuredVoiceOptions(env) });
}

/**
 * 用当前配置的适配器把一句话**渲染成音频文件**（只合成，不播放）。
 *
 * 为什么需要它：DSH 重启时，正在念的那句会跟着宿主进程一起被收掉（见
 * `docs/决策记录.md`「重启前的告别」）。要让窗在宿主死后还能说一句，只能**先把声音
 * 渲染成文件**，由窗自己放。渲染能力属于适配器（引擎在适配器里），核心只负责转调。
 *
 * 适配器的可选能力：导出 `render(text, { out, options })`，把音频写到 `out`
 * （Windows 上是 PCM wav —— 窗用 `winsound` 播，只认 PCM）。**没有这个导出不算错**，
 * 只是重启时没声音：外部适配器 / 旧适配器不实现就行。
 *
 * 注意：这里**不 attach** —— attach 会订阅总线和探测引擎，渲染只是一次性的转调。
 * 不碰 `lastError`：那是「声音挂不上」的原因，不能被「这一档不支持预渲染」污染。
 *
 * @returns {Promise<{ok:boolean, path?:string, reason?:string}>}
 */
export async function renderConfiguredVoice(text, outPath, { env = process.env, log = () => {} } = {}) {
  const source = configuredVoiceSource(env);
  if (!source) return { ok: false, reason: 'not-configured' };
  const base = configuredVoiceOptions(env);
  // 宿主 TTS：一次性的合成对象，不 attach（attach 会订阅总线，渲染只是转调）
  if (source.kind === 'host') {
    try {
      const adapter = createHostTts({ getService: hostVoiceService, env, log });
      const r = await adapter.render(String(text ?? ''), { out: outPath, options: base ?? {} });
      if (r && r.ok === false) {
        log(`[voice] 宿主 TTS 预渲染失败：${r.reason}`);
        return { ok: false, reason: String(r.reason || 'render-failed').slice(0, 200) };
      }
      return { ok: true, path: outPath };
    } catch (e) {
      return { ok: false, reason: `render failed: ${String(e?.message ?? e).slice(0, 200)}` };
    }
  }
  const spec = source.spec;
  let mod = null;
  try {
    mod = await import(toImportSpecifier(spec));
  } catch (e) {
    const reason = `import failed: ${String(e?.message ?? e).slice(0, 200)}`;
    log(`[voice] 渲染失败（${spec}）：${reason}`);
    return { ok: false, reason };
  }
  if (typeof mod?.render !== 'function') {
    log(`[voice] ${spec} 没有导出 render()，没法预渲染重启播报`);
    return { ok: false, reason: 'no-render' };
  }
  try {
    const r = await mod.render(String(text ?? ''), {
      out: outPath,
      options: base ?? {},
    });
    if (r && r.ok === false) {
      return { ok: false, reason: String(r.reason || 'render-failed').slice(0, 200) };
    }
    return { ok: true, path: outPath };
  } catch (e) {
    return { ok: false, reason: `render failed: ${String(e?.message ?? e).slice(0, 200)}` };
  }
}

/**
 * 当前配置的**指纹**：适配器路径 + `tts.json` 的**内容摘要**。
 *
 * 为什么需要指纹：适配器在 `attach` 那一刻把 `tts.json` 读进闭包，之后改文件它**看不见**。
 * 有了指纹，每次调用就能自己判断"配置变没变"，变了就重挂 —— 不用重启 DSH。
 * 核心在这里只看"变没变"，不解释内容：音色、语速都是适配器自己的事。
 *
 * 为什么用内容摘要而不是 mtime：mtime 的分辨率只到毫秒，同一毫秒内两次同长度的写入
 * 会被判成没变 —— 这个坑单测里当场踩到过。这个文件只有几十字节，读一遍比 stat 贵不了多少。
 *
 * 宿主 TTS 这一档没有模块路径：指纹里放 `dsh-host|<服务状态>|<options>`。
 * 服务从「没登录」变成「就绪」、或者 DSH 朗读换了个音色，指纹都会变 —— 重挂 / 重渲告别句。
 */
export function voiceSignature(env = process.env) {
  const source = configuredVoiceSource(env);
  if (!source) return '';
  // `options` 也算进指纹：它是**挂载时**读进闭包的，改了不重挂就等于没改
  let opts = '';
  try { opts = JSON.stringify(configuredVoiceOptions(env) ?? null); } catch { opts = '?'; }
  if (source.kind === 'host') {
    const st = hostVoiceStatus(env);
    const stamp = st.ok ? `ready:${st.voice}:${st.sampleRate}` : `down:${st.reason}`;
    return `${HOST_VOICE_SPEC}|${stamp}|${opts}`;
  }
  const home = env.DSH_HOME || join(env.USERPROFILE || env.HOME || homedir(), '.dsh');
  let ttsStamp = 'none';
  try {
    const buf = readFileSync(join(home, 'tts.json'));
    ttsStamp = createHash('sha256').update(buf).digest('hex').slice(0, 16);
  } catch { /* 没有 tts.json：用适配器自己的默认值 */ }
  return `${source.spec}|${ttsStamp}|${opts}`;
}

/** 上一次成功挂载时的指纹。 */
let attachedSig = null;

/**
 * **每次调用都过一遍**的挂载检查。
 *
 * - 没配 → 什么都不做（声音是可选能力）；
 * - 已挂且指纹没变 → 一次 stat 的代价，立刻返回；
 * - 配置变了（换了适配器，或者改了 `tts.json`）→ 卸掉重挂。
 *
 * 放在工具入口而不是启动时，是为了"改完配置下一句就生效"。
 */
export async function ensureConfiguredVoice({ env = process.env, log = () => {} } = {}) {
  const sig = voiceSignature(env);
  if (!sig) return { ok: false, reason: 'not-configured' };
  if (attachedSig === sig && attached.size > 0) return { ok: true, cached: true };
  if (attached.size > 0) {
    log('[voice] 配置变了，重挂适配器');
    await detachAdapters();
  }
  const r = await attachConfiguredVoice({ env, log });
  if (r.ok) attachedSig = sig;
  return r;
}

/** 已挂载的适配器列表（排查用） */
export function attachedAdapters() {
  return [...attached.keys()];
}

/**
 * 全部卸载（测试/热重载用）。
 *
 * **只卸载适配器自己的订阅**，不调用 `__resetSpeech()`：其他订阅者可能还活着，
 * 一次热重载不该让它们一起消失。
 */
export async function detachAdapters() {
  for (const [, entry] of attached) {
    try { await entry.detach?.(); } catch { /* 卸不掉也继续 */ }
    for (const off of [...entry.subscriptions]) {
      try { off(); } catch { /* 已经退订 */ }
    }
  }
  attached.clear();
}
