/**
 * CHANGELOG 的入口检查（2026-12-13，窄版）。
 *
 * 守两件事：
 * 1. 当前版本段里的每个 `npm run <名字>`，必须在 README 或 INSTALL 里出现过——否则别人
 *    看发布说明知道有这功能、却找不到入口；
 * 2. 只查当前段：历史段不追认（每发一版回去改历史，规则就变成一次性大扫除）。
 *
 * 不查 `scripts/…` 路径是有意的：那是「验收：某脚本」这类验证记录的正常写法，见
 * `scripts/changelog-entry.mjs` 的文件头。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { sectionOf, npmRunNames, entryCheck } from '../scripts/changelog-entry.mjs';

const ROOT = join(import.meta.dirname, '..');
const read = (f) => readFileSync(join(ROOT, f), 'utf8');
const CHANGELOG = read('CHANGELOG.md');
const DOCS = `${read('README.md')}\n${read('INSTALL.md')}`;
const pkg = JSON.parse(read('package.json'));

test('当前版本段：出现的 npm run 都能在 README / INSTALL 找到', () => {
  const r = entryCheck({ sectionText: sectionOf(CHANGELOG, pkg.version), docsText: DOCS, version: pkg.version });
  assert.equal(r.ok, true,
    `这些命令在 README / INSTALL 里查不到入口：\n${r.missing.map((m) => `  ${m.name}（段内第 ${m.line} 行）`).join('\n')}\n`
    + '两条出路：给它写入口，或者这条不该写进公开变更说明（验证细节留在 docs/决策记录.md）。');
});

test('历史段不追认：.45 里的 npm run check:window 没文档化也不影响', () => {
  const old = sectionOf(CHANGELOG, '0.1.1-more.45');
  assert.match(old, /npm run check:window/, '这一段的样本变了，换一段再验「历史不追认」');
  assert.equal(entryCheck({ sectionText: old, docsText: DOCS }).ok, false,
    '历史段本身确实不合规——守的是「只查当前段」，不是「历史全合规」');
  // 而当前段是干净的：整份检查只看 package.json 的版本那段
  assert.equal(sectionOf(CHANGELOG, pkg.version).includes('check:window'), false);
});

test('夹具：段里有 npm run 而文档没有 → 红，并指出名字与行号', () => {
  const r = entryCheck({
    sectionText: '## [9.9.9]\n\n- 新增 `npm run fancy:check` 自查\n',
    docsText: '# readme\n没有这条命令\n',
    version: '9.9.9',
  });
  assert.equal(r.ok, false);
  assert.deepEqual(r.missing.map((m) => m.name), ['fancy:check']);
  assert.equal(r.missing[0].line, 3);
});

test('夹具：文档里写了同一个形状 → 绿', () => {
  const r = entryCheck({
    sectionText: '## [9.9.9]\n\n- `npm run fancy:check`\n',
    docsText: '升级后先跑 `npm run fancy:check`。\n',
    version: '9.9.9',
  });
  assert.equal(r.ok, true);
});

test('夹具：文档里只有前缀相同的另一个命令 → 不算入口', () => {
  const r = entryCheck({
    sectionText: '## [9.9.9]\n\n- `npm run fancy`\n',
    docsText: '`npm run fancy:check` 是另一条\n',
    version: '9.9.9',
  });
  assert.equal(r.ok, false, 'fancy 与 fancy:check 是两个入口，不能互相顶替');
});

test('带参数：npm run check:window -- --x 只取命令名', () => {
  assert.deepEqual(npmRunNames('- `npm run check:window -- --x`').map((x) => x.name), ['check:window']);
});

test('同一命令出现多次只报一次', () => {
  assert.deepEqual(
    npmRunNames('跑 `npm run a`，再跑 `npm run a`。').map((x) => x.name),
    ['a'],
  );
});

test('段里没有 npm run → 绿（没有入口要管）', () => {
  assert.equal(entryCheck({ sectionText: '## [9.9.9]\n\n- 只改了一句话\n', docsText: '' }).ok, true);
});

test('找不到版本段 → 红，reason 指出来（发版前必须先有这一段）', () => {
  const r = entryCheck({ sectionText: '', docsText: 'x', version: '9.9.9' });
  assert.equal(r.ok, false);
  assert.match(r.reason, /9\.9\.9/);
});
