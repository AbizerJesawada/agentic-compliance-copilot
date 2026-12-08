const test = require('node:test');
const assert = require('node:assert/strict');
const { apiResourcePath } = require('../src/lib/api.ts');

test('session resource matching supports same-origin reverse-proxy API prefixes', () => {
  const base = 'https://localhost:8443/api';
  assert.equal(apiResourcePath(`${base}/documents/auth/me`, base), '/documents/auth/me');
  assert.equal(apiResourcePath(`${base}/documents/auth/login`, base), '/documents/auth/login');
  assert.equal(apiResourcePath(`${base}/health`, base), '/health');
  assert.equal(apiResourcePath(`${base}/ready?detail=1`, base), '/ready');
  assert.equal(apiResourcePath(base, base), '/');
  assert.equal(apiResourcePath('https://localhost:8443/apiculture', base), '/apiculture');
  assert.equal(apiResourcePath('https://other.invalid/api/documents/auth/me', base), '/api/documents/auth/me');
  assert.equal(apiResourcePath('http://127.0.0.1:8000/documents/auth/me', 'http://127.0.0.1:8000'), '/documents/auth/me');
});
