/**
 * public-surface-patterns.mjs — 公开面文本的禁止模式（docs 守卫与 pre-push 检查共用）。
 *
 * 两类：私人称呼 / 私下引语；指向内部记录与元操作播报。量词（一格 / 网格 / 退格）不算。
 */
export const PATTERNS = [
  { re: /格(亲测|实测|要的|定的|定[:：]|说|问|指出|的原话)/, why: '私人称呼 + 决策归属' },
  { re: /格[ 　]?20\d\d/, why: '私人称呼 + 日期' },
  { re: /格(选|要求|原话)/, why: '私人称呼 + 动作' },
  { re: /格的原/, why: '私人称呼 + 所有格' },
  { re: /格(当天|当场|报|自己|这边|那边)/, why: '私人称呼 + 动作' },
  { re: /(由|问|给|让|跟|请|叫|找)格/, why: '私人称呼 + 动作' },
  { re: /(用户|她)的原话/, why: '私人引语' },
  { re: /用户原话/, why: '私人引语（relay 里叫「用户消息」）' },
  { re: /她(?!们)/, why: '第三人称指代用户（公开面写「用户」）' },
  { re: /交接文|handoff|docs\/tasks|任务书/, why: '指向内部记录' },
  { re: /私人称呼|私下决策|公开文档守卫/, why: '元操作播报' },
];

/** 随仓发布的文档。 */
export const PUBLIC_DOCS = [
  'CHANGELOG.md',
  'README.md',
  'INSTALL.md',
  'AGENTS.md',
  'docs/机制.md',
  'docs/实测.md',
  'docs/决策记录.md',
  'docs/固定句.md',
  'docs/升级复验.md',
];

/** 按设计包含这些词的检查器自身，扫描时跳过。 */
export const EXEMPT = [
  'test/public-docs.test.mjs',
  'scripts/public-surface-patterns.mjs',
  'scripts/check-public-surface.mjs',
];
