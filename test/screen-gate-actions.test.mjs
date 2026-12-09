/**
 * screen-gate-actions.test.mjs — P0-1：总开关关着时，三个「旁路抓屏」入口也要拒。
 *
 * 背景（2026-12-09 审计）：`watch` / `peek` / `start` / `region` 都在入口查了
 * `runner.enabled()`，但 `crop`（原生截块）、`bloodbar`（读数/取框）、`listen`
 * （仅监听会起留底）漏了。用户说「别看我屏幕」之后，这三条仍能抓屏、甚至落盘。
 *
 * 分两层测：
 * 1) runner 层：留底（listen 的那一路）在 `enabled:false` 时不起、不 spawn；
 * 2) 入口层：index.js 的三个分支必须**先查总开关、再抓屏**，用源码守卫
 *    （本仓库已有的做法，见 restart-lines / canned-lines 等用例）。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

process.env.DSH_HOME = mkdtempSync(join(tmpdir(), 'dsh-see-gate-actions-'));

const { createRunner } = await import('../src/runner.js');
const indexSrc = readFileSync(new URL('../src/index.js', import.meta.url), 'utf8');
const runnerSrc = readFileSync(new URL('../src/runner.js', import.meta.url), 'utf8');

test('runner：总开关关着时 listenOnly 不启留底、不 spawn', async () => {
  let spawns = 0;
  const runner = createRunner({
    enabled: false,
    lift: { enabled: true },
    spawnCapture: () => {
      spawns += 1;
      return { done: Promise.resolve({ frames: 0, ms: 0 }), stop() {} };
    },
    mode: 'vision',
    log: () => {},
  });

  const r = await runner.listenOnly({ audio: false });
  assert.equal(r.lift.ok, false, '留底不该起来');
  assert.equal(r.lift.reason, 'disabled');
  assert.equal(spawns, 0, '不该 spawn 任何采集');
  assert.equal(runner.status().lift.capturing, false);
});

test('index.js：crop / listen / bloodbar 都先查总开关，再抓屏', () => {
  /** 取某个分支起点到某个调用之间的源码，断言闸在调用之前。 */
  const gateBefore = (branchMarker, callMarker, label) => {
    const start = indexSrc.indexOf(branchMarker);
    assert.ok(start >= 0, `${label}：找不到分支 ${branchMarker}`);
    const call = indexSrc.indexOf(callMarker, start);
    assert.ok(call > start, `${label}：找不到调用 ${callMarker}`);
    const slice = indexSrc.slice(start, call);
    assert.ok(slice.includes('runner.enabled()'), `${label}：入口没有 runner.enabled()`);
    assert.ok(slice.includes('disabledByUser('), `${label}：拒绝没有走统一文案`);
  };

  gateBefore("if (action === 'crop') {", 'captureCrop(', 'crop');
  gateBefore("if (action === 'listen') {", 'runner.listenOnly(', 'listen');
  gateBefore("if (action === 'bloodbar') {", 'readBloodbarOnce(', 'bloodbar');

  // 留底自己也要有闸：listen 的 lift 由它起，别只靠入口。
  const liftAt = runnerSrc.indexOf('async function startLiftCapture');
  assert.ok(liftAt >= 0, '找不到 startLiftCapture');
  const liftHead = runnerSrc.slice(liftAt, liftAt + 600);
  assert.ok(liftHead.includes('!screenEnabled'), 'startLiftCapture 没有看总开关');
});
