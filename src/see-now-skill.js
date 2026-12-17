/**
 * see-now-skill.js — 随包发布的 see_now 完整操作手册（`skills/see-now/SKILL.md`）。
 *
 * **为什么在这里注册，而不是拷到 `~/.dsh/skills/`**：DSH 的 skill 注册表
 * （`@deepseek-ai/dsh-skill`）允许插件在 apply 时调用 `ctx.skills.register({...})`
 * 注册一个内存技能（同步、返回 disposer）。这样 skill 随插件包一起发布、与 schema
 * 同版本；升级只换 profile 里的插件副本，不用再维护第二份手抄件。
 *
 * **可选依赖**：`skills` 不进插件的 `inject`。宿主没挂 skill 服务、或宿主旧到没有
 * `ctx.skills.register` 时，这里只记一行日志并返回 null —— see_now 本身照常工作
 * （schema 里的最小语义足够调用常见功能）。
 *
 * 守卫：`test/see-now-skill.test.mjs` 校验文件存在、frontmatter 可解析、contract
 * 版本与 `ACTION_VALUES` / 参数名一致。
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

/** 技能名（kebab-case；`ctx.skills.register` 按这个名字登记）。 */
export const SKILL_NAME = 'see-now';

/** 契约版本：action / 参数语义不兼容变化时升级（schema 与 skill 一起改）。 */
export const SKILL_CONTRACT = 'see-now-v1';

/** 手册在包里的绝对路径。 */
export const SKILL_FILE = join(
  dirname(dirname(fileURLToPath(import.meta.url))),
  'skills', SKILL_NAME, 'SKILL.md',
);

/** 去掉 YAML 值两头的引号（只处理这两层需要的最小子集）。 */
function unquote(value) {
  const s = String(value).trim();
  if (s.length >= 2 && ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'")))) {
    const inner = s.slice(1, -1);
    return s.startsWith('"') ? inner.replace(/\\"/g, '"').replace(/\\\\/g, '\\') : inner.replace(/''/g, "'");
  }
  return s;
}

/**
 * 解析 SKILL.md 的 YAML frontmatter（只认 name / description / whenToUse /
 * metadata 下的单层键值）。返回 `{ attrs, content }`，content 是去掉 frontmatter
 * 之后的正文 —— 与 filesystem provider 交给模型的形态一致。
 */
export function parseSkillFrontmatter(raw) {
  const m = /^---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/.exec(raw);
  if (!m) throw new Error('SKILL.md 缺 YAML frontmatter');
  const attrs = {};
  let current = null;
  for (const line of m[1].split(/\r?\n/)) {
    if (!line.trim() || line.trim().startsWith('#')) continue;
    const sub = /^[ \t]+([A-Za-z0-9_-]+):[ \t]*(.*)$/.exec(line);
    if (sub && current === 'metadata') {
      attrs.metadata = attrs.metadata ?? {};
      attrs.metadata[sub[1]] = unquote(sub[2]);
      continue;
    }
    const top = /^([A-Za-z0-9_-]+):[ \t]*(.*)$/.exec(line);
    if (!top) continue;
    current = top[1];
    if (current === 'metadata') {
      attrs.metadata = {};
      continue;
    }
    attrs[current] = unquote(top[2]);
  }
  return { attrs, content: raw.slice(m[0].length).replace(/^\r?\n/, '') };
}

/**
 * 读并发解析 `skills/see-now/SKILL.md`，返回可直接交给 `ctx.skills.register` 的
 * 注册对象（不含 provider/invocation，由注册表补默认值）。
 */
export function loadSeeNowSkill(file = SKILL_FILE) {
  const { attrs, content } = parseSkillFrontmatter(readFileSync(file, 'utf8'));
  if (attrs.name !== SKILL_NAME) {
    throw new Error(`SKILL.md 的 name 应为 ${SKILL_NAME}，实际是 ${attrs.name ?? '（缺）'}`);
  }
  if (!attrs.description) throw new Error('SKILL.md 缺 description');
  if (attrs.metadata?.contract && attrs.metadata.contract !== SKILL_CONTRACT) {
    throw new Error(`SKILL.md 的 contract 是 ${attrs.metadata.contract}，代码要的是 ${SKILL_CONTRACT}`);
  }
  return {
    name: attrs.name,
    description: attrs.description,
    ...(attrs.whenToUse ? { whenToUse: attrs.whenToUse } : {}),
    content,
    source: 'bundled',
    path: file,
    metadata: { ...(attrs.metadata ?? {}), contract: attrs.metadata?.contract ?? SKILL_CONTRACT },
  };
}

/**
 * 在插件的 apply 里调用：把随包手册注册进宿主 skill 注册表。
 * @param {unknown} skills `serviceOf(ctx, 'skills')` 拿到的服务（可能为 null/旧宿主没有 register）
 * @param {{ file?: string, log?: (m: string) => void }} [options]
 * @returns {(() => void) | null} 注册成功返回 disposer（调用方收进 disposers）；否则 null
 */
export function registerSeeNowSkill(skills, { file = SKILL_FILE, log } = {}) {
  const register = skills && typeof skills === 'object' ? skills.register : undefined;
  if (typeof register !== 'function') {
    log?.('技能注册跳过：宿主没有 skills.register（不影响 see_now 工具）');
    return null;
  }
  let skill;
  try {
    skill = loadSeeNowSkill(file);
  } catch (e) {
    log?.(`技能注册跳过：读 ${file} 失败（${e?.message ?? e}）`);
    return null;
  }
  try {
    const dispose = register.call(skills, skill);
    return typeof dispose === 'function' ? dispose : null;
  } catch (e) {
    log?.(`技能注册跳过：register 抛错（${e?.message ?? e}）`);
    return null;
  }
}
