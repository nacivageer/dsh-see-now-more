/**
 * public-docs.test.mjs — 公开文档只写行为与理由（2026-11-30 定，2026-12-06 扩面）。
 *
 * 起因：.47 的发布说明里写了私下对话里的归属，随 GitHub Release 一发就收不回来。
 * 这条守卫把「改之前」变成「发之前」：它扫的是会出现在仓库与 Release 里的那几份文字，
 * 第 4 步 `node --test` 会跑；不过就不许发（`release.mjs --go` 会在第一步停）。
 *
 * 2026-12-06 起多拦两类：指向内部记录的引用（交接文 / handoff / docs/tasks / 任务书），
 * 和元操作播报（私人称呼 / 私下决策 / 公开文档守卫）。量词（一格 / 网格 / 退格）不算。
 * 社区反馈的原话可以留（它不是在写谁的私下决定）。
 *
 * 只读文件、不跑进程、不碰网络。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = join(import.meta.dirname, '..');

/** 随仓发布的文档。 */
const FILES = [
  'CHANGELOG.md',
  'README.md',
  'INSTALL.md',
  'AGENTS.md',
  'docs/机制.md',
  'docs/实测.md',
  'docs/决策记录.md',
  'docs/固定句.md',
];

/** 私人称呼 + 决策归属 / 日期 / 原话；`她` 指用户时也不行。 */
const PATTERNS = [
  { re: /格(亲测|实测|要的|定的|定[:：]|说|问|指出|的原话)/, why: '私人称呼 + 决策归属' },
  { re: /格[ 　]?20\d\d/, why: '私人称呼 + 日期' },
  { re: /格(选|要求|原话)/, why: '私人称呼 + 动作' },
  { re: /格的原/, why: '私人称呼 + 所有格' },
  { re: /格(当天|当场|报|自己|这边|那边)/, why: '私人称呼 + 动作' },
  { re: /(由|问|给|让|跟|请|叫|找)格/, why: '私人称呼 + 动作' },
  { re: /(用户|她)的原话/, why: '私人引语' },
  { re: /用户原话/, why: '私人引语（relay 里叫「用户消息」）' },
  { re: /她(?!们)/, why: '第三人称指代用户（公开文档写「用户」）' },
  { re: /交接文|handoff|docs\/tasks|任务书/, why: '指向内部记录' },
  { re: /私人称呼|私下决策|公开文档守卫/, why: '元操作播报' },
];

for (const file of FILES) {
  test(`${file}：不写私人称呼 / 私下决策的引语`, () => {
    const text = readFileSync(join(ROOT, file), 'utf8');
    const bad = [];
    text.split(/\r?\n/).forEach((line, i) => {
      for (const { re, why } of PATTERNS) {
        if (re.test(line)) {
          bad.push(`${file}:${i + 1}: ${why} — ${line.trim().slice(0, 100)}`);
        }
      }
    });
    assert.deepEqual(bad, [], `这些行要改成「只写行为与理由」：\n${bad.join('\n')}`);
  });
}
