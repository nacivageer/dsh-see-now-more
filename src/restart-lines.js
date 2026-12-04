/**
 * restart-lines.js — 重启回来时报的那一句的**轮换状态**（2026-12-04）。
 *
 * 为什么单列一个文件：这三句每次重启只说一句，而重启一次就换一个宿主进程 ——
 * 进程内的轮换器记不住上一次（`createRotator` 的状态活不过重启）。要「不连着重复」，
 * 只能把最近抽过的句子落盘。候选句本身在 `canned-lines.js`，和别的固定句一起预渲染。
 *
 * 状态文件 `~/.dsh/see-now/restart-back.json`，只存最近两次；坏了 / 没有都当没抽过。
 */

import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { RESTART_BACK_VARIANTS, RESTART_NOTICE_VARIANTS } from './canned-lines.js';
import { chatDir } from './chat.js';
import { RESTART_RECEIPT_MARK } from './host-info.js';

export const RESTART_BACK_FILE = 'restart-back.json';
export const RESTART_NOTICE_FILE = 'restart-notice.json';
/** 记住最近几次：三句候选记住两次，下一次必然是剩下那句。 */
const KEEP = 2;

/**
 * 这条 `session/event` 是不是「重启回执」那条用户消息。
 *
 * 为什么需要它：回执投进会话（`followup`）到模型真的收到，中间隔着几秒 —— 宿主 15:59:00
 * 就 flush 了，模型这一轮 15:59:07 才起、回执 15:59:09 才拼进请求。早说就落在窗和历史
 * 还没加载完的空白里（2026-12-04 用户当场指出）。所以要等**这条消息自己**的事件。
 *
 * 主判据是 followup 的消息 id；宿主换了 id 的场合（转投 / 老版本）退回文字标记。
 *
 * @param {{type?:string, data?:object}} event
 * @param {{messageId?:string}} [pending]
 * @returns {boolean}
 */
export function isRestartReceiptEvent(event, pending = {}) {
  if (event?.type !== 'user/message') return false;
  const data = event?.data ?? {};
  if (pending?.messageId && data?.id === pending.messageId) return true;
  const blocks = Array.isArray(data?.content) ? data.content : [];
  return blocks.some((b) => b?.type === 'text' && String(b.text ?? '').startsWith(RESTART_RECEIPT_MARK));
}

function readRecent(path) {
  try {
    const raw = JSON.parse(readFileSync(path, 'utf8').replace(/^\uFEFF/, ''));
    return Array.isArray(raw?.recent) ? raw.recent.filter((x) => typeof x === 'string') : [];
  } catch {
    return [];   // 没有 / 坏了都当没抽过
  }
}

/**
 * 挑一句「我回来了」。
 *
 * 不与最近 `KEEP` 次重复；候选不够（比如清单改了）就退回整组随机。
 * 状态写盘失败不影响这一句 —— 大不了下次重复一次。
 *
 * @param {{dir?: string, rng?: () => number}} [o]
 * @returns {string}
 */
export function pickRestartBack({ dir = chatDir(), rng = Math.random } = {}) {
  return pickPersisted({ file: RESTART_BACK_FILE, pool: RESTART_BACK_VARIANTS, dir, rng });
}

/**
 * 挑一句「排上重启了」。
 *
 * 和回来那句同一个理由要落盘：一次排队通常在**上一个宿主进程**里说，下一次又说时
 * 进程已经换了（`createRotator` 的状态活不过重启）。候选池不重复，也不与上两次重复。
 *
 * @param {{dir?: string, rng?: () => number}} [o]
 * @returns {string}
 */
export function pickRestartNotice({ dir = chatDir(), rng = Math.random } = {}) {
  return pickPersisted({ file: RESTART_NOTICE_FILE, pool: RESTART_NOTICE_VARIANTS, dir, rng });
}

/**
 * 落盘轮换的共用实现：读最近两句 → 从没说过的那几句里挑 → 原子写回。
 *
 * @param {{file:string, pool:readonly string[], dir:string, rng:() => number}} o
 */
function pickPersisted({ file, pool, dir, rng }) {
  const path = join(dir, file);
  const recent = readRecent(path).slice(-KEEP);
  const fresh = pool.filter((line) => !recent.includes(line));
  const candidates = fresh.length ? fresh : [...pool];
  const at = Math.min(candidates.length - 1, Math.floor(rng() * candidates.length));
  const line = candidates[Math.max(0, at)];
  try {
    mkdirSync(dir, { recursive: true });
    const tmp = `${path}.tmp`;
    writeFileSync(tmp, `${JSON.stringify({ recent: [...recent, line].slice(-KEEP) }, null, 2)}\n`, 'utf8');
    // 原子替换：宿主可能刚被另一个进程读着这份状态，不能让它看到半截 JSON
    renameSync(tmp, path);
  } catch {
    /* 记不住只影响下次会不会重复，不影响这一句 */
  }
  return line;
}
