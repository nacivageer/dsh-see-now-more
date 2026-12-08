/**
 * 设置页的两条接口（2026-12-06）。
 *
 * 为什么测：
 * 1. 路由是「有 webServer 才挂」：没有 Web 载体的宿主必须安静跳过。
 * 2. **只读与只写都要过信任栅栏** —— 前缀比内核 `/api` 长，不经过内核准入。
 * 3. 页面依赖返回形状：`values` / `defaults` / `warnings` / `window` / `deps` / `bundles`
 *    缺一项，前端就是空白或报错。
 * 4. `/config` 收的是**档位选择**，键名由 Host 展开 —— 页面不能直接提交任意键。
 *
 * `readTuning()` / `writeTuning()` 走 `DSH_HOME`，所以每个用例用独立的临时目录。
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
  CONFIG_PATH,
} from '../src/settings-api.mjs';

const ROOT = join(import.meta.dirname, '..');
const pkg = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'));

/** 有 Connection 的假上下文：精确 Fetch 路由收到 `routes` 里。 */
function fakeConnectionCtx() {
  const routes = [];
  return {
    routes,
    get(key) {
      if (key !== 'connection') return undefined;
      return {
        fetch: {
          register(route) {
            routes.push(route);
            return async () => {};
          },
        },
      };
    },
    effect(fn) {
      fn();
    },
    logger: { info() {} },
  };
}

test('有 Connection 时注册到精确 Fetch 路由（桌面版走这条，不再走 webServer）', async () => {
  await withHome({}, async () => {
    const ctx = fakeConnectionCtx();
    registerSettingsRoute(ctx, { log: () => {}, extras: EXTRAS });
    assert.deepEqual(ctx.routes.map((r) => r.path).sort(), [CONFIG_PATH, STATUS_PATH].sort());

    const status = ctx.routes.find((r) => r.path === STATUS_PATH);
    assert.deepEqual(status.methods, ['GET', 'HEAD']);
    assert.equal(status.requestBody, 'buffered');
    const res = await status.fetch(new Request(`http://127.0.0.1${STATUS_PATH}`));
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.equal(body.ok, true);
    // 载体已经做过来源与凭据检查；页面显示成「内核」
    assert.equal(body.trust.path, 'peer');
    assert.equal(body.values.enabled, true);

    const head = await status.fetch(new Request(`http://127.0.0.1${STATUS_PATH}`, { method: 'HEAD' }));
    assert.equal(head.status, 200);
    assert.equal(head.body, null);
  });
});

test('有 Connection 时：config 走同一条展开与写盘，坏 JSON 回 400', async () => {
  await withHome({ imageTrigger: 300, imageKeep: 100 }, async (dir) => {
    const ctx = fakeConnectionCtx();
    registerSettingsRoute(ctx, { log: () => {}, extras: EXTRAS });
    const config = ctx.routes.find((r) => r.path === CONFIG_PATH);
    assert.deepEqual(config.methods, ['POST']);

    const res = await config.fetch(new Request(`http://127.0.0.1${CONFIG_PATH}`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ selection: { offload: 'heavy' } }),
    }));
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.equal(body.ok, true);
    assert.equal(body.values.imageTrigger, 150);
    assert.equal(JSON.parse(readFileSync(join(dir, 'see-now.json'), 'utf8')).imageTrigger, 150);

    const bad = await config.fetch(new Request(`http://127.0.0.1${CONFIG_PATH}`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: '{oops',
    }));
    assert.equal(bad.status, 400);
    assert.match((await bad.json()).rejected[0], /不是合法 JSON/);
  });
});

/** 收集路由的假上下文；`hasWeb:false` 模拟没有 Web 载体的宿主。 */
function fakeCtx({ hasWeb = true } = {}) {
  const routes = [];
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

/** 假 request：默认一个来自 loopback 的 GET；`body` 给 POST 用。 */
function fakeRequest({
  method = 'GET',
  url = STATUS_PATH,
  host = '127.0.0.1:52682',
  origin,
  referer,
  site,
  body,
} = {}) {
  const headers = { host };
  if (origin !== undefined) headers.origin = origin;
  if (referer !== undefined) headers.referer = referer;
  if (site !== undefined) headers['sec-fetch-site'] = site;
  const buf = body === undefined ? null : Buffer.from(typeof body === 'string' ? body : JSON.stringify(body));
  return {
    method,
    url,
    headers,
    async *[Symbol.asyncIterator]() {
      if (buf) yield buf;
    },
  };
}

/** 每个用例一个临时 DSH_HOME；有内容就写一份 see-now.json。 */
async function withHome(raw, fn) {
  const dir = mkdtempSync(join(tmpdir(), 'see-now-settings-'));
  const old = process.env.DSH_HOME;
  process.env.DSH_HOME = dir;
  try {
    if (raw !== undefined) writeFileSync(join(dir, 'see-now.json'), JSON.stringify(raw), 'utf8');
    return await fn(dir);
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

async function call(handle, req = fakeRequest(), connection = {}) {
  const res = fakeResponse();
  await handle(req, res, connection);
  return res;
}

test('挂路由：status 与 config 各一条；没有 webServer 时安静跳过', () => {
  const ctx = fakeCtx();
  registerSettingsRoute(ctx, { log: () => {}, extras: EXTRAS });
  assert.deepEqual(ctx.routes.map((r) => r.path).sort(), [CONFIG_PATH, STATUS_PATH].sort());
  assert.equal(STATUS_PATH, `${ROUTE_PREFIX}/status`);
  assert.equal(CONFIG_PATH, `${ROUTE_PREFIX}/config`);

  const bare = fakeCtx({ hasWeb: false });
  assert.doesNotThrow(() => registerSettingsRoute(bare, { log: () => {} }));
  assert.equal(bare.routes.length, 0);
});

test('GET status：规范化值、默认值、警告、档位快照', async () => {
  await withHome({ maxAutonomousWakes: 24, imageTrigger: 300, imageKeep: 100 }, async () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const res = await call(handle);
    assert.equal(res.status, 200);
    const body = JSON.parse(res.body);
    assert.equal(body.ok, true);
    assert.equal(body.version, pkg.version);
    assert.match(body.path, /see-now\.json$/);
    assert.equal(body.exists, true);
    // 没有 connection 时走复刻栅栏；页面把 legacy 显示成「兜底栅栏」
    assert.equal(body.trust.path, 'legacy');
    assert.equal(body.values.maxAutonomousWakes, 24);
    assert.equal(body.values.idleStopMs, body.values.idleStopMin * 60_000);
    assert.equal(body.defaults.maxAutonomousWakes, 8);
    assert.equal(body.defaults.listen.silence, 0.35);
    assert.deepEqual(body.window, EXTRAS().window);
    assert.equal(body.deps.ffmpeg.ok, true);

    // 档位快照：current 落在 light，选项列表齐全
    const offload = body.bundles.find((b) => b.id === 'offload');
    assert.equal(offload.value, 'light');
    assert.deepEqual(offload.options.map((o) => o.value), ['off', 'light', 'heavy']);
    const idle = body.bundles.find((b) => b.id === 'idle');
    assert.equal(idle.value, 'on', '默认 idleCaptureMin=5 应落在「开」');
  });
});

test('GET status：文件不存在时 exists=false，值全是默认', async () => {
  await withHome(undefined, async () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const body = JSON.parse((await call(handle)).body);
    assert.equal(body.ok, true);
    assert.equal(body.exists, false);
    assert.equal(body.values.enabled, true);
    assert.deepEqual(body.warnings, []);
  });
});

test('非法值产生 warning，原样带给页面（不阻塞读取）', async () => {
  await withHome({ maxAutonomousWakes: 'lots' }, async () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const body = JSON.parse((await call(handle)).body);
    assert.equal(body.ok, true);
    assert.equal(body.values.maxAutonomousWakes, 8);
    assert.ok(body.warnings.some((w) => w.includes('maxAutonomousWakes')));
  });
});

test('方法限制：status 只 GET、config 只 POST，未知路径 404', async () => {
  await withHome(undefined, async () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    assert.equal((await call(handle, fakeRequest({ method: 'POST' }))).status, 405);
    assert.equal((await call(handle, fakeRequest({ method: 'GET', url: CONFIG_PATH }))).status, 405);
    assert.equal((await call(handle, fakeRequest({ url: `${ROUTE_PREFIX}/nope` }))).status, 404);
  });
});

test('信任栅栏：非 loopback Host、跨站、异源 Origin 都拒（两条路由都过）', async () => {
  await withHome(undefined, async () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const cases = [
      fakeRequest({ host: 'evil.example' }),
      fakeRequest({ site: 'cross-site' }),
      fakeRequest({ origin: 'http://evil.example' }),
      fakeRequest({ method: 'POST', url: CONFIG_PATH, host: 'evil.example', body: { selection: { idle: 'off' } } }),
    ];
    for (const req of cases) {
      assert.equal((await call(handle, req)).status, 403, JSON.stringify(req.headers));
    }
    assert.equal((await call(handle, fakeRequest({ origin: 'http://127.0.0.1:52682' }))).status, 200);
  });
});

test('信任栅栏：桌面转发不被 Referer 误杀（内核放行即放行）', async () => {
  await withHome(undefined, async () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const desktop = fakeRequest({ referer: 'dsh-app://app/', site: 'same-origin' });

    // 没有 connection（老宿主）：结构栅栏不看 Referer，桌面转发放行
    const legacy = await call(handle, desktop);
    assert.equal(legacy.status, 200);
    assert.equal(JSON.parse(legacy.body).trust.path, 'legacy');

    // 内核放行（{peer}）：直接放行，不再叠加结构栅栏
    const peer = await call(handle, desktop, { admit: () => ({ peer: { id: 'p1' } }) });
    assert.equal(peer.status, 200);
    assert.equal(JSON.parse(peer.body).trust.path, 'peer');

    // 内核拒绝：按内核状态码
    assert.equal((await call(handle, desktop, { admit: () => ({ rejection: 403 }) })).status, 403);

    // 内核抛错：503，不放行
    assert.equal((await call(handle, desktop, { admit: () => { throw new Error('boom'); } })).status, 503);

    // 旧版 API `requestRejection`：直接返回状态码
    assert.equal((await call(handle, desktop, { requestRejection: () => undefined })).status, 200);
    assert.equal((await call(handle, desktop, { requestRejection: () => 403 })).status, 403);
  });
});

test('信任栅栏：拒绝时日志带原因', async () => {
  await withHome(undefined, async () => {
    const lines = [];
    const handle = createSettingsApi({
      extras: EXTRAS,
      logger: { info: (line) => lines.push(line) },
    });
    assert.equal((await call(handle, fakeRequest({ host: 'evil.example' }))).status, 403);
    assert.ok(
      lines.some((line) => line.includes('legacy / host-not-loopback')),
      lines.join('\n'),
    );
  });
});

test('extras 抛错不影响 status：200，窗口与依赖为 null', async () => {
  await withHome(undefined, async () => {
    const handle = createSettingsApi({
      extras: () => { throw new Error('boom'); },
      logger: { info() {} },
    });
    const body = JSON.parse((await call(handle)).body);
    assert.equal(body.ok, true);
    assert.equal(body.window, null);
    assert.equal(body.deps, null);
  });
});

test('POST config：改省图力度 → 落盘、回读、档位跟着变', async () => {
  await withHome({ imageTrigger: 300, imageKeep: 100, defaultPace: 'calm' }, async (dir) => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const res = await call(handle, fakeRequest({
      method: 'POST',
      url: CONFIG_PATH,
      body: { selection: { offload: 'heavy' } },
    }));
    assert.equal(res.status, 200);
    const body = JSON.parse(res.body);
    assert.equal(body.ok, true);
    assert.equal(body.values.imageTrigger, 150);
    assert.equal(body.values.imageKeep, 50);
    // 只写提交的组：别的键原样保留
    assert.equal(body.values.defaultPace, 'calm');
    // 档位跟着变
    assert.equal(body.bundles.find((b) => b.id === 'offload').value, 'heavy');
    // 真的落盘了
    const disk = JSON.parse(readFileSync(join(dir, 'see-now.json'), 'utf8'));
    assert.equal(disk.imageTrigger, 150);
    assert.equal(disk.imageKeep, 50);
    assert.equal(disk.defaultPace, 'calm');
  });
});

test('POST config：闲置自动闭眼 关 → idleCaptureMin=0', async () => {
  await withHome({ idleCaptureMin: 5 }, async () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const body = JSON.parse((await call(handle, fakeRequest({
      method: 'POST',
      url: CONFIG_PATH,
      body: { selection: { idle: 'off' } },
    }))).body);
    assert.equal(body.ok, true);
    assert.equal(body.values.idleCaptureMin, 0);
    assert.equal(body.bundles.find((b) => b.id === 'idle').value, 'off');
  });
});

test('POST config：缺少 selection / 空档位 → 400', async () => {
  await withHome(undefined, async () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const missing = await call(handle, fakeRequest({ method: 'POST', url: CONFIG_PATH, body: {} }));
    assert.equal(missing.status, 400);
    const empty = await call(handle, fakeRequest({
      method: 'POST',
      url: CONFIG_PATH,
      body: { selection: { nope: 'x' } },
    }));
    assert.equal(empty.status, 400);
  });
});

test('POST config：坏 JSON 回 400 而不是断连接', async () => {
  await withHome(undefined, async () => {
    const handle = createSettingsApi({ extras: EXTRAS });
    const res = await call(handle, fakeRequest({ method: 'POST', url: CONFIG_PATH, body: '{oops' }));
    assert.equal(res.status, 400);
    assert.match(JSON.parse(res.body).rejected[0], /不是合法 JSON/);
  });
});
