/**
 * 设置页接口的信任栅栏（**老宿主兜底**）。
 *
 * ## 现在走哪
 *
 * 2026-12-09 起，DSH 有 Connection 服务时两条路由注册在 `ctx.connection.fetch` 上，
 * 来源与凭据由载体内核检查（桌面页来自 `dsh-app://app`，只有共享 API 通道能带上
 * 桌面私有凭据）。本文件的逻辑只在**没有 Connection 的老宿主**上作为兜底。
 *
 * ## 为什么不能省
 *
 * 本插件注册的前缀是 `/api/see-now-more`，比内核自己的 `/api` 长，而 webServer 的
 * 分发规则是「最长前缀优先」。这些请求**根本不会经过内核的准入检查** —— 不设防的话，
 * 任何能连到 loopback 的进程（或一个跨站 fetch）都能读到用户的 `see-now.json`。
 *
 * ## 两层，按序尝试
 *
 * 1. 组合里有 `connection` 服务时，问它要判定结果 —— 那就是内核给自身 `/api` 用的
 *    同一套（信任栅栏 + 浏览器认证 cookie）。**它放行就放行**，不再叠加第 2 层：
 *    复刻那份比内核严（会看 Referer），叠上去会把桌面版的合法请求再拒一次。
 * 2. 没有这个服务时，用一份结构等价的复刻：Host 必须是 loopback（防 DNS rebinding）、
 *    不许跨站 fetch、Origin 存在时必须与 Host 同源。**不看 Referer** —— 内核也不看。
 *
 * 判定失败一律拒（403 / 503），绝不因为「服务自己报错」就放行 —— 那是把认证关掉。
 *
 * 来源：上游 `dsh-see-now` 0.2.4 的 `src/settings-trust.js`（Apache-2.0，见 NOTICE）；
 * 认证口径按 0.2.5 改成「内核放行即放行、不看 Referer」。
 *
 * @module src/settings-trust.js
 */

/** 同机调用方可能合法使用的地址。IPv6 的 `URL.hostname` 带方括号。 */
const LOOPBACK_NAMES = new Set(['127.0.0.1', '[::1]', '::1', 'localhost']);

/** 把 Host / Origin / Referer 拆成 `{scheme, hostname, port}`，端口按协议补默认值。 */
function authority(value, fallbackScheme) {
  if (typeof value !== 'string' || value.trim() === '') return null;
  let url;
  try {
    url = new URL(value.includes('://') ? value.trim() : `${fallbackScheme ?? 'http'}://${value.trim()}`);
  } catch {
    return null;
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
  const port = url.port === '' ? (url.protocol === 'https:' ? '443' : '80') : url.port;
  return { scheme: url.protocol.replace(':', ''), hostname: url.hostname.toLowerCase(), port };
}

/**
 * 复刻内核的 `isTrustedApiRequest`。
 *
 * 返回拒绝原因，或 `undefined` 表示放行。原因串只用固定文案，不回显调用方输入 ——
 * 免得把一个可控字符串原样送回去。
 */
function structuralReason(req) {
  const headers = req?.headers ?? {};
  const host = authority(headers.host, 'http');
  if (host === null || !LOOPBACK_NAMES.has(host.hostname)) return 'host-not-loopback';
  if (String(headers['sec-fetch-site'] ?? '').toLowerCase() === 'cross-site') return 'cross-site';

  // 对齐内核 `isTrustedApiRequest`：只认 Host / `sec-fetch-site` / Origin，**不看 Referer**。
  // 桌面版把页面从 `dsh-app://app` 转发到 loopback 时会留下一个 Referer，那不是跨站证据；
  // 上游 0.2.5 修的正是这条（复刻判据把 Referer + Sec-Fetch-Site 当成跨站，桌面版每个合法请求都被 403）。
  const raw = headers.origin;
  if (typeof raw !== 'string' || raw.trim() === '') return undefined;
  const origin = authority(raw.trim());
  if (origin === null) return 'origin-invalid';
  if (origin.scheme !== host.scheme || origin.hostname !== host.hostname || origin.port !== host.port) {
    return 'origin-mismatch';
  }
  return undefined;
}

/** 当前请求走哪条栅栏：内核 `connection` 在就是 `peer`，否则是复刻 `legacy`。 */
export function trustPath(connection) {
  if (typeof connection?.admit === 'function') return 'peer';
  if (typeof connection?.requestRejection === 'function') return 'peer';
  return 'legacy';
}

/**
 * 判定并带上可观测信息。`rejectionFor` 只返回状态码；设置接口用它来记日志和
 * 在 `/status` 里报 `trust.path` —— 「走的是内核还是兜底栅栏」不该靠猜。
 *
 * @returns `{ status, reason, path }`：`status` 为 `undefined` 表示放行；
 * `reason` 是固定短串（`core-rejected` / `core-threw` / `host-not-loopback` /
 * `cross-site` / `origin-invalid` / `origin-mismatch`），不回显调用方输入。
 */
export function rejectionDetail(req, connection) {
  const path = trustPath(connection);
  if (path === 'peer') {
    const admit = connection.admit;
    if (typeof admit === 'function') {
      try {
        const admission = admit.call(connection, req);
        if (admission && typeof admission === 'object' && admission.rejection !== undefined) {
          return { status: admission.rejection, reason: 'core-rejected', path };
        }
        return { status: undefined, reason: null, path };
      } catch {
        return { status: 503, reason: 'core-threw', path };
      }
    }
    try {
      const status = connection.requestRejection.call(connection, req);
      return { status, reason: status === undefined ? null : 'core-rejected', path };
    } catch {
      return { status: 503, reason: 'core-threw', path };
    }
  }
  const reason = structuralReason(req);
  return { status: reason === undefined ? undefined : 403, reason: reason ?? null, path };
}

/**
 * 判定一个请求该不该放行（只回状态码，保留给调用方）。
 *
 * @param req - `node:http` 的 IncomingMessage。
 * @param connection - 组合里的 `connection` 服务；没有则走复刻栅栏。
 * @returns `undefined` 表示放行，否则是要回的 HTTP 状态码。
 */
export function rejectionFor(req, connection) {
  return rejectionDetail(req, connection).status;
}
