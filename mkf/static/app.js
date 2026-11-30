/* UI controller: chat thread, streaming, failover banner and the key pool manager. */
(function () {
  'use strict';
  const M = window.MKF;
  const esc = M.esc;
  const POOL_KEY = 'mkf.pool.v1';
  const CHAT_KEY = 'mkf.chats.v1';
  const LEGACY_CHAT_KEY = 'mkf.chat.v1';
  const $ = (sel) => document.querySelector(sel);
  const raf = window.requestAnimationFrame ? window.requestAnimationFrame.bind(window) : (f) => setTimeout(f, 16);

  const state = {
    keys: [], cooldownSeconds: 60, messages: [], conversations: [], activeChatId: '', streaming: false, controller: null, streamMsg: null,
    drawer: false, historyOpen: false, apiModelsOpen: false, apiModels: [], apiModelsLoading: false, apiModelWarnings: [],
    mode: { t: 'list' }, testing: {}, results: {}, notes: [], now: Date.now(), analytics: [], range: '24h', analyticsView: false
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
  function cleanMessages(messages) {
    return (Array.isArray(messages) ? messages : []).map((m) =>
      m && m.meta && m.meta.streaming
        ? Object.assign({}, m, { meta: Object.assign({}, m.meta, { streaming: false, stopped: true }) })
        : m);
  }

  function chatTitle(messages) {
    const first = (messages || []).find((m) => m.role === 'user' && m.content);
    if (!first) return 'New chat';
    const title = first.content.trim().replace(/\s+/g, ' ');
    return title.length > 56 ? title.slice(0, 55) + '\u2026' : title;
  }

  function saveChatData() {
    state.conversations = state.conversations
      .filter((c) => c.messages && c.messages.length)
      .sort((a, b) => b.updatedAt - a.updatedAt);
    save(CHAT_KEY, { activeId: state.activeChatId, conversations: state.conversations });
    renderHeader();
    if (state.historyOpen) renderHistory();
  }

  function persistConversation(chatId, messages) {
    if (!chatId) return;
    const savedMessages = Array.isArray(messages) ? messages.slice() : [];
    const index = state.conversations.findIndex((c) => c.id === chatId);
    if (!savedMessages.length) {
      if (index >= 0) state.conversations.splice(index, 1);
      saveChatData();
      return;
    }
    const existing = index >= 0 ? state.conversations[index] : null;
    const now = Date.now();
    const conversation = {
      id: chatId,
      title: chatTitle(savedMessages),
      createdAt: existing ? existing.createdAt : now,
      updatedAt: now,
      messages: savedMessages
    };
    if (index >= 0) state.conversations[index] = conversation;
    else state.conversations.push(conversation);
    saveChatData();
  }

  function interruptCurrentRun() {
    if (state.controller) state.controller.abort();
    state.controller = null;
    state.streaming = false;
    state.streamMsg = null;
    state.messages = cleanMessages(state.messages);
    persistConversation(state.activeChatId, state.messages);
    setComposer();
  }

  function setKeys(fn) {
    state.keys = fn(state.keys);
    savePool();
    syncGatewayPool();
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
    $('#history-btn').textContent = 'Chats' + (state.conversations.length ? ' (' + state.conversations.length + ')' : '');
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
    if (meta.repairs && meta.repairs.length) {
      html += '<p class="repair">' + meta.repairs.map((r) => esc(r.label) + ' had a retired model, so the app switched it from ' + esc(r.oldModel) + ' to ' + esc(r.newModel) + ' automatically.').join(' ') + '</p>';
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
      '<div class="btns"><button class="btn primary" data-action="add-first">Add API keys</button>' +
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

  function renderHistory() {
    const root = $('#history-list');
    const conversations = state.conversations.slice().sort((a, b) => b.updatedAt - a.updatedAt);
    if (!conversations.length) {
      root.innerHTML = '<p class="empty-history">No saved chats yet. Your conversations will appear here.</p>';
      return;
    }
    root.innerHTML = conversations.map((c) =>
      '<button type="button" class="history-item' + (c.id === state.activeChatId ? ' active' : '') + '" data-action="select-chat" data-id="' + esc(c.id) + '">' +
      '<span class="history-title">' + esc(c.title || 'New chat') + '</span>' +
      '<span class="history-meta">' + new Date(c.updatedAt || c.createdAt).toLocaleString() + ' \u00b7 ' + c.messages.length + ' messages</span>' +
      '</button>').join('');
  }

  function openHistory() {
    state.historyOpen = true;
    renderHistory();
    $('#history-root').classList.remove('hidden');
  }

  function closeHistory() {
    state.historyOpen = false;
    $('#history-root').classList.add('hidden');
  }

  function selectConversation(id) {
    const conversation = state.conversations.find((c) => c.id === id);
    if (!conversation) return;
    if (id !== state.activeChatId) {
      interruptCurrentRun();
      state.activeChatId = id;
      state.messages = cleanMessages(conversation.messages);
      state.streaming = false;
      saveChatData();
      renderMessages();
      setComposer();
    }
    closeHistory();
    renderHeader();
  }

  function renderApiModels() {
    const root = $('#api-model-list');
    const warnings = $('#api-model-warnings');
    warnings.innerHTML = state.apiModelWarnings.map((w) => '<li>' + esc(w) + '</li>').join('');
    warnings.classList.toggle('hidden', !state.apiModelWarnings.length);
    if (state.apiModelsLoading) {
      root.innerHTML = '<p class="empty-history">Loading models from your server-side API keys…</p>';
      return;
    }
    if (!state.apiModels.length) {
      root.innerHTML = '<p class="empty-history">No server-side models yet. Add keys in <code>.env.local</code>, then refresh this list.</p>';
      return;
    }
    root.innerHTML = state.apiModels.map((model) =>
      '<div class="api-model-row' + (model.enabled ? '' : ' blocked') + '"><div class="api-model-info">' +
      '<strong title="' + esc(model.id) + '">' + esc(model.id) + '</strong><span>' + esc(model.providers.join(', ')) + ' · ' + model.keyCount + ' key(s)</span></div>' +
      '<button type="button" class="model-switch' + (model.enabled ? ' on' : '') + '" data-action="toggle-api-model" data-model="' + esc(model.id) + '" aria-pressed="' + model.enabled + '"' + (!model.available ? ' disabled title="No enabled server key currently provides this model"' : '') + '>' +
      '<span></span><b>' + (model.enabled ? 'On' : 'Blocked') + '</b></button></div>').join('');
  }

  async function fetchApiModels(refresh) {
    state.apiModelsLoading = true;
    state.apiModelWarnings = [];
    renderApiModels();
    try {
      const response = refresh
        ? await fetch('/api/models/refresh', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
        : await fetch('/api/models/access');
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not load API models.');
      state.apiModels = result.models || [];
      state.apiModelWarnings = result.warnings || [];
    } catch (err) {
      state.apiModelWarnings = [err.message || 'Could not load API models.'];
    } finally {
      state.apiModelsLoading = false;
      renderApiModels();
    }
  }

  function openApiModels() {
    state.apiModelsOpen = true;
    $('#api-models-root').classList.remove('hidden');
    syncGatewayPool().then(() => fetchApiModels(false));
  }

  function closeApiModels() {
    state.apiModelsOpen = false;
    $('#api-models-root').classList.add('hidden');
  }

  async function toggleApiModel(button) {
    const model = state.apiModels.find((item) => item.id === button.dataset.model);
    if (!model || !model.available) return;
    button.disabled = true;
    try {
      const response = await fetch('/api/models/access', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model: model.id, enabled: !model.enabled })
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not update model access.');
      state.apiModels = result.models || [];
      state.apiModelWarnings = [];
    } catch (err) {
      state.apiModelWarnings = [err.message || 'Could not update model access.'];
    }
    renderApiModels();
  }

  async function syncGatewayPool() {
    const keys = state.keys.filter((key) => key.source !== 'env' && key.apiKey);
    try {
      const response = await fetch('/api/gateway/pool', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ keys })
      });
      return response.ok;
    } catch (e) { return false; }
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
      case 'repair': (meta.repairs = meta.repairs || []).push(ev); break;
      case 'pool': mergePatch(ev.patch); break;
      case 'done': Object.assign(meta, { keyId: ev.keyId, label: ev.label, provider: ev.provider, model: ev.model }); break;
      case 'error': meta.error = ev.message; break;
    }
    scheduleUpdate(msg);
  }

  function mergePatch(patch) {
    state.keys = state.keys.map((k) => (k.id === patch.id ? Object.assign({}, k, patch) : k));
    savePool();
    syncGatewayPool();
    renderHeader();
    if (state.drawer) renderList();
  }

  async function run(history) {
    const chatId = state.activeChatId;
    const msg = { id: M.uid('msg'), role: 'assistant', content: '', createdAt: Date.now(), meta: { failovers: [], streaming: true } };
    const messages = history.concat([msg]);
    state.messages = messages;
    state.streamMsg = msg;
    const controller = new AbortController();
    state.controller = controller;
    state.streaming = true;
    renderMessages(); renderHeader(); setComposer();
    persistConversation(chatId, messages);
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
      persistConversation(chatId, messages);
      if (state.activeChatId === chatId) {
        state.streaming = false;
        if (state.controller === controller) state.controller = null;
        state.streamMsg = null;
        updateMessage(msg);
        setComposer(); renderHeader();
      }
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
    interruptCurrentRun();
    state.activeChatId = M.uid('chat');
    state.messages = [];
    saveChatData();
    renderMessages(); renderHeader();
  }

  function autosize() {
    const t = $('#input');
    t.style.height = 'auto';
    t.style.height = Math.min(t.scrollHeight, 160) + 'px';
  }

  /* ---------------------------------------------------------- usage analytics */
  const fmt = (n) => Number(n || 0).toLocaleString();
  function rangeCalls() {
    const ms = { '24h': 86400000, '7d': 604800000, '30d': 2592000000, '90d': 7776000000 }[state.range];
    return state.range === 'all' ? state.analytics : state.analytics.filter((c) => c.startedAt >= Date.now() - ms);
  }
  function renderAnalytics() {
    const calls = rangeCalls();
    const ok = calls.filter((c) => c.status === 'success');
    const totalIn = calls.reduce((n, c) => n + c.inputTokens, 0), totalOut = calls.reduce((n, c) => n + c.outputTokens, 0);
    const avg = calls.length ? Math.round(calls.reduce((n, c) => n + c.latencyMs, 0) / calls.length) : 0;
    const ttfbRows = calls.filter((c) => c.ttfbMs > 0), ttfb = ttfbRows.length ? Math.round(ttfbRows.reduce((n, c) => n + c.ttfbMs, 0) / ttfbRows.length) : 0;
    const groups = {};
    calls.forEach((c) => { const d = new Date(c.startedAt).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }); (groups[d] ||= { ok: 0, fail: 0, input: 0, output: 0 })[c.status === 'success' ? 'ok' : 'fail']++; groups[d].input += c.inputTokens; groups[d].output += c.outputTokens; });
    const days = Object.entries(groups).slice(-14);
    const max = Math.max(1, ...days.map(([,v]) => v.ok + v.fail));
    const chart = days.length ? '<div class="daily-chart">' + days.map(([d,v]) => '<div class="daily"><div class="barpair"><i style="height:' + Math.max(2, v.ok / max * 120) + 'px"></i><b style="height:' + Math.max(2, v.fail / max * 120) + 'px"></b></div><small>' + esc(d) + '</small></div>').join('') + '</div><div class="legend"><span class="success-dot"></span> Success <span class="fail-dot"></span> Failures</div>' : '<p class="empty-chart">Send a chat request to start tracking usage.</p>';
    const providers = [...new Set(calls.map((c) => c.provider))];
    const pCounts = providers.map((p) => [p, calls.filter((c) => c.provider === p).length]);
    const pMax = Math.max(1, ...pCounts.map((x) => x[1]));
    const barRows = (items, color) => items.length ? items.map(([name, value, extra]) => '<div class="provider-row"><span title="' + esc(name) + '">' + esc(name) + '</span><i><b class="' + color + '" style="width:' + Math.max(value ? 2 : 0, value / Math.max(1, ...items.map((x) => x[1])) * 100) + '%"></b></i><strong>' + fmt(value) + (extra || '') + '</strong></div>').join('') : '<p class="empty-chart">No usage in this period.</p>';
    const tokenRows = Object.entries(groups).slice(-14);
    const tokenMax = Math.max(1, ...tokenRows.map(([, v]) => v.input + v.output));
    const tokenChart = tokenRows.length ? '<div class="daily-chart">' + tokenRows.map(([d, v]) => '<div class="daily"><div class="barpair"><i style="height:' + Math.max(2, v.input / tokenMax * 120) + 'px"></i><b style="height:' + Math.max(2, v.output / tokenMax * 120) + 'px"></b></div><small>' + esc(d) + '</small></div>').join('') + '</div><div class="legend"><span class="success-dot"></span> Input tokens <span class="fail-dot"></span> Output tokens</div>' : '<p class="empty-chart">No token usage yet.</p>';
    const providerLatency = providers.map((p) => { const list = calls.filter((c) => c.provider === p); return [p, list.length ? Math.round(list.reduce((n, c) => n + c.latencyMs, 0) / list.length) : 0, ' ms']; });
    const providerTtfb = providers.map((p) => { const list = calls.filter((c) => c.provider === p && c.ttfbMs > 0); return [p, list.length ? Math.round(list.reduce((n, c) => n + c.ttfbMs, 0) / list.length) : 0, ' ms']; });
    const errors = calls.filter((c) => c.status === 'error');
    const errorsByProvider = [...new Set(errors.map((c) => c.provider))].map((p) => [p, errors.filter((c) => c.provider === p).length]);
    const errorGroups = {};
    errors.forEach((c) => { const text = c.error || ''; const match = text.match(/\b(4\d\d|5\d\d)\b/); const label = match ? (match[1] === '429' ? 'Rate limited (429)' : match[1] === '503' ? 'Unavailable (503)' : 'HTTP ' + match[1]) : 'Other'; errorGroups[label] = (errorGroups[label] || 0) + 1; });
    const clientCounts = [...new Set(calls.map((c) => c.clientApp || 'Unknown'))].map((a) => [a.slice(0, 24) || 'Unknown', calls.filter((c) => (c.clientApp || 'Unknown') === a).length]);
    const recentErrors = errors.slice(0, 12).map((c) => '<tr><td>' + esc(new Date(c.startedAt).toLocaleString()) + '</td><td>' + esc(c.provider) + '</td><td title="' + esc(c.error) + '">' + esc(c.error || 'Request failed') + '</td></tr>').join('');
    const rows = calls.slice(0, 200).map((c) => '<tr><td>' + esc(new Date(c.startedAt).toLocaleString()) + '</td><td>' + esc(c.clientIp) + '</td><td title="' + esc(c.clientApp) + '">' + esc(c.clientApp.slice(0,22) || 'Unknown') + '</td><td class="model-cell" title="' + esc(c.model) + '">' + esc(c.model || '—') + '</td><td>' + esc(c.provider) + '</td><td class="status-' + esc(c.status) + '">' + esc(c.status) + '</td><td>' + (c.attempts || '—') + '</td><td>' + fmt(c.inputTokens) + '</td><td>' + fmt(c.outputTokens) + '</td><td>' + fmt(c.latencyMs) + ' ms</td></tr>').join('');
    $('#analytics-content').innerHTML = '<div class="metric-grid">' + [['Requests', fmt(calls.length)], ['Success rate', calls.length ? (ok.length/calls.length*100).toFixed(1)+'%' : '0%'], ['Input tokens', fmt(totalIn)], ['Output tokens', fmt(totalOut)], ['Avg latency', fmt(avg)+' ms'], ['P95 latency', fmt(calls.length ? [...calls].sort((a,b)=>a.latencyMs-b.latencyMs)[Math.ceil(calls.length*.95)-1].latencyMs : 0)+' ms'], ['Avg TTFT', fmt(ttfb)+' ms'], ['Failovers', fmt(calls.reduce((n,c)=>n+c.failovers.length,0))]].map((x)=>'<article class="metric"><small>' + x[0] + '</small><strong>' + x[1] + '</strong></article>').join('') + '</div>' +
      '<article class="chart-card"><h2>Requests over time</h2>' + chart + '</article>' +
      '<article class="chart-card"><h2>Tokens over time</h2>' + tokenChart + '</article>' +
      '<div class="chart-grid"><article class="chart-card"><h2>Average latency by provider</h2><div class="provider-bars">' + barRows(providerLatency, 'latency-bar') + '</div></article>' +
      '<article class="chart-card"><h2>Time to first token by provider</h2><div class="provider-bars">' + barRows(providerTtfb, 'ttfb-bar') + '</div></article>' +
      '<article class="chart-card"><h2>Error distribution</h2><div class="provider-bars">' + barRows(Object.entries(errorGroups), 'error-bar') + '</div></article>' +
      '<article class="chart-card"><h2>Errors by provider</h2><div class="provider-bars">' + barRows(errorsByProvider, 'error-bar') + '</div></article>' +
      '<article class="chart-card"><h2>Requests by client app</h2><div class="provider-bars">' + barRows(clientCounts, 'client-bar') + '</div></article></div>' +
      '<article class="chart-card"><h2>Recent errors</h2><div class="table-scroll"><table class="calls"><thead><tr><th>Time</th><th>Provider</th><th>Message</th></tr></thead><tbody>' + (recentErrors || '<tr><td colspan="3">No errors in this period.</td></tr>') + '</tbody></table></div></article>' +
      '<article class="chart-card"><h2>Requests by provider</h2><div class="provider-bars">' + (pCounts.length ? pCounts.map(([p,n])=>'<div class="provider-row"><span>'+esc(p)+'</span><i><b style="width:'+Math.max(1,n/pMax*100)+'%"></b></i><strong>'+fmt(n)+'</strong></div>').join('') : '<p class="empty-chart">No provider usage yet.</p>') + '</div></article>' +
      '<article class="chart-card"><h2>Recent calls <select id="call-status"><option value="all">All statuses</option><option>success</option><option>error</option><option>cancelled</option></select><select id="call-provider"><option value="all">All providers</option>' + providers.map((p)=>'<option>' + esc(p) + '</option>').join('') + '</select></h2><div class="table-scroll"><table class="calls"><thead><tr><th>Time</th><th>Client IP</th><th>Client app</th><th>Model</th><th>Provider</th><th>Status</th><th>Attempts</th><th>In tokens</th><th>Out tokens</th><th>Latency</th></tr></thead><tbody>' + (rows || '<tr><td colspan="10">No calls in this period.</td></tr>') + '</tbody></table></div></article>';
    $('#analytics-content').querySelector('#call-status').addEventListener('change', filterCallRows);
    $('#analytics-content').querySelector('#call-provider').addEventListener('change', filterCallRows);
  }
  function filterCallRows() { const s=$('#call-status').value,p=$('#call-provider').value; $('#analytics-content').querySelectorAll('tbody tr').forEach((tr)=>{tr.hidden=(s!=='all'&&tr.children[5].textContent!==s)||(p!=='all'&&tr.children[4].textContent!==p);}); }
  async function loadAnalytics() { try { const r=await fetch('/api/analytics'); const j=await r.json(); state.analytics=j.calls||[]; renderAnalytics(); } catch(e) { $('#analytics-content').innerHTML='<p class="error-box">Could not load local usage history.</p>'; } }
  function toggleAnalytics() { state.analyticsView=!state.analyticsView; $('#analytics').classList.toggle('hidden',!state.analyticsView); $('#chat').classList.toggle('hidden',state.analyticsView); $('.composer').classList.toggle('hidden',state.analyticsView); if(state.analyticsView) loadAnalytics(); }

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

  function keyLinkHtml(preset) {
    return preset && preset.keyUrl
      ? 'No key yet? <a href="' + esc(preset.keyUrl) + '" target="_blank" rel="noopener noreferrer">Get a ' + esc(preset.name) + ' key</a>'
      : '';
  }

  function formHtml(initial) {
    const provider = initial ? initial.provider : M.PRESETS[0].id;
    const preset = M.getPreset(provider) || M.getPreset('custom');
    const custom = provider === 'custom' || provider === 'custom-anthropic';
    return '<form class="card form" id="key-form" data-id="' + esc(initial ? initial.id : '') + '" autocomplete="off">' +
      '<label>Provider<select id="f-provider">' + M.PRESETS.map((p) => '<option value="' + p.id + '"' + (p.id === provider ? ' selected' : '') + '>' + esc(p.name) + '</option>').join('') + '</select></label>' +
      '<label>API key<span class="row"><input id="f-key" class="mono" type="password" spellcheck="false" value="' + esc(initial ? initial.apiKey : '') + '">' +
      '<button type="button" class="btn" data-action="toggle-key">Show</button></span>' +
      '<span class="hint" id="f-keylink">' + keyLinkHtml(preset) + '</span></label>' +
      '<label>Model<span class="row"><input id="f-model" class="mono" list="models-list" value="' + esc(initial ? initial.model : preset.model) + '">' +
      '<button type="button" class="btn" data-action="find-models">Find models</button></span>' +
      '<datalist id="models-list"></datalist>' +
      '<span class="hint" id="f-modelhint">Paste your key, then click Find models to pick from the current list.</span></label>' +
      '<label>Name (optional)<input id="f-label" value="' + esc(initial ? initial.label : '') + '" placeholder="My Gemini key"></label>' +
      '<label id="f-url-wrap"' + (custom ? '' : ' class="hidden"') + '>Base URL<input id="f-url" class="mono" value="' + esc(initial ? initial.baseUrl : preset.baseUrl) + '" placeholder="https://host/v1"></label>' +
      '<p class="error hidden" id="f-error" role="alert"></p>' +
      '<div class="actions"><button type="button" class="btn" data-action="form-cancel">Cancel</button><button type="submit" class="btn primary">' + (initial ? 'Save changes' : 'Add key') + '</button></div></form>';
  }

  function setHint(text, cls) {
    const h = $('#f-modelhint');
    if (!h) return;
    h.textContent = text;
    h.className = 'hint' + (cls ? ' ' + cls : '');
  }

  async function findModels() {
    const providerId = $('#f-provider').value;
    const preset = M.getPreset(providerId);
    const apiKey = $('#f-key').value.trim();
    if (!apiKey) { setHint('Paste your API key first.', 'bad'); return; }
    setHint('Looking up the models your key can use\u2026');
    try {
      const entry = M.normalizeEntry({ provider: providerId, kind: preset ? preset.kind : undefined, baseUrl: $('#f-url').value,
        model: $('#f-model').value || 'x', apiKey: apiKey });
      const res = await fetch('/api/models', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ entry: entry }) });
      const j = await res.json();
      if (!j.ok) { setHint(j.message || 'Could not load models.', 'bad'); return; }
      if (!j.models.length) { setHint('No models were listed for this key.', 'bad'); return; }
      $('#models-list').innerHTML = j.models.map((m) => '<option value="' + esc(m) + '"></option>').join('');
      const input = $('#f-model');
      if (j.models.indexOf(input.value) < 0) {
        input.value = '';
        input.focus();
        setHint('Found ' + j.models.length + ' models. Click the Model box and pick one.', 'ok');
      } else {
        setHint('Found ' + j.models.length + ' models. Your current choice is available.', 'ok');
      }
    } catch (e) {
      setHint(e.message || 'Could not load models.', 'bad');
    }
  }

  function bulkHtml() {
    return '<div class="card form"><textarea id="bulk-text" rows="6" class="mono" spellcheck="false" placeholder="# provider, model, apiKey[, label[, baseUrl]]\ngroq, llama-3.3-70b-versatile, gsk_xxx, Groq 1\nopenrouter, openai/gpt-4o-mini, sk-or-xxx\ncustom, my-model, key123, My server, https://my-host/v1"></textarea>' +
      '<div class="actions"><button type="button" class="btn" data-action="form-cancel">Cancel</button><button type="button" class="btn primary" data-action="bulk-add">Add keys</button></div></div>';
  }

  function addHtml() {
    return '<form class="card form" id="add-form" autocomplete="off">' +
      '<label>Paste your API key<textarea id="f-keys" rows="3" class="mono" spellcheck="false" placeholder="Paste one or more keys, one per line. The app works out the provider and the model by itself."></textarea></label>' +
      '<p class="hint">Recognises Google Gemini, OpenAI, Anthropic, Groq, OpenRouter, xAI and Cerebras keys. No key yet? Get a free one from ' +
      '<a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener noreferrer">Google AI Studio</a> or <a href="https://console.groq.com/keys" target="_blank" rel="noopener noreferrer">Groq</a>.</p>' +
      '<details class="adv"><summary>Options (only needed if a key is not recognised)</summary>' +
      '<label>Provider<select id="f-provider-auto"><option value="">Detect automatically</option>' + M.PRESETS.map((p) => '<option value="' + p.id + '">' + esc(p.name) + '</option>').join('') + '</select></label>' +
      '<label id="f-auto-url" class="hidden">Base URL<input id="f-auto-url-input" class="mono" placeholder="https://host/v1"></label>' +
      '<label id="f-auto-model-wrap" class="hidden">Model<input id="f-auto-model" class="mono"></label></details>' +
      '<p class="hint" id="f-status"></p><p class="error hidden" id="f-error" role="alert"></p>' +
      '<div class="actions"><button type="button" class="btn" data-action="form-cancel">Cancel</button><button type="submit" class="btn primary" id="f-submit">Add key</button></div></form>';
  }

  async function lookup(entry) {
    try {
      const res = await fetch('/api/models', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ entry: entry }) });
      return await res.json();
    } catch (e) {
      return { ok: false, kind: 'network', message: 'Could not reach the app.' };
    }
  }

  function uniqueLabel(base, pending) {
    const taken = state.keys.map((k) => k.label).concat(pending.map((k) => k.label));
    if (taken.indexOf(base) < 0) return base;
    let n = 2;
    while (taken.indexOf(base + ' ' + n) >= 0) n++;
    return base + ' ' + n;
  }

  /* Paste keys -> detect provider -> look up the models the key can use -> pick one -> add. */
  async function addKeys() {
    const area = $('#f-keys'), status = $('#f-status'), error = $('#f-error'), submit = $('#f-submit');
    const lines = area.value.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    error.classList.add('hidden');
    if (!lines.length) { error.textContent = 'Paste an API key first.'; error.classList.remove('hidden'); return; }
    const forced = $('#f-provider-auto').value;
    const custom = forced === 'custom' || forced === 'custom-anthropic';
    submit.disabled = true;
    const added = [], left = [], notes = [];
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const tail = '\u2026' + line.slice(-4);
      status.textContent = 'Checking key ' + (i + 1) + ' of ' + lines.length + '\u2026';
      const det = M.detectProvider(line);
      const useCustom = !det.sure && custom;
      const providerId = det.sure ? det.id : forced;
      if (!providerId) { left.push(line); notes.push('Could not tell which provider the key ending ' + tail + ' is from. Open Options, choose the provider, and add it again.'); continue; }
      const preset = M.getPreset(providerId);
      const typedModel = useCustom ? $('#f-auto-model').value.trim() : '';
      let entry;
      try {
        entry = M.normalizeEntry({ provider: providerId, kind: preset.kind, apiKey: line,
          baseUrl: useCustom ? $('#f-auto-url-input').value : '', model: typedModel || preset.model || 'x' }, state.keys.length + added.length);
      } catch (e) { left.push(line); notes.push('Key ending ' + tail + ': ' + e.message); continue; }
      const r = await lookup(entry);
      if (r.ok && r.models && r.models.length) {
        if (!typedModel) entry.model = r.recommended || entry.model;
      } else if (!r.ok && r.kind === 'auth') {
        left.push(line); notes.push(preset.name + ' did not accept the key ending ' + tail + '. Check that you copied the whole key.'); continue;
      } else if (!r.ok) {
        if (entry.model === 'x') { left.push(line); notes.push('Key ending ' + tail + ': could not look up models (' + r.message + '). Type the model name under Options.'); continue; }
        notes.push(preset.name + ' key ending ' + tail + ' was added, but its models could not be checked (' + r.message + '). The app will fix the model on first use.');
      }
      entry.label = uniqueLabel(preset.name, added);
      added.push(entry);
      notes.unshift('Added ' + entry.label + ' using model ' + entry.model + '.');
    }
    if (added.length) setKeys((keys) => M.appendEntries(keys, added));
    state.notes = notes; renderNotes();
    if (!left.length) { setMode({ t: 'list' }); return; }
    area.value = left.join('\n');
    status.textContent = '';
    submit.disabled = false;
  }

  function renderForm() {
    const root = $('#d-form');
    if (state.mode.t === 'add') root.innerHTML = addHtml();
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
      state.results[id] = { ok: !!j.ok, text: j.ok ? 'Works (' + j.latencyMs + ' ms). The model replied: "' + (j.reply || 'OK') + '"' + (j.message && j.message.indexOf('Switched') >= 0 ? ' ' + j.message.replace('Key works. ', '') : '') : j.message };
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
  function addDemo() {
    if (state.keys.some((k) => k.provider === 'mock')) { state.notes = ['Demo keys are already in your list.']; renderNotes(); return; }
    state.notes = [];
    setKeys((k) => M.appendEntries(k, M.demoEntries()));
    renderNotes();
  }

  const actions = {
    analytics: () => toggleAnalytics(),
    'analytics-refresh': () => loadAnalytics(),
    'open-api-models': () => openApiModels(),
    'close-api-models': () => closeApiModels(),
    'refresh-api-models': () => fetchApiModels(true),
    'toggle-api-model': (el) => toggleApiModel(el),
    'open-history': () => openHistory(),
    'close-history': () => closeHistory(),
    'select-chat': (el) => selectConversation(el.dataset.id),
    'open-drawer': () => openDrawer(),
    'close-drawer': () => closeDrawer(),
    'new-chat': () => newChat(),
    send, retry,
    stop: () => { if (state.controller) state.controller.abort(); },
    'demo-open': () => { addDemo(); openDrawer(); },
    demo: () => addDemo(),
    quit: () => {
      if (!window.confirm('Stop the app? Your keys and chats stay saved.')) return;
      fetch('/api/quit', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }).catch(() => {});
      document.body.innerHTML = '<p style="padding:48px;text-align:center;color:#b4bac8">The app has stopped. You can close this tab.</p>';
    },
    'add-first': () => { openDrawer(); setMode({ t: 'add' }); },
    'find-models': () => findModels(),
    'delete-all': () => {
      if (!state.keys.length) return;
      if (window.confirm('Delete all ' + state.keys.length + ' keys? This cannot be undone.')) { state.results = {}; setKeys(() => []); }
    },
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
    const range = e.target.closest('[data-range]');
    if (range) { state.range = range.dataset.range; document.querySelectorAll('[data-range]').forEach((b) => b.classList.toggle('selected', b === range)); renderAnalytics(); return; }
    const el = e.target.closest('[data-action]');
    if (el && actions[el.dataset.action]) { actions[el.dataset.action](el); return; }
    if (e.target.id === 'drawer-root') closeDrawer();
    if (e.target.id === 'history-root') closeHistory();
    if (e.target.id === 'api-models-root') closeApiModels();
  });
  document.addEventListener('submit', (e) => {
    if (e.target.id === 'key-form') { e.preventDefault(); saveForm(); }
    if (e.target.id === 'add-form') { e.preventDefault(); addKeys(); }
  });
  document.addEventListener('change', (e) => {
    if (e.target.matches('[data-range]')) { state.range=e.target.dataset.range; document.querySelectorAll('[data-range]').forEach((b)=>b.classList.toggle('selected',b===e.target)); renderAnalytics(); return; }
    if (e.target.id === 'f-provider') {
      const p = M.getPreset(e.target.value);
      if (p) {
        $('#f-model').value = p.model; $('#f-url').value = p.baseUrl;
        $('#f-url-wrap').classList.toggle('hidden', !(p.id === 'custom' || p.id === 'custom-anthropic'));
        $('#f-keylink').innerHTML = keyLinkHtml(p);
        $('#models-list').innerHTML = '';
        setHint('Paste your key, then click Find models to pick from the current list.');
      }
    } else if (e.target.id === 'f-provider-auto') {
      const custom = e.target.value === 'custom' || e.target.value === 'custom-anthropic';
      $('#f-auto-url').classList.toggle('hidden', !custom);
      $('#f-auto-model-wrap').classList.toggle('hidden', !custom);
    } else if (e.target.id === 'f-key') {
      if (e.target.value.trim()) findModels();
    } else if (e.target.id === 'cooldown') {
      state.cooldownSeconds = Math.max(1, Number(e.target.value) || 60);
      e.target.value = state.cooldownSeconds;
      savePool();
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && state.drawer) closeDrawer();
    if (e.key === 'Escape' && state.historyOpen) closeHistory();
    if (e.key === 'Escape' && state.apiModelsOpen) closeApiModels();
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
      savePool(); syncGatewayPool(); renderHeader(); renderList();
      if (data.warnings && data.warnings.length) { state.notes = data.warnings; renderNotes(); }
    } catch (e) { /* no server-side keys */ }
  }

  function init() {
    const pool = load(POOL_KEY, { keys: [], cooldownSeconds: 60 });
    state.keys = Array.isArray(pool.keys) ? pool.keys : [];
    state.cooldownSeconds = pool.cooldownSeconds || 60;
    const savedChats = load(CHAT_KEY, null);
    if (savedChats && Array.isArray(savedChats.conversations)) {
      state.conversations = savedChats.conversations
        .filter((c) => c && typeof c.id === 'string' && Array.isArray(c.messages))
        .map((c) => Object.assign({}, c, { messages: cleanMessages(c.messages) }));
      state.activeChatId = savedChats.activeId || '';
    } else {
      const legacy = load(LEGACY_CHAT_KEY, []);
      if (Array.isArray(legacy) && legacy.length) {
        const id = M.uid('chat');
        state.conversations = [{ id, title: chatTitle(legacy), createdAt: Date.now(), updatedAt: Date.now(), messages: cleanMessages(legacy) }];
        state.activeChatId = id;
      }
    }
    if (!state.activeChatId || !state.conversations.some((c) => c.id === state.activeChatId)) {
      state.activeChatId = state.conversations[0] ? state.conversations[0].id : M.uid('chat');
    }
    const active = state.conversations.find((c) => c.id === state.activeChatId);
    state.messages = active ? active.messages : [];
    saveChatData();
    renderMessages(); renderHeader(); setComposer();
    syncEnvKeys();
    fetch('/api/health').then((r) => r.json()).then((h) => { if (!h.native) $('#quit-btn').classList.remove('hidden'); }).catch(() => {});
    setInterval(() => { state.now = Date.now(); renderHeader(); if (state.drawer) renderList(); }, 1000);
  }

  window.addEventListener('beforeunload', () => {
    persistConversation(state.activeChatId, cleanMessages(state.messages));
  });

  init();
  window.__mkf = { state }; // exposed for debugging and tests
})();
