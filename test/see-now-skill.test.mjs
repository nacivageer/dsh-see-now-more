/**
 * 随包操作手册（`skills/see-now/SKILL.md`）与 `src/see-now-skill.js` 的守卫
 * （2026-12-18，schema 精简）。
 *
 * 为什么测：
 * - schema 精简后，完整 action / 参数说明在 skill 里——它必须和 schema 同步（每个
 *   action、每个参数都在手册里有条目；手册也不许引用不存在的 action）。
 * - 插件在 apply 时用 `ctx.skills.register(...)` 注册它；没挂 skill 服务或注册
 *   抛错时只能记日志，不能拖垮 see_now 本身。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { seeNowToolSpec, ACTION_VALUES } from '../src/tool-spec.js';
import {
  SKILL_FILE, SKILL_NAME, SKILL_CONTRACT,
  parseSkillFrontmatter, loadSeeNowSkill, registerSeeNowSkill,
} from '../src/see-now-skill.js';

const raw = readFileSync(SKILL_FILE, 'utf8');
const { attrs, content } = parseSkillFrontmatter(raw);
const spec = seeNowToolSpec();

test('随包 SKILL.md：frontmatter 与契约版本', () => {
  assert.equal(attrs.name, SKILL_NAME);
  assert.ok(typeof attrs.description === 'string' && attrs.description.length > 20, 'description 太短或缺失');
  assert.equal(attrs.metadata?.contract, SKILL_CONTRACT, 'contract 版本要和代码一致');
});

test('skill 覆盖 ACTION_VALUES 的每个 action，且不引用不存在的 action', () => {
  for (const value of ACTION_VALUES) {
    assert.ok(content.includes(value), `skill 里找不到 action ${value}`);
  }
  const refs = [...content.matchAll(/action:\s*"([a-z-]+)"/g)].map((m) => m[1]);
  for (const ref of refs) {
    assert.ok(ACTION_VALUES.includes(ref), `skill 引用了 schema 里不存在的 action:"${ref}"`);
  }
});

test('skill 覆盖 schema 声明的每个参数名', () => {
  for (const key of Object.keys(spec.parameters)) {
    assert.ok(content.includes(key), `skill 里找不到参数 ${key}`);
  }
});

test('loadSeeNowSkill 返回可注册对象：正文去掉 frontmatter，带 path/source/contract', () => {
  const skill = loadSeeNowSkill();
  assert.equal(skill.name, SKILL_NAME);
  assert.ok(skill.content.length > 200);
  assert.ok(!skill.content.startsWith('---'), '正文不该还带 frontmatter');
  assert.equal(skill.content.trimStart().startsWith('# see_now 操作手册'), true);
  assert.equal(skill.source, 'bundled');
  assert.equal(skill.path, SKILL_FILE);
  assert.equal(skill.metadata.contract, SKILL_CONTRACT);
  assert.ok(skill.description.includes('see_now'), 'skill 目录描述要提到 see_now，模型才知道何时加载');
});

test('registerSeeNowSkill：拿不到 skills 服务时返回 null、记一行日志、不抛', () => {
  let logged = '';
  const off = registerSeeNowSkill(null, { log: (m) => { logged += m; } });
  assert.equal(off, null);
  assert.match(logged, /skills\.register/);
});

test('registerSeeNowSkill：register 抛错时只记日志、不抛', () => {
  let logged = '';
  const skills = { register() { throw new Error('boom'); } };
  const off = registerSeeNowSkill(skills, { log: (m) => { logged += m; } });
  assert.equal(off, null);
  assert.match(logged, /register 抛错/);
});

test('registerSeeNowSkill：注册成功返回 disposer，注册对象含 name/content/path/source/bundled', () => {
  const calls = [];
  const dispose = () => {};
  const skills = { register(skill) { calls.push(skill); return dispose; } };
  const off = registerSeeNowSkill(skills);
  assert.equal(off, dispose);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].name, SKILL_NAME);
  assert.equal(calls[0].source, 'bundled');
  assert.equal(calls[0].path, SKILL_FILE);
  assert.ok(calls[0].content.includes('## 二、选择 action'));
});
