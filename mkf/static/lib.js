/* Pure helpers shared by the UI and its tests: presets, key-pool logic, import/export, markdown. */
(function (root) {
  'use strict';

  const PRESETS = [
    { id: 'gemini', name: 'Google Gemini', kind: 'openai-compatible', baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai', model: 'gemini-3.8-flash', keyUrl: 'https://aistudio.google.com/apikey' },
    { id: 'groq', name: 'Groq', kind: 'openai-compatible', baseUrl: 'https://api.groq.com/openai/v1', model: 'llama-3.3-70b-versatile', keyUrl: 'https://console.groq.com/keys' },
    { id: 'openrouter', name: 'OpenRouter', kind: 'openai-compatible', baseUrl: 'https://openrouter.ai/api/v1', model: 'openai/gpt-4o-mini', keyUrl: 'https://openrouter.ai/keys' },
    { id: 'openai', name: 'OpenAI', kind: 'openai-compatible', baseUrl: 'https://api.openai.com/v1', model: 'gpt-4o-mini', keyUrl: 'https://platform.openai.com/api-keys' },
    { id: 'anthropic', name: 'Anthropic', kind: 'anthropic', baseUrl: 'https://api.anthropic.com', model: 'claude-haiku-5-5', keyUrl: 'https://console.anthropic.com/settings/keys' },
    { id: 'deepseek', name: 'DeepSeek', kind: 'openai-compatible', baseUrl: 'https://api.deepseek.com/v1', model: 'deepseek-chat', keyUrl: 'https://platform.deepseek.com/api_keys' },
    { id: 'mistral', name: 'Mistral', kind: 'openai-compatible', baseUrl: 'https://api.mistral.ai/v1', model: 'mistral-small-latest', keyUrl: 'https://console.mistral.ai/api-keys' },
    { id: 'xai', name: 'xAI', kind: 'openai-compatible', baseUrl: 'https://api.x.ai/v1', model: 'grok-4', keyUrl: 'https://console.x.ai' },
    { id: 'cerebras', name: 'Cerebras', kind: 'openai-compatible', baseUrl: 'https://api.cerebras.ai/v1', model: 'llama-3.3-70b', keyUrl: 'https://cloud.cerebras.ai' },
    { id: 'custom', name: 'Custom (OpenAI-compatible)', kind: 'openai-compatible', baseUrl: '', model: '' },
    { id: 'custom-anthropic', name: 'Custom (Anthropic-compatible)', kind: 'anthropic', baseUrl: '', model: '' },
    { id: 'mock', name: 'Mock (testing, no network)', kind: 'mock', baseUrl: '', model: 'mock-ok' }
  ];
  const KINDS = ['openai-compatible', 'anthropic', 'mock'];
  const STATUSES = ['healthy', 'cooldown', 'exhausted', 'error'];
  const getPreset = (id) => PRESETS.find((p) => p.id === id);

  const str = (v) => (typeof v === 'string' ? v : '');
  const num = (v, d) => (typeof v === 'number' && Number.isFinite(v) ? v : d);

  function uid(prefix) {
    const c = root.crypto;
    const rand = c && c.randomUUID ? c.randomUUID() : Math.random().toString(36).slice(2) + Date.now().toString(36);
    return (prefix || 'id') + '_' + rand.replace(/-/g, '').slice(0, 12);
  }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function maskKey(k) {
    if (!k) return '';
    return k.length <= 8 ? '\u2022\u2022\u2022\u2022' : k.slice(0, 3) + '\u2022\u2022\u2022\u2022' + k.slice(-4);
  }

  /* ---------------------------------------------------------------- key pool */

  function normalizeEntry(raw, index) {
    if (!raw || typeof raw !== 'object') throw new Error('Entry must be an object');
    const provider = str(raw.provider).trim() || 'custom';
    const preset = getPreset(provider);
    const kind = KINDS.includes(raw.kind) ? raw.kind : preset ? preset.kind : 'openai-compatible';
    const baseUrl = (str(raw.baseUrl) || (preset ? preset.baseUrl : '')).trim();
    const model = (str(raw.model) || (preset ? preset.model : '')).trim();
    if (!model) throw new Error('Model is required');
    if (kind !== 'mock' && !/^https?:\/\/\S+$/i.test(baseUrl)) throw new Error('Base URL must start with http:// or https://');
    const stats = raw.usageStats && typeof raw.usageStats === 'object' ? raw.usageStats : {};
    return {
      id: str(raw.id) || uid('key'),
      label: str(raw.label).trim() || (preset ? preset.name : provider) + ' / ' + model,
      provider, kind, baseUrl, model,
      apiKey: str(raw.apiKey).trim(),
      priority: num(raw.priority, (index || 0) + 1),
      enabled: raw.enabled !== false,
      status: STATUSES.includes(raw.status) ? raw.status : 'healthy',
      cooldownUntil: typeof raw.cooldownUntil === 'number' ? raw.cooldownUntil : null,
      lastError: str(raw.lastError) || null,
      usageStats: { requests: num(stats.requests, 0), estimatedTokens: num(stats.estimatedTokens, 0), failovers: num(stats.failovers, 0) },
      source: raw.source === 'env' ? 'env' : 'browser'
    };
  }

  /* Identifies the provider from the shape of a key. Keys that several providers share ("sk-...") are
     never guessed, so a key is never sent to the wrong company. */
  const DETECT = [
    [/^sk-ant-/i, 'anthropic'], [/^sk-or-/i, 'openrouter'], [/^gsk_/i, 'groq'], [/^(AIza|AQ\.)/, 'gemini'],
    [/^xai-/i, 'xai'], [/^csk-/i, 'cerebras'], [/^sk-(proj|svcacct|admin)-/i, 'openai']
  ];
  function detectProvider(key) {
    const k = String(key).trim();
    for (const d of DETECT) if (d[0].test(k)) return { id: d[1], sure: true };
    return { id: null, sure: false };
  }

  const orderedPool = (pool) => pool.slice().sort((a, b) => a.priority - b.priority);
  const effectiveStatus = (k, now) => (k.status === 'cooldown' && (k.cooldownUntil || 0) <= now ? 'healthy' : k.status);
  const isAvailable = (k, now) => k.enabled && k.apiKey.length > 0 && effectiveStatus(k, now) === 'healthy';
  const renumber = (pool) => orderedPool(pool).map((k, i) => Object.assign({}, k, { priority: i + 1 }));
  const resetStatuses = (pool) => pool.map((k) => Object.assign({}, k, { status: 'healthy', cooldownUntil: null, lastError: null }));

  function appendEntries(pool, entries) {
    const base = pool.length;
    return renumber(pool.concat(entries.map((e, i) => Object.assign({}, e, { priority: base + i + 1 }))));
  }

  function moveEntry(pool, id, dir) {
    const list = orderedPool(pool);
    const i = list.findIndex((k) => k.id === id);
    const j = i + dir;
    if (i < 0 || j < 0 || j >= list.length) return pool;
    const tmp = list[i]; list[i] = list[j]; list[j] = tmp;
    return list.map((k, n) => Object.assign({}, k, { priority: n + 1 }));
  }

  /* One key per line: provider, model, apiKey[, label[, baseUrl]]  (comma or | separated) */
  function parseBulk(text) {
    const entries = [];
    const errors = [];
    String(text).split(/\r?\n/).forEach((line, n) => {
      const t = line.trim();
      if (!t || t.startsWith('#')) return;
      const parts = (t.includes('|') ? t.split('|') : t.split(',')).map((p) => p.trim());
      try {
        if (!parts[2]) throw new Error('API key is required');
        entries.push(normalizeEntry({ provider: parts[0], model: parts[1], apiKey: parts[2], label: parts[3], baseUrl: parts[4] }, entries.length));
      } catch (e) {
        errors.push('Line ' + (n + 1) + ': ' + e.message);
      }
    });
    return { entries, errors };
  }

  function exportPool(pool, excludeSecrets) {
    const keys = orderedPool(pool).filter((k) => k.source !== 'env').map((k) => ({
      label: k.label, provider: k.provider, kind: k.kind, baseUrl: k.baseUrl, model: k.model,
      apiKey: excludeSecrets ? '' : k.apiKey, priority: k.priority, enabled: k.enabled
    }));
    return JSON.stringify({ version: 1, exportedAt: new Date().toISOString(), secretsIncluded: !excludeSecrets, keys }, null, 2);
  }

  function importPool(text) {
    let data;
    try { data = JSON.parse(text); } catch (e) { return { entries: [], errors: ['File is not valid JSON.'] }; }
    const list = Array.isArray(data) ? data : data && data.keys;
    if (!Array.isArray(list)) return { entries: [], errors: ['Expected an array or an object with a "keys" array.'] };
    const entries = [];
    const errors = [];
    list.forEach((raw, i) => {
      try {
        const e = normalizeEntry(Object.assign({}, raw, { id: undefined, source: 'browser', status: 'healthy', usageStats: undefined }), i);
        entries.push(e.apiKey ? e : Object.assign(e, { enabled: false, status: 'error', lastError: 'API key missing. Edit this entry to add it.' }));
      } catch (e) {
        errors.push('Entry ' + (i + 1) + ': ' + e.message);
      }
    });
    return { entries, errors };
  }

  function demoEntries() {
    return [['Demo 1 - rate limited', 'mock-429'], ['Demo 2 - out of quota', 'mock-quota'],
      ['Demo 3 - drops mid-stream', 'mock-midstream'], ['Demo 4 - healthy', 'mock-ok']]
      .map((d, i) => normalizeEntry({ provider: 'mock', label: d[0], model: d[1], apiKey: 'mock-key' }, i));
  }

  /* ---------------------------------------------------------------- markdown */
  /* Escapes all HTML first, then applies a small markdown subset. Links must be http(s). */

  function inline(escaped) {
    const codes = [];
    let t = escaped.replace(/`([^`\n]+)`/g, (m, c) => { codes.push(c); return '\u0000' + (codes.length - 1) + '\u0000'; });
    t = t.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
      .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>')
      .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    return t.replace(/\u0000(\d+)\u0000/g, (m, i) => '<code>' + codes[Number(i)] + '</code>');
  }

  function codeBlock(code, lang) {
    return '<div class="code"><div class="code-head"><span>' + esc(lang) + '</span>' +
      '<button type="button" class="copy" data-action="copy-code">Copy</button></div><pre><code>' + esc(code) + '</code></pre></div>';
  }

  const isTableSep = (l) => l.indexOf('-') >= 0 && /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/.test(l);
  const cells = (l) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());

  function renderMarkdown(src) {
    const lines = String(src).replace(/\r\n/g, '\n').split('\n');
    let html = '';
    let para = [];
    let list = null;
    const flushPara = () => { if (para.length) { html += '<p>' + inline(esc(para.join('\n'))).replace(/\n/g, '<br>') + '</p>'; para = []; } };
    const flushList = () => { if (list) { html += '<' + list.t + '>' + list.items.map((x) => '<li>' + inline(esc(x)) + '</li>').join('') + '</' + list.t + '>'; list = null; } };
    const flush = () => { flushPara(); flushList(); };

    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      const fence = line.match(/^\s*```([\w+#.-]*)\s*$/);
      if (fence) {
        flush();
        const code = [];
        i++;
        while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) { code.push(lines[i]); i++; }
        i++;
        html += codeBlock(code.join('\n'), fence[1] || '');
        continue;
      }
      if (line.indexOf('|') >= 0 && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        flush();
        const head = cells(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].indexOf('|') >= 0 && lines[i].trim()) { rows.push(cells(lines[i])); i++; }
        html += '<div class="table-wrap"><table><thead><tr>' + head.map((c) => '<th>' + inline(esc(c)) + '</th>').join('') + '</tr></thead><tbody>' +
          rows.map((r) => '<tr>' + r.map((c) => '<td>' + inline(esc(c)) + '</td>').join('') + '</tr>').join('') + '</tbody></table></div>';
        continue;
      }
      const heading = line.match(/^(#{1,6})\s+(.*)$/);
      const ul = line.match(/^\s*[-*+]\s+(.*)$/);
      const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
      const quote = line.match(/^>\s?(.*)$/);
      if (!line.trim()) { flush(); }
      else if (/^\s*([-*_])\1{2,}\s*$/.test(line)) { flush(); html += '<hr>'; }
      else if (heading) { flush(); const n = heading[1].length; html += '<h' + n + '>' + inline(esc(heading[2])) + '</h' + n + '>'; }
      else if (quote) {
        flush();
        const q = [quote[1]];
        while (i + 1 < lines.length && /^>\s?/.test(lines[i + 1])) { i++; q.push(lines[i].replace(/^>\s?/, '')); }
        html += '<blockquote><p>' + inline(esc(q.join('\n'))).replace(/\n/g, '<br>') + '</p></blockquote>';
      }
      else if (ul || ol) {
        flushPara();
        const t = ul ? 'ul' : 'ol';
        if (list && list.t !== t) flushList();
        if (!list) list = { t, items: [] };
        list.items.push((ul || ol)[1]);
      }
      else { flushList(); para.push(line); }
      i++;
    }
    flush();
    return html;
  }

  root.MKF = {
    PRESETS, getPreset, detectProvider, uid, esc, maskKey, normalizeEntry, orderedPool, effectiveStatus, isAvailable, renumber,
    resetStatuses, appendEntries, moveEntry, parseBulk, exportPool, importPool, demoEntries, renderMarkdown
  };
})(typeof window !== 'undefined' ? window : globalThis);
