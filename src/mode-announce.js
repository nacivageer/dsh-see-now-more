/**
 * mode-announce.js — 切感官模式时念的那一句（2026-12-04）。
 *
 * 只放两个判断：**哪一档念什么**、**什么朗读范围才念**。发声仍走 `speech.js` 的总线，
 * 调用点在 `index.js` 的两处「模式被选中」的入口（设置卡 / `action:"listen"`）。
 *
 * 文案里的 `【…】` 是语音重读标记（适配器转成 SSML 的重读段），气泡里不显示这些括号；
 * 这条播报**只出声、不写气泡**。
 */

/** 四档各一句。键和 `see_now` 的 mode 值一致（`off` 不是一档模式，不进来）。 */
export const MODE_ANNOUNCE = Object.freeze({
  both: '现在是【视听】都开着',
  vision: '现在只开了【视觉】',
  // 想强调「听觉」和「黑听抬头」两处，但这套语音标记**每条只认一段重读**
  // （edge / SAPI 的合成都只取第一个标记，第二段会把 `【】` 当正文念出来），
  // 所以合成一段：两个词都在重读里，代价是中间那个「，会」也一起重读（2026-12-04）。
  audio: '现在只开了【听觉，会黑听抬头】',
  none: '现在全部感官【关闭】了',
});

/**
 * 这一档要念的句子；不认识的档位返回空串（调用方据此跳过，不会念出「undefined」）。
 * @param {string} mode
 * @returns {string}
 */
export function modeAnnounceText(mode) {
  return MODE_ANNOUNCE[String(mode ?? '')] ?? '';
}

/**
 * 朗读范围不是「关」才播报。
 *
 * `off` 是用户明确说过的"不要声音"（那时只有 `say` 出声），模式播报一起挡掉；
 * `notify` / `reaction` / `full` 都念 —— 这句不是"新消息提示"，是"你刚切的那一档生效了"。
 * @param {string} scope
 * @returns {boolean}
 */
export function shouldAnnounceMode(scope) {
  return String(scope ?? 'off') !== 'off';
}
