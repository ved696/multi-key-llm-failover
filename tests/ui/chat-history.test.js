// Chat storage and the New chat/history UI use the same browser localStorage.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../..');
const lib = fs.readFileSync(path.join(root, 'mkf/static/lib.js'), 'utf8');
const app = fs.readFileSync(path.join(root, 'mkf/static/app.js'), 'utf8');

function mount(storage) {
  const elements = new Map();
  const documentEvents = {};
  const windowEvents = {};
  const apiModels = [{ id: 'provider-model', providers: ['custom'], keyCount: 1, available: true, enabled: true }];
  const requests = [];
  function element(selector) {
    if (!elements.has(selector)) {
      const classes = new Set(['hidden']);
      elements.set(selector, {
        id: selector.slice(1), innerHTML: '', textContent: '', value: '', disabled: false,
        dataset: {}, style: {}, scrollTop: 0, scrollHeight: 0, clientHeight: 0,
        classList: {
          add: (name) => classes.add(name),
          remove: (name) => classes.delete(name),
          toggle: (name, force) => {
            const enable = force === undefined ? !classes.has(name) : force;
            if (enable) classes.add(name); else classes.delete(name);
            return enable;
          },
          contains: (name) => classes.has(name)
        },
        addEventListener() {}
      });
    }
    return elements.get(selector);
  }
  const document = {
    body: { innerHTML: '' },
    querySelector: element,
    getElementById: (id) => elements.get('#' + id) || null,
    querySelectorAll: () => [],
    addEventListener: (name, callback) => { documentEvents[name] = callback; }
  };
  const window = {
    addEventListener: (name, callback) => { windowEvents[name] = callback; }
  };
  const localStorage = {
    getItem: (key) => storage.has(key) ? storage.get(key) : null,
    setItem: (key, value) => storage.set(key, value)
  };
  const sandbox = {
    window, document, localStorage,
    fetch: async (url, options = {}) => {
      requests.push({ url, options });
      if (url === '/api/pool/env') return { ok: false };
      if (url === '/api/gateway/pool') return { ok: true, json: async () => ({ ok: true }) };
      if (url === '/api/models/access' && options.method === 'POST') {
        const change = JSON.parse(options.body);
        const item = apiModels.find((model) => model.id === change.model);
        item.enabled = change.enabled;
        return { ok: true, json: async () => ({ models: apiModels }) };
      }
      if (url === '/api/models/access') return { ok: true, json: async () => ({ models: apiModels }) };
      if (url === '/api/models/refresh') return { ok: true, json: async () => ({ models: apiModels, warnings: [] }) };
      return { json: async () => ({ native: true }) };
    },
    setInterval: () => 0,
    AbortController,
    console, Date, JSON, Math, setTimeout, clearTimeout
  };
  vm.runInNewContext(lib, sandbox, { filename: 'lib.js' });
  vm.runInNewContext(app, sandbox, { filename: 'app.js' });
  return { window, document, documentEvents, windowEvents, localStorage, element, requests };
}

function click(mounted, action, id) {
  const button = { dataset: { action, id, model: id } };
  mounted.documentEvents.click({ target: { closest: (selector) => selector === '[data-action]' ? button : null } });
}

test('New chat preserves earlier conversations across restart and allows reopening them', () => {
  const storage = new Map([['mkf.chat.v1', JSON.stringify([
    { id: 'old-user', role: 'user', content: 'Keep this conversation', createdAt: 10 },
    { id: 'old-assistant', role: 'assistant', content: 'Saved answer', createdAt: 11, meta: { label: 'Demo' } }
  ])]]);

  const first = mount(storage);
  const oldId = first.window.__mkf.state.activeChatId;
  assert.equal(first.window.__mkf.state.messages.length, 2, 'legacy single-chat storage is migrated');

  click(first, 'new-chat');
  const newId = first.window.__mkf.state.activeChatId;
  assert.notEqual(newId, oldId);
  assert.equal(first.window.__mkf.state.messages.length, 0);
  assert.equal(JSON.parse(storage.get('mkf.chats.v1')).conversations.length, 1, 'New chat does not clear the saved thread');

  first.window.__mkf.state.messages = [
    { id: 'new-user', role: 'user', content: 'A separate conversation', createdAt: 20 }
  ];
  first.windowEvents.beforeunload();
  const second = mount(storage);
  assert.equal(second.window.__mkf.state.conversations.length, 2, 'both threads remain after reopening the app');
  assert.equal(second.window.__mkf.state.messages[0].content, 'A separate conversation');

  click(second, 'open-history');
  assert.match(second.element('#history-list').innerHTML, /Keep this conversation/);
  click(second, 'select-chat', oldId);
  assert.equal(second.window.__mkf.state.activeChatId, oldId);
  assert.equal(second.window.__mkf.state.messages[0].content, 'Keep this conversation');
});

test('API models screen lets users block a model from the local gateway', async () => {
  const mounted = mount(new Map());
  mounted.window.__mkf.state.keys = [{ id: 'browser-key', source: 'browser', apiKey: 'local-test-key', model: 'provider-model' }];
  click(mounted, 'open-api-models');
  await new Promise(setImmediate);
  const synced = mounted.requests.find((request) => request.url === '/api/gateway/pool');
  assert.ok(synced, 'browser-added keys are synchronized to the loopback gateway');
  assert.equal(JSON.parse(synced.options.body).keys[0].apiKey, 'local-test-key');
  assert.match(mounted.element('#api-model-list').innerHTML, /provider-model/);
  assert.match(mounted.element('#api-model-list').innerHTML, />On<\/b>/);

  click(mounted, 'toggle-api-model', 'provider-model');
  await new Promise(setImmediate);
  assert.equal(mounted.window.__mkf.state.apiModels[0].enabled, false);
  assert.match(mounted.element('#api-model-list').innerHTML, /Blocked/);
  assert.ok(mounted.requests.some((request) => request.url === '/api/models/access' && request.options.method === 'POST'));
});
