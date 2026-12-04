/**
 * canned-lines.js — 一字不差、天天重复的固定播报台词。
 *
 * 为什么要单列（2026-12-04）：这些句子每天念几十遍，而 TTS 按字数计费，
 * 提前合成进缓存就只买一次；更要紧的是它们**不是同一种说话方式**——
 * 通知和模式播报是「在旁边接一句」，不是交代进度。所以适配器按这张表把它们
 * 统一路由到反应档，而不是让它们跟着 `speakScope` 或字数走。
 *
 * 两个来源：
 *  - `src/index.js` 的 `speakAssistantReply` 里硬编码的两句（新消息 / 超长提示）
 *  - `src/mode-announce.js` 的四档播报
 *
 * 改文案时同步这里，`test/canned-lines.test.mjs` 会拦漂移。
 */

import { MODE_ANNOUNCE } from './mode-announce.js';

/** 硬编码在 `src/index.js`；改那边就改这里。 */
export const NOTIFY_LINES = Object.freeze([
  '我发了【新】消息。',
  '我发了很【长】的一条消息，你暂停看看吧。',
]);

export const CANNED_LINES = Object.freeze([...NOTIFY_LINES, ...Object.values(MODE_ANNOUNCE)]);

/** `【…】` / `〔…〕` 是重读标记，比对前先剥掉（合成时也会剥，两边要一致）。 */
function norm(text) {
  return String(text ?? '').replace(/[〔【]([^〕】]*)[〕】]/g, '$1').trim();
}

const CANNED_SET = new Set(CANNED_LINES.map(norm));

/** 这句话是不是固定播报（决定用哪把嗓子念）。 */
export function isCannedLine(text) {
  return CANNED_SET.has(norm(text));
}
