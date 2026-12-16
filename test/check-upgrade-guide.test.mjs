/**
 * check-upgrade-guide.test.mjs — `scripts/check-upgrade.mjs` 读升级指南索引的守卫。
 *
 * 2026-12-16：rc.1 → rc.2 的官方指南表里条目名是**纯文本**（不是反引号包着），
 * 旧解析只认反引号，把 1 条指南数成 0 条，还打印「没有需要向导的破坏项」；
 * 同一次运行里对 0 条的版本节还冒出一条假的 TODO。
 *
 * 只喂字符串给解析函数，不读安装包、不跑机器检查。
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { guideSections } from '../scripts/check-upgrade.mjs';

const TABLE = (rows) => [
  '| Item | Summary | 摘要 | English | 中文 |',
  '| --- | --- | --- | --- | --- |',
  ...rows,
].join('\n');

test('指南表：纯文本条目名能读出来（rc.1 / rc.2 的表）', () => {
  const md = [
    '## v0.3.0-rc.2',
    '',
    TABLE([
      '| Computer use is a built-in plugin setting | English summary | 中文摘要 | [en](x) | [zh](y) |',
      '| Remove old CUA build output when `make clean` stops | English summary 2 | 中文摘要二 | [en](x) | [zh](y) |',
    ]),
    '',
    '## v0.3.0-rc.1',
    '',
    TABLE([]),
  ].join('\n');

  const sections = guideSections(md);
  assert.deepEqual(sections.map((s) => s.version), ['0.3.0-rc.2', '0.3.0-rc.1']);
  assert.deepEqual(sections[0].items.map((i) => i.item), [
    'Computer use is a built-in plugin setting',
    'Remove old CUA build output when `make clean` stops',
  ]);
  assert.equal(sections[0].items[0].summary, '中文摘要');
  // 表头 `Item` 与分隔行不能混进条目；没有条目的节就是空数组。
  assert.deepEqual(sections[1].items, []);
});

test('指南表：带反引号的条目名仍只取引号里那段（旧格式不回归）', () => {
  const md = [
    '## v0.3.0-alpha.1',
    '',
    TABLE([
      '| `@deepseek-ai/dsh-client-ui-rewind` removed | English summary | 中文摘要 | [en](x) | [zh](y) |',
    ]),
  ].join('\n');

  const sections = guideSections(md);
  assert.deepEqual(sections[0].items.map((i) => i.item), ['@deepseek-ai/dsh-client-ui-rewind']);
  assert.equal(sections[0].items[0].summary, '中文摘要');
});
