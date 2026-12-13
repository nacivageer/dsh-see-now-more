/**
 * DSH 版本变化提醒（2026-12-13，`src/upgrade-watch.js`）。
 *
 * 守三件事：
 * 1. 版本只认「运行中的安装」——三个来源按顺序试，都读不到就 `?`，**不猜、不当成变化**；
 * 2. 第一次装只记不提醒，版本变了才提醒，且只提醒一次（`notified` 布尔管这个）；
 * 3. 接线在 `index.js` 里真的存在（提醒走绑定会话，没绑定就挂到 status）。
 *
 * 不碰真文件：每个用例一个临时目录。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import {
  UNKNOWN_VERSION, UPGRADE_FILE,
  readDshVersion, readUpgradeRecord, noteUpgrade, markNotified, upgradeNoticeText, dshVersionLine,
} from '../src/upgrade-watch.js';

const ROOT = join(import.meta.dirname, '..');
const mkdir = () => mkdtempSync(join(tmpdir(), 'dsh-upgrade-'));

/** 写一个假 package.json（或任意内容），返回它的路径。 */
function fakePkg(dir, version) {
  const p = join(dir, 'package.json');
  writeFileSync(p, JSON.stringify({ name: '@deepseek-ai/dsh', version }), 'utf8');
  return p;
}

test('readDshVersion：优先 DSH_INSTALL_DIR', () => {
  const d = mkdir();
  const install = join(d, 'install');
  mkdirSync(install, { recursive: true });
  fakePkg(install, '9.9.9-test.1');
  const got = readDshVersion({ env: { DSH_INSTALL_DIR: install }, argv: [], resourcesPath: '' });
  assert.equal(got, '9.9.9-test.1');
});

test('readDshVersion：DSH_INSTALL_DIR 读不到时退到 resourcesPath 的 app.asar', () => {
  const d = mkdir();
  const res = join(d, 'resources');
  const pkgDir = join(res, 'app.asar', 'dsh', 'node_modules', '@deepseek-ai', 'dsh');
  mkdirSync(pkgDir, { recursive: true });
  fakePkg(pkgDir, '1.2.3');
  const got = readDshVersion({ env: { DSH_INSTALL_DIR: join(d, 'nope') }, argv: [], resourcesPath: res });
  assert.equal(got, '1.2.3');
});

test('readDshVersion：再退到 argv 里的 @deepseek-ai/dsh 目录', () => {
  const d = mkdir();
  const pkgDir = join(d, 'x', 'node_modules', '@deepseek-ai', 'dsh');
  mkdirSync(pkgDir, { recursive: true });
  fakePkg(pkgDir, '0.3.0-rc.1');
  const got = readDshVersion({ env: {}, argv: ['app.exe', join(d, 'host.js'), pkgDir], resourcesPath: '' });
  assert.equal(got, '0.3.0-rc.1');
});

test('readDshVersion：都读不到 / 版本形状不对 → ?，不猜', () => {
  const d = mkdir();
  const bad = join(d, 'bad.json');
  writeFileSync(bad, JSON.stringify({ version: 'not-a-version' }), 'utf8');
  assert.equal(readDshVersion({ env: { DSH_INSTALL_DIR: d }, argv: [], resourcesPath: '' }), UNKNOWN_VERSION);
});

test('noteUpgrade：第一次只记录不提醒，notified 落成 true', () => {
  const d = mkdir();
  const r = noteUpgrade({ dir: d, version: '0.3.0-rc.1' });
  assert.equal(r.first, true);
  assert.equal(r.changed, false);
  assert.equal(r.pending, false);
  const rec = readUpgradeRecord(d);
  assert.equal(rec.version, '0.3.0-rc.1');
  assert.equal(rec.notified, true);
});

test('noteUpgrade：版本相同不提醒，pending 跟随上次的 notified', () => {
  const d = mkdir();
  noteUpgrade({ dir: d, version: '0.3.0-rc.1' });
  const same = noteUpgrade({ dir: d, version: '0.3.0-rc.1' });
  assert.equal(same.changed, false);
  assert.equal(same.pending, false);
});

test('noteUpgrade：版本变了 → 提醒一次，previous 落盘', () => {
  const d = mkdir();
  noteUpgrade({ dir: d, version: '0.3.0-alpha.1' });
  const r = noteUpgrade({ dir: d, version: '0.3.0-rc.1' });
  assert.equal(r.changed, true);
  assert.equal(r.from, '0.3.0-alpha.1');
  assert.equal(r.to, '0.3.0-rc.1');
  assert.equal(r.pending, true);
  const rec = readUpgradeRecord(d);
  assert.equal(rec.version, '0.3.0-rc.1');
  assert.equal(rec.previous, '0.3.0-alpha.1');
  assert.equal(rec.notified, false);
});

test('noteUpgrade：读不到版本（?）不写文件、不提醒', () => {
  const d = mkdir();
  const r = noteUpgrade({ dir: d, version: UNKNOWN_VERSION });
  assert.equal(r.ok, false);
  assert.equal(r.changed, false);
  assert.equal(readUpgradeRecord(d), null);
});

test('noteUpgrade：上次没送到（notified:false）这一拍 pending 仍是 true', () => {
  const d = mkdir();
  noteUpgrade({ dir: d, version: '0.3.0-alpha.1' });
  noteUpgrade({ dir: d, version: '0.3.0-rc.1' });
  const again = noteUpgrade({ dir: d, version: '0.3.0-rc.1' });
  assert.equal(again.changed, false);
  assert.equal(again.pending, true);
  assert.equal(again.from, '0.3.0-alpha.1');
});

test('markNotified：只翻布尔，版本与 previous 不动', () => {
  const d = mkdir();
  noteUpgrade({ dir: d, version: '0.3.0-alpha.1' });
  noteUpgrade({ dir: d, version: '0.3.0-rc.1' });
  const r = markNotified({ dir: d });
  assert.equal(r.ok, true);
  const rec = readUpgradeRecord(d);
  assert.equal(rec.notified, true);
  assert.equal(rec.version, '0.3.0-rc.1');
  assert.equal(rec.previous, '0.3.0-alpha.1');
  assert.equal(markNotified({ dir: d }).already, true);
});

test('markNotified：没有文件 → ok:false', () => {
  assert.equal(markNotified({ dir: mkdir() }).ok, false);
});

test('noteUpgrade：坏 JSON 当成第一次（不炸、不误报变化）', () => {
  const d = mkdir();
  writeFileSync(join(d, UPGRADE_FILE), '{not json', 'utf8');
  const r = noteUpgrade({ dir: d, version: '0.3.0-rc.1' });
  assert.equal(r.first, true);
  assert.equal(r.changed, false);
});

test('升级提醒文案：带两个版本与 check:upgrade，且不写成命令', () => {
  const t = upgradeNoticeText('0.3.0-alpha.1', '0.3.0-rc.1');
  assert.match(t, /0\.3\.0-alpha\.1/);
  assert.match(t, /0\.3\.0-rc\.1/);
  assert.match(t, /npm run check:upgrade/);
  assert.match(t, /docs\/升级复验\.md/);
  assert.match(t, /由你判断/);
  assert.doesNotMatch(t, /请务必|必须马上/);
});

test('status 那行：没有待提醒只有版本号，有待提醒带「从 X 变的」', () => {
  assert.equal(dshVersionLine('0.3.0-rc.1', null), 'DSH：0.3.0-rc.1');
  assert.equal(dshVersionLine('0.3.0-rc.1', { from: '0.3.0-alpha.1' }),
    'DSH：0.3.0-rc.1（从 0.3.0-alpha.1 变的；复验：npm run check:upgrade，清单 docs/升级复验.md）');
  assert.equal(dshVersionLine(UNKNOWN_VERSION, null), `DSH：${UNKNOWN_VERSION}`);
});

test('接线守卫：index.js 启动时比对版本、提醒投给绑定会话、status 带版本行', () => {
  const src = readFileSync(join(ROOT, 'src/index.js'), 'utf8');
  assert.match(src, /noteUpgrade\(\{ dir: chatDir\(\), version: dshVersion, log \}\)/);
  assert.match(src, /upgradeNoticeText\(up\.from, up\.to\)/, '提醒文案要走 upgradeNoticeText');
  assert.match(src, /没有绑定会话，提醒留到下一次 status/);
  assert.match(src, /dshVersionLine\(dshVersion, pendingUpgrade\)/);
  // 没绑定会话时不能退到"最近说话的会话"——那是在猜，投错就会让别的会话跑起来
  assert.doesNotMatch(src, /升级提醒[\s\S]{0,200}lastSessionId/);
});
