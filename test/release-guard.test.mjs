/**
 * release-guard.test.mjs — 发版脚本的护栏（`scripts/release.mjs`）。
 *
 * 这个脚本会打 tag、推远端、建**公开** Release，所以护栏必须自己先有测试：
 *   - 版本号形状（`<复验版本>-more.N`），且前半段必须跟进 README 第一屏；
 *   - 授权文件 fail-closed（缺 / 写坏 / 过期 / allow 不是 true → 拒绝）；
 *   - 默认 dry-run（没有 `--go` 一个字节都不动）；
 *   - `--simulate` 只打印命令。
 *
 * 这些用例都**不会**碰真实的 git / gh：拒绝路径在读授权那一刻就退出了，
 * simulate 路径连 git 都不问。唯一的外部依赖是仓库里的 package.json / CHANGELOG.md。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

import {
  authPath, buildSteps, changelogSection, compareVersions, readAuth, repoOf, validateVersion,
  verifiedDshFromReadme, versionRegression,
} from '../scripts/release.mjs';

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const VER = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8')).version;
const README = readFileSync(join(ROOT, 'README.md'), 'utf8');
const esc = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

function runCli(args, env = {}) {
  return spawnSync(process.execPath, [join('scripts', 'release.mjs'), ...args], {
    cwd: ROOT,
    encoding: 'utf8',
    timeout: 120_000,
    env: { ...process.env, ...env },
  });
}

function tmpAuth(json) {
  const dir = mkdtempSync(join(tmpdir(), 'see-release-'));
  const p = join(dir, 'auth.json');
  writeFileSync(p, typeof json === 'string' ? json : JSON.stringify(json), 'utf8');
  return { path: p, cleanup: () => rmSync(dir, { recursive: true, force: true }) };
}

test('validateVersion：形状是「复验版本 + more.N」，且前缀必须跟进 README', () => {
  assert.equal(validateVersion('0.3.0-rc.1-more.73').ok, true);
  assert.equal(validateVersion('0.3.0-more.1').ok, true);
  assert.equal(validateVersion('0.3.0-rc.1-more.73', '0.3.0-rc.1-more.73', '0.3.0-rc.1').ok, true);
  for (const bad of ['0.3.0-rc.1', '0.3.0', '0.3.0-rc.1-more', '0.3.0-rc.1-more.x',
    'v0.3.0-rc.1-more.73', 'more.73', '', null, undefined]) {
    assert.equal(validateVersion(bad).ok, false, `应拒绝：${bad}`);
  }
  // 形状合法但前缀没跟进 README 的复验版本：一样拒（号码不许替没验过的 DSH 站台）
  const stale = validateVersion('0.1.1-more.46', undefined, '0.3.0-rc.1');
  assert.equal(stale.ok, false);
  assert.match(stale.reason, /0\.3\.0-rc\.1/);
  const mm = validateVersion('0.3.0-rc.1-more.73', '0.3.0-rc.1-more.72', '0.3.0-rc.1');
  assert.equal(mm.ok, false);
  assert.match(mm.reason, /dsh\.plugin\.json/);
});

test('verifiedDshFromReadme：只认第一屏那行「桌面版 `x.y.z`」', () => {
  assert.equal(verifiedDshFromReadme(README), '0.4.0-alpha.1');
  const front = (dsh) => `## 先看：能不能装\n\n- **DSH**：桌面版 \`${dsh}\`\n\n## 功能概览\n`;
  assert.equal(verifiedDshFromReadme(front('0.3.0-rc.1')), '0.3.0-rc.1');
  assert.equal(verifiedDshFromReadme(front('not-a-version')), null);
  assert.equal(verifiedDshFromReadme('## 先看：能不能装\n\n没写版本\n\n## 功能概览'), null);
  assert.equal(verifiedDshFromReadme('## 功能概览\n桌面版 `0.3.0-rc.1`'), null, '不在第一屏就不算');
  assert.equal(verifiedDshFromReadme(''), null);
});

const REPOS = ['nacivageer/dsh-see-now-more'];

test('readAuth：缺 / 坏 / allow 非 true / 过期 / 没写范围 都拒绝，合法的放行', () => {
  const today = new Date('2026-11-27T12:00:00');
  assert.equal(readAuth('/definitely/not/here.json', today).ok, false);

  const broken = tmpAuth('{not json');
  try { assert.equal(readAuth(broken.path, today).ok, false); } finally { broken.cleanup(); }

  for (const [label, json] of [
    ['allow=false', { allow: false, until: '2027-01-31', repos: REPOS }],
    ['没有 until', { allow: true, repos: REPOS }],
    ['until 形状不对', { allow: true, until: '2027/1/31', repos: REPOS }],
    ['until 不存在', { allow: true, until: '2027-02-31', repos: REPOS }],
    ['已过期', { allow: true, until: '2026-11-26', repos: REPOS }],
    ['没写范围', { allow: true, until: '2027-01-31' }],
    ['范围是空数组', { allow: true, until: '2027-01-31', repos: [] }],
  ]) {
    const t = tmpAuth(json);
    try {
      assert.equal(readAuth(t.path, today).ok, false, `${label} 应被拒绝`);
    } finally { t.cleanup(); }
  }

  // 长期有效：不是「每次发版重建一份当天过期的」
  const okAuth = tmpAuth({ allow: true, until: '2027-11-27', repos: REPOS });
  try {
    const r = readAuth(okAuth.path, today);
    assert.equal(r.ok, true);
    assert.match(r.reason, /2027-11-27/);
    assert.deepEqual(r.repos, REPOS);
    assert.match(r.reason, /nacivageer\/dsh-see-now-more/);
  } finally { okAuth.cleanup(); }
});

test('repoOf：https / ssh / 带 .git 都能取出 owner/repo', () => {
  assert.equal(repoOf('https://github.com/nacivageer/dsh-see-now-more.git'), REPOS[0]);
  assert.equal(repoOf('https://github.com/nacivageer/dsh-see-now-more'), REPOS[0]);
  assert.equal(repoOf('git@github.com:nacivageer/dsh-see-now-more.git'), REPOS[0]);
  assert.equal(repoOf('git@github.com:nacivageer/dsh-see-now-more'), REPOS[0]);
  assert.equal(repoOf(''), null);
  assert.equal(repoOf('https://example.com/x/y.git'), null);
});

test('authPath：默认在 ~/.dsh，可被 DSH_SEE_RELEASE_AUTH 覆盖（测试用）', () => {
  assert.match(authPath({}), /see-now-release\.json$/);
  assert.equal(authPath({ DSH_SEE_RELEASE_AUTH: 'C:/x/y.json' }), 'C:/x/y.json');
});

test('changelogSection：取到本版、止于下一个二级标题、空段当没有', () => {
  const text = [
    '# Changelog', '',
    '## [0.1.1-more.46] - 2026-11-27', '', '### Added — 新东西', '- 一条说明', '',
    '## [0.1.1-more.45] - 2026-11-27', '', '- 旧的一行', '',
  ].join('\n');
  const body = changelogSection(text, '0.1.1-more.46');
  assert.ok(body.includes('一条说明'));
  assert.ok(!body.includes('旧的一行'), '不能把下一个版本的内容带进来');
  assert.equal(changelogSection(text, '0.1.1-more.99'), null);
  assert.equal(changelogSection('## [0.1.1-more.46] - 2026-11-27\n\n', '0.1.1-more.46'), null);
});

test('buildSteps：六步里的四件事，顺序与参数都对得上（prerelease / TagAtHead）', () => {
  const steps = buildSteps({ version: '0.3.0-rc.1-more.46', notesFile: '/tmp/n.md', homedir: 'C:/Users/x' });
  const names = steps.map((s) => s.name);
  assert.equal(steps.length, 6);
  assert.match(names[0], /node --test/);
  assert.match(names[1], /selftest-ui/);
  assert.match(names[2], /git tag v0\.3\.0-rc\.1-more\.46/);
  assert.match(names[3], /git-push\.ps1 -TagAtHead/);
  assert.match(names[4], /gh release create v0\.3\.0-rc\.1-more\.46/);
  assert.match(names[5], /install-dev/);

  const gh = steps[4].args;
  assert.ok(gh.includes('--prerelease'), '带 -more.N 的版本必须标 prerelease');
  assert.ok(gh.includes('/tmp/n.md'));
  const push = steps[3].args;
  assert.ok(push.some((a) => a.endsWith(join('.dsh', 'tools', 'git-push.ps1'))),
    `push 步骤要指向 ~/.dsh/tools/git-push.ps1，实际：${push.join(' ')}`);
  // 白名单：没有让调用方指定仓库 / 分支 / tag 形状的入口
  for (const s of steps) {
    assert.ok(!s.args.includes('--repo'), '不允许指定别的仓库');
    assert.ok(!s.args.includes('--branch'), '不允许指定别的分支');
  }
});

test('CLI 默认 dry-run：缺授权文件就拒绝（STOP），一个字节都不动', () => {
  const r = runCli([], { DSH_SEE_RELEASE_AUTH: join(tmpdir(), 'nope-see-release.json') });
  assert.equal(r.status, 1, r.stdout + r.stderr);
  assert.match(r.stdout, /STOP/);
  assert.match(r.stdout, /授权文件/);
  // 没有 --go 时不许出现任何「已开始执行」的行
  assert.ok(!/^\s*\[1\/6\]/m.test(r.stdout), 'dry-run 不该开始执行步骤');
});

test('CLI：授权过期 → 拒绝，并说清 until', () => {
  const t = tmpAuth({ allow: true, until: '2020-01-01' });
  try {
    const r = runCli([], { DSH_SEE_RELEASE_AUTH: t.path });
    assert.equal(r.status, 1, r.stdout + r.stderr);
    assert.match(r.stdout, /已过期/);
    assert.match(r.stdout, /2020-01-01/);
  } finally { t.cleanup(); }
});

test('CLI --simulate：只打印命令，不跑 git、不问授权', () => {
  const r = runCli(['--simulate'], { DSH_SEE_RELEASE_AUTH: join(tmpdir(), 'nope-see-release.json') });
  assert.equal(r.status, 0, r.stdout + r.stderr);
  assert.match(r.stdout, /simulate/);
  assert.match(r.stdout, new RegExp(`git tag -a v${esc(VER)}`));
  assert.match(r.stdout, new RegExp(`gate\\s+dsh\\s+${esc(VER.replace(/-more\.\d+$/, ''))}`));
  assert.match(r.stdout, /gh release create/);
  assert.match(r.stdout, /install-dev\.mjs/);
  assert.ok(!/^\s*\[1\/6\]/m.test(r.stdout), 'simulate 不该开始执行步骤');
});

test('CLI 参数：不认识的参数直接退 2，不当成 --go', () => {
  const r = runCli(['--force'], { DSH_SEE_RELEASE_AUTH: join(tmpdir(), 'nope-see-release.json') });
  assert.equal(r.status, 2, r.stdout + r.stderr);
  assert.match(r.stdout + r.stderr, /不认识的参数/);
});

test('版本线守卫：package.json 的版本必须在白名单形状里（否则脚本永远发不出去）', () => {
  const v = validateVersion(VER);
  assert.equal(v.ok, true, `package.json 现在是 ${VER}`);
});

test('compareVersions：核心段 / 预发布段 / -more.N 的数字都按 semver 比', () => {
  const lt = (a, b) => assert.equal(compareVersions(a, b), -1, `${a} 应低于 ${b}`);
  lt('0.1.1-more.9', '0.1.1-more.72');
  lt('0.1.1-more.72', '0.1.1-more.73');
  lt('0.1.1-more.999', '0.2.0-more.1');
  lt('0.2.2-rc.5-more.80', '0.3.0-rc.1-more.74');
  lt('0.3.0-alpha.1-more.9', '0.3.0-rc.1-more.1');
  lt('0.3.0-rc.1-more.1', '0.3.0-rc.2-more.1');
  lt('0.3.0-rc.1-more.1', '0.3.0'); // 预发布低于同号正式版
  assert.equal(compareVersions('0.1.1-more.72', '0.1.1-more.72'), 0);
  assert.equal(compareVersions('v0.1.1-more.72', '0.1.1-more.72'), 0);
  assert.equal(compareVersions('0.1.1-more.72', '0.1.1-more.9'), 1);
  assert.equal(compareVersions('not-a-version', '0.1.1-more.72'), null);
  assert.equal(compareVersions('', '0.1.1-more.72'), null);
});

test('versionRegression：拿「按时间最新的 tag」当基准，比它低才提醒', () => {
  // 有意回退过的形状：v0.2.0-more.1 数值更大但更早，基准必须是时间最新的 .72
  const tags = ['v0.1.1-more.72', 'v0.1.1-more.71', 'v0.2.0-more.1'];
  assert.equal(versionRegression('0.1.1-more.73', tags), null, '往前走不该提醒');
  assert.equal(versionRegression('0.1.1-more.72', tags), null, '相等不算低（tag 已存在会另拦）');
  const reg = versionRegression('0.3.0-alpha.1-more.9', ['v0.3.0-rc.1-more.74']);
  assert.ok(reg, '比上一个 tag 低要提醒');
  assert.equal(reg.prev, '0.3.0-rc.1-more.74');
  assert.equal(versionRegression('0.1.1-more.73', []), null, '没有 tag 不提醒');
  assert.equal(versionRegression('0.1.1-more.73', ['vfoo', 'v1.0']), null, '不是版本号的 tag 跳过');
});
