/**
 * command.js — `/seenowmore` 斜杠命令：用 `/` 直接把悬浮窗叫出来。
 *
 * ## 为什么要有它
 *
 * 这个插件原来只有工具，没有命令。想"看一眼屏幕"必须在主窗里跟模型说一句
 * "你用 see_now 看一下",等它反应过来再调 —— 而宿主里 `/` 菜单是**零成本**的直达通道。
 * 命令是宿主侧执行的一段代码，不等模型：
 *   1. 开窗（`openWindow`，幂等）
 *   2. 起采集（等价于工具的 `action:"start"`）
 *   3. 起常驻循环（`ensureLoop`；会话归属见下）
 *   4. 用 `steer` 投一句话告诉模型「眼睛已经开了」
 *
 * 全程不提交用户消息、不消耗一轮模型。
 *
 * ## 名字为什么是 `seenowmore` 而不是上游的 `seenow`
 *
 * 本仓是 `dsh-see-now-more`，和上游 `dsh-see-now` 可能装在同一台机器上；命令名撞车
 * 会让 `/` 菜单里只剩一个（后注册的覆盖先注册的）。带 `more` 后缀，两个包可以共存。
 *
 * ## 和上游的两处差异
 *
 * - **`off` 不关窗**：本仓的窗是聊天窗，`stop` 之后 `relayTick` 仍独立接管窗里的输入
 *   （`src/index.js` 的 700ms 定时器），不存在上游 #76 那种「窗还开着但没人消费」。
 *   所以 `off` = 关屏幕读取总开关 + 停循环 + 停采集，窗留着聊天。
 * - **会话归属以窗的绑定优先**：本仓的循环跟悬浮窗的绑定走（`boundSessionNow()`），
 *   命令把发起会话作为 fallback 传进去，不偷偷改用户的窗绑定。
 *
 * @module src/command.js
 */

import { serviceOf } from './timer.js';

/** 命令名。宿主只接受 `/^[a-z][a-z0-9_-]*$/`（`parseCommand` 的正则），中文进不了名字。 */
export const COMMAND_NAME = 'seenowmore';

/** 一句话说明（显示在 `/` 菜单里）。 */
export const COMMAND_DESCRIPTION = '打开看屏幕悬浮窗，开始实时看你的屏幕（/seenowmore off 关掉并禁止采集）';

/** 用法（错误时回给用户）。 */
export const COMMAND_USAGE = `用法：/${COMMAND_NAME} [on|off|status|show|hide]`;

/** 打开后投给模型的那句话。 */
export const START_NOTE = '[看屏幕] 用户用 `/seenowmore` 把悬浮窗打开了，采集已经开始跑。\n'
  + '**不要再调 `see_now({action:"watch"})`** —— 那会重新等一张图、还会把循环重置。\n'
  + '从现在起每个新画面会叫醒你一次：调 `see_now({action:"peek"})` 拿图，\n'
  + '然后按需要 `say`（普通回复用户在窗口里看不到，也不会被念）。\n'
  + '用户关窗 = 不看了，循环会自己停。';

/** 关闭后投给模型的那句话。 */
export const STOP_NOTE = '[看屏幕] 用户用 `/seenowmore off` 关掉了屏幕读取总开关：\n'
  + '采集停了、循环停了，`watch` / `start` / `peek` 现在一律会被拒。\n'
  + '不要再调 `see_now`，也不要再 `say`（他看不到）。只回一句短的就行。\n'
  + '想接着看得等他自己打开（`/seenowmore on` 或设置页那一格）—— 你打不开。';

/** 把宿主给的 agent 折成会话 id（`Session.header.id`，老版本是 `Session.id`）。 */
export function sessionOfAgent(agent) {
  return agent?.session?.header?.id ?? agent?.session?.id ?? agent?.id ?? null;
}

/**
 * 构造命令定义（纯对象，方便单测直接调 `handler`）。
 *
 * @param {object} deps - 全部由 `index.js` 注进来，命令自己不去碰 runner/window 的单例。
 * @param {(m:string)=>void} [deps.log]
 * @param {(o?:object)=>Promise<{ok:boolean, reason?:string, already?:boolean}>} [deps.openWindow]
 * @param {(hidden:boolean)=>void} [deps.setWindowHidden]
 * @param {()=>Promise<object>} [deps.startCapture]
 * @param {(owner:string|null)=>object} [deps.ensureLoop]
 * @param {(next:boolean)=>{enabled:boolean, saved?:boolean}} [deps.setScreenEnabled]
 * @param {(sessionId:string|null, text:string)=>Promise<{ok:boolean, reason?:string}>} [deps.notifyAgent]
 * @param {()=>string} [deps.statusText]
 */
export function createSeenowCommand(deps = {}) {
  const log = deps.log ?? (() => {});

  async function on(invocation) {
    const owner = sessionOfAgent(invocation?.agent);
    let gate = null;
    try { gate = deps.setScreenEnabled?.(true) ?? null; } catch (e) { log(`总开关没能打开：${e?.message ?? e}`); }

    let win = null;
    try {
      win = await deps.openWindow?.({ log }) ?? null;
    } catch (e) {
      win = { ok: false, reason: String(e?.message ?? e) };
    }
    if (win && win.ok === false && win.reason !== 'disabled') {
      return { kind: 'error', text: `悬浮窗没开起来：${win.reason ?? '原因未知'}` };
    }
    // 窗可能上次被藏了。开命令的语义是"我要看见它"。
    try { deps.setWindowHidden?.(false); } catch { /* 写不进配置也不影响这一次 */ }

    let started = null;
    try {
      started = await deps.startCapture?.() ?? null;
    } catch (e) {
      started = { ok: false, error: String(e?.message ?? e) };
    }
    if (started && started.ok === false) {
      return { kind: 'error', text: `采集没起来：${started.error ?? started.reason ?? '原因未知'}` };
    }

    let loop = null;
    try { loop = deps.ensureLoop?.(owner) ?? null; } catch (e) { log(`/${COMMAND_NAME} 起循环失败：${e?.message ?? e}`); }

    let said = null;
    try {
      said = await deps.notifyAgent?.(owner, START_NOTE) ?? null;
    } catch (e) {
      said = { ok: false, reason: String(e?.message ?? e) };
    }

    const bits = [
      '悬浮窗已打开，开始看屏幕。',
      started?.already ? '（采集本来就在跑）' : '',
      gate?.saved === false ? '⚠️ 总开关没写进配置，这次只在这一进程里生效。' : '',
      loop ? '循环已起。' : '⚠️ 循环没起来（看 `see_now({action:"status"})`）。',
      said?.ok ? '' : `⚠️ 没能叫醒会话（${said?.reason ?? '未知'}）。`,
    ].filter(Boolean);
    return { kind: 'success', text: bits.join('') };
  }

  async function off(invocation) {
    const owner = sessionOfAgent(invocation?.agent);
    let gate = null;
    try { gate = deps.setScreenEnabled?.(false) ?? null; } catch (e) { log(`总开关没能关掉：${e?.message ?? e}`); }

    let said = null;
    try { said = await deps.notifyAgent?.(owner, STOP_NOTE) ?? null; } catch { /* 投不进去不影响关 */ }

    const tail = gate?.saved === false ? '（总开关没写进配置，重启后可能恢复）' : '';
    return {
      kind: 'success',
      text: `屏幕读取已关${tail}；画面停了，听觉按「关窗后」当前档。`
        + (said?.ok ? '' : '（没能叫醒会话）'),
    };
  }

  return {
    name: COMMAND_NAME,
    description: COMMAND_DESCRIPTION,
    input: { hint: '[on|off|status|show|hide]' },
    handler(invocation) {
      const raw = String(invocation?.rawInput ?? '').trim().toLowerCase();
      try {
        if (raw === '' || raw === 'on' || raw === 'watch' || raw === 'start') return on(invocation);
        if (raw === 'off' || raw === 'close' || raw === 'stop') return off(invocation);
        if (raw === 'show') {
          deps.setWindowHidden?.(false);
          return { kind: 'success', text: '已让悬浮窗显示出来。' };
        }
        if (raw === 'hide') {
          deps.setWindowHidden?.(true);
          return { kind: 'success', text: '已把悬浮窗藏起来（采集照常）。' };
        }
        if (raw === 'status') {
          return { kind: 'success', text: deps.statusText?.() ?? '（没有状态可报）' };
        }
        return { kind: 'error', text: COMMAND_USAGE };
      } catch (e) {
        return { kind: 'error', text: `/${COMMAND_NAME} 出错：${String(e?.message ?? e)}` };
      }
    },
  };
}

/**
 * 注册 `/seenowmore`。
 *
 * **拿不到 `commands` 服务就安静地跳过**：这个插件在 headless / 老宿主上也要能加载，
 * 为了一个可选入口让整棵树挂掉是最糟的取舍。返回 `null` 表示"没注册"。
 *
 * @param {object} ctx
 * @param {object} deps - 见 `createSeenowCommand`
 * @returns {(()=>void)|null} dispose
 */
export function registerSeenowCommand(ctx, deps = {}) {
  const commands = serviceOf(ctx, 'commands');
  if (!commands || typeof commands.register !== 'function') return null;
  try {
    const dispose = commands.register(createSeenowCommand(deps));
    return typeof dispose === 'function' ? dispose : () => {};
  } catch {
    return null;
  }
}
