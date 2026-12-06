/**
 * 设置页写回的三条底线（2026-12-06，`write-guard` 六问里的实现部分）。
 *
 * 1. **白名单**：只认 `WRITABLE_KEYS` 三个键，页面提交的档位由 Host 展开；
 * 2. **校验复用 readTuning**：合并后警告变多就整份拒，不写半份；
 * 3. **可撤销**：写前留 `.bak`；备份失败就拒写（没有退路的覆盖不做）。
 *
 * 另测档位定义本身：每个档的 patch 必须是 `readTuning` 认的合法值，否则页面会把
 * 用户送进「点了保存变自定义」的死循环。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { writeTuning, readTuning, tuningPath, WRITABLE_KEYS } from '../src/tuning.js';
import { BUNDLES, expandSelection, bundlesSnapshot } from '../src/settings-bundles.mjs';

const HOME = 'C:/fake-dsh-home';
/** 用 `tuningPath()` 算真实路径：Windows 上 `join` 给的是反斜杠，手写正斜杠会对不上。 */
const ENV = { DSH_HOME: HOME };
const PATH = tuningPath(ENV);
const BAK = `${PATH}.bak`;

/** 内存文件系统：readFile / writeFile / rename 都可注入。 */
function memFs(files = {}) {
  const store = { ...files };
  const missing = () => {
    const e = new Error('ENOENT: no such file');
    e.code = 'ENOENT';
    return e;
  };
  return {
    store,
    readFile(p) {
      if (!(p in store)) throw missing();
      return store[p];
    },
    writeFile(p, content) {
      store[p] = String(content);
    },
    rename(a, b) {
      if (!(a in store)) throw missing();
      store[b] = store[a];
      delete store[a];
    },
    mkdir() {},
  };
}

function write(patch, files, extra = {}) {
  const fs = memFs(files);
  const result = writeTuning(patch, {
    env: ENV,
    readFile: fs.readFile,
    writeFile: fs.writeFile,
    rename: fs.rename,
    mkdir: fs.mkdir,
    ...extra,
  });
  return { result, store: fs.store };
}

test('白名单：只认这四个键', () => {
  assert.deepEqual([...WRITABLE_KEYS].sort(),
    ['idleCaptureMin', 'imageKeep', 'imageTrigger', 'windowRender']);
  const { result, store } = write({ tierCurve: 'perceptual' }, {});
  assert.equal(result.ok, false);
  assert.match(result.rejected[0], /不能改/);
  assert.equal(PATH in store, false, '被拒时不许落盘');
});

test('allowed 临时放开 enabled（/seenowmore on|off 用），默认白名单仍拒', () => {
  const { result, store } = write(
    { enabled: false },
    { [PATH]: JSON.stringify({ enabled: true, maxAutonomousWakes: 24 }) },
    { allowed: [...WRITABLE_KEYS, 'enabled'] },
  );
  assert.equal(result.ok, true);
  assert.deepEqual(result.values, { enabled: false });
  assert.equal(JSON.parse(store[PATH]).enabled, false);
  assert.equal(JSON.parse(store[PATH]).maxAutonomousWakes, 24, '别的键要原样保留');

  const denied = write({ enabled: true }, { [PATH]: '{}' });
  assert.equal(denied.result.ok, false);
  assert.match(denied.result.rejected[0], /不能改/);
});

test('空 patch 拒写', () => {
  assert.equal(write({}, {}).result.ok, false);
});

test('未知键原样保留，只写提交的键', () => {
  const { result, store } = write(
    { idleCaptureMin: 0 },
    { [PATH]: JSON.stringify({ unknownKey: 1, maxAutonomousWakes: 24, idleCaptureMin: 5 }) },
  );
  assert.equal(result.ok, true);
  assert.deepEqual(result.values, { idleCaptureMin: 0 });
  const disk = JSON.parse(store[PATH]);
  assert.equal(disk.unknownKey, 1);
  assert.equal(disk.maxAutonomousWakes, 24);
  assert.equal(disk.idleCaptureMin, 0, '提交的值要落盘');
  assert.equal('imageTrigger' in disk, false, '没提交的键不该被凭空写进去');
});

test('越界值：readTuning 报警 → 整份拒，不落盘', () => {
  const { result, store } = write({ imageTrigger: 5000 }, {});
  assert.equal(result.ok, false);
  assert.ok(result.rejected.some((w) => w.includes('imageTrigger')));
  assert.equal(PATH in store, false);
});

test('组合约束：imageKeep >= imageTrigger 也拒', () => {
  const { result } = write({ imageTrigger: 10, imageKeep: 20 }, {});
  assert.equal(result.ok, false);
  assert.ok(result.rejected.some((w) => w.includes('imageKeep')));
});

test('写前留 .bak：内容是旧文件原文', () => {
  const before = JSON.stringify({ idleCaptureMin: 5, keep: 'me' });
  const { result, store } = write({ idleCaptureMin: 0 }, { [PATH]: before });
  assert.equal(result.ok, true);
  assert.equal(result.backup, BAK);
  assert.equal(store[BAK], before);
});

test('没有旧文件时不备份（新建）', () => {
  const { result, store } = write({ idleCaptureMin: 0 }, {});
  assert.equal(result.ok, true);
  assert.equal(result.backup, null);
  assert.equal(BAK in store, false);
});

test('备份失败 = 拒写（没有退路的覆盖不做）', () => {
  const fs = memFs({ [PATH]: JSON.stringify({ idleCaptureMin: 5 }) });
  const result = writeTuning({ idleCaptureMin: 0 }, {
    env: ENV,
    readFile: fs.readFile,
    writeFile(p, content) {
      if (p === BAK) throw new Error('disk full');
      fs.writeFile(p, content);
    },
    rename: fs.rename,
    mkdir: fs.mkdir,
  });
  assert.equal(result.ok, false);
  assert.match(result.rejected[0], /备份/);
  assert.equal(JSON.parse(fs.store[PATH]).idleCaptureMin, 5, '原文件不该被动过');
});

test('写失败：报原因，不把「不知道」写成成功', () => {
  const fs = memFs({ [PATH]: JSON.stringify({ idleCaptureMin: 5 }) });
  const result = writeTuning({ idleCaptureMin: 0 }, {
    env: ENV,
    readFile: fs.readFile,
    writeFile() { throw new Error('EACCES'); },
    rename: fs.rename,
    mkdir: fs.mkdir,
  });
  assert.equal(result.ok, false);
  assert.match(result.rejected[0], /失败/);
});

test('档位展开：只认认得的组与档', () => {
  assert.deepEqual(expandSelection({ offload: 'heavy' }), { imageTrigger: 150, imageKeep: 50 });
  assert.deepEqual(expandSelection({ idle: 'off' }), { idleCaptureMin: 0 });
  assert.deepEqual(expandSelection({ offload: 'light', idle: 'on' }), {
    imageTrigger: 300, imageKeep: 100, idleCaptureMin: 5,
  });
  assert.deepEqual(expandSelection({ render: 'parity' }), { windowRender: 'parity' });
  assert.deepEqual(expandSelection({ nope: 'x' }), {});
  assert.deepEqual(expandSelection(null), {});
});

test('每一档的 patch 都是 readTuning 认的合法值（否则保存完变自定义）', () => {
  for (const bundle of BUNDLES) {
    for (const option of bundle.options) {
      const t = readTuning({
        env: ENV,
        readFile: () => JSON.stringify(option.patch),
      });
      assert.deepEqual(t.warnings, [], `${bundle.id}/${option.value} 不合法：${t.warnings.join('；')}`);
    }
  }
});

test('反推：落在档上的组合对得上，其它是自定义', () => {
  const values = (patch) => readTuning({ env: ENV, readFile: () => JSON.stringify(patch) });
  assert.equal(bundlesSnapshot(values({ imageTrigger: 0 })).find((b) => b.id === 'offload').value, 'off');
  assert.equal(bundlesSnapshot(values({ imageTrigger: 300, imageKeep: 100 })).find((b) => b.id === 'offload').value, 'light');
  assert.equal(bundlesSnapshot(values({ imageTrigger: 150, imageKeep: 50 })).find((b) => b.id === 'offload').value, 'heavy');
  assert.equal(bundlesSnapshot(values({ imageTrigger: 300, imageKeep: 50 })).find((b) => b.id === 'offload').value, null);
  assert.equal(bundlesSnapshot(values({ idleCaptureMin: 5 })).find((b) => b.id === 'idle').value, 'on');
  assert.equal(bundlesSnapshot(values({ idleCaptureMin: 12 })).find((b) => b.id === 'idle').value, null);
});

test('窗口呈现方式：默认 Tk，可切 parity', () => {
  const render = BUNDLES.find((b) => b.id === 'render');
  assert.equal(render.label, '窗口呈现方式');
  assert.deepEqual(render.options.map((o) => o.label), ['Tk（默认）', 'parity']);
  const snap = (patch) => bundlesSnapshot(
    readTuning({ env: ENV, readFile: () => JSON.stringify(patch) }),
  ).find((b) => b.id === 'render').value;
  assert.equal(snap({}), 'tk');
  assert.equal(snap({ windowRender: 'parity' }), 'parity');
  assert.equal(snap({ windowRender: 'tk' }), 'tk');
});
