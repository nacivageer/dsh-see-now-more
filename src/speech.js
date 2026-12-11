/**
 * speech.js — 声音**事件总线**：核心只发事件，永不发声。照搬 `dsh-watch-together/src/speech-bus.js`。
 *
 * 只回答三个问题：谁在听（`onSpeech`）、有没有人真会出声（`speechSubscribers`）、
 * 发生了什么事（`emitSpeech`）。里面没有一行引擎代码 —— SAPI、edge-tts、ffplay
 * 都属于某个平台上的某种实现，不该长在核心身上。
 *
 * 状态有四种：
 *
 *   `scheduled`  只是清单（这句打算在 at 念），不是"现在念"
 *   `due`        核心发出：**该念了**
 *   `spoken`     适配器发出：**声音真的出来了**（开始播放的那一瞬）
 *   `skipped`    适配器发出：**这一句不念了**（排队太久、追不上画面）
 *
 * 为什么要有 `spoken`：`due` 到"出声"之间还隔着一整套合成 —— edge-tts 一次网络往返
 * 加 ffplay 启动，短句也要 0.6~2 秒。展示层若认 `due` 就把字摆出来，用户看到的是
 * "字先到、声音后到"。**该挪的是字，不是声音**（声音一挪就离画面远去），所以展示层等 `spoken`。
 */

/**
 * 念之前把 Markdown 抹掉（2026-11-20 用户实报：`**加粗**` 会被念成"星号星号…星号星号"）。
 *
 * 只删"读出来是噪音"的标记，不动正文：代码块整段换成一句提示（念代码毫无意义），
 * 行内 code 去掉反引号，链接只留文字，标题/列表去掉前缀符号。
 */
export function stripForSpeech(text) {
  let t = String(text ?? '');
  t = t.replace(/```[\s\S]*?```/g, '（这里有一段代码）');
  t = t.replace(/`([^`]+)`/g, '$1');
  t = t.replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1');
  // **表演提示不念**（2026-11-20 用户定）：`呃啊！（发抖）太吓人了！` 里的「（发抖）」
  // 是给语气的，念出来就成了正文。判据三条同时满足才当提示：
  //   ① 括号里 ≤8 个字符；② 不含数字 / 拉丁字母 / 句内标点；
  //   ③ **贴着句子边界**（前面是开头或 ！？。，…；、空白，或者后面是结尾 / 这类标点）。
  // ③ 是为了不动真内容：`看这个（第二阶段）的弱点` 前后都是字，不会被误删。
  t = t.replace(/(^|[\s！？。，…；、])[（(]([^（）()]{1,8})[）)]/g, (m, pre, inner) => (
    /[\dA-Za-z，。、！？；：…,.!?;:]/.test(inner) || inner.includes('代码')
      ? m
      : pre
  ));
  // **加粗** 保留在文本里：气泡按 Markdown 渲染；语音侧由各适配器在合成前剥掉
  // （2026-11-20 定：加粗只负责排版，不做重读）。下划线式粗体统一折成 ** 形式，
  // 省得每种适配器各认一套。
  t = t.replace(/__([^_]+)__/g, '**$1**');
  t = t.replace(/~~([^~]+)~~/g, '$1');
  t = t.replace(/^\s{0,3}#{1,6}\s*/gm, '');
  t = t.replace(/^\s{0,3}[-*+]\s+/gm, '');
  t = t.replace(/^\s{0,3}>\s?/gm, '');
  // **表格整行丢掉**（2026-12-12 实报）：`| 入口 | speakAssistantReply |` 会被念成
  // 「入口 speakAssistantReply」—— 单元格拼起来没有句子结构，听见只是噪音。
  // 光把 `|` 换成空格不够，那只是把竖线变没了、字还全在。只剩表格的回复会变成空串，
  // 调用方据此不出声（比念一串词好）。
  t = t.replace(/^\s*\|.*\|\s*$/gm, '');
  t = t.replace(/\|/g, ' ');
  t = t.replace(/\n{3,}/g, '\n\n');
  return t.trim();
}

/**
 * 把带 `**…**` 的文本切成 [{text, strong}] 片段。
 * 2026-11-20 起语音不再跟加粗走，内置适配器都不再用它；保留导出只为旧调用方/测试兼容。
 */
export function splitEmphasis(text) {
  const src = String(text ?? '');
  const out = [];
  const re = /\*\*(.+?)\*\*/g;
  let last = 0;
  let m;
  while ((m = re.exec(src)) !== null) {
    if (m.index > last) out.push({ text: src.slice(last, m.index), strong: false });
    out.push({ text: m[1], strong: true });
    last = m.index + m[0].length;
  }
  if (last < src.length) out.push({ text: src.slice(last), strong: false });
  return out.filter((seg) => seg.text.trim());
}

/** 只认这四种；写错了按 `due` 处理（容错方向要护住"会念"） */
function normalizeState(s) {
  if (s === 'scheduled') return 'scheduled';
  if (s === 'spoken') return 'spoken';
  if (s === 'skipped') return 'skipped';
  return 'due';
}

/**
 * 订阅者。`voice: true` = **会真的出声**（音频适配器）；`voice: false` = 只是看（日志）。
 *
 * 这个区分很要紧：靠"有没有会出声的订阅者"决定要不要等 `spoken` 再写字。
 * 只做展示的订阅者不该替声音做这个决定。
 *
 * @type {Map<(e:object)=>void, {voice:boolean}>}
 */
const subscribers = new Map();
let lastEvent = null;
let seq = 0;

/**
 * 订阅"某句话该念了"。返回**退订函数**（不是 index，避免调用方自己记编号）。
 *
 * @param {(event:{seq:number,at:number|null,text:string,state:string,origin?:string}) => void} handler
 * @returns {() => boolean} 退订；返回是否真的摘掉了
 */
export function onSpeech(handler, { voice = true } = {}) {
  if (typeof handler !== 'function') throw new TypeError('onSpeech(handler) needs a function');
  subscribers.set(handler, { voice: Boolean(voice) });
  return () => subscribers.delete(handler);
}

/** **会出声的**订阅者数量。决定"要不要等声音真的出来再写字"。 */
export function speechSubscribers() {
  let n = 0;
  for (const s of subscribers.values()) if (s.voice) n += 1;
  return n;
}

/** 最近发出的一条事件（排查"它到底发没发"用，不参与逻辑） */
export function lastSpeech() {
  return lastEvent;
}

/**
 * 广播一条。**没有订阅者时是空操作**（返回 0），这是零依赖路径的保证。
 *
 * 单个订阅者抛异常不会影响其他人，也不会打断看屏幕 —— 声音挂掉不该让画面跟着停。
 *
 * @returns {number} 实际送达的订阅者数量
 */
export function emitSpeech(event) {
  if (subscribers.size === 0) return 0;
  seq += 1;
  const payload = Object.freeze({
    seq,
    at: Number.isFinite(event?.at) ? Number(event.at) : null,
    text: stripForSpeech(event?.text),
    state: normalizeState(event?.state),
    // `origin: 'chat'` = 这条已经被写进聊天流了，展示层不要再写一遍
    ...(event?.origin ? { origin: String(event.origin) } : {}),
  });
  lastEvent = { ...payload, emittedAt: Date.now() };
  let delivered = 0;
  for (const fn of [...subscribers.keys()]) {
    try { fn(payload); delivered += 1; } catch { /* 订阅者自己的事 */ }
  }
  return delivered;
}

/**
 * 「声音真的出来了」—— **由声音适配器**在开始播放的那一瞬发。
 *
 * 必须比播放**略早或同时**，不能晚：展示层收到就写盘，所以上报点选"开始播放之前"，
 * 而不是"播完"。发不出去也无所谓：展示层有兜底，字不会因为适配器没上报就消失。
 */
export function emitSpoken(event) {
  return emitSpeech({ ...event, state: 'spoken' });
}

/** 仅测试/卸载用：清空订阅者与最近事件，避免用例之间互相污染 */
export function __resetSpeech() {
  subscribers.clear();
  lastEvent = null;
  seq = 0;
}
