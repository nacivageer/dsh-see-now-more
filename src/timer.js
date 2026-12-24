/**
 * timer.js — 「钟」：定时跑 tick、该叫时叫醒模型。照搬 `dsh-watch-together/src/timer.js`。
 *
 * 职责只有两件：`startTicker`（起钟）、`wakeSession`（叫醒）。它不取图、不做判断。
 *
 * ## 为什么必须是插件自己起钟，而不是靠模型反复调工具
 *
 * 一开始 see-now 是"模型调 `watch(20s)` → 拿一张图 → 说话 → 再调一次"。
 * 实测这样跑不住：**模型拿到图、回完话就停了**，用户看到的是"它答一句就没下文了"。
 * 模型没有理由主动再调一次 —— 它不知道下一次该什么时候调。
 *
 * 所以钟必须在插件里：tick 每 2 秒敲一次（几乎不花钱），只有真的攒够一张图才叫醒。
 * 叫醒一次 = 往会话投一条消息 = 模型跑一轮，这才贵。
 *
 * ## 取服务必须容错
 *
 * cordis 的 `ctx` 是 Proxy：服务没在 `inject` 里声明时，`get` 陷阱**直接抛**
 * `cannot get property "x" without inject`。`?.` 只挡 null/undefined，**挡不住异常**。
 * 所以一律走 `ctx.get(name)`，再包一层 try。
 */

import { randomUUID } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { chatDir } from './chat.js';

/**
 * 从 cordis 上下文里取一个**可选**服务（取不到返回 null，绝不抛）。
 */
export function serviceOf(ctx, name) {
  if (!ctx) return null;
  try {
    if (typeof ctx.get === 'function') {
      const viaGet = ctx.get(name);
      if (viaGet) return viaGet;
    }
  } catch { /* 没有 get() / 服务没注册，往下走 */ }
  try {
    return ctx[name] ?? null;
  } catch {
    return null;      // Proxy 抛的那个 "without inject"，在这里收住
  }
}

/** 取 `sessionController`：先 `ctx.get()`，老环境才退回属性访问。 */
export function controllerOf(ctx) {
  return serviceOf(ctx, 'sessionController');
}

/**
 * 唤醒用的消息：DSH 的 `followup()` 要的是一条 user 角色的消息（`MessageBase`）。
 *
 * ## 图片块只收附件引用（2026-11-26 事故）
 *
 * 合法形状只有 `{type:'image', attachment:{attachmentId,…}}` —— 由
 * `attachments.saveImage()` 换来的引用。**内联 base64 的 `{data, mimeType}` 不是
 * 合法形状**：`agent.followup()` 这条路上没有任何准入校验，投进去什么样就存什么样，
 * 而 DeepSeek adapter 准备请求时要读 `block.attachment.width`，读到 undefined 直接
 * TypeError → 被最外层兜底包成 `TRANSPORT`（界面文案「DeepSeek Messages transport
 * failed」）。重试 5 次全废，坏块还留在持久历史里，之后**每一轮连纯文本都失败**，
 * 会话等于被锁死。所以这里宁可让这一条投递失败（reason 会出现在 relay.log 和窗口上），
 * 也绝不静默把图丢掉或者把字节塞进去。
 */
function followupMessage(text, { kind = 'see-now', images = [] } = {}) {
  const content = [];
  const body = String(text ?? '');
  // 图片在前、文字在后（2026-11-26 `.34`）：浮窗原文就是「图片 markdown 然后正文」，
  // 这个顺序才和它一致；纯图补的 `[图片]` 也才会落在图片**下面**当图注，可搜可引用。
  for (const img of images) {
    const attachment = img?.attachment;
    if (attachment?.attachmentId) {
      content.push({ type: 'image', attachment });
      continue;
    }
    if (img?.data !== undefined) {
      throw new Error('图片没有附件引用：先 saveImage 拿 ref 再投（内联 data 会把会话永久打成 TRANSPORT）');
    }
  }
  if (body) content.push({ type: 'text', text: body });
  if (!content.length) content.push({ type: 'text', text: '' });
  return {
    id: randomUUID(),
    role: 'user',
    content,
    // `see-now` = 插件自己的叫醒 / 提词；`user` = 用户在浮窗亲手打的字（2026-11-26）
    source: kind === 'user' ? { kind: 'user' } : { kind: 'see-now' },
  };
}

/**
 * **我们代用户投进会话的消息 id**（`relay-user-ids.json`）。
 *
 * 为什么需要：浮窗消息现在以 `source.kind:"user"` 投递 —— 主窗才会显示成用户的
 * 气泡、引用才会按 Markdown 渲染。但镜子（`mirror.js`）只认「source.kind=user」，
 * 不拦就会把浮窗刚发的话再镜像回浮窗（一条变两条）。id 是我们自己生成的，
 * 记下来给 mirror 查；落盘是为了重启后回填也不重复。
 */
const RELAY_ID_FILE = 'relay-user-ids.json';
const RELAY_ID_MAX = 200;
const relayIdCaches = new Map();

function relayIdsPath(env = process.env) {
  return join(chatDir(env), RELAY_ID_FILE);
}

function relayIdsSet(env = process.env) {
  const path = relayIdsPath(env);
  let set = relayIdCaches.get(path);
  if (set) return set;
  try { set = new Set(JSON.parse(readFileSync(path, 'utf8')).map(String)); }
  catch { set = new Set(); }
  relayIdCaches.set(path, set);
  return set;
}

/** 这条 id 是不是浮窗 relay 代用户投的（mirror 用它跳过回灌）。 */
export function isRelayInjectedId(id, env = process.env) {
  const key = String(id ?? '');
  if (!key) return false;
  return relayIdsSet(env).has(key);
}

/** 记下一条 relay 代用户投的消息 id（只留最近 200 条）。 */
export function markRelayInjectedId(id, env = process.env) {
  const key = String(id ?? '');
  if (!key) return;
  const set = relayIdsSet(env);
  set.add(key);
  while (set.size > RELAY_ID_MAX) set.delete(set.values().next().value);
  try {
    mkdirSync(chatDir(env), { recursive: true });
    writeFileSync(relayIdsPath(env), JSON.stringify([...set]), 'utf8');
  } catch { /* 记不住最多重启后回填多一条，不能挡住投递 */ }
}

/**
 * 起钟。返回 dispose；`unref()` 保证它不阻止宿主退出。
 *
 * @param {{everyMs?:number, tick:()=>(void|Promise<void>), immediate?:boolean}} opts
 */
export function startTicker({ everyMs = 2000, tick, immediate = true, onError = null } = {}) {
  let disposed = false;
  let running = false;

  const guard = async () => {
    if (disposed || running) return;   // 上一轮还没跑完就别叠上去
    running = true;
    try {
      await tick();
    } catch (e) {
      /**
       * 钟自己出问题不该把宿主带崩 —— 但**也不能静默**：打包后的 Desktop 里
       * `ctx.logger` 看不见，一次每拍都抛的异常（比如某个 await 里的宿主调用炸了）
       * 表现就是"循环活着但什么都不做"，查起来毫无线索（2026-11-10 踩过）。
       */
      try { onError?.(e); } catch { /* 上报失败就算了 */ }
    } finally {
      running = false;
    }
  };

  const timer = setInterval(guard, everyMs);
  timer.unref?.();
  if (immediate) void guard();

  return {
    dispose() {
      disposed = true;
      clearInterval(timer);
    },
  };
}

/**
 * 用户自己打的字该走哪条投递路径：`steer` 还是 `followup`。
 *
 * **`steer` 只在会话真的在跑回合时才是"插话"**。打在空闲会话上时，宿主会为这条
 * steer 起一个空回合、随即 `blocked` —— 话到不了模型，可 `agent.steer()` 并不抛，
 * `wakeSession()` 照样回 `ok:true`，于是窗口显示「已送达」、`relay.log` 写 `ok`，
 * 用户那边一点反应都没有（2026-11-08 实报的「已阻止」：窗绑 9a9ea198、当时在跑的
 * 是 f990629d，判据是会话日志里 turn/start → 撤销 → turn/end blocked，中间没有 step）。
 *
 * 所以判据只认「有正在跑的回合」：在跑就 steer（下一步插进去），
 * 不在跑 / 状态未知就 followup（正常起一轮；万一其实在忙，最多排到这一轮之后）。
 */
export function deliveryMode({ running } = {}) {
  return running === true ? 'steer' : 'followup';
}

/**
 * 把"叫醒"包起来：叫不醒就返回原因，**绝不抛**（不然又被 ticker 的 catch 吞掉）。
 *
 * 叫醒的写法是宿主定的（DSH 内置 schedule 插件就是范本）：
 *   1. `sessionController.resolveAgent(sessionId)` → `{ agent }`
 *   2. `agent.followup(message)` 排队下一轮并唤醒驱动器
 *   3. `sessions.flush(agent.session)` 确认真的落进会话（followup 只进收件箱）
 */
export async function wakeSession(ctx, { sessionId, text, steer = false, sourceKind = 'see-now', images = [] } = {}) {
  const sc = controllerOf(ctx);
  if (!sc?.resolveAgent) return { ok: false, reason: 'no-session-controller' };
  if (!sessionId) return { ok: false, reason: 'no-session-id' };

  // followup / steer 一旦开始调用，就可能已经入队（比如 wakeDriver 在 splice 之后抛错）。
  // 这之后才发生的异常不能当「确定没投出去」——外层 catch-all 按此标 `queued:true`，
  // 让回执落 unknown（待核），宁可等对账也不重投双发。
  let enqueueStarted = false;
  try {
    const resolved = await sc.resolveAgent(sessionId);
    if (!resolved || resolved.error || !resolved.agent) {
      const reason = resolved?.error?.message ?? resolved?.error ?? 'resolve-failed';
      return { ok: false, reason: String(reason).slice(0, 160) };
    }
    // `steer` = 下一**步**就交给模型（回合还在跑时等于插话，不排队）；
    // `followup` = 下一**回合**（模型正忙时排在后面）。窗口里的用户消息**不是永远走 steer**：
    // 只有会话真在跑回合时才能插话，判据见 `deliveryMode()`。
    const agent = resolved.agent;
    const msg = followupMessage(text, { kind: sourceKind, images });
    // 投之前就记：事件可能比 await 更早到达 mirror
    if (sourceKind === 'user') markRelayInjectedId(msg.id);
    let via = 'followup';
    if (steer && typeof agent.steer === 'function') {
      enqueueStarted = true;
      agent.steer(msg);
      via = 'steer';
    } else {
      enqueueStarted = true;
      agent.followup(msg);
    }
    let flushed = null;
    try {
      const sessions = serviceOf(ctx, 'sessions');
      if (sessions?.flush && agent.session) flushed = await sessions.flush(agent.session);
    } catch { flushed = false; }
    /**
     * **flush 失败 = 消息已经在收件箱里了，但可能没落盘**（2026-12-13 核过宿主源码）：
     * `agent.followup(msg)` → `send(msg,'next-turn',true)` → `inbox.splice(...)` + `wakeDriver()`，
     * 它压根不经过 `sessions.flush()`；`flush` 只是把 `session/flush` 发给监听者、等它们落盘
     * （`dsh-session-store` 的 `flush()`）。
     *
     * 所以这里返回 `ok:false` 是给调用方"别当成功"的信号，但必须带 `queued:true` ——
     * **重发就是双发**：消息已经排进下一轮，只是不确定写没写进盘。以前 `wakeWithRetry`
     * 拿 `ok:false` 就当没投出去、换个新 id 重来，用户会收到两遍。
     */
    if (flushed === false) {
      return { ok: false, reason: 'flush-failed', via, flushed: false, queued: true, messageId: msg.id };
    }
    return { ok: true, via, flushed, messageId: msg.id };
  } catch (e) {
    const reason = String(e?.message ?? e).slice(0, 160);
    // 已开始调用 followup/steer 之后才抛：拿不准是否已入队 → 保守记 unknown（queued）
    return enqueueStarted ? { ok: false, reason, queued: true } : { ok: false, reason };
  }
}

/**
 * 叫醒失败要**看得见**：重试一次；还失败就写一条进悬浮窗。
 *
 * 以前这里是 `void wakeSession(...)`，返回 `{ok:false}` 也没人看 ——
 * 用户看到的现象就是"突然不理我了"（陪看那边实报过）。
 */
export async function wakeWithRetry({ ctx, sessionId, text, note = () => {}, appendMeta = null, steer = false, sourceKind = 'see-now', images = [] }) {
  let r = null;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try { r = await wakeSession(ctx, { sessionId, text, steer, sourceKind, images }); } catch (e) { r = { ok: false, reason: String(e?.message ?? e) }; }
    if (r?.ok) return r;
    /**
     * **已经进了收件箱的不许重发**（`queued:true`，目前只有 flush-failed 这一种）：
     * 消息排在下一轮了，只是不确定落盘；换个新 id 再发一次，用户会收到两遍。
     * 没进收件箱的失败（解析不到会话 / 控制器缺失 / 抛在 followup 之前）才值得重试。
     */
    if (r?.queued) return r;
    if (attempt === 0) await new Promise((res) => setTimeout(res, 800));
  }
  const reason = String(r?.reason ?? 'unknown').slice(0, 120);
  try { appendMeta?.(`[看屏幕] 叫醒失败：${reason}`); } catch { /* 写不进流也要留日志 */ }
  note(`wake failed: ${reason}`);
  return r ?? { ok: false, reason: 'unreachable' };
}

/**
 * 拿"投递结果"和"超时信号"赛跑：**超时只影响这一次等多久，不取消底层投递**。
 *
 * 为什么要单独一个函数：`Promise.race()` 输掉的那个 Promise 照样会跑完，只是没人接它的结果。
 * 于是 `wake()` 超时返回 false 之后，底层 `wakeWithRetry()` 可能稍后**投递成功** ——
 * 上面那行日志（"那条消息可能稍后仍会送达"）就是在说这件事，但调用方拿不到它。
 *
 * 这里把迟到的结果接住，按原样回调一次（`onLate`）。它只在**超时之后**才触发：
 * 准时落定的那次调用已经拿到 `settled` 了，不需要第二份回执。
 *
 * @param {Promise<any>} promise 底层投递（`{r}` 形状由调用方决定）
 * @param {Promise<any>} timeout 超时信号（`{timeout:true}`）
 * @param {(value:any)=>void} onLate 迟到结果，**最多一次**
 */
export async function raceWake(promise, timeout, onLate = () => {}) {
  let timedOut = false;
  let lateHandled = false;
  let settled = null;
  const notifyLate = (value) => {
    if (!timedOut || lateHandled) return;
    lateHandled = true;
    try { onLate(value); } catch { /* 迟到回执失败不影响投递结果 */ }
  };
  const work = Promise.resolve(promise).then(
    (value) => { settled = { value }; notifyLate(value); return value; },
    (error) => { settled = { error }; notifyLate({ error }); return { error }; },
  );
  const result = await Promise.race([work, timeout]);
  if (result?.timeout) {
    timedOut = true;
    // 极窄的窗口：赛跑判超时的同一拍里底层刚好落定，这里补一次
    if (settled) notifyLate(settled.value ?? { error: settled.error });
  }
  return result;
}
