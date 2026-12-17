/**
 * `see_now` 工具契约单测（2026-11-17）。
 *
 * 为什么要测：`parameters` 是模型唯一能看到的说明书，它跟 `index.js` 的实际读取是两份
 * 各自演化的东西。2026-11-17 量账时一次查出三处漂移：
 *
 *   - `read`（血条读一次）在 `index.js` 里读、在 `action` 的散文里教模型传，却没在
 *     `parameters` 里声明 —— 宿主不拒未声明参数（编译出的对象没有 `additionalProperties:false`），
 *     所以它靠散文活着；描述的散文一压缩，这条路就断了；
 *   - `keep` / `t0` 是没有任何文档的别名（前者等价 `task`，后者等价 `since`）；
 *   - `lift` 在 description 里、也在唤醒文案里（`see_now({action:"lift", since:…})`），
 *     但 `action` 的取值列表和 `index.js` 的兜底提示都没有它。
 *
 * 另外压到 5.4k 字符（≈1.9k token）之后要**挡住回涨**：这份定义每一步都在宿主的工具前缀
 * 里重发，加长文之前先看 `SPEC_BUDGET_CHARS` 那条。
 *
 * 全部只读文件、不起进程、不碰网络。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { seeNowToolSpec, ACTION_VALUES, TOOL_NAME } from '../src/tool-spec.js';
import { PACES, SIZES } from '../src/runner.js';

const ROOT = join(import.meta.dirname, '..');
const read = (...parts) => readFileSync(join(ROOT, ...parts), 'utf8');
const INDEX = read('src', 'index.js');
const spec = seeNowToolSpec();
const declared = Object.keys(spec.parameters);

/**
 * 模型侧体积上限（字符）。留出约 300 字符余量（一两个短说明）：加参数要它自己带说明，
 * 长文请进随包发布的 `skills/see-now/SKILL.md`。2026-12-18 精简：从 9,000 压到 4,300
 * （决策记录「see_now schema 精简（2026-12-18）」；实测约 3,988）。
 */
const SPEC_BUDGET_CHARS = 4300;

test('工具名只有一个真源', () => {
  assert.equal(spec.name, TOOL_NAME);
});

test('`index.js` 读到的每个参数都在 schema 里声明', () => {
  const used = new Set();
  for (const m of INDEX.matchAll(/args\??\.([A-Za-z_][A-Za-z0-9_]*)/g)) used.add(m[1]);
  const missing = [...used].filter((k) => !declared.includes(k));
  assert.deepEqual(missing, [],
    `这些参数 index.js 会读、schema 里没有：${missing.join(', ')} —— `
    + '模型只能从散文里猜到它们，压缩描述时就会失联');
});

test('每个声明都有非空 description', () => {
  for (const [key, value] of Object.entries(spec.parameters)) {
    assert.ok(typeof value.description === 'string' && value.description.trim().length > 0,
      `参数 ${key} 没有 description：模型看到的是一个裸字段名`);
  }
});

test('action 的每个取值在 route 里都有分支（含 lift）', () => {
  assert.ok(ACTION_VALUES.includes('lift'),
    'lift 不在 ACTION_VALUES 里：唤醒文案会叫模型调一个「不存在」的动作');
  for (const value of ACTION_VALUES) {
    assert.ok(INDEX.includes(`action === '${value}'`),
      `action:"${value}" 出现在 schema 里，但 index.js 里没有 \`action === '${value}'\` 分支`);
  }
});

test('enum 的取值都在实现里存在', () => {
  assert.deepEqual(spec.parameters.action.enum, [...ACTION_VALUES],
    'action.enum 必须由 ACTION_VALUES 生成：两处手抄会漂');
  for (const value of spec.parameters.pace.enum) {
    assert.ok(Object.hasOwn(PACES, value), `pace 的 "${value}" 不在 PACES 里（跑起来会被静默忽略）`);
  }
  for (const value of spec.parameters.quality.enum) {
    assert.ok(Object.hasOwn(SIZES, value), `quality 的 "${value}" 不在 SIZES 里（跑起来会被静默忽略）`);
  }
});

test('默认值写在 schema 上，不靠散文解释', () => {
  assert.equal(spec.parameters.action.default, 'watch');
  assert.equal(spec.parameters.pace.default, 'normal');
  assert.equal(spec.parameters.quality.default, 'low');
  assert.equal(spec.parameters.source.default, 'screen');
  assert.equal(spec.parameters.seconds.default, 300);
  assert.equal(spec.parameters.minFrames.default, 1);
});

test('模型侧体积在预算内', () => {
  const size = JSON.stringify({ name: spec.name, description: spec.description, parameters: spec.parameters }).length;
  assert.ok(size <= SPEC_BUDGET_CHARS,
    `see_now 的定义 ${size} 字符，超过预算 ${SPEC_BUDGET_CHARS}：`
    + '这份文字每一步都在前缀里重发（每 1,000 token ≈ 全历史 ¥1.4），长文放 docs');
});

/**
 * 2026-12-18：schema 精简（8,050 → ~3,988）后，决策句与安全边界必须仍然留在 schema，
 * 不能因为搬进 skill 而消失（不加载 skill 时模型也要能安全调用常见功能）。
 */
test('关键决策句留在 description（不随精简搬进 skill）', () => {
  const d = spec.description;
  assert.match(d, /Call it again right after you reply/, 'watch 循环「回复后立刻再调」丢了');
  assert.match(d, /朗读范围/, 'say 可见性 / 朗读范围的交互契约丢了');
  assert.match(d, /disabled-by-user/, '用户关闭屏幕读取的权限边界丢了');
  assert.match(d, /machine ASR/, '台词是机器转写这条丢了');
  assert.match(d, /quality:"high"/, '看不清时改高画质的规则丢了');
  assert.match(d, /Not for recorded video/, '不用于录播视频的边界丢了');
  assert.ok(!/看得见也听得见/.test(d), 'description 不许写回「一律听得见」');
});

test('安全边界留在 schema（不随精简搬去 skill）', () => {
  const p = spec.parameters;
  assert.match(p.action.description, /低血只改措辞、不叫醒/, 'bloodbar 低血不叫醒的边界丢了');
  assert.match(p.action.description, /未启用别改配置/, 'pointer 未启用不许改配置的边界丢了');
  assert.match(p.action.description, /过期回「没了」，不拿当前帧冒充/, 'lift 过期不冒充当前帧的边界丢了');
  assert.match(p.region.description, /遮挡/, 'region 遮挡边界丢了');
  assert.match(p.wait.description, /该坐标换窗/, 'pointer wait:change 的语义丢了');
  assert.match(p.threshold.description, /绝不叫醒/, '低血阈值不触发叫醒的边界丢了');
  assert.match(p.since.description, /不拿当前帧冒充/, 'since 过期不冒充当前帧的边界丢了');
});

test('action 说明仍覆盖全部 action', () => {
  const desc = spec.parameters.action.description;
  for (const value of ACTION_VALUES) {
    assert.ok(desc.includes(value), `action 说明里找不到 ${value}`);
  }
});

/**
 * 2026-12-06：`say` 跟随朗读范围（用户指出「选了固定句提示，窗里回的话仍被念正文」）。
 *
 * 这条守两头：说明里不能再说「听得见」（模型据此做的承诺会打脸），实现必须按范围决定发声。
 */
test('`say` 跟朗读范围：描述与实现都不许写回「一律听得见」', () => {
  const desc = spec.parameters.say.description;
  assert.match(desc, /朗读范围/, 'say 的说明没提朗读范围，模型会以为它总能被听见');
  assert.ok(!desc.includes('看得见也听得见'), 'say 又写成「看得见也听得见」了');
  assert.match(INDEX, /sayScope === 'notify' \? notifyLine\(\)/,
    'notify 档没把 say 换成固定句（NOTIFY_VARIANTS 本来就是「我发了消息，你看一眼」）');
  assert.match(INDEX, /appendSpoken\('assistant', saidShown \?\? said, \{ speak: false \}\)/,
    'say 的写盘不该带发声：出声已经交给 speakFixedLine 按档位处理');
  // 2026-12-12：朗读必须拿原文。`saidShown` 是剥过标记的（气泡用），拿它去合成会把
  // 【…】/〔…〕 的重读、‖ 换气、~ 拖音一起丢掉 —— 适配器只能靠原文认出这些。
  assert.match(INDEX, /speakFixedLine\(sayScope === 'notify' \? notifyLine\(\) : said, 'say'\)/,
    'say 的朗读要传原文 said：传 saidShown 会让重读/换气/拖音标记进不了适配器');
});

/**
 * 2026-12-12：`status` 的「朗读范围」要热读。
 *
 * 设置卡改完立即生效（`speakScopeNow()` 每句现读），但 status 原来用的是 apply 时的
 * `tuning.speakScope` 快照 —— 文件已经变了、行里还是旧值，测 TTS 时会被这行带偏
 * （实测：文件写 reaction，status 仍显示「固定句提示」）。
 */
test('status 的「朗读范围」是热读，不拿 apply 时的快照', () => {
  assert.match(INDEX, /朗读范围：\$\{SPEAK_NAME\[speakScopeNow\(\)\]/,
    'status 里的朗读范围要用 speakScopeNow()（设置卡写盘后立即可见）');
  assert.ok(!/朗读范围：\$\{SPEAK_NAME\[tuning\.speakScope/.test(INDEX),
    'status 又回退到 tuning.speakScope 快照了');
});
