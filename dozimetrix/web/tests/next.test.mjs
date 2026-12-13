// After signing in, the browser goes to ?next= only if it is a path on this server.
import test from 'node:test';
import assert from 'node:assert/strict';
import { safeNext } from '../assets/js/core/next.js';

test('a path on this server is kept', () => {
  assert.equal(safeNext('/studies?q=CT%20head'), '/studies?q=CT%20head');
  assert.equal(safeNext('/drl/local'), '/drl/local');
});

test('another host, a scheme or nothing goes to /', () => {
  for (const bad of ['//evil.example', '/\\evil.example', 'https://evil.example', 'javascript:alert(1)',
    'studies', '', null, undefined, '/\tx', '/login?next=/x', '/setup', `/${'a'.repeat(3000)}`]) {
    assert.equal(safeNext(bad), '/', String(bad));
  }
});
