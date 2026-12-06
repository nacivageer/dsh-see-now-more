/**
 * 设置页的「档位」定义（2026-12-06）。
 *
 * 为什么档位放 Host 而不是 Client：它是**唯一来源**——状态接口把当前落在哪一档、
 * 每档的可选值一起送给页面，页面只负责画按钮；写回时页面把选中档展开成具体键，
 * Host 再按白名单校验。两边各写一份映射表迟早会漂。
 *
 * 为什么只有这三组：
 * - `省图力度`：`imageTrigger` / `imageKeep` 是同一个机制的两半，能说成一句人话；
 * - `闲置自动闭眼`：`idleCaptureMin` 单一键，防的是 `start` 完忘了 `stop`；
 * - `窗口呈现方式`：折叠条两套画法（Tk / parity），2026-12-07 加，单一键 `windowRender`。
 *
 * 不做的（2026-12-06 定）：
 * - 「陪看时长」：`maxAutonomousWakes` 是**次数**、`idleStopMin` 只在**没开窗**时判，
 *   两条线语义不同，合成一个时长会被 pace（尤其游戏模式）带偏。
 * - `tierCurve` / `missedGapSec` / `speakCondenseAt` / `listen` 的引擎参数：纯调参面。
 *
 * 档位定义里只放**合法值**：值本身由 `readTuning()` 校验，这里不重复夹。
 *
 * @module src/settings-bundles.mjs
 */

/**
 * @typedef {{value:string, label:string, patch:object}} BundleOption
 * @typedef {{id:string, label:string, hint:string, options:BundleOption[],
 *            match:(values:object)=>(string|null)}} Bundle
 */

/** @type {Bundle[]} */
export const BUNDLES = Object.freeze([
  {
    id: 'offload',
    label: '旧截图自动省略',
    hint: '会话历史里的截图涨到左边的数，就省到右边（旧图不再进请求）',
    effect: '保存后 30 秒内被读到；等历史截图涨到触发线才会动手，不会立刻看到变化',
    options: [
      { value: 'off', label: '关', patch: { imageTrigger: 0 } },
      { value: 'light', label: '300→100', patch: { imageTrigger: 300, imageKeep: 100 } },
      { value: 'heavy', label: '150→50', patch: { imageTrigger: 150, imageKeep: 50 } },
    ],
    /**
     * 反推当前档。对不上任何一档 = `null`（页面上显示「自定义」，不悄悄改回去）。
     * 只比两键同时相等的完整组合：只改过 `imageTrigger` 的用户也是「自定义」。
     */
    match(values) {
      if (!values) return null;
      if (values.imageTrigger === 0) return 'off';
      if (values.imageTrigger === 300 && values.imageKeep === 100) return 'light';
      if (values.imageTrigger === 150 && values.imageKeep === 50) return 'heavy';
      return null;
    },
  },
  {
    id: 'idle',
    label: '闲置自动闭眼',
    hint: '起了裸采集（start 完忘了 stop）且没人取图时，闲置几分钟自己停；防 ffmpeg 一直抓到 DSH 退出',
    effect: '保存后要重启 DSH 才生效；等裸采集闲置满 5 分钟才会停',
    options: [
      { value: 'on', label: '开（5 分钟）', patch: { idleCaptureMin: 5 } },
      { value: 'off', label: '关', patch: { idleCaptureMin: 0 } },
    ],
    match(values) {
      if (!values) return null;
      if (values.idleCaptureMin === 5) return 'on';
      if (values.idleCaptureMin === 0) return 'off';
      return null;
    },
  },
  {
    id: 'render',
    label: '窗口呈现方式',
    hint: '折叠条用哪套画法：Tk = 现在的抓屏玻璃条；parity = 原条内容全部保留，背后加一块独立的半透明垫板',
    effect: '保存后下一次折叠生效（不用重启 DSH）',
    options: [
      { value: 'tk', label: 'Tk（默认）', patch: { windowRender: 'tk' } },
      { value: 'parity', label: 'parity', patch: { windowRender: 'parity' } },
    ],
    match(values) {
      if (!values) return null;
      if (values.windowRender === 'tk') return 'tk';
      if (values.windowRender === 'parity') return 'parity';
      return null;
    },
  },
]);

/** 按 id 取一组。 */
export function bundleById(id) {
  return BUNDLES.find((b) => b.id === id) ?? null;
}

/**
 * 把 `{bundleId: optionValue}` 展开成写配置的键值对。
 *
 * 页面提交的就是这个形状：选中的档 → patch。不认识的组 / 档返回空对象，
 * 由调用方决定「没有可写的」怎么处理（页面是直接不提交）。
 *
 * @param {Record<string, string>} selection
 * @returns {object}
 */
export function expandSelection(selection) {
  const patch = {};
  if (!selection || typeof selection !== 'object') return patch;
  for (const bundle of BUNDLES) {
    const want = selection[bundle.id];
    if (typeof want !== 'string') continue;
    const option = bundle.options.find((o) => o.value === want);
    if (option) Object.assign(patch, option.patch);
  }
  return patch;
}

/** 给 `/status` 用的快照：每组的当前档 + 可选项（不带 patch，页面不需要）。 */
export function bundlesSnapshot(values) {
  return BUNDLES.map((bundle) => ({
    id: bundle.id,
    label: bundle.label,
    hint: bundle.hint,
    effect: bundle.effect,
    value: bundle.match(values),
    options: bundle.options.map(({ value, label }) => ({ value, label })),
  }));
}
