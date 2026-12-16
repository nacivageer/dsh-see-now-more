#!/usr/bin/env node
/**
 * check-upgrade.mjs — DSH 升级后复验里「机器能判」的那几项。
 *
 * 起因：2026-12-12 与 2026-12-13 两次升级复验走的是同一套五段（加载 / 工具 /
 * 客户端半侧 / 悬浮窗 / 听声音），其中五件能自己判：版本落差、profile 副本、
 * 客户端推送与会话镜像、Win32 自检、单测。剩下的（`status` 的语义、出图、
 * 朗读、听声音、真鼠标五项）留给 `docs/升级复验.md` 的手工清单 —— 这里不替
 * 它们编一个「过」。
 *
 * 判据只认「运行中的安装」：版本从 `DSH_INSTALL_DIR/package.json` 读（在 app.asar
 * 里，普通 node 读不到，所以借用 `DSH_NODE_EXECUTABLE` 以 ELECTRON_RUN_AS_NODE 读）。
 *
 * 只读 + 跑本地命令，不改配置、不发输入。退出码：0 全过（skip 不算红），1 有红，
 * 2 环境不对（找不到运行时）。
 */

import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const DSH_HOME = process.env.DSH_HOME || join(homedir(), '.dsh');
const SEE_NOW = join(DSH_HOME, 'see-now');

const results = [];
const add = (kind, name, detail = '') => results.push({ kind, name, detail });

const readJson = (p) => {
  try { return JSON.parse(readFileSync(p, 'utf8')); } catch { return null; }
};

const pad = (n) => String(n).padStart(2, '0');
const fmtAt = (ms) => {
  const d = new Date(Number(ms));
  if (!Number.isFinite(d.getTime())) return '?';
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} `
    + `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
};

/** 版本比较：只认 `x.y.z[-pre.N]` 的形状，认不出返回 null。 */
export function parseVersion(v) {
  const m = /^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$/.exec(String(v || ''));
  if (!m) return null;
  return { core: [Number(m[1]), Number(m[2]), Number(m[3])], pre: m[4] ? m[4].split('.') : [] };
}

const PRE_RANK = { alpha: 1, beta: 2, rc: 3 };

function cmpPre(a, b) {
  if (!a.length && !b.length) return 0;
  if (!a.length) return 1; // 正式版 > 预发布
  if (!b.length) return -1;
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const x = a[i];
    const y = b[i];
    if (x === undefined) return -1;
    if (y === undefined) return 1;
    const xn = /^\d+$/.test(x) ? Number(x) : null;
    const yn = /^\d+$/.test(y) ? Number(y) : null;
    if (xn !== null && yn !== null) {
      if (xn !== yn) return xn - yn;
      continue;
    }
    if (xn !== null) return -1; // 数字标识排在字母标识前
    if (yn !== null) return 1;
    const xr = PRE_RANK[x] ?? 9;
    const yr = PRE_RANK[y] ?? 9;
    if (xr !== yr) return xr - yr;
    if (x !== y) return x < y ? -1 : 1;
  }
  return 0;
}

export function cmpVersion(a, b) {
  const pa = parseVersion(a);
  const pb = parseVersion(b);
  if (!pa || !pb) return null;
  for (let i = 0; i < 3; i++) {
    if (pa.core[i] !== pb.core[i]) return pa.core[i] - pb.core[i];
  }
  return cmpPre(pa.pre, pb.pre);
}

/** 升级指南索引：每个 `## v<T>` 一节，表行第一列是条目名。 */
export function guideSections(md) {
  const out = [];
  let cur = null;
  for (const line of md.split(/\r?\n/)) {
    const h = /^## v(.+?)\s*$/.exec(line.trim());
    if (h) {
      cur = { version: h[1], items: [] };
      out.push(cur);
      continue;
    }
    if (!cur) continue;
    const line2 = line.trim();
    if (!line2.startsWith('| ')) continue;
    const cells = line2.split('|').map((s) => s.trim());
    if (cells.length < 6) continue;
    // 表头与分隔行：分隔行的第二格只有短横线；表头是字面量 `Item`。
    if (/^-+$/.test(cells[1]) || cells[1] === 'Item') continue;
    // 条目名有的带反引号（取引号里那段），有的是纯文本（rc.1 / rc.2 的指南就是）。
    // 2026-12-16 前这里只认反引号，这类表一条都数不出来，还会报「没有破坏项」。
    const bare = cells[1].replace(/^`([^`]+)`.*$/, '$1');
    if (!bare) continue;
    // 第三列是中文摘要（表格：条目 / English / 摘要 / 两个链接）
    cur.items.push({ item: bare, summary: cells[3] || cells[2] || '' });
  }
  return out;
}

/** README 里「适用范围」那一行的 DSH 版本，就是上一次复验到的版本。 */
function readmeVerifiedVersion() {
  try {
    const md = readFileSync(join(ROOT, 'README.md'), 'utf8');
    const m = /DSH 版本 \| \*\*`([^`]+)`\*\*/.exec(md);
    return m ? m[1] : null;
  } catch {
    return null;
  }
}

/** 找运行时：优先用宿主注入的变量，退到 `host.json` 里记的那份安装。 */
function resolveRuntime() {
  let exe = process.env.DSH_NODE_EXECUTABLE || null;
  let install = process.env.DSH_INSTALL_DIR || null;
  if (!exe || !install) {
    const host = readJson(join(SEE_NOW, 'host.json'));
    if (host?.exe) {
      exe ||= host.exe;
      install ||= join(dirname(host.exe), 'resources', 'app.asar', 'dsh', 'node_modules', '@deepseek-ai', 'dsh');
    }
  }
  return { exe, install };
}

/** 借 Electron 的 asar 支持读安装包里的版本与升级指南索引。 */
function readInstalledState(exe, install) {
  const code = [
    "const fs = require('fs');",
    'const d = process.env.CHECK_INSTALL_DIR;',
    'const out = { version: null, guide: null };',
    "try { out.version = JSON.parse(fs.readFileSync(d + '/package.json', 'utf8')).version; } catch {}",
    "try { out.guide = fs.readFileSync(d + '/docs/upgrade-guide/README.md', 'utf8'); } catch {}",
    'process.stdout.write(JSON.stringify(out));',
  ].join('\n');
  const r = spawnSync(exe, ['-e', code], {
    env: { ...process.env, ELECTRON_RUN_AS_NODE: '1', CHECK_INSTALL_DIR: install },
    encoding: 'utf8',
    timeout: 30000,
    windowsHide: true,
  });
  if (r.error || r.status !== 0 || !r.stdout) return null;
  try { return JSON.parse(r.stdout); } catch { return null; }
}

function runNode(args, timeout = 180000) {
  return spawnSync(process.execPath, args, {
    cwd: ROOT,
    encoding: 'utf8',
    timeout,
    windowsHide: true,
  });
}

function checkVersionDelta(recorded, running) {
  if (!recorded) {
    add('warn', '版本边界', 'README 里没找到「DSH 版本」行，跳过落差对照');
    return;
  }
  const rel = cmpVersion(recorded, running);
  if (rel === null) {
    add('warn', '版本边界', `README 写 ${recorded}，跑的是 ${running}（形状不认识，没法比）`);
    return;
  }
  if (rel === 0) {
    add('pass', '版本边界', `与运行版一致（${running}）`);
    return;
  }
  if (rel < 0) {
    add('warn', '版本边界', `版本边界写 ${recorded} → 跑的是 ${running}：先核这段时间的破坏项`);
    return;
  }
  add('warn', '版本边界', `版本边界写 ${recorded}，跑的是更旧的 ${running}（写超前了）`);
}

function checkGuideDelta(state, recorded, running) {
  if (!recorded || cmpVersion(recorded, running) === null) return;
  const from = cmpVersion(recorded, running);
  if (!(from !== null && from < 0)) return;
  if (!state.guide) {
    add('warn', '升级指南', '安装包里没有 docs/upgrade-guide/README.md，按缺失报');
    return;
  }
  const inRange = guideSections(state.guide)
    .filter((s) => {
      const a = cmpVersion(s.version, recorded);
      const b = cmpVersion(s.version, running);
      return a !== null && a >= 0 && b !== null && b < 0;
    })
    .sort((a, b) => (cmpVersion(a.version, b.version) ?? 0));

  const total = inRange.reduce((n, s) => n + s.items.length, 0);
  add(total ? 'warn' : 'pass', '升级指南', total
    ? `${recorded} → ${running}：${inRange.length} 节 / ${total} 条，逐条核下面列出的面`
    : `${recorded} → ${running}：没有需要向导的破坏项`);
  const surfaces = 'tools / sessions / sessionQuery / webServer / connection / commands / '
    + 'textToSpeech / speechToText / attachments / client / session/event';
  let shown = 0;
  for (const s of inRange) {
    if (!s.items.length) continue; // 没有条目的节不报 TODO（解析为空也不该冒出一条「0 条」的假待核）
    add('todo', `指南 v${s.version}`, `${s.items.length} 条（用到的面：${surfaces}）`);
    for (const it of s.items) {
      if (shown >= 60) break;
      add('todo', `  · ${it.item}`, it.summary.slice(0, 140));
      shown += 1;
    }
  }
  if (total > shown) add('todo', `  …还有 ${total - shown} 条`, '读 DSH_INSTALL_DIR/docs/upgrade-guide/v*/<item>/guide.md');
}

function checkInstallCopy() {
  const r = runNode(['scripts/install-dev.mjs', '--check']);
  const text = `${r.stdout || ''}\n${r.stderr || ''}`;
  const status = /安装状态\s*[:：]\s*([a-z]+)/.exec(text)?.[1] || null;
  const version = /副本版本\s*[:：]\s*(\S+)/.exec(text)?.[1] || '?';
  const consistent = /副本与源码一致/.test(text) || status === 'current';
  if (consistent) add('pass', '副本一致', `profile 里是 ${version}，与源码逐字一致`);
  else add('fail', '副本一致', `${status ? `安装状态 ${status}` : '读不到安装状态'}：先跑 node scripts/install-dev.mjs --check`);
}

function checkTests() {
  const r = runNode(['--test', 'test'], 240000);
  const text = `${r.stdout || ''}\n${r.stderr || ''}`;
  const num = (key) => {
    const m = new RegExp(`ℹ ${key} (\\d+)`).exec(text);
    return m ? Number(m[1]) : NaN;
  };
  const tests = num('tests');
  const pass = num('pass');
  const fail = num('fail');
  const skipped = num('skipped');
  if (!Number.isFinite(fail)) {
    add('fail', '单测', `没跑完（exit ${r.status}）：${text.trim().split(/\r?\n/).slice(-3).join(' / ')}`);
    return;
  }
  add(fail === 0 ? 'pass' : 'fail', '单测', `${tests} tests / ${pass} pass / ${fail} fail / ${skipped} skip`);
}

function checkClientHalf(host) {
  if (!host?.at) {
    add('fail', '客户端推送', '没有 host.json（插件没注册成功？）');
    add('fail', '会话镜像', '没有 host.json');
    return;
  }
  const cur = readJson(join(SEE_NOW, 'current-session.json'));
  if (!cur?.at) {
    add('fail', '客户端推送', '没有 current-session.json：页面里的 client.js 没跑');
  } else if (Number(cur.at) + 5000 < Number(host.at)) {
    add('fail', '客户端推送', `上次推送 ${fmtAt(cur.at)} 早于本次宿主启动 ${fmtAt(host.at)}`);
  } else {
    add('pass', '客户端推送', `${fmtAt(cur.at)}（宿主启动 ${fmtAt(host.at)} 之后）`);
  }

  const mirror = readJson(join(SEE_NOW, 'session-mirror.json'));
  const sids = mirror?.sids || {};
  const newest = Object.entries(sids)
    .map(([sid, v]) => ({ sid, at: Number(v?.updated) || 0, seq: Number(v?.throughSeq) || 0 }))
    .sort((a, b) => b.at - a.at)[0];
  if (!newest || newest.at < Number(host.at)) {
    add('fail', '会话镜像', '本次宿主启动后没写进任何会话事件');
  } else {
    add('pass', '会话镜像', `${newest.sid.slice(0, 18)}… throughSeq ${newest.seq} @ ${fmtAt(newest.at)}`);
  }
}

function checkWindowUi() {
  const r = spawnSync('python', ['scripts/selftest-ui.py'], {
    cwd: ROOT,
    encoding: 'utf8',
    timeout: 60000,
    windowsHide: true,
  });
  if (r.error) {
    add('skip', '悬浮窗自检', '找不到 python');
    return;
  }
  if (r.status === 2) {
    add('skip', '悬浮窗自检', '窗没开：先 see_now({action:"window",show:true})，等两秒再跑');
    return;
  }
  const text = `${r.stdout || ''}\n${r.stderr || ''}`;
  const m = /result: (\d+) passed, (\d+) failed, (\d+) warn, (\d+) skipped/.exec(text);
  if (!m) {
    add('fail', '悬浮窗自检', `输出读不出（exit ${r.status}）：${text.trim().split(/\r?\n/).slice(-3).join(' / ')}`);
    return;
  }
  if (Number(m[2]) > 0) {
    add('fail', '悬浮窗自检', `${m[1]} passed / ${m[2]} failed / ${m[3]} warn / ${m[4]} skipped`);
  } else {
    add('pass', '悬浮窗自检', `${m[1]} passed / 0 failed / ${m[3]} warn / ${m[4]} skipped（真鼠标项）`);
  }
}

function main() {
  const argv = process.argv.slice(2);
  const fromArg = argv.find((a) => a === '--from' || a.startsWith('--from='));
  let fromOverride = null;
  if (fromArg) {
    fromOverride = fromArg.includes('=') ? fromArg.split('=')[1] : argv[argv.indexOf(fromArg) + 1];
    if (!fromOverride) {
      console.error('--from 后面要跟一个版本号，例如 --from=0.3.0-alpha.1');
      process.exit(2);
    }
  }

  const { exe, install } = resolveRuntime();
  if (!exe || !install) {
    console.error('找不到 DSH 运行时：需要 DSH_NODE_EXECUTABLE / DSH_INSTALL_DIR，或 ~/.dsh/see-now/host.json');
    process.exit(2);
  }
  const state = readInstalledState(exe, install);
  const running = state?.version;
  if (!running) {
    console.error(`读不到运行版：${install}/package.json`);
    process.exit(2);
  }

  const recorded = readmeVerifiedVersion();
  console.log(`DSH 升级复验（运行版 ${running}，安装 ${install}）`);
  if (fromOverride) console.log(`（--from 覆盖上次复验版：${fromOverride}）`);
  console.log('');

  checkVersionDelta(fromOverride || recorded, running);
  checkGuideDelta(state, fromOverride || recorded, running);
  checkInstallCopy();
  checkClientHalf(readJson(join(SEE_NOW, 'host.json')));
  checkWindowUi();
  checkTests();

  const tag = { pass: 'PASS', fail: 'FAIL', warn: 'WARN', skip: 'SKIP', todo: 'TODO' };
  const rows = [...results].sort((a, b) => (a.kind === 'fail' ? 0 : 1) - (b.kind === 'fail' ? 0 : 1));
  for (const r of rows) {
    console.log(`[${tag[r.kind] || r.kind}] ${r.name}${r.detail ? `：${r.detail}` : ''}`);
  }

  const count = (k) => results.filter((r) => r.kind === k).length;
  console.log('');
  console.log(`结论：${count('fail')} 失败 / ${count('skip')} 跳过 / ${count('warn')} 提醒 / `
    + `${count('todo')} 待核（TODO 不挡，逐条核完再算过）`);
  if (count('fail') || count('todo')) {
    console.log('');
    console.log('还要手工做的（脚本判不了，见 docs/升级复验.md）：');
    console.log('  - see_now status：窗口 / 循环 / 声音 / 能力行都在');
    console.log('  - see_now crop：出一张原生块图（ffmpeg 链路）');
    console.log('  - see_now announce 或 say：听见一句（TTS 链路）');
    console.log('  - see_now listen：仅当 see-now.json 的 mode 不是 none；要改配置先征得同意');
    console.log('  - see_now watch：要更硬的证据时跑一次（会抓整屏）');
    console.log('  - 真鼠标五项（hover / 拖拽 / 点击穿透 / IME / pointer）攒批再做');
  }
  process.exit(count('fail') ? 1 : 0);
}

const isMain = process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url;
if (isMain) main();
