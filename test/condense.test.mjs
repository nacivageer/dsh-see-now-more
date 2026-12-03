/**
 * 「精炼」朗读的挑选规则（2026-12-03）。
 *
 * 判据来自实际使用：一条 700 字左右的回复，值得听的只有开头（这条在说什么）、
 * 更正/判断/建议、最后的提问；「证据」段和代码块不该念。这里用合成素材钉住
 * 这几条规则，避免以后改词表时静默漂移。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { condenseForSpeech, CONDENSE_TAIL } from '../src/condense.js';

const GREEN_BOX = [
  '`tools/merge_ocr_bv1gjs.py` 是上一轮写的一次性脚本：把四段 OCR json 按偏移量拼成绝对时间线，输出 `ocr_timeline.txt`。',
  '```\nSEGS = [(0, 120, "ocr_0-120.json"), (125, 250, "ocr_125-250.json")]\nt = float(r["start"]) + off\n```',
  '证据：文件 mtime `2026/12/3 5:21:02`，同目录 `ocr_timeline.txt` 生成于 05:21:06；那批 OCR / 切片 / 分镜的时间都在 05:15–05:21，正是上一轮会话的产物。',
  '**更正我上一轮的说法**：我说它「不是本轮任何一步写出来的」——后半句对，前半句不对。它不是「别人的」：是同一条工作线上一轮留下的，`tools/` 是它落错的位置（硬编码了 BV 与绝对路径，不是通用工具）。我恢复时只看了 mtime，没读内容就归成「别人的」，这是偷懒。',
  '处理建议：移到 `bili/tmp/BV1gJsA6WEjD/`，跟它的输入和输出放一起，`tools/` 保持只放通用工具。我不倾向提交进 `tools/`——它现在写死了 BV 和段偏移，留在那儿以后会被当成可复用工具误用；真要复用，得先把路径和段表参数化。',
  '要我移过去吗？移完这一处，三个仓就真的干净了。',
].join('\n\n');

test('精炼：末尾那句只圈两处关键词，不整句重读', () => {
  // 整句包在 【…】 里会被念成整句重读（慢一档、高一点、响一点），和正文差太多（2026-12-04）
  assert.equal(CONDENSE_TAIL, '【详情】请看我发的【原文】。');
});

test('精炼：留下开头 / 更正 / 建议 / 提问，丢掉证据与代码块', () => {
  const out = condenseForSpeech(GREEN_BOX);
  assert.ok(out, '这条应该值得精炼');
  assert.match(out, /^tools\/merge_ocr_bv1gjs\.py 是上一轮写的一次性脚本/);
  assert.match(out, /更正我上一轮的说法/);
  assert.match(out, /处理建议：移到/);
  assert.match(out, /要我移过去吗？移完这一处/);
  assert.ok(!out.includes('证据：'), '证据段不该念');
  assert.ok(!out.includes('SEGS'), '代码块不该念');
  assert.ok(out.endsWith(CONDENSE_TAIL), '末尾必须带「详情请看我发的原文」');
});

test('精炼：「要你定」小节连同下面第一句一起念', () => {
  const src = [
    '做完了两件，都跑过闸门。',
    '## 状态：可验收\n\n第四条：纯算术搬出窗口类。这条已经改完，测试全绿。新增和清理的代码都在这一节里，具体位置和行号见本节末尾的表格。清掉的重复比估计的还多一处，实际抄了四份。',
    '## 三件要说清的\n\n一、检查脚本抓到的全是我自己。第一次跑红了五条：两条是我把期望值算错，三条是我写的静态检查太严。二、这次没有真机验证。跑着的窗还是编辑前的进程，我没装到 profile。三、授权文件没建。自己给自己写 allow，这道闸门就白设了。',
    '## 两件等你定\n\n1. **提交**：打算两笔、按路径——代码一笔、工具一笔，决策记录跟着所属那笔走。\n2. **推送**：等发版一起推，还是现在就推？',
    '## 证据（本轮工具输出）\n\n```\nnode --test\nℹ tests 550 pass 550\nℹ fail 0\n```',
  ].join('\n\n');
  const out = condenseForSpeech(src);
  assert.ok(out);
  assert.match(out, /做完了两件，都跑过闸门/);
  assert.match(out, /两件等你定。1\. 提交：打算两笔/);
  assert.ok(!out.includes('node --test'), '证据小节不该念');
  assert.ok(out.endsWith(CONDENSE_TAIL));
});

test('精炼：没有判断段时退成「小标题 + 每节第一句」', () => {
  const src = [
    '三件事都完成了。',
    '## 1. 技能更新\n\n改在 audience.md 的 412 节，补了一条本轮实测的判断。这条判断很长，正文里还有很多细节和出处，包括对 412 与浏览器客户端关系的解释，以及恢复时间的实测记录。另外还补了三条注释，分别对应请求特征、频率和客户端差异，方便下次直接照着查。',
    '## 2. 交接文\n\n交接文件已经提交到 bilibili 仓。里面有四条判断、两个遗留，都带了证据和链接；上一份交接的两个遗留也都标了「已结」。文件里还记了每一步的提交号、测试输出和回滚点，下一轮可以直接从那里续。',
    '## 3. 存档\n\nmemory 仓已经提交并推送。段、链、索引都校验过，没有遗留问题；短 id、结论、校验输出都写进了存档段。PLUGINS 这次没有新增，因为评的是视频里介绍的插件，只做了仓库存在性核验，没有做安装选型。',
  ].join('\n\n');
  const out = condenseForSpeech(src);
  assert.ok(out, '有目录可读，不该返回 null');
  assert.match(out, /1\. 技能更新/);
  assert.match(out, /2\. 交接文/);
  assert.ok(out.endsWith(CONDENSE_TAIL));
});

test('精炼：短回复不精炼', () => {
  assert.equal(condenseForSpeech('好，改完了。测试全绿，等你验收。'), null);
});

test('精炼：省不下来就不精炼（宁可念原文）', () => {
  const src = [
    '结论：这件事可以做，但得先补两处。',
    '建议先改配置，再跑一次端到端。',
    '要我今晚就动手吗？',
  ].join('\n\n');
  assert.equal(condenseForSpeech(src), null, '本来就没几段可丢，精炼反而更啰嗦');
});

test('精炼：重复的句子只念一次', () => {
  const dup = '处理建议：移到 tmp 目录，跟输入输出放一起。我不倾向提交进 tools/——它写死了路径和段表，留在那儿以后会被当成可复用工具误用；真要复用，得先把路径和偏移参数化。';
  const src = [
    '看完了，结论如下。',
    dup,
    '证据：文件 mtime 是 05:21:02，同目录输出也在同一分钟生成；那批切片的时间都在 05:15–05:21，和上一轮的记录对得上。',
    dup,
    '要我移过去吗？',
  ].join('\n\n');
  const out = condenseForSpeech(src);
  assert.ok(out);
  assert.equal(out.split('处理建议：').length - 1, 1, '同一句不该念两遍');
});
