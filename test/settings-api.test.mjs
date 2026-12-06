/**
 * 设置页的只读状态接口（2026-12-06）。
 *
 * 为什么测：
 * 1. 这条路由是「有 webServer 才挂」：没有 Web 载体的宿主必须安静跳过。
 * 2. **只读也要过信任栅栏** —— 前缀比内核 `/api` 长，不经过内核准入；
 *    不测的话，哪天副刊掉 `rejectionFor` 也没人发现（配置值里有会话 id 与窗口状态）。
 * 3. 页面依赖返回形状：`values` / `defaults` / `warnings` / `window` / `deps` 缺一项，
 *    前端就是空白或报错。
 *
 * `readTuning()` 走 `DSH_HOME`，所以每个用例用独立的临时目录，不碰真配置。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import {
  createSettingsApi,
  registerSettingsRoute,
  ROUTE_PREFIX,
  STATUS_PATH,
} from '../src/settings-api.mjs';

const ROOT = join(import.meta.dirname, '..');
const pkg = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'));

/** 收集路由的假上下文；`hasWeb:false` 模拟没有 Web 载体的宿主。 */
function fakeCtx({ hasWeb = true } = {}) {
  const routes = [];
  // `connection` 只在请求时才取，这里给它一个永远放行的空对象
  return {
    routes,
    inject(deps, cb) {
      if (!hasWeb) return;
      cb({
        webServer: {
          register(route) { routes.push(route); return () => {}; },
        },
        effect(fn) { fn(); },
        get: () => ({}),
      });
    },
    logger: { info() {} },
  };
}

function fakeResponse() {
  return {
    status: null,
    headers: null,
    body: '',
    writeHead(status, headers) { this.status = status; this.headers = headers; },
    end(body) { this.body = String(body ?? ''); },
  };
}

/** 假 request：默认一个来自 loopback 的 GET。 */
function fakeRequest({
  method = 'GET',
  url = STATUS_PATH,
  host = '127.0.0.1:52682',
  origin,
  referer,
  site,
} = {}) {
  const headers = { host };
  if (origin !== undefined) headers.origin = origin;
  if (referer !== undefined) headers.referer = referer;
  if (site !== undefined) headers['sec-fetch-site'] = site;
  return { method, url, headers };
}

/** 每个用例一个临时 DSH_HOME；有内容就写一份 see-now.json。 */
function withHome(raw, fn) {
  const dir = mkdtempSync(join(tmpdir(), 'see-now-settings-'));
  const old = process.env.DSH_HOME;
  process.env.DSH_HOME = dir;
  try {
    if (raw !== undefined) writeFileSync(join(dir, 'see-now.json'), JSON.stringify(raw), 'utf8');
    return fn(dir);
  } finally {
    if (old === undefined) delete process.env.DSH_HOME;
    else process.env.DSH_HOME = old;
    rmSync(dir, { recursive: true, force: true });
  }
}

const EXTRAS = () => ({
  version: pkg.version,
  window: { alive: true, hidden: false, pid: 4242 },
  deps: {
    ffmpeg: { ok: true, path: 'C:/ffmpeg.exe', source: 'bundled' },
    python: { ok: false, path: '' },
    asr: { ok: true },
  },
});

function call(handle, req = fakeRequest(), connection = {}) {
  const res = fakeResponse();
  const out = handle(req, res, connection);
  return { res, out };
}

test('挂路由：有 webServer 时注册 status 一条；没有时安静跳过', () => {
  const ctx = fakeCtx();
  registerSettingsRoute(ctx, { log: () => {}, extras: EXTRAS });
  assert.equal(ctx.routes.length, 1);
  assert.equal(ctx.routes[0].kind, 'exact');
  assert.equal(ctx.routes[0].path, STATUS_PATH);
  assert.equal(STATUS_PATH, `${ROUTE_PREFIX}/status`);

  const bare = fakeCtx({ hasWeb: false });
  assert.doesNotThrow(() => registerSettingsRoute(bare, { log: () => {} }));
  assert.equal(bare.routes.length, 0);
});

test('GET status：返回规范化值、默认值与警告', () => {
  withHome({ maxAutonomousWakes: 24, defaultPace: 'calm', unknownKey: 1 }, () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const { res } = call(handle);
    assert.equal(res.status, 200);
    const body = JSON.parse(res.body);
    assert.equal(body.ok, true);
    assert.equal(body.version, pkg.version);
    assert.match(body.path, /see-now\.json$/);
    assert.equal(body.exists, true);
    // 用户写的值
    assert.equal(body.values.maxAutonomousWakes, 24);
    assert.equal(body.values.defaultPace, 'calm');
    // 派生值也在
    assert.equal(body.values.idleStopMs, body.values.idleStopMin * 60_000);
    // 默认值
    assert.equal(body.defaults.maxAutonomousWakes, 8);
    assert.equal(body.defaults.listen.silence, 0.35);
    // 没写过的键退回默认，且 unknownKey 不出现（不是白名单，只是不在 readTuning 里）
    assert.equal(body.values.imageTrigger, 300);
    assert.equal('unknownKey' in body.values, false);
    // 扩展信息原样带回
    assert.deepEqual(body.window, EXTRAS().window);
    assert.equal(body.deps.ffmpeg.ok, true);
  });
});

test('GET status：文件不存在时 exists=false，值全是默认', () => {
  withHome(undefined, () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const { res } = call(handle);
    const body = JSON.parse(res.body);
    assert.equal(body.ok, true);
    assert.equal(body.exists, false);
    assert.equal(body.values.enabled, true);
    assert.deepEqual(body.warnings, []);
  });
});

test('非法值产生 warning，原样带给页面（不阻塞读取）', () => {
  withHome({ maxAutonomousWakes: 'lots' }, () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const body = JSON.parse(call(handle).res.body);
    assert.equal(body.ok, true);
    assert.equal(body.values.maxAutonomousWakes, 8);
    assert.ok(body.warnings.some((w) => w.includes('maxAutonomousWakes')));
  });
});

test('只支持 GET：POST 回 405，未知路径回 404', () => {
  withHome(undefined, () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const post = call(handle, fakeRequest({ method: 'POST' }));
    assert.equal(post.res.status, 405);
    assert.equal(JSON.parse(post.res.body).ok, false);

    const missing = call(handle, fakeRequest({ url: `${ROUTE_PREFIX}/config` }));
    assert.equal(missing.res.status, 404);
  });
});

test('信任栅栏：非 loopback Host、跨站、异源 Origin 都拒', () => {
  withHome(undefined, () => {
    const handle = createSettingsApi({ extras: EXTRAS });

    const evilHost = call(handle, fakeRequest({ host: 'evil.example' }));
    assert.equal(evilHost.res.status, 403);

    const crossSite = call(handle, fakeRequest({ site: 'cross-site' }));
    assert.equal(crossSite.res.status, 403);

    const badOrigin = call(handle, fakeRequest({ origin: 'http://evil.example' }));
    assert.equal(badOrigin.res.status, 403);

    // 同源 Origin 放行
    const same = call(handle, fakeRequest({ origin: 'http://127.0.0.1:52682' }));
    assert.equal(same.res.status, 200);
  });
});

test('extras 抛错不影响 status：200，窗口与依赖为 null', () => {
  withHome(undefined, () => {
    const handle = createSettingsApi({
      extras: () => { throw new Error('boom'); },
      logger: { info() {} },
    });
    const { res } = call(handle);
    assert.equal(res.status, 200);
    const body = JSON.parse(res.body);
    assert.equal(body.ok, true);
    assert.equal(body.window, null);
    assert.equal(body.deps, null);
  });
});
