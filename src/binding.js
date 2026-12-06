/**
 * binding.js — 「这扇窗归哪个会话」的判断（2026-12-06 格定）。
 *
 * 入口按钮（`src/open-window.js` 的 `handleOpen`）早就是这个口径：从哪个会话点开窗，
 * 就把 `see-now.json` 的 `session` 写成它。**工具这边漏了同一个动作** ——
 * 于是 DSH 重启之后会话 id 变了、绑定还指着重启前那个，新会话的 `say` 被
 * `sayAllowed` 的「别的会话」闸静默丢掉（2026-12-06 实测：`chat.jsonl` 里查不到那句、
 * `quiet-until.json` 也没写 —— 等于它说话的时候还以为自己没在说话）。
 *
 * 这里只放**纯判断**：什么时候该把绑定改成调用方。落盘与缓存刷新在 `src/index.js`。
 */

/**
 * 这几个动作是「由它驱动这扇窗」。
 *
 * **`status` / `peek` / `say` 不在里面**：那只是看一眼，改归属会让两个会话互相踢。
 */
export const ADOPT_ACTIONS = Object.freeze(['watch', 'start', 'listen', 'window']);

/**
 * @param {object} o
 * @param {string} o.action          规范化之后的行为名（小写）
 * @param {boolean|undefined} o.show `window` 动作的 show 参数
 * @param {string} [o.caller]        调用方会话 id（`run.agent.id`）
 * @param {string|null} [o.bound]    当前绑定的会话 id
 * @param {boolean} [o.loopRunning]  常驻循环此刻是不是在跑
 * @returns {boolean} true = 把绑定改成 caller
 */
export function shouldAdoptBinding({ action, show, caller, bound, loopRunning } = {}) {
  const a = String(action ?? '').toLowerCase();
  const me = String(caller ?? '').trim();
  if (!me) return false;                    // 拿不到调用方就不猜
  if (!ADOPT_ACTIONS.includes(a)) return false;
  // `window` 不带 show 只是问状态、`show:false` 是把窗藏起来 —— 都不是"开窗"
  if (a === 'window' && show !== true) return false;
  if (String(bound ?? '') === me) return false;   // 已经是它的
  // 窗正被另一个会话用着（循环在跑且绑着别人）：不许抢，那一轮还在看
  if (loopRunning && bound) return false;
  return true;
}
