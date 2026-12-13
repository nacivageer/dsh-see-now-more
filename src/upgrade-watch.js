/**
 * upgrade-watch.js — DSH 版本变了，提醒会话该复验一次（2026-12-13）。
 *
 * ## 为什么在插件里做
 *
 * 这个插件直接读 DSH 的内部接口（`sessionController` / `tools` / `attachments` /
 * `~/.dsh/sessions` 的目录格式），升级后坏掉是正常预期。而「升级了没有」只有插件
 * 自己在**启动那一刻**看得到 —— agent 不会主动去读安装目录，用户也不会记得说。
 *
 * 所以这里只做一件小事：记住上次见到的 DSH 版本，变了就在会话里提一句
 * 「有 `npm run check:upgrade`，跑不跑你判断」。**它不复验、不跑脚本、不改任何配置**。
 *
 * ## 只认运行中的安装
 *
 * 版本从 `DSH_INSTALL_DIR/package.json` 读（运行中那份，在 app.asar 里）；读不到依次退到
 * `process.resourcesPath` 与 argv 里的 `<…>@deepseek-ai/dsh` 目录。三个都失败就记一行
 * 日志、**留到下一次启动再看**，不猜、不把 `?` 当成一次版本变化。
 *
 * ## 状态落在 `upgrade.json`
 *
 * ```json
 * {"v":1,"version":"0.3.0-rc.1","previous":"0.3.0-alpha.1","at":…,"notified":false}
 * ```
 *
 * `notified:false` = 这次变化还没告诉过谁（启动时没有绑定会话，或投递失败）。留着它，
 * 下一次启动或下一次 `status` 才补得上 —— 提醒只发一次，不重复。
 */

import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';

export const UPGRADE_FILE = 'upgrade.json';
export const UPGRADE_FILE_VERSION = 1;
/** 读不到版本时的占位。**不要**拿它当一次版本变化去提醒。 */
export const UNKNOWN_VERSION = '?';

const VERSION_RE = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/;

/** 读 JSON，容忍 BOM；坏文件当不存在。 */
function readJsonFile(path) {
  try {
    return JSON.parse(String(readFileSync(path, 'utf8')).replace(/^\uFEFF/, ''));
  } catch {
    return null;
  }
}

/** 原子写：`.tmp` 再 rename（窗/别的进程可能正在读）。 */
function writeJsonAtomic(path, value) {
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.tmp`;
  writeFileSync(tmp, `${JSON.stringify(value, null, 2)}\n`, 'utf8');
  renameSync(tmp, path);
}

/**
 * 读运行中的 DSH 版本。读不到返回 `'?'`，**不猜**。
 *
 * 候选顺序：显式环境变量 → resourcesPath 下的 app.asar → argv 里的 dsh 包目录。
 * 第三个是兜底：本机 `host.json` 的 argv[2] 就是那个目录，但别把它当唯一来源。
 */
export function readDshVersion({
  env = process.env,
  argv = process.argv,
  resourcesPath = process.resourcesPath,
  readFile = readFileSync,
} = {}) {
  const candidates = [];
  if (typeof env?.DSH_INSTALL_DIR === 'string' && env.DSH_INSTALL_DIR.trim()) {
    candidates.push(join(env.DSH_INSTALL_DIR.trim(), 'package.json'));
  }
  if (typeof resourcesPath === 'string' && resourcesPath.trim()) {
    candidates.push(join(resourcesPath.trim(), 'app.asar', 'dsh', 'node_modules', '@deepseek-ai', 'dsh', 'package.json'));
  }
  for (const a of Array.isArray(argv) ? argv : []) {
    if (typeof a === 'string' && /@deepseek-ai[\\/]dsh$/.test(a.trim())) {
      candidates.push(join(a.trim(), 'package.json'));
    }
  }
  for (const path of candidates) {
    try {
      const j = JSON.parse(String(readFile(path, 'utf8')).replace(/^\uFEFF/, ''));
      const version = String(j?.version ?? '').trim();
      if (VERSION_RE.test(version)) return version;
    } catch { /* 换下一个候选；asar 读不到是正常分支 */ }
  }
  return UNKNOWN_VERSION;
}

/** 读 `upgrade.json`；没有/坏掉都返回 null（第一次装就是"没有"）。 */
export function readUpgradeRecord(dir) {
  const it = readJsonFile(join(dir, UPGRADE_FILE));
  if (!it || typeof it !== 'object') return null;
  return {
    version: typeof it.version === 'string' ? it.version : '',
    previous: typeof it.previous === 'string' ? it.previous : '',
    at: Number.isFinite(it.at) ? it.at : 0,
    notified: it.notified !== false,
  };
}

/**
 * 比对并落盘。**纯逻辑**（除了读写这个文件），返回这一拍该不该提醒。
 *
 * @returns {{ok:boolean, reason?:string, changed:boolean, first:boolean,
 *            from:string, to:string, pending:boolean}}
 */
export function noteUpgrade({ dir, version, now = Date.now(), log = () => {} } = {}) {
  const to = String(version ?? '').trim();
  const base = { ok: true, changed: false, first: false, from: '', to, pending: false };
  if (!VERSION_RE.test(to)) {
    return { ...base, ok: false, reason: `读不到 DSH 版本（${to || '空'}）—— 不把它当成一次变化` };
  }
  const prev = readUpgradeRecord(dir);
  if (!prev) {
    writeJsonAtomic(join(dir, UPGRADE_FILE), {
      v: UPGRADE_FILE_VERSION, version: to, previous: '', at: now, notified: true,
    });
    try { log?.(`DSH 版本：${to}（第一次记录，不提醒）`); } catch { /* 日志失败不影响 */ }
    return { ...base, first: true };
  }
  if (prev.version === to) {
    return { ...base, from: prev.previous, pending: prev.notified === false };
  }
  writeJsonAtomic(join(dir, UPGRADE_FILE), {
    v: UPGRADE_FILE_VERSION, version: to, previous: prev.version, at: now, notified: false,
  });
  try { log?.(`DSH 版本变化：${prev.version || '?'} → ${to}（待提醒）`); } catch { /* 同上 */ }
  return { ...base, changed: true, from: prev.version || UNKNOWN_VERSION, pending: true };
}

/** 提醒已经送到（或明确不再送）。只翻这一个布尔，不碰别的字段。 */
export function markNotified({ dir, now = Date.now(), log = () => {} } = {}) {
  const prev = readUpgradeRecord(dir);
  if (!prev) return { ok: false, reason: '没有 upgrade.json' };
  if (prev.notified) return { ok: true, already: true };
  writeJsonAtomic(join(dir, UPGRADE_FILE), {
    v: UPGRADE_FILE_VERSION,
    version: prev.version,
    previous: prev.previous,
    at: prev.at || now,
    notified: true,
  });
  try { log?.('DSH 升级提醒：已送出'); } catch { /* 同上 */ }
  return { ok: true };
}

/**
 * 投进会话的那段话。**是提醒，不是命令**：跑不跑、跑到哪一步交给判定的人。
 * 措辞对齐重启回执（一句事实 + 一条可查的路径），不写「请务必」。
 */
export function upgradeNoticeText(from, to) {
  const a = String(from ?? '') || UNKNOWN_VERSION;
  const b = String(to ?? '') || UNKNOWN_VERSION;
  return [
    `（看屏幕 · 版本变化）DSH 从 ${a} 变到 ${b}。`,
    '这个插件依赖 DSH 的内部接口与托管 Python，升级后建议复验一次：`npm run check:upgrade`'
      + '（只读，核版本落差 / profile 副本 / 客户端推送 / 悬浮窗 / 单测），判不了的项照 `docs/升级复验.md`。',
    '跑不跑、跑到哪一步由你判断；没验的项记「未验」，别当成整套都验过。',
  ].join('\n');
}

/** `status` 里那一行：常驻的是版本号，待提醒时多一句。 */
export function dshVersionLine(version, pending = null) {
  const v = String(version ?? '') || UNKNOWN_VERSION;
  if (!pending || !pending.from) return `DSH：${v}`;
  return `DSH：${v}（从 ${pending.from} 变的；复验：npm run check:upgrade，清单 docs/升级复验.md）`;
}
