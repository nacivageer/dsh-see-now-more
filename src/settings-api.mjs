/**
 * 设置页背后的两条接口（2026-12-06）。
 *
 *   GET  /api/see-now-more/status   当前值、默认值、路径、警告、窗口与依赖、档位
 *   POST /api/see-now-more/config   提交档位展开后的键（白名单四个，见 `writeTuning`）
 *
 * ## 为什么能写、写什么
 *
 * 2026-12-06 的第一步是「只读」：`see-now.json` 里大部分阈值是开发者调参面。
 * 同一天下午只放开两组能说成人话的档位（省图力度、闲置自动闭眼）；2026-12-07 加了
 * 第三组「窗口呈现方式」（`windowRender`），白名单四个键。
 *
 * `write-guard` 六问（本地配置文件这一档）：
 * 1. 改的是**用户自己的本地配置**，不是账号 / 第三方可见状态；
 * 2. 模型侧没有任何工具能调到这里 —— 只接受浏览器同源 POST（trust 栅栏），
 *    模型发不出 fetch；
 * 3. 失败不重试：写失败回 500 / rejected，不猜「应该成功了」；
 * 4. 范围 = `WRITABLE_KEYS` 那四个键，逐条枚举；
 * 5. 写后回读 `readTuning()` 的完整快照返回，不把「发出了」当「生效了」；
 * 6. 写前留 `see-now.json.bak`，备份失败就拒写。
 *
 * ## 路由挂在哪（2026-12-09 修）
 *
 * 原来两条路由直接注册在 `ctx.webServer` 上，外加一层自己复刻的信任栅栏。桌面版
 * 的页面来源是 `dsh-app://app/`，它的所有 `fetch` 都经 Electron 的 `protocol.handle`
 * 转发：转发器会**删掉** `origin` / `cookie` / `sec-fetch-site`、换成桌面私有凭据
 * 再打到 loopback。于是裸 webServer 路由收到的是一个「没有内核 Peer」的请求，
 * 复刻栅栏只能拒 —— 用户看到「请求不被信任」。
 *
 * 现在优先注册到 Connection 的**精确 Fetch 路由表**（`ctx.connection.fetch.register`）：
 * 桌面壳和 Web 载体都会把 `/api` 下的请求交给同一个共享 Fetch handler，来源检查和
 * 凭据验证由载体/内核做，路由只对 owner Peer 开放。没有 Connection 的老宿主退回原来
 * 的 webServer 路由 + 复刻栅栏（行为不变）。
 *
 * ## 为什么拒写也回 200
 *
 * 「值越界 / 警告变多」是业务上的拒绝，不是请求格式错误：前端拿到
 * `{ok:false, rejected:[…]}` 直接把原因显示出来，不用先判 HTTP 状态。
 *
 * @module src/settings-api.mjs
 */

import { existsSync } from 'node:fs';

import { rejectionDetail } from './settings-trust.js';
import {
  readTuning,
  writeTuning,
  TUNING_DEFAULTS,
  LISTEN_DEFAULTS,
  LIFT_DEFAULTS,
} from './tuning.js';
import { bundlesSnapshot, expandSelection } from './settings-bundles.mjs';

/** 与 `client.js` 里的 `STATUS_ROUTE` / `CONFIG_ROUTE` 必须一致。 */
export const ROUTE_PREFIX = '/api/see-now-more';

/** 状态接口的完整路径。 */
export const STATUS_PATH = `${ROUTE_PREFIX}/status`;

/** 写接口的完整路径。 */
export const CONFIG_PATH = `${ROUTE_PREFIX}/config`;

/** 面板提交的 JSON 不该有大请求体；给足富余但仍设上限。 */
const BODY_LIMIT = 32 << 10;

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

/** 造一个 JSON `Response`（Connection 精确路由用）。 */
function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      'content-type': 'application/json; charset=utf-8',
      'cache-control': 'no-store',
    },
  });
}

// ---------------------------------------------------------------- 共用逻辑

/**
 * 状态接口的返回体。legacy（Node 响应）和 Fetch 路由共用一份，避免两套字段漂移。
 * @param {{extras?: Function, trust: {path: string}}} o
 */
function statusPayload({ extras, trust }) {
  const tuning = readTuning();
  const extra = (() => {
    try {
      return extras?.() ?? {};
    } catch {
      // 取扩展信息失败也要把基础状态给出去
      return {};
    }
  })();
  const values = valuesOf(tuning);
  return {
    ok: true,
    version: extra.version ?? '',
    // `peer` = 内核/载体已做来源与凭据检查；`legacy` = 老宿主上我们复刻的栅栏。
    // 页面把它显示成「内核 / 兜底栅栏」——验收时一眼看出走的是哪条。
    trust,
    path: tuning.path,
    exists: existsSync(tuning.path),
    values,
    defaults: defaultsPayload(),
    warnings: tuning.warnings,
    window: extra.window ?? null,
    deps: extra.deps ?? null,
    // 档位：每组的当前档（对不上任何一档 = null）+ 可选项
    bundles: bundlesSnapshot(values),
  };
}

/**
 * 把页面提交的 `{selection}` 变成一次写盘结果。
 *
 * 页面提交的是**档位选择**（`{selection:{offload:'heavy', idle:'on'}}`），键名由 Host
 * 的 `expandSelection` 展开 —— 页面不碰 `imageTrigger` 这些名字，映射表只有一份
 * （`src/settings-bundles.mjs`）。
 *
 * @returns {{status:number, payload:object}}
 */
function configPayload(body) {
  const selection = body && typeof body === 'object' ? body.selection : undefined;
  if (selection === undefined) {
    return { status: 400, payload: { ok: false, rejected: ['缺少 selection'] } };
  }
  const patch = expandSelection(selection);
  if (!Object.keys(patch).length) {
    return { status: 400, payload: { ok: false, rejected: ['没有可写的档位'] } };
  }

  const result = writeTuning(patch);
  // 回包给的是**写完之后文件里的完整快照**（照上游）：前端拿它重建草稿时，
  // 只改 `idleCaptureMin` 不会让 `values.listen` 整段消失。
  let after = null;
  try {
    after = readTuning();
  } catch { /* 回读失败也要把写的结果报出去 */ }
  const values = after ? valuesOf(after) : result.values;
  return {
    status: 200,
    payload: {
      ok: result.ok,
      path: result.path,
      values,
      warnings: result.warnings,
      rejected: result.rejected,
      bundles: after ? bundlesSnapshot(values) : undefined,
      backup: result.backup ?? null,
    },
  };
}

// ---------------------------------------------------------------- 老宿主：Node 响应

function send(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
  });
  res.end(body);
}

async function readJson(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > BODY_LIMIT) throw new Error('请求体过大');
    chunks.push(chunk);
  }
  const text = Buffer.concat(chunks).toString('utf8').trim();
  if (text === '') return {};
  return JSON.parse(text);
}

/**
 * 造一个 Node 响应风格的处理函数（老宿主 / 没有 Connection 时的兜底）。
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

  async function handleStatus(res, trust) {
    send(res, 200, statusPayload({ extras, trust }));
  }

  async function handleConfig(req, res) {
    let body;
    try {
      body = await readJson(req);
    } catch (e) {
      send(res, 400, { ok: false, rejected: [`请求体不是合法 JSON：${e?.message ?? e}`] });
      return;
    }
    const { status, payload } = configPayload(body);
    if (status === 200) {
      log(payload.ok
        ? `see-now: 配置已写回 ${payload.path}（${Object.keys(payload.values ?? {}).join(', ')}）`
        : `see-now: 配置被拒 ${JSON.stringify(payload.rejected)}`);
    }
    send(res, status, payload);
  }

  return async function handle(req, res, connection) {
    // 第一件事永远是过信任栅栏：前缀比内核 `/api` 长，这些请求没经过内核准入。
    // 拒绝时记一行原因（固定短串，不回显请求头）—— 403 不能只回一句「不被信任」，
    // 否则验收时看不出是内核拒的、还是复刻栅栏拒的。
    const trust = rejectionDetail(req, connection);
    if (trust.status !== undefined) {
      log(`设置接口拒绝（${trust.path} / ${trust.reason ?? 'unknown'}）：${req.method} ${req.url}`);
      send(res, trust.status, { ok: false, error: '请求不被信任' });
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
    try {
      if (pathname === STATUS_PATH) {
        if (method !== 'GET' && method !== 'HEAD') {
          send(res, 405, { ok: false, error: '只支持 GET' });
          return;
        }
        await handleStatus(res, { path: trust.path });
        return;
      }
      if (pathname === CONFIG_PATH) {
        if (method !== 'POST') {
          send(res, 405, { ok: false, error: '只支持 POST' });
          return;
        }
        await handleConfig(req, res);
        return;
      }
      send(res, 404, { ok: false, error: `没有这条路由：${pathname}` });
    } catch (e) {
      // 兜底：任何未预料的异常都要变成一条结构化答复，而不是断掉的连接
      log(`设置接口异常：${e?.stack ?? e}`);
      send(res, 500, { ok: false, error: String(e?.message ?? e) });
    }
  };
}

// ---------------------------------------------------------------- 新宿主：Connection 精确路由

/**
 * 造两条 Fetch 处理函数。来源与凭据由载体（桌面壳 / Web 载体）完成，这里只管业务：
 * 精确路由只会把 owner Peer 放进来。
 */
export function createSettingsFetch({ logger, extras } = {}) {
  function log(line) {
    try { logger?.info?.(line); } catch { /* 同上 */ }
  }

  return {
    /** GET / HEAD：状态快照。HEAD 的正文由外层丢弃。 */
    async status(request) {
      const res = jsonResponse(statusPayload({ extras, trust: { path: 'peer' } }));
      if (request.method !== 'HEAD') return res;
      try { await res.body?.cancel(); } catch { /* 没有 body 就算了 */ }
      return new Response(null, { status: res.status, headers: res.headers });
    },

    /** POST：写档位。格式错误按老接口同样的形状回 400。 */
    async config(request) {
      let body;
      try {
        body = await request.json();
      } catch (e) {
        return jsonResponse({ ok: false, rejected: [`请求体不是合法 JSON：${e?.message ?? e}`] }, 400);
      }
      const { status, payload } = configPayload(body);
      if (status === 200) {
        log(payload.ok
          ? `see-now: 配置已写回 ${payload.path}（${Object.keys(payload.values ?? {}).join(', ')}）`
          : `see-now: 配置被拒 ${JSON.stringify(payload.rejected)}`);
      }
      return jsonResponse(payload, status);
    },
  };
}

// ---------------------------------------------------------------- 注册

/** 每次请求现取 `connection`：它同样晚挂载，缓存会缓存到 undefined。 */
function readConnection(scoped) {
  try {
    return scoped.get('connection');
  } catch {
    return undefined;
  }
}

/**
 * 把两类路由挂到 Connection 的精确 Fetch 路由表上（DSH 0.2.3+）。
 *
 * @returns {{ok:true, via:'connection'}|{ok:false, reason:string}}
 */
function registerOnConnection(ctx, { log, extras }) {
  const connection = readConnection(ctx);
  if (typeof connection?.fetch?.register !== 'function') return { ok: false, reason: 'no-connection' };
  try {
    const api = createSettingsFetch({ logger: ctx?.logger, extras });
    const register = () => {
      const disposers = [
        connection.fetch.register({
          path: STATUS_PATH,
          methods: ['GET', 'HEAD'],
          requestBody: 'buffered',
          fetch: (request) => api.status(request),
        }),
        connection.fetch.register({
          path: CONFIG_PATH,
          methods: ['POST'],
          requestBody: 'buffered',
          fetch: (request) => api.config(request),
        }),
      ];
      return () => {
        for (const dispose of disposers) {
          try { void dispose?.(); } catch { /* 已经没了 */ }
        }
      };
    };
    if (typeof ctx?.effect === 'function') ctx.effect(register, 'see-now-more: settings fetch routes');
    else register();
    log(`route ${STATUS_PATH} registered（connection）`);
    log(`route ${CONFIG_PATH} registered（connection）`);
    return { ok: true, via: 'connection' };
  } catch (e) {
    return { ok: false, reason: String(e?.message ?? e) };
  }
}

/**
 * 把两类路由挂到 Web 载体上（老宿主兜底；有才挂）。
 *
 * 和 `registerOpenWindowRoute` 同一个姿势：`webServer` 不写进模块级 `inject`，
 * 没有 Web 载体的宿主照样跑工具与窗口。
 *
 * @param {object} ctx 插件上下文
 * @param {{log?: (message: string) => void, extras?: Function}} [options]
 */
export function registerSettingsRoute(ctx, { log = () => {}, extras } = {}) {
  // 首选 Connection 的精确路由：桌面版页面来自 `dsh-app://app`，只有走共享 API
  // 通道才拿得到桌面私有凭据（裸 webServer 路由会被复刻栅栏拒成「请求不被信任」）。
  const viaConnection = registerOnConnection(ctx, { log, extras });
  if (viaConnection.ok) return;

  try {
    if (typeof ctx?.inject !== 'function') return;
    const handle = createSettingsApi({ logger: ctx?.logger, extras });
    ctx.inject(['webServer'], (scoped) => {
      for (const path of [STATUS_PATH, CONFIG_PATH]) {
        scoped.effect(() => scoped.webServer.register({
          kind: 'exact',
          path,
          handler: (request, response) => handle(request, response, readConnection(scoped)),
        }), `see-now-more: ${path}`);
        log(`route ${path} registered（webServer）`);
      }
    });
  } catch (e) {
    // 设置页是附加能力：挂不上只该少一页设置，不该影响看屏幕
    log(`设置页接口没挂上：${e?.message ?? e}`);
  }
}
