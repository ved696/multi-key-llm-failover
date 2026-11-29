// Optional UI-helper tests. Run with:  node --test tests/ui/lib.test.js   (Node 18+, no dependencies)
const test = require('node:test');
const assert = require('node:assert');
require('../../mkf/static/lib.js');
const M = globalThis.MKF;

const pool = () => M.demoEntries();

test('moveEntry swaps neighbours and renumbers', () => {
  const p = pool();
  const moved = M.moveEntry(p, p[2].id, -1);
  assert.deepStrictEqual(M.orderedPool(moved).map((k) => k.id), [p[0].id, p[2].id, p[1].id, p[3].id]);
  assert.deepStrictEqual(moved.map((k) => k.priority).sort(), [1, 2, 3, 4]);
  assert.strictEqual(M.moveEntry(p, p[0].id, -1), p, 'moving the first key up is a no-op');
  const down = M.moveEntry(p, p[0].id, 1);
  assert.strictEqual(M.orderedPool(down)[1].id, p[0].id);
});

test('bulk parse, export without secrets, import disabled', () => {
  const { entries, errors } = M.parseBulk('groq, , gsk_abcdefgh1234, G1\n# c\ncustom, m, KEY123\nopenai');
  assert.strictEqual(entries.length, 1);
  assert.strictEqual(entries[0].model, 'llama-3.3-70b-versatile');
  assert.strictEqual(errors.length, 2);
  const json = M.exportPool(entries, true);
  assert(!json.includes('gsk_abcdefgh1234'));
  const back = M.importPool(json).entries[0];
  assert.strictEqual(back.enabled, false);
  assert.strictEqual(back.status, 'error');
  assert(M.exportPool(entries, false).includes('gsk_abcdefgh1234'));
});

test('cooldown expiry makes a key available again', () => {
  const k = Object.assign({}, pool()[0], { status: 'cooldown', cooldownUntil: 1000 });
  assert.strictEqual(M.isAvailable(k, 500), false);
  assert.strictEqual(M.isAvailable(k, 1500), true);
});

test('markdown escapes HTML and only links http(s)', () => {
  const html = M.renderMarkdown('<script>x</script> [a](javascript:alert(1)) [b](https://ok.dev)');
  assert(!html.includes('<script>'));
  assert(!html.includes('href="javascript'));
  assert(html.includes('href="https://ok.dev"'));
});
