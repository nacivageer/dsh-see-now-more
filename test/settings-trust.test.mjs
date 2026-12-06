/**
 * `src/settings-trust.js` 的判定与可观测信息。
 *
 * 为什么单独测：
 * 1. `rejectionDetail` 是「走哪条栅栏」的唯一判据，`/status` 的 `trust.path` 和
 *    拒绝日志都从它来；判错一次，验收就会把「内核放行」看成「兜底」。
 * 2. 桌面转发的形状（`Referer: dsh-app://app/` + `Sec-Fetch-Site`）必须放行 ——
 *    上游 0.2.5 修的就是这条。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { rejectionDetail, trustPath } from '../src/settings-trust.js';

function req({ host = '127.0.0.1:52682', origin, referer, site } = {}) {
  const headers = { host };
  if (origin !== undefined) headers.origin = origin;
  if (referer !== undefined) headers.referer = referer;
  if (site !== undefined) headers['sec-fetch-site'] = site;
  return { headers };
}

test('trustPath：有 connection 就是 peer，没有就是 legacy', () => {
  assert.equal(trustPath(undefined), 'legacy');
  assert.equal(trustPath({}), 'legacy');
  assert.equal(trustPath({ admit() {} }), 'peer');
  assert.equal(trustPath({ requestRejection() {} }), 'peer');
});

test('legacy 栅栏：不看 Referer，Host / cross-site / Origin 仍拒', () => {
  assert.deepEqual(
    rejectionDetail(req({ referer: 'dsh-app://app/', site: 'same-origin' })),
    { status: undefined, reason: null, path: 'legacy' },
  );
  assert.equal(rejectionDetail(req({ host: 'evil.example' })).reason, 'host-not-loopback');
  assert.equal(rejectionDetail(req({ site: 'cross-site' })).reason, 'cross-site');
  assert.equal(rejectionDetail(req({ origin: 'http://evil.example' })).reason, 'origin-mismatch');
  assert.equal(rejectionDetail(req({ origin: 'dsh-app://app' })).reason, 'origin-invalid');
});

test('peer：admit 放行即放行，拒绝照抄，抛错 503', () => {
  const r = req({ referer: 'dsh-app://app/', site: 'same-origin' });
  assert.deepEqual(
    rejectionDetail(r, { admit: () => ({ peer: { id: 'p' } }) }),
    { status: undefined, reason: null, path: 'peer' },
  );
  assert.equal(rejectionDetail(r, { admit: () => ({ rejection: 403 }) }).reason, 'core-rejected');
  assert.equal(rejectionDetail(r, { admit: () => { throw new Error('boom'); } }).status, 503);
  assert.equal(rejectionDetail(r, { admit: () => { throw new Error('boom'); } }).reason, 'core-threw');
  assert.equal(rejectionDetail(r, { requestRejection: () => 403 }).reason, 'core-rejected');
  assert.equal(rejectionDetail(r, { requestRejection: () => undefined }).status, undefined);
});
