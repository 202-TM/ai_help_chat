'use strict';
const $ = id => document.getElementById(id);
let targetSignature='', contextSignature='';
let snapshot = null, active = '', currentView = 'sessions', switching = false, nextView = null, busy = false, muted = false, audio;
let restored = false, pendingPeer = '', initialDraft = null;
const call = (action, payload = {}) => {
  if (!window.Native) throw new Error('此页面需在 Android 安装版中运行；浏览器预览不接收消息。');
  const value = JSON.parse(Native.call(action, JSON.stringify(payload)));
  if (!value.ok) throw new Error(value.error || '操作失败，请重试');
  return value;
};
function feedback(text) { $('feedback').textContent = text; }
function option(value, text) { const el = document.createElement('option'); el.value = value; el.textContent = text; return el; }
const providers=window.CHAT_PROVIDERS;
$('model-provider').replaceChildren(...providers.map(p=>option(p.id,p.label)));
function fillModel(config) {
  const entry=providers.find(p=>p.id===config?.provider)||providers[0];
  $('model-provider').value=entry.id;$('model-base').value=config?.base||entry.base;
  $('model-base').readOnly=!entry.id.startsWith('custom_');$('model-name').value=config?.model||entry.model;
  $('model-redact').checked=config?.redact!==false;
  syncMangaSelects();
}
$('model-provider').onchange=()=>{fillModel({provider:$('model-provider').value});$('key').value='';};
$('limit').replaceChildren(...Array.from({length:28},(_,i)=>option(String(i+3),String(i+3))));$('limit').value='10';
$('persona').replaceChildren(...window.CHAT_PERSONAS.map(persona => option(persona.id, persona.label)));
function selected() { return snapshot?.peers.find(peer => peer.id === active); }
function fillScope() {
  const scope = selected()?.session;
  const day = value => new Date(value + 8*3600000).toISOString().slice(0,10);
  $('from').value = scope?.dateFrom || day(Date.now()-29*86400000);
  $('to').value = scope?.dateTo || day(Date.now());
  $('listen').checked = scope ? scope.listenFrom > 0 : true;
  $('auto').checked = scope?.auto || false;
  $('limit').value = String(scope?.limit || 10);
  if (scope?.persona && window.CHAT_PERSONAS.some(p=>p.id===scope.persona)) $('persona').value = scope.persona;
  else $('persona').selectedIndex = 0;
  if ($('pursuit')) $('pursuit').value = String(Math.max(0, Math.min(3, Number(scope?.pursuitLevel || 0))));
  $('relation').value = scope?.relation || '';
  $('style').value = scope?.style || '';
  $('user-goal').value = scope?.goal || '';
  $('user-draft').value = scope?.draft || '';
  $('generate').disabled = !scope;
  $('save').disabled = !active;
  renderPeerNote();
  renderReply();
  syncMangaSelects();
}
function renderPeerNote() {
  const peer = selected();
  if (!active || !peer) {
    $('peer-note').textContent = '还没有会话：开启通知权限后收到 QQ / 微信消息会自动出现，也可点「从电脑同步历史记录」。';
    renderContextPreview();
    return;
  }
  const scope = peer.session;
  const count = peer.messageCount || 0;
  const listening = Boolean(scope && scope.listenFrom > 0);
  $('peer-note').textContent = listening
    ? `${peer.kind} · 已累计 ${count} 条上下文 · 监听中（关闭该好友免打扰即可持续抓取新消息）`
    : `${peer.kind} · 已累计 ${count} 条上下文 · 监听已暂停（在下方「关系画像与监听范围设置」中开启）`;
  renderContextPreview();
}
function renderContextPreview() {
  const box = $('context-box');
  if (!box) return;
  const peer = selected();
  if (!active || !peer) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const count = peer.messageCount || 0;
  const pill = $('context-count');
  pill.textContent = `已获取 ${count} 条上下文`;
  pill.className = 'status-pill ' + (count > 0 ? 'ok' : 'warn');
  const previewOwner = snapshot?.previewPeer || snapshot?.activePeer || '';
  const rows = (previewOwner === active && Array.isArray(snapshot?.activeContext)) ? snapshot.activeContext : [];
  const sig = active + ':' + count + ':' + JSON.stringify(rows);
  if (sig !== contextSignature) {
    contextSignature = sig;
    const list = $('context-list');
    list.replaceChildren();
    rows.forEach(item => {
      const div = document.createElement('div');
      div.className = 'ctx-msg' + (item.mine ? ' mine' : '');
      const who = document.createElement('span');
      who.className = 'ctx-who';
      who.textContent = item.mine ? '我' : (item.sender || peer.name || '对方');
      const body = document.createElement('span');
      body.textContent = item.text || '';
      div.append(who, body);
      list.append(div);
    });
  }
  const emptyEl = $('context-empty');
  if (rows.length > 0) {
    emptyEl.hidden = true;
  } else {
    emptyEl.hidden = false;
    if (snapshot?.captureHint === 'privacy_redacted') {
      emptyEl.textContent = '检测到 QQ / 微信隐藏了通知详情，无法读取正文：请在 QQ / 微信 → 设置 → 消息通知开启「通知显示消息详情」，或点「贴入上下文」。';
    } else if (!snapshot?.granted) {
      emptyEl.textContent = '尚未开启通知读取权限：点上方「请求授权」开启，或先点「贴入上下文」手动粘贴聊天记录。';
    } else {
      emptyEl.textContent = '状态栏暂无该好友未读通知：收到下一条新消息会自动抓取；也可以点「刷新抓取」或「贴入上下文」立即导入。';
    }
  }
}
function updateRequestHub() {
  const hub = $('request-hub');
  if (!hub || !snapshot) return;
  hub.hidden = false;
  const permOk = Boolean(snapshot.granted && snapshot.connected);
  const keyOk = Boolean(snapshot.hasKey);
  const allReady = permOk && keyOk;
  $('connection-ready').hidden = !allReady;
  $('request-card').hidden = allReady;
  if (allReady) {
    $('connection-ready-text').textContent = '通知接收已连接 · 模型密钥已就绪';
    return;
  }
  $('connection').textContent = !snapshot.granted
    ? '尚需你完成下方授权或密钥配置，完成后即可自动抓取好友上下文并生成回复。'
    : !snapshot.connected
      ? '通知权限已开启，正在等待系统绑定接收服务（可点右侧重新连接）。'
      : '通知接收已就绪，填入模型 API Key 后即可生成回复。';

  const permPill = $('req-perm-pill'), permDesc = $('req-perm-desc'), permBtn = $('req-perm-btn');
  if (permOk) {
    permPill.textContent = '已就绪'; permPill.className = 'status-pill ok';
    permDesc.textContent = '正在监听你选中的 QQ / 微信好友通知';
    permBtn.hidden = true;
  } else if (snapshot.granted) {
    permPill.textContent = '待唤醒'; permPill.className = 'status-pill warn';
    permDesc.textContent = '系统尚未绑定服务，点右侧立即重新连接';
    permBtn.textContent = '重新连接'; permBtn.className = 'secondary'; permBtn.hidden = false;
  } else {
    permPill.textContent = '待授权'; permPill.className = 'status-pill warn';
    permDesc.textContent = '用于自动发现 QQ / 微信好友并抓取上下文';
    permBtn.textContent = '请求授权'; permBtn.className = 'primary'; permBtn.hidden = false;
  }

  const keyPill = $('req-key-pill'), keyDesc = $('req-key-desc'), keyBtn = $('req-key-btn');
  if (keyOk) {
    keyPill.textContent = '已就绪'; keyPill.className = 'status-pill ok';
    keyDesc.textContent = '模型密钥已加密保存在本机';
    keyBtn.hidden = true;
  } else {
    keyPill.textContent = '未配置'; keyPill.className = 'status-pill warn';
    keyDesc.textContent = '填入 API Key 后即可一键生成高情商回复';
    keyBtn.textContent = currentView === 'settings' ? '定位输入框' : '去填 Key';
    keyBtn.className = permOk ? 'primary' : 'secondary';
    keyBtn.hidden = false;
  }
}
function openPermModal() {
  const modal = $('perm-modal');
  if (!modal) { call('permission'); return; }
  modal.hidden = false;
  $('perm-modal-grant')?.focus({ preventScroll: true });
}
function closePermModal() {
  const modal = $('perm-modal');
  if (modal) modal.hidden = true;
}
let replySignature = '';
function renderReply() {
  renderPeerNote();
  const scope = selected()?.session;
  const contextCount = selected()?.messageCount || 0;
  $('generation').textContent = scope?.status || '保存后等待新消息，也可以手动生成。';
  const loading = /生成回复|准备生成|合并连续/.test(scope?.status || '');
  $('progress').hidden = !loading;
  if (scope && contextCount > 0 && !(scope.candidates || []).length && !loading)
    $('generation').textContent += ` · 已有 ${contextCount} 条上下文，可直接生成回复`;
  const coach = scope?.coaching || null;
  const coachLines = [];
  if (coach?.goal) coachLines.push(`本轮目的：${coach.goal}`);
  if (coach?.rewriteTip) coachLines.push(`话术改进：${coach.rewriteTip}`);
  if (coach?.dialogueGuide) coachLines.push(`对话引导：${coach.dialogueGuide}`);
  $('coaching').hidden = coachLines.length === 0;
  $('coaching').textContent = coachLines.join('\n');
  $('generate').disabled = !scope || loading;
  const signature = active + ':' + String(scope?.revision ?? '') + JSON.stringify(scope?.candidates || []);
  if (signature === replySignature) return;
  replySignature = signature;
  if (window.PersonalFrontendFold) $('results').querySelectorAll('[data-pf-fold]').forEach(el => window.PersonalFrontendFold.unmount(el));
  $('results').replaceChildren();
  (scope?.candidates || []).forEach((text, index) => {
    const article = document.createElement('article'), p = document.createElement('p'), button = document.createElement('button');
    article.dataset.pfFold = 'bubble-right';
    article.dataset.pfFoldVariant = String(index % 3);
    p.textContent = text; button.type = 'button'; button.textContent = '复制这条回复'; button.className = index === 0 ? 'primary' : 'secondary';
    button.addEventListener('click', () => {
      try { call('copy', {id: active, index, revision: scope.revision, text}); feedback('已复制，请确认联系人后粘贴并手动发送。'); }
      catch (error) { feedback(error.message); }
    });
    article.append(p, button); $('results').append(article);
  });
  if (window.PersonalFrontendFold) window.PersonalFrontendFold.mount($('results'));
}
let peerSignature = '';
function refresh() {
  if (document.hidden) return;
  try {
    snapshot = call('state', active ? { activePeer: active } : {});
    updateRequestHub();
    $('apps').textContent = `QQ：${snapshot.qqInstalled ? '已安装' : '未检测到'} / 微信：${snapshot.wechatInstalled ? '已安装' : '未检测到'}`;
    $('key-status').textContent = snapshot.model?.error || (snapshot.hasKey ? '密钥已加密保存，无需重新填写。' : '尚无可用密钥，请填写后保存。');
    if (!restored) {
      restored = true; fillModel(snapshot.model);
      muted=Boolean(snapshot.soundMuted);$('sound').setAttribute('aria-pressed',String(!muted));$('sound').textContent=muted?'静':'♪';
      initialDraft = snapshot.setupComplete || snapshot.activePeer ? {} : (snapshot.draft || {});
      // Legacy wizard drafts are only a fallback. The tour never submits a session.
      pendingPeer = snapshot.activePeer || initialDraft.id || '';
      const savedSource = snapshot.peers.find(peer => peer.id === pendingPeer)?.session?.source || initialDraft.source;
      if (['all','qq','wechat'].includes(savedSource)) $('source').value = savedSource;
      if (!snapshot.setupComplete && !snapshot.activePeer) restoreDraft(initialDraft);
    }
    const peers = snapshot.peers.filter(peer => $('source').value === 'all' || peer.platform === $('source').value);
    if (pendingPeer && peers.some(peer => peer.id === pendingPeer)) {
      active = pendingPeer; pendingPeer = ''; fillScope();
      if (!snapshot.setupComplete && !snapshot.activePeer && active === initialDraft.id) restoreDraft(initialDraft);
    }
    const signature = JSON.stringify(peers.map(peer => [peer.id, peer.name, peer.platform]));
    if (signature !== peerSignature) {
      peerSignature = signature;
      $('peer').replaceChildren(option('', '请选择一个会话'), ...peers.map(peer => option(peer.id, `${peer.platform === 'qq' ? 'QQ' : '微信'} · ${peer.name} · ${peer.id.slice(0,6)}`)));
      $('peer').value = peers.some(peer => peer.id === active) ? active : '';
      if (!$('peer').value && active) { active = ''; fillScope(); }
    }
    renderReply();
    updateTransfer();
    updateBridge();
    updateReleaseState();
    $('save').disabled=!active;
    $('setup-reminder').hidden = true;
    if (!snapshot.guideSeen && !tourShown) openSpotlightTour(0);
    if (!tour.hidden) updateTourStatus();
    syncMangaSelects();
  } catch (error) {
    if ($('request-card')) $('request-card').hidden = false;
    if ($('connection-ready')) $('connection-ready').hidden = true;
    $('connection').textContent = error.message;
    $('save').disabled = true;
  }
}
async function showView(view) {
  nextView = view; if (switching) return;
  switching = true;
  try {
    while (nextView) {
      const target = nextView; nextView = null;
      const swap = () => {
        currentView = target;
        for (const name of ['sessions','settings']) $(name).hidden = name !== target;
        document.querySelectorAll('[data-view]').forEach(button => { if (button.dataset.view === target) button.setAttribute('aria-current','page'); else button.removeAttribute('aria-current'); });
        updateRequestHub();
        window.scrollTo(0,0);
        if (window.PersonalFrontendFold) window.PersonalFrontendFold.refresh();
      };
      if (window.PersonalFrontendTransition) {
        await window.PersonalFrontendTransition.play(swap);
        window.PersonalFrontendTransition.focus($(target).querySelector('h2'));
      } else {
        swap();
        const heading = $(target).querySelector('h2');
        if (heading) { heading.tabIndex = -1; heading.focus({preventScroll:true}); }
      }
    }
  } finally {
    switching = false;
  }
}
let lastHover = -Infinity;
function tick(event) {
  const button = event.target.closest('button');
  if (!button || button.disabled || button.closest('[hidden],[inert],[aria-disabled=true]') || !button.getClientRects().length || document.hidden || muted) return;
  if (event.type === 'pointerover') {
    if (event.pointerType !== 'mouse' || button.contains(event.relatedTarget)) return;
    const now = performance.now(); if (now - lastHover < 90) return; lastHover = now;
  }
  if (event.type === 'keydown' && !['Enter',' '].includes(event.key)) return;
  try {
    audio ||= new (window.AudioContext || window.webkitAudioContext)(); audio.resume().catch(()=>{});
    const t=audio.currentTime, oscillator=audio.createOscillator(), gain=audio.createGain();
    oscillator.type='sine'; oscillator.frequency.setValueAtTime(1100,t); oscillator.frequency.exponentialRampToValueAtTime(500,t+.018);
    gain.gain.setValueAtTime(.12,t); gain.gain.exponentialRampToValueAtTime(.001,t+.018);
    oscillator.connect(gain).connect(audio.destination); oscillator.start(t); oscillator.stop(t+.023);
  } catch (_) { /* Optional audio never controls the operation. */ }
}
['pointerover','click','keydown'].forEach(name => document.addEventListener(name,tick));
$('sound').onclick=()=>{try{const nextMuted=!muted;call('uiPrefs',{soundMuted:nextMuted});muted=nextMuted;$('sound').setAttribute('aria-pressed',String(!muted));$('sound').textContent=muted?'静':'♪';}catch(error){feedback(error.message);}};
const SCENES=[{id:'reading',short:'读',label:'纸上阅读'},{id:'workspace',short:'工',label:'效率工具'},{id:'studio',short:'夜',label:'暗色创作'},{id:'showcase',short:'漫',label:'创意漫志'}];
const themeBtn = $('theme-toggle');
if (themeBtn) {
  themeBtn.onclick = () => {
    const cur = document.documentElement.dataset.pfScene || 'reading';
    const next = SCENES[(SCENES.findIndex(s => s.id === cur) + 1) % SCENES.length];
    document.documentElement.dataset.pfScene = next.id;
    themeBtn.textContent = next.short;
    themeBtn.title = `切换场景配色（当前：${next.label}）`;
  };
}
document.querySelectorAll('[data-view]').forEach(button =>
  button.addEventListener('click', () => showView(button.dataset.view)));
$('source').onchange=()=>{peerSignature='';active='';pendingPeer='';refresh();fillScope();};
$('peer').onchange=()=>{
  active=$('peer').value;
  if (active) {
    try {
      const res = call('selectPeer', { id: active, source: $('source').value });
      refresh();
      fillScope();
      if (res.added > 0) feedback(`已自动开启监听并抓取 ${res.added} 条通知上下文，可直接点「立即生成」。`);
      else if (res.count > 0) feedback(`已切换好友 · 已有 ${res.count} 条上下文，可直接生成回复。`);
      else feedback('已选中该好友并开启监听；状态栏暂无未读通知，收到新消息会自动抓取，也可点「贴入上下文」。');
      return;
    } catch (error) {
      feedback(error.message);
    }
  }
  fillScope();feedback('');
};
$('permission').onclick=()=>{try{openPermModal();}catch(error){feedback(error.message);}};
$('get-key').onclick=()=>{try{call('getKey');}catch(error){feedback(error.message);}};
$('app-details').onclick=()=>{try{call('appDetails');}catch(error){feedback(error.message);}};
$('req-perm-btn').onclick=()=>{
  try {
    if (snapshot?.granted && !snapshot?.connected) {
      call('rebind');
      feedback('已请求重新连接通知服务；若仍待唤醒，可在系统通知访问中关闭再打开。');
      setTimeout(refresh, 800);
    } else {
      openPermModal();
    }
  } catch (error) { feedback(error.message); }
};
$('req-key-btn').onclick=()=>{
  const focusKey = () => {
    const el = $('key');
    if (el) { el.scrollIntoView({ behavior: 'smooth', block: 'center' }); el.focus(); }
  };
  if (currentView !== 'settings') showView('settings').then(focusKey);
  else focusKey();
};
$('perm-modal-grant').onclick=()=>{closePermModal();try{call('permission');}catch(error){feedback(error.message);}};
$('perm-modal-details').onclick=()=>{closePermModal();try{call('appDetails');}catch(error){feedback(error.message);}};
$('perm-modal-later').onclick=closePermModal;
$('perm-modal-close').onclick=closePermModal;
$('perm-modal').addEventListener('click', e => { if (e.target === $('perm-modal')) closePermModal(); });
$('refresh-context').onclick=()=>{
  try {
    const res = call('refreshContext', { id: active, source: $('source').value });
    refresh();
    if (!res.connected) feedback('通知服务正在唤醒，请 1 秒后再试，或点「重新连接」。');
    else if (res.added > 0) feedback(`已从状态栏刷新 · 新增 ${res.added} 条上下文（共 ${res.count} 条）。`);
    else if (res.captureHint === 'privacy_redacted') feedback('QQ / 微信隐藏了通知正文，请在其通知设置中开启「通知显示消息详情」，或点「贴入上下文」。');
    else feedback(`状态栏暂无新增未读通知（当前共 ${res.count} 条）；收到新消息会自动抓取，或点「贴入上下文」。`);
  } catch (error) { feedback(error.message); }
};
$('toggle-manual-context').onclick=()=>{
  const panel = $('manual-context-panel');
  panel.hidden = !panel.hidden;
  if (!panel.hidden) $('manual-context-input').focus();
};
$('manual-context-cancel').onclick=()=>{$('manual-context-panel').hidden=true;};
$('manual-context-save').onclick=()=>{
  try {
    const text = $('manual-context-input').value.trim();
    const res = call('manualContext', { id: active, text });
    $('manual-context-input').value = '';
    $('manual-context-panel').hidden = true;
    refresh();
    fillScope();
    feedback(`已写入 ${res.added} 条聊天上下文，现在可以直接点「立即生成」。`);
  } catch (error) { feedback(error.message); }
};
$('rebind').onclick=()=>{try{call('rebind');feedback('已请求重新连接；若仍显示待唤醒，请在系统设置里关闭再打开本应用的通知访问。');setTimeout(refresh,800);}catch(error){feedback(error.message);}};
$('key-form').onsubmit=event=>{
  event.preventDefault(); try{call('key',{key:$('key').value.trim(),provider:$('model-provider').value,base:$('model-base').value.trim(),model:$('model-name').value.trim(),redact:$('model-redact').checked});$('key').value='';feedback('模型与密钥已加密保存；原会话无需重新配置。');refresh();}catch(error){feedback(error.message);}
};
$('scope-form').onsubmit=event=>{
  event.preventDefault();if(busy)return;busy=true;
  try{
    validateScope();call('save',scopePayload());
    feedback('会话设置已保存；会从当前通知补齐已有上下文，补齐后可直接点“生成回复”。');refresh();
  }catch(error){feedback(error.message);}finally{busy=false;}
};
$('generate').onclick=()=>{try{call('generate',{id:active,goal:$('user-goal').value.trim(),draft:$('user-draft').value.trim()});feedback('已请求生成。');setTimeout(refresh,200);}catch(error){feedback(error.message);}};
$('clear-coach').onclick=()=>{$('user-goal').value='';$('user-draft').value='';feedback('已清空本轮目的与话术草稿。');};
function scopePayload() {
  return {id:active,source:$('source').value,dateFrom:$('from').value,dateTo:$('to').value,limit:Number($('limit').value),persona:$('persona').value,pursuitLevel:Number($('pursuit')?.value||0),relation:$('relation').value,style:$('style').value,listen:$('listen').checked,auto:$('auto').checked,bridge:$('bridge-auto').checked};
}
function restoreDraft(draft) {
  for (const [name,id] of [['dateFrom','from'],['dateTo','to'],['persona','persona'],['pursuitLevel','pursuit'],['relation','relation'],['style','style'],['limit','limit']]) {
    if (draft[name] !== undefined && draft[name] !== '' && $(id)) $(id).value = String(draft[name]);
  }
  if (typeof draft.listen === 'boolean') $('listen').checked = draft.listen;
  if (typeof draft.auto === 'boolean') $('auto').checked = draft.auto;
  syncMangaSelects();
}
function validateScope() {
  if (!active || !selected()) { $('peer').focus(); throw new Error('请选择一个 QQ / 微信联系人或群。还没有列表时，请让对方发送一条显示内容的通知后继续。'); }
  if (!$('from').value || !$('to').value || $('from').value > $('to').value) { $('from').focus(); throw new Error('请填写有效的起止日期，开始日期不能晚于结束日期。'); }
  if ($('auto').checked && !$('listen').checked) { $('listen').focus(); throw new Error('自动生成需要持续接收新消息；请开启监听或改为手动生成。'); }
}
const tour = $('spotlight-tour');
const tourCard = $('tour-card');
const tourSteps = [
  ['#request-hub', '先看授权与密钥', '开启通知读取权限，才能收到好友的新消息。生成回复还需要模型密钥。'],
  ['#source-fields', '选平台，等一条通知', '等一条带正文的 QQ 或微信通知，好友就会出现在列表里。选中 TA，开始记录这段对话。'],
  ['#generate', '生成候选回复', '写下本轮目标，或贴一句草稿让 AI 润色。点「立即生成」，挑一句合适的，改好后自己发。'],
  ['#session-title', '让回复更像你', '展开关系画像，选好你们的关系，再从 8 种表达人格和 4 档攻略强度中找到适合的聊天节奏。'],
  ['nav button[data-view="settings"]', '一键配置，随时再看', '在这里管理授权和模型密钥、同步电脑聊天历史。想再看一遍，就到「高级工具」里点「新手引导」。'],
];
let tourShown = false, tourIndex = 0, tourFrame = 0, tourTarget = null;
const tourBackground = document.querySelectorAll('body > header, body > nav, body > main');
const tourObserver = new ResizeObserver(() => alignTour(false));

async function openSpotlightTour(index = 0) {
  if (!tour.hidden || switching) return;
  tourShown = true;
  if (currentView !== 'sessions') await showView('sessions');
  if (currentView !== 'sessions') return;
  document.body.classList.add('tour-open');
  tour.hidden = false;
  tourBackground.forEach(el => el.setAttribute('inert', ''));
  renderSpotlightStep(index);
  window.addEventListener('scroll', queueTourLayout);
  window.addEventListener('resize', resizeTour);
}

function updateTourStatus() {
  const badge = $('tour-badge');
  badge.hidden = tourIndex !== 0;
  if (badge.hidden) return;
  const permission = !snapshot?.granted ? '通知尚未授权' :
    (snapshot.connected ? '✓ 通知接收已连接' : '通知已授权，等待连接');
  const key = snapshot?.hasKey ? '✓ 模型密钥已就绪，无需重复填写' : '尚缺模型 API Key';
  const status = permission + '\n' + key;
  if (badge.textContent !== status) badge.textContent = status;
}

function renderSpotlightStep(index) {
  if (index >= tourSteps.length) return closeSpotlightTour();
  tourIndex = Math.max(0, index);
  const [selector, title, body] = tourSteps[tourIndex];
  tourTarget = document.querySelector(selector);
  $('tour-step').textContent = (tourIndex + 1) + ' / ' + tourSteps.length;
  $('tour-title').textContent = title;
  $('tour-body').textContent = body;
  $('tour-error').hidden = true;
  $('tour-prev').hidden = !tourIndex;
  $('tour-next').textContent = tourIndex === tourSteps.length - 1 ? '开始使用' : '下一步';
  updateTourStatus();
  $('tour-next').focus({preventScroll: true});
  tourObserver.disconnect();
  tourObserver.observe(tourCard);
  tourObserver.observe(tourTarget);
  tourObserver.observe($('request-hub'));
  tourObserver.observe($('sessions'));
  alignTour(true);
}

function resizeTour() { alignTour(false); }
function alignTour(animate) {
  if (tour.hidden) return;
  const target = tourTarget.getBoundingClientRect();
  const style = getComputedStyle(tour);
  const top = parseFloat(style.paddingTop);
  const room = tour.clientHeight - top - parseFloat(style.paddingBottom);
  const space = room - target.height - tourCard.offsetHeight - 22;
  const desired = top + 6 + Math.max(0, space / 2);
  // The first ResizeObserver delivery must not interrupt smooth scrolling.
  const destination = Math.max(0, Math.round(window.scrollY + target.top - desired));
  if (animate || destination !== tourDestination) {
    tourDestination = destination;
    const smooth = animate && !matchMedia('(prefers-reduced-motion: reduce)').matches;
    window.scrollTo({top: destination, behavior: smooth ? 'smooth' : 'instant'});
  }
  queueTourLayout();
}
let tourDestination = null;
function queueTourLayout() {
  if (tourFrame || tour.hidden) return;
  tourFrame = requestAnimationFrame(() => {
    tourFrame = 0;
    const rect = tourTarget.getBoundingClientRect();
    const w = tour.clientWidth, h = tour.clientHeight;
    const style = getComputedStyle(tour);
    const minY = parseFloat(style.paddingTop);
    const maxY = h - parseFloat(style.paddingBottom) - tourCard.offsetHeight;
    const width = tourCard.offsetWidth;
    const cx = rect.left + rect.width / 2;
    const x = Math.max(14, Math.min(w - width - 14, cx - width / 2));
    const above = rect.bottom + 20 > maxY && rect.top > h - rect.bottom;
    const y = above ? rect.top - tourCard.offsetHeight - 20 : rect.bottom + 20;
    const hole = $('tour-hole'), ring = $('tour-ring');
    const bounds = {x: rect.left - 6, y: rect.top - 6, width: rect.width + 12, height: rect.height + 12};
    for (const [name, value] of Object.entries(bounds)) hole.setAttribute(name, value);
    Object.assign(ring.style, {left: bounds.x+'px', top: bounds.y+'px', width: bounds.width+'px', height: bounds.height+'px'});
    tourCard.style.left = x + 'px';
    tourCard.style.top = Math.max(minY, Math.min(maxY, y)) + 'px';
    tourCard.style.setProperty('--tip', Math.min(width - 44, Math.max(18, cx - x - 12)) + 'px');
    tourCard.classList.toggle('above', above);
  });
}

function closeSpotlightTour() {
  if (tour.hidden) return;
  try {
    call('guideLater');
  } catch (error) {
    $('tour-error').textContent = error.message;
    $('tour-error').hidden = false;
    return;
  }
  cleanupTour();
  window.scrollTo({top: 0, behavior: 'instant'});
  document.querySelector('nav [data-view="sessions"]').focus({preventScroll:true});
}
function cleanupTour() {
  tour.hidden = true;
  tourObserver.disconnect();
  cancelAnimationFrame(tourFrame);
  tourFrame = 0;
  window.removeEventListener('scroll', queueTourLayout);
  window.removeEventListener('resize', resizeTour);
  document.body.classList.remove('tour-open');
  tourBackground.forEach(el => el.removeAttribute('inert'));
}
$('guide-reopen').onclick = $('resume-guide').onclick = () => openSpotlightTour(0);
$('tour-prev').onclick = () => renderSpotlightStep(tourIndex - 1);
$('tour-next').onclick = () => renderSpotlightStep(tourIndex + 1);
$('tour-skip').onclick = closeSpotlightTour;
tour.addEventListener('keydown', event => {
  // Native button activation already fires a click with CARD_HOVER.
  if (event.key === 'Enter' || event.key === ' ') {
    event.stopPropagation();
    return;
  }
  if (event.key === 'Escape') closeSpotlightTour();
  else if (event.key === 'ArrowLeft') renderSpotlightStep(tourIndex - 1);
  else if (event.key === 'ArrowRight') renderSpotlightStep(tourIndex + 1);
  else if (event.key === 'Tab') {
    const buttons = [...tourCard.querySelectorAll('button:not([hidden])')];
    const i = buttons.indexOf(document.activeElement);
    buttons[(i + (event.shiftKey ? -1 : 1) + buttons.length) % buttons.length].focus({preventScroll:true});
  } else return;
  event.preventDefault();
});

document.addEventListener('visibilitychange',()=>{if(document.hidden)audio?.suspend();else refresh();});
const polling=setInterval(refresh,1500);
window.addEventListener('pagehide',()=>{
  clearInterval(polling);
  if (!tour.hidden) cleanupTour();
  audio?.close();
  window.PersonalFrontendFold?.destroy();
});
const mangaSelectMap = new Map();
let sheetBackdrop = null, sheetTitleEl = null, sheetListEl = null, sheetSelect = null;

/* ---------- 漫画分镜自定义选择器（彻底替代 Android 原生复古弹窗） ---------- */

function ensureSelectSheet() {
  if (sheetBackdrop) return;
  sheetBackdrop = document.createElement('div');
  sheetBackdrop.className = 'pf-sheet-backdrop';
  sheetBackdrop.hidden = true;
  const dialog = document.createElement('div');
  dialog.className = 'pf-sheet';
  dialog.setAttribute('role', 'dialog');
  dialog.setAttribute('aria-modal', 'true');
  const head = document.createElement('div');
  head.className = 'pf-sheet-head';
  sheetTitleEl = document.createElement('h3');
  sheetTitleEl.className = 'pf-sheet-title';
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'icon';
  closeBtn.setAttribute('aria-label', '关闭选择面板');
  closeBtn.textContent = '✕';
  closeBtn.addEventListener('click', closeSelectSheet);
  head.append(sheetTitleEl, closeBtn);
  sheetListEl = document.createElement('div');
  sheetListEl.className = 'pf-sheet-list';
  sheetListEl.setAttribute('role', 'listbox');
  dialog.append(head, sheetListEl);
  sheetBackdrop.append(dialog);
  sheetBackdrop.addEventListener('click', e => { if (e.target === sheetBackdrop) closeSelectSheet(); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      if (sheetBackdrop && !sheetBackdrop.hidden) closeSelectSheet();
      else if ($('perm-modal') && !$('perm-modal').hidden) closePermModal();
    }
  });
  document.body.append(sheetBackdrop);
}

function closeSelectSheet() {
  if (!sheetBackdrop || sheetBackdrop.hidden) return;
  sheetBackdrop.hidden = true;
  const trigger = sheetSelect ? mangaSelectMap.get(sheetSelect)?.trigger : null;
  sheetSelect = null;
  if (trigger) trigger.focus({ preventScroll: true });
}

function openSelectSheet(select) {
  ensureSelectSheet();
  sheetSelect = select;
  const lbl = select.id ? document.querySelector(`label[for="${select.id}"]`) : null;
  sheetTitleEl.textContent = lbl ? lbl.textContent.trim() : '请选择';
  sheetListEl.replaceChildren();
  const options = Array.from(select.options || []);
  options.forEach(opt => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'pf-sheet-option secondary';
    const isSel = opt.value === select.value;
    btn.setAttribute('role', 'option');
    btn.setAttribute('aria-selected', String(isSel));
    const txt = document.createElement('span');
    txt.textContent = opt.textContent;
    const mark = document.createElement('span');
    mark.className = 'pf-sheet-check';
    mark.textContent = isSel ? '✓' : '';
    btn.append(txt, mark);
    btn.addEventListener('click', () => {
      const changed = select.value !== opt.value;
      select.value = opt.value;
      closeSelectSheet();
      syncOneMangaSelect(select);
      if (changed) {
        if (typeof select.onchange === 'function') select.onchange();
        select.dispatchEvent(new Event('input', { bubbles: true }));
      }
    });
    sheetListEl.append(btn);
  });
  sheetBackdrop.hidden = false;
  const activeOpt = sheetListEl.querySelector('[aria-selected="true"]') || sheetListEl.firstElementChild;
  if (activeOpt) activeOpt.focus({ preventScroll: true });
}

function syncOneMangaSelect(select) {
  const rec = mangaSelectMap.get(select);
  if (!rec) return;
  if (rec.kind === 'seg') {
    const val = select.value;
    rec.buttons.forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.value === val)));
    return;
  }
  const selOpt = select.selectedOptions?.[0] || select.options?.[0];
  rec.labelEl.textContent = selOpt ? selOpt.textContent : '请选择';
  rec.trigger.disabled = select.disabled;
}

function syncMangaSelects() {
  mangaSelectMap.forEach((_rec, select) => syncOneMangaSelect(select));
}

function initMangaSelects() {
  document.querySelectorAll('select').forEach(select => {
    if (mangaSelectMap.has(select)) return;
    select.classList.add('pf-native-select');
    select.tabIndex = -1;
    select.setAttribute('aria-hidden', 'true');
    if (select.id === 'source') {
      const seg = document.createElement('div');
      seg.className = 'pf-seg';
      seg.setAttribute('role', 'group');
      seg.setAttribute('aria-label', '选择平台');
      const buttons = Array.from(select.options).map(opt => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'secondary';
        btn.dataset.value = opt.value;
        btn.textContent = opt.textContent;
        btn.setAttribute('aria-pressed', String(opt.value === select.value));
        btn.addEventListener('click', () => {
          if (select.value === opt.value) return;
          select.value = opt.value;
          syncOneMangaSelect(select);
          if (typeof select.onchange === 'function') select.onchange();
          select.dispatchEvent(new Event('input', { bubbles: true }));
        });
        seg.append(btn);
        return btn;
      });
      select.after(seg);
      mangaSelectMap.set(select, { kind: 'seg', seg, buttons });
      return;
    }
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'pf-select-trigger secondary';
    const labelEl = document.createElement('span');
    labelEl.className = 'pf-select-label';
    const caret = document.createElement('span');
    caret.className = 'pf-select-caret';
    caret.setAttribute('aria-hidden', 'true');
    caret.textContent = '▾';
    trigger.append(labelEl, caret);
    trigger.addEventListener('click', () => openSelectSheet(select));
    select.after(trigger);
    const lbl = select.id ? document.querySelector(`label[for="${select.id}"]`) : null;
    if (lbl) lbl.addEventListener('click', e => { e.preventDefault(); openSelectSheet(select); });
    const mo = new MutationObserver(() => syncOneMangaSelect(select));
    mo.observe(select, { childList: true, subtree: true, attributes: true });
    mangaSelectMap.set(select, { kind: 'sheet', trigger, labelEl, mo });
    syncOneMangaSelect(select);
  });
}

function updateTransfer(){
  const targets=snapshot?.peers||[];const signature=JSON.stringify(targets.map(p=>[p.id,p.name]));
  if(signature!==targetSignature){targetSignature=signature;$('transfer-target').replaceChildren(option('','导入为独立会话（不接收通知）'),...targets.map(p=>option(p.id,`${p.platform==='qq'?'QQ':'微信'} · ${p.name} · ${p.id.slice(0,6)}`)));}
  $('transfer-target').value=active;
  const state=snapshot?.transfer;
  if(state) $('transfer-status').textContent=state.status||'尚未连接';
  $('transfer-pull').disabled=!!state?.busy;$('transfer-push').disabled=!!state?.busy||!selected()?.session;
  $('transfer-accept').disabled=!state?.packet;
  syncMangaSelects();
}
let bridgeInitialized=false;
let bridgeImported='';
function updateBridge(){
  if(!bridgeInitialized){
    if(snapshot?.bridgeLink) $('bridge-link').value=snapshot.bridgeLink;
    $('bridge-auto').checked=snapshot?.bridgeAuto!==false;
    bridgeInitialized=true;
  }
  const state=snapshot?.transfer||{};
  if(state.importedId && state.importedId!==bridgeImported){
    bridgeImported=state.importedId;pendingPeer=state.importedId;peerSignature='';setTimeout(refresh,250);
  }
  $('bridge-status').textContent=state.importBusy?state.importStatus:(state.historyBusy?state.historyStatus:(state.importedId?state.importStatus:(state.historyStatus||(snapshot?.bridgeLink?'已保存电脑连接，等待同步':'尚未连接电脑'))));
  $('bridge-import').disabled=!!state.importBusy||!!state.historyBusy;
  $('bridge-sync').disabled=!!state.historyBusy||!!state.importBusy||!active;
  $('bridge-save').disabled=!!state.historyBusy;
}
$('bridge-import').onclick=()=>{
  try{
    const link=$('bridge-link').value.trim();
    if(!link)throw new Error('请先粘贴电脑生成的配对链接');
    call('bridgeSave',{link,auto:$('bridge-auto').checked});
    call('bridgeImportCurrent',{link});
    feedback('已请求载入电脑当前对话；完成后会自动切换到这个会话。');
    refresh();
  }catch(error){feedback(error.message);}
};
$('bridge-sync').onclick=()=>{
  try{
    const link=$('bridge-link').value.trim();
    if(!link)throw new Error('请先粘贴电脑生成的配对链接');
    call('bridgeSave',{link,auto:$('bridge-auto').checked});
    call('bridgeSync',{link,id:active});
    feedback('已请求从电脑同步当前会话历史；完成后会在下方显示补齐条数。');
    refresh();
  }catch(error){feedback(error.message);}
};
$('bridge-save').onclick=()=>{try{
  call('bridgeSave',{link:$('bridge-link').value.trim(),auto:$('bridge-auto').checked});
  feedback('电脑连接已保存在本机；以后选中同一联系人可直接同步。');
  refresh();
}catch(error){feedback(error.message);}};
$('bridge-forget').onclick=()=>{try{
  call('bridgeForget');$('bridge-link').value='';$('bridge-status').textContent='尚未连接电脑';
  feedback('已断开电脑连接；已同步的历史仍保留在手机。');
  refresh();
}catch(error){feedback(error.message);}};
$('bridge-link').onchange=()=>{try{
  call('bridgeSave',{link:$('bridge-link').value.trim(),auto:$('bridge-auto').checked});
}catch(error){feedback(error.message);}};
$('bridge-auto').onchange=()=>{try{
  call('bridgeSave',{link:$('bridge-link').value.trim(),auto:$('bridge-auto').checked});
}catch(error){feedback(error.message);}};
$('transfer-export').onclick=()=>{try{
  const result=call('transferExport',{id:active});$('transfer-json').value=JSON.stringify(result.packet,null,2);
  feedback('已准备当前会话的设置与最多 500 条上下文，不包含密钥。请仅分享给信任的设备。');
}catch(error){feedback(error.message);}};
function applyPacket(packet){
  if(!$('transfer-confirm').checked)throw new Error('请先确认已核对接收对象；导入会替换其日期、人格和参考条数，并暂停监听与自动生成。');
  const result=call('transferImport',{packet,id:active});pendingPeer=result.id;$('source').value=packet.session.platform;peerSignature='';refresh();fillScope();
  $('transfer-confirm').checked=false;feedback('已导入并暂停自动生成。请检查范围、开启监听后保存；不会因导入调用模型。');
}
$('transfer-import').onclick=()=>{try{applyPacket(JSON.parse($('transfer-json').value));}catch(error){feedback(error.message);}};
$('transfer-accept').onclick=()=>{try{applyPacket(snapshot.transfer.packet);}catch(error){feedback(error.message);}};
for(const [id,action] of [['transfer-pull','lanPull'],['transfer-push','lanPush']])$(id).onclick=()=>{
  try{call(action,{link:$('transfer-link').value.trim(),id:active});refresh();}catch(error){feedback(error.message);}
};

$('mark-replied').onclick=()=>{try{call('markReplied',{id:active});refresh();feedback('已清除候选和待生成任务；没有发送消息。');}catch(error){feedback(error.message);}};

function updateReleaseState(){
  const info=snapshot?.update;
  if(!info)return;
  $('update-status').textContent=info.status||`当前版本 v${info.currentVersion||''}`;
  $('update-check').disabled=Boolean(info.busy);
  const url=info.apkUrl||info.releaseUrl||'';
  const show=Boolean(info.hasUpdate && url);
  $('update-download').hidden=!show;
  $('update-banner').hidden=!show;
  if(show){
    $('update-banner-text').textContent=`发现新版本 v${info.latestVersion}（当前 v${info.currentVersion}），可覆盖升级保留会话。`;
  }
}
$('update-check').onclick=()=>{try{call('checkUpdate');feedback('正在检查 GitHub 最新正式版…');setTimeout(refresh,400);}catch(error){feedback(error.message);}};
for(const id of ['update-download','update-banner-open'])$(id).onclick=()=>{
  try{
    const info=snapshot?.update||{};
    const url=info.apkUrl||info.releaseUrl||'';
    if(!url)throw new Error('暂无可下载的新版本链接');
    call('openUpdate',{url});
  }catch(error){feedback(error.message);}
};

$('transfer-target').onchange=()=>{active=$('transfer-target').value;pendingPeer='';const peer=selected();if(peer)$('source').value=peer.platform;peerSignature='';refresh();$('peer').value=active;fillScope();};

// Complete bridge and tour initialization before the first state read.
initMangaSelects();
fillScope();
refresh();
window.PersonalFrontendFold?.mount();
