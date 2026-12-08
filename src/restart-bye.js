/**
 * restart-bye.js — 重启 DSH 时窗播的那句「告别」的**预渲染缓存**。
 *
 * 为什么要有这个文件（2026-12-04）：
 *
 * - 声音层整个长在宿主进程里：`speakAssistantReply` 发事件、适配器 spawn 播放器。
 *   DSH 一重启，正在念的那句跟着进程树一起被收掉 —— 用户听到的是硬切。
 * - 窗是 `detached: true` 起的，重启全程都在，**只有它能接住那个瞬间**；
 *   但窗没有 TTS 引擎，也不该复制一套。
 * - 折中：**宿主活着的时候把这句话渲染成 wav**，窗在杀完旧进程后用 `winsound` 放。
 *   音色跟当前档一致（edge / SAPI / DeepSeek 各自渲染），窗侧零依赖、零延迟。
 *
 * 缓存与失效：`~/.dsh/see-now/restart-bye.wav` + `restart-bye.json`。
 * 指纹 = 缓存版本 + 台词 + `voiceSignature()`（适配器路径 / tts.json 内容 / options）。
 * 指纹变了才重新渲染；渲染失败不写 meta，`status` 会报原因。
 *
 * 渲染能力在适配器里（`render(text, {out})`，见 `voice.js` 的同名导出）。适配器
 * 没实现就静默 —— 重启时窗读不到 wav，不播，没有副作用。
 */

import { mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';

import { readTuning } from './tuning.js';
import { renderConfiguredVoice, voiceSignature } from './voice.js';

export const RESTART_BYE_FILE = 'restart-bye.wav';
export const RESTART_BYE_META = 'restart-bye.json';
/**
 * 缓存格式版本：渲染流程 / 文件格式变了就 +1，旧缓存自动重做。
 * 2（2026-12-04）：合成前会给没有终止标点的台词补「。」——尾音不再硬断。
 * 3（2026-12-04）：告别句改用干练档（反应档念 Uh hum 像唱歌）；念法变了但指纹里的
 *   台词没变，只能靠版本号顶掉旧 wav。
 * 4（2026-12-09）：指纹里的 `sig` 挪回第 3 段（窗的 `bye_matches_voice` 按
 *   `split("|")[2]` 取适配器路径；3 版把 `variant` 插在了它前面，于是窗永远等满 8 秒）。
 */
export const RESTART_BYE_VERSION = 4;
/** 失败后多久再试（秒）：避免每条回复都去撞一次断网的合成接口。 */
const RETRY_MS = 60_000;
/** 小于这个字节数的 wav 当成坏文件（正常一条 2–3 秒的 PCM 是 50–150 KB）。 */
const MIN_WAV_BYTES = 1000;

function homeDir(env = process.env) {
  return env.DSH_HOME || join(env.USERPROFILE || env.HOME || homedir(), '.dsh');
}

/** 和宿主其它运行时状态同一个目录（`chatDir()` / 窗的 `cache_dir()`）。 */
export function restartByeDir(env = process.env) {
  return join(homeDir(env), 'see-now');
}

export function restartByePath(env = process.env) {
  return join(restartByeDir(env), RESTART_BYE_FILE);
}

function metaPath(env = process.env) {
  return join(restartByeDir(env), RESTART_BYE_META);
}

/**
 * 配置里的候选台词（可以是一句，也可以是一组）。
 * `null` = 关掉播报（`restartBye: null` / `false` / 空串 / 空数组）。
 */
export function restartByeCandidates(env = process.env) {
  try {
    const v = readTuning({ env }).restartBye;
    if (typeof v === 'string') return v.trim() ? [v.trim()] : [];
    if (Array.isArray(v)) return v.filter((x) => typeof x === 'string' && x.trim()).map((x) => x.trim());
    return [];
  } catch {
    return [];
  }
}

/** 本进程挑中的那句：同一次运行里始终一致，跨重启才换（一组台词轮着念）。 */
let chosenText = null;
let chosenForPid = 0;

/**
 * 当前要念的那句；`null` = 不说。
 * 配一组台词时按进程挑一句——**每个宿主进程只挑一次**，指纹里带 pid，所以下次启动会重渲染。
 */
export function restartByeText(env = process.env) {
  const list = restartByeCandidates(env);
  if (!list.length) return null;
  if (list.length === 1) return list[0];
  if (chosenText && chosenForPid === process.pid && list.includes(chosenText)) return chosenText;
  chosenText = list[Math.floor(Math.random() * list.length)];
  chosenForPid = process.pid;
  return chosenText;
}

/**
 * 指纹：缓存版本 + 台词 + 念法变体 + 声音配置 + **进程号**。空串 = 没配适配器（无从渲染）。
 *
 * - 为什么带「变体」（2026-12-04）：精炼档和其它范围的念法不同——精炼整段在交代进度，
 *   告别句跟着用交代进度那档；其余范围是「在旁边接一句」。不带变体的话，换了朗读范围
 *   指纹不变，窗会一直播上一档的缓存，听起来像没换过。
 * - 为什么带「进程号」（2026-12-04）：配了一组台词时，每次重启要换一句。进程号变了
 *   指纹就变，`ensureRestartBye` 自然重渲染。代价是每次启动多合成一句（约几分钱）。
 *
 * **段序是契约**（2026-12-09 修）：窗的 `bye_matches_voice` 按 `split("|")[2]` 取
 * 「这一版是哪个声音档」，所以 `sig`（以适配器路径或 `dsh-host` 开头）必须紧跟台词，
 * 变体放在它后面。2026-12-04 把变体插到了第 3 段，窗从此永远判「不匹配」，每次重启
 * 白等满 `BYE_WAIT_SEC`（8 秒）。
 */
export function restartByeFingerprint(env = process.env) {
  const text = restartByeText(env);
  if (!text) return '';
  const sig = voiceSignature(env);
  if (!sig) return '';
  let scope = 'off';
  try { scope = String(readTuning({ env }).speakScope ?? 'off'); } catch { /* 读不到按非精炼 */ }
  const variant = scope === 'full' ? 'full' : 'live';
  return `${RESTART_BYE_VERSION}|${text}|${sig}|${variant}|${process.pid}`;
}

function readMeta(env = process.env) {
  try {
    const raw = JSON.parse(readFileSync(metaPath(env), 'utf8'));
    return raw && typeof raw === 'object' ? raw : null;
  } catch {
    return null;   // 没有 / 坏了都当没缓存
  }
}

/** wav 在不在、是不是正常大小（不读内容：窗只按字节数判，宿主也一样）。 */
function wavBytes(env = process.env) {
  try {
    const st = statSync(restartByePath(env));
    return st.isFile() && st.size >= MIN_WAV_BYTES ? st.size : 0;
  } catch {
    return 0;
  }
}

let lastError = null;
let lastAttemptFp = '';
let lastAttemptAt = 0;
let inflight = null;

/**
 * 保证缓存是当前配置那一版；必要时**异步重渲染**。
 *
 * 调用点（`index.js`）：插件启动后一次、每次回复朗读前一次。前者保证开 DSH 就有
 * 缓存可用，后者保证「设置页换完声音下一句就生效」也覆盖到告别句。
 *
 * 不抛：声音是可选能力，重启播报没生成也不该影响任何东西。
 *
 * @returns {Promise<{ok:boolean, path?:string, cached?:boolean, disabled?:boolean, reason?:string}>}
 */
export async function ensureRestartBye({ env = process.env, log = () => {} } = {}) {
  const text = restartByeText(env);
  if (!text) return { ok: true, disabled: true };
  const fp = restartByeFingerprint(env);
  if (!fp) return { ok: false, reason: 'not-configured' };

  const meta = readMeta(env);
  const bytes = wavBytes(env);
  if (bytes && meta?.fingerprint === fp) return { ok: true, cached: true, path: restartByePath(env), bytes };

  // **先看有没有正在跑的那一次**：并发调用要等同一个结果。
  // 不能先判退避 —— 第一次调用刚把 lastAttemptFp 设成 fp、lastError 还是上一份指纹的旧错，
  // 第二个调用会被自己的同伴误判成"刚失败过"（单测当场踩到）。
  if (inflight) return inflight;

  // 同一份指纹刚失败过：退避一段，别让每条回复都去撞一次断网 / 缺 key 的合成接口
  if (lastError && lastAttemptFp === fp && Date.now() - lastAttemptAt < RETRY_MS) {
    return { ok: false, reason: lastError };
  }

  inflight = (async () => {
    lastAttemptFp = fp;
    lastAttemptAt = Date.now();
    const out = restartByePath(env);
    const tmp = `${out}.tmp`;
    try {
      mkdirSync(dirname(out), { recursive: true });
      rmSync(tmp, { force: true });   // 上一次崩在写一半时留下的
      const r = await renderConfiguredVoice(text, tmp, { env, log });
      if (!r.ok) {
        lastError = r.reason || 'render-failed';
        rmSync(tmp, { force: true });
        log(`[restart-bye] 没生成：${lastError}`);
        return { ok: false, reason: lastError };
      }
      const st = statSync(tmp);
      if (!st.isFile() || st.size < MIN_WAV_BYTES) {
        lastError = `渲染出来的文件不对（${st.size} B）`;
        rmSync(tmp, { force: true });
        log(`[restart-bye] 没生成：${lastError}`);
        return { ok: false, reason: lastError };
      }
      // rename 是原子的：窗要么看到旧文件、要么看到新的，不会读到半截。
      // Windows 上目标正被窗播放时 rename 会失败 —— 保留旧缓存，下一次再试。
      renameSync(tmp, out);
      writeFileSync(metaPath(env), JSON.stringify({
        v: RESTART_BYE_VERSION, fingerprint: fp, text, at: Date.now(), bytes: st.size,
      }, null, 2), 'utf8');
      lastError = null;
      log(`[restart-bye] 已生成：${out}（${st.size} B）`);
      return { ok: true, path: out, bytes: st.size };
    } catch (e) {
      lastError = String(e?.message ?? e).slice(0, 200);
      rmSync(tmp, { force: true });
      log(`[restart-bye] 生成失败：${lastError}`);
      return { ok: false, reason: lastError };
    } finally {
      inflight = null;
    }
  })();
  return inflight;
}

/** `status` 的一行：能不能播、为什么不能。**不读内容**，只看缓存状态。 */
export function restartByeLine({ env = process.env } = {}) {
  if (!restartByeText(env)) return '关闭（see-now.json 的 restartBye 为空）';
  const bytes = wavBytes(env);
  if (bytes) return `已就绪（${Math.round(bytes / 1024)} KB，杀完旧进程由窗播）`;
  if (!restartByeFingerprint(env)) return '没生成（没配声音，或这一档不支持预渲染）';
  return lastError ? `没生成（${lastError}）` : '没生成（还没有跑过预渲染）';
}
