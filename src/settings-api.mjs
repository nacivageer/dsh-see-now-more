/**
 * 设置页背后的**只读**状态接口。
 *
 *   GET /api/see-now-more/status   当前生效的值、默认值、文件路径、校验警告、窗口与依赖
 *
 * ## 为什么只有一条、为什么只读
 *
 * 2026-12-06 改向（见 `docs/tasks/dsh-settings-page.md`）：`see-now.json` 里那些
 * 阈值 / 门槛是**开发者调参面**，不是给成品用户的设置。把它们做成数字框，等于把
 * 实现细节摊给用户，还凭空多出第二个写者。所以这一版只把状态读出来给页面看；
 * 写回（`writeTuning` / `POST /config`）不做。
 *
 * ## 为什么拒信也回 200 / 405 / 403
 *
 * 只读接口的失败只有三种：方法不对（405）、来源不信任（403 / 503）、服务自己异常（500）。
 * 业务上没有「值被拒」这条路径 —— 没有写，就没有 rejected。
 *
 * ## trust 栅栏
 *
 * 前缀 `/api/see-now-more` 比内核的 `/api` 长，请求不经过内核准入。**只读也要过**：
 * 配置值里有会话 id、窗口状态、依赖路径，不该被任意网页读到。
 *
 * 上游同款实现在 `dsh-see-now` 0.2.4 的 `src/settings-api.mjs`（Apache-2.0，见 NOTICE），
 * 这里只保留 status 一条。
 *
 * @module src/settings-api.mjs
 */

import { existsSync } from 'node:fs';

import { rejectionFor } from './settings-trust.js';
import {
  readTuning,
  TUNING_DEFAULTS,
  LISTEN_DEFAULTS,
  LIFT_DEFAULTS,
} from './tuning.js';

/** 与 `client.js` 里的 `STATUS_ROUTE` 必须一致。 */
export const ROUTE_PREFIX = '/api/see-now-more';

/** 状态接口的完整路径。 */
export const STATUS_PATH = `${ROUTE_PREFIX}/status`;

/** 给前端的默认值。派生的 `idleStopMs` 也补上，省得前端自己乘 60000。 */
function defaultsPayload() {
  return {
    ...TUNING_DEFAULTS,
    idleStopMs: TUNING_DEFAULTS.idleStopMin * 60 * 1000,
    listen: { ...LISTEN_DEFAULTS },
    lift: { ...LIFT_DEFAULTS },
  };
}

/** 把 `readTuning()` 的结果拆成「值」与「警告」两半 —— 前端要分开用。 */
function valuesOf(tuning) {
  const { warnings, path, ...values } = tuning;
  return values;
}

function send(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
  });
  res.end(body);
}

/**
 * 造一个请求处理函数。
 *
 * @param {object} [options]
 * @param {{info?: Function}} [options.logger] 宿主 logger。
 * @param {() => {version?:string, window?:object, deps?:object}} [options.extras]
 *   由 `src/index.js` 提供：版本、窗口状态、依赖探测（它们都要活着的闭包，这里拿不到）。
 */
export function createSettingsApi({ logger, extras } = {}) {
  function log(line) {
    try {
      logger?.info?.(line);
    } catch {
      /* 记日志失败不该影响接口 */
    }
  }

  return function handle(req, res, connection) {
    // 第一件事永远是过信任栅栏：前缀比内核 `/api` 长，这些请求没经过内核准入。
    const rejection = rejectionFor(req, connection);
    if (rejection !== undefined) {
      send(res, rejection, { ok: false, error: '请求不被信任' });
      return;
    }

    let pathname;
    try {
      pathname = new URL(req.url ?? '/', 'http://localhost').pathname;
    } catch {
      send(res, 400, { ok: false, error: '请求路径无法解析' });
      return;
    }

    const method = String(req.method ?? 'GET').toUpperCase();
    if (pathname !== STATUS_PATH) {
      send(res, 404, { ok: false, error: `没有这条路由：${pathname}` });
      return;
    }
    if (method !== 'GET' && method !== 'HEAD') {
      send(res, 405, { ok: false, error: '只支持 GET' });
      return;
    }

    try {
      const tuning = readTuning();
      const extra = (() => {
        try {
          return extras?.() ?? {};
        } catch (e) {
          log(`状态接口取扩展信息失败：${e?.message ?? e}`);
          return {};
        }
      })();
      send(res, 200, {
        ok: true,
        version: extra.version ?? '',
        path: tuning.path,
        exists: existsSync(tuning.path),
        values: valuesOf(tuning),
        defaults: defaultsPayload(),
        warnings: tuning.warnings,
        window: extra.window ?? null,
        deps: extra.deps ?? null,
      });
    } catch (e) {
      // 兜底：任何未预料的异常都要变成一条结构化答复，而不是断掉的连接
      log(`状态接口异常：${e?.stack ?? e}`);
      send(res, 500, { ok: false, error: String(e?.message ?? e) });
    }
  };
}

/** 每次请求现取 `connection`：它同样晚挂载，缓存会缓存到 undefined。 */
function readConnection(scoped) {
  try {
    return scoped.get('connection');
  } catch {
    return undefined;
  }
}

/**
 * 把只读状态路由挂到 Web 载体上（有才挂）。
 *
 * 和 `registerOpenWindowRoute` 同一个姿势：`webServer` 不写进模块级 `inject`，
 * 没有 Web 载体的宿主照样跑工具与窗口。
 *
 * @param {object} ctx 插件上下文
 * @param {{log?: (message: string) => void, extras?: Function}} [options]
 */
export function registerSettingsRoute(ctx, { log = () => {}, extras } = {}) {
  try {
    if (typeof ctx?.inject !== 'function') return;
    const handle = createSettingsApi({ logger: ctx?.logger, extras });
    ctx.inject(['webServer'], (scoped) => {
      scoped.effect(() => scoped.webServer.register({
        kind: 'exact',
        path: STATUS_PATH,
        handler: (request, response) => handle(request, response, readConnection(scoped)),
      }), `see-now-more: GET ${STATUS_PATH}`);
      log(`route ${STATUS_PATH} registered`);
    });
  } catch (e) {
    // 状态页是附加能力：挂不上只该少一页设置，不该影响看屏幕
    log(`状态页接口没挂上：${e?.message ?? e}`);
  }
}
