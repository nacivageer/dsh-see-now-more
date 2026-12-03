/**
 * condense.js — 「精炼」朗读：把一条回复压成**值得听的那几段**。
 *
 * 为什么不是按长度截断：一条 700 字的回复可能只有开头和结尾值得听，而一条 3000 字的
 * 报告可能整篇都是判断。用户 2026-12-03 给的判据是「看内容，不看字数」——
 * 这条消息 726 字，值得听的只有：开头（这条在说什么）+ 更正 + 处理建议 + 最后的问句；
 * 中间的「证据」段和代码块不值得念。
 *
 * 所以规则按**结构和判断词**挑：
 *   1. 开头第一段（定位，最多 2 句 / 150 字）
 *   2. 判断段：段首是 结论 / 更正 / 判断 / 建议 / 处理 / 下一步 / 决定 / 注意 / 风险 …
 *   3. 要你定的段：小标题含 等你定 / 要你定 / 需要你 / 下一步 / 结论 / 建议（标题 + 第一句）
 *   4. 结尾的提问（？/ 吗 / 要不要 / 需要你 / 等你）
 *   5. 丢掉：证据 / 数据 / 日志 / 实测 / 命令 / 代码 / 来源 / 参考 / 文件 / 测试 开头的段、代码块、表格
 *
 * 这是**规则**不是理解：挑偏了要靠调用方的「重读全文」兜底。所以函数只在
 * 「确实省得下来」时返回精炼稿，否则返回 `null`，让调用方照念原文。
 */

/** 精炼稿末尾那句：告诉听的人原文还在，想听可以再点播。`【】` 圈两处关键词（2026-12-04）。 */
export const CONDENSE_TAIL = '【详情】请看我发的【原文】。';

/** 段首出现这些词 = 判断句，值得念。 */
const KEEP_START = /^(结论|更正|纠正|判断|建议|处理|下一步|决定|注意|风险|我认为|我的看法|总结|一句话)/;
/** 小标题里出现这些词 = 「要你定」那一节。 */
const KEEP_ANY = /(结论|更正|纠正|判断|建议|处理|下一步|决定|注意|风险|需要你|要你|等你|要不要|是否|行不行|好不好)/;
/** 提问 / 等回话。 */
const ASK = /([？?]|吗[。！!]?$|要不要|需要你|等你|你定|你选|行不行|好不好)/;
/** 段首是这些 = 证据/过程，不念。 */
const DROP_START = /^(证据|数据|日志|实测|输出|命令|代码|来源|参考|文件|测试|复现|附录|目录|清单)/;
/** 小标题是这些 = 证据/引用类，不进目录。 */
const DROP_HEAD = /(证据|数据|日志|实测|输出|命令|代码|来源|参考|引用|文件|测试|复现|附录)/;

/** 去掉代码块、表格、图片、链接外壳、加粗与行内 code —— 只留要判断结构的正文。 */
function cleanText(raw) {
  let t = String(raw ?? '');
  t = t.replace(/```[\s\S]*?```/g, '\n');
  t = t.replace(/^\s*\|.*\|\s*$/gm, '');
  t = t.replace(/!\[[^\]]*\]\([^)]*\)/g, '');
  t = t.replace(/\[([^\]]*)\]\([^)]*\)/g, '$1');
  t = t.replace(/\*\*|__/g, '');
  t = t.replace(/`([^`]+)`/g, '$1');
  t = t.replace(/[ \t]+/g, ' ');
  return t.trim();
}

/** 按空行切段；整段只有一行 `## 标题` 时记成 heading。 */
function splitBlocks(raw) {
  const out = [];
  for (const part of String(raw ?? '').split(/\n\s*\n/)) {
    const lines = part.split('\n').map((line) => line.trim()).filter(Boolean);
    if (!lines.length) continue;
    const heading = /^#{1,6}\s*(.+)$/.exec(lines[0]);
    if (heading && lines.length === 1) {
      out.push({ heading: cleanText(heading[1]), body: '' });
    } else {
      out.push({ heading: '', body: cleanText(part).replace(/\n/g, ' ') });
    }
  }
  return out.filter((b) => b.heading || b.body.length >= 8);
}

const sentences = (text) => (String(text).match(/[^。！？!?\n]+[。！？!?]?/g) ?? [])
  .map((s) => s.trim()).filter(Boolean);

function takeSentences(text, count, maxChars) {
  let out = '';
  for (const s of sentences(text)) {
    if (out && out.length + s.length > maxChars) break;
    out += s;
    if (sentences(out).length >= count) break;
  }
  return out;
}

function dedupeSentences(text) {
  const seen = new Set();
  return sentences(text).filter((s) => {
    const key = s.replace(/\s+/g, '');
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  }).join('');
}

const nextBody = (blocks, from) => blocks.slice(from + 1).find((b) => b.body);

/**
 * @param {string} raw 模型正文（Markdown）
 * @param {{minChars?:number, maxChars?:number, minSaving?:number, maxRatio?:number}} [o]
 * @returns {string|null} 精炼稿（含末尾 `CONDENSE_TAIL`）；不值得精炼时 `null`
 */
export function condenseForSpeech(raw, {
  minChars = 240,
  maxChars = 520,
  minSaving = 60,
  maxRatio = 0.92,
} = {}) {
  const text = cleanText(raw);
  if (text.length < minChars) return null;
  const blocks = splitBlocks(raw);

  const picked = [];
  let lead = '';
  let leadIdx = -1;
  for (let i = 0; i < blocks.length; i += 1) {
    const b = blocks[i];
    if (b.heading || !b.body) continue;
    lead = takeSentences(b.body, 2, 150);
    if (lead) { picked.push(lead); leadIdx = i; break; }
  }

  // 判断段 / 「要你定」小标题
  for (let i = 0; i < blocks.length; i += 1) {
    if (i === leadIdx) continue;
    const b = blocks[i];
    if (b.heading) {
      if (DROP_HEAD.test(b.heading) || !KEEP_ANY.test(b.heading)) continue;
      const next = nextBody(blocks, i);
      picked.push(`${b.heading}。${next ? takeSentences(next.body, 1, 110) : ''}`);
      continue;
    }
    if (!b.body || b.body === lead) continue;
    if (DROP_START.test(b.body)) continue;
    if (!KEEP_START.test(b.body)) continue;
    picked.push(b.body.length <= 180 ? b.body : takeSentences(b.body, 2, 150));
  }

  // 最后一段如果是提问 / 等你回话，整段收进来（往往只有一两句）
  const bodies = blocks.filter((b) => b.body);
  const last = bodies[bodies.length - 1];
  if (last && last.body !== lead && ASK.test(last.body) && last.body.length <= 140
    && !picked.some((p) => p.includes(last.body))) {
    picked.push(last.body);
  }

  let core = dedupeSentences(picked.join(' ')).replace(/\s+/g, ' ').trim();

  /**
   * 兜底：只挑出一句话，而原文有小标题 —— 说明这条没有「判断段」可挑，
   * 那就退成「小标题 + 每节第一句」，至少让人知道里面有什么。
   */
  if (core.length < 100) {
    const toc = [];
    for (let i = 0; i < blocks.length; i += 1) {
      const b = blocks[i];
      if (!b.heading || DROP_HEAD.test(b.heading)) continue;
      const next = nextBody(blocks, i);
      const body = next ? takeSentences(next.body, 2, 80) : '';
      // 段首句常以冒号收尾（「补了一条判断：」），接下一节会念成半句 —— 收成句号。
      toc.push(`${b.heading}。${body.replace(/[：:，,；;]$/, '。')}`);
    }
    if (toc.length) core = dedupeSentences([core, ...toc].join(' ')).replace(/\s+/g, ' ').trim();
  }

  if (!core) return null;
  if (core.length > maxChars) core = takeSentences(core, 999, maxChars);
  // 截断/挑句可能停在冒号或逗号上（「补了一条判断：」），念出来像没说完 —— 收成句号。
  core = core.replace(/[：:，,；;]$/, '。');
  const saving = text.length - core.length - CONDENSE_TAIL.length;
  if (saving < minSaving) return null;
  if ((core.length + CONDENSE_TAIL.length) / text.length > maxRatio) return null;
  return `${core}${CONDENSE_TAIL}`;
}
