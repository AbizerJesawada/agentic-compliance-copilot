const { test, afterEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const api = require('../src/lib/assurance-api.ts');
const originalFetch = global.fetch;
afterEach(() => { global.fetch = originalFetch; });

test('assurance timestamps require explicit timezone and real calendar dates', () => {
  assert.equal(api.awareISO('2026-12-01T09:00:00+05:30'), '2026-12-01T03:30:00.000Z');
  for (const date of ['2026-12-01T09:00', '2026-02-30T00:00:00Z', 'tomorrow', '2026-12-01']) assert.throws(() => api.awareISO(date));
  assert.deepEqual(api.dateRange('2026-12-01', '2026-12-01'), { period_start: '2026-12-01', period_end: '2026-12-01' });
  for (const range of [['2026-12-02', '2026-12-01'], ['2026-02-30', '2026-03-01'], ['12/01/2026', '2026-12-01']]) assert.throws(() => api.dateRange(...range));
});

test('vendor payload is explicit allowlist and metric-specific, never carries secrets', () => {
  const fields = { vendor_name: 'Acme', title: 'Respond', scope: 'service', contract_document_id: 'doc-1', contract_quote: 'Respond in 4 hours', metric: 'response_hours', threshold_hours: 4, token: 'never', due_at: 'invalid' };
  const result = api.vendorPayload(fields);
  assert.equal(result.threshold_hours, 4);
  assert.equal('token' in result, false);
  assert.equal('due_at' in result, false);
  assert.throws(() => api.vendorPayload({ ...fields, threshold_hours: NaN }));
  assert.throws(() => api.vendorPayload({ ...fields, threshold_hours: -1 }));
  assert.throws(() => api.vendorPayload({ ...fields, metric: 'arbitrary' }));
  const delivery = api.vendorPayload({ ...fields, metric: 'delivery_date', due_at: '2026-12-01T00:00:00Z' });
  assert.equal('threshold_hours' in delivery, false);
});

test('review affordances reject self-approval for all roles and escape record path', () => {
  const record = { owner: 'alice' };
  assert.equal(api.canReview({ username: 'alice', role: 'admin' }, record), false);
  assert.equal(api.canReview({ username: 'bob', role: 'analyst' }, record), false);
  assert.equal(api.canReview({ username: 'bob', role: 'reviewer' }, record), true);
  assert.equal(api.canReview(null, record), false);
  assert.equal(api.recordPath('/exceptions', 'a/b?token=x'), '/exceptions/a%2Fb%3Ftoken%3Dx');
});

test('replay display keeps normalized day checks and never projects raw aggregate failures', () => {
  const source = { state: 'unknown', checks: [{ status: 'unknown' }], data_semantics: 'original_source_snapshot_not_day_verdict', data: { period_start: '2026-01-01', period_end: '2026-01-31', checks: [{ status: 'fail', explanation: 'Jan 30 failure' }], rows: [{ private: 'raw observation' }] } };
  const output = api.replayDisplayData({ as_of: '2026-01-02', source_states: [source] });
  assert.equal(output.source_states[0].state, 'unknown');
  assert.deepEqual(output.source_states[0].checks, [{ status: 'unknown' }]);
  assert.equal(JSON.stringify(output).includes('Jan 30 failure'), false);
  assert.equal(JSON.stringify(output).includes('raw observation'), false);
  assert.equal(output.source_states[0].original_source_period_not_day_verdict.period_end, '2026-01-31');
  assert.equal(source.data.checks[0].status, 'fail');
});

test('public access parses only the fragment payload, rejects absent and ambiguous values', () => {
  assert.deepEqual(api.fragmentCredentials('#id=room&token=a%2Bb'), { id: 'room', token: 'a+b' });
  assert.equal(api.fragmentCredentials(''), null);
  assert.equal(api.fragmentCredentials('#id=x&token='), null);
  assert.equal(api.fragmentCredentials('#id=x&id=y&token=secret'), null);
  assert.equal(api.fragmentCredentials('#id=x&token=a&token=b'), null);
});

test('public fetch has explicit bearer only in headers, no cookies/referrer/cache and forwards abort', async () => {
  const controller = new AbortController();
  global.fetch = async (url, options) => {
    assert.ok(url.endsWith('/auditor-room/public/room%2Fid'));
    assert.ok(!url.includes('secret'));
    assert.equal(options.headers.Authorization, 'Bearer secret');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.referrerPolicy, 'no-referrer');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.signal, controller.signal);
    return Response.json({ label: 'Manual redaction approved', items: [] });
  };
  assert.equal((await api.fetchPublicRoom('room/id', 'secret', controller.signal)).label, 'Manual redaction approved');
  global.fetch = async () => Response.json({ detail: 'secret server internals' }, { status: 404 });
  await assert.rejects(api.fetchPublicRoom('room', 'secret'), /unavailable, expired, or revoked/);
});

test('public route has no token persistence, query credential reader, HTML injection or clickable evidence', () => {
  const source = fs.readFileSync(require.resolve('../src/app/auditor-room/access/page.tsx'), 'utf8');
  for (const forbidden of ['localStorage', 'sessionStorage', 'dangerouslySetInnerHTML', 'location.search', 'console.', '<a ', 'apiFetch(']) assert.equal(source.includes(forbidden), false, forbidden);
  assert.ok(source.indexOf('history.replaceState') < source.indexOf('void fetchPublicRoom'));
});
