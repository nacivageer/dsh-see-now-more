/**
 * tuning.js — `~/.dsh/see-now.json`：用户自己的节奏参数。
 *
 * 为什么要这个文件：`MAX_AUTONOMOUS_WAKES`（8 次）和 `IDLE_STOP_MS`（3 分钟）
 * 原来写死在 `loop.js`，而**悬浮窗开着时「3 分钟没人说话」那条不判** ——
 * 于是 8 次叫醒就是实际的最长陪看时长（normal 档 15 秒一次 ≈ 2 分钟）。
 * 想让它多陪一会儿的用户只能改源码，或者每次开新会话先手动 `pace:"calm"`（#8）。
 *
 * 和 voice.json / tts.json / asr.json 一个套路：放 `$DSH_HOME`，不进 profile，
 * 所以 `dsh plugin update` 不会覆盖。**改完要重开 DSH**（启动时读一次，
 * 每帧读盘是拿帧率换便利，不划算）。
 *
 * 所有字段都可选；写错类型就退回默认值并记一条 warn —— 配置永远不该把插件弄挂。
 */

import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';

import { normalizeTextConfig } from './text-band.js';
import { TIER_CURVE_KEYS } from './tiers.js';

/** 关掉悬浮窗之后的四档行为（`onWindowClose`）。顺序 = 卡片里的顺序。 */
export const WINDOW_CLOSE_MODES = Object.freeze(['stop', 'ears', 'rise', 'ghost']);

/** 与 loop.js 的常量保持一致；这里放默认值是为了不形成反向依赖。 */
export const TUNING_DEFAULTS = Object.freeze({
  /**
   * **用户侧的「屏幕读取」总开关**，默认开。
   *
   * 在这之前「别看了」只有 `stop`（模型调的）和关窗；而关窗在我们这儿不算闸 ——
   * `guardReason` 对显式来源放行，模型传个 `source` 还是能看。这一项补的是
   * 用户自己按得下、模型解不开的那道闸。
   *
   * 关掉后 `watch` / `start` / `peek` / `region` 一律硬拒（**连显式 `source` 也不放行**），
   * 且模型没有任何 action 能打开它：唯一入口是悬浮窗里的设置卡。
   *
   * 和「关窗挂断」的区别：挂断允许"显式传了来源"放行（用户明确说了要看什么），
   * 这个开关连显式来源也不放行 —— 它表达的是"我不许你看屏幕"，不是"这一轮不想看"。
   */
  enabled: true,
  /**
   * 折叠条用哪套画法（2026-12-07）：`tk`（默认，抓屏玻璃条）/ `parity`（原 Tk 条内容
   * + 背后一块独立的 layered 半透明垫板，两窗）。
   *
   * 只影响**折叠态**：展开态仍是原来的 Tk + 玻璃帧，两套共用。
   * 窗在**下一次折叠**时现读，不用重启 DSH；设置页的「窗口呈现方式」改的就是它。
   */
  windowRender: 'tk',
  /**
   * 关掉悬浮窗之后默认干什么：`stop`（收工，默认）/ `ears`（留耳）/ `rise`（可抬头）/
   * `ghost`（隐身）。未配置 = 收工 = 老行为。
   */
  onWindowClose: 'stop',
  maxAutonomousWakes: 8,
  idleStopMin: 3,
  defaultPace: 'normal',
  // 「上一句说多久，就等多久再叫下一轮」（见 pacing.js）。false = 退回固定 8 秒。
  speechPacing: true,
  /**
   * 「精炼」朗读的门槛（字）：正文短于这个数就不精炼，照念原文。
   *
   * 为什么不按长度决定精不精炼：用户 2026-12-03 的判据是「看内容」——一条 700 字的
   * 回复可能只有开头和结尾值得听。这个数只挡住"太短、没什么可丢"的消息，
   * 真正的挑选在 `condense.js`（证据/代码丢掉，判断/提问留下）。
   * 0 = 所有消息都过一遍精炼。
   */
  speakCondenseAt: 240,
  /**
   * 重启 DSH 时窗里播的那句话（`restartBye`）。`null` / 空串 = 关掉播报。
   *
   * 为什么放这里而不是插件的工具参数：它是**窗**在宿主死掉之后播的（见
   * `src/restart-bye.js`），不经过任何工具调用；宿主只负责把这句话预渲染成
   * `~/.dsh/see-now/restart-bye.wav`，窗在杀完旧进程后用 winsound 播。
   *
   * 默认用英文拟声 `Uh hum`：中文音色念它比「咳咳」稳（「咳」是多音字，引擎会读成
   * 叹词 hāi，听感像「嘿嘿」）；`A hum` 的 A 会被 SAPI 读成字母，`Uh` 在 edge / SAPI
   * 下都读成半开口的「啊」。语音标记照常：`【…】` 是重读段。
   */
  restartBye: 'Uh hum，我等 dsh 重启好了再说',
  /**
   * 任务模式下 `missed.jsonl` 的「单图内部空窗」阈值（秒）。
   *
   * 一张图里两个 keep 隔多远才算"这里真的没画面"。**不能拿帧间距当空窗**：
   * 正常节拍是 2 帧/张、两帧隔 20 秒，静止时最稀到 30 秒（calm 的 `floorMax`）。
   * 取 60 = 正常间距上界的两倍 —— 再小会把正常节拍写成空档，再大则一分钟的空洞就漏了。
   * 依据：`scripts/spacing-probe.mjs`（真素材 120 秒：帧间距 p90 2 秒；
   * 静止屏幕 20–23 秒）。
   */
  missedGapSec: 60,
  /**
   * 起手用哪档感官：`both` = 视听都开，`vision` = 只看（2026-11-09 用户要求「三种模式各有入口」）。
   *
   * **只持久化前两档**：它们决定「开始看的时候要不要顺带起耳朵」。
   * `audio`（只听）是一次性动作（= `action:"listen"`），不落盘 —— 重开 DSH 时
   * 自动把耳朵拉起来，等于后台常驻一个抓回环的进程，不是用户要的。
   */
  mode: 'both',
  /**
   * 裸采集（没有常驻循环、也没有人取图）闲置多少分钟自动收工。0 = 关掉。
   *
   * 2026-11-09 用户要求（S1）：`action:"start"` 起完忘了 `stop`，ffmpeg 会一直抓到
   * DSH 退出 —— 实测一次 2 分钟空转 1600+ 帧。`idleStopMin` 那条线只管常驻循环。
   */
  idleCaptureMin: 5,
  /**
   * 亮度归一 + 黑边补偿（见 `cuts.js` 的 `normalizeScore`）。默认开。
   *
   * 关掉等于回到绝对分：夜戏/暗调影视剧的真切点只有约 5 分，门槛 12 够不着；
   * 2.39:1 的片子上下黑边把分数打了 75 折。**亮场（V ≥ REF_V）无黑边时它逐位不变**，
   * 所以留着不影响日常屏幕，只在暗场/宽银幕上起作用。
   */
  scoreNormalize: true,
  /**
   * 排布的宽高比容差（`pack.js` 的 `stretch`）。**默认 0 = 一格都不裁**。
   *
   * 老默认 0.3 拿画面换张数：一行里格宽不齐时把整行拉成等高带，最宽格上下各裁 23%、
   * 最窄格左右各裁 23%。本机实测快场景 8.66 → 7.72 帧/张（-11%），静态场景一秒不差
   * （全 1 档时任何 stretch 都是 4.00 帧/张）。**方向不定、图上不留痕**，所以默认取 0；
   * 觉得自己不需要边缘、只想要密度时写 0.2 / 0.3。论证与曲线见 `pack.js` 注释。
   */
  packStretch: 0,
  /**
   * 档位阈值表：`docx`（默认，按文档截图那套标定）/ `perceptual`（按人眼瞬时记忆重标，
   * 一格最多代表 3 秒，中间六道更低 —— 详见 `tiers.js` 的 `PERCEPTUAL_THRESHOLDS`）。
   *
   * **只影响一张图里格子多大**，不改切点门槛、不改「一格代表多少秒」的采帧口径。
   * **只走配置文件，不进工具 schema**（2026-11-27 定）：上游也是这个位置（`tuning.js` + `status`，
   * schema 里只有逐次调用的 `tier`）；模型单次调用没有标定数据判断该切哪套。
   *
   * 建管线时定死（和 `maxFrames` / `strategy` 一样），**改完要重开 DSH**。
   */
  tierCurve: 'docx',
  /**
   * **图库自动省略**（见 `offload.js`）：会话历史里的截图涨到 `imageTrigger` 张时，
   * 一次省到只剩 `imageKeep` 张 —— 走宿主的 `image/offload` 事件，图不再进请求、磁盘也能删。
   *
   * 为什么要两个数：只留 `imageKeep`（一超就省）会让**每出一张图就改一次历史**，前缀缓存
   * 每轮全废，省下的 token 不够付重算的钱。攒批的意义是「攒 200 张才重写一次历史」。
   *
   * `imageTrigger = 0` 关掉整件事；`imageKeep` 必须小于 `imageTrigger`（否则一触发就白省，
   * 这里记一条 warn、`offload.runNow()` 拒绝干活、`status` 照实说）。
   *
   * **只走配置、不进工具 schema**（2026-11-27 定，同 `tierCurve`）：管「全局留多少」的旋钮
   * 不占 schema 的字；schema 已经顶在硬预算上。和 `packStretch` 不同，这两个数是**热读**的
   * —— 交付后的检查在节流窗口外会重新读一次配置，改完 30 秒内生效，不用重开 DSH。
   */
  imageTrigger: 300,
  imageKeep: 100,
});

/**
 * 「听声音」那一链的延迟参数（`see-now.json` 的 `listen` 段）。
 *
 * 这几个数决定"视频里说的话多久之后能变成台词"，是全链路唯一能调的地方：
 *
 * ```
 * 开口 ──silence/maxSeg 断句──▶ 落盘 ──pollMs──▶ 转写 ──▶ 台词可读
 *        └─ liveMin/liveStep：长句不等断句，先给一版临时台词
 * ```
 *
 * `live` 那组是 2026-11-04 加的：实测本地 paraformer 转 1.5 秒音频只要 140ms，
 * 而长句要等 `maxSeg`（3 秒）强切才动 —— **等断句的时间是转写本身的 20 倍**。
 */
export const LISTEN_DEFAULTS = Object.freeze({
  /** 长句「边说边出字幕」：说满 `liveMin` 秒就先转一版，整句落盘后覆盖它。 */
  live: true,
  /** 说满这么多秒才发第一版快照。1.0 秒的片段质量明显掉（实测丢一半），1.5 可用，1.8 稳。 */
  liveMin: 1.8,
  /** 之后每这么多秒刷新一次。**别低于 1.0** —— 转写服务是串行的，压太密只会互相排队。 */
  liveStep: 1.2,
  /** 静音多久算一句说完。0.35 是"人话气口"的下限，再低会把"第一个维/度是技术"切成两半。 */
  silence: 0.35,
  /** 一句话最长多少秒强切。长句靠 `live` 提前出字幕，这里不必再压。 */
  maxSeg: 3.0,
  /** Node 扫目录的间隔（毫秒）。直接计进延迟，200 → 100 净省 100ms。 */
  pollMs: 100,
  /**
   * 声源。`auto`（默认）= 先试**按进程抓**（只收目标进程树，自己的 TTS 进不来），
   * 起不来就回落整机回环；`device` = 只抓整机回环（旧行为）；`process` = 只抓进程树，
   * 起不来直接报错、不悄悄回落。
   *
   * 为什么要有它：整机回环里 AI 的 TTS 和视频混在一条流上，旧办法是**每念一句就装聋**
   * （`quiet-until` 窗口），40 字聋 16 秒，视频台词和用户说话一起丢。按进程分轨之后
   * 根本没有自己的声音，窗口才关得掉。
   */
  source: 'auto',
  /**
   * `source=auto|process` 时抓哪个进程（`chrome` / `chrome.exe` 都行）。
   * 空 = 自动挑"当前正在出声、且不是播放器"的那个（排除 ffplay / breeze 这些 TTS 侧进程）。
   */
  targetProcess: '',
});

/** `listen.source` 的合法值。 */
export const LISTEN_SOURCES = Object.freeze(['auto', 'device', 'process']);

/** 可用节奏。和 runner.js 的 PACES 同步，但不在模块层 import（避免环形依赖）。 */
export const PACES_KEYS = Object.freeze(['calm', 'normal', 'dense', 'game-economic']);

/**
 * 「黑听抬头」（lift）段的默认值（`see-now.json` 的 `lift` 段）。
 *
 * 四档的机读名（`lift.jsonl` 的 `level` 字段，和 `see-now-listen-lift.md` 一一对应）：
 *   alarm = 警觉（只记一笔）→ glance = 瞥（取 1 帧）→ look = 看（叫醒）→ chase = 追（连续看）
 *
 * `holdSec`：抬头之后多久自动回落。**起算点 = 最后一次语音/对话结束**，不是抬头那一刻
 * （否则长静音里的一次抬头会立刻回）。`0` = 关掉自动回落（一直保持到收工线）。
 */
export const LIFT_DEFAULTS = Object.freeze({
  enabled: true,
  level: 'glance',
  holdSec: 15,
});

/** 可用档位。顺序就是成本梯度，越往后越贵。 */
export const LIFT_LEVELS = Object.freeze(['alarm', 'glance', 'look', 'chase']);

function dshHome(env) {
  return env.DSH_HOME || join(env.USERPROFILE || env.HOME || homedir(), '.dsh');
}

export function tuningPath(env = process.env) {
  return join(dshHome(env), 'see-now.json');
}

const clampInt = (value, min, max, fallback) => {
  const n = Number(value);
  return Number.isInteger(n) && n >= min && n <= max ? n : fallback;
};

const clampNum = (value, min, max, fallback) => {
  const n = Number(value);
  return Number.isFinite(n) && n >= min && n <= max ? n : fallback;
};

/**
 * `listen` 段。每项都夹在自己那段区间里，越界退回默认并记一条 warn ——
 * 写成 `"silence": "0.3"`（字符串）这种也必须能跑，配置不该把听声音弄停。
 */
function readListen(raw) {
  const src = (raw && typeof raw === 'object' && !Array.isArray(raw)) ? raw : {};
  const out = { ...LISTEN_DEFAULTS };
  const bad = [];

  if (src.live !== undefined) {
    if (typeof src.live === 'boolean') out.live = src.live;
    else bad.push('listen.live 只能是 true / false');
  }
  const num = (key, min, max) => {
    if (src[key] === undefined) return;
    /**
     * **比的是原值合不合法，不是「规范化后等不等于默认」**（2026-12-06 修）。
     *
     * 旧写法 `clampNum(...)` 后比 `v !== out[key]`：任何**合法但非默认**的值
     * （比如 silence 0.6、maxSeg 6）都会被报成「必须在区间内」——设置页第一次
     * 把 warnings 显示出来时才看见。手改配置的人一直没察觉，因为这条只进日志。
     */
    const n = Number(src[key]);
    if (Number.isFinite(n) && n >= min && n <= max) {
      out[key] = n;
      return;
    }
    bad.push(`listen.${key} 必须在 ${min}–${max} 之间（秒）`);
  };
  num('liveMin', 0.8, 6);
  num('liveStep', 0.4, 4);
  num('silence', 0.15, 1.5);
  num('maxSeg', 0.8, 15);

  if (src.pollMs !== undefined) {
    // 同 `num()`：比原值合不合法。旧写法在「越界退回的值恰好等于默认」时静默放过
    // ——pollMs 写 5 → clampInt 回 100 = 默认，`v !== out.pollMs` 为假，一条 warning 都没有。
    const n = Number(src.pollMs);
    if (Number.isInteger(n) && n >= 50 && n <= 1000) out.pollMs = n;
    else bad.push('listen.pollMs 必须是 50–1000 的整数（毫秒）');
  }
  // 快照间隔必须小于强切上限，否则一遍都发不出来
  if (out.live && out.liveStep > out.maxSeg) {
    bad.push('listen.liveStep 不能大于 maxSeg，已按 maxSeg 收窄');
    out.liveStep = out.maxSeg;
  }

  // 声源：写错就退回 auto（回落链会兜住），但要报一条 —— 静默退回最坏的情况是
  // 用户以为开了进程分轨、其实还在整机回环里装聋。
  if (src.source !== undefined) {
    if (LISTEN_SOURCES.includes(src.source)) out.source = src.source;
    else bad.push(`listen.source 只能是 ${LISTEN_SOURCES.join(' / ')}`);
  }
  if (src.targetProcess !== undefined) {
    if (typeof src.targetProcess === 'string') out.targetProcess = src.targetProcess.trim();
    else bad.push('listen.targetProcess 必须是字符串（进程名，如 chrome）');
  }
  return { listen: out, warnings: bad };
}

/**
 * `lift` 段：黑听抬头的开关、默认档与回落时间。
 *
 * 这里只做「配置怎么读、越界怎么办」；机制本身（纯函数）在
 * `lift-pool.js` / `lift-triggers.js`。写成非法值时退回默认并记一条 warn ——
 * 配置不该把黑听弄停。
 */
function readLift(raw) {
  const src = (raw && typeof raw === 'object' && !Array.isArray(raw)) ? raw : {};
  const out = { ...LIFT_DEFAULTS };
  const bad = [];

  if (src.enabled !== undefined) {
    if (typeof src.enabled === 'boolean') out.enabled = src.enabled;
    else bad.push('lift.enabled 只能是 true / false，已用默认 true');
  }

  if (src.level !== undefined) {
    const want = typeof src.level === 'string' ? src.level.trim() : '';
    if (LIFT_LEVELS.includes(want)) out.level = want;
    else bad.push(`lift.level 只能是 ${LIFT_LEVELS.join(' / ')}（警觉/瞥/看/追），已用默认 glance`);
  }

  if (src.holdSec !== undefined) {
    const v = clampInt(src.holdSec, 0, 600, LIFT_DEFAULTS.holdSec);
    // 比的是「原值有没有被接受」，不是「等不等于默认」—— 0 是合法值（关掉自动回落）
    if (Number(src.holdSec) !== v) {
      bad.push('lift.holdSec 必须是 0–600 的整数（秒，0 = 关掉自动回落），已用默认 15');
    }
    out.holdSec = v;
  }

  return { lift: out, warnings: bad };
}

/**
 * `mirror` 段：浮窗镜像主窗用户消息（2026-11-26）。
 *
 * 两个开关都默认开 —— 要的就是"用户在主窗说的话浮窗也看得见"；
 * `users:false` 是一键 kill switch（实时 + 回填一起停），`backfill:false`
 * 只停启动 / 换绑时的历史回填，实时镜像照旧。
 *
 * 不做设置页开关：设置页在共用的 `window.py` 里，越过扩展区；改配置即可。
 */
function readMirror(raw) {
  const src = (raw && typeof raw === 'object' && !Array.isArray(raw)) ? raw : {};
  const out = { users: true, backfill: true };
  const bad = [];
  for (const key of ['users', 'backfill']) {
    if (src[key] === undefined) continue;
    if (typeof src[key] === 'boolean') out[key] = src[key];
    else bad.push(`mirror.${key} 只能是 true / false，已用默认 true`);
  }
  return { mirror: out, warnings: bad };
}

/**
 * 绑定的会话 id（`session`）。
 *
 * 为什么要有它：`session/event` 钩子会把**每个会话**的模型正文都写进同一条
 * `chat.jsonl`，循环的 owner 又跟着"最近说话的那个会话"漂移 —— 于是悬浮窗里
 * 混着好几个会话的话，在窗里说的话也不一定投回原会话。
 *
 * 写上这个字段之后：窗里只出现这个会话的话，窗里打字的投递目标也钉死它。
 * 不写 = 维持旧行为（不绑定）。
 */
function readBoundSession(raw, warnings) {
  if (raw.session === undefined || raw.session === null) return null;
  if (typeof raw.session !== 'string' || !raw.session.trim()) {
    warnings.push('session 必须是非空的会话 id 字符串，已忽略（不绑定会话）');
    return null;
  }
  const session = raw.session.trim();
  if (!/^session-[0-9a-zA-Z-]+$/.test(session)) {
    warnings.push(`session 看着不像会话 id（应该形如 session-…），已按原样使用：${session}`);
  }
  return session;
}

/**
 * 把绑定会话写回 `see-now.json`（2026-11-27：从 GUI 打开悬浮窗时用）。
 *
 * 读-改-写整份文件，保留 `mode` / `listen` 等别的键。写法和窗口侧
 * `window.py` 的 `_write_bound_session` 逐字节一致（`indent=2`、无尾随换行、
 * `.json.tmp` 再 rename），所以两边谁写都不会抹掉对方刚写的字段。
 *
 * 不在这里校验会话存在 —— 那是调用方（`open-window.js`）的事；这个函数只管落盘。
 *
 * @returns {{changed:boolean, path:string, session:string, error?:string}}
 */
export function writeBoundSession(sid, { env = process.env, log = () => {} } = {}) {
  const id = String(sid ?? '').trim();
  const path = tuningPath(env);
  if (!id) return { changed: false, path, session: id };
  let cfg = {};
  try {
    cfg = JSON.parse(readFileSync(path, 'utf8').replace(/^\uFEFF/, '')) ?? {};
  } catch { cfg = {}; }
  if (!cfg || typeof cfg !== 'object' || Array.isArray(cfg)) cfg = {};
  if (cfg.session === id) return { changed: false, path, session: id };
  cfg.session = id;
  try {
    mkdirSync(dirname(path), { recursive: true });
    const tmp = `${path}.tmp`;
    writeFileSync(tmp, JSON.stringify(cfg, null, 2), 'utf8');
    renameSync(tmp, path);
  } catch (e) {
    const error = String(e?.message ?? e);
    log(`写 ${path} 失败：${error}`);
    return { changed: false, path, session: id, error };
  }
  log(`绑定会话写回配置：${id}`);
  return { changed: true, path, session: id };
}

/**
 * @param {{env?:NodeJS.ProcessEnv, readFile?:typeof readFileSync}} [opts]
 * @returns {{enabled:boolean, onWindowClose:string, maxAutonomousWakes:number, idleStopMin:number,
 *            idleStopMs:number, defaultPace:string, session:string|null, path:string, warnings:string[]}}
 */
export function readTuning({ env = process.env, readFile = readFileSync } = {}) {
  const path = tuningPath(env);
  const warnings = [];
  let raw = {};
  try {
    // 带 BOM 的 see-now.json（记事本 / PowerShell 5.1 的默认产物）JSON.parse 会直接抛：
    // 不剥掉的话整份配置按默认值走 —— 用户写的 `enabled:false` 静默失效。
    raw = JSON.parse(readFile(path, 'utf8').replace(/^\uFEFF/, '')) ?? {};
    if (typeof raw !== 'object' || Array.isArray(raw)) {
      warnings.push('see-now.json 不是 JSON 对象，整份忽略');
      raw = {};
    }
  } catch (err) {
    // ENOENT 是正常的（没配过）；其它错误要说出来，否则用户改坏了也不知道
    if (err?.code !== 'ENOENT') warnings.push(`see-now.json 读不了：${err?.message ?? err}`);
    raw = {};
  }

  /**
   * 总开关。**只认真正的布尔** —— 写成 `"false"` 是最容易踩的坑（字符串是真值，
   * 用户以为关掉了、实际一直开着），所以类型不对就报出来并回默认（开）。
   */
  let enabled = TUNING_DEFAULTS.enabled;
  if (raw.enabled !== undefined) {
    if (typeof raw.enabled === 'boolean') enabled = raw.enabled;
    else warnings.push(`enabled 只能是 true / false（收到 ${JSON.stringify(raw.enabled)}），已用默认 true`);
  }

  /** 折叠条画法：`tk`（抓屏玻璃条）/ `parity`（原条内容 + 独立垫板）。写错回默认并报出来。 */
  let windowRender = TUNING_DEFAULTS.windowRender;
  if (raw.windowRender !== undefined) {
    const want = typeof raw.windowRender === 'string' ? raw.windowRender.trim() : '';
    if (want === 'tk' || want === 'parity') windowRender = want;
    else {
      warnings.push('windowRender 只能是 tk / parity'
        + `（收到 ${JSON.stringify(raw.windowRender)}），已用默认 tk`);
    }
  }

  /** 关掉悬浮窗之后默认行为。写错值回默认 `stop`（= 现在这套行为），并报出来。 */
  let onWindowClose = TUNING_DEFAULTS.onWindowClose;  if (raw.onWindowClose !== undefined) {
    const want = typeof raw.onWindowClose === 'string' ? raw.onWindowClose.trim() : '';
    if (WINDOW_CLOSE_MODES.includes(want)) onWindowClose = want;
    else {
      warnings.push(`onWindowClose 只能是 ${WINDOW_CLOSE_MODES.join(' / ')}`
        + `（收到 ${JSON.stringify(raw.onWindowClose)}），已用默认 stop（收工）`);
    }
  }

  const maxAutonomousWakes = clampInt(
    raw.maxAutonomousWakes, 1, 200, TUNING_DEFAULTS.maxAutonomousWakes,
  );
  if (raw.maxAutonomousWakes !== undefined && maxAutonomousWakes === TUNING_DEFAULTS.maxAutonomousWakes) {
    const n = Number(raw.maxAutonomousWakes);
    if (!(Number.isInteger(n) && n >= 1 && n <= 200)) {
      warnings.push('maxAutonomousWakes 必须是 1–200 的整数，已用默认 8');
    }
  }

  // 0 = 关掉这条收工线（愿意一直陪着的人自己负责）
  const idleStopMin = clampInt(raw.idleStopMin, 0, 1440, TUNING_DEFAULTS.idleStopMin);
  if (raw.idleStopMin !== undefined && Number(raw.idleStopMin) !== idleStopMin) {
    warnings.push('idleStopMin 必须是 0–1440 的整数（分钟），已用默认 3');
  }

  let defaultPace = TUNING_DEFAULTS.defaultPace;
  if (typeof raw.defaultPace === 'string' && raw.defaultPace.trim()) {
    const want = raw.defaultPace.trim();
    if (PACES_KEYS.includes(want)) defaultPace = want;
    else warnings.push(`defaultPace 只能是 ${PACES_KEYS.join(' / ')}，已用默认 normal`);
  }

  // true / "follow" = 按上一句时长排；"guard" = 旧间隔与说完取更晚；false = 关掉
  let speechPacing = TUNING_DEFAULTS.speechPacing;
  if (raw.speechPacing !== undefined) {
    if (typeof raw.speechPacing === 'boolean') speechPacing = raw.speechPacing;
    else if (raw.speechPacing === 'guard') speechPacing = 'guard';
    else warnings.push('speechPacing 只能是 true / false / "guard"，已用默认 true');
  }

  const missedGapSec = clampInt(
    raw.missedGapSec, 5, 3600, TUNING_DEFAULTS.missedGapSec,
  );
  if (raw.missedGapSec !== undefined && missedGapSec === TUNING_DEFAULTS.missedGapSec) {
    const n = Number(raw.missedGapSec);
    if (!(Number.isInteger(n) && n >= 5 && n <= 3600)) {
      warnings.push('missedGapSec 必须是 5–3600 的整数（秒），已用默认 60');
    }
  }

  const listenCfg = readListen(raw.listen);
  warnings.push(...listenCfg.warnings);

  const liftCfg = readLift(raw.lift);
  warnings.push(...liftCfg.warnings);

  const mirrorCfg = readMirror(raw.mirror);
  warnings.push(...mirrorCfg.warnings);

  /**
   * 屏幕文字流（P1 第 2 步）：`text` 段的校验在 `text-band.js` 里（纯函数、单测过），
   * 这里只把警告并进 tuning 的总账 —— 和 listen / lift / mirror 一个姿势。
   */
  const textCfg = normalizeTextConfig(raw.text);
  warnings.push(...textCfg.warnings);

  const session = readBoundSession(raw, warnings);

  /**
   * 「精炼」门槛（字）：低于这个数不精炼，照念原文。0 = 全部消息都过一遍。
   * 越界退回默认并记一条 warn —— 和同一份配置里其它数值项一个姿势。
   */
  const speakCondenseAt = clampInt(
    raw.speakCondenseAt, 0, 20000, TUNING_DEFAULTS.speakCondenseAt,
  );
  if (raw.speakCondenseAt !== undefined && speakCondenseAt === TUNING_DEFAULTS.speakCondenseAt) {
    const n = Number(raw.speakCondenseAt);
    if (!(Number.isInteger(n) && n >= 0 && n <= 20000)) {
      warnings.push(`speakCondenseAt 必须是 0–20000 的整数（0 = 全部精炼），已用默认 ${TUNING_DEFAULTS.speakCondenseAt}`);
    }
  }

  /**
   * 重启播报的台词：字符串 = 用这句；`null` / `false` / 空串 = 关。
   *
   * 为什么空串也算关、而不回默认：用户想关掉播报时，「删掉这一行」和「留一个空串」
   * 都是很自然的写法，两种都该静默；类型写错（数字 / 数组）才回默认并报出来。
   */
  let restartBye = TUNING_DEFAULTS.restartBye;
  if (raw.restartBye !== undefined) {
    if (raw.restartBye === null || raw.restartBye === false) restartBye = null;
    else if (typeof raw.restartBye === 'string') restartBye = raw.restartBye.trim() || null;
    // 一组台词：每次启动挑一句（2026-12-04）。空数组 = 关掉播报。
    else if (Array.isArray(raw.restartBye)) {
      const list = raw.restartBye.filter((x) => typeof x === 'string' && x.trim()).map((x) => x.trim());
      restartBye = list.length ? list : null;
    } else warnings.push('restartBye 必须是字符串或字符串数组（null / 空 = 关掉重启播报），已用默认台词');
  }

  /**
   * 感官模式：`see_now({mode})` 选过之后会写回这里，所以重开 DSH 沿用上次那档。
   * 写错（比如把一次性的 `audio` 写进配置）就退回默认并记一条 warn。
   */
  const idleCaptureMin = clampInt(
    raw.idleCaptureMin, 0, 240, TUNING_DEFAULTS.idleCaptureMin,
  );
  if (raw.idleCaptureMin !== undefined && Number(raw.idleCaptureMin) !== idleCaptureMin) {
    warnings.push(`idleCaptureMin 必须是 0–240 的整数（分钟，0 = 关掉），已用默认 ${TUNING_DEFAULTS.idleCaptureMin}`);
  }

  let mode = TUNING_DEFAULTS.mode;
  if (raw.mode !== undefined) {
    // 四档都写配置（2026-11-19 悬浮窗设置页）：both / vision / audio / none。
    // `audio` 以前被当成"一次性动作"拒绝写盘，现在它就是「仅听」那一档的持久值。
    if (raw.mode === 'both' || raw.mode === 'vision'
        || raw.mode === 'audio' || raw.mode === 'none') mode = raw.mode;
    else {
      warnings.push('mode 只能是 "both"（视听都开）/ "vision"（仅看）/ "audio"（仅听）/ "none"（都不开）'
        + '，已用默认 both');
    }
  }

  // 只认真正的布尔：写成 `0` / `"false"` 是最容易踩的坑 —— `"false"` 是真值，
  // 用户以为关掉了，实际一直开着。所以类型不对就报出来并回默认。
  let scoreNormalize = TUNING_DEFAULTS.scoreNormalize;
  if (raw.scoreNormalize !== undefined) {
    if (typeof raw.scoreNormalize === 'boolean') scoreNormalize = raw.scoreNormalize;
    else warnings.push('scoreNormalize 只能是 true / false，已用默认 true');
  }

  /**
   * 排布容差：0（默认，一格不裁）～ 0.3（老默认，最多裁 23%）。
   * 写成 1 / 30 这种（把百分比当小数）是很自然的手滑，必须报出来而不是悄悄生效。
   */
  let packStretch = TUNING_DEFAULTS.packStretch;
  if (raw.packStretch !== undefined) {
    const n = Number(raw.packStretch);
    if (Number.isFinite(n) && n >= 0 && n <= 0.3) packStretch = n;
    else {
      warnings.push('packStretch 必须是 0–0.3 之间的小数（0 = 一格都不裁，0.3 = 老行为），'
        + `已用默认 ${TUNING_DEFAULTS.packStretch}`);
    }
  }

  /**
   * 图库省略的两个阈值（见 `offload.js` 与 `TUNING_DEFAULTS.imageTrigger` 的注释）。
   *
   * 这里**不夹** `keep < trigger`：配置写坏了要报出来，而不是悄悄改成别的数
   * （夹了以后 `status` 上看到的是夹过的值，和文件里写的对不上，反而更难查）。
   * 真正干活的地方（`offload.runNow`）会拒绝并说清楚。
   */
  let imageTrigger = TUNING_DEFAULTS.imageTrigger;
  if (raw.imageTrigger !== undefined) {
    const n = Number(raw.imageTrigger);
    if (Number.isInteger(n) && n >= 0 && n <= 2000) imageTrigger = n;
    else {
      warnings.push('imageTrigger 必须是 0–2000 的整数（0 = 关掉图库省略），'
        + `已用默认 ${TUNING_DEFAULTS.imageTrigger}`);
    }
  }
  let imageKeep = TUNING_DEFAULTS.imageKeep;
  if (raw.imageKeep !== undefined) {
    const n = Number(raw.imageKeep);
    if (Number.isInteger(n) && n >= 0 && n <= 2000) imageKeep = n;
    else {
      warnings.push('imageKeep 必须是 0–2000 的整数，'
        + `已用默认 ${TUNING_DEFAULTS.imageKeep}`);
    }
  }
  if (imageTrigger > 0 && imageKeep >= imageTrigger) {
    warnings.push(`imageKeep（${imageKeep}）必须小于 imageTrigger（${imageTrigger}），`
      + '否则一触发就白省 —— 现在不会省略');
  }

  /**
   * 档位阈值表（`tierCurve`）：两套里选一套，认不出的值退回 `docx` 并报出来。
   *
   * 上游还有第三个值 `custom`（自填 7 个帧/秒的阈值），**故意没搬**：`perceptual` 还没在
   * 本机真实素材上出过数，先不开这条后门。
   */
  let tierCurve = TUNING_DEFAULTS.tierCurve;
  if (raw.tierCurve !== undefined) {
    const want = typeof raw.tierCurve === 'string' ? raw.tierCurve.trim() : '';
    if (TIER_CURVE_KEYS.includes(want)) tierCurve = want;
    else {
      warnings.push(`tierCurve 只能是 ${TIER_CURVE_KEYS.join(' / ')}`
        + `（收到 ${JSON.stringify(raw.tierCurve)}），已用默认 ${TUNING_DEFAULTS.tierCurve}`);
    }
  }

  return {
    enabled,
    windowRender,
    onWindowClose,
    maxAutonomousWakes,
    idleStopMin,
    idleStopMs: idleStopMin * 60 * 1000,
    defaultPace,
    speechPacing,
    missedGapSec,
    session,
    mode,
    /** 设置页点「模式」时写的时间戳：同一个值再点一次也要重新执行（见 index.js 的 modeWatcher） */
    modeAt: Number(raw.modeAt) || 0,
    /** 游戏模式：临时覆盖节奏，关掉恢复；gameModeAt 同 modeAt，用来识别"又点了一次" */
    gameMode: raw.gameMode === true,
    gameModeAt: Number(raw.gameModeAt) || 0,
    /**
     * 默认清晰度（设置页写的那项）。以前**宿主根本不读它**，卡片改了也白改 ——
     * 2026-11-19 加「检查是否生效」时才发现。`null` = 没配，走 runner 的默认 low。
     */
    quality: ['low', 'standard', 'high', 'ultra'].includes(raw.quality) ? raw.quality : null,
    /**
     * 朗读范围：`off` 关（默认，等于"只有 say 会念"）/ `notify` 只提示有新消息 /
     * `reaction` 陪看循环在跑时念模型这次的反应（截 200 字）/ `full` 精炼（按内容挑着念）。
     * 付费音色（DeepSeek 官方）也能用 `full`：按实际送出去的字数计费，精炼稿通常更短
     * （2026-12-04 放开，以前 full = 全文，付费声音下自动降成 reaction）。
     */
    speakScope: ['off', 'notify', 'reaction', 'full'].includes(raw.speakScope) ? raw.speakScope : 'off',
    /** 「精炼」门槛（字）：低于它照念原文；0 = 全部消息都过一遍（见 TUNING_DEFAULTS） */
    speakCondenseAt,
    /**
     * 重启播报的台词：非空字符串 = 播；`null` = 关（见 `src/restart-bye.js`）。
     * 窗在杀完旧进程后直接播宿主预渲染的 wav，不再读这个值。
     */
    restartBye,
    /** 设置页点「检查当前选项是否生效」的时间戳 */
    checkAt: Number(raw.checkAt) || 0,
    idleCaptureMin,
    scoreNormalize,
    packStretch,
    /** 档位阈值表：`docx` / `perceptual`（见上面的校验块与 `tiers.js`） */
    tierCurve,
    /** 图库省略：涨到 `imageTrigger` 张才动手、一次省到只剩 `imageKeep` 张（0 = 关） */
    imageTrigger,
    imageKeep,
    listen: listenCfg.listen,
    lift: liftCfg.lift,
    mirror: mirrorCfg.mirror,
    /** 屏幕文字流：`{enabled, band, fps, scale, lang, minChars, maxLines, maxChars, …}` */
    text: textCfg.config,
    path,
    warnings,
  };
}

// ------------------------------------------------------------------ 写回（设置页的档位）

/**
 * 设置页能写的键（2026-12-06 起；2026-12-07 加 `windowRender`）。**只放档位用到的键**。
 *
 * 白名单不是「先放开以后再收」：写能力范围就到这里。其它键（`tierCurve`、
 * `missedGapSec`、`listen` 的引擎参数……）是开发者调参面，继续手改 JSON。
 */
export const WRITABLE_KEYS = Object.freeze(['imageTrigger', 'imageKeep', 'idleCaptureMin', 'windowRender']);

/** 读原始 JSON（不做校验）——合并时要保住用户手写、而页面不认识的键。 */
function readRaw(env, readFile) {
  const path = tuningPath(env);
  try {
    const raw = JSON.parse(readFile(path, 'utf8').replace(/^\uFEFF/, '')) ?? {};
    return (typeof raw === 'object' && !Array.isArray(raw)) ? raw : {};
  } catch {
    return {};
  }
}

/**
 * 把设置页提交的键合并进 `see-now.json`。
 *
 * 四条规矩：
 * 1. **只动 `allowed`（默认白名单）**。文件里其它键原样保留；认不出来的键直接拒，不静默丢。
 *    命令入口（`/seenowmore on|off`）要写 `enabled`，通过 `allowed` 临时放开这一个键，
 *    不把它加进设置页白名单。
 * 2. **校验复用 `readTuning`**：把合并后的内容喂给它，警告**变多**才拒 —— 文件里
 *    本来就躺着一处历史错误，不该让页面永远存不进去。
 * 3. **只写提交过的键**，值取规范化之后的；改一个值就只多一行。
 * 4. **写前备份**（`see-now.json.bak`，单份）。备份失败就拒写 —— 覆盖是本地唯一
 *    撤不回的动作，没有退路时宁可不写。
 *
 * @param {object} patch 例如 `{ imageTrigger: 150, imageKeep: 50 }`
 * @returns {{ok:boolean, path:string, values:object, warnings:string[], rejected:string[], backup?:string|null}}
 */
export function writeTuning(patch, {
  env = process.env, readFile = readFileSync, writeFile = writeFileSync,
  rename = renameSync, mkdir = mkdirSync,
  /** 允许写的键；默认是设置页白名单。命令入口用它临时放开 `enabled`。 */
  allowed = WRITABLE_KEYS,
} = {}) {
  const path = tuningPath(env);
  const fail = (...rejected) => ({ ok: false, path, values: {}, warnings: [], rejected });

  if (patch === null || typeof patch !== 'object' || Array.isArray(patch)) {
    return fail('提交的内容必须是 JSON 对象');
  }
  const keys = Object.keys(patch);
  if (!keys.length) return fail('没有要改的字段');
  const unknown = keys.filter((k) => !allowed.includes(k));
  if (unknown.length) return fail(`这一页不能改这些字段：${unknown.join(', ')}`);

  const raw = readRaw(env, readFile);
  const next = { ...raw, ...patch };

  // 规矩 2：拿它自己的校验器判，警告变多就是这次提交的问题
  const before = readTuning({ env, readFile });
  const after = readTuning({ env, readFile: () => JSON.stringify(next) });
  const added = after.warnings.filter((w) => !before.warnings.includes(w));
  if (added.length) return { ok: false, path, values: {}, warnings: before.warnings, rejected: added };

  // 规矩 3：只写提交过的键，值取规范化之后的
  const values = {};
  for (const key of keys) values[key] = after[key];
  const out = { ...raw, ...values };

  // 规矩 4：写前备份（没有旧文件就不备份）；备份失败 = 拒写
  let backup = null;
  let old = null;
  try { old = readFile(path, 'utf8'); } catch { old = null; }
  if (old !== null) {
    backup = `${path}.bak`;
    try {
      writeFile(backup, old, 'utf8');
    } catch (e) {
      return fail(`备份 ${backup} 失败，拒绝写：${e?.message ?? e}`);
    }
  }

  try {
    mkdir(dirname(path), { recursive: true });
    const tmp = `${path}.tmp`;
    writeFile(tmp, `${JSON.stringify(out, null, 2)}\n`, 'utf8');
    // tmp + rename：窗卡那边同时也在写同一个文件（改的是别的键），
    // 半写会让它读到截断的 JSON；rename 是原子的。
    rename(tmp, path);
  } catch (e) {
    return fail(`写 ${path} 失败：${e?.message ?? e}`);
  }

  return { ok: true, path, values, warnings: before.warnings, rejected: [], backup };
}
