/**
 * restart-hello.js — 「不是自己发起的重启」开始那一刻窗播的那一句（2026-12-04）。
 *
 * 为什么单独一条缓存：告别句（`restart-bye.wav`）是**发起者**的口吻（「我让 dsh 重启了 /
 * 我等 dsh 重启好了」）。窗按钮、或别的会话排的队 —— 这个会话只是被牵连的旁观者，
 * 说那句是冒充发起者；它该说的是「嗯？DSH在重启？」（`RESTART_OBSERVER_START`）。
 *
 * 机制与 `restart-bye.js` 同一条路：宿主活着时渲染成 wav（窗没有 TTS 引擎），
 * 窗在杀完旧进程后用 `winsound` 播；指纹变了才重渲染。这几句都钉干练档。
 *
 * 缓存：`~/.dsh/see-now/restart-hello.wav` + `restart-hello.json`。
 */

import { mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { RESTART_OBSERVER_START } from './canned-lines.js';
import { restartByeDir } from './restart-bye.js';
import { renderConfiguredVoice, voiceSignature } from './voice.js';

export const RESTART_HELLO_FILE = 'restart-hello.wav';
export const RESTART_HELLO_META = 'restart-hello.json';
/** 缓存格式版本：渲染流程变了就 +1，旧缓存自动重做。 */
export const RESTART_HELLO_VERSION = 1;
/** 失败后多久再试（秒）：别让每 2 秒一拍都去撞一次断网的合成接口。 */
const RETRY_MS = 60_000;
/** 小于这个字节数的 wav 当成坏文件（正常一条 1–3 秒的 PCM 是 40–150 KB）。 */
const MIN_WAV_BYTES = 1000;

export function restartHelloPath(env = process.env) {
  return join(restartByeDir(env), RESTART_HELLO_FILE);
}

function metaPath(env) {
  return join(restartByeDir(env), RESTART_HELLO_META);
}

/** 这句话是固定的，不跟配置走；关掉的是「重启播报」那个总开关（窗侧判）。 */
export function restartHelloText() {
  return RESTART_OBSERVER_START;
}

/** 指纹：缓存版本 + 台词 + 声音配置。没配适配器 = 空串（无从渲染）。 */
export function restartHelloFingerprint(env = process.env) {
  const sig = voiceSignature(env);
  if (!sig) return '';
  return `${RESTART_HELLO_VERSION}|${restartHelloText()}|${sig}`;
}

function readMeta(env) {
  try {
    const raw = JSON.parse(readFileSync(metaPath(env), 'utf8'));
    return raw && typeof raw === 'object' ? raw : null;
  } catch {
    return null;   // 没有 / 坏了都当没缓存
  }
}

function wavBytes(env) {
  try {
    const st = statSync(restartHelloPath(env));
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
 * 保证缓存是当前声音档那一版；必要时异步重渲染。**不抛**：声音是可选能力。
 *
 * @returns {Promise<{ok:boolean, path?:string, cached?:boolean, reason?:string}>}
 */
export async function ensureRestartHello({ env = process.env, log = () => {} } = {}) {
  const fp = restartHelloFingerprint(env);
  if (!fp) return { ok: false, reason: 'not-configured' };

  const meta = readMeta(env);
  const bytes = wavBytes(env);
  if (bytes && meta?.fingerprint === fp) return { ok: true, cached: true, path: restartHelloPath(env), bytes };

  if (inflight) return inflight;
  if (lastError && lastAttemptFp === fp && Date.now() - lastAttemptAt < RETRY_MS) {
    return { ok: false, reason: lastError };
  }

  inflight = (async () => {
    lastAttemptFp = fp;
    lastAttemptAt = Date.now();
    const out = restartHelloPath(env);
    const tmp = `${out}.tmp`;
    try {
      mkdirSync(restartByeDir(env), { recursive: true });
      rmSync(tmp, { force: true });
      const r = await renderConfiguredVoice(restartHelloText(), tmp, { env, log });
      if (!r.ok) {
        lastError = r.reason || 'render-failed';
        rmSync(tmp, { force: true });
        log(`[restart-hello] 没生成：${lastError}`);
        return { ok: false, reason: lastError };
      }
      const st = statSync(tmp);
      if (!st.isFile() || st.size < MIN_WAV_BYTES) {
        lastError = `渲染出来的文件不对（${st.size} B）`;
        rmSync(tmp, { force: true });
        log(`[restart-hello] 没生成：${lastError}`);
        return { ok: false, reason: lastError };
      }
      renameSync(tmp, out);
      writeFileSync(metaPath(env), JSON.stringify({
        v: RESTART_HELLO_VERSION, fingerprint: fp, text: restartHelloText(), at: Date.now(), bytes: st.size,
      }, null, 2), 'utf8');
      lastError = null;
      log(`[restart-hello] 已生成：${out}（${st.size} B）`);
      return { ok: true, path: out, bytes: st.size };
    } catch (e) {
      lastError = String(e?.message ?? e).slice(0, 200);
      rmSync(tmp, { force: true });
      log(`[restart-hello] 生成失败：${lastError}`);
      return { ok: false, reason: lastError };
    } finally {
      inflight = null;
    }
  })();
  return inflight;
}

/** `status` 的一行：这句能不能播、为什么不能。**不读内容**。 */
export function restartHelloLine({ env = process.env } = {}) {
  const bytes = wavBytes(env);
  if (bytes) return `已就绪（${Math.round(bytes / 1024)} KB，杀完旧进程由窗播）`;
  if (!restartHelloFingerprint(env)) return '没生成（没配声音适配器，或适配器不支持预渲染）';
  return lastError ? `没生成（${lastError}）` : '没生成（还没有跑过预渲染）';
}
