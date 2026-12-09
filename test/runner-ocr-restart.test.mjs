/**
 * runner-ocr-restart.test.mjs — 血条数字识别判死后的重起（GLM 复核指出的边界）。
 *
 * `ocr.js` 对「卡住但不退出」的 sidecar 只做判死 + kill；重起在 runner 这一层。
 * 这里全部用假件：假采集 + 假 OCR 探针 / sidecar 工厂（`ocrRetryMs` 调到毫秒级），
 * 不碰真 Python，也不开屏。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

process.env.DSH_HOME = mkdtempSync(join(tmpdir(), 'dsh-see-ocr-restart-'));

const { createRunner } = await import('../src/runner.js');

const REGION = { x: 0, y: 0, w: 10, h: 10 };

/** 假采集：只记参数，不喂帧。 */
function fakeCapture() {
  const calls = [];
  const spawn = (opts) => {
    let resolveDone;
    const done = new Promise((res) => { resolveDone = res; });
    const h = {
      opts,
      done,
      stop() { resolveDone({ frames: 0, ms: 0, code: null }); },
    };
    calls.push(h);
    return h;
  };
  return { calls, spawn };
}

/** 假 sidecar：`die()` 模拟卡死判死（reject 带 code）。 */
function fakeOcr(opts) {
  let rejectDone;
  const done = new Promise((_, rej) => { rejectDone = rej; });
  done.catch(() => {});       // 没人 await 的那一侧不许冒未处理 rejection
  return {
    opts,
    done,
    ready: true,
    stopped: false,
    recognize: async () => ({ text: '', cur: 1, max: 2, ms: 1 }),
    stop() { this.stopped = true; },
    die() {
      const e = new Error('ocr-hung：sidecar 连续 17 帧没回行（上限 16 条占位）');
      e.code = 'ocr-hung';
      rejectDone(e);
    },
  };
}

function mk() {
  const cap = fakeCapture();
  const instances = [];
  const logs = [];
  const runner = createRunner({
    bloodbar: { region: REGION },
    spawnCapture: cap.spawn,
    mode: 'vision',
    resolveOcrFn: () => ({ ok: true, python: 'fake-python' }),
    startOcrFn: (opts) => {
      const o = fakeOcr(opts);
      instances.push(o);
      opts.onReady?.();          // 真 sidecar 在 stderr 打 ocr ready 之后调它
      return o;
    },
    ocrRetryMs: 5,
    log: (m) => logs.push(String(m)),
  });
  return { runner, cap, instances, logs };
}

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

test('血条 OCR 判死：还在仅监听就按退避重起一次，日志说明是卡死', async () => {
  const { runner, instances, logs } = mk();
  await runner.listenOnly({ audio: false });
  assert.equal(instances.length, 1, '进仅监听时起一只 sidecar');
  assert.equal(typeof instances[0].opts.onStderr, 'function', '诊断用的 stderr 钩子仍传下去');

  instances[0].die();
  await wait(50);

  assert.equal(instances.length, 2, '判死之后要再起一只，而不是只剩比例');
  assert.equal(runner.status().bloodbar.ocr.ok, true, '新侧车在跑');
  assert.ok(logs.some((l) => /卡死/.test(l)), '日志要说明是卡死');
  runner.stop();
});

test('血条 OCR 反复判死：最多重起 3 次就停手（不无限重启）', async () => {
  const { runner, instances } = mk();
  await runner.listenOnly({ audio: false });

  for (let i = 0; i < 5; i += 1) {
    instances[i]?.die();
    await wait(40);
  }
  // 初始 1 只 + 3 次重起 = 4 只；第 4 只再死就不该再起第 5 只
  assert.equal(instances.length, 4);
  runner.stop();
});

test('收工时停采集：OCR 一起停掉，不再排重起', async () => {
  const { runner, instances } = mk();
  await runner.listenOnly({ audio: false });

  runner.stop();
  await wait(50);

  assert.equal(instances.length, 1, '收工之后不许再起 sidecar');
  assert.equal(instances[0].stopped, true, '收工要顺手停掉 sidecar');
});
