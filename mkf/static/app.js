/* UI controller: chat thread, streaming, failover banner and the key pool manager. */
(function () {
  'use strict';
  const M = window.MKF;
  const esc = M.esc;
  const POOL_KEY = 'mkf.pool.v1';
  const CHAT_KEY = 'mkf.chat.v1';
  const $ = (sel) => document.querySelector(sel);
  const raf = window.requestAnimationFrame ? window.requestAnimationFrame.bind(window) : (f) => setTimeout(f, 16);

  const state = {
    keys: [], cooldownSeconds: 60, messages: [], streaming: false, controller: null, streamMsg: null,
    drawer: false, mode: { t: 'list' }, testing: {}, results: {}, notes: [], now: Date.now()
  };

  const KIND_TEXT = {
    rate_limit: 'was rate-limited', quota: 'is out of quota', transient: 'had a temporary error', timeout: 'timed out',
    auth: 'rejected its API key', bad_request: 'rejected the request', unknown: 'failed'
  };

  /* ------------------------------------------------------------ persistence */
  function load(key, fallback) {
    try { const raw = localStorage.getItem(key); return raw ? JSON.parse(raw) : fallback; } catch (e) { return fallback; }
  }
  function save(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* storage blocked or full */ }
  }
  const savePool = () => save(POOL_KEY, { keys: state.keys, cooldownSeconds: state.cooldownSeconds });
  const saveChat = () => { if (!state.streaming) save(CHAT_KEY, state.messages); };

  function setKeys(fn) {
    state.keys = fn(state.keys);
    savePool();
    renderHeader();
    renderList();
  }

  /* ----------------------------------------------------------------- header */
  function renderHeader() {
    const ordered = M.orderedPool(state.keys);
    const avail = ordered.filter((k) => M.isAvailable(k, state.now));
    const active = avail[0];
    const label = active ? 'Key ' + (ordered.indexOf(active) + 1) + ': ' + esc(active.label) : 'No available key';
    $('#keys-btn').innerHTML = '<span class="dot ' + (active ? 'ok' : 'bad') + '"></span>' + label +
      '<span class="muted">' + avail.length + '/' + state.keys.length + '</span>';
    $('#new-btn').disabled = !state.messages.length;
  }

  function setComposer() {
    const btn = $('#send-btn');
    btn.textContent = state.streaming ? 'Stop' : 'Send';
    btn.dataset.action = state.streaming ? 'stop' : 'send';
    btn.classList.toggle('primary', !state.streaming);
  }

  /* --------------------------------------------------------------- messages */
  function messageHtml(m, isLast) {
    if (m.role === 'user') return '<div class="bubble">' + esc(m.content) + '</div>';
    const meta = m.meta || { failovers: [] };
    const fails = meta.failovers || [];
    const answered = !meta.error && !meta.streaming && meta.label;
    let html = '';
    if (fails.length) {
      const trail = fails.map((f) => esc(f.label) + ' ' + KIND_TEXT[f.kind]).join(', then ');
      const tail = answered ? ' \u2192 answered via ' + esc(meta.label) + ' (' + esc(meta.provider) + ' / ' + esc(meta.model) + ')'
        : meta.streaming ? ' \u2192 trying next key\u2026' : '';
      html += '<details class="banner"><summary>' + trail + tail + '</summary><ul>' +
        fails.map((f) => '<li><b>' + esc(f.label) + '</b>' + (f.httpStatus ? ' (HTTP ' + f.httpStatus + ')' : '') + ': ' + esc(f.message) + '</li>').join('') +
        '</ul></details>';
    }
    if (m.content) html += '<div class="md">' + M.renderMarkdown(m.content) + '</div>';
    if (meta.streaming && !m.content && !meta.error) html += '<p class="waiting">Waiting for ' + esc(meta.label || 'a key') + '\u2026</p>';
    if (meta.error) html += '<p class="error-box" role="alert">' + esc(meta.error) + '</p>';
    if (meta.stopped) html += '<p class="muted">Generation stopped.</p>';
    if (!meta.streaming) {
      html += '<div class="meta">';
      if (answered && !fails.length) html += '<span>' + esc(meta.label) + ' &middot; ' + esc(meta.provider) + ' / ' + esc(meta.model) + '</span>';
      if (m.content) html += '<button type="button" data-action="copy-msg" data-id="' + esc(m.id) + '">Copy</button>';
      if (isLast) html += '<button type="button" data-action="retry">Retry</button>';
      html += '</div>';
    }
    return html;
  }

  function emptyHtml() {
    return '<div class="empty"><h2>One conversation, many keys</h2>' +
      '<p>Add several API keys. When one is rate-limited or out of quota, the chat continues on the next key with the same context.</p>' +
      '<div class="btns"><button class="btn primary" data-action="open-drawer">Add API keys</button>' +
      '<button class="btn" data-action="demo-open">Try the demo pool</button></div></div>';
  }

  function nearBottom() {
    const c = $('#chat');
    return c.scrollHeight - c.scrollTop - c.clientHeight < 140;
  }
  function scrollDown() { const c = $('#chat'); c.scrollTop = c.scrollHeight; }

  function renderMessages() {
    const root = $('#messages');
    if (!state.messages.length) { root.innerHTML = emptyHtml(); return; }
    const last = state.messages.length - 1;
    root.innerHTML = state.messages.map((m, i) =>
      '<div class="msg ' + m.role + '" id="msg-' + esc(m.id) + '">' + messageHtml(m, i === last && m.role === 'assistant' && !state.streaming) + '</div>').join('');
    scrollDown();
  }

  function updateMessage(m) {
    const el = document.getElementById('msg-' + m.id);
    if (!el) { renderMessages(); return; }
    const stick = nearBottom();
    const isLast = state.messages[state.messages.length - 1] === m;
    el.innerHTML = messageHtml(m, isLast && !state.streaming);
    if (stick) scrollDown();
  }

  let frame = 0;
  function scheduleUpdate(m) {
    if (frame) return;
    frame = raf(() => { frame = 0; updateMessage(m); });
  }

  /* ------------------------------------------------------------------- chat */
  function handleEvent(msg, ev) {
    const meta = msg.meta;
    switch (ev.type) {
      case 'attempt': Object.assign(meta, { keyId: ev.keyId, label: ev.label, provider: ev.provider, model: ev.model }); break;
      case 'delta': msg.content += ev.text; break;
      case 'reset': msg.content = ''; break;
      case 'failover': meta.failovers.push(ev.note); break;
      case 'pool': mergePatch(ev.patch); break;
      case 'done': Object.assign(meta, { keyId: ev.keyId, label: ev.label, provider: ev.provider, model: ev.model }); break;
      case 'error': meta.error = ev.message; break;
    }
    scheduleUpdate(msg);
  }

  function mergePatch(patch) {
    state.keys = state.keys.map((k) => (k.id === patch.id ? Object.assign({}, k, patch) : k));
    savePool();
    renderHeader();
    if (state.drawer) renderList();
  }

  async function run(history) {
    const msg = { id: M.uid('msg'), role: 'assistant', content: '', createdAt: Date.now(), meta: { failovers: [], streaming: true } };
    state.messages = history.concat([msg]);
    state.streamMsg = msg;
    const controller = new AbortController();
    state.controller = controller;
    state.streaming = true;
    renderMessages(); renderHeader(); setComposer();
    let finished = false;
    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          messages: history.filter((m) => m.content.trim()).map((m) => ({ role: m.role, content: m.content })),
          pool: state.keys,
          cooldownMs: state.cooldownSeconds * 1000
        })
      });
      if (!res.ok || !res.body) {
        let message = 'Request failed (HTTP ' + res.status + ').';
        try { const j = await res.json(); if (j.error) message = j.error; } catch (e) { /* keep default */ }
        throw new Error(message);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      for (;;) {
        const r = await reader.read();
        if (r.done) break;
        buffer += decoder.decode(r.value, { stream: true });
        let idx;
        while ((idx = buffer.indexOf('\n')) >= 0) {
          const line = buffer.slice(0, idx).trim();
          buffer = buffer.slice(idx + 1);
          if (!line) continue;
          let ev;
          try { ev = JSON.parse(line); } catch (e) { continue; }
          handleEvent(msg, ev);
          if (ev.type === 'done' || ev.type === 'error') finished = true;
        }
      }
      if (!finished) msg.meta.error = 'The connection closed before the answer finished.';
    } catch (err) {
      if (controller.signal.aborted) msg.meta.stopped = true;
      else msg.meta.error = err && err.message ? err.message : 'Request failed.';
    } finally {
      msg.meta.streaming = false;
      state.streaming = false;
      state.controller = null;
      state.streamMsg = null;
      updateMessage(msg);
      setComposer(); renderHeader(); saveChat();
    }
  }

  function send() {
    const input = $('#input');
    const text = input.value.trim();
    if (!text || state.streaming) return;
    input.value = '';
    autosize();
    run(state.messages.concat([{ id: M.uid('msg'), role: 'user', content: text, createdAt: Date.now() }]));
  }

  function retry() {
    if (state.streaming) return;
    const list = state.messages;
    const last = list[list.length - 1];
    const history = last && last.role === 'assistant' ? list.slice(0, -1) : list;
    if (history.length && history[history.length - 1].role === 'user') run(history);
  }

  function newChat() {
    if (state.controller) state.controller.abort();
    state.messages = [];
    save(CHAT_KEY, []);
    renderMessages(); renderHeader();
  }

  function autosize() {
    const t = $('#input');
    t.style.height = 'auto';
    t.style.height = Math.min(t.scrollHeight, 160) + 'px';
  }

  async function copyText(text, button) {
    try {
      await navigator.clipboard.writeText(text);
      if (button) { const old = button.textContent; button.textContent = 'Copied'; setTimeout(() => { button.textContent = old; }, 1500); }
    } catch (e) { /* clipboard unavailable */ }
  }

  /* ---------------------------------------------------------- key manager */
  function statusInfo(k) {
    if (!k.enabled) return { label: 'Disabled', dot: '' };
    switch (M.effectiveStatus(k, state.now)) {
      case 'healthy': return { label: 'Healthy', dot: 'ok' };
      case 'cooldown': return { label: 'Cooldown ' + Math.max(1, Math.ceil(((k.cooldownUntil || state.now) - state.now) / 1000)) + 's', dot: 'cool' };
      case 'exhausted': return { label: 'Exhausted', dot: 'bad' };
      default: return { label: 'Error', dot: 'err' };
    }
  }

  function renderList() {
    if (!state.drawer) return;
    const list = M.orderedPool(state.keys);
    const root = $('#d-list');
    if (!list.length) {
      root.innerHTML = '<li class="nokeys">No keys yet. Add one above, or load the demo pool to try failover without real credentials.</li>';
      return;
    }
    root.innerHTML = list.map((k, i) => {
      const s = statusInfo(k);
      const env = k.source === 'env';
      const res = state.results[k.id];
      const id = esc(k.id);
      return '<li class="card ' + (k.enabled ? '' : 'off') + '">' +
        '<div class="k-head"><div style="min-width:0"><div class="k-title"><span class="muted">' + (i + 1) + '.</span> ' + esc(k.label) +
        (env ? '<span class="tag">.env.local</span>' : '') + '</div>' +
        '<div class="k-sub">' + esc(k.provider) + ' / ' + esc(k.model) + (!env && k.apiKey ? ' / ' + esc(M.maskKey(k.apiKey)) : '') + '</div></div>' +
        '<span class="badge"><span class="dot ' + s.dot + '"></span>' + esc(s.label) + '</span></div>' +
        '<p class="k-stats">' + k.usageStats.requests + ' requests &middot; ~' + k.usageStats.estimatedTokens.toLocaleString() + ' tokens &middot; ' + k.usageStats.failovers + ' failovers</p>' +
        (k.lastError ? '<p class="k-err">' + esc(k.lastError) + '</p>' : '') +
        (res ? '<p class="' + (res.ok ? 'k-ok' : 'k-err') + '">' + esc(res.text) + '</p>' : '') +
        '<div class="k-actions">' +
        '<button class="btn tiny" data-action="up" data-id="' + id + '"' + (i === 0 ? ' disabled' : '') + '>Up</button>' +
        '<button class="btn tiny" data-action="down" data-id="' + id + '"' + (i === list.length - 1 ? ' disabled' : '') + '>Down</button>' +
        '<button class="btn tiny" data-action="toggle" data-id="' + id + '">' + (k.enabled ? 'Disable' : 'Enable') + '</button>' +
        '<button class="btn tiny" data-action="test" data-id="' + id + '"' + (state.testing[k.id] ? ' disabled' : '') + '>' + (state.testing[k.id] ? 'Testing\u2026' : 'Test') + '</button>' +
        (env ? '' : '<button class="btn tiny" data-action="edit" data-id="' + id + '">Edit</button><button class="btn tiny danger" data-action="delete" data-id="' + id + '">Delete</button>') +
        '</div></li>';
    }).join('');
  }

  function renderNotes() {
    const el = $('#d-msgs');
    el.classList.toggle('hidden', !state.notes.length);
    el.innerHTML = state.notes.map((n) => '<li>' + esc(n) + '</li>').join('');
  }

  function formHtml(initial) {
    const provider = initial ? initial.provider : 'openai';
    const preset = M.getPreset(provider) || M.getPreset('custom');
    return '<form class="card form" id="key-form" data-id="' + esc(initial ? initial.id : '') + '" autocomplete="off">' +
      '<label>Provider<select id="f-provider">' + M.PRESETS.map((p) => '<option value="' + p.id + '"' + (p.id === provider ? ' selected' : '') + '>' + esc(p.name) + '</option>').join('') + '</select></label>' +
      '<div class="row2"><label>Label<input id="f-label" value="' + esc(initial ? initial.label : '') + '" placeholder="Groq - Llama 70B"></label>' +
      '<label>Model<input id="f-model" class="mono" value="' + esc(initial ? initial.model : preset.model) + '"></label></div>' +
      '<label id="f-url-wrap"' + (preset.kind === 'mock' ? ' class="hidden"' : '') + '>Base URL<input id="f-url" class="mono" value="' + esc(initial ? initial.baseUrl : preset.baseUrl) + '" placeholder="https://host/v1"></label>' +
      '<label>API key<span class="row"><input id="f-key" class="mono" type="password" spellcheck="false" value="' + esc(initial ? initial.apiKey : '') + '">' +
      '<button type="button" class="btn" data-action="toggle-key">Show</button></span></label>' +
      '<p class="error hidden" id="f-error" role="alert"></p>' +
      '<div class="actions"><button type="button" class="btn" data-action="form-cancel">Cancel</button><button type="submit" class="btn primary">' + (initial ? 'Save changes' : 'Add key') + '</button></div></form>';
  }

  function bulkHtml() {
    return '<div class="card form"><textarea id="bulk-text" rows="6" class="mono" spellcheck="false" placeholder="# provider, model, apiKey[, label[, baseUrl]]\ngroq, llama-3.3-70b-versatile, gsk_xxx, Groq 1\nopenrouter, openai/gpt-4o-mini, sk-or-xxx\ncustom, my-model, key123, My server, https://my-host/v1"></textarea>' +
      '<div class="actions"><button type="button" class="btn" data-action="form-cancel">Cancel</button><button type="button" class="btn primary" data-action="bulk-add">Add keys</button></div></div>';
  }

  function renderForm() {
    const root = $('#d-form');
    if (state.mode.t === 'add') root.innerHTML = formHtml(null);
    else if (state.mode.t === 'edit') root.innerHTML = formHtml(state.keys.find((k) => k.id === state.mode.id) || null);
    else if (state.mode.t === 'bulk') root.innerHTML = bulkHtml();
    else root.innerHTML = '';
  }

  function openDrawer() {
    state.drawer = true;
    $('#drawer-root').classList.remove('hidden');
    $('#cooldown').value = state.cooldownSeconds;
    renderForm(); renderNotes(); renderList();
  }
  function closeDrawer() { state.drawer = false; $('#drawer-root').classList.add('hidden'); }
  function setMode(mode) { state.mode = mode; renderForm(); }

  function saveForm() {
    const form = $('#key-form');
    const id = form.dataset.id;
    const providerId = $('#f-provider').value;
    const preset = M.getPreset(providerId);
    const error = $('#f-error');
    try {
      const existing = id ? state.keys.find((k) => k.id === id) : null;
      const entry = M.normalizeEntry(Object.assign({}, existing || {}, {
        provider: providerId, kind: preset ? preset.kind : undefined, label: $('#f-label').value,
        baseUrl: $('#f-url').value, model: $('#f-model').value, apiKey: $('#f-key').value
      }), existing ? existing.priority - 1 : 0);
      if (!entry.apiKey) throw new Error('API key is required');
      if (existing) {
        setKeys((keys) => keys.map((k) => (k.id === id ? Object.assign({}, k, entry, { status: 'healthy', cooldownUntil: null, lastError: null }) : k)));
      } else {
        setKeys((keys) => M.appendEntries(keys, [entry]));
      }
      setMode({ t: 'list' });
    } catch (e) {
      error.textContent = e.message;
      error.classList.remove('hidden');
    }
  }

  async function testKey(id) {
    const k = state.keys.find((x) => x.id === id);
    if (!k) return;
    state.testing[id] = true; renderList();
    try {
      const res = await fetch('/api/test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ entry: k }) });
      const j = await res.json();
      if (j.patch) mergePatch(j.patch);
      state.results[id] = { ok: !!j.ok, text: j.ok ? 'Works (' + j.latencyMs + ' ms)' : j.message };
    } catch (e) {
      state.results[id] = { ok: false, text: 'Could not reach the local server.' };
    }
    state.testing[id] = false; renderList();
  }

  function download() {
    const excl = $('#exclude-secrets').checked;
    const blob = new Blob([M.exportPool(state.keys, excl)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = excl ? 'key-pool.no-secrets.json' : 'key-pool.json';
    a.click();
    URL.revokeObjectURL(url);
  }

  async function importFile(file) {
    if (!file) return;
    const r = M.importPool(await file.text());
    if (r.entries.length) setKeys((keys) => M.appendEntries(keys, r.entries));
    const missing = r.entries.filter((e) => !e.apiKey).length;
    state.notes = (r.entries.length ? ['Imported ' + r.entries.length + ' key(s).' + (missing ? ' ' + missing + ' need an API key (edit them to enable).' : '')] : []).concat(r.errors);
    renderNotes();
    $('#import-file').value = '';
  }

  /* ------------------------------------------------------------ event wiring */
  const actions = {
    'open-drawer': () => openDrawer(),
    'close-drawer': () => closeDrawer(),
    'new-chat': () => newChat(),
    send, retry,
    stop: () => { if (state.controller) state.controller.abort(); },
    'demo-open': () => { setKeys((k) => M.appendEntries(k, M.demoEntries())); openDrawer(); },
    demo: () => setKeys((k) => M.appendEntries(k, M.demoEntries())),
    add: () => setMode({ t: 'add' }),
    bulk: () => setMode({ t: 'bulk' }),
    'form-cancel': () => setMode({ t: 'list' }),
    'reset-all': () => setKeys((k) => M.resetStatuses(k)),
    export: () => download(),
    import: () => $('#import-file').click(),
    up: (el) => setKeys((k) => M.moveEntry(k, el.dataset.id, -1)),
    down: (el) => setKeys((k) => M.moveEntry(k, el.dataset.id, 1)),
    toggle: (el) => setKeys((keys) => keys.map((k) => k.id !== el.dataset.id ? k :
      Object.assign({}, k, { enabled: !k.enabled }, k.enabled ? {} : { status: 'healthy', cooldownUntil: null, lastError: null }))),
    delete: (el) => setKeys((k) => M.renumber(k.filter((x) => x.id !== el.dataset.id))),
    edit: (el) => setMode({ t: 'edit', id: el.dataset.id }),
    test: (el) => testKey(el.dataset.id),
    'toggle-key': (el) => { const i = $('#f-key'); const show = i.type === 'password'; i.type = show ? 'text' : 'password'; el.textContent = show ? 'Hide' : 'Show'; },
    'bulk-add': () => {
      const r = M.parseBulk($('#bulk-text').value);
      if (r.entries.length) setKeys((k) => M.appendEntries(k, r.entries));
      state.notes = (r.entries.length ? ['Added ' + r.entries.length + ' key(s).'] : []).concat(r.errors);
      renderNotes();
      if (!r.errors.length) setMode({ t: 'list' });
    },
    'copy-code': (el) => copyText((el.closest('.code').querySelector('pre') || {}).textContent || '', el),
    'copy-msg': (el) => { const m = state.messages.find((x) => x.id === el.dataset.id); if (m) copyText(m.content, el); }
  };

  document.addEventListener('click', (e) => {
    const el = e.target.closest('[data-action]');
    if (el && actions[el.dataset.action]) { actions[el.dataset.action](el); return; }
    if (e.target.id === 'drawer-root') closeDrawer();
  });
  document.addEventListener('submit', (e) => { if (e.target.id === 'key-form') { e.preventDefault(); saveForm(); } });
  document.addEventListener('change', (e) => {
    if (e.target.id === 'f-provider') {
      const p = M.getPreset(e.target.value);
      if (p) { $('#f-model').value = p.model; $('#f-url').value = p.baseUrl; $('#f-url-wrap').classList.toggle('hidden', p.kind === 'mock'); }
    } else if (e.target.id === 'cooldown') {
      state.cooldownSeconds = Math.max(1, Number(e.target.value) || 60);
      e.target.value = state.cooldownSeconds;
      savePool();
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && state.drawer) closeDrawer();
    if (e.target.id === 'input' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  $('#input').addEventListener('input', autosize);
  $('#import-file').addEventListener('change', (e) => importFile(e.target.files && e.target.files[0]));

  /* -------------------------------------------------------------------- init */
  async function syncEnvKeys() {
    try {
      const res = await fetch('/api/pool/env');
      if (!res.ok) return;
      const data = await res.json();
      const envKeys = data.keys || [];
      const known = new Set(state.keys.map((k) => k.id));
      const kept = state.keys
        .filter((k) => k.source !== 'env' || envKeys.some((e) => e.id === k.id))
        .map((k) => { const e = envKeys.find((x) => x.id === k.id); return k.source === 'env' && e ? Object.assign({}, k, { label: e.label, provider: e.provider, kind: e.kind, baseUrl: e.baseUrl, model: e.model }) : k; });
      const added = envKeys.filter((e) => !known.has(e.id)).map((e) => M.normalizeEntry(Object.assign({}, e, { source: 'env' })));
      state.keys = added.length ? M.appendEntries(kept, added) : kept;
      savePool(); renderHeader(); renderList();
      if (data.warnings && data.warnings.length) { state.notes = data.warnings; renderNotes(); }
    } catch (e) { /* no server-side keys */ }
  }

  function init() {
    const pool = load(POOL_KEY, { keys: [], cooldownSeconds: 60 });
    state.keys = Array.isArray(pool.keys) ? pool.keys : [];
    state.cooldownSeconds = pool.cooldownSeconds || 60;
    const chat = load(CHAT_KEY, []);
    state.messages = (Array.isArray(chat) ? chat : []).map((m) =>
      m.meta && m.meta.streaming ? Object.assign({}, m, { meta: Object.assign({}, m.meta, { streaming: false, stopped: true }) }) : m);
    renderMessages(); renderHeader(); setComposer();
    syncEnvKeys();
    setInterval(() => { state.now = Date.now(); renderHeader(); if (state.drawer) renderList(); }, 1000);
  }

  init();
  window.__mkf = { state }; // exposed for debugging and tests
})();
