/**
 * tool-spec.js — `see_now` 的契约。
 *
 * **注意 `parameters` 的形状**：它是「属性名 → 值 schema」的映射，不是完整的 JSON Schema。
 * 写成 `{ type:'object', properties:{...} }` 会被宿主拒绝：
 * `unsupported JSON schema: parameters.type must be a value schema object`。
 * （`output.schema` 反而是完整 JSON Schema —— 两个形状不一样，别抄错。）
 *
 * 参数**写成什么样，模型就会怎么用**。所以：
 * - 决策类的规则留在 description（什么时候调、要不要等、`say` 必须带）；
 * - 单个参数的规则（默认值、取值范围、配对）留在那个参数上，别在 description 里复述；
 * - 枚举值走 `enum`，别只写在散文里 —— 宿主按 enum 校验，模型也直接看到候选；
 * - `default` 只是注释（宿主不替你填默认值），写出来是为了不用在句子里解释默认档。
 *
 * **体积是有预算的**：这份定义每一步都在宿主的工具前缀里重发，按 2026-11-17 的账，
 * 每 1,000 token ≈ 全历史 ¥1.4。`test/tool-spec.test.mjs` 里有一条上限断言挡着
 * （2026-12-18 起 4,300 字符，从 9,000 压下来），加参数/加长文之前先看那一条。
 * 实测数据、档位推导过程属于 docs；完整操作手册（动作流程、参数细节）在随包发布的
 * `skills/see-now/SKILL.md`，插件在 `apply` 时用 `ctx.skills.register(...)` 注册它。
 * **不加载 skill 时，schema 里的最小语义也必须足够安全地调用常见功能。**
 */

/**
 * 这个工具**最长能被宿主挂多久**（毫秒）。
 *
 * 由宿主的 `dsh-tool-call-timeout-policy` 强制执行：到点不是"返回一张图"，
 * 而是整条调用变成 `tool call timed out after Nms`，并且 `exec.signal` 一起 abort。
 *
 * **必须明显大于 `seconds` 的默认值**：这里曾经写 120_000，而 `seconds` 默认 300 ——
 * 静止屏幕上第 120 秒必定超时（`index.js` 又把超时当"这一轮被取消"）。
 * 陪看那边是 900_000。
 */
export const TOOL_TIMEOUT_MS = 900_000;

/** `seconds` 的默认值：只是**上限**，攒够一张就提前返回。 */
export const DEFAULT_BLOCK_SEC = 300;

/** 工具名。注册日志、报错文案、测试都从这里取，别各处再写一遍字符串。 */
export const TOOL_NAME = 'see_now';

import { ANNOUNCE } from './canned-lines.js';


/**
 * `action` 的全部取值。
 *
 * 三处共用：`enum`（宿主校验 + 模型看到的候选）、`index.js` 认不出动作时的提示、
 * 单测（每个值都必须有分支）。少一个值的后果是实的：`lift` 一度只在 description
 * 里出现、不在这个列表里，于是 `index.js` 的兜底提示教模型「可用 watch / peek /
 * start / stop / status」—— 唤醒文案刚好在叫它调 `lift`。
 */
export const ACTION_VALUES = Object.freeze([
  'watch', 'peek', 'listen', 'lift', 'start', 'stop', 'status', 'window', 'region', 'crop', 'bloodbar', 'pointer',
  'restart', 'repeat', 'announce',
]);

export function seeNowToolSpec() {
  return {
    name: TOOL_NAME,
    description:
      'See the user\'s screen **now** as one sheet of frames; talk via the floating window.\n\n'
      + '- `watch` (default): returns the current screen in ~1s, then blocks until a sheet is ready or the '
      + 'user types. **Call it again right after you reply** — that blocking call IS the pause; never end '
      + 'the turn while they watch. If you stop calling, a full sheet wakes you (`peek`). After the window '
      + 'closes (「关窗后」; default: stop all), do NOT call `see_now` until asked.\n'
      + '- **Master switch.** `reason:"disabled-by-user"` = screen reading is off: not a fault, no retry or '
      + 'parameter reopens it — only they can (「本插件设置」→「屏幕读取」).\n'
      + '- `say` is the only text they see; whether they hear it follows the speech scope (朗读范围). '
      + 'Your normal reply goes unspoken to the window log; never claim nothing is recorded.\n'
      + '- Don\'t narrate repeated views. Unreadable text: retry `quality:"high"`. `台词` = machine ASR '
      + '(homophones); absent ≠ silent.\n'
      + '- Not for recorded video or a series (`bilibili` skill). More: `see-now` skill when available.',
    parameters: {
      action: {
        type: 'string',
        enum: [...ACTION_VALUES],
        default: 'watch',
        description: 'watch 看（默认）；peek 取已凑好的图；listen 只听；lift 取 since 帧（过期回「没了」，不拿当前帧冒充）；'
          + 'status 文本状态；start/stop 开关采集；window 显隐窗；region 用户拖框；crop 1:1 截框；'
          + 'bloodbar 血条（低血只改措辞、不叫醒）；pointer 圈点等待（配 say；未启用别改配置）；'
          + 'restart 排队重启（回执自己会来）；repeat 重读精炼文；announce 播固定句',
      },
      kind: {
        type: 'string',
        enum: [...Object.keys(ANNOUNCE)],
        description: 'announce 固定句类型（见 enum）',
      },
      say: {
        type: 'string',
        description: '气泡文字（2–3 句）；听不听见看朗读范围；语气标记见 skill',
      },
      rounds: {
        type: 'integer',
        default: 1,
        description: 'repeat 倒数第几条被精炼的正文（1=最近）',
      },
      seconds: {
        type: 'integer',
        default: DEFAULT_BLOCK_SEC,
        description: 'watch 阻塞上限秒（300，≤860）',
      },
      minFrames: {
        type: 'integer',
        default: 1,
        description: 'watch 最少帧数；静止时调高省 token',
      },
      quality: {
        type: 'string',
        enum: ['low', 'standard', 'high', 'ultra'],
        default: 'low',
        description: '看不清升档；改档重开采集并返回一张',
      },
      region: {
        type: 'string',
        description: '"x,y,w,h" 物理像素；"off" 清；crop 必填；只看得到可见像素（遮挡照旧）；仅主屏',
      },
      for: {
        type: 'string',
        enum: ['text'],
        description: 'region: text=只框字幕行（"off" 清）',
      },
      pace: {
        type: 'string',
        enum: ['calm', 'normal', 'dense', 'game-economic'],
        default: 'normal',
        description: '粘性；太密/贵→calm，太漏/慢→dense，动作游戏→game-economic',
      },
      scene: {
        type: 'boolean',
        description: '逐帧播报（默认关、粘性、贵）；用户明确要求才开',
      },
      preset: {
        type: 'string',
        enum: ['subtitle'],
        description: 'subtitle=底部 16% 条带（≤4 条）；for:text 按框',
      },
      task: {
        type: 'string',
        description: 'watch 值守；循环不停直到「我回来了」；回来读 missed.jsonl',
      },
      mode: {
        type: 'string',
        enum: ['both', 'vision', 'audio'],
        description: '感官（粘性）：both/vision 写盘，audio=listen 一次性',
      },
      audio: {
        type: 'boolean',
        description: '旧别名：false=vision，true=both；用 mode',
      },
      source: {
        type: 'string',
        enum: ['screen', 'obs', 'camera', 'file', 'window'],
        default: 'screen',
        description: '采集源；window 配 window；file 配 path',
      },
      path: {
        type: 'string',
        description: 'file：视频绝对路径',
      },
      realtime: {
        type: 'boolean',
        description: 'file：1x 播放',
      },
      window: {
        type: 'string',
        description: '标题片段；配 source:"window" 或 bloodbar（"off" 回屏幕）',
      },
      show: {
        type: 'boolean',
        description: 'window：true 显示/false 隐藏（say 看不见）；不传报状态',
      },
      since: {
        type: 'number',
        description: 'lift：epoch 毫秒（t0）；超 10 分钟回「没了」，不拿当前帧冒充',
      },
      read: {
        type: 'boolean',
        description: 'bloodbar：读一次比例',
      },
      threshold: {
        type: 'number',
        default: 0.3,
        description: 'bloodbar：低血阈值 0–1（默认 0.3）；低血只改措辞、绝不叫醒',
      },
      x: {
        type: 'integer',
        description: 'pointer 横坐标（物理像素）',
      },
      y: {
        type: 'integer',
        description: 'pointer 纵坐标（物理像素）',
      },
      label: {
        type: 'string',
        description: 'pointer 圈旁字 ≤40，必填',
      },
      shape: {
        type: 'string',
        enum: ['circle', 'arrow', 'box'],
        default: 'circle',
        description: 'pointer 形状',
      },
      wait: {
        type: 'string',
        enum: ['click', 'change', 'none'],
        default: 'click',
        description: 'pointer：click=等点击 / change=该坐标换窗 / none=立即返回',
      },
      waitMs: {
        type: 'integer',
        default: 20000,
        description: 'pointer 最多等毫秒（1000–120000）',
      },
      radius: {
        type: 'integer',
        default: 60,
        description: 'pointer 圈半径（20–400 像素）',
      },
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        properties: {
          text: { type: 'string', required: true },
          images: { type: 'array', items: { type: 'json' } },
          meta: { type: 'json' },
        },
      },
      render(args, value) {
        return [
          ...(value.images ?? []).map((attachment) => ({ type: 'image', attachment })),
          { type: 'text', text: value.text },
        ];
      },
    },
    timeoutMs: TOOL_TIMEOUT_MS,
    isConcurrencySafe() {
      return false;   // 会话里只有一个采集进程，并发跑会把两张图交错
    },
  };
}
