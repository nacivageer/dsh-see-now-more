/**
 * changelog-entry.mjs — CHANGELOG 里写的命令，用户得真能在文档里找到入口（2026-12-13）。
 *
 * ## 为什么只查 `npm run <名字>`
 *
 * 起因：`.71` 的发布说明写了「新增 `scripts/check-upgrade.mjs`（`npm run check:upgrade`）」，
 * 而 README / INSTALL 里一个字都没有 —— 功能别人能用，但没人找得到入口。
 *
 * 试过更宽的口径（段里出现的每个 `scripts/…` / `test/…` / `docs/…` 都要求入口）：
 * 81 个历史版本段里 35 段会红，绝大多数是「验收：`scripts/check-x.py`」这种**验证记录**，
 * 是 changelog 的正常写法。那种规则只会逼人加豁免标记，最后没人看。
 *
 * 所以只认 **`npm run <名字>`**：它代表「用户能执行的入口」。`scripts/` 路径没有 npm 别名时
 * 本来就只给开发者用，不该进公开变更说明 —— 那半由发版第 1 步的人判，见 `docs/决策记录.md`。
 *
 * ## 只查当前版本段
 *
 * 老段不追认：每发一版都回去改历史，只会让规则变成一次性的大扫除。
 *
 * 只读文本、不跑进程、不碰网络。
 */

/** 取某个版本那一段（到下一个 `## [` 为止）。找不到返回空串。 */
export function sectionOf(changelogText, version) {
  const head = `## [${version}]`;
  const lines = String(changelogText ?? '').split(/\r?\n/);
  const start = lines.findIndex((l) => l.startsWith(head));
  if (start < 0) return '';
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i += 1) {
    if (lines[i].startsWith('## [')) { end = i; break; }
  }
  return lines.slice(start, end).join('\n');
}

/**
 * 段里出现的 `npm run <名字>`，按出现顺序去重。
 *
 * 名字只收 `[A-Za-z0-9:_-]`：README 里写的是 `npm run check:upgrade` 这种；
 * 带 `--flag` 的只取名字本身（`npm run check:window -- --x` → `check:window`）。
 *
 * @returns {{name:string, line:number}[]} line 是段内行号（1 起），报错时指给人看
 */
export function npmRunNames(sectionText) {
  const out = [];
  const seen = new Set();
  String(sectionText ?? '').split(/\r?\n/).forEach((line, i) => {
    for (const m of line.matchAll(/npm run\s+([A-Za-z0-9:_-]+)/g)) {
      const name = m[1];
      if (seen.has(name)) continue;
      seen.add(name);
      out.push({ name, line: i + 1 });
    }
  });
  return out;
}

/**
 * 检查：段里每个 `npm run <名字>` 都要在用户文档里出现过（同一个形状）。
 *
 * @param {{sectionText:string, docsText:string, version?:string}} o
 * @returns {{ok:boolean, missing:{name:string, line:number}[], reason?:string}}
 */
export function entryCheck({ sectionText, docsText, version = '' } = {}) {
  const section = String(sectionText ?? '');
  if (!section.trim()) {
    return { ok: false, missing: [], reason: `找不到 ${version ? `[${version}]` : '当前版本'} 那段` };
  }
  const docs = String(docsText ?? '');
  const missing = npmRunNames(section).filter(({ name }) => !new RegExp(`npm run\\s+${name}(?![A-Za-z0-9:_-])`).test(docs));
  return { ok: missing.length === 0, missing };
}
