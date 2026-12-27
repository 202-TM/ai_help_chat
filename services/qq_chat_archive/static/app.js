/* 抽象漫画分镜风格归档界面：16×10 像素网格切屏、动态折角气泡、五类按钮、CARD_HOVER 轻触声。
   所有消息文本用 textContent 写入，不拼接 HTML。 */
const LEGACY_TOKEN_KEY = 'qq_archive_ui_token';
const SOUND_KEY = 'qq_archive_sound';
const THEME_KEY = 'qq_archive_scene';
const GUIDE_KEY = 'qq_archive_onboarding_v1';
const SCENES = [
  { id: 'reading', short: '读', label: '纸上阅读', color: '#f3ede2' },
  { id: 'workspace', short: '工', label: '效率工具', color: '#eef1f5' },
  { id: 'studio', short: '夜', label: '暗色创作', color: '#1c1f24' },
  { id: 'showcase', short: '漫', label: '创意漫志', color: '#f8e15c' },
];

// Exchange URL/legacy token once for an HttpOnly SameSite=Strict session cookie; never persist tokens in localStorage.
const authReady = (async () => {
  const hash = new URLSearchParams(location.hash.replace(/^#/, ''));
  const q = new URLSearchParams(location.search);
  let legacy = '';
  try { legacy = localStorage.getItem(LEGACY_TOKEN_KEY) || ''; localStorage.removeItem(LEGACY_TOKEN_KEY); } catch (_) { }
  const tok = hash.get('token') || q.get('token') || legacy;
  if (hash.get('token') || q.get('token')) {
    const clean = new URLSearchParams(location.search);
    clean.delete('token');
    const search = clean.toString();
    history.replaceState(null, '', location.pathname + (search ? '?' + search : ''));
  }
  if (tok) {
    try {
      await fetch('/api/auth/session', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { Authorization: 'Bearer ' + tok },
      });
    } catch (_) { /* Subsequent API calls will report 401 if auth failed */ }
  }
})();

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));
const number = (value) => Number(value || 0).toLocaleString('zh-CN');
const mobile = () => matchMedia('(max-width: 899px)').matches;
const isoDay = (date) => [
  date.getFullYear(),
  String(date.getMonth() + 1).padStart(2, '0'),
  String(date.getDate()).padStart(2, '0'),
].join('-');

function ensureDates() {
  const from = $('#assistant-from');
  const to = $('#assistant-to');
  if (!from.value) {
    const start = new Date();
    start.setDate(start.getDate() - 29);
    from.value = isoDay(start);
  }
  if (!to.value) to.value = isoDay(new Date());
}

const state = {
  selected: null,
  cursors: { messages: null, search: null },
  seq: 0,
  abort: null,
  blobs: [],
  view: 'sessions',
  detail: false,
  sessionsSig: '',
  platform: 'all',
  assistant: null,
  selectionClient: 'm-' + Math.random().toString(36).slice(2),
};

function guideSeen() {
  try { return localStorage.getItem(GUIDE_KEY) === '1'; } catch (_) { return false; }
}

function markGuideSeen() {
  try { localStorage.setItem(GUIDE_KEY, '1'); } catch (_) { /* 本地偏好不可用时只影响自动弹出 */ }
}

function authHeaders(extra = {}) {
  return { ...extra };
}

async function api(path, options = {}) {
  await authReady;
  const r = await fetch(path, { ...options, credentials: 'same-origin', headers: authHeaders(options.headers || {}) });
  if (r.status === 401) throw new Error('鉴权失效，请通过启动脚本重新打开归档页面');
  if (!r.ok) {
    let detail = '';
    try { detail = (await r.text()).slice(0, 200); } catch (_) { /* 只用于提示 */ }
    throw new Error(detail || ('请求失败 ' + r.status));
  }
  return r.json();
}

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (className) el.className = className;
  return el;
}

function clearBlobs() {
  while (state.blobs.length) URL.revokeObjectURL(state.blobs.pop());
}

/* ---------- CARD_HOVER 轻触音效（1100Hz→500Hz / 0.018s 等效合成） ---------- */
const Sound = {
  ctx: null,
  muted: localStorage.getItem(SOUND_KEY) === 'off',
  lastHover: -Infinity,
  play(isHover = false) {
    if (this.muted || document.hidden) return;
    if (isHover) {
      const now = performance.now();
      if (now - this.lastHover < 90) return;
      this.lastHover = now;
    }
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = this.ctx || (this.ctx = new Ctx());
      if (ctx.state === 'suspended') ctx.resume().catch(() => {});
      const t = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(1100, t);
      osc.frequency.exponentialRampToValueAtTime(500, t + 0.018);
      gain.gain.setValueAtTime(0.12, t);
      gain.gain.exponentialRampToValueAtTime(0.001, t + 0.018);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.023);
    } catch (_) { /* 音效只是附加反馈 */ }
  },
  toggle() {
    this.muted = !this.muted;
    try { localStorage.setItem(SOUND_KEY, this.muted ? 'off' : 'on'); } catch (_) { }
    return this.muted;
  },
};

function isPlayable(target) {
  const el = target && target.closest ? target.closest('button, .pf-btn, .chip, .tab, [role="button"]') : null;
  if (!el) return null;
  if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.closest('[hidden],[inert],[aria-disabled="true"]')) return null;
  if (!el.getClientRects().length) return null;
  return el;
}

function bindSound() {
  document.addEventListener('pointerover', (event) => {
    if (event.pointerType !== 'mouse') return;
    const el = isPlayable(event.target);
    if (!el || el.contains(event.relatedTarget)) return;
    if (navigator.userActivation && !navigator.userActivation.hasBeenActive) return;
    Sound.play(true);
  }, { passive: true });
  document.addEventListener('click', (event) => {
    const el = isPlayable(event.target);
    if (el && el.id !== 'mute') Sound.play(false);
  }, true);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' || event.key === ' ') {
      const el = isPlayable(event.target);
      if (el) Sound.play(false);
    }
  });
  $('#mute').addEventListener('click', () => {
    const muted = Sound.toggle();
    syncMute();
    if (!muted) Sound.play(false);
  });
  syncMute();

  const applyScene = (sceneId) => {
    const entry = SCENES.find((s) => s.id === sceneId) || SCENES[0];
    document.documentElement.dataset.pfScene = entry.id;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', entry.color);
    const icon = $('#theme-icon');
    const btn = $('#theme-toggle');
    if (icon) icon.textContent = entry.short;
    if (btn) btn.title = `切换场景配色（当前：${entry.label}）`;
  };
  let savedScene = 'reading';
  try { savedScene = localStorage.getItem(THEME_KEY) || 'reading'; } catch (_) { }
  applyScene(savedScene);
  const themeBtn = $('#theme-toggle');
  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      const cur = document.documentElement.dataset.pfScene || 'reading';
      const idx = SCENES.findIndex((s) => s.id === cur);
      const next = SCENES[(idx + 1) % SCENES.length].id;
      applyScene(next);
      try { localStorage.setItem(THEME_KEY, next); } catch (_) { }
    });
  }
}

function syncMute() {
  const button = $('#mute');
  button.classList.toggle('pressed', !Sound.muted);
  button.setAttribute('aria-pressed', String(!Sound.muted));
  button.title = Sound.muted ? '音效已关闭' : '音效已开启';
  $('#mute-icon').textContent = Sound.muted ? '⨯' : '♪';
}

function setProgress(barId, progress) {
  const track = $('#' + barId);
  if (!track) return;
  const fill = track.firstElementChild;
  track.classList.remove('indeterminate');
  if (progress && progress.state === 'running') {
    const total = Number(progress.total || 0);
    const processed = Math.max(0, Math.min(Number(progress.processed || 0), total));
    track.hidden = false;
    if (total > 0) {
      fill.style.width = `${Math.max(4, processed * 100 / total)}%`;
    } else {
      track.classList.add('indeterminate');
      fill.style.width = '';
    }
    return;
  }
  track.hidden = true;
}

/* ---------- 16×10 像素网格切屏（委托 PersonalFrontendTransition） ---------- */
const Transition = {
  init() {},
  focus(target) {
    if (!target) return;
    if (window.PersonalFrontendTransition) window.PersonalFrontendTransition.focus(target);
    else target.focus({ preventScroll: true });
  },
  play(swap) {
    if (window.PersonalFrontendTransition) {
      return window.PersonalFrontendTransition.play(() => {
        swap();
        if (window.PersonalFrontendFold) window.PersonalFrontendFold.refresh();
      });
    }
    swap();
    return Promise.resolve(true);
  },
};

/* ---------- 首次操作指引 ---------- */
const Guide = {
  index: 0,
  steps: [],
  dialog: null,
  init() {
    this.dialog = $('#guide');
    if (!this.dialog) return;
    this.steps = Array.from(this.dialog.querySelectorAll('.guide-step'));
    $('#guide-open').addEventListener('click', () => this.open());
    $('#guide-close').addEventListener('click', () => this.close());
    $('#guide-skip').addEventListener('click', () => this.close());
    $('#guide-prev').addEventListener('click', () => this.go(this.index - 1));
    $('#guide-next').addEventListener('click', () => {
      if (this.index >= this.steps.length - 1) this.close();
      else this.go(this.index + 1);
    });
    this.dialog.addEventListener('cancel', () => markGuideSeen());
    this.dialog.addEventListener('close', () => markGuideSeen());
  },
  reduced() {
    return matchMedia('(prefers-reduced-motion: reduce)').matches;
  },
  focusStep(step) {
    const heading = step && step.querySelector('h3');
    if (!heading) return;
    heading.setAttribute('tabindex', '-1');
    heading.focus({ preventScroll: true });
  },
  open() {
    if (!this.dialog || this.dialog.open) return;
    markGuideSeen();
    this.go(0, false);
    if (typeof this.dialog.showModal === 'function') this.dialog.showModal();
    else this.dialog.setAttribute('open', '');
    this.focusStep(this.steps[0]);
  },
  close() {
    markGuideSeen();
    if (!this.dialog) return;
    if (typeof this.dialog.close === 'function' && this.dialog.open) this.dialog.close();
    else this.dialog.removeAttribute('open');
    $('#guide-open').focus({ preventScroll: true });
  },
  go(index, animate = true) {
    if (!this.steps.length) return;
    const target = Math.max(0, Math.min(this.steps.length - 1, index));
    this.index = target;
    this.steps.forEach((step, i) => {
      step.hidden = i !== target;
      step.classList.toggle('enter', i === target && animate && !this.reduced());
    });
    const current = this.steps[target];
    this.focusStep(current);
    $('#guide-count').textContent = `${target + 1} / ${this.steps.length}`;
    $('#guide-fill').style.width = `${((target + 1) / this.steps.length) * 100}%`;
    $('#guide-prev').hidden = target === 0;
    $('#guide-skip').hidden = target === this.steps.length - 1;
    $('#guide-next').textContent = target === this.steps.length - 1 ? '开始浏览' : '下一步';
  },
};

/* ---------- 视图切换 ---------- */
const VIEWS = ['sessions', 'search', 'assistant', 'status'];

function setView(name) {
  state.view = name;
  state.detail = false;
  document.body.classList.remove('detail');
  VIEWS.forEach((view) => { $('#view-' + view).hidden = view !== name; });
  $$('.tab').forEach((tab) => {
    if (tab.dataset.view === name) tab.setAttribute('aria-current', 'page');
    else tab.removeAttribute('aria-current');
  });
}

async function go(name) {
  if (name === state.view && !state.detail) return;
  const changed = await Transition.play(() => {
    setView(name);
    if (name === 'assistant') loadAssistant();
    window.scrollTo(0, 0);
  });
  if (changed) Transition.focus($('#view-' + name + ' h2'));
}

async function openDetail() {
  if (!mobile()) return;
  const changed = await Transition.play(() => {
    document.body.classList.add('detail');
    state.detail = true;
    window.scrollTo(0, 0);
  });
  if (changed) Transition.focus($('#title'));
}

async function closeDetail(focusTarget) {
  const changed = await Transition.play(() => {
    document.body.classList.remove('detail');
    state.detail = false;
  });
  if (changed) Transition.focus(focusTarget);
}

/* ---------- 会话 ---------- */
function renderSessions(rows) {
  const list = $('#sessions');
  const signature = JSON.stringify(rows.map((conversation) => [
    conversation.kind, conversation.peer, conversation.display_name, conversation.count,
    conversation.source || 'qq',
  ]));
  if (signature === state.sessionsSig) return;
  state.sessionsSig = signature;
  if (!rows.length) {
    list.replaceChildren(node('p', '还没有会话记录。历史导入完成后刷新即可。', 'empty'));
    return;
  }
  list.replaceChildren(...rows.map((conversation) => {
    const name = conversation.display_name || conversation.peer_uin;
    const button = node('button', undefined, 'session');
    button.type = 'button';
    const platform = conversation.source === 'wechat' ? '微信' : 'QQ';
    button.append(
      node('b', name),
      node('small', `${platform} ${conversation.kind === 'group' ? '群聊' : '私聊'} · ${
        Number(conversation.count) > 0 ? `${number(conversation.count)} 条` : '选择后拉取'}`),
    );
    if (state.selected && state.selected.peer === conversation.peer
        && state.selected.kind === conversation.kind) {
      button.setAttribute('aria-current', 'true');
    }
    button.addEventListener('click', () => selectSession(conversation, name, button));
    return button;
  }));
}

async function loadSessions() {
  try {
    const params = new URLSearchParams({ account_only: '1' });
    if (state.platform !== 'all') params.set('source', state.platform);
    renderSessions(await api('/api/conversations?' + params));
    showWechatHint();
  } catch (error) {
    state.sessionsSig = '';
    $('#sessions').replaceChildren(node('p', error.message, 'error'));
  }
}

function showWechatHint() {
  const hint = $('#wechat-status');
  if (!hint) return;
  const empty = !$('#sessions').querySelector('.session');
  hint.hidden = !(state.platform === 'wechat' && empty);
  hint.textContent = '微信还没有可读会话。请在电脑端完成一次「微信接入」并保持微信登录。';
}

function showPickHint(text = '选择左侧会话并设置起止日期，再点击会话拉取该范围的聊天内容。') {
  const box = $('#messages');
  box.replaceChildren(node('p', text, 'empty'));
  $('#msg-count').textContent = '';
  $('#more').hidden = true;
}

async function selectSession(conversation, name, button) {
  ensureDates();
  const dateFrom = $('#assistant-from').value;
  const dateTo = $('#assistant-to').value;
  if (!dateFrom || !dateTo) {
    showPickHint('先设置开始和结束日期，再点击会话拉取该范围消息。');
    return;
  }
  state.selected = conversation;
  $('#title').textContent = name;
  $('#all').classList.remove('chip--on');
  $('#all').setAttribute('aria-pressed', 'false');
  $$('.session').forEach((item) => item.removeAttribute('aria-current'));
  if (button) button.setAttribute('aria-current', 'true');
  try {
    await api('/api/selection', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        client_id: state.selectionClient,
        revision: Date.now(),
        kind: conversation.kind,
        peer: conversation.peer,
        peer_uin: conversation.peer_uin || conversation.peer,
        date_from: dateFrom,
        date_to: dateTo,
      }),
    });
  } catch (error) {
    state.selected = null;
    if (button) button.removeAttribute('aria-current');
    $('#title').textContent = '请选择会话';
    showPickHint('选择范围失败：' + error.message);
    return;
  }
  openDetail();
  await loadMessages(true);
}

/* ---------- 消息 ---------- */
function renderMessage(message, showPeer, index = 0) {
  const item = node('article', undefined, 'msg');
  item.dataset.pfFold = 'bubble-left';
  item.dataset.pfFoldVariant = String(index % 3);
  const meta = node('div', undefined, 'meta');
  meta.append(
    node('strong', message.display_sender || message.sender_uin),
    node('span', new Date(message.ts * 1000).toLocaleString('zh-CN', { hour12: false })),
  );
  if (showPeer) meta.append(node('span', `${message.kind === 'group' ? '群' : '私聊'} ${message.peer_uin}`));
  if (message.revoked) meta.append(node('span', '已撤回'));
  item.append(meta, node('div', message.revoked ? '[已撤回]' : message.text, 'text'));
  if (!message.revoked && message.images && message.images.length) {
    const images = node('div', undefined, 'images');
    message.images.forEach((attachment) => {
      if (attachment.state === 'saved') {
        const link = node('a');
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        const img = node('img');
        img.loading = 'lazy';
        img.alt = '已归档图片';
        attachAuthImage(img, link, attachment.id);
        link.append(img);
        if (['preview', 'thumbnail'].includes(attachment.variant)) {
          link.append(node('div', '预览图／缩略图', 'variant'));
        }
        images.append(link);
      } else {
        const labels = {
          pending: '等待保存图片', processing: '正在保存图片',
          retry: '图片保存待重试', missing: '图片缓存缺失',
        };
        images.append(node('span', labels[attachment.state] || attachment.state, 'missing'));
      }
    });
    item.append(images);
  }
  return item;
}

async function attachAuthImage(img, link, id) {
  try {
    await authReady;
    const response = await fetch('/images/' + id, { credentials: 'same-origin', headers: authHeaders() });
    if (!response.ok) return;
    const url = URL.createObjectURL(await response.blob());
    state.blobs.push(url);
    img.src = url;
    link.href = url;
  } catch (_) { /* 图片失败不影响文字 */ }
}

async function loadMessages(reset = false, target = '#messages', filtered = false) {
  if (!filtered && !state.selected) {
    showPickHint();
    return;
  }
  const seq = ++state.seq;
  if (state.abort) state.abort.abort();
  const controller = new AbortController();
  state.abort = controller;
  const box = $(target);
  const more = $('#more');
  const cursorKey = filtered ? 'search' : 'messages';
  more.disabled = true;
  try {
    if (reset) {
      state.cursors[cursorKey] = null;
      if (!filtered) clearBlobs();
      if (window.PersonalFrontendFold) box.querySelectorAll('[data-pf-fold]').forEach((el) => window.PersonalFrontendFold.unmount(el));
      box.replaceChildren();
    }
    const params = new URLSearchParams({ q: filtered ? $('#query').value : '', limit: 60, account_only: '1' });
    const conversation = state.selected;
    if (conversation) {
      params.set('kind', conversation.kind);
      params.set('peer', conversation.peer);
    }
    if (!reset && state.cursors[cursorKey]) params.set('before', state.cursors[cursorKey]);
    const rows = await api('/api/messages?' + params, { signal: controller.signal });
    if (seq !== state.seq) return;
    if (!rows.length && reset) {
      box.append(node('p', filtered ? '没有找到匹配的文字。' : '没有找到记录，历史导入完成后刷新即可。', 'empty'));
    }
    // 接口按时间倒序返回；界面按时间正序阅读，加载更早记录时插到最前面。
    const ordered = rows.slice().reverse();
    if (reset) {
      ordered.forEach((message, idx) => box.append(renderMessage(message, !conversation, idx)));
    } else if (ordered.length) {
      const before = box.scrollHeight;
      const frag = document.createDocumentFragment();
      ordered.forEach((message, idx) => frag.append(renderMessage(message, !conversation, idx)));
      box.prepend(frag);
      window.scrollBy(0, box.scrollHeight - before);
    }
    if (window.PersonalFrontendFold) window.PersonalFrontendFold.mount(box);
    if (rows.length) {
      state.cursors[cursorKey] = rows[rows.length - 1].ts + ':' + rows[rows.length - 1].id;
    }
    if (!filtered) {
      more.hidden = rows.length < 60;
      $('#msg-count').textContent = rows.length ? `${rows.length} 条` : '';
    }
  } catch (error) {
    if (error.name !== 'AbortError' && seq === state.seq) {
      box.replaceChildren(node('p', error.message, 'error'));
    }
  } finally {
    if (seq === state.seq) {
      state.abort = null;
      more.disabled = false;
    }
  }
}

/* ---------- 状态 ---------- */
async function loadStatus() {
  const connection = $('#connection');
  try {
    const data = await api('/api/status');
    connection.textContent = data.source_connected ? '实时采集已连接' : '实时采集未连接 · 可浏览历史';
    connection.className = 'conn' + (data.source_connected ? ' online' : '');
    const images = data.images || {};
    const values = [
      ['私聊记录', data.messages.private],
      ['群聊记录', data.messages.group],
      ['已保存图片', images.saved],
      ['等待处理', Number(images.pending || 0) + Number(images.processing || 0) + Number(images.retry || 0)],
      ['缺失图片', images.missing],
    ];
    $('#stats').replaceChildren(...values.map(([label, value]) => {
      const card = node('div', undefined, 'stat');
      card.append(node('b', number(value)), node('span', label));
      return card;
    }));
    const progress = data.import || {};
    let text = progress.state === 'running'
      ? `历史导入：${progress.kind === 'private' ? '私聊' : '群聊'} ${number(progress.processed)} / ${number(progress.total)}`
      : progress.state === 'complete' ? '历史导入完成' : '历史尚未导入';
    if (data.reconcile && data.reconcile.state === 'running') text += ' · 正在补拉最近记录';
    else if (data.reconcile && (data.reconcile.gaps || data.reconcile.errors)) {
      text += ` · 最近补拉有 ${number(data.reconcile.gaps)} 个未覆盖区间、${number(data.reconcile.errors)} 个会话失败`;
    }
    if (data.pending_events) text += ` · ${number(data.pending_events)} 个事件待入库`;
    $('#progress').textContent = text;
    setProgress('import-progress', progress);
  } catch (error) {
    connection.textContent = error.message;
    connection.className = 'conn error';
  }
}

/* ---------- 助手：手机与电脑共用同一份 Key、范围和人格 ---------- */
async function loadAssistant() {
  try {
    const data = await api('/api/assistant/status');
    state.assistant = data;
    $('#assistant-key-status').textContent = data.has_key
      ? `已配置 Key · ${data.model}`
      : '未配置 Key，粘贴后点保存。';
    const select = $('#assistant-persona');
    if (!select.options.length) {
      (data.personas || []).forEach((persona) => {
        const option = node('option', `${persona.label} · ${persona.description}`);
        option.value = persona.id;
        select.append(option);
      });
    }
    const scope = data.scope || {};
    if (scope.persona) select.value = scope.persona;
    if (scope.relation && !$('#assistant-relation').value) $('#assistant-relation').value = scope.relation;
    if (scope.date_from) $('#assistant-from').value = scope.date_from;
    if (scope.date_to) $('#assistant-to').value = scope.date_to;
    await loadAssistantPeers(scope);
    $('#assistant-conn').textContent = data.has_key ? '可由手机直接生成' : '先填写 Key';
  } catch (error) {
    $('#assistant-conn').textContent = error.message;
  }
}

async function loadAssistantPeers(scope) {
  const source = $('#assistant-source').value;
  const params = new URLSearchParams({ account_only: '1' });
  if (source !== 'all') params.set('source', source);
  const rows = await api('/api/conversations?' + params);
  const select = $('#assistant-peer');
  const current = scope && scope.kind && scope.peer
    ? `${scope.kind}:${scope.peer}` : select.value;
  select.replaceChildren(...rows.map((conversation) => {
    const platform = conversation.source === 'wechat' ? '微信' : 'QQ';
    const name = conversation.display_name || conversation.peer_uin || conversation.peer;
    const option = node('option', `${platform} ${conversation.kind === 'group' ? '群聊' : '私聊'} · ${name}`);
    option.value = `${conversation.kind}:${conversation.peer}`;
    return option;
  }));
  if (!rows.length) return;
  if (!select.options.length && current) {
    const empty = node('option', '没有该来源会话，请切换来源');
    empty.disabled = true;
    select.append(empty);
    return;
  }
  const exists = Array.from(select.options).some((option) => option.value === current);
  select.value = exists ? current : select.options[0].value;
}

async function saveAssistantKey() {
  const key = $('#assistant-key').value.trim();
  const status = $('#assistant-key-status');
  if (key.length < 8) {
    status.textContent = 'Key 不完整，请粘贴完整密钥。';
    return;
  }
  try {
    const data = await api('/api/assistant/key', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key }),
    });
    $('#assistant-key').value = '';
    status.textContent = `已保存 · ${data.model}`;
    $('#assistant-conn').textContent = '可由手机直接生成';
  } catch (error) {
    status.textContent = error.message;
  }
}

async function generateCandidates(event) {
  event.preventDefault();
  const status = $('#assistant-status');
  const selected = ($('#assistant-peer').value || '').split(':');
  if (selected.length !== 2 || !selected[1]) {
    status.textContent = '请先选择会话。';
    return;
  }
  const option = $('#assistant-peer').selectedOptions[0];
  const payload = {
    kind: selected[0],
    peer: selected[1],
    name: option ? option.textContent : '',
    date_from: $('#assistant-from').value,
    date_to: $('#assistant-to').value,
    persona: $('#assistant-persona').value,
    relation: $('#assistant-relation').value,
  };
  const button = $('#assistant-generate');
  button.disabled = true;
  status.textContent = '正在读取范围内消息并生成…';
  setProgress('assistant-progress', { state: 'running' });
  try {
    await api('/api/assistant/scope', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await api('/api/assistant/generate', { method: 'POST' });
    renderCandidates(data.candidates || []);
    status.textContent = `已生成 ${data.candidates.length} 条候选，发送前请自行检查。`;
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
    setProgress('assistant-progress', null);
  }
}

function renderCandidates(values) {
  const list = $('#assistant-results');
  if (window.PersonalFrontendFold) list.querySelectorAll('[data-pf-fold]').forEach((el) => window.PersonalFrontendFold.unmount(el));
  if (!values.length) {
    list.replaceChildren(node('p', '没有候选', 'empty'));
    return;
  }
  list.replaceChildren(...values.map((text, index) => {
    const card = node('article', undefined, 'candidate');
    card.dataset.pfFold = 'bubble-right';
    card.dataset.pfFoldVariant = String(index % 3);
    card.append(node('b', index === 0 ? '★ 推荐候选' : `备选 ${index + 1}`), node('p', text));
    const copy = node('button', '复制', index === 0 ? 'pf-btn primary' : 'pf-btn secondary');
    copy.type = 'button';
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(text);
        copy.textContent = '已复制';
      } catch (_) {
        copy.textContent = '复制失败';
      }
      setTimeout(() => { copy.textContent = '复制'; }, 1500);
    });
    card.append(copy);
    return card;
  }));
  if (window.PersonalFrontendFold) window.PersonalFrontendFold.mount(list);
}

/* ---------- 事件 ---------- */
function bindEvents() {
  $$('.tab').forEach((tab) => tab.addEventListener('click', () => go(tab.dataset.view)));
  $('#back').addEventListener('click', () => {
    const target = $$('.session').find((button) => button.getAttribute('aria-current') === 'true') || $('#all');
    closeDetail(target);
  });
  $('#all').addEventListener('click', async () => {
    state.selected = null;
    $('#title').textContent = '请选择会话';
    $('#all').classList.remove('chip--on');
    $('#all').setAttribute('aria-pressed', 'false');
    $$('.session').forEach((button) => button.removeAttribute('aria-current'));
    showPickHint();
  });
  $('#more').addEventListener('click', () => loadMessages(false));
  $('#refresh-sessions').addEventListener('click', loadSessions);
  $('#refresh-status').addEventListener('click', loadStatus);
  $$('.platform-chip').forEach((button) => button.addEventListener('click', async () => {
    state.platform = button.dataset.source || 'all';
    $$('.platform-chip').forEach((item) => {
      item.classList.toggle('chip--on', item === button);
      item.setAttribute('aria-pressed', item === button ? 'true' : 'false');
    });
    await loadSessions();
  }));
  $('#assistant-source').addEventListener('change', async () => {
    $('#assistant-peer').replaceChildren();
    await loadAssistantPeers();
  });
  $('#assistant-key-save').addEventListener('click', saveAssistantKey);
  $('#assistant-form').addEventListener('submit', generateCandidates);
  $('#search-form').addEventListener('submit', (event) => {
    event.preventDefault();
    if (!state.selected) {
      $('#search-results').replaceChildren(
        node('p', '先在会话页选择会话并设置起止日期，再搜索该范围内的文字。', 'empty'),
      );
      return;
    }
    clearBlobs();
    loadMessages(true, '#search-results', true);
  });
  [['reconcile', '/api/reconcile'], ['retry', '/api/retry-images']].forEach(([id, path]) => {
    $('#' + id).addEventListener('click', async () => {
      const button = $('#' + id);
      button.disabled = true;
      try {
        await api(path, { method: 'POST' });
        await loadStatus();
      } catch (error) {
        $('#progress').textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') {
      loadStatus();
      loadSessions();
    }
  });
}

function start() {
  Transition.init();
  Guide.init();
  bindSound();
  bindEvents();
  setView('sessions');
  ensureDates();
  showPickHint();
  if (window.PersonalFrontendFold) window.PersonalFrontendFold.mount();
  window.addEventListener('pagehide', () => {
    if (window.PersonalFrontendFold) window.PersonalFrontendFold.destroy();
  });
  loadStatus();
  loadSessions();
  loadAssistant();
  setInterval(() => { if (document.visibilityState === 'visible') loadStatus(); }, 5000);
  setInterval(() => { if (document.visibilityState === 'visible') loadSessions(); }, 30000);
  if (!guideSeen()) setTimeout(() => Guide.open(), 320);
}

start();
