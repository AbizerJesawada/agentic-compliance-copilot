const { test, afterEach } = require('node:test');
const assert = require('node:assert/strict');
const { createServer } = require('node:http');
const api = require('../src/lib/api.ts');
const session = require('../src/lib/session.ts');
const originalFetch = global.fetch;
const originalWindow = global.window;
afterEach(() => { global.fetch = originalFetch; global.window = originalWindow; });

function browser() {
  const storage = new Map();
  const events = new EventTarget();
  const redirects = [];
  global.window = {
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    dispatchEvent: event => events.dispatchEvent(event),
    addEventListener: (...args) => events.addEventListener(...args),
    removeEventListener: (...args) => events.removeEventListener(...args),
    location: { pathname: '/agent', replace: path => redirects.push(path) },
  };
  return { storage, redirects };
}

test('display user rejects malformed, unexpected roles and oversized names', () => {
  const { storage } = browser();
  for (const value of ['null', '{', '[]', '{"username":5,"role":"admin"}', '{"username":"eve","role":"root"}']) {
    storage.set('cc_user', value);
    assert.equal(session.getStoredUser(), null);
  }
  assert.equal(session.validateUser({ username: 'x'.repeat(201), role: 'admin' }), null);
  assert.deepEqual(session.validateUser({ username: 'alice', role: 'reviewer', token: 'secret' }), { username: 'alice', role: 'reviewer' });
});

test('storage unavailable does not break cookie transport', async () => {
  global.window = { localStorage: { getItem() { throw Error('blocked'); }, removeItem() { throw Error('blocked'); } }, dispatchEvent() {} };
  assert.equal(session.getStoredUser(), null);
  session.setStoredUser(null);
  global.fetch = async (_, options) => { assert.equal(options.credentials, 'include'); return Response.json({ ok: true }); };
  await api.request('/documents');
});

test('login discards old and returned bearer, stores only validated display user, notifies subscribers', async () => {
  const { storage } = browser();
  storage.set('cc_token', 'legacy');
  let changes = 0;
  const unsubscribe = session.subscribeToUser(() => changes++);
  global.fetch = async (url, options) => {
    assert.equal(storage.has('cc_token'), false);
    assert.equal(options.credentials, 'include');
    assert.equal(options.headers.has('Authorization'), false);
    assert.equal(options.method, 'POST');
    assert.equal(JSON.parse(options.body).password, 'password');
    return Response.json({ token: 'never-store', user: { username: 'alice', role: 'analyst' } });
  };
  const result = await api.login('alice', 'password');
  assert.equal(result.token, undefined);
  assert.equal(storage.has('cc_token'), false);
  assert.deepEqual(session.getStoredUser(), { username: 'alice', role: 'analyst' });
  assert.equal(changes, 2);
  unsubscribe();
});

test('logout POST revokes cookie session even without local hints', async () => {
  const { storage } = browser();
  storage.set('cc_token', 'old');
  global.fetch = async (url, options) => {
    assert.ok(url.endsWith('/documents/auth/logout'));
    assert.equal(options.method, 'POST');
    assert.equal(options.credentials, 'include');
    return Response.json({ ok: true });
  };
  await api.logout();
  assert.equal(storage.size, 0);
});

test('failed logout clears stale local credentials but reports unconfirmed revocation', async () => {
  const { storage } = browser();
  storage.set('cc_token', 'old');
  global.fetch = async () => { throw Error('offline'); };
  await assert.rejects(api.logout(), /offline/);
  assert.equal(storage.size, 0);
});

test('me restores display state and abort prevents stale response publishing', async () => {
  browser();
  global.fetch = async () => Response.json({ user: { username: 'reviewer', role: 'reviewer' } });
  await api.restoreSession();
  assert.equal(session.getStoredUser().role, 'reviewer');
  const controller = new AbortController();
  global.fetch = async () => { controller.abort(); return Response.json({ user: { username: 'stale', role: 'admin' } }); };
  await api.restoreSession(controller.signal);
  assert.equal(session.getStoredUser().username, 'reviewer');
});

test('401 clears hints and redirects once needed; 403 does not erase session', async () => {
  const { redirects } = browser();
  session.setStoredUser({ username: 'alice', role: 'analyst' });
  global.fetch = async () => Response.json({ detail: 'Forbidden' }, { status: 403 });
  await assert.rejects(api.request('/documents'), /Forbidden/);
  assert.ok(session.getStoredUser());
  global.fetch = async () => Response.json({ detail: 'Expired' }, { status: 401 });
  await assert.rejects(api.request('/documents'), /Expired/);
  assert.equal(session.getStoredUser(), null);
  assert.deepEqual(redirects, ['/login']);
  redirects.length = 0;
  await assert.rejects(api.restoreSession(), /Expired/);
  assert.deepEqual(redirects, []);
});

test('custom headers merge, explicit bearer is stripped, 204 supported, safe error fallback', async () => {
  global.fetch = async (_, options) => {
    assert.equal(options.headers.get('X-Test'), 'yes');
    assert.equal(options.headers.get('Content-Type'), 'application/json');
    assert.equal(options.headers.has('Authorization'), false);
    return new Response(null, { status: 204 });
  };
  assert.equal(await api.request('/test', { headers: { 'X-Test': 'yes', Authorization: 'Bearer old' } }), undefined);
  global.fetch = async () => Response.json({ detail: [{ msg: 'invalid' }] }, { status: 422 });
  await assert.rejects(api.request('/test'), /Request to \/test failed/);
});

test('late restore and stale unauthorized responses cannot overwrite a newer login', async () => {
  browser();
  let resolve;
  global.fetch = () => new Promise(done => { resolve = done; });
  const pending = api.restoreSession();
  session.setStoredUser({ username: 'new-login', role: 'analyst' });
  resolve(Response.json({ user: { username: 'old-login', role: 'admin' } }));
  await pending;
  assert.equal(session.getStoredUser().username, 'new-login');
  const stale = api.apiFetch(api.API_BASE_URL + '/documents');
  session.setStoredUser({ username: 'newer-login', role: 'reviewer' });
  resolve(Response.json({ detail: 'Expired' }, { status: 401 }));
  await stale;
  assert.equal(session.getStoredUser().username, 'newer-login');
});

test('shared hook server snapshot never leaks client-only cached role into SSR', () => {
  const React = require('react');
  const { renderToString } = require('react-dom/server');
  const { useSessionUser } = require('../src/lib/use-session.ts');
  browser();
  session.setStoredUser({ username: 'cached', role: 'admin' });
  function Probe() { return React.createElement('span', null, useSessionUser()?.role ?? 'signed-out'); }
  assert.equal(renderToString(React.createElement(Probe)), '<span>signed-out</span>');
});

test('agent baseline comparison defaults off and caller cancellation is forwarded', async () => {
  const controller = new AbortController();
  global.fetch = async (_, options) => {
    assert.equal(JSON.parse(options.body).compare, false);
    assert.equal(options.signal.aborted, false);
    controller.abort();
    assert.equal(options.signal.aborted, true);
    return Response.json({ id: 'run' });
  };
  await api.investigate('question', undefined, 8, controller.signal);
});

test('real HTTP transport sends credentials configuration and aborts on caller cancellation and deadline', async () => {
  const server = createServer((req, res) => {
    if (req.url === '/ok') { res.setHeader('Content-Type', 'application/json'); res.end('{"ok":true}'); }
    // Other paths deliberately never respond, so real fetch must abort.
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const url = `http://127.0.0.1:${server.address().port}`;
  try {
    assert.equal((await api.apiFetch(url + '/ok')).status, 200);
    const controller = new AbortController();
    const pending = api.apiFetch(url + '/slow', { signal: controller.signal });
    controller.abort();
    await assert.rejects(pending, { name: 'AbortError' });
    await assert.rejects(api.apiFetch(url + '/slow', { timeoutMs: 20 }), { name: 'TimeoutError' });
  } finally { server.closeAllConnections(); await new Promise(resolve => server.close(resolve)); }
});
