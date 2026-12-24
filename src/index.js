/**
 * index.js — 插件入口。只做三件事：注册工具、路由 action、把图交成附件。
 *
 * **唯一的取图方式是 `watch`**：它阻塞到「攒够一张」或超时，然后把图作为**工具返回值**
 * 交给宿主。不要用 `sessionController.prompt` 往会话里推 —— 那样模型看到图又去调工具、
 * 自己唤醒自己，停不下来（0.0.1 就是死在这儿）。
 */

import { createRunner, SCENE_OPTS, PACES, DEFAULT_PACE, DEFAULT_QUALITY } from './runner.js';
import { resolveFfmpeg } from './binaries.js';
import { parseRegion } from './layout.js';
import { seeNowToolSpec, TOOL_TIMEOUT_MS, DEFAULT_BLOCK_SEC, TOOL_NAME, ACTION_VALUES } from './tool-spec.js';
import { registerSeeNowSkill } from './see-now-skill.js';
import { interjectNote, relayInstruction, relaySendText, splitImageMarkdown, noteInterjected, replyReminder, clearInterjected } from './interject.js';
import { appendSpoken, appendChat, appendNotice, lastSaidNote, lastSaidText, chatDir, chatWatcherShared,
         chatWaiterCount, deliveryOutcome, isFloatUserEntry, markDelivered, pendingStartupEntries, relaySeenHas, markRelaySeen } from './chat.js';
import { createTitleSync } from './titles.js';
import { createSessionMirror, pushAssistantText } from './mirror.js';
import { ensureConfiguredVoice, detachAdapters, attachedAdapters,
         configuredVoiceSource, hostVoiceStatus, lastVoiceError, lastVoiceErrorSpec,
         provideHostVoice } from './voice.js';
import { HOST_VOICE_SPEC } from './host-tts.js';
import { ensureRestartBye, restartByeLine } from './restart-bye.js';
import { ensureRestartHello } from './restart-hello.js';
import { readDshVersion, noteUpgrade, markNotified, upgradeNoticeText, dshVersionLine } from './upgrade-watch.js';
import { speechSubscribers, onSpeech, emitSpeech } from './speech.js';
import { condenseForSpeech } from './condense.js';
import { modeAnnounceText, shouldAnnounceMode } from './mode-announce.js';
import { ANNOUNCE_REGISTER, LONG_HINT_LINE, PRESET_ANNOUNCE, PRESET_REMINDER, PRESET_WANTS_VISION, RESULT_KINDS, RESTART_BACK_OBSERVER, announceFor, notifyLine } from './canned-lines.js';
import { isRestartReceiptEvent, pickRestartBack, pickRestartNotice } from './restart-lines.js';
import { describeAcoustic, describeCoverage, describeEvents, markSpeaking, soundText, findListenPython } from './listen.js';
import { startLoop, HANGUP_NOTE, turnIsRunning } from './loop.js';
import { shouldAdoptBinding } from './binding.js';
import { sessionExists } from './focused-session.js';
import { wakeWithRetry, wakeSession, deliveryMode } from './timer.js';
import { readTuning, tuningPath, writeTuning, writeBoundSession, WRITABLE_KEYS } from './tuning.js';
import { capabilityLine } from './capability.js';
import { shouldIdleStop } from './idle.js';
import { isHumanMessage } from './human.js';
import { windowAlive, windowHidden, setWindowHidden, windowReport, windowLine, openWindow } from './window.js';
import { registerOpenWindowRoute } from './open-window.js';
import { registerSettingsRoute } from './settings-api.mjs';
import { registerSeenowCommand, COMMAND_NAME } from './command.js';
import { writeHostInfo, finishRestart, queueRestart, readRestartState, restartAlreadyText, restartLine, restartWakeText } from './host-info.js';
import { pickRegion, loadRegion, clearRegion, regionText, saveTextRegion, clearTextRegion } from './region.js';
import { pointAndWait, pointerEnabled } from './pointer.js';
import { captureCrop, validateCropRegion } from './crop.js';
import { loadBloodbar, saveBloodbar, clearBloodbar, bloodbarText, bloodbarLine } from './bloodbar.js';
import { textStatusLine } from './text-band.js';
import { tierCurveNote } from './tiers.js';
import { createOffloadScheduler, offloadLine } from './offload.js';
import { readBloodbarOnce, readBloodbarWindowOnce } from './bloodbar-capture.js';
import { todayCounts } from './lift/log.js';
import { liftLine, liftGearLine } from './lift/status.js';
import { mkdirSync, readFileSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { basename, dirname, extname, isAbsolute, join } from 'node:path';
import { createRequire } from 'node:module';

/** ESM 里拿到同步 require（`node:sqlite` 只有同步 API，动态 import 是异步的）。 */
const nodeRequire = createRequire(import.meta.url);

/**
 * `source:"file"` 的 path 会原样交给 `ffmpeg -i`。ffmpeg 把 `http:` / `tcp:` / `concat:`
 * 这类前缀当协议 —— 不先拦，模型给一个 URL，它就真的去连。工具说明写的是「本地视频的
 * 绝对路径」，那就只收这个：绝对路径、存在、是普通文件。
 *
 * Windows 上 `\\server\share\…` 也算绝对路径，但光是 stat 它就已经在连网络了，所以
 * 两个分隔符开头的一律不收（`\\?\`、`\\.\` 这类设备路径也在里面），而且要在 stat 之前判。
 *
 * @returns {string|null} 错误说明；没问题返回 null
 */
function filePathError(path) {
  if (typeof path !== 'string' || !path) return 'source:"file" 要带 path（本机视频文件的绝对路径）。';
  const shown = path.slice(0, 200);
  if (!isAbsolute(path) || (process.platform === 'win32' && /^[\\/]{2}/.test(path))) {
    return `path 要是本机视频文件的绝对路径，现在是「${shown}」。`;
  }
  // stat 失败（不存在 / 没权限 / …）和「存在但不是普通文件」分开说，前者带上错误码
  let st;
  try { st = statSync(path); } catch (e) {
    return `path 不存在或无法访问（${e?.code ?? 'stat 失败'}）：「${shown}」。`;
  }
  if (!st.isFile()) return `path 指向的不是普通文件（比如是个目录）：「${shown}」。`;
  return null;
}

/**
 * 从工具参数构造 source 描述。`watch` 和 `start` 两个入口共用。
 *
 * `region` 是 `source:"screen"` 的**修饰参数**，不是独立 kind：
 *   - 它同时把 engine 钉死在 `gdigrab` —— `ddagrab` 是 filter source，没有
 *     `-offset_x`/`-video_size`，带 region 给它会把偏移**静默丢掉**（抓到整屏，
 *     用户和模型都以为生效了，这是最坏的一种失败）；
 *   - 格式不对时**明确返回错误**，同样不静默退化成全屏。
 *
 * `source:"file"` 的 path 由 `filePathError` 把关，不合格同样明确报错。
 *
 * @returns {{src: object|null, error?: string, reason?: string}}
 *   `reason` 只有 path 不合格时才带（`bad-path`）；region 的错误不带，调用方按 `bad-region` 报。
 */
function srcOf(args) {
  const KINDS = ['screen', 'obs', 'camera', 'file', 'window'];
  const kind = args.source ? String(args.source).toLowerCase() : null;
  if (kind && !KINDS.includes(kind)) {
    return {
      src: null,
      error: `source 只能是 ${KINDS.join(' / ')}，收到「${kind}」。`,
      reason: 'bad-source',
    };
  }
  const src = kind ? { kind } : null;
  if (src && kind === 'window') {
    /**
     * 按窗口抓（WGC）要一个标题子串。**不猜、不给默认值** —— 猜错窗口等于把别人的画面
     * 当成"这个窗口"，比报错难发现得多。
     */
    const title = typeof args.window === 'string' ? args.window.trim() : '';
    if (!title || /^(off|none|clear|screen)$/i.test(title)) {
      return {
        src: null,
        error: 'source:"window" 要配 window:"<窗口标题里的一段>"（不用全名，例如窗口标题里那两个字），'
          + '才知道抓哪个窗口。',
        reason: 'no-window-title',
      };
    }
    src.title = title;
  }
  if (src && kind === 'file') {
    const bad = filePathError(args.path);
    if (bad) return { src: null, error: bad, reason: 'bad-path' };
    src.path = args.path;
    src.realtime = args.realtime === true;
  }
  const rawRegion = args.region;
  if (rawRegion === undefined || rawRegion === null || rawRegion === '') return { src };
  // region 只对"抓屏幕/抓窗口"有意义：文件、摄像头、OBS 没有屏幕坐标可对齐
  if (src && kind !== 'screen' && kind !== 'window') {
    return { src: null, error: `region 只能配 source:"screen" 或 "window"，现在是 "${kind}"。` };
  }
  const region = parseRegion(rawRegion);
  if (!region) {
    return {
      src: null,
      error: `region 格式不对：「${String(rawRegion)}」。要 "x,y,w,h" 四个整数（屏幕物理像素，`
        + '和 desktop_control 的 window rect 同一套坐标），例如 "1593,375,568,1010"。'
        + '\n没有按全屏抓 —— 那会让你以为 region 生效了。',
    };
  }
  const out = src ?? { kind: 'screen' };
  out.region = region;
  // region 的裁剪在采集侧：屏幕源只能走 gdigrab（ddagrab 没有 -offset_x）；
  // 窗口源由 sidecar 按窗口 rect 换算，引擎仍是 WGC。
  if (out.kind === 'screen') out.engine = 'gdigrab';
  return { src: out };
}

/**
 * 测试钩子：只暴露纯函数，不碰宿主状态（和 `client.js` 的 `__test` 一个路数）。
 * `srcOf` 单独导出：`source:"file"` 的路径校验要能不起插件就单测。
 */
export const __test = { srcOf };

export const name = 'dsh-see-now-more';

/**
 * `watch` 最多阻塞多久。
 *
 * **必须比宿主的 timeoutMs 早收工**：工具自己挂得比宿主的死线还久，到点就不是
 * "返回一张图"，而是整条调用被 abort（`signal` 一起 abort，模型看到的是超时错误）。
 * 留 40 秒给建图/交附件/模型想一想。
 */
const MAX_BLOCK_SEC = Math.max(30, Math.floor(TOOL_TIMEOUT_MS / 1000) - 40);

/**
 * 字幕带预设：`preset:"subtitle"` → 固定带 `[0.84, 1.0, 0.10]`（下方 16%、左右各让 10%）。
 *
 * **为什么默认不用 auto**：`band:'auto'` 那条路（低分辨率找文字行 → 只裁命中的帧）
 * 实测不够用。《影之刃零》最终预告 32 帧（1 帧/6 秒）对 OCR 真值的成绩：
 * 精确率 **0.44**、召回率 **0.78** —— 它认字认得出，但把角色/纹理也认成字，
 * 一半的"有字幕"判断是假的。加"白色像素占比"门限后更差（0.33）。
 * 所以默认回到固定带；`band:'auto'` 仍可通过参数打开，留给以后换更好的检测器。
 *
 * 走的是 bilibili 那条链的形状，但**那一步不能照搬**：skill 里"有没有字幕"是
 * OCR 自己判的（在已知的底部带里读一遍，读出来才算有），不是像素启发式。
 * 插件里没有 OCR 引擎，用边沿密度去近似就是上面那个 0.44。
 *
 * 采集仍按 `ultra`（1596 长边）—— 字幕是"字"，清晰度不能省；省下来的是面积。
 * 上限 4 条一张：再多名目上"更多字幕"，实际是把更早的话挤下去，模型反而读错位。
 */
const SUBTITLE_BAND = Object.freeze([0.84, 1.0, 0.10]);
const SUBTITLE_MAX_FRAMES = 4;

/** 版本号：从 package.json 读，只为日志里能分清"跑的是哪一版"。读不到就 `?`。 */
const VERSION = (() => {
  try { return JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version; } catch { return '?'; }
})();

/**
 * 运行中的 DSH 版本与「变了还没告诉谁」（2026-12-13，`upgrade-watch.js`）。
 *
 * 读不到就是 `?`；`pendingUpgrade` 只在「版本变了、但启动时没绑定会话 / 投递失败」时挂着，
 * 下一次 `status` 带一句就清掉 —— 提醒只发一次。
 */
let dshVersion = '?';
let pendingUpgrade = null;

// 三个都在 inject 里声明：cordis 的属性访问只沿 fiber 父链找**已注册**的服务，
// 不声明时 `ctx.attachments` 是 undefined，而且 `?.` 挡不住（get 陷阱直接 throw）。
export const inject = ['tools', 'attachments', 'sessionController'];

/** 可选服务：优先 `ctx.get()`，老宿主退回属性访问且包 try。 */
function serviceOf(ctx, key) {
  try {
    if (typeof ctx?.get === 'function') {
      const v = ctx.get(key);
      if (v) return v;
    }
  } catch { /* 没声明 inject 时 get 陷阱会 throw */ }
  try { return ctx?.[key] ?? null; } catch { return null; }
}

/**
 * 把返回值洗成**无损 JSON**。宿主会校验 `JSON.parse(JSON.stringify(v))` 与原值等价，
 * 只要对象里有 `undefined`（哪怕只是某个可选字段没赋值）就判
 * `tool returned invalid output: value is not lossless JSON`，整条调用作废。
 */
function toLosslessJson(value) {
  if (value === undefined || value === null) return null;
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'bigint') return Number(value);
  if (typeof value !== 'object') return value;
  if (Array.isArray(value)) return value.map(toLosslessJson);
  const out = {};
  for (const [k, v] of Object.entries(value)) out[k] = toLosslessJson(v);
  return out;
}

async function loadDefineTool() {
  try {
    const mod = await import('@deepseek-ai/dsh-tools');
    if (mod?.defineTool) return mod.defineTool;
  } catch { /* 落到环境变量 / profile 解析 / 直通 */ }
  const override = process.env.DSH_TOOLS_PATH;
  if (override) {
    const { pathToFileURL } = await import('node:url');
    const mod = await import(pathToFileURL(override).href);
    if (mod?.defineTool) return mod.defineTool;
  }
  /**
   * **这份代码是以 `link:` 装进 profile 的**（工作区里的本地分支），宿主的
   * 裸包解析按安装位置生效，链接目录不在 profile 的 `node_modules` 下 ——
   * 裸 import 有可能解析不到宿主包。所以再从 profile 的解析上下文试一次。
   *
   * 都不行就用**直通实现**：`seeNowToolSpec()` 本身已经给出完整的
   * `output.schema` + `render`，`defineTool` 在这里只做类型/默认值收敛，
   * 少了它整条工具没了 —— 宁可少一层校验，也不要让插件起不来。
   */
  const bases = [
    process.env.DSH_PROFILE_DIR,
    process.env.DSH_HOME && process.env.DSH_PROFILE
      ? join(process.env.DSH_HOME, 'profiles', process.env.DSH_PROFILE)
      : null,
  ].filter(Boolean);
  for (const base of bases) {
    try {
      const { createRequire } = await import('node:module');
      const { pathToFileURL } = await import('node:url');
      const resolved = createRequire(join(base, 'package.json')).resolve('@deepseek-ai/dsh-tools');
      const mod = await import(pathToFileURL(resolved).href);
      if (mod?.defineTool) return mod.defineTool;
    } catch { /* 换下一个 base */ }
  }
  try { console.warn('[dsh-see-now-more] 宿主包 @deepseek-ai/dsh-tools 没解析到，用直通 defineTool'); } catch { /* 记不了就算了 */ }
  return (definition) => definition;
}

/**
 * 台词清单。**只在真有台词时出现** —— 转写没开/没听见的时候，凭空来一行
 * "台词："只会让模型以为转写坏了，然后去猜。
 *
 * 两个时间都给：
 *  - **本机时钟**（`15:57:32`）：用户回头找"那句话是什么时候说的"只能靠它 ——
 *    实时看屏幕没有"视频进度"这个东西，浏览器放第几秒我们根本不知道；
 *  - **相对秒**（`9.3s`）：和上面每帧那个 `24.1s` 是同一个坐标系，模型才能把
 *    "这句话"对到"第几格画面"。
 */
/**
 * DSH 认证 cookie 的"拥挤度"（实际还活着的条数）。
 *
 * 宿主每次登录都会在 127.0.0.1 上签一个 **新的** `dsh-auth-<随机串>` cookie，旧的从不清理。
 * 攒到 70 条左右，`Cookie` 头就超过 16KB，**下次启动在认证那一步直接挂**
 * （`desktop welcome: Web authentication failed`，`phase: startup`）——
 * 那时候任何插件都跑不起来，也就没法自救。所以只能趁还能跑的时候提醒。
 *
 * 用宿主内置的 `node:sqlite` 精确数。**不用"扫文件里的字符串"**：sqlite 删行不擦页，
 * 清理完之后残留还在——实测清到 1 条，按字符串数能数出 95 条，纯误报。
 *
 * @param {string|null} file 覆盖路径（测试用）
 * @returns {number|null} 条数；读不到（mac / 没装 / 没权限 / 没有 sqlite）返回 null
 */
export function authCookiePressure(file = null) {
  try {
    const p = file || join(process.env.APPDATA || '', '@deepseek-ai', 'dsh-desktop', 'Network', 'Cookies');
    // 动态 require：`node:sqlite` 在某些 Node 版本里还是 experimental，
    // 静态 import 会在没有它的运行时直接让整个插件加载失败 —— 一个体检功能不值这个。
    const { DatabaseSync } = nodeRequire('node:sqlite');
    const db = new DatabaseSync(p, { readOnly: true });
    try {
      const row = db.prepare("select count(*) as c from cookies where name like 'dsh-auth-%'").get();
      return Number(row?.c ?? 0);
    } finally { db.close(); }
  } catch { return null; }
}

/**
 * 台词清单。**只在真有台词时出现** —— 转写没开/没听见的时候，凭空来一行
 * "台词："只会让模型以为转写坏了，然后去猜。
 *
 * 三个信息叠在一行：
 *  - **`#2`**：这句话最接近第几格画面。模型不用自己拿时间码去对格子，
 *    一眼就知道"这句配那张图"；
 *  - **本机时钟**（`15:57:32`）：用户回头找"那句话是几点说的"只能靠它 ——
 *    实时看屏幕没有"视频进度"这个东西，浏览器放到第几秒我们根本不知道；
 *  - **相对秒**（`9.3s`）：和每帧那个 `24.1s` 同一坐标系，可交叉验证。
 */
export function linesText(sheet) {
  const got = sheet.lines;
  if (!got?.length) return '';
  const frames = sheet.frames ?? [];
  const f0 = frames[0];
  // frame.wall 是 epoch ms、frame.t 是相对秒 → 两者相减就是"t=0 那一刻的 epoch"
  const origin = f0?.wall != null ? f0.wall - f0.t * 1000 : null;

  /** 这句话落在哪一格：最后一个 `t <= 本句起点` 的帧（比首帧还早的归第 1 格）。 */
  const cellFor = (tRel) => {
    if (!frames.length) return null;
    let idx = 0;
    for (let i = 0; i < frames.length; i += 1) if (frames[i].t <= tRel + 1e-6) idx = i;
    return idx + 1;
  };

  const rows = got.map((l) => {
    const tRel = origin === null ? null : (l.t0 - origin) / 1000;
    const rel = tRel === null ? null : `${tRel.toFixed(1)}s`;
    let clock = null;
    try { clock = new Date(l.t0).toLocaleTimeString('zh-CN', { hour12: false }); } catch { /* 时区数据缺失 */ }
    const stamp = [clock, rel].filter(Boolean).join(' / ');
    const cell = tRel === null ? null : cellFor(tRel);
    // `partial` = 长句说到一半先给的临时版（还没断句）。标出来，模型才不会当成定论。
    const tail = l.partial ? '（还在说…）' : '';
    return `  ${cell === null ? '' : `#${cell}  `}${stamp || '—'}  ${l.text}${tail}`;
  });
  return `\n台词（这段时间里视频里在说的，机器转写，可能有错字/听岔；`
    + '`#n` = 这句最接近第 n 格画面，后面是本机时钟 / 相对这张图起点的秒数；'
    + '带「还在说…」的是说了一半的临时版）：\n'
    + rows.join('\n');
}

/**
 * 屏幕文字清单（P1 第 3 步：交付）。
 *
 * 与 `linesText` **同一套格子口径**（`#n` = 最接近第 n 格画面），但数据不是 ASR 而是
 * 本机 OCR 认出来的字幕带 —— 所以措辞里要说明「OCR 认的」，别让它和台词混为一谈。
 *
 * **只在真有行时出现**：没字的时候凭空来一行标题，模型会以为 OCR 坏了。
 */
export function textLinesText(sheet) {
  const got = sheet?.textLines;
  if (!got?.length) return '';
  const frames = sheet.frames ?? [];
  const f0 = frames[0];
  const origin = f0?.wall != null ? f0.wall - f0.t * 1000 : null;
  const cellFor = (tRel) => {
    if (!frames.length) return null;
    let idx = 0;
    for (let i = 0; i < frames.length; i += 1) if (frames[i].t <= tRel + 1e-6) idx = i;
    return idx + 1;
  };
  const rows = got.map((l) => {
    const tRel = origin === null ? null : (l.t0 - origin) / 1000;
    const rel = tRel === null ? null : `${tRel.toFixed(1)}s`;
    let clock = null;
    try { clock = new Date(l.t0).toLocaleTimeString('zh-CN', { hour12: false }); } catch { /* 时区数据缺失 */ }
    const stamp = [clock, rel].filter(Boolean).join(' / ');
    const cell = tRel === null ? null : cellFor(tRel);
    return `  ${cell === null ? '' : `#${cell}  `}${stamp || '—'}  ${l.text}`;
  });
  const dropped = Number(sheet.textStats?.dropped) || 0;
  const seq = Number(sheet.textStats?.seq) || 0;
  return '\n屏幕文字（这段时间画面上的字，本机 OCR 认的，可能有错字；'
    + '`#n` = 最接近第 n 格画面）：\n'
    + rows.join('\n')
    + (dropped ? `\n（预算只列了 ${got.length} 行，另有 ${dropped} 行未列）` : '')
    + (seq ? `\n（文字水位 ${seq}：唤醒消息里已经给过的行，这里不再重复。）` : '');
}

/**
 * 循环状态那一行。三种态要分清，别都写成"在跑"：
 *   - `listen`：采集停了，但窗口里的输入还收得到（用户打字仍然能叫醒模型）
 *   - `active`：正常在跑
 *   - 已停 / 没起
 *
 * **必须在模块顶层**：它原来写在 `route()` 里面（靠函数提升才没报错），
 * 于是每次工具调用都要重新创建三个闭包，而且缩进是 0 —— 读代码的人会以为它在外面。
 */
function loopLine(lp) {
  if (!lp) return '没起（还没调过 watch）';
  if (lp.mode === 'listen') return '只听（采集已停，窗口里的输入还收得到；要看就调 peek）';
  if (lp.stopped) return lp.reason ? `已停（${lp.reason}）` : '已停';
  const fail = lp.wakeFailures ? `，失败 ${lp.wakeFailures} 次` : '';
  const last = lp.lastWakeAt
    ? `，上一次 ${Math.round((Date.now() - lp.lastWakeAt) / 1000)}s 前${lp.lastWakeOk === false ? '（失败）' : ''}`
    : '';
  // 节奏诊断：上一句多长、下一轮最早什么时候 —— 用户问"怎么半天不说话"时先看这两个数
  const speech = lp.lastSpeechMs ? `，上一句约 ${(lp.lastSpeechMs / 1000).toFixed(1)}s` : '';
  const wait = lp.nextWakeAt && lp.nextWakeAt > Date.now()
    ? `，下一轮最早 ${Math.ceil((lp.nextWakeAt - Date.now()) / 1000)}s 后` : '';
  return `在跑（叫醒 ${lp.wakes} 次${fail}${last}${speech}${wait}，会话 ${lp.session ?? '未知'}）`
    + (lp.pinned ? ' · **任务模式**（你走开前交代的，不会因为空闲自己收工）' : '');
}

/** 快到临界才提醒 —— 超了之后插件根本跑不起来，只能趁现在说。 */
function cookieWarnLine() {
  const n = authCookiePressure();
  if (n === null || n < 50) return '';
  return `\n⚠ DSH 认证 cookie 已约 ${n} 条：攒到 70 条左右宿主会起不来`
    + '（`Web authentication failed`，跟插件无关）。关掉 DSH 后跑 `tools/fix-dsh-startup.cmd` 清一下。';
}

/**
 * 「听声音」一行。
 *
 * 用户说"它好像没听见台词"时，答案全在这一行：是没转写服务、没 Python 包、
 * 还是这台机器根本抓不到回环。**不要把未启用写成"正常"** —— 那会让人一直查画面。
 */
function listenLine(l) {
  if (!l) return '没起（还没调过 watch）';
  if (!l.enabled) return `没在听 —— ${l.reason}`;
  // **转写挂了不能说成"在听"**：那会让人一直去查画面。
  // 2026-11-04 社区实报：本地 ASR 服务没起，界面上一直显示"在听、0 句"，
  // 看起来和"视频是默片"一模一样。
  if (l.paused) return `在听但转写停了：${l.error ?? '原因未知'}（30 秒后自动重试，音量条还在）`;
  if (l.error) return `在听（${l.backend}），但最近一次转写失败：${l.error}`;
  // 声源：`process` 时自己的 TTS 根本进不来（静音窗口已关）；回落整机回环要写明，
  // 否则用户会以为自己在"不漏听"的模式里，其实还在按句装聋。
  const src = l.source === 'process'
    ? `，声源 ${l.sourceName ?? '目标进程'}（按进程树）`
    : (l.source === 'device' && l.sourceFallback)
      ? `，声源整机回环（进程回环没起来：${l.sourceFallback}）`
      : '';
  const last = l.lastSegAt ? `，最近一句 ${Math.round((Date.now() - l.lastSegAt) / 1000)}s 前` : '，还没转出过台词';
  // 延迟诊断：从"这句话开口"到"进了台词缓冲"用了多久。调快慢就看这一个数。
  const lag = l.lastLineLagMs != null ? `，上一句开口→可读 ${(l.lastLineLagMs / 1000).toFixed(1)}s` : '';
  const part = l.partials ? `，临时字幕 ${l.partials} 次` : '';
  // 声学指纹是 A 层唯一的可观测出口：它和台词是两条线，纯音乐时这里还有数。
  return `在听（${l.backend}，累计 ${l.total} 句${src}${last}${lag}${part}）${describeAcoustic(l.acoustic)}${describeCoverage(l.coverage)}${describeEvents(l.audioEvents)}`;
}

/**
 * 变化面积 → 人话。分级不是为了好看：<0.1% 的两位小数是噪声，
 * 80% 后面跟两个小数位也没有信息量。上限截到 100% 是因为逐像素阈值统计
 * 在整屏换页时会给出 99.x，写成 100% 更直白。
 */
function areaText(frac) {
  const pct = Math.min(100, frac * 100);
  if (pct < 0.05) return '<0.1%';
  if (pct < 1) return `${pct.toFixed(2)}%`;
  if (pct < 10) return `${pct.toFixed(1)}%`;
  return `${Math.round(pct)}%`;
}

/** 一张图 → 模型看得懂的清单。数字都是「这张图里第几格」，不是抽象指标。 */
export function sheetText(sheet, {
  waited = 0, partial = false, userText = null, say = null, looping = false, bloodbar = null,
} = {}) {
  const { frames, from, to, why } = sheet;
  // 单帧时首尾相等，写成区间会变成"过去 24.1–24.1 秒"，读起来像出错了
  const span = frames.length === 1
    ? `此刻（第 ${frames[0].t.toFixed(1)} 秒）的 1 个画面`
    : `过去 ${from.toFixed(1)}–${to.toFixed(1)} 秒的 ${frames.length} 个画面`;
  /**
   * Δ 是**相对上一格**的变化面积（上一张图的最后一格也算）。不给这个数，
   * 读图方会把 1% 的小面板刷新说成「弹出卡片」——framedelta 的评测里就是这么错的
   * （`docs/决策记录.md` 的 e5）。口径见 pipeline 的 `keep()`。
   */
  const hasArea = frames.some((f) => typeof f.area === 'number');
  const head = `${span} · ${sheet.w}×${sheet.h}`
    + `${partial ? '，还没攒满就截断了' : ''}`
    + `${waited ? ` · 等了 ${waited.toFixed(0)}s` : ''}`
    + `${hasArea ? ' · Δ＝相对上一格的画面变化面积' : ''}`;
  const lines = frames.map((f, i) => {
    const cell = sheet.cells?.[i];
    const size = cell ? `${cell.pw}×${cell.ph}` : '—';
    // 档位要报**两件事**：算法给的档位，和它实际占多少画布。
    // 两者不一致是因为排布器为了把这一批塞进一张图，把格子压小了 —— 只报档位会让
    // 人以为"1 档 = 整幅"，而实际是 400×225（踩过：用户看到"1 档"配 400×225 以为算错了）。
    const k = cell ? Math.max(1, Math.round(sheet.w / Math.max(1, cell.pw))) : null;
    const tierText = k && k !== f.tier ? `${f.tier}档→1/${k}` : `${f.tier} 档`;
    const delta = typeof f.area === 'number' ? ` · Δ${areaText(f.area)}` : '';
    return `  ${i + 1}. ${f.t.toFixed(1)}s · ${size} · ${f.via} · ${tierText}${delta}`;
  });
  /**
   * 出图原因 → 一句中文。
   *
   * **每个 `why` 都要有自己的说法**：这里原先只有 user/timeout/time/full/first/oneshot，
   * 其余一律落到「流结束」—— 于是 `cap`（攒满每张的帧数上限）被念成"流结束"，
   * 真机测字幕带时看到"回放 2 秒就报流结束"就是这么来的（2026-11-06）。真·未知原因
   * 现在自己显形，不再冒充流结束。
   */
  const whyText = why === 'user' ? '用户插话截断的'
    : why === 'timeout' ? '等满了先给你'
      : why === 'time' ? '攒到这个点先给你'
        : why === 'full' ? '这张装满了'
          : why === 'cap' ? '到了每张的帧数上限'
            : why === 'prefer' ? '攒到期望帧数'
              : why === 'crumb' ? '再塞就成碎格了'
                : why === 'first' ? '刚打开，先给你此刻'
                  : why === 'oneshot' ? '换了清晰度，先给你此刻'
                    : why === 'end' ? '流结束'
                      : `批量截断（${why ?? '未知'}）`;
  const ask = userText
    ? `\n${interjectNote(userText, { at: Date.now() })}`
    : '';
  // 常驻模式要**明说**，否则模型会以为"还得我自己再调一次"，或者以为"看一眼就完事了"
  const loopNote = looping
    ? '\n**已经进入常驻模式**：下一张攒够我会再叫你，不用你现在就调下一次。'
      + '你现在只要做一件事 —— 值得说就用 `say` 说一句，不值得说就别出声。'
      + '用户关掉悬浮窗我就停。'
    : '';
  // 血条读数（P2）：**只报告，不唤**。看图这一刻顺带把「此刻多少血」说出来，
  // 判断交给模型（`bloodbarNote()` 在没框 / 没采时返回 null，那时不写这一行）。
  const bloodNote = bloodbar ? `\n🩸 ${bloodbar}` : '';
  return `${head}\n${lines.join('\n')}${linesText(sheet)}${textLinesText(sheet)}${soundText(sheet.sound)}${bloodNote}${ask}${lastSaidNote()}${loopNote}\n（${whyText}；想看下一段就再调一次 \`see_now({action:"watch"})\`。）${replyReminder({ answered: Boolean(say) })}`;
}

/**
 * 提交成宿主附件，并组装工具返回值。
 *
 * **`saveImage` 必须 `.call(svc, …)`**：它内部读 `this.compression`，方法取下来裸调会丢 this，
 * 报 `Cannot read properties of undefined (reading 'compression')` —— 所有出图工具一起挂。
 */
async function attachAndReturn(ctx, sheet, extra = {}) {
  const svc = serviceOf(ctx, 'attachments');
  if (!svc?.saveImage) {
    return { text: '拿到图了，但宿主没有 attachments 服务，交不上去。', meta: { ok: false, ...extra } };
  }
  const ref = await svc.saveImage.call(svc, {
    data: sheet.png,
    mediaType: 'image/png',
    name: `see-now-${Date.now()}.png`,
  });
  // `say` 是给清单用的，不进 meta —— 那是整段话，塞进 meta 只会让返回值翻倍
  const { say: said, ...meta } = extra;
  return {
    images: [ref],
    text: sheetText(sheet, extra),
    meta: {
      ...meta,
      said: said ? String(said).slice(0, 200) : null,
      frames: sheet.frames.length,
      from: +sheet.from.toFixed(2),
      to: +sheet.to.toFixed(2),
      fill: +sheet.fill.toFixed(3),
      why: sheet.why,
      bytes: sheet.png.length,
      // 屏幕文字四数 + 水位（P1 第 3 步的账）：没有这一路时是 null，别写成 0
      textStats: sheet.textStats ?? null,
    },
  };
}

/**
 * 把**一张现成的 PNG**交上去，并组装工具返回值（`action:"lift"` 用）。
 *
 * 和 `attachAndReturn` 的区别：那边是管线拼好的 sheet（有帧清单、要生成正文），
 * 这里就是一张已经编码好的图 —— 正文由调用方给，因为"那一帧是哪一刻"只有它知道。
 */
async function attachPng(ctx, png, text, meta = {}, name = 'see-now-lift') {
  const svc = serviceOf(ctx, 'attachments');
  if (!svc?.saveImage) {
    return { text: '拿到帧了，但宿主没有 attachments 服务，交不上去。', meta: { ok: false, ...meta } };
  }
  const ref = await svc.saveImage.call(svc, {
    data: png,
    mediaType: 'image/png',
    name: `${name}-${Date.now()}.png`,
  });
  return { images: [ref], text, meta: { ...meta, bytes: png.length } };
}

/** 当前声音状态（status 用）。**听不到声音时第一个要看的就是它。** */
function voiceState() {
  const source = configuredVoiceSource();
  // 宿主 TTS 这一档没有模块路径：状态要从服务现读（没开 bundle / 没登录都在这里说清）
  const host = source?.kind === 'host' ? hostVoiceStatus() : null;
  let speakers = 0;
  try { speakers = speechSubscribers(); } catch { /* 总线还没建起来 */ }
  return {
    configured: source ? (source.kind === 'host' ? HOST_VOICE_SPEC : source.spec) : null,
    host,
    adapters: attachedAdapters(),
    speakers,
    // 配了但没挂上：把最后一次失败原因带出来，否则只能猜"是不是没重启"
    reason: speakers > 0 ? null : (lastVoiceError() ?? null),
  };
}

export async function apply(ctx) {
  try {
    return await registerAll(ctx);
  } catch (e) {
    // 最坏的情况是插件不能用，不是应用起不来
    try { ctx?.logger?.error?.(`[dsh-see-now-more] failed to load: ${e?.stack ?? e}`); } catch { /* ignore */ }
    /**
     * **失败必须留痕。** 以前只打 logger.error —— 那玩意儿只在开发者工具里，
     * 用户看到的现象是"这个会话根本没有 see_now 这个工具"，模型只能靠读文件猜，
     * 还把猜出来的调用当正文吐出来（2026-11-03 实报）。
     * 现在写到 `~/.dsh/see-now/plugin-error.log`，出问题直接看这个文件。
     */
    writeLoadError(e);
    if (process.env.DSH_SEE_DEBUG) throw e;
    return () => {};
  }
}

/** 加载失败落盘（追加，超过 64KB 就重开一份；不抛）。 */
function writeLoadError(e) {
  try {
    const path = join(chatDir(), 'plugin-error.log');
    mkdirSync(dirname(path), { recursive: true });
    let old = '';
    try { old = readFileSync(path, 'utf8'); } catch { /* 第一次 */ }
    if (old.length > 64 * 1024) old = old.slice(-32 * 1024);
    writeFileSync(path, `${old}${new Date().toISOString()} ${e?.stack ?? e}\n`, 'utf8');
  } catch { /* 记不住也不能再炸一次 */ }
}

/**
 * 浮窗消息里的本地图片：一条最多搬几张、单张源文件多大。
 *
 * **32MB 不是存储上限，是「明显不合理的文件」挡板。** DSH 附件库自己就把图归一化到
 * 2048² 像素 / ≤4MB（`dsh-attachment-local` 的 `DEFAULT_NORMALIZED_IMAGE_MAX_PIXELS` /
 * `_MAX_BYTES`），源图准入线是 50MB；2026-11-27 之前这里的 4MB 是内联 base64 时代留下的
 * 错误门槛，把本来能被归一化的手机照片挡在门外。现在走 `saveImage`，不传 base64。
 */
const RELAY_IMAGE_MAX = 4;
const RELAY_IMAGE_BYTES = 32 * 1024 * 1024;
const RELAY_IMAGE_MIME = {
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
  '.gif': 'image/gif', '.webp': 'image/webp', '.bmp': 'image/bmp',
};

/**
 * 把浮窗正文里的本地图片**存进宿主附件库**，换成 DSH 的图片内容块（2026-11-26）。
 *
 * 主窗不解析本地路径的 Markdown 图片，不搬就只显示一行 `![图片](C:\…)`。
 * 搬不动的（文件没了 / 超 32MB / 格式不认识 / 超过 4 张 / 没有附件服务）**保留原
 * markdown**，别让路径凭空消失 —— 模型还能沿路径自己读。
 *
 * ## 为什么必须 saveImage，不许把 base64 塞进内容块
 *
 * DSH 认的图片块只有一种形状：`{type:'image', attachment:{attachmentId,…}}`。
 * 把字节直接塞成 `{type:'image', data, mimeType}`（2026-11-26 的写法）会让 DeepSeek
 * adapter 在准备请求时读 `block.attachment.width` 抛 TypeError，被最外层兜底包成
 * `TRANSPORT`（界面上是「DeepSeek Messages transport failed」）：5 次重试全废，而且
 * 坏块进了**持久历史**，之后每一轮（连纯文本）都失败。见 `docs/` 的排查记录。
 *
 * 附带一条：线格式里那个键叫 `mediaType` 不叫 `mimeType`，而且它只用于 RPC 入口的
 * `admitEncodedImages()` —— `agent.followup()` 这条路上没人做准入，投进去什么样就存什么样。
 *
 * @returns {{text: string, images: Array<{attachment: object}>}}
 */
export async function loadRelayImages({ ctx, text, log } = {}) {
  const parsed = splitImageMarkdown(String(text ?? ''));
  if (!parsed.images.length) return { text: parsed.text, images: [] };
  const svc = serviceOf(ctx, 'attachments');
  const images = [];
  const failed = [];
  for (const [i, img] of parsed.images.entries()) {
    if (i >= RELAY_IMAGE_MAX) { failed.push(img.raw); continue; }
    const mime = RELAY_IMAGE_MIME[extname(img.path).toLowerCase()];
    if (!mime) { failed.push(img.raw); continue; }
    let bytes;
    try {
      const st = statSync(img.path);
      if (!st.isFile() || st.size > RELAY_IMAGE_BYTES) {
        log?.(`图片跳过（大小 ${st.size}）：${img.path}`);
        failed.push(img.raw);
        continue;
      }
      bytes = readFileSync(img.path);
    } catch (e) {
      log?.(`图片读不了（${img.path}）：${e?.message ?? e}`);
      failed.push(img.raw);
      continue;
    }
    if (typeof svc?.saveImage !== 'function') {
      // 没有附件库就退回原文：**宁可图显示不出来，也不要投一个没有引用的图片块**
      log?.(`没有 attachments 服务，图片按原文投：${img.path}`);
      failed.push(img.raw);
      continue;
    }
    try {
      // `saveImage` 内部读 `this`，取下来裸调会丢（同 attachAndReturn 的坑）
      const ref = await svc.saveImage.call(svc, { data: bytes, mediaType: mime, name: basename(img.path) });
      images.push({ attachment: ref });
    } catch (e) {
      log?.(`图片存不进附件库（${img.path}）：${e?.message ?? e}`);
      failed.push(img.raw);
    }
  }
  const parts = [parsed.text, ...failed].filter(Boolean);
  return { text: parts.join('\n'), images };
}

async function registerAll(ctx) {
  const defineTool = await loadDefineTool();
  const disposers = [];
  const log = (m) => { try { ctx?.logger?.info?.(`[dsh-see-now-more] ${m}`); } catch { /* ignore */ } };

  // DSH 桌面版把 ffmpeg 放在 `~/.dsh/tools/ffmpeg/bin`，**不进 PATH**。
  // 写裸 'ffmpeg' 在 macOS 上就是 ENOENT，而且会伪装成"插件坏了"。
  const ffmpeg = resolveFfmpeg();
  log(`ffmpeg: ${ffmpeg.path}（${ffmpeg.source}）`);

  /**
   * **会话标题双向同步**（2026-11-09 用户要求）。
   *
   * DSH 是真源：`session/title` 事件的最新一条。插件做两件事 —— 把事件写进
   * `see-now/title-sync.json`（窗口读），把窗口的改名请求交给
   * `sessionController.rename`（DSH 左侧栏跟着变）。细节见 `titles.js`。
   */
  const titleSync = createTitleSync({ ctx, log });
  titleSync.start();
  disposers.push(() => titleSync.dispose());
  /**
   * 用户自己的节奏参数（`~/.dsh/see-now.json`）。在 apply 时读一次：
   * 改配置要重开 DSH，和 voice.json 的热读不同 —— 这些值影响的是循环的收工线，
   * 每拍读盘不值得。
   *
   * **必须在 createRunner 之前读**：`listen` 段要传给听声音那条链
   * （断句参数、pollMs、长句快照都在里面）。
   */
  const tuning = readTuning();
  if (tuning.warnings.length) log?.(`[see-now] ${tuning.warnings.join('；')}`);
  /**
   * **图库自动省略**（2026-11-27，`0.1.1-more.41`）：会话历史里的截图涨到 `imageTrigger`
   * 就一次性省到 `imageKeep`，走宿主正规事件 `image/offload`。
   *
   * 两个数**热读**（每次检查现读 `see-now.json`）：和 `tierCurve` / `packStretch` 不同，
   * 它们不参与建管线，改完没必要重开 DSH。节流在 `offload.js` 里按会话记 30 秒，
   * 所以「热读」的实际开销是每会话每 30 秒一次 stat。
   */
  const offloadConfigNow = () => {
    try {
      const fresh = readTuning();
      return { imageTrigger: fresh.imageTrigger, imageKeep: fresh.imageKeep };
    } catch {
      return { imageTrigger: tuning.imageTrigger, imageKeep: tuning.imageKeep };
    }
  };
  const offload = createOffloadScheduler({ ctx, log, readConfig: offloadConfigNow });
  disposers.push(() => offload.dispose());
  /**
   * **浮窗镜像主窗用户消息**（2026-11-26）：`chat.jsonl` 加 `origin:"dsh"` 条目，
   * 四个消费点用 `isFloatUserEntry` 挡住；开关是 `see-now.json` 的 `mirror` 段。
   */
  const mirror = createSessionMirror({ ctx, log, config: tuning.mirror });
  disposers.push(() => mirror.dispose());
  /**
   * 绑定的会话（`~/.dsh/see-now.json` 的 `session`，可选）。
   *
   * 有它：这个窗只属于那一个会话 —— 只有它的话会写进 `chat.jsonl`，
   * 窗里打的字也只投给它。没它：维持旧行为（谁的会话最近有动静就绑谁）。
   *
   * **2 秒内共用一次读盘（2026-11-05 改）**：以前这里只在 apply 时读一次，于是
   * "别的会话里改了 `session` 却不生效"—— 窗里打的字还投给上一个（常常已经归档的）
   * 会话，新会话这边什么都收不到，relay.log 却写着 `ok(chat)`。现在改完配置，
   * 下一拍就切过去，不用重载插件。
   */
  const boundAt = { at: 0, sid: tuning.session ?? null };
  if (boundAt.sid) log(`绑定会话：${boundAt.sid}`);
  const boundSessionNow = () => {
    const now = Date.now();
    if (now - boundAt.at < 2000) return boundAt.sid;
    boundAt.at = now;
    let next;
    try {
      next = readTuning().session ?? null;
    } catch {
      return boundAt.sid;          // 读盘失败就沿用上一个，不能让窗突然"没绑"
    }
    if (next !== boundAt.sid) log(`绑定会话变更：${boundAt.sid ?? '无'} → ${next ?? '无'}`);
    boundAt.sid = next;
    return boundAt.sid;
  };

  /**
   * 把「默认那档感官模式」写回 `~/.dsh/see-now.json`（read-modify-write，保留别的键）。
   *
   * 窗口那边换绑（`_write_bound_session`）也是这么写的：`indent=2`、无尾随换行、tmp + rename，
   * 所以两边不会互相抹掉对方刚写的字段。
   *
   * 只接受 `both` / `vision`：`audio`（只听）是一次性动作，不落盘（见 tuning.js 的 mode 注释）。
   */
  const saveModePref = (mode) => {
    if (mode !== 'both' && mode !== 'vision') return false;
    try {
      const path = tuningPath();
      let cfg = {};
      // 带 BOM 的配置：不剥就 parse 失败、当成空对象整份写回，用户其它键全丢
      try { cfg = JSON.parse(readFileSync(path, 'utf8').replace(/^\uFEFF/, '')) ?? {}; } catch { cfg = {}; }
      if (!cfg || typeof cfg !== 'object' || Array.isArray(cfg)) cfg = {};
      if (cfg.mode === mode) return true;
      cfg.mode = mode;
      const tmp = `${path}.tmp`;
      writeFileSync(tmp, JSON.stringify(cfg, null, 2), 'utf8');
      renameSync(tmp, path);
      log(`感官模式写回配置：mode=${mode}`);
      return true;
    } catch (e) {
      log(`写 mode 失败：${e?.message ?? e}`);
      return false;
    }
  };

  /**
   * **回合状态**（2026-11-06 用户要求 ①）：主窗/回顾窗在最新气泡下面画一行灰字，
   * 显示「运行中 / 已完成，用时 X / 已停止 / 出错」。
   *
   * 为什么由插件写、而不是窗口自己算：回合的起止只有 `session/event` 看得见
   * （`turn/start`、`turn/end`，`turn/end.reason.kind` 是 completed / aborted /
   * error / max-tokens / interrupted / blocked / forked）。
   *
   * 写 `~/.dsh/see-now/turn-state.json`：`{sid: {state, reason, startedAt, endedAt, at}}`。
   * 只留最近的 40 个会话 —— 文件小，窗口每次 `stat` 一下就能判断要不要重读。
   */
  const turnStatePath = () => join(chatDir(), 'turn-state.json');
  const turnStates = {};
  const saveTurnStates = () => {
    try {
      mkdirSync(chatDir(), { recursive: true });
      const keys = Object.keys(turnStates)
        .sort((a, b) => Number(turnStates[b]?.at || 0) - Number(turnStates[a]?.at || 0))
        .slice(0, 40);
      const out = {};
      for (const k of keys) out[k] = turnStates[k];
      writeFileSync(turnStatePath(), JSON.stringify(out), 'utf8');
    } catch { /* 状态写不进去不影响会话本身 */ }
  };
  /** `turn/end` 的 kind → 窗口要显示的那一档 */
  const TURN_END_STATE = {
    completed: 'completed', error: 'error', aborted: 'stopped', interrupted: 'stopped',
    'max-tokens': 'stopped', blocked: 'stopped', forked: 'stopped',
  };
  const recordTurn = (sid, event) => {
    if (!sid) return;
    const type = event?.type;
    const now = Date.now();
    /**
     * 跑着的回合：**任何一条会话事件都算它还活着**。
     *
     * 只更新内存里的 `at`（不写盘 —— 写盘留给起点/终点，否则每条 token 流都一次 IO）。
     * 这是 `turnIsRunning()` 老化判据的原料：`turn/end` 万一丢了，三十条事件之后
     * 这个会话就会被当成空闲，循环不会永远哑掉。
     */
    const cur = turnStates[sid];
    if (cur?.state === 'running' && type !== 'turn/end') cur.at = now;
    if (type === 'turn/start') {
      turnStates[sid] = { state: 'running', reason: null, startedAt: now, endedAt: null, at: now };
      saveTurnStates();
      return;
    }
    if (type !== 'turn/end') return;
    const kind = String(event?.data?.reason?.kind ?? 'completed');
    const prev = turnStates[sid] ?? {};
    turnStates[sid] = {
      state: TURN_END_STATE[kind] ?? 'stopped',
      reason: kind,
      // 插件是中途加载的（没看见 turn/start）就没有起点，窗口只显示「已完成」
      startedAt: Number(prev.startedAt) || null,
      endedAt: now,
      at: now,
    };
    saveTurnStates();
  };
  const runner = createRunner({
    ffmpegPath: ffmpeg.path,
    log,
    // 听声音要宿主 `speechToText`（社区用户那边零安装）；给不到就只降级成"没字幕"
    ctx,
    listen: tuning.listen,
    missedGapSec: tuning.missedGapSec,
    // 起手那档感官模式（see-now.json 的 mode）：只看 / 视听都开
    mode: tuning.mode,
    // 屏幕读取总开关的初值（see-now.json 的 enabled，默认开）。之后由 applyGate 改，不重读配置
    enabled: tuning.enabled,
    // 亮度归一 + 黑边补偿（see-now.json 的 scoreNormalize，默认开）
    scoreNormalize: tuning.scoreNormalize,
    // 排布容差（see-now.json 的 packStretch）：默认 0 = 一格都不裁，调高才换密排
    packStretch: tuning.packStretch,
    // 档位阈值表（see-now.json 的 tierCurve）：docx 默认 / perceptual。建管线时定死，改了要重开
    tierCurve: tuning.tierCurve,
    // 黑听抬头（see-now.json 的 lift 段）：enabled 决定仅监听时要不要留底
    lift: tuning.lift,
    // 血条读数（P1c）：框过才有；没框时不采（startBloodbarCapture 会直接拒）
    bloodbar: loadBloodbar(),
    // 屏幕文字流（see-now.json 的 text 段，P1 第 2 步）：默认开，条带底部 0.80–1.0
    // （0.84 起会切字幕顶，2026-11-27 用 BV1eS1czoEaD p2 真实画面实测；见 text-band.js）
    text: tuning.text,
  });
  disposers.push(() => runner.stop());

  // 声音：和陪看共用同一份 `~/.dsh/voice.json`。**失败一律不抛** ——
  // 声音是可选能力，装坏了最多没声音，不能让看屏幕起不来。
  // 不 await 到阻塞启动：适配器要 import 模块、探测引擎，可能几百毫秒。
  // 启动时挂一次只是热身；真正保证"改完配置就生效"的是每次调用前的 ensureConfiguredVoice。
  /**
   * 宿主 TTS（`voice.json` 的 `host: "dsh"`，2026-12-09）：把 `ctx.textToSpeech` 的
   * 取法交给声音层。**惰性取**：profile 里 read-aloud bundle 可能排在 see-now 后面，
   * apply 这一刻服务还没注册；用户也能在插件页随时关掉它 —— 每次现取才对得上
   * 「关掉就是没声音」。取不到时这一档报 `not-enabled`，不影响外部适配器。
   */
  provideHostVoice(() => serviceOf(ctx, 'textToSpeech'));
  /**
   * 把 DSH 凭据库里的 provider key 搬进插件进程环境。
   *
   * 为什么需要：设置 → 模型里填的 DeepSeek key 存在 `credentials` 服务里，**不会**注入
   * 插件进程；声音适配器只认 `options.apiKey` / `DEEPSEEK_API_KEY`。以前要用户在
   * `voice.json` 里再存一份明文（同一个 key 两处存），用户明确不接受。这里用
   * `ctx.credentials.resolve('DEEPSEEK_API_KEY')` 读一次、写进自己的 process.env，
   * 插件就能自动"看见"设置里那把 key（2026-11-19）。
   */
  /**
   * 朗读范围（2026-11-20 用户定的四档；2026-12-03 `full` 改名「精炼」；
   * 2026-12-06 `reaction` 去掉陪看循环门槛、改名「正文」）：
   * - `off`      关：什么都不念（`say` 也静默，气泡照写）
   * - `notify`   固定句提示：`say` 和普通回复都念「我发了新消息」那一组
   * - `reaction` 简短正文：念模型回复正文，超过 200 字换成一句长文提醒
   * - `full`     精炼：只念开头 / 判断 / 提问，末尾补「详情请看我发的原文」；
   *              想听全文时说一句，`repeat` 会重读那一轮。付费音色（DeepSeek 官方）也能用
   *              —— 计费按**实际送出去的字数**算，精炼稿通常比全文短（2026-12-04 放开）。
   *
   * **热读**：它是行为开关、不是管线参数，改完不该逼人重启。
   */
  const speakScopeNow = () => {
    try { return readTuning().speakScope ?? 'off'; } catch { return tuning.speakScope ?? 'off'; }
  };
  /** 「精炼」门槛（字）热读：低于它照念原文，不改配置就生效。 */
  const speakCondenseAtNow = () => {
    try {
      const n = Number(readTuning().speakCondenseAt);
      return Number.isFinite(n) && n >= 0 ? n : 240;
    } catch { return Number(tuning.speakCondenseAt) || 0; }
  };

  /**
   * 被精炼掉的长文：`repeat` 点播的对象。
   *
   * 只存**真的被精炼过**的（短回复、已经念了全文的不进来）——用户 2026-12-03 指出
   * 「把前面的话全部读出来」通常指被省略的那条长文，不是"最近一条回复"，所以队列
   * 不能混进没精炼的消息。每条存全文，最多 8 条。
   */
  const condensedReplies = [];
  const MAX_CONDENSED = 8;
  const rememberCondensed = (sid, text) => {
    const t = String(text ?? '').trim();
    if (!t) return;
    condensedReplies.push({ sid: sid ?? null, text: t, at: Date.now() });
    while (condensedReplies.length > MAX_CONDENSED) condensedReplies.shift();
  };
  /**
   * `repeat` 不立刻念，排在 `turn/end`：先让模型自己的确认出声，再念全文。
   * 立刻念会出现「全文都念完了才听到『好』」（2026-12-03）。
   */
  let pendingReplay = null;
  const REPLAY_TTL_MS = 10 * 60 * 1000;

  const speakAssistantReply = (text, sid = null) => {
    const scope = speakScopeNow();
    if (scope === 'off') return;
    let payload = '';
    // 「固定句提示」档（值仍是 notify）里最高频的一句：一组变体轮换，且不与上两次重复（2026-12-04）
    if (scope === 'notify') payload = notifyLine();
    else if (scope === 'reaction') {
      // 2026-12-06 用户定：去掉「陪看循环在跑才出声」的门槛 —— 这一档就是
      // 「念正文（截 200 字）」，和上游 `say` 的原始行为一致（随时出声）。
      const body = String(text ?? '');
      // 长消息（比如把攻略整篇搬过来）不念正文，改成一句提醒 —— 半自动滑到「固定句提示」，
      // 但不放弃"有声"这条线（2026-11-20 用户定）。
      // 「长」加 `【】` 是语音重读标记（2026-11-20 定），气泡里显示为方括号。
      payload = body.length > 200 ? LONG_HINT_LINE : body;
    } else if (scope === 'full') {
      // 按内容挑，不按长度截断：挑不出来（或省不下几个字）就照念原文。
      // 付费音色（DeepSeek 官方）以前是防呆位、只念前 200 字；2026-12-04 起也走精炼 ——
      // 它按**实际送出去的字数**计费，精炼稿通常比全文短，反而更省。
      const body = String(text ?? '');
      const condensed = condenseForSpeech(body, { minChars: speakCondenseAtNow() });
      if (condensed) {
        rememberCondensed(sid, body);
        payload = condensed;
        log(`精炼朗读：${body.length} 字 → ${condensed.length} 字`);
      } else {
        payload = body;
      }
    }
    if (!payload.trim()) return;
    /**
     * **念之前先按 `voice.json` 重挂**（2026-12-04 实报：卡上把声音切成 DeepSeek，
     * 回复朗读还是 edge 在念）。重挂平时只发生在工具入口（启动 / 检查按钮 / execute），
     * 而回复朗读不经过工具入口 —— 不补这一刀就会用上一个适配器念。
     * 挂载失败只影响这一次出声，不影响写窗。
     */
    void (async () => {
      try { await syncProviderCredential(); } catch { /* 读不到 key 就用现有环境 */ }
      try { await ensureConfiguredVoice({ log }); } catch { /* 没声音不影响写窗 */ }
      // 顺手看一眼重启告别缓存：换了声音档之后，下一次朗读就把它刷新（不 await，
      // 渲染最多一两秒，不能挡着这句出声）
      void ensureRestartBye({ log });
      try { emitSpeech({ text: payload, state: 'due', origin: 'chat' }); } catch { /* 发声失败不影响写窗 */ }
    })();
  };

  /** 声音用的 key 从哪来：'environment' | 'stored' | null（没拿到）。只用于报告。 */
  let voiceKeySource = null;
  const syncProviderCredential = async () => {
    try {
      const creds = ctx.get?.('credentials') ?? ctx.credentials;
      if (!creds || typeof creds.resolve !== 'function') return;
      const hit = await creds.resolve('DEEPSEEK_API_KEY');
      const value = typeof hit?.value === 'string' ? hit.value.trim() : '';
      const isSecret = (v) => /^sk-[A-Za-z0-9]/.test(v);
      const envNow = String(process.env.DEEPSEEK_API_KEY ?? '').trim();
      // **优先级：用户环境变量里的真 key > 凭据库里的真 key > 凭据库里的 id**
      // 为什么不能无条件覆盖：DSH 的凭据库本身就是"存储值压过环境变量"的语义，而它存的是
      // App-managed key 的 **ID**（36 位，形如 07f5be1c-…）；以前这里直接把它写进
      // process.env，等于把用户刚 setx 的真 key 盖掉（2026-11-19 实报）。
      if (isSecret(envNow)) { voiceKeySource = 'environment'; return; }
      if (isSecret(value)) {
        process.env.DEEPSEEK_API_KEY = value;
        voiceKeySource = 'stored';
        return;
      }
      if (value) {
        voiceKeySource = null;
        log('DSH 凭据里存的是 key 的 ID 而不是 secret（App-managed）；声音要用的话请设 DEEPSEEK_API_KEY 环境变量');
      }
    } catch (e) {
      log(`读 DSH 凭据失败（声音会退回 voice.json 的配置）：${e?.message ?? e}`);
    }
  };

  syncProviderCredential()
    .finally(() => ensureConfiguredVoice({ log }))
    .then((r) => { if (r && !r.ok && r.reason !== 'not-configured') log(`声音没挂上：${r.reason}`); })
    .catch(() => { /* 已经在里面兜过了 */ });
  disposers.push(() => { detachAdapters().catch(() => {}); });

  /**
   * 念之前占住"静音窗口"。
   *
   * 不占会怎样：AI 用自己的声音念台词 → 音箱出声 → 回环收回去 → 转成文字 →
   * 被当成"视频里说的" → 模型接着那句话聊下去。自己跟自己聊，停不下来。
   *
   * **`voice: false` 不能省**：那是"只观察、不出声"的订阅者。标成 true 会让
   * `speechSubscribers()` 一直 > 0，展示层就会一直等一个永远不会来的 `spoken`。
   */
  disposers.push(onSpeech((e) => {
    if (e?.state === 'due') markSpeaking(e.text);
  }, { voice: false }));

  /**
   * 当前会话 id：从 `session/event` 钩子里拿（`session.header.id`）。
   *
   * 必须有它才能叫醒模型 —— 没有就退化成"看完一张就停"，那正是要修的病。
   * 用**函数**而不是快照：会话 id 由钩子随时更新，闭包里存值会让第一次之后全用旧的。
   */
  let lastSessionId = null;

  /**
   * **逐帧 / 逐场景模式**（默认关）。
   *
   * 开了之后：每留下 1 帧就单独出一张满幅图 → 每换一次场景模型就收到一张图 + 一次唤醒。
   * 这是给演示用的（"每换一个场景就告诉我这是什么"），**平时别开**：
   * 2 秒换一张画面就是每分钟 30 次唤醒，每次一张图（222 token，含音轨条）+ 一轮模型往返。
   *
   * 之所以做成"会话级粘性开关"而不是每次 watch 传参：模型很容易忘，
   * 忘一次就退回多帧拼图，演示当场露馅。所以开一次管到 `scene:false` 或 `stop` 为止。
   */
  let sceneMode = false;
  /** 节奏：calm / normal / dense（粘性）。**这是"省点钱"唯一能真的生效的旋钮。** */
  let paceMode = PACES[tuning.defaultPace] ? tuning.defaultPace : DEFAULT_PACE;
  /** 默认清晰度（`see-now.json` 的 quality）：watch 不带 quality 时用它 */
  let defaultQuality = tuning.quality ?? DEFAULT_QUALITY;
  /**
   * **上一次真正生效的 source 类型**。`cutAbs` 的自动选择要靠它，不能看本次请求的 `src`：
   * 第二次 `watch` 通常不带 path（接着看同一段），那时 `src` 是 undefined，判定就会从
   * "文件回放"翻回默认档 —— 参数一变 runner 就重启采集，画面从 0 秒重来。
   * 实测 e2e「连看两次，第二张不会重复第一张」就是这么挂的。
   */
  let lastSrcKind = null;
  /** 循环是按哪个模式起的 —— 模式变了要重建，不然唤醒节奏还是旧的 */
  let loopScene = null;
  /** 切模式时那一句说明：下一次工具结果里带给模型，然后清掉 */
  let pendingModeNote = '';
  /**
   * 上一次告诉模型的区域。变了才说一句 —— 每张图都重复"你在看 x,y,w,h"是噪音，
   * 但**变了不说**更糟：模型会拿一块区域的画面去回答整屏的问题。
   */
  let lastRegionKey = regionText(loadRegion());

  /**
   * 把模型的**正文**也记进小窗那条流（2026-11-26 `.31` 起关窗也记）。
   *
   * 为什么：小窗原来只有 `say` 气泡和用户自己打的字 —— 模型正常回的话一句都不在
   * 里面，于是它只好跟用户解释"我们的对话不会记录在窗口"（2026-11-03 社区反馈）。
   * `.29` 补了用户消息，`.31` 补模型正文：**窗关着的时候也写**，否则重开窗看到的
   * 还是「只有我半边」—— `mirror.backfill` 只在启动 / 换绑时跑，补不了刚关的这段。
   *
   * 三条护栏（都在 `src/mirror.js`，这里只做接线）：
   *   - `say` 已经进过窗的（正文包含那句 say）就跳过，不然用户会看到同一句两遍；
   *   - 超长截断到 3000 字：小窗是气泡流，不是终端；
   *   - **朗读仍只在窗开着时**（`speakAssistantReply`）：关窗时没人放声音，排进
   *     语音队列只会在下次开窗时补念一堆旧话。
   */
  const mirrorAssistantText = (event) => {
    try {
      const sid = boundSessionNow() ?? lastSessionId;
      pushAssistantText(mirror, event, {
        sid,
        said: lastSaidText(),
        alive: windowAlive(),
        // 精炼队列按会话记：`repeat` 只重读本会话被精炼过的正文
        speak: (text) => speakAssistantReply(text, sid),
      });
    } catch { /* 记录失败绝不能影响会话本身 */ }
  };
  /**
   * 等「重启回执真的进了模型这一轮」再说「我回来了。」（2026-12-04 用户口径）。
   *
   * 宿主写回执、`wakeSession` flush 都发生在插件启动那一刻（2026-12-04 实测 15:59:00）；
   * 模型这一轮到 15:59:07 才起、回执 15:59:09 才拼进请求 —— 早说就落在窗和历史还没加载完
   * 的空白里（用户当场指出「语音出现得有点早」）。所以这里只登记「哪条消息是回执」，
   * 等它自己的 `user/message` 事件到了再挑一句说。
   */
  let pendingRestartBack = null;
  /** 等多久还没等到回执事件就放弃：叫醒失败 / 回执投丢了时，不留一个永远挂着的状态。 */
  const RESTART_BACK_TTL_MS = 120_000;

  /**
   * 正在跑的常驻循环（同一时刻只有一个）。
   *
   * **声明必须放在 `session/event` 钩子之前**：钩子体里要用它判断「用户是不是在跟
   * 这个循环绑定的会话说话」（#69），而钩子注册完就可能被立刻触发 —— 晚声明会撞 TDZ。
   */
  let loop = null;
  if (typeof ctx.on === 'function') {
    try {
      const off = ctx.on('session/event', (session, event) => {
        const id = session?.header?.id ?? session?.id;
        // 回合状态对**所有会话**都记（回顾窗要看历史会话的状态），所以放在绑定过滤之前
        try { recordTurn(id, event); } catch { /* 记不住不影响会话 */ }
        /**
         * 回执那条消息**真的进到模型这一轮**时才说「我回来了。」（2026-12-04）。
         *
         * 判定在 `isRestartReceiptEvent`（消息 id 优先、文字标记兜底）。必须放在下面
         * 绑定会话过滤之前：回执投给的是**排重启的那个会话**，不一定是窗绑的那个。
         */
        if (pendingRestartBack && id && (!pendingRestartBack.sid || id === pendingRestartBack.sid)) {
          if (Date.now() - pendingRestartBack.at > RESTART_BACK_TTL_MS) {
            pendingRestartBack = null;
          } else if (isRestartReceiptEvent(event, pendingRestartBack)) {
            pendingRestartBack = null;
            /**
             * 语音**跟着窗里正在看的那个会话**（2026-12-04 用户定）：回执进的是排重启的会话，
             * 窗却可能绑在另一个会话上 —— 在那个会话的语境里念「好了，我继续」是错位。
             * 没绑定时窗跟着最近活动的会话走，回执刚叫醒它，念就对了。
             */
            const bound = boundSessionNow();
            if (speakScopeNow() !== 'off') {
              if (!bound || bound === id) {
                void speakFixedLine(pickRestartBack({ dir: chatDir() }), 'restart-back');
              } else {
                log(`重启回执进了 ${id}，但窗绑的是 ${bound}：不念回执句`);
              }
            }
          }
        }
        /**
         * `repeat` 排在回合结束再念：模型自己的确认（如果有）已经先出声，这时再接全文，
         * 顺序才是「好，我完整念一遍」→ 全文。立刻念会出现「全文念完了才听到『好』」。
         */
        if (pendingReplay && Date.now() - pendingReplay.at > REPLAY_TTL_MS) pendingReplay = null;
        if (event?.type === 'turn/end' && pendingReplay
          && (!pendingReplay.sid || !id || pendingReplay.sid === id)) {
          const replay = pendingReplay;
          pendingReplay = null;
          try { emitSpeech({ text: replay.text, state: 'due', origin: 'chat' }); } catch { /* 发声失败不影响会话 */ }
          log(`repeat：重读一条被精炼的正文（${replay.text.length} 字）`);
        }
        // 标题同理：历史列表里每一组的标题都来自这里，不能只记绑定会话
        try { titleSync.onEvent(id, event); } catch { /* 记不住不影响会话 */ }
        /**
         * 绑定会话时，**别的会话一条都不许进来**：
         * 既不写这个窗，也不改写 owner（owner 由 `boundSession` 决定）。
         */
        const bound = boundSessionNow();
        if (bound) {
          if (id !== bound) return;
        } else if (id) {
          lastSessionId = id;
        }
        mirrorAssistantText(event);
        /**
         * 绑定会话里用户亲手打的字 → 浮窗聊天流（2026-11-26）。
         *
         * **只在有绑定会话时镜像**：没绑定时不猜（`boundSessionNow()` 为空就一条都不写）；
         * 上面的过滤已经保证 `id === bound`。判据只认 `source.kind === "user"`，
         * 插件自己的叫醒 / 卡片按钮都不算（`isTypedUserMessage`）。
         */
        try { if (bound) mirror.onEvent(bound, event); } catch (e) {
          log(`镜像用户消息失败：${e?.message ?? e}`);
        }
        /**
         * **用户在这个会话里说话 = 人在**（上游 0.2.4 / issue #69）。
         *
         * 循环原来只盯悬浮窗那条 `chat.jsonl`：用户切回 DSH 主聊天窗聊十几分钟，
         * 它一个字都看不见，照样按「连续 N 次叫醒没人理」收工 —— 采集停了、人还在看，
         * agent 却被反复空叫醒。
         *
         * 判据只认人发的（`human.js`）：插件自己的叫醒带的是 `kind: 'see-now'`，
         * 把它当成"人说话了"会让那条兜底线永远不触发 —— 比不修更糟。
         * 只续本循环的投递目标（`loop.noteUserSpoke` 自己再判一次会话）。
         */
        try {
          if (isHumanMessage(event)) loop?.noteUserSpoke?.(id ?? null);
        } catch { /* 计数失败绝不能影响会话本身 */ }
      });
      if (typeof off === 'function') disposers.push(off);
    } catch (e) {
      // 拿不到就退化成"只能手动调"，但要说出来 —— 静默失败是这类 bug 的温床
      log(`session/event 钩子失败：${e?.message ?? e}`);
    }
  }

  const stopLoop = (reason = '手动') => {
    if (!loop) return;
    const wasStopped = loop.stopped();
    loop.dispose();
    loop = null;
    if (!wasStopped) log(`循环停了（${reason}）`);
  };
  disposers.push(() => stopLoop('插件卸载'));

  /**
   * 用户侧「屏幕读取」总开关的**内存现值**（`~/.dsh/see-now.json` 的 `enabled`）。
   *
   * 初值在启动时读一次；之后只由 `applyGate` 改。设置卡写文件 → `modeWatcher`
   * 每 1.5 秒比对 → 变了才调这里。**模型没有任何 action 能改它**。
   */
  let gateEnabled = tuning.enabled;
  /** 「关掉悬浮窗之后默认干什么」（`onWindowClose`）。循环每拍现取，所以改完下一拍生效。 */
  let onWindowCloseMode = tuning.onWindowClose;

  /**
   * 改「屏幕读取」总开关 —— **唯一实现**（设置卡那条路 + 启动时的配置都汇到这里）。
   *
   * 关掉时的顺序是定死的：`stopLoop()` → 画面一定停 → **不动窗**。
   * 窗绝对不能关：唯一入口就在窗里（设置卡），关了等于把用户锁在门外，只能手改 JSON。
   *
   * 听觉按 `onWindowClose` 分流：`stop` 一起停；`ears` / `rise` 留听；`ghost` 等同 `ears`
   * （总开关本身就否定了"继续看"，所以 ghost 在这一路退化成留耳）。
   *
   * 打开时**只改状态**，不自动开采集 —— 让模型 / 用户下一句自己决定。
   */
  const applyGate = (next) => {
    const want = next !== false;
    const was = runner.enabled();
    if (want === was) return { enabled: want, wasEnabled: was };
    const r = runner.setEnabled(want);
    if (!want) {
      stopLoop('用户关闭屏幕读取');
      try {
        if (onWindowCloseMode === 'stop') runner.stop();
        else runner.stopVision('用户关闭屏幕读取，留耳');
      } catch { /* 已经停了 */ }
    }
    log(want ? '屏幕读取总开关：开'
      : `屏幕读取总开关：关（画面已停${onWindowCloseMode === 'stop' ? '，听觉也停' : '，听觉留着'}；窗不动）`);
    return r;
  };

  /**
   * **悬浮窗设置页改「当前感官模式」要立刻生效**（2026-11-19 用户要求：UI 要跟真正的
   * 采集循环挂钩，而不是只写配置等重启）。
   *
   * 窗口没有回调宿主的通道，只能写 `~/.dsh/see-now.json`；这里盯**文件 mtime + mode 值**：
   *   - 只在文件真被写过、且 `mode` 这一项的值变了才动作 —— 设置页改「节奏」也会重写
   *     同一份文件，按 mtime 就动手会把用户顺手改的模式覆盖回去；
   *   - `both` / `vision`：只动耳朵（起 / 停），画面是 `watch` 的事，不自动开；
   *   - `audio` / `none`：这两档的意思是「不要画面」，所以把采集与常驻循环一起停掉。
   */
  let lastCfgMode = (() => {
    try { return readTuning().mode ?? null; } catch { return null; }
  })();
  /** 屏幕文字流的运行期开关现值（`text.enabled`，默认开） */
  let lastCfgText = (() => {
    try { return readTuning().text?.enabled !== false; } catch { return true; }
  })();
  /** 读字幕的采样率现值（`text.fps`；设置页「读字幕模式」= 1 省 / 2 常） */
  let lastCfgTextFps = (() => {
    try { return Number(readTuning().text?.fps) || 1; } catch { return 1; }
  })();
  /** 字幕框现值（`text.region`）的指纹：框变了才热更新文字流 */
  let lastCfgTextRegion = (() => {
    try {
      const r = readTuning().text?.region;
      return r ? `${r.x},${r.y},${r.w},${r.h},${r.sw},${r.sh}` : '';
    } catch { return ''; }
  })();

  /**
   * 切感官模式后念一句「现在是哪档」（2026-12-04）。
   *
   * **只在朗读范围不是「关」时念**：`off` 是用户明确说过的"不要声音"（那时只有 `say`
   * 出声），模式播报一起挡掉；`notify` 也念 —— 它不是"新消息提示"，是切档的回执。
   * 只有声音、不写气泡：这是一次操作的回执，不是聊天内容。
   *
   * **念之前先把声音按 `voice.json` 重挂一遍**（2026-12-04 实报：edge 换成 SAPI 之后
   * 切档，播报还是旧嗓子）。重挂平时只发生在"下一次工具调用"（`ensureConfiguredVoice`
   * 的调用点只有启动 / 检查按钮 / 工具入口三处）；切档是从 `modeWatcher` 进来的，
   * 不经过工具入口，不补这一刀就一定用旧适配器念 —— 和 2026-11-19「检查当前选项是否
   * 生效」那颗按钮踩的是同一类问题。挂载失败只影响这一句话，不影响切档。
   *
   * 文案与"该不该念"的判断在 `mode-announce.js`（有单测）。
   */
  const announceMode = async (mode) => {
    if (!shouldAnnounceMode(speakScopeNow())) return;
    const text = modeAnnounceText(mode);
    if (!text) return;
    try { await syncProviderCredential(); } catch { /* 读不到 key 就用现有环境 */ }
    try { await ensureConfiguredVoice({ log }); } catch { /* 没声音不影响切档 */ }
    try { emitSpeech({ text, state: 'due', origin: 'mode' }); } catch { /* 同上 */ }
  };

  /**
   * 重启前后、预设变化时的固定话（2026-12-04）。文案在 `canned-lines.js`，预渲染过，念出来不花钱。
   *
   * **只出声、不写气泡**：和模式播报同一口径 —— 这是操作回执，不是聊天内容；窗里已经有
   * 「重启 DSH：收到会话里的调度请求…」「已回到 v…」「预设：…」几条系统提示负责看得见的部分。
   *
   * 朗读范围「关」时不念：那是用户明确说过的「不要声音」。念之前按 `voice.json` 重挂一次，
   * 和 `announceMode` 同一刀 —— 刚在设置卡换过声音档时，旧适配器还在。
   *
   * `text` 可以是字符串或字符串数组：预设没在采集时要连念「主句 + 提醒」两条，
   * 两条必须在**同一次**调用里按顺序发（分两次调会各等一次 ensure，顺序可能翻）。
   *
   * **为什么是函数声明而不是 `const`**：`session/event` 钩子（声明在上面）里要调它；
   * 声明提升能让钩子一注册就安全引用，不靠「事件一定晚于这一行才来」的运气。
   */
  async function speakFixedLine(text, origin) {
    if (speakScopeNow() === 'off') return;
    const lines = (Array.isArray(text) ? text : [text]).filter(Boolean);
    if (!lines.length) return;
    try { await syncProviderCredential(); } catch { /* 读不到 key 就用现有环境 */ }
    try { await ensureConfiguredVoice({ log }); } catch { /* 没声音不影响提示 */ }
    for (const line of lines) {
      try { emitSpeech({ text: line, state: 'due', origin }); } catch { /* 出声失败不影响主流程 */ }
    }
  }

  /**
   * 把一档模式**真的做出来**（2026-11-19 用户要求：设置页要能"一眼开始看"）。
   *
   * - `both` / `vision`：起采集 + 常驻循环（绑当前会话），等于按了一次 watch；
   *   顺手解除挂断 —— 用户点它就是明确要看。
   * - `audio`：进"仅听"（黑听抬头）——起耳朵、停画面，循环切成 listen；
   * - `none`：停循环 + 停采集 + 关耳朵。
   *
   * 每一步都可能要起进程（ffmpeg / python），所以全部 await，失败只记日志。
   */
  const applyModeLive = async (next) => {
    const prev = runner.mode?.() ?? null;
    /**
     * 先把模式钉住、再念一句「现在是哪档」（2026-12-04）。
     *
     * 起采集 / 迁耳朵要几秒，等全做完再报就太慢；模式这一项在这一刻已经定了，
     * 回执说它才准。下面 `listenOnly()` 会把记忆态改成 both、再钉回「仅听」——
     * 那次不算新切档，直接 `runner.setMode()`，不重复念。
     */
    const pin = (m) => { runner.setMode(m); void announceMode(m); };
    // **同一个值也要执行**：设置页点「视听都开」时可能配置里本来就是 both，
    // 但用户的意思是"现在就开始看"，跳过就变成了点了没反应（2026-11-19 实报）。
    try {
      if (next === 'audio') {
        pin('audio');
        const lp = ensureLoop(null, { listen: true });
        lp?.enterListen?.();
        lp?.setPinned?.(false);
        runner.stopVision('设置页切到仅听');
        const before = runner.status();
        const region = before.lastSource?.kind === 'screen'
          ? before.lastSource.region ?? null
          : loadRegion();
        await runner.listenOnly({ region });
        // `listenOnly()` 会把记忆态改回 both（它的注释写明了），这里再钉回「仅听」
        runner.setMode('audio');
        syncFocus();
      } else if (next === 'none') {
        pin('none');
        stopLoop('设置页切到无');
        try { runner.stop(); } catch { /* 已经停了 */ }
        syncFocus();
      } else {
        runner.clearHangUp?.('设置页开始看');
        pin(next);
        await runner.start({ src: { kind: 'screen' }, audio: next === 'both' });
        ensureLoop(boundSessionNow());
        syncFocus();
      }
      log(`设置页改感官模式：${prev} → ${next}`);
    } catch (e) {
      log(`设置页改感官模式失败（${next}）：${e?.message ?? e}`);
    }
  };

  /** 上一次回填过的绑定会话（`modeWatcher` 用它发现换绑）。 */
  let lastMirrorSid = boundSessionNow();
  let lastModeAt = (() => { try { return readTuning().modeAt || 0; } catch { return 0; } })();
  const modeWatcher = setInterval(() => {
    let t = null;
    try { t = readTuning(); } catch { return; }
    /**
     * 总开关与「关窗后」那一档：**和下面 `mode` 分开判**。
     *
     * 混进同一个 `if` 会互相误触：改节奏也会重写同一份文件（`modeAt` 没变），
     * 而 `applyModeLive` 里有停采集、换耳朵的动作 —— 用户只是点了一下「屏幕读取」，
     * 不该顺手把他的感官模式重放一遍。
     */
    if (typeof t.enabled === 'boolean' && t.enabled !== gateEnabled) {
      gateEnabled = t.enabled;
      applyGate(t.enabled);
    }
    if (t.onWindowClose && t.onWindowClose !== onWindowCloseMode) {
      onWindowCloseMode = t.onWindowClose;
      // 换档要跟着改"能不能自己支窗"：ears / ghost 不许，stop / rise 允许
      try { runner.setAutoOpenWindow(onWindowCloseMode !== 'ears' && onWindowCloseMode !== 'ghost'); } catch { /* 老 runner */ }
      log(`关掉悬浮窗后默认行为：${onWindowCloseMode}`);
    }
    /**
     * 绑定会话变了 → 回填新会话的用户消息（窗口改 `session` / 第一次绑上都算）。
     * 放在早退（`!mode` 那条）之前：换绑不一定伴随模式变化。
     */
    const boundNow = boundSessionNow();
    if (boundNow !== lastMirrorSid) {
      lastMirrorSid = boundNow;
      if (boundNow) void mirror.backfill({ sid: boundNow, reason: 'rebind' });
    }
    const mode = t.mode ?? null;
    const at = Number(t.modeAt) || 0;
    // 屏幕文字流的运行期开关：改 `text.enabled` 立刻生效，**不用重启**。
    // A/B 靠它 —— 重启会打断常驻循环，开 / 关两段的条件就不一致了。
    const textOn = t.text?.enabled !== false;
    if (textOn !== lastCfgText) {
      lastCfgText = textOn;
      try { runner.setTextEnabled(textOn); } catch { /* 开关不许弄挂轮询 */ }
      log(`屏幕文字流：${textOn ? '开' : '关'}（see-now.json 的 text.enabled，即时生效）`);
    }
    // 读字幕采样率（设置页「读字幕模式」切 1 / 2）：同样即时生效，闸门的确认间隔跟着重算
    const textFps = Number(t.text?.fps) || 1;
    if (textFps !== lastCfgTextFps) {
      lastCfgTextFps = textFps;
      try { runner.setTextFps(textFps); } catch { /* 同上 */ }
      log(`屏幕文字：读字幕采样 ${textFps} fps（即时生效）`);
    }
    /**
     * 字幕框（`text.region`）：框完之后下一帧就按新框取字。
     * 和 `text.fps` 同一个 1.5 秒轮询 —— 手改配置、或者 `action:"region", for:"text"` 写盘，都从这里进。
     */
    const textRegion = (() => {
      try {
        const r = t.text?.region;
        return r ? `${r.x},${r.y},${r.w},${r.h},${r.sw},${r.sh}` : '';
      } catch { return ''; }
    })();
    if (textRegion !== lastCfgTextRegion) {
      lastCfgTextRegion = textRegion;
      try { runner.setTextRegion(t.text?.region ?? null); } catch { /* 同上 */ }
      log(`屏幕文字：字幕框 ${textRegion || '无（按底部条带）'}（即时生效）`);
    }
    // 窗口每点一次都写 `modeAt`（同一个值也算一次）；手改配置没有 modeAt，
    // 就退回按 `mode` 值变化判断。
    if (!mode || (at === lastModeAt && mode === lastCfgMode)) return;
    lastModeAt = at;
    lastCfgMode = mode;
    void applyModeLive(mode);
  }, 1500);
  modeWatcher.unref?.();
  disposers.push(() => clearInterval(modeWatcher));

  /**
   * 启动 3 秒后回填一次用户消息（`readSession` 可能读几百毫秒，别挡 apply）。
   * 回填幂等：水位 + `mid` 双保险，重复执行不会多出气泡。
   */
  const mirrorStartupTimer = setTimeout(() => {
    const sid = boundSessionNow();
    if (sid) void mirror.backfill({ sid, reason: 'startup' });
  }, 3000);
  mirrorStartupTimer.unref?.();
  disposers.push(() => clearTimeout(mirrorStartupTimer));

  /**
   * **游戏模式**（2026-11-19 用户要求）：设置页里点开关 → 临时把节奏换成
   * `game-economic`，关掉时恢复**原来那一档**；不写 `defaultPace`，所以配置里
   * 用户自己的选择永远不被覆盖。
   *
   * 为什么也走"文件 + 时间戳"：窗口只能写 `see-now.json`，没有回调宿主的通道；
   * `gameModeAt` 让"同一个开关再点一次"也能被识别（跟 modeAt 一个道理）。
   *
   * 开关时只写 `note()`：贴在下一次工具结果里（零额外模型调用）。
   * 早一版会 `wakeWithRetry` 投一条真消息，用户否掉了 —— 开关一次就多一轮调用。
   */
  let lastGameMode = (() => { try { return Boolean(readTuning().gameMode); } catch { return false; } })();
  let lastGameModeAt = (() => { try { return readTuning().gameModeAt || 0; } catch { return 0; } })();
  /** 开游戏模式之前的节奏；`null` = 当前没被覆盖 */
  let paceBeforeGame = null;
  /**
   * 设置页「预设」那 4 个 n 选 1 的当前值（与 `window.py` 的推导同一条规则）：
   * `game` = 游戏模式、`text` = 读字幕模式（fps ≥ 2）、`off` = 关读字幕、`none` = 默认。
   */
  const presetOfTuning = (t) => {
    if (Boolean(t?.gameMode)) return 'game';
    if (t?.text?.enabled === false) return 'off';
    if ((Number(t?.text?.fps) || 1) >= 2) return 'text';
    return 'none';
  };
  const PRESET_NAME = { none: '无（默认）', game: '游戏模式', text: '读字幕模式', off: '关读字幕' };
  let lastPresetSeen = (() => { try { return presetOfTuning(readTuning()); } catch { return 'none'; } })();
  // 重启时游戏模式还开着：启动就该是覆盖态，并把"原来的档"记下来，关掉才还得回去
  if (lastGameMode) {
    paceBeforeGame = PACES[tuning.defaultPace] ? tuning.defaultPace : DEFAULT_PACE;
    paceMode = 'game-economic';
  }
  const gameWatcher = setInterval(() => {
    let t = null;
    try { t = readTuning(); } catch { return; }
    const on = Boolean(t.gameMode);
    const at = Number(t.gameModeAt) || 0;
    // 预设（设置页那 4 个 n 选 1）= gameMode / text.enabled / text.fps 的组合，
    // 任何一个变了都要给一条气泡，否则点「读字幕模式」「关读字幕」时窗口里没反应。
    const presetNow = presetOfTuning(t);
    const gameChanged = at !== lastGameModeAt || on !== lastGameMode;
    if (!gameChanged && presetNow === lastPresetSeen) return;
    lastPresetSeen = presetNow;
    if (gameChanged) {
      lastGameModeAt = at;
      lastGameMode = on;
      if (on) {
        if (paceBeforeGame === null) paceBeforeGame = paceMode;
        paceMode = 'game-economic';
      } else {
        paceMode = paceBeforeGame
          ?? (PACES[tuning.defaultPace] ? tuning.defaultPace : DEFAULT_PACE);
        paceBeforeGame = null;
      }
      // 循环是按节奏建的：换档要重建，否则唤醒间隔还是旧的
      try { if (loop) ensureLoop(boundSessionNow()); } catch (e) { log(`游戏模式重建循环失败：${e?.message ?? e}`); }
    }
    const PACE_CN = { calm: '省', normal: '常规', dense: '密', 'game-economic': '游戏' };
    const pc = PACES[paceMode] ?? {};
    const label = PACE_CN[paceMode] ?? paceMode;
    const name = PRESET_NAME[presetNow] ?? presetNow;
    const detail = presetNow === 'game'
      ? `节奏 → 游戏（切点门槛 ${pc.cutAbs ?? '?'} / 最多 ${pc.wakeGapSec ?? '?'} 秒一次）`
      : presetNow === 'text'
        ? `读字幕 2 fps；节奏恢复为 ${label}`
        : presetNow === 'off'
          ? `条带 OCR 已停；节奏 ${label}`
          : `读字幕 1 fps；节奏 ${label}`;
    // **只贴 note、不投消息**（2026-11-19 用户定）：投消息会起一轮模型调用，
    // 开关各一次就是两轮；note 贴在下一次工具结果里，零额外开销。
    /**
     * 预设改完要不要补「它不会开视觉」（2026-12-04 用户要求）。
     * 界面上的勾只说明值变了，说明不了「这档管的是视觉循环和读字」；视觉关着时尤其容易
     * 以为进了游戏模式 / 读字幕模式就会开视觉。所以**只有这两档**、且没在采集时，
     * note / 气泡 / 语音各补一句；无 / 关读字幕是复位和关掉，补了是啰嗦（用户实听后指出）。
     */
    const watching = (() => { try { return Boolean(runner.status()?.running); } catch { return false; } })();
    const hintVision = !watching && PRESET_WANTS_VISION.has(presetNow);
    const visionTail = hintVision ? '；预设不会自己开视觉，现在没在采集' : '';
    try {
      runner.note?.(`用户刚在悬浮窗把预设切成「${name}」：${detail}。`
        + (hintVision ? '预设只调视觉循环和读字，不会开视觉；现在没在采集，要 watch / 切视觉才生效。' : ''));
    } catch { /* 记不住也别炸 */ }
    // 窗口里也要看得见：写一条居中系统气泡（跟「关联会话已成功」同一条流）
    try { appendNotice(`预设：${name}（${detail}${visionTail}）`, boundSessionNow() ?? ''); } catch { /* 写不进窗口流也不能影响开关 */ }
    /**
     * 语音：预设改的是节奏 / OCR，界面没有可见变化 —— 和模式播报同一类，每次都报一句。
     * 提醒只跟「会让人以为要开视觉」的两档；`speakFixedLine` 一次只等一次重挂，两条按顺序进播放队列。
     */
    const presetLines = [PRESET_ANNOUNCE[presetNow]].filter(Boolean);
    if (hintVision) presetLines.push(PRESET_REMINDER);
    void speakFixedLine(presetLines, 'preset');
    log(`预设：${name}（节奏 ${paceMode}，读字幕 ${presetNow === 'off' ? '关' : `${Number(t.text?.fps) || 1} fps`}）`);
  }, 1500);
  gameWatcher.unref?.();
  disposers.push(() => clearInterval(gameWatcher));

  /**
   * 「检查当前选项是否生效」（2026-11-19 用户要求）：设置页里那颗胶囊按钮写 `checkAt`，
   * 宿主把**配置里的值**和**这次 apply 时真正用上的值**逐项比一遍，结果落成一条
   * 居中系统气泡（跟游戏模式开关同一条通道）。
   *
   * 为什么要这个按钮：节奏/清晰度/排布容差都是 apply 时读的，改完不重启就不会生效，
   * 但界面上看不出差别 —— 与其让用户猜，不如给个"现在到底用的是哪一档"的实测答案。
   */
  const PACE_NAME = { calm: '省', normal: '常规', dense: '密', 'game-economic': '游戏' };
  // 2026-12-03：`full` 不再"整条念"，叫「全文」会误导。
  // 2026-12-06：`reaction` 去掉陪看循环门槛后定名「简短正文」；`full` 定名「长文精炼」。
  const SPEAK_NAME = {
    off: '关',
    notify: '固定句提示',
    reaction: '简短正文',
    full: '长文精炼',
  };
  /** 朗读范围那一行。 */
  const speakScopeLine = (t) => {
    const scope = t.speakScope ?? 'off';
    return `朗读范围：${SPEAK_NAME[scope] ?? scope} ✓`;
  };
  let lastCheckAt = (() => { try { return readTuning().checkAt || 0; } catch { return 0; } })();
  const checkWatcher = setInterval(async () => {
    let t = null;
    try { t = readTuning(); } catch { return; }
    const at = Number(t.checkAt) || 0;
    if (!at || at === lastCheckAt) return;
    lastCheckAt = at;
    // **检查动作要自己把声音切到位**：重挂平时发生在"下一次工具调用"，而检查是定时器
    // 触发的；用户刚点完声音马上点检查，看到的会是旧适配器还挂着（2026-11-19 实报三连 ✗）。
    try { await syncProviderCredential(); } catch { /* 读不到就用现有的 */ }
    try { await ensureConfiguredVoice({ log }); } catch { /* 失败留给下面报 */ }
    const cfgPace = t.defaultPace ?? DEFAULT_PACE;
    const runPace = paceMode;
    const cfgQ = t.quality ?? DEFAULT_QUALITY;
    const runQ = defaultQuality;
    const cfgS = Number(t.packStretch) || 0;
    const runS = Number(runner.packStretch?.()) || 0;
    const okPace = cfgPace === runPace || (t.gameMode && runPace === 'game-economic');
    const line = (name, cfg, run, ok) => `${name}：配置 ${cfg} ／ 运行 ${run}${ok ? ' ✓' : ' ✗（重启 DSH 后生效）'}`;
    /**
     * 读字幕那一行：配置里写的 fps vs 文字流**运行中**的 fps。
     *
     * 这两者会不同步是正常的——`text.fps` 有 1.5 秒轮询热更新，但老宿主（没重启）
     * 不认识这个键，于是永远停在 1 fps，正好让 ✗ 指出来「要重启」。
     */
    const textLine = (tt) => {
      const cfgOn = tt?.text?.enabled !== false;
      const cfgFps = Number(tt?.text?.fps) || 1;
      let run = null;
      try { run = runner.textStatus?.() ?? null; } catch { run = null; }
      const cfgName = cfgOn ? `${cfgFps} fps` : '关';
      const runName = !run || run.enabled === false ? '关' : `${run.fps} fps`;
      return line('读字幕', cfgName, runName, cfgName === runName);
    };
    // 声音单独报：它是"选中了但没接上"最典型的一项（DeepSeek 缺 key、SAPI 缺组件、
    // edge-tts 缺 python），这三条都不该让用户自己去猜（2026-11-19 用户要求）。
    const voiceSource = configuredVoiceSource();
    const voiceHost = voiceSource?.kind === 'host' ? hostVoiceStatus() : null;
    // **必须按 spec 精确比对**：只看"总线上有没有适配器"会撒谎 —— 切到 DeepSeek 后
    // 旧的 edge-tts 可能还挂着（重挂发生在下一次工具调用），于是把别人的名字当成
    // "你选的这档已接上"（2026-11-19 实报：检查说已接上，其实没 key）。
    const voiceSpec = voiceSource?.kind === 'adapter' ? voiceSource.spec : null;
    const voiceAttached = attachedAdapters().map(String);
    const vName = voiceSpec ? String(voiceSpec).split(/[\\/]/).pop() : '';
    // 错误要跟 spec 对上：`lastVoiceError` 是全局最后一条，切过档之后会把上一个
    // 适配器的错误安到当前这个头上（2026-11-19 实报：edge-tts ✗（没有 DeepSeek key））。
    const vErr = lastVoiceErrorSpec() === String(voiceSpec) ? lastVoiceError() : null;
    const mine = voiceSpec ? voiceAttached.includes(String(voiceSpec)) : false;
    const others = voiceAttached
      .filter((x) => x !== String(voiceSpec))
      .map((x) => String(x).split(/[\\/]/).pop());
    const rawErr = lastVoiceError();
    const voiceLine = voiceSource?.kind === 'host'
      ? (voiceHost?.ok
        ? (voiceAttached.includes(HOST_VOICE_SPEC)
          ? `声音：DSH 内置（${voiceHost.voice}）已接上 ✓`
          : `声音：DSH 内置（${voiceHost.voice}）✗（没挂到声音总线：${vErr || '下一次朗读前会重挂'}）`)
        : `声音：DSH 内置 ✗（${vErr || voiceHost?.reason || '未接上'}）`)
      : !voiceSpec
        ? '声音：关 ✓'
        : (mine
          ? `声音：${vName} 已接上 ✓`
            + (voiceKeySource && vName.includes('deepseek') ? `（key 来源：${voiceKeySource}）` : '')
          : `声音：${vName} ✗（${vErr
            || (others.length ? `当前还挂着 ${others.join('、')}` : '未接上')}`
            + `${!vErr && rawErr ? `；最近错误：${rawErr}` : ''}）`);
    const text = '检查当前选项是否生效：\n'
      + line('节奏', PACE_NAME[cfgPace] ?? cfgPace,
        (PACE_NAME[runPace] ?? runPace) + (t.gameMode ? '（游戏模式覆盖中）' : ''), okPace)
      + '\n' + line('清晰度', cfgQ, runQ, cfgQ === runQ)
      + '\n' + line('排布容差', cfgS, runS, cfgS === runS)
      + '\n' + textLine(t)
      + '\n' + voiceLine
      + '\n' + speakScopeLine(t);
    try { appendNotice(text, boundSessionNow() ?? ''); } catch { /* 写不进也不能影响别的 */ }
    log(`检查选项：${text.split('\n').join(' | ')}`);
  }, 1500);
  checkWatcher.unref?.();
  disposers.push(() => clearInterval(checkWatcher));

  /**
   * **裸采集闲置自动收工**（2026-11-09 用户要求 S1）。
   *
   * 为什么需要它：`action:"start"` 只起采集、不建常驻循环，而收工线（`idleStopMin`）
   * 是常驻循环那条线的 —— 模型 `start` 完忘了 `stop`，ffmpeg 就一直抓到 DSH 退出。
   * 实测：2 分钟空转 1600+ 帧，屏幕一直被观看，却没有任何人在用那些帧。
   *
   * 判据在 `idle.js`（纯函数，带单测）：采集在跑、没有 loop、没有待取图、没有
   * `watch` 在等，且距「最后一次有人要用图」超过 `idleCaptureMin` → 收工。
   * 窗口里落一条居中 notice，用户知道"是它自己停的"。
   *
   * 每 30 秒看一次就够：这是分钟级的判断，查得勤只是白耗电。
   */
  const idleCaptureMin = Number(tuning.idleCaptureMin) || 0;
  if (idleCaptureMin > 0) {
    const limitMs = idleCaptureMin * 60_000;
    const idleTimer = setInterval(() => {
      try {
        const st = runner.status();
        const lp = loop?.state() ?? null;
        const idleMs = Number(st.sinceUseSec ?? 0) * 1000;
        if (!shouldIdleStop({
          running: st.running,
          loopActive: Boolean(lp && !lp.stopped),
          // 不看 `pending`：裸采集的队列永远是 1 张（没人取），拿它当占用信号就永远收不了工
          watching: st.watching,
          idleMs,
          limitMs,
        })) return;
        runner.stop();
        log(`画面闲置 ${idleCaptureMin} 分钟，自动收工（没有循环、也没有人取图）`);
        try {
          appendChat('notice', `画面闲置 ${idleCaptureMin} 分钟，已自动收工（要再看说一声）`);
        } catch { /* 写不进聊天记录不影响收工 */ }
      } catch (e) {
        log(`空闲收工判定出错：${e?.message ?? e}`);
      }
    }, 30_000);
    idleTimer.unref?.();
    disposers.push(() => clearInterval(idleTimer));
    log(`空闲自动收工：裸采集闲置 ${idleCaptureMin} 分钟就停（see-now.json 的 idleCaptureMin，0 = 关）`);
  }

  /**
   * 起循环（幂等，按会话）。
   *
   * **这是"看完一张就停"和"一直看下去"的分界线**：以前 `watch` 返回一张图就结束了，
   * 模型回完话自然收工。现在 watch 返回第一张图之后，插件自己接着跑，
   * 攒够下一张就叫醒模型 —— 直到用户关窗。
   *
   * **不接 `run.signal`**：那是单次调用的取消通知，挂上去等于"这一轮结束循环就死"
   * （实测表现就是"它答一句就没下文了"）。取消/超时在 `runner.watch()` 里自己判。
   *
   * **换会话要换循环**：`lastSessionId` 会被任何一个会话的 `session/event` 顶掉，
   * 沿用旧循环就会把话投到别的会话里（"我在这个窗口说话，另一个窗口回答"）。
   *
   * **owner 由调用方传入的优先**：`watch` 是阻塞的（15~40 秒），等它返回时
   * `lastSessionId` 可能已经被另一个会话的事件顶掉了。所以 `watch` 会在**开始等待前**
   * 把当时的会话 id 记下来传进来，而不是让这里现取（issue #1 的归属竞争）。
   */
  const ensureLoop = (owner = null, { listen = false } = {}) => {
    /**
     * **非实时的文件回放不起常驻循环。**
     *
     * 循环的意义是"实时源一直在产帧，攒够一张就叫你"。而 `source:"file"` 是调试用的：
     * 有限、放完就停，模型自己调 `watch` 就能一段段取完。给它起循环的后果是
     * 24 秒解出 1955 帧、刷出几十张图、把模型反复叫醒（社区实报）。
     */
    const st0 = runner.status();
    const finiteFile = st0?.lastSource?.kind === 'file' && st0?.lastSource?.realtime !== true;
    if (finiteFile) {
      if (loop) stopLoop('文件回放（有限，不需要循环）');
      loopScene = null;
      return null;
    }
    /**
     * 绑定的会话优先于一切：**这是"我在这个窗里说话，回答却跑到别的会话"的根**。
     * 以前这里取 `owner ?? lastSessionId`，而两者都会被别的会话的活动改写。
     */
    const sid = boundSessionNow() ?? owner ?? lastSessionId;
    // 模式和节奏都影响唤醒间隔，任一个变了都得重建循环
    const key = sceneMode ? 'scene' : paceMode;
    if (loop && !loop.stopped() && loop.state().session === sid && loopScene === key) return loop;
    if (loop) stopLoop(loop.state().session ? '换会话' : '重建');
    loopScene = key;
    loop = startLoop({
      ctx,
      sessionId: sid,
      getSessionId: () => lastSessionId,
      // 关窗后那一档每拍现取（设置卡改完下一拍生效）
      getOnWindowClose: () => onWindowCloseMode,
      // `rise` 档用：有料时自己把窗开回来（只有这一档允许）
      reopenWindow: () => openWindow({ log }),
      // 每拍现取窗口绑定：循环要**跟着换绑走**，不能停在起循环时的那个会话上
      // （2026-11-06 实报：换会话后循环还投旧会话，relay 又让着它 → 窗里打的话没人收）
      getTargetSession: () => boundSessionNow(),
      // **这条会话此刻是不是真的在跑回合**：决定用户插话走 steer 还是 followup。
      // 打在空闲会话上的 steer 会起一个空回合、立刻 blocked（见 deliveryMode 的注释）。
      turnRunning: (sid) => turnIsRunning(turnStates[String(sid ?? '')]),
      // 上一回合什么时候结束的：黑听「活跃对话」判定用（刚回合过 = 人还在旁边）
      lastTurnEndAt: (sid) => Number(turnStates[String(sid ?? '')]?.endedAt) || 0,
      runner,
      log,
      scene: sceneMode,
      // 只开耳朵起循环：必须在造循环时就定好模式（见 loop.js 的 startInListen 注释）
      listen,
      // 逐帧模式出图最密，4 秒是"一句短话念得完"的下限；
      // 常规按节奏走（normal 15 秒 / calm 30 秒）—— 8 秒一次太吵，实报过。
      wakeMinGapSec: sceneMode ? 4 : PACES[paceMode].wakeGapSec,
      // 收工线（叫醒次数上限 / 空闲分钟）可由 ~/.dsh/see-now.json 覆盖
      tuning,
      onStop: (reason) => {
        if (reason === 'window-closed') {
          /**
           * 兜底：`ears` / `rise` / `ghost` 三档下，窗没了**不等于**不看了。
           *
           * 正常路径上循环根本不会停（见 `loop.js` 的窗判定），所以这里只在竞态下
           * （比如这一拍刚好改了档）才会走到。绝不能 `hangUp()`：挂断之后
           * `watch` 会被硬闸拦成 `hung-up`，用户选的"留耳 / 隐身"就没意义了。
           */
          if (onWindowCloseMode !== 'stop') {
            try { runner.stopVision('用户关窗'); } catch { /* 已经停了 */ }
            return;
          }
          // 用户关窗 = 不看了。**落进待领说明**，下一次工具结果带走。
          // 不能写 chat.jsonl：窗已经关了，那条流没人看，模型也拿不到 ——
          // 实测会连写两条，而模型还在说"我还在看"。
          try { runner.note(HANGUP_NOTE); } catch { /* 记不住也要停 */ }
          // **必须用 hangUp 而不是 stop**：stop 只是停采集，下一条 watch 会立刻
          // 重启并把窗重新开起来 —— 用户体感是"关掉又弹出来，只能卸载插件"。
          try { runner.hangUp(); } catch { /* 已经停了 */ }
          return;
        }
        try { runner.stop(); } catch { /* 已经停了 */ }
      },
    });
    log(`常驻循环已启动（会话 ${sid ?? '未知'}）`);
    return loop;
  };

  /**
   * **窗开着、但没人在采集时的收话器。**
   *
   * `chat.jsonl` 本来只有两个消费者：阻塞的 `watch()`（`enterChatWait`）和常驻循环。
   * 从左上角入口直接开窗、还没开始看东西的时候，这两条都不在 —— 用户打的字写进了
   * 文件却没人读，表现就是"我在窗里说话了，它一动不动"（社区 2026-11-03 同款）。
   *
   * 这里补第三个消费者：只把**用户刚打的**那几条投给绑定会话，并叫醒它。
   * 四条护栏：
   *   - 有常驻循环 / 有阻塞等待时**必须让开** —— 共享 watcher 是消费型通道，抢一次就吃掉；
   *   - 窗没开着就不读（没人会往里写）；
   *   - 拿不到会话 id 就等下一拍（插件刚起时 `session/event` 可能还没来过）；
   *   - **启动时先补投"没人回过的用户消息"** —— 见 `replayUnanswered()`。
   *
   * 投递结果一律写 `~/.dsh/see-now/relay.log`：这条链在模型看不见的地方，
   * 没有落盘日志的话，"打了字没反应"就只能靠猜（2026-11-05 实报）。
   */
  const relayLog = (line) => {
    try {
      const path = join(chatDir(), 'relay.log');
      mkdirSync(dirname(path), { recursive: true });
      let old = '';
      try { old = readFileSync(path, 'utf8'); } catch { /* 第一次写 */ }
      if (old.length > 65536) old = old.slice(-32768);
      writeFileSync(path, `${old}${new Date().toISOString()} ${line}\n`, 'utf8');
    } catch { /* 记不了也不能挡住投递 */ }
  };

  /**
   * 已经投过的条目（按 `at` 毫秒时间戳去重）—— 集合本体在 `chat.js`，三个消费者共用。
   *
   * 为什么必须共享：插件重载（停用/启用、换版本）时启动补投会把同一句再投一遍。
   * 以前这份集合只属于 relay，于是**watch 截断出图那条路吃掉的消息没有记录**，
   * 重启后 `replayUnanswered()` 把它当"没人回"再投一次（2026-11-08 实报）。
   * 现在 `runner.js` / `loop.js` 投完也会 `markRelaySeen()`。键用 `at`，
   * 它是窗口写盘时打的，同一条消息在文件里只会有一个值。
   */
  const relayDeliver = async (entry, source) => {
    const clean = String(entry?.text ?? '').trim();
    if (!clean) return false;
    const key = String(entry?.at ?? '');
    if (key && relaySeenHas(key)) { relayLog(`skip(${source}): 已经投过 ${key}`); return true; }
    const sid = boundSessionNow() ?? lastSessionId;
    if (!sid) { relayLog(`skip(${source}): 没有会话 id`); return false; }
    noteInterjected(clean);
    /**
     * **只有目标会话真的在跑回合时才 `steer`**（用户自己打的字本来是要插话的）。
     *
     * 打在空闲会话上的 steer，宿主会起一个空回合、随即 `blocked`：话到不了模型，
     * 可是 `agent.steer()` 不抛、`wakeSession()` 回 `ok:true` —— 窗口显示「已送达」、
     * relay.log 写 `ok`，用户那边什么都没发生（2026-11-08 实报「已阻止」）。
     * 判据见 `deliveryMode()`；`followup` 落在空闲会话上就是正常起一轮。
     */
    const mode = deliveryMode({ running: turnIsRunning(turnStates[sid]) });
    const steer = mode === 'steer';
    /**
     * 2026-11-26 用户要求：浮窗消息要在 DSH 主窗显示成**用户的聊天气泡**。
     *
     * 之前是一条 `source.kind:"see-now"` 消息，DSH 把它渲染成「收到执行请求」触发卡，
     * 不带用户气泡、引用也不按 Markdown 渲染。现在拆两条：
     *   ① 用户消息（`source.kind:"user"`）→ 主窗用户气泡、引用块正常渲染；
     *   ② 为什么必须用 `say` 回的说明（`see-now`）→ 仍然是触发卡，但只有它进卡。
     * 两条都投失败才算失败；说明那条失败时用户话已经进了会话，不能把回执标成失败。
     *
     * **例外（`.34`）**：② 只在 `steer`（原话是插进正在跑的一轮）时投，而且用 `steer`；
     * `followup`（从空闲起一轮）不投 —— 否则它会排队，几分钟后变成一张旧卡片（见下面那段）。
     */
    const relayed = await loadRelayImages({ ctx, text: clean, log });
    // 纯图补一行 `[图片]`（`.34` 回退 `.33` 的留空）：图在前、这行在后当图注，可搜可引用
    const sendText = relaySendText({ text: relayed.text, images: relayed.images, fallback: clean });
    const saidForInstruction = relayed.text || (relayed.images.length ? '[图片]' : clean);
    const r = await wakeWithRetry({
      ctx, sessionId: sid, text: sendText, images: relayed.images,
      sourceKind: 'user', log, steer,
    });
    if (!r?.ok) {
      relayLog(`FAILED(${source}) -> ${sid}: ${r?.reason ?? 'unknown'} | ${clean.slice(0, 80)}`);
      // 三态（2026-12-24）：flush-failed / queued / timeout 是「结果待核」不是失败；
      // 其余才是确定没投出去。两条路都不标 relay-seen（unknown 留给重载按 at 补投对账）。
      const outcome = deliveryOutcome(r);
      markDelivered(key, outcome.state, outcome.reason);
      return false;
    }
    /**
     * **说明那条只在 steer 时投，而且用 steer 立刻 splice**（`.34`）。
     *
     * 两条消息里宿主只 splice 一条：第二条如果走 followup，会被排到空闲才拼进会话 ——
     * 用户几分钟后突然收到一张「先说话，再干活」的旧卡片（23:04、23:29、23:39 各一次）。
     * 反过来，从空闲开始的那一轮里，用户消息已经起了新回合，说明没有额外价值（`.31`
     * 起正文也会镜像进浮窗）—— 所以 followup 场景直接不投。
     */
    const r2 = steer ? await wakeWithRetry({
      ctx, sessionId: sid,
      text: relayInstruction(saidForInstruction, { at: key ? Number(key) : null }),
      log, steer: true,
    }) : { ok: true, skipped: 'idle' };
    if (!r2?.ok && steer) relayLog(`warn(${source}): 说明那条没投进去：${r2?.reason ?? 'unknown'}`);
    markRelaySeen(key);               // 重启补投不许再投同一句
    markDelivered(key, 'delivered');  // 窗口把「发送中」换成「已送达」
    // via 写进日志：下次"投了却没反应"时，第一眼就能看出走的是插话还是排队
    relayLog(`ok(${source},${r?.via ?? mode}) -> ${sid}: ${clean.slice(0, 80)}`);
    return true;
  };

  /**
   * **启动时补投**：从文件末尾往回找，最后一个 assistant/meta 之后的所有 user 条目
   * 都是"写进去了但没人回过"的。
   *
   * 为什么需要它：插件 apply 时共享 watcher 会把偏移量 prime 到文件末尾，于是
   * **DSH 重启那几十秒里打的字**（插件还没起来）永远没人读（2026-11-05 实报：
   * 用户重启完就打了一句，正好落在 prime 之前）。只补投 10 分钟内的，避免把
   * 上次陪看的旧话翻出来重投。
   */
  const replayUnanswered = () => {
    let raw = '';
    try { raw = readFileSync(join(chatDir(), 'chat.jsonl'), 'utf8'); } catch { return []; }
    return pendingStartupEntries(raw, { cutoff: Date.now() - 10 * 60 * 1000 });
  };

  let relayBusy = false;
  let relayStarted = false;
  let relayLastError = '';
  let relayLastErrorAt = 0;
  const relayTick = async () => {
    // 感官状态每拍跟一遍（变了才写盘）：窗口那行灯的真相在这里
    try { syncFocus(); } catch { /* 状态同步不能挡住投递 */ }
    if (relayBusy) return;
    // 有常驻循环时由循环投（同一个消费型 watcher，抢着读会互吃）。
    // **但循环没有可投递会话时要让 relay 接管**：否则窗口没绑定时，窗里打的话
    // 既进不了循环（没目标）也没人 relay —— 静默丢掉（2026-11-06 实报的那类丢话）。
    if (loop && !loop.stopped() && loop.hasTarget?.() !== false) return;
    if (chatWaiterCount() > 0) return;
    if (!windowAlive()) return;
    if (!(boundSessionNow() ?? lastSessionId)) return;
    relayBusy = true;
    try {
      if (!relayStarted) {
        relayStarted = true;
        const stale = replayUnanswered();
        relayLog(`startup: 补投 ${stale.length} 条`);
        for (const entry of stale) await relayDeliver(entry, 'startup');
        // 补投之后再把 watcher prime 到末尾，否则同一句会被投两遍。
        // **注意 API**：`chatWatcherShared()` 返回的就是 poll 函数本身，不是对象
        // （`chat.js` 里 `makeChatWatcher` 直接 `return function poll()`）。
        try { chatWatcherShared()(); } catch { /* 第一次 prime 失败，下一拍再试 */ }
        return;
      }
      const said = chatWatcherShared()()
        .filter((e) => isFloatUserEntry(e) && String(e?.text ?? '').trim());
      for (const item of said) {
        const ok = await relayDeliver(item, 'chat');
        if (!ok) break;
      }
    } catch (e) {
      const message = String(e?.message ?? e);
      // 每 700ms 一拍，同一个错误刷屏只会把真原因埋掉 —— 一分钟一条。
      if (message !== relayLastError || Date.now() - relayLastErrorAt > 60_000) {
        relayLastError = message;
        relayLastErrorAt = Date.now();
        relayLog(`error: ${message}`);
      }
    } finally {
      relayBusy = false;
    }
  };
  /**
   * **感官状态**（2026-11-06 用户要求）：主窗标题栏分割线下面那行固定小字。
   *
   * 只写两轴，**四态由窗口自己组合**（2026-11-09 用户要求细分）：
   *   state = live   = 循环在跑 / 采集在出帧 → 视觉开着
   *   state = listen = 循环进了只听模式（采集停了，窗口里的字还收得到）→ 只有耳朵
   *   state = off    = 没起循环 → 都没开
   *   audio = 声学侧车活着（转写没暂停）→ 耳朵开着
   *
   * 窗口那边四态：视觉+听觉=绿「实时视觉 + 听觉」/ 只有视觉=橙「仅开启视觉」/
   * 只有听觉=蓝「仅开启听觉」/ 都没有=灰「未启用感官聚焦」。
   * 拆成两轴而不是写四个 state，是因为"戴着耳朵但没在看"和"循环在听"本来就是两回事
   * （仅监听时视觉停了，耳朵不一定开）。
   *
   * 写 `~/.dsh/see-now/focus.json`。**每次变化才写**：窗口 250ms 轮询 mtime，
   * 每拍都写会白白让它重画。文件超过几秒没更新，窗口按 off 处理
   * （DSH 关了 / 插件卸了，别一直亮着绿灯骗人）。
   */
  const focusPath = () => join(chatDir(), 'focus.json');
  let focusSignature = '';
  let focusWrittenAt = 0;
  const syncFocus = () => {
    try {
      const s = runner.status();
      const lp = loop?.state() ?? null;
      const listen = lp && !lp.stopped && lp.mode === 'listen';
      /**
       * **采集在出帧就算实时视觉**，不能只看常驻循环：`start` 只起采集、不建循环；
       * 阻塞式 `watch` 也要等第一张图才调 `ensureLoop()` —— 这两段里画面已经在流，
       * 窗口却还是灰灯（2026-11-07 实报：说「录屏开了」之后几十秒都显示未启用）。
       */
      const capturing = Boolean(s.running && s.frames > 0);
      const vision = Boolean((lp && !lp.stopped && !listen) || (capturing && !listen));
      const audio = Boolean(s.listen?.enabled && !s.listen?.paused);
      const state = listen ? 'listen' : (vision ? 'live' : 'off');
      const sig = `${state}|${audio}`;
      const now = Date.now();
      // **状态没变也要定期重写**：窗口把"文件太久没动"当成"插件不在了"（灰灯），
      // 只写变化的话，稳定运行时反而会被判成离线（2026-11-06 实踩）。
      if (sig === focusSignature && now - focusWrittenAt < 3000) return;
      focusSignature = sig;
      focusWrittenAt = now;
      mkdirSync(chatDir(), { recursive: true });
      writeFileSync(focusPath(), JSON.stringify({
        state, vision, audio, listen, at: now,
      }), 'utf8');
    } catch { /* 状态写不进去不能影响任何功能 */ }
  };

  const relayTimer = setInterval(() => { relayTick().catch(() => {}); }, 700);
  disposers.push(() => clearInterval(relayTimer));

  /**
   * 把"待领的说明"（挂断那一条）贴到工具结果最前面。
   *
   * 取完就没了 —— 同一句话不该每一轮都念一遍。这也解释了为什么不能写进 chat.jsonl：
   * 窗关掉之后那条流没人看，模型也拿不到（实测它继续调 watch，还说"我还在看"）。
   */
  const withPendingNote = (value) => {
    let note = null;
    try { note = runner.takeNote(); } catch { note = null; }
    if (!note || !value || typeof value !== 'object') return value;
    const text = typeof value.text === 'string' ? value.text : '';
    return { ...value, text: text ? `${note}\n\n${text}` : note };
  };

  const toolObj = {
    ...seeNowToolSpec(),
    async execute(args = {}, run = {}) {
      // 第二个参数是宿主的 `ToolRunContext`：`signal` 是"这一轮被取消了"的唯一通知。
      // 它只交给**阻塞等待**（watch）；常驻循环不挂它，理由见 ensureLoop。
      const out = await toolObj.route(args, run);
      // 切模式那句话只带一次：模型要立刻知道"从现在起一张图一个画面"，
      // 但下一轮还念一遍就变成噪音了。
      const noted = pendingModeNote && out && typeof out.text === 'string'
        ? { ...out, text: `${pendingModeNote}\n\n${out.text}` }
        : out;
      pendingModeNote = '';
      /**
       * **`say` 没有窗可投时必须当面说**（`ears` / `ghost` 档关窗后就是这种状态）。
       *
       * 气泡挂在窗上：窗没开，这句话只有会话记录里留着 —— 模型不说"用户看不到"，
       * 用户就只会觉得"它怎么不吭声"，而模型还以为自己说过了。
       * 判据放在 `execute` 这层：`route` 里有二十多个 return，逐个挂必然漏。
       */
      const said = args?.say ? String(args.say).trim() : '';
      const sayNoWindow = said && !windowAlive()
        ? '\n\n（**窗没开着**：这句 `say` 没有气泡可投 —— 用户看不到，只有会话记录。'
          + '要让他看见就先把窗开回来。）'
        : '';
      const finalOut = sayNoWindow && noted && typeof noted.text === 'string'
        ? { ...noted, text: `${noted.text}${sayNoWindow}` }
        : noted;
      /**
       * **交付完再决定要不要省老图**（2026-11-27，`.41`）。只排一个 `setTimeout(0)`、
       * 同会话 30 秒一次，**绝不在交付路径上等** —— 重放会话日志要几十到几百毫秒，
       * 模型拿到图的时间不能受它影响。
       *
       * 会话 id 在这一刻同步定下来（`run.agent.id` 就是 SessionId）：留到定时器里现取，
       * `watch` 阻塞期间别的会话调一次工具就能把它改掉，于是省错会话。
       */
      if (Array.isArray(finalOut?.images) && finalOut.images.length > 0) {
        try { offload.afterDelivery(run?.agent?.id ?? null); } catch { /* 省略绝不能挡住交付 */ }
      }
      return toLosslessJson(withPendingNote(finalOut));
    },

    async route(args = {}, run = {}) {
      let action = String(args.action ?? 'watch').toLowerCase();
      /**
       * 「屏幕读取总开关关着」的**统一拒法**。
       *
       * 四句话都要说到：不是故障、重试没用、**你没有权限打开它**、能打开的是用户自己。
       * 少了第三条，模型会去翻别的 action 找绕过的路（`window show` / `region`），
       * 而那些路也全过不去 —— 闸在 `runner` 的 `guardReason` 里，比它们都早。
       *
       * 注意：`say` 不在这里拦。说不出话比说错话更糟 —— 用户关了屏幕读取，
       * 不代表他不许模型回话。
       */
      const disabledByUser = (detail) => ({
        text: `用户关掉了「屏幕读取」总开关，${detail}\n`
          + '**这不是故障**，也不要重试、更不要换参数绕开 —— 闸在你调不动的层。\n'
          + '能打开它的只有用户自己：悬浮窗 →「本插件设置」→「屏幕读取」。\n'
          + '想继续看就直接请他打开；在那之前别再说"我在看着你"。',
        meta: { ok: false, reason: 'disabled-by-user', enabled: false },
      });
      /**
       * **感官模式**（2026-11-09 用户要求「三种模式各有入口」）：
       *   mode:"both"   = 视听都开：要画面，也起耳朵
       *   mode:"vision" = 只看：要画面，不起耳朵（橙色「仅开启视觉」）
       *   mode:"audio"  = 只听：不看图，等价于 action:"listen"
       *
       * 前两档会写回 `~/.dsh/see-now.json` 的 `mode`，重开 DSH 沿用；
       * `audio` 是一次性动作，不落盘。老写法 `audio:false` 等价于 `mode:"vision"`。
       */
      const rawMode = typeof args.mode === 'string' ? args.mode.trim().toLowerCase() : '';
      if (rawMode && !['both', 'vision', 'audio'].includes(rawMode)) {
        return {
          text: `mode 只能是 "both"（视听都开）/ "vision"（只看）/ "audio"（只听），收到的是「${args.mode}」。`,
          meta: { ok: false, reason: 'bad-mode' },
        };
      }
      let modeArg = rawMode;
      if (!modeArg && typeof args.audio === 'boolean') modeArg = args.audio ? 'both' : 'vision';
      if (modeArg === 'audio') {
        // 只听：走 listen 那条路（停画面、留耳朵、循环进 listen 模式）
        action = 'listen';
      } else if (modeArg) {
        runner.setMode(modeArg);
        saveModePref(modeArg);
      }

      /**
       * **哪个会话驱动这扇窗，绑定就归谁**（2026-12-06 格定）。
       *
       * 入口按钮（`src/open-window.js:96-103`）早就是这个逻辑：从哪个会话点开窗，就把
       * `see-now.json` 的 `session` 写成它。工具这边漏了同一个动作 —— 于是 DSH 重启之后
       * 会话 id 变了、绑定还指着重启前那个，新会话的 `say` 被「别的会话」的闸静默丢掉
       * （2026-12-06 实测：`chat.jsonl` 里查不到那句，`quiet-until.json` 也没写）。
       *
       * 判据在 `src/binding.js`（纯函数）：只有 `watch` / `start` / `listen` /
       * `window show:true` 这几种"由它驱动窗"的动作才抢，且窗没被别的会话用着。
       */
      const callerSid = String(run?.agent?.id ?? '').trim();
      if (callerSid) {
        const lpNow = loop?.state?.() ?? null;
        const boundNow = boundSessionNow();
        if (shouldAdoptBinding({
          action,
          show: args.show,
          caller: callerSid,
          bound: boundNow,
          loopRunning: Boolean(lpNow?.running),
        }) && sessionExists(callerSid)) {
          const wrote = writeBoundSession(callerSid, { log });
          if (wrote.changed) {
            // 2 秒缓存就地更新：否则同一轮里紧接着的 `say` 还按旧绑定判，会继续被丢
            boundAt.sid = callerSid;
            boundAt.at = Date.now();
            log(`绑定会话改成调用方：${callerSid}`);
          }
        }
      }

      // **每次调用都检查一遍声音**：改了 voice.json / tts.json，下一句就生效，不用重启宿主。
      // 代价是一次 stat —— 挂载状态没变时 ensure 立刻返回，不会重复 import。
      await syncProviderCredential();
      await ensureConfiguredVoice({ log }).catch(() => { /* 声音永远不该挡住看屏幕 */ });
      // 重启播报的 wav 也要跟着当前档走（切完档，下一次看屏幕调用就换成新嗓子）
      void ensureRestartBye({ log });

      // **`say` 的唯一入口**，在**任何采集动作之前**处理。
      //
      // 两件事必须同时发生，所以只能有一处：
      //   ① 写盘 + 发声（`appendSpoken`）—— 窗口里有字、嘴里有声，缺一个就是 bug；
      //   ② 撤掉"你还没回用户"的待回执 —— 说了话就等于回了。
      //
      // 以前这两件事写在 `runner.watch()` 里，于是 `peek` 带 `say` 时既不发声也不清待回执
      // （实测：peek 回了话，下一轮还在念"你还没回"）。放在这里所有 action 都覆盖到。
      const said = args.say ? String(args.say).trim().slice(0, 3000) : null;
      /**
       * 气泡里**不显示语音标记**（2026-11-20）：`〔…〕` / `【…】` 是给朗读的重读标记，
       * `‖` 是换气口、`~` 是拖音——它们只在合成时有用，落到气泡里就是噪音。
       * 朗读那一路仍然用原文（标记要留给适配器）。
       */
      const saidShown = said
        ? said.replace(/[〔【]([^〕】]*)[〕】]/g, '$1').replace(/[‖~]/g, '')
        : null;
      /**
       * 绑了会话时，**别的会话的 `say` 不许进这个窗** —— 否则窗里又会混进别处
       * 正在进行的对话。调用方会话从 `run.agent.id` 取（`ToolRunContext` 带 agent）；
       * 真拿不到就照旧写 —— 宁可多一句，也不要静默吞掉模型的话。
       */
      const callerSession = run?.agent?.id ?? null;
      const boundNow = boundSessionNow();
      const sayAllowed = Boolean(said)
        && (!boundNow || !callerSession || callerSession === boundNow);
      if (sayAllowed) {
        /**
         * `say` 也跟「朗读范围」（2026-12-06 用户定）：它原来是上游的「唯一看得见也听得见的话」，
         * 本仓后来加的朗读范围没管到它，于是选了「固定句提示」照样念正文。
         *
         * - `off`：不念；
         * - `notify`：念固定句（`NOTIFY_VARIANTS` 本来就是「我发了消息，你看一眼」，
         *   对 say 也成立——第一版我误以为是系统通知，改错了，用户指出来）；
         * - `reaction` / `full`：念正文（say 本来就是模型主动说的短句）。
         *
         * 气泡永远写正文，只是出声内容按档位换。
         *
         * **朗读传原文 `said`，不是气泡用的 `saidShown`**（2026-12-12 修）：气泡剥掉标记是
         * 为了不显示噪音，但适配器要靠 `【…】` / `〔…〕` 才知道重读哪几个字、`‖` / `~` 是
         * 换气与拖音 —— 拿剥过的文本去合成，这些表演标记全丢。`saidShown` 是 2026-12-06
         * 那次「say 跟范围」写进来的，和 2026-11-20 「气泡剥、朗读用原文」的口径相反。
         */
        const sayScope = speakScopeNow();
        if (sayScope !== 'off') {
          void speakFixedLine(sayScope === 'notify' ? notifyLine() : said, 'say');
        }
        try { appendSpoken('assistant', saidShown ?? said, { speak: false }); } catch { /* 写不进不影响看屏幕 */ }
        clearInterjected();
      } else if (said) {
        log(`别的会话（${callerSession}）的 say 没写进窗：这个窗绑的是 ${boundNow}`);
      }

      /**
       * 模式开关（粘性）。
       *
       * 变了就必须**把管线拆掉重开**：`maxFrames` / `strategy` 是建管线时定死的参数，
       * 运行中改不了。同时把循环也重建一次 —— 唤醒间隔跟着模式走
       * （逐帧 4 秒 / 常规 8 秒），不重建的话切过去还是旧节奏。
       */
      let modeNote = '';
      if (typeof args.scene === 'boolean' && args.scene !== sceneMode) {
        sceneMode = args.scene;
        try { runner.stop(); } catch { /* 没在跑 */ }
        stopLoop('换模式');
        loopScene = null;
        modeNote = sceneMode
          ? '已切到**逐帧模式**：每换一次场景给你一张满幅图（一张图 = 一个画面）。'
            + '只在演示/逐场景播报时用；说完话接着调 watch，换场景时我会叫你。'
          : '已切回**常规模式**：一张图装几帧、攒够才发。';
        log(modeNote.replace(/\*\*/g, ''));
        pendingModeNote = modeNote;
      }

      /**
       * 节奏（粘性）。**这是"太密了 / 省点钱"唯一真正生效的入口。**
       *
       * 光靠模型在 `say` 里答应没用 —— 出图频率和唤醒间隔都是插件参数，
       * 不改参数就是不改行为。所以听到"慢一点 / 省点钱"就传 `pace:"calm"`。
       */
      let wantPace = args.pace ? String(args.pace).toLowerCase() : null;
      // 旧名兼容：`action` 曾短暂用过，收到就走新档
      if (wantPace === 'action') wantPace = 'game-economic';
      if (wantPace && PACES[wantPace] && wantPace !== paceMode) {
        paceMode = wantPace;
        try { runner.stop(); } catch { /* 没在跑 */ }
        stopLoop('换节奏');
        loopScene = null;
        const t = {
          calm: '已切到**省电节奏**：20 分以上才算换画面，最多 30 秒叫你一次。',
          normal: '已切回**默认节奏**：12 分算换画面，最多 15 秒叫一次。',
          dense: '已切到**灵敏节奏**：7 分就算换画面，最多 8 秒叫一次（费钱，只在演示/逐帧时用）。',
          'game-economic': '已切到**动作节奏**：80 分以上才算换画面，出帧按"攒够 30 秒运动量"算，'
            + '最多 20 秒叫一次，每张图最多 8 帧（全屏游戏/高速画面用，信息量比 normal 少）。',
        }[wantPace];
        pendingModeNote = [t, pendingModeNote].filter(Boolean).join('\n\n');
        log(t.replace(/\*\*/g, ''));
      }

      /**
       * `repeat` — 重读最近一条**被精炼掉**的长文。
       *
       * 用户 2026-12-03 的定义：「把前面的话全部读出来」通常指被省略的那条长文，
       * 不是"最近一条回复"。所以队列里只有真的被精炼过的消息，短回复不进来。
       * 不进采集、不看屏幕总开关：这是一次朗读请求；实际出声排在回合结束（见 `pendingReplay`）。
       */
      if (action === 'repeat') {
        const back = Math.max(1, Math.min(MAX_CONDENSED, Math.floor(Number(args.rounds) || 1)));
        const caller = run?.agent?.id ?? null;
        const bound = boundSessionNow();
        if (bound && caller && caller !== bound) {
          return { text: `这个窗绑的是 ${bound}，不是当前会话；不重读别的会话的正文。` };
        }
        const pool = condensedReplies.filter((e) => !caller || !e.sid || e.sid === caller);
        const hit = pool[pool.length - back];
        if (!hit) {
          return {
            text: pool.length
              ? `只记着 ${pool.length} 条被精炼的长文，没有第 ${back} 条。`
              : '还没有被精炼掉的长文可重读（短回复本来就会整条念，不在此列）。',
          };
        }
        pendingReplay = { sid: caller, text: hit.text, at: Date.now() };
        log(`repeat：排队重读第 ${back} 条精炼正文（${hit.text.length} 字）`);
        return {
          text: `会在这一轮结束后重读第 ${back} 条被精炼的原文（${hit.text.length} 字）。`
            + '这一轮不用再把全文复述一遍。',
          meta: { action, rounds: back, chars: hit.text.length },
        };
      }

      if (action === 'watch') {
        /**
         * 总开关关着时**在入口就拦**：不解析 src、不碰采集、不开窗。
         *
         * `runner.watch()` 里还有一道 `guardReason` —— 那道是底线（任何调用路径都过不去），
         * 这道是为了不白跑半截（srcOf 报错、region 落盘这些副作用都不该发生）。
         */
        if (!runner.enabled()) return disabledByUser('现在不许采集屏幕。');
        // **循环的 owner 必须在等待开始前锁定**。`runner.watch()` 会阻塞 15~40 秒，
        // 这期间任何会话的 `session/event` 都会改写 `lastSessionId`；等它返回再
        // `ensureLoop()` 现取，就会把后续唤醒投到"等待期间最后说话的那个会话"去
        // （issue #1 的复现：watch 在 A 会话发起，结束后循环绑到了 B）。
        // 绑了会话时这一条不再看 `lastSessionId`：目标就是那个会话，没有第二种可能。
        const ownerAtStart = boundSessionNow() ?? lastSessionId;
        /**
         * region 的三个入口，优先级从高到低：
         *   1. `region:"off"` —— 取消（存的那块一起删掉）
         *   2. `region:"x,y,w,h"` —— 这一次用这块（`srcOf` 负责校验和报错）
         *   3. 都没传 —— 用用户上次框好的那块（`~/.dsh/see-now/region.json`）
         *
         * 第 3 条是这次的重点：**模型不该被要求记住四个数字**。用户框一次，之后
         * 每轮 `watch` 自动就是那块。
         */
        const subtitleMode = String(args.preset ?? '').toLowerCase() === 'subtitle';
        const rawRegion = typeof args.region === 'string' ? args.region.trim() : '';
        const regionOff = /^(off|none|clear)$/i.test(rawRegion);
        const built = srcOf(regionOff ? { ...args, region: undefined } : args);
        if (built.error) return { text: built.error, meta: { ok: false, reason: built.reason ?? 'bad-region' } };
        /**
         * 字幕带要裁哪一块：**框了字幕行就按框**（`text.region`，屏幕物理像素），否则按
         * 整屏底部 16%。只在整屏源认框 —— 窗口 / 文件 / obs / camera 的帧坐标不是屏幕坐标，
         * 与文字流那条 `regionAllowed` 同口径（`src/text-stream.js:363`）。
         *
         * `fallback` 一起传：框换算不出 / 帧内太矮时由管线退回它，并把原因写进 `sheet.bandNote`。
         */
        let subtitleBand = SUBTITLE_BAND;
        if (subtitleMode && (!built.src || built.src.kind === 'screen')) {
          let boxed = null;
          try { boxed = readTuning().text?.region ?? null; } catch { /* 读不到就按默认带 */ }
          if (boxed && typeof boxed === 'object') subtitleBand = { region: boxed, fallback: SUBTITLE_BAND };
        }
        const src = built.src;
        const stickyRegion = regionOff ? null : (rawRegion ? undefined : loadRegion());
        if (regionOff) clearRegion();
        // 变了一次说一次：模型要知道自己现在只看这一块，也得知道已经回到整屏
        const regionKey = regionText(stickyRegion ?? src?.region ?? null);
        if (regionKey !== lastRegionKey) {
          lastRegionKey = regionKey;
          pendingModeNote = [
            regionKey
              ? `现在只抓屏幕上的 **${regionKey}** 这一块（屏幕物理像素）—— 画面之外的东西你看不到，`
                + '也不要假设整屏发生过什么。'
              : '已经回到**整屏**，不再只抓那一块。',
            pendingModeNote,
          ].filter(Boolean).join('\n\n');
        }
        // **封顶必须小于宿主给这个工具的 timeoutMs**（见 tool-spec）：工具自己挂得比
        // 宿主的死线还久，到点就不是"返回一张图"，而是整条调用被 abort（还会顺带 abort signal）。
        const seconds = Math.min(
          Number(args.seconds) > 0 ? Number(args.seconds) : DEFAULT_BLOCK_SEC,
          MAX_BLOCK_SEC,
        );
        const requestedMinFrames = Number(args.minFrames) > 0 ? Number(args.minFrames) : 1;
        // **逐帧模式和 minFrames 互斥**：逐帧一张图就 1 帧，`minFrames > 1` 永远等不满，
        // 会一路等到超时再报"画面没变"——那是假故障。让 minFrames 让路（它只是
        // "别给我太碎的图"，而逐帧本来就要碎），并把这句说出去，别让人以为设了 5 就真有 5。
        const minFrames = sceneMode ? 1 : requestedMinFrames;
        if (sceneMode && requestedMinFrames > 1) {
          pendingModeNote = [
            `逐帧模式下每张图只有 1 帧，\`minFrames: ${requestedMinFrames}\` 这条路上不生效（已按 1 处理）。`
            + '要按帧数攒图，先 `see_now({scene:false})`。',
            pendingModeNote,
          ].filter(Boolean).join('\n\n');
        }
        if (src?.kind) lastSrcKind = src.kind;
        const r = await runner.watch({
          seconds,
          minFrames,
          src,
          // 存下来的那块（undefined = 这次没提，保持原样；null = 显式取消）
          region: regionOff ? null : stickyRegion,
          quality: args.quality ? String(args.quality).toLowerCase() : (subtitleMode ? 'ultra' : defaultQuality),
          // 逐帧模式：一张图一帧 + 档位固定 1（铺满）；常规按节奏定切点门槛。
          // 参数变了 runner 会自己重开管线。
          opts: {
            ...(sceneMode ? SCENE_OPTS : {}),
            /**
             * 档位自带的管线覆盖（`action` 用：积分阈值、每张帧数、兜底间隔…）。
             *
             * **必须排在字幕带之前**：`normal` 档带着 `floorGapK: 2`，压在字幕带后面
             * 会把「1.5 秒密采样」顶回「2~20 秒兜底」——离线 `sim.mjs` 直接传
             * `--floorGapK=0`，所以离线对得上、线上对不上（2026-11-06 真机才暴露）。
             * 逐帧模式不吃这套 —— 它自己已经定死了 maxFrames/strategy。
             */
            ...(sceneMode ? {} : (PACES[paceMode].pipeline ?? {})),
            // 字幕带：只出底部那一条，最多 4 条一张（竖着叠，上=早）。
            // 放在档位之后 = 字幕带的采样口径压过档位，这就是它该有的优先级。
            ...(subtitleMode ? {
              band: subtitleBand,
              maxFrames: SUBTITLE_MAX_FRAMES,
              /**
               * **字幕带没有"切点"可言**：字一换，整帧差不到 12 分（只有底部那条在变），
               * 切点判定基本不响，兜底又默认 20 秒 —— 一张图里 20 秒只有 2 帧。
               *
               * 所以改成「密采样 + 带内差分」：兜底每 1.5 秒给一帧（采样够密才不会漏掉
               * 只挂 2 秒的短句），出图时由 `flushBand` 和**上一条出过的带子**比，
               * 没变的直接丢掉。于是静止画面零输出、AVG 换一行只出一行、忙场景和以前一样多。
               */
              floorGapK: 0,
              silentFloorSec: 1.5,
              maxWaitSec: 10,
            } : {}),
            // **文件回放（看视频）走视频最优门槛**：实测 27 段短视频上，cutAbs 7 的切点 F1 是 56.8%，
            // 默认 12 只有 51.9%（12fps 采样本来就会吃掉一部分快切）。屏幕采集不受影响。
            // 用户显式传了 pace 就尊重用户。
            cutAbs: (sceneMode
              ? PACES.dense
              : (lastSrcKind === 'file' && !wantPace && paceMode === 'normal' ? PACES.dense : PACES[paceMode])).cutAbs,
          },
          signal: run?.signal ?? null,
          // 单开视觉：`audio:false` 之后这台机器上的 start / watch 都不再起耳朵（直到 audio:true）
          audio: typeof args.audio === 'boolean' ? args.audio : null,
        });
        if (!r.ok) {
          /**
           * 总开关是在等待中途被关掉的（入口那道判过了、`guardReason` 又拦了一次）。
           * **排在 `hung-up` 前面**：闸比"关过窗"更硬，文案也只能给总开关那份。
           */
          if (r.reason === 'disabled-by-user') return disabledByUser('采集已经停了，这一轮不看了。');
          // 用户关过窗：**只有他重新要求看，才允许再开**。这一条以前只靠工具描述
          // 里的一句"别再调了"，模型不照做就会把窗重新弹出来。
          if (r.reason === 'hung-up') {
            return {
              text: '用户已经关掉了悬浮窗，这一轮看屏幕结束了。\n'
                + '**别再自动调 `see_now`** —— 除非用户明确说要看。那时候有三条路：\n'
                + '① `see_now({action:"window", show:true})` 开回窗并解除挂断，再 `watch`；\n'
                + '② 用户自己把窗点开（窗活着就算解除）；\n'
                + '③ 本地视频 `watch` 带 `source:"file"`。',
              meta: { ok: false, reason: 'hung-up' },
            };
          }
          // 文件回放放完了：不能自动从头重播，必须显式再传一次来源。
          if (r.reason === 'file-ended') {
            return {
              text: `这个文件已经放完了（${r.path ?? ''}）。\n`
                + '**不会自动重播**。要再看一遍就显式传 `source:"file"` + `path`，'
                + '要接着看屏幕就传 `source:"screen"`。',
              meta: { ok: false, reason: 'file-ended', path: r.path ?? null },
            };
          }
          if (r.reason === 'cancelled') {
            return {
              text: '这一轮被取消了（用户按了停止，或者调用超时），等待已经结束。\n'
                + '他想接着看时说一声，再调 `see_now({action:"watch"})`。',
              meta: { ok: false, reason: 'cancelled', waited: +r.waited.toFixed(1) },
            };
          }
          if (r.reason === 'window-minimized' || r.reason === 'window-not-found') {
            return {
              text: `${r.error}\n**不会自动改抓屏幕** —— 要整屏就说一声，用 \`source:"screen"\`。`,
              meta: { ok: false, reason: r.reason },
            };
          }
          if (r.userText) {
            return {
              text: `用户刚说话：「${r.userText}」——但这一刻还没收到画面（刚开或刚发完）。\n`
                + '先回答他，需要看图就再调一次 `see_now`。',
              meta: { ok: false, reason: r.reason, userText: r.userText, waited: +r.waited.toFixed(1) },
            };
          }
          return {
            text: r.reason === 'no-change'
              ? `看了 ${r.waited.toFixed(0)} 秒，画面基本没变（不够 ${minFrames} 帧就不发）。`
                + '\n再等一会儿，或者直接问用户想让你看什么。'
              : `没看成（${r.reason}）${r.error ? `：${r.error}` : ''}。`,
            meta: { ok: false, reason: r.reason, waited: +r.waited.toFixed(1) },
          };
        }
        // **拿到第一张图之后就把钟起起来** —— 这是"看一眼就完"和"一直看下去"的分界线。
        // 之后每攒够一张，循环会自己叫醒你，不用你再调。
        const lp = ensureLoop(ownerAtStart);
        // 从仅监听抬眼看：把循环切回 active（否则它下一拍又按 listen 分支走）
        lp?.leaveListen?.();
        // 用户分配了「盯着」任务（"我走开一会儿，你帮我看着"）：这一轮不看闲不闲
        if (args?.task) {
          lp?.setPinned?.(true);
          runner.clearMissed?.();     // 新任务从零开始记「错过了什么」
        }
        const out = await attachAndReturn(ctx, r.sheet, {
          waited: r.waited, partial: r.partial, quality: r.quality,
          userText: r.userText ?? null,
          say: said,
          looping: Boolean(lp) && !lp.stopped(),
          loopWakes: lp ? lp.state().wakes : 0,
          bloodbar: runner.bloodbarNote?.()?.text ?? null,
        });
        /**
         * **字幕带每张都要说一次**：图的形状变了（一条长条，不是整屏），
         * 不说的话模型会把它当"屏幕只剩这一条"，然后对整屏瞎猜。
         * 这不是一次性提示，所以放在结果里，而不是 `pendingModeNote`。
         */
        if (subtitleMode && out?.text) {
          /**
           * 图注要和**实际裁的那一块**一致：框过字幕行就按框裁（左右不再让边），没框才是底部 16%。
           * 兜底时（框算不出 / 太矮）必须说明，否则模型会以为"框生效了"去猜画面别处（口径 5）。
           */
          const bs = r.sheet;
          const boxed = Boolean(bs?.regionRect);
          const note = bs?.bandNote;
          out.text = (boxed
            ? '（**字幕带模式**：这张图只含你框的那一条字幕行（按框裁，左右不再让边），从上到下按时间排列，'
            : '（**字幕带模式**：这张图只有画面底部 16% 那一条（左右各裁掉 10%，字幕本来也不会顶到边），从上到下按时间排列，')
            + '编号 1 是最早的一条。画面其它地方你看不到，不要假设那里发生了什么。）'
            + (note ? `\n（字幕框这次没用上：${note}。）` : '')
            + '\n'
            + out.text;
        }
        /**
         * **窗被藏起来时必须当面说清**，否则就是"你说'眼睛开上了'，屏幕上什么都没有"。
         * 只在藏着的时候加这一句（正常情况不加噪音），并给出唯一能用的那条指令。
         */
        if (r.windowOpen === false) {
          // 窗压根没开起来（最常见：没有带 tkinter 的 python）。这时候 `say` 同样是石沉大海，
          // 但**不能**叫模型去 show —— show 改的是配置，解决不了"进程起不来"。
          //
          // `why` 为空还有另一种情形：用户关掉了窗、且「关窗后」选了 `ears` / `ghost` ——
          // 那一档**故意不自动开窗**。这时候说"没开起来"是错的（听起来像故障），
          // 改成"是关着的"，模型才不会去修一个没坏的东西。
          const why = runner.status().window?.reason;
          return {
            ...out,
            text: `${out.text}\n\n${why ? `**悬浮窗没开起来（${why}）**` : '**悬浮窗是关着的**'}`
              + ' —— 用户看不到也听不到你的 `say`。'
              + '\n别说"我在看着你"这类话；先在正文里告诉他这个情况（正文能到，`say` 到不了）。',
            meta: { ...out.meta, windowOpen: false },
          };
        }
        if (!windowHidden()) return out;
        return {
          ...out,
          text: `${out.text}\n\n${windowLine()}\n`
            + '**用户看不到你的 `say`** —— 窗是藏起来的。'
            + '要他看见就调 `see_now({action:"window", show:true})`。',
          meta: { ...out.meta, windowHidden: true },
        };
      }

      if (action === 'peek') {
        /**
         * 总开关关着时**不能落到下面那句"手上还没有画面"**：那句把责任推给"还没攒到"，
         * 模型于是继续等、继续 peek。两条文案必须分开。
         */
        if (!runner.enabled()) return disabledByUser('现在没有画面可给。');
        const s = runner.peek();
        const st = runner.status();
        // 走 peek 路线的会话也要有循环：不然模型摘完这一张就结束，没人再叫它。
        // **但采集都停了就别起** —— 起一个下一拍就自杀的钟只是噪音。
        const lp = (s || st.running || st.pending) ? ensureLoop() : null;
        if (!s) {
          return {
            text: '手上还没有画面（刚开或刚发完，下一张还在攒）。\n'
              + `循环${!lp || lp.stopped() ? '没在跑' : '在跑'} —— 攒够我会叫你；要看此刻可以调 \`see_now({action:"watch"})\`。`,
            meta: { ok: false, reason: 'no-sheet', loop: lp?.state() ?? null },
          };
        }
        return await attachAndReturn(ctx, s, {
          looping: Boolean(lp) && !lp.stopped(),
          bloodbar: runner.bloodbarNote?.()?.text ?? null,
        });
      }

      if (action === 'start') {
        // 总开关优先于一切参数：关掉了就不解析 src、不碰采集
        if (!runner.enabled()) return disabledByUser('起不了采集。');
        const built = srcOf(args);
        if (built.error) return { text: built.error, meta: { ok: false, reason: built.reason ?? 'bad-region' } };
        /**
         * `audio:false` = 单开视觉（2026-11-09 用户要求）：只起眼睛，不拉声学侧车；
         * 已经在听的耳朵会被停掉，状态行那档就变成橙色「仅开启视觉」。
         * 选择会被 runner 记住，之后 `watch` 不用每次再传。
         */
        const audioArg = typeof args.audio === 'boolean' ? args.audio : null;
        const r = await runner.start({ src: built.src ?? { kind: 'screen' }, audio: audioArg });
        // 总开关可能在入口判过之后、这里等之前被关掉（1.5 秒轮询）—— 那一下 source 是 null
        if (r?.blocked === 'disabled-by-user') return disabledByUser('起不了采集。');
        // 按窗口抓的前置检查没过（找不到窗口 / 最小化）：直接说，别让它看起来像"开始了但没画面"
        if (r?.ok === false) {
          return { text: r.error ?? `没开始看（${r.reason}）。`, meta: { ok: false, reason: r.reason } };
        }
        const audioNote = audioArg === false ? '，只开视觉（没起耳朵）'
          : audioArg === true ? '，耳朵也打开了' : '';
        const srcLabel = r.source?.kind === 'window'
          ? `窗口「${r.source.title ?? r.source.hwnd ?? '?'}」`
          : `${r.source.kind}`;
        return {
          text: r.already
            ? (r.starting
              // 同一 tick 的第二路：第一根管道还在起（P0-3），别说成"已经在看了"
              ? '正在开始看，这一路不用再开一次。'
              : `已经在看了${audioNote ? `，已按这个来${audioNote}` : ''}。`)
            : `开始看 ${srcLabel}（引擎 ${r.engine}）${audioNote}${r.warning ? `。⚠️ ${r.warning}` : '。'}`,
          // **meta 必须能无损序列化**：`runner.start()` 的返回里带着采集源（文件源含 Buffer），
          // 原样塞进 meta 会让宿主报 `value is not lossless JSON`，工具结果整个丢掉 ——
          // 表现是 start 明明生效了、模型却只看到报错（2026-11-07 实报）。
          meta: { ok: true, already: Boolean(r.already), engine: r.engine ?? null,
                  kind: r.source?.kind ?? null, audio: r.audio ?? null,
                  warning: r.warning ?? null },
        };
      }

      /**
       * 仅监听：**只留耳朵**。画面停掉、音频不停，循环继续跑。
       *
       * 这是"黑听"的入口：用户吩咐"先只听"时调它。之后每一拍拿声学轨迹判断
       * 要不要叫醒模型（`loop.js` 的 `maybeWakeFromAudio`），模型自己决定抬不抬头。
       */
      if (action === 'listen') {
        // 总开关关着时「只留耳朵」也拒：它要抓屏留底（P0-1）。
        if (!runner.enabled()) return disabledByUser('仅监听要抓屏留底，所以也开不了。');
        const lp = ensureLoop(null, { listen: true });
        lp?.enterListen?.();
        lp?.setPinned?.(false);
        runner.stopVision('模型进仅监听');
        /**
         * 留底抓哪一块：看过画面就沿用他框的那块（瞥到的该和看的一致），
         * 没看过就用落盘的选择。**别让这里抓整屏、watch 抓一小块** —— 模型会以为
         * 「瞥到的那一格」是用户盯的东西。
         */
        const before = runner.status();
        const region = before.lastSource?.kind === 'screen'
          ? before.lastSource.region ?? null
          : loadRegion();
        const r = await runner.listenOnly({ region });
        syncFocus();
        const ok = r?.ok !== false;
        // 切到「仅听」也念一句（和设置卡同一句）：模式换了就说一声 —— 画面已经停了，
        // 声音是唯一还到得了人的通道（2026-12-04）。耳朵没开起来就不报「开着听觉」。
        if (ok) void announceMode('audio');
        /**
         * 留底那行**读实时状态**，不读 `listenOnly` 的返回值：那个只有
         * `{enabled, ok, engine, source}`，没有 `capturing` —— 拿它判会永远显示「没在采」
         * （2026-11-10 运行态实测踩到）。留底关着时这段一个字都不加，回复和 P2-A 之前一样。
         */
        const liftNow = runner.status().lift;
        const liftText = ok ? liftLine(liftNow) : null;
        return {
          text: ok
            ? '进入仅监听：画面停了，耳朵还开着。听到值得看的我会叫你；要看就说一声。'
              + (liftText
                ? `\n${liftText}\n（取帧按台词的时间戳走；那一刻不在窗口里会直说「没了」，不拿当前帧冒充。）`
                : '')
            : `进入仅监听，但耳朵没打开：${r?.reason ?? '未知原因'}（画面也停了）`,
          meta: { ok, listening: Boolean(r?.ok), mode: 'listen', lift: liftNow },
        };
      }

      if (action === 'stop') {
        stopLoop('手动 stop');
        runner.stop();
        return { text: '停了。窗口还开着，想再看得重新调 watch。', meta: { ok: true } };
      }

      /**
       * 悬浮窗的显示 / 隐藏 / 状态。
       *
       * **这是"窗在但看不见"的唯一出口。** 以前没有它：模型发现窗被藏起来了，
       * 只能去读 `~/.dsh/watch-window.json`，又没有写权限，于是答
       * "我这边只有读权限，发不了「显示」指令"（2026-11-03 社区反馈）。
       *
       * 改的是窗口进程每 250ms 轮询的那份文件，所以**不用重启窗口**，一拍就生效。
       */
      if (action === 'window') {
        const wants = typeof args.show === 'boolean' ? args.show : null;
        let changed = null;
        let opened = null;
        let resumed = null;
        if (wants !== null) {
          /**
           * **参数是反的**：`show:true` 要给窗口写 `hidden=false`。
           * 以前这里直接把 `wants` 交给 `setWindowHidden`，于是模型/用户每一次
           * "把窗显示出来" 实际上都在把窗**藏起来** —— 用户按下显示后窗消失，
           * 而 `openWindow` 因为进程还活着返回 `already`，看起来像"窗在但看不见"
           * （2026-11-05 实报，查了很久才定位到这一行）。
           */
          changed = setWindowHidden(!wants, { log });
          if (wants) {
            /**
             * 「我要看见它」是**明确要求**，得当成挂断的出口（上游 v0.2.1 #59）。
             * 以前这里只改 hidden：关过窗之后裸 `watch` 仍被 `guardReason` 拦成
             * `hung-up`，而返回却说"已让悬浮窗显示出来" —— 用户按提示再调 watch，
             * 还是被拒。顺手把窗开出来，和标题栏那个按钮走同一条路。
             */
            resumed = runner.clearHangUp?.('window show:true') ?? null;
            // 用户要看见它 = 同意窗存在：留耳 / 隐身那档的"别再弹回来"到此为止
            try { runner.setAutoOpenWindow?.(true); } catch { /* 老 runner */ }
            if (!windowAlive()) opened = await openWindow({ log });
          }
          log(`悬浮窗${wants ? '显示' : '隐藏'}${changed.changed ? '' : '（本来就是）'}`);
        }
        const r = windowReport();
        const openFailed = Boolean(opened && opened.ok === false);
        const head = wants === null
          ? '悬浮窗现在是这样：'
          : wants
            ? (changed?.error
              ? `没改成显示（${changed.error}），现状：`
              : openFailed
                ? `没开成窗（${opened.reason ?? '没给原因'}），现状：`
                : opened?.ok
                  ? (opened.already ? '窗本来就开着（已确认显示）。' : '悬浮窗已开出来。')
                  : '已让悬浮窗显示出来。')
            : (changed?.error ? `没改成隐藏（${changed.error}），现状：` : '已把悬浮窗藏起来（采集照常，只是看不见）。');
        return {
          text: `${head}\n${windowLine(r)}`
            + (resumed?.changed ? '\n（上次「关窗」立的挂断已解除，下一次 `watch` 可以重新开。）' : '')
            + (r.alive ? '' : '\n窗没开着 —— 下一次 `watch` 会重新开一个。')
            + (r.alive && r.hidden && wants !== false
              ? '\n**用户现在看不到任何东西**：要么 `see_now({action:"window", show:true})`，'
                + '要么就别再用 `say` 说话，等他主动问。'
              : ''),
          meta: {
            ok: (changed ? !changed.error : true) && !openFailed,
            // `r` 里的可选字段可能是 undefined（窗刚死/刚起时），宿主序列化会报
            // "value is not lossless JSON"；round-trip 一遍把它们清掉（2026-11-19 实报两次）
            window: JSON.parse(JSON.stringify(r ?? null)),
            changed: changed?.changed ?? false,
            resumed: resumed?.changed ?? false,
            opened: opened ? { ok: opened.ok !== false, reason: opened.reason ?? null, already: Boolean(opened.already) } : null,
          },
        };
      }

      /**
       * 框一块屏幕给它看（`action:"region"`）。
       *
       * 为什么要有这条：`region:"x,y,w,h"` 是 PR #9 加的，但**谁来量这四个数**是
       * 没人解决的问题 —— 让用户去截图软件里读像素不现实。这里起一个全屏取框窗
       * （`pick_region.py`，和悬浮窗共用同一个带 tkinter 的 python），拖一下松手，
       * 坐标直接落盘，之后 `watch` 默认就用它。
       *
       * 会**阻塞到用户框完**（最长 3 分钟）。调用前最好先 `say` 一句"屏幕上会变暗，
       * 拖个框就行"，否则用户不知道那块黑罩子是哪来的。
       */
      if (action === 'region') {
        /**
         * `for:"text"`（2026-11-27，`.42`）：这次框的是**字幕那一行**，不是 `watch` 抓哪块。
         *
         * 为什么不复用 `region`：两件事的语义完全不同 —— `region` 改的是采集范围（整屏 vs 一块），
         * 字幕框只改 OCR 从整屏帧的哪一块取字。混在一起，框完字幕 `watch` 就只截那一条了。
         */
        const forText = String(args.for ?? '').trim().toLowerCase() === 'text';
        if (args.for !== undefined && args.for !== '' && !forText) {
          return {
            text: `for 只有 "text" 一个值（现在收到「${args.for}」）。框完整屏要抓哪块就别传 for。`,
            meta: { ok: false, reason: 'bad-for' },
          };
        }
        /**
         * **取消框选（`region:"off"`）不拦**：它不抓屏，只是把存的那块删掉 ——
         * 关着总开关时用户/模型收个尾，没有理由拒。
         * 取框窗要先截一张全屏给你看（`pick_region.py`），那就是"看一眼"，必须拦。
         */
        const offArg = /^(off|none|clear)$/i.test(String(args.region ?? '').trim());
        if (!offArg && !runner.enabled()) {
          return disabledByUser('选择器要先抓一张屏，所以也开不了。');
        }
        if (offArg) {
          if (forText) {
            const had = clearTextRegion();
            try { runner.setTextRegion(null); } catch { /* 下一帧生效，失败也不挡 */ }
            lastCfgTextRegion = '';
            return {
              text: had
                ? '字幕框已清掉：读字幕回到「整屏底部那条」的老路子。'
                : '本来就没设字幕框，读字幕还是按底部那条。',
              meta: { ok: true, textRegion: null },
            };
          }
          const had = loadRegion();
          clearRegion();
          lastRegionKey = null;
          return {
            text: had ? `已取消区域（原来是 ${regionText(had)}），下一次 watch 抓整屏。` : '本来就没设区域，现在还是整屏。',
            meta: { ok: true, region: null },
          };
        }
        const r = await pickRegion(forText
          ? {
            log,
            hint: '框住字幕那一行（只给读字幕用，不改 watch 抓哪块） · 松手确认 · Esc 取消',
            save: saveTextRegion,
          }
          : { log });
        if (!r.ok) {
          const why = {
            cancelled: '用户取消了框选（Esc / 右键），什么都没改。',
            timeout: '等了三分钟没框完，取框窗已经收掉了。',
            'no-python': `找不到能跑取框窗的 python（要带 tkinter）：${r.detail ?? ''}`,
            'no-script': `取框脚本不见了：${r.detail ?? ''}`,
            failed: `取框失败：${r.detail ?? ''}`,
            'save-failed': `框选成功，但保存失败：${r.detail ?? ''}（磁盘满 / 目录只读？）`,
          }[r.reason] ?? `取框没成（${r.reason}）。`;
          return { text: why, meta: { ok: false, reason: r.reason, detail: r.detail ?? null } };
        }
        if (forText) {
          const box = r.region;
          const key = `${box.x},${box.y},${box.w},${box.h},${box.sw},${box.sh}`;
          lastCfgTextRegion = key;
          try { runner.setTextRegion(box); } catch { /* 下一帧生效 */ }
          log(`字幕框已选：${key}`);
          return {
            text: `字幕框好了：**${box.x},${box.y} ${box.w}×${box.h}**（主屏 ${box.sw}×${box.sh}，物理像素）。\n`
              + '从下一次采帧起，读字幕只认这一块里的字。\n\n'
              + '三件事要说给用户：\n'
              + '- **`watch` 抓哪块没变**：没设采集区域就还是整屏，别以为从此只看这一条。\n'
              + '- 只对**整屏采集**生效；如果当前是 `region` 模式，读字幕本来就不喂帧。\n'
              + '- 窗口挪了、分辨率或缩放变了，框会偏 —— 重框一次。\n'
              + '不要了：`see_now({action:"region", for:"text", region:"off"})`。',
            meta: { ok: true, textRegion: box },
          };
        }
        const t = regionText(r.region);
        lastRegionKey = t;
        pendingModeNote = `用户刚框好一块：**${t}**（屏幕物理像素）。现在只看这一块。`;
        log(`区域已选：${t}`);
        return {
          text: `框好了：**${t}**（${r.region.w}×${r.region.h}，屏幕物理像素）。\n`
            + '从现在起 `watch` 默认只抓这块，不用再传 `region`。\n\n'
            + '三条你要知道的（也是该告诉用户的）：\n'
            + '- 抓的是**屏幕上正在显示的像素**：这块被别的窗口挡住，你看到的就是挡住它的那个窗口。\n'
            + '- 没接 OBS，抓不到后台窗口、最小化的窗口。\n'
            + '- 只在主屏有效；框到主屏外面会被拒绝（gdigrab 不接受负偏移）。\n'
            + '换一块：再调一次 `see_now({action:"region"})`；不要了：`see_now({action:"region", region:"off"})`。',
          meta: { ok: true, region: r.region },
        };
      }

      /**
       * 原生 1:1 截块（`action:"crop"`）。
       *
       * `watch` 会把帧缩到画布（4K 屏上 high 档 1260 宽 ≈ 3 倍缩小），读小字、认图标不够用。
       * 这条只抓 region 那一块、原样出图；坐标仍按主屏物理像素——
       * 块内 (u,v) 的屏幕坐标就是 region 左上角 + (u,v)，可以直接喂给 `pointer`。
       */
      if (action === 'crop') {
        // 截块本身就是抓屏，总开关关着时一并拒（P0-1）。
        if (!runner.enabled()) return disabledByUser('截块也要先抓一张屏，所以开不了。');
        const v = validateCropRegion(args.region);
        if (!v.ok) {
          return { text: `crop 参数不对：${v.detail}`, meta: { ok: false, reason: v.reason, detail: v.detail } };
        }
        const r = await captureCrop(v.region, { log });
        if (!r.ok) {
          const why = {
            'no-ffmpeg': `找不到 ffmpeg：${r.detail}`,
            timeout: `抓这一块超时了（${r.detail}）`,
            'ffmpeg-failed': `ffmpeg 抓这一块失败：${r.detail}`,
          }[r.reason] ?? `没抓到（${r.reason}）：${r.detail ?? ''}`;
          return {
            text: why,
            meta: { ok: false, reason: r.reason, detail: r.detail ?? null, region: v.region },
          };
        }
        return attachPng(ctx, r.png,
          `原生 1:1 截块 ${regionText(v.region)}（${r.width}×${r.height}，屏幕物理像素，没缩放）。\n`
          + `块内 (u,v) 的屏幕坐标 = (${v.region.x}+u, ${v.region.y}+v)；`
          + '要指回屏幕就把目标中心按这个换算好再调 `pointer`。',
          { ok: true, region: v.region, width: r.width, height: r.height, ms: r.ms },
          'see-now-crop');
      }

      /**
       * 指 + 等（`action:"pointer"`）。
       *
       * 契约只新增：`see_now` 别的动作一个字段都没动。这里只做两件事——把参数交给
       * `pointer.js`，把它的结果翻译成模型能读的一句话。
       *
       * **不写「已完成 / 已教会」**：三种信号分开报，等不到就报等不到。
       */
      if (action === 'pointer') {
        const r = await pointAndWait({
          x: args.x, y: args.y, label: args.label, shape: args.shape,
          wait: args.wait, waitMs: args.waitMs, radius: args.radius,
        }, { log });

        if (!r.ok) {
          const why = {
            disabled: '`pointer` 默认是关的，要用户先把 `~/.dsh/see-now.json` 里的 '
              + '`"pointer": { "enabled": true }` 打开（下一轮调用就生效，不用重启 DSH）。别自己改他的配置文件。',
            'rate-limited': '一分钟内已经指了 6 次，先停一下——连续指会变成刷屏。',
            'bad-args': `参数不对：${r.detail}`,
            'out-of-screen': `那个坐标不在主屏里：${r.detail}`,
            'no-python': `找不到能画圈的 python（要带 tkinter）：${r.detail}`,
            'no-script': `圈图脚本不见了：${r.detail}`,
            cancelled: '用户按 Esc / 右键取消了，屏幕上什么都没留下。',
          }[r.reason] ?? `没画成（${r.reason}）：${r.detail ?? ''}`;
          return { text: why, meta: { ok: false, reason: r.reason, detail: r.detail ?? null } };
        }

        const at = `(${args.x}, ${args.y})`;
        const secs = Math.round((r.elapsedMs ?? 0) / 100) / 10;
        const text = {
          click: r.inside
            ? `圈在 ${at}，用户点了**圈里**（${secs}s）。`
            : `圈在 ${at}，用户点了**圈外**（${secs}s）——他要点的可能不是这儿，先别当成做完了。`,
          change: `圈在 ${at}，那儿的窗口换了一个（${secs}s，hwnd ${r.hwndBase} → ${r.hwnd}）。`
            + '这只说明**那儿出现了别的窗口**（菜单/对话框/新窗口），不说明他做对了；'
            + '内容变了但窗口没变的情况它看不到。',
          timeout: `圈在 ${at}，等了 ${secs}s 没等到点击，也没看到那儿换窗口。先问一句，别假设他做完了。`,
          none: `圈在 ${at}，画完就返回了（wait:"none"）。`,
          cancelled: `圈在 ${at}，被用户取消了。`,
          unknown: `圈在 ${at} 画过，但子进程没给信号就退了：${r.detail ?? ''}`,
        }[r.signal] ?? `圈在 ${at}，结果是 ${r.signal}（${secs}s）。`;

        return {
          text,
          meta: {
            ok: true, signal: r.signal, painted: { x: args.x, y: args.y, shape: args.shape ?? 'circle' },
            inside: r.inside ?? null, hwnd: r.hwnd ?? null, elapsedMs: r.elapsedMs ?? null,
            truncated: r.truncated ?? false,
          },
        };
      }

      /**
       * 血条框选（黑听抬头血条线 P1a）。
       *
       * 和 `action:"region"` 的区别：那个决定「模型看哪块」，这个决定「量哪条血条」。
       * 两块分开存（`region.json` / `bloodbar.json`），互不覆盖 —— 看图要看整屏、
       * 血条只框一条，本来就不可能共用一个坐标。
       *
       * 只存坐标与阈值；读数（亮色占比）要等 P1b 接上低帧率采集。
       */
      if (action === 'bloodbar') {
        if (/^(off|none|clear)$/i.test(String(args.region ?? '').trim())) {
          const had = loadBloodbar().region;
          clearBloodbar();
          return {
            text: had ? `已取消血条框（原来是 ${bloodbarText(had)}）。` : '本来就没框过血条。',
            meta: { ok: true, region: null },
          };
        }
        // 总开关关着时：读数和取框都要抓屏，一律不干；上面「取消框」不抓屏，照旧放行（P0-1）。
        if (!runner.enabled()) return disabledByUser('血条要先抓一张屏，所以开不了。');
        if (args.read === true || args.read === 'true' || args.read === 1) {
          const cfg = loadBloodbar();
          if (!cfg.region) {
            return {
              text: '还没框过血条。先调 `see_now({action:"bloodbar"})` 让用户拖一个框。',
              meta: { ok: false, reason: 'no-region' },
            };
          }
          const got = cfg.window
            ? await readBloodbarWindowOnce({
              window: cfg.window, region: cfg.region, threshold: cfg.threshold,
            })
            : await readBloodbarOnce({
              region: cfg.region, threshold: cfg.threshold, ffmpegPath: resolveFfmpeg().path,
            });
          if (!got.ok) {
            const why = {
              'no-region': '没框过血条',
              'no-window': '没配窗口',
              'spawn-failed': cfg.window ? `按窗口抓起不来（${got.detail ?? '没装 windows-capture？'}）` : 'ffmpeg 起不来',
              'no-frame': cfg.window
                ? `这一下没抓到帧 —— 窗口最小化了？或者标题不对（${got.detail ?? ''}）`
                : '这一下没抓到帧（ffmpeg 没出画面？）',
              'capture-failed': `抓帧失败：${got.detail ?? ''}`,
            }[got.reason] ?? got.reason;
            return { text: `血条读数失败：${why}`, meta: { ok: false, reason: got.reason } };
          }
          const reading = got.reading;
          if (reading.ok === false) {
            return {
              text: `框里现在没有血条（${reading.reason}）—— 过场 / 菜单 / 框挪走了？不记 0 血、不补判。`,
              meta: { ok: false, reason: reading.reason, ratio: reading.ratio, region: cfg.region },
            };
          }
          // 比例为主、数字附注（2026-11-16 用户拍板：别的游戏不一定印数字）
          const hp = Number.isFinite(reading.cur) && Number.isFinite(reading.max) && reading.max > 0
            ? { cur: reading.cur, max: reading.max } : null;
          const pct = Math.round(reading.ratio * 100);
          const ocrWhy = reading.ocr && reading.ocr.ok === false ? ` · 数字没读出（${reading.ocr.why}）` : '';
          return {
            text: `血条读数：**${pct}%**${hp ? `（条上数字 ${hp.cur}/${hp.max}）` : ''}`
              + `（阈值 ${Math.round(cfg.threshold * 100)}%`
              + `${reading.ratio < cfg.threshold ? '，已低于阈值' : '，没到阈值'}）${ocrWhy}\n`
              + `框 ${bloodbarText(cfg.region)} · 亮色 ${reading.bright}/${reading.total} 像素 · 用时 ${got.ms}ms`,
            meta: {
              ok: true, ratio: reading.ratio, below: reading.ratio < cfg.threshold,
              ...(hp ? { cur: hp.cur, max: hp.max } : {}),
              region: cfg.region, ms: got.ms,
            },
          };
        }

        // 直接给坐标 / 阈值 / 窗口：不弹框、支持热更新（2026-11-15 加的，省得每次都拖）
        const direct = String(args.region ?? '').trim();
        const hasCoord = /^\d+,\d+,\d+,\d+$/.test(direct);
        const wantThreshold = args.threshold !== undefined
          && Number.isFinite(Number(args.threshold))
          && Number(args.threshold) > 0 && Number(args.threshold) < 1;
        /**
         * `window` 三种写法：不写 = 不动；`"off"` = 回到抓屏幕；字符串 = 按这个窗口抓。
         * 按窗口抓走 WGC，**被别的窗口挡住也读得到**（云·鸣潮那种浏览器窗口被 GUI 压住的场景）。
         */
        const windowArg = typeof args.window === 'string' ? args.window.trim() : undefined;
        const hasWindow = windowArg !== undefined;
        if (hasCoord || wantThreshold || hasWindow) {
          const prev = loadBloodbar();
          const region = hasCoord
            ? (() => { const [x, y, w, h] = direct.split(',').map(Number); return { x, y, w, h }; })()
            : prev.region;
          if (!region) {
            return { text: '还没框过血条，给不出坐标就先调 `see_now({action:"bloodbar"})` 框一次。', meta: { ok: false, reason: 'no-region' } };
          }
          saveBloodbar({
            region,
            threshold: wantThreshold ? Number(args.threshold) : prev.threshold,
            window: hasWindow ? (/^(off|none|clear|screen)$/i.test(windowArg) ? null : windowArg) : undefined,
          });
          try { runner.setBloodbar?.(loadBloodbar()); } catch { /* 下次 listen 生效 */ }
          const now = loadBloodbar();
          return {
            text: `血条配置已更新：框 ${bloodbarText(now.region)} · 阈值 ${Math.round(now.threshold * 100)}%`
              + ` · ${now.window ? `按窗口「${now.window}」抓（被遮挡也读）` : '按屏幕抓（窗口必须可见）'}`
              + '（已热更新，不用重启）',
            meta: { ok: true, region: now.region, threshold: now.threshold, window: now.window },
          };
        }

        const r = await pickRegion({
          log,
          // 取框窗顶部那一行：让人一眼知道这次框的是「自己角色的血条」，不是敌人血条
          hint: '框住你自己角色那条常驻血条（不是敌人血条） · 松手确认 · Esc 取消',
          // pickRegion 的回调形状是 (region, env)，配置这边收 { region, threshold }
          save: (region, env) => saveBloodbar({ region }, env),
        });        if (!r.ok) {
          const why = {
            cancelled: '用户取消了框选（Esc / 右键），什么都没改。',
            timeout: '等了三分钟没框完，取框窗已经收掉了。',
            'no-python': `找不到能跑取框窗的 python（要带 tkinter）：${r.detail ?? ''}`,
            'no-script': `取框脚本不见了：${r.detail ?? ''}`,
            failed: `取框失败：${r.detail ?? ''}`,
            'save-failed': `框选成功，但保存失败：${r.detail ?? ''}（磁盘满 / 目录只读？）`,
          }[r.reason] ?? `取框没成（${r.reason}）。`;
          return { text: why, meta: { ok: false, reason: r.reason, detail: r.detail ?? null } };
        }
        // 热更新：正在黑听的话，下一次读就用新框（不用重启循环）
        try { runner.setBloodbar?.(loadBloodbar()); } catch { /* 下次 listen 生效 */ }
        return {
          text: `血条框好了：**${bloodbarText(r.region)}**（${r.region.w}×${r.region.h}，屏幕物理像素）。\n`
            + '框的是**自己角色**那条常驻 UI 的血条：敌人血条只在交战时出现，读数忽有忽无，别框它；\n'
            + '也别把数字、图标、队友血条带进去，框越小越准。\n'
            + '换游戏或换 UI 缩放，重新框一次就行。\n'
            + '进仅监听后每秒读一次，读数会出现在唤醒文案和 `status` 里；要当场读一次就传 `read:true`。',
          meta: { ok: true, region: r.region },
        };
      }

      /**
       * 取「那句话那一刻」的帧（黑听抬头的「看」用）。
       *
       * 和 `watch` 的区别：`watch` 给的是**现在**，这里给的是**台词说出口前后那一帧**。
       * 缓冲里没有那一刻就**明说没了**，绝不拿当前画面顶 —— 机制文档「风险」第一条。
       * 参数是 ASR 的 `t0`（epoch 毫秒），唤醒文案里会原样给出。
       */
      if (action === 'lift') {
        const since = Number(args.since);
        if (!Number.isFinite(since) || since <= 0) {
          return { text: '`since` 必须是毫秒时间戳 —— 用唤醒文案里那个 `t0`。', meta: { ok: false } };
        }
        if (!runner.status().lift?.enabled) {
          return {
            text: '留底关着（`see-now.json` 的 `lift.enabled` = false），没有「那一刻」的画面。\n'
              + '要看现在就 `see_now({action:"watch"})`。',
            meta: { ok: false, reason: 'disabled' },
          };
        }
        const got = runner.framePng(since);
        if (!got.ok) {
          const why = {
            empty: '缓冲里还没有帧（刚进仅监听？等十来秒）',
            'too-old': '那一刻比 10 分钟低清留底还早，画面已经滑走了',
            'too-new': '那个时间戳比最新一帧还晚（采集断了，或者这不是这台机器的钟）',
            far: '离最近的一帧太远',
            disabled: '留底关着',
            'write-failed': `写 PNG 失败（${got.error ?? '未知'}）`,
          }[got.reason] ?? got.reason;
          return {
            text: `没取到那一刻的画面：${why}。\n`
              + '**别拿当前画面顶** —— 那样你看到的是"现在"，不是那句话的时候。要看现在用 `watch`。',
            meta: { ok: false, reason: got.reason, since },
          };
        }
        const png = readFileSync(got.path);
        const clock = new Date(got.at).toLocaleTimeString('zh-CN', { hour12: false });
        const low = got.degraded === 'archive-low-res'
          ? '\n这是 10 分钟低清留底（长边 480）—— 30 秒精确缓冲已经滑走，能看内容、细看不清。'
          : '';
        return attachPng(
          ctx,
          png,
          `「那一刻」的画面：${clock}（与台词差 ${got.deltaMs} ms）。\n`
            + '这是台词说出口前后的那一帧，**不是"现在"**。要看现在用 `see_now({action:"watch"})`。'
            + low,
          { ok: true, since, frameAt: got.at, deltaMs: got.deltaMs, path: got.path },
        );
      }

      if (action === 'restart') {
        /**
         * 模型自己排一次重启（2026-11-27，`0.1.1-more.39`）。
         *
         * **只排队、立刻返回**：插件住在要重启的进程里，重启自己等于掐断当前回合；
         * 而"在这一轮里等它重启完"是自锁（回合不结束，窗就永远等不到空闲）。
         * 执行端是悬浮窗（`window.py` 的 `_watch_restart_requests`）：它每 2 秒看一次
         * `restart.json` 的 `queued`，回合结束就动手。回执由重启后的新宿主写，
         * 下一次 `status` 的「重启」那一行里读。
         */
        if (!windowAlive()) {
          return {
            text: '没排：悬浮窗没在跑，没人在回合结束后动手。先调 `action:"window", show:true` 把窗开出来，再排一次。',
            meta: { action, queued: false, reason: 'window-down' },
          };
        }
        // 会话优先取**调用方**（`run.agent.id`）—— 那是"谁排的"的权威来源；
        // 退回来用绑定会话，别把回执投给另一个会话
        const who = String(run?.agent?.id || boundSessionNow() || '') || null;
        const q = queueRestart({ dir: chatDir(), by: 'agent', session: who, version: VERSION });
        /**
         * 排上之后**替模型说一句**（2026-12-04，固定句；三句轮换见 `pickRestartNotice`）。
         *
         * 为什么不让模型自己说：这一轮结束窗就动手，模型没有第二次开口的机会；固定句
         * 预渲染过、零成本，也不必让每个会话把这句话各写一遍。只在第一次排上时说 ——
         * 重复排同一件事不该重复念。
         *
         * 而且**只在这个会话就是窗里正在看的那个时说**（2026-12-04 用户定）：绑定的是
         * 别人时，这句话在那个语境里是冒充发起者；那一路由窗在杀进程的瞬间说
         * 「嗯？DSH在重启？」（`RESTART_OBSERVER_START`）。没绑定时窗跟着最近活动的会话走，
         * 排队的这一个刚动过，说出来就是对的。
         */
        const bound = boundSessionNow();
        const speakHere = !bound || bound === who;
        const noticeLine = !q.already && speakHere ? pickRestartNotice({ dir: chatDir() }) : null;
        if (noticeLine) void speakFixedLine(noticeLine, 'restart-notice');
        return {
          text: q.already
            ? restartAlreadyText(q.intent, who)
            : `已排队：这一轮结束后由悬浮窗重启到 v${VERSION}。`
              + (noticeLine ? `已用固定句说过「${noticeLine}」，` : '')
              + '回复里不用再重复。重启完成后回执会自己发进这个会话（不用再调 status 要）。',
          meta: { action, queued: true, already: Boolean(q.already), phase: q.intent.phase, at: q.intent.at },
        };
      }

      if (action === 'announce') {
        // 由 agent 在合适的时候主动播一句预渲染好的固定句：插件不猜时间、不猜关键词。
        const kind = String(args.kind ?? '').trim();
        const line = announceFor(kind);
        if (!line) {
          return { text: `announce 的 kind 不认识：${kind || '(空)'}；可用：progress / blocked / help / done / partial / failed / ask` };
        }
        const scope = speakScopeNow();
        if (scope === 'off') return { text: `朗读范围是「关」，这句没有出声（只念 say）：${line}` };
        if (RESULT_KINDS.includes(kind) && scope === 'full') {
          return { text: `精炼档会念回复，收尾播报跳过（免得同一件事说两遍）：${line}` };
        }
        const register = ANNOUNCE_REGISTER[kind];
        try { emitSpeech({ text: line, state: 'due', origin: `announce:${register}` }); } catch { /* 出声失败不影响返回 */ }
        return { text: `已播报（${kind} · ${register} 档）：${line}` };
      }

      if (action === 'status') {
        const s = runner.status();
        const voice = voiceState();
        /**
         * 声音那一行。宿主 TTS 这一档没有模块名，状态得从服务现读（2026-12-09）：
         * 没开 read-aloud / 没登录时，原因必须直接写出来 —— 否则用户只会看到「没配」。
         */
        const voiceLine = voice.host
          ? (voice.host.ok
            ? (voice.adapters.includes(HOST_VOICE_SPEC)
              ? `DSH 内置（${voice.host.voice}）已接上`
              : `DSH 内置（${voice.host.voice}）还没挂上（${voice.reason ?? '等下一次朗读前重挂'}）`)
            : `DSH 内置没挂上（${voice.reason || voice.host.reason}）`)
          : (voice.speakers > 0
            ? `已接上 ${voice.adapters.join(', ') || '适配器'}（${voice.speakers} 个会出声的订阅者）`
              // 注意：整条路径里就带 "deepseek-harness"，所以只能比**文件名**，
              // 否则 SAPI / edge-tts 也会被标上 key 来源（2026-11-19 实报）
              + (voiceKeySource && voice.adapters.some(
                (a) => String(a).split(/[\\/]/).pop().includes('deepseek-tts'))
                ? `（key 来源：${voiceKeySource}）` : '')
            : voice.configured
              ? `配了 ${voice.configured} 但没挂上（${voice.reason ?? '原因未知'}）`
              : '没配 —— 写 ~/.dsh/voice.json 的 {"adapter":"…"} 才有声音');

        const lp = loop?.state() ?? null;
        /**
         * DSH 版本那一行：常驻只有版本号；「版本变了但启动时没送到」的那种，在这里补一句
         * 并当场落成已送出 —— 提醒只发一次，不靠每次都出现来提醒。
         */
        const upgradeLine = dshVersionLine(dshVersion, pendingUpgrade);
        if (pendingUpgrade) {
          try { markNotified({ dir: chatDir(), log }); } catch { /* 记不进去不挡 status */ }
          pendingUpgrade = null;
        }
        // 重启状态（2026-11-27）：排队中/上次结果 —— 模型排完重启，下一次就是靠这一行收到回执
        const restartText = restartLine(readRestartState(chatDir()));
        // 能力状态（固定枚举）：一行看全「现在能不能用」；非 ready 带原因
        const capText = capabilityLine(s.capabilities);
        // 关掉留底时这里是 null，status 一行都不多（验收第 4 条）
        const liftText = liftLine(s.lift);
        /**
         * 图库（`.41`）：**本次采集**出了几张 + 省略的状态。
         *
         * 只报"本次采集"，不假装知道整个会话：图落在宿主附件库、被历史引用着，
         * 插件读不到别人的会话日志。省略那半截由 `offloadLine()` 按状态说人话
         * （关着 / 宿主没有 / 配置无效 / 涨到多少省到多少 / 上次失败）。
         */
        const libLine = offloadLine({ sheets: s.sheets, config: offloadConfigNow(), state: offload.state() });
        return {
          // 总开关放第一行：用户关掉之后第一件想知道的就是"它到底还看不看"
          text: (s.enabled === false
            ? '总开关：关（用户自己关的；在悬浮窗 →「本插件设置」→「屏幕读取」里打开）\n'
            : '总开关：开\n')
            // 关窗后那一档也放前面：它决定"窗没了之后还听不听"
            + `关窗后：${{ stop: '收工（默认）', ears: '留耳', rise: '留耳·会回来', ghost: '隐身' }[onWindowCloseMode] ?? '收工（默认）'}\n`
            + (s.running
            ? `在看 ${s.source?.kind === 'window' ? `窗口「${s.source.title ?? s.source.hwnd ?? '?'}」` : s.source?.kind}`
              + ` @${s.size?.[0]}×${s.size?.[1]}（${s.quality}，${s.since}s，收到 ${s.frames} 帧，留帧 ${s.stats?.kept ?? 0}，出图 ${s.stats?.sheets ?? 0}）`
              + `${s.lastError ? `\n⚠ ${s.lastError}` : ''}`
            : `没在采集（${s.idleSec}s 前停的）${s.lastError ? `\n⚠ ${s.lastError}` : ''}`)
            // 循环状态单独一行：**"模型答一句就停"时第一个要看的就是它**
            + `\n循环：${loopLine(lp)}`
            // 绑定：**"窗里怎么混进别的会话的话"时第一个要看的就是这一行**
            + `\n绑定会话：${boundSessionNow() ?? '没绑（跟着最近说话的会话走）'}`
            // DSH 版本：升级后「插件坏了」第一个要看的边界；有未送的提醒就在这里补一句（只补一次）
            + `\n${upgradeLine}`
            // 收话器：**"我在窗里打字它没反应"时第一个要看的就是这一行**
            + `\n窗内收话：${relayTimer ? '开（没有采集循环、或循环没有投递目标时，窗里打的话也会投给绑定会话）· relay v5' : '关'}`
            // 队列：手上有没有攒着没取走的图 —— `pending` 一直是 1 时模型不会收到新图，只会一直被叫
            + `\n队列：${s.pending ? `有 ${s.pending} 张没取走（出图序号 ${s.sheets}）` : '空'}`
            // 图库：**"上下文怎么越来越贵"先看这行** —— 出图数 + 老图省没省、为什么没省
            + (libLine ? `\n${libLine}` : '')
            // 窗口：**"它在看但我什么都没看到"时第一个要看的就是这一行**
            + `\n${windowLine()}`
            + (s.window?.ok === false && s.window?.reason ? `\n  ↳ 开窗失败：${s.window.reason}` : '')
            // 重启：排队中 / 上次结果。模型排完重启，下一次就是靠这一行收到回执
            + (restartText ? `\n重启：${restartText}` : '')
            // 模式：逐帧时一张图只有一帧、铺满；常规是多帧拼格
            + `\n模式：${sceneMode ? '逐帧（一张图 = 一个场景，铺满）' : '常规（多帧拼一张）'}`
            + ` · 节奏：${sceneMode ? 'dense（跟逐帧走）' : paceMode}`
            + `（切点门槛 ${(sceneMode ? PACES.dense : PACES[paceMode]).cutAbs}，`
            + `最多 ${sceneMode ? 4 : PACES[paceMode].wakeGapSec} 秒叫一次）`
            // 门槛是常数，归一之后它的含义变了（"参考亮度下"的 12）—— 不写出来会对不上账
            + (tuning.scoreNormalize ? ' · 亮度归一开（暗场/黑边已补偿）' : ' · 亮度归一关')
            // 档位阈值表：**只报非默认层**（照上游）—— 默认 docx 不占字，换成 perceptual 才出现，
            // 否则"格子怎么变小了"要去翻 see-now.json 才知道
            + tierCurveNote(tuning.tierCurve)
            // 收工线：用户改过 see-now.json 时要能看出来，否则"怎么陪我一会儿就停了"查不到
            + `\n收工线：连续 ${tuning.maxAutonomousWakes} 次叫醒没人理`
            // 本轮当前值：#69 那条线唯一的实时读数（用户在主窗说话 → 这里回到 0）
            + `（本轮已 ${Number(lp?.wakesSinceUser ?? 0)} 次）`
            + ` · ${tuning.idleStopMin > 0 ? `没开窗时 ${tuning.idleStopMin} 分钟没说话` : '空闲线已关闭'}`
            + ` · 空档阈值 ${tuning.missedGapSec} 秒`
            + `${tuning.path && tuning.maxAutonomousWakes === 8 && tuning.idleStopMin === 3 && tuning.missedGapSec === 60 ? '（默认）' : `（${tuning.path}）`}`
            // 感官模式：四档（both / vision / audio / none）里现在选的是哪一档 ——
            // 不然"灯怎么是橙色/灰色"要去翻配置才知道
            + `\n当前感官模式：${({ both: '视听都开', vision: '仅看（起画面、不起耳朵）', audio: '仅听', none: '无（都不开）' })[runner.mode?.()] ?? '视听都开'}`
              + '（写回 see-now.json 的 mode，重开 DSH 沿用）'
            // 区域：只看一小块时，模型得知道自己看到的不是整屏
            + `\n区域：${regionText(s.lastSource?.region ?? loadRegion()) ?? '整屏'}`
            // 能力状态：固定枚举，一行看全「现在能不能用」；非 ready 带原因
            + (capText ? `\n能力：${capText}` : '')
            // 血条（P1c）：框在哪、阈值、最近一次读数；没在采时明说
            + `\n${bloodbarLine(loadBloodbar(), s.bloodbar?.reading ?? null, {
              lastBelowAt: s.bloodbar?.lastBelowAt,
              ocr: s.bloodbar?.ocr && s.bloodbar.ocr.available === false ? false : null,
            })}`
            // 屏幕文字流（P1 第 2 步）：四个数 + OCR 可用性 —— 「字怎么没进来」先看这行
            + `\n${textStatusLine(s.text)}`
            // 声音单独一行：听不到声音时第一个要看的就是这里
            + `\n声音：${voiceLine}`
            // 朗读范围是热读的（设置卡点完立即生效），别拿 apply 时的快照 —— 那会让改完
            // 不重启的档位在 status 里显示旧值（2026-12-12 实测：文件是 reaction，行里还是 notify）。
            + `\n朗读范围：${SPEAK_NAME[speakScopeNow()] ?? speakScopeNow()}`
            // 重启告别：宿主活着时预渲染、窗在杀完旧进程后播（见 restart-bye.js）
            + `\n重启播报：${restartByeLine()}`
            // 听声音（视频里的台词）：**"它不知道台词"时第一个要看的就是这一行**
            + `\n听声音：${listenLine(s.listen)}`
            // 留底（黑听抬头 P2-A）：帧数 / 内存 / 采集是否还活着
            + (liftText ? `\n${liftText}` : '')
            // 档位与今日计数（P2-B）：关掉留底时整段都不出现
            + (liftText ? `\n${liftGearLine(lp, s.lift, todayCounts())}` : '')
            // 宿主 cookie 拥挤度：只快满了才出现（满了之后插件根本起不来，提醒不到）
            + cookieWarnLine(),
          meta: { ...s, voice, loop: lp, window: windowReport(), offload: offload.state() },
        };
      }

      return { text: `未知 action: ${action}（可用 ${ACTION_VALUES.join(' / ')}）`, meta: { action } };
    },
  };

  /**
   * 注册工具。**单独兜住"已经被别人注册过"**：装了两次（profile 的 bundles 里有一份、
   * 又在 patch 里插了一份）时这里会抛 `tool "see_now" is already registered`。
   * 以前这句会一路冒到 `apply()` 的兜底里，把整个插件判死 —— 连窗和循环都不起。
   * 现在只记一行，让已经注册的那一份继续工作。
   */
  try {
    disposers.push(ctx.tools.register(defineTool(toolObj)));
    // 注册成功要留一行：出问题时"加载失败"（有 plugin-error.log）和"装了两份、被去重"
    // 是两回事，没有这行只能靠猜。
    log(`已注册工具 ${TOOL_NAME}（v${VERSION}）`);

    /**
     * 重启告别的一句：宿主活着的时候先把 wav 渲染好 —— 窗在宿主死后才能播（见
     * `src/restart-bye.js`）。**不 await**：edge 合成要一两秒，不能挡注册和窗口连接；
     * 生成失败只记一行，重启时窗读不到 wav 就不播。
     */
    void ensureRestartBye({ log }).then((r) => {
      if (r?.disabled) log('重启播报：关闭（see-now.json 的 restartBye 为空）');
      else if (!r?.ok) log(`重启播报：没生成（${r?.reason ?? '未知原因'}）`);
      else if (!r?.cached) log(`重启播报：已生成 ${restartByeLine()}`);
    }).catch(() => { /* 声音是可选能力，生成失败不影响任何东西 */ });
    /** 旁观者那句（「嗯？DSH在重启？」）同样要预渲染成 wav：窗按钮那一路没有发起点可等。 */
    void ensureRestartHello({ log }).catch(() => { /* 同上 */ });

    /**
     * 周期检查重启播报的缓存（2026-12-04 实报：声音档切了，wav 还停在上一档）。
     *
     * 为什么用定时器而不是监听 `voice.json`：宿主没有文件监视，切档是窗写文件。
     * `ensureRestartBye` 内部按指纹比对，没变时只读几个小文件；2 秒一拍覆盖
     * 「切完档 → 过一会儿点重启」这个窗口。切档后如果马上调了 `see_now`，
     * 工具入口那一刀会立刻刷新，不用等满 2 秒。
     */
    const byeTimer = setInterval(() => {
      void ensureRestartBye({ log });
      void ensureRestartHello({ log });
    }, 2_000);
    if (typeof byeTimer.unref === 'function') byeTimer.unref();
    disposers.push(() => clearInterval(byeTimer));

    /**
     * 宿主坐标 + 重启回执（2026-11-27，`0.1.1-more.39`）。
     *
     * **放在注册成功之后**：`host.json` 是新的 ⇒ 这一次真的起来了、工具注册过了。
     * 窗口的「重启 DSH」靠它拿 exe / app pid；回来之后也靠这条路径把回执写进窗里 ——
     * 窗口自己写不了成功回执，它不知道新进程到底加载了哪一版。
     */
    try {
      writeHostInfo({ dir: chatDir(), version: VERSION, log });
      const back = finishRestart({ dir: chatDir(), hostPid: process.pid, version: VERSION, log });
      if (back) {
        /**
         * **两种回执**（2026-12-04 用户定）：
         *
         * - 窗里那条可见提示（`appendNotice`）：只告知「已回到 v…」，没有命令、**不叫醒模型**；
         *   发给窗绑定的会话，谁看见都行。
         * - 模型侧回执（`wakeSession`）：带着「继续刚才没做完的事」，**只投给发起排重启的
         *   会话** —— 投给谁，谁就会非预期地开始跑。没发起重启的绑定会话 A 只收前者。
         * - 窗自己点的重启没有发起者：只留窗里那条提示，谁都不叫醒。
         */
        log(back.text);
        try { appendNotice(back.text, boundSessionNow() ?? ''); } catch { /* 写不进窗口流不算失败 */ }
        const sid = String(back.intent?.session || '');
        const boundNow = boundSessionNow();
        if (sid) {
          /**
           * 回执要**自己走进会话**（2026-11-27 指出）：只写进窗和文件的话，模型得靠
           * 下一次主动 `status` 去要，闭环就断在这里。用宿主自己的 followup 路径投一条
           * 「系统回执」，下一轮它就在上下文里了。
           */
          try {
            const w = await wakeSession(ctx, {
              sessionId: sid, text: restartWakeText(back.text), sourceKind: 'see-now',
            });
            log(w?.ok ? `回执已送进会话 ${sid}（${w.via}）` : `回执送不进会话：${w?.reason ?? '?'}`);
            /**
             * flush 成功 ≠ 模型收到：回执还在收件箱里，要等这一轮起来才拼进请求
             * （2026-12-04 实测：flush 15:59:00 → turn/start 15:59:07 → 回执进请求 15:59:09）。
             * 所以这里只登记，等回执消息自己的 `user/message` 事件（见 `session/event` 钩子）。
             */
            if (w?.ok) {
              pendingRestartBack = { sid, messageId: w.messageId ?? '', at: Date.now() };
            }
          } catch (e) {
            log(`回执送进会话出错：${e?.message ?? e}`);
          }
          /**
           * 绑定的不是发起会话：它只收到窗里那条告知，没有回执可等 ——
           * 回来这句就在写回执的**同一刻**念，走旁观者那句（2026-12-04 用户定）。
           */
          if (boundNow && boundNow !== sid) {
            void speakFixedLine(RESTART_BACK_OBSERVER, 'restart-back');
          }
        } else {
          log('窗发起、没有发起会话：只留窗里那条告知，不叫醒模型（叫醒会让它非预期地跑起来）');
          /**
           * 中性句，不是三句轮换（2026-12-04 用户定）：没人被叫停，也就没人「继续」。
           * 这句要在**写回执的同一刻**念 —— 这个场景没有模型回合可以对齐，
           * 窗里那条「已回到 v…」就是唯一的锚（再等就永远等不到）。
           */
          void speakFixedLine(RESTART_BACK_OBSERVER, 'restart-back');
        }
      }
    } catch (e) {
      log(`宿主坐标写不进：${e?.message ?? e}`);
    }

    /**
     * **DSH 版本变了就提醒会话一次**（2026-12-13）。
     *
     * 为什么在这里：插件依赖 DSH 的内部接口和托管 Python，升级后坏掉是正常预期；
     * 而「升级了没有」只有启动那一刻看得到。提醒只发一次 —— 投进**窗绑定的会话**
     * （不是任意会话：投给谁谁就会跑起来），没有绑定就挂 `pendingUpgrade`，
     * 等下一次 `status` 补一句。**不自动跑复验**，跑不跑由收到的人判断。
     */
    try {
      dshVersion = readDshVersion();
      const up = noteUpgrade({ dir: chatDir(), version: dshVersion, log });
      if (up.changed) {
        pendingUpgrade = { from: up.from, to: up.to };
        try {
          appendNotice(`DSH 版本变化：${up.from} → ${up.to}（复验：npm run check:upgrade）`, boundSessionNow() ?? '');
        } catch { /* 窗里那条写不进不影响会话提醒 */ }
        const sid = boundSessionNow();
        if (sid) {
          try {
            const w = await wakeSession(ctx, {
              sessionId: sid, text: upgradeNoticeText(up.from, up.to), sourceKind: 'see-now',
            });
            log(w?.ok ? `升级提醒已送进会话 ${sid}（${w.via}）` : `升级提醒送不进会话：${w?.reason ?? '?'}`);
            if (w?.ok) {
              markNotified({ dir: chatDir(), log });
              pendingUpgrade = null;
            }
          } catch (e) {
            log(`升级提醒送进会话出错：${e?.message ?? e}`);
          }
        } else {
          log('DSH 版本变化：没有绑定会话，提醒留到下一次 status');
        }
      } else if (up.pending) {
        pendingUpgrade = { from: up.from, to: up.to };
        log('DSH 版本变化：上次没送到，这一次 status 里补一行');
      } else if (!up.ok) {
        log(`升级检查跳过：${up.reason}`);
      }
    } catch (e) {
      log(`升级检查失败：${e?.message ?? e}`);
    }
  } catch (e) {
    const msg = String(e?.message ?? e);
    if (!/already registered/i.test(msg)) throw e;
    /**
     * 装了两份：另一份已经在供货。**这一份必须整个退掉** —— 只是"不注册工具"的话，
     * 它的 runner / 常驻循环 / 窗口照样起来，于是同一个模型被两套循环各叫一次。
     */
    log(`工具 ${TOOL_NAME} 已经注册过了（${msg}）—— 这一份直接退出，避免两套循环同时叫醒模型`);
    for (const d of disposers.reverse()) { try { d?.(); } catch { /* 收不干净也不能再炸 */ } }
    return () => {};
  }

  /**
   * 左上角入口的 Host 半侧（`POST /dsh-see-now-window/open`）。
   *
   * **放在工具注册成功之后**：装了两份时上面会提前 return，这一份就不会再挂一条
   * 同路径路由。没有 Web 载体时 `registerOpenWindowRoute` 自己静默跳过。
   */
  registerOpenWindowRoute(ctx, { log });

  /**
   * 设置页的只读状态（`GET /api/see-now-more/status`，2026-12-06）。
   *
   * 只读：`see-now.json` 里的阈值是开发者调参面，不是用户设置。页面只显示「现在是什么」。
   *
   * Python 探测要真跑一次 `import pyaudiowpatch, numpy`（每个候选 800ms 上限），
   * 所以缓存 5 分钟：状态页是「打开时看一眼」，不是监视线程。
   */
  const settingsExtras = (() => {
    let python = null;
    let pythonAt = 0;
    return () => {
      const now = Date.now();
      if (now - pythonAt > 5 * 60_000) {
        pythonAt = now;
        try { python = findListenPython(); } catch { python = null; }
      }
      let asr = false;
      try { asr = Boolean(ctx?.get?.('speechToText')); } catch { asr = false; }
      let window = null;
      try { window = windowReport(); } catch { /* 窗状态读不到不该让整页失败 */ }
      return {
        version: VERSION,
        window,
        deps: {
          ffmpeg: { ok: Boolean(ffmpeg?.path), path: ffmpeg?.path ?? '', source: ffmpeg?.source ?? '' },
          python: { ok: Boolean(python), path: python ?? '' },
          asr: { ok: asr },
        },
      };
    };
  })();
  registerSettingsRoute(ctx, { log, extras: settingsExtras });

  /**
   * `/seenowmore` 命令（2026-12-06）：宿主侧直达入口，不走模型一轮。
   *
   * 拿不到 `commands` 服务就静默跳过；依赖全部从闭包里注进去 —— 命令不碰单例。
   * `off` 写 `enabled:false` 时通过 `allowed` 临时放开这一个键，不扩设置页白名单。
   */
  const disposeCommand = registerSeenowCommand(ctx, {
    log,
    openWindow: () => openWindow({ log }),
    setWindowHidden: (hidden) => setWindowHidden(hidden, { log }),
    startCapture: () => runner.start({ src: { kind: 'screen' } }),
    ensureLoop: (owner) => ensureLoop(owner),
    setScreenEnabled: (next) => {
      let saved = null;
      try {
        saved = writeTuning({ enabled: Boolean(next) }, { allowed: [...WRITABLE_KEYS, 'enabled'] });
      } catch (e) {
        log(`总开关写盘失败：${e?.message ?? e}`);
      }
      const r = applyGate(next);
      return { enabled: r?.enabled ?? Boolean(next), saved: Boolean(saved?.ok) };
    },
    notifyAgent: async (sid, text) => {
      const target = sid ?? boundSessionNow() ?? lastSessionId;
      if (!target) return { ok: false, reason: 'no-session' };
      const mode = deliveryMode({ running: turnIsRunning(turnStates[target]) });
      return wakeWithRetry({ ctx, sessionId: target, text, log, steer: mode === 'steer' });
    },
    statusText: () => {
      const st = runner.status();
      return `采集：${st?.running ? '在跑' : '没跑'} · 队列 ${st?.pending ?? 0}\n${windowLine()}`;
    },
  });
  if (typeof disposeCommand === 'function') disposers.push(disposeCommand);
  else log(`/${COMMAND_NAME} 没注册：宿主没有 commands 服务（不影响 see_now 工具）`);

  /**
   * 随包操作手册（`skills/see-now/SKILL.md`，2026-12-18）：schema 只留最小语义，
   * 完整 action / 参数细节放这里，宿主有 skill 服务就注册成运行时技能（按需加载）。
   * `skills` 不进 inject：拿不到或 register 抛错只记日志，see_now 照常可用。
   */
  try {
    const offSkill = registerSeeNowSkill(serviceOf(ctx, 'skills'), { log });
    if (typeof offSkill === 'function') {
      disposers.push(offSkill);
      log('已注册技能 see-now（随包操作手册）');
    }
  } catch (e) {
    log(`技能 see-now 注册出错（不影响 see_now 工具）：${e?.message ?? e}`);
  }

  return () => { for (const d of disposers.reverse()) d?.(); };
}
