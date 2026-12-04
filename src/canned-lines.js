/**
 * canned-lines.js — 一字不差、天天重复的固定播报台词。
 *
 * 为什么要单列（2026-12-04）：这些句子每天念几十遍，而 TTS 按字数计费，
 * 提前合成进缓存就只买一次；更要紧的是它们**不是同一种说话方式**——
 * 通知和模式播报是「在旁边接一句」，不是交代进度。所以按用途分组、各配语气档。
 *
 * 六类：
 *  - **通知**（`NOTIFY_VARIANTS`）：最高频，一组变体轮换，保证不与上两次重复；
 *  - **进度 / 求助 / 收尾**（`ANNOUNCE`）：由 agent 在合适的时机主动发（`action:"announce"`），
 *    插件不猜时间、不猜关键词；
 *  - **超长提示**：信息性，固定；
 *  - **四档模式播报**：信息性，固定；
 *  - **设置卡预设**（`PRESET_ANNOUNCE`）：改的是视觉循环与读字，界面没有可见变化，所以每次都说；
 *    没在采集时再补一句「预设不会自己开视觉」；
 *  - **重启前后**（`RESTART_NOTICE_VARIANTS` / `RESTART_BACK_VARIANTS` / `RESTART_OBSERVER_START`）：
 *    排上重启的三句轮换；回来时按「这个会话和重启的关系」分 —— 发起者听三句轮换（含
 *    「我继续」），不是自己发起的那一路（窗按钮 / 别的会话排的队）开头一句「嗯？DSH在重启？」、
 *    回来一句「看来重启成功了。」。那两个时刻模型正好不在场（旧宿主已经被杀、新宿主还没跑起来），
 *    只能由插件或窗说。
 *
 * 改文案时同步这里，`test/canned-lines.test.mjs` 会拦漂移。
 */

import { MODE_ANNOUNCE } from './mode-announce.js';

/** 新消息提示：高频句，轮换着说才不像复读。第一条是原来的固定句。 */
export const NOTIFY_VARIANTS = Object.freeze([
  '我发了【新】消息。',
  '有【新】消息，你看一眼。',
  '我把【新】消息放你窗里了。',
  '新消息到了。',
  '这儿有条【新】的，记得看。',
  '刚刚我又发了【新】消息。',
  '我有事找你，看看窗口。',
  '过来看看【新】消息吧。',
]);

/**
 * 只有「离上一条很近」时才说得通的句子（2026-12-04 Geer 指出）：
 * `刚刚我又发了…` 里同时有「刚刚」和「又」，隔了两小时再说就是假的。
 * 间隔超过 `NOTIFY_RECENT_MS` 时这类句子退出候选池。
 */
export const NOTIFY_RECENT_ONLY = Object.freeze(new Set([
  '刚刚我又发了【新】消息。',
]));

/** 「间隔比较短」的判据：上一条与这一条之间不超过这个毫秒数。 */
export const NOTIFY_RECENT_MS = 60_000;

/** 超长消息：信息性，不轮换。 */
export const LONG_HINT_LINE = '我发了很【长】的一条消息，你暂停看看吧。';

/**
 * 排上重启时说的那几句（2026-12-04）。
 *
 * 这一刻模型还在回合里，但说完这句、这一轮结束，窗就会动手杀进程 —— 所以这几句都要短、
 * 要像「我先离开一下 / 我在排队」，不能像交代一篇进度。三句轮换，跨重启不连说同一句
 * （状态落盘，见 `restart-lines.js` 的 `pickRestartNotice`）。
 */
export const RESTART_NOTICE_VARIANTS = Object.freeze([
  '稍等，我把dsh重启一下。',
  '我在排队等着重启了。',
  '窗里已经排上了重启的队。',
]);

/** 兼容旧名：第一句就是原来那句。 */
export const RESTART_NOTICE = RESTART_NOTICE_VARIANTS[0];

/**
 * 重启回来时说的那一句（2026-12-04）：三句轮换。
 *
 * 新宿主收到回执的那一刻说，**跨重启也不连着重复** —— 轮换状态落盘，见 `restart-lines.js`。
 * 三句都是「我还在，接着来」的意思，挑哪句都不改变事实。
 */
export const RESTART_BACK_VARIANTS = Object.freeze([
  '我回来了。',
  '看来重启成功了。',
  '好了，我继续。',
]);

/**
 * 不是自己发起的重启（窗按钮 / 别的会话排的队）**开始那一刻**说的那一句（2026-12-04 用户定）。
 *
 * 这个会话没有叫停任何人、也没人要它继续 —— 说「我让 dsh 重启了」是冒充发起者，
 * 说「我继续」更是假的。只这一句，语气是「咦？」：它确实是被别人按下的。
 * 由窗在杀进程的瞬间播预渲染 wav（`restart-hello.wav`），替代告别句。
 */
export const RESTART_OBSERVER_START = '嗯？DSH在重启？';

/**
 * 窗按钮重启回来的那一句（2026-12-04 补）。
 *
 * 窗按钮的重启**没有发起会话**：没人被叫停，也没人接着做 —— 所以只能是中性句，
 * 不能是「好了，我继续」。三句轮换里只有「我继续」在声称自己接着往下干，
 * 放进这个场景就是假的（用户 2026-12-04 指出：本以为语音跟着绑定会话走，
 * 但绑定会话并不一定是发起重启的那个）。
 */
export const RESTART_BACK_OBSERVER = RESTART_BACK_VARIANTS[1];

/**
 * 设置卡那四档预设（2026-12-04）。
 *
 * 它们改的是「视觉循环怎么跑、要不要读字」—— 节奏、条带 OCR 采样率、读字开关，
 * 界面上没有任何可见变化，所以每次变化都说一句，和模式播报同一类（操作回执，
 * 不是聊天内容）。键与 `window.py` 的 `PRESET_OPTIONS` / 宿主的 `presetOfTuning()` 一致。
 */
export const PRESET_ANNOUNCE = Object.freeze({
  none: '好，预设回到默认了。',
  game: '好，切到游戏模式了。',
  text: '需要读字幕是吧，我会盯紧一点。',
  off: '读字幕关掉了。',
});

/**
 * 采集没在跑时的补句：预设是配置，不会自己开视觉。
 *
 * 2026-12-04 用户指出：光改预设很容易让人以为「进了游戏模式 / 读字幕模式就会开视觉」。
 * 只在没在采集时念 —— 正在看的时候补它就成了废话。
 */
export const PRESET_REMINDER = '现在没在看屏幕，预设不会自己开，要看的时候说一声。';

/**
 * 哪几档要跟「不会开视觉」的提醒：只有游戏 / 读字幕。
 *
 * 这两档听名字像「要开始看 / 读」，视觉没开时最容易被误会成它们会开视觉；
 * 无 / 关读字幕是复位和关掉，没人会那样想，再补就是啰嗦（2026-12-04 用户实听后指出）。
 */
export const PRESET_WANTS_VISION = Object.freeze(new Set(['game', 'text']));

/**
 * 由 agent 主动发的那几句。
 *
 * `kind` → 句子 + 语气档。档位不是随手写的：坏消息和收尾带遗留要慢、要重量（`long`），
 * 用随口接一句的口气说「搞砸了」会像不当回事。
 */
export const ANNOUNCE = Object.freeze({
  progress: '有进展了。',
  blocked: '嗯……有点棘手。',
  help: '待会配合我一下。',
  done: '我做完了，你看看。',
  partial: '任务基本完成，不过还有遗留问题。',
  failed: '抱歉，有些事情搞砸了。',
  ask: '我有些事情拿不准，能跟我细说一下吗？',
});

/** 每个 kind 用哪档嗓子：short = 干练，long = 诚恳，reaction = 随口接一句。 */
export const ANNOUNCE_REGISTER = Object.freeze({
  progress: 'short',
  blocked: 'long',
  help: 'short',
  done: 'short',
  partial: 'long',
  failed: 'long',
  ask: 'long',
});

/** 收尾类：精炼档本来就会念回复，这类要跳过，免得同一件事说两遍。 */
export const RESULT_KINDS = Object.freeze(['done', 'partial', 'failed']);

export const CANNED_LINES = Object.freeze([
  ...NOTIFY_VARIANTS,
  LONG_HINT_LINE,
  ...RESTART_NOTICE_VARIANTS,
  ...RESTART_BACK_VARIANTS,
  RESTART_OBSERVER_START,
  ...Object.values(PRESET_ANNOUNCE),
  PRESET_REMINDER,
  ...Object.values(MODE_ANNOUNCE),
]);

/** `RESTART_NOTICE` / `RESTART_BACK_OBSERVER` 是别名，句子已在上面各出现一次。 */
export const CANNED_ALIASES = Object.freeze([RESTART_NOTICE, RESTART_BACK_OBSERVER]);

/** `action:"announce"` 用：kind → 句子；不认识的 kind 返回 null。 */
export function announceFor(kind) {
  return Object.hasOwn(ANNOUNCE, kind) ? ANNOUNCE[kind] : null;
}

/**
 * 固定句该按哪几档预渲染。
 *
 * 通知与模式播报会出现在两种范围下（精炼用 `short`、其余用 `reaction`）；
 * announce 那几句各只有一个固定档，多渲染一份就是白花钱。
 */
export function registersForCanned(text) {
  const pinned = cannedRegister(text);
  if (pinned) return [pinned];
  const kind = Object.keys(ANNOUNCE).find((k) => ANNOUNCE[k] === text);
  return kind ? [ANNOUNCE_REGISTER[kind]] : ['short', 'reaction'];
}

/**
 * 限定随机：从一组句子里挑一句，保证**不与最近 `avoidLast` 次重复**。
 *
 * @param {string[]} items 候选句（至少 `avoidLast + 2` 条）
 * @param {{avoidLast?: number, rng?: () => number}} [o]
 * @returns {() => string}
 */
export function createRotator(items, { avoidLast = 2, rng = Math.random } = {}) {
  const pool = [...items];
  if (pool.length < avoidLast + 2) {
    throw new Error(`候选句不够：${pool.length} 条，至少要 ${avoidLast + 2} 条（avoidLast=${avoidLast}）`);
  }
  if (new Set(pool).size !== pool.length) throw new Error('候选句有重复，重复句等于白花一次合成费');
  const recent = [];
  return function pick(pool = items) {
    const candidates = pool.filter((line) => !recent.includes(line));
    const at = Math.min(candidates.length - 1, Math.floor(rng() * candidates.length));
    const chosen = candidates[Math.max(0, at)];
    recent.push(chosen);
    while (recent.length > avoidLast) recent.shift();
    return chosen;
  };
}

const pickNotify = createRotator(NOTIFY_VARIANTS);
let lastNotifyAt = 0;

/**
 * 这一轮该念哪句新消息提示。
 *
 * 间隔近（≤ `NOTIFY_RECENT_MS`）时全部候选都可选；隔得久就只剩不带「刚刚 / 又」的句子。
 * @param {number} [now] 测试注入用
 */
export function notifyLine(now = Date.now()) {
  const gap = lastNotifyAt ? now - lastNotifyAt : Infinity;
  lastNotifyAt = now;
  const pool = gap <= NOTIFY_RECENT_MS
    ? [...NOTIFY_VARIANTS]
    : NOTIFY_VARIANTS.filter((line) => !NOTIFY_RECENT_ONLY.has(line));
  return pickNotify(pool);
}

/** `【…】` / `〔…〕` 是重读标记，比对前先剥掉（合成时也会剥，两边要一致）。 */
function norm(text) {
  return String(text ?? '').replace(/[〔【]([^〕】]*)[〕】]/g, '$1').trim();
}

/** 比档位时连句末标点一起忽略：同一个句子里带不带「。」不该改变谁念。 */
const bare = (text) => norm(text).replace(/[。！？…!?.]+$/, '');

const MODE_LINES = new Set(Object.values(MODE_ANNOUNCE).map(bare));

/** 钉干练档的固定句：事实回执（模式播报、预设、重启前后）。 */
const PINNED_SHORT = new Set([
  ...MODE_LINES,
  ...[...RESTART_NOTICE_VARIANTS, ...RESTART_BACK_VARIANTS, RESTART_OBSERVER_START].map(bare),
  ...[...Object.values(PRESET_ANNOUNCE), PRESET_REMINDER].map(bare),
]);

/**
 * 固定句**钉死**的档位（`null` = 没钉，按朗读范围和字数走）。
 *
 * 模式播报、预设与重启前后都钉干练档（2026-12-04 实听）：它们报的是「你刚切到哪一档」
 * 「我回来了」这种事实，反应档那句「语气松、别端着」的指令会让它念得发飘、发轻；
 * 重启那句还容易被念成「在旁边接一句」的随口感，像没把重启当回事。
 */
export function cannedRegister(text) {
  if (PINNED_SHORT.has(bare(text))) return 'short';
  return null;
}

const CANNED_SET = new Set([...CANNED_LINES, ...Object.values(ANNOUNCE)].map(norm));

/** 这句话是不是固定播报（决定用哪把嗓子念）。 */
export function isCannedLine(text) {
  return CANNED_SET.has(norm(text));
}
