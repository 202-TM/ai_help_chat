const TOKEN_KEY = 'qq_archive_ui_token';
(() => {
  const hash = new URLSearchParams(location.hash.replace(/^#/, ''));
  const q = new URLSearchParams(location.search);
  const tok = hash.get('token') || q.get('token');
  if (tok) {
    localStorage.setItem(TOKEN_KEY, tok);
    history.replaceState(null, '', location.pathname);
  }
})();

let selected = null, cursor = null, loadSeq = 0, activeAbort = null, activeBlobs = [];
const $ = id => document.getElementById(id);
const number = n => Number(n || 0).toLocaleString('zh-CN');

function authHeaders(extra = {}) {
  const tok = localStorage.getItem(TOKEN_KEY) || '';
  return tok ? { ...extra, Authorization: 'Bearer ' + tok } : { ...extra };
}

async function api(path, options = {}) {
  const r = await fetch(path, { ...options, headers: authHeaders(options.headers || {}) });
  if (r.status === 401) throw new Error('鉴权失效，请通过启动脚本重新打开归档页面');
  if (!r.ok) throw new Error('请求失败 ' + r.status);
  return r.json();
}

function node(tag, text, className) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (className) e.className = className;
  return e;
}

function clearBlobs() {
  while (activeBlobs.length) URL.revokeObjectURL(activeBlobs.pop());
}

async function attachAuthImage(img, link, id) {
  try {
    const r = await fetch('/images/' + id, { headers: authHeaders() });
    if (!r.ok) return;
    const url = URL.createObjectURL(await r.blob());
    activeBlobs.push(url);
    img.src = url;
    link.href = url;
  } catch {}
}

async function status() {
  try {
    const s = await api('/api/status');
    $('connection').textContent = s.source_connected ? '实时采集已连接' : '实时采集未连接 · 可浏览历史';
    $('connection').className = s.source_connected ? 'online' : '';
    const images = s.images;
    const values = [
      ['私聊记录', s.messages.private],
      ['群聊记录', s.messages.group],
      ['已保存图片', images.saved],
      ['等待处理', Number(images.pending || 0) + Number(images.processing || 0) + Number(images.retry || 0)],
      ['缺失图片', images.missing],
    ];
    $('stats').replaceChildren(...values.map(([title, value]) => {
      const e = node('div', undefined, 'stat');
      e.append(node('b', number(value)), node('span', title));
      return e;
    }));
    const p = s.import;
    let progress = p.state === 'running'
      ? `历史导入：${p.kind === 'private' ? '私聊' : '群聊'} ${number(p.processed)} / ${number(p.total)}`
      : p.state === 'complete' ? '历史导入完成' : '历史尚未导入';
    if (s.reconcile?.state === 'running') progress += ' · 正在补拉最近记录';
    else if (s.reconcile?.gaps || s.reconcile?.errors) progress += ` · 最近补拉有 ${number(s.reconcile.gaps)} 个未覆盖区间、${number(s.reconcile.errors)} 个会话失败`;
    if (s.pending_events) progress += ` · ${number(s.pending_events)} 个事件待入库`;
    $('progress').textContent = progress;
  } catch (e) {
    $('connection').textContent = e.message;
  }
}

async function sessions() {
  const rows = await api('/api/conversations?account_only=1');
  $('sessions').replaceChildren(...rows.map(c => {
    const b = node('button', c.display_name || c.peer_uin, 'session');
    b.append(node('small', `${c.kind === 'group' ? '群聊' : '私聊'} · ${number(c.count)} 条`));
    b.onclick = () => {
      selected = c;
      $('title').textContent = c.display_name || c.peer_uin;
      load(true);
    };
    return b;
  }));
}

async function load(reset = false) {
  const mySeq = ++loadSeq;
  if (activeAbort) activeAbort.abort();
  const ctrl = new AbortController();
  activeAbort = ctrl;
  $('more').disabled = true;
  const reqSelected = selected;
  try {
    if (reset) {
      cursor = null;
      clearBlobs();
      $('messages').replaceChildren();
    }
    const params = new URLSearchParams({ q: $('query').value, limit: 60, account_only: '1' });
    if (reqSelected) {
      params.set('kind', reqSelected.kind);
      params.set('peer', reqSelected.peer);
    }
    if (!reset && cursor) params.set('before', cursor);
    const rows = await api('/api/messages?' + params, { signal: ctrl.signal });
    if (mySeq !== loadSeq) return;
    if (!rows.length && reset) $('messages').append(node('p', '没有找到记录。历史导入时可以稍后刷新。', 'empty'));
    for (const m of rows) {
      const item = node('article', undefined, 'msg');
      const meta = node('div', undefined, 'meta');
      meta.append(node('strong', m.display_sender || m.sender_uin), node('span', new Date(m.ts * 1000).toLocaleString('zh-CN')));
      if (!reqSelected) meta.append(node('span', `${m.kind === 'group' ? '群' : '私聊'} ${m.peer_uin}`));
      if (m.revoked) meta.append(node('span', '已撤回'));
      item.append(meta, node('div', m.revoked ? '[已撤回]' : m.text, 'text'));
      if (!m.revoked) {
        const images = node('div', undefined, 'images');
        for (const a of m.images) {
          if (a.state === 'saved') {
            const link = node('a');
            link.target = '_blank';
            link.rel = 'noopener';
            const img = node('img');
            img.loading = 'lazy';
            img.alt = '已归档图片';
            attachAuthImage(img, link, a.id);
            link.append(img);
            if (['preview', 'thumbnail'].includes(a.variant)) link.append(node('div', '预览图／缩略图', 'variant'));
            images.append(link);
          } else {
            const labels = { pending: '等待保存图片', processing: '正在保存图片', retry: '图片保存待重试', missing: '图片缓存缺失' };
            images.append(node('span', labels[a.state] || a.state, 'missing'));
          }
        }
        item.append(images);
      }
      $('messages').append(item);
    }
    if (rows.length) cursor = rows.at(-1).ts + ':' + rows.at(-1).id;
    $('more').hidden = rows.length < 60;
  } catch (e) {
    if (e.name !== 'AbortError' && mySeq === loadSeq) $('notice').textContent = e.message;
  } finally {
    if (mySeq === loadSeq) {
      activeAbort = null;
      $('more').disabled = false;
    }
  }
}

$('all').onclick = () => { selected = null; $('title').textContent = '全部会话'; load(true); };
$('search').onsubmit = e => { e.preventDefault(); load(true); };
$('more').onclick = () => load(false);
for (const [id, path] of [['reconcile', '/api/reconcile'], ['retry', '/api/retry-images']]) {
  $(id).onclick = async () => {
    const b = $(id);
    b.disabled = true;
    try { await api(path, { method: 'POST' }); await status(); }
    catch (e) { $('notice').textContent = e.message; }
    finally { b.disabled = false; }
  };
}
status(); sessions().catch(() => {}); load(true);
setInterval(status, 5000);
setInterval(() => sessions().catch(() => {}), 30000);
