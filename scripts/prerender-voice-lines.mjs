/**
 * prerender-voice-lines.mjs — 把插件里**一字不差、天天重复**的那几句播报预渲染进声音缓存。
 *
 * 为什么要这一步：声音按字数计费（Breeze 那档汉字 0.2 积分/字），而下面这些句子每天要念
 * 几十遍——`我发了【新】消息。` 一天几十次，就该只买一次。预热之后运行时命中缓存，
 * **零扣费、零网络往返**，第一声也更早。
 *
 * 台词清单在 `src/canned-lines.js`（通知 / 超长提示 / announce / 模式播报 / 重启前后）。
 * 每条按它**真正会用到的档**渲染：通知在两种范围下各一份（对话 / 反应），模式播报与
 * 重启前后钉干练档，announce 各一档。
 *
 * 跑法：`node scripts/prerender-voice-lines.mjs`（先配好 `~/.dsh/voice.json`）。
 * 已有的跳过，重跑不会重复花钱；`--dry` 只列句子不合成。
 *
 * 适配器得导出 `prerender(texts, {options})`（`examples/voice-breeze-cli.mjs` 有）。
 */
import { readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

import { CANNED_LINES, registersForCanned } from '../src/canned-lines.js';

function homeDir(env = process.env) {
  return env.DSH_HOME || join(env.USERPROFILE || env.HOME || homedir(), '.dsh');
}

export function configuredAdapter(env = process.env) {
  const cfg = JSON.parse(readFileSync(join(homeDir(env), 'voice.json'), 'utf8'));
  const spec = String(cfg?.adapter ?? '').trim();
  if (!spec) throw new Error('`~/.dsh/voice.json` 里没有 adapter');
  const opts = cfg?.options && typeof cfg.options === 'object' ? cfg.options : {};
  const url = /^([a-zA-Z]:[\\/]|\\\\|\/|\.{1,2}[\\/])/.test(spec) ? pathToFileURL(spec).href : spec;
  return { url, options: opts };
}

const dry = process.argv.includes('--dry');

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { url, options } = configuredAdapter();
  const mod = await import(url);
  if (typeof mod.prerender !== 'function') {
    console.log(`这个适配器（${url}）没有 prerender，跳过预渲染。`);
    process.exit(0);
  }
  console.log(`固定句 ${CANNED_LINES.length} 条（按各自档位）：`);
  for (const line of CANNED_LINES) console.log(`  - ${line}`);
  if (dry) {
    console.log('（--dry：没有合成，也没扣费）');
    process.exit(0);
  }
  // 每条按它真正会用到的档渲染：通知/模式播报两种范围各一份，announce 那几句只有一档
  const groups = new Map();
  for (const line of CANNED_LINES) {
    const key = registersForCanned(line).join('+');
    if (!groups.has(key)) groups.set(key, { registers: registersForCanned(line), lines: [] });
    groups.get(key).lines.push(line);
  }
  const total = { rendered: 0, cached: 0, chars: 0, failed: [] };
  for (const { registers, lines } of groups.values()) {
    const r = await mod.prerender(lines, { options, registers });
    total.rendered += r.rendered;
    total.cached += r.cached;
    total.chars += r.chars;
    total.failed.push(...r.failed);
  }
  const report = total;
  console.log(`\n新渲染 ${report.rendered} 条（${report.chars} 字），命中已有 ${report.cached} 条，失败 ${report.failed.length} 条`);
  if (report.failed.length) {
    console.log('失败：');
    for (const f of report.failed) console.log(`  - ${f}`);
    process.exit(1);
  }
}
